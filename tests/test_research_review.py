"""Two roles, no provider calls or paid retries in this test."""
import json
import threading
import time
from types import SimpleNamespace

import pytest

from papermap import activity, projects
from papermap import research_memory as mem
from papermap import research_review as review
from papermap.jobs import _worker_lock

from .test_evidence import capture  # noqa: F401


class Readers:
    def __init__(self):
        self.calls = []
        self.failure = None
        self.wait = threading.Event()
        self.wait.set()

    def chat_text(self, system, prompt, purpose, **kw):
        assert kw["eff"]["_single_attempt"] is True
        self.calls.append((purpose, prompt, kw["eff"]["model"]))
        assert self.wait.wait(5)
        if self.failure == purpose:
            raise TimeoutError("do not replay")
        quote = "Exact value"
        result = [{"id": "E1", "stance": "supports" if purpose.endswith("writer") else "opposes",
                   "quote": quote, "reason": "Synthetic evaluation"}]
        return SimpleNamespace(raw=json.dumps(result), cost_usd=.01, model=kw["eff"]["model"])


@pytest.fixture
def prepared(capture, config, registry):  # noqa: F811
    web, paper, path, body = capture
    config.raw["llm"]["api_key"] = "disposable"
    saved = web.post(f"/api/reader/{paper}/evidence", json=body).json()
    qid = saved["question_id"]
    pid = projects.create(registry, "A")
    projects.link(registry, pid, "question", qid)
    key = mem.change(registry, pid, dict(action="create", title="Watch", body="PRIVATE", layer="project"))
    note = {"key": key, "token": mem.detail(config, registry, pid, key)["token"]}
    plan = review.preview(config, registry, pid, qid, [note])
    assert len(plan["models"]) >= 2
    params = dict(project=pid, question=qid, claim="Is it lower?", selection=[note], confirmed=True,
                  critic=plan["models"][0], writer=plan["models"][1], nonce=plan["nonce"], sources=plan["sources"])
    return pid, path, params


def settle(db, rid):
    until = time.monotonic() + 4
    while review.active(db, rid):
        assert time.monotonic() < until
        time.sleep(.01)


def test_separated_roles_idempotent_submission_and_real_quotes(config, registry, prepared):
    pid, path, params = prepared
    readers = Readers()
    readers.wait.clear()
    rid, new = review.create(config, registry, params)
    assert new and review.create(config, registry, params) == (rid, False)
    row = registry.one("SELECT plan FROM research_reviews WHERE id=?", (rid,))
    assert "PRIVATE" not in row["plan"] and "Exact value" not in row["plan"] and "disposable" not in row["plan"]
    review.schedule(config, registry, readers, pid, rid)
    try:
        with pytest.raises(ValueError):
            review.schedule(config, registry, readers, pid, rid)
        until = time.monotonic() + 2
        while not readers.calls:
            assert time.monotonic() < until
            time.sleep(.01)
        items = activity.snapshot(registry, details=True)["current"]
        item, = (i for i in items if i["kind"] == "dual-review")
        assert item["stage"] == "critic" and (item["done"], item["total"]) == (0, 2)
        assert "PRIVATE" not in str(item) and item["href"].endswith(f"&review={rid}")
        review.recover(registry)
    finally:
        readers.wait.set()
    settle(registry, rid)
    previous = activity.snapshot(registry, details=True)["recent"]
    assert any(r["kind"] == "dual-review" and r["status"] == "done" for r in previous)
    data = review.status(config, registry, pid, rid)
    assert [s["state"] for s in data["steps"]] == ["done", "done"]
    assert data["comparison"][0]["disagreement"] and data["comparison"][0]["source"]["page"] == 2
    assert len(readers.calls) == 2 and readers.calls[0][2] != readers.calls[1][2]
    assert "PRIVATE" not in readers.calls[0][1] and "PRIVATE" in readers.calls[1][1]
    assert all("Synthetic evaluation" not in prompt for _, prompt, _ in readers.calls)
    assert len(data["events"]) == 6 and all("disposable" not in str(e) for e in data["events"])
    path.write_bytes(b"edited")
    data = review.status(config, registry, pid, rid)
    assert data["comparison"][0]["source"] is None
    with pytest.raises(ValueError):
        review.status(config, registry, projects.create(registry, "B"), rid)


