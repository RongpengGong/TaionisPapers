"""Discover local agents without launching a process or spending a model request."""
from __future__ import annotations

import os
import re
import shlex
import shutil
import sys
import uuid
from pathlib import Path

from .. import i18n
from . import icons

ENGINES = {
    "codex": {"label": "Codex", "exe": "codex", "args": [], "sandbox": "builtin",
              "transport": "cli", "install": "https://developers.openai.com/codex/cli/"},
    "claude": {"label": "Claude Code", "exe": "claude", "args": [], "sandbox": "prompt",
               "transport": "cli", "install": "https://code.claude.com/docs/en/setup"},
    "dsh": {"label": "DeepSeek Harness", "exe": "dsh", "args": ["--profile", "acp"], "sandbox": "builtin",
            "install": "npm install -g @deepseek-ai/dsh"},
    "agy": {"label": "Antigravity", "exe": "agy", "args": ["acp", "--sandbox"], "sandbox": "builtin",
            "install": "https://antigravity.google"},
    "custom": {"label": i18n.L("自定义 ACP 命令"), "exe": None, "args": [], "sandbox": "unknown", "install": ""},
}

# Fixed commands only. In particular, "cursor", "code", "agent" and GUI app launchers
# must never be treated as compatible CLI servers just because they are on PATH.
_PRESETS = (
    ("opencode", "OpenCode", "opencode", ["acp"], "https://opencode.ai/docs/acp/", "opencode"),
    ("hermes", "Hermes Agent", "hermes-acp", [], "https://hermes-agent.nousresearch.com/", "hermesagent"),
    ("cursor", "Cursor Agent", "cursor-agent", ["acp"], "https://cursor.com/cli", "cursor"),
    ("qoder", "Qoder", "qodercli", ["--acp"], "https://docs.qoder.com/cli/acp", "qoder-color"),
    ("qodercn", "Qoder CN", "qoderclicn", ["--acp"], "https://docs.qoder.com/cli/acp", "qoder-color"),
    ("kimi", "Kimi Code", "kimi", ["acp"], "https://code.kimi.com/", "kimi-color"),
    ("pi", "Pi", "pi-acp", [], "https://github.com/svkozak/pi-acp", "pi-acp"),
    ("workbuddy", "WorkBuddy", "buddy", ["--acp"], "https://www.workbuddy.ai/", "workbuddy-color"),
    ("deveco", "DevEco Code", "deveco", ["acp"], "https://www.npmjs.com/package/@deveco/deveco-code", "huawei-color"),
    ("gemini", "Gemini CLI", "gemini", ["--acp"], "https://geminicli.com/", "geminicli-color"),
    ("copilot", "GitHub Copilot", "copilot", ["--acp", "--stdio"], "https://github.com/github/copilot-cli", "githubcopilot"),
    ("codebuddy", "CodeBuddy", "codebuddy", ["--acp"], "https://www.codebuddy.ai/docs/cli/acp", "codebuddy-color"),
    ("qwen", "Qwen Code", "qwen", ["--acp"], "https://github.com/QwenLM/qwen-code", "qwen-color"),
    ("cline", "Cline", "cline", ["--acp"], "https://cline.bot/", "cline"),
    ("goose", "Goose", "goose", ["acp"], "https://block.github.io/goose/", "goose"),
    ("kilo", "Kilo", "kilo", ["acp"], "https://kilo.ai/", "kilocode"),
    ("kiro", "Kiro CLI", "kiro-cli", ["acp"], "https://kiro.dev/cli/", "kiro-color"),
    ("vibe", "Mistral Vibe", "vibe-acp", [], "https://github.com/mistralai/mistral-vibe", "mistral-color"),
    ("grok", "Grok Build", "grok", ["agent", "stdio"], "https://grok.com/", "grok"),
)
_ART = {"codex": "codex-color", "claude": "claudecode-color", "dsh": "deepseek-color",
        "agy": "antigravity-color", "zcode": "zai"}
for _id, _label, _exe, _args, _url, _icon in _PRESETS:
    ENGINES[_id] = dict(label=_label, exe=_exe, args=_args, install=_url, sandbox="agent", transport="acp")
    _ART[_id] = _icon
# ZCode requires the private prompt on argv in print mode. Offer its interactive TUI instead.
ENGINES["zcode"] = dict(label="ZCode", exe="zcode", args=[], install="https://zcode.z.ai/",
                        sandbox="agent", transport="terminal")


