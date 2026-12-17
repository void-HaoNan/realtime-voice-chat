# -*- coding: utf-8 -*-
"""语音聊天主循环泵调度器协议与默认 stdlib 实现。

核心不依赖 Qt：Service 只认 ``start(interval_ms, callback) / stop()`` 两个方法。
- 默认 :class:`ThreadScheduler`：独立 daemon 线程按间隔调用回调（headless 可用）；
- 桌宠适配器传入 QTimer 实现（回调落 GUI 主线程，气泡等 Qt 对象可安全触碰）。
"""
from __future__ import annotations

import logging
import threading
from typing import Callable, Protocol, runtime_checkable

logger = logging.getLogger("realtime_voice_chat.scheduler")


@runtime_checkable
class Scheduler(Protocol):
    """周期泵协议：启动按 interval_ms 周期调用 callback，stop 停止且可重启。"""

    def start(self, interval_ms: int, callback: Callable[[], None]) -> None: ...

    def stop(self) -> None: ...


class ThreadScheduler:
    """stdlib 线程调度器：daemon 线程 + Event.wait 控制节拍；异常不杀线程。"""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def start(self, interval_ms: int, callback: Callable[[], None]) -> None:
        self.stop()
        interval = max(0.001, float(interval_ms) / 1000.0)
        self._stop.clear()

        def _run() -> None:
            while not self._stop.wait(interval):
                try:
                    callback()
                except Exception:  # noqa: BLE001 - 单次泵异常不终止调度线程
                    logger.exception("语音聊天泵回调异常")

        thread = threading.Thread(target=_run, name="voice-chat-scheduler", daemon=True)
        with self._lock:
            self._thread = thread
        thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
