# -*- coding: utf-8 -*-
"""设置窗口 UI 优化验收：单行提示 + ? 浮层、已修改圆点、侧栏更多菜单/保存圆点、控件列、吸顶页头。"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QFrame, QScrollArea, QVBoxLayout, QWidget

import pet.modern_settings_dialog as settings_mod
from pet import settings_draft, settings_reset_defaults
from pet.config import Config
from pet.modern_settings_dialog import ModernSettingsDialog, SettingRow
from pet.settings_widgets import ModernSelect, ToggleSwitch


def _app():
    return QApplication.instance() or QApplication([])


def _dialog(tmp_path, monkeypatch, *, width=800, height=560):
    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)
    dialog = ModernSettingsDialog(Config(base=tmp_path), include_ai=True)
    dialog.resize(width, height)
    dialog.show()
    _app().processEvents()
    return dialog


def test_setting_row_hint_is_single_line_with_help_popover():
    app = _app()
    host = QWidget()
    host.resize(760, 300)
    layout = QVBoxLayout(host)
    long_hint = ("这是一段很长的设置说明：它会解释很多细节，平铺在行里会占用两到三行高度，"
                 "所以只保留一行并收进问号浮层里，点开问号可以看到完整原文。")
    long_row = SettingRow("long_hint", "长说明", long_hint, ToggleSwitch(), parent=host)
    short_row = SettingRow("short_hint", "短说明", "一句话说明。", ToggleSwitch(), parent=host)
    layout.addWidget(long_row)
    layout.addWidget(short_row)
    host.show()
    app.processEvents()
    try:
        assert long_row.hint_label.text() == long_hint
        assert long_row.hint_label.wordWrap() is False
        # 行内说明全部收起，每行只留标题 + ? 入口 + 控件
        assert long_row.hint_label.isHidden() and short_row.hint_label.isHidden()
        assert long_row.help_button.isVisible()
        assert short_row.help_button.isVisible()
        assert long_row.sizeHint().height() == short_row.sizeHint().height()
        assert long_row.sizeHint().height() <= 60
        long_row.help_button.click()
        app.processEvents()
        popover = long_row._hint_popover
        assert popover is not None and popover.isVisible()
        assert popover.label.text() == long_hint
        long_row.help_button.click()
        app.processEvents()
        assert not popover.isVisible()
        short_row.help_button.click()
        app.processEvents()
        short_pop = short_row._hint_popover
        assert short_pop is not None and short_pop.isVisible()
        assert short_pop.label.text() == "一句话说明。"
        short_row.help_button.click()
        app.processEvents()
        assert not short_pop.isVisible()
    finally:
        host.close()
        host.deleteLater()
        app.processEvents()


def test_modified_mark_is_accent_dot_not_text():
    row = SettingRow("dot_probe", "探针", "短说明", ToggleSwitch())
    try:
        assert row.modified_mark.objectName() == "settingModifiedDot"
        assert row.modified_mark.text() == ""
        row.set_default_state("开", can_reset=True)
        assert not row.modified_mark.isHidden()
        assert row.modified_mark.width() <= 10 and row.modified_mark.height() <= 10
    finally:
        row.deleteLater()


def test_sidebar_more_menu_holds_reset_actions(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(
        settings_reset_defaults, "confirm_reset",
        lambda host, scope=None: calls.append(scope) or False,
    )
    try:
        assert dialog.more_btn.isVisible()
        assert dialog.more_btn.parent() is dialog.findChild(QFrame, "sidebarPane")
        actions = dialog.more_menu.actions()
        texts = [action.text() for action in actions]
        assert texts == [settings_reset_defaults.RESET_SLOT_BUTTON_TEXT,
                         settings_reset_defaults.RESET_GLOBAL_BUTTON_TEXT]
        assert not dialog.reset_defaults_btn.isVisible()
        assert not dialog.reset_global_defaults_btn.isVisible()
        actions[0].trigger()
        actions[1].trigger()
        assert calls == [settings_reset_defaults.RESET_SCOPE_SLOT,
                         settings_reset_defaults.RESET_SCOPE_GLOBAL]
        pane = dialog.findChild(QFrame, "sidebarPane")
        save_bottom = dialog.save_exit_button.geometry().bottom()
        more_top = dialog.more_btn.geometry().top()
        assert save_bottom <= more_top
        assert dialog.save_exit_button.geometry().bottom() <= pane.height()
    finally:
        dialog.close()
        app = _app()
        app.processEvents()


def test_save_button_shows_unsaved_dot(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        settings_draft.reset_baseline(dialog)
        settings_draft.refresh_save_button(dialog)
        dot = dialog.save_exit_button.dirty_dot
        assert dot.isHidden()
        row = dialog.findChild(SettingRow, "settingRow_on_top")
        row.control.setChecked(not row.control.isChecked())
        dialog.save_exit_button.setProperty("unsavedChanges", None)
        assert settings_draft.refresh_save_button(dialog) is True
        assert dialog.save_exit_button.property("unsavedChanges") is True
        assert not dot.isHidden()
        settings_draft.reset_baseline(dialog)
        assert dot.isHidden()
    finally:
        dialog.close()
        _app().processEvents()


def test_form_control_column_is_fixed_width_left_aligned():
    app = _app()
    host = QWidget()
    host.resize(620, 240)
    layout = QVBoxLayout(host)
    narrow = ModernSelect(host, width=110)
    narrow.addItem("选项 A", "a")
    wide = ModernSelect(host, width=180)
    wide.addItem("选项 B", "b")
    row_narrow = SettingRow("col_narrow", "单选", "短说明", narrow, parent=host)
    row_wide = SettingRow("col_wide", "宽选", "短说明", wide, parent=host)
    layout.addWidget(row_narrow)
    layout.addWidget(row_wide)
    host.show()
    app.processEvents()
    try:
        x_narrow = row_narrow.control.mapTo(row_narrow, QPoint(0, 0)).x()
        x_wide = row_wide.control.mapTo(row_wide, QPoint(0, 0)).x()
        assert x_narrow == x_wide, (x_narrow, x_wide)
        assert row_narrow._control_slot.width() == row_wide._control_slot.width() == 220
    finally:
        host.close()
        host.deleteLater()
        app.processEvents()


def test_setting_row_toggles_align_to_far_right_like_feature_page():
    """所有 SettingRow 开关与功能页一致：文字在左、开关贴行最右，窄行也不掉到左边。"""
    from PySide6.QtWidgets import QLineEdit, QPushButton

    from pet.settings_widgets import ResponsiveToggleActionRow, ToggleSwitch

    app = _app()
    host = QWidget()
    host.resize(640, 260)
    layout = QVBoxLayout(host)
    inline = SettingRow("switch_inline", "启用功能", "说明", ToggleSwitch(host), parent=host)
    narrow = SettingRow("switch_narrow", "启用另一个开关", "说明", ToggleSwitch(host), parent=host)
    stacked_switch = SettingRow(
        "switch_stacked", "纵向行开关", "说明", ToggleSwitch(host), parent=host, stacked=True)
    form_switch = SettingRow(
        "switch_form", "表单开关", "说明", ToggleSwitch(host), parent=host, form=True)
    layout.addWidget(inline)
    layout.addWidget(narrow)
    layout.addWidget(stacked_switch)
    layout.addWidget(form_switch)
    host.show()
    app.processEvents()
    try:
        for row in (inline, narrow, stacked_switch, form_switch):
            pos = row.control.mapTo(row, QPoint(0, 0))
            distance = row.width() - (pos.x() + row.control.width())
            assert 0 <= distance <= 20, (row.objectName(), distance)
            assert row.property("responsiveStacked") is False or isinstance(row.control, ToggleSwitch)
        # 极窄宽度下即使触发纵向堆叠，开关仍贴行最右（不贴左）。
        narrow.setGeometry(0, 0, 320, narrow.height())
        app.processEvents()
        pos = narrow.control.mapTo(narrow, QPoint(0, 0))
        assert narrow.width() - (pos.x() + narrow.control.width()) <= 20

        combo = ResponsiveToggleActionRow(
            ToggleSwitch(host), QLineEdit(host), QPushButton("试听", host), host)
        layout.addWidget(combo)
        combo.resize(500, 40)
        app.processEvents()
        pos = combo.toggle.mapTo(combo, QPoint(0, 0))
        assert combo.width() - (pos.x() + combo.toggle.width()) <= 10
        combo.resize(240, 60)
        app.processEvents()
        pos = combo.toggle.mapTo(combo, QPoint(0, 0))
        assert combo.width() - (pos.x() + combo.toggle.width()) <= 10
    finally:
        host.close()
        host.deleteLater()
        app.processEvents()


def test_page_header_stays_visible_when_content_scrolls(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch, width=720, height=500)
    try:
        for index in range(dialog.sidebar.count()):
            if dialog.sidebar.item(index).text() == "模型与 API":
                dialog.sidebar.setCurrentRow(index)
                break
        _app().processEvents()
        page = dialog.pages.currentWidget()
        header = page.findChild(QWidget, "pageHeader")
        scroll = page.findChild(QScrollArea, "settingsScroll")
        assert header is not None and scroll is not None
        y_before = header.mapTo(page, QPoint(0, 0)).y()
        scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        _app().processEvents()
        assert header.isVisible()
        assert header.mapTo(page, QPoint(0, 0)).y() == y_before
        assert header.property("scrolled") is True
    finally:
        dialog.close()
        _app().processEvents()
