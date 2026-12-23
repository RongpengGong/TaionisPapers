"""Runs a squad: the lead plans a task board, members work through it in parallel, the writer's report
becomes the result. One worker per library (file lock), so two app windows never run the same squad.

The model protocol is plain JSON over ``chat_json`` (no provider-specific tool calling), so every
configured model works, including subscription CLIs. Each call is charged to the run; the run stops
at its cap. Follow-ups from the researcher reach the lead (or one member) on its next turn.
"""
from __future__ import annotations

import json
import logging
import math
import sqlite3
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import datetime

from ..jobs import _worker_lock
from ..llm import BudgetExceeded, LLMNotConfigured, PlanLimit, compute_cost
from ..registry import now_iso
from . import cite, roles, store, teams, tools
from . import messages as M
from . import models

log = logging.getLogger(__name__)

EFFORT_ORDER = ["minimal", "low", "medium", "high", "xhigh", "max"]
MAX_TASKS = 40
MAX_LEAD_TURNS = 12
MAX_CALLS = 200            # also bounds subscription runs, whose calls cost nothing here
DEFAULT_PARALLEL = 4
MAX_PARALLEL = 8
RATE_LIMIT_WAITS = (8, 20)  # seconds to wait before retrying a rate-limited subscription (then: next model)
FULL_STEPS = 2              # a member sees its last FULL_STEPS steps' tool results in full; older ones shortened
OLD_RESULT_CHARS = 700
NOTES_CHARS = 6000
HISTORY_CHARS = 45000
DONEISH = ("done", "error", "cancelled")
LANGS = {"zh": "Simplified Chinese (keep gene, method and software names in English)", "en": "English",
         "bilingual": "Simplified Chinese with key English terms in parentheses", "de": "German"}


class Stopped(Exception):
    pass


class CapReached(Exception):
    pass


LEAD_SYSTEM = """You lead a small team of research assistants inside Taionis Papers, a researcher's own literature library.
You do not read papers yourself: you plan the work as a task board, hand each task to one member, and decide when the team is done.

Reply with ONE JSON object:
{{"note": "one or two sentences to the researcher about the plan or what changed",
 "add_tasks": [{{"key": "short unique id such as s1 or r3", "member": "member key", "title": "short title",
               "instructions": "exactly what to do, with the paper ids (P#), question ids (Q#) or offsets involved",
               "blocked_by": ["keys of tasks that must finish first"], "final": false}}],
 "cancel_tasks": ["keys of queued tasks that are no longer needed"],
 "finish": false}}

Rules:
- Tasks run in parallel unless blocked_by says otherwise. Use blocked_by ONLY when a task needs another task's
  RESULT as its input; a task that can look things up on its own (search the library, read a card) starts at once.
- blocked_by may only name existing tasks or tasks listed earlier in the same reply.
- Exactly one task has "final": true, given to the '{final}' member and blocked by the work it summarises; its report is the team's result.
- At most {max_tasks} tasks in total. Do not repeat work that is already done; read the board.
- Size the team to the question. A narrow question (one fact, one figure, a yes/no about one paper) needs ONE
  reader task plus the final task; use more members only when the question really has several parts. The
  assignment below describes a full plan for a broad question; do not use every member just because they exist.
- After results come in you may add follow-up tasks (for example a second reader when a search found more papers).
- Set "finish": true only when every task is done, failed or cancelled and nothing more is worth doing.
- The researcher may send follow-up messages; follow them.
- Write note, titles and instructions in {lang}.

YOUR TEAM:
{roster}

THE ASSIGNMENT:
{brief}
"""

MEMBER_SYSTEM = """You are the '{member}' on a research team inside Taionis Papers, a researcher's own literature library.
{brief}

You work in steps. Each reply is ONE JSON object, either
{{"thought": "one short sentence for the researcher: what you do next and why",
 "notes": "optional: facts, page numbers and verbatim quotes from the results you just saw that you will need later",
 "actions": [{{"tool": "tool name", "args": {{...}}}}], "done": false}}
(one to four tool calls; you see their results in the next step), or, when your task is complete,
{{"thought": "one short sentence: what your report concludes", "done": true, "result": {{"summary": "your report in Markdown"}}}}

TOOLS:
{catalog}

Rules:
- Only state what tools showed you. Cite library papers as [P#], excerpts as [E#], candidates as [C#], outside works as [W#].
- [J…] markers are the researcher's own jots (ideas, plans, open questions), not evidence. Cite one only to relate
  findings to what the researcher was thinking ("this bears on your idea that … [J3f9a1c2e]"), never to support a finding.
- Tools that start with propose_ only file a suggestion for the researcher; they change nothing by themselves.
- Stay within your task; do not do other members' work.
- Tool results from more than {full_steps} steps ago are shortened in later steps. Copy anything you will quote or
  cite (with [P#] and p.N) into "notes"; your notes are kept and shown to you every step.
- Write thought and your report in {lang}; keep quotations in their original language. The thought is shown live
  to the researcher while you work: plain words, no paper ids, at most about 25 words.
"""


def _lang(config) -> str:
    return LANGS.get(config.output_language, LANGS["zh"])


# ------------------------------------------------------------------ cost estimate
def role_calls(template: str, params: dict, available: int = 0) -> dict[str, int]:
    """Rough number of model calls per role for one run (lead included)."""
    if template == "review":
        calls = {"searcher": 6, "reader": params.get("max_papers", 8) * 4, "critic": 5, "writer": 3}
    elif template == "check":
        q = len(params.get("question_ids") or [1])
        calls = {"searcher": 5 * q, "reader": params.get("max_papers", 6) * 5 * q, "critic": 5 * q, "writer": 4}
    elif template == "deep":
        calls = {"reader": 14, "critic": 6, "connector": 8, "writer": 4}
    else:
        n = min(params.get("limit", 30), available) if available else params.get("limit", 30)
        calls = {"screener": math.ceil(max(n, 1) / 10) * 4, "writer": 2}
    return {"lead": 3, **calls}


