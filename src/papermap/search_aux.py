"""Derived, disposable lookup tables for the existing FTS5 index.

Keep the canonical trigram table and its row IDs. The row directory makes edits
local to a paper. The second FTS stores distinct Han characters and adjacent
pairs, space-delimited for the ASCII tokenizer. A compact bitmap in the row
directory filters two-letter and alphanumeric substrings. The original trigram
index never needs to be rebuilt to upgrade this directory.
"""
from __future__ import annotations

import re
import sqlite3
import zlib
from collections import Counter

from . import matcher, native_core

SCHEMA = """
CREATE TABLE IF NOT EXISTS search_rows (
    rid INTEGER PRIMARY KEY, paper_id INTEGER NOT NULL, kind TEXT NOT NULL, page INTEGER, han INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_search_rows_paper ON search_rows(paper_id,kind,page);
CREATE VIRTUAL TABLE IF NOT EXISTS search_han USING fts5(pairs, tokenize='ascii', detail=none, content='');
CREATE TABLE IF NOT EXISTS search_build (
    id INTEGER PRIMARY KEY, cursor INTEGER, mapped INTEGER NOT NULL, complete INTEGER NOT NULL,
    generation INTEGER NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO search_build(id,cursor,mapped,complete)
    SELECT 1,NULL,empty,empty FROM (SELECT NOT EXISTS(SELECT 1 FROM search_index LIMIT 1) AS empty);
"""
_HAN = r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]"
_RUNS = re.compile(_HAN + "+")
_SHORT = re.compile(_HAN + "{1,2}")
# DEFAULT 0 also identifies documents written on a subsequent 0.3.0
# downgrade. Only mark a row when its new tokens have been committed.
ADDITIONS = {"search_rows": {"singles": "INTEGER NOT NULL DEFAULT 0", "ascii_pairs": "BLOB"}}
UPGRADE_INDEX = """
CREATE INDEX IF NOT EXISTS ix_search_rows_kind ON search_rows(kind);
CREATE INDEX IF NOT EXISTS ix_search_old_tokens ON search_rows(rid) WHERE singles=0;
CREATE INDEX IF NOT EXISTS ix_search_old_masks ON search_rows(rid) WHERE ascii_pairs IS NULL;
"""
_LEGACY = "SELECT 1 FROM search_rows WHERE singles=0 LIMIT 1"
_MISSING_MASK = "SELECT 1 FROM search_rows WHERE ascii_pairs IS NULL LIMIT 1"
# Detect an append by an older client before using the fast path. No access to
# SQLite's private FTS shadow tables is needed (also works in defensive mode).
_ALIGNED = """
    (SELECT rid FROM search_rows ORDER BY rid DESC LIMIT 1) IS
    (SELECT rowid FROM search_index ORDER BY rowid DESC LIMIT 1)"""
_READY = f"SELECT complete AND {_ALIGNED} FROM search_build WHERE id=1"
_SINGLES_READY = f"{_READY} AND NOT EXISTS ({_LEGACY})"
_MASK_READY = f"{_READY} AND NOT EXISTS ({_MISSING_MASK})"
_MAPPED = f"SELECT mapped AND {_ALIGNED} FROM search_build WHERE id=1"
_MAP_SIZE = 512


def ready(registry, *, singles: bool = False) -> bool:
    try:
        row = registry.one(_SINGLES_READY if singles else _READY)
        return bool(row and row[0])
    except sqlite3.OperationalError:  # pre-0.3 database, including read-only CLI/MCP snapshots
        return False


def _legacy_pairs(text: str) -> str:
    """Reconstruct the exact deletion tokens for a 0.3.0 contentless FTS row."""
    if len(text) >= 64:
        native = matcher.han_tokens(text, singles=False)
        if native is not None:
            return native
    return " ".join(dict.fromkeys(run[i:i + 2] for run in _RUNS.findall(text) for i in range(len(run) - 1)))


def _pairs(text: str) -> str:
    """Unique Han unigrams and bigrams in deterministic first-seen order."""
    if not text or text.isascii():
        return ""
    if len(text) >= 64:
        native = matcher.han_tokens(text)
        if native is not None:
            return native
    tokens = {}
    for run in _RUNS.findall(text):
        for i, char in enumerate(run):
            tokens[char] = None
            if i:
                tokens[run[i - 1:i + 1]] = None
    return " ".join(tokens)


_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"
_CODES = bytes(_ALPHABET.index(chr(i)) if chr(i) in _ALPHABET else 255 for i in range(256))


