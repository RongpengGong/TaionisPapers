"""Two-character scientific abbreviations, resumable migrations and edits."""
from concurrent.futures import ThreadPoolExecutor
from itertools import product
import random
import sqlite3
from string import ascii_letters, ascii_lowercase, digits
from threading import Event

import pytest

from papermap import matcher, query, search, search_aux
from papermap.registry import Registry

ALPHABET = ascii_lowercase + digits


def _seed_031(reg):
    first = reg.create_paper(title="A")
    second = reg.create_paper(title="B")
    hidden = reg.create_paper(title="C", status="ignored")
    with reg.conn as db:
        db.executescript(search.SCHEMA + search_aux.SCHEMA)
        db.execute("ALTER TABLE search_rows ADD COLUMN singles INTEGER NOT NULL DEFAULT 0")
        for pid, row in [
                (first, ("page", 0, "prelude CD8 H2 abc nk 肝癌")),
                (first, ("notes", None, "cd 肝 T cell")),
                (second, ("page", 1, "NK T IL6 H-2 2b")),
                (second, ("translation", None, "ABC 39 A_ H\x002 H2")),
                (hidden, ("card", None, "αδ 核 心 H2 H2")),
        ]:
            kind, page, body = row
            rid = db.execute("INSERT INTO search_index(paper_id,kind,page,label,body) VALUES(?,?,?,?,?)",
                             (pid, kind, page, kind, body)).lastrowid
            han = search_aux._pairs(body)
            db.execute("INSERT INTO search_rows(rid,paper_id,kind,page,han,singles) VALUES(?,?,?,?,?,1)",
                       (rid, pid, kind, page, search_aux._tag(han)))
            if han:
                db.execute("INSERT INTO search_han(rowid,pairs) VALUES(?,?)", (rid, han))
        db.execute("UPDATE search_build SET mapped=1,complete=1,cursor=?", (rid,))
    return first, second


def _results(reg):
    return [search.search(reg, q, **opts)
            for q in ["CD", "nk", "H2", "39", "CD nk", "NK H2", "H2 肝", "2B", "CD T", "T cell",
                      "a_", "H%", "H2 %", "h2 _", "H2 abc", "肝癌", "αδ", "H-"]
            for opts in ({}, {"any_term": True}, {"limit": 1, "offset": 1}, {"visible_only": True},
                         {"paper_ids": [2]}, {"kinds": {"notes", "page"}, "include_body": False})]


def test_upgrade_031_in_place_old_readers_interruption_resume_and_mixed_terms(registry, config):
    _seed_031(registry)
    expected = _results(registry)
    with query.open_library(config.db_path) as reader:
        assert _results(reader) == expected
        assert search_aux.ascii_filter(reader, ["CD"], False) is None
    search.ensure_schema(registry)
    assert not search_aux.backfill_step(registry, size=1)
    assert search_aux.ready(registry, singles=True)
    assert search_aux.ascii_filter(registry, ["CD"], False) is None
    assert _results(registry) == expected
    registry.execute("CREATE TRIGGER interrupt BEFORE UPDATE ON search_rows WHEN OLD.rid=3 "
                     "BEGIN SELECT RAISE(ABORT,'interrupted'); END")
    with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
        search_aux.backfill_step(registry, size=4)
    assert registry.one("SELECT count(*) FROM search_rows WHERE ascii_pairs IS NOT NULL")[0] == 1
    registry.execute("DROP TRIGGER interrupt")
    reopened = Registry(config.db_path)
    try:
        log = []
        reopened.conn.set_trace_callback(log.append)
        search.backfill(reopened)
        assert not any("INSERT INTO search_han" in stmt for stmt in log)
        assert _results(reopened) == expected
        assert any("substr(ascii_pairs" in stmt for stmt in log)
        assert search_aux.ascii_filter(reopened, ["CD", "%"], True) is None
        assert search_aux.ascii_filter(reopened, ["CD", "%"], False)
        assert search_aux.ascii_filter(reopened, ["CD", "NK"], True)
        assert search_aux.ascii_filter(reopened, ["A"], False) is None
        search.backfill(reopened, force=True)
        assert _results(reopened) == expected
    finally:
        reopened.close()


def test_mask_backfill_does_not_restore_stale_notes_or_ocr(registry, monkeypatch):
    first, second = _seed_031(registry)
    search.ensure_schema(registry)
    entered, release = Event(), Event()
    mask = search_aux._mask

    def blocked(text):
        if text.startswith("prelude"):
            entered.set()
            assert release.wait(5)
        return mask(text)

    monkeypatch.setattr(search_aux, "_mask", blocked)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(search_aux.backfill_step, registry)
        try:
            assert entered.wait(5)
            search.index_ocr_page(registry, first, 0, [[1, 2, 3, 4, "A9 γ", "ocr-0"]])
            search.drop_paper(registry, second)
            assert search.search(registry, "A9")[0]["page"] == 0
        finally:
            release.set()
        assert not future.result()
    search.backfill(registry)
    assert search_aux.ascii_filter(registry, ["A9"], False)
    assert search.search(registry, "A9")[0]["body"] == "A9 γ"
    assert not search.search(registry, "NK")
    assert not search.search(registry, "H2", visible_only=True)
    search.index_ocr_page(registry, first, 0, [[1, 2, 3, 4, "H2", "ocr-0"]])
    assert not search.search(registry, "A9")
    assert len(search.search(registry, "H2", visible_only=True)) == 1


def test_all_1296_pairs_match_like_and_honor_original_body(registry):
    search.ensure_schema(registry)
    pid = registry.create_paper(title="A")
    pairs = ["".join(chars) for chars in product(ALPHABET, repeat=2)]
    # Spread the pairs across enough rows to test both positive and negative masks.
    docs = [("page", i, str(i), " ".join(pairs[i::47]).upper()) for i in range(47)]
    docs.append(("notes", 48, "extra", "H-2 hβ2 H\x002 H2"))
    with registry.transaction() as db:
        search_aux.replace(db, pid, docs)
    for i, pair in enumerate(pairs):
        results = search.search(registry, pair, limit=100)
        expected = registry.query("SELECT page FROM search_index WHERE body LIKE ? ORDER BY rowid", ("%" + pair + "%",))
        assert [hit["page"] for hit in results] == [r[0] for r in expected] == [i % 47]


def test_native_matches_python_for_boundaries_gaps_and_fallback(monkeypatch):
    rng = random.Random(302)
    examples = ["", "Aa", "ZZ.00", "H2 H2.99", "abc" * 2031, "é K İ H\x002 中n\x00k"]
    examples.extend("".join(rng.choices(ascii_letters + digits + "   ü肝𠀁\x00🌏。/#", k=1024)) for _ in range(60))
    monkeypatch.setenv("PAPERMAP_DISABLE_NATIVE", "1")
    expected = [search_aux._mask(text) for text in examples]
    assert all(len(item) <= 186 and all(byte < 128 for byte in item) for item in expected)
    assert expected[5] == b""
    monkeypatch.delenv("PAPERMAP_DISABLE_NATIVE")
    if matcher._load_mask():
        assert [matcher.ascii_pairs(text) for text in examples] == expected
    monkeypatch.setattr(matcher, "_load_mask", lambda: lambda *_: -1)
    assert [search_aux._mask(text) for text in examples] == expected
