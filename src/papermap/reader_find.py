"""Bounded in-memory PDF search and a disposable on-disk glyph cache."""
from __future__ import annotations

import hashlib
import json
import zlib
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

import pymupdf

from . import native_core

# Match Page.search_for, which joins hyphenated words. Snippets use original
# positions instead, so a hit may have two rectangles on the unmodified page.
_FLAGS = (pymupdf.TEXT_DEHYPHENATE | pymupdf.TEXT_PRESERVE_WHITESPACE
          | pymupdf.TEXT_PRESERVE_LIGATURES | pymupdf.TEXT_MEDIABOX_CLIP)


def _text_bytes(text) -> int | None:
    """Charge the actual MuPDF pool. Unknown bindings can search without retention."""
    try:
        # Some PyMuPDF wheels expose TextPage.poolsize but no longer export the
        # Pool constructor it uses. Borrow the existing pool, never own/free it.
        size = pymupdf.mupdf.ll_fz_pool_size(text.this.m_internal.pool)
    except (AttributeError, TypeError, RuntimeError):
        try:
            size = text.poolsize()
        except (AttributeError, TypeError, RuntimeError):
            return None
    # Even small / image-only pages can have a zero-byte spill pool. Charge
    # their initial block and wrappers too, so expensive blank pages stay warm.
    return size + 8192 if isinstance(size, int) and size >= 0 else None


class _PythonLayout:
    """Source-only fallback matching PdfLayout. Account conservatively for Python objects."""

    def __init__(self, raw):
        self.lines = [(line["bbox"], [(c["bbox"], c["c"]) for span in line["spans"] for c in span["chars"]])
                      for block in raw["blocks"] if block["type"] == 0 for line in block["lines"]]
        self.byte_size = 512 * (1 + len(self.lines) + sum(len(chars) for _, chars in self.lines))

    def snippets(self, boxes):
        return [self.snippet(*box) for box in boxes]

    def snippet(self, x0, y0, x1, y1):
        left, top, right, bottom = x0 - 120, y0 - 2, x1 + 120, y1 + 2
        pieces = []
        for (x0, y0, x1, y1), chars in self.lines:
            if x1 <= left or y1 <= top or x0 >= right or y0 >= bottom:
                continue
            pieces.append("".join(c for (cx0, cy0, cx1, cy1), c in chars
                                  if cx1 > left and cy1 > top and cx0 < right and cy0 < bottom))
        return " ".join(" ".join(pieces).split())[:160]


def _layout(page):
    raw = page.get_textpage().extractRAWDICT()
    core = native_core.engine()
    if core is not None:
        try:
            return core.PdfLayout(raw)
        except (OverflowError, UnicodeError, TypeError, ValueError):
            # A font can produce text that cannot be represented as UTF-8.
            pass
    return _PythonLayout(raw)


class GeometryCache:
    """Direct-mapped slots cap the cache without a directory walk or a second database.

    Consecutive pages go to distinct slots. Different documents can evict
    each other, but the full digest, engine version and page must all match
    before we reuse a layout. No queries or OCR text are persisted here.
    """

    SLOTS = 1024
    SLOT_BYTES = 128 << 10
    MAX_RAW = 8 << 20

    def __init__(self, root: Path, revision: str):
        self.root = root / "geometry-v1"
        key = f"{revision}/{pymupdf.VersionBind}/{pymupdf.VersionFitz}"
        self.key = hashlib.sha256(key.encode()).digest()
        self.start = int.from_bytes(self.key[:4], "little")

    def _slot(self, page: int):
        return self.root / f"{(self.start + page) % self.SLOTS}.z"

    def _header(self, page: int):
        return self.key + page.to_bytes(4, "little")

    def load(self, page: int):
        core = native_core.engine()
        if core is None or page >= self.SLOTS:
            return None
        try:
            with self._slot(page).open("rb") as f:
                data = f.read(self.SLOT_BYTES + 1)
            key = self._header(page)
            if len(data) > self.SLOT_BYTES or not data.startswith(key):
                return None
            payload = data[len(key):]
            if payload.startswith(b"\0"):
                return core.PdfLayout.from_packed(payload[1:])
            if not payload.startswith(b"\1"):
                return None
            decoder = zlib.decompressobj()
            raw = decoder.decompress(payload[1:], self.MAX_RAW + 1)
            if not decoder.eof or decoder.unused_data or len(raw) > self.MAX_RAW:
                return None
            return core.PdfLayout.from_packed(raw)
        except (OSError, ValueError, zlib.error):
            return None

    def save(self, page: int, layout):
        if page >= self.SLOTS or isinstance(layout, _PythonLayout):
            return
        raw = layout.packed()
        if raw is None:
            return
        key = self._header(page)
        if len(key) + 1 + len(raw) <= self.SLOT_BYTES:
            data = key + b"\0" + raw
        else:
            # Only unusually dense pages need a second compression pass.
            data = key + b"\1" + zlib.compress(raw, 1)
            if len(data) > self.SLOT_BYTES:
                return
        tmp = None
        try:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=self.root, delete=False) as f:
                tmp = Path(f.name)
                f.write(data)
            tmp.replace(self._slot(page))
        except OSError:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass


