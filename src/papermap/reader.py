"""PDF page images, native and local OCR text, search, outline and annotations."""

from __future__ import annotations

import atexit
import json
import logging
import math
import multiprocessing
import os
import re
import secrets
import sys
import threading
import time
from bisect import bisect_right
from collections import OrderedDict
from contextlib import nullcontext
from datetime import date
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Callable

import pymupdf
import yaml

from . import ocr, pdf_tasks, reader_find, search_aux
from .evidence import document_revision
from .kb_writer import atomic_write
from .registry import Registry

COLORS = {"yellow": "#ffe066", "green": "#8ce99a", "blue": "#74c0fc", "pink": "#faa2c1"}
COLOR_NAMES = {"yellow": "黄", "green": "绿", "blue": "蓝", "pink": "粉"}
ALLOWED_SCALES = (1.0, 1.5, 2.0, 2.5, 3.0)


class DocCache:
    """A few open documents shared between requests (PyMuPDF is not thread-safe per doc)."""

    def __init__(self, size: int = 4):
        self.size = size
        self.docs: OrderedDict[str, tuple[pymupdf.Document, threading.Lock]] = OrderedDict()
        self.paths: dict[str, Path] = {}
        self.lock = threading.Lock()

    def release(self, path: Path) -> None:
        """Close cached documents at ``path`` or inside it (a folder). Windows cannot move or
        delete a file another handle still has open; the reader reopens it when needed."""
        target = Path(path).resolve()
        with self.lock:
            for key, p in list(self.paths.items()):
                if p == target or target in p.parents:
                    entry = self.docs.pop(key, None)
                    self.paths.pop(key, None)
                    if entry is not None:
                        doc, lock = entry
                        with lock:
                            doc.close()

    def get(self, path: Path) -> tuple[pymupdf.Document, threading.Lock]:
        key = document_revision(path)
        with self.lock:
            if key in self.docs:
                self.docs.move_to_end(key)
                return self.docs[key]
            entry = (pymupdf.open(path), threading.Lock())
            self.docs[key] = entry
            self.paths[key] = Path(path).resolve()
            while len(self.docs) > self.size:
                # An in-flight request may still own the document and its lock.
                old, _ = self.docs.popitem(last=False)
                self.paths.pop(old, None)
            return entry


DOCS = DocCache()


@lru_cache(maxsize=8)
def _geometry(path: Path, revision: str) -> tuple:
    doc, lock = DOCS.get(path)
    with lock:
        sizes = tuple((round(r.width, 2), round(r.height, 2)) for r in (p.rect for p in doc))
        toc = tuple((lvl, " ".join(title.split()), max(1, pg)) for lvl, title, pg, *_ in doc.get_toc())
    if document_revision(path) != revision:
        raise OSError("PDF changed while reading its outline")
    return sizes, toc


def info(path: Path) -> dict:
    sizes, toc = _geometry(path, document_revision(path))
    # The HTTP route enriches this dict with per-paper annotations and version.
    return {"pages": [{"w": w, "h": h} for w, h in sizes],
            "toc": [{"level": n, "title": title, "page": pg} for n, title, pg in toc]}


_POOL = None
_POOL_LOCK = threading.RLock()
_POOL_IDLE = 120
_TIMER = None
_LAST = 0.
_ACTIVE = 0
_SEARCH_LOCK = threading.Lock()


class _ReaderPool:
    """Keep searches on one of two workers so they can reuse a parsed document."""

    def __init__(self):
        self.workers = [None, None]
        self.pending = [0, 0]
        self.searching = False
        self.lock = threading.Lock()

    def submit(self, fn, *args):
        search = fn is _search or fn is _warm_search
        with self.lock:
            # Search is serialized by _SEARCH_LOCK. Keep page turns off its queue,
            # even if many other requests are waiting for text or images.
            i = 1 if search or (not self.searching and self.pending[0] > self.pending[1]) else 0
            if self.workers[i] is None:
                self.workers[i] = pdf_tasks.new_worker()
            future = self.workers[i].submit(fn, *args)
            self.pending[i] += 1
            if search:
                self.searching = True

        def done(_):
            with self.lock:
                self.pending[i] -= 1
                if search:
                    self.searching = False

        future.add_done_callback(done)
        return future

    def release_search(self, token: str):
        # Best effort on cancellation. Do not start a worker or block the
        # event loop waiting for another tab to finish its current batch.
        with self.lock:
            worker = self.workers[1]
            if worker is not None:
                try:
                    worker.submit(_release_search, token)
                except (OSError, RuntimeError):
                    pass  # the process is already exiting

    def shutdown(self, **kwargs):
        for worker in self.workers:
            if worker is not None:
                worker.shutdown(**kwargs)


