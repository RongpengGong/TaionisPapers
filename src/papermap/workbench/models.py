"""Read only public local agent metadata. No project, library, task or model turn."""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import excluded_models
from . import claude_sdk, dsh, engines
from .acp import AcpClient, AcpError
from .process import Process, diagnostic

TTL = 600
MIN_VERSION = {"codex": "0.122.0", "agy": "1.5.17"}
# Only import a user installation. Never resolve a module relative to a project.
_CLAUDE_QUERY = """
import {pathToFileURL} from 'node:url';
const {query} = await import(pathToFileURL(process.argv[1]).href);
const abortController = new AbortController();
async function* idle() {
  await new Promise(resolve => abortController.signal.addEventListener('abort', resolve, {once:true}));
}
const q = query({prompt:idle(), options:{
  abortController, cwd:process.cwd(), pathToClaudeCodeExecutable:process.argv[2],
  settingSources:[], tools:[], mcpServers:{}, strictMcpConfig:true, persistSession:false,
  stderr:()=>{}
}});
const drain = (async()=>{try {for await (const _ of q) {}} catch {}})();
try {
  console.log(JSON.stringify(await q.supportedModels()));
} catch(e) {
  console.error(String(e.message).slice(0,500));
  process.exitCode = 1;
} finally {
  abortController.abort();
  await Promise.race([drain,new Promise(resolve=>setTimeout(resolve,1500).unref())]);
}
"""


def capture(args, where, env, timeout=40):
    """Reuse the workbench process supervisor, including process-tree cleanup."""
    proc = Process(args, where, env)
    expired = threading.Event()

    def cancel():
        expired.set()
        proc.terminate()

    timer = threading.Timer(timeout, cancel)
    timer.daemon = True
    timer.start()
    try:
        proc.send(b"", finish=True)
        data = bytearray()
        for line in proc.lines():
            if len(data) + len(line) > 8 * 1024 * 1024:
                raise ValueError("metadata too large")
            data.extend(line)
        code = proc.wait()
        if expired.is_set():
            raise TimeoutError("timed out")
        return code, data.decode("utf-8", "replace"), proc.stderr_tail()
    finally:
        timer.cancel()
        proc.terminate()


def _sdk(where):
    explicit = os.environ.get("OPC_CLAUDE_SDK_PATH")
    if explicit:
        path = Path(explicit).expanduser()
        if path.name != "sdk.mjs":
            path /= "sdk.mjs"
        if path.is_absolute() and path.is_file():
            return path
    home = Path.home()
    roots = [home / d / "node_modules" for d in (".papermap", ".taionis", ".opc", "")]
    npm = engines._find("npm")
    if npm:
        try:
            code, root, _ = capture([npm, "root", "-g"], where, engines.environment(None, "", library=False), 4)
            if not code and Path(root.strip()).is_absolute():
                roots.insert(0, Path(root.strip()))
        except (OSError, ValueError):
            pass
    return next((p for r in roots if (p := r / "@anthropic-ai/claude-agent-sdk/sdk.mjs").is_file()), None)


def _problem(base, message, code=None):
    text = " ".join(diagnostic(message).split())
    if re.search(r"not (?:logged|signed) in|sign[- ]?in required|log[- ]?in required|please (?:log|sign) in|"
                 r"unauthenticated|unauthorized|authentication (?:failed|required)|/login|not authenticated|login to continue|\b401\b|未登录|请登录", text, re.I):
        return {"error": "login"}
    if re.search(r"(?:unknown|unrecognized|invalid|no such|unexpected) (?:subcommand|command|option|argument|flag)"
                 r"|supportedModels is not a function|another ACP version", text, re.I):
        return {"error": "outdated", "minimum": MIN_VERSION.get(base, "")}
    if "timed out" in text.lower():
        return {"error": "timeout"}
    return {"error": "command", "exit": code, "detail": text[:180]}


def _select(key, values, current=""):
    return {"type": "select", "id": key, "name": "Model" if key == "model" else "Reasoning effort",
            "currentValue": current, "options": values}


