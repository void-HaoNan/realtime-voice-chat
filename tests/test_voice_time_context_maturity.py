# -*- coding: utf-8 -*-
"""Workstream A 回归：时间上下文、说话人标签、仲裁提案兼容、状态机竞态、ASR 过滤、
TTS 流式/取消、端点校验、口语清洗与分句（纯逻辑 + 无 Qt 事件循环）。"""
from __future__ import annotations

import struct
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from realtime_voice_chat.arbiter import (
    EXTERNAL_UNTRUSTED_RULE,
    MIC,
    ExternalItem,
    TurnArbiter,
    TurnProposal,
)
from realtime_voice_chat.asr_filter import is_low_information_transcript
from realtime_voice_chat.context import HistoryEntry, trim_history
from realtime_voice_chat.endpoint import (
    DEFINITE_END,
    PROBABLE_END,
    SPEECH_RESUME,
    SPEECH_START,
    EndpointDetector,
)
from realtime_voice_chat.mic import mic_open_error_message
from realtime_voice_chat.service import (
    DEFAULT_SYSTEM_PROMPT,
    VoiceChatService,
)
from realtime_voice_chat.speech_text import clean_for_speech
from realtime_voice_chat.tts import (
    GptSovitsLocalTts,
    StreamFormat,
    TtsStream,
)

pytestmark = pytest.mark.core

TZ = timezone(timedelta(hours=8))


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
        self.streams = []

    def open_stream(self, text, plan=None):
        self.asked.append(text)
        stream = TtsStream(StreamFormat(32000), [b"\x00\x01" * 1600])
        self.streams.append(stream)
        return stream


class RecPlayer:
    def __init__(self):
        self.sample_rate = 32000
        self.writes = []
        self.resets = 0

    def open(self, *a, **k):
        pass

    def write(self, pcm):
        self.writes.append(pcm)

    def reset(self):
        self.resets += 1

    def pending_count(self):
        return 0

    def reap(self):
        return 0


class FixedClock:
    def __init__(self, dt: datetime):
        self.dt = dt

    def __call__(self) -> datetime:
        return self.dt

    def advance(self, **kw):
        self.dt = self.dt + timedelta(**kw)


def make_service(**kwargs):
    chat = FakeChat()
    tts = kwargs.pop("tts", None) or FakeTts()
    player = kwargs.pop("player", None) or RecPlayer()
    # 本文件聚焦时间/语言注入的旧消息形状；语音场景契约由 test_voice_scene 覆盖。
    kwargs.setdefault("scene_understanding", False)
    svc = VoiceChatService(
        chat_service=chat, provider_config=object(), tts=tts,
        player=player, asr_key="", log=lambda *_a, **_k: None, **kwargs)
    return svc, chat, tts, player


def _voiced(amp: int = 8000, ms: int = 100) -> bytes:
    return struct.pack("<" + "h" * (16 * ms), *([amp] * (16 * ms)))


class FakeAsr:
    def __init__(self):
        self.feeds = []
        self.stops = 0
        self.closed = False

    def feed(self, pcm):
        self.feeds.append(pcm)

    def stop(self):
        self.stops += 1
        self.closed = True

    def is_closed(self):
        return self.closed


def _last_user(messages):
    assert messages[-1]["role"] == "user"
    return messages[-1]["content"]


# ---------------------------------------------------------------- A1 时间/说话人/窗口


def test_context_defaults_raised_to_4000():
    svc, _chat, _tts, _player = make_service()
    assert svc._context_turns == 12
    assert svc._context_chars == 4000


def test_build_messages_injects_current_time_and_keeps_system_static():
    clock = FixedClock(datetime(2026, 12, 24, 15, 30, tzinfo=TZ))
    svc, chat, _tts, _player = make_service(clock=clock)
    svc._on_final("现在几点")
    messages = chat.sent[0][1]
    assert messages[0] == {"role": "system", "content": DEFAULT_SYSTEM_PROMPT}
    content = _last_user(messages)
    assert content.startswith("现在几点")
    assert "<time_context>" in content
    assert "【当前时间】2026-12-24 星期四 15:30" in content
    # 时钟推进后 system 仍恒等（前缀缓存友好），时间块仍注入
    clock.dt = datetime(2026, 12, 24, 16, 5, tzinfo=TZ)
    svc._on_final("那现在呢")
    messages2 = chat.sent[1][1]
    assert messages2[0] == messages[0]
    assert "16:05" in _last_user(messages2)


