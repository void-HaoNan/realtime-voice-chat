# -*- coding: utf-8 -*-
"""ASR 低信息量/幻觉输出过滤（纯逻辑，stdlib）。

Amadeus 的 ``is_asr_prompt_leak`` 只挡 prompt 泄漏；Qwen3-ASR 在纯静音或低能量
噪声上会稳定幻觉出 ``嗯。`` / ``。``。这里作为第二道防线：短语音里只有标点或
单独/重复语气词的结果不进入 LLM 对话。
"""
from __future__ import annotations

import math
import unicodedata

#: 单独/重复出现时视为语气词（短语音里按低信息量噪声丢弃）
FILLER_CHARS = frozenset("嗯恩唔呃额啊哦噢喔哎唉嗨嘿哼呀嘛吧")

#: 16k/单声道/PCM16 下 100ms 帧字节数（与 mic.FRAME_BYTES 一致）
_FRAME_BYTES = 3200
FILLER_MAX_AUDIO_MS = 1200.0


def _is_punct_or_symbol(ch: str) -> bool:
    if ch.isspace():
        return True
    category = unicodedata.category(ch)
    return category[0] in ("P", "S", "Z", "C")


def speech_text_only(text: str) -> str:
    """去掉空白/标点/符号，只保留可朗读字符。"""
    return "".join(ch for ch in str(text or "") if not _is_punct_or_symbol(ch))


def peak_frame_rms(pcm16: bytes, *, frame_bytes: int = _FRAME_BYTES) -> float:
    """重采样前的 PCM16 单声道峰值帧 RMS（用于识别低能量噪声片段）。"""
    if not pcm16:
        return 0.0
    import array

    step = max(2, int(frame_bytes))
    peak = 0.0
    for start in range(0, len(pcm16), step):
        chunk = pcm16[start:start + step]
        usable = len(chunk) - (len(chunk) % 2)
        if usable <= 0:
            continue
        samples = array.array("h")
        samples.frombytes(chunk[:usable])
        if not samples:
            continue
        rms = math.sqrt(sum(s * s for s in samples) / len(samples))
        if rms > peak:
            peak = rms
    return peak


def is_low_information_transcript(text: str, *, audio_ms: float = 0.0,
                                  peak_rms: float | None = None) -> bool:
    """True = 该 ASR 结果应丢弃（纯标点，或低能量短语音里只有语气词）。

    长句里即使含“嗯”也不丢；整段归一化后全部是语气词时，只有能量低
    （``peak_rms < 300``）才判定为噪声/幻觉——用户清楚说出的短「嗯/好/停」
    必须保留。未提供能量信息（None）时保留旧的短语音保守回退。
    """
    normalized = speech_text_only(text)
    if not normalized:
        return True
    if all(ch in FILLER_CHARS for ch in normalized):
        if peak_rms is None:
            return audio_ms <= FILLER_MAX_AUDIO_MS
        return float(peak_rms) < 300.0
    return False
