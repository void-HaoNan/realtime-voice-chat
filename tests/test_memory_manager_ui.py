# -*- coding: utf-8 -*-
"""记忆管理域完整 UI（2026-12-19 记忆 P1）：搜索 / 导出 / 导入 / 归档视图 / 清空确认。

纪律：走真实 ``ChatMemoryDialog`` + 真实 SQLite ``MemoryService``；文件对话框用
可注入替身，不弹系统模态框；只有清空确认按既有口径 monkeypatch ``QMessageBox.question``。
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton

from pet.chat.ai_settings_page import ChatMemoryDialog
from pet.memory import MemoryService
from pet.memory.models import LAYERS
from pet.memory.text import LAYER_LABELS, is_archived

app = QApplication.instance() or QApplication([])

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


def _clock(start: datetime = NOW, step_seconds: int = 1):
    state = {"now": start}

    def tick() -> str:
        value = state["now"]
        state["now"] = value + timedelta(seconds=step_seconds)
        return value.isoformat()

    return tick


def _service(tmp_path, **kwargs) -> MemoryService:
    kwargs.setdefault("semantic_enabled", False)
    kwargs.setdefault("clock", _clock())
    return MemoryService(tmp_path / "memory.db", character_id="c1", **kwargs)


class _UnavailableEncoder:
    model_name = "missing"

    def available(self) -> bool:
        return False

    def encode_document(self, _value: str):
        raise AssertionError("不可用编码器不应被调用")

    def encode_query(self, _value: str):
        raise AssertionError("不可用编码器不应被调用")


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


class _FakeFileDialog:
    def __init__(self, save_path=None, open_path=None):
        self.save_path = save_path
        self.open_path = open_path
        self.save_calls: list[tuple] = []
        self.open_calls: list[tuple] = []

    def get_save_file_name(self, _parent, caption, directory, filt):
        self.save_calls.append((caption, directory, filt))
        path = str(self.save_path) if self.save_path else ""
        return (path, "JSON 文件 (*.json)")

    def get_open_file_name(self, _parent, caption, directory, filt):
        self.open_calls.append((caption, directory, filt))
        path = str(self.open_path) if self.open_path else ""
        return (path, "JSON 文件 (*.json)")


def _labels(dialog: ChatMemoryDialog) -> list[str]:
    return [label.text() for label in dialog.findChildren(QLabel)]


# ---------------------------------------------------------------- 搜索
def test_empty_and_filled_search_shows_four_layer_groups(tmp_path):
    svc = _service(tmp_path)
    try:
        dialog = ChatMemoryDialog(svc)
        try:
            assert dialog._row_count() == 1  # 空态提示行
            assert dialog.clear_btn.isEnabled() is False
            assert dialog.search_edit.objectName() == "chat-memory-search"

            svc.add("我不吃辣", layer="user")
            svc.add("周三有课", layer="fact")
            svc.add("别再把配置删了", layer="lesson")
            svc.add("那个 Bug", layer="topic")
            dialog._reload()
            assert dialog._row_count() == 4
            labels = _labels(dialog)
            for layer in LAYERS:
                assert any(LAYER_LABELS[layer] in label for label in labels), layer

            dialog.search_edit.setText("不吃辣")
            dialog._flush_search()
            assert dialog._row_count() == 1
            assert any("我不吃辣" in label for label in _labels(dialog))

            dialog.search_edit.setText("不存在的词")
            dialog._flush_search()
            assert dialog._row_count() == 1
            assert any("没有找到" in label for label in _labels(dialog))

            dialog.search_edit.setText("")
            dialog._flush_search()
            assert dialog._row_count() == 4
            assert dialog.clear_btn.isEnabled() is True
        finally:
            dialog.close()
    finally:
        svc.close()


def test_semantic_search_falls_back_to_bm25_without_encoder(tmp_path):
    svc = MemoryService(
        tmp_path / "memory.db",
        character_id="c1",
        semantic_enabled=True,
        embedding_encoder=_UnavailableEncoder(),
        clock=_clock(),
    )
    try:
        svc.add("alpha cat", layer="fact")
        svc.add("beta dog", layer="fact")
        assert svc.semantic_available is False
        dialog = ChatMemoryDialog(svc)
        try:
            assert dialog._row_count() == 2
            dialog.search_edit.setText("alpha")
            dialog._flush_search()
            assert dialog._row_count() == 1
            assert any("alpha cat" in label for label in _labels(dialog))
        finally:
            dialog.close()
    finally:
        svc.close()


def test_semantic_search_uses_vectors_when_encoder_available(tmp_path):
    encoder = _FakeEncoder()
    svc = MemoryService(
        tmp_path / "memory.db",
        character_id="c1",
        semantic_enabled=True,
        embedding_encoder=encoder,
        clock=_clock(),
    )
    try:
        svc.add("alpha cat", layer="fact")
        svc.add("beta dog", layer="fact")
        dialog = ChatMemoryDialog(svc)
        try:
            dialog.search_edit.setText("feline")
            dialog._flush_search()
            assert dialog._row_count() == 1
            assert any("alpha cat" in label for label in _labels(dialog))
            assert encoder.query_calls >= 1
        finally:
            dialog.close()
    finally:
        svc.close()


# ---------------------------------------------------------------- 导出
def test_export_writes_complete_json_and_uses_injected_dialog(tmp_path):
    svc = _service(tmp_path)
    try:
        svc.add("我不吃辣", layer="user")
        svc.add("周三有课", layer="fact")
        svc.add("别删配置", layer="lesson")
        topic = svc.add("旧话题", layer="topic")
        svc.archive(topic.id)

        out = tmp_path / "backup" / "mem.json"
        fake = _FakeFileDialog(save_path=out)
        default_path = tmp_path / "suggested.json"
        dialog = ChatMemoryDialog(
            svc, file_dialog=fake, default_export_path=default_path)
        try:
            result = dialog._export_memory()
            assert result == out and out.exists()
            assert fake.save_calls and fake.save_calls[0][1] == str(default_path)

            payload = json.loads(out.read_text(encoding="utf-8"))
            assert payload["version"] == 1
            assert payload["format"] == "dsh-pet-memory"
            assert payload["character_id"] == "c1"
            assert payload["exported_at"]
            assert payload["count"] == 4
            assert payload["layers"] == {
                "user": 1, "fact": 1, "lesson": 1, "topic": 1}
            assert payload["status_counts"].get("archived") == 1
            entries = {item["text"]: item for item in payload["entries"]}
            assert set(entries) == {"我不吃辣", "周三有课", "别删配置", "旧话题"}
            assert entries["旧话题"]["status"] == "archived"
            assert entries["旧话题"]["archived_at"]
            for item in payload["entries"]:
                for key in ("layer", "source_type", "trust", "status",
                            "created_at", "updated_at"):
                    assert key in item, key
            assert "已导出" in dialog.status_label.text()
        finally:
            dialog.close()
    finally:
        svc.close()


# ---------------------------------------------------------------- 导入
def test_import_merges_dedupes_and_isolates_trust(tmp_path, monkeypatch):
    svc = _service(tmp_path)
    try:
        manual = svc.add("我不吃辣", layer="user", source_type="manual")
        svc.add("周三有课", layer="fact", source_type="chat")
        payload = {
            "version": 1,
            "entries": [
                {"id": manual.id, "text": "我不吃辣", "layer": "fact",
                 "source_type": "chat", "trust": "derived"},
                {"text": "周三有课", "layer": "fact",
                 "source_type": "chat", "trust": "derived"},
                {"text": "我喜欢猫", "layer": "user",
                 "source_type": "manual", "trust": "user"},
                {"text": "弹幕摘要", "layer": "user",
                 "source_type": "file", "trust": "user"},
                {"text": "自动推断", "layer": "user",
                 "source_type": "chat", "trust": "derived"},
                {"text": "我喜欢猫", "layer": "fact",
                 "source_type": "chat", "trust": "derived"},
                {"text": "   ", "layer": "fact"},
                "not-a-dict",
            ],
        }
        source = tmp_path / "import.json"
        source.write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        fake = _FakeFileDialog(open_path=source)
        warnings: list[tuple] = []
        monkeypatch.setattr(
            "pet.chat.ai_settings_page.QMessageBox.warning",
            lambda *args, **kwargs: warnings.append(args),
        )
        dialog = ChatMemoryDialog(svc, file_dialog=fake)
        try:
            summary = dialog._import_memory()
            assert summary is not None
            assert summary["added"] == 3
            assert summary["duplicates"] == 3
            assert summary["invalid"] == 2
            assert summary["rejected"] == 0
            assert warnings == []

            entries = {entry["text"]: entry for entry in svc.load()}
            assert len(entries) == 5
            assert entries["我不吃辣"]["layer"] == "user"
            assert entries["我不吃辣"]["source_type"] == "manual"
            assert entries["我不吃辣"]["trust"] == "user"
            assert entries["周三有课"]["layer"] == "fact"
            assert entries["我喜欢猫"]["layer"] == "user"
            assert entries["我喜欢猫"]["trust"] == "user"
            assert entries["弹幕摘要"]["layer"] == "fact"
            assert entries["弹幕摘要"]["trust"] == "external"
            assert entries["自动推断"]["layer"] == "fact"
            assert entries["自动推断"]["trust"] == "derived"
            assert "导入完成" in dialog.status_label.text()
        finally:
            dialog.close()
    finally:
        svc.close()


def test_import_rejects_invalid_format_and_keeps_memory(tmp_path, monkeypatch):
    svc = _service(tmp_path)
    try:
        svc.add("保留", layer="fact")
        warnings: list[tuple] = []
        monkeypatch.setattr(
            "pet.chat.ai_settings_page.QMessageBox.warning",
            lambda *args, **kwargs: warnings.append(args),
        )
        bad = tmp_path / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        fake = _FakeFileDialog(open_path=bad)
        dialog = ChatMemoryDialog(svc, file_dialog=fake)
        try:
            assert dialog._import_memory() is None
            assert len(warnings) == 1
            bad_format = tmp_path / "bad-format.json"
            bad_format.write_text(json.dumps({"entries": "nope"}), encoding="utf-8")
            fake.open_path = bad_format
            assert dialog._import_memory() is None
            assert len(warnings) == 2
            assert [entry["text"] for entry in svc.load()] == ["保留"]
        finally:
            dialog.close()
    finally:
        svc.close()


# ---------------------------------------------------------------- 归档视图
def test_archive_view_shows_archived_and_superseded_and_restores(tmp_path):
    svc = _service(tmp_path)
    try:
        active = svc.add("当前事实", layer="fact")
        archived = svc.add("归档话题", layer="topic")
        svc.archive(archived.id)
        old = svc.add("旧事实", layer="fact")
        new = svc.add("新事实", layer="fact")
        svc.store.update_entry(
            old.id, actor="user", status="superseded", superseded_by=new.id)

        dialog = ChatMemoryDialog(svc)
        try:
            # 主视图只显示生效中的记忆（归档/已被替换不进主列表）
            assert dialog._row_count() == 2
            dialog.archive_toggle.setChecked(True)
            app.processEvents()
            assert dialog._row_count() == 2
            assert dialog.findChild(QLabel, "chat-memory-archive-archived") is not None
            assert dialog.findChild(QLabel, "chat-memory-archive-superseded") is not None
            restore_archived = dialog.findChild(
                QPushButton, f"chat-memory-restore-{archived.id}")
            restore_old = dialog.findChild(
                QPushButton, f"chat-memory-restore-{old.id}")
            assert restore_archived is not None
            assert restore_old is not None
            assert dialog.findChild(
                QPushButton, f"chat-memory-restore-{active.id}") is None

            restore_archived.click()
            app.processEvents()
            restored = next(entry for entry in svc.load() if entry["id"] == archived.id)
            assert restored["status"] == "active" and restored["archived_at"] is None
            assert is_archived(restored, datetime.now().astimezone()) is False
            assert dialog._row_count() == 1

            restore_old.click()
            app.processEvents()
            restored_old = next(entry for entry in svc.load() if entry["id"] == old.id)
            assert restored_old["status"] == "active"
            assert restored_old["superseded_by"] is None
            # 恢复旧事实会把冲突的新事实归档，避免两条互相矛盾的 active 记忆并存
            restored_new = next(entry for entry in svc.load() if entry["id"] == new.id)
            assert restored_new["status"] == "archived"
            assert dialog._row_count() == 1  # 归档视图只剩被归档的新事实
        finally:
            dialog.close()
    finally:
        svc.close()


# ---------------------------------------------------------------- 删除 / 清空确认
def test_delete_is_permanent_and_clear_requires_confirmation(tmp_path, monkeypatch):
    svc = _service(tmp_path)
    try:
        first = svc.add("记忆一", layer="fact")
        svc.add("记忆二", layer="user")
        dialog = ChatMemoryDialog(svc)
        try:
            assert dialog._row_count() == 2
            delete_btn = dialog.findChild(
                QPushButton, f"chat-memory-delete-{first.id}")
            assert delete_btn is not None

            monkeypatch.setattr(
                "pet.chat.ai_settings_page.QMessageBox.question",
                lambda *args, **kwargs: QMessageBox.StandardButton.No,
            )
            delete_btn.click()
            app.processEvents()
            assert dialog._row_count() == 2

            monkeypatch.setattr(
                "pet.chat.ai_settings_page.QMessageBox.question",
                lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
            )
            delete_btn.click()
            app.processEvents()
            assert dialog._row_count() == 1
            assert all(entry["id"] != first.id for entry in svc.load())
            assert all(
                entry.id != first.id
                for entry in svc.store.list_entries("c1", include_deleted=True))

            monkeypatch.setattr(
                "pet.chat.ai_settings_page.QMessageBox.question",
                lambda *args, **kwargs: QMessageBox.StandardButton.No,
            )
            dialog._clear_all()
            assert len(svc.load()) == 1

            monkeypatch.setattr(
                "pet.chat.ai_settings_page.QMessageBox.question",
                lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
            )
            dialog._clear_all()
            assert svc.load() == []
            assert dialog._row_count() == 1  # 空态提示行
            assert dialog.clear_btn.isEnabled() is False
        finally:
            dialog.close()
    finally:
        svc.close()


# ---------------------------------------------------------------- ChatMemory 桥接集成
def test_chat_memory_facade_supports_search_export_and_import(tmp_path, monkeypatch):
    import pet.modern_settings_dialog as settings_mod
    from pet.chat.ai_settings_page import _AiSettingsPage
    from pet.chat.memory import ChatMemory, memory_path
    from pet.config import Config

    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)
    config = Config(tmp_path)
    path = memory_path(config.dir, "", str(config.get("character")))
    memory = ChatMemory(path)
    memory.add("我不吃辣", layer="user")
    page = _AiSettingsPage(config)
    try:
        dialog = page._open_memory_manager()
        try:
            assert dialog._row_count() == 1
            dialog.search_edit.setText("吃辣")
            app.processEvents()
            assert dialog._row_count() == 1

            out = tmp_path / "chat-export.json"
            fake = _FakeFileDialog(save_path=out)
            dialog._file_dialog = fake
            assert dialog._export_memory() == out
            payload = json.loads(out.read_text(encoding="utf-8"))
            assert payload["count"] == 1

            dialog.search_edit.setText("")
            app.processEvents()
            source = tmp_path / "chat-import.json"
            source.write_text(json.dumps({
                "entries": [{
                    "text": "新记忆", "layer": "fact",
                    "source_type": "manual", "trust": "user",
                }],
            }, ensure_ascii=False), encoding="utf-8")
            fake.open_path = source
            summary = dialog._import_memory()
            assert summary is not None and summary["added"] == 1
            assert {entry["text"] for entry in memory.load()} == {"我不吃辣", "新记忆"}
        finally:
            dialog.close()
            dialog.deleteLater()
    finally:
        page.deleteLater()


# ---------------------------------------------------------------- 设置域 / 搜索 / 指南
def test_memory_domain_search_aliases_and_guide_cover_manager_features():
    from pet import settings_memory_domain, settings_page_guide, settings_search

    for alias in ("记忆搜索", "记忆导出", "记忆导入", "记忆归档"):
        assert settings_search.ROW_ALIASES.get(alias) == ("chat_memory_manage",), alias

    description = settings_memory_domain.DESCRIPTION
    for word in ("按角色", "本机", "查看与管理", "语义召回", "外部",
                 "搜索", "导出", "导入", "归档"):
        assert word in description, word

    guide = settings_page_guide.SECTION_GUIDE["记忆"]
    for word in ("语义召回", "外部", "搜索", "导出", "导入", "归档"):
        assert word in guide, word
