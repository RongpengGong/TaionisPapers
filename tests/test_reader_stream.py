"""Progress, termination and parity with the original uncapped rectangle search."""
import json
from threading import Thread

import pytest

from papermap import ocr, pdf_tasks, reader, reader_find
from papermap.evidence import document_revision
from .conftest import OWN_DOI, make_pdf
from .test_reader import client


@pytest.fixture
def books(monkeypatch):
    books = reader_find.Books()
    monkeypatch.setattr(reader, "_BOOKS", books)
    monkeypatch.setattr(pdf_tasks, "_enabled", False)
    return books


def unpack(batches):
    frames = list(batches)
    assert all(len(f["hits"]) <= 128 for f in frames)
    assert [f["done"] for f in frames] == [False] * (len(frames) - 1) + [True]
    scanned = [f["scanned"] for f in frames]
    assert scanned == sorted(scanned) and scanned[-1] == frames[-1]["pages"]
    return [h for frame in frames for h in frame["hits"]]


def test_dense_page_all_rectangles_and_no_partial_replay(tmp_path, books, monkeypatch):
    pdf = make_pdf(tmp_path / "dense.pdf", ["cell " * 390, "cell final page"])
    expected = reader.search(pdf, "cell", 10000)
    assert len(expected) == 391
    assert reader.search(pdf, "cell") == expected[:300]
    book = books.get(document_revision(pdf))
    stream = reader.search_batches(pdf, "cell")
    first = next(stream)
    assert first["hits"] == expected[:128] and not first["done"]
    stream.close()
    assert book.recall("cell", 0) is None
    assert unpack(reader.search_batches(pdf, "cell")) == expected
    assert book.bytes <= book.max_bytes and book.result_bytes <= 512 << 10
    monkeypatch.setattr(book, "find", lambda *args: pytest.fail("warm result not reused"))
    assert unpack(reader.search_batches(pdf, "cell")) == expected


def test_stop_pulling_stops_worker_and_does_not_hold_lock(tmp_path, books, monkeypatch):
    pdf = make_pdf(tmp_path / "long.pdf", ["Alpha Beta"] * 140)
    book = books.get(document_revision(pdf))
    stream = reader.search_batches(pdf, "Alpha")
    assert next(stream)["scanned"] == 1 and list(book.pages) == [0]
    work = Thread(target=reader.search, args=(pdf, "Beta", 1), daemon=True)
    work.start()
    work.join(3)
    assert not work.is_alive()
    stream.close()
    assert list(book.pages) == [0]
    miss = reader.search_batches(pdf, "no such phrase")
    assert next(miss)["scanned"] <= 32
    miss.close()
    assert len(book.pages) <= 32
    assert not unpack(reader.search_batches(pdf, "no such phrase"))
    assert not unpack(reader.search_batches(pdf, "x"))
    a, b = [reader.search_batches(pdf, q) for q in ["Alpha", "Beta"]]
    next(a)
    next(b)
    assert len(unpack(a)) == 139 and len(unpack(b)) == 139
    assert len(unpack(reader.search_batches(pdf, "Alpha"))) == 140


def test_revision_ocr_and_warmup(tmp_path, books, monkeypatch):
    pdf = make_pdf(tmp_path / "a.pdf", ["Native text", "Native text"])
    revision = document_revision(pdf)
    cache = ocr.cache_for(pdf, tmp_path)
    monkeypatch.setattr(ocr, "page_words", lambda *a, **k: pytest.fail("unexpected OCR"))
    monkeypatch.setattr(ocr, "scanned_document", lambda doc: False)
    reader.warm_search(pdf, revision)  # disabled in inline mode
    reader._warm_search(pdf, "expired")
    assert not books.books
    reader._warm_search(pdf, revision)
    assert not cache.exists() and list(books.get(revision).pages) == [0]
    assert len(unpack(reader.search_batches(pdf, "Native", cache))) == 2
    ocr._store(cache / "1.json", [[3, 5, 23, 18, "已识别", "line"]])
    assert len(unpack(reader.search_batches(pdf, "Native", cache))) == 1
    assert unpack(reader.search_batches(pdf, "识别", cache))[0]["page"] == 1
    assert unpack(reader.search_batches(pdf, "识", cache))[0]["page"] == 1
    (cache / "1.json").unlink()
    assert len(unpack(reader.search_batches(pdf, "Native", cache))) == 2
    s = reader.search_batches(pdf, "text")
    assert next(s)["scanned"] == 1
    make_pdf(tmp_path / "new.pdf", ["Different"]).replace(pdf)
    with pytest.raises(OSError, match="before search"):
        next(s)
    assert not unpack(reader.search_batches(pdf, "Native"))


