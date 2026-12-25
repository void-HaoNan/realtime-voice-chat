# -*- coding: utf-8 -*-
"""VoiceChatService 编排逻辑：C1 时序/分句缓冲/generation/推测重发（offscreen，无硬件网络）。"""
import struct
import threading
import time

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

import realtime_voice_chat.service as service_module
from realtime_voice_chat.service import VoiceChatService
from realtime_voice_chat.tts import StreamFormat, TtsStream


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
        self.sample_rate = 0

    def open(self, rate, channels=1, bits=16):
        self.sample_rate = rate
        self.opens.append(rate)

    def write(self, pcm):
        self.writes.append(pcm)

    def reset(self):
        pass


def make_service(**kwargs):
    chat = FakeChat()
    tts = FakeTts()
    player = RecPlayer()
    svc = VoiceChatService(chat_service=chat, provider_config=object(),
                           tts=tts, player=player, asr_key="", **kwargs)
    return svc, chat, tts, player


def _voiced(amp: int = 8000, ms: int = 100) -> bytes:
    return struct.pack("<" + "h" * (16 * ms), *([amp] * (16 * ms)))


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


def test_final_sends_llm_with_system_and_user(qapp):
    svc, chat, _, _ = make_service()
    svc._on_final("你好")
    assert len(chat.sent) == 1
    rid, messages = chat.sent[0]
    assert messages[0]["role"] == "system"
    assert messages[-1]["role"] == "user"
    assert messages[-1]["content"].startswith("你好")
    assert "<time_context>" in messages[-1]["content"]
    assert svc._llm_rid == rid
    assert svc.state == "thinking"


def test_delta_splits_sentences_and_finished_flushes(qapp):
    svc, chat, _, _ = make_service()
    svc._on_final("开始")
    rid = chat.sent[0][0]
    chat.delta.emit(rid, "你好。今天天气")
    pump(qapp)
    assert drain_sentences(svc) == [(svc.generation, "你好。")]
    chat.delta.emit(rid, "不错。再见")
    pump(qapp)
    assert drain_sentences(svc) == [(svc.generation, "今天天气不错。")]
    chat.finished.emit(rid, "你好。今天天气不错。再见")
    pump(qapp)
    assert drain_sentences(svc) == [(svc.generation, "再见")]


def test_comma_clause_emits_early(qapp):
    svc, chat, _, _ = make_service()
    svc._on_final("开始")
    rid = chat.sent[0][0]
    chat.delta.emit(rid, "我觉得今天特别适合摸鱼，不过别学我")
    pump(qapp)
    assert drain_sentences(svc) == [(svc.generation, "我觉得今天特别适合摸鱼，")]
    assert svc._buffer == "不过别学我"


def test_first_fragment_short_threshold(qapp):
    svc, chat, _, _ = make_service()
    svc._on_final("开始")
    rid = chat.sent[0][0]
    chat.delta.emit(rid, "我觉得今天")  # 5 字无标点，首块阈值 6 → 不发射
    pump(qapp)
    assert drain_sentences(svc) == []
    chat.delta.emit(rid, "适合摸鱼，")  # 攒到 ≥6 字 → 发射首块
    pump(qapp)
    assert drain_sentences(svc) == [(svc.generation, "我觉得今天适合摸鱼，")]


def test_stale_rid_delta_ignored(qapp):
    svc, chat, _, _ = make_service()
    svc._on_final("开始")
    chat.delta.emit("other-rid", "不该进缓冲")
    pump(qapp)
    assert svc._buffer == ""
    assert drain_sentences(svc) == []


def test_speculative_send_then_final_differs_resends(qapp):
    svc, chat, _, _ = make_service()
    svc._latest_partial = "你好"
    svc._on_endpoint("probable_end")
    assert len(chat.sent) == 1
    svc._on_final("你好世界")
    assert chat.stops == 1
    assert len(chat.sent) == 2
    assert chat.sent[1][1][-1]["content"].startswith("你好世界")


def test_speculative_same_text_keeps_request(qapp):
    svc, chat, _, _ = make_service()
    svc._latest_partial = "你好世界"
    svc._on_endpoint("probable_end")
    svc._on_final("你好世界")
    assert len(chat.sent) == 1
    assert chat.stops == 0


