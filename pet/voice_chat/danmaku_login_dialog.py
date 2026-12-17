# -*- coding: utf-8 -*-
"""扫码登录模态框（设置页「扫码登录 / 一键配置」按钮的呈现层）。

不卡 UI：begin_qr 与后续轮询都在后台线程跑，经 Qt 信号投回 GUI 线程；
二维码字节在 QLabel 里用 QPixmap 展示；加载中显示占位「正在获取二维码…」，
二维码有效期内显示倒计时；过期后在**不关窗**的情况下给出「重新获取二维码」按钮；
取消/关闭会调 manager.cancel() 终止本进程拉起的登录子进程并释放桌宠登录锁。

错误文案统一走 ``realtime_voice_chat.cli_install.error_text``：主句状态 + 次句动作，
原始异常技术细节只进工具提示（tooltip）/日志，不直接拼进可见文案。
"""
from __future__ import annotations

import base64
import binascii
import math
import threading
import time

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QLabel, QPushButton, QVBoxLayout

from realtime_voice_chat.cli_install import error_pair, error_text

#: 轮询间隔（与提取台一致：2 秒一次 auth status）
POLL_INTERVAL_S = 2.0
QR_PIXMAP_SIZE = 220
#: 倒计时刷新间隔（毫秒）
COUNTDOWN_INTERVAL_MS = 500
#: 状态没给 retry_after_seconds 时的兜底轮询下限（避免 0 忙等）
_MIN_POLL_INTERVAL_S = 0.01

