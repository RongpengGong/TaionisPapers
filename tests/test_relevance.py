"""Library search behavior independent of the source/packaged execution path."""
import random
import re
from html import unescape

import pytest
from fastapi.testclient import TestClient

from papermap import native_core, relevance, search, search_aux
from papermap.web.app import create_app
from .test_pipeline import make_pipeline


def paper(registry, title, pages, *, status="done"):
    pid = registry.create_paper(title=title, status=status)
    search.ensure_schema(registry)
    with registry.transaction() as con:
        search_aux.replace(con, pid, [("page", i, f"p.{i + 1}", s) for i, s in enumerate(pages)])
    return pid


def web(config, registry):
    pipe, _ = make_pipeline(config, registry)
    return TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")


@pytest.mark.parametrize("native", [False, True])
def test_mixed_terms_and_phrases(native, monkeypatch, registry):
    monkeypatch.setenv("PAPERMAP_DISABLE_NATIVE", "0" if native else "1")
    if native and not native_core.engine():
        pytest.skip("optional Rust extension")
    assert relevance.terms('免疫CD8+细胞 PD-1信号 "肝癌RNA" "spatial omics"') == [
        "免疫", "CD8+", "细胞", "PD-1", "信号", "肝癌RNA", "spatial omics"]
    assert relevance.terms("scRNA-seq𠀀 中文：Visium 第2组") == ["scRNA-seq", "𠀀", "中文", "Visium", "第2组"]
    assert relevance.terms("  ") == []
    assert relevance.terms("IL-2 IL-2") == ["IL-2"]
    a = paper(registry, "A", ["AI in 肝癌", "CD8+ marked 细胞", "PD-1：信号"])
    b = paper(registry, "B", ["AI肝癌", "CD8+", "细胞"])
    assert [r["paper_id"] for r in search.search(registry, "AI肝癌")] == [b]
    for q, ids in [("AI肝癌", [a, b]), ('"AI肝癌"', [b]), ("CD8+细胞", [a]), ("PD-1信号", [a])]:
        results = search.search(registry, q, terms=relevance.terms(q))
        assert [h["paper_id"] for h in results] == ids
    assert {h["paper_id"] for h in search.search(registry, "AI 肝癌", any_term=True)} == {a, b}


def test_rust_and_fallback_order_match(monkeypatch):
    monkeypatch.delenv("PAPERMAP_DISABLE_NATIVE", raising=False)
    core = native_core.engine()
    if not core:
        pytest.skip("optional Rust extension")
    rng = random.Random(42)
    for keys in (["CAR"], ["T", "cell"], ["𠀀", "CD8+"], ["空间", "Visium"], ["PD-1"], ["ß"], [], [""]):
        parts = keys + ["新", "carcinoma", "car-T", "PD-1", "cellular", " ", "Β", "𠀀", "🧪", " "]
        rows = [("".join(rng.choices(parts, k=i % 11)), " ".join(rng.choices(parts, k=5)), i, i%25+1)
                for i in range(300)]
        assert core.paper_order(keys, rows) == relevance._order(keys, rows)
        for text, _, _, _ in rows:
            assert core.split_mixed(text) == relevance._split_mixed(text)


def test_paper_order_and_pagination_preserve_hits_and_visibility(config, registry):
    paper(registry, "Ignored article", ["CAR"] * 9, status="ignored")
    noisy = paper(registry, "Appendix", ["CAR " * 3] * 13)
    exact = paper(registry, "CAR", ["CAR protein"])
    c = web(config, registry)
    r = c.get("/search?q=CAR&kind=page").text
    assert r.index(f'/?id={exact}">CAR') < r.index(f'/?id={noisy}">Appendix')
    assert "Ignored article" not in r and "<details>" in r
    r = c.get("/search?q=CAR&kind=page&sort=count").text
    assert r.index(f'/?id={noisy}">Appendix') < r.index(f'/?id={exact}">CAR')
    pid = paper(registry, "Long", ["UniqueTerm"] * 612)
    url = "/search?q=UniqueTerm&kind=page&sort=count"
    seen = []
    for expected in [300, 300, 12]:
        response = c.get(url)
        assert response.status_code == 200 and "只显示前" not in response.text
        rows = re.findall(fr"/reader/{pid}\?page=(\d+)&q=UniqueTerm", response.text)
        assert len(rows) == expected
        seen.extend(map(int, rows))
        nxt = re.search(r'rel="next" href="([^"]+)"', response.text)
        if expected == 12:
            assert not nxt
        else:
            url = unescape(nxt[1])
            assert "kind=page" in url and "sort=count" in url
    assert seen == list(range(1, 613))


def test_opt_in_expansion_literal_highlights_and_page_links(config, registry):
    a = paper(registry, "Visium original", ["Visium 肝癌 <mark> &mark", "spatial omics and tissue"])
    b = paper(registry, "Related title", ["Xenium"])
    c = web(config, registry)
    view = c.get("/search", params={"q":"Visium"}).text
    assert "同时搜索同类术语" in view and "Related title" not in view
    expanded = c.get("/search", params={"q":"Visium", "expand":1}).text
    assert f"/reader/{a}?page=1&q=Visium" in expanded and f"/reader/{b}?page=1&q=Xenium" in expanded
    assert "Related title" not in c.get("/search", params={"q":'"Visium"', "expand":1}).text
    mixed = c.get("/search", params={"q":"肝癌Visium"}).text
    assert "<mark>Visium</mark> <mark>肝癌</mark>" in mixed and f"/reader/{a}?page=1&q=Visium" in mixed
    phrase = c.get("/search", params={"q":'"spatial omics"'}).text
    assert "q=spatial%20omics&amp;phrase=1" in phrase
    overlap = c.get("/search", params={"q":"mark &mark"}).text
    assert "&lt;<mark>mark</mark>&gt; <mark>&amp;mark</mark>" in overlap
