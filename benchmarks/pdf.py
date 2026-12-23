"""Offline PDF responsiveness and result parity. Pass local text PDFs as arguments.

No request is sent to a translation provider. Input PDFs are only opened for reading.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def emit(case, **data):
    print(json.dumps({"case": case, **data}), flush=True)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def prepare(pdf, cache, tasks):
    from papermap import translate

    if tasks:
        return tasks.run(translate._prepare_translation, pdf, cache)
    paragraphs = translate.paragraphs(pdf, cache=cache)
    return paragraphs, translate.coverage_gaps(pdf, paragraphs, cache=cache)


def bench(base, files, reps):
    from papermap import __version__, ocr, reader
    from papermap.perfmon import TICK

    try:
        from papermap import pdf_tasks
        pdf_tasks.enable()
    except ImportError:
        pdf_tasks = None
    emit("version", app=__version__, interval_ms=1000 * TICK)
    if pdf_tasks:
        t = time.perf_counter()
        assert pdf_tasks.run(os.getpid) != os.getpid()
        emit("worker-start", ms=round((time.perf_counter() - t) * 1000, 3))
    with ThreadPoolExecutor(max_workers=1) as jobs:
        for i, pdf in enumerate(files):
            cache = ocr.cache_for(pdf, base)
            pages = reader.info(pdf)
            about = dict(sample=i + 1, bytes=pdf.stat().st_size, pages=len(pages["pages"]))
            for label, fn in [
                ("info", lambda: reader.info(pdf)),
                ("reader-search", lambda: reader.search(pdf, "the", cache=cache)),
                ("word-layer", lambda: reader.page_layer(pdf, 0, cache))]:
                ms = []
                for _ in range(reps):
                    t = time.perf_counter_ns()
                    value = fn()
                    ms.append(round((time.perf_counter_ns() - t) / 1e6, 3))
                emit(label, **about, samples_ms=ms, median_ms=statistics.median(ms), digest=digest(value))
            elapsed, worst = [], []
            previous = None
            for _ in range(reps):
                t = time.perf_counter_ns()
                future = jobs.submit(prepare, pdf, cache, pdf_tasks)
                lags = []
                while not future.done():
                    before = time.perf_counter()
                    time.sleep(TICK)
                    lags.append(1000 * (time.perf_counter() - before - TICK))
                paras, gaps = future.result()
                elapsed.append(round((time.perf_counter_ns() - t) / 1e6, 3))
                worst.append(round(max(lags, default=0), 3))
                fingerprint = digest((paras, gaps))
                assert previous is None or fingerprint == previous
                previous = fingerprint
            emit("translation", **about, paragraphs=len(paras), gaps=len(gaps), digest=previous,
                 samples_ms=elapsed, median_ms=statistics.median(elapsed),
                 worst_extra_ms=worst, median_peak_lag_ms=statistics.median(worst))
    if pdf_tasks:
        pdf_tasks.shutdown()
    reader._reset_pool()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--reps", type=int, default=6)
    parser.add_argument("pdf", type=Path, nargs="+")
    args = parser.parse_args()
    sys.path[:0] = [str(args.repo / "src"), str(args.repo)]
    import papermap
    assert Path(papermap.__file__).resolve().is_relative_to(args.repo.resolve())
    with tempfile.TemporaryDirectory() as folder:
        bench(Path(folder), [p.resolve() for p in args.pdf], args.reps)


if __name__ == "__main__":
    main()
