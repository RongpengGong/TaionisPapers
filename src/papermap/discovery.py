"""Incremental discovery keys and small, deterministic batches for candidate scoring."""
from __future__ import annotations

import json
import re
import zlib
from datetime import date

from . import native_core

# No user-defined functions in triggers: the database remains writable by an older
# app, CLI or external SQLite connection. NULL tags mark changed titles for repair.
KEYS = """
CREATE INDEX IF NOT EXISTS tracking_doi ON papers(lower(doi));
CREATE INDEX IF NOT EXISTS tracking_alt_doi ON paper_dois(lower(doi));
CREATE TABLE IF NOT EXISTS tracking_title_tags(paper_id INTEGER PRIMARY KEY, tag INTEGER);
CREATE TRIGGER IF NOT EXISTS tracking_dirty_insert AFTER INSERT ON papers
BEGIN
    INSERT INTO tracking_title_tags(paper_id) VALUES(NEW.id)
        ON CONFLICT(paper_id) DO UPDATE SET tag=NULL;
END;
CREATE TRIGGER IF NOT EXISTS tracking_dirty_change AFTER UPDATE OF title ON papers
WHEN NEW.title IS NOT OLD.title
BEGIN
    INSERT INTO tracking_title_tags(paper_id) VALUES(NEW.id)
        ON CONFLICT(paper_id) DO UPDATE SET tag=NULL;
END;
CREATE TRIGGER IF NOT EXISTS tracking_forget AFTER DELETE ON papers
BEGIN DELETE FROM tracking_title_tags WHERE paper_id=OLD.id; END;
CREATE TABLE IF NOT EXISTS tracking_title_progress (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), last_id INTEGER
);
INSERT OR IGNORE INTO tracking_title_progress VALUES (1,0);
"""
TAG_INDEX = "CREATE INDEX IF NOT EXISTS tracking_tag_lookup ON tracking_title_tags(tag);"
BATCH = 768


def title_key(title):
    return re.sub(r"[^a-z0-9]+", "", (title or "").lower())[:200]


def _tag(key):
    return zlib.crc32(key.encode("ascii"))


def _tags(items):
    core = native_core.engine()
    if core is not None:
        return core.title_tags(items)
    return [(pid, _tag(title_key(title))) for pid, title in items]


def refresh(db):
    """Repair only changed titles. The first call backfills in short, resumable transactions."""
    db.ensure_schema(KEYS)
    count = 0
    # Build tags directly instead of inserting and reindexing every title twice.
    # An interrupted upgrade resumes from the last committed range.
    while db.one("SELECT 1 FROM tracking_title_progress WHERE last_id IS NOT NULL"):
        with db.transaction() as con:
            cursor = con.execute("SELECT last_id FROM tracking_title_progress").fetchone()[0]
            if cursor is None:
                break
            batch = [(r[0], r[1]) for r in con.execute("""
                SELECT id,COALESCE(title,'') FROM papers WHERE id>? ORDER BY id LIMIT 448""", (cursor,))]
            if batch:
                slots = ",".join(["(?,?)"] * len(batch))
                params = [x for pair in _tags(batch) for x in pair]
                con.execute(f"INSERT OR REPLACE INTO tracking_title_tags(paper_id,tag) VALUES {slots}", params)
                count += len(batch)
            con.execute("UPDATE tracking_title_progress SET last_id=?", (batch[-1][0] if len(batch) == 448 else None,))
    db.ensure_schema(TAG_INDEX)
    if not db.one("SELECT 1 FROM tracking_title_tags WHERE tag IS NULL LIMIT 1"):
        return count
    while True:
        with db.transaction() as con:
            batch = [(r[0], r[1]) for r in con.execute("""
                SELECT t.paper_id,COALESCE(p.title,'') FROM tracking_title_tags t
                JOIN papers p ON p.id=t.paper_id WHERE t.tag IS NULL LIMIT ?""", (BATCH,))]
            if batch:
                con.executemany("UPDATE tracking_title_tags SET tag=? WHERE paper_id=?",
                                ((tag, pid) for pid, tag in _tags(batch)))
        count += len(batch)
        if len(batch) < BATCH:
            return count


