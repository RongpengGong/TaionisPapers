"""Read-only, user-selected PaperMap sources, bound to the exact preview for one turn."""
from __future__ import annotations

import hashlib
import json
import re

from .. import i18n, meeting_sources, query, study

KINDS = {"paper", "minutes", "discussion", "comparison", "memory", "history"}
KIND_LABELS = {"paper": "论文与证据对照", "minutes": "会议纪要", "discussion": "会议讨论",
               "comparison": "已保存的论文对比", "memory": "科研记忆", "history": "工作台历史"}
STANCES = {"supports": "支持", "opposes": "相反", "pending": "待核对"}
PAGE = 24
MAX_ITEMS = 32
MAX_CHARS = 60000
MISSING = "资料已更新或不可用，请重新选择并预览。"
INVALID = "请选择 1 到 32 份资料。"


def _tr(config, key):
    return i18n.translate(i18n.config_language(config), key)


def _saved(config):
    root = config.knowledge_dir.resolve() / "comparisons"
    if root.is_dir() and not root.is_symlink():
        for path in sorted(root.glob("*.md"), reverse=True):
            if not path.is_symlink() and path.is_file() and not path.name.startswith("."):
                yield path


def _entry(kind, key, title, hint=""):
    return {"kind": kind, "id": str(key), "title": (title or f"#{key}")[:260], "hint": str(hint or "")[:140]}


def search(config, db, kind: str, words: str, offset: int) -> dict:
    if kind not in KINDS or not 0 <= offset <= 1_000_000:
        raise ValueError(INVALID)
    tokens = words.strip().casefold()[:160].split()[:8]
    if kind == "comparison":
        candidates = [p for p in _saved(config) if all(w in p.stem.casefold() for w in tokens)]
        items = [_entry(kind, p.name, p.stem) for p in candidates[offset:offset + PAGE + 1]]
    else:
        if kind == "paper":
            base = """SELECT id,coalesce(nullif(title,''), doi) title,
                trim(coalesce(first_author,'')||' '||coalesce(year,'')||' · '||coalesce(journal,'')) hint,
                coalesce(doi,'') extra,id recent FROM papers WHERE status!='ignored'"""
        elif kind in ("minutes", "discussion"):
            condition = "kind='summary'" if kind == "minutes" else "kind!='summary'"
            base = f"""SELECT id,title,created hint,'' extra,id recent FROM meetings m WHERE deleted=''
                AND EXISTS (SELECT 1 FROM meeting_turns WHERE room=m.id AND {condition} AND trim(text)!='')"""
        elif kind == "history":
            base = """SELECT s.id,s.title,coalesce(p.name,'') hint,'' extra,s.updated_at recent
                FROM wb_sessions s JOIN wb_projects p ON p.id=s.project_id
                WHERE EXISTS(SELECT 1 FROM wb_events e WHERE e.session_id=s.id AND e.kind='agent')"""
        else:
            base = """SELECT id,title,updated_at hint,body extra,updated_at recent
                FROM research_memories WHERE archived=0"""
        cond = "".join(" AND instr(lower(coalesce(title,'')||' '||hint||' '||extra),?)>0" for _ in tokens)
        rows = db.query(f"""SELECT id,title,hint FROM ({base}) WHERE 1 {cond}
                         ORDER BY recent DESC, id DESC LIMIT ? OFFSET ?""", (*tokens, PAGE + 1, offset))
        items = [_entry(kind, row["id"], row["title"], row["hint"]) for row in rows]
    return {"items": items[:PAGE], "next": offset + PAGE if len(items) > PAGE else None}


def _number(value):
    if not re.fullmatch(r"[1-9][0-9]{0,17}", str(value)):
        raise ValueError(INVALID)
    return int(value)


