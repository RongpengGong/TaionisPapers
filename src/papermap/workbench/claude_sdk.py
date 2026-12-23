"""Persistent Claude sessions, supervised outside PaperMap's Python environment."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from .acp import AcpError
from .process import Process, diagnostic

WORKER = Path(__file__).with_name("claude_worker.py")


def interpreter():
    root = Path.home() / ".local/share/papermap/claude-sdk"
    exe = root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if os.access(exe, os.X_OK) and any(root.glob("**/site-packages/claude_agent_sdk/__init__.py")):
        return str(exe)
    return None


def command(cli):
    python = interpreter()
    if python and Path(cli).name.lower() in ("claude", "claude.exe"):
        return [python, "-I", "-u", str(WORKER), cli]
    return None


class SdkClient:
    def __init__(self, argv, cwd, env, on_update, on_permission, *, choices, folders, coding, machine):
        self.proc = Process(argv, cwd, env)
        self.closed = threading.Event()
        self.update = on_update
        self.approve = on_permission
        self.folders = [Path(p).resolve() for p in folders]
        self.coding = bool(folders and coding)
        try:
            self.send({"project": bool(folders), "dirs": folders[1:], "coding": self.coding, "machine": machine,
                       "model": choices.get("model"), "effort": choices.get("reasoning_effort")})
        except Exception:
            self.close()
            raise

    def send(self, data):
        self.proc.send((json.dumps(data, ensure_ascii=False) + "\n").encode())

    def stderr_tail(self):
        return self.proc.stderr_tail()

    def close(self):
        self.closed.set()
        self.proc.terminate()

    def _allow(self, name, args):
        if not self.coding or not isinstance(args, dict) or name not in ("Read", "Glob", "Grep", "Edit", "Write", "Bash"):
            return False
        if name != "Bash":
            path = args.get("file_path") or args.get("path") or "."
            target = (self.folders[0] / path).resolve()
            if not any(target.is_relative_to(root) for root in self.folders):
                return False
        kind = "execute" if name == "Bash" else "edit" if name in ("Edit", "Write") else "read"
        return self.approve(name, kind, args)

    def prompt(self, sid, text):
        timer = threading.Timer(3600, self.close)
        timer.daemon = True
        timer.start()
        answered = False
        try:
            self.send({"query": text})
            for raw in self.proc.lines():
                frame = json.loads(raw)
                kind = frame["kind"]
                if kind == "permission":
                    self.send({"allow": self._allow(frame["name"], frame["args"])})
                elif kind == "tool":
                    self.update({"sessionUpdate": "tool_call", "toolCallId": frame["id"],
                                 "title": diagnostic(frame["name"] + " " + frame["hint"]), "status": "in_progress"})
                elif kind == "finished":
                    self.update({"sessionUpdate": "tool_call_update", "toolCallId": frame["id"],
                                 "status": "failed" if frame["failed"] else "completed",
                                 "content": {"type": "text", "text": diagnostic(frame["output"])}})
                elif kind == "error":
                    raise AcpError(diagnostic(frame["message"]))
                elif kind in ("text", "done"):
                    chunk = frame.get("text") or (frame.get("result") if not answered else "")
                    if chunk:
                        answered = True
                        self.update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": chunk}})
                    if kind == "done":
                        if not answered:
                            raise AcpError("Claude SDK returned no text")
                        return {"stopReason": "end_turn", "model": frame["model"], "usage": frame.get("usage")}
            raise AcpError(self.stderr_tail() or "Claude SDK stopped")
        finally:
            timer.cancel()
