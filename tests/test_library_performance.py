"""Correctness of the home/list shortcuts under concurrent writes and large libraries."""
import asyncio

import pytest

from papermap import digest
from papermap.registry import Registry
from papermap.web import mcp_api
from papermap.web.paper_list import PAGE_SIZE, library_page

from .test_library_paging import populate
from .test_mcp_api import local_http
from .test_web import client


def test_cache_follows_other_connections_and_rollback(registry):
    populate(registry, 15)
    rows = registry.library_counts()
    assert registry.library_counts() is rows
    with pytest.raises(RuntimeError):
        with registry.transaction() as db:
            db.execute("UPDATE papers SET starred=1")
            assert registry.library_counts()[0]["starred"] == 15
            raise RuntimeError("roll back")
    assert registry.library_counts()[0]["starred"] == 0
    other = Registry(registry.db_path)
    try:
        other.update_paper(1, starred=1, read_status="read")
        other.update_paper(2, status="ignored")
        other.update_paper(3, trial=1)
    finally:
        other.close()
    page = library_page(registry, "", "", "")
    assert page["scope_total"] == 13
    assert page["rcounts"]["starred"] == page["rcounts"]["read"] == 1
    assert page["counts"]["ignored"] == 1
    assert library_page(registry, "", "", "trial")["scope_total"] == 1


def test_activity_defers_at_first_page_boundary(config, registry, monkeypatch):
    populate(registry, PAGE_SIZE)
    web = client(config, registry)
    calls = []
    monkeypatch.setattr(digest, "today", lambda *_: calls.append(1))
    assert "data-today-load data-error" not in web.get("/").text
    assert calls == [1]
    registry.create_paper(title="Next page")
    assert "data-today-load data-error" in web.get("/").text
    assert calls == [1]
    assert web.get("/papers/today").status_code == 200 and calls == [1, 1]


def test_large_library_defers_note_scan_and_keeps_id_order(config, registry, monkeypatch):
    populate(registry, 501)
    web = client(config, registry)
    seen = []

    def today(*args):
        seen.append(1)
        return {"counts": {"notes": 1}, "items": [], "questions": ["New question?"]}

    monkeypatch.setattr(digest, "today", today)
    home = web.get("/").text
    assert "data-today-load" in home and not seen
    assert "New question?" in web.get("/papers/today").text
    assert seen == [1]
    sql = []
    registry.conn.set_trace_callback(sql.append)
    result = library_page(registry, "", "", "", before=260)
    registry.conn.set_trace_callback(None)
    assert result["papers"][0]["id"] == 259
    fetch = next(q for q in sql if "ORDER BY id DESC LIMIT" in q)
    plan = registry.query("EXPLAIN QUERY PLAN " + fetch)
    assert all("TEMP B-TREE" not in row["detail"] for row in plan)
    config.raw["digest"] = {"daily": False}
    assert "data-today-load data-error" not in web.get("/").text
    assert "New question?" not in web.get("/papers/today").text


def test_sdk_startup_waits_for_authentication_and_is_shared(config, registry, monkeypatch):
    original = mcp_api._server
    started = []

    def load(*args):
        started.append(1)
        return original(*args)

    monkeypatch.setattr(mcp_api, "_server", load)

    async def check():
        async with local_http(config, registry) as http:
            assert (await http.get("/")).status_code == 200
            assert (await http.post("/mcp", json={})).status_code == 401
            assert not started
            http.headers["Authorization"] = "Bearer " + mcp_api.rotate_token(registry)
            http.headers["Accept"] = "application/json, text/event-stream"
            results = await asyncio.gather(*[
                http.post("/mcp", json={"jsonrpc": "2.0", "id": i, "method": "tools/list"})
                for i in range(3)])
            assert all(response.status_code == 200 and response.json()["result"]["tools"] for response in results)
            assert started == [1]
            mcp_api.revoke_token(registry)
            assert (await http.post("/mcp", json={})).status_code == 401

    asyncio.run(check())
