from datetime import date

import pytest
from fastapi.testclient import TestClient

from papermap import evidence, projects, remote_web, signals, tracking_translate
from papermap.web.app import create_app

from .test_pipeline import make_pipeline
from .test_web import _token

DAY = date(2026, 12, 18)


def seed(db):
    signals.ensure_schema(db)
    project = projects.create(db, "A")
    paper = db.create_paper(title="Project paper", status="done", openalex_id="W44")
    projects.link(db, project, "paper", paper)
    with db.transaction() as con:
        con.execute("""INSERT INTO track_watches(id,kind,label,ref,created_at)
            VALUES(1,'field','<b>Spatial sampling</b>','field-1','2026-01-01')""")
        for i, found, published, refs in (
            (1, "2026-12-18", "2026-12-11", '["W44"]'),
            (2, "2026-12-18", "2026-12-17", "[]"),
            (3, "2026-12-11", "2026-12-22", "[]"),
            (4, "2026-12-04", "2026-12", "[]"),
        ):
            con.execute("""INSERT INTO track_candidates(id,title,title_key,created_at,updated_at,pub_date,lib_refs_json)
                VALUES(?,?,?,?,'t',?,?)""", (i, f"Sample {i}", str(i), found + "T12:00:00+00:00", published, refs))
            for source in ("pubmed", "europepmc"):
                con.execute("INSERT INTO track_hits VALUES(?,1,?,?)", (i, source, found))
    return project, paper


def test_independent_windows_and_project_scoping(registry):
    db = registry
    pid, _ = seed(db)
    found = signals.brief(db, today=DAY)
    assert found["series"][-3:] == [1, 1, 2]
    assert found["total"] == 2 and found["prior"] == 1
    assert found["topics"][0]["now"] == 2
    assert found["candidates"][0]["id"] == 1
    published = signals.brief(db, today=DAY, clock="published", watch=1)
    assert published["total"] == published["prior"] == 1
    assert sum(published["series"]) == 2
    local = signals.brief(db, today=DAY, pid=pid)
    assert local["total"] == 1 and local["prior"] == 0
    assert [r["id"] for r in local["candidates"]] == [1]
    tok = local["candidates"][0]["token"]
    signals.mark(db, pid, tok, True)
    assert not signals.brief(db, pid=pid, today=DAY)["candidates"]
    assert signals.brief(db, pid=pid, today=DAY, include_read=True)["candidates"][0]["read"]
    assert not signals.brief(db, today=DAY)["candidates"][0]["read"]
    signals.mark(db, pid, tok, False)
    assert len(signals.brief(db, pid=pid, today=DAY)["candidates"]) == 1
    assert db.one("SELECT count(*) FROM track_candidates WHERE status='new'")[0] == 4


def test_alerts_are_not_decisions(registry):
    db = registry
    pid, paper = seed(db)
    qid = evidence.create_question(db, "Test")
    db.execute("UPDATE evidence_questions SET judgment='original',judgment_at='2025-01-01'")
    evidence.add_entry(db, qid, "", paper, 0, "test", [[0, 1, 2, 3]], "Example", "native", "opposes", "")
    db.execute("""INSERT INTO question_gaps(question_id,text,created_at) VALUES(?,'gap','2026')""", (qid,))
    db.execute("""INSERT INTO gap_hits(gap_id,paper_id,score,matched_json,passages_json,created_at)
        VALUES(1,?,1,'[]','[]','2026')""", (paper,))
    db.execute("""INSERT INTO version_checks(paper_id,item,ref_id,old_text,status,created_at)
        VALUES(?,'evidence',1,'Example','missing','2026')""", (paper,))
    assert signals.brief(db, today=DAY, pid=pid)["unread"] == 0
    projects.link(db, pid, "question", qid)
    alerts = signals.brief(db, today=DAY, pid=pid)["alerts"]
    assert {a["kind"] for a in alerts} == {"opposes", "version", "gap"}
    for alert in alerts:
        signals.mark(db, pid, alert["token"], True)
    assert signals.brief(db, today=DAY, pid=pid)["unread"] == 0
    assert db.one("SELECT status FROM gap_hits")[0] == "new"
    assert db.one("SELECT decided FROM version_checks")[0] is None
    assert db.one("SELECT judgment FROM evidence_questions")[0] == "original"


