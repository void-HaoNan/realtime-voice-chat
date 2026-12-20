# -*- coding: utf-8 -*-
"""P1-M1 存储层测试：schema 幂等、WAL/回退、CRUD/CHECK/审计、FTS 回退、并发。"""

from __future__ import annotations

import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from pet.memory.models import Entry, extract_keywords
from pet.memory.schema import (
    BUSY_TIMEOUT_MS,
    SCHEMA_VERSION,
    connect_db,
    get_meta,
    init_schema,
    is_network_path,
    journal_mode_for,
    memory_db_path,
    schema_version,
    table_names,
)
from pet.memory.store import MemoryStore


def _clock(start=datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)):
    state = {"now": start}

    def tick() -> str:
        value = state["now"]
        state["now"] = value + timedelta(seconds=1)
        return value.isoformat()

    return tick


def test_schema_idempotent_and_versioned(tmp_path):
    db = tmp_path / "memory.db"
    conn = connect_db(db)
    try:
        assert schema_version(conn) == 0
        assert init_schema(conn) is True
        assert schema_version(conn) == SCHEMA_VERSION == 1
        # 重复初始化不报错、不重复建表
        assert init_schema(conn) is True
        tables = table_names(conn)
        for name in (
            "entries", "entries_fts", "embeddings", "memory_events",
            "legacy_keys", "proactive_events",
        ):
            assert name in tables
        columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(entries)")
        }
        for name in (
            "id", "character_id", "layer", "text", "context", "keywords",
            "source_type", "trust", "source_id", "source_name", "visibility",
            "evidence", "importance", "status", "valid_from", "valid_to",
            "event_time", "superseded_by", "created_at", "updated_at",
            "last_hit_at", "hits", "archived_at", "meta",
        ):
            assert name in columns
    finally:
        conn.close()

    # 重新打开既有库仍幂等
    store = MemoryStore(db)
    try:
        assert store._conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert store.fts_enabled is True
    finally:
        store.close()


