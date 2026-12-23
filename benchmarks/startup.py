"""Measure a fresh Python process to first rendered local library response.
This does not include PyInstaller boot, the native window, or background scan.
"""
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def sample(root):
    start = time.perf_counter()
    sys.path[:0] = [str(root / "src"), str(root)]
    import papermap
    from papermap import config
    from papermap.pipeline import Pipeline
    from papermap.registry import Registry

    assert Path(papermap.__file__).resolve().is_relative_to(root.resolve())
    folder = Path(os.environ["HOME"])
    cfg = config.from_dict({"data_dir": str(folder / "data"), "inbox_dirs": [str(folder / "inbox")],
                            "taxonomy_file": "liver_omics", "update_check": False, "tracking": {"enabled": False}},
                           path=folder / "data" / "config.yaml")
    cfg.ensure_dirs()
    reg = Registry(cfg.db_path)
    pipe = Pipeline(cfg, reg)
    pipe.migrate_library()
    ready = time.perf_counter()
    from papermap.web.app import create_app

    app = create_app(cfg, reg, pipe)
    created = time.perf_counter()
    from fastapi.testclient import TestClient

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        response = client.get("/")
        assert response.status_code == 200 and 'id="paper-list-pane"' in response.text
        end = time.perf_counter()
        import psutil

        print(json.dumps({"version": papermap.__version__, "pipeline_ms": round((ready - start) * 1000, 1),
                          "app_ms": round((created - ready) * 1000, 1), "first_get_ms": round((end - created) * 1000, 1),
                          "total_ms": round((end - start) * 1000, 1),
                          "rss_mb": round(psutil.Process().memory_info().rss / 1e6, 2),
                          "sdk_imported": [p for p in ("openai", "mcp") if p in sys.modules]}))
    reg.close()


def main():
    if sys.argv[1:2] == ["--child"]:
        sample(Path(sys.argv[2]))
        return
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--reps", type=int, default=7)
    args = parser.parse_args()
    items = []
    for _ in range(args.reps):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, HOME=tmp, USERPROFILE=tmp, PYTHONDONTWRITEBYTECODE="1")
            out = subprocess.check_output([sys.executable, "-B", __file__, "--child", str(args.repo.resolve())], env=env)
        items.append(json.loads(out.splitlines()[-1]))
        print(json.dumps(items[-1]), flush=True)
    print(json.dumps({"medians": {k: statistics.median(v[k] for v in items)
                                  for k in items[0] if k.endswith(("_ms", "_mb"))}}))


if __name__ == "__main__":
    main()
