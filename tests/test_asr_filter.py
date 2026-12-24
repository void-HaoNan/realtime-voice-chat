# -*- coding: utf-8 -*-
"""ASR 低信息量/幻觉输出过滤（纯逻辑核心层）。"""
from __future__ import annotations

import struct

import pytest

from realtime_voice_chat.asr_filter import (
    FILLER_MAX_AUDIO_MS,
    is_low_information_transcript,
    peak_frame_rms,
    speech_text_only,
)

pytestmark = pytest.mark.core


def _pcm(amp: int, ms: int = 100) -> bytes:
    return struct.pack("<" + "h" * (16 * ms), *([amp] * (16 * ms)))


def test_speech_text_only_strips_punctuation_and_space():
    assert speech_text_only(" 嗯。！\n") == "嗯"
    assert speech_text_only("  。、 ") == ""
    assert speech_text_only("你好，世界。") == "你好世界"


@pytest.mark.parametrize("text", ["嗯。", "嗯嗯。", "啊", "哦哦哦！"])
def test_short_filler_low_energy_is_dropped_but_clear_speech_is_kept(text):
    assert is_low_information_transcript(text, audio_ms=600.0, peak_rms=100.0) is True
    assert is_low_information_transcript(text, audio_ms=600.0, peak_rms=1200.0) is False


@pytest.mark.parametrize("text", ["。", "……", "   "])
def test_punctuation_only_is_dropped_regardless_of_energy(text):
    assert is_low_information_transcript(text, audio_ms=600.0, peak_rms=800.0) is True
    assert is_low_information_transcript(text, audio_ms=600.0, peak_rms=0.0) is True


def test_sentence_containing_filler_is_kept():
    assert is_low_information_transcript("嗯，我觉得可以。", audio_ms=600.0) is False


def test_long_audio_filler_with_real_energy_is_kept():
    assert is_low_information_transcript(
        "嗯。", audio_ms=FILLER_MAX_AUDIO_MS + 1, peak_rms=800.0) is False
    assert is_low_information_transcript(
        "嗯。", audio_ms=FILLER_MAX_AUDIO_MS + 1, peak_rms=100.0) is True


def test_peak_frame_rms():
    assert peak_frame_rms(b"") == 0.0
    assert peak_frame_rms(_pcm(0, 100)) == 0.0
    assert peak_frame_rms(_pcm(1000, 100)) == 1000.0
    assert peak_frame_rms(_pcm(100, 100) + _pcm(800, 100)) == 800.0
