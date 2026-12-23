"""Upgrades, edits and the short Chinese search fast path."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from papermap import library, query, search, search_aux
from papermap.registry import Registry

from .test_pipeline import make_pipeline


def _seed(registry):
    a = registry.create_paper(title="A")
    b = registry.create_paper(title="B")
    c = registry.create_paper(title="C", status="ignored")
    # Use the old table directly to mimic 0.2.50, without a companion index.
    with registry.conn as db:
        db.executescript(search.SCHEMA)
        db.executemany("INSERT INTO search_index(paper_id,kind,page,label,body) VALUES(?,?,?,?,?)", [
            (a, "page", 0, "p.1", "汉字、繁體 肝癌組織 𠀀𠀁"),
            (a, "page", 1, "p.2", "汉字 肝癌与细胞 密度"),
            (a, "notes", None, "notes", "你好细胞群 english"),
            (b, "card", None, "card", "细 胞 english"),
            (b, "annotation", 2, "ann", "细胞与肝癌肝癌 𠀀𠀁"),
            (b, "translation", None, "tr", "这里有细胞、密度"),
            (c, "page", 0, "p.1", "细胞 肝癌 𠀀𠀁"),
        ])
    return a, b, c


def _roundtrip(reg):
    return [search.search(reg, text, **opts) for text in
            ("细胞", "肝癌", "𠀀𠀁", "密度 细胞", "细胞 细胞", "繁體", "胞群", "汉字", "不在", "肝", "english")
            for opts in ({}, {"limit": 1, "offset": 1}, {"visible_only": True}, {"paper_ids": [1, 2]},
                         {"any_term": True}, {"kinds": {"notes", "annotation", "translation"}})]


def test_pre_upgrade_and_resumable_backfill(config, registry):
    _seed(registry)
    before = _roundtrip(registry)
    with query.open_library(config.db_path) as reader:
        assert _roundtrip(reader) == before
    search.ensure_schema(registry)
    assert not search_aux.backfill_step(registry, size=2)
    assert not search_aux.ready(registry)
    assert _roundtrip(registry) == before
    with query.open_library(config.db_path) as reader:
        assert not search_aux.ready(reader)
    # A new process continues at the last committed row.
    other = Registry(config.db_path)
    try:
        assert other.one("SELECT cursor FROM search_build")[0] == 2
        search.backfill(other)
        assert search_aux.ready(other)
    finally:
        other.close()
    with query.open_library(config.db_path) as reader:
        statements = []
        reader.conn.set_trace_callback(statements.append)
        assert _roundtrip(reader) == before
        assert any("search_han MATCH" in s for s in statements)
    assert registry.one("SELECT count(*) FROM search_rows")[0] == 7
    # The card containing "细 胞" has two isolated characters and no pairs.
    assert registry.one("SELECT count(*) FROM search_han")[0] == 7
    assert [r["kind"] for r in search.search(registry, "细", kinds={"card"})] == ["card"]
    assert search.search(registry, "细胞", kinds={"card"}) == []


def test_mixed_queries_and_edits_during_upgrade(registry):
    a, b, _ = _seed(registry)
    search.ensure_schema(registry)
    assert not search_aux.backfill_step(registry, size=1)
    search.index_ocr_page(registry, a, 1, [[0, 0, 8, 8, "新的肝癌记录", "ocr-0"]])
    search.drop_paper(registry, b)
    before = _roundtrip(registry)
    search.backfill(registry)
    assert _roundtrip(registry) == before
    assert search_aux.ready(registry)
    assert [r["page"] for r in search.search(registry, "新的", visible_only=True)] == [1]
    assert [r["kind"] for r in search.search(registry, "细胞 english", visible_only=True)] == ["notes"]
    assert {r["kind"] for r in search.search(registry, "汉字 english", any_term=True)} == {"page", "notes"}
    assert search.search(registry, "密度") == []
    search.index_ocr_page(registry, a, 1, [[0, 0, 8, 8, "替换", "ocr-0"]])
    assert search_aux.ready(registry)
    assert not search.search(registry, "新的")
    assert len(search.search(registry, "替换")) == 1
    assert registry.one("SELECT count(*) FROM search_rows")[0] == registry.one("SELECT count(*) FROM search_index")[0]


def test_legacy_append_then_standard_write_does_not_mask_missing_rows(registry):
    a, b, _ = _seed(registry)
    search.backfill(registry)
    registry.execute("INSERT INTO search_index(paper_id,kind,body) VALUES(?, 'notes','新增')", (a,))
    assert not search_aux.ready(registry)
    search.index_ocr_page(registry, b, 5, [[0, 0, 8, 8, "调整", "ocr-0"]])
    assert not search_aux.ready(registry)
    assert len(search.search(registry, "新增")) == 1
    search.backfill(registry)
    assert search_aux.ready(registry)
    assert len(search.search(registry, "新增")) == len(search.search(registry, "调整")) == 1


def test_aux_failure_rolls_back_both_indexes(registry, monkeypatch):
    a, *_ = _seed(registry)
    search.backfill(registry)
    before = _roundtrip(registry)

    def fail(*args):
        raise RuntimeError("interrupted")

    monkeypatch.setattr(search_aux, "_record", fail)
    with pytest.raises(RuntimeError, match="interrupted"):
        search.index_ocr_page(registry, a, 0, [[0, 0, 8, 8, "其他", "ocr-0"]])
    assert _roundtrip(registry) == before
    assert search_aux.ready(registry)
    assert not search.search(registry, "其他")


def test_chat_or_status_change_preserves_search_order(config, registry, pdfs):
    pipe, _ = make_pipeline(config, registry)
    pipe.handle_path(pdfs["paper"])
    pdf, card = pipe._paper_files(1)
    card.with_suffix(".notes.md").write_text("索引 first", encoding="utf-8")
    card.with_suffix(".translation.json").write_text('{"paragraphs":[{"tr":"索引 second"}]}', encoding="utf-8")
    registry.add_annotation(1, 0, "[]", "索引", "yellow", "a")
    registry.add_annotation(1, 0, "[]", "索引", "yellow", "a")
    assert pipe.reindex(1)
    other = registry.create_paper(title="B")
    search.index_ocr_page(registry, other, 0, [[1, 2, 3, 4, "索引", "ocr-0"]])

    def rows():
        return [tuple(r) for r in registry.query("SELECT rowid,kind,body FROM search_index ORDER BY rowid")]

    initial = rows()
    before = search.search(registry, "索引", limit=3)
    assert len(before) == 3 and all(row["paper_id"] == 1 for row in before)
    card.with_suffix(".chat.json").write_text('{"messages":[]}', encoding="utf-8")
    assert pipe.reindex(1)
    assert not pipe.reindex(1)  # stored the new signature
    registry.execute("UPDATE papers SET updated_at='later' WHERE id=1")
    assert pipe.reindex(1)
    assert rows() == initial and search.search(registry, "索引", limit=3) == before

    # A real edit with the same length and the same number of rows must stick.
    card.with_suffix(".translation.json").write_text('{"paragraphs":[{"tr":"改动 second"}]}', encoding="utf-8")
    registry.execute("UPDATE papers SET updated_at='latest' WHERE id=1")
    assert search.index_paper(config.knowledge_dir, registry, 1, pdf)
    assert len(search.search(registry, "改动", kinds={"translation"})) == 1
    assert not search.search(registry, "索引", kinds={"translation"})
    assert len(search.search(registry, "索引", kinds={"annotation"})) == 2


def test_document_comparison_checks_duplicates_and_index_health(registry):
    pid = registry.create_paper(title="A")
    search.ensure_schema(registry)
    first = ("annotation", 0, "one", "首条")
    second = ("annotation", 0, "two", "另一条")
    docs = [first, first, second]
    with registry.transaction() as db:
        def matches(items):
            return search_aux.matches_documents(db, pid, items, keep_pages=True)

        search_aux.replace(db, pid, docs + [("page", 0, "p.1", "正文")])
        assert matches([second, first, first])
        assert not matches([second, first, second])
        assert not matches([second, first])
        assert not matches([first, first, second, first])
        assert not search_aux.matches_documents(db, pid, docs, keep_pages=False)
        db.execute("UPDATE search_rows SET ascii_pairs=NULL WHERE kind='annotation'")
        assert not matches(docs)
        search_aux.reset(db)
        assert not matches([])


def test_reader_edits_win_over_slow_index(config, registry, pdfs, monkeypatch):
    pipe, _ = make_pipeline(config, registry)
    pipe.handle_path(pdfs["paper"])
    kb_path = registry.get_paper(1)["kb_path"]
    notes = library.notes_path(config.knowledge_dir, kb_path)
    notes.write_text("旧文", encoding="utf-8")
    paused, resume = Event(), Event()
    collect = search._docs

    def pause(*args):
        result = collect(*args)
        paused.set()
        assert resume.wait(5)
        return result

    monkeypatch.setattr(search, "_docs", pause)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(pipe.reindex, 1, True)
        try:
            assert paused.wait(5)
            notes.write_text("新文", encoding="utf-8")
            search.index_notes(config.knowledge_dir, registry, 1)
            aid = registry.add_annotation(1, 0, "[]", "摘录", "yellow", "批注")
            search.index_annotations(registry, 1)
        finally:
            resume.set()
        assert future.result()
    assert not search.search(registry, "旧文")
    assert len(search.search(registry, "新文")) == 1
    assert len(search.search(registry, "批注")) == 1
    monkeypatch.setattr(search, "_docs", collect)
    monkeypatch.setattr(search, "_pages", lambda *_: pytest.fail("unnecessary PDF extraction"))
    registry.update_annotation(aid, note="订正")
    assert pipe.reindex(1)
    assert not search.search(registry, "批注")
    assert len(search.search(registry, "订正")) == 1
    registry.delete_annotation(aid)
    search.index_annotations(registry, 1)
    notes.unlink()
    search.index_notes(config.knowledge_dir, registry, 1)
    assert not search.search(registry, "订正")
    assert not search.search(registry, "新文")
    assert search_aux.ready(registry)


def test_damaged_pdf_retains_pages_and_allows_notes(config, registry, pdfs):
    pipe, _ = make_pipeline(config, registry)
    pipe.handle_path(pdfs["paper"])
    pdf, card = pipe._paper_files(1)
    old = search.search(registry, "Visium", kinds={"page"})
    assert old
    pdf.write_bytes(b"damaged")
    card.with_suffix(".notes.md").write_text("笔记", encoding="utf-8")
    assert search.index_paper(config.knowledge_dir, registry, 1, pdf)
    assert search.search(registry, "Visium", kinds={"page"}) == old
    assert search.search(registry, "笔记")


def test_foreground_edit_and_merge_during_tokenization(registry, monkeypatch):
    a, b, _ = _seed(registry)
    search.ensure_schema(registry)
    monkeypatch.setattr(search_aux, "_MAP_SIZE", 3)
    assert not search_aux.backfill_step(registry)
    assert not search_aux.backfill_step(registry)
    paused, resume = Event(), Event()
    tokenize = search_aux._pairs

    def slow(body):
        if body.startswith("汉字、"):
            paused.set()
            assert resume.wait(5)
        return tokenize(body)

    monkeypatch.setattr(search_aux, "_pairs", slow)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(search_aux.backfill_step, registry)
        try:
            assert paused.wait(5)
            assert not search_aux.ready(registry)
            assert registry.one("SELECT mapped FROM search_build")[0] == 1
            statements = []
            registry.conn.set_trace_callback(statements.append)
            search.index_ocr_page(registry, a, 0, [[0, 0, 8, 8, "更新", "ocr-0"]])
            registry.merge_duplicate_paper(b, a)
            registry.conn.set_trace_callback(None)
            assert not any("DELETE FROM search_index WHERE paper_id=" in s for s in statements)
            before = _roundtrip(registry)
        finally:
            resume.set()
        assert future.result()
    assert search_aux.ready(registry)
    assert _roundtrip(registry) == before
    assert not search.search(registry, "繁體")
    assert len(search.search(registry, "更新")) == 1
    assert not registry.one("SELECT 1 FROM search_rows WHERE paper_id=?", (b,))
    assert not registry.one("SELECT 1 FROM search_rows WHERE han<0")
    assert registry.one("SELECT count(*) FROM search_han")[0] == registry.one("SELECT count(*) FROM search_rows WHERE han>0")[0]


def test_forced_rebuild_recovers_discarded_auxiliary_data(registry):
    _seed(registry)
    search.backfill(registry)
    before = _roundtrip(registry)
    registry.execute("INSERT INTO search_han(search_han) VALUES('delete-all')")
    search.backfill(registry, force=True)
    assert search_aux.ready(registry) and _roundtrip(registry) == before


def test_legacy_reuse_of_last_row_and_repeated_contentless_deletes(registry):
    a, _, _ = _seed(registry)
    search.backfill(registry)
    registry.execute("UPDATE search_index SET body='复用' WHERE rowid=(SELECT max(rowid) FROM search_index)")
    search.backfill(registry)
    assert len(search.search(registry, "复用")) == 1
    assert registry.one("SELECT pairs FROM search_han LIMIT 1")[0] is None
    for i in range(75):
        value = ("替换", "原始", "正文", "ASCII only", "繁體")[(i + 1) % 5]
        search.index_ocr_page(registry, a, 2, [[1, 2, 3, 4, value, "ocr-0"]])
        assert search_aux.ready(registry)
        for word in ("替换", "原始", "正文", "繁體"):
            hits = search.search(registry, word, paper_ids=[a])
            assert any(row["page"] == 2 for row in hits) == (word == value)
    registry.execute("INSERT INTO search_han(search_han) VALUES('integrity-check')")
    search.drop_paper(registry, a)
    registry.execute("INSERT INTO search_han(search_han) VALUES('integrity-check')")
    assert not search.search(registry, "原始", paper_ids=[a])


def test_non_tail_legacy_edit_invalidates_before_deletion(registry):
    a, *_ = _seed(registry)
    search.backfill(registry)
    registry.execute("UPDATE search_index SET body='变动' WHERE rowid=1")
    search.index_ocr_page(registry, a, 0, [[1, 2, 3, 4, "修订", "ocr-0"]])
    assert not search_aux.ready(registry)
    assert len(search.search(registry, "修订")) == 1
    search.backfill(registry)
    assert search_aux.ready(registry)
    assert len(search.search(registry, "修订")) == 1
    registry.execute("INSERT INTO search_han(search_han) VALUES('integrity-check')")
