"""Step 3 of the 2026-12-14 import work: tidy the trial area in bulk, follow each imported PDF in a panel
(with the fix for a DOI to confirm at hand), and spot papers that stopped moving on the status page."""
import shutil

from papermap import evidence, notecards, stuck, trial
from papermap.library import notes_path
from papermap.registry import now_iso

from .conftest import BODY, OWN_DOI, make_pdf
from .test_import_destination import imported, wait_for
from .test_trial import setup
from .test_web import _token


def test_trial_area_is_grouped_by_what_the_user_did_and_cleared_in_bulk(config, registry, pdfs, monkeypatch):
    c, pipe, comp = setup(config, registry, pdfs, monkeypatch)
    assert pipe.handle_path(pdfs["paper"]) == "processed"
    noted = registry.paper_by_doi(OWN_DOI)["id"]
    registry.update_paper(noted, trial=1, trial_at=now_iso())
    notecards.append_card(notes_path(config.knowledge_dir, registry.get_paper(noted)["kb_path"]), "Worth a figure.")
    read = registry.create_paper(title="Read once", status="done", trial=1, read_status="read")
    quoted = registry.create_paper(title="Quoted", status="done", trial=1)
    qid = evidence.create_question(registry, "Where do fibroblasts sit?")
    evidence.add_entry(registry, qid, None, quoted, 0, "rev", [[1, 1, 2, 2]], "a line", "native", "supports", "")
    untouched = registry.create_paper(title="Never opened", status="done", trial=1)
    waiting = registry.create_paper(title="No PDF yet", status="awaiting_pdf", trial=1)
    library = registry.create_paper(title="In the library", status="done")

    groups = trial.tidy_groups(config, registry)
    ids = {g: [r["id"] for r in rows] for g, rows in groups.items()}
    assert sorted(ids["worked"]) == sorted([noted, quoted]) and ids["read"] == [read]
    assert ids["untouched"] == [untouched] and ids["awaiting"] == [waiting] and library not in sum(ids.values(), [])
    page = c.get("/trial/tidy").text
    assert "Never opened" in page and "1 张笔记" in page and "In the library" not in page
    assert 'href="/trial/tidy"' in c.get("/?c=trial").text

    tok = _token(c)
    r = c.post("/api/trial/batch", json={"csrf": tok, "ids": [noted, quoted], "action": "keep"}).json()
    assert r["ok"] and sorted(r["done"]) == sorted([noted, quoted])
    assert registry.get_paper(noted)["trial"] == 0 and registry.get_paper(quoted)["trial"] == 0
    pipe.run_later()  # classification of the kept papers
    # dropping papers with excerpts asks first
    r = c.post("/api/trial/batch", json={"csrf": tok, "ids": [untouched, waiting], "action": "drop"}).json()
    assert r["ok"] and registry.get_paper(untouched)["status"] == "ignored"
    registry.update_paper(quoted, trial=1)
    r = c.post("/api/trial/batch", json={"csrf": tok, "ids": [quoted], "action": "drop"}).json()
    assert not r["ok"] and r["confirm"] and r["evidence"] == 1
    assert c.post("/api/trial/batch", json={"csrf": tok, "ids": [quoted], "action": "drop", "confirm": True}).json()["ok"]
    # a library paper cannot be dropped from here
    r = c.post("/api/trial/batch", json={"csrf": tok, "ids": [library], "action": "drop"}).json()
    assert r["failed"] and registry.get_paper(library)["status"] == "done"


def test_import_panel_shows_the_doi_to_confirm_and_confirms_it(config, registry, pdfs, tmp_path, monkeypatch):
    c, pipe, comp = setup(config, registry, pdfs, monkeypatch)
    tok = _token(c)
    odd = make_pdf(tmp_path / "odd.pdf", [f"#JOURNAL SECTION AT A GLANCE\nhttps://doi.org/{OWN_DOI}\n{BODY}"])
    with open(odd, "rb") as fh:
        r = c.post("/api/import", data={"csrf": tok}, files={"files": ("odd.pdf", fh, "application/pdf")}).json()
    assert r["token"]
    assert wait_for(lambda: c.get(f"/api/import/{r['token']}").json()["finished"])
    job = c.get(f"/api/import/{r['token']}").json()
    assert job["names"] == ["odd.pdf"] and "model_ready" in job
    item = job["items"][0]
    if item["status"] == "doi_unverified":  # the header line was taken for the title
        assert item["doi_candidate"] == OWN_DOI and item["candidate_title"]
        assert c.post(f"/api/paper/{item['paper_id']}/resolve-doi", json={"csrf": tok}).json()["ok"]
        assert wait_for(lambda: c.get(f"/api/import/{r['token']}").json()["items"][0]["status"] == "done")
        # the panel follows the paper: a second answer is refused politely
        again = c.post(f"/api/paper/{item['paper_id']}/resolve-doi", json={"csrf": tok}).json()
        assert not again["ok"]
    else:
        assert item["status"] == "done"
    assert registry.paper_by_doi(OWN_DOI)["status"] == "done"


