# -*- coding: utf-8 -*-
"""C7 会话隔离 + C12 prompt 语义 + 语音上下文持久化。

- 弹幕回合走独立 ChatService（rid 按来源隔离，麦/弹幕信号不互串）；
- 弹幕 prompt 带「背景上下文」约束，麦回合与混合回复保持原语义；
- 语音上下文异步原子落盘，start 加载、stop 不清盘（重启续聊）、
  窗口裁剪、清空记忆（service.clear_history / 设置页按钮）。
"""
from __future__ import annotations

import json
import threading
import time

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from realtime_voice_chat import context
from realtime_voice_chat.arbiter import DANMAKU, MIC, InputArbiter
from realtime_voice_chat.service import DEFAULT_SYSTEM_PROMPT, VoiceChatService
from realtime_voice_chat.tts import StreamFormat, TtsStream

DANMAKU_RULE = (
    "以下是直播间观众弹幕，作为背景上下文；只回应值得回应的（提问/互动/礼物/醒目），"
    "观众没问你的不要主动搭话，不要自问自答，不要逐条复读弹幕"
)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


class FakeClock:
    def __init__(self, start: float = 0.0):
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, ms: float) -> None:
        self.now += float(ms)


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
    def open_stream(self, text, plan=None):
        return TtsStream(StreamFormat(32000), [b"\x00\x01" * 1600])


class RecPlayer:
    def __init__(self):
        self.sample_rate = 32000

    def open(self, *a, **k):
        pass

    def write(self, pcm):
        pass

    def reset(self):
        pass

    def pending_count(self):
        return 0

    def reap(self):
        return 0


def make_service(*, arbiter=None, history_path=None, mic_chat=None,
                 danmaku_chat=None, **kw):
    mic_chat = mic_chat if mic_chat is not None else FakeChat()
    danmaku_chat = danmaku_chat if danmaku_chat is not None else FakeChat()
    svc = VoiceChatService(
        chat_service=mic_chat, danmaku_chat=danmaku_chat,
        provider_config=object(), tts=FakeTts(), player=RecPlayer(),
        asr_key="", arbiter=arbiter, history_path=history_path, **kw,
    )
    return svc, mic_chat, danmaku_chat


def _evt(who, text, kind="chat"):
    return {
        "type": kind, "who": who, "text": text, "ts": 0.0,
        "user_id": "1", "native_id": f"n-{who}-{text}", "priority": 3,
    }


def _drain(svc):
    out = []
    while True:
        try:
            out.append(svc._sentences.get_nowait())
        except Exception:
            return out


def _wait_for_sentence(qapp, svc, timeout=3.0):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        got = _drain(svc)
        if got:
            return got
        qapp.processEvents()
        time.sleep(0.005)
    return _drain(svc)


def _stub_start(svc):
    svc._mic.start = lambda device_id=None: None
    svc._player.open = lambda *a, **k: None


# ---------------------------------------------------------------- C7 隔离


def test_danmaku_turn_uses_dedicated_chat_and_rid(qapp):
    clock = FakeClock()
    arb = InputArbiter(batch_window_ms=0, cooldown_ms=0, now_ms=clock)
    svc, mic_chat, dm_chat = make_service(arbiter=arb)

    svc._danmaku_queue.put(_evt("甲", "你好？"))
    svc._pump()

    assert len(dm_chat.sent) == 1
    assert mic_chat.sent == []
    rid, messages = dm_chat.sent[0]
    assert svc._turn_source == DANMAKU
    assert svc._danmaku_rid == rid
    assert messages[-1] == {"role": "user", "content": "观众弹幕背景：甲：你好？"}
    system = messages[0]["content"]
    assert system.startswith(DEFAULT_SYSTEM_PROMPT)
    assert DANMAKU_RULE in system

    # 两个假 chat 的 rid 都是 rid1（同名字符串）：主 chat 的 delta 不得串进弹幕回合
    mic_chat.delta.emit(rid, "麦的串话。")
    qapp.processEvents()
    dm_chat.delta.emit(rid, "弹幕回复。")
    got = _wait_for_sentence(qapp, svc)
    assert got == [(svc.generation, "弹幕回复。")]