def _render_pool():
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = _ReaderPool()
        return _POOL


def _reset_pool(*, wait: bool = False) -> None:
    global _POOL, _TIMER
    with _POOL_LOCK:
        if _TIMER is not None:
            _TIMER.cancel()
            _TIMER = None
        pool, _POOL = _POOL, None
    if pool is not None:
        pool.shutdown(wait=wait, cancel_futures=True)


atexit.register(_reset_pool)


def _schedule_idle(delay):
    global _TIMER
    _TIMER = threading.Timer(delay, _release_idle)
    _TIMER.daemon = True
    _TIMER.start()


def _release_idle():
    global _TIMER
    with _POOL_LOCK:
        if _TIMER is not threading.current_thread():
            return
        _TIMER = None
        remaining = _LAST + _POOL_IDLE - time.monotonic()
        if _ACTIVE:
            return  # the last completing job will schedule a new check
        if remaining > 0:
            _schedule_idle(remaining)
        else:
            _reset_pool()


def _interactive(fn, *args, timeout=None):
    """Only fall back before dispatch. Never replay a worker crash in the UI."""
    global _ACTIVE, _LAST
    from concurrent.futures.process import BrokenProcessPool

    try:
        with _POOL_LOCK:
            pool = _render_pool()
            task = pool.submit(fn, *args)
            _ACTIVE += 1
    except BrokenProcessPool:
        _reset_pool()
        raise
    except (RuntimeError, OSError, ImportError):
        _reset_pool()
        return fn(*args)
    try:
        return task.result(timeout=timeout)
    except BrokenProcessPool:
        with _POOL_LOCK:
            if _POOL is pool:
                _reset_pool()
        raise
    finally:
        with _POOL_LOCK:
            _ACTIVE -= 1
            _LAST = time.monotonic()
            if _POOL is not None and _TIMER is None and not _ACTIVE:
                _schedule_idle(_POOL_IDLE)


def render_page_file(path: str, page: int, scale: float, out: str) -> None:
    """Render one page to ``out`` (runs in a worker process; also the in-process fallback)."""
    target = Path(out)
    with pymupdf.open(path) as doc:
        if not 0 <= page < doc.page_count:
            raise IndexError(page)
        data = doc[page].get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).tobytes("png")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = NamedTemporaryFile(dir=target.parent, delete=False)
    try:
        with tmp:
            tmp.write(data)
        Path(tmp.name).replace(target)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def render(path: Path, page: int, scale: float, cache_dir: Path, *,
           reserve: Callable[[Path, bool], None] | None = None) -> Path:
    """PNG of one page, cached on disk by file content + page + scale."""
    scale = min(ALLOWED_SCALES, key=lambda s: abs(s - scale))
    digest = document_revision(path)
    out = cache_dir / digest / f"{page}-{scale}.png"
    with pdf_tasks.key_lock(out):
        created = not out.exists()
        if created:
            _interactive(render_page_file, str(path), page, scale, str(out), timeout=120)
            if document_revision(path) != digest:
                out.unlink(missing_ok=True)
                raise OSError("PDF changed while rendering")
        if reserve is not None:
            reserve(out, created)
        return out


def page_layer(path: Path, page: int, cache: Path | None = None, *, force: bool = False) -> dict:
    """Display-coordinate words from the native text layer or the local scan cache."""
    # Use a separate document so that slow OCR does not block PNG rendering.
    with pymupdf.open(path) as doc:
        if not 0 <= page < doc.page_count:
            raise IndexError(page)
        pg = doc[page]
        native = pg.get_text("words", sort=False) if not force else None
        found = ocr.page_words(pg, cache, force=force, native=native) if cache else None
        if found:
            return {"words": found, "source": "ocr"}
        words = []
        rotation = pg.rotation_matrix
        if native is None:
            native = pg.get_text("words", sort=False)
        for x0, y0, x1, y1, text, block, line, _ in native:
            rect = pymupdf.Rect(x0, y0, x1, y1) * rotation
            words.append([*[round(v, 2) for v in rect], text, f"{block}-{line}"])
        layer = {"words": words, "source": "pdf"}
        if found == []:
            layer["message"] = "本页没有识别到文字。"
        return layer


