"""Squads the researcher defines: a member library (reusable agents with their own instructions,
tools and models) and teams built from it (name, description, scope, how the lead splits the work).

The built-in roles (searcher, reader, ...) are members too; they keep their settings on the squad
settings page. A run stores a snapshot of its team, so editing a team never changes a running squad.
Members stay read-only: the only tools they can be given are the read and propose_* tools of
``tools.TOOLS`` (every change is still a proposal the researcher accepts).
"""
from __future__ import annotations

import json
import re

from ..i18n import L
from ..registry import Registry, now_iso
from . import roles, tools

SCHEMA = """
CREATE TABLE IF NOT EXISTS squad_agents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', brief TEXT NOT NULL DEFAULT '',
    tools_json TEXT NOT NULL DEFAULT '[]', max_steps INTEGER NOT NULL DEFAULT 6,
    models_json TEXT NOT NULL DEFAULT '[]', base TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS squad_teams (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', scope TEXT NOT NULL DEFAULT '',
    lead_brief TEXT NOT NULL DEFAULT '', lead_models_json TEXT NOT NULL DEFAULT '[]',
    members_json TEXT NOT NULL DEFAULT '[]', final_member TEXT NOT NULL DEFAULT '',
    template TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
"""

MAX_MEMBERS = 8
MAX_SCOPE_PAPERS = 300
BRIEF_LIMIT = 4000

# what the researcher sees for each tool (the model reads tools.TOOLS[...].doc)
TOOL_LABELS = {
    "library_overview": L("文献库概况（学科、问题、篇数）"),
    "list_papers": L("列出论文"),
    "search_library": L("全文搜索文献库"),
    "search_jots": L("搜索你的随笔"),
    "read_jot": L("读一条随笔"),
    "read_card": L("读论文卡片"),
    "read_pages": L("读 PDF 原文页"),
    "find_in_paper": L("在单篇论文里搜索"),
    "question_evidence": L("读研究问题的证据和缺口"),
    "tracking_candidates": L("看新文献候选"),
    "external_search": L("检索库外文献（OpenAlex / PubMed）"),
    "missing_key_papers": L("找漏读的关键论文"),
    "propose_evidence": L("提议证据摘录（须逐字定位）"),
    "propose_judgment": L("提议判断草稿"),
    "propose_gap": L("提议证据缺口"),
    "propose_question": L("提议新研究问题"),
    "propose_take_in": L("提议收录新文献候选"),
    "propose_skip": L("提议跳过新文献候选"),
    "propose_collect": L("提议收录库外论文"),
}

# what the built-in members are for, on their cards
BUILTIN_DESCRIPTIONS = {
    "searcher": L("用多种说法检索库内全文，也查库外文献；交回按相关性排好的论文清单。"),
    "reader": L("精读一篇论文的原文，交回带页码和原句的设计、发现与局限；核对小队里会提议证据摘录。"),
    "critic": L("挑毛病：找结论之间的矛盾、薄弱的设计、不可比的条件和缺失的证据，提议缺口。"),
    "writer": L("根据队友的结果写最终报告，每句带出处；核对小队里会提议判断草稿。"),
    "screener": L("逐篇筛选新文献候选，对照你的研究问题和缺口提议收录或跳过。"),
    "connector": L("把一篇论文放回你的文献库：它和哪些研究问题、哪些论文相关，提议摘录和缺口。"),
}

ADDITIONAL_MEMBERS = {
    "literature": ("文献检索员", "根据研究问题列出检索词、纳入标准，说明已有资料与待查文献。"),
    "figures": ("图表解读员", "逐项核查图表的轴、单位、分组和图注，区分图中观察与作者推断。"),
    "replication": ("可重复性审查员", "检查样本、操作步骤、代码和数据是否足以复现结果，列出缺失信息。"),
    "opposition": ("反方评议员", "提出最强替代解释，并说明哪些证据可以区分这些解释。"),
    "comparison": ("跨论文比较员", "比较已提供研究的人群、方法、结局和局限，指出不可直接比较之处。"),
    "minutes": ("会议记录员", "提炼共识、分歧和待办，注明发言者、待核实问题与证据出处。"),
}

# a team made from a template gets the template's plan with generic values in its placeholders
_GENERIC = {"max_papers": 8, "external": "Search outside literature (external_search) when it helps.",
            "scope": "", "questions": "the research questions named in the goal or the scope",
            "limit": 30, "available": "see tracking_candidates", "paper": "the paper named in the goal"}


def ensure_schema(registry: Registry) -> None:
    with registry._lock:  # noqa: SLF001
        registry.conn.executescript(SCHEMA)
        registry.conn.commit()


