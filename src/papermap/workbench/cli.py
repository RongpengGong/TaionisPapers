"""One-shot Codex / Claude Code JSON streams adapted to the same visible events as ACP.

The prompt only travels over stdin. We deliberately ignore reasoning blocks, hooks,
arbitrary metadata and raw file reads. Command results are bounded and redacted.
"""
from __future__ import annotations

import json
import threading
from collections.abc import Callable
from contextlib import suppress

from .acp import AcpError
from .process import Process, diagnostic


def token_estimate(usage):
    if not isinstance(usage, dict):
        return {}
    # A CLI may aggregate several model calls. Never label this as a context reading.
    counts = [usage.get(k, 0) for k in ("input_tokens", "cache_read_input_tokens",
                                       "cache_creation_input_tokens", "output_tokens")]
    if all(type(n) is int and n >= 0 for n in counts) and sum(counts):
        return {"used": sum(counts), "estimated": True}
    return {}


class CliClient:
    def __init__(self, engine: str, argv: list[str], cwd: str, env: dict, on_update: Callable[[dict], None],
                 *, on_permission: Callable | None = None):
        self.engine = engine
        self.proc = Process(argv, cwd, env)
        self.closed = threading.Event()
        self._emit = on_update
        self._permission = on_permission
        self._interactive = engine == "claude" and "--input-format" in argv and "--permission-prompt-tool" in argv
        self._shell_calls = set()
        self._completed = False
        self._partial = False
        self._answered = False
        self._failure = ""
        self._seen = set()
        self._model = ""
        self._usage = {}

    def stderr_tail(self):
        return self.proc.stderr_tail()

    def close(self):
        self.closed.set()
        self.proc.terminate()

    def cancel(self, _sid):
        self.close()

    def _message(self, text):
        if text and isinstance(text, str):
            self._emit({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}})
            self._answered = True

    def _tool(self, tid, title, done, failed=False, output=""):
        if not tid:
            return
        status = "failed" if failed else "completed" if done else "in_progress"
        self._emit({"sessionUpdate": "tool_call_update" if tid in self._seen else "tool_call",
                    "toolCallId": tid, "title": diagnostic(str(title))[:240], "status": status,
                    "content": {"type": "text", "text": diagnostic(output)} if output else None})
        self._seen.add(tid)

    def _codex(self, event):
        kind = event.get("type")
        if kind == "turn.completed":
            self._usage = token_estimate(event.get("usage"))
            self._completed = True
        elif kind == "turn.failed" or kind == "error":
            err = event.get("error") or event
            self._failure = diagnostic(err.get("message", "") if isinstance(err, dict) else err)
        elif kind in {"item.completed", "item.started", "item.updated"}:
            item = event.get("item") or {}
            itype, done = item.get("type"), kind == "item.completed"
            if itype == "agent_message" and done:
                self._message(("\n\n" if self._answered else "") + str(item.get("text") or ""))
            elif itype in {"command_execution", "mcp_tool_call", "file_change", "web_search", "collab_tool_call"}:
                title = item.get("tool") or item.get("command") or itype
                output = ""
                if itype == "command_execution" and done:
                    code = item.get("exit_code")
                    output = (f"exit {code}\n" if code is not None else "") + str(item.get("aggregated_output") or "")
                if itype == "file_change":
                    title = ", ".join(str(c.get("path", "")) for c in item.get("changes") or [] if isinstance(c, dict))
                self._tool(item.get("id"), title or itype, done,
                           item.get("status") == "failed" or item.get("exit_code") not in (0, None), output)
            elif itype == "todo_list":
                self._emit({"sessionUpdate": "plan", "entries": [
                    {"content": i.get("text"), "status": "completed" if i.get("completed") else "pending"}
                    for i in item.get("items") or [] if isinstance(i, dict)]})

    def _send_json(self, msg):
        self.proc.send((json.dumps(msg, ensure_ascii=False) + "\n").encode())

    def _control(self, event):
        rid = event.get("request_id")
        request = event.get("request") or {}
        if not isinstance(request, dict) or not rid:
            raise AcpError("invalid tool request")
        args, name = request.get("input"), request.get("tool_name")
        allowed = False
        if (self._permission and request.get("subtype") == "can_use_tool" and isinstance(args, dict)
                and name in {"Read", "Glob", "Grep", "Edit", "Write", "Bash"}):
            kind = "execute" if name == "Bash" else "edit" if name in {"Edit", "Write"} else "read"
            allowed = self._permission(name, kind, args)
        reply = ({"behavior": "allow", "updatedInput": args} if allowed else
                 {"behavior": "deny", "message": "Permission not granted. Stop this action."})
        self._send_json({"type": "control_response", "response": {
            "subtype": "success", "request_id": rid, "response": reply}})

    def _claude(self, event):
        kind = event.get("type")
        if kind == "control_request" and self._interactive:
            self._control(event)
        elif kind == "system" and event.get("subtype") == "init":
            self._model = str(event.get("model") or "")[:120]
        elif kind == "stream_event":
            change = event.get("event") or {}
            if change.get("type") == "message_start":
                self._partial = False
            delta = change.get("delta") or {}
            if delta.get("type") == "text_delta" and delta.get("text"):
                self._partial = True
                self._message(delta["text"])
        elif kind in {"assistant", "user"}:
            if kind == "assistant":
                self._usage = token_estimate((event.get("message") or {}).get("usage"))
            for part in (event.get("message") or {}).get("content") or []:
                if not isinstance(part, dict):
                    continue
                tag = part.get("type")
                if tag == "text" and kind == "assistant" and not self._partial:
                    self._message(part.get("text"))
                elif tag == "tool_use":
                    tool, tid = part.get("name") or "tool", part.get("id")
                    args = part.get("input") or {}
                    if tool == "Bash":
                        self._shell_calls.add(tid)
                    hint = args.get("command") or args.get("file_path") or args.get("path") or ""
                    self._tool(tid, (tool + " " + str(hint)).strip(), False)
                elif tag == "tool_result":
                    tid = part.get("tool_use_id")
                    content = part.get("content") or ""
                    if isinstance(content, list):
                        content = "\n".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
                    self._tool(tid, "", True, part.get("is_error"), content if tid in self._shell_calls else "")
            self._partial = False
        elif kind == "result":
            rows = event.get("modelUsage")
            if self._usage and isinstance(rows, dict):
                row = rows.get(self._model) or (next(iter(rows.values())) if len(rows) == 1 else None)
                if isinstance(row, dict):
                    self._usage["limit"] = row.get("contextWindow")
            if event.get("is_error") or event.get("subtype") not in ("success", None):
                self._failure = diagnostic(event.get("result") or event.get("errors") or event.get("subtype"))
            else:
                if not self._answered:
                    self._message(event.get("result"))
                self._completed = True

    def prompt(self, _sid: str, text: str) -> dict:
        if self.closed.is_set():
            raise AcpError("the agent stopped")
        timer = threading.Timer(3600, self.close)
        timer.daemon = True
        timer.start()
        try:
            if self._interactive:
                self._send_json({"type": "user", "message": {"role": "user", "content": text}})
            else:
                self.proc.send((text + "\n").encode(), finish=True)
            for raw in self.proc.lines():
                if self.engine == "text":
                    self._message(raw.decode("utf-8", "replace"))
                    self._completed = True
                    continue
                try:
                    event = json.loads(raw)
                except (ValueError, RecursionError):
                    continue
                if isinstance(event, dict):
                    if self.engine == "codex":
                        self._codex(event)
                    else:
                        self._claude(event)
                        if self._interactive and event.get("type") == "result":
                            with suppress(OSError, ValueError):
                                self.proc.send(b"", finish=True)
                            break
            code = self.proc.wait()
            if code or not self._completed or not self._answered:
                raise AcpError(self._failure or self.stderr_tail() or f"agent returned no complete reply (exit {code})")
            return {"stopReason": "end_turn", "model": self._model, "usage": self._usage}
        except (OSError, ValueError) as exc:
            raise AcpError(diagnostic(str(exc))) from None
        finally:
            timer.cancel()
            self.close()
