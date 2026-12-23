"""Processing pipeline: file -> dedupe -> DOI -> metadata -> LLM card."""

from __future__ import annotations

import fnmatch
import json
import logging
import re
import threading
import unicodedata
from pathlib import Path

from rapidfuzz import fuzz

from . import doi as doimod
from .config import Config
from .extract import PROMPT_VERSION, extract_paper
from .kb_writer import atomic_write, write_card
from .llm import BudgetExceeded, LLMClient, LLMError, LLMNotConfigured
from .metadata import MetadataClient, MetadataUnavailable
from . import ocr
from . import pdf_tasks
from .evidence import document_revision
from .pdf_extract import extract_for_llm, read_info
from . import classify as clf
from . import handbook as hbmod
from . import concepts as conceptmod
from . import consolidate as consmod
from . import kb_git, library, newfields
from . import taxonomy as taxmod
from .kb_fields import write_fields
from .registry import Registry
from .taxonomy import Taxonomy, TaxonomyError
from .translate import TranslationError, require_credentials, service_by_id, translation_options

log = logging.getLogger(__name__)

TEMP_SUFFIXES = (".crdownload", ".part", ".download", ".tmp", ".partial")
PREPRINT_RELATIONS = {"is-preprint-of": "preprint", "has-preprint": "published"}
VERSION_RELATIONS = ("is-version-of", "has-version", "is-identical-to")
MIN_TEXT_CHARS = 500
HOLD_DETAIL = "Waiting for bulk-import confirmation"
# Fallback per-paper token use when there is no history yet (measured on Nature papers)
DEFAULT_TOKENS = {"extract": (16000, 3000), "classify": (4000, 1200)}


def is_candidate_file(path: Path, config: Config) -> bool:
    """Exclusion rules: non-PDF, hidden, temp downloads, excluded dirs/patterns."""
    name = path.name
    if not name.lower().endswith(".pdf") or name.lower().endswith(TEMP_SUFFIXES):
        return False
    if name.startswith(".") or name.startswith("~$"):
        return False
    excluded_dirs = {d.lower() for d in config.exclude_dir_names}
    for inbox in config.inbox_dirs:
        try:
            rel_parts = path.resolve().relative_to(inbox).parts[:-1]
        except ValueError:
            continue
        if any(p.startswith(".") or p.lower() in excluded_dirs for p in rel_parts):
            return False
    low = name.lower()
    return not any(fnmatch.fnmatch(low, pat.lower()) for pat in config.exclude_patterns)


