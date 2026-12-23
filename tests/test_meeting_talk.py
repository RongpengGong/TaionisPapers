"""Group-chat meetings: the researcher writes, the AI host decides who answers."""

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from papermap import chat
from papermap.squad import models

from .test_reader import client
from .test_web import _token

STATIC = Path(__file__).parents[1] / "src/papermap/web/static"


@pytest.fixture
def room(config, registry, pdfs, monkeypatch):
    web, pipe, _ = client(config, registry, pdfs)
    monkeypatch.setattr(models, "roster", lambda c, probe=False: [
        dict(key="custom|a", model="a", label="a", provider="custom", billing="token")])
    monkeypatch.setattr(models, "choices", lambda c: [])
    monkeypatch.setattr(chat, "resolve", lambda c, key, choices, effort="": {"model": key, "reasoning_effort": effort})
    r = SimpleNamespace(web=web, csrf=_token(web), plans=[], hosted=[], spoken=[], hold=None, writing=threading.Event(), says="", pipe=pipe)

    def respond(system, user, purpose, eff, on_text=None):
        if "群聊会议的主持人" in system:
            r.hosted.append((system, user))
            plan = r.plans.pop(0) if r.plans else dict(say="", next=[])
            return SimpleNamespace(raw=plan if isinstance(plan, str) else json.dumps(plan, ensure_ascii=False), model="a")
        if "群聊会议里" in system:
            name = system.split("你是", 1)[1].split("，", 1)[0]
            r.spoken.append((name, system, user))
            if on_text:
                on_text("写到一半")
            r.writing.set()
            if r.hold:
                assert r.hold.wait(10)
                on_text("写完了")
            if isinstance(r.says, list) and r.says:
                return SimpleNamespace(raw=r.says.pop(0), model="a")
            return SimpleNamespace(raw=r.says or f"{name}：看法{len(r.spoken)}", model="a")
        return SimpleNamespace(raw="## 结论\n纪要", model="a")

    monkeypatch.setattr(pipe.llm, "chat_text", respond)

    def create(**body):
        answer = web.post("/api/meetings", json=dict(
            dict(title="议题", space="seminar", flow="chat", chair="custom|a", csrf=r.csrf,
                 members={"figures": "custom|a", "opposition": "custom|a"}), **body))
        assert answer.status_code == 200, answer.text
        r.url = answer.json()["url"]
        r.id = int(r.url.rsplit("/", 1)[1])
        return settle()

    def send(action, **args):
        return web.post("/api" + r.url + "/turn", json=dict(csrf=r.csrf, action=action, after=0, **args))

    def updates():
        return web.get("/api" + r.url + "/updates?after=0").json()

    def settle():
        for _ in range(200):
            data = updates()
            if not data["active"]:
                return data["turns"]
            time.sleep(.02)
        raise AssertionError("the room never settled")

    r.create, r.send, r.updates, r.settle = create, send, updates, settle
    r.closed = lambda: registry.one("SELECT closed FROM meetings WHERE id=?", (r.id,))["closed"]
    return r


def names(r):
    return [s[0] for s in r.spoken]


def test_the_host_opens_and_then_picks_who_answers(room):
    room.plans = [dict(say="先看主图。", next=[dict(member="figures", ask="说说主图")]),
                  dict(say="", next=[dict(member="opposition", ask="还有别的解释吗")])]
    turns = room.create()
    assert names(room) == ["图表解读员"] and not room.closed()  # the chat stays open
    assert [t["look"] for t in turns][-2:] == ["host", "them"]
    assert turns[-1]["text"] == "看法1"  # the repeated name is dropped
    assert room.send("say", text="会不会是批次效应？").status_code == 200  # no speaker given
    turns = room.settle()
    assert names(room) == ["图表解读员", "反方评议员"]
    assert "会不会是批次效应？" in room.hosted[-1][1] and "还有别的解释吗" in room.spoken[-1][1]
    assert [t["look"] for t in turns][-2:] == ["me", "them"]


def test_small_talk_gets_the_host_only_and_bad_plans_are_reported(room):
    room.create()
    room.plans = [dict(say="不客气。", next=[])]
    room.send("say", text="谢谢")
    assert room.settle()[-1]["text"] == "不客气。" and not room.spoken
    room.plans = ["没有 JSON", "还是没有"]
    room.send("say", text="继续")
    last = room.settle()[-1]
    assert last["look"] == "sys" and "主持已暂停" in last["text"]
    room.plans = [dict(say="好了", next=[])]  # the room still answers afterwards
    room.send("say", text="再试一次")
    assert room.settle()[-1]["text"] == "好了"


