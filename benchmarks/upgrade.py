"""Exercise an actual app executable against a disposable library created by an old checkout.

The local HTTP test double responds only to translation prompts. The app binds to
a random loopback port with tracking, updates and auto-backup disabled. No personal
configuration is loaded. Supply a non-confidential text PDF for the background job.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx


class Model(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path == "/v1/chat/completions" and data["model"] == "local-fixture"
        prompt = data["messages"][-1]["content"]
        assert "【源文】" in prompt
        self.server.calls += 1
        source = prompt.split("【源文】")[1].split("【约束要求】")[0]
        ids = re.findall(r"^\[(\d+)\]", source, re.M)
        text = "\n\n".join(f"[{n}] 本机测试译文第{n}段" for n in ids) if ids else "本机测试译文"
        time.sleep(.045)
        response = {"id": "local", "object": "chat.completion", "created": 1, "model": data["model"],
                    "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
        payload = json.dumps(response).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def long_document(registry, pid, pdf, stamp):
    """Mix portrait and landscape pages and persist three annotations per page."""
    import pymupdf

    with pymupdf.open() as doc:
        for i in range(360):
            width, height = (842, 595) if i % 3 == 0 else (595, 842)
            page = doc.new_page(width=width, height=height)
            page.insert_text((50, 90), f"Section {i+1} marker{i+1:04d} document search")
            page.insert_text((50, 110), "This is a local long document fixture for mixed page sizes.")
            page.insert_text((50, 130), "中文标注与搜索", fontname="china-s")
        doc.save(pdf)
    with registry.transaction() as con:
        con.executemany("INSERT INTO annotations(paper_id,page,rects_json,text,color,note,created_at,updated_at) "
                        "VALUES(?,?,?,?,'yellow','',?,?)",
                        ((pid, i, json.dumps([[50, y, 150, y + 12]]), f"Remark {i} {y}", stamp, stamp)
                         for i in range(360) for y in (80, 100, 120)))


def fixture(args, folder, model_port, port):
    sys.path[:0] = [str(args.repo / "src"), str(args.repo)]
    import papermap
    from papermap import config, evidence, library, pdf_extract, search
    from papermap.registry import Registry
    from tests.conftest import make_pdf

    assert Path(papermap.__file__).resolve().is_relative_to(args.repo.resolve())
    service = dict(id="fixture", kind="custom", name="Offline test", base_url=f"http://127.0.0.1:{model_port}/v1",
                   model="local-fixture", api_key="fixture-only", protocol="openai")
    cfg = config.from_dict({"data_dir": str(folder / "data"), "inbox_dirs": [str(folder / "inbox")],
                            "output_language": "zh", "taxonomy_file": "liver_omics",
                            "web": {"host": "127.0.0.1", "port": port}, "update_check": False,
                            "tracking": {"enabled": False}, "backup": {"enabled": False},
                            "translation": {"services": [service], "default": "fixture", "fallback_to_main": False}},
                           path=folder / "data" / "config.yaml")
    cfg.ensure_dirs()
    cfg.save()
    reg = Registry(cfg.db_path)
    stamp = "2026-01-05T00:00:00+00:00"
    with reg.transaction() as con:
        con.executemany("INSERT INTO papers(id,title,abstract,status,created_at,updated_at) VALUES(?,?,?,'done',?,?)",
                        ((i, f"Sample {i}", "Metadata " * 60, stamp, stamp) for i in range(1, args.papers - 24)))
    for i in range(25):
        stem = f"Document{i:02}"
        title, rel = f"Example {i}", f"papers/{stem}/{stem}.md"
        pid = reg.create_paper(title=title, status="done", kb_path=rel, first_author="Demo", year=2025)
        card = cfg.knowledge_dir / rel
        card.parent.mkdir(parents=True, exist_ok=True)
        card.write_text(f"# {title}\n\n保留卡片第{i}篇。{'测试 h2O' if i % 5 == 0 else ''}", encoding="utf-8")
        library.ensure_notes(cfg.knowledge_dir, rel, title, "zh", "初始笔记与原文证据。")
        pdf = card.with_suffix(".pdf")
        if i == 24:
            shutil.copyfile(args.pdf, pdf)
        elif i == 9 and args.long_reader:
            long_document(reg, pid, pdf, stamp)
        else:
            make_pdf(pdf, [f"#Reader {i} page {n}\n" + (f"The original passage about this document number {i}. " * 25)
                           for n in range(1, 7)])
        meta = pdf.stat()
        revision = pdf_extract.sha256_file(pdf)
        reg.upsert_file(revision, str(pdf), meta.st_size, meta.st_mtime, pid)
        search.index_paper(cfg.knowledge_dir, reg, pid, pdf)
        if i == 23:
            evidence.add_entry(reg, 0, "Saved original", pid, 1, revision, [[50, 50, 200, 80]], "Reader 23 page 2",
                               "native", "pending", "")
    assert pid == args.papers
    assert reg.one("SELECT count(*) FROM papers")[0] == args.papers
    assert len(search.search(reg, "保留")) == 25
    print(json.dumps({"created_by": papermap.__version__, "papers": args.papers, "pdfs": 25}), flush=True)
    reg.close()
    return cfg, card


def wait_ready(client, proc, n):
    t = time.monotonic()
    while time.monotonic() - t < 90:
        if proc.poll() is not None:
            raise RuntimeError(f"app exited with {proc.returncode}")
        try:
            r = client.get("/api/state")
            if r.status_code == 200:
                assert r.json()["papers"] == n
                return round((time.monotonic() - t) * 1000)
        except httpx.TransportError:
            pass
        time.sleep(.05)
    raise RuntimeError("local server not ready")


def check_idle(proc, client, reader):
    """Verify real idle delays in the packaged process, then restart a reader job."""
    import psutil

    parent = psutil.Process(proc.pid)

    def workers():
        result = []
        for child in parent.children(recursive=True):
            try:
                if "--multiprocessing-fork" in child.cmdline():
                    result.append(child.memory_info().rss)
            except psutil.NoSuchProcess:
                pass
        return result

    def search():
        rows = client.get(reader + "/search", params={"q": "Reader"}).raise_for_status().json()
        assert len(rows) >= 6
        return rows

    expected = search()
    initial = workers()
    assert 2 <= len(initial) <= 3, initial
    print(json.dumps({"idle_start_workers": len(initial), "sum_rss_mb": round(sum(initial) / 1e6, 1)}), flush=True)
    start = time.monotonic()
    samples = []
    while time.monotonic() - start < 145:
        time.sleep(2)
        current = workers()
        if not samples or samples[-1]["workers"] != len(current):
            samples.append({"seconds": round(time.monotonic() - start, 1), "workers": len(current)})
        if not current:
            break
    assert not workers(), samples
    assert search() == expected
    assert workers()
    print(json.dumps({"idle": samples, "resumed": True}), flush=True)


def check(args, folder, model):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    cfg, card = fixture(args, folder, model.server_port, port)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PAPERMAP_", "OPENAI_", "DEEPSEEK_"))}
    env.update(HOME=str(folder), USERPROFILE=str(folder), HTTP_PROXY="http://127.0.0.1:9",
               HTTPS_PROXY="http://127.0.0.1:9", NO_PROXY="localhost,127.0.0.1")
    if args.python_only:
        env["PAPERMAP_DISABLE_NATIVE"] = "1"
    mode = ["app", "--background"] if args.desktop else ["serve", "--port", str(port)]
    app = [str(args.app), "--config", str(cfg.path), *mode]
    print(json.dumps({"mode": mode[0], "disable_native": args.python_only, "baseline": args.baseline}), flush=True)
    native_resume = (args.study and args.desktop and args.graceful_quit and sys.platform == "darwin")
    workspace_file = cfg.data_dir / "reading-workspace.json"
    for attempt in (1, 2):
        with (folder / f"server-{attempt}.log").open("wb") as log:
            proc = subprocess.Popen(app, cwd=folder, stdout=log, stderr=subprocess.STDOUT, env=env)
        try:
            with httpx.Client(base_url=url, trust_env=False, timeout=30) as client:
                print(json.dumps({"open": attempt, "ready_ms": wait_ready(client, proc, args.papers)}), flush=True)
                if native_resume and attempt == 2:
                    # Prove that the second desktop actually writes the restored state on quit.
                    workspace_file.rename(folder / "seed-before.json")
                home = client.get("/").raise_for_status().text
                if args.desktop and sys.platform == "darwin":
                    assert "data-native-glass" in home.split("<head>")[0], "Expected the native desktop server"
                csrf = re.search(r'data-csrf="([^"]+)"', home)[1]
                results = client.get("/search", params={"q": "保留"}).raise_for_status().text
                assert results.count('class="sg-title" href="/?id=') == 25
                single = client.get("/search", params={"q": "留", "kind": "card"}).raise_for_status().text
                assert single.count('class="sg-title" href="/?id=') == 25
                pair = client.get("/search", params={"q": "H2", "kind": "card"}).raise_for_status().text
                assert pair.count('class="sg-title" href="/?id=') == 5
                ranked_ids = []
                for _ in range(2):
                    page = client.get("/search", params={"q": "保留卡片", "kind": "card"}).raise_for_status().text
                    ranked_ids.append(re.findall(r'class="sg-title" href="/\?id=(\d+)"', page))
                assert len(set(ranked_ids[0])) == 25 and ranked_ids[0] == ranked_ids[1]
                reader = f"/api/reader/{args.papers - 1}"
                assert len(client.get(reader + "/info").raise_for_status().json()["pages"]) == 6
                entry = client.get(reader + "/evidence/1").raise_for_status().json()
                assert entry["page"] == 1 and entry["quote"] == "Reader 23 page 2"
                assert client.get(reader + "/page/1.png?scale=1").content[:4] == b"\x89PNG"
                assert client.get(reader + "/page/1/words").raise_for_status().json()
                if attempt == 1:
                    if args.browser:
                        subprocess.run(["node", str(Path(__file__).with_name("interactions.cjs")), url,
                                        str(args.papers)], check=True, timeout=120)
                    else:
                        response = client.post(f"/paper/{args.papers}/translate",
                                               json={"csrf": csrf, "service": "fixture"}).json()
                        assert response["ok"], response
                if attempt == 1 and args.webkit:
                    extra = ["--study"] if args.study else ["--long-reader"] if args.long_reader else []
                    subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("webkit.py")), url,
                                    str(args.papers), *extra], check=True, timeout=120)
                with closing(sqlite3.connect(cfg.db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                    end = time.monotonic() + 120
                    while time.monotonic() < end:
                        job = db.execute("SELECT status FROM jobs WHERE kind='translate' ORDER BY id DESC LIMIT 1").fetchone()
                        if job and job[0] in ("done", "needs_review"):
                            break
                        if job and job[0] not in ("running", "queued"):
                            raise RuntimeError(f"unexpected job status {job}")
                        time.sleep(.15)
                    else:
                        raise RuntimeError("translation did not finish")
                    assert model.calls > 0
                    saved = card.with_suffix(".translation.json")
                    data = json.loads(saved.read_bytes())
                    assert data["revision"] == hashlib.sha256(args.pdf.read_bytes()).hexdigest()
                    assert any("本机测试译文" in p["tr"] for p in data["paragraphs"])
                    assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
                    assert not db.execute("PRAGMA foreign_key_check").fetchone()
                    if not args.baseline:
                        assert db.execute("SELECT complete FROM search_build").fetchone()[0] == 1
                        assert not db.execute("SELECT 1 FROM search_rows WHERE han<0").fetchone()
                        columns = {row[1] for row in db.execute("PRAGMA table_info(search_rows)")}
                        if "singles" in columns:
                            assert not db.execute("SELECT 1 FROM search_rows WHERE singles=0").fetchone()
                        if "ascii_pairs" in columns:
                            assert not db.execute("SELECT 1 FROM search_rows WHERE ascii_pairs IS NULL").fetchone()
                        assert db.execute("SELECT count(*) FROM search_han").fetchone() == db.execute(
                            "SELECT count(*) FROM search_rows WHERE han>0").fetchone()
                        assert db.execute("SELECT count(*) FROM search_rows").fetchone() == db.execute(
                            "SELECT count(*) FROM search_index").fetchone()
                        assert db.execute("SELECT count(*) FROM maintenance_revisions").fetchone()[0] == 25
                    if attempt == 2 and args.browser:
                        hit = client.get("/search", params={"q": "保留输入"}).raise_for_status().text
                        assert f'class="sg-title" href="/?id={args.papers - 1}"' in hit
                        notes = card.parent.parent / "Document23" / "Document23.notes.md"
                        saved_note = notes.read_text(encoding="utf-8")
                        assert "保留输入 " + "Notebook entry while translating. " * 3 + "不丢字" in saved_note
                        assert "初始笔记与原文证据。" in saved_note
                    print(json.dumps({"open": attempt, "job": job[0], "local_calls": model.calls,
                                      "paragraphs": len(data["paragraphs"]), "integrity": "ok"}), flush=True)
                if attempt == 1 and args.workspace:
                    workspace = Path(__file__).resolve().parents[1] / "tests/browser/reading_workspace.cjs"
                    subprocess.run(["node", str(workspace), url, str(args.papers)], check=True,
                                   env={**os.environ, "PAPERMAP_DISPOSABLE_FIXTURE": "1"}, timeout=100)
                if attempt == 1 and args.study:
                    study = Path(__file__).resolve().parents[1] / "tests/browser/study.cjs"
                    subprocess.run(["node", str(study), url, str(args.papers)], check=True,
                                   env={**os.environ, "PAPERMAP_DISPOSABLE_FIXTURE": "1",
                                        "PAPERMAP_TEST_FAKE_ANSWER": "0"}, timeout=100)
                if attempt == 1 and args.idle:
                    check_idle(proc, client, reader)
            if args.desktop and sys.platform == "darwin" and args.graceful_quit:
                # Exercise the native quit delegate of this exact fixture process.
                # SIGTERM alone skips the watcher's shutdown on macOS.
                from AppKit import NSRunningApplication
                # The local HTTP listener is ready before the native WebView.
                # A warm restart may complete all API checks during its first navigation.
                if args.app.with_name("PaperMap-service").is_file():
                    deadline = time.monotonic() + 15
                    while "PaperMap Tauri bridge ready" not in (folder / f"server-{attempt}.log").read_text(errors="replace"):
                        assert proc.poll() is None and time.monotonic() < deadline, "native WebView failed to load"
                        time.sleep(.05)
                app_process = NSRunningApplication.runningApplicationWithProcessIdentifier_(proc.pid)
                assert proc.poll() is None and app_process is not None
                assert Path(app_process.executableURL().path()).resolve() == args.app
                assert app_process.terminate()
                assert proc.wait(timeout=15) == 0
                server_log = (folder / f"server-{attempt}.log").read_text(errors="replace")
                desktop_log = cfg.logs_dir / "papermap.log"
                if desktop_log.exists():
                    server_log += desktop_log.read_text(errors="replace")
                if args.app.with_name("PaperMap-service").is_file():
                    assert "PaperMap Tauri bridge ready" in server_log, "missing native handshake"
                    assert "did not finish shutting down" not in server_log
                    assert "PaperMap desktop editors saved" in server_log, "missing editor save confirmation"
                    assert "leaked semaphore" not in server_log
                    print(json.dumps({"open": attempt, "tauri_bridge": "ok", "editor_flush": "ok"}), flush=True)
                assert "cleanup before exit failed" not in server_log
                assert "cannot join thread before it is started" not in server_log
                print(json.dumps({"open": attempt, "native_quit": "ok"}), flush=True)
        except BaseException:
            print((folder / f"server-{attempt}.log").read_text(errors="replace")[-1400:], file=sys.stderr)
            raise
        finally:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if native_resume:
            persisted = json.loads(workspace_file.read_text())
            if attempt == 1:
                assert persisted["mode"] == "library"
                group = []
                for number, page, zoom in ((23, 3, 1.15), (9, 315, 1.3)):
                    stem = f"Document{number:02}"
                    pdf = cfg.knowledge_dir / "papers" / stem / f"{stem}.pdf"
                    group.append({"id": str(args.papers - 24 + number),
                                  "reading": {"page": page, "offset": .02, "at": time.time_ns() // 1000,
                                              "revision": hashlib.sha256(pdf.read_bytes()).hexdigest(), "zoom": zoom}})
                persisted.update(mode="study", group=group, left=group[0]["id"], right=group[1]["id"],
                                 ratio=47, drawer="", focus="right")
                workspace_file.write_text(json.dumps(persisted))
            else:
                assert persisted["mode"] == "study" and persisted["ratio"] == 47, persisted
                assert [item["reading"]["page"] for item in persisted["group"]] == [3, 315], persisted
                assert [item["reading"]["zoom"] for item in persisted["group"]] == [1.15, 1.3], persisted
                print(json.dumps({"desktop_resume": "ok", "pages": [4, 316], "ratio": 47}), flush=True)
        if attempt == 1:
            calls = model.calls
        else:
            assert calls == model.calls, "restart repeated translation"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True, help="Pre-upgrade source tree, e.g. 0.2.50")
    parser.add_argument("--app", type=Path, required=True, help="Path to actual executable, not the .app directory")
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--papers", type=int, default=100000)
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--study", action="store_true", help="Exercise two PDFs, evidence and cross-paper search")
    parser.add_argument("--workspace", action="store_true", help="Exercise virtual rows, tabs and PDF resume on 0.5+")
    parser.add_argument("--graceful-quit", action="store_true", help="Check normal native shutdown on macOS.")
    parser.add_argument("--desktop", action="store_true", help="Run the real desktop entry point hidden")
    parser.add_argument("--python-only", action="store_true", help="Disable the optional matcher")
    parser.add_argument("--baseline", action="store_true", help="Run 0.2.50 itself, which lacks the derived tables")
    parser.add_argument("--long-reader", action="store_true", help="Run the mixed-size 360-page WebKit fixture")
    parser.add_argument("--idle", action="store_true", help="Observe real PDF worker release and resumption (~2 min)")
    parser.add_argument("--webkit", action="store_true", help="macOS with PyObjC-WebKit installed")
    args = parser.parse_args()
    if args.study:
        args.long_reader = True
    args.app = args.app.resolve()
    assert args.papers >= 501 and args.app.is_file() and args.pdf.is_file()
    with tempfile.TemporaryDirectory() as work, ThreadingHTTPServer(("127.0.0.1", 0), Model) as model:
        folder = Path(work)
        os.environ.update(HOME=work, USERPROFILE=work)
        model.calls = 0
        thread = threading.Thread(target=model.serve_forever, daemon=True)
        thread.start()
        try:
            check(args, folder, model)
        finally:
            model.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
