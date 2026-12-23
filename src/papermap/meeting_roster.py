"""Who takes part in a meeting, and with which model (group chats, meeting_talk.py).

The host only proposes: the list is a card in the chat, and nobody speaks before the researcher
confirms it. Somebody the host wants to add later is a smaller card of the same kind. Models come
from the squad settings, which also give the models that take over when one cannot be reached.
"""

import json
import re

import httpx

from . import excluded_models
from .llm import BudgetExceeded, LLMError, LLMHTTPError, PlanLimit
from .meeting_chair import Unavailable
from .squad import models

MAX_MEMBERS = 12
LEVELS = {"simple": "searcher", "medium": "reader", "hard": "critic"}  # whose models a temporary role borrows
SEARCHERS = {"searcher", "screener", "literature"}  # they look things up before anything else
BEGIN = re.compile(r"\s*(好的?|可以|行|ok|okay)?[，,。\s]*(就这样)?[，,。\s]*(开始(会议|开会|讨论)?|开会|start|begin|go|los|anfangen)(吧|了)?[。！!.\s]*", re.I)

PROPOSE = """你是会议主持。会议还没有开始，请先拟一份参会名单，由用户确认。
- 根据议题、资料和用户的话挑选完成任务需要的最少人数，通常 2 到 4 位；用户指定了人数或人选时照办。
- 优先选择候选成员；缺少专业视角时才创建仅本场有效的角色（id 留空）。
- 成员发言前都能检索用户的文献库和库外文献（OpenAlex、PubMed）。议题要找文献、比较已有研究时，请检索员。
- why 用一句不超过 30 字的话说明为什么请这一位；task 写清专业职责、具体问题和预期交付。
- level 是这份工作的难度：simple、medium 或 hard。
- 已有名单时，按用户最新意见调整，保留未要求改变的成员和他们的 id、name。
reply 用一两句话说明这样安排的理由，使用与用户相同的语言。
只返回 JSON 对象：{"reply":"","plan":[{"id":"候选编号或空串","name":"","why":"","task":"","level":"medium"}]}"""


def attached(turn) -> dict:
    raw = turn["attached"] if "attached" in turn.keys() else ""
    return (json.loads(raw).get("roster") or {}) if raw else {}


def note(turn) -> str:
    """How a card appears in a transcript (and on the phone, which shows text only)."""
    card = attached(turn)
    if not card:
        return ""
    who = "、".join(m["name"] for m in card["members"])
    if card["opening"]:
        return {"pending": f"（参会名单，等用户确认，回复「开始」也可以：{who}）", "confirmed": f"（用户确认了名单：{who}）"}.get(card["status"], "")
    return {"pending": f"（等用户同意邀请 {who}）", "confirmed": f"（用户同意邀请 {who}）",
            "declined": f"（用户不同意邀请 {who}，不要再次邀请）"}.get(card["status"], "")


def passing(exc) -> bool:
    """Worth another try with the same model: the connection, a busy service, an empty answer."""
    import openai

    if isinstance(exc, PlanLimit):
        return exc.transient
    if isinstance(exc, (httpx.HTTPError, openai.APIConnectionError, LLMError)):
        return True
    code = getattr(exc, "status_code", None)
    return isinstance(code, int) and (code in (0, 408, 429) or code >= 500)


def final(exc) -> bool:
    """No other model would help: the budget, the meeting's own limits."""
    if isinstance(exc, BudgetExceeded):
        return not isinstance(exc, PlanLimit)
    return isinstance(exc, ValueError) and not isinstance(exc, Unavailable)


def plain(exc) -> str:
    """The reason in words a researcher can act on."""
    import openai

    code = getattr(exc, "status_code", None)
    if isinstance(exc, (httpx.HTTPError, openai.APIConnectionError)) or isinstance(exc, LLMHTTPError) and code == 0:
        return "连不上它用的模型服务"
    if code in (401, 403):
        return "它用的模型登录或密钥已失效"
    if code == 429:
        return "它用的模型请求太多，被限流"
    if isinstance(code, int) and code >= 500:
        return "它用的模型服务暂时出错"
    return str(exc)[:300].rstrip("。.")


