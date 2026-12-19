# -*- coding: utf-8 -*-
"""设置页全域文字不裁切审计（2026-12-19 实机截图回归）。

真实字体/不同窗口宽度下遍历全部侧栏域与页内标签：
- SettingRow 标题不得超出标题行高度（标题行必须容纳换行标题）；
- SettingRow 说明、锁行说明/状态标签必须容纳 QFontMetrics 量出的换行高度。
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QRect, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from pet import modern_settings_dialog as msd  # noqa: E402
from pet.config import Config  # noqa: E402
from pet.settings_widgets import SettingRow, SettingsTabContainer  # noqa: E402


def _qapp():
    return QApplication.instance() or QApplication([])


def _needed_height(label: QLabel) -> int:
    if not label.text() or not label.wordWrap() or label.width() < 80:
        return -1
    rect = label.fontMetrics().boundingRect(
        QRect(0, 0, label.width(), 0),
        int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap),
        label.text(),
    )
    return int(rect.height())


def _audit_width(width: int) -> list[tuple]:
    app = _qapp()
    dialog = msd.ModernSettingsDialog(Config(Path(tempfile.mkdtemp())), include_ai=True)
    dialog.resize(width, 620)
    dialog.show()
    app.processEvents()
    problems: list[tuple] = []
    try:
        for i in range(dialog.sidebar.count()):
            dialog.sidebar.setCurrentRow(i)
            app.processEvents()
            domain = dialog.sidebar.item(i).text()
            page = dialog.pages.widget(i)
            tabs = page.findChild(SettingsTabContainer, "settingsTaskTabs") if page else None
            count = len(tabs.keys()) if tabs is not None else 0
            for ti in range(max(1, count)):
                if tabs is not None:
                    tabs.setCurrentIndex(ti)
                    app.processEvents()
                for row in page.findChildren(SettingRow):
                    if not row.isVisible():
                        continue
                    # 修改态会显示「已修改 / 改回默认」，也必须在同一标题行内完整容纳
                    row.set_default_state("默认值", can_reset=True)
                    app.processEvents()
                    for kind, label in (("title", row.label), ("hint", row.hint_label)):
                        need = _needed_height(label)
                        if need > 0 and need > label.height() + 1:
                            problems.append((domain, row.objectName(), kind, width,
                                             label.width(), label.height(), need,
                                             label.text()[:30]))
                    if (not row.label.wordWrap()
                            and row.label.fontMetrics().horizontalAdvance(row.label.text())
                            > row.label.width() + 1):
                        problems.append((domain, row.objectName(), "title-width", width,
                                         row.label.width(),
                                         row.label.fontMetrics().horizontalAdvance(row.label.text()),
                                         row.label.text()[:30]))
                    if row.label.height() > row._title_row.height() + 1:
                        problems.append((domain, row.objectName(), "titleRow", width,
                                         row._title_row.height(), row.label.height()))
                    row.set_default_state(None, can_reset=False)
                for label in page.findChildren(QLabel):
                    if not label.isVisible() or not label.text() or label.objectName() == "updateStatus":
                        continue
                    if label.maximumHeight() < 200:
                        need = _needed_height(label)
                        if need > 0 and need > label.height() + 1:
                            problems.append((domain, label.objectName(), "label", width,
                                             label.width(), label.height(), need,
                                             label.text()[:30]))
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()
    return problems


@pytest.mark.parametrize("width", [900, 820, 720, 640])
def test_no_settings_text_is_clipped_at_width(width):
    problems = _audit_width(width)
    assert not problems, "设置页存在被裁切的标题/说明：" + repr(problems[:8])


@pytest.mark.parametrize("width", [900, 820, 802, 720, 640])
def test_local_tts_rows_title_and_hint_not_clipped(tmp_path, monkeypatch, width):
    """本地 GPT-SoVITS 行在默认（云后端）配置下隐藏，专项覆盖其标题换行与说明。"""
    app = _qapp()
    monkeypatch.setattr(msd.autostart_mod, "is_enabled", lambda: False)
    cfg = Config(tmp_path)
    cfg.set("voice_chat_tts_backend", "gpt_sovits")
    cfg.set("voice_chat_tts_service_dir", r"D:\GPT-SoVITS-v5")
    cfg.set("voice_chat_tts_ref_audio", r"D:\GPT-SoVITS-v5\参考音频.wav")
    cfg.save()
    dialog = msd.ModernSettingsDialog(Config(tmp_path), include_ai=True)
    dialog.resize(width, 620)
    dialog.show()
    for _ in range(3):
        app.processEvents()
    problems, checked = [], 0
    try:
        for i in range(dialog.sidebar.count()):
            if dialog.sidebar.item(i).text() == "模型与 API":
                dialog.sidebar.setCurrentRow(i)
                break
        app.processEvents()
        page = dialog.pages.currentWidget()
        assert page is not None
        for row in page.findChildren(SettingRow):
            if not row.isVisible():
                continue
            checked += 1
            for modified in (False, True):
                row.set_default_state("默认值" if modified else None, can_reset=modified)
                app.processEvents()
                for kind, label in (("title", row.label), ("hint", row.hint_label)):
                    need = _needed_height(label)
                    if need > 0 and need > label.height() + 1:
                        problems.append((row.objectName(), kind, width,
                                         label.width(), label.height(), need,
                                         label.text()[:30]))
                if row.label.height() > row._title_row.height() + 1:
                    problems.append((row.objectName(), "titleRow", width,
                                     row._title_row.height(), row.label.height()))
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()
    assert checked >= 6, f"模型与 API 页可见行过少：{checked}"
    assert not problems, "本地 TTS 设置行存在被裁切的标题/说明：" + repr(problems[:8])
