"""CHANGE commands: tidy-up edits. Each preview says what will change; each apply returns what it replaced
so the batch can be undone."""
from __future__ import annotations

import json

from ..registry import now_iso
from .core import CmdError, Ctx, as_bool, as_int, as_str, command, labels, paper_ids

WHERE_DOC = "paper_ids (list, or 'selected' / 'current') or where:{<list_papers filters>}"


def ids_of(ctx: Ctx, args: dict, **kw) -> list[int]:
    """Papers named directly, or every paper a list_papers filter matches (frozen when the sheet is made)."""
    if isinstance(args.get("where"), dict) and not args.get("paper_ids"):
        from .cmd_read import find_ids

        ids, _ = find_ids(ctx, {**args["where"], "limit": 5000})
        if not ids:
            raise CmdError("no paper matches the filter")
        args["paper_ids"] = ids          # the sheet keeps exactly these
        args.pop("where", None)
        return ids
    return paper_ids(ctx, args, **kw)


def sheet(ctx: Ctx, title: str, ids: list[int] | None = None, detail: str = "", warn: str = "", **extra) -> dict:
    out = {"title": title, "count": len(ids or []), "papers": labels(ctx, ids or [])}
    if detail:
        out["detail"] = detail
    if warn:
        out["warn"] = warn
    out.update(extra)
    return out


def _col(ctx: Ctx, ids: list[int], col: str) -> dict:
    return {str(r["id"]): r[col] for r in ctx.registry.query(
        f"SELECT id, {col} FROM papers WHERE id IN ({','.join('?' * len(ids))})", tuple(ids))}


def _refresh(ctx: Ctx, ids) -> None:
    def go():
        for i in ids:
            try:
                ctx.pipeline._refresh_card(int(i))  # noqa: SLF001
            except Exception:  # noqa: BLE001
                pass
    ctx.registry.start_worker(go, "assistant-card-refresh")


# ------------------------------------------------------------------ star / reading status
def _star_preview(ctx, args):
    ids = ids_of(ctx, args)
    on = as_bool(args, "on")
    t = ctx.tr("加星标") if on else ctx.tr("去掉星标")
    return sheet(ctx, t, ids)


def _restore_col(col):
    def undo(ctx, data):
        for pid, v in data["before"].items():
            ctx.registry.execute(f"UPDATE papers SET {col}=? WHERE id=?", (v, int(pid)))
        _refresh(ctx, data["before"].keys())
        return f"{len(data['before'])}"
    return undo


@command("set_star", "change", f"set_star({WHERE_DOC}, on: bool) — star or unstar papers.",
         preview=_star_preview, undo=_restore_col("starred"))
def set_star(ctx, args):
    ids = ids_of(ctx, args)
    before = _col(ctx, ids, "starred")
    on = 1 if as_bool(args, "on") else 0
    changed = [i for i in ids if (before[str(i)] or 0) != on]
    for i in changed:
        ctx.registry.execute("UPDATE papers SET starred=? WHERE id=?", (on, i))
    _refresh(ctx, changed)
    return {"done": len(changed), "skipped": len(ids) - len(changed), "undo": {"before": {str(i): before[str(i)] for i in changed}}}


READ = ("unread", "reading", "read")


def _read_preview(ctx, args):
    st = as_str(args, "status", limit=10)
    if st not in READ:
        raise CmdError("status must be unread, reading or read")
    ids = ids_of(ctx, args)
    return sheet(ctx, ctx.tr({"unread": "标为未读", "reading": "标为在读", "read": "标为已读"}[st]), ids)


def _read_undo(ctx, data):
    for pid, (st, at) in data["before"].items():
        ctx.registry.execute("UPDATE papers SET read_status=?, read_at=? WHERE id=?", (st, at, int(pid)))
    _refresh(ctx, data["before"].keys())
    return ""


@command("set_read_status", "change", f"set_read_status({WHERE_DOC}, status: unread|reading|read).",
         preview=_read_preview, undo=_read_undo)
def set_read_status(ctx, args):
    ids = ids_of(ctx, args)
    st = as_str(args, "status", limit=10)
    rows = {str(r["id"]): (r["read_status"], r["read_at"]) for r in ctx.registry.query(
        f"SELECT id, read_status, read_at FROM papers WHERE id IN ({','.join('?' * len(ids))})", tuple(ids))}
    changed = [i for i in ids if (rows[str(i)][0] or "unread") != st]
    for i in changed:
        ctx.registry.execute("UPDATE papers SET read_status=?, read_at=COALESCE(?, read_at) WHERE id=?",
                             (st, now_iso() if st == "read" else None, i))
    _refresh(ctx, changed)
    return {"done": len(changed), "skipped": len(ids) - len(changed), "undo": {"before": {str(i): rows[str(i)] for i in changed}}}


# ------------------------------------------------------------------ purpose tags
def _tag(args):
    from .. import purposes

    tag = purposes.clean(as_str(args, "tag", limit=40))
    if not tag:
        raise CmdError("tag is empty")
    # the preset keys, also when the model names them differently (or by their Chinese label)
    alias = {"cite_intro": "intro", "introduction": "intro", "methods_ref": "methods", "method": "methods",
             "data_source": "data", "figure_ref": "figure", "close_read": "toread", "to_read": "toread", "read": "toread"}
    tag = alias.get(tag.lower(), tag)
    for key, label in purposes.PRESETS.items():
        if tag == str(label):
            return key
    return tag


def _purpose_preview(ctx, args):
    from .. import purposes

    ids, tag = ids_of(ctx, args), _tag(args)
    on = as_bool(args, "on")
    return sheet(ctx, (ctx.tr("加用途标签") if on else ctx.tr("去掉用途标签")) + f"「{ctx.tr(str(purposes.label(tag)))}」", ids)


def _purpose_undo(ctx, data):
    from .. import purposes

    purposes.set_tag(ctx.registry, data["ids"], data["tag"], not data["on"])
    return ""


@command("set_purpose", "change",
         f"set_purpose({WHERE_DOC}, tag, on: bool) — purpose tags: intro (citable in the introduction), "
         "methods (method reference), discussion, data (data source), figure (figure reference), toread (to read closely) or any custom word.", preview=_purpose_preview, undo=_purpose_undo)
def set_purpose(ctx, args):
    from .. import purposes

    ids, tag, on = ids_of(ctx, args), _tag(args), as_bool(args, "on")
    purposes.ensure_schema(ctx.registry)
    had = {r["paper_id"] for r in ctx.registry.query("SELECT paper_id FROM paper_purposes WHERE tag=?", (tag,))}
    changed = [i for i in ids if (i in had) != on]
    purposes.set_tag(ctx.registry, changed, tag, on)
    return {"done": len(changed), "skipped": len(ids) - len(changed), "undo": {"ids": changed, "tag": tag, "on": on}}


