"""Figures and formulas the AI writes into its answers: drawn locally, escaped, saved as jots."""
import json
import re

from fastapi.testclient import TestClient

from papermap import chat, figspec, mathlite, notecards
from papermap.web.app import create_app

from .test_pipeline import make_pipeline
from .test_web import _token

CHART = {
    "type": "chart", "x": {"label": "ROBO1 expression", "ticks": False}, "y": {"label": "Cell migration", "ticks": False},
    "series": [
        {"type": "line", "name": "分子环境 A：促进迁移", "color": "teal", "points": [[0, 1], [10, 9]]},
        {"type": "scatter", "color": "teal", "points": [[1, 2], [5, 5], [9, 8]]},
        {"type": "line", "name": "分子环境 B：抑制迁移", "color": "red", "points": [[0, 9], [10, 1]]},
    ],
    "lines": [{"y": 5, "dash": True}], "notes": [{"x": 2, "y": 5.3, "text": "混合分析：无明显效应"}],
    "caption": "假设性示例：遗漏分子环境会得到相反结论。", "hypothetical": True,
}


def test_chart_draws_lines_points_notes_and_marks_made_up_data():
    html = figspec.render(json.dumps(CHART, ensure_ascii=False))
    assert html.startswith('<figure class="pm-fig"') and "<svg" in html
    assert html.count("<path") == 2 and html.count("<circle") == 3
    assert "分子环境 A：促进迁移" in html and "混合分析：无明显效应" in html and "ROBO1 expression" in html
    assert "stroke-dasharray" in html  # the dashed reference line
    assert "示意 · 数据为假设" in html and "假设性示例" in html  # made-up numbers are labelled as such
    assert 'data-fig-act="png"' in html and 'data-fig-act="jot"' in html
    # every figure gets its own clip path, so two on one page do not share one
    second = figspec.render(json.dumps(CHART))
    ids = re.findall(r'clipPath id="([^"]+)"', html + second)
    assert len(ids) == 2 and ids[0] != ids[1]


def test_bars_forest_and_diagram():
    bars = figspec.render(json.dumps({"series": [
        {"type": "bar", "name": "scRNA", "points": [["HCC", 12], ["CCA", 5, 4, 6]]},
        {"type": "bar", "name": "spatial", "points": [["HCC", 7], ["CCA", 3]]}], "y": {"label": "papers"}}))
    assert bars.count('rx="2"') >= 4 + 2  # four bars plus two legend boxes
    assert "HCC" in bars and "spatial" in bars
    forest = figspec.render(json.dumps({"x": {"label": "Hazard ratio"}, "lines": [{"x": 1}], "series": [
        {"type": "forest", "points": [["Smith 2021", 1.4, 1.1, 1.8], ["Lee 2023", 0.9, 0.7, 1.2]]}]}))
    assert "Smith 2021" in forest and forest.count('width="10" height="10"') == 2
    diagram = figspec.render(json.dumps({"type": "diagram", "nodes": [
        {"id": "s", "text": "SLIT2"}, {"id": "r", "text": "ROBO1", "col": 1}, {"id": "m", "text": "细胞迁移", "row": 1, "col": 1}],
        "edges": [{"from": "s", "to": "r", "label": "结合"}, {"from": "r", "to": "m", "kind": "inhibits"},
                  {"from": "s", "to": "nowhere"}]}, ensure_ascii=False))
    assert diagram.count("<rect") >= 3 + 1 and "<polygon" in diagram  # boxes, a label, an arrow head
    assert "结合" in diagram and "细胞迁移" in diagram


def test_model_text_never_becomes_markup():
    evil = {"title": "<script>alert(1)</script>", "caption": "\" onmouseover=\"x",
            "series": [{"type": "line", "name": "<img src=x onerror=y>", "color": "red\" onload=\"z",
                        "points": [[0, "1e999"], [1, 2], [2, 3]]}],
            "notes": [{"x": 1, "y": 2, "text": "</svg><b>hi</b>"}]}
    html = figspec.render(json.dumps(evil))
    assert "<script" not in html and "<img" not in html and "<b>" not in html
    assert 'onload="z' not in html and 'onmouseover="x' not in html
    assert "&lt;script&gt;" in html
    # broken JSON shows what went wrong instead of breaking the answer
    bad = figspec.render('{"series": [ }')
    assert "pm-fig-bad" in bad and "这张图没画出来" in bad
    assert "pm-fig-bad" in figspec.render('{"series": []}')
    assert "pm-fig-bad" in figspec.render("[1, 2]")


