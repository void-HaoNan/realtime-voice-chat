# -*- coding: utf-8 -*-
"""弹幕接入主链路：DanmakuSource 队列 → InputArbiter → VoiceChatService LLM/打断。

行为按 ARCHITECTURE-DIRECTION §6 定稿：
- 弹幕批窗口到点出回合，合并文本交给现有 LLM 链路；
- 麦克风绝对优先：麦提交取消在跑弹幕回合（cancel→打断编排）；
- 混合回复：麦到达带走未消费弹幕拼进用户话，总结即消费；
- 冷却内不出第二回合；enter/follow/gift 等只计数不入仲裁；
- 启停随服务，stop 幂等；无 arbiter 时旧行为不变。
"""
import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from realtime_voice_chat.arbiter import DANMAKU, MIC, InputArbiter
from realtime_voice_chat.service import VoiceChatService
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

    def send(self, messages, config, request_id=None):
        rid = f"rid{len(self.sent) + 1}"
        self.sent.append((rid, messages))
        return rid

    def stop(self):
        self.stops += 1


class FakeTts:
    def open_stream(self, text, plan=None):
        return TtsStream(StreamFormat(32000), [b"\x00\x01" * 1600])


class RecPlayer:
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


def make_service(arbiter=None, danmaku_source=None, danmaku_cfg=None):
    chat = FakeChat()
    tts = FakeTts()
    player = RecPlayer()
    svc = VoiceChatService(
        chat_service=chat, provider_config=object(), tts=tts, player=player,
        asr_key="", arbiter=arbiter, danmaku_source=danmaku_source,
        danmaku_cfg=danmaku_cfg,
    )
    return svc, chat, tts, player


def _evt(who, text, kind="chat", uid="1"):
    return {
        "type": kind, "who": who, "text": text, "ts": 0.0,
        "user_id": uid, "native_id": f"n-{who}-{text}", "priority": 3,
    }


# ---------------------------------------------------------------- 弹幕批回合


def test_danmaku_batch_window_emits_turn_to_llm(qapp):
    clock = FakeClock()
    arb = InputArbiter(batch_window_ms=1000, cooldown_ms=0, now_ms=clock)
    svc, chat, _, _ = make_service(arb)

    svc._danmaku_queue.put(_evt("甲", "你好？"))
    svc._danmaku_queue.put(_evt("乙", "在吗？"))
    svc._pump()
    assert chat.sent == []  # 批窗口未满，只在仲裁器缓冲

    clock.advance(999)
    svc._pump()
    assert chat.sent == []

    clock.advance(1)
    svc._pump()
    assert len(chat.sent) == 1
    assert chat.sent[0][1][-1] == {
        "role": "user", "content": "观众弹幕背景：甲：你好？；乙：在吗？",
    }
    assert svc._turn_source == DANMAKU
    assert svc._danmaku_turn is not None
    assert svc._danmaku_turn.source == DANMAKU
    assert arb.danmaku_active is True


def test_superchat_enters_arbiter(qapp):
    clock = FakeClock()
    arb = InputArbiter(batch_window_ms=0, cooldown_ms=0, now_ms=clock)
    svc, chat, _, _ = make_service(arb)
    svc._danmaku_queue.put(_evt("土豪", "点首歌", kind="superchat"))
    svc._pump()
    assert len(chat.sent) == 1
    assert chat.sent[0][1][-1]["content"] == "观众弹幕背景：土豪：点首歌"


# ---------------------------------------------------------------- 麦绝对优先 / 打断


def test_mic_cancels_running_danmaku_via_interrupt(qapp):
    clock = FakeClock()
    arb = InputArbiter(batch_window_ms=0, cooldown_ms=0, now_ms=clock)
    svc, chat, _, player = make_service(arb)
    svc._rearm_asr_async = lambda: None  # 不打真 ASR 网络

    svc._danmaku_queue.put(_evt("甲", "主播在吗？"))
    svc._pump()
    assert len(chat.sent) == 1
    danmaku_turn = svc._danmaku_turn
    assert danmaku_turn is not None
    gen_before = svc.generation

    svc._on_final("我在")

    # cancel 钩子 → _interrupt_playback 编排证据：chat.stop + player.reset + gen++
    assert danmaku_turn.cancelled is True
    assert player.resets >= 1
    assert chat.stops >= 1
    assert svc.generation > gen_before
    assert arb.danmaku_active is False
    assert arb.mic_active is True
    assert svc._turn_source == MIC
    assert len(chat.sent) == 2
    assert chat.sent[-1][1][-1]["content"] == "我在"


