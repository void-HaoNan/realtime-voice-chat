# -*- coding: utf-8 -*-
"""投机 TTS 首句预取：gate 确认前开流并预取首块、作废清理、缓存命中/非投机不误开（纯核心层）。"""
from __future__ import annotations

import threading
import time

import pytest

from realtime_voice_chat.service import VoiceChatService
from realtime_voice_chat.trace import read_trace
from realtime_voice_chat.tts import StreamFormat

pytestmark = pytest.mark.core


class _Signal:
    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args):
        for slot in list(self._slots):
            slot(*args)


class FakeChat:
    def __init__(self):
        self.delta = _Signal()
        self.finished = _Signal()
        self.error = _Signal()
        self.sent = []
        self.stops = 0

    def send(self, messages, config):
        rid = f"rid{len(self.sent) + 1}"
        self.sent.append((rid, messages))
        return rid

    def stop(self):
        self.stops += 1


class TrackedStream:
    def __init__(self, chunks):
        self.format = StreamFormat(32000)
        self._chunks = chunks
        self.closed = threading.Event()

    def __iter__(self):
        return iter(self._chunks)

    def close(self):
        self.closed.set()


class FakeTts:
    def __init__(self):
        self.asked = []
        self.streams = []
        self.opened = threading.Event()

    def open_stream(self, text, plan=None):
        self.asked.append(text)
        stream = TrackedStream([b"\x00\x01" * 1600])
        self.streams.append(stream)
        self.opened.set()
        return stream


class FakePlayer:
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


def _make_service(**kwargs):
    chat = FakeChat()
    tts = FakeTts()
    player = FakePlayer()
    svc = VoiceChatService(
        chat_service=chat, provider_config=object(), tts=tts, player=player,
        asr_key="", log=lambda *_args, **_kw: None, **kwargs)
    return svc, chat, tts, player


def _wait_until(predicate, timeout=3.0):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def _has_event(path, name):
    return any(r.get("event") == name for r in read_trace(path))


def _start_play(svc):
    svc._play_stop.clear()
    thread = threading.Thread(target=svc._play_loop, daemon=True)
    thread.start()
    return thread


def _stop_play(svc, thread):
    svc._play_stop.set()
    svc._sentences.put(None)
    thread.join(3.0)
    assert not thread.is_alive()


def test_speculative_first_sentence_prefetches_tts_before_gate(tmp_path):
    trace_file = tmp_path / "trace.jsonl"
    svc, chat, tts, player = _make_service(trace_path=trace_file)
    thread = _start_play(svc)
    try:
        svc._latest_partial = "你好"
        svc._on_endpoint("probable_end")
        assert svc._speculative is True
        rid = chat.sent[0][0]
        chat.delta.emit(rid, "你好呀。")
        assert _wait_until(lambda: tts.opened.is_set())
        assert _wait_until(lambda: _has_event(trace_file, "tts_first_pcm"))
        # gate 未确认：TTS 已开流并预取首块，player 尚未写入
        assert tts.asked == ["你好呀。"]
        assert len(tts.streams) == 1
        assert svc._turn_gate.is_set() is False
        assert player.writes == []
        assert svc._first_sentence_cache == {}

        svc._on_final("你好")
        assert _wait_until(lambda: bool(player.writes))
        assert tts.asked == ["你好呀。"]
        assert len(tts.streams) == 1  # 确认后复用同一 stream，只开一次

        chat.finished.emit(rid, "你好呀。")
        assert _wait_until(
            lambda: (_pump_and_check(svc, trace_file, "turn_done")))

        records = read_trace(trace_file)
        events = [r["event"] for r in records]
        assert events.index("tts_request") < events.index("asr_final")
        assert events.index("tts_first_pcm") < events.index("asr_final")
        assert events.index("tts_first_pcm") < events.index("first_audio_written")
        done = next(r for r in records if r["event"] == "turn_done")
        assert done["speculative_hit"] is True
    finally:
        _stop_play(svc, thread)


def _pump_and_check(svc, trace_file, event):
    svc._pump()
    return _has_event(trace_file, event)


def test_speculative_prefetch_invalidated_closes_stream_without_playback(tmp_path):
    trace_file = tmp_path / "trace.jsonl"
    svc, chat, tts, player = _make_service(trace_path=trace_file)
    thread = _start_play(svc)
    try:
        svc._latest_partial = "你好"
        svc._on_endpoint("probable_end")
        rid = chat.sent[0][0]
        chat.delta.emit(rid, "你好呀。")
        assert _wait_until(lambda: tts.opened.is_set())
        assert _wait_until(lambda: _has_event(trace_file, "tts_first_pcm"))
        stream = tts.streams[0]

        svc._on_endpoint("speech_resume")  # 作废：gen 前进 + gate set
        assert _wait_until(lambda: stream.closed.is_set())
        assert player.writes == []
        assert svc._first_sentence_cache == {}
        assert svc.status()["last_error"] is None
        assert svc._last_play_gen is None

        # 作废后新的正常一轮照常播放
        svc._on_final("新问题")
        new_rid = chat.sent[-1][0]
        chat.delta.emit(new_rid, "好的。")
        assert _wait_until(lambda: bool(player.writes))
        assert tts.asked == ["你好呀。", "好的。"]
        assert svc._last_play_gen == svc.generation
    finally:
        _stop_play(svc, thread)