def resolve(config, template: str, params: dict) -> tuple[roles.Template, dict]:
    """The team a run uses and the squad settings it runs with. Built-in squads come from
    ``roles``; the researcher's own squads and single-member chats ('team' / 'solo') from the
    snapshot stored with the run."""
    s = models.settings(config)
    if template in ("team", "solo"):
        snap = params["team"]
        t, s = teams.template_of(snap), teams.role_settings(s, snap)
    else:
        t = roles.configured(template, s)
    for role, key in params.get("run_models", {}).items():
        s["roles"][role]["candidates"] = [{"model": key, "effort": ""}]
    return t, s


def estimate(config, template: str, params: dict, available: int = 0) -> dict:
    """Calls and money per model: paid models in dollars, subscriptions in calls (their quota)."""
    t, s = resolve(config, template, params)
    picker = models.RoleModels(config, s)
    by: dict[str, dict] = {}
    usd = 0.0
    total = 0
    calls = (teams.estimate_calls(params["team"], template == "solo") if template in ("team", "solo")
             else role_calls(template, params, available))
    for role, n in calls.items():
        if role != "lead" and role not in t.members:
            continue
        pick = picker.pick(role)
        eff = pick["eff"] or config.effective_llm()
        ch = models.vendor_channel(pick, config)
        cost = n * compute_cost(eff, 5000 if role == "lead" else 9000, 900)
        row = by.setdefault(ch["label"], {"label": ch["label"], "calls": 0, "usd": 0.0, "billing": ch["billing"], "roles": []})
        row["calls"] += n
        row["usd"] = round(row["usd"] + cost, 4)
        row["roles"].append(role)
        usd += cost
        total += n
    rows = sorted(by.values(), key=lambda r: -r["calls"])
    return {"calls": total, "usd": round(usd, 4), "by_model": rows,
            "subscription": all(r["billing"] == "subscription" for r in rows),
            "model": config.effective_llm().get("model", ""), "template": template}


