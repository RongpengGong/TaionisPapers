"""Selection isolation, page attribution, source verification and desktop restoration."""
import json
import re
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from papermap import evidence, native_core, ocr, reading_workspace, remote_web, search, study, study_qa
from papermap.llm import BudgetExceeded
from papermap.web.app import create_app

from .conftest import CARD, make_pdf
from .test_pipeline import make_pipeline

ONE = "The treatment arm has twenty participants."
TWO = "The treatment arm has thirty participants."


def insert(cfg, reg, label, content, indexed):
    pid = reg.create_paper(title=label, status="done", card_json=json.dumps(CARD), year=2025)
    pdf = make_pdf(cfg.data_dir / f"study-{pid}.pdf", content)
    st = pdf.stat()
    reg.upsert_file(evidence.document_revision(pdf), str(pdf), st.st_size, st.st_mtime, pid)
    if indexed:
        search.index_paper(cfg.knowledge_dir, reg, pid, pdf)
    return pid, pdf


@pytest.fixture
def group(config, registry, monkeypatch):
    monkeypatch.setattr(config, "model_ready", lambda: True)
    a, left = insert(config, registry, "Left </script><b>!", ["Introductory remarks.", ONE, "Last page."], True)
    b, right = insert(config, registry, "Right", [TWO], False)
    c, _ = insert(config, registry, "Private document", ["Private detail never used in study."], True)
    missing = registry.create_paper(title="No file", status="done")
    removed = registry.create_paper(title="Deleted", status="ignored")
    pipe, fake = make_pipeline(config, registry)
    client = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    page = client.get(f"/study?ids={a},{b},{a},{missing},{removed}")
    assert page.status_code == 200 and "Private detail" not in page.text and "Left </script>" not in page.text
    data = json.loads(re.search('id="study-data" type="application/json">(.*?)</script>', page.text).group(1))
    ids = [row["id"] for row in data["papers"]]
    assert ids == [a, b, missing]
    body = {"csrf": re.search('data-csrf="([^"]+)"', page.text).group(1),
            "ids": ids, "keys": {str(row["id"]): row["key"] for row in data["papers"]}}

    def post(path, **kw):
        return client.post("/api/study/" + path, json={**body, **kw})
    return SimpleNamespace(post=post, client=client, a=a, b=b, c=c, missing=missing, removed=removed,
                           left=left, right=right, fake=fake, pipe=pipe, body=body)


def frames(response):
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    assert response.headers["cache-control"] == "no-store"
    return [json.loads(line) for line in response.iter_lines()]


def test_search_locate_and_revision(group, registry):
    g = group
    data = frames(g.post("search", q='"treatment arm" twenty'))
    assert data[-1] == {"done": True} and data[-2]["status"] == "missing"
    assert [f["id"] for f in data if f.get("hits")] == [g.a]
    assert [hit["page"] for row in data for hit in row.get("hits", [])] == [1]
    row = next(f for f in data if f.get("hits"))
    params = dict(ids=[g.a], keys={str(g.a): g.body["keys"][str(g.a)]}, revision=row["revision"], page=1, quote=ONE)
    result = g.post("locate", **params).json()
    assert result["rects"] and result["page"] == 1 and result["source"] == "pdf"
    match = g.post("locate", **params, q="participants").json()
    assert len(match["rects"]) == 1 and match["rects"][0][0] > result["rects"][0][0]
    assert not g.post("locate", **{**params, "quote": TWO}).json()["rects"]
    assert g.post("locate", **{**params, "page": 99}).status_code == 400
    assert g.post("locate", **{**params, "revision": "wrong"}).status_code == 409
    assert not g.fake.calls
    g.left.write_bytes(g.right.read_bytes())
    assert g.post("locate", **params).status_code == 409
    assert g.post("ask", question="participants").status_code == 409 and not g.fake.calls


