import pytest
# -*- coding: utf-8 -*-
"""能量端点状态机：纯逻辑测试（无硬件/Qt/网络）。

帧约定：PCM16 单声道 16k，每毫秒 32 字节；feed 接受任意长度片段，
静音时长按字节数累计，不假设固定 100ms 帧。
"""
import struct

from realtime_voice_chat.endpoint import (
    DEFINITE_END,
    PROBABLE_END,
    SPEECH_RESUME,
    SPEECH_START,
    EndpointDetector,
    frame_rms,
)

VOICE = struct.pack("<" + "h" * 1600, *([8000] * 1600))  # 100ms 恒幅，RMS=8000
SILENCE = b"\x00\x00" * 1600


def _ms(n: int) -> bytes:
    return b"\x00\x00" * (16 * n)


def test_frame_rms_known_amplitude():
    assert frame_rms(VOICE) == 8000.0
    assert frame_rms(SILENCE) == 0.0
    assert frame_rms(b"") == 0.0


def test_silence_only_emits_nothing():
    det = EndpointDetector()
    for _ in range(20):
        assert det.feed(SILENCE) == []


def test_speech_start_probable_then_definite():
    det = EndpointDetector(short_ms=300, long_ms=700)
    assert det.feed(VOICE) == [SPEECH_START]
    assert det.feed(VOICE) == []
    assert det.feed(_ms(200)) == []
    assert det.feed(_ms(100)) == [PROBABLE_END]
    assert det.feed(_ms(300)) == []
    assert det.feed(_ms(100)) == [DEFINITE_END]
    assert det.feed(_ms(500)) == []


def test_resume_invalidates_probable_and_rearms():
    det = EndpointDetector(short_ms=300, long_ms=700)
    det.feed(VOICE)
    assert det.feed(_ms(300)) == [PROBABLE_END]
    assert det.feed(VOICE) == [SPEECH_RESUME]
    assert det.feed(_ms(200)) == []
    assert det.feed(_ms(100)) == [PROBABLE_END]
    assert det.feed(_ms(400)) == [DEFINITE_END]


def test_below_threshold_is_silence():
    det = EndpointDetector(rms_threshold=300)
    quiet = struct.pack("<" + "h" * 1600, *([100] * 1600))
    assert det.feed(quiet) == []
    assert det.feed(_ms(700)) == []


def test_custom_threshold():
    det = EndpointDetector(rms_threshold=10000)
    assert det.feed(VOICE) == []
    loud = struct.pack("<" + "h" * 1600, *([20000] * 1600))
    assert det.feed(loud) == [SPEECH_START]


def test_partial_frames_accumulate_by_bytes():
    det = EndpointDetector(short_ms=300, long_ms=700)
    det.feed(VOICE)
    events = []
    for _ in range(6):
        events.extend(det.feed(_ms(50)))
    assert events == [PROBABLE_END]
    events = []
    for _ in range(8):
        events.extend(det.feed(_ms(50)))
    assert events == [DEFINITE_END]


def test_new_utterance_after_definite():
    det = EndpointDetector(short_ms=300, long_ms=700)
    det.feed(VOICE)
    det.feed(_ms(700))
    assert det.feed(VOICE) == [SPEECH_START]
    assert det.feed(_ms(300)) == [PROBABLE_END]

# 纯逻辑核心层（无 Qt）：快门禁 pytest -m core（2026-12-18 分层）
pytestmark = pytest.mark.core


# ---- 迟滞起始门限 + 最短语音（Amadeus 能量回退同思路）----

def test_single_noise_frame_below_start_threshold_is_ignored():
    det = EndpointDetector(rms_threshold=300, min_speech_ms=200)
    noise = struct.pack("<" + "h" * 1600, *([350] * 1600))  # 100ms，高于结束但低于起始 600
    assert det.feed(noise) == []
    assert det.feed(_ms(600)) == []
    assert det._speaking is False


def test_min_speech_requires_two_voiced_frames_before_speech_start():
    det = EndpointDetector(rms_threshold=300, min_speech_ms=200)
    assert det.feed(VOICE) == []  # 100ms < 200ms
    assert det.feed(VOICE) == [SPEECH_START]


def test_hysteresis_keeps_speaking_between_start_and_end_threshold():
    det = EndpointDetector(rms_threshold=300, short_ms=160, long_ms=450,
                           min_speech_ms=200)
    assert det.feed(VOICE) == []
    assert det.feed(VOICE) == [SPEECH_START]
    mid = struct.pack("<" + "h" * 1600, *([400] * 1600))
    assert det.feed(mid) == []  # 400 >= 结束阈值 300：仍算续说
    assert det.feed(_ms(200)) == [PROBABLE_END]
    assert det.feed(mid) == [SPEECH_RESUME]
