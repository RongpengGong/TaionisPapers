"""Offline search ranking benchmark. Never opens a personal library.

    python benchmarks/ranking.py seed /new/empty-dir --papers 100000 --pages 10
    python benchmarks/ranking.py run /new/empty-dir --repo /path/to/checkout --reps 5
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sqlite3
import statistics
import sys
import time
from pathlib import Path

from desktop import WORDS, emit


def seed(folder: Path, papers: int, pages: int, *, mixed: bool = False) -> None:
    from papermap import search
    from papermap.registry import Registry

    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    rng = random.Random(33171)

    def bodies(first, last):
        for paper in range(first, last):
            for page in range(pages):
                i = (paper - 1) * pages + page
                if i % 8 == 7:
                    body = ("细胞图谱 蛋白表达 空间定位 研究结果 " * (1 + i % 17)) + str(paper)
                    if mixed and i % 17 == 0:
                        body += " CD8+ T cells spatial AI"
                    yield (paper, "translation", None, "译文", body)
                else:
                    body = " ".join(rng.choices(WORDS, k=70 + i % 43))
                    suffix = " CD8+" if i % 13 == 0 else " H2O" if i % 1103 == 0 else ""
                    if mixed and i % 101 == 0:
                        suffix += " 细胞 肝癌 AI Visium"
                    yield (paper, "page", page, f"p.{page + 1}", f"{paper} {body}{suffix}.")

    start = time.monotonic()
    reg = Registry(folder / "ranking.db")
    try:
        search.ensure_schema(reg)
        for first in range(1, papers + 1, 2000):
            last = min(first + 2000, papers + 1)
            with reg.conn as db:
                db.executemany("INSERT INTO papers(id,title,status,created_at,updated_at) "
                               "VALUES(?,?,?,'2026-01-01','2026-01-01')",
                               ((i, f"Paper {i}", "ignored" if i % 73 == 0 else "done")
                                for i in range(first, last)))
                db.executemany("INSERT INTO search_index(paper_id,kind,page,label,body) VALUES(?,?,?,?,?)",
                               bodies(first, last))
            if (last - 1) % 20000 == 0:
                emit("progress", papers=last - 1, seconds=round(time.monotonic() - start, 1))
        search.backfill(reg)
        assert reg.one("SELECT count(*) FROM search_index")[0] == papers * pages
        assert reg.one("PRAGMA quick_check")[0] == "ok"
    finally:
        reg.close()
    info = {"papers": papers, "rows": papers * pages, "db_bytes": (folder / "ranking.db").stat().st_size}
    if mixed:
        info["mixed"] = True
    (folder / "synthetic.json").write_text(json.dumps(info), encoding="utf-8")
    emit("ready", **info, seconds=round(time.monotonic() - start, 1))


def timed(fn):
    start = time.perf_counter_ns()
    rows = fn()
    return rows, round((time.perf_counter_ns() - start) / 1e6, 3)


def refine(db: Path, reps: int) -> None:
    """Measure a sequence on one reader, with a new reader per repetition."""
    from papermap import query, search

    selected = {"paper_ids": [1, 13, 1104, 3232]}
    cases = [
        ("spatial", {}), ("spatial", selected), ("spatial", {"kinds": {"translation"}}),
        ("spatial", {"kinds": {"page"}}), ("spatial", {"visible_only": True}),
        ("cohort", {}), ("spatial cohort", selected), ("spatial cohort", {**selected, "any_term": True}),
        ("spatial H2O", {**selected, "any_term": True}), ("spatial CD8", selected),
        # Include a nonempty kind and paper intersection. The seed contains
        # English page text and Chinese translations.
        ("细胞图谱", {}), ("细胞图谱", {"kinds": {"translation"}}),
        ("细胞图谱", {**selected, "kinds": {"translation"}}),
    ]
    samples = [[] for _ in cases]
    digests = {}
    for _ in range(reps + 1):
        with query.open_library(db) as reg:
            for i, (q, opts) in enumerate(cases):
                rows, ms = timed(lambda: search.search(reg, q, include_body=False, **opts))
                samples[i].append(ms)
                digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
                assert digests.setdefault(i, (len(rows), digest)) == (len(rows), digest)
    for i, (q, opts) in enumerate(cases):
        filters = {key: sorted(v) if isinstance(v, set) else v for key, v in opts.items()}
        values = samples[i][1:]
        emit(f"refine/{i}", query=q, filters=filters, hits=digests[i][0], digest=digests[i][1],
             ms=values, median=statistics.median(values))


def run(folder: Path, reps: int, refine_only: bool) -> None:
    from papermap import __version__, query, search

    info = json.loads((folder / "synthetic.json").read_text(encoding="utf-8"))
    db = folder / "ranking.db"
    try:
        from papermap import ranking
        native = ranking.available()
    except ImportError:
        native = False
    emit("version", app=__version__, native_ranking=native, sqlite=sqlite3.sqlite_version, **info)
    if refine_only:
        refine(db, reps)
        return
    cases = [("spatial", {}), ("cohort", {}), ('"single cell"', {}), ("spatial cohort", {}),
             ("spatial cohort", {"any_term": True}), ("spatial CD8", {}), ("spatial H2O", {}),
             ("spatial absentXYZ", {}), ("spatial", {"visible_only": True}), ("spatial", {"offset": 300}),
             ("spatial", {"paper_ids": [1, 13, 1104, 3232]}), ("spatial", {"kinds": {"translation"}}),
             ("细胞图谱", {}), ("H2O", {})]
    if info.get("mixed"):
        cases = [("spatial 肝癌", {}), ("CD8 细胞", {}), ("细胞 AI", {}), ("肝癌 AI", {}),
                 ("spatial 细胞", {"visible_only": True}), ("spatial 细胞", {"offset": 300}),
                 ("spatial 肝癌 细胞", {}), ("细胞 CD8+", {"kinds": {"translation"}}),
                 ("spatial 神经", {}), ("CD8 细胞", {"paper_ids": [1, 13, 1104, 3232]}),
                 ("细胞 细胞图谱", {}), ("细胞图谱 AI", {}), ("Visium 肝癌", {}), ("spatial 细", {})]
    # Open a fresh registry before each first search. OS file caches can
    # remain hot. Each repeated sample must match the initial result.
    for i, (q, opts) in enumerate(cases):
        first, repeat = [], []
        digest = None
        for _ in range(reps + 1):
            with query.open_library(db) as reg:
                def fetch():
                    return search.search(reg, q, include_body=False, **opts)
                rows, t = timed(fetch)
                first.append(t)
                reloaded, t = timed(fetch)
                repeat.append(t)
                assert rows == reloaded
                h = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
                assert digest is None or digest == h
                digest = h
        filters = {key: sorted(v) if isinstance(v, set) else v for key, v in opts.items()}
        emit(f"rank/{i}", query=q, filters=filters, hits=len(rows), digest=digest,
             first_ms=first[1:], repeat_ms=repeat[1:], median_first=statistics.median(first[1:]),
             median_repeat=statistics.median(repeat[1:]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("seed", "run"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--papers", type=int, default=10000)
    parser.add_argument("--pages", type=int, default=10)
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--refine", action="store_true", help="Run the same-reader filter refinement sequence")
    parser.add_argument("--mixed", action="store_true", help="Seed a bilingual workload for mixed-script queries")
    opts = parser.parse_args()
    if opts.papers < 1 or opts.pages < 1 or opts.reps < 1:
        parser.error("--papers, --pages and --reps must be positive")
    repo = opts.repo.resolve()
    if not (repo / "src/papermap/__init__.py").is_file():
        parser.error("--repo must name a PaperMap checkout")
    sys.path[:0] = [str(repo / "src"), str(repo)]
    if opts.action == "seed":
        seed(opts.folder, opts.papers, opts.pages, mixed=opts.mixed)
    else:
        run(opts.folder, opts.reps, opts.refine)


if __name__ == "__main__":
    main()
