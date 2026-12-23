"""Measure time to the first navigable result and to the final result.

Choose a checkout with --repo. Compare a 0.6.0 checkout (ordinary call, then
uncapped reference) with 0.7.0 (progressive API). No paper text is printed.
"""
from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path


def digest(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def measure(reader, pdf, query, cache, revision, stream, layouts, uncapped=False):
    start = time.perf_counter_ns()
    checkpoint, rows = None, []
    if stream:
        args = {"layout_dir": layouts} if layouts else {}
        for frame in reader.search_batches(pdf, query, cache, revision=revision, **args):
            if frame["hits"] and checkpoint is None:
                checkpoint = time.perf_counter_ns()
            rows.extend(frame["hits"])
        assert frame["done"] and frame["pages"] == frame["scanned"]
    else:
        rows = reader.search(pdf, query, limit=10**7 if uncapped else 300, cache=cache, revision=revision)
    end = time.perf_counter_ns()
    return rows, round(((checkpoint or end) - start) / 1e6, 3), round((end - start) / 1e6, 3)


def run(folder, files, reps):
    from papermap import __version__, native_core, ocr, pdf_tasks, reader
    from papermap.evidence import document_revision

    pdf_tasks.enable()
    stream = hasattr(reader, "search_batches")
    persistent = stream and "layout_dir" in inspect.signature(reader.search_batches).parameters
    samples = {}
    seen = {}
    try:
        for i, pdf in enumerate(files):
            revision = document_revision(pdf)
            cache = ocr.cache_for(pdf, folder)
            for rep in range(reps):
                for j, query in enumerate(("the", "cell", "research")):
                    cases = ("cold", "prepared", "reopened") if persistent else ("cold", "prepared") if stream else ("cold",)
                    for case in cases:
                        reader._reset_pool(wait=True)
                        layouts = folder / f"{i}-{j}-{rep}" if persistent else None
                        if layouts and case == "prepared":
                            layouts = folder / f"fresh-{i}-{j}-{rep}"
                        if case != "cold":
                            clock = time.perf_counter_ns()
                            reader.warm_search(pdf, revision)
                            samples.setdefault("prefetch", []).append(round((time.perf_counter_ns() - clock) / 1e6, 3))
                        for phase in ((case, "repeat") if case == "cold" else (case,)):
                            rows, first, total = measure(reader, pdf, query, cache, revision, stream, layouts)
                            samples.setdefault(phase + "_first", []).append(first)
                            samples.setdefault(phase + "_total", []).append(total)
                            if phase == "cold":
                                original_ms = total
                            stamp = digest(rows)
                            assert seen.setdefault((i, j), stamp) == stamp
                            print(json.dumps({"doc": i, "rep": rep, "query": j, "case": phase, "first": first,
                                              "total": total, "count": len(rows), "sha256": stamp}), flush=True)
                        if not stream:
                            if len(rows) == 300:
                                reader._reset_pool(wait=True)
                                full, _, reference_ms = measure(reader, pdf, query, cache, revision, False, None, True)
                                assert full[:300] == rows
                            else:
                                full = rows
                                reference_ms = original_ms
                            samples.setdefault("uncapped_total", []).append(reference_ms)
                            print(json.dumps({"doc": i, "rep": rep, "query": j, "case": "reference",
                                              "total": reference_ms, "count": len(full), "sha256": digest(full)}), flush=True)
        print(json.dumps({"version": __version__, "native": native_core.engine() is not None, "pairs": reps*len(files)*3,
                          "medians_ms": {k: round(statistics.median(v), 3) for k, v in samples.items()}}))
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
        run(Path(temp), [p.resolve(strict=True) for p in args.pdf], args.reps)
