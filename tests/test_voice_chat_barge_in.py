# -*- coding: utf-8 -*-
"""阶段 4 打断 barge-in：检测器状态机（纯逻辑）+ service 打断编排/门控（offscreen，无硬件网络）。

设计定稿 BLUEPRINT §3.8：播放期阈值抬高×factor + 连续 trigger_ms 才触发（附和不灭打断）；
播放结束尾 guard 防回声误触；打断编排 gen++ → chat.stop → player.reset → 清队列 → 重臂 ASR。
"""
import struct
import threading
import time

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from realtime_voice_chat.barge_in import BargeInDetector
from realtime_voice_chat.endpoint import (
    DEFINITE_END,
    PROBABLE_END,
    SPEECH_START,
    EndpointDetector,
)
from realtime_voice_chat.service import VoiceChatService
from realtime_voice_chat.tts import StreamFormat, TtsStream


def _voiced(ms: int, amp: int = 8000) -> bytes:
    return struct.pack("<" + "h" * (16 * ms), *([amp] * (16 * ms)))


VOICE = _voiced(100)          # 100ms RMS=8000（远超抬高阈 900）
ECHO = _voiced(100, amp=600)  # 100ms RMS=600（高于基础阈 300、低于抬高阈 900）
SILENCE = b"\x00\x00" * 1600


# ---- BargeInDetector：纯逻辑状态机 ----

def test_no_playback_never_fires():
    det = BargeInDetector()
    for _ in range(10):
        assert det.feed(VOICE, playback_active=False) is False
    assert det.guarding is False


def test_sustained_loud_fires_once_and_latches():
    det = BargeInDetector(trigger_ms=200)
    assert det.feed(VOICE, playback_active=True) is False  # 100ms：先暂停（候选 60ms）
    assert det.feed(VOICE, playback_active=True) is False  # 暂停后确认窗 100ms 不够
    assert det.feed(VOICE, playback_active=True) is True   # 连续 200ms 确认触发
    assert det.feed(VOICE, playback_active=True) is False  # 锁存不重复
    assert det.guarding is True


def test_backchannel_short_does_not_fire():
    det = BargeInDetector(trigger_ms=200)
    assert det.feed(VOICE, playback_active=True) is False  # 「嗯嗯」~100ms
    assert det.feed(SILENCE, playback_active=True) is False
    assert det.feed(VOICE, playback_active=True) is False  # 累计被静音清零
    assert det.feed(SILENCE, playback_active=True) is False


def test_echo_below_raised_threshold_does_not_fire():
    det = BargeInDetector(rms_threshold=300, playback_factor=3.0)
    for _ in range(10):  # 宠物自声回声：连续 1s 但低于抬高阈
        assert det.feed(ECHO, playback_active=True) is False


def test_silence_breaks_continuity():
    det = BargeInDetector(trigger_ms=200)
    assert det.feed(_voiced(150), playback_active=True) is False
    assert det.feed(b"\x00\x00" * 16 * 50, playback_active=True) is False
    assert det.feed(_voiced(150), playback_active=True) is False  # 150+150 不连续


def test_tail_guard_blocks_then_rearms():
    det = BargeInDetector(trigger_ms=200, tail_guard_ms=300)
    det.feed(VOICE, playback_active=True)
    det.feed(VOICE, playback_active=True)
    assert det.feed(VOICE, playback_active=True) is True
    # 播放结束：尾 guard 期内 loud 也不触发，且屏蔽常规输入路径
    assert det.feed(VOICE, playback_active=False) is False
    assert det.guarding is True
    for _ in range(3):  # 300ms 静音期满
        assert det.feed(SILENCE, playback_active=False) is False
    assert det.guarding is False
    # 重新武装：下一播放回合可再触发
    det.feed(VOICE, playback_active=True)
    det.feed(VOICE, playback_active=True)
    assert det.feed(VOICE, playback_active=True) is True


