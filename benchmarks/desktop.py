"""Reproducible, offline desktop request + tracking measurements on disposable data.

Run this file with the same interpreter and --repo pointing at each source tree.
Requires the project's dev dependencies. Never opens an existing library.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sqlite3
import statistics
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

WORDS = ("data controls analysis gene experiment single evaluation study pathway spatial control assay migration "
         "reported samples model integration expression activated state disease response stromal cells abundance figure "
         "treatment follow up region consistent local cohort replication distribution observe relevant observed values "
         "dataset dynamics tissue expression concentration").split()
HAN = ("研究 结论 资料 设计 处理 因素 提示 说明 假设 综合 细胞 记录 论文 数据 模型 方法 样本 核对 特征 组织 预测 对照 变化 结果 观察 对比 分布 评估 "
       "相关 分组 数量 表达 图像 图表 蛋白 功能 区域 调整 分析 评分 不同 水平 影响 类型 通路 证据 数据库 基因 实验 检测 信号 来源 上调 机制 下调 系统 注释 "
       "关系 临床 比较 变量 检查 研究 统计").split()
WATCHES = [
    '("single-cell RNA-seq" OR scRNA-seq) AND (HCC OR "hepatocellular carcinoma")',
    'HCC OR "hepatocellular carcinoma"', '"single-cell RNA-seq" OR scRNA-seq',
    'gene AND "spatial analysis"', "controls AND migration AND cohort", "HCC AND (cells OR spatial)",
    '(stromal OR immune) AND "gene expression"', 'fibroblast OR "tissue analysis" OR "replication assay"',
]


def emit(label, **values):
    print(json.dumps({"case": label, **values}, ensure_ascii=False), flush=True)


def timed(label, count, fn, detail=None):
    samples = []
    for i in range(count + 2):
        t = time.perf_counter_ns()
        value = fn()
        if i >= 2:
            samples.append(round((time.perf_counter_ns() - t) / 1e6, 3))
    emit(label, median_ms=round(statistics.median(samples), 3), samples_ms=samples,
         **(detail(value) if detail else {}))
    return value


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def tracking_bench(count):
    from papermap import tracking
    try:
        from papermap import matcher
        engine = matcher.engine()
    except ImportError:
        engine = "legacy"
    rng, rows, since = random.Random(175), [], date(2026, 12, 1)
    for i in range(6000):
        title = " ".join(rng.choices(WORDS, k=10)).capitalize()
        words = rng.choices(WORDS, k=160)
        for mod, pos, value in [(7, 95, "scRNA-seq"), (12, 20, "single-cell RNA-seq"), (11, 80, "HCC1"),
                                (13, 110, "hepatocellular carcinoma"), (5, 60, "HCC"), (17, 40, "影像，模型")]:
            if i % mod == 0:
                words[pos] = value
        rows.append(dict(id=i, title=title, abstract=" ".join(words), pub_date=since.isoformat()))

    def screen(n):
        source = tracking.BioRxivSource(None)
        source._cache = {"biorxiv": rows, "medrxiv": []}
        source._since = dict.fromkeys(source.SERVERS, since)
        return [[r["id"] for r in source.fetch(None, {"query": q}, since, len(rows))] for q in WATCHES[:n]]

    for n in (1, 8):
        timed(f"tracking/{n}", count, lambda: screen(n),
              lambda v: {"engine": engine, "hits": list(map(len, v)), "digest": digest(v)})


def seed(reg, n, indexed, chinese_step, *, abbreviations=False):
    from papermap import search
    rng = random.Random(175)

    def metadata():
        for i in range(1, n + 1):
            yield (i, f"10.1234/bench.{i}", " ".join(rng.choices(WORDS, k=12)), "T. Example", "Test Journal",
                   2025, '["T. Example","R. Example"]', '["topic","method"]', " ".join(rng.choices(WORDS, k=80)))

    def records():
        for i in range(1, indexed + 1):
            suffix = ""
            if abbreviations:
                # Common, sparse and rare pairs. X9 remains absent. Mixed case
                # and longer substrings exercise SQLite LIKE semantics.
                suffix = "".join(term for mod, term in [(8, " CD8+"), (293, " H2O"), (1877, " aI")] if i % mod == 0)
            yield (i, "page", 0, "p.1", str(i) + " " + " ".join(rng.choices(WORDS, k=200)) + suffix + ".")
            if i % chinese_step == 0:
                txt = "。".join("".join(rng.choices(HAN, k=15)) for _ in range(12))
                if i % 100 == 0:
                    txt = txt[:60] + "肝癌组" + txt[60:]
                yield (i, "translation", None, "译文", txt)
            else:
                yield (i, "page", 1, "p.2", str(i) + " " + " ".join(rng.choices(WORDS, k=200)) + ".")

    def size():
        return reg.one("PRAGMA page_size")[0] * reg.one("PRAGMA page_count")[0]

    search.ensure_schema(reg)
    start = time.perf_counter()
    with reg.conn as db:
        db.executemany("INSERT INTO papers(id,doi,title,first_author,journal,year,authors_json,tags_json,abstract,"
                       "status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,'done','2026-12-10','2026-12-10')",
                       metadata())
        db.executemany("INSERT INTO search_index(paper_id,kind,page,label,body) VALUES(?,?,?,?,?)", records())
    elapsed, before = time.perf_counter() - start, size()
    start = time.perf_counter()
    if hasattr(search, "backfill"):
        from papermap import search_aux
        search.backfill(reg)
        assert search_aux.ready(reg)
    emit("seed", papers=n, documents=indexed * 2, translations=indexed // chinese_step, seconds=round(elapsed, 3),
         backfill_seconds=round(time.perf_counter() - start, 3), before_bytes=before, added_bytes=size() - before)


def profile(reg, fn):
    traces = []
    methods = ["one", "query"] + (["query_mapped"] if hasattr(reg, "query_mapped") else [])
    original = {name: getattr(reg, name) for name in methods}

    def trace(impl):
        def run(sql, params=(), *args):
            t = time.perf_counter()
            value = impl(sql, params, *args)
            traces.append((round((time.perf_counter() - t) * 1000, 3), sql))
            return value
        return run

    for name, impl in original.items():
        setattr(reg, name, trace(impl))
    try:
        fn()
    finally:
        for name, impl in original.items():
            setattr(reg, name, impl)
    return sorted(traces, reverse=True)[:8]


def library_bench(args, folder):
    from fastapi.testclient import TestClient
    from papermap import config, i18n, library, search
    from papermap.registry import Registry
    from papermap.web.app import create_app
    from tests.test_pipeline import make_pipeline

    cfg = config.from_dict({"inbox_dirs": [str(folder / "inbox")], "data_dir": str(folder / "data"),
                            "taxonomy_file": "liver_omics", "update_check": False, "tracking": {"enabled": False}},
                           path=folder / "data" / "config.yaml")
    cfg.ensure_dirs()
    reg = Registry(cfg.db_path)
    seed(reg, args.papers, args.indexed, args.chinese_step, abbreviations=args.abbreviations)
    i18n.system_language = lambda: "zh-CN"
    pipe, fake = make_pipeline(cfg, reg)
    app = create_app(cfg, reg, pipe)
    # No lifespan, scan, provider or listening network socket.
    client = TestClient(app, base_url="http://127.0.0.1:8765")

    def get(route):
        result = client.get(route)
        assert result.status_code == 200, (route, result.status_code)
        return result.content

    try:
        paths = ["/api/state", "/papers/list", f"/papers/list?before={args.papers // 2}",
                 "/papers/list?q=dynamics", "/papers/list?q=absent-needle", "/papers/list?q=example", "/"]
        if args.indexed:
            for term in ("肝癌", "细胞", "虚构", "肝癌组", "肝", "肝 细胞", "龘", "spatial", "H2", "CD", "X9", "AI"):
                paths.append(f"/search?q={term}")
                timed("search/" + term, args.reps, lambda: search.search(reg, term),
                      lambda hits: {"hits": len(hits), "digest": digest(hits)})
        for route in paths:
            timed(route, args.reps, lambda: get(route), lambda v: {"bytes": len(v)})
            if args.profile:
                emit("profile" + route, top_sql_ms=profile(reg, lambda: get(route)))
        if args.indexed:
            relative = "papers/Single/Single.md"
            note = library.notes_path(cfg.knowledge_dir, relative)
            note.parent.mkdir(parents=True, exist_ok=True)
            reg.update_paper(1, kb_path=relative)
            edits = iter(range(args.reps + 2))

            def save_note():
                # Legacy notes without a creation marker pick the current
                # minute, which would make an otherwise identical digest vary.
                note.write_text("<!-- pm-note id=fixture created=2026-01-05T00:00:00 -->\n"
                                f"笔记编辑 {next(edits)}\n", encoding="utf-8")
                search.index_notes(cfg.knowledge_dir, reg, 1)

            timed("change-one-note", args.reps, save_note)
            hits = search.search(reg, "编辑", kinds={"notes"})
            assert len(hits) == 1 and str(args.reps + 1) in hits[0]["body"]
            emit("edited-note", hits=len(hits), digest=digest(hits))
        assert not fake.calls
    finally:
        client.close()
        reg.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--papers", type=int, default=10000)
    parser.add_argument("--indexed", type=int, default=10000)
    parser.add_argument("--chinese-step", type=int, default=4)
    parser.add_argument("--abbreviations", action="store_true", help="Plant CD, H2 and AI at different frequencies.")
    parser.add_argument("--reps", type=int, default=10)
    parser.add_argument("--mode", choices=["all", "library", "tracking"], default="all")
    parser.add_argument("--profile", action="store_true")
    args = parser.parse_args()
    if not (0 <= args.indexed <= args.papers and args.reps > 0 and args.chinese_step > 0):
        parser.error("check --indexed, --papers, --chinese-step and --reps")
    sys.path[:0] = [str(args.repo / "src"), str(args.repo)]
    import papermap
    assert Path(papermap.__file__).resolve().is_relative_to(args.repo.resolve())
    emit("version", app=papermap.__version__, python=sys.version.split()[0], sqlite=sqlite3.sqlite_version,
         abbreviations=args.abbreviations)
    if args.mode in ("all", "library"):
        with tempfile.TemporaryDirectory() as directory:
            library_bench(args, Path(directory))
    if args.mode in ("all", "tracking"):
        tracking_bench(args.reps)


if __name__ == "__main__":
    main()
