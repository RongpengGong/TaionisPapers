"""Minimal local web UI (FastAPI + Jinja2). Listens on loopback only."""

from __future__ import annotations

import asyncio
import contextvars
import copy
import hashlib
import json
import os
import re
import secrets
import threading
from functools import lru_cache
from html import escape
from pathlib import Path
from urllib.parse import unquote

import markdown as md
import nh3
import yaml
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from ..config import OFFICIAL_TRANSLATION_SERVICES, PROTOCOLS, PROVIDERS, SIGN_IN_PROVIDERS, Config, ConfigError, normalize_reasoning_effort
from ..plugin_contributions import export_templates, export_text, translation_services
from ..plugins import render_snapshot
from ..squad import runtime as _squad_runtime, store as _squad_store
from .. import backup as backup_mod
from .. import daily_picks, kb_git, library, reading_progress, supplements
from .. import ocr
from .. import reader as reader_mod
from ..render_cache import PageImages
from ..llm import check_connection, list_chatgpt_model_options, list_models
from ..pipeline import NeedsConfirm, Pipeline
from ..registry import Registry, now_iso
from .card_view import cardify, notes_written
from .. import appupdate, pdf_tasks, perfmon, remote_web
from .paper_list import recent_cutoff, PAGE_SIZE, completed_ids, library_page
from .. import purposes as _purposes
from .. import figspec, mathlite, screening
from .. import versions as _versions
from ..taxonomy import BUILTIN, TaxonomyError, builtin_text, parse_text, resolve_path
from ..i18n import L
from ..kb_writer import MINE_HEADINGS

_PDF_VERSION: contextvars.ContextVar[int | None] = contextvars.ContextVar("pdf_version", default=None)
HERE = Path(__file__).parent
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}
LANGS = ("zh", "en", "bilingual")
SETTINGS_GROUPS = (
    (L("AI 服务"), (("models", L("模型与账号"), "settings"), ("translation", L("翻译"), "handbooks"))),
    (L("文献库"), (("import", L("导入与文件夹"), "inbox"), ("processing", L("论文处理"), "papers"),
                ("library", L("知识库位置"), "folder"), ("backup", L("备份与恢复"), "folder"),
                ("mobile", L("手机配对"), "papers"),
                ("taxonomy", L("学科与版本"), "fields"))),
    (L("应用"), (("appearance", L("外观"), "settings"), ("extensions", L("插件与接口"), "skills"),
             ("application", L("后台运行"), "events"))),
    # Pages of their own, listed here instead of in the main sidebar (ids starting with "/" are links).
    (L("管理"), (("/skills", L("技能"), "skills"), ("/taxonomy", L("分类表"), "taxonomy"),
               ("/costs", L("费用"), "costs"), ("/events", L("活动日志"), "events"), ("/assistant", L("AI 操作记录"), "assistant"),
               ("/status", L("状态检查"), "status"))),
)
SETTINGS_SECTIONS = {item[0]: (group, item[1]) for group, items in SETTINGS_GROUPS for item in items
                     if not item[0].startswith("/")}
ADMIN_PAGES = {item[0] for _, items in SETTINGS_GROUPS for item in items if item[0].startswith("/")}


