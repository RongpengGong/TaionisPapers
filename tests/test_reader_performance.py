"""Reader parity, cache invalidation and foreground scheduling."""
from concurrent.futures import ThreadPoolExecutor
import time

import pymupdf
import pytest

from papermap import evidence, pdf_extract, pdf_tasks, reader, updates
from .conftest import make_pdf


def _reference(path, phrase):
    hits = []
    with pymupdf.open(path) as doc:
        for i, page in enumerate(doc):
            for r in page.search_for(phrase, quads=False):
                box = pymupdf.Rect(r.x0 - 120, r.y0 - 2, r.x1 + 120, r.y1 + 2)
                text = page.get_textbox(box)
                hits.append({"page": i, "rect": [round(v, 2) for v in r * page.rotation_matrix],
                             "context": " ".join(text.split())[:160]})
    return hits


def test_search_rectangles_and_context_match_legacy_on_rotated_pages(tmp_path, monkeypatch):
    pdf = tmp_path / "layout.pdf"
    with pymupdf.open() as doc:
        for rotation in (0, 90, 180, 270):
            page = doc.new_page()
            page.insert_text((30, 50), "This sample sample and example.\nStudy in sepa-\nrate lines, sample.")
            page.insert_text((420, 50), "A second column.")
            page.insert_text((140, 400), "sample on the side", rotate=90)
            page.set_rotation(rotation)
        doc.save(pdf)
    for term in ("sample", "separate", "second column"):
        expected = _reference(pdf, term)
        assert expected and reader.search(pdf, term) == expected
    # Ensure dense matches cannot return to one full-page traversal per hit.
    monkeypatch.setattr(pymupdf.Page, "get_textbox", lambda *_a, **_kw: pytest.fail("one pass per hit"))
    assert len(reader.search(pdf, "sample")) == 16


def test_concurrent_misses_render_and_hash_only_once(tmp_path, pdfs, monkeypatch):
    pdf = pdfs["paper"]
    evidence._hash_revision.cache_clear()
    original = pdf_extract.sha256_file
    reads, renders = [], []

    def sha(path):
        reads.append(1)
        time.sleep(.025)
        return original(path)

    def inline(fn, *args, **kw):
        renders.append(fn)
        time.sleep(.025)
        return fn(*args)

    monkeypatch.setattr(pdf_extract, "sha256_file", sha)
    monkeypatch.setattr(reader, "_interactive", inline)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: reader.render(pdf, 0, 1, tmp_path / "cache"), range(8)))
    assert len(set(results)) == len(reads) == len(renders) == 1
    assert results[0].read_bytes().startswith(b"\x89PNG")
    with ThreadPoolExecutor(max_workers=8) as pool:
        layers = list(pool.map(lambda _: reader.page_layer_cached(pdf, 0, tmp_path / "ocr", tmp_path / "words"),
                               range(8)))
    assert all(v == layers[0] for v in layers)
    assert renders == [reader.render_page_file, reader._layer_job]


def test_geometry_is_immutable_and_follows_pdf_replacement(tmp_path):
    path = make_pdf(tmp_path / "geometry.pdf", ["First"])
    info = reader.info(path)
    info["pages"][0]["w"] = 0
    info["annotations"] = [{"note": "temporary"}]
    again = reader.info(path)
    assert again["pages"][0]["w"] > 0 and "annotations" not in again
    reader.DOCS.release(path)
    make_pdf(tmp_path / "other.pdf", ["New", "Second"]).replace(path)
    assert len(reader.info(path)["pages"]) == 2
    reader.DOCS.release(path)


def test_pdf_change_during_render_drops_wrong_png(tmp_path, pdfs, monkeypatch):
    path = pdfs["paper"]

    def swap(fn, *args, **kwargs):
        fn(*args)
        path.write_bytes(b"replaced")

    monkeypatch.setattr(reader, "_interactive", swap)
    with pytest.raises(OSError, match="changed"):
        reader.render(path, 0, 1, tmp_path / "cache")
    assert not list((tmp_path / "cache").rglob("*.png"))


def test_page_hints_first_and_only_one_decode_per_page(tmp_path, monkeypatch):
    same = "This exact sentence appears twice."
    other = "A passage from the third page."
    pdf = make_pdf(tmp_path / "anchors.pdf", [same, same, other])
    original = updates.prepare_words
    visits = []

    def observe(words):
        visits.append(1)
        return original(words)

    monkeypatch.setattr(updates, "prepare_words", observe)
    matches = updates._place_quotes(pdf, [(same, 2), (same, None), (other, 2), ("Cannot be found", 1)])
    assert [hit[0] if hit else None for hit in matches] == [1, 0, 2, None]
    assert len(visits) == 3


def test_finding_text_reserves_another_worker_for_reading(pdfs, tmp_path, monkeypatch):
    reader._reset_pool()
    monkeypatch.setattr(reader, "_POOL_IDLE", .08)
    monkeypatch.delenv("PAPERMAP_INLINE_PDF", raising=False)
    pdf_tasks.enable()
    try:
        path = pdfs["paper"]
        expected = reader._search(path, "Visium", 300, None)
        assert expected and reader.search(path, "Visium") == expected
        with ThreadPoolExecutor(max_workers=2) as pool:
            slow = pool.submit(reader._interactive, time.sleep, .8)
            fast = pool.submit(reader.render, path, 0, 1, tmp_path / "cache")
            assert fast.result(timeout=10).is_file()
            slow.result(timeout=10)
        end = time.monotonic() + 5
        while reader._POOL is not None and time.monotonic() < end:
            time.sleep(.02)
        assert reader._POOL is None
    finally:
        reader._reset_pool()
        pdf_tasks.shutdown()