def test_invalid_or_remote_inputs(config, registry):
    pid, _ = seed(registry)
    for args in ({"days": 0}, {"pid": pid+1}, {"clock": "unknown"}, {"watch": -1}):
        with pytest.raises(ValueError):
            signals.brief(registry, **args)
    config.raw["tracking"] = {"translate": False}
    assert remote_web.denied("/tracking/brief") and remote_web.denied("/api/tracking/brief")
    pipe, _ = make_pipeline(config, registry)
    c = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    assert c.get("/tracking/brief?days=99").status_code == 400
    assert c.get("/tracking/brief").status_code == 200
    assert c.post("/api/tracking/brief", json={}).status_code == 403
    assert c.post("/api/tracking/brief", json={"csrf": _token(c), "seen": True, "token": "x"}).status_code == 400

def test_brief_and_tracking_share_translations_and_fallbacks(config, registry, monkeypatch):
    seed(registry)
    config.raw["translation"]["target_language"] = "zh"
    config.raw["tracking"] = {"translate": True}
    day = date.today().isoformat()
    registry.execute("UPDATE track_candidates SET created_at=? WHERE id<=2", (day,))
    registry.execute("UPDATE track_candidates SET status='dismissed' WHERE id>2")
    registry.execute("""UPDATE track_candidates SET abstract=?,title_tr=?,abstract_tr=?,tr_sig=? WHERE id=1""",
                     ("One & two", "字面 <i>译题</i>", "摘要译文", tracking_translate.signature("zh", "Sample 1", "One & two")))
    registry.execute("""UPDATE track_candidates SET title_tr='只有题目',tr_sig=? WHERE id=2""",
                     (tracking_translate.signature("zh", "Sample 2", ""),))
    calls = []
    monkeypatch.setattr(tracking_translate, "start", lambda p, ids=None: calls.append(ids))
    pipe, _ = make_pipeline(config, registry)
    c = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    for path in ("/tracking/brief", "/tracking?candidate=1"):
        page = c.get(path).text
        assert "字面 &lt;i&gt;译题&lt;/i&gt;" in page and "只有题目" in page and "摘要译文" in page
        assert 'class="tr-abs-orig"' in page and "One &amp; two" in page
        assert page.count('<details class="tr-abs">') == 1
        assert "candidate-translation.js" in page and "data-tr-pending" not in page
    assert not calls
    assert len(c.get("/api/tracking/translations?ids=1,2,9223372036854775808,²").json()["items"]) == 2

    # Never advertise a stale translation as being for a different source or language.
    registry.execute("UPDATE track_candidates SET abstract='Revised' WHERE id=1")
    page = c.get("/tracking/brief").text
    assert "Revised" in page and "摘要译文" not in page and "译题" not in page and "data-tr-pending" in page
    assert calls == [[1]]
    assert not c.get("/api/tracking/translations?ids=1").json()["items"]
    for enabled, target in [(False, "zh"), (True, "en")]:
        config.raw["tracking"]["translate"] = enabled
        config.raw["translation"]["target_language"] = target
        page = c.get("/tracking/brief").text
        assert "只有题目" not in page and "Revised" in page and "candidate-translation.js" not in page
    assert calls == [[1]]