def test_history_render_has_timestamps_and_elapsed_since_last_turn():
    clock = FixedClock(datetime(2026, 12, 24, 12, 30, tzinfo=TZ))
    svc, chat, _tts, _player = make_service(clock=clock)
    svc._turn_user_text = "早"
    svc._spoken_text = "早呀。"
    svc._commit_turn()
    assert svc._history[0]["content"] == "早"  # 存储内容保持干净
    assert isinstance(svc._history[0]["created_at"], float)

    clock.advance(hours=3)
    svc._on_final("刚才聊了多久")
    messages = chat.sent[0][1]
    assert messages[1]["content"].startswith("[12-24 12:30] 早")
    assert messages[2]["content"].startswith("[12-24 12:30] 早呀。")
    content = _last_user(messages)
    assert "【当前时间】2026-12-24 星期四 15:30" in content
    assert "【距上次对话】约 3 小时前" in content


def test_external_history_gets_speaker_tag_wrapper_and_system_rule():
    now = datetime(2026, 12, 24, 15, 30, tzinfo=TZ)
    svc, chat, _tts, _player = make_service(clock=FixedClock(now))
    ts = now.timestamp()
    svc._history = [
        HistoryEntry("user", "主播在吗", "live_danmaku", "external", ts, "甲"),
        HistoryEntry("assistant", "在的。", "live_danmaku", "external", ts),
    ]
    messages = svc._build_messages("新话")
    assert EXTERNAL_UNTRUSTED_RULE in messages[0]["content"]
    rendered_user = messages[1]["content"]
    assert "[12-24 15:30]" in rendered_user
    assert "【弹幕·甲】" in rendered_user
    assert '<external_content source="live_danmaku"' in rendered_user
    assert "主播在吗" in rendered_user
    assert "【弹幕" not in messages[2]["content"]
    assert "<external_content" not in messages[2]["content"]
    # 当前纯麦消息不包 external 标签
    assert "<external_content" not in _last_user(messages)


def test_external_history_without_label_uses_source_tag():
    svc, _chat, _tts, _player = make_service()
    svc._history = [HistoryEntry("user", "外部句子", "plugin", "external", None, None)]
    messages = svc._build_messages("新话")
    assert "【外部·plugin】" in messages[1]["content"]


def test_language_instruction_en_ja_and_zh_default():
    svc_zh, _c, _t, _p = make_service()
    zh_system = svc_zh._build_messages("hi")[0]["content"]
    assert zh_system == DEFAULT_SYSTEM_PROMPT

    svc_en, _c, _t, _p = make_service(language="en")
    en_system = svc_en._build_messages("hi")[0]["content"]
    assert en_system.startswith(DEFAULT_SYSTEM_PROMPT)
    assert "Speak in natural English." in en_system

    svc_ja, _c, _t, _p = make_service(language="ja")
    ja_system = svc_ja._build_messages("hi")[0]["content"]
    assert ja_system.startswith(DEFAULT_SYSTEM_PROMPT)
    assert "自然な日本語で話して。" in ja_system


def test_trim_history_never_drops_newest_pair_when_over_budget():
    trimmed = trim_history(
        [{"role": "user", "content": "问" * 50},
         {"role": "assistant", "content": "答" * 50}],
        10, 20)
    assert len(trimmed) == 2
    assert trimmed[0]["role"] == "user" and trimmed[1]["role"] == "assistant"
    assert sum(len(m["content"]) for m in trimmed) <= 20
    assert trimmed[0]["content"].endswith("问")
    assert trimmed[1]["content"].endswith("答")

    single = trim_history([{"role": "user", "content": "字" * 50}], 10, 10)
    assert single == [{"role": "user", "content": "字" * 10}]
    assert trim_history([{"role": "user", "content": "字" * 50}], 10, 0) == []


