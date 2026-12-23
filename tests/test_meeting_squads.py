"""Squads live in the meeting room: one sidebar entry, one start box, one list of conversations."""

import re

from papermap import remote_web
from papermap.squad import store

from .test_squad import _token, check_script, lib, use  # noqa: F401 - fixture


def test_squads_are_part_of_the_meeting_room(lib, registry):  # noqa: F811
    web, pipe, pid, qid = lib
    use(pipe, check_script(pid, qid))
    side = web.get("/meetings").text.split('class="sidebar"')[1].split("</aside>")[0]
    assert 'href="/meetings"' in side and 'href="/squads"' not in side
    home = web.get("/meetings?way=squad&topic=%22CAF%22%20niches").text
    assert 'value="squad"' in home and 'data-topic="&#34;CAF&#34; niches"' in home
    assert f'name="question" value="{qid}"' in home and '<option value="check"' in home
    assert re.search(r'<option value="triage"[^>]* disabled', home)  # no new candidates here
    r = web.post("/api/squads/start", json={"csrf": _token(web), "template": "check", "question_ids": [qid], "cap_usd": 0}).json()
    assert r["ok"]
    pipe_run = store.get_run(registry, r["id"])
    for page in ("/meetings", r["url"]):
        html = web.get(page).text
        assert f'href="/squad/{r["id"]}"' in html and pipe_run["title"] in html
    run = web.get(r["url"]).text
    assert 'class="mr-chat on"' in run and 'href="/squads/settings"' in run
    assert re.search(r'class="active"[^>]*href="/meetings"|href="/meetings"[^>]*class="active', run)
    phone = {remote_web.HEADER: remote_web.SECRET, remote_web.MEMBER_HEADER: remote_web.MEMBER_SECRET}
    assert "mr-squad" not in web.get(r["url"], headers=phone).text


def test_conversations_are_deleted_from_the_list_and_come_back(lib, registry):  # noqa: F811
    web, pipe, pid, qid = lib
    use(pipe, check_script(pid, qid))
    csrf = _token(web)
    run = web.post("/api/squads/start", json={"csrf": csrf, "template": "check", "question_ids": [qid], "cap_usd": 0}).json()["id"]
    room = registry.execute("INSERT INTO meetings(title,source,members,created,space,sync_id) VALUES('旧会议','','[]','2026-12-17','seminar','x')").lastrowid
    phone = {remote_web.HEADER: remote_web.SECRET, remote_web.MEMBER_HEADER: remote_web.MEMBER_SECRET}

    def rows():
        return set(re.findall(r'class="mr-chat[^"]*" data-id="(\d+)"( data-squad)?', web.get("/meetings").text))

    assert rows() == {(str(run), " data-squad"), (str(room), "")} and "meeting-chats.js" in web.get("/meetings").text
    assert web.post(f"/api/squads/{run}/delete", json={"csrf": csrf}, headers=phone).status_code == 403
    assert web.get("/api/meetings/trash", headers=phone).status_code == 403
    assert web.post(f"/api/squads/{run}/delete", json={"csrf": csrf}).json()["ok"]
    assert web.post(f"/api/meetings/{room}/work/delete", json={"csrf": csrf}).json()["ok"]
    assert rows() == set() and store.pending_count(registry) == 0
    assert store.get_run(registry, run)["status"] in ("stopping", "stopped", "done")
    gone = {(r["id"], r["squad"]) for r in web.get("/api/meetings/trash").json()["rows"]}
    assert gone == {(run, True), (room, False)}
    web.post(f"/api/squads/{run}/delete", json={"csrf": csrf, "restore": True})
    web.post(f"/api/meetings/{room}/work/restore", json={"csrf": csrf})
    assert len(rows()) == 2 and web.get("/api/meetings/trash").json()["rows"] == []
