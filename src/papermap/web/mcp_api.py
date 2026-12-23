"""Read-only MCP tools for a running PaperMap library, served over loopback HTTP."""

import json
import sqlite3
from contextlib import asynccontextmanager, closing, contextmanager
from functools import partial, wraps
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

import anyio
from fastapi import HTTPException, Request
from pydantic import Field

from .. import evidence, notecards, query, search
from ..registry import Registry
from .plugin_api import LocalToken, MAX_ID, PAPER_FIELDS, check_local_request

if TYPE_CHECKING:
    from mcp.server.fastmcp import Context, FastMCP

_tokens = LocalToken("mcp_read_credentials", "pm_read_")
rotate_token = _tokens.rotate
revoke_token = _tokens.revoke
token_enabled = _tokens.enabled

PageSize = Annotated[int, Field(ge=1, le=50)]
After = Annotated[int, Field(ge=0, le=MAX_ID)]
Identifier = Annotated[int, Field(ge=1, le=MAX_ID)]
Query = Annotated[str, Field(min_length=1, max_length=256)]
Stance = Literal["all", "supports", "opposes", "pending"]
Scope = Annotated[str, Field(max_length=200, description="'' whole library; star; f:<field slug>; c:<group id>; "
                                                         "u:<purpose tag>; p:<project id> (see list_scopes)")]
PaperIds = Annotated[list[Identifier], Field(max_length=200)]


def _base(ctx: "Context") -> str:
    # The transport accepts only a loopback host and peer. Never put the bearer
    # token or other request headers in a link returned to a model.
    return str(ctx.request_context.request.base_url).rstrip("/")


class _LibraryReader(sqlite3.Connection):
    """Read operations used by search and research question comparisons."""

    def one(self, sql, params=()):
        return self.execute(sql, params).fetchone()

    def query(self, sql, params=()):
        return self.execute(sql, params).fetchall()

    def query_mapped(self, sql, params, transform):
        with closing(self.execute(sql, params)) as cursor:
            return [transform(row) for row in cursor]

    def ranking_reader(self):
        from ..ranking import Reader

        return Reader(self)