def settings(config) -> dict:
    return (config.raw.get("workbench") or {}) if config else {}


def catalog(config) -> dict:
    specs = dict(ENGINES)
    if config:
        # The inbox is serialized as JSON, bypassing Jinja's translation of L labels.
        specs["custom"] = {**ENGINES["custom"], "label": i18n.translate(
            i18n.config_language(config), ENGINES["custom"]["label"])}
    for key, profile in (settings(config).get("profiles") or {}).items():
        if not re.fullmatch(r"local_[a-f0-9]{12}", str(key)) or not isinstance(profile, dict):
            continue
        base = profile.get("base")
        if base not in ENGINES and base != "text":
            continue
        source = ENGINES.get(base, ENGINES["custom"])
        specs[key] = {**source, "label": str(profile.get("label") or key), "base": base,
                      "role": str(profile.get("role") or "")[:1600],
                      "command": str(profile.get("command") or ""),
                      "transport": "cli" if base == "text" else source.get("transport", "acp")}
    return specs


def spec(config, key) -> dict:
    return catalog(config).get(key, {}) if isinstance(key, str) else {}


def dispatchable(config, key) -> bool:
    source = spec(config, key)
    return bool(source and source.get("transport") != "terminal" and key not in settings(config).get("hidden", []))


def change(config, body: dict) -> str:
    """Local preferences only. Never return private commands or role prompts with the inbox."""
    opts = dict(settings(config))
    profiles = dict(opts.get("profiles") or {})
    hidden = set(opts.get("hidden") or [])
    key, action = str(body.get("id") or ""), body.get("action")
    current = catalog(config)
    if action in ("hide", "show") and key in current:
        if action == "hide":
            hidden.add(key)
        else:
            hidden.discard(key)
    elif action == "remove" and key in profiles:
        del profiles[key]
        hidden.discard(key)
    elif action == "save" and (not key or key in profiles):
        old = profiles.get(key) or {}
        label = " ".join(str(body.get("name") or "").split())
        base = str(body.get("base") or "custom")
        if base not in (set(ENGINES) - {"zcode"}) | {"text"} or not label or len(label) > 48 or "@" in label:
            raise ValueError("请填写有效且不含 @ 的成员名称。")
        aliases = {"claude", "deepseek", "acp", "antigravity", "all", "所有人"}
        aliases.update(v["label"].casefold() for k, v in current.items() if k != key)
        if label.casefold() in aliases or label.casefold() in current:
            raise ValueError("这个成员名称已经使用。")
        if not key and len(profiles) >= 64:
            raise ValueError("自定义成员已达 64 个。")
        command = str(body.get("command") or "").strip()
        if base in {"custom", "text"}:
            if not command and old.get("base") == base:
                command = old.get("command", "")
            if len(command) > 1024 or "\n" in command or not parse_command(command):
                raise ValueError("找不到可执行文件，请检查命令。")
        else:
            command = ""
        key = key or "local_" + uuid.uuid4().hex[:12]
        profiles[key] = {"label": label, "base": base, "command": command,
                         "role": str(body.get("role") if body.get("role") is not None else old.get("role", ""))[:1600]}
        hidden.discard(key)
    else:
        raise ValueError("请选择有效的 Agent。")
    opts.update(profiles=profiles, hidden=sorted(hidden))
    previous = settings(config)
    config.raw["workbench"] = opts
    try:
        config.save()
    except Exception:
        config.raw["workbench"] = previous
        raise
    return key


def _find(name: str) -> str | None:
    exe = name + (".exe" if os.name == "nt" and not name.lower().endswith(".exe") else "")
    if os.path.dirname(name):
        return shutil.which(exe)
    home = Path.home()
    # Finder often omits all user bins. A desktop app may prepend its own older CLI.
    for d in (home / ".local/bin", home / ".gemini/bin", home / ".npm-global/bin", home / ".opencode/bin",
              home / ".bun/bin", home / ".cargo/bin", home / ".hermes/hermes-agent/venv/bin",
              home / ".local/share/pnpm"):
        p = d / exe
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    found = shutil.which(exe)
    if os.name == "posix" and (not found or ".app/Contents/" in found):
        return shutil.which(exe, path="/opt/homebrew/bin:/usr/local/bin") or found
    return found