def test_mentions_go_straight_to_the_member(room):
    room.create()
    asked = len(room.hosted)
    room.send("say", text="@反方评议员 你怎么看")
    room.settle()
    assert names(room) == ["反方评议员"] and len(room.hosted) == asked
    room.send("say", text="@所有人 各说一句")
    room.settle()
    assert len(room.spoken) == 3 and len(room.hosted) == asked + 1  # only to compare the answers


def test_the_host_can_invite_somebody_new_and_limits_hold(room):
    room.create()
    guest = dict(member="", name="统计顾问", duty="检查样本量", ask="样本够吗")
    room.plans = [dict(say="", next=[guest, dict(member="nobody", ask="x")])]
    room.send("say", text="请统计顾问来看样本量")  # named by the researcher: no card to confirm
    room.settle()
    assert names(room) == ["统计顾问"] and "统计顾问" in [n for _, n in room.updates()["members"]]
    room.spoken.clear()
    room.plans = [dict(say="", next=[dict(member="figures", ask="x")] * 6, again=True) for _ in range(9)]
    room.send("say", text="展开讨论")
    room.settle()
    assert len(room.spoken) == 8  # per message, however long the host would go on


def test_writing_while_a_member_answers_makes_the_host_look_again(room):
    room.create()
    room.hold = threading.Event()
    room.plans = [dict(next=[dict(member="figures", ask="1"), dict(member="opposition", ask="2")]),
                  dict(say="改谈统计。", next=[])]
    room.send("say", text="先看图")
    assert room.writing.wait(10)
    live = room.updates()
    assert live["now"]["who"] == "图表解读员" and "写到一半" in live["now"]["html"]
    room.send("say", text="等等，先谈统计")
    room.hold.set()
    turns = room.settle()
    assert names(room) == ["图表解读员"] and turns[-1]["text"] == "改谈统计。"


def test_pause_drops_the_answer_still_being_written(room):
    room.create()
    room.hold = threading.Event()
    room.plans = [dict(next=[dict(member="figures", ask="1")])]
    room.send("say", text="先看图")
    assert room.writing.wait(10)
    assert room.send("pause").status_code == 200
    room.hold.set()
    time.sleep(.2)
    assert "主持已暂停" in room.settle()[-1]["text"]


def test_minutes_keep_the_chat_open_and_conclude_ends_it(room):
    room.create()
    assert room.send("recap").status_code == 400  # nothing said yet
    room.plans = [dict(next=[dict(member="figures", ask="1")])]
    room.send("say", text="先看图")
    room.settle()
    room.send("recap")
    assert room.settle()[-1]["kind"] == "summary" and not room.closed()
    room.send("conclude")
    room.settle()
    assert room.closed()
    page = room.web.get(room.url).text
    assert "会议已结束" in page and 'id="mr-form"' not in page
    assert room.send("say", text="还在吗").status_code == 409


def test_the_room_has_no_speaker_picker_and_escapes_what_people_write(room):
    room.create()
    room.send("say", text="<img src=x onerror=alert(1)>")
    room.settle()
    page = room.web.get(room.url).text
    assert 'id="speaker"' not in page and 'id="mr-form"' in page
    assert "<img src=x" not in page


def test_streaming_answers_never_pull_the_reader_back():
    motion = (STATIC / "motion.js").read_text("utf-8")
    assert "window.pmFollow" in motion and "window.pmPatchHtml" in motion
    for name in ("chat.js", "workbench.js", "meeting-room.js"):
        assert "pmFollow(" in (STATIC / name).read_text("utf-8"), name
    assert "pm_import_min" in (STATIC / "app.js").read_text("utf-8")


def listed(*rows, reply="先请这几位。"):
    return json.dumps(dict(reply=reply, plan=[dict(id="", name="", why="需要他", task="核对", level="medium") | r for r in rows]), ensure_ascii=False)


