"""[[links]] between notes, papers and fields; backlinks (CLAUDE.md §15.8)."""

from __future__ import annotations

import re
from pathlib import Path

from .registry import Registry

_LINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")


def suggest(registry: Registry, q: str, limit: int = 12) -> list[dict]:
    q = q.strip()
    like = f"%{q}%"
    out = []
    for p in registry.query(
            "SELECT id, title, first_author, year, journal, kb_path FROM papers WHERE kb_path IS NOT NULL AND "
            "(title LIKE ? OR first_author LIKE ? OR journal LIKE ? OR doi LIKE ?) ORDER BY id DESC LIMIT ?",
            (like, like, like, like, limit)):
        who = f"{p['first_author'] or '?'} {p['year'] or ''}".strip()
        out.append({"kind": "paper", "label": f"{who} · {p['title']}", "insert": f"[[{p['kb_path'][:-3]}|{who}]]"})
    for f in registry.query("SELECT slug, name_zh, name_en FROM fields WHERE status='active' AND "
                            "(name_zh LIKE ? OR name_en LIKE ? OR slug LIKE ?) LIMIT ?", (like, like, like, 6)):
        out.append({"kind": "field", "label": f"学科 · {f['name_zh']}", "insert": f"[[fields/{f['slug']}|{f['name_zh']}]]"})
    if registry.one("SELECT 1 FROM sqlite_master WHERE name='research_projects'"):
        for pr in registry.query("SELECT id, name FROM research_projects WHERE status='active' AND name LIKE ? "
                                 "ORDER BY updated_at DESC LIMIT ?", (like, 4)):
            label = pr["name"].replace("]", "").replace("|", "/")[:80]
            out.append({"kind": "project", "label": f"研究项目 · {pr['name']}", "insert": f"[[projects/{pr['id']}|{label}]]"})
    if registry.one("SELECT 1 FROM sqlite_master WHERE name='evidence_questions'"):
        for qn in registry.query("SELECT id, title FROM evidence_questions WHERE status='active' AND title LIKE ? "
                                 "ORDER BY id DESC LIMIT ?", (like, 6)):
            label = qn["title"].replace("]", "").replace("|", "/")[:80]
            out.append({"kind": "question", "label": f"研究问题 · {qn['title']}", "insert": f"[[questions/{qn['id']}|{label}]]"})
    return out


def links_to(text: str, targets: set[str]) -> bool:
    """Match literal wiki link destinations, never their human-readable labels."""
    return bool(_targets(text) & targets)


def jots_linking(knowledge_dir: Path, targets: set[str]) -> list[dict]:
    """Finished jots that link to any of ``targets`` (e.g. {"fields/x"} or {"questions/3"}), newest first."""
    from . import notecards

    out = []
    for j in notecards.list_jots(knowledge_dir):
        if j["draft"] or not links_to(j["body"], targets):
            continue
        out.append({"id": j["id"], "when": notecards.when(j["created"]), "title": notecards.jot_title(j["body"]),
                    "url": f"/notes#jot-{j['id']}"})
    return out


def _targets(text: str) -> set[str]:
    return {m.group(1).strip() for m in _LINK.finditer(text)}


_LINK_CACHE: dict[str, tuple[int, int, frozenset[str]]] = {}  # path -> (mtime_ns, size, link targets)


def _file_targets(f: Path) -> frozenset[str] | None:
    """The [[link]] targets of a file, re-read only when it changed (every panel asks for backlinks)."""
    try:
        st = f.stat()
    except OSError:
        return None
    key = str(f)
    hit = _LINK_CACHE.get(key)
    if hit is not None and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
        return hit[2]
    try:
        targets = frozenset(_targets(f.read_text("utf-8")))
    except OSError:
        return None
    if len(_LINK_CACHE) > 20000:
        _LINK_CACHE.clear()
    _LINK_CACHE[key] = (st.st_mtime_ns, st.st_size, targets)
    return targets


def backlinks(registry: Registry, knowledge_dir: Path, paper_id: int) -> list[dict]:
    """Notes (of other papers), Q&A and comparisons that link to this paper."""
    p = registry.get_paper(paper_id)
    if p is None or not p["kb_path"]:
        return []
    full = p["kb_path"][:-3]                     # papers/<stem>/<stem>
    stem = Path(full).name
    wanted = {full, stem, f"{stem}.notes"}
    owners = {r["kb_path"][:-3].split("/")[-1]: r for r in registry.query(
        "SELECT id, title, first_author, year, kb_path FROM papers WHERE kb_path IS NOT NULL")}
    out = []
    files = list((knowledge_dir / "papers").glob("*/*.notes.md")) + list((knowledge_dir / "qa").glob("*.md")) \
        + list((knowledge_dir / "comparisons").glob("*.md")) + list((knowledge_dir / "notes").glob("*.md"))
    for f in files:
        if f.name == f"{stem}.notes.md":
            continue
        targets = _file_targets(f)
        if not targets or not (targets & wanted):
            continue
        try:
            text = f.read_text("utf-8")
        except OSError:
            continue
        m = next(m for m in _LINK.finditer(text) if m.group(1).strip() in wanted)
        snippet = " ".join(text[max(0, m.start() - 80):m.end() + 80].split())
        if f.name.endswith(".notes.md"):
            owner = owners.get(f.name[:-len(".notes.md")])
            out.append({"kind": "notes", "paper_id": owner["id"] if owner else None,
                        "label": f"{owner['first_author'] or '?'} {owner['year'] or ''} 的笔记" if owner else f.name,
                        "snippet": snippet})
        elif f.parent.name == "notes":  # a library-wide jot: notes/<date>-<time>-<id>.md
            when = f.stem[:10] + (" " + f.stem[11:13] + ":" + f.stem[13:15] if len(f.stem) > 16 else "")
            out.append({"kind": "jot", "paper_id": None, "label": f"随笔 · {when}", "snippet": snippet,
                        "url": f"/notes#jot-{f.stem.rsplit('-', 1)[-1]}", "path": f"notes/{f.name}"})
        else:
            out.append({"kind": f.parent.name, "paper_id": None, "label": f"{'问答' if f.parent.name == 'qa' else '对比'} · {f.stem}",
                        "snippet": snippet, "path": f"{f.parent.name}/{f.name}"})
    return out
