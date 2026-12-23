import os
import shlex
import subprocess
import sys

import pytest

from papermap.workbench import checks, store
from .test_workbench import bench, folders, wait_idle  # noqa: F401


def test_checks_run_once_redacted_and_snapshotted(bench, registry, folders):  # noqa: F811
    quote = subprocess.list2cmdline if os.name == "nt" else shlex.join
    line = quote([sys.executable, "-c", "open('test.txt','a').write('a'); print('password'+'=hidden'); exit(3)"])
    pid = store.create_project(registry, "p", folders, "custom", checks=line)
    sid = store.create_session(registry, pid, "custom")
    tid = bench.send(sid, "hello")
    wait_idle(bench, sid)
    [result] = [e["data"] for e in store.events(registry, sid) if e["kind"] == "check"]
    assert result["exit"] == 3 and "hidden" not in result["output"]
    assert "test.txt" in [c["rel"] for c in store.turn(registry, tid)["changes"]]
    store.update_project(registry, pid, folders=folders[::-1])
    assert not store.project(registry, pid)["checks"]


def test_checks_validate():
    for value in ("oops '", "x\n" * 10, "echo password=hidden", 2):
        with pytest.raises(ValueError):
            checks.commands(value)


def test_reconcile_explicit_changes_only():
    diff = [{"path": "/p", "rel": "src/main.py"}, {"path": "/p", "rel": "data.csv"}]
    assert not checks.reconcile(["修改了 `main.py` 和 data.csv"], diff)
    assert not checks.reconcile(["I will update code.py", "```\nmodified example.py\n```"], diff)
    row = checks.reconcile(["Updated files:\n- `src/main.py`\n- `new.js`"], diff)
    assert row == {"missing": ["new.js"], "other": ["data.csv"], "untouched": False}
    assert checks.reconcile(["未修改任何文件"], diff)["untouched"]
    assert checks.reconcile(["已修改 `absent.md`"], [])["missing"] == ["absent.md"]


def test_rules_restricted_by_project_and_exact_command(registry, tmp_path, monkeypatch, config):
    from .test_agent_rooms import local_agents, room, wait_until
    from papermap.workbench.runner import Workbench
    local_agents(monkeypatch, config)
    wb = Workbench(config, registry)
    try:
        folder = tmp_path / "source"
        folder.mkdir()
        pid = store.create_project(registry, "test", [folder], "claude", coding=True)
        sid = room(registry, "claude", pid=pid)
        wb.send(sid, "SHELL fixture-only")
        wait_until(lambda: wb.approvals()["pending"])
        [item] = wb.approvals()["pending"]
        assert item["sid"] == sid and item["data"]["remember"] == "allow"
        assert not wb.answer(sid, item["id"], "deny", remember=True)
        assert wb.answer(sid, item["id"], "allow", remember=True)
        assert not wb.answer(sid, item["id"], "allow")
        wait_idle(wb, sid)
        assert len(wb.approvals()["rules"]) == 1
        tid = wb.send(sid, "SHELL fixture-only")
        wait_idle(wb, sid)
        assert any(e["turn_id"] == tid and e["data"].get("rule") for e in store.events(registry, sid))
        wb.send(sid, "SHELL fixture-only && other")
        wait_until(lambda: wb.approvals()["pending"])
        [pending] = wb.approvals()["pending"]
        assert not pending["data"].get("remember")
        wb.answer(sid, pending["id"], "deny")
        wait_idle(wb, sid)
        store.update_project(registry, pid, coding=False)
        assert not wb.approvals()["rules"]
    finally:
        wb.shutdown()


