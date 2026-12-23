"""Paper lists are incremental. Exports and comparisons always cover the entire filter."""

import json
import re

from papermap.web.paper_list import PAGE_SIZE, completed_ids, library_page

from .test_web import client


def populate(registry, count):
    with registry.transaction() as con:
        con.executemany("INSERT INTO papers (title, doi, status, created_at, updated_at) VALUES (?, ?, 'done', '', '')",
                        ((f"Article number {n}", f"10.1234/fixture.{n}") for n in range(1, count + 1)))


def ids(html):
    return [int(x) for x in re.findall(r'class="paper-row [^"]*"[^>]*data-id="(\d+)"', html)]


def test_scroll_and_export_beyond_original_cutoff(config, registry):
    web = client(config, registry)
    n = 2011
    populate(registry, n)
    registry.create_paper(title="Hidden", status="ignored")
    registry.create_paper(title="Trial", status="done", trial=1)
    first = web.get("/papers/list").text
    assert len(ids(first)) == PAGE_SIZE
    assert ids(first)[0] == n
    assert f'data-before="{ids(first)[-1]}"' in first

    # A new import above the visible rows must not move any lower cursor.
    registry.create_paper(title="In progress", status="new")
    found = ids(first)
    while len(found) < n:
        batch = ids(web.get("/papers/list", params={"before": found[-1]}).text)
        assert batch and len(batch) <= PAGE_SIZE
        found += batch
    assert found == list(range(n, 0, -1))
    assert completed_ids(registry, "") == found
    for fmt, marker in [("ris", "TY  -"), ("bib", "@article{")]:
        result = web.get("/export." + fmt).text
        assert result.count(marker) == n and "10.1234/fixture.1" in result
        assert "Hidden" not in result and "Trial" not in result
        if fmt == "bib":
            keys = re.findall(r"^@article\{([a-z0-9]+),", result, re.M)
            assert len(set(keys)) == n
            assert keys[27] == keys[0] + "aa"
    assert web.get("/export.ris?ids=1,3").text.count("TY  -") == 2


def test_old_link_and_both_scroll_directions_in_subgroup(config, registry):
    web = client(config, registry)
    n = PAGE_SIZE * 3 + 5
    populate(registry, n)
    parent = registry.create_collection("Main")
    child = registry.create_collection("Sub", parent)
    registry.add_to_collection(child, list(range(1, n + 1)))
    home = web.get("/", params={"c": parent, "id": 3}).text
    assert ids(home) == [3, 2, 1] and 'class="paper-row selected" href="/?id=3"' in home
    assert 'data-after="3"' in home and 'data-before=' not in home
    assert f'data-list-count>{n}</span>' in home
    params = {"c": parent, "after": 3}
    assert ids(web.get("/papers/list", params=params).text) == list(range(PAGE_SIZE + 3, 3, -1))
    assert web.get("/papers/list?before=1&after=3").status_code == 400
    assert completed_ids(registry, str(parent)) == list(range(n, 0, -1))
    nav = web.get("/papers/navigation", params={"c": child}).text
    assert f'href="/?c={child}"' in nav and "Sub" in nav and 'class="paper-row' not in nav
    assert "<html" not in nav and "import_btn" not in nav
    assert 'data-list-total="0"' in web.get(f"/papers/list?c={child}&q=missing").text


def test_home_and_card_edits_do_not_run_backlink_scan(config, registry, monkeypatch):
    from papermap import notelinks

    web = client(config, registry)
    path = config.knowledge_dir / "papers" / "Example" / "Example.md"
    path.parent.mkdir(parents=True)
    path.write_text("# Example\n\nText", encoding="utf-8")
    pid = registry.create_paper(title="Example", status="done", card_json={},
                                kb_path=path.relative_to(config.knowledge_dir).as_posix())
    path.with_suffix(".translation.json").write_text(json.dumps({"paragraphs": [{"src": "Original", "tr": "Translated"}]}))
    calls = []
    monkeypatch.setattr(notelinks, "backlinks", lambda *args: calls.append(args[-1]) or [])
    html = web.get("/").text
    assert 'data-reading-fragment="translation"' in html and 'data-reading-fragment="backlinks"' in html
    csrf = re.search(r'data-csrf="([^"]+)"', html)[1]
    result = web.post(f"/paper/{pid}/card", json={"csrf": csrf, "text": "# Example\n\nUpdated"}).json()
    assert result["ok"] and "Updated" in result["html"] and not calls
    assert 'data-tr-anchor="0-tr"' in web.get(f"/?id={pid}&tab=translation").text
    assert calls == [pid]


def test_label_lookup_is_limited_to_the_visible_papers(config, registry):
    client(config, registry)
    populate(registry, PAGE_SIZE + 1)
    with registry.transaction() as con:
        fid = con.execute("INSERT INTO fields(slug,name_zh,axis) VALUES ('f','F','method')").lastrowid
        con.execute("INSERT INTO paper_fields(paper_id,field_id,status) SELECT id,?,'accepted' FROM papers", (fid,))
    result = library_page(registry, "", "", "")
    assert len(result["labels"]) == PAGE_SIZE and 1 not in result["labels"]
    assert "abstract" not in result["papers"][0].keys()
    assert set(library_page(registry, "", "", "", before=2)["labels"]) == {1}


