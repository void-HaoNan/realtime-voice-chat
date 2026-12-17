# -*- coding: utf-8 -*-
"""麦克风采集（ctypes waveIn）：纯逻辑/结构体/失败路径测试。

硬件采集路径（open→callback→frames）不在 CI 跑（无确定性麦克风），
由 headless 脚本 + 用户亲测覆盖（阶段 2 验收门）。
"""
import ctypes

import pytest

from realtime_voice_chat.mic import (
    FRAME_BYTES,
    FRAME_MS,
    MicSource,
    MicUnavailable,
    PreRollRing,
    WAVEFORMATEX,
    WAVEHDR,
    WAVEINCAPSW,
    pcm_format,
)


def test_frame_constants():
    assert FRAME_MS == 100
    assert FRAME_BYTES == 3200  # 16k × mono × 16bit × 100ms


def test_waveformatex_layout():
    fmt = pcm_format()
    assert ctypes.sizeof(WAVEFORMATEX) == 18
    assert fmt.wFormatTag == 1  # WAVE_FORMAT_PCM
    assert fmt.nChannels == 1
    assert fmt.nSamplesPerSec == 16000
    assert fmt.nAvgBytesPerSec == 32000
    assert fmt.nBlockAlign == 2
    assert fmt.wBitsPerSample == 16
    assert fmt.cbSize == 0


def test_wavehdr_pointer_width():
    expected = 48 if ctypes.sizeof(ctypes.c_void_p) == 8 else 32
    assert ctypes.sizeof(WAVEHDR) == expected


def test_waveincapsw_layout():
    # wMid/wPid(2+2) + vDriverVersion(4) + szPname(32 wchar=64) + dwFormats(4) + wChannels/wReserved1(2+2)
    assert ctypes.sizeof(WAVEINCAPSW) == 80


def test_preroll_ring_keeps_last_400ms():
    ring = PreRollRing(capacity_frames=4)
    frames = [bytes([i]) * FRAME_BYTES for i in range(6)]
    for f in frames:
        ring.append(f)
    assert ring.snapshot() == b"".join(frames[-4:])


def test_preroll_ring_partial():
    ring = PreRollRing(capacity_frames=4)
    ring.append(b"x" * FRAME_BYTES)
    assert ring.snapshot() == b"x" * FRAME_BYTES
    assert PreRollRing(capacity_frames=4).snapshot() == b""


def test_invalid_device_raises_mic_unavailable():
    mic = MicSource()
    with pytest.raises(MicUnavailable):
        mic.start(device_id=9999)


def test_devices_returns_list():
    assert isinstance(MicSource.devices(), list)


def test_stop_without_start_is_safe():
    mic = MicSource()
    mic.stop()  # 不抛

# 纯逻辑核心层（无 Qt）：快门禁 pytest -m core（2026-12-18 分层）
pytestmark = pytest.mark.core