# ------------------------------------------------------------------ built-in members
def builtin_members() -> dict[str, roles.Member]:
    """Each built-in role once (the first template that has it gives its brief and tools)."""
    out: dict[str, roles.Member] = {}
    for t in roles.TEMPLATES.values():
        for k, m in t.members.items():
            out.setdefault(k, m)
    for key, (name, duty) in ADDITIONAL_MEMBERS.items():
        out[key] = roles.Member(key, name, duty, list(roles.READ_LIB))
    return out


def agent_key(agent_id: int) -> str:
    return f"m{agent_id}"


def _agent(row) -> dict:
    d = dict(row)
    d["tools"] = [t for t in json.loads(d.pop("tools_json") or "[]") if t in tools.TOOLS]
    d["models"] = json.loads(d.pop("models_json") or "[]")
    d["key"] = agent_key(d["id"])
    d["builtin"] = False
    return d


def agents(registry: Registry) -> list[dict]:
    ensure_schema(registry)
    return [_agent(r) for r in registry.query("SELECT * FROM squad_agents ORDER BY id")]


def get_agent(registry: Registry, key: str) -> dict | None:
    ensure_schema(registry)
    m = re.fullmatch(r"m(\d+)", key or "")
    if not m:
        return None
    r = registry.one("SELECT * FROM squad_agents WHERE id=?", (int(m.group(1)),))
    return _agent(r) if r else None


def member_view(registry: Registry, key: str, s: dict, tr=str) -> dict | None:
    """One member as the editor and the runtime see it, built-in or custom."""
    b = builtin_members().get(key)
    if b is not None:
        r = (s.get("roles") or {}).get(key) or {}
        desc = BUILTIN_DESCRIPTIONS.get(key, b.brief)
        return {"key": key, "name": tr(str(b.label)), "description": tr(str(desc)) if desc else "", "brief": b.brief,
                "tools": list(b.tools),
                "max_steps": r.get("max_steps") or b.max_steps, "models": [], "base": key, "builtin": True,
                "extra": r.get("extra", "")}
    return get_agent(registry, key)


def clean_agent(body: dict, known_models: dict, skip=lambda key: False) -> dict:
    name = str(body.get("name") or "").strip()[:60]
    if not name:
        raise ValueError("名字不能为空")
    brief = str(body.get("brief") or "").strip()
    if not brief:
        raise ValueError("请写下这个成员负责什么、怎么做。")
    if len(brief) > BRIEF_LIMIT:
        raise ValueError("指令太长了（最多 4000 字）。")
    picked = [t for t in (body.get("tools") or []) if t in tools.TOOLS]
    if not picked:
        raise ValueError("请至少给这个成员一个工具。")
    try:
        steps = max(2, min(15, int(body.get("max_steps") or 6)))
    except (TypeError, ValueError) as exc:
        raise ValueError("请检查数字设置。") from exc
    base = str(body.get("base") or "")
    return {"name": name, "description": str(body.get("description") or "").strip()[:500], "brief": brief,
            "tools": list(dict.fromkeys(picked)), "max_steps": steps,
            "models": clean_models(body.get("models"), known_models, skip),
            "base": base if base in builtin_members() else ""}


def clean_models(raw, known: dict, skip=lambda key: False) -> list[dict]:
    out: list[dict] = []
    for c in (raw or [])[:5]:
        if not isinstance(c, dict):
            continue
        key, effort = str(c.get("model") or ""), str(c.get("effort") or "")
        if not key or skip(key):
            continue
        if key not in known:
            raise ValueError("有一个角色选了还没有配置好的模型，请重新检查订阅后再选。")
        if effort and effort not in known[key]["efforts"]:
            effort = ""
        if not any(x["model"] == key and x["effort"] == effort for x in out):
            out.append({"model": key, "effort": effort})
    return out


def save_agent(registry: Registry, data: dict, agent_id: int | None = None) -> str:
    ensure_schema(registry)
    now = now_iso()
    cols = (data["name"], data["description"], data["brief"], json.dumps(data["tools"]), data["max_steps"],
            json.dumps(data["models"]), data["base"])
    if agent_id:
        cur = registry.execute("UPDATE squad_agents SET name=?, description=?, brief=?, tools_json=?, max_steps=?, "
                               "models_json=?, base=?, updated_at=? WHERE id=?", (*cols, now, agent_id))
        if not cur.rowcount:
            raise ValueError("没有这个成员。")
        return agent_key(agent_id)
    cur = registry.execute("INSERT INTO squad_agents(name,description,brief,tools_json,max_steps,models_json,base,"
                           "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)", (*cols, now, now))
    return agent_key(int(cur.lastrowid))


def delete_agent(registry: Registry, key: str) -> None:
    a = get_agent(registry, key)
    if a is None:
        raise ValueError("没有这个成员。")
    used = [t["name"] for t in teams(registry) if key in t["members"]]
    if used:
        raise ValueError("这个成员还在小队里。先把它从小队里移除。")
    registry.execute("DELETE FROM squad_agents WHERE id=?", (a["id"],))


