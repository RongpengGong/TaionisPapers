"""Exact top-k BM25 on FTS5 phrase statistics, with ordinary SQLite fallback.

SQLite still tokenizes, matches and supplies document lengths. A read-only
connection keeps one query (including filters and body fetches) on a single
WAL snapshot without blocking note saves on the application's connection.
"""
from __future__ import annotations

import ctypes
import functools
import json
import logging
import os
import sqlite3
import threading
from array import array
from collections import OrderedDict
from contextlib import closing
from pathlib import Path

from . import matcher, native_core, search_aux

log = logging.getLogger(__name__)
_MAX_INPUT = 32 * 1024 * 1024
_CACHE_BYTES = 16 * 1024 * 1024
_MAX_KEYS = 16
_MAX_TOP = 8192
_MAX_SCOPE = 262144
_PAIR_PROBE = 32768
_POSTINGS = "SELECT papermap_postings_v1(search_index,?,?,?) FROM search_index WHERE search_index MATCH ? LIMIT 1"
_NONE, _LENGTHS, _INTERSECT, _ROWIDS = range(4)


def _literal(text: str) -> str:
    return '"' + text.replace('"', '""') + '"'


class _Input(ctypes.Structure):
    _fields_ = [("data", ctypes.c_char_p), ("size", ctypes.c_size_t)]


class _Ranked(ctypes.Structure):
    _fields_ = [("rid", ctypes.c_int64), ("score", ctypes.c_double)]


def _top(run, parts: list[bytes], any_term: bool, mode: int, k: int, allowed: bytes = b""):
    inputs = (_Input * len(parts))(*(_Input(b, len(b)) for b in parts))
    output = (_Ranked * k)()
    n = run(inputs, len(parts), int(any_term), mode, output, k, allowed, len(allowed))
    if 0 <= n <= k:
        return [(r.rid, r.score) for r in output[:n]]
    return None


def _install(db: sqlite3.Connection) -> None:
    # Private connection only. Permit the C API for this one fixed, bundled
    # library, never the SQL load_extension() function or user-supplied paths.
    option = sqlite3.SQLITE_DBCONFIG_ENABLE_LOAD_EXTENSION
    db.setconfig(option, True)
    try:
        db.load_extension(os.fspath(matcher._library()), entrypoint="sqlite3_papermapmatcher_init")
    finally:
        db.setconfig(option, False)


def _calibrate(run) -> dict[int, int]:
    """Detect contractions by phrase count, including vectorized loops."""
    with closing(sqlite3.connect(":memory:")) as db:
        _install(db)
        db.execute("CREATE VIRTUAL TABLE search_index USING fts5(body, tokenize='trigram')")
        words = [c * 3 for c in "abcdefgh"]
        texts = [("".join((word + " ") * ((i * (j + 1) + j) % 13) for j, word in enumerate(words))
                  + "x" * (i * 13 % 131),) for i in range(1, 65)]
        db.executemany("INSERT INTO search_index(body) VALUES(?)", texts)
        parts = [db.execute(_POSTINGS, (_MAX_INPUT, _NONE, None, q)).fetchone()[0] for q in words]
        calibrated = {}
        for count in range(1, len(words) + 1):
            query = " OR ".join(words[:count])
            reference = db.execute("SELECT rowid,rank FROM search_index WHERE search_index MATCH ? "
                                   "ORDER BY rank,rowid", (query,)).fetchall()
            modes = [m for m in range(2 if count == 1 else 4)
                     if _top(run, parts[:count], True, m, len(texts)) == reference]
            if len(modes) == 1:
                calibrated[count] = modes[0]
        return calibrated


@functools.lru_cache(maxsize=1)
def _engine():
    path = matcher._library()
    if not path.is_file() or not hasattr(sqlite3.Connection, "setconfig") or not hasattr(
            sqlite3.Connection, "load_extension"):
        return None
    try:
        run = ctypes.CDLL(os.fspath(path)).papermap_rank_v1
        run.argtypes = [ctypes.POINTER(_Input), ctypes.c_size_t, ctypes.c_int, ctypes.c_uint,
                        ctypes.POINTER(_Ranked), ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t]
        run.restype = ctypes.c_ssize_t
        modes = _calibrate(run)
        if 1 not in modes:
            raise ValueError("BM25 scores differ from SQLite")
        return run, modes
    except (AttributeError, OSError, sqlite3.Error, TypeError, ValueError, ctypes.ArgumentError) as exc:
        log.warning("Native ranking unavailable, using SQLite: %s", exc)
        return None


