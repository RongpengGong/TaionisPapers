"""Synthetic, disposable, offline release checks for research workflows."""
from __future__ import annotations

import argparse
import json
from types import SimpleNamespace
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date, timedelta
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from papermap import chat, config, evidence, library, projects, screening, signals, tracking, tracking_translate  # noqa: E402
from papermap import research_memory as memory  # noqa: E402
from papermap.registry import Registry, now_iso  # noqa: E402
from papermap.web.app import create_app  # noqa: E402
from tests.conftest import make_pdf  # noqa: E402
from tests.test_pipeline import make_pipeline  # noqa: E402


def seed(cfg, reg, folder):
    a = projects.create(reg, "空间分布与取样", "比较空间分布结果，优先检查是否有独立样本验证。")
    b = projects.create(reg, "独立的第二个项目", "隔离样例")
    q = evidence.create_question(reg, "邻域差异能否跨样本复现？")
    projects.link(reg, a, "question", q)
    memory.ensure_schema(reg)
    for i, (name, stance, quote) in enumerate((
        ("样本 A 的空间分布", "supports", "Signal varied across neighborhoods in sample A."),
        ("独立样本中的反例", "opposes", "The difference was absent in sample B."),
        ("第三组的取样密度", "pending", "Sampling density varied between regions."),
    )):
        kb = f"papers/{i}/sample.md"
        path = library.pdf_path(cfg.knowledge_dir, kb)
        path.parent.mkdir(parents=True, exist_ok=True)
        make_pdf(path, ["PaperMap | Synthetic data", quote])
        chat.save(chat.chat_path(cfg.knowledge_dir / kb),
                  {"messages": [{"role": "assistant", "content": f"Demo conversation {i}"}]})
        paper = reg.create_paper(title=name, status="done", year=2026, kb_path=kb, journal="Synthetic Data",
                                 first_author=["Lin", "Zhang", "Chen"][i],
                                 card_json={"one_sentence": quote, "design": {"summary": "observational"}})
        evidence.add_entry(reg, q, "", paper, 1, evidence.document_revision(path),
                           [[40, 35, 310, 63]], quote, "native", stance, "合成样例，仅供功能测试。")
    for value in ("第一组观察到差异，等待独立验证。", "样本 A 中存在差异，样本 B 未复现。先核对取样密度，再评估这一结论能否推广。"):
        reg.execute("UPDATE evidence_questions SET judgment=?,judgment_at=datetime('now','+3 seconds') WHERE id=?",
                    (value, q))
    for pid, layer, title, body in (
        (a, "session", "上次讨论的分歧", "区分取样偏差与生物学差异。"),
        (a, "personal", "写作偏好", "列明页码，单独记录反例。"),
        (a, "project", "下次阅读计划", "检查各组的纳入标准。"),
        (b, "project", "隔离样例", "不应跨项目显示。"),
    ):
        memory.change(reg, pid, dict(action="create", title=title, body=body, layer=layer))
    signals.ensure_schema(reg)
    with reg.transaction() as con:
        stamp = date.today().isoformat()
        con.execute("INSERT INTO question_gaps(question_id,text,created_at) VALUES(?, '独立样本的取样是否一致？', ?)", (q, stamp))
        con.execute("""INSERT INTO gap_hits(gap_id,paper_id,score,matched_json,passages_json,created_at)
            VALUES(1,3,1,'[]','[]',?)""", (stamp,))
        for i, name in enumerate(["空间取样", "模型复现", "组织图谱", "细胞邻域", "独立验证"], 1):
            con.execute("INSERT INTO track_watches(id,kind,ref,label,auto,created_at) VALUES(?,'field',?,?,0,'2025-10-28')",
                        (i, str(i), name))
        for j in range(1, 79):
            stamp = (date.today()-timedelta(days=(j*31) % 42)).isoformat()
            title = f"Sampling across regions in a simulated atlas · {j}"
            abstract = "We compared sampling density across regions in a synthetic atlas."
            con.execute("""INSERT INTO track_candidates(id,title,title_key,journal,pub_date,created_at,updated_at,
                abstract,title_tr,abstract_tr,tr_sig) VALUES(?,?,?,'PaperMap Demo',?,?,?,?,?,?,?)""",
                        (j, title, str(j), stamp, stamp, stamp, abstract, f"模拟图谱中不同区域的取样比较 · {j}",
                         "我们比较了模拟图谱中不同区域的取样密度。", tracking_translate.signature("zh", title, abstract)))
            for k in range(1, 6):
                if (j + k) % (k + 1):
                    con.execute("INSERT INTO track_hits VALUES(?,?,?,?)", (j, k, "openalex", stamp))
    reg.execute("""INSERT INTO qa_history(question,scope,answer,sources_json,model,created_at)
                    VALUES ('取样是否平衡？','p:1','合成回答，请核实。','[]','fake',datetime('now'))""")


