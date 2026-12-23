"""Members invited into a paper's own conversation ("Ask AI" beside the PDF).

The same people, look-ups, checked citations and confirmation card as in the meeting room
(meeting_talk.py), but the record is the paper's chat file, so nothing about one paper piles up in the
list of meetings. Without members the conversation is the ordinary one (chat.py); with members the AI
the reader was already talking to answers itself or passes the question on.

A paper's conversation has the "room" number -paper_id, which no meeting has.
"""

import json
import re
from uuid import uuid4

from . import chat, excluded_models, library, meeting_roster, notecards
from .kb_writer import editable_part
from .meeting_chair import Chair
from .meeting_sources import MARK, PIECE
from .meeting_talk import HOST_KEY, HOST_NAME, NOTICE, USER, Talk
from .registry import now_iso
from .squad import models

HOST = """你在陪用户读一篇论文，用户还请了几位 AI 成员一起看。用户只管说话；由你判断这句话你自己回答，还是请成员来。
- 解释、翻译、查某个数字、闲聊这类问题由你亲自回答：写 "self":"要回答的具体内容"，next 留空。
- 需要某位成员的专业、不同视角或互相核对时才安排成员，通常 1 位，最多 3 位；后一位会看到前一位的发言。能由成员回答得更好时就不写 self。
- ask 写清要他具体回答或核对什么，不让几个人回答同一件事。
- 用户提到某位成员时，安排他。
- 现有成员都缺少所需专业时，可以提议邀请一位新成员：member 留空，写 name、duty、why（一句话理由）和 level（simple、medium 或 hard）。用户同意后他才会加入；用户拒绝过的人不再提。
- again：这些成员说完后还需要你再判断要不要继续时为 true，否则为 false。
- say 一般留空，不用解释你的安排。
只返回 JSON 对象：{"say":"","self":"","next":[{"member":"成员编号","ask":"具体任务"}],"again":false}"""
ASKED = "\n用户用 @ 直接问你本人：写 self，由你亲自回答。"
ITSELF = "你是一直在陪用户读这篇论文的 AI，最了解全文和整段对话。把问题回答完整、具体；不是论文里的背景知识要注明是背景知识。"
OPENING = "用户刚确认了一起看论文的成员。直接安排他们回应用户最新的问题；用户没有提具体问题时，请每位从自己的职责出发，说这篇最值得注意的一点。say 和 self 留空。"
MEMBER = """你是{name}，正在和用户一起读一篇论文。你的职责：{duty}
这次请你：{ask}
先说判断，再给依据，写明页码。一般不超过 250 字；任务要求写报告时，按报告的要求写，不受字数限制。
除报告外不写标题；不寒暄，不复述别人说过的话，可以同意、补充或反驳前面的人，并点出名字。开头不要写自己的名字。
论文全文在资料里，[p.N] 是页码。论文里没有写的就直说没有写。使用与用户最新发言相同的语言。
不要编造题目、作者、年份或数字。
"""
PROPOSE = """用户在读一篇论文，想请几位 AI 成员一起看。请先拟一份名单，由用户确认。
- 根据这篇论文、已有的对话和用户的话，挑选真正有用的最少人数，通常 1 到 3 位；用户指定了人数或人选时照办。
- 优先选择候选成员；缺少专业视角时才创建仅这次有效的角色（id 留空），例如懂这篇所用方法的人。
- 成员都能读全文，也能检索用户的文献库和库外文献。
""" + meeting_roster.PROPOSE.split("\n", 4)[4]

DEEP = [
    ("reader", "通读全文，说清研究设计、样本和方法，以及每张主图或主表支持了什么结论。每一点写页码。"),
    ("critic", "逐条核对作者的主要结论：样本量和选择、混杂、对照、有没有把相关说成因果、有没有别的解释。"
               "指出最站得住和最站不住的各是哪一条，写页码。"),
    ("connector", "把这篇和用户的文献库联系起来：先查 library_overview、search_library 和 question_evidence，再说明库里哪些论文"
                  "同意、补充或相反，它关系到哪个研究问题。库里没有相关的就直说。"),
]
REPORT = ("根据论文和前面几位的发言写一份精读报告，可以用标题，不受字数限制：一段话概括；研究设计和数据；主要发现（带页码）；"
          "证据能支持到哪里、有哪些局限；和用户的文献库、研究问题的关系；接下来值得读或核对什么。用户提过具体问题时，先回答它。")
