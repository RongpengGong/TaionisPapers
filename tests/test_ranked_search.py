"""Parity and isolation tests for the optional Rust + FTS5 ranking path."""
from __future__ import annotations

import random
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from papermap import backup, query, ranking, search, search_aux


@pytest.fixture
def native(monkeypatch):
    monkeypatch.delenv("PAPERMAP_DISABLE_NATIVE", raising=False)
    if not ranking.available():
        pytest.skip("Optional FTS5 adapter unavailable")
    return ranking._engine()


def _seed(reg, n=1200):
    a = reg.create_paper(title="A")
    b = reg.create_paper(title="B")
    c = reg.create_paper(title="C", status="ignored")
    search.ensure_schema(reg)
    with reg.transaction() as db:
        # Equal scores, sparse ids, ignored papers, substring matches,
        # overlaps, non-ASCII case folds, and more than a page of ties.
        def rows():
            for i in range(n):
                yield (i * 3 - 10, c if i < n // 2 else a if i % 2 else b, "page" if i % 17 else "notes",
                       i, f"p.{i}", "spatial cell " if i % 33 else "spatial spatial cells 肝癌组织 abcabcaaa ſtk KLM")
        db.executemany("INSERT INTO search_index(rowid,paper_id,kind,page,label,body) VALUES(?,?,?,?,?,?)", rows())
    search.backfill(reg)
    return a, b, c


def _check(monkeypatch, reg, text, **opts):
    with monkeypatch.context() as legacy:
        legacy.setenv("PAPERMAP_DISABLE_NATIVE", "1")
        expected = search.search(reg, text, **opts)
    result = search.search(reg, text, **opts)
    assert result == expected
    return result


def test_native_rank_reuses_ids_and_filters_before_offset(native, registry, monkeypatch):
    a, b, _ = _seed(registry)
    traces = []
    reader = registry.ranking_reader()
    reader.db.set_trace_callback(traces.append)
    _check(monkeypatch, registry, "spatial", limit=20)
    assert any("papermap_postings_v1" in stmt for stmt in traces)
    traces.clear()
    hits = _check(monkeypatch, registry, "spatial", offset=27, limit=44, include_body=False)
    assert len(hits) == 44
    assert not any("papermap_postings_v1" in stmt for stmt in traces)
    _check(monkeypatch, registry, "spatial", offset=475, limit=60, visible_only=True)
    for opts in ({"kinds": {"notes"}}, {"paper_ids": [b]}, {"paper_ids": [a, b], "visible_only": True}):
        for term in ('"spatial cell"', "spatial cell", "cell 肝癌组织", "stk KLM", "spatial missing"):
            _check(monkeypatch, registry, term, any_term=True, offset=3, limit=12, **opts)
    assert reader.pages and not reader.db.in_transaction


def test_combining_kind_and_paper_uses_the_paper_index(native, registry, monkeypatch):
    a, b, first = _seed(registry)
    reader = registry.ranking_reader()
    traces = []
    reader.db.set_trace_callback(traces.append)
    _check(monkeypatch, registry, "spatial")
    for selected, kinds, visible in (([a, b], {"notes"}, True), ([first], {"page"}, False),
                                     ([first, a], {"notes", "page"}, True)):
        traces.clear()
        hits = _check(monkeypatch, registry, "spatial", paper_ids=selected, kinds=kinds, offset=1,
                      visible_only=visible, limit=14, include_body=False)
        assert hits
        statements = [s for s in traces if "SELECT rid FROM search_rows AS search_index" in s]
        assert len(statements) == 1
        plan = list(reader.db.execute("EXPLAIN QUERY PLAN " + statements[0]))
        assert any("SEARCH" in r[3] and "ix_search_rows_paper" in r[3] for r in plan)
        assert not any("papermap_postings_v1" in stmt for stmt in traces)


