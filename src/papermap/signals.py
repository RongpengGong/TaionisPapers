"""Local discovery brief. Count distinct records, never the number of source feeds."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, timedelta

from . import gaps, projects, tracking, versions
from .registry import now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS signal_reads(
    project_id INTEGER NOT NULL, token TEXT NOT NULL, stamp TEXT NOT NULL,
    PRIMARY KEY(project_id,token)
);
CREATE TRIGGER IF NOT EXISTS signals_detach AFTER DELETE ON research_projects
BEGIN DELETE FROM signal_reads WHERE project_id=OLD.id; END;
CREATE INDEX IF NOT EXISTS signals_discovered ON track_candidates(created_at,id);
CREATE INDEX IF NOT EXISTS signals_published ON track_candidates(pub_date,id);
CREATE INDEX IF NOT EXISTS signals_watch ON track_hits(watch_id,candidate_id);
"""
INTERVALS = (7, 30, 90)
WINDOWS = 6


def ensure_schema(db):
    tracking.ensure_schema(db)
    gaps.ensure_schema(db)
    versions.ensure_schema(db)
    projects.ensure_schema(db)
    db.ensure_schema(SCHEMA)


def _token(kind, ref, stamp):
    sig = hashlib.sha256(str(stamp).encode()).hexdigest()[:16]
    return f"{kind}-{ref}-{sig}"


def paper_token(row):
    return _token("paper", row["id"], row["created_at"])


