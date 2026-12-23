"""Measure the two local task views with a completed history and a long queue."""
import json
import statistics
import tempfile
import time
from pathlib import Path

from papermap import activity
from papermap.registry import Registry, now_iso
from papermap.squad import store as squad
from papermap.workbench import store as workbench


def measure(db):
    squad.ensure_schema(db)
    workbench.ensure_schema(db)
    stamp = now_iso()
    with db.transaction() as con:
        for state, count in (("running", 1), ("done", 100_000), ("queued", 4000)):
            con.execute("""WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<?)
                INSERT INTO jobs(kind,paper_id,status,created_at,updated_at)
                SELECT 'translate',0,?,?,? FROM n""", (count, state, stamp, stamp))
    activity.snapshot(db, details=True)
    for details in (False, True):
        times = []
        for _ in range(13):
            tic = time.perf_counter_ns()
            res = activity.snapshot(db, details=details)
            times.append((time.perf_counter_ns() - tic) / 1e6)
            assert res["queued"] == 4000 and res["running"] == 1
            if details:
                assert len(res["current"]) == 40 and len(res["recent"]) == 20
                assert res["current"][0]["key"] == "job-1" and res["recent"][0]["key"] == "job-100001"
        print(json.dumps(dict(activity_details=details, jobs=104001, repeats=len(times),
                              median_ms=round(statistics.median(times), 4), max_ms=round(max(times), 4))))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        registry = Registry(Path(work) / "queue.db")
        try:
            measure(registry)
        finally:
            registry.close()
