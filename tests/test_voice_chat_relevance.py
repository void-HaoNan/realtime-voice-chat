# -*- coding: utf-8 -*-
"""相关性筛选 + 礼物深解 + gift/guard 入仲裁（审计阻塞项 3/7）。

行为按 ARCHITECTURE-DIRECTION §6 定稿：弹幕只回提问/互动/礼物/醒目留言，
水弹幕不逐条回（默认 min_relevance=0.3）。
"""
import base64

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from realtime_voice_chat.arbiter import DANMAKU, InputArbiter
from realtime_voice_chat.danmaku_source import extract_events
from realtime_voice_chat.relevance import DEFAULT_MIN_RELEVANCE, rule_scorer
from realtime_voice_chat.service import VoiceChatService
from realtime_voice_chat.tts import StreamFormat, TtsStream


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


# ---------------------------------------------------------------- 规则表

WATER_SAMPLES = ("8.5", "海参！", "海参！！！！！！", "666", "2333", "888888",
                 "。。。", "？？？", "😀😀", "[doge]", "卧槽", "哈哈哈哈哈", "好")


@pytest.mark.parametrize("text", WATER_SAMPLES)
def test_water_danmaku_scores_below_default_threshold(text):
    score = rule_scorer(text, {"type": "chat", "who": "观众"})
    assert 0.0 <= score < DEFAULT_MIN_RELEVANCE


@pytest.mark.parametrize("text", (
    "主播现在在干嘛？",
    "这个怎么弄？",
    "能不能带上我",
    "会不会被封",
    "在吗",
    "吃了吗",
    "这波什么水平?",
    "为什么不出暴击",
    "点歌 晴天",
))
def test_questions_and_interactions_pass_default_threshold(text):
    assert rule_scorer(text, {"type": "chat"}) >= DEFAULT_MIN_RELEVANCE


@pytest.mark.parametrize("text", (
    "主播好厉害",
    "up加油",
    "up主牛",
    "点首歌",
    "想连麦",
    "求抽我",
    "福利来了",
))
def test_interaction_words_score_medium_high(text):
    score = rule_scorer(text, {"type": "chat"})
    assert score >= DEFAULT_MIN_RELEVANCE
    assert score < 1.0


@pytest.mark.parametrize("kind", ("gift", "guard", "superchat"))
def test_gift_superchat_types_score_full_even_with_water_text(kind):
    assert rule_scorer("8.5", {"type": kind, "who": "土豪"}) == 1.0
    assert rule_scorer("", {"kind": kind}) == 1.0
    assert rule_scorer("8.5", {"type": "gift", "who": "土豪", "gift": "小心心"}) == 1.0


def test_neutral_declarative_chat_is_filtered():
    assert rule_scorer("女警来个死舞直接一打五了", {"type": "chat"}) < DEFAULT_MIN_RELEVANCE


# ---------------------------------------------------------------- 仲裁器 set_relevance

class FakeClock:
    def __init__(self, start: float = 0.0):
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, ms: float) -> None:
        self.now += float(ms)


def test_arbiter_set_relevance_filters_water_and_passes_questions():
    clock = FakeClock()
    # 旧契约：默认放行
    arb = InputArbiter(batch_window_ms=0, cooldown_ms=0, now_ms=clock)
    assert arb.submit(DANMAKU, "8.5", {"type": "chat", "who": "甲"}) is not None
    arb.finish(arb._danmaku_turn)

    arb2 = InputArbiter(batch_window_ms=0, cooldown_ms=0, now_ms=clock,
                        relevance=lambda text, meta: 1.0)
    arb2.set_relevance(rule_scorer, DEFAULT_MIN_RELEVANCE)
    assert arb2.submit(DANMAKU, "8.5", {"type": "chat", "who": "甲"}) is None
    assert arb2.submit(DANMAKU, "海参！", {"type": "chat", "who": "乙"}) is None
    assert arb2.submit(DANMAKU, "666", {"type": "chat", "who": "丙"}) is None
    assert arb2.pending == ()
    turn = arb2.submit(DANMAKU, "主播这波怎么评价？", {"type": "chat", "who": "丁"})
    assert turn is not None
    assert turn.text == "主播这波怎么评价？"