_LOADING_TEXT = "正在获取二维码…"
_EXPIRED_TEXT = "二维码已过期，请重新获取二维码"
_CANCELLED_TEXT = "已取消扫码"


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
    """扫码登录弹窗：展示二维码、倒计时、过期重试、取消即终止子进程。

    通用 QR 会话：B站走 ``DanmakuLoginManager``（begin_qr/poll_once/cancel/
    read_cookie_header），抖音走 ``DouyinLoginSession``（成功状态带 account_id）。
    """

    def __init__(self, manager, parent=None, *, poll_interval_s: float = POLL_INTERVAL_S,
                 title: str = "B站扫码登录", pending_hint: str = "",
                 qr_accessible_name: str = "B站登录二维码", clock=None,
                 reuse: bool = True):
        super().__init__(parent)
        self.manager = manager
        self._poll_interval_s = max(0.01, float(poll_interval_s))
        self._pending_hint = str(pending_hint or "")
        self._clock = clock or time.monotonic
        self._reuse = bool(reuse)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._restart_old_threads: list[threading.Thread] = []
        self._cancelled = False
        self._run_generation = 0
        self._expires_at = 0.0
        self._expired = False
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

        self.status_label = QLabel(_LOADING_TEXT, self)
        self.status_label.setObjectName("danmakuLoginStatus")
        self.status_label.setWordWrap(True)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.countdown_label = QLabel("", self)
        self.countdown_label.setObjectName("danmakuLoginCountdown")
        self.countdown_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.retry_btn = QPushButton("重新获取二维码", self)
        self.retry_btn.setObjectName("danmakuLoginRetry")
        self.retry_btn.setVisible(False)

        self.cancel_btn = QPushButton("取消", self)
        self.cancel_btn.setObjectName("danmakuLoginCancel")

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.addWidget(self.qr_label)
        layout.addWidget(self.status_label)
        layout.addWidget(self.countdown_label)
        layout.addWidget(self.retry_btn)
        layout.addWidget(self.cancel_btn)

        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(COUNTDOWN_INTERVAL_MS)
        self._countdown_timer.timeout.connect(self._tick_countdown)
        self._restart_timer = QTimer(self)
        self._restart_timer.setInterval(20)
        self._restart_timer.timeout.connect(self._on_restart_ready)

        self._signals = _LoginSignals(self)
        self._signals.update.connect(self._on_update)
        self._signals.finished.connect(self._on_finished)
        self.retry_btn.clicked.connect(self._restart_login)
        self.cancel_btn.clicked.connect(self.reject)

    # ------------------------------------------------------------ 生命周期

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        if self._thread is None:
            self._start_worker()

    def exec(self) -> int:
        self._stop.clear()
        return super().exec()

    def reject(self) -> None:
        self._stop_worker()
        if not self.result_message:
            self.result_message = _CANCELLED_TEXT
        super().reject()

    def accept(self) -> None:
        self._stop_worker()
        super().accept()

    def done(self, result: int) -> None:  # noqa: D401 - Qt API
        self._stop_worker()
        super().done(result)

    def _stop_worker(self) -> None:
        self._countdown_timer.stop()
        self._restart_timer.stop()
        self._restart_old_threads = []
        try:
            self._stop.set()
        except Exception:  # noqa: BLE001
            pass
        if not self._cancelled:
            self._cancelled = True
            try:
                self.manager.cancel()
            except Exception:  # noqa: BLE001 - 取消失败不影响关窗
                pass

    def _start_worker(self) -> None:
        self._restart_timer.stop()
        self._restart_old_threads = []
        self._run_generation += 1
        generation = self._run_generation
        stop = threading.Event()
        self._stop = stop
        self._expires_at = 0.0
        self._expired = False
        self._countdown_timer.stop()
        self.countdown_label.setText("")
        self.retry_btn.setVisible(False)
        self.retry_btn.setEnabled(True)
        self.status_label.setToolTip("")
        self.status_label.setText(_LOADING_TEXT)
        thread = threading.Thread(
            target=self._worker, args=(generation, stop),
            name="danmaku-login-poll", daemon=True)
        self._thread = thread
        thread.start()

    def _restart_login(self) -> None:
        """过期后「重新获取二维码」：不关窗，作废旧会话并重新开始一轮扫码。"""
        old_threads = [
            thread for thread in [self._thread, *self._restart_old_threads]
            if thread is not None and thread.is_alive()
        ]
        try:
            self._stop.set()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.manager.cancel()
        except Exception:  # noqa: BLE001
            pass
        self._cancelled = False
        self._run_generation += 1
        self.result_message = ""
        self.qr_label.clear()
        self._thread = None
        self.countdown_label.setText("")
        self.status_label.setText(_LOADING_TEXT)
        self.retry_btn.setEnabled(False)
        for thread in old_threads:
            thread.join(timeout=0.2)
        alive = [thread for thread in old_threads if thread.is_alive()]
        if alive:
            self._restart_old_threads = alive
            self._restart_timer.start()
            return
        self._start_worker()

    def _on_restart_ready(self) -> None:
        if any(thread.is_alive() for thread in self._restart_old_threads):
            return
        self._restart_timer.stop()
        self._restart_old_threads = []
        if self._cancelled:
            return
        self._start_worker()

    # ------------------------------------------------------------ 后台线程

    def _emit(self, signal_name: str, generation: int, payload: dict) -> None:
        try:
            getattr(self._signals, signal_name).emit((generation, payload))
        except RuntimeError:
            pass

    def _begin_qr(self):
        if self._reuse:
            return self.manager.begin_qr()
        try:
            return self.manager.begin_qr(reuse=False)
        except TypeError as exc:
            if "reuse" not in str(exc):
                raise
            return self.manager.begin_qr()

    def _worker(self, generation: int | None = None, stop=None) -> None:
        if generation is None:
            generation = self._run_generation
        if stop is None:
            stop = self._stop
        state: dict = {}
        try:
            if stop.is_set():
                return
            state = self._begin_qr()
            if stop.is_set():
                return
            self._emit("update", generation, state)
            while (not stop.is_set() and isinstance(state, dict)
                   and state.get("state") == "pending"):
                if stop.wait(_poll_interval(state, self._poll_interval_s)):
                    return
                state = self.manager.poll_once()
                if stop.is_set():
                    return
                self._emit("update", generation, state)
            if not stop.is_set():
                self._emit("finished", generation, state)
        except Exception as exc:  # noqa: BLE001 - worker 顶层兜底
            if not stop.is_set():
                info = error_text(
                    "login_failed",
                    detail=f"{type(exc).__name__}: {exc}")
                self._emit("finished", generation, {
                    "state": "error",
                    "detail": info["error"],
                    "hint": info["hint"],
                    "tooltip": info["detail"],
                })

    # ------------------------------------------------------------ 倒计时

    def _remaining_seconds(self):
        if self._expires_at <= 0:
            return None
        return self._expires_at - float(self._clock())

    def _apply_expiry(self, state: dict) -> None:
        raw = state.get("expires_at") if isinstance(state, dict) else None
        value = 0.0
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            value = float(raw)
        elif isinstance(raw, str) and raw.strip():
            try:
                value = float(raw.strip())
            except ValueError:
                value = 0.0
        self._expires_at = value if value > 0 else 0.0
        if self._expires_at > 0:
            if not self._countdown_timer.isActive():
                self._countdown_timer.start()
            self._tick_countdown()
        else:
            self._countdown_timer.stop()
            self.countdown_label.setText("")

    def _tick_countdown(self) -> None:
        if self._expired:
            return
        remaining = self._remaining_seconds()
        if remaining is None:
            return
        if remaining <= 0:
            self._show_expired(_EXPIRED_TEXT)
            return
        total = int(math.ceil(remaining))
        minutes, seconds = divmod(max(0, total), 60)
        self.countdown_label.setText(f"有效期剩余 {minutes:02d}:{seconds:02d}")

    def _show_expired(self, message: str) -> None:
        self._expired = True
        self._countdown_timer.stop()
        self.countdown_label.setText("二维码已过期")
        self.status_label.setText(message)
        self.status_label.setToolTip("")
        self.retry_btn.setVisible(True)
        self.retry_btn.setEnabled(True)
        self.result_message = message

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

    @staticmethod
    def _unpack_envelope(envelope):
        if (isinstance(envelope, tuple) and len(envelope) == 2
                and isinstance(envelope[1], dict)):
            return envelope[0], envelope[1]
        if isinstance(envelope, dict):
            return None, envelope
        return None, {}

    def _on_update(self, envelope) -> None:
        generation, state = self._unpack_envelope(envelope)
        if generation is not None and generation != self._run_generation:
            return
        if not isinstance(state, dict):
            return
        name = state.get("state")
        if name == "pending":
            if self._expired:
                return
            self._apply_expiry(state)
            if self._expired:
                return
            png = state.get("qr_png") or _decode_data_url(state.get("qr_data_url"))
            if png and self._show_qr(png):
                self.status_label.setText(
                    self._pending_hint
                    or "请用手机 B站客户端扫码并确认登录")
                return
            detail = str(state.get("detail") or "")
            self.status_label.setText(detail or _LOADING_TEXT)
        elif name == "reuse":
            if not self._reuse:
                return
            self._countdown_timer.stop()
            self.countdown_label.setText("")
            self.status_label.setText("沿用提取台已登录账号")

    def _on_finished(self, envelope) -> None:
        generation, state = self._unpack_envelope(envelope)
        if generation is not None and generation != self._run_generation:
            return
        state = state if isinstance(state, dict) else {}
        name = state.get("state")
        if name == "reuse" and not self._reuse:
            self._countdown_timer.stop()
            self.countdown_label.setText("")
            self.result_message = "未能切换账号：登录工具返回了旧账号，请重试"
            self.status_label.setText(self.result_message)
            self.reject()
            return
        if name in ("reuse", "logged_in"):
            self._countdown_timer.stop()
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
                self.status_label.setText("登录成功，但没能读取凭据；请改用手动粘贴 Cookie")
            self.accept()
            return
        if name == "expired":
            message = str(state.get("detail") or _EXPIRED_TEXT)
            self._show_expired(message)
            return
        code = {"busy": "busy", "not_installed": "not_installed"}.get(
            name, "login_failed")
        default_error, default_hint = error_pair(code)
        message = str(state.get("detail") or default_error)
        hint = str(state.get("hint") or default_hint)
        self._countdown_timer.stop()
        self.countdown_label.setText("")
        self.result_message = message
        shown = message if not hint or hint in message else f"{message}\n{hint}"
        self.status_label.setText(shown)
        tooltip = state.get("tooltip") or state.get("detail_raw") or hint
        self.status_label.setToolTip(str(tooltip or ""))
        self.reject()
