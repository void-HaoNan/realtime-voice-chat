# -*- coding: utf-8 -*-
"""本地语音服务不可用回退弹窗（非阻塞 modeless QDialog）。

Q10 B / Q12 A：显存不足或本地语音服务启动失败时，让用户选择
「切到豆包云」「重试本地」或「稍后再说」。回调由宿主注入；本模块只负责
展示与关闭，不调用 ``exec()``、不阻塞事件循环。Qt 导入仅在本模块。
"""
from __future__ import annotations

import logging

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
)

log = logging.getLogger(__name__)

DIALOG_TITLE = "本地语音服务不可用"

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

        self.message_label = QLabel("", self)
        self.message_label.setObjectName("voiceFallbackMessage")
        self.message_label.setWordWrap(True)
        self.message_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.message_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        self.message_label.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.message_label.setMaximumHeight(220)
        root.addWidget(self.message_label, 1)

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

    def update_prompt(self, prompt):
        self.prompt = prompt
        message = _prompt_message(prompt) or (
            "本地语音服务当前不可用。是否切换到豆包云，或重试本地语音服务？")
        self.message_label.setText(message)
        self.adjustSize()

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
