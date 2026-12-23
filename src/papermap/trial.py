"""Trial area (试读区): papers taken in from the new-literature page are read before they join the library.

A trial paper gets everything needed for reading: the PDF in its own folder, the card, full-text search,
the reader, translation, notes and AI chat. Until the user keeps it, it is left out of what shapes the
library: no classification (so no field hub entries, map nodes, new-field counts or consolidation), no
gap reminders, no concept pages, no tracking subscriptions and no periodic-review counts.

"Keep" (收录到文献库) runs the skipped steps; notes, highlights, translations and excerpts stay.
"Drop" (丢掉) moves the paper to the trash like a normal delete, so neither the tracking sources nor an
inbox folder bring it back.
"""
from __future__ import annotations

from pathlib import Path

from .registry import Registry, now_iso

STALE_DAYS = 14


def settings(config) -> dict:
    t = config.raw.get("tracking") or {}
    dest = t.get("take_in_to", "trial")
    return {"take_in_to": dest if dest in ("trial", "library") else "trial",
            "all_imports": bool(t.get("trial_all_imports", False))}


def dest_of(pipeline, path: Path | str) -> str:
    """Where a PDF arriving at ``path`` belongs: "trial" or "library" (without consuming anything).

    Only two things start in the trial area: a download for a new-literature candidate the user sent
    there, and PDFs dropped while the trial area is open. Everything the user imports from the main
    window (drag and drop, the import button, Dock, add by identifier, inbox folders) joins the library.
    """
    key = str(path)
    taken = pipeline.take_in_paths.get(key)
    if taken is not None:
        return taken[1]
    if pipeline.import_dest.get(key) == "trial":
        return "trial"
    if settings(pipeline.config)["all_imports"]:  # opt-in setting, off by default
        return "trial"
    return "library"


def wants(pipeline, path: Path | str, doi: str | None, paper_id: int | None = None) -> bool:
    """Should a paper registered from ``path`` start in the trial area?

    A download from the new-literature page also links its candidate to the paper here, so a
    candidate without a DOI is shown as taken in (and a dropped paper is not suggested again)."""
    dest = dest_of(pipeline, path)
    taken = pipeline.take_in_paths.pop(str(path), None)
    pipeline.import_dest.pop(str(path), None)
    if taken is not None and paper_id is not None:
        from . import tracking

        tracking.ensure_schema(pipeline.registry)
        pipeline.registry.execute("UPDATE track_candidates SET status='imported', paper_id=?, decided_at=? WHERE id=?",
                                  (paper_id, now_iso(), taken[0]))
    return dest == "trial"


def promote_on_import(pipeline, paper_id: int, path: Path | str) -> bool:
    """A PDF imported from the main window for a trial paper brings the paper into the library."""
    row = pipeline.registry.get_paper(paper_id)
    if row is None or not row["trial"] or dest_of(pipeline, path) == "trial":
        return False
    pipeline.registry.update_paper(paper_id, trial=0)
    pipeline.registry.log("info", "PDF imported from the main window: moved from the trial area into the library",
                          paper_id)
    return True


def mark(registry: Registry, paper_id: int) -> None:
    registry.update_paper(paper_id, trial=1, trial_at=now_iso())
    registry.log("info", "In the trial area: read it, then keep it in the library or drop it", paper_id)


def count(registry: Registry) -> int:
    r = registry.one("SELECT count(*) AS n FROM papers WHERE trial=1 AND status != 'ignored'")
    return int(r["n"]) if r else 0


def stale(registry: Registry, days: int = STALE_DAYS) -> list[dict]:
    """Trial papers waiting for a decision for more than ``days`` days (oldest first)."""
    from datetime import datetime, timedelta, timezone

    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    return [dict(r) for r in registry.query(
        "SELECT id, title, first_author, year, trial_at FROM papers WHERE trial=1 AND status != 'ignored' "
        "AND trial_at IS NOT NULL AND trial_at < ? ORDER BY trial_at", (cutoff,))]


def evidence_count(registry: Registry, paper_id: int) -> int:
    r = registry.one("SELECT count(*) AS n FROM evidence_entries WHERE paper_id=?", (paper_id,))
    return int(r["n"]) if r else 0


def _finish_keep(pipeline, paper_id: int) -> None:
    """The steps a trial paper skipped. Waits for a card still being written (same lock)."""
    try:
        with pipeline._lock:  # noqa: SLF001 - one file / one paper at a time
            row = pipeline.registry.get_paper(paper_id)
            if row is None or row["trial"] or row["status"] != "done":
                return  # still waiting for its card: process_paper classifies it as a library paper
            if row["classify_key"] is None:
                pipeline.classify_paper(paper_id)
            pipeline._match_gaps(paper_id)  # noqa: SLF001
            pipeline.kb_commit(f"Keep paper {row['doi'] or (row['title'] or '')[:60]}")
    except Exception as exc:  # noqa: BLE001 - background work must not crash the app
        pipeline.registry.log("warning", f"Kept paper, but classification did not finish: {exc}", paper_id)


