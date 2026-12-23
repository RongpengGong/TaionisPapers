"""Project QA must filter jots before ranking and constructing the model request."""
import pytest

from papermap import evidence, notecards, projects, qa, search


class PromptCaptured(Exception):
    pass


class CaptureOnly:
    def chat_text(self, system, prompt, **kwargs):
        self.prompt = prompt
        raise PromptCaptured


def project(registry, label):
    pid = projects.create(registry, label)
    pub = registry.create_paper(title="Paper" + label, status="done", year=2026, kb_path=f"papers/{pid}/X.md")
    projects.link(registry, pid, "paper", pub)
    return pid


def capture(config, registry, monkeypatch, scope):
    monkeypatch.setattr(qa, "keywords", lambda *args: ["marker", "phrase"])
    model = CaptureOnly()
    with pytest.raises(PromptCaptured):
        qa.ask(config, registry, model, "marker phrase", scope=scope)
    return model.prompt


def test_scope_is_symmetric_and_global_retrieval_still_works(config, registry, monkeypatch):
    labels = ["ALPHA", "BRAVO"]
    ids = [project(registry, label) for label in labels]
    for label, pid in zip(labels, ids):
        notecards.add_jot(config.knowledge_dir, f"marker phrase Jot{label} [[projects/{pid}|Example]]")
    notecards.add_jot(config.knowledge_dir, "marker phrase Unassigned")
    for label, pid in zip(labels, ids):
        prompt = capture(config, registry, monkeypatch, f"p:{pid}")
        assert "Jot" + label in prompt and "Paper" + label in prompt
        assert "Unassigned" not in prompt
        assert not any(other in prompt for other in labels if other != label)
    for pid in ids:
        paper_id = projects.paper_ids(registry, pid)[0]
        card = config.knowledge_dir / registry.get_paper(paper_id)["kb_path"]
        card.parent.mkdir(parents=True, exist_ok=True)
        card.write_text("marker phrase", encoding="utf-8")
        search.index_paper(config.knowledge_dir, registry, paper_id, None)
    all_text = capture(config, registry, monkeypatch, "")
    assert "Unassigned" in all_text and all("Jot" + label in all_text for label in labels)


def test_scope_matches_project_overview_and_excludes_drafts(config, registry, monkeypatch):
    a, b = project(registry, "A"), project(registry, "B")
    q = evidence.create_question(registry, "Example question")
    for pid in (a, b):
        projects.link(registry, pid, "question", q)
    notecards.add_jot(config.knowledge_dir, f"marker phrase SharedQuestion [[questions/{q}#part|Reference]]")
    notecards.add_jot(config.knowledge_dir, f"marker phrase SharedProject [[projects/{a}]] [[projects/{b}]]")
    notecards.save_jot(config.knowledge_dir, None, f"marker phrase DraftNote [[projects/{a}]]", finish=False)
    notecards.add_jot(config.knowledge_dir, f"marker phrase Mimic [[projects/999999|projects/{a}]]")
    for pid in (a, b):
        text = capture(config, registry, monkeypatch, f"p:{pid}")
        assert "SharedQuestion" in text and "SharedProject" in text
        assert "DraftNote" not in text and "Mimic" not in text
    projects.link(registry, b, "question", q, on=False)
    assert "SharedQuestion" not in capture(config, registry, monkeypatch, f"p:{b}")


def test_scope_precedes_limit_and_empty_set_means_no_jots(config, registry, monkeypatch):
    a, b = project(registry, "A"), project(registry, "B")
    notecards.add_jot(config.knowledge_dir, f"marker phrase LocalEntry [[projects/{a}]]")
    for i in range(24):
        notecards.add_jot(config.knowledge_dir, f"marker phrase marker phrase Other{i} [[projects/{b}]]")
    text = capture(config, registry, monkeypatch, f"p:{a}")
    assert "LocalEntry" in text and "Other" not in text
    assert qa.retrieve_jots(config.knowledge_dir, ["marker", "phrase"], linked_to=set()) == []


@pytest.mark.parametrize("scope", ["p:", "p:invalid", "p:0", "p:-1", "p:9223372036854775808", "p:99999"])
def test_invalid_project_does_not_fall_back_to_whole_library(registry, scope):
    project(registry, "Other")
    assert qa.scope_paper_ids(registry, scope) == [-1]
