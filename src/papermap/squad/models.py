"""Which model does each squad role use?

The roster lists every model the researcher can use: all subscriptions (also ones that are signed
in but not chosen as the main model) and every API or custom endpoint with a key. Each entry knows
its maker (vendor: Google, Anthropic, OpenAI, DeepSeek...), the channel it comes through, how it is
billed (subscription quota vs. paid per token) and its price.

Roles are sorted into three tiers. Complex roles (lead, critic, writer) should get the
highest-rated models; simple roles (searcher, screener) only need a model that can do the job, so
the cheapest one wins and subscription quota is kept for the hard work. Each role has an ordered
list of candidates: when one is not available (removed, signed out, quota used up) the next one
takes over, and the main model is the last resort.
"""
from __future__ import annotations

import copy
import json
import hashlib
import re
import threading
import time
from pathlib import Path
from typing import Any

from .. import chat, excluded_models
from ..config import PRESETS, PROVIDERS, SIGN_IN_PROVIDERS
from ..i18n import L
from .teams import ADDITIONAL_MEMBERS

TIERS = {"complex": L("复杂"), "medium": L("中等"), "simple": L("简单")}
ROLE_TIERS = {"lead": "complex", "critic": "complex", "writer": "complex",
              "reader": "medium", "connector": "medium", "searcher": "simple", "screener": "simple"}
ROLE_ORDER = ["lead", "searcher", "screener", "reader", "connector", "critic", "writer"]
ROLE_ORDER += list(ADDITIONAL_MEMBERS)
ROLE_TIERS.update(dict.fromkeys(ADDITIONAL_MEMBERS, "medium"))
OPTIONAL = {"critic", "connector"}  # may be switched off per squad type
BUDGETS = {"economy": L("省钱"), "balanced": L("均衡"), "quality": L("质量优先")}
DEFAULTS = {"budget": "balanced", "parallel": 4, "default_cap_usd": 0.5, "max_calls": 200, "external": True,
            "external_sources": ["openalex", "pubmed"], "handoff_quotes": True, "plan_effort": "medium", "roles": {}, "disabled": {}}
EXTERNAL_SOURCES = {"openalex": "OpenAlex", "pubmed": "PubMed"}
PLAN_EFFORTS = {"": L("与队长相同"), "low": L("低"), "medium": L("中")}
CLI_PROVIDERS = {"claude_cli": 2, "antigravity_acp": 2}  # local CLI per call: at most this many at once
VENDORS = [(r"gemini|orchestrator", "Google"), (r"claude|opus|sonnet|haiku", "Anthropic"),
           (r"gpt|o\d|chatgpt", "OpenAI"), (r"deepseek", "DeepSeek"), (r"glm|zhipu", "智谱"),
           (r"kimi|moonshot", "Moonshot"), (r"qwen|dashscope", "阿里云"), (r"doubao|seed", "字节跳动"),
           (r"minimax|abab", "MiniMax"), (r"llama", "Meta"), (r"mistral", "Mistral")]
PROVIDER_VENDOR = {"anthropic": "Anthropic", "openai": "OpenAI", "gemini": "Google", "deepseek": "DeepSeek",
                   "moonshot": "Moonshot", "zhipu": "智谱", "dashscope": "阿里云", "chatgpt_plan": "OpenAI",
                   "claude_cli": "Anthropic", "minimax_mplan": "MiniMax"}
CACHE_SECONDS = 600
DISK_DAYS = 7
_cache: dict[str, Any] = {"at": 0.0, "probed": False, "choices": None, "sig": None, "skip_disk": False}
_lock = threading.Lock()


def vendor_of(provider: str, model: str) -> str:
    """The maker of the model, not the channel: Claude through Antigravity is still Anthropic."""
    m = model.lower()
    for pattern, name in VENDORS:
        if re.search(pattern, m):
            return name
    return PROVIDER_VENDOR.get(provider, provider or "?")


def _channel(provider: str) -> str:
    if provider in PRESETS:
        return PRESETS[provider]["label"]
    if provider in PROVIDERS:
        return PROVIDERS[provider].get("label") or provider
    return {"custom": "自定义接口"}.get(provider, provider)


def _sig(config) -> str:
    """Model settings the list depends on: a changed key or provider makes old lists useless."""
    raw = json.dumps({"llm": config.raw.get("llm"), "data": str(config.data_dir)}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _disk_path(config) -> Path:
    return Path(config.data_dir) / "cache" / "squad_models.json"


def _write_disk(config, sig: str, found: list[dict]) -> None:
    try:
        path = _disk_path(config)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"sig": sig, "at": time.time(), "choices": found}, ensure_ascii=False), "utf-8")
        tmp.replace(path)
    except OSError:
        pass


