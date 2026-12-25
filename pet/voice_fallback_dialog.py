# -*- coding: utf-8 -*-
"""本地语音服务不可用回退弹窗（非阻塞 modeless QDialog）。

Q10 B / Q12 A：显存不足或本地语音服务启动失败时，让用户选择
「切到豆包云」「重试本地」或「稍后再说」。回调由宿主注入；本模块只负责
展示与关闭，不调用 ``exec()``、不阻塞事件循环。Qt 导入仅在本模块。
"""
from __future__ import annotations

import logging

from PySide6.QtCore import QRect, Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
)

log = logging.getLogger(__name__)

DIALOG_TITLE = "本地语音服务不可用"
VRAM_DIALOG_TITLE = "显存不足，本地语音服务暂不可用"

_VRAM_REASON_CODES = frozenset({"free_vram_low", "total_vram_low"})

_DIALOG_QSS = """
QDialog#voiceFallbackDialog {
    background: #f7f8fb;
}
QLabel#voiceFallbackTitle {
    font-size: 18px;
    font-weight: 700;
    color: #1f2430;
}
QLabel#voiceFallbackMessage {
    font-size: 13px;
    color: #374151;
    background: #ffffff;
    border: 1px solid #e2e6ef;
    border-radius: 10px;
    padding: 12px;
}
QPushButton#voiceFallbackCloud {
    background: #2563eb;
    color: #ffffff;
    border: none;
    border-radius: 8px;
    padding: 8px 18px;
    font-weight: 600;
}
QPushButton#voiceFallbackCloud:hover {
    background: #1d4ed8;
}
QPushButton#voiceFallbackRetry {
    background: #eef1f6;
    color: #1f2430;
    border: none;
    border-radius: 8px;
    padding: 8px 18px;
    font-weight: 600;
}
QPushButton#voiceFallbackLater {
    background: #eef1f6;
    color: #374151;
    border: none;
    border-radius: 8px;
    padding: 8px 18px;
}
"""


def _prompt_message(prompt) -> str:
    if isinstance(prompt, dict):
        text = prompt.get("user_message") or prompt.get("message") or ""
    else:
        text = getattr(prompt, "user_message", None)
        if text is None:
            text = prompt if isinstance(prompt, str) else ""
    return str(text or "").strip()


def _is_vram_prompt(prompt) -> bool:
    """显存不足类回退提示：标题直接点明原因，而不是泛泛的「服务不可用」。"""
    if isinstance(prompt, dict):
        codes = list(prompt.get("reasons") or ()) + [prompt.get("reason_code") or ""]
        text = prompt.get("user_message") or prompt.get("message") or ""
    else:
        codes = list(getattr(prompt, "reasons", ()) or ()) + [
            getattr(prompt, "reason_code", "") or ""]
        text = getattr(prompt, "user_message", "") or ""
    if any(str(code) in _VRAM_REASON_CODES for code in codes):
        return True
    return "显存不足" in str(text or "")


def _dialog_title(prompt) -> str:
    return VRAM_DIALOG_TITLE if _is_vram_prompt(prompt) else DIALOG_TITLE