def seed_shortlist(cfg, reg):
    """Reproduce a remembered lens, current and stale judgments, weekly digest and varied sources."""
    cfg.raw.setdefault("tracking", {})["screen"] = {"enabled": True, "auto": False, "model": "main"}
    for name in ("空间图谱与细胞邻域", "跨样本复现 · 独立验证"):
        screening.save_lens(reg, {"kind":"custom", "name":name, "description":"用不同样本验证结果"})
    for idx, view in enumerate(screening.lenses(reg, cfg)):
        with reg.transaction() as con:
            con.executemany("INSERT INTO track_lens_scores VALUES(?,?,?,?,?,?,?)", [
                (view["id"], j, (j+idx*3) % 10, "比较了不同取样密度下的空间差异，可用于判断结果是否能跨区域复现。"
                 if not idx else "使用独立样本验证了取样差异。", "", view["sig"] if j < 68 else "stale", now_iso())
                for j in range(1,72)])
    reg.execute("UPDATE track_candidates SET pmid=CAST(10000+id AS TEXT) WHERE id%3=0")
    tracking._state(reg, "last_run", now_iso())  # noqa: SLF001
    tracking._state(reg, "last_digest", json.dumps({"at": now_iso(), "ids": [19,23,14,9,38]}))  # noqa: SLF001


def seed_workbench(reg):
    """Only synthetic discussions are used in desktop handoff checks."""
    rid = reg.execute("INSERT INTO meetings(title,source,members,created,space,sync_id) "
                      "VALUES('三组样本的取样比较','','[]',?,'seminar','example')", (now_iso(),)).lastrowid
    for kind, line in [("speech", "讨论记录仅供组内复核。"), ("summary", "需要核对取样密度和独立样本的一致性。")]:
        reg.execute("INSERT INTO meeting_turns(room,speaker,model,text,created,kind) VALUES(?,'演示','',?,?,?)",
                    (rid, line, now_iso(), kind))