def test_empty_final_no_send(qapp):
    svc, chat, _, _ = make_service()
    svc._on_final("   ")
    assert chat.sent == []


def test_speculative_holds_playback_until_confirm(qapp):
    svc, chat, tts, player = make_service()
    svc._play_stop.clear()
    svc._latest_partial = "你好"
    svc._on_endpoint("probable_end")
    assert svc._speculative is True
    rid = chat.sent[0][0]
    chat.delta.emit(rid, "你好呀。")
    pump(qapp)
    t = threading.Thread(target=svc._play_loop, daemon=True)
    t.start()
    time.sleep(0.3)
    # 投机首句在 gate 确认前已预取 TTS，但未写 player
    assert tts.asked == ["你好呀。"]
    assert player.writes == []
    svc._on_final("你好")  # 全等→放行
    t0 = time.perf_counter()
    while not player.writes and time.perf_counter() - t0 < 3.0:
        time.sleep(0.01)
    assert tts.asked == ["你好呀。"]
    assert player.writes
    svc._play_stop.set()
    svc._sentences.put(None)
    t.join(3.0)


def test_speculative_mismatch_cancels_resends(qapp):
    svc, chat, _, _ = make_service()
    svc._latest_partial = "你好"
    svc._on_endpoint("probable_end")
    gen1 = svc.generation
    svc._on_final("你好世界")  # 不等→取消重发
    assert chat.stops == 1
    assert len(chat.sent) == 2
    assert svc.generation > gen1
    assert svc._speculative is False


def test_playback_writes_and_generation_drops_stale(qapp):
    svc, _, tts, player = make_service()
    svc._play_stop.clear()
    gen = svc.generation
    svc._sentences.put((gen, "第一句"))
    t = threading.Thread(target=svc._play_loop, daemon=True)
    t.start()
    t0 = time.perf_counter()
    while not player.writes and time.perf_counter() - t0 < 3.0:
        time.sleep(0.01)
    assert player.writes, "播放线程应写出 PCM"
    assert tts.asked == ["第一句"]
    assert player.opens == [32000]
    # generation 前进后旧句子被丢弃
    svc._generation += 1
    svc._sentences.put((gen, "过期句"))
    svc._sentences.put((svc.generation, "新句"))
    t0 = time.perf_counter()
    while len(tts.asked) < 2 and time.perf_counter() - t0 < 3.0:
        time.sleep(0.01)
    assert tts.asked == ["第一句", "新句"]
    svc._play_stop.set()
    svc._sentences.put(None)
    t.join(3.0)
    assert not t.is_alive()


def test_playback_marks_each_sentence_stream_boundary(qapp):
    """每句 TTS 开始写入前都要通知播放器 ``begin_stream()``（句间残字节隔离）。

    回归：上一句总字节为奇数时残留的半样本若带进下一句，下一句整句字节相位错开
    一字节，音量 <100% 时缩放成噪声（2026-12-24 第二次爆音）。
    """
    svc, _, tts, _ = make_service()
    events: list[tuple[str, object]] = []

    class BoundaryPlayer(RecPlayer):
        def write(self, pcm):
            events.append(("write", len(pcm)))
            super().write(pcm)

        def begin_stream(self):
            events.append(("begin", None))

    player = BoundaryPlayer()
    svc._player = player
    svc._play_stop.clear()
    gen = svc.generation
    svc._sentences.put((gen, "第一句"))
    svc._sentences.put((gen, "第二句"))
    t = threading.Thread(target=svc._play_loop, daemon=True)
    t.start()
    t0 = time.perf_counter()
    while len(tts.asked) < 2 and time.perf_counter() - t0 < 3.0:
        time.sleep(0.01)
    time.sleep(0.2)
    svc._play_stop.set()
    svc._sentences.put(None)
    t.join(3.0)
    assert not t.is_alive()
    begins = [i for i, (kind, _) in enumerate(events) if kind == "begin"]
    writes = [i for i, (kind, _) in enumerate(events) if kind == "write"]
    assert len(begins) >= 2, events[:20]
    assert len(writes) >= 2
    assert begins[0] < writes[0], "第一句写入前就要标记流边界"
    assert any(writes[0] < index < writes[-1] for index in begins[1:]), (
        "第二句写入前必须再标记一次流边界")