def test_speculative_mismatch_discards_prefetch_and_resends(tmp_path):
    trace_file = tmp_path / "trace.jsonl"
    svc, chat, tts, player = _make_service(trace_path=trace_file)
    thread = _start_play(svc)
    try:
        svc._latest_partial = "你好"
        svc._on_endpoint("probable_end")
        rid = chat.sent[0][0]
        chat.delta.emit(rid, "你好呀。")
        assert _wait_until(lambda: tts.opened.is_set())
        assert _wait_until(lambda: _has_event(trace_file, "tts_first_pcm"))
        stream = tts.streams[0]

        svc._on_final("你好世界")  # 终句不一致：取消重发、gen 前进
        assert len(chat.sent) == 2
        assert _wait_until(lambda: stream.closed.is_set())
        assert player.writes == []
        assert svc._first_sentence_cache == {}
        assert svc.status()["last_error"] is None
    finally:
        _stop_play(svc, thread)


def test_speculative_prefetch_stop_closes_stream(tmp_path):
    trace_file = tmp_path / "trace.jsonl"
    svc, chat, tts, player = _make_service(trace_path=trace_file)
    thread = _start_play(svc)
    try:
        svc._latest_partial = "你好"
        svc._on_endpoint("probable_end")
        rid = chat.sent[0][0]
        chat.delta.emit(rid, "你好呀。")
        assert _wait_until(lambda: tts.opened.is_set())
        assert _wait_until(lambda: _has_event(trace_file, "tts_first_pcm"))
        stream = tts.streams[0]

        svc._play_stop.set()
        svc._sentences.put(None)
        assert _wait_until(lambda: stream.closed.is_set())
        assert player.writes == []
        assert svc._first_sentence_cache == {}
        assert svc.status()["last_error"] is None
    finally:
        if thread.is_alive():
            svc._play_stop.set()
            svc._sentences.put(None)
            thread.join(3.0)


def test_non_speculative_turn_opens_tts_once(tmp_path):
    trace_file = tmp_path / "trace.jsonl"
    svc, chat, tts, player = _make_service(trace_path=trace_file)
    thread = _start_play(svc)
    try:
        svc._on_final("你好")
        rid = chat.sent[0][0]
        chat.delta.emit(rid, "你好呀。")
        assert _wait_until(lambda: bool(player.writes))
        assert tts.asked == ["你好呀。"]
        assert len(tts.streams) == 1
        assert svc._speculative is False
    finally:
        _stop_play(svc, thread)


def test_speculative_cache_hit_skips_tts_and_plays_after_gate(tmp_path):
    trace_file = tmp_path / "trace.jsonl"
    svc, chat, tts, player = _make_service(trace_path=trace_file)
    cached_chunk = b"\x00\x01" * 1600
    svc._first_sentence_cache_store("你好呀。", 32000, [cached_chunk])
    thread = _start_play(svc)
    try:
        svc._latest_partial = "你好"
        svc._on_endpoint("probable_end")
        rid = chat.sent[0][0]
        chat.delta.emit(rid, "你好呀。")
        assert _wait_until(lambda: svc._play_inflight)
        assert svc._turn_gate.is_set() is False
        assert tts.asked == []
        assert tts.streams == []
        assert player.writes == []

        svc._on_final("你好")
        assert _wait_until(lambda: bool(player.writes))
        assert tts.asked == []  # 缓存命中：全程不发起 TTS
        assert tts.streams == []
        assert b"".join(player.writes) == cached_chunk
        assert not _has_event(trace_file, "tts_request")
    finally:
        _stop_play(svc, thread)


class FailingTts:
    def __init__(self):
        self.asked = []
        self.attempted = threading.Event()

    def open_stream(self, text, plan=None):
        self.asked.append(text)
        self.attempted.set()
        raise RuntimeError("TTS 服务不可用")


def _make_service_with_tts(tts, **kwargs):
    chat = FakeChat()
    player = FakePlayer()
    svc = VoiceChatService(
        chat_service=chat, provider_config=object(), tts=tts, player=player,
        asr_key="", log=lambda *_args, **_kw: None, **kwargs)
    return svc, chat, player


def test_speculative_prefetch_failure_reported_after_confirm(tmp_path):
    trace_file = tmp_path / "trace.jsonl"
    tts = FailingTts()
    svc, chat, player = _make_service_with_tts(tts, trace_path=trace_file)
    errors = []
    svc.on_error = lambda source, message: errors.append((source, message))
    thread = _start_play(svc)
    try:
        svc._latest_partial = "你好"
        svc._on_endpoint("probable_end")
        rid = chat.sent[0][0]
        chat.delta.emit(rid, "你好呀。")
        assert tts.attempted.wait(2.0)
        assert player.writes == []
        # 尚未确认：失败被暂扣，不得误报
        assert svc._pump() is None
        assert errors == []

        svc._on_final("你好")  # 同文本确认 -> 预取失败属于真实错误
        assert _wait_until(lambda: not svc._play_inflight)
        svc._pump()
        assert errors == [("tts", "TTS 服务不可用")]
        assert player.writes == []
        assert svc._first_sentence_cache == {}
    finally:
        _stop_play(svc, thread)


def test_speculative_prefetch_failure_silent_when_invalidated(tmp_path):
    trace_file = tmp_path / "trace.jsonl"
    tts = FailingTts()
    svc, chat, player = _make_service_with_tts(tts, trace_path=trace_file)
    errors = []
    svc.on_error = lambda source, message: errors.append((source, message))
    thread = _start_play(svc)
    try:
        svc._latest_partial = "你好"
        svc._on_endpoint("probable_end")
        rid = chat.sent[0][0]
        chat.delta.emit(rid, "你好呀。")
        assert tts.attempted.wait(2.0)
        svc._on_endpoint("speech_resume")  # 作废：gen 前进
        assert _wait_until(lambda: not svc._play_inflight)
        svc._pump()
        assert errors == []
        assert player.writes == []
        assert svc._first_sentence_cache == {}
    finally:
        _stop_play(svc, thread)
