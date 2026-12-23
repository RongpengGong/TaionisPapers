"""Read-only public checks. No library, contact information, vendor keys or configurable URLs."""
from __future__ import annotations

import threading
import time
import urllib.request
from datetime import date, timedelta

import httpx

from . import tracking
from .europe_pmc import EuropePMC
from .metadata import MetadataClient

SOURCES = ("pubmed", "europepmc", "openalex", "biorxiv")
_lock = threading.Lock()
_active = set()
_last = {}


def _verify(name, client):
    """Use actual parsers; HTTP 200 on an HTML sign-in page is not a successful check."""
    if name == "pubmed":
        src = tracking.PubMedSource(client, timeout=client.http.timeout)
        records = src.search("31452104[PMID]", 1)
        valid = len(records) == 1 and records[0]["pmid"] == "31452104" and records[0]["title"]
    elif name == "europepmc":
        records = EuropePMC(None, client=client).fetch(
            None, {"query": "gene"}, date.today() - timedelta(days=30), 2)
        valid = bool(records) and all(rec["pmid"].isdigit() and rec["title"] for rec in records)
    elif name == "openalex":
        records = tracking.OpenAlexSource(client)._get("title_and_abstract.search:gene", True, 1)
        valid = bool(records and records[0]["openalex_id"] and records[0]["title"])
    elif name == "biorxiv":
        src = tracking.BioRxivSource(client)
        src.MAX_PAGES = 1
        records = src._window("biorxiv", date.today() - timedelta(days=2))
        valid = all(rec["title"] and rec["doi"] for rec in records)
    else:
        raise ValueError("Unknown tracking source")
    if not valid:
        raise RuntimeError("invalid test response")


def probe(name: str):
    if name not in SOURCES:
        raise ValueError("Unknown tracking source")
    start = time.monotonic()
    with _lock:
        if name in _active or start - _last.get(name, -10) < 10:
            return {"source": name, "ok": False, "reason": "busy", "elapsed_ms": 0}
        _active.add(name)
        _last[name] = start
    try:
        # A separate pool avoids library cookies, mailto and API keys. Honor
        # the same system proxy and certificate settings used by the app.
        client = MetadataClient(None, retries=1, min_interval_s=0.4)
        with client.http:
            client.http.timeout = httpx.Timeout(15, connect=9)
            _verify(name, client)
        reason = ""
    except Exception as exc:  # noqa: BLE001 - return a fixed category, never an exception or URL
        reason = tracking._safe_failure(exc)
    finally:
        with _lock:
            _active.discard(name)
    return {"source": name, "ok": not reason, "reason": reason,
            "elapsed_ms": round((time.monotonic() - start) * 1000)}


def proxy_configured():
    return any(urllib.request.getproxies().get(k) for k in ("https", "all"))
