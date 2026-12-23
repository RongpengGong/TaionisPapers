"""A persisted shortcut exclusively for passive background maintenance.

The authoritative SHA-256 used for replacement, evidence, downloads, rendering
and translation publication never comes from this table.
"""
from __future__ import annotations

import json
import os
import re
import stat
import sys
from functools import lru_cache
from pathlib import Path

from . import evidence, pdf_extract
from .registry import Registry


class OfflineFile(OSError):
    """Leave a cloud placeholder and its existing index untouched."""


@lru_cache(maxsize=1)
def _windows_api():
    # st_ctime on Windows is creation time. FILE_BASIC_INFO.ChangeTime also
    # changes on an in-place edit with a deliberately restored last-write time.
    import ctypes
    from ctypes import wintypes

    class FileBasicInfo(ctypes.Structure):
        _fields_ = [(k, ctypes.c_longlong) for k in ("creation", "access", "write", "change")] + [
            ("attributes", wintypes.DWORD)]

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = api.CreateFileW
    open_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                          wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    open_file.restype = wintypes.HANDLE
    info = api.GetFileInformationByHandleEx
    info.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    info.restype = wintypes.BOOL
    close = api.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    return open_file, info, close, FileBasicInfo, wintypes.HANDLE(-1).value


def _windows_change(path: Path) -> int | None:
    import ctypes

    open_file, info, close, file_basic_info, invalid = _windows_api()
    handle = open_file(str(path), 0x80, 7, None, 3, 0, None)  # attributes only; share read/write/delete
    if handle == invalid:
        return None
    try:
        data = file_basic_info()
        if info(handle, 0, ctypes.byref(data), ctypes.sizeof(data)) and data.change:
            return data.change
    finally:
        close(handle)
    return None


def fingerprint(path: Path, *, passive: bool = True) -> str | None:
    meta = path.stat()
    if not stat.S_ISREG(meta.st_mode):
        raise OSError("expected a regular file")
    if passive:
        flags = getattr(meta, "st_flags", 0)
        attrs = getattr(meta, "st_file_attributes", 0)
        if ((sys.platform == "darwin" and flags & 0x40000000)
                or attrs & (stat.FILE_ATTRIBUTE_OFFLINE | 0x40000 | 0x400000)):  # recall on open/data access
            raise OfflineFile("not downloaded")
    changed = _windows_change(path) if os.name == "nt" else meta.st_ctime_ns
    if not meta.st_ino or not changed:
        return None
    return json.dumps((str(path.absolute()), meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns,
                       changed, getattr(meta, "st_birthtime_ns", None)), separators=(",", ":"))


def revision(registry: Registry, paper_id: int, path: Path, *, force: bool = False) -> str:
    stamp = fingerprint(path, passive=not force)
    if stamp and not force:
        row = registry.one("SELECT sha256 FROM maintenance_revisions WHERE paper_id=? AND fingerprint=?",
                           (paper_id, stamp))
        if row and re.fullmatch(r"[a-f0-9]{64}", row["sha256"]):
            return row["sha256"]
    # On a filesystem without a stable identity a process-local stat cache is
    # not sufficient either. Force explicitly bypasses both caches.
    digest = (pdf_extract.sha256_file(path) if force or not stamp
              else evidence.document_revision(path))
    if stamp:
        if fingerprint(path, passive=not force) != stamp:
            raise OSError("file changed while hashing")
        registry.execute("INSERT INTO maintenance_revisions(paper_id,fingerprint,sha256) "
                         "SELECT id,?,? FROM papers WHERE id=? "
                         "ON CONFLICT(paper_id) DO UPDATE SET fingerprint=excluded.fingerprint,sha256=excluded.sha256",
                         (stamp, digest, paper_id))
    return digest
