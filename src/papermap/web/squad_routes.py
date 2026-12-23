"""Agent squads (/squads): start a squad, watch its task board, send follow-ups, review its proposals."""
from __future__ import annotations

from datetime import date
from urllib.parse import parse_qs

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from .. import chat, evidence, excluded_models
from ..registry import now_iso
from ..squad import proposals as props
from ..squad import evaluate, models, roles, runtime, store, teams
from ..squad import tools as squad_tools

STATUS = {"queued": "排队中", "running": "进行中", "stopping": "正在停止", "stopped": "已停止", "done": "已完成",
          "error": "出错", "cancelled": "已取消"}
# what the live progress view needs: who waits on a model since when, and what each member is thinking
LIVE_RUN = ("started_at", "lead_since", "lead_busy", "lead_model", "lead_turns")
LIVE_TASK = ("busy_since", "busy", "thought", "steps", "max_steps", "model")
MAIN = runtime.M.MAIN_MODEL  # stored in Chinese (an i18n key); shown in the UI language
PROPOSAL_KINDS = {"evidence": "证据摘录", "judgment": "判断草稿", "gap": "证据缺口", "question": "新研究问题",
                  "take_in": "收进文献库", "skip": "跳过候选", "collect": "收录库外论文"}


def mount_squads(app, config, registry, pipeline, render, json_body, md_html, tr, share_status):
    store.ensure_schema(registry)
    runner = runtime.squad_runner(pipeline)
    app.state.squad_pending = lambda: store.pending_count(registry)

    def local_only(request: Request) -> None:
        if getattr(request.state, "remote", False):
            raise HTTPException(403, tr("请在电脑端完成此操作。"))

    def phone_can_start():
        share = share_status()
        return bool(share.get("web") and share.get("processing"))

    def require_run_access(request):
        if request.state.remote and not phone_can_start():
            raise HTTPException(403, tr("请在电脑的手机共享中开启电脑页面和生成授权。"))

    def select_models(body, key, params):
        picks = body.get("run_models", {})
        if not isinstance(picks, dict):
            raise ValueError("请选择有效的小队模型。")
        if not picks:
            return
        template, _ = runtime.resolve(config, key, params)
        known = {row["key"] for row in models.roster(config)}
        if any(role not in {"lead", *template.members} or not isinstance(model, str) or model not in known
               for role, model in picks.items()):
            raise ValueError("小队成员或模型已变更，请刷新后重新选择。")
        params["run_models"] = picks.copy()

    def problem(message: str, status: int = 400):
        return JSONResponse({"ok": False, "message": tr(str(message))}, status_code=status)

    def available() -> int:
        from .. import tracking

        tracking.ensure_schema(registry)
        return int(registry.one("SELECT count(*) AS n FROM track_candidates WHERE status='new'")["n"])

    def templates_view() -> list[dict]:
        return [{"key": t.key, "label": tr(str(t.label)), "description": tr(str(t.description)),
                 "members": [tr(str(roles.LEAD))] + [tr(str(m.label)) for m in t.members.values()]}
                for t in roles.TEMPLATES.values() if t.key not in roles.PAPER_ONLY]

    def params_from(body: dict) -> tuple[str, str, str, dict]:
        key = body.get("template")
        if key not in roles.TEMPLATES:
            raise ValueError("请选择小队类型。")
        goal = str(body.get("goal") or "").strip()
        if len(goal) > 2000:
            raise ValueError("目标太长了（最多 2000 字）。")
        defaults = models.settings(config)
        params: dict = {"parallel": max(1, min(runtime.MAX_PARALLEL, int(body.get("parallel") or defaults["parallel"])))}
        if key == "review":
            if not goal:
                raise ValueError("请写下综述的题目。")
            params["max_papers"] = max(2, min(12, int(body.get("max_papers") or 8)))
            params["external"] = bool(body.get("external", defaults["external"]))
            title = goal.splitlines()[0][:80]
        elif key == "deep":
            row = registry.get_paper(int(body.get("paper_id") or 0))
            if row is None or row["status"] != "done":
                raise ValueError("这篇论文还没有卡片，暂时不能精读。")
            params["paper_id"] = row["id"]
            title = tr("单篇深读") + "：" + (row["title"] or "")[:70]
        elif key == "check":
            ids = [int(x) for x in (body.get("question_ids") or []) if str(x).isdigit()][:5]
            rows = registry.query(f"SELECT id, title FROM evidence_questions WHERE status='active' AND id IN "
                                  f"({','.join('?' * len(ids))})", tuple(ids)) if ids else []
            if not rows:
                raise ValueError("请至少选择一个研究问题。")
            params["question_ids"] = [r["id"] for r in rows]
            params["max_papers"] = max(2, min(10, int(body.get("max_papers") or 6)))
            title = tr("证据核对") + "：" + rows[0]["title"][:60] + (" " + tr("等 {n} 个问题", n=len(rows)) if len(rows) > 1 else "")
        else:
            n = available()
            if not n:
                raise ValueError("现在没有待看的新文献候选。先在「新文献」里运行一次追踪。")
            params["limit"] = max(5, min(60, int(body.get("limit") or 30)))
            params["available"] = n
            title = tr("新文献分诊") + " " + date.today().isoformat()
        return key, title, goal, params

    def run_label(template: str, params: dict | None = None) -> str:
        if template in roles.TEMPLATES:
            return tr(str(roles.TEMPLATES[template].label))
        snap = (params or {}).get("team") or {}
        if template == "solo":
            return tr("单独对话") + " · " + (snap.get("members") or [{}])[0].get("label", "")
        if template == "team":
            return snap.get("name") or tr("我的小队")
        return template

    def member_labels_of(run: dict) -> dict[str, str]:
        if run["template"] in ("team", "solo"):
            out = {m["key"]: m["label"] for m in run["params"]["team"]["members"]}
        else:
            t = roles.TEMPLATES.get(run["template"])
            out = {k: tr(str(m.label)) for k, m in (t.members.items() if t else [])}
        out["lead"] = tr(str(roles.LEAD))
        return out

    def library_view() -> dict:
        s = models.settings(config)
        builtins = [teams.member_view(registry, k, s, tr) for k in teams.builtin_members()]
        mine = teams.agents(registry)
        labels = {m["key"]: m["name"] for m in builtins + mine}
        team_rows = teams.teams(registry)
        for t in team_rows:
            t["member_labels"] = [labels.get(k, k) for k in t["members"]]
            t["role_options"] = list(zip(t["members"], t["member_labels"]))
            t["scope_label"] = teams.scope_label(registry, t["scope"], tr) if t["scope"] else ""
        return {"builtin_members": builtins, "my_members": mine, "my_teams": team_rows}

    def as_chats() -> list[dict]:
        """Squad runs as rows of the meeting list (a chat's own runs included: the report is there too)."""
        out = []
        for r in store.runs(registry, 40):
            label = r["template"] if r["template"] in roles.TEMPLATES else ""
            params = None if label else (store.get_run(registry, r["id"]) or {}).get("params")
            state = tr("{n} 条待确认", n=r["pending"]) if r["pending"] else tr(STATUS.get(r["status"], r["status"]))
            out.append({"id": r["id"], "squad": True, "title": r["title"], "at": r["updated_at"] or r["created_at"], "hue": 0,
                        "busy": r["status"] in ("queued", "running", "stopping"), "closed": "", "last": run_label(r["template"], params) + " · " + state})
        return out

    app.state.squad_chats = as_chats
    app.state.squad_trash = lambda: [{"id": r["id"], "squad": True, "title": r["title"]} for r in store.runs(registry, 60, deleted=True)]
    app.state.squad_choices = lambda: {
        "templates": templates_view(), "teams": teams.teams(registry), "candidates": available(),
        "questions": evidence.questions(registry), "cap": models.settings(config).get("default_cap_usd", 0.5)}

    @app.get("/squads", response_class=HTMLResponse)
    def squads_page(request: Request):
        rows = store.runs(registry)
        for r in rows:
            r["status_label"] = tr(STATUS.get(r["status"], r["status"]))
            params = (store.get_run(registry, r["id"]) or {}).get("params") if r["template"] in ("team", "solo") else None
            r["template_label"] = run_label(r["template"], params)
        can_run = request.state.remote and phone_can_start()
        return render(request, "squads.html", phone_can_run=can_run,
                      phone_models=[m for m in models.roster(config) if not request.state.remote or m["provider"] not in ("chatgpt_plan","claude_cli")],
                      builtin_roles={t.key: [(k, tr(str(m.label))) for k, m in roles.configured(t.key, models.settings(config)).members.items()]
                                     for t in roles.TEMPLATES.values()}, runs=rows, squad_templates=templates_view(), squad_defaults=models.settings(config),
                      questions=evidence.questions(registry), candidates=available(), **library_view(),
                      scopes=teams.scope_options(registry, tr))

    @app.post("/api/squads/estimate")
    async def squad_estimate(request: Request):
        body = await json_body(request)
        try:
            key, _, _, params = params_from(body)
            select_models(body, key, params)
        except ValueError as exc:
            return problem(exc)
        return {"ok": True, **runtime.estimate(config, key, params, params.get("available", 0))}

    @app.post("/api/squads/start")
    async def squad_start(request: Request):
        require_run_access(request)
        body = await json_body(request)
        try:
            key, title, goal, params = params_from(body)
            select_models(body, key, params)
            cap = float(body.get("cap_usd") if body.get("cap_usd") not in (None, "") else models.settings(config)["default_cap_usd"])
            if not 0 <= cap <= 50:
                raise ValueError("费用上限需要在 0–50 美元之间。")
        except (ValueError, TypeError) as exc:
            return problem(exc)
        if request.state.remote:
            params["from_phone"] = True
        est = runtime.estimate(config, key, params, params.get("available", 0))
        rid = store.create_run(registry, key, title, goal, params, cap, est["usd"])
        await run_in_threadpool(runner.start, rid)
        return {"ok": True, "id": rid, "url": f"/squad/{rid}"}

    def ai_squad(body: dict, launch: bool = True):
        """For the AI that operates the app (CLAUDE.md §21): estimate or start a squad from one request body."""
        key, title, goal, params = params_from(body)
        select_models(body, key, params)
        est = runtime.estimate(config, key, params, params.get("available", 0))
        if not launch:
            usd = f" · ${est['usd']:.2f}" if est.get("usd") else ""
            return tr("约 {n} 次模型调用", n=est.get("calls", 0)) + usd \
                + " · " + tr("费用上限") + f" ${float(body.get('cap_usd') or models.settings(config)['default_cap_usd']):.2f}"
        cap = float(body.get("cap_usd") if body.get("cap_usd") not in (None, "") else models.settings(config)["default_cap_usd"])
        rid = store.create_run(registry, key, title, goal, params, max(0.0, min(50.0, cap)), est["usd"])
        runner.start(rid)
        return rid

    from ..assistant.core import HOOKS as _AI_HOOKS

    _AI_HOOKS["squad"] = ai_squad
    _AI_HOOKS["squad_estimate"] = lambda body: ai_squad(body, launch=False)

    def get_run(rid: int) -> dict:
        run = store.get_run(registry, rid) if 0 < rid < 2**63 else None
        if run is None:
            raise HTTPException(404, tr("没有这次小队运行。"))
        return run

    @app.get("/squad/{rid}", response_class=HTMLResponse)
    def squad_page(request: Request, rid: int):
        run = get_run(rid)
        members = member_labels_of(run)
        snap = run["params"].get("team") or {}
        beside = {} if request.state.remote else {"chats": app.state.meeting_chats()}  # the meeting list on the left
        return render(request, "squad_run.html", **beside, run=run, template_label=run_label(run["template"], run["params"]),
                      solo=run["template"] == "solo", team_id=snap.get("team_id"),
                      phone_stop=run["params"].get("from_phone") and phone_can_start(), scope_label=snap.get("scope_label", ""),
                      member_labels=members, status_labels={k: tr(v) for k, v in STATUS.items()},
                      proposal_kinds={k: tr(v) for k, v in PROPOSAL_KINDS.items()},
                      stances={k: tr(str(v)) for k, v in evidence.STANCES.items()},
                      dimensions={k: tr(str(v)) for k, v in evidence.DIMENSIONS.items()})

    def model_label(v: str) -> str:
        return tr(MAIN) + v[len(MAIN):] if v.startswith(MAIN) else v

    @app.get("/api/squads/{rid}/state")
    def squad_state(rid: int, after: int = 0):
        run = get_run(rid)
        run["lead_model"] = model_label(run["lead_model"])
        tasks = store.tasks(registry, rid)
        for t in tasks:
            t["model"] = model_label(t["model"])
            t["summary_html"] = md_html(t["result"]["summary"]) if t["result"] and t["result"].get("summary") else ""
            t.pop("result_json", None)
        events = store.events(registry, rid, after)
        for e in events:
            e.pop("delivered", None)
            if e["who"] == "system":
                e["text"] = tr(e["text"])
        run["message"] = tr(run["message"]) if run["message"] else ""
        if run["template"] == "solo":
            for t in tasks:
                reply = (t["result"] or {}).get("reply")
                t["reply_html"] = chat.page_links(md_html(reply)) if reply else ""
        return {"run": {k: run[k] for k in ("id", "status", "message", "cap_usd", "spent_usd", "estimate_usd", "calls",
                                            "title", "goal", "result_path", "dropped", "updated_at", *LIVE_RUN)}, "now": now_iso(),
                "result_html": md_html(run["result_md"]) if run["result_md"] else "",
                "tasks": tasks, "events": events, "proposals": store.proposals(registry, rid)}

    @app.post("/api/squads/{rid}/message")
    async def squad_message(request: Request, rid: int):
        local_only(request)
        body = await json_body(request)
        get_run(rid)
        try:
            await run_in_threadpool(runtime.follow_up, pipeline, rid, str(body.get("to") or "lead"),
                                    str(body.get("text") or ""))
        except ValueError as exc:
            return problem(exc)
        return {"ok": True}

    @app.post("/api/squads/{rid}/resume")
    async def squad_resume(request: Request, rid: int):
        local_only(request)
        body = await json_body(request)
        get_run(rid)
        try:
            await run_in_threadpool(runtime.resume, pipeline, rid, body.get("confirmed"), str(body.get("updated_at", "")))
        except ValueError as exc:
            return problem(exc)
        return {"ok": True}

    @app.post("/api/squads/{rid}/cap")
    async def squad_cap(request: Request, rid: int):
        local_only(request)
        body = await json_body(request)
        get_run(rid)
        try:
            cap = float(body.get("cap_usd"))
            if not 0 <= cap <= 50:
                raise ValueError
        except (TypeError, ValueError):
            return problem("费用上限需要在 0–50 美元之间。")
        store.set_run(registry, rid, cap_usd=cap)
        return {"ok": True}

    @app.post("/api/squads/{rid}/stop")
    async def squad_stop(request: Request, rid: int):
        require_run_access(request)
        await json_body(request)
        run = get_run(rid)
        if request.state.remote and not run["params"].get("from_phone"):
            raise HTTPException(403, tr("只能停止从手机发起的小队。"))
        runtime.stop(pipeline, rid)
        return {"ok": True}

    @app.post("/api/squads/{rid}/delete")
    async def squad_delete(request: Request, rid: int):
        """To "recently deleted" and back. The report file in the knowledge folder stays."""
        local_only(request)
        body = await json_body(request)
        get_run(rid)
        if body.get("restore"):
            registry.execute("UPDATE squad_runs SET deleted='' WHERE id=?", (rid,))
        else:
            runtime.stop(pipeline, rid)
            registry.execute("UPDATE squad_runs SET deleted=? WHERE id=?", (now_iso(), rid))
        return {"ok": True}

    @app.post("/api/squads/proposals/{pid}")
    async def squad_proposal(request: Request, pid: int):
        local_only(request)
        body = await json_body(request)
        edits = body.get("edits") if isinstance(body.get("edits"), dict) else {}
        try:
            res = await run_in_threadpool(props.decide, pipeline, pid, str(body.get("action") or ""), edits)
        except ValueError as exc:
            return problem(exc)
        return {"ok": True, **res}

    # ---------------------------------------------------------------- from the page "Ask AI" drawer
    def page_plan(key: str, search: str, text: str, title: str, page_text: str) -> dict:
        """Which squad fits the page the researcher is on, and with what parameters."""
        qs = parse_qs(search.lstrip("?"))
        base = {"template": "review", "goal": text, "max_papers": 6, "external": True}
        if key.startswith("/evidence"):
            qid = qs.get("question", [""])[0]
            rows = evidence.questions(registry)
            q = next((r for r in rows if str(r["id"]) == qid), rows[0] if rows else None)
            if q is not None:
                base = {"template": "check", "goal": text, "question_ids": [q["id"]], "max_papers": 6}
        elif key.startswith("/field/"):
            base["field"] = key.split("/")[2]
        elif key.startswith("/tracking"):
            base = {"template": "triage", "goal": text, "limit": 30}
        base["page_title"] = title[:200]
        base["page_context"] = page_text[:4000]
        return base

    def active_run(store_path) -> int | None:
        data = chat.load(store_path)
        for m in reversed(data["messages"]):
            if m.get("role") == "squad":
                run = store.get_run(registry, int(m.get("run_id") or 0))
                return run["id"] if run and run["status"] in store.ACTIVE else None
        return None

    @app.post("/api/page-chat/squad")
    async def page_squad(request: Request):
        local_only(request)
        body = await json_body(request)
        key = str(body.get("key") or "").split("?")[0][:200]
        if not key.startswith("/"):
            raise HTTPException(400)
        text = str(body.get("text") or "").strip()
        if not text or len(text) > 2000:
            return problem("请写下要交给小队的问题（最多 2000 字）。")
        path = chat.page_store(config.data_dir, key)
        plan = page_plan(key, str(body.get("search") or ""), text, str(body.get("title") or ""),
                         str(body.get("page_text") or ""))
        return await chat_squad(path, text, plan, {"chat_key": key}, body)

    async def chat_squad(path, text: str, plan: dict, link: dict, body: dict):
        """Follow-up to a running squad, preview, or start."""
        running = active_run(path)
        if running:  # while a squad works, the chat talks to its lead
            try:
                await run_in_threadpool(runtime.follow_up, pipeline, running, "lead", text)
            except ValueError as exc:
                return problem(exc)
            chat.append(path, {"role": "user", "content": text, "at": now_iso(), "squad_to": running})
            return {"ok": True, "followed": running}
        team_id = int(body["team_id"]) if str(body.get("team_id") or "").isdigit() else None
        team = teams.get_team(registry, team_id) if team_id else None  # a deleted squad falls back to the automatic one
        try:
            tkey, title, goal, params = params_from({**plan, "parallel": 4})
        except (ValueError, TypeError) as exc:
            if team is None:
                return problem(exc)
            tkey, title, goal, params = plan["template"], "", text, {}  # the automatic squad cannot run here; the chosen one can
        params.update({k: plan[k] for k in ("field", "page_title", "page_context") if plan.get(k)})
        t = roles.TEMPLATES[tkey]
        auto_label = tr(str(t.label))
        if team is not None:
            tkey, goal = "team", text
            title = team["name"] + "：" + text.splitlines()[0][:60]
            params = {"team": team_snapshot(team, team_id), "parallel": models.settings(config)["parallel"],
                      **chat_context(plan)}
            snap = params["team"]
            label, description = team["name"], team["description"] or tr("没有简介")
            members = [tr(str(roles.LEAD))] + [m["label"] for m in snap["members"]]
            est = runtime.estimate(config, "team", params)
            questions, field, scope = [], "", snap.get("scope_label", "")
        else:
            team_id = None
            label, description = auto_label, tr(str(t.description))
            members = [tr(str(roles.LEAD))] + [tr(str(m.label)) for m in t.members.values()]
            est = runtime.estimate(config, tkey, params, params.get("available", 0))
            questions = [r["title"] for r in registry.query(
                f"SELECT title FROM evidence_questions WHERE id IN ({','.join('?' * len(params.get('question_ids') or []))})",
                tuple(params.get("question_ids") or []))] if params.get("question_ids") else []
            field, scope = params.get("field", ""), ""
            if tkey == "review":
                title = text.splitlines()[0][:80]
        if not body.get("confirm"):
            return {"ok": True, "preview": True, "template": tkey, "team_id": team_id, "label": label,
                    "description": description, "questions": questions, "field": field, "scope": scope,
                    "members": members, "auto_label": auto_label, **est,
                    "teams": [{"id": x["id"], "name": x["name"], "n": len(x["members"])} for x in teams.teams(registry)],
                    "cap_usd": models.settings(config)["default_cap_usd"]}
        try:
            cap = float(body.get("cap_usd") if body.get("cap_usd") not in (None, "") else models.settings(config)["default_cap_usd"])
            if not 0 <= cap <= 50:
                raise ValueError
        except (TypeError, ValueError):
            return problem("费用上限需要在 0–50 美元之间。")
        params.update(link)
        rid = store.create_run(registry, tkey, title, goal, params, cap, est["usd"])
        chat.append(path, {"role": "user", "content": text, "at": now_iso(), "squad_to": rid},
                    {"role": "squad", "run_id": rid, "content": "", "at": now_iso()})
        await run_in_threadpool(runner.start, rid)
        return {"ok": True, "id": rid, "url": f"/squad/{rid}"}

    def chat_context(plan: dict) -> dict:
        """What the lead of the researcher's own squad learns about where the question was asked."""
        return {k: plan[k] for k in ("page_title", "page_context") if plan.get(k)}

    @app.get("/api/squads/{rid}/brief")
    def squad_brief(rid: int):
        """A compact view for the chat drawer's progress card."""
        run = get_run(rid)
        run["lead_model"] = model_label(run["lead_model"])
        names = member_labels_of(run)
        tasks = [{"key": x["key"], "member": names.get(x["member"], x["member"]), "title": x["title"], "status": x["status"],
                  **{k: x[k] for k in LIVE_TASK}, "model": model_label(x["model"])} for x in store.tasks(registry, rid)]
        pending = len(store.proposals(registry, rid, "pending"))
        return {"ok": True, "id": rid, "status": run["status"], "status_label": tr(STATUS.get(run["status"], run["status"])),
                "template_label": run_label(run["template"], run["params"]), "title": run["title"],
                "spent_usd": run["spent_usd"], "cap_usd": run["cap_usd"], "message": tr(run["message"]) if run["message"] else "",
                "tasks": tasks, "pending": pending, "now": now_iso(), "lead_label": names.get("lead", "lead"),
                **{k: run[k] for k in LIVE_RUN},
                "result_html": chat.page_links(md_html(run["result_md"])) if run["result_md"] else ""}

    # ---------------------------------------------------------------- squad settings: who uses which model
    def role_labels() -> dict[str, str]:
        out = {"lead": tr(str(roles.LEAD))}
        for t in roles.TEMPLATES.values():
            for k, m in t.members.items():
                out.setdefault(k, tr(str(m.label)))
        out.update({k:tr(name) for k,(name,_) in teams.ADDITIONAL_MEMBERS.items()})
        return out

    def all_labels() -> dict[str, str]:
        return {**role_labels(), **{a["key"]: a["name"] for a in teams.agents(registry)}}

    def role_uses() -> dict[str, list[str]]:
        uses: dict[str, list[str]] = {"lead": [tr(str(t.label)) for t in roles.TEMPLATES.values()]}
        for t in roles.TEMPLATES.values():
            for k in t.members:
                uses.setdefault(k, []).append(tr(str(t.label)))
        return uses

    @app.get("/squads/settings", response_class=HTMLResponse)
    async def squad_settings_page(request: Request):
        # Never wait for the subscription CLIs here: the window would look frozen. Show what is known
        # now and let the page reload itself once the background check has finished.
        roster = await run_in_threadpool(models.roster, config, True, True)
        probing = not models.probed()
        s = models.settings(config)
        labels = role_labels()
        warning = models.same_maker_warning(config, s)
        if warning:
            known = {m["key"]: m for m in roster}
            warning = tr(warning, vendor=(known.get(s["roles"]["critic"]["candidates"][0]["model"]) or {}).get("vendor", ""))
        estimates = []
        for t in roles.TEMPLATES.values():
            params = dict(t.params)
            if t.key == "check":
                params["question_ids"] = [1]
            est = await run_in_threadpool(runtime.estimate, config, t.key, params, 30)
            estimates.append({"label": tr(str(t.label)), **est})
        cards = store.scorecards(registry)
        names = all_labels()
        for c in cards:
            c["role_label"] = names.get(c["role"], c["role"])
        review = evaluate.latest(registry)
        return render(request, "squad_settings.html", roster=roster, s=s, role_order=models.ROLE_ORDER,
                      external_sources=models.EXTERNAL_SOURCES,
                      review=review, es=evaluate.eval_settings(config), review_due=evaluate.due(registry),
                      period=evaluate.PERIOD_DAYS,
                      role_labels=labels, role_uses=role_uses(), tiers={k: tr(str(v)) for k, v in models.TIERS.items()},
                      role_tiers=models.ROLE_TIERS, budgets={k: tr(str(v)) for k, v in models.BUDGETS.items()},
                      plan_efforts={k: tr(str(v)) for k, v in models.PLAN_EFFORTS.items()},
                      optional=sorted(models.OPTIONAL), templates=[{"key": t.key, "label": tr(str(t.label)),
                                                                     "members": list(t.members)} for t in roles.TEMPLATES.values()],
                      warning=warning, estimates=estimates, scorecards=cards, probing=probing)

    @app.post("/api/squads/settings")
    async def squad_settings_save(request: Request):
        local_only(request)
        body = await json_body(request)
        try:
            clean = await run_in_threadpool(models.validate, config, body)
        except ValueError as exc:
            return problem(exc)
        if (config.raw.get("squad") or {}).get("eval"):
            clean["eval"] = config.raw["squad"]["eval"]  # the model-review settings are saved separately
        config.raw["squad"] = clean
        config.save()
        return {"ok": True}

    @app.post("/api/squads/recommend")
    async def squad_recommend(request: Request):
        body = await json_body(request)
        rec = await run_in_threadpool(models.recommend, config, str(body.get("budget") or ""))
        return {"ok": True, "roles": rec}

    @app.get("/api/squads/models/probed")
    def squad_models_probed():
        return {"probed": models.probed()}

    @app.get("/api/models/excluded")
    def models_excluded(request: Request):
        """The "never use" list and the models that could still go on it (one row per model name)."""
        local_only(request)
        main = excluded_models.name_of(config.effective_llm().get("model") or "")
        rows = {}
        for m in models.roster(config, True, True):
            name = excluded_models.name_of(m["model"])
            if not m["main"] and name != main:
                rows.setdefault(name, {"name": m["model"], "vendor": m["vendor"]})
        return {"ok": True, "excluded": excluded_models.listed(config), "probing": not models.probed(),
                "options": sorted(rows.values(), key=lambda r: (r["vendor"], r["name"]))}

    @app.post("/api/models/excluded")
    async def models_exclude(request: Request):
        local_only(request)
        body = await json_body(request)
        key, action = str(body.get("model") or ""), body.get("action")
        try:
            if action == "add":
                name = excluded_models.add(config, key)
                registry.log("info", f"model excluded everywhere: {name}")
            elif action == "remove":
                excluded_models.remove(config, key)
                registry.log("info", f"model allowed again: {key}")
            else:
                raise ValueError("未知操作。")
        except ValueError as exc:
            return problem(exc)
        return {"ok": True, "excluded": excluded_models.listed(config)}

    @app.post("/api/squads/models/refresh")
    async def squad_models_refresh(request: Request):
        await json_body(request)
        models.forget()
        await run_in_threadpool(models.roster, config, True)
        return {"ok": True}


    # ---------------------------------------------------------------- two-week model review
    @app.post("/api/squads/review/settings")
    async def squad_review_settings(request: Request):
        local_only(request)
        body = await json_body(request)
        known = {m["key"]: m for m in await run_in_threadpool(models.roster, config)}
        evaluator = []
        for c in (body.get("evaluator") or [])[:3]:
            key, effort = str(c.get("model") or ""), str(c.get("effort") or "")
            if excluded_models.banned(config, key):
                continue
            if key not in known:
                return problem("有一个角色选了还没有配置好的模型，请重新检查订阅后再选。")
            evaluator.append({"model": key, "effort": effort if effort in known[key]["efforts"] else ""})
        sources = []
        for line in str(body.get("sources") or "").splitlines()[:12]:
            name, _, url = line.rpartition("|") if "|" in line else ("", "", line)
            url = url.strip()
            if url.startswith(("http://", "https://")):
                sources.append({"name": name.strip() or url, "url": url})
        squad = dict(config.raw.get("squad") or {})
        squad["eval"] = {"evaluator": evaluator, "sources": sources, "notes": str(body.get("notes") or "")[:20000],
                         "auto": bool(body.get("auto", True))}
        config.raw["squad"] = squad
        config.save()
        return {"ok": True}

    @app.post("/api/squads/review/start")
    async def squad_review_start(request: Request):
        local_only(request)
        await json_body(request)
        return {"ok": True, "id": evaluate.start(pipeline)}

    @app.get("/api/squads/review/latest")
    def squad_review_latest():
        rev = evaluate.latest(registry)
        return {"ok": True, "review": rev}

    @app.post("/api/squads/review/{rid}/decide")
    async def squad_review_decide(request: Request, rid: int):
        local_only(request)
        body = await json_body(request)
        try:
            res = await run_in_threadpool(evaluate.decide, config, registry, rid, str(body.get("role") or ""),
                                          str(body.get("action") or ""))
        except ValueError as exc:
            return problem(exc)
        return {"ok": True, **res}

    # ---------------------------------------------------------------- the researcher's own squads and members
    async def known_models() -> dict:
        return {m["key"]: m for m in await run_in_threadpool(models.roster, config, True)}

    def editor_common() -> dict:
        return {"tool_labels": {k: tr(str(v)) for k, v in teams.TOOL_LABELS.items()},
                "tool_kinds": {k: t.kind for k, t in squad_tools.TOOLS.items()},
                "scopes": teams.scope_options(registry, tr)}

    @app.get("/squads/team/{team_id}", response_class=HTMLResponse)
    @app.get("/squads/team/new", response_class=HTMLResponse)
    async def team_editor(request: Request, team_id: int | None = None, template: str = ""):
        if team_id is not None:
            team = teams.get_team(registry, team_id)
            if team is None:
                raise HTTPException(404, tr("没有这个小队。"))
        elif template in roles.TEMPLATES:
            team = teams.from_template(template, tr)
        else:
            team = {"name": "", "description": "", "scope": "", "lead_brief": "", "lead_models": [], "members": [],
                    "final_member": "", "template": ""}
        roster = await run_in_threadpool(models.roster, config, True)
        lib = library_view()
        return render(request, "squad_team.html", team=team, team_id=team_id, roster=roster, **{**lib, **editor_common()},
                      squad_defaults=models.settings(config))

    @app.post("/api/squads/teams")
    async def team_save(request: Request):
        local_only(request)
        body = await json_body(request)
        try:
            data = teams.clean_team(registry, body, await known_models(), lambda key: excluded_models.banned(config, key))
            tid = int(body["id"]) if str(body.get("id") or "").isdigit() else None
            tid = teams.save_team(registry, data, tid)
        except ValueError as exc:
            return problem(exc)
        return {"ok": True, "id": tid, "url": f"/squads/team/{tid}"}

    @app.post("/api/squads/teams/{team_id}/delete")
    async def team_delete(request: Request, team_id: int):
        local_only(request)
        await json_body(request)
        teams.delete_team(registry, team_id)
        return {"ok": True, "url": "/squads"}

    def team_snapshot(team: dict, team_id: int | None) -> dict:
        return teams.snapshot(registry, models.settings(config), team["members"], team["final_member"], team["name"],
                              team["description"], team["scope"], team["lead_brief"], team["lead_models"], team_id, tr)

    def team_params(team_id: int, body: dict) -> tuple[dict, str, str]:
        team = teams.get_team(registry, team_id)
        if team is None:
            raise ValueError("没有这个小队。")
        goal = str(body.get("goal") or "").strip()
        if not goal:
            raise ValueError("请写下这次要小队做什么。")
        if len(goal) > 2000:
            raise ValueError("目标太长了（最多 2000 字）。")
        defaults = models.settings(config)
        params = {"team": team_snapshot(team, team_id),
                  "parallel": max(1, min(runtime.MAX_PARALLEL, int(body.get("parallel") or defaults["parallel"])))}
        select_models(body, "team", params)
        return params, goal, team["name"] + "：" + goal.splitlines()[0][:60]

    def cap_from(body: dict) -> float:
        cap = float(body.get("cap_usd") if body.get("cap_usd") not in (None, "") else models.settings(config)["default_cap_usd"])
        if not 0 <= cap <= 50:
            raise ValueError("费用上限需要在 0–50 美元之间。")
        return cap

    @app.post("/api/squads/teams/{team_id}/estimate")
    async def team_estimate(request: Request, team_id: int):
        body = await json_body(request)
        try:
            params, _, _ = team_params(team_id, {**body, "goal": body.get("goal") or "-"})
        except (ValueError, TypeError) as exc:
            return problem(exc)
        return {"ok": True, **await run_in_threadpool(runtime.estimate, config, "team", params)}

    @app.post("/api/squads/teams/{team_id}/start")
    async def team_start(request: Request, team_id: int):
        require_run_access(request)
        body = await json_body(request)
        try:
            params, goal, title = team_params(team_id, body)
            cap = cap_from(body)
        except (ValueError, TypeError) as exc:
            return problem(exc)
        if request.state.remote:
            params["from_phone"] = True
        est = await run_in_threadpool(runtime.estimate, config, "team", params)
        rid = store.create_run(registry, "team", title, goal, params, cap, est["usd"])
        await run_in_threadpool(runner.start, rid)
        return {"ok": True, "id": rid, "url": f"/squad/{rid}"}

    @app.get("/squads/member/{key}", response_class=HTMLResponse)
    @app.get("/squads/member/new", response_class=HTMLResponse)
    async def member_editor(request: Request, key: str | None = None, base: str = ""):
        s = models.settings(config)
        if key is not None:
            member = teams.member_view(registry, key, s, tr)
            if member is None:
                raise HTTPException(404, tr("没有这个成员。"))
        elif base:
            b = teams.member_view(registry, base, s, tr)
            if b is None:
                raise HTTPException(404, tr("没有这个成员。"))
            member = {**b, "key": None, "builtin": False, "name": b["name"] + " " + tr("（副本）"),
                      "base": b["base"] or ""}
        else:
            member = {"key": None, "name": "", "description": "", "brief": "", "tools": list(roles.READ_LIB),
                      "max_steps": 6, "models": [], "base": "", "builtin": False}
        roster = await run_in_threadpool(models.roster, config, True)
        used_in = [t["name"] for t in teams.teams(registry) if member.get("key") and member["key"] in t["members"]]
        base_models = (s["roles"].get(member.get("base") or "") or {}).get("candidates") or []
        return render(request, "squad_member.html", member=member, roster=roster, used_in=used_in,
                      base_label=tr(str(teams.builtin_members()[member["base"]].label)) if member.get("base") else "",
                      base_models=base_models, **editor_common(), squad_defaults=s)

    @app.post("/api/squads/members")
    async def member_save(request: Request):
        local_only(request)
        body = await json_body(request)
        key = str(body.get("key") or "")
        if key and teams.get_agent(registry, key) is None:
            return problem("内置成员请在「小队设置」里修改，或者复制一份再改。")
        try:
            data = teams.clean_agent(body, await known_models(), lambda key: excluded_models.banned(config, key))
            key = teams.save_agent(registry, data, teams.get_agent(registry, key)["id"] if key else None)
        except ValueError as exc:
            return problem(exc)
        return {"ok": True, "key": key, "url": f"/squads/member/{key}"}

    @app.post("/api/squads/members/{key}/delete")
    async def member_delete(request: Request, key: str):
        local_only(request)
        await json_body(request)
        try:
            teams.delete_agent(registry, key)
        except ValueError as exc:
            return problem(exc)
        return {"ok": True, "url": "/squads"}

    @app.post("/api/squads/describe")
    async def squad_describe(request: Request):
        """Draft a one- or two-sentence description from the name and what the user wrote so far."""
        local_only(request)
        body = await json_body(request)
        name = str(body.get("name") or "").strip()[:60]
        if not name:
            return problem("名字不能为空")
        text = str(body.get("text") or "").strip()[:3000]
        kind = "team" if body.get("kind") == "team" else "member"
        from ..i18n import prose_language

        system = (f"You write the short description shown on a card in PaperMap, a researcher's literature library app. "
                  f"Describe what this {'team of research assistants' if kind == 'team' else 'research assistant'} is "
                  f"for in one or two plain sentences (at most 60 words), in {prose_language(config)}. No marketing "
                  'words. Return JSON: {"description": "..."}')
        user = f"NAME: {name}\n\nWHAT THE RESEARCHER WROTE ABOUT IT:\n{text or '(nothing yet)'}"

        def validate(d: dict) -> list[str]:
            return [] if isinstance(d.get("description"), str) and d["description"].strip() else ["description is required"]
        try:
            res = await run_in_threadpool(pipeline.llm.chat_json, system, user, validate, "squad_describe", None, 300)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            return problem(str(exc)[:300] or "请求失败")
        return {"ok": True, "description": res.data["description"].strip()[:500]}

    def solo_params(key: str, body: dict) -> tuple[dict, str]:
        s = models.settings(config)
        member = teams.member_view(registry, key, s, tr)
        if member is None:
            raise ValueError("没有这个成员。")
        scope = str(body.get("scope") or "")
        if not teams.valid_scope(registry, scope):
            raise ValueError("范围无效，请重新选择。")
        text = str(body.get("text") or "").strip()
        if not text or len(text) > 2000:
            raise ValueError("请写下要交给小队的问题（最多 2000 字）。")
        snap = teams.snapshot(registry, s, [key], key, member["name"], member.get("description", ""), scope, tr=tr)
        return {"team": snap}, text

    @app.post("/api/squads/members/{key}/chat")
    async def member_chat(request: Request, key: str):
        """Talk to one member on its own: its instructions, tools and models, no lead."""
        local_only(request)
        body = await json_body(request)
        try:
            params, text = solo_params(key, body)
            cap = cap_from(body)
        except (ValueError, TypeError) as exc:
            return problem(exc)
        est = await run_in_threadpool(runtime.estimate, config, "solo", params)
        if not body.get("confirm"):
            return {"ok": True, "preview": True, **est}
        title = params["team"]["members"][0]["label"] + "：" + text.splitlines()[0][:60]
        rid = store.create_run(registry, "solo", title, text, params, cap, est["usd"])
        await run_in_threadpool(runtime.ask_member, pipeline, rid, text)
        return {"ok": True, "id": rid, "url": f"/squad/{rid}"}
