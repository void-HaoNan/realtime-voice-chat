# -*- coding: utf-8 -*-
"""语音多轮上下文（BLUEPRINT §3.45，延迟首位）：滚动窗口成对裁剪、播出才入史、
打断提交已播部分、投机作废不入史、人设恒首位、组装 µs 级。
"""
import threading
import time

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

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
    def open_stream(self, text, plan=None):
        return TtsStream(StreamFormat(32000), [b"\x00\x01" * 1600])


class RecPlayer:
    sample_rate = 32000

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


def make_service(**kw):
    return VoiceChatService(chat_service=FakeChat(), provider_config=object(),
                            tts=FakeTts(), player=RecPlayer(), asr_key="", **kw)


def pump_until(svc, app, pred, timeout=3.0):
    t0 = time.perf_counter()
    while not pred() and time.perf_counter() - t0 < timeout:
        svc._pump()
        app.processEvents()
        time.sleep(0.005)
    return pred()


def test_messages_system_first_history_then_user(qapp):
    svc = make_service()
    svc._history = [{"role": "user", "content": "早"},
                    {"role": "assistant", "content": "嘿嘿早"}]
    svc._on_final("今天干嘛")
    msgs = svc._chat.sent[0][1]
    assert msgs[0]["role"] == "system"
    assert msgs[1:3] == svc._history
    assert msgs[-1]["role"] == "user"
    assert msgs[-1]["content"].startswith("今天干嘛")
    assert "<time_context>" in msgs[-1]["content"]


def test_window_trims_oldest_pairs_by_turns(qapp):
    svc = make_service(context_turns=2)
    for i in range(3):
        svc._turn_user_text = f"问{i}"
        svc._spoken_text = f"答{i}"
        svc._commit_turn()
    assert [m["content"] for m in svc._history] == ["问1", "答1", "问2", "答2"]


def test_window_trims_by_chars_keeps_pairs(qapp):
    svc = make_service(context_turns=10, context_chars=10)
    for i in range(3):
        svc._turn_user_text = f"问{i}"
        svc._spoken_text = f"答{i}"
        svc._commit_turn()
    assert len(svc._history) % 2 == 0
    assert sum(len(m["content"]) for m in svc._history) <= 10
    assert svc._history[-1]["content"] == "答2"


def test_natural_end_commits_spoken_text(qapp):
    svc = make_service()
    svc._on_final("你好")
    rid = svc._chat.sent[0][0]
    svc._on_delta(rid, "第一句。第二句。")
    svc._on_finished(rid, "第一句。第二句。")
    svc._play_stop.clear()
    t = threading.Thread(target=svc._play_loop, daemon=True)
    t.start()
    try:
        assert pump_until(svc, qapp, lambda: len(svc._history) == 2)
        assert svc._history[0] == {"role": "user", "content": "你好"}
        assert svc._history[1] == {"role": "assistant", "content": "第一句。第二句。"}
    finally:
        svc._play_stop.set()
        svc._sentences.put(None)
        t.join(3.0)


def test_interrupt_commits_only_spoken_part(qapp):
    class SlowTts:
        def __init__(self):
            self.gate = threading.Event()

        def open_stream(self, text, plan=None):
            def chunks():
                yield b"\x00\x01" * 1600
                self.gate.wait(3.0)
                yield b"\x00\x01" * 1600
            return TtsStream(StreamFormat(32000), chunks())

    tts = SlowTts()
    svc = VoiceChatService(chat_service=FakeChat(), provider_config=object(),
                           tts=tts, player=RecPlayer(), asr_key="")
    svc._on_final("讲个长的")
    rid = svc._chat.sent[0][0]
    svc._on_delta(rid, "第一段。第二段。")
    svc._on_finished(rid, "第一段。第二段。")
    svc._play_stop.clear()
    t = threading.Thread(target=svc._play_loop, daemon=True)
    t.start()
    try:
        assert pump_until(svc, qapp, lambda: svc._spoken_text != "")
        svc._interrupt_playback()
        tts.gate.set()
        assert svc._history[0]["content"] == "讲个长的"
        assert svc._history[1]["content"] == "第一段。"  # 没播完的不算说过
    finally:
        svc._play_stop.set()
        svc._sentences.put(None)
        t.join(3.0)


def test_speculative_invalidation_not_committed(qapp):
    svc = make_service()
    svc._latest_partial = "你好"
    svc._on_endpoint("probable_end")
    rid = svc._chat.sent[0][0]
    svc._on_delta(rid, "回答。")
    svc._on_endpoint("speech_resume")  # 投机作废
    assert svc._history == []
    assert svc._spoken_text == ""


def test_stop_clears_window(qapp):
    svc = make_service()
    svc._history = [{"role": "user", "content": "x"}]
    svc.stop()
    assert svc._history == []


def test_assembly_latency_microsecond_scale(qapp):
    svc = make_service()
    svc._history = [{"role": r, "content": "字" * 160}
                    for r in ("user", "assistant") for _ in range(6)]
    n = 2000
    t0 = time.perf_counter()
    for _ in range(n):
        svc._build_messages("新一轮问题")
    us = (time.perf_counter() - t0) / n * 1e6
    assert us < 100, f"上下文组装 {us:.1f}µs 超预算"


def test_trim_history_single_over_budget_message_fits():
    from realtime_voice_chat.context import trim_history

    trimmed = trim_history([{"role": "assistant", "content": "字" * 50}], 10, 10)
    assert sum(len(m["content"]) for m in trimmed) <= 10
    assert trimmed == [{"role": "assistant", "content": "字" * 10}]

    assert trim_history([{"role": "user", "content": "字" * 50}], 10, 0) == []
    assert trim_history([{"role": "user", "content": "字"}], 0, 100) == []


def test_history_writer_flush_reports_write_failure(tmp_path, monkeypatch):
    from realtime_voice_chat import context

    def boom(_path, _history):
        raise OSError("磁盘满")

    monkeypatch.setattr(context, "write_history", boom)
    writer = context.HistoryWriter(tmp_path / context.CONTEXT_FILE_NAME)
    try:
        assert writer.submit([{"role": "user", "content": "问"}]) is True
        assert writer.flush(timeout=3.0) is False
        assert isinstance(writer.last_error, OSError)
    finally:
        writer.close(timeout=3.0)


def test_history_writer_close_joins_writer_thread(tmp_path, monkeypatch):
    from realtime_voice_chat import context

    entered = threading.Event()
    release = threading.Event()
    orig_write = context.write_history

    def slow_write(path, history):
        entered.set()
        assert release.wait(5.0)
        orig_write(path, history)

    monkeypatch.setattr(context, "write_history", slow_write)
    writer = context.HistoryWriter(tmp_path / context.CONTEXT_FILE_NAME)
    assert writer.submit([{"role": "user", "content": "问"},
                          {"role": "assistant", "content": "答"}]) is True
    assert entered.wait(3.0)
    thread = writer._thread
    result = []
    closer = threading.Thread(target=lambda: result.append(writer.close(timeout=3.0)))
    closer.start()
    release.set()
    closer.join(5.0)
    assert result == [True]
    assert thread is not None and not thread.is_alive(), "close 必须等后台线程真正退出"
    assert context.load_history(writer.path, max_turns=10, max_chars=100) == [
        {"role": "user", "content": "问"},
        {"role": "assistant", "content": "答"},
    ]
