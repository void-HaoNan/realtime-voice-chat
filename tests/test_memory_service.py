# -*- coding: utf-8 -*-
"""P1 MemoryService 集成测试：隔离、迁移、信任、ops、通道、检索、导出/清空、审计、生命周期。"""

from __future__ import annotations

import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pet.memory import MemoryService
from pet.memory.retrieval import InjectionResult
from pet.memory.service import ApplyResult

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
SHA = "a" * 64


def _clock(start: datetime = NOW):
    state = {"now": start}

    def tick() -> str:
        value = state["now"]
        state["now"] = value + timedelta(seconds=1)
        return value.isoformat()

    return tick


def _write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


class _FakeEncoder:
    model_name = "fake"

    def __init__(self) -> None:
        self.query_calls = 0
        self.doc_calls = 0

    def available(self) -> bool:
        return True

    def encode_document(self, value: str):
        self.doc_calls += 1
        return [1.0, 0.0] if "cat" in value else [0.0, 1.0]

    def encode_query(self, value: str):
        self.query_calls += 1
        return [1.0, 0.0] if value.strip() in ("feline", "cat") else [0.0, 1.0]


class _UnavailableEncoder:
    model_name = "missing"

    def available(self) -> bool:
        return False

    def encode_document(self, value: str):
        raise AssertionError("不可用编码器不应被调用")

    def encode_query(self, value: str):
        raise AssertionError("不可用编码器不应被调用")


def _service(tmp_path, **kwargs) -> MemoryService:
    kwargs.setdefault("semantic_enabled", False)
    kwargs.setdefault("clock", _clock())
    return MemoryService(tmp_path / "memory.db", character_id="c1", **kwargs)


# ---------------------------------------------------------------- 迁移
def test_migration_runs_once_and_rerun_is_zero_duplicate(tmp_path):
    config_dir = tmp_path / "cfg"
    chat_file = config_dir / "sessions" / "c1" / "memory.json"
    _write_json(chat_file, {
        "version": 1,
        "entries": [
            {"id": "legacy-1", "text": "我不吃辣", "layer": "user", "source": "manual"},
            {"text": "旧条目默认 fact", "source": "chat"},
        ],
    })
    proactive_file = config_dir / "proactive_screen_memory.json"
    _write_json(proactive_file, {
        "entries": [{"ts": 1700000000.0, "process": "code.exe", "activity": "coding"}],
    })

    svc = MemoryService(config_dir, character_id="c1", semantic_enabled=False, clock=_clock())
    try:
        assert svc.migration_report is not None and svc.migration_report.ok is True
        assert svc.migration_report.inserted == 3
        loaded = svc.load()
        assert {item["text"] for item in loaded} == {"我不吃辣", "旧条目默认 fact"}
        assert len(svc.store.list_proactive_events()) == 1
        assert not chat_file.exists()
        assert chat_file.with_name("memory.json.migrated").exists()
    finally:
        svc.close()

    # 重开：旧文件已改名，零重复
    svc2 = MemoryService(config_dir, character_id="c1", semantic_enabled=False, clock=_clock())
    try:
        assert len(svc2.load()) == 2
        assert len(svc2.store.list_proactive_events()) == 1
    finally:
        svc2.close()

    # 把 .migrated 复制回原名再开：legacy_keys 防重，仍零重复
    shutil.copyfile(chat_file.with_name("memory.json.migrated"), chat_file)
    shutil.copyfile(proactive_file.with_name("proactive_screen_memory.json.migrated"), proactive_file)
    svc3 = MemoryService(config_dir, character_id="c1", semantic_enabled=False, clock=_clock())
    try:
        assert len(svc3.load()) == 2
        assert len(svc3.store.list_proactive_events()) == 1
        assert len(svc3.store.list_legacy_keys()) == 3
    finally:
        svc3.close()


def test_migration_failure_does_not_interrupt_service(tmp_path):
    config_dir = tmp_path / "cfg"
    bad = config_dir / "sessions" / "c1" / "memory.json"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text("{broken json", encoding="utf-8")

    svc = MemoryService(config_dir, character_id="c1", semantic_enabled=False, clock=_clock())
    try:
        assert svc.migration_report is not None
        assert svc.migration_report.ok is False
        assert bad.exists()
        entry = svc.add("服务仍然可用", layer="user")
        assert entry is not None
        assert len(svc.load()) == 1
    finally:
        svc.close()


