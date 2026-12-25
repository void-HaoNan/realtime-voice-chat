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


def test_write_reset_serialized_no_winmm_deadlock():
    """回归：waveOutWrite（播放线程）与 waveOutReset（停服/打断）必须串行，
    并发会触发 winmm 内部死锁（关闭语音服务卡死的根因）。"""
    import threading
    from realtime_voice_chat.player import StreamPlayer

    class ConcurrentApi:
        def __init__(self):
            self.inside = 0
            self.overlap = 0
            self.lock = threading.Lock()
            self.calls = 0
        def _enter(self):
            with self.lock:
                self.inside += 1
                if self.inside > 1:
                    self.overlap += 1
                self.calls += 1
            time.sleep(0.001)  # 放大竞态窗口
            with self.lock:
                self.inside -= 1
        def open(self, **k): return 1
        def write(self, h, pcm): self._enter()
        def reset(self, h): self._enter()
        def close(self, h): self._enter()
        def pending_count(self, h): return 0
        def reap(self, h): return 0

    import time
    api = ConcurrentApi()
    p = StreamPlayer(api=api)
    p.open(32000)
    errors = []
    def writer():
        for _ in range(200):
            try: p.write(b"\x00\x01" * 160)
            except Exception as e: errors.append(e)
    def resetter():
        for _ in range(200):
            p.reset()
    threads = [threading.Thread(target=writer) for _ in range(3)] + \
              [threading.Thread(target=resetter) for _ in range(2)]
    for t in threads: t.start()
    for t in threads: t.join(10)
    assert not any(t.is_alive() for t in threads), "并发 write/reset 死锁卡死"
    assert api.overlap == 0, f"winmm 调用重叠 {api.overlap} 次（应串行）"
    assert not errors


def test_trim_leading_silence_odd_length_chunks_keep_alignment():
    rate = 32000
    silence = [0] * (rate // 5)
    tone = [8000] * (rate // 5)
    raw = _pcm(silence + tone)
    chunks = [raw[i:i + 3] for i in range(0, len(raw), 3)]
    out = b"".join(trim_leading_silence(chunks, rate))
    assert len(out) % 2 == 0
    s = array.array("h")
    s.frombytes(out)
    assert len(s) >= len(tone)
    assert max(s) == 8000
    assert s[-len(tone):] == array.array("h", tone), "奇数长度分块后 16bit 样本错位"


def test_trim_leading_silence_odd_chunks_voiced_passthrough():
    rate = 32000
    tone = [8000] * (rate // 5)
    raw = _pcm(tone)
    chunks = [raw[i:i + 5] for i in range(0, len(raw), 5)]
    out = b"".join(trim_leading_silence(chunks, rate))
    assert out == raw, "有声起点直通也必须逐字节保留"


def test_trim_leading_silence_drops_trailing_half_sample():
    """整条流总字节为奇数时尾部半个样本不输出（否则会污染下一句首样本相位）。"""
    rate = 32000
    tone = [8000] * (rate // 5)
    raw = _pcm(tone) + b"\x2a"  # 尾部多半个样本
    chunks = [raw[i:i + 7] for i in range(0, len(raw), 7)]
    out = b"".join(trim_leading_silence(chunks, rate))
    assert len(out) % 2 == 0
    assert out == raw[:-1]


class PauseApi(FakeApi):
    def __init__(self):
        super().__init__()
        self.position = 0

    def pause(self, handle):
        self.calls.append(("pause", handle))

    def restart(self, handle):
        self.calls.append(("restart", handle))

    def position_ms(self, handle, sample_rate=0):
        self.calls.append(("position_ms", handle, sample_rate))
        return self.position


def test_pause_restart_position_ms_contract():
    api = PauseApi()
    api.position = 1234
    p = StreamPlayer(api=api)
    p.open(32000)
    assert p.position_ms() == 1234
    assert api.calls[-1] == ("position_ms", 7, 32000)
    assert p.pause() is True
    assert p.is_paused is True
    assert p.pause() is False          # 已暂停不重复
    assert p.restart() is True
    assert p.is_paused is False
    assert p.restart() is False       # 未暂停不重复
    kinds = [c[0] for c in api.calls]
    assert kinds == ["open", "position_ms", "pause", "restart"]


def test_pause_restart_require_open_handle():
    api = PauseApi()
    p = StreamPlayer(api=api)
    assert p.pause() is False
    assert p.restart() is False
    assert p.position_ms() == 0
    assert p.is_paused is False
    assert api.calls == []


def test_reset_and_close_clear_paused_state():
    api = PauseApi()
    p = StreamPlayer(api=api)
    p.open(32000)
    p.pause()
    p.reset()
    assert p.is_paused is False
    p.pause()
    p.close()
    assert p.is_paused is False
    p.open(24000)
    assert p.is_paused is False


def test_player_degrades_when_api_lacks_pause_restart_position():
    api = FakeApi()  # 旧替身/旧后端：没有 pause/restart/position_ms
    p = StreamPlayer(api=api)
    p.open(32000)
    assert p.pause() is False
    assert p.is_paused is False
    assert p.restart() is False
    assert p.position_ms() == 0


def test_player_pause_failure_degrades_safely():
    class BadPauseApi(PauseApi):
        def pause(self, handle):
            raise RuntimeError("driver busy")
    api = BadPauseApi()
    p = StreamPlayer(api=api)
    p.open(32000)
    assert p.pause() is False
    assert p.is_paused is False


def test_position_ms_accepts_one_arg_api():
    class OneArgApi(FakeApi):
        def position_ms(self, handle):
            return 777
    p = StreamPlayer(api=OneArgApi())
    p.open(32000)
    assert p.position_ms() == 777
