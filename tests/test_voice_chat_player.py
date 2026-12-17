# -*- coding: utf-8 -*-
"""waveOut 流式播放器：mock WinmmApi 边界，验证调用契约与状态。"""
import array
import struct

import pytest

from realtime_voice_chat.player import PlayerError, StreamPlayer, trim_leading_silence


def _pcm(samples):
    return struct.pack("<" + "h" * len(samples), *samples)


def test_trim_leading_silence():
    rate = 32000
    silence = [0] * (rate // 5)  # 0.2s
    tone = [8000] * (rate // 5)  # 0.2s
    out = b"".join(trim_leading_silence([_pcm(silence + tone)], rate))
    s = array.array("h")
    s.frombytes(out)
    assert len(s) < len(silence + tone)  # 剪掉了大部分静音
    assert len(s) >= len(tone)  # 有声内容全在
    assert max(s) == 8000


def test_trim_all_silence_empty():
    rate = 32000
    out = b"".join(trim_leading_silence([_pcm([0] * rate)], rate))
    assert out == b""


def test_trim_voiced_from_start_passthrough():
    rate = 32000
    tone = [8000] * (rate // 5)
    out = b"".join(trim_leading_silence([_pcm(tone)], rate))
    s = array.array("h")
    s.frombytes(out)
    assert len(s) == len(tone)  # preroll 从 0 起，全保留


class FakeApi:
    def __init__(self):
        self.calls = []
        self.pending = 0
        self.next_handle = 7

    def open(self, channels, sample_rate, bits=16):
        self.calls.append(("open", channels, sample_rate, bits))
        return self.next_handle

    def write(self, handle, pcm):
        self.calls.append(("write", handle, pcm))

    def reset(self, handle):
        self.calls.append(("reset", handle))

    def close(self, handle):
        self.calls.append(("close", handle))

    def pending_count(self, handle):
        return self.pending


def test_open_write_reset_close_order():
    api = FakeApi()
    p = StreamPlayer(api=api)
    p.open(32000)
    p.write(b"\x01\x02" * 10)
    p.reset()
    p.close()
    kinds = [c[0] for c in api.calls]
    assert kinds == ["open", "write", "reset", "reset", "close"]
    assert api.calls[0] == ("open", 1, 32000, 16)
    assert p.sample_rate == 0


def test_write_before_open_raises():
    p = StreamPlayer(api=FakeApi())
    with pytest.raises(PlayerError):
        p.write(b"\x00\x00")


def test_empty_write_is_noop():
    api = FakeApi()
    p = StreamPlayer(api=api)
    p.open(24000)
    p.write(b"")
    assert [c[0] for c in api.calls] == ["open"]


def test_busy_reflects_pending():
    api = FakeApi()
    p = StreamPlayer(api=api)
    assert p.busy() is False
    p.open(32000)
    api.pending = 2
    assert p.busy() is True
    api.pending = 0
    assert p.busy() is False


def test_reopen_closes_previous():
    api = FakeApi()
    p = StreamPlayer(api=api)
    p.open(32000)
    p.open(24000)
    kinds = [c[0] for c in api.calls]
    assert kinds == ["open", "reset", "close", "open"]
    assert p.sample_rate == 24000


def test_close_without_open_safe():
    p = StreamPlayer(api=FakeApi())
    p.close()
    p.reset()


def test_open_failure_raises_player_error():
    class BadApi(FakeApi):
        def open(self, **kw):
            raise OSError("device busy")
    p = StreamPlayer(api=BadApi())
    with pytest.raises(PlayerError):
        p.open(32000)

# 纯逻辑核心层（无 Qt）：快门禁 pytest -m core（2026-12-18 分层）
pytestmark = pytest.mark.core
