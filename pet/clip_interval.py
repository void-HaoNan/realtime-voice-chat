# -*- coding: utf-8 -*-
"""播放节拍间隔落地（FrameSeqClip / WebMClip 共用）。

两个 clip 都按 QTimer 节拍推进帧，运行中变速都走同一套"同值不碰 QTimer、
真变速排到下一次 timeout 落地"的规则：对运行中的 QTimer 重设间隔
（``setInterval`` / ``start(ms)`` 同语义）会重开倒计时，抹掉当拍已走掉的
时间（下一帧最多被推迟一个整间隔）。飞行期 ``set_flight_anim_speed``
每 ~4 个 tick（≈64ms）就写一次速率、每次写入都跨过一个间隔档，于是帧交付
被反复推迟（实机"上下飞帧数上不去"，I1 真 QTimer 探针：每 64ms 写一次同值
→ 2s 只交付 31 帧 vs 不写 47 帧）。

规则：目标间隔与当前一致 → 什么都不做（连 QTimer 都不碰）；真变了且帧表
正在运行 → 记在 ``_pending_interval``，由下一次 timeout 入口（FrameSeqClip
的 ``_advance`` / WebMClip 的 ``_poll``）调 ``_flush_pending_interval`` 落地
——那一刻倒计时本来就要重开，零额外代价。帧表未运行时立即落地：
``_switch()`` 在 ``movie.start()`` 之前设速率的老语义不变（否则新动画会继续
用默认 1x 间隔起播）。

宿主类契约：构造时创建 ``self._timer``（QTimer）并初始化
``self._pending_interval = None``；两个 clip 各自保留自己的
``set_playback_speed``（FrameSeqClip 用 ``_interval_ms()``，WebMClip 用
``_timer_interval()`` + ``_upgrade_loop_reader_readrate()``）。
"""
from __future__ import annotations


class ClipIntervalMixin:
    """共享的播放间隔落地方法（无状态、无 ``__init__``，不参与 Qt 对象初始化）。"""

    def _apply_interval(self, interval: int) -> None:
        """落地节拍间隔：同值不重设，运行中真变速排到下一次 timeout 落地。

        对运行中的 QTimer 重设间隔（``setInterval`` / ``start(ms)`` 同语义）会
        重开倒计时，抹掉当拍已走掉的时间（下一帧最多被推迟一个整间隔）。同值
        直接不碰；真变了且帧表在跑 → 记 ``_pending_interval``，由下一次 timeout
        入口落地（那一刻倒计时本来就要重开，零额外代价）。帧表未运行时立即
        落地（起播前设速率的老语义不变）。
        """
        interval = max(1, int(interval))
        if interval == self._timer.interval():
            self._pending_interval = None
            return
        if self._timer.isActive():
            self._pending_interval = interval
            return
        self._pending_interval = None
        self._timer.setInterval(interval)

    def _flush_pending_interval(self) -> None:
        """把排队的间隔落地（由帧表 timeout 入口调用：倒计时刚重开，零代价）。"""
        pending = self._pending_interval
        if pending is None:
            return
        self._pending_interval = None
        if pending != self._timer.interval():
            self._timer.setInterval(pending)

    def _set_interval_now(self, interval: int) -> None:
        """立即落地间隔（帧表未运行 / 即将 start 的路径：没有倒计时要保）。"""
        self._pending_interval = None
        self._timer.setInterval(max(1, int(interval)))