def test_native_mixed_case_overlaps_and_empty_result(native, registry, monkeypatch):
    _seed(registry, 100)
    for q in ["aaa", "abca", "ABCABC", '"spatial spatial"', "ſtk", "stk", "klm", "KLM", "肝癌组",
              "spatial spatial", "spatial zzzz", "cell 肝癌组", "cell abc xxxxx", '"non existent"']:
        for any_term in (False, True):
            _check(monkeypatch, registry, q, any_term=any_term, visible_only=True)
    for q in ["cell 肝", "cell CD", "h2 cell", "肝 癌", "cell _", "spatial %"]:
        _check(monkeypatch, registry, q)
        _check(monkeypatch, registry, q, any_term=True)


def test_native_scores_match_sqlite_for_each_phrase_count(native, registry):
    rng = random.Random(2179)
    words = ["abc", "C++", "aſk", "肝癌组", "neAR", "ΑΒΓ", "xxx", "cd8"]
    search.ensure_schema(registry)
    with registry.transaction() as db:
        db.executemany("INSERT INTO search_index(paper_id,kind,body) VALUES(1,'page',?)", (
            (" ".join(w * rng.randrange(1, 10) for j, w in enumerate(words) if rng.random() < 0.3 + j/12)
             + "." * rng.randrange(100),) for _ in range(500)))
    reader = registry.ranking_reader()
    run, modes = native
    for n in range(1, 9):
        if n not in modes:  # an unsupported compiler mode always goes to SQL
            continue
        for terms in [words[:n], [rng.choice(words) for _ in range(n)]]:
            parts = [reader._phrase(t, ranking._MAX_INPUT) for t in terms]
            for any_term in (False, True):
                expr = (" OR " if any_term else " AND ").join(map(ranking._literal, terms))
                expected = registry.query("SELECT rowid,rank FROM search_index WHERE search_index MATCH ? "
                                          "ORDER BY rank,rowid LIMIT 130", (expr,))
                assert ranking._top(run, parts, any_term, modes[n], 130) == list(map(tuple, expected))


def test_cache_follows_external_edits_rollback_and_reused_id(native, registry, config):
    a, _, _ = _seed(registry, 50)
    with query.open_library(config.db_path) as external:
        for reg in (external, registry):
            assert not search.search(reg, "changed")
            assert search.search(reg, "spatial", paper_ids=[a])
        with registry.transaction() as db:
            search_aux.replace(db, a, [("notes", None, "mine", "changed")])
            # The live writer must read its own changes.
            assert search.search(registry, "changed")
            assert not search.search(external, "changed")
        for reg in (external, registry):
            assert [r["body"] for r in search.search(reg, "changed")] == ["changed"]
            assert not search.search(reg, "spatial", paper_ids=[a])
        with pytest.raises(RuntimeError), registry.transaction() as db:
            search_aux.replace(db, a, [("notes", None, "mine", "reverted")])
            assert search.search(registry, "reverted")
            raise RuntimeError("rollback")
        with registry.transaction() as db:
            search_aux.replace(db, a, [("notes", None, "mine", "updated")])
        for reg in (external, registry):
            assert not search.search(reg, "changed")
            assert not search.search(reg, "reverted")
            assert search.search(reg, "updated")
        reader = external.ranking_reader()
        assert reader.db.execute("PRAGMA query_only").fetchone()[0] == 1
        assert not reader.db.getconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_LOAD_EXTENSION)
        with pytest.raises(sqlite3.Error):
            reader.db.execute("DELETE FROM papers")
    assert reader.closed
    assert not reader.pages and not reader.postings


