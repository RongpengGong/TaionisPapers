"""Parity across Rust/library ownership and source-only compatibility mode."""
from __future__ import annotations

import os
import random
import sqlite3
import struct
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event

import pytest

from papermap import native_core, query, ranking, search, search_aux
from papermap.jobs import JobRunner, NeedsReview
from papermap.registry import Registry

from .test_translation_resume import eventually


@pytest.fixture
def core(monkeypatch):
    monkeypatch.delenv("PAPERMAP_DISABLE_NATIVE", raising=False)
    engine = native_core.engine()
    if not engine:
        pytest.skip("optional Rust library engine is not installed")
    return engine


@pytest.fixture(params=["rust", "python"])
def store(request, tmp_path, monkeypatch):
    if request.param == "rust":
        request.getfixturevalue("core")
    else:
        monkeypatch.setenv("PAPERMAP_DISABLE_NATIVE", "1")
    filename = "资料 #1%.db" if os.name == "nt" else "资料 #1?.db"
    with closing(Registry(tmp_path / filename)) as reg:
        assert bool(reg._core) == (request.param == "rust")
        yield reg


def test_contract_and_scope_validation(core):
    assert native_core.self_test()
    assert core.scope_ids("[]", 1) == b""
    assert core.scope_ids("[-9223372036854775808,0,9223372036854775807]", 3) == struct.pack(
        "=qqq", -(2 ** 63), 0, 2 ** 63 - 1)
    assert core.scope_ids("[1,2,3]", 2) is None
    for invalid in ("[1,1]", "[4,-5]", "[null]", "[0.5]", "5", "[1,]"):
        with pytest.raises(ValueError):
            core.scope_ids(invalid, 10)


def test_same_snapshot_and_failed_commit_unlock(store):
    assert store.one("pragma foreign_keys")[0] == 1
    assert store.one("pragma journal_mode")[0] == "wal"
    store.create_paper(title="A")
    initial = store.library_counts()
    assert initial is store.library_counts()
    with query.open_library(store.db_path) as reader:
        assert reader.one("pragma query_only")[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            reader.conn.execute("DELETE FROM papers")
        reader.conn.rollback()  # end the implicit transaction of the rejected write
        assert reader.library_counts()[0]["n"] == 1
        with pytest.raises(ValueError):
            with store.transaction():
                store.execute("UPDATE papers SET title=?", ("B",))
                assert store.change_token() is None
                assert store.one("SELECT title FROM papers")[0] == "B"
                assert reader.one("SELECT title FROM papers")[0] == "A"
                raise ValueError("simulate edit failure")
        assert store.one("SELECT title FROM papers")[0] == "A"
        store.create_paper(title="C")
        assert reader.library_counts()[0]["n"] == 2
    store.execute("CREATE TABLE fk(pid INTEGER REFERENCES papers(id) DEFERRABLE INITIALLY DEFERRED)")
    with pytest.raises(sqlite3.IntegrityError):
        with store.transaction() as conn:
            conn.execute("INSERT INTO fk VALUES(-1)")
    assert not store.conn.in_transaction
    assert store.query("SELECT * FROM fk") == []
    with pytest.raises(ZeroDivisionError):
        store.query_mapped("SELECT id FROM papers", (), lambda _: 1 / 0)
    store.execute("DROP TABLE fk")


def test_cross_connection_single_owner_and_dedup(store):
    entered, finish = Event(), Event()
    calls = []

    def translate(row, progress):
        calls.append(row["id"])
        progress(1, 2)
        entered.set()
        assert finish.wait(8)
        return NeedsReview("核对")

    with closing(Registry(store.db_path)) as other:
        owners = [JobRunner(reg, {"translate": translate}) for reg in (store, other)]
        first = owners[0].submit("translate", 9, "test", options={"a": 1})
        try:
            assert entered.wait(5)
            with ThreadPoolExecutor(max_workers=4) as pool:
                ids = list(pool.map(lambda i: owners[i % 2].submit("translate", 9, "test", options={"a": 1}), range(12)))
            assert ids == [first] * 12
            owners[1].recover()
            assert tuple(other.one("SELECT status,progress,total FROM jobs")) == ("running", 1, 2)
            second = owners[1].submit("translate", 9, "test", options={"a": 2})
            assert second != first
        finally:
            finish.set()
        eventually(lambda: other.one("SELECT count(*) FROM jobs WHERE status='needs_review'")[0] == 2)
        assert calls == [first, second]


def test_retry_and_cleanup_are_one_commit(core, registry):
    store = registry
    with pytest.raises(RuntimeError):
        core.claim(store.conn, "t")
    with store.transaction() as db:
        job, run = core.schedule(db, True, ("translate", 1, "x", "{}"), "t")
        assert run
        assert core.claim(db, "t")["id"] == job
        assert core.complete(db, job, "error", "interrupted", "t")
        assert not core.complete(db, job, "done", "", "t")
        assert core.schedule(db, True, ("translate", 1, "x", "{}"), "t") == (job, True)
        assert core.claim(db, "t")["id"] == job
        assert core.complete(db, job, "done", "", "t")
        assert core.claim(db, "t") is None


def test_plan_and_tokens_match_reference(core, monkeypatch):
    rng = random.Random(204)
    vocabulary = ["", "A", "A2", "β", "测", "图谱", "Ab", "🙂", "\0", "𠀁", "_", "%", "？", '"', "a b", 'ab"c']
    docs = ["".join(rng.choices(vocabulary, k=i)) for i in range(297)]
    native = search_aux.prepare(docs)
    monkeypatch.setenv("PAPERMAP_DISABLE_NATIVE", "1")
    assert native == search_aux.prepare(docs)
    for union in [True, False]:
        for _ in range(250):
            terms = rng.choices(vocabulary, k=rng.randint(1, 6))
            assert core.plan(terms, union) == search._plan(terms, union)


def test_dense_sizes_reject_sparse_tail_and_unsupported_schema(core, registry, monkeypatch):
    store = registry
    if not store._core or not ranking.available():
        pytest.skip("requires native FTS5")
    search.ensure_schema(store)
    with store.transaction() as db:
        db.executemany("INSERT INTO search_index(rowid,paper_id,kind,page,body) VALUES(?,1,'page',?,?)",
                       ((i, i, "cells 细胞群 " * (1 + i % 53))
                        for i in list(range(-1800, -900)) + list(range(3, 322)) + [2 ** 45]))
    trace = []
    reader = store.ranking_reader()
    reader.db.set_trace_callback(trace.append)
    actual = search.search(store, "cells 细胞群", any_term=True, limit=1200)
    assert any("search_index_docsize WHERE id>=" in s for s in trace)
    assert not reader.db.in_transaction
    assert not reader.db.getconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_LOAD_EXTENSION)
    with monkeypatch.context() as disabled:
        disabled.setenv("PAPERMAP_DISABLE_NATIVE", "1")
        assert actual == search.search(store, "cells 细胞群", any_term=True, limit=1200)
    reader.clear()

    def deny_directory(action, table, column, db, trigger):
        if action == sqlite3.SQLITE_READ and table == "search_index_docsize" and column == "id":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    reader.db.set_authorizer(deny_directory)
    assert actual == search.search(store, "cells 细胞群", any_term=True, limit=1200)
