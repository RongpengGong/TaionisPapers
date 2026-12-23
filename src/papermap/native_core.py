"""Load the bundled Rust library, scheduler, retrieval and PDF reader kernels."""

from __future__ import annotations

import functools
import importlib.util
import logging
import os
import sys

from . import __version__, matcher

log = logging.getLogger(__name__)


@functools.lru_cache(maxsize=1)
def _load():
    path = matcher._library().with_name("papermap_core.pyd" if sys.platform == "win32" else "papermap_core.so")
    if not path.is_file():
        return None
    try:
        # Fixed path next to the matcher. Never import from the library, inbox or PATH.
        spec = importlib.util.spec_from_file_location("papermap_core", path)
        if spec is None or spec.loader is None:
            raise ImportError("no native module loader")
        core = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(core)
        if (core.ABI != 1 or core.VERSION != __version__ or not hasattr(core, "AgentProcess")
                or core.prepare(["细胞"])[0][0] != "细 胞 细胞"):
            raise ImportError("incompatible PaperMap core")
        return core
    except (AttributeError, ImportError, OSError, ValueError) as exc:
        log.warning("Using Python compatibility mode: %s", exc)
        return None


def engine():
    return None if os.environ.get("PAPERMAP_DISABLE_NATIVE") == "1" else _load()


def self_test() -> bool:
    """Exercise the core in memory, never opening a user's library."""
    from pathlib import Path

    core = engine()
    if core is None:
        return False
    owner = core.Library(Path(":memory:"), False)
    db = owner.connection
    try:
        db.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY,kind,paper_id,arg,options_json,"
                   "status,created_at,updated_at,message)")
        owner.begin()
        job_id, ready = core.schedule(db, True, ("test", 0, "", ""), "now")
        claimed = core.claim(db, "now")
        completed = core.complete(db, job_id, "done", "", "now")
        owner.finish(False)
        plan = core.plan(["证据", "CD8"], True)
        order = core.paper_order(["CD8"], [("Appendix", "CD8", 0, 100), ("CD8", "CD8", 5, 1)])
        study = core.study_pages(["CD8", "细胞"], ["other", "cd8 细胞"], True, 160)
        return bool(study == [(1, 237, "cd8 细胞")] and order == [1, 0] and core.split_mixed("CD8细胞") == ["CD8", "细胞"] and
                    ready and claimed["id"] == job_id and completed and plan[2] and
                    owner.query("SELECT COUNT(*) FROM jobs", (), True)[0] == 0)
    finally:
        owner.close()


def reader_self_test() -> bool:
    core = engine()
    if core is None:
        return False
    box = (0., 0., 10., 10.)
    glyph = {"bbox": box, "c": " 图 1 "}
    line = {"bbox": box, "spans": [{"chars": [glyph]}]}
    layout = core.PdfLayout({"blocks": [{"type": 0, "lines": [line]}]})
    restored = core.PdfLayout.from_packed(layout.packed())
    return (restored is not None and layout.byte_size > 0 and layout.snippet(*box) == "图 1"
            and restored.snippets([box]) == ["图 1"]
            and core.render_victims([(0, 1, 5, True), (1, 2, 4, False)], 5) == [1])


def discovery_self_test() -> bool:
    import zlib

    core = engine()
    return (core is not None and hasattr(core, "discovery_scores")
            and core.title_tags([(3, "PD-1 研究")]) == [(3, zlib.crc32(b"pd1"))]
            and core.discovery_scores([(3, 1, 0, True, 0.)], [(3, 7, True), (3, 7, True)]) == [9.])

def reference_self_test() -> bool:
    core = engine()
    return (core is not None and hasattr(core, "ReferenceIndex")
            and core.ReferenceIndex(["Lee. Single-cell atlas. 2026"]).candidates(
                [(42, "Single cell atlas"), (3, "Other")]) == [(0, 42)])
