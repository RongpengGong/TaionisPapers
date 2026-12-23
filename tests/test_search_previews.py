"""Preview-only queries keep original paging, matched text and Unicode offsets."""
import random
import sqlite3

import pytest

from papermap import matcher, query, search

from .test_search_performance import _seed


def _native(monkeypatch):
    monkeypatch.delenv("PAPERMAP_DISABLE_NATIVE", raising=False)
    if matcher.snippet_finder(["肝"]) is None:
        pytest.skip("optional Rust previews are not installed")


def _expected(body, terms, width=90):
    # The original whole-body algorithm, independent of both implementations.
    lowered = body.lower()
    pos = min((i for term in terms if (i := lowered.find(term.lower())) >= 0), default=0)
    lo, hi = max(0, pos - width), pos + 2 * width
    excerpt = ("…" if lo else "") + body[lo:hi] + ("…" if hi < len(body) else "")
    return " ".join(excerpt.split())


def test_native_unicode_offsets_and_literals(monkeypatch):
    _native(monkeypatch)
    rng = random.Random(301)
    alphabet = ["a", "C", "T", "c", "ell", " ", "血", "aB", "𠀁", "\0", "é", "∞", "😀",
                "µ", "δ", "\r\n", "𝄞", "肝", "細胞", "細", "K", "İ", "Ｋ", "𝒪", "\u0301"]
    for terms in (["T"], ["T cell"], ["aB", "肝"], ["𠀁", "細胞", "X"], ["K", "kT"], ["absent"],
                  ["cc", "abc", "C"], ["i"], ["cell", "😀"], ["δ"], ["T", "aBK"]):
        find = matcher.snippet_finder(terms)
        for _ in range(120):
            body = "".join(rng.choices(alphabet, k=rng.randrange(1, 1200)))
            assert search._preview(body.encode(), terms, find) == _expected(body, terms)
    find = matcher.snippet_finder(["a", "k"])
    for pos in (0, 1, 89, 90, 91, 95, 1000):
        for suffix in (0, 1, 178, 179, 180, 400):
            body = "😀" * pos + "A" + "漢" * suffix
            assert search._preview(body.encode(), ["a", "k"], find) == _expected(body, ["a", "k"])


@pytest.mark.parametrize("native", [False, True])
def test_previews_agree_with_full_results_on_read_only_and_writable_libraries(config, registry, monkeypatch, native):
    if native:
        _native(monkeypatch)
    else:
        monkeypatch.setenv("PAPERMAP_DISABLE_NATIVE", "1")
    a, _, _ = _seed(registry)
    with registry.conn as db:
        db.executemany("INSERT INTO search_index(paper_id,kind,page,label,body) VALUES(?,?,?,?,?)", [
            (a, "translation", 3, "tr", "𠀀" * 1000 + "  T cell at the start 肝癌组织 " + "abc" * 800),
            (a, "page", 4, "p.5", "İK" * 1000 + " T Cell 中文 αδ " + "abc" * 800),
        ])
    search.backfill(registry)
    with query.open_library(config.db_path) as reader:
        for reg in (reader, registry):
            traces = []
            reg.conn.set_trace_callback(traces.append)
            try:
                for q in ["肝", "肝癌", "细 胞", "T cell", '"t cell"', "肝癌组织", "𠀀", "T 中文", "α", "%", "_"]:
                    for opts in ({}, {"limit": 1, "offset": 1, "visible_only": True}, {"any_term": True}):
                        expected = search.search(reg, q, **opts)
                        for hit in expected:
                            assert hit.pop("body")
                        assert search.search(reg, q, include_body=False, **opts) == expected
                assert any("CAST(body AS BLOB)" in stmt for stmt in traces) == native
            finally:
                reg.conn.set_trace_callback(None)


def test_preview_falls_back_on_bad_native_bounds_and_unsupported_queries(monkeypatch):
    monkeypatch.delenv("PAPERMAP_DISABLE_NATIVE", raising=False)
    for terms in ([""], ["\x00A"], ["\ud800"], ["X" * 65], ["a"] * 9):
        assert matcher.snippet_finder(terms) is None
    body = "𠀁" * 350 + " term " + "文" * 1024
    for start, end in ((1, 4), (0, 1_000_000), (23, 12)):
        def wrong_bounds(*args):
            args[-1][0], args[-1][1] = start, end
            return 0
        monkeypatch.setattr(matcher, "_load_snippet", lambda: wrong_bounds)
        assert search._preview(body.encode(), ["term"], matcher.snippet_finder(["term"])) == _expected(body, ["term"])
    monkeypatch.setattr(matcher, "_load_snippet", lambda: lambda *_: -1)
    assert search._preview(body.encode(), ["term"], matcher.snippet_finder(["term"])) == _expected(body, ["term"])


def test_utf16_database_uses_decoded_text(tmp_path, monkeypatch):
    _native(monkeypatch)
    db_path = tmp_path / "utf16.db"
    db = sqlite3.connect(db_path)
    try:
        db.execute("PRAGMA encoding = 'UTF-16le'")
        db.executescript(search.SCHEMA)
        db.execute("INSERT INTO search_index(paper_id,kind,body) VALUES(1,'page',?)", ("肝" * 200 + "形状",))
        db.commit()
    finally:
        db.close()
    with query.open_library(db_path) as reg:
        assert reg.one("PRAGMA encoding")[0] == "UTF-16le"
        assert search.search(reg, "形状", include_body=False)[0]["snippet"] == "…" + "肝" * 90 + "形状"