def read_candidates(db) -> set[int]:
    """Share only whole-library read marks. A reused row id must not hide a different paper."""
    if not db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='signal_reads'"):
        return set()
    tokens = {r[0] for r in db.query(
        "SELECT token FROM signal_reads WHERE project_id=0 AND token GLOB 'paper-*'")}
    if not tokens:
        return set()
    ids = [int(m[1]) for token in tokens if (m := re.fullmatch(r"paper-([0-9]{1,19})-[0-9a-f]{16}", token))]
    return {r["id"] for r in db.query(
        "SELECT id, created_at FROM track_candidates WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps(ids),)) if paper_token(r) in tokens}


def _check(db, project):
    if (type(project) is not int or not 0 <= project < 2**63 or
            project and not db.one("SELECT 1 FROM research_projects WHERE id=? AND status='active'", (project,))):
        raise ValueError("这个项目不存在。")


def mark(db, project, token, seen):
    ensure_schema(db)
    _check(db, project)
    if (not isinstance(token, str) or not re.fullmatch(r"[a-z]+-[0-9]{1,19}-[a-f0-9]{16}", token)
            or not isinstance(seen, bool)):
        raise ValueError("操作失败")
    if seen:
        db.execute("INSERT OR REPLACE INTO signal_reads VALUES(?,?,?)", (project, token, now_iso()))
    else:
        db.execute("DELETE FROM signal_reads WHERE project_id=? AND token=?", (project, token))


# Project views include only matches to that project's papers, explicitly linked
# fields and open questions. Filtering is applied even to counts and chart points.
def _window(project, clock):
    stamp = "c.created_at" if clock == "found" else "c.pub_date"
    scope = f"""
    project_refs AS (SELECT openalex_id FROM papers WHERE id IN ({projects.SCOPE}) AND openalex_id IS NOT NULL),
    my_fields AS (SELECT w.id FROM track_watches w JOIN project_links l ON l.ref=w.ref AND l.kind='field'
                  WHERE w.kind='field' AND l.project_id=:pid),
    """ if project else ""
    attached = """AND (
        EXISTS(SELECT 1 FROM json_each(c.lib_refs_json) WHERE value IN (SELECT openalex_id FROM project_refs))
        OR EXISTS(SELECT 1 FROM json_each(c.gaps_json) WHERE value IN (SELECT id FROM open_gaps))
        OR EXISTS(SELECT 1 FROM track_hits h WHERE h.candidate_id=c.id AND watch_id IN (SELECT id FROM my_fields))
    )""" if project else ""
    return f"""WITH {scope} open_gaps AS (
        SELECT g.id FROM question_gaps g JOIN evidence_questions q ON q.id=g.question_id
        WHERE g.status='open' AND q.status='active' AND (:pid=0 OR q.id IN
        (SELECT CAST(ref AS INTEGER) FROM project_links WHERE project_id=:pid AND kind='question'))
    ), recent AS (
        SELECT c.id,substr({stamp},1,10) AS day,
          CAST((julianday(:today)-julianday(substr({stamp},1,10)))/:days AS INTEGER) AS bucket
        FROM track_candidates c
        WHERE {stamp}>=:first AND {stamp}<:tomorrow AND date(substr({stamp},1,10),'+0 days')=substr({stamp},1,10)
        {attached}
    ) """


def _bins(db, sql, params, watch):
    # One row per paper and watch even if PubMed and Europe PMC both reported it.
    grouping = db.query(sql + """
        SELECT h.watch_id, r.bucket, count(DISTINCT r.id) AS n FROM recent r
        JOIN track_hits h ON h.candidate_id=r.id JOIN track_watches w ON w.id=h.watch_id
        WHERE w.enabled=1 AND w.kind!='gap' GROUP BY h.watch_id,r.bucket""", params)
    bins = {}
    for row in grouping:
        bins.setdefault(row["watch_id"], [0] * WINDOWS)[row["bucket"]] = row["n"]
    topics = []
    for w in db.query("SELECT id,kind,label,created_at FROM track_watches WHERE enabled=1 AND kind!='gap'"):
        values = bins.get(w["id"], [0] * WINDOWS)
        if not any(values) and watch != w["id"]:
            continue
        topics.append({**dict(w), "series": values[::-1], "now": values[0], "before": values[1],
                       "change": values[0]-values[1], "recent": w["created_at"][:10] > params["previous"]})
    topics.sort(key=lambda t: (-t["now"], -t["change"], t["label"]))
    return topics


def _alerts(db, pid):
    """Pending changes remain visible across time windows until reviewed or marked read."""
    qs = """SELECT CAST(ref AS INTEGER) FROM project_links WHERE project_id=:pid AND kind='question'"""
    params = {"pid": pid}
    rows = db.query(f"""
        SELECT 'gap' kind,h.id,h.created_at stamp,p.title,g.text detail,g.question_id qid
        FROM gap_hits h JOIN question_gaps g ON h.gap_id=g.id JOIN papers p ON p.id=h.paper_id
        WHERE h.status='new' AND g.status='open' AND p.status!='ignored' AND (:pid=0 OR g.question_id IN ({qs}))
        UNION ALL
        SELECT 'update',u.id,u.created_at,p.title,u.headline,u.question_id FROM update_cards u
        JOIN papers p ON p.id=u.paper_id WHERE u.status='pending' AND p.status!='ignored'
        AND (:pid=0 OR u.question_id IN ({qs}))
        UNION ALL
        SELECT 'opposes',e.id,e.created_at,p.title,q.title,q.id FROM evidence_entries e
        JOIN evidence_questions q ON e.question_id=q.id JOIN papers p ON p.id=e.paper_id
        WHERE q.status='active' AND q.judgment<>'' AND q.judgment_at IS NOT NULL
        AND e.stance='opposes' AND e.created_at>q.judgment_at AND p.status!='ignored' AND p.trial=0
        AND (:pid=0 OR q.id IN ({qs}))
        UNION ALL
        SELECT 'version',v.id,v.created_at,p.title,substr(v.old_text,1,160),e.question_id
        FROM version_checks v JOIN papers p ON p.id=v.paper_id LEFT JOIN evidence_entries e
        ON v.item='evidence' AND v.ref_id=e.id
        WHERE v.decided IS NULL AND p.status!='ignored'
        AND (:pid=0 OR e.question_id IN ({qs}) OR (v.item!='evidence' AND p.id IN ({projects.SCOPE})))
        ORDER BY 3 DESC,2 DESC""", params)
    links = {"gap": "ghit", "update": "ucard", "version": "vcheck"}
    for r in rows:
        kind, qid = r["kind"], r["qid"]
        url = f"/evidence?question={qid}&view=compare" if kind == "opposes" else f"/review#{links[kind]}-{r['id']}"
        yield {**dict(r), "url": url, "token": _token(kind, r["id"], r["stamp"])}


def brief(db, *, pid=0, days=7, clock="found", watch=0, include_read=False, today=None):
    ensure_schema(db)
    _check(db, pid)
    if days not in INTERVALS or clock not in ("found", "published") or type(watch) is not int or not 0 <= watch < 2**63:
        raise ValueError("操作失败")
    today = today or date.today()
    params = {"today": today.isoformat(), "tomorrow": (today+timedelta(days=1)).isoformat(),
              "first": (today-timedelta(days=days*WINDOWS-1)).isoformat(),
              "previous": (today-timedelta(days=days*2-1)).isoformat(),
              "current": (today-timedelta(days=days-1)).isoformat(), "pid": pid, "days": days, "watch": watch}
    sql = _window(pid, clock)
    topics = _bins(db, sql, params, watch)
    if watch and not any(t["id"] == watch for t in topics):
        raise ValueError("操作失败")
    if watch:
        sql += """, filtered AS (SELECT * FROM recent WHERE id IN
            (SELECT candidate_id FROM track_hits WHERE watch_id=:watch)) """
    table = "filtered" if watch else "recent"
    series = [0] * WINDOWS
    for r in db.query(sql + f"SELECT bucket,count(*) n FROM {table} GROUP BY bucket", params):
        series[r["bucket"]] = r["n"]
    seen = {r[0] for r in db.query("SELECT token FROM signal_reads WHERE project_id=?", (pid,))}
    alerts = list(_alerts(db, pid))
    for a in alerts:
        a["read"] = a["token"] in seen
    # Deliberately exclude private model judgements and translations from the ranking.
    refs = """(SELECT count(*) FROM json_each(c.lib_refs_json) WHERE value IN
               (SELECT openalex_id FROM project_refs))""" if pid else "json_array_length(c.lib_refs_json)"
    rows = db.query(sql + f""", factors AS (
        SELECT c.id,c.title,c.journal,c.is_preprint,c.pub_date,c.created_at,r.day,
            {refs} AS refs,
            (SELECT count(*) FROM json_each(c.gaps_json) WHERE value IN (SELECT id FROM open_gaps)) AS gaps,
            (SELECT count(DISTINCT h.watch_id) FROM track_hits h JOIN track_watches w ON h.watch_id=w.id
             WHERE h.candidate_id=c.id AND w.enabled=1 AND w.kind='author') AS authors,
            (SELECT count(DISTINCT h.watch_id) FROM track_hits h JOIN track_watches w ON h.watch_id=w.id
             WHERE h.candidate_id=c.id AND w.enabled=1 AND w.kind='field') AS fields
        FROM {table} r JOIN track_candidates c ON r.id=c.id
        WHERE r.bucket=0 AND c.status IN ('new','later','wanted'))
        SELECT *, (min(refs,5)*3+gaps*4+authors*5+min(fields,4)) AS priority FROM factors
        ORDER BY priority DESC,day DESC,id DESC LIMIT 200""", params)
    candidates = []
    for r in rows:
        token = paper_token(r)
        if include_read or token not in seen:
            candidates.append({**dict(r), "token": token, "read": token in seen})
        if len(candidates) >= 20:
            break
    # Keep abstracts (often thousands of characters) out of the sort. Hydrate only
    # the final visible records, reusing the same source and translations as /tracking.
    if candidates:
        ids = tuple(c["id"] for c in candidates)
        details = {r["id"]: dict(r) for r in db.query(f"""
            SELECT id, status, title, abstract, title_tr, abstract_tr, tr_sig
            FROM track_candidates WHERE id IN ({','.join('?' * len(ids))})""", ids)}
        candidates = [{**c, **details[c["id"]]} for c in candidates if c["id"] in details]
    return dict(**params, clock=clock, series=series[::-1], total=series[0], prior=series[1],
                topics=topics, candidates=candidates, include_read=include_read,
                alerts=[a for a in alerts if include_read or not a["read"]][:40],
                unread=sum(not a["read"] for a in alerts))