def test_formulas_and_prices():
    assert mathlite.render(r"\frac{a}{b}") == '<span class="pm-math"><span class="pm-frac"><span><i>a</i></span><span><i>b</i></span></span></span>'
    assert "<sup>2</sup>" in mathlite.render("x^2") and "α" in mathlite.render(r"\alpha") and "≤" in mathlite.render(r"\leq")
    assert "<script" not in mathlite.render("<script>")
    slots: list = []
    out = mathlite.protect("costs $5 and $10; $x^2$ and \\(\\beta_1\\) and `$y$`\n$$Y = f(R)$$", slots)
    assert "costs $5 and $10" in out and "`$y$`" in out  # prices and code stay as they are
    assert len(slots) == 3 and "pm-math-display" in slots[2]


def test_jump_links_leave_figure_source_svg_and_other_markup_intact():
    spec = {"type": "diagram", "title": 'A "quoted" title [p.8]', "nodes": [{"id": "a", "text": "B [p.4]"}],
            "caption": "Diagram & sources [p.2–6]"}
    fig = figspec.render(json.dumps(spec))
    assert fig.startswith('<figure class="pm-fig"')
    prefix = ('<a href="/paper?q=[p.8]" title="> [p.9]">[p.1]</a>\n'
              '<pre><code>[p.5]</code></pre><img alt="[p.4]"><code>[p.6]</code><!-- [p.2] -->\n')
    tail = "<p>A &amp; B [p. 10-11] &lt;x&gt;\n<strong>[p.3]</strong> [p.10234]</p>"
    linked = chat.page_links(prefix + fig + tail)
    expected_fig = fig.replace('[p.2–6]</figcaption>',
                               '<a href="#" class="chat-page" data-page="2">p.2–6</a></figcaption>')
    assert linked == (prefix + expected_fig + '<p>A &amp; B <a href="#" class="chat-page" data-page="10">'
                      'p.10–11</a> &lt;x&gt;\n<strong><a href="#" class="chat-page" data-page="3">'
                      'p.3</a></strong> [p.10234]</p>')
    assert chat.page_links(linked) == linked


def test_answers_draw_figures_and_figures_can_be_kept_as_jots(config, registry):
    pipe, _ = make_pipeline(config, registry)
    config.ensure_dirs()
    c = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    tok = _token(c)
    chart = {**CHART, "caption": "图注 [p.2–6]"}
    answer = ("于是我们建立了：\n\n$$Y = f(R)$$\n\n```figure\n" + json.dumps(chart, ensure_ascii=False) + "\n```\n\n"
              "代码里的不画：\n\n```json\n{\"series\": []}\n```\n")
    store = chat.page_store(config.data_dir, "/fields")
    chat.append(store, {"role": "user", "content": "为什么结论相反？"})
    chat.append(store, {"role": "assistant", "content": answer, "model": "m"})
    msgs = c.get("/api/page-chat", params={"key": "/fields"}).json()["messages"]
    html = msgs[-1]["html"]
    assert '<figure class="pm-fig"' in html and "<svg" in html and "pm-math-display" in html
    assert '<pre><code>{"series": []}' in html and html.count("<svg") == 1  # ordinary code stays code
    spec = re.search(r'data-spec="([^"]+)"', html).group(1)
    import html as h
    assert json.loads(h.unescape(spec))["caption"] == chart["caption"]
    assert html.count('class="chat-page"') == 1
    assert 'data-page="2">p.2–6</a></figcaption>' in html
    r = c.post("/api/figure/jot", json={"csrf": tok, "spec": h.unescape(spec), "title": "学科", "path": "/fields"}).json()
    assert r["ok"]
    jot = notecards.get_jot(config.knowledge_dir, r["id"])
    assert "```figure" in jot["body"] and "来源：[学科](/fields)" in jot["body"]
    page = c.get("/notes").text
    assert "<svg" in page and "分子环境 A：促进迁移" in page
    assert not c.post("/api/figure/jot", json={"csrf": tok, "spec": "nope", "path": "/x"}).json()["ok"]
    # the model is told how to draw and to label made-up numbers
    assert "hypothetical" in figspec.GUIDE and figspec.GUIDE in chat.page_system(config, registry, "t", "/x", "text")