class _DOIs:
    def __init__(self, db):
        self.db = db
        self.extra = set()

    def add(self, doi):
        self.extra.add(doi)

    def __contains__(self, doi):
        return bool(doi) and (doi in self.extra or self.db.one(
            "SELECT 1 FROM papers WHERE lower(doi)=? UNION ALL SELECT 1 FROM paper_dois WHERE lower(doi)=? LIMIT 1",
            (doi, doi)) is not None)


class _OpenAlex:
    def __init__(self, db):
        self.db = db

    def __contains__(self, value):
        return bool(value) and self.db.one("SELECT 1 FROM papers INDEXED BY ix_papers_openalex WHERE openalex_id=? AND status!='ignored' "
                                           "AND trial=0 LIMIT 1", (value,)) is not None

    def __rand__(self, values):
        if not values:
            return set()
        return {r[0] for r in self.db.query("""SELECT openalex_id FROM papers INDEXED BY ix_papers_openalex
            WHERE openalex_id IN (SELECT value FROM json_each(?)) AND status!='ignored' AND trial=0""",
                                            (json.dumps(list(values)),))}


class _Titles:
    def __init__(self, db):
        self.db = db

    def __contains__(self, key):
        if not key:
            # Empty ASCII fingerprints must not merge unrelated non-Latin titles.
            return False
        # A concurrent importer may invalidate a tag between refresh and membership testing.
        # Always check dirty rows and verify collisions with the complete normalized title.
        return any(title_key(r[0]) == key for r in self.db.query("""
            SELECT p.title FROM tracking_title_tags t JOIN papers p ON t.paper_id=p.id
            WHERE t.tag=? OR t.tag IS NULL""", (_tag(key),)))


def library_keys(db):
    refresh(db)
    return _DOIs(db), _OpenAlex(db), _Titles(db)


def _fallback(rows, hits):
    kinds = {}
    for cid, wid, by_author in hits:
        kinds.setdefault(cid, {})[wid] = by_author
    scores = []
    for cid, citations, gaps, recent, model in rows:
        watch = kinds.get(cid, {})
        authors = sum(watch.values())
        fields = len(watch) - authors
        score = 3. * min(citations, 5) + 5. * authors + 4. * gaps
        score += min(1.5 + .5 * fields, 3.5) if fields else 0
        scores.append(score + int(recent) + model)
    return scores


def _recent(stamp, today):
    if stamp:
        try:
            return (today - date.fromisoformat(stamp[:10])).days <= 30
        except ValueError:
            pass
    return False


def _score_batch(con, candidates, today, core):
    if not candidates:
        return
    ids = json.dumps([r[0] for r in candidates])
    hits = [(r[0], r[1], r[2] == "author") for r in con.execute("""
        SELECT h.candidate_id,h.watch_id,w.kind FROM track_hits h JOIN track_watches w ON w.id=h.watch_id
        WHERE h.candidate_id IN (SELECT value FROM json_each(?)) AND w.kind IN ('field','author')
        ORDER BY h.candidate_id,h.watch_id""", (ids,))]
    rows = [(c[0], c[1] or 0, c[2] or 0, _recent(c[3], today), c[4] or 0.) for c in candidates]
    scores = core.discovery_scores(rows, hits) if core else _fallback(rows, hits)
    changed = [(v, row[0]) for row, score in zip(candidates, scores) if (v := round(score, 2)) != row[5]]
    if changed:
        con.executemany("UPDATE track_candidates SET score=? WHERE id=?", changed)


def rescore(db, ids, today):
    """Join each batch once. Reads, watches and resulting scores share one short transaction."""
    core = native_core.engine()
    scan = "" if ids else "NOT INDEXED"
    sql = f"""SELECT id,json_array_length(lib_refs_json),json_array_length(gaps_json),pub_date,
             model_score,score FROM track_candidates {scan} WHERE """
    if ids:
        chosen = sorted(set(ids))
        for pos in range(0, len(chosen), BATCH):
            batch = json.dumps(chosen[pos:pos + BATCH])
            with db.transaction() as con:
                rows = con.execute(sql + "id IN (SELECT value FROM json_each(?)) ORDER BY id", (batch,)).fetchall()
                _score_batch(con, rows, today, core)
    else:
        cursor = 0
        while True:
            with db.transaction() as con:
                rows = con.execute(sql + "status IN ('new','later','wanted') AND id>? ORDER BY id LIMIT ?",
                                   (cursor, BATCH)).fetchall()
                _score_batch(con, rows, today, core)
            if len(rows) < BATCH:
                return
            cursor = rows[-1][0]