class VoiceFallbackDialog(QDialog):
    """本地语音服务不可用提示（modeless，不阻塞桌宠交互）。"""

    def __init__(
        self,
        prompt,
        *,
        parent=None,
        on_switch_cloud=None,
        on_retry_local=None,
        on_later=None,
    ):
        super().__init__(parent)
        self.setObjectName("voiceFallbackDialog")
        self.setWindowTitle(DIALOG_TITLE)
        self.setModal(False)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setStyleSheet(_DIALOG_QSS)
        self.setMinimumWidth(520)
        self.setSizeGripEnabled(True)
        self.prompt = prompt
        self._on_switch_cloud_cb = on_switch_cloud
        self._on_retry_local_cb = on_retry_local
        self._on_later_cb = on_later
        self._build_ui()
        self.update_prompt(prompt)

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 16)
        root.setSpacing(12)

        self.title_label = QLabel(DIALOG_TITLE, self)
        self.title_label.setObjectName("voiceFallbackTitle")
        root.addWidget(self.title_label)

        self.message_label = QLabel("")
        self.message_label.setObjectName("voiceFallbackMessage")
        self.message_label.setWordWrap(True)
        self.message_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.message_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        self.message_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        # 长文案不再被 220px 高度硬裁：放进滚动区，短文案按内容自适应（不出滚动条），
        # 长文案可滚动读完；最大高度随可用屏幕收缩。
        self.message_scroll = QScrollArea(self)
        self.message_scroll.setObjectName("voiceFallbackMessageScroll")
        self.message_scroll.setWidgetResizable(True)
        self.message_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.message_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.message_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.message_scroll.setStyleSheet(
            "QScrollArea#voiceFallbackMessageScroll { background: transparent; border: none; }"
            "QScrollArea#voiceFallbackMessageScroll > QWidget > QWidget { background: transparent; }")
        self.message_scroll.setWidget(self.message_label)
        root.addWidget(self.message_scroll, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addStretch(1)
        self.later_button = QPushButton("稍后再说", self)
        self.later_button.setObjectName("voiceFallbackLater")
        self.later_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.later_button.clicked.connect(self._on_later_clicked)
        footer.addWidget(self.later_button)
        self.retry_local_button = QPushButton("重试本地", self)
        self.retry_local_button.setObjectName("voiceFallbackRetry")
        self.retry_local_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.retry_local_button.clicked.connect(self._on_retry_local_clicked)
        footer.addWidget(self.retry_local_button)
        self.switch_cloud_button = QPushButton("切到豆包云", self)
        self.switch_cloud_button.setObjectName("voiceFallbackCloud")
        self.switch_cloud_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.switch_cloud_button.clicked.connect(self._on_switch_cloud_clicked)
        footer.addWidget(self.switch_cloud_button)
        root.addLayout(footer)

    def _message_max_height(self) -> int:
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            return max(160, min(380, int(available.height() * 0.45)))
        return 380

    def _sync_message_height(self) -> None:
        """按当前宽度量文案所需高度：短文案贴内容高（无滚动条），长文案封顶可滚。"""
        if not hasattr(self, "message_scroll"):
            return
        text = self.message_label.text()
        if not text:
            self.message_scroll.setFixedHeight(0)
            return
        width = max(520, self.width())
        max_h = self._message_max_height()
        need = 0
        metrics = self.message_label.fontMetrics()
        for _pass in range(2):
            with_bar = need > max_h
            content_w = max(120, width - 44 - 24 - 2 - (16 if with_bar else 0))
            bounds = metrics.boundingRect(
                QRect(0, 0, content_w, 100000),
                int(Qt.TextFlag.TextWordWrap),
                text,
            )
            text_h = bounds.height()
            need = int(text_h) + 34
        self.message_label.setMinimumHeight(need)
        self.message_scroll.setFixedHeight(min(need, max_h))

    def update_prompt(self, prompt):
        self.prompt = prompt
        title = _dialog_title(prompt)
        self.setWindowTitle(title)
        try:
            self.title_label.setText(title)
        except Exception:
            pass
        message = _prompt_message(prompt) or (
            "本地语音服务当前不可用。是否切换到豆包云，或重试本地语音服务？")
        self.message_label.setText(message)
        self._sync_message_height()
        self.adjustSize()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        if getattr(self, "_syncing_message", False):
            return
        self._syncing_message = True
        try:
            self._sync_message_height()
        finally:
            self._syncing_message = False

    def _invoke(self, callback, label: str):
        if not callable(callback):
            return
        try:
            callback()
        except Exception:
            log.exception("本地语音回退动作执行失败：%s", label)

    def _on_switch_cloud_clicked(self):
        self._invoke(self._on_switch_cloud_cb, "切到豆包云")
        self.accept()

    def _on_retry_local_clicked(self):
        self._invoke(self._on_retry_local_cb, "重试本地")
        self.accept()

    def _on_later_clicked(self):
        self._invoke(self._on_later_cb, "稍后再说")
        self.reject()
