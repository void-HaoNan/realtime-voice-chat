# -*- coding: utf-8 -*-
"""桌面右下角自绘通知（不依赖托盘气泡/系统 Toast）。

QSystemTrayIcon.showMessage 在 Windows 托盘图标被收进“隐藏的图标”时可能不会
弹窗。为了确保“切走窗口也能在右下角看到通知”，这里提供一个轻量置顶自绘气泡，
点击可跳回调用方指定的页面。

扩展：``persistent=True`` 时不启动自动关闭定时器（由调用方 ``dismiss()`` 手动
关闭），可带一行 ``progress`` 进度文本（如“正在启动本地合成服务…”），用于启动
编排器的逐项进度弹窗。
"""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget


class DesktopNotification(QWidget):
    """右下角常驻/限时通知气泡。"""

    clicked = Signal()

    _HEIGHT = 68
    _MARGIN = 16
    _GAP = 10

    def __init__(self, title: str, message: str, *, on_click=None,
                 duration_ms: int = 5000, persistent: bool = False,
                 progress: str = "", parent=None, max_message_lines: int = 4):
        super().__init__(parent)
        self._title = str(title or "")
        self._message = str(message or "")
        self._progress = str(progress or "")
        self._persistent = bool(persistent)
        self._duration_ms = max(1500, int(duration_ms))
        self._on_click = on_click
        self._max_lines = max(1, int(max_message_lines))
        self._display_message = self._message
        self._message_height = 0
        self._anchor_screen = None
        self._anchor_stack_index = 0
        self._positioned = False
        self.setObjectName("desktop-notification")
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        if hasattr(Qt.WidgetAttribute, "WA_MacAlwaysShowToolWindow"):
            self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow, True)

        self._closed = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.close)
        if not self._persistent:
            self._timer.start(self._duration_ms)

        self._resize_for_text()

    # ------------------------------------------------------------ 对外
    def activate_click(self) -> None:
        self.clicked.emit()
        if callable(self._on_click):
            try:
                self._on_click()
            finally:
                self.dismiss()
        else:
            self.dismiss()

    def touch(self, duration_ms: int | None = None) -> None:
        """重置限时通知的自动关闭计时（更新文案后保持可见；persistent 无操作）。"""
        if self._persistent:
            return
        if duration_ms is not None:
            self._duration_ms = max(1500, int(duration_ms))
        self._timer.start(self._duration_ms)

    def dismiss(self) -> None:
        """手动关闭（persistent 通知的收尾入口；重复调用安全）。"""
        self._timer.stop()
        self._closed = True
        self.close()

    def is_persistent(self) -> bool:
        return self._persistent

    def progress_text(self) -> str:
        return self._progress

    def set_progress(self, text: str) -> None:
        """更新进度文本行（空串 = 收起该行）。"""
        value = str(text or "")
        if value == self._progress:
            return
        self._progress = value
        self._resize_for_text()
        self.update()

    def set_message(self, text: str) -> None:
        value = str(text or "")
        if value == self._message:
            return
        self._message = value
        self._resize_for_text()
        self.update()

    def set_title(self, text: str) -> None:
        value = str(text or "")
        if value == self._title:
            return
        self._title = value
        self._resize_for_text()
        self.update()

    # ------------------------------------------------------------ 尺寸与绘制
    def _fit_message(self, fm, width: int, line_h: int) -> tuple[str, int]:
        if not self._message:
            return "", 0
        flags = int(Qt.TextFlag.TextWordWrap | Qt.TextFlag.TextExpandTabs)
        max_h = self._max_lines * line_h
        bounds = fm.boundingRect(0, 0, width, 100000, flags, self._message)
        if bounds.height() <= max_h:
            return self._message, int(bounds.height())
        ellipsis = "…"
        lo, hi = 0, len(self._message)
        best = ellipsis
        best_h = fm.boundingRect(0, 0, width, 100000, flags, best).height()
        while lo <= hi:
            mid = (lo + hi) // 2
            candidate = self._message[:mid].rstrip() + ellipsis
            height = fm.boundingRect(0, 0, width, 100000, flags, candidate).height()
            if height <= max_h:
                best, best_h = candidate, height
                lo = mid + 1
            else:
                hi = mid - 1
        return best, int(best_h)

    def _resize_for_text(self) -> None:
        fm = self.fontMetrics()
        line_h = fm.height()
        title_w = fm.horizontalAdvance(self._title) if self._title else 0
        message_w = fm.horizontalAdvance(self._message) if self._message else 0
        progress_w = fm.horizontalAdvance(self._progress) if self._progress else 0
        width = max(240, min(420, max(title_w, message_w, progress_w) + 48))
        content_w = max(80, width - 32)
        self._display_message, self._message_height = self._fit_message(
            fm, content_w, line_h)
        height = 24
        if self._title:
            height += line_h + 2
        if self._message:
            height += max(self._message_height, line_h)
        if self._progress:
            height += line_h + 2
        self.setFixedSize(width, max(self._HEIGHT, height))
        tip = "\n".join(p for p in (self._title, self._message, self._progress) if p)
        self.setToolTip(tip)
        self._reposition_after_resize()

    def _reposition_after_resize(self) -> None:
        if not self._positioned:
            return
        screen = self._anchor_screen or QGuiApplication.primaryScreen()
        if screen is None:
            return
        self.position_bottom_right(screen, self._anchor_stack_index)

    def _style_colors(self):
        return QColor(30, 32, 38, 242), QColor(240, 244, 250), QColor(160, 170, 190)

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(1, 1, self.width() - 2, self.height() - 2)
        bg, fg, secondary = self._style_colors()

        shadow = QRectF(0, 3, self.width(), self.height())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 70))
        painter.drawRoundedRect(shadow, 14, 14)

        painter.setBrush(bg)
        painter.setPen(QPen(QColor(255, 255, 255, 26), 1))
        painter.drawRoundedRect(rect, 13, 13)

        fm = self.fontMetrics()
        x = 16.0
        y = 12.0
        content_w = max(1.0, self.width() - 32.0)
        painter.setPen(fg)
        if self._title:
            title = fm.elidedText(
                self._title, Qt.TextElideMode.ElideRight, int(content_w))
            painter.drawText(
                QRectF(x, y, content_w, fm.height()),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                title,
            )
            y += fm.height() + 2
        if self._message:
            painter.setPen(secondary)
            painter.drawText(
                QRectF(x, y, content_w, max(self._message_height, fm.height())),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
                    | Qt.TextFlag.TextWordWrap),
                self._display_message,
            )
            y += max(self._message_height, fm.height())
        if self._progress:
            painter.setPen(secondary)
            progress = fm.elidedText(
                self._progress, Qt.TextElideMode.ElideRight, int(content_w))
            painter.drawText(
                QRectF(x, y, content_w, fm.height()),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                progress,
            )
        painter.end()

    # ------------------------------------------------------------ 鼠标
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.activate_click()
            event.accept()
            return
        super().mousePressEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        self._closed = True
        super().closeEvent(event)

    def is_closed(self) -> bool:
        return self._closed

    def position_bottom_right(self, screen=None, stack_index: int = 0) -> None:
        screen = screen or self._anchor_screen or QGuiApplication.primaryScreen()
        if screen is None:
            return
        self._anchor_screen = screen
        self._anchor_stack_index = int(stack_index)
        self._positioned = True
        available = screen.availableGeometry()
        x = available.right() - self.width() - self._MARGIN
        x = max(available.left() + self._MARGIN, x)
        y = available.bottom() - self.height() - self._MARGIN
        if stack_index:
            y -= (self.height() + self._GAP) * stack_index
        # 防止多通知把第一屏顶部推出屏幕
        y = max(available.top() + self._MARGIN, y)
        self.move(x, y)


def position_stack(windows: list[QWidget]) -> None:
    """把一组通知从右下角向上排列。"""
    screen = QGuiApplication.primaryScreen()
    if screen is None:
        return
    alive = [w for w in windows if not (hasattr(w, "is_closed") and w.is_closed())]
    for index, win in enumerate(alive):
        if isinstance(win, DesktopNotification):
            win.position_bottom_right(screen, index)
