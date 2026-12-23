"""Translated titles and abstracts on the new-literature and research brief pages.

After each tracking run (and when the page finds untranslated candidates), the titles and abstracts of
candidates still waiting for a decision are translated in the background with the default translation
service (free bilibili Index-Translate unless the user chose another). Titles and abstracts are public
metadata, so no paper text leaves the computer. Results are stored on the candidate with a signature of
target language + source text, so a later abstract (or another target language) is translated again.
"""
from __future__ import annotations

import hashlib
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import i18n, tracking
from .registry import Registry

log = logging.getLogger(__name__)

_lock = threading.Lock()
WORKERS = 3
MAX_FAILURES = 4  # stop this round after this many failures in a row (service down)
ACTIVE = ("new", "later", "wanted")


def enabled(config) -> bool:
    return (config.raw.get("tracking") or {}).get("translate", True) is not False


def target(config) -> str | None:
    """Target language, or None when titles are already in it (English)."""
    lang = i18n.translation_target(config)
    return None if lang == "en" else lang


def signature(lang: str, title: str, abstract: str) -> str:
    return hashlib.sha1(f"{lang}\n{title}\n{abstract}".encode()).hexdigest()[:16]


def current(row, lang: str) -> bool:
    """Never pair an old translation with a revised abstract or another target language."""
    return row["tr_sig"] == signature(lang, row["title"], row["abstract"])


def complete(row) -> bool:
    return bool(row["title_tr"].strip() and (not row["abstract"].strip() or row["abstract_tr"].strip()))


def pending(registry: Registry, lang: str, limit: int = 300) -> list:
    tracking.ensure_schema(registry)
    rows = registry.query(
        f"SELECT id, title, abstract, tr_sig, title_tr, abstract_tr FROM track_candidates "
        f"WHERE status IN ({','.join('?' * len(ACTIVE))}) "
        "ORDER BY status='new' DESC, score DESC, id DESC LIMIT ?", (*ACTIVE, limit * 3))
    return [r for r in rows if not current(r, lang) or not complete(r)][:limit]


@dataclass
class _Queue:
    # Active only while a worker is alive. One queue per library, shared by both views.
    visible: dict[int, None] = field(default_factory=dict)
    bulk: bool = False


_queues: dict[Registry, _Queue] = {}


def running(registry: Registry | None = None) -> bool:
    with _lock:
        return bool(_queues) if registry is None else registry in _queues


def for_page(pipeline, items: list[dict], *, schedule=True) -> dict:
    """Show cached values now. Only the missing, visible articles need a request."""
    cfg = pipeline.config
    lang = target(cfg) if enabled(cfg) else None
    ids = []
    if lang:
        for item in items:
            item["display_sig"] = signature(lang, item["title"], item["abstract"])
            if item["display_sig"] != item["tr_sig"]:
                item["title_tr"] = item["abstract_tr"] = ""
            item["tr_pending"] = item["status"] in ACTIVE and not complete(item)
            if item["tr_pending"]:
                ids.append(item["id"])
    if ids and schedule:
        start(pipeline, ids)
    return dict(tr_lang=lang, tr_running=bool(ids) and running(pipeline.registry), tr_retry=schedule)


def _translate_one(tr, lang: str, title: str, abstract: str) -> tuple[str, str]:
    from .translate import parse_numbered

    if abstract.strip():
        answer, _ = tr.translate_text(f"[1] {title}\n\n[2] {abstract}", lang, [], None, numbered=True)
        parsed = parse_numbered(answer, [1, 2])
        if parsed is not None:
            return parsed[1].strip(), parsed[2].strip()
        title_tr = tr.translate_text(title, lang, [], None)[0].strip()
        return title_tr, tr.translate_text(abstract, lang, [], None)[0].strip()
    return tr.translate_text(title, lang, [], None)[0].strip(), ""


