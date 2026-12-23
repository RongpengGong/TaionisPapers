"""Answers appear while they are written, and models reached with an API key offer reasoning effort."""
import json
import sys
import threading
from types import SimpleNamespace

import httpx
import pytest

from papermap import chat, claude_cli
from papermap.llm import HTTP_CLIENTS, LLMClient, LLMHTTPError, api_efforts, apply_effort, visible_text

from .conftest import OWN_DOI
from .test_reader import client as reader_client
from .test_web import _token

CUSTOM = {"base_url": "https://relay.test/v1", "api_key": "k", "protocol": "responses", "model": "deepseek-v4.1-flash"}


def sse(*events):
    return "".join(f"data: {json.dumps(e)}\n\n" for e in events)


STREAMS = {
    "responses": sse({"type": "response.output_text.delta", "delta": "Hel"}, {"type": "response.output_text.delta", "delta": "lo"},
                     {"type": "response.completed", "response": {"model": "m1", "usage": {"input_tokens": 9, "output_tokens": 2}}}),
    "anthropic": sse({"type": "message_start", "message": {"model": "m1", "usage": {"input_tokens": 9, "output_tokens": 1}}},
                     {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "hmm"}},
                     {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hel"}},
                     {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "lo"}},
                     {"type": "message_delta", "usage": {"output_tokens": 2}}, {"type": "message_stop"}),
    "gemini": sse({"candidates": [{"content": {"parts": [{"text": "x", "thought": True}, {"text": "Hel"}]}}], "modelVersion": "m1"},
                  {"candidates": [{"content": {"parts": [{"text": "lo"}]}, "finishReason": "STOP"}],
                   "usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 2}}),
}


def ask(proto, reply, **kw):
    seen, parts = [], []

    def handler(request):
        seen.append((str(request.url), json.loads(request.content)))
        return reply

    c = HTTP_CLIENTS[proto]("https://relay.test/v1", "k", 5, transport=httpx.MockTransport(handler))
    out = c.create(model="m", messages=[{"role": "user", "content": "q"}], on_delta=parts.append, **kw)
    return out, parts, seen


@pytest.mark.parametrize("proto", list(STREAMS))
def test_each_protocol_streams(proto):
    out, parts, seen = ask(proto, httpx.Response(200, text=STREAMS[proto], headers={"content-type": "text/event-stream"}))
    assert parts == ["Hel", "lo"] and out.choices[0].message.content == "Hello" and out.model == "m1"
    assert (out.usage.prompt_tokens, out.usage.completion_tokens) == (9, 2)
    assert "alt=sse" in seen[0][0] if proto == "gemini" else seen[0][1]["stream"] is True
    # cut off half way: an error, and no second request that would start the answer over
    with pytest.raises(LLMHTTPError):
        ask(proto, httpx.Response(200, text=STREAMS[proto].split("\n\n")[0] + "\n\n", headers={"content-type": "text/event-stream"}))


def test_endpoint_that_ignores_streaming_still_answers():
    out, parts, _ = ask("responses", httpx.Response(200, json={"output_text": "Hello", "usage": {"input_tokens": 1}}))
    assert parts == ["Hello"] and out.choices[0].message.content == "Hello"


def test_effort_goes_into_each_protocols_own_field():
    def sent(proto, effort, model="deepseek-flash", **eff):
        kw = {"max_tokens": 4096, "temperature": 0.3}
        apply_effort(kw, {"provider": "custom", "protocol": proto, "model": model, "reasoning_effort": effort, **eff})
        return kw

    assert sent("responses", "high")["extra_body"] == {"reasoning": {"effort": "high"}}
    assert sent("anthropic", "low")["extra_body"] == {"output_config": {"effort": "low"}}
    assert sent("gemini", "low")["extra_body"] == {"generationConfig": {"thinkingConfig": {"thinkingLevel": "low"}}}
    # DeepSeek's preset switches thinking off; a chosen effort must not be overruled by that
    on = sent("openai", "max", extra_body={"thinking": {"type": "disabled"}})
    assert on["extra_body"] == {"reasoning_effort": "max"} and on["max_tokens"] >= 16000 and "temperature" not in on
    assert sent("openai", "none")["max_tokens"] == 4096
    assert sent("openai", "", extra_body={"thinking": {"type": "disabled"}})["extra_body"] == {"thinking": {"type": "disabled"}}
    assert api_efforts({"protocol": "openai", "model": "some-unknown-model"}) == []


def test_custom_deepseek_offers_effort(config):
    config.raw["llm"]["custom"] = dict(CUSTOM)
    row = next(m for m in chat.model_choices(config) if m["key"] == "custom|deepseek-v4.1-flash")
    assert row["efforts"] == ["none", "low", "high", "max"]
    eff = chat.resolve(config, row["key"], "high")
    assert eff["reasoning_effort"] == "high" and eff["base_url"] == CUSTOM["base_url"]


def test_unfinished_answers():
    assert visible_text("<thi") == "" and visible_text("<think>a") == "" and visible_text("<think>a</think>Hi") == "Hi"
    assert chat.unfinished('See:\n\n```figure\n{"type": "ch') == ("See:", True)
    assert chat.unfinished("Let $$x = 1") == ("Let", False)
    assert chat.unfinished("Let $$x$$ and \\[y\\] be") == ("Let $$x$$ and \\[y\\] be", False)
    assert chat.unfinished("```python\na = '$$'") == ("```python\na = '$$'", False)


def test_chat_sends_the_answer_while_it_is_written(config, registry, pdfs, monkeypatch):
    c, pipe, _ = reader_client(config, registry, pdfs)
    pid = registry.paper_by_doi(OWN_DOI)["id"]
    # Keep each simulated generation open until the streaming consumer
    # actually processes its first fragment. A shared timer lets the second
    # endpoint finish before its consumer has even started on a busy machine.
    partial, options = threading.Event(), []
    unfinished = chat.unfinished

    def observe(text):
        result = unfinished(text)
        partial.set()
        return result

    monkeypatch.setattr(chat, "unfinished", observe)

    def create(on_delta=None, **kw):
        options.append(on_delta is not None)
        if on_delta:
            partial.clear()
            on_delta("**First** [p.1]")
            assert partial.wait(5), "stream did not process the first fragment"
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="**First** [p.1] and last"))],
                               model="m", usage=None)

    pipe.llm = LLMClient(config, registry, client=SimpleNamespace(
        reports_deltas=True, chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    for url, body in ((f"/api/paper/{pid}/chat", {}), ("/api/page-chat", {"key": "/map"})):
        r = c.post(url, json={"csrf": _token(c), "text": "问", "stream": True, "turn": "turn-stream1", **body})
        lines = [json.loads(x) for x in r.text.splitlines()]
        assert len(lines) >= 2 and "done" not in lines[0]
        assert "<strong>First</strong>" in lines[0]["html"] and 'data-page="1"' in lines[0]["html"]
        assert lines[-1]["done"]["ok"] and lines[-1]["done"]["reply"]["content"].endswith("and last")
    # without "stream" the reply is the plain JSON it always was; errors arrive as the final line
    assert c.post("/api/page-chat", json={"csrf": _token(c), "key": "/map", "text": "问"}).json()["ok"]
    assert options == [True, True, False]
    bad = c.post("/api/page-chat", json={"csrf": _token(c), "key": "/map", "text": "", "stream": True})
    assert json.loads(bad.text)["done"] == {"ok": False, "message": "请输入问题"}


def test_claude_cli_reports_text_as_it_is_printed():
    script = ("import json,sys\nq=sys.stdin.read()\n"
              "for t in ('Hel','lo'):\n print(json.dumps({'type':'stream_event','event':{'type':'content_block_delta',"
              "'delta':{'type':'text_delta','text':t}}}),flush=True)\n"
              "print(json.dumps({'type':'result','result':q}))\n")
    parts = []
    proc = claude_cli.ClaudeCliClient()._run_streaming([sys.executable, "-c", script], parts.append,
                                                       prompt="Hello", timeout=20, env=None)
    assert parts == ["Hel", "lo"] and proc.returncode == 0 and json.loads(proc.stdout)["result"] == "Hello"