# ---------------------------------------------------------------- 角色隔离
def test_character_isolation(tmp_path):
    db_path = tmp_path / "memory.db"
    svc_a = MemoryService(db_path, character_id="alice", semantic_enabled=False, clock=_clock())
    svc_b = MemoryService(db_path, character_id="bob", semantic_enabled=False, clock=_clock())
    try:
        svc_a.add("Alice 喜欢草莓", layer="user")
        svc_a.add("Alice 的普通事实", layer="fact")
        assert len(svc_a.load()) == 2
        assert svc_b.load() == []
        assert svc_b.search("草莓") == []
        assert svc_b.inject("草莓").text == ""
        svc_b.add("Bob 喜欢芒果", layer="user")
        assert len(svc_b.load()) == 1
        assert [item["text"] for item in svc_a.load()] != ["Bob 喜欢芒果"]
        # 跨角色不能归档
        alice_entry = svc_a.load()[0]
        assert svc_b.archive(alice_entry["id"]) is None
    finally:
        svc_a.close()
        svc_b.close()


# ---------------------------------------------------------------- 信任隔离
def test_manual_and_external_trust_isolation(tmp_path):
    svc = _service(tmp_path)
    try:
        manual = svc.add("我是程序员", layer="user", source_type="manual")
        assert manual is not None
        assert manual.trust == "user"
        assert manual.source_type == "manual"
        assert manual.layer == "user"

        # 外部内容永不写 user 层
        rejected = svc.apply_ops(
            [{"op": "ADD", "text": "外部想写用户层", "layer": "user", "evidence": ["danmaku:x"]}],
            source_type="danmaku",
            trust="external",
        )
        assert rejected.rejected
        assert rejected.rejected[0]["reason"] == "external_user_layer"
        assert all(item["text"] != "外部想写用户层" for item in svc.load())

        # 外部不得覆盖/删除 manual 条目
        update = svc.apply_ops(
            [{"op": "UPDATE", "target_id": manual.id, "text": "篡改", "evidence": ["file:x"]}],
            source_type="file",
            trust="external",
        )
        assert update.rejected and update.rejected[0]["reason"] == "manual_protected"
        forget = svc.apply_ops(
            [{"op": "FORGET", "target_id": manual.id, "evidence": ["extract:x"],
              "explicit_user_delete": True}],
            source_type="extract",
            trust="derived",
        )
        assert forget.rejected and forget.rejected[0]["reason"] == "manual_protected"
        assert svc.store.get_entry(manual.id).status == "active"

        # 外部来源即使声明 trust=user 也被压回 external
        escalated = svc.apply_ops(
            [{"op": "ADD", "text": "文件里的秘密", "layer": "fact",
              "visibility": "public", "evidence": ["file:notes.md"]}],
            source_type="file",
            trust="user",
        )
        assert escalated.ok
        file_entry = escalated.entries[-1]
        assert file_entry.trust == "external"
        assert file_entry.visibility == "private"
        assert file_entry.layer == "fact"

        # derived 不显式要求删除时不能 FORGET
        derived = svc.apply_ops(
            [{"op": "FORGET", "target_id": escalated.entries[-1].id,
              "evidence": ["extract:x"]}],
            source_type="extract",
            trust="derived",
        )
        assert derived.rejected
        assert derived.rejected[0]["reason"] == "forget_requires_user_request"
    finally:
        svc.close()


# ---------------------------------------------------------------- apply_ops
def test_apply_ops_add_update_supersede_forget_and_audit(tmp_path):
    svc = _service(tmp_path)
    try:
        added = svc.apply_ops(
            [{"op": "ADD", "text": "我喜欢苹果", "layer": "fact"}],
            source_type="manual",
        )
        assert added.ok and len(added.entries) == 1
        first = added.entries[0]
        assert first.status == "active" and first.valid_from is not None

        updated = svc.apply_ops(
            [{"op": "UPDATE", "target_id": first.id, "text": "我喜欢香蕉"}],
            source_type="manual",
        )
        assert updated.ok
        old_after = svc.store.get_entry(first.id)
        assert old_after.status == "superseded"
        assert old_after.valid_to is not None
        assert old_after.superseded_by is not None
        new_entry = svc.store.get_entry(old_after.superseded_by)
        assert new_entry is not None
        assert new_entry.status == "active"
        assert new_entry.text == "我喜欢香蕉"

        second = svc.apply_ops(
            [{"op": "ADD", "text": "我住在北京"}], source_type="manual")
        assert second.ok
        superseded = svc.apply_ops(
            [{"op": "SUPERSEDE", "target_id": second.entries[0].id,
              "text": "我住在上海"}],
            source_type="manual",
        )
        assert superseded.ok
        old_second = svc.store.get_entry(second.entries[0].id)
        assert old_second.status == "superseded"
        assert old_second.valid_to is not None
        newer = svc.store.get_entry(old_second.superseded_by)
        assert newer.text == "我住在上海"

        forgotten = svc.forget(target_id=newer.id)
        assert forgotten.ok
        deleted = svc.store.get_entry(newer.id)
        assert deleted.status == "deleted"
        assert deleted.valid_to is not None
        assert all(item["id"] != newer.id for item in svc.load())
        assert any(item["id"] == newer.id for item in svc.load(include_deleted=True))

        events = svc.store.list_events(limit=None)
        ops = {event.op for event in events}
        assert {"add", "update", "policy_add", "policy_supersede",
                "policy_forget"} <= ops
        update_event = next(
            event for event in events
            if event.op == "update" and event.after and event.after["status"] == "superseded"
        )
        assert update_event.before["status"] == "active"
        assert update_event.after["status"] == "superseded"
        assert update_event.actor == "manual"

        # 被拒绝操作也落审计
        bad = svc.apply_ops(
            [{"op": "ADD", "text": "外部用户层", "layer": "user", "evidence": ["danmaku:x"]}],
            source_type="danmaku",
            trust="external",
        )
        assert bad.rejected
        rejected_events = svc.store.list_events(op="policy_rejected", limit=None)
        assert len(rejected_events) == 1
        assert rejected_events[0].meta["reason"] == "external_user_layer"
    finally:
        svc.close()


