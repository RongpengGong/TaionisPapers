"""A tiny ACP agent for workbench tests. Behaviour depends on words in the prompt:
WRITE name text  -> writes name in the working directory
ASK /abs/path    -> asks permission to write that path, writes it only if allowed
SLOW             -> streams until cancelled
QUERY            -> runs `papermap query papers --json` and reports the paper count
Every reply starts with ECHO:<first 60 chars of the prompt> so tests can see what was sent."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time

lock = threading.Lock()
cancelled = threading.Event()
waiting = {}
client_calls = {}
capabilities = {}
next_id = [1000]


def send(frame):
    with lock:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", **frame}) + "\n")
        sys.stdout.flush()


def update(sid, upd):
    send({"method": "session/update", "params": {"sessionId": sid, "update": upd}})


def say(sid, text):
    update(sid, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}})


def ask(sid, path):
    next_id[0] += 1
    rid = next_id[0]
    ev = threading.Event()
    waiting[rid] = [ev, None]
    send({"id": rid, "method": "session/request_permission", "params": {
        "sessionId": sid, "toolCall": {"toolCallId": "t-ask", "title": "write outside", "rawInput": {"file_path": path}},
        "options": [{"optionId": "yes", "name": "Allow", "kind": "allow_once"},
                    {"optionId": "no", "name": "Reject", "kind": "reject_once"}]}})
    ev.wait(30)
    return waiting.pop(rid)[1]


def client_call(sid, method, **args):
    next_id[0] += 1
    rid = next_id[0]
    ev = threading.Event()
    client_calls[rid] = [ev, None]
    send({"id": rid, "method": method, "params": {"sessionId": sid, **args}})
    assert ev.wait(10)
    response = client_calls.pop(rid)[1]
    return response.get("result") if "result" in response else {"failure": True}


def host(sid, words):
    if not capabilities.get("terminal"):
        say(sid, "no host tools")
        return
    assert capabilities["fs"]["writeTextFile"] and capabilities["fs"]["readTextFile"]
    assert client_call("unrelated", "fs/read_text_file", path="test.py").get("failure")
    path = os.path.abspath("test.py")
    if "FILE" in words:
        response = client_call(sid, "fs/write_text_file", path=path, content="print('fixture output')\n")
        if response.get("failure"):
            say(sid, "write denied")
            return
        response = client_call(sid, "fs/read_text_file", path=path, line=1, limit=1)
        say(sid, "read " + response.get("content", "denied"))
    args = ["test.py"] if "FILE" in words else ["-c", "print('fixture output')"]
    if "HOLD" in words:
        args = ["-c", "import time,os;open('command.pid','w').write(str(os.getpid()));time.sleep(60)"]
    response = client_call(sid, "terminal/create", command=sys.executable, args=args, cwd=os.getcwd())
    if not response.get("terminalId"):
        say(sid, "command denied")
        return
    key = response["terminalId"]
    status = client_call(sid, "terminal/wait_for_exit", terminalId=key)
    output = client_call(sid, "terminal/output", terminalId=key)
    say(sid, "exit " + str(status.get("exitCode")) + " / " + output.get("output", ""))
    client_call(sid, "terminal/release", terminalId=key)


def prompt(rid, params):
    sid = params["sessionId"]
    text = params["prompt"][0]["text"]
    cancelled.clear()
    say(sid, "ECHO:" + text[:60].replace("\n", " ") + "\n")
    words = text.split("---")[-1].split()
    if "HOST" in words:
        host(sid, words)
    if "WRITE" in words:
        i = words.index("WRITE")
        name, body = words[i + 1], words[i + 2]
        update(sid, {"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "write", "kind": "edit",
                     "status": "in_progress", "rawInput": {"file_path": os.path.join(os.getcwd(), name)}})
        with open(name, "w") as f:
            f.write(body)
        update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed",
                     "content": [{"type": "content", "content": {"type": "text", "text": "written"}}]})
        say(sid, "wrote " + name)
    if "ASK" in words:
        path = words[words.index("ASK") + 1]
        outcome = ask(sid, path)
        if outcome and outcome.get("outcome") == "selected" and outcome.get("optionId") == "yes":
            with open(path, "w") as f:
                f.write("asked")
            say(sid, "allowed")
        else:
            say(sid, "refused")
    if "QUERY" in words:
        exe = shutil.which("papermap") or "papermap"  # finds papermap.cmd on Windows
        try:
            out = subprocess.run([exe, "query", "--json", "papers"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=40)
            say(sid, "papers=%d" % len(json.loads(out.stdout)["items"]))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            say(sid, "query failed: %s %s" % (exc, getattr(locals().get("out"), "stderr", "")[-300:]))
    if "SLOW" in words:
        for _ in range(200):
            if cancelled.is_set():
                send({"id": rid, "result": {"stopReason": "cancelled"}})
                return
            say(sid, ".")
            time.sleep(0.05)
    send({"id": rid, "result": {"stopReason": "end_turn"}})


for line in sys.stdin:
    frame = json.loads(line)
    method = frame.get("method")
    if method is None:  # a reply to our permission request
        if frame.get("id") in client_calls:
            client_calls[frame["id"]][1] = frame
            client_calls[frame["id"]][0].set()
        if frame.get("id") in waiting:
            waiting[frame["id"]][1] = (frame.get("result") or {}).get("outcome")
            waiting[frame["id"]][0].set()
        continue
    if method == "initialize":
        capabilities = frame["params"]["clientCapabilities"]
        send({"id": frame["id"], "result": {"protocolVersion": 1, "agentInfo": {"name": "fake-agent"},
                                            "agentCapabilities": {}}})
    elif method == "session/new":
        send({"id": frame["id"], "result": {"sessionId": "s-1", "configOptions": [
            {"id": "model", "name": "Model", "type": "select", "currentValue": "small",
             "options": [{"value": "small", "name": "Small"}, {"value": "big", "name": "Big"}]}]}})
    elif method == "session/set_config_option":
        p = frame["params"]
        send({"id": frame["id"], "result": {"configOptions": [
            {"id": "model", "name": "Model", "type": "select", "currentValue": p["value"],
             "options": [{"value": "small", "name": "Small"}, {"value": "big", "name": "Big"}]}]}})
    elif method == "session/prompt":
        threading.Thread(target=prompt, args=(frame["id"], frame["params"]), daemon=True).start()
    elif method == "session/cancel":
        cancelled.set()
    elif "id" in frame:
        send({"id": frame["id"], "error": {"code": -32601, "message": "unknown"}})