DEFAULT_ASK = "从你的职责出发读这篇论文，说出最值得注意的几点，写页码。"


class PaperChair(Chair):
    purpose = "chat_group"


class NoPictures:
    """The PDF is next to the conversation; members point at its pages instead of posting figures."""

    def recent(self, rid, history):
        return []

    def offers(self, room, text):
        return []

    def offer_text(self, rows):
        return ""

    def posted(self, rid, text, rows):
        return text, []


class PaperRoster(meeting_roster.Roster):
    def attach(self, rid, turn_id, found):
        def edit(data):
            for m in data["messages"]:
                if m["id"] == turn_id:
                    m["attached"] = found
        chat.change(self.store(rid), edit)

    def keep(self, rid, members):
        chat.change(self.store(rid), lambda data: data.update(members=members))


class PaperTalk(Talk):
    prompts = dict(host=HOST, asked=ASKED, itself=ITSELF, opening=OPENING, nudge=OPENING, member=MEMBER, propose=PROPOSE)
    begun, joined, left_off = "一起看的成员：{names}", "{name} 加入", "没有完成："
    operates = False  # instructions go to the assistant before they get here (chat.js)
    answers = True

    def __init__(self, config, db, pipeline, people, models_of, sources, lock, faces):
        self.faces = faces
        self.config, self.pipeline, self.texts = config, pipeline, {}
        chair = PaperChair(config, db, pipeline, people, models_of, self.load_room, self.load_turns, self.write, lock)
        roster = PaperRoster(config, db, chair, self.load_room, self.load_turns)
        roster.store = self.store
        super().__init__(db, chair, None, NoPictures(), None, roster, sources)

    # ------------------------------------------------------------ the record
    def store(self, rid):
        row = self.db.get_paper(-rid)
        if row is None or not row["kb_path"] or row["kb_path"].count("/") < 2:
            raise ValueError("这篇论文还没有卡片。")
        return chat.chat_path(self.config.knowledge_dir / row["kb_path"])

    def load_room(self, rid):
        row, data = self.db.get_paper(-rid), chat.load(self.store(rid))
        picked = data.get("model") or "main"
        if excluded_models.banned(self.config, picked):
            picked, data["effort"] = "main", ""
        return dict(id=rid, title=f"一起读论文《{row['title'] or ''}》", source=self.text(row), members=self.roster.allowed(data.get("members") or []),
                    chair_model=picked, chair_effort=data.get("effort") or "", policy="{}", parent_id=None,
                    material_refs=[dict(kind="paper", id=str(row["id"]), title=row["title"] or "")])

    def text(self, row):
        """What everybody has read: the card, the reader's notes and the whole text with page marks."""
        card = self.config.knowledge_dir / row["kb_path"]
        notes, pdf = library.notes_path(self.config.knowledge_dir, row["kb_path"]), self.pipeline.pdf_for(row["id"])
        key = (str(pdf), *(p.stat().st_mtime_ns if p and p.exists() else 0 for p in (card, notes, pdf)))
        known = self.texts.get(row["id"])
        if known and known[0] == key:
            return known[1]
        parts = [f"{row['title'] or ''} · {row['first_author'] or ''} {row['year'] or ''} · {row['journal'] or ''}"]
        if card.exists():
            parts.append("卡片（模型生成的摘要）：\n" + editable_part(card.read_text("utf-8"), self.config.output_language)[:12000])
        if notes.exists():
            parts.append("用户的笔记：\n" + notecards.plain(notes.read_text("utf-8"))[:8000])
        parts.append("论文全文：\n" + ((chat.paper_text(pdf, self.config.data_dir) if pdf else "") or "（没有读到正文）"))
        text = "\n\n".join(parts)
        self.texts = {row["id"]: (key, text)}
        return text

    def load_turns(self, rid):
        return [self.turn(rid, m) for m in chat.number(chat.load(self.store(rid)))["messages"]]

    @staticmethod
    def turn(rid, m):
        """A message of the chat file the way the meeting code reads it."""
        if m["role"] == "user":
            speaker, kind = USER, "speech"
            text = chat._user_content(m)  # noqa: SLF001 - with the passage the question is about
        else:
            speaker, kind, text = m.get("speaker") or ("小队" if m["role"] == "squad" else HOST_NAME), m.get("kind") or "speech", m.get("content") or ""
            if m["role"] == "event":
                kind = "chair"
        return dict(id=m["id"], room=rid, speaker=speaker, model=m.get("model") or "" if speaker != USER else "", text=text, created=m.get("at") or "",
                    kind=kind, images="", attached=json.dumps(m["attached"], ensure_ascii=False) if m.get("attached") else "")

    def write(self, rid, speaker, model, text, kind="speech", images=(), attached=None):
        card = bool(attached and (attached.get("roster") or attached.get("failed")))
        m = dict(role="event" if speaker == NOTICE or card else "assistant", content=text, at=now_iso(), model=model, kind=kind)
        if speaker != HOST_NAME:
            m["speaker"] = speaker
            if m["role"] == "assistant":  # kept with the message: the member may leave later
                m["face"] = self.faces({"members": self.roster_of(rid)}).get(speaker, 0)
        if attached:
            m["attached"] = attached
        chat.append(self.store(rid), m)

    def extra(self, rid):
        return dict(paper_id=-rid)

    # ------------------------------------------------------------ what the reader does
    def roster_of(self, rid):
        """The members who are here now (without reading the paper)."""
        return self.roster.allowed(chat.load(self.store(rid)).get("members") or [])

    def waits(self, rid):
        """The list that still needs a yes."""
        return self.roster.waiting(rid)

    def busy(self, rid):
        return rid in self.running

    def model_for(self, rid, model, effort):
        """The conversation's model is also the one that decides who answers."""
        if model:
            chat.change(self.store(rid), lambda data: data.update(model=str(model)[:200], effort=str(effort or "")[:20]))

    def say(self, rid, text, quote="", page=None, turn="", **more):
        msg = dict(role="user", content=text, at=now_iso(), **more)
        if chat._TURN.fullmatch(turn or ""):  # noqa: SLF001
            msg["turn"] = turn
        if quote:
            msg["quote"] = quote[:chat.MAX_QUOTE_CHARS]
            if page:
                msg["page"] = int(page)
        chat.append(self.store(rid), msg)

    def invite(self, rid):
        """The AI proposes who could look at the paper too; nobody speaks before the reader agrees."""
        self.start(rid, False, "say")

    def deep(self, rid, reply):
        """The fixed division of work for a close reading, as a card to confirm."""
        with self.lock:
            off = set((models.settings(self.config).get("disabled") or {}).get("deep") or [])
            keys = [k for k, _ in DEEP if k == "reader" or k not in off] + ["writer"]
            seated = {m["key"]: m for m in self.room(rid)["members"]}
            people = [seated.get(k) or self.roster.from_library(k, self.room(rid)["chair_model"]) for k in keys]
            if old := self.waits(rid):
                self.roster.save(rid, old["id"], {**meeting_roster.attached(old), "status": "replaced"})
            card = dict(status="pending", opening=True, preset="deep", seen=self.newest(rid), members=people)
            self.append(rid, HOST_NAME, "", reply, "chair", attached=dict(roster=card))

    def welcome(self, rid, card):
        found = meeting_roster.attached(card)
        super().welcome(rid, card)
        if found.get("preset") == "deep":
            asks = dict(DEEP)
            rows = [dict(member=m["key"], ask=asks.get(m["key"], DEFAULT_ASK)) for m in found["members"] if m["key"] != "writer"][:6]
            writer = any(m["key"] == "writer" for m in found["members"])
            self.waiting[rid] = rows + [dict(member="writer" if writer else HOST_KEY, ask=REPORT)]

    def stop(self, rid):
        """Stop what is being written. A question nobody has answered yet goes back to the reader."""
        with self.lock:
            self.waiting.pop(rid, None)
            if self.running.pop(rid, None) is None:
                return None
            rows = chat.load(self.store(rid))["messages"]
            if rows and rows[-1]["role"] == "user" and not rows[-1].get("task"):
                return chat.retract(self.store(rid), rows[-1].get("at") or "", rows[-1].get("turn") or "")
            return None

    def remove(self, rid, key=""):
        """One member leaves, or everybody (no key): then the conversation is the ordinary one again."""
        with self.lock:
            people = self.room(rid)["members"]
            gone = [m for m in people if not key or m["key"] == key]
            if not gone:
                raise ValueError("找不到这位成员。")
            left = [m for m in people if m not in gone]
            if not left:
                self.waiting.pop(rid, None)
                self.running.pop(rid, None)
            self.roster.keep(rid, left)
            self.append(rid, NOTICE, "", "、".join(m["name"] for m in gone) + " 离开", "chair")

    def add(self, rid, key):
        """Somebody the reader picked by name joins at once."""
        with self.lock:
            room = self.room(rid)
            if any(m["key"] == key for m in room["members"]):
                return
            if len(room["members"]) >= meeting_roster.MAX_MEMBERS:
                raise ValueError("名单已满。")
            fresh = self.roster.from_library(key, room["chair_model"])
            self.roster.keep(rid, room["members"] + [fresh])
            self.append(rid, NOTICE, "", self.joined.format(name=fresh["name"]), "chair")

    # ------------------------------------------------------------ into a meeting
    def to_meeting(self, rid):
        """A real meeting that goes on from here; the paper keeps its conversation as it is."""
        with self.lock:
            room, turns = self.room(rid), self.turns(rid)
            row = self.db.get_paper(-rid)
            works = {r["id"]: r for r in self.db.query("SELECT * FROM meeting_works WHERE room=?", (rid,))}
            used = {int(n) for t in turns for n in re.findall(r"\bW(\d+)\b", t["text"] + t["attached"])}
            with self.db.transaction() as conn:
                new = conn.execute(
                    "INSERT INTO meetings(title,source,members,created,space,sync_id,chair_model,chair_effort,material_refs,policy,closed) "
                    "VALUES(?,?,?,?,'seminar',?,?,?,?,'{}',0)",
                    ("讨论：" + (row["title"] or "")[:300], room["source"][:32000], json.dumps(room["members"], ensure_ascii=False), now_iso(),
                     uuid4().hex, room["chair_model"], room["chair_effort"],
                     json.dumps([{**room["material_refs"][0], "url": f"/?id={row['id']}"}], ensure_ascii=False))).lastrowid
                number = {old: conn.execute("INSERT INTO meeting_works(room,rec,dedupe,created) VALUES(?,?,?,?)",
                                            (new, w["rec"], w["dedupe"], w["created"])).lastrowid
                          for old, w in works.items() if old in used}

                def moved(text):  # outside works are numbered per meeting
                    return MARK.sub(lambda m: re.sub(r"W(\d+)", lambda w: f"W{number.get(int(w[1]), w[1])}", m[0]), text)

                for t in turns:
                    found = json.loads(t["attached"]) if t["attached"] else {}
                    if t["speaker"] == NOTICE or found.get("roster") or found.get("failed") or not t["text"].strip():
                        continue
                    for s in found.get("sources") or []:
                        if s["mark"][0] == "W":
                            s["mark"] = f"W{number.get(int(s['mark'][1:]), s['mark'][1:])}"
                    conn.execute("INSERT INTO meeting_turns(room,speaker,model,text,created,kind,attached) VALUES(?,?,?,?,?,?,?)",
                                 (new, t["speaker"], t["model"], pages(moved(t["text"]), -rid), t["created"] or now_iso(), "speech",
                                  json.dumps({k: found[k] for k in ("sources", "searched") if found.get(k)}, ensure_ascii=False) if found else ""))
            self.append(rid, NOTICE, "", "这段对话已转成会议", "chair", attached=dict(meeting=new))
            return new


def pages(text, pid):
    """[p.5] in a paper's own conversation, written so that it still says which paper elsewhere."""
    return re.sub(r"\[p\.\s?(\d{1,4})(?:\s?[-–]\s?\d{1,4})?\]", rf"[P{pid} p.\1]", text)


def own(text, pid):
    """Citations of the paper being read as [p.5] (they turn the PDF's pages); the others stay."""
    mine = f"P{pid}"

    def one(m):
        jumps, rest = [], []
        for kind, n, page in PIECE.findall(m[1]):
            if kind + n == mine:
                jumps += [f"[p.{page}]"] if page else []
            else:
                rest.append(f"{kind}{n} p.{page}" if page else kind + n)
        return "".join(jumps) + (f"[{'; '.join(rest)}]" if rest else "")

    parts = re.split(r"(```.*?(?:```|\Z))", text, flags=re.S)
    return "".join(p if i % 2 else MARK.sub(one, p) for i, p in enumerate(parts))

