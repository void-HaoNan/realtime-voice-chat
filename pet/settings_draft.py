# -*- coding: utf-8 -*-
"""设置草稿基线 + 「有未保存修改」指示（2026-12-19，Q4 A）。

**为什么单独一个模块**：``modern_settings_dialog.py`` 有行数预算，而草稿签名只读
``SettingRow`` 里的可编辑控件，与对话框骨架无关。

口径：
- 只快照**已挂到域页上**的 ``SettingRow`` 里的可编辑控件（QLineEdit / QPlainTextEdit /
  QTextEdit / QAbstractSpinBox / QComboBox / ModernSelect / ToggleSwitch / QCheckBox），
  搜索框不是 SettingRow 控件，天然不在内；只读、禁用控件跳过。
- 值是纯数据（字符串/布尔/数字），比较即「与打开设置时的基线是否不同」。
- 不写配置、不碰模型连接测试等命令：点击「测试连接」只改结果标签，不改任何快照控件，
  因此既不会清掉脏标记，也不会触发写盘。
- 指示只改侧栏保存按钮的文案（脏：``保存并退出（有未保存修改）``；干净：``保存并退出``），
  干净态文案与 tooltip 保持原样。
"""

from __future__ import annotations

import shiboken6
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QLineEdit,
    QPlainTextEdit,
    QTextEdit,
    QWidget,
)

from .settings_widgets import ModernSelect, SettingRow, ToggleSwitch

SAVE_TEXT_CLEAN = "保存并退出"
#: 按钮文字保持固定，避免未保存状态切换时侧栏按钮宽度/布局跟随文字伸缩；
#: 未保存状态用属性（QSS 描边）+ tooltip 表达。
SAVE_TEXT_DIRTY = SAVE_TEXT_CLEAN
SAVE_DIRTY_TOOLTIP_SUFFIX = "\n当前有尚未保存的修改：关闭窗口或点「保存并退出」时会写入。"

MONITOR_INTERVAL_MS = 500

_BASELINE_ATTR = "_settings_draft_baseline"
_TIMER_ATTR = "_settings_draft_timer"
_DIRTY_ATTR = "_settings_draft_dirty"


def _live_pages(dialog) -> list:
    pages = getattr(dialog, "pages", None)
    if pages is None:
        return []
    result = []
    for index in range(pages.count()):
        page = pages.widget(index)
        if page is not None:
            result.append(page)
    return result


def _row_is_mounted(row: SettingRow, pages: list) -> bool:
    return any(page.isAncestorOf(row) for page in pages)


def _control_value(control) -> object | None:
    if control is None or not shiboken6.isValid(control):
        return None
    if not control.isEnabled():
        return None
    if isinstance(control, QLineEdit):
        if control.isReadOnly() or control.objectName() == "settingsSearch":
            return None
        return control.text()
    if isinstance(control, (QPlainTextEdit, QTextEdit)):
        if control.isReadOnly():
            return None
        return control.toPlainText()
    if isinstance(control, QAbstractSpinBox):
        if control.isReadOnly():
            return None
        return repr(control.value())
    if isinstance(control, QComboBox):
        return (control.currentIndex(), control.currentText())
    if isinstance(control, ModernSelect):
        return (control.currentIndex(), repr(control.currentData()))
    if isinstance(control, (ToggleSwitch, QCheckBox)):
        return bool(control.isChecked())
    return None


def _iter_editable_controls(root):
    """递归遍历控件树，按创建顺序产出可编辑控件的值。"""
    if not isinstance(root, QWidget) or not shiboken6.isValid(root):
        return
    value = _control_value(root)
    if value is not None:
        yield value
    for child in root.children():
        if isinstance(child, QWidget):
            yield from _iter_editable_controls(child)


def editable_signature(dialog) -> tuple:
    """当前设置窗所有已挂载设置行的可编辑控件值签名。"""
    pages = _live_pages(dialog)
    entries: list[tuple[str, tuple]] = []
    for row in dialog.findChildren(SettingRow):
        if not shiboken6.isValid(row) or not _row_is_mounted(row, pages):
            continue
        key = row.objectName()
        values = tuple(_iter_editable_controls(row.control))
        entries.append((key, values))
    # 排序后比较：切页/切标签时 QStackedWidget 会 raise 当前页，改变 QObject 子对象顺序；
    # 签名不能因此把「只是翻页」误判成「改了设置」。
    entries.sort(key=lambda item: item[0])
    return tuple(entries)


def reset_baseline(dialog) -> None:
    """把当前控件值记为「已保存」基线并刷新按钮。"""
    if not shiboken6.isValid(dialog):
        return
    setattr(dialog, _BASELINE_ATTR, editable_signature(dialog))
    refresh_save_button(dialog)