def test_history_metadata_round_trips_and_trims():
    entries = [
        HistoryEntry("user", "问", "plugin", "external", 100.5, "甲"),
        HistoryEntry("assistant", "答", "plugin", "external", 100.5),
    ]
    from realtime_voice_chat.context import _sanitize
    clean = _sanitize(entries)
    assert clean[0] == {
        "role": "user", "content": "问", "source": "plugin",
        "trust": "external", "created_at": 100.5, "label": "甲"}
    assert clean[1]["created_at"] == 100.5
    assert "label" not in clean[1]
    assert _sanitize([{"role": "user", "content": "旧格式"}]) == [
        {"role": "user", "content": "旧格式"}]


def test_service_merge_mic_with_external_labels_and_memory_isolation():
    class Mem:
        def __init__(self):
            self.remembered = []

        def recall(self, query, channel="mic"):
            return ""

        def remember_turn(self, user_text, reply="", channel="mic"):
            self.remembered.append((user_text, reply, channel))

    mem = Mem()
    svc, chat, _tts, _player = make_service(memory_provider=mem)
    arb = svc._arbiter
    dummy = arb.submit(MIC, "占位", {})
    arb.submit_external(TurnProposal(
        source="live", tier=2,
        items=(ExternalItem("吃了吗", {"who": "甲"}),)))
    arb.finish(dummy)

    svc._on_final("麦问题")
    messages = chat.sent[0][1]
    content = _last_user(messages)
    assert content.startswith("麦问题")
    assert "顺带回应外部消息" in content
    assert "【external_content" not in content and "<external_content" in content
    assert "甲" in content and "吃了吗" in content
    assert EXTERNAL_UNTRUSTED_RULE in messages[0]["content"]

    svc._spoken_text = "好的。"
    svc._commit_turn()
    assert mem.remembered == [("麦问题", "好的。", "mic")]
    assert svc._history[-2]["content"].startswith("麦问题")
    assert "吃了吗" in svc._history[-2]["content"]


# ---------------------------------------------------------------- A2 仲裁提案兼容


def test_coerce_proposal_accepts_to_dict_with_deadline_zero_and_string_bubble():
    class PluginProposal:
        def to_dict(self):
            return {
                "source": "live_plugin", "tier": 1, "text": "",
                "items": [{"text": "你好", "who": "甲", "kind": "danmaku",
                           "meta": {}}],
                "prompt": "", "speak": True, "bubble": "",
                "display_prefix": "", "created_ms": 0, "deadline_ms": 0,
            }

    arb = TurnArbiter(now_ms=lambda: 1000.0)
    turn = arb.submit_external(PluginProposal())
    assert turn is not None
    assert turn.source == "live_plugin"
    assert turn.bubble is False
    assert turn.deadline_ms is None
    assert "甲" in turn.prompt and "你好" in turn.prompt
    assert turn.items[0].meta["who"] == "甲"
    assert turn.items[0].meta["kind"] == "danmaku"


def test_coerce_proposal_accepts_attr_object_and_dataclass_like_items():
    proposal = SimpleNamespace(
        source="plugin", tier=1, text="属性提案", items=(), prompt="",
        speak=True, bubble=True, display_prefix="", untrusted=True,
        meta={}, created_ms=0.0, deadline_ms=0.0)
    arb = TurnArbiter(now_ms=lambda: 1000.0)
    turn = arb.submit_external(proposal)
    assert turn is not None
    assert turn.deadline_ms is None
    assert "属性提案" in turn.prompt

    proposal2 = SimpleNamespace(
        source="plugin", tier=2, text="", prompt="", speak=True, bubble=True,
        display_prefix="", untrusted=True, meta={}, created_ms=0.0,
        deadline_ms=None,
        items=(SimpleNamespace(text="弹幕", who="乙", meta={}),))
    turn2 = TurnArbiter(now_ms=lambda: 1000.0).submit_external(proposal2)
    assert turn2 is not None
    assert turn2.items[0].meta["who"] == "乙"
    assert "乙" in turn2.prompt and "弹幕" in turn2.prompt


