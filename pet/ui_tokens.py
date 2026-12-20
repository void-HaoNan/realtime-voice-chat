# -*- coding: utf-8 -*-
"""跨界面共用的 UI 设计 token（浅色 / 深色同源）。

来源：2026-12-20 设计稿 `.scratch/ui-design/ui-design-v1.html` 的「设计规范」页。
首次向导先用；气泡、设置窗口后续批次复用同一套取值，避免三处界面各写一套色值。

动效口径：
- 三档时长：120ms（悬停/按压）、180ms（换页/展开）、240ms（气泡进出）。
- `animations_enabled()` 为 False 时调用方必须跳过全部动画：离屏测试环境
  （`QT_QPA_PLATFORM=offscreen`）、环境变量 `PET_REDUCE_MOTION=1` 或 Windows
  「减少动态效果」（SPI_GETCLIENTAREAANIMATION = 0）。
"""
from __future__ import annotations

import os
import sys

MOTION_FAST_MS = 120
MOTION_PAGE_MS = 180
MOTION_SLOW_MS = 240

#: 设计规范色板；键名在浅/深两档保持一致。
LIGHT_PALETTE = {
    "bg_app": "#ffffff",
    "bg_pane": "#f7f7f8",
    "bg_card": "#ffffff",
    "bg_subtle": "#f2f3f5",
    "border": "#e6e7ea",
    "border_strong": "#d5d7dc",
    "text_1": "#1d1d1f",
    "text_2": "#6e6e76",
    "text_3": "#9a9aa3",
    "accent": "#0a84ff",
    "accent_hover": "#0070e0",
    "accent_soft": "#e8f2ff",
    "success": "#2f9e44",
    "success_soft": "#e7f6ea",
    "warning": "#c77700",
    "warning_soft": "#fff4e0",
    "danger": "#d64545",
    "danger_soft": "#fdecec",
    "on_accent": "#ffffff",
}

DARK_PALETTE = {
    "bg_app": "#1c1d21",
    "bg_pane": "#26262b",
    "bg_card": "#2a2b30",
    "bg_subtle": "#323338",
    "border": "#3a3b42",
    "border_strong": "#4a4b53",
    "text_1": "#f2f2f4",
    "text_2": "#a9a9b2",
    "text_3": "#7b7b85",
    "accent": "#409cff",
    "accent_hover": "#5aabff",
    "accent_soft": "#17324d",
    "success": "#4cc36a",
    "success_soft": "#17331f",
    "warning": "#e0a030",
    "warning_soft": "#3a2c12",
    "danger": "#ff6b6b",
    "danger_soft": "#3d1d1d",
    "on_accent": "#ffffff",
}


def palette(dark: bool) -> dict[str, str]:
    """返回浅色 / 深色色板拷贝（调用方不污染全局常量）。"""
    return dict(DARK_PALETTE if dark else LIGHT_PALETTE)


def system_dark() -> bool:
    """当前是否为深色主题。

    优先 `PET_UI_THEME=dark|light` 强制值（测试 / 截图用），其次 Qt 的
    系统配色信号 `QStyleHints.colorScheme()`；取不到时按浅色。
    """
    forced = str(os.environ.get("PET_UI_THEME", "") or "").strip().lower()
    if forced in ("dark", "light"):
        return forced == "dark"
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication

        if QGuiApplication.instance() is None:
            return False
        return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except Exception:
        return False


def _windows_animations_enabled() -> bool:
    """Windows「辅助功能 → 显示 → 在 Windows 中显示动画」开关。"""
    if sys.platform != "win32":
        return True
    try:
        import ctypes

        enabled = ctypes.c_int(1)
        ok = ctypes.windll.user32.SystemParametersInfoW(
            0x1042, 0, ctypes.byref(enabled), 0)  # SPI_GETCLIENTAREAANIMATION
        if ok:
            return bool(enabled.value)
    except Exception:
        pass
    return True


def animations_enabled() -> bool:
    """本进程是否应播放动效（尊重减少动态效果与离屏测试）。"""
    forced = str(os.environ.get("PET_REDUCE_MOTION", "") or "").strip().lower()
    if forced in ("1", "true", "yes", "on"):
        return False
    if forced in ("0", "false", "no", "off"):
        return True
    if str(os.environ.get("QT_QPA_PLATFORM", "") or "").strip().lower() == "offscreen":
        return False
    return _windows_animations_enabled()