def custom_command(config) -> str:
    return str((config.raw.get("workbench") or {}).get("custom_command") or "").strip()


def parse_command(cmd: str) -> list[str] | None:
    if not cmd or "\0" in cmd:
        return None
    try:
        parts = shlex.split(cmd, posix=os.name != "nt")
    except ValueError:
        return None
    if not parts or not parts[0]:
        return None
    if os.name == "nt":
        parts = [arg[1:-1] if arg.startswith('"') and arg.endswith('"') else arg for arg in parts]
    name = os.path.expanduser(parts[0])
    exe = _find(name) if not os.path.isabs(name) else name
    return [exe, *parts[1:]] if exe and os.path.isfile(exe) and os.access(exe, os.X_OK) else None


def argv(config, engine: str, *, folders=(), write=False, coding=False) -> list[str] | None:
    """The command line, or None when the engine is not installed / not set up."""
    source = spec(config, engine)
    if not source or engine in settings(config).get("hidden", []):
        return None
    engine = source.get("base", engine)
    if engine in {"custom", "text"}:
        return parse_command(source.get("command", custom_command(config)))
    exe = _find(source["exe"])
    if not exe:
        return None
    if engine == "codex":
        write = write or coding
        args = [exe, "exec", "--json", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config",
                "--ignore-rules", "--no-subagents", "--sandbox", "workspace-write" if folders and write else "read-only"]
        if folders and write:
            for path in folders[1:]:
                args.extend(["--add-dir", path])
        return [*args, "-"]
    if engine == "claude":
        args = [exe, "-p", "--safe-mode", "--restricted", "--output-format", "stream-json",
                "--verbose", "--include-partial-messages", "--no-session-persistence", "--disable-slash-commands",
                "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
        if coding and folders:
            args.extend(["--input-format", "stream-json", "--permission-mode", "manual",
                         "--permission-prompts", "host", "--permission-prompt-tool", "stdio",
                         "--tools", "Read,Glob,Grep,Edit,Write,Bash"])
        else:
            args.extend(["--permission-mode", "dontAsk", "--tools", "Read,Glob,Grep" if folders else ""])
        for path in folders[1:]:
            args.extend(["--add-dir", path])
        return args
    return [exe, *source["args"]]


def available(config) -> list[dict]:
    out = []
    for key, item in catalog(config).items():
        base = item.get("base", key)
        icon = _ART.get(base)
        art = f"/static/vendor/agents/{icon}.svg" if icon else ""
        native = bool(icons.native(base))
        if native:
            art = f"/api/workbench/icons/{base}"
        out.append({"id": key, "label": item["label"], "ready": argv(config, key) is not None,
                    "sandbox": item["sandbox"], "install": item["install"], "icon": art,
                    "native": native, "base": base, "user": "base" in item, "exe": item["exe"] or "",
                    "hidden": key in settings(config).get("hidden", []),
                    "transport": item.get("transport", "acp")})
    return sorted(out, key=lambda a: not a["ready"])


def shim_dir(config) -> Path:
    """A folder with a `papermap` command for the agent's shell, pointing at this installation."""
    d = config.data_dir / "workbench" / "bin"
    d.mkdir(parents=True, exist_ok=True)
    frozen = getattr(sys, "frozen", False)
    if os.name == "nt":
        target = f'"{sys.executable}"' + ("" if frozen else " -m papermap")
        (d / "papermap.cmd").write_text(f"@echo off\r\n{target} %*\r\n", "utf-8")
    else:
        target = shlex.quote(sys.executable) + ("" if frozen else " -m papermap")
        script = d / "papermap"
        text = f"#!/bin/sh\nexec {target} \"$@\"\n"  # the library comes from $PAPERMAP_CONFIG
        if not script.exists() or script.read_text("utf-8") != text:
            script.write_text(text, "utf-8")
            script.chmod(0o755)
    return d


def environment(config, engine: str, *, library: bool = True) -> dict[str, str]:
    # Do not forward the service's launch tokens, other providers' credentials or frozen runtime overrides.
    prefix = {"codex": ("CODEX_HOME", "OPENAI_API_KEY"), "claude": ("CLAUDE_CONFIG_DIR", "ANTHROPIC_API_KEY"),
              "agy": ("GEMINI_API_KEY", "GOOGLE_API_KEY"), "dsh": ("DEEPSEEK_API_KEY", "DSH_HOME")}
    keys = {"PATH", "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "TMP", "TEMP", "USERPROFILE", "APPDATA",
            "LOCALAPPDATA", "SYSTEMROOT", "SystemRoot", "COMSPEC", "PATHEXT", "WINDIR", "LANG", "LC_ALL",
            "LC_CTYPE", "TZ", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY",
            "https_proxy", "http_proxy", "no_proxy", "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS", *prefix.get(engine, ())}
    env = {k: v for k, v in os.environ.items() if k in keys}
    env.setdefault("PATH", os.defpath)
    if os.name == "nt":
        # Python agents read and write UTF-8 over the same pipes as other agents.
        env["PYTHONUTF8"] = "1"
    if library:
        env["PATH"] = str(shim_dir(config)) + os.pathsep + env["PATH"]
        if not getattr(sys, "frozen", False):
            env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    # Agents run from a GUI app get a minimal PATH; add the usual tool folders.
    for extra in ("/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".local/bin"),
                  str(Path.home() / ".cargo/bin"), str(Path.home() / ".bun/bin")):
        if extra not in env["PATH"].split(os.pathsep) and Path(extra).is_dir():
            env["PATH"] += os.pathsep + extra
    if library and config.path:
        env["PAPERMAP_CONFIG"] = str(config.path)
    if engine == "dsh" and library and not env.get("DEEPSEEK_API_KEY"):
        eff = config.effective_llm()
        if eff.get("provider") == "deepseek" and eff.get("api_key"):
            env["DEEPSEEK_API_KEY"] = eff["api_key"]  # reuse the key the user gave PaperMap
    return env


def _values(option: dict) -> list[tuple[str, str]]:
    """(group, value) for every choice of a select option, flattening ACP option groups."""
    out = []
    for item in option.get("options") or []:
        if isinstance(item, dict) and "options" in item:
            out += [(str(item.get("group") or item.get("name") or ""), str(x.get("value"))) for x in item["options"] if isinstance(x, dict)]
        elif isinstance(item, dict):
            out.append(("", str(item.get("value"))))
    return out


def defaults(engine: str, config_options: list, env: dict[str, str]) -> dict[str, str]:
    """Choices that make an engine work out of the box. DeepSeek Harness defaults to its official API
    route, which needs DEEPSEEK_API_KEY; without one, prefer a route the user signed in to."""
    if engine != "dsh" or env.get("DEEPSEEK_API_KEY"):
        return {}
    model = next((o for o in config_options or [] if o.get("id") == "model"), None)
    if not model:
        return {}
    current = str(model.get("currentValue") or "")
    vals = _values(model)
    if not (current.startswith('["deepseek-official",') or any(
            v == current and g == "deepseek-official" for g, v in vals)):
        return {}
    # Custom endpoints require a deliberate selection, even if they precede the signed-in route.
    other = next((v for g, v in vals if g == "deepseek-account"), None)
    return {"model": other} if other else {}


def validate_choices(options, choices):
    if not isinstance(choices, dict) or not all(isinstance(x, str) for x in choices.values()):
        raise ValueError("Invalid model selection")
    known = {opt["id"]: opt for opt in options if opt.get("type") == "select"}
    for key, v in choices.items():
        opt = known.get(key)
        if not opt or v not in (val for group, val in _values(opt)):
            raise ValueError("模型或推理选项不可用，请重新选择。")
        if v and opt.get("levels") and v not in opt["levels"].get(choices.get("model"), []):
            raise ValueError("模型或推理选项不可用，请重新选择。")


def configure_cli(base, args, choices, *, options=(), machine=False):
    if base not in ("codex", "claude"):
        return args
    if choices:
        validate_choices(options, choices)
    extra = []
    if model := choices.get("model"):
        extra += ["--model", model]
    if effort := choices.get("reasoning_effort"):
        extra += (["-c", f'model_reasoning_effort="{effort}"'] if base == "codex" else ["--effort", effort])
    args = list(args)
    if base == "codex":
        if machine:
            idx = args.index("--sandbox")
            args[idx + 1:] = ["danger-full-access", "-"]
        return [*args[:-1], *extra, args[-1]]
    if machine:
        args = args[:args.index("--mcp-config") + 2]
        args = [x for x in args if x not in ("--safe-mode", "--restricted")]
        args += ["--permission-mode", "bypassPermissions", "--tools", "Read,Glob,Grep,Edit,Write,Bash"]
    return args + extra