def test_recover_and_warm(config, registry, monkeypatch):
    import time
    from .test_agent_rooms import room
    from .test_workbench import TestClient, create_app, make_pipeline, _token
    from papermap.workbench import engines
    store.ensure_schema(registry)
    sid = room(registry, "codex")
    other = room(registry, "custom")
    tid = store.start_turn(registry, sid, "resume me")
    store.add_event(registry, sid, tid, "user", {"targets": ["codex"], "access": "machine"})
    pipe, _ = make_pipeline(config, registry)
    app = create_app(config, registry, pipe)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        wb = app.state.workbench
        calls = []
        monkeypatch.setattr(engines, "dispatchable", lambda *_: True)
        monkeypatch.setattr(wb, "engine_options", lambda *args: calls.append(args))
        base = f"/api/workbench/sessions/{sid}"
        assert client.get(base + "/recovery").json() == {"ok": True, "text": "resume me", "targets": ["codex"]}
        for key in (sid, other):
            client.post(f"/api/workbench/sessions/{key}/warm", json={"csrf": _token(client)}).raise_for_status()
        assert calls == [("codex",)]
        live = wb._room(sid)
        live.running = True
        live.turn_id = tid
        member = live.member("codex")
        member.waiting_since = time.monotonic() - 61
        assert wb.status(sid)["slow"] == ["codex"]
        wb._on_update(live, member, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "a"}})
        assert not wb.status(sid)["slow"]
        live.running = False
        store.end_turn(registry, tid, "done")
        assert not client.get(base + "/recovery").json()["ok"]


def test_context_usage(bench, registry, folders, monkeypatch):  # noqa: F811
    from papermap.workbench import cli, models
    from papermap.workbench.acp import AcpClient
    assert cli.token_estimate({"input_tokens": 4, "output_tokens": 2, "cached_input_tokens": 3}) == {
        "used": 6, "estimated": True}
    assert not cli.token_estimate({"input_tokens": "unknown"})
    data = {"models": [{"slug": "one", "visibility": "list", "context_window": 123}]}
    assert models.model_option(models._cli("codex", data))["options"][1]["limit"] == 123
    pid = store.create_project(registry, "p", folders, "custom")
    sid = store.create_session(registry, pid, "custom")

    def usage(*args):
        live = bench._room(sid)
        bench._on_update(live, live.member("custom"), {"sessionUpdate": "usage_update", "used": 81, "size": 100})
        return {"stopReason": "end_turn"}

    monkeypatch.setattr(AcpClient, "prompt", usage)
    bench.send(sid, "hello")
    wait_idle(bench, sid)
    [result] = [e["data"] for e in store.events(registry, sid) if e["kind"] == "delivery"]
    assert result["usage"] == {"used": 81, "limit": 100, "estimated": False}


def test_health_requires_opt_in_and_never_uses_existing_chat(config, registry, monkeypatch):
    from .test_agent_rooms import local_agents
    from .test_workbench import TestClient, create_app, make_pipeline, _token
    local_agents(monkeypatch, config)
    pipe, _ = make_pipeline(config, registry)
    with TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765") as client:
        csrf = _token(client)
        url = "/api/workbench/engines/{}/health"
        assert client.post(url.format("codex"), json={"csrf": csrf}).status_code == 400
        for key in ("codex", "claude", "dsh", "agy", "custom"):
            r = client.post(url.format(key), json={"csrf": csrf, "confirm": True}).json()
            assert r["ok"] == (key != "custom"), r
        for table in ("wb_events", "wb_sessions", "wb_projects"):
            assert not registry.query(f"SELECT * FROM {table}")


def test_trace_duration_and_redacted_details(bench, registry, folders):  # noqa: F811
    pid = store.create_project(registry, "p", folders, "custom")
    sid = store.create_session(registry, pid, "custom")
    live = bench._room(sid)
    live.running = True
    live.turn_id = store.start_turn(registry, sid, "trace")
    member = live.member("custom")
    bench._on_update(live, member, {"sessionUpdate": "tool_call", "toolCallId": "a", "title": "test"})
    bench._on_update(live, member, {"sessionUpdate": "tool_call_update", "toolCallId": "a", "status": "completed",
                                    "content": {"type": "text", "text": "password=secret"},
                                    "locations": [{"path": "test.py"}]})
    live.running = False
    [ev] = store.events(registry, sid)
    assert ev["data"]["elapsed_ms"] >= 0 and ev["data"]["locations"] == ["test.py"]
    assert "secret" not in str(ev)


