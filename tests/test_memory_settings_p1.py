# -*- coding: utf-8 -*-
"""记忆设置域与配置键 P1（2026-12-19，§3.2）。

覆盖：
1. 新配置键 ``memory_semantic_enabled`` / ``chat_memory_external_write`` 默认 True、
   非法值归一（字符串布尔/脏值）、保存与 reload 白名单、显式 null 不覆盖内存；
2. 记忆域新增两行由 ``_AiSettingsPage`` 构造、被「记忆」独立域认领，保存走
   ``ai_page.save()`` / ``_write_config()`` 既有写回链路；
3. 「已修改」标记与单项改回默认对新行生效；
4. 搜索别名命中（语义召回 / 向量 / 外部记忆 / 弹幕记忆 / 文件记忆）；
5. 页组指南与域说明如实描述语义召回与外部内容隔离，不宣传未落地的导出/导入。
"""
from __future__ import annotations

import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel

import pet.modern_settings_dialog as settings_mod
from pet import config as config_mod
from pet import settings_page_guide, settings_search
from pet.config import Config
from pet.modern_settings_dialog import ModernSettingsDialog, SettingRow

app = QApplication.instance() or QApplication([])

NEW_KEYS = ("memory_semantic_enabled", "chat_memory_external_write", "voice_chat_memory_enabled")


def _raw_config(tmp_path, data: dict):
    directory = tmp_path / config_mod.APP_DIR_NAME
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "config.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def _stub_autostart(monkeypatch):
    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)
    monkeypatch.setattr(
        settings_mod.autostart_mod, "set_enabled", lambda _value: True)


def _dialog(tmp_path, monkeypatch):
    _stub_autostart(monkeypatch)
    dialog = ModernSettingsDialog(Config(base=tmp_path), include_ai=True)
    dialog.show()
    app.processEvents()
    return dialog


def _row(dialog, key: str) -> SettingRow:
    row = dialog.findChild(SettingRow, f"settingRow_{key}")
    assert row is not None, f"缺少设置行 {key}"
    return row


def _reveal(dialog, row: SettingRow) -> None:
    page = row.parentWidget()
    while page is not None and dialog.pages.indexOf(page) < 0:
        page = page.parentWidget()
    assert page is not None, f"{row.objectName()} 不在任何设置域页里"
    dialog.sidebar.setCurrentRow(dialog.pages.indexOf(page))
    app.processEvents()


def _matches(dialog, query: str) -> list[str]:
    dialog.search_edit.setText("")
    app.processEvents()
    dialog.search_edit.setText(query)
    app.processEvents()
    return [row.objectName()[len("settingRow_"):] for row in dialog._search_matches]


# ------------------------------------------------------------------ 配置键
def test_new_memory_keys_default_to_enabled(tmp_path):
    cfg = Config(base=tmp_path)
    for key in NEW_KEYS:
        assert cfg.data[key] is True, key
        assert cfg.get(key) is True, key


def test_dirty_string_values_are_normalized_on_load(tmp_path):
    _raw_config(tmp_path, {
        "memory_semantic_enabled": "false",
        "chat_memory_external_write": "no",
    })
    cfg = Config(base=tmp_path)
    assert cfg.get("memory_semantic_enabled") is False
    assert cfg.get("chat_memory_external_write") is False

    _raw_config(tmp_path, {
        "memory_semantic_enabled": "not-a-bool",
        "chat_memory_external_write": 123,
    })
    cfg = Config(base=tmp_path)
    assert cfg.get("memory_semantic_enabled") is True
    assert cfg.get("chat_memory_external_write") is True


def test_set_normalizes_new_memory_keys(tmp_path):
    cfg = Config(base=tmp_path)
    cfg.set("memory_semantic_enabled", "off")
    cfg.set("chat_memory_external_write", "0")
    assert cfg.get("memory_semantic_enabled") is False
    assert cfg.get("chat_memory_external_write") is False
    cfg.set("memory_semantic_enabled", "yes")
    cfg.set("chat_memory_external_write", "bogus")
    assert cfg.get("memory_semantic_enabled") is True
    assert cfg.get("chat_memory_external_write") is True


def test_new_keys_save_and_reload_through_whitelist(tmp_path):
    cfg = Config(base=tmp_path)
    cfg.set("memory_semantic_enabled", False)
    cfg.set("chat_memory_external_write", False)
    assert cfg.save() is True
    reopened = Config(base=tmp_path)
    assert reopened.get("memory_semantic_enabled") is False
    assert reopened.get("chat_memory_external_write") is False

    # reload 白名单：盘上值被采纳；显式 null 不采纳、保留内存现值（与既有记忆键同规）
    cfg.set("memory_semantic_enabled", True)
    cfg.set("chat_memory_external_write", True)
    cfg.reload()
    assert cfg.get("memory_semantic_enabled") is False
    assert cfg.get("chat_memory_external_write") is False

    raw = json.loads(cfg.path.read_text(encoding="utf-8"))
    raw["memory_semantic_enabled"] = None
    raw["chat_memory_external_write"] = None
    cfg.path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    cfg.set("memory_semantic_enabled", True)
    cfg.set("chat_memory_external_write", True)
    cfg.reload()
    assert cfg.get("memory_semantic_enabled") is True
    assert cfg.get("chat_memory_external_write") is True


