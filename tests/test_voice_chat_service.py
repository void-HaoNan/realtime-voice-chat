# -*- coding: utf-8 -*-
"""VoiceChatService 编排逻辑：C1 时序/分句缓冲/generation/推测重发（offscreen，无硬件网络）。"""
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


def test_final_sends_llm_with_system_and_user(qapp):
    svc, chat, _, _ = make_service()
    svc._on_final("你好")
    assert len(chat.sent) == 1
    rid, messages = chat.sent[0]
    assert messages[0]["role"] == "system"
    assert messages[-1] == {"role": "user", "content": "你好"}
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
    assert chat.sent[1][1][-1]["content"] == "你好世界"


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
    assert tts.asked == []  # 未确认，门控扣住不合成
    svc._on_final("你好")  # 全等→放行
    t0 = time.perf_counter()
    while not tts.asked and time.perf_counter() - t0 < 3.0:
        time.sleep(0.01)
    assert tts.asked == ["你好呀。"]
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