def test_mic_merges_unconsumed_danmaku_into_prompt(qapp):
    clock = FakeClock()
    arb = InputArbiter(batch_window_ms=5000, cooldown_ms=0, now_ms=clock)
    svc, chat, _, _ = make_service(arb)

    svc._danmaku_queue.put(_evt("甲", "吃了吗"))
    svc._danmaku_queue.put(_evt("乙", "在吗"))
    svc._pump()
    assert chat.sent == []
    assert len(arb.pending) == 2

    svc._on_final("主播在干嘛")
    assert chat.sent[-1][1][-1]["content"] == (
        "主播在干嘛（顺带回应观众弹幕：甲：吃了吗；乙：在吗）"
    )
    assert arb.pending == ()  # 总结即消费
    assert svc._turn_source == MIC

    clock.advance(10_000)
    svc._pump()
    assert len(chat.sent) == 1  # 已消费弹幕不再独立触发


# ---------------------------------------------------------------- 冷却 / 事件筛选


def test_cooldown_blocks_second_danmaku_turn(qapp):
    clock = FakeClock()
    arb = InputArbiter(batch_window_ms=0, cooldown_ms=5000, now_ms=clock)
    svc, chat, _, _ = make_service(arb)

    svc._danmaku_queue.put(_evt("甲", "第一问？"))
    svc._pump()
    assert len(chat.sent) == 1
    # 模拟本轮自然播完：done 收尾释放仲裁回合
    svc._inbox.put(("done", svc.generation))
    svc._pump()
    assert arb.danmaku_active is False

    clock.advance(1000)
    svc._danmaku_queue.put(_evt("乙", "第二问？"))
    svc._pump()
    assert len(chat.sent) == 1  # 冷却内不出第二回合
    clock.advance(3999)  # t=4999
    svc._pump()
    assert len(chat.sent) == 1
    clock.advance(1)  # t=5000 冷却到点
    svc._pump()
    assert len(chat.sent) == 2
    assert chat.sent[-1][1][-1]["content"] == "观众弹幕背景：乙：第二问？"


def test_enter_follow_gift_counted_not_arbitrated(qapp):
    clock = FakeClock()
    arb = InputArbiter(batch_window_ms=0, cooldown_ms=0, now_ms=clock)
    svc, chat, _, _ = make_service(arb)
    calls = []
    orig_submit = arb.submit

    def spy(source, text, meta=None):
        calls.append((source, text))
        return orig_submit(source, text, meta)

    arb.submit = spy
    for kind, who in (("enter", "路人"), ("follow", "粉丝"),
                      ("gift", "土豪"), ("guard", "舰长")):
        svc._danmaku_queue.put(_evt(who, "", kind=kind))
    svc._pump()
    clock.advance(5000)
    svc._pump()

    assert calls == []
    assert chat.sent == []
    assert arb.pending == ()
    for kind in ("enter", "follow", "gift", "guard"):
        assert svc._danmaku_counts[kind] == 1


# ---------------------------------------------------------------- 历史 / 启停 / 兼容


def test_danmaku_turn_commits_history(qapp):
    clock = FakeClock()
    arb = InputArbiter(batch_window_ms=0, cooldown_ms=0, now_ms=clock)
    svc, chat, _, _ = make_service(arb)
    svc._danmaku_queue.put(_evt("甲", "问个问题？"))
    svc._pump()
    assert svc._turn_source == DANMAKU
    svc._spoken_text = "答一下。"
    svc._inbox.put(("done", svc.generation))
    svc._pump()
    assert svc._history[-2] == {
        "role": "user", "content": "观众弹幕背景：甲：问个问题？",
    }
    assert svc._history[-1] == {"role": "assistant", "content": "答一下。"}


class FakeDanmakuSource:
    def __init__(self):
        self.starts = []
        self.stops = 0

    def start(self, cfg=None):
        self.starts.append(cfg)

    def stop(self):
        self.stops += 1


def test_start_stop_manages_danmaku_source_idempotently(qapp):
    clock = FakeClock()
    arb = InputArbiter(now_ms=clock)
    src = FakeDanmakuSource()
    cfg = {"room_id": 1234, "platform": "bili", "cookie": ""}
    svc, _, _, _ = make_service(arb, src, cfg)
    svc._mic.start = lambda device_id=None: None  # 不打真设备

    svc.start()
    assert src.starts == [cfg]
    svc.stop()
    svc.stop()
    assert src.stops == 1


def test_without_arbiter_legacy_behavior_unchanged(qapp):
    svc, chat, _, _ = make_service()
    svc._danmaku_queue.put(_evt("甲", "旧弹幕"))
    svc._pump()
    assert chat.sent == []  # 无 arbiter：事件只被排空/计数，不进 LLM

    svc._on_final("你好")
    assert len(chat.sent) == 1
    assert chat.sent[0][1][-1]["content"] == "你好"
    assert svc._turn_source == MIC


def test_stop_drains_pending_danmaku_queue_before_restart(qapp):
    clock = FakeClock()
    arb = InputArbiter(batch_window_ms=0, cooldown_ms=0, now_ms=clock)
    svc, chat, _, _ = make_service(arb)
    svc._mic.start = lambda device_id=None: None
    svc._danmaku_queue.put(_evt("甲", "旧弹幕？"))
    svc.stop()
    assert svc._danmaku_queue.empty()

    svc.start()
    svc._pump()
    assert chat.sent == []
    svc.stop()
