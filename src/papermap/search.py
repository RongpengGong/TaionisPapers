"""Full-text search over the whole library (CLAUDE.md §15.1).

One FTS5 table (trigram tokenizer: works for English and Chinese substrings)
holds PDF pages, cards, notes, annotations, translations and skill outputs.
Short Han queries use a companion FTS index. Two ASCII letters or digits use a
pair bitmap. Both paths verify candidates against the original text with LIKE.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import time
from pathlib import Path

import pymupdf

from . import library, matcher, native_core, notecards, ocr, pdf_tasks, ranking, relevance, search_aux
from .registry import Registry

log = logging.getLogger(__name__)
KINDS = {"page": "正文", "card": "卡片", "notes": "笔记", "annotation": "批注", "translation": "译文", "skill": "技能解读"}

SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS search_index USING fts5(
    paper_id UNINDEXED, kind UNINDEXED, page UNINDEXED, label UNINDEXED, body,
    tokenize='trigram'
);
CREATE TABLE IF NOT EXISTS search_state (paper_id INTEGER PRIMARY KEY, signature TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS search_pages (paper_id INTEGER PRIMARY KEY, signature TEXT NOT NULL);
"""


def ensure_schema(registry: Registry) -> None:
    registry.ensure_schema(SCHEMA + search_aux.SCHEMA, search_aux.ADDITIONS)
    registry.ensure_schema(search_aux.UPGRADE_INDEX)


def backfill(registry: Registry, *, force: bool = False) -> None:
    """Migrate just the existing text, without re-reading any PDFs or charging for models."""
    ensure_schema(registry)
    if force:
        with registry.transaction() as db:
            search_aux.reset(db)
    while not search_aux.backfill_step(registry):
        if registry._closing:
            return
        time.sleep(.001)  # let input, annotation writes and foreground queries through


def _strip_front(text: str) -> str:
    return re.sub(r"^---\n.*?\n---\n", "", text, count=1, flags=re.S)


def _pages(pdf: Path, cache: Path) -> list:
    docs = []
    with pymupdf.open(pdf) as doc:
        auto = ocr.scanned_document(doc)
        for i, page in enumerate(doc):
            text = " ".join(ocr.page_text(page, cache, auto).split())
            if text:
                docs.append(("page", i, f"p.{i + 1}", text))
    return docs


def _docs(knowledge_dir: Path, registry: Registry, row, pdf: Path | None, cache: Path | None = None) -> list:
    """Collect just the changed parts, never sending a DB handle to the PDF worker."""
    docs = []
    if pdf is not None and pdf.exists():
        docs = pdf_tasks.run(_pages, pdf, cache or ocr.cache_for(pdf, registry.db_path.parent))
    if row["kb_path"]:
        card = knowledge_dir / row["kb_path"]
        if card.exists():
            docs.append(("card", None, "卡片", _strip_front(card.read_text("utf-8"))))
        if row["kb_path"].count("/") >= 2:
            tj = card.with_name(f"{card.stem}.translation.json")
            if tj.exists():
                try:
                    paras = json.loads(tj.read_text("utf-8"))["paragraphs"]
                    docs.append(("translation", None, "译文", "\n".join(p.get("tr", "") for p in paras)))
                except (ValueError, KeyError):
                    pass
            for f in card.parent.glob(f"{card.stem}.*.md"):
                kind = f.name[len(card.stem) + 1:-3]
                if kind not in ("notes", "translation", "annotations"):
                    docs.append(("skill", None, kind, _strip_front(f.read_text("utf-8"))))
    return docs


def _notes(knowledge_dir: Path, kb_path: str | None) -> list:
    if not kb_path or kb_path.count("/") < 2:
        return []
    path = library.notes_path(knowledge_dir, kb_path)
    try:
        text = notecards.plain(path.read_text("utf-8"))
    except FileNotFoundError:
        return []
    return [("notes", None, "我的笔记", text)] if text.strip() else []


def _annotation_rows(registry: Registry, paper_id: int, page: int | None = None) -> list:
    query = "SELECT id,page,text,note FROM annotations WHERE paper_id=?"
    if page is not None:
        return registry.query(query + " AND page=? ORDER BY id", (paper_id, page))
    return registry.query(query + " ORDER BY page,id", (paper_id,))


