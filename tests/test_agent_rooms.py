"""Offline agent runtime, record migration, explicit dispatch, isolation, replay and recovery."""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from papermap import native_core, remote_web
from papermap.web.app import create_app
from papermap.workbench import engines, process, snapshot, store
from papermap.workbench.runner import Workbench

from .test_pipeline import make_pipeline
from .test_web import _token
from .test_workbench import FAKE, wait_idle

CLI = FAKE.with_name("fake_cli_agent.py")


def script_command(script):
    quote = subprocess.list2cmdline if os.name == "nt" else shlex.join
    return quote([sys.executable, str(script)])


def local_agents(monkeypatch, config):
    """Replace the executables only, so the real adapters still construct and use their full argv."""
    monkeypatch.setenv("PAPERMAP_TEST_SECRET", "private-bridge-token")
    monkeypatch.setattr(engines, "_find", lambda name: sys.executable if name in {"codex", "claude", "dsh", "agy"} else None)
    real = engines.argv
    config.raw["workbench"] = {"custom_command": script_command(FAKE)}

    def fake(cfg, key, **options):
        if key not in {"codex", "claude", "dsh", "agy", "custom"}:
            return real(cfg, key, **options)
        if key in ("codex", "claude"):
            return [sys.executable, str(CLI), *real(cfg, key, **options)[1:]]
        return [sys.executable, str(FAKE)]

    monkeypatch.setattr(engines, "argv", fake)


@pytest.fixture
def wb(config, registry, monkeypatch):
    local_agents(monkeypatch, config)
    instance = Workbench(config, registry)
    yield instance
    instance.shutdown()


def room(db, *keys, pid=None):
    return store.create_session(db, pid or store.chat_project(db), keys[0], members=list(keys))


def replies(db, sid, tid=None):
    return [e["data"] for e in store.events(db, sid) if e["kind"] == "agent" and (not tid or e["turn_id"] == tid)]