def test_http_stream_and_plain_json(config, registry, pdfs, books, monkeypatch):
    c, _, _ = client(config, registry, pdfs)
    pid = registry.paper_by_doi(OWN_DOI)["id"]
    root = f"/api/reader/{pid}"
    rev = c.get(root + "/info").json()["revision"]
    hdr = {"X-PaperMap-Revision": rev, "Accept": "application/x-ndjson"}
    assert c.get(root + "/prepare-search", headers=hdr).status_code == 204
    url = root + "/search?q=fibroblast"
    assert c.get(url, headers={**hdr, "X-PaperMap-Revision": "old"}).status_code == 409
    resp = c.get(url, headers=hdr)
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("application/x-ndjson")
    assert "no-store" in resp.headers["cache-control"]
    assert unpack(json.loads(line) for line in resp.iter_lines()) == c.get(url).json() != []

    def interrupted(*a, **kw):
        yield {"hits": [], "scanned": 1, "pages": 2, "done": False}
        raise OSError("private file name")

    monkeypatch.setattr(reader, "search_batches", interrupted)
    resp = c.get(url, headers=hdr)
    assert "private" not in resp.text and json.loads(resp.text.splitlines()[-1]) == {"error": "search"}


def test_persistent_layout_reuse_corruption_and_slot_collisions(tmp_path, books, monkeypatch):
    from papermap import native_core

    monkeypatch.delenv("PAPERMAP_DISABLE_NATIVE", raising=False)
    if not native_core.engine():
        pytest.skip("optional Rust extension")
    pdf = make_pdf(tmp_path / "geometry.pdf", ["Native text", "More native text"])
    path = tmp_path / "layouts"
    expected = reader.search(pdf, "text")
    revision = document_revision(pdf)
    storage = reader_find.GeometryCache(path, revision)
    assert storage.load(0) is None
    books.discard(revision)
    assert unpack(reader.search_batches(pdf, "text", layout_dir=path)) == expected
    assert storage.load(0) is not None
    with monkeypatch.context() as m:
        m.setattr(reader_find, "_layout", lambda *a: pytest.fail("layout decoded twice"))
        books.discard(revision)
        assert len(unpack(reader.search_batches(pdf, "native", layout_dir=path))) == 2

    from zlib import compress
    slot = storage._slot(0)
    layout = storage.load(0)
    raw = layout.packed()
    flag = len(storage._header(0))
    assert slot.read_bytes()[flag:] == b"\0" + raw
    with monkeypatch.context() as m:
        bound = flag + 1 + len(compress(raw, 1))
        assert bound < slot.stat().st_size
        m.setattr(storage, "SLOT_BYTES", bound)
        storage.save(0, layout)
        assert slot.stat().st_size == bound and slot.read_bytes()[flag] == 1
        assert storage.load(0).packed() == raw
        slot.write_bytes(slot.read_bytes() + b"x")
        assert storage.load(0) is None
        m.setattr(storage, "SLOT_BYTES", bound - 1)
        storage.save(0, layout)
        assert storage.load(0) is None
    storage.save(0, layout)
    other = reader_find.GeometryCache(path, "other")
    other.start = storage.start
    assert other.load(0) is None
    for bad in [b"bad", slot.read_bytes()[:-2], storage._header(0) + b"\1" + compress(b"wrong"),
                storage._header(0) + b"\2" + raw, storage._header(0) + b"\1" + compress(raw) + b"x",
                storage._header(0) + b"\1" + compress(b"x" * (storage.MAX_RAW + 20)),
                slot.read_bytes() + b"x" * storage.SLOT_BYTES]:
        slot.write_bytes(bad)
        assert storage.load(0) is None
        books.discard(revision)
        assert unpack(reader.search_batches(pdf, "text", layout_dir=path)) == expected
        assert storage.load(0) is not None
    unwritable = tmp_path / "file"
    unwritable.write_text("untouched")
    books.discard(revision)
    assert unpack(reader.search_batches(pdf, "text", layout_dir=unwritable)) == expected
    assert unwritable.read_text() == "untouched"
    assert len(list(storage.root.iterdir())) == 2
    assert all(f.stat().st_size <= storage.SLOT_BYTES for f in storage.root.iterdir())
    monkeypatch.setenv("PAPERMAP_DISABLE_NATIVE", "1")
    books.discard(revision)
    assert unpack(reader.search_batches(pdf, "text", layout_dir=path)) == expected