def mark_saved(dialog, row_keys) -> None:
    """把指定行的基线条目替换为当前值（这些行已即时落盘成功）。

    其它未保存改动照常标脏；调用方只在落盘成功后调用本函数。
    ``row_keys`` 是行键（``SettingRow`` 的 objectName 去掉 ``settingRow_`` 前缀）。
    """
    if not shiboken6.isValid(dialog):
        return
    baseline = getattr(dialog, _BASELINE_ATTR, None)
    if baseline is None:
        return
    wanted = {f"settingRow_{key}" for key in row_keys}
    pages = _live_pages(dialog)
    current: dict[str, tuple] = {}
    for row in dialog.findChildren(SettingRow):
        if not shiboken6.isValid(row) or not _row_is_mounted(row, pages):
            continue
        name = row.objectName()
        if name in wanted:
            current[name] = tuple(_iter_editable_controls(row.control))
    if not current:
        return
    entries = [(name, values) for name, values in baseline if name not in current]
    entries.extend(current.items())
    entries.sort(key=lambda item: item[0])
    setattr(dialog, _BASELINE_ATTR, tuple(entries))
    refresh_save_button(dialog)


def sync_rows_with_prefix(dialog, row_key_prefix: str) -> None:
    """把行键以 ``row_key_prefix`` 开头的基线条目整体替换为当前挂载值。

    用于插件卡片等「重建会换掉整批行对象」的区域：增行、删行、改值都同步；
    其它前缀的基线条目原样保留（其它域未保存改动照常标脏）。基线尚未建立
    （设置窗装配中）或 dialog 失效时静默返回。
    """
    if dialog is None or not shiboken6.isValid(dialog):
        return
    baseline = getattr(dialog, _BASELINE_ATTR, None)
    if baseline is None:
        return
    name_prefix = f"settingRow_{row_key_prefix}"
    pages = _live_pages(dialog)
    current: dict[str, tuple] = {}
    for row in dialog.findChildren(SettingRow):
        if not shiboken6.isValid(row) or not _row_is_mounted(row, pages):
            continue
        name = row.objectName()
        if name.startswith(name_prefix):
            current[name] = tuple(_iter_editable_controls(row.control))
    entries = [
        (name, values) for name, values in baseline
        if not name.startswith(name_prefix)
    ]
    entries.extend(current.items())
    entries.sort(key=lambda item: item[0])
    setattr(dialog, _BASELINE_ATTR, tuple(entries))
    refresh_save_button(dialog)


def has_unsaved_changes(dialog) -> bool:
    """当前控件值是否与基线不同；尚未建立基线时视为干净。"""
    if not shiboken6.isValid(dialog):
        return False
    baseline = getattr(dialog, _BASELINE_ATTR, None)
    if baseline is None:
        return False
    return editable_signature(dialog) != baseline


def refresh_save_button(dialog) -> bool:
    """按草稿是否脏更新侧栏「保存并退出」文案/提示，返回当前是否脏。"""
    if not shiboken6.isValid(dialog):
        return False
    baseline = getattr(dialog, _BASELINE_ATTR, None)
    if baseline is None:
        baseline = editable_signature(dialog)
        setattr(dialog, _BASELINE_ATTR, baseline)
    dirty = editable_signature(dialog) != baseline
    setattr(dialog, _DIRTY_ATTR, dirty)
    button = getattr(dialog, "save_exit_button", None)
    if button is not None and shiboken6.isValid(button):
        base_tooltip = getattr(dialog, "_settings_draft_base_tooltip", None)
        if base_tooltip is None:
            base_tooltip = button.toolTip()
            setattr(dialog, "_settings_draft_base_tooltip", base_tooltip)
        button.setText(SAVE_TEXT_CLEAN)
        button.setToolTip(
            base_tooltip + SAVE_DIRTY_TOOLTIP_SUFFIX if dirty else base_tooltip)
        set_dirty = getattr(button, "set_dirty", None)
        if callable(set_dirty):
            set_dirty(dirty)
        elif button.property("unsavedChanges") != dirty:
            button.setProperty("unsavedChanges", dirty)
            style = button.style()
            if style is not None:
                style.unpolish(button)
                style.polish(button)
            button.update()
    return dirty


def install(dialog) -> None:
    """建立基线并挂上轻量轮询定时器（显示时启动、关闭/隐藏时停止）。"""
    reset_baseline(dialog)
    timer = QTimer(dialog)
    timer.setInterval(MONITOR_INTERVAL_MS)
    timer.timeout.connect(lambda: refresh_save_button(dialog))
    setattr(dialog, _TIMER_ATTR, timer)


def start_monitor(dialog) -> None:
    timer = getattr(dialog, _TIMER_ATTR, None)
    if timer is not None and shiboken6.isValid(timer):
        refresh_save_button(dialog)
        if not timer.isActive():
            timer.start()


def stop_monitor(dialog) -> None:
    timer = getattr(dialog, _TIMER_ATTR, None)
    if timer is not None and shiboken6.isValid(timer):
        timer.stop()