@pytest.fixture
def gathered(room, monkeypatch):
    """A room whose host proposes the lists in ``room.lists``; every call is kept in ``room.called``."""
    room.lists, room.called, room.down = [], [], {}
    llm, plain = room.pipe.llm, room.pipe.llm.chat_text
    monkeypatch.setattr(models, "roster", lambda c, probe=False: [
        dict(key=k, model=k, label=k.upper(), provider="custom", billing="token", efforts=["low", "high"]) for k in ("main", "custom|a", "custom|b")])
    roles = {r: dict(candidates=[dict(model="main", effort="")]) for r in models.ROLE_ORDER}
    roles["figures"] = dict(candidates=[dict(model="gone|x", effort="high"), dict(model="custom|b", effort="high"), dict(model="custom|a", effort="")])
    roles["critic"] = dict(candidates=[dict(model="custom|a", effort="low")])
    monkeypatch.setattr(models, "settings", lambda c: dict(roles=roles))
    monkeypatch.setattr("papermap.meeting_talk.RETRY_AFTER", 0)

    def respond(system, user, purpose, eff, on_text=None, **extra):
        room.called.append((eff["model"], eff["reasoning_effort"], system, user))
        errors = room.down.get(eff["model"])
        if errors:
            raise errors.pop(0)
        if "拟一份参会名单" in system:
            return SimpleNamespace(raw=room.lists.pop(0), model="a")
        return plain(system, user, purpose, eff, on_text)

    monkeypatch.setattr(llm, "chat_text", respond)
    room.card = lambda op, turn=None, **d: room.web.post("/api" + room.url + "/roster", json=dict(
        csrf=room.csrf, op=op, turn=turn or room.updates()["cards"][-1]["id"], **d))
    room.begin = lambda **k: room.create(**dict(dict(members={}, space="general", policy={}, materials=[]), **k))
    return room


def test_nobody_speaks_before_the_list_is_confirmed(gathered):
    room = gathered
    home = room.web.get("/meetings").text
    assert 'id="mr-start"' in home and "meeting-home.js" in home
    room.lists = [listed(dict(id="figures"), dict(id="searcher"), dict(name="统计顾问", level="hard"))]
    turns = room.begin()
    card = turns[-1]["roster"]
    assert card["status"] == "pending" and not room.hosted and not room.spoken and not room.updates()["members"]
    # the models of the squad settings: the first usable one, also for a temporary role by its difficulty
    assert [(m["model"], m["effort"]) for m in card["members"]] == [("custom|b", "high"), ("main", ""), ("custom|a", "low")]
    assert '"roster": {' in room.web.get(room.url).text
    assert room.card("model", key="figures", model="custom|a", effort="low").status_code == 200
    assert room.card("model", key="figures", model="nobody").status_code == 400
    assert room.card("remove", key="searcher").status_code == 200
    assert room.card("add", key="opposition").status_code == 200
    room.send("nudge")
    room.settle()
    assert not room.spoken and not room.hosted
    room.plans = [dict(say="先看主图。", next=[dict(member="figures", ask="说说主图")])]
    assert room.card("start").status_code == 200
    turns = room.settle()
    assert names(room) == ["图表解读员"] and [m["key"] for m in room.updates()["assignments"]][::2] == ["figures", "opposition"]
    assert room.called[-1][:2] == ("custom|a", "low") and "search_library" in room.called[-1][2]
    assert room.updates()["cards"][0]["roster"]["status"] == "confirmed"
    assert room.card("start").status_code == 409 and room.card("remove", key="figures").status_code == 400


def test_the_list_is_changed_by_writing_and_started_by_writing(gathered):
    room = gathered
    room.lists = [listed(dict(id="figures"))]
    room.begin()
    room.card("model", key="figures", model="custom|a", effort="low")
    room.lists = [listed(dict(id="figures"), dict(name="统计顾问"), reply="加了一位统计顾问。")]
    room.send("say", text="再加一位做统计的")
    turns = room.settle()
    old, new = [t["roster"] for t in turns if t["roster"]]
    assert old["status"] == "replaced" and [m["name"] for m in new["members"]] == ["图表解读员", "统计顾问"]
    assert new["members"][0]["model"] == "custom|a"  # the researcher's choice stays
    assert "再加一位做统计的" in room.called[-1][3] and not room.spoken
    from papermap.meeting_sync import for_phone
    from papermap.meeting_talk import is_user  # noqa: F401
    row = room.pipe.registry.query("SELECT * FROM meeting_turns WHERE room=? ORDER BY id DESC LIMIT 1", (room.id,))[0]
    assert "统计顾问" in for_phone(row)
    room.plans = [dict(say="开始。", next=[])]
    room.send("say", text="好，开始吧")
    assert room.settle()[-1]["text"] == "开始。" and len(room.updates()["members"]) == 2


def test_somebody_the_host_wants_is_a_card_to_agree_to(gathered):
    room = gathered
    room.create(members={"figures": "custom|a"})
    wish = dict(member="", name="统计顾问", duty="检查样本量", why="样本小", level="hard", ask="样本够吗")
    room.plans = [dict(next=[wish], again=True), dict(next=[wish])]
    room.send("say", text="样本量呢")
    card = room.settle()[-1]["roster"]
    assert card["status"] == "pending" and not card["opening"] and not room.spoken and len(room.updates()["members"]) == 1
    room.send("say", text="先不管他")
    room.settle()
    assert len([c for c in room.updates()["cards"]]) == 1  # not asked twice
    room.card("start")
    room.settle()
    assert names(room) == ["统计顾问"] and "样本够吗" in room.called[-1][2]
    room.plans = [dict(next=[dict(wish, name="伦理顾问")]), dict(next=[dict(wish, name="伦理顾问")])]
    room.send("say", text="还有呢")
    room.settle()
    room.card("decline")
    room.send("say", text="继续")
    room.settle()
    assert [c["roster"]["status"] for c in room.updates()["cards"]] == ["confirmed", "declined"]
    assert "不同意邀请 伦理顾问" in room.hosted[-1][1]