LAYER_VERSION = "v1"


def _layer_job(path: str, page: int, ocr_cache: str, force: bool = False) -> dict:
    """In a worker process: the page's words (native text, or recognised if the page is a scan)."""
    return page_layer(Path(path), page, Path(ocr_cache), force=force)


def page_layer_cached(path: Path, page: int, ocr_cache: Path, layer_dir: Path, *, force: bool = False) -> dict:
    """``page_layer`` for the reader: cached on disk by file content, computed in a worker process.

    Text extraction and the scan check hold the GIL for 100–250 ms a page, which made the window stutter
    while scrolling through pages for the first time (perfmon, 2026-12-14)."""
    digest = document_revision(path)
    out = layer_dir / LAYER_VERSION / digest / f"{page}.json"
    with pdf_tasks.key_lock(out):
        if force:
            if pdf_tasks.enabled():
                layer = _interactive(_layer_job, str(path), page, str(ocr_cache), True, timeout=300)
            else:
                layer = page_layer(path, page, ocr_cache, force=True)
            if document_revision(path) != digest:
                raise OSError("PDF changed during OCR")
            return layer
        return _read_layer(path, page, ocr_cache, digest, out)


def _read_layer(path: Path, page: int, ocr_cache: Path, digest: str, out: Path) -> dict:
    recognised = ocr.cached_words(ocr_cache / f"{page}.json")
    if recognised:
        return {"words": recognised, "source": "ocr"}
    try:
        return json.loads(out.read_bytes())
    except (FileNotFoundError, ValueError):
        pass
    layer = _interactive(_layer_job, str(path), page, str(ocr_cache), timeout=300)
    if document_revision(path) != digest:
        raise OSError("PDF changed while reading its text")
    # only real native text is cached: recognised pages live in the OCR cache, and a scan whose
    # recognition failed must be tried again next time (48 characters: ocr.scan_like's threshold)
    if layer.get("source") == "pdf" and sum(len(w[4].strip()) for w in layer["words"]) >= 48:
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = NamedTemporaryFile(dir=out.parent, delete=False)
            with tmp:
                tmp.write(json.dumps(layer, ensure_ascii=False, separators=(",", ":")).encode())
            Path(tmp.name).replace(out)
        except OSError:
            pass
    return layer


def words(path: Path, page: int) -> list[list]:
    return page_layer(path, page)["words"]


def _ocr_hits(words: list, query: str, number: int, limit: int) -> list[dict]:
    parts, starts, offset = [], [], 0
    previous = None
    for word in words:
        if previous is not None:
            sep = ocr.word_separator(previous[4], word[4]) if previous[5] == word[5] else " "
            parts.append(sep)
            offset += len(sep)
        starts.append(offset)
        parts.append(word[4])
        offset += len(word[4])
        previous = word
    text = "".join(parts)
    hits = []
    for match in re.finditer(re.escape(query), text, re.I):
        first = max(0, bisect_right(starts, match.start())-1)
        idx = first
        rect = pymupdf.Rect(words[first][:4])
        while idx + 1 < len(words) and starts[idx+1] < match.end() and words[idx+1][5] == words[first][5]:
            idx += 1
            rect |= pymupdf.Rect(words[idx][:4])
        hits.append({"page": number, "rect": list(rect),
                     "context": text[max(0, match.start()-65):match.end()+65]})
        if len(hits) >= limit:
            break
    return hits


_BOOKS = reader_find.Books()


# Only the isolated search worker can retain one PDF between batches.
# Never retain it across completed searches or where it can lock a file.
_ACTIVE_SCAN: tuple[str, pymupdf.Document] | None = None


def _release_search(token: str) -> None:
    global _ACTIVE_SCAN
    if _ACTIVE_SCAN and _ACTIVE_SCAN[0] == token:
        doc = _ACTIVE_SCAN[1]
        _ACTIVE_SCAN = None
        doc.close()


def _scan_document(path: Path, token: str):
    global _ACTIVE_SCAN
    if not token or os.name == "nt" or multiprocessing.parent_process() is None:
        return pymupdf.open(path)
    if _ACTIVE_SCAN and _ACTIVE_SCAN[0] != token:
        _release_search(_ACTIVE_SCAN[0])
    if not _ACTIVE_SCAN:
        _ACTIVE_SCAN = token, pymupdf.open(path)
    return nullcontext(_ACTIVE_SCAN[1])


