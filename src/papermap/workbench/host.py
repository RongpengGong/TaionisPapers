"""Per-turn ACP client tools for a user-enabled project. No HTTP or interactive PTY access."""
from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
import threading
import time
import uuid
from contextlib import suppress
from pathlib import Path

from . import files
from .process import command_process

MAX_CAPTURE = 1024 * 1024
MAX_SHELLS = 4
MAX_SECONDS = 1800


class _Command:
    """Drain both pipes concurrently. Retain the last N bytes without splitting UTF-8 characters."""

    def __init__(self, argv, cwd, env, limit):
        self.proc = command_process(argv, str(cwd), env)
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.truncated = False
        self.limit = limit
        self.buffer = bytearray()
        self.status = None
        self.killed = False
        threading.Thread(target=self._watch, daemon=True, name="acp-command").start()

    def _stream(self, error):
        try:
            while chunk := self.proc.read_chunk(error):
                with self.lock:
                    self.buffer.extend(chunk)
                    if len(self.buffer) > self.limit:
                        self.truncated = True
                        del self.buffer[:len(self.buffer) - self.limit]
        except (OSError, ValueError):
            self.stop()

    def _watch(self):
        readers = [threading.Thread(target=self._stream, args=(error,), daemon=True, name="acp-pipe")
                   for error in (False, True)]
        code = None
        try:
            for thread in readers:
                thread.start()
            deadline = time.monotonic() + MAX_SECONDS
            while (code := self.proc.poll()) is None:
                if time.monotonic() >= deadline:
                    self.stop()
                time.sleep(0.035)
        finally:
            for thread in readers:
                thread.join(timeout=1)
            with self.lock:
                self.status = {"exitCode": code if code is not None and code >= 0 else None,
                               "signal": "SIGKILL" if self.killed and code is not None and code < 0 else None}
            self.done.set()

    def stop(self):
        if not self.done.is_set():
            self.killed = True
            self.proc.terminate()

    def output(self):
        with self.lock:
            data = bytes(self.buffer)
            if self.truncated:
                data = re.sub(rb"^[\x80-\xbf]+", b"", data)
            output = data.decode("utf-8", "replace")
            return {"output": output, "truncated": self.truncated, "exitStatus": self.status}


def _stamp(path: Path):
    try:
        s = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
        raise ValueError("use a regular project file")
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_mode


