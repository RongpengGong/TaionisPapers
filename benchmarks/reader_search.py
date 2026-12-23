"""Replay local reader searches through real PDF workers. Emit timings and result hashes only."""
from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

QUERIES = ("the", "cell", "Fig.", "analysis", "graph", "research", "translation", "ZZ-not-in-papermap-789", "cell")


def run(folder: Path, files: list[Path], reps: int):
    from papermap import __version__, native_core, ocr, pdf_tasks, reader

    pdf_tasks.enable()
    seen, timings = {}, {"first": [], "change": [], "repeat": []}
    try:
        for rep in range(reps):
            for i, pdf in enumerate(files):
                reader._reset_pool(wait=True)
                cache = ocr.cache_for(pdf, folder)
                for j, q in enumerate(QUERIES):
                    category = "first" if j == 0 else "repeat" if j == len(QUERIES)-1 else "change"
                    start = time.perf_counter_ns()
                    hits = reader.search(pdf, q, cache=cache)
                    elapsed = round((time.perf_counter_ns() - start) / 1e6, 3)
                    timings[category].append(elapsed)
                    digest = hashlib.sha256(json.dumps(hits, ensure_ascii=False, sort_keys=True,
                                                       separators=(",", ":")).encode()).hexdigest()
                    assert seen.setdefault((i, q), digest) == digest
                    print(json.dumps(dict(doc=i+1, rep=rep+1, query=j, case=category, ms=elapsed, count=len(hits),
                                          sha256=digest)), flush=True)
        print(json.dumps(dict(version=__version__, native=native_core.engine() is not None,
                              medians_ms={k: statistics.median(v) for k, v in timings.items()})))
    finally:
        reader._reset_pool(wait=True)
        pdf_tasks.shutdown(wait=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("pdf", type=Path, nargs="+")
    args = parser.parse_args()
    sys.path.insert(0, str(args.repo.resolve() / "src"))
    with tempfile.TemporaryDirectory() as temp:
        run(Path(temp), [p.resolve() for p in args.pdf], args.reps)
