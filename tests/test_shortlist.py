"""Short reading groups use existing lens judgments and reversible, library-wide read marks."""
import re
from unittest.mock import Mock

from papermap import daily_picks, projects, screening, signals, tracking, tracking_translate
from papermap.registry import now_iso

from .test_awaiting_pdf import candidate
from .test_reader import client
from .test_web import _token


def _seed(config, db):
    config.raw["tracking"] = {"screen": {"enabled": True, "auto": False}, "translate": False}
    signals.ensure_schema(db)
    for name in ("Lens A", "Lens B"):
        screening.save_lens(db, {"name": name, "kind": "custom", "description": "Reproducibility"})
    a, b = screening.lenses(db, config)
    ids = [candidate(db, title=f"Experiment number {i}", pmid=str(100 + i) if i % 2 else None)
           for i in range(13)]

    def rate(index, view, score, *, sig=None, reason=""):
        db.execute("INSERT INTO track_lens_scores VALUES(?,?,?,?,?,?,?)",
                   (view["id"], ids[index], score, reason or f'{view["name"]} explains {index}',
                    "", sig or view["sig"], now_iso()))

    for i, rating in enumerate([8, 8, 8, 7, 7, 7, 6, 5]):
        rate(i, a, rating)
    rate(0, b, 9)
    rate(1, b, 8)
    rate(8, a, 10, sig="out-of-date")
    rate(9, b, 10, reason="  ")
    rate(10, b, 11)
    rate(11, a, 10)
    db.execute("UPDATE track_candidates SET status='later' WHERE id=?", (ids[11],))
    db.execute("UPDATE track_candidates SET pub_date='2026-03-01' WHERE id=?", (ids[1],))
    db.execute("INSERT INTO track_watches(id,kind,ref,label,auto,created_at) VALUES(96,'field','x','test',0,?)",
               (now_iso(),))
    db.execute("INSERT INTO track_hits VALUES(?,96,'europepmc',?)", (ids[3], now_iso()))
    return a, b, ids


def test_shortlist_pages_filter_before_ranking_and_never_rescore(config, registry):
    a, b, ids = _seed(config, registry)
    first, more = screening.shortlist(registry, [a, b])
    assert more and len(first) == screening.SHORTLIST_SIZE == 5
    assert [i["id"] for i in first] == [ids[i] for i in (0, 1, 2, 5, 4)]
    assert first[0]["ai"]["reason"] == "Lens B explains 0"
    assert first[1]["ai_lens"] == "Lens A"  # deterministic tie, not a second copy
    last, more = screening.shortlist(registry, [a, b], offset=5)
    assert not more and [i["id"] for i in last] == [ids[3], ids[6]]
    for args, expected in (({"origin":"europepmc"}, [3]), ({"origin":"pmid"}, [1, 5, 3]),
                           ({"minimum":8}, [1, 2, 0])):
        items, more = screening.shortlist(registry, [a], **args)
        assert not more and [i["id"] for i in items] == [ids[j] for j in expected]
    assert not screening.shortlist(registry, [{**a, "broken":True}])[0]
    screening.save_lens(registry, {"kind":"custom", "description":"Changed", "name":"New topic"}, a["id"])
    assert screening.shortlist(registry, screening.lenses(registry, config)[:1]) == ([], False)
    assert tracking.counts(registry) == {"new":12, "later":1}


def test_read_marks_do_not_dismiss_or_cross_projects_or_recycled_ids(config, registry):
    a, b, ids = _seed(config, registry)
    project = projects.create(registry, "Demo")
    row = screening.shortlist(registry, [a,b])[0][0]
    assert row["id"] == ids[0] and not row["read"]
    signals.mark(registry, project, row["token"], True)
    assert not signals.read_candidates(registry)
    signals.mark(registry, 0, row["token"], True)
    assert signals.read_candidates(registry) == {ids[0]}
    assert ids[0] not in [r["id"] for r in screening.shortlist(registry, [a,b])[0]]
    assert screening.shortlist(registry, [a,b], include_read=True)[0][0]["read"]
    assert tracking.counts(registry) == {"new":12, "later":1}
    signals.mark(registry, 0, row["token"], False)
    assert not signals.read_candidates(registry)
    signals.mark(registry, 0, row["token"], True)
    registry.execute("UPDATE track_candidates SET created_at='2032-01-01' WHERE id=?", (ids[0],))
    assert not signals.read_candidates(registry)


def test_home_respects_reads_daily_limit_and_current_lens(config, registry):
    a, b, ids = _seed(config, registry)
    home = daily_picks.today(config, registry)
    assert home["total"] == 3
    assert {i["id"] for i in home["items"]} == set(ids[:3])
    assert home["items"][0]["why"] == "Lens B explains 0"
    row = screening.shortlist(registry, [a,b])[0][0]
    signals.mark(registry, 0, row["token"], True)
    remaining = daily_picks.today(config, registry)["items"]
    assert {i["id"] for i in remaining} == set(ids[1:3])
    screening.save_lens(registry, {"kind":"custom", "description":"Changed", "name":"New topic"}, a["id"])
    choice = {i["id"]: i for i in daily_picks.today(config, registry)["items"]}
    assert not choice[ids[2]]["why"] and choice[ids[1]]["why"] == "Lens B explains 1"


def test_desktop_shortlist_preserves_status_source_and_bookmark_navigation(config, registry, pdfs, monkeypatch):
    c, pipe, comp = client(config, registry, pdfs)
    a, b, ids = _seed(config, registry)
    no_call = Mock(side_effect=AssertionError("reading scores must not start a batch"))
    monkeypatch.setattr(screening, "start", no_call)
    monkeypatch.setattr(screening, "estimate", no_call)
    monkeypatch.setattr(tracking_translate, "start", no_call)
    default = c.get("/tracking").text
    assert 'data-focus="1"' in default and default.count('class="tr-card"') == 5
    assert "Lens B explains 0" in default and "Lens A explains 0" not in default
    assert "data-next-candidates" in default and "&amp;offset=5" in default
    current = c.get(f'/tracking?lens={a["id"]}').text
    assert 'data-focus="1"' in current and "Lens A explains 0" in current
    assert 'data-focus="0"' in c.get(f'/tracking?lens={a["id"]}&min=6').text
    assert 'data-focus="0"' in c.get("/tracking?status=new").text
    assert 'data-focus="0"' in c.get("/tracking?origin=pmid").text
    assert 'data-focus="0"' in c.get("/tracking?status=later&focus=1").text
    target = c.get(f"/tracking?candidate={ids[11]}&focus=1").text
    assert 'data-status="later"' in target and f'id="cand-{ids[11]}"' in target
    assert 'data-focus="0"' in target
    token = re.search(r'data-tr-mark="([^"]+)"', default)[1]
    mark = {"project":0, "token":token, "seen":True}
    assert c.post("/api/tracking/brief", json=mark).status_code == 403
    mark["csrf"] = _token(c)
    assert c.post("/api/tracking/brief", json=mark).json()["ok"]
    assert f'id="cand-{ids[0]}"' not in c.get("/tracking").text
    assert "标为未读" in c.get("/tracking?focus=1&read=1").text
    assert c.post("/api/tracking/brief", json={**mark, "seen":False}).json()["ok"]
    assert f'id="cand-{ids[0]}"' in c.get("/tracking").text
    config.raw["tracking"]["screen"]["enabled"] = False
    assert 'data-focus="0"' in c.get("/tracking").text
    assert 'data-focus="1"' in c.get("/tracking?focus=1").text
    no_call.assert_not_called()
