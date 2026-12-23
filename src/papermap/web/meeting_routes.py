"""User-chaired discussions that reuse the computer's squad members and model roster."""

from __future__ import annotations

import json
import re
import socket
import threading
import zlib

import pymupdf
from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse

from uuid import uuid4
from . import meeting_materials
from .. import meeting_sync
from .. import chat, excluded_models
from ..registry import now_iso
from ..squad import models, teams


SPACES = {
    "weekly": ("周常复盘", "回顾本周进展，排定下周优先事项。", ("reader", "minutes")),
    "group": (
        "Group Meeting · 课题组会",
        "讨论课题进度、关键结果和下一步决策。",
        ("critic", "minutes"),
    ),
    "seminar": (
        "文献 Seminar",
        "围绕论文主张、主图和证据展开讨论。",
        ("reader", "figures", "opposition"),
    ),
    "design": ("实验设计讨论", "推敲对照、样本量和可行性。", ("replication", "critic")),
    "writing": (
        "论文写作会",
        "梳理论证、图序和待修改的段落。",
        ("writer", "comparison", "critic"),
    ),
    "general": ("自由讨论", "自定议题和参会成员。", ()),
}


FACES = 26  # static/avatars/01.svg … (drawn by packaging/avatars.py)


def face_of(name):
    return zlib.crc32(name.encode()) % FACES + 1