# ------------------------------------------------------------------ teams
def _team(row) -> dict:
    d = dict(row)
    d["members"] = json.loads(d.pop("members_json") or "[]")
    d["lead_models"] = json.loads(d.pop("lead_models_json") or "[]")
    return d


def teams(registry: Registry) -> list[dict]:
    ensure_schema(registry)
    return [_team(r) for r in registry.query("SELECT * FROM squad_teams ORDER BY updated_at DESC, id DESC")]


def get_team(registry: Registry, team_id: int) -> dict | None:
    ensure_schema(registry)
    r = registry.one("SELECT * FROM squad_teams WHERE id=?", (team_id,))
    return _team(r) if r else None


def valid_member(registry: Registry, key: str) -> bool:
    return key in builtin_members() or get_agent(registry, key) is not None


def clean_team(registry: Registry, body: dict, known_models: dict, skip=lambda key: False) -> dict:
    name = str(body.get("name") or "").strip()[:60]
    if not name:
        raise ValueError("名字不能为空")
    members = []
    for k in body.get("members") or []:
        k = str(k)
        if k not in members and valid_member(registry, k):
            members.append(k)
    if not members:
        raise ValueError("请至少加入一位成员。")
    if len(members) > MAX_MEMBERS:
        raise ValueError("一个小队最多 8 位成员。")
    final = str(body.get("final_member") or "")
    if final not in members:
        final = "writer" if "writer" in members else members[-1]
    scope = str(body.get("scope") or "")
    if not valid_scope(registry, scope):
        raise ValueError("范围无效，请重新选择。")
    lead_brief = str(body.get("lead_brief") or "").strip()
    if len(lead_brief) > BRIEF_LIMIT:
        raise ValueError("指令太长了（最多 4000 字）。")
    template = str(body.get("template") or "")
    return {"name": name, "description": str(body.get("description") or "").strip()[:500], "scope": scope,
            "lead_brief": lead_brief, "lead_models": clean_models(body.get("lead_models"), known_models, skip),
            "members": members, "final_member": final,
            "template": template if template in roles.TEMPLATES else ""}


