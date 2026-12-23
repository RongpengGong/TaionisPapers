"""Security and lifecycle properties of local research memory."""
import pytest
from fastapi.testclient import TestClient

from papermap import evidence, projects, qa, remote_web
from papermap import research_memory as mem
from papermap.web.app import create_app

from .test_evidence import capture  # noqa: F401
from .test_pipeline import make_pipeline
from .test_web import _token


def create(db, pid, layer="project", title="Example", body="Text", **extra):
    return mem.change(db, pid, dict(action="create", title=title, body=body, layer=layer, **extra))


def ref(config, db, pid, key, archived=False):
    item = mem.detail(config, db, pid, key, archived=archived)
    return dict(key=key, token=item["token"], archived=archived)


def test_scopes_and_forgiving_undo(config, registry):
    db = registry
    a, b = [projects.create(db, n) for n in ("A", "B")]
    pref = create(db, 0, "personal")
    own = create(db, a, body="unique")
    other = create(db, b, body="unique")
    assert mem.listing(db, a)["counts"] == {"personal": 1, "project": 1}
    assert [r["key"] for r in mem.listing(db, a, query="unique", limit=1)["items"]] == [own]
    assert [r["key"] for r in mem.listing(db, 0)["items"]] == [pref]
    for key in ("m:-1", "m:0", other, "ggg", "e:1", "a:999999999999999999999"):
        with pytest.raises(ValueError):
            mem.detail(config, db, a, key)
    old = ref(config, db, a, own)
    mem.change(db, a, dict(old, action="edit", title="new", body="A" * 1001))
    with pytest.raises(ValueError):
        mem.change(db, a, dict(old, action="forget", confirmed=True))
    with pytest.raises(ValueError):
        mem.selected(db, a, [old])
    assert mem.detail(config, db, a, own)["history"][0]["body"] == "unique"
    current = ref(config, db, a, own)
    assert mem.selected(db, a, [dict(current, body="poison")])[0]["text"] == "A" * 1000
    with pytest.raises(ValueError):
        mem.selected(db, b, [current])
    mem.change(db, a, dict(current, action="archive"))
    with pytest.raises(ValueError):
        mem.selected(db, a, [current])
    arch = ref(config, db, a, own, True)
    mem.change(db, a, dict(arch, action="restore"))
    mem.change(db, a, dict(ref(config, db, a, own), action="forget", confirmed=True))
    assert not db.one("SELECT 1 FROM memory_versions")
    with pytest.raises(ValueError):
        mem.detail(config, db, a, own)


def test_deleted_project_does_not_donate_memories_or_scope(config, registry):
    p = projects.create(registry, "old")
    key = create(registry, p)
    projects.delete(registry, p)
    assert projects.create(registry, "new") != p
    assert mem.listing(registry, 0)["counts"] == {}
    assert mem.detail(config, registry, 0, key, archived=True)["detached"]
    with pytest.raises(ValueError):
        mem.change(registry, 0, dict(ref(config, registry, 0, key, True), action="restore"))


def test_judgments_track_changes_from_both_pages(config, registry):
    p = projects.create(registry, "old", "goal")
    q = evidence.create_question(registry, "question")
    projects.link(registry, p, "question", q)
    key = f"q:{q}"
    mem.change(registry, p, dict(ref(config, registry, p, key), action="judgment", body="first"))
    registry.execute("UPDATE evidence_questions SET judgment='second' WHERE id=?", (q,))
    d = mem.detail(config, registry, p, key)
    assert d["history"][0]["body"] == "first" and d["body"] == "second"
    assert mem.listing(registry, p, question=q)["counts"] == {"project": 1}
    assert mem.detail(config, registry, p, f"g:{p}")["body"] == "goal"
    projects.link(registry, p, "question", q, on=False)
    with pytest.raises(ValueError):
        mem.detail(config, registry, p, key)


def test_source_verification_and_explicit_shared_questions(capture, config, registry):  # noqa: F811
    web, paper, path, body = capture
    saved = web.post(f"/api/reader/{paper}/evidence", json=body).json()
    key = f"e:{saved['id']}"
    a, b = [projects.create(registry, n) for n in ("A", "B")]
    projects.link(registry, a, "question", saved["question_id"])
    projects.link(registry, b, "paper", paper)
    assert mem.listing(registry, a)["counts"]["paper"] == 1
    with pytest.raises(ValueError):
        mem.detail(config, registry, b, key)
    d = mem.detail(config, registry, a, key)
    assert d["page"] == 2 and d["document"] == body["revision"]
    assert d["links"][0]["url"] == f"/reader/{paper}?evidence={saved['id']}&page=2"
    assert d["related"] == [{"stance": "supports", "n": 1}]
    path.write_bytes(b"replaced")
    assert mem.detail(config, registry, a, key)["missing"]


def test_answer_is_explicit_only_and_requires_same_project(config, registry):
    a, b = [projects.create(registry, n) for n in ("A", "B")]
    mem.ensure_schema(registry)
    registry.execute("""INSERT INTO qa_history(question,scope,answer,sources_json,model,created_at)
                     VALUES ('why?',?,'unverified','[]','fake','now')""", (f"p:{a}",))
    assert mem.listing(registry, a)["items"] == []
    key = mem.listing(registry, a, layer="inbox")["items"][0]["key"]
    selection = ref(config, registry, a, key)
    with pytest.raises(ValueError):
        mem.selected(registry, a, [selection])
    args = dict(origin=key, token=selection["token"])
    with pytest.raises(ValueError):
        create(registry, a, "session", **args)
    with pytest.raises(ValueError):
        create(registry, b, "session", confirmed=True, **args)
    saved = create(registry, a, "session", confirmed=True, **args)
    assert mem.detail(config, registry, a, saved)["links"][0]["url"] == "/qa?id=1"
    registry.execute("UPDATE qa_history SET answer='another question'")
    assert mem.detail(config, registry, a, saved)["missing"]


