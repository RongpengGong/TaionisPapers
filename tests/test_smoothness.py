"""Smoothness work (2026-12-14): the stall monitor names what blocks, the reader's text layer is cached and
computed outside the app process, backlinks do not re-read unchanged notes, long lists are paged."""
import asyncio
import json
import sys
import threading
import time
from contextlib import suppress

import pytest
from fastapi.testclient import TestClient

from papermap import notelinks, perfmon, reader
from papermap.evidence import document_revision
from papermap.web.app import create_app

from .conftest import BODY, OWN_DOI, make_pdf
from .test_pipeline import make_pipeline


def test_monitor_records_a_thread_hogging_the_interpreter(monkeypatch):
    perfmon.reset()
    monkeypatch.setattr(perfmon, "_log", None)
    perfmon.start()
    time.sleep(0.1)

    def hog():  # pure-Python work never releases the GIL for long
        end = time.perf_counter() + 0.6
        while time.perf_counter() < end:
            sum(i * i for i in range(2000))

    old = __import__("sys").getswitchinterval()
    __import__("sys").setswitchinterval(0.5)  # make the hog hold the interpreter like a C extension would
    try:
        t = threading.Thread(target=hog, name="hog")
        t.start()
        t.join()
    finally:
        __import__("sys").setswitchinterval(old)
    time.sleep(0.1)
    stalls = [s for s in perfmon.recent() if s["kind"] == "gil"]
    assert stalls and any("hog" in w for s in stalls for w in s["where"])
    assert perfmon.summary()["gil"] >= 1


def test_monitor_names_the_request_that_blocks_the_event_loop(monkeypatch):
    perfmon.reset()
    monkeypatch.setattr(perfmon, "_log", None)

    async def scenario():
        probe = asyncio.get_running_loop().create_task(perfmon.loop_probe())
        await asyncio.sleep(0.05)
        perfmon.request_started(1, "POST /api/slow")
        time.sleep(0.3)  # a blocking call inside an async handler
        perfmon.request_finished(1)
        await asyncio.sleep(0.05)
        probe.cancel()

    asyncio.run(scenario())
    loop = [s for s in perfmon.recent() if s["kind"] == "loop"]
    assert loop and "POST /api/slow" in loop[0]["where"][0]


def test_background_probes_park_and_still_detect_first_blocking_request(monkeypatch):
    perfmon.reset()
    monkeypatch.setattr(perfmon, "_log", None)
    perfmon.set_foreground(False)

    async def scenario():
        probe = asyncio.create_task(perfmon.loop_probe())
        await asyncio.sleep(0)
        assert not perfmon._sampling.is_set() and perfmon._parked
        # Idle timer coalescing must not be reported as a stalled window.
        time.sleep(0.16)
        await asyncio.sleep(0)
        assert not perfmon.recent()
        perfmon.request_started(42, "GET /remote")
        try:
            assert perfmon._sampling.is_set()
            time.sleep(0.2)
        finally:
            perfmon.request_finished(42)
        await asyncio.sleep(0.04)
        assert not perfmon._sampling.is_set() and perfmon._parked
        assert any("GET /remote" in w for s in perfmon.recent() for w in s["where"])
        await asyncio.to_thread(perfmon.set_foreground, True)
        assert perfmon._sampling.is_set() and not perfmon._parked
        perfmon.set_foreground(False)
        await asyncio.sleep(0.05)
        probe.cancel()
        with suppress(asyncio.CancelledError):
            await probe
        assert not perfmon._parked

    try:
        asyncio.run(scenario())
    finally:
        perfmon.set_foreground(True)
        perfmon.reset()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS window notifications")
def test_mac_monitor_follows_key_windows_and_unsubscribes(monkeypatch):
    import AppKit as A
    from unittest.mock import Mock

    from papermap.desktop import _monitor_mac_windows

    app = Mock()
    app.isActive.return_value = True
    key = app.keyWindow.return_value
    key.occlusionState.return_value = A.NSWindowOcclusionStateVisible
    monkeypatch.setattr(A, "NSApp", lambda: app)
    center = A.NSNotificationCenter.defaultCenter()
    stop = _monitor_mac_windows()
    try:
        assert not perfmon._sampling.is_set()
        center.postNotificationName_object_(A.NSWindowDidBecomeKeyNotification, None)
        assert perfmon._sampling.is_set()
        key.occlusionState.return_value = 0
        center.postNotificationName_object_(A.NSWindowDidChangeOcclusionStateNotification, None)
        assert not perfmon._sampling.is_set()
        key.occlusionState.return_value = A.NSWindowOcclusionStateVisible
        app.isActive.return_value = False
        center.postNotificationName_object_(A.NSWindowDidChangeOcclusionStateNotification, None)
        assert not perfmon._sampling.is_set()
        app.isActive.return_value = True
        center.postNotificationName_object_(A.NSApplicationDidBecomeActiveNotification, None)
        assert perfmon._sampling.is_set()
        center.postNotificationName_object_(A.NSApplicationDidResignActiveNotification, None)
        assert not perfmon._sampling.is_set()
        center.postNotificationName_object_(A.NSWindowDidBecomeKeyNotification, None)
        assert perfmon._sampling.is_set()
        center.postNotificationName_object_(A.NSWindowDidResignKeyNotification, None)
        assert not perfmon._sampling.is_set()
    finally:
        stop()
    center.postNotificationName_object_(A.NSWindowDidResignKeyNotification, None)
    assert perfmon._sampling.is_set()