def test_page_queue_is_scoped_during_bulk_translation(config, registry, monkeypatch):
    import threading
    import time

    seed(registry)
    config.raw["translation"].update(default="main", target_language="zh")
    config.raw["tracking"] = {"translate": True}
    pipe, _ = make_pipeline(config, registry)
    monkeypatch.setattr(tracking_translate, "WORKERS", 1)
    registry.execute("UPDATE track_candidates SET score=id")
    entered, release = threading.Event(), threading.Event()
    calls = []

    def translate(tr, lang, title, abstract):
        calls.append(title)
        if len(calls) == 1:
            entered.set()
            assert release.wait(5)
        return "译文" + title, ""

    monkeypatch.setattr(tracking_translate, "_translate_one", translate)
    assert tracking_translate.start(pipe)
    try:
        assert entered.wait(5)
        assert not tracking_translate.start(pipe, [1])
        assert not tracking_translate.start(pipe, [1, 4])
        registry.execute("UPDATE track_candidates SET status='dismissed' WHERE id=2")
    finally:
        release.set()
    deadline = time.monotonic() + 5
    while tracking_translate.running(registry):
        assert time.monotonic() < deadline
        time.sleep(.01)
    assert calls == ["Sample 4", "Sample 1", "Sample 3"]
    assert registry.one("SELECT count(*) FROM track_candidates WHERE title_tr != ''")[0] == 3


def test_priority_retry_only_visible_nonempty_sources(config, registry, monkeypatch):
    seed(registry)
    pipe, _ = make_pipeline(config, registry)
    config.raw["translation"].update(default="main", target_language="zh")
    config.raw["tracking"] = {"translate": True}
    calls = []
    monkeypatch.setattr(registry, "start_worker", lambda fn, name: fn() is None)

    def translate(tr, lang, title, abstract):
        calls.append(title)
        if title == "Sample 2":
            registry.execute("UPDATE track_candidates SET abstract='Later abstract' WHERE id=2")
        if title == "Sample 3":
            raise ValueError("unavailable")
        return "译题", ""

    monkeypatch.setattr(tracking_translate, "_translate_one", translate)
    c = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    path = "/api/tracking/translate"
    assert c.post(path, json={"ids": [1]}).status_code == 403
    tok = _token(c)
    for ids in (None, [], [True], [-1], [2**63], list(range(1, 27))):
        assert c.post(path, json={"csrf": tok, "ids": ids}).status_code == 400
    assert not calls
    assert c.post(path, json={"csrf": tok, "ids": [1, 1, 2, 3]}).json()["started"]
    assert sorted(calls) == ["Sample 1", "Sample 2", "Sample 3"]
    assert not tracking_translate.running(registry)
    assert set(c.get("/api/tracking/translations?ids=1,2,3,4").json()["items"]) == {"1"}
    assert registry.one("SELECT tr_error FROM track_candidates WHERE id=3")[0] == "unavailable"
    assert not registry.one("SELECT title_tr FROM track_candidates WHERE id=2")[0]
    assert not registry.one("SELECT title_tr FROM track_candidates WHERE id=4")[0]


def test_beyond_default_scan_page_translates_on_demand(config, registry, monkeypatch):
    seed(registry)
    config.raw["translation"].update(default="main", target_language="zh")
    config.raw["tracking"] = {"translate": True}
    pipe, _ = make_pipeline(config, registry)
    registry.execute("UPDATE track_candidates SET created_at=?,abstract='Summary' WHERE id=1", (date.today().isoformat(),))
    with registry.transaction() as con:
        con.executemany("""INSERT INTO track_candidates(title,title_key,score,created_at,updated_at)
            VALUES(?,?,99,'2001-01-01','t')""", [(f"Other {n}", f"k{n}") for n in range(940)])
    monkeypatch.setattr(registry, "start_worker", lambda fn, name: fn() is None)
    calls = []

    def translate(tr, lang, title, abstract):
        calls.append((title, abstract))
        return "中文标题", "中文摘要"

    monkeypatch.setattr(tracking_translate, "_translate_one", translate)
    page = signals.brief(registry, pid=1)["candidates"]
    assert not any(row["id"] == 1 for row in tracking_translate.pending(registry, "zh"))
    tracking_translate.for_page(pipe, page)
    tracking_translate.for_page(pipe, signals.brief(registry, pid=1)["candidates"])
    assert calls == [("Sample 1", "Summary")]
    assert tracking_translate.results(registry, [1], "zh")[1]["abstract"] == "中文摘要"