class ProjectTools:
    """Capabilities are scoped to one active agent, project and turn, including background commands."""

    def __init__(self, folders, env, authorize, current):
        self.roots = [Path(p) for p in folders]
        self.env = env
        self.authorize = authorize
        self.current = current
        self.commands: dict[str, _Command] = {}
        self.lock = threading.RLock()
        self.closed = False

    def _check(self):
        if self.closed or not self.current():
            raise ValueError("inactive project turn")

    def _path(self, value, *, directory=False, create=False):
        if not isinstance(value, str) or not value or "\0" in value or ".." in Path(value).parts:
            raise ValueError("invalid project path")
        p = Path(value)
        if not p.is_absolute():
            p = self.roots[0] / p
        for root in self.roots:
            if not p.is_relative_to(root):
                continue
            if create:
                if p == root or p.name.startswith(".") or p.name in files.SKIP_DIRS:
                    raise ValueError("choose a visible project file")
                files.target(root, str(p.parent.relative_to(root)), directory=True)
                _stamp(p)
            else:
                files.target(root, str(p.relative_to(root)), directory=directory)
            return root, p
        raise ValueError("outside project")

    def _approve(self, name, kind, args):
        if not self.authorize(name, kind, args):
            raise ValueError("permission denied")
        self._check()

    def _read(self, params):
        root, path = self._path(params.get("path"))
        start, limit = params.get("line", 1), params.get("limit", files.MAX_TEXT)
        if not all(type(n) is int and n >= 1 for n in (start, limit)):
            raise ValueError("invalid line range")
        self._approve("ACP · Read", "read", {"path": str(path), "line": start, "limit": limit})
        self._path(str(path))
        data = files.read(root, path, files.MAX_TEXT)
        if len(data) > files.MAX_TEXT or b"\0" in data:
            raise ValueError(files.UNSUPPORTED)
        text = data.decode("utf-8").splitlines(keepends=True)
        return {"content": "".join(text[start - 1:start - 1 + limit])}

    def _write(self, params):
        _, path = self._path(params.get("path"), create=True)
        text = params.get("content")
        if not isinstance(text, str) or "\0" in text or len(text.encode()) > files.MAX_TEXT:
            raise ValueError(files.UNSUPPORTED)
        prior = _stamp(path)
        self._approve("ACP · Write", "edit", {"path": str(path), "content": text})
        with self.lock:
            self._check()
            self._path(str(path), create=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
                temp = Path(out.name)
                try:
                    out.write(text.encode())
                    out.close()
                    if prior:
                        temp.chmod(stat.S_IMODE(prior[4]) & 0o777)
                    self._path(str(path), create=True)
                    if prior != _stamp(path):
                        raise ValueError("file changed while awaiting permission")
                    if prior is not None:
                        os.replace(temp, path)
                    else:
                        os.link(temp, path)
                finally:
                    temp.unlink(missing_ok=True)
        return {}

    def _start(self, params):
        _, cwd = self._path(params.get("cwd") or str(self.roots[0]), directory=True)
        exe, args = params.get("command"), params.get("args") or []
        limit = params.get("outputByteLimit", MAX_CAPTURE)
        if (not isinstance(exe, str) or not exe or not isinstance(args, list) or len(args) > 128
                or not all(isinstance(s, str) and "\0" not in s for s in [exe, *args])
                or type(limit) is not int or limit < 0):
            raise ValueError("invalid command arguments")
        path = str(cwd / exe) if os.sep in exe and not os.path.isabs(exe) else exe
        found = shutil.which(path, path=self.env.get("PATH", os.defpath))
        if not found or not Path(found).is_absolute():
            raise ValueError("executable unavailable")
        env = {}
        for pair in params.get("env") or []:
            if (not isinstance(pair, dict) or not isinstance(pair.get("name"), str)
                    or not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", pair["name"])
                    or not isinstance(pair.get("value"), str) or "\0" in pair["value"]
                    or pair["name"].upper().startswith(("LD_", "DYLD_", "PAPERMAP_", "PATH", "HOME"))):
                raise ValueError("unsupported command environment")
            env[pair["name"]] = pair["value"]
        self._approve("ACP · " + Path(found).name, "execute",
                      {"cwd": str(cwd), "command": found, "args": args, "env": env})
        with self.lock:
            self._check()
            self._path(str(cwd), directory=True)
            if len(self.commands) >= MAX_SHELLS:
                raise ValueError("release unused terminals first")
            key = uuid.uuid4().hex
            self.commands[key] = _Command([found, *args], cwd, {**self.env, **env}, min(limit, MAX_CAPTURE))
        return {"terminalId": key}

    def call(self, method, params):
        self._check()
        if method == "fs/read_text_file":
            return self._read(params)
        if method == "fs/write_text_file":
            return self._write(params)
        if method == "terminal/create":
            return self._start(params)
        key = params.get("terminalId")
        with self.lock:
            if not isinstance(key, str) or key not in self.commands:
                raise ValueError("unknown terminal")
            command = self.commands[key]
        if method == "terminal/output":
            return command.output()
        if method == "terminal/wait_for_exit":
            command.done.wait()
            return command.status
        if method in {"terminal/kill", "terminal/release"}:
            command.stop()
            if not command.done.wait(3):
                raise ValueError("command cleanup timed out")
            if method == "terminal/release":
                with self.lock:
                    self.commands.pop(key, None)
            return {}
        raise ValueError("unsupported method")

    def close(self):
        with self.lock:
            self.closed = True
            active = list(self.commands.values())
            self.commands.clear()
        for cmd in active:
            with suppress(OSError):
                cmd.stop()
        for cmd in active:
            cmd.done.wait(3)