def test_reset_clears_latch_and_guard():
    det = BargeInDetector(trigger_ms=200)
    det.feed(VOICE, playback_active=True)
    det.feed(VOICE, playback_active=True)
    det.feed(VOICE, playback_active=True)
    det.reset()
    assert det.guarding is False
    assert det.feed(VOICE, playback_active=True) is False
    assert det.feed(VOICE, playback_active=True) is False
    assert det.feed(VOICE, playback_active=True) is True


def test_feed_event_pause_then_resume_then_real_speech_confirms():
    det = BargeInDetector(candidate_ms=60, confirm_ms=180)
    assert det.feed_event(VOICE, playback_active=True) == "pause"   # 100ms >= 60ms
    assert det.paused is True and det.guarding is True
    assert det.feed_event(VOICE, playback_active=True) == "none"    # 确认窗 100ms < 180ms
    assert det.feed_event(SILENCE, playback_active=True) == "resume"  # 假打断恢复
    assert det.paused is False and det.guarding is True
    # 后续真语音重新累计并确认
    assert det.feed_event(VOICE, playback_active=True) == "pause"
    assert det.feed_event(VOICE, playback_active=True) == "none"
    assert det.feed_event(VOICE, playback_active=True) == "confirm"
    assert det.feed(VOICE, playback_active=True) is False  # 锁存


def test_feed_event_sustained_emits_pause_confirm_once():
    det = BargeInDetector(candidate_ms=60, confirm_ms=180)
    events = [det.feed_event(VOICE, playback_active=True) for _ in range(4)]
    assert events == ["pause", "none", "confirm", "none"]


def test_feed_event_non_playback_frames_unaffected():
    det = BargeInDetector()
    assert det.feed_event(VOICE, playback_active=False) == "none"
    assert det.feed_event(SILENCE, playback_active=False) == "none"
    assert det.guarding is False


def test_feed_event_playback_end_while_paused_resets_without_resume():
    det = BargeInDetector(candidate_ms=60, confirm_ms=180, tail_guard_ms=300)
    assert det.feed_event(VOICE, playback_active=True) == "pause"
    assert det.feed_event(VOICE, playback_active=False) == "none"  # 自然结束，不 resume
    assert det.paused is False
    assert det.guarding is True  # 尾 guard 仍在
    assert det.feed_event(VOICE, playback_active=True) == "pause"  # 新回合可再暂停


def test_feed_event_reset_clears_paused_state():
    det = BargeInDetector(candidate_ms=60, confirm_ms=180)
    assert det.feed_event(VOICE, playback_active=True) == "pause"
    det.reset()
    assert det.paused is False and det.guarding is False
    assert det.feed_event(VOICE, playback_active=True) == "pause"


# ---- EndpointDetector.reset ----

def test_endpoint_reset_rearms_speech_start():
    det = EndpointDetector(short_ms=300, long_ms=700)
    det.feed(VOICE)
    det.feed(b"\x00\x00" * 16 * 300)  # probable 已发
    det.reset()
    assert det.feed(VOICE) == [SPEECH_START]


def test_endpoint_reset_speaking_seeds_short_interjection():
    det = EndpointDetector(short_ms=160, long_ms=450)
    det.reset(speaking=True)  # 打断后预置「用户正在说话」
    assert det.feed(VOICE) == []  # 不再发 speech_start
    assert det.feed(b"\x00\x00" * 16 * 160) == [PROBABLE_END]
    assert det.feed(b"\x00\x00" * 16 * 290) == [DEFINITE_END]


# ---- service 打断编排（offscreen + fake 边界）----

@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


class FakeChat(QObject):
    delta = Signal(str, str)
    finished = Signal(str, str)
    error = Signal(str, str)

    def __init__(self):
        super().__init__()
        self.sent = []
        self.stops = 0
        self._n = 0

    def send(self, messages, config, request_id=None):
        self._n += 1
        rid = f"rid{self._n}"
        self.sent.append((rid, messages))
        return rid

    def stop(self):
        self.stops += 1