def test_proposal_items_coerces_dict_items_for_core_proposal():
    arb = TurnArbiter(now_ms=lambda: 0.0)
    turn = arb.submit_external(TurnProposal(
        source="plugin", items=({"text": "问", "who": "甲"},)))
    assert turn is not None
    assert turn.items[0].text == "问"
    assert turn.items[0].meta["who"] == "甲"
    assert "甲" in turn.prompt and "问" in turn.prompt


def test_merged_external_preserves_tail_speakers_under_budget():
    arb = TurnArbiter(now_ms=lambda: 0.0)
    arb.submit(MIC, "麦", {})
    for i in range(4):
        arb.submit_external(TurnProposal(
            source="live", tier=2,
            items=(ExternalItem("内容" * 120, {"who": f"观众{i}"}),)))
    arb.finish(arb._mic_turn)
    turn = arb.tick()
    assert turn is not None
    for i in range(4):
        assert f"观众{i}" in turn.prompt
    assert "<external_content" in turn.prompt
    assert len(turn.prompt) <= 1200


# ---------------------------------------------------------------- A3 状态机与回调


def test_on_turn_finished_cb_for_external_mic_and_cancel():
    svc, _chat, _tts, _player = make_service()
    finished = []
    svc.on_turn_finished_cb = finished.append

    svc.submit_external(TurnProposal(source="plugin", text="外部"))
    svc._pump()
    svc._inbox.put(("done", svc.generation))
    svc._pump()
    assert finished == ["plugin"]

    svc._on_final("麦")
    svc._inbox.put(("done", svc.generation))
    svc._pump()
    assert finished == ["plugin", MIC]

    svc.submit_external(TurnProposal(source="plugin", text="取消我"))
    svc._pump()
    svc._interrupt_playback()
    assert finished == ["plugin", MIC, "plugin"]


def test_on_turn_finished_cb_on_llm_error_and_callback_exception_isolated():
    svc, chat, _tts, _player = make_service()
    svc.on_turn_finished_cb = lambda _source: (_ for _ in ()).throw(RuntimeError("boom"))
    svc._on_final("你好")
    rid = chat.sent[-1][0]
    svc._on_error(rid, "rate limited")  # 异常不得打断错误处理
    assert svc.state == "listening"

    svc2, chat2, _t, _p = make_service()
    finished = []
    svc2.on_turn_finished_cb = finished.append
    svc2._on_final("你好")
    svc2._on_error(chat2.sent[-1][0], "boom")
    assert finished == [MIC]


def test_on_mic_activity_cb_on_speech_start_definite_interrupt_stop():
    svc, _chat, _tts, _player = make_service()
    svc._open_asr = lambda force=False: None
    svc._asr = FakeAsr()
    events = []
    svc.on_mic_activity_cb = events.append
    svc._on_endpoint(SPEECH_START)
    svc._on_endpoint(SPEECH_START)  # 重复同值不重复回调
    svc._on_endpoint(DEFINITE_END)
    svc._on_endpoint(DEFINITE_END)
    assert events == [True, False]
    svc._interrupt_playback()
    assert events == [True, False]
    svc._on_endpoint(SPEECH_START)
    assert events == [True, False, True]
    svc.stop(join_timeout=0.2)
    assert events == [True, False, True, False]


def test_cancel_external_active_and_pending_on_pump_thread():
    svc, chat, _tts, _player = make_service()
    finished = []
    svc.on_turn_finished_cb = finished.append
    svc.submit_external(TurnProposal(source="plugin", text="正在说"))
    svc._pump()
    assert len(chat.sent) == 1
    svc.submit_external(TurnProposal(source="plugin", text="排队"))
    svc._pump()
    assert svc.status()["external_pending"] == 1

    assert svc.cancel_external() is True
    svc._pump()
    assert finished == ["plugin"]
    assert svc.status()["external_active"] is False
    assert svc.status()["external_pending"] == 0
    assert svc._arbiter.external_active is False
    assert svc._arbiter.pending_proposals == ()
    assert svc.state == "listening"


