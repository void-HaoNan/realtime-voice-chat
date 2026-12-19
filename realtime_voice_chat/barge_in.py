# -*- coding: utf-8 -*-
"""打断检测（能量阈状态机，纯逻辑可单测，无硬件/Qt/网络依赖）。

播放中用户插话 → 先暂停播放、再等确认窗口（Q17 A 假打断恢复）：
- 播放中连续超阈达到 ``candidate_ms``（默认 60ms）→ 发出 ``pause``（暂停播放）；
- 暂停后若语音继续保持超阈达到 ``confirm_ms``（默认 180ms，150–250ms 区间）
  → 发出 ``confirm`` 并锁存（service 走打断编排：reset/停 LLM/重臂 ASR）；
- 确认窗口内能量掉下来（附和/噪声/假打断）→ 发出 ``resume``，从暂停处续播。

阈值抬高 factor 倍防宠物自声回声自激（真 AEC 属二期，WP8 分期）。
播放结束尾 guard 防房间混响/waveOut 尾误触；guarding 期间（含 candidate /
paused / confirmed / 尾 guard）service 屏蔽常规端点/ASR 路径。
打断成功后 service 调 reset()——有意转听，waveOut 已截断无回声尾，不需 guard。

兼容参数 ``trigger_ms``：旧语义「连续超阈 trigger_ms 触发」。新状态机下若未显式
给 ``confirm_ms``，它作为暂停后的确认窗口（默认 200ms，落在 150–250ms 区间）；
显式 ``confirm_ms`` 优先。
"""
from __future__ import annotations

from .endpoint import BYTES_PER_MS, frame_rms

DEFAULT_CANDIDATE_MS = 60
DEFAULT_CONFIRM_MS = 180
DEFAULT_TAIL_GUARD_MS = 300


class BargeInDetector:
    """feed_event(pcm16, playback_active=...) -> "none"|"pause"|"confirm"|"resume"。

    ``feed(...) -> bool`` 为旧接口：仅在确认打断（``confirm``）时返回 True。
    """

    def __init__(self, *, rms_threshold: float = 300.0, playback_factor: float = 3.0,
                 trigger_ms: int | None = None, tail_guard_ms: int = DEFAULT_TAIL_GUARD_MS,
                 candidate_ms: int = DEFAULT_CANDIDATE_MS,
                 confirm_ms: int | None = None):
        self._raised = float(rms_threshold) * float(playback_factor)
        if confirm_ms is None:
            confirm_ms = trigger_ms if trigger_ms is not None else DEFAULT_CONFIRM_MS
        self._candidate_ms = max(0.0, float(candidate_ms))
        self._confirm_ms = max(0.0, float(confirm_ms))
        self._guard_ms = max(0, int(tail_guard_ms))
        self._voiced_ms = 0.0
        self._paused_ms = 0.0
        self._paused = False
        self._fired = False
        self._playing = False
        self._guard_left_ms = 0.0

    @property
    def guarding(self) -> bool:
        """播放中或尾 guard：常规端点/ASR 路径应被屏蔽。"""
        return self._playing or self._guard_left_ms > 0

    @property
    def paused(self) -> bool:
        """是否已发出 pause、正在等确认/恢复。"""
        return self._paused

    def feed(self, pcm16: bytes, *, playback_active: bool) -> bool:
        """旧接口：仅在确认打断时返回 True（每播放回合最多一次）。"""
        return self.feed_event(pcm16, playback_active=playback_active) == "confirm"

    def feed_event(self, pcm16: bytes, *, playback_active: bool) -> str:
        ms = len(pcm16) / BYTES_PER_MS
        if playback_active:
            self._playing = True
            self._guard_left_ms = 0.0
            if self._fired:
                return "none"
            loud = frame_rms(pcm16) >= self._raised
            if not loud:
                if self._paused:
                    # 假打断/附和：恢复播放并清零候选累计
                    self._paused = False
                    self._paused_ms = 0.0
                    self._voiced_ms = 0.0
                    return "resume"
                self._voiced_ms = 0.0
                return "none"
            if self._paused:
                self._paused_ms += ms
                if self._paused_ms >= self._confirm_ms:
                    self._fired = True
                    self._paused = False
                    return "confirm"
                return "none"
            self._voiced_ms += ms
            if self._voiced_ms >= self._candidate_ms:
                self._paused = True
                self._paused_ms = 0.0
                return "pause"
            return "none"
        if self._playing:
            self._playing = False
            self._guard_left_ms = float(self._guard_ms)
            self._voiced_ms = 0.0
            self._paused_ms = 0.0
            self._paused = False
            self._fired = False
        if self._guard_left_ms > 0:
            self._guard_left_ms = max(0.0, self._guard_left_ms - ms)
        return "none"

    def reset(self) -> None:
        self._voiced_ms = 0.0
        self._paused_ms = 0.0
        self._paused = False
        self._fired = False
        self._playing = False
        self._guard_left_ms = 0.0
