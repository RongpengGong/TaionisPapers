"""Local-only agent profiles and explicit, preview-bound research context."""
from __future__ import annotations

import json
import struct
import sys

import pytest
from fastapi.testclient import TestClient

from papermap.web.app import create_app
from papermap.workbench import engines, icons, materials, store

from .test_agent_rooms import local_agents, replies, script_command
from .test_pipeline import make_pipeline
from .test_web import _token
from .test_workbench import wait_idle

WB = "/api/workbench"


@pytest.fixture
def local(config, registry, monkeypatch):
    local_agents(monkeypatch, config)
    pipe, _ = make_pipeline(config, registry)
    app = create_app(config, registry, pipe)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        csrf = _token(client)

        def post(path, **body):
            r = client.post(WB + path, json={"csrf": csrf, **body})
            assert r.status_code == 200
            return r.json()

        yield client, post, app.state.workbench


def test_select_agent_and_keep_old_tasks_after_removal(local, registry, config, tmp_path):
    client, post, wb = local
    assert client.post(WB+"/agents", json={"action": "hide", "id": "codex"}).status_code in (400, 403)
    assert not post("/agents", action="save", name="Codex", base="codex")["ok"]
    assert not post("/agents", action="save", name="@injection", base="custom")["ok"]
    assert not post("/agents", action="save", name="absent", base="text", command="/missing")["ok"]
    script = tmp_path / "space script.py"
    script.write_text("import sys\nprint('role-in-input', 'review-secret' in sys.stdin.read())\n")
    command = script_command(script)
    r = post("/agents", action="save", name="稿件复核", base="text", command=command, role="review-secret")
    assert r["ok"] and str(script) not in str(r) and "review-secret" not in str(r)
    key = r["id"]
    assert len(r["engines"]) >= 22
    assert post("/agents/profile", id=key)["role"] == "review-secret"
    assert post("/agents", action="save", name="复核", base="text", id=key, command="")["ok"]
    sid = post("/rooms", members=[key])["id"]
    assert post(f"/sessions/{sid}/send", text="test")["ok"]
    wait_idle(wb, sid)
    assert "role-in-input True" in replies(registry, sid)[0]["text"]
    assert post("/agents", action="hide", id=key)["ok"]
    assert not post(f"/sessions/{sid}/send", text="test")["ok"]
    assert post("/agents", action="show", id=key)["ok"]
    assert post("/agents", action="remove", id=key)["ok"]
    assert not post("/rooms", members=[key])["ok"]
    assert len(replies(registry, sid)) == 1
    assert not post("/rooms", members=["zcode"])["ok"]
    assert not post("/agents", action="remove", id="codex")["ok"]
    assert key not in engines.catalog(config)


def test_native_art_is_only_from_named_bundles():
    assert not icons.native("../../etc")
    art = b"\x89PNG\r\n\x1a\nabc"
    assert not icons.png(b"icns1234ic07\0\0\0\0"+art)
    assert icons.png(b"icns1234ic07"+struct.pack(">I", 8+len(art))+art) == art


def test_paper_minutes_and_history_preview_rechecks_the_contents(local, registry, config):
    client, post, wb = local
    pid = registry.create_paper(title="Topic A", status="done", abstract="abstract A",
                                card_json={"key_findings": ["known A"], "design": {"sample_size": "42"}})
    ignored = registry.create_paper(title="Topic B", status="ignored")
    rid = registry.execute("INSERT INTO meetings(title,source,members,created,space,sync_id) "
                           "VALUES('Topic meeting','','[]','2026-12-17','seminar','example')").lastrowid
    for kind, text in [("speech", "PRIVATE DISCUSSION"), ("summary", "old"), ("summary", "current summary")]:
        registry.execute("INSERT INTO meeting_turns(room,speaker,model,text,created,kind) VALUES(?,'test','',?,'',?)",
                         (rid, text, kind))
    for kind in ("paper", "minutes", "discussion"):
        result = client.get(WB+f"/materials?kind={kind}&q=Topic").json()
        assert len(result["items"]) == 1
    assert not post("/materials/preview", items=[{"kind": "paper", "id": ignored}])["ok"]
    refs = [{"kind": "paper", "id": pid}, {"kind": "minutes", "id": rid}]
    preview = post("/materials/preview", items=refs)
    assert preview["ok"]
    content = preview["content"]
    assert all(v in content for v in ("42", "known A", "abstract A", "current summary"))
    assert "PRIVATE DISCUSSION" not in content and "old" not in content
    sid = post("/rooms", members=["codex", "claude"])["id"]
    send = f"/sessions/{sid}/send"
    assert not post(send, text="CHECK read", targets=["codex"], materials=refs)["ok"]
    assert post(send, text="CHECK read", targets=["codex"], materials=refs, digest=preview["digest"])["ok"]
    wait_idle(wb, sid)
    [reply] = replies(registry, sid)
    assert reply["member"] == "codex" and "current summary" in json.loads(reply["text"])["prompt"]
    event = next(e for e in store.events(registry, sid) if e["kind"] == "user")
    assert len(event["data"]["refs"]) == 2 and "abstract A" not in str(event["data"])
    registry.execute("UPDATE meeting_turns SET text='revised' WHERE room=? AND kind='summary'", (rid,))
    assert not post(send, text="CHECK read", targets=["codex"], materials=refs, digest=preview["digest"])["ok"]
    assert len(store.turns(registry, sid)) == 1
    assert "PRIVATE DISCUSSION" in post("/materials/preview", items=[{"kind": "discussion", "id": rid}])["content"]
    registry.execute("UPDATE meetings SET deleted='2026' WHERE id=?", (rid,))
    assert not post("/materials/preview", items=[{"kind": "discussion", "id": rid}])["ok"]
    assert client.get(WB+"/materials?kind=minutes").json()["items"] == []
    store.add_event(registry, sid, None, "tool", {"output": "SECRET TOOL LOG"})
    replay = materials.packet(config, registry, [{"kind": "history", "id": sid}])
    assert "SECRET TOOL LOG" not in replay["content"] and "CHECK read" in replay["content"]