def available() -> bool:
    return os.environ.get("PAPERMAP_DISABLE_NATIVE") != "1" and _engine() is not None


class _Fallback(Exception):
    """Continue with ordinary SQL against the full index."""


class Reader:
    def __init__(self, source: Path | sqlite3.Connection):
        self.lock = threading.Lock()
        self.closed = False
        self.version = None
        self.postings = OrderedDict()
        self.pages = OrderedDict()
        self.scopes = OrderedDict()
        self.size = 0
        # MCP already owns a private, read-only transaction spanning both
        # search results and metadata. Never end it or open a second snapshot.
        self.borrowed = isinstance(source, sqlite3.Connection)
        if self.borrowed:
            self.db = source
            if not self.db.in_transaction or not self.db.execute("PRAGMA query_only").fetchone()[0]:
                raise _Fallback
            _install(self.db)
            return
        self.db = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True,
                                  check_same_thread=False, timeout=1)
        try:
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA query_only=ON")
            _install(self.db)
        except BaseException:
            self.db.close()
            raise

    def clear(self) -> None:
        self.postings.clear()
        self.pages.clear()
        self.scopes.clear()
        self.size = 0

    def close(self) -> None:
        with self.lock:
            self.closed = True
            self.clear()
            if not self.borrowed:
                self.db.close()

    def _snapshot(self) -> None:
        if self.borrowed:
            if not self.db.in_transaction:
                raise _Fallback
        else:
            self.db.execute("BEGIN")
        # Pin the snapshot before checking its version. This reader never
        # writes, so every commit is from a different connection.
        self.db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
        version = self.db.execute("PRAGMA data_version").fetchone()[0]
        if self.version != version:
            self.clear()
            # A user-defined rank expression must keep its own semantics.
            if self.db.execute("SELECT 1 FROM search_index_config WHERE k='rank'").fetchone():
                raise _Fallback
            self.version = version

    def _phrase(self, text: str, budget: int, mode=_NONE, hint=None) -> bytes:
        if mode != _ROWIDS and text in self.postings:
            self.postings.move_to_end(text)
            return self.postings[text]
        if budget < 40:
            raise _Fallback
        if mode == _NONE:
            largest = max(self.postings.values(), key=len, default=b"")
            if len(largest) >= 65536:
                mode, hint = _LENGTHS, largest
        row = self.db.execute(_POSTINGS, (budget, mode, hint, _literal(text))).fetchone()
        if row is not None and row[0] is None:
            raise _Fallback
        data = row[0] if row is not None and len(row[0]) > 32 else b""
        # A partial posting list is never valid as a standalone answer.
        if mode in (_NONE, _LENGTHS) and len(data) <= _CACHE_BYTES:
            self.postings[text] = data
            self.size += len(data)
            while self.size > _CACHE_BYTES or len(self.postings) > _MAX_KEYS:
                self.size -= len(self.postings.popitem(last=False)[1])
        return data

    def _save_scope(self, key, ids):
        self.scopes[key] = ids
        if len(self.scopes) > 4:
            self.scopes.popitem(last=False)
        return ids

    def _pack_scope(self, sql, params):
        bindings = (*params, _MAX_SCOPE + 1)
        core = native_core.engine()
        if core:
            packed = self.db.execute("SELECT json_group_array(rid) FROM (" + sql + ")", bindings).fetchone()[0]
            return core.scope_ids(packed, _MAX_SCOPE)
        selected = array("q", (r[0] for r in self.db.execute(sql, bindings)))
        return selected.tobytes() if len(selected) <= _MAX_SCOPE else None

    def _han_scope(self, terms):
        """Intersect short Han candidates with the ranked streams on this exact snapshot."""
        key = ("han", terms)
        if key in self.scopes:
            self.scopes.move_to_end(key)
            return self.scopes[key]
        ready = search_aux._SINGLES_READY if any(len(t) == 1 for t in terms) else search_aux._READY
        state = self.db.execute(ready).fetchone()
        if not state or not state[0]:
            raise _Fallback
        sql = "SELECT rowid AS rid FROM search_han WHERE search_han MATCH ? ORDER BY rowid LIMIT ?"
        ids = self._pack_scope(sql, (search_aux.expression(terms, False),))
        return self._save_scope(key, ids)

    def _pair_scope(self, short, terms):
        """For broad MATCH queries, scan the pair masks instead of every full body."""
        predicate = search_aux.pair_predicate(short, False)
        if not predicate:
            raise _Fallback
        condition, values = predicate
        key = ("pairs", tuple(values))
        if key in self.scopes:
            self.scopes.move_to_end(key)
            return self.scopes[key]
        # An uncommon phrase is cheaper to filter directly. This probe only
        # chooses a plan; it never limits the actual search.
        match = " AND ".join(map(_literal, terms))
        if not self.db.execute("SELECT 1 FROM search_index WHERE search_index MATCH ? LIMIT 1 OFFSET ?",
                               (match, _PAIR_PROBE - 1)).fetchone():
            raise _Fallback
        state = self.db.execute(search_aux._MASK_READY).fetchone()
        if not state or not state[0] or self.db.execute("PRAGMA encoding").fetchone()[0] != "UTF-8":
            raise _Fallback
        sql = "SELECT rid FROM search_rows WHERE " + condition + " ORDER BY rid LIMIT ?"
        ids = self._pack_scope(sql, values)
        return self._save_scope(key, ids)

    def _scope(self, filters, params, *, by_paper):
        """Restrict sparse paper/kind queries using the current row directory."""
        key = filters, tuple(params)
        if key in self.scopes:
            self.scopes.move_to_end(key)
            return self.scopes[key]
        try:
            state = self.db.execute(search_aux._READY).fetchone()
            if not state or not state[0]:
                return None
        except sqlite3.OperationalError:
            return None
        # A dense kind (e.g. pages) is cheaper to filter on a ranked prefix.
        # Sampling the first 512 rows is biased for explicit paper selections
        # which may contain the first few papers in a million-row database.
        sample = not by_paper and self.db.execute(
            "SELECT 1 FROM (SELECT rid,kind,paper_id FROM search_rows ORDER BY rid LIMIT 512) "
            "AS search_index WHERE " + filters + " LIMIT 1 OFFSET 255", params).fetchone()
        ids = None
        if not sample:
            # With one kind and ORDER BY rid SQLite may prefer scanning every
            # translation just to avoid sorting a handful of row IDs. The
            # covering (paper_id,kind,page) index bounds this by selected papers.
            index = " INDEXED BY ix_search_rows_paper" if by_paper else ""
            sql = "SELECT rid FROM search_rows AS search_index" + index + " WHERE " + filters + " ORDER BY rid LIMIT ?"
            ids = self._pack_scope(sql, params)
        return self._save_scope(key, ids)

    def _order(self, terms, any_term):
        """Read a small stream first on AND. Still accumulate in query order."""
        if any_term or len(terms) == 1 or all(t in self.postings for t in terms):
            return terms
        match = " AND ".join(map(_literal, terms))
        if not self.db.execute("SELECT 1 FROM search_index WHERE search_index MATCH ? LIMIT 1", (match,)).fetchone():
            return ()

        def estimate(term):
            if term in self.postings:
                # Already in memory. Start with the narrowest known stream
                # so the first uncached term can skip unrelated rows.
                return (0, len(self.postings[term]))
            row = self.db.execute("SELECT rowid FROM search_index WHERE search_index MATCH ? "
                                  "ORDER BY rowid LIMIT 1 OFFSET 127", (_literal(term),)).fetchone()
            return (1, -row[0] if row else -float("inf"))

        return sorted(terms, key=estimate)

    def _best(self, terms, any_term, k, scope, allowed):
        key = terms, any_term, scope
        if key in self.pages:
            self.pages.move_to_end(key)
            capacity, ids = self.pages[key]
            if capacity >= k or len(ids) < capacity:
                return ids[:k]
        ids = self._compute(terms, any_term, k, allowed)
        self.pages[key] = (k, ids)
        if len(self.pages) > _MAX_KEYS:
            self.pages.popitem(last=False)
        return ids

    def _compute(self, terms, any_term, k, allowed):
        budget = _MAX_INPUT
        restrict_cached = False
        found = {}
        hint = None
        for term in self._order(terms, any_term):
            if term in found:
                data = found[term]
            elif term in self.postings:
                data = self._phrase(term, budget)
                restrict_cached = allowed is not None
            elif allowed is not None:
                data = self._phrase(term, budget, _ROWIDS, allowed)
            elif not any_term and hint:
                data = self._phrase(term, budget, _INTERSECT, hint)
            else:
                data = self._phrase(term, budget)
            if data:
                budget -= len(data)
                if budget < 0:
                    raise _Fallback
                found[term] = data
                if hint is None or len(data) < len(hint):
                    hint = data
            elif not any_term:
                return []
        parts = [found[t] for t in terms if t in found]
        if not parts:
            return []
        run, modes = _engine()
        result = _top(run, parts, any_term, modes[len(terms)], k, allowed if restrict_cached else b"")
        if result is None:
            raise _Fallback
        return [rid for rid, _ in result]

    def _page(self, terms, any_term, filters, params, offset, limit, scope_kind, short):
        target = offset + limit
        k = max(512, target)
        if short:
            han = tuple(t for t in short if search_aux.han_only([t]))
            allowed = self._han_scope(han) if han else self._pair_scope(short, terms)
        else:
            allowed = self._scope(filters, params, by_paper=scope_kind == "paper") if scope_kind else None
        if allowed == b"":
            return []
        # Dense filters reuse the unfiltered prefix. Narrow scopes have
        # their own top-k, even when the phrase streams came from cache.
        scope = (filters, tuple(params)) if allowed is not None else None
        while True:
            ids = self._best(terms, any_term, k, scope, allowed)
            if not filters or not ids:
                return ids[offset:target]
            # Filter before applying the offset. A prefix is sufficient only
            # when it contains the whole requested page or exhausts all hits.
            query = ("SELECT j.value FROM json_each(?) j CROSS JOIN search_index "
                     "ON search_index.rowid=j.value WHERE " + filters + " ORDER BY j.key LIMIT ? OFFSET ?")
            selected = [r[0] for r in self.db.execute(query, (json.dumps(ids), *params, limit, offset))]
            if len(selected) == limit or len(ids) < k:
                return selected
            if k == _MAX_TOP:
                raise _Fallback
            k = min(_MAX_TOP, k * 4)

    def read(self, terms, any_term, filters, params, offset, limit, projection, transform, scope_kind, short=()):
        with self.lock:
            if self.closed:
                raise _Fallback
            try:
                self._snapshot()
                ids = self._page(terms, any_term, filters, params, offset, limit, scope_kind, short)
                if not ids:
                    return []
                # Keep large bodies out of the sort. json_each.key is the
                # requested rank, independent of SQLite's chosen scan order.
                sql = ("SELECT j.key,paper_id,kind,page,label," + projection + " FROM json_each(?) j "
                       "CROSS JOIN search_index ON search_index.rowid=j.value")
                results = [None] * len(ids)
                with closing(self.db.execute(sql, (json.dumps(ids),))) as rows:
                    for row in rows:
                        results[row[0]] = transform(row)
                if any(r is None for r in results):
                    raise _Fallback
                return results
            finally:
                if not self.borrowed:
                    self.db.rollback()


def page(registry, terms, any_term, filters, params, offset, limit, projection, transform, *, scope_kind, short=()):
    if (not 1 <= len(terms) <= 8 or len(params) > 8192 or any("\0" in t or len(t) > 256 for t in terms)
            or not isinstance(offset, int) or not isinstance(limit, int) or offset < 0
            or limit <= 0 or offset + limit > _MAX_TOP or not hasattr(registry, "ranking_reader") or not available()
            or len(terms) not in _engine()[1]):
        return None
    try:
        if short and not any(search_aux.han_only([t]) for t in short):
            if not search_aux.pair_predicate(short, False):
                return None
            # Skip both the dedicated reader and the MATCH probe on small libraries.
            last = registry.one("SELECT rid FROM search_rows ORDER BY rid DESC LIMIT 1")
            if not last or last[0] < _PAIR_PROBE:
                return None
        reader = registry.ranking_reader()
        if reader is not None:
            return reader.read(tuple(terms), any_term, filters, params, offset, limit, projection, transform, scope_kind, short)
    except _Fallback:
        pass
    except (sqlite3.Error, ctypes.ArgumentError, ValueError, OSError) as exc:
        log.debug("Using ordinary SQLite ranking: %s", exc)
    return None
