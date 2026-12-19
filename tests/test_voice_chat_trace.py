# -*- coding: utf-8 -*-
"""语音对话延迟瀑布遥测：JSONL 写入、禁用、容错、事件顺序（纯逻辑，无 Qt/硬件/网络）。"""
from __future__ import annotations

import json
import threading
import time

import pytest

from realtime_voice_chat.service import VoiceChatService
from realtime_voice_chat.trace import (
    TRACE_FILE_NAME,
    TraceSink,
    TurnTrace,
    default_trace_path,
    format_trace_summary,
    read_trace,
)
from realtime_voice_chat.tts import StreamFormat, TtsStream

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


class FakeTts:
    def __init__(self):
        self.asked = []

    def open_stream(self, text, plan=None):
        self.asked.append(text)
        return TtsStream(StreamFormat(32000), [b"\x00\x01" * 1600])


class FakePlayer:
    def __init__(self):
        self.writes = []
        self.opens = []
        self.resets = 0
        self.sample_rate = 0

    def open(self, rate, channels=1, bits=16):
        self.sample_rate = rate
        self.opens.append(rate)

    def write(self, pcm):
        self.writes.append(pcm)

    def reset(self):
        self.resets += 1


def _make_service(**kwargs):
    chat = kwargs.pop("chat", None) or FakeChat()
    tts = FakeTts()
    player = FakePlayer()
    svc = VoiceChatService(
        chat_service=chat, provider_config=object(), tts=tts, player=player,
        asr_key="", log=lambda *_args, **_kw: None, **kwargs)
    return svc, chat, tts, player


class UsageChat(FakeChat):
    """带可选 usage 信号与 last_usage 的新契约 chat 替身。"""

    def __init__(self):
        super().__init__()
        self.usage = _Signal()
        self.last_usage = None


def _wait_until(predicate, timeout=3.0):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def test_turn_waterfall_writes_ordered_jsonl(tmp_path):
    trace_file = tmp_path / "trace.jsonl"
    svc, chat, _tts, player = _make_service(trace_path=trace_file)
    svc._play_stop.clear()
    play_thread = threading.Thread(target=svc._play_loop, daemon=True)
    play_thread.start()
    try:
        svc._on_endpoint("speech_start")
        svc._latest_partial = "你好"
        svc._on_endpoint("probable_end")
        assert len(chat.sent) == 1
        rid = chat.sent[0][0]
        chat.delta.emit(rid, "你好呀，今天天气不错。")
        svc._on_endpoint("definite_end")
        svc._on_final("你好")
        chat.finished.emit(rid, "你好呀，今天天气不错。")
        assert _wait_until(lambda: bool(player.writes))
        assert _wait_until(lambda: not svc._inbox.empty())
        svc._pump()
    finally:
        svc._play_stop.set()
        svc._sentences.put(None)
        play_thread.join(3.0)

    records = read_trace(trace_file)
    events = [r["event"] for r in records]
    expected = [
        "speech_start", "probable_end", "llm_send", "first_delta",
        "first_sentence", "definite_end", "asr_final", "tts_request",
        "tts_first_pcm", "first_audio_written", "turn_done",
    ]
    for name in expected:
        assert name in events, events
    # 投机首句预取：tts_request/tts_first_pcm 可早于 definite_end/asr_final（gate 前发起），
    # 其余先后关系保持严格顺序
    ordered_pairs = [
        ("speech_start", "probable_end"),
        ("probable_end", "llm_send"),
        ("llm_send", "first_delta"),
        ("first_delta", "first_sentence"),
        ("first_sentence", "tts_request"),
        ("tts_request", "tts_first_pcm"),
        ("definite_end", "asr_final"),
        ("tts_first_pcm", "first_audio_written"),
        ("asr_final", "first_audio_written"),
        ("first_audio_written", "turn_done"),
    ]
    for start, end in ordered_pairs:
        assert events.index(start) < events.index(end), events

    for record in records:
        assert isinstance(record["ts"], float)
        assert isinstance(record["t"], float)
        assert record["turn_id"] == 1
        assert isinstance(record["gen"], int)
        assert record["source"] == "mic"
    by_event = {r["event"]: r for r in records}
    assert by_event["llm_send"]["speculative"] is True
    assert by_event["turn_done"]["speculative_hit"] is True
    assert by_event["first_audio_written"]["bytes"] > 0
    assert by_event["first_delta"]["chars"] > 0
    # 文件确为逐行合法 JSON
    lines = trace_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == len(records)
    assert all(json.loads(line)["event"] for line in lines)


def test_trace_disabled_creates_no_file(tmp_path):
    history = tmp_path / "voice-chat-context.json"
    for kwargs in ({"trace_path": ""}, {"trace_path": False}, {}):
        path = history if kwargs else None
        if path is not None:
            kwargs = {**kwargs, "history_path": path}
        svc, _chat, _tts, _player = _make_service(**kwargs)
        assert svc._trace_sink.enabled is False
        svc._on_final("你好")
        svc._on_endpoint("probable_end")
        assert not (tmp_path / TRACE_FILE_NAME).exists()
        assert svc._trace_sink.written == 0


