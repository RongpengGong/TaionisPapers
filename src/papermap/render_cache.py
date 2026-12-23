"""A soft disk budget for reproducible reader PNGs. OCR, originals and notes are out of scope."""
from __future__ import annotations

import logging
import os
import re
import stat
import threading
import time
from collections import Counter
from pathlib import Path

from . import native_core, pdf_tasks

log = logging.getLogger(__name__)
_DIGEST = re.compile(r"[0-9a-f]{64}")
_IMAGE = re.compile(r"(0|[1-9][0-9]*)-(?:1\.0|1\.5|2\.0|2\.5|3\.0)\.png")
_PNG = b"\x89PNG\r\n\x1a\n"
_GRACE_NS = 120 * 1_000_000_000


def _victims(entries, budget):
    core = native_core.engine()
    if core is not None:
        return core.render_victims(entries, budget)
    keep = {}
    total = 0
    eligible = []
    for i, (page, stamp, size, pinned) in enumerate(entries):
        total += size
        best = keep.setdefault(page, i)
        if (pinned, stamp) > (entries[best][3], entries[best][1]):
            keep[page] = i
        if not pinned:
            eligible.append(i)
    eligible.sort(key=lambda i: (keep[entries[i][0]] == i, entries[i][1], -entries[i][2], i))
    selected = []
    for i in eligible:
        if total <= budget:
            break
        total -= entries[i][2]
        selected.append(i)
    return selected


def _regular(st):
    return stat.S_ISREG(st.st_mode) and st.st_nlink == 1


def _fingerprint(st):
    return st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size, st.st_ctime_ns


class PageImages:
    """One per local server. Never scan on the request thread or for every hit."""

    def __init__(self, root: Path, start_worker, *, limit=1024 << 20, target=832 << 20):
        self.root, self.start_worker = root, start_worker
        self.limit, self.target = limit, target
        self.lock = threading.Lock()
        self.active: Counter[Path] = Counter()
        self.running = False
        self.next_check = 0.
        self.written = 0

    def acquire(self, path: Path, created: bool):
        """Under the same per-path lock used for rendering and eviction."""
        with self.lock:
            self.active[path] += 1
        try:
            st = path.lstat()
            # Coarse recency survives restarts without writing on every scroll.
            if (not created and _regular(st) and time.time_ns() - st.st_mtime_ns > _GRACE_NS
                    and not path.parent.is_symlink() and not self.root.is_symlink() and not self.root.parent.is_symlink()):
                os.utime(path, follow_symlinks=False)
        except (OSError, NotImplementedError):
            return
        with self.lock:
            if created:
                self.written += st.st_size
            now = time.monotonic()
            if self.running or (now < self.next_check and self.written < 32 << 20):
                return
            self.running = True
            self.next_check = now + 120
            self.written = 0
        try:
            if self.start_worker(self._run, "reader-image-cache"):
                return
        except (RuntimeError, OSError):
            log.debug("Reader cache worker unavailable", exc_info=True)
        with self.lock:
            self.running = False

    def release(self, path: Path):
        with self.lock:
            self.active[path] -= 1
            if self.active[path] <= 0:
                del self.active[path]

    def _run(self):
        try:
            self.trim()
        except OSError:
            log.debug("Reader cache unavailable", exc_info=True)
        finally:
            with self.lock:
                self.running = False

    def _files(self):
        if self.root.is_symlink() or self.root.parent.is_symlink() or not self.root.is_dir():
            return
        for folder in self.root.iterdir():
            if not _DIGEST.fullmatch(folder.name) or folder.is_symlink() or not folder.is_dir():
                continue
            try:
                for path in folder.iterdir():
                    match = _IMAGE.fullmatch(path.name)
                    if match:
                        try:
                            st = path.lstat()
                        except OSError:
                            continue
                        if _regular(st):
                            yield path, (folder.name, match[1]), st
            except OSError:
                continue

    def trim(self) -> int:
        """Revalidate file identity and active responses before each removal."""
        cutoff = time.time_ns() - _GRACE_NS
        with self.lock:
            active = set(self.active)
        groups, files, entries = {}, [], []
        total = 0
        for path, key, st in self._files():
            total += st.st_size
            files.append((path, _fingerprint(st)))
            entries.append((groups.setdefault(key, len(groups)), max(0, st.st_mtime_ns), st.st_size,
                            path in active or st.st_mtime_ns >= cutoff))
        if total <= self.limit:
            return 0
        removed = 0
        for i in _victims(entries, self.target):
            path, before = files[i]
            with pdf_tasks.key_lock(path):
                with self.lock:
                    if path in self.active:
                        continue
                try:
                    if self.root.is_symlink() or self.root.parent.is_symlink() or path.parent.is_symlink():
                        continue
                    st = path.lstat()
                    if not _regular(st) or _fingerprint(st) != before:
                        continue
                    with path.open("rb") as f:
                        if f.read(8) != _PNG:
                            continue
                    if _fingerprint(path.lstat()) == before:
                        path.unlink()
                        removed += st.st_size
                except OSError:
                    continue
        return removed