def test_rank_and_body_share_one_snapshot_while_writer_commits(native, registry, monkeypatch):
    a = registry.create_paper(title="A")
    search.ensure_schema(registry)
    with registry.transaction() as db:
        search_aux.replace(db, a, [("notes", None, "label", "initial note")])
    reader = registry.ranking_reader()
    original = reader._page
    ready, proceed = Event(), Event()

    def hold(*args):
        ids = original(*args)
        ready.set()
        assert proceed.wait(10)
        return ids

    monkeypatch.setattr(reader, "_page", hold)
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(search.search, registry, "initial")
        assert ready.wait(5)
        try:
            def save():
                with registry.transaction() as db:
                    search_aux.replace(db, a, [("notes", None, "label", "final note")])
            pool.submit(save).result(timeout=5)
        finally:
            proceed.set()
        assert future.result(timeout=5)[0]["body"] == "initial note"
    assert not search.search(registry, "initial")
    assert search.search(registry, "final")[0]["body"] == "final note"


def test_reopen_after_restore_and_delete(native, registry, config):
    a, _, _ = _seed(registry, 16)
    before = search.search(registry, "spatial", paper_ids=[a])
    assert before
    snapshot = backup.create(config, registry)
    old = registry.ranking_reader()
    search.drop_paper(registry, a)
    assert not search.search(registry, "spatial", paper_ids=[a])
    backup.restore(config, registry, snapshot.name)
    assert old.closed
    assert search.search(registry, "spatial", paper_ids=[a]) == before


def test_budget_or_bad_native_output_goes_to_sql(native, registry, monkeypatch):
    _seed(registry)
    monkeypatch.setattr(ranking, "_MAX_INPUT", 96)
    assert len(_check(monkeypatch, registry, "spatial")) == 300
    assert not registry.ranking_reader().pages
    monkeypatch.setattr(ranking, "_MAX_INPUT", 1000000)
    monkeypatch.setattr(ranking, "_top", lambda *args: None)
    assert len(_check(monkeypatch, registry, "spatial")) == 300
    assert _check(monkeypatch, registry, "spatial", limit=-1)
    assert _check(monkeypatch, registry, "spatial", limit=10000)


def test_bounds_and_stale_auxiliary_metadata(native, registry, monkeypatch):
    a, _, _ = _seed(registry, 120)
    _check(monkeypatch, registry, "spatial", paper_ids=[a])
    registry.execute("INSERT INTO search_index(paper_id,kind,body) VALUES(?, 'notes','unmapped spatial')", (a,))
    assert _check(monkeypatch, registry, "unmapped", paper_ids=[a])
    monkeypatch.setattr(ranking, "_CACHE_BYTES", 256)
    monkeypatch.setattr(ranking, "_MAX_KEYS", 3)
    for q in ("spatial", "cell", "spatial cell", "cells", "absent", "another", "肝癌组"):
        _check(monkeypatch, registry, q)
    reader = registry.ranking_reader()
    assert reader.size <= 256 and len(reader.postings) <= 3 and len(reader.pages) <= 3


def test_python_only_and_custom_rank_preserved(registry, monkeypatch):
    _seed(registry, 80)
    with monkeypatch.context() as disabled:
        disabled.setenv("PAPERMAP_DISABLE_NATIVE", "1")
        assert search.search(registry, "spatial")
        assert registry._rank_reader is None
    registry.execute("INSERT INTO search_index(search_index,rank) VALUES('rank','bm25(1,1,1,1,2.0)')")
    _check(monkeypatch, registry, "spatial cell")
    if registry._rank_reader:
        assert not registry._rank_reader.pages


def test_no_native_support_does_not_change_results(registry, monkeypatch):
    _seed(registry, 50)
    monkeypatch.setattr(ranking, "_engine", lambda: None)
    assert search.search(registry, "spatial")
    assert registry._rank_reader is None


