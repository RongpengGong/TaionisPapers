"""Verify the same isolated PDF path used by the desktop and packaged server."""
import os
import time

import pytest

from papermap import figures, ocr, pdf_tasks, reader, translate
from .test_pipeline import make_pipeline


@pytest.fixture
def isolated(monkeypatch):
    monkeypatch.delenv("PAPERMAP_INLINE_PDF", raising=False)
    pdf_tasks.enable()
    try:
        yield
    finally:
        pdf_tasks.shutdown()


def test_reader_and_background_use_different_processes(isolated, pdfs, tmp_path):
    pid = pdf_tasks.run(os.getpid)
    assert pid != os.getpid()
    assert reader._render_pool().submit(os.getpid).result(timeout=20) not in (os.getpid(), pid)
    path, cache = pdfs["paper"], tmp_path / "cache"
    assert pdf_tasks.run(translate._prepare_translation, path, cache) == translate._prepare_translation(path, cache)
    assert pdf_tasks.run(figures.find, path) == figures.find(path)
    assert pdf_tasks.run(os.getpid) == pid
    with pytest.raises(Exception, match="missing|no such file"):
        pdf_tasks.run(translate._prepare_translation, tmp_path / "missing.pdf", cache)
    assert pdf_tasks.run(os.getpid) == pid


def test_isolated_import_and_translation(isolated, config, registry, pdfs):
    pipe, _ = make_pipeline(config, registry)
    assert pipe.handle_path(pdfs["paper"]) == "processed"
    config.raw["llm"]["api_key"] = "mock"
    pdf, card = pipe._paper_files(1)
    result = translate.translate_paper(config, registry, pipe.llm, 1, pdf, card)
    import json
    saved = json.loads(result.read_text("utf-8"))
    cache = ocr.cache_for(pdf, config.data_dir)
    assert pdf_tasks.run(translate.saved_translation_gaps, pdf, saved["paragraphs"], cache) == []
    assert saved["paragraphs"]


def test_unavailable_pool_falls_back_and_idle_worker_is_released(isolated, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(pdf_tasks, "_start", lambda: (_ for _ in ()).throw(OSError("no process")))
        assert pdf_tasks.run(os.getpid) == os.getpid()
    monkeypatch.setattr(pdf_tasks, "_IDLE_SECONDS", .05)
    assert pdf_tasks.run(os.getpid) != os.getpid()
    end = time.monotonic() + 5
    while pdf_tasks._pool is not None and time.monotonic() < end:
        time.sleep(.02)
    assert pdf_tasks._pool is None


def test_pdf_changed_during_preparation_never_reaches_a_model(config, registry, pdfs, monkeypatch):
    pipe, _ = make_pipeline(config, registry)
    pipe.handle_path(pdfs["paper"])
    config.raw["llm"]["api_key"] = "mock"
    pdf, card = pipe._paper_files(1)
    prepare = translate._prepare_translation

    def change(*args):
        result = prepare(*args)
        pdf.write_bytes(pdfs["nodoi"].read_bytes())
        return result

    monkeypatch.setattr(translate, "_prepare_translation", change)
    monkeypatch.setattr(translate.Translator, "translate_chunk", lambda *a: pytest.fail("stale PDF billed"))
    with pytest.raises(translate.TranslationError, match="已经改变"):
        translate.translate_paper(config, registry, pipe.llm, 1, pdf, card)
    assert not card.with_suffix(".translation.json").exists()


def test_crashed_workers_are_not_replayed_in_the_ui(isolated, monkeypatch):
    from concurrent.futures import Future
    from concurrent.futures.process import BrokenProcessPool

    class Crashed:
        def submit(self, *args, **kwargs):
            result = Future()
            result.set_exception(BrokenProcessPool("crash"))
            return result

        def shutdown(self, **kwargs):
            pass

    def unexpected():
        pytest.fail("worker crash must not be replayed on the UI")

    reader._reset_pool()
    with monkeypatch.context() as m:
        m.setattr(pdf_tasks, "_start", Crashed)
        with pytest.raises(RuntimeError, match="exited unexpectedly"):
            pdf_tasks.run(unexpected)
        assert pdf_tasks._pool is None
        m.setattr(reader, "_POOL", Crashed())
        with pytest.raises(BrokenProcessPool):
            reader._interactive(unexpected)
        assert reader._POOL is None
    assert reader._interactive(os.getpid) != os.getpid()
    assert pdf_tasks.run(os.getpid) != os.getpid()


def test_explicit_ocr_in_app_uses_the_reader_pool(isolated, tmp_path, pdfs, monkeypatch):
    tasks = []

    def record(fn, *args, **kwargs):
        tasks.append((fn, args))
        return {"source": "ocr", "words": []}

    monkeypatch.setattr(reader, "_interactive", record)
    layer = reader.page_layer_cached(pdfs["paper"], 0, tmp_path / "ocr", tmp_path / "layer", force=True)
    assert layer["source"] == "ocr"
    assert tasks == [(reader._layer_job, (str(pdfs["paper"]), 0, str(tmp_path / "ocr"), True))]