def _mask(text: str) -> bytes:
    """36 x 36 pairs at seven bits per byte. Empty masks are valid, NULL is pending."""
    if not text or len(text) < 2:
        return b""
    if len(text) >= 64:
        native = matcher.ascii_pairs(text)
        if native is not None:
            return native
    data = text.encode("ascii", "replace").lower().translate(_CODES)
    bits = bytearray(matcher.PAIR_BYTES)
    for first, second in set(zip(data, data[1:])):
        if first < 36 and second < 36:
            bit = first * 36 + second
            bits[bit // 7] |= 1 << (bit % 7)
    return bytes(bits).rstrip(b"\0")


def pair_predicate(terms: list[str], any_term: bool) -> tuple[str, list[int]] | None:
    """Only rule out definite misses. Other terms and LIKE wildcards stay in SQL."""
    bits = {}
    for term in terms:
        if len(term) == 2 and term.isascii() and term.isalnum():
            first, second = term.lower()
            bits[_ALPHABET.index(first) * 36 + _ALPHABET.index(second)] = None
        elif any_term:
            return None
    if not bits or len(bits) > 64:
        return None
    # BLOB substr indexes bytes, even through embedded zeroes. A missing
    # byte or an empty byte decodes to NULL, which cannot satisfy the filter.
    test = "(unicode(substr(ascii_pairs,?,1)) & ?)"
    clause = (" OR " if any_term else " AND ").join([test] * len(bits))
    return "(" + clause + ")", [n for bit in bits for n in (bit // 7 + 1, 1 << (bit % 7))]


def ascii_filter(registry, terms: list[str], any_term: bool) -> tuple[str, list[int]] | None:
    predicate = pair_predicate(terms, any_term)
    if predicate:
        try:
            row = registry.one(_MASK_READY)
            if row and row[0] and registry.one("PRAGMA encoding")[0] == "UTF-8":
                return predicate
        except sqlite3.OperationalError:  # an older, read-only snapshot
            pass
    return None


def _tag(pairs: str) -> int:
    # -1 = pending, 0 = no Han, positive = checksum of the exact deletion tokens.
    # This is a consistency check for derived data, never a document identity.
    return 1 + zlib.crc32(pairs.encode()) if pairs else 0


def prepare(texts: list[str]) -> list[tuple[str, bytes, int]]:
    """Build both candidate filters off the DB lock. Bound the cross-language copy."""
    core = native_core.engine()
    if core and len(texts) >= 8:
        try:
            rows = []
            for start in range(0, len(texts), 128):
                rows.extend(core.prepare(texts[start:start + 128]))
            return rows
        except (ValueError, TypeError):
            pass
    return [(pairs, _mask(text), _tag(pairs)) for text in texts for pairs in [_pairs(text)]]


def _record(db, rid: int, paper_id: int, kind: str, page: int | None, pairs: str, mask: bytes,
            tag: int | None = None) -> None:
    db.execute("INSERT INTO search_rows(rid,paper_id,kind,page,han,singles,ascii_pairs) VALUES (?,?,?,?,?,1,?)",
               (rid, paper_id, kind, page, _tag(pairs) if tag is None else tag, mask))
    if pairs:
        db.execute("INSERT INTO search_han(rowid,pairs) VALUES (?,?)", (rid, pairs))


def _forget(db, rows) -> bool:
    """Contentless FTS5 needs the original tokens, before deleting the canonical row."""
    for rid, tag, singles in rows:
        if tag <= 0:
            continue
        row = db.execute("SELECT body FROM search_index WHERE rowid=?", (rid,)).fetchone()
        pairs = (_pairs if singles else _legacy_pairs)(row[0]) if row else ""
        if _tag(pairs) != tag:
            return False  # do not issue a mismatched FTS5 delete after a legacy edit
        db.execute("INSERT INTO search_han(search_han,rowid,pairs) VALUES('delete',?,?)", (rid, pairs))
    db.executemany("DELETE FROM search_rows WHERE rid=?", ((rid,) for rid, *_ in rows))
    return True


def reset(db) -> None:
    # A legacy edit can reuse an existing rid. Never let a subsequent insert
    # hide that the directory is incomplete by giving both tables a new max ID.
    db.execute("UPDATE search_build SET cursor=NULL,mapped=0,complete=0,generation=generation+1 WHERE id=1")
    db.execute("INSERT INTO search_han(search_han) VALUES('delete-all')")
    db.execute("DELETE FROM search_rows")


def _map_step(db, cursor: int | None) -> bool:
    """Get edits off the full-table scan path before computing the costlier tokens."""
    rows = db.execute("SELECT rowid,paper_id,kind,page FROM search_index "
                      + ("WHERE rowid>? " if cursor is not None else "")
                      + "ORDER BY rowid LIMIT ?", (cursor, _MAP_SIZE) if cursor is not None else (_MAP_SIZE,)).fetchall()
    # -1 means pending. Concurrent edits always write a complete entry and win.
    db.executemany("INSERT OR IGNORE INTO search_rows(rid,paper_id,kind,page,han) VALUES (?,?,?,?,-1)", rows)
    done = len(rows) < _MAP_SIZE
    db.execute("UPDATE search_build SET cursor=?,mapped=? WHERE id=1", (None if done else rows[-1][0], done))
    return done


def _upgrade_singles(registry, generation: int, size: int) -> None:
    """Convert 0.3.0 rows in place, keeping two-character search available."""
    rows = registry.query(
        "SELECT r.rid,r.han,i.body,i.rowid IS NOT NULL AND i.paper_id=r.paper_id "
        "AND i.kind=r.kind AND i.page IS r.page FROM search_rows r "
        "LEFT JOIN search_index i ON i.rowid=r.rid WHERE r.singles=0 ORDER BY r.rid LIMIT ?", (size,))
    # Tokenization must not hold the shared connection while a note is saved.
    pending = []
    for rid, tag, body, aligned in rows:
        old = _legacy_pairs(body) if tag > 0 and body else ""
        if not aligned or _tag(old) != tag:
            with registry.transaction() as db:
                if db.execute("SELECT generation FROM search_build WHERE id=1").fetchone()[0] == generation:
                    reset(db)
            return
        tokens = _pairs(body)
        pending.append((rid, tag, old, tokens, _tag(tokens), _mask(body)))
    with registry.transaction() as db:
        if db.execute("SELECT generation FROM search_build WHERE id=1").fetchone()[0] != generation:
            return
        for rid, tag, old, tokens, new_tag, mask in pending:
            updated = db.execute("UPDATE search_rows SET han=?,singles=1,ascii_pairs=? "
                                 "WHERE rid=? AND han=? AND singles=0", (new_tag, mask, rid, tag))
            if not updated.rowcount:
                continue  # another worker or a foreground edit has replaced this row
            if old:
                db.execute("INSERT INTO search_han(search_han,rowid,pairs) VALUES('delete',?,?)", (rid, old))
            if tokens:
                db.execute("INSERT INTO search_han(rowid,pairs) VALUES (?,?)", (rid, tokens))


def _upgrade_masks(registry, generation: int, size: int) -> None:
    """0.3.1 already has every Han token. Leave its FTS rows alone."""
    rows = registry.query(
        "SELECT r.rid,i.body,i.rowid IS NOT NULL AND i.paper_id=r.paper_id "
        "AND i.kind=r.kind AND i.page IS r.page FROM search_rows r "
        "LEFT JOIN search_index i ON i.rowid=r.rid WHERE r.ascii_pairs IS NULL ORDER BY r.rid LIMIT ?", (size,))
    pending = [(_mask(body), rid) for rid, body, aligned in rows if aligned]
    with registry.transaction() as db:
        if db.execute("SELECT generation FROM search_build WHERE id=1").fetchone()[0] != generation:
            return
        if len(pending) != len(rows):
            reset(db)
            return
        db.executemany("UPDATE search_rows SET ascii_pairs=? WHERE rid=? AND ascii_pairs IS NULL", pending)


def backfill_step(registry, size: int = 128) -> bool:
    """Restartable upgrade. Each query type uses LIKE until its tokens are complete."""
    state = "SELECT cursor,mapped,complete,generation FROM search_build WHERE id=1"
    with registry.transaction() as db:
        cursor, mapped, complete, generation = db.execute(state).fetchone()
        if mapped and not db.execute(_MAPPED).fetchone()[0]:
            reset(db)  # a legacy writer may have reused row ids
            return False
        upgrade = complete and db.execute(_LEGACY).fetchone() is not None
        masks = complete and not upgrade and db.execute(_MISSING_MASK).fetchone() is not None
        if complete and not (upgrade or masks):
            # An old editor can delete then reinsert the last note/OCR row,
            # reusing its id. Check that tail once per maintenance pass.
            last = db.execute("SELECT r.paper_id,r.kind,r.page,r.han,i.paper_id,i.kind,i.page,i.body,r.ascii_pairs "
                              "FROM search_rows r CROSS JOIN search_index i ON i.rowid=r.rid "
                              "ORDER BY r.rid DESC LIMIT 1").fetchone()
        elif not mapped:
            if not _map_step(db, cursor):
                return False
            cursor = None

    # Release both the DB writer and the shared connection while tokenizing.
    if upgrade:
        _upgrade_singles(registry, generation, size)
        return False
    if masks:
        _upgrade_masks(registry, generation, size)
        return False
    if complete:
        if last and (last[:3] != last[4:7] or last[3] != _tag(_pairs(last[7])) or last[8] != _mask(last[7])):
            with registry.transaction() as db:
                if tuple(db.execute(state).fetchone()) == (cursor, 1, 1, generation):
                    reset(db)
            return False
        return True
    rows = registry.query(
        "SELECT r.rid,i.body FROM search_rows r CROSS JOIN search_index i ON i.rowid=r.rid "
        "WHERE r.han=-1 " + ("AND r.rid>? " if cursor is not None else "") + "ORDER BY r.rid LIMIT ?",
        (cursor, size) if cursor is not None else (size,))
    pending = prepare([body for _, body in rows])
    with registry.transaction() as db:
        if tuple(db.execute(state).fetchone()) != (cursor, 1, 0, generation):
            return False  # a second maintenance job advanced or reset the cursor
        for (rid, _), (pairs, mask, tag) in zip(rows, pending, strict=True):
            updated = db.execute("UPDATE search_rows SET han=?,singles=1,ascii_pairs=? WHERE rid=? AND han=-1",
                                 (tag, mask, rid))
            if updated.rowcount and pairs:
                db.execute("INSERT INTO search_han(rowid,pairs) VALUES (?,?)", (rid, pairs))
        done = len(rows) < size
        db.execute("UPDATE search_build SET cursor=?,complete=? WHERE id=1",
                   (rows[-1][0] if rows else cursor, done))
        return done and db.execute(_LEGACY).fetchone() is None and db.execute(_MISSING_MASK).fetchone() is None


def matches_documents(db, paper_id: int, docs: list, *, keep_pages: bool) -> bool:
    """Compare one paper's actual searchable content inside the indexing transaction.

    A changed file timestamp or chat transcript does not imply a change to any
    search result. Replacing identical rows would change the rowid tie-breaker.
    """
    if not db.execute(_READY).fetchone()[0]:
        return False
    pending = Counter()
    for kind, page, label, body, *features in docs:
        # Compare the full text, including duplicate annotations. Also require
        # the derived filters to agree before skipping a repair.
        _, mask, tag = features or prepare([body])[0]
        pending[kind, page, label, body, mask, tag] += 1
    sql = ("SELECT i.kind,i.page,i.label,i.body,r.ascii_pairs,r.han,r.singles "
           "FROM search_rows r LEFT JOIN search_index i ON i.rowid=r.rid AND i.paper_id=r.paper_id "
           "AND i.kind=r.kind AND i.page IS r.page WHERE r.paper_id=?")
    if keep_pages:
        sql += " AND r.kind!='page'"
    for row in db.execute(sql, (paper_id,)):
        key = row[:6]
        if not row[6] or not pending[key]:
            return False
        pending[key] -= 1
    return not any(pending.values())


def replace(db, paper_id: int, docs, *, kind: str | None = None, page: int | None = None,
            keep_pages: bool = False) -> None:
    """Replace all or part of one paper in the caller's transaction."""
    where, params = "paper_id=?", [paper_id]
    if keep_pages:
        where += " AND kind!='page'"
    if kind is not None:
        where += " AND kind=?"
        params.append(kind)
    if page is not None:
        where += " AND page=?"
        params.append(page)
    ready_now = db.execute(_MAPPED).fetchone()[0]
    old = db.execute("SELECT rid,han,singles FROM search_rows WHERE " + where, params).fetchall()
    if not _forget(db, old):
        reset(db)
        ready_now = False
    if ready_now:
        if old:
            removed = db.executemany("DELETE FROM search_index WHERE rowid=? AND " + where,
                                     ((rid, *params) for rid, *_ in old))
            ready_now = removed.rowcount == len(old)
    if not ready_now:
        if db.execute("SELECT mapped FROM search_build WHERE id=1").fetchone()[0]:
            reset(db)
        # Legacy rows not yet in the directory must also be removed.
        db.execute("DELETE FROM search_index WHERE " + where, params)
    for k, p, label, body, *prepared in docs:
        row = db.execute("INSERT INTO search_index(paper_id,kind,page,label,body) VALUES (?,?,?,?,?)",
                         (paper_id, k, p, label, body))
        rid = row.lastrowid
        if not ready_now and db.execute("SELECT 1 FROM search_rows WHERE rid=?", (rid,)).fetchone():
            reset(db)
        _record(db, rid, paper_id, k, p, prepared[0] if prepared else _pairs(body),
                prepared[1] if len(prepared) > 1 else _mask(body),
                prepared[2] if len(prepared) > 2 else None)


def expression(terms: list[str], any_term: bool) -> str | None:
    """Only take this path when it cannot exclude a legitimate result."""
    if not terms or not all(_SHORT.fullmatch(t) for t in terms):
        return None
    return (" OR " if any_term else " AND ").join(dict.fromkeys(terms))


def han_only(terms: list[str]) -> bool:
    return all(_RUNS.fullmatch(t) for t in terms)
