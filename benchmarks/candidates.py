"""Time one local watch page through deduplication and storage. No network or AI."""
from __future__ import annotations

import argparse
import random
import sys
import tempfile
from pathlib import Path

from desktop import WORDS, digest, emit, timed


def run(root, folder, reps):
    sys.path[:0] = [str(root / "src"), str(root)]
    import papermap
    from papermap import gaps, tracking
    from papermap.registry import Registry

    assert Path(papermap.__file__).resolve().is_relative_to(root.resolve())
    reg = Registry(folder / "fixture.db")
    tracking.ensure_schema(reg)
    gaps.ensure_schema(reg)
    count, batch, size = 6000, 50, 100000
    emit("version", app=papermap.__version__, candidates=count, watch_size=batch, papers=size)
    rng = random.Random(305)
    titles = [" ".join(rng.choices(WORDS, k=13)) for _ in range(count + batch * (reps + 2))]
    with reg.transaction() as con:
        con.execute("INSERT INTO track_watches(id,kind,ref,label,created_at) VALUES(1,'field','1','Test','2026')")
        con.executemany("INSERT INTO papers(id,title,abstract,doi,status,created_at,updated_at) "
                        "VALUES(?,?,?,?,'done','2026','2026')",
                        ((i+1, f"Reference {i}", "Word " * 120, f"10.1234/lib.{i}") for i in range(size)))
        con.executemany("INSERT INTO track_candidates(title,title_key,year,abstract,doi,created_at,updated_at) "
                        "VALUES(?,?,2026,?,?,'2026','2026')",
                        ((title, tracking.title_key(title), "Sample " * 100, f"10.1234/cand.{i}")
                         for i, title in enumerate(titles[:count])))
    identifiers = (set(), set(), {})
    rounds = iter(range(reps + 2))

    def store_page():
        # Create a new view for each watch page even though the app shares it across one run.
        opts = {"titles": tracking.CandidateTitles()} if hasattr(tracking, "CandidateTitles") else {}
        start = count + next(rounds) * batch
        result = []
        for n in range(start, start + batch):
            rec = {"title": titles[n], "year": 2026, "abstract": "Sample " * 100, "doi": f"10.1234/cand.{n}"}
            result.append(tracking.upsert(reg, rec, 1, "biorxiv", identifiers, **opts))
        assert all(fresh for _, fresh in result)
        return result

    try:
        timed("sync-library", reps, lambda: tracking.sync_library(reg))
        timed("store-50", reps, store_page, lambda results: {"digest": digest(results)})
        values = [tuple(row) for row in reg.query("SELECT id,doi,title_key,status FROM track_candidates ORDER BY id")]
        emit("all-candidates", count=len(values), digest=digest(values))
        assert len(values) == count + batch * (reps + 2)
        assert not reg.query("PRAGMA foreign_key_check")
    finally:
        reg.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--reps", type=int, default=5)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        run(args.repo, Path(work), args.reps)