def _paper(config, db, key: int, item):
    p = db.one("SELECT * FROM papers WHERE id=? AND status!='ignored'", (key,))
    if not p:
        raise ValueError(MISSING)
    title = p["title"] or p["doi"] or f"#{key}"
    ref = _entry("paper", key, title)
    ref["url"] = f"/?id={key}"
    info = [str(x) for x in (p["first_author"], p["year"], p["journal"], p["doi"]) if x]
    lines = [" · ".join(info)]
    if item.get("page") is not None:
        page = _number(item["page"])
        try:
            result = query.pages(db, "", config.knowledge_dir, key, page, page, max_chars=18000)
        except (query.NotFound, OSError, RuntimeError) as exc:
            raise ValueError(MISSING) from exc
        row = result["pages"][0] if result["pages"] else {}
        if row.get("page") != page or not (row.get("text") or "").strip():
            raise ValueError("这一页没有可读取的文字，请更换页码。")
        lines.append(f"[PDF p.{page}]\n{row['text']}")
        ref.update(page=page, url=f"/reader/{key}?page={page}")
    else:
        if p["abstract"]:
            lines.append(_tr(config, "摘要") + "\n" + p["abstract"][:4000])
        if p["card_override"]:
            lines.append(_tr(config, "已编辑卡片") + "\n" + p["card_override"][:6000])
        result = study.compare(db, [study.Paper(key, title, None, "", "", "")])["papers"][0]
        if not p["card_override"]:
            fields = []
            for name, label in (("sample_source", "样本来源"), ("size", "样本量"), ("analysis_unit", "分析单位"),
                                ("methods", "方法"), ("findings", "发现"), ("limitations", "局限")):
                value = result["card"][name]
                if value:
                    fields.append(_tr(config, label) + "  " + (" · ".join(value) if isinstance(value, list) else value))
            if fields:
                lines.append(_tr(config, "卡片对照（需核对原文）") + "\n" + "\n".join(fields))
        for evidence in result["entries"][:20]:
            quote = str(evidence.get("quote") or "").strip()
            if quote:
                stance = _tr(config, STANCES.get(evidence["stance"], "待核对"))
                lines.append(f"[E{evidence['id']} p.{evidence['page']}] {evidence['title']} "
                             f"({stance})\n{quote}")
        if len(lines) == 1:
            lines.append(_tr(config, "仅有书目信息，未提供摘要或原文。"))
    return ref, "\n\n".join(x for x in lines if x)


def _material(config, db, item):
    if not isinstance(item, dict) or str(item.get("kind")) not in KINDS:
        raise ValueError(INVALID)
    kind = item["kind"]
    if kind == "comparison":
        path = next((p for p in _saved(config) if p.name == item.get("id")), None)
        if path is None or path.stat().st_size > 4_000_000:
            raise ValueError(MISSING)
        with path.open(encoding="utf-8") as f:
            text = f.read(MAX_CHARS + 1)
        return _entry(kind, path.name, path.stem), text
    key = _number(item.get("id"))
    if kind == "paper":
        return _paper(config, db, key, item)
    if kind in {"minutes", "discussion"}:
        meeting = db.one("SELECT id,title FROM meetings WHERE id=? AND deleted=''", (key,))
        if meeting:
            minutes = kind == "minutes"
            match = "kind='summary'" if minutes else "kind!='summary'"
            turns = db.query(f"""SELECT * FROM meeting_turns WHERE room=? AND {match} AND trim(text)!=''
                               ORDER BY id DESC LIMIT ?""", (key, 1 if minutes else 101))
            if turns:
                ref = _entry(kind, key, meeting["title"])
                ref["url"] = f"/meetings/{key}"
                lines = [f"[#{r['id']} · {r['speaker']}] {meeting_sources.plain(r)}" for r in reversed(turns[:100])]
                if len(turns) > 100:
                    lines.insert(0, _tr(config, "（仅列最近 100 条发言）"))
                return ref, "\n\n".join(lines)
    elif kind == "memory":
        row = db.one("SELECT id,title,body,project_id FROM research_memories WHERE id=? AND archived=0", (key,))
        if row:
            ref = _entry(kind, key, row["title"])
            ref["url"] = "/memory" + (f"?project={row['project_id']}" if row["project_id"] else "")
            return ref, row["body"]
    else:
        row = db.one("SELECT id,title FROM wb_sessions WHERE id=?", (key,))
        if row:
            events = db.query("""SELECT kind,data FROM wb_events WHERE session_id=? AND kind IN ('agent','user')
                                 ORDER BY id DESC LIMIT 24""", (key,))
            lines = []
            for r in reversed(events):
                data = json.loads(r["data"])
                speaker = _tr(config, "用户") if r["kind"] == "user" else data.get("member", "Agent")
                lines.append(f"[{speaker}] {data.get('text','')}")
            if lines:
                ref = _entry(kind, key, row["title"])
                ref["url"] = f"/workbench?session={key}"
                return ref, "\n\n".join(lines)
    raise ValueError(MISSING)


def packet(config, db, items: list, *, verify: str | None = None):
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
        raise ValueError(INVALID)
    refs, blocks, seen = [], [], set()
    budget = min(24000, MAX_CHARS // len(items))
    for item in items:
        ref, text = _material(config, db, item)
        key = (ref["kind"], ref["id"], ref.get("page"))
        if key in seen:
            raise ValueError(INVALID)
        seen.add(key)
        index = len(refs) + 1
        ref["truncated"] = len(text) > budget
        if ref["truncated"]:
            text = ("…\n" + text[-budget:]) if ref["kind"] in {"history", "discussion"} else (text[:budget] + "\n…")
        refs.append(ref)
        label = _tr(config, KIND_LABELS[ref["kind"]])
        blocks.append(f"[S{index} · {label}] {ref['title']}\n{text}")
    content = "\n\n".join(blocks)
    digest = hashlib.sha256(json.dumps([refs, content], ensure_ascii=False).encode()).hexdigest()
    if verify is not None and digest != verify:
        raise ValueError(MISSING)
    return {"refs": refs, "content": content, "digest": digest}
