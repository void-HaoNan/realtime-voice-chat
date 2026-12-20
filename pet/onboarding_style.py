# -*- coding: utf-8 -*-
"""首次向导的视觉层：QSS、矢量小图标与可访问的自绘步骤条控件。

取值来自 pet/ui_tokens.py（2026-12-20 设计稿「设计规范」）；本模块只依赖 Qt，
不导入 pet.chat / 设置页，no-chat 变体与离屏测试都可安全加载。
"""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QWidget

from .ui_tokens import MOTION_SLOW_MS, animations_enabled, palette

_ICON_CACHE: dict[tuple[str, str, int], QIcon] = {}


def make_icon(kind: str, color: str, size: int = 18) -> QIcon:
    """按设计稿的线条风格画小图标（24 网格、1.8px 描边、2x 像素密度）。"""
    key = (str(kind), str(color), int(size))
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached
    scale = 2
    pixels = int(size) * scale
    pixmap = QPixmap(pixels, pixels)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(pixels / 24.0, pixels / 24.0)
    pen = QPen(QColor(color))
    pen.setWidthF(1.8)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    if kind == "box":
        painter.drawPath(_polyline([(12, 3.5), (20, 7.7), (20, 16.3), (12, 20.5),
                                    (4, 16.3), (4, 7.7), (12, 3.5)]))
        painter.drawPath(_polyline([(4, 7.7), (12, 11.9), (20, 7.7)]))
        painter.drawLine(QPointF(12, 11.9), QPointF(12, 20.5))
    elif kind == "key":
        painter.drawEllipse(QPointF(8, 12), 3.5, 3.5)
        painter.drawLine(QPointF(11.5, 12), QPointF(20, 12))
        painter.drawLine(QPointF(17, 12), QPointF(17, 15))
        painter.drawLine(QPointF(14, 12), QPointF(14, 14.5))
    elif kind == "mic":
        painter.drawRoundedRect(QRectF(9, 3.5, 6, 10.5), 3, 3)
        painter.drawArc(QRectF(5.5, 7.5, 13, 11), 200 * 16, 140 * 16)
        painter.drawLine(QPointF(12, 18), QPointF(12, 20.5))
    elif kind == "cloud":
        path = QPainterPath()
        path.moveTo(7, 18.5)
        path.arcTo(QRectF(2.4, 10.25, 8, 8), 90, 240)
        path.cubicTo(11.5, 12.2, 14.5, 9.5, 17, 9.5)
        path.cubicTo(20.5, 9.5, 22, 12.2, 21.5, 14.5)
        path.cubicTo(22.8, 16.8, 21.5, 18.5, 19, 18.5)
        painter.drawPath(path)
    elif kind == "download":
        painter.drawLine(QPointF(12, 4), QPointF(12, 14.5))
        painter.drawPath(_polyline([(7.5, 10.5), (12, 15), (16.5, 10.5)]))
        painter.drawLine(QPointF(5, 19.5), QPointF(19, 19.5))
    elif kind == "check":
        painter.drawPath(_polyline([(5, 12.5), (9.5, 17), (19, 7.5)]))
    elif kind == "clock":
        painter.drawEllipse(QPointF(12, 12), 8.5, 8.5)
        painter.drawPath(_polyline([(12, 7.5), (12, 12), (15, 14)]))
    elif kind == "external":
        painter.drawPath(_polyline([(14, 4), (20, 4), (20, 10)]))
        painter.drawLine(QPointF(20, 4), QPointF(10.5, 13.5))
        painter.drawPath(_polyline([(18, 14), (18, 18.5), (16.5, 20), (5.5, 20),
                                    (4, 18.5), (4, 7.5), (5.5, 6), (10, 6)]))
    elif kind == "speaker":
        painter.drawPath(_polyline([(4, 9.5), (8, 9.5), (12, 5.5), (12, 18.5),
                                    (8, 14.5), (4, 14.5), (4, 9.5)]))
        painter.drawArc(QRectF(13.5, 8.5, 5, 7), -55 * 16, 110 * 16)
        painter.drawArc(QRectF(14, 5.5, 9, 13), -55 * 16, 110 * 16)
    elif kind == "eye":
        painter.drawPath(_eye_path())
        painter.drawEllipse(QPointF(12, 12), 2.5, 2.5)
    elif kind == "eye_off":
        painter.drawPath(_eye_path())
        painter.drawLine(QPointF(5, 5), QPointF(19, 19))
    elif kind == "chevron_right":
        painter.drawPath(_polyline([(9, 6), (15, 12), (9, 18)]))
    painter.end()
    pixmap.setDevicePixelRatio(scale)
    icon = QIcon(pixmap)
    _ICON_CACHE[key] = icon
    return icon


