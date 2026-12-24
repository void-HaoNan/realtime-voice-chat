# -*- coding: utf-8 -*-
"""能量端点状态机（纯逻辑，可单测，无硬件/Qt/网络依赖）。

PCM16 单声道 16k：每毫秒 32 字节。feed() 接受任意长度片段，按字节数累计静音时长，
返回事件列表：speech_start / probable_end / definite_end / speech_resume。

- probable_end：短静音达到（推测转写/抢跑触发点，对应 Amadeus 短静音 submit 思路）；
- definite_end：长静音达到（确定端点）；
- speech_resume：静音尾期间人声恢复（推测作废，静音计数清零重新累积）。

阈值/毫秒全部注入；config 键接线属阶段 6（WP6/C8），本模块保持配置无关。
"""
from __future__ import annotations

import array
import math

#: 16000Hz × 2 字节 ÷ 1000 = 每毫秒字节数
BYTES_PER_MS = 32

SPEECH_START = "speech_start"
PROBABLE_END = "probable_end"
DEFINITE_END = "definite_end"
SPEECH_RESUME = "speech_resume"


def frame_rms(pcm16: bytes) -> float:
    """PCM16 帧的 RMS（int16 幅度域）。空帧/奇数字节尾安全。"""
    if not pcm16:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm16[: len(pcm16) - len(pcm16) % 2])
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


class EndpointDetector:
    """能量端点：迟滞起始阈值 + 最短语音时长 + 短/长静音双档发事件。

    Amadeus 能量回退路径同思路（无 Silero VAD 时）：
    - 起始阈值高于结束阈值（默认 ``2.0×rms_threshold``），单帧噪声尖峰不触发；
    - 起始前要求累计有效语音达到 ``min_speech_ms``（默认 0 保持旧调用兼容，
      语音对话服务传 200ms），且低于起始阈值即重新累计；
    - 进入说话态后仍用较低的 ``rms_threshold`` 判续说/静音，形成迟滞。

    状态只有「是否在说话」+ 静音累计 + 起始候选累计；probable/definite 各发一次，
    人声恢复即重置（新的静音尾重新触发推测）。definite 后回到 idle，
    再出声是新一轮 speech_start。
    """

    START_RMS_RATIO = 2.0

    def __init__(self, *, rms_threshold: float = 300.0,
                 short_ms: int = 300, long_ms: int = 700,
                 start_rms_threshold: float | None = None,
                 min_speech_ms: int = 0):
        # 0/负阈值会让 rms >= 阈值 恒真、静音也锁死说话态：下界钳到 20
        self._threshold = max(20.0, float(rms_threshold))
        self._short_ms = max(0, int(short_ms))
        self._long_ms = max(0, int(long_ms))
        if self._long_ms < self._short_ms:
            self._long_ms = self._short_ms
        self._start_threshold = (
            max(self._threshold, float(start_rms_threshold))
            if start_rms_threshold is not None
            else max(self._threshold, self._threshold * self.START_RMS_RATIO)
        )
        self._min_speech_ms = max(0, int(min_speech_ms))
        self._speaking = False
        self._silence_ms = 0.0
        self._voiced_ms = 0.0
        self._probable_fired = False
        self._definite_fired = False

    def reset(self, *, speaking: bool = False) -> None:
        """清状态重新武装。speaking=True 预置「正在说话中」（打断后短插话
        如单字「停」触发后即静音，仍要走 probable/definite 端点，不被 idle 吞掉）。"""
        self._speaking = bool(speaking)
        self._silence_ms = 0.0
        self._voiced_ms = 0.0
        self._probable_fired = False
        self._definite_fired = False

    def force_end(self) -> bool:
        """强制结束当前说话态（超长语音看门狗用）；返回是否确实打断了说话态。"""
        if not self._speaking:
            return False
        self._speaking = False
        self._silence_ms = 0.0
        self._voiced_ms = 0.0
        self._probable_fired = False
        self._definite_fired = False
        return True

    def feed(self, pcm16: bytes) -> list[str]:
        events: list[str] = []
        rms = frame_rms(pcm16)
        if not self._speaking:
            # 起始门限 + 最短有效语音：单帧噪声尖峰（100ms）不足以开启一轮。
            if rms >= self._start_threshold:
                self._voiced_ms += len(pcm16) / BYTES_PER_MS
                if self._voiced_ms >= self._min_speech_ms:
                    self._speaking = True
                    self._voiced_ms = 0.0
                    self._silence_ms = 0.0
                    self._probable_fired = False
                    self._definite_fired = False
                    events.append(SPEECH_START)
            else:
                self._voiced_ms = 0.0
            return events
        if rms >= self._threshold:
            if self._silence_ms > 0:
                events.append(SPEECH_RESUME)
            self._silence_ms = 0.0
            self._probable_fired = False
            self._definite_fired = False
            return events
        self._silence_ms += len(pcm16) / BYTES_PER_MS
        if not self._probable_fired and self._silence_ms >= self._short_ms:
            self._probable_fired = True
            events.append(PROBABLE_END)
        if not self._definite_fired and self._silence_ms >= self._long_ms:
            self._definite_fired = True
            self._speaking = False
            self._voiced_ms = 0.0
            events.append(DEFINITE_END)
        return events