def search(path: Path, query: str, limit: int = 300, cache: Path | None = None,
           *, revision: str | None = None) -> list[dict]:
    query = query.strip()
    if len(query) < 2 or limit < 1:
        return []
    with _SEARCH_LOCK:  # no unbounded queue of whole-document jobs
        if pdf_tasks.enabled():
            return _interactive(_search, path, query, limit, cache, revision)
        return _search(path, query, limit, cache, revision)


def warm_search(path: Path, revision: str) -> None:
    """Best effort. A page turn or a real search always takes precedence."""
    if not pdf_tasks.enabled() or not _SEARCH_LOCK.acquire(blocking=False):
        return
    try:
        _interactive(_warm_search, path, revision)
    except (OSError, RuntimeError, ValueError):
        logging.getLogger(__name__).debug("Reader prefetch skipped", exc_info=True)
    finally:
        _SEARCH_LOCK.release()


def _warm_search(path: Path, revision: str) -> None:
    if document_revision(path) != revision:
        return
    book = _BOOKS.get(revision)
    if book.auto is not None and 0 in book.pages:
        return
    with pymupdf.open(path) as doc:
        if book.auto is None:
            book.auto = ocr.scanned_document(doc)
        if not book.auto and doc.page_count:
            book.text_page(doc, 0)  # no OCR, remote services, or writes
    if document_revision(path) != revision:
        _BOOKS.discard(revision)


def search_batches(path: Path, query: str, cache: Path | None = None, *,
                   revision: str | None = None, layout_dir: Path | None = None):
    """Pull-based, complete PDF search. Stop scheduling work when the client goes away.

    No search lock or pending job is held across a yield. A cold search
    returns as soon as the first matching page is ready, then amortizes IPC
    over small batches. Pages and rectangles stay in MuPDF's exact order.
    """
    query = query.strip()
    if len(query) < 2 and not search_aux.han_only([query]):
        yield {"hits": [], "scanned": 0, "pages": 0, "done": True}
        return
    revision = revision or document_revision(path)
    token = secrets.token_hex(12)
    start, seen = 0, False
    pending = False
    try:
        while True:
            args = path, query, sys.maxsize, cache, revision, (token, start, seen), layout_dir
            with _SEARCH_LOCK:
                if pdf_tasks.enabled():
                    hits, end, pages = _interactive(_search, *args)
                    pending = end < pages
                else:
                    hits, end, pages = _search(*args)
            # One dense page can itself have many hundreds of matches.
            for offset in range(0, max(1, len(hits)), 128):
                last = offset + 128 >= len(hits)
                yield {"hits": hits[offset:offset + 128], "scanned": end if last else start,
                       "pages": pages, "done": last and end == pages}
            if end == pages:
                return
            start, seen = end, seen or bool(hits)
    finally:
        if pending and os.name != "nt":
            with _POOL_LOCK:
                if _POOL is not None:
                    _POOL.release_search(token)


def _search(path: Path, query: str, limit: int, cache: Path | None,
            revision: str | None = None, cursor: tuple[str, int, bool] | None = None,
            layout_dir: Path | None = None):
    actual = document_revision(path)
    if revision is not None and actual != revision:
        raise OSError("PDF changed before search")
    book = _BOOKS.get(actual)
    token, start, seen = cursor or ("", 0, False)
    if not start and book.native_only(cache):
        previous = book.recall(query, 0 if cursor else limit)
        if previous is not None and actual == document_revision(path) and book.native_only(cache):
            return (previous, book.page_count, book.page_count) if cursor else previous
    hits = []
    end = start
    storage = reader_find.GeometryCache(layout_dir, actual) if layout_dir else None
    try:
        with _scan_document(path, token) as doc:
            book.page_count = doc.page_count
            if cache is not None and book.auto is None:
                book.auto = ocr.scanned_document(doc)
            native_only = book.native_only(cache)
            deadline = time.monotonic() + 0.075
            for i in range(start, book.page_count):
                # Consult the current OCR file, even after a manual replacement.
                found = None
                if not native_only:
                    found = (ocr.page_words(doc[i], cache, automatic=True) if book.auto
                             else ocr.cached_words(cache / f"{i}.json"))
                if found:
                    hits.extend(_ocr_hits(found, query, i, limit - len(hits)))
                else:
                    hits.extend(book.find(doc, i, query, limit - len(hits), storage))
                end = i + 1
                if len(hits) >= limit:
                    break
                if cursor and ((hits and not seen) or len(hits) >= 128
                               or end - start >= 32 or time.monotonic() >= deadline):
                    break
        if actual != document_revision(path):
            raise OSError("PDF changed during search")
        native_only = native_only and book.native_only(cache)
        if cursor:
            book.collect(token, query, start, end, hits, native_only)
            if end == book.page_count:
                _release_search(token)
            return hits, end, book.page_count
        if native_only:
            book.remember(query, limit, hits)
    except Exception:
        _release_search(token)
        _BOOKS.discard(actual)
        raise
    return hits


