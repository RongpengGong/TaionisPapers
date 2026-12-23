"""A few new papers a day instead of a list of thousands (0.2.47).

Once per local day at most ``tracking.daily_picks`` candidates (default 3, 0 = off) are chosen from scores that
already exist (AI screening lenses, the model ranking, the free score); no model is called. They stay the same
all day. A pick the user does nothing with is not shown again for ``REST_DAYS``; nothing is dismissed for them.
When too few candidates are good enough, fewer are shown.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import date, timedelta

from . import screening, signals, tracking
from .registry import Registry

DEFAULT = 3
MAX = 5
REST_DAYS = 21
MIN_VALUE = 6.4  # AI score 6 with any free score, or a free score of 7 when no model has judged the paper
KEY = "daily_picks"
RETRY_S = 1800  # a day without good candidates is looked at again after new ones may have arrived
_lock = threading.Lock()


def per_day(config) -> int:
    raw = (config.raw.get("tracking") or {}).get("daily_picks", DEFAULT)
    try:
        return max(0, min(MAX, int(raw)))
    except (TypeError, ValueError):
        return DEFAULT


def _load(registry: Registry) -> dict:
    try:
        data = json.loads(tracking._state(registry, KEY) or "{}")  # noqa: SLF001
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def _lens_scores(registry: Registry, config, ids=None) -> dict[int, dict]:
    """Use only the current lens and language. Cached home visits load at most five papers."""
    if not registry.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='track_lens_scores'"):
        return {}
    views = {v["id"]: v for v in screening.lenses(registry, config, with_pending=False) if not v["broken"]}
    if not views:
        return {}
    best: dict[int, dict] = {}
    subset = "" if ids is None else " AND s.candidate_id IN (SELECT value FROM json_each(?))"
    for r in registry.query("SELECT s.* FROM track_lens_scores s JOIN track_candidates c ON c.id=s.candidate_id "
                            "WHERE c.status='new' AND s.score BETWEEN 0 AND 10 AND trim(s.reason)<>''" + subset +
                            " ORDER BY s.score DESC, s.lens_id", () if ids is None else (json.dumps(ids),)):
        lens = views.get(r["lens_id"])
        if lens and lens["sig"] == r["sig"] and r["candidate_id"] not in best:
            best[r["candidate_id"]] = {**r, "name": lens["name"]}
    return best


def choose(registry: Registry, n: int, skip: set[int], config=None) -> list[int]:
    ai = _lens_scores(registry, config)
    ranked = []
    for c in registry.query("SELECT id, score, model_score, pub_date FROM track_candidates WHERE status='new'"):
        if c["id"] in skip:
            continue
        lens = ai.get(c["id"])
        judged = lens["score"] if lens else c["model_score"]
        value = (5.0 if judged is None else float(judged)) + min(float(c["score"] or 0), 25.0) / 5
        if value >= MIN_VALUE:
            ranked.append((value, c["pub_date"] or "", c["id"], lens["lens_id"] if lens else None))
    ranked.sort(reverse=True)
    # several topics: one of them does not take every place while another has something good
    cap = max(1, n - 1) if len({r[3] for r in ranked if r[3] is not None}) > 1 else n
    picked, used, rest = [], {}, []
    for _v, _d, cid, lens_id in ranked:
        if len(picked) == n:
            break
        if lens_id is not None and used.get(lens_id, 0) >= cap:
            rest.append(cid)
            continue
        used[lens_id] = used.get(lens_id, 0) + 1
        picked.append(cid)
    return (picked + rest)[:n]


def today(config, registry: Registry, day: date | None = None) -> dict | None:
    """Today's picks for the home page: those still undecided, and how many there were. None when off or empty."""
    n = per_day(config)
    if not n:
        return None
    tracking.ensure_schema(registry)
    read = signals.read_candidates(registry)
    day = day or date.today()
    with _lock:
        st = _load(registry)
        if st.get("date") != day.isoformat() or (not st.get("ids") and time.time() - st.get("at", 0) > RETRY_S):
            since = (day - timedelta(days=REST_DAYS)).isoformat()
            shown = {k: v for k, v in (st.get("shown") or {}).items() if v > since}
            ids = choose(registry, n, {int(k) for k in shown} | read, config)
            shown.update({str(i): day.isoformat() for i in ids})
            st = {"date": day.isoformat(), "ids": ids, "shown": shown, "at": time.time()}
            tracking._state(registry, KEY, json.dumps(st))  # noqa: SLF001
    ids = [int(i) for i in st.get("ids") or []]
    if not ids:
        return None
    rows = [r for r in tracking._candidate_rows(registry, ids)  # noqa: SLF001
            if r["status"] == "new" and r["id"] not in read]
    ai = _lens_scores(registry, config, ids) if rows else {}
    items = []
    for c in tracking._candidate_details(registry, rows):  # noqa: SLF001
        lens = ai.get(c["id"])
        first = c["reasons"][0] if c["reasons"] else None
        cites = first if first and first["kind"] == "cites" else None
        why = (lens or {}).get("reason") or c["model_reason"] or ""
        items.append({"id": c["id"], "title": c["title"], "title_tr": c["title_tr"], "journal": c["journal"],
                      "pub_date": c["pub_date"], "why": why, "lens": lens["name"] if lens else "",
                      "score": lens["score"] if lens else None, "cites": cites["n"] if cites else 0,
                      "label": "" if why or cites or not first else first["text"],
                      "topic": "" if why or cites or not first else first.get("label", ""),
                      "oa": bool(c["oa_urls"])})
    return {"items": items, "total": len(ids)}