def test_assistant_never_receives_unselected_notes(config, registry, monkeypatch, pdfs):
    pipe, _ = make_pipeline(config, registry)
    pipe.handle_path(pdfs["paper"])
    pid = projects.create(registry, "Alpha", "Private goal")
    projects.link(registry, pid, "paper", 1)
    item = ref(config, registry, pid, create(registry, pid, body="Selected idea"))
    original = pipe.llm.chat_text
    prompts = []

    def spy(system, prompt, **kwargs):
        prompts.append(prompt)
        return original(system, prompt, **kwargs)

    monkeypatch.setattr(pipe.llm, "chat_text", spy)
    monkeypatch.setattr(qa, "retrieve_jots", lambda *a, **k: pytest.fail("Jots must not be read"))
    request = dict(role="review", selection=[item], question="Visium")
    with pytest.raises(ValueError):
        mem.ask(config, registry, pipe.llm, pid, request)
    assert not prompts
    for role in ("write", "review"):
        result = mem.ask(config, registry, pipe.llm, pid,
                         dict(request, role=role, selection=[item] if role == "write" else []))
        assert result["sources"] and {s["kind"] for s in result["sources"]} == {"page"}
        assert ("Selected idea" in prompts[-1]) == (role == "write")
        assert "Private goal" not in prompts[-1] and "paper summary" not in prompts[-1]
        assert mem.detail(config, registry, pid, f"a:{result['id']}")["usage"]["role"] == role


def test_routes(config, registry):
    pipe, _ = make_pipeline(config, registry)
    c = TestClient(create_app(config, registry, pipe), base_url="http://127.0.0.1:8765")
    for path in ["/memory", "/api/memory", "/api/memory/ask", "/api/memory/detail"]:
        assert remote_web.denied(path)
    assert c.post("/api/memory", json={}).status_code == 403
    assert c.get("/api/memory?project=-1").status_code == 400
    assert c.get("/api/memory?project=1").status_code == 400
    assert c.get("/api/memory/detail?project=0&key=m:1").status_code == 400
    token = _token(c)
    saved = c.post("/api/memory", json=dict(csrf=token, project=0, action="create", title="Study",
                                            body="Personal", layer="personal")).json()
    assert c.get("/api/memory").json()["items"][0]["key"] == saved["key"]


def test_quick_start_and_exact_chat_provenance(config, registry):
    from papermap import chat

    db = registry
    paper = db.create_paper(title="A paper", kb_path="papers/demo/a.md", status="done")
    data = {"name": "new study", "papers": [paper, 1234567], "goal": "Check claim."}
    with pytest.raises(ValueError):
        mem.start_project(db, data)
    assert projects.all_projects(db) == []
    pid = mem.start_project(db, dict(data, papers=[paper]))
    other = projects.create(db, "other")
    assert mem.papers(db, pid, "paper")[0]["id"] == paper
    assert not mem.papers(db, other, "paper")
    path = chat.chat_path(config.knowledge_dir / "papers/demo/a.md")
    chat.save(path, {"messages": [{"role": "assistant", "content": "Answer one."}]})
    transcript = mem.transcript(config, db, pid, paper)
    assert transcript[0]["body"] == "Answer one."
    data = dict(token=transcript[0]["token"], paper=paper, confirmed=True, body="Checked.", title="Entry")
    with pytest.raises(ValueError):
        mem.save_excerpt(config, db, other, data)
    key = mem.save_excerpt(config, db, pid, data)
    chat.archive(path)
    assert mem.original(config, db, pid, key)["body"] == "Answer one."
    projects.link(db, pid, "paper", paper, on=False)
    with pytest.raises(ValueError):
        mem.original(config, db, pid, key)
    projects.link(db, pid, "paper", paper, on=True)
    chat.save(path, {"messages": [{"role": "assistant", "content": "Different."}]})
    with pytest.raises(ValueError):
        mem.original(config, db, pid, key)


def test_first_question_is_opt_in_atomic_and_never_implicitly_shared(registry):
    db = registry
    first = {"name": "New", "first_question": "  Repeats? ", "papers": []}
    pid = mem.start_project(db, first)
    rows = mem.listing(db, pid)["items"]
    assert len(rows) == 1 and rows[0]["title"] == "Repeats?" and rows[0]["key"].startswith("q:")
    db.execute("UPDATE evidence_questions SET status='archived' WHERE id=?", (rows[0]["question_id"],))
    with pytest.raises(ValueError, match="这个研究问题已存在"):
        mem.start_project(db, dict(first, name="Unrelated"))
    assert not db.one("SELECT * FROM research_projects WHERE name='Unrelated'")
    assert db.one("SELECT status FROM evidence_questions")[0] == "archived"
    with pytest.raises(ValueError):
        mem.start_project(db, dict(first, name="Invalid", first_question="Other?", papers=[999]))
    assert not db.one("SELECT * FROM evidence_questions WHERE title='Other?'")
    with pytest.raises(ValueError):
        mem.start_project(db, dict(first, name="Malformed", first_question={}))
    pid = mem.start_project(db, dict(first, name="No question", first_question=""))
    assert not mem.listing(db, pid)["items"]