def _cli(base, data):
    rows = data.get("models") if base == "codex" and isinstance(data, dict) else data
    values, levels = [], {}
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        if base == "codex":
            if row.get("visibility") != "list":
                continue
            key, label = row.get("slug"), row.get("display_name")
            raw = row.get("supported_reasoning_levels")
            items = [x.get("effort") for x in raw if isinstance(x, dict)] if isinstance(raw, list) else []
        else:
            key, label = row.get("value"), row.get("displayName")
            raw = row.get("supportedEffortLevels")
            items = raw if isinstance(raw, list) else []
        if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/+\[\]-]{0,150}", key) or key in levels:
            continue
        values.append({"value": key, "name": str(label or key)[:180]})
        if base == "codex" and type(row.get("context_window")) is int:
            values[-1]["limit"] = row["context_window"]
        levels[key] = [x for x in items if isinstance(x, str) and re.fullmatch("[a-z_]{1,24}", x)]
    if not values:
        return []
    default = {"value": "", "name": "Default"}
    efforts = [{"value": x, "name": x.capitalize()} for x in dict.fromkeys(x for row in levels.values() for x in row)]
    return [_select("model", [default, *values]),
            {**_select("reasoning_effort", [default, *efforts]),
             "levels": levels}]


def _agy(output):
    rows = {}
    for line in output.splitlines():
        match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._:-]*)\t+(.+)", line.strip())
        if match:
            rows[match[1]] = match[2][:180]
    return [_select("model", [{"value": k, "name": v} for k, v in rows.items()])] if rows else []


def model_option(options):
    return next((o for o in options if o.get("id") == "model" or o.get("category") == "model"), {})


def _ids(options):
    return [v for _, v in engines._values(model_option(options)) if v]


def banned(config, value):
    if not value:
        return False
    if isinstance(value, str) and value.startswith("["):
        try:
            pair = json.loads(value)
            if isinstance(pair, list) and pair:
                value = pair[-1]
        except ValueError:
            pass
    return excluded_models.banned(config, value)


def check_current(config, options, base):
    current = model_option(options).get("currentValue")
    if base == "agy" and current:
        effort = next((o.get("currentValue") for o in options if o.get("category") == "thought_level"), "")
        if effort and banned(config, f"{current}-{effort}"):
            raise AcpError("模型或推理选项不可用，请重新选择。")
    if banned(config, current):
        raise AcpError("模型或推理选项不可用，请重新选择。")


def filtered(config, options, *, agy_quick=False):
    """Apply exclusions on every read without changing the engine's cached metadata."""
    model = model_option(options)
    if not model or not excluded_models.listed(config):
        return options

    def excluded(row):
        value = row.get("value")
        if agy_quick and isinstance(value, str):
            name, _, effort = value.rpartition("-")
            if effort in ("none", "low", "medium", "high", "xhigh", "max") and banned(config, name):
                return True
        return banned(config, value)

    rows = []
    for row in model.get("options", []):
        if "options" in row:
            keep = [x for x in row["options"] if not excluded(x)]
            if keep:
                rows.append({**row, "options": keep})
        elif not excluded(row):
            rows.append(row)
    result = [{**o, "options": rows} if o is model else o for o in options]
    ids = _ids(result)
    if not ids:
        return [o for o in result if o.get("id") not in ("model", "reasoning_effort")
                and o.get("category") not in ("model", "thought_level")]
    for i, opt in enumerate(result):
        if opt.get("levels"):
            levels = {k: v for k, v in opt["levels"].items() if k in ids}
            allowed = {x for group in levels.values() for x in group}
            result[i] = {**opt, "levels": levels,
                         "options": [x for x in opt["options"] if not x["value"] or x["value"] in allowed]}
    return result