# ------------------------------------------------------------------ groups (分组)
def _group(ctx, args, create_ok=True):
    v = args.get("collection_id") or args.get("collection")
    if v in (None, ""):
        raise CmdError("collection (id or name) is required")
    if str(v).isdigit():
        if ctx.registry.one("SELECT 1 FROM collections WHERE id=?", (int(v),)) is None:
            raise CmdError(f"no group {v}")
        return int(v), None
    row = ctx.registry.one("SELECT id FROM collections WHERE name=?", (str(v).strip(),))
    if row:
        return row["id"], None
    if not create_ok:
        raise CmdError(f"no group named '{v}'")
    return None, str(v).strip()[:80]


def _gp_preview(ctx, args):
    ids = ids_of(ctx, args)
    cid, new = _group(ctx, args, as_bool(args, "on"))
    name = new or ctx.registry.collection_path(cid)
    on = as_bool(args, "on")
    return sheet(ctx, (ctx.tr("加入分组") if on else ctx.tr("移出分组")) + f"「{name}」", ids,
                 ctx.tr("会新建这个分组") if new else "")


def _gp_undo(ctx, data):
    reg = ctx.registry
    if data["on"]:
        reg.remove_from_collection(data["cid"], data["ids"])
        if data.get("created") and not reg.one("SELECT 1 FROM paper_collections WHERE collection_id=?", (data["cid"],)):
            reg.delete_collection(data["cid"])
    else:
        reg.add_to_collection(data["cid"], data["ids"])
    return ""


@command("group_papers", "change",
         f"group_papers({WHERE_DOC}, collection: id or name, on: bool) — add papers to a group (a new name creates it) or take them out.",
         preview=_gp_preview, undo=_gp_undo)
def group_papers(ctx, args):
    reg = ctx.registry
    ids, on = ids_of(ctx, args), as_bool(args, "on")
    cid, new = _group(ctx, args, on)
    if new:
        cid = reg.create_collection(new)
    have = {r["paper_id"] for r in reg.query("SELECT paper_id FROM paper_collections WHERE collection_id=?", (cid,))}
    changed = [i for i in ids if (i in have) != on]
    if on:
        reg.add_to_collection(cid, changed)
    else:
        reg.remove_from_collection(cid, changed)
    return {"done": len(changed), "skipped": len(ids) - len(changed),
            "undo": {"cid": cid, "ids": changed, "on": on, "created": bool(new)}}


def _gc_preview(ctx, args):
    name = as_str(args, "name", limit=80)
    if ctx.registry.one("SELECT 1 FROM collections WHERE name=?", (name,)):
        raise CmdError("a group with this name exists")
    return sheet(ctx, ctx.tr("新建分组") + f"「{name}」")


@command("group_create", "change", "group_create(name, parent_id?) — a new group.", preview=_gc_preview,
         undo=lambda ctx, d: ctx.registry.delete_collection(d["cid"]) and "")
def group_create(ctx, args):
    parent = as_int(args, "parent_id", 0) or None
    return {"done": 1, "undo": {"cid": ctx.registry.create_collection(as_str(args, "name", limit=80), parent)}}


def _grn_preview(ctx, args):
    cid, _ = _group(ctx, args, False)
    return sheet(ctx, ctx.tr("分组改名") + f"「{ctx.registry.collection_path(cid)}」→「{as_str(args, 'name', limit=80)}」")


@command("group_rename", "change", "group_rename(collection, name) — rename a group.", preview=_grn_preview,
         undo=lambda ctx, d: ctx.registry.rename_collection(d["cid"], d["name"]) or "")
def group_rename(ctx, args):
    cid, _ = _group(ctx, args, False)
    old = ctx.registry.one("SELECT name FROM collections WHERE id=?", (cid,))["name"]
    ctx.registry.rename_collection(cid, as_str(args, "name", limit=80))
    return {"done": 1, "undo": {"cid": cid, "name": old}}


def _gm_preview(ctx, args):
    cid, _ = _group(ctx, args, False)
    parent = as_int(args, "parent_id", 0) or None
    if parent and cid in ([parent] + ctx.registry.collection_descendants(cid)):
        raise CmdError("a group cannot move into itself")
    where = ctx.registry.collection_path(parent) if parent else ctx.tr("顶层")
    return sheet(ctx, ctx.tr("移动分组") + f"「{ctx.registry.collection_path(cid)}」→ {where}")


@command("group_move", "change", "group_move(collection, parent_id: id or 0 for top level) — move a group.",
         preview=_gm_preview, undo=lambda ctx, d: ctx.registry.move_collection(d["cid"], d["parent"]) or "")
def group_move(ctx, args):
    cid, _ = _group(ctx, args, False)
    old = ctx.registry.one("SELECT parent_id FROM collections WHERE id=?", (cid,))["parent_id"]
    ctx.registry.move_collection(cid, as_int(args, "parent_id", 0) or None)
    return {"done": 1, "undo": {"cid": cid, "parent": old}}


def _gmerge_preview(ctx, args):
    src = _group(ctx, {"collection": args.get("source")}, False)[0]
    dst = _group(ctx, {"collection": args.get("target")}, False)[0]
    if src == dst:
        raise CmdError("source and target are the same group")
    if ctx.registry.one("SELECT 1 FROM collections WHERE parent_id=?", (src,)):
        raise CmdError("the source group has subgroups; move them first")
    n = ctx.registry.one("SELECT count(*) n FROM paper_collections WHERE collection_id=?", (src,))["n"]
    return sheet(ctx, ctx.tr("合并分组") + f"「{ctx.registry.collection_path(src)}」→「{ctx.registry.collection_path(dst)}」",
                 detail=f"{n} " + ctx.tr("篇论文移过去，原分组删除"))


def _gmerge_undo(ctx, d):
    reg = ctx.registry
    cid = reg.create_collection(d["name"], d["parent"])
    reg.add_to_collection(cid, d["ids"])
    reg.remove_from_collection(d["target"], d["added"])
    return ""


@command("group_merge", "change", "group_merge(source, target) — move every paper of one group into another and delete the first.",
         preview=_gmerge_preview, undo=_gmerge_undo)
def group_merge(ctx, args):
    reg = ctx.registry
    src = _group(ctx, {"collection": args.get("source")}, False)[0]
    dst = _group(ctx, {"collection": args.get("target")}, False)[0]
    row = reg.one("SELECT name, parent_id FROM collections WHERE id=?", (src,))
    ids = [r["paper_id"] for r in reg.query("SELECT paper_id FROM paper_collections WHERE collection_id=?", (src,))]
    have = {r["paper_id"] for r in reg.query("SELECT paper_id FROM paper_collections WHERE collection_id=?", (dst,))}
    added = [i for i in ids if i not in have]
    reg.add_to_collection(dst, added)
    reg.delete_collection(src)
    return {"done": len(ids), "undo": {"name": row["name"], "parent": row["parent_id"], "ids": ids, "target": dst, "added": added}}


# ------------------------------------------------------------------ research projects
def _project(ctx, args):
    from .. import projects

    projects.ensure_schema(ctx.registry)
    v = args.get("project_id") or args.get("project")
    if v in (None, ""):
        raise CmdError("project_id is required")
    p = projects.get(ctx.registry, int(v)) if str(v).isdigit() else \
        ctx.registry.one("SELECT * FROM research_projects WHERE name=?", (str(v),))
    if p is None:
        raise CmdError(f"no project '{v}'")
    return p


