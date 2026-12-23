"""Network and recovery tests use fixtures only. No live subscriptions or requests."""
from __future__ import annotations

import socket
import ssl
import threading
import time
from datetime import date, timedelta

import httpx
import pytest

from papermap import cli, metadata, remote_web, source_health, tracking
from papermap import tracking_recovery as recovery
from papermap.europe_pmc import EuropePMC
from papermap.metadata import MetadataClient, SourceUnavailable

from .test_pipeline import make_pipeline
from .test_tracking import PUBMED_XML, StubSource, rec
from .test_web import _token, client


def test_system_proxy_refresh_without_replacing_custom_transports(registry, monkeypatch):
    proxy = ["old"]
    monkeypatch.setattr(metadata, "_proxy_snapshot", lambda: proxy[0])
    monkeypatch.setattr(time, "sleep", lambda _: None)
    calls = []

    def get(client, url, **kwargs):
        calls.append(client)
        if len(calls) == 1:
            raise httpx.ConnectError("SSL: UNEXPECTED_EOF_WHILE_READING")
        return httpx.Response(200, json={"esearchresult": {"idlist": []}})

    monkeypatch.setattr(httpx.Client, "get", get)
    md = MetadataClient(registry)
    src = tracking.PubMedSource(md)
    assert src.search("gene", 3) == []
    assert calls[0] is md.http and calls[1] is not md.http and calls[1].is_closed
    assert not md.http.is_closed
    proxy[0] = "changed"
    assert src.search("gene", 3) == []
    assert calls[2] is not md.http and calls[2].is_closed
    md.http.close()


@pytest.mark.parametrize(("cause", "category", "requests", "temporary"), [
    (ssl.SSLEOFError("closed"), "tls", 2, True),
    (ssl.SSLCertVerificationError("untrusted"), "cert", 1, False),
    (socket.gaierror("not found"), "dns", 2, True),
])
def test_failure_categories_and_retry_ceiling(registry, monkeypatch, cause, category, requests, temporary):
    monkeypatch.setattr(time, "sleep", lambda _: None)
    seen = []

    def fail(request):
        seen.append(1)
        try:
            raise OSError("wrapper") from cause
        except OSError as err:
            raise httpx.ConnectError("SECRET search term") from err

    md = MetadataClient(registry, transport=httpx.MockTransport(fail))
    with pytest.raises(SourceUnavailable) as err:
        tracking.PubMedSource(md).search("SECRET private term", 2)
    assert len(seen) == requests and err.value.temporary is temporary
    assert "SECRET" not in str(err.value)
    assert tracking._safe_failure(err.value) == category


def test_no_redirect_of_search_terms_to_other_hosts(registry):
    hosts = []

    def redirect(request):
        hosts.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://external.invalid/redirect"})

    md = MetadataClient(registry, transport=httpx.MockTransport(redirect))
    with pytest.raises(SourceUnavailable, match="redirect"):
        tracking.PubMedSource(md).search("private", 2)
    with pytest.raises(SourceUnavailable, match="redirect"):
        EuropePMC(registry, client=md).fetch(registry, {"query": "private"}, date.today(), 2)
    assert hosts == ["eutils.ncbi.nlm.nih.gov", "www.ebi.ac.uk"]


@pytest.mark.parametrize("data", [
    {"count": "4", "idlist": []}, {"idlist": ["not a PMID"]}, {"idlist": [], "ERROR": "invalid"},
    {"idlist": ["41000001", "41000002", "41000003"]},
])
def test_missing_or_unexpected_pubmed_records_fail_safely(registry, data):
    def handle(req):
        if "esearch" in req.url.path:
            return httpx.Response(200, json={"esearchresult": data})
        return httpx.Response(200, text=PUBMED_XML)
    src = tracking.PubMedSource(MetadataClient(registry, transport=httpx.MockTransport(handle)))
    src.MIN_INTERVAL = 0
    with pytest.raises(RuntimeError, match="PubMed"):
        src.search("cell", 5)