def test_no_doi_answer_from_the_panel(config, registry, pdfs, tmp_path, monkeypatch):
    c, pipe, comp = setup(config, registry, pdfs, monkeypatch)
    odd = make_pdf(tmp_path / "odd.pdf", [f"#JOURNAL SECTION AT A GLANCE\nhttps://doi.org/10.9999/unknown.1\n{BODY}"])
    assert pipe.handle_path(imported(config, odd, "odd.pdf")) == "doi_unverified"
    pid = registry.one("SELECT id FROM papers WHERE status='doi_unverified'")["id"]
    tok = _token(c)
    assert not c.post(f"/api/paper/{pid}/resolve-doi", json={"csrf": tok, "doi": "nope"}).json()["ok"]
    assert c.post(f"/api/paper/{pid}/resolve-doi", json={"csrf": tok, "nodoi": True}).json()["ok"]
    assert wait_for(lambda: registry.get_paper(pid)["status"] != "doi_unverified")


def test_status_page_finds_stuck_papers_and_fixes_them(config, registry, pdfs, monkeypatch):
    c, pipe, comp = setup(config, registry, pdfs, monkeypatch)
    tok = _token(c)
    # a paper with its PDF attached but still marked "PDF missing"
    assert pipe.handle_path(pdfs["paper"]) == "processed"
    pid = registry.paper_by_doi(OWN_DOI)["id"]
    registry.update_paper(pid, status="awaiting_pdf", kb_path=None)
    # a paper waiting for its card for hours
    old = registry.create_paper(title="Waiting", status="new")
    registry.execute("UPDATE papers SET updated_at='2020-01-01T00:00:00+00:00' WHERE id=?", (old,))
    # a deleted paper with three managed copies of the same PDF
    gone = registry.create_paper(title="Deleted", status="ignored")
    config.imported_dir.mkdir(parents=True, exist_ok=True)
    copies = [shutil.copy(pdfs["paper"], config.imported_dir / f"gone{i}.pdf") for i in range(3)]
    fid = registry.upsert_file("f" * 64, str(copies[0]), 1, 1.0, gone)
    for p in copies[1:]:
        registry.upsert_file("f" * 64, str(p), 1, 1.0, gone)

    assert stuck.processing(registry, config) == []  # no model yet: waiting is not stuck
    monkeypatch.setattr(type(config), "model_ready", lambda self: True)
    rep = stuck.report(registry, config)
    assert rep["awaiting"] == [pid] and old in rep["processing"] and rep["copies"] == 2
    page = c.get("/status").text
    assert 'data-fix="awaiting"' in page and 'data-fix="copies"' in page and 'data-fix="processing"' in page

    assert c.post("/api/status/fix", json={"csrf": tok, "kind": "copies"}).json()["fixed"] == 2
    left = [p for p in copies if p.exists()]
    assert len(left) == 1 and registry.query("SELECT count(*) AS n FROM file_paths WHERE file_id=?", (fid,))[0]["n"] == 1
    monkeypatch.setattr(stuck, "processing", lambda registry, config: [])
    assert c.post("/api/status/fix", json={"csrf": tok, "kind": "awaiting"}).json()["started"]
    assert wait_for(lambda: registry.get_paper(pid)["status"] == "done")
    assert c.post("/api/status/fix", json={"csrf": tok, "kind": "nope"}).status_code == 400
    assert stuck.report(registry, config)["copies"] == 0


def test_quit_waits_for_status_page_repair_index_writes(config, pdfs, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from threading import Event

    from papermap.registry import Registry

    reg = Registry(config.db_path)
    c, _, _ = setup(config, reg, pdfs, monkeypatch)
    token = _token(c)
    entered, finish = Event(), Event()
    writes = []

    def delayed_index(pipeline, kind):
        entered.set()
        if finish.wait(5):
            pipeline.registry.create_paper(title="Last write", status="done")
            writes.append(kind)

    monkeypatch.setattr(stuck, "fix", delayed_index)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            body = {"csrf": token, "kind": "awaiting"}
            assert c.post("/api/status/fix", json=body).json()["started"]
            assert entered.wait(5)
            closed = pool.submit(reg.close)
            assert wait_for(lambda: reg._closing)
            assert not closed.done()
            assert c.post("/api/status/fix", json=body).status_code == 503
        finally:
            finish.set()
        closed.result(5)
    assert writes == ["awaiting"]
    with closing(Registry(config.db_path)) as reopened:
        assert reopened.one("SELECT count(*) FROM papers WHERE title='Last write'")[0] == 1