def _annotations(registry: Registry, paper_id: int, page: int | None = None) -> list:
    return [("annotation", a["page"], f"p.{a['page'] + 1} 批注", f"{a['text'] or ''}\n{a['note'] or ''}")
            for a in _annotation_rows(registry, paper_id, page)]


def _legacy_pages(signature: str) -> str:
    """0.2.50 already stored the OCR version, PDF digest and cache mtime."""
    parts = signature.split("|", 4)
    if len(parts) < 3 or not parts[2].startswith(ocr.CACHE_VERSION + ":"):
        return ""
    return "|".join(parts[2:4] if len(parts) >= 4 and parts[3].isdigit() else parts[2:3])


def _signature(knowledge_dir: Path, registry: Registry, row, cache: Path | None) -> tuple[str, str]:
    annotations = _annotation_rows(registry, row["id"])
    parts = [str(row["updated_at"]), str(len(annotations))]
    pdf_key = ""
    if cache:
        parts.append(f"{ocr.CACHE_VERSION}:{cache.name}")
        if cache.exists():
            parts.append(str(cache.stat().st_mtime_ns))
        pdf_key = "|".join(parts[2:])
    if row["kb_path"]:
        folder = (knowledge_dir / row["kb_path"]).parent
        if folder.exists():
            # notes change while typing; index_notes updates them alone (no PDF re-read)
            parts += [f"{f.name}:{f.stat().st_mtime}" for f in sorted(folder.glob("*.md")) + sorted(folder.glob("*.json"))
                      if not f.name.endswith(".notes.md")]
    # Timestamps of annotation edits only have second precision.
    if annotations:
        payload = [(a["id"], a["page"], a["text"], a["note"]) for a in annotations]
        parts.append(hashlib.sha256(json.dumps(payload).encode()).hexdigest())
    return "|".join(parts), pdf_key


def index_paper(knowledge_dir: Path, registry: Registry, paper_id: int, pdf: Path | None, force: bool = False,
                *, revision: str | None = None) -> bool:
    """(Re)index one paper if anything changed. Metadata-only edits reuse its PDF pages."""
    ensure_schema(registry)
    row = registry.one("SELECT id,kb_path,updated_at FROM papers WHERE id=? AND status!='ignored'", (paper_id,))
    if row is None:
        return False
    cache = ocr.cache_for(pdf, registry.db_path.parent, revision=revision) if pdf and pdf.is_file() else None
    sig, pdf_key = _signature(knowledge_dir, registry, row, cache)
    old = registry.one("SELECT s.signature, p.signature AS pages FROM search_state s "
                       "LEFT JOIN search_pages p ON p.paper_id=s.paper_id WHERE s.paper_id=?", (paper_id,))
    if old is not None and old["signature"] == sig and not force:
        return False
    previous = (old["pages"] if old["pages"] is not None else _legacy_pages(old["signature"])) if old else ""
    keep = bool(not force and pdf_key and previous == pdf_key)
    before = cache.stat().st_mtime_ns if cache and cache.exists() else None
    try:
        docs = _docs(knowledge_dir, registry, row, None if keep else pdf, cache)
    except (pymupdf.FileDataError, pymupdf.EmptyFileError, RuntimeError):
        # A damaged PDF must not hide a new note or destroy an existing page index.
        if keep or not pdf:
            raise
        log.warning("Cannot read PDF for paper %s, retaining indexed pages", paper_id, exc_info=True)
        docs = _docs(knowledge_dir, registry, row, None, cache)
        keep, pdf_key, sig = True, previous, ""  # retry on the next maintenance pass
    if cache and not keep:
        from .evidence import document_revision
        if document_revision(pdf) != cache.name:
            raise OSError("PDF changed during indexing")
    features = search_aux.prepare([doc[3] for doc in docs])
    docs = [(*doc, *extra) for doc, extra in zip(docs, features, strict=True)]
    with registry.transaction() as db:
        current = db.execute("SELECT status,kb_path FROM papers WHERE id=?", (paper_id,)).fetchone()
        if not current or current["status"] == "ignored" or current["kb_path"] != row["kb_path"]:
            return False
        # A reader may have recognized a page after _docs had already read it.
        # Reconcile inside the same transaction used by index_ocr_page.
        if not keep and cache and cache.exists() and cache.stat().st_mtime_ns != before:
            changed_pages = {}
            for path in cache.glob("*.json"):
                if path.stem.isdecimal() and (before is None or path.stat().st_mtime_ns >= before):
                    found = ocr.cached_words(path)
                    if found:
                        page = int(path.stem)
                        changed_pages[page] = ("page", page, f"p.{page+1}", " ".join(ocr.lines(found)))
            docs = [d for d in docs if d[0] != "page" or d[1] not in changed_pages]
            docs.extend(changed_pages.values())
        # A save in the reader may finish while PDF extraction is in progress.
        # Read the current user edits in the same serialized step as index_notes.
        docs.extend(_notes(knowledge_dir, current["kb_path"]))
        docs.extend(_annotations(registry, paper_id))
        # A paper status or chat update can invalidate the file signature while
        # leaving every searchable field intact. Preserve the FTS row order.
        metadata_only = not force and old is not None and (keep or not pdf_key)
        if not metadata_only or not search_aux.matches_documents(db, paper_id, docs, keep_pages=keep):
            search_aux.replace(db, paper_id, docs, keep_pages=keep)
        db.execute("INSERT OR REPLACE INTO search_state(paper_id,signature) VALUES (?,?)", (paper_id, sig))
        db.execute("INSERT OR REPLACE INTO search_pages(paper_id,signature) VALUES (?,?)", (paper_id, pdf_key))
    return True


