"""Local activity counters may not expose raw job payloads or cause work."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from papermap import activity, portable, remote_web
from papermap.registry import now_iso
from papermap.squad import store
from papermap.web.app import create_app
from papermap.workbench import store as workbench

from .test_pipeline import make_pipeline


def web(config, registry):
    pipe, _ = make_pipeline(config, registry)
    return TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")


def job(db, pid, status, *, kind="translate", stamp=None):
    stamp = stamp or now_iso()
    return db.execute("""INSERT INTO jobs(kind,paper_id,arg,options_json,status,progress,total,message,created_at,updated_at)
        VALUES(?,?,'PRIVATE_ARG','PRIVATE_SETTINGS',?,7,80,'PRIVATE_MODEL_RESPONSE',?,?)""",
                      (kind, pid, status, stamp, stamp)).lastrowid


def test_local_only_counts_recent_scope_and_private_values(config, registry):
    db = registry
    c = web(config, registry)
    pid = db.create_paper(title="A paper <img>", trial=1, status="done")
    removed = db.create_paper(title="PRIVATE_DELETED_PAPER", status="ignored")
    job(db, pid, "running")
    job(db, pid, "queued", kind="skill")
    job(db, pid, "error")
    job(db, removed, "done")
    job(db, pid, "needs_review", kind="update")
    job(db, pid, "error", stamp=(datetime.now(timezone.utc) - timedelta(days=2)).isoformat())
    before = db.one("SELECT count(*) FROM jobs")[0]
    assert c.get("/api/activity").json() == {"running": 1, "queued": 1}
    r = c.get("/api/activity?details=true")
    assert r.headers["cache-control"] == "no-store" and "PRIVATE" not in r.text
    data = r.json()
    assert [row["status"] for row in data["current"]] == ["running", "queued"]
    assert {row["status"] for row in data["recent"]} == {"error", "done", "needs_review"}
    t = data["current"][0]
    assert (t["done"], t["total"], t["title"]) == (7, 80, "A paper <img>")
    assert t["href"] == f"/?c=trial&id={pid}"
    assert db.one("SELECT count(*) FROM jobs")[0] == before
    assert 'id="activity_fab"' in c.get("/guide").text
    assert 'id="activity_fab"' not in c.get("/workbench?win=1").text
    remote = {remote_web.HEADER: remote_web.SECRET}
    assert c.get("/api/activity?details=true", headers=remote).status_code == 403
    assert 'id="activity_fab"' not in c.get("/guide", headers=remote).text


def test_activity_counts_active_batches_without_double_counting(config, registry):
    db = registry
    c = web(config, registry)
    db.create_paper(title="Currently importing", status="extracting")
    db.create_paper(title="Next", status="new")
    store.create_run(db, "none", "PRIVATE_SQUAD", "PRIVATE_GOAL", {}, 0, 0)
    with db.activity.start("import", "/") as task:
        task.progress(1, 5)
        row = c.get("/api/activity?details=1").json()
        assert row["running"] == 1 and row["queued"] == 2
        assert {it["kind"] for it in row["current"]} == {"card", "import", "squad"}
        assert "PRIVATE" not in str(row)
        assert row["current"][0]["total"] == 5
    row = c.get("/api/activity?details=1").json()
    assert row["running"] == 1 and row["current"][0]["title"] == "Currently importing"
    assert row["recent"][0]["status"] == "done"
    task.finish("error")
    assert db.activity.snapshot()[1][0]["status"] == "done"


def test_activity_is_bounded_even_for_large_queues(registry):
    db = registry
    stamp = now_iso()
    with db.transaction() as con:
        con.executemany("INSERT INTO jobs(kind,paper_id,status,created_at,updated_at) VALUES('skill',0,?,?,?)",
                        ((s, stamp, stamp) for s in ["queued"] * 4000 + ["done"] * 100 + ["running"]))
    snapshot = activity.snapshot(db, details=True)
    assert snapshot["queued"] == 4000 and snapshot["running"] == 1
    assert len(snapshot["current"]) == activity.MAX_CURRENT
    assert snapshot["current"][0]["status"] == "running"
    assert len(snapshot["recent"]) == activity.MAX_RECENT
    assert all(r["status"] == "done" for r in snapshot["recent"])


def test_transient_worker_lifetimes_and_library_isolation(registry):
    empty = activity.ActivityBook()

    def run(i):
        try:
            with registry.activity.start("screen", "/tracking") as task:
                task.progress(3, 5)
                if i % 2:
                    raise ValueError("private")
                task.finish("needs_review")
        except ValueError:
            pass

    with ThreadPoolExecutor(5) as pool:
        list(pool.map(run, range(60)))
    current, history = registry.activity.snapshot()
    assert not current and len(history) == activity.MAX_RECENT
    assert {r["status"] for r in history} == {"error", "needs_review"}
    assert "private" not in str(history) and empty.snapshot() == ([], [])

@pytest.mark.parametrize("state", ["queued", "running"])
def test_visible_busy_queue_still_blocks_archive(registry, state):
    job(registry, 0, state)
    view = activity.snapshot(registry, details=True)
    assert view[state] == 1 and view["current"][0]["kind"] == "translate"
    with pytest.raises(portable.ArchiveError, match=portable.BUSY):
        portable._inactive(registry.conn)
    assert activity.snapshot(registry, details=True) == view


def test_workbench_activity_only_exposes_navigation_and_state(registry, tmp_path):
    workbench.ensure_schema(registry)
    pid = workbench.create_project(registry, "PRIVATE_FOLDER", [str(tmp_path)])
    sid = workbench.create_session(registry, pid, "offline", "PRIVATE_TITLE")
    turn = workbench.start_turn(registry, sid, "PRIVATE_PROMPT")
    workbench.set_session(registry, sid, status="running")
    busy = activity.snapshot(registry, details=True)
    assert busy["running"] == 1 and not busy["recent"]
    assert busy["current"][0]["href"] == f"/workbench?project={pid}&session={sid}"
    workbench.end_turn(registry, turn, "interrupted", "PRIVATE_REASON")
    workbench.set_session(registry, sid, status="idle")
    ended = activity.snapshot(registry, details=True)
    assert not ended["current"] and ended["recent"][0]["status"] == "stopped"
    assert ended["recent"][0]["href"] == busy["current"][0]["href"]
    assert "PRIVATE" not in str([busy, ended]) and str(tmp_path) not in str(busy)
