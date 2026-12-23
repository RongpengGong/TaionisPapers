from datetime import date, timedelta

import httpx
import pytest

from papermap import tracking
from papermap.europe_pmc import EuropePMC
from papermap.metadata import MetadataClient, SourceUnavailable
from .test_tracking import setup
from .test_web import _token


def test_transport_errors_are_bounded_and_do_not_leak_secrets(registry, monkeypatch):
    sleeps = []
    monkeypatch.setattr("time.sleep", sleeps.append)
    calls = []

    def offline(req):
        calls.append(req)
        raise httpx.ConnectError("SSL: proxy with secret URL and query")

    md = MetadataClient(registry, transport=httpx.MockTransport(offline), min_interval_s=0, retries=1)
    src = tracking.PubMedSource(md)
    src.MIN_INTERVAL = 0
    with pytest.raises(SourceUnavailable, match="TLS") as exc:
        src.search("private", 4)
    assert len(calls) == 2 and sleeps == [1]
    assert "secret" not in str(exc.value) and "private" not in str(exc.value)
    for code in (403, 429):
        def limited(req):
            return httpx.Response(code, headers={"Retry-After": "7200"})
        md = MetadataClient(registry, transport=httpx.MockTransport(limited), min_interval_s=0)
        with pytest.raises(SourceUnavailable, match=str(code)):
            md._get_json("https://api.openalex.org/works", {"api_key": "private"}, cache=False)
        assert sleeps == [1]


def test_recover_malformed_response_but_never_count_it_as_zero(registry, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _: None)
    seq = [httpx.Response(200, text="gateway"), httpx.Response(200, json={"results": []}),
           httpx.Response(200, json={"error": "quota"})]
    md = MetadataClient(registry, transport=httpx.MockTransport(lambda req: seq.pop(0)), min_interval_s=0)
    src = tracking.OpenAlexSource(md)
    assert src._get("demo", True, 1) == []
    with pytest.raises(RuntimeError):
        src._get("demo", True, 1)


def test_partial_retry_does_not_repeat_other_sources_or_claim_success(config, registry, pdfs, monkeypatch):
    c, pipe, _, _, _, a, b = setup(config, registry, pdfs, monkeypatch)
    requests = []
    fetch = b.fetch

    def fail(*args):
        requests.append(1)
        raise SourceUnavailable("PubMed: TLS connection failed")

    monkeypatch.setattr(b, "fetch", fail)
    result = tracking.run(pipe)
    assert len(result["errors"]) > 1 and len(requests) == 1
    assert a.calls and not registry.one("SELECT 1 FROM track_cursors WHERE source='pubmed' AND last_success IS NOT NULL")
    stats = next(row for row in tracking.source_status(registry) if row["name"] == "pubmed")
    assert stats["failures"] == {"TLS 连接中断": stats["errs"]}
    html = c.get("/tracking").text
    assert "TLS" in html
    assert 'data-retry-source="pubmed"' in html and 'data-retry-source="europepmc"' in html
    assert c.post("/api/tracking/run", json={"retry_source": "europepmc"}).status_code == 403
    assert c.post("/api/tracking/run", json={"retry_source": "other", "csrf": _token(c)}).status_code == 400
    a_count = len(a.calls)
    attempts = []
    monkeypatch.setattr(EuropePMC, "fetch", lambda self, reg, w, *a: attempts.append(w["kind"]) or [])
    assert not tracking.run(pipe, retry_source="europepmc")["errors"]
    assert attempts and "cites" not in attempts
    assert registry.one("SELECT 1 FROM track_cursors WHERE source='pubmed' AND last_error IS NOT NULL")
    assert registry.one("SELECT 1 FROM track_cursors WHERE source='europepmc' AND last_success IS NOT NULL")
    old = (date.today() - timedelta(days=5)).isoformat()
    registry.execute("UPDATE track_cursors SET last_success=? WHERE source='pubmed'", (old,))
    tracking._state(registry, "last_run", old)
    monkeypatch.setattr(b, "fetch", fetch)
    assert not tracking.run(pipe, retry_source="pubmed")["errors"]
    assert b.calls and not registry.one("SELECT 1 FROM track_cursors WHERE source='pubmed' AND last_error IS NOT NULL")
    assert len(a.calls) == a_count and tracking._state(registry, "last_run") == old
    last = len(b.calls)
    tracking.run(pipe, retry_source="pubmed")
    assert len(b.calls) == last


def test_europe_pmc_scope_identity_and_separate_contact(registry, monkeypatch):
    source = EuropePMC(registry)
    seen = []

    def fake(url, params, cache):
        seen.append(params)
        assert not cache and url.startswith("https://www.ebi.ac.uk/")
        return {"hitCount": 2, "resultList": {"result": [
            {"source": "MED", "pmid": "456", "title": "<i>Spatial</i> data", "pmcid": "PMC123",
             "abstractText": "A &amp; B", "authorList": {"author": [{"fullName": "Jane Doe"}]}},
            {"source": "PPR", "pmid": "567", "title": "Preprint"}]}}

    monkeypatch.setattr(source.client, "_get_json", fake)
    try:
        records = source.fetch(registry, {"query": '"spatial" OR data'}, date(2026, 6, 1), 40)
        assert "SRC:MED AND FIRST_IDATE:[2026-06-01 TO " in seen[0]["query"]
        assert not ({"api_key", "email", "mailto"} & set(seen[0]))
        assert len(records) == 1 and records[0]["pmid"] == "456" and records[0]["title"] == "Spatial data"
        assert records[0]["oa_urls"] == ["pmc:PMC123"] and records[0]["abstract"] == "A & B"
        with pytest.raises(ValueError):
            source.fetch(registry, {"query": "name[MeSH]"}, date.today(), 1)
        assert len(seen) == 1
    finally:
        source.client.http.close()
