"""Fast and cold paths must agree, including after a file, OCR layer or tab changes."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import os
import random
import time

import pymupdf
import pytest

from papermap import native_core, ocr, pdf_tasks, reader, reader_find, render_cache, search, search_aux
from papermap.evidence import document_revision
from .conftest import make_pdf


@pytest.fixture
def books(monkeypatch):
    books = reader_find.Books()
    monkeypatch.setattr(reader, "_BOOKS", books)
    monkeypatch.setattr(pdf_tasks, "_enabled", False)
    return books


def test_reuse_discard_and_no_live_document(tmp_path, books, monkeypatch):
    first, second, third = [make_pdf(tmp_path / f"{n}.pdf", [f"Alpha {n} beta result", "Gamma"])
                            for n in range(3)]
    before = reader.search(first, "Alpha")
    digest = document_revision(first)
    entry = books.get(digest).pages[0]
    assert entry.layout is not None
    assert reader.search(second, "Gamma")
    with monkeypatch.context() as m:
        m.setattr(pymupdf.Page, "get_textpage", lambda *a, **k: pytest.fail("recalculated warm text"))
        assert reader.search(first, "beta")[0]["context"] == before[0]["context"]
        assert not reader.search(first, "missing")
        assert reader.search(first, "Alpha") == before
    assert reader.search(third, "Alpha")
    assert set(books.books) == {digest, document_revision(third)}
    assert books.get(digest).pages[0] is entry
    make_pdf(tmp_path / "new.pdf", ["new delta"]).replace(first)
    with pytest.raises(OSError, match="before search"):
        reader.search(first, "Alpha", revision=digest)
    assert not reader.search(first, "Alpha")
    assert reader.search(first, "delta")
    assert reader.search(first, "delta", 0) == []


def test_manual_ocr_wins_and_can_be_removed(tmp_path, books):
    pdf = make_pdf(tmp_path / "a.pdf", ["native text available"])
    cache = ocr.cache_for(pdf, tmp_path)
    assert reader.search(pdf, "native", cache=cache)
    recognized = [[3, 5, 23, 18, "已识别", "line"]]
    ocr._store(cache / "0.json", recognized)
    assert not reader.search(pdf, "native", cache=cache)
    assert reader.search(pdf, "识别", cache=cache)[0]["rect"] == recognized[0][:4]
    assert reader.search(pdf, "native")  # no OCR path on this request
    (cache / "0.json").unlink()
    assert reader.search(pdf, "native", cache=cache)
    assert not reader.search(pdf, "识别", cache=cache)


def test_mid_search_change_does_not_poison_cache(tmp_path, books, monkeypatch):
    pdf = make_pdf(tmp_path / "a.pdf", ["Original"])
    revision = document_revision(pdf)
    original = reader_find.Book.find

    def change(*args):
        hit = original(*args)
        if os.name != "nt":  # concurrent replacement while a file is open
            make_pdf(tmp_path / "b.pdf", ["Changed"]).replace(pdf)
        else:
            monkeypatch.setattr(reader, "document_revision", lambda _: "replaced")
        return hit

    monkeypatch.setattr(reader_find.Book, "find", change)
    with pytest.raises(OSError, match="during search"):
        reader.search(pdf, "Original")
    assert revision not in books.books


def test_limits_stream_the_tail_and_keep_small_pages(tmp_path, books):
    pdf = tmp_path / "many.pdf"
    with pymupdf.open() as doc:
        for i in range(122):
            page = doc.new_page()
            if i:
                page.insert_text((32, 90), f"Chapter {i} and sample")
        doc.save(pdf)
    book = books.get(document_revision(pdf))
    assert not reader.search(pdf, "missing")
    previous = book.pages.copy()
    assert 0 in previous and len(previous) == book.max_pages
    assert [r["page"] for r in reader.search(pdf, "chapter")] == list(range(1, 122))
    assert all(book.pages[i] is stored for i, stored in previous.items())
    assert 0 < book.bytes <= book.max_bytes
    with pymupdf.open(pdf) as doc:
        small = reader_find.Book(max_bytes=8)
        assert small.find(doc, 121, "Chapter", 1)
        assert not small.pages and small.bytes == 0


def test_rust_layout_matches_python_for_unicode_and_boundary_boxes(monkeypatch):
    monkeypatch.delenv("PAPERMAP_DISABLE_NATIVE", raising=False)
    core = native_core.engine()
    if core is None:
        pytest.skip("optional Rust extension")
    assert native_core.reader_self_test()
    rng = random.Random(1155)
    lines = []
    for y in range(0, 660, 12):
        chars = [{"bbox": (x, y, x + 7, y + 11), "c": rng.choice(
            ["中", "🧪", "a", "𠀀", "\n ", "\t", "ß", "\x1c", "\u3000", "İ", "e\u0301", "ff", ""])}
            for x in range(0, 550, 7)]
        lines.append({"bbox": [0., y, 560., y + 11], "spans": [{"chars": chars}]})
    raw = {"blocks": [{"type": 1}, {"type": 0, "lines": lines}]}
    compact = core.PdfLayout(raw)
    baseline = reader_find._PythonLayout(raw)
    assert compact.byte_size < baseline.byte_size
    for _ in range(500):
        x, y = rng.randrange(600), rng.randrange(700)
        box = (x, y, x + rng.randrange(120), y + rng.randrange(65))
        assert compact.snippet(*box) == baseline.snippet(*box)


def test_unknown_textpage_accounting_does_not_retain_native_objects(tmp_path, monkeypatch):
    assert reader_find._text_bytes(object()) is None
    monkeypatch.setenv("PAPERMAP_DISABLE_NATIVE", "1")
    monkeypatch.setattr(reader_find, "_text_bytes", lambda _: None)
    with pymupdf.open(make_pdf(tmp_path / "compat.pdf", ["Words and spaces"])) as doc:
        book = reader_find.Book()
        assert "spaces" in book.find(doc, 0, "Words", 10)[0]["context"]
        assert not book.pages


def test_same_worker_across_searches_and_competing_renders(tmp_path, pdfs, monkeypatch):
    reader._reset_pool(wait=True)
    monkeypatch.delenv("PAPERMAP_INLINE_PDF", raising=False)
    pdf_tasks.enable()
    try:
        path = pdfs["paper"]
        expected = reader.search(path, "Visium")
        pool = reader._render_pool()
        find_worker = pool.workers[1]
        pid = find_worker.submit(os.getpid).result(timeout=10)
        with ThreadPoolExecutor(max_workers=4) as threads:
            futures = [threads.submit(reader.render, path, i % 2, 1 + .5 * i, tmp_path / "cache")
                       for i in range(4)]
            for _ in range(3):
                assert reader.search(path, "Visium") == expected
            assert all(f.result(timeout=12).is_file() for f in futures)
        assert find_worker.submit(os.getpid).result(timeout=10) == pid
        assert pool.workers[0].submit(os.getpid).result(timeout=10) != pid
    finally:
        reader._reset_pool(wait=True)
        pdf_tasks.shutdown()


def _image(root, group, name, age, size=48):
    path = root / (str(group) * 64) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(render_cache._PNG + b"x" * (size - 8))
    old = time.time() - age
    os.utime(path, (old, old))
    return path


def test_image_budget_preserves_last_scale_and_ignores_unrelated_files(tmp_path):
    folder = tmp_path / "cache/render"
    old = _image(folder, 0, "0-1.0.png", 1000)
    duplicate = _image(folder, 1, "1-1.5.png", 900)
    last = _image(folder, 1, "1-2.0.png", 800)
    recent = _image(folder, 2, "2-2.5.png", 0)
    original = _image(folder.parent / "ocr", 3, "3-1.0.png", 9999)
    wrong = _image(folder, 4, "plot.png", 9999)
    non_image = _image(folder, 5, "1-1.0.png", 9999)
    non_image.write_bytes(b"not a reader image")
    os.utime(non_image, (1, 1))
    other = folder / "human-files"
    other.mkdir()
    (other / "0-1.0.png").write_bytes(original.read_bytes())
    if os.name != "nt":
        (folder / ("a" * 64)).symlink_to(original.parent)
        (old.parent / "0-2.0.png").symlink_to(original)
        (old.parent / "0-3.0.png").hardlink_to(original)
    # A non-PNG file with a coincidentally matching name is never removed.
    images = render_cache.PageImages(folder, lambda *_: False, limit=190, target=144)
    assert images.trim() == 48
    assert old.exists() and last.exists() and not duplicate.exists()
    assert images.trim() == 0
    images.limit = images.target = 0
    images.acquire(last, False)
    assert images.trim() == 48
    assert last.exists() and not old.exists()
    images.release(last)
    assert not images.active
    assert all(p.is_file() for p in (original, recent, wrong, non_image, other / "0-1.0.png"))


def test_cache_pins_and_revalidates_while_serving(tmp_path, monkeypatch):
    root = tmp_path / "cache/render"
    path = _image(root, 1, "3-3.0.png", 900)
    jobs = []
    images = render_cache.PageImages(root, lambda job, _: jobs.append(job) or True, limit=1, target=0)
    images.acquire(path, True)
    images.acquire(path, True)
    assert len(jobs) == 1
    images.release(path)
    jobs.pop()()
    assert path.is_file() and not images.running and images.active[path] == 1
    images.release(path)
    victims = render_cache._victims

    def change_during_planning(entries, budget):
        selected = victims(entries, budget)
        path.write_bytes(render_cache._PNG + b"new data")
        return selected

    monkeypatch.setattr(render_cache, "_victims", change_during_planning)
    assert images.trim() == 0 and path.read_bytes().endswith(b"new data")


def test_rust_and_fallback_victim_order_match(monkeypatch):
    monkeypatch.delenv("PAPERMAP_DISABLE_NATIVE", raising=False)
    core = native_core.engine()
    if core is None:
        pytest.skip("optional Rust extension")
    monkeypatch.setenv("PAPERMAP_DISABLE_NATIVE", "1")
    rng = random.Random(71)
    for count in (0, 1, 10, 300, 2048):
        choices = [(rng.randrange(24), rng.randrange(20), rng.randrange(100), rng.random() < .15)
                   for _ in range(count)]
        for budget in (0, 500, 3000, 10**7):
            assert core.render_victims(choices, budget) == render_cache._victims(choices, budget)


def test_image_route_releases_reservation(config, registry, pdfs, monkeypatch):
    from .test_reader import client

    freed = []
    release = render_cache.PageImages.release

    def observe(self, path):
        assert self.active[path] == 1
        release(self, path)
        assert not self.active
        freed.append(path)

    monkeypatch.setattr(render_cache.PageImages, "release", observe)
    web, *_ = client(config, registry, pdfs)
    for _ in range(2):
        result = web.get("/api/reader/1/page/0.png")
        assert result.status_code == 200 and result.content.startswith(render_cache._PNG)
    assert len(freed) == 2 and freed[0] == freed[1]


def test_rapid_edits_commit_first_and_collapse_exports(config, registry, monkeypatch):
    pid = registry.create_paper(title="Reader", status="done", kb_path="papers/Test/Test.md")
    jobs = []
    monkeypatch.setattr(registry, "start_worker", lambda job, name: jobs.append(job) or True)
    updates = reader.AnnotationUpdates(registry, config)
    ann = registry.add_annotation(pid, 0, "[]", "marker", "blue", "initial")
    other = registry.add_annotation(pid, 1, "[]", "untouched", "green", "other")
    search.index_annotations(registry, pid)
    assert search_aux.ready(registry)

    def indexed():
        return {r["page"]: (r["rowid"], r["body"]) for r in registry.query(
            "SELECT rowid,body,page FROM search_index WHERE kind='annotation' AND paper_id=?", (pid,))}

    before = indexed()
    for i in range(50):
        registry.update_annotation(ann, note=f"new note {i}")
        updates.changed(pid, 0)
    registry.update_annotation(other, color="pink")
    updates.changed(pid, 1, text_changed=False)
    assert len(jobs) == 1 and registry.annotations(pid)[0]["note"] == "new note 49"
    jobs.pop()()
    md = config.knowledge_dir / "papers/Test/Test.annotations.md"
    assert "new note 49" in md.read_text() and "initial" not in md.read_text()
    after = indexed()
    assert after[1] == before[1] and after[0][1].endswith("new note 49")
    registry.delete_annotation(ann)
    updates.changed(pid, 0)
    jobs.pop()()
    assert indexed() == {1: before[1]} and "marker" not in md.read_text()
    registry.delete_annotation(other)
    updates.changed(pid, 1)
    jobs.pop()()
    assert not md.exists() and not indexed() and not updates.running


def test_delete_during_slow_markdown_export_wins(config, registry, monkeypatch):
    pid = registry.create_paper(title="Reader", status="done", kb_path="papers/T/T.md")
    ann = registry.add_annotation(pid, 0, "[]", "marker", "blue", "initial")
    writer, started, proceed = reader.atomic_write, Event(), Event()
    completed = Event()
    start = registry.start_worker

    def observe(job, name):
        def run():
            try:
                job()
            finally:
                completed.set()
        return start(run, name)

    def paused(path, text):
        started.set()
        assert proceed.wait(5)
        writer(path, text)

    monkeypatch.setattr(registry, "start_worker", observe)
    monkeypatch.setattr(reader, "atomic_write", paused)
    updates = reader.AnnotationUpdates(registry, config)
    updates.changed(pid, 0)
    try:
        assert started.wait(5)
        registry.delete_annotation(ann)
        updates.changed(pid, 0)
    finally:
        proceed.set()
    assert completed.wait(5)
    assert not (config.knowledge_dir / "papers/T/T.annotations.md").exists()
    assert not registry.query("SELECT * FROM search_index WHERE kind='annotation'")
    assert not updates.running and not updates.pending


def test_export_failure_does_not_skip_search_index(config, registry, monkeypatch):
    pid = registry.create_paper(title="Reader", status="done", kb_path="papers/Test/Test.md")
    registry.add_annotation(pid, 0, "[]", "find marker", "blue", "initial")
    monkeypatch.setattr(registry, "start_worker", lambda job, name: job() or True)
    monkeypatch.setattr(reader, "atomic_write", lambda *_: (_ for _ in ()).throw(PermissionError("test")))
    updates = reader.AnnotationUpdates(registry, config)
    updates.changed(pid, 0)
    assert not updates.running
    assert "find marker" in registry.one("SELECT body FROM search_index WHERE kind='annotation'")[0]


def test_repeated_search_reuses_results_but_never_skips_ocr(tmp_path, books, monkeypatch):
    pdf = make_pdf(tmp_path / "replay.pdf", ["was found", "found again"])
    cache = ocr.cache_for(pdf, tmp_path)
    prior = reader.search(pdf, "found", 2, cache)
    assert len(prior) == 2
    prior[0]["rect"][0] = -999
    assert reader.search(pdf, "no occurrence", cache=cache) == []
    with monkeypatch.context() as m:
        m.setattr(pymupdf, "open", lambda *a: pytest.fail("unnecessary repeat scan"))
        assert reader.search(pdf, "found", 2, cache)[0]["rect"][0] > 0
        assert reader.search(pdf, "no occurrence", cache=cache) == []
    assert len(reader.search(pdf, "found", 1, cache)) == 1
    ocr._store(cache / "0.json", [[2, 4, 28, 12, "Different", "ocr-1"]])
    assert [r["page"] for r in reader.search(pdf, "found", 2, cache)] == [1]
    ocr._store(cache / "0.json", [[2, 4, 28, 12, "found", "ocr-1"]])
    assert reader.search(pdf, "found", 2, cache)[0]["rect"] == [2, 4, 28, 12]


def test_results_cache_shares_budget_and_releases_least_recent():
    book = reader_find.Book()
    for i in range(8):
        book.remember(str(i), 300, [])
    assert book.recall("0", 300) == []
    book.remember("ninth", 300, [])
    assert book.recall("1", 300) is None
    assert len(book.results) == 8
    for i in range(50):
        book.remember(str(i), 300, [{"context": "核" * 160}] * 300)
        assert book.bytes == book.result_bytes <= 512 << 10
    small = reader_find.Book(max_bytes=50)
    small.remember("word", 1, [])
    assert not small.results and small.bytes == 0


def test_compact_info_matches_saved_geometry_and_rejects_replaced_pdf(config, registry, pdfs):
    from .test_reader import client
    from .test_web import _token

    web, *_ = client(config, registry, pdfs)
    route = "/api/reader/1"
    revision = web.get(route + "/info").json()["revision"]
    wrong = {"X-PaperMap-Revision": "old"}
    assert web.get(route + "/search?q=Spatial", headers=wrong).status_code == 409
    assert web.get(route + "/search?q=Spatial", headers={"X-PaperMap-Revision": revision}).json()
    body = {"page": 0, "rects": [[1.117, 2, 3, 4]], "text": "ab" * 2048,
            "note": "note", "csrf": _token(web), "revision": "old"}
    assert not web.post(route + "/annotations", json=body).json()["ok"]
    assert not registry.annotations(1)
    body["revision"] = revision
    mark = web.post(route + "/annotations", json=body).json()["mark"]
    assert mark["rects"][0][0] == 1.12 and len(mark["text"]) == 4000
    full = web.get(route + "/info").json()["annotations"][0]
    compact = web.get(route + "/info?compact=1").json()["annotations"][0]
    assert "rects_json" in full and "rects_json" not in compact
    assert full["rects"] == compact["rects"]
    assert {k: compact[k] for k in mark} == mark


def test_invalid_annotations_and_pending_export_protect_library(config, registry, pdfs, monkeypatch):
    from .test_reader import client
    from .test_web import _token

    web, *_ = client(config, registry, pdfs)
    csrf = _token(web)
    route = "/api/reader/1/annotations"
    body = {"page": 0, "rects": [[1, 2, 3, 4]], "text": "quote", "csrf": csrf}
    for invalid in ({"page": -1}, {"page": 2}, {"rects": [[0, 0, "NaN", 1]]}, {"rects": [[4, 3, 2, 1]]}):
        assert not web.post(route, json={**body, **invalid}).json()["ok"]
    assert not registry.annotations(1)
    jobs = []
    monkeypatch.setattr(registry, "start_worker", lambda job, name: jobs.append(job) or True)
    assert web.post(route, json=body).json()["ok"]
    assert web.get("/api/state").json()["busy"]
    message = web.post("/api/backup/restore", json={"csrf": csrf, "name": "invalid.zip"}).json()
    assert not message["ok"] and "任务" in message["message"]
    jobs.pop()()
    assert not web.get("/api/state").json()["busy"]