def index_notes(knowledge_dir: Path, registry: Registry, paper_id: int) -> None:
    """Refresh only the "My notes" rows of one paper: cheap enough to run after every save."""
    ensure_schema(registry)
    with registry.transaction() as db:
        row = db.execute("SELECT kb_path FROM papers WHERE id=? AND status!='ignored'", (paper_id,)).fetchone()
        if row and row["kb_path"] and row["kb_path"].count("/") >= 2:
            search_aux.replace(db, paper_id, _notes(knowledge_dir, row["kb_path"]), kind="notes")


def index_annotations(registry: Registry, paper_id: int, pages: set[int] | None = None) -> None:
    """Only replace affected pages. Preserve other annotations and their search order."""
    ensure_schema(registry)
    with registry.transaction() as db:
        if db.execute("SELECT 1 FROM papers WHERE id=? AND status!='ignored'", (paper_id,)).fetchone():
            if pages is None or not search_aux.ready(registry):
                search_aux.replace(db, paper_id, _annotations(registry, paper_id), kind="annotation")
            else:
                for page in sorted(pages):
                    search_aux.replace(db, paper_id, _annotations(registry, paper_id, page),
                                       kind="annotation", page=page)


def index_ocr_page(registry: Registry, paper_id: int, page: int, words: list) -> None:
    """Make a scan searchable immediately, including papers without a model card."""
    ensure_schema(registry)
    body = " ".join(ocr.lines(words))
    with registry.transaction() as db:
        if not db.execute("SELECT 1 FROM papers WHERE id=? AND status!='ignored'", (paper_id,)).fetchone():
            return
        key = (paper_id, page)
        if search_aux.ready(registry):
            previous = db.execute("SELECT body FROM search_index WHERE rowid IN (SELECT rid FROM search_rows "
                                  "WHERE paper_id=? AND page=? AND kind='page')", key).fetchone()
        else:
            previous = db.execute("SELECT body FROM search_index WHERE paper_id=? AND page=? AND kind='page'", key).fetchone()
        if previous is not None and previous["body"] == body:
            return
        search_aux.replace(db, paper_id, [("page", page, f"p.{page+1}", body)], kind="page", page=page)


def drop_paper(registry: Registry, paper_id: int) -> None:
    ensure_schema(registry)
    with registry.transaction() as db:
        drop_in_transaction(db, paper_id)


def drop_in_transaction(db, paper_id: int) -> None:
    """Keep both indexes in the same commit as deletion or duplicate merging."""
    search_aux.replace(db, paper_id, [])
    db.execute("DELETE FROM search_state WHERE paper_id=?", (paper_id,))
    db.execute("DELETE FROM search_pages WHERE paper_id=?", (paper_id,))
    db.execute("DELETE FROM maintenance_revisions WHERE paper_id=?", (paper_id,))


def snippet(text: str, terms: list[str], width: int = 90) -> str:
    # Han terms are case invariant. Avoid making a lowercased copy of every
    # translation or PDF page. U+0130 expands under lower(), changing offsets.
    low = text if search_aux.han_only(terms) and "\u0130" not in text else text.lower()
    pos = min((i for i in (low.find(t.lower()) for t in terms) if i >= 0), default=0)
    start = max(0, pos - width)
    return _excerpt(text, start, pos + width * 2)


