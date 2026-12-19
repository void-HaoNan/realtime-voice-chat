# -*- coding: utf-8 -*-
"""P1 第四波：聊天记忆统一 SQLite 外观与迁移/语义/前缀缓存测试。

覆盖：
- 旧外观 ``sessions[-实例]/<character>/memory.json`` 与任意临时路径都映射到
  被隔离的 SQLite 库（同目录 ``memory[-实例].db`` / ``<stem>.db``）；旧文件
  首次构造幂等迁移（成功后 ``.migrated``、损坏保留、服务仍可用）；
- add/load/load_grouped/apply_ops/remove/clear/update_layer/set_archived/
  restore_topic/note_recalled/sweep_archive 委托 SQLite 并保持四层/归档/去重/
  限额/审计/信任语义；
- ``memory_recall`` 从 ``pet.memory.text`` / ``pet.memory.retrieval`` re-export；
- ChatMemory 默认开启 semantic（配置可关；编码器缺失自动 BM25）；
- ``PromptBuilder`` 前缀缓存布局（system 静态、动态只在最新 user 尾部）与
  ``<memory_context>/<external_memory>`` 预算。
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timedelta, timezone

import pytest

from pet.chat.memory import (
    ChatMemory,
    injection_text,
    memory_path,
    memory_payload,
)
from pet.chat.memory_recall import TOPIC_ARCHIVE_DAYS
from pet.chat.models import ChatMessage, ChatSettings
from pet.chat.prompt import PromptBuilder
from pet.memory import MemoryService
from pet.memory.schema import memory_db_path
from pet.memory.store import MemoryStore

NOW = datetime(2026, 10, 21, 12, 0, tzinfo=timezone.utc)


class _UnavailableEncoder:
    model_name = "unavailable"

    def available(self):
        return False

    def encode_document(self, value):
        raise AssertionError("不可用编码器不应被调用")

    def encode_query(self, value):
        raise AssertionError("不可用编码器不应被调用")


class _FakeEncoder:
    model_name = "fake-encoder"

    def available(self):
        return True

    def encode_document(self, value):
        return [1.0, 0.0] if "辣" in value else [0.0, 1.0]

    def encode_query(self, value):
        return [1.0, 0.0] if "辣" in value else [0.0, 1.0]


@pytest.fixture(autouse=True)
def _bm25_only(monkeypatch):
    from pet.chat import memory as memory_mod

    monkeypatch.setattr(memory_mod, "_shared_encoder", lambda: _UnavailableEncoder())


def _clock(start: datetime = NOW, step_seconds: int = 1):
    state = {"now": start}

    def tick() -> datetime:
        value = state["now"]
        state["now"] = value + timedelta(seconds=step_seconds)
        return value

    return tick


def _write_legacy(path, entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"version": 1, "entries": entries}, ensure_ascii=False),
        encoding="utf-8",
    )


# ---------------------------------------------------------------- 迁移
def test_sessions_path_migrates_legacy_json_to_db_and_is_idempotent(tmp_path):
    config_dir = tmp_path / "cfg"
    legacy = config_dir / "sessions" / "char-1" / "memory.json"
    _write_legacy(
        legacy,
        [
            {
                "id": "legacy-1",
                "text": "我不吃辣",
                "layer": "user",
                "source": "manual",
                "keywords": ["不吃辣"],
                "created_at": NOW.isoformat(),
                "updated_at": NOW.isoformat(),
                "hits": 3,
            },
            {"id": "legacy-2", "text": "周三有课", "layer": "fact", "source": "auto"},
            {
                "id": "legacy-3",
                "text": "归档话题",
                "layer": "topic",
                "source": "auto",
                "archived": True,
            },
            {"id": "legacy-4", "text": "文件摘要", "layer": "user", "source": "file"},
        ],
    )
    mem = ChatMemory(legacy, clock=lambda: NOW)
    assert mem.db_path == memory_db_path(config_dir, "")
    assert mem.character_id == "char-1"
    assert not legacy.exists()
    assert legacy.with_name("memory.json.migrated").exists()
    assert mem.migration_report is not None and mem.migration_report.ok is True

    entries = {entry["id"]: entry for entry in mem.load()}
    assert set(entries) == {"legacy-1", "legacy-2", "legacy-3", "legacy-4"}
    assert entries["legacy-1"]["layer"] == "user"
    assert entries["legacy-1"]["source"] == "manual"
    assert entries["legacy-1"]["hits"] == 3
    assert entries["legacy-2"]["source"] == "auto"
    assert entries["legacy-2"]["layer"] == "fact"
    assert entries["legacy-3"]["archived"] is True
    assert entries["legacy-4"]["layer"] == "fact"  # external 不得进 user 层
    assert entries["legacy-4"]["source"] == "file"

    with MemoryStore(mem.db_path) as store:
        stored = {entry.id: entry for entry in store.list_entries("char-1")}
        assert stored["legacy-1"].trust == "user"
        assert stored["legacy-2"].trust == "derived"
        assert stored["legacy-3"].status == "archived"
        assert stored["legacy-4"].trust == "external"
        assert any(event.actor == "migration" for event in store.list_events(limit=None))

    # 把 .migrated 复制回原名再构造：legacy_keys 防重，零重复并再次改名。
    legacy.write_bytes(legacy.with_name("memory.json.migrated").read_bytes())
    mem2 = ChatMemory(legacy, clock=lambda: NOW)
    assert len(mem2.load()) == 4
    assert not legacy.exists()
    assert legacy.with_name("memory.json.migrated").exists()


def test_instance_sessions_dir_maps_to_suffixed_db(tmp_path):
    config_dir = tmp_path / "cfg"
    legacy = config_dir / "sessions-slot-2" / "7" / "memory.json"
    _write_legacy(legacy, [{"id": "a1", "text": "实例记忆", "source": "chat"}])

    mem = ChatMemory(legacy, clock=lambda: NOW)
    assert mem.db_path == config_dir / "memory-slot-2.db"
    assert mem.character_id == "7"
    assert [entry["text"] for entry in mem.load()] == ["实例记忆"]
    assert mem.load()[0]["source"] == "chat"


def test_corrupt_legacy_file_is_preserved_and_db_still_usable(tmp_path):
    config_dir = tmp_path / "cfg"
    legacy = config_dir / "sessions" / "c" / "memory.json"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text("{not json", encoding="utf-8")

    mem = ChatMemory(legacy, clock=_clock())
    assert legacy.exists()
    assert not legacy.with_name("memory.json.migrated").exists()
    assert mem.load() == []
    assert mem.add("新记忆") is not None
    assert [entry["text"] for entry in mem.load()] == ["新记忆"]


# ---------------------------------------------------------------- SQLite 委托语义
def test_sqlite_roundtrip_layers_archive_remove_clear_and_audit(tmp_path):
    path = memory_path(tmp_path, "", "shenshen")
    mem = ChatMemory(path, clock=_clock())

    user, created = mem.add("我不吃辣", layer="user")
    assert created is True and user["source"] == "manual"
    again, created_again = mem.add("我不吃辣")
    assert created_again is False
    assert again["id"] == user["id"] and again["hits"] == 2

    fact, _ = mem.add("周三有课", layer="fact")
    lesson, _ = mem.add("记住教训：别再把配置删了")
    topic, _ = mem.add("记住话题：那个 Bug")
    assert lesson["layer"] == "lesson"
    assert topic["layer"] == "topic" and topic.get("last_hit_at")

    grouped = mem.load_grouped()
    assert set(grouped) == {"user", "fact", "lesson", "topic"}
    assert [entry["text"] for entry in grouped["user"]] == ["我不吃辣"]
    assert [entry["text"] for entry in grouped["lesson"]] == ["别再把配置删了"]
    assert [entry["text"] for entry in grouped["topic"]] == ["那个 Bug"]

    assert mem.update_layer(fact["id"], "lesson") is True
    changed = next(entry for entry in mem.load() if entry["id"] == fact["id"])
    assert changed["layer"] == "lesson"

    assert mem.set_archived(topic["id"], True) is True
    archived = next(entry for entry in mem.load() if entry["id"] == topic["id"])
    assert archived["archived"] is True
    assert mem.restore_topic(topic["id"]) is True
    restored = next(entry for entry in mem.load() if entry["id"] == topic["id"])
    assert restored["archived"] is False

    with MemoryStore(mem.db_path) as store:
        stored = {entry.id: entry for entry in store.list_entries("shenshen")}
        assert stored[user["id"]].trust == "user"
        assert stored[user["id"]].source_type == "manual"
        ops = {event.op for event in store.list_events(limit=None)}
        assert "add" in ops and "update" in ops

    assert mem.remove(fact["id"]) is True
    assert all(entry["id"] != fact["id"] for entry in mem.load())
    assert mem.remove("missing-id") is True

    assert mem.clear() is True
    assert mem.load() == []
    assert mem.clear() is True  # 空库清空仍成功


def test_sqlite_apply_ops_keeps_archive_dedup_forget_and_trust_semantics(tmp_path):
    path = memory_path(tmp_path, "", "c")
    mem = ChatMemory(path, clock=_clock())

    assert mem.apply_ops(
        [{"op": "ADD", "text": "自动记住", "layer": "fact", "keywords": ["自动"]}],
        source="auto",
    ) is True
    auto_entry = mem.load()[0]
    assert auto_entry["source"] == "auto"
    assert auto_entry["keywords"] == ["自动"]

    user, _ = mem.add("我不吃辣", layer="user")
    assert mem.apply_ops(
        [{"op": "ADD", "text": "我不吃辣", "layer": "fact"}], source="auto"
    ) is True
    reaffirmed = next(entry for entry in mem.load() if entry["id"] == user["id"])
    assert reaffirmed["layer"] == "user"
    assert reaffirmed["source"] == "manual"
    assert reaffirmed["hits"] == 2

    topic, _ = mem.add("记住话题：那个鉴权 bug 用 token")
    assert mem.set_archived(topic["id"], True) is True
    assert mem.apply_ops(
        [{"op": "ADD", "text": "那个鉴权 bug 用 token", "layer": "fact"}],
        source="auto",
    ) is True
    kept = next(entry for entry in mem.load() if entry["id"] == topic["id"])
    assert kept["layer"] == "topic" and kept["archived"] is True

    archived, _ = mem.add("我在准备十月底的考试", layer="topic")
    assert mem.set_archived(archived["id"], True) is True
    assert mem.apply_ops(
        [{"op": "ADD", "text": "在准备十月底的考试（考完要复盘）"}], source="auto"
    ) is False

    assert mem.apply_ops([{"op": "FORGET", "text": "自动记住"}], source="auto") is True
    assert all(entry["text"] != "自动记住" for entry in mem.load())
    assert mem.apply_ops([{"op": "FORGET", "text": "不存在"}], source="auto") is False

    external, created_external = mem.add("外部写用户层", source="file", layer="user")
    assert created_external is True
    assert external is not None
    assert external["layer"] == "fact"
    assert external["source"] == "file"


def test_sqlite_add_enforces_entry_and_char_limits(tmp_path):
    mem = ChatMemory(memory_path(tmp_path, "", "c"), clock=_clock(), max_entries=3)
    mem.add("常用偏好")
    mem.add("常用偏好")
    mem.add("常用偏好")
    for index in range(3):
        mem.add(f"事实-{index}")
    entries = mem.load()
    assert len(entries) == 3
    texts = {entry["text"] for entry in entries}
    assert "常用偏好" in texts
    assert "事实-0" not in texts

    char_mem = ChatMemory(
        memory_path(tmp_path, "", "chars"),
        clock=_clock(),
        max_total_chars=1000,
    )
    for index in range(4):
        char_mem.add(f"{index:02d}-" + "长" * 400)
    loaded = char_mem.load()
    assert sum(len(entry["text"]) for entry in loaded) <= 1000
    assert len(loaded) == 2


def test_sqlite_note_recalled_and_sweep_archive_persist(tmp_path):
    path = memory_path(tmp_path, "", "c")
    mem = ChatMemory(path, clock=lambda: NOW)
    topic, _ = mem.add("那个 Bug", layer="topic")
    fact, _ = mem.add("周三有课", layer="fact")

    later = NOW + timedelta(days=3)
    mem.note_recalled([topic["id"], fact["id"]], now=later)
    cached = {entry["id"]: entry for entry in mem.load()}
    assert cached[topic["id"]]["last_hit_at"] == later.isoformat()
    assert mem.flush_hits(5.0) is True

    with MemoryStore(mem.db_path) as store:
        stored_topic = store.get_entry(topic["id"])
        stored_fact = store.get_entry(fact["id"])
        assert stored_topic.hits == 2
        assert stored_fact.hits == 2
        assert stored_topic.last_hit_at == later.isoformat()
        assert stored_fact.last_hit_at is None

    sweep_at = later + timedelta(days=TOPIC_ARCHIVE_DAYS + 1)
    sweeper = ChatMemory(path, clock=lambda: sweep_at)
    sweeper.sweep_archive(now=sweep_at)
    assert sweeper.flush_hits(5.0) is True
    with MemoryStore(mem.db_path) as store:
        stored_topic = store.get_entry(topic["id"])
        assert stored_topic.status == "archived"
        assert stored_topic.archived_at
    loaded_topic = next(entry for entry in sweeper.load() if entry["id"] == topic["id"])
    assert loaded_topic["archived"] is True


# ---------------------------------------------------------------- memory_recall re-export
def test_memory_recall_reexports_pet_memory_text_and_retrieval():
    from pet.chat import memory_recall
    from pet.memory import retrieval as memory_retrieval
    from pet.memory import text as memory_text

    for name in (
        "extract_keywords",
        "decay",
        "importance",
        "is_archived",
        "archive_stale_topics",
        "layer_of",
        "normalize_layer",
    ):
        assert getattr(memory_recall, name) is getattr(memory_text, name), name
    assert memory_recall._entry_key is memory_text.entry_key
    assert memory_recall._now is memory_text.now_of
    assert memory_recall.LAYERS == memory_text.LAYERS
    assert memory_recall.LAYER_LABELS is memory_text.LAYER_LABELS
    assert memory_recall.MAX_KEYWORDS == memory_text.MAX_KEYWORDS
    assert memory_recall.recall is memory_retrieval.recall
    assert memory_recall.render_user_snapshot is memory_retrieval.render_user_snapshot
    assert memory_recall.build_injection is memory_retrieval.build_injection
    assert memory_recall.bm25_search is memory_retrieval.bm25_search
    assert memory_recall.hybrid_search is memory_retrieval.hybrid_search
    assert not hasattr(memory_recall, "augment_for_turn")
    assert not hasattr(memory_recall, "rank_entries")


# ---------------------------------------------------------------- PromptBuilder 布局
def test_prompt_builder_prefix_cache_layout_and_external_memory_block(tmp_path):
    path = memory_path(tmp_path, "", "shenshen")
    mem = ChatMemory(path, clock=lambda: NOW)
    mem.add("我不吃辣", layer="user")
    mem.add("周三有课", layer="fact")
    service = MemoryService(
        mem.db_path, character_id="shenshen", semantic_enabled=False
    )
    try:
        service.remember_file("notes.md", "a" * 64, "文件摘要内容", ["要点"])
    finally:
        service.close()

    now = datetime(2026, 10, 21, 12, 0).astimezone()
    history = [
        ChatMessage(
            "user",
            "上一轮",
            created_at=(now - timedelta(minutes=5)).isoformat(),
            message_id="m1",
        ),
        ChatMessage(
            "assistant",
            "回复",
            created_at=(now - timedelta(minutes=4)).isoformat(),
            message_id="m2",
        ),
    ]
    payload = memory_payload(mem, True, now=now)
    assert payload.external_text
    assert "<external_memory" in payload.external_text
    assert "文件摘要内容" in payload.external_text
    assert "文件摘要内容" not in payload.text

    builder = PromptBuilder()
    settings = ChatSettings()
    first = builder.build_messages(
        settings, "cat", history, "周三有课吗", now=now, memory_payload=payload
    )
    second = builder.build_messages(
        settings, "cat", history, "晚上吃什么", now=now, memory_payload=payload
    )
    assert first[0] == second[0]
    assert "memory_context" not in second[0]["content"]
    assert "<external_memory" not in second[0]["content"]
    assert first[1:-1] == second[1:-1]
    assert all("<memory_context>" not in item["content"] for item in second[1:-1])
    final_user = second[-1]["content"]
    assert final_user.startswith("晚上吃什么")
    assert "<memory_context>" in final_user
    assert "我不吃辣" in final_user
    assert "<external_memory" in final_user
    assert "文件摘要内容" in final_user
    assert final_user.rstrip().endswith("</external_memory>")


def test_injection_text_uses_sqlite_backend(tmp_path):
    path = memory_path(tmp_path, "", "shenshen")
    mem = ChatMemory(path, clock=lambda: NOW)
    mem.add("我不吃辣", layer="user")
    section = injection_text(True, tmp_path, "", "shenshen", now=NOW)
    assert "我不吃辣" in section
    assert injection_text(False, tmp_path, "", "shenshen") == ""


# ---------------------------------------------------------------- 路径映射 / 迁移
def test_arbitrary_path_maps_to_same_dir_sqlite_db(tmp_path):
    path = tmp_path / "memory.json"
    mem = ChatMemory(path, clock=_clock())
    assert mem.db_path == tmp_path / "memory.db"
    assert mem.character_id == "default"
    entry, created = mem.add("任意路径记忆")
    assert created is True and entry["id"]
    assert mem.db_path.exists()
    assert not path.exists()
    with MemoryStore(mem.db_path) as store:
        stored = store.list_entries("default")
        assert [item.text for item in stored] == ["任意路径记忆"]


def test_arbitrary_legacy_json_migrates_once_to_same_dir_db(tmp_path):
    legacy = tmp_path / "memory.json"
    _write_legacy(
        legacy,
        [
            {"id": "a1", "text": "旧记忆一", "layer": "user", "source": "manual"},
            {"id": "a2", "text": "旧记忆二", "source": "auto"},
        ],
    )
    mem = ChatMemory(legacy, clock=lambda: NOW)
    assert mem.db_path == tmp_path / "memory.db"
    assert mem.migration_report is not None and mem.migration_report.ok is True
    assert not legacy.exists()
    migrated = legacy.with_name("memory.json.migrated")
    assert migrated.exists()
    assert {entry["id"] for entry in mem.load()} == {"a1", "a2"}

    shutil.copyfile(migrated, legacy)
    again = ChatMemory(legacy, clock=lambda: NOW)
    assert len(again.load()) == 2
    assert not legacy.exists()
    assert migrated.exists()


# ---------------------------------------------------------------- 语义召回开关 / 降级
def test_chat_memory_enables_semantic_with_available_encoder(tmp_path):
    path = memory_path(tmp_path, "", "semantic")
    encoder = _FakeEncoder()
    mem = ChatMemory(path, clock=_clock(), embedding_encoder=encoder)
    with mem._memory_service() as service:
        assert service.semantic_enabled is True
        assert service.semantic_available is True
    entry, created = mem.add("我不吃辣", layer="user")
    assert created is True
    with MemoryStore(mem.db_path) as store:
        record = store.get_embedding(entry["id"])
    assert record is not None and record.model == "fake-encoder"


def test_chat_memory_respects_memory_semantic_enabled_false(tmp_path):
    config_dir = tmp_path / "cfg"
    config_dir.mkdir(parents=True)
    (config_dir / "config.json").write_text(
        json.dumps({"memory_semantic_enabled": False}, ensure_ascii=False),
        encoding="utf-8",
    )
    path = memory_path(config_dir, "", "char")
    mem = ChatMemory(path, clock=_clock(), embedding_encoder=_FakeEncoder())
    with mem._memory_service() as service:
        assert service.semantic_enabled is False
        assert service.semantic_available is False
    entry, _ = mem.add("我不吃辣", layer="user")
    with MemoryStore(mem.db_path) as store:
        assert store.get_embedding(entry["id"]) is None


def test_chat_memory_missing_encoder_degrades_to_bm25(tmp_path):
    path = memory_path(tmp_path, "", "bm25")
    mem = ChatMemory(path, clock=_clock())
    with mem._memory_service() as service:
        assert service.semantic_enabled is True
        assert service.semantic_available is False
    fact, _ = mem.add("周三有课", layer="fact")
    with MemoryStore(mem.db_path) as store:
        assert store.get_embedding(fact["id"]) is None

    now = datetime(2026, 10, 21, 12, 0).astimezone()
    history = [
        ChatMessage("user", "上一轮", created_at=(now - timedelta(minutes=5)).isoformat()),
        ChatMessage("assistant", "回复", created_at=(now - timedelta(minutes=4)).isoformat()),
    ]
    payload = memory_payload(mem, True, now=now)
    messages = PromptBuilder().build_messages(
        ChatSettings(), "cat", history, "周三有课吗", now=now, memory_payload=payload
    )
    assert "- 周三有课" in messages[-1]["content"]


# ---------------------------------------------------------------- 前缀缓存 / 预算
def test_prompt_dynamic_blocks_respect_budget_and_system_static(tmp_path):
    path = memory_path(tmp_path, "", "budget")
    mem = ChatMemory(path, clock=_clock())
    for index in range(12):
        mem.add("偏好" + str(index) + "：" + "长" * 90, layer="user")
    for index in range(12):
        mem.add("事实" + str(index) + "：" + "词" * 90, layer="fact")
    service = MemoryService(mem.db_path, character_id="budget", semantic_enabled=False)
    try:
        service.remember_file("notes.md", "b" * 64, "文件摘要内容", ["要点"])
    finally:
        service.close()

    now = datetime(2026, 10, 21, 12, 0).astimezone()
    history = [
        ChatMessage("user", "上一轮", created_at=(now - timedelta(minutes=5)).isoformat()),
        ChatMessage("assistant", "回复", created_at=(now - timedelta(minutes=4)).isoformat()),
    ]
    payload = memory_payload(mem, True, now=now)
    assert len(payload.external_text) <= 400
    builder = PromptBuilder()
    settings = ChatSettings()
    first = builder.build_messages(
        settings, "cat", history, "事实0 是什么", now=now, memory_payload=payload
    )
    second = builder.build_messages(
        settings, "cat", history, "事实1 是什么", now=now, memory_payload=payload
    )
    assert first[0] == second[0]
    assert "<memory_context>" not in first[0]["content"]
    final_user = first[-1]["content"]
    context = final_user.split("<memory_context>\n", 1)[1].split(
        "\n</memory_context>", 1)[0]
    assert len("<memory_context>\n" + context + "\n</memory_context>") <= 1200
    assert "<external_memory" in final_user
    external = final_user.split("<external_memory", 1)[1]
    assert len("<external_memory" + external) <= 400
