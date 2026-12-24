# -*- coding: utf-8 -*-
"""通用外部回合接线 + 语音上下文持久化。

- 外部回合经单一 ChatService 与 generation/rid 隔离，不再需要独立弹幕 chat；
- 外部 prompt 带不可信定界包装 + system 约束，麦回合与混合回复保持原语义；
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
from realtime_voice_chat.arbiter import (
    EXTERNAL_UNTRUSTED_RULE,
    MIC,
    TurnArbiter,
    TurnProposal,
)
from realtime_voice_chat.service import DEFAULT_SYSTEM_PROMPT, VoiceChatService
from realtime_voice_chat.tts import StreamFormat, TtsStream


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


def make_service(*, arbiter=None, history_path=None, **kw):
    chat = FakeChat()
    svc = VoiceChatService(
        chat_service=chat, provider_config=object(), tts=FakeTts(),
        player=RecPlayer(), asr_key="", arbiter=arbiter,
        history_path=history_path, **kw,
    )
    return svc, chat


def _proposal(text="你好？", *, source="plugin", tier=2, **kw):
    return TurnProposal(source=source, tier=tier, text=text, **kw)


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


# ---------------------------------------------------------------- 通用外部回合


def test_external_turn_uses_single_chat_untrusted_rule_and_rid(qapp):
    clock = FakeClock()
    arb = TurnArbiter(now_ms=clock)
    svc, chat = make_service(arbiter=arb)

    svc.submit_external(_proposal("你好？", source="plugin"))
    svc._pump()

    assert len(chat.sent) == 1
    rid, messages = chat.sent[0]
    assert svc._turn_source == "plugin"
    assert svc._llm_rid == rid
    assert "<external_content" in messages[-1]["content"]
    assert "你好" in messages[-1]["content"]
    system = messages[0]["content"]
    assert system.startswith(DEFAULT_SYSTEM_PROMPT)
    assert EXTERNAL_UNTRUSTED_RULE in system

    chat.delta.emit(rid, "外部回复。")
    got = _wait_for_sentence(qapp, svc)
    assert got == [(svc.generation, "外部回复。")]


def test_mic_final_cancels_external_and_isolates_stale_rid(qapp):
    clock = FakeClock()
    arb = TurnArbiter(now_ms=clock)
    svc, chat = make_service(arbiter=arb)
    svc._rearm_asr_async = lambda: None

    svc.submit_external(_proposal("外部在吗？", source="plugin"))
    svc._pump()
    assert len(chat.sent) == 1
    old_ext_rid = chat.sent[0][0]

    svc._on_final("我在")

    assert len(chat.sent) == 2
    mic_rid, mic_msgs = chat.sent[-1]
    assert mic_msgs[-1]["role"] == "user"
    assert mic_msgs[-1]["content"].startswith("我在")
    assert EXTERNAL_UNTRUSTED_RULE not in mic_msgs[0]["content"]
    assert chat.stops >= 1  # 麦打断外部链路
    assert svc._turn_source == MIC
    assert svc._llm_rid == mic_rid
    assert arb.external_active is False and arb.mic_active is True

    # 旧外部 rid 的迟到 delta 不得串进麦回合
    chat.delta.emit(old_ext_rid, "旧外部回答。")
    qapp.processEvents()
    chat.delta.emit(mic_rid, "麦回复。")
    got = _wait_for_sentence(qapp, svc)
    assert got == [(svc.generation, "麦回复。")]


def test_mic_prompt_unchanged_and_mixed_reply_keeps_summary(qapp):
    clock = FakeClock()
    arb = TurnArbiter(now_ms=clock)
    svc, chat = make_service(arbiter=arb)

    # 麦回合进行中到达的外部输入只进 pending
    mic_turn = arb.submit(MIC, "占位", {})
    svc._active_turn = mic_turn
    svc.submit_external(_proposal("吃了吗", source="plugin"))
    svc._pump()
    assert chat.sent == []
    assert len(arb.pending) == 1
    arb.finish(mic_turn)
    svc._active_turn = None

    svc._on_final("主播在干嘛")
    assert len(chat.sent) == 1
    messages = chat.sent[0][1]
    assert messages[0]["role"] == "system"
    assert messages[0]["content"].startswith(DEFAULT_SYSTEM_PROMPT)
    assert EXTERNAL_UNTRUSTED_RULE in messages[0]["content"]
    assert messages[-1]["role"] == "user"
    assert messages[-1]["content"].startswith("主播在干嘛")
    assert "顺带回应外部消息" in messages[-1]["content"]
    assert "吃了吗" in messages[-1]["content"]


def test_external_history_uses_wrapped_prompt_and_external_trust(qapp):
    clock = FakeClock()
    arb = TurnArbiter(now_ms=clock)
    svc, chat = make_service(arbiter=arb)
    svc.submit_external(_proposal("问个问题", source="plugin"))
    svc._pump()
    rid, messages = chat.sent[0]
    assert "<external_content" in messages[-1]["content"]
    svc._spoken_text = "答一下。"
    svc._inbox.put(("done", svc.generation))
    svc._pump()
    assert svc._history[-2]["role"] == "user"
    assert "<external_content" in svc._history[-2]["content"]
    assert svc._history[-2]["source"] == "plugin"
    assert svc._history[-2]["trust"] == "external"
    assert svc._history[-1] == {"role": "assistant", "content": "答一下。"}
    assert svc._history[-1]["trust"] == "external"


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
    svc, _ = make_service(history_path=path)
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
    assert [
        {"role": m["role"], "content": m["content"]}
        for m in payload["history"]
    ] == [
        {"role": "user", "content": "问一句"},
        {"role": "assistant", "content": "答一句。"},
    ]
    for entry in payload["history"]:
        assert entry["source"] == "mic"
        assert entry["trust"] == "user"
        assert isinstance(entry["created_at"], float)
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
    svc1, _ = make_service(history_path=path)
    svc1._turn_user_text = "昨天聊的"
    svc1._spoken_text = "记得呀。"
    svc1._commit_turn()
    assert svc1.flush_history(3.0) is True
    _stub_start(svc1)
    svc1.stop()
    assert path.exists(), "stop 不清盘，保留上下文供重启续聊"
    assert svc1._history == []

    svc2, chat2 = make_service(history_path=path)
    _stub_start(svc2)
    try:
        svc2.start()
        assert svc2._history == [
            {"role": "user", "content": "昨天聊的"},
            {"role": "assistant", "content": "记得呀。"},
        ]
        svc2._on_final("继续聊")
        messages = chat2.sent[-1][1]
        assert [m["role"] for m in messages[1:3]] == ["user", "assistant"]
        assert messages[1]["content"].startswith("[")
        assert messages[1]["content"].endswith("昨天聊的")
        assert messages[2]["content"].endswith("记得呀。")
        assert messages[-1]["role"] == "user"
        assert messages[-1]["content"].startswith("继续聊")
        assert "<time_context>" in messages[-1]["content"]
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
    svc, _ = make_service(history_path=path)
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
