"""AI screening lenses (AI 筛选视角) for the new-literature page.

A lens describes what the researcher is working on: either one research project (its goal, research
questions with their current judgment, open evidence gaps and a few of its papers) or a description
plus keywords. The model reads only titles and abstracts of candidates, 30 per call, and gives each a
0-10 score for this lens, one sentence why and, for a project, which research question it touches.
The researcher's recent decisions on the page (taken in / not interested) go along as examples.

A score only sorts and filters the page. Nothing is decided by it: no candidate is dismissed, and the
free score (citations, authors, gaps, fields) stays as it was. Each candidate is scored once per lens;
editing a lens changes its signature, and older scores are shown as out of date until scored again.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import sqlite3
import threading

from . import i18n
from .i18n import L
from .registry import Registry, now_iso

log = logging.getLogger(__name__)

PROMPT_VERSION = "screen_v2"
BATCH = 30
SHORTLIST_SIZE = 5
SHORTLIST_MIN = 6
ACTIVE = ("new", "later")  # candidates waiting for a decision
TOKENS_PER_CALL = (12000, 1600)  # first estimate, before there are calls to average

SCHEMA = """
CREATE TABLE IF NOT EXISTS track_lenses (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,                 -- project / custom
    project_id INTEGER,
    description TEXT NOT NULL DEFAULT '',
    keywords TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_screen_lens (
    paper_id INTEGER PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
    lens_id INTEGER REFERENCES track_lenses(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS track_lens_scores (
    lens_id INTEGER NOT NULL,
    candidate_id INTEGER NOT NULL,
    score REAL NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    matched TEXT NOT NULL DEFAULT '',
    sig TEXT NOT NULL,
    scored_at TEXT NOT NULL,
    PRIMARY KEY (lens_id, candidate_id)
);
CREATE INDEX IF NOT EXISTS track_lens_scores_signature ON track_lens_scores(lens_id, sig);
CREATE INDEX IF NOT EXISTS track_lens_scores_cand ON track_lens_scores(candidate_id);
CREATE INDEX IF NOT EXISTS track_lens_top ON track_lens_scores(lens_id, sig, score DESC, candidate_id)
    WHERE score BETWEEN 6 AND 10 AND trim(reason)<>'';
"""


def ensure_schema(registry: Registry) -> None:
    from . import tracking

    tracking.ensure_schema(registry)
    with registry._lock, registry.conn:  # noqa: SLF001
        registry.conn.executescript(SCHEMA)


def settings(config) -> dict:
    s = (config.raw.get("tracking") or {}).get("screen") or {}
    return {"enabled": bool(s.get("enabled", False)), "auto": s.get("auto", True) is not False,
            "model": str(s.get("model") or "main")}


def save_settings(config, body: dict) -> dict:
    from . import chat

    model = str(body.get("model") or "main")
    if model != "main" and model not in {c["key"] for c in chat.model_choices(config)}:
        raise ValueError("请选择已经设置好的模型。")
    clean = {"enabled": bool(body.get("enabled")), "auto": bool(body.get("auto", True)), "model": model}
    t = dict(config.raw.get("tracking") or {})
    t["screen"] = clean
    config.raw["tracking"] = t
    config.save()
    return clean


# ------------------------------------------------------------------ lenses
def lenses(registry: Registry, config=None, *, with_pending=True) -> list[dict]:
    ensure_schema(registry)
    from . import projects

    out = []
    active = ",".join("?" * len(ACTIVE))
    for r in registry.query("SELECT * FROM track_lenses ORDER BY id"):
        d = dict(r)
        if d["kind"] == "project":
            p = projects.get(registry, d["project_id"]) if d["project_id"] else None
            d["source"] = p["name"] if p else ""
            d["broken"] = p is None
        else:
            d["source"], d["broken"] = "", False
        d["sig"] = signature(registry, d, config)
        if not with_pending:
            out.append(d)
            continue
        d["pending"] = registry.one(
            f"SELECT (SELECT count(*) FROM track_candidates WHERE status IN ({active})) - "
            f"(SELECT count(*) FROM track_lens_scores s JOIN track_candidates c ON c.id=s.candidate_id "
            f"WHERE s.lens_id=? AND s.sig=? AND c.status IN ({active})) AS n",
            (*ACTIVE, d["id"], d["sig"], *ACTIVE))["n"]
        out.append(d)
    return out


def get(registry: Registry, lens_id: int) -> dict | None:
    ensure_schema(registry)
    r = registry.one("SELECT * FROM track_lenses WHERE id=?", (lens_id,))
    return dict(r) if r else None


def save_lens(registry: Registry, body: dict, lens_id: int | None = None) -> int:
    from . import projects

    ensure_schema(registry)
    kind = body.get("kind")
    if kind not in ("project", "custom"):
        raise ValueError("请选择视角的来源：研究项目或自己描述。")
    name = " ".join(str(body.get("name") or "").split())[:80]
    project_id = None
    desc = str(body.get("description") or "").strip()[:3000]
    keywords = " ".join(str(body.get("keywords") or "").split())[:500]
    if kind == "project":
        try:
            project_id = int(body.get("project_id"))
        except (TypeError, ValueError):
            project_id = None
        p = projects.get(registry, project_id) if project_id else None
        if p is None:
            raise ValueError("请选择一个研究项目。")
        name = name or p["name"]
    elif not desc and not keywords:
        raise ValueError("请写几句课题描述或一些关键词。")
    if not name:
        raise ValueError("请给这个视角起个名字。")
    now = now_iso()
    if lens_id is None:
        return int(registry.execute(
            "INSERT INTO track_lenses(name, kind, project_id, description, keywords, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?)", (name, kind, project_id, desc, keywords, now, now)).lastrowid)
    if get(registry, lens_id) is None:
        raise ValueError("这个视角不存在。")
    registry.execute("UPDATE track_lenses SET name=?, kind=?, project_id=?, description=?, keywords=?, updated_at=? "
                     "WHERE id=?", (name, kind, project_id, desc, keywords, now, lens_id))
    return lens_id


def delete_lens(registry: Registry, lens_id: int) -> None:
    ensure_schema(registry)
    with registry._lock, registry.conn:  # noqa: SLF001
        registry.conn.execute("DELETE FROM track_lens_scores WHERE lens_id=?", (lens_id,))
        registry.conn.execute("DELETE FROM track_lenses WHERE id=?", (lens_id,))


# ------------------------------------------------------------------ what the model is told
def profile(registry: Registry, lens: dict) -> tuple[str, dict[str, str]]:
    """The lens as text, and the research questions it lists (``{"Q3": title}``)."""
    from . import projects

    qmap: dict[str, str] = {}
    if lens["kind"] != "project":
        parts = [f"TOPIC: {lens['name']}"]
        if lens["description"]:
            parts.append("WHAT THE RESEARCHER WORKS ON:\n" + lens["description"])
        if lens["keywords"]:
            parts.append("KEYWORDS: " + lens["keywords"])
        return "\n".join(parts), qmap
    p = projects.get(registry, lens["project_id"]) if lens["project_id"] else None
    if p is None:
        return f"TOPIC: {lens['name']}", qmap
    parts = [f"RESEARCH PROJECT: {p['name']}"]
    if p["goal"]:
        parts.append("GOAL / HYPOTHESIS: " + p["goal"])
    qids = [int(x) for x in projects.links(registry, p["id"])["question"] if str(x).isdigit()]
    if qids:
        qs = registry.query(f"SELECT id, title, judgment FROM evidence_questions WHERE id IN ({','.join('?' * len(qids))}) "
                            "AND status='active'", tuple(qids))
        lines = []
        for q in qs:
            qmap[f"Q{q['id']}"] = q["title"]
            lines.append(f"[Q{q['id']}] {q['title']}" + (f" — current judgment: {q['judgment'][:300]}" if q["judgment"] else ""))
        if lines:
            parts.append("RESEARCH QUESTIONS:\n" + "\n".join(lines))
            try:
                gaps = registry.query(f"SELECT question_id, text FROM question_gaps WHERE status='open' AND question_id IN "
                                      f"({','.join('?' * len(qids))}) LIMIT 15", tuple(qids))
            except sqlite3.OperationalError:  # no gaps table yet
                gaps = []
            if gaps:
                parts.append("OPEN EVIDENCE GAPS:\n" + "\n".join(f"- (Q{g['question_id']}) {g['text']}" for g in gaps))
    if lens["keywords"]:
        parts.append("KEYWORDS: " + lens["keywords"])
    if lens["description"]:
        parts.append("NOTE FROM THE RESEARCHER: " + lens["description"])
    pids = projects.paper_ids(registry, p["id"])[:400]
    if pids:
        rows = registry.query(f"SELECT title, abstract FROM papers WHERE id IN ({','.join('?' * len(pids))}) "
                              "AND status='done' ORDER BY starred DESC, id DESC LIMIT 8", tuple(pids))
        if rows:
            parts.append("PAPERS ALREADY IN THIS PROJECT (examples of what belongs):\n" + "\n".join(
                f"- {r['title']}" + (f": {(r['abstract'] or '')[:220]}" if r["abstract"] else "") for r in rows))
    return "\n\n".join(parts), qmap


def signature(registry: Registry, lens: dict, config=None) -> str:
    text, _ = profile(registry, lens)
    language = i18n.content_language(config) if config is not None else "zh"
    sig = hashlib.sha1((PROMPT_VERSION + "\n" + language + "\n" + text).encode()).hexdigest()[:16]
    # The original signature covered the topic but omitted the output language.
    # Preserve its Chinese feedback when the topic still matches the active one.
    if config is not None and language == "zh":
        old = hashlib.sha1(("screen_v1\n" + text).encode()).hexdigest()[:16]
        match = "lens_id=? AND sig=? AND score BETWEEN 0 AND 10 AND reason GLOB '*[㐀-鿿]*'"
        if registry.one("SELECT 1 FROM track_lens_scores WHERE " + match + " LIMIT 1", (lens["id"], old)):
            registry.execute("UPDATE track_lens_scores SET sig=? WHERE " + match, (sig, lens["id"], old))
    return sig


def examples(registry: Registry) -> str:
    """The researcher's recent decisions on the page, as examples of their taste."""
    yes = registry.query("SELECT title FROM track_candidates WHERE status='imported' AND decided_at IS NOT NULL "
                         "ORDER BY decided_at DESC LIMIT 12")
    no = registry.query("SELECT title FROM track_candidates WHERE status='dismissed' AND decided_at IS NOT NULL "
                        "ORDER BY decided_at DESC LIMIT 12")
    parts = []
    if yes:
        parts.append("RECENTLY TAKEN IN BY THE RESEARCHER:\n" + "\n".join(f"- {r['title']}" for r in yes))
    if no:
        parts.append("RECENTLY MARKED NOT INTERESTING:\n" + "\n".join(f"- {r['title']}" for r in no))
    return "\n\n".join(parts)


SYSTEM = (
    "You help a biomedical researcher screen new papers for ONE topic they work on (the LENS below). Read each "
    "candidate's title and abstract and rate 0-10 how worth reading it is for this lens: 10 = it directly "
    "addresses a research question or gap of the lens; 6-8 = clearly relevant method, population or mechanism; "
    "3-5 = related background; 0-2 = unrelated. Judge relevance to the lens only: do not reward novelty, journal "
    "prestige or general importance by themselves, and do not invent content that is not in the abstract. The "
    "researcher's recent decisions are examples of their taste, not rules. Return JSON {\"ranks\": [{\"id\": \"C12\", "
    "\"score\": 7, \"reason\": \"one short sentence\", \"question\": \"Q3\"}]} with every candidate; \"question\" is the "
    "research question it touches (an id from the lens) or \"\". Write the reason in {lang}."
)


def _eff(pipeline):
    from . import chat

    key = settings(pipeline.config)["model"]
    if key == "main":
        return None
    try:
        return chat.resolve(pipeline.config, key)
    except ValueError:
        return None  # the chosen model is gone: the main model screens


def pending_ids(registry: Registry, lens: dict, limit: int | None = None, *, statuses=ACTIVE, newest=False) -> list[int]:
    """Candidates waiting for a decision that have no current score under this lens (best free score first)."""
    sig = lens.get("sig") or signature(registry, lens)
    rows = registry.query(
        f"SELECT c.id FROM track_candidates c LEFT JOIN track_lens_scores s ON s.candidate_id=c.id AND s.lens_id=? "
        f"AND s.sig=? WHERE c.status IN ({','.join('?' * len(statuses))}) AND s.candidate_id IS NULL "
        "ORDER BY " + ("c.created_at DESC, c.id DESC" if newest else "c.score DESC, c.created_at DESC, c.id DESC") + (" LIMIT ?" if limit else ""),
        (lens["id"], sig, *statuses, *([limit] if limit else [])))
    return [r["id"] for r in rows]


def estimate(pipeline, n: int) -> dict:
    from .llm import compute_cost

    din, dout = TOKENS_PER_CALL
    row = pipeline.registry.one("SELECT count(*) AS c, avg(prompt_tokens) AS i, avg(completion_tokens) AS o "
                                "FROM llm_calls WHERE purpose='tracking_screen' AND ok=1")
    if row and row["c"] >= 3:
        din, dout = int(row["i"]), int(row["o"])
    eff = _eff(pipeline) or pipeline.config.effective_llm()
    calls = -(-n // BATCH) if n else 0
    subscription = eff.get("billing") == "subscription"
    per = 0.0 if subscription else compute_cost(dict(eff, peak_schedule="none"), din, dout)
    return {"candidates": n, "calls": calls, "cost": per * calls, "subscription": subscription,
            "model": eff.get("model") or "", "budget": float(pipeline.config.llm.get("monthly_budget_usd") or 0),
            "spent": pipeline.registry.month_cost()}


def score(pipeline, lens_id: int, ids: list[int], should_stop=lambda: False, progress=lambda n: None) -> int:
    """Score candidates under one lens, BATCH per call. Raises BudgetExceeded / LLM errors to the caller."""
    from . import i18n

    registry = pipeline.registry
    lens = get(registry, lens_id)
    if lens is None:
        raise ValueError("这个视角不存在。")
    text, qmap = profile(registry, lens)
    sig = signature(registry, lens, pipeline.config)
    language = i18n.content_language(pipeline.config)
    ex = examples(registry)
    system = SYSTEM.replace("{lang}", i18n.prose_language(pipeline.config))
    eff = _eff(pipeline)
    done = 0
    for i in range(0, len(ids), BATCH):
        if should_stop():
            break
        chunk = registry.query(
            f"SELECT id, title, abstract, journal, year FROM track_candidates WHERE id IN ({','.join('?' * len(ids[i:i + BATCH]))})",
            tuple(ids[i:i + BATCH]))
        if not chunk:
            continue
        refs = {f"C{r['id']}": r["id"] for r in chunk}
        items = "\n\n".join(f"[C{r['id']}] {r['title']} ({r['journal'] or ''} {r['year'] or ''})\n"
                            f"{(r['abstract'] or '(no abstract)')[:900]}" for r in chunk)

        def validate(data, refs=refs):
            rows = data.get("ranks") if isinstance(data, dict) else None
            if not isinstance(rows, list) or len(rows) != len(refs):
                return ["Return exactly one ranked entry for every supplied candidate id."]
            seen = set()
            for row in rows:
                if not isinstance(row, dict):
                    return ["Each rank must be an object."]
                cid, value, reason = row.get("id"), row.get("score"), row.get("reason")
                if (not isinstance(cid, str) or cid not in refs or cid in seen or type(value) not in (int,float)
                        or not math.isfinite(value) or not 0 <= value <= 10 or not isinstance(reason,str) or not reason.strip()):
                    return ["Each candidate needs its own id, a 0-10 score and a reason."]
                if language in ("zh","zh-TW","bilingual") and not re.search(r"[\u3400-\u9fff]",reason):
                    return ["Write each scoring explanation in the requested Chinese language, retaining technical names."]
                seen.add(cid)
            return []

        user = "LENS:\n" + text + ("\n\n" + ex if ex else "") + "\n\nCANDIDATES:\n" + items
        kwargs = {"eff": eff} if eff else {}
        res = pipeline.llm.chat_json(system, user, validate, purpose="tracking_screen", max_tokens=4000, **kwargs)
        now = now_iso()
        with registry._lock, registry.conn:  # noqa: SLF001
            for x in res.data["ranks"]:
                q = str(x.get("question") or "").strip()
                registry.conn.execute(
                    "INSERT OR REPLACE INTO track_lens_scores(lens_id, candidate_id, score, reason, matched, sig, scored_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (lens_id, refs[x["id"]], max(0.0, min(10.0, float(x["score"]))), str(x.get("reason") or "")[:300],
                     qmap.get(q, "")[:200], sig, now))
        done += len(res.data["ranks"])
        progress(done)
    return done


# ------------------------------------------------------------------ background runs
_runs: dict[int, dict] = {}
_runs_lock = threading.Condition()


def status(lens_id: int) -> dict:
    with _runs_lock:
        return dict(_runs.get(lens_id) or {"running": False})


def start(pipeline, lens_id: int, n: int, *, statuses=ACTIVE, newest=False, discovered=None, wait=False) -> dict:
    lens = get(pipeline.registry, lens_id)
    if lens is None:
        raise ValueError("这个视角不存在。")
    if not pipeline.config.model_ready():
        raise ValueError("还没有设置模型，无法打分。")
    lens["sig"] = signature(pipeline.registry, lens, pipeline.config)
    with _runs_lock:
        if wait:
            _runs_lock.wait_for(lambda: not (_runs.get(lens_id) or {}).get("running"))
            prefs = settings(pipeline.config)
            if not (prefs["enabled"] and prefs["auto"]):
                return {"ok": True, "done": 0, "total": 0}
        if (_runs.get(lens_id) or {}).get("running"):
            return {"ok": True, "already": True}
        ids = pending_ids(pipeline.registry, lens, n if n > 0 else None, statuses=statuses, newest=newest)
        if discovered is not None:
            ids = [cid for cid in ids if cid in discovered]
        st = _runs[lens_id] = {"running": True, "done": 0, "total": len(ids), "error": "", "stop": False}

    def work() -> None:
        task = pipeline.registry.activity.start("screen", f"/tracking?lens={lens_id}")

        def update(k):
            st["done"] = k
            task.progress(k, len(ids))

        try:
            update(0)
            score(pipeline, lens_id, ids, should_stop=lambda: st["stop"] or not settings(pipeline.config)["enabled"],
                  progress=update)
        except Exception as exc:  # noqa: BLE001 - shown on the page
            st["error"] = str(exc)[:300]
            pipeline.registry.log("warning", f"AI screening stopped: {exc}")
        finally:
            task.finish("error" if st["error"] else "stopped" if st["done"] < st["total"] else "done")
            with _runs_lock:
                st["running"] = False
                _runs_lock.notify_all()

    if wait:
        work()
        if st["error"]:
            raise ValueError(st["error"])
        return {"ok": True, "done": st["done"], "total": len(ids)}
    if ids:
        threading.Thread(target=work, daemon=True, name=f"screen-{lens_id}").start()
    else:
        with _runs_lock:
            st["running"] = False
            _runs_lock.notify_all()
    return {"ok": True, "total": len(ids)}


def stop(lens_id: int) -> None:
    with _runs_lock:
        if lens_id in _runs:
            _runs[lens_id]["stop"] = True


def start_round(pipeline, lens_id=None):
    """Kick off one fresh batch per selected topic, without pulling the historical backlog."""
    if not pipeline.config.model_ready():
        return
    for lens in lenses(pipeline.registry, pipeline.config):
        if not lens["broken"] and (not lens_id or lens_id == lens["id"]):
            start(pipeline, lens["id"], BATCH, statuses=("new",), newest=True)


def apply_settings(pipeline, body):
    before = settings(pipeline.config)
    current = save_settings(pipeline.config, body)
    if current["enabled"] and current["auto"] and not (before["enabled"] and before["auto"]):
        start_round(pipeline, body.get("lens"))
    return current


def after_run(pipeline, discovered=None) -> int:
    s = settings(pipeline.config)
    if not (s["enabled"] and s["auto"]) or not pipeline.config.model_ready():
        return 0
    done = 0
    for lens in lenses(pipeline.registry, pipeline.config):
        if not lens["broken"]:
            run = start(pipeline, lens["id"], 0 if discovered else BATCH, statuses=("new",),
                        newest=True, discovered=discovered or None, wait=True)
            done += run.get("done", 0)
    return done


def paper_view(registry, config, paper_id):
    """Reuse the candidate's existing scores for both trial and library copies."""
    ensure_schema(registry)
    paper = registry.get_paper(paper_id)
    if not paper:
        raise ValueError("论文不存在。")
    topics = [dict(r) for r in registry.query("SELECT * FROM track_lenses ORDER BY id")]
    linked = registry.query("""SELECT c.id FROM track_candidates c WHERE c.paper_id=?
        OR c.doi=lower(?) OR c.openalex_id=? OR c.doi IN (SELECT lower(doi) FROM paper_dois WHERE paper_id=?)""",
        (paper_id, paper["doi"] or None, paper["openalex_id"] or None, paper_id))
    ids = [r["id"] for r in linked]
    choice = registry.one("SELECT lens_id FROM paper_screen_lens WHERE paper_id=?", (paper_id,))
    results = {}
    if ids:
        for lens in topics:
            lens["sig"] = signature(registry, lens, config)
            matches = [sc for sc in scores(registry, lens, ids).values() if not sc["stale"]]
            if matches:
                results[lens["id"]] = max(matches, key=lambda sc: sc["score"])
    selected = (choice["lens_id"] or 0) if choice else max(results, key=lambda key: results[key]["score"], default=0)
    return {"topics": topics, "selected": selected, "rating": results.get(selected)}


def select_paper_lens(registry, config, paper_id, lens_id):
    ensure_schema(registry)
    if type(lens_id) is not int or lens_id < 0 or (lens_id and not get(registry, lens_id)):
        raise ValueError("这个视角不存在。")
    if not registry.get_paper(paper_id):
        raise ValueError("论文不存在。")
    registry.execute("INSERT INTO paper_screen_lens(paper_id,lens_id) VALUES(?,?) ON CONFLICT(paper_id) "
                     "DO UPDATE SET lens_id=excluded.lens_id", (paper_id, lens_id or None))
    return paper_view(registry, config, paper_id)


def low_scores(registry, config, lens_id, threshold, preview=None):
    """Preview or file exactly the current new-paper selection for this topic."""
    from . import tracking

    if type(threshold) not in (int, float) or not math.isfinite(threshold) or not 0 < threshold <= 10:
        raise ValueError("请输入大于 0 且不超过 10 的分数。")
    lens = get(registry, lens_id)
    if not lens:
        raise ValueError("这个视角不存在。")
    tracking.sync_library(registry)
    sig = signature(registry, lens, config)
    query = """SELECT c.id FROM track_candidates c JOIN track_lens_scores s ON s.candidate_id=c.id
               WHERE c.status='new' AND s.lens_id=? AND s.sig=? AND s.score<?"""
    params = (lens_id, sig, threshold)
    with registry._lock, registry.conn:
        if preview is not None:
            registry.conn.execute("BEGIN IMMEDIATE")
        ids = [row[0] for row in registry.conn.execute(query + " ORDER BY c.id", params)]
        stamp = hashlib.sha256(f"{lens_id}:{sig}:{float(threshold)}:{ids}".encode()).hexdigest()
        if preview is None:
            return {"count": len(ids), "preview": stamp}
        if preview != stamp:
            raise ValueError("候选已变化，请重新预览。")
        registry.conn.execute("UPDATE track_candidates SET status='dismissed', decided_at=? WHERE id IN ("
                              + query + ")", (now_iso(), *params))
    return {"count": len(ids)}


def shortlist(registry: Registry, views: list[dict], *, minimum=SHORTLIST_MIN, origin="", offset=0,
              include_read=False) -> tuple[list[dict], bool]:
    """One small page of existing, current judgments. Never start a scoring run.

    A paper in multiple views gets one position and the reason from its winning
    view. Keep the sort narrow and hydrate only the five visible records.
    """
    from . import signals, tracking

    active = {v["id"]: v for v in views if not v["broken"]}
    if not active:
        return [], False
    tracking.sync_library(registry)
    seen = signals.read_candidates(registry)
    filters = tracking._origin_filter(origin) or "1"  # noqa: SLF001
    signatures = {k: v["sig"] for k, v in active.items()}
    exclude = "" if include_read or not seen else "AND c.id NOT IN (SELECT value FROM json_each(:seen))"
    # For the first K distinct papers, only the best K from each lens
    # can matter: within a lens, candidate ids are unique. CROSS JOIN keeps
    # lenses outside the indexed lookup. Match the partial index predicate
    # even when the user requests a higher cutoff. Break equal ratings by id.
    cap = min(offset + SHORTLIST_SIZE + 1, 2**63 - 1)
    ranked = registry.query(f"""
        WITH views AS (SELECT CAST(key AS INTEGER) AS lid, value AS sig FROM json_each(:views)),
        pool AS (
          SELECT s.candidate_id AS cid, s.lens_id AS lid, s.score AS rating, c.score, c.pub_date,
                 row_number() OVER (PARTITION BY s.candidate_id ORDER BY s.score DESC, s.lens_id) AS choice
          FROM views v CROSS JOIN track_lens_scores s JOIN track_candidates c ON c.id=s.candidate_id
          WHERE s.rowid IN (
              SELECT a.rowid FROM track_lens_scores a JOIN track_candidates c ON c.id=a.candidate_id
              WHERE a.lens_id=v.lid AND a.sig=v.sig AND a.score BETWEEN 6 AND 10 AND trim(a.reason)<>''
                  AND a.score>=:minimum AND c.status='new' AND ({filters}) {exclude}
              ORDER BY a.score DESC,c.pub_date DESC,c.score DESC,c.id DESC LIMIT :cap
          )
        ), page AS (
          SELECT cid,lid,rating,pub_date,score FROM pool WHERE choice=1
          ORDER BY rating DESC, pub_date DESC, score DESC, cid DESC LIMIT :n OFFSET :offset
        )
        SELECT p.cid,p.lid,p.rating,s.reason,s.matched FROM page p
        JOIN track_lens_scores s ON s.candidate_id=p.cid AND s.lens_id=p.lid
        ORDER BY p.rating DESC,p.pub_date DESC,p.score DESC,p.cid DESC
        """, {"views": json.dumps(signatures), "seen": json.dumps(list(seen)) if exclude else "[]",
              "minimum": max(SHORTLIST_MIN, minimum), "n": SHORTLIST_SIZE + 1, "offset": offset, "cap": cap})
    chosen = {r["cid"]: r for r in ranked[:SHORTLIST_SIZE]}
    rows = tracking._candidate_rows(registry, list(chosen))  # noqa: SLF001
    out = []
    for c in tracking._candidate_details(registry, rows):  # noqa: SLF001
        if c["status"] != "new":
            continue  # another window may have acted since the ranking query
        row = chosen[c["id"]]
        ai = dict(score=row["rating"], reason=row["reason"], matched=row["matched"], stale=False)
        out.append({**c, "ai": ai, "ai_lens": active[row["lid"]]["name"], "token": signals.paper_token(c),
                    "read": c["id"] in seen})
    return out, len(ranked) > SHORTLIST_SIZE


def scores(registry: Registry, lens: dict, cand_ids: list[int]) -> dict[int, dict]:
    if not cand_ids:
        return {}
    sig = lens.get("sig") or signature(registry, lens)
    rows = registry.query(f"SELECT * FROM track_lens_scores WHERE lens_id=? AND candidate_id IN "
                          f"({','.join('?' * len(cand_ids))})", (lens["id"], *cand_ids))
    return {r["candidate_id"]: {"score": r["score"], "reason": r["reason"], "matched": r["matched"],
                                "stale": r["sig"] != sig} for r in rows}


LABELS = {"project": L("研究项目"), "custom": L("自己描述")}
