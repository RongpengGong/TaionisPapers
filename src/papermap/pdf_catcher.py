"""Catch the PDF a waiting paper needs from the user's Downloads folder (2026-12-15, user request).

A paper taken in without a free PDF waits for one (status ``awaiting_pdf``). After the user opens the
publisher page from Taionis Papers and downloads the PDF in the browser, Taionis Papers notices the new file in the
Downloads folder, reads the DOI printed on it (locally, no model, nothing is sent anywhere) and, when that
DOI is one a waiting paper has, files a copy for that paper exactly as if the user had picked it.

* The downloaded file itself is never moved, renamed or changed: Taionis Papers keeps its own copy.
* Only a DOI on the PDF (metadata or the first pages) matches any waiting paper. A paper the user has just
  opened the publisher page for ("armed", 30 minutes) also matches on its title, for PDFs that carry no DOI.
* Anything that does not match is left alone, and PDFs that would need the user's confirmation (another
  paper's DOI, a supplement...) are skipped: the user can still add them by hand.
* Watching starts the first time the user arms a paper or asks for a search of the folder, so the macOS
  permission prompt for Downloads appears when they expect it; after that it starts with Taionis Papers while
  any paper waits for a PDF. Setting ``catch_downloads.enabled: false`` turns it off.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

from . import doi as doimod

log = logging.getLogger(__name__)

ARM_MINUTES = 30
SCAN_DAYS = 120
SCAN_MAX = 600
MAX_MB = 300


def settings(config) -> dict:
    raw = config.raw.get("catch_downloads") or {}
    return {"enabled": raw.get("enabled", True) is not False, "folder": str(raw.get("folder") or ""),
            "active": bool(raw.get("active"))}


def folder(config) -> Path:
    s = settings(config)
    return Path(os.path.expanduser(s["folder"])) if s["folder"] else Path.home() / "Downloads"


def waiting_dois(registry) -> dict[str, int]:
    """Normalized DOI -> id of a paper that waits for its PDF."""
    out: dict[str, int] = {}
    for r in registry.query("SELECT id, doi FROM papers WHERE status='awaiting_pdf'"):
        if r["doi"]:
            out[doimod.normalize(r["doi"])] = r["id"]
    for r in registry.query("SELECT d.paper_id, d.doi FROM paper_dois d JOIN papers p ON p.id=d.paper_id "
                            "WHERE p.status='awaiting_pdf'"):
        out.setdefault(doimod.normalize(r["doi"]), r["paper_id"])
    return {k: v for k, v in out.items() if k}


def match(pipeline, path: Path, armed: set[int]) -> int | None:
    """The waiting paper this PDF belongs to, or None. Reads the PDF locally only."""
    from .ocr import cache_for
    from .pdf_extract import read_info
    from .pipeline import title_similarity

    waiting = waiting_dois(pipeline.registry)
    if not waiting and not armed:
        return None
    try:
        from . import pdf_tasks

        info = pdf_tasks.run(read_info, path, cache=cache_for(path, pipeline.config.data_dir))
    except Exception:  # noqa: BLE001 - a broken or partial download is simply not ours
        return None
    if info.error:
        return None
    on_pdf = doimod.rank_candidates(doimod.from_pdf_metadata(info.info, info.xmp), doimod.from_pages(info.first_pages), [])
    for cand in on_pdf[:8]:
        pid = waiting.get(doimod.normalize(cand.doi))
        if pid is not None:
            return pid
    if on_pdf:
        return None  # it carries a DOI, and it is not one we wait for
    # no DOI on the PDF: only a paper the user is downloading right now, and only by its title
    for pid in armed:
        row = pipeline.registry.get_paper(pid)
        if row is None or row["status"] != "awaiting_pdf" or not row["title"]:
            continue
        if title_similarity(row["title"], info.title_guess or "", info.first_pages_text or "") >= 90:
            return pid
    return None


def catch(pipeline, path: Path, armed: set[int]) -> dict | None:
    """File ``path`` for the waiting paper it belongs to and start its card. Returns what happened."""
    from .pipeline import NeedsConfirm

    try:
        st = path.stat()
    except OSError:
        return None
    if st.st_size < 1024 or st.st_size > MAX_MB * 1024 * 1024:
        return None
    pid = match(pipeline, path, armed)
    if pid is None:
        return None
    try:
        pipeline.attach_pdf(pid, path)
    except NeedsConfirm as exc:  # the user decides those by hand
        pipeline.registry.log("info", f"A downloaded PDF may belong here but needs your check ({exc.kind}): {path.name}", pid)
        return None
    except ValueError:
        return None
    pipeline.registry.log("info", f"PDF taken from the Downloads folder (the file there is left as it is): {path.name}",
                          pid)
    row = pipeline.registry.get_paper(pid)
    pipeline.registry.start_worker(lambda: pipeline.process_attached(pid), "catch-process")
    return {"paper_id": pid, "title": row["title"] if row else "", "file": path.name}


class Catcher:
    """Watches one folder (not its subfolders) for new PDFs while papers wait for theirs."""

    def __init__(self, pipeline, notify=None):
        self.pipeline = pipeline
        self.config = pipeline.config
        self.notify = notify
        self.armed: dict[int, float] = {}
        self.caught: list[dict] = []
        self.denied = False
        self.scan_state: dict = {"running": False}
        self._seen: dict[str, tuple[int, float]] = {}
        self._lock = threading.Lock()
        self._observer = None
        self._debouncer = None
        self._work = threading.Lock()

    # ------------------------------------------------------------ state
    def armed_ids(self) -> set[int]:
        now = time.time()
        with self._lock:
            self.armed = {k: v for k, v in self.armed.items() if v > now}
            return set(self.armed)

    def status(self, paper_id: int | None = None) -> dict:
        until = self.armed.get(paper_id or -1, 0)
        return {"enabled": settings(self.config)["enabled"], "watching": self._observer is not None,
                "denied": self.denied, "folder": str(folder(self.config)),
                "armed_until": int(until) if until > time.time() else None,
                "scan": dict(self.scan_state), "caught": self.caught[-20:]}

    def arm(self, paper_id: int) -> dict:
        """The user opened the publisher page for this paper: expect its PDF for a while."""
        with self._lock:
            self.armed[paper_id] = time.time() + ARM_MINUTES * 60
        self._remember_active()
        self.start()
        return self.status(paper_id)

    def _remember_active(self) -> None:
        if settings(self.config)["active"]:
            return
        try:
            raw = self.config.raw.setdefault("catch_downloads", {})
            raw["active"] = True
            if hasattr(self.config, "save"):
                self.config.save()
        except Exception:  # noqa: BLE001 - only decides whether watching starts by itself next time
            log.exception("could not remember that Downloads watching is in use")

    # ------------------------------------------------------------ watching
    def start(self) -> bool:
        if self._observer is not None or not settings(self.config)["enabled"]:
            return self._observer is not None
        where = folder(self.config)
        try:
            os.listdir(where)  # the macOS privacy prompt waits here, without holding the GIL in watchdog
        except PermissionError:
            self.denied = True
            self.pipeline.registry.log(
                "error", f"No permission to read {where}. On macOS allow it in System Settings → Privacy & Security → "
                "Files and Folders → Taionis Papers (下载文件夹), then try again.")
            return False
        except OSError:
            return False
        self.denied = False
        if any(where.resolve() == Path(i).resolve() for i in self.config.inbox_dirs):
            return False  # an import folder already: the import itself matches PDFs to waiting papers
        from watchdog.observers import Observer

        from .watcher import Debouncer, _Handler

        self._debouncer = Debouncer(self._on_ready, quiet_s=2.0)
        obs = Observer()
        obs.schedule(_Handler(self._on_event), str(where), recursive=False)
        obs.daemon = True
        obs.start()
        self._debouncer.start()
        self._observer = obs
        log.info("Watching %s for PDFs that waiting papers need", where)
        return True

    def start_if_used(self) -> None:
        """At launch: only when the user has used it before and some paper still waits."""
        s = settings(self.config)
        if s["enabled"] and s["active"] and self.pipeline.registry.one(
                "SELECT 1 FROM papers WHERE status='awaiting_pdf' LIMIT 1"):
            self.start()

    def stop(self) -> None:
        if self._observer is not None:
            self._observer.stop()
            self._debouncer.stop()
            self._observer = None

    def _on_event(self, path: str) -> None:
        if path.lower().endswith(".pdf") and not Path(path).name.startswith("."):
            self._debouncer.touch(path)

    def _on_ready(self, path: Path) -> None:
        threading.Thread(target=self.consider, args=(path,), name="catch-pdf", daemon=True).start()

    def consider(self, path: Path) -> dict | None:
        try:
            st = path.stat()
        except OSError:
            return None
        sig = (st.st_size, st.st_mtime)
        with self._lock:
            if self._seen.get(str(path)) == sig:
                return None
            self._seen[str(path)] = sig
            if len(self._seen) > 5000:
                self._seen.pop(next(iter(self._seen)))
        with self._work:  # one PDF at a time
            hit = catch(self.pipeline, path, self.armed_ids())
        if hit:
            with self._lock:
                self.armed.pop(hit["paper_id"], None)
                self.caught.append({**hit, "at": int(time.time())})
            if self.notify:
                try:
                    self.notify("Taionis Papers", f"已补上 PDF：{hit['title'][:80]}")
                except Exception:  # noqa: BLE001
                    pass
        return hit

    # ------------------------------------------------------------ one-off search
    def start_scan(self) -> dict:
        """Start ``scan`` in the background (once at a time); returns the state to poll."""
        with self._lock:
            if self.scan_state.get("running"):
                return dict(self.scan_state)
            self.scan_state = {"running": True, "checked": 0, "found": [], "folder": str(folder(self.config))}
        threading.Thread(target=self._scan, name="catch-scan", daemon=True).start()
        return dict(self.scan_state)

    def scan(self) -> dict:
        """Look through PDFs already in the folder (newest first, the last few months) for waiting papers."""
        with self._lock:
            if self.scan_state.get("running"):
                return dict(self.scan_state)
            self.scan_state = {"running": True, "checked": 0, "found": [], "folder": str(folder(self.config))}
        return self._scan()

    def _scan(self) -> dict:
        self._remember_active()
        where = folder(self.config)
        try:
            files = []
            cutoff = time.time() - SCAN_DAYS * 86400
            try:
                for entry in os.scandir(where):
                    if entry.is_file() and entry.name.lower().endswith(".pdf") and not entry.name.startswith("."):
                        mt = entry.stat().st_mtime
                        if mt >= cutoff:
                            files.append((mt, Path(entry.path)))
            except PermissionError:
                self.denied = True
                self.scan_state.update(running=False, error="denied")
                return dict(self.scan_state)
            except OSError:
                self.scan_state.update(running=False, error="missing")
                return dict(self.scan_state)
            for _mt, p in sorted(files, reverse=True)[:SCAN_MAX]:
                if not waiting_dois(self.pipeline.registry):
                    break
                hit = self.consider(p)
                self.scan_state["checked"] += 1
                if hit:
                    self.scan_state["found"].append(hit)
        finally:
            self.scan_state["running"] = False
        self.start()
        return dict(self.scan_state)


_CATCHERS: dict[int, Catcher] = {}


def get(pipeline, notify=None) -> Catcher:
    c = _CATCHERS.get(id(pipeline))
    if c is None:
        c = _CATCHERS[id(pipeline)] = Catcher(pipeline, notify)
    return c
