# -*- coding: utf-8 -*-
"""模型列表选择对话框（设置页与首次向导共用）。

从 `pet/chat/ai_settings_page.py` 抽出的轻量 QDialog：只依赖 Qt 与
`.utils._safe_emit`，不引入设置页的重量级依赖（设置控件、记忆等），
首次向导可在运行期懒导入它，no-chat 变体也能安全跳过。

行为口径（与设置页原实现一致）：
- 只读当前草稿 Provider，不写配置、不落盘、不打印 Key；
- 后台线程 GET `{base_url}/models`，失败展示中文原因并允许「重新获取」；
- 选择并确认后把模型写回调用方（`selected_model`），取消不改当前模型。
"""
from __future__ import annotations

import threading

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QVBoxLayout,
)

from .utils import _safe_emit

#: 设置页默认的底部说明（首次向导传入自己的文案，避免让用户去「设置页」手动填）。
DEFAULT_MANUAL_HINT = "失败或列表不全时可在设置页手动填写模型 ID；取消不会修改当前模型。"


class ModelListDialog(QDialog):
    """获取 OpenAI 兼容 /models 列表并选择模型；只读草稿，不写配置。"""

    fetch_done = Signal(int, bool, object, str)

    def __init__(
        self,
        parent,
        *,
        capability: str,
        provider,
        fetch_models,
        timeout: float,
        title: str,
        manual_hint: str = DEFAULT_MANUAL_HINT,
    ):
        super().__init__(parent)
        self.setObjectName("modelListDialog")
        self.setWindowTitle(title)
        self.setModal(False)
        self.setMinimumWidth(460)
        self._capability = "vision" if capability == "vision" else "chat"
        self._provider = provider
        self._fetch_models = fetch_models
        self._timeout = timeout
        self._thread = None
        self._request_id = 0
        self.models: list[str] = []
        self.selected_model = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(10)
        self.hint_label = QLabel(
            "只显示接口实际返回且支持视觉理解的模型；当前模型会保留到选择成功。"
            if self._capability == "vision"
            else "只显示接口实际返回的可用对话模型；当前模型会保留到选择成功。",
            self,
        )
        self.hint_label.setWordWrap(True)
        root.addWidget(self.hint_label)
        self.status_label = QLabel("正在获取模型列表…", self)
        self.status_label.setObjectName("modelListStatus")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)
        self.list_widget = QListWidget(self)
        self.list_widget.setObjectName("modelListWidget")
        self.list_widget.setMinimumHeight(220)
        root.addWidget(self.list_widget, 1)
        self.manual_hint = QLabel(manual_hint or DEFAULT_MANUAL_HINT, self)
        self.manual_hint.setWordWrap(True)
        root.addWidget(self.manual_hint)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(8)
        self.retry_button = QPushButton("重新获取", self)
        self.retry_button.setObjectName("modelListRetry")
        self.retry_button.clicked.connect(self.start_fetch)
        self.apply_button = QPushButton("使用所选模型", self)
        self.apply_button.setObjectName("modelListApply")
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self._accept_selection)
        self.cancel_button = QPushButton("取消", self)
        self.cancel_button.setObjectName("modelListCancel")
        self.cancel_button.clicked.connect(self.reject)
        actions.addWidget(self.retry_button)
        actions.addStretch(1)
        actions.addWidget(self.apply_button)
        actions.addWidget(self.cancel_button)
        root.addLayout(actions)

        self.list_widget.itemDoubleClicked.connect(lambda *_: self._accept_selection())
        self.list_widget.currentItemChanged.connect(self._on_current_item_changed)
        self.fetch_done.connect(self._on_fetch_done)
        self.start_fetch()

    def _on_current_item_changed(self, current, _previous=None) -> None:
        self.apply_button.setEnabled(current is not None)

    def start_fetch(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._request_id += 1
        request_id = self._request_id
        self.models = []
        self.list_widget.clear()
        self.apply_button.setEnabled(False)
        self.retry_button.setEnabled(False)
        self.status_label.setText("正在获取模型列表…")
        self.status_label.setStyleSheet("")
        self._thread = threading.Thread(
            target=self._worker,
            args=(
                request_id,
                self._provider,
                self._capability,
                self._fetch_models,
                self._timeout,
            ),
            daemon=True,
            name="pet-model-list-fetch",
        )
        self._thread.start()

    def _worker(self, request_id, provider, capability, fetch_models, timeout) -> None:
        try:
            result = fetch_models(provider, capability=capability, timeout=timeout)
            ok = bool(getattr(result, "ok", False))
            models = list(getattr(result, "models", []) or [])
            error = str(getattr(result, "error", "") or "")
        except Exception as exc:  # noqa: BLE001 - 网络/解析/替身异常统一转为可读结果
            message = str(exc)
            key = str(getattr(provider, "api_key", "") or "")
            if key and key in message:
                message = message.replace(key, "***")
            ok, models, error = False, [], f"获取模型列表失败：{message}"
        key = str(getattr(provider, "api_key", "") or "")
        if key and key in error:
            error = error.replace(key, "***")
        _safe_emit(self, "fetch_done", request_id, ok, models, error)

    def _on_fetch_done(self, request_id: int, ok: bool, models, error: str) -> None:
        if request_id != self._request_id:
            return
        self._thread = None
        self.retry_button.setEnabled(True)
        if not ok:
            self.status_label.setText(error or "获取模型列表失败")
            self.status_label.setStyleSheet("color: #c9362b;")
            self.apply_button.setEnabled(False)
            return
        ids = [str(model) for model in (models or []) if str(model).strip()]
        self.models = ids
        self.list_widget.clear()
        if not ids:
            empty = (
                "未获取到支持视觉理解的模型，请检查服务商、API 地址与密钥"
                if self._capability == "vision"
                else "未获取到模型，请检查服务商、API 地址与密钥"
            )
            self.status_label.setText(empty)
            self.status_label.setStyleSheet("color: #c9362b;")
            self.apply_button.setEnabled(False)
            return
        for model in ids:
            self.list_widget.addItem(model)
        self.list_widget.setCurrentRow(0)
        self.apply_button.setEnabled(True)
        self.status_label.setText(f"已获取 {len(ids)} 个模型，选择一个后点「使用所选模型」。")
        self.status_label.setStyleSheet("color: #16843b;")

    def _accept_selection(self) -> None:
        item = self.list_widget.currentItem()
        if item is None:
            return
        model = str(item.text() or "").strip()
        if not model:
            return
        self.selected_model = model
        self.accept()