def test_reuse_legacy_pages_and_limit_pdf_fallback(group, registry, monkeypatch):
    g = group
    # The bulk of a 0.7 library may still have pre-search_pages signatures.
    with registry.transaction() as con:
        con.execute("DELETE FROM search_pages WHERE paper_id=?", (g.a,))
    paths, direct = [], study._direct

    def counted(path, *args):
        paths.append(path)
        return direct(path, *args)

    monkeypatch.setattr(study, "_direct", counted)
    for _ in range(2):
        data = frames(g.post("search", q="treatment"))
        assert [f["id"] for f in data if f.get("hits")] == [g.a, g.b]
    assert paths == [g.right]
    cache = ocr.cache_for(g.right, registry.db_path.parent)
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "0.json").write_text(json.dumps([[10, 10, 100, 25, "Replacement OCR paragraph", "0"]]))
    frames(g.post("search", q="OCR"))
    assert paths == [g.right, g.right]


def test_ids_scope_csrf_and_desktop(group):
    g = group
    headers = {remote_web.HEADER: remote_web.SECRET}
    assert g.client.get("/study?ids=1", headers=headers).status_code == 403
    assert g.client.post("/api/study/ask", headers=headers, json=g.body).status_code == 403
    assert g.client.get("/study?ids=1,../../home").status_code == 400
    assert g.client.get("/study").status_code == 200
    for invalid in [True, "1,2", [], [False], [0], [1.1], [1, {}], [10**23], list(range(1, 34))]:
        assert g.post("search", q="value", ids=invalid).status_code == 400
    assert g.post("workspace", state={}).status_code == 403
    for name in ("search", "locate", "compare", "ask"):
        assert g.post(name, csrf="无效").status_code == 403
        assert g.post(name, keys={}).status_code == 409
    for value in [False, {}, "", "x"*257, " ".join(map(str, range(17)))]:
        assert g.post("search", q=value).status_code == 400
    assert not g.fake.calls


def test_compare_anchored_opposites_only(group, registry):
    g = group

    def save(pid, question, stance, quote, pdf):
        return evidence.add_entry(registry, 0, question, pid, 0, evidence.document_revision(pdf),
                                  [[50, 50, 100, 62]], quote, "native", stance, "", dimension="methods")

    saved = save(g.a, "Different results?", "supports", ONE, g.left)
    save(g.b, "Another question", "opposes", TWO, g.right)
    assert not g.post("compare").json()["conflicts"]
    save(g.b, "Different results?", "opposes", TWO, g.right)
    comparison = g.post("compare").json()
    assert comparison["conflicts"] == [saved["question_id"]]
    assert comparison["papers"][0]["card"]["size"] == "n=12"
    assert comparison["papers"][0]["card"]["analysis_unit"] == []
    assert comparison["papers"][0]["entries"][0]["quote"] == ONE
    assert not g.fake.calls


def test_ask_verified_pages_balanced_sources_and_no_paths(group):
    g = group
    refs = [{"id": "S1", "quote": ONE}, {"id": "S3", "quote": TWO}]
    g.fake.outputs = [json.dumps({"claims": [{"kind": "shared", "text": "Participants.", "refs": refs}]})]
    response = g.post("ask", question="How many participants?", keywords="participants")
    assert response.status_code == 200 and g.fake.calls == 1
    data = response.json()
    assert data["sent"] and data["coverage"][-1]["status"] == "missing"
    assert [(ref["id"], ref["page"], ref["quote"]) for ref in data["claims"][0]["refs"]] == [
        (g.a, 1, ONE), (g.b, 0, TWO)]
    text = g.fake.last_messages[1]["content"]
    assert str(g.left) not in text and "Private" not in text and "revision" not in text
    assert "No file" not in text and "Finding two" not in text
    assert sum(len(s["passage"]) for s in json.loads(text)["passages"]) <= study_qa.CONTEXT_CHARS


