"""A small Agent Client Protocol (ACP) client over a subprocess's stdio.

PaperMap is the client: it starts the agent (DeepSeek Harness, Antigravity …),
opens a session in the user's folder, sends prompts, receives ``session/update``
notifications, and answers ``session/request_permission`` through a callback.
Only a project with an explicit coding grant advertises host file and command
tools. They are bound to a single active turn and require separate approvals.
"""
from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from contextlib import suppress
from typing import Any

from .host import ProjectTools
from .process import Process, diagnostic

log = logging.getLogger(__name__)

PROTOCOL_VERSION = 1


class AcpError(Exception):
    """The agent failed, answered with an error, or went away."""

    def __init__(self, message: str, code: int | None = None, data: Any = None):
        super().__init__(message)
        self.code = code
        self.data = data


class _Pending:
    def __init__(self):
        self.done = threading.Event()
        self.result = None
        self.error: AcpError | None = None


class AcpClient:
    def __init__(self, argv: list[str], cwd: str, env: dict[str, str] | None = None, *,
                 on_update: Callable[[dict], None] | None = None,
                 on_permission: Callable[[dict], dict] | None = None, allow_tools: bool = False):
        self.allow_tools = allow_tools
        self.tools: ProjectTools | None = None
        self._release_lock = threading.Lock()
        self.session = ""
        self._serving = threading.BoundedSemaphore(16)
        self.on_update = on_update or (lambda params: None)
        self.on_permission = on_permission or (lambda params: {"outcome": {"outcome": "cancelled"}})
        self._lock = threading.Lock()
        self._next = 0
        self._pending: dict[int, _Pending] = {}
        try:
            self.proc = Process(argv, cwd, env)
        except OSError as exc:
            raise AcpError(f"could not start {argv[0]}: {exc}") from None
        self.closed = threading.Event()
        threading.Thread(target=self._read, name="acp-read", daemon=True).start()

    # ------------------------------------------------------------------ wire
    def _send(self, frame: dict) -> None:
        data = (json.dumps({"jsonrpc": "2.0", **frame}, ensure_ascii=False) + "\n").encode()
        with self._lock:
            try:
                self.proc.send(data)
            except (OSError, ValueError):
                raise AcpError("the agent is no longer running") from None

    def stderr_tail(self) -> str:
        return self.proc.stderr_tail()

    def _read(self):
        try:
            for line in self.proc.lines():
                try:
                    frame = json.loads(line)
                except ValueError:
                    continue  # agents sometimes log to stdout; ignore non-JSON lines
                if not isinstance(frame, dict):
                    continue
                if "method" in frame:
                    if "id" in frame:
                        if self._serving.acquire(blocking=False):
                            threading.Thread(target=self._serve, args=(frame, self.tools), daemon=True).start()
                        else:
                            self._send({"id": frame["id"], "error": {"code": -32000, "message": "too many requests"}})
                    elif frame["method"] == "session/update":
                        try:
                            self.on_update(frame.get("params") or {})
                        except Exception:  # noqa: BLE001 - never kill the reader
                            log.exception("workbench update handler failed")
                    continue
                pending = self._pending.pop(frame.get("id"), None)
                if pending is None:
                    continue
                err = frame.get("error")
                if isinstance(err, dict):
                    pending.error = AcpError(str(err.get("message") or "agent error"), err.get("code"), err.get("data"))
                else:
                    pending.result = frame.get("result")
                pending.done.set()
        except (OSError, ValueError) as exc:
            log.debug("agent pipe closed: %s", diagnostic(str(exc)))
        finally:
            self.proc.terminate()
            self.closed.set()
            for pending in list(self._pending.values()):
                pending.error = AcpError("the agent stopped")
                pending.done.set()
            self._pending.clear()

    def _serve(self, frame: dict, tools: ProjectTools | None):
        """Requests from the agent to us."""
        method, params = frame["method"], frame.get("params") or {}
        try:
            if method == "session/request_permission":
                reply = {"result": self.on_permission(params)}
            elif (self.allow_tools and tools and self.session and params.get("sessionId") == self.session
                  and method.startswith(("fs/", "terminal/"))):
                try:
                    reply = {"result": tools.call(method, params)}
                except (OSError, ValueError, TypeError) as exc:
                    reply = {"error": {"code": -32000, "message": diagnostic(str(exc)) or "not permitted"}}
            else:
                reply = {"error": {"code": -32601, "message": f"{method} is not supported by PaperMap"}}
        except Exception:  # noqa: BLE001
            log.exception("workbench tool handler failed")
            reply = {"error": {"code": -32000, "message": "request failed"}}
        finally:
            self._serving.release()
        with suppress(AcpError):
            self._send({"id": frame["id"], **reply})

    # ------------------------------------------------------------------ calls
    def request(self, method: str, params: dict, timeout: float | None = 120) -> Any:
        with self._lock:
            self._next += 1
            rid = self._next
        pending = _Pending()
        self._pending[rid] = pending
        if self.closed.is_set():
            self._pending.pop(rid, None)
            raise AcpError("the agent is no longer running")
        try:
            self._send({"id": rid, "method": method, "params": params})
        except AcpError:
            self._pending.pop(rid, None)
            raise
        if not pending.done.wait(timeout):
            self._pending.pop(rid, None)
            raise AcpError(f"{method} timed out")
        if pending.error:
            raise pending.error
        return pending.result if isinstance(pending.result, dict) else {}

    def notify(self, method: str, params: dict) -> None:
        self._send({"method": method, "params": params})

    def initialize(self, *, timeout=60) -> dict:
        init = self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION, "clientInfo": {"name": "PaperMap", "version": "1"},
            "clientCapabilities": {"fs": {"readTextFile": self.allow_tools, "writeTextFile": self.allow_tools},
                                   "terminal": self.allow_tools},
        }, timeout=timeout)
        if init.get("protocolVersion") != PROTOCOL_VERSION:
            raise AcpError("the agent speaks another ACP version")
        return init

    def new_session(self, cwd: str, mcp_servers: list | None = None, *, timeout=120) -> dict:
        session = self.request("session/new", {"cwd": cwd, "mcpServers": mcp_servers or []}, timeout=timeout)
        if not isinstance(session.get("sessionId"), str):
            raise AcpError("the agent did not open a session")
        self.session = session["sessionId"]
        return session

    def set_option(self, session_id: str, config_id: str, value: str) -> dict:
        return self.request("session/set_config_option",
                            {"sessionId": session_id, "configId": config_id, "value": value}, timeout=60)

    def prompt(self, session_id: str, text: str) -> dict:
        """Blocks until the turn ends; updates arrive through ``on_update`` meanwhile."""
        return self.request("session/prompt", {"sessionId": session_id, "prompt": [{"type": "text", "text": text}]},
                            timeout=3600)

    def cancel(self, session_id: str) -> None:
        with suppress(AcpError):
            self.notify("session/cancel", {"sessionId": session_id})

    def release_tools(self):
        # Stop and prompt completion can race. Both must wait until the last write and
        # command cleanup have finished before computing the undo snapshot.
        with self._release_lock:
            tools, self.tools = self.tools, None
            if tools:
                tools.close()

    def close(self) -> None:
        self.release_tools()
        self.proc.terminate()
        self.closed.set()