# ------------------------------------------------------------------ the worker
class SquadRunner:
    def __init__(self, pipeline):
        self.pipeline = pipeline

    @property
    def registry(self):
        return self.pipeline.registry

    def recover(self) -> None:
        """App start: interrupted runs continue where they stopped (finished tasks are kept)."""
        store.ensure_schema(self.registry)
        self.schedule()

    def start(self, run_id: int) -> None:
        store.set_run(self.registry, run_id, status="queued", message="")
        self.schedule()

    def schedule(self) -> None:
        store.ensure_schema(self.registry)
        lock = None
        try:
            with self.registry.transaction() as db:
                lock = _worker_lock(self.registry.db_path, "squad")
                if lock:
                    # We own the worker: anything 'running' belonged to a process that is gone.
                    # A lost provider reply may already be billed. Wait for explicit approval in that case.
                    db.execute("""UPDATE squad_runs SET status='stopped', message=?, updated_at=?
                        WHERE status='running' AND (lead_since!='' OR EXISTS (
                        SELECT 1 FROM squad_tasks t WHERE t.run_id=squad_runs.id AND t.status='running'
                        AND t.busy_since!=''))""", (M.INTERRUPTED, now_iso()))
                    db.execute("UPDATE squad_runs SET status='queued', updated_at=? WHERE status='running'", (now_iso(),))
                    db.execute("UPDATE squad_runs SET status='stopped', updated_at=? WHERE status='stopping'", (now_iso(),))
                    db.execute("UPDATE squad_tasks SET status='queued' WHERE status='running' AND run_id IN "
                               "(SELECT id FROM squad_runs WHERE status IN ('queued','stopped'))")
                    db.execute("UPDATE squad_tasks SET busy_since='', busy='' WHERE busy_since!=''")
                    db.execute("UPDATE squad_runs SET lead_since='', lead_busy='' WHERE lead_since!=''")
                    if not db.execute("SELECT 1 FROM squad_runs WHERE status='queued' LIMIT 1").fetchone():
                        lock.close()
                        lock = None
            if lock:
                threading.Thread(target=self._work, args=(lock,), name="squad", daemon=True).start()
                lock = None
        finally:
            if lock:
                lock.close()

    def _work(self, lock) -> None:
        try:
            while True:
                with self.registry.transaction() as db:
                    row = db.execute("SELECT id FROM squad_runs WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
                    if row is None:
                        lock.close()
                        return
                    db.execute("UPDATE squad_runs SET status='running', message='', started_at=?, updated_at=? "
                               "WHERE id=?", (now_iso(), now_iso(), row["id"]))
                self.execute(row["id"])
        except sqlite3.ProgrammingError as exc:  # the library was closed under us (app exit, tests)
            if "closed database" not in str(exc).lower():
                log.exception("squad worker failed")
        except Exception:  # noqa: BLE001 - never kill the app over a squad
            log.exception("squad worker failed")
        finally:
            lock.close()

    def execute(self, run_id: int) -> None:
        reg = self.registry
        try:
            Squad(self.pipeline, run_id).run()
        except Stopped:
            store.set_run(reg, run_id, status="stopped", message=M.STOPPED)
            store.log(reg, run_id, "system", "note", M.STOPPED_NOTE)
        except CapReached:
            store.set_run(reg, run_id, status="stopped", message=M.CAPPED)
            store.log(reg, run_id, "system", "note", M.CAPPED_NOTE)
        except (BudgetExceeded, LLMNotConfigured) as exc:
            store.set_run(reg, run_id, status="error", message=str(exc)[:500])
            store.log(reg, run_id, "system", "error", str(exc)[:2000])
        except Exception as exc:  # noqa: BLE001
            log.exception("squad run %s failed", run_id)
            store.set_run(reg, run_id, status="error", message=f"{type(exc).__name__}: {exc}"[:500])
            store.log(reg, run_id, "system", "error", f"{type(exc).__name__}: {exc}"[:2000])
            reg.log("error", f"Squad run #{run_id} failed: {exc}")


# ------------------------------------------------------------------ one run
class Squad:
    def _jot_label(self) -> str:
        return {"zh-TW": "隨筆", "en": "Jot", "de": "Notiz"}.get(getattr(self.config, "content_language", "zh"), "随笔")

    def __init__(self, pipeline, run_id: int):
        self.pipeline = pipeline
        self.reg = pipeline.registry
        self.config = pipeline.config
        self.llm = pipeline.llm
        self.run_id = run_id
        self.info = store.get_run(self.reg, run_id)
        self.t, self.s = resolve(self.config, self.info["template"], self.info["params"])
        self.params = {**self.t.params, **self.info["params"]}
        self.solo = self.info["template"] == "solo"
        self.scope_ids = (self.params.get("team") or {}).get("scope_ids")
        self.models = models.RoleModels(self.config, self.s)
        self.clients: dict[str, object] = {}
        self.abort: Exception | None = None

    # -- guards
    def guard(self) -> None:
        if self.abort is not None:
            raise self.abort
        run = store.get_run(self.reg, self.run_id)
        if run["status"] == "stopping":
            raise Stopped()
        if run["cap_usd"] > 0 and run["spent_usd"] >= run["cap_usd"]:
            raise CapReached()
        if run["calls"] >= min(MAX_CALLS * 5, int(self.s.get("max_calls") or MAX_CALLS)):
            raise CapReached()

    def _client(self, pick: dict):
        if pick["eff"] is None:
            return None
        if pick["key"] not in self.clients:
            from ..llm import make_client

            self.clients[pick["key"]] = make_client(pick["eff"], float(self.config.llm.get("timeout_s", 180)))
        return self.clients[pick["key"]]

    def _effort_capped(self, pick: dict, cap: str) -> dict | None:
        """``pick``'s connection with its reasoning effort lowered to ``cap`` when it is set higher
        and the model offers ``cap``; otherwise ``pick['eff']`` unchanged."""
        if cap not in EFFORT_ORDER:
            return pick["eff"]
        eff = pick["eff"] if pick["eff"] is not None else self.config.effective_llm()
        cur = eff.get("reasoning_effort") or ""
        if cur not in EFFORT_ORDER or EFFORT_ORDER.index(cur) <= EFFORT_ORDER.index(cap):
            return pick["eff"]
        offered = next((c.get("efforts") or [] for c in models.choices(self.config) if c["key"] == pick["key"]), [])
        return {**eff, "reasoning_effort": cap} if cap in offered else pick["eff"]

    def _busy(self, key: str, what: str, label: str = "") -> None:
        """Show that ``key`` (a task, or '' for the lead) now waits on a model doing ``what``; '' clears it."""
        since = now_iso() if what else ""
        try:
            if key:
                cols = {"busy_since": since, "busy": what}
                if what:
                    cols["model"] = label
                store.set_task(self.reg, self.run_id, key, **cols)
            else:
                store.set_run(self.reg, self.run_id, lead_since=since, lead_busy=what,
                              **({"lead_model": label} if what else {}))
        except sqlite3.ProgrammingError:  # library closed under us
            pass

    def ask(self, system: str, user: str, validate, purpose: str, key: str, role: str = "lead",
            busy: str = "think", effort_cap: str = ""):
        """One model call for ``role``. If its model fails (signed out, quota, removed, unusable
        replies), the next candidate takes over for the rest of the run, ending with the main model.
        While waiting, the task (or the lead) shows as busy with ``busy`` since now."""
        waits = 0
        while True:
            self.guard()
            pick = self.models.pick(role)
            if self.params.get("from_phone") and (pick["eff"] or self.config.effective_llm()).get("provider") in ("claude_cli", "chatgpt_plan"):
                raise ValueError("请为手机委托的成员选择可用的 API 或 Antigravity 模型。")
            eff = self._effort_capped(pick, effort_cap) if effort_cap else pick["eff"]
            label = pick["label"] or M.MAIN_MODEL
            if eff is not pick["eff"] and eff and pick["label"]:
                label = pick["label"].rsplit(" · ", 1)[0] + f" · {eff['reasoning_effort']}"
            self._busy(key, busy, label)
            try:
                with self.models.gate(pick["provider"]):
                    res = self.llm.chat_json(system, user, validate, purpose=purpose, max_tokens=4000,
                                             eff=eff, client=self._client(pick))
            except PlanLimit as exc:  # the subscription's own limit, not the researcher's budget
                if exc.transient and waits < len(RATE_LIMIT_WAITS):
                    delay = RATE_LIMIT_WAITS[waits]
                    waits += 1
                    store.log(self.reg, self.run_id, role, "wait", f"{label}：{exc}", key, {"seconds": delay})
                    self._busy(key, "wait", label)
                    self._pause(delay)
                    continue
                if pick["key"] == "main" and pick["eff"] is None:
                    raise
                self.models.fail(pick["key"])
                nxt = self.models.pick(role)
                store.log(self.reg, self.run_id, role, "fallback", f"{pick['label'] or pick['key']} → "
                          f"{nxt['label'] or M.MAIN_MODEL}", key, {"error": str(exc)[:300]})
                waits = 0
                continue
            except (BudgetExceeded, Stopped, CapReached):
                raise
            except Exception as exc:  # noqa: BLE001 - try the next model of this role
                if pick["key"] == "main" and pick["eff"] is None:
                    raise
                self.models.fail(pick["key"])
                nxt = self.models.pick(role)
                store.log(self.reg, self.run_id, role, "fallback", f"{pick['label'] or pick['key']} → "
                          f"{nxt['label'] or M.MAIN_MODEL}", key, {"error": f"{type(exc).__name__}: {exc}"[:300]})
                continue
            finally:
                self._busy(key, "")
            channel = models.vendor_channel(pick, self.config)
            store.add_cost(self.reg, self.run_id, key, res.cost_usd, channel)
            if isinstance(self.abort, Stopped) or self._stopping():
                raise Stopped()  # stopped while this call was out: its answer is not used
            return res

    def _stopping(self) -> bool:
        try:
            return (store.get_run(self.reg, self.run_id) or {}).get("status") == "stopping"
        except sqlite3.ProgrammingError:
            return True

    def _pause(self, seconds: float) -> None:
        """Sleep, but give up at once when the researcher stops the run."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.guard()
            time.sleep(min(1.0, end - time.monotonic()))

    # -- main loop
    def run(self) -> None:
        reg = self.reg
        if not store.tasks(reg, self.run_id) and not self.solo:
            store.log(reg, self.run_id, "system", "note", M.STARTED)
            self.lead_turn()
        parallel = int(self.params.get("parallel") or self.s.get("parallel") or DEFAULT_PARALLEL)
        running: dict[Future, str] = {}
        pool = ThreadPoolExecutor(max_workers=min(parallel, MAX_PARALLEL), thread_name_prefix="squad-member")
        try:
            while True:
                if self.abort is None:
                    try:
                        self.guard()
                    except (Stopped, CapReached) as exc:
                        self.abort = exc
                if self.abort is not None:
                    if running and isinstance(self.abort, Stopped):
                        # do not wait for calls still out: their tasks start over when the run resumes,
                        # and their answers are thrown away when they arrive (see ask)
                        for key in running.values():
                            store.set_task(reg, self.run_id, key, status="queued", busy_since="", busy="")
                        running.clear()
                    if running:
                        wait(list(running))
                        self._collect(running, all_done=True)
                    raise self.abort
                if not self.solo and store.pending_messages(reg, self.run_id, "lead"):
                    self.lead_turn()
                board = store.tasks(reg, self.run_id)
                status = {t["key"]: t["status"] for t in board}
                ready = [t for t in board if t["status"] == "queued" and t["key"] not in running.values()
                         and all(status.get(d, "done") in DONEISH for d in t["blocked_by"])]
                for task in ready[: max(0, parallel - len(running))]:
                    store.set_task(reg, self.run_id, task["key"], status="running")
                    running[pool.submit(self.member_task, task)] = task["key"]
                if running:
                    wait(list(running), timeout=1.5, return_when=FIRST_COMPLETED)
                    self._collect(running)
                    continue
                queued = [t for t in board if t["status"] == "queued"]
                if queued:  # blocked by something that can never finish (should not happen): release them
                    for t in queued:
                        store.set_task(reg, self.run_id, t["key"], blocked_by_json="[]")
                    continue
                if self.solo:
                    break
                run = store.get_run(reg, self.run_id)
                if run["lead_turns"] >= MAX_LEAD_TURNS or self._report_is_last(board):
                    break
                added, finish = self.lead_turn(wave_end=True)
                if finish or not added:
                    break
        finally:
            pool.shutdown(wait=not isinstance(self.abort, Stopped), cancel_futures=True)
        self.finalize()

    @staticmethod
    def _report_is_last(board: list[dict]) -> bool:
        """The final report is written and nothing finished after it: the lead has nothing left to
        review (follow-ups from the researcher still reach it at the top of the loop)."""
        final = [t for t in board if t["final"] and t["status"] == "done"]
        if not final:
            return False
        at = final[-1].get("finished_at") or ""
        return bool(at) and all((t.get("finished_at") or "") <= at for t in board if t["status"] == "done")

    def _collect(self, running: dict[Future, str], all_done: bool = False) -> None:
        for fut in [f for f in running if f.done()]:
            key = running.pop(fut)
            exc = fut.exception()
            if exc is None:
                continue
            if isinstance(exc, (Stopped, CapReached, BudgetExceeded, LLMNotConfigured)):
                store.set_task(self.reg, self.run_id, key, status="queued")  # resumes from scratch later
                if self.abort is None:
                    self.abort = exc
            else:
                store.set_task(self.reg, self.run_id, key, status="error", result={"summary": f"失败：{exc}"})
                store.log(self.reg, self.run_id, key, "error", f"{type(exc).__name__}: {exc}"[:2000], key)

    # -- the lead
    def _board_text(self) -> str:
        lines = []
        for t in store.tasks(self.reg, self.run_id):
            line = (f"- {t['key']} [{t['status']}] {t['member']}{' (final)' if t['final'] else ''}: {t['title']}"
                    + (f" (after {', '.join(t['blocked_by'])})" if t["blocked_by"] else ""))
            if t["result"] and t["result"].get("summary"):
                line += "\n    RESULT: " + t["result"]["summary"][:1500].replace("\n", "\n    ")
            lines.append(line)
        return "\n".join(lines) or "(empty: plan the work)"

    def _scope_text(self) -> str:
        snap = self.params.get("team") or {}
        if not snap.get("scope"):
            return ""
        ids = snap.get("scope_ids") or []
        if not ids:
            return f"SCOPE: {snap.get('scope_label', '')} (no library papers in it yet)."
        rows = self.reg.query(f"SELECT id, title, first_author, year FROM papers WHERE status='done' AND id IN "
                              f"({','.join('?' * len(ids[:60]))}) ORDER BY year DESC", tuple(ids[:60]))
        lines = [f"[P{r['id']}] {r['first_author'] or '?'} {r['year'] or ''} — {r['title']}" for r in rows]
        more = f"\n(and {len(ids) - 60} more; list_papers shows them)" if len(ids) > 60 else ""
        q = ""
        if snap["scope"].startswith("q:"):
            row = self.reg.one("SELECT id, title FROM evidence_questions WHERE id=?", (int(snap["scope"][2:]),))
            q = f" The research question is Q{row['id']}: {row['title']} (use question_evidence)." if row else ""
        return (f"SCOPE: {snap.get('scope_label', '')}. Work with these library papers unless the researcher says "
                f"otherwise (list_papers and search_library are limited to them by default).{q}\n" + "\n".join(lines) + more)

    def _brief(self) -> str:
        p = self.params
        if self.info["template"] == "team":
            snap = p["team"]
            parts = [f"Goal: the researcher's goal above, worked on by the team '{snap['name']}'."]
            if snap.get("description"):
                parts.append(f"What this team is for: {snap['description']}")
            parts.append("How the researcher wants the work split (follow it as far as the goal allows):\n"
                         + snap["lead_brief"] if snap.get("lead_brief") else
                         "Plan sensibly: find the relevant material first, let members work on independent parts in "
                         "parallel, have the work checked where a member can do that, and end with the final task.")
            parts.append(self._scope_text())
            return "\n\n".join(x for x in parts if x)
        extra = {
            "max_papers": p.get("max_papers", 8),
            "external": "Also search outside literature (external_search)." if p.get("external", True)
            else "Do not search outside the library.",
            "questions": "; ".join(f"Q{q['id']}: {q['title']}" for q in self.reg.query(
                f"SELECT id, title FROM evidence_questions WHERE id IN ({','.join('?' * len(p.get('question_ids') or []))})",
                tuple(p.get("question_ids") or []))) if p.get("question_ids") else "",
            "limit": p.get("limit", 30),
            "paper": self._paper_label(p.get("paper_id")),
            "scope": (f"Focus on the library papers of the field '{p['field']}' (list_papers with field=\"{p['field']}\")."
                      if p.get("field") else ""),
            "available": p.get("available", "?"),
        }
        return self.t.lead_brief.format(**extra)

    def _paper_label(self, pid) -> str:
        row = self.reg.get_paper(int(pid)) if pid else None
        return f"[P{row['id']}] {row['title']} ({row['first_author'] or '?'} {row['year'] or ''})" if row else ""

    def lead_turn(self, wave_end: bool = False) -> tuple[int, bool]:
        reg = self.reg
        board = store.tasks(reg, self.run_id)
        have = {t["key"] for t in board}
        has_final = any(t["final"] and t["status"] != "cancelled" for t in board)
        members = set(self.t.members)

        def validate(d: dict) -> list[str]:
            new, seen = [], set(have)
            final_count = int(has_final)
            for x in d.get("add_tasks") or []:
                if not isinstance(x, dict):
                    return ["each item of add_tasks must be an object"]
                key = str(x.get("key", "")).strip()[:20]
                if not key or key in seen:
                    return [f"task key '{key}' is empty or already used"]
                if x.get("member") not in members:
                    return [f"member must be one of {sorted(members)}"]
                deps = [str(k) for k in (x.get("blocked_by") or []) if str(k) in seen]
                final = bool(x.get("final"))
                if final:
                    final_count += 1
                    if x["member"] != self.t.final_member:
                        return [f"the final task must go to '{self.t.final_member}'"]
                seen.add(key)
                new.append({"key": key, "member": x["member"], "title": str(x.get("title", "")).strip()[:200] or key,
                            "instructions": str(x.get("instructions", "")).strip()[:3000], "blocked_by": deps,
                            "final": final})
            if final_count > 1:
                return ["only one task may be final"]
            if len(have) + len(new) > MAX_TASKS:
                return [f"at most {MAX_TASKS} tasks in total"]
            d["add_tasks"] = new
            d["cancel_tasks"] = [str(k) for k in (d.get("cancel_tasks") or []) if str(k) in have]
            d["finish"] = bool(d.get("finish"))
            d["note"] = str(d.get("note", "")).strip()[:1000]
            return []

        msgs = store.take_messages(reg, self.run_id, "lead")
        run = store.get_run(reg, self.run_id)
        cap = f"${run['cap_usd']:.2f}" if run["cap_usd"] > 0 else "none"
        user = "\n".join([
            f"GOAL FROM THE RESEARCHER: {run['goal'] or '(see assignment)'}",
            f"MONEY SPENT SO FAR: ${run['spent_usd']:.3f} of cap {cap}",
            *(["", f"THE RESEARCHER ASKED THIS WHILE LOOKING AT THE PAGE \"{self.params.get('page_title', '')}\":",
               str(self.params["page_context"])[:4000]] if self.params.get("page_context") else []),
            "", "LIBRARY:", tools.library_overview(tools.Ctx(self.pipeline, self.run_id), {})[:6000],
            "", "TASK BOARD:", self._board_text(),
            *(["", "FOLLOW-UP MESSAGES FROM THE RESEARCHER (newest last):"] + [f"- {m}" for m in msgs] if msgs else []),
            "", ("All current tasks have finished. Add follow-up tasks if they are clearly worth it, otherwise "
                 "set finish to true." if wave_end else "Plan or adjust the board."),
        ])
        system = LEAD_SYSTEM.format(final=self.t.final_member, max_tasks=MAX_TASKS, lang=_lang(self.config),
                                    roster=roles.roster(self.t), brief=self._brief())
        first = not board
        res = self.ask(system, user, validate, "squad_lead", "", "lead", busy="review" if board else "plan",
                       effort_cap=str(self.s.get("plan_effort") or "") if first else "")
        d = res.data
        for x in d["add_tasks"]:
            store.add_task(reg, self.run_id, x["key"], x["member"], x["title"], x["instructions"], x["blocked_by"], x["final"])
        for k in d["cancel_tasks"]:
            reg.execute("UPDATE squad_tasks SET status='cancelled', updated_at=? WHERE run_id=? AND key=? "
                        "AND status='queued'", (now_iso(), self.run_id, k))
        reg.execute("UPDATE squad_runs SET lead_turns=lead_turns+1 WHERE id=?", (self.run_id,))
        summary = d["note"] or (M.PLANNED if d["add_tasks"] else "")
        store.log(reg, self.run_id, "lead", "plan", summary, "", {
            "added": [{k: x[k] for k in ("key", "member", "title")} for x in d["add_tasks"]],
            "cancelled": d["cancel_tasks"], "finish": d["finish"]})
        return len(d["add_tasks"]), d["finish"]

    # -- members
    def member_task(self, task: dict) -> None:
        reg = self.reg
        member = self.t.members.get(task["member"])
        if member is None:
            store.set_task(reg, self.run_id, task["key"], status="error", result={"summary": "unknown member"})
            return
        ctx = tools.Ctx(self.pipeline, self.run_id, task["key"], member.key, self.scope_ids)
        system = MEMBER_SYSTEM.format(member=member.key, brief=member.brief, catalog=tools.catalog(member.tools),
                                      lang=_lang(self.config), full_steps=FULL_STEPS)
        board = {t["key"]: t for t in store.tasks(reg, self.run_id)}
        inputs = []
        full = bool(self.s.get("handoff_quotes", True))
        for dep in task["blocked_by"]:
            t = board.get(dep)
            if t and t["result"] and t["result"].get("summary"):
                block = f"### {dep} ({t['member']}): {t['title']}\n{t['result']['summary'][:15000 if full else 4000]}"
                if full:  # the verbatim quotes this teammate filed travel unabridged
                    quotes = [p["payload"] for p in store.proposals(reg, self.run_id) if p["task_key"] == dep
                              and p["kind"] == "evidence"]
                    if quotes:
                        block += "\nVERBATIM QUOTES THIS TEAMMATE FILED:\n" + "\n".join(
                            f"- [P{q['paper_id']}] p.{q['page'] + 1}: \"{q['quote']}\"" for q in quotes[:20])
                inputs.append(block)
        start_step, history, jot = store.resume_point(reg, self.run_id, task["key"])

        def validate(d: dict) -> list[str]:
            if d.get("done"):
                res = d.get("result")
                if not isinstance(res, dict) or not isinstance(res.get("summary"), str) or not res["summary"].strip():
                    return ["when done is true, result.summary must be a non-empty string"]
                return []
            acts = d.get("actions")
            if not isinstance(acts, list) or not acts:
                return ["give 1-4 actions, or set done to true with result.summary"]
            ok = [a for a in acts if isinstance(a, dict) and isinstance(a.get("tool"), str)][:4]
            if not ok:
                return ["each action needs a 'tool' name and an 'args' object"]
            d["actions"] = ok
            return []

        store.log(reg, self.run_id, member.key, "start", task["title"], task["key"])
        store.set_task(reg, self.run_id, task["key"], max_steps=member.max_steps, thought="")
        if start_step:
            store.log(reg, self.run_id, "system", "note", M.RESUMED, task["key"], {"step": start_step})
        for step in range(start_step, member.max_steps):
            notes = store.instructions(reg, self.run_id, task["key"])
            last = step == member.max_steps - 1
            user = self._member_prompt(task, inputs, notes, history, step, member.max_steps, last, jot)
            res = self.ask(system, user, validate, f"squad_{member.key}", task["key"], member.key,
                           busy="write" if last else "think")
            d = res.data
            thought = " ".join(str(d.get("thought") or "").split())[:300]
            store.set_task(reg, self.run_id, task["key"], steps=step + 1, thought=thought)
            if thought:
                store.log(reg, self.run_id, member.key, "think", thought, task["key"])
            if d.get("done"):
                summary = d["result"]["summary"].strip()
                store.set_task(reg, self.run_id, task["key"], status="done", result={"summary": summary[:20000]},
                               finished_at=now_iso())
                store.log(reg, self.run_id, member.key, "result", summary[:4000], task["key"])
                return
            if last:
                break
            more = str(d.get("notes") or "").strip()
            if more:
                jot = (jot + "\n" + more).strip()[-NOTES_CHARS:]
            for a in d["actions"]:
                obs = tools.call(ctx, a["tool"], a.get("args") or {}, member.tools)
                brief = json.dumps(a.get("args") or {}, ensure_ascii=False)[:300]
                store.log(reg, self.run_id, member.key, "action", f"{a['tool']} {brief}", task["key"],
                          {"observation": obs[:1500]})
                history.append((f"{a['tool']}({brief})", obs, step))
            # Keep recent tool results in full and bound the older observations just as the prompt does.
            saved = [(call, obs if at > step - FULL_STEPS else obs[:OLD_RESULT_CHARS], at)
                     for call, obs, at in history]
            store.save_point(reg, self.run_id, task["key"], step + 1, saved, jot)
        summary = "（步数用完，未写完报告。）\n\n" + (jot + "\n\n" if jot else "") + \
            "\n".join(f"- {h[0]}" for h in history[-8:])
        store.set_task(reg, self.run_id, task["key"], status="done", result={"summary": summary}, finished_at=now_iso())
        store.log(reg, self.run_id, member.key, "result", summary, task["key"])

    def _member_prompt(self, task, inputs, notes, history, step, max_steps, last, jot: str = "") -> str:
        if self.solo:
            parts = ["YOU ARE TALKING WITH THE RESEARCHER DIRECTLY (no team lead). Answer their latest message.", ""]
            earlier = [t for t in store.tasks(self.reg, self.run_id) if t["key"] != task["key"] and t["status"] == "done"]
            if earlier:
                parts += ["CONVERSATION SO FAR (oldest first):"]
                for t in earlier[-8:]:
                    parts += [f"RESEARCHER: {t['instructions']}",
                              f"YOU: {((t['result'] or {}).get('summary') or '')[:3000]}", ""]
            parts += [f"YOUR TASK ({task['key']}): answer the researcher's latest message.",
                      f"RESEARCHER'S LATEST MESSAGE: {task['instructions']}"]
            scope = self._scope_text()
            if scope:
                parts += ["", scope]
        else:
            parts = [f"TEAM GOAL: {self.info['goal'] or self.t.label}", "",
                     f"YOUR TASK ({task['key']}): {task['title']}", task["instructions"] or "", "",
                     "YOUR REPORT IS THE TEAM'S FINAL ANSWER: answer the goal directly, building on your teammates' results."
                     if task["final"] else
                     "YOUR REPORT IS INPUT FOR A TEAMMATE, NOT THE ANSWER: do not answer the team goal, do not write an "
                     "introduction or conclusion. Report only what your task found, as compact bullets with [P#], p.N and "
                     "short verbatim quotes (about 300 words at most)."]
            if self.scope_ids is not None:
                parts += ["", f"SCOPE: {self.params['team'].get('scope_label', '')} — list_papers and search_library "
                          "show only papers in scope unless you pass all=true."]
        if inputs:
            parts += ["", "RESULTS OF EARLIER TASKS YOU DEPEND ON:"] + inputs
        if notes:
            parts += ["", "MESSAGES FROM THE RESEARCHER (follow them):"] + [f"- {n}" for n in notes]
        if jot:
            parts += ["", "YOUR NOTES SO FAR:", jot]
        if history:
            parts += ["", "YOUR PREVIOUS ACTIONS AND THEIR RESULTS:"]
            budget, block = HISTORY_CHARS, []
            for call, obs, at in reversed(history):
                recent = at >= step - FULL_STEPS
                cut = OLD_RESULT_CHARS if not recent or budget <= 4000 else len(obs)
                text = obs[:cut] + (" … (shortened; your notes keep what you copied, or call the tool again)"
                                    if len(obs) > cut else "")
                budget -= len(text)
                block.append(f">>> {call}\n{text}")
            parts += list(reversed(block))
        parts += ["", f"Step {step + 1} of {max_steps}."
                  + (" This is your LAST step: reply with done=true and your report now." if last else "")]
        return "\n".join(parts)

    # -- the result
    def finalize(self) -> None:
        if self.solo:
            return self._finalize_solo()
        reg = self.reg
        board = store.tasks(reg, self.run_id)
        final = [t for t in board if t["final"] and t["status"] == "done" and t["result"]]
        if final:
            raw = final[-1]["result"]["summary"]
        else:
            raw = "\n\n".join(f"## {self.t.members[t['member']].label if t['member'] in self.t.members else t['member']}"
                              f" · {t['title']}\n\n{t['result']['summary']}"
                              for t in board if t["status"] == "done" and t["result"])
        text, dropped = cite.check(reg, self.run_id, raw, self.config.knowledge_dir)
        body = cite.readable(reg, self.run_id, text, self.config.knowledge_dir, self._jot_label())
        run = store.get_run(reg, self.run_id)
        n_prop = len(store.proposals(reg, self.run_id, "pending"))
        head = (f"# {run['title']}\n\n> Taionis Papers 小队 · {self.t.label} · {datetime.now().strftime('%Y-%m-%d %H:%M')}"
                f" · 模型生成，结论需核对" + (f" · 删去 {dropped} 句没有出处的内容" if dropped else "") + "\n\n")
        if run["goal"]:
            head += f"**目标**：{run['goal']}\n\n"
        folder = self.config.knowledge_dir / "squads"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{datetime.now().strftime('%Y-%m-%d')}-squad-{self.run_id}-{self.t.key}.md"
        path.write_text(head + body + "\n", encoding="utf-8")
        rel = path.relative_to(self.config.knowledge_dir).as_posix()
        # the report reaches the conversation before the run reads as done (pollers then show it at once)
        store_path = None
        if self.params.get("chat_key"):
            from .. import chat

            store_path = chat.page_store(self.config.data_dir, self.params["chat_key"])
        elif self.params.get("chat_paper"):
            from .. import chat

            try:
                store_path = chat.chat_path(self.pipeline._paper_files(int(self.params["chat_paper"]))[1])  # noqa: SLF001
            except ValueError:
                store_path = None
        if store_path is not None:
            try:
                chat.set_squad_result(store_path, self.run_id, text + (f"\n\n（{n_prop} 条提议待确认）" if n_prop else ""))
            except OSError:
                pass
        store.set_run(reg, self.run_id, status="done", result_md=body, result_path=rel, dropped=dropped,
                      finished_at=now_iso(), message="")
        store.log(reg, self.run_id, "system", "done", M.DONE, data={"path": rel, "pending": n_prop})
        try:
            self.pipeline.kb_commit(f"Squad run #{self.run_id}")
        except Exception:  # noqa: BLE001 - optional
            pass
        try:
            from .. import notify

            notify.send("Taionis Papers", f"小队「{run['title'][:40]}」已完成" + (f"，{n_prop} 条提议待确认" if n_prop else ""))
        except Exception:  # noqa: BLE001
            pass


    def _finalize_solo(self) -> None:
        """A single-member chat: every reply passes the source check; the whole conversation is kept
        as one Markdown file."""
        reg = self.reg
        board = store.tasks(reg, self.run_id)
        total_dropped = 0
        for t in board:
            res = t["result"] or {}
            if t["status"] != "done" or not res.get("summary") or "reply" in res:
                continue
            text, dropped = cite.check(reg, self.run_id, res["summary"], self.config.knowledge_dir)
            res["reply"] = cite.readable(reg, self.run_id, text, self.config.knowledge_dir, self._jot_label())
            res["dropped"] = dropped
            store.set_task(reg, self.run_id, t["key"], result=res)
            total_dropped += dropped
        board = store.tasks(reg, self.run_id)
        run = store.get_run(reg, self.run_id)
        member = next(iter(self.t.members.values()))
        lines = [f"# {run['title']}", "",
                 f"> Taionis Papers · {member.label} · {datetime.now().strftime('%Y-%m-%d %H:%M')} · 模型生成，结论需核对", ""]
        for t in board:
            res = t["result"] or {}
            lines += [f"**我**：{t['instructions']}", "", f"**{member.label}**：", "",
                      res.get("reply") or res.get("summary") or "（没有回复）", ""]
        folder = self.config.knowledge_dir / "squads"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{run['created_at'][:10]}-chat-{self.run_id}.md"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        rel = path.relative_to(self.config.knowledge_dir).as_posix()
        last = next((t for t in reversed(board) if t["result"]), None)
        again = any(t["status"] == "queued" for t in store.tasks(reg, self.run_id))  # asked while finishing
        store.set_run(reg, self.run_id, status="queued" if again else "done",
                      result_md=((last or {}).get("result") or {}).get("reply", ""),
                      result_path=rel, dropped=run["dropped"] + total_dropped, finished_at=now_iso(), message="")
        store.log(reg, self.run_id, "system", "done", M.DONE, data={"path": rel,
                                                                    "pending": len(store.proposals(reg, self.run_id, "pending"))})


def ask_member(pipeline, run_id: int, text: str) -> None:
    """The next message of a single-member chat becomes the member's next task."""
    reg = pipeline.registry
    run = store.get_run(reg, run_id)
    if run is None or run["template"] != "solo":
        raise ValueError(M.NO_RUN)
    text = (text or "").strip()
    if not text or len(text) > 2000:
        raise ValueError(M.FOLLOW_UP_LEN)
    board = store.tasks(reg, run_id)
    if any(t["status"] in ("queued", "running") for t in board):
        raise ValueError(M.STILL_ANSWERING)
    member = run["params"]["team"]["members"][0]["key"]
    store.add_task(reg, run_id, f"t{len(board) + 1}", member, text.splitlines()[0][:200], text, [], True)
    store.log(reg, run_id, "user", "user", text, f"t{len(board) + 1}")
    if run["status"] != "running":
        squad_runner(pipeline).start(run_id)


def follow_up(pipeline, run_id: int, to: str, text: str) -> None:
    """A message from the researcher. A finished or stopped run starts again so the lead can act on it."""
    reg = pipeline.registry
    run = store.get_run(reg, run_id)
    if run is None:
        raise ValueError(M.NO_RUN)
    if run["status"] == "stopped" and run["message"] == M.INTERRUPTED:
        raise ValueError(M.INTERRUPTED)
    if run["template"] == "solo":
        return ask_member(pipeline, run_id, text)
    text = (text or "").strip()
    if not text or len(text) > 2000:
        raise ValueError(M.FOLLOW_UP_LEN)
    keys = {t["key"]: t for t in store.tasks(reg, run_id)}
    if to != "lead" and (to not in keys or keys[to]["status"] in DONEISH):
        to = "lead"  # a finished member cannot hear it any more; the lead can start a follow-up task
    store.log(reg, run_id, "user", "user", text, to, delivered=False)
    if run["status"] in ("done", "stopped", "error"):
        squad_runner(pipeline).start(run_id)


def resume(pipeline, run_id: int, approved: bool, stamp: str) -> None:
    reg = pipeline.registry
    with reg.transaction() as db:
        changed = approved is True and db.execute("""UPDATE squad_runs SET status='queued',message='',updated_at=?
            WHERE id=? AND status='stopped' AND deleted='' AND updated_at=? AND (cap_usd=0 OR spent_usd<cap_usd)""",
                                                   (now_iso(), run_id, stamp)).rowcount
        if not changed:
            raise ValueError(M.RELOAD)
    store.log(reg, run_id, "system", "note", M.RESUMED)
    squad_runner(pipeline).schedule()


def stop(pipeline, run_id: int) -> None:
    reg = pipeline.registry
    reg.execute("UPDATE squad_runs SET status=CASE status WHEN 'queued' THEN 'stopped' ELSE 'stopping' END, "
                "updated_at=? WHERE id=? AND status IN ('queued','running')", (now_iso(), run_id))


def squad_runner(pipeline) -> SquadRunner:
    runner = getattr(pipeline, "_squad_runner", None)
    if runner is None:
        runner = SquadRunner(pipeline)
        pipeline._squad_runner = runner  # noqa: SLF001
    return runner
