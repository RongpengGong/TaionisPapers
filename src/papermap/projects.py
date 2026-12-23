"""Research projects (研究项目): a view over the library, created by the researcher.

A project moves nothing. It has a name and a goal, and gathers research questions, groups,
fields and individual papers; its papers are the union of those. Jots and notes join it by
linking ``[[projects/<id>|name]]``. A paper can belong to any number of projects, the same way it
can serve several research questions. Elsewhere a project is a scope ``p:<id>`` (Q&A, squads).
"""
from __future__ import annotations

import json

from .registry import Registry, now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS research_projects (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    goal TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',      -- active / archived
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
-- Do not hand a deleted project's id (and its notebook links) to a later project.
CREATE TABLE IF NOT EXISTS project_sequence (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), last_id INTEGER NOT NULL
);
INSERT OR IGNORE INTO project_sequence SELECT 1,COALESCE(MAX(id),0) FROM research_projects;
CREATE TRIGGER IF NOT EXISTS project_next AFTER INSERT ON research_projects
BEGIN UPDATE project_sequence SET last_id=MAX(last_id,NEW.id) WHERE singleton=1; END;
CREATE TABLE IF NOT EXISTS project_links (
    project_id INTEGER NOT NULL,
    kind TEXT NOT NULL,                          -- question / collection / field / paper
    ref TEXT NOT NULL,                           -- question id, collection id, field slug, paper id
    created_at TEXT NOT NULL,
    PRIMARY KEY (project_id, kind, ref)
);
CREATE INDEX IF NOT EXISTS ix_project_field_members ON paper_fields(field_id,paper_id) WHERE status='accepted';
CREATE INDEX IF NOT EXISTS ix_project_field ON project_links(kind, ref, project_id) WHERE kind='field';
CREATE INDEX IF NOT EXISTS ix_project_number ON project_links(kind, CAST(ref AS INTEGER), project_id);
"""
KINDS = ("question", "collection", "field", "paper")


def ensure_schema(registry: Registry) -> None:
    registry.ensure_schema(SCHEMA)


def _name(value) -> str:
    name = " ".join(str(value or "").split())
    if not name or len(name) > 120:
        raise ValueError("项目名称需要 1–120 个字符。")
    return name


def create(registry: Registry, name, goal="") -> int:
    ensure_schema(registry)
    name = _name(name)
    if registry.one("SELECT 1 FROM research_projects WHERE name=?", (name,)):
        raise ValueError("已经有同名的项目。")
    t = now_iso()
    cur = registry.execute("INSERT INTO research_projects(id, name, goal, created_at, updated_at) "
                           "SELECT last_id+1,?,?,?,? FROM project_sequence WHERE singleton=1",
                           (name, str(goal or "").strip()[:4000], t, t))
    return int(cur.lastrowid)


def get(registry: Registry, pid: int):
    ensure_schema(registry)
    return registry.one("SELECT * FROM research_projects WHERE id=?", (pid,))


def paper_menu(registry: Registry, paper) -> dict:
    """Inverse of paper_ids for the panel. The web app initializes the schema once.

    Check just this paper's parent chain, accepted fields and evidence. Avoid
    enumerating all the papers in every project twice on each selection.
    Numeric references can contain leading zeros in existing libraries.
    """
    active = paper["status"] != "ignored" and not paper["trial"]
    rows = registry.query("""
        WITH RECURSIVE ancestors(id) AS (
            SELECT collection_id FROM paper_collections WHERE paper_id=:pid
            UNION
            SELECT c.parent_id FROM collections c JOIN ancestors a ON c.id=a.id WHERE c.parent_id IS NOT NULL
        ), linked(id) AS (
            SELECT project_id FROM project_links
              WHERE kind='paper' AND CAST(ref AS INTEGER)=:pid
            UNION ALL
            SELECT project_id FROM project_links
              WHERE kind='collection' AND CAST(ref AS INTEGER) IN (SELECT id FROM ancestors)
            UNION ALL
            SELECT project_id FROM project_links
              WHERE kind='field' AND ref IN (
                SELECT f.slug FROM paper_fields pf JOIN fields f ON f.id=pf.field_id
                WHERE :done AND pf.paper_id=:pid AND pf.status='accepted')
            UNION ALL
            SELECT project_id FROM project_links
              WHERE kind='question' AND CAST(ref AS INTEGER) IN (
                SELECT question_id FROM evidence_entries WHERE paper_id=:pid)
        )
        SELECT id, name, CASE WHEN :active THEN id IN (SELECT id FROM linked) ELSE 0 END AS member
        FROM research_projects WHERE status='active' ORDER BY updated_at DESC
        """, {"pid": paper["id"], "done": paper["status"] == "done", "active": active})
    return {"pprojects": [p for p in rows if p["member"]],
            "all_projects": [p for p in rows if not p["member"]]}


def all_projects(registry: Registry, include_archived: bool = False) -> list[dict]:
    ensure_schema(registry)
    rows = registry.query("SELECT * FROM research_projects " + ("" if include_archived else "WHERE status='active' ")
                          + "ORDER BY status, updated_at DESC")
    out = []
    for r in rows:
        d = dict(r)
        d["papers"] = paper_count(registry, r["id"])
        d["questions"] = registry.one("SELECT count(*) AS n FROM project_links WHERE project_id=? AND kind='question'",
                                      (r["id"],))["n"]
        out.append(d)
    return out


def update(registry: Registry, pid: int, *, name=None, goal=None, status=None) -> None:
    p = get(registry, pid)
    if p is None:
        raise ValueError("这个项目不存在。")
    sets, params = [], []
    if name is not None:
        name = _name(name)
        if registry.one("SELECT 1 FROM research_projects WHERE name=? AND id!=?", (name, pid)):
            raise ValueError("已经有同名的项目。")
        sets.append("name=?"); params.append(name)  # noqa: E702
    if goal is not None:
        sets.append("goal=?"); params.append(str(goal).strip()[:4000])  # noqa: E702
    if status is not None:
        if status not in ("active", "archived"):
            raise ValueError("无效的状态。")
        sets.append("status=?"); params.append(status)  # noqa: E702
    if sets:
        registry.execute(f"UPDATE research_projects SET {', '.join(sets)}, updated_at=? WHERE id=?",
                         (*params, now_iso(), pid))


def delete(registry: Registry, pid: int) -> None:
    """Removes the project and its links only; questions, papers and jots stay as they are."""
    ensure_schema(registry)
    with registry._lock, registry.conn:  # noqa: SLF001
        registry.conn.execute("DELETE FROM project_links WHERE project_id=?", (pid,))
        registry.conn.execute("DELETE FROM research_projects WHERE id=?", (pid,))


def _valid_ref(registry: Registry, kind: str, ref: str) -> bool:
    if kind == "field":
        return registry.field_by_slug(ref) is not None
    if not ref.isdigit():
        return False
    n = int(ref)
    if kind == "question":
        return registry.one("SELECT 1 FROM evidence_questions WHERE id=? AND status='active'", (n,)) is not None
    if kind == "collection":
        return registry.one("SELECT 1 FROM collections WHERE id=?", (n,)) is not None
    return registry.one("SELECT 1 FROM papers WHERE id=? AND status!='ignored'", (n,)) is not None


def link(registry: Registry, pid: int, kind: str, ref, on: bool = True) -> None:
    if get(registry, pid) is None:
        raise ValueError("这个项目不存在。")
    if kind not in KINDS:
        raise ValueError("无效的类型。")
    ref = str(ref or "").strip()
    if on:
        if not _valid_ref(registry, kind, ref):
            raise ValueError("要加入的对象不存在。")
        registry.execute("INSERT OR IGNORE INTO project_links(project_id, kind, ref, created_at) VALUES (?,?,?,?)",
                         (pid, kind, ref, now_iso()))
    else:
        registry.execute("DELETE FROM project_links WHERE project_id=? AND kind=? AND ref=?", (pid, kind, ref))
    registry.execute("UPDATE research_projects SET updated_at=? WHERE id=?", (now_iso(), pid))


def links(registry: Registry, pid: int, *, include_papers=True) -> dict[str, list[str]]:
    ensure_schema(registry)
    out: dict[str, list[str]] = {k: [] for k in KINDS}
    condition = "" if include_papers else "AND kind!='paper'"
    for r in registry.query(f"SELECT kind,ref FROM project_links WHERE project_id=? {condition} ORDER BY created_at", (pid,)):
        if r["kind"] in out:
            out[r["kind"]].append(r["ref"])
    return out


# Avoid materializing every card and binding thousands of per-paper SQL parameters.
# UNION (not UNION ALL) also stops a malformed cycle in an imported collection tree.
SCOPE = """
WITH RECURSIVE groups(id) AS (
    SELECT CAST(ref AS INTEGER) FROM project_links WHERE project_id=:pid AND kind='collection'
    UNION SELECT c.id FROM collections c JOIN groups g ON c.parent_id=g.id
), linked(id) AS (
    SELECT CAST(ref AS INTEGER) FROM project_links WHERE project_id=:pid AND kind='paper'
    UNION SELECT pc.paper_id FROM paper_collections pc JOIN groups g ON pc.collection_id=g.id
    UNION SELECT pf.paper_id FROM project_links l JOIN fields f ON l.ref=f.slug
        JOIN paper_fields pf ON pf.field_id=f.id JOIN papers p ON p.id=pf.paper_id
        WHERE l.project_id=:pid AND l.kind='field' AND pf.status='accepted' AND p.status='done'
    UNION SELECT e.paper_id FROM project_links l JOIN evidence_entries e ON e.question_id=CAST(l.ref AS INTEGER)
        WHERE l.project_id=:pid AND l.kind='question'
)
SELECT p.id FROM linked l JOIN papers p ON p.id=l.id WHERE p.status!='ignored' AND COALESCE(p.trial,0)=0
"""


def paper_ids(registry: Registry, pid: int) -> list[int]:
    """Visible papers only. Keep the same scope for lists, assistants, and full-text results."""
    ensure_schema(registry)
    return [r[0] for r in registry.query(SCOPE + " ORDER BY p.id", {"pid": pid})]


def paper_count(registry: Registry, pid: int) -> int:
    ensure_schema(registry)
    return registry.one(f"SELECT COUNT(*) FROM ({SCOPE})", {"pid": pid})[0]


def projects_of_paper(registry: Registry, paper_id: int) -> list[dict]:
    ensure_schema(registry)
    return [{"id": p["id"], "name": p["name"]} for p in all_projects(registry)
            if paper_id in paper_ids(registry, p["id"])]


def jot_targets(pid: int, question_ids: list[str]) -> set[str]:
    """The same explicit links govern project overview and project Q&A."""
    return {f"projects/{pid}"} | {f"questions/{qid}" for qid in question_ids}


def overview(config, registry: Registry, pid: int, page: int = 1) -> dict | None:
    """Everything the project page shows. No model calls."""
    from . import evidence, notelinks
    from . import gaps as gapmod

    p = get(registry, pid)
    if p is None:
        return None
    lk = links(registry, pid, include_papers=False)
    questions = []
    for q in lk["question"]:
        row = registry.one("SELECT id, title, judgment, judgment_at FROM evidence_questions WHERE id=?", (int(q),))
        if row is None:
            continue
        counts = {r["stance"]: r["n"] for r in registry.query(
            "SELECT stance, count(*) AS n FROM evidence_entries WHERE question_id=? GROUP BY stance", (row["id"],))}
        open_gaps = [g for g in gapmod.for_question(registry, row["id"]) if g["status"] == "open"]
        questions.append({**dict(row), "supports": counts.get("supports", 0), "opposes": counts.get("opposes", 0),
                          "pending": sum(v for k, v in counts.items() if k not in ("supports", "opposes")),
                          "gaps": open_gaps})
    total = paper_count(registry, pid)
    pages = max(1, (total + 59) // 60)
    page = max(1, min(pages, page))
    papers = [dict(r) for r in registry.query(f"""
        SELECT id,title,first_author,year,journal,read_status,starred FROM papers
        WHERE id IN ({SCOPE}) ORDER BY COALESCE(year,0) DESC,id DESC LIMIT 60 OFFSET :start
        """, {"pid": pid, "start": 60 * (page-1)})]
    recent = []
    if lk["question"]:
        recent = [dict(r) for r in registry.query(
            "SELECT e.id, e.question_id, e.paper_id, e.page, e.quote, e.region_label, e.stance, e.revision, e.rects_json, "
            "e.source, e.created_at, p.first_author, p.year, q.title AS question FROM evidence_entries e "
            "JOIN papers p ON p.id=e.paper_id JOIN evidence_questions q ON q.id=e.question_id "
            "WHERE e.question_id IN (SELECT value FROM json_each(?)) ORDER BY e.id DESC LIMIT 10",
            (json.dumps([int(q) for q in lk["question"]]),))]
        for r in recent:
            r["url"] = evidence.anchor_path(r)
    targets = jot_targets(pid, lk["question"])
    groups = []
    for c in lk["collection"]:
        g = registry.one("SELECT id, name FROM collections WHERE id=?", (int(c),))
        if g:
            groups.append(dict(g))
    fields = [f for f in (registry.field_by_slug(s) for s in lk["field"]) if f is not None]
    own = [dict(r) for r in registry.query("""
        SELECT p.id,p.title,p.first_author,p.year FROM project_links l JOIN papers p ON p.id=CAST(l.ref AS INTEGER)
        WHERE l.project_id=? AND l.kind='paper' AND p.id IN (SELECT value FROM json_each(?))
        ORDER BY p.id""", (pid, json.dumps([r["id"] for r in papers])))]
    return {"project": dict(p), "questions": questions, "papers": papers, "recent": recent,
            "paper_count": total, "page": page, "pages": pages,
            "jots": notelinks.jots_linking(config.knowledge_dir, targets), "groups": groups, "fields": fields,
            "own_papers": own, "link_text": f"[[projects/{pid}|{p['name'].replace(']', '').replace('|', '/')}]]"}