def seed_layout(reg):
    """Include controls that only exist for trial papers, review and paused work."""
    from papermap import versions
    from papermap.squad import store

    reg.create_paper(title="Trial paper", status="awaiting_pdf", trial=1)
    reg.execute("UPDATE papers SET trial=1,trial_at=? WHERE id IN (1,4)", (now_iso(),))
    reg.create_pending("example", "topic", "样例学科", "Example", "Test", [])
    versions.ensure_schema(reg)
    reg.execute("""INSERT INTO version_checks(paper_id,item,ref_id,old_text,status,created_at)
                   VALUES(1,'evidence',1,'Sample','missing',?)""", (now_iso(),))
    run = store.create_run(reg, "review", "Example", "Review", {}, 0, 0)
    store.set_run(reg, run, status="stopped")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--webkit", action="store_true", help="Run the native macOS WebKit checks")
    mode.add_argument("--layout", action="store_true", help="Measure the full desktop layout matrix")
    mode.add_argument("--workbench", action="store_true", help="Exercise group dispatch with offline CLI fixtures")
    parser.add_argument("--language", default="zh-CN", choices=["zh-CN", "zh-TW", "en", "de"])
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory() as work, socket.socket() as sock:
        folder = Path(work)
        cfg = config.from_dict({"data_dir": str(folder / "data"), "inbox_dirs": [str(folder / "inbox")],
                                "appearance": {"language": args.language}, "output_language": "zh",
                                "update_check": False, "backup": {"enabled": False}},
                               path=folder / "data/config.yaml")
        cfg.raw["translation"]["target_language"] = "zh"
        cfg.ensure_dirs()
        cfg.save()
        cfg.raw["llm"]["api_key"] = "local-disposable-fake"
        reg = Registry(cfg.db_path)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        cfg.raw["web"]["port"] = port
        pipe, _ = make_pipeline(cfg, reg)
        seed(cfg, reg, folder)
        seed_shortlist(cfg, reg)
        reg.add_to_collection(reg.create_collection("Seminar"), [1, 2])
        if args.layout:
            seed_layout(reg)
        # No worker is started for this test server. UI-only queue with known counters.
        with reg.transaction() as con:
            con.executemany("""INSERT INTO jobs(kind,paper_id,status,progress,total,message,created_at,updated_at)
                VALUES(?,?,?,?,?,'private demo failure',datetime('now'),strftime('%Y-%m-%dT%H:%M:%S+00:00','now'))""",
                [("translate", 1, "running", 56, 120), ("skill", 2, "queued", 0, 0),
                 ("recard", 3, "error", 0, 0), ("translate", 3, "done", 68, 68)])
        from tests.test_office_preview import sheet, word
        (folder / "Draft.docx").write_bytes(word())
        (folder / "Prior.docx").write_bytes(word(False))
        (folder / "Data.xlsx").write_bytes(sheet())
        if args.workbench:
            from pytest import MonkeyPatch
            from tests.test_agent_rooms import local_agents

            agents = MonkeyPatch()
            local_agents(agents, cfg)
            project = folder / "Revision"
            project.mkdir()
            (project / "Draft.docx").write_bytes(word())
            (project / "Data.xlsx").write_bytes(sheet())
            (project / "notes.md").write_text("first draft\n", encoding="utf-8")

        def sample_answer(system, prompt, purpose, **kwargs):
            assert purpose in ("review_writer", "review_critic")
            passages = json.loads(prompt.split("\n\nUSER-SELECTED")[0])["passages"]
            replies = [dict(id=p["id"], quote=p["text"], reason="模拟复核，仅用于演示来源和分歧。",
                            stance="supports" if i == 1 and purpose == "review_writer" else "unclear")
                       for i, p in enumerate(passages)]
            return SimpleNamespace(raw=json.dumps(replies), model="Demo / " + purpose, cost_usd=0.0)

        pipe.llm.chat_text = sample_answer
        # The fixture contains its own complete cache. Do not contact a translation service.
        def unexpected(*args):
            raise AssertionError("all demo translations should be cached")
        tracking_translate.start = unexpected
        fixture = create_app(cfg, reg, pipe)
        if args.workbench:
            seed_workbench(reg)

        @fixture.post("/fixture/finish")
        def finish_demo_queue():
            reg.execute("""UPDATE jobs SET status='done', progress=total
                WHERE status IN ('queued','running') AND message='private demo failure'""")
            return {"ok": True}

        server = uvicorn.Server(uvicorn.Config(fixture, log_level="error", lifespan="off"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            until = time.monotonic() + 10
            while not server.started:
                assert thread.is_alive() and time.monotonic() < until
                time.sleep(.05)
            env = dict(os.environ, PAPERMAP_DISPOSABLE_FIXTURE="1", PM_SCREENSHOTS=str(args.screenshots or ""),
                       PM_RESEARCH_TEST_DIR=work)
            url = f"http://127.0.0.1:{port}"
            script = "controls.cjs" if args.layout else "workbench.cjs" if args.workbench else "research_flow.cjs"
            cmd = ([sys.executable, "-B", str(ROOT / "benchmarks/webkit.py"), url, "3", "brief"]
                   if args.webkit else ["node", str(ROOT / "tests/browser" / script), url])
            subprocess.run(cmd, check=True, env=env, timeout=180)
        finally:
            server.should_exit = True
            thread.join(10)
            fixture.state.workbench.shutdown()
            if args.workbench:
                agents.undo()
            reg.close()


if __name__ == "__main__":
    main()
