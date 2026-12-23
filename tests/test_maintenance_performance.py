"""The shortcut is only for passive maintenance, never for evidence or publication."""
import hashlib
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from papermap import backup, evidence, pdf_extract, revision_cache, search, translate, translation_audit
from papermap.registry import Registry

from .conftest import BODY, make_pdf
from .test_pipeline import make_pipeline
from .test_translation_completion import _paper
from .test_translation_patch import _old_translation


def test_over_64_papers_survive_a_cold_restart(config, registry, tmp_path):
    for i in range(66):
        path = make_pdf(tmp_path / f"{i}.pdf", [f"#Study {i}\n{BODY}"])
        pid = registry.create_paper(title=str(i), status="done")
        registry.upsert_file(pdf_extract.sha256_file(path), str(path), path.stat().st_size, path.stat().st_mtime, pid)
    # No book, card, highlights or index entries to maintain.
    for i in range(300):
        registry.create_paper(title=f"Reference {i}", status="awaiting_pdf")
    pipe, _ = make_pipeline(config, registry)
    evidence._hash_revision.cache_clear()
    with patch.object(pdf_extract, "sha256_file", wraps=pdf_extract.sha256_file) as sh:
        assert pipe.reindex_all() == 66
        assert sh.call_count == 66
        sh.reset_mock()
        assert pipe.reindex_all() == sh.call_count == 0
        assert registry.one("SELECT count(*) FROM search_state")[0] == 66
        evidence._hash_revision.cache_clear()
        other = Registry(config.db_path)
        try:
            reopened, comp = make_pipeline(config, other)
            assert reopened.reindex_all() == sh.call_count == comp.calls == 0
            assert len(search.search(other, "Visium")) == 66
        finally:
            other.close()


def test_same_size_same_mtime_edits_and_replacements(registry, tmp_path):
    pid = registry.create_paper(title="A")
    path = tmp_path / "paper.pdf"
    path.write_bytes(b"v1")
    original = path.stat()
    for i in range(1, 4):
        content = f"v{i}".encode()
        if i == 2:
            path.write_bytes(content)
        if i == 3:
            another = tmp_path / "other.pdf"
            another.write_bytes(content)
            another.replace(path)
        os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
        assert revision_cache.revision(registry, pid, path) == hashlib.sha256(content).hexdigest()
    digest = evidence.document_revision(path)
    registry.execute("UPDATE maintenance_revisions SET sha256=?", ("0" * 64,))
    evidence._hash_revision.cache_clear()
    assert evidence.document_revision(path) == digest
    with patch.object(pdf_extract, "sha256_file", wraps=pdf_extract.sha256_file) as sh:
        assert revision_cache.revision(registry, pid, path, force=True) == digest
        assert sh.call_count == 1
        assert revision_cache.revision(registry, pid, path) == digest
        assert sh.call_count == 1


def test_offline_placeholder_never_opened_and_weak_identity_never_cached(registry, tmp_path, monkeypatch):
    pid = registry.create_paper(title="A")
    path = tmp_path / "source.pdf"
    path.write_bytes(b"data")
    meta = SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=stat.FILE_ATTRIBUTE_OFFLINE)
    with pytest.raises(revision_cache.OfflineFile):
        revision_cache.fingerprint(SimpleNamespace(stat=lambda: meta))
    monkeypatch.setattr(revision_cache, "fingerprint", lambda *a, **k: None)
    with patch.object(pdf_extract, "sha256_file", wraps=pdf_extract.sha256_file) as sh:
        for _ in range(2):
            assert revision_cache.revision(registry, pid, path) == hashlib.sha256(b"data").hexdigest()
        assert sh.call_count == 2
    assert not registry.one("SELECT 1 FROM maintenance_revisions")


