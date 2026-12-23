"""Isolated control channel and lifecycle used by the Tauri desktop bundle."""
import json
import os
import socket
import threading
from contextlib import closing

import pytest

from papermap import __version__, desktop_service as service


@pytest.mark.parametrize("final", [b'{"type":"quit"}\n', b"not-json\n", b"[]\n", b""])
def test_event_stream_quit_invalid_json_and_host_loss(final):
    receiver, writer = socket.socketpair()
    with receiver, writer:
        channel = service.Channel(receiver)
        imports, focus = [], []
        thread = threading.Thread(target=channel.receive, args=(imports.append, focus.append), daemon=True)
        thread.start()
        writer.sendall(b'{"type":"focus","active":true}\n{"type":"focus","active":false}\n'
                       b'{"type":"import","paths":[34]}\n{"type":"import","paths":["a.pdf","b.pdf"]}\n' + final)
        writer.shutdown(socket.SHUT_WR)
        assert channel.stopping.wait(2)
        assert focus == [True, False]
        assert imports == [["a.pdf", "b.pdf"]]
        thread.join(timeout=2)
        assert not thread.is_alive()
        channel.close()


def test_startup_removes_one_use_control_credentials(monkeypatch):
    monkeypatch.setattr(service, "_channel", None)
    with closing(service._listen("localhost", 0)) as owner:
        owner.settimeout(2)
        monkeypatch.setenv("PAPERMAP_HOST_PORT", str(owner.getsockname()[1]))
        monkeypatch.setenv("PAPERMAP_HOST_KEY", "local-test")
        service.connect()
        with closing(service._channel), closing(owner.accept()[0]) as client:
            client.settimeout(2)
            assert service.connected()
            assert "PAPERMAP_HOST_KEY" not in os.environ and "PAPERMAP_HOST_PORT" not in os.environ
            with client.makefile("rb") as stream:
                assert json.loads(stream.readline()) == dict(type="hello", version=__version__, key="local-test")
                service._channel.send("toast", text="多行\n消息")
                assert json.loads(stream.readline()) == dict(type="toast", text="多行\n消息")


def test_service_owns_exclusive_loopback_listener_before_loading_library(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    with pytest.raises(ValueError):
        service._listen("0.0.0.0", 0)
    owner = Mock()
    monkeypatch.setattr(service, "_channel", owner)
    with closing(service._listen("127.0.0.1", 0)) as first:
        port = first.getsockname()[1]
        cfg = SimpleNamespace(web={"port": port, "host": "127.0.0.1"})
        args = SimpleNamespace(background=False)
        for existing in (True, False):
            probe = Mock(return_value=existing)
            monkeypatch.setattr(service, "_raise_existing", probe)
            assert service.run(args, cfg, "/") == (0 if existing else 1)
            assert owner.send.call_args.args[0] == ("existing" if existing else "error")
            probe.assert_called_once_with(f"http://127.0.0.1:{port}", False)


def test_desktop_window_switch_preserves_live_paper_and_guards_unsaved_edits():
    from pathlib import Path
    from .test_reader_navigation import run_js

    run_js(r"""
const assert = require("node:assert/strict"), vm = require("node:vm");
const script = require("node:fs").readFileSync(process.argv[1],"utf8");
const origin = "http://127.0.0.1:53101", visited = [], sent = [], warnings = [];
const document = { readyState:"loading", addEventListener() {} };
function host(own, top) {
  const location = {origin:own, pathname:"/", href:own + "/?id=7&q=paper", assign:x => visited.push(x)};
  const window = {pmToast:x => warnings.push(x), __TAURI_INTERNALS__:{
    invoke:async (_, {auth, action}) => {assert.equal(auth,"unit"); sent.push(action);}
  }};
  window.top = top ? window : {};
  vm.runInNewContext(script, {window, location, document, URL, __PM_ORIGIN__:origin, __PM_AUTH__:"unit"});
  return window;
}
(async () => {
  assert.equal(host(origin,false).pmDesktop,undefined);
  assert.equal(host("http://127.0.0.1:53102",true).pmDesktop,undefined);
  const win = host(origin,true), shell = win.pmDesktop;
  assert.equal(shell.engine,"tauri");
  let saves = 0;
  win.pmSaveBeforeQuit = () => {saves++; return false;};
  await shell.navigate(origin + "/");
  await shell.navigate("https://example.invalid/");
  assert.equal(saves,0);
  await shell.navigate(origin + "/settings");
  assert.equal(warnings.length,1);
  await shell.prepareQuit("attempt");
  assert.equal(sent[0].token,"attempt");
  assert.equal(sent[0].ok,false);
  let resolveSave;
  win.pmSaveBeforeQuit = () => new Promise(resolve => resolveSave = resolve);
  const first = shell.navigate(origin + "/settings");
  win.pmSaveBeforeQuit = async () => true;
  await shell.navigate(origin + "/?id=9");
  resolveSave(true); await first;
  assert.deepEqual(visited,[origin + "/?id=9"]);
  await shell.prepareQuit("final");
  assert.equal(sent[1].ok,true);
})().catch(err => {console.error(err); process.exitCode = 1;});
""", Path(__file__).parents[1] / "desktop/src/bridge.js")


def test_detached_window_keeps_dirty_edits_and_bounds_host_api():
    from pathlib import Path
    from .test_reader_navigation import run_js

    run_js(r"""
const assert = require("node:assert/strict"), vm = require("node:vm");
const script = require("node:fs").readFileSync(process.argv[1],"utf8");
const origin = "http://127.0.0.1:53101", sent = [], warnings = [];
function host(label) {
  const window = { t:t => t, pmToast:x => warnings.push(x), __TAURI_INTERNALS__:{
    invoke:async (_, {auth, action}) => {assert.equal(auth,"unit"); sent.push(action);return false;}
  }};
  window.top = window;
  vm.runInNewContext(script,{window, location:{origin},document:{readyState:"loading",addEventListener(){}},
      URL,__PM_ORIGIN__:origin,__PM_AUTH__:"unit",__PM_MACOS__:true,__PM_WINDOW__:label});
  return window;
}
(async () => {
  await host("main").pmDesktop.finishClose();
  assert.equal(sent.length,0);
  const win = host("memory");
  win.pmSaveBeforeQuit = () => false;
  await win.pmDesktop.finishClose();
  assert.equal(sent.length,0);
  win.pmSaveBeforeQuit = () => true;
  await win.pmDesktop.finishClose();
  assert.equal(sent[0].op,"close_after_save");
  const shell = host("reference-1").pmDesktop;
  assert.equal(await shell.api.open_reference("/reader/2?page=9"),false);
  assert.equal(sent[1].path,"/reader/2?page=9");
  assert.match(warnings.at(-1),/窗口/);
  await shell.api.open_memory("/memory?project=2");
  assert.equal(sent[2].op,"memory");
  assert.equal(typeof host("main").pmDesktop.api.terminal,"undefined");
  assert.equal(typeof shell.api.terminal,"undefined");
  const bench = host("workbench");
  await bench.pmDesktop.api.terminal({op:"read",id:"demo"});
  assert.equal(sent[3].op,"terminal");
  assert.equal(sent[3].request.id,"demo");
  bench.pmConfirmWorkbenchClose=()=>false;
  await bench.pmDesktop.finishClose();
  assert.equal(sent.length,4);
  bench.pmConfirmWorkbenchClose=()=>true;
  await bench.pmDesktop.finishClose();
  assert.equal(sent[4].op,"close_after_save");
})().catch(err => {console.error(err); process.exitCode = 1;});
""", Path(__file__).parents[1] / "desktop/src/bridge.js")