def _pp_preview(ctx, args):
    p, ids, on = _project(ctx, args), ids_of(ctx, args), as_bool(args, "on")
    return sheet(ctx, (ctx.tr("加入研究项目") if on else ctx.tr("移出研究项目")) + f"「{p['name']}」", ids)


def _pp_undo(ctx, d):
    from .. import projects

    for i in d["ids"]:
        projects.link(ctx.registry, d["pid"], "paper", i, not d["on"])
    return ""


@command("project_papers", "change", f"project_papers(project_id or name, {WHERE_DOC}, on: bool) — add papers to a research project or take them out.",
         preview=_pp_preview, undo=_pp_undo)
def project_papers(ctx, args):
    from .. import projects

    p, ids, on = _project(ctx, args), ids_of(ctx, args), as_bool(args, "on")
    have = {int(x) for x in projects.links(ctx.registry, p["id"]).get("paper", [])}
    changed = [i for i in ids if (i in have) != on]
    for i in changed:
        projects.link(ctx.registry, p["id"], "paper", i, on)
    return {"done": len(changed), "skipped": len(ids) - len(changed), "undo": {"pid": p["id"], "ids": changed, "on": on}}


def _pc_preview(ctx, args):
    name = as_str(args, "name", limit=120)
    if ctx.registry.one("SELECT 1 FROM research_projects WHERE name=?", (name,)) if \
            ctx.registry.one("SELECT 1 FROM sqlite_master WHERE name='research_projects'") else None:
        raise CmdError("a project with this name exists")
    return sheet(ctx, ctx.tr("新建研究项目") + f"「{name}」", detail=as_str(args, "goal", required=False, limit=400))


@command("project_create", "change", "project_create(name, goal?) — a new research project.", preview=_pc_preview,
         undo=lambda ctx, d: __import__("papermap.projects", fromlist=["x"]).delete(ctx.registry, d["pid"]) or "")
def project_create(ctx, args):
    from .. import projects

    return {"done": 1, "undo": {"pid": projects.create(ctx.registry, as_str(args, "name", limit=120),
                                                      as_str(args, "goal", required=False, limit=3000))}}


def _pu_preview(ctx, args):
    p = _project(ctx, args)
    bits = []
    if args.get("name"):
        bits.append(ctx.tr("改名") + f"「{as_str(args, 'name', limit=120)}」")
    if args.get("goal") is not None and str(args.get("goal")).strip():
        bits.append(ctx.tr("改目标"))
    if "archived" in args:
        bits.append(ctx.tr("归档") if as_bool(args, "archived") else ctx.tr("恢复为进行中"))
    if not bits:
        raise CmdError("nothing to change")
    return sheet(ctx, ctx.tr("修改研究项目") + f"「{p['name']}」：" + "，".join(bits),
                 detail=as_str(args, "goal", required=False, limit=400))


def _pu_undo(ctx, d):
    from .. import projects

    projects.update(ctx.registry, d["pid"], name=d["name"], goal=d["goal"], status=d["status"])
    return ""


@command("project_update", "change", "project_update(project_id, name?, goal?, archived?: bool) — rename, rewrite the goal, archive or reopen.",
         preview=_pu_preview, undo=_pu_undo)
def project_update(ctx, args):
    from .. import projects

    p = _project(ctx, args)
    kw = {}
    if args.get("name"):
        kw["name"] = as_str(args, "name", limit=120)
    if args.get("goal") is not None and str(args.get("goal")).strip():
        kw["goal"] = as_str(args, "goal", limit=3000)
    if "archived" in args:
        kw["status"] = "archived" if as_bool(args, "archived") else "active"
    projects.update(ctx.registry, p["id"], **kw)
    return {"done": 1, "undo": {"pid": p["id"], "name": p["name"], "goal": p["goal"], "status": p["status"]}}


LINK_KINDS = {"question": "question", "collection": "collection", "group": "collection", "field": "field"}


def _pl_preview(ctx, args):
    p = _project(ctx, args)
    kind = LINK_KINDS.get(as_str(args, "kind", limit=20))
    if not kind:
        raise CmdError("kind must be question, collection or field")
    ref = as_str(args, "ref", limit=120)
    on = as_bool(args, "on")
    return sheet(ctx, (ctx.tr("挂到研究项目") if on else ctx.tr("从研究项目取下")) + f"「{p['name']}」：{kind} {ref}")


@command("project_link", "change", "project_link(project_id, kind: question|collection|field, ref: id or slug, on: bool) — attach a research question, group or field to a project.",
         preview=_pl_preview,
         undo=lambda ctx, d: __import__("papermap.projects", fromlist=["x"]).link(ctx.registry, d["pid"], d["kind"], d["ref"], not d["on"]) or "")
def project_link(ctx, args):
    from .. import projects

    p = _project(ctx, args)
    kind = LINK_KINDS[as_str(args, "kind", limit=20)]
    ref = as_str(args, "ref", limit=120)
    ref = int(ref) if kind in ("question", "collection") and ref.isdigit() else ref
    on = as_bool(args, "on")
    projects.link(ctx.registry, p["id"], kind, ref, on)
    return {"done": 1, "undo": {"pid": p["id"], "kind": kind, "ref": ref, "on": on}}


# ------------------------------------------------------------------ trial area
def _trial_ids(ctx, args):
    ids = ids_of(ctx, args)
    rows = _col(ctx, ids, "trial")
    return [i for i in ids if rows[str(i)]]


def _keep_preview(ctx, args):
    ids = _trial_ids(ctx, args)
    if not ids:
        raise CmdError("none of these papers is in the trial area")
    return sheet(ctx, ctx.tr("收录到文献库"), ids, ctx.tr("收录后补做分类（每篇调用一次模型）"))


def _keep_undo(ctx, d):
    for i in d["ids"]:
        ctx.registry.execute("UPDATE papers SET trial=1, trial_at=COALESCE(trial_at, ?) WHERE id=?", (now_iso(), i))
    return ""


@command("trial_keep", "change", f"trial_keep({WHERE_DOC}) — move trial-area papers into the library (they get classified).",
         preview=_keep_preview, undo=_keep_undo)
def trial_keep(ctx, args):
    from .. import trial

    ids = _trial_ids(ctx, args)
    r = trial.batch(ctx.pipeline, ids, "keep")
    return {"done": len(r.get("done") or []), "failed": len(r.get("failed") or []), "undo": {"ids": r.get("done") or []}}


def _drop_preview(ctx, args):
    from .. import trial

    ids = _trial_ids(ctx, args)
    if not ids:
        raise CmdError("none of these papers is in the trial area")
    withev = [i for i in ids if trial.evidence_count(ctx.registry, i)]
    return sheet(ctx, ctx.tr("丢掉试读论文（移到回收站）"), ids,
                 warn=(f"{len(withev)} " + ctx.tr("篇有证据摘录，丢掉后摘录在回收站里保留")) if withev else "",
                 confirm=bool(withev))


def _restore_undo(ctx, d):
    from .. import trash

    for i in d["ids"]:
        try:
            trash.restore_paper(ctx.pipeline, i)
        except Exception:  # noqa: BLE001
            pass
        if d.get("trial"):
            ctx.registry.execute("UPDATE papers SET trial=1 WHERE id=?", (i,))
    return ""


