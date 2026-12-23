"""Read-only library queries shared by the `papermap query` command and the MCP server.

Everything here reads through a SQLite connection opened with ``mode=ro`` and
``query_only``, so an outside agent (DeepSeek Harness, Claude Code, Codex …)
can look things up while the desktop app keeps running, and cannot change the
library by accident. Results are plain dicts that serialize to JSON.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterator

from . import library
from .registry import Registry

PAGES_LIMIT = 24000
STANCES = ("all", "supports", "opposes", "pending")


class ReadOnlyRegistry(Registry):
    """A Registry that never writes: no schema setup, no migrations, query_only."""

    def __init__(self, db_path: str | Path):  # noqa: D107 - deliberately skips Registry.__init__
        self.db_path = Path(db_path)
        if not self.db_path.exists():
            raise FileNotFoundError(f"no library database at {self.db_path}")
        self._lock = threading.RLock()
        self._workers = set()
        self._closing = False
        self._open(readonly=True)

    def initialize_schema(self) -> None:
        pass

    def ensure_schema(self, script: str, additions=None) -> None:
        # Optional tables may be missing in older read-only snapshots.
        return

    def execute(self, sql, params=()):
        raise PermissionError("the library is opened read-only")

    @contextmanager
    def transaction(self):
        raise PermissionError("the library is opened read-only")
        yield  # pragma: no cover


@contextmanager
def open_library(db_path: str | Path) -> Iterator[ReadOnlyRegistry]:
    reg = ReadOnlyRegistry(db_path)
    with closing(reg):
        yield reg


class NotFound(LookupError):
    pass


def _has_table(reg, name: str) -> bool:
    return reg.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)) is not None


def _who(row) -> str:
    return f"{row['first_author'] or '?'} {row['year'] or ''}".strip()


def _one_sentence(card_json: str | None) -> str:
    try:
        return (json.loads(card_json or "{}").get("one_sentence") or "").strip()
    except ValueError:
        return ""


def _paper_row(reg, paper_id: int):
    row = reg.one("SELECT * FROM papers WHERE id=? AND status!='ignored'", (paper_id,))
    if row is None:
        raise NotFound(f"paper {paper_id} not found")
    return row


def _paper_brief(row, base: str) -> dict:
    return {"id": row["id"], "title": row["title"], "first_author": row["first_author"], "year": row["year"],
            "journal": row["journal"], "doi": row["doi"], "url": f"{base}/paper/{row['id']}"}


# ------------------------------------------------------------------ scopes
def scope_ids(reg, scope: str) -> list[int] | None:
    """'' whole library; 'star'; 'u:<purpose tag>'; 'c:<group id>'; 'f:<field slug>'; 'p:<project id>'."""
    scope = (scope or "").strip()
    if not scope:
        return None
    from . import qa

    if not re.fullmatch(r"star|u:.+|c:\d+|f:[\w-]+|p:\d+", scope):
        raise ValueError(f"unknown scope {scope!r}; see `papermap query scopes`")
    try:
        return qa.scope_paper_ids(reg, scope) or [-1]
    except sqlite3.OperationalError:  # the table behind this scope does not exist yet
        return [-1]


def scopes(reg) -> dict:
    """What can be passed as --scope: fields, groups, purpose tags, projects."""
    out: dict = {"fields": [], "groups": [], "purposes": [], "projects": []}
    for f in reg.active_fields():
        n = reg.one("SELECT count(*) AS n FROM paper_fields pf JOIN papers p ON p.id=pf.paper_id "
                    "WHERE pf.field_id=? AND pf.status='accepted' AND p.status='done'", (f["id"],))["n"]
        out["fields"].append({"scope": f"f:{f['slug']}", "name": f["name_en"] or f["name_zh"],
                              "name_zh": f["name_zh"], "axis": f["axis"], "papers": n})
    if _has_table(reg, "collections"):
        out["groups"] = [{"scope": f"c:{r['id']}", "name": r["name"], "parent": r["parent_id"], "papers": r["n"]}
                         for r in reg.collections()]
    if _has_table(reg, "paper_purposes"):
        out["purposes"] = [{"scope": f"u:{r['tag']}", "papers": r["n"]} for r in reg.query(
            "SELECT tag, count(*) AS n FROM paper_purposes GROUP BY tag ORDER BY n DESC")]
    if _has_table(reg, "research_projects"):
        from . import projects

        out["projects"] = [{"scope": f"p:{r['id']}", "name": r["name"], "goal": r["goal"], "papers": r["papers"]}
                           for r in projects.all_projects(reg)]
    out["starred"] = {"scope": "star", "papers": reg.one("SELECT count(*) AS n FROM papers WHERE starred=1 "
                                                          "AND status!='ignored'")["n"]}
    return out


# ------------------------------------------------------------------ papers
def papers(reg, base: str, scope: str = "", contains: str = "", limit: int = 40, offset: int = 0) -> dict:
    ids = scope_ids(reg, scope)
    sql = "SELECT * FROM papers WHERE status='done' AND COALESCE(trial,0)=0"
    params: list = []
    if ids is not None:
        sql += f" AND id IN ({','.join('?' * len(ids))})"
        params += ids
    for w in contains.split()[:6]:
        sql += " AND (title LIKE ? OR first_author LIKE ? OR journal LIKE ? OR doi LIKE ?)"
        params += [f"%{w}%"] * 4
    rows = reg.query(sql + " ORDER BY year DESC, id DESC LIMIT ? OFFSET ?", (*params, limit + 1, offset))
    items = [{**_paper_brief(r, base), "one_sentence": _one_sentence(r["card_json"])} for r in rows[:limit]]
    return {"items": items, "next_offset": offset + limit if len(rows) > limit else None}


def search(reg, base: str, knowledge_dir: Path | None, q: str, scope: str = "", limit: int = 15,
           offset: int = 0) -> dict:
    from . import notecards
    from . import search as srch

    ids = scope_ids(reg, scope)
    hits = srch.search(reg, q, paper_ids=ids, limit=limit + 1, offset=offset, visible_only=True, include_body=False)
    page_hits = hits[:limit]
    pids = sorted({h["paper_id"] for h in page_hits})
    rows = {r["id"]: r for r in reg.query(
        f"SELECT * FROM papers WHERE id IN ({','.join('?' * len(pids)) or 'NULL'}) AND status!='ignored'",
        tuple(pids))}
    items = []
    for h in page_hits:
        row = rows.get(h["paper_id"])
        if row is None:
            continue
        page = h["page"] + 1 if h["page"] is not None else None
        url = f"{base}/reader/{row['id']}?page={page}" if page else f"{base}/paper/{row['id']}"
        items.append({"paper_id": row["id"], "title": row["title"], "who": _who(row), "doi": row["doi"],
                      "kind": h["kind"], "page": page, "snippet": h["snippet"], "url": url})
    out: dict = {"items": items, "next_offset": offset + limit if len(hits) > limit else None}
    if knowledge_dir is not None and offset == 0:
        jots = notecards.search_jots(knowledge_dir, srch.query_terms(q), include_drafts=False, limit=5)
        if jots:
            out["jots"] = [{"id": j["id"], "created": j["created"], "snippet": j["snippet"],
                            "url": f"{base}/notes#jot-{j['id']}"} for j in jots]
    return out


def card(reg, base: str, knowledge_dir: Path, paper_id: int) -> dict:
    row = _paper_row(reg, paper_id)
    text, source = "", None
    if row["card_override"]:
        text, source = row["card_override"], "edited"
    elif row["kb_path"]:
        path = knowledge_dir / row["kb_path"]
        if path.exists():
            text = re.sub(r"^---\n.*?\n---\n", "", path.read_text(encoding="utf-8"), count=1, flags=re.S)
            source = "card_file"
    if not text and row["card_json"]:
        text, source = json.dumps(json.loads(row["card_json"]), ensure_ascii=False, indent=1), "generated_json"
    fields = [{"slug": f["slug"], "name": f["name_en"] or f["name_zh"], "axis": f["axis"]}
              for f in reg.paper_field_rows(paper_id) if f["status"] == "accepted"]
    return {"paper": _paper_brief(row, base), "fields": fields, "source": source, "card": text}


def pdf_for(knowledge_dir: Path, reg, paper_id: int) -> Path | None:
    """The PDF the reader shows by default (published version first), if it is on this computer."""
    from . import versions

    row = reg.one("SELECT kb_path FROM papers WHERE id=?", (paper_id,))
    if row is None:
        return None
    try:
        pref = versions.preferred(knowledge_dir, reg, paper_id)
    except sqlite3.OperationalError:  # old library without the versions table
        pref = None
    if pref:
        return pref[0]
    if row["kb_path"] and row["kb_path"].count("/") >= 2:
        p = library.pdf_path(knowledge_dir, row["kb_path"])
        if p.exists():
            return p
    return next((Path(f) for f in reg.paper_file_paths(paper_id) if Path(f).exists()), None)


def pages(reg, base: str, knowledge_dir: Path, paper_id: int, start: int = 1, end: int | None = None,
          max_chars: int = PAGES_LIMIT) -> dict:
    import pymupdf

    row = _paper_row(reg, paper_id)
    pdf = pdf_for(knowledge_dir, reg, paper_id)
    if pdf is None or not Path(pdf).exists():
        raise NotFound(f"paper {paper_id} has no PDF on this computer")
    out, used, next_start = [], 0, None
    with pymupdf.open(pdf) as doc:
        n = len(doc)
        start = min(max(1, start), n)
        end = min(max(start, end or n), n)
        for i in range(start - 1, end):
            text = doc[i].get_text().strip()
            if used + len(text) > max_chars and out:
                next_start = i + 1
                break
            out.append({"page": i + 1, "text": text[:max_chars], "url": f"{base}/reader/{paper_id}?page={i + 1}"})
            used += len(text)
    return {"paper": _paper_brief(row, base), "page_count": n, "pages": out, "next_start": next_start}


# ------------------------------------------------------------------ research questions
def questions(reg, base: str, contains: str = "") -> dict:
    if not _has_table(reg, "evidence_questions"):
        return {"items": []}
    rows = reg.query("SELECT q.id, q.title, q.judgment, (SELECT count(*) FROM evidence_entries e "
                     "WHERE e.question_id=q.id) AS n FROM evidence_questions q WHERE q.status='active' "
                     "AND instr(lower(q.title), lower(?))>0 ORDER BY q.id", (contains.strip(),))
    return {"items": [{"id": r["id"], "title": r["title"], "judgment": r["judgment"] or "", "excerpts": r["n"],
                       "url": f"{base}/evidence?question={r['id']}"} for r in rows]}


def evidence(reg, base: str, question_id: int, stance: str = "all") -> dict:
    from . import evidence as ev

    if stance not in STANCES:
        raise ValueError(f"stance must be one of {', '.join(STANCES)}")
    data = ev.question_comparison(reg, question_id) if _has_table(reg, "evidence_questions") else None
    if data is None:
        raise NotFound(f"research question {question_id} not found")
    groups = []
    for paper in data["papers"]:
        items = []
        for e in paper["evidence"]:
            if stance != "all" and e["stance"] != stance:
                continue
            item = {**e, "url": base + e["url"]}
            if e.get("source") == "region":
                item["preview_url"] = f"{base}/api/evidence/entries/{e['id']}/preview.png"
            items.append(item)
        if items:
            groups.append({**{k: paper[k] for k in ("paper_id", "title", "doi", "first_author", "year")},
                           "card_context": paper.get("card_context"), "evidence": items})
    return {"id": data["id"], "title": data["title"], "judgment": data["judgment"], "gaps": data["gaps"],
            "url": f"{base}/evidence?question={question_id}", "papers": groups}


# ------------------------------------------------------------------ tables and exports
def _ids(reg, paper_ids: list[int] | None, scope: str) -> list[int]:
    if paper_ids:
        return list(dict.fromkeys(paper_ids))
    ids = scope_ids(reg, scope)
    if ids is None:
        raise ValueError("give paper ids or a --scope")
    return [i for i in ids if i > 0]


def compare(reg, base: str, paper_ids: list[int] | None = None, scope: str = "") -> dict:
    """The comparison table built from cards (no model call): one row per paper."""
    from . import compare as cmp

    rows_ = cmp.rows(reg, _ids(reg, paper_ids, scope)) if _has_table(reg, "data_resources") else []
    items = []
    for r in rows_:
        d = {k: r[k] for k, _ in cmp.COLUMNS}
        d.update({"paper_id": r["paper"]["id"], "who": r["who"], "title": r["paper"]["title"],
                  "doi": r["paper"]["doi"], "url": f"{base}/paper/{r['paper']['id']}"})
        items.append(d)
    head = ["paper"] + [k for k, _ in cmp.COLUMNS]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for d in items:
        cells = [f"{d['who']} (paper {d['paper_id']})"] + [
            cmp._cell(d[k]).replace("|", "/").replace("\n", " ") for k, _ in cmp.COLUMNS]  # noqa: SLF001
        lines.append("| " + " | ".join(cells) + " |")
    return {"columns": head, "items": items, "markdown": "\n".join(lines) + "\n" if items else ""}


def resources(reg, base: str, scope: str = "", kind: str = "", contains: str = "") -> dict:
    from . import resources as res

    if not _has_table(reg, "data_resources"):
        return {"items": []}
    ids = scope_ids(reg, scope)
    rows = res.rows(reg, kind=kind, paper_ids=ids, q=contains)
    keep = ("paper_id", "title", "first_author", "year", "journal", "kind", "label", "accession", "role",
            "page", "url", "context")
    items = []
    for r in rows:
        d = {k: r[k] for k in keep if k in r.keys()}
        d["page"] = (r["page"] or 0) + 1  # stored 0-based
        d["paper_url"] = f"{base}/paper/{r['paper_id']}"
        items.append(d)
    return {"items": items}


def cite(reg, paper_ids: list[int] | None = None, scope: str = "", fmt: str = "bibtex") -> str:
    from . import citations_export as ce

    ids = _ids(reg, paper_ids, scope)
    if fmt == "ris":
        return ce.ris(reg, ids)
    if fmt == "bibtex":
        return ce.bibtex(reg, ids)
    raise ValueError("format must be bibtex or ris")
