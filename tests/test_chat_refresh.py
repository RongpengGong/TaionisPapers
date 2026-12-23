"""Drawer refreshes load only the requested data without changing permissions."""

from papermap import chat, remote_web

from .conftest import OWN_DOI
from .test_reader import client as reader_client


def test_catalog_refresh_skips_history_and_archive_skips_catalog(config, registry, pdfs, monkeypatch):
    def unexpected(*_):
        raise AssertionError("Unexpected conversation or model lookup")

    browser, _, _ = reader_client(config, registry, pdfs)
    paper = registry.paper_by_doi(OWN_DOI)
    endpoints = [
        (f"/api/paper/{paper['id']}/chat", {}, chat.chat_path(config.knowledge_dir / paper["kb_path"])),
        ("/api/page-chat", {"key": "/notes"}, chat.page_store(config.data_dir, "/notes")),
    ]
    models = [{"key": "main", "label": "Main", "ready": True, "efforts": ["low", "high"]}]
    monkeypatch.setattr(chat, "model_choices", lambda _: models)
    for endpoint, params, store in endpoints:
        chat.save(store, {
            "messages": [{"role": "assistant", "content": "**Hello**"}],
            "archive": [{"ended_at": "2026-01-02", "messages": [{"role": "assistant", "content": "**Old**"}]}],
            "model": "main", "effort": "high",
        })
        full = browser.get(endpoint, params=params).json()
        assert full["effort"] == "high" and full["model"] == "main" and full["models"] == models
        assert "<strong>Hello</strong>" in full["messages"][0]["html"]
        assert "<strong>Old</strong>" in full["archive"][0]["messages"][0]["html"]
        with monkeypatch.context() as patch:
            patch.setattr(chat, "load", unexpected)
            for headers in ({}, {remote_web.HEADER: remote_web.SECRET}):
                refresh = browser.get(endpoint, params={**params, "part": "models"}, headers=headers)
                assert refresh.json() == {"ok": True, "models": full["models"]}
        with monkeypatch.context() as patch:
            patch.setattr(chat, "model_choices", unexpected)
            archive = browser.get(endpoint, params={**params, "part": "archive"}).json()
            assert archive == {"ok": True, "archive": full["archive"]}
            history = browser.get(endpoint, params={**params, "part": "history"}).json()
            assert history == {k: v for k, v in full.items() if k != "models"}

    assert browser.get("/api/paper/99999/chat?part=models").status_code == 404
    assert browser.get("/api/page-chat?key=invalid&part=models").status_code == 400
    assert browser.get("/api/paper/99999/chat?part=history").status_code == 404
    assert browser.get("/api/page-chat?key=invalid&part=history").status_code == 400