@command("trial_drop", "change", f"trial_drop({WHERE_DOC}) — drop trial-area papers into the trash (restorable).",
         preview=_drop_preview, undo=_restore_undo)
def trial_drop(ctx, args):
    from .. import trial

    ids = _trial_ids(ctx, args)
    r = trial.batch(ctx.pipeline, ids, "drop")
    return {"done": len(r.get("done") or []), "failed": len(r.get("failed") or []), "undo": {"ids": r.get("done") or [], "trial": True}}


def _restore_preview(ctx, args):
    ids = paper_ids(ctx, args, deleted=True)
    rows = _col(ctx, ids, "status")
    ids = [i for i in ids if rows[str(i)] == "ignored"]
    if not ids:
        raise CmdError("none of these papers is in the trash")
    return sheet(ctx, ctx.tr("从回收站恢复"), ids)


def _redelete(ctx, d):
    from .. import trash

    for i in d["ids"]:
        try:
            trash.delete_paper(ctx.pipeline, i)
        except Exception:  # noqa: BLE001
            pass
    return ""


@command("restore_papers", "change", "restore_papers(paper_ids) — bring papers back from the trash.",
         preview=_restore_preview, undo=_redelete)
def restore_papers(ctx, args):
    from .. import trash

    ids = paper_ids(ctx, args, deleted=True)
    done = []
    for i in ids:
        try:
            trash.restore_paper(ctx.pipeline, i)
            done.append(i)
        except Exception:  # noqa: BLE001
            pass
    return {"done": len(done), "failed": len(ids) - len(done), "undo": {"ids": done}}


# ------------------------------------------------------------------ new-literature candidates
CAND_ACTIONS = {"later": "稍后看", "no": "不感兴趣", "new": "移回新的"}


def _cands(ctx, args):
    raw = args.get("candidate_ids") or ([args["candidate_id"]] if args.get("candidate_id") else [])
    ids = [int("".join(c for c in str(x) if c.isdigit())) for x in raw if any(c.isdigit() for c in str(x))]
    if not ids:
        raise CmdError("candidate_ids are required")
    rows = ctx.registry.query(f"SELECT id, title, status FROM track_candidates WHERE id IN ({','.join('?' * len(ids))})", tuple(ids))
    if not rows:
        raise CmdError("no such candidates")
    return rows


def _cand_preview(ctx, args):
    act = as_str(args, "action", limit=10)
    if act not in CAND_ACTIONS:
        raise CmdError("action must be later, no or new")
    rows = _cands(ctx, args)
    return {"title": ctx.tr(CAND_ACTIONS[act]) + f" · {len(rows)} " + ctx.tr("篇新文献"), "count": len(rows),
            "papers": [{"id": 0, "label": f"C{r['id']} · {(r['title'] or '')[:90]}"} for r in rows[:200]]}


def _cand_undo(ctx, d):
    for cid, st in d["before"].items():
        ctx.registry.execute("UPDATE track_candidates SET status=? WHERE id=?", (st, int(cid)))
    return ""


@command("candidates_decide", "change",
         "candidates_decide(candidate_ids, action: later|no|new) — new-literature candidates: read later, not interested, or back to new.",
         preview=_cand_preview, undo=_cand_undo)
def candidates_decide(ctx, args):
    from .. import tracking

    act = {"later": "later", "no": "dismissed", "new": "new"}[as_str(args, "action", limit=10)]
    rows = _cands(ctx, args)
    before = {}
    for r in rows:
        if r["status"] in ("taken", "wanted") or r["status"] == act:
            continue
        before[str(r["id"])] = r["status"]
        tracking.decide(ctx.registry, r["id"], act)
    return {"done": len(before), "skipped": len(rows) - len(before), "undo": {"before": before}}


# ------------------------------------------------------------------ paper information
META_FIELDS = ("title", "authors", "year", "journal", "doi", "pmid", "abstract", "type")


def _meta_preview(ctx, args):
    from .. import paper_meta

    pid = paper_ids(ctx, args)[0]
    row = ctx.registry.get_paper(pid)
    cur = paper_meta.values(row)
    new = {k: args[k] for k in META_FIELDS if k in args and args[k] is not None}
    if not new:
        raise CmdError("give at least one of " + ", ".join(META_FIELDS))
    lines = [f"{k}: {str(cur.get(k) or '—')[:80]} → {str(v)[:80]}" for k, v in new.items()]
    return sheet(ctx, ctx.tr("修改论文信息（改过的项会锁定）"), [pid], "\n".join(lines))


def _meta_undo(ctx, d):
    from .. import paper_meta

    try:
        paper_meta.save(ctx.pipeline, d["pid"], d["before"])
    except Exception as exc:  # noqa: BLE001
        return str(exc)
    ctx.registry.execute("UPDATE papers SET locked_fields=? WHERE id=?", (d["locked"], d["pid"]))
    return ""


@command("edit_meta", "change",
         "edit_meta(paper_id, title?, authors? (one per line), year?, journal?, doi?, pmid?, abstract?, type?) — correct a "
         "paper's information; edited fields are locked against automatic updates.", preview=_meta_preview, undo=_meta_undo)
def edit_meta(ctx, args):
    from .. import paper_meta

    pid = paper_ids(ctx, args)[0]
    row = ctx.registry.get_paper(pid)
    cur = paper_meta.values(row)
    new = {k: args[k] for k in META_FIELDS if k in args and args[k] is not None}
    try:
        res = paper_meta.save(ctx.pipeline, pid, {**cur, **{k: str(v) for k, v in new.items()}})
    except paper_meta.DoiConflict as exc:
        raise CmdError(str(exc)) from exc
    if isinstance(res, dict) and res.get("ok") is False:
        raise CmdError(res.get("message") or "not saved")
    return {"done": 1, "undo": {"pid": pid, "before": cur, "locked": row["locked_fields"]}}


# ------------------------------------------------------------------ classification labels
def _fields_snapshot(ctx, pid):
    return [dict(r) for r in ctx.registry.query("SELECT * FROM paper_fields WHERE paper_id=?", (pid,))]


def _label_preview(ctx, args):
    pid = paper_ids(ctx, args)[0]
    slug = as_str(args, "field", limit=80)
    act = as_str(args, "action", limit=10)
    if act not in ("accept", "reject", "add", "primary"):
        raise CmdError("action must be accept, reject, add or primary")
    f = ctx.registry.field_by_slug(slug)
    if f is None:
        raise CmdError(f"no field '{slug}'")
    word = {"accept": "接受分类", "reject": "拒绝分类", "add": "加上分类", "primary": "设为主学科"}[act]
    return sheet(ctx, ctx.tr(word) + f"「{f['name_zh']} / {f['name_en']}」", [pid])


def _label_undo(ctx, d):
    with ctx.registry.transaction() as db:
        db.execute("DELETE FROM paper_fields WHERE paper_id=?", (d["pid"],))
        for r in d["rows"]:
            cols = list(r)
            db.execute(f"INSERT INTO paper_fields({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", tuple(r.values()))
        db.execute("UPDATE papers SET needs_review=? WHERE id=?", (d["review"], d["pid"]))
    _refresh(ctx, [d["pid"]])
    return ""


