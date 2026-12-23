"""Upgrades from 0.3.0, concurrent edits, Unicode parity and ranked paging."""

import random
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from papermap import matcher, query, search, search_aux
from papermap.registry import Registry

from .test_search_performance import _seed


def _old_library(registry):
    """The actual 0.3.0 schema has no singles column, even on an empty library."""
    ids = _seed(registry)
    with registry.conn as db:
        db.executescript(search_aux.SCHEMA)
        for rid, pid, kind, page, body in db.execute("SELECT rowid,paper_id,kind,page,body FROM search_index"):
            pairs = search_aux._legacy_pairs(body)
            db.execute("INSERT INTO search_rows(rid,paper_id,kind,page,han) VALUES (?,?,?,?,?)",
                       (rid, pid, kind, page, search_aux._tag(pairs)))
            if pairs:
                db.execute("INSERT INTO search_han(rowid,pairs) VALUES (?,?)", (rid, pairs))
        db.execute("UPDATE search_build SET mapped=1,complete=1,cursor=7")
    return ids


def _results(reg):
    return [search.search(reg, text, **opts) for text in
            ("细", "肝", "𠀀", "细 胞", "胞 细胞", "𠀀𠀁 肝", "肝癌", "甲", "胞 english", "基因", "汉%")
            for opts in ({}, {"limit": 1, "offset": 1}, {"visible_only": True}, {"paper_ids": [2]},
                         {"any_term": True}, {"kinds": {"notes", "card"}})]


def test_v030_read_only_partial_migration_resume_and_rollback(config, registry):
    _old_library(registry)
    expected = _results(registry)
    with query.open_library(config.db_path) as reader:
        assert search_aux.ready(reader)
        assert not search_aux.ready(reader, singles=True)
        assert _results(reader) == expected
    search.ensure_schema(registry)
    assert not search_aux.backfill_step(registry, size=2)
    assert registry.one("SELECT count(*) FROM search_rows WHERE singles=1")[0] == 2
    assert search_aux.ready(registry)
    assert not search_aux.ready(registry, singles=True)
    assert _results(registry) == expected
    # Roll back both the contentless FTS writes and the upgrade marker.
    registry.execute("CREATE TRIGGER stop_write BEFORE UPDATE ON search_rows WHEN NEW.rid=5 "
                     "BEGIN SELECT RAISE(ABORT,'interrupted'); END")
    with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
        search_aux.backfill_step(registry, size=5)
    assert registry.one("SELECT count(*) FROM search_rows WHERE singles=1")[0] == 2
    assert _results(registry) == expected
    registry.execute("DROP TRIGGER stop_write")
    other = Registry(config.db_path)
    try:
        search.backfill(other)
        assert search_aux.ready(other, singles=True)
        assert _results(other) == expected
        other.execute("INSERT INTO search_han(search_han) VALUES('integrity-check')")
    finally:
        other.close()
    with query.open_library(config.db_path) as reader:
        log = []
        reader.conn.set_trace_callback(log.append)
        assert search.search(reader, "细", kinds={"card"})[0]["body"] == "细 胞 english"
        assert any("search_han MATCH" in stmt for stmt in log)
        assert _results(reader) == expected


def test_concurrent_replacement_wins_during_v030_upgrade(registry, monkeypatch):
    a, b, _ = _old_library(registry)
    search.ensure_schema(registry)
    entered, resume = Event(), Event()
    tokenize = search_aux._pairs

    def slow(text):
        if text.startswith("汉字、"):
            entered.set()
            assert resume.wait(5)
        return tokenize(text)

    monkeypatch.setattr(search_aux, "_pairs", slow)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(search_aux.backfill_step, registry)
        try:
            assert entered.wait(5)
            search.index_ocr_page(registry, a, 0, [[1, 2, 3, 4, "新𠀂", "ocr-0"]])
            search.drop_paper(registry, b)
            assert search.search(registry, "𠀂", paper_ids=[a])
        finally:
            resume.set()
        future.result()
    search.backfill(registry)
    assert search_aux.ready(registry, singles=True)
    assert search.search(registry, "新", paper_ids=[a])[0]["body"] == "新𠀂"
    assert not search.search(registry, "繁")
    assert not search.search(registry, "细", paper_ids=[b])
    registry.execute("INSERT INTO search_han(search_han) VALUES('integrity-check')")