def test_trace_default_path_derived_from_history_path(tmp_path):
    history = tmp_path / "voice-chat-context.json"
    svc, _chat, _tts, _player = _make_service(history_path=history)
    assert svc._trace_sink.enabled is True
    assert svc._trace_sink.path == tmp_path / TRACE_FILE_NAME
    svc._on_final("你好")
    assert (tmp_path / TRACE_FILE_NAME).exists()
    assert any(r["event"] == "llm_send" for r in read_trace(tmp_path / TRACE_FILE_NAME))


def test_trace_io_error_never_raises(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    bad_path = blocker / "sub" / "trace.jsonl"
    svc, chat, _tts, _player = _make_service(trace_path=bad_path)
    svc._on_final("你好")  # 不得抛异常进语音链路
    assert len(chat.sent) == 1
    assert svc._trace_sink.last_error is not None
    assert svc._trace_sink.written == 0

    sink = TraceSink(tmp_path)  # 目录当文件写：必失败
    assert sink.emit("x", turn_id=1) is False
    assert sink.last_error is not None


def test_barge_in_events_logged(tmp_path):
    trace_file = tmp_path / "trace.jsonl"
    svc, _chat, _tts, player = _make_service(trace_path=trace_file)
    svc._on_final("你好")
    svc._spoken_text = "你好呀"
    svc._interrupt_playback()
    assert player.resets == 1
    records = read_trace(trace_file)
    events = [r["event"] for r in records]
    for name in ("barge_in", "player_reset", "asr_rearm", "turn_done"):
        assert name in events, events
    assert events.index("barge_in") < events.index("player_reset") < events.index("turn_done")
    barge = next(r for r in records if r["event"] == "barge_in")
    assert barge["spoken_chars"] == 3
    assert barge["detail"] == "你好呀"
    done = next(r for r in records if r["event"] == "turn_done")
    assert done["reason"] == "barge_in"


def test_trace_helpers(tmp_path):
    assert default_trace_path(tmp_path) == tmp_path / TRACE_FILE_NAME
    history = tmp_path / "voice-chat-context.json"
    assert default_trace_path(history) == tmp_path / TRACE_FILE_NAME
    assert default_trace_path(None) is None

    sink = TraceSink(None)
    assert sink.enabled is False
    assert sink.emit("x") is False

    sink = TraceSink(tmp_path / "t.jsonl")
    turn = TurnTrace(sink, 7, gen=3, source="mic")
    assert turn.once("first_delta", chars=1) is True
    assert turn.once("first_delta", chars=2) is False
    assert turn.emit("turn_done", speculative_hit=False) is True
    assert turn.has("first_delta") is True
    records = read_trace(tmp_path / "t.jsonl")
    assert [r["event"] for r in records] == ["first_delta", "turn_done"]
    assert records[1]["speculative_hit"] is False
    assert all(r["turn_id"] == 7 and r["gen"] == 3 for r in records)

    summary = format_trace_summary([
        {"turn_id": 1, "event": "speech_start", "t": 0.0, "source": "mic", "gen": 1},
        {"turn_id": 1, "event": "first_audio_written", "t": 0.4, "gen": 1},
        {"turn_id": 1, "event": "turn_done", "t": 1.0, "gen": 1,
         "speculative_hit": True},
    ])
    assert "turn 1 (mic)" in summary
    assert "端点→首音频(总)" in summary
    assert "0.400s" in summary
    assert "speculative_hit=True" in summary
    assert "tokens:" not in summary


def test_usage_signal_records_event_and_turn_done_fields(tmp_path):
    trace_file = tmp_path / "trace.jsonl"
    chat = UsageChat()
    svc, _chat, _tts, _player = _make_service(chat=chat, trace_path=trace_file)
    svc._on_final("你好")
    rid = chat.sent[0][0]
    chat.usage.emit("wrong-rid", {
        "prompt_tokens": 9, "completion_tokens": 1,
        "total_tokens": 10, "cached_tokens": 0})
    assert svc._turn_usage is None
    chat.usage.emit(rid, {
        "prompt_tokens": 100, "completion_tokens": 20,
        "total_tokens": 120, "cached_tokens": 40})
    assert svc._turn_usage == {
        "prompt_tokens": 100, "completion_tokens": 20,
        "total_tokens": 120, "cached_tokens": 40}
    svc._inbox.put(("done", svc.generation))
    svc._pump()

    records = read_trace(trace_file)
    usage = next(r for r in records if r["event"] == "usage")
    assert usage["prompt_tokens"] == 100
    assert usage["completion_tokens"] == 20
    assert usage["total_tokens"] == 120
    assert usage["cached_tokens"] == 40
    assert usage["cache_hit_ratio"] == pytest.approx(0.4)
    done = next(r for r in records if r["event"] == "turn_done")
    assert done["prompt_tokens"] == 100
    assert done["completion_tokens"] == 20
    assert done["total_tokens"] == 120
    assert done["cached_tokens"] == 40
    assert done["speculative_hit"] is False
    assert [r["event"] for r in records].index("usage") < [
        r["event"] for r in records].index("turn_done")
    assert svc._turn_usage is None


def test_usage_signal_rejects_stale_rid_and_generation(tmp_path):
    trace_file = tmp_path / "trace.jsonl"
    chat = UsageChat()
    svc, _chat, _tts, _player = _make_service(chat=chat, trace_path=trace_file)
    svc._on_final("你好")
    rid = chat.sent[0][0]
    svc._generation += 1  # 旧 rid + 过期 gen：忽略
    chat.usage.emit(rid, {
        "prompt_tokens": 10, "completion_tokens": 2,
        "total_tokens": 12, "cached_tokens": 0})
    assert svc._turn_usage is None
    assert not any(r["event"] == "usage" for r in read_trace(trace_file))

    # 新一轮 _send_llm 会重置 _turn_usage
    svc._on_final("第二轮")
    rid2 = chat.sent[-1][0]
    chat.usage.emit(rid2, {"prompt_tokens": 5, "completion_tokens": 1,
                           "total_tokens": 6, "cached_tokens": 2})
    assert svc._turn_usage["total_tokens"] == 6
    svc._on_final("第三轮")
    assert svc._turn_usage is None


def test_usage_fallback_reads_last_usage_on_finished(tmp_path):
    trace_file = tmp_path / "trace.jsonl"
    chat = UsageChat()
    svc, _chat, _tts, _player = _make_service(chat=chat, trace_path=trace_file)
    svc._on_final("你好")
    rid = chat.sent[0][0]
    chat.last_usage = {
        "prompt_tokens": 30, "completion_tokens": 8,
        "total_tokens": 38, "cached_tokens": 12}
    chat.finished.emit(rid, "好的。")
    assert svc._turn_usage == {
        "prompt_tokens": 30, "completion_tokens": 8,
        "total_tokens": 38, "cached_tokens": 12}
    records = read_trace(trace_file)
    assert any(r["event"] == "usage" and r["total_tokens"] == 38
               for r in records)

    # last_usage 为空 dict：不产生 usage
    trace_file2 = tmp_path / "trace2.jsonl"
    chat2 = UsageChat()
    svc2, _c, _t, _p = _make_service(chat=chat2, trace_path=trace_file2)
    svc2._on_final("你好")
    rid2 = chat2.sent[0][0]
    chat2.last_usage = {}
    chat2.finished.emit(rid2, "好的。")
    assert svc2._turn_usage is None
    assert not any(r["event"] == "usage" for r in read_trace(trace_file2))


def test_usage_total_fallback_and_barge_in_turn_done(tmp_path):
    trace_file = tmp_path / "trace.jsonl"
    chat = UsageChat()
    svc, _chat, _tts, _player = _make_service(chat=chat, trace_path=trace_file)
    svc._on_final("你好")
    rid = chat.sent[0][0]
    chat.usage.emit(rid, {"prompt_tokens": 11, "completion_tokens": 4,
                          "cached_tokens": 0})
    assert svc._turn_usage["total_tokens"] == 15
    svc._spoken_text = "你好呀"
    svc._interrupt_playback()
    records = read_trace(trace_file)
    done = next(r for r in records if r["event"] == "turn_done")
    assert done["reason"] == "barge_in"
    assert done["prompt_tokens"] == 11
    assert done["completion_tokens"] == 4
    assert done["total_tokens"] == 15
    assert done["cached_tokens"] == 0


def test_format_trace_summary_usage_line():
    summary = format_trace_summary([
        {"turn_id": 1, "event": "turn_done", "t": 1.0, "gen": 1,
         "speculative_hit": True, "prompt_tokens": 100,
         "completion_tokens": 20, "total_tokens": 120, "cached_tokens": 40},
    ])
    assert "tokens: prompt=100 completion=20 total=120 cached=40" in summary
    assert "speculative_hit=True" in summary

    summary_usage_event = format_trace_summary([
        {"turn_id": 2, "event": "usage", "t": 0.5, "gen": 2,
         "prompt_tokens": 10, "completion_tokens": 2,
         "total_tokens": 12, "cached_tokens": 4},
        {"turn_id": 2, "event": "turn_done", "t": 1.0, "gen": 2,
         "speculative_hit": False},
    ])
    assert "tokens: prompt=10 completion=2 total=12 cached=4" in summary_usage_event

    summary_no_usage = format_trace_summary([
        {"turn_id": 3, "event": "turn_done", "t": 1.0, "gen": 3,
         "speculative_hit": False},
    ])
    assert "tokens:" not in summary_no_usage
