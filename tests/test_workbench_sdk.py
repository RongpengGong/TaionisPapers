"""Offline SDK bridge, permission boundaries and session reuse."""
import sys
import threading
import time

import pytest

from papermap.workbench import claude_sdk, engines
from papermap.workbench.acp import AcpError

from .test_agent_rooms import replies, room, wb  # noqa: F401
from .test_workbench import wait_idle


@pytest.fixture
def worker(tmp_path):
    p = tmp_path / "bridge.py"
    p.write_text("""import json, sys, time
args = json.loads(input())
def emit(kind, **fields):
    print(json.dumps(dict(kind=kind, **fields)),flush=True)
for i,line in enumerate(sys.stdin):
    text=json.loads(line)['query']
    if text=='wait':
        emit('text',text='waiting')
        time.sleep(20)
    if text=='ask':
        emit('permission',name='Bash',args={'command':'pytest'})
        emit('text',text=str(json.loads(input())['allow']))
    else:
        emit('text',text='part-')
        emit('text',text=str(i))
    emit('done',result='must not duplicate',model=args.get('model') or 'demo',usage={'used':12,'limit':500})
""")
    return [sys.executable, str(p)]


@pytest.mark.parametrize("permit", [False, True])
def test_sdk_stream_approval_limits_and_stop(tmp_path, worker, permit):
    events = []
    got = threading.Event()

    def update(event):
        events.append(event["content"]["text"])
        if events[-1] == "waiting":
            got.set()

    c = claude_sdk.SdkClient(worker, str(tmp_path), engines.environment(None, "", library=False),
                             update, lambda *_: permit, choices={"model": "sonnet", "reasoning_effort": "high"},
                             folders=[str(tmp_path)], coding=True, machine=False)
    try:
        assert c.prompt("", "ask")["model"] == "sonnet"
        assert not c._allow("Write", {"file_path": "../outside"})
        c.prompt("", "second")
        assert events == [str(permit), "part-", "1"]
        stopper = threading.Thread(target=lambda: (got.wait(2), c.close()))
        stopper.start()
        start = time.monotonic()
        with pytest.raises(AcpError):
            c.prompt("", "wait")
        stopper.join(3)
        assert got.is_set() and time.monotonic() - start < 5
    finally:
        c.close()


def test_sdk_session_survives_only_unchanged_access(wb, registry, monkeypatch, worker):  # noqa: F811
    monkeypatch.setattr(claude_sdk, "command", lambda _: worker)
    sid = room(registry, "claude")
    for i in range(2):
        tid = wb.send(sid, "hello")
        wait_idle(wb, sid)
        assert replies(registry, sid, tid)[0]["text"] == f"part-{i}"
    wb.invalidate([sid])
    tid = wb.send(sid, "new")
    wait_idle(wb, sid)
    assert replies(registry, sid, tid)[0]["text"] == "part-0"