class FakeTts:
    def __init__(self):
        self.asked = []

    def open_stream(self, text, plan=None):
        self.asked.append(text)
        return TtsStream(StreamFormat(32000), [b"\x00\x01" * 1600])


class RecPlayer:
    def __init__(self):
        self.writes = []
        self.opens = []
        self.resets = 0
        self.pauses = 0
        self.restarts = 0
        self.paused = False
        self.sample_rate = 0

    def open(self, rate, channels=1, bits=16):
        self.sample_rate = rate
        self.opens.append(rate)

    def write(self, pcm):
        self.writes.append(pcm)

    def reset(self):
        self.resets += 1
        self.paused = False

    def pause(self):
        self.pauses += 1
        self.paused = True

    def restart(self):
        self.restarts += 1
        self.paused = False

    @property
    def is_paused(self):
        return self.paused


def make_service():
    chat = FakeChat()
    tts = FakeTts()
    player = RecPlayer()
    svc = VoiceChatService(chat_service=chat, provider_config=object(),
                           tts=tts, player=player, asr_key="")
    return svc, chat, tts, player


def pump(app, ms=50):
    t0 = time.perf_counter()
    while (time.perf_counter() - t0) * 1000 < ms:
        app.processEvents()
        time.sleep(0.005)


def drain_sentences(svc):
    out = []
    while True:
        try:
            out.append(svc._sentences.get_nowait())
        except Exception:
            return out


def test_interrupt_orchestration_order_and_rearm(qapp):
    svc, chat, _, player = make_service()
    svc._on_final("你好")  # 起一轮（gen 前进、_llm_active）
    rid = chat.sent[0][0]
    chat.delta.emit(rid, "第一句。第二句。")
    pump(qapp)
    assert drain_sentences(svc)  # 有排队句
    svc._sentences.put((svc.generation, "排队句"))
    svc._playing.set()
    gen_before = svc.generation

    svc._interrupt_playback()

    assert chat.stops == 1                 # ② 断 LLM 流
    assert svc.generation > gen_before     # ① 令牌前进
    assert player.resets == 1              # ③ 截断 waveOut
    assert drain_sentences(svc) == []      # ④ 清队列
    assert svc._buffer == "" and svc._pending == ""
    assert svc._speculative is False
    assert svc._playing.is_set() is False
    assert svc._llm_active is False
    assert svc.state == "listening"        # ⑤ 重臂转听
    # 端点预置说话中：短插话的静音尾仍能走到端点
    assert svc._det.feed(b"\x00\x00" * 16 * 160) == [PROBABLE_END]


def test_pump_gates_endpoint_during_playback_and_barge_in(qapp):
    svc, chat, _, player = make_service()
    svc._playing.set()
    # 播放期宠物自声/用户声都不得走常规端点（不开 ASR、不触发投机）
    svc._mic._queue.put(VOICE)
    svc._pump()
    assert svc._det._speaking is False
    assert chat.sent == []
    assert player.pauses == 1          # 候选阈值先暂停，不打断
    assert player.resets == 0
    # 暂停后确认窗继续超阈（默认确认窗 200ms）→ 打断
    svc._mic._queue.put(VOICE)
    svc._pump()
    assert player.resets == 0
    svc._mic._queue.put(VOICE)
    svc._pump()
    assert chat.stops >= 1
    assert player.resets >= 1
    assert svc.state == "listening"
    assert svc._playing.is_set() is False


def test_backchannel_during_playback_pauses_then_resumes(qapp):
    svc, chat, _, player = make_service()
    svc._playing.set()
    svc._mic._queue.put(VOICE)    # 100ms 附和：先暂停
    svc._pump()
    assert player.pauses == 1
    assert player.paused is True
    svc._mic._queue.put(SILENCE)  # 能量回落：假打断恢复
    svc._pump()
    assert player.restarts == 1
    assert player.paused is False
    assert chat.stops == 0
    assert player.resets == 0
    assert svc._playing.is_set() is True


