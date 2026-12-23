"""Concurrent metadata edits and note writes use independent staging files."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError
import json
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from papermap import kb_writer, library, notecards, pipeline

from .conftest import OWN_DOI
from .test_pipeline import make_pipeline


def test_parallel_writers_stage_complete_independent_files(tmp_path, monkeypatch):
    target = tmp_path / "card.md"
    target.write_text("before", encoding="utf-8")
    stale = tmp_path / "card.md.tmp"
    stale.write_text("unrelated", encoding="utf-8")
    payloads = [f"writer-{i}\n" + "正文✨" * (10000 + i) for i in range(12)]
    gate = threading.Barrier(len(payloads))
    snapshots = {}
    replace = Path.replace

    def publish(source, destination):
        assert source.parent == destination.parent == tmp_path
        # A Windows sharing violation retries replace on the same staged file.
        if source not in snapshots:
            snapshots[source] = source.read_text(encoding="utf-8")
            gate.wait(10)
        return replace(source, destination)

    monkeypatch.setattr(Path, "replace", publish)
    with ThreadPoolExecutor(max_workers=len(payloads)) as pool:
        list(pool.map(lambda text: kb_writer.atomic_write(target, text), payloads))
    assert set(snapshots.values()) == set(payloads)
    assert target.read_text(encoding="utf-8") in payloads
    assert stale.read_text(encoding="utf-8") == "unrelated"
    assert set(tmp_path.iterdir()) == {target, stale}


def test_atomic_failures_leave_previous_file_and_no_staging_debris(tmp_path, monkeypatch):
    path = tmp_path / "article.md"
    kb_writer.atomic_write(path, "old")
    attempts = []
    replace = Path.replace

    def held(source, destination):
        attempts.append(source)
        if len(attempts) != 3:
            raise PermissionError("held open")
        return replace(source, destination)

    monkeypatch.setattr(kb_writer, "time", SimpleNamespace(sleep=lambda _: None))
    monkeypatch.setattr(Path, "replace", held)
    with pytest.raises(PermissionError):
        kb_writer.atomic_write(path, "lost", attempts=2)
    assert path.read_text(encoding="utf-8") == "old"
    assert list(tmp_path.iterdir()) == [path]
    attempts.clear()
    kb_writer.atomic_write(path, "ok", attempts=3)
    assert len(attempts) == 3 and len(set(attempts)) == 1
    with pytest.raises(UnicodeError):
        kb_writer.atomic_write(path, "incomplete\ud800")
    assert path.read_text(encoding="utf-8") == "ok"
    assert list(tmp_path.iterdir()) == [path]


def _overlap(monkeypatch, module, name, first, second):
    """Stop the first write mid-operation and start the competing update."""
    original = getattr(module, name)
    entered, attempted, release = threading.Event(), threading.Event(), threading.Event()

    def hold(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
        return original(*args, **kwargs)

    def update():
        attempted.set()
        return second()

    monkeypatch.setattr(module, name, hold)
    with ThreadPoolExecutor(max_workers=2) as pool:
        original_write = pool.submit(first)
        try:
            assert entered.wait(5)
            changed = pool.submit(update)
            assert attempted.wait(5)
            with pytest.raises(TimeoutError):
                changed.result(timeout=0.1)
        finally:
            release.set()
        original_write.result(5)
        changed.result(5)


def test_star_refresh_cannot_publish_stale_title(config, registry, pdfs, monkeypatch):
    pipe, _ = make_pipeline(config, registry)
    pipe.handle_path(pdfs["paper"])
    row = registry.paper_by_doi(OWN_DOI)
    pid = row["id"]
    registry.update_paper(pid, starred=1)
    title = "Concurrent title correction"

    def change_title():
        registry.update_paper(pid, title=title, meta_json={**json.loads(row["meta_json"]), "title": title})
        pipe._refresh_card(pid)

    _overlap(monkeypatch, pipeline, "write_card", lambda: pipe._refresh_card(pid), change_title)
    assert title in (config.knowledge_dir / row["kb_path"]).read_text(encoding="utf-8")


def test_legacy_inline_edit_survives_overlapping_refresh(tmp_path, monkeypatch):
    path = tmp_path / "legacy.md"
    path.write_text(f"{kb_writer.USER_BEGIN}\nold\n{kb_writer.USER_END}", encoding="utf-8")

    def refresh():
        kb_writer.write_card(tmp_path, {"title": "New title"}, {}, [], [], "zh", "item",
                             existing_rel_path=path.name)

    _overlap(monkeypatch, kb_writer, "render_card", refresh,
             lambda: kb_writer.write_user_section(path, "Edited by reader"))
    assert kb_writer.read_user_section(path) == "Edited by reader"
    assert "New title" in path.read_text(encoding="utf-8")


def test_initial_notes_file_preserves_concurrent_first_card(tmp_path, monkeypatch):
    rel = "papers/paper/paper.md"
    path = library.notes_path(tmp_path, rel)
    _overlap(monkeypatch, notecards, "atomic_write", lambda: library.ensure_notes(tmp_path, rel, "Article", "zh"),
             lambda: notecards.append_card(path, "Keep this note"))
    assert [card["body"] for card in notecards.load(path)[1]] == ["Keep this note"]
