"""Expose Harness desktop model definitions to ACP, without loading desktop plugins or secrets."""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import yaml


def _providers(home, profile):
    path = home / "profiles" / profile / "cordis.patch.yml"
    if not path.is_file() or path.stat().st_size > 2_000_000:
        return {}
    entries = yaml.safe_load(path.read_text(encoding="utf-8"))
    result = {}
    for entry in entries if isinstance(entries, list) else ():
        if not isinstance(entry, dict) or entry.get("id") != "llm-pi-ai" or entry.get("disabled"):
            continue
        config = entry.get("config")
        providers = config.get("providers") if isinstance(config, dict) else None
        if isinstance(providers, dict):
            result.update(providers)
    return result


def _definition(row):
    # Only the name of the Harness-managed credential is needed. Never copy a token,
    # custom headers, interpolation expressions, or arbitrary plugin configuration.
    if not isinstance(row, dict) or not re.fullmatch(r"[A-Z_][A-Z_0-9]{0,150}", str(row.get("apiKeyEnv") or "")):
        return None
    url = row.get("baseURL")
    if not isinstance(url, str):
        return None
    parsed = urlsplit(url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
            or parsed.query or parsed.fragment):
        return None
    public = {k: row[k] for k in ("displayName", "apiKeyEnv", "api", "baseURL") if isinstance(row.get(k), str)}
    if "api" not in public or not isinstance(row.get("models"), list):
        return None
    fields = ("id", "name", "contextWindow", "maxTokens", "input", "reasoning", "reasoningEfforts")
    public["models"] = [{k: m[k] for k in fields if k in m and (
        type(m[k]) in (str, bool, int) or isinstance(m[k], list) and all(isinstance(s, str) for s in m[k]))}
        for m in row["models"] if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]]
    if public["models"] and "${" not in json.dumps(public):
        return public
    return None


def command(argv, env, folder):
    if Path(argv[0]).name.lower() not in ("dsh", "dsh.exe"):
        return argv
    home = Path(env.get("DSH_HOME") or Path.home() / ".dsh").expanduser()
    if not home.is_absolute():
        return argv
    try:
        extra = _providers(home, "desktop")
        if not extra:
            return argv
        reserved = {"deepseek-account", "deepseek-official", *_providers(home, "acp")}
        providers = {key: entry for key, row in extra.items() if isinstance(key, str)
                     and key not in reserved and re.fullmatch(r"[\w.-]{1,160}", key) and (entry := _definition(row))}
    except (OSError, ValueError, RecursionError, yaml.YAMLError):
        return argv
    if not providers:
        return argv
    path = folder / "harness-providers.yml"
    path.write_text(json.dumps([{"id": "llm-pi-ai", "config": {"providers": providers}}]), encoding="utf-8")
    return [*argv, "--patch", str(path)]


def revision(env):
    home = Path(env.get("DSH_HOME") or Path.home() / ".dsh").expanduser()
    if not home.is_absolute():
        return ()
    result = []
    for profile in ("acp", "desktop"):
        try:
            result.append((home / "profiles" / profile / "cordis.patch.yml").stat().st_mtime_ns)
        except OSError:
            result.append(None)
    return tuple(result)