def acp_choices(base, options, choices):
    """New agy lists model-effort IDs but ACP may expose the two controls separately."""
    value = choices.get("model", "")
    if base != "agy" or not value:
        return choices
    ids = _ids(options)
    if value in ids:
        return choices
    model, _, effort = value.rpartition("-")
    control = next((o for o in options if o.get("category") == "thought_level"), None)
    if model in ids and control:
        return {"model": model, control["id"]: effort,
                **{k: v for k, v in choices.items() if k not in ("model", control["id"])}}
    raise AcpError("模型或推理选项不可用，请重新选择。")


def _valid_option(option):
    if not isinstance(option, dict):
        return False
    rows = option.get("options", [])
    return isinstance(rows, list) and all(
        isinstance(row, dict) and isinstance(row.get("options", []), list)
        and all(isinstance(x, dict) for x in row.get("options", [])) for row in rows)


def _acp(base, argv, where, env):
    if base == "dsh":
        argv = dsh.command(argv, env, Path(where))
    client = AcpClient(argv, where, env)
    try:
        init = client.initialize(timeout=15)
        options = client.new_session(where, timeout=30).get("configOptions") or []
        if not isinstance(options, list) or not all(_valid_option(o) for o in options):
            return {"error": "empty"}
        info = init.get("agentInfo")
        version = info.get("version") if isinstance(info, dict) else None
        return {"config": options, "source": "acp", "agentVersion": version}
    except AcpError as exc:
        return _problem(base, f"{exc} {client.stderr_tail()}", client.proc.exit_code())
    finally:
        client.close()


def _read(base, argv, where, env):
    if base not in ("codex", "claude", "agy"):
        return _acp(base, argv, where, env)
    args = [argv[0], "debug", "models"] if base == "codex" else [argv[0], "models"]
    if base == "claude":
        worker = claude_sdk.command(argv[0])
        if worker:
            try:
                code, output, error = capture([*worker, "models"], where, env, 30)
                rows = _cli(base, json.loads(output)) if not code else []
                if rows:
                    return {"config": rows, "source": "live"}
                if code and _problem(base, error).get("error") == "login":
                    return {"error": "login"}
            except (OSError, ValueError):
                pass
        node = engines._find("node")
        entry = _sdk(where) if node else None
        if not entry:
            return {"error": "sdk" if node else "node"}
        args = [node, "--input-type=module", "-e", _CLAUDE_QUERY, str(entry), argv[0]]
    code, output, error = capture(args, where, env, 45)
    if code:
        return _problem(base, error or output, code)
    try:
        options = _agy(output) if base == "agy" else _cli(base, json.loads(output))
    except ValueError:
        options = []
    if not options:
        problem = _problem(base, error or output, code)
        return problem if problem["error"] != "command" else {"error": "empty"}
    return {"config": options, "source": "live"}


def _probe(base, argv, env):
    with tempfile.TemporaryDirectory(prefix="papermap-probe-", ignore_cleanup_errors=True) as where:
        try:
            result = _read(base, argv, where, env)
        except (OSError, ValueError, TypeError, AcpError) as exc:
            result = _problem(base, str(exc))
        if not result.get("error"):
            return result
        if base == "codex":
            path = Path(env.get("CODEX_HOME") or Path.home() / ".codex") / "models_cache.json"
            try:
                options = _cli(base, json.loads(path.read_text("utf-8")))
                if options:
                    result.update(config=options, source="cache")
            except (OSError, TypeError, ValueError):
                pass
        elif base == "claude":
            aliases = [{"value": x, "displayName": x.capitalize(), "supportedEffortLevels": ["low", "medium", "high", "max"]}
                       for x in ("opus", "sonnet", "haiku")]
            result.update(config=_cli(base, aliases), source="aliases")
        elif base == "agy" and result["error"] not in ("login", "timeout"):
            try:
                fallback = _acp(base, argv, where, env)
                if fallback.get("config"):
                    result.update(fallback)
            except (OSError, AcpError):
                pass
        return result


def _version(output):
    match = re.search(r"(?<![\w.])v?(\d+\.\d+(?:\.\d+)?(?:[-+][\w.-]+)?)", output[:300])
    return match[1][:60] if match else ""


