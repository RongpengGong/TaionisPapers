"""Before each turn, a copy-on-write snapshot of the project's folders, so any change can be undone.

On APFS (macOS) every file is cloned with clonefile(2): no extra disk space until
a file changes. Elsewhere files are copied, with a size cap. Changes are found by
comparing size, modification time and (for same-size files) content.
"""
from __future__ import annotations

import ctypes
import filecmp
import json
import os
import shutil
import sys
from pathlib import Path

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".DS_Store", ".ipynb_checkpoints", ".Trash"}
MAX_FILES = 20000
MAX_COPY_BYTES = 2 * 1024 ** 3  # when files cannot be cloned


class TooLarge(Exception):
    pass


_clonefile = None
if sys.platform == "darwin":
    try:
        _libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        _clonefile = _libc.clonefile
        _clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
        _clonefile.restype = ctypes.c_int
    except (OSError, AttributeError):
        _clonefile = None


def _copy(src: Path, dst: Path) -> bool:
    """Clone if possible (returns True), else copy (returns False). Keeps the modification time."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if _clonefile is not None and _clonefile(os.fsencode(src), os.fsencode(dst), 0) == 0:
        return True
    shutil.copy2(src, dst)
    return False


def walk(folder: Path):
    """Regular files under ``folder`` (relative paths), skipping caches, VCS data and symlinks."""
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not os.path.islink(os.path.join(root, d))]
        for name in files:
            if name in SKIP_DIRS or name.startswith("~$"):  # Office lock files
                continue
            p = Path(root) / name
            if p.is_symlink() or not p.is_file():
                continue
            yield p.relative_to(folder).as_posix()


def take(folders: list[str], dest: Path, *, cancelled=None) -> dict:
    """Snapshot every folder into ``dest/<index>/``; writes ``dest/manifest.json``."""
    dest.mkdir(parents=True, exist_ok=True)
    manifest = {"folders": [], "files": 0, "copied_bytes": 0}
    for i, folder in enumerate(folders):
        root = Path(folder)
        entries = {}
        for rel in walk(root):
            if cancelled and cancelled():
                raise InterruptedError("cancelled")
            manifest["files"] += 1
            if manifest["files"] > MAX_FILES:
                raise TooLarge(f"more than {MAX_FILES} files")
            src = root / rel
            st = src.stat()
            if not _copy(src, dest / str(i) / rel):
                manifest["copied_bytes"] += st.st_size
                if manifest["copied_bytes"] > MAX_COPY_BYTES:
                    raise TooLarge("more than 2 GB to copy")
            entries[rel] = [st.st_size, st.st_mtime_ns]
        manifest["folders"].append({"path": folder, "entries": entries})
    (dest / "manifest.json").write_text(json.dumps(manifest), "utf-8")
    return manifest


def _manifest(dest: Path) -> dict:
    return json.loads((dest / "manifest.json").read_text("utf-8"))


def changes(dest: Path) -> list[dict]:
    """What changed in the folders since the snapshot: added, modified, deleted files."""
    out = []
    for i, f in enumerate(_manifest(dest)["folders"]):
        root, before = Path(f["path"]), f["entries"]
        now = set(walk(root)) if root.is_dir() else set()
        for rel in sorted(now | set(before)):
            if rel not in before:
                out.append({"folder": i, "path": f["path"], "rel": rel, "change": "added"})
            elif rel not in now:
                out.append({"folder": i, "path": f["path"], "rel": rel, "change": "deleted"})
            else:
                st = (root / rel).stat()
                size, mtime = before[rel]
                if st.st_size != size or (st.st_mtime_ns != mtime
                                          and not filecmp.cmp(root / rel, dest / str(i) / rel, shallow=False)):
                    out.append({"folder": i, "path": f["path"], "rel": rel, "change": "modified"})
    for entry in out:
        if entry["change"] != "deleted":
            st = (Path(entry["path"]) / entry["rel"]).stat()
            entry["stamp"] = [st.st_size, st.st_mtime_ns, st.st_ino, st.st_ctime_ns]
    return out


def _safe(root: Path, rel: str) -> Path:
    target = (root / rel).resolve()
    if not target.is_relative_to(root.resolve()):
        raise ValueError("path outside the folder")
    return target


def original(dest: Path, folder: int, rel: str) -> Path | None:
    """The snapshot copy of a file (None if the file did not exist before the turn)."""
    f = _manifest(dest)["folders"][folder]
    if rel not in f["entries"]:
        return None
    return _safe(dest / str(folder), rel)


def restore(dest: Path, only: list[tuple[int, str]] | None = None) -> list[dict]:
    """Put files back as they were at the snapshot. ``only`` = [(folder index, rel)]; None = every change.
    Files the turn added are moved to ``dest/undone/``."""
    done = []
    wanted = set(only) if only is not None else None
    manifest = _manifest(dest)
    for c in changes(dest):
        if wanted is not None and (c["folder"], c["rel"]) not in wanted:
            continue
        root = Path(manifest["folders"][c["folder"]]["path"])
        target = _safe(root, c["rel"])
        if c["change"] == "added":  # kept beside the snapshot rather than deleted outright
            kept = dest / "undone" / str(c["folder"]) / c["rel"]
            kept.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(target, kept)
        else:
            import tempfile
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=target.parent, prefix=".papermap-restore-") as work:
                tmp = Path(work) / "copy"
                _copy(_safe(dest / str(c["folder"]), c["rel"]), tmp)
                os.replace(tmp, target)
        done.append(c)
    return done


def remove(dest: Path) -> None:
    shutil.rmtree(dest, ignore_errors=True)
