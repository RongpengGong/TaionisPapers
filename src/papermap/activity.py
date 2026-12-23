"""Read-only desktop activity view. Durable jobs stay in their own queues.

The in-memory log only contains operation kinds, internal destinations, counts
and timestamps. In particular it never contains service responses, filenames,
job arguments, prompts, model output or stack traces.
"""
from __future__ import annotations

import threading
from collections import Counter, deque
from datetime import datetime, timedelta, timezone

MAX_CURRENT = 40
MAX_RECENT = 20
ACTIVE = ("running", "queued")


def _stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _item(key, kind, status, href, *, title="", done=0, total=0, at="", stage=""):
    return {"key": key, "kind": kind, "status": status, "href": href,
            "title": (title or "")[:160], "done": done or 0, "total": total or 0,
            "at": at, "stage": stage}


class Ticket:
    """One local worker. Its counters are measurements, not estimated completion times."""

    def __init__(self, book, key):
        self.book = book
        self.key = key

    def progress(self, done, total, stage=""):
        with self.book.lock:
            item = self.book.live.get(self.key)
            if item is not None:
                item.update(done=done, total=total, stage=stage)

    def finish(self, status="done", *, href=None):
        with self.book.lock:
            item = self.book.live.pop(self.key, None)
            if item is not None:
                item.update(status=status, at=_stamp())
                if href:
                    item["href"] = href
                self.book.recent.appendleft(item)

    def __enter__(self):
        return self

    def __exit__(self, exc, *_):
        self.finish("error" if exc else "done")


class ActivityBook:
    def __init__(self):
        self.lock = threading.Lock()
        self.serial = 0
        self.live = {}
        self.recent = deque(maxlen=MAX_RECENT)

    def start(self, kind, href):
        with self.lock:
            self.serial += 1
            key = f"local-{self.serial}"
            self.live[key] = _item(key, kind, "running", href, at=_stamp())
        return Ticket(self, key)

    def snapshot(self, details=True):
        with self.lock:
            return [row.copy() for row in self.live.values()], list(self.recent) if details else []


def _paper_url(pid, trial=False):
    return f"/?{'c=trial&' if trial else ''}id={int(pid)}" if pid else "/"


def _job(row):
    # The paper can have been deleted, or can have moved to or from the trial shelf.
    pid = row["pid"]
    kind = row["kind"]
    href = "/zotero" if kind == "zotero" else _paper_url(pid, row["trial"]) if pid else "/events"
    return _item(f'job-{row["id"]}', kind, row["status"], href, title=row["title"] if pid else "",
                 done=row["progress"], total=row["total"], at=row["updated_at"])


def _squad(row, status):
    return _item(f'squad-{row["id"]}', "squad", status, f'/squad/{row["id"]}', at=row["updated_at"])


def _jobs(db, *, status=None, since=None):
    # Sort only the bounded result. SQLite otherwise prefers ix_jobs_status even
    # for a day with 100k completed tasks, joining and sorting every paper.
    if status:
        source, predicate, order = "jobs", "status=?", "id"
        args = (status, MAX_CURRENT)
    else:
        source = "jobs INDEXED BY ix_jobs_updated"
        predicate = "updated_at>=? AND status IN ('done','error','needs_review')"
        order = "updated_at DESC, id DESC"
        args = (since, MAX_RECENT)
    rows = db.query(f"""SELECT j.id,j.kind,j.status,j.progress,j.total,j.updated_at,p.id pid,p.trial,p.title
        FROM (SELECT id,kind,status,progress,total,updated_at,paper_id FROM {source}
              WHERE {predicate} ORDER BY {order} LIMIT ?) j
        LEFT JOIN papers p ON p.id=j.paper_id AND p.status!='ignored'
        ORDER BY {"j.id" if status else "j.updated_at DESC, j.id DESC"}""", args)
    return [_job(row) for row in rows]