@command("set_label", "change",
         "set_label(paper_id, field: slug, action: accept|reject|add|primary) — decide a classification label, add one, or make it the primary field.",
         preview=_label_preview, undo=_label_undo)
def set_label(ctx, args):
    pid = paper_ids(ctx, args)[0]
    slug, act = as_str(args, "field", limit=80), as_str(args, "action", limit=10)
    rows = _fields_snapshot(ctx, pid)
    review = ctx.registry.get_paper(pid)["needs_review"]
    if act == "primary":
        f = ctx.registry.field_by_slug(slug)
        if not any(r["field_id"] == f["id"] for r in rows):
            ctx.pipeline.set_label(pid, slug, "add")
        ctx.registry.execute("UPDATE paper_fields SET is_primary=(field_id=?) WHERE paper_id=? AND field_id IN "
                             "(SELECT id FROM fields WHERE axis=?)", (f["id"], pid, f["axis"]))
        _refresh(ctx, [pid])
    else:
        ctx.pipeline.set_label(pid, slug, act)
    if not any(r["status"] == "suggested" for r in _fields_snapshot(ctx, pid)):
        ctx.registry.update_paper(pid, needs_review=0)
    return {"done": 1, "undo": {"pid": pid, "rows": rows, "review": review}}


# ------------------------------------------------------------------ review leftovers
def _ta_preview(ctx, args):
    ids = ids_of(ctx, args)
    return sheet(ctx, ctx.tr("可能漏译：标为不用补"), ids)


def _ta_undo(ctx, d):
    for pid, sig in d["before"].items():
        ctx.registry.execute("UPDATE translation_audits SET dismissed_sig=? WHERE paper_id=?", (sig, int(pid)))
    return ""


@command("translation_dismiss", "change", f"translation_dismiss({WHERE_DOC}) — mark suspected untranslated pages as checked.",
         preview=_ta_preview, undo=_ta_undo)
def translation_dismiss(ctx, args):
    from .. import translation_audit as ta

    ids = ids_of(ctx, args)
    ta.ensure_schema(ctx.registry)
    before = {str(r["paper_id"]): r["dismissed_sig"] for r in ctx.registry.query(
        f"SELECT paper_id, dismissed_sig FROM translation_audits WHERE paper_id IN ({','.join('?' * len(ids))})", tuple(ids))}
    n = ta.dismiss(ctx.registry, ids)
    return {"done": n, "undo": {"before": before}}


def _vc_preview(ctx, args):
    raw = args.get("check_ids") or []
    ids = [int(x) for x in raw if str(x).isdigit()]
    if not ids and args.get("paper_id"):
        from .. import versions

        ids = [c["id"] for c in versions.checks(ctx.registry, paper_ids(ctx, args)[0], open_only=True)]
    if not ids:
        raise CmdError("nothing to mark")
    args["check_ids"] = ids
    return sheet(ctx, ctx.tr("新版本核对：标为已核对") + f" · {len(ids)}")


@command("version_checked", "change", "version_checked(paper_id or check_ids) — mark changed excerpts after a new PDF version as checked.",
         preview=_vc_preview,
         undo=lambda ctx, d: [ctx.registry.execute("UPDATE version_checks SET decided=NULL WHERE id=?", (i,)) for i in d["ids"]] and "")
def version_checked(ctx, args):
    from .. import versions

    ids = [int(x) for x in args.get("check_ids") or []]
    for i in ids:
        versions.decide(ctx.registry, i)
    return {"done": len(ids), "undo": {"ids": ids}}


# ------------------------------------------------------------------ jots, notes, clips, highlights
def _jot_preview(ctx, args):
    text = as_str(args, "text", limit=20000)
    return sheet(ctx, ctx.tr("记一条随笔（标注由 AI 记下）"), detail=text[:400])


def _jot_undo(ctx, d):
    from .. import notecards

    notecards.delete_jot(ctx.config.knowledge_dir, d["id"], ctx.config.data_dir / "trash" / "notes")
    return ""


@command("add_jot", "change",
         "add_jot(text) — save a jot (a free note) in the researcher's words; links like [[papers/…|title]] or [[projects/<id>|name]] are kept.",
         preview=_jot_preview, undo=_jot_undo)
def add_jot(ctx, args):
    from .. import notecards

    body = as_str(args, "text", limit=20000) + "\n\n" + ctx.tr("（由 AI 按你的话记下）")
    j = notecards.add_jot(ctx.config.knowledge_dir, body)
    if not j:
        raise CmdError("not saved")
    return {"done": 1, "undo": {"id": j["id"]}, "url": "/notes"}


def _note_preview(ctx, args):
    pid = paper_ids(ctx, args)[0]
    return sheet(ctx, ctx.tr("给这篇加一张笔记卡片（原样写入）"), [pid], as_str(args, "text", limit=20000)[:400])


def _note_undo(ctx, d):
    from .. import notecards

    notecards.delete_card(ctx.config.knowledge_dir / d["path"], d["id"], ctx.config.data_dir / "trash" / "notes")
    return ""


@command("add_note_card", "change", "add_note_card(paper_id, text) — a new card in the paper's notes with exactly the researcher's words.",
         preview=_note_preview, undo=_note_undo)
def add_note_card(ctx, args):
    from .. import library, notecards, search

    pid = paper_ids(ctx, args)[0]
    row = ctx.registry.get_paper(pid)
    if not row["kb_path"]:
        raise CmdError("this paper has no folder yet")
    path = library.notes_path(ctx.config.knowledge_dir, row["kb_path"])
    card = notecards.append_card(path, as_str(args, "text", limit=20000), row["title"] or "", ctx.config.output_language)
    if not card:
        raise CmdError("not saved")
    try:
        search.index_notes(ctx.config.knowledge_dir, ctx.registry, pid)
    except Exception:  # noqa: BLE001
        pass
    return {"done": 1, "undo": {"path": str(path.relative_to(ctx.config.knowledge_dir)), "id": card["id"]}}


def _locate(ctx, pid, quote, page_hint):
    import pymupdf

    from .. import updates

    pdf = ctx.pipeline.pdf_for(pid)
    if pdf is None:
        raise CmdError("this paper has no PDF")
    with pymupdf.open(pdf) as doc:
        order = [page_hint - 1] if page_hint and 0 < page_hint <= len(doc) else []
        order += [p for p in range(len(doc)) if p not in order]
        for p in order:
            rects = updates.locate(doc[p], quote)
            if rects:
                return pdf, p, rects
    raise CmdError("the sentence was not found verbatim in the PDF; copy it exactly (read_pages / find_in_paper)")


def _hl_preview(ctx, args):
    pid = paper_ids(ctx, args)[0]
    quote = as_str(args, "quote", limit=1500)
    _, p, _ = _locate(ctx, pid, quote, as_int(args, "page", 0))
    return sheet(ctx, ctx.tr("在 PDF 里高亮") + f" p.{p + 1}", [pid], f"“{quote[:300]}”")