def _read_disk(config, sig: str) -> list[dict] | None:
    try:
        data = json.loads(_disk_path(config).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if data.get("sig") != sig or time.time() - float(data.get("at") or 0) > DISK_DAYS * 86400:
        return None
    return data.get("choices") or None


def _probe(config, sig: str) -> list[dict]:
    found = chat.all_models(config, probe_all=True)
    with _lock:
        _cache.update(at=time.monotonic(), probed=True, choices=found, sig=sig, skip_disk=False)
    _write_disk(config, sig, found)
    return found


def choices(config, probe: bool = False, wait: bool = True) -> list[dict]:
    """Model choices without the excluded ones. The kept list holds every model, so excluding one or
    taking it back needs no new check of the subscriptions."""
    return excluded_models.keep(config, _every(config, probe, wait))


def replacement(config, role: str) -> dict:
    """The model that takes over for an excluded one stored with a member doing ``role``'s work."""
    roles = settings(config)["roles"]
    return dict((roles.get(role) or roles["reader"])["candidates"][0])


def _every(config, probe: bool, wait: bool) -> list[dict]:
    """Model choices including every signed-in subscription. Probing the subscription CLIs takes many
    seconds, so a list checked earlier (kept in memory, and on disk across restarts) is used at once and
    refreshed in the background; only the very first check, or one after ``forget()``, waits."""
    sig = _sig(config)
    with _lock:
        mine = _cache["choices"] is not None and _cache["sig"] == sig
        fresh = mine and time.monotonic() - _cache["at"] < CACHE_SECONDS
        if fresh and (_cache["probed"] or not probe):
            return _cache["choices"]
        stale = _cache["choices"] if mine and _cache["probed"] else None
        skip_disk = _cache["skip_disk"]
    if stale is not None:
        probe_in_background(config)
        return stale
    if not skip_disk:
        kept = _read_disk(config, sig)
        if kept is not None:
            with _lock:
                _cache.update(at=0.0, probed=True, choices=kept, sig=sig)
            probe_in_background(config)
            return kept
    if not wait or _probing.is_set():
        # nothing checked yet: show what needs no CLI (API keys and the main model) and check meanwhile
        probe_in_background(config)
        return chat.all_models(config, offline=True)
    if not probe:
        return chat.all_models(config)
    return _probe(config, sig)


def probed() -> bool:
    """True when a list of every subscription is at hand (fresh or kept from an earlier check)."""
    with _lock:
        return _cache["choices"] is not None and _cache["probed"]


_probing = threading.Event()


def probe_in_background(config) -> None:
    """Probe the subscriptions off the request: starting each CLI can take many seconds (2026-12-15)."""
    if _probing.is_set():
        return
    _probing.set()

    def run():
        try:
            _probe(config, _sig(config))
        except Exception:  # noqa: BLE001 - the page keeps the list it has
            pass
        finally:
            _probing.clear()
    threading.Thread(target=run, name="squad-probe", daemon=True).start()


def forget() -> None:
    """The next ``choices(probe=True)`` checks every subscription again and waits for the answer."""
    with _lock:
        _cache.update(at=0.0, probed=False, choices=None, sig=None, skip_disk=True)


def _provider_of(key: str, config) -> tuple[str, str]:
    if key in ("", "main"):
        eff = config.effective_llm()
        return eff.get("provider", ""), eff.get("model", "")
    pid, _, model = key.partition("|")
    return pid, model


def roster(config, probe: bool = False, no_wait: bool = False) -> list[dict]:
    """Every usable model with maker, channel, billing and price."""
    out = []
    found = choices(config, probe, wait=False) if no_wait else choices(config, probe)
    for c in found:
        if not c.get("ready"):
            continue
        pid, model = _provider_of(c["key"], config)
        try:
            eff = chat.resolve(config, c["key"], "", choices=found)
        except ValueError:
            continue
        out.append({"key": c["key"], "label": c["label"], "provider": pid, "model": model,
                    "channel": _channel(pid), "vendor": vendor_of(pid, model),
                    "billing": eff.get("billing", "token"),
                    "price_in": float(eff.get("price_input_per_1m") or 0),
                    "price_out": float(eff.get("price_output_per_1m") or 0),
                    "efforts": c.get("efforts") or [], "main": c["key"] == "main"})
    return out


# ------------------------------------------------------------------ settings
def settings(config) -> dict:
    raw = config.raw.get("squad") or {}
    out = copy.deepcopy(DEFAULTS)
    out.update({k: raw[k] for k in DEFAULTS if k in raw})
    if out["budget"] not in BUDGETS:
        out["budget"] = "balanced"
    out["external_sources"] = [x for x in EXTERNAL_SOURCES if x in (out.get("external_sources") or [])] \
        or list(EXTERNAL_SOURCES)
    roles = {}
    for role in ROLE_ORDER:
        r = (raw.get("roles") or {}).get(role) or {}
        cands = [c for c in (r.get("candidates") or []) if isinstance(c, dict) and isinstance(c.get("model"), str)]
        cands = excluded_models.candidates(config, cands)
        roles[role] = {"candidates": cands or [{"model": "main", "effort": ""}],
                       "extra": str(r.get("extra") or "")[:2000],
                       "max_steps": int(r["max_steps"]) if str(r.get("max_steps") or "").isdigit() else None}
    out["roles"] = roles
    out["disabled"] = {k: [x for x in v if x in OPTIONAL] for k, v in (raw.get("disabled") or {}).items()
                       if isinstance(v, list)}
    return out


def validate(config, body: dict) -> dict:
    """Clean a settings form; candidates must be models from the roster."""
    known = {m["key"]: m for m in roster(config)}
    out: dict[str, Any] = {}
    budget = body.get("budget", "balanced")
    out["budget"] = budget if budget in BUDGETS else "balanced"
    try:
        out["parallel"] = max(1, min(8, int(body.get("parallel", 4))))
        out["default_cap_usd"] = max(0.0, min(50.0, float(body.get("default_cap_usd", 0.5))))
        out["max_calls"] = max(10, min(1000, int(body.get("max_calls", 200))))
    except (TypeError, ValueError) as exc:
        raise ValueError("请检查数字设置。") from exc
    out["external"] = bool(body.get("external", True))
    srcs = [x for x in EXTERNAL_SOURCES if x in (body.get("external_sources") or [])] \
        if "external_sources" in body else list(EXTERNAL_SOURCES)
    if out["external"] and not srcs:
        raise ValueError("检索库外文献时至少选一个来源。")
    out["external_sources"] = srcs or list(EXTERNAL_SOURCES)
    out["handoff_quotes"] = bool(body.get("handoff_quotes", True))
    pe = str(body.get("plan_effort", "medium") or "")
    out["plan_effort"] = pe if pe in PLAN_EFFORTS else "medium"
    roles = {}
    for role in ROLE_ORDER:
        r = (body.get("roles") or {}).get(role) or {}
        cands = []
        for c in (r.get("candidates") or [])[:5]:
            key, effort = str(c.get("model") or ""), str(c.get("effort") or "")
            if excluded_models.banned(config, key):
                continue
            if key not in known:
                raise ValueError("有一个角色选了还没有配置好的模型，请重新检查订阅后再选。")
            if effort and effort not in known[key]["efforts"]:
                effort = ""
            if not any(x["model"] == key and x["effort"] == effort for x in cands):
                cands.append({"model": key, "effort": effort})
        steps = r.get("max_steps")
        roles[role] = {"candidates": cands or [{"model": "main", "effort": ""}],
                       "extra": str(r.get("extra") or "").strip()[:2000],
                       "max_steps": max(2, min(15, int(steps))) if str(steps or "").isdigit() else None}
    out["roles"] = roles
    out["disabled"] = {k: [x for x in v if x in OPTIONAL] for k, v in (body.get("disabled") or {}).items()
                       if isinstance(v, list)}
    return out


def recommend(config, budget: str | None = None) -> dict[str, list[dict]]:
    """A starting point without benchmark data: simple roles take the cheapest paid model (so the
    subscription quota is kept), complex roles the main model at high effort with a second model
    from another maker as backup; the critic prefers a maker other than the writer's."""
    budget = budget or settings(config)["budget"]
    models = roster(config)
    main = next((m for m in models if m["main"]), None)
    if main is None:
        return {}
    paid = sorted((m for m in models if m["billing"] != "subscription" and (m["price_in"] or m["price_out"])),
                  key=lambda m: m["price_in"] + m["price_out"])

    def eff(m, level):
        if level == "low" and "none" in m["efforts"]:
            return ""  # e.g. DeepSeek: naming a level would switch thinking on and cost more
        return level if level in m["efforts"] else ""

    def other_maker(vendor):
        subs = [m for m in models if m["vendor"] != vendor and not m["main"]]
        subs.sort(key=lambda m: (m["billing"] != "subscription", -(m["price_in"] + m["price_out"])))
        return subs[0] if subs else None

    out: dict[str, list[dict]] = {}
    cheap = paid[0] if paid else None
    for role in ROLE_ORDER:
        tier = ROLE_TIERS[role]
        if tier == "simple":
            first = cheap if (cheap and budget != "quality") else main
            out[role] = [{"model": first["key"], "effort": eff(first, "low")}]
        elif tier == "medium":
            first = cheap if (cheap and budget == "economy") else main
            out[role] = [{"model": first["key"], "effort": eff(first, "medium")}]
        else:
            out[role] = [{"model": main["key"], "effort": eff(main, "high")}]
        if out[role][0]["model"] != "main":
            out[role].append({"model": "main", "effort": ""})
    alt = other_maker(main["vendor"])
    if alt is not None:  # a second opinion from another maker
        out["critic"] = [{"model": alt["key"], "effort": eff(alt, "high")}, {"model": "main", "effort": eff(main, "high")}]
    return out


def same_maker_warning(config, s: dict | None = None) -> str:
    s = s or settings(config)
    known = {m["key"]: m for m in roster(config)}
    first = {r: (known.get(s["roles"][r]["candidates"][0]["model"]) or {}).get("vendor") for r in ("critic", "writer")}
    if first["critic"] and first["critic"] == first["writer"]:
        return "质疑员和执笔员是同一家（{vendor}）的模型，挑错时的第二意见会弱一些。"
    return ""


class RoleModels:
    """Per-run model choice for each role: first usable candidate, then the next, then the main model."""

    def __init__(self, config, s: dict):
        self.config = config
        self.s = s
        self.picked: dict[str, dict] = {}
        self.failed: set[str] = set()
        self._lock = threading.Lock()
        self._gates: dict[str, threading.Semaphore] = {p: threading.Semaphore(n) for p, n in CLI_PROVIDERS.items()}

    def _candidates(self, role: str) -> list[dict]:
        r = self.s["roles"].get(role) or {"candidates": []}
        out = excluded_models.candidates(self.config, r["candidates"])
        if not any(c["model"] == "main" for c in out):
            out.append({"model": "main", "effort": ""})
        return out

    def pick(self, role: str) -> dict:
        """{'key','eff','label','provider','fallback'}; 'main' with eff None means the default model."""
        with self._lock:
            if role in self.picked and self.picked[role]["key"] not in self.failed \
                    and not excluded_models.banned(self.config, self.picked[role]["key"]):
                return self.picked[role]
            found = None
            cands = self._candidates(role)
            for i, c in enumerate(cands):
                if c["model"] in self.failed:
                    continue
                if c["model"] == "main" and not c["effort"]:
                    found = {"key": "main", "eff": None, "label": "", "provider": self.config.effective_llm().get("provider", ""),
                             "fallback": i > 0}
                    break
                probe = c["model"].split("|", 1)[0] in SIGN_IN_PROVIDERS
                try:
                    eff = chat.resolve(self.config, c["model"], c["effort"], choices=choices(self.config, probe))
                except ValueError:
                    try:  # the model may have dropped that reasoning level: use its default instead
                        eff = chat.resolve(self.config, c["model"], "", choices=choices(self.config, probe))
                        c = {**c, "effort": ""}
                    except ValueError:
                        self.failed.add(c["model"])
                        continue
                label = next((x["label"] for x in choices(self.config) if x["key"] == c["model"]), c["model"])
                found = {"key": c["model"], "eff": eff, "label": label + (f" · {c['effort']}" if c["effort"] else ""),
                         "provider": eff.get("provider", ""), "fallback": i > 0}
                break
            if found is None:
                found = {"key": "main", "eff": None, "label": "", "provider": self.config.effective_llm().get("provider", ""),
                         "fallback": True}
            self.picked[role] = found
            return found

    def fail(self, key: str) -> None:
        with self._lock:
            if key != "main":
                self.failed.add(key)

    def gate(self, provider: str):
        return self._gates.get(provider) or _NoGate()


class _NoGate:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def vendor_channel(pick: dict, config) -> dict:
    """{label, billing} of the model a call actually used (for usage lines and scorecards)."""
    eff = pick["eff"] or config.effective_llm()
    return {"label": f"{_channel(eff.get('provider', ''))} · {eff.get('model', '')}", "billing": eff.get("billing", "token")}