def save_team(registry: Registry, data: dict, team_id: int | None = None) -> int:
    ensure_schema(registry)
    now = now_iso()
    cols = (data["name"], data["description"], data["scope"], data["lead_brief"], json.dumps(data["lead_models"]),
            json.dumps(data["members"]), data["final_member"], data["template"])
    if team_id:
        cur = registry.execute("UPDATE squad_teams SET name=?, description=?, scope=?, lead_brief=?, lead_models_json=?, "
                               "members_json=?, final_member=?, template=?, updated_at=? WHERE id=?",
                               (*cols, now, team_id))
        if not cur.rowcount:
            raise ValueError("没有这个小队。")
        return team_id
    cur = registry.execute("INSERT INTO squad_teams(name,description,scope,lead_brief,lead_models_json,members_json,"
                           "final_member,template,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                           (*cols, now, now))
    return int(cur.lastrowid)


def delete_team(registry: Registry, team_id: int) -> None:
    registry.execute("DELETE FROM squad_teams WHERE id=?", (team_id,))


def from_template(key: str, tr=str) -> dict:
    """A new team pre-filled from a built-in squad."""
    t = roles.TEMPLATES[key]
    brief = t.lead_brief
    for k, v in _GENERIC.items():
        brief = brief.replace("{" + k + "}", str(v))
    return {"name": tr(str(t.label)), "description": tr(str(t.description)), "scope": "", "lead_brief": brief.strip(),
            "lead_models": [], "members": list(t.members), "final_member": t.final_member, "template": key}


# ------------------------------------------------------------------ scope
def valid_scope(registry: Registry, scope: str) -> bool:
    if scope in ("", "star"):
        return True
    if scope.startswith("u:"):
        return bool(scope[2:])
    if scope.startswith("c:") and scope[2:].isdigit():
        return registry.one("SELECT 1 FROM collections WHERE id=?", (int(scope[2:]),)) is not None
    if scope.startswith("f:"):
        return registry.field_by_slug(scope[2:]) is not None
    if scope.startswith("q:") and scope[2:].isdigit():
        return registry.one("SELECT 1 FROM evidence_questions WHERE id=?", (int(scope[2:]),)) is not None
    if scope.startswith("p:") and scope[2:].isdigit():
        from .. import projects

        return projects.get(registry, int(scope[2:])) is not None
    return False


def scope_ids(registry: Registry, scope: str) -> list[int] | None:
    """Paper ids of a scope; None for the whole library."""
    if scope.startswith("q:"):
        rows = registry.query("SELECT DISTINCT paper_id FROM evidence_entries WHERE question_id=? AND paper_id IS NOT NULL",
                              (int(scope[2:]),))
        return [r["paper_id"] for r in rows]
    from ..qa import scope_paper_ids

    ids = scope_paper_ids(registry, scope)
    return None if ids is None else [i for i in ids if i > 0]


def scope_options(registry: Registry, tr=str) -> list[tuple[str, str]]:
    """(value, label) for the scope select: library, star, purpose tags, groups, fields, questions."""
    from .. import evidence
    from .. import purposes as _purposes

    out = [("", tr("整个文献库")), ("star", "★ " + tr("星标"))]
    try:
        from .. import projects

        out += [(f"p:{p['id']}", tr("研究项目") + " · " + p["name"]) for p in projects.all_projects(registry)]
    except Exception:  # noqa: BLE001
        pass
    try:
        out += [(f"u:{u['tag']}", "# " + tr(str(u["label"]))) for u in _purposes.counts(registry)]
    except Exception:  # noqa: BLE001 - optional tables
        pass

    def walk(nodes, depth=0):
        for g in nodes:
            out.append((f"c:{g['id']}", tr("分组") + " · " + "　" * depth + g["name"]))
            walk(g.get("children") or [], depth + 1)
    try:
        walk(registry.collection_tree())
    except Exception:  # noqa: BLE001
        pass
    out += [(f"f:{f['slug']}", tr("学科") + " · " + (f["name_zh"] or f["name_en"])) for f in registry.active_fields()]
    try:
        out += [(f"q:{q['id']}", tr("研究问题") + " · " + q["title"]) for q in evidence.questions(registry)]
    except Exception:  # noqa: BLE001
        pass
    return out


def scope_label(registry: Registry, scope: str, tr=str) -> str:
    return dict(scope_options(registry, tr)).get(scope, scope or tr("整个文献库"))


# ------------------------------------------------------------------ the snapshot a run keeps
def snapshot(registry: Registry, s: dict, members: list[str], final: str, name: str, description: str = "",
             scope: str = "", lead_brief: str = "", lead_models: list | None = None, team_id: int | None = None,
             tr=str) -> dict:
    out = []
    for k in members:
        v = member_view(registry, k, s, tr)
        if v is None:
            continue
        brief = v["brief"] + (f"\n\nTHE RESEARCHER'S EXTRA INSTRUCTIONS FOR THIS ROLE:\n{v['extra']}" if v.get("extra") else "")
        out.append({"key": k, "label": v["name"], "brief": brief, "tools": v["tools"], "max_steps": v["max_steps"],
                    "models": v["models"], "base": v["base"]})
    if not out:
        raise ValueError("请至少加入一位成员。")
    keys = [m["key"] for m in out]
    ids = scope_ids(registry, scope) if scope else None
    return {"team_id": team_id, "name": name, "description": description, "scope": scope,
            "scope_label": scope_label(registry, scope, tr) if scope else "",
            "scope_ids": (ids or [])[:MAX_SCOPE_PAPERS] if ids is not None else None,
            "lead_brief": lead_brief, "lead_models": lead_models or [], "members": out,
            "final": final if final in keys else keys[-1]}


def template_of(snap: dict) -> roles.Template:
    members = {m["key"]: roles.Member(m["key"], m["label"], m["brief"], list(m["tools"]), int(m["max_steps"]))
               for m in snap["members"]}
    return roles.Template(key="team", label=snap["name"], description=snap.get("description", ""),
                          lead_brief="", members=members, final_member=snap["final"])


def role_settings(s: dict, snap: dict) -> dict:
    """Squad settings for one run: each member gets its own models (or its base role's), the lead
    the team's models when it has some."""
    import copy

    out = copy.deepcopy(s)
    main = [{"model": "main", "effort": ""}]
    for m in snap["members"]:
        if m["key"] in out["roles"] and not m["models"]:
            continue
        base = out["roles"].get(m.get("base") or "") or {}
        out["roles"][m["key"]] = {"candidates": m["models"] or base.get("candidates") or main, "extra": "",
                                  "max_steps": None}
    if snap.get("lead_models"):
        out["roles"]["lead"] = {**out["roles"].get("lead", {}), "candidates": snap["lead_models"]}
    return out


def estimate_calls(snap: dict, solo: bool = False) -> dict[str, int]:
    """Rough calls: each non-final member about two tasks of most of its steps, the final one task."""
    if solo:
        m = snap["members"][0]
        return {m["key"]: max(2, round(m["max_steps"] * 0.7))}
    calls = {"lead": 3}
    for m in snap["members"]:
        tasks_n = 1 if m["key"] == snap["final"] else 2
        calls[m["key"]] = max(2, round(m["max_steps"] * 0.7 * tasks_n))
    return calls