def test_v030_writer_after_upgrade_marks_rows_for_migration(registry):
    _seed(registry)
    search.backfill(registry)
    with registry.transaction() as db:
        r = db.execute("INSERT INTO search_index(paper_id,kind,body) VALUES(1,'notes','靶')")
        db.execute("INSERT INTO search_rows(rid,paper_id,kind,han) VALUES(?,1,'notes',0)", (r.lastrowid,))
    assert search_aux.ready(registry)
    assert not search_aux.ready(registry, singles=True)
    assert search.search(registry, "靶")[0]["kind"] == "notes"
    search.backfill(registry)
    assert search_aux.ready(registry, singles=True)
    assert search.search(registry, "靶")[0]["kind"] == "notes"


def test_invalid_v030_tag_recovers_without_deleting_wrong_tokens(registry):
    _old_library(registry)
    registry.execute("UPDATE search_index SET body='已变更' WHERE rowid=1")
    search.backfill(registry)
    assert search_aux.ready(registry, singles=True)
    assert search.search(registry, "更")[0]["body"] == "已变更"
    assert not search.search(registry, "繁體")
    registry.execute("INSERT INTO search_han(search_han) VALUES('integrity-check')")


def test_han_native_fallback_and_identical_tokens(monkeypatch):
    rng = random.Random(301)
    examples = ["", "a\x00汉字𠀀，肝", "肝癌肝癌肝" * 8000, "文𠀀\x00𠀁 细 胞 细胞", "ß\u0130İΓΣ测试"]
    alphabet = "abc123 \0🍀。汉字細繁體肝癌细胞" + "".join(chr(i + d) for d in (-1, 0, 1)
        for i in [0x3400, 0x4DBF, 0x4E00, 0x9FFF, 0xF900, 0xFAFF, 0x20000, 0x323AF])
    examples.extend("".join(rng.choices(alphabet, k=rng.randrange(1, 1024))) for _ in range(80))
    monkeypatch.setenv("PAPERMAP_DISABLE_NATIVE", "1")
    expected = [search_aux._pairs(text) for text in examples]
    legacy = [search_aux._legacy_pairs(text) for text in examples]
    assert expected[2] == "肝 癌 肝癌 癌肝 肝肝"  # adjacent repetitions meet on 肝
    monkeypatch.delenv("PAPERMAP_DISABLE_NATIVE")
    if matcher._load_han():
        assert [matcher.han_tokens(text) for text in examples] == expected
        assert [matcher.han_tokens(text, singles=False) for text in examples] == legacy
    monkeypatch.setattr(matcher, "_load_han", lambda: lambda *_: -1)
    assert [search_aux._pairs(text) for text in examples] == expected
    assert [search_aux._legacy_pairs(text) for text in examples] == legacy


def test_ranked_filtering_uses_original_order_and_snippets(registry):
    a, b, _ = _seed(registry)
    search.backfill(registry)
    with registry.transaction() as db:
        for i, pid in enumerate((a, b)):
            docs = [("page", j, f"p.{j}", "İ" * (i + 2) + "英文片段。" * j + " protein 单细胞") for j in range(100)]
            search_aux.replace(db, pid, docs)
    for skip in (0, 7, 85, 140):
        expected = registry.query(
            "SELECT page,body FROM search_index WHERE search_index MATCH ? AND body LIKE ? "
            "AND paper_id=? AND kind='page' ORDER BY rank,rowid LIMIT 14 OFFSET ?",
            ('"protein"', "%细胞%", b, skip))
        result = search.search(registry, "protein 细胞", paper_ids=[b], kinds={"page"}, limit=14, offset=skip)
        assert [(h["page"], h["body"]) for h in result] == [tuple(r) for r in expected]
    text = "İ" * 12 + "x" * 180 + "单细胞" + "末" * 200
    pos = text.lower().index("单细胞")
    assert search.snippet(text, ["单细胞"]) == "…" + text[pos - 90:pos + 180] + "…"