def test_busy_timeout_wal_and_network_fallback(tmp_path):
    local = tmp_path / "local.db"
    store = MemoryStore(local)
    try:
        assert store._conn.execute("PRAGMA busy_timeout").fetchone()[0] == BUSY_TIMEOUT_MS == 3000
        assert str(store._conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
    finally:
        store.close()

    remote = tmp_path / "remote.db"
    remote_store = MemoryStore(remote, network_check=lambda _path: True)
    try:
        assert remote_store._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 3000
        assert str(remote_store._conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "delete"
    finally:
        remote_store.close()

    assert journal_mode_for(tmp_path / "a.db", network_check=lambda _p: True) == "DELETE"
    assert journal_mode_for(tmp_path / "a.db", network_check=lambda _p: False) == "WAL"
    if sys.platform == "win32":
        assert is_network_path(r"\\server\share\memory.db") is True
        assert is_network_path(tmp_path / "local.db") is False


def test_memory_db_path_naming(tmp_path):
    assert memory_db_path(tmp_path).name == "memory.db"
    assert memory_db_path(tmp_path, "slot-0").name == "memory.db"
    assert memory_db_path(tmp_path, "slot-2").name == "memory-slot-2.db"


def test_crud_round_trip_and_hits(tmp_path):
    clock = _clock()
    store = MemoryStore(tmp_path / "memory.db", clock=clock)
    try:
        stamp = clock()
        entry = Entry(
            character_id="char-1",
            layer="user",
            text="我不吃辣",
            source_type="manual",
            trust="user",
            keywords=["不吃辣"],
            created_at=stamp,
            updated_at=stamp,
        )
        saved = store.add_entry(entry, actor="tester")
        assert saved.id == entry.id
        loaded = store.get_entry(saved.id)
        assert loaded is not None
        assert loaded.text == "我不吃辣"
        assert loaded.layer == "user"
        assert loaded.keywords == ["不吃辣"]
        assert loaded.status == "active"
        assert loaded.visibility == "private"
        assert loaded.created_at == loaded.updated_at

        assert len(store.list_entries("char-1")) == 1
        assert store.list_entries("char-2") == []
        assert store.count_entries("char-1") == 1

        updated = store.update_entry(saved.id, text="我不吃辣也不吃香菜", importance=1.5)
        assert updated is not None
        assert updated.text == "我不吃辣也不吃香菜"
        assert updated.importance == 1.5
        assert updated.updated_at > saved.updated_at
        assert updated.created_at == saved.created_at

        assert store.record_hit(saved.id) is True
        hit = store.get_entry(saved.id)
        assert hit is not None and hit.hits == 1 and hit.last_hit_at
        assert store.record_hit("missing") is False

        assert store.delete_entry(saved.id) is True
        soft = store.get_entry(saved.id)
        assert soft is not None and soft.status == "deleted"
        assert store.list_entries("char-1") == []
        assert [e.id for e in store.list_entries("char-1", include_deleted=True)] == [saved.id]
        assert store.delete_entry(saved.id) is True  # 幂等
        assert store.delete_entry(saved.id, hard=True) is True
        assert store.get_entry(saved.id) is None
    finally:
        store.close()


def test_add_empty_text_and_unknown_update_field(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    try:
        with pytest.raises(ValueError):
            store.add_entry(Entry(text="   "))
        entry = store.add_entry(Entry(text="有效记忆"))
        with pytest.raises(ValueError):
            store.update_entry(entry.id, no_such_field=1)
        assert store.update_entry("missing", text="x") is None
        assert store.delete_entry("missing") is False
    finally:
        store.close()


def test_check_constraint_external_user_rejected(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    try:
        with pytest.raises(sqlite3.IntegrityError):
            store.add_entry(Entry(
                layer="user", trust="external", source_type="danmaku", text="恶意弹幕"))
        assert store.count_entries(include_deleted=True) == 0
        assert store.list_events() == []
        # 直接 SQL 也受 CHECK 约束
        with pytest.raises(sqlite3.IntegrityError):
            store._conn.execute(
                "INSERT INTO entries(id, layer, text, trust, created_at, updated_at) "
                "VALUES('x', 'user', 'bad', 'external', 't', 't')")
        with pytest.raises(sqlite3.IntegrityError):
            store._conn.execute(
                "INSERT INTO entries(id, layer, text, created_at, updated_at) "
                "VALUES('y', 'invalid-layer', 'bad', 't', 't')")
    finally:
        store.close()


def test_audit_events_record_before_after(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    try:
        entry = store.add_entry(Entry(character_id="c1", text="旧内容"), actor="alice")
        store.update_entry(entry.id, text="新内容", actor="bob")
        store.delete_entry(entry.id, actor="carol")
        events = store.list_events(entry.id)
        assert [event.op for event in events] == ["delete", "update", "add"]
        delete_event, update_event, add_event = events
        assert add_event.actor == "alice"
        assert add_event.before is None
        assert add_event.after["text"] == "旧内容"
        assert add_event.source == "manual"
        assert add_event.trust == "user"
        assert update_event.actor == "bob"
        assert update_event.before["text"] == "旧内容"
        assert update_event.after["text"] == "新内容"
        assert delete_event.actor == "carol"
        assert delete_event.after["status"] == "deleted"
        assert store.list_events(op="update")[0].entry_id == entry.id
        store.log_event("custom", entry_id=entry.id, actor="dave", meta={"k": 1})
        assert store.list_events(op="custom")[0].meta == {"k": 1}
    finally:
        store.close()


def test_transaction_begin_immediate_nested_and_rollback(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    try:
        statements: list[str] = []
        store._conn.set_trace_callback(statements.append)
        with store.transaction():
            store.add_entry(Entry(text="事务内一"))
            with store.transaction():
                store.add_entry(Entry(text="事务内二"))
        assert any("BEGIN IMMEDIATE" in stmt.upper() for stmt in statements)
        assert store.count_entries() == 2

        with pytest.raises(RuntimeError):
            with store.transaction():
                store.add_entry(Entry(text="将回滚"))
                raise RuntimeError("boom")
        assert store.count_entries() == 2
        assert {e.text for e in store.list_entries()} == {"事务内一", "事务内二"}
        assert all(event.after is None or event.after["text"] != "将回滚"
                   for event in store.list_events())
    finally:
        store.close()


def test_thread_safe_concurrent_adds(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    try:
        def worker(index: int) -> str:
            entry = store.add_entry(Entry(
                character_id="c1", text=f"并发记忆-{index}"))
            return entry.id

        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(worker, range(60)))
        assert len(set(ids)) == 60
        assert store.count_entries("c1") == 60
    finally:
        store.close()


def test_fts_search_top_k_and_filters(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    try:
        assert store.fts_enabled is True
        coffee = store.add_entry(Entry(
            character_id="c1", text="用户喜欢喝手冲咖啡",
            keywords=extract_keywords("用户喜欢喝手冲咖啡")))
        mountain = store.add_entry(Entry(
            character_id="c1", text="用户周末喜欢爬山"))
        python = store.add_entry(Entry(
            character_id="c1", text="Python 版本 3.12 升级注意事项"))
        other = store.add_entry(Entry(
            character_id="c2", text="用户喜欢喝手冲咖啡"))
        public = store.add_entry(Entry(
            character_id="c1", text="公开咖啡话题", visibility="public"))

        results = store.search("咖啡", character_id="c1", top_k=5)
        assert coffee.id in [e.id for e in results]
        assert other.id not in [e.id for e in results]
        assert mountain.id not in [e.id for e in results]

        top1 = store.search("手冲咖啡", character_id="c1", top_k=1)
        assert len(top1) == 1
        assert top1[0].id == coffee.id

        py_results = store.search("Python", character_id="c1", top_k=3)
        assert py_results and py_results[0].id == python.id

        public_results = store.search(
            "咖啡", character_id="c1", visibility="public")
        assert [e.id for e in public_results] == [public.id]

        store.delete_entry(coffee.id)
        after_delete = store.search("手冲咖啡", character_id="c1")
        assert coffee.id not in [e.id for e in after_delete]
        assert store.search("", character_id="c1") == []
    finally:
        store.close()


def test_fts_unavailable_falls_back_to_bm25_and_persists_marker(tmp_path):
    db = tmp_path / "memory.db"
    store = MemoryStore(db, enable_fts=False)
    try:
        assert store.fts_enabled is False
        assert store.fts_mode == "bm25"
        assert "entries_fts" not in table_names(store._conn)
        assert get_meta(store._conn, "fts_mode") == "bm25"

        coffee = store.add_entry(Entry(character_id="c1", text="用户喜欢喝手冲咖啡"))
        store.add_entry(Entry(character_id="c1", text="用户周末喜欢爬山"))
        results = store.search("手冲咖啡", character_id="c1", top_k=3)
        assert results and results[0].id == coffee.id
        assert store.search_bm25("咖啡", character_id="c1")[0].id == coffee.id
        assert store.search_bm25("咖啡", character_id="c1", top_k=0) == []
    finally:
        store.close()

    # 标记持久化：重开仍走 BM25 回退
    reopened = MemoryStore(db)
    try:
        assert reopened.fts_enabled is False
        assert get_meta(reopened._conn, "fts_mode") == "bm25"
        assert reopened.search("咖啡")[0].text == "用户喜欢喝手冲咖啡"
    finally:
        reopened.close()


def test_search_falls_back_when_fts_query_raises(tmp_path, monkeypatch):
    store = MemoryStore(tmp_path / "memory.db")
    try:
        entry = store.add_entry(Entry(character_id="c1", text="用户喜欢喝手冲咖啡"))
        def broken(*args, **kwargs):
            raise sqlite3.OperationalError("fts5 unavailable")
        monkeypatch.setattr(store, "search_fts", broken)
        results = store.search("咖啡", character_id="c1")
        assert [e.id for e in results] == [entry.id]
    finally:
        store.close()


def test_legacy_keys_proactive_events_and_embeddings(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    try:
        assert store.mark_legacy_key("k1", kind="chat", ref="memory.json") is True
        assert store.mark_legacy_key("k1", kind="chat", ref="memory.json") is False
        assert store.has_legacy_key("k1") is True
        assert store.has_legacy_key("k2") is False
        assert store.list_legacy_keys() == ["k1"]

        first = store.add_proactive_event(
            100.0, process="code.exe", activity="coding", legacy_key="p1")
        assert first is not None
        assert store.add_proactive_event(
            100.0, process="code.exe", activity="coding", legacy_key="p1") is None
        store.add_proactive_event(200.0, process="browser.exe", activity="reading")
        events = store.list_proactive_events()
        assert [event.process for event in events] == ["browser.exe", "code.exe"]
        assert events[1].activity == "coding"

        entry = store.add_entry(Entry(text="向量条目"))
        store.upsert_embedding(entry.id, "bge-small-zh", 4, b"\x00\x00\x80\x3f")
        record = store.get_embedding(entry.id)
        assert record is not None
        assert record.model == "bge-small-zh"
        assert record.dim == 4
        assert record.vec == b"\x00\x00\x80\x3f"
        with pytest.raises(TypeError):
            store.upsert_embedding(entry.id, "m", 4, [0.1, 0.2])
        assert store.delete_embedding(entry.id) is True
        assert store.get_embedding(entry.id) is None

        store.upsert_embedding(entry.id, "bge-small-zh", 4, b"\x01\x02")
        assert store.delete_entry(entry.id, hard=True) is True
        assert store.get_embedding(entry.id) is None  # 级联清理
    finally:
        store.close()


def test_checkpoint_and_close(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    store.add_entry(Entry(text="检查点"))
    result = store.checkpoint("PASSIVE")
    assert result is None or isinstance(result, tuple)
    with pytest.raises(ValueError):
        store.checkpoint("BOGUS")
    store.close()
    store.close()  # 幂等关闭
    with pytest.raises(RuntimeError):
        store.list_entries()