def _polyline(points) -> QPainterPath:
    path = QPainterPath()
    for i, (x, y) in enumerate(points):
        if i == 0:
            path.moveTo(x, y)
        else:
            path.lineTo(x, y)
    return path


def _eye_path() -> QPainterPath:
    path = QPainterPath()
    path.moveTo(3.5, 12)
    path.cubicTo(6.5, 7.4, 9.4, 6, 12, 6)
    path.cubicTo(14.6, 6, 17.5, 7.4, 20.5, 12)
    path.cubicTo(17.5, 16.6, 14.6, 18, 12, 18)
    path.cubicTo(9.4, 18, 6.5, 16.6, 3.5, 12)
    return path


class WrappingLabel(QLabel):
    """自动换行的 QLabel：按当前宽度同步最小高度，嵌套卡片里也不会被压扁。

    Qt 的 QLabel.heightForWidth() 会返回 max(文本自然高度, 当前 minimumHeight)，
    因此不能把结果直接写回 minimumHeight（会每次 +N 循环放大）。这里测量前
    临时把 minimumHeight 归零、按 (宽度, 文案) 缓存自然高度，再写回最小高度
    （不锁 maximumHeight，不裁切）。
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setWordWrap(True)
        self._natural_key: tuple | None = None
        self._natural_value = 0

    def _natural_height_for_width(self, width: int) -> int:
        key = (int(width), self.text())
        if self._natural_key == key:
            return self._natural_value
        saved = self.minimumHeight()
        if saved:
            self.setMinimumHeight(0)
        try:
            needed = int(self.heightForWidth(int(width)) or 0)
        finally:
            if saved:
                self.setMinimumHeight(saved)
        self._natural_key = key
        self._natural_value = needed
        return needed

    def _sync_min_height(self) -> None:
        if not self.wordWrap() or not self.isVisible():
            return
        width = self.width()
        if width <= 0:
            return
        needed = self._natural_height_for_width(width)
        if needed <= 0:
            return
        target = needed + 1
        if self.minimumHeight() != target:
            self.setMinimumHeight(target)
            self.updateGeometry()

    def setText(self, text: str) -> None:  # noqa: N802 - Qt API
        self._natural_key = None
        super().setText(text)
        self._sync_min_height()

    def sizeHint(self):
        hint = super().sizeHint()
        width = self.width()
        if width > 0:
            needed = self._natural_height_for_width(width)
            if needed and needed > hint.height():
                return QSize(hint.width(), needed)
        return hint

    def resizeEvent(self, event):  # noqa: N802 - Qt API
        super().resizeEvent(event)
        if event.oldSize().width() != self.width():
            self._sync_min_height()


class StepButton(QWidget):
    """步骤条的一步：圆形序号徽标 + 标题，可点击（键盘 Enter/Space 亦可）。"""

    clicked = Signal(int)

    def __init__(self, index: int, text: str, parent=None):
        super().__init__(parent)
        self.index = int(index)
        self.setObjectName("onboardingStep")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(8)
        self.badge = QLabel(self)
        self.badge.setObjectName("onboardingStepBadge")
        self.badge.setFixedSize(24, 24)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.label = QLabel(text, self)
        self.label.setObjectName("onboardingStepLabel")
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self.badge)
        layout.addWidget(self.label)
        self.set_state("todo")

    def set_state(self, state: str) -> None:
        state = state if state in ("todo", "active", "done") else "todo"
        self.badge.setText("✓" if state == "done" else str(self.index + 1))
        for widget in (self.badge, self.label):
            widget.setProperty("state", state)
            widget.style().unpolish(widget)
            widget.style().polish(widget)
            widget.update()
        self.setProperty("state", state)
        self.update()

    def sizeHint(self):
        return super().sizeHint()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt API
        if (event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.clicked.emit(self.index)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt API
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit(self.index)
            event.accept()
            return
        super().keyPressEvent(event)


class StepConnector(QWidget):
    """步骤之间的连接线；完成时从左侧填充强调色（240ms，可关闭动效）。"""

    def __init__(self, border_color: str, accent_color: str, parent=None):
        super().__init__(parent)
        self._border = QColor(border_color)
        self._accent = QColor(accent_color)
        self._progress = 0.0
        self._anim: QVariantAnimation | None = None
        self.setMinimumWidth(16)
        self.setFixedHeight(2)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_done(self, done: bool, animate: bool = True) -> None:
        target = 1.0 if done else 0.0
        self._stop_animation()
        if animate and animations_enabled() and abs(target - self._progress) > 0.01:
            anim = QVariantAnimation(self)
            anim.setDuration(MOTION_SLOW_MS)
            anim.setStartValue(float(self._progress))
            anim.setEndValue(float(target))
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.valueChanged.connect(self._on_anim_value)
            anim.finished.connect(self._on_anim_finished)
            self._anim = anim
            anim.start()
            return
        self._progress = target
        self.update()

    def _on_anim_value(self, value) -> None:
        try:
            self._progress = float(value)
        except (TypeError, ValueError):
            self._progress = 0.0
        self.update()

    def _on_anim_finished(self) -> None:
        self._anim = None

    def _stop_animation(self) -> None:
        if self._anim is not None:
            try:
                self._anim.stop()
            except Exception:
                pass
            self._anim = None

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        rect = QRectF(0, 0, self.width(), 2)
        painter.setBrush(self._border)
        painter.drawRoundedRect(rect, 1, 1)
        if self._progress > 0.0:
            painter.setBrush(self._accent)
            painter.drawRoundedRect(QRectF(0, 0, self.width() * self._progress, 2), 1, 1)
        painter.end()


class ClickableCard(QFrame):
    """整块可点的卡片（语音选项卡）：点空白处等同于点选对应单选按钮。"""

    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        policy = self.sizePolicy()
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt API
        if (event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


def wizard_stylesheet(dark: bool) -> str:
    p = palette(dark)
    return f"""
