# -*- coding: utf-8 -*-
"""P1-M1 旧 JSON 迁移测试：幂等零重复、映射规则、损坏/失败回滚保留旧文件。"""

from __future__ import annotations

import json
import shutil

from pet.memory import migrate as migrate_mod
from pet.memory.migrate import (
    discover_legacy_files,
    migrate,
    migrate_legacy,
)
from pet.memory.models import Entry
from pet.memory.schema import memory_db_path
from pet.memory.store import MemoryStore


def _write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _legacy_chat_file(config_dir, character_id, entries, sessions_dir="sessions"):
    path = config_dir / sessions_dir / character_id / "memory.json"
    _write_json(path, {"version": 1, "entries": entries})
    return path


def _legacy_proactive_file(config_dir, entries):
    path = config_dir / "proactive_screen_memory.json"
    _write_json(path, {"entries": entries})
    return path


def test_migrate_chat_and_proactive_with_mapping_and_rename(tmp_path):
    config_dir = tmp_path / "cfg"
    chat_path = _legacy_chat_file(config_dir, "char-1", [
        {
            "id": "legacy-1",
            "text": "我不吃辣",
            "layer": "user",
            "source": "manual",
            "keywords": ["不吃辣"],
            "created_at": "2026-01-01T10:00:00+08:00",
            "updated_at": "2026-01-02T10:00:00+08:00",
            "last_hit_at": "2026-01-03T10:00:00+08:00",
            "hits": 3,
        },
        {
            "text": "老条目没有层和来源",
            "created_at": "2026-01-03T10:00:00+08:00",
        },
        {
            "id": "legacy-3",
            "text": "文件摘要",
            "layer": "user",
            "source": "file",
        },
        {
            "id": "legacy-4",
            "text": "归档话题",
            "layer": "topic",
            "source": "auto",
            "archived": True,
        },
    ])
    other_path = _legacy_chat_file(
        config_dir, "char-2", [{"id": "legacy-5", "text": "另一角色记忆"}],
        sessions_dir="sessions-slot-2")
    proactive_path = _legacy_proactive_file(config_dir, [
        {"ts": 1700000000.0, "process": "code.exe", "activity": "coding"},
        {"ts": 1700000100.0, "process": "browser.exe", "activity": "reading"},
    ])

    db_path = tmp_path / "memory.db"
    report = migrate(config_dir, db_path)
    assert report.ok is True
    assert report.errors == []
    assert report.inserted == 7  # 4 + 1 + 2
    assert report.skipped == 0
    assert [result.kind for result in report.results] == [
        "chat", "chat", "proactive"]
    assert all(result.renamed_to is not None for result in report.results)

    # 成功后旧文件改名 .migrated
    for path in (chat_path, other_path, proactive_path):
        assert not path.exists()
        assert path.with_name(path.name + ".migrated").exists()

    with MemoryStore(db_path) as store:
        char1 = {e.id: e for e in store.list_entries("char-1")}
        assert len(char1) == 4
        assert {"legacy-1", "legacy-3", "legacy-4"} <= set(char1)
        first = char1["legacy-1"]
        assert first.text == "我不吃辣"
        assert first.layer == "user"
        assert first.source_type == "manual"
        assert first.trust == "user"
        assert first.importance == 1.2
        assert first.keywords == ["不吃辣"]
        assert first.created_at == "2026-01-01T10:00:00+08:00"
        assert first.updated_at == "2026-01-02T10:00:00+08:00"
        assert first.last_hit_at == "2026-01-03T10:00:00+08:00"
        assert first.valid_from == first.created_at
        assert first.hits == 3
        assert first.meta["legacy_id"] == "legacy-1"

        missing_fields = next(e for e in char1.values() if e.text == "老条目没有层和来源")
        assert missing_fields.layer == "fact"
        assert missing_fields.source_type == "manual"
        assert missing_fields.trust == "user"
        assert missing_fields.keywords  # 现场提取 bigram

        file_entry = char1["legacy-3"]
        assert file_entry.source_type == "file"
        assert file_entry.trust == "external"
        assert file_entry.layer == "fact"  # external 不得进 user 层

        archived = char1["legacy-4"]
        assert archived.status == "archived"
        assert archived.archived_at == archived.updated_at
        assert archived.source_type == "chat"
        assert archived.trust == "derived"

        char2 = store.list_entries("char-2")
        assert len(char2) == 1 and char2[0].id == "legacy-5"

        proactive = store.list_proactive_events()
        assert len(proactive) == 2
        assert proactive[0].process == "browser.exe"
        assert proactive[1].ts == 1700000000.0
        assert proactive[1].activity == "coding"

        assert len(store.list_legacy_keys()) == 7
        migration_events = store.list_events(op="add", limit=100)
        assert len(migration_events) == 5
        assert all(event.actor == "migration" for event in migration_events)

    # 重复迁移：文件已改名，零新增
    again = migrate(config_dir, db_path)
    assert again.results == []
    assert again.inserted == 0
    with MemoryStore(db_path) as store:
        assert store.count_entries(include_deleted=True) == 5
        assert len(store.list_proactive_events()) == 2

    # 把 .migrated 复制回原名再跑：legacy_keys 防重，零重复
    shutil.copyfile(
        chat_path.with_name(chat_path.name + ".migrated"), chat_path)
    shutil.copyfile(
        proactive_path.with_name(proactive_path.name + ".migrated"), proactive_path)
    rerun = migrate_legacy(config_dir, db_path)
    assert rerun.ok is True
    assert rerun.inserted == 0
    assert rerun.skipped == 6
    assert not chat_path.exists()
    assert chat_path.with_name(chat_path.name + ".migrated").exists()
    with MemoryStore(db_path) as store:
        assert store.count_entries(include_deleted=True) == 5
        assert len(store.list_proactive_events()) == 2


