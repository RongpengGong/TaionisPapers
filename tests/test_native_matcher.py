"""Parity between the optional compiled matcher, Python fallback and 0.2.50."""
from __future__ import annotations

import random
import re
from datetime import date

import pytest

from papermap import matcher, tracking


def legacy(tree, text):
    if not tree:
        return False
    kind, value = tree
    if kind == "t":
        return re.search(r"(?<![a-z0-9])" + re.escape(value) + r"(?![a-z0-9])", text) is not None
    return (any if kind == "or" else all)(legacy(child, text) for child in value)


@pytest.mark.parametrize("native", [False, True])
def test_term_boundaries_expressions_and_record_order(native, monkeypatch):
    if native:
        monkeypatch.delenv("PAPERMAP_DISABLE_NATIVE", raising=False)
        if not matcher._native():
            pytest.skip("optional Rust matcher is not installed")
    else:
        monkeypatch.setenv("PAPERMAP_DISABLE_NATIVE", "1")
    rng = random.Random(30)
    words = ["x", "HCC1", "HCC", "HCC2", "肝癌", "[hcc]", "y", "x-y", "é", "β", "_hcc", "6",
             "Cell", "CELL", "RNA-seq", "肺癌", "xβ", "λ", "+", "a.b", "Foo", "bar", "😀"]
    rows = [{"title": rng.choice(words), "abstract": " ".join(rng.choices(words, k=120))}
            for _ in range(1200)]
    batch = matcher.TextBatch(rows)
    assert (batch._data is not None) == native
    for query in ["", "HCC", 'HCC AND ("X-Y" OR "RNA-seq")', '("foo bar" OR 6) AND HCC1',
                  'xβ AND β', "肝癌 OR 肺癌", 'λ (Cell OR x) AND "+"', 'a.b', '😀', 'nosuchword', '""']:
        tree = tracking.parse_query(query)
        expected = bytes(legacy(tree, f"{r['title']} {r['abstract']}".lower()) for r in rows)
        assert batch.match(tree) == expected
        if query and query != '""':
            assert (batch._data is not None) == native


def test_native_error_and_embedded_nul_fall_back_without_losing_hits(monkeypatch):
    monkeypatch.setattr(matcher, "_native", lambda: lambda *_: -1)
    rows = [{"title": "HCC" if i % 2 else "HCC1", "abstract": "β"} for i in range(200)]
    batch = matcher.TextBatch(rows)
    assert batch._data
    assert batch.match(tracking.parse_query("HCC")) == bytes([0, 1] * 100)
    assert batch._data is None
    rows[0]["title"] = "HCC\x00xyz"
    assert sum(matcher.TextBatch(rows).match(tracking.parse_query("hcc"))) == 101


def test_window_normalized_once_with_independent_cutoffs_and_refetch():
    class Metadata:
        def _get_json(self, url, *_a, **_kw):
            return {"messages": [{"total": 3}], "collection": [
                {"title": "HCC", "date": f"2026-11-{n}", "doi": f"10.1101/2026.11.{n}.1", "version": "1"}
                for n in (10, 15, 20)]}

    source = tracking.BioRxivSource(Metadata())
    source.SERVERS = ("biorxiv",)
    fetch = lambda since: source.fetch(None, {"query": "hcc"}, date(2026, 11, since), 50)
    assert len(fetch(10)) == 3
    first_batch = source._texts["biorxiv"]
    assert len(fetch(18)) == 1
    assert source._texts["biorxiv"] is first_batch
    assert len(fetch(9)) == 3
    assert source._texts["biorxiv"] is not first_batch


def test_round_title_cache_preserves_cutoff_order_and_new_ids(registry):
    from rapidfuzz import fuzz

    tracking.ensure_schema(registry)
    cache = tracking.CandidateTitles()

    def insert(title, year):
        return registry.execute("INSERT INTO track_candidates(title,title_key,year,created_at,updated_at) "
                                "VALUES(?,?,?,'2026','2026')", (title, title, year)).lastrowid

    def lookup(key, year=2026):
        result = tracking.find_existing(registry, {"title": key, "year": year}, titles=cache)
        return result["id"] if result else None

    text = "a" * 40
    assert lookup(text) is None
    insert("a" * 39 + "x", 2024)  # too old
    insert("a" * 37 + "yyy", 2026)  # below threshold
    assert not lookup(text)
    first = insert("a" * 38 + "zz", 2025)
    assert fuzz.ratio(text, "a" * 38 + "zz") == 95
    assert lookup(text) == first
    second = insert("a" * 39 + "b", 2026)
    assert lookup(text) == first
    registry.execute("DELETE FROM track_candidates WHERE id=?", (first,))
    assert lookup(text) == second
    exact = insert(text, 2021)
    assert lookup(text) == exact  # exact titles work across years
    for year in (None, 2022, 2024, 2025, 2026, 2027):
        assert lookup("z" * 50, year) is None
        assert len(cache.windows) <= 3


def test_tracking_sync_rechecks_after_external_import_and_rollback(registry, config):
    from papermap.registry import Registry

    tracking.ensure_schema(registry)
    tracking.sync_library(registry)
    registry.execute("INSERT INTO track_candidates(title,title_key,doi,created_at,updated_at) "
                     "VALUES('title','title','10.1234/abc','2026','2026')")
    tracking.sync_library(registry)
    with pytest.raises(RuntimeError):
        with registry.transaction() as db:
            db.execute("UPDATE track_candidates SET status='later'")
            assert registry.change_token() is None
            raise RuntimeError("roll back")
    tracking.sync_library(registry)
    other = Registry(config.db_path)
    try:
        pid = other.create_paper(title="A paper", doi="10.1234/ABC", status="done")
        tracking.sync_library(registry)
        row = registry.one("SELECT status,paper_id FROM track_candidates")
        assert tuple(row) == ("imported", pid)
        assert not registry.conn.in_transaction
    finally:
        other.close()