def create_app(config: Config, registry: Registry, pipeline: Pipeline) -> FastAPI:
    from contextlib import asynccontextmanager
    from ..plugin_hooks import PluginHooks
    from . import mcp_api
    from ..mobile_lan import MobileLan
    from .mobile_admin import mount_mobile
    from .field_tasks import FieldTasks
    from .plugin_admin import EXAMPLES, mount_admin
    from .plugin_api import mount_api

    hooks = PluginHooks(config, registry)
    mobile = MobileLan(config, registry, pipeline)
    @asynccontextmanager
    async def lifespan(app):
        async with hooks.lifespan(app), mcp_api.lifespan(registry, config.knowledge_dir) as transport:
            perfmon.start(config.logs_dir)  # what makes the window stutter: see the status page
            loop_probe = asyncio.get_running_loop().create_task(perfmon.loop_probe())
            appupdate.check_in_background(config)
            mobile.resume()  # a share that was on when Taionis Papers quit reopens with the same pairing
            try:  # discussion summaries older versions kept in knowledge/discussions/ become jots, once
                from .. import notecards as _nc

                await run_in_threadpool(_nc.import_discussions, config.knowledge_dir)
            except Exception:  # noqa: BLE001
                import logging

                logging.getLogger(__name__).exception("importing discussion files as jots failed")
            try:
                yield {"papermap_mcp": transport}
            finally:
                loop_probe.cancel()
                await run_in_threadpool(mobile.close)
                bench = getattr(app.state, "workbench", None)
                if bench is not None:
                    await run_in_threadpool(bench.shutdown)

    app = FastAPI(title="Taionis Papers", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.add_route("/mcp", mcp_api.ReadOnlyEndpoint(registry), methods=["POST", "GET", "DELETE"])
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["fromjson"] = lambda s: json.loads(s or "[]")
    from .. import projects as project_store

    project_store.ensure_schema(registry)
    _purposes.ensure_schema(registry)
    _versions.ensure_schema(registry)

    @app.middleware("http")
    async def pdf_version_param(request: Request, call_next):
        """?pv=<file id> picks one version of a paper's PDF for the reader and its API."""
        pv = request.query_params.get("pv", "")
        # Positive IDs select article versions; negative IDs select a paper's PDF supplements.
        value = int(pv) if re.fullmatch(r"-?[0-9]{1,17}", pv) else None
        token = _PDF_VERSION.set(value or None)
        key = id(request)
        perfmon.request_started(key, request.method + " " + request.url.path)  # named when the loop stalls
        try:
            return await call_next(request)
        finally:
            perfmon.request_finished(key)
            _PDF_VERSION.reset(token)

    def _hl(text: str, terms: list[str]):
        from markupsafe import Markup, escape

        # Match the original text just once. A second term must not match
        # inserted tags or the characters of an HTML entity.
        keys = sorted(set(filter(None, terms)), key=lambda t: -len(t))
        if not keys:
            return escape(text)
        parts = re.split("(" + "|".join(map(re.escape, keys)) + ")", text, flags=re.I)
        return Markup("".join(f"<mark>{escape(s)}</mark>" if i % 2 else str(escape(s))
                              for i, s in enumerate(parts)))

    templates.env.filters["hl"] = _hl
    csrf_token = secrets.token_urlsafe(24)
    # cache-busting for static assets (app updates must not show stale CSS/JS)
    static_v = str(int(max(f.stat().st_mtime for f in (HERE / "static").iterdir())))
    templates.env.globals["static_v"] = static_v
    templates.env.globals["sign_in_providers"] = SIGN_IN_PROVIDERS
    from ..figures import FIGURE_TYPES as _FIGURE_TYPES

    templates.env.globals["figure_type_options"] = [(k, lbl) for k, lbl, _ in _FIGURE_TYPES]
    from .. import i18n

    def _lang() -> str:
        return i18n.config_language(config)

    def _gettext(text: str, **kw) -> str:
        out = i18n.translate(_lang(), text)
        return out.format(**kw) if kw else out

    def _finalize(value):
        # labels that Python passes to templates (status names, settings groups...) are translated
        # only on an exact catalog match; papers, notes and other user content never are
        if isinstance(value, i18n.L) and _lang() != i18n.SOURCE:
            return i18n.translate(_lang(), value)
        return value

    from markupsafe import Markup, escape as _escape

    # form values that are saved back (names, titles, notes) must never be translated
    templates.env.filters["keep"] = lambda v: Markup(_escape("" if v is None else v))
    def _fname(row) -> str:
        """A field's display name: English names for an English / Japanese interface."""
        def get(key: str) -> str:
            try:
                return row[key] or ""
            except (KeyError, IndexError, TypeError):
                return ""

        en, zh = get("name_en"), get("name_zh")
        return (en or zh or "") if _lang() in ("en", "de") else (zh or en or "")

    templates.env.globals["fname"] = _fname
    templates.env.globals["_"] = _gettext
    templates.env.globals["ui_lang"] = _lang
    templates.env.globals["html_lang"] = lambda: i18n.HTML_LANG[_lang()]
    templates.env.finalize = _finalize

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        # Defend against DNS rebinding and cross-site form posts: this server can
        # change the API endpoint/key, so only same-origin local requests pass.
        try:
            host = request.url.hostname
        except ValueError:
            host = None
        if host not in ALLOWED_HOSTS:
            return HTMLResponse("Forbidden host", status_code=403)
        # Relayed from a paired phone (remote_web): settings, credentials and this computer's files stay here.
        request.state.remote = remote_web.is_remote(request.headers)
        request.state.library_editable = not request.state.remote or bool(mobile.status().get("review") and mobile.status().get("web"))
        if request.state.remote and remote_web.denied(request.url.path):
            return HTMLResponse(_gettext("这一页只能在电脑上打开。"), status_code=403)
        path = request.url.path.rstrip("/")
        if request.state.remote and (path.startswith(("/squad", "/api/squad", "/meetings", "/api/meetings", "/api/meeting-account", "/api/skills"))
                                     or path.endswith("/squad")):
            if request.headers.get(remote_web.MEMBER_HEADER) != remote_web.MEMBER_SECRET:
                return HTMLResponse("请在会员手机上重新打开 AI 助手。", status_code=403)
        origin = request.headers.get("origin")
        if request.method == "POST" and origin and origin != str(request.base_url).rstrip("/"):
            return HTMLResponse("Forbidden origin", status_code=403)
        if request.method == "GET":
            with render_snapshot():
                return await call_next(request)
        return await call_next(request)

    busy: set[str] = set()  # names of running background jobs
    annotation_updates = reader_mod.AnnotationUpdates(registry, config)

    def has_background_writes() -> bool:
        return bool(busy) or annotation_updates.running

    def background(name: str, fn, *args) -> None:
        busy.add(name)

        def run():
            try:
                fn(*args)
            finally:
                busy.discard(name)
        if not registry.start_worker(run, name):
            busy.discard(name)

    field_tasks = FieldTasks(pipeline, background)

    def md_html(text: str) -> str:
        # AI figures and formulas become tokens Markdown leaves alone; their HTML is ours, added after cleaning
        slots: list[str] = []

        def keep_figure(m):
            slots.append(figspec.render(m.group(2), lambda s: i18n.translate(_lang(), s)))
            return f"\n\nPMRICHTOKEN{len(slots) - 1}X\n\n"
        text = mathlite.protect(figspec.FENCE.sub(keep_figure, text or ""), slots)
        text = _highlights(text)
        html = md.markdown(_wikilinks(text, registry), extensions=["extra", "sane_lists"])
        # to-do items written in the note editor ("- [ ] x" / "- [x] x")
        html = html.replace('src="../../attachments/', 'src="/attachments/').replace('src="../attachments/', 'src="/attachments/')
        html = re.sub(r"<li>(<p>)?\[([ xX])\] ", lambda m: f"<li>{m.group(1) or ''}{'☐' if m.group(2) == ' ' else '☑'} ", html)
        # external links open in the system browser (pywebview honours target=_blank)
        html = re.sub(r'<a href="(https?://)', r'<a target="_blank" rel="noopener" href="\1', _clean_markdown_html(html))
        if slots:
            pick = lambda m: slots[int(m.group(1))] if int(m.group(1)) < len(slots) else ""  # noqa: E731
            html = re.sub(r"<p>\s*PMRICHTOKEN(\d+)X\s*</p>", pick, html)
            html = re.sub(r"PMRICHTOKEN(\d+)X", pick, html)
        return html

    def library_nav():
        counts = registry.library_counts()
        active = [r for r in counts if r["status"] != "ignored"]
        all_n = sum(r["n"] for r in active if not r["trial"])
        filed = registry.one("SELECT count(*) AS n FROM (SELECT DISTINCT paper_id FROM paper_collections) pc "
                             "CROSS JOIN papers p ON p.id=pc.paper_id WHERE p.trial=0 AND p.status!='ignored'")["n"]
        return dict(
            collection_tree=registry.collection_tree(),
            unfiled_n=all_n - filed,
            all_n=all_n,
            starred_n=sum(r["starred"] or 0 for r in active if not r["trial"]),
            trial_n=sum(r["n"] for r in active if r["trial"]),
            waiting_n=sum(r["n"] for r in counts if r["status"] == "awaiting_pdf"),
            recent_n=registry.one("SELECT count(*) AS n FROM papers WHERE status != 'ignored' AND created_at >= ?",
                                  (recent_cutoff(),))["n"],
            purpose_counts=_purposes.counts(registry),
        )

    @app.get("/papers/today", response_class=HTMLResponse)
    def papers_today(request: Request):
        return templates.TemplateResponse(request, "_today_done.html", {"today_done": app.state.today_done()})

    @app.get("/papers/navigation", response_class=HTMLResponse)
    def papers_navigation(request: Request, c: str = "", library: bool = True):
        return templates.TemplateResponse(request, "_library_nav.html",
                                          {"path": "/" if library else "", "cur_c": c, **library_nav()})

    def render(request: Request, name: str, **ctx):
        if request.url.path in ADMIN_PAGES and "settings_groups" not in ctx:
            ctx.update(settings_groups=SETTINGS_GROUPS, settings_section=request.url.path)  # shown under Settings
        is_subscription = config.effective_llm().get("billing") == "subscription"
        from ..themes import normalize as _theme

        monthly_cost = registry.month_cost()
        if name in ("index.html", "study.html") and not request.state.remote:
            ctx["reading_resume"] = (getattr(app.state, "reading_resume", None)
                                     if request.query_params.get("resume") == "1" else None)
        ctx.update(
            request=request,
            theme=_theme(config.raw.get("appearance")),
            key_set=config.model_ready(),
            account_provider=config.llm.get("provider", "deepseek"),
            app_update=appupdate.state(config)
            if config.raw.get("update_check", True) is not False else {},
            is_subscription=is_subscription,
            month_cost=monthly_cost,
            budget=float(config.llm.get("monthly_budget_usd") or 0),
            csrf=csrf_token,
            review_count=_review_count(registry, pipeline.new_field_threshold),
            tracking_badge=_tracking_badge(registry),
            phone=mobile.sidebar(),
            **(library_nav() if "settings_groups" not in ctx else {}),
            budget_ratio=(monthly_cost / float(config.llm.get("monthly_budget_usd") or 0))
            if float(config.llm.get("monthly_budget_usd") or 0) and not is_subscription else 0,
            busy=has_background_writes(),
        )
        return templates.TemplateResponse(request, name, ctx)

    def pdf_file(row) -> Path | None:
        pref = _versions.preferred(config.knowledge_dir, registry, row["id"])
        if pref:
            return pref[0]
        if row["kb_path"] and row["kb_path"].count("/") >= 2:
            p = library.pdf_path(config.knowledge_dir, row["kb_path"])
            if p.exists():
                return p
        for f in registry.paper_file_paths(row["id"]):
            if Path(f).exists():
                return Path(f)
        return None

    def note_card_view(c: dict) -> dict:
        from .. import notecards

        return {**c, "html": md_html(c["body"]), "when": notecards.when(c["created"])}

    @lru_cache(maxsize=12)
    def read_translation(path: Path, stamp: tuple):
        # The key follows file replacements as well as in-place edits.
        raw = path.read_bytes()
        return json.loads(raw), hashlib.sha256(raw).hexdigest()

    def translation_for(row):
        if not row["kb_path"] or row["kb_path"].count("/") < 2:
            return None, ""
        path = (config.knowledge_dir / row["kb_path"]).with_suffix(".translation.json")
        try:
            st = path.stat()
            return read_translation(path, (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
        except (OSError, ValueError):
            return None, ""

    def pages_current(pdf, translation):
        from ..evidence import document_revision
        try:
            return bool(pdf and isinstance(translation, dict) and translation.get("revision")
                        and translation["revision"] == document_revision(pdf))
        except OSError:
            return False

    def paper_version(paper_id: int) -> str:
        # Capture before rendering so a write during the render is picked up by the next poll.
        state = registry.one("""SELECT (SELECT updated_at FROM papers WHERE id=?) AS paper,
            max(updated_at) AS job, count(*) AS n, (SELECT max(id) FROM events WHERE paper_id=?) AS ev
            FROM jobs WHERE paper_id=?""", (paper_id, paper_id, paper_id))
        return f"{state['paper'] or ''}|{state['job'] or ''}|{state['n']}|{state['ev'] or 0}"

    def card_body_html(path: Path) -> str:
        body = _split_front(path.read_text("utf-8"))[1]
        body = re.sub(r"^#\s.*\n", "", body.lstrip("\n"), count=1)  # title shown in the header
        body = re.sub(rf"^##\s+({'|'.join(map(re.escape, MINE_HEADINGS))})\s*\n(.*\n)*?(?=^##\s|\Z)", "",
                      body, flags=re.M)
        return cardify(md_html(body))

    def reader_key(pdf: Path | None) -> str:
        # Distinguish a replacement or a switch of PDF version without
        # hashing an entire large file on every list hover.
        if pdf is not None:
            try:
                info = pdf.stat()
                return hashlib.sha256(f"{pdf}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}".encode()).hexdigest()[:24]
            except OSError:
                pass
        return ""

    def paper_panel_ctx(paper_id: int, lazy_reading: bool = False) -> dict | None:
        version = paper_version(paper_id)
        row = registry.get_paper(paper_id)
        if row is None:
            return None
        body_html, notes_text = "", None
        if row["kb_path"]:
            path = config.knowledge_dir / row["kb_path"]
            if path.exists():
                body_html = card_body_html(path)
            if row["kb_path"].count("/") >= 2:
                np_ = library.notes_path(config.knowledge_dir, row["kb_path"])
                notes_text = np_.read_text("utf-8") if np_.exists() else ""
        from .. import skills_runtime as sr

        translation, translation_version = translation_for(row)
        outputs = []
        skills = sr.discover(config)
        if row["kb_path"] and row["kb_path"].count("/") >= 2:
            card = config.knowledge_dir / row["kb_path"]
            # Reports stay with their paper after the generating skill is uninstalled.
            relative = Path(row["kb_path"]).parent
            if (not relative.is_absolute() and ".." not in relative.parts
                    and card.parent.resolve() == config.knowledge_dir.resolve() / relative):
                prefix = card.stem + "."
                for f in sorted(card.parent.glob("*.md")):
                    if not f.name.startswith(prefix) or f.is_symlink() or not f.is_file():
                        continue
                    sid = f.stem[len(prefix):]
                    if not sid or sid in {"notes", "translation", "annotations"}:
                        continue
                    try:
                        front, body = _split_front(f.read_text("utf-8"))
                    except (OSError, UnicodeError):
                        continue
                    if not isinstance(front, dict) or front.get("skill") != sid:
                        continue
                    if not {"skill_name", "title", "doi", "model", "generated"} <= front.keys():
                        continue
                    name = front["skill_name"]
                    if isinstance(name, str) and name.strip():
                        outputs.append({"id": sid, "label": skills[sid].label if sid in skills else name,
                                        "html": cardify(md_html(body))})
        jobs = registry.query("SELECT * FROM jobs WHERE paper_id=? ORDER BY id DESC LIMIT 6", (paper_id,))
        tr_cfg = config.raw.get("translation") or {}
        from .. import notelinks

        from .. import updates as upd

        ucards = upd.for_paper(registry, paper_id)
        from .. import gaps as gapmod
        pdf = pdf_file(row)
        translation_pages_current = not lazy_reading and pages_current(pdf, translation)

        note_cards = []
        if notes_text is not None:
            from .. import notecards

            note_cards = [note_card_view(c) for c in reversed(notecards.parse(notes_text)[1])]
        return {"panel_version": version, "reader_key": reader_key(pdf), "gap_hits": gapmod.for_paper(registry, paper_id), "p": row, "body_html": body_html, "notes_text": notes_text,
                "note_cards": [c for c in note_cards if not c["draft"]],
                "note_draft": next((c for c in note_cards if c["draft"]), None), "has_pdf": pdf is not None,
                "update_cards": ucards, "update_pending": sum(u["status"] == "pending" for u in ucards),
                "update_questions": upd.candidate_questions(registry, paper_id), "update_outcomes": upd.OUTCOMES,
                "lazy_reading": lazy_reading,
                "backlinks": [] if lazy_reading else notelinks.backlinks(registry, config.knowledge_dir, paper_id),
                "translation": translation, "translation_version": translation_version,
                "translation_pages_current": translation_pages_current, "skill_outputs": outputs,
                "active_jobs": [j for j in jobs if j["status"] in ("queued", "running")],
                "failed_jobs": [j for j in jobs[:3] if j["status"] == "error"],
                "skills_ok": [sk for sk in skills.values() if sk.supported],
                "default_skill": sr.default_skill_id(config, skills),
                "tr_services": translation_services(config), "tr_default": tr_cfg.get("default", "bilibili"),
                "tr_ack": bool(tr_cfg.get("privacy_ack")),
                "plabels": registry.paper_field_rows(paper_id), "files": registry.paper_file_paths(paper_id),
                "ptags": json.loads(row["tags_json"] or "[]"),
                "paper_view": screening.paper_view(registry, config, paper_id),
                "ppurposes": _purposes.of_paper(registry, paper_id), "all_purposes": _purposes.all_tags(registry),
                "pdf_versions": _versions.versions(config.knowledge_dir, registry, paper_id),
                "supplements": supplements.listed(registry, paper_id),
                "version_checks": _versions.checks(registry, paper_id), "kind_label": _versions.kind_label,
                "pcollections": [{"id": r["id"], "path": registry.collection_path(r["id"])}
                                 for r in registry.paper_collections(paper_id)],
                "all_collections": _flat_tree(registry.collection_tree(counts=False)),
                **project_store.paper_menu(registry, row),
                "dois": registry.paper_dois(paper_id),
                "events": registry.query("SELECT * FROM events WHERE paper_id=? ORDER BY id DESC LIMIT 20", (paper_id,))}

    workspace_key = hashlib.sha256(str(registry.db_path.resolve()).encode()).hexdigest()[:20]

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, status: str = "", q: str = "", c: str = "", id: int | None = None):
        page = library_page(registry, q, status, c, focus=id)
        papers = page["papers"]
        bulk = pipeline.estimate() if pipeline.hold and pipeline.pending_count() else None
        selected = id if id is not None else (papers[0]["id"] if papers else None)
        return render(request, "index.html", **page, workspace_key=workspace_key,
                      q=q, c=c, bulk=bulk, pending_n=pipeline.pending_count(), selected=selected,
                      recent_reading=reading_progress.recent(registry) if not c else [],
                      plugin_exports=[{"id": key, "name": item["name"], "extension": item.get("extension", "md")}
                                      for key, item in export_templates(config).items()],
                      purposes_menu=_purposes.all_tags(registry),
                      today=app.state.today_items() if not (q or status or c) else [],
                      daily=daily_picks.today(config, registry) if not (q or status or c) else None,
                      waiting_pdf=registry.one("SELECT count(*) AS n FROM papers WHERE status='awaiting_pdf'")["n"],
                      today_done=app.state.today_done(defer=True) if not (q or status or c) else None,
                      trash_expiring=__import__("papermap.trash", fromlist=["expiring"]).expiring(config, registry),
                      current_collection=(registry.one("SELECT * FROM collections WHERE id=?", (int(c),))
                                          if c.isdigit() else None),
                      **((paper_panel_ctx(selected, lazy_reading=request.query_params.get("tab") not in {"translation", "notes"})
                          or {}) if selected else {}))

    @app.get("/papers/list", response_class=HTMLResponse)
    def papers_list(request: Request, status: str = "", q: str = "", c: str = "", selected: int | None = None,
                    before: int | None = None, after: int | None = None, focus: int | None = None, size: int = PAGE_SIZE,
                    start: int | None = None):
        if (sum(v is not None for v in (before, after, start)) > 1
                or (start is not None and not 0 <= start < 2**63)):
            raise HTTPException(400)
        page = library_page(registry, q, status, c, before=before, after=after, focus=focus, start=start,
                            size=max(PAGE_SIZE, min(size, 2**63 - 2)))
        return templates.TemplateResponse(request, "_paper_list.html", {**page, "selected": selected, "partial": True})

    @app.get("/papers/selection")
    def papers_selection(first: int, last: int, status: str = "", q: str = "", c: str = ""):
        from .paper_list import selected_range

        if not (0 < first < 2**63 and 0 < last < 2**63):
            raise HTTPException(400)
        return selected_range(registry, q, status, c, first, last)

    @app.get("/api/activity")
    def activity_snapshot(details: bool = False):
        from .. import activity

        names = {name.split(":")[0] for name in busy.copy()}
        other = names.intersection({"reindex", "notes-index", "citations", "fields", "doi", "review",
                                    "questions", "consolidate", "study-qa", "cards", "attach", "handbook", "establish"})
        if annotation_updates.running:
            other.add("annotations")
        if hooks.running.is_set():
            other.add("extensions")
        rooms = app.state.active_meetings()
        return JSONResponse(activity.snapshot(registry, details=details, other=other, rooms=rooms),
                            headers={"Cache-Control": "no-store"})

    @app.get("/api/state")
    def api_state(paper: int = 0):
        jobs = registry.one("SELECT count(*) AS n FROM jobs WHERE status IN ('queued','running')")
        last_job = registry.one("SELECT max(updated_at) AS u FROM jobs")["u"] or ""
        lst = registry.one("SELECT (SELECT count(*) FROM papers) AS n, (SELECT max(updated_at) FROM papers) AS u")
        # What the open paper's panel shows: refresh it only when this changes (not for other papers' jobs)
        pv = paper_version(paper) if paper else ""
        return {"pending": pipeline.pending_count() + (jobs["n"] or 0),
                "list_version": f"{lst['n']}|{lst['u'] or ''}",
                "paper_version": pv,
                "busy": has_background_writes() or hooks.running.is_set() or pipeline._lock.locked() or bool(jobs["n"]),
                "jobs_version": last_job,
                "papers": lst["n"],
                "last_event": registry.one("SELECT max(id) AS m FROM events")["m"] or 0,
                "review": _review_count(registry, pipeline.new_field_threshold)}

    @app.get("/paper/{paper_id}/panel", response_class=HTMLResponse)
    def paper_panel(request: Request, paper_id: int, compact: bool = False):
        ctx = paper_panel_ctx(paper_id, lazy_reading=compact)
        if ctx is None:
            raise HTTPException(404)
        return templates.TemplateResponse(request, "_paper_panel.html", {**ctx, "csrf": csrf_token})

    @app.get("/paper/{paper_id}/reading-tab/{tab}", response_class=HTMLResponse)
    def paper_reading_tab(request: Request, paper_id: int, tab: str):
        from .. import notelinks

        row = registry.get_paper(paper_id)
        if row is None:
            raise HTTPException(404)
        if tab == "backlinks":
            links = notelinks.backlinks(registry, config.knowledge_dir, paper_id)
            return templates.TemplateResponse(request, "_paper_backlinks.html", {"backlinks": links})
        if tab != "translation":
            raise HTTPException(404)
        translation, version = translation_for(row)
        if not translation:
            raise HTTPException(404)
        pdf = pdf_file(row)
        return templates.TemplateResponse(request, "_paper_translation.html",
                                          {"translation": translation, "has_pdf": bool(pdf),
                                           "translation_pages_current": pages_current(pdf, translation)},
                                          headers={"X-Translation-Version": version})

    @app.get("/paper/{paper_id}/pdf")
    def paper_pdf(paper_id: int):
        row = registry.get_paper(paper_id)
        f = pdf_file(row) if row else None
        if f is None:
            raise HTTPException(404)
        return FileResponse(f, media_type="application/pdf", content_disposition_type="inline", filename=f.name)

    @app.get("/api/link-suggest")
    def link_suggest(q: str = ""):
        from .. import notelinks

        pipeline.taxonomy()
        return notelinks.suggest(registry, q)

    @app.post("/api/notes-preview")
    async def notes_preview(request: Request):
        body = await json_body(request)
        html = md_html(str(body.get("text", "")))
        if body.get("cards"):  # the notes tab shows notes as tiles, once something is written
            html = cardify(html, whole=True) if notes_written(str(body.get("text", ""))) else ""
        return {"ok": True, "html": html}

    @app.post("/paper/{paper_id}/notes")
    async def paper_notes(paper_id: int, request: Request):
        body = await request.json()
        _check_csrf(str(body.get("csrf", "")), csrf_token)
        row = registry.get_paper(paper_id)
        if row is None or not row["kb_path"] or row["kb_path"].count("/") < 2:
            raise HTTPException(404)
        from ..kb_writer import atomic_write

        atomic_write(library.notes_path(config.knowledge_dir, row["kb_path"]),
                     str(body.get("text", "")).replace("\r\n", "\n"))
        from .. import search as _search

        background("notes-index", _search.index_notes, config.knowledge_dir, registry, paper_id)
        return {"ok": True}

    def _card_path(paper_id: int) -> tuple:
        row = registry.get_paper(paper_id)
        if row is None or not row["kb_path"] or not row["card_json"]:
            raise HTTPException(404)
        path = config.knowledge_dir / row["kb_path"]
        if not path.exists():
            raise HTTPException(404)
        return row, path

    @app.get("/paper/{paper_id}/card.md")
    def paper_card_md(paper_id: int):
        from ..kb_writer import editable_part

        row, path = _card_path(paper_id)
        return {"ok": True, "text": editable_part(path.read_text("utf-8"), config.output_language),
                "edited": bool(row["card_override"])}

    _card_sessions: dict[int, str] = {}

    def _keep_version(paper_id: int, current) -> None:
        """Remember the card as it was before a change (None = the generated card), unless it is unchanged."""
        last = registry.one("SELECT text FROM card_versions WHERE paper_id=? ORDER BY id DESC LIMIT 1", (paper_id,))
        if last is not None and last["text"] == current:
            return
        registry.execute("INSERT INTO card_versions(paper_id, text, created_at) VALUES (?,?,?)",
                         (paper_id, current, now_iso()))
        registry.execute("DELETE FROM card_versions WHERE paper_id=? AND id NOT IN "
                         "(SELECT id FROM card_versions WHERE paper_id=? ORDER BY id DESC LIMIT 50)", (paper_id, paper_id))

    @app.post("/paper/{paper_id}/card")
    async def paper_card_save(paper_id: int, request: Request):
        """The user's own edit of a card (kept when the card is refreshed).
        Every editing session (and every reset / restore) first stores the previous state as a version."""
        body = await json_body(request)
        row, path = _card_path(paper_id)
        text = body.get("text")
        session = str(body.get("session") or "")
        if body.get("reset"):
            override, new_session = None, True
        elif body.get("restore"):
            v = registry.one("SELECT text FROM card_versions WHERE id=? AND paper_id=?", (int(body["restore"]), paper_id))
            if v is None:
                return {"ok": False, "message": "找不到这个版本"}
            override, new_session = v["text"], True
        elif isinstance(text, str) and text.strip() and len(text) <= 200_000:
            override = text.replace("\r\n", "\n").strip()
            new_session = not session or _card_sessions.get(paper_id) != session
        else:
            return {"ok": False, "message": "卡片内容不能为空，最多 20 万字符"}
        if new_session and override != row["card_override"]:
            _keep_version(paper_id, row["card_override"])
        if session:
            _card_sessions[paper_id] = session
        registry.update_paper(paper_id, card_override=override)
        pipeline._refresh_card(paper_id)
        background("reindex", pipeline.reindex, paper_id)
        pipeline.kb_commit(("Restore" if override is None else "Edit") + f" card #{paper_id}")
        return {"ok": True, "html": card_body_html(path) if path.exists() else "", "edited": override is not None}

    FORMATS = {"bold": "**{t}**", "italic": "*{t}*", "underline": "<u>{t}</u>", "strike": "~~{t}~~",
               "highlight": '<mark style="background-color: {c}">{t}</mark>', "color": '<span style="color: {c}">{t}</span>'}

    @app.post("/paper/{paper_id}/card/format")
    async def paper_card_format(paper_id: int, request: Request):
        """Format a passage selected in the rendered card (right-click), without opening the editor.
        The passage is found in the card's Markdown; each change is a new version, so it can be undone."""
        from ..kb_writer import editable_part

        body = await json_body(request)
        row, path = _card_path(paper_id)
        sel = str(body.get("text") or "").strip()
        kind = str(body.get("kind") or "")
        color = str(body.get("color") or "")
        if kind not in FORMATS or not sel or "\n" in sel or len(sel) > 2000:
            return {"ok": False, "message": _gettext("请在卡片里选中同一段里的文字")}
        if kind in ("highlight", "color") and not re.fullmatch(r"#[0-9a-fA-F]{3,8}", color):
            return {"ok": False, "message": _gettext("颜色无效")}
        md_text = editable_part(path.read_text("utf-8"), config.output_language)
        # the panel shows the title in its header, not in the card: occurrences are counted after it
        title = re.match(r"#\s.*(\n|$)", md_text)
        shown_from = title.end() if title else 0
        spots = [m.start() for m in re.finditer(re.escape(sel), md_text) if m.start() >= shown_from]
        if not spots:
            return {"ok": False, "message": _gettext("选中的文字跨过了格式或链接，请用「编辑卡片」来改")}
        n = int(body.get("occurrence") or 0)
        at = spots[n] if 0 <= n < len(spots) else spots[0]
        new = md_text[:at] + FORMATS[kind].format(t=sel, c=color) + md_text[at + len(sel):]
        _keep_version(paper_id, row["card_override"])
        registry.update_paper(paper_id, card_override=new.strip())
        pipeline._refresh_card(paper_id)
        background("reindex", pipeline.reindex, paper_id)
        pipeline.kb_commit(f"Format card #{paper_id}")
        return {"ok": True, "html": card_body_html(path) if path.exists() else "", "edited": True}

    @app.get("/paper/{paper_id}/card/versions")
    def paper_card_versions(paper_id: int):
        row, _ = _card_path(paper_id)
        out = []
        for v in registry.query("SELECT id, text, created_at FROM card_versions WHERE paper_id=? ORDER BY id DESC LIMIT 30",
                                (paper_id,)):
            first = next((ln.strip("# ").strip() for ln in (v["text"] or "").splitlines() if ln.strip()), "")
            out.append({"id": v["id"], "at": v["created_at"], "generated": v["text"] is None,
                        "current": v["text"] == row["card_override"], "preview": first[:50]})
        return {"ok": True, "versions": out, "edited": bool(row["card_override"])}

    @app.post("/paper/{paper_id}/meta")
    async def paper_meta(paper_id: int, request: Request):
        """Reading status / star."""
        body = await json_body(request)
        if registry.get_paper(paper_id) is None:
            raise HTTPException(404)
        cols = {}
        if body.get("read_status") in ("unread", "reading", "read"):
            cols["read_status"] = body["read_status"]
            if body["read_status"] == "read":
                cols["read_at"] = now_iso()
        if "starred" in body:
            cols["starred"] = 1 if body["starred"] else 0
        if cols:
            sets = ", ".join(f"{k}=?" for k in cols)
            registry.execute(f"UPDATE papers SET {sets} WHERE id=?", (*cols.values(), paper_id))
            background("cards", pipeline._refresh_card, paper_id)
        return {"ok": True}

    def export_ids(ids: str, c: str) -> list[int]:
        if ids.strip():
            return [int(x) for x in ids.split(",") if x.strip().isdigit()]
        return completed_ids(registry, c)

    @app.get("/export.{fmt}")
    def export_refs(fmt: str, ids: str = "", c: str = ""):
        return reference_download(fmt, export_ids(ids, c))

    @app.post("/export.{fmt}")
    def export_selection(fmt: str, body: dict):
        _check_csrf(str(body.get("csrf", "")), csrf_token)
        ids = body.get("ids")
        if not isinstance(ids, list) or not ids or not all(
                type(pid) is int and 0 < pid < 2**63 for pid in ids):
            raise HTTPException(400)
        return reference_download(fmt, ids)

    def reference_download(fmt: str, pids: list[int]):
        from fastapi.responses import Response

        from .. import citations_export as ce

        extension = fmt
        if fmt == "bib":
            text, media = ce.bibtex(registry, pids), "application/x-bibtex"
        elif fmt == "ris":
            text, media = ce.ris(registry, pids), "application/x-research-info-systems"
        elif fmt.startswith("ext."):
            template = export_templates(config).get(fmt)
            if not template:
                raise HTTPException(404)
            extension = template.get("extension", "md")
            text = export_text(template, (registry.get_paper(pid) for pid in pids))
            media = "text/plain"
        else:
            raise HTTPException(404)
        return Response(text, media_type=media + "; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="papermap.{extension}"'})

    @app.post("/paper/{paper_id}/reveal")
    async def paper_reveal(paper_id: int, request: Request):
        body = await request.json()
        _check_csrf(str(body.get("csrf", "")), csrf_token)
        row = registry.get_paper(paper_id)
        if row is None:
            raise HTTPException(404)
        pv = body.get("pv")
        shown = (_versions.file_path(config.knowledge_dir, registry, paper_id, int(pv))
                 if isinstance(pv, (int, str)) and re.fullmatch(r"-?[0-9]{1,17}", str(pv)) and int(pv) else None)
        target = shown or pdf_file(row) or (config.knowledge_dir / row["kb_path"] if row["kb_path"] else None)
        if target is None:
            raise HTTPException(404)
        _reveal(target)
        return {"ok": True}

    @app.post("/paper/{paper_id}/replace-pdf")
    async def replace_pdf(paper_id: int, request: Request):
        """The user's own PDF (e.g. the published version) becomes the one shown; the old one is kept."""
        from ..pdf_import import staged_file

        async with request.form() as form:
            _check_csrf(str(form.get("csrf", "")), csrf_token)
            item = form.get("file")
            if not hasattr(item, "file") or not (item.filename or "").lower().endswith(".pdf"):
                return {"ok": False, "message": _gettext("请选择 PDF 文件。")}
            if registry.get_paper(paper_id) is None:
                raise HTTPException(404)
            with staged_file(config.imported_dir) as tmp:
                with tmp.open("wb") as out:
                    while chunk := await item.read(1024 * 1024):
                        out.write(chunk)
                force = str(form.get("force", "")) == "1"
                try:
                    res = await run_in_threadpool(lambda: pipeline.replace_pdf(paper_id, tmp, force=force))
                except NeedsConfirm as exc:
                    return {"ok": False, "confirm": True, "kind": exc.kind, "message": _gettext(str(exc))}
                except ValueError as exc:
                    return {"ok": False, "message": _gettext(str(exc))}
        if res.get("attached"):
            background("attach", lambda: pipeline.process_attached(paper_id))
            return {"ok": True, "message": _gettext("已添加 PDF，正在生成卡片…"), "file_id": None}
        msg = _gettext("已换成新的 PDF；原来的 PDF 保留为另一个版本，可在阅读器顶部切换。")
        if res["to_check"]:
            msg += " " + _gettext("有 {n} 处摘录或标注需要核对。").format(n=res["to_check"])
        return {"ok": True, "message": msg, "file_id": res["file_id"]}

    from .. import notify as _notify, pdf_catcher

    catcher = pdf_catcher.get(pipeline, notify=_notify.send)
    app.state.pdf_catcher = catcher
    threading.Thread(target=catcher.start_if_used, name="catch-start", daemon=True).start()

    @app.post("/api/awaiting/{paper_id}/watch")
    async def awaiting_watch(paper_id: int, body: dict):
        """The user opened a page to download this paper's PDF: watch the Downloads folder for it."""
        _check_csrf(str(body.get("csrf", "")), csrf_token)
        if registry.get_paper(paper_id) is None:
            raise HTTPException(404)
        return await run_in_threadpool(catcher.arm, paper_id)  # may wait on the macOS permission prompt

    @app.get("/api/awaiting/status")
    def awaiting_status(paper: int | None = None):
        out = catcher.status(paper)
        if paper is not None:
            row = registry.get_paper(paper)
            out["paper_status"] = row["status"] if row else None
        out["waiting"] = registry.one("SELECT count(*) AS n FROM papers WHERE status='awaiting_pdf'")["n"]
        return out

    @app.post("/api/awaiting/scan")
    async def awaiting_scan(body: dict):
        """Look through the PDFs already in the Downloads folder for papers that wait for theirs."""
        _check_csrf(str(body.get("csrf", "")), csrf_token)
        catcher.start_scan()
        return catcher.status()

    @app.post("/paper/{paper_id}/attach-pdf")
    async def attach_pdf(paper_id: int, request: Request):
        """The PDF for a paper that was taken in without one (no free copy found)."""
        from ..pdf_import import staged_file

        async with request.form() as form:
            _check_csrf(str(form.get("csrf", "")), csrf_token)
            item = form.get("file")
            if not hasattr(item, "file") or not (item.filename or "").lower().endswith(".pdf"):
                return {"ok": False, "message": _gettext("请选择 PDF 文件。")}
            if registry.get_paper(paper_id) is None:
                raise HTTPException(404)
            with staged_file(config.imported_dir) as tmp:
                with tmp.open("wb") as out:
                    while chunk := await item.read(1024 * 1024):
                        out.write(chunk)
                force = str(form.get("force", "")) == "1"
                try:
                    await run_in_threadpool(lambda: pipeline.attach_pdf(paper_id, tmp, force=force))
                except NeedsConfirm as exc:
                    return {"ok": False, "confirm": True, "kind": exc.kind, "message": _gettext(str(exc))}
                except ValueError as exc:
                    return {"ok": False, "message": _gettext(str(exc))}
        background("attach", lambda: pipeline.process_attached(paper_id))
        return {"ok": True, "message": _gettext("已添加 PDF，正在生成卡片…")}

    # ------------------------------------------------------------- metadata edits (title, DOI, ...)
    @app.get("/paper/{paper_id}/meta-edit")
    def paper_meta_form(paper_id: int):
        from .. import paper_meta

        row = registry.get_paper(paper_id)
        if row is None:
            raise HTTPException(404)
        return {"ok": True, "values": paper_meta.values(row), "locked": paper_meta.locked(row),
                "types": list(paper_meta.TYPES), "status": row["status"], "has_card": bool(row["card_json"])}

    @app.post("/paper/{paper_id}/meta-edit")
    async def paper_meta_save(paper_id: int, request: Request):
        from .. import paper_meta

        body = await json_body(request)
        vals = body.get("values") or {}
        if not isinstance(vals, dict):
            return {"ok": False, "message": _gettext("操作失败")}
        before = registry.get_paper(paper_id)
        if before is None:
            raise HTTPException(404)
        try:
            res = await run_in_threadpool(paper_meta.save, pipeline, paper_id, vals)
        except paper_meta.DoiConflict as exc:
            return {"ok": False, "message": _gettext(str(exc)), "conflict": {"id": exc.other_id, "title": exc.other_title}}
        except ValueError as exc:
            return {"ok": False, "message": _gettext(str(exc))}
        if before["status"] == "doi_unverified" and "doi" in res["changed"]:
            new_doi = registry.get_paper(paper_id)["doi"]
            # the DOI to confirm was wrong: with the corrected one the paper is processed normally
            background("review", lambda: pipeline.resolve_unverified(paper_id, new_doi))
        return {"ok": True, **res}

    @app.post("/paper/{paper_id}/meta-lookup")
    async def paper_meta_lookup(paper_id: int, request: Request):
        from .. import paper_meta

        body = await json_body(request)
        if registry.get_paper(paper_id) is None:
            raise HTTPException(404)
        try:
            found = await run_in_threadpool(paper_meta.lookup, pipeline.metadata, str(body.get("doi", "")))
        except ValueError as exc:
            return {"ok": False, "message": _gettext(str(exc))}
        except Exception as exc:  # noqa: BLE001 - metadata services down
            return {"ok": False, "message": _gettext("查询失败，请稍后再试：") + f"{type(exc).__name__}"}
        if not found:
            return {"ok": False, "message": _gettext("Crossref 和 OpenAlex 都没有这个 DOI。")}
        return {"ok": True, "values": found}

    @app.post("/paper/{paper_id}/meta-unlock")
    async def paper_meta_unlock(paper_id: int, request: Request):
        from .. import paper_meta

        body = await json_body(request)
        try:
            locks = paper_meta.unlock(registry, paper_id, str(body.get("field", "")))
        except ValueError as exc:
            return {"ok": False, "message": _gettext(str(exc))}
        return {"ok": True, "locked": locks}

    @app.post("/paper/{paper_id}/recard")
    async def paper_recard(paper_id: int, request: Request):
        """A fresh card after the user corrected the metadata (one model call; the old card is kept on failure)."""
        from datetime import datetime, timezone

        await json_body(request)
        row = registry.get_paper(paper_id)
        if row is None or not row["card_json"]:
            return {"ok": False, "message": _gettext("这篇论文还没有卡片。")}
        batch = f"{config.content_language}|meta-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}"
        pipeline.jobs.submit("recard_meta", paper_id, batch)
        return {"ok": True, "message": _gettext("正在按新信息重新生成卡片，完成后自动更新。")}

    # ------------------------------------------------------------- collections
    def refresh_cards_later(paper_ids) -> None:
        ids = list(dict.fromkeys(paper_ids))
        if ids:
            background("cards", lambda: [pipeline._refresh_card(i) for i in ids])

    async def json_body(request: Request) -> dict:
        # Navigation can cancel a preview or a save before the last byte
        # arrives. Never dispatch an incomplete request to the action.
        try:
            body = await request.json()
        except (ClientDisconnect, json.JSONDecodeError, UnicodeDecodeError):
            raise HTTPException(400) from None
        if not isinstance(body, dict):
            raise HTTPException(400)
        _check_csrf(str(body.get("csrf", "")), csrf_token)
        return body

    def ids_of(body: dict) -> list[int]:
        return [int(x) for x in body.get("paper_ids", []) if str(x).isdigit()]

    @app.post("/api/collections")
    async def collection_create(request: Request):
        body = await json_body(request)
        parent = body.get("parent_id")
        try:
            cid = registry.create_collection(str(body.get("name", "")), int(parent) if parent else None)
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        if ids_of(body):
            registry.add_to_collection(cid, ids_of(body))
            refresh_cards_later(ids_of(body))
        return {"ok": True, "id": cid}

    @app.post("/api/collections/{cid}/{action}")
    async def collection_action(cid: int, action: str, request: Request):
        body = await json_body(request)
        if registry.one("SELECT 1 FROM collections WHERE id=?", (cid,)) is None:
            raise HTTPException(404)
        try:
            if action == "rename":
                registry.rename_collection(cid, str(body.get("name", "")))
                refresh_cards_later(r["paper_id"] for r in registry.query(
                    "SELECT paper_id FROM paper_collections WHERE collection_id IN "
                    f"({','.join('?' * len(registry.collection_descendants(cid)))})",
                    tuple(registry.collection_descendants(cid))))
            elif action == "delete":
                refresh_cards_later(registry.delete_collection(cid))
            elif action == "move":
                parent = body.get("parent_id")
                registry.move_collection(cid, int(parent) if parent else None)
            elif action == "add":
                n = registry.add_to_collection(cid, ids_of(body))
                refresh_cards_later(ids_of(body))
                return {"ok": True, "added": n}
            elif action == "remove":
                registry.remove_from_collection(cid, ids_of(body))
                refresh_cards_later(ids_of(body))
            else:
                raise HTTPException(404)
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True}

    # ------------------------------------------------------------------ search
    @app.get("/search", response_class=HTMLResponse)
    def search_page(request: Request, q: str = "", kind: str = "", offset: int = 0,
                    sort: str = "", expand: bool = False):
        from .. import notecards, relevance, search as srch

        size = 30 if kind == "jot" else 300
        offset = max(0, min(2**63 - size - 1, offset))
        sort = "count" if sort == "count" else "relevance"
        groups, total, jots, related = [], 0, [], []
        more = more_jots = False
        keys = relevance.terms(q)
        if keys and '"' not in q:
            try:
                related = relevance.related(q, pipeline.taxonomy().categories)
            except (OSError, TaxonomyError, ConfigError):
                pass  # an invalid custom taxonomy must not disable literal search
        expand = bool(expand and related)
        terms = [q.strip(), *related] if expand else keys
        if terms:
            if kind != "jot":
                hits = srch.search(registry, q, {kind} if kind in srch.KINDS else None, terms=terms,
                                   any_term=expand, limit=size + 1, offset=offset, visible_only=True, include_body=False)
                more = len(hits) > size
                hits = hits[:size]
                for hit in hits:
                    hit["locate"] = relevance.locator(hit, terms)
                total = len(hits)
                groups = srch.grouped(registry, hits, rank_terms=keys if sort == "relevance" else None)
            if kind == "jot" or (not kind and not offset):
                n = size if kind == "jot" else 8
                found = notecards.search_jots(config.knowledge_dir, terms, any_term=expand, limit=offset + n + 1)
                jots = found[offset:offset + n]
                more_jots = len(found) > offset + n
                if kind == "jot":
                    more = more_jots
        state = registry.one("SELECT count(*) AS n FROM search_state")["n"] if registry.one(
            "SELECT name FROM sqlite_master WHERE name='search_state'") else 0
        return render(request, "search.html", q=q, kind=kind, groups=groups, total=total,
                      kinds={**srch.KINDS, "jot": "随笔"}, terms=terms, indexed=state, jots=jots,
                      when=notecards.when, more=more, more_jots=more_jots, offset=offset, size=size,
                      sort=sort, related=related, expand=expand, split_terms=keys if keys != srch.query_terms(q) else [])

    # ------------------------------------------------------------- comparison
    def compare_ids(ids: str, field: str, c: str) -> tuple[list[int], str]:
        if ids.strip():
            pids = [int(x) for x in ids.split(",") if x.strip().isdigit()]
            return pids, f"{len(pids)} 篇论文对比"
        if field:
            f = registry.field_by_slug(field)
            if f is None:
                raise HTTPException(404)
            return [r["paper_id"] for r in registry.field_paper_rows(f["id"])], f"{f['name_zh']} · 论文对比"
        if c.isdigit():
            g = registry.one("SELECT name FROM collections WHERE id=?", (int(c),))
            return completed_ids(registry, c), f"{g['name'] if g else '分组'} · 论文对比"
        return [], "论文对比"

    @app.get("/compare", response_class=HTMLResponse)
    def compare_page(request: Request, ids: str = "", field: str = "", c: str = ""):
        from .. import compare as cmp

        pids, title = compare_ids(ids, field, c)
        items = cmp.rows(registry, pids)
        return render(request, "compare.html", items=items, title=title, columns=cmp.COLUMNS,
                      query=f"ids={ids}&field={field}&c={c}")

    @app.get("/compare.{fmt}")
    def compare_export(fmt: str, ids: str = "", field: str = "", c: str = ""):
        from fastapi.responses import Response

        from .. import compare as cmp

        pids, title = compare_ids(ids, field, c)
        items = cmp.rows(registry, pids)
        if fmt == "md":
            return Response(cmp.to_markdown(items, title), media_type="text/markdown; charset=utf-8",
                            headers={"Content-Disposition": 'attachment; filename="comparison.md"'})
        if fmt == "csv":
            return Response(cmp.to_csv(items), media_type="text/csv; charset=utf-8",
                            headers={"Content-Disposition": 'attachment; filename="comparison.csv"'})
        raise HTTPException(404)

    @app.post("/api/compare/summary")
    async def compare_summary(request: Request):
        from .. import compare as cmp

        body = await json_body(request)
        pids, title = compare_ids(str(body.get("ids", "")), str(body.get("field", "")), str(body.get("c", "")))
        items = cmp.rows(registry, pids)
        if len(items) < 2:
            return {"ok": False, "message": "至少需要两篇已处理的论文"}
        try:
            text, cost = await run_in_threadpool(cmp.summarize, config, pipeline.llm, items)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:200]}"}
        rel = cmp.save(config.knowledge_dir, items, title, text)
        return {"ok": True, "html": md_html(text), "saved": rel, "cost": cost}

    # ---------------------------------------------------------------- figures
    def figure_row(fid: int, revision: str | None = None):
        from .. import figures as figmod
        from ..evidence import document_revision

        figmod.ensure_schema(registry)
        f = registry.one(figmod.FIGURE_ROWS + " WHERE f.id=?", (fid,))
        if f is None:
            if revision is not None:
                raise ValueError(figmod.STALE_FIGURE)
            raise HTTPException(404)
        pdf = pipeline.pdf_for(f["paper_id"])
        if pdf is not None and f["revision"] != document_revision(pdf):
            figmod.sync(registry, f["paper_id"], pdf)
            f = registry.one(figmod.FIGURE_ROWS + " WHERE f.id=? AND f.paper_id=?", (fid, f["paper_id"]))
        if not f or (revision is not None and revision != f["revision"]):
            raise ValueError(figmod.STALE_FIGURE)
        return f, pdf

    @app.get("/api/figures/{paper_id}")
    def figures_list(paper_id: int):
        from .. import figures as figmod

        pdf = pipeline.pdf_for(paper_id)
        if pdf is not None:
            figmod.sync(registry, paper_id, pdf)
        else:
            figmod.ensure_schema(registry)
        kept, edits = figmod.refs(registry), figmod.type_edits(registry)
        return [{"id": f["id"], "label": f["label"], "page": f["page"], "legend": f["legend"],
                 "revision": f["revision"] if pdf is not None else "", "rect": [f[k] for k in ("x0","y0","x1","y1")],
                 "explanation_html": md_html(f["explanation"]) if f["explanation"] else "",
                 "is_ref": (paper_id, f["label"]) in kept, "ref_note": kept.get((paper_id, f["label"]), ""),
                 "types": figmod.effective_types(f["legend"], edits.get((paper_id, f["label"])))}
                for f in registry.query(figmod.FIGURE_ROWS + " WHERE f.paper_id=? ORDER BY f.id", (paper_id,))]

    @app.post("/api/figure/{fid}/crop")
    async def figure_crop(fid: int, request: Request):
        from .. import figures
        body = await json_body(request)
        if not request.state.library_editable:
            raise HTTPException(403)
        try:
            f, pdf = figure_row(fid, body.get("revision") or "")
            if not pdf:
                raise HTTPException(404)
            figures.replace_crop(registry, pdf, f, body.get("page"), body.get("rect"))
            return {"ok": True}
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}

    @app.post("/api/figure/{fid}/ref")
    async def figure_ref(fid: int, request: Request):
        """Keep (or drop) a figure as a drawing reference, with an optional note."""
        from .. import figures as figmod

        body = await json_body(request)
        figmod.ensure_schema(registry)
        f = registry.one("SELECT paper_id, label FROM figures WHERE id=?", (fid,))
        if f is None:
            return {"ok": False, "message": _gettext(figmod.STALE_FIGURE)}
        note = body.get("note")
        figmod.set_ref(registry, f["paper_id"], f["label"], bool(body.get("on", True)),
                       str(note) if note is not None else None)
        return {"ok": True}

    @app.post("/api/figure/{fid}/type")
    async def figure_type(fid: int, request: Request):
        """Correct the plot types guessed from the legend."""
        from .. import figures as figmod

        body = await json_body(request)
        figmod.ensure_schema(registry)
        f = registry.one("SELECT paper_id, label, legend FROM figures WHERE id=?", (fid,))
        if f is None:
            return {"ok": False, "message": _gettext(figmod.STALE_FIGURE)}
        try:
            types = figmod.set_type(registry, f["paper_id"], f["label"], str(body.get("kind", "")), bool(body.get("on")),
                                    f["legend"])
        except ValueError as exc:
            return {"ok": False, "message": _gettext(str(exc))}
        return {"ok": True, "types": types}

    @app.get("/api/figure/{fid}.png")
    def figure_png(fid: int, scale: float = 2.0, revision: str | None = None):
        from .. import figures as figmod

        try:
            f, pdf = figure_row(fid, revision)
            if pdf is None:
                raise HTTPException(404)
            scale = min((1.0, 2.0, 3.0), key=lambda s: abs(s - scale))
            png = figmod.image(pdf, f, config.data_dir / "cache" / "figures", scale)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return FileResponse(png, media_type="image/png",
                            headers={"Cache-Control": "no-cache"})

    @app.post("/api/figure/{fid}/explain")
    async def figure_explain(fid: int, request: Request):
        from .. import figures as figmod

        body = await json_body(request)
        try:
            f, pdf = await run_in_threadpool(figure_row, fid, body.get("revision"))
            if pdf is None:
                return {"ok": False, "message": _gettext("找不到 PDF")}
            path = await run_in_threadpool(figmod.image, pdf, f, config.data_dir / "cache" / "figures")
        except ValueError as exc:
            return {"ok": False, "message": _gettext(str(exc))}
        try:
            text = await run_in_threadpool(figmod.explain, config, registry, pipeline.llm, f, path.read_bytes())
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:240]}（当前模型可能不支持看图）"}
        return {"ok": True, "html": md_html(text)}

    @app.post("/api/figure/{fid}/to-notes")
    async def figure_to_notes(fid: int, request: Request):
        body = await json_body(request)
        try:
            f, _ = await run_in_threadpool(figure_row, fid, body.get("revision"))
        except ValueError as exc:
            return {"ok": False, "message": _gettext(str(exc))}
        row = registry.get_paper(f["paper_id"])
        if not f["explanation"] or not row["kb_path"] or row["kb_path"].count("/") < 2:
            return {"ok": False, "message": "还没有讲解"}
        from .. import notecards, search as _search

        notecards.append_card(library.notes_path(config.knowledge_dir, row["kb_path"]),
                              f"## {f['label']} 讲解（p.{f['page'] + 1}）\n\n{f['explanation'].strip()}",
                              row["title"] or "", config.output_language)
        background("notes-index", _search.index_notes, config.knowledge_dir, registry, f["paper_id"])
        return {"ok": True}

    FIGURES_PAGE = 60

    def gallery_rows(paper=None, scope="", kind="", q="", main=0, ref=0):
        """Figures matching the gallery filters: ([(row, types)], kept refs, type counts before `kind`)."""
        from .. import figures as figmod
        from .. import qa as qamod

        figmod.ensure_schema(registry)
        sql = ("SELECT f.id, f.label, f.page, f.legend, f.paper_id, f.x0, f.y0, f.x1, f.y1, s.signature AS revision, "
               "p.first_author, p.year, p.title, p.journal, p.doi FROM figures f "
               "JOIN figures_state s ON s.paper_id=f.paper_id "
               "JOIN papers p ON p.id=f.paper_id WHERE p.status != 'ignored'")
        params: list = []
        if paper:
            sql += " AND f.paper_id=?"
            params.append(paper)
        ids = qamod.scope_paper_ids(registry, scope) if scope else None
        if ids is not None:
            sql += f" AND f.paper_id IN ({','.join('?' * len(ids))})"
            params += ids
        if main:
            sql += " AND f.label NOT LIKE 'Extended%' AND f.label NOT LIKE 'Supplementary%'"
        for w in [w for w in q.split() if w][:6]:
            sql += " AND f.legend LIKE ?"
            params.append(f"%{w}%")
        rows = registry.query(sql + " ORDER BY p.id DESC, f.id", tuple(params))
        kept, edits = figmod.refs(registry), figmod.type_edits(registry)
        if ref:
            rows = [r for r in rows if (r["paper_id"], r["label"]) in kept]
        typed = [(r, figmod.effective_types(r["legend"], edits.get((r["paper_id"], r["label"])))) for r in rows]
        type_counts: dict[str, int] = {}
        for _, ts in typed:
            for t in ts:
                type_counts[t] = type_counts.get(t, 0) + 1
        if kind:
            typed = [(r, ts) for r, ts in typed if kind in ts]
        return typed, kept, type_counts

    @app.post("/api/figures/refs/export")
    async def figure_refs_export(request: Request):
        """Write the reference figures (with the gallery's current filters) as a board in the knowledge folder."""
        from .. import figures as figmod

        body = await json_body(request)
        typed, kept, _ = gallery_rows(None, str(body.get("scope", "")), str(body.get("kind", "")),
                                      str(body.get("q", "")), int(body.get("main") or 0), 1)
        if not typed:
            return {"ok": False, "message": _gettext("还没有参考图。打开任意一张图，点「收藏为参考图」。")}
        items = [{"row": r, "types": ts, "note": kept.get((r["paper_id"], r["label"]), "")} for r, ts in typed]
        labels = {k: _gettext(str(lbl)) for k, lbl, _ in figmod.FIGURE_TYPES}
        try:
            folder = await run_in_threadpool(figmod.export_board, items, pipeline.pdf_for,
                                             config.data_dir / "cache" / "figures", config.knowledge_dir / "figure-boards",
                                             labels, _lang())
        except OSError as exc:
            return {"ok": False, "message": f"{type(exc).__name__}: {exc}"}
        if body.get("reveal", True):
            try:
                _reveal(folder / "board.html")
            except Exception:  # noqa: BLE001 - showing the folder is a convenience
                pass
        return {"ok": True, "path": str(folder), "count": len(items),
                "relative": folder.relative_to(config.knowledge_dir).as_posix()}

    def paired_gallery(body, editable):
        from ..mobile_gallery import respond
        return respond(body, editable, registry, pipeline, gallery_rows, figure_row)

    mobile.gallery_request = paired_gallery

    @app.get("/figures", response_class=HTMLResponse)
    def figures_page(request: Request, paper: int | None = None, scope: str = "", kind: str = "", q: str = "",
                     main: int = 0, offset: int = 0, fragment: int = 0, ref: int = 0):
        """Figure gallery. Filters: papers (star / purpose / group / field), plot type named in the
        legend, legend words, main figures only. Pages of 60 so large libraries stay quick."""
        from .. import figures as figmod
        from .. import purposes as purp

        typed, kept, type_counts = gallery_rows(paper, scope, kind, q, main, ref)
        offset = max(0, offset)
        shown = typed[offset:offset + FIGURES_PAGE]
        ctx = dict(rows=[r for r, _ in shown], types={r["id"]: ts for r, ts in shown}, total=len(typed),
                   kept={r["id"]: kept[(r["paper_id"], r["label"])] for r, _ in shown if (r["paper_id"], r["label"]) in kept},
                   ref=ref, ref_n=len(kept),
                   offset=offset, next_offset=offset + FIGURES_PAGE if offset + FIGURES_PAGE < len(typed) else None,
                   paper=paper, scope=scope, kind=kind, q=q, main=main,
                   type_options=[(k, lbl, type_counts.get(k, 0)) for k, lbl, _ in figmod.FIGURE_TYPES],
                   type_labels={k: lbl for k, lbl, _ in figmod.FIGURE_TYPES})
        if fragment:
            return render(request, "_figure_cards.html", **ctx)
        pipeline.taxonomy()
        starred_n = registry.one("SELECT count(*) AS n FROM papers WHERE starred=1 AND status!='ignored'")["n"]
        return render(request, "figures.html", **ctx, starred_n=starred_n, purpose_counts=purp.counts(registry),
                      groups=_flat_tree(registry.collection_tree()), fields=fields_with("figures"))

    def fields_with(table: str) -> list:
        """Active fields that have papers with rows in `table` (figures / data_resources), with counts."""
        counts = {r["field_id"]: r["n"] for r in registry.query(
            f"SELECT pf.field_id, count(DISTINCT pf.paper_id) AS n FROM paper_fields pf "
            f"JOIN papers p ON p.id=pf.paper_id AND p.status='done' "
            f"WHERE pf.status='accepted' AND pf.paper_id IN (SELECT paper_id FROM {table}) GROUP BY pf.field_id")}
        return [dict(f, n=counts[f["id"]]) for f in registry.active_fields() if counts.get(f["id"])]

    # ----------------------------------------------------------------- Zotero
    @app.get("/zotero", response_class=HTMLResponse)
    def zotero_page(request: Request, dir: str = ""):
        from .. import zotero as z

        zdir = Path(dir).expanduser() if dir else z.default_dir()
        try:
            info = z.preview(zdir)
            err = ""
        except Exception as exc:  # noqa: BLE001
            info, err = None, str(exc)
        job = registry.one("SELECT * FROM jobs WHERE kind='zotero' ORDER BY id DESC LIMIT 1")
        return render(request, "zotero.html", info=info, err=err, zdir=str(zdir), job=job,
                      settings_groups=SETTINGS_GROUPS, settings_section="import",
                      settings_group_label=SETTINGS_SECTIONS["import"][0], settings_title="Zotero 导入",
                      result=json.loads(job["message"]) if job and job["status"] == "done" and (job["message"] or "").startswith("{") else None)

    @app.post("/api/zotero/import")
    async def zotero_import(request: Request):
        body = await json_body(request)
        opts = {"dir": str(body.get("dir", "")), "collections": bool(body.get("collections", True)),
                "tags": bool(body.get("tags", True)), "notes": bool(body.get("notes", True))}
        pipeline.jobs.submit("zotero", 0, json.dumps(opts))
        return {"ok": True}

    # -------------------------------------------------------------- citations
    @app.get("/citations", response_class=HTMLResponse)
    def citations_page(request: Request, min_citing: int = 2, paper: int | None = None):
        from .. import citations as ci

        ci.ensure_schema(registry)
        missing = ci.missing_key_papers(registry, max(1, min_citing))
        titles = {r["id"]: f"{r['first_author'] or '?'} {r['year'] or ''}" for r in registry.query("SELECT id, first_author, year FROM papers")}
        edges = [(a, b) for a, b in ci.library_edges(registry)]
        fetched = registry.one("SELECT count(*) AS n FROM refs_state")["n"]
        done = [r for r in registry.list_papers(status="done", limit=5000) if r["doi"]]
        return render(request, "citations.html", missing=missing, titles=titles, edges=edges, min_citing=min_citing,
                      fetched=fetched, papers=done, selected=paper)

    @app.get("/api/citations/{paper_id}/citing")
    async def citations_citing(paper_id: int):
        from .. import citations as ci

        try:
            return {"ok": True, "works": await run_in_threadpool(ci.citing_works, registry, pipeline.metadata, paper_id)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:200]}"}

    @app.post("/api/citations/dismiss")
    async def citations_dismiss(request: Request):
        from .. import citations as ci

        body = await json_body(request)
        ci.ensure_schema(registry)
        registry.execute("INSERT OR IGNORE INTO dismissed_works VALUES (?,?)", (str(body.get("openalex_id", "")), now_iso()))
        return {"ok": True}

    @app.post("/api/citations/refresh")
    async def citations_refresh(request: Request):
        from .. import citations as ci

        await json_body(request)
        background("citations", ci.fetch_missing, registry, pipeline.metadata, 0)
        return {"ok": True}

    # --------------------------------------------------------- data resources
    @app.get("/resources", response_class=HTMLResponse)
    def resources_page(request: Request, kind: str = "", role: str = "", scope: str = "", q: str = "", view: str = "",
                       limit: int = 300):
        from .. import purposes as purp
        from .. import qa as qamod
        from .. import resources as res

        ids = qamod.scope_paper_ids(registry, scope) if scope else None
        items = res.rows(registry, "", role, ids, q)
        counts: dict[str, int] = {}
        for r in items:  # counts follow the other filters, so each chip says what clicking it shows
            counts[r["kind"]] = counts.get(r["kind"], 0) + 1
        role_counts: dict[str, int] = {}
        for r in (items if not kind else [x for x in items if x["kind"] == kind]):
            role_counts[r["role"] or "_none"] = role_counts.get(r["role"] or "_none", 0) + 1
        if kind:
            items = [r for r in items if r["kind"] == kind]
        pipeline.taxonomy()
        res.ensure_schema(registry)
        starred_n = registry.one("SELECT count(DISTINCT r.paper_id) AS n FROM data_resources r JOIN papers p "
                                 "ON p.id=r.paper_id WHERE p.starred=1 AND p.status!='ignored'")["n"]
        datasets = []
        if view == "datasets":  # one row per accession: which papers produced or reused it
            by: dict[str, dict] = {}
            for r in items:
                key = r["accession"].lower()
                d = by.setdefault(key, {"accession": r["accession"], "label": r["label"], "url": r["url"], "papers": []})
                d["papers"].append(r)
            datasets = sorted(by.values(), key=lambda d: (-len({p["paper_id"] for p in d["papers"]}), d["accession"]))
        # thousands of rows made a 0.8 MB page that took a third of a second to lay out: show the first ones
        limit = max(100, min(limit, 100000))
        total = len(datasets) if view == "datasets" else len(items)
        shared = sum(1 for d in datasets if len({p["paper_id"] for p in d["papers"]}) > 1)
        return render(request, "resources.html", items=items[:limit], kind=kind, role=role, scope=scope, q=q,
                      view=view, datasets=datasets[:limit], total=total, limit=limit,
                      shared=shared,
                      kinds=[(k, lbl) for k, lbl, _, _ in res.PATTERNS], counts=counts, role_counts=role_counts,
                      roles=res.ROLE_LABELS, starred_n=starred_n, purpose_counts=purp.counts(registry),
                      groups=_flat_tree(registry.collection_tree()), fields=fields_with("data_resources"))

    @app.get("/resources.csv")
    def resources_csv(kind: str = "", role: str = "", scope: str = "", q: str = ""):
        from fastapi.responses import Response

        from .. import qa as qamod
        from .. import resources as res

        items = res.rows(registry, kind, role, qamod.scope_paper_ids(registry, scope) if scope else None, q)
        return Response(res.to_csv(items), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="papermap-data-resources.csv"'})

    # --------------------------------------------------------------------- Q&A
    def answer_html(answer: str, sources: list[dict]) -> str:
        by = {x["id"]: x for x in sources}

        def link(m: re.Match) -> str:
            src = by.get(m.group(1))
            if src is None:
                return ""
            n = list(by).index(m.group(1)) + 1
            if src.get("url"):
                href = src["url"]
            elif src["kind"] in ("page", "annotation") and src["page"] is not None:
                href = f"/reader/{src['paper_id']}?page={src['page'] + 1}"
            else:
                href = f"/?id={src['paper_id']}"
            tip = f"{src['who']}{' p.' + str(src['page'] + 1) if src['page'] is not None else ''} — {src['title']}"
            return f'<a class="cite" href="{href}" title="{escape(tip, quote=True)}">{n}</a>'

        html = md.markdown(answer, extensions=["extra", "sane_lists"])
        return _clean_markdown_html(re.sub(r"\[(S\d+)\]", link, html))

    @app.get("/qa", response_class=HTMLResponse)
    def qa_page(request: Request, id: int | None = None, scope: str = ""):
        from .. import projects as _projects
        from .. import qa as qamod

        qamod.ensure_schema(registry)
        history = registry.query("SELECT id, question, created_at FROM qa_history ORDER BY id DESC LIMIT 50")
        current = None
        if id:
            row = registry.one("SELECT * FROM qa_history WHERE id=?", (id,))
            if row:
                sources = json.loads(row["sources_json"])
                current = {"row": row, "html": answer_html(row["answer"], sources), "sources": sources}
        pipeline.taxonomy()
        return render(request, "qa.html", history=history, current=current,
                      groups=_flat_tree(registry.collection_tree()),
                      fields=[f for f in registry.active_fields() if registry.field_paper_rows(f["id"])],
                      projects=_projects.all_projects(registry), want_scope=scope or (
                          current["row"]["scope"] if current else ""))

    @app.post("/api/qa/delete")
    async def api_qa_delete(request: Request):
        """Remove Q&A entries; their Markdown copies move to data_dir/trash/qa."""
        import shutil

        from .. import qa as qamod

        body = await json_body(request)
        qamod.ensure_schema(registry)
        n = 0
        for qid in [int(x) for x in body.get("ids", []) if str(x).isdigit()]:
            row = registry.one("SELECT kb_path FROM qa_history WHERE id=?", (qid,))
            if row is None:
                continue
            if row["kb_path"] and re.fullmatch(r"qa/[^/]+\.md", row["kb_path"]):
                src = config.knowledge_dir / row["kb_path"]
                if src.exists():
                    dest = config.data_dir / "trash" / "qa"
                    dest.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(src), str(dest / src.name))
            registry.execute("DELETE FROM qa_history WHERE id=?", (qid,))
            n += 1
        if n:
            pipeline.kb_commit(f"Delete {n} Q&A entr{'y' if n == 1 else 'ies'}")
        return {"ok": True, "deleted": n}

    @app.post("/api/qa")
    async def api_qa(request: Request):
        from .. import qa as qamod

        body = await json_body(request)
        try:
            r = await run_in_threadpool(qamod.ask, config, registry, pipeline.llm, str(body.get("question", "")),
                                        str(body.get("scope", "")))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:300]}"}
        return {"ok": True, "id": r["id"], "html": answer_html(r["answer"], r["sources"]), "sources": r["sources"],
                "keywords": r["keywords"], "cost": r["cost"], "model": r["model"]}

    # ------------------------------------------------------------------ reader
    def reader_pdf(paper_id: int) -> Path:
        row = registry.get_paper(paper_id)
        pv = _PDF_VERSION.get()
        if row is not None and pv is not None:
            f = _versions.file_path(config.knowledge_dir, registry, paper_id, pv)
            if f is None:
                raise HTTPException(404)
            return f
        f = pdf_file(row) if row else None
        if f is None:
            raise HTTPException(404)
        return f

    def shown_version(paper_id: int) -> int | None:
        """Negative for supplements, positive for article versions, None for a single main PDF."""
        pv = _PDF_VERSION.get()
        if pv is not None and pv < 0:
            return pv  # reader_pdf checked the supplement belongs to this paper
        vs = _versions.versions(config.knowledge_dir, registry, paper_id)
        if len(vs) < 2:
            return None
        return pv if pv in {v["file_id"] for v in vs} else vs[0]["file_id"]

    @app.get("/reader/{paper_id}", response_class=HTMLResponse)
    def reader_page(request: Request, paper_id: int, embed: int = 0, page: int | None = None, q: str = "",
                    evidence: int | None = None):
        if not 0 < paper_id < 2**63:
            raise HTTPException(404)
        if evidence is not None and 0 < evidence < 2**63:
            # Preserve exported links when a pending DOI is merged, even if SQLite reuses the old paper ID.
            moved = registry.one("SELECT paper_id FROM evidence_entries WHERE id=? AND merged_from=? AND paper_id!=?",
                                 (evidence, paper_id, paper_id))
            if moved:
                return RedirectResponse(request.url.replace(path=f"/reader/{moved['paper_id']}"), status_code=307)
            # Open a supplement directly so the intermediate main reader never records a page visit.
            attachment = registry.one(
                "SELECT s.id FROM paper_supplements s JOIN evidence_entries e "
                "ON s.paper_id=e.paper_id AND s.revision=e.revision WHERE e.id=? AND e.paper_id=?", (evidence, paper_id))
            if attachment and _PDF_VERSION.get() != -attachment["id"]:
                return RedirectResponse(request.url.include_query_params(pv=-attachment["id"]), status_code=307)
        reader_pdf(paper_id)
        if embed and request.headers.get("sec-fetch-dest") == "document":
            return RedirectResponse(request.url.remove_query_params("embed"), status_code=307,
                                    headers={"Vary": "Sec-Fetch-Dest"})
        vs = _versions.versions(config.knowledge_dir, registry, paper_id)
        shown = shown_version(paper_id)
        paper = registry.get_paper(paper_id)
        supplement = registry.one("SELECT * FROM paper_supplements WHERE paper_id=? AND id=?", (paper_id, -shown)) if shown and shown < 0 else None
        response = render(request, "reader.html", p=paper, embed=embed, start_page=page,
                          find=q, colors=reader_mod.COLORS, pdf_versions=vs if len(vs) > 1 else [],
                          shown_version=shown, supplement=supplement, reading_position=supplement or paper,
                          supplements=supplements.listed(registry, paper_id), kind_label=_versions.kind_label)
        if embed:
            response.headers.add_vary_header("Sec-Fetch-Dest")
        return response

    @app.post("/paper/{paper_id}/supplements")
    async def attach_supplement(paper_id: int, request: Request):
        async with request.form() as form:
            _check_csrf(str(form.get("csrf", "")), csrf_token)
            item = form.get("file")
            if not hasattr(item, "file"):
                raise HTTPException(400, _gettext("请选择 PDF 格式的补充材料。"))
            paper = registry.get_paper(paper_id)
            main_pdf = pdf_file(paper) if paper else None
            if main_pdf is None:
                raise HTTPException(404)
            try:
                sid = await run_in_threadpool(supplements.attach, config.knowledge_dir, registry, paper_id,
                                              main_pdf, item.filename or "", item.file)
            except ValueError as exc:
                raise HTTPException(400, _gettext(str(exc))) from None
        return {"ok": True, "url": f"/reader/{paper_id}?pv={-sid}"}

    @app.get("/api/reading/recent")
    def recent_reading():
        return {"recent": reading_progress.recent(registry)}

    @app.post("/api/reader/{paper_id}/progress")
    def save_reading_progress(paper_id: int, body: dict):
        _check_csrf(str(body.get("csrf", "")), csrf_token)
        path = reader_pdf(paper_id)
        doc, lock = reader_mod.DOCS.get(path)
        with lock:
            count = doc.page_count
        try:
            pv = _PDF_VERSION.get()
            written = reading_progress.save(registry, paper_id, body, count, -pv if pv and pv < 0 else None)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"ok": True, "saved": written, "recent": reading_progress.recent(registry)}

    @app.get("/api/reader/{paper_id}/info")
    def reader_info(paper_id: int, compact: bool = False):
        from ..evidence import document_revision

        path = reader_pdf(paper_id)
        data = reader_mod.info(path)
        data.update(revision=document_revision(path), ocr_available=ocr.available())
        shown = shown_version(paper_id)
        anns = registry.annotations(paper_id)
        if shown is not None and shown < 0:
            anns = [r for r in anns if r["pdf_file"] == shown]
        else:
            original = min((v["file_id"] for v in _versions.versions(config.knowledge_dir, registry, paper_id)), default=None)
            anns = [r for r in anns if (r["pdf_file"] or original) == (shown or original)]
        # The desktop needs decoded rectangles only. Retain the complete
        # response for clients that use sync metadata or raw JSON.
        if compact:
            fields = ("id", "page", "text", "color", "note", "style")
            data["annotations"] = [dict({k: r[k] for k in fields}, rects=json.loads(r["rects_json"])) for r in anns]
        else:
            data["annotations"] = [dict(r, rects=json.loads(r["rects_json"])) for r in anns]
        data["pdf_version"] = shown
        return data

    images = PageImages(config.data_dir / "cache" / "render", registry.start_worker)

    class ReaderImage(FileResponse):
        async def __call__(self, scope, receive, send):
            try:
                await super().__call__(scope, receive, send)
            finally:  # also release the reservation if a client disconnects mid-stream
                images.release(self.path)

    @app.get("/api/reader/{paper_id}/page/{n}.png")
    def reader_png(paper_id: int, n: int, scale: float = 2.0):
        try:
            f = reader_mod.render(reader_pdf(paper_id), n, scale, images.root, reserve=images.acquire)
        except IndexError:
            raise HTTPException(404) from None
        return ReaderImage(f, media_type="image/png", headers={"Cache-Control": "max-age=86400"})

    def text_layer(paper_id: int, n: int, *, force: bool = False):
        from ..search import index_ocr_page

        path = reader_pdf(paper_id)
        try:
            layer = reader_mod.page_layer_cached(path, n, ocr.cache_for(path, config.data_dir),
                                                 config.data_dir / "cache" / "layers", force=force)
        except IndexError:
            raise HTTPException(404) from None
        if layer["source"] == "ocr" and (_PDF_VERSION.get() or 0) >= 0:
            index_ocr_page(registry, paper_id, n, layer["words"])
        return layer

    @app.get("/api/reader/{paper_id}/page/{n}/words")
    def reader_words(paper_id: int, n: int, details: bool = False):
        layer = text_layer(paper_id, n)
        return layer if details else layer["words"]

    @app.post("/api/reader/{paper_id}/page/{n}/ocr")
    def reader_ocr(paper_id: int, n: int, body: dict):
        _check_csrf(str(body.get("csrf", "")), csrf_token)
        try:
            return {"ok": True, **text_layer(paper_id, n, force=True)}
        except ocr.OCRError as exc:
            return {"ok": False, "message": str(exc)}

    @app.get("/api/reader/{paper_id}/prepare-search")
    def reader_prepare_search(request: Request, paper_id: int):
        revision = request.headers.get("X-PaperMap-Revision")
        if revision and not request.state.remote:
            reader_mod.warm_search(reader_pdf(paper_id), revision)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @app.get("/api/reader/{paper_id}/search")
    def reader_search(request: Request, paper_id: int, q: str = ""):
        from ..evidence import document_revision

        path = reader_pdf(paper_id)
        revision = document_revision(path)
        if request.headers.get("X-PaperMap-Revision", revision) != revision:
            raise HTTPException(409, _gettext("PDF 版本已更换，请重新打开论文并选取原文。"))
        cache = ocr.cache_for(path, config.data_dir, revision=revision)
        batches = reader_mod.search_batches(path, q, cache=cache, revision=revision,
                                            layout_dir=config.data_dir / "cache" / "layers")
        headers = {"Cache-Control": "no-store", "Vary": "Accept"}
        if "application/x-ndjson" not in request.headers.get("accept", ""):
            return JSONResponse([hit for batch in batches for hit in batch["hits"]], headers=headers)

        def stream():
            # Starlette stops pulling on disconnect. Never queue a whole scan
            # or hold the PDF lock while the browser is consuming a batch.
            try:
                for batch in batches:
                    yield json.dumps(batch, separators=(",", ":")) + "\n"
            except Exception:
                # The status line has already been sent. A truncated prefix
                # must never be treated as a successful search.
                try:
                    changed = document_revision(path) != revision
                except OSError:
                    changed = True
                yield json.dumps({"error": "revision" if changed else "search"}) + "\n"

        class SearchStream(StreamingResponse):
            async def stream_response(self, send):
                try:
                    await super().stream_response(send)
                finally:
                    # StreamingResponse can retain the stopped sync iterator
                    # until GC. Release the last page and its hits immediately.
                    batches.close()

        return SearchStream(stream(), headers=headers, media_type="application/x-ndjson")

    @app.post("/api/reader/{paper_id}/annotations")
    async def annotation_add(paper_id: int, request: Request):
        body = await json_body(request)
        path = reader_pdf(paper_id)
        rects = reader_mod.clean_rects(body.get("rects"))
        if not rects or any(x1 <= x0 or y1 <= y0 for x0, y0, x1, y1 in rects):
            return {"ok": False, "message": _gettext("没有选中任何文字")}
        page = body.get("page", 0)

        def validate_target():
            from ..evidence import document_revision

            if "revision" in body and body["revision"] != document_revision(path):
                return _gettext("PDF 版本已更换，请重新打开论文并选取原文。")
            doc, lock = reader_mod.DOCS.get(path)
            with lock:
                if type(page) is not int or not 0 <= page < doc.page_count:
                    return _gettext("PDF 页码无效。")
            return None

        error = await run_in_threadpool(validate_target)
        if error:
            return {"ok": False, "message": error}
        color = body.get("color") if body.get("color") in reader_mod.COLORS else "yellow"
        text, note = str(body.get("text", ""))[:4000], str(body.get("note", ""))[:4000]
        aid = registry.add_annotation(paper_id, page, json.dumps(rects), text, color, note, shown_version(paper_id))
        annotation_updates.changed(paper_id, page)
        return {"ok": True, "id": aid, "mark": {"id": aid, "page": page, "rects": rects, "color": color,
                                                 "text": text, "note": note}}

    @app.post("/api/annotations/{ann_id}/{action}")
    async def annotation_action(ann_id: int, action: str, request: Request):
        body = await json_body(request)
        row = registry.one("SELECT * FROM annotations WHERE id=?", (ann_id,))
        if row is None:
            raise HTTPException(404)
        if action == "delete":
            registry.delete_annotation(ann_id)
        elif action == "update":
            cols = {}
            if "note" in body:
                cols["note"] = str(body["note"])[:4000]
            if body.get("color") in reader_mod.COLORS:
                cols["color"] = body["color"]
            if cols:
                registry.update_annotation(ann_id, **cols)
        else:
            raise HTTPException(404)
        annotation_updates.changed(row["paper_id"], row["page"], text_changed=action == "delete" or "note" in body)
        return {"ok": True}

    @app.post("/api/translate-text")
    async def translate_text(request: Request):
        """Quick translation of a selection in the reader (default translation service)."""
        from .. import translate as tr

        body = await json_body(request)
        text = " ".join(str(body.get("text", "")).split())
        if not text:
            return {"ok": False, "message": "没有选中文字"}
        if len(text) > 4000:
            return {"ok": False, "message": "选中文字超过 4000 个字符，请缩短选区，或在论文详情中选择「翻译全文」。"}
        trc = config.raw["translation"]
        try:
            svc = tr.service_by_id(config, None)
        except tr.TranslationError as exc:
            return {"ok": False, "message": str(exc)}
        if svc.get("kind") == "bilibili" and not trc.get("privacy_ack"):
            if not body.get("ack"):
                return {"ok": False, "need_ack": True}
            trc["privacy_ack"] = True
            config.save()
        target = i18n.translation_target(config)
        translator = tr.Translator(config, registry, pipeline.llm, svc)
        try:
            with translator.http:
                out, via = await run_in_threadpool(translator.translate_text, text, target, [], body.get("paper_id"))
        except tr.TranslationError as exc:
            return {"ok": False, "message": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"翻译失败：{type(exc).__name__}: {str(exc)[:200]}"}
        return {"ok": True, "translation": out, "model": via}

    @app.post("/paper/{paper_id}/translation-coverage")
    async def paper_translation_coverage(paper_id: int, request: Request):
        from .. import translate
        from ..evidence import document_revision

        body = await json_body(request)

        def check():
            pdf, card = pipeline._paper_files(paper_id, before_card=True)
            content = card.with_suffix(".translation.json").read_bytes()
            if hashlib.sha256(content).hexdigest() != body.get("version"):
                return {"ok": False, "message": _gettext("译文已更新，请重新打开这篇论文。")}
            saved = json.loads(content)
            if not isinstance(saved, dict) or not isinstance(saved.get("paragraphs"), list):
                raise ValueError("invalid translation")
            if saved.get("revision") and saved["revision"] != document_revision(pdf):
                return {"ok": False, "message": _gettext("当前 PDF 与生成译文时的版本不同。")}
            gaps = pdf_tasks.run(translate.saved_translation_gaps, pdf, saved["paragraphs"],
                                 ocr.cache_for(pdf, config.data_dir))
            msg = (_gettext("PDF 第 {pages} 页可能漏译，请对照原文核对。", pages=translate.page_ranges(gaps))
                   if gaps else _gettext("在可提取的正文中未发现漏译。"))
            return {"ok": True, "pages": gaps, "message": msg}

        try:
            return await run_in_threadpool(check)
        except (ValueError, OSError, RuntimeError, translate.TranslationError):
            return {"ok": False, "message": _gettext("无法核对这篇论文的 PDF 和译文。")}

    @app.post("/paper/{paper_id}/translate")
    async def paper_translate(paper_id: int, request: Request):
        from ..translate import TranslationError

        body = await json_body(request)
        sid = str(body.get("service") or "")
        tr = config.raw["translation"]
        svc = next((x for x in translation_services(config) if x.get("id") == (sid or tr.get("default"))), None)
        if svc is None:
            return {"ok": False, "message": "找不到这个翻译服务"}
        if svc.get("kind") == "bilibili" and not tr.get("privacy_ack"):
            if not body.get("ack"):
                return {"ok": False, "need_ack": True}
            tr["privacy_ack"] = True
            config.save()
        try:
            pipeline.submit_translation(paper_id, sid, reuse=bool(body.get("reuse")))
        except (ValueError, TranslationError) as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True}

    @app.post("/paper/{paper_id}/update")
    async def paper_update(paper_id: int, request: Request):
        body = await json_body(request)
        qid = body.get("question_id")
        try:
            pipeline.submit_update(paper_id, int(qid) if str(qid).isdigit() else 0)
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True}

    # ---------------------------------------------------------------- evidence gaps (stage 7 task 5)
    def _gap_terms(qid: int, text: str, terms) -> tuple[list[str], str]:
        from .. import gaps as gapmod

        mine = gapmod.clean_terms(terms or [])
        if mine:
            return mine, "user"
        if config.model_ready():  # papers are mostly English; gaps are often written in Chinese
            q = registry.one("SELECT title FROM evidence_questions WHERE id=?", (qid,))
            try:
                return pipeline.gap_terms(q["title"] if q else "", text), "model"
            except Exception as exc:  # noqa: BLE001 - fall back to the free terms
                registry.log("warning", f"Search terms for an evidence gap not generated: {exc}")
        return gapmod.auto_terms(text), "auto"

    @app.post("/api/evidence/questions/{qid}/gaps")
    async def gap_create(qid: int, request: Request):
        from .. import gaps as gapmod

        body = await json_body(request)
        text = body.get("text")
        try:
            if not isinstance(text, str) or not text.strip():
                raise ValueError("请写下缺少的证据。")
            terms, origin = await run_in_threadpool(_gap_terms, qid, text, body.get("terms"))
            gid = gapmod.add_gap(registry, qid, text, terms, origin)
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        found = await run_in_threadpool(gapmod.scan_library, registry, gid)
        return {"ok": True, "id": gid, "terms": gapmod.get_gap(registry, gid)["terms"], "found": found}

    @app.post("/api/gaps/{gid}")
    async def gap_action(gid: int, request: Request):
        from .. import gaps as gapmod

        body = await json_body(request)
        action = str(body.get("action", ""))
        g = gapmod.get_gap(registry, gid)
        if g is None:
            return {"ok": False, "message": "这个缺口不存在。"}
        try:
            if action == "edit":
                terms = body.get("terms")
                origin = "user"
                if body.get("regenerate"):
                    terms, origin = await run_in_threadpool(_gap_terms, g["question_id"], body.get("text") or g["text"], [])
                gapmod.update_gap(registry, gid, body.get("text"), terms, origin)
                return {"ok": True, "terms": gapmod.get_gap(registry, gid)["terms"], "found": await run_in_threadpool(gapmod.scan_library, registry, gid)}
            if action in ("close", "reopen"):
                pid = body.get("paper_id")
                gapmod.set_gap_status(registry, gid, "closed" if action == "close" else "open",
                                      int(pid) if str(pid).isdigit() else None)
                return {"ok": True, "found": await run_in_threadpool(gapmod.scan_library, registry, gid) if action == "reopen" else 0}
            if action == "delete":
                gapmod.delete_gap(registry, gid)
                return {"ok": True}
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": False, "message": "无效的操作"}

    @app.post("/api/gap-hits/{hid}")
    async def gap_hit_action(hid: int, request: Request):
        from .. import gaps as gapmod

        body = await json_body(request)
        action = str(body.get("action", ""))
        try:
            if action == "update":  # ask the model what the paper changes (task 3) — separate from the reminder
                h = registry.one("SELECT h.paper_id, g.question_id FROM gap_hits h JOIN question_gaps g "
                                 "ON g.id=h.gap_id WHERE h.id=?", (hid,))
                if h is None:
                    raise ValueError("这条提醒不存在。")
                pipeline.submit_update(h["paper_id"], h["question_id"])
                gapmod.decide_hit(registry, hid, "seen")
                return {"ok": True, "paper_id": h["paper_id"]}
            gapmod.decide_hit(registry, hid, action)
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True}

    @app.post("/api/updates/{card_id}")
    async def api_update_decide(card_id: int, request: Request):
        from .. import updates as upd

        body = await json_body(request)
        try:
            res = upd.decide(registry, card_id, str(body.get("action", "")), body.get("text") or "",
                             str(body.get("outcome") or ""))
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, **res}

    @app.post("/paper/{paper_id}/skill")
    async def paper_skill(paper_id: int, request: Request):
        body = await json_body(request)
        try:
            await run_in_threadpool(pipeline.submit_skill, paper_id, str(body.get("skill", "")))
        except ValueError as exc:
            return {"ok": False, "message": _gettext(str(exc))}
        return {"ok": True}

    import_jobs: dict[str, dict] = {}  # token -> per-file results of one drop / import button use

    @app.post("/api/import")
    async def api_import(request: Request):
        """PDFs dropped onto the window or chosen with the import button.
        When a group is selected (field 'collection'), imported papers join it."""
        from ..pdf_import import publish_pdf, staged_file

        form = await request.form()
        _check_csrf(str(form.get("csrf", "")), csrf_token)
        # dropped while the trial area was open: the papers stay in the trial area; otherwise the library
        dest = "trial" if str(form.get("dest", "")) == "trial" else "library"
        coll = str(form.get("collection", "") or "")
        coll_id = int(coll) if coll.isdigit() and registry.one("SELECT 1 FROM collections WHERE id=?", (int(coll),)) else None
        items = form.getlist("files")
        saved = []
        for item in items:
            if not hasattr(item, "filename") or not (item.filename or "").lower().endswith(".pdf"):
                continue
            with staged_file(config.imported_dir) as tmp:
                with tmp.open("wb") as fh:
                    while chunk := await item.read(1 << 20):
                        fh.write(chunk)
                saved.append(publish_pdf(tmp, item.filename))
        if saved:
            registry.log("info", f"Imported {len(saved)} PDF(s) into the library")
            from ..pdf_extract import sha256_file

            shas = await run_in_threadpool(lambda: [sha256_file(p) for p in saved])  # large PDFs: not on the loop
            if dest == "trial":
                for p in saved:
                    pipeline.import_dest[str(p.resolve())] = "trial"
            token = secrets.token_urlsafe(8)
            job = {"total": len(saved), "names": [p.name for p in saved], "items": [], "finished": False}
            if len(import_jobs) > 20:
                for k in [k for k, v in import_jobs.items() if v["finished"]][:10]:
                    import_jobs.pop(k, None)
            import_jobs[token] = job

            def run_import():
                task = registry.activity.start("import", "/?c=trial" if dest == "trial" else "/")
                task.progress(0, len(saved))
                try:
                    for p, sha in zip(saved, shas):
                        outcome = pipeline.handle_path(p)
                        trashed = pipeline.trash_hits.pop(str(p.resolve()), None)
                        f = registry.file_by_sha(sha)
                        pid = trashed or (f["paper_id"] if f is not None else None)
                        if coll_id and pid and not trashed:
                            registry.add_to_collection(coll_id, [pid])
                            pipeline._refresh_card(pid)
                        row = registry.get_paper(pid) if pid else None
                        item = {
                            "name": p.name, "outcome": outcome, "paper_id": pid,
                            "title": (row["title"] if row else "") or p.name,
                            "status": row["status"] if row else "", "trial": bool(row and row["trial"]),
                            "in_trash": bool(trashed)}
                        if row is not None and row["status"] == "doi_unverified" and row["doi_candidate"]:
                            # what the candidate DOI points to, shown beside the PDF's own title
                            item["doi_candidate"] = row["doi_candidate"]
                            try:
                                from .. import paper_meta

                                found = paper_meta.lookup(pipeline.metadata, row["doi_candidate"])
                                item["candidate_title"] = (found or {}).get("title", "")
                            except Exception:  # noqa: BLE001 - the panel just shows the DOI then
                                item["candidate_title"] = ""
                        job["items"].append(item)
                        task.progress(len(job["items"]), len(saved))
                finally:
                    job["finished"] = True
                    failed = len(job["items"]) < len(saved) or any(i["outcome"] == "error" for i in job["items"])
                    check = any(i["status"] in ("doi_unverified", "new", "error") for i in job["items"])
                    task.finish("error" if failed else "needs_review" if check else "done")

            background("import", run_import)
            return {"ok": True, "count": len(saved), "skipped": len(items) - len(saved), "token": token, "dest": dest}
        return {"ok": True, "count": 0, "skipped": len(items)}

    @app.get("/api/import/{token}")
    def api_import_status(token: str):
        job = import_jobs.get(token)
        if job is None:
            raise HTTPException(404)
        items = []
        for it in job["items"]:  # the paper may have moved on since: card written, DOI confirmed, restored
            row = registry.get_paper(it["paper_id"]) if it.get("paper_id") else None
            if row is not None:
                it = {**it, "status": row["status"], "trial": bool(row["trial"]), "title": row["title"] or it["title"],
                      "detail": row["status_detail"] or "",
                      "in_trash": it["in_trash"] and row["status"] == "ignored"}
            items.append(it)
        return {"ok": True, **job, "items": items, "model_ready": config.model_ready()}

    @app.post("/api/paper/{paper_id}/resolve-doi")
    async def api_resolve_doi(paper_id: int, request: Request):
        """From the import panel: the candidate DOI is right, or the PDF has no DOI."""
        body = await json_body(request)
        row = registry.get_paper(paper_id)
        if row is None or row["status"] != "doi_unverified":
            return {"ok": False, "message": _gettext("这篇论文已经处理过了。")}
        doi = None if body.get("nodoi") else str(body.get("doi") or row["doi_candidate"] or "")
        if doi is not None:
            from ..doi import normalize

            if not normalize(doi):
                return {"ok": False, "message": _gettext("这不是有效的 DOI")}
        background("doi", pipeline.resolve_unverified, paper_id, doi)
        return {"ok": True}

    @app.post("/api/import-ids")
    async def api_import_ids(request: Request):
        """DOIs / PMIDs / PMC IDs / arXiv IDs pasted into the add dialog: open-access PDFs are fetched."""
        from .. import id_import

        from .. import reflist

        body = await json_body(request)
        text = str(body.get("text", ""))[:20000]
        if body.get("preview"):
            if reflist.looks_like_references(text):
                return {"ok": True, "mode": "refs", "refs": len(reflist.parse(text))}
            return {"ok": True, "mode": "ids", "ids": [{"kind": k, "id": v} for k, v in id_import.parse_ids(text)]}
        job = id_import.start(pipeline, text)
        if not job["total"]:
            return {"ok": False, "message": _gettext("没有找到 DOI、PMID、PMCID 或 arXiv 编号")}
        return {"ok": True, **job}

    @app.post("/api/reflist")
    async def api_reflist(request: Request):
        """A pasted reference list or BibTeX / RIS file: look each entry up (nothing is imported yet)."""
        from .. import reflist

        body = await json_body(request)
        job = reflist.start(pipeline, str(body.get("text", ""))[:400000])
        if not job["total"]:
            return {"ok": False, "message": _gettext("没有识别出参考文献条目")}
        return {"ok": True, **job}

    @app.get("/api/reflist/{token}")
    def api_reflist_status(token: str):
        from .. import reflist

        return reflist.status(token)

    @app.get("/api/import-ids/{token}")
    def api_import_ids_status(token: str):
        from .. import id_import

        return id_import.status(token)

    def _recard_view(info: dict) -> dict:
        return {k: v for k, v in info.items() if k != "todo"} | {"todo": len(info["todo"])}

    @app.get("/api/recard")
    def api_recard():
        """Cards not in the current card language, with the cost of regenerating them."""
        from .. import recard

        return _recard_view(recard.overview(pipeline))

    @app.post("/api/recard/start")
    async def api_recard_start(request: Request):
        from .. import recard

        await json_body(request)
        try:
            res = await run_in_threadpool(recard.start, pipeline)
        except ValueError as exc:
            return {"ok": False, "message": _gettext(str(exc))}
        return {"ok": True, **res, **_recard_view(recard.overview(pipeline))}

    @app.post("/api/recard/stop")
    async def api_recard_stop(request: Request):
        from .. import recard

        await json_body(request)
        return {"ok": True, "stopped": recard.stop(registry), **_recard_view(recard.overview(pipeline))}

    @app.post("/bulk/start")
    def bulk_start(csrf: str = Form(...)):
        _check_csrf(csrf, csrf_token)
        pipeline.hold = False
        background("bulk", pipeline.process_pending)
        return RedirectResponse("/", status_code=303)

    # ------------------------------------------------------------------- costs
    @app.get("/costs", response_class=HTMLResponse)
    def costs(request: Request):
        month = registry.one("SELECT strftime('%Y-%m','now') AS m")["m"]
        by_purpose = registry.query(
            "SELECT purpose, count(*) AS n, sum(prompt_tokens) AS pin, sum(completion_tokens) AS pout, "
            "sum(cost_usd) AS cost, sum(1-ok) AS failed FROM llm_calls WHERE substr(created_at,1,7)=? "
            "GROUP BY purpose ORDER BY cost DESC", (month,))
        by_day = registry.query(
            "SELECT substr(created_at,1,10) AS day, count(*) AS n, sum(cost_usd) AS cost FROM llm_calls "
            "WHERE created_at >= date('now','-30 day') GROUP BY day ORDER BY day")
        by_month = registry.query(
            "SELECT substr(created_at,1,7) AS month, count(*) AS n, sum(cost_usd) AS cost, "
            "sum(prompt_tokens) AS pin, sum(completion_tokens) AS pout FROM llm_calls GROUP BY month ORDER BY month DESC LIMIT 12")
        recent = registry.query(
            "SELECT c.*, p.title FROM llm_calls c LEFT JOIN papers p ON p.id=c.paper_id ORDER BY c.id DESC LIMIT 50")
        papers_done = registry.one("SELECT count(*) AS n FROM papers WHERE status='done'")["n"]
        plan_usage = registry.query(
            "SELECT model, count(*) AS n, sum(prompt_tokens) AS pin, sum(completion_tokens) AS pout, "
            "sum(1-ok) AS failed, max(created_at) AS last FROM llm_calls "
            "WHERE billing='subscription' AND substr(created_at,1,7)=? GROUP BY model ORDER BY n DESC", (month,))
        total = registry.one("SELECT sum(cost_usd) AS c FROM llm_calls")["c"] or 0
        max_day = max([d["cost"] or 0 for d in by_day] + [1e-9])
        return render(request, "costs.html", by_purpose=by_purpose, by_day=by_day, by_month=by_month,
                      recent=recent, max_day=max_day, per_paper=(total / papers_done) if papers_done else 0,
                      eff=config.effective_llm(), est10=pipeline.estimate(10), plan_usage=plan_usage)

    @app.get("/paper/{paper_id}")
    def paper(paper_id: int):
        if registry.get_paper(paper_id) is None:
            raise HTTPException(404)
        return RedirectResponse(f"/?id={paper_id}", status_code=307)

    @app.post("/api/version-checks/{check_id}")
    async def version_check_decide(check_id: int, request: Request):
        await json_body(request)
        _versions.decide(registry, check_id)
        return {"ok": True}

    @app.post("/api/purposes")
    async def api_purposes(request: Request):
        """Turn a purpose tag on/off for one or several papers."""
        body = await json_body(request)
        try:
            n = _purposes.set_tag(registry, ids_of(body), str(body.get("tag", "")), bool(body.get("on", True)))
        except ValueError as exc:
            return {"ok": False, "message": _gettext(str(exc))}
        return {"ok": True, "changed": n}

    @app.post("/api/papers/delete")
    async def papers_delete(request: Request):
        """Move papers to the trash (data_dir/trash); restorable from the deleted-papers filter."""
        from .. import trash

        body = await json_body(request)
        done, errors = 0, []
        for pid in ids_of(body):
            try:
                await run_in_threadpool(trash.delete_paper, pipeline, pid)
                done += 1
            except (ValueError, OSError) as exc:
                errors.append(_gettext(str(exc)))
        return {"ok": not errors, "deleted": done, "message": "; ".join(errors)}

    @app.post("/paper/{paper_id}/restore")
    async def paper_restore(paper_id: int, request: Request):
        from .. import trash

        body = await json_body(request)
        try:
            await run_in_threadpool(trash.restore_paper, pipeline, paper_id)
        except (ValueError, OSError) as exc:
            return {"ok": False, "message": _gettext(str(exc))}
        row = registry.get_paper(paper_id)
        if body.get("to_library") and row is not None and row["trial"]:  # restored from a main-window import
            from .. import trial as _trial_mod

            _trial_mod.keep(pipeline, paper_id)
        return {"ok": True}

    @app.post("/paper/{paper_id}/retry")
    def retry(paper_id: int, csrf: str = Form(...)):
        _check_csrf(csrf, csrf_token)
        if registry.get_paper(paper_id) is None:
            raise HTTPException(404)
        registry.update_paper(paper_id, status="new")
        background("retry-paper", pipeline.process_pending)
        return RedirectResponse(f"/?id={paper_id}", status_code=303)

    # ------------------------------------------------------------ knowledge map
    @app.get("/map", response_class=HTMLResponse)
    def knowledge_map(request: Request):
        return render(request, "map.html")

    @app.get("/api/graph")
    def graph():
        pipeline.taxonomy()
        from ..library_graph import library_graph
        return library_graph(registry, config.output_language == "en" or _lang() in ("en", "de"))

    from .. import library_edits as libedit

    @app.post("/api/library/{kind}/{action}")
    async def library_edit(request: Request, kind: str, action: str):
        if not request.state.library_editable or kind not in ("fields", "handbooks"):
            raise HTTPException(403)
        data = await json_body(request)
        try:
            if action == "create":
                slug = await run_in_threadpool(libedit.create, pipeline, kind, data.get("name"), data.get("axis"), data.get("field", ""))
                return {"ok": True, "slug": slug}
            if action == "link" and kind == "handbooks":
                slug, field = data.get("source", ""), data.get("field", "")
                if not re.fullmatch(r"[\w.-]+", slug) or not (config.knowledge_dir / kind / (slug+".md")).is_file():
                    raise ValueError("手册不存在。")
                if field and field not in pipeline.taxonomy().by_slug:
                    raise ValueError("请选择现有学科。")
                registry.execute("INSERT OR REPLACE INTO handbook_fields VALUES(?,?)", (slug, field))
            elif action in ("merge", "undo"):
                await run_in_threadpool(libedit.change_merge, pipeline, kind, data.get("source"), data.get("target"), action == "undo")
            else:
                raise HTTPException(404)
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True}

    def library_context(kind):
        merges = registry.query("SELECT source,target FROM library_merges WHERE kind=? ORDER BY rowid DESC", (kind,))
        return dict(kind=kind, merges=merges, choices=registry.active_fields())

    @app.get("/fields", response_class=HTMLResponse)
    def fields_index(request: Request):
        pipeline.taxonomy()
        rows = registry.query(
            "SELECT f.*, (SELECT count(*) FROM paper_fields pf JOIN papers p ON p.id=pf.paper_id "
            " WHERE pf.field_id=f.id AND pf.status='accepted' AND p.status='done') AS n "
            "FROM fields f WHERE f.status IN ('active','retired') ORDER BY f.axis, f.sort_order"
        )
        return render(request, "fields.html", rows=rows, **library_context("fields"))

    @app.get("/field/{slug}", response_class=HTMLResponse)
    def field_page(request: Request, slug: str, created: int = 0, hb_started: int = 0, cons_started: int = 0):
        pipeline.taxonomy()
        f = registry.field_by_slug(slug)
        if f is None:
            raise HTTPException(404)
        field_map = libedit.edges(registry, "fields")
        if slug in field_map:
            return RedirectResponse("/field/" + libedit.root(field_map, slug))
        book_map = libedit.edges(registry, "handbooks")
        linked = {r["slug"]: r["field"] for r in registry.query("SELECT * FROM handbook_fields")}
        books = []
        for p in (config.knowledge_dir / "handbooks").glob("*.md"):
            if libedit.root(field_map, linked.get(p.stem, p.stem)) == slug:
                book = libedit.root(book_map, p.stem)
                if book not in {b[0] for b in books}:
                    name = registry.field_by_slug(book)
                    with (p.parent / (book + ".md")).open(encoding="utf-8") as stream:
                        meta, _ = _split_front(stream.read(4096))
                    books.append((book, meta.get("name") or (name["name_zh"] if name else book)))
        from ..kb_writer import read_user_section
        merged_notes = [(s, read_user_section(config.knowledge_dir / "fields" / (s+".md")))
                        for s in libedit.parts(field_map, slug)[1:]]
        path = config.knowledge_dir / "fields" / f"{slug}.md"
        if not path.exists():
            pipeline.refresh_fields({slug})
        body_html = cardify(md_html(_split_front(path.read_text("utf-8"))[1])) if path.exists() else ""
        from .. import questions as qmod

        suggested = qmod.field_questions(registry, f["id"], "suggested")
        for q in suggested:
            q["papers"] = qmod.paper_labels(registry, q["source"].get("paper_ids", []))
        from .. import updates as upd

        changes, unchanged_n = upd.confirmed_for_field(registry, f["id"])
        handbook_state = field_tasks.handbook_state(slug)
        from .. import notelinks as _nl

        return render(request, "field.html", books=books, merged_notes=merged_notes, f=f, body_html=body_html, rel=f"fields/{slug}.md",
                      jot_links=_nl.jots_linking(config.knowledge_dir, {f"fields/{slug}"}),
                      changes=changes, unchanged_n=unchanged_n, update_outcomes=upd.OUTCOMES,
                      field_questions=qmod.field_questions(registry, f["id"]), suggested_questions=suggested,
                      suggest_busy=("questions:" + slug) in busy,
                      has_handbook=(config.knowledge_dir / "handbooks" / f"{slug}.md").exists(),
                      created=created, hb_started=handbook_state["state"] == "working", hb_error=handbook_state.get("message"),
                      n_papers=len(registry.field_paper_rows(f["id"])),
                      cons_started=cons_started or ("consolidate" in busy))

    @app.post("/api/fields/{slug}/suggest-questions")
    async def api_suggest_questions(slug: str, body: dict):
        _check_csrf(str(body.get("csrf", "")), csrf_token)
        from .. import questions as qmod

        if registry.field_by_slug(slug) is None:
            raise HTTPException(404)
        key = "questions:" + slug
        if key in busy:
            return {"ok": False, "message": "正在提议，请稍候"}
        busy.add(key)
        try:
            created = await run_in_threadpool(qmod.suggest, pipeline.llm, config, registry, slug)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:300]}"}
        finally:
            busy.discard(key)
        return {"ok": True, "created": len(created)}

    # ------------------------------------------------------------------ review
    @app.get("/review", response_class=HTMLResponse)
    def review(request: Request, error: str = ""):
        pipeline.taxonomy()
        pipeline.migrate_legacy_proposals()
        unverified = registry.list_papers(status="doi_unverified", limit=1000)
        flagged = registry.query("SELECT * FROM papers WHERE status='done' AND needs_review=1 ORDER BY id DESC")
        items = [(p, registry.paper_field_rows(p["id"])) for p in flagged]
        pending = [(r, registry.pending_papers(r["id"])) for r in registry.pending_fields("open")]
        from .. import gaps as gapmod, updates as upd

        return render(request, "review.html", unverified=unverified, items=items, pending=pending,
                      update_cards=upd.pending(registry), update_outcomes=upd.OUTCOMES,
                      gap_hits=gapmod.new_hits(registry), version_checks=_versions.checks(registry, open_only=True),
                      threshold=pipeline.new_field_threshold,
                      builds={r["id"]: field_tasks.establishment_state(r["id"]) for r, _ in pending},
                      all_fields=registry.active_fields(), error=error,
                      squad_runs=[r for r in _squad_store.runs(registry) if r["pending"]],
                      translation_gaps=_translation_gaps(), model_review_pending=_model_review_pending(registry),
                      accept=float(config.classification.get("accept_confidence", 0.6)))

    def _translation_gaps():
        from .. import translate, translation_audit

        busy = {r["paper_id"] for r in registry.query("SELECT paper_id FROM jobs WHERE kind='translate' "
                                                      "AND status IN ('queued','running')")}
        return [{**g, "ranges": translate.page_ranges(g["pages"]), "busy": g["paper_id"] in busy}
                for g in translation_audit.flagged(registry)]

    @app.post("/review/label")
    def review_label(csrf: str = Form(...), paper_id: int = Form(...), slug: str = Form(...),
                     action: str = Form(...), back: str = Form("/review")):
        _check_csrf(csrf, csrf_token)
        if action not in ("accept", "reject", "add"):
            raise HTTPException(400)
        try:
            pipeline.set_label(paper_id, slug, action)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return RedirectResponse(back if back.startswith("/") else "/review", status_code=303)

    @app.post("/api/review/translations/dismiss")
    async def review_translations_dismiss(request: Request):
        """Mark suspected translation gaps as checked, for one paper or all listed ones."""
        from .. import translation_audit

        body = await json_body(request)
        ids = None if body.get("all") else [int(x) for x in body.get("paper_ids", []) if str(x).isdigit()]
        return {"ok": True, "dismissed": translation_audit.dismiss(registry, ids)}

    @app.post("/api/review/labels")
    async def review_labels_batch(request: Request):
        """Decide every uncertain label on the review page at once: accept or reject them all."""
        body = await json_body(request)
        action = str(body.get("action", ""))
        if action not in ("accept", "reject"):
            return {"ok": False, "message": _gettext("无效的操作")}
        min_conf = float(body.get("min_confidence") or 0)
        papers = 0
        for p in registry.query("SELECT id FROM papers WHERE status='done' AND needs_review=1"):
            left = False
            for r in registry.paper_field_rows(p["id"]):
                if r["status"] != "suggested":
                    continue
                if action == "accept" and (r["confidence"] or 0) < min_conf:
                    left = True
                    continue
                pipeline.set_label(p["id"], r["slug"], action)
            if not left:
                registry.update_paper(p["id"], needs_review=0)
            papers += 1
        return {"ok": True, "papers": papers}

    @app.post("/review/paper-ok")
    def review_paper_ok(csrf: str = Form(...), paper_id: int = Form(...)):
        """Accept the current labels as they are (clears the review flag)."""
        _check_csrf(csrf, csrf_token)
        for r in registry.paper_field_rows(paper_id):
            if r["status"] == "suggested":
                pipeline.set_label(paper_id, r["slug"], "reject")
        registry.update_paper(paper_id, needs_review=0)
        return RedirectResponse("/review", status_code=303)

    @app.post("/review/doi")
    def review_doi(csrf: str = Form(...), paper_id: int = Form(...), action: str = Form(...), doi: str = Form("")):
        _check_csrf(csrf, csrf_token)
        if action == "ignore":
            registry.update_paper(paper_id, status="ignored", status_detail="Ignored on the review page")
            return RedirectResponse("/review", status_code=303)
        try:
            if action == "use":
                # validate quickly so errors show on the page; processing runs in the background
                from ..doi import normalize

                if not normalize(doi):
                    raise ValueError("这不是有效的 DOI")
            background("doi", pipeline.resolve_unverified, paper_id, doi if action == "use" else None)
        except ValueError as exc:
            return RedirectResponse(f"/review?error={_q(str(exc))}", status_code=303)
        return RedirectResponse("/review", status_code=303)

    @app.get("/api/review/pending/{pending_id}/establishment")
    def field_establishment_status(pending_id: int):
        status = field_tasks.establishment_state(pending_id)
        if status.get("message"):
            status["message"] = _gettext(status["message"])
        return JSONResponse(status, headers={"Cache-Control": "no-store"})

    @app.post("/review/pending")
    def review_pending(request: Request, csrf: str = Form(...), pending_id: int = Form(...), action: str = Form(...),
                       slug: str = Form(""), name_zh: str = Form(""), name_en: str = Form(""),
                       description: str = Form(""), axis: str = Form(""), target: str = Form(""),
                       make_handbook: str = Form("")):
        _check_csrf(csrf, csrf_token)
        try:
            if action == "establish":
                details = {"slug": slug or None, "name_zh": name_zh or None, "name_en": name_en or None,
                           "description": description or None, "axis": axis or None}
                task = field_tasks.establish(pending_id, details, bool(make_handbook))
                if "application/json" in request.headers.get("accept", ""):
                    return JSONResponse({"state": "working"}, status_code=202)
                task.result()
                return RedirectResponse("/review", status_code=303)  # stay on the review page (2026-12-15)
            if action == "merge":
                pipeline.merge_pending(pending_id, target)
                return RedirectResponse("/review", status_code=303)
            if action == "reject":
                pipeline.reject_pending(pending_id)
                return RedirectResponse("/review", status_code=303)
        except (ValueError, TaxonomyError) as exc:
            return RedirectResponse(f"/review?error={_q(str(exc))}", status_code=303)
        raise HTTPException(400)

    # --------------------------------------------------------------- handbooks
    @app.get("/handbooks", response_class=HTMLResponse)
    def handbooks_index(request: Request):
        pipeline.taxonomy()
        d = config.knowledge_dir / "handbooks"
        rows = []
        hidden_books = libedit.edges(registry, "handbooks")
        for f in sorted(d.glob("*.md")) if d.exists() else []:
            if f.stem in hidden_books:
                continue
            field = registry.field_by_slug(f.stem)
            front = _split_front(f.read_text("utf-8"))[0]
            rows.append({"slug": f.stem, "name": front.get("name") or (field["name_zh"] if field else f.stem),
                         "name_en": field["name_en"] if field else "", "papers": front.get("papers"),
                         "generated": front.get("generated")})
        return render(request, "handbooks.html", rows=rows, **library_context("handbooks"))

    @app.get("/handbook/{slug}", response_class=HTMLResponse)
    def handbook_page(request: Request, slug: str):
        path = config.knowledge_dir / "handbooks" / f"{slug}.md"
        if not path.exists():
            raise HTTPException(404)
        mapping = libedit.edges(registry, "handbooks")
        if slug in mapping:
            return RedirectResponse("/handbook/" + libedit.root(mapping, slug) + "#part-" + slug)
        chapters = []
        for key in libedit.parts(mapping, slug)[1:]:
            doc = config.knowledge_dir / "handbooks" / (key + ".md")
            if doc.exists():
                meta, section = _split_front(doc.read_text("utf-8"))
                field = registry.field_by_slug(key)
                chapters.append((key, meta.get("name") or (field["name_zh"] if field else key), cardify(md_html(section))))
        return render(request, "handbook.html", slug=slug, chapters=chapters, choices=registry.active_fields(), body_html=cardify(md_html(_split_front(path.read_text("utf-8"))[1])),
                      rel=f"handbooks/{slug}.md", f=registry.field_by_slug(libedit.book_field(registry, slug)))

    @app.post("/field/{slug}/consolidate")
    def field_consolidate(slug: str, csrf: str = Form(...)):
        _check_csrf(csrf, csrf_token)
        if registry.field_by_slug(slug) is None:
            raise HTTPException(404)
        background("consolidate", _safe(pipeline.consolidate_field), slug)
        return RedirectResponse(f"/field/{slug}?cons_started=1", status_code=303)

    @app.get("/concepts", response_class=HTMLResponse)
    def concepts_index(request: Request):
        d = config.knowledge_dir / "concepts"
        rows = []
        for f in sorted(d.glob("*.md")) if d.exists() else []:
            front = _split_front(f.read_text("utf-8"))[0]
            rows.append({"slug": f.stem, "name": front.get("name", f.stem), "papers": front.get("papers", 0)})
        rows.sort(key=lambda r: -int(r["papers"] or 0))
        return render(request, "concepts.html", rows=rows)

    def _kb_notes_path(rel: str) -> Path:
        if not re.fullmatch(r"(concepts|fields|handbooks)/[\w.\-]+\.md", rel or "") or ".." in rel:
            raise HTTPException(404)
        path = config.knowledge_dir / rel
        if not path.is_file():
            raise HTTPException(404)
        return path

    def _notes_hints() -> set[str]:
        from .. import handbook as hb, kb_fields as kf

        hints = {"（写下用法、参数心得、踩过的坑…）", "(usage notes)"}
        for mod in (hb, kf):
            for h in getattr(mod, "H", {}).values():
                if isinstance(h, dict) and h.get("notes_hint"):
                    hints.add(h["notes_hint"])
        return hints

    @app.get("/reading-marks", response_class=HTMLResponse)
    def reading_marks_page(request: Request):
        from ..reading_marks import schema
        schema(registry)
        rows = registry.query("SELECT scope, MAX(title) AS title FROM reading_mark_blocks GROUP BY scope ORDER BY MAX(rowid) DESC")
        return render(request, "reading-marks.html", documents=rows)

    @app.get("/api/reading-marks/document")
    def reading_marks_document(rel: str):
        from ..mobile_handbook import document
        path = _kb_notes_path(rel)
        namespace = path.stem if rel.startswith("handbooks/") else rel[:-3]
        return document(registry, namespace, path.read_text("utf-8"))

    @app.post("/api/reading-marks")
    async def reading_marks_exchange(request: Request):
        from ..reading_marks import exchange
        body = await json_body(request)
        try:
            return exchange(registry, body, request.state.library_editable)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/kb/notes")
    def kb_notes_get(rel: str):
        from ..kb_writer import read_user_section

        text = read_user_section(_kb_notes_path(rel))
        if text is None:
            raise HTTPException(404)
        placeholder = text.strip() in _notes_hints()
        return {"ok": True, "text": "" if placeholder else text, "hint": text.strip() if placeholder else "",
                "html": "" if placeholder or not text.strip() else md_html(text)}

    @app.post("/api/kb/notes")
    async def kb_notes_save(request: Request):
        from ..kb_writer import read_user_section, write_user_section

        body = await json_body(request)
        text = body.get("text")
        if not isinstance(text, str) or len(text) > 100_000:
            return {"ok": False, "message": "笔记最多 10 万个字符"}
        path = _kb_notes_path(str(body.get("rel", "")))
        try:
            write_user_section(path, text)
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        pipeline.kb_commit(f"Edit notes in {body.get('rel')}")
        note = read_user_section(path) or ""
        return {"ok": True, "html": md_html(note) if note.strip() else ""}

    # Images pasted / dropped into a note live in knowledge/attachments/ and are written into the
    # Markdown as ../attachments/<name>, so the note also shows them when opened in Obsidian.
    @app.post("/api/kb/attachments")
    async def kb_attachment_upload(request: Request):
        _check_csrf(request.headers.get("x-csrf", ""), csrf_token)
        data = await request.body()
        if not data or len(data) > ATTACH_MAX:
            return {"ok": False, "message": "图片最大 20 MB"}
        ext = _image_ext(data)
        if not ext:
            return {"ok": False, "message": "只支持 PNG、JPEG、GIF、WebP 图片"}
        stem = re.sub(r"[^\w\-]+", "-", Path(unquote(request.headers.get("x-filename", "")) or "image").stem,
                      flags=re.A).strip("-")[:40] or "image"
        name = f"{stem}-{hashlib.sha256(data).hexdigest()[:10]}.{ext}"
        folder = config.knowledge_dir / "attachments"
        folder.mkdir(parents=True, exist_ok=True)
        if not (folder / name).exists():  # same picture pasted twice is stored once
            (folder / name).write_bytes(data)
        return {"ok": True, "src": f"../attachments/{name}", "name": name, "alt": stem}

    @app.get("/attachments/{name}")
    def kb_attachment(name: str):
        f = config.knowledge_dir / "attachments" / name
        ext = name.rsplit(".", 1)[-1].lower()
        if not re.fullmatch(r"[\w\-]+\.(png|jpe?g|gif|webp)", name, flags=re.A) or not f.is_file():
            raise HTTPException(404)
        return FileResponse(f, media_type=ATTACH_TYPES[ext], headers={"Cache-Control": "max-age=86400",
                                                                       "X-Content-Type-Options": "nosniff"})

    @app.get("/concept/{slug}", response_class=HTMLResponse)
    def concept_page(request: Request, slug: str):
        path = config.knowledge_dir / "concepts" / f"{slug}.md"
        if not path.exists() or not re.fullmatch(r"[a-z0-9-]+", slug):
            raise HTTPException(404)
        return render(request, "concept.html", body_html=cardify(md_html(_split_front(path.read_text("utf-8"))[1])),
                      rel=f"concepts/{slug}.md")

    @app.post("/handbook/{slug}/generate")
    def handbook_generate(slug: str, csrf: str = Form(...)):
        _check_csrf(csrf, csrf_token)
        if registry.field_by_slug(slug) is None:
            raise HTTPException(404)
        field_tasks.handbook(slug)
        return RedirectResponse(f"/field/{slug}?hb_started=1", status_code=303)

    # ---------------------------------------------------------------- taxonomy
    @app.get("/taxonomy", response_class=HTMLResponse)
    def taxonomy_page(request: Request, saved: int = 0, error: str = "", started: int = 0):
        spec = str(config.raw.get("taxonomy_file") or "default")
        path = resolve_path(spec, config.data_dir)
        error_now = ""
        try:
            tax = pipeline.taxonomy()
        except TaxonomyError as exc:
            tax, error_now = None, str(exc)
        text = path.read_text("utf-8") if path is not None and path.exists() else builtin_text(spec if spec in BUILTIN else "default")
        return render(request, "taxonomy.html", tax=tax, spec=spec, is_builtin=path is None, text=text,
                      builtin=BUILTIN, saved=saved, error=error or error_now, started=started,
                      stale=pipeline.stale_classification_count(),
                      unclassified=registry.one("SELECT count(*) AS n FROM papers WHERE status='done' AND trial=0 "
                                                "AND classify_key IS NULL")["n"],
                      custom_path=config.data_dir / "taxonomy.yaml")

    @app.post("/taxonomy/preset")
    def taxonomy_preset(csrf: str = Form(...), preset: str = Form(...)):
        _check_csrf(csrf, csrf_token)
        if preset not in BUILTIN and preset != "taxonomy.yaml":
            raise HTTPException(400)
        config.raw["taxonomy_file"] = preset
        config.save()
        pipeline.taxonomy()
        background("fields", pipeline.refresh_fields)
        return RedirectResponse("/taxonomy?saved=1", status_code=303)

    @app.post("/taxonomy/save")
    def taxonomy_save(csrf: str = Form(...), yaml_text: str = Form(...)):
        _check_csrf(csrf, csrf_token)
        yaml_text = yaml_text.replace("\r\n", "\n").replace("\r", "\n")  # browsers submit CRLF
        try:
            parse_text(yaml_text)
        except TaxonomyError as exc:
            return RedirectResponse(f"/taxonomy?error={_q(str(exc))}", status_code=303)
        target = config.data_dir / "taxonomy.yaml"
        tmp = target.with_suffix(".yaml.tmp")
        tmp.write_text(yaml_text, "utf-8")
        tmp.replace(target)
        config.raw["taxonomy_file"] = "taxonomy.yaml"
        config.save()
        pipeline.taxonomy()
        background("fields", pipeline.refresh_fields)
        return RedirectResponse("/taxonomy?saved=1", status_code=303)

    @app.post("/taxonomy/reclassify")
    def taxonomy_reclassify(csrf: str = Form(...), mode: str = Form("stale")):
        _check_csrf(csrf, csrf_token)
        if mode not in ("stale", "all", "unclassified"):
            raise HTTPException(400)
        background("classify", pipeline.classify_papers, mode)
        return RedirectResponse("/taxonomy?started=1", status_code=303)

    @app.post("/api/app/show")
    def app_show():
        """A second launch of the desktop app asks this instance to show its window."""
        fn = getattr(app.state, "show_window", None)
        if fn is None:
            return {"ok": False}
        fn()
        return {"ok": True}

    @app.post("/api/translation/services")
    async def tr_service_add(request: Request):
        body = await json_body(request)
        name, base, model = (str(body.get(k, "")).strip() for k in ("name", "base_url", "model"))
        if not (name and base and model):
            return {"ok": False, "message": "名称、Base URL 和模型名都要填"}
        tr = config.raw["translation"]
        sid = "custom-" + secrets.token_hex(3)
        tr.setdefault("services", []).append({
            "id": sid, "name": name, "kind": "custom", "base_url": base, "model": model,
            "api_key": str(body.get("api_key", "")).strip(),
            "protocol": body.get("protocol") if body.get("protocol") in PROTOCOLS else "openai",
            "mode": body.get("mode") if body.get("mode") in ("translate", "polish", "custom") else "translate",
            "prompt": str(body.get("prompt", "")),
            "price_input_per_1m": float(body.get("price_in") or 0), "price_output_per_1m": float(body.get("price_out") or 0),
        })
        config.save()
        return {"ok": True, "id": sid}

    @app.post("/api/translation/services/{sid}/delete")
    async def tr_service_delete(sid: str, request: Request):
        await json_body(request)
        tr = config.raw["translation"]
        if sid.startswith("ext."):
            return {"ok": False, "message": "请在扩展设置里停用所属插件"}
        if sid in ("bilibili", "main") or sid in OFFICIAL_TRANSLATION_SERVICES:
            return {"ok": False, "message": "内置服务不能删除"}
        tr["services"] = [x for x in tr.get("services", []) if x.get("id") != sid]
        if tr.get("default") == sid:
            tr["default"] = "bilibili"
        config.save()
        return {"ok": True}

    # ------------------------------------------------------------------ skills
    @app.get("/skills", response_class=HTMLResponse)
    def skills_page(request: Request, saved: int = 0):
        from .. import skills_runtime as sr

        skills = sr.discover(config)
        return render(request, "skills.html", skills=sorted(skills.values(), key=lambda k: (not k.supported, k.source != "builtin", k.label)),
                      default_skill=sr.default_skill_id(config, skills),
                      auto=bool((config.raw.get("skills") or {}).get("auto_new_papers")), saved=saved,
                      skills_dir=config.data_dir / "skills")

    @app.post("/skills")
    def skills_save(csrf: str = Form(...), default: str = Form(""), auto: str = Form("")):
        from .. import skills_runtime as sr

        _check_csrf(csrf, csrf_token)
        if default:
            try:
                sr.require_skill(config, default)
            except ValueError as exc:
                raise HTTPException(400, _gettext(str(exc))) from exc
        sk = config.raw.setdefault("skills", {})
        sk["default"] = default
        sk["auto_new_papers"] = bool(auto)
        config.save()
        return RedirectResponse("/skills?saved=1", status_code=303)

    @app.post("/api/skills/install")
    async def skills_install(request: Request):
        from .. import skills_runtime as sr

        body = await json_body(request)
        try:
            sk = await run_in_threadpool(sr.install, config, Path(str(body.get("path", ""))))
        except (ValueError, OSError) as exc:
            return {"ok": False, "message": _gettext(str(exc))}
        return {"ok": True, "id": sk.id, "supported": sk.supported, "reason": sk.reason}

    @app.post("/shutdown")
    def shutdown(csrf: str = Form(...)):
        """Quit button for the packaged app (no terminal to press Ctrl+C in).
        Work in progress is resumed on the next start."""
        _check_csrf(csrf, csrf_token)
        quit_app = getattr(app.state, "desktop_quit", lambda: os._exit(0))
        threading.Timer(0.5, quit_app).start()
        return HTMLResponse("<p style='font-family:sans-serif;padding:40px'>Taionis Papers 已退出。可以关闭这个页面。</p>")

    @app.get("/events", response_class=HTMLResponse)
    def events(request: Request):
        return render(request, "events.html", events=registry.recent_events(500))

    mobile.field_tasks = field_tasks
    mobile_settings = mount_mobile(app, mobile, registry, render, csrf_token, _check_csrf, SETTINGS_GROUPS)

    @app.get("/settings", response_class=HTMLResponse)
    def settings(request: Request, saved: int = 0, welcome: int = 0, section: str = "models"):
        from ..claude_cli import model_options as claude_model_options

        section = section if section in SETTINGS_SECTIONS else "models"
        llm = config.llm
        eff = config.effective_llm()
        custom = llm.get("custom") or {}
        official_env = PROVIDERS["deepseek"]["api_key_env"]
        tr_services = []
        for svc in translation_services(config):
            public = {field: svc[field] for field in ("id", "name", "kind", "model", "plugin") if field in svc}
            if svc.get("id") in OFFICIAL_TRANSLATION_SERVICES and svc.get("kind") == svc["id"]:
                public.update(official=True, has_api_key=bool(svc.get("api_key")), has_app_id=bool(svc.get("app_id")))
            tr_services.append(public)
        return render(
            request, "settings.html", cfg=config, saved=saved, langs=LANGS,
            output_languages=i18n.OUTPUT_LANGUAGES, translation_targets=i18n.TRANSLATION_TARGETS,
            ui_lang_choice=(config.raw.get("appearance") or {}).get("language")
            if (config.raw.get("appearance") or {}).get("language") in i18n.LANGUAGES else "system",
            providers=PROVIDERS, protocols=PROTOCOLS, provider=llm.get("provider", "deepseek"),
            eff=eff, custom=custom, presets=config.model_presets(), preset_state=llm.get("presets") or {},
            official_key_state=("env" if os.environ.get(official_env) else "local" if llm.get("api_key") else ""),
            custom_key_state="local" if custom.get("api_key") else "",
            inbox_text="\n".join(str(p) for p in config.raw.get("inbox_dirs") or []),
            exclude_dirs=", ".join(config.exclude_dir_names),
            exclude_patterns=", ".join(config.exclude_patterns),
            git_available=kb_git.available(), welcome=welcome,
            kb_dir=str(config.knowledge_dir), kb_default=(config.knowledge_dir == config.data_dir / "knowledge"),
            data_dir=str(config.data_dir),
            palettes=__import__("papermap.themes", fromlist=["x"]).PALETTES,
            appearances=__import__("papermap.themes", fromlist=["x"]).APPEARANCES,
            ui_languages=i18n.LANGUAGES,
            palette_groups=__import__("papermap.themes", fromlist=["x"]).PALETTE_GROUPS,
            swatches=__import__("papermap.themes", fromlist=["x"]).SWATCH,
            backups=backup_mod.list_backups(config)[:30], backup_cfg=backup_mod.settings(config), mirror_state=backup_mod.mirror_state(config),
            backup_dir=str(backup_mod.backup_dir(config)),
            tr={**config.raw["translation"], "services": tr_services}, bilibili_models=__import__("papermap.translate", fromlist=["x"]).BILIBILI_MODELS,
            protocols_all=PROTOCOLS,
            claude_model_options=claude_model_options(),
            **(mobile_settings() if section == "mobile" else {}),
            settings_section=section, settings_groups=SETTINGS_GROUPS,
            settings_group_label=SETTINGS_SECTIONS[section][0], settings_title=SETTINGS_SECTIONS[section][1],
        )

    @app.post("/settings")
    async def save_settings(
        request: Request,
        csrf: str = Form(...),
        provider: str = Form("deepseek"),
        official_api_key: str = Form(""),
        official_model: str = Form(""),
        clear_official_key: str = Form(""),
        custom_base_url: str = Form(""),
        custom_api_key: str = Form(""),
        clear_custom_key: str = Form(""),
        custom_protocol: str = Form("openai"),
        custom_model: str = Form(""),
        custom_price_in: float = Form(0),
        custom_price_cache: str = Form(""),
        custom_price_out: float = Form(0),
        custom_multiplier: float = Form(1.0),
        custom_peak: str = Form(""),
        custom_billing: str = Form(""),
        output_language: str = Form("auto"),
        monthly_budget_usd: float = Form(5),
        inbox_dirs: str = Form(""),
        exclude_dirs: str = Form(""),
        exclude_patterns: str = Form(""),
        contact_email: str = Form(""),
        openalex_api_key: str = Form(""),
        clear_openalex_key: str = Form(""),
        tracking_enabled: str = Form(""),
        tracking_model_rank: str = Form(""),
        tracking_digest: str = Form(""),
        tracking_translate: str = Form(""),
        tracking_take_in_to: str = Form("trial"),
        tracking_trial_all: str = Form(""),
        tracking_daily: str = Form("3"),
        tr_default: str = Form("bilibili"),
        tr_bilibili_model: str = Form("Index-Translate-35B-A3B"),
        tr_target: str = Form("auto"),
        tr_fallback: str = Form(""),
        tr_auto: str = Form(""),
        new_field_threshold: int = Form(3),
        embedding_model: str = Form(""),
        knowledge_git: str = Form(""),
    ):
        _check_csrf(csrf, csrf_token)
        form = await request.form()
        reasoning_values = {}
        for pid in SIGN_IN_PROVIDERS:
            field = f"p_{pid}_reasoning_effort"
            if field in form:
                try:
                    reasoning_values[pid] = normalize_reasoning_effort(form[field])
                except ConfigError as exc:
                    raise HTTPException(422, str(exc)) from exc
        raw = config.raw
        from .. import excluded_models
        from ..translate import BILIBILI_MODELS

        presets = config.model_presets()
        if provider in presets:
            wanted = str(form.get(f"p_{provider}_model") or ((config.llm.get("presets") or {}).get(provider) or {}).get("model") or "")
        else:
            wanted = custom_model if provider == "custom" else official_model
        if excluded_models.banned(config, wanted):
            raise HTTPException(409, _gettext("{model} 在「不用的模型」名单里。请先把它移出名单，再设为主模型。", model=wanted))
        if provider.startswith("ext.") and provider not in presets and provider != config.llm.get("provider"):
            raise HTTPException(409, "模型插件已停用或接口已更新，请刷新设置")
        tr = raw["translation"]
        if any(x.get("id") == tr_default for x in translation_services(config)):
            tr["default"] = tr_default
        for svc in tr.get("services", []):
            if svc.get("kind") == "bilibili" and tr_bilibili_model in BILIBILI_MODELS:
                svc["model"] = tr_bilibili_model
            sid = svc.get("id")
            if sid in OFFICIAL_TRANSLATION_SERVICES and svc.get("kind") == sid:
                fields = ("app_id", "api_key") if sid == "niutrans" else ("api_key",)
                for field in fields:
                    value = str(form.get(f"tr_{sid}_{field}", "")).strip()
                    if form.get(f"tr_{sid}_clear"):
                        svc.pop(field, None)
                    elif value:
                        svc[field] = value
        tr["target_language"] = tr_target if tr_target in i18n.TRANSLATION_TARGETS else "auto"
        tr["fallback_to_main"] = bool(tr_fallback)
        tr["auto_new_papers"] = bool(tr_auto)
        raw["new_field_threshold"] = max(1, new_field_threshold)
        raw.setdefault("embedding", {})["model"] = embedding_model.strip()
        raw["knowledge_git"] = bool(knowledge_git)
        form_b = await request.form()
        if form_b.get("backup_form"):
            b = raw.setdefault("backup", {})
            b["enabled"] = bool(form_b.get("backup_enabled"))
            try:
                b["keep"] = max(1, min(365, int(str(form_b.get("backup_keep") or 14))))
            except ValueError:
                b["keep"] = 14
            b["dir"] = str(form_b.get("backup_dir") or "").strip()
            b["mirror_enabled"] = bool(form_b.get("mirror_enabled"))
            b["mirror_dir"] = str(form_b.get("mirror_dir") or "").strip()
            try:
                raw["trash_days"] = max(0, min(3650, int(str(form_b.get("trash_days") or 30))))
            except ValueError:
                raw["trash_days"] = 30
        llm = raw["llm"]
        previous_provider = llm.get("provider")
        llm["provider"] = provider if provider in (*PROVIDERS, *presets, "custom") or provider == llm.get("provider") else "deepseek"
        store = llm.setdefault("presets", {})
        for pid in presets:
            st = store.get(pid) or {}
            f = {k: str(form.get(f"p_{pid}_{k}", "")).strip() for k in ("key", "model", "in", "hit", "out", "clear")}
            # The browser posts hidden panes too. An untouched default must not
            # register an account for later probing by the chat model picker.
            if (pid == "antigravity_acp" and pid not in store and pid not in (llm["provider"], previous_provider)
                    and f["model"] in ("", "auto") and not reasoning_values.get(pid)):
                continue
            if pid in SIGN_IN_PROVIDERS:
                st.pop("api_key", None)
            elif f["clear"]:
                st.pop("api_key", None)
            elif f["key"]:
                st["api_key"] = f["key"]
            if f["model"] or (pid in ("chatgpt_plan", "antigravity_acp") and f"p_{pid}_model" in form):
                st["model"] = f["model"]
            if pid in reasoning_values:
                st["reasoning_effort"] = reasoning_values[pid]
            for k, name in (("in", "price_input_per_1m"), ("hit", "price_cache_hit_per_1m"), ("out", "price_output_per_1m")):
                if f"p_{pid}_{k}" in form:
                    try:
                        st[name] = max(0.0, float(f[k])) if f[k] else None
                    except ValueError:
                        st[name] = None
            if st:
                store[pid] = st
        if official_model in PROVIDERS["deepseek"]["models"]:
            llm["model"] = official_model
        if clear_official_key:
            llm["api_key"] = ""
        elif official_api_key.strip():
            llm["api_key"] = official_api_key.strip()
        c = llm.setdefault("custom", {})
        c["base_url"] = custom_base_url.strip()
        c["protocol"] = custom_protocol if custom_protocol in PROTOCOLS else "openai"
        c["model"] = custom_model.strip()
        c["price_input_per_1m"] = max(0.0, custom_price_in)
        c["price_output_per_1m"] = max(0.0, custom_price_out)
        try:
            c["price_cache_hit_per_1m"] = max(0.0, float(custom_price_cache)) if custom_price_cache.strip() else None
        except ValueError:
            c["price_cache_hit_per_1m"] = None
        c["price_multiplier"] = custom_multiplier if custom_multiplier > 0 else 1.0
        c["peak_schedule"] = "deepseek" if custom_peak else "none"
        c["billing"] = "subscription" if custom_billing else "token"
        if clear_custom_key:
            c["api_key"] = ""
        elif custom_api_key.strip():
            c["api_key"] = custom_api_key.strip()
        llm["monthly_budget_usd"] = max(0.0, monthly_budget_usd)
        if output_language in i18n.OUTPUT_LANGUAGES:
            raw["output_language"] = output_language
        raw["inbox_dirs"] = [ln.strip() for ln in inbox_dirs.splitlines() if ln.strip()]
        raw["exclude"]["dir_names"] = _csv(exclude_dirs)
        raw["exclude"]["filename_patterns"] = _csv(exclude_patterns)
        raw["metadata"]["contact_email"] = contact_email.strip()
        if clear_openalex_key:
            raw["metadata"]["openalex_api_key"] = ""
        elif openalex_api_key.strip():
            raw["metadata"]["openalex_api_key"] = openalex_api_key.strip()
        pipeline.metadata.openalex_key = raw["metadata"].get("openalex_api_key", "")
        if "tracking_form" in form:
            tr = raw.setdefault("tracking", {})
            tr["enabled"] = bool(tracking_enabled)
            tr["model_rank"] = bool(tracking_model_rank)
            tr["digest"] = bool(tracking_digest)
            tr["translate"] = bool(tracking_translate)
            tr["take_in_to"] = tracking_take_in_to if tracking_take_in_to in ("trial", "library") else "trial"
            tr["trial_all_imports"] = bool(tracking_trial_all)
            tr["daily_picks"] = int(tracking_daily) if tracking_daily in ("0", "3", "5") else 3
        config.validate()
        path = config.save()
        try:
            path.chmod(0o600)
        except OSError:
            pass
        pipeline.llm.reset_client()
        background("settings-pending", pipeline.process_pending)
        target = "/settings?saved=1"
        if "settings_section" in form:
            section = str(form["settings_section"])
            target += "&section=" + (section if section in SETTINGS_SECTIONS else "models")
        return RedirectResponse(target, status_code=303)

    def _form_llm(body: dict) -> dict:
        """Effective LLM settings from the (unsaved) form; blank key = stored key."""
        _check_csrf(str(body.get("csrf", "")), csrf_token)
        llm = copy.deepcopy(config.llm)
        provider = body.get("provider", "deepseek")
        presets = config.model_presets()
        if str(provider).startswith("ext.") and provider not in presets:
            raise HTTPException(409, "模型插件已停用或接口已更新，请刷新设置")
        llm["provider"] = provider if provider in (*PROVIDERS, *presets, "custom") else "deepseek"
        if llm["provider"] in presets:
            st = llm.setdefault("presets", {}).setdefault(llm["provider"], {})
            if str(body.get("model", "")).strip() or (llm["provider"] in ("chatgpt_plan", "antigravity_acp") and "model" in body):
                st["model"] = str(body["model"]).strip()
            if llm["provider"] in SIGN_IN_PROVIDERS and "reasoning_effort" in body:
                try:
                    st["reasoning_effort"] = normalize_reasoning_effort(body["reasoning_effort"])
                except ConfigError as exc:
                    raise HTTPException(422, str(exc)) from exc
            if llm["provider"] in SIGN_IN_PROVIDERS:
                st.pop("api_key", None)
            elif str(body.get("api_key", "")).strip():
                st["api_key"] = str(body["api_key"]).strip()
        elif llm["provider"] == "custom":
            c = llm.setdefault("custom", {})
            c["base_url"] = str(body.get("base_url", "")).strip()
            c["protocol"] = body.get("protocol") if body.get("protocol") in PROTOCOLS else "openai"
            c["model"] = str(body.get("model", "")).strip()
            if str(body.get("api_key", "")).strip():
                c["api_key"] = str(body["api_key"]).strip()
        else:
            if body.get("model") in PROVIDERS[llm["provider"]]["models"]:
                llm["model"] = body["model"]
            if str(body.get("api_key", "")).strip():
                llm["api_key"] = str(body["api_key"]).strip()
        return config.resolve_llm(llm)

    async def _account_action(request: Request, provider: str, action: str):
        body = await request.json()
        _check_csrf(str(body.get("csrf", "")), csrf_token)
        if provider not in SIGN_IN_PROVIDERS:
            raise HTTPException(404)
        if (action == "cancel" and provider != "chatgpt_plan") or (action == "logout" and provider == "antigravity_acp"):
            raise HTTPException(404)
        try:
            client = _account_client(provider, config.data_dir)
            method = "start" if action == "login" and provider == "chatgpt_plan" else action
            if method == "start":
                data = await run_in_threadpool(client.start, consent=bool(body.get("consent")))
            elif method == "login" and provider == "antigravity_acp":
                data = await run_in_threadpool(client.start_login)
            elif method == "status" and provider in ("claude_cli", "antigravity_acp") and body.get("refresh"):
                data = await run_in_threadpool(client.status, refresh=True)
            else:
                data = await run_in_threadpool(getattr(client, method))
            if action == "cancel":
                data = {**await run_in_threadpool(client.status), "message": "已取消登录等待。"}
            # Never pass through credentials returned by an auth implementation.
            allowed = ("ready", "available", "authenticated", "message", "status", "auth_method",
                       "subscription_type", "billing", "models", "url", "expires_at", "pending",
                       "connected", "email", "error", "error_code", "needs_consent")
            result = {k: data[k] for k in allowed if k in data}
            if provider in ("claude_cli", "antigravity_acp") and isinstance(result.get("message"), str):
                result["message"] = _gettext(result["message"])
            result["ok"] = bool(data.get("ok", True))
            if provider == "chatgpt_plan" and data.get("error_code") in ("scope_missing", "access_denied"):
                result["needs_consent"] = True
            if action == "logout":
                pipeline.llm.reset_client()
            return result
        except Exception as exc:  # noqa: BLE001
            if provider == "chatgpt_plan":
                from ..chatgpt_auth import ChatGPTAuthError

                if isinstance(exc, ChatGPTAuthError):
                    return {"ok": False, "error": str(exc), "message": str(exc), "error_code": exc.code,
                            "needs_consent": exc.code in ("scope_missing", "access_denied"), "pending": exc.code == "login_pending"}
            registry.log("warning", f"{provider} {action} failed ({type(exc).__name__})")
            return {"ok": False, "message": f"连接操作失败（{type(exc).__name__}），请重试或查看活动日志"}

    @app.post("/api/accounts/{provider}/status")
    async def account_status(provider: str, request: Request):
        return await _account_action(request, provider, "status")

    @app.post("/api/accounts/{provider}/login")
    async def account_login(provider: str, request: Request):
        return await _account_action(request, provider, "login")

    @app.post("/api/accounts/{provider}/logout")
    async def account_logout(provider: str, request: Request):
        return await _account_action(request, provider, "logout")

    @app.post("/api/accounts/{provider}/cancel")
    async def account_cancel(provider: str, request: Request):
        return await _account_action(request, provider, "cancel")

    @app.get("/i18n/{code}.js")
    def i18n_js(code: str):
        code = i18n.normalize(code)
        body = "window.PM_T=" + json.dumps(i18n.catalog(code), ensure_ascii=False) + ";"
        return Response(body, media_type="text/javascript", headers={"Cache-Control": "max-age=86400"})

    @app.post("/api/appearance")
    async def api_appearance(body: dict):
        _check_csrf(str(body.get("csrf", "")), csrf_token)
        from ..themes import normalize

        config.raw["appearance"] = normalize({**(config.raw.get("appearance") or {}), **body})
        config.save()
        return {"ok": True, **config.raw["appearance"]}

    def _bg_dir() -> Path:
        return Path(config.data_dir) / "appearance"

    @app.get("/theme/background")
    def theme_background():
        from ..themes import normalize

        name = normalize(config.raw.get("appearance"))["bg"]
        path = _bg_dir() / name if name else None
        if path is None or not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, headers={"Cache-Control": "max-age=31536000, immutable"})

    @app.post("/api/appearance/background")
    async def api_appearance_background(request: Request):
        """Upload (file) or remove (no file) the picture shown behind the window."""
        from ..themes import BG_NAMES, normalize

        async with request.form() as form:
            _check_csrf(str(form.get("csrf", "")), csrf_token)
            item = form.get("file")
            current = normalize(config.raw.get("appearance"))
            folder = _bg_dir()
            if not hasattr(item, "file"):
                for name in BG_NAMES:
                    (folder / name).unlink(missing_ok=True)
                config.raw["appearance"] = normalize({**current, "bg": ""})
                config.save()
                return {"ok": True, **config.raw["appearance"]}
            data = await item.read(25 * 1024 * 1024 + 1)
        if len(data) > 25 * 1024 * 1024:
            return {"ok": False, "message": _gettext("图片太大（上限 25 MB）。")}
        kind = ("jpg" if data[:3] == b"\xff\xd8\xff" else "png" if data[:8] == b"\x89PNG\r\n\x1a\n"
                else "gif" if data[:6] in (b"GIF87a", b"GIF89a") else "webp" if data[8:12] == b"WEBP" else "")
        if not kind:
            return {"ok": False, "message": _gettext("请选择 JPG、PNG、WebP 或 GIF 图片。")}
        folder.mkdir(parents=True, exist_ok=True)
        for name in BG_NAMES:
            (folder / name).unlink(missing_ok=True)
        (folder / f"background.{kind}").write_bytes(data)
        config.raw["appearance"] = normalize({**current, "bg": f"background.{kind}", "bg_v": current["bg_v"] + 1})
        config.save()
        return {"ok": True, **config.raw["appearance"]}

    from .portable_routes import mount_portable
    mount_portable(app, config, registry, render, json_body, _gettext, _reveal, busy, has_background_writes)

    @app.post("/api/backup/create")
    async def api_backup_create(body: dict):
        _check_csrf(str(body.get("csrf", "")), csrf_token)
        try:
            path = await run_in_threadpool(backup_mod.create, config, registry, "manual")
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"备份失败：{exc}"}
        registry.log("info", f"Backup saved: {path.name}")
        return {"ok": True, "name": path.name}

    @app.post("/api/backup/restore")
    async def api_backup_restore(body: dict):
        _check_csrf(str(body.get("csrf", "")), csrf_token)
        running = registry.one("SELECT count(*) AS n FROM jobs WHERE status IN ('queued','running')")["n"]
        if running or has_background_writes():
            return {"ok": False, "message": "还有翻译、解读或批量任务在运行，请等它们完成后再恢复"}
        try:
            # A restore can replace both the library identity and internal paper IDs.
            await run_in_threadpool(mobile.stop)
            if has_background_writes() or registry.one("SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1"):
                return {"ok": False, "message": "还有翻译、解读或批量任务在运行，请等它们完成后再恢复"}
            res = await run_in_threadpool(backup_mod.restore, config, registry, str(body.get("name", "")),
                                          pipeline._lock)
        except (ValueError, OSError) as exc:
            return {"ok": False, "message": str(exc)}
        pipeline.llm._client = None
        report = await run_in_threadpool(backup_mod.check_library, config, registry)
        await run_in_threadpool(pipeline.jobs.recover)
        await run_in_threadpool(_squad_runtime.squad_runner(pipeline).recover)
        return {"ok": True, **res, "report": report}

    @app.post("/api/backup/mirror")
    async def api_backup_mirror(body: dict):
        _check_csrf(str(body.get("csrf", "")), csrf_token)
        chosen = str(body.get("dir") or "").strip()
        if chosen and chosen != backup_mod.settings(config)["mirror_dir"]:  # picked but not saved yet
            config.raw.setdefault("backup", {})["mirror_dir"] = chosen
            config.save()
        try:
            st = await run_in_threadpool(backup_mod.mirror, config, registry)
        except (ValueError, OSError) as exc:
            return {"ok": False, "message": _gettext(str(exc))}
        return {"ok": True, **st}

    @app.get("/api/backup/check")
    async def api_backup_check():
        return {"ok": True, "report": await run_in_threadpool(backup_mod.check_library, config, registry)}

    @app.post("/api/knowledge/move")
    async def api_knowledge_move(request: Request):
        """Move the knowledge folder. ``confirm`` false = only report where it would go."""
        body = await request.json()
        _check_csrf(str(body.get("csrf", "")), csrf_token)
        default = config.data_dir / "knowledge"
        chosen = Path(str(body.get("path") or "").strip()) if not body.get("reset") else default
        current = config.knowledge_dir
        try:
            target = chosen if body.get("reset") else library.resolve_move_target(current, chosen)
            if body.get("reset") and (target.resolve() == current.resolve() or (target.exists() and any(target.iterdir()))):
                raise ValueError("默认位置已经在用，或那里已经有文件")
            for inbox in config.inbox_dirs:
                if target.resolve().is_relative_to(inbox.resolve()):
                    raise ValueError(f"新位置在自动导入文件夹 {inbox} 里面，里面的 PDF 会被反复扫描，请换一个位置")
        except (ValueError, OSError) as exc:
            return {"ok": False, "message": str(exc)}
        n_files = await run_in_threadpool(
            lambda: sum(1 for _ in current.rglob("*") if _.is_file()) if current.exists() else 0)
        if not body.get("confirm"):
            return {"ok": True, "target": str(target), "files": n_files}
        running = registry.one("SELECT count(*) AS n FROM jobs WHERE status IN ('queued','running')")["n"]
        if running or has_background_writes():
            return {"ok": False, "message": "还有翻译、解读或批量任务在运行，请等它们完成后再移动"}

        def run():
            with pipeline._lock:  # no paper is written while the folder moves
                n, how = library.move_knowledge(current, target)
                config.raw["knowledge_dir"] = "" if target.resolve() == default.resolve() else str(target)
                config.save()
                config.ensure_dirs()
            return n, how
        try:
            n, how = await run_in_threadpool(run)
        except OSError as exc:
            registry.log("error", f"moving the knowledge base failed: {exc}")
            return {"ok": False, "message": f"移动失败：{exc}"}
        registry.log("info", f"knowledge base moved to {target} ({n} files, {how})")
        return {"ok": True, "target": str(target), "files": n}

    @app.post("/api/llm/models")
    async def api_models(request: Request):
        body = await request.json()
        eff = _form_llm(body)
        try:
            if eff["provider"] == "antigravity_acp":
                client = _account_client("antigravity_acp", config.data_dir)
                options = await run_in_threadpool(client.model_options, refresh=body.get("refresh") is True)
                return {"ok": True, "models": [o["id"] for o in options], "model_options": options}
            if eff["provider"] == "chatgpt_plan":
                options = await run_in_threadpool(list_chatgpt_model_options, eff)
                return {"ok": True, "models": [o["id"] for o in options], "model_options": options}
            models = await run_in_threadpool(list_models, eff)
            if eff["provider"] == "claude_cli":
                from ..claude_cli import model_option, model_options

                options = model_options()
                if eff["model"] and eff["model"] not in {o["id"] for o in options}:
                    options.append(model_option(eff["model"]))
                return {"ok": True, "models": models, "model_options": options}
            return {"ok": True, "models": models}
        except Exception as exc:  # noqa: BLE001
            if eff["provider"] == "antigravity_acp":
                return {"ok": False, "message": _gettext(str(exc)[:300])}
            return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:300]}"}

    @app.post("/api/llm/test")
    async def api_test(request: Request):
        eff = _form_llm(await request.json())
        result = await run_in_threadpool(check_connection, eff)
        if eff.get("provider") == "antigravity_acp" and not result["ok"]:
            result["message"] = _gettext(result["message"])
        if eff.get("provider") == "claude_cli" and not result["ok"]:
            if result.get("reset_time") and result.get("reset_zone"):
                result["message"] = _gettext("Claude Code 订阅额度已用完，重置时间 {reset}（{zone}）。",
                                             reset=result["reset_time"], zone=result["reset_zone"])
            else:
                result["message"] = _gettext(result["message"])
        return result

    @app.get("/extensions/guide", response_class=HTMLResponse)
    def extensions_guide(request: Request):
        guide = (EXAMPLES / "GUIDE.md").read_text("utf-8")
        return render(request, "extensions_guide.html", guide=md_html(guide), settings_groups=SETTINGS_GROUPS,
                      settings_section="extensions")

    mount_api(app, config, registry, pipeline, background)
    from .evidence_routes import mount_evidence

    mount_evidence(app, config, registry, render, csrf_token, reader_pdf, pipeline.llm)
    from .study_routes import mount_study

    mount_study(app, config, registry, pipeline, render, csrf_token, pdf_file, reader_key, workspace_key, busy)
    from .flow_routes import mount_flow

    mount_flow(app, config, registry, pipeline, render, json_body, background)
    from .tracking_routes import mount_tracking

    mount_tracking(app, config, registry, pipeline, render, csrf_token)
    from .extras_routes import mount_extras

    mount_extras(app, config, registry, pipeline, render, _gettext, _fname, lambda t: _check_csrf(t, csrf_token))
    from .notes_routes import mount_notes
    from .writing_routes import mount_writing

    mount_notes(app, config, registry, render, json_body, md_html, background)
    from .memory_routes import mount_memory
    from .projects_routes import mount_projects

    mount_memory(app, config, registry, pipeline, render, _check_csrf, csrf_token)

    mount_projects(app, config, registry, render, json_body, md_html)
    from .workbench_routes import mount_workbench

    mount_workbench(app, config, registry, pipeline, render, json_body, _reveal, _check_csrf, csrf_token)

    mount_writing(app, config, registry, pipeline, render, json_body, md_html, _gettext, _check_csrf, csrf_token, _flat_tree)
    from .digest_routes import mount_digest

    mount_digest(app, config, registry, pipeline, render, json_body, md_html, _gettext)
    from .squad_routes import mount_squads

    from .meeting_routes import mount_meetings
    mobile.meeting_request = mount_meetings(app, config, registry, pipeline, render, json_body, _gettext, mobile.status, md_html)
    mount_squads(app, config, registry, pipeline, render, json_body, md_html, _gettext, mobile.status)
    from .chat_routes import mount_chat

    mount_chat(app, config, registry, pipeline, md_html, json_body, pdf_file, background, _kb_notes_path, _gettext)
    from .assistant_routes import mount_assistant

    mount_assistant(app, config, registry, pipeline, md_html, json_body, render, _gettext)
    mount_admin(app, config, registry, hooks, csrf_token, templates)
    return app


