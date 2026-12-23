"""Identifier-first bibliography resolution, entirely offline.

One small inverted index over the manuscript, not a rescan of the entire
library per citation. Title candidates are verified; close ties stay unresolved.
"""
from __future__ import annotations

from collections import defaultdict

from rapidfuzz import fuzz

from . import native_core
from .doi import DOI_RE, normalize


def identifier(entry):
    match = DOI_RE.search(entry)
    return (normalize(match.group(0)) if match else None) or ""


def _key(title):
    return "".join(c for c in title.lower() if c.isalnum())


class PythonIndex:
    def __init__(self, entries):
        self.windows = defaultdict(list)
        for i, entry in enumerate(entries):
            value = _key(entry).encode()
            for at in range(len(value) - 9):
                bucket = self.windows[value[at:at + 10]]
                if not bucket or bucket[-1] != i:
                    bucket.append(i)

    def candidates(self, titles):
        for pid, title in titles:
            key = _key(title).encode()
            if len(key) < 10:
                continue
            hits = defaultdict(int)
            last, minimum = (8, 4) if len(key) >= 60 else (4, 2)
            for i in range(last + 1):
                at = (len(key) - 10) * i // last
                for idx in self.windows.get(key[at:at + 10], ()):
                    hits[idx] += 1
            for index, n in hits.items():
                if n >= minimum:
                    yield index, pid


def _titles(registry, entries, ambiguous, matches):
    core = native_core.engine()
    index = getattr(core, "ReferenceIndex", PythonIndex)(entries)
    keys = [_key(s) for s in entries]
    best, second = {}, defaultdict(float)
    last = -1
    while True:
        titles = {r["id"]: r["title"] for r in registry.query(
            """SELECT id, title FROM papers WHERE id>? AND title IS NOT NULL AND status!='ignored'
               AND length(title) BETWEEN 6 AND 2000 ORDER BY id LIMIT 1024""", (last,))}
        if not titles:
            break
        for i, pid in index.candidates(list(titles.items())):
            if second[i] == 100:
                continue
            title = _key(titles[pid])
            if len(title) < 6 or len(keys[i]) < len(title):
                continue
            score = 100 if title in keys[i] else (
                fuzz.partial_ratio(title, keys[i], score_cutoff=93) if len(title) >= 20 else 0)
            if score < 93:
                continue
            previous = best.get(i, (0, None))[0]
            if score > previous:
                best[i] = score, pid
            second[i] = max(second[i], min(previous, score))
        last = max(titles)
    for i, (score, pid) in best.items():
        if score - second[i] < 2:
            ambiguous.add(entries[i])
        else:
            matches[entries[i]] = pid


def resolve(registry, entries):
    matches, ambiguous, unnumbered = {}, set(), []
    for entry in dict.fromkeys(entries):
        doi = identifier(entry)
        matches[entry] = None
        if not doi:
            if len(entry) <= 2000:
                unnumbered.append(entry)
            continue
        row = registry.paper_by_doi(doi)
        if row and row["status"] != "ignored":
            matches[entry] = row["id"]
        # Never silently replace an explicit DOI with a fuzzy title match.
    for i in range(0, len(unnumbered), 256):
        _titles(registry, unnumbered[i:i + 256], ambiguous, matches)
    return matches, ambiguous
