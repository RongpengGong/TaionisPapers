"""Selected-paper reading. Stream bounded batches and keep all locations PDF-specific."""
from __future__ import annotations

import json
import re
import sys
import threading
from collections import OrderedDict
from dataclasses import dataclass
from itertools import islice
from pathlib import Path

import pymupdf

from . import evidence, native_core, ocr, pdf_tasks, reader, relevance, search_aux, updates
from .search import _legacy_pages

MAX_PAPERS = 32
INDEX_BATCH = 64
PDF_BATCH = 12


class Changed(Exception):
    """The PDF, its OCR text or its library mapping changed during this operation."""


@dataclass(frozen=True)
class Paper:
    pid: int
    title: str
    path: Path | None
    key: str
    author: str
    year: str

    def summary(self):
        return {"id": self.pid, "title": self.title, "pdf": self.path is not None, "key": self.key,
                "author": self.author, "year": self.year}


def ids(values) -> list[int]:
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_PAPERS:
        raise ValueError
    if not all(type(v) in (str, int) and re.fullmatch(r"[1-9][0-9]{0,16}", str(v)) for v in values):
        raise ValueError
    return list(dict.fromkeys(int(v) for v in values))


def select(registry, values, pdf_file, reader_key) -> list[Paper]:
    papers = []
    for pid in ids(values):
        row = registry.get_paper(pid)
        if not row or row["status"] == "ignored":
            continue
        path = pdf_file(row)
        key = reader_key(path)
        papers.append(Paper(pid, row["title"] or "", path if key else None, key,
                            row["first_author"] or "", str(row["year"] or "")))
    return papers


def compare(registry, papers):
    """Do not infer conflicts from different questions or from unreviewed card prose."""
    results = []
    for paper in papers:
        row = registry.get_paper(paper.pid)
        if not row or row["status"] == "ignored":
            raise Changed
        card = evidence._card_context(row["card_json"])
        try:
            design = json.loads(row["card_json"] or "{}").get("design") or {}
            size = design.get("sample_size")
        except (ValueError, AttributeError):
            size = None
        card["size"] = str(size) if isinstance(size, (int, float, str)) else ""
        entries = registry.query(
            "SELECT e.id,e.page,e.quote,e.stance,e.revision,e.dimension,e.region_label,e.question_id,q.title "
            "FROM evidence_entries e JOIN evidence_questions q ON q.id=e.question_id "
            "WHERE q.status='active' AND e.paper_id=? ORDER BY e.id DESC", (paper.pid,))
        results.append({"id": paper.pid, "card": card, "entries": [dict(row) for row in entries]})
    sides = {}
    for item in results:
        for entry in item["entries"]:
            if entry["stance"] in ("supports", "opposes"):
                side = sides.setdefault(entry["question_id"], {"supports": set(), "opposes": set()})
                side[entry["stance"]].add(item["id"])
    conflicts = [qid for qid, side in sides.items() if side["supports"] and side["opposes"]
                 and len(side["supports"] | side["opposes"]) > 1]
    return {"papers": results, "conflicts": conflicts}


def _cluster(text, keys, width):
    hits = sorted((m.start(), i) for i, key in enumerate(keys)
                  for m in islice(re.finditer(re.escape(key), text), 6))
    counts = [0] * len(keys)
    start = distinct = 0
    best, span, first = 0, len(text), 0
    for pos, index in hits:
        distinct += counts[index] == 0
        counts[index] += 1
        while pos - hits[start][0] > width // 2 or counts[hits[start][1]] > 1:
            left = hits[start][1]
            counts[left] -= 1
            distinct -= counts[left] == 0
            start += 1
        distance = pos - hits[start][0]
        if distinct > best or (distinct == best and distance < span):
            best, span, first = distinct, distance, hits[start][0]
    return first, min(6, max(0, best - 1)) * 5