def test_file_changes_mid_hash_and_restore_invalidate(config, registry, tmp_path, monkeypatch):
    pid = registry.create_paper(title="A")
    path = tmp_path / "book.pdf"
    path.write_bytes(b"before")
    digest = pdf_extract.sha256_file

    def change(source):
        result = digest(source)
        path.write_bytes(b"after")
        return result

    with monkeypatch.context() as m:
        m.setattr(pdf_extract, "sha256_file", change)
        with pytest.raises(OSError, match="changed"):
            revision_cache.revision(registry, pid, path)
    assert not registry.one("SELECT 1 FROM maintenance_revisions")
    assert revision_cache.revision(registry, pid, path) == digest(path)
    archive = backup.create(config, registry, kind="manual")
    search.ensure_schema(registry)
    backup.restore(config, registry, archive.name)
    assert not registry.one("SELECT 1 FROM maintenance_revisions")
    search.ensure_schema(registry)
    assert registry.one("SELECT complete FROM search_build")[0] == 1


def test_unchanged_translation_avoids_file_reads_and_provider(config, registry, pdfs, monkeypatch):
    pipe, pdf, card = _paper(config, registry, pdfs)
    _old_translation(pdf, card, drop_page=1)
    path = card.with_suffix(".translation.json")
    assert translation_audit.audit_library(pipe) == 1
    original = Path.read_bytes

    def no_reads(source):
        if source == path:
            pytest.fail("unnecessary translation read")
        return original(source)

    with monkeypatch.context() as m:
        m.setattr(Path, "read_bytes", no_reads)
        m.setattr(translate, "saved_translation_gaps", lambda *_: pytest.fail("unnecessary coverage check"))
        assert translation_audit.audit_library(pipe) == 1
    translation_audit.dismiss(registry, [1])
    assert translation_audit.flagged(registry) == []
    path.write_bytes(path.read_bytes())
    assert translation_audit.check_paper(pipe, 1)
    assert translation_audit.flagged(registry) == []
    _old_translation(pdf, card, drop_page=0)
    assert translation_audit.check_paper(pipe, 1)
    assert 1 in translation_audit.flagged(registry)[0]["pages"]
    path.unlink()
    assert translation_audit.audit_library(pipe) == 0
    assert not registry.one("SELECT 1 FROM translation_audits")


def test_legacy_pdf_signature_preserves_pages_on_metadata_edit(config, registry, pdfs, monkeypatch):
    pipe, _, _ = _paper(config, registry, pdfs)
    registry.execute("DELETE FROM search_pages")
    old_pages = [dict(r) for r in registry.query("SELECT rowid,body FROM search_index WHERE kind='page'")]
    assert old_pages
    monkeypatch.setattr(search, "_pages", lambda *_: pytest.fail("read old pages again"))
    registry.add_annotation(1, 0, "[]", "摘录", "yellow", "标注")
    assert pipe.reindex(1)
    assert search.search(registry, "标注")
    assert old_pages == [dict(r) for r in registry.query("SELECT rowid,body FROM search_index WHERE kind='page'")]


def test_failed_resources_are_retried_without_reindexing(config, registry, pdfs, monkeypatch):
    from papermap import resources

    path = pdfs["paper"]
    pid = registry.create_paper(title="Retry this extract", status="done")
    registry.upsert_file(pdf_extract.sha256_file(path), str(path), path.stat().st_size, path.stat().st_mtime, pid)
    pipe, _ = make_pipeline(config, registry)
    calls = []

    def interrupted(pdf):
        calls.append(pdf)
        if len(calls) == 1:
            raise OSError("worker stopped")
        return []

    monkeypatch.setattr(resources, "extract_pdf", interrupted)
    assert pipe.reindex(pid)
    assert registry.one("SELECT revision FROM resource_revisions WHERE paper_id=?", (pid,))[0] == ""
    assert not pipe.reindex(pid)
    assert not pipe.reindex(pid)
    assert calls == [path, path]
    assert registry.one("SELECT revision FROM resource_revisions WHERE paper_id=?", (pid,))[0] == evidence.document_revision(path)