def test_comparison_files_cannot_follow_links_or_traverse(local, config, tmp_path):
    _, post, _ = local
    saved = config.knowledge_dir / "comparisons"
    saved.mkdir(exist_ok=True, parents=True)
    (saved / "comparison.md").write_text("only this report")
    (tmp_path / "other.md").write_text("unrelated")
    if sys.platform != "win32":
        (saved / "bad.md").symlink_to(tmp_path / "other.md")
    good = {"kind": "comparison", "id": "comparison.md"}
    assert "only this report" in post("/materials/preview", items=[good])["content"]
    for bad in ("../other.md", "bad.md", str(tmp_path / "other.md")):
        assert not post("/materials/preview", items=[dict(good, id=bad)])["ok"]
    for items in ([], 1, [None], [good, good], [good] * 33, [{"kind": "paper", "id": True}]):
        assert not post("/materials/preview", items=items)["ok"]


def test_text_preview_and_tree_stay_inside_project(local, tmp_path):
    client, post, _ = local
    root = tmp_path / "source"
    root.mkdir()
    (root / "scripts").mkdir()
    (root / "scripts" / "例.rs").write_bytes(b"fn main() {}\n")
    (root / "doc.md").write_text("# Test\n\n<img src=x onerror=alert(1)><script>external()</script>")
    (root / "doc.html").write_text('<meta http-equiv=refresh content="0;url=https://invalid"><p>hello</p>'
                                    '<iframe src="https://invalid"></iframe><a href="/api/">click</a>')
    (root / "raw.bin").write_bytes(b"abc\0def")
    (root / "bad.txt").write_bytes(b"\xff")
    (root / "large.txt").write_bytes(b"a" * (512 * 1024 + 1))
    (root / ".env").write_text("secret")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "ignored.js").write_text("secret")
    (root / "link").symlink_to(root / "scripts", target_is_directory=True)
    (root / "outside").symlink_to(tmp_path, target_is_directory=True)
    pid = post("/projects", folders=[str(root)], engine="codex")["id"]
    url = f"{WB}/projects/{pid}"

    def preview(rel, folder=0):
        return client.get(url + "/preview", params={"rel": rel, "folder": folder})

    names = {r["name"] for r in client.get(url + "/files").json()["items"]}
    assert "scripts" in names and not names & {"link", "outside", ".env", "node_modules"}
    assert preview("scripts/例.rs").json()["text"] == "fn main() {}\n"
    markup = preview("doc.md").json()["html"]
    assert "<h1>Test</h1>" in markup and not any(s in markup for s in ("<img", "script", "external"))
    html = preview("doc.html").json()["html"]
    assert "<p>hello</p>" in html and "href" not in html and "invalid" not in html
    for name in ("raw.bin", "bad.txt", "large.txt"):
        assert not preview(name).json()["ok"]
    for path in ("../doc.md", "/doc.md", "doc.md\0", "link/例.rs", "outside/x", ".env",
                 "node_modules/ignored.js", "scripts", "scripts/../doc.md"):
        assert preview(path).status_code == 404
    assert preview("doc.md", -1).status_code == 404
    for path in ("..", "link", "outside", "node_modules"):
        assert client.get(url + "/files", params={"dir": path}).status_code == 404
    moved = root.rename(tmp_path / "moved")
    root.symlink_to(moved, target_is_directory=True)
    assert preview("doc.md").status_code == 404