def test_reader_text_layer_is_cached_and_reused(tmp_path, monkeypatch):
    pdf = make_pdf(tmp_path / "p.pdf", [f"#Title\n{BODY}\n{BODY}"])
    ocr_cache, layers = tmp_path / "ocr", tmp_path / "layers"
    first = reader.page_layer_cached(pdf, 0, ocr_cache, layers)
    assert first["source"] == "pdf" and first["words"]
    stored = layers / reader.LAYER_VERSION / document_revision(pdf) / "0.json"
    assert json.loads(stored.read_text()) == first
    # the second time nothing is extracted again
    monkeypatch.setattr(reader, "_render_pool", lambda: (_ for _ in ()).throw(AssertionError("recomputed")))
    monkeypatch.setattr(reader, "page_layer", lambda *a, **k: (_ for _ in ()).throw(AssertionError("recomputed")))
    assert reader.page_layer_cached(pdf, 0, ocr_cache, layers) == first


def test_reader_text_layer_falls_back_in_process_and_skips_caching_near_empty_pages(tmp_path, monkeypatch):
    pdf = make_pdf(tmp_path / "scan.pdf", ["#x"])

    class Broken:
        def submit(self, *a, **k):
            raise RuntimeError("no worker")

    monkeypatch.setattr(reader, "_render_pool", lambda: Broken())
    layer = reader.page_layer_cached(pdf, 0, tmp_path / "ocr", tmp_path / "layers")
    assert layer["source"] == "pdf"
    assert not (tmp_path / "layers").exists()  # a page with almost no text may be a scan: try again next time


def test_backlinks_reread_only_changed_notes(config, registry, pdfs, monkeypatch):
    pipe, _ = make_pipeline(config, registry)
    assert pipe.handle_path(pdfs["paper"]) == "processed"
    pid = registry.paper_by_doi(OWN_DOI)["id"]
    stem = registry.get_paper(pid)["kb_path"][:-3]
    jot = config.knowledge_dir / "notes" / "2026-12-14-1000-abc123.md"
    jot.parent.mkdir(parents=True, exist_ok=True)
    jot.write_text(f"See [[{stem}|this]] for the margin.", "utf-8")
    assert [b["kind"] for b in notelinks.backlinks(registry, config.knowledge_dir, pid)] == ["jot"]
    reads = []
    real = notelinks._targets
    monkeypatch.setattr(notelinks, "_targets", lambda text: reads.append(1) or real(text))
    assert len(notelinks.backlinks(registry, config.knowledge_dir, pid)) == 1
    assert reads == []  # nothing changed: the cached link targets are used
    jot.write_text("No links any more, and a longer text.", "utf-8")
    assert notelinks.backlinks(registry, config.knowledge_dir, pid) == [] and reads


def test_long_resource_lists_are_paged(config, registry, pdfs):
    from papermap import resources as res

    pipe, _ = make_pipeline(config, registry)
    assert pipe.handle_path(pdfs["paper"]) == "processed"
    pid = registry.paper_by_doi(OWN_DOI)["id"]
    res.store(registry, pid, [{"kind": "geo", "label": "GEO", "accession": f"GSE{100000 + i}", "url": "https://x",
                               "role": "", "page": 0, "context": "data"} for i in range(250)])
    c = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    page = c.get("/resources").text
    assert "GSE100000" in page and "250 条" in page
    page = c.get("/resources?limit=100").text
    assert page.count("<code>GSE") == 100 and "limit=700" in page and "limit=100000" in page
    assert c.get("/resources.csv").text.count("GSE1") == 250  # the export keeps everything


def test_status_page_shows_smoothness(config, registry):
    pipe, _ = make_pipeline(config, registry)
    perfmon.start()
    c = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    assert "界面流畅度" in c.get("/status").text


def test_monitor_rotates_complete_utf8_lines_during_long_session(tmp_path, monkeypatch):
    log = tmp_path / "perf.jsonl"
    monkeypatch.setattr(perfmon, "_log", log)
    monkeypatch.setattr(perfmon, "_LOG_LIMIT", 190)
    try:
        for i in range(25):
            perfmon._record("test", 0.125, [f"测试 {i}"])
        old = log.with_suffix(".old.jsonl")
        assert set(tmp_path.iterdir()) == {log, old}
        for path in (old, log):
            assert 0 < path.stat().st_size <= 190
            assert all(json.loads(line)["ms"] == 125 for line in path.read_text("utf-8").splitlines())
        assert json.loads(log.read_text("utf-8").splitlines()[-1])["where"] == ["测试 24"]
    finally:
        perfmon.reset()
