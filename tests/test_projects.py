"""Research projects: a view over questions, groups, fields and papers; links from jots; scope for Q&A and squads."""
from papermap import evidence, notecards, projects, qa
from papermap.squad import teams

from .test_digest import _entry
from .test_notecards import _paper


def test_project_gathers_papers_questions_and_jots(config, registry, pdfs):
    c, tok, pipe, row = _paper(config, registry, pdfs)
    pid = row["id"]
    r = c.post("/api/projects", json={"csrf": tok, "name": "  肝纤维化 神经免疫 ", "goal": "神经信号是否驱动纤维化？"}).json()
    assert r["ok"] and r["url"] == f"/project/{r['id']}"
    prj = r["id"]
    assert projects.get(registry, prj)["name"] == "肝纤维化 神经免疫"
    assert c.post("/api/projects", json={"csrf": tok, "name": "肝纤维化 神经免疫"}).json()["ok"] is False  # unique
    assert projects.paper_ids(registry, prj) == []
    # a question written on the project page is created and linked; its excerpted papers join the project
    q = c.post(f"/api/projects/{prj}/question", json={"csrf": tok, "title": "交感神经是否激活星状细胞？"}).json()
    assert q["ok"] and projects.links(registry, prj)["question"] == [str(q["id"])]
    _entry(registry, q["id"], pid, "supports", "Sympathetic fibres sit next to stellate cells.")
    assert projects.paper_ids(registry, prj) == [pid]
    # a single paper, a group and a field can be added too; bad refs are refused
    gid = registry.create_collection("神经")
    assert c.post(f"/api/projects/{prj}/link", json={"csrf": tok, "kind": "collection", "ref": gid}).json()["ok"]
    assert c.post(f"/api/projects/{prj}/link", json={"csrf": tok, "kind": "paper", "ref": 99999}).json()["ok"] is False
    assert c.post(f"/api/projects/{prj}/link", json={"csrf": tok, "kind": "bogus", "ref": 1}).json()["ok"] is False
    # jots link to the project and show on its page; the [[ menu offers projects
    link = projects.overview(config, registry, prj)["link_text"]
    j = notecards.save_jot(config.knowledge_dir, None, f"想法 {link}", finish=True)
    page = c.get(f"/project/{prj}").text
    assert "交感神经是否激活星状细胞？" in page and f"/notes#jot-{j['id']}" in page and "神经信号是否驱动纤维化" in page
    assert any(s["kind"] == "project" for s in c.get("/api/link-suggest?q=肝纤维化").json())
    assert f'href="/project/{prj}"' in c.get("/notes").text  # the jot's chip and the rendered link
    assert "肝纤维化 神经免疫" in c.get("/projects").text
    # the paper panel lists its project
    assert f'href="/project/{prj}"' in c.get(f"/paper/{pid}/panel").text
    # a project is a scope for Q&A and squads
    assert qa.scope_paper_ids(registry, f"p:{prj}") == [pid]
    assert teams.valid_scope(registry, f"p:{prj}") and teams.scope_ids(registry, f"p:{prj}") == [pid]
    assert any(v == f"p:{prj}" for v, _ in teams.scope_options(registry))
    assert f'value="p:{prj}"' in c.get(f"/qa?scope=p:{prj}").text
    # rename, archive, delete: only the project goes; the question and the jot stay
    assert c.post(f"/api/projects/{prj}", json={"csrf": tok, "name": "新名字", "status": "archived"}).json()["ok"]
    assert projects.all_projects(registry) == [] and projects.all_projects(registry, include_archived=True)[0]["name"] == "新名字"
    assert c.post(f"/api/projects/{prj}/delete", json={"csrf": tok}).json()["ok"]
    assert projects.get(registry, prj) is None and registry.one("SELECT count(*) AS n FROM project_links")["n"] == 0
    assert evidence.questions(registry) and notecards.get_jot(config.knowledge_dir, j["id"])
    assert c.get(f"/project/{prj}").status_code == 404
    assert c.post("/api/projects", json={"csrf": "bad", "name": "x"}).status_code == 403


def test_paper_menu_matches_project_membership_and_skips_full_project_scans(config, registry, monkeypatch):
    from .test_web import client

    web = client(config, registry)
    first, second, other = (registry.create_paper(title=str(i), status="done") for i in range(3))
    group = registry.create_collection("Root")
    nested = registry.create_collection("Leaf", group)
    registry.add_to_collection(nested, [first, second])
    field = registry.execute("INSERT INTO fields(slug,name_zh,axis,status) VALUES ('omics','组学','topic','active')").lastrowid
    registry.set_paper_field(first, field, status="accepted")
    registry.set_paper_field(second, field, status="rejected")
    question = evidence.create_question(registry, "Why?")
    _entry(registry, question, second, "supports", "Evidence")
    handles = []
    for kind, ref in [("paper", f"00{other}"), ("collection", group), ("field", "omics"), ("question", question)]:
        project = projects.create(registry, kind)
        projects.link(registry, project, kind, ref)
        handles.append(project)
    archived = projects.create(registry, "Archived")
    projects.link(registry, archived, "paper", first)
    projects.update(registry, archived, status="archived")
    for pid, status, trial in [(first, "done", 0), (second, "done", 0), (other, "new", 0), (first, "new", 0),
                               (first, "done", 1), (second, "ignored", 0)]:
        registry.update_paper(pid, status=status, trial=trial)
        menu = projects.paper_menu(registry, registry.get_paper(pid))
        expected = {p for p in handles if pid in projects.paper_ids(registry, p)}
        assert {p["id"] for p in menu["pprojects"]} == expected
        assert {p["id"] for p in menu["all_projects"]} == set(handles) - expected
    monkeypatch.setattr(projects, "paper_ids", lambda *_: 1 / 0)
    monkeypatch.setattr(registry, "collections", lambda: 1 / 0)
    assert web.get(f"/paper/{other}/panel?compact=true").status_code == 200
