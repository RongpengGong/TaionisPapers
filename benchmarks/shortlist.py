"""Local AI shortlist, synthetic titles and precomputed ratings only."""

import json
import statistics
import tempfile
import time
from contextlib import closing
from pathlib import Path

from papermap import screening, signals, tracking
from papermap.registry import Registry


def main():
    with tempfile.TemporaryDirectory() as work, closing(Registry(Path(work) / "test.db")) as db:
        signals.ensure_schema(db)
        for i in ("1", "2"):
            screening.save_lens(
                db, dict(name="View " + i, kind="custom", description="Test")
            )
        views = screening.lenses(db)
        with db.transaction() as con:
            con.execute("""WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<100000)
               INSERT INTO track_candidates(id,title,title_key,abstract,score,pub_date,created_at,updated_at)
               SELECT i,'Candidate '||i,'paper'||i,'This is synthetic text.',i%7,
                      date('2025-01-01','+'||(i%200)||' days'),'2026-03-01','2026-03-01' FROM n""")
            for v in views:
                con.execute(
                    """INSERT INTO track_lens_scores(lens_id,candidate_id,score,reason,sig,scored_at)
                   SELECT ?, id, (id*?+2)%11, 'Synthetic topic '||id, ?, '2026-03-01' FROM track_candidates""",
                    (v["id"], v["id"], v["sig"]),
                )
        tracking.sync_library(db)
        for which, lenses in (("single", views[:1]), ("both", views)):
            rows = []
            frozen = None
            for _ in range(10):
                start = time.perf_counter()
                sel, more = screening.shortlist(db, lenses)
                rows.append((time.perf_counter() - start) * 1000)
                assert len(sel) == 5 and more and len({c["id"] for c in sel}) == 5
                assert all(c["ai"]["score"] == 10 for c in sel)
                if frozen is None:
                    frozen = [c["id"] for c in sel]
                assert frozen == [c["id"] for c in sel]
            print(
                json.dumps(
                    dict(
                        case="picks-" + which,
                        papers=100000,
                        ratings=200000,
                        first_ms=round(rows[0], 3),
                        median_ms=round(statistics.median(rows[1:]), 3),
                        max_ms=round(max(rows), 3),
                        reps=9,
                    )
                )
            )


if __name__ == "__main__":
    main()