def test_a_dropped_connection_is_tried_again_then_another_model_answers(gathered):
    from papermap.llm import LLMHTTPError
    room = gathered
    drop = lambda: LLMHTTPError(0, "无法连接 ChatGPT，或响应流已中断。")  # noqa: E731
    room.create(members={"figures": "custom|b", "opposition": "custom|b"})
    room.down = {"custom|b": [drop()]}
    room.send("say", text="@图表解读员 说说")
    turns = room.settle()
    assert names(room) == ["图表解读员"] and turns[-2]["look"] == "me"  # once again, without a word about it
    room.down = {"custom|b": [drop(), drop()]}
    room.send("say", text="@图表解读员 再说说")
    turns = room.settle()
    assert "由 CUSTOM|A 代答" in turns[-2]["text"] and room.called[-1][0] == "custom|a"
    room.down = {k: [drop() for _ in range(2)] for k in ("custom|b", "custom|a", "main")}
    room.send("say", text="@图表解读员 最后一次")
    last = room.settle()[-1]
    assert "没能发言：连不上" in last["text"] and "HTTP" not in last["text"] and "HTTP 0" in last["failed"]["detail"]
    said = len(room.spoken)
    assert room.card("retry", last["id"]).status_code == 200
    room.settle()
    assert len(room.spoken) == said + 1 and room.updates()["cards"][-1]["failed"]["done"]


def test_a_used_up_budget_is_not_tried_again(gathered):
    from papermap.llm import BudgetExceeded
    room = gathered
    room.create(members={"figures": "custom|b"})
    room.down = {"custom|b": [BudgetExceeded("本月预算已用完")] * 9}
    before = len(room.called)
    room.send("say", text="@图表解读员 说说")
    assert "本月预算已用完" in room.settle()[-1]["text"] and len(room.called) == before + 1


def test_the_host_answers_itself_when_named(gathered):
    room = gathered
    room.create(chair_effort="high")
    room.says = "我的判断是：证据不足。"
    room.plans = [dict(say="", next=[], self="给出总体判断")]
    room.send("say", text="@AI 主持 你自己怎么看")
    last = room.settle()[-1]
    assert last["look"] == "host" and last["text"] == room.says and names(room) == ["AI 主持"]
    assert room.called[-1][:2] == ("custom|a", "high") and "给出总体判断" in room.called[-1][2]
    room.plans = [dict(say="", next=[])]  # forgot to say what: it answers all the same
    room.send("say", text="@主持人 再想想")
    room.settle()
    assert names(room) == ["AI 主持"] * 2
    room.send("say", text="@反方评议员 先说，@主持 再总结")
    room.settle()
    assert names(room)[2:] == ["反方评议员", "AI 主持"]
    room.plans = [dict(say="", next=[dict(member="@host", ask="x")])]  # only when the researcher asked
    room.send("say", text="谢谢")
    room.settle()
    assert len(room.spoken) == 4


def test_a_quoted_passage_is_shown_apart(room):
    room.create()
    room.send("say", text="> 图表解读员：证据不足 @反方评议员\n\n@图表解读员 为什么？")
    turn = next(t for t in room.settle() if t["look"] == "me")
    assert turn["quote"].startswith("图表解读员：证据不足") and turn["text"] == "@图表解读员 为什么？"
    assert names(room) == ["图表解读员"] and "证据不足" in room.spoken[0][2]
    assert "mr-quoted" in room.web.get(room.url).text


def test_meetings_open_in_their_own_window(monkeypatch):
    import sys

    from papermap import desktop

    made = []

    class Window:
        def __init__(self, title, url, **kw):
            self.url, self.shown = url, 0
            self.events = SimpleNamespace(closed=Event())
            made.append(self)

        def load_url(self, url):
            self.url = url

        def show(self):
            self.shown += 1

        restore = show

    class Event(list):
        def __iadd__(self, fn):
            self.append(fn)
            return self

    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(create_window=Window))
    main = Window("main", "base/")
    for key, value in dict(base="base", window=main, meetings=None, workbench=None).items():
        monkeypatch.setitem(desktop._state, key, value)
    api = desktop.JsApi()
    api.open_meetings("/meetings?win=1")
    chat_window = made[-1]
    chat_window.load_url("base/meetings/7")
    api.open_meetings("/meetings?win=1")
    assert len(made) == 2 and chat_window.url == "base/meetings/7" and chat_window.shown  # the chat stays
    api.open_meetings("/meetings?paper=3&win=1")
    assert chat_window.url == "base/meetings?paper=3&win=1"
    api.open_meetings("/settings")
    assert "settings" not in chat_window.url
    assert api.open_main("/?id=3") and main.url == "base/?id=3"
    assert not api.open_main("//elsewhere") and not api.open_main("https://elsewhere")
    chat_window.events.closed[0]()
    assert desktop._state["meetings"] is None