def _diagnose(base, exe, env):
    """Fixed status commands only. Keep neither account identifiers nor raw auth output."""
    info = {"path": exe, "version": "", "login": None}
    if base in ("text", "custom"):
        return info
    with tempfile.TemporaryDirectory(prefix="papermap-status-", ignore_cleanup_errors=True) as where:
        try:
            code, out, err = capture([exe, "--version"], where, env, 6)
            if code == 0:
                info["version"] = _version(out or err)
        except (OSError, ValueError):
            pass
        try:
            if base == "codex":
                code, out, err = capture([exe, "login", "status"], where, env, 6)
                text = (out + " " + err).lower()
                if "not logged in" in text:
                    info["login"] = False
                elif not code and "logged in" in text:
                    info["login"] = True
            elif base == "claude":
                _, out, _ = capture([exe, "auth", "status", "--json"], where, env, 6)
                status = json.loads(out)
                if isinstance(status, dict) and isinstance(status.get("loggedIn"), bool):
                    info["login"] = status["loggedIn"]
        except (OSError, ValueError):
            pass
    return info


class Catalog:
    def __init__(self, config):
        self.config = config
        self.cache = {}
        self.locks = {}
        self.guard = threading.Lock()

    def options(self, key, *, refresh=False, argv=None, cached_only=False):
        base = engines.spec(self.config, key).get("base", key)
        if argv is None:
            argv = engines.argv(self.config, key)
        if not argv:
            return {"config": [], "defaults": {}, "count": 0, "error": "missing"}
        if base in ("text", "zcode"):
            return {"config": [], "defaults": {}, "count": 0, "error": "unsupported"}
        identity = (base, argv[0]) if base in ("codex", "claude") else (base, *argv)
        # A forced refresh can occur within the same coarse Windows clock tick.
        start = time.perf_counter()
        with self.guard:
            lock = self.locks.setdefault(identity, threading.Lock())
        with lock:
            stamp, raw = self.cache.get(identity, (0, None))
            if raw is None or start - stamp >= TTL or (refresh and stamp < start):
                if cached_only:
                    return {}
                env = engines.environment(self.config, base, library=False)
                raw = _probe(base, argv, env)
                raw.setdefault("config", [])
                raw["count"] = len(_ids(raw["config"]))
                raw["defaults"] = engines.defaults(base, raw["config"], env)
                if not raw["count"] and not raw.get("error"):
                    raw["error"] = "empty"
                self.cache[identity] = time.perf_counter(), raw
            options = filtered(self.config, raw["config"], agy_quick=base == "agy" and raw.get("source") == "live")
            if options is raw["config"]:
                return raw
            count = len(_ids(options))
            defaults = engines.defaults(base, options, engines.environment(self.config, base, library=False))
            return {**raw, "config": options, "count": count, "defaults": defaults,
                    **({"error": "excluded"} if raw["count"] and not count else {})}

    def _targets(self):
        targets = {}
        for key, spec in engines.catalog(self.config).items():
            base = spec.get("base", key)
            if argv := engines.argv(self.config, key):
                targets.setdefault((base, *argv), []).append(key)
        return targets

    def scan(self, refresh=False):
        """One probe per installation, even when multiple roles use the same command."""
        def read(item):
            (base, *argv), keys = item
            info = _diagnose(base, argv[0], engines.environment(self.config, base, library=False))
            row = self.options(keys[0], refresh=refresh, argv=argv, cached_only=not refresh)
            if row.get("error") == "login":
                info["login"] = False
            if not info["version"] and row.get("agentVersion"):
                info["version"] = _version(str(row["agentVersion"]))
            info.update({k: v for k, v in row.items() if k not in ("config", "defaults", "agentVersion")})
            return keys, info

        with ThreadPoolExecutor(max_workers=4) as pool:
            return {key: info for keys, info in pool.map(read, self._targets().items()) for key in keys}

    def refresh(self):
        return self.scan(refresh=True)