def test_mic_final_routes_to_main_chat_and_isolates_stale_danmaku(qapp):
    clock = FakeClock()
    arb = InputArbiter(batch_window_ms=0, cooldown_ms=0, now_ms=clock)
    svc, mic_chat, dm_chat = make_service(arbiter=arb)
    svc._rearm_asr_async = lambda: None

    svc._danmaku_queue.put(_evt("甲", "主播在吗？"))
    svc._pump()
    assert len(dm_chat.sent) == 1
    old_dm_rid = dm_chat.sent[0][0]

    svc._on_final("我在")

    assert len(mic_chat.sent) == 1
    assert len(dm_chat.sent) == 1  # 麦回合不进弹幕 chat
    mic_rid, mic_msgs = mic_chat.sent[0]
    assert mic_msgs[-1] == {"role": "user", "content": "我在"}
    assert DANMAKU_RULE not in mic_msgs[0]["content"]
    assert dm_chat.stops >= 1  # 麦打断弹幕链路
    assert svc._turn_source == MIC
    assert svc._llm_rid == mic_rid
    assert svc._danmaku_rid is None
    assert arb.danmaku_active is False and arb.mic_active is True

    # 旧弹幕 chat 的迟到 delta（同 rid 字符串）不得串进麦回合
    dm_chat.delta.emit(old_dm_rid, "旧弹幕回答。")
    qapp.processEvents()
    mic_chat.delta.emit(mic_rid, "麦回复。")
    got = _wait_for_sentence(qapp, svc)
    assert got == [(svc.generation, "麦回复。")]


# ---------------------------------------------------------------- C12 语义


def test_mic_prompt_unchanged_and_mixed_reply_keeps_summary(qapp):
    clock = FakeClock()
    arb = InputArbiter(batch_window_ms=5000, cooldown_ms=0, now_ms=clock)
    svc, mic_chat, dm_chat = make_service(arbiter=arb)

    svc._danmaku_queue.put(_evt("甲", "吃了吗"))
    svc._pump()
    assert dm_chat.sent == []

    svc._on_final("主播在干嘛")
    assert len(mic_chat.sent) == 1
    messages = mic_chat.sent[0][1]
    assert messages[0] == {"role": "system", "content": DEFAULT_SYSTEM_PROMPT}
    assert messages[-1] == {
        "role": "user",
        "content": "主播在干嘛（顺带回应观众弹幕：甲：吃了吗）",
    }
    assert dm_chat.sent == []


def test_danmaku_history_uses_background_prefix(qapp):
    clock = FakeClock()
    arb = InputArbiter(batch_window_ms=0, cooldown_ms=0, now_ms=clock)
    svc, mic_chat, dm_chat = make_service(arbiter=arb)
    svc._danmaku_queue.put(_evt("乙", "点首歌", kind="superchat"))
    svc._pump()
    assert len(dm_chat.sent) == 1
    assert dm_chat.sent[0][1][-1] == {
        "role": "user", "content": "观众弹幕背景：乙：点首歌",
    }
    assert mic_chat.sent == []


# ---------------------------------------------------------------- 持久化


def test_commit_persists_context_atomically_in_background(
        qapp, tmp_path, monkeypatch):
    path = tmp_path / context.CONTEXT_FILE_NAME
    entered = threading.Event()
    release = threading.Event()
    orig_write = context.write_history

    def slow_write(target, history):
        entered.set()
        assert release.wait(5.0), "测试未放行慢写盘线程"
        orig_write(target, history)

    monkeypatch.setattr(context, "write_history", slow_write)
    svc, _, _ = make_service(history_path=path)
    svc._turn_user_text = "问一句"
    svc._spoken_text = "答一句。"
    t0 = time.perf_counter()
    try:
        svc._commit_turn()
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.5, f"解析/提交不应阻塞主线程（{elapsed:.3f}s）"
        assert entered.wait(3.0), "后台写盘线程未启动"
    finally:
        release.set()

    assert svc.flush_history(3.0) is True
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["history"] == [
        {"role": "user", "content": "问一句"},
        {"role": "assistant", "content": "答一句。"},
    ]
    assert isinstance(payload.get("updated_at"), str) and payload["updated_at"]
    assert sorted(p.name for p in tmp_path.iterdir()) == [context.CONTEXT_FILE_NAME]