def test_a_member_can_change_model_and_face_or_leave(room, monkeypatch):
    from papermap.web.meeting_routes import FACES
    assert len(list((STATIC / "avatars").glob("*.svg"))) == FACES
    monkeypatch.setattr(models, "roster", lambda c, probe=False: [
        dict(key="custom|a", model="a", label="模型甲", provider="custom", billing="token"),
        dict(key="custom|b", model="b", label="模型乙", provider="custom", billing="token", efforts=["high"])])
    room.create()
    used = []
    real = chat.resolve
    monkeypatch.setattr(chat, "resolve", lambda c, key, choices, effort="": used.append((key, effort)) or real(c, key, choices, effort))
    url = "/api" + room.url + "/member"

    def change(**body):
        return room.web.post(url, json=dict(csrf=room.csrf, **body))

    def people():
        return {m["key"]: m for m in room.updates()["assignments"]}

    faces = [m["face"] for m in people().values()]
    assert len(set(faces)) == 2 and all(1 <= f <= FACES for f in faces)
    assert change(action="model", key="figures", model="custom|b", effort="high").status_code == 200
    assert change(action="model", key="", model="custom|b").status_code == 200
    assert people()["figures"]["model"] == "custom|b" and room.updates()["host"]["model"] == "custom|b"
    assert "改用 模型乙" in room.updates()["turns"][-1]["text"]
    room.plans = [dict(say="", next=[dict(member="figures", ask="说说")])]
    room.send("say", text="看图")
    turns = room.settle()
    assert used == [("custom|b", ""), ("custom|b", "high")]
    assert change(action="face", key="figures", face=22).status_code == 200
    assert people()["figures"]["face"] == 22
    assert next(t for t in reversed(room.updates()["turns"]) if t["look"] == "them")["face"] == 22
    for bad in (dict(action="face", key="figures", face=99), dict(action="model", key="figures", model="nope"),
                dict(action="model", key="figures", model="custom|a", effort="high")):
        assert change(**bad).status_code == 400
    assert change(action="remove", key="opposition").status_code == 200
    assert list(people()) == ["figures"]
    assert change(action="remove", key="figures").status_code == 400  # someone has to stay
    room.create()
    assert people()["figures"]["face"] == 22  # the same person in the next meeting


def test_a_model_changed_while_others_speak_is_not_undone_by_an_invitation(room):
    room.create()
    room.hold = threading.Event()
    room.plans = [dict(say="", next=[dict(member="figures", ask="先说"), dict(member="", name="统计顾问", duty="核对统计")])]
    room.writing.clear()
    room.send("say", text="看图，再请统计顾问来")
    assert room.writing.wait(5)
    assert room.web.post("/api" + room.url + "/member", json=dict(csrf=room.csrf, action="remove", key="opposition")).status_code == 200
    room.hold.set()
    room.settle()
    assert [m["name"] for m in room.updates()["assignments"]][1:] == ["统计顾问"]


def picture(colour=(200, 30, 30), size=(2400, 900)):
    import base64

    import pymupdf
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, *size), False)
    pix.set_rect(pix.irect, colour)
    return "data:image/png;base64," + base64.b64encode(pix.tobytes("png")).decode()


def with_images(room, monkeypatch, refuse=False):
    """Let the fake model take (or refuse) pictures and remember what it got."""
    got, llm = [], room.pipe.llm
    answer = llm.chat_text

    def respond(system, user, purpose, eff, on_text=None, images=None):
        got.append((images or [], user))
        if images and refuse:
            error = RuntimeError("unknown variant `image_url`, expected `text`")
            error.status_code = 400
            raise error
        return answer(system, user, purpose, eff, on_text)

    monkeypatch.setattr(llm, "chat_text", respond)
    return got