@pytest.mark.parametrize("wide", ["tokens", "rowid", "occurrences"])
def test_wide_postings_preserve_earlier_rows_and_length_hints(native, registry, monkeypatch, wide):
    import struct

    search.ensure_schema(registry)
    rid = 2 ** 41 if wide == "rowid" else 9510
    body = {"tokens": "aaa bbb" + "x" * 80000, "rowid": "aaa bbb",
            "occurrences": "a" * 70000 + " bbb"}[wide]
    with registry.transaction() as db:
        db.executemany("INSERT INTO search_index(rowid,paper_id,kind,page,body) VALUES(?,1,'page',?,?)",
                       ((i, i, "aaa bbb ccc " + "x" * (i % 12)) for i in range(1, 9001)))
        db.execute("INSERT INTO search_index(rowid,paper_id,kind,page,body) VALUES(?,1,'page',?,?)", (rid, rid, body))
    reader = registry.ranking_reader()
    for q in ["ccc", "aaa", "bbb", "ccc aaa", "aaa bbb"]:
        _check(monkeypatch, registry, q, limit=111, include_body=False)
    assert struct.unpack_from("=q", reader.postings["ccc"], 24)[0] == 8
    for term in ("aaa", "bbb"):
        blob = reader.postings[term]
        assert struct.unpack_from("=q", blob, 24)[0] == 16
        docid, tf, length = struct.unpack_from("=qii", blob, len(blob)-16)
        assert docid == rid and length == len(body) - 2
        if term == "aaa" and wide == "occurrences":
            assert tf == 69998
    # Less than the storage needed to widen a populated compact list.
    reader.clear()
    monkeypatch.setattr(ranking, "_MAX_INPUT", 80000)
    assert _check(monkeypatch, registry, "aaa", limit=19)
    assert not reader.pages


def test_restricted_and_intersection_frequencies_keep_global_order(native, registry, monkeypatch):
    a, b, _ = _seed(registry, 1400)
    reader = registry.ranking_reader()
    for term in ("spatial abc", "abc spatial", "spatial missing", "cell cell abc", "cell spatial"):
        for union in (False, True):
            hits = _check(monkeypatch, registry, term, paper_ids=[a], any_term=union)
            assert all(hit["paper_id"] == a for hit in hits)
            _check(monkeypatch, registry, term, paper_ids=[b], visible_only=True, any_term=union)
    assert not reader.postings  # restricted data must not replace the global lists
    _check(monkeypatch, registry, "spatial abc")
    _check(monkeypatch, registry, "spatial")
    _check(monkeypatch, registry, "abc")
    _check(monkeypatch, registry, "spatial cell", any_term=True)


def test_too_deep_filtered_page_falls_back_to_complete_query(native, registry, monkeypatch):
    _seed(registry, 2400)
    monkeypatch.setattr(ranking, "_MAX_TOP", 512)
    hits = _check(monkeypatch, registry, "spatial", offset=220, limit=137, visible_only=True)
    assert len(hits) == 137
    assert _check(monkeypatch, registry, "spatial", limit=100, offset=2255)


def test_unavailable_adapter_does_not_weaken_sql_loading(native, registry, monkeypatch):
    _seed(registry, 75)
    captured = []
    def fail(db):
        captured.append(db)
        raise sqlite3.OperationalError("unavailable")
    monkeypatch.setattr(ranking, "_install", fail)
    _check(monkeypatch, registry, "spatial")
    assert captured
    with pytest.raises(sqlite3.ProgrammingError):
        captured[0].execute("SELECT 1")
    assert not registry.conn.getconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_LOAD_EXTENSION)


def test_intersected_postings_never_poison_a_standalone_query(native, registry, monkeypatch):
    import struct

    _seed(registry, 1400)
    reader = registry.ranking_reader()
    # Only every 33rd entry has "abc". Keep the global document frequency
    # for "spatial" even when only matching rows need lengths and counts.
    tiny = reader._phrase("abc", ranking._MAX_INPUT)
    partial = reader._phrase("spatial", ranking._MAX_INPUT, ranking._INTERSECT, tiny)
    assert len(partial) == len(tiny)
    assert struct.unpack_from("=q", partial, 16)[0] == 1400
    assert "spatial" not in reader.postings
    for term in ("spatial abc", "abc spatial", "spatial abc cell"):
        assert len(_check(monkeypatch, registry, term)) == 43
    assert "spatial" not in reader.postings
    assert len(_check(monkeypatch, registry, "spatial", limit=1600)) == 1400
    # Cached streams have to respect the same aggregate cap as fresh ones.
    monkeypatch.setattr(ranking, "_MAX_INPUT", len(reader.postings["spatial"]))
    assert len(_check(monkeypatch, registry, "spatial abc", any_term=True, limit=1600)) == 1400
    assert not any(key[1] for key in reader.pages)


