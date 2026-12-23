"""Tell the user when a newer PaperMap release is out (one anonymous request to GitHub per day).

Nothing about the user or their library is sent: the request is a plain public GitHub API call
with a generic user agent. It can be turned off in Settings (``update_check: false``).
"""
from __future__ import annotations

import json
import re
import threading
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone

import httpx

from . import __version__
from .kb_writer import atomic_write

REPO = "RongpengGong/TaionisPapers"
RELEASES = f"https://github.com/{REPO}/releases"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
STATE = "update_check.json"
EVERY = timedelta(hours=24)
_lock = threading.Lock()


def _ver(tag: str) -> tuple[int, ...]:
    """Only a stable tag can drive the notification or a GitHub destination."""
    match = re.fullmatch(r"v?([0-9]{1,9})\.([0-9]{1,9})\.([0-9]{1,9})", tag) if isinstance(tag, str) else None
    if not match or any(n.startswith("0") and len(n) > 1 for n in match.groups()):
        return (0,)
    return tuple(map(int, match.groups()))


def enabled(config) -> bool:
    return config.raw.get("update_check", True) is not False


def state(config) -> dict:
    try:
        st = json.loads((config.data_dir / STATE).read_text("utf-8"))
    except (OSError, ValueError):
        st = {}
    if not isinstance(st, dict):
        st = {}
    latest = st.get("latest", "")
    if _ver(latest) == (0,):
        st.pop("latest", None)
        latest = ""
    if latest:
        latest = st["latest"] = latest.removeprefix("v")
    st["current"] = __version__
    st["newer"] = bool(latest) and _ver(latest) > _ver(__version__)
    # Treat a downloaded cache the same way as an unverified API response.
    if not latest or st.get("url") not in (f"{RELEASES}/tag/v{latest}", f"{RELEASES}/tag/{latest}"):
        st["url"] = RELEASES
    return st


def check(config, force: bool = False, client: httpx.Client | None = None) -> dict:
    """Refresh the cached answer when it is older than a day (or ``force``)."""
    with _lock:
        st = state(config)
        last = st.get("checked_at")
        if not force and last:
            try:
                if timedelta(0) <= datetime.now(timezone.utc) - datetime.fromisoformat(last) < EVERY:
                    return st
            except (TypeError, ValueError):
                pass  # Recover from an invalid local cache timestamp.
        try:
            with nullcontext(client) if client is not None else httpx.Client(timeout=10) as c:
                r = c.get(API, headers={"User-Agent": "TaionisPapers-update-check", "Accept": "application/vnd.github+json"})
                r.raise_for_status()
                body = r.json()
            if (not isinstance(body, dict) or body.get("draft") or body.get("prerelease")
                    or _ver(body.get("tag_name")) == (0,)):
                raise ValueError("Expected a stable PaperMap release tag")
            tag = body["tag_name"]
            st.update(latest=tag.removeprefix("v"), url=f"{RELEASES}/tag/{tag}")
            st["checked_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            st.pop("error", None)
        except (httpx.HTTPError, ValueError) as exc:
            st["error"] = str(exc)[:200]
            st["checked_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        keep = {k: st[k] for k in ("latest", "url", "checked_at", "error") if k in st}
        atomic_write(config.data_dir / STATE, json.dumps(keep))
        return state(config)


def check_in_background(config) -> None:
    if enabled(config):
        threading.Thread(target=check, args=(config,), daemon=True, name="update-check").start()
