"""Exercise the actual packaged service with three starts and a disposable library.

No user profile, real papers, credentials, graphical windows or paid calls are needed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import httpx

from research_flow import Registry, config, seed, seed_shortlist

ENDPOINT = "/api/backup/portable"


@contextmanager
def service(binary, folder, primary):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "LANG", "LC_ALL") if k in os.environ}
    env.update(HOME=str(folder), TMPDIR=str(folder), USERPROFILE=str(folder), PAPERMAP_CONFIG=str(primary),
               HTTP_PROXY="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9", NO_PROXY="localhost,127.0.0.1")
    with (folder / "test.log").open("ab") as out:
        p = subprocess.Popen([str(binary), "serve", "--port", str(port)], cwd=folder, env=env,
                             stdout=out, stderr=subprocess.STDOUT)
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=15) as web:
                for _ in range(250):
                    if p.poll() is not None:
                        raise AssertionError("Fixture process failed")
                    try:
                        home = web.get("/memory?project=1").raise_for_status().text
                        break
                    except httpx.TransportError:
                        time.sleep(.10)
                else:
                    raise RuntimeError("Fixture did not start")
                assert "mem-project" in home
                csrf = re.search(r'data-csrf="([^"]+)"', home)[1]

                def post(path=ENDPOINT, **params):
                    data = web.post(path, json=dict(csrf=csrf, **params)).raise_for_status().json()
                    if not data["ok"]:
                        raise RuntimeError(f"Fixture action failed: {params.get('action')}")
                    return data

                yield web, csrf, post
        finally:
            p.terminate()
            p.wait(timeout=20)


def wait(web, *, fail=False):
    for _ in range(600):
        state = web.get(ENDPOINT + "/status").raise_for_status().json()["job"]
        if not state["running"]:
            assert bool(state.get("error")) == fail, state.get("error", "Expected failure")
            return state.get("result")
        time.sleep(.1)
    raise RuntimeError("Timed out waiting for fixture task")


def run(binary, folder, webkit=False):
    from tests.test_office_preview import sheet, word
    cfg = config.from_dict({"data_dir": str(folder / "data"), "inbox_dirs": [], "update_check": False,
                            "tracking": {"enabled": False}, "catch_downloads": {"enabled": False},
                            "backup": {"enabled": False, "dir": str(folder / "backup")}},
                           path=folder / "data/config.yaml")
    cfg.raw["translation"]["target_language"] = "zh"
    cfg.ensure_dirs()
    cfg.save()
    reg = Registry(cfg.db_path)
    try:
        seed(cfg, reg, folder)
        if webkit:
            seed_shortlist(cfg, reg)
            cfg.save()
    finally:
        reg.close()
    pwd = secrets.token_urlsafe(27)
    with service(binary, folder, cfg.path) as (web, csrf, post):
        if webkit:
            subprocess.run([sys.executable, str(Path(__file__).with_name("webkit.py")),
                            str(web.base_url).rstrip("/"), "3", "brief"], check=True, timeout=70)
        for route in ("/guide", "/tracking/brief", "/backup/portable", "/write", "/workbench?win=1",
                      "/static/research-memory.js", "/static/portable.js", "/static/welcome.js"):
            web.get(route).raise_for_status()
        assert web.get("/api/memory", params={"project": 1}).json()["counts"]["paper"] == 3
        headers = {"X-PaperMap-CSRF": csrf}
        for files in ({"current": ("New.docx", word()), "before": ("Old.docx", word(False))},
                      {"current": ("Data.xlsx", sheet())}):
            assert web.post("/api/workbench/office", headers=headers, files=files).raise_for_status().json()["ok"]
        post(action="inspect")
        assert wait(web)["counts"]["papers"] == 3
        post(action="create", password=pwd)
        created = wait(web)
        name = created["name"]
        assert created["counts"]["papers"] == 3
        post(action="restore", name=name, password=pwd + "!", confirmed=True)
        wait(web, fail=True)
        assert len(post(action="list")["libraries"]) == 1
        post(action="verify", name=name, password=pwd)
        assert wait(web)["counts"] == created["counts"]
        post(action="restore", name=name, password=pwd, confirmed=True)
        copy = wait(web)
        assert copy["counts"] == created["counts"]
        post("/api/memory", action="create", project=1, title="Original only", body="A", layer="project")
        post(action="select", library=copy["id"], confirmed=True)
        assert web.get("/api/memory", params={"project": 1, "q": "Original only"}).json()["items"]
    with service(binary, folder, cfg.path) as (web, _, post):
        assert any(row["current"] and row["id"] == copy["id"] for row in post(action="list")["libraries"])
        assert not web.get("/api/memory", params={"project": 1, "q": "Original only"}).json()["items"]
        assert web.get("/api/memory", params={"project": 1}).json()["counts"]["paper"] == 3
        post(action="select", library="original", confirmed=True)
    with service(binary, folder, cfg.path) as (web, _, post):
        assert post(action="list")["libraries"][0]["current"]
        assert web.get("/api/memory", params={"project": 1, "q": "Original only"}).json()["items"]
    print(json.dumps({"starts": 3, "restored_papers": 3, "original_preserved": True,
                      "bad_password_rejected": True, "office_formats": 2, "verified": True}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--service", type=Path, required=True)
    parser.add_argument("--webkit", action="store_true", help="Offscreen macOS WebKit brief and status checks")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        run(args.service.resolve(strict=True), Path(work), args.webkit)
