"""工作台: snapshots and undo, the ACP session runner with a fake agent, permission policy, web routes (§20)."""
import json
import os
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from papermap import remote_web
from papermap.web.app import create_app
from papermap.workbench import engines, models, snapshot, store
from papermap.workbench.runner import Workbench, inside, request_paths

from .test_pipeline import make_pipeline
from .test_web import _token

FAKE = Path(__file__).parent / "fixtures" / "fake_acp_agent.py"


@pytest.fixture
def folders(tmp_path):
    a, b = tmp_path / "manuscript", tmp_path / "rawdata"
    a.mkdir()
    b.mkdir()
    (a / "draft.md").write_text("first draft\n", "utf-8")
    (a / "notes.txt").write_text("keep\n", "utf-8")
    (b / "table.csv").write_text("x,y\n1,2\n", "utf-8")
    return [str(a), str(b)]


@pytest.fixture
def bench(config, registry):
    config.raw["workbench"] = {"custom_command": f"{sys.executable} {FAKE}"}
    config.save()
    wb = Workbench(config, registry)
    yield wb
    wb.shutdown()


def wait_idle(wb, sid, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        if not wb.status(sid)["running"]:
            return
        time.sleep(0.05)
    raise AssertionError("turn did not finish")


def texts(registry, sid, kind="agent"):
    return [e["data"]["text"] for e in store.events(registry, sid) if e["kind"] == kind]


def test_snapshot_finds_changes_and_restores(tmp_path, folders):
    snap = tmp_path / "snap"
    m = snapshot.take(folders, snap)
    assert m["files"] == 3
    a = Path(folders[0])
    (a / "draft.md").write_text("second draft\n", "utf-8")
    (a / "new.md").write_text("added\n", "utf-8")
    (a / "notes.txt").unlink()
    got = {(c["rel"], c["change"]) for c in snapshot.changes(snap)}
    assert got == {("draft.md", "modified"), ("new.md", "added"), ("notes.txt", "deleted")}
    snapshot.restore(snap, [(0, "draft.md")])
    assert (a / "draft.md").read_text("utf-8") == "first draft\n"
    snapshot.restore(snap)
    assert (a / "notes.txt").read_text("utf-8") == "keep\n" and not (a / "new.md").exists()
    assert (snap / "undone" / "0" / "new.md").read_text("utf-8") == "added\n"  # not lost
    assert snapshot.changes(snap) == []


def test_snapshot_refuses_huge_folders(tmp_path, monkeypatch):
    big = tmp_path / "big"
    big.mkdir()
    for i in range(5):
        (big / f"{i}.txt").write_text("x")
    monkeypatch.setattr(snapshot, "MAX_FILES", 3)
    with pytest.raises(snapshot.TooLarge):
        snapshot.take([str(big)], tmp_path / "snap")


def test_projects_need_existing_folders(registry, folders, tmp_path):
    store.ensure_schema(registry)
    with pytest.raises(ValueError):
        store.create_project(registry, "x", [str(tmp_path / "missing")])
    with pytest.raises(ValueError):
        store.create_project(registry, "x", [])
    pid = store.create_project(registry, "", folders + [folders[0]])
    p = store.project(registry, pid)
    assert p["name"] == "manuscript" and p["folders"] == folders and p["auto_approve"]


def test_permission_paths_and_policy(folders):
    params = {"toolCall": {"locations": [{"path": folders[1] + "/out.csv"}],
                           "rawInput": {"file_path": folders[0] + "/a.md", "command": "rm -rf /"}}}
    assert request_paths(params) == sorted([str(Path(folders[1] + "/out.csv")), str(Path(folders[0] + "/a.md"))])
    assert inside(request_paths(params), folders)
    assert not inside(["/etc/hosts"], folders)
    assert not inside([folders[0] + "/../escape.txt"], folders)


def test_turn_writes_files_records_steps_and_undoes(config, registry, bench, folders):
    pid = store.create_project(registry, "paper", folders, engine="custom")
    sid = store.create_session(registry, pid, "custom")
    options = bench.connect(sid)
    assert options["agent"] == "fake-agent" and options["config"][0]["currentValue"] == "small"
    assert bench.set_option(sid, "model", "big")["choices"] == {"model": "big"}

    tid = bench.send(sid, "WRITE result.md hello")
    wait_idle(bench, sid)
    first = texts(registry, sid)[0]
    assert "PaperMap's workbench" in first  # the working rules go with the first request only
    t = store.turn(registry, tid)
    assert t["status"] == "done" and [(c["rel"], c["change"]) for c in t["changes"]] == [("result.md", "added")]
    tool = next(e for e in store.events(registry, sid) if e["kind"] == "tool")
    assert tool["data"]["status"] == "completed" and tool["data"]["output"] == "written"
    assert store.session(registry, sid)["title"] == "WRITE result.md hello"

    tid2 = bench.send(sid, "WRITE draft.md changed")
    wait_idle(bench, sid)
    assert any(x.startswith("ECHO:WRITE draft.md") for x in texts(registry, sid))  # no preamble the second time
    assert (Path(folders[0]) / "draft.md").read_text() == "changed"
    bench.undo(tid2, [(0, "draft.md")])
    assert (Path(folders[0]) / "draft.md").read_text() == "first draft\n"
    bench.undo(tid)  # back to before the first request
    assert not (Path(folders[0]) / "result.md").exists()
    with pytest.raises(ValueError):
        bench.send(sid, "   ")

    # A restarted agent hears a recap of the conversation.
    bench.close(sid)
    bench.send(sid, "WRITE again.md x")
    wait_idle(bench, sid)
    assert any("Earlier in this conversation" in e["data"].get("text", "") or "ECHO:You are working" in
               e["data"].get("text", "") for e in store.events(registry, sid) if e["kind"] == "agent")
    assert store.session(registry, sid)["options"]["choices"] == {"model": "big"}  # re-applied


def test_permissions_inside_are_automatic_outside_ask_the_user(config, registry, bench, folders, tmp_path):
    pid = store.create_project(registry, "p", folders, engine="custom")
    sid = store.create_session(registry, pid, "custom")
    target = Path(folders[1]) / "second-folder.txt"
    bench.send(sid, f"ASK {target}")
    wait_idle(bench, sid)
    perm = next(e for e in store.events(registry, sid) if e["kind"] == "permission")
    assert perm["data"]["auto"] and target.read_text() == "asked"

    outside = tmp_path / "outside.txt"
    bench.send(sid, f"ASK {outside}")
    end = time.time() + 10
    while not bench.status(sid)["pending"] and time.time() < end:
        time.sleep(0.05)
    eid = bench.status(sid)["pending"][0]
    assert bench.answer(sid, eid, "no")
    wait_idle(bench, sid)
    assert not outside.exists() and texts(registry, sid)[-1] == "refused"
    perm = store.events(registry, sid)
    assert any(e["kind"] == "permission" and e["data"].get("decision") == "no" for e in perm)

    store.update_project(registry, pid, auto_approve=False)  # now even inside asks
    bench.send(sid, f"ASK {Path(folders[0]) / 'x.txt'}")
    while not bench.status(sid)["pending"]:
        time.sleep(0.05)
    bench.answer(sid, bench.status(sid)["pending"][0], "yes")
    wait_idle(bench, sid)
    assert (Path(folders[0]) / "x.txt").exists()


def test_stop_cancels_the_turn(config, registry, bench, folders):
    pid = store.create_project(registry, "p", folders, engine="custom")
    sid = store.create_session(registry, pid, "custom")
    tid = bench.send(sid, "SLOW")
    time.sleep(0.3)
    with pytest.raises(ValueError):
        bench.send(sid, "again")  # one request at a time
    bench.stop(sid)
    wait_idle(bench, sid)
    assert store.turn(registry, tid)["status"] == "cancelled"


def test_agent_can_query_the_library(config, registry, bench, folders):
    registry.create_paper(title="A paper", status="done", card_json={})
    pid = store.create_project(registry, "p", folders, engine="custom")
    sid = store.create_session(registry, pid, "custom")
    bench.send(sid, "QUERY")
    try:
        wait_idle(bench, sid, timeout=60)
    except AssertionError:
        raise AssertionError("turn did not finish: %r" % [dict(e) for e in store.events(registry, sid)][-6:])
    assert texts(registry, sid)[-1].endswith("papers=1")


def test_missing_engine_is_reported(config, registry, folders):
    config.raw["workbench"] = {"custom_command": ""}
    wb = Workbench(config, registry)
    pid = store.create_project(registry, "p", folders, engine="custom")
    sid = store.create_session(registry, pid, "custom")
    wb.send(sid, "hello")
    wait_idle(wb, sid)
    assert any(e["kind"] == "error" for e in store.events(registry, sid))
    wb.shutdown()


def test_engine_environment(config):
    env = engines.environment(config, "dsh")
    shim = engines.shim_dir(config)
    shim_name = "papermap.cmd" if os.name == "nt" else "papermap"
    assert env["PATH"].split(os.pathsep)[0] == str(shim) and (shim / shim_name).exists()
    config.raw["llm"] = {"provider": "deepseek", "api_key": "sk-test"}
    assert engines.environment(config, "dsh")["DEEPSEEK_API_KEY"] in ("sk-test", __import__("os").environ.get("DEEPSEEK_API_KEY"))
    assert "DEEPSEEK_API_KEY" not in engines.environment(config, "agy") or __import__("os").environ.get("DEEPSEEK_API_KEY")


def test_web_routes_and_phone_is_kept_out(config, registry, folders):
    config.raw["workbench"] = {"custom_command": f"{sys.executable} {FAKE}"}
    pipe, _ = make_pipeline(config, registry)
    app = create_app(config, registry, pipe)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        assert "wb_project" in c.get("/workbench").text
        tok = _token(c)
        assert not c.post("/api/workbench/projects", json={"csrf": tok, "folders": ["/no/such/dir"]}).json()["ok"]
        pid = c.post("/api/workbench/projects", json={"csrf": tok, "folders": folders, "engine": "custom"}).json()["id"]
        files = c.get(f"/api/workbench/projects/{pid}/files?folder=0").json()["items"]
        assert {f["name"] for f in files} == {"draft.md", "notes.txt"}
        assert c.get(f"/api/workbench/projects/{pid}/files?folder=0&dir=..").status_code == 404
        sid = c.post(f"/api/workbench/projects/{pid}/sessions", json={"csrf": tok}).json()["id"]
        assert c.post(f"/api/workbench/sessions/{sid}/connect", json={"csrf": tok}).json()["ok"]
        assert c.post(f"/api/workbench/sessions/{sid}/send", json={"csrf": tok, "text": "WRITE draft.md v2"}).json()["ok"]
        bench = app.state.workbench
        wait_idle(bench, sid)
        data = c.get(f"/api/workbench/sessions/{sid}").json()
        tid = data["turns"][0]["id"]
        diff = c.get(f"/api/workbench/turns/{tid}/diff?folder=0&rel=draft.md").json()
        assert diff["kind"] == "text" and "-first draft" in diff["diff"] and "+v2" in diff["diff"]
        assert c.get(f"/api/workbench/sessions/{sid}?after={data['rev']}").json()["events"] == []
        assert c.post(f"/api/workbench/turns/{tid}/undo", json={"csrf": tok}).json()["restored"] == 1
        assert c.post("/api/workbench/projects", json={"folders": folders}).status_code in (400, 403)  # no csrf
        assert c.post(f"/api/workbench/projects/{pid}/delete", json={"csrf": tok}).json()["ok"]
        assert Path(folders[0], "draft.md").exists()  # deleting a project never touches the folders
    for path in ("/workbench", "/api/workbench/projects", "/api/workbench/sessions/1/send"):
        assert remote_web.denied(path)


DSH_MODELS = [{"id": "model", "type": "select", "currentValue": '["deepseek-official","deepseek-v4-flash"]', "options": [
    {"group": "deepseek-official", "name": "DeepSeek", "options": [{"value": '["deepseek-official","deepseek-v4-flash"]', "name": "flash"}]},
    {"group": "deepseek-account", "name": "DeepSeek Account", "options": [{"value": '["deepseek-account","deepseek-flash"]', "name": "Flash"}]}]}]


def test_engine_defaults_avoid_the_keyless_official_route():
    assert engines.defaults("dsh", DSH_MODELS, {}) == {"model": '["deepseek-account","deepseek-flash"]'}
    assert engines.defaults("dsh", DSH_MODELS, {"DEEPSEEK_API_KEY": "sk"}) == {}
    assert engines.defaults("agy", DSH_MODELS, {}) == {}


def test_project_model_choice_is_listed_saved_and_applied(config, registry, bench, folders):
    listed = bench.engine_options("custom", folders[0])
    assert [o["id"] for o in listed["config"]] == ["model"] and listed["defaults"] == {}
    assert bench.engine_options("custom") is listed  # cached
    pid = store.create_project(registry, "p", folders, engine="custom", choices={"model": "big", "": "x"})
    assert store.project(registry, pid)["choices"] == {"model": "big"}
    sid = store.create_session(registry, pid, "custom")
    assert bench.connect(sid)["config"][0]["currentValue"] == "big"
    store.update_project(registry, pid, choices={"model": "small"})
    sid2 = store.create_session(registry, pid, "custom")
    assert bench.connect(sid2)["config"][0]["currentValue"] == "small"
    bench.set_option(sid2, "model", "big")  # this conversation's own pick wins after a restart
    bench.close(sid2)
    assert bench.connect(sid2)["config"][0]["currentValue"] == "big"


def test_codex_public_catalog_refresh_and_exclusions(config, bench, folders, tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("PAPERMAP_CONFIG", "private")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "private")
    binary = tmp_path / "codex"
    payload = {"models": [
        {"slug": "one", "visibility": "list", "supported_reasoning_levels": [{"effort": "high"}]},
        {"slug": "two", "visibility": "list", "supported_reasoning_levels": [{"effort": "low"}]},
        {"slug": "private", "visibility": "hide"}, {"slug": "--invalid", "visibility": "list"}]}
    log = tmp_path / "calls"
    binary.write_text(f"""#!{sys.executable}
import os,sys
if sys.argv[1:] == ["--version"]:
    print("codex-cli 0.179.0")
    sys.exit(0)
if sys.argv[1:] == ["login", "status"]:
    print("Logged in with test account")
    sys.exit(0)
assert sys.argv[1:] == ['debug','models']
assert not sys.stdin.read()
assert 'PAPERMAP_CONFIG' not in os.environ and 'ANTHROPIC_API_KEY' not in os.environ
with open({str(log)!r},'a') as f: print(os.getcwd(),file=f)
print({json.dumps(payload)!r})
""")
    # Windows does not invoke a shebang. Use the same interpreter as the test suite.
    capture = models.capture

    def capture_fixture(argv, *args, **kwargs):
        assert argv[0] == str(binary)
        return capture([sys.executable, *argv], *args, **kwargs)

    monkeypatch.setattr(models, "capture", capture_fixture)
    monkeypatch.setattr(engines, "_find", lambda k: str(binary) if k == "codex" else None)
    config.raw["workbench"] = {"profiles": {"local_123456789abc": {"base": "codex", "label": "Role"}}}
    row = bench.engine_options("codex", folders[0])
    assert row["source"] == "live" and row["count"] == 2
    assert row is bench.engine_options("local_123456789abc")
    with pytest.raises(ValueError):
        engines.validate_choices(row["config"], {"model": "one", "reasoning_effort": "low"})
    assert len(log.read_text().splitlines()) == 1
    assert log.read_text().strip() != folders[0] and not Path(log.read_text().strip()).exists()
    config.raw["excluded_models"] = ["provider|ONE"]
    filtered = bench.engine_options("codex")
    assert filtered["config"][1]["levels"] == {"two": ["low"]}
    with pytest.raises(ValueError):
        engines.validate_choices(filtered["config"], {"model": "one"})
    info = bench.catalog.refresh()
    assert info["codex"]["count"] == 1 and info["local_123456789abc"] == info["codex"]
    assert info["codex"]["path"] == str(binary) and info["codex"]["version"] == "0.179.0"
    assert info["codex"]["login"] is True and "test account" not in str(info)
    assert len(log.read_text().splitlines()) == 2
    config.raw["excluded_models"].append("two")
    assert bench.engine_options("codex")["error"] == "excluded"
    config.raw["excluded_models"] = []
    assert bench.engine_options("codex")["count"] == 2
    monkeypatch.setattr(models, "TTL", 0)
    bench.engine_options("codex")
    assert len(log.read_text().splitlines()) == 3


@pytest.mark.parametrize("detail,kind", [
    ("Not logged in", "login"), ("error: unrecognized subcommand 'models'", "outdated"),
    ("failed: Authorization: Bearer sk-do-not-expose", "command"), ("timed out", "timeout"),
])
def test_model_errors_and_codex_cache(bench, tmp_path, monkeypatch, detail, kind):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(engines, "_find", lambda name: None)
    assert bench.engine_options("codex")["error"] == "missing"
    monkeypatch.setattr(engines, "_find", lambda name: "/fake/codex")
    monkeypatch.setattr(models, "capture", lambda *args: (5, "", detail))
    row = bench.engine_options("codex")
    assert row["error"] == kind and row["count"] == 0
    if kind == "command":
        assert row["exit"] == 5 and "do-not-expose" not in str(row)
    if kind == "outdated":
        assert row["minimum"] == "0.122.0"
    (tmp_path / "models_cache.json").write_text('{"models":[{"slug":"cache","visibility":"list"}]}')
    row = bench.catalog.options("codex", refresh=True)
    assert row["source"] == "cache" and row["count"] == 1 and row["error"] == kind


def test_claude_sdk_and_fallback(bench, monkeypatch, tmp_path):
    monkeypatch.setattr(models.claude_sdk, "command", lambda _: None)
    monkeypatch.setattr(engines, "_find", lambda name: "/fake/" + name)
    monkeypatch.setattr(models, "_sdk", lambda *_: None)
    row = bench.engine_options("claude")
    assert (row["error"], row["source"], row["count"]) == ("sdk", "aliases", 3)
    monkeypatch.setattr(models, "_sdk", lambda *_: tmp_path / "sdk.mjs")

    def capture(args, where, env, timeout):
        assert args[0] == "/fake/node" and args[-1] == engines.argv(bench.config, "claude")[0]
        assert "supportedModels()" in args[-3] and "yield " not in args[-3]
        return 0, json.dumps([{"value": "opus", "supportedEffortLevels": ["xhigh"]},
                              {"value": "haiku", "displayName": "Haiku"}]), ""

    monkeypatch.setattr(models, "capture", capture)
    row = bench.catalog.options("claude", refresh=True)
    assert row["source"] == "live" and row["config"][1]["levels"] == {"opus": ["xhigh"], "haiku": []}
    with pytest.raises(ValueError):
        engines.validate_choices(row["config"], {"model": "haiku", "reasoning_effort": "xhigh"})


def test_agy_quick_catalog_and_acp_authority(bench, monkeypatch):
    monkeypatch.setattr(engines, "_find", lambda name: "/fake/agy")
    monkeypatch.setattr(models, "capture", lambda *args: (0, "Fetching...\nmodel-a-low\tA low\nmodel-a-low\tA", ""))
    row = bench.engine_options("agy")
    assert row["count"] == 1 and len(row["config"]) == 1
    cfg = [{"id": "model", "options": [{"value": "model-a"}]},
           {"id": "thought_level", "category": "thought_level", "options": [{"value": "low"}]}]
    assert models.acp_choices("agy", cfg, {"model": "model-a-low"}) == {"model": "model-a", "thought_level": "low"}
    with pytest.raises(models.AcpError):
        models.acp_choices("agy", cfg, {"model": "model-b-low"})


def test_exclusions_cover_grouped_routes_and_connected_acp(config, bench, registry):
    config.raw["excluded_models"] = ["deepseek-v4-flash", "big"]
    options = models.filtered(config, DSH_MODELS)
    assert engines._values(options[0]) == [("deepseek-account", '["deepseek-account","deepseek-flash"]')]
    assert engines.defaults("dsh", options, {}) == {"model": '["deepseek-account","deepseek-flash"]'}
    sid = store.create_session(registry, store.chat_project(registry), "custom")
    bench.connect(sid)
    assert bench.engine_options("custom", sid=sid)["source"] == "session"
    with pytest.raises(models.AcpError):
        bench.set_option(sid, "model", "big")
    with pytest.raises(ValueError):
        bench.select_models(sid, "custom", {"model": "big"})


def test_detection_prefers_user_install_with_minimal_or_bundled_path(config, tmp_path, monkeypatch):
    user = tmp_path / ".local/bin"
    bundled = tmp_path / "Desktop.app/Contents/MacOS"
    name = "codex.exe" if os.name == "nt" else "codex"
    for folder in (bundled, user):
        folder.mkdir(parents=True)
        (folder / name).touch(mode=0o755)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for path in (str(bundled), os.defpath):
        monkeypatch.setenv("PATH", path)
        assert engines.argv(config, "codex")[0] == str(user / name)


def test_diagnostics_do_not_start_custom_commands_or_leak_account_details(config, bench, monkeypatch):
    calls = []

    def capture(args, where, env, timeout):
        calls.append(args)
        assert "PAPERMAP_CONFIG" not in env
        if args[1] == "--version":
            return 0, "2.1.353 (Claude Code)", ""
        assert args[1:] == ["auth", "status", "--json"]
        return 1, '{"loggedIn":false,"email":"private@example.com"}', ""

    monkeypatch.setattr(engines, "_find", lambda k: "/fake/claude" if k == "claude" else None)
    monkeypatch.setattr(models, "capture", capture)
    data = bench.catalog.scan()
    assert data["claude"] == {"path": "/fake/claude", "version": "2.1.353", "login": False}
    assert data["custom"]["path"] == sys.executable
    assert len(calls) == 2 and "example.com" not in str(data) and str(FAKE) not in str(data)


def test_workbench_model_routes_require_csrf(config, registry, monkeypatch):
    monkeypatch.setattr(engines, "_find", lambda _: None)
    pipe, _ = make_pipeline(config, registry)
    with TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765") as client:
        csrf = _token(client)
        for action in ("refresh", "diagnostics"):
            path = "/api/workbench/engines/" + action
            assert client.post(path, json={}).status_code in (400, 403)
            assert client.post(path, json={"csrf": csrf}).json()["models"] == {}
            assert remote_web.denied(path)
        row = client.post("/api/workbench/engines/codex/options", json={"csrf": csrf}).json()
        assert row["error"] == "missing"


def test_custom_acp_label_follows_interface_language(config):
    config.raw["appearance"] = {"language": "en"}
    assert engines.spec(config, "custom")["label"] == "Custom ACP command"
    config.raw["appearance"]["language"] = "de"
    assert engines.spec(config, "custom")["label"] == "Eigener ACP-Befehl"


def test_antigravity_exclusions_apply_to_combined_and_session_ids(config):
    config.raw["excluded_models"] = ["model-a", "model-b-low"]
    quick = models._agy("model-a-high\tA high\nmodel-b-low\tB low\nmodel-b-high\tB high")
    assert engines._values(models.filtered(config, quick, agy_quick=True)[0]) == [("", "model-b-high")]
    active = [{"id": "model", "currentValue": "model-b"},
              {"id": "thought_level", "category": "thought_level", "currentValue": "low"}]
    with pytest.raises(models.AcpError):
        models.check_current(config, active, "agy")
    active[1]["currentValue"] = "high"
    models.check_current(config, active, "agy")