def test_project_tool_scope_limits_and_conflicts(tmp_path):
    import os

    from papermap.workbench.host import ProjectTools

    root = tmp_path / "folder"
    root.mkdir()
    source = root / "notes.md"
    source.write_bytes(b"test\nsecond\n")
    (root / ".hidden").write_text("private")
    (root / "out").symlink_to(tmp_path)
    authorized = []

    def authorize(name, kind, args):
        authorized.append(kind)
        if args.get("content") == "replace":
            source.write_text("changed meanwhile")
        return True

    tools = ProjectTools([str(root)], {"PATH": os.defpath, "PYTHONUTF8": "1"}, authorize, lambda: True)
    read = "fs/read_text_file"
    write = "fs/write_text_file"
    for path in ["../other", ".hidden", "out/foo", str(tmp_path / "other"), "notes.md\0"]:
        for method in (read, write):
            with pytest.raises((ValueError, OSError)):
                tools.call(method, {"path": path, "content": "example"})
    for params in [{"cwd": str(tmp_path)}, {"env": [{"name": "PATH", "value": "/"}]}, {"args": [None]}]:
        with pytest.raises(ValueError):
            tools.call("terminal/create", {"command": sys.executable, **params})
    assert not authorized
    assert tools.call(read, {"path": "notes.md", "line": 2, "limit": 1}) == {"content": "second\n"}
    with pytest.raises(ValueError):
        tools.call(write, {"path": "notes.md", "content": "replace"})
    assert source.read_text() == "changed meanwhile"
    key = tools.call("terminal/create", {"command": sys.executable, "args": [
        "-c", "import sys; sys.stdout.write('文'*50000+'结束'); sys.exit(9)"], "outputByteLimit": 17})
    assert tools.call("terminal/wait_for_exit", key) == {"exitCode": 9, "signal": None}
    result = tools.call("terminal/output", key)
    assert result["truncated"] and result["output"] == "文文文结束"
    assert result["exitStatus"]["exitCode"] == 9
    tools.call("terminal/release", key)
    with pytest.raises(ValueError):
        tools.call("terminal/output", key)
    key = tools.call("terminal/create", {"command": sys.executable, "args": ["-c", "import time; time.sleep(20)"]})
    tools.call("terminal/kill", key)
    assert tools.call("terminal/wait_for_exit", key)["exitCode"] != 0
    tools.close()
    with pytest.raises(ValueError):
        tools.call(read, {"path": "notes.md"})


def test_stop_and_completion_share_one_cleanup_barrier(tmp_path):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import Mock

    from papermap.workbench.acp import AcpClient

    started, finish, second = threading.Event(), threading.Event(), threading.Event()
    tools = Mock()
    tools.close.side_effect = lambda: (started.set(), finish.wait(5))
    client = AcpClient([sys.executable, "-c", "import sys; sys.stdin.read()"], str(tmp_path))
    client.tools = tools
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(client.release_tools)
            try:
                assert started.wait(2)
                other = pool.submit(lambda: (second.set(), client.release_tools()))
                assert second.wait(2)
                with pytest.raises(TimeoutError):
                    other.result(timeout=0.1)
            finally:
                finish.set()
            first.result(timeout=2)
            other.result(timeout=2)
        tools.close.assert_called_once_with()
        assert client.tools is None
    finally:
        client.close()


def test_acp_host_needs_project_turn_and_user_decisions(local, registry, tmp_path):
    import os

    from .test_agent_rooms import wait_until

    _, post, bench = local
    root = tmp_path / "source"
    root.mkdir()
    pid = post("/projects", folders=[str(root)], engine="dsh", auto_approve=True)["id"]
    sid = post("/rooms", members=["dsh"], project=pid)["id"]
    tid = bench.send(sid, "HOST")
    wait_idle(bench, sid)
    assert "no host tools" in str(replies(registry, sid, tid))
    assert post(f"/projects/{pid}", coding=True)["ok"]

    def grant(title, decision="allow"):
        wait_until(lambda: bench.status(sid)["pending"])
        [eid] = bench.status(sid)["pending"]
        pending = next(e["data"] for e in store.events(registry, sid) if e["id"] == eid)
        assert title in pending["title"] and not pending.get("auto")
        assert bench.answer(sid, eid, decision)
        wait_until(lambda: eid not in bench.status(sid)["pending"])

    tid = bench.send(sid, "HOST FILE")
    grant("Write")
    grant("Read")
    grant("python")
    wait_idle(bench, sid)
    assert "exit 0 / fixture output" in str(replies(registry, sid, tid))
    assert (root / "test.py").exists()
    bench.undo(tid)
    assert not (root / "test.py").exists()
    tid = bench.send(sid, "HOST")
    grant("python", "deny")
    wait_idle(bench, sid)
    assert "command denied" in str(replies(registry, sid, tid))
    tid = bench.send(sid, "HOST HOLD")
    grant("python")
    wait_until(lambda: (root / "command.pid").exists() and (root / "command.pid").stat().st_size)
    child = int((root / "command.pid").read_text())
    bench.stop(sid)
    wait_idle(bench, sid, timeout=4)
    if os.name == "posix":
        with pytest.raises(ProcessLookupError):
            os.kill(child, 0)
    assert store.turn(registry, tid)["status"] == "cancelled"
    assert not bench.status(sid)["pending"]