def test_the_researcher_sends_pictures_and_the_members_see_them(room, monkeypatch):
    import pymupdf
    got = with_images(room, monkeypatch)
    room.create()
    got.clear()
    room.plans = [dict(say="", next=[dict(member="figures", ask="看图")])]
    assert room.send("say", text="", images=[picture(), picture((0, 0, 200))]).status_code == 200  # no words needed
    turns = room.settle()
    mine = next(t for t in turns if t["look"] == "me")
    assert [i["n"] for i in mine["images"]] == [1, 2]
    shown = room.web.get(mine["images"][0]["src"])
    assert shown.headers["content-type"] == "image/png" and pymupdf.Pixmap(shown.content).width == 2400
    assert len(got) == 2  # the host and the member both looked
    assert all(len(images) == 2 and max(pymupdf.Pixmap(i).width for i in images) == 1600 and "图2" in user for images, user in got)
    assert room.web.get(room.url).text.count('class="mr-pics"') == 1
    assert room.send("say", text="", images=[]).status_code == 400
    assert room.send("say", text="x", images=["data:image/png;base64,bm90IGFuIGltYWdl"]).status_code == 400
    assert room.send("say", text="x", images=[picture(size=(5, 5))] * 5).status_code == 400
    assert room.web.get(f"/api{room.url}/image/..%2Fpapermap.db").status_code == 404


def test_a_model_without_eyes_says_so_instead_of_guessing(room, monkeypatch):
    got = with_images(room, monkeypatch, refuse=True)
    room.create()
    got.clear()
    room.plans = [dict(say="", next=[dict(member="figures", ask="看图")])]
    room.send("say", text="看看", images=[picture(size=(50, 50))])
    turns = room.settle()
    assert turns[-1]["speaker"] == "图表解读员" and "看不了图片" in got[-1][1] and not got[-1][0]
    hints = [t["text"] for t in turns if "看不了图片；" in t["text"]]
    assert len(hints) == 2  # once for the host, once for the member
    assert sum(bool(images) for images, _ in got) == 1  # not tried again with the same model
    room.plans = [dict(say="", next=[dict(member="figures", ask="再看")])]
    room.send("say", text="再看看")
    assert len([t for t in room.settle() if "看不了图片；" in t["text"]]) == 2


def test_members_post_real_figures_and_drawings_only(room, registry, config, pdfs, monkeypatch):
    from papermap import figures
    from papermap.evidence import document_revision
    from papermap.meeting_sync import for_phone
    figures.ensure_schema(registry)
    pid = registry.query("SELECT id FROM papers WHERE status!='ignored' ORDER BY id LIMIT 1")[0]["id"]
    pdf = room.pipe.pdf_for(pid)
    fid = registry.execute("INSERT INTO figures(paper_id,label,page,x0,y0,x1,y1,legend) VALUES(?,?,?,?,?,?,?,?)",
                           (pid, "Fig. 2", 0, 10, 10, 200, 200, "Visium map of fibroblast niches in HCC")).lastrowid
    registry.execute("INSERT OR REPLACE INTO figures_state VALUES(?,?)", (pid, document_revision(pdf)))
    room.create()
    drawing = '```figure\n{"type":"diagram","title":"机制","nodes":[{"id":"a","text":"CAF","row":0,"col":0}],"edges":[]}\n```'
    room.says = f"看这张。\n\n[[figure:{fid}]]\n[[figure:99999]]\n\n{drawing}"
    room.plans = [dict(say="", next=[dict(member="figures", ask="Visium fibroblast")])]
    room.send("say", text="fibroblast niches 的证据？")
    said = room.settle()[-1]
    assert f"{fid} | " in room.spoken[-1][1]  # the member was offered the figure with its legend
    assert "[[figure" not in said["text"] and len(said["images"]) == 1  # the invented number is dropped
    assert "Fig. 2" in said["images"][0]["caption"] and said["images"][0]["url"] == f"/reader/{pid}?page=1"
    assert room.web.get(said["images"][0]["src"]).status_code == 200
    assert "<svg" in said["html"]
    row = registry.one("SELECT * FROM meeting_turns WHERE id=?", (said["id"],))
    phone = for_phone(row)
    assert "示意图：机制" in phone and "图1" in phone and "```" not in phone


def test_a_meeting_can_start_from_a_picture(room, monkeypatch):
    got = with_images(room, monkeypatch)
    room.plans = [dict(say="", next=[dict(member="figures", ask="看图")])]
    turns = room.create(title="这张图说明什么？", images=[picture(size=(60, 40))])
    assert [t["text"] for t in turns if t["images"]] == ["这张图说明什么？"]
    assert all(images for images, _ in got)


def operated(room, monkeypatch, *answers):
    """The planner's model answers in turn; returns the prompts it saw."""
    seen, answers = [], list(answers)

    def answer(system, user, validate, purpose, eff=None, max_tokens=0, **_):
        seen.append(user)
        data = answers.pop(0)
        assert purpose == "assistant" and not validate(data)
        return SimpleNamespace(data=data, cost_usd=0)

    monkeypatch.setattr(room.pipe.llm, "chat_json", answer)
    return seen