def _norm_text(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = re.sub(r"-\s*\n\s*", "", s)
    s = re.sub(r"[^\w\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def title_similarity(ref_title: str, pdf_title: str, first_page_text: str) -> float:
    """How well a registry title matches the PDF (0-100)."""
    a = _norm_text(ref_title)
    if not a:
        return 0.0
    score = fuzz.token_sort_ratio(a, _norm_text(pdf_title)) if pdf_title else 0.0
    if len(a) >= 25 and first_page_text:
        score = max(score, fuzz.partial_ratio(a, _norm_text(first_page_text[:4000])))
    elif len(a) >= 8 and first_page_text:
        # A short title ("Slit-Robo signaling") is too short for a partial match against the page,
        # but it stands on a line of its own near the top of page 1.
        for line in first_page_text[:3000].splitlines()[:40]:
            if _norm_text(line) == a:
                return 100.0
    return float(score)


class NeedsConfirm(ValueError):
    """A check on a PDF the user chose by hand failed. The user's choice wins: the message says what
    looks wrong, and the same request with ``force`` goes ahead (2026-12-14)."""

    def __init__(self, message: str, kind: str, other_id: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.other_id = other_id


class Pipeline:
    def __init__(
        self,
        config: Config,
        registry: Registry,
        metadata: MetadataClient | None = None,
        llm: LLMClient | None = None,
    ):
        self.config = config
        self.registry = registry
        self.metadata = metadata or MetadataClient(
            registry,
            contact_email=config.metadata.get("contact_email", ""),
            openalex_api_key=config.metadata.get("openalex_api_key", ""),
        )
        self.llm = llm or LLMClient(config, registry)
        self.threshold = float(config.metadata.get("title_match_threshold", 85))
        self._lock = threading.Lock()  # one file at a time
        self._card_locks = tuple(threading.Lock() for _ in range(64))
        self._llm_block_reported = False
        self.embedder = newfields.Embedder(config)
        # While True, new papers are registered (DOI, metadata) but not sent to
        # the LLM: used for bulk imports until the user confirms the estimate.
        self.hold = False
        self._jobs = None
        self._taxonomy: Taxonomy | None = None
        self._taxonomy_sig: tuple | None = None
        # Downloads from the new-literature page: path -> (candidate id, "trial" / "library")
        self.take_in_paths: dict[str, tuple[int, str]] = {}
        # PDFs dropped while the trial area was open: path -> "trial" (everything else joins the library)
        self.import_dest: dict[str, str] = {}
        # PDFs imported from the main window that belong to a paper in the trash: path -> paper id
        self.trash_hits: dict[str, int] = {}

    # ------------------------------------------------------------------ files
    def handle_path(self, path: str | Path) -> str:
        """Process one file. Returns a short outcome label (for logs/tests)."""
        p = Path(path).expanduser().resolve()
        with self._lock:
            try:
                try:
                    outcome = self._handle_path(p)
                finally:
                    self.import_dest.pop(str(p), None)
                if outcome in ("known", "duplicate_file", "duplicate_doi", "duplicate_title", "same_work") \
                        and library._is_within(p, self.config.imported_dir):
                    row = self.registry.one(
                        "SELECT f.paper_id FROM file_paths fp JOIN files f ON f.id=fp.file_id WHERE fp.path=?", (str(p),))
                    if row and row["paper_id"]:
                        self.place_pdfs(row["paper_id"])
                return outcome
            except MetadataUnavailable as exc:
                self.registry.log("warning", f"Metadata service unavailable, will retry later: {p.name} ({exc})")
                return "retry_later"
            except Exception as exc:  # noqa: BLE001 - the daemon must never die
                log.exception("Unexpected error on %s", p)
                self.registry.log("error", f"Unexpected error on {p.name}: {type(exc).__name__}: {exc}")
                return "error"

    def _handle_path(self, p: Path, *, register_only: bool = False) -> str:
        if not p.is_file() or not is_candidate_file(p, self.config):
            return "excluded"
        st = p.stat()
        known = self.registry.file_by_path_stat(str(p), st.st_size, st.st_mtime)
        if known is not None and known["paper_id"] is not None:
            if register_only:
                return "existing"
            return self._resume_if_pending(known["paper_id"]) or "known"

        sha = document_revision(p)
        row = self.registry.file_by_sha(sha)
        if row is not None and row["paper_id"] is not None:
            if register_only:
                return "existing"
            if (hit := self._trash_hit(row["paper_id"], p)) is not None:
                return hit
            new_path = row["path"] != str(p) and str(p) not in self.registry.paper_file_paths(row["paper_id"])
            self.registry.upsert_file(sha, str(p), st.st_size, st.st_mtime, row["paper_id"])
            if new_path:
                self.registry.log("info", f"Same file at a new path (no reprocessing): {p}", row["paper_id"])
                self._refresh_card(row["paper_id"])
            self._import_promote(row["paper_id"], p)
            return self._resume_if_pending(row["paper_id"]) or "duplicate_file"

        info = pdf_tasks.run(read_info, p, cache=ocr.cache_for(p, self.config.data_dir))
        if info.error:
            pid = self.registry.create_paper(title=p.stem, status="error", status_detail=f"Cannot read PDF: {info.error}")
            self.registry.upsert_file(sha, str(p), st.st_size, st.st_mtime, pid)
            self.registry.log("error", f"Cannot read PDF {p.name}: {info.error}", pid)
            return "error"
        if info.is_supplement:
            pid = self.registry.create_paper(
                title=info.title_guess or p.stem, status="skipped_supplement",
                status_detail=f"Looks like supplementary material ({info.supplement_reason})",
            )
            self.registry.upsert_file(sha, str(p), st.st_size, st.st_mtime, pid)
            self.registry.log("info", f"Skipped supplementary/non-article PDF: {p.name}", pid)
            return "skipped_supplement"

        candidates = doimod.rank_candidates(
            doimod.from_pdf_metadata(info.info, info.xmp),
            doimod.from_pages(info.first_pages),
            doimod.from_filename(p),
        )
        verified, meta, source = self._verify(candidates[:5], info.title_guess, info.first_pages_text)
        if verified is None and info.title_guess:
            verified, meta, source = self._search_by_title(info.title_guess, info.first_pages_text)

        if verified is None:
            if candidates:
                if not register_only and (matched := self._match_waiting(candidates, p, sha, st, info)) is not None:
                    return matched
                return self._doi_unverified(p, sha, st, info, candidates)
            return self._no_doi(p, sha, st, info, register_only=register_only)

        assert meta is not None
        existing = self.registry.paper_by_doi(verified) or (
            self.registry.paper_by_openalex(meta["openalex_id"]) if meta.get("openalex_id") else None
        )
        if existing is not None:
            if register_only:
                return "existing"
            if (hit := self._trash_hit(existing["id"], p)) is not None:
                return hit
            if existing["status"] == "awaiting_pdf":  # the PDF a taken-in paper was waiting for
                self._fill_awaiting(existing["id"], p, sha, st, verified, meta)
                self._import_promote(existing["id"], p)
                return self.process_paper(existing["id"])
            self._import_promote(existing["id"], p)
            if self._is_other_version(existing, verified):
                # e.g. the published DOI was already known from the preprint's "is-preprint-of" link
                return self._attach_version(existing, verified, meta, p, sha, st)
            kind = "preprint" if meta.get("type") == "posted-content" else "published"
            self.registry.add_doi(existing["id"], verified, kind)
            self.registry.upsert_file(sha, str(p), st.st_size, st.st_mtime, existing["id"])
            self.registry.log("info", f"Already in library ({verified}); new file recorded: {p.name}", existing["id"])
            self._refresh_card(existing["id"])
            return self._resume_if_pending(existing["id"]) or "duplicate_doi"

        related = self._find_related_work(meta)
        if related is not None:
            if register_only:
                return "existing"
            return self._attach_version(related, verified, meta, p, sha, st)

        pid = self.registry.create_paper(
            doi=verified, openalex_id=meta.get("openalex_id"), title=meta.get("title") or info.title_guess,
            year=meta.get("year"), journal=meta.get("journal"),
            first_author=_first_author(meta), authors_json=meta.get("authors", []),
            abstract=meta.get("abstract"), meta_json=meta, status="new",
            status_detail=f"DOI via {source}",
        )
        self.registry.add_doi(pid, verified, "preprint" if meta.get("type") == "posted-content" else "published")
        self.registry.upsert_file(sha, str(p), st.st_size, st.st_mtime, pid)
        self.registry.log("info", f"New paper: {meta.get('title', '')[:120]} ({verified}, via {source})", pid)
        self._maybe_trial(pid, p, verified)
        return "registered" if register_only else self.process_paper(pid)

    # ------------------------------------------------------------ DOI checks
    def _verify(self, candidates, pdf_title: str, first_text: str):
        transient: MetadataUnavailable | None = None
        for cand in candidates:
            try:
                meta = self.metadata.lookup(cand.doi)
            except MetadataUnavailable as exc:
                transient = exc
                continue
            if not meta:
                continue
            score = title_similarity(meta.get("title", ""), pdf_title, first_text)
            log.debug("candidate %s (%s): title score %.0f", cand.doi, cand.source, score)
            if score >= self.threshold:
                meta["doi"] = meta.get("doi") or cand.doi
                return meta["doi"], meta, cand.source
        if transient is not None:
            # We could not check every candidate; do not conclude "unverified".
            raise transient
        return None, None, None

    def _search_by_title(self, title: str, first_text: str):
        for hit in self.metadata.crossref_search(title):
            if not hit.get("doi"):
                continue
            if fuzz.token_sort_ratio(_norm_text(hit.get("title", "")), _norm_text(title)) >= max(self.threshold, 90):
                meta = self.metadata.lookup(hit["doi"]) or hit
                return hit["doi"], meta, "crossref_title_search"
        return None, None, None

    def _find_related_work(self, meta: dict):
        rels = meta.get("relations") or {}
        for rel in list(PREPRINT_RELATIONS) + list(VERSION_RELATIONS):
            for d in rels.get(rel, []):
                row = self.registry.paper_by_doi(d)
                if row is not None:
                    return row
        return None

    def _attach_version(self, paper, new_doi: str, meta: dict, p: Path, sha: str, st) -> str:
        is_preprint = meta.get("type") == "posted-content"
        kind = "preprint" if is_preprint else "published"
        pid = paper["id"]
        self.registry.add_doi(pid, new_doi, kind)
        self.registry.upsert_file(sha, str(p), st.st_size, st.st_mtime, pid)
        old_meta = json.loads(paper["meta_json"] or "{}")
        if not is_preprint and old_meta.get("type") == "posted-content":
            # Published version supersedes the preprint as the primary record.
            self.registry.update_paper(
                pid, doi=new_doi, title=meta.get("title"), year=meta.get("year"),
                journal=meta.get("journal"), meta_json=meta,
                openalex_id=meta.get("openalex_id") or paper["openalex_id"],
            )
        self.registry.log("info", f"Linked {kind} version {new_doi} to existing paper #{pid}", pid)
        self._new_version(pid, old_meta, meta, sha, kind, new_doi)
        self._refresh_card(pid)
        return self._resume_if_pending(pid) or "same_work"

    def _is_other_version(self, paper, doi: str) -> bool:
        """A PDF under another DOI of this work (preprint vs published) that is not a version yet."""
        from . import versions

        if not paper["doi"] or doimod.normalize(paper["doi"]) == doimod.normalize(doi):
            return False
        versions.ensure_schema(self.registry)
        if self.registry.one("SELECT 1 FROM pdf_versions WHERE paper_id=? AND lower(doi)=lower(?)", (paper["id"], doi)):
            return False
        return self.registry.one("SELECT 1 FROM files WHERE paper_id=?", (paper["id"],)) is not None

    def replace_pdf(self, paper_id: int, src: Path, *, force: bool = False) -> dict:
        """The user's own PDF becomes the version shown for this paper (CLAUDE.md §16.3).

        The old PDF stays in the folder as another version, so excerpts and highlights keep opening
        on the page they were taken from; passages are looked up in the new file and changes are
        put to the user, as when a published version arrives by import."""
        from . import versions

        row = self.registry.get_paper(paper_id)
        if row is not None and row["status"] == "awaiting_pdf":  # no PDF yet: replacing = adding it
            self.attach_pdf(paper_id, src, force=force)
            return {"attached": True, "file_id": None, "kind": "", "doi": row["doi"], "to_check": 0}
        with self._lock:
            row = self.registry.get_paper(paper_id)
            if row is None or not row["kb_path"] or row["kb_path"].count("/") < 2:
                raise ValueError("这篇论文还在处理中，请等它处理完再换 PDF。")
            sha = document_revision(src)
            known = self.registry.file_by_sha(sha)
            moved_from = None
            if known is not None and known["paper_id"] not in (None, paper_id):
                other = self.registry.get_paper(known["paper_id"])
                if not force:
                    raise NeedsConfirm(
                        f"这个 PDF 现在是另一篇论文《{(other['title'] if other else '')[:80]}》的文件。"
                        "移到这篇以后，那一篇就不再有这个 PDF。", "move", known["paper_id"])
                moved_from = known["paper_id"]
            versions.ensure_schema(self.registry)
            pref = versions.preferred(self.config.knowledge_dir, self.registry, paper_id)
            first = self.registry.one("SELECT id FROM files WHERE paper_id=? ORDER BY id LIMIT 1", (paper_id,))
            old_fid = pref[1] if pref else (int(first["id"]) if first else None)
            if known is not None and known["id"] == old_fid:
                raise ValueError("这就是现在显示的 PDF。")
            info = pdf_tasks.run(read_info, src, cache=ocr.cache_for(src, self.config.data_dir))
            if info.error:
                raise ValueError("无法读取这个 PDF，请检查文件是否损坏或加密。")
            candidates = doimod.rank_candidates(doimod.from_pdf_metadata(info.info, info.xmp),
                                                doimod.from_pages(info.first_pages), doimod.from_filename(src))
            try:
                verified, meta, _src = self._verify(candidates[:5], info.title_guess, info.first_pages_text)
            except MetadataUnavailable:
                verified, meta = None, None
            own = {doimod.normalize(r["doi"]) for r in self.registry.query(
                "SELECT doi FROM paper_dois WHERE paper_id=?", (paper_id,))} | ({doimod.normalize(row["doi"])} if row["doi"] else set())
            if verified and doimod.normalize(verified) not in own:
                related = self._find_related_work(meta or {})
                if related is None or related["id"] != paper_id:
                    if not force:
                        raise NeedsConfirm(
                            f"这个 PDF 的 DOI 是 {verified}，和这篇论文的 DOI 不一样。"
                            "如果它是另一篇论文，请改用「导入 PDF」。", "doi")
                    verified, meta = None, None  # the user says it is this paper: keep the paper's own DOI
            old_meta = json.loads(row["meta_json"] or "{}")
            old_kind_row = self.registry.one("SELECT kind, doi FROM pdf_versions WHERE file_id=?", (old_fid,)) if old_fid else None
            old_kind = old_kind_row["kind"] if old_kind_row else ("preprint" if old_meta.get("type") == "posted-content" else "published")
            kind = ("preprint" if meta.get("type") == "posted-content" else "published") if meta else "published"
            if kind == "preprint" and old_kind == "published" and not force:
                raise NeedsConfirm("这个 PDF 是预印本，而现在显示的是正式发表版。替换后默认显示预印本，"
                                   "正式版仍保留为另一个版本。", "preprint")
            new_doi = verified or (row["doi"] if kind == old_kind or old_meta.get("type") != "posted-content" else None)

            # file the PDF: a managed copy in the imported folder, moved into the paper's folder below
            have_copy = known is not None and any(Path(r["path"]).exists() for r in self.registry.query(
                "SELECT path FROM file_paths WHERE file_id=?", (known["id"],)))
            if not have_copy:
                from .library import clone_copy

                self.config.imported_dir.mkdir(parents=True, exist_ok=True)
                dest = self.config.imported_dir / f"{sha[:16]}.pdf"
                if not dest.exists():
                    clone_copy(src, dest)
                st = dest.stat()
                fid = self.registry.upsert_file(sha, str(dest), st.st_size, st.st_mtime, paper_id)
            else:
                fid = int(known["id"])
                self.registry.execute("UPDATE files SET paper_id=? WHERE id=?", (paper_id, fid))
            if verified:
                self.registry.add_doi(paper_id, verified, kind)
            if old_fid is not None:
                versions.register(self.registry, paper_id, old_fid, old_kind,
                                  old_kind_row["doi"] if old_kind_row else row["doi"])
            self.registry.execute("DELETE FROM pdf_versions WHERE file_id=?", (fid,))
            versions.register(self.registry, paper_id, fid, kind, new_doi)
            versions.pick(self.registry, paper_id, fid)  # the user's choice is shown by default
            if moved_from is not None:
                self._after_pdf_moved_away(moved_from, paper_id)
            if meta and kind == "published" and old_meta.get("type") == "posted-content":
                self.registry.update_paper(
                    paper_id, doi=verified, title=meta.get("title"), year=meta.get("year"),
                    journal=meta.get("journal"), meta_json=meta,
                    openalex_id=meta.get("openalex_id") or row["openalex_id"])
            self.place_pdfs(paper_id)
            stats: dict = {}
            if old_fid is not None:
                try:
                    stats = versions.compare(self.config.knowledge_dir, self.registry, paper_id, old_fid, fid,
                                             old_meta.get("abstract") or "",
                                             (meta or old_meta).get("abstract") or "")
                except Exception as exc:  # noqa: BLE001 - replacing must not fail over the comparison
                    self.registry.log("warning", f"Could not compare the PDFs of paper #{paper_id}: {exc}", paper_id)
            self.registry.log("info", f"PDF replaced by the user ({kind}{', ' + verified if verified else ''}): {src.name}", paper_id)
            self._refresh_card(paper_id)
        self.reindex(paper_id)
        return {"file_id": fid, "kind": kind, "doi": new_doi,
                "to_check": stats.get("changed", 0) + stats.get("missing", 0)}

    def _fill_awaiting(self, paper_id: int, p: Path, sha: str, st, doi: str | None, meta: dict | None) -> None:
        """A paper waiting for its PDF gets one: record the file and queue it like a new paper.
        What was known without the PDF (translations of title and abstract, PMID) is kept."""
        row = self.registry.get_paper(paper_id)
        old = json.loads(row["meta_json"] or "{}")
        fields: dict = {"status": "new", "status_detail": None}
        if meta:
            merged = {**old, **{k: v for k, v in meta.items() if v not in (None, "", [])}}
            fields.update(meta_json=merged, title=meta.get("title") or row["title"], year=meta.get("year") or row["year"],
                          journal=meta.get("journal") or row["journal"],
                          first_author=_first_author(meta) or row["first_author"],
                          abstract=meta.get("abstract") or row["abstract"],
                          openalex_id=meta.get("openalex_id") or row["openalex_id"])
            if meta.get("authors"):
                fields["authors_json"] = meta["authors"]
        if doi and not row["doi"]:
            fields["doi"] = doi
        if doi:
            self.registry.add_doi(paper_id, doi, "preprint" if (meta or {}).get("type") == "posted-content" else "published")
        self.registry.upsert_file(sha, str(p), st.st_size, st.st_mtime, paper_id)
        self.registry.update_paper(paper_id, **fields)
        self.registry.log("info", f"PDF added for a paper that was waiting for it: {p.name}", paper_id)

    def attach_pdf(self, paper_id: int, src: Path, *, force: bool = False) -> None:
        """The user picks the PDF for a paper that is waiting for one (no free copy was found).
        Checks it is this paper (a DOI on the PDF must be one of the paper's) and files a managed copy;
        ``process_attached`` then writes the card. Raises ValueError with a message for the user."""
        from .library import clone_copy

        with self._lock:
            row = self.registry.get_paper(paper_id)
            if row is None:
                raise ValueError("找不到这篇论文")
            if row["status"] != "awaiting_pdf":
                raise ValueError("这篇论文已经有 PDF 了；要换成别的 PDF，请在阅读器里右键「用另一个 PDF 替换」。")
            sha = document_revision(src)
            known = self.registry.file_by_sha(sha)
            moved_from = None
            if known is not None and known["paper_id"] not in (None, paper_id):
                other = self.registry.get_paper(known["paper_id"])
                if not force:
                    raise NeedsConfirm(
                        f"这个 PDF 现在是另一篇论文《{(other['title'] if other else '')[:80]}》的文件。"
                        "移到这篇以后，那一篇就不再有这个 PDF。", "move", known["paper_id"])
                moved_from = known["paper_id"]
            info = pdf_tasks.run(read_info, src, cache=ocr.cache_for(src, self.config.data_dir))
            if info.error:
                raise ValueError("无法读取这个 PDF，请检查文件是否损坏或加密。")
            if info.is_supplement and not force:
                raise NeedsConfirm("这个 PDF 看起来是补充材料，不是论文正文。", "supplement")
            candidates = doimod.rank_candidates(doimod.from_pdf_metadata(info.info, info.xmp),
                                                doimod.from_pages(info.first_pages), doimod.from_filename(src))
            try:
                verified, meta, _src = self._verify(candidates[:5], info.title_guess, info.first_pages_text)
            except MetadataUnavailable:
                verified, meta = None, None
            own = {doimod.normalize(r["doi"]) for r in self.registry.query(
                "SELECT doi FROM paper_dois WHERE paper_id=?", (paper_id,))} | ({doimod.normalize(row["doi"])} if row["doi"] else set())
            if verified and own and doimod.normalize(verified) not in own:
                related = self._find_related_work(meta or {})
                if related is None or related["id"] != paper_id:
                    if not force:
                        raise NeedsConfirm(f"这个 PDF 的 DOI 是 {verified}，和这篇论文的 DOI 不一样。", "doi")
                    verified, meta = None, None  # the user says it is this paper
            if verified and not own:  # a paper known only by PMID or title: the PDF's DOI must not be another paper's
                other = self.registry.paper_by_doi(verified)
                if other is not None and other["id"] != paper_id:
                    if not force:
                        raise NeedsConfirm(f"这个 PDF 的 DOI 属于库里另一篇论文《{(other['title'] or '')[:80]}》。",
                                           "doi", other["id"])
                    verified, meta = None, None
            if not verified and not force and row["title"] and info.title_guess and \
                    title_similarity(row["title"], info.title_guess, info.first_pages_text) < 60:
                raise NeedsConfirm("这个 PDF 的题目和这篇论文对不上，可能选错了文件。", "title")
            if moved_from is not None:
                self.registry.execute("UPDATE files SET paper_id=? WHERE id=?", (paper_id, known["id"]))
                self._after_pdf_moved_away(moved_from, paper_id)
            self.config.imported_dir.mkdir(parents=True, exist_ok=True)
            dest = self.config.imported_dir / f"{sha[:16]}.pdf"
            if not dest.exists():
                clone_copy(src, dest)
            self._fill_awaiting(paper_id, dest, sha, dest.stat(), verified, meta)

    def _after_pdf_moved_away(self, other_id: int, to_id: int) -> None:
        """The user moved a PDF from ``other_id`` to ``to_id``. A stray record that an earlier import of this
        PDF created (DOI to confirm, error, no card) is folded into ``to_id``; a paper with a card that has no
        PDF left waits for one."""
        other = self.registry.get_paper(other_id)
        if other is None or self.registry.one("SELECT 1 FROM files WHERE paper_id=?", (other_id,)):
            if other is not None:
                self._refresh_card(other_id)
            return
        if not other["card_json"] and other["status"] in ("doi_unverified", "error", "skipped_supplement", "new"):
            self.registry.merge_duplicate_paper(other_id, to_id)
            self.registry.log("info", f"Record #{other_id} (made by an earlier import of this PDF) merged into this paper",
                              to_id)
            return
        self.registry.update_paper(other_id, status="awaiting_pdf", status_detail=f"PDF moved to paper #{to_id}")
        self.registry.log("info", f"Its PDF was moved to paper #{to_id} by the user", other_id)

    def process_attached(self, paper_id: int) -> str:
        with self._lock:
            return self._resume_if_pending(paper_id) or "known"

    def _new_version(self, pid: int, old_meta: dict, meta: dict, sha: str, kind: str, doi: str) -> None:
        """Keep the other version's PDF next to the first one and check the user's excerpts against it."""
        from . import versions

        f = self.registry.one("SELECT id FROM files WHERE sha256=?", (sha,))
        if f is None or not self.registry.one("SELECT 1 FROM files WHERE paper_id=? AND id != ?", (pid, f["id"])):
            return
        try:
            self.place_pdfs(pid)
            stats = versions.on_new_version(self.config.knowledge_dir, self.registry, pid, old_meta, meta,
                                            int(f["id"]), kind, doi)
        except Exception as exc:  # noqa: BLE001 - linking the versions must not fail the import
            self.registry.log("warning", f"Could not compare the versions of paper #{pid}: {exc}", pid)
            return
        changed = stats.get("changed", 0) + stats.get("missing", 0)
        if stats:
            self.registry.log("warning" if changed or "abstract" in stats else "info",
                              f"New {kind} version of paper #{pid}: {stats.get('same', 0) + stats.get('moved', 0)} "
                              f"excerpt(s) unchanged, {changed} to check" + (", abstract changed" if "abstract" in stats else ""), pid)

    def _trash_hit(self, paper_id: int, p: Path) -> str | None:
        """A PDF the user imported from the main window belongs to a deleted paper.

        Inbox folders stay silent (a deleted paper is never imported again, CLAUDE.md §15.7), but a PDF
        the user dropped in by hand is not swallowed: the managed copy is removed (the paper's own PDF is
        in the trash with it) and the import result offers to restore the paper."""
        row = self.registry.get_paper(paper_id)
        if row is None or row["status"] != "ignored" or not library._is_within(p, self.config.imported_dir):
            return None
        if not row["trash_path"]:
            # The trash was emptied, so there is nothing to restore: the user's own import wins and the
            # paper is processed again with this PDF.
            from . import trial

            self.registry.update_paper(paper_id, status="new", kb_path=None, deleted_status=None,
                                       status_detail="Imported again by the user after the trash was emptied",
                                       **({"trial": 0} if trial.dest_of(self, p) == "library" else {}))
            self.registry.log("info", f"Imported again after the trash was emptied: {p.name}", paper_id)
            return None
        self.registry.execute("DELETE FROM file_paths WHERE path=?", (str(p),))
        p.unlink(missing_ok=True)
        self.trash_hits[str(p)] = paper_id
        if len(self.trash_hits) > 200:
            self.trash_hits.pop(next(iter(self.trash_hits)))
        self.registry.log("warning", f"This PDF belongs to a deleted paper (in the trash); restore it to use it: {p.name}",
                          paper_id)
        return "in_trash"

    def _import_promote(self, paper_id: int, p: Path) -> None:
        """A PDF imported from the main window for a paper in the trial area brings it into the library."""
        from . import trial

        row = self.registry.get_paper(paper_id)
        if row is None or not row["trial"] or row["status"] == "ignored" or trial.dest_of(self, p) == "trial":
            return
        if row["status"] == "done":
            trial.keep(self, paper_id)  # classification waits for this import (same lock)
        else:
            trial.promote_on_import(self, paper_id, p)  # classified when its card is written

    def _match_waiting(self, candidates, p: Path, sha: str, st, info) -> str | None:
        """The DOI printed on the PDF is that of a paper waiting for its PDF: this is the PDF it waits for,
        even when the title check failed (a header line taken for the title, a very short title).
        A DOI guessed only from the file name is not enough."""
        for cand in candidates[:5]:
            if cand.source == "filename":
                continue
            row = self.registry.paper_by_doi(cand.doi)
            if row is None:
                continue
            if (hit := self._trash_hit(row["id"], p)) is not None:
                return hit
            if row["status"] != "awaiting_pdf":
                return None
            self._fill_awaiting(row["id"], p, sha, st, cand.doi, None)
            self.registry.log("info", f"Matched by the DOI printed on the PDF ({cand.doi}): {p.name}", row["id"])
            self._import_promote(row["id"], p)
            return self.process_paper(row["id"])
        return None

    def _doi_unverified(self, p: Path, sha: str, st, info, candidates) -> str:
        best = candidates[0]
        pid = self.registry.create_paper(
            doi_candidate=best.doi, title=info.title_guess or p.stem, status="doi_unverified",
            status_detail=f"Candidate DOI {best.doi} ({best.source}) did not match the PDF title",
        )
        self.registry.upsert_file(sha, str(p), st.st_size, st.st_mtime, pid)
        self._maybe_trial(pid, p, None)
        self.registry.log("warning", f"DOI not verified for {p.name}; candidate {best.doi} needs review", pid)
        return "doi_unverified"

    def _no_doi(self, p: Path, sha: str, st, info, *, register_only: bool = False) -> str:
        title = info.title_guess or p.stem
        if info.title_guess:
            for row in self.registry.papers_without_doi():
                if fuzz.token_sort_ratio(_norm_text(row["title"]), _norm_text(title)) >= 95:
                    if register_only:
                        return "existing"
                    if (hit := self._trash_hit(row["id"], p)) is not None:
                        return hit
                    self._import_promote(row["id"], p)
                    self.registry.upsert_file(sha, str(p), st.st_size, st.st_mtime, row["id"])
                    self.registry.log("info", f"No-DOI duplicate of paper #{row['id']} by title: {p.name}", row["id"])
                    self._refresh_card(row["id"])
                    return self._resume_if_pending(row["id"]) or "duplicate_title"
        meta = {"title": title, "authors": [], "year": None, "journal": "", "doi": None}
        pid = self.registry.create_paper(title=title, meta_json=meta, status="new", status_detail="No DOI found")
        self._maybe_trial(pid, p, None)
        self.registry.upsert_file(sha, str(p), st.st_size, st.st_mtime, pid)
        self.registry.log("info", f"New paper without DOI: {title[:120]}", pid)
        return "registered" if register_only else self.process_paper(pid)

    # ------------------------------------------------------------- LLM step
    def _resume_if_pending(self, paper_id: int) -> str | None:
        row = self.registry.get_paper(paper_id)
        if row is not None and row["status"] == "awaiting_pdf" and \
                self.registry.one("SELECT 1 FROM files WHERE paper_id=?", (paper_id,)):
            self.registry.update_paper(paper_id, status="new", status_detail=None)  # its PDF arrived another way
            row = self.registry.get_paper(paper_id)
        if row is not None and row["status"] in ("new", "extracting"):
            outcome = self.process_paper(paper_id)
            return None if outcome == "held" else outcome
        return None

    def process_paper(self, paper_id: int, force: bool = False, *, source_pdf: Path | None = None) -> str:
        row = self.registry.get_paper(paper_id)
        if row is None:
            return "missing"
        if row["status"] == "done" and not force:
            return "known"
        if self.hold and not force:
            if row["status_detail"] != HOLD_DETAIL:
                self.registry.update_paper(paper_id, status="new", status_detail=HOLD_DETAIL)
            return "held"
        meta = json.loads(row["meta_json"] or "{}")
        meta.setdefault("title", row["title"])
        meta["doi"] = row["doi"]
        path = source_pdf or next((x for x in self.registry.paper_file_paths(paper_id) if Path(x).exists()), None)
        if path is None:
            self.registry.update_paper(paper_id, status="error", status_detail="No readable file on disk")
            return "error"
        original_revision = document_revision(source_pdf) if source_pdf is not None else None
        try:
            self.llm.check_budget()
            self.llm._get_client()
        except (LLMNotConfigured, BudgetExceeded) as exc:
            if row["status_detail"] != str(exc):
                self.registry.update_paper(paper_id, status="new", status_detail=str(exc))
                # Scanned papers can be searched locally before a model is configured.
                if ocr.cache_for(path, self.config.data_dir).exists():
                    self.reindex(paper_id)
            if not self._llm_block_reported:
                self.registry.log("warning", str(exc))
                self._llm_block_reported = True
            return "waiting_llm"

        self.registry.update_paper(paper_id, status="extracting", status_detail=None)
        try:
            text = pdf_tasks.run(extract_for_llm, path, int(self.config.llm.get("max_input_chars", 60000)),
                                 cache=ocr.cache_for(path, self.config.data_dir))
        except Exception as exc:  # noqa: BLE001
            self.registry.update_paper(paper_id, status="error", status_detail=f"Text extraction failed: {exc}")
            self.registry.log("error", f"Text extraction failed for paper #{paper_id}: {exc}", paper_id)
            return "error"
        if len(text.strip()) < MIN_TEXT_CHARS:
            msg = ("未提取到足够的正文。可在阅读器中识别扫描页后重新处理。"
                   if ocr.available() else "正文文字不足。扫描 PDF 可在 Mac 上使用本机文字识别。")
            self.registry.update_paper(paper_id, status="error", status_detail=msg)
            self.registry.log("error", f"{msg}: paper #{paper_id}", paper_id)
            return "error"

        try:
            result = extract_paper(self.llm, self.config, meta, text, paper_id)
        except (LLMNotConfigured, BudgetExceeded) as exc:
            self.registry.update_paper(paper_id, status="new", status_detail=str(exc))
            self.registry.log("warning", str(exc), paper_id)
            return "waiting_llm"
        except LLMError as exc:
            raw_dir = self.config.logs_dir / "llm_raw"
            raw_dir.mkdir(parents=True, exist_ok=True)
            (raw_dir / f"paper_{paper_id}.txt").write_text(exc.raw, "utf-8")
            self.registry.update_paper(paper_id, status="error", status_detail=str(exc))
            self.registry.log("error", f"LLM extraction failed for paper #{paper_id}: {exc} (raw output saved in logs/llm_raw)", paper_id)
            return "error"
        except Exception as exc:  # noqa: BLE001 - network/auth/rate-limit from the SDK
            transient = _is_transient_llm_error(exc)
            self.registry.update_paper(
                paper_id, status="new" if transient else "error",
                status_detail=f"LLM call failed: {type(exc).__name__}: {exc}",
            )
            self.registry.log("warning" if transient else "error",
                              f"LLM call failed for paper #{paper_id}: {type(exc).__name__}: {exc}", paper_id)
            return "retry_later" if transient else "error"

        if original_revision is not None:
            current_pdf = self.pdf_for(paper_id)
            if current_pdf is None or document_revision(current_pdf) != original_revision:
                self.registry.update_paper(paper_id, status="new", status_detail="PDF changed during extraction")
                return "retry_later"
        self.registry.update_paper(
            paper_id, card_json=result.data, prompt_version=PROMPT_VERSION, model=result.model,
            status="done", status_detail=None, card_language=self.config.content_language,
        )
        try:
            self._refresh_card(paper_id)
        except OSError as exc:  # e.g. file locked on Windows; rewritten on the next refresh
            self.registry.log("warning", f"Card for paper #{paper_id} could not be written yet: {exc}", paper_id)
        self.registry.log(
            "info",
            f"Card written for paper #{paper_id} ({result.prompt_tokens}+{result.completion_tokens} tokens, ${result.cost_usd:.4f})",
            paper_id,
        )
        in_trial = bool(self.registry.get_paper(paper_id)["trial"])
        if not in_trial:  # trial papers are classified when the user keeps them
            self.classify_paper(paper_id)
        self.place_pdfs(paper_id)
        try:
            from . import zotero

            zotero.apply_pending_notes(self.registry, self.config.knowledge_dir, paper_id)
        except Exception:  # noqa: BLE001
            log.exception("applying Zotero notes failed")
        self.reindex(paper_id)
        if not in_trial:
            self._match_gaps(paper_id)
            try:  # the researcher's automatic rules (CLAUDE.md §21), each run an undoable sheet
                from .assistant import batches as ai_batches
                from .assistant import cmd_change, cmd_costly, cmd_open, cmd_read  # noqa: F401

                ai_batches.on_new_paper(self, paper_id)
            except Exception:  # noqa: BLE001
                log.exception("automatic rules failed")
        threading.Thread(target=self._fetch_citations, args=(paper_id,), daemon=True).start()
        try:
            if source_pdf is None:
                self._auto_jobs(paper_id)
        except Exception as exc:  # noqa: BLE001
            self.registry.log("warning", f"Automatic translation/skill not started: {exc}", paper_id)
        self.kb_commit(f"Add paper {row['doi'] or (row['title'] or '')[:60]}")
        return "processed"

    def _refresh_card(self, paper_id: int) -> None:
        # Acquire before reading metadata. A slower star/group refresh must
        # never publish an older snapshot over a subsequent title correction.
        with self._card_locks[int(paper_id) % len(self._card_locks)]:
            self._write_current_card(paper_id)

    def _write_current_card(self, paper_id: int) -> None:
        row = self.registry.get_paper(paper_id)
        # a deleted paper's folder is in the trash: writing its card again would block restoring it
        if row is None or not row["card_json"] or row["status"] == "ignored":
            return
        meta = json.loads(row["meta_json"] or "{}")
        meta["doi"] = row["doi"]
        meta.setdefault("title", row["title"])
        fallback = self._fallback_id(paper_id)
        rel = write_card(
            self.config.knowledge_dir, meta, json.loads(row["card_json"]),
            self.registry.paper_file_paths(paper_id),
            [dict(r) for r in self.registry.paper_dois(paper_id)],
            self.config.content_language, fallback, existing_rel_path=row["kb_path"],
            fields=[dict(r) for r in self.registry.paper_field_rows(paper_id)],
            collections=[self.registry.collection_path(c["id"]) for c in self.registry.paper_collections(paper_id)],
            reading={"read_status": row["read_status"], "starred": row["starred"],
                     "tags": json.loads(row["tags_json"] or "[]")},
            override=row["card_override"] if "card_override" in row.keys() else None,
        )
        if rel != row["kb_path"]:
            self.registry.update_paper(paper_id, kb_path=rel)

    def _maybe_trial(self, paper_id: int, path: Path, doi: str | None) -> None:
        from . import trial

        try:
            if trial.wants(self, path, doi, paper_id):
                trial.mark(self.registry, paper_id)
        except Exception:  # noqa: BLE001 - never lose a new paper over the trial flag
            log.exception("trial check failed for paper %s", paper_id)

    def _fallback_id(self, paper_id: int) -> str:
        row = self.registry.one("SELECT sha256 FROM files WHERE paper_id=? ORDER BY id LIMIT 1", (paper_id,))
        return row["sha256"][:10] if row else f"id{paper_id}"

    def process_pending(self) -> dict[str, int]:
        """Retry papers waiting for the LLM (no key yet, budget, network),
        then classify finished papers that were never classified."""
        self._llm_block_reported = False
        counts: dict[str, int] = {}
        for row in list(self.registry.iter_papers_by_status(("new", "extracting"))):
            with self._lock:
                outcome = self.process_paper(row["id"])
            counts[outcome] = counts.get(outcome, 0) + 1
            if outcome in ("waiting_llm", "retry_later"):
                return counts  # no point trying the rest
        for k, v in self.classify_papers(mode="unclassified").items():
            counts[f"classify:{k}"] = v
        return counts

    def pending_count(self) -> int:
        row = self.registry.one("SELECT count(*) AS n FROM papers WHERE status IN ('new','extracting')")
        return int(row["n"]) if row else 0

    def estimate(self, n_papers: int | None = None) -> dict:
        """Rough LLM cost for processing ``n_papers`` new papers (off-peak and peak)."""
        from .config import PEAK_SCHEDULES
        from .llm import compute_cost

        n = self.pending_count() if n_papers is None else n_papers
        tin = tout = 0
        for purpose, (din, dout) in DEFAULT_TOKENS.items():
            row = self.registry.one(
                "SELECT count(*) AS c, avg(prompt_tokens) AS i, avg(completion_tokens) AS o "
                "FROM llm_calls WHERE purpose=? AND ok=1", (purpose,))
            if row and row["c"] >= 3:
                din, dout = int(row["i"]), int(row["o"])
            tin += din
            tout += dout
        eff = self.config.effective_llm()
        off = compute_cost(dict(eff, peak_schedule="none"), tin, tout) * n
        peak = off * (2 if PEAK_SCHEDULES.get(eff.get("peak_schedule", "none")) else 1)
        priced = any(float(eff.get(k) or 0) > 0 for k in ("price_input_per_1m", "price_output_per_1m"))
        return {"papers": n, "tokens_in": tin * n, "tokens_out": tout * n,
                "cost_offpeak": off, "cost_peak": peak, "priced": priced,
                "budget": float(self.config.llm.get("monthly_budget_usd") or 0),
                "spent": self.registry.month_cost()}

    # ------------------------------------------------------- classification
    def taxonomy(self) -> Taxonomy:
        """Current taxonomy; reloaded when the config or the YAML file changes."""
        from .taxonomy import resolve_path

        spec = str(self.config.raw.get("taxonomy_file") or "default")
        path = resolve_path(spec, self.config.data_dir)
        mtime = path.stat().st_mtime if path is not None and path.exists() else None
        sig = (spec, mtime)
        if self._taxonomy is None or sig != self._taxonomy_sig:
            from .library_edits import effective_taxonomy
            taxonomy = effective_taxonomy(self.registry, self.config.load_taxonomy())
            self.registry.sync_fields(taxonomy)
            self._taxonomy, self._taxonomy_sig = taxonomy, sig
        return self._taxonomy

    def stale_classification_count(self) -> int:
        try:
            key = clf.classify_key(self.taxonomy())
        except TaxonomyError:
            return 0
        row = self.registry.one(
            "SELECT count(*) AS n FROM papers WHERE status='done' AND classify_key IS NOT NULL AND classify_key != ?",
            (key,),
        )
        return int(row["n"]) if row else 0

    def classify_paper(self, paper_id: int) -> str:
        row = self.registry.get_paper(paper_id)
        if row is None or row["status"] != "done" or row["trial"]:
            return "skipped"
        try:
            tax = self.taxonomy()
        except TaxonomyError as exc:
            self.registry.log("error", f"Taxonomy invalid, classification skipped: {exc}")
            return "error"
        before = {r["slug"] for r in self.registry.paper_field_rows(paper_id, include_rejected=True)}
        paper, meta, card = clf.paper_inputs(row)
        try:
            pending = self.registry.pending_fields("open")
            result = clf.classify(self.llm, self.config, tax, paper, meta, card, paper_id, pending)
        except (LLMNotConfigured, BudgetExceeded) as exc:
            if not self._llm_block_reported:
                self.registry.log("warning", str(exc))
                self._llm_block_reported = True
            return "waiting_llm"
        except LLMError as exc:
            self.registry.log("error", f"Classification failed for paper #{paper_id}: {exc}", paper_id)
            return "error"
        except Exception as exc:  # noqa: BLE001
            transient = _is_transient_llm_error(exc)
            self.registry.log("warning" if transient else "error",
                              f"Classification call failed for paper #{paper_id}: {type(exc).__name__}: {exc}", paper_id)
            return "retry_later" if transient else "error"
        summary = clf.apply(self.registry, self.config, tax, paper_id, result.data)
        prop_notes = newfields.record_proposals(self.registry, self.config, tax, paper_id,
                                                result.data.get("proposed_new", []), self.embedder)
        if prop_notes:
            clf.recompute_review_flag(self.registry, paper_id)
            summary["needs_review"] = bool(self.registry.get_paper(paper_id)["needs_review"])
        self.refresh_pending()
        after = {r["slug"] for r in self.registry.paper_field_rows(paper_id, include_rejected=True)}
        self._refresh_card(paper_id)
        self.refresh_concepts()
        self.refresh_fields(before | after)
        self.consolidate_due({r["slug"] for r in self.registry.paper_field_rows(paper_id) if r["status"] == "accepted"})
        msg = f"Classified paper #{paper_id}: {', '.join(summary['accepted']) or '-'}"
        if summary["suggested"]:
            msg += f"; needs review: {', '.join(summary['suggested'])}"
        if prop_notes:
            msg += "; proposals: " + "; ".join(prop_notes)
        self.registry.log("warning" if summary["needs_review"] else "info", msg, paper_id)
        return "classified"

    def classify_papers(self, mode: str = "unclassified", paper_ids: list[int] | None = None) -> dict[str, int]:
        """mode: unclassified | stale (taxonomy/prompt changed) | all."""
        try:
            key = clf.classify_key(self.taxonomy())
        except TaxonomyError as exc:
            self.registry.log("error", f"Taxonomy invalid: {exc}")
            return {"error": 1}
        if paper_ids:
            rows = [r for r in (self.registry.get_paper(i) for i in paper_ids) if r]
        elif mode == "all":
            rows = self.registry.list_papers(status="done", limit=10**6)
        elif mode == "stale":
            rows = self.registry.query(
                "SELECT * FROM papers WHERE status='done' AND trial=0 AND (classify_key IS NULL OR classify_key != ?)", (key,))
        else:
            rows = self.registry.query("SELECT * FROM papers WHERE status='done' AND trial=0 AND classify_key IS NULL")
        counts: dict[str, int] = {}
        for row in rows:
            with self._lock:
                outcome = self.classify_paper(row["id"])
            counts[outcome] = counts.get(outcome, 0) + 1
            if outcome in ("waiting_llm", "retry_later"):
                break
        return counts

    @property
    def new_field_threshold(self) -> int:
        return max(1, int(self.config.raw.get("new_field_threshold", 3)))

    def migrate_legacy_proposals(self) -> int:
        """Route proposals stored before pending clusters existed (no LLM call)."""
        rows = self.registry.query(
            "SELECT * FROM field_proposals WHERE status='open' AND pending_id IS NULL AND outcome IS NULL")
        if not rows:
            return 0
        tax = self.taxonomy()
        by_paper: dict[int, list[dict]] = {}
        for r in rows:
            by_paper.setdefault(r["paper_id"], []).append(
                {k: r[k] or "" for k in ("axis", "name_zh", "name_en", "description", "reason")})
        for pid, props in by_paper.items():
            newfields.record_proposals(self.registry, self.config, tax, pid, props, self.embedder)
            clf.recompute_review_flag(self.registry, pid)
        self.refresh_pending()
        return len(rows)

    def refresh_pending(self) -> None:
        newfields.write_pending_pages(self.config.knowledge_dir, self.registry, self.new_field_threshold)
        newfields.notify_ready(self.registry, self.new_field_threshold)

    def refresh_fields(self, slugs: set[str] | None = None) -> None:
        try:
            tax = self.taxonomy()
        except TaxonomyError:
            tax = None
        write_fields(self.config.knowledge_dir, self.registry, tax, self.config.output_language, slugs,
                     int(self.config.raw.get("consolidate_every", 10)))

    # ------------------------------------------------------ new fields (stage 3)
    def _edit_taxonomy(self, edit) -> None:
        """Apply ``edit(text) -> new_text`` to the user's taxonomy file
        (a built-in preset is copied to data_dir/taxonomy.yaml first)."""
        spec = str(self.config.raw.get("taxonomy_file") or "default")
        path, switched = taxmod.editable_path(spec, self.config.data_dir)
        new = edit(path.read_text("utf-8").replace("\r\n", "\n"))
        atomic_write(path, new)
        if switched:
            self.config.raw["taxonomy_file"] = "taxonomy.yaml"
            if self.config.path:
                try:
                    self.config.save()
                except OSError:
                    self.config.raw["taxonomy_file"] = spec
                    raise
        self._taxonomy = None  # force reload + field sync
        self.taxonomy()

    def _assign_pending_papers(self, pending_id: int, slug: str) -> list[int]:
        field = self.registry.field_by_slug(slug)
        ids = []
        for p in self.registry.pending_papers(pending_id):
            self.registry.set_paper_field(p["id"], field["id"], confidence=1.0, is_primary=0, status="accepted",
                                          source="user", note="", reason=p["reason"] or "")
            clf.recompute_review_flag(self.registry, p["id"])
            ids.append(p["id"])
        self.registry.execute("UPDATE field_proposals SET status='closed', outcome=? WHERE pending_id=?",
                              (f"field:{slug}", pending_id))
        return ids

    def establish_pending(self, pending_id: int, slug: str | None = None, name_zh: str | None = None,
                          name_en: str | None = None, description: str | None = None,
                          axis: str | None = None) -> str:
        """User confirmed a proposed field: add it to the taxonomy, attach its papers."""
        with self._lock:
            row = self.registry.pending_by_id(pending_id)
            if row is None or row["status"] != "open":
                raise ValueError("这项提议已处理，请刷新待审核页。")
            # Until the paper links and files finish, the open row retains the target of
            # this review. A retry can safely reuse the category it already wrote.
            reserved = row["merged_into"]
            slug = (slug or reserved or row["slug"]).strip()
            categories = self.taxonomy().by_slug
            if reserved and reserved in categories and slug != reserved:
                raise ValueError("该学科已写入分类表，请使用已保存的标识继续完成建立。")
            if not taxmod.SLUG_RE.match(slug):
                raise ValueError("标识只能包含小写字母、数字和连接各段的短横线。")
            if slug in categories and slug != reserved:
                raise ValueError("此标识已存在，可修改标识或将提议合并到现有学科。")
            if self.registry.one("SELECT 1 FROM pending_fields WHERE status='open' AND merged_into=? AND id!=?",
                                 (slug, pending_id)):
                raise ValueError("另一项提议已占用此标识，请修改后重试。")
            cat = {
                "slug": slug, "axis": axis if axis in ("method", "topic") else row["axis"],
                "name_zh": (name_zh or row["name_zh"] or row["name_en"]).strip(),
                "name_en": (name_en or row["name_en"] or row["name_zh"]).strip(),
                "description": (description or row["description"] or row["name_en"]).strip(),
                "synonyms": json.loads(row["synonyms_json"] or "[]"),
            }

            def apply_category(text):
                if reserved == slug and slug in taxmod.parse_text(text).by_slug:
                    return text
                return taxmod.add_category_text(text, cat)

            if slug not in categories:
                self.registry.update_pending(pending_id, merged_into=slug, name_zh=cat["name_zh"],
                                             name_en=cat["name_en"], axis=cat["axis"], description=cat["description"])
                self._edit_taxonomy(apply_category)
            ids = self._assign_pending_papers(pending_id, slug)
            for pid in ids:
                self._refresh_card(pid)
            self.refresh_fields({slug})
            self.registry.update_pending(pending_id, status="established", merged_into=slug)
            try:
                self.refresh_pending()
            except OSError as exc:
                # The classification and hub are committed. The next refresh rebuilds this mirror.
                self.registry.log("warning", f"Could not refresh pending-field files: {exc}")
        self.registry.log("info", f"New field established: {cat['name_zh']} ({slug}) with {len(ids)} papers")
        self.kb_commit(f"Establish field {slug}")
        return slug

    def merge_pending(self, pending_id: int, target_slug: str) -> None:
        with self._lock:
            row = self.registry.pending_by_id(pending_id)
            if row is None or row["status"] != "open":
                raise ValueError("这项提议已处理，请刷新待审核页。")
            if row["merged_into"] and row["merged_into"] in self.taxonomy().by_slug:
                raise ValueError("该学科已写入分类表，请使用已保存的标识继续完成建立。")
            if target_slug not in self.taxonomy().by_slug:
                raise ValueError(f"unknown field {target_slug}")
            names = [n for n in [row["name_en"], row["name_zh"], *json.loads(row["synonyms_json"] or "[]")] if n]
            self._edit_taxonomy(lambda text: taxmod.add_synonyms_text(text, target_slug, names))
            ids = self._assign_pending_papers(pending_id, target_slug)
            self.registry.update_pending(pending_id, status="merged", merged_into=target_slug)
            for pid in ids:
                self._refresh_card(pid)
            self.refresh_fields({target_slug})
            self.refresh_pending()
        self.registry.log("info", f"Proposed field '{row['name_zh'] or row['name_en']}' merged into {target_slug} "
                                  f"({len(ids)} papers; names added as synonyms)")
        self.kb_commit(f"Merge proposed field {row['slug']} into {target_slug}")

    def reject_pending(self, pending_id: int) -> None:
        with self._lock:
            row = self.registry.pending_by_id(pending_id)
            if row is None or row["status"] != "open":
                raise ValueError("这项提议已处理，请刷新待审核页。")
            if row["merged_into"] and row["merged_into"] in self.taxonomy().by_slug:
                raise ValueError("该学科已写入分类表，请使用已保存的标识继续完成建立。")
            self.registry.update_pending(pending_id, status="rejected")
            self.registry.execute("UPDATE field_proposals SET status='closed', outcome='rejected' WHERE pending_id=?",
                                  (pending_id,))
            self.refresh_pending()
        self.registry.log("info", f"Proposed field '{row['name_zh'] or row['name_en']}' rejected; "
                                  "similar proposals will be ignored")
        self.kb_commit(f"Reject proposed field {row['slug']}")

    # ------------------------------------------------- translation & skills
    @property
    def jobs(self):
        if self._jobs is None:
            from .jobs import JobRunner
            from . import mobile_work

            from . import recard

            self._jobs = JobRunner(self.registry, {"translate": self._job_translate, "skill": self._job_skill,
                                                   "recard": lambda j, _: recard.run_job(self, j),
                                                   # after the user corrected the metadata: same language, new card
                                                   "recard_meta": lambda j, _: recard.run_job(self, j, force=True),
                                                   "zotero": self._job_zotero, "update": self._job_update,
                                                   "mobile_import": lambda j, _: mobile_work.import_pdf(self, j),
                                                   "mobile_card": lambda j, _: mobile_work.make_card(self, j)})
        return self._jobs

    def _paper_files(self, paper_id: int, *, before_card: bool = False) -> tuple[Path, Path]:
        row = self.registry.get_paper(paper_id)
        allowed = ("done", "new", "extracting", "error") if before_card else ("done",)
        if row is None or row["status"] not in allowed or not row["kb_path"] or row["kb_path"].count("/") < 2:
            raise ValueError("the paper needs a finished card first")
        card = self.config.knowledge_dir / row["kb_path"]
        pdf = self.pdf_for(paper_id) or library.pdf_path(self.config.knowledge_dir, row["kb_path"])
        if not pdf.exists():
            pdf = next((Path(f) for f in self.registry.paper_file_paths(paper_id) if Path(f).exists()), None)
        if pdf is None:
            raise ValueError("no PDF file found for this paper")
        return pdf, card

    def _job_translate(self, job: dict, progress):
        from . import translate
        from .jobs import NeedsReview

        pdf, card = self._paper_files(job["paper_id"], before_card=True)
        try:
            tax = self.taxonomy()
        except TaxonomyError:
            tax = None
        out = translate.translate_paper(self.config, self.registry, self.llm, job["paper_id"], pdf, card, tax,
                                        job["arg"] or None, progress, job=job,
                                        current_pdf=lambda: self._paper_files(job["paper_id"], before_card=True)[0])
        self.registry.log("info", f"Translation written: {out.with_suffix('.md').name}", job["paper_id"])
        self.reindex(job["paper_id"])
        self.kb_commit(f"Translate paper #{job['paper_id']}")
        try:  # the library-wide omission list follows the new translation
            from . import translation_audit

            translation_audit.check_paper(self, job["paper_id"])
        except Exception as exc:  # noqa: BLE001
            log.info("translation audit after job skipped: %s", exc)
        pages = json.loads(out.read_text(encoding="utf-8")).get("review_pages")
        return NeedsReview(translate.page_ranges(pages)) if pages else out.name

    def _job_skill(self, job: dict, progress) -> str:
        from . import skills_runtime as sr

        sk = sr.require_skill(self.config, job["arg"])
        pdf, card = self._paper_files(job["paper_id"])
        progress(0, 1)
        out = sr.run(sk, self.config, self.registry, self.llm, job["paper_id"], pdf, card)
        progress(1, 1)
        self.registry.log("info", f"Skill '{sk.label}' written: {out.name}", job["paper_id"])
        self.reindex(job["paper_id"])
        self.kb_commit(f"Skill {sk.id} for paper #{job['paper_id']}")
        return out.name

    def _job_zotero(self, job: dict, progress) -> str:
        from . import zotero

        opts = json.loads(job["arg"] or "{}")
        r = zotero.run_import(self, Path(opts.get("dir") or zotero.default_dir()), opts.get("collections", True),
                              opts.get("tags", True), opts.get("notes", True), progress)
        return json.dumps(r)

    def submit_translation(self, paper_id: int, service_id: str = "", *, revision: str | None = None,
                           reuse: bool = False) -> int:
        """``reuse`` = 补译: keep the earlier translation of unchanged paragraphs, translate only the rest."""
        service = service_by_id(self.config, service_id)
        require_credentials(service)
        pdf, _ = self._paper_files(paper_id, before_card=True)
        options = translation_options(self.config, service, pdf)
        if reuse:
            options["reuse_previous"] = True
        if revision is not None and revision != options["revision"]:
            raise ValueError("PDF revision changed")
        return self.jobs.submit("translate", paper_id, service["id"], options=options)

    def _job_update(self, job: dict, progress) -> str:
        from . import updates

        pdf, _ = self._paper_files(job["paper_id"])
        progress(0, 1)
        res = updates.generate(self.config, self.registry, self.llm, job["paper_id"], pdf, int(job["arg"]))
        progress(1, 1)
        self.registry.log("info", f"Update card ({res['outcome']}) for question #{job['arg']}", job["paper_id"])
        return updates.OUTCOMES[res["outcome"]]

    def submit_update(self, paper_id: int, question_id: int) -> int:
        self._paper_files(paper_id)
        if not self.registry.one("SELECT 1 FROM evidence_questions WHERE id=? AND status='active'", (question_id,)):
            raise ValueError("这个研究问题不存在或还没有确认")
        return self.jobs.submit("update", paper_id, str(question_id))

    def _match_gaps(self, paper_id: int) -> None:
        """Free reminder: does this new paper touch an open evidence gap? (full-text index only)"""
        from . import gaps

        try:
            found = gaps.match_paper(self.registry, paper_id)
        except Exception:  # noqa: BLE001 - a reminder must never break processing
            log.exception("gap matching failed for paper %s", paper_id)
            return
        if found:
            self.registry.log("info", f"Paper #{paper_id} may answer {len(found)} open evidence gap(s)", paper_id)

    def gap_terms(self, question: str, gap: str) -> list[str]:
        from . import gaps

        return gaps.model_terms(self.llm, question, gap)

    def submit_skill(self, paper_id: int, skill_id: str) -> int:
        from . import skills_runtime as sr

        self._paper_files(paper_id)
        sr.require_skill(self.config, skill_id)
        return self.jobs.submit("skill", paper_id, skill_id)

    def _auto_jobs(self, paper_id: int) -> None:
        tr = self.config.raw.get("translation") or {}
        if tr.get("auto_new_papers") and (tr.get("privacy_ack") or tr.get("default") != "bilibili"):
            try:
                self.submit_translation(paper_id)
            except TranslationError as exc:
                self.registry.log("warning", f"Automatic translation skipped: {exc}", paper_id)
        sk = self.config.raw.get("skills") or {}
        if sk.get("auto_new_papers"):
            from . import skills_runtime as sr

            sid = sr.default_skill_id(self.config, sr.discover(self.config))
            if sid:
                self.submit_skill(paper_id, sid)

    # --------------------------------------------------------- full-text search
    def pdf_for(self, paper_id: int) -> Path | None:
        from .query import pdf_for

        return pdf_for(self.config.knowledge_dir, self.registry, paper_id)

    def reindex(self, paper_id: int, force: bool = False) -> bool:
        """Full-text index + data-resource extraction (both skip unchanged papers)."""
        with pdf_tasks.key_lock(("reindex", self.registry.db_path, paper_id)):
            return self._reindex(paper_id, force)

    def _reindex(self, paper_id: int, force: bool) -> bool:
        from . import figures, resources, revision_cache, search

        reg = self.registry
        try:
            pdf = self.pdf_for(paper_id)
            revision = revision_cache.revision(reg, paper_id, pdf, force=force) if pdf is not None else None
            changed = search.index_paper(self.config.knowledge_dir, reg, paper_id, pdf, force, revision=revision)
        except revision_cache.OfflineFile:
            return False  # a passive scan should not make a cloud provider download the file
        except Exception:  # noqa: BLE001 - search must never break processing
            log.exception("indexing paper %s failed", paper_id)
            return False
        if pdf is None:
            return changed
        try:
            figures.sync(reg, paper_id, pdf, revision=revision)
        except Exception:  # noqa: BLE001
            log.exception("figure detection failed for paper %s", paper_id)
        try:
            resources.ensure_schema(reg)
            old = reg.one("SELECT revision FROM resource_revisions WHERE paper_id=?", (paper_id,))
            # A missing marker may be a valid old library. Only start work on
            # change, but retry a failed extraction on the next passive pass.
            if force or (changed if not old else old["revision"] != revision):
                if not old:
                    reg.execute("INSERT OR IGNORE INTO resource_revisions(paper_id,revision) VALUES (?, '')",
                                (paper_id,))
                items = pdf_tasks.run(resources.extract_pdf, pdf)
                if document_revision(pdf) != revision:
                    raise OSError("PDF changed during resource extraction")
                resources.store(reg, paper_id, items, revision=revision)
        except Exception:  # noqa: BLE001
            log.exception("resource extraction failed for paper %s", paper_id)
        return changed

    def _fetch_citations(self, paper_id: int) -> None:
        from . import citations

        try:
            citations.fetch_paper(self.registry, self.metadata, paper_id)
        except Exception as exc:  # noqa: BLE001 - optional enrichment
            log.info("citations for paper %s not fetched: %s", paper_id, exc)

    def background_maintenance(self) -> None:
        """Startup: search index, then citation data older than 30 days."""
        from . import citations, mobile_work

        self.jobs.recover()
        try:
            from .squad import squad_runner

            squad_runner(self).recover()
        except Exception as exc:  # noqa: BLE001 - squads must not block startup
            log.warning("squad recovery failed: %s", exc)
        mobile_work.reap_uploads(self)
        self.reindex_all()
        try:  # free, local: list older translations that may have skipped text (待审核)
            from . import translation_audit

            translation_audit.audit_library(self)
        except Exception as exc:  # noqa: BLE001
            log.info("translation audit skipped: %s", exc)
        try:
            citations.fetch_missing(self.registry, self.metadata)
        except Exception as exc:  # noqa: BLE001
            log.info("citation refresh skipped: %s", exc)

    def reindex_all(self, force: bool = False) -> int:
        from . import search

        search.backfill(self.registry, force=force)
        n, cursor = 0, 0
        # Page by ID so startup never materializes a large library in Python.
        end = self.registry.one("SELECT max(id) FROM papers")[0] or 0
        while cursor < end and not self.registry._closing:
            # Metadata-only references have no full text to collect. Still revisit
            # a paper whose last file or annotation disappeared to remove stale hits.
            batch = self.registry.query(
                "SELECT p.id, (p.kb_path IS NOT NULL OR EXISTS(SELECT 1 FROM files WHERE paper_id=p.id) "
                "OR EXISTS(SELECT 1 FROM annotations WHERE paper_id=p.id) "
                "OR EXISTS(SELECT 1 FROM search_rows WHERE paper_id=p.id)) AS needed "
                "FROM papers p WHERE p.id>? AND p.id<=? AND p.status!='ignored' ORDER BY p.id LIMIT 256",
                (cursor, end))
            if not batch:
                break
            for row in batch:
                if self.registry._closing:
                    return n
                cursor = row["id"]
                if row["needed"]:
                    n += self.reindex(cursor, force)
        return n

    def place_pdfs(self, paper_id: int) -> None:
        """Put the paper's PDF(s) into its folder, then refresh the card's pdf link."""
        try:
            notes = library.place_pdfs(self.config.knowledge_dir, self.config.imported_dir, self.registry, paper_id)
        except Exception as exc:  # noqa: BLE001 - never lose the card over a copy problem
            self.registry.log("warning", f"Could not file the PDF of paper #{paper_id}: {exc}", paper_id)
            return
        if notes:
            self._refresh_card(paper_id)

    def migrate_library(self) -> int:
        """One-time move from flat cards to one folder per paper (idempotent)."""
        n = library.migrate_flat_layout(self.config.knowledge_dir, self.registry, self.config.output_language)
        if n:
            for row in self.registry.query("SELECT id FROM papers WHERE kb_path IS NOT NULL"):
                self._refresh_card(row["id"])
                self.place_pdfs(row["id"])
            try:
                self.refresh_concepts()
                self.refresh_fields()
            except Exception:  # noqa: BLE001
                log.exception("refresh after migration failed")
            self.registry.log("info", f"Library reorganised: {n} papers now have their own folder")
        return n

    def refresh_concepts(self) -> None:
        conceptmod.write_all(self.config.knowledge_dir, self.registry, self.config.output_language,
                             int(self.config.raw.get("concept_min_papers", 2)))

    def consolidate_field(self, slug: str) -> None:
        """LLM rewrite of a hub's overview/progress/disputes (cited, versioned)."""
        self.taxonomy()
        consmod.run(self.llm, self.config, self.registry, slug)
        self.refresh_fields({slug})
        self.registry.log("info", f"Field '{slug}' consolidated")
        self.kb_commit(f"Consolidate field {slug}")

    def consolidate_due(self, slugs: set[str] | None = None) -> list[str]:
        every = max(1, int(self.config.raw.get("consolidate_every", 10)))
        done = []
        for f in self.registry.active_fields():
            if slugs is not None and f["slug"] not in slugs:
                continue
            if consmod.due(self.registry, f["id"], every):
                try:
                    self.consolidate_field(f["slug"])
                    done.append(f["slug"])
                except (LLMNotConfigured, BudgetExceeded) as exc:
                    self.registry.log("warning", f"Consolidation of '{f['slug']}' postponed: {exc}")
                    break
                except Exception as exc:  # noqa: BLE001
                    self.registry.log("error", f"Consolidation of '{f['slug']}' failed: {type(exc).__name__}: {exc}")
        return done

    def generate_handbook(self, slug: str) -> str:
        self.taxonomy()
        try:
            rel = hbmod.generate(self.llm, self.config, self.registry, slug)
        except (LLMNotConfigured, BudgetExceeded, LLMError, ValueError) as exc:
            self.registry.log("error", f"Handbook for '{slug}' not generated: {exc}")
            raise
        except Exception as exc:  # noqa: BLE001
            self.registry.log("error", f"Handbook for '{slug}' failed: {type(exc).__name__}: {exc}")
            raise
        self.refresh_fields({slug})
        self.registry.log("info", f"Handbook written: knowledge/{rel}")
        self.kb_commit(f"Handbook for {slug}")
        return rel

    def kb_commit(self, message: str) -> None:
        if self.config.raw.get("knowledge_git"):
            kb_git.commit(self.config.knowledge_dir, message)

    def set_label(self, paper_id: int, slug: str, action: str) -> None:
        """User decision on a label: accept / reject / add (source='user' sticks)."""
        self.taxonomy()
        field = self.registry.field_by_slug(slug)
        if field is None or self.registry.get_paper(paper_id) is None:
            raise ValueError(f"unknown paper or field: {paper_id}, {slug}")
        status = {"accept": "accepted", "add": "accepted", "reject": "rejected"}[action]
        with self._lock:
            self.registry.set_paper_field(paper_id, field["id"], status=status, source="user",
                                          **({"confidence": 1.0} if action == "add" else {}))
            clf.recompute_review_flag(self.registry, paper_id)
            self._refresh_card(paper_id)
            self.refresh_fields({slug})
        self.registry.log("info", f"User {action}ed label '{slug}' for paper #{paper_id}", paper_id)

    def resolve_unverified(self, paper_id: int, doi: str | None) -> str:
        """Review action for doi_unverified papers: use a DOI the user typed,
        or treat the paper as having no DOI. Then process it normally."""
        row = self.registry.get_paper(paper_id)
        if row is None or row["status"] != "doi_unverified":
            return "skipped"
        with self._lock:
            if doi:
                d = doimod.normalize(doi)
                if not d:
                    raise ValueError("not a valid DOI")
                existing = self.registry.paper_by_doi(d)
                if existing is not None and existing["id"] == paper_id:
                    existing = None  # the user already typed this DOI into the paper's own record
                if existing is not None:
                    if existing["status"] == "ignored":
                        raise ValueError("这个 DOI 对应的论文在回收站里。请先在论文列表「已删除」中恢复它，再把 PDF 拖进来。")
                    from_main = not row["trial"]
                    self.registry.merge_duplicate_paper(paper_id, existing["id"])
                    self.registry.log("info", f"User-confirmed DOI {d} is already in the library; files merged", existing["id"])
                    if existing["trial"] and from_main:  # imported from the main window: it joins the library
                        if existing["status"] == "done":
                            from . import trial

                            trial.keep(self, existing["id"])
                        else:
                            self.registry.update_paper(existing["id"], trial=0)
                    self._refresh_card(existing["id"])
                    # a paper that was waiting for its PDF now has it: write its card
                    return self._resume_if_pending(existing["id"]) or "duplicate_doi"
                meta = self.metadata.lookup(d)
                if not meta:
                    raise ValueError(f"DOI {d} was not found in Crossref/OpenAlex")
                self.registry.update_paper(
                    paper_id, doi=d, doi_candidate=None, openalex_id=meta.get("openalex_id"),
                    title=meta.get("title") or row["title"], year=meta.get("year"), journal=meta.get("journal"),
                    first_author=_first_author(meta), authors_json=meta.get("authors", []),
                    abstract=meta.get("abstract"), meta_json=meta, status="new", status_detail="DOI confirmed by user",
                )
                self.registry.add_doi(paper_id, d, "preprint" if meta.get("type") == "posted-content" else "published")
            else:
                meta = {"title": row["title"], "authors": [], "year": None, "journal": "", "doi": None}
                self.registry.update_paper(paper_id, doi_candidate=None, meta_json=meta, status="new",
                                           status_detail="No DOI (confirmed by user)")
            self.registry.log("info", f"Review: paper #{paper_id} {'DOI ' + doimod.normalize(doi) if doi else 'marked as no-DOI'}", paper_id)
            return self.process_paper(paper_id)


def _first_author(meta: dict) -> str | None:
    authors = meta.get("authors") or []
    return (authors[0].get("family") or authors[0].get("name")) if authors else None


def _is_transient_llm_error(exc: Exception) -> bool:
    from .llm import LLMHTTPError

    if isinstance(exc, LLMHTTPError):
        return exc.status_code in (0, 401, 402, 429) or exc.status_code >= 500
    try:
        import openai
    except ImportError:  # pragma: no cover
        return False
    if isinstance(exc, (openai.APIConnectionError, openai.RateLimitError, openai.APITimeoutError)):
        return True
    if isinstance(exc, openai.APIStatusError):
        # 401 = bad key, 402 = insufficient balance: wait for the user to fix it
        return exc.status_code >= 500 or exc.status_code in (401, 402)
    return False
