"""Check every saved full-text translation for omissions, locally and for free.

Translations made before the extractor fix (docs/全文翻译漏译修复方案.md) may skip whole sections.
The same check as the 「核对漏译」 button runs over the library in the background; papers with
suspected gaps are listed under 待审核 with a 补译 button. A result is reused until the translation
file, the PDF or the checker changes.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading

from .registry import Registry, now_iso

log = logging.getLogger(__name__)
CHECKER = "coverage_v1"  # bump when translate.saved_translation_gaps changes meaningfully
SCHEMA = """
CREATE TABLE IF NOT EXISTS translation_audits (
    paper_id INTEGER PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
    signature TEXT NOT NULL, pages_json TEXT NOT NULL DEFAULT '[]', error TEXT NOT NULL DEFAULT '',
    checked_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_audits_flagged ON translation_audits(paper_id) WHERE pages_json!='[]';
"""
_RUN = threading.Lock()


def ensure_schema(registry: Registry) -> None:
    registry.ensure_schema(SCHEMA, {"translation_audits": {"dismissed_sig": "TEXT", "file_stamp": "TEXT"}})


def _signature(content: bytes, revision: str) -> str:
    return hashlib.sha256(content).hexdigest() + ":" + revision + ":" + CHECKER


def check_paper(pipeline, paper_id: int, force: bool = False) -> list[int] | None:
    """Pages that may be missing from this paper's translation; None when it has no translation."""
    from . import ocr, pdf_tasks, revision_cache, translate

    reg = pipeline.registry
    ensure_schema(reg)
    try:
        pdf, card = pipeline._paper_files(paper_id, before_card=True)  # noqa: SLF001
    except ValueError:
        return None
    path = card.with_suffix(".translation.json")
    if not path.exists() or not pdf.exists():
        reg.execute("DELETE FROM translation_audits WHERE paper_id=?", (paper_id,))
        return None
    revision = revision_cache.revision(reg, paper_id, pdf, force=force)
    stamp = revision_cache.fingerprint(path, passive=not force)
    key = f"{CHECKER}:{revision}:{stamp}" if stamp else None
    old = reg.one("SELECT * FROM translation_audits WHERE paper_id=?", (paper_id,))
    reuse = old and not force and old["error"] in ("", "revision")
    if reuse and key and old["file_stamp"] == key:
        return json.loads(old["pages_json"])
    content = path.read_bytes()
    sig = _signature(content, revision)
    if reuse and old["signature"] == sig:
        if key and revision_cache.fingerprint(path, passive=not force) == stamp:
            reg.execute("UPDATE translation_audits SET file_stamp=? WHERE paper_id=? AND signature=?",
                        (key, paper_id, sig))
        return json.loads(old["pages_json"])
    pages: list[int] = []
    error = ""
    try:
        saved = json.loads(content)
        if saved.get("revision") and saved["revision"] != revision:
            error = "revision"  # the PDF changed since translating; the reader already says so
        else:
            pages = pdf_tasks.run(translate.saved_translation_gaps, pdf, saved["paragraphs"],
                                  ocr.cache_for(pdf, pipeline.config.data_dir, revision=revision))
    except Exception as exc:  # noqa: BLE001 - one odd file must not stop the sweep
        error = f"{type(exc).__name__}: {exc}"[:300]
    if ((stamp and revision_cache.fingerprint(path, passive=not force) != stamp)
            or revision_cache.revision(reg, paper_id, pdf) != revision):
        raise OSError("translation or PDF changed during audit")
    reg.execute("INSERT INTO translation_audits(paper_id, signature, pages_json, error, checked_at, file_stamp) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT(paper_id) DO UPDATE SET signature=excluded.signature, "
                "pages_json=excluded.pages_json, error=excluded.error, checked_at=excluded.checked_at, "
                "file_stamp=excluded.file_stamp, dismissed_sig=CASE WHEN signature=excluded.signature "
                "THEN dismissed_sig ELSE NULL END", (paper_id, sig, json.dumps(pages), error, now_iso(), key))
    return pages


def audit_library(pipeline) -> int:
    """Background sweep at startup; returns how many translations have suspected gaps."""
    if not _RUN.acquire(blocking=False):
        return 0
    try:
        ensure_schema(pipeline.registry)
        reg = pipeline.registry
        flagged, cursor = 0, 0
        while not reg._closing:
            batch = reg.query("SELECT p.id,p.kb_path,a.paper_id AS audited FROM papers p "
                              "LEFT JOIN translation_audits a ON p.id=a.paper_id "
                              "WHERE p.id>? AND p.status='done' AND p.kb_path IS NOT NULL ORDER BY p.id LIMIT 256",
                              (cursor,))
            if not batch:
                break
            for r in batch:
                if reg._closing:
                    return flagged
                cursor = r["id"]
                try:
                    path = pipeline.config.knowledge_dir / r["kb_path"]
                    if not r["audited"] and not path.with_suffix(".translation.json").exists():
                        continue
                    pages = check_paper(pipeline, cursor)
                except Exception as exc:  # noqa: BLE001
                    log.info("translation audit skipped paper %s: %s", cursor, exc)
                    continue
                flagged += bool(pages)
        return flagged
    finally:
        _RUN.release()


def flagged(registry: Registry) -> list[dict]:
    """Translations with suspected gaps, for 待审核 (papers in the trash are left out)."""
    if not registry.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='translation_audits'"):
        return []
    ensure_schema(registry)
    rows = registry.query("SELECT a.paper_id, a.pages_json, a.checked_at, p.title, p.first_author, p.year "
                          "FROM translation_audits a JOIN papers p ON p.id=a.paper_id "
                          "WHERE a.pages_json != '[]' AND p.status='done' "
                          "AND (a.dismissed_sig IS NULL OR a.dismissed_sig != a.signature)")
    out = [{**dict(r), "pages": json.loads(r["pages_json"])} for r in rows]
    # fewest suspected pages first: those are the quickest to check or patch
    return sorted(out, key=lambda g: (len(g["pages"]), g["checked_at"]))


def dismiss(registry: Registry, paper_ids: list[int] | None = None) -> int:
    """Hide suspected gaps the user checked. They come back if the translation or PDF changes."""
    ensure_schema(registry)
    ids = [g["paper_id"] for g in flagged(registry)] if paper_ids is None else paper_ids
    n = 0
    for pid in ids:
        n += registry.execute("UPDATE translation_audits SET dismissed_sig=signature WHERE paper_id=? "
                              "AND pages_json != '[]'", (pid,)).rowcount
    return n


def flagged_count(registry: Registry) -> int:
    if not registry.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='translation_audits'"):
        return 0
    ensure_schema(registry)
    return registry.one("SELECT count(*) FROM translation_audits a JOIN papers p ON p.id=a.paper_id "
                        "WHERE a.pages_json!='[]' AND p.status='done' "
                        "AND (a.dismissed_sig IS NULL OR a.dismissed_sig!=a.signature)")[0]
