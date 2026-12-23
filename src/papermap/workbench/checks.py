"""User-defined project checks. No shell expansion, agent-supplied argv or retries."""
from __future__ import annotations

import os
import shlex
import shutil
import time
from pathlib import Path

from . import engines
from .host import _Command
from .process import diagnostic


def _argv(line):
    if os.name != "nt":
        return shlex.split(line)
    # Preserve drive letters and backslashes in Windows project tool paths.
    return [arg[1:-1] if arg.startswith('"') and arg.endswith('"') else arg
            for arg in shlex.split(line, posix=False)]


def commands(text):
    if not isinstance(text, str) or len(text) > 4000 or "\0" in text:
        raise ValueError("Invalid project checks")
    rows = [s.strip() for s in text.splitlines() if s.strip()]
    if len(rows) > 8:
        raise ValueError("Too many project checks")
    for row in rows:
        argv = _argv(row)
        if len(row) > 500 or row != diagnostic(row) or not argv or not argv[0]:
            raise ValueError("Invalid project check")
    return "\n".join(rows)


def run(project, cancelled, report):
    env = engines.environment(None, "", library=False)
    root = Path(project["folders"][0])
    for line in commands(project["checks"]).splitlines():
        if cancelled.is_set():
            return
        started = time.monotonic()
        result = {"command": line, "exit": None}
        try:
            if not root.is_dir() or root.resolve() != root:
                raise ValueError("Project folder changed")
            exe, *args = _argv(line)
            if os.path.dirname(exe):
                exe = str(root / exe)
            path = shutil.which(exe, path=env["PATH"])
            if not path or not Path(path).is_absolute():
                raise ValueError("Executable unavailable")
            job = _Command([path, *args], root, env, 8192)
            while not job.done.wait(.1):
                if cancelled.is_set() or time.monotonic() - started > 600:
                    job.stop()
                    job.done.wait(4)
                    result["stopped"] = True
                    break
            info = job.output()
            result.update(exit=(info["exitStatus"] or {}).get("exitCode"),
                          output=diagnostic(info["output"][-1500:]), truncated=info["truncated"] or len(info["output"]) > 1500)
        except (OSError, ValueError) as exc:
            result["output"] = diagnostic(str(exc))
        result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        report(result)


def reconcile(messages, changes):
    """Compare explicit file claims, never count a code example or a planned edit as work."""
    import re

    paths = {row["rel"] for row in changes}
    absolute = {str(Path(row["path"]) / row["rel"]): row["rel"] for row in changes}
    claims, untouched = set(), False
    verb = re.compile(r"(?:修改|改动|更改|更新|新增|创建|删除|修复|编辑|变更|写入|"
                      r"\b(?:changed|modified|edited|updated|created|added|deleted|removed|fixed)\b)", re.I)
    negative = re.compile(r"(?:未|没有|无需|不需要|计划|将要|准备|建议|\b(?:not|no|will|would|should|could|plan to)\b)", re.I)
    token = re.compile(r"`([^`\n]{1,260})`|(?<![\w:/])([\w./-]+\.[a-zA-Z0-9]{1,14})(?![\w/])")
    for message in messages:
        listing = fenced = False
        for line in message.splitlines():
            if line.strip().startswith("```"):
                fenced = not fenced
                continue
            if fenced:
                continue
            if re.search(r"未(?:修改|改动)任何文件|没有(?:修改|改动)文件|no (?:files? (?:were )?(?:changed|modified)|changes made)", line, re.I):
                untouched = True
            if negative.search(line):
                listing = False
                continue
            if not (listing and re.match(r"^\s*[-*•]", line)):
                listing = bool(verb.search(line) and line.rstrip().endswith((":", "：")))
                if not verb.search(line):
                    continue
            for quoted, plain in token.findall(line):
                item = re.sub(r":\d+(?::\d+)?$", "", quoted or plain).removeprefix("./")
                if item in absolute:
                    item = absolute[item]
                if not item or (not re.search(r"\.[a-zA-Z][\w-]{0,13}$", item) and item not in paths):
                    continue
                matches = [p for p in paths if p.endswith("/" + item)]
                claims.add(matches[0] if item not in paths and len(matches) == 1 else item)
                if len(claims) >= 100:
                    break
    if not claims and not untouched:
        return {}
    missing, other = claims - paths, paths - claims
    if not (missing or other or (untouched and paths)):
        return {}
    return {"missing": sorted(missing)[:40], "other": sorted(other)[:40], "untouched": untouched and bool(paths)}
