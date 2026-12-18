# -*- coding: utf-8 -*-
"""主动识屏/台词模板/菜单圆角设置控件回归。"""
from __future__ import annotations

import json
import sys

import pytest
from PySide6.QtWidgets import QApplication

from pet.config import Config
from pet.modern_settings_dialog import ModernSettingsDialog


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _dialog(tmp_path, monkeypatch, *, configure=None):
    import pet.modern_settings_dialog as settings_mod

    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)
    cfg = Config(tmp_path / "appdata")
    if configure is not None:
        configure(cfg)
        assert cfg.save() is True
    dialog = ModernSettingsDialog(cfg, include_ai=False)
    return dialog


def test_import_template_from_agent_scope_keeps_global_and_agents(
        qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: QMessageBox.StandardButton.Ok)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Ok)

    def configure(cfg):
        cfg.set("dialogue_mode", "custom")
        cfg.set("dialogue_phrases", {
            "global": {"start": ["旧全局 start"]},
            "agents": {"dsh": {"start": ["旧 DSH start"]}},
        })
        cfg.set("dialogue_last_scope", "dsh")

    dialog = _dialog(tmp_path, monkeypatch, configure=configure)
    try:
        assert dialog.dialogue_scope_select.currentData() == "dsh"
        dialog.dialogue_phrase_edits["start"].setPlainText("DSH 手改")
        template = {
            "template": "persona-phrases/v1",
            "mode": "custom",
            "phrases": {
                "start": ["全局 start"],
                "thinking": ["全局 thinking"],
            },
            "agents": {
                "claude": {"start": ["Claude 专属 start"]},
            },
        }
        dialog.dialogue_template_import_edit.setPlainText(
            json.dumps(template, ensure_ascii=False))
        dialog._import_dialogue_template_json()
        assert dialog.dialogue_phrase_edits["start"].toPlainText() == "DSH 手改", (
            "非全局编辑层导入不得用顶层 phrases 覆盖当前层")
        dialog.dialogue_scope_select.setCurrentData("")
        assert dialog.dialogue_phrase_edits["start"].toPlainText() == "全局 start"
        assert dialog.dialogue_phrase_edits["thinking"].toPlainText() == "全局 thinking"
        dialog.dialogue_scope_select.setCurrentData("claude")
        assert dialog.dialogue_phrase_edits["start"].toPlainText() == "Claude 专属 start"
        assert dialog._write_config() is True
    finally:
        dialog.deleteLater()
        qapp.processEvents()

    reloaded = Config(tmp_path / "appdata")
    phrases = reloaded.get("dialogue_phrases")
    assert phrases["global"]["start"] == ["全局 start"]
    assert phrases["global"]["thinking"] == ["全局 thinking"]
    assert phrases["agents"]["dsh"]["start"] == ["DSH 手改"]
    assert phrases["agents"]["claude"]["start"] == ["Claude 专属 start"]


def test_import_template_merges_agent_events(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: QMessageBox.StandardButton.Ok)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Ok)

    def configure(cfg):
        cfg.set("dialogue_mode", "custom")
        cfg.set("dialogue_phrases", {
            "global": {"start": ["旧全局 start"]},
            "agents": {"dsh": {"thinking": ["保留 DSH thinking"]}},
        })

    dialog = _dialog(tmp_path, monkeypatch, configure=configure)
    try:
        template = {
            "template": "persona-phrases/v1",
            "mode": "custom",
            "phrases": {"start": ["新全局 start"]},
            "agents": {"dsh": {"start": ["导入 DSH start"]}},
        }
        dialog.dialogue_template_import_edit.setPlainText(
            json.dumps(template, ensure_ascii=False))
        dialog._import_dialogue_template_json()
        assert dialog._write_config() is True
    finally:
        dialog.deleteLater()
        qapp.processEvents()

    reloaded = Config(tmp_path / "appdata")
    agents = reloaded.get("dialogue_phrases")["agents"]
    assert agents["dsh"]["start"] == ["导入 DSH start"]
    assert agents["dsh"]["thinking"] == ["保留 DSH thinking"]


def test_menu_radius_preserves_configured_value_outside_presets(qapp, tmp_path, monkeypatch):
    def configure(cfg):
        appearance = dict(cfg.get("context_menu_appearance") or {})
        appearance["corner_radius"] = 14
        cfg.set("context_menu_appearance", appearance)

    dialog = _dialog(tmp_path, monkeypatch, configure=configure)
    try:
        assert dialog.menu_radius_select.currentData() == 14
        assert dialog._write_config() is True
    finally:
        dialog.deleteLater()
        qapp.processEvents()

    reloaded = Config(tmp_path / "appdata")
    assert reloaded.get("context_menu_appearance")["corner_radius"] == 14


def test_proactive_idle_seconds_uses_effective_config(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    import pet.modern_settings_dialog as settings_mod

    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)

    def make(name, screen):
        cfg = Config(tmp_path / name)
        cfg.set("proactive_screen", screen)
        assert cfg.save() is True
        dialog = ModernSettingsDialog(cfg, include_ai=True)
        return dialog

    bad = make("bad", {"min_idle_seconds": "abc", "require_idle": True})
    try:
        assert bad.pro_idle_spin.value() == 30
    finally:
        bad.deleteLater()
        qapp.processEvents()

    small = make("small", {"min_idle_seconds": 2, "require_idle": False})
    try:
        assert small.pro_idle_spin.value() == 2
    finally:
        small.deleteLater()
        qapp.processEvents()

    zero = make("zero", {"min_idle_seconds": 0, "require_idle": False})
    try:
        assert zero.pro_idle_spin.value() == 0
    finally:
        zero.deleteLater()
        qapp.processEvents()


def test_whitelist_quick_add_escapes_title_wildcards(qapp, tmp_path, monkeypatch):
    import types

    monkeypatch.setattr(sys, "platform", "win32")
    import pet
    import pet.modern_settings_dialog as settings_mod
    from pet.proactive import match_process_whitelist

    title = "[Admin] 100% *会议? test"
    fake_vision = types.SimpleNamespace(
        foreground_window_info=lambda: {"process": "demo.exe", "title": title}
    )
    monkeypatch.setitem(sys.modules, "pet.vision", fake_vision)
    monkeypatch.setattr(pet, "vision", fake_vision, raising=False)
    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)

    class _FakeBox:
        class Icon:
            Question = object()

        class ButtonRole:
            AcceptRole = object()
            ActionRole = object()

        class StandardButton:
            Cancel = object()

        def __init__(self, _parent=None):
            self.buttons = []

        def setWindowTitle(self, _text):
            pass

        def setIcon(self, _icon):
            pass

        def setText(self, _text):
            pass

        def addButton(self, *_args):
            button = object()
            self.buttons.append(button)
            return button

        def exec(self):
            pass

        def clickedButton(self):
            return self.buttons[1]

    dialog = ModernSettingsDialog(Config(tmp_path / "appdata"), include_ai=True)
    try:
        monkeypatch.setattr(settings_mod, "QMessageBox", _FakeBox)
        dialog._do_pro_add_foreground()
        rule = dialog.pro_whitelist_edit.toPlainText().strip()
        assert rule != f"title:*{title}*"
        assert match_process_whitelist([rule], "demo.exe", title) is True
        assert match_process_whitelist([rule], "demo.exe", "别的窗口") is False
    finally:
        dialog.deleteLater()
        qapp.processEvents()
