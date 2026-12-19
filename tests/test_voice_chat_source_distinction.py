# -*- coding: utf-8 -*-
"""外部回合来源区分 + 服务状态/错误回调缝（通用 ExternalTurn 入口）。

锁定的契约：
1. ``on_sentence`` 载荷带来源（``{"text", "source"}``），同时兼容旧纯字符串比较；
2. 外部提案 ``speak=False`` 时只上气泡不出声（不调 TTS、不写 player），麦回合照常朗读；
3. 外部提案 ``display_prefix`` 只进气泡展示，不进 TTS 朗读文本；
4. ``status()`` 返回 ``{state, turn_source, external_active, external_pending,
   mic_active, last_error}``；``on_error(source, message)`` 容错上报 ASR/LLM/TTS/外部失败；
5. 历史条目附带 ``source`` 与 ``trust``，窗口裁剪不丢来源/信任，旧 ``role/content``
   相等契约不破。
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import threading
import time

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

import realtime_voice_chat.service as service_module
from realtime_voice_chat.arbiter import MIC, TurnArbiter, TurnProposal
from realtime_voice_chat.service import VoiceChatService
from realtime_voice_chat.tts import StreamFormat, TtsStream


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class FakeChat(QObject):
    delta = Signal(str, str)
    finished = Signal(str, str)
    error = Signal(str, str)

    def __init__(self):
        super().__init__()
        self.sent = []
        self.stops = 0

    def send(self, messages, config, request_id=None):
        rid = f"rid{len(self.sent) + 1}"
        self.sent.append((rid, messages))
        return rid

    def stop(self):
        self.stops += 1


class FakeTts:
    def __init__(self, *, fail: bool = False):
        self.asked: list[str] = []
        self._fail = fail

    def open_stream(self, text, plan=None):
        self.asked.append(text)
        if self._fail:
            raise RuntimeError("tts down")
        return TtsStream(StreamFormat(32000), [b"\x00\x01" * 1600])


class RecPlayer:
    def __init__(self):
        self.writes: list[bytes] = []
        self.opens: list[int] = []
        self.resets = 0
        self.sample_rate = 0

    def open(self, rate, channels=1, bits=16):
        self.sample_rate = rate
        self.opens.append(rate)

    def write(self, pcm):
        self.writes.append(pcm)

    def reset(self):
        self.resets += 1

    def pending_count(self):
        return 0

    def reap(self):
        return 0


def make_service(*, arbiter=None, tts=None, player=None, context_turns=12):
    chat = FakeChat()
    tts = tts or FakeTts()
    player = player or RecPlayer()
    svc = VoiceChatService(
        chat_service=chat, provider_config=object(), tts=tts, player=player,
        asr_key="", arbiter=arbiter, context_turns=context_turns,
    )
    return svc, chat, tts, player


def _proposal(text="外部问题", *, source="plugin", tier=1, speak=True,
              bubble=True, prefix="", items=(), **kw):
    return TurnProposal(
        source=source, tier=tier, text=text, speak=speak, bubble=bubble,
        display_prefix=prefix, items=items, **kw)


def _start_loop(svc):
    svc._play_stop.clear()
    thread = threading.Thread(target=svc._play_loop, daemon=True)
    thread.start()
    return thread


def _stop_loop(svc, thread):
    svc._play_stop.set()
    svc._sentences.put(None)
    thread.join(5.0)
    assert not thread.is_alive()


def _pump_until(svc, predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        svc._pump()
        if predicate():
            return True
        time.sleep(0.005)
    svc._pump()
    return bool(predicate())


# ---------------------------------------------------------------- 1. on_sentence 带来源


def test_on_sentence_payload_carries_mic_source(qapp):
    svc, chat, _tts, _player = make_service()
    seen = []
    svc.on_sentence = seen.append
    thread = _start_loop(svc)
    try:
        svc._on_final("在吗")
        rid = chat.sent[-1][0]
        svc._on_delta(rid, "在的。")
        svc._on_finished(rid, "在的。")
        assert _pump_until(svc, lambda: seen)
    finally:
        _stop_loop(svc, thread)
    payload = seen[0]
    assert isinstance(payload, dict)
    assert payload["text"] == "在的。"
    assert payload["source"] == MIC
    assert payload == {"text": "在的。", "source": MIC}


def test_on_sentence_payload_carries_external_source_and_prefix(qapp):
    arb = TurnArbiter(now_ms=FakeClock())
    svc, chat, tts, player = make_service(arbiter=arb)
    seen = []
    svc.on_sentence = seen.append
    svc.submit_external(_proposal(
        "外部问题", source="live_plugin", speak=True, bubble=True,
        prefix="【外部】"))
    svc._pump()
    rid = chat.sent[-1][0]
    thread = _start_loop(svc)
    try:
        svc._on_delta(rid, "回答。")
        svc._on_finished(rid, "回答。")
        assert _pump_until(svc, lambda: seen and player.writes)
    finally:
        _stop_loop(svc, thread)
    assert tts.asked == ["回答。"]  # 前缀不进朗读
    assert seen[0]["text"] == "【外部】回答。"
    assert seen[0]["source"] == "live_plugin"


def test_on_sentence_payload_compatible_with_plain_string_contract(qapp):
    """旧宿主/旧测试按纯字符串比较或 str(payload) 取文本仍成立。"""
    svc, chat, _tts, _player = make_service()
    seen = []
    svc.on_sentence = seen.append
    thread = _start_loop(svc)
    try:
        svc._on_final("你好")
        rid = chat.sent[-1][0]
        svc._on_delta(rid, "收到。")
        svc._on_finished(rid, "收到。")
        assert _pump_until(svc, lambda: seen)
    finally:
        _stop_loop(svc, thread)
    assert seen == ["收到。"]
    assert str(seen[0]) == "收到。"
    assert seen[0]["text"] == "收到。"
    assert seen[0]["source"] == MIC


def test_on_done_default_no_arg_and_optional_source(qapp):
    svc, _chat, _tts, _player = make_service()
    calls = []
    svc.on_done = lambda: calls.append(1)
    svc._inbox.put(("done", svc._generation))
    svc._pump()
    assert calls == [1]

    got = []
    svc.on_done = lambda payload: got.append(payload)
    svc._inbox.put(("done", svc._generation))
    svc._pump()
    assert got and got[0]["source"] == MIC


# ---------------------------------------------------------------- 2. 外部回合 speak/bubble


def test_external_speak_false_bubble_only_no_audio(qapp):
    arb = TurnArbiter(now_ms=FakeClock())
    svc, chat, tts, player = make_service(arbiter=arb)
    seen = []
    done = []
    svc.on_sentence = seen.append
    svc.on_done = lambda: done.append(1)
    svc.submit_external(_proposal(
        "外部消息", source="plugin", speak=False, bubble=True, prefix="【外部】"))
    svc._pump()
    rid = chat.sent[-1][0]
    thread = _start_loop(svc)
    try:
        svc._on_delta(rid, "外部")
        svc._on_delta(rid, "回答。")
        svc._on_finished(rid, "外部回答。")
        assert _pump_until(svc, lambda: done)
        deadline = time.monotonic() + 0.2
        while time.monotonic() < deadline:
            svc._pump()
            time.sleep(0.005)
        assert len(seen) == 1
        assert seen[0]["text"] == "【外部】外部回答。"
        assert seen[0]["source"] == "plugin"
        assert done == [1]
        assert svc.state == "listening"
        assert player.writes == []
        assert tts.asked == []
        assert svc._sentences.empty()
        assert arb.external_active is False
        assert svc._history[-2]["source"] == "plugin"
        assert svc._history[-2]["trust"] == "external"
        assert svc._history[-1]["content"] == "外部回答。"
        assert svc._history[-1]["trust"] == "external"

        # 同一服务麦回合照常朗读
        svc._on_final("你好")
        mic_rid = chat.sent[-1][0]
        svc._on_delta(mic_rid, "麦回复。")
        svc._on_finished(mic_rid, "麦回复。")
        assert _pump_until(svc, lambda: player.writes)
        assert tts.asked == ["麦回复。"]
    finally:
        _stop_loop(svc, thread)


def test_external_bubble_false_speaks_without_bubble(qapp):
    arb = TurnArbiter(now_ms=FakeClock())
    svc, chat, tts, player = make_service(arbiter=arb)
    seen = []
    done = []
    svc.on_sentence = seen.append
    svc.on_done = lambda: done.append(1)
    svc.submit_external(_proposal(
        "静默气泡", source="plugin", speak=True, bubble=False))
    svc._pump()
    rid = chat.sent[-1][0]
    thread = _start_loop(svc)
    try:
        svc._on_delta(rid, "只出声。")
        svc._on_finished(rid, "只出声。")
        assert _pump_until(svc, lambda: done and player.writes)
    finally:
        _stop_loop(svc, thread)
    assert tts.asked == ["只出声。"]
    assert seen == []


# ---------------------------------------------------------------- 3. status / on_error


def test_status_structure_and_turn_transitions(qapp):
    arb = TurnArbiter(now_ms=FakeClock())
    svc, _chat, _tts, _player = make_service(arbiter=arb)
    st = svc.status()
    assert set(st) == {"state", "turn_source", "external_active",
                       "external_pending", "mic_active", "last_error"}
    assert st["state"] == "idle"
    assert st["turn_source"] == MIC
    assert st["external_active"] is False
    assert st["external_pending"] == 0
    assert st["mic_active"] is False
    assert st["last_error"] is None

    svc._mic.start = lambda device_id=None: None
    svc.start()
    try:
        assert svc.status()["state"] == "listening"
        svc._on_final("你好")
        st = svc.status()
        assert st["mic_active"] is True
        assert st["turn_source"] == MIC
        assert st["state"] == "thinking"
        svc._inbox.put(("done", svc.generation))
        svc._pump()
        assert svc.status()["mic_active"] is False
    finally:
        svc.stop()
    assert svc.status()["state"] == "idle"


def test_status_external_active_and_pending_tracked(qapp):
    arb = TurnArbiter(now_ms=FakeClock())
    svc, chat, _tts, _player = make_service(arbiter=arb)
    svc.submit_external(_proposal("第一条", source="plugin"))
    svc._pump()
    st = svc.status()
    assert st["external_active"] is True
    assert st["external_pending"] == 0
    assert st["turn_source"] == "plugin"

    svc.submit_external(_proposal("第二条", source="plugin"))
    svc._pump()
    assert svc.status()["external_pending"] == 1
    # 自然收尾释放外部回合，同一泵内 pending 立即产出下一条
    svc._inbox.put(("done", svc.generation))
    svc._pump()
    assert len(chat.sent) == 2
    assert svc.status()["external_active"] is True
    assert svc.status()["external_pending"] == 0


def test_on_error_llm_failure(qapp):
    svc, chat, _tts, _player = make_service()
    errors = []
    svc.on_error = lambda source, message: errors.append((source, message))
    svc._on_final("你好")
    rid = chat.sent[-1][0]
    svc._on_error(rid, "rate limited")
    assert errors == [("llm", "rate limited")]
    assert svc.status()["last_error"] == "rate limited"
    assert svc.status()["state"] == "listening"


def test_on_error_asr_failure(qapp, monkeypatch):
    svc, _chat, _tts, _player = make_service()
    errors = []
    svc.on_error = lambda source, message: errors.append((source, message))
    svc._inbox.put(("asr_error", "ws closed"))
    svc._pump()
    assert errors == [("asr", "ws closed")]
    assert svc.status()["last_error"] == "ws closed"

    def boom(**kwargs):
        raise RuntimeError("connect refused")

    monkeypatch.setattr(service_module, "DoubaoCloudAsr", boom)
    svc._asr_key = "key"
    svc._open_asr()
    svc._pump()
    assert errors[-1] == ("asr", "connect refused")
    assert svc.status()["last_error"] == "connect refused"


def test_on_error_tts_failure(qapp):
    tts = FakeTts(fail=True)
    svc, _chat, _tts, _player = make_service(tts=tts)
    errors = []
    svc.on_error = lambda source, message: errors.append((source, message))
    gen = svc.generation
    svc._sentences.put((gen, "你好。"))
    thread = _start_loop(svc)
    try:
        assert _pump_until(svc, lambda: errors)
    finally:
        _stop_loop(svc, thread)
    assert errors[0][0] == "tts"
    assert "tts down" in errors[0][1]
    assert "tts down" in svc.status()["last_error"]


def test_on_error_external_submit_exception_isolated(qapp):
    arb = TurnArbiter(now_ms=FakeClock())

    def boom(_proposal):
        raise RuntimeError("policy boom")

    arb.submit_external = boom
    svc, _chat, _tts, _player = make_service(arbiter=arb)
    errors = []
    svc.on_error = lambda source, message: errors.append((source, message))
    svc.submit_external(_proposal("坏提案"))
    svc._pump()
    assert errors == [("external", "policy boom")]
    assert svc.status()["last_error"] == "policy boom"


def test_on_error_callback_exception_does_not_break(qapp):
    svc, chat, _tts, _player = make_service()

    def boom(source, message):
        raise RuntimeError("宿主炸了")

    svc.on_error = boom
    svc._on_final("你好")
    rid = chat.sent[-1][0]
    svc._on_error(rid, "boom")
    assert svc.status()["last_error"] == "boom"
    svc._inbox.put(("partial", "还在跑"))
    svc._pump()
    assert svc._latest_partial == "还在跑"


# ---------------------------------------------------------------- 4. 历史 source / trust


def test_history_entries_carry_source_trust_and_plain_equality(qapp):
    svc, _chat, _tts, _player = make_service()
    svc._turn_source = MIC
    svc._turn_user_text = "问"
    svc._spoken_text = "答。"
    svc._commit_turn()
    assert svc._history[-2] == {"role": "user", "content": "问"}
    assert svc._history[-1] == {"role": "assistant", "content": "答。"}
    assert svc._history[-2]["source"] == MIC
    assert svc._history[-2]["trust"] == "user"
    assert svc._history[-1]["trust"] == "user"

    svc._turn_source = "plugin"
    svc._turn_user_text = '<external_content source="plugin">"问"</external_content>'
    svc._spoken_text = "答外部。"
    svc._commit_turn()
    assert svc._history[-2]["source"] == "plugin"
    assert svc._history[-2]["trust"] == "external"
    assert svc._history[-1]["trust"] == "external"

    msgs = svc._build_messages("新话")
    assert all("source" not in m and "trust" not in m for m in msgs)


def test_history_source_and_trust_survive_window_trim(qapp):
    svc, _chat, _tts, _player = make_service(context_turns=2)
    for i in range(3):
        svc._turn_source = MIC if i == 0 else "plugin"
        svc._turn_user_text = f"问{i}"
        svc._spoken_text = f"答{i}"
        svc._commit_turn()
    assert [m["content"] for m in svc._history] == ["问1", "答1", "问2", "答2"]
    assert [m["source"] for m in svc._history] == ["plugin"] * 4
    assert [m["trust"] for m in svc._history] == ["external"] * 4


def test_zero_audio_external_turn_releases_arbiter_without_history(qapp):
    tts = FakeTts(fail=True)
    arb = TurnArbiter(now_ms=FakeClock())
    svc, chat, tts, player = make_service(arbiter=arb, tts=tts)
    svc.submit_external(_proposal("问个问题", source="plugin"))
    svc._pump()
    rid = chat.sent[-1][0]
    thread = _start_loop(svc)
    try:
        svc._on_delta(rid, "回答。")
        svc._on_finished(rid, "回答。")
        deadline = time.monotonic() + 3.0
        while arb.external_active and time.monotonic() < deadline:
            svc._pump()
            time.sleep(0.005)
        assert arb.external_active is False
        assert svc.state == "listening"
        assert svc._history == []
        assert svc._spoken_text == ""
        assert svc._bubble_text == ""
        assert player.writes == []
        assert tts.asked == ["回答。"]
    finally:
        _stop_loop(svc, thread)


def test_zero_audio_cleaned_empty_mic_turn_releases_arbiter(qapp):
    arb = TurnArbiter(now_ms=FakeClock())
    svc, chat, tts, player = make_service(arbiter=arb)
    thread = _start_loop(svc)
    try:
        svc._on_final("你好")
        rid = chat.sent[-1][0]
        svc._on_delta(rid, "<br>")
        svc._on_finished(rid, "<br>")
        deadline = time.monotonic() + 3.0
        while arb.mic_active and time.monotonic() < deadline:
            svc._pump()
            time.sleep(0.005)
        assert arb.mic_active is False
        assert svc.state == "listening"
        assert tts.asked == []
        assert player.writes == []
        assert svc._history == []
    finally:
        _stop_loop(svc, thread)