def test_folderless_operator_on_text_agent_and_permission_reset(local, registry, tmp_path):
    from papermap.assistant import batches

    _, post, bench = local
    # Avoid shadowing the stdlib operator module on interpreters that load it lazily.
    script = tmp_path / "mock_library_agent.py"
    script.write_text('''import re,sys,json
s=sys.stdin.read()
m=re.search(r"PM_CALL_[a-f0-9]{8}",s)
if not m: print("no app access")
elif "PaperMap refused" in s: print("refused")
elif "PaperMap results" not in s: print(m[0],json.dumps({"read":[{"cmd":"list_papers"}]}))
else:
    assert "Sun2026" in s
    print(m[0],json.dumps({"plan":[{"cmd":"set_star","args":{"paper_ids":[1],"on":True}}],
                           "open":{"cmd":"open_paper","args":{"paper_id":1}}}))
''')
    key = post("/agents", action="save", name="Offline", base="text",
               command=script_command(script))["id"]
    registry.create_paper(title="Sun2026", status="done", card_json={})
    sid = post("/rooms", members=[key])["id"]
    url = f"/sessions/{sid}/send"
    for access in ("machine", "full"):
        assert not post(url, text="star", access=access)["ok"]
    for access in ("off", "read", "review", "full", "off"):
        r = post(url, text="star", access=access, confirmed=access)
        assert r["ok"]
        wait_idle(bench, sid)
        events = [e for e in store.events(registry, sid) if e["turn_id"] == r["turn"]]
        assert events[-1]["data"]["status"] == "done", events
        assert "PM_CALL_" not in str(events)
        sheets = [e["data"] for e in events if e["data"].get("sheet_id")]
        assert len(sheets) == int(access in ("review", "full"))
        if sheets:
            assert sheets[0]["open"]["url"] == "/?id=1"
            assert batches.get(registry, sheets[0]["sheet_id"])["status"] == ("done" if access == "full" else "pending")
        if access == "read":
            assert "refused" in str(events)
        if access == "off":
            assert "no app access" in str(events)
        if access != "off":
            assert bool(registry.get_paper(1)["starred"]) == (access == "full")
    assert not store.projects(registry)


def test_codex_persistent_and_local_grants_are_distinct(local, registry, monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    (tmp_path / "models_cache.json").write_text(json.dumps({"models": [
        {"slug": "basic", "visibility": "list", "supported_reasoning_levels": [{"effort": "low"}]},
        {"slug": "plus", "visibility": "list", "supported_reasoning_levels": [{"effort": "persistent"}]},
        {"slug": "secret", "visibility": "hide"}]}))
    _, post, bench = local
    sid = post("/rooms", members=["codex", "claude"])["id"]
    url = f"/sessions/{sid}"
    for model in ("basic", "secret", "plus"):
        resp = post(url + "/models", engine="codex", choices={"model": model, "reasoning_effort": "persistent"})
        assert resp["ok"] == (model == "plus")
    for mode in ("machine", "review"):
        resp = post(url + "/send", text="CHECK inspect", targets=["codex"], access=mode, confirmed=mode)
        wait_idle(bench, sid)
        data = json.loads(replies(registry, sid, resp["turn"])[0]["text"])
        assert "PM_CALL_" in data["prompt"] and data["config"] is None
        argv = data["argv"]
        assert argv[argv.index("--model") + 1] == "plus"
        assert 'model_reasoning_effort="persistent"' in argv
        assert ("danger-full-access" in argv) == (mode == "machine")
        assert ("read-only" in argv) == (mode == "review")


def test_operator_protocol_rejects_misrouted_commands():
    from papermap.assistant.core import CmdError
    from papermap.workbench import operator
    for data in ({"read": [{"cmd": "delete_papers"}]}, {"plan": [{"cmd": "list_papers"}]},
                 {"open": {"cmd": "set_star"}}, {"read": [{"cmd": "bad"}]}, {"read": [None]},
                 {"open": {"url": "https://example.com"}}, {"read": [{"cmd": "list_papers"}] * 9}):
        with pytest.raises(CmdError):
            operator.parse("CALL " + json.dumps(data), "CALL")