# ---------------------------------------------------------------- annotations
def annotations_md(registry: Registry, paper_id: int, title: str, language: str) -> str:
    return _format_annotations(registry.annotations(paper_id), title, language)


def _format_annotations(rows, title: str, language: str) -> str:
    zh = language != "en"
    front = {"title": title, "annotations": len(rows), "updated": date.today().isoformat()}
    out = ["---", yaml.safe_dump(front, allow_unicode=True, sort_keys=False, width=10**6).strip(), "---", "",
           f"# {'标注' if zh else 'Annotations'} · {title}", "",
           ("> 在 Taionis Papers 阅读器里做的高亮和批注（自动生成；要修改请在阅读器里改）。" if zh
            else "> Highlights and notes made in the Taionis Papers reader (generated; edit them in the reader)."), ""]
    for r in rows:
        color = COLOR_NAMES.get(r["color"], r["color"]) if zh else r["color"]
        out.append(f"- **p.{r['page'] + 1}** · {color} — “{' '.join((r['text'] or '').split())}”")
        if r["note"]:
            out.append(f"    - {r['note']}")
    return "\n".join(out).rstrip() + "\n"


def write_annotations_md(registry: Registry, knowledge_dir: Path, paper_id: int, language: str) -> Path | None:
    # The desktop and phone can both publish this file. Serialize the read *and*
    # rename so a slow stale writer can never overwrite a later edit or deletion.
    with pdf_tasks.key_lock(("annotations", knowledge_dir, paper_id)):
        row = registry.one("SELECT title,kb_path FROM papers WHERE id=?", (paper_id,))
        if row is None or not row["kb_path"] or row["kb_path"].count("/") < 2:
            return None
        card = knowledge_dir / row["kb_path"]
        out = card.with_name(f"{card.stem}.annotations.md")
        rows = registry.query("SELECT page,color,text,note FROM annotations WHERE paper_id=? ORDER BY page,id",
                              (paper_id,))
        if not rows:
            out.unlink(missing_ok=True)
            return None
        atomic_write(out, _format_annotations(rows, row["title"] or "", language))
        return out


class AnnotationUpdates:
    """SQLite edits are already committed. Coalesce only their derived files and indexes."""

    def __init__(self, registry: Registry, config):
        self.registry, self.config = registry, config
        self.lock = threading.Lock()
        self.pending: OrderedDict[int, set[int]] = OrderedDict()
        self.running = False

    def changed(self, paper_id: int, page: int, *, text_changed=True):
        with self.lock:
            pages = self.pending.setdefault(paper_id, set())
            if text_changed:
                pages.add(page)
            if self.running:
                return
            self.running = True
        try:
            if self.registry.start_worker(self._drain, "annotations"):
                return
        except RuntimeError:
            logging.getLogger(__name__).exception("Could not start annotation writer")
        with self.lock:
            self.running = False

    def _drain(self):
        from . import search

        log = logging.getLogger(__name__)
        while True:
            with self.lock:
                if not self.pending:
                    self.running = False
                    return
                paper_id, pages = self.pending.popitem(last=False)
            try:
                write_annotations_md(self.registry, self.config.knowledge_dir, paper_id, self.config.output_language)
            except Exception:
                log.exception("Could not export annotations for paper %s", paper_id)
            if pages:
                try:
                    search.index_annotations(self.registry, paper_id, pages)
                except Exception:
                    log.exception("Could not index annotations for paper %s", paper_id)


def clean_rects(rects) -> list[list[float]]:
    out = []
    if not isinstance(rects, (list, tuple)):
        return out
    for r in rects:
        if isinstance(r, (list, tuple)) and len(r) == 4:
            try:
                values = [round(float(x), 2) for x in r]
            except (TypeError, ValueError, OverflowError):
                return []
            if not all(math.isfinite(x) for x in values):
                return []
            out.append(values)
            if len(out) == 400:
                break
    return out


def dumps(rects) -> str:
    return json.dumps(clean_rects(rects))
