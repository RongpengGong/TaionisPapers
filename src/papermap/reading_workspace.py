"""An optional desktop launch snapshot. Never persist URLs, queries, excerpts or drafts."""
from __future__ import annotations

import json
import re

from . import kb_writer, study

_NAME = "reading-workspace.json"


def _number(value, fallback, low=0, high=10**9):
    return value if type(value) in (float, int) and low <= value <= high else fallback


def _reading(pos):
    if (isinstance(pos, dict) and type(pos.get("page")) is int and 0 <= pos["page"] < 2**31
            and re.fullmatch("[0-9a-f]{64}", str(pos.get("revision")))):
        return {"page": pos["page"], "revision": str(pos["revision"]),
                "offset": _number(pos.get("offset"), 0, high=1),
                "at": _number(pos.get("at"), 0, high=2**53-1), "zoom": _number(pos.get("zoom"), 1, .5, 3)}


def clean(data):
    if not isinstance(data, dict) or data.get("mode") not in ("library", "study"):
        raise ValueError

    def rows(name, limit):
        items = data.get(name, [])
        if not isinstance(items, list) or len(items) > limit:
            raise ValueError
        if not items:
            return []
        numbers = study.ids([item.get("id") if isinstance(item, dict) else None for item in items])
        if len(numbers) != len(items):
            raise ValueError
        results = []
        for pid, row in zip(numbers, items):
            item = {"id": str(pid)}
            reading = _reading(row.get("reading"))
            if reading:
                item["reading"] = reading
            if name == "tabs":
                tab, key = str(row.get("tab")), str(row.get("file"))
                item.update(tab=tab if re.fullmatch(r"card|notes|translation|skill-\d{1,17}|updates|figures|info", tab) else "card",
                            file=key if re.fullmatch("[0-9a-f]{24}", key) else "",
                            side=_number(row.get("side"), 0), stack=_number(row.get("stack"), 0),
                            hidden=row.get("hidden") is True, expanded=row.get("expanded") is True,
                            at=_number(row.get("at"), 0, high=2**53-1))
            results.append(item)
        return results

    tabs, group = rows("tabs", 8), rows("group", study.MAX_PAPERS)
    saved = {"mode": data["mode"], "tabs": tabs}
    for key, items in (("current", tabs), ("left", group), ("right", group)):
        if str(data.get(key)) in {row["id"] for row in items}:
            saved[key] = str(data[key])
    if data["mode"] == "study" and group:
        saved.update(group=group, ratio=_number(data.get("ratio"), 50, 25, 75),
                     drawerWidth=_number(data.get("drawerWidth"), 366, 290, 760),
                     drawer=data["drawer"] if data.get("drawer") in ("search", "compare", "ask") else "",
                     focus="right" if data.get("focus") == "right" else "left", single=data.get("single") is True)
    elif data["mode"] == "study":
        raise ValueError
    return saved


def save(config, data):
    kb_writer.atomic_write(config.data_dir / _NAME, json.dumps(clean(data), separators=(",", ":")))


def restore(config, registry):
    """Filter archived papers, refresh display titles and generate the launch URL locally."""
    try:
        path = config.data_dir / _NAME
        if path.stat().st_size > 65536:
            return "/", None
        state = clean(json.loads(path.read_bytes()))
    except (OSError, ValueError, RecursionError):
        return "/", None

    for name in ("tabs", "group"):
        kept = []
        for item in state.get(name, []):
            paper = registry.get_paper(int(item["id"]))
            if paper and paper["status"] != "ignored":
                if name == "tabs":
                    item["title"] = (paper["title"] or "")[:280]
                kept.append(item)
        state[name] = kept
    if state["mode"] == "study" and state["group"]:
        return "/study?resume=1&ids=" + ",".join(row["id"] for row in state["group"]), state
    if state["tabs"]:
        state["mode"] = "library"
        if state.get("current") not in {row["id"] for row in state["tabs"]}:
            state["current"] = max(state["tabs"], key=lambda row: row["at"])["id"]
        return "/?resume=1&id=" + state["current"], state
    return "/", None
