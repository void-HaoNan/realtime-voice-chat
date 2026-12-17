# -*- coding: utf-8 -*-
"""B站扫码登录模态框（设置页「扫码登录」按钮的呈现层）。

不卡 UI：begin_qr 与后续 2s 轮询都在后台线程跑，经 Qt 信号投回 GUI 线程；
二维码字节在 QLabel 里用 QPixmap 展示；180s 过期由 DanmakuLoginManager 判定；
取消/关闭会调 manager.cancel() 终止本进程拉起的登录子进程并释放桌宠登录锁。
"""
from __future__ import annotations

import base64
import binascii
import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QLabel, QPushButton, QVBoxLayout

#: 轮询间隔（与提取台一致：2 秒一次 auth status）
POLL_INTERVAL_S = 2.0
QR_PIXMAP_SIZE = 220
#: 状态没给 retry_after_seconds 时的兜底轮询下限（避免 0 忙等）
_MIN_POLL_INTERVAL_S = 0.01


def _poll_interval(state: dict, default_s: float) -> float:
    raw = state.get("retry_after_seconds") if isinstance(state, dict) else None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = float(default_s)
    return max(_MIN_POLL_INTERVAL_S, value)


def _decode_data_url(data_url) -> bytes:
    text = str(data_url or "").strip()
    if not text.startswith("data:") or "," not in text:
        return b""
    try:
        return base64.b64decode(text.split(",", 1)[1].strip(), validate=False)
    except (binascii.Error, ValueError):
        return b""


class _LoginSignals(QObject):
    update = Signal(object)
    finished = Signal(object)


class DanmakuLoginDialog(QDialog):
    """扫码登录弹窗：展示二维码、轮询登录态、取消即终止子进程。

    通用 QR 会话：B站走 ``DanmakuLoginManager``（begin_qr/poll_once/cancel/
    read_cookie_header），抖音走 ``DouyinLoginSession``（成功状态带 account_id）。
    """

    def __init__(self, manager, parent=None, *, poll_interval_s: float = POLL_INTERVAL_S,
                 title: str = "B站扫码登录", pending_hint: str = "",
                 qr_accessible_name: str = "B站登录二维码"):
        super().__init__(parent)
        self.manager = manager
        self._poll_interval_s = max(0.01, float(poll_interval_s))
        self._pending_hint = str(pending_hint or "")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._cancelled = False
        #: 成功后的 Cookie 头（由设置页写入钥匙串）
        self.cookie_header = ""
        #: 抖音扫码成功后的账号标识（B站为空）
        self.account_id = ""
        #: 成功/失败提示（由设置页显示在登录状态行）
        self.result_message = ""

        self.setObjectName("danmakuLoginDialog")
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(340)

        self.qr_label = QLabel(self)
        self.qr_label.setObjectName("danmakuLoginQr")
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setMinimumSize(QR_PIXMAP_SIZE, QR_PIXMAP_SIZE)
        self.qr_label.setAccessibleName(qr_accessible_name)

        self.status_label = QLabel("正在准备二维码…", self)
        self.status_label.setObjectName("danmakuLoginStatus")
        self.status_label.setWordWrap(True)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.cancel_btn = QPushButton("取消", self)
        self.cancel_btn.setObjectName("danmakuLoginCancel")

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.addWidget(self.qr_label)
        layout.addWidget(self.status_label)
        layout.addWidget(self.cancel_btn)

        self._signals = _LoginSignals(self)
        self._signals.update.connect(self._on_update)
        self._signals.finished.connect(self._on_finished)
        self.cancel_btn.clicked.connect(self.reject)

    # ------------------------------------------------------------ 生命周期

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._worker, name="danmaku-login-poll", daemon=True)
            self._thread.start()

    def exec(self) -> int:
        self._stop.clear()
        return super().exec()

    def reject(self) -> None:
        self._stop_worker()
        super().reject()

    def accept(self) -> None:
        self._stop_worker()
        super().accept()

    def done(self, result: int) -> None:  # noqa: D401 - Qt API
        self._stop_worker()
        super().done(result)

    def _stop_worker(self) -> None:
        self._stop.set()
        if not self._cancelled:
            self._cancelled = True
            try:
                self.manager.cancel()
            except Exception:  # noqa: BLE001 - 取消失败不影响关窗
                pass

    # ------------------------------------------------------------ 后台线程

    def _emit(self, signal_name: str, payload: dict) -> None:
        try:
            getattr(self._signals, signal_name).emit(payload)
        except RuntimeError:
            pass

    def _worker(self) -> None:
        state: dict = {}
        try:
            state = self.manager.begin_qr()
            self._emit("update", state)
            while not self._stop.is_set() and state.get("state") == "pending":
                if self._stop.wait(_poll_interval(state, self._poll_interval_s)):
                    return
                state = self.manager.poll_once()
                self._emit("update", state)
            if not self._stop.is_set():
                self._emit("finished", state)
        except Exception as exc:  # noqa: BLE001 - worker 顶层兜底
            if not self._stop.is_set():
                self._emit("finished", {
                    "state": "error",
                    "detail": f"{type(exc).__name__}: {exc}",
                })

    # ------------------------------------------------------------ GUI 槽

    def _show_qr(self, data: bytes) -> bool:
        pixmap = QPixmap()
        if not pixmap.loadFromData(bytes(data), "PNG"):
            return False
        self.qr_label.setPixmap(pixmap.scaled(
            QR_PIXMAP_SIZE, QR_PIXMAP_SIZE,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        ))
        return True

    def _on_update(self, state: dict) -> None:
        if not isinstance(state, dict):
            return
        name = state.get("state")
        if name == "pending":
            png = state.get("qr_png") or _decode_data_url(state.get("qr_data_url"))
            if png and self._show_qr(png):
                self.status_label.setText(
                    self._pending_hint
                    or "请用手机 B站客户端扫码并确认登录（二维码 180 秒内有效）")
                return
            detail = str(state.get("detail") or "")
            self.status_label.setText(
                detail or "等待二维码生成…（长时间未出现请取消后重新点击「扫码登录」）")
        elif name == "reuse":
            self.status_label.setText("沿用提取台已登录账号")

    def _on_finished(self, state: dict) -> None:
        state = state if isinstance(state, dict) else {}
        name = state.get("state")
        if name in ("reuse", "logged_in"):
            header = ""
            reader = getattr(self.manager, "read_cookie_header", None)
            if callable(reader):
                try:
                    header = reader() or ""
                except Exception:  # noqa: BLE001 - 读取失败按空处理
                    header = ""
            account_id = str(state.get("account_id") or "").strip()
            self.cookie_header = header
            self.account_id = account_id
            if name == "reuse":
                self.result_message = "沿用提取台已登录账号"
                self.status_label.setText("沿用提取台已登录账号")
            elif account_id or header:
                self.result_message = "扫码登录成功"
                self.status_label.setText("扫码登录成功")
            else:
                self.result_message = "登录成功但没能读取登录凭据"
                self.status_label.setText("登录成功，但没能读取登录凭据；请改用手动粘贴 Cookie")
            self.accept()
            return
        if name == "expired":
            message = str(state.get("detail") or "二维码已过期，请重新获取二维码")
        elif name == "busy":
            message = str(state.get("detail") or "已有一次扫码登录正在进行")
        elif name == "not_installed":
            message = str(state.get("detail") or "未找到 bit 工具")
        else:
            message = str(state.get("detail") or "扫码登录失败")
        self.result_message = message
        self.status_label.setText(message)
        self.reject()
