"""Independent, opt-in catch-up for PubMed watches. Do not copy search text into recovery state."""
from __future__ import annotations

import hashlib
import threading
from datetime import date

from .registry import now_iso

_AUTOMATIC = "pubmed_europepmc_auto"
_lock = threading.Lock()
_progress = None


def automatic(registry) -> bool:
    row = registry.one("SELECT value FROM track_state WHERE key=?", (_AUTOMATIC,))
    return bool(row and row["value"] == "1")


def set_automatic(registry, enabled: bool) -> None:
    if type(enabled) is not bool:
        raise ValueError
    registry.execute("INSERT OR REPLACE INTO track_state(key, value) VALUES (?,?)",
                     (_AUTOMATIC, "1" if enabled else "0"))


def progress(registry):
    with _lock:
        if _progress and _progress[0] is registry:
            return dict(_progress[1])
    return None


def publish(registry, **stats):
    global _progress
    with _lock:
        _progress = (registry, stats) if stats else None


def _fingerprint(query: str, today: date) -> str:
    return today.isoformat() + ":" + hashlib.sha256(query.encode("utf-8")).hexdigest()


def checkpoint(watch):
    """A previous catch-up date belongs only to the same search expression."""
    digest = hashlib.sha256(watch["query"].encode("utf-8")).hexdigest()
    checked = watch["checked"] or ""
    if checked and checked.partition(":")[2] != digest:
        return ""  # edited since the last supplement: start a new window
    alternate = watch["alternate_date"] if checked else None
    return max(watch["primary_date"] or "", alternate or "")


def _done(watch, today):
    return (watch["alternate_date"] == today.isoformat() and not watch["alternate_error"]
            and watch["checked"] == _fingerprint(watch["query"], today))


def pending(registry, today: date, *, force=False):
    """Keep the original cursor intact. A new search expression must be checked again."""
    rows = registry.query(
        "SELECT w.id, w.kind, w.query, w.label, p.last_success AS primary_date, "
        "e.last_success AS alternate_date, e.last_error AS alternate_error, s.value AS checked "
        "FROM track_watches w JOIN track_cursors p ON p.watch_id=w.id AND p.source='pubmed' "
        "LEFT JOIN track_cursors e ON e.watch_id=w.id AND e.source='europepmc' "
        "LEFT JOIN track_state s ON s.key='epmc_checked:' || w.id "
        "WHERE w.enabled=1 AND w.kind IN ('field','gap') AND p.last_error IS NOT NULL AND trim(w.query)!='' "
        "ORDER BY w.id")
    return [w for w in rows if force or not _done(w, today)]


def coverage(registry):
    today = date.today()
    rows = pending(registry, today, force=True)
    completed = sum(_done(w, today) for w in rows)
    return {"automatic": automatic(registry), "failed": len(rows), "completed": completed,
            "pending": len(rows) - completed}


def record_error(registry, watch_id, name, reason):
    registry.execute(
        "INSERT INTO track_cursors(watch_id, source, last_run_at, last_error) VALUES (?,?,?,?) "
        "ON CONFLICT(watch_id, source) DO UPDATE SET last_run_at=excluded.last_run_at, last_error=excluded.last_error",
        (watch_id, name, now_iso(), reason))


def record_success(registry, watch, name, today, n_new):
    with registry.transaction() as db:
        db.execute(
            "INSERT INTO track_cursors(watch_id, source, last_success, last_run_at, last_error, last_found) "
            "VALUES (?,?,?,?,NULL,?) ON CONFLICT(watch_id, source) DO UPDATE SET last_success=excluded.last_success, "
            "last_run_at=excluded.last_run_at, last_error=NULL, last_found=excluded.last_found",
            (watch["id"], name, today.isoformat(), now_iso(), n_new))
        if name == "europepmc":
            db.execute("INSERT OR REPLACE INTO track_state(key, value) VALUES (?,?)",
                       (f"epmc_checked:{watch['id']}", _fingerprint(watch["query"], today)))
