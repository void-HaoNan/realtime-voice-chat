# -*- coding: utf-8 -*-
"""设置控件库回归：快捷启动/图片预览/弹层动作/可访问说明。"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QImage, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QFileDialog  # noqa: E402

from pet import settings_widgets as W  # noqa: E402

app = QApplication.instance() or QApplication([])


def _editor(apps=None):
    return W.QuickLaunchEditor(apps if apps is not None else [
        {"name": "A", "path": "/tmp/A.app", "kind": "application"},
        {"name": "B", "path": "/tmp/B.app", "kind": "application"},
    ])


def test_quick_launch_windows_filter_lists_exe(monkeypatch):
    editor = _editor()
    captured = []

    def fake_dialog(parent, title, start, name_filter):
        captured.append((title, start, name_filter))
        return "", ""

    monkeypatch.setattr(W.sys, "platform", "win32")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(fake_dialog))
    editor._choose_application()
    assert captured
    assert "*.exe" in captured[0][2]
    editor.close()
    app.processEvents()


def test_quick_launch_editor_caps_at_twenty_items():
    editor = W.QuickLaunchEditor([])
    for index in range(25):
        editor.add_app({"name": f"App{index}", "path": f"/tmp/App{index}.app",
                        "kind": "application"})
    assert editor.list.count() == W.MAX_QUICK_LAUNCH_ITEMS == 20
    assert editor.add_button.isEnabled() is False
    editor.close()
    app.processEvents()


def test_quick_launch_drag_release_does_not_toggle_checkbox():
    editor = _editor()
    editor.resize(520, 180)
    editor.show()
    app.processEvents()
    item = editor.list.item(0)
    row = editor.list.visualItemRect(item)
    point = QPointF(row.left() + 14, row.center().y())
    viewport = editor.list.viewport()

    press = QMouseEvent(QEvent.Type.MouseButtonPress, point, point,
                        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                        Qt.KeyboardModifier.NoModifier)
    editor.eventFilter(viewport, press)
    move = QMouseEvent(QEvent.Type.MouseMove, point + QPointF(60, 20),
                       point + QPointF(60, 20), Qt.MouseButton.NoButton,
                       Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    editor.eventFilter(viewport, move)
    release = QMouseEvent(QEvent.Type.MouseButtonRelease, point, point,
                          Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
                          Qt.KeyboardModifier.NoModifier)
    editor.eventFilter(viewport, release)
    assert item.checkState() == Qt.CheckState.Unchecked

    # 普通点击仍可切换
    press2 = QMouseEvent(QEvent.Type.MouseButtonPress, point, point,
                         Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier)
    release2 = QMouseEvent(QEvent.Type.MouseButtonRelease, point, point,
                           Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
                           Qt.KeyboardModifier.NoModifier)
    editor.eventFilter(viewport, press2)
    editor.eventFilter(viewport, release2)
    assert item.checkState() == Qt.CheckState.Checked
    editor.close()
    app.processEvents()


def test_click_sound_picker_uses_audio_dialog_titles():
    picker = W.ClickSoundPackPicker({})
    assert picker.file_picker.dialog_title == "选择音效文件"
    assert picker.folder_picker.dialog_title == "选择音效文件夹"
    picker.close()


def test_popup_action_keeps_qt_check_state_in_sync():
    action = W.SettingsPopupAction("项")
    action.setCheckable(True)
    action.setChecked(True)
    assert action.isCheckable() is True
    assert action.isChecked() is True
    assert super(W.SettingsPopupAction, action).isCheckable() is True
    assert super(W.SettingsPopupAction, action).isChecked() is True


def test_scope_note_replacement_does_not_leave_stale_accessible_text():
    control = W.ToggleSwitch()
    row = W.SettingRow("scope_probe", "探针", "说明。", control)
    row.set_scope_note("（影响所有桌宠）")
    assert control.accessibleDescription() == "说明。（影响所有桌宠）"
    row.set_scope_note("（对所有桌宠生效）")
    assert control.accessibleDescription() == "说明。（对所有桌宠生效）"
    assert "影响所有桌宠" not in control.accessibleDescription()
    row.set_scope_note("")
    assert control.accessibleDescription() == "说明。"
    row.deleteLater()


def test_image_preview_decodes_lazily_in_batches(tmp_path):
    for index in range(6):
        image = QImage(40, 80, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.red)
        assert image.save(str(tmp_path / f"{index}.png"))

    host = W.QWidget()
    host.resize(800, 600)
    drawer = W.ImagePreviewDrawer(host)
    drawer.open_directory(str(tmp_path))

    assert drawer.count_label.text() == "6 张图片"
    assert len(drawer.flow.cards) == 6
    assert all(card.pixmap.isNull() for card in drawer.flow.cards), \
        "打开目录时不得同步解码全部图片"

    for _ in range(4):
        app.processEvents()
    assert any(not card.pixmap.isNull() for card in drawer.flow.cards)
    host.close()
    app.processEvents()