def test_cancel_external_source_filter_leaves_other_source():
    svc, chat, _tts, _player = make_service()
    svc.submit_external(TurnProposal(source="source_a", text="A"))
    svc._pump()
    assert len(chat.sent) == 1
    svc.cancel_external("source_b")
    svc._pump()
    assert svc.status()["external_active"] is True
    assert len(chat.sent) == 1
    svc.cancel_external("source_a")
    svc._pump()
    assert svc.status()["external_active"] is False


def test_cloud_final_while_still_speaking_is_deferred_to_definite_end():
    svc, chat, _tts, _player = make_service()
    svc._det._speaking = True
    svc._on_final("早")
    assert chat.sent == []
    assert svc._pending_cloud_final == "早"
    svc._on_endpoint(DEFINITE_END)
    assert len(chat.sent) == 1
    assert _last_user(chat.sent[0][1]).startswith("早")
    assert svc._pending_cloud_final is None


def test_cloud_final_pending_discarded_on_speech_resume():
    svc, chat, _tts, _player = make_service()
    svc._det._speaking = True
    svc._on_final("早")
    assert svc._pending_cloud_final == "早"
    svc._on_endpoint(SPEECH_RESUME)
    assert svc._pending_cloud_final is None
    assert chat.sent == []


def test_local_asr_final_while_speaking_not_deferred():
    svc, chat, _tts, _player = make_service(asr_backend="whisper")
    svc._det._speaking = True
    svc._on_final("早")
    assert len(chat.sent) == 1
    assert _last_user(chat.sent[0][1]).startswith("早")


def test_short_utterance_ready_after_definite_end_feeds_and_stops_session():
    svc, chat, _tts, _player = make_service()
    svc._asr_key = "key"
    svc._state = "listening"
    fake = FakeAsr()
    gate = threading.Event()
    opened = threading.Event()

    def slow_open(force=False):
        opened.set()
        assert gate.wait(3.0)
        svc._asr = fake

    svc._open_asr = slow_open
    frame = b"\x10\x00" * 1600
    svc._on_endpoint(SPEECH_START)
    assert opened.wait(3.0)
    svc._asr_pending.append(frame)
    svc._on_endpoint(DEFINITE_END)
    assert svc._utterance_captured is True
    gate.set()
    deadline = time.monotonic() + 3.0
    while svc._asr_connecting and time.monotonic() < deadline:
        svc._pump()
        time.sleep(0.005)
    assert svc._asr_connecting is False
    assert fake.feeds == [frame]
    assert fake.stops == 1
    assert svc._utterance_captured is False


def test_probable_end_cancels_external_before_speculative_mic_turn():
    svc, chat, _tts, _player = make_service()
    finished = []
    svc.on_turn_finished_cb = finished.append
    svc.submit_external(TurnProposal(source="plugin", text="外部在跑"))
    svc._pump()
    assert len(chat.sent) == 1
    svc._latest_partial = "你好"
    svc._on_endpoint(PROBABLE_END)
    assert svc._arbiter.external_active is False
    assert svc._active_turn is None
    assert finished == ["plugin"]
    assert svc._speculative is True
    assert len(chat.sent) == 2


def test_speech_resume_invalidation_releases_external_turn():
    svc, chat, _tts, _player = make_service()
    finished = []
    svc.on_turn_finished_cb = finished.append
    svc.submit_external(TurnProposal(source="plugin", text="外部在跑"))
    svc._pump()
    assert svc._arbiter.external_active is True
    # 模拟外部回合期间被投机麦请求覆写 _turn_source
    svc._turn_source = MIC
    svc._speculative = True
    svc._spec_text = "你好"
    svc._turn_gate.clear()
    svc._on_endpoint(SPEECH_RESUME)
    assert svc._arbiter.external_active is False
    assert svc._active_turn is None
    assert svc._speculative is False
    assert finished == ["plugin"]
    assert svc.state == "listening"