def _hl_undo(ctx, d):
    ctx.registry.execute("DELETE FROM annotations WHERE id=?", (d["id"],))
    return ""


@command("highlight", "change",
         "highlight(paper_id, quote, page?, color?: yellow|green|blue|pink, note?) — highlight a sentence in the PDF "
         "(it must be copied verbatim).", preview=_hl_preview, undo=_hl_undo)
def highlight(ctx, args):
    import uuid

    from ..evidence import document_revision

    pid = paper_ids(ctx, args)[0]
    quote = as_str(args, "quote", limit=1500)
    pdf, p, rects = _locate(ctx, pid, quote, as_int(args, "page", 0))
    color = as_str(args, "color", required=False, limit=10) or "yellow"
    cur = ctx.registry.execute(
        "INSERT INTO annotations(paper_id, page, rects_json, text, color, note, created_at, updated_at, pdf_file, uid, style) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (pid, p, json.dumps(rects), quote, color, as_str(args, "note", required=False, limit=600), now_iso(), now_iso(),
         document_revision(pdf), uuid.uuid4().hex, "highlight"))
    return {"done": 1, "undo": {"id": cur.lastrowid}, "url": f"/reader/{pid}?page={p + 1}"}


def _clip_preview(ctx, args):
    return sheet(ctx, ctx.tr("存进收藏簿"), [paper_ids(ctx, args)[0]] if args.get("paper_id") else [],
                 as_str(args, "text", limit=4000)[:300])


@command("add_clip", "change", "add_clip(text, paper_id?, page?) — save a sentence to the clip book.",
         preview=_clip_preview, undo=lambda ctx, d: __import__("papermap.clips", fromlist=["x"]).delete(ctx.registry, d["id"]) or "")
def add_clip(ctx, args):
    from .. import clips

    clips.ensure_schema(ctx.registry)
    pid = paper_ids(ctx, args)[0] if args.get("paper_id") else None
    page = as_int(args, "page", 0) or None
    cid = clips.add(ctx.registry, as_str(args, "text", limit=4000), pid, (page - 1) if page else None)
    return {"done": 1, "undo": {"id": cid}}


def _fig(ctx, args):
    pid = paper_ids(ctx, args)[0]
    label = as_str(args, "label", limit=40)
    f = ctx.registry.one("SELECT * FROM figures WHERE paper_id=? AND label=?", (pid, label))
    if f is None:
        raise CmdError(f"no figure '{label}' in P{pid} (use find_figures)")
    return pid, label, f


def _fref_preview(ctx, args):
    pid, label, _ = _fig(ctx, args)
    on = as_bool(args, "on")
    return sheet(ctx, (ctx.tr("收藏为参考图") if on else ctx.tr("取消参考图")) + f" {label}", [pid],
                 as_str(args, "note", required=False, limit=300))


@command("figure_ref", "change", "figure_ref(paper_id, label, on: bool, note?) — keep a figure as a drawing reference (or stop).",
         preview=_fref_preview,
         undo=lambda ctx, d: __import__("papermap.figures", fromlist=["x"]).set_ref(ctx.registry, d["pid"], d["label"], d["was"], d["note"]) or "")
def figure_ref(ctx, args):
    from .. import figures

    pid, label, _ = _fig(ctx, args)
    before = figures.refs(ctx.registry)
    was = (pid, label) in before
    figures.set_ref(ctx.registry, pid, label, as_bool(args, "on"), as_str(args, "note", required=False, limit=300) or None)
    return {"done": 1, "undo": {"pid": pid, "label": label, "was": was, "note": before.get((pid, label))}}


def _ftype_preview(ctx, args):
    pid, label, _ = _fig(ctx, args)
    kind = as_str(args, "type", limit=30)
    on = as_bool(args, "on")
    return sheet(ctx, (ctx.tr("加上图型") if on else ctx.tr("去掉图型")) + f" {kind} · {label}", [pid])


@command("figure_type", "change", "figure_type(paper_id, label, type, on: bool) — correct a figure's plot type in the figure library.",
         preview=_ftype_preview,
         undo=lambda ctx, d: __import__("papermap.figures", fromlist=["x"]).set_type(ctx.registry, d["pid"], d["label"], d["kind"], not d["on"], d["legend"]) and "")
def figure_type(ctx, args):
    from .. import figures

    pid, label, f = _fig(ctx, args)
    kind, on = as_str(args, "type", limit=30), as_bool(args, "on")
    figures.set_type(ctx.registry, pid, label, kind, on, f["legend"])
    return {"done": 1, "undo": {"pid": pid, "label": label, "kind": kind, "on": on, "legend": f["legend"]}}


# ------------------------------------------------------------------ evidence edits (the researcher's own records)
def _entry(ctx, args):
    e = ctx.registry.one("SELECT * FROM evidence_entries WHERE id=?", (as_int(args, "entry_id"),))
    if e is None:
        raise CmdError("no such excerpt")
    return e


def _ee_preview(ctx, args):
    from .. import evidence

    e = _entry(ctx, args)
    bits = []
    if args.get("stance"):
        evidence.valid_note(args["stance"], "")
        bits.append(f"{e['stance']} → {args['stance']}")
    if args.get("dimension"):
        evidence.valid_dimension(args["dimension"])
        bits.append(f"{e['dimension'] or 'general'} → {args['dimension']}")
    if args.get("note"):
        bits.append(ctx.tr("补一句笔记（标明由 AI 写）"))
    if not bits:
        raise CmdError("nothing to change")
    return sheet(ctx, ctx.tr("修改证据摘录") + f" E{e['id']}", [e["paper_id"]], "；".join(bits) + f"\n“{(e['quote'] or '')[:200]}”")


def _ee_undo(ctx, d):
    ctx.registry.execute("UPDATE evidence_entries SET stance=?, dimension=?, note=? WHERE id=?",
                         (d["stance"], d["dimension"], d["note"], d["id"]))
    return ""


@command("excerpt_edit", "change",
         "excerpt_edit(entry_id, stance?: supports|opposes|pending, dimension?: sample_source|analysis_unit|methods|findings|limitations|general, note?) — "
         "change how a saved excerpt is filed; a note is appended and marked as written by AI.", preview=_ee_preview, undo=_ee_undo)
def excerpt_edit(ctx, args):
    e = _entry(ctx, args)
    stance = args.get("stance") or e["stance"]
    dim = args.get("dimension") or e["dimension"]
    note = e["note"] or ""
    if args.get("note"):
        note = (note + "\n" if note else "") + as_str(args, "note", limit=600) + " " + ctx.tr("（AI）")
    ctx.registry.execute("UPDATE evidence_entries SET stance=?, dimension=?, note=? WHERE id=?", (stance, dim, note, e["id"]))
    return {"done": 1, "undo": {"id": e["id"], "stance": e["stance"], "dimension": e["dimension"], "note": e["note"]}}


def _er_preview(ctx, args):
    e = _entry(ctx, args)
    q = ctx.registry.one("SELECT * FROM evidence_questions WHERE id=? AND status='active'", (as_int(args, "question_id"),))
    if q is None:
        raise CmdError("no such research question")
    return sheet(ctx, ctx.tr("这条证据也用于研究问题") + f"「{q['title'][:60]}」", [e["paper_id"]], f"“{(e['quote'] or '')[:200]}”")