def _excerpt(text: str | bytes, start: int, end: int) -> str:
    part = text[start:end]
    if isinstance(part, bytes):
        part = part.decode()
    s = ("…" if start else "") + part + ("…" if end < len(text) else "")
    return " ".join(s.split())


def _preview(body: bytes, terms: list[str], find) -> str:
    if len(body) <= 90:
        return " ".join(body.decode().split())
    bounds = find(body)
    if bounds is not None:
        try:
            return _excerpt(body, *bounds)
        except UnicodeDecodeError:
            pass  # a mismatched native build may have returned a non-boundary
    return snippet(body.decode(), terms)


def query_terms(q: str) -> list[str]:
    """Split on whitespace; "quoted phrases" stay together."""
    terms = [a or b for a, b in re.findall(r'"([^"]+)"|(\S+)', q)]
    return [t for t in terms if t.strip()]


def _plan(terms, any_term):
    core = native_core.engine()
    if core:
        return core.plan(terms, any_term)
    long_terms = [t for t in terms if len(t) >= 3]
    short_terms = [t for t in terms if len(t) < 3]
    conds, cparams = [], []
    mixed_or = bool(long_terms and short_terms and any_term)
    if long_terms:
        # FTS5 cannot evaluate MATCH on one branch of a mixed OR with LIKE.
        conds.append("rowid IN (SELECT rowid FROM search_index WHERE search_index MATCH ?)"
                     if mixed_or else "search_index MATCH ?")
        cparams.append((" OR " if any_term else " AND ").join('"' + t.replace('"', '""') + '"' for t in long_terms))
    for t in short_terms:
        conds.append("body LIKE ?")
        cparams.append(f"%{t}%")
    predicate = "(" + (" OR " if any_term else " AND ").join(conds) + ")"
    return long_terms, bool(short_terms), mixed_or, predicate, cparams, search_aux.expression(terms, any_term)