def test_source_checks_are_fixed_read_only_and_desktop_only(config, registry, monkeypatch):
    c = client(config, registry)
    csrf = _token(c)
    remote = {remote_web.HEADER: remote_web.SECRET}
    for path in ("/api/tracking/recovery", "/api/tracking/connection"):
        assert remote_web.denied(path)
        assert c.post(path, json={}).status_code == 403
        assert c.post(path, json={"csrf": csrf}, headers=remote).status_code == 403
    assert c.get("/api/tracking/recovery", headers=remote).status_code == 403
    assert not c.get("/api/tracking/recovery").json()["automatic"]
    for enabled in (1, "true", None):
        assert c.post("/api/tracking/recovery", json={"csrf": csrf, "enabled": enabled}).status_code == 400
    assert c.post("/api/tracking/recovery", json={"csrf": csrf, "enabled": True}).json()["automatic"]
    assert recovery.automatic(registry)
    assert c.post("/api/tracking/recovery", json={"csrf": csrf, "enabled": False}).json()["automatic"] is False
    path = "/api/tracking/connection"
    for extra in ({"source": "other"}, {"source": "pubmed", "url": "https://example.test"}, {"source": []}):
        assert c.post(path, json={"csrf": csrf, **extra}).status_code == 400

    def fake(source, md):
        assert source == "pubmed" and not md.email and not md.openalex_key and md.registry is None
        raise SourceUnavailable("SSL error: SECRET private-url")

    monkeypatch.setattr(source_health, "_verify", fake)
    monkeypatch.setattr(source_health, "_last", {})
    body = {"csrf": csrf, "source": "pubmed"}
    resp = c.post(path, json=body)
    assert resp.json()["reason"] == "tls" and "SECRET" not in resp.text
    assert resp.headers["cache-control"] == "no-store"
    assert c.post(path, json=body).json()["reason"] == "busy"
    assert not registry.query("SELECT * FROM track_cursors")
    assert not registry.query("SELECT * FROM llm_calls")


def test_public_probes_validate_returned_content_without_opening_a_library(monkeypatch, capsys):
    urls = []

    def route(req):
        urls.append(req.url)
        assert not {"api_key", "email", "mailto"} & set(req.url.params)
        if "esearch" in req.url.path:
            return httpx.Response(200, json={"esearchresult": {"idlist": ["31452104"]}})
        if "efetch" in req.url.path:
            return httpx.Response(200, text=PUBMED_XML.replace("41000001", "31452104").replace("41000002", "31452104"))
        if "ebi.ac.uk" in req.url.host:
            return httpx.Response(200, json={"hitCount": 1, "resultList": {"result": [
                {"source": "MED", "pmid": "456", "title": "Sample"}]}})
        if "openalex" in req.url.host:
            return httpx.Response(200, json={"results": [{"id": "W1", "display_name": "Test"}]})
        assert req.url.host == "api.biorxiv.org"
        return httpx.Response(200, json={"collection": [{"doi": "10.1000/test", "title": "Example"}]})

    monkeypatch.setattr(source_health, "_last", {})
    monkeypatch.setattr(source_health, "MetadataClient", lambda *a, **k: MetadataClient(
        *a, **k, transport=httpx.MockTransport(route)))
    assert cli.main(["--check-sources"]) == 0
    assert len(urls) == 5 and capsys.readouterr().out.count('"ok": true') == 4


def seed(registry, n=4):
    tracking.ensure_schema(registry)
    last = (date.today() - timedelta(days=4)).isoformat()
    for i in range(1, n + 1):
        wid = registry.execute("INSERT INTO track_watches(kind,ref,label,query,enabled,auto,created_at) "
                               "VALUES ('field',?,?,?,1,0,'t')", (str(i), f"Field {i}", f"term{i}")).lastrowid
        registry.execute("INSERT INTO track_cursors(watch_id,source,last_success,last_error) VALUES(?, 'pubmed',?,?)",
                         (wid, last, "TLS error with SECRET"))
    return last