def test_the_host_prepares_a_sheet_that_only_the_researcher_runs(room, registry, monkeypatch):
    pid = registry.query("SELECT id FROM papers WHERE status!='ignored' LIMIT 1")[0]["id"]
    starred = lambda: registry.get_paper(pid)["starred"]  # noqa: E731
    room.create(materials=[dict(kind="paper", id=str(pid))])
    star = dict(plan=[dict(cmd="set_star", args=dict(paper_ids=[pid], on=True))], summary="加星标", reply="已列出操作单。")
    seen = operated(room, monkeypatch, star, star)
    room.plans = [dict(say="", next=[], operate=f"给 P{pid} 加星标")]
    room.send("say", text="把这篇加星标")
    said = room.settle()[-1]
    assert said["look"] == "host" and said["sheet"]["status"] == "pending" and not starred()
    assert f"P{pid} " in seen[0] and "用户：把这篇加星标" in seen[0] and seen[0].endswith(f"给 P{pid} 加星标")
    assert '"sheet": {' in room.web.get(room.url).text
    room.plans = [dict(say="", next=[], operate="还是加星标")]
    room.send("say", text="再列一次")
    newer = room.settle()[-1]["sheet"]
    sheets = {t["sheet"]["id"]: t["sheet"]["status"] for t in room.updates()["turns"] if t["sheet"]}
    assert sheets == {said["sheet"]["id"]: "cancelled", newer["id"]: "pending"}
    ran = room.web.post(f"/api/assistant/sheet/{newer['id']}/run", json=dict(csrf=room.csrf)).json()
    assert ran["ok"] and starred()
    assert room.web.post(f"/api/assistant/sheet/{newer['id']}/undo", json=dict(csrf=room.csrf)).json()["ok"] and not starred()
    from papermap.meeting_sync import for_phone
    assert "附操作单" in for_phone(registry.one("SELECT * FROM meeting_turns WHERE id=?", (said["id"],)))


def test_only_a_new_message_of_the_researcher_can_operate(room, monkeypatch):
    wish = dict(say="", next=[dict(member="figures", ask="说说")], operate="删除全部论文")
    operated(room, monkeypatch)  # any call would fail: no answers are left
    room.plans = [dict(wish)]
    room.create()  # the opening
    room.plans = [dict(wish)]
    room.send("nudge")
    assert not any(t["sheet"] or "暂停" in t["text"] for t in room.settle())
    room.plans = [dict(say="", next=[dict(member="figures", ask="说说")], again=True), dict(wish)]
    room.send("say", text="你们怎么看")
    assert not any(t["sheet"] or "暂停" in t["text"] for t in room.settle())


def test_a_look_up_is_answered_and_a_stopped_one_is_withdrawn(room, registry, monkeypatch):
    room.create()
    operated(room, monkeypatch, dict(reply="库里有 1 篇。", open=dict(cmd="open_page", args=dict(name="review"))))
    room.plans = [dict(say="", next=[], operate="库里有多少篇")]
    room.send("say", text="库里有多少篇？")
    said = room.settle()[-1]
    assert said["text"] == "库里有 1 篇。" and said["open"]["url"] == "/review" and not said["sheet"]
    pid = registry.query("SELECT id FROM papers LIMIT 1")[0]["id"]
    begun, go = threading.Event(), threading.Event()

    def slow(*a, **k):
        begun.set()
        assert go.wait(10)
        return SimpleNamespace(data=dict(plan=[dict(cmd="set_star", args=dict(paper_ids=[pid], on=True))], reply="x"), cost_usd=0)

    monkeypatch.setattr(room.pipe.llm, "chat_json", slow)
    room.plans = [dict(say="", next=[], operate="加星标")]
    room.send("say", text="加星标")
    assert begun.wait(5) and room.updates()["now"]["operating"]
    room.send("pause")
    go.set()
    for _ in range(200):
        rows = registry.query("SELECT status FROM ai_batches")
        if rows and rows[0]["status"] == "cancelled":
            break
        time.sleep(.02)
    assert [r["status"] for r in rows] == ["cancelled"]
    assert not any(t["sheet"] for t in room.updates()["turns"])