def search(registry: Registry, q: str, kinds: set[str] | None = None, paper_ids: list[int] | None = None,
           limit: int = 300, any_term: bool = False, terms: list[str] | None = None, *,
           offset: int = 0, visible_only: bool = False, include_body: bool = True) -> list[dict]:
    """Return hits with a snippet. Evidence and QA consumers also need the full body."""
    if not registry.one("SELECT 1 FROM sqlite_master WHERE name='search_index' AND type='table'"):
        return []
    terms = terms if terms is not None else query_terms(q)
    if not terms:
        return []
    long_terms, short_terms, mixed_or, condition, cparams, han_query = _plan(terms, any_term)
    where, params = [condition], list(cparams)
    if kinds:
        where.append(f"kind IN ({','.join('?' * len(kinds))})")
        params += sorted(kinds)
    if paper_ids and len(paper_ids) > 500:
        # Keep the query below SQLite's variable limit even for a six-figure project.
        where.append("paper_id IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(paper_ids, separators=(",", ":")))
    elif paper_ids:
        where.append(f"paper_id IN ({','.join('?' * len(paper_ids))})")
        params += paper_ids
    if visible_only:
        where.append("EXISTS (SELECT 1 FROM papers WHERE id=search_index.paper_id AND status!='ignored')")
    # Keep whole translations out of the Python Unicode heap on preview-only
    # routes. CAST AS BLOB uses the database's native encoding.
    find = None if include_body else matcher.snippet_finder(terms)
    if find and registry.one("PRAGMA encoding")[0] != "UTF-8":
        find = None
    projection = "CAST(body AS BLOB) AS body" if find else "body"

    def hit(r):
        body = r["body"]
        item = {"paper_id": int(r["paper_id"]), "kind": r["kind"], "page": r["page"], "label": r["label"],
                "snippet": _preview(body, terms, find) if find else snippet(body, terms)}
        if include_body:
            item["body"] = body
        return item

    def collect(statement, values):
        if find:
            return registry.query_mapped(statement, values, hit)
        # More expensive Python work stays outside the connection lock.
        return [hit(r) for r in registry.query(statement, values)]

    sql = f"SELECT paper_id,kind,page,label,{projection} FROM "
    predicate = " AND ".join(where)
    args = (*params, limit, offset)
    # Mixed short AND queries such as "AI 肝癌" can start at the Han
    # posting list. Keep the final LIKE predicates for every original term.
    pair_filter = None
    if not long_terms and not han_query:
        pair_filter = search_aux.ascii_filter(registry, terms, any_term)
        if not any_term:
            han_query = search_aux.expression([t for t in terms if search_aux.han_only([t])], False)
    if han_query and search_aux.ready(registry, singles=any(len(t) == 1 for t in terms)):
        try:
            # When both indexes apply, visit a page's body only after its
            # Han posting and ASCII bitmap have both admitted the row.
            join, test, bits = "", "", []
            if pair_filter:
                join = "CROSS JOIN (SELECT rid,ascii_pairs FROM search_rows) masks ON masks.rid=search_han.rowid "
                test, bits = pair_filter
                test += " AND "
            return collect(
                sql + "search_han " + join + "CROSS JOIN search_index ON search_index.rowid=search_han.rowid "
                "WHERE search_han MATCH ? AND " + test + predicate
                + " ORDER BY search_han.rowid LIMIT ? OFFSET ?", (han_query, *bits, *args))
        except sqlite3.OperationalError:  # an older snapshot may have been restored mid-request
            pass
    if pair_filter:
        condition, values = pair_filter
        try:
            return collect(
                sql + "(SELECT rid,ascii_pairs FROM search_rows) AS masks "
                "CROSS JOIN search_index ON search_index.rowid=masks.rid WHERE " + condition
                + " AND " + predicate + " ORDER BY masks.rid LIMIT ? OFFSET ?", (*values, *args))
        except sqlite3.OperationalError:  # schema changed during a restore
            pass
    if long_terms and not mixed_or:
        # Only long phrases take part in BM25. Short Han tokens and ASCII
        # pairs can restrict the Rust stream. Verify every original LIKE.
        short = tuple(dict.fromkeys(t for t in terms if len(t) < 3)) if short_terms else ()
        checks = ["body LIKE ?"] * (len(cparams) - 1) + where[1:]
        results = ranking.page(registry, long_terms, any_term, " AND ".join(checks),
                               params[1:], offset, limit, projection, hit, short=short,
                               scope_kind="paper" if paper_ids else "kind" if kinds else None)
        if results is not None:
            return results
        # Sorting complete translations in the temporary B-tree is expensive.
        # Apply every filter before paging, sort just rank + rowid, then fetch
        # the selected bodies. Repeat the tie-break outside the subquery.
        return collect(
            sql + "(SELECT rowid AS rid, rank AS score FROM search_index WHERE " + predicate
            + " ORDER BY rank,rowid LIMIT ? OFFSET ?) AS hits "
              "CROSS JOIN search_index ON search_index.rowid=hits.rid ORDER BY hits.score,hits.rid", args)
    return collect(sql + "search_index WHERE " + predicate + " ORDER BY rowid LIMIT ? OFFSET ?", args)


def grouped(registry: Registry, hits: list[dict], *, rank_terms: list[str] | None = None) -> list[dict]:
    """Group a page of matches. Legacy callers retain count and page order."""
    by: dict[int, list[dict]] = {}
    first = {}
    for i, h in enumerate(hits):
        first.setdefault(h["paper_id"], i)
        by.setdefault(h["paper_id"], []).append(h)
    out = []
    ids = list(by)
    papers = {}
    for start in range(0, len(ids), 500):
        batch = ids[start:start + 500]
        papers.update((p["id"], p) for p in registry.query(
            f"SELECT id,title,first_author,year,journal FROM papers WHERE id IN ({','.join('?' * len(batch))})", tuple(batch)))
    ids = [pid for pid in ids if pid in papers]
    if rank_terms:
        rows = [(papers[pid]["title"] or "", by[pid][0]["snippet"], first[pid], len(by[pid])) for pid in ids]
        ids = [ids[i] for i in relevance.order(rank_terms, rows)]
    else:
        ids.sort(key=lambda pid: -len(by[pid]))
    for pid in ids:
        hs = by[pid]
        if not rank_terms:
            hs.sort(key=lambda h: (list(KINDS).index(h["kind"]) if h["kind"] in KINDS else 9, h["page"] or 0))
        out.append({"paper": papers[pid], "hits": hs})
    return out
