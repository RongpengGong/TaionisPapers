"""Local multi-paper reader. Resolve PDFs from library IDs, never from client paths."""
from __future__ import annotations

import json
import secrets
import threading

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from .. import reading_workspace, study, study_qa
from ..llm import BudgetExceeded, LLMError, LLMNotConfigured

_PRIVATE = {"Cache-Control": "no-store"}


def mount_study(app, config, registry, pipeline, render, csrf_token, pdf_file, reader_key, workspace_key, busy):
    asking = threading.Lock()

    def check(request, body):
        token = body.get("csrf")
        if (request.state.remote or not isinstance(token, str)
                or not secrets.compare_digest(token.encode(), csrf_token.encode())):
            raise HTTPException(403, "Reload the library")

    def selection(values):
        try:
            return study.select(registry, values, pdf_file, reader_key)
        except ValueError:
            raise HTTPException(400, "Invalid selection") from None

    def checked(request, body):
        check(request, body)
        papers = selection(body.get("ids"))
        if not papers or body.get("keys") != {str(p.pid): p.key for p in papers}:
            raise HTTPException(409, "Selection changed")
        return papers

    @app.get("/study", response_class=HTMLResponse)
    def workspace(request: Request, ids: str = ""):
        if request.state.remote:
            raise HTTPException(403)
        values = ids.split(",") if ids else []
        selected = selection(values) if values else []
        response = render(request, "study.html", workspace_key=workspace_key,
                          study_papers=[p.summary() for p in selected], removed=len(set(values)) - len(selected))
        response.headers.update(_PRIVATE)
        return response

    @app.post("/api/study/workspace")
    def store(request: Request, body: dict):
        check(request, body)
        if not hasattr(app.state, "desktop_quit"):
            raise HTTPException(403)
        try:
            reading_workspace.save(config, body.get("state"))
        except ValueError:
            raise HTTPException(400) from None
        except OSError:
            raise HTTPException(503) from None
        return {"ok": True}

    @app.post("/api/study/compare")
    def compare(request: Request, body: dict):
        papers = checked(request, body)
        try:
            return JSONResponse(study.compare(registry, papers), headers=_PRIVATE)
        except study.Changed:
            raise HTTPException(409) from None

    @app.post("/api/study/search")
    def search(request: Request, body: dict):
        papers = checked(request, body)
        try:
            terms = study.search_terms(body.get("q"))
        except ValueError:
            raise HTTPException(400) from None

        def results():
            try:
                for frame in study.search(registry, papers, terms):
                    yield json.dumps(frame, ensure_ascii=False, separators=(",", ":")) + "\n"
            except Exception:
                # A broken stream must not be interpreted as a complete set of matches.
                yield '{"error":"search"}\n'

        return StreamingResponse(results(), media_type="application/x-ndjson", headers=_PRIVATE)

    @app.post("/api/study/locate")
    def locate(request: Request, body: dict):
        papers = checked(request, body)
        if len(papers) != 1:
            raise HTTPException(400)
        try:
            data = study.locate(registry, papers[0], body.get("revision"), body.get("page"), body.get("quote"),
                                body.get("q", ""))
            return JSONResponse(data, headers=_PRIVATE)
        except (study.Changed, OSError):
            raise HTTPException(409) from None
        except (ValueError, RuntimeError, IndexError):
            raise HTTPException(400) from None

    @app.post("/api/study/ask")
    def ask(request: Request, body: dict):
        papers = checked(request, body)
        if not config.model_ready():
            raise HTTPException(412, "Model unavailable")
        if not asking.acquire(blocking=False):
            raise HTTPException(429)
        busy.add("study-qa")
        try:
            result = study_qa.ask(registry, papers, body.get("question"), body.get("keywords", ""),
                                  config.content_language, pipeline.llm, lambda: selection(body["ids"]))
            return JSONResponse(result, headers=_PRIVATE)
        except study.Changed:
            raise HTTPException(409) from None
        except ValueError:
            raise HTTPException(400) from None
        except LLMNotConfigured:
            raise HTTPException(412) from None
        except BudgetExceeded:
            raise HTTPException(402) from None
        except LLMError:
            raise HTTPException(422, "Unverified answer") from None
        except Exception:
            # Provider errors can contain private text or credentials.
            raise HTTPException(502, "Provider error") from None
        finally:
            busy.discard("study-qa")
            asking.release()
