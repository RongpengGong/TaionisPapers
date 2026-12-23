"""Repeatable library and candidate costs. No network, UI or model calls."""
from __future__ import annotations

import argparse
import json
import random
import resource
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

from desktop import WORDS, digest, emit, timed


def run(root, folder, reps, size, count):
    sys.path[:0] = [str(root / "src"), str(root)]
    import papermap
    from papermap import gaps, tracking
    from papermap.registry import Registry

    assert Path(papermap.__file__).resolve().is_relative_to(root.resolve())
    reg = Registry(folder / "demo.db")
    tracking.ensure_schema(reg)
    gaps.ensure_schema(reg)
    rng = random.Random(1903)
    emit("version", app=papermap.__version__, papers=size, candidates=count, batch=200)
    title = "Spatial maps and cellular neighborhoods in a synthetic dataset "
    today = date.today().isoformat()
    with reg.transaction() as con:
        con.executemany("INSERT INTO papers(id,title,abstract,doi,openalex_id,status,trial,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,'done',?,'2026','2026')",
                        ((i, title + str(i), "Sample. " * 75, f"10.1000/demo{i}", f"W{i}", i % 4 == 0)
                         for i in range(1, size + 1)))
        for i in range(1, 21):
            con.execute("INSERT INTO track_watches(id,kind,ref,label,created_at) VALUES (?,?,?,?,?)",
                        (i, "field" if i % 3 else "author", str(i), f"Simulated {i}", today))
        con.executemany("""INSERT INTO track_candidates(id,title,title_key,abstract,lib_refs_json,model_score,
            paper_id,pub_date,created_at,updated_at) VALUES(?,?,'','simulated',?,?,?,?,?,?)""",
                        ((i, " ".join(rng.choices(WORDS, k=15)), json.dumps([f"W{i}", f"W{i+5}"]),
                          (i % 21) / 3, i, today if i % 4 else "2022-01-01", today, today) for i in range(1, count+1)))
        con.executemany("INSERT INTO track_hits VALUES (?,?,?,?)", (
            (i, (i+j) % 20 + 1, source, today) for i in range(1, count + 1)
            for j, source in ((0, "pubmed"), (0, "europepmc"), (1, "openalex"))))
    try:
        # Validate lookup membership, including trial papers and case-insensitive DOIs.
        def catalog():
            dois, oa, titles = tracking._library_keys(reg)
            return [(f"10.1000/demo{i}" in dois, f"W{i}" in oa, tracking.title_key(title+str(i)) in titles)
                    for i in (0, 1, 4, size - 1, size)]

        begin = time.perf_counter_ns()
        keys = catalog()
        emit("cold-index", ms=round((time.perf_counter_ns() - begin)/1e6, 3), digest=digest(keys))
        timed("warm-index", reps, catalog, lambda values: {"digest": digest(values)})

        def one_edit():
            reg.execute("UPDATE papers SET title=title||'x' WHERE id=2")
            return catalog()

        timed("one-edit", reps, one_edit, lambda values: {"digest": digest(values)})
        reg.execute("UPDATE papers SET title=? WHERE id=2", (title + "2",))
        timed("rescore", reps, lambda: tracking.rescore(reg))
        scores = [tuple(r) for r in reg.query("SELECT id,score FROM track_candidates ORDER BY id")]
        emit("scores", digest=digest(scores))

        def listing():
            return [(r["id"], r["in_trial"], r["score"], r["sources"],
                     [[x["id"] for x in k.get("papers", [])] for k in r["reasons"]])
                    for r in tracking.candidates(reg, limit=200)]

        timed("page", reps, listing, lambda values: {"digest": digest(values)})
        emit("peak-rss", bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss *
             (1 if sys.platform == "darwin" else 1024))
        assert not reg.query("PRAGMA foreign_key_check")
    finally:
        reg.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument("--papers", type=int, default=100000)
    p.add_argument("--candidates", type=int, default=10000)
    p.add_argument("--reps", type=int, default=5)
    options = p.parse_args()
    with tempfile.TemporaryDirectory() as work:
        run(options.repo, Path(work), options.reps, options.papers, options.candidates)