def wait_until(check, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return
        time.sleep(0.02)
    raise AssertionError("event did not arrive")


def test_legacy_sessions_stay_readable_and_restored_projects_stay_detached(registry, tmp_path, config):
    registry.conn.executescript(store.SCHEMA)
    registry.execute("INSERT INTO wb_projects(name,created_at,updated_at) VALUES ('old','1','2')")
    registry.execute("INSERT INTO wb_sessions(project_id,engine,title,created_at,updated_at) VALUES (1,'dsh','2025','1','2')")
    tid = store.start_turn(registry, 1, "saved draft")
    store.add_event(registry, 1, tid, "agent", {"text": "old response"})
    store.add_event(registry, 1, tid, "permission", {"pending": True})
    store.add_event(registry, 1, tid, "delivery", {"member": "dsh", "status": "running"})
    instance = Workbench(config, registry)
    try:
        assert store.session(registry, 1)["members"] == ["dsh"]
        assert store.sessions(registry)[0]["title"] == "2025"
        assert store.turn(registry, tid)["status"] == "interrupted"
        assert replies(registry, 1) == [{"text": "old response"}]
        assert not store.events(registry, 1)[1]["data"]["pending"]
        assert store.events(registry, 1)[2]["data"]["status"] == "interrupted"
        assert store.chat_project(registry) != 1
        with pytest.raises(ValueError):
            instance.send(1, "no folders available")
    finally:
        instance.shutdown()


def test_group_sends_to_explicit_members_only_and_keeps_stdin_and_cwd_private(wb, registry):
    assert process.backend() == ("Rust" if native_core.engine() else "Python")
    sid = room(registry, "codex", "claude", "dsh")
    with pytest.raises(ValueError):
        wb.send(sid, "do not broadcast")
    for invalid in (["custom"], ["codex", "codex"], [], [123], "codex", ["../tool"]):
        with pytest.raises(ValueError):
            wb.send(sid, "reject", invalid)
    tid = wb.send(sid, 'CHECK 题目与摘要 $(ignore) "x"', ["codex", "claude"])
    wait_idle(wb, sid)
    assert store.turn(registry, tid)["status"] == "done"
    answers = replies(registry, sid)
    assert len(answers) == 2
    checks = {a["member"]: json.loads(a["text"]) for a in answers}
    assert set(checks) == {"codex", "claude"}
    assert checks["codex"]["cwd"] != checks["claude"]["cwd"]
    assert store.projects(registry) == []
    for key, check in checks.items():
        assert check["config"] is check["secret"] is None
        assert not Path(check["cwd"]).exists()
        assert "题目与摘要" not in repr(check["argv"]) and "题目与摘要" in check["prompt"]
        assert "No library access" in check["prompt"]
        assert "@" + engines.ENGINES[key]["label"] in check["prompt"]
        assert not any("bypass" in s for s in check["argv"])
    assert "read-only" in checks["codex"]["argv"]
    assert "--safe-mode" in checks["claude"]["argv"]
    assert "INTERNAL-HIDDEN" not in str(store.events(registry, sid))
    assert store.turn(registry, tid)["snapshot"] is None


def test_replay_is_bounded_and_only_contains_public_messages_in_the_same_room(wb, registry):
    sid = room(registry, "codex", "claude")
    other = room(registry, "codex")
    old = store.start_turn(registry, other, "other")
    store.add_event(registry, other, old, "user", {"text": "OTHER-ROOM"})
    old = store.start_turn(registry, sid, "same")
    store.add_event(registry, sid, old, "user", {"text": "earlier choice"})
    store.add_event(registry, sid, old, "agent", {"member": "codex", "text": "prior result"})
    for kind in ("permission", "tool", "error", "thought"):
        store.add_event(registry, sid, old, kind, {"text": "NOT-SHARED"})
    tid = wb.send(sid, "CHECK next", ["claude"])
    wait_idle(wb, sid)
    [answer] = replies(registry, sid, tid)
    prompt = json.loads(answer["text"])["prompt"]
    assert "prior result" in prompt and "earlier choice" in prompt
    assert "NOT-SHARED" not in prompt and "OTHER-ROOM" not in prompt
    assert answer["member"] == "claude"


def test_failed_member_keeps_other_answer_and_redacts_errors(wb, registry, monkeypatch):
    from papermap.workbench import cli

    original = cli.CliClient.prompt

    def split(self, sid, prompt):
        return original(self, sid, "FAIL" if self.engine == "codex" else "ECHO hello")

    monkeypatch.setattr(cli.CliClient, "prompt", split)
    sid = room(registry, "codex", "claude")
    tid = wb.send(sid, "review", ["codex", "claude"])
    wait_idle(wb, sid)
    assert store.turn(registry, tid)["status"] == "error"
    rows = store.events(registry, sid)
    assert "sk-secret-test-value" not in repr(rows) and "offline test error" in repr(rows)
    assert replies(registry, sid) == [{"member": "claude", "text": "hello"}]
    assert {e["data"]["member"]: e["data"]["status"] for e in rows if e["kind"] == "delivery"} == {
        "codex": "error", "claude": "done"}


@pytest.mark.parametrize("task", ["TRUNCATE", "WRONG"])
def test_no_success_when_stream_is_incomplete(wb, registry, task):
    sid = room(registry, "codex")
    tid = wb.send(sid, task)
    wait_idle(wb, sid)
    assert store.turn(registry, tid)["status"] == "error"
    assert not wb.status(sid)["connected"]


def test_stop_does_not_cancel_another_conversation(wb, registry):
    sid = room(registry, "codex", "claude")
    other = room(registry, "claude")
    tid = wb.send(sid, "SLOW", ["codex", "claude"])
    wait_until(lambda: len(wb.status(sid)["active"]) == 2)
    with pytest.raises(ValueError):
        wb.invalidate([sid])
    tid2 = wb.send(other, "ECHO independent")
    wb.stop(sid)
    wait_idle(wb, sid, timeout=4)
    wait_idle(wb, other, timeout=4)
    assert not wb.status(sid)["connected"]
    assert store.turn(registry, tid)["status"] == "cancelled"
    assert store.turn(registry, tid2)["status"] == "done"
    assert replies(registry, other)[0]["text"] == "independent"


def test_project_writes_snapshot_undo_and_preserves_later_edits(wb, registry, tmp_path):
    project = tmp_path / "folder"
    project.mkdir()
    pid = store.create_project(registry, "test", [project], engine="codex", auto_approve=True)
    sid = room(registry, "codex", pid=pid)
    first = wb.send(sid, "WRITE revision")
    wait_idle(wb, sid)
    path = project / "response.md"
    assert path.read_text("utf-8") == "revision"
    user_file = project / "unrelated.md"
    user_file.write_text("later")
    wb.undo(first)
    assert user_file.read_text() == "later" and not path.exists()
    second = wb.send(sid, "WRITE draft")
    wait_idle(wb, sid)
    path.write_text("manual revision")
    with pytest.raises(ValueError):
        wb.undo(second)
    assert path.read_text() == "manual revision"


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
def test_stop_reaps_a_cli_helper_and_excludes_nested_projects(wb, registry, tmp_path):
    project = tmp_path / "folder"
    child = project / "child"
    child.mkdir(parents=True)
    pid = store.create_project(registry, "test", [project], engine="codex")
    other = store.create_project(registry, "nested", [child], engine="codex")
    sid = room(registry, "codex", pid=pid)
    sid2 = room(registry, "codex", pid=other)
    tid = wb.send(sid, "SPAWN")
    wait_until(lambda: (project / "helper.pid").exists())
    helper = int((project / "helper.pid").read_text())
    with pytest.raises(ValueError):
        wb.send(sid2, "WRITE conflict")
    wb.stop(sid)
    wait_idle(wb, sid, timeout=4)
    assert store.turn(registry, tid)["status"] == "cancelled"

    def gone():
        try:
            os.kill(helper, 0)
            return False
        except ProcessLookupError:
            return True

    wait_until(gone)
    wb.send(sid2, "WRITE no conflict")
    wait_idle(wb, sid2)
    assert (child / "response.md").read_text() == "no conflict"


def test_rejects_access_without_a_snapshot_and_empty_or_overlapping_paths(wb, registry, tmp_path, config, monkeypatch):
    folder = tmp_path / "project"
    folder.mkdir()
    sub = folder / "test"
    sub.mkdir()
    (sub / "base.txt").write_text("test")
    for folders in ([folder, sub], [tmp_path], [config.data_dir]):
        pid = store.create_project(registry, "avoid overlap", folders)
        sid = room(registry, "custom", pid=pid)
        with pytest.raises(ValueError):
            wb.send(sid, "WRITE should-not-exist.md test")
    monkeypatch.setattr(snapshot, "MAX_FILES", 0)
    pid = store.create_project(registry, "no backup", [folder])
    sid = room(registry, "custom", pid=pid)
    tid = wb.send(sid, "WRITE should-not-exist.md test")
    wait_idle(wb, sid)
    assert store.turn(registry, tid)["status"] == "error"
    assert not (folder / "should-not-exist.md").exists()
    assert not wb.status(sid)["connected"]


def test_reading_revision_pages_does_not_skip_an_older_changed_event(wb, registry):
    sid = room(registry, "claude")
    first = store.add_event(registry, sid, None, "agent", {"text": "old"})
    for i in range(10):
        store.add_event(registry, sid, None, "agent", {"text": str(i)})
    first_page, rev, more = store.event_page(registry, sid, 0, 3)
    assert more and len(first_page) == 3
    store.update_event(registry, sid, first, {"text": "new"})
    found = {row["id"]: row["data"]["text"] for row in first_page}
    while more:
        rows, rev, more = store.event_page(registry, sid, rev, 3)
        found.update({row["id"]: row["data"]["text"] for row in rows})
    assert found[first] == "new" and len(found) == 11
    assert rev == store.last_rev(registry, sid)


def test_no_hidden_launch_or_library_grants_on_open_and_group_edits_require_csrf(config, registry, monkeypatch, tmp_path):
    local_agents(monkeypatch, config)
    config.raw["workbench"]["custom_command"] = "unused-private-command"
    pipe, _ = make_pipeline(config, registry)
    app = create_app(config, registry, pipe)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        tok = _token(client)
        page = client.get("/workbench?win=1").text
        assert 'id="wb-contacts"' in page and 'id="wb-group"' in page and 'id="ai_fab"' not in page
        home = client.get("/").text
        group = home.split('data-nav-group="ai"', 1)[1].split('</details>', 1)[0]
        assert home.count('href="/workbench"') == 1
        assert group.index('href="/workbench"') < group.index('href="/meetings"')
        assert 'data-nav-group="ai" open data-here' in client.get("/workbench").text
        assert "unused-private-command" not in page
        assert client.get("/api/workbench/inbox?refresh=true").json()["sessions"] == []
        assert client.post("/api/workbench/rooms", json={"members": ["claude"]}).status_code in (400, 403)
        for members in ([], ["../../sh"], ["codex", "codex"]):
            assert not client.post("/api/workbench/rooms", json={"csrf": tok, "members": members}).json()["ok"]
        create = client.post("/api/workbench/rooms", json={"csrf": tok, "members": ["codex"]}).json()
        assert create["ok"] and not store.project(registry, create["project"])["library_access"]
        sid = create["id"]
        dest = f"/api/workbench/sessions/{sid}"
        assert client.post(dest + "/edit", json={}).status_code in (400, 403)
        assert client.post(dest + "/edit", json={"csrf": tok, "title": "组会", "members": ["codex", "claude"]}).json()["ok"]
        assert store.session(registry, sid)["members"] == ["codex", "claude"]
        assert not app.state.workbench.live
        assert not client.post(dest + "/send", json={"csrf": tok, "text": "don't broadcast"}).json()["ok"]
        posted = client.post(dest + "/send", json={"csrf": tok, "text": "ECHO hello", "targets": ["claude"]}).json()
        assert posted["ok"]
        wait_idle(app.state.workbench, sid)
        [reply] = replies(registry, sid)
        assert reply == {"member": "claude", "text": "hello"}
        project = tmp_path / "folder"
        project.mkdir()
        pid = client.post("/api/workbench/projects", json={"csrf": tok, "folders": [str(project)]}).json()["id"]
        at = store.project(registry, pid)
        assert not at["library_access"] and not at["auto_approve"]
        assert client.post(dest + "/edit", json={"csrf": tok, "project": pid}).json()["ok"]
        assert store.session(registry, sid)["project_id"] == pid
        assert client.post(dest + "/delete", json={"csrf": tok}).json()["ok"]
    for path in ("/workbench", "/api/workbench/rooms", "/api/workbench/inbox", "/api/workbench/sessions/2/edit"):
        assert remote_web.denied(path)


def test_unconfigured_and_broken_custom_commands_are_inert(config, tmp_path):
    for wrong in ("", '"unterminated', str(tmp_path / "missing")):
        config.raw["workbench"] = {"custom_command": wrong}
        assert engines.argv(config, "custom") is None
        assert not next(a for a in engines.available(config) if a["id"] == "custom")["ready"]


def test_relay_is_finite_ordered_and_requires_explicit_opt_in(wb, registry):
    sid = room(registry, "codex", "claude", "dsh")
    with pytest.raises(ValueError):
        wb.send(sid, "CHECK @dsh", ["claude"], relay=True)
    tid = wb.send(sid, "CHECK @dsh", ["claude", "codex"], relay=True)
    wait_idle(wb, sid)
    first, second = replies(registry, sid, tid)
    assert first["member"] == "claude" and second["member"] == "codex"
    assert "sequential handoff" not in json.loads(first["text"])["prompt"]
    prompt = json.loads(second["text"])["prompt"]
    assert "sequential handoff" in prompt and '"author": "Claude Code"' in prompt
    other = room(registry, "codex", "claude")
    tid = wb.send(other, "CHECK independent", ["codex", "claude"])
    wait_idle(wb, other)
    assert all("sequential handoff" not in json.loads(e["text"])["prompt"] for e in replies(registry, other, tid))


def test_relay_does_not_send_an_incomplete_answer_to_the_next_member(wb, registry):
    sid = room(registry, "codex", "claude")
    tid = wb.send(sid, "TRUNCATE", ["codex", "claude"], relay=True)
    wait_idle(wb, sid)
    assert store.turn(registry, tid)["status"] == "error"
    deliveries = [e["data"]["status"] for e in store.events(registry, sid) if e["kind"] == "delivery"]
    assert deliveries == ["error", "skipped"]
    assert len(replies(registry, sid)) == 1


def test_agent_code_permissions_commands_and_undo(wb, registry, tmp_path):
    project = tmp_path / "source"
    project.mkdir()
    pid = store.create_project(registry, "test", [project], engine="claude", auto_approve=True)
    sid = room(registry, "claude", pid=pid)
    assert not store.project(registry, pid)["coding"]
    tid = wb.send(sid, "CHECK default")
    wait_idle(wb, sid)
    readonly = json.loads(replies(registry, sid, tid)[0]["text"])["argv"]
    assert readonly[readonly.index("--tools") + 1] == "Read,Glob,Grep"
    store.update_project(registry, pid, coding=True)
    file = project / "checked.txt"
    for choice in ("deny", "allow", "stop"):
        tid = wb.send(sid, "SHELL fixture-only")
        wait_until(lambda: wb.status(sid)["pending"])
        [eid] = wb.status(sid)["pending"]
        event = next(e["data"] for e in store.events(registry, sid) if e["id"] == eid)
        assert event["command"] and "fixture-only" in event["input"] and not event.get("auto")
        assert not file.exists()
        if choice == "stop":
            wb.stop(sid)
            wait_idle(wb, sid)
            assert not wb.answer(sid, eid, "allow")
            assert not file.exists()
            continue
        assert wb.answer(sid, eid, choice)
        wait_idle(wb, sid)
        [reply] = replies(registry, sid, tid)
        assert reply["text"] == ("approved" if choice == "allow" else "declined")
        tool = next(e["data"] for e in store.events(registry, sid) if e["kind"] == "tool" and e["turn_id"] == tid)
        assert "fixture-only" in tool["title"] and "offline output" in tool["output"]
        assert "test-token" not in tool["output"]
        assert file.exists() == (choice == "allow")
        if file.exists():
            wb.undo(tid)
            assert not file.exists()
    for raw in ("x" * 1700, "token=abc", "test\u202ehidden"):
        tid = wb.send(sid, "SHELL " + raw)
        wait_idle(wb, sid)
        assert not file.exists() and replies(registry, sid, tid)[0]["text"] == "declined"
    sid = room(registry, "codex", pid=pid)
    tid = wb.send(sid, "COMMAND")
    wait_idle(wb, sid)
    tool = next(e["data"] for e in store.events(registry, sid) if e["kind"] == "tool" and e["turn_id"] == tid)
    assert tool["status"] == "failed" and "exit 13" in tool["output"] and "secret-here" not in tool["output"]