def organize(registry: Registry, paper_id: int, collection: int | None, *, promote: bool) -> bool:
    """Assign the selected group and promote in one transaction. Other memberships stay intact."""
    with registry.transaction() as db:
        row = db.execute("SELECT trial, status FROM papers WHERE id=?", (paper_id,)).fetchone()
        if row is None or row["status"] == "ignored":
            raise LookupError("找不到这篇论文")
        if collection is not None:
            if type(collection) is not int or not db.execute("SELECT 1 FROM collections WHERE id=?", (collection,)).fetchone():
                raise ValueError("找不到该分组")
            db.execute("INSERT OR IGNORE INTO paper_collections(paper_id, collection_id, added_at) VALUES (?,?,?)",
                       (paper_id, collection, now_iso()))
        if promote and row["trial"]:
            db.execute("UPDATE papers SET trial=0 WHERE id=?", (paper_id,))
            return True
        return False


def keep(pipeline, paper_id: int, *, wait: bool = False, collection: int | None = None) -> dict:
    """Move a trial paper into the library; classification etc. runs in the background."""
    reg = pipeline.registry
    try:
        changed = organize(reg, paper_id, collection, promote=True)
    except LookupError as exc:
        raise ValueError(str(exc)) from exc
    if not changed:
        return {"ok": True, "already": True}
    row = reg.get_paper(paper_id)
    reg.log("info", "Kept from the trial area: now in the library", paper_id)
    if wait:
        _finish_keep(pipeline, paper_id)
    else:
        reg.start_worker(lambda: _finish_keep(pipeline, paper_id), "trial-keep")
    return {"ok": True, "classifying": row["status"] == "done"}


def drop(pipeline, paper_id: int) -> dict:
    """Trash a trial paper and mark its new-literature candidate as not interesting."""
    from . import trash, tracking

    reg = pipeline.registry
    row = reg.get_paper(paper_id)
    if row is None:
        raise ValueError("找不到这篇论文")
    if not row["trial"]:
        raise ValueError("这篇论文已经在文献库里了，请用「删除」")
    trash.delete_paper(pipeline, paper_id)
    tracking.ensure_schema(reg)
    reg.execute("UPDATE track_candidates SET status='dismissed', decided_at=? WHERE paper_id=? "
                "OR (doi IS NOT NULL AND doi=?)", (now_iso(), paper_id, (row["doi"] or "").lower() or None))
    return {"ok": True}


# ------------------------------------------------------------------ tidying up the trial area
TIDY_GROUPS = ("worked", "read", "untouched", "awaiting")


def tidy_groups(config, registry: Registry) -> dict[str, list[dict]]:
    """Trial papers sorted by what the user already did with them, so a pile can be cleared in a few clicks:
    worked (excerpts, notes or highlights: worth keeping), read (opened or marked read), untouched, awaiting (no PDF)."""
    from . import notecards
    from .library import notes_path

    rows = [dict(r) for r in registry.query(
        "SELECT id, title, first_author, year, journal, status, read_status, reading_page, trial_at, kb_path "
        "FROM papers WHERE trial=1 AND status != 'ignored' ORDER BY coalesce(trial_at, created_at) DESC")]
    counts: dict[int, dict] = {r["id"]: {"evidence": 0, "marks": 0, "notes": 0} for r in rows}
    for table, key in (("evidence_entries", "evidence"), ("annotations", "marks")):
        try:
            for r in registry.query(f"SELECT paper_id, count(*) AS n FROM {table} WHERE paper_id IN "
                                    "(SELECT id FROM papers WHERE trial=1) GROUP BY paper_id"):
                if r["paper_id"] in counts:
                    counts[r["paper_id"]][key] = int(r["n"])
        except Exception:  # noqa: BLE001 - an older library without the table
            pass
    groups: dict[str, list[dict]] = {g: [] for g in TIDY_GROUPS}
    for r in rows:
        c = counts[r["id"]]
        if r["kb_path"]:
            try:
                _, cards = notecards.load(notes_path(config.knowledge_dir, r["kb_path"]))
                c["notes"] = sum(1 for card in cards if (card.get("body") or "").strip())
            except OSError:
                pass
        r.update(c)
        if c["evidence"] or c["marks"] or c["notes"]:
            groups["worked"].append(r)
        elif r["status"] == "awaiting_pdf":
            groups["awaiting"].append(r)
        elif r["read_status"] in ("reading", "read") or r["reading_page"]:
            groups["read"].append(r)
        else:
            groups["untouched"].append(r)
    return groups


def batch(pipeline, ids: list[int], action: str) -> dict:
    """Keep or drop many trial papers. Classification of kept papers runs one after another in the background."""
    done, failed = [], []
    for pid in ids:
        try:
            if action == "keep":
                if organize(pipeline.registry, pid, None, promote=True):
                    pipeline.registry.log("info", "Kept from the trial area: now in the library", pid)
                    done.append(pid)
            elif action == "drop":
                drop(pipeline, pid)
                done.append(pid)
            else:
                raise ValueError(action)
        except (ValueError, LookupError, OSError) as exc:
            failed.append({"id": pid, "message": str(exc)})
    if action == "keep" and done:
        def finish():
            for pid in done:
                _finish_keep(pipeline, pid)
        pipeline.registry.start_worker(finish, "trial-keep-batch")
    return {"ok": True, "done": done, "failed": failed}
