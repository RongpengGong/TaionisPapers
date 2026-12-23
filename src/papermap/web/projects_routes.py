"""Research projects: the list (/projects), one project's page (/project/<id>) and their small API."""
from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse

from .. import evidence, i18n, projects


def mount_projects(app, config, registry, render, json_body, md_html):
    projects.ensure_schema(registry)

    def tr(message: str) -> str:
        return i18n.translate(i18n.config_language(config), str(message))

    def flat_groups():
        out = []

        def walk(nodes, depth=0):
            for g in nodes:
                out.append({"id": g["id"], "name": g["name"], "depth": depth})
                walk(g.get("children") or [], depth + 1)
        walk(registry.collection_tree())
        return out

    @app.get("/projects", response_class=HTMLResponse)
    def projects_page(request: Request, archived: int = 0):
        return render(request, "projects.html", projects=projects.all_projects(registry, include_archived=bool(archived)),
                      archived=bool(archived))

    @app.get("/project/{pid}", response_class=HTMLResponse)
    def project_page(request: Request, pid: int, page: int = 1):
        ov = projects.overview(config, registry, pid, page=page)
        if ov is None:
            raise HTTPException(404)
        linked_q = {q["id"] for q in ov["questions"]}
        linked_c = {g["id"] for g in ov["groups"]}
        linked_f = {f["slug"] for f in ov["fields"]}
        return render(request, "project.html", ov=ov, p=ov["project"], goal_html=md_html(ov["project"]["goal"] or ""),
                      all_questions=[q for q in evidence.questions(registry) if q["id"] not in linked_q],
                      all_groups=[g for g in flat_groups() if g["id"] not in linked_c],
                      all_fields=[f for f in registry.active_fields() if f["slug"] not in linked_f])

    @app.post("/api/projects")
    async def project_create(request: Request):
        body = await json_body(request)
        try:
            pid = projects.create(registry, body.get("name"), body.get("goal") or "")
        except ValueError as exc:
            return {"ok": False, "message": tr(str(exc))}
        return {"ok": True, "id": pid, "url": f"/project/{pid}"}

    @app.post("/api/projects/{pid}")
    async def project_update(pid: int, request: Request):
        body = await json_body(request)
        try:
            projects.update(registry, pid, name=body.get("name"), goal=body.get("goal"), status=body.get("status"))
        except ValueError as exc:
            return {"ok": False, "message": tr(str(exc))}
        return {"ok": True}

    @app.post("/api/projects/{pid}/link")
    async def project_link(pid: int, request: Request):
        body = await json_body(request)
        try:
            projects.link(registry, pid, str(body.get("kind") or ""), body.get("ref"), on=body.get("on", True) is not False)
        except ValueError as exc:
            return {"ok": False, "message": tr(str(exc))}
        return {"ok": True}

    @app.post("/api/projects/{pid}/question")
    async def project_new_question(pid: int, request: Request):
        """A new research question written on the project page, linked to the project."""
        body = await json_body(request)
        if projects.get(registry, pid) is None:
            return {"ok": False, "message": tr("这个项目不存在。")}
        try:
            qid = evidence.create_question(registry, body.get("title"))
            projects.link(registry, pid, "question", qid)
        except ValueError as exc:
            return {"ok": False, "message": tr(str(exc))}
        return {"ok": True, "id": qid}

    @app.post("/api/projects/{pid}/delete")
    async def project_delete(pid: int, request: Request):
        await json_body(request)
        if projects.get(registry, pid) is None:
            return {"ok": False}
        projects.delete(registry, pid)
        return {"ok": True}

    @app.get("/api/projects/paper-search")
    def project_paper_search(q: str = ""):
        like = f"%{q.strip()}%"
        rows = registry.query("SELECT id, title, first_author, year FROM papers WHERE status!='ignored' AND "
                              "(title LIKE ? OR first_author LIKE ? OR doi LIKE ?) ORDER BY id DESC LIMIT 12",
                              (like, like, like))
        return {"papers": [{"id": r["id"], "label": f"{r['first_author'] or '?'} {r['year'] or ''} · {r['title'] or ''}"}
                           for r in rows]}

    @app.get("/api/projects")
    def project_list():
        return {"projects": [{"id": p["id"], "name": p["name"]} for p in projects.all_projects(registry)]}
