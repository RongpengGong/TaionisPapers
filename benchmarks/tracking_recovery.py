"""Offline desktop page regression. Requires Node and Playwright's Chromium."""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from papermap import config, gaps, tracking  # noqa: E402
from papermap.metadata import MetadataClient  # noqa: E402
from papermap.pipeline import Pipeline  # noqa: E402
from papermap.registry import Registry  # noqa: E402
from papermap.web.app import create_app  # noqa: E402

LABELS = ["空间组学", "细胞通讯", "单细胞图谱"]
TITLES = ["Spatial patterns in a simulated tissue atlas", "Comparing cell neighborhoods across regions",
          "A reference map for single-cell measurements", "Sampling density and model reproducibility"]


def fixture(folder, lang):
    cfg = config.from_dict({"data_dir": str(folder), "inbox_dirs": [str(folder / "inbox")],
                            "appearance": {"language": lang}, "output_language": "zh",
                            "update_check": False, "backup": {"enabled": False},
                            "tracking": {"translate": False, "model_rank": False, "digest": False}},
                           path=folder / "config.yaml")
    cfg.ensure_dirs()
    reg = Registry(cfg.db_path)
    tracking.ensure_schema(reg)
    gaps.ensure_schema(reg)
    for i, label in enumerate(LABELS):
        reg.execute("INSERT INTO track_watches(kind,ref,label,query,auto,created_at) VALUES('field',?,?,?,0,'t')",
                    (str(i), label, f"sample{i}"))
        reg.execute("INSERT INTO track_cursors(watch_id,source,last_error,last_run_at) VALUES(?, 'pubmed','tls','t')",
                    (i + 1,))
    base = {"title": TITLES[3], "authors": ["Demo Group"], "abstract": "Simulated abstract.",
            "year": 2026, "journal": "PaperMap Demo", "pub_date": date.today().isoformat()}
    tracking.upsert(reg, base, 1, "openalex", tracking._library_keys(reg))
    return cfg, reg


def response(req):
    assert not ({"api_key", "email", "mailto"} & set(req.url.params))
    if req.url.host == "eutils.ncbi.nlm.nih.gov":
        raise httpx.ConnectError("SSL: UNEXPECTED_EOF_WHILE_READING")
    if req.url.host == "api.openalex.org":
        return httpx.Response(200, json={"results": [{"id": "W301", "display_name": "Sample"}]})
    if req.url.host == "api.biorxiv.org":
        return httpx.Response(200, json={"collection": [{"doi": "10.1000/sample", "title": "Sample"}]})
    assert req.url.host == "www.ebi.ac.uk"
    i = next((i for i in range(len(LABELS)) if f"sample{i}" in req.url.params["query"]), 0)
    item = {"source": "MED", "pmid": str(90000000 + i), "title": TITLES[i], "pubYear": "2026",
            "abstractText": "This sample is for interface and recovery testing.",
            "journalInfo": {"journal": {"title": "PaperMap Demo"}},
            "authorList": {"author": [{"fullName": "Research Group"}]}}
    return httpx.Response(200, json={"hitCount": 1, "resultList": {"result": [item]}})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--language", default="zh-CN", choices=["zh-CN", "zh-TW", "en", "de"])
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory() as work, socket.socket() as sock:
        cfg, reg = fixture(Path(work), args.language)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        cfg.raw["web"]["port"] = port
        original = MetadataClient.__init__

        def local(self, *a, **k):
            original(self, *a, **k, transport=httpx.MockTransport(response))

        with patch.object(MetadataClient, "__init__", local):
            pipe = Pipeline(cfg, reg)
            server = uvicorn.Server(uvicorn.Config(create_app(cfg, reg, pipe), log_level="error", lifespan="off"))
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                until = time.monotonic() + 10
                while not server.started:
                    assert thread.is_alive() and time.monotonic() < until
                    time.sleep(.05)
                env = dict(os.environ, PAPERMAP_DISPOSABLE_FIXTURE="1", PM_SCREENSHOTS=str(args.screenshots or ""))
                subprocess.run(["node", str(ROOT / "tests/browser/tracking_recovery.cjs"), f"http://127.0.0.1:{port}"],
                               check=True, env=env, timeout=100)
                assert reg.one("SELECT count(*) FROM track_hits WHERE source='europepmc'")[0] == 3
                assert not reg.query("SELECT * FROM llm_calls")
                assert not reg.query("SELECT * FROM track_cursors WHERE source='pubmed' AND last_success IS NOT NULL")
            finally:
                server.should_exit = True
                thread.join(10)
                reg.close()


if __name__ == "__main__":
    main()