def test_failed_extension_load_restores_permissions(native, monkeypatch, tmp_path):
    from contextlib import closing

    with closing(sqlite3.connect(":memory:")) as db:
        option = sqlite3.SQLITE_DBCONFIG_ENABLE_LOAD_EXTENSION
        monkeypatch.setattr(ranking.matcher, "_library", lambda: tmp_path / "does-not-exist")
        with pytest.raises(sqlite3.Error):
            ranking._install(db)
        assert not db.getconfig(option)
        with pytest.raises(sqlite3.OperationalError, match="not authorized"):
            db.execute("SELECT load_extension('disabled')")


def test_unsupported_queries_preserve_sql_without_opening_reader(native, registry, monkeypatch):
    _seed(registry, 100)
    for term, options in [
        ("spatial", {"offset": 8192}), ("spatial", {"limit": -1}), ("spatial", {"offset": -1}),
        ("spatial " * 9, {}), ("spatial ab", {"any_term": True}), ("spatial ab", {}), ("a" * 257, {}),
    ]:
        _check(monkeypatch, registry, term, **options)
        assert registry._rank_reader is None


def test_cached_phrases_can_be_narrowed_without_rescanning_fts(native, registry, monkeypatch):
    a, b, _ = _seed(registry, 1400)
    reader = registry.ranking_reader()
    for term in ("spatial", "abc", "cell"):
        assert _check(monkeypatch, registry, term)
    traces = []
    reader.db.set_trace_callback(traces.append)
    for opts in ({"paper_ids": [a]}, {"paper_ids": [b], "visible_only": True}, {"kinds": {"notes"}}):
        for text in ("spatial", "abc spatial", "spatial cell", "abc cell spatial"):
            for union in (False, True):
                _check(monkeypatch, registry, text, **opts, any_term=union, offset=3, limit=17)
    assert not any("papermap_postings_v1" in stmt for stmt in traces)
    # Combine one cached full stream and one previously unseen term.
    for union in (False, True):
        _check(monkeypatch, registry, "spatial KLM", paper_ids=[a], any_term=union, limit=21)
    assert any("papermap_postings_v1" in stmt for stmt in traces)
    assert "KLM" not in reader.postings


def test_rank_reader_tracks_the_open_database_not_a_new_working_directory(native, tmp_path, monkeypatch):
    from contextlib import closing

    from papermap.registry import Registry

    one, two = tmp_path / "first", tmp_path / "second"
    one.mkdir()
    two.mkdir()
    monkeypatch.chdir(one)
    with closing(Registry("library.db")) as source:
        _seed(source, 35)
        monkeypatch.chdir(two)
        with closing(Registry("library.db")) as other:
            _seed(other, 26)
        assert len(search.search(source, "spatial")) == 35
        assert source.ranking_reader().pages
    with closing(Registry(":memory:")) as memory:
        _seed(memory, 11)
        assert len(search.search(memory, "spatial")) == 11
        assert memory.ranking_reader() is None