def test_asr_error_cancels_active_speculative_turn():
    svc, chat, _tts, _player = make_service()
    errors = []
    svc.on_error = lambda source, message: errors.append((source, message))
    svc._latest_partial = "你好"
    svc._on_endpoint(PROBABLE_END)
    assert svc._speculative is True
    svc._inbox.put(("asr_error", "ws closed"))
    svc._pump()
    assert svc._speculative is False
    assert svc._spec_text is None
    assert svc._turn_gate.is_set()
    assert svc._llm_active is False
    assert svc._turn_user_text == ""
    assert svc.state == "listening"
    assert chat.stops >= 1
    assert svc._sentences.empty()
    assert errors == [("asr", "ws closed")]


def test_spec_final_deadline_recovers_listening_state():
    svc, chat, _tts, _player = make_service()
    svc._latest_partial = "你好"
    svc._on_endpoint(PROBABLE_END)
    svc._on_endpoint(DEFINITE_END)
    assert svc._spec_final_deadline is not None
    svc._spec_final_deadline = time.monotonic() - 1.0
    svc._pump()
    assert svc._speculative is False
    assert svc._spec_text is None
    assert svc._spec_final_deadline is None
    assert svc.state == "listening"
    assert svc._llm_active is False
    assert svc._turn_gate.is_set()


def test_external_not_started_while_mic_utterance_in_flight():
    svc, chat, _tts, _player = make_service()
    svc._det._speaking = True
    svc.submit_external(TurnProposal(source="plugin", text="麦说话期间"))
    svc._pump()
    assert chat.sent == []
    assert svc.status()["external_active"] is False
    svc._det._speaking = False
    svc._pump()
    assert len(chat.sent) == 1
    assert "麦说话期间" in _last_user(chat.sent[0][1])


# ---------------------------------------------------------------- A4 ASR 过滤


@pytest.mark.parametrize("text", ["嗯。", "嗯嗯。", "啊", "哦哦哦！"])
def test_short_filler_dropped_only_when_energy_low(text):
    assert is_low_information_transcript(text, audio_ms=600.0, peak_rms=100.0) is True
    assert is_low_information_transcript(text, audio_ms=600.0, peak_rms=1200.0) is False


# ---------------------------------------------------------------- A5 TTS 流式