def test_manual_catchup_resumes_without_repeating_completed_queries(config, registry, monkeypatch):
    pipe, model = make_pipeline(config, registry)
    last = seed(registry)
    attempts = []
    tracking._state(registry, "last_run", "baseline")
    def fetch(self, reg, w, since, limit):
        attempts.append(w["query"])
        assert not self.client.email and not self.client.openalex_key
        assert since == date.fromisoformat(last) - timedelta(days=tracking.OVERLAP_DAYS)
        if len(attempts) == 2:
            raise SourceUnavailable("TLS interrupted", temporary=True)
        return [rec("10.1000/found", "Unique work with a permanent article identifier", pmid="7654")]

    monkeypatch.setattr(EuropePMC, "fetch", fetch)
    result = tracking.run(pipe, retry_source="europepmc")
    assert len(result["errors"]) == 3 and result["supplemented"] == 1 and len(attempts) == 2
    assert recovery.coverage(registry) == {"failed": 4, "completed": 1, "pending": 3, "automatic": False}
    assert tracking.run(pipe, retry_source="europepmc")["supplemented"] == 3
    assert tracking.run(pipe, retry_source="europepmc")["supplemented"] == 0
    assert attempts == ["term1", "term2", "term2", "term3", "term4"]
    assert registry.one("SELECT count(*) FROM track_hits WHERE source='europepmc'")[0] == 4
    assert tracking.counts(registry, origin="europepmc") == {"new": 1}
    assert tracking.counts(registry, origin="pmid") == {"new": 1}
    assert all(r["last_success"] == last and r["last_error"] for r in registry.query(
        "SELECT * FROM track_cursors WHERE source='pubmed'"))
    assert tracking._state(registry, "last_run") == "baseline" and not model.calls
    assert recovery.progress(registry) is None
    tracking.set_watch(registry, 1, query="Edited")
    assert recovery.coverage(registry)["pending"] == 1
    assert "SECRET" not in str(tracking.watches(registry))
    assert all("term1" not in row["value"] for row in registry.query("SELECT value FROM track_state"))


@pytest.mark.parametrize(("enabled", "temporary", "count"), [(False, True, 0), (True, False, 0), (True, True, 2)])
def test_auto_supplement_needs_consent_and_transient_error(config, registry, monkeypatch, enabled, temporary, count):
    pipe, _ = make_pipeline(config, registry)
    seed(registry, 3)
    tracking.set_watch(registry, 3, enabled=False)
    recovery.set_automatic(registry, enabled)
    original = StubSource("pubmed", {})
    original_calls, fallback = [], []

    def interrupted(*a):
        original_calls.append(1)
        raise SourceUnavailable("TLS handshake interrupted" if temporary else "TLS certificate failed", temporary=temporary)

    monkeypatch.setattr(original, "fetch", interrupted)
    monkeypatch.setattr(tracking, "sources", lambda pipe: {"pubmed": original})
    monkeypatch.setattr(EuropePMC, "fetch", lambda self, reg, w, *a: fallback.append(w["id"]) or [])
    result = tracking.run(pipe, retry_source="pubmed")
    assert len(original_calls) == 1 and len(fallback) == count and result["supplemented"] == count
    assert len(result["errors"]) == 2 and 3 not in fallback
    monkeypatch.setattr(original, "fetch", lambda *a: [])
    assert not tracking.run(pipe, retry_source="pubmed")["errors"]
    assert recovery.coverage(registry)["failed"] == 0
    assert len(fallback) == count


