"""Non-destructive library selection. No live database replacement.

Recovered libraries have their own DB, settings and knowledge directory.
A tiny sidecar beside the original configuration selects the next startup.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
from pathlib import Path

from .portable_archive import ArchiveError

BAD_SELECTION = "找不到完整的目标文献库，已保留当前库。"
ORIGINAL = "original"


def _home(primary):
    return primary.parent / ("PaperMap-Libraries-" + hashlib.sha256(primary.name.encode()).hexdigest()[:10])


def base(config):
    if not config.path:
        raise ArchiveError(BAD_SELECTION)
    path = Path(config.path).expanduser().resolve()
    if path.parent.parent.name.startswith("PaperMap-Libraries-") and path.name == "config.yaml":
        try:
            basename = info(path.parent)["base"]
            primary = path.parent.parent.parent / basename
            if (not basename or Path(basename).name != basename or _home(primary) != path.parent.parent
                    or not primary.is_file()):
                raise ArchiveError(BAD_SELECTION)
            return primary
        except (OSError, KeyError, ValueError, TypeError):
            raise ArchiveError(BAD_SELECTION) from None
    return path


def location(config):
    parent = _home(base(config))
    if parent.is_symlink():
        raise ArchiveError(BAD_SELECTION)
    return parent


def info(folder):
    marker = folder / "library.json"
    if marker.is_symlink() or marker.stat().st_size > 8192:
        raise ArchiveError(BAD_SELECTION)
    return json.loads(marker.read_text("utf-8"))


def _path(primary, library):
    if library == ORIGINAL:
        return primary
    if not isinstance(library, str) or not re.fullmatch(r"[a-f0-9]{32}", library):
        raise ArchiveError(BAD_SELECTION)
    home = _home(primary)
    folder = home / library
    db, cfg = folder / "papermap.db", folder / "config.yaml"
    if (home.is_symlink() or folder.is_symlink() or db.is_symlink() or cfg.is_symlink() or
            not db.is_file() or not cfg.is_file() or info(folder)["base"] != primary.name):
        raise ArchiveError(BAD_SELECTION)
    return cfg


def selected(primary: Path):
    home = _home(primary)
    pointer = home / "active"
    if home.is_symlink() or pointer.is_symlink() or not pointer.is_file():
        return primary
    try:
        if pointer.stat().st_size > 64:
            return primary
        return _path(primary, pointer.read_text("ascii").strip())
    except (OSError, ValueError, KeyError, TypeError):
        return primary


def choices(config):
    primary = base(config)
    active = Path(config.path).resolve()
    home = location(config)
    following = selected(primary)
    rows = [dict(id=ORIGINAL, path=str(primary), current=primary == active, next=following == primary)]
    if not home.is_dir():
        return rows
    for folder in home.iterdir():
        try:
            if folder.name == ORIGINAL:
                continue
            path = _path(primary, folder.name)
            meta = info(folder)
            rows.append(dict(id=folder.name, path=str(folder), stamp=meta["stamp"], papers=meta["papers"],
                             current=path == active, next=path == following))
        except (OSError, KeyError, TypeError, ValueError):
            continue
    return rows[:1] + sorted(rows[1:], key=lambda x: x["stamp"], reverse=True)


def select(config, library):
    from . import config as cfgmod
    primary = base(config)
    home = location(config)
    target = _path(primary, library)
    try:
        chosen = cfgmod.load(target)
        if not chosen.db_path.is_file() or (target != primary and chosen.data_dir != target.parent.resolve()):
            raise ArchiveError(BAD_SELECTION)
    except (OSError, cfgmod.ConfigError):
        raise ArchiveError(BAD_SELECTION) from None
    home.mkdir(mode=0o700, exist_ok=True)
    pointer = home / "active"
    if library == ORIGINAL:
        pointer.unlink(missing_ok=True)
    else:
        temp = home / (".next-" + secrets.token_hex(8))
        try:
            with temp.open("x", encoding="ascii") as out:
                out.write(library)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp, pointer)
        finally:
            temp.unlink(missing_ok=True)
    return choices(config)