def test_speech_start_connect_is_async_and_feeds_cached_frames_in_order(qapp, monkeypatch):
    created = []
    gate = threading.Event()
    started = threading.Event()

    class SlowAsr:
        def __init__(self, *, api_key, on_partial=None, on_final=None,
                     on_error=None, log=print):
            self.feeds = []
            self.closed = False
            created.append(self)

        def start(self, timeout=10.0):
            started.set()
            assert gate.wait(3.0)

        def feed(self, pcm):
            self.feeds.append(pcm)

        def stop(self):
            self.closed = True

        def is_closed(self):
            return self.closed

    monkeypatch.setattr(service_module, "DoubaoCloudAsr", SlowAsr)
    svc, _chat, _tts, _player = make_service()
    svc._asr_key = "key"
    svc._state = "listening"
    f1, f2, f3, f4, f5 = (_voiced(4000 + i) for i in range(1, 6))
    for f in (f1, f2, f3, f4):
        svc._mic._ring.append(f)
    # 新端点需累计 200ms 有效语音才 speech_start（2×100ms 帧），单帧不再开启一轮
    svc._mic._queue.put(f3)
    svc._mic._queue.put(f4)
    t0 = time.perf_counter()
    svc._pump()
    elapsed = (time.perf_counter() - t0) * 1000
    assert elapsed < 300, f"建连不得阻塞泵线程，实测 {elapsed:.0f}ms"
    assert started.wait(3.0)
    assert svc._asr_connecting is True
    svc._mic._queue.put(f5)
    svc._pump()
    gate.set()
    t0 = time.perf_counter()
    while svc._asr_connecting and time.perf_counter() - t0 < 3.0:
        svc._pump()
        time.sleep(0.005)
    assert svc._asr_connecting is False
    assert created and created[0].feeds == [f1, f2, f3, f4, f5]


def test_stale_asr_callbacks_ignored_after_new_session(qapp, monkeypatch):
    created = []

    class FakeAsr:
        def __init__(self, *, api_key, on_partial=None, on_final=None,
                     on_error=None, log=print):
            self.callbacks = (on_partial, on_final, on_error)
            self.closed = False
            self.feeds = []
            created.append(self)

        def start(self, timeout=10.0):
            pass

        def feed(self, pcm):
            self.feeds.append(pcm)

        def stop(self):
            self.closed = True

        def is_closed(self):
            return self.closed

    monkeypatch.setattr(service_module, "DoubaoCloudAsr", FakeAsr)
    svc, chat, _tts, _player = make_service()
    svc._asr_key = "key"
    svc._open_asr()
    old = created[-1]
    old.stop()
    svc._open_asr()
    new = created[-1]
    assert new is not old
    old.callbacks[0]("旧partial")
    old.callbacks[1]("旧final")
    old.callbacks[2]("旧error")
    svc._pump()
    assert svc._latest_partial == ""
    assert chat.sent == []
    assert svc.status()["last_error"] is None

    new.callbacks[0]("新partial")
    new.callbacks[1]("新final")
    svc._pump()
    assert svc._latest_partial == "新partial"
    assert len(chat.sent) == 1

    svc.stop()
    new.callbacks[1]("停止后的final")
    svc._pump()
    assert len(chat.sent) == 1


def test_barge_disabled_still_blocks_endpoint_and_asr(qapp):
    class FakeAsr:
        def __init__(self):
            self.feeds = []

        def feed(self, pcm):
            self.feeds.append(pcm)

        def is_closed(self):
            return False

        def stop(self):
            pass

    svc, _chat, _tts, _player = make_service(barge_in_enabled=False)
    asr = FakeAsr()
    svc._asr = asr
    svc._playing.set()
    svc._mic._queue.put(_voiced(8000))
    svc._mic._queue.put(_voiced(8000))
    svc._pump()
    assert svc._det._speaking is False
    assert asr.feeds == []
    assert svc._playing.is_set() is True  # 只关打断触发，不打断

    svc._playing.clear()
    svc._mic._queue.put(b"\x00\x00" * 1600)
    svc._pump()
    assert svc._barge.guarding is True
    assert asr.feeds == []
    svc._mic._queue.put(b"\x00\x00" * 1600)
    svc._mic._queue.put(b"\x00\x00" * 1600)
    svc._pump()
    assert svc._barge.guarding is False
    assert asr.feeds  # 尾 guard 过后常规 ASR 恢复