def _python_pages(terms, pages, require_all, width):
    keys = list(dict.fromkeys(t.strip().lower() for t in terms if t.strip()))
    phrase = " ".join(keys)
    out = []
    for index, text in enumerate(pages):
        if not text or (require_all and not keys):
            continue
        lower = text.lower()
        starts = [lower.find(t) for t in keys]
        if require_all and -1 in starts:
            continue
        score = sum(100 + min(6, lower.count(t)) for t, pos in zip(keys, starts) if pos >= 0)
        first = min((i for i in starts if i >= 0), default=0)
        if len(keys) > 1 and phrase in lower:
            first = lower.index(phrase)
            score += 35
        elif len(keys) > 1 and not require_all and score:
            first, bonus = _cluster(lower, keys, width)
            score += bonus
        if len(lower) != len(text):
            length = 0
            for i, c in enumerate(text):
                length += len(c.lower())
                if length > first:
                    first = i
                    break
        start = max(0, first - width // 3)
        out.append((index, score, text[start:start + width]))
    return out


def match(terms, pages, require_all, width):
    core = native_core.engine()
    fn = core.study_pages if core is not None else _python_pages
    return fn(terms, pages, require_all, width)


def _signature(cache):
    key = f"{ocr.CACHE_VERSION}:{cache.name}"
    try:
        return key + "|" + str(cache.stat().st_mtime_ns)
    except FileNotFoundError:
        return key


def _direct(path, cache, start):
    """Fallback for unindexed papers. Read cached OCR, never OCR an entire book on a query."""
    with pymupdf.open(path) as doc:
        if doc.needs_pass:
            raise ValueError
        end = min(start + PDF_BATCH, doc.page_count)
        return [(n, " ".join(ocr.page_text(doc[n], cache, False).split())) for n in range(start, end)], end, doc.page_count


# Keep a small, process-local fallback for papers not yet in the full-text index.
# Keys include both the PDF digest and OCR version. Do not copy indexed books.
_memory = OrderedDict()
_lock = threading.Lock()
_bytes = 0
_MEMORY_LIMIT = 24 * 1024 * 1024


def _cached_direct(path, cache, signature, start):
    global _bytes
    key = (cache, signature, start)
    with pdf_tasks.key_lock(("study", key)):
        with _lock:
            if key in _memory:
                _memory.move_to_end(key)
                return _memory[key][1]
        result = pdf_tasks.run(_direct, path, cache, start)
        size = 512 + sum(128 + sys.getsizeof(text) for _, text in result[0])
        if size <= _MEMORY_LIMIT and _signature(cache) == signature and evidence.document_revision(path) == cache.name:
            with _lock:
                _memory[key] = (size, result)
                _bytes += size
                while _bytes > _MEMORY_LIMIT:
                    _bytes -= _memory.popitem(last=False)[1][0]
        return result


def _index_key(registry, pid):
    row = registry.one(
        "SELECT s.signature, p.signature pages FROM search_state s "
        "LEFT JOIN search_pages p ON p.paper_id=s.paper_id WHERE s.paper_id=?", (pid,))
    return (row["pages"] if row["pages"] is not None else _legacy_pages(row["signature"])) if row else ""


def _texts(registry, paper, cache, signature):
    if (registry.one("SELECT 1 FROM sqlite_master WHERE name='search_pages'")
            and _index_key(registry, paper.pid) == signature and search_aux.ready(registry)):
        last = -1
        while True:
            rows = registry.query(
                "SELECT r.page, f.body FROM search_rows r JOIN search_index f ON f.rowid=r.rid "
                "WHERE r.paper_id=? AND r.kind='page' AND r.page>? ORDER BY r.page LIMIT ?",
                (paper.pid, last, INDEX_BATCH))
            if _index_key(registry, paper.pid) != signature:
                raise Changed
            if not rows:
                break
            yield [(row["page"], row["body"]) for row in rows]
            last = rows[-1]["page"]
            if len(rows) < INDEX_BATCH:
                break
        if last >= 0:
            return
    start = 0
    while True:
        batch, start, count = _cached_direct(paper.path, cache, signature, start)
        yield batch
        if start >= count:
            return


def _hit(page, text, score, quote):
    # Avoid displaying the tail of a cut English word at either edge.
    # Preserve the verbatim substring for the citation validator.
    before, after = not text.startswith(quote), not text.endswith(quote)
    if (before or after) and len(quote) >= 100:
        start = text.find(quote)
        end = start + len(quote)
        if before and text[start - 1].isalnum() and quote[0].isascii() and quote[0].isalnum():
            cut = quote.find(" ", 0, 24)
            if cut >= 0:
                quote = quote[cut + 1:]
        if after and text[end].isalnum() and quote[-1].isascii() and quote[-1].isalnum():
            cut = quote.rfind(" ", -24)
            if cut >= 0:
                quote = quote[:cut]
    return {"page": page, "score": score, "quote": quote.strip(), "before": before, "after": after}


def scan(registry, paper, terms, *, require_all=True, width=220):
    if not paper.path:
        raise FileNotFoundError
    rev = evidence.document_revision(paper.path)
    cache = ocr.cache_for(paper.path, registry.db_path.parent, revision=rev)
    signature = _signature(cache)
    for batch in _texts(registry, paper, cache, signature):
        if evidence.document_revision(paper.path) != rev or _signature(cache) != signature:
            raise Changed
        texts = [text for _, text in batch]
        hits = [_hit(batch[i][0], texts[i], score, quote)
                for i, score, quote in match(terms, texts, require_all, width)]
        yield rev, sum(bool(text) for text in texts), hits
    if evidence.document_revision(paper.path) != rev or _signature(cache) != signature:
        raise Changed


def search_terms(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 256:
        raise ValueError
    keys = relevance.terms(value)
    if not 1 <= len(keys) <= 16:
        raise ValueError
    return keys


def search(registry, papers, terms):
    for paper in papers:
        count = 0
        status = "ok" if paper.path else "missing"
        if paper.path:
            try:
                for revision, n, hits in scan(registry, paper, terms):
                    count += n
                    yield {"id": paper.pid, "revision": revision, "scanned": count, "hits": hits}
                if not count:
                    status = "empty"
            except Changed:
                status = "changed"
            except (OSError, ValueError, RuntimeError, pymupdf.FileDataError):
                status = "unreadable"
        yield {"id": paper.pid, "status": status, "scanned": count}
    yield {"done": True}


def locate(registry, paper, revision, page, quote, query=""):
    """Revalidate the selected file. Return display coordinates, never a guessed location."""
    if not paper.path or revision != evidence.document_revision(paper.path):
        raise Changed
    if type(page) is not int or not 0 <= page < 2**31 or not isinstance(quote, str) or not 1 <= len(quote) <= 2048:
        raise ValueError
    terms = search_terms(query) if query != "" else []
    root = registry.db_path.parent
    cache = ocr.cache_for(paper.path, root, revision=revision)
    layer = reader.page_layer_cached(paper.path, page, cache, root / "cache" / "layers")
    if evidence.document_revision(paper.path) != revision:
        raise Changed
    rects = []
    # Search opens on the first actual keyword, even for one Han character.
    # Quotations use their entire verbatim span, never a loose head/tail match.
    if terms:
        lower = quote.lower()
        for term in sorted((term for term in terms if term.lower() in lower),
                           key=lambda term: lower.index(term.lower())):
            hits = reader._ocr_hits(layer["words"], term, page, 1)
            if hits:
                rects = [hits[0]["rect"]]
                break
    if not rects:
        words = [[*w[:6], 0, 0] for w in layer["words"]]
        index = updates.prepare_words(words)
        if updates._norm(quote) in index[0]:
            rects = updates.match_quote(index, quote) or []
    return {"page": page, "revision": revision, "rects": rects, "source": layer["source"]}
