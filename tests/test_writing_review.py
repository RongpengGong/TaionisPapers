from types import SimpleNamespace

import pytest

from papermap import citecheck, docx_out, native_core, projects, reference_match, writing, writing_review
from papermap.workbench import office

from .test_web import client


@pytest.fixture
def samples(registry):
    project = projects.create(registry, "A", "Private question")
    papers = []
    for i, subject in enumerate(["Alpha", "Beta", "Secret"]):
        paper = registry.create_paper(title=subject + " tracking of cellular neighborhoods", year=2024,
                                      first_author="Zhang", doi=f"10.1000/demo{i}", status="done",
                                      card_json={"one_sentence": subject + " changed by 21%",
                                                 "design": {"summary": "observational"}})
        if i < 2:
            projects.link(registry, project, "paper", paper)
        papers.append(paper)
    return f"p:{project}", papers


def test_source_scope_consent_and_no_widening(samples, config, registry):
    scope, papers = samples
    rows = writing.source_list(registry, scope, [papers[-1]])
    assert [r["id"] for r in rows] == papers[1::-1]
    forbidden = writing.source_token(registry.get_paper(papers[-1]))
    for malformed in ("p:", "p:0", "p:+1", "p:⁵", "p:9223372036854775808", "p:0" + "9" * 5000):
        with pytest.raises(ValueError):
            writing.source_list(registry, malformed, [papers[-1]])
    for selected in ([forbidden], [], [rows[1]["token"]] * 2, None):
        with pytest.raises(ValueError, match="改变"):
            writing.write(config, registry, None, "draft", scope, selected=selected)

    class Capture:
        def chat_text(self, system, prompt, **kw):
            assert "Alpha" in prompt
            assert not any(w in prompt for w in ("Beta", "Secret", "Private question"))
            return SimpleNamespace(raw="Draft [P1].", model="fixture", cost_usd=0)

    writing.write(config, registry, Capture(), "draft", scope, selected=[rows[1]["token"]])
    registry.update_paper(papers[0], title="New title")
    with pytest.raises(ValueError, match="改变"):
        writing.write(config, registry, Capture(), "draft", scope, selected=[rows[1]["token"]])


def test_local_draft_versions_warnings_and_word_roundtrip(samples, config, registry):
    scope, papers = samples
    d = writing.write(config, registry, None, "demo", scope, local=True)
    with pytest.raises(ValueError, match="无效"):
        writing.revise(registry, d["id"], "unknown [P42]")
    draft = writing.revise(registry, d["id"], "Signal differed by 21% [P1][P2]. 这证明变化导致 17% 的差异 [P1]。没有来源。")
    assert draft["parent"] == d["id"] and not writing.get(registry, d["id"])["raw"]
    assert "(Zhang, 2024b; Zhang, 2024a)" in draft["text"] and "2024a" in draft["refs"][0]
    review = writing_review.audit(registry, draft)
    assert (review["total"], review["cited"], review["used"]) == (3, 2, 2)
    assert len(review["issues"]) == 4 and sum("17%" in x["detail"] for x in review["issues"]) == 3
    assert not any("21%" in issue["detail"] for issue in review["issues"])
    data = writing.to_docx(draft)
    assert "2024b" in office.preview(data, ".docx")["paragraphs"][0][0][1]
    run = citecheck.create_from_docx(registry, "roundtrip", data)
    assert not run["warnings"] and run["refs"]["matched"] == 2
    assert [r["paper_id"] for r in citecheck.items(registry, run["id"])] == [papers[1], papers[0], papers[1]]
    registry.update_paper(papers[0], status="ignored")
    changed = writing.get(registry, draft["id"])
    assert changed["cited"] == [papers[1]]
    assert "来源已移除" in {i["reason"] for i in writing_review.audit(registry, changed)["issues"]}
    with pytest.raises(ValueError):
        writing.revise(registry, draft["id"], "removed [P2]")
    registry.execute("DELETE FROM write_drafts WHERE id=?", (d["id"],))
    assert writing.get(registry, draft["id"])["parent"] is None


def test_draft_only_enables_current_citations_after_loading(samples, config, registry):
    scope, papers = samples
    draft = writing.write(config, registry, None, "demo", scope, local=True)
    registry.update_paper(papers[0], status="ignored")
    response = client(config, registry).get(f"/write?id={draft['id']}")
    assert response.status_code == 200
    # Only the surviving source can become interactive once the handler is attached.
    assert 'data-insert="P1" disabled data-write-init>' in response.text
    assert 'data-insert="P2" disabled>' in response.text
    assert 'id="w-raw" readonly' in response.text
    assert 'id="w-save" data-write-init disabled' in response.text


def test_docx_inconsistency_report_does_not_assume_label(samples, registry):
    data = docx_out.build([
        ("p", "Claims [1,3]. Another claim (Zhang, 2024)."),
        ("h2", "References"),
        ("p", "[1] Zhang A. 2024. doi:10.1000/demo0"),
        ("p", "[1] Zhang B. 2024. doi:10.1000/demo1"),
        ("p", "[4] Other. 2025. doi:10.1000/demo1"),
    ])
    report = citecheck.create_from_docx(registry, "checks", data)
    assert report["total"] == 0 and report["counts"] == {"not_in_library": 3}
    assert not any(r["paper_id"] for r in citecheck.items(registry, report["id"]))
    warnings = {w["reason"] for w in report["warnings"]}
    assert warnings == {"参考文献编号重复", "同一 DOI 重复列出", "正文引文缺少书目条目",
                        "同作者同年份存在歧义", "正文未检测到对应引文"}
    assert "同一 DOI 重复列出" in citecheck.report_md(registry, report["id"], {})


@pytest.mark.parametrize("native", [False, True])
def test_title_candidate_filter_and_ambiguity(samples, registry, monkeypatch, native):
    if not native:
        monkeypatch.setattr(native_core, "engine", lambda: None)
    title = "Alpha tracking of cellular neighborhoods"
    original = "Zhang J. " + title + ". Demo J. 2024."
    typo = original.replace("cellular", "celluler")
    conflict = original + " doi:10.1234/absent"
    chinese = "空间信号处理的基本方法与适用范围"
    pid = registry.create_paper(title=chinese, status="done")
    titles = [original, typo, conflict, "林，" + chinese]
    found, ambiguous = reference_match.resolve(registry, titles)
    assert list(found.values()) == [samples[1][0], samples[1][0], None, pid] and not ambiguous
    registry.create_paper(title=title, status="done")
    found, ambiguous = reference_match.resolve(registry, [original])
    assert found[original] is None and ambiguous == {original}