def translate_pending(pipeline, limit: int = 300, *, _queue: _Queue | None = None) -> dict:
    """One bounded round. Visible rows may move ahead of waiting background work."""
    from .translate import Translator, service_by_id

    config, registry = pipeline.config, pipeline.registry
    lang = target(config)
    if not enabled(config) or lang is None:
        return {"ok": True, "done": 0, "skipped": True}
    rows = pending(registry, lang, limit) if limit else []
    if not rows and _queue is None:
        return {"ok": True, "done": 0}
    service = service_by_id(config, None)
    task = registry.activity.start("translate-candidates", "/tracking")
    state = {"done": 0, "failures": 0, "error": ""}
    backlog = iter(r["id"] for r in rows)
    picked = set()
    planned = {r["id"] for r in rows}

    def report():
        if _queue:
            planned.update(_queue.visible)
        task.progress(state["done"], len(planned))

    def take():
        # Never hold the scheduling lock across SQLite, HTTP or config access.
        with _lock:
            report()
            while state["failures"] < MAX_FAILURES:
                if _queue and _queue.visible:
                    cid = _queue.visible.popitem()[0]
                else:
                    cid = next(backlog, None)
                if cid is None:
                    return None
                if cid not in picked:
                    picked.add(cid)
                    return cid
        return None

    def work() -> None:
        while enabled(config) and target(config) == lang and (cid := take()) is not None:
            row = registry.one("""SELECT title, abstract, title_tr, abstract_tr, tr_sig, status
                FROM track_candidates WHERE id=?""", (cid,))
            if not row or row["status"] not in ACTIVE or (current(row, lang) and complete(row)):
                continue
            original = (cid, row["title"], row["abstract"])
            tr = Translator(config, registry, pipeline.llm, service)
            try:
                title_tr, abstract_tr = _translate_one(tr, lang, row["title"], row["abstract"])
                if not title_tr or (row["abstract"].strip() and not abstract_tr):
                    raise ValueError("Empty translation")
            except Exception as exc:  # noqa: BLE001 - one failure never stops the page
                with _lock:
                    state["failures"] += 1
                    state["error"] = str(exc)[:200]
                registry.execute("UPDATE track_candidates SET tr_error=? WHERE id=? AND title=? AND abstract=?",
                                 (str(exc)[:300], *original))
                continue
            finally:
                tr.http.close()
            if not enabled(config) or target(config) != lang:
                return
            changed = registry.execute("""UPDATE track_candidates SET title_tr=?, abstract_tr=?, tr_sig=?,
                tr_error=NULL WHERE id=? AND title=? AND abstract=?""",
                (title_tr, abstract_tr, signature(lang, row["title"], row["abstract"]), *original))
            with _lock:
                state["done"] += changed.rowcount
                state["failures"] = 0

    with task, ThreadPoolExecutor(WORKERS) as pool:
        futures = [pool.submit(work) for _ in range(WORKERS)]
        for future in futures:
            future.result()
        if state["error"]:
            task.finish("error" if not state["done"] else "needs_review")
        elif not enabled(config) or target(config) != lang:
            task.finish("stopped")
    if state["error"]:
        registry.log("warning", f"New-literature titles/abstracts: {state['done']} translated; "
                                f"translation service error: {state['error']}")
    return {"ok": not state["error"], "done": state["done"], "error": state["error"]}


def start(pipeline, ids: list[int] | None = None) -> bool:
    """Join existing work without replaying it. Only a tracking run or explicit command requests a bulk pass."""
    if not enabled(pipeline.config) or target(pipeline.config) is None or ids == []:
        return False
    registry = pipeline.registry
    with _lock:
        active = registry in _queues
        queue = _queues.setdefault(registry, _Queue())
        if ids is None:
            queue.bulk = True
        else:
            for cid in reversed(ids):
                queue.visible.pop(cid, None)
                queue.visible[cid] = None
            # Bound stale requests when the user rapidly changes filters.
            while len(queue.visible) > 300:
                del queue.visible[next(iter(queue.visible))]
        if active:
            return False

    def finish():
        with _lock:
            if _queues.get(registry) is queue:
                del _queues[registry]

    def run() -> None:
        try:
            while enabled(pipeline.config) and target(pipeline.config):
                with _lock:
                    if not queue.bulk and not queue.visible:
                        del _queues[registry]
                        return
                    bulk, queue.bulk = queue.bulk, False
                result = translate_pending(pipeline, 300 if bulk else 0, _queue=queue)
                if not result["ok"] or result.get("skipped"):
                    break
        except Exception as exc:  # noqa: BLE001
            log.warning("candidate translation failed: %s", exc)
        finally:
            finish()

    try:
        if registry.start_worker(run, "candidate-translation"):
            return True
    except BaseException:
        finish()
        raise
    finish()
    return False


def results(registry: Registry, ids: list[int], lang: str | None) -> dict:
    if not ids or not lang:
        return {}
    tracking.ensure_schema(registry)
    rows = registry.query(f"""SELECT id, title, abstract, title_tr, abstract_tr, tr_sig FROM track_candidates
        WHERE id IN ({','.join('?' * len(ids))}) AND title_tr != ''""", tuple(ids))
    return {r["id"]: {"title": r["title_tr"], "abstract": r["abstract_tr"], "sig": r["tr_sig"]}
            for r in rows if current(r, lang)}
