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


def test_preroll_ring_clear():
    ring = PreRollRing(capacity_frames=4)
    ring.append(b"x" * FRAME_BYTES)
    ring.clear()
    assert ring.snapshot() == b""


class _FakeWinmm:
    def __init__(self):
        self.calls = []
        self.on_unprepare = None

    def waveInStop(self, handle):
        self.calls.append(("stop", handle.value))

    def waveInReset(self, handle):
        self.calls.append(("reset", handle.value))

    def waveInUnprepareHeader(self, handle, header, size):
        self.calls.append(("unprepare", handle.value))
        if self.on_unprepare is not None:
            self.on_unprepare()

    def waveInClose(self, handle):
        self.calls.append(("close", handle.value))

    def waveInAddBuffer(self, handle, header, size):
        self.calls.append(("add", handle.value))


def _make_header(payload=b"\x01\x02" * FRAME_BYTES):
    buf = ctypes.create_string_buffer(payload, len(payload))
    hdr = WAVEHDR()
    hdr.lpData = ctypes.cast(buf, ctypes.c_void_p)
    hdr.dwBufferLength = len(payload)
    hdr.dwBytesRecorded = len(payload)
    return buf, hdr


def _wire_started_mic(mic, winmm, hdr, buf):
    mic._started = True
    mic._winmm = winmm
    mic._handle = ctypes.c_void_p(99)
    mic._headers = [hdr]
    mic._buffers = [buf]


def test_stop_clears_queue_and_preroll():
    mic = MicSource()
    fake = _FakeWinmm()
    buf, hdr = _make_header(b"abcd")
    _wire_started_mic(mic, fake, hdr, buf)
    mic._on_wave_in(None, 0x3C0, None, ctypes.addressof(hdr), None)
    assert mic.preroll() == b"abcd"
    mic.stop()
    assert mic.preroll() == b""
    assert list(mic.frames(timeout=0.01)) == []
    assert ("close", 99) in fake.calls
    assert ("unprepare", 99) in fake.calls


def test_callback_after_stop_is_ignored_without_touching_header():
    mic = MicSource()
    fake = _FakeWinmm()
    buf, hdr = _make_header(b"abcd")
    _wire_started_mic(mic, fake, hdr, buf)
    mic.stop()
    fake.calls.clear()
    mic._on_wave_in(None, 0x3C0, None, 0, None)
    assert fake.calls == []
    assert list(mic.frames(timeout=0.01)) == []
    assert mic._queue.empty()
    assert mic.preroll() == b""


def test_stop_waits_for_inflight_callback_before_unprepare():
    import threading

    mic = MicSource()
    fake = _FakeWinmm()
    buf, hdr = _make_header(b"abcd")
    _wire_started_mic(mic, fake, hdr, buf)
    entered = threading.Event()
    release = threading.Event()
    order = []

    class BlockingRing:
        def append(self, frame):
            entered.set()
            assert release.wait(5.0)
            order.append("callback_done")

        def snapshot(self):
            return b""

        def clear(self):
            pass

    mic._ring = BlockingRing()
    callback = threading.Thread(
        target=mic._on_wave_in,
        args=(None, 0x3C0, None, ctypes.addressof(hdr), None),
    )
    callback.start()
    assert entered.wait(3.0)
    unprepare_seen = threading.Event()
    fake.on_unprepare = lambda: (order.append("unprepare"), unprepare_seen.set())
    stopper = threading.Thread(target=mic.stop)
    stopper.start()
    assert not unprepare_seen.wait(0.2), "回调在途时不得提前 unprepare/关闭句柄"
    release.set()
    callback.join(3.0)
    stopper.join(3.0)
    assert not callback.is_alive() and not stopper.is_alive()
    assert order == ["callback_done", "unprepare"]
    assert ("close", 99) in fake.calls


def test_restart_does_not_reuse_stale_audio():
    mic = MicSource()
    mic._queue.put(b"old")
    mic._ring.append(b"old")
    mic.stop()
    assert mic.preroll() == b""
    assert list(mic.frames(timeout=0.01)) == []

# 纯逻辑核心层（无 Qt）：快门禁 pytest -m core（2026-12-18 分层）
pytestmark = pytest.mark.core