QDialog#onboardingWizard {{ background: {p['bg_app']}; }}
QFrame#onboardingFooter {{ background: transparent; border-top: 1px solid {p['border']}; }}
QStackedWidget#onboardingStack {{ background: transparent; }}
QLabel {{ color: {p['text_1']}; font-size: 13px; background: transparent; }}
QLabel#onboardingTitle {{ font-size: 22px; font-weight: 600; color: {p['text_1']}; }}
QLabel#onboardingSubtitle, QLabel#onboardingVoiceIntro {{ font-size: 13px; color: {p['text_2']}; }}
QLabel#onboardingFieldLabel {{ font-size: 13px; color: {p['text_1']}; }}
QLabel#settingHint {{ font-size: 12px; color: {p['text_2']}; }}
QLabel#onboardingVoiceGpu {{ font-size: 12px; color: {p['text_3']}; }}
QLabel#onboardingVoicePlan {{ font-size: 12px; color: {p['text_2']}; }}
QLabel#onboardingVoiceLocalDetail {{ font-size: 12px; color: {p['text_2']}; }}
QLabel#onboardingVoiceNotice {{ background: {p['warning_soft']}; color: {p['text_1']}; border-radius: 8px; padding: 7px 9px; font-size: 12px; }}
QLabel#onboardingVoiceKeyStatus {{ background: {p['success_soft']}; color: {p['success']}; border-radius: 8px; padding: 5px 8px; font-size: 12px; font-weight: 500; }}
QLabel#onboardingChatUnavailable {{ font-size: 12px; color: {p['warning']}; background: {p['warning_soft']}; border-radius: 8px; padding: 8px 10px; }}
QLabel#onboardingWarningLabel, QLabel#onboardingVoiceWarning {{ color: {p['danger']}; font-size: 12px; }}
QLabel[tone="err"] {{ color: {p['danger']}; }}
QLabel[tone="ok"] {{ color: {p['success']}; }}
QLabel[tone="warn"] {{ color: {p['warning']}; }}
QLabel#onboardingTestResult {{ background: {p['bg_subtle']}; color: {p['text_2']}; border-radius: 11px; padding: 5px 10px; font-size: 12px; }}
QLabel#onboardingTestResult[tone="ok"] {{ background: {p['success_soft']}; color: {p['success']}; }}
QLabel#onboardingTestResult[tone="err"] {{ background: {p['danger_soft']}; color: {p['danger']}; }}
QLabel#onboardingStepBadge {{ border-radius: 12px; border: 1.5px solid {p['border_strong']}; background: {p['bg_app']}; color: {p['text_3']}; font-size: 12px; font-weight: 600; }}
QLabel#onboardingStepBadge[state="active"] {{ background: {p['accent']}; border-color: {p['accent']}; color: {p['on_accent']}; }}
QLabel#onboardingStepBadge[state="done"] {{ background: {p['accent_soft']}; border-color: {p['accent_soft']}; color: {p['accent']}; }}
QLabel#onboardingStepLabel {{ font-size: 12px; color: {p['text_3']}; }}
QLabel#onboardingStepLabel[state="active"] {{ color: {p['text_1']}; font-weight: 600; }}
QLabel#onboardingStepLabel[state="done"] {{ color: {p['text_2']}; }}
QFrame#onboardingCard {{ background: {p['bg_card']}; border: 1px solid {p['border']}; border-radius: 12px; }}
QFrame#onboardingTile {{ background: {p['bg_card']}; border: 1px solid {p['border']}; border-radius: 12px; }}
QLabel#onboardingTileIcon {{ background: {p['accent_soft']}; border-radius: 10px; }}
QLabel#onboardingTileTitle {{ font-size: 14px; font-weight: 600; color: {p['text_1']}; }}
QLabel#onboardingTileDesc {{ font-size: 12px; color: {p['text_2']}; }}
QLabel#onboardingChip {{ background: {p['success_soft']}; color: {p['success']}; border-radius: 13px; padding: 5px 12px; font-size: 12px; }}
QLabel#onboardingBadge {{ background: {p['accent']}; color: {p['on_accent']}; border-radius: 9px; padding: 1px 8px; font-size: 11px; font-weight: 600; }}
QLabel#onboardingTemplateTitle {{ font-size: 14px; font-weight: 600; color: {p['text_1']}; }}
QLabel#onboardingTemplateDesc {{ font-size: 12px; color: {p['text_2']}; }}
QPushButton#onboardingTemplateCard {{ background: {p['bg_card']}; border: 1.5px solid {p['border']}; border-radius: 12px; padding: 12px 14px; text-align: left; }}
QPushButton#onboardingTemplateCard:hover {{ border-color: {p['border_strong']}; }}
QPushButton#onboardingTemplateCard:checked {{ border-color: {p['accent']}; background: {p['accent_soft']}; }}
QPushButton#onboardingTemplateCard:focus {{ border-color: {p['accent']}; }}
QLabel#onboardingVoiceCardTitle {{ font-size: 14px; font-weight: 600; color: {p['text_1']}; }}
QLabel#onboardingVoiceCardDesc {{ font-size: 12px; color: {p['text_2']}; }}
QFrame#onboardingVoiceCard {{ background: {p['bg_card']}; border: 1.5px solid {p['border']}; border-radius: 12px; }}
QFrame#onboardingVoiceCard:hover {{ border-color: {p['border_strong']}; }}
QFrame#onboardingVoiceCard[selected="true"] {{ border-color: {p['accent']}; background: {p['accent_soft']}; }}
QFrame#onboardingVoiceCard[selected="true"]:hover {{ border-color: {p['accent']}; }}
QRadioButton {{ color: {p['text_1']}; spacing: 8px; }}
QRadioButton::indicator {{ width: 18px; height: 18px; border-radius: 9px; border: 1.5px solid {p['border_strong']}; background: {p['bg_card']}; }}
QRadioButton::indicator:checked {{ border: 1.5px solid {p['accent']}; background: qradialgradient(cx:0.5, cy:0.5, radius:0.5, fx:0.5, fy:0.5, stop:0 {p['accent']}, stop:0.42 {p['accent']}, stop:0.5 {p['bg_card']}, stop:1 {p['bg_card']}); }}
QRadioButton#onboardingVoiceLaterRadio {{ color: {p['text_2']}; background: transparent; border: none; padding: 6px 8px; font-size: 13px; }}
QRadioButton#onboardingVoiceLaterRadio::indicator {{ width: 0px; height: 0px; border: none; background: transparent; }}
QRadioButton#onboardingVoiceLaterRadio:hover {{ color: {p['text_1']}; }}
QRadioButton#onboardingVoiceLaterRadio:checked {{ color: {p['accent']}; font-weight: 600; }}
QCheckBox {{ color: {p['text_1']}; font-size: 12px; spacing: 8px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px; border: 1.5px solid {p['border_strong']}; background: {p['bg_card']}; }}
QCheckBox::indicator:checked {{ background: {p['accent']}; border-color: {p['accent']}; }}
QCheckBox::indicator:disabled {{ background: {p['bg_subtle']}; border-color: {p['border']}; }}
QLineEdit {{ background: {p['bg_app']}; color: {p['text_1']}; border: 1px solid {p['border_strong']}; border-radius: 8px; padding: 0 10px; min-height: 32px; font-size: 13px; selection-background-color: {p['accent']}; }}
QLineEdit:focus {{ border-color: {p['accent']}; }}
QLineEdit:disabled {{ color: {p['text_3']}; background: {p['bg_subtle']}; }}
QComboBox {{ background: {p['bg_app']}; color: {p['text_1']}; border: 1px solid {p['border_strong']}; border-radius: 8px; padding: 0 10px; min-height: 32px; font-size: 13px; }}
QComboBox:focus {{ border-color: {p['accent']}; }}
QComboBox:disabled {{ color: {p['text_3']}; background: {p['bg_subtle']}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{ background: {p['bg_card']}; color: {p['text_1']}; border: 1px solid {p['border']}; selection-background-color: {p['accent_soft']}; selection-color: {p['accent']}; outline: 0px; }}
QPushButton {{ font-size: 13px; }}
QPushButton#onboardingNextButton, QPushButton#onboardingFinishButton {{ background: {p['accent']}; color: {p['on_accent']}; border: none; border-radius: 8px; min-height: 32px; padding: 0 16px; font-weight: 600; }}
QPushButton#onboardingNextButton:hover, QPushButton#onboardingFinishButton:hover {{ background: {p['accent_hover']}; }}
QPushButton#onboardingNextButton:disabled, QPushButton#onboardingFinishButton:disabled {{ background: {p['border_strong']}; color: {p['text_3']}; }}
QPushButton#onboardingBackButton, QPushButton#onboardingSkipButton {{ background: transparent; border: none; color: {p['text_1']}; border-radius: 8px; min-height: 32px; padding: 0 12px; }}
QPushButton#onboardingBackButton:hover, QPushButton#onboardingSkipButton:hover {{ background: {p['bg_subtle']}; }}
QPushButton#onboardingBackButton:focus, QPushButton#onboardingSkipButton:focus {{ border: 1px solid {p['accent']}; }}
QPushButton#onboardingSkipButton {{ color: {p['text_2']}; }}
QPushButton#onboardingTestButton, QPushButton#onboardingFetchModelsButton, QPushButton#onboardingRetryButton, QPushButton#onboardingVoiceRetry, QPushButton#onboardingVoiceContinue, QPushButton#onboardingBrowseButton {{ background: {p['bg_card']}; color: {p['text_1']}; border: 1px solid {p['border_strong']}; border-radius: 8px; min-height: 32px; padding: 0 14px; }}
QPushButton#onboardingTestButton:hover, QPushButton#onboardingFetchModelsButton:hover, QPushButton#onboardingRetryButton:hover, QPushButton#onboardingVoiceRetry:hover, QPushButton#onboardingVoiceContinue:hover, QPushButton#onboardingBrowseButton:hover {{ background: {p['bg_subtle']}; }}
QPushButton#onboardingTestButton:disabled, QPushButton#onboardingFetchModelsButton:disabled, QPushButton#onboardingBrowseButton:disabled {{ color: {p['text_3']}; background: {p['bg_subtle']}; }}
QPushButton#onboardingTestButton:focus, QPushButton#onboardingFetchModelsButton:focus, QPushButton#onboardingRetryButton:focus, QPushButton#onboardingVoiceRetry:focus, QPushButton#onboardingVoiceContinue:focus, QPushButton#onboardingBrowseButton:focus {{ border-color: {p['accent']}; }}
QPushButton#onboardingLaterButton, QPushButton#onboardingVoiceCancel {{ background: transparent; border: none; color: {p['text_2']}; border-radius: 8px; min-height: 32px; padding: 0 12px; }}
QPushButton#onboardingLaterButton:hover, QPushButton#onboardingVoiceCancel:hover {{ background: {p['bg_subtle']}; color: {p['text_1']}; }}
QPushButton#onboardingEyeButton {{ background: {p['bg_card']}; border: 1px solid {p['border_strong']}; border-radius: 8px; padding: 0; }}
QPushButton#onboardingEyeButton:hover {{ background: {p['bg_subtle']}; }}
QPushButton#onboardingEyeButton:checked {{ border-color: {p['accent']}; }}
QPushButton#onboardingVoiceDownloadButton {{ background: {p['accent']}; color: {p['on_accent']}; border: none; border-radius: 8px; min-height: 32px; padding: 0 14px; font-weight: 600; }}
QPushButton#onboardingVoiceDownloadButton:hover {{ background: {p['accent_hover']}; }}
QPushButton#onboardingVoiceDownloadButton:disabled {{ background: {p['bg_subtle']}; color: {p['text_3']}; border: 1px solid {p['border']}; font-weight: 400; }}
QProgressBar {{ background: {p['bg_subtle']}; border: none; border-radius: 3px; min-height: 6px; max-height: 6px; }}
QProgressBar::chunk {{ background: {p['accent']}; border-radius: 3px; }}
QFrame#onboardingSummaryRow {{ background: transparent; border-bottom: 1px solid {p['border']}; }}
QFrame#onboardingSummaryRow[last="true"] {{ border-bottom: none; }}
QLabel#onboardingSummaryText {{ font-size: 13px; color: {p['text_1']}; }}
QLabel#onboardingSummaryLabel {{ font-size: 12px; color: {p['text_2']}; }}
QLabel#onboardingStepHint {{ font-size: 12px; color: {p['text_3']}; }}
QDialog#modelListDialog {{ background: {p['bg_app']}; }}
QDialog#modelListDialog QLabel {{ color: {p['text_1']}; font-size: 13px; }}
QDialog#modelListDialog QLabel#modelListStatus {{ color: {p['text_2']}; }}
QDialog#modelListDialog QListWidget {{ background: {p['bg_card']}; border: 1px solid {p['border']}; border-radius: 8px; color: {p['text_1']}; }}
QDialog#modelListDialog QListWidget::item {{ padding: 6px 8px; border-radius: 6px; }}
QDialog#modelListDialog QListWidget::item:selected {{ background: {p['accent_soft']}; color: {p['accent']}; }}
QDialog#modelListDialog QPushButton {{ background: {p['bg_card']}; color: {p['text_1']}; border: 1px solid {p['border_strong']}; border-radius: 8px; min-height: 30px; padding: 0 12px; }}
QDialog#modelListDialog QPushButton:hover {{ background: {p['bg_subtle']}; }}
QDialog#modelListDialog QPushButton:disabled {{ color: {p['text_3']}; }}
QDialog#modelListDialog QPushButton#modelListApply {{ background: {p['accent']}; border-color: {p['accent']}; color: {p['on_accent']}; font-weight: 600; }}
QDialog#modelListDialog QPushButton#modelListApply:hover {{ background: {p['accent_hover']}; }}
QDialog#modelListDialog QPushButton#modelListApply:disabled {{ background: {p['border_strong']}; border-color: {p['border_strong']}; color: {p['text_3']}; }}
"""
