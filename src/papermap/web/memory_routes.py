"""Research memory is desktop-only, including model calls that read the vault."""
from __future__ import annotations

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse

from .. import i18n
from .. import research_memory as memory
from .. import research_review as review


def mount_memory(app, config, db, pipeline, render, csrf_check, csrf):
    review.recover(db)

    def check(data):
        csrf_check(str(data.get("csrf", "")), csrf)

    def problem(message):
        return JSONResponse({"ok": False, "message": i18n.translate(i18n.config_language(config), str(message))},
                            status_code=400)

    @app.get("/memory", response_class=HTMLResponse)
    def memory_home(request: Request, project: int | None = None):
        available = db.query("SELECT id,name FROM research_projects WHERE status='active' ORDER BY updated_at DESC")
        pid = project if project is not None else (available[0]["id"] if available else 0)
        if pid and not any(p["id"] == pid for p in available):
            pid = 0
        return render(request, "memory.html", projects=available, project_id=pid)

    @app.get("/api/memory")
    def memories(project: int = 0, layer: str = "", q: str = "", question: int = 0, archived: bool = False,
                 offset: int = 0, limit: int = 36):
        try:
            return dict(ok=True, **memory.listing(db, project, query=q, layer=layer, archived=archived,
                                                  question=question, limit=limit, offset=offset))
        except ValueError as exc:
            return problem(exc)

    @app.get("/api/memory/detail")
    def memory_detail(project: int, key: str, archived: bool = False):
        try:
            return {"ok": True, "item": memory.detail(config, db, project, key, archived=archived)}
        except ValueError as exc:
            return problem(exc)

    @app.post("/api/memory")
    def save_memory(body: dict):
        check(body)
        try:
            return {"ok": True, "key": memory.change(db, body.get("project"), body)}
        except ValueError as exc:
            return problem(exc)

    @app.post("/api/memory/ask")
    def ask_memory(body: dict):
        check(body)
        try:
            r = memory.ask(config, db, pipeline.llm, body.get("project"), body)
            return {"ok": True, "id": r["id"], "sources": len(r["sources"])}
        except ValueError as exc:
            return problem(exc)
        except Exception:  # noqa: BLE001 - model errors may contain private provider URLs
            return problem("回答未完成，请检查模型设置和连接。")

    @app.get("/api/memory/papers")
    def paper_list(project: int, q: str = ""):
        try:
            return {"ok": True, "papers": memory.papers(db, project, q)}
        except ValueError as exc:
            return problem(exc)

    @app.post("/api/memory/project")
    def create_project(body: dict):
        check(body)
        try:
            return {"ok": True, "id": memory.start_project(db, body)}
        except ValueError as exc:
            return problem(exc)

    @app.post("/api/memory/transcript")
    def excerpt(body: dict):
        check(body)
        pid = body.get("project")
        try:
            if body.get("action") == "save":
                return {"ok": True, "key": memory.save_excerpt(config, db, pid, body)}
            if body.get("action") == "original":
                return {"ok": True, "item": memory.original(config, db, pid, body.get("key"))}
            return {"ok": True, "items": memory.transcript(
                config, db, pid, body.get("paper"), body.get("token", ""))}
        except (OSError, ValueError):
            return problem("原始来源已变化或不可用，请重新核对。")

    @app.post("/api/memory/review")
    def review_action(body: dict):
        check(body)
        pid, qid = body.get("project"), body.get("question")
        rid, action = body.get("id"), body.get("action")
        try:
            if action == "preview":
                plan = review.preview(config, db, pid, qid, body.get("selection", []))
                return dict(ok=True, plan=plan, recent=review.recent(db, pid, qid))
            if action == "start":
                rid, created = review.create(config, db, body)
                if created:
                    review.schedule(config, db, pipeline.llm, pid, rid)
                return dict(ok=True, id=rid)
            if action == "retry":
                review.schedule(config, db, pipeline.llm, pid, rid, retry=body)
                return dict(ok=True, id=rid)
            if action == "status":
                # A worker can finish while status rechecks the PDF sources. Keep
                # polling once more if the step snapshot may predate completion.
                active = review.active(db, rid)
                state = review.status(config, db, pid, rid)
                return dict(ok=True, review=state, running=active or review.active(db, rid))
            if action == "remove" and body.get("confirmed") is True:
                review._review(db, pid, rid)
                if review.active(db, rid):
                    raise ValueError(review.BUSY)
                db.execute("DELETE FROM research_reviews WHERE id=? AND project_id=?", (rid, pid))
                return dict(ok=True)
            raise ValueError(review.CHANGED)
        except (ValueError, OSError):
            return problem(review.CHANGED)
