# -*- coding: utf-8 -*-
"""设置说明提示固定（实机反馈 2026-12-19）：改选项不改变行高/提示文字。"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from pet.settings_widgets import SettingRow, ToggleSwitch, lock_label_height  # noqa: E402


def _qapp():
    return QApplication.instance() or QApplication([])


def test_setting_row_keeps_hint_text_and_height_when_modified():
    app = _qapp()
    host = QWidget()
    host.resize(760, 300)
    try:
        control = ToggleSwitch()
        row = SettingRow(
            "demo_toggle", "演示开关", "固定的说明文字，不随修改状态变长。", control, parent=host)
        row.setGeometry(0, 0, 720, 80)
        host.show()
        app.processEvents()
        hint_before = row.hint_label.text()
        height_before = row.sizeHint().height()

        row.set_default_state("开", can_reset=True)
        app.processEvents()
        assert row.hint_label.text() == hint_before, "修改状态不得改写说明文字"
        assert row.sizeHint().height() == height_before, "修改状态不得改变行高"
        assert "默认：开" in row.default_reset_button.toolTip()
        assert row.modified_mark.isVisible()

        row.set_default_state(None, can_reset=False)
        app.processEvents()
        assert row.hint_label.text() == hint_before
        assert row.sizeHint().height() == height_before
    finally:
        host.close()
        app.processEvents()


def test_lock_label_height_never_clips_and_keeps_minimum_lines():
    app = _qapp()
    from PySide6.QtWidgets import QLabel

    label = QLabel("短说明")
    label.setWordWrap(True)
    try:
        lock_label_height(label, lines=2)
        metrics = label.fontMetrics()
        baseline = max(1, metrics.lineSpacing()) * 2 + 4
        assert label.maximumHeight() >= 16777215, "不得锁死最大高度（会裁切换行文案）"
        assert label.minimumHeight() >= baseline
        label.resize(180, label.minimumHeight())
        label.show()
        label.setText("一段明显更长的说明文字，即使换行也不会改变标签或页面的高度。")
        app.processEvents()
        label.setText("一段明显更长的说明文字，即使换行也不会改变标签或页面的高度，继续加长以触发多行换行。")
        app.processEvents()
        rect = metrics.boundingRect(
            0, 0, 180, 10000, 0,
            "一段明显更长的说明文字，即使换行也不会改变标签或页面的高度，继续加长以触发多行换行。")
        assert label.minimumHeight() >= rect.height() or rect.height() <= 0
        assert label.minimumHeight() >= baseline
    finally:
        label.deleteLater()
        app.processEvents()


def test_reset_button_is_not_clipped_and_aligns_with_toggle(tmp_path, monkeypatch):
    """「改回默认」不被父容器/QSS 裁掉，并与右侧开关垂直中心对齐。"""
    import pet.modern_settings_dialog as settings_mod
    from pet.config import Config
    from pet.modern_settings_dialog import ModernSettingsDialog

    app = _qapp()
    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)
    dialog = ModernSettingsDialog(Config(tmp_path), include_ai=False)
    try:
        dialog.resize(800, 560)
        dialog.show()
        app.processEvents()
        row = dialog.findChild(SettingRow, "settingRow_autostart")
        assert row is not None
        row.control.setChecked(not row.control.isChecked())
        app.processEvents()
        button = row.default_reset_button
        parent = button.parentWidget()
        assert button.isVisible()
        assert parent is not None
        assert parent.rect().contains(button.geometry()), (
            f"按钮 {button.geometry().getRect()} 超出父容器 {parent.rect().getRect()}：会被遮挡")
        assert button.height() <= parent.height()
        assert button.width() >= button.sizeHint().width() - 2
        button_center = button.mapTo(row, button.rect().center()).y()
        control_center = row.control.mapTo(row, row.control.rect().center()).y()
        mark_center = row.modified_mark.mapTo(row, row.modified_mark.rect().center()).y()
        assert abs(button_center - control_center) <= 1, (
            f"改回默认按钮中心 {button_center} 未与开关中心 {control_center} 对齐")
        assert abs(mark_center - control_center) <= 1, (
            f"已修改标记中心 {mark_center} 未与开关中心 {control_center} 对齐")
    finally:
        dialog.close()
        app.processEvents()


def test_all_modified_rows_align_reset_button_and_mark_with_control(tmp_path, monkeypatch):
    """所有侧栏域的非纵向设置行：修改标记/改回默认与右侧控件中心线对齐。"""
    import pet.modern_settings_dialog as settings_mod
    from pet.config import Config
    from pet.modern_settings_dialog import ModernSettingsDialog, SettingsTabContainer

    app = _qapp()
    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)
    dialog = ModernSettingsDialog(Config(tmp_path), include_ai=True)
    dialog.resize(860, 620)
    dialog.show()
    app.processEvents()
    checked = 0
    try:
        for i in range(dialog.sidebar.count()):
            dialog.sidebar.setCurrentRow(i)
            app.processEvents()
            page = dialog.pages.widget(i)
            if page is None:
                continue
            tabs = page.findChild(SettingsTabContainer, "settingsTaskTabs")
            count = len(tabs.keys()) if tabs is not None else 0
            for ti in range(max(1, count)):
                if tabs is not None:
                    tabs.setCurrentIndex(ti)
                    app.processEvents()
                registered_rows = {
                    id(row) for row, _control, _default in
                    getattr(dialog, "_default_mark_rows", ())
                }
                for row in page.findChildren(SettingRow):
                    if id(row) not in registered_rows:
                        continue
                    if not row.isVisible() or row.property("stackedControl"):
                        continue
                    if row.property("responsiveStacked"):
                        continue
                    if not row.control.isVisible():
                        continue
                    row.set_default_state("默认值", can_reset=True)
                    app.processEvents()
                    control_center = row.control.mapTo(
                        row, row.control.rect().center()).y()
                    for widget in (row.modified_mark, row.default_reset_button):
                        center = widget.mapTo(row, widget.rect().center()).y()
                        assert abs(center - control_center) <= 1, (
                            f"{row.objectName()} {widget.objectName()}: "
                            f"中心 {center} 未与控件中心 {control_center} 对齐")
                    checked += 1
                    row.set_default_state(None, can_reset=False)
    finally:
        dialog.close()
        app.processEvents()
    assert checked >= 10, f"审计到的可重置行过少：{checked}"


def test_secret_state_lives_in_fixed_label_not_row_hint(monkeypatch):
    from pet.voice_chat import settings_page

    monkeypatch.setattr(settings_page, "input_devices", lambda: [])
    monkeypatch.setattr(settings_page, "output_devices", lambda: [])
    monkeypatch.setattr(settings_page.tts_secrets, "get", lambda ref: "")
    monkeypatch.setattr(settings_page.tts_secrets, "persisted", lambda ref: False)
    class _Cfg:
        data = {}

        def get(self, key, default=None):
            return self.data.get(key, default)

        def set(self, key, value):
            self.data[key] = value

    page = settings_page.VoiceChatSettingsPage(_Cfg())
    try:
        row = page.rows["voice_chat_doubao_api_key"]
        hint_before = row.hint_label.text()
        assert page.secret_state_label.minimumWidth() == page.secret_state_label.maximumWidth()
        # 初始与清除后：row hint 固定不变，状态只写进独立固定宽度标签
        assert "未设置" in page.secret_state_label.text()
        assert row.hint_label.text() == hint_before
        page._refresh_secret_state()
        assert row.hint_label.text() == hint_before
    finally:
        page.close()
        _qapp().processEvents()


def test_asr_and_tts_banners_lock_status_hint_heights(monkeypatch, tmp_path):
    from pet.asr_status_banner import LocalAsrStatusBanner
    from pet.config import Config
    from pet.settings_voice_chat_domain import ServiceStatusBanner

    monkeypatch.setattr("pet.asr_status_banner.QTimer.start", lambda *_a, **_k: None)
    cfg = Config(tmp_path)
    banner = LocalAsrStatusBanner(cfg)
    service = ServiceStatusBanner(cfg)
    try:
        for widget in (banner, service):
            for label in (widget.status_label, widget.hint_label):
                assert label.maximumHeight() >= 16777215, "状态/提示不得固定最大高度"
                assert label.minimumHeight() > 0
    finally:
        banner.deleteLater()
        service.deleteLater()
        _qapp().processEvents()
