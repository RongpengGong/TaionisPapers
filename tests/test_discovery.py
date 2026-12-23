"""Parity, concurrency and result bounds for the research discovery index."""
import random
import sqlite3

import pytest

from papermap import discovery, native_core, projects, search, tracking
from papermap.registry import Registry

from .test_ranked_search import _seed


def test_native_matches_reference_when_available(monkeypatch):
    monkeypatch.delenv("PAPERMAP_DISABLE_NATIVE", raising=False)
    core = native_core.engine()
    if not core:
        pytest.skip("Optional native engine")
    rand = random.Random(1603)
    titles = [(i, "".join(rand.choices("细胞AZ01aKİςõß<:()😄", k=rand.randint(0, 900)))) for i in range(500)]
    expected = [(pid, discovery._tag(discovery.title_key(title))) for pid, title in titles]
    assert discovery._tags(titles) == expected
    candidates = [(i, i % 7, i % 3, i % 2 == 0, rand.random()*11) for i in range(1, 2000, 2)]
    matches = sorted((i, j, j % 3 == 2) for i in range(1, 2000) for j in range(i % 15) for _ in range(3))
    assert core.discovery_scores(candidates, matches) == discovery._fallback(candidates, matches)


def test_dirty_on_insert_rename_and_delete(registry):
    db = registry
    a = db.create_paper(title="A paper", doi="10.1234/TEST", openalex_id="W7")
    first = discovery.refresh(db)
    assert first == 1 and discovery.refresh(db) == 0
    dois, oa, titles = discovery.library_keys(db)
    assert "10.1234/test" in dois and "W7" in oa and "apaper" in titles
    assert ({"W7", "W9"} & oa) == {"W7"}
    db.execute("UPDATE papers SET title=title WHERE id=?", (a,))
    assert discovery.refresh(db) == 0
    other = Registry(db.db_path)
    try:
        other.execute("UPDATE papers SET title='B paper',trial=1 WHERE id=?", (a,))
        assert "apaper" not in titles and "bpaper" in titles and "W7" not in oa
        assert discovery.refresh(db) == 1 and discovery.refresh(db) == 0
        # Simulate a fingerprint collision. The final string check must not suppress a new record.
        other.execute("UPDATE tracking_title_tags SET tag=? WHERE paper_id=?", (discovery._tag("different"), a))
        assert "different" not in titles
        other.execute("DELETE FROM papers WHERE id=?", (a,))
        assert not db.one("SELECT 1 FROM tracking_title_tags")
        other.create_paper(title="New title")
        assert discovery.refresh(db) == 1 and "newtitle" in titles
    finally:
        other.close()


def test_batched_score_only_writes_changes(registry):
    db = registry
    tracking.ensure_schema(db)
    with db.transaction() as con:
        con.execute("INSERT INTO track_watches(id,kind,ref,label,created_at) VALUES(1,'field','1','Demo','t')")
        con.executemany("INSERT INTO track_candidates(title,title_key,pub_date,created_at,updated_at) "
                        "VALUES(?,?,'invalid','t','t')", ((str(i), str(i)) for i in range(1600)))
        con.executemany("INSERT INTO track_hits(candidate_id,watch_id,source,found_at) VALUES (?,1,?,'t')",
                        ((i+1, src) for i in range(1600) for src in ("pubmed", "europepmc")))
    tracking.rescore(db)
    assert db.one("SELECT count(*) FROM track_candidates WHERE score=2")[0] == 1600
    db.execute("UPDATE track_candidates SET model_score=0.25 WHERE id=2")
    token = db.conn.total_changes
    tracking.rescore(db, [1, 2, 2])
    tracking.rescore(db)
    assert db.one("SELECT score FROM track_candidates WHERE id=2")[0] == 2.25
    assert db.conn.total_changes == token + 1


def test_project_page_is_bounded_even_with_large_scope(config, registry):
    db = registry
    p = projects.create(db, "Large project")
    with db.transaction() as con:
        con.executemany("INSERT INTO papers(id,title,created_at,updated_at) VALUES(?,?,'t','t')",
                        ((i, str(i)) for i in range(1, 3501)))
        con.executemany("INSERT INTO project_links VALUES(?,'paper',?,'t')",
                        ((p, str(i)) for i in range(1, 3501)))
    data = projects.overview(config, db, p, page=2)
    assert data["paper_count"] == 3500 and len(data["own_papers"]) == len(data["papers"]) == 60
    assert data["papers"][0]["id"] == 3440 and data["pages"] == 59
    assert len(projects.overview(config, db, p, page=50000)["papers"]) == 20


def test_large_paper_scope_works_above_sqlite_variable_limit(monkeypatch, registry):
    a, b, _ = _seed(registry, 140)
    selected = [a, *range(1001, 101001)]
    for disabled in ("0", "1"):
        monkeypatch.setenv("PAPERMAP_DISABLE_NATIVE", disabled)
        before = search.search(registry, "spatial", paper_ids=[a], offset=2, limit=8)
        if hasattr(registry.conn, "setlimit"):
            registry.conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 999)
        after = search.search(registry, "spatial", paper_ids=selected, offset=2, limit=8)
        assert before and before == after and all(hit["paper_id"] != b for hit in after)