def test_barge_disabled_ignores_pause_and_resume(qapp):
    svc, chat, _, player = make_service()
    svc._barge_enabled = False
    svc._playing.set()
    svc._mic._queue.put(VOICE)
    svc._mic._queue.put(VOICE)
    svc._mic._queue.put(VOICE)
    svc._pump()
    assert player.pauses == 0
    assert player.restarts == 0
    assert player.resets == 0
    assert chat.stops == 0
    assert svc._playing.is_set() is True
    svc._mic._queue.put(SILENCE)
    svc._pump()
    assert player.restarts == 0


def test_backchannel_during_playback_no_interrupt(qapp):
    svc, chat, _, player = make_service()
    svc._playing.set()
    svc._mic._queue.put(VOICE)    # 100ms 附和
    svc._mic._queue.put(SILENCE)
    svc._mic._queue.put(SILENCE)
    svc._pump()
    assert chat.stops == 0
    assert player.resets == 0
    assert svc._playing.is_set() is True


def test_zombie_delta_after_interrupt_dropped(qapp):
    svc, chat, _, _ = make_service()
    svc._on_final("你好")
    rid = chat.sent[0][0]
    chat.delta.emit(rid, "僵尸句。")  # QueuedConnection 尚未投递
    svc._interrupt_playback()        # stop 后队列里残留信号
    pump(qapp)
    assert drain_sentences(svc) == []
    assert svc.state == "listening"


def test_finished_clears_llm_active(qapp):
    svc, chat, _, _ = make_service()
    svc._on_final("你好")
    assert svc._llm_active is True
    rid = chat.sent[0][0]
    chat.finished.emit(rid, "回复完毕。")
    pump(qapp)
    assert svc._llm_active is False


def test_playing_flag_lifecycle(qapp):
    svc, _, tts, player = make_service()
    svc._play_stop.clear()
    svc._llm_active = True  # LLM 仍在流式：句播完保持播放期
    svc._sentences.put((svc.generation, "第一句"))
    t = threading.Thread(target=svc._play_loop, daemon=True)
    t.start()
    t0 = time.perf_counter()
    while not player.writes and time.perf_counter() - t0 < 3.0:
        time.sleep(0.01)
    assert svc._playing.is_set() is True
    t0 = time.perf_counter()
    while tts.asked != ["第一句"] and time.perf_counter() - t0 < 3.0:
        time.sleep(0.01)
    time.sleep(0.1)
    assert svc._playing.is_set() is True  # LLM 未结束，后续句可能再来
    svc._llm_active = False               # LLM 结束且队空 → 播放期收尾
    t0 = time.perf_counter()
    while svc._playing.is_set() and time.perf_counter() - t0 < 3.0:
        time.sleep(0.01)
    assert svc._playing.is_set() is False
    svc._play_stop.set()
    svc._sentences.put(None)
    t.join(3.0)


class FakeAsr:
    def __init__(self):
        self.feeds = []
        self.stops = 0
        self._closed = False

    def feed(self, pcm):
        self.feeds.append(pcm)

    def is_closed(self):
        return self._closed

    def stop(self):
        self.stops += 1
        self._closed = True


def test_interrupt_rearm_is_async_not_blocking(qapp):
    svc, chat, _, player = make_service()
    gate = threading.Event()
    opened = threading.Event()

    def slow_open(force=False):
        opened.set()
        gate.wait(3.0)  # 建连阻塞不得卡打断编排
        svc._asr = FakeAsr()

    svc._open_asr = slow_open
    svc._playing.set()
    t0 = time.perf_counter()
    svc._interrupt_playback()
    elapsed = (time.perf_counter() - t0) * 1000
    assert elapsed < 100, f"打断编排应异步重臂，实测 {elapsed:.0f}ms"
    assert player.resets == 1
    assert svc.state == "listening"
    assert opened.wait(3.0)
    gate.set()