def _server(db_path: Path, knowledge_dir: Path | None = None) -> "FastMCP":
    # The SDK reads the concrete annotations of the registered functions below.
    from mcp.server.fastmcp import Context, FastMCP
    from mcp.server.fastmcp.exceptions import ToolError
    from mcp.types import ToolAnnotations

    uri = db_path.resolve().as_uri() + "?mode=ro"
    workers = anyio.CapacityLimiter(4)

    @contextmanager
    def open_library():
        # Each call gets its own read-only connection and consistent snapshot.
        with closing(sqlite3.connect(uri, uri=True, factory=_LibraryReader)) as reader:
            reader.row_factory = sqlite3.Row
            reader.execute("PRAGMA query_only=ON")
            reader.execute("BEGIN")
            yield reader

    server = FastMCP("PaperMap", stateless_http=True, json_response=True,
                     instructions="Read the user's local research library. Cite evidence by its quote and reader URL. "
                                  "Card summaries and search snippets are context, not verified quotations.")
    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

    def read_tool(fn):
        @wraps(fn)
        async def run(*args, **kwargs):
            try:
                return await anyio.to_thread.run_sync(partial(fn, *args, **kwargs), limiter=workers)
            except ToolError:
                raise
            except Exception:
                # Database/OS diagnostics may contain private paths or data.
                raise ToolError("Library data could not be read") from None

        return server.tool(annotations=read_only)(run)

    @read_tool
    def search_library(query: Query, ctx: Context, offset: After = 0, limit: PageSize = 15) -> dict[str, Any]:
        """Search indexed PDF pages, cards, notes and translations. Pages are one-based; follow next_offset.
        The first page also lists matching jots: the user's own library-wide notes (ideas, not evidence)."""
        with open_library() as registry:
            hits = search.search(registry, query, limit=limit + 1, offset=offset, visible_only=True, include_body=False)
            base = _base(ctx)
            page_hits = hits[:limit]
            paper_ids = sorted({hit["paper_id"] for hit in page_hits})
            papers = {}
            if paper_ids:
                placeholders = ",".join("?" for _ in paper_ids)
                rows = registry.query(f"SELECT id,title,doi FROM papers WHERE id IN ({placeholders}) "
                                      "AND status != 'ignored'", tuple(paper_ids))
                papers = {row["id"]: row for row in rows}
            items = []
            for hit in page_hits:
                pid = hit["paper_id"]
                if pid not in papers:
                    continue
                page = hit["page"] + 1 if hit["page"] is not None else None
                path = f"/reader/{pid}?page={page}" if page else f"/paper/{pid}"
                items.append({"paper_id": pid, "title": papers[pid]["title"], "doi": papers[pid]["doi"],
                              "kind": hit["kind"], "page": page, "snippet": hit["snippet"], "url": base + path})
            out = {"items": items, "next_offset": offset + limit if len(hits) > limit else None}
            jots = notecards.search_jots(knowledge_dir, search.query_terms(query), include_drafts=False, limit=5) \
                if knowledge_dir is not None and offset == 0 else []
            if jots:  # only when something matched, so the result shape stays the same otherwise
                out["jots"] = [{"id": j["id"], "created": j["created"], "snippet": j["snippet"],
                                "url": f"{base}/notes#jot-{j['id']}"} for j in jots]
            return out

    @read_tool
    def get_paper_card(paper_id: Identifier, ctx: Context) -> dict[str, Any]:
        """Read a paper's current card. edited_markdown takes precedence over the original generated_card."""
        with open_library() as registry:
            row = registry.one("SELECT " + ",".join(PAPER_FIELDS) + ",card_json,card_override "
                               "FROM papers WHERE id=? AND status!='ignored'", (paper_id,))
            if row is None:
                raise ToolError("Paper not found")
            edited = row["card_override"]
            generated = json.loads(row["card_json"]) if row["card_json"] else None
            source = "edited_markdown" if edited else ("generated_card" if generated is not None else None)
            return {"paper": {k: row[k] for k in PAPER_FIELDS}, "url": f"{_base(ctx)}/paper/{paper_id}",
                    "current_card_source": source, "edited_markdown": edited, "generated_card": generated}

    @read_tool
    def list_research_questions(ctx: Context, title_contains: Annotated[str, Field(max_length=256)] = "",
                                after: After = 0, limit: PageSize = 25) -> dict[str, Any]:
        """Find confirmed research questions by title. Pass next_cursor as after to get another page."""
        with open_library() as registry:
            rows = registry.query("SELECT id,title FROM evidence_questions WHERE status='active' AND id>? "
                                  "AND instr(lower(title), lower(?))>0 ORDER BY id LIMIT ?",
                                  (after, title_contains.strip(), limit + 1))
            base = _base(ctx)
            items = [{"id": row["id"], "title": row["title"], "url": f"{base}/evidence?question={row['id']}"}
                     for row in rows[:limit]]
            return {"items": items, "next_cursor": items[-1]["id"] if len(rows) > limit else None}

    @read_tool
    def get_question_evidence(question_id: Identifier, ctx: Context, stance: Stance = "all",
                              after: After = 0, limit: PageSize = 15) -> dict[str, Any]:
        """Read saved source excerpts and the user's judgment. Filter for opposes to find counterevidence.
        Each excerpt has a one-based PDF page and a revision-aware URL. A region has a figure label and
        preview_url rather than a quotation; its note is the user's interpretation. Card context is unverified.
        Pass next_cursor as after for the next batch of excerpts."""
        with open_library() as registry:
            data = evidence.question_comparison(registry, question_id)
            if data is None:
                raise ToolError("Research question not found")
            candidate = [(entry, paper) for paper in data["papers"] for entry in paper["evidence"]
                         if entry["id"] > after and (stance == "all" or entry["stance"] == stance)]
            candidate.sort(key=lambda pair: pair[0]["id"])
            base = _base(ctx)
            groups = {}
            for entry, paper in candidate[:limit]:
                pid = paper["paper_id"]
                if pid not in groups:
                    groups[pid] = {k: paper[k] for k in ("paper_id", "title", "doi", "first_author", "year", "card_context")}
                    groups[pid]["evidence"] = []
                item = {**entry, "url": base + entry["url"]}
                if entry["source"] == "region":
                    item["preview_url"] = f"{base}/api/evidence/entries/{entry['id']}/preview.png"
                groups[pid]["evidence"].append(item)
            return {"id": data["id"], "title": data["title"], "judgment": data["judgment"], "gaps": data["gaps"],
                    "url": f"{base}/evidence?question={question_id}", "papers": list(groups.values()),
                    "next_cursor": candidate[limit-1][0]["id"] if len(candidate) > limit else None}

    @contextmanager
    def open_query():
        # Same read-only guarantees, with the Registry helpers the shared query module uses.
        with query.open_library(db_path) as reg:
            yield reg

    def run_query(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except query.NotFound as exc:
            raise ToolError(str(exc)) from None
        except ValueError as exc:
            raise ToolError(str(exc)) from None

    def need_knowledge():
        if knowledge_dir is None:
            raise ToolError("The knowledge folder is not available")
        return knowledge_dir

    @read_tool
    def list_scopes() -> dict[str, Any]:
        """Fields, groups, purpose tags and research projects, each with the scope string that limits
        list_papers, search_in_scope, compare_papers, data_resources and export_citations to those papers."""
        with open_query() as reg:
            return query.scopes(reg)

    @read_tool
    def list_papers(ctx: Context, scope: Scope = "", contains: Annotated[str, Field(max_length=256)] = "",
                    offset: After = 0, limit: PageSize = 40) -> dict[str, Any]:
        """Library papers, newest first, with their one-sentence conclusion. Filter by scope and by words in
        title, first author, journal or DOI. Follow next_offset for more."""
        with open_query() as reg:
            return run_query(query.papers, reg, _base(ctx), scope, contains, limit, offset)

    @read_tool
    def search_in_scope(query_text: Query, scope: Scope, ctx: Context, offset: After = 0,
                        limit: PageSize = 15) -> dict[str, Any]:
        """Like search_library, but only inside one scope (a project, group, field, purpose tag or starred)."""
        with open_query() as reg:
            return run_query(query.search, reg, _base(ctx), knowledge_dir, query_text, scope, limit, offset)

    @read_tool
    def read_pages(paper_id: Identifier, ctx: Context, start: Annotated[int, Field(ge=1, le=5000)] = 1,
                   end: Annotated[int | None, Field(ge=1, le=5000)] = None) -> dict[str, Any]:
        """The PDF text of a paper with one-based page numbers and a reader link per page, about 24 000
        characters per call; continue from next_start. Use it to quote the exact sentence and page."""
        kd = need_knowledge()
        with open_query() as reg:
            return run_query(query.pages, reg, _base(ctx), kd, paper_id, start, end)

    @read_tool
    def compare_papers(ctx: Context, paper_ids: PaperIds | None = None, scope: Scope = "") -> dict[str, Any]:
        """A comparison table built from the papers' cards (question, species/tissue, sample size, platforms,
        cohorts, methods, tools, findings, limitations, generated data). Card content is unverified context;
        check claims against read_pages before relying on them. Give paper_ids or a scope."""
        with open_query() as reg:
            return run_query(query.compare, reg, _base(ctx), paper_ids, scope)

    @read_tool
    def data_resources(ctx: Context, scope: Scope = "", kind: Annotated[str, Field(max_length=40)] = "",
                       contains: Annotated[str, Field(max_length=256)] = "") -> dict[str, Any]:
        """Data accessions (GEO, SRA, EGA, ArrayExpress, PRIDE …) and code repositories found in the papers'
        full text, with the sentence and one-based page where they appear."""
        with open_query() as reg:
            return run_query(query.resources, reg, _base(ctx), scope, kind, contains)

    @read_tool
    def export_citations(paper_ids: PaperIds | None = None, scope: Scope = "",
                         format: Literal["bibtex", "ris"] = "bibtex") -> dict[str, Any]:
        """BibTeX or RIS for the given papers or scope, from Crossref metadata."""
        with open_query() as reg:
            return {"format": format, "text": run_query(query.cite, reg, paper_ids, scope, format)}

    return server


@asynccontextmanager
async def lifespan(registry: Registry, knowledge_dir: Path | None = None):
    """Only start the SDK after an authenticated request, once per ASGI lifespan."""
    transport = None
    lock = anyio.Lock()
    stop = anyio.Event()

    async def serve(*, task_status):
        server = await anyio.to_thread.run_sync(_server, registry.db_path, knowledge_dir)
        app = server.streamable_http_app()
        # Enter and leave the SDK's cancellation scopes in the same task.
        async with server.session_manager.run():
            task_status.started(app)
            await stop.wait()

    async def lazy(scope, receive, send):
        nonlocal transport
        if transport is None:
            async with lock:
                if transport is None:
                    transport = await group.start(serve)
        await transport(scope, receive, send)

    async with anyio.create_task_group() as group:
        try:
            yield lazy
        finally:
            stop.set()


class ReadOnlyEndpoint:
    """Authenticate each HTTP request, including requests after token rotation."""

    def __init__(self, registry: Registry):
        self.registry = registry

    async def __call__(self, scope, receive, send):
        request = Request(scope)
        check_local_request(request)
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if (scheme.lower() != "bearer" or not token
                or not await anyio.to_thread.run_sync(_tokens.matches, self.registry, token)):
            raise HTTPException(401, "invalid_mcp_token", headers={"WWW-Authenticate": 'Bearer realm="PaperMap MCP"'})
        await request.state.papermap_mcp(scope, receive, send)