def test_arbiter_threshold_is_adjustable():
    clock = FakeClock()
    # 构造 min_relevance=0：默认放行；set_relevance 调到 0.3 后水弹幕被滤
    arb = InputArbiter(batch_window_ms=0, cooldown_ms=0, now_ms=clock,
                       min_relevance=0.0, relevance=rule_scorer)
    arb.set_relevance(rule_scorer, 0.3)
    assert arb.submit(DANMAKU, "8.5", {"type": "chat"}) is None
    arb.set_relevance(rule_scorer, 0.0)
    turn = arb.submit(DANMAKU, "8.5", {"type": "chat"})
    assert turn is not None


# ---------------------------------------------------------------- B站礼物深解

def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        b = value & 0x7F
        value >>= 7
        if value:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _pb_varint(field: int, value: int) -> bytes:
    return _varint((field << 3) | 0) + _varint(value)


def _pb_bytes(field: int, payload: bytes) -> bytes:
    return _varint((field << 3) | 2) + _varint(len(payload)) + payload


def _gift_pb(nickname="土豪", gift_name="小心心", count=5, uid=12345,
             gift_field=6) -> bytes:
    gift_block = b"".join([
        _pb_varint(1, 1001),
        _pb_bytes(2, gift_name.encode("utf-8")),
        _pb_varint(3, count),
        _pb_varint(5, 100),
    ])
    return b"".join([
        _pb_varint(1, uid),
        _pb_bytes(2, nickname.encode("utf-8")),
        _pb_bytes(gift_field, gift_block),
    ])


def test_send_gift_v2_pb_deep_decode():
    raw = base64.b64encode(_gift_pb()).decode("ascii")
    msg = {"cmd": "SEND_GIFT_V2",
           "data": {"message_id": "g1", "data": {"pb": raw}}}
    evts = extract_events(msg, ts=1.0)
    assert len(evts) == 1
    evt = evts[0]
    assert evt["type"] == "gift"
    assert evt["who"] == "土豪"
    assert evt["gift"] == "小心心"
    assert evt["count"] == 5
    assert evt["user_id"] == "12345"
    assert evt["text"] == "土豪 送了 小心心×5"
    assert evt["priority"] == 4
    assert evt["native_id"] == "g1"


def test_send_gift_v2_gift_block_at_field_10():
    raw = base64.b64encode(_gift_pb(gift_name="人气票", count=2, gift_field=10)).decode("ascii")
    evts = extract_events({"cmd": "SEND_GIFT_V2", "data": {"data": {"pb": raw}}})
    assert evts[0]["gift"] == "人气票"
    assert evts[0]["count"] == 2
    assert evts[0]["text"] == "土豪 送了 人气票×2"


def test_send_gift_v2_bad_pb_degrades_to_type_event():
    for body in ({"pb": "!!!not-base64!!!"},
                 {"pb": base64.b64encode(b"\xff\xff\xff").decode("ascii")},
                 {}):
        evts = extract_events({"cmd": "SEND_GIFT_V2", "data": {"message_id": "g9", "data": body}})
        assert len(evts) == 1
        assert evts[0]["type"] == "gift"
        assert evts[0]["priority"] == 4
        assert evts[0]["native_id"] == "g9"


def test_guard_buy_decodes_guard_name():
    msg = {"cmd": "GUARD_BUY", "data": {"message_id": "b1", "data": {
        "username": "舰长观众", "guard_level": 3, "num": 1, "uid": 99}}}
    evts = extract_events(msg, ts=2.0)
    assert len(evts) == 1
    evt = evts[0]
    assert evt["type"] == "guard"
    assert evt["who"] == "舰长观众"
    assert evt["gift"] == "舰长"
    assert evt["count"] == 1
    assert evt["text"] == "舰长观众 送了 舰长×1"
    assert evt["priority"] == 4
    assert evt["native_id"] == "b1"

    admiral = extract_events({"cmd": "GUARD_BUY", "data": {"data": {
        "username": "大佬", "guard_level": 1, "num": 1, "uid": 7}}})
    assert admiral[0]["gift"] == "总督"
    assert admiral[0]["text"] == "大佬 送了 总督×1"

    degraded = extract_events({"cmd": "GUARD_BUY", "data": {"message_id": "b2"}})
    assert len(degraded) == 1
    assert degraded[0]["type"] == "guard"
    assert degraded[0]["text"] == ""