def test_windows_discovery_and_quoted_project_paths(tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace
    from papermap.workbench import engines
    windows = SimpleNamespace(name="nt", path=os.path, access=os.access, X_OK=os.X_OK)
    monkeypatch.setattr(engines, "os", windows)
    monkeypatch.setattr(checks, "os", windows)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / ".local/bin"
    root.mkdir(parents=True)
    (root / "codex.cmd").touch(mode=0o755)
    monkeypatch.setattr(engines.shutil, "which", lambda name: None)
    assert engines._find("codex") is None
    for name in ("codex", "claude", "dsh", "agy"):
        exe = root / (name + ".exe")
        exe.touch(mode=0o755)
        assert engines._find(name) == engines._find(exe.name) == str(exe)
    assert checks._argv(r'"C:\Program Files\Python\python.exe" -m pytest "D:\论文 文件"') == [
        r"C:\Program Files\Python\python.exe", "-m", "pytest", r"D:\论文 文件"]


def test_native_engine_pipe_in_unicode_directory(tmp_path):
    from papermap.workbench import engines
    from papermap.workbench.process import Process
    cwd = tmp_path / "项目 A"
    cwd.mkdir()
    proc = Process([sys.executable, "-I", "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.readline())"],
                   str(cwd), engines.environment(None, "", library=False))
    try:
        msg = "论文\n".encode()
        proc.send(msg, finish=True)
        assert [s.rstrip() for s in proc.lines()] == [msg.rstrip()]
        assert proc.wait() == 0
    finally:
        proc.terminate()


def test_harness_overlay_is_declarative_and_preserves_acp(tmp_path):
    import json
    from papermap.workbench import dsh, engines
    env = {"DSH_HOME": str(tmp_path)}
    argv = ["dsh", "--profile", "acp"]
    row = {"apiKeyEnv": "HARNESS_DEMO_KEY", "displayName": "custom", "api": "openai-responses",
           "baseURL": "https://example.invalid", "models": [{"id": "flash", "reasoningEfforts": ["high"]}],
           "headers": {"Authorization": "private"}}

    def write(profile, providers):
        folder = tmp_path / "profiles" / profile
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "cordis.patch.yml").write_text(json.dumps([
            {"id": "unrelated", "name": "untrusted"},
            {"id": "llm-pi-ai", "config": {"providers": providers}}]), encoding="utf-8")

    assert dsh.command(argv, env, tmp_path) == argv
    original = dsh.revision(env)
    write("desktop", {"already": row, "mine": row, "deepseek-official": row,
                      "inline": {**row, "apiKeyEnv": "", "apiKey": "private"},
                      "embedded": {**row, "baseURL": "https://user:private@example.invalid"}})
    write("acp", {"already": row})
    assert dsh.revision(env) != original
    cmd = dsh.command(argv, env, tmp_path)
    assert cmd[:-2] == argv and cmd[-2] == "--patch"
    raw = (tmp_path / "harness-providers.yml").read_text(encoding="utf-8")
    assert "private" not in raw and "untrusted" not in raw
    [patch] = json.loads(raw)
    assert list(patch["config"]["providers"]) == ["mine"]
    assert patch["config"]["providers"]["mine"]["models"] == row["models"]
    choices = [{"id": "model", "currentValue": '["deepseek-official","f"]',
                "options": [{"group": "mine", "options": [{"value": "custom"}]}]}]
    assert engines.defaults("dsh", choices, {}) == {}
    choices[0]["options"].append({"group": "deepseek-account", "options": [{"value": "account"}]})
    assert engines.defaults("dsh", choices, {}) == {"model": "account"}
    (tmp_path / "profiles/desktop/cordis.patch.yml").write_text("[", encoding="utf-8")
    assert dsh.command(argv, env, tmp_path) == argv
