"""0.2.47: a few new papers a day, folding old low scores, the missing-PDF queue, wrapping up a read paper."""
import json
import shutil
from datetime import date, timedelta

from papermap import daily_picks, gaps, library, missing_pdfs, notecards, remote_web, tracking
from papermap.registry import now_iso

from .conftest import OWN_DOI
from .test_awaiting_pdf import candidate
from .test_reader import client
from .test_trial import setup
from .test_web import _token


def scored(registry, n, score, model=None, created=None):
    cid = candidate(registry, doi=f"10.1/{n}", title=f"Candidate {n}")
    registry.execute("UPDATE track_candidates SET score=?, model_score=?, model_reason=?, created_at=? WHERE id=?",
                     (score, model, f"why {n}" if model else None, created or now_iso(), cid))
    return cid


def test_daily_picks_stay_for_the_day_and_rest_afterwards(config, registry):
    gaps.ensure_schema(registry)
    best = [scored(registry, i, 10 + i) for i in range(5)]
    low = scored(registry, "low", 3)
    judged = scored(registry, "judged", 4, model=9.5)
    d = date(2026, 12, 17)
    first = daily_picks.today(config, registry, d)
    ids = [x["id"] for x in first["items"]]
    assert ids == [judged, best[4], best[3]] and first["items"][0]["why"] == "why judged"
    # decided ones leave, nothing takes their place today
    tracking.decide(registry, judged, "dismissed")
    again = daily_picks.today(config, registry, d)
    assert [x["id"] for x in again["items"]] == ids[1:] and again["total"] == 3
    # tomorrow: others; the ignored ones are still "new" and come back only after the rest
    nxt = [x["id"] for x in daily_picks.today(config, registry, d + timedelta(days=1))["items"]]
    assert nxt == [best[2], best[1], best[0]] and low not in nxt
    assert registry.one("SELECT status FROM track_candidates WHERE id=?", (best[4],))["status"] == "new"
    assert daily_picks.today(config, registry, d + timedelta(days=2)) is None  # nothing good enough: none
    later = [x["id"] for x in daily_picks.today(config, registry, d + timedelta(days=25))["items"]]
    assert best[4] in later
    config.raw["tracking"] = {"daily_picks": 0}
    assert daily_picks.today(config, registry, d) is None


def test_old_low_scores_are_folded_not_decided(config, registry, pdfs):
    c, *_ = client(config, registry, pdfs)
    old = (date.today() - timedelta(days=40)).isoformat() + "T00:00:00+00:00"
    stale, good = scored(registry, "stale", 3, created=old), scored(registry, "good", 3, model=8, created=old)
    fresh = scored(registry, "fresh", 3)
    assert tracking.folded_count(registry) == 1
    assert {x["id"] for x in tracking.candidates(registry, fold=True)} == {good, fresh}
    page = c.get("/tracking").text
    assert f'id="cand-{stale}"' not in page and f'id="cand-{fresh}"' in page and "收起了 1 篇" in page
    assert f'id="cand-{stale}"' in c.get("/tracking?all=1").text
    assert f'id="cand-{stale}"' in c.get(f"/tracking?candidate={stale}").text
    assert registry.one("SELECT status FROM track_candidates WHERE id=?", (stale,))["status"] == "new"
    home = c.get("/").text
    assert home.count('class="today"') == 1 and 'data-today="new"' in home  # one card, one tab per part
    assert 'id="daily_picks"' in home and f'data-pick="{good}"' in home


def waiting(registry, pipe, **kw):
    return tracking.await_pdf(pipe, candidate(registry, **kw), "trial")


def test_looking_for_free_copies_again(config, registry, pdfs, monkeypatch):
    c, pipe, comp = setup(config, registry, pdfs, monkeypatch)
    mine = waiting(registry, pipe, doi=OWN_DOI, pmid="11")
    wrong = waiting(registry, pipe, doi="10.1/wrong", title="Another study")
    none = waiting(registry, pipe, doi="10.3390/none", title="Nothing found")
    groups = missing_pdfs.queue(registry)
    assert [r["id"] for r in groups["free"]] == [none] and {r["id"] for r in groups["other"]} == {mine, wrong}
    html = c.get("/awaiting").text
    assert all(f'data-paper="{i}"' in html for i in (mine, wrong, none))
    assert 'href="/workbench"' in html and c.get("/workbench").status_code == 200  # independent entry
    assert 'class="coll coll-awaiting active" href="/awaiting"' in html and 'href="/awaiting"' in c.get("/").text

    monkeypatch.setattr(missing_pdfs, "_pubmed_urls", lambda p, rows: {"11": ["pmc:PMC1"]})
    monkeypatch.setattr(missing_pdfs, "_openalex_urls",
                        lambda p, doi: [] if "none" in doi else ["https://x/a.pdf"])
    monkeypatch.setattr(tracking, "expand_urls", lambda urls: urls)

    def download(url, folder, name, timeout=0):
        return shutil.copy(pdfs["paper"], folder / name) and folder / name
    monkeypatch.setattr(tracking, "_download", download)
    job = missing_pdfs.recheck(pipe)
    st = job.start(wait=True)
    assert st["checked"] == 3 and [f["paper_id"] for f in st["found"]] == [mine] and not st["running"]
    assert registry.get_paper(mine)["status"] == "done" and comp.calls == 1
    assert registry.get_paper(wrong)["status"] == "awaiting_pdf"  # a PDF with another DOI is left to the user
    assert not list((config.data_dir / "cache").glob("pdf-recheck-*"))
    assert json.loads(tracking._state(registry, missing_pdfs.STATE_KEY))["found"] == 1

    tok = _token(c)
    assert c.post(f"/api/awaiting/{wrong}/drop", json={"csrf": tok}).json()["ok"]
    assert registry.get_paper(wrong)["status"] == "ignored"
    assert registry.one("SELECT status FROM track_candidates WHERE paper_id=?", (wrong,))["status"] == "dismissed"
    assert not c.post(f"/api/awaiting/{mine}/drop", json={"csrf": tok}).json()["ok"]  # it has its PDF now
    assert remote_web.denied("/awaiting") and remote_web.denied("/api/awaiting/recheck")


def test_wrapping_up_a_read_paper(config, registry, pdfs):
    c, pipe, _ = client(config, registry, pdfs)
    pid = registry.paper_by_doi(OWN_DOI)["id"]
    registry.execute("UPDATE papers SET trial=1 WHERE id=?", (pid,))
    tok = _token(c)
    assert 'id="reader_finish" data-trial="1"' in c.get(f"/reader/{pid}").text
    r = c.post(f"/api/reader/{pid}/finish", json={"csrf": tok, "action": "read", "note": "方法可以照搬"}).json()
    assert r == {"ok": True, "noted": True}
    row = registry.get_paper(pid)
    assert row["read_status"] == "read" and row["read_at"] and row["trial"] == 1
    _, cards = notecards.load(library.notes_path(config.knowledge_dir, row["kb_path"]))
    assert [x["body"] for x in cards] == ["方法可以照搬"]
    assert 'id="reader_finish"' not in c.get(f"/reader/{pid}").text  # asked once
    assert c.post(f"/api/reader/{pid}/finish", json={"csrf": tok, "action": "keep"}).json()["ok"]
    assert registry.get_paper(pid)["trial"] == 0
    assert c.post(f"/api/reader/{pid}/finish", json={"csrf": tok, "action": "x"}).status_code == 422