# ---------------------------------------------------------------- service 路由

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


def _make_service(arbiter):
    chat = FakeChat()
    svc = VoiceChatService(
        chat_service=chat, provider_config=object(), tts=FakeTts(),
        player=RecPlayer(), asr_key="", arbiter=arbiter,
    )
    return svc, chat


def _evt(who, text, kind="chat", **extra):
    evt = {
        "type": kind, "who": who, "text": text, "ts": 0.0,
        "user_id": "1", "native_id": f"n-{who}-{text}-{kind}", "priority": 3,
    }
    evt.update(extra)
    return evt


def test_service_installs_rule_scorer_over_arbiter_default(qapp):
    clock = FakeClock()
    arb = InputArbiter(batch_window_ms=0, cooldown_ms=0, now_ms=clock,
                       relevance=lambda text, meta: 1.0)
    svc, chat = _make_service(arb)
    assert arb._relevance is rule_scorer
    assert arb._min_relevance == DEFAULT_MIN_RELEVANCE

    svc._danmaku_queue.put(_evt("甲", "8.5"))
    svc._danmaku_queue.put(_evt("乙", "海参！"))
    svc._danmaku_queue.put(_evt("丙", "666"))
    svc._pump()
    assert chat.sent == []
    assert arb.pending == ()

    svc._danmaku_queue.put(_evt("丁", "主播这波怎么说？"))
    svc._pump()
    assert len(chat.sent) == 1
    assert chat.sent[0][1][-1]["content"] == "观众弹幕背景：丁：主播这波怎么说？"


def test_service_routes_gift_guard_superchat_into_arbiter(qapp):
    clock = FakeClock()
    arb = InputArbiter(batch_window_ms=0, cooldown_ms=0, now_ms=clock)
    svc, chat = _make_service(arb)

    svc._danmaku_queue.put(_evt("土豪", "", kind="gift", gift="小心心", count=3))
    svc._pump()
    assert len(chat.sent) == 1
    assert chat.sent[0][1][-1]["content"] == "观众弹幕背景：土豪：土豪 送了 小心心×3"

    svc._inbox.put(("done", svc.generation))
    svc._pump()
    svc._danmaku_queue.put(_evt("舰长观众", "", kind="guard", gift="舰长", count=1))
    svc._pump()
    assert len(chat.sent) == 2
    assert chat.sent[-1][1][-1]["content"] == "观众弹幕背景：舰长观众：舰长观众 送了 舰长×1"

    svc._inbox.put(("done", svc.generation))
    svc._pump()
    svc._danmaku_queue.put(_evt("土豪", "点首歌", kind="superchat"))
    svc._pump()
    assert len(chat.sent) == 3
    assert chat.sent[-1][1][-1]["content"] == "观众弹幕背景：土豪：点首歌"


def test_service_enter_follow_share_counted_not_arbitrated(qapp):
    clock = FakeClock()
    arb = InputArbiter(batch_window_ms=0, cooldown_ms=0, now_ms=clock)
    svc, chat = _make_service(arb)
    calls = []
    orig_submit = arb.submit

    def spy(source, text, meta=None):
        calls.append((source, text))
        return orig_submit(source, text, meta)

    arb.submit = spy
    for kind, who in (("enter", "路人"), ("follow", "粉丝"), ("share", "分享者")):
        svc._danmaku_queue.put(_evt(who, "", kind=kind))
    svc._pump()
    assert calls == []
    assert chat.sent == []
    for kind in ("enter", "follow", "share"):
        assert svc._danmaku_counts[kind] == 1