def test_bad_answer_cannot_supply_pages_or_unsupported_quotes(group):
    g = group
    for ref in ({"id": "S1", "quote": ONE, "page": 0}, {"id": "S1", "quote": TWO}):
        g.fake.outputs.append(json.dumps({"claims": [{"kind": "finding", "text": "wrong", "refs": [ref]}]}))
    response = g.post("ask", question="Compare", keywords="participants")
    assert response.status_code == 422 and g.fake.calls == 2 and "wrong" not in response.text
    refs = [{"id": "S1", "quote": ONE}, {"id": "S2", "quote": ONE}]
    sources = {i: {"revision": "same", "passage": ONE} for i in ("S1", "S2")}
    for bad in [None, {"claims": "test"}, {"claims": [1]}, {"claims": [{"kind": "conflict", "text": "X", "refs": refs}]},
                {"claims": [{"kind": "limit", "text": "X", "refs": [{"id": "S9", "quote": ONE}]}]}]:
        assert study_qa.validate(bad, sources)


def test_missing_budget_and_changed_during_answer(group, registry, monkeypatch):
    g = group
    r = g.post("ask", ids=[g.missing], keys={str(g.missing): ""}, question="test")
    assert not r.json()["sent"] and not g.fake.calls

    def error(*args, **kwargs):
        raise BudgetExceeded("private provider details")

    monkeypatch.setattr(g.pipe.llm, "chat_json", error)
    r = g.post("ask", question="test")
    assert r.status_code == 402 and "private" not in r.text

    def change(*args, **kwargs):
        registry.update_paper(g.b, status="ignored")
        return SimpleNamespace(data={"claims": []}, cost_usd=0)

    monkeypatch.setattr(g.pipe.llm, "chat_json", change)
    assert g.post("ask", question="test").status_code == 409


def test_desktop_snapshot_filtered_and_survives_port_change(group, config, registry):
    g = group
    g.client.app.state.desktop_quit = lambda: None
    pos = {"revision": evidence.document_revision(g.left), "page": 1, "offset": .12, "zoom": 1.65, "at": 500}
    state = {"mode": "study", "left": str(g.a), "right": str(g.b), "ratio": 37, "drawer": "search",
             "group": [{"id": g.a, "reading": pos}, {"id": g.b}, {"id": g.removed}],
             "tabs": [{"id": g.a, "title": "private name", "tab": "notes", "file": "1"*24, "reading": pos}],
             "question": "private question", "url": "https://example.test"}
    assert g.post("workspace", state=state).json()["ok"]
    path = config.data_dir / "reading-workspace.json"
    assert "private" not in path.read_text() and "example.test" not in path.read_text()
    url, loaded = reading_workspace.restore(config, registry)
    assert url == f"/study?resume=1&ids={g.a},{g.b}"
    assert loaded["group"][0]["reading"] == pos and loaded["ratio"] == 37
    g.client.app.state.reading_resume = loaded
    assert '"zoom": 1.65' in g.client.get(url).text
    assert g.post("workspace", state={**state, "mode": "library", "current": "999"}).status_code == 200
    url, loaded = reading_workspace.restore(config, registry)
    assert url == f"/?resume=1&id={g.a}" and loaded["tabs"][0]["tab"] == "notes"
    registry.update_paper(g.a, status="ignored")
    assert reading_workspace.restore(config, registry) == ("/", None)
    for value in ["{", "[]", '{"mode":"study","group":[true]}', "x"*65537]:
        path.write_text(value)
        assert reading_workspace.restore(config, registry) == ("/", None)


def test_native_ranking_and_parity(monkeypatch):
    core = native_core.engine()
    pages = ["", "protein " * 2048, "coverage Protein 研究", "İ" * 100 + "ß here CD8 " + "论" * 1600,
             "研究 protein " * 512, "CD8 + 细胞 CD8"] * 9
    for require in (True, False):
        for terms in (["protein", "研究"], ["CD8"], ["İ", "ß"], ["细胞"], []):
            value = study._python_pages(terms, pages, require, 220)
            if core:
                assert core.study_pages(terms, pages, require, 220) == value
            monkeypatch.setenv("PAPERMAP_DISABLE_NATIVE", "1")
            assert study.match(terms, pages, require, 220) == value
    scored = study.match(["protein", "研究"], pages, False, 180)
    assert scored[1][1] > scored[0][1]
    assert "sample" in study_qa.terms("比较两组的样本和结果", "")
