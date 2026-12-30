"""Read-only library diagnostics. Run SQLite write-style integrity tests on a snapshot."""
from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from . import backup
from .portable_archive import ArchiveError

BAD_DB = "数据库、关联记录或全文索引未通过校验。"
NO_PDF = "有登记的 PDF 找不到内容匹配的副本，请先运行文献库体检。"
TABLES = ("papers", "files", "collections", "annotations", "evidence_entries", "evidence_questions",
          "research_projects", "research_memories", "research_reviews", "qa_history", "write_drafts",
          "cite_runs", "squad_runs", "search_index", "search_han", "track_candidates", "track_watches")


def snapshot(registry, dest):
    # A separate WAL reader keeps the service available during long backups.
    src = Path(registry.db_path).resolve()
    if not src.is_file():
        backup._snapshot_db(registry, dest)
        return
    with closing(sqlite3.connect(src.as_uri() + "?mode=ro", uri=True, timeout=30)) as con:
        with closing(sqlite3.connect(dest)) as out:
            con.backup(out, pages=512)


def validate(db):
    try:
        with closing(sqlite3.connect(db)) as con:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if (not {"papers", "files", "file_paths"}.issubset(tables)
                    or con.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                    or con.execute("PRAGMA foreign_key_check").fetchone()):
                raise ArchiveError(BAD_DB)
            counts = {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in TABLES if t in tables}
            for name in ("search_index", "search_han"):
                if name in tables:
                    con.execute(f"INSERT INTO {name}({name}) VALUES('integrity-check')")
            con.rollback()
            return counts
    except sqlite3.Error:
        raise ArchiveError(BAD_DB) from None


def registered(db):
    with closing(sqlite3.connect(db)) as con:
        return [(fid, pid, sha.lower(), list(dict.fromkeys(str(Path(p).expanduser()) for p in (primary, *paths))))
                for (fid, pid, sha, primary), paths in _paths(con)]


def _paths(con):
    extra = defaultdict(list)
    for fid, path in con.execute("SELECT file_id,path FROM file_paths"):
        extra[fid].append(path)
    for row in con.execute("SELECT id,paper_id,sha256,path FROM files ORDER BY id"):
        yield row, extra[row[0]]


def sha256(p):
    digest = hashlib.sha256()
    with p.open("rb") as file:
        while block := file.read(1024**2):
            digest.update(block)
    return digest.hexdigest()


def inspect(config, registry, progress=None):
    """Distinguish an unavailable old alias from an actual loss of PDF content."""
    with tempfile.TemporaryDirectory() as work:
        db = Path(work) / "copy.db"
        snapshot(registry, db)
        counts = validate(db)
        files = registered(db)
    report = backup.check_library(config, registry)
    candidates, available, missing, stale = {}, {}, [], []
    total = sum(len(paths) for _, _, _, paths in files)
    scanned = 0

    def record(path: Path):
        if not path.is_absolute() or path.is_symlink() or not path.is_file():
            return ""
        stat = path.stat()
        key = stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns
        if key not in candidates:
            candidates[key] = sha256(path)
        digest = candidates[key]
        available[digest] = path
        return digest

    for _, pid, expected, paths in files:
        for value in paths:
            try:
                current = record(Path(value))
            except OSError:
                current = ""
            if current != expected:
                stale.append({"id": pid, "file": Path(value).name, "changed": bool(current), "digest": expected})
            scanned += 1
            if progress:
                progress(scanned, total)
    needed = {h for _, _, h, _ in files} - set(available)
    for root in (config.knowledge_dir, config.data_dir / "trash", config.imported_dir):
        if not needed:
            break
        for base, _, names in os.walk(root, followlinks=False):
            if not needed:
                break
            for name in names:
                if name.lower().endswith(".pdf"):
                    try:
                        needed.discard(record(Path(base) / name))
                    except OSError:
                        continue
    for _, pid, expected, paths in files:
        if expected not in available:
            missing.append({"id": pid, "file": Path(paths[0]).name})
    for item in stale:
        item["found"] = item.pop("digest") in available
    return {"counts": counts, "library": report, "total": len(files), "matching": len(files) - len(missing),
            "missing": missing[:100], "aliases": len(stale), "stale": stale[:100],
            "recovered": sum(s["found"] for s in stale)}

def knowledge_usage(root: Path) -> dict:
    """One metadata-only walk. Count logical file lengths, never follow links out of the library."""
    import stat

    groups = {name: {"count": 0, "bytes": 0} for name in ("pdf", "translations", "writing", "other")}
    partial = False

    def skipped(_exc):
        nonlocal partial
        partial = True

    for folder, _, names in os.walk(root, onerror=skipped, followlinks=False):
        for name in names:
            try:
                info = os.stat(os.path.join(folder, name), follow_symlinks=False)
            except OSError as exc:
                skipped(exc)
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            lower = name.lower()
            if lower.endswith(".pdf"):
                kind = "pdf"
            elif lower.endswith((".translation.md", ".translation.json")):
                kind = "translations"
            elif lower.endswith((".md", ".chat.json")):
                kind = "writing"
            else:
                kind = "other"
            groups[kind]["count"] += 1
            groups[kind]["bytes"] += info.st_size
    total = sum(group["bytes"] for group in groups.values())
    share = 100 * groups["pdf"]["bytes"] / total if total else 0
    return {"groups": groups, "total": total, "pdf_share": round(share, 1), "partial": partial}


def storage_details(config) -> dict:
    """Optional breakdown, kept off the critical path of /status and the main DB connection."""
    result = {}
    kb = config.knowledge_dir.resolve()

    def separate(folder):
        # A custom mirror / backup location can overlap the knowledge folder.
        folder = folder.resolve()
        return not folder.is_relative_to(kb) and not kb.is_relative_to(folder)

    render = config.data_dir / "cache" / "render"
    if separate(render):
        if not render.exists():
            result["render"] = 0
        else:
            report = knowledge_usage(render)
            if not report["partial"]:
                result["render"] = report["total"]
    folder = backup.backup_dir(config)
    try:
        # Only PaperMap's own snapshots. Never traverse an arbitrary backup drive.
        if separate(folder) and folder.is_dir():
            result["backups"] = sum(p.stat().st_size for p in folder.iterdir()
                                    if backup.NAME_RE.fullmatch(p.name) and not p.is_symlink() and p.is_file())
    except OSError:
        pass
    try:
        with closing(sqlite3.connect(config.db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as con:
            con.execute("PRAGMA query_only=ON")
            # dbstat in aggregate mode reports all pages, including overflow pages.
            groups = dict(con.execute("""SELECT name,pgsize FROM dbstat WHERE aggregate=1 AND
                (name IN ('http_cache','http_cache_z') OR name GLOB 'search_index_*' OR name GLOB 'search_han_*')"""))
            if groups:
                result["http"] = groups.get("http_cache", 0) + groups.get("http_cache_z", 0)
                result["fts"] = sum(size for name, size in groups.items() if name.startswith("search_"))
    except sqlite3.Error:
        pass  # Some SQLite builds omit the optional dbstat module.
    return result