def snapshot(db, *, details=False, other=(), rooms=()):
    """One bounded summary for the button. Only an open popover asks for titles and recent results."""
    current, recent = db.activity.snapshot(details)
    for row in current:
        if row["kind"] == "tracking":
            from .tracking_recovery import progress

            batch = progress(db)
            if batch:
                row.update(done=batch.get("done", 0), total=batch.get("total", 0),
                           stage="europepmc" if batch.get("source") == "europepmc" else "tracking")
    for rid in rooms:
        if type(rid) is int and rid > 0:
            current.append(_item(f"meeting-{rid}", "meeting", "running", f"/meetings/{rid}"))
    for name in sorted(other):
        current.append(_item("other-" + name, name, "running", "/status"))
    counts = Counter(item["status"] for item in current)
    for row in db.query("""SELECT status, count(*) n FROM jobs
                           WHERE status IN ('queued','running') GROUP BY status"""):
        counts[row["status"]] += row["n"]
    # The same paper can be extracting as part of the current import. Report
    # an import as one operation, not a second row for each in-flight file.
    importing = any(row["kind"] in ("import", "take") for row in current)
    paper_states = {"new": "queued", "extracting": "running"}
    for row in db.query("""SELECT status, count(*) n FROM papers
                           WHERE status IN ('new','extracting') GROUP BY status"""):
        if not importing or row["status"] != "extracting":
            counts[paper_states[row["status"]]] += row["n"]
    optional = {r[0] for r in db.query("""SELECT name FROM sqlite_master WHERE type='table'
                                      AND name IN ('squad_runs','wb_sessions','wb_turns')""")}
    if "squad_runs" in optional:
        for row in db.query("""SELECT status, count(*) n FROM squad_runs WHERE deleted=''
                             AND status IN ('queued','running','stopping') GROUP BY status"""):
            counts["queued" if row["status"] == "queued" else "running"] += row["n"]
        if details:
            for row in db.query("""SELECT id,status,updated_at FROM squad_runs WHERE deleted=''
                              AND status IN ('queued','running','stopping') ORDER BY status='queued', id LIMIT ?""",
                                (MAX_CURRENT,)):
                current.append(_squad(row, "queued" if row["status"] == "queued" else "running"))
    if "wb_sessions" in optional:
        counts["running"] += db.one("SELECT count(*) FROM wb_sessions WHERE status='running'")[0]
        if details:
            for row in db.query("SELECT id,project_id,updated_at FROM wb_sessions WHERE status='running' ORDER BY id LIMIT ?",
                                (MAX_CURRENT,)):
                current.append(_item(f'wb-{row["id"]}', "workbench", "running",
                                     f'/workbench?project={row["project_id"]}&session={row["id"]}', at=row["updated_at"]))
    summary = {"running": counts["running"], "queued": counts["queued"]}
    if not details:
        return summary

    for status in ACTIVE:
        current.extend(_jobs(db, status=status))
    for state, status in paper_states.items():
        if importing and state == "extracting":
            continue
        for row in db.query("SELECT id,title,trial,updated_at FROM papers WHERE status=? ORDER BY id LIMIT ?",
                            (state, MAX_CURRENT)):
            current.append(_item(f'paper-{row["id"]}', "card", status, _paper_url(row["id"], row["trial"]),
                                 title=row["title"], at=row["updated_at"]))
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="seconds")
    recent.extend(_jobs(db, since=cutoff))
    if "squad_runs" in optional:
        for row in db.query("""SELECT id,status,updated_at FROM squad_runs WHERE deleted='' AND updated_at>=?
                             AND status IN ('done','error','stopped') ORDER BY updated_at DESC,id DESC LIMIT ?""",
                            (cutoff, MAX_RECENT)):
            recent.append(_squad(row, row["status"]))
    if {"wb_turns", "wb_sessions"} <= optional:
        # Session titles may be generated from the user's first prompt. Link by
        # internal ids only and do not load titles, events or engine output.
        for row in db.query("""SELECT t.id,t.session_id,s.project_id,t.status,t.ended_at FROM wb_turns t
                               JOIN wb_sessions s ON s.id=t.session_id WHERE t.ended_at>=?
                               AND t.status IN ('done','cancelled','error','interrupted')
                               ORDER BY t.ended_at DESC,t.id DESC LIMIT ?""", (cutoff, MAX_RECENT)):
            state = "stopped" if row["status"] in ("interrupted", "cancelled") else row["status"]
            dest = f'/workbench?project={row["project_id"]}&session={row["session_id"]}'
            recent.append(_item(f'wb-turn-{row["id"]}', "workbench", state, dest, at=row["ended_at"]))
    current.sort(key=lambda i: i["status"] == "queued")
    recent = sorted((i for i in recent if i["at"] >= cutoff), key=lambda i: i["at"], reverse=True)
    return {**summary, "current": current[:MAX_CURRENT], "recent": recent[:MAX_RECENT]}
