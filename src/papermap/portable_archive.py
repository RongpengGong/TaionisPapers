"""PaperMap portable v1. ZIP64 stores opaque authenticated records.

Only fixed names, file lengths, a random salt and format header are visible.
The encrypted manifest commits to the complete set of entries, their order,
lengths, relative paths and SHA-256 digests. Every archive gets a fresh key.
The nonce is the unique (entry number, block number) pair under that key.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import unicodedata
import zipfile
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

HEADER = b"PaperMap portable\x00\x01"
BLOCK = 4 * 1024**2
MANIFEST_LIMIT = 128 * 1024**2
FILE_LIMIT = 500_000
BAD = "密码错误，或迁移包损坏、不完整。"
SHORT = "请设置至少 12 个字符的密码，并妥善保管。"
UNSAFE = "迁移包包含不安全的路径或文件，已停止。"
CHANGED = "备份期间文件发生变化，请等编辑结束后重试。"


class ArchiveError(ValueError):
    pass


def _cipher(password, salt):
    if not isinstance(password, str) or not 12 <= len(password) <= 1024:
        raise ArchiveError(SHORT)
    key = Scrypt(salt=salt, length=32, n=2**16, r=8, p=1).derive(password.encode())
    return AESGCM(key)


def _nonce(item: int, n: int):
    return item.to_bytes(4, "big") + n.to_bytes(8, "big")


def _safe(rel: str):
    if (not isinstance(rel, str) or len(rel) > 4000 or ":" in rel or "\\" in rel
            or any(ord(c) < 32 for c in rel) or any(part in {"", ".", ".."} or part.endswith((".", " "))
                                                   for part in rel.split("/"))):
        raise ArchiveError(UNSAFE)
    # Detect aliases on the default case-insensitive, normalizing macOS filesystem.
    return unicodedata.normalize("NFC", rel).casefold()


def _write(z, cipher, idx, src):
    digest = hashlib.sha256()
    total = n = 0
    with z.open(f"{idx:08d}", mode="w", force_zip64=True) as dst:
        while block := src.read(BLOCK):
            digest.update(block)
            dst.write(cipher.encrypt(_nonce(idx, n), block, HEADER))
            total += len(block)
            n += 1
    return {"size": total, "sha256": digest.hexdigest()}


def _read(z, cipher, idx, expected_size, target):
    info = z.getinfo(f"{idx:08d}")
    nblocks = (expected_size + BLOCK - 1) // BLOCK
    if info.file_size != expected_size + 16 * nblocks:
        raise ArchiveError(BAD)
    digest = hashlib.sha256()
    with z.open(info) as src:
        remaining = expected_size
        for n in range(nblocks):
            length = min(BLOCK, remaining)
            block = cipher.decrypt(_nonce(idx, n), src.read(length + 16), HEADER)
            if len(block) != length:
                raise ArchiveError(BAD)
            digest.update(block)
            if target is not None:
                target.write(block)
            remaining -= length
        if remaining or src.read(1):
            raise ArchiveError(BAD)
    return digest.hexdigest()


class Writer:
    """The caller owns a private temporary path and final atomic rename."""

    def __init__(self, path, password):
        salt = secrets.token_bytes(32)
        self.cipher = _cipher(password, salt)
        self.path = path
        self.salt = salt
        self.files = []
        self.names = set()

    def __enter__(self):
        self.z = zipfile.ZipFile(self.path, "x", allowZip64=True)
        try:
            self.z.writestr("format", HEADER + self.salt)
        except BaseException:
            self.z.close()
            raise
        return self

    def add(self, path, relative):
        name = _safe(relative)
        if name in self.names or len(self.files) >= FILE_LIMIT:
            raise ArchiveError(UNSAFE)
        self.names.add(name)
        if path.is_symlink() or not path.is_file():
            raise ArchiveError(UNSAFE)
        with path.open("rb") as src:
            before = os.fstat(src.fileno())
            item = _write(self.z, self.cipher, len(self.files) + 1, src)
            after = path.stat()
        if (not os.path.samestat(before, after) or before.st_size != item["size"]
                or before.st_mtime_ns != after.st_mtime_ns or before.st_size != after.st_size):
            raise ArchiveError(CHANGED)
        item["path"] = relative
        self.files.append(item)
        return item["sha256"]

    def finish(self, metadata):
        data = json.dumps({**metadata, "files": self.files}, ensure_ascii=False, separators=(",", ":")).encode()
        if len(data) > MANIFEST_LIMIT:
            raise ArchiveError(UNSAFE)
        self.z.writestr("length", len(data).to_bytes(8, "big"))
        _write(self.z, self.cipher, 0, io.BytesIO(data))

    def __exit__(self, *exc):
        self.z.close()


def _inspect(z, password):
    entries = z.infolist()
    if not 4 <= len(entries) <= FILE_LIMIT + 3 or len(set(z.namelist())) != len(entries):
        raise ArchiveError(BAD)
    if any(f.compress_type != zipfile.ZIP_STORED or f.file_size != f.compress_size or f.flag_bits & 1
           or f.is_dir() for f in entries):
        raise ArchiveError(BAD)
    if z.getinfo("format").file_size != len(HEADER) + 32 or z.getinfo("length").file_size != 8:
        raise ArchiveError(BAD)
    head = z.read("format")
    length = int.from_bytes(z.read("length"), "big")
    if not head.startswith(HEADER) or not 1 <= length <= MANIFEST_LIMIT:
        raise ArchiveError(BAD)
    cipher = _cipher(password, head[len(HEADER):])
    buf = io.BytesIO()
    _read(z, cipher, 0, length, buf)
    meta = json.loads(buf.getvalue())
    if not isinstance(meta, dict) or not isinstance(meta.get("files"), list) or len(meta["files"]) != len(entries) - 3:
        raise ArchiveError(BAD)
    seen = set()
    for item in meta["files"]:
        if not isinstance(item, dict):
            raise ArchiveError(BAD)
        key = _safe(item["path"])
        if key in seen or type(item["size"]) is not int or item["size"] < 0 or not re.fullmatch(
                "[a-f0-9]{64}", item["sha256"]):
            raise ArchiveError(BAD)
        seen.add(key)
    return cipher, meta


def read(path: Path, password: str, *, root=None, database=None, progress=None):
    """Authenticate in full even for verify-only. Write only to an empty staging directory."""
    from cryptography.exceptions import InvalidTag
    try:
        if root is not None and (root.is_symlink() or any(root.iterdir())):
            raise ArchiveError(UNSAFE)
        with zipfile.ZipFile(path, "r") as z:
            cipher, meta = _inspect(z, password)
            for i, item in enumerate(meta["files"], 1):
                dest = (root / item["path"]) if root is not None else (
                    database if item["path"] == "papermap.db" else None)
                if dest is not None:
                    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    if root and not dest.resolve().is_relative_to(root.resolve()):
                        raise ArchiveError(UNSAFE)
                    with dest.open("xb") as out:
                        digest = _read(z, cipher, i, item["size"], out)
                    dest.chmod(0o600)
                else:
                    digest = _read(z, cipher, i, item["size"], None)
                if digest != item["sha256"]:
                    raise ArchiveError(BAD)
                if progress:
                    progress(i, len(meta["files"]))
        return meta
    except ArchiveError:
        raise
    except (InvalidTag, zipfile.BadZipFile, OverflowError, TypeError, KeyError, ValueError, RuntimeError,
            EOFError, RecursionError):
        raise ArchiveError(BAD) from None
