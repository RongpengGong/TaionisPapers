"""Self-contained library backup, verification and isolated, reversible restore."""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from . import __version__, backup, library_health as health, library_switch, portable_archive as vault, taxonomy
from . import config as cfgmod
from .portable_archive import ArchiveError

DIRS = ("knowledge", "trash", "chats", "meeting_images", "cache/figures", "cache/ocr", "appearance", "skills")
TOP = ("reading-workspace.json", "taxonomy.yaml")
SPACE = "可用空间不足。请先腾出空间再重试。"
BUSY = "请先等正在运行的任务结束，再打包文献库。"
INVALID = "不支持这个迁移包，请选择由 Taionis Papers 创建的 .pmap 文件。"
SCOPE = "备份位置与资料目录重叠，请换一个独立的备份文件夹。"
MISSING = "资料目录不可用或存在符号链接。请检查文件夹和访问权限。"


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _raise(exc):
    raise exc


def _fingerprint(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _collect(config, dest):
    """Only managed folders. Never traverse a watched inbox, a login profile or past backups."""
    data, kb = config.data_dir, config.knowledge_dir
    if not kb.is_dir():
        raise ArchiveError(MISSING)
    if data.is_relative_to(kb) or kb == Path.home() or kb == Path(kb.anchor):
        raise ArchiveError(SCOPE)
    files = {}

    def add(src, rel):
        if src.is_symlink() or not src.is_file():
            raise ArchiveError(MISSING)
        files[rel] = src, _fingerprint(src)

    for name in DIRS:
        root = kb if name == "knowledge" else data / name
        if root.is_symlink() or dest.resolve().is_relative_to(root.resolve()):
            raise ArchiveError(SCOPE)
        if not root.exists():
            continue
        if name != "knowledge" and not root.resolve().is_relative_to(data):
            raise ArchiveError(MISSING)
        if not root.is_dir():
            raise ArchiveError(MISSING)
        for folder, dirs, names in os.walk(root, followlinks=False, onerror=_raise):
            folder = Path(folder)
            dirs[:] = [d for d in dirs if d not in (".git", ".obsidian", ".Trash", ".trash")]
            if any((folder / d).is_symlink() for d in dirs):
                raise ArchiveError(MISSING)
            for filename in sorted(names):
                if filename in {".DS_Store", "Thumbs.db", "desktop.ini"} or filename.startswith("._"):
                    continue
                src = folder / filename
                add(src, name + "/" + src.relative_to(root).as_posix())
    for name in TOP:
        if (data / name).is_file():
            add(data / name, name)
    spec = str(config.raw.get("taxonomy_file") or "default")
    custom = taxonomy.resolve_path(spec, data)
    if custom is not None:
        add(custom, "taxonomy.yaml")
    return files


def _settings(config):
    spec = str(config.raw.get("taxonomy_file") or "default")
    appearance = config.raw.get("appearance", {})
    return {"taxonomy_file": "taxonomy.yaml" if taxonomy.resolve_path(spec, config.data_dir) else Path(spec).stem,
            "output_language": config.raw.get("output_language") or "auto",
            "appearance": {k: v for k, v in appearance.items()
                           if k in {"palette", "mode", "language", "glass", "bg_veil"}
                           and isinstance(v, (str, bool, int, float))}}


def _inactive(con):
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table, field in (("jobs", "status"), ("squad_runs", "status"), ("wb_turns", "status"),
                         ("research_steps", "state"), ("cite_runs", "status")):
        if table in tables and con.execute(
                f"SELECT 1 FROM {table} WHERE {field} IN ('queued','working','running','stopping') LIMIT 1").fetchone():
            raise ArchiveError(BUSY)
    # Machine-local credentials and permissions must not be re-granted by importing.
    con.execute("PRAGMA secure_delete=ON")
    for table in ("mobile_library", "mobile_note_receipts", "mcp_read_credentials", "extension_api_credentials",
                  "maintenance_revisions", "wb_command_rules"):
        if table in tables:
            con.execute(f"DELETE FROM {table}")
    if "track_state" in tables:
        con.execute("DELETE FROM track_state WHERE key='pubmed_europepmc_auto'")
    if "wb_projects" in tables:
        con.execute("UPDATE wb_projects SET folders='[]',auto_approve=0")
        columns = {r[1] for r in con.execute("PRAGMA table_info(wb_projects)")}
        if "checks" in columns:
            con.execute("UPDATE wb_projects SET checks=''")
        for flag in ("library_access", "coding"):
            if flag in columns:
                con.execute(f"UPDATE wb_projects SET {flag}=0")
    if "wb_turns" in tables:
        con.execute("UPDATE wb_turns SET snapshot=NULL")
    if "wb_sessions" in tables:
        con.execute("UPDATE wb_sessions SET status='idle'")
    con.commit()


def _progress(callback, stage):
    def send(i, total):
        if callback:
            callback(stage, i, total)
    return send


def _originals(registrations, hashes, writer, progress):
    pdfs = {}
    for i, (fid, _, required, names) in enumerate(registrations, 1):
        rel = hashes.get(required)
        if not rel:
            for name in names:
                p = Path(name)
                if (not p.is_absolute() or p.is_symlink() or not p.is_file()
                        or p.suffix.lower() != ".pdf" or health.sha256(p) != required):
                    continue
                rel = "originals/" + required + ".pdf"
                if writer.add(p, rel) != required:
                    raise ArchiveError(vault.CHANGED)
                break
        if not rel:
            raise ArchiveError(health.NO_PDF)
        pdfs[str(fid)] = rel
        progress(i, len(registrations))
    return pdfs


def create(config, registry, password, progress=None):
    dest = backup.backup_dir(config)
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    name = datetime.now(timezone.utc).strftime("PaperMap-%Y%m%d-%H%M%SZ-") + secrets.token_hex(4) + ".pmap"
    target = dest / name
    start = _progress(progress, "collect")
    start(0, 0)
    files = _collect(config, dest)
    need = sum(stat[2] for _, stat in files.values()) + config.db_path.stat().st_size
    if shutil.disk_usage(dest).free < need + 16 * 1024**2:
        raise ArchiveError(SPACE)
    with tempfile.TemporaryDirectory(dir=dest, prefix=".pm-pack-") as work, tempfile.TemporaryDirectory() as scratch:
        db = Path(scratch) / "papermap.db"
        partial = Path(work) / "pending"
        writer = vault.Writer(partial, password)
        health.snapshot(registry, db)
        with closing(sqlite3.connect(db)) as con:
            _inactive(con)
        counts = health.validate(db)
        registrations = health.registered(db)
        hashes = {}
        stamp = _now()
        encrypt = _progress(progress, "encrypt")
        with writer:
            writer.add(db, "papermap.db")
            for i, (rel, (path, stat)) in enumerate(sorted(files.items()), 1):
                if _fingerprint(path) != stat:
                    raise ArchiveError(vault.CHANGED)
                digest = writer.add(path, rel)
                if rel.lower().endswith(".pdf"):
                    hashes.setdefault(digest, rel)
                encrypt(i, len(files))
            pdfs = _originals(registrations, hashes, writer, _progress(progress, "pdf"))
            if files != _collect(config, dest):
                raise ArchiveError(vault.CHANGED)
            writer.finish(dict(version=__version__, stamp=stamp, counts=counts, pdfs=pdfs, settings=_settings(config)))
        partial.chmod(0o600)
        # Windows needs a writable handle for the final flush. Never truncate the archive.
        with partial.open("r+b" if os.name == "nt" else "rb") as f:
            os.fsync(f.fileno())
        result = verify(partial, password, progress)
        if target.exists():
            raise FileExistsError
        os.replace(partial, target)
    return dict(result, name=name, folder=str(dest))


def _validate(meta, db):
    allowed = DIRS + ("originals",)
    items = {f["path"]: f for f in meta["files"]}
    if ("papermap.db" not in items or not isinstance(meta.get("pdfs"), dict)
            or not isinstance(meta.get("settings"), dict)
            or not isinstance(meta.get("stamp"), str) or not isinstance(meta.get("version"), str)):
        raise ArchiveError(INVALID)
    for rel in items:
        if not (rel in TOP or rel == "papermap.db" or any(rel.startswith(root + "/") for root in allowed)):
            raise ArchiveError(INVALID)
    if health.validate(db) != meta.get("counts"):
        raise ArchiveError(health.BAD_DB)
    pdfs = meta["pdfs"]
    registrations = health.registered(db)
    if len(pdfs) != len(registrations):
        raise ArchiveError(health.NO_PDF)
    for fid, _, expected, _ in registrations:
        rel = pdfs.get(str(fid))
        if not isinstance(rel, str) or not rel.lower().endswith(".pdf") or items.get(rel, {}).get("sha256") != expected:
            raise ArchiveError(health.NO_PDF)
    with closing(sqlite3.connect(db)) as con:
        for path, trash in con.execute("SELECT kb_path,trash_path FROM papers"):
            for value in (path, trash):
                if value:
                    vault._safe(value)
    return dict(version=meta["version"], stamp=meta["stamp"], counts=meta["counts"],
                files=len(items), bytes=sum(f["size"] for f in items.values()), pdfs=len(registrations))


def verify(path, password, progress=None):
    with tempfile.TemporaryDirectory() as work:
        db = Path(work) / "copy.db"
        meta = vault.read(path, password, database=db, progress=_progress(progress, "verify"))
        if not db.is_file():
            raise ArchiveError(INVALID)
        return _validate(meta, db)


def _migrate(meta, stage, target):
    """Update paths only in a verified private copy. Never follow source-machine paths."""
    db = stage / "papermap.db"
    with closing(sqlite3.connect(db)) as con:
        _inactive(con)
        con.execute("DELETE FROM file_paths")
        for fid, rel in meta["pdfs"].items():
            stat = (stage / rel).stat()
            absolute = str(target / rel)
            con.execute("UPDATE files SET path=?,size=?,mtime=? WHERE id=?",
                        (absolute, stat.st_size, stat.st_mtime, int(fid)))
            con.execute("INSERT INTO file_paths(file_id,path,size,mtime,seen_at) VALUES (?,?,?,?,?)",
                        (int(fid), absolute, stat.st_size, stat.st_mtime, _now()))
        con.commit()
    if health.validate(db) != meta["counts"]:
        raise ArchiveError(health.BAD_DB)

    settings = meta["settings"]
    spec = settings.get("taxonomy_file")
    if spec not in taxonomy.BUILTIN and spec != "taxonomy.yaml":
        raise ArchiveError(INVALID)
    taxonomy.load(spec, stage)
    appearance = settings.get("appearance", {})
    if not isinstance(appearance, dict):
        raise ArchiveError(INVALID)
    # Start on this machine with a clean connection profile and no watched directories.
    opts = {"data_dir": str(target), "knowledge_dir": "", "inbox_dirs": [], "taxonomy_file": spec,
            "output_language": settings.get("output_language") or "auto",
            "appearance": {k: v for k, v in appearance.items()
                           if k in {"palette", "mode", "language", "glass", "bg_veil"}
                           and isinstance(v, (str, bool, int, float))},
            "tracking": {"enabled": False}, "catch_downloads": {"enabled": False},
            "update_check": False}
    cfg = cfgmod.from_dict(opts, path=stage / "config.yaml")
    cfg.save()
    cfg.path.chmod(0o600)
    (stage / "knowledge").mkdir(exist_ok=True, mode=0o700)


def restore(config, path, password, progress=None):
    """Create an independent library, with no change to the running app or next launch."""
    home = library_switch.location(config)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    lib_id = secrets.token_hex(16)
    target = home / lib_id
    if shutil.disk_usage(home).free < path.stat().st_size + 16 * 1024**2:
        raise ArchiveError(SPACE)
    with tempfile.TemporaryDirectory(dir=home, prefix=".restore-") as work:
        stage = Path(work) / "library"
        stage.mkdir(mode=0o700)
        meta = vault.read(path, password, root=stage, progress=_progress(progress, "restore"))
        result = _validate(meta, stage / "papermap.db")
        _migrate(meta, stage, target)
        marker = {"stamp": _now(), "papers": result["counts"]["papers"], "base": library_switch.base(config).name}
        (stage / "library.json").write_text(json.dumps(marker), "utf-8")
        if target.exists() or target.is_symlink():
            raise FileExistsError
        stage.rename(target)
    return dict(result, id=lib_id, path=str(target))


def packages(config, folder=""):
    base = _folder(config, folder)
    if not base.is_dir():
        return []
    found = []
    for path in base.iterdir():
        if path.suffix.lower() == ".pmap" and not path.is_symlink() and path.is_file():
            stat = path.stat()
            found.append({"name": path.name, "size": stat.st_size, "mtime": int(stat.st_mtime)})
    return sorted(found, key=lambda x: x["mtime"], reverse=True)


def _folder(config, folder):
    if not isinstance(folder, str) or len(folder) > 4000:
        raise ArchiveError(INVALID)
    path = Path(folder).expanduser() if folder else backup.backup_dir(config)
    if not path.is_absolute():
        raise ArchiveError(INVALID)
    return path.resolve()


def package(config, name, folder=""):
    if (not isinstance(name, str) or not re.fullmatch(r"[^/\\\x00]{1,250}\.[pP][mM][aA][pP]", name)
            or Path(name).name != name):
        raise ArchiveError(INVALID)
    path = _folder(config, folder) / name
    if path.is_symlink() or not path.is_file():
        raise ArchiveError(INVALID)
    return path
