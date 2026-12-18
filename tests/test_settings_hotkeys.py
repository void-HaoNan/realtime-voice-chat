# -*- coding: utf-8 -*-
"""「互动 · 快捷键」设置页回归（WP17）：未激活模块门控 + 重复绑定预检。"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from pet import feature_activation as fa
from pet import settings_hotkeys
from pet.config import Config
from pet.modern_settings_dialog import ModernSettingsDialog
from pet.settings_widgets import SettingRow

app = QApplication.instance() or QApplication([])


def _dialog(tmp_path, monkeypatch, *, include_ai=False):
    import pet.modern_settings_dialog as settings_mod

    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)
    return ModernSettingsDialog(Config(base=tmp_path), include_ai=include_ai)


def test_inactive_feature_hotkey_rows_are_hidden_and_not_saved(tmp_path, monkeypatch):
    fa.freeze_snapshot_for_tests([])
    cfg = Config(base=tmp_path)
    cfg.set("hotkey_look_screen", "Ctrl+Alt+K")
    assert cfg.save() is True

    dialog = _dialog(tmp_path, monkeypatch)
    try:
        assert dialog.findChild(SettingRow, "settingRow_hotkey_open_chat") is not None
        assert dialog.findChild(SettingRow, "settingRow_hotkey_look_screen") is None
        assert dialog.findChild(SettingRow, "settingRow_hotkey_screen_capture") is None
        assert dialog.findChild(SettingRow, "settingRow_hotkey_voice_chat") is None

        for action in ("look_screen", "screen_capture", "voice_chat_toggle"):
            edit = dialog.findChild(object, f"hotkeyEdit_{action}")
            assert edit is not None and edit.isEnabled() is False

        dialog._hotkey_values = {
            "open_chat": "Ctrl+Alt+P",
            "look_screen": "Ctrl+Alt+L",
            "screen_capture": "Ctrl+Alt+S",
            "voice_chat_toggle": "Ctrl+Alt+V",
        }
        settings_hotkeys.save_hotkey_settings(dialog)
        assert dialog.config.get("hotkey_open_chat") == "Ctrl+Alt+P"
        assert dialog.config.get("hotkey_look_screen") == "Ctrl+Alt+K", "未激活模块不得写入"
        assert dialog.config.get("hotkey_screen_capture") == ""
        assert dialog.config.get("hotkey_voice_chat") == ""
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()


def test_duplicate_binding_is_prechecked_and_warned_in_ui(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        open_edit = dialog._hotkey_edits["open_chat"]
        look_edit = dialog._hotkey_edits["look_screen"]
        open_edit.setKeySequence(settings_hotkeys.text_to_sequence("Ctrl+Alt+P"))
        look_edit.setKeySequence(settings_hotkeys.text_to_sequence("Ctrl+Alt+P"))
        app.processEvents()

        assert "重复绑定" in open_edit.toolTip()
        assert "看看屏幕" in open_edit.toolTip()
        assert "重复绑定" in look_edit.toolTip()
        assert "AI 对话" in look_edit.toolTip()

        conflicts = settings_hotkeys.duplicate_bindings(dialog._hotkey_values)
        assert set(conflicts) == {"open_chat", "look_screen"}
        assert conflicts["open_chat"] == ["look_screen"]

        look_edit.setKeySequence(settings_hotkeys.text_to_sequence("Ctrl+Alt+L"))
        app.processEvents()
        assert "重复绑定" not in open_edit.toolTip()
        assert "重复绑定" not in look_edit.toolTip()
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()


def test_inactive_voice_chat_hotkey_not_written_even_if_active_others_save(
        tmp_path, monkeypatch):
    fa.freeze_snapshot_for_tests(["weather"])
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        dialog._hotkey_values = {
            "open_chat": "Ctrl+Alt+P",
            "look_screen": "Ctrl+Alt+L",
            "screen_capture": "",
            "voice_chat_toggle": "Ctrl+Alt+V",
        }
        settings_hotkeys.save_hotkey_settings(dialog)
        assert dialog.config.get("hotkey_open_chat") == "Ctrl+Alt+P"
        assert dialog.config.get("hotkey_look_screen") == ""
        assert dialog.config.get("hotkey_voice_chat") == ""
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()
