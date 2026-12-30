"""Compressed answer cache, giving space back to the disk, and the notice about sources that stay offline."""
import json
import sqlite3
import time
from datetime import date, timedelta

import pytest

from papermap import backup, tracking
from papermap.metadata import OK_TTL, SourceUnavailable
from papermap.registry import Registry

from .test_tracking import setup

BIG = {"results": [{"title": "Fibroblast niche 成纤维细胞", "n": i} for i in range(4000)]}


def _legacy(reg, url, body, age_days=0, status=200):
    reg.execute("INSERT INTO http_cache(url, status, body, fetched_at) VALUES (?,?,?,?)",
                (url, status, json.dumps(body) if body is not None else None, time.time() - age_days * 86400))


def test_cache_is_compressed_and_old_answers_stay_readable(registry):
    registry.cache_put("https://x/new", 200, BIG)
    registry.cache_put("https://x/missing", 404, None)
    assert registry.cache_get("https://x/new", 60) == (200, BIG)
    assert registry.cache_get("https://x/missing", 60) == (404, None)
    size = registry.one("SELECT length(body) AS n FROM http_cache_z WHERE url='https://x/new'")["n"]
    assert size * 5 < len(json.dumps(BIG))

    _legacy(registry, "https://x/old", BIG, 10)
    _legacy(registry, "https://x/none", None, 10, 404)
    _legacy(registry, "https://x/expired", BIG, 200)
    assert registry.cache_get("https://x/old", OK_TTL) == (200, BIG)  # before the upgrade ran
    assert registry.cache_maintain(OK_TTL) == {"expired": 1, "packed": 2}
    assert not registry.one("SELECT 1 FROM http_cache")
    assert registry.cache_get("https://x/old", OK_TTL) == (200, BIG)
    assert registry.cache_get("https://x/old", 5 * 86400) is None  # compressing does not make it look newer
    assert registry.cache_get("https://x/none", OK_TTL) == (404, None)
    assert registry.cache_get("https://x/expired", 10 ** 9) is None
    assert registry.cache_maintain(OK_TTL) == {"expired": 0, "packed": 0}


def test_a_newer_answer_wins_over_the_plain_one(registry):
    _legacy(registry, "https://x/a", {"v": 1}, 5)
    registry.execute("INSERT INTO http_cache_z SELECT url, status, NULL, ? FROM http_cache", (time.time(),))
    registry.cache_maintain(OK_TTL)
    assert registry.cache_get("https://x/a", 60) == (200, None)
    _legacy(registry, "https://x/b", {"v": 1}, 5)
    registry.cache_put("https://x/b", 200, {"v": 2})
    assert registry.cache_get("https://x/b", 60) == (200, {"v": 2})
    assert not registry.one("SELECT 1 FROM http_cache")


def test_space_goes_back_to_the_disk_and_search_still_works(config, tmp_path):
    path = tmp_path / "library.db"
    reg = Registry(path)
    try:
        from papermap import search

        search.ensure_schema(reg)
        for i in range(30):
            reg.execute("INSERT INTO search_index(paper_id, kind, page, label, body) VALUES (?,?,?,?,?)",
                        (i, "card", 0, "", f"fibroblast niche number{i:03d}"))
        reg.execute("DELETE FROM search_index WHERE paper_id < 10")
        find = "SELECT rowid AS rid, paper_id FROM search_index WHERE search_index MATCH 'niche' ORDER BY rowid"
        before = [tuple(r) for r in reg.query(find)]
        for i in range(12):
            _legacy(reg, f"https://x/{i}", BIG, 1)
        reg.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        full = path.stat().st_size
        assert reg.reclaim_space() == 0  # small amounts are simply reused
        reg.cache_maintain(OK_TTL)
        with reg.transaction():
            assert reg.reclaim_space(min_bytes=1) == 0
        assert reg.reclaim_space(min_bytes=1) > 0
        assert path.stat().st_size * 2 < full
        assert before and [tuple(r) for r in reg.query(find)] == before
        assert reg.cache_get("https://x/3", OK_TTL) == (200, BIG)
        assert reg.one("PRAGMA integrity_check")[0] == "ok"
        backup.tidy_cache(reg)  # nothing left to do
    finally:
        reg.close()
    with sqlite3.connect(path) as con:
        assert con.execute("SELECT count(*) FROM http_cache_z").fetchone()[0] == 12


@pytest.fixture
def offline(config, registry, pdfs, monkeypatch):
    c, pipe, _, _, _, a, b = setup(config, registry, pdfs, monkeypatch)
    tracking.run(pipe)

    def fail(*args):
        raise SourceUnavailable("PubMed: TLS connection failed")

    monkeypatch.setattr(b, "fetch", fail)
    return c, pipe


def _last_success(registry, source, days):
    registry.execute("UPDATE track_cursors SET last_success=? WHERE source=?",
                     ((date.today() - timedelta(days=days)).isoformat(), source))


def test_a_source_offline_for_days_is_announced_once(registry, offline):
    c, pipe = offline
    assert tracking.outages(registry) == [] and "data-outage" not in c.get("/tracking").text
    _last_success(registry, "pubmed", 2)
    tracking.run(pipe)
    assert tracking.outages(registry) == []  # a short interruption is not worth a notice
    _last_success(registry, "pubmed", 10)
    tracking.run(pipe)
    [o] = tracking.outages(registry)
    since = (date.today() - timedelta(days=10)).isoformat()
    assert 9 <= o["days"] <= 11 and o["since"] == since and o["covered"] == ""
    html = c.get("/tracking").text
    assert html.count("data-outage=") == 1 and "PubMed 已连续" in html and "TLS 连接中断" in html
    assert since in html and "可能缺少" in html

    # days with the app closed after the last attempt do not count
    registry.execute("UPDATE track_cursors SET last_run_at=? WHERE source='pubmed'", (since + "T09:00:00+00:00",))
    assert tracking.outages(registry) == []


def test_notice_says_when_europe_pmc_filled_the_gap(registry, offline, monkeypatch):
    from papermap.europe_pmc import EuropePMC

    c, pipe = offline
    _last_success(registry, "pubmed", 10)
    tracking.run(pipe)
    monkeypatch.setattr(EuropePMC, "fetch", lambda *a: [])
    tracking.run(pipe, retry_source="europepmc")
    [o] = tracking.outages(registry)
    assert o["covered"] == date.today().isoformat()
    html = c.get("/tracking").text
    assert "Europe PMC 已替它补查到" in html and "可能缺少" not in html
