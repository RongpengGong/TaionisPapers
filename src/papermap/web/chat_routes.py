"""Per-paper AI discussion next to the PDF: chat, end-of-discussion summary, write to notes."""
from __future__ import annotations

import contextvars
import json
import logging
import threading
import time
from typing import Literal

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from .. import chat, library, notecards, search
from ..kb_writer import editable_part
from ..llm import BudgetExceeded, LLMNotConfigured


log = logging.getLogger(__name__)
MAX_SHOWN = 15
REDRAW_S = 0.12  # an answer being written is redrawn at most this often
ChatPart = Literal["all", "history", "models", "archive"]


def mount_chat(app, config, registry, pipeline, md_html, json_body, pdf_file, background, kb_notes_path, tr=lambda s: s):
    def models():
        """The picker's labels ("主模型 · ChatGPT 订阅 · gpt-x") in the interface language."""
        return [{**m, "label": " · ".join(tr(part) for part in m["label"].split(" · "))} for m in chat.model_choices(config)]

    def paper(paper_id: int):
        row = registry.get_paper(paper_id)
        if row is None or not row["kb_path"] or row["kb_path"].count("/") < 2:
            raise HTTPException(404)
        card = config.knowledge_dir / row["kb_path"]
        return row, card

    from .paper_talk_routes import mount_paper_talk

    group = mount_paper_talk(app, config, registry, pipeline, md_html, json_body, tr)

    def render(m: dict, paper_id: int = 0) -> dict:
        out = {k: m.get(k) for k in ("role", "content", "model", "at", "quote", "page", "run_id", "squad_to", "turn", "id")}
        if m.get("figure"):
            out["figure"] = m["figure"]
        if m.get("assistant"):  # an instruction the AI carried out: its navigation and operation sheet
            out["assistant"] = True
            out["open"] = m.get("open")
            if m.get("sheet_id"):
                try:
                    out["sheet"] = app.state.assistant_sheet(m["sheet_id"])
                except Exception:  # noqa: BLE001 - a sheet from an older database
                    out["sheet"] = None
        out["html"] = chat.page_links(md_html(m["content"])) if m["role"] == "assistant" else ""
        if paper_id:
            out.update(group.dress(paper_id, m))
        return out

    def archived(data: dict, paper_id: int = 0) -> list[dict]:
        out = []
        for a in (data.get("archive") or [])[:MAX_SHOWN]:
            first = next((m["content"] for m in a["messages"] if m["role"] == "user"), "")
            out.append({"ended_at": a["ended_at"], "first": first[:80], "n": sum(m["role"] == "user" for m in a["messages"]),
                        "summary_html": md_html(a["summary"]) if a.get("summary") else "",
                        "messages": [render(m, paper_id) for m in a["messages"]]})
        return out

    def error(exc: Exception) -> dict:
        if isinstance(exc, (ValueError, LLMNotConfigured, BudgetExceeded)):
            return {"ok": False, "message": tr(str(exc))}
        return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:300]}"}

    def finished(r: dict) -> dict:
        if r.get("stopped"):
            return {"ok": False, "stopped": True}
        return {"ok": True, "user": render(r["user"]), "reply": render(r["reply"])}

    async def answer(run, live: bool):
        """``run(on_text)`` is one chat turn. ``live`` sends the answer while it is written, one JSON
        object per line: {"html", "drawing"} for the text so far, then the usual result as {"done"}.
        The turn goes on (and is saved) even if the page is left meanwhile."""
        if not live:
            try:
                return finished(await run_in_threadpool(run, None))
            except Exception as exc:  # noqa: BLE001 - shown in the chat, never crashes the app
                return error(exc)
        ready = threading.Condition()
        state = {"text": None, "done": None}

        def put(name, value):
            with ready:
                state[name] = value
                ready.notify()

        def work():
            try:
                out = finished(run(lambda text: put("text", text)))
            except Exception as exc:  # noqa: BLE001
                out = error(exc)
            put("done", out)

        context = contextvars.copy_context()
        if not registry.start_worker(lambda: context.run(work), "chat-answer"):
            raise HTTPException(503)

        def feed():
            line = lambda data: json.dumps(data, ensure_ascii=False) + "\n"  # noqa: E731
            while True:
                with ready:
                    ready.wait_for(lambda: state["done"] is not None or state["text"] is not None)
                    text, state["text"], done = state["text"], None, state["done"]
                if done is not None:
                    yield line({"done": done})
                    return
                try:
                    shown, drawing = chat.unfinished(text)
                    yield line({"html": chat.page_links(md_html(shown)), "drawing": drawing})
                except Exception:  # noqa: BLE001 - half a Markdown table or the like: the next redraw has more
                    log.debug("partial answer not drawn", exc_info=True)
                time.sleep(REDRAW_S)

        return StreamingResponse(feed(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})

    def read_chat(store, part: ChatPart, paper_id: int = 0):
        # A picker refresh never opens the transcript, and archiving never needs a provider lookup.
        if part == "models":
            return {"ok": True, "models": models()}
        data = chat.load(store)
        if part == "archive":
            return {"ok": True, "archive": archived(data, paper_id)}
        # Rendering a saved conversation must not wait on a subscription CLI or
        # network catalog. Keep the original combined response for older clients.
        history = {"ok": True, "messages": [render(m, paper_id) for m in chat.number(data)["messages"]],
                   "group": group.state(paper_id) if paper_id else None, "model": data.get("model") or "main",
                   "effort": data.get("effort") or "", "archive": archived(data, paper_id)}
        if part == "all":
            history["models"] = models()
        return history

    @app.get("/api/paper/{paper_id}/chat")
    def chat_get(paper_id: int, part: ChatPart = "all"):
        _, card = paper(paper_id)
        return read_chat(chat.chat_path(card), part, paper_id)

    @app.post("/api/paper/{paper_id}/chat")
    async def chat_send(paper_id: int, request: Request):
        body = await json_body(request)
        row, card = paper(paper_id)
        notes_p = library.notes_path(config.knowledge_dir, row["kb_path"])
        notes = notecards.plain(notes_p.read_text("utf-8")) if notes_p.exists() else ""
        card_text = editable_part(card.read_text("utf-8"), config.output_language) if card.exists() else ""
        page = body.get("page")
        pdf = pdf_file(row)
        return await answer(lambda on_text: chat.send(
            config, registry, pipeline.llm, paper_id, card, pdf, notes, card_text,
            str(body.get("text", "")), str(body.get("model") or "main"), str(body.get("quote") or ""),
            int(page) if str(page or "").isdigit() else None, str(body.get("effort") or ""),
            figure_id=body.get("figure_id"), figure_revision=body.get("figure_revision"),
            turn=str(body.get("turn") or ""), on_text=on_text), body.get("stream") is True)

    def stop_turn(store, body: dict) -> dict:
        try:
            return {"ok": True, "state": chat.stop(store, str(body.get("turn") or ""))}
        except ValueError as exc:
            return {"ok": False, "message": tr(str(exc))}

    def retract_turn(store, body: dict) -> dict:
        try:
            return {"ok": True, **chat.retract(store, str(body.get("at") or ""), str(body.get("turn") or ""))}
        except ValueError as exc:
            return {"ok": False, "message": tr(str(exc))}

    @app.post("/api/paper/{paper_id}/chat/stop")
    async def chat_stop(paper_id: int, request: Request):
        """The reader stopped a question that is still being answered (or just was)."""
        body = await json_body(request)
        _, card = paper(paper_id)
        return stop_turn(chat.chat_path(card), body)

    @app.post("/api/paper/{paper_id}/chat/retract")
    async def chat_retract(paper_id: int, request: Request):
        """Edit a sent question: it and what follows leave the conversation; the text goes back to the input."""
        body = await json_body(request)
        _, card = paper(paper_id)
        group.halt(paper_id)
        return retract_turn(chat.chat_path(card), body)

    @app.post("/api/paper/{paper_id}/chat/summary")
    async def chat_summary(paper_id: int, request: Request):
        body = await json_body(request)
        row, card = paper(paper_id)
        group.halt(paper_id)
        try:
            text = await run_in_threadpool(chat.summarize, config, pipeline.llm, chat.chat_path(card), row["title"] or "",
                                           str(body.get("model") or "main"), paper_id, str(body.get("effort") or ""))
        except Exception as exc:  # noqa: BLE001
            return error(exc)
        return {"ok": True, "text": text}

    @app.post("/api/paper/{paper_id}/chat/notes")
    async def chat_to_notes(paper_id: int, request: Request):
        """Only on the user's click: append the (edited) summary to their notes."""
        body = await json_body(request)
        row, card = paper(paper_id)
        try:
            notes = chat.append_to_notes(config, library.notes_path(config.knowledge_dir, row["kb_path"]),
                                         str(body.get("text", "")))
        except ValueError as exc:
            return {"ok": False, "message": tr(str(exc))}
        if body.get("clear"):
            chat.clear(chat.chat_path(card))
        background("notes-index", search.index_notes, config.knowledge_dir, registry, paper_id)
        return {"ok": True, "notes": notes}

    @app.post("/api/paper/{paper_id}/chat/clear")
    async def chat_clear(paper_id: int, request: Request):
        await json_body(request)
        _, card = paper(paper_id)
        group.halt(paper_id)
        chat.clear(chat.chat_path(card))
        return {"ok": True}

    # ---------------------------------------------------------------- any other page
    def page_key(value) -> str:
        key = str(value or "").split("?")[0].split("#")[0][:200]
        if not key.startswith("/"):
            raise HTTPException(400)
        return key

    @app.get("/api/page-chat")
    def page_chat_get(key: str, part: ChatPart = "all"):
        return read_chat(chat.page_store(config.data_dir, page_key(key)), part)

    @app.post("/api/page-chat")
    async def page_chat_send(request: Request):
        body = await json_body(request)
        key = page_key(body.get("key"))
        system = chat.page_system(config, registry, str(body.get("title") or "")[:200], key, str(body.get("page_text") or ""))
        return await answer(lambda on_text: chat.converse(
            config, pipeline.llm, chat.page_store(config.data_dir, key), system, str(body.get("text", "")),
            str(body.get("model") or "main"), str(body.get("quote") or ""), None, None, str(body.get("effort") or ""),
            turn=str(body.get("turn") or ""), on_text=on_text), body.get("stream") is True)

    @app.post("/api/page-chat/stop")
    async def page_chat_stop(request: Request):
        body = await json_body(request)
        return stop_turn(chat.page_store(config.data_dir, page_key(body.get("key"))), body)

    @app.post("/api/page-chat/retract")
    async def page_chat_retract(request: Request):
        body = await json_body(request)
        return retract_turn(chat.page_store(config.data_dir, page_key(body.get("key"))), body)

    @app.post("/api/page-chat/summary")
    async def page_chat_summary(request: Request):
        body = await json_body(request)
        key = page_key(body.get("key"))
        try:
            text = await run_in_threadpool(chat.summarize, config, pipeline.llm, chat.page_store(config.data_dir, key),
                                           str(body.get("title") or key), str(body.get("model") or "main"), None,
                                           str(body.get("effort") or ""))
        except Exception as exc:  # noqa: BLE001
            return error(exc)
        return {"ok": True, "text": text}

    @app.post("/api/page-chat/notes")
    async def page_chat_notes(request: Request):
        """Only on the user's click. Pages with a notes area get it there; others a new jot."""
        body = await json_body(request)
        key = page_key(body.get("key"))
        rel = str(body.get("rel") or "")
        try:
            if rel:
                chat.append_to_section(config, kb_notes_path(rel), str(body.get("text", "")))
                where = rel
            else:
                jot = chat.save_as_jot(config, str(body.get("title") or key)[:200], key, str(body.get("text", "")))
                where = "jot"
                jot_id = jot["id"] if jot else ""
        except ValueError as exc:
            return {"ok": False, "message": tr(str(exc))}
        pipeline.kb_commit(f"AI discussion notes for {key}")
        if body.get("clear"):
            chat.clear(chat.page_store(config.data_dir, key))
        out = {"ok": True, "where": where}
        if where == "jot":
            out["jot"] = jot_id
            out["url"] = f"/notes#jot-{jot_id}"
        return out

    @app.post("/api/page-chat/clear")
    async def page_chat_clear(request: Request):
        body = await json_body(request)
        chat.clear(chat.page_store(config.data_dir, page_key(body.get("key"))))
        return {"ok": True}
