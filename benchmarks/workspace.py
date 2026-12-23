"""Paper switch cost with nested collections and large projects, on synthetic data only."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import statistics
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--papers", type=int, default=100000)
    parser.add_argument("--reps", type=int, default=12)
    args = parser.parse_args()
    base = args.repo.resolve()
    sys.path[:0] = [str(base / "src"), str(base)]
    from papermap import __version__, config, projects
    from papermap.registry import Registry
    from tests.test_library_paging import populate
    from tests.test_web import client

    assert args.papers >= 1000 and args.reps >= 1
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        cfg = config.from_dict({"data_dir": str(root / "data"), "inbox_dirs": [str(root / "inbox")],
                                "update_check": False, "taxonomy_file": "default",
                                "tracking": {"enabled": False}, "backup": {"enabled": False}},
                               path=root / "data" / "config.yaml")
        cfg.ensure_dirs()
        cfg.save()
        with closing(Registry(cfg.db_path)) as store:
            populate(store, args.papers)
            buckets = []
            for i in range(16):
                project = projects.create(store, f"Project {i:02}")
                parent = store.create_collection(f"Group {i:02}")
                buckets.append(store.create_collection("Nested", parent))
                projects.link(store, project, "collection", parent)
            with store.transaction() as con:
                con.executemany("INSERT INTO paper_collections VALUES(?,?,?)",
                                ((i, buckets[i % len(buckets)], "") for i in range(1, args.papers + 1)))
            with client(cfg, store) as web:
                def panel(pid):
                    before = time.perf_counter_ns()
                    response = web.get(f"/paper/{pid}/panel?compact=true")
                    elapsed = (time.perf_counter_ns() - before) / 1e6
                    response.raise_for_status()
                    links = re.findall(r'href="/project/([0-9]+)"', response.text)
                    assert links == [str(pid % 16 + 1)]
                    return round(elapsed, 2)

                panel(42)
                queries = []
                store.conn.set_trace_callback(lambda sql: queries.append(sql[:20]))
                panel(13)
                store.conn.set_trace_callback(None)
                samples = [panel(1 + i * 7919 % args.papers) for i in range(args.reps)]
                start = time.perf_counter()
                ris = web.get("/export.ris").raise_for_status().content
                export_ms = round((time.perf_counter() - start) * 1000, 1)
                assert ris.count(b"TY  -") == args.papers
                print(json.dumps({"app": __version__, "papers": args.papers, "projects": 16, "groups": 32,
                                  "panel_statements": len(queries), "panel_ms": samples,
                                  "median_ms": statistics.median(samples), "ris_ms": export_ms,
                                  "ris_sha256": hashlib.sha256(ris).hexdigest()}))


if __name__ == "__main__":
    main()