def test_speculative_error_clears_state_and_final_resends(qapp):
    svc, chat, _tts, _player = make_service()
    svc._latest_partial = "你好"
    svc._on_endpoint("probable_end")
    rid = chat.sent[0][0]
    assert svc._speculative is True
    svc._on_error(rid, "boom")
    assert svc._spec_text is None
    assert svc._speculative is False
    assert svc._turn_gate.is_set()
    assert svc.state == "listening"
    svc._on_final("你好")
    assert len(chat.sent) == 2
    assert chat.sent[-1][1][-1]["content"].startswith("你好")


def test_new_turn_resets_playing_flags(qapp):
    svc, _chat, _tts, _player = make_service()
    svc._playing.set()
    svc._playing_gen = 7
    svc._settle_pending = True
    svc._on_final("你好")
    assert svc._playing.is_set() is False
    assert svc._playing_gen == 0
    assert svc._settle_pending is False


def test_same_instance_stop_start_joins_play_thread_and_reopens_history(
        qapp, tmp_path):
    path = tmp_path / "voice-chat-context.json"
    svc, _chat, _tts, _player = make_service(history_path=path)
    svc._mic.start = lambda device_id=None: None
    svc.start()
    old_thread = svc._play_thread
    old_event = svc._play_stop
    assert old_thread is not None and old_thread.is_alive()
    closed = []
    orig_close = svc._history_writer.close

    def spy_close(timeout=5.0):
        closed.append(timeout)
        return orig_close(timeout=timeout)

    svc._history_writer.close = spy_close
    svc.stop()
    assert closed, "stop 必须关闭 history writer"
    assert old_event.is_set()
    assert not old_thread.is_alive()
    assert svc._history_writer_closed is True

    svc.start()
    try:
        assert svc._play_stop is not old_event
        assert not svc._play_stop.is_set()
        assert svc._play_thread is not old_thread
        assert svc._play_thread.is_alive()
        svc._turn_user_text = "重启后"
        svc._spoken_text = "还在。"
        svc._commit_turn()
        assert svc.flush_history(3.0) is True
        assert path.exists()
    finally:
        svc.stop()

# ---------------------------------------------------------------- 本地 ASR 后端
def _fake_local_asr_class(created):
    class FakeLocalAsr:
        def __init__(self, url="", *, language="zh", on_partial=None,
                     on_final=None, on_error=None, log=print, tag="语音对话"):
            self.url = url
            self.language = language
            self.callbacks = (on_partial, on_final, on_error)
            self.started = []
            self.feeds = []
            self.closed = False
            self.stops = 0
            created.append(self)

        def start(self, timeout=5.0):
            self.started.append(timeout)

        def feed(self, pcm):
            self.feeds.append(pcm)

        def stop(self):
            self.stops += 1
            self.closed = True

        def is_closed(self):
            return self.closed

    return FakeLocalAsr


def test_local_asr_backend_opens_without_key(qapp, monkeypatch):
    from realtime_voice_chat import asr as asr_mod

    created = []
    monkeypatch.setattr(
        asr_mod, "LocalWhisperAsr", _fake_local_asr_class(created), raising=False)
    svc, _chat, _tts, _player = make_service(
        asr_backend="whisper", asr_url="http://127.0.0.1:9001", asr_language="en")
    svc._open_asr()
    assert len(created) == 1
    asr = created[0]
    assert asr.url == "http://127.0.0.1:9001"
    assert asr.language == "en"
    assert asr.started == [15.0]
    assert svc._asr is asr


def test_qwen3_local_asr_backend_uses_longer_start_timeout(qapp, monkeypatch):
    from realtime_voice_chat import asr as asr_mod

    created = []
    monkeypatch.setattr(
        asr_mod, "LocalWhisperAsr", _fake_local_asr_class(created), raising=False)
    svc, _chat, _tts, _player = make_service(
        asr_backend="qwen3", asr_url="http://127.0.0.1:9002")
    svc._open_asr()
    assert len(created) == 1
    assert created[0].url == "http://127.0.0.1:9002"
    assert created[0].started == [120.0]
    assert svc._asr is created[0]