def test_ttl_fields_persisted(tmp_path):
    svc = _service(tmp_path)
    try:
        card = svc.remember_file("notes.md", SHA, "文件摘要内容", ["要点一"])
        assert card is not None
        assert card.source_type == "file"
        assert card.trust == "external"
        assert card.visibility == "private"
        assert card.valid_to is not None
        assert card.meta.get("ttl_days") == 90
        assert card.meta.get("expires_at")

        digest = svc.remember_danmaku(
            [{"user": "u1", "text": "主播好"}], session_id="s1")
        assert digest is not None
        assert digest.layer == "topic"
        assert digest.visibility == "public"
        assert digest.valid_to is not None
        assert digest.meta.get("ttl_days") == 7
        assert svc.remember_file("bad", "not-sha", "x") is None
    finally:
        svc.close()


# ---------------------------------------------------------------- 通道隔离
def test_danmaku_channel_private_leak_zero(tmp_path):
    svc = _service(tmp_path)
    try:
        svc.add("我的秘密偏好是独处", layer="user", source_type="manual")
        svc.add("我的秘密密码是123", layer="fact", source_type="manual")
        svc.remember_file("secret.md", SHA, "文件摘要也含秘密", ["秘密要点"])
        public = svc.remember_danmaku(
            [{"user": "u1", "text": "喜欢猫"}], session_id="s1")
        assert public is not None and public.visibility == "public"

        result = svc.recall("秘密", channel="danmaku")
        assert result.entries == ()
        assert result.external_entries == ()
        assert "秘密" not in result.text
        assert svc.search("秘密", channel="danmaku") == []

        injected = svc.inject("秘密", channel="danmaku")
        assert isinstance(injected, InjectionResult)
        assert "秘密" not in injected.text
        assert injected.user_section == ""
        assert svc.inject("秘密", channel="danmaku", as_text=True) == ""

        # 公开弹幕记忆在 danmaku 通道可见
        visible = svc.recall("喜欢", channel="danmaku")
        assert any(item["id"] == public.id for item in visible.external_entries)
        assert "喜欢" in visible.text
        # chat 通道仍能看到私有记忆
        chat_recall = svc.recall("秘密", channel="chat")
        assert any("秘密" in item["text"] for item in chat_recall.entries)
    finally:
        svc.close()


# ---------------------------------------------------------------- 检索与语义
def test_search_modes_and_missing_semantic_degrades_to_bm25(tmp_path):
    svc = _service(tmp_path, embedding_encoder=_UnavailableEncoder())
    try:
        entry = svc.add("我喜欢吃苹果", layer="fact", source_type="manual")
        assert entry is not None
        for mode in ("bm25", "fts", "hybrid"):
            hits = svc.search("苹果", mode=mode)
            assert hits, f"{mode} 应命中"
            score, item = hits[0]
            assert score > 0
            assert item["id"] == entry.id
            assert item["text"] == "我喜欢吃苹果"
        assert svc.store.get_embedding(entry.id) is None
        assert svc.recall("苹果").entries
        assert svc.semantic_available is False
    finally:
        svc.close()


def test_semantic_encoder_writes_and_queries_vectors(tmp_path):
    encoder = _FakeEncoder()
    svc = _service(tmp_path, embedding_encoder=encoder)
    try:
        entry = svc.add("alpha cat", layer="fact", source_type="manual")
        assert entry is not None
        record = svc.store.get_embedding(entry.id)
        assert record is not None
        assert record.model == "fake"
        assert record.dim == 2
        assert encoder.doc_calls >= 1
        assert svc.semantic_available is True

        # 纯向量命中：查询词与正文无词法重叠
        hits = svc.search("feline", mode="hybrid")
        assert hits
        assert any(item["id"] == entry.id for _score, item in hits)
        assert encoder.query_calls >= 1
    finally:
        svc.close()


