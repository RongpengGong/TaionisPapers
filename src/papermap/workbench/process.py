"""Bounded line transport. Use the signed Rust extension when bundled, including for ACP."""
from __future__ import annotations

import os
import re
import signal
import subprocess
import threading
import time
from contextlib import suppress

from .. import native_core

MAX_FRAME = 4 * 1024 * 1024
# A remote CLI can echo its environment or HTTP headers in a diagnostic.
_SECRET = re.compile(r"(?i)\b(?:bearer\s+|sk-|[\w-]*(?:api_key|token|password|secret|authorization)[\"']?\s*[:=]\s*[\"']?)(?:bearer\s+)?[^\s,;\"']+")


def diagnostic(message: str) -> str:
    return _SECRET.sub("[redacted]", str(message)[:3500])[:1500]


def backend() -> str:
    return "Rust" if hasattr(native_core.engine(), "AgentProcess") else "Python"


class _Compat:
    """Same wire contract for source installs without the native module."""

    def __init__(self, argv, cwd, env):
        self._child = subprocess.Popen(
            argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=os.name == "posix",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        self.pid = self._child.pid
        self._lock = threading.Lock()
        self._code = None

    def send(self, data: bytes, finish: bool) -> None:
        self._child.stdin.write(data)
        self._child.stdin.flush()
        if finish:
            self._child.stdin.close()

    def readline(self, error: bool) -> bytes:
        stream = self._child.stderr if error else self._child.stdout
        data = stream.readline(MAX_FRAME + 1)
        if len(data) > MAX_FRAME:
            raise OSError("agent frame exceeds 4 MiB")
        return data

    def read_chunk(self, error: bool) -> bytes:
        stream = self._child.stderr if error else self._child.stdout
        return stream.read1(16384)

    def _group(self) -> None:
        if os.name == "posix":
            with suppress(OSError):
                os.killpg(self.pid, signal.SIGKILL)

    def poll(self):
        with self._lock:
            if self._code is None:
                self._code = self._child.poll()
                if self._code is not None:
                    self._group()
            return self._code

    def terminate(self):
        with self._lock:
            if self._code is None:
                self._group()
                with suppress(OSError):
                    self._child.kill()
                self._code = self._child.wait(timeout=3)


def command_process(argv, cwd, env):
    """Raw, bounded reads for ACP client terminals; no shell, profile or stdin."""
    cls = getattr(native_core.engine(), "AgentProcess", _Compat)
    if not hasattr(cls, "read_chunk"):
        cls = _Compat
    child = cls(argv, cwd, env)
    try:
        child.send(b"", True)
    except OSError:
        child.terminate()
        raise
    return child


class Process:
    """Drain stderr independently, and reap a dead CLI even if its helpers inherited the pipes."""

    def __init__(self, argv: list[str], cwd: str, env: dict | None):
        cls = getattr(native_core.engine(), "AgentProcess", _Compat)
        self.proc = cls(argv, cwd, dict(os.environ) if env is None else env)
        self._stderr = []
        self._done = threading.Event()
        self._err_thread = threading.Thread(target=self._drain, daemon=True, name="agent-stderr")
        self._err_thread.start()
        self._watcher = threading.Thread(target=self._watch, daemon=True, name="agent-reaper")
        self._watcher.start()

    def _watch(self):
        while not self._done.wait(0.35):
            if self.proc.poll() is not None:
                self._done.set()

    def _drain(self):
        try:
            while line := self.proc.readline(True):
                self._stderr.append(diagnostic(line.decode("utf-8", "replace").rstrip())[:500])
                del self._stderr[:-8]
        except (OSError, ValueError) as exc:
            self._stderr.append(diagnostic(str(exc)))
            self.terminate()

    def stderr_tail(self) -> str:
        return "\n".join(self._stderr[-8:])[-1500:]

    def send(self, data, finish=False):
        self.proc.send(data, finish)

    def lines(self):
        while line := self.proc.readline(False):
            yield line

    def exit_code(self) -> int | None:
        return self.proc.poll()

    def wait(self, timeout=3) -> int:
        until = time.monotonic() + timeout
        while (code := self.proc.poll()) is None:
            if time.monotonic() >= until:
                self.terminate()
                raise OSError("agent closed stdout but did not exit")
            self._done.wait(0.025)
        self._done.set()
        self._err_thread.join(timeout=0.25)
        return code

    def terminate(self):
        self._done.set()
        with suppress(OSError, subprocess.TimeoutExpired):
            self.proc.terminate()