def test_disable_auto_during_catchup_and_resume_original(config, registry, monkeypatch):
    pipe, _ = make_pipeline(config, registry)
    seed(registry, 3)
    recovery.set_automatic(registry, True)
    source = StubSource("pubmed", {})
    monkeypatch.setattr(tracking, "sources", lambda pipe: {"pubmed": source})
    def unavailable(*a):
        raise SourceUnavailable("TLS", temporary=True)
    monkeypatch.setattr(source, "fetch", unavailable)
    def once(self, reg, w, *a):
        assert recovery.progress(reg)["source"] == "europepmc"
        recovery.set_automatic(reg, False)
        return []
    monkeypatch.setattr(EuropePMC, "fetch", once)
    assert tracking.run(pipe, retry_source="pubmed")["supplemented"] == 1
    assert recovery.coverage(registry)["pending"] == 2


def test_active_run_rejects_duplicate_clicks_and_protects_progress(config, registry, monkeypatch):
    c = client(config, registry)
    seed(registry, 1)
    body = {"retry_source": "europepmc", "csrf": _token(c)}
    started, release = threading.Event(), threading.Event()

    def check(*a):
        started.set()
        release.wait(5)
        return []

    monkeypatch.setattr(EuropePMC, "fetch", check)
    try:
        assert c.post("/api/tracking/run", json=body).json()["ok"] and started.wait(3)
        assert not c.post("/api/tracking/run", json=body).json()["ok"]
        active = c.get("/api/tracking/status").json()
        assert active["running"] and active["progress"]["total"] == 1
        assert "term1" not in str(active)
    finally:
        release.set()
    for _ in range(100):
        if not c.get("/api/tracking/status").json()["running"]:
            break
        time.sleep(0.01)
    assert recovery.progress(registry) is None
    assert recovery.coverage(registry)["completed"] == 1


def test_publication_ids_win_over_titles_and_origin_filter_is_paginated(config, registry):
    from papermap import gaps

    gaps.ensure_schema(registry)
    seed(registry, 1)
    c = client(config, registry)
    config.raw.setdefault("tracking", {})["translate"] = False
    lib = tracking._library_keys(registry)
    cache = tracking.CandidateTitles()
    title = "The same long title appears on multiple unrelated records"
    for i in range(32):
        paper = rec(None, title if i % 2 else title+"s", pmid=str(2110 + i))
        _, created = tracking.upsert(registry, paper, 1, "europepmc", lib, titles=cache)
        assert created
    tracking.upsert(registry, rec(None, "Only in OpenAlex"), 1, "openalex", lib, titles=cache)
    assert tracking.counts(registry)["new"] == 33
    assert tracking.counts(registry, origin="europepmc") == {"new": 32}
    assert tracking.counts(registry, origin="pmid") == {"new": 32}
    page = c.get("/tracking?origin=europepmc&all=1").text
    assert page.count('class="tr-card"') == 25 and "origin=europepmc&amp;offset=25" in page
    # Following a source-specific link with older items folded must not
    # silently reinsert hidden items when moving to the second page.
    folded = c.get("/tracking?status=new&origin=europepmc").text
    next_page = folded.split('data-next-candidates href="', 1)[1].split('"', 1)[0]
    assert "all=1" not in next_page and "origin=europepmc&amp;offset=25" in next_page
    page = c.get("/tracking?origin=europepmc&offset=25&all=1").text
    assert page.count('class="tr-card"') == 7 and "Only in OpenAlex" not in page