def test_filter_counts_follow_group_query_and_zero_results(config, registry):
    web = client(config, registry)
    keep = registry.create_paper(title="A sample", status="done", starred=1, read_status="read")
    registry.create_paper(title="B sample", status="new")
    registry.create_paper(title="C sample", status="ignored")
    registry.create_paper(title="D sample", status="done", trial=1)
    group = registry.create_collection("One")
    registry.add_to_collection(group, [keep])
    assert "全部 (2)" in web.get("/").text
    for url in ("/?c=trial", f"/?c={group}", "/papers/list?q=B"):
        assert "全部 (1)" in web.get(url).text
    html = web.get("/papers/list?q=B&status=done").text
    assert 'data-list-total="0"' in html and 'value="done" selected' in html
    assert "★ 星标 (0)" in html and "已读 (0)" in html
    assert "全部 (2)" in web.get("/papers/list?status=ignored").text


def test_jump_to_index_and_selection_share_the_exact_filter(config, registry):
    web = client(config, registry)
    populate(registry, PAGE_SIZE * 8 + 5)
    registry.execute("UPDATE papers SET starred=1 WHERE id % 2 = 1")
    registry.execute("UPDATE papers SET trial=1 WHERE id % 5 = 0")
    registry.execute("UPDATE papers SET status='ignored' WHERE id % 11 = 0")
    options = dict(q="number", status="starred")
    visible = [i for i in range(PAGE_SIZE * 8 + 5, 0, -1) if i % 2 and i % 5 and i % 11]
    for start in (0, PAGE_SIZE + 13, len(visible) - 6, len(visible), len(visible) * 2):
        result = web.get("/papers/list", params=dict(options, start=start))
        assert result.status_code == 200 and ids(result.text) == visible[start:start + PAGE_SIZE]
    near = PAGE_SIZE + 11
    focused = web.get("/papers/list", params=dict(options, focus=visible[near])).text
    assert f'data-start="{near}"' in focused and ids(focused) == visible[near:near + PAGE_SIZE]
    for first, last in ((visible[2], visible[-3]), (visible[-3], visible[2])):
        result = web.get("/papers/selection", params=dict(options, first=first, last=last))
        assert result.json() == list(map(str, visible[2:-2]))
    for missing in (2, 5, 11, 99999):
        assert web.get("/papers/selection", params=dict(options, first=missing, last=visible[0])).json() == []
    assert web.get("/papers/list?start=10&after=30").status_code == 400
    assert web.get("/papers/list?start=-1").status_code == 400
    assert web.get("/papers/list?start=9223372036854775808").status_code == 400
    assert web.get("/papers/selection?first=0&last=2").status_code == 400
    assert web.get("/papers/selection?first=3&last=9223372036854775808").status_code == 400


def test_workspaces_are_scoped_to_library_and_pdf_version(config, registry):
    web = client(config, registry)
    pdf = config.data_dir / "reader.pdf"
    pdf.write_bytes(b"fixture-1")
    pid = registry.create_paper(title="Reader", status="new")
    registry.upsert_file("rev1", str(pdf), pdf.stat().st_size, pdf.stat().st_mtime, pid)
    html = web.get("/", params={"id": pid}).text
    assert re.search(r'data-workspace="[a-f0-9]{20}"', html)
    assert 'data-sidebar-switch' in html and 'data-paper-details' in html
    assert '/static/virtual-list.js' in html and '/static/reading-workspace.js' in html
    key = re.search(r'data-reader-key="([a-f0-9]{24})"', html)[1]
    pdf.write_bytes(b"fixture-2-replaced")
    assert key not in web.get(f"/paper/{pid}/panel").text


def test_large_selection_export_preserves_duplicates_order_and_scope(config, registry, monkeypatch):
    from .test_web import _token

    web = client(config, registry)
    populate(registry, 1207)
    csrf = _token(web)
    requested = [1207, 1, 1207, 5000] + list(range(2, 1207))
    response = web.get("/export.bib", params={"ids": ",".join(map(str, requested))})
    assert response.status_code == 200 and response.text.count("@article{") == 1208
    assert web.post("/export.bib", json={"ids": requested}).status_code == 403
    for bad in ([], "3", [None], [0], [1, True], [2**63]):
        assert web.post("/export.bib", json={"ids": bad, "csrf": csrf}).status_code == 400
    statements, query = [], registry.query

    def trace(sql, *args):
        if "meta_json" in sql:
            statements.append(sql)
        return query(sql, *args)

    monkeypatch.setattr(registry, "query", trace)
    result = web.post("/export.bib", json={"ids": requested, "csrf": csrf})
    assert result.content == response.content and len(statements) == 3
    ris = web.post("/export.ris", json={"ids": requested, "csrf": csrf})
    assert re.findall(r"^TI  - Article number (\d+)", ris.text, re.M) == [str(i) for i in requested if i != 5000]
    assert len(statements) == 6