def test_real_http_disconnect_does_not_run_the_rest_of_a_scan(config, registry, pdfs, books, monkeypatch):
    """TestClient buffers the entire response, so exercise actual ASGI cancellation."""
    from contextlib import closing
    import socket
    from threading import Event
    import time

    import httpx
    import uvicorn

    c, _, _ = client(config, registry, pdfs)
    pid = registry.paper_by_doi(OWN_DOI)["id"]
    root = f"/api/reader/{pid}"
    pages, unblock, stopped = [], Event(), Event()

    def slow(*args, **kwargs):
        try:
            for i in range(500):
                if i:
                    unblock.wait(3)
                    time.sleep(.01)
                pages.append(i)
                yield {"hits": [], "scanned": i + 1, "pages": 500, "done": i == 499}
        finally:
            stopped.set()

    monkeypatch.setattr(reader, "search_batches", slow)
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(c.app, lifespan="off", log_level="error", ws="none"))
        worker = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 4
            while not server.started and time.monotonic() < deadline:
                time.sleep(.01)
            assert server.started
            with httpx.Client(base_url=url, trust_env=False, timeout=3) as web:
                with web.stream("GET", root + "/search?q=some", headers={"Accept": "application/x-ndjson"}) as r:
                    assert r.status_code == 200 and json.loads(next(r.iter_lines()))["scanned"] == 1
                    assert pages == [0]  # the first frame was available before completion
                unblock.set()
                assert web.get(root + "/info").status_code == 200
                assert stopped.wait(2), (len(pages), pages[:8])
                assert len(pages) <= 3
        finally:
            unblock.set()
            server.should_exit = True
            worker.join(4)
            assert not worker.is_alive()


def test_cropped_pages_annotations_and_rotations(tmp_path, books):
    import pymupdf
    from .test_reader_performance import _reference

    pdf = tmp_path / "cropped.pdf"
    with pymupdf.open() as doc:
        for angle in (0, 90, 180, 270):
            page = doc.new_page(width=660, height=920)
            page.insert_text((55, 88), "Original text and exam-\nple across lines")
            page.insert_text((72, 222), "中文符号", fontname="china-s")
            page.insert_text((520, 530), "Original rotated fragment", rotate=90)
            page.add_freetext_annot(pymupdf.Rect(100, 350, 370, 400), "Original annotation")
            page.set_cropbox(pymupdf.Rect(35, 40, 630, 780))
            page.set_rotation(angle)
        doc.save(pdf)
    for query in ("Original", "example", "中", "符号", "annotation", "rotated"):
        reference = _reference(pdf, query)
        books.discard(document_revision(pdf))
        assert unpack(reader.search_batches(pdf, query)) == reference


def _active_document():
    return reader._ACTIVE_SCAN[0] if reader._ACTIVE_SCAN else None


def test_isolated_worker_closes_on_interruption_completion_and_tab_switch(tmp_path, monkeypatch):
    import os
    reader._reset_pool(wait=True)
    monkeypatch.delenv("PAPERMAP_INLINE_PDF", raising=False)
    monkeypatch.setattr(pdf_tasks, "_enabled", True)
    a = make_pdf(tmp_path / "a.pdf", ["alpha"] * 90)
    b = make_pdf(tmp_path / "b.pdf", ["beta"] * 90)
    try:
        first = reader.search_batches(a, "alpha")
        assert next(first)["scanned"] == 1
        worker = reader._render_pool().workers[1]

        def active():
            return worker.submit(_active_document).result(timeout=10)

        before = active()
        assert bool(before) == (os.name != "nt")
        second = reader.search_batches(b, "beta")
        assert next(second)["scanned"] == 1
        after = active()
        assert os.name == "nt" or (before != after and after)
        first.close()
        assert active() == after  # cancelling an earlier query cannot close the live one
        assert len(unpack(second)) == 89
        assert active() is None
        first = reader.search_batches(a, "alpha")
        next(first)
        first.close()
        assert active() is None
        assert len(unpack(reader.search_batches(a, "alpha"))) == 90
        assert active() is None
        assert not reader._ACTIVE_SCAN
    finally:
        reader._reset_pool(wait=True)