@command("excerpt_reuse", "change", "excerpt_reuse(entry_id, question_id, stance?, dimension?) — also file an excerpt under another research question.",
         preview=_er_preview,
         undo=lambda ctx, d: d.get("created") and ctx.registry.execute("DELETE FROM evidence_entries WHERE id=?", (d["id"],)) and "")
def excerpt_reuse(ctx, args):
    from .. import evidence_links

    e = _entry(ctx, args)
    try:
        r = evidence_links.reuse_entry(ctx.registry, e["id"], {"question_id": as_int(args, "question_id"),
                                                             "stance": args.get("stance") or "pending",
                                                             "dimension": args.get("dimension") or "general"})
    except (ValueError, LookupError) as exc:
        raise CmdError(str(exc)) from exc
    return {"done": 1 if r["created"] else 0, "skipped": 0 if r["created"] else 1, "undo": r}


def _gt_preview(ctx, args):
    from .. import gaps

    g = gaps.get_gap(ctx.registry, as_int(args, "gap_id"))
    if g is None:
        raise CmdError("no such gap")
    terms = gaps.clean_terms(args.get("terms") or [])
    if not terms:
        raise CmdError("terms are required")
    return sheet(ctx, ctx.tr("证据缺口改检索词"), detail=f"{g['text'][:120]}\n{', '.join(g.get('terms') or [])} → {', '.join(terms)}")


@command("gap_terms", "change", "gap_terms(gap_id, terms: [str]) — set an evidence gap's search terms (English).",
         preview=_gt_preview,
         undo=lambda ctx, d: __import__("papermap.gaps", fromlist=["x"]).update_gap(ctx.registry, d["id"], terms=d["terms"]) or "")
def gap_terms(ctx, args):
    from .. import gaps

    g = gaps.get_gap(ctx.registry, as_int(args, "gap_id"))
    gaps.update_gap(ctx.registry, g["id"], terms=gaps.clean_terms(args.get("terms") or []), origin="user")
    return {"done": 1, "undo": {"id": g["id"], "terms": g.get("terms") or []}}


# ------------------------------------------------------------------ recap goals
def _goal_preview(ctx, args):
    return sheet(ctx, ctx.tr("加一条下周打算"), detail=as_str(args, "text", limit=300))


@command("add_goal", "change", "add_goal(text) — one plan for next week (shown in the weekly recap; at most 3 a week).",
         preview=_goal_preview,
         undo=lambda ctx, d: __import__("papermap.digest", fromlist=["x"]).set_goal(ctx.registry, d["id"], delete=True) or "")
def add_goal(ctx, args):
    from .. import digest

    digest.ensure_schema(ctx.registry)
    period = digest.next_period("week", digest.current_period("week"))
    try:
        gid = digest.add_goal(ctx.registry, period, as_str(args, "text", limit=300))
    except ValueError as exc:
        raise CmdError(str(exc)) from exc
    return {"done": 1, "undo": {"id": gid}}


# ------------------------------------------------------------------ tracking: authors, lenses, sources
def _fa_preview(ctx, args):
    on = as_bool(args, "on")
    if on and not str(args.get("author_id") or "").strip():
        raise CmdError("author_id is required to follow: look it up with find_author")
    return sheet(ctx, (ctx.tr("关注作者") if on else ctx.tr("取消关注作者")) + f"「{as_str(args, 'name', limit=120)}」")


def _fa_undo(ctx, d):
    from .. import tracking

    if d["on"]:
        tracking.set_watch(ctx.registry, d["id"], delete=True)
    else:
        tracking.set_watch(ctx.registry, d["id"], enabled=True)
    return ""


@command("follow_author", "change",
         "follow_author(name, author_id?: OpenAlex A…, on: bool) — follow an author in new-literature tracking (find the id with "
         "find_author first) or stop following.", preview=_fa_preview, undo=_fa_undo)
def follow_author(ctx, args):
    from .. import tracking

    on = as_bool(args, "on")
    name = as_str(args, "name", limit=120)
    if on:
        try:
            wid = tracking.follow_author(ctx.registry, as_str(args, "author_id", limit=80), name)
        except ValueError as exc:
            raise CmdError(str(exc)) from exc
        return {"done": 1, "undo": {"id": wid, "on": True}}
    w = ctx.registry.one("SELECT id FROM track_watches WHERE kind='author' AND (label=? OR ref=?)", (name, args.get("author_id") or ""))
    if w is None:
        raise CmdError("not following this author")
    tracking.set_watch(ctx.registry, w["id"], enabled=False)
    return {"done": 1, "undo": {"id": w["id"], "on": False}}


def _lens_preview(ctx, args):
    lid = as_int(args, "lens_id", 0)
    return sheet(ctx, (ctx.tr("修改 AI 筛选视角") if lid else ctx.tr("新建 AI 筛选视角")) + f"「{as_str(args, 'name', limit=80)}」",
                 detail=as_str(args, "description", required=False, limit=400) + "\n" + as_str(args, "keywords", required=False, limit=200),
                 note=ctx.tr("只保存视角，不打分、不花钱"))


def _lens_undo(ctx, d):
    from .. import screening

    if d.get("before"):
        screening.save_lens(ctx.registry, d["before"], d["id"])
    else:
        screening.delete_lens(ctx.registry, d["id"])
    return ""


@command("save_lens", "change",
         "save_lens(lens_id?, name, description?, keywords?, project_id?) — create or edit an AI screening lens for new "
         "literature (from a research project when project_id is given). Saving does not score anything.",
         preview=_lens_preview, undo=_lens_undo)
def save_lens(ctx, args):
    from .. import screening

    lid = as_int(args, "lens_id", 0) or None
    before = dict(screening.get(ctx.registry, lid)) if lid else None
    body = {"kind": "project" if args.get("project_id") else "custom", "name": as_str(args, "name", limit=80),
            "description": as_str(args, "description", required=False, limit=3000),
            "keywords": as_str(args, "keywords", required=False, limit=500), "project_id": args.get("project_id")}
    try:
        new = screening.save_lens(ctx.registry, body, lid)
    except ValueError as exc:
        raise CmdError(str(exc)) from exc
    return {"done": 1, "undo": {"id": new, "before": before}}


# ------------------------------------------------------------------ appearance
def _app_preview(ctx, args):
    from .. import i18n, themes

    bits = []
    mode = as_str(args, "mode", required=False, limit=10)
    if mode:
        if mode not in themes.APPEARANCES:
            raise CmdError("mode must be one of " + ", ".join(themes.APPEARANCES))
        bits.append(ctx.tr("外观") + f" → {ctx.tr(themes.APPEARANCES[mode])}")
    lang = as_str(args, "language", required=False, limit=10)
    if lang:
        if lang != "system" and lang not in i18n.LANGUAGES:
            raise CmdError("language must be system or one of " + ", ".join(i18n.LANGUAGES))
        bits.append(ctx.tr("界面语言") + f" → {lang}")
    palette = as_str(args, "palette", required=False, limit=20)
    if palette:
        if palette not in themes.PALETTES:
            raise CmdError("palette must be one of " + ", ".join(themes.PALETTES))
        bits.append(ctx.tr("配色") + f" → {palette}")
    if not bits:
        raise CmdError("nothing to change")
    return sheet(ctx, ctx.tr("改外观"), detail="；".join(bits))