ATTACH_MAX = 20 * 1024 * 1024
ATTACH_TYPES = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}


def _image_ext(data: bytes) -> str:
    """File type from the bytes themselves, never from the name the browser sent."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return ""


def _highlights(text: str) -> str:
    """Obsidian-style ==highlight== (outside code) becomes <mark>; Python-Markdown has no syntax for it."""
    parts = re.split(r"(```.*?```|`[^`\n]*`)", text, flags=re.S)
    return "".join(p if i % 2 else re.sub(r"==(?=\S)([^=\n]*?\S)==", r"<mark>\1</mark>", p) for i, p in enumerate(parts))


def _clean_markdown_html(html: str) -> str:
    # Documents, model output and prompt plugins all share the local UI origin.
    # Inline colour from the note editor survives as span/mark style, limited to colour properties.
    return nh3.clean(html, tags={"p", "br", "hr", "strong", "b", "em", "i", "u", "s", "del", "blockquote", "code", "pre",
                                 "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "a", "sup", "sub", "mark", "span",
                                 "table", "thead", "tbody", "tr", "td", "th", "dl", "dt", "dd", "abbr", "img"},
                     attributes={"a": {"href", "title", "class"}, "img": {"src", "alt", "title"},
                                 "span": {"style"}, "mark": {"style"},
                                 "td": {"colspan", "rowspan"}, "th": {"colspan", "rowspan"}},
                     filter_style_properties={"color", "background-color"},
                     url_schemes={"http", "https", "mailto"}, link_rel=None)


def _account_client(provider: str, data_dir: Path):
    if provider == "chatgpt_plan":
        from ..chatgpt_auth import get_auth

        return get_auth(data_dir)
    if provider == "antigravity_acp":
        from ..antigravity_cli import get_cli

        return get_cli(data_dir)
    from ..claude_cli import get_cli

    return get_cli(data_dir)


def _flat_tree(tree: list[dict]) -> list[dict]:
    out = []
    for node in tree:
        out.append(node)
        out += _flat_tree(node["children"])
    return out


def _reveal(path: Path) -> None:
    import subprocess
    import sys

    if sys.platform == "darwin":
        subprocess.Popen(["/usr/bin/open", "-R", str(path)])
    elif os.name == "nt":
        subprocess.Popen(["explorer", "/select,", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent)])


def _tracking_badge(registry: Registry) -> int:
    from ..tracking import badge

    try:
        return badge(registry)
    except Exception:  # noqa: BLE001 - the sidebar must render even if tracking tables are broken
        return 0


def _model_review_pending(registry: Registry) -> int:
    from ..squad import evaluate

    try:
        return evaluate.pending_count(registry)
    except Exception:  # noqa: BLE001 - the sidebar must render
        return 0


def _review_count(registry: Registry, threshold: int = 3) -> int:
    row = registry.one(
        "SELECT (SELECT count(*) FROM papers WHERE status='doi_unverified') + "
        "(SELECT count(*) FROM papers WHERE status='done' AND needs_review=1) AS n")
    ready = sum(1 for r in registry.pending_fields("open") if r["n_papers"] >= threshold)
    from ..updates import pending_count

    from ..gaps import new_count

    from ..versions import open_count

    from ..squad.store import pending_count as squad_pending
    from ..translation_audit import flagged_count

    return (int(row["n"]) if row else 0) + ready + pending_count(registry) + new_count(registry) + open_count(registry) \
        + squad_pending(registry) + flagged_count(registry) + _model_review_pending(registry)


def _safe(fn):
    """Background jobs log their own errors; swallow so the thread ends quietly."""
    def run(*args):
        try:
            fn(*args)
        except Exception:  # noqa: BLE001
            pass
    return run


def _q(s: str) -> str:
    from urllib.parse import quote

    return quote(s[:500])


_WIKILINK = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")


def _wikilinks(text: str, registry: Registry) -> str:
    """Turn Obsidian-style [[fields/x|Label]] / [[papers/y|Label]] into web links."""

    def repl(m: re.Match) -> str:
        target, label = m.group(1).strip(), (m.group(2) or m.group(1)).strip()
        if target.startswith("fields/"):
            return f"[{label}](/field/{target.split('/', 1)[1]})"
        if target.startswith("concepts/"):
            return f"[{label}](/concept/{target.split('/', 1)[1]})"
        if target.startswith("projects/") and target.split("/", 1)[1].isdigit():
            return f"[{label}](/project/{target.split('/', 1)[1]})"
        if target.startswith("questions/") and target.split("/", 1)[1].isdigit():
            return f"[{label}](/evidence?question={target.split('/', 1)[1]})"
        if target.startswith("handbooks/"):
            return f"[{label}](/handbook/{target.split('/', 1)[1]})"
        if target.startswith("papers/"):
            row = registry.one("SELECT id FROM papers WHERE kb_path=?", (target + ".md",))
            if row:
                return f"[{label}](/paper/{row['id']})"
        return label

    return _WIKILINK.sub(repl, text)


def _check_csrf(given: str, expected: str) -> None:
    if not secrets.compare_digest(given or "", expected):
        raise HTTPException(403, "Invalid form token; reload the page")


def _csv(s: str) -> list[str]:
    return [x.strip() for x in s.split(",") if x.strip()]


def _split_front(text: str) -> tuple[dict, str]:
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.DOTALL)
    if not m:
        return {}, text
    try:
        return yaml.safe_load(m.group(1)) or {}, m.group(2)
    except yaml.YAMLError:
        return {}, text