def test_rearm_feeds_preroll_then_live_frames_in_order(qapp):
    svc, chat, _, _ = make_service()
    fake = FakeAsr()
    ready = threading.Event()

    def open_asr(force=False):
        svc._asr = fake
        ready.set()

    svc._open_asr = open_asr
    # 预录环 4 帧，麦队列里还有最后 1 帧未泵出（与环尾重叠，须去重）
    f1, f2, f3, f4, f5 = (bytes([i]) * 3200 for i in range(1, 6))
    for f in (f1, f2, f3, f4):
        svc._mic._ring.append(f)
    svc._mic._queue.put(f4)
    svc._playing.set()
    svc._interrupt_playback()
    assert ready.wait(3.0)
    svc._mic._queue.put(f5)
    t0 = time.perf_counter()
    while fake.feeds != [f1, f2, f3, f4, f5] and time.perf_counter() - t0 < 3.0:
        svc._pump()
        qapp.processEvents()
        time.sleep(0.005)
    assert fake.feeds == [f1, f2, f3, f4, f5]  # 无丢帧无重复，顺序正确
    assert svc._asr_connecting is False


def test_rearm_discarded_when_user_silent(qapp):
    svc, chat, _, _ = make_service()
    fake = FakeAsr()
    ready = threading.Event()

    def open_asr(force=False):
        svc._asr = fake
        ready.set()

    svc._open_asr = open_asr
    svc._mic._ring.append(VOICE)
    svc._playing.set()
    svc._interrupt_playback()
    assert ready.wait(3.0)
    # 用户触发后即静音：端点走完 definite → 回 idle，重臂会话应丢弃（计费门控）
    svc._mic._queue.put(b"\x00\x00" * 16 * 500)
    t0 = time.perf_counter()
    while fake.stops == 0 and time.perf_counter() - t0 < 3.0:
        svc._pump()
        qapp.processEvents()
        time.sleep(0.005)
    assert fake.stops == 1
    assert fake.feeds == []
    assert svc._asr is None


def test_open_asr_skipped_while_connecting(qapp):
    svc, chat, _, _ = make_service()
    gate = threading.Event()

    def slow_open(force=False):
        gate.wait(3.0)

    svc._open_asr = slow_open
    svc._playing.set()
    svc._interrupt_playback()
    assert svc._asr_connecting is True
    svc._on_endpoint(SPEECH_START)  # 建连中不得重复建连
    assert svc._asr is None
    gate.set()


def test_interrupt_during_play_thread_silences_and_drops_rest(qapp):
    class SlowTts:
        """首句第二块扣在门上，保证打断落在播放中途（事件同步，不赌时序）。"""

        def __init__(self):
            self.asked = []
            self.gate = threading.Event()

        def open_stream(self, text, plan=None):
            self.asked.append(text)

            def chunks():
                yield b"\x00\x01" * 1600
                self.gate.wait(3.0)
                yield b"\x00\x01" * 1600

            return TtsStream(StreamFormat(32000), chunks())

    chat = FakeChat()
    tts = SlowTts()
    player = RecPlayer()
    svc = VoiceChatService(chat_service=chat, provider_config=object(),
                           tts=tts, player=player, asr_key="")
    svc._play_stop.clear()
    svc._llm_active = True
    svc._sentences.put((svc.generation, "第一句"))
    svc._sentences.put((svc.generation, "第二句"))
    t = threading.Thread(target=svc._play_loop, daemon=True)
    t.start()
    t0 = time.perf_counter()
    while not player.writes and time.perf_counter() - t0 < 3.0:
        time.sleep(0.01)
    assert player.writes
    svc._interrupt_playback()
    tts.gate.set()  # 放行被扣住的块：gen 已前进，应被丢弃
    t0 = time.perf_counter()
    while svc._playing.is_set() and time.perf_counter() - t0 < 3.0:
        time.sleep(0.01)
    time.sleep(0.1)
    assert tts.asked == ["第一句"]  # 第二句被 gen 作废，不再合成
    assert svc._playing.is_set() is False
    svc._play_stop.set()
    svc._sentences.put(None)
    t.join(3.0)
