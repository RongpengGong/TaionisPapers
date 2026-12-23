"""Models the researcher never wants to be used, anywhere in PaperMap.

The list holds model names (``gpt-6.2-astra``), not channels: the same model through another
subscription or API is out as well. Names match exactly, so ``gpt-6.3-astra`` is a different model.
Every list of choices leaves these models out, stored choices that still name one are passed over
(next candidate, then the main model), and ``llm.py`` refuses to call one as a last check.
"""
from __future__ import annotations

from typing import Any

MAX = 200


def name_of(key: str) -> str:
    """The comparable model name in a choice key (``provider|model``) or a plain model id."""
    return str(key or "").split("|", 1)[-1].rsplit("/", 1)[-1].strip().lower()


def listed(config) -> list[str]:
    raw = config.raw.get("excluded_models")
    return [str(x) for x in raw if str(x).strip()] if isinstance(raw, list) else []


def banned(config, key: str) -> bool:
    if not key or key == "main":
        return False  # the main model is never on the list: add() and the settings page refuse it
    return name_of(key) in {name_of(x) for x in listed(config)}


def keep(config, rows: list, key=lambda row: row["key"]) -> list:
    """``rows`` without the excluded models (the same list when nothing is excluded)."""
    out = {name_of(x) for x in listed(config)}
    if not out:
        return rows
    return [r for r in rows if key(r) == "main" or name_of(key(r)) not in out]


def candidates(config, rows: list[dict] | None) -> list[dict]:
    """A role's ordered ``{"model", "effort"}`` candidates without the excluded ones."""
    return keep(config, list(rows or []), key=lambda c: c.get("model") or "")


def add(config, key: str) -> str:
    name = str(key or "").split("|", 1)[-1].strip()[:200]
    if not name:
        raise ValueError("请选择要排除的模型。")
    current = config.effective_llm().get("model") or ""
    if key == "main" or name_of(name) == name_of(current):
        raise ValueError("这是你现在的主模型。请先在「设置 → 模型与账号」换一个主模型，再排除它。")
    rows = listed(config)
    if name_of(name) not in {name_of(x) for x in rows}:
        if len(rows) >= MAX:
            raise ValueError("名单已满。")
        config.raw["excluded_models"] = [*rows, name]
        config.save()
    return name


def remove(config, key: str) -> None:
    rows = listed(config)
    left = [x for x in rows if name_of(x) != name_of(key)]
    if left != rows:
        config.raw["excluded_models"] = left
        config.save()


def refuse(config, eff: dict[str, Any]) -> None:
    """Last check before a request leaves: an excluded model is never called."""
    if banned(config, eff.get("model") or ""):
        from .llm import LLMError

        raise LLMError(f"{eff.get('model')} 在「不用的模型」名单里，没有调用。")