class Roster:
    def __init__(self, config, db, chair, room, turns):
        self.config, self.db, self.chair, self.room, self.turns = config, db, chair, room, turns

    # ------------------------------------------------------------ models
    def spares(self, key, level="", remote=False) -> list[dict]:
        """Usable models for this member, best first: the squad settings, then the main model."""
        row = next((m for m in self.chair.library() if m["key"] == key), None)
        role = {"host": "lead"}.get(key) or LEVELS.get(level, "reader")
        wanted = row["candidates"] if row else models.settings(self.config)["roles"][role]["candidates"]
        usable = {m["key"]: m.get("efforts") or [] for m in self.chair.roster(remote)}
        found = []
        for c in [*wanted, {"model": "main", "effort": ""}]:
            if c["model"] in usable and not any(f["model"] == c["model"] for f in found):
                effort = c.get("effort") or ""
                found.append(dict(model=c["model"], effort=effort if effort in usable[c["model"]] else ""))
        return found

    def dress(self, member, fallback, level="") -> dict:
        """Give a new member the model the researcher set for this kind of work."""
        first = next(iter(self.spares(member["key"], level)), None) or dict(model=fallback, effort="")
        return {**member, **first, "level": level}

    def reseat(self, room) -> dict:
        """Members and a host stored with a model that is excluded by now get the next one for their work."""
        if room.get("owner"):  # a phone runs this meeting with its own models
            return room
        if excluded_models.banned(self.config, room.get("chair_model") or ""):
            lead = models.replacement(self.config, "lead")
            room = {**room, "chair_model": lead["model"], "chair_effort": lead["effort"]}
        return {**room, "members": self.allowed(room["members"])}

    def allowed(self, members) -> list[dict]:
        out = []
        for m in members:
            if excluded_models.banned(self.config, m.get("model") or ""):
                role = m["key"] if m["key"] in models.ROLE_TIERS else LEVELS.get(m.get("level"), "reader")
                m = {**m, **models.replacement(self.config, role)}
            out.append(m)
        return out

    def label(self, model, remote=False) -> str:
        return next((m["label"] for m in self.chair.roster(remote) if m["key"] == model), model)

    # ------------------------------------------------------------ cards
    def cards(self, rid) -> list[dict]:
        return [t for t in self.turns(rid) if attached(t)]

    def waiting(self, rid, opening=True):
        """The list that still needs a yes (the latest one)."""
        return next((t for t in reversed(self.cards(rid)) if attached(t)["status"] == "pending" and attached(t)["opening"] == opening), None)

    # what changes in the record of a chat (paper_talk.py keeps the same record with the paper instead)
    def attach(self, rid, turn_id, found):
        self.db.execute("UPDATE meeting_turns SET attached=? WHERE id=?", (json.dumps(found, ensure_ascii=False), turn_id))

    def keep(self, rid, members):
        self.db.execute("UPDATE meetings SET members=? WHERE id=?", (json.dumps(members, ensure_ascii=False), rid))

    def save(self, rid, turn_id, card):
        self.attach(rid, turn_id, dict(roster=card))

    def people(self, plan, fallback, old=()):
        """Checked members from the host's plan; those already listed keep their model and face."""
        if not isinstance(plan, list):
            raise ValueError("主持没有给出可识别的名单，请重试或更换主持模型。")
        plan = [r for r in plan if isinstance(r, dict)][:MAX_MEMBERS]
        catalog = {m["key"]: m for m in self.chair.library()}
        names = {m["name"]: m for m in catalog.values()}
        before = {m["name"]: m for m in old}
        for r in plan:
            if r.get("id") not in catalog:  # an invented id, or a library member named without one
                r["id"] = names[r["name"]]["key"] if r.get("name") in names else ""
        found = []
        for row, m in zip(plan, self.chair.assignments(plan, fallback, {})):
            level = row.get("level") if row.get("level") in LEVELS else "medium"
            kept = before.get(m["name"])
            m = {**m, "why": str(row.get("why") or "").strip()[:200]}
            if kept:
                m.update({k: kept[k] for k in ("key", "model", "effort", "level", "face") if k in kept})
            else:
                m = self.dress(m, fallback, level)
            found.append(m)
        return found

    def searches(self, key):
        row = next((r for r in self.chair.library() if r["key"] == key), None)
        return bool(row and (row.get("base") or row["key"]) in SEARCHERS)

    def from_library(self, key, fallback):
        row = next((m for m in self.chair.library() if m["key"] == key), None)
        if row is None:
            raise ValueError("请选择成员。")
        duty = row["brief"] + "\n" + row.get("extra", "")
        return self.dress(dict(key=row["key"], name=row["name"], duty=duty, why=row.get("description", ""),
                                         task=row.get("description") or row["brief"]), fallback)

    def edit(self, rid, turn_id, op, data):
        """The researcher changes a card that is still waiting. The caller holds the room's lock."""
        turn = next((t for t in self.cards(rid) if t["id"] == turn_id), None)
        if turn is None or attached(turn)["status"] != "pending":
            raise ValueError("这份名单已经更新，请看最新的一份。")
        card = attached(turn)
        people = card["members"]
        member = next((m for m in people if m["key"] == data.get("key")), None)
        if op == "add":
            if not card["opening"] or len(people) >= MAX_MEMBERS:
                raise ValueError("名单已满。")
            if member is None:
                room = self.room(rid)
                people.append(self.from_library(data.get("key"), room["chair_model"] or "main"))
        elif member is None:
            raise ValueError("找不到这位成员。")
        elif op == "remove":
            if len(people) < 2:
                raise ValueError("会议里至少留一位成员。")
            people.remove(member)
        elif op == "model":
            option = next((m for m in self.chair.roster(False) if m["key"] == data.get("model")), None)
            effort = data.get("effort") or ""
            if option is None:
                raise ValueError("请选择可用的模型。")
            if effort and effort not in (option.get("efforts") or []):
                raise ValueError("这个模型不支持所选的推理强度")
            member.update(model=option["key"], effort=effort)
        else:
            raise ValueError("未知操作。")
        self.save(rid, turn_id, card)

    def confirm(self, rid, turn):
        """The people on the card take their seats. Returns them. The caller holds the room's lock."""
        card, room = attached(turn), self.room(rid)
        seated = room["members"]
        fresh = [m for m in card["members"] if not any(s["key"] == m["key"] for s in seated)]
        self.keep(rid, seated + fresh)
        self.save(rid, turn["id"], {**card, "status": "confirmed"})
        return fresh