def test_daily_pass_supplements_once_and_resumes_pubmed_without_duplicates(config, registry, monkeypatch):
    from papermap import screening, tracking_translate

    pipe, model = make_pipeline(config, registry)
    config.raw.setdefault("tracking", {}).update(model_rank=False, translate=False, digest=False)
    monkeypatch.setattr(screening, "after_run", lambda *args: None)
    monkeypatch.setattr(tracking_translate, "start", lambda *args: None)
    last = seed(registry, 2)
    recovery.set_automatic(registry, True)
    healthy = False
    pubmed, alternate = [], []

    def official(req):
        pubmed.append(req.url.path)
        if not healthy:
            raise httpx.ConnectError("SSL: UNEXPECTED_EOF_WHILE_READING")
        if "esearch" in req.url.path:
            expected = date.fromisoformat(last) - timedelta(days=tracking.OVERLAP_DAYS)
            assert f'{expected:%Y/%m/%d}' in req.url.params["term"]
            return httpx.Response(200, json={"esearchresult": {"idlist": ["41000001", "41000002"]}})
        return httpx.Response(200, text=PUBMED_XML)

    def ebi(req):
        assert req.url.host == "www.ebi.ac.uk" and req.url.scheme == "https"
        assert set(req.url.params) == {"query", "format", "resultType", "pageSize"}
        assert "mailto" not in req.headers["user-agent"] and "authorization" not in req.headers
        alternate.append(req.url.params["query"])
        return httpx.Response(200, json={"hitCount": 1, "resultList": {"result": [
            {"source": "MED", "pmid": "41000001", "title": "Short form"}]}})

    src = tracking.PubMedSource(MetadataClient(registry, transport=httpx.MockTransport(official),
                                               retries=0, min_interval_s=0))
    src.MIN_INTERVAL = 0
    monkeypatch.setattr(tracking, "sources", lambda _: {"pubmed": src})
    monkeypatch.setattr(tracking, "EuropePMC", lambda reg: EuropePMC(
        reg, client=MetadataClient(reg, transport=httpx.MockTransport(ebi), min_interval_s=0)))
    first = tracking.run(pipe)
    assert first["new"] == 1 and first["supplemented"] == 2 and len(pubmed) == 1
    assert len(alternate) == 2 and all("SRC:MED AND FIRST_IDATE:" in q for q in alternate)
    assert tracking.run(pipe, force=True)["supplemented"] == 0
    assert recovery.coverage(registry)["completed"] == 2
    healthy = True
    resumed = tracking.run(pipe)
    assert not resumed["errors"] and not resumed["new"] and not resumed["supplemented"]
    assert recovery.coverage(registry)["failed"] == 0 and not model.calls and len(alternate) == 2
    assert tracking.counts(registry) == {"new": 1}
    assert registry.one("SELECT count(*) FROM track_hits WHERE source='pubmed'")[0] == 2
    assert registry.one("SELECT count(*) FROM track_hits WHERE source='europepmc'")[0] == 2


def test_changed_terms_start_a_fresh_supplement_window(config, registry, monkeypatch):
    pipe, _ = make_pipeline(config, registry)
    seed(registry, 1)
    since_dates = []
    monkeypatch.setattr(EuropePMC, "fetch", lambda self, reg, w, since, limit: since_dates.append(since) or [])
    assert tracking.run(pipe, retry_source="europepmc")["supplemented"] == 1
    tracking.set_watch(registry, 1, query="Another term")
    assert tracking.run(pipe, retry_source="europepmc")["supplemented"] == 1
    assert since_dates[-1] == date.today() - timedelta(days=tracking.FIRST_LOOKBACK_DAYS)
    assert recovery.coverage(registry)["completed"] == 1


@pytest.mark.parametrize("data", [
    {"hitCount": 2, "resultList": {}},
    {"hitCount": 1, "resultList": {"result": [{"source": "MED", "title": "Missing identifier"}]}},
    {"hitCount": 1, "resultList": {"result": [{"source": "MED", "pmid": "123"}]}},
    {"hitCount": 1, "resultList": {"result": [{"source": "PPR", "title": "Unrelated"}]}},
])
def test_bad_supplement_responses_keep_the_watch_pending(config, registry, monkeypatch, data):
    pipe, _ = make_pipeline(config, registry)
    seed(registry, 1)
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=data))
    monkeypatch.setattr(tracking, "EuropePMC", lambda reg: EuropePMC(reg, client=MetadataClient(reg, transport=transport)))
    result = tracking.run(pipe, retry_source="europepmc")
    assert result["errors"] and not result["supplemented"] and not result["new"]
    assert recovery.coverage(registry)["pending"] == 1
    row = registry.one("SELECT * FROM track_cursors WHERE source='europepmc'")
    assert row["last_error"] == "invalid" and row["last_success"] is None