def test_resume_only_missing_step(config, registry, prepared):
    pid, path, params = prepared
    readers = Readers()
    readers.failure = "review_writer"
    rid, _ = review.create(config, registry, params)
    review.schedule(config, registry, readers, pid, rid)
    settle(registry, rid)
    data = review.status(config, registry, pid, rid)
    assert [s["state"] for s in data["steps"]] == ["done", "uncertain"]
    retry = dict(role="writer", attempt=1, confirmed=True)
    for payload in (None, {}, dict(retry, confirmed=False), dict(retry, role="critic")):
        with pytest.raises(ValueError):
            review.schedule(config, registry, readers, pid, rid, retry=payload)
    readers.failure = None
    review.schedule(config, registry, readers, pid, rid, retry=retry)
    settle(registry, rid)
    assert len(readers.calls) == 3 and readers.calls[-1][0] == "review_writer"
    with pytest.raises(ValueError):
        review.schedule(config, registry, readers, pid, rid, retry=retry)
    assert [s["attempt"] for s in review.status(config, registry, pid, rid)["steps"]] == [1, 2]


def test_crash_and_changed_permission(config, registry, prepared):
    pid, path, params = prepared
    rid, _ = review.create(config, registry, params)
    registry.execute("UPDATE research_steps SET state='working',attempt=1 WHERE review_id=?", (rid,))
    with _worker_lock(registry.db_path, f"review-{rid}"):
        review.recover(registry)
        assert registry.one("SELECT state FROM research_steps")[0] == "working"
    review.recover(registry)
    mem.change(registry, pid, dict(params["selection"][0], action="forget", confirmed=True))
    readers = Readers()
    review.schedule(config, registry, readers, pid, rid, retry=dict(role="writer", attempt=1, confirmed=True))
    settle(registry, rid)
    assert not readers.calls
    assert [s["state"] for s in review.status(config, registry, pid, rid)["steps"]] == ["uncertain", "changed"]


@pytest.mark.parametrize("bad", [{"id": "E2"}, {"quote": "not found"}, {"quote": ""}, {"stance": "confident"}])
def test_bad_claims_never_pass(bad):
    response = dict(id="E1", quote="exact span", stance="unclear", reason="unknown")
    with pytest.raises(ValueError):
        review.verified_readings(json.dumps([{**response, **bad}]), [{"id": "E1", "text": "exact span"}])


@pytest.mark.parametrize("protocol", ["openai", "anthropic", "responses", "gemini"])
@pytest.mark.parametrize("lost", [True, False])
def test_review_does_not_repeat_a_post_inside_the_transport(config, registry, monkeypatch, protocol, lost):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import openai

    from papermap.llm import LLMClient, LLMHTTPError
    calls = []

    class LocalFailure(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers["Content-Length"]))
            calls.append(self.command)
            if lost:
                self.close_connection = True
                return
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"busy"}}')

    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "127.0.0.1,localhost")
    with ThreadingHTTPServer(("127.0.0.1", 0), LocalFailure) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
        thread.start()
        try:
            eff = {"protocol": protocol, "provider": "custom", "model": "fixture",
                   "base_url": f"http://127.0.0.1:{server.server_port}/v1", "api_key": "test-key"}
            client = LLMClient(config, registry)
            ordinary = client._get_client(eff)
            assert ordinary.max_retries == 3
            with pytest.raises((LLMHTTPError, openai.APIError)):
                review._call(config, client, eff, "critic", "Check", [], [])
        finally:
            server.shutdown()
            thread.join()
    assert calls == ["POST"]
    assert client._get_client({**eff, "_single_attempt": True}).max_retries == 0
    assert client._get_client(eff).max_retries == 3