@dataclass(slots=True)
class _Page:
    text: pymupdf.TextPage
    rotation: pymupdf.Matrix
    layout: Any = None


class Book:
    """A forward scan must not evict the entire previous scan of a long PDF.

    Admit pages until either bound is reached and stream the remainder. No
    live Document or Page is held between searches, even on Windows.
    """

    def __init__(self, max_bytes: int = 32 << 20, max_pages: int = 96):
        self.max_bytes = max_bytes
        self.max_pages = max_pages
        self.bytes = 0
        self.pages: dict[int, _Page] = {}
        self.auto = None
        self.results: OrderedDict[tuple[str, int], bytes] = OrderedDict()
        self.result_bytes = 0
        self.page_count = 0
        self._partial = None

    def native_only(self, cache) -> bool:
        # Never replay a native result over an OCR override, or suppress a retry
        # on a scanned document. Test actual existence, even for an empty folder.
        if cache is None:
            return True
        if self.auto is not False:
            return False
        try:
            cache.stat()
        except FileNotFoundError:
            return True
        except OSError:
            pass
        return False

    def recall(self, query, limit):
        key = (query, limit)
        if key not in self.results:
            return None
        self.results.move_to_end(key)
        return json.loads(self.results[key])  # callers can mutate hits and rectangles

    def remember(self, query, limit, hits):
        key = (query, limit)
        if len(query) > 256 or len(hits) > 300 or key in self.results:
            return
        self._save(key, json.dumps(hits, separators=(",", ":")).encode())

    def collect(self, token: str, query: str, start: int, end: int, hits: list, native_only: bool):
        """One bounded in-flight result. Never replay a cancelled or interleaved prefix."""
        if start == 0:
            self._partial = (token, 0, bytearray(b"[")) if len(query) <= 256 else None
        if not self._partial or self._partial[:2] != (token, start):
            return
        _, _, data = self._partial
        self._partial = None
        if not native_only or (query, 0) in self.results or len(hits) > 2048:
            return
        if hits:
            chunk = json.dumps(hits, separators=(",", ":")).encode()[1:-1]
            if len(data) + len(chunk) + 2 > min(512 << 10, self.max_bytes - self.bytes):
                return
            if len(data) > 1:
                data.extend(b",")
            data.extend(chunk)
        if end == self.page_count:
            self._save((query, 0), bytes(data) + b"]")
        else:
            self._partial = (token, end, data)

    def _save(self, key, data):
        query, _ = key
        # At most 512 KiB, charged to the same budget as text and geometry.
        charge = len(data) + 4 * len(query) + 256
        if charge > 512 << 10:
            return
        while self.results and (len(self.results) >= 8 or self.result_bytes + charge > 512 << 10
                                or self.bytes + charge > self.max_bytes):
            (old, _), payload = self.results.popitem(last=False)
            released = len(payload) + 4 * len(old) + 256
            self.result_bytes -= released
            self.bytes -= released
        if self.bytes + charge <= self.max_bytes:
            self.results[key] = data
            self.result_bytes += charge
            self.bytes += charge

    def text_page(self, doc, i: int):
        entry = self.pages.get(i)
        page = None
        if entry is None:
            page = doc[i]
            entry = _Page(page.get_textpage(flags=_FLAGS), page.rotation_matrix)
            if len(self.pages) < self.max_pages:
                size = _text_bytes(entry.text)
                if size is not None and size <= self.max_bytes - self.bytes:
                    self.pages[i] = entry
                    self.bytes += size
        return entry, page

    def find(self, doc, i: int, query: str, remaining: int, storage: GeometryCache | None = None):
        entry, page = self.text_page(doc, i)
        rects = entry.text.search(query, quads=False)
        if not rects:
            return []
        layout = entry.layout
        if layout is None:
            layout = storage.load(i) if storage else None
            if layout is None:
                layout = _layout(page if page is not None else doc[i])
                if storage:
                    storage.save(i, layout)
            if i in self.pages and layout.byte_size <= self.max_bytes - self.bytes:
                entry.layout = layout
                self.bytes += layout.byte_size
        boxes = rects[:remaining]
        snippets = layout.snippets([(r.x0, r.y0, r.x1, r.y1) for r in boxes])
        return [{"page": i, "rect": [round(v, 2) for v in rect * entry.rotation], "context": snippet}
                for rect, snippet in zip(boxes, snippets, strict=True)]


class Books:
    """One search worker, two warm tabs. Keys are content hashes, never filenames."""

    def __init__(self):
        self.books: OrderedDict[str, Book] = OrderedDict()

    def get(self, revision: str) -> Book:
        if revision not in self.books:
            if len(self.books) >= 2:
                self.books.popitem(last=False)
            self.books[revision] = Book()
        self.books.move_to_end(revision)
        return self.books[revision]

    def discard(self, revision: str):
        self.books.pop(revision, None)
