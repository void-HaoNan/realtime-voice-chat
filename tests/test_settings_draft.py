# -*- coding: utf-8 -*-
"""设置草稿基线 + 侧栏「有未保存修改」指示（2026-12-19，Q4 A）。"""
from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

import pet.modern_settings_dialog as settings_mod  # noqa: E402
from pet import settings_draft  # noqa: E402
from pet.config import Config  # noqa: E402
from pet.modern_settings_dialog import ModernSettingsDialog, SettingRow  # noqa: E402


def _qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module", autouse=True)
def _ensure_qapp():
    app = _qapp()
    yield app
    app.processEvents()


def _dialog(tmp_path, monkeypatch, *, include_ai=False):
    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)
    return ModernSettingsDialog(Config(tmp_path), include_ai=include_ai)


def _row(dialog, key):
    row = dialog.findChild(SettingRow, f"settingRow_{key}")
    assert row is not None, f"缺少设置行 {key}"
    return row


def test_save_button_stays_clean_when_nothing_changed(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        assert settings_draft.has_unsaved_changes(dialog) is False
        assert dialog.save_exit_button.text() == settings_draft.SAVE_TEXT_CLEAN
        assert dialog.save_exit_button.property("unsavedChanges") in (None, False)
    finally:
        dialog.close()
        _qapp().processEvents()


def test_edit_marks_dirty_and_reverting_clears_it(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        row = _row(dialog, "pet_opacity")
        original = row.control.value()
        row.control.setValue(original - 5 if original > 0 else original + 5)
        assert settings_draft.refresh_save_button(dialog) is True
        assert settings_draft.has_unsaved_changes(dialog) is True
        # 按钮文字保持固定（不让按钮/侧栏跟随文字伸缩）；用属性/tooltip 表达未保存
        assert dialog.save_exit_button.text() == settings_draft.SAVE_TEXT_CLEAN
        assert dialog.save_exit_button.property("unsavedChanges") is True
        assert "未保存" in dialog.save_exit_button.toolTip()

        row.control.setValue(original)
        assert settings_draft.refresh_save_button(dialog) is False
        assert dialog.save_exit_button.text() == settings_draft.SAVE_TEXT_CLEAN
        assert dialog.save_exit_button.property("unsavedChanges") is False
    finally:
        dialog.close()
        _qapp().processEvents()


def test_search_box_is_not_part_of_draft_signature(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        dialog.search_edit.setText("显卡")
        assert settings_draft.refresh_save_button(dialog) is False
        assert dialog.save_exit_button.text() == settings_draft.SAVE_TEXT_CLEAN
    finally:
        dialog.close()
        _qapp().processEvents()


def test_timer_starts_on_show_and_stops_on_hide(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        timer = dialog._settings_draft_timer
        assert timer.isActive() is False
        dialog.show()
        _qapp().processEvents()
        assert timer.isActive() is True
        dialog.hide()
        _qapp().processEvents()
        assert timer.isActive() is False
    finally:
        dialog.close()
        _qapp().processEvents()


def test_connection_test_does_not_clear_dirty_or_write_config(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)
    config = Config(tmp_path)
    assert config.save() is True
    before = config.path.read_bytes()
    dialog = ModernSettingsDialog(config, include_ai=True)
    try:
        page = dialog.ai_page
        page.name.setText("本地改名")
        assert settings_draft.refresh_save_button(dialog) is True
        assert dialog.save_exit_button.text() == settings_draft.SAVE_TEXT_CLEAN
        assert dialog.save_exit_button.property("unsavedChanges") is True

        page._test_connection = lambda *_a, **_k: (True, "连接成功")
        page.test_button.click()
        deadline = 5.0
        while deadline > 0 and not page.test_button.isEnabled():
            _qapp().processEvents()
            time.sleep(0.01)
            deadline -= 0.01
        assert page.test_button.isEnabled() is True
        assert "连接成功" in page.test_result.text()
        # 测试连接既不清脏标记，也不写配置
        assert settings_draft.has_unsaved_changes(dialog) is True
        assert dialog.save_exit_button.property("unsavedChanges") is True
        assert config.path.read_bytes() == before
    finally:
        dialog.close()
        _qapp().processEvents()


def test_successful_save_resets_baseline(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        row = _row(dialog, "pet_opacity")
        original = row.control.value()
        row.control.setValue(original - 5 if original > 0 else original + 5)
        assert settings_draft.refresh_save_button(dialog) is True
        assert dialog._write_config() is True
        assert settings_draft.has_unsaved_changes(dialog) is False
        assert dialog.save_exit_button.text() == settings_draft.SAVE_TEXT_CLEAN
    finally:
        dialog.close()
        _qapp().processEvents()


def test_reset_baseline_clears_dirty_flag(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        row = _row(dialog, "pet_opacity")
        row.control.setValue(row.control.value() - 1 if row.control.value() > 0 else 1)
        assert settings_draft.refresh_save_button(dialog) is True
        settings_draft.reset_baseline(dialog)
        assert settings_draft.has_unsaved_changes(dialog) is False
        assert dialog.save_exit_button.text() == settings_draft.SAVE_TEXT_CLEAN
    finally:
        dialog.close()
        _qapp().processEvents()


def test_mark_saved_clears_dirty_for_that_row_only(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        # 用非即时写盘行验证 mark_saved 的行作用域语义：先把两行都改脏，再只标记
        # pet_opacity 已保存——另一行的脏必须保留（整份 reset_baseline 过不了这条）。
        row = _row(dialog, "pet_opacity")
        original = row.control.value()
        row.control.setValue(original - 5 if original > 0 else original + 5)
        other = _row(dialog, "bubble_text_scale")
        other_original = other.control.value()
        other.control.setValue(other_original - 5 if other_original > 5 else other_original + 5)
        assert settings_draft.refresh_save_button(dialog) is True

        settings_draft.mark_saved(dialog, ("pet_opacity",))
        assert settings_draft.has_unsaved_changes(dialog) is True, "其它未保存改动照常标脏"
        assert settings_draft.refresh_save_button(dialog) is True

        other.control.setValue(other_original)
        assert settings_draft.has_unsaved_changes(dialog) is False, "两行都回到基线后应干净"
        assert settings_draft.refresh_save_button(dialog) is False

        row.control.setValue(original)
        assert settings_draft.refresh_save_button(dialog) is True, "该行再改动仍会标脏"
    finally:
        dialog.close()
        _qapp().processEvents()


def test_sync_rows_with_prefix_updates_only_plugin_rows(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QVBoxLayout, QWidget
    from pet.settings_widgets import SettingRow, ToggleSwitch

    dialog = _dialog(tmp_path, monkeypatch)
    page = QWidget()
    layout = QVBoxLayout(page)
    toggle = ToggleSwitch(page)
    toggle.setChecked(False)
    row = SettingRow("plugin/demo/0/flag", "插件开关", "", toggle, page)
    layout.addWidget(row)
    dialog.pages.addWidget(page)
    try:
        assert dialog.pages.isAncestorOf(row)
        # 新出现的 plugin 行未进基线 → 视为未保存
        assert settings_draft.has_unsaved_changes(dialog) is True
        settings_draft.sync_rows_with_prefix(dialog, "plugin/")
        assert settings_draft.has_unsaved_changes(dialog) is False

        # 另一个域的未保存改动不受影响
        other = _row(dialog, "bubble_text_scale")
        other_original = other.control.value()
        other.control.setValue(
            other_original - 5 if other_original > 5 else other_original + 5)
        assert settings_draft.has_unsaved_changes(dialog) is True

        # 修改 plugin 行后再同步：仅该前缀基线跟随当前值
        toggle.setChecked(True)
        settings_draft.sync_rows_with_prefix(dialog, "plugin/")
        assert settings_draft.has_unsaved_changes(dialog) is True

        other.control.setValue(other_original)
        assert settings_draft.has_unsaved_changes(dialog) is False

        # 行被移出页面后再同步：基线条目被删掉，不残留
        layout.removeWidget(row)
        row.setParent(None)
        row.deleteLater()
        settings_draft.sync_rows_with_prefix(dialog, "plugin/")
        assert settings_draft.has_unsaved_changes(dialog) is False
    finally:
        dialog.close()
        _qapp().processEvents()


def test_sync_rows_with_prefix_noop_without_baseline(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        delattr(dialog, "_settings_draft_baseline")
        settings_draft.sync_rows_with_prefix(dialog, "plugin/")
        assert not hasattr(dialog, "_settings_draft_baseline")
    finally:
        dialog.close()
        _qapp().processEvents()
