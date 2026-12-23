"""Bilingual library UI. Keep service, plugin, and evidence search syntax unchanged."""
from __future__ import annotations

import re

from . import native_core, search_aux

_PARTS = re.compile("(" + search_aux._HAN + "+)")
_WORD = re.compile("[a-z0-9_]")


def _split_mixed(text: str) -> list[str]:
    if not search_aux._RUNS.search(text) or not re.search("[A-Za-z]", text):
        return [text]
    return [s.strip(",，、:：;；/|") for s in _PARTS.split(text) if any(c.isalnum() for c in s)]


def terms(q: str) -> list[str]:
    """Unquoted Han/Latin boundaries are implicit spaces. Preserve quoted phrases."""
    core = native_core.engine()
    split = core.split_mixed if core else _split_mixed
    out = []
    for phrase, token in re.findall(r'"([^"]+)"|(\S+)', q):
        if phrase:
            if phrase.strip():
                out.append(phrase)
        else:
            out.extend(split(token))
    return list(dict.fromkeys(out))


def related(q: str, categories) -> list[str]:
    """Suggest configured names only on an exact category or alias match."""
    text = q.strip()
    if not text or '"' in text:
        return []
    key = text.casefold()
    seen = {key}
    out = []
    for cat in categories:
        alternatives = (cat.name_zh, cat.name_en, *cat.synonyms)
        if not any(key == a.casefold() for a in alternatives):
            continue
        for term in alternatives:
            if term.strip() and term.casefold() not in seen:
                seen.add(term.casefold())
                out.append(term)
    return out


def _quality(text: str, term: str) -> int:
    partial = 0
    start = 0
    while (pos := text.find(term, start)) >= 0:
        start = pos + len(term)
        if ((pos and _WORD.match(term[0]) and _WORD.match(text[pos - 1]))
                or (start < len(text) and _WORD.match(term[-1]) and _WORD.match(text[start]))):
            partial = 1
        else:
            return 3
    return partial


def _order(keys, rows):
    """Source-only fallback. Keep weights and ties aligned with relevance.rs."""
    keys = [t.lower() for t in keys if t]
    if not keys:
        return list(range(len(rows)))
    phrase = " ".join(keys)

    def score(i):
        title, passage, pos, count = rows[i]
        title = title.lower()
        bonus = 160 * sum(_quality(title, t) for t in keys) // len(keys)
        if title.strip() == phrase:
            bonus += 320
        elif len(keys) > 1 and _quality(title, phrase) == 3:
            bonus += 120
        return (bonus + 20 * _quality(passage.lower(), phrase)
                + 2400 // (12 + min(pos, 2400)) + 6 * min(6, max(0, count - 1)))

    return sorted(range(len(rows)), key=score, reverse=True)


def order(keys, rows):
    core = native_core.engine()
    return core.paper_order(keys, rows) if core else _order(keys, rows)


def locator(hit: dict, keys: list[str]) -> str:
    """Pass the actual matching phrase to the PDF, including any internal spaces."""
    text = hit["snippet"].lower()
    present = [k for k in keys if k.lower() in text]
    return max(present or keys, key=len, default="")