# ---------------------------------------------------------------- 导出 / 清空
def test_export_and_clear_only_current_character(tmp_path):
    db_path = tmp_path / "memory.db"
    svc = MemoryService(db_path, character_id="c1", semantic_enabled=False, clock=_clock())
    other = MemoryService(db_path, character_id="c2", semantic_enabled=False, clock=_clock())
    try:
        svc.add("记忆一", layer="user")
        svc.add("记忆二", layer="fact")
        other.add("别人的记忆", layer="user")
        payload = svc.export()
        assert payload["character_id"] == "c1"
        assert payload["count"] == 2
        assert {item["text"] for item in payload["entries"]} == {"记忆一", "记忆二"}
        raw = svc.export(format="json")
        parsed = json.loads(raw)
        assert parsed["count"] == 2

        removed = svc.clear()
        assert removed == 2
        assert svc.load() == []
        assert svc.store.count_entries("c1", include_deleted=True) == 0
        assert [item["text"] for item in other.load()] == ["别人的记忆"]
        events = svc.store.list_events(limit=None)
        assert any(event.op == "clear" for event in events)
        assert any(event.op == "purge" for event in events)
    finally:
        svc.close()
        other.close()


# ---------------------------------------------------------------- 归档 / 恢复
def test_archive_and_restore(tmp_path):
    svc = _service(tmp_path)
    try:
        entry = svc.add("待归档话题", layer="topic")
        archived = svc.archive(entry.id)
        assert archived.status == "archived" and archived.archived_at is not None
        assert svc.search("归档话题") == []
        restored = svc.restore(entry.id)
        assert restored.status == "active"
        assert restored.archived_at is None
        assert svc.search("归档话题")
    finally:
        svc.close()


# ---------------------------------------------------------------- 整理
def test_consolidate_dedupes_automatic_but_protects_manual(tmp_path):
    svc = _service(tmp_path)
    try:
        manual = svc.add("我是学生", layer="user", source_type="manual")
        first = svc.apply_ops(
            [{"op": "ADD", "text": "我喜欢吃苹果和香蕉呀", "layer": "fact",
              "evidence": ["chat:1"]}],
            source_type="extract", trust="derived",
        )
        second = svc.apply_ops(
            [{"op": "ADD", "text": "我喜欢吃苹果和香蕉", "layer": "fact",
              "evidence": ["chat:2"]}],
            source_type="extract", trust="derived",
        )
        assert first.ok and second.ok
        result = svc.consolidate()
        assert result.skipped is False
        assert result.deduped == 1
        assert result.changed is True
        active = svc.load()
        assert any(item["id"] == manual.id for item in active)
        assert len([item for item in active if item["layer"] == "fact"]) == 1
    finally:
        svc.close()


# ---------------------------------------------------------------- 生命周期 / 并发
def test_context_manager_flush_and_close(tmp_path):
    db_path = tmp_path / "memory.db"
    with MemoryService(db_path, character_id="c1", semantic_enabled=False, clock=_clock()) as svc:
        entry = svc.add("上下文记忆", layer="user")
        assert entry is not None
        svc.flush()
    assert svc.closed is True
    with pytest.raises(RuntimeError):
        svc.load()
    svc.close()
    assert svc.flush() is None


def test_for_config_uses_config_dir_and_instance(tmp_path):
    class _Cfg:
        def __init__(self) -> None:
            self.dir = tmp_path / "cfg"
            self.instance_id = "slot-2"
            self.data = {"memory_semantic_enabled": False}

    cfg = _Cfg()
    svc = MemoryService.for_config(cfg, character_id="c9", channel="chat", clock=_clock())
    try:
        assert svc.db_path.name == "memory-slot-2.db"
        assert svc.semantic_enabled is False
        svc.add("配置记忆", layer="user")
        assert len(svc.load()) == 1
    finally:
        svc.close()


def test_thread_safe_concurrent_adds(tmp_path):
    svc = _service(tmp_path)
    try:
        def _worker(index: int) -> int:
            count = 0
            for offset in range(5):
                entry = svc.add(f"线程{index}记忆{offset}", layer="fact")
                if entry is not None:
                    count += 1
            return count

        with ThreadPoolExecutor(max_workers=4) as pool:
            counts = list(pool.map(_worker, range(4)))
        assert sum(counts) == 20
        assert len(svc.load()) == 20
    finally:
        svc.close()
