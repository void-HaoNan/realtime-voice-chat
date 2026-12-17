# -*- coding: utf-8 -*-
"""打断检测（能量阈一期，纯逻辑可单测，无硬件/Qt/网络依赖）。

播放中用户插话 → 连续超阈 trigger_ms 才判打断（~100ms 的附和「嗯嗯」不触发，难题⑥）；
阈值抬高 factor 倍防宠物自声回声自激（真 AEC 属二期，WP8 分期）。
播放结束尾 guard 防房间混响/waveOut 尾误触；guarding 期间 service 屏蔽常规端点/ASR 路径。
打断成功后 service 调 reset()——有意转听，waveOut 已截断无回声尾，不需 guard。
"""
from __future__ import annotations

from .endpoint import BYTES_PER_MS, frame_rms


class BargeInDetector:
    """feed(pcm16, playback_active=...) -> 是否确认打断（每播放回合只发一次）。"""

    def __init__(self, *, rms_threshold: float = 300.0, playback_factor: float = 3.0,
                 trigger_ms: int = 200, tail_guard_ms: int = 300):
        self._raised = float(rms_threshold) * float(playback_factor)
        self._trigger_ms = int(trigger_ms)
        self._guard_ms = int(tail_guard_ms)
        self._voiced_ms = 0.0
        self._fired = False
        self._playing = False
        self._guard_left_ms = 0.0

    @property
    def guarding(self) -> bool:
        """播放中或尾 guard：常规端点/ASR 路径应被屏蔽。"""
        return self._playing or self._guard_left_ms > 0

    def feed(self, pcm16: bytes, *, playback_active: bool) -> bool:
        ms = len(pcm16) / BYTES_PER_MS
        if playback_active:
            self._playing = True
            self._guard_left_ms = 0.0
            if self._fired:
                return False
            if frame_rms(pcm16) >= self._raised:
                self._voiced_ms += ms
                if self._voiced_ms >= self._trigger_ms:
                    self._fired = True
                    return True
            else:
                self._voiced_ms = 0.0
            return False
        if self._playing:
            self._playing = False
            self._guard_left_ms = float(self._guard_ms)
            self._voiced_ms = 0.0
            self._fired = False
        if self._guard_left_ms > 0:
            self._guard_left_ms = max(0.0, self._guard_left_ms - ms)
        return False

    def reset(self) -> None:
        self._voiced_ms = 0.0
        self._fired = False
        self._playing = False
        self._guard_left_ms = 0.0