def mount_meetings(app, config, db, pipeline, render, json_body, tr, share_status, md_html=None):
    db.execute("""CREATE TABLE IF NOT EXISTS meetings(
        id INTEGER PRIMARY KEY, title TEXT NOT NULL, source TEXT NOT NULL, members TEXT NOT NULL,
        closed INTEGER NOT NULL DEFAULT 0, created TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS meeting_turns(
        id INTEGER PRIMARY KEY, room INTEGER NOT NULL REFERENCES meetings(id), speaker TEXT NOT NULL,
        model TEXT NOT NULL, text TEXT NOT NULL, created TEXT NOT NULL)""")
    db.execute(
        "CREATE INDEX IF NOT EXISTS meeting_turns_room ON meeting_turns(room,id)"
    )
    with db.transaction() as conn:
        meeting_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(meetings)")
        }
        if "space" not in meeting_columns:
            conn.execute(
                "ALTER TABLE meetings ADD COLUMN space TEXT NOT NULL DEFAULT 'general'"
            )
        for column in ("chair_model", "chair_effort"):
            if column not in meeting_columns:
                conn.execute(f"ALTER TABLE meetings ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        if "material_refs" not in meeting_columns:
            conn.execute("ALTER TABLE meetings ADD COLUMN material_refs TEXT NOT NULL DEFAULT '[]'")
        if "ended" not in meeting_columns:
            conn.execute(
                "ALTER TABLE meetings ADD COLUMN ended TEXT NOT NULL DEFAULT ''"
            )
        if "kind" not in {
            row["name"] for row in conn.execute("PRAGMA table_info(meeting_turns)")
        }:
            conn.execute(
                "ALTER TABLE meeting_turns ADD COLUMN kind TEXT NOT NULL DEFAULT 'speech'"
            )
            conn.execute(
                "UPDATE meeting_turns SET kind='summary' WHERE speaker='会议纪要'"
            )
    db.execute("CREATE TABLE IF NOT EXISTS meeting_faces(key TEXT PRIMARY KEY, face INTEGER NOT NULL)")
    meeting_sync.migrate(db)
    writing = set()
    closing = set()
    lock = threading.RLock()

    def access(request):
        if request.state.remote:
            share = share_status()
            if not (share.get("web") and share.get("processing")):
                raise HTTPException(403, "请在电脑上开启页面共享与生成授权。")

    roster_lock = threading.Lock()

    def roster(remote):
        with roster_lock:
            return models.roster(config, probe=True)

    def library():
        settings = models.settings(config)
        rows = [
            teams.member_view(db, k, settings, tr) for k in teams.builtin_members()
        ] + teams.agents(db)
        for row in rows:
            candidates = (
                excluded_models.candidates(config, row["models"])
                or (settings["roles"].get(row["base"]) or {}).get("candidates")
                or []
            )
            row["model"] = candidates[0]["model"] if candidates else "main"
            row["candidates"] = candidates
        return rows

    def room_data(rid):
        if not 0 < rid < 2**63:
            raise HTTPException(404, "找不到会议。")
        row = db.one("SELECT * FROM meetings WHERE id=?", (rid,))
        if not row or row["deleted"]:
            raise HTTPException(404, "找不到会议。")
        return cast.reseat({**dict(row), "members": json.loads(row["members"]), "material_refs": json.loads(row["material_refs"])})

    def turns(rid):
        return [
            dict(t)
            for t in db.query(
                "SELECT * FROM meeting_turns WHERE room=? ORDER BY id", (rid,)
            )
        ]

    from .. import meeting_images
    pictures = meeting_images.Pictures(config, db, pipeline)
    from .. import meeting_operate
    operator = meeting_operate.Operator(config, db, pipeline, tr)
    from .. import meeting_sources
    sources = meeting_sources.Sources(config, db, pipeline)

    def rendered(text, rid):
        return md_html(sources.linked(text, rid)) if md_html and text else ""

    def append(rid, speaker, model, text, kind="speech", images=(), attached=None):
        def write(kept=""):
            db.execute(
                "INSERT INTO meeting_turns(room,speaker,model,text,created,kind,images,attached) VALUES(?,?,?,?,?,?,?,?)",
                (rid, speaker, model, text, now_iso(), kind, kept, json.dumps(attached, ensure_ascii=False) if attached else ""),
            )

        if not images:
            return write()
        with lock:  # two messages never get the same picture number
            write(json.dumps(pictures.numbered(rid, images), ensure_ascii=False))

    async def received(rid, sent):
        """Pictures of the researcher's message, checked and stored."""
        if not sent:
            return []
        try:
            return [dict(file=pictures.keep(rid, png)) for png in await run_in_threadpool(pictures.decode, sent)]
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/meetings/{rid}/image/{name}")
    def meeting_image(request: Request, rid: int, name: str):
        access(request)
        room_data(rid)
        path = pictures.path(rid, name)
        if path is None:
            raise HTTPException(404, "找不到这张图片。")
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=31536000, immutable"})

    from ..meeting_chair import Chair, CITATIONS
    chair = Chair(config, db, pipeline, library, roster, room_data, turns, append, lock)
    app.state.active_meetings = lambda: tuple(chair.running.copy())
    chair.authorized = lambda: bool(share_status().get("processing") and share_status().get("web"))

    from ..meeting_work import MeetingWork
    work = MeetingWork(db, chair, room_data, turns, append, library, lock)
    chair.work = work

    from ..meeting_talk import HOST_NAME, NOTICE, Talk, is_user
    from .. import meeting_roster
    cast = meeting_roster.Roster(config, db, chair, room_data, turns)
    work.roster = cast
    talk = Talk(db, chair, work, pictures, operator, cast, sources)

    def faces(room):
        """Everyone's picture: the chosen one, or one picked by name and not yet taken in this room."""
        known = {r["key"]: r["face"] for r in db.query("SELECT key,face FROM meeting_faces")}
        chosen = {m["name"]: m.get("face") or known.get(m["key"]) for m in room["members"]}
        taken = {f for f in chosen.values() if f}
        for name in [n for n, f in chosen.items() if not f]:
            start = face_of(name) - 1
            chosen[name] = next((f for i in range(FACES) if (f := (start + i) % FACES + 1) not in taken), start + 1)
            taken.add(chosen[name])
        return chosen

    def card(turn):
        """A list to confirm, or somebody who could not answer, with what can still be done about it."""
        raw = json.loads(turn["attached"]) if turn.get("attached") else {}
        roster, failed = raw.get("roster"), raw.get("failed")
        if roster:
            looks = faces({"members": roster["members"]})
            people = cast.allowed(roster["members"]) if roster["status"] == "pending" else roster["members"]
            roster = {**{k: roster[k] for k in ("status", "opening")}, "members": [
                {"key": m["key"], "name": m["name"], "why": m.get("why", ""), "task": m.get("task", ""), "model": m["model"],
                 "effort": m.get("effort", ""), "face": looks[m["name"]]} for m in people]}
        if failed:
            failed = {k: failed.get(k) for k in ("key", "detail", "done")}
        return {"roster": roster, "failed": failed}

    # a paper's own conversation uses the same people, sources and cards (paper_talk_routes.py)
    app.state.meeting_kit = dict(library=library, roster=roster, sources=sources, faces=faces, face_of=face_of, card=card, edit_lock=threading.RLock())

    def bubble(turn, look_up=None):
        """How one record looks in the chat: whose side, colour, initial, rendered text."""
        who, text = turn["speaker"], turn["text"]
        if is_user(turn):
            look = "me"
        elif who in (NOTICE, "会议分工") or who == HOST_NAME and re.match("主持已暂停|已确认参会分工|正在根据议题", text):
            look = "sys"
        else:
            look = "host" if who == HOST_NAME else "them"
        extra = meeting_operate.attached(turn)
        quote = re.match(r"> ([^\n]+)\n+", text) if look == "me" else None
        rich = rendered(text, turn["room"]) if look in ("host", "them") else ""
        return {**turn, **card(turn), "quote": quote[1] if quote else "", "text": text[quote.end():] if quote else text, "look": look, "hue": zlib.crc32(who.encode()) % 360, "initial": who[:1], "html": rich,
                "images": [dict(i, src=f"/api/meetings/{turn['room']}/image/{i['file']}") for i in meeting_images.listed(turn)],
                "sheet": app.state.assistant_sheet(extra["sheet"]) if extra.get("sheet") else None, "open": extra.get("open"),
                "sources": sources.view(turn), "searched": extra.get("searched") or [],
                "face": (look_up or {}).get(who) or face_of(who) if look == "them" else 0}

    def chats(squads=False):
        """Every top-level meeting (and squad run) as a conversation, the latest activity first."""
        rows = db.query("""SELECT m.id,m.title,m.space,m.closed,m.created,t.speaker,t.model,t.kind,t.text,COALESCE(t.images,'') AS images,
            COALESCE(t.created,m.created) AS at FROM meetings m LEFT JOIN meeting_turns t ON t.id=
            (SELECT max(id) FROM meeting_turns WHERE room=m.id) WHERE m.deleted='' AND m.parent_id IS NULL
            ORDER BY at DESC,m.id DESC LIMIT 60""")
        found = []
        for r in rows:
            row = dict(r)
            text = re.sub(r"[#*_`>|\s]+", " ", meeting_sources.MARK.sub("", row.pop("text") or "")).strip()[:80]
            text = text or ("[" + tr("图片") + "]" if row["images"] else "")
            mine = bool(text) and is_user(row)
            found.append({**row, "last": text if mine or not text else f"{row['speaker']}：{text}",
                          "hue": zlib.crc32(row["title"].encode()) % 360, "busy": row["id"] in chair.running})
        if squads:
            found = sorted(found + app.state.squad_chats(), key=lambda r: r["at"], reverse=True)[:80]
        return found

    app.state.meeting_chats = lambda: chats(squads=True)

    @app.get("/api/meetings/trash")
    def meeting_trash(request: Request):
        """Deleted meetings and squad runs that can come back (a child meeting returns with its parent)."""
        if request.state.remote:
            raise HTTPException(403)
        rows = db.query("SELECT id,title FROM meetings WHERE deleted!='' AND NOT EXISTS (SELECT 1 FROM meetings p WHERE "
                        "p.id=meetings.parent_id AND p.deleted=meetings.deleted) ORDER BY id DESC LIMIT 60")
        return {"rows": [{**dict(r), "squad": False} for r in rows] + app.state.squad_trash()}

    @app.get("/api/meetings/{rid}/children")
    def child_count(request: Request, rid: int):
        if request.state.remote:
            raise HTTPException(403)
        room_data(rid)
        return {"children": bool(db.one("SELECT 1 FROM meetings WHERE parent_id=? AND deleted=''", (rid,)))}

    @app.post("/api/meetings/{rid}/work/{action}")
    async def meeting_work(request: Request, rid: int, action: str):
        if request.state.remote:
            raise HTTPException(403)
        data = await json_body(request)
        try:
            return await run_in_threadpool(work.action, rid, action, data)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/meeting-account/{action}")
    async def computer_account(request: Request, action: str):
        access(request)
        await json_body(request)
        from ..antigravity_cli import get_cli

        client = get_cli(config.data_dir)
        if action == "status":
            state = await run_in_threadpool(client.status, refresh=True)
            models.forget()
        elif action == "login":
            state = await run_in_threadpool(client.start_login)
        else:
            raise HTTPException(404)
        return {
            "ready": bool(state.get("ready")),
            "computer": socket.gethostname(),
            "message": state.get("message", ""),
            "ok": state.get("ok", True),
        }

    @app.get("/meetings")
    async def meetings_page(
        request: Request, paper: int = 0, accounts: bool = False, space: str = "", topic: str = ""
    ):
        access(request)
        if space and space not in SPACES:
            raise HTTPException(404, "会议室不存在。")
        selected_paper = db.get_paper(paper) if 0 < paper < 2**63 else None
        return render(
            request,
            "meetings.html",
            room=None,
            home=not space and not accounts and not request.state.remote,  # the phone keeps the page with rooms
            spaces=SPACES,
            space=space,
            chats=chats(squads=not request.state.remote) if not space else [],
            squads=app.state.squad_choices() if not request.state.remote else {},
            topic=topic[:500],
            counts={
                r["space"]: r["n"]
                for r in db.query(
                    "SELECT space,count(*) AS n FROM meetings WHERE deleted='' AND parent_id IS NULL GROUP BY space"
                )
            },
            meeting_rows=db.query(
                "SELECT id,title,closed,created FROM meetings WHERE space=? AND deleted='' AND parent_id IS NULL ORDER BY created DESC,id DESC",
                (space,),
            ),
            trash=db.query("SELECT id,title FROM meetings WHERE space=? AND deleted!='' AND NOT EXISTS "
                           "(SELECT 1 FROM meetings p WHERE p.id=meetings.parent_id AND p.deleted=meetings.deleted)", (space,)) if not request.state.remote else [],
            members=library() if space else [],
            accounts=accounts,
            options=await run_in_threadpool(roster, request.state.remote)
            if space and request.state.remote
            else [],
            paper=paper,
            initial_material=meeting_materials.paper_ref(selected_paper) if selected_paper and selected_paper["status"] != "ignored" else None,
            papers=db.query(
                "SELECT id,title FROM papers WHERE status='done' ORDER BY id DESC"
            )
            if space and request.state.remote
            else [],
        )

    @app.get("/api/meetings/materials")
    def materials(request: Request, kind: str, q: str = "", group: str = "", offset: int = 0):
        if request.state.remote:
            raise HTTPException(403)
        return meeting_materials.search(config, db, kind, q, group, offset)

    @app.get("/api/meetings/models")
    def meeting_models(request: Request):
        access(request)
        return [{"key": m["key"], "label": m["label"], "efforts": m.get("efforts") or [],
                 "billing": m["billing"], "provider": m["provider"]} for m in roster(request.state.remote)]

    @app.get("/api/meetings/people")
    def meeting_people(request: Request):
        access(request)
        return [{"key": m["key"], "name": m["name"], "about": m.get("description", "")} for m in library()]

    @app.get("/meetings/{rid}")
    def meeting_page(request: Request, rid: int):
        access(request)
        room = room_data(rid)
        history, looks = turns(rid), faces(room)
        summary = next(
            (t["text"] for t in reversed(history) if t["kind"] == "summary"), ""
        )
        return render(
            request,
            "meetings.html",
            room=room,
            roll=roll(room),
            work=work.view(rid) if not request.state.remote else {},
            candidates=library() if not request.state.remote else [],
            turns=[bubble(t, looks) for t in history],
            face_count=FACES,
            chats=chats(squads=not request.state.remote),
            summary=summary,
            summary_html=rendered(summary, rid),
            spaces=SPACES,
        )

    def roll(room):
        """The member list beside the chat, in the colours of the bubbles."""
        looks = faces(room)
        known = {r["key"]: r.get("description") for r in library()}
        return [{"key": m["key"], "name": m["name"], "task": m.get("task") or m.get("duty", ""),
                 "about": m.get("why") or known.get(m["key"]) or m.get("task") or m.get("duty", ""),
                 "model": m["model"], "effort": m.get("effort", ""), "face": looks[m["name"]],
                 "hue": zlib.crc32(m["name"].encode()) % 360} for m in room["members"]]

    @app.post("/api/meetings/{rid}/member")
    async def change_member(request: Request, rid: int):
        """What a right click on a member offers: another model, another face, leaving the meeting."""
        if request.state.remote:
            raise HTTPException(403)
        data = await json_body(request)
        key, action = data.get("key"), data.get("action")
        label = ""
        if action == "model":
            options = {r["key"]: r for r in await run_in_threadpool(roster, False)}
            option, effort = options.get(data.get("model")), data.get("effort") or ""
            if option is None:
                raise HTTPException(400, "请选择可用的模型。")
            if effort and effort not in (option.get("efforts") or []):
                raise HTTPException(400, "这个模型不支持所选的推理强度")
            label = option["label"]
        with lock:
            room = room_data(rid)
            if room["owner"] and action != "face":
                raise HTTPException(400, "请从承办设备处理。")
            member = next((m for m in room["members"] if m["key"] == key), None)
            if key == "" and action == "model":  # the host
                db.execute("UPDATE meetings SET chair_model=?,chair_effort=? WHERE id=?", (data["model"], effort, rid))
                append(rid, NOTICE, "", f"{HOST_NAME} 改用 {label}", "chair")
                return {"ok": True}
            if member is None:
                raise HTTPException(404, "找不到这位成员。")
            if action == "model":
                member.update(model=data["model"], effort=effort)
                append(rid, NOTICE, "", f"{member['name']} 改用 {label}", "chair")
            elif action == "face":
                face = data.get("face")
                if type(face) is not int or not 1 <= face <= FACES:
                    raise HTTPException(400, "没有这个头像。")
                member["face"] = face
                if not member["key"].startswith("guest-"):  # the same person looks the same in the next meeting
                    db.execute("INSERT INTO meeting_faces(key,face) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET face=excluded.face",
                               (member["key"], face))
            elif action == "remove":
                if len(room["members"]) < 2:
                    raise HTTPException(400, "会议里至少留一位成员。")
                room["members"].remove(member)
                append(rid, NOTICE, "", f"你把 {member['name']} 移出了会议", "chair")
            else:
                raise HTTPException(400, "未知操作。")
            db.execute("UPDATE meetings SET members=? WHERE id=?", (json.dumps(room["members"], ensure_ascii=False), rid))
        return {"ok": True}

    @app.post("/api/meetings/{rid}/roster")
    async def roster_card(request: Request, rid: int):
        """The list of members in the chat: change it, start with it, or answer an invitation."""
        if request.state.remote:
            raise HTTPException(403)
        data = await json_body(request)
        op = data.get("op")
        if op in ("model", "add"):
            await run_in_threadpool(roster, False)  # may look at the subscriptions: not inside the lock
        with lock:
            if room_data(rid)["closed"]:
                raise HTTPException(409, "会议已结束")
            turn = next((t for t in turns(rid) if t["id"] == data.get("turn")), None)
            if turn is None:
                raise HTTPException(404, "找不到这条消息。")
            if op == "retry":
                talk.retry(rid, turn, False)
            elif op in ("start", "decline"):
                found = meeting_roster.attached(turn)
                if not found or found["status"] != "pending" or op == "decline" and found["opening"]:
                    raise HTTPException(409, "这份名单已经更新，请看最新的一份。")
                talk.answer(rid, turn, op == "start", False)
            else:
                try:
                    cast.edit(rid, turn["id"], op, data)
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from exc
        return {"ok": True}

    @app.get("/api/meetings/{rid}/updates")
    def updates(request: Request, rid: int, after: int = 0):
        access(request)
        active = rid in chair.running  # before the messages: "not active" must mean they are all here
        room = room_data(rid)
        changes = [
            dict(t)
            for t in db.query(
                "SELECT * FROM meeting_turns WHERE room=? AND id>? ORDER BY id",
                (rid, after),
            )
        ]
        jobs = db.query(
            "SELECT done,error FROM meeting_requests WHERE room=? ORDER BY done,rowid DESC LIMIT 1",
            (rid,),
        )
        now = talk.status(rid)
        if now:
            now["hue"] = zlib.crc32(now["who"].encode()) % 360
            text, now["drawing"] = chat.unfinished(meeting_images.while_writing(meeting_sources.visible(now.pop("text"))))
            now["html"] = md_html(text) if md_html and text else text
        looks = faces(room)
        if now:
            now["face"] = (looks.get(now["who"]) or face_of(now["who"])) if now["key"] else 0
        return {
            "turns": [{**bubble(t), "html": rendered(t["text"], rid)} if md_html and t["kind"] == "summary" else bubble(t, looks)
                      for t in changes],
            "now": now,
            "cards": [{"id": t["id"], **card(t)} for t in turns(rid) if t["attached"] and ('"roster"' in t["attached"] or '"failed"' in t["attached"])],
            "active": active,
            "closed": bool(room["closed"]),
            "members": [(m["key"],m["name"]) for m in room["members"]],
            **({"assignments": roll(room), "host": {"model": talk.model(room), "effort": room["chair_effort"]},
                "chairActive": active,
                "branches": work.branches(work.lineage(rid)[-1]["id"])} if not request.state.remote else {}),
            "processing": (
                "等待承办手机打开会议室处理"
                if not jobs[0]["done"]
                else jobs[0]["error"]
            )
            if jobs
            else "",
        }

    @app.post("/api/meetings/{rid}/collect")
    async def collect_work(request: Request, rid: int):
        """An outside work cited in the chat goes to the trial area, on the researcher's click."""
        if request.state.remote:
            raise HTTPException(403)
        data = await json_body(request)
        room_data(rid)
        work_id = data.get("work")
        if not isinstance(work_id, int) or isinstance(work_id, bool) or not 0 < work_id < 2**63:
            raise HTTPException(400, "找不到这篇文献。")
        try:
            return await run_in_threadpool(sources.collect, rid, work_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    def paper_source(paper_id):
        try:
            pid = int(paper_id)
            row = db.get_paper(pid)
            if not row or row["status"] == "ignored":
                raise ValueError("paper unavailable")
            parts = []
            if row["kb_path"]:
                card = config.knowledge_dir / row["kb_path"]
                if card.is_file() and card.resolve().is_relative_to(config.knowledge_dir.resolve()):
                    with card.open(encoding="utf-8") as stream:
                        parts.append(stream.read(6000))
            pdf = pipeline.pdf_for(pid)
            if pdf:
                with pymupdf.open(pdf) as document:
                    remaining = 24000
                    for i, page in enumerate(document):
                        excerpt = page.get_text()[:min(6000, remaining)].strip()
                        if excerpt:
                            parts.append(f"[p.{i + 1}] {excerpt}")
                            remaining -= len(excerpt)
                        if not remaining:
                            break
            if not any(parts):
                raise ValueError("no readable text")
            return "\n".join(parts)
        except (TypeError, ValueError, OverflowError, OSError, RuntimeError) as err:
            raise HTTPException(400, "这篇论文的材料暂时无法读取。") from err

    async def prepare_materials(data, remote):
        if "materials" in data:
            if remote:
                raise HTTPException(403)
            return await run_in_threadpool(meeting_materials.source_packet, config, db, pipeline, data["materials"], paper_source)
        if data.get("paper"):
            return [], await run_in_threadpool(paper_source, data["paper"])
        return [], meeting_sync.field(data, "source", 32000)

    @app.post("/api/meetings/recommend")
    async def recommend(request: Request):
        if request.state.remote:
            raise HTTPException(403)
        data = await json_body(request)
        return await recommend_plan(data, False)

    async def recommend_plan(data, paired):
        title = data.get("title")
        model = data.get("chair")
        if not isinstance(title, str) or not 0 < len(title.strip()) <= 500 or not isinstance(model, str) or not model:
            raise HTTPException(400, "请填写议题并选择主持模型。")
        _, source = await prepare_materials(data, False)
        try:
            plan = await run_in_threadpool(chair.recommend, model, title.strip(), source, str(data.get("discussion") or "")[-20000:], paired, data.get("chair_effort", ""))
            reply = ""
            if isinstance(plan, dict):
                reply = str(plan.get("reply") or "")[:4000]
                plan = plan.get("plan")
            members = chair.assignments(plan, model, {})
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(502, "主持模型未能完成推荐，请检查模型连接后重试。") from exc
        return {**({"reply":reply} if reply else {}), "plan": [{"id": "" if m["key"].startswith("guest-") else m["key"],
                          "name": m["name"], "task": m["task"], **({} if paired else {k: cast.dress(m, model)[k] for k in ("model", "effort")})} for m in members]}

    @app.post("/api/meetings")
    async def create(request: Request):
        access(request)
        data = await json_body(request)
        confirmed = data.get("plan") if not request.state.remote else None
        return await create_room(data, request.state.remote, confirmed=confirmed)

    async def create_room(data, remote, sync_id=None, *, confirmed=None):
        title = str(data.get("title") or "").strip()
        space = data.get("space", "general")
        if not isinstance(space, str) or space not in SPACES:
            raise HTTPException(400, "请选择会议室。")
        picks = data.get("members")
        if (
            not 0 < len(title) <= 500
            or not isinstance(picks, dict)
            or (not picks and not data.get("chair"))
        ):
            raise HTTPException(400, "请填写议题并选择参会成员。")
        available = {r["key"]: r for r in await run_in_threadpool(roster, remote)}
        chair_model = data.get("chair")
        if chair_model is not None and (not isinstance(chair_model, str) or (chair_model and chair_model not in available)):
            raise HTTPException(400, "请选择可用的主持模型。")
        effort = data.get("chair_effort", "")
        if not isinstance(effort, str) or (effort and effort not in available.get(chair_model, {}).get("efforts", [])):
            raise HTTPException(400, "这个模型不支持所选的推理强度")
        members = []
        for m in library():
            if m["key"] in picks:
                key = picks[m["key"]] or m["model"]
                if not isinstance(key, str) or key not in available:
                    raise HTTPException(400, "请为每位成员选择可用的模型。")
                members.append(
                    {
                        "key": m["key"],
                        "name": m["name"],
                        "duty": m["brief"] + "\n" + m.get("extra", ""),
                        "model": key,
                    }
                )
        if len(members) != len(picks):
            raise HTTPException(400, "成员已变更，请重新选择。")
        if confirmed is not None:
            if not chair_model or picks:
                raise HTTPException(400, "请重新确认主持模型与推荐名单。")
            try:
                members = chair.assignments(confirmed, chair_model, {})
                for submitted, member in zip(confirmed, members):
                    chosen = submitted.get("model") or chair_model
                    if not isinstance(chosen, str) or chosen not in available:
                        raise ValueError("请选择可用的成员模型。")
                    level = submitted.get("effort") or ""
                    member.update(model=chosen, effort=level if level in (available[chosen].get("efforts") or []) else "")
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        try:
            shown = await run_in_threadpool(pictures.decode, data["images"]) if data.get("images") and not sync_id else []
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        policy = work.policy(data["policy"]) if "policy" in data and (not remote or sync_id) else {}
        refs, source = await prepare_materials(data, remote and not sync_id)
        rid = db.execute(
            "INSERT INTO meetings(title,source,members,created,space,sync_id,chair_model,chair_effort,material_refs,policy,closed) VALUES(?,?,?,?,?,?,?,?,?,?,0) ON CONFLICT(sync_id) DO NOTHING",
            (
                title,
                source,
                json.dumps(members, ensure_ascii=False),
                now_iso(),
                space,
                sync_id or uuid4().hex,
                chair_model or "",
                effort,
                json.dumps(refs, ensure_ascii=False),
                json.dumps(policy),
            ),
        )
        inserted = rid.rowcount > 0
        rid = rid.lastrowid
        if sync_id:
            rid = db.one("SELECT id FROM meetings WHERE sync_id=?", (sync_id,))["id"]
        if inserted and data.get("flow") == "chat":  # a group chat: open until the researcher ends it
            if shown:  # the question came with pictures: it is the first message
                append(rid, "主持人", "", title, images=[dict(file=pictures.keep(rid, png)) for png in shown])
            if members:
                append(rid, NOTICE, "", "会议已建立，成员：" + "、".join(m["name"] for m in members), "chair")
            talk.start(rid, remote, "say" if shown and members else "opening")
        elif chair_model and inserted:
            with lock:
                chair.start(rid, chair_model, remote, confirmed=confirmed is not None)
        return {"url": f"/meetings/{rid}"}

    def chat_action(rid, room, action, body, remote, images):
        """What the researcher does in the chat window; who answers is the AI host's decision."""
        if action == "say":
            msg = str(body.get("text") or "").strip()
            if len(msg) > 4000 or not msg and not images:
                raise HTTPException(400, "请输入 1 至 4000 字。")
            if images and room.get("owner"):
                raise HTTPException(400, "手机承办的会议暂时不能发图片。")
            append(rid, "主持人", "", msg, images=images)
        if room.get("owner"):  # a phone runs this meeting: it reads the message when it syncs
            if action != "say":
                raise HTTPException(400, "请从承办设备处理。")
            return {"ok": True}
        if action in ("recap", "conclude") and not any(t["kind"] == "speech" for t in turns(rid)):
            raise HTTPException(400, "请先添加发言。")
        talk.start(rid, remote, action)
        return {"ok": True}

    @app.post("/api/meetings/{rid}/turn")
    async def turn(request: Request, rid: int):
        access(request)
        return await apply_turn(rid, await json_body(request), request.state.remote)

    async def apply_turn(rid, body, remote):
        action = body.get("action")
        room_data(rid)
        images = await received(rid, body.get("images")) if action == "say" else []
        with lock:
            room = room_data(rid)
            history = turns(rid)
            if action == "carry":  # the minutes as an operation sheet; also after the meeting has ended
                if remote or room.get("owner"):
                    raise HTTPException(403, "请在电脑上操作。")
                if not any(t["kind"] == "summary" for t in history):
                    raise HTTPException(400, "还没有会议纪要。")
                if rid in chair.running:
                    raise HTTPException(409, "请等待当前发言或暂停 AI 主持。")
                talk.start(rid, remote, action)
                return {"ok": True}
            if not room["closed"] and action in ("say", "nudge", "apart", "recap", "conclude"):
                return chat_action(rid, room, action, body, remote, images)
            if (room["closed"] and action != "summary") or (action not in ("host","pause") or rid not in chair.running) and body.get("after") != (
                history[-1]["id"] if history else 0
            ):
                raise HTTPException(409, "会议已有更新，请刷新后继续。")
            if action == "summary":
                if rid in writing:
                    raise HTTPException(409, "请等当前成员完成发言。")
                msg = str(body.get("text") or "").strip()
                if not 0 < len(msg) <= 12000:
                    raise HTTPException(400, "会议总结需为 1 至 12000 字。")
                cited = sources.cited(msg, rid, history)
                append(rid, "主持人", "", msg, "summary", attached=dict(sources=cited) if cited else None)
                work.report(rid)
                return {"turns": turns(rid)}
            if rid in closing:
                raise HTTPException(409, "正在生成本场最终总结。")
            if action == "host":
                msg = str(body.get("text") or "").strip()
                if not 0 < len(msg) <= 4000:
                    raise HTTPException(400, "请输入 1 至 4000 字。")
                append(rid, "主持人", "", msg)
                return {"turns": turns(rid)}
            if action == "pause" and rid in chair.running:
                chair.running.pop(rid)
                talk.waiting.pop(rid, None)
                append(rid, "AI 主持", "", "主持已暂停。", "chair")
                return {"turns": turns(rid)}
            if rid in writing or rid in chair.running:
                raise HTTPException(409, "请等待当前发言或暂停 AI 主持。")
            if action == "chair" and not room.get("owner"):
                model = next((m["model"] for m in room["members"] if m["key"] == body.get("key")), None)
                model = model or next((t["model"] for t in history if t["kind"] == "chair" and t["model"]), "main")
                chair.start(rid, room["chair_model"] or model, remote, confirmed=bool(room["policy"] != "{}" and room["members"]))
                return {"turns": turns(rid)}
            if action == "close":
                db.execute(
                    "UPDATE meetings SET closed=1,ended=? WHERE id=?", (now_iso(), rid)
                )
                work.report(rid)
                return {"closed": True}
            member = next(
                (m for m in room["members"] if m["key"] == body.get("key")), None
            )
            if not member or action not in ("speak", "minutes", "finish"):
                raise HTTPException(400, "请选择参会成员。")
            if room.get("owner"):
                return meeting_sync.enqueue(db, rid, action, member["key"])
            if action == "finish":
                if not any(t["kind"] == "speech" for t in history):
                    raise HTTPException(400, "请先添加发言。")
                closing.add(rid)
            writing.add(rid)
        try:

            def generate():
                if member["model"] not in {r["key"] for r in roster(remote)}:
                    raise ValueError("所选模型暂不可用，请检查电脑模型服务。")
                eff = chat.resolve(
                    config, member["model"], choices=models.choices(config)
                )
                brief = (
                    "根据已有发言撰写会议纪要，列出共识、分歧与待办。"
                    if action in ("minutes", "finish")
                    else member["duty"]
                    + "\n回应主持人最新问题，联系其他成员已表达的观点。"
                )
                log = "\n".join(t["speaker"] + "：" + t["text"] for t in history)
                context = f"会议室：{SPACES[room['space']][0]}\n议题：{room['title']}\n会议资料：{room['source']}\n会议发言：\n{log[-48000:]}"
                if room["policy"] != "{}":
                    return work.generate(rid, member["model"], "你是" + member["name"] + "。" + brief, context, remote=remote)
                return pipeline.llm.chat_text(
                    "你是"
                    + member["name"]
                    + "。仅依据提供的材料，用中文回答。\n"
                    + brief + "\n" + CITATIONS,
                    context,
                    purpose="meeting",
                    eff=eff,
                )

            result = await run_in_threadpool(generate)
            if not result.raw.strip():
                raise ValueError("模型返回了空内容。")
            with lock:
                current = room_data(rid)
                if current["generation"] != room["generation"]:
                    raise HTTPException(409, "会议已变更，请重试。")
                if action == "finish":
                    stamp = now_iso()
                    with db.transaction() as conn:
                        conn.execute(
                            "INSERT INTO meeting_turns(room,speaker,model,text,created,kind) VALUES(?,?,?,?,?,'summary')",
                            (rid, member["name"], result.model, result.raw.strip(), stamp),
                        )
                        conn.execute(
                            "UPDATE meetings SET closed=1,ended=? WHERE id=?", (stamp, rid)
                        )
                    work.report(rid)
                    return {"closed": True}
                append(
                    rid,
                    member["name"],
                    result.model,
                    result.raw.strip(),
                    "summary" if action == "minutes" else "speech",
                )
                return {"turns": turns(rid)}
        except (ValueError, RuntimeError) as err:
            raise HTTPException(400, str(err)) from err
        finally:
            with lock:
                writing.discard(rid)
                closing.discard(rid)

    async def paired(body):
        op = body.get("op")
        owner = meeting_sync.key(body.get("device"))
        if owner == "desktop":
            raise HTTPException(400, "手机标识无效。")
        if op == "index":
            return {"rooms": meeting_sync.index(db), "deleted": [r[0] for r in db.query("SELECT sync_id FROM meetings WHERE deleted!=''")] }
        if op == "roster":
            options = await run_in_threadpool(roster, True)
            available = {r["key"] for r in options}
            return {
                "options": [
                    dict(
                        key=r["key"], label=r["label"], model=r["model"], slot="desktop", efforts=r.get("efforts", [])
                    )
                    for r in options
                ],
                "members": [
                    dict(
                        id=m["key"],
                        name=m["name"],
                        duty=m["brief"],
                        enabled=False,
                        model=m["model"]
                        if m["model"] in available
                        else (options[0]["key"] if options else ""),
                    )
                    for m in library()
                ],
            }
        if op == "materials":
            kind = meeting_sync.field(body, "kind", 16)
            q = meeting_sync.field(body, "query", 200)
            group = meeting_sync.field(body, "group", 40)
            offset = body.get("offset", 0)
            if type(offset) is not int or not 0 <= offset < 2**31:
                raise HTTPException(400, "资料页码无效。")
            return meeting_materials.search(config, db, kind, q, group, offset)
        if op == "sources":
            refs, text = await prepare_materials(body, False)
            return {"refs": refs, "text": text}
        if op == "recommend":
            return await recommend_plan(body, True)
        since = body.get("cursor", 0)
        if type(since) is not int or not 0 <= since < 2**63:
            raise HTTPException(400, "会议游标无效。")
        sid = meeting_sync.key(body.get("id"))
        if op == "push":
            if not isinstance(body.get("room"), dict) or body["room"].get("id") != sid:
                raise HTTPException(400, "会议编号不一致。")
            rid = meeting_sync.push(db, body["room"], owner, SPACES)
        else:
            row = db.one("SELECT id,owner FROM meetings WHERE sync_id=?", (sid,))
            if op == "create" and not row:
                await create_room({**body, "paper": None}, True, sid, confirmed=body.get("plan"))
                row = db.one("SELECT id,owner FROM meetings WHERE sync_id=?", (sid,))
            if not row:
                raise HTTPException(404, "找不到会议。")
            rid = row["id"]
            if op == "work":
                action = body.get("action")
                data = body.get("data", {})
                if not isinstance(data, dict) or not isinstance(action, str):
                    raise HTTPException(400, "会议任务无效。")
                if row["owner"] and row["owner"] != owner:
                    raise HTTPException(403, "请从承办设备处理。")
                if row["owner"] and action == "resume":
                    db.execute("UPDATE meetings SET closed=0,ended='' WHERE id=? AND deleted=''", (rid,))
                    return {"ok": True}
                try:
                    result = await run_in_threadpool(work.action, rid, action, data, remote=True)
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from exc
                if result.get("url"):
                    cid = int(result["url"].rsplit("/", 1)[1])
                    result["id"] = db.one("SELECT sync_id FROM meetings WHERE id=?", (cid,))[0]
                return result
            if op == "details":
                r = room_data(rid)
                view = work.view(rid)
                ids = {x["id"]: x["sync_id"] for x in db.query("SELECT id,sync_id FROM meetings")}
                return {"hasChildren":bool(db.one("SELECT 1 FROM meetings WHERE parent_id=? AND deleted=''", (rid,))),"depth":view["depth"], "policy":view["policy"], "calls":view["calls"],
                        "refs":r["material_refs"], "parent":ids.get(r["parent_id"], ""),
                        "branches":[{"id":ids[c["id"]], "title":c["title"], "depth":c["depth"]} for c in view["branches"]],
                        "tasks":[{"id":t["id"], "member":t["member"], "official":bool(t["official"]), "messages":t["messages"]} for t in view["tasks"]]}
            if op == "turn":
                await apply_turn(rid, body, True)
            elif op == "ack":
                if row["owner"] != owner:
                    raise HTTPException(403, "请从承办手机确认。")
                db.execute(
                    "UPDATE meeting_requests SET done=1,error=? WHERE id=? AND room=?",
                    (
                        meeting_sync.field(body, "error", 1000),
                        meeting_sync.key(body.get("job")),
                        rid,
                    ),
                )
            elif op not in ("read", "create"):
                raise HTTPException(400, "会议操作无效。")
        return meeting_sync.snapshot(db, rid, since)

    return paired