def _wav_header(rate=32000, channels=1, bits=16):
    fmt = struct.pack("<HHIIHH", 1, channels, rate,
                      rate * channels * bits // 8, channels * bits // 8, bits)
    return (b"RIFF" + struct.pack("<I", 36) + b"WAVE" + b"fmt "
            + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", 0))


def test_local_tts_uses_read1_for_low_latency(monkeypatch):
    from realtime_voice_chat import tts as tts_mod

    class RespRead1:
        def __init__(self):
            self._header = _wav_header()
            self._chunks = [b"\x01\x02" * 100, b"\x03\x04" * 50]
            self.read1_calls = []
            self.closed = False

        def read(self, n=-1):
            if self._header:
                out, self._header = self._header[:n], self._header[n:]
                return out
            return b""

        def read1(self, n=-1):
            self.read1_calls.append(n)
            return self._chunks.pop(0) if self._chunks else b""

        def close(self):
            self.closed = True

    resp = RespRead1()
    monkeypatch.setattr(tts_mod, "_open_url", lambda *a, **k: resp)
    stream = GptSovitsLocalTts(ref_audio="x.wav").open_stream("测试")
    assert b"".join(stream) == b"\x01\x02" * 100 + b"\x03\x04" * 50
    assert resp.read1_calls == [16384, 16384, 16384]
    assert resp.closed


def test_service_closes_active_tts_stream_on_interrupt():
    stream_closed = threading.Event()
    gate = threading.Event()
    stream_opened = threading.Event()

    class BlockingTts:
        def open_stream(self, text, plan=None):
            def chunks():
                try:
                    yield b"\x00\x01" * 1600
                    gate.wait(5.0)
                    yield b"\x00\x01" * 1600
                finally:
                    stream_closed.set()

            stream = TtsStream(StreamFormat(32000), chunks(),
                               closer=stream_closed.set)
            stream_opened.set()
            return stream

    player = RecPlayer()
    svc, _chat, _tts, _player = make_service(tts=BlockingTts(), player=player)
    svc._open_asr = lambda force=False: None
    svc._play_stop.clear()
    svc._llm_active = True
    svc._sentences.put((svc.generation, "第一句"))
    thread = threading.Thread(target=svc._play_loop, daemon=True)
    thread.start()
    try:
        assert stream_opened.wait(3.0)
        deadline = time.monotonic() + 3.0
        while not player.writes and time.monotonic() < deadline:
            time.sleep(0.01)
        assert player.writes
        svc._interrupt_playback()
        assert stream_closed.wait(1.0), "打断必须立即关闭在途 TTS 流"
        assert svc._active_tts_stream is None
    finally:
        gate.set()
        svc._play_stop.set()
        svc._sentences.put(None)
        thread.join(3.0)


# ---------------------------------------------------------------- A6 端点/麦/看门狗


def test_endpoint_clamps_zero_rms_and_inverted_timings():
    det = EndpointDetector(rms_threshold=0.0, short_ms=300, long_ms=100)
    assert det._threshold >= 20.0
    assert det._long_ms == det._short_ms == 300
    silence = b"\x00\x00" * 1600
    for _ in range(10):
        assert det.feed(silence) == []
    assert det._speaking is False

    loud = struct.pack("<" + "h" * 1600, *([8000] * 1600))
    assert det.feed(loud) == [SPEECH_START]
    events = det.feed(b"\x00\x00" * 16 * 300)
    assert PROBABLE_END in events and DEFINITE_END in events
    assert det._speaking is False


def test_max_utterance_watchdog_forces_definite_end():
    svc, _chat, _tts, _player = make_service()
    fake = FakeAsr()
    svc._asr = fake
    svc._state = "listening"
    svc._det.reset(speaking=True)
    svc._utterance_started_at = time.monotonic() - 31.0
    svc._pump()
    assert fake.stops == 1
    assert svc._det._speaking is False
    assert svc._utterance_started_at is None


def test_mic_wavein_open_error_message_is_actionable():
    for rc, keyword in ((4, "占用"), (3, "没有可用的麦克风"), (11, "没有可用的麦克风"),
                        (5, "不存在")):
        message = mic_open_error_message(rc, None)
        assert f"rc={rc}" in message
        assert keyword in message
    assert "rc=999" in mic_open_error_message(999, 2)


# ---------------------------------------------------------------- A7 口语清洗与分句


def test_clean_for_speech_strips_bare_urls_and_emoji():
    text = "看 https://example.com/a?b=1 和 www.test.com ⭐⭐⭐ 你好😀～"
    cleaned = clean_for_speech(text)
    assert "http" not in cleaned
    assert "www" not in cleaned
    assert "⭐" not in cleaned
    assert "😀" not in cleaned
    assert "看" in cleaned and "你好" in cleaned


def _drain_sentences(svc):
    out = []
    while True:
        try:
            out.append(svc._sentences.get_nowait()[1])
        except Exception:
            return out


def test_long_unpunctuated_delta_and_finished_chunks_are_capped():
    svc, chat, _tts, _player = make_service()
    svc._on_final("问")
    rid = chat.sent[0][0]
    text = "啊" * 200
    svc._on_delta(rid, text)
    got = _drain_sentences(svc)
    assert got and all(len(chunk) <= svc._max_fragment_chars for chunk in got)
    svc._on_finished(rid, text)
    got += _drain_sentences(svc)
    assert sum(len(chunk) for chunk in got) == 200
    assert all(len(chunk) <= svc._max_fragment_chars for chunk in got)
    assert len(got) >= 7


def test_tiny_sentence_fragment_merges_with_next_delta():
    svc, chat, _tts, _player = make_service()
    svc._on_final("问")
    rid = chat.sent[0][0]
    svc._on_delta(rid, "嗯。")
    assert _drain_sentences(svc) == []
    svc._on_delta(rid, "好的我知道了。")
    assert _drain_sentences(svc) == ["嗯。好的我知道了。"]


def test_tiny_final_tail_is_still_flushed():
    svc, chat, _tts, _player = make_service()
    svc._on_final("问")
    rid = chat.sent[0][0]
    svc._on_delta(rid, "嗯。")
    assert _drain_sentences(svc) == []
    svc._on_finished(rid, "嗯。")
    assert _drain_sentences(svc) == ["嗯。"]
