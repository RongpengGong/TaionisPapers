"""Papers waiting for a PDF pick it up from the Downloads folder, by the DOI printed on it."""
import hashlib
import shutil
import time

from papermap import pdf_catcher, tracking

from .conftest import OWN_DOI, OWN_TITLE
from .test_awaiting_pdf import candidate
from .test_trial import setup
from .test_web import _token


def _wait(fn, seconds=15.0):
    end = time.time() + seconds
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False


def _sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _waiting(pipe, registry, **kw):
    res = tracking.take_in(pipe, candidate(registry, **kw), "library")
    assert res["awaiting"]
    return res["paper_id"]


def test_search_of_the_downloads_folder_fills_waiting_papers_by_doi(config, registry, pdfs, monkeypatch, tmp_path):
    c, pipe, comp = setup(config, registry, pdfs, monkeypatch)
    monkeypatch.setattr(tracking, "expand_urls", lambda urls: [])
    dl = tmp_path / "Downloads"
    dl.mkdir()
    config.raw["catch_downloads"] = {"folder": str(dl)}
    pid = _waiting(pipe, registry, doi=OWN_DOI, title=OWN_TITLE)
    other = _waiting(pipe, registry, doi="10.1/other", title="Another study")
    mine = shutil.copy(pdfs["paper"], dl / "s41586-download.pdf")
    shutil.copy(pdfs["refs_only"], dl / "unrelated.pdf")  # DOIs only in its references: not ours
    shutil.copy(pdfs["supp"], dl / "supplement.pdf")
    before = _sha(mine)

    catcher = pdf_catcher.get(pipe)
    try:
        out = catcher.scan()
        assert [f["paper_id"] for f in out["found"]] == [pid] and out["checked"] == 3
        assert _wait(lambda: registry.get_paper(pid)["status"] == "done" and registry.get_paper(pid)["kb_path"])
        assert registry.get_paper(other)["status"] == "awaiting_pdf"
        # the download itself is left exactly as it was; PaperMap keeps its own copy
        assert mine.exists() and _sha(mine) == before
        f = registry.one("SELECT path FROM files WHERE paper_id=?", (pid,))
        assert f and str(dl) not in f["path"]
        assert config.raw["catch_downloads"]["active"] is True  # watching starts by itself from now on
        # a second search finds nothing new and does not touch the paper again
        assert catcher.scan()["found"] == [] and comp.calls == 1
    finally:
        catcher.stop()


def test_a_paper_the_user_is_downloading_matches_on_title_and_watching_catches_new_files(
        config, registry, pdfs, monkeypatch, tmp_path):
    c, pipe, comp = setup(config, registry, pdfs, monkeypatch)
    monkeypatch.setattr(tracking, "expand_urls", lambda urls: [])
    dl = tmp_path / "Downloads"
    dl.mkdir()
    config.raw["catch_downloads"] = {"folder": str(dl)}
    thesis = "Doctoral thesis on hepatic stellate cell activation"
    pid = _waiting(pipe, registry, pmid="4242", title=thesis)
    catcher = pdf_catcher.get(pipe)
    try:
        shutil.copy(pdfs["nodoi"], dl / "thesis.pdf")
        assert catcher.consider(dl / "thesis.pdf") is None  # no DOI and nobody is downloading it: left alone
        tok = _token(c)
        st = c.post(f"/api/awaiting/{pid}/watch", json={"csrf": tok}).json()
        assert st["watching"] and st["armed_until"] and st["folder"] == str(dl)
        shutil.copy(pdfs["nodoi"], dl / "thesis (1).pdf")  # the browser's new download
        # the paper is saved first, the catcher's own state follows a moment later
        assert _wait(lambda: any(hit["paper_id"] == pid for hit in catcher.status()["caught"]))
        st = c.get(f"/api/awaiting/status?paper={pid}").json()
        assert st["paper_status"] != "awaiting_pdf" and st["armed_until"] is None and st["caught"][-1]["paper_id"] == pid
        assert (dl / "thesis (1).pdf").exists()
    finally:
        catcher.stop()


def test_switched_off_and_phone_pages_cannot_use_it(config, registry, pdfs, monkeypatch, tmp_path):
    from papermap import remote_web

    c, pipe, comp = setup(config, registry, pdfs, monkeypatch)
    config.raw["catch_downloads"] = {"enabled": False, "folder": str(tmp_path)}
    catcher = pdf_catcher.get(pipe)
    assert catcher.start() is False and not catcher.status()["watching"]
    assert remote_web.denied("/api/awaiting/3/watch") and remote_web.denied("/api/awaiting/scan")
    page = c.get("/?status=awaiting_pdf").text
    assert "data-aw-scan" in page
