"""Models the researcher never wants: left out of every list and passed over wherever one is stored."""

import json

import pytest

from papermap import chat, excluded_models, remote_web
from papermap.llm import LLMClient, LLMError
from papermap.squad import evaluate, models

from .test_meeting_talk import room  # noqa: F401 - fixture
from .test_reader import client
from .test_web import _token

BAD = "anthropic|claude-opus-5-5"


@pytest.fixture
def several(config):
    """An API with several models beside the main model."""
    config.raw["llm"].setdefault("presets", {})["anthropic"] = {"api_key": "sk-test"}
    models.forget()
    keys = [m["key"] for m in chat.model_choices(config)]
    assert BAD in keys
    yield [k for k in keys if k not in ("main", BAD)]
    models.forget()


def test_an_excluded_model_is_in_no_list_and_a_similar_name_stays(config, several):
    excluded_models.add(config, BAD)
    assert excluded_models.listed(config) == ["claude-opus-5-5"]
    assert BAD not in {m["key"] for m in chat.model_choices(config)}
    assert BAD not in {m["key"] for m in models.roster(config)}
    assert set(several) <= {m["key"] for m in models.roster(config)}
    # the same model through any other channel, in any spelling of the case; never a neighbour
    assert excluded_models.banned(config, "antigravity_acp|Claude-Opus-5-5") and excluded_models.banned(config, "custom|x/claude-opus-5-5")
    config.raw["excluded_models"] = ["gpt-6.2-astra"]
    assert excluded_models.banned(config, "chatgpt_plan|gpt-6.2-astra") and not excluded_models.banned(config, "chatgpt_plan|gpt-6.3-astra")
    config.raw["excluded_models"] = ["claude-opus-5-5"]
    excluded_models.remove(config, BAD)
    assert BAD in {m["key"] for m in models.roster(config)}


def test_stored_choices_fall_to_the_next_candidate(config, several):
    other = several[0]
    config.raw["squad"] = {"roles": {"lead": {"candidates": [{"model": BAD, "effort": "max"}, {"model": other, "effort": ""}]},
                                     "critic": {"candidates": [{"model": BAD, "effort": ""}]}},
                           "eval": {"evaluator": [{"model": BAD, "effort": ""}, {"model": other, "effort": ""}]}}
    picker = models.RoleModels(config, models.settings(config))
    assert picker.pick("lead")["key"] == BAD
    excluded_models.add(config, BAD)
    assert picker.pick("lead")["key"] == other  # also in a run that had already picked it
    s = models.settings(config)
    assert s["roles"]["lead"]["candidates"] == [{"model": other, "effort": ""}]
    assert s["roles"]["critic"]["candidates"] == [{"model": "main", "effort": ""}]
    assert [c["model"] for c in evaluate.eval_settings(config)["evaluator"]] == [other]
    assert all(c["model"] != BAD for rows in models.recommend(config).values() for c in rows)
    # a form that still names it is saved without it
    clean = models.validate(config, {"roles": {"lead": {"candidates": [{"model": BAD}, {"model": other}]}}})
    assert [c["model"] for c in clean["roles"]["lead"]["candidates"]] == [other]
    # an old conversation goes on with the main model
    assert chat.resolve(config, BAD, "max")["model"] == config.effective_llm()["model"]


def test_the_last_check_refuses_the_call(config, registry, several):
    eff = chat.resolve(config, BAD)
    excluded_models.add(config, BAD)

    class Never:
        @property
        def chat(self):
            raise AssertionError("called")

    llm = LLMClient(config, registry)
    with pytest.raises(LLMError, match="不用的模型"):
        llm.chat_text("s", "u", purpose="x", eff=eff, client=Never())
    with pytest.raises(LLMError, match="不用的模型"):
        llm.chat_json("s", "u", lambda d: [], purpose="x", eff=eff, client=Never())


def test_the_list_is_kept_by_the_web_page(config, registry, pdfs, several):
    web, _, _ = client(config, registry, pdfs)
    csrf = _token(web)

    def post(action, model):
        return web.post("/api/models/excluded", json=dict(csrf=csrf, action=action, model=model))

    main = config.effective_llm()["model"]
    for key in ("main", main):
        refused = post("add", key)
        assert refused.status_code == 400 and "主模型" in refused.json()["message"]
    assert post("add", BAD).json()["excluded"] == ["claude-opus-5-5"]
    listed = web.get("/api/models/excluded").json()
    names = {o["name"] for o in listed["options"]}
    assert listed["excluded"] == ["claude-opus-5-5"] and "claude-opus-5-5" not in names and main not in names and names
    assert "data-excluded-models" in web.get("/settings?section=models").text
    assert "data-excluded-models" in web.get("/squads/settings").text
    assert BAD not in web.get("/squads/settings").text
    # it cannot come back as the main model while it is on the list
    r = web.post("/settings", data=dict(csrf=csrf, provider="anthropic", p_anthropic_model="claude-opus-5-5"), follow_redirects=False)
    assert r.status_code == 409 and config.effective_llm()["model"] == main
    assert post("remove", "claude-opus-5-5").json()["excluded"] == []
    assert remote_web.denied("/api/models/excluded")


def test_members_and_host_of_an_existing_meeting_stop_using_it(room, config, registry, monkeypatch):  # noqa: F811
    both = [dict(key=k, model=k.split("|")[1], label=k, provider="custom", billing="token") for k in ("custom|a", "custom|b")]
    monkeypatch.setattr(models, "roster", lambda c, probe=False: excluded_models.keep(c, both))
    config.raw["squad"] = {"roles": {r: {"candidates": [{"model": "custom|b", "effort": ""}]} for r in models.ROLE_ORDER}}
    room.create()
    used = []
    real = chat.resolve
    monkeypatch.setattr(chat, "resolve", lambda c, key, **more: used.append(key) or real(c, key, **more))
    excluded_models.add(config, "custom|a")
    data = room.updates()
    assert data["host"]["model"] == "custom|b" and {m["model"] for m in data["assignments"]} == {"custom|b"}
    room.plans = [dict(say="", next=[dict(member="figures", ask="说说")])]
    room.send("say", text="这张图怎么看？")
    turns = room.settle()
    assert used and set(used) == {"custom|b"}
    assert not any("代答" in t["text"] for t in turns)  # a changed seat, not a failure
    assert json.loads(registry.one("SELECT members FROM meetings WHERE id=?", (room.id,))["members"])