def test_qwen3_local_asr_defaults_to_8002_url(qapp, monkeypatch):
    from realtime_voice_chat import asr as asr_mod

    created = []
    monkeypatch.setattr(
        asr_mod, "LocalWhisperAsr", _fake_local_asr_class(created), raising=False)
    svc, _chat, _tts, _player = make_service(asr_backend="qwen3")
    svc._open_asr()
    assert len(created) == 1
    assert created[0].url == "http://127.0.0.1:8002"
    assert created[0].started == [120.0]


def test_whisper_local_asr_defaults_to_8001_url(qapp, monkeypatch):
    from realtime_voice_chat import asr as asr_mod

    created = []
    monkeypatch.setattr(
        asr_mod, "LocalWhisperAsr", _fake_local_asr_class(created), raising=False)
    svc, _chat, _tts, _player = make_service(asr_backend="whisper")
    svc._open_asr()
    assert len(created) == 1
    assert created[0].url == "http://127.0.0.1:8001"
    assert created[0].started == [15.0]


def test_local_asr_late_final_accepted_after_new_session(qapp, monkeypatch):
    from realtime_voice_chat import asr as asr_mod

    created = []
    monkeypatch.setattr(
        asr_mod, "LocalWhisperAsr", _fake_local_asr_class(created), raising=False)
    svc, chat, _tts, _player = make_service(asr_backend="whisper")
    svc._state = "listening"
    svc._open_asr()
    old = created[-1]
    svc._on_endpoint("definite_end")
    assert old.stops == 1
    assert svc._asr is None
    # 下一句先开口（新会话令牌推进），上一句的异步 final 仍应被接受
    svc._on_endpoint("speech_start")
    deadline = time.monotonic() + 3.0
    while len(created) < 2 and time.monotonic() < deadline:
        svc._pump()
        time.sleep(0.005)
    assert len(created) >= 2
    old.callbacks[1]("上一句")
    svc._pump()
    assert len(chat.sent) == 1
    assert chat.sent[0][1][-1]["content"].startswith("上一句")


def test_local_asr_start_failure_reports_clear_error(qapp, monkeypatch):
    from realtime_voice_chat import asr as asr_mod

    class BrokenLocalAsr:
        def __init__(self, *args, **kwargs):
            pass

        def start(self, timeout=5.0):
            raise RuntimeError("service unhealthy")

        def stop(self):
            pass

        def is_closed(self):
            return True

    monkeypatch.setattr(asr_mod, "LocalWhisperAsr", BrokenLocalAsr, raising=False)
    svc, _chat, _tts, _player = make_service(asr_backend="qwen3")
    errors = []
    svc.on_error = lambda source, msg: errors.append((source, msg))
    svc._open_asr()
    svc._pump()
    assert svc._asr is None
    assert errors and errors[0][0] == "asr"
    assert "本地语音识别服务不可用" in errors[0][1]


def test_noise_spike_and_single_loud_frame_do_not_start_turn(qapp):
    opened = []
    svc, chat, _tts, _player = make_service()
    svc._open_asr = lambda force=False: opened.append(force)
    svc._state = "listening"
    # 单帧噪声（350，低于起始门限 600）
    svc._mic._queue.put(_voiced(350))
    svc._pump()
    # 单帧很响（800）但不足 200ms，随后静音 → 也不得开启一轮
    svc._mic._queue.put(_voiced(800))
    svc._mic._queue.put(b"\x00\x00" * 1600)
    svc._pump()
    assert opened == []
    assert svc._asr is None
    assert chat.sent == []
    assert svc._det._speaking is False
    # 连续两帧有效语音（200ms）→ 才 speech_start 并尝试建连 ASR
    svc._mic._queue.put(_voiced(800))
    svc._mic._queue.put(_voiced(800))
    svc._pump()
    assert svc._det._speaking is True
    t0 = time.perf_counter()
    while not opened and time.perf_counter() - t0 < 3.0:
        svc._pump()
        time.sleep(0.005)
    assert opened, "两帧有效语音应开启一轮并拉起 ASR"