def test_mcp_keeps_one_read_only_snapshot_until_metadata_is_read(native, registry):
    from contextlib import closing

    from papermap.web.mcp_api import _LibraryReader

    a, _, _ = _seed(registry, 1400)
    uri = registry.db_path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, factory=_LibraryReader)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        trace = []
        db.set_trace_callback(trace.append)
        hits = search.search(db, "spatial", paper_ids=[a], visible_only=True, limit=1)
        assert hits[0]["paper_id"] == a
        assert any("papermap_postings_v1" in stmt for stmt in trace)
        assert db.in_transaction and not db.getconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_LOAD_EXTENSION)
        registry.execute("UPDATE papers SET title='new title' WHERE id=?", (a,))
        assert db.one("SELECT title FROM papers WHERE id=?", (a,))[0] == "A"
        db.rollback()
        assert db.one("SELECT title FROM papers WHERE id=?", (a,))[0] == "new title"
        with pytest.raises(sqlite3.Error):
            db.execute("DELETE FROM papers")


def test_basic_read_only_adapter_can_still_use_sql(registry):
    _seed(registry, 88)

    class Adapter:
        one = registry.one
        query = registry.query
        query_mapped = registry.query_mapped

    assert search.search(Adapter(), "spatial", include_body=False) == search.search(
        registry, "spatial", include_body=False)


def test_mixed_han_limits_and_updates(native, registry, monkeypatch):
    a, b, _ = _seed(registry)
    reader = registry.ranking_reader()
    traces = []
    reader.db.set_trace_callback(traces.append)
    _check(monkeypatch, registry, "spatial")
    traces.clear()
    rows = _check(monkeypatch, registry, "spatial 肝癌", limit=9)
    assert len(rows) == 9
    assert any("search_han MATCH" in stmt for stmt in traces)
    assert not any("papermap_postings_v1" in stmt for stmt in traces)
    for text in ["cell 肝癌", "spatial cell 肝癌", "肝 组织 spatial", "肝 cancer", "spatial 癌 aa",
                 "spatial 肝 癌", "spatial 癌 癌", "肝 细胞 spatial", "spatial 𠀀"]:
        for opts in ({}, {"visible_only": True}, {"paper_ids": [a, b]}, {"kinds": {"notes"}}):
            _check(monkeypatch, registry, text, limit=7, offset=2, include_body=False, **opts)
    with registry.transaction() as con:
        search_aux.replace(con, a, [("page", 0, "p.1", "spatial 肝癌 𠀀 single")])
    assert len(_check(monkeypatch, registry, "spatial 𠀀")) == 1
    # Incomplete and over-budget auxiliary indexes must fall back, never truncate.
    monkeypatch.setattr(ranking, "_MAX_SCOPE", 1)
    reader.clear()
    assert len(_check(monkeypatch, registry, "spatial 肝癌")) > 1
    with registry.transaction() as con:
        con.execute("UPDATE search_build SET complete=0")
    assert len(_check(monkeypatch, registry, "spatial 肝癌")) > 1


def test_mixed_ascii_pair_bitmap_rank_and_stale_masks(native, registry, monkeypatch):
    a, _, _ = _seed(registry)
    monkeypatch.setattr(ranking, "_PAIR_PROBE", 16)
    reader = registry.ranking_reader()
    traces = []
    reader.db.set_trace_callback(traces.append)
    assert _check(monkeypatch, registry, "spatial ab", limit=11, offset=3, include_body=False)
    assert any("ascii_pairs" in stmt and "json_group_array" in stmt for stmt in traces)
    for q in ["spatial ra", "spatial aB", "spatial xy", "cell CD", "cell ab bc", "cell aa %", "cell a"]:
        _check(monkeypatch, registry, q, limit=7, offset=3)
    with registry.transaction() as con:
        search_aux.replace(con, a, [("page", 0, "p.1", "spatial AB CD")])
    assert len(_check(monkeypatch, registry, "spatial CD")) == 1
    with registry.transaction() as con:
        con.execute("UPDATE search_rows SET ascii_pairs=NULL WHERE paper_id=?", (a,))
    assert len(_check(monkeypatch, registry, "spatial CD")) == 1
