"""⌘K jump, what to read today, status check, guide."""
from .conftest import OWN_DOI
from .test_reader import client as reader_client
from .test_web import _token


def test_jump_today_status_guide(config, registry, pdfs):
    c, pipe, _ = reader_client(config, registry, pdfs)
    pid = registry.paper_by_doi(OWN_DOI)["id"]
    tok = _token(c)
    items = c.get("/api/jump", params={"q": "fibroblast"}).json()["items"]
    assert any(i["kind"] == "paper" and i["url"] == f"/?id={pid}" for i in items)
    assert c.get("/api/jump", params={"q": "<script>"}).json()["ok"]
    # today: starred but unread, and marked "to read"
    c.post(f"/paper/{pid}/meta", json={"csrf": tok, "starred": True})
    c.post("/api/purposes", json={"csrf": tok, "paper_ids": [pid], "tag": "toread"})
    home = c.get("/").text
    assert 'id="today_box"' in home and "待精读" in home
    assert 'id="today_box"' not in c.get("/", params={"q": "x"}).text  # hidden while searching
    st = c.get("/status")
    assert st.status_code == 200 and "数据库备份" in st.text and "全文索引" in st.text
    assert c.get("/guide").status_code == 200
    assert 'data-jump' in home and "jump.js" in home

def test_status_storage_breakdown_counts_local_files_no_symlinks(config, registry, tmp_path):
    import os
    from papermap import backup, library_health, remote_web

    root = config.knowledge_dir
    sub = root / "papers" / "example"
    sub.mkdir(parents=True)
    for name, size in (("paper.PDF", 700), ("card.md", 20), ("paper.notes.md", 20), ("paper.chat.json", 10),
                       ("paper.translation.json", 150), ("paper.translation.md", 50), ("extra.txt", 50)):
        (sub / name).write_bytes(b"x" * size)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "not in library.pdf").write_bytes(b"x" * 100)
    if os.name != "nt":
        (root / "link.pdf").symlink_to(outside / "not in library.pdf")
        (root / "link").symlink_to(outside, target_is_directory=True)
    info = library_health.knowledge_usage(root)
    assert info["groups"] == {"pdf": {"count": 1, "bytes": 700}, "translations": {"count": 2, "bytes": 200},
                              "writing": {"count": 3, "bytes": 50}, "other": {"count": 1, "bytes": 50}}
    assert info["total"] == 1000 and info["pdf_share"] == 70.0 and not info["partial"]
    assert library_health.knowledge_usage(outside / "lost")["partial"]
    cache = config.data_dir / "cache" / "render"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "page.png").write_bytes(b"r" * 200)
    folder = backup.backup_dir(config)
    folder.mkdir(exist_ok=True)
    (folder / "papermap-backup-20260101-010203.zip").write_bytes(b"z" * 1234)
    (folder / "unrelated.zip").write_bytes(b"z" * 123)
    details = library_health.storage_details(config)
    assert details["render"] == 200 and details["backups"] == 1234
    assert all(type(n) is int and n >= 0 for n in details.values())
    assert remote_web.denied("/api/status/storage")
    assert library_health.knowledge_usage(root) == info
    config.raw["knowledge_dir"] = str(config.data_dir)
    assert "render" not in library_health.storage_details(config)


def test_status_storage_lazy_local_page(config, registry, pdfs, monkeypatch):
    from papermap import library_health

    c, _, _ = reader_client(config, registry, pdfs)
    accessed = []
    monkeypatch.setattr(library_health, "storage_details", lambda _: accessed.append(1) or {"render": 2468})
    html = c.get("/status").text
    assert "PDF × 1" in html and "空间明细" in html and 'id="space-info"' in html
    assert not accessed
    assert c.get("/api/status/storage").json() == {"render": 2468}
    assert accessed == [1]