def _app_set(ctx, values):
    from ..themes import normalize

    ctx.config.raw["appearance"] = normalize({**(ctx.config.raw.get("appearance") or {}), **values})
    ctx.config.save()


@command("set_appearance", "change", "set_appearance(mode?: system|white|light|dark, palette?, language?: system|zh|zh-TW|en|de) — interface look and language.",
         preview=_app_preview, undo=lambda ctx, d: _app_set(ctx, d["before"]) or "")
def set_appearance(ctx, args):
    before = dict(ctx.config.raw.get("appearance") or {})
    vals = {k: args[k] for k in ("mode", "palette", "language") if args.get(k)}
    _app_set(ctx, vals)
    return {"done": 1, "undo": {"before": before}, "client": "reload"}


# ------------------------------------------------------------------ squads
def _run(ctx, args):
    from ..squad import store

    r = store.get_run(ctx.registry, as_int(args, "run_id"))
    if r is None:
        raise CmdError("no such squad run")
    return r


def _sm_preview(ctx, args):
    r = _run(ctx, args)
    return sheet(ctx, ctx.tr("给小队追加指令") + f" #{r['id']}", detail=as_str(args, "text", limit=1000))


@command("squad_message", "change", "squad_message(run_id, text, to?=lead) — send one more instruction to an agent squad (restarts a finished one).",
         preview=_sm_preview)
def squad_message(ctx, args):
    from ..squad import runtime

    r = _run(ctx, args)
    runtime.follow_up(ctx.pipeline, r["id"], as_str(args, "to", required=False, limit=40) or "lead", as_str(args, "text", limit=1000))
    return {"done": 1, "url": f"/squad/{r['id']}"}


def _ss_preview(ctx, args):
    r = _run(ctx, args)
    return sheet(ctx, ctx.tr("停止小队") + f" #{r['id']} {r['title'][:40]}")


@command("squad_stop", "change", "squad_stop(run_id) — stop a running agent squad.", preview=_ss_preview)
def squad_stop(ctx, args):
    from ..squad import runtime

    runtime.stop(ctx.pipeline, _run(ctx, args)["id"])
    return {"done": 1}


# ------------------------------------------------------------------ maintenance
def _fix_preview(ctx, args):
    from .. import stuck

    kind = as_str(args, "kind", limit=20)
    if kind not in stuck.KINDS:
        raise CmdError("kind must be processing, awaiting or copies")
    word = {"processing": "重试卡在生成卡片的论文", "awaiting": "恢复有 PDF 却标着缺 PDF 的论文",
            "copies": "删除已删除论文的多余 PDF 副本"}[kind]
    return sheet(ctx, ctx.tr(word), warn=ctx.tr("这一步不能撤销") if kind == "copies" else "")


@command("fix_stuck", "change", "fix_stuck(kind: processing|awaiting|copies) — the repairs of the status page.", preview=_fix_preview)
def fix_stuck(ctx, args):
    from .. import stuck

    return {"done": stuck.fix(ctx.pipeline, as_str(args, "kind", limit=20))}


# ------------------------------------------------------------------ saved instructions and automatic rules
def _save_preview(ctx, args):
    return sheet(ctx, ctx.tr("存成常用指令") + f"「{as_str(args, 'label', limit=40)}」", detail=as_str(args, "text", limit=1000))


@command("save_command", "change", "save_command(label, text) — keep an instruction as a one-click button in the chat (it still makes a sheet each time).",
         preview=_save_preview, undo=lambda ctx, d: ctx.registry.execute("DELETE FROM ai_saved WHERE id=?", (d["id"],)) and "")
def save_command(ctx, args):
    from . import batches

    batches.ensure_schema(ctx.registry)
    cur = ctx.registry.execute("INSERT INTO ai_saved(label, text, created_at) VALUES (?,?,?)",
                               (as_str(args, "label", limit=40), as_str(args, "text", limit=1000), now_iso()))
    return {"done": 1, "undo": {"id": cur.lastrowid}}


def _rule_preview(ctx, args):
    from . import batches

    cond, steps = args.get("when") or {}, args.get("steps") or []
    problems = batches.check_rule(ctx, cond, steps)
    if problems:
        raise CmdError("; ".join(problems))
    return sheet(ctx, ctx.tr("新建自动规则") + f"「{as_str(args, 'label', limit=80)}」",
                 detail=ctx.tr("每次有新论文进文献库时检查：") + json.dumps(cond, ensure_ascii=False) + "\n"
                 + "\n".join(f"→ {s['cmd']} {json.dumps(s.get('args') or {}, ensure_ascii=False)}" for s in steps))


@command("create_rule", "change",
         "create_rule(label, when: {field?: slug, keyword?: word in title/abstract, journal?: words}, steps: [{cmd, args}] using "
         "set_star | set_read_status | set_purpose | group_papers | project_papers without paper_ids) — run automatically on every new library paper that matches.",
         preview=_rule_preview, undo=lambda ctx, d: ctx.registry.execute("DELETE FROM ai_rules WHERE id=?", (d["id"],)) and "")
def create_rule(ctx, args):
    from . import batches

    batches.ensure_schema(ctx.registry)
    steps = [{"cmd": s["cmd"], "args": {k: v for k, v in (s.get("args") or {}).items() if k not in ("paper_ids", "where")}}
             for s in args.get("steps") or []]
    cur = ctx.registry.execute("INSERT INTO ai_rules(label, cond_json, steps_json, created_at) VALUES (?,?,?,?)",
                               (as_str(args, "label", limit=80), json.dumps(args.get("when") or {}, ensure_ascii=False),
                                json.dumps(steps, ensure_ascii=False), now_iso()))
    return {"done": 1, "undo": {"id": cur.lastrowid}}


def _rule_set_preview(ctx, args):
    r = ctx.registry.one("SELECT * FROM ai_rules WHERE id=?", (as_int(args, "rule_id"),))
    if r is None:
        raise CmdError("no such rule")
    return sheet(ctx, (ctx.tr("启用自动规则") if as_bool(args, "enabled") else ctx.tr("停用自动规则")) + f"「{r['label']}」")


@command("set_rule", "change", "set_rule(rule_id, enabled: bool) — switch an automatic rule on or off.", preview=_rule_set_preview,
         undo=lambda ctx, d: ctx.registry.execute("UPDATE ai_rules SET enabled=? WHERE id=?", (d["was"], d["id"])) and "")
def set_rule(ctx, args):
    r = ctx.registry.one("SELECT * FROM ai_rules WHERE id=?", (as_int(args, "rule_id"),))
    ctx.registry.execute("UPDATE ai_rules SET enabled=? WHERE id=?", (1 if as_bool(args, "enabled") else 0, r["id"]))
    return {"done": 1, "undo": {"id": r["id"], "was": r["enabled"]}}