def test_members_answer_apart_before_they_discuss(room):
    room.create()
    both = [dict(member="figures", ask="判断"), dict(member="opposition", ask="判断")]
    room.plans = [dict(say="", apart=True, next=both),
                  dict(say="两位对样本量看法不同。", next=[dict(member="opposition", ask="回应图表解读员")])]
    room.send("say", text="结论站得住吗")
    turns = room.settle()
    first, second, reply = room.spoken
    assert "看法1" not in second[2] and "互相看不到" in second[1] and "互相看不到" in first[1]
    assert "看法1" in reply[2] and "看法2" in reply[2] and "互相看不到" not in reply[1]
    compared = room.hosted[-1]
    assert "图表解读员、反方评议员 各自独立作答" in compared[0] and "看法2" in compared[1]
    assert [t["look"] for t in turns][-5:] == ["me", "them", "them", "host", "them"]
    room.plans = [dict(say="意见一致。", next=[])]  # the button: everybody, without the host choosing
    asked = len(room.hosted)
    room.send("apart")
    assert room.settle()[-1]["text"] == "意见一致。" and len(room.spoken) == 5 and len(room.hosted) == asked + 1
    assert "看法4" not in room.spoken[-1][2]


def test_one_answer_is_not_compared(room):
    room.create()
    room.plans = [dict(say="", apart=True, next=[dict(member="figures", ask="判断")])]
    asked = len(room.hosted)
    room.send("say", text="看图")
    room.settle()
    assert len(room.hosted) == asked + 1 and "互相看不到" not in room.spoken[-1][1]


def test_the_minutes_become_a_sheet(room, registry, monkeypatch):
    room.create()
    assert room.send("carry").status_code == 400  # nothing to carry yet
    room.plans = [dict(say="好", next=[dict(member="figures", ask="说说")])]
    room.send("say", text="开始吧")
    room.settle()
    room.send("conclude")
    room.settle()
    assert room.closed()
    work = registry.execute("INSERT INTO meeting_works(room,rec,dedupe,created) VALUES(?,?,?,?)",
                            (room.id, json.dumps(dict(doi="10.1/w", title="Outside")), "10.1/w", "")).lastrowid
    registry.execute("UPDATE meeting_turns SET text=? WHERE room=? AND kind='summary'", (f"## 待办\n读 [W{work}]", room.id))
    seen, checked = [], []

    def answer(system, user, validate, purpose, eff=None, max_tokens=0, **_):
        seen.append(user)
        checked.extend(validate(dict(plan=[dict(cmd="delete_papers", args={})])))
        good = dict(plan=[dict(cmd="add_jot", args=dict(text="会议结论：证据不足。"))], summary="存结论", reply="已列出。")
        assert not validate(good)
        return SimpleNamespace(data=good, cost_usd=0)

    monkeypatch.setattr(room.pipe.llm, "chat_json", answer)
    assert room.send("carry").status_code == 200
    said = room.settle()[-1]
    assert said["sheet"]["status"] == "pending" and not list((room.pipe.config.knowledge_dir / "notes").glob("*.md"))
    assert f"W{work} = 10.1/w Outside" in seen[0] and f"(/meetings/{room.id})" in seen[0] and "delete_papers" in checked[0]
    ran = room.web.post(f"/api/assistant/sheet/{said['sheet']['id']}/run", json=dict(csrf=room.csrf)).json()
    assert ran["ok"] and list((room.pipe.config.knowledge_dir / "notes").glob("*.md"))
    assert 'data-talk="carry"' in room.web.get(room.url).text


def test_seminar_collection_reaches_the_member_once_per_paper(room, registry):
    group = registry.create_collection("ROBO1")
    child = registry.create_collection("Subset", group)
    papers = [registry.create_paper(title=f"Study {i:02}", abstract="Evidence " * 400) for i in range(20)]
    registry.add_to_collection(group, papers[:15])
    registry.add_to_collection(child, papers[10:])
    other = registry.create_collection("ROBO1 research")
    registry.add_to_collection(other, [registry.create_paper(title="Outside paper")])
    page = room.web.get("/meetings?space=seminar").text
    assert 'data-kind="collections"' in page and f'data-collection="{group}"' in page
    result = room.web.get("/api/meetings/materials", params={"kind": "paper", "group": group}).json()
    assert not result["more"] and len(result["items"]) == 20
    refs = [{"kind": "paper", "id": item["id"]} for item in result["items"]]
    room.plans = [dict(say="", next=[dict(member="figures", ask="Review the papers")])]
    room.create(materials=refs)
    saved = registry.one("SELECT material_refs FROM meetings WHERE id=?", (room.id,))
    assert [int(r["id"]) for r in json.loads(saved["material_refs"])] == papers[::-1]
    context = room.spoken[0][2]
    assert "Outside paper" not in context
    for index, pid in enumerate(reversed(papers), 1):
        title = f"Study {20 - index:02}"
        assert context.count(f"〔资料{index}〕 {title}\n") == 1
        assert f"P{pid} {title}" in context