# --------------------------------------------------------------- 设置页与记忆域
def test_settings_page_toggles_write_back_and_reopen(tmp_path):
    from pet.chat.ai_settings_page import _AiSettingsPage

    cfg = Config(base=tmp_path)
    page = _AiSettingsPage(cfg)
    try:
        assert page.memory_semantic_enabled.isChecked() is True
        assert page.chat_memory_external_write.isChecked() is True
        page.memory_semantic_enabled.setChecked(False)
        page.chat_memory_external_write.setChecked(False)
        page.save()
        assert cfg.get("memory_semantic_enabled") is False
        assert cfg.get("chat_memory_external_write") is False

        reopened = _AiSettingsPage(cfg)
        try:
            assert reopened.memory_semantic_enabled.isChecked() is False
            assert reopened.chat_memory_external_write.isChecked() is False
        finally:
            reopened.deleteLater()
    finally:
        page.deleteLater()


def test_memory_domain_claims_all_rows_in_order(tmp_path, monkeypatch):
    from pet.settings_memory_domain import ROW_KEYS

    dialog = _dialog(tmp_path, monkeypatch)
    try:
        index = next(i for i in range(dialog.sidebar.count())
                     if dialog.sidebar.item(i).text() == "记忆")
        memory_page = dialog.pages.widget(index)
        rows = []
        for key in ROW_KEYS:
            row = _row(dialog, key)
            assert memory_page.isAncestorOf(row), key
            rows.append(row)
        assert "待分类（开发期）" not in [lb.text() for lb in dialog.findChildren(QLabel)]
        section = dialog.findChild(SettingRow, "settingRow_memory_semantic_enabled").parentWidget()
        while section is not None and not hasattr(section, "rows"):
            section = section.parentWidget()
        assert [row.objectName() for row in section.rows] == [
            f"settingRow_{key}" for key in ROW_KEYS
        ]
    finally:
        dialog.close()
        app.processEvents()


def test_new_rows_show_modified_mark_reset_and_save_via_dialog(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        for key in NEW_KEYS:
            row = _row(dialog, key)
            _reveal(dialog, row)
            assert row.control.isChecked() is True
            assert row.modified_mark.isHidden()
            assert row.default_reset_button.isHidden()

            row.control.setChecked(False)
            app.processEvents()
            assert not row.modified_mark.isHidden(), key
            assert not row.default_reset_button.isHidden(), key
            assert "默认：开" in row.default_reset_button.toolTip()

            row.default_reset_button.click()
            app.processEvents()
            assert row.control.isChecked() is True, key
            assert row.modified_mark.isHidden(), key
            assert row.default_reset_button.isHidden(), key

        for key in NEW_KEYS:
            _row(dialog, key).control.setChecked(False)
        app.processEvents()
        assert dialog._write_config() is True
        reopened = Config(base=tmp_path)
        assert reopened.get("memory_semantic_enabled") is False
        assert reopened.get("chat_memory_external_write") is False
        assert reopened.get("voice_chat_memory_enabled") is False
    finally:
        dialog.close()
        app.processEvents()


# ------------------------------------------------------------------ 搜索与指南
def test_search_aliases_hit_new_memory_rows(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        expected = {
            "语义召回": "memory_semantic_enabled",
            "向量": "memory_semantic_enabled",
            "向量召回": "memory_semantic_enabled",
            "外部记忆": "chat_memory_external_write",
            "文件记忆": "chat_memory_external_write",
            "语音记忆": "voice_chat_memory_enabled",
            "语音对话记忆": "voice_chat_memory_enabled",
        }
        for query, key in expected.items():
            keys = _matches(dialog, query)
            assert key in keys, f"搜「{query}」未命中 {key}（实得 {keys}）"
        # 未落地的导出/导入不登记别名，避免搜索指向不存在的入口。
        assert "导出" not in settings_search.ROW_ALIASES
        assert "导入" not in settings_search.ROW_ALIASES
    finally:
        dialog.close()
        app.processEvents()


def test_page_guide_and_domain_description_mention_new_switches():
    guide = settings_page_guide.SECTION_GUIDE["记忆"]
    assert "语义召回" in guide
    assert "外部" in guide

    from pet.settings_memory_domain import DESCRIPTION

    assert "按角色" in DESCRIPTION and "本机" in DESCRIPTION
    assert "查看与管理" in DESCRIPTION
    assert "语义召回" in DESCRIPTION
    assert "外部" in DESCRIPTION
