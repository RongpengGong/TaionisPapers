"""Local workbench: agent contacts, direct / group rooms and optional file projects."""
from __future__ import annotations

import difflib
import json
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from .. import i18n
from ..workbench import claude_sdk, engines, files as project_files, icons, materials, office, snapshot, store
from ..workbench.acp import AcpError
from ..workbench.process import backend, diagnostic
from ..workbench.runner import Workbench, validate_members

TEXT_SUFFIXES = {".txt", ".md", ".csv", ".tsv", ".json", ".py", ".r", ".R", ".tex", ".bib", ".yaml", ".yml",
                 ".html", ".xml", ".js", ".css", ".sh", ".ipynb", ".log", ".rmd", ".qmd"}
DIFF_LIMIT = 400_000


def _is_text(path: Path) -> bool:
    if path.suffix.lower() in {s.lower() for s in TEXT_SUFFIXES}:
        return True
    try:
        with path.open("rb") as stream:
            head = stream.read(4096)
    except OSError:
        return False
    return b"\x00" not in head and bool(head)


def mount_workbench(app, config, registry, pipeline, render, json_body, reveal, check_csrf, csrf_token):
    bench = Workbench(config, registry, pipeline)
    app.state.workbench = bench

    def tr(message: str) -> str:
        return i18n.translate(i18n.config_language(config), str(message))

    def project_or_404(pid: int) -> dict:
        p = store.project(registry, pid)
        if p is None:
            raise HTTPException(404)
        return p

    def session_or_404(sid: int) -> dict:
        s = store.session(registry, sid)
        if s is None:
            raise HTTPException(404)
        return s

    def fail(exc) -> dict:
        return {"ok": False, "message": tr(diagnostic(str(exc)))}

    def summary():
        sessions = store.sessions(registry)
        for s in sessions:
            s["pending"] = len(bench.status(s["id"])["pending"]) if s["status"] == "running" else 0
        return {"sessions": sessions, "projects": store.projects(registry)}

    @app.get("/workbench", response_class=HTMLResponse)
    def workbench_page(request: Request, project: int = 0, session: int = 0):
        return render(request, "workbench.html", inbox={**summary(), "engines": engines.available(config),
                      "runtime": backend()}, project_id=project, session_id=session)

    @app.get("/api/workbench/inbox")
    def wb_inbox(refresh: bool = False):
        data = summary()
        if refresh:
            data["engines"] = engines.available(config)
        return data

    @app.get("/api/workbench/materials")
    def wb_materials(kind: str = "paper", q: str = "", offset: int = 0):
        try:
            return {"ok": True, **materials.search(config, registry, kind, q, offset)}
        except (ValueError, OSError) as exc:
            return fail(exc)

    @app.post("/api/workbench/materials/preview")
    async def wb_preview(request: Request):
        body = await json_body(request)
        try:
            data = await _run(materials.packet, config, registry, body.get("items"))
            return {"ok": True, **data}
        except (ValueError, OSError) as exc:
            return fail(exc)

    @app.get("/api/workbench/icons/{key}")
    def wb_icon(key: str):
        image = icons.native(key)
        if not image:
            raise HTTPException(404)
        return Response(image, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})

    @app.post("/api/workbench/agents/profile")
    async def wb_profile(request: Request):
        body = await json_body(request)
        p = engines.spec(config, body.get("id"))
        if not p.get("base"):
            raise HTTPException(404)
        return {"ok": True, "role": p.get("role", "")}

    @app.post("/api/workbench/agents")
    async def wb_agent(request: Request):
        body = await json_body(request)
        try:
            with bench.guard:
                key = str(body.get("id") or "")
                if key:
                    bench.invalidate([s["id"] for s in store.sessions(registry) if key in s["members"]])
                key = engines.change(config, body)
                if body.get("action") in ("save", "remove"):
                    registry.execute("DELETE FROM wb_command_rules WHERE member=?", (key,))
            return {"ok": True, "id": key, "engines": engines.available(config)}
        except (ValueError, OSError) as exc:
            return fail(exc)

    @app.post("/api/workbench/rooms")
    async def wb_room(request: Request):
        body = await json_body(request)
        try:
            members = validate_members(body.get("members"), config)
            pid = int(body.get("project") or 0)
            with bench.guard:
                if pid:
                    project_or_404(pid)
                else:
                    pid = store.chat_project(registry)
                sid = store.create_session(registry, pid, members[0], str(body.get("title") or "").strip(), members)
            return {"ok": True, "id": sid, "project": pid}
        except (ValueError, TypeError) as exc:
            return fail(exc)

    @app.post("/api/workbench/sessions/{sid}/edit")
    async def wb_room_edit(sid: int, request: Request):
        body = await json_body(request)
        try:
            with bench.guard:
                s = session_or_404(sid)
                members = validate_members(body.get("members", s["members"]), config)
                pid = int(body.get("project", s["project_id"]) or 0)
                if pid:
                    project_or_404(pid)
                else:
                    pid = store.chat_project(registry)
                title = str(body.get("title", s["title"]) or "").strip()[:200]
                bench.invalidate([sid])
                options = s["options"] if members == s["members"] and pid == s["project_id"] else {}
                store.set_session(registry, sid, title=title, project_id=pid, members=members,
                                  engine=members[0], options=options)
            return {"ok": True, "id": sid, "project": pid}
        except (ValueError, TypeError) as exc:
            return fail(exc)

    # ------------------------------------------------------------------ projects
    @app.post("/api/workbench/projects")
    async def wb_project_create(request: Request):
        body = await json_body(request)
        engine = body.get("engine") or "dsh"
        if not engines.dispatchable(config, engine):
            return fail("请选择有效的 Agent。")
        try:
            folders = body.get("folders") or []
            bench._folders({"chat_only": False, "folders": store._folders(folders)})
            pid = store.create_project(registry, body.get("name") or "", folders, engine,
                                       body.get("auto_approve") is True, body.get("choices") or {},
                                       library_access=body.get("library_access") is True, coding=body.get("coding") is True,
                                       checks=body.get("checks", ""))
        except ValueError as exc:
            return fail(exc)
        return {"ok": True, "id": pid}

    @app.get("/api/workbench/projects/{pid}")
    def wb_project(pid: int):
        p = project_or_404(pid)
        p["missing"] = [f for f in p["folders"] if not Path(f).is_dir()]
        return {"project": p, "sessions": store.sessions(registry, pid)}

    @app.post("/api/workbench/projects/{pid}")
    async def wb_project_update(pid: int, request: Request):
        body = await json_body(request)
        project_or_404(pid)
        if body.get("engine") is not None and not engines.dispatchable(config, body["engine"]):
            return fail("未知的引擎。")
        try:
            if body.get("folders") is not None:
                bench._folders({"chat_only": False, "folders": store._folders(body["folders"])})
            with bench.guard:
                bench.invalidate([s["id"] for s in store.sessions(registry, pid)])
                store.update_project(registry, pid, name=body.get("name"), folders=body.get("folders"),
                                     engine=body.get("engine"), auto_approve=body.get("auto_approve"),
                                     choices=body.get("choices"), library_access=body.get("library_access"),
                                     coding=body.get("coding"), checks=body.get("checks"))
        except ValueError as exc:
            return fail(exc)
        return {"ok": True}

    @app.post("/api/workbench/projects/{pid}/delete")
    async def wb_project_delete(pid: int, request: Request):
        await json_body(request)
        try:
            with bench.guard:
                if project_or_404(pid)["chat_only"]:
                    raise HTTPException(404)
                sids = [s["id"] for s in store.sessions(registry, pid)]
                bench.invalidate(sids)
                snaps = [Path(t["snapshot"]) for sid in sids for t in store.turns(registry, sid) if t["snapshot"]]
                store.delete_project(registry, pid)
            for snap in snaps:
                await _run(snapshot.remove, snap)
        except ValueError as exc:
            return fail(exc)
        return {"ok": True}

    def file_target(pid: int, folder: int, rel: str, *, directory: bool = False):
        p = project_or_404(pid)
        if not 0 <= folder < len(p["folders"]):
            raise HTTPException(404)
        try:
            root = bench._folders(p)[folder]
            return root, project_files.target(root, rel, directory=directory)
        except (IndexError, ValueError, OSError, RuntimeError) as exc:
            raise HTTPException(404) from exc

    @app.get("/api/workbench/projects/{pid}/files")
    def wb_files(pid: int, folder: int = 0, dir: str = ""):  # noqa: A002 - query name
        root, path = file_target(pid, folder, dir, directory=True)
        try:
            return {"items": project_files.listing(root, path)}
        except OSError as exc:
            raise HTTPException(404) from exc

    @app.get("/api/workbench/projects/{pid}/preview")
    def wb_file_preview(pid: int, folder: int, rel: str):
        root, path = file_target(pid, folder, rel)
        try:
            return project_files.preview(root, path)
        except (OSError, ValueError):
            return fail(project_files.UNSUPPORTED)

    @app.post("/api/workbench/office")
    async def wb_office(request: Request):
        check_csrf(request.headers.get("x-papermap-csrf", ""), csrf_token)
        length = request.headers.get("content-length", "")
        if not length.isdecimal() or len(length) > 10 or int(length) > office.MAX_FILE * 2 + 16_384:
            return fail(office.LIMIT)
        try:
            async with request.form(max_files=2, max_fields=0) as form:
                def process():
                    docs = []
                    for key in ("current", "before"):
                        file = form.get(key)
                        if not file and key == "before":
                            break
                        if not getattr(file, "filename", ""):
                            raise office.OfficeError(office.INVALID)
                        docs.append(office.preview(file.file.read(office.MAX_FILE + 1), Path(file.filename).suffix))
                    return {"ok": True, "document": docs[0],
                            "diff": office.compare(docs[1], docs[0]) if len(docs) == 2 else None}

                return await _run(process)
        except office.OfficeError as exc:
            return fail(exc)

    @app.get("/api/workbench/projects/{pid}/office")
    def wb_office_project(pid: int, folder: int, rel: str):
        if Path(rel).suffix.lower() not in office.SUFFIXES:
            raise HTTPException(404)
        root, path = file_target(pid, folder, rel)
        try:
            data = project_files.read(root, path, office.MAX_FILE)
            return {"ok": True, "document": office.preview(data, path.suffix)}
        except office.OfficeError as exc:
            return fail(exc)
        except OSError:
            return fail(office.INVALID)

    @app.post("/api/workbench/reveal")
    async def wb_reveal(request: Request):
        body = await json_body(request)
        _, target = file_target(int(body.get("project", 0)), int(body.get("folder", 0)), str(body.get("rel") or ""))
        reveal(target)
        return {"ok": True}

    @app.post("/api/workbench/claude")
    async def wb_claude(request: Request):
        body = await json_body(request)
        mode = body.get("mode")
        if mode is not None:
            if mode not in ("auto", "cli"):
                raise HTTPException(400)
            try:
                with bench.guard:
                    bench.invalidate([s["id"] for s in store.sessions(registry) if any(
                        engines.spec(config, k).get("base", k) == "claude" for k in s["members"])])
                    config.raw.setdefault("workbench", {})["claude_mode"] = mode
                    config.save()
            except (ValueError, OSError) as exc:
                return fail(exc)
        return {"ok": True, "mode": engines.settings(config).get("claude_mode", "auto"),
                "installed": bool(claude_sdk.interpreter())}

    @app.post("/api/workbench/engines/{engine}/health")
    async def wb_health(engine: str, request: Request):
        body = await json_body(request)
        if body.get("confirm") is not True:
            raise HTTPException(400)
        try:
            return {"ok": True, "elapsed_ms": await _run(bench.health, engine)}
        except (ValueError, AcpError) as exc:
            return fail(exc)

    @app.post("/api/workbench/engines/diagnostics")
    async def wb_engine_diagnostics(request: Request):
        await json_body(request)
        return {"ok": True, "models": await _run(bench.catalog.scan), "engines": engines.available(config)}

    @app.post("/api/workbench/engines/refresh")
    async def wb_refresh_models(request: Request):
        await json_body(request)
        return {"ok": True, "models": await _run(bench.refresh_catalog), "engines": engines.available(config)}

    @app.post("/api/workbench/engines/{engine}/options")
    async def wb_engine_options(engine: str, request: Request):
        body = await json_body(request)
        if not engines.dispatchable(config, engine):
            raise HTTPException(404)
        try:
            sid = body.get("session")
            data = await _run(bench.engine_options, engine, None, sid if isinstance(sid, int) else 0)
        except AcpError as exc:
            return fail(exc)
        return {"ok": True, **data}

    @app.post("/api/workbench/settings")
    async def wb_settings(request: Request):
        body = await json_body(request)
        command = str(body.get("custom_command") or "").strip()[:500]
        if command and not engines.parse_command(command):
            return fail("找不到可执行文件，请检查命令。")
        try:
            with bench.guard:
                bench.invalidate([s["id"] for s in store.sessions(registry) if "custom" in s["members"]])
                registry.execute("DELETE FROM wb_command_rules WHERE member='custom'")
                config.raw.setdefault("workbench", {})["custom_command"] = command
                config.save()
        except ValueError as exc:
            return fail(exc)
        return {"ok": True, "engines": engines.available(config)}

    # ------------------------------------------------------------------ sessions
    @app.post("/api/workbench/projects/{pid}/sessions")
    async def wb_session_create(pid: int, request: Request):
        await json_body(request)
        p = project_or_404(pid)
        return {"ok": True, "id": store.create_session(registry, pid, p["engine"])}

    @app.get("/api/workbench/sessions/{sid}")
    def wb_session(sid: int, after: int = 0):
        s = session_or_404(sid)
        s["options"] = bench.visible_options(s["options"])
        status = bench.status(sid)
        events, rev, more = store.event_page(registry, sid, after)
        data = {"session": s, "status": status, "events": events, "rev": rev, "more": more}
        if not after or any(e["kind"] in {"turn_end", "undo", "user"} for e in events):
            data["turns"] = [{**t, "prompt": t["prompt"][:160], "snapshot": bool(t["snapshot"])}
                             for t in store.turns(registry, sid)]
        return data

    @app.get("/api/workbench/sessions/{sid}/recovery")
    def wb_recovery(sid: int):
        s = session_or_404(sid)
        row = registry.query("SELECT id,status,prompt FROM wb_turns WHERE session_id=? ORDER BY id DESC LIMIT 1", (sid,))
        if s["status"] != "idle" or not row or row[0]["status"] != "interrupted":
            return {"ok": False}
        ev = registry.query("SELECT data FROM wb_events WHERE turn_id=? AND kind='user' LIMIT 1", (row[0]["id"],))
        targets = json.loads(ev[0]["data"]).get("targets", []) if ev else []
        return {"ok": True, "text": row[0]["prompt"], "targets": targets}

    @app.post("/api/workbench/sessions/{sid}/warm")
    async def wb_warm(sid: int, request: Request):
        await json_body(request)
        s = session_or_404(sid)
        # Reuse the isolated catalog probe, never the project or the live chat.
        if s["status"] == "idle" and len(s["members"]) == 1:
            key = s["members"][0]
            if key in {"codex", "claude", "dsh", "agy"} and engines.dispatchable(config, key):
                await _run(bench.engine_options, key)
        return {"ok": True}

    @app.post("/api/workbench/sessions/{sid}/connect")
    async def wb_connect(sid: int, request: Request):
        await json_body(request)
        session_or_404(sid)
        try:
            options = await _run(bench.connect, sid)
        except AcpError as exc:
            return fail(exc)
        return {"ok": True, "options": bench.visible_options(options)}

    @app.post("/api/workbench/sessions/{sid}/send")
    async def wb_send(sid: int, request: Request):
        body = await json_body(request)
        session_or_404(sid)
        try:
            sources = None
            if body.get("materials") is not None:
                digest = body.get("digest")
                if not isinstance(digest, str) or not digest:
                    return fail(materials.MISSING)
                sources = await _run(lambda: materials.packet(config, registry, body["materials"], verify=digest))
            access = body.get("access", "off")
            if access in ("full", "machine") and body.get("confirmed") != access:
                return fail("请确认本次授权。")
            turn = bench.send(sid, str(body.get("text") or "")[:100_000], body.get("targets"),
                              relay=body.get("relay") is True, sources=sources, access=access)
        except (ValueError, OSError) as exc:
            return fail(exc)
        return {"ok": True, "turn": turn}

    @app.post("/api/workbench/sessions/{sid}/stop")
    async def wb_stop(sid: int, request: Request):
        await json_body(request)
        bench.stop(sid)
        return {"ok": True}

    @app.post("/api/workbench/sessions/{sid}/models")
    async def wb_models(sid: int, request: Request):
        body = await json_body(request)
        session_or_404(sid)
        try:
            options = await _run(bench.select_models, sid, str(body.get("engine")), body.get("choices"))
        except (AcpError, ValueError) as exc:
            return fail(exc)
        return {"ok": True, "options": bench.visible_options(options)}

    @app.post("/api/workbench/sessions/{sid}/option")
    async def wb_option(sid: int, request: Request):
        body = await json_body(request)
        session_or_404(sid)
        try:
            options = await _run(bench.set_option, sid, str(body.get("config_id")), str(body.get("value")))
        except AcpError as exc:
            return fail(exc)
        return {"ok": True, "options": bench.visible_options(options)}

    @app.post("/api/workbench/approvals")
    async def wb_approvals(request: Request):
        body = await json_body(request)
        if type(body.get("remove")) is int:
            with bench.guard:
                registry.execute("DELETE FROM wb_command_rules WHERE id=?", (body["remove"],))
        return {"ok": True, **bench.approvals()}

    @app.post("/api/workbench/sessions/{sid}/permission")
    async def wb_permission(sid: int, request: Request):
        body = await json_body(request)
        option = body.get("option")
        ok = bench.answer(sid, int(body.get("event", 0)), str(option) if option else None,
                          remember=body.get("remember") is True)
        return {"ok": ok} if ok else fail("这个请求已经结束。")

    @app.post("/api/workbench/sessions/{sid}/delete")
    async def wb_session_delete(sid: int, request: Request):
        await json_body(request)
        try:
            with bench.guard:
                bench.invalidate([sid])
                snaps = [Path(t["snapshot"]) for t in store.turns(registry, sid) if t["snapshot"]]
                store.delete_session(registry, sid)
            for snap in snaps:
                await _run(snapshot.remove, snap)
        except ValueError as exc:
            return fail(exc)
        return {"ok": True}

    # ------------------------------------------------------------------ changes
    def turn_or_404(tid: int) -> dict:
        t = store.turn(registry, tid)
        if t is None:
            raise HTTPException(404)
        return t

    @app.get("/api/workbench/turns/{tid}/diff")
    def wb_diff(tid: int, folder: int, rel: str):
        t = turn_or_404(tid)
        if folder < 0 or Path(rel).is_absolute() or ".." in Path(rel).parts:
            raise HTTPException(404)
        if not t["snapshot"]:
            return {"kind": "none"}
        snap = Path(t["snapshot"])
        try:
            before = snapshot.original(snap, folder, rel)
            manifest_root = Path(snapshot._manifest(snap)["folders"][folder]["path"])  # noqa: SLF001
            now = snapshot._safe(manifest_root, rel)  # noqa: SLF001
        except (ValueError, IndexError, OSError):
            raise HTTPException(404) from None
        sides = [p for p in (before, now) if p is not None and p.exists()]
        if sides and Path(rel).suffix.lower() in office.SUFFIXES:
            try:
                a = office.read_file(before) if before in sides else None
                b = office.read_file(now) if now in sides else None
                return {"kind": "office", "document": b or a, "diff": office.compare(a, b)}
            except office.OfficeError as exc:
                return fail(exc)
            except OSError:
                return fail(office.INVALID)
        if any(not _is_text(p) for p in sides):
            return {"kind": "binary"}
        if any(p.stat().st_size > DIFF_LIMIT for p in sides):
            return {"kind": "large"}
        a = before.read_text("utf-8", "replace").splitlines() if before and before.exists() else []
        b = now.read_text("utf-8", "replace").splitlines() if now.exists() else []
        diff = list(difflib.unified_diff(a, b, "before", "after", lineterm="", n=2))
        return {"kind": "text", "diff": "\n".join(diff[2:])[:DIFF_LIMIT]}

    @app.post("/api/workbench/turns/{tid}/undo")
    async def wb_undo(tid: int, request: Request):
        body = await json_body(request)
        turn_or_404(tid)
        files = body.get("files")
        only = [(int(f[0]), str(f[1])) for f in files] if isinstance(files, list) else None
        try:
            done = await _run(bench.undo, tid, only)
        except (ValueError, OSError) as exc:
            return fail(exc)
        return {"ok": True, "restored": len(done)}

    return bench


async def _run(fn, *args):
    import anyio

    return await anyio.to_thread.run_sync(lambda: fn(*args))