def test_migrate_uses_instance_db_path_and_character_id(tmp_path):
    config_dir = tmp_path / "cfg"
    _legacy_chat_file(
        config_dir, "7", [{"id": "a1", "text": "实例记忆", "source": "chat"}],
        sessions_dir="sessions-slot-3")
    report = migrate(config_dir, instance_id="slot-3")
    assert report.ok is True
    db = memory_db_path(config_dir, "slot-3")
    assert db.name == "memory-slot-3.db"
    assert db.exists()
    with MemoryStore(db) as store:
        entries = store.list_entries("7")
        assert len(entries) == 1
        assert entries[0].source_type == "chat"
        assert entries[0].trust == "derived"


def test_corrupt_file_keeps_old_file_and_no_rows(tmp_path):
    config_dir = tmp_path / "cfg"
    bad_path = config_dir / "sessions" / "bad" / "memory.json"
    bad_path.parent.mkdir(parents=True, exist_ok=True)
    bad_path.write_text("{not valid json", encoding="utf-8")
    bad_structure = _legacy_chat_file(
        config_dir, "bad2", [], sessions_dir="sessions")
    _write_json(bad_structure, {"entries": "not-a-list"})
    good_path = _legacy_chat_file(
        config_dir, "good", [{"id": "g1", "text": "好文件记忆"}])

    db_path = tmp_path / "memory.db"
    report = migrate(config_dir, db_path)
    assert report.ok is False
    assert len(report.results) == 3
    by_path = {result.path: result for result in report.results}
    assert by_path[bad_path].ok is False
    assert "JSON" in (by_path[bad_path].error or "")
    assert by_path[bad_structure].ok is False
    assert by_path[good_path].ok is True
    assert report.inserted == 1

    # 损坏文件原样保留、不改名
    assert bad_path.exists()
    assert not bad_path.with_name(bad_path.name + ".migrated").exists()
    assert bad_structure.exists()
    assert not bad_structure.with_name(bad_structure.name + ".migrated").exists()
    # 好文件正常迁移并改名
    assert not good_path.exists()
    assert good_path.with_name(good_path.name + ".migrated").exists()

    with MemoryStore(db_path) as store:
        entries = store.list_entries(include_deleted=True)
        assert [e.id for e in entries] == ["g1"]
        assert store.list_legacy_keys() == ["chat:good:id:g1"]


def test_migration_failure_rolls_back_and_keeps_old_data(tmp_path, monkeypatch):
    config_dir = tmp_path / "cfg"
    chat_path = _legacy_chat_file(config_dir, "char-x", [
        {"id": "x1", "text": "第一条"},
        {"id": "x2", "text": "第二条"},
    ])
    db_path = tmp_path / "memory.db"
    store = MemoryStore(db_path)
    try:
        existing = store.add_entry(Entry(character_id="other", text="已有记忆"))
        original = migrate_mod._map_legacy_entry
        calls = {"count": 0}

        def flaky(raw, character_id, now):
            calls["count"] += 1
            if calls["count"] == 2:
                raise RuntimeError("模拟迁移中途失败")
            return original(raw, character_id, now)

        monkeypatch.setattr(migrate_mod, "_map_legacy_entry", flaky)
        report = migrate(config_dir, store=store)
        assert report.ok is False
        assert "模拟迁移中途失败" in (report.errors[0] or "")
        assert report.inserted == 0
        # 整文件回滚：已有条目保留，新条目/审计/legacy_keys 全无
        entries = store.list_entries(include_deleted=True)
        assert [e.id for e in entries] == [existing.id]
        assert store.list_legacy_keys() == []
        assert len(store.list_events()) == 1  # 只有预置条目自己的 add 事件
        # 旧文件未被覆盖/改名
        assert chat_path.exists()
        assert not chat_path.with_name(chat_path.name + ".migrated").exists()

        # 修复后重跑：正常迁移，零重复
        monkeypatch.setattr(migrate_mod, "_map_legacy_entry", original)
        rerun = migrate(config_dir, store=store)
        assert rerun.ok is True
        assert rerun.inserted == 2
        assert store.count_entries(include_deleted=True) == 3
        assert not chat_path.exists()
        assert chat_path.with_name(chat_path.name + ".migrated").exists()
    finally:
        store.close()


def test_discover_legacy_files_and_empty_dir(tmp_path):
    config_dir = tmp_path / "cfg"
    config_dir.mkdir()
    assert discover_legacy_files(config_dir) == []
    report = migrate(config_dir, tmp_path / "empty.db")
    assert report.ok is True
    assert report.results == []
    assert report.inserted == 0

    _legacy_chat_file(config_dir, "c1", [])
    _legacy_chat_file(config_dir, "c2", [], sessions_dir="sessions-slot-1")
    _legacy_proactive_file(config_dir, [])
    discovered = discover_legacy_files(config_dir)
    assert [(item.kind, item.character_id) for item in discovered] == [
        ("chat", "c1"), ("chat", "c2"), ("proactive", "")]