def test_atomic_write_replaces_and_cleans_tmp(tmp_path, monkeypatch):
    path = tmp_path / context.CONTEXT_FILE_NAME
    real_replace = context.os.replace
    calls = []

    def spy_replace(src, dst):
        calls.append((src, dst))
        return real_replace(src, dst)

    monkeypatch.setattr(context.os, "replace", spy_replace)
    history = [{"role": "user", "content": "早"},
               {"role": "assistant", "content": "早呀"}]
    context.write_history(path, history)

    assert len(calls) == 1
    src, dst = calls[0]
    assert str(dst) == str(path)
    assert str(src) != str(path)
    assert sorted(p.name for p in tmp_path.iterdir()) == [context.CONTEXT_FILE_NAME]
    assert context.load_history(path, max_turns=10, max_chars=1000) == history


def test_write_failure_keeps_old_file_and_cleans_tmp(tmp_path, monkeypatch):
    path = tmp_path / context.CONTEXT_FILE_NAME
    old = [{"role": "user", "content": "旧"},
           {"role": "assistant", "content": "旧答"}]
    context.write_history(path, old)
    before = path.read_text(encoding="utf-8")

    def boom(src, dst):
        raise OSError("磁盘满")

    monkeypatch.setattr(context.os, "replace", boom)
    with pytest.raises(OSError):
        context.write_history(path, [{"role": "user", "content": "新"},
                                     {"role": "assistant", "content": "新答"}])

    assert path.read_text(encoding="utf-8") == before
    assert sorted(p.name for p in tmp_path.iterdir()) == [context.CONTEXT_FILE_NAME]


def test_restart_continues_from_persisted_history(qapp, tmp_path):
    path = tmp_path / context.CONTEXT_FILE_NAME
    svc1, _, _ = make_service(history_path=path)
    svc1._turn_user_text = "昨天聊的"
    svc1._spoken_text = "记得呀。"
    svc1._commit_turn()
    assert svc1.flush_history(3.0) is True
    _stub_start(svc1)
    svc1.stop()
    assert path.exists(), "stop 不清盘，保留上下文供重启续聊"
    assert svc1._history == []

    svc2, mic_chat2, _ = make_service(history_path=path)
    _stub_start(svc2)
    try:
        svc2.start()
        assert svc2._history == [
            {"role": "user", "content": "昨天聊的"},
            {"role": "assistant", "content": "记得呀。"},
        ]
        svc2._on_final("继续聊")
        messages = mic_chat2.sent[-1][1]
        assert messages[1:3] == svc2._history
        assert messages[-1] == {"role": "user", "content": "继续聊"}
    finally:
        _stub_start(svc2)
        svc2.stop()


def test_load_trims_to_window_budget(tmp_path):
    path = tmp_path / context.CONTEXT_FILE_NAME
    turns = []
    for i in range(4):
        turns.append({"role": "user", "content": f"问{i}"})
        turns.append({"role": "assistant", "content": f"答{i}"})
    context.write_history(path, turns)

    loaded = context.load_history(path, max_turns=2, max_chars=1000)
    assert loaded == turns[2 * 2:]

    long_turns = [
        {"role": "user", "content": "字" * 30},
        {"role": "assistant", "content": "字" * 30},
        {"role": "user", "content": "末" * 30},
        {"role": "assistant", "content": "尾" * 30},
    ]
    context.write_history(path, long_turns)
    trimmed = context.load_history(path, max_turns=10, max_chars=70)
    assert trimmed == long_turns[2:]
    assert sum(len(m["content"]) for m in trimmed) <= 70


def test_load_corrupt_or_missing_returns_empty(tmp_path):
    path = tmp_path / context.CONTEXT_FILE_NAME
    assert context.load_history(path, max_turns=12, max_chars=2000) == []
    path.write_text("{not json", encoding="utf-8")
    assert context.load_history(path, max_turns=12, max_chars=2000) == []
    path.write_text(json.dumps({"history": "bad"}), encoding="utf-8")
    assert context.load_history(path, max_turns=12, max_chars=2000) == []


def test_service_clear_history_clears_memory_and_disk(qapp, tmp_path):
    path = tmp_path / context.CONTEXT_FILE_NAME
    svc, _, _ = make_service(history_path=path)
    svc._turn_user_text = "问"
    svc._spoken_text = "答。"
    svc._commit_turn()
    assert svc.flush_history(3.0) is True
    assert context.load_history(path, max_turns=12, max_chars=2000) != []

    svc.clear_history()
    assert svc._history == []
    assert svc.flush_history(3.0) is True
    assert context.load_history(path, max_turns=12, max_chars=2000) == []
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["history"] == []
