"""Round-trip, machine isolation, authenticity, permissions, safe failure and recovery."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
import zipfile
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from papermap import config as cfg
from papermap import library_health, library_switch, portable, portable_archive as vault, remote_web
from papermap.registry import Registry
from papermap.web.app import create_app
from papermap.workbench import store

from .test_pipeline import make_pipeline
from .test_web import _token

PASSWORD = "disposable-passphràse"


def record(db, path, pid):
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    stat = path.stat()
    db.upsert_file(digest, str(path), stat.st_size, stat.st_mtime, pid)


@pytest.fixture
def library(config, registry, tmp_path, monkeypatch):
    config.raw["llm"]["api_key"] = "machine-secret"
    config.raw["appearance"]["palette"] = "green"
    config.raw["knowledge_dir"] = str(tmp_path / "custom-vault")
    config.ensure_dirs()
    config.save()
    monkeypatch.setenv(cfg.CONFIG_ENV, str(config.path))
    pid = registry.create_paper(title="Fixture", status="done", kb_path="papers/demo/item.md")
    folder = config.knowledge_dir / "papers/demo"
    folder.mkdir()
    (folder / "item.md").write_text("Private card for portable tests")
    (folder / "item.notes.md").write_text("First note")
    pdf = folder / "item.pdf"
    pdf.write_bytes(b"fixture" * 800_000)
    record(registry, pdf, pid)
    elsewhere = tmp_path / "external.pdf"
    elsewhere.write_bytes(b"second PDF")
    record(registry, elsewhere, pid)
    # First registration has moved, but the contents still exist inside knowledge.
    registry.execute("UPDATE files SET path=? WHERE id=1", (str(folder / 'gone.pdf'),))
    registry.execute("DELETE FROM file_paths WHERE file_id=1")
    registry.execute("INSERT OR REPLACE INTO mcp_read_credentials VALUES(1, 'secret-mcp-hash')")
    registry.execute("INSERT OR REPLACE INTO extension_api_credentials VALUES(1, 'secret-ingest-hash')")
    store.ensure_schema(registry)
    store.create_project(registry, "Draft", [str(folder)], auto_approve=True, coding=True)
    (config.data_dir / "mobile_pairing.json").write_text("paired")
    (config.data_dir / "chatgpt").mkdir()
    (config.data_dir / "chatgpt" / "login.json").write_text("pass")
    return folder


def test_transfer_and_reversible_selection(library, config, registry):
    report = library_health.inspect(config, registry)
    assert (report["matching"], report["total"], report["recovered"]) == (2, 2, 1)
    result = portable.create(config, registry, PASSWORD)
    path = portable.package(config, result["name"])
    assert result["pdfs"] == 2 and path.is_file()
    if os.name == "posix":  # Windows stat does not expose ACLs as group/other bits.
        assert path.stat().st_mode & 0o077 == 0
    data = path.read_bytes()
    for word in (b"secret-ingest-hash", b"First note", b"papers/demo", b"item.pdf", PASSWORD.encode(), b"machine-secret"):
        assert word not in data
    assert len(portable.packages(config)) == 1
    assert portable.verify(path, PASSWORD)["counts"] == result["counts"]
    assert cfg.default_config_path() == config.path
    restored = portable.restore(config, path, PASSWORD)
    original = config.path.read_bytes()
    assert cfg.default_config_path() == config.path
    rows = library_switch.select(config, restored["id"])
    assert [r["current"] for r in rows] == [True, False]
    assert [r["next"] for r in rows] == [False, True]
    other = cfg.load()
    assert other.data_dir == Path(restored["path"]) and other.data_dir != config.data_dir
    assert other.raw["appearance"]["palette"] == "green"
    assert not other.watched_inboxes and not other.raw["tracking"]["enabled"]
    assert not other.raw["llm"]["api_key"] and not (other.data_dir / "mobile_pairing.json").exists()
    assert not (other.data_dir / "chatgpt").exists()
    with closing(Registry(other.db_path)) as db:
        assert not db.one("SELECT 1 FROM mcp_read_credentials")
        assert not db.one("SELECT 1 FROM extension_api_credentials")
        assert db.one("SELECT folders FROM wb_projects")[0] == "[]"
        assert not db.one("SELECT auto_approve FROM wb_projects")[0]
        assert not db.one("SELECT coding FROM wb_projects")[0]
        assert library_health.inspect(other, db)["matching"] == 2
        for row in db.query("SELECT path FROM files UNION SELECT path FROM file_paths"):
            assert Path(row[0]).is_relative_to(other.data_dir)
        notes = other.knowledge_dir / "papers/demo/item.notes.md"
        assert notes.read_text() == "First note"
        notes.write_text("Second note")
    assert (library / "item.notes.md").read_text() == "First note"
    assert registry.one("SELECT digest FROM mcp_read_credentials")[0] == "secret-mcp-hash"
    library_switch.select(other, "original")
    assert cfg.default_config_path() == config.path and original == config.path.read_bytes()
    with pytest.raises(vault.ArchiveError):
        library_switch.select(config, "../../..")


def test_wrong_password_tampering_and_missing_pdf(library, config, registry, tmp_path):
    with pytest.raises(vault.ArchiveError):
        portable.create(config, registry, "short")
    path = portable.package(config, portable.create(config, registry, PASSWORD)["name"])
    with pytest.raises(vault.ArchiveError):
        portable.restore(config, path, PASSWORD + "bad")
    modified = tmp_path / "altered.pmap"
    with zipfile.ZipFile(path) as old, zipfile.ZipFile(modified, "w") as new:
        for name in old.namelist():
            data = old.read(name)
            if name == "00000001":
                data = bytes([data[0] ^ 1]) + data[1:]
            new.writestr(name, data)
    with pytest.raises(vault.ArchiveError):
        portable.restore(config, modified, PASSWORD)
    assert cfg.default_config_path() == config.path and not list(library_switch.location(config).iterdir())
    (library / "item.pdf").write_bytes(b"corrupted")
    assert library_health.inspect(config, registry)["matching"] == 1
    with pytest.raises(vault.ArchiveError, match="PDF"):
        portable.create(config, registry, PASSWORD)
    assert len(portable.packages(config)) == 1


@pytest.mark.parametrize("filename", ["../stolen", "/tmp/file", "cache/../../login", "C:\\path", "foo.", "./file", "x//file"])
def test_path_traversal_and_aliases(filename):
    with pytest.raises(vault.ArchiveError):
        vault._safe(filename)


def test_refuse_symlinks_and_self_backup(library, config, registry, tmp_path):
    link = library / "link.pdf"
    link.symlink_to(tmp_path / "external.pdf")
    with pytest.raises(vault.ArchiveError):
        portable.create(config, registry, PASSWORD)
    link.unlink()
    config.raw["backup"]["dir"] = str(library)
    with pytest.raises(vault.ArchiveError):
        portable.create(config, registry, PASSWORD)
    with pytest.raises(vault.ArchiveError):
        portable.package(config, "../outside.pmap")


def test_health_db_and_folder_failures(tmp_path):
    broken = tmp_path / "broken.db"
    with closing(sqlite3.connect(broken)) as con:
        con.execute("CREATE TABLE unrelated(n)")
    with pytest.raises(vault.ArchiveError):
        library_health.validate(broken)


def test_api_is_desktop_only(library, config, registry):
    url = "/api/backup/portable"
    assert all(map(remote_web.denied, [url, url + "/status", "/backup/portable"]))
    pipe, _ = make_pipeline(config, registry)
    app = create_app(config, registry, pipe)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.get("/backup/portable").status_code == 200
        assert client.post(url, json={"action": "create"}).status_code == 403
        token = _token(client)
        assert not client.post(url, json={"csrf": token, "action": "select", "library": "original"}).json()["ok"]
        assert client.post(url, json={"csrf": token, "action": "create", "password": PASSWORD}).json()["ok"]
        end = time.monotonic() + 15
        while (job := client.get(url + "/status").json()["job"])["running"]:
            assert time.monotonic() < end
            time.sleep(.025)
        assert job["result"]["pdfs"] == 2
        assert PASSWORD not in json.dumps(job)

def test_legacy_snapshot_preserves_current_device_grants(config, registry):
    from papermap import backup, tracking, tracking_recovery

    tracking.ensure_schema(registry)
    tracking_recovery.set_automatic(registry, True)
    registry.execute("INSERT INTO extension_api_credentials VALUES(1, 'old-token-hash')")
    prior = backup.create(config, registry, "manual")
    registry.execute("DELETE FROM extension_api_credentials")
    tracking_recovery.set_automatic(registry, False)
    backup.restore(config, registry, prior.name)
    assert not registry.one("SELECT 1 FROM extension_api_credentials")
    assert not tracking_recovery.automatic(registry)
    registry.execute("INSERT INTO extension_api_credentials VALUES(1, 'current-hash')")
    tracking_recovery.set_automatic(registry, True)
    backup.restore(config, registry, prior.name)
    assert registry.one("SELECT digest FROM extension_api_credentials")[0] == "current-hash"
    assert tracking_recovery.automatic(registry)
