# -*- coding: utf-8 -*-
"""输入仲裁器用例（纯逻辑，无 Qt/网络/硬件；时钟注入，不赌真实时间）。

行为规则按 ARCHITECTURE-DIRECTION §6 定稿：
麦绝对优先 / 麦打断弹幕 / 混合回复（未消费弹幕随麦回复总结即消费）/
弹幕批处理窗口聚合去重 / 冷却限流 / 相关性阈值注入。
"""
import pytest

from realtime_voice_chat.arbiter import DANMAKU, MIC, InputArbiter


class FakeClock:
    """注入时钟（毫秒）；测试通过 advance 推进，结果完全确定。"""

    def __init__(self, start: float = 0.0):
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, ms: float) -> None:
        self.now += float(ms)


def _arb(clock: FakeClock, **kwargs) -> InputArbiter:
    kwargs.setdefault("now_ms", clock)
    return InputArbiter(**kwargs)


# ---- 契约与麦优先 ----

def test_contract_source_strings():
    assert MIC == "mic"
    assert DANMAKU == "danmaku"


def test_mic_submit_returns_turn_with_text_and_meta():
    clock = FakeClock()
    arb = _arb(clock)
    turn = arb.submit(MIC, "  你好  ", {"utterance": 1})
    assert turn is not None
    assert turn.source == MIC
    assert turn.text == "你好"
    assert turn.meta == {"utterance": 1}
    assert turn.items == ()
    assert arb.mic_active is True


def test_mic_cancels_running_danmaku_via_injected_hook():
    clock = FakeClock()
    cancelled = []
    arb = _arb(clock, batch_window_ms=0, cooldown_ms=0, cancel=cancelled.append)

    danmaku_turn = arb.submit(DANMAKU, "主播在吗", {"who": "甲"})
    assert danmaku_turn is not None
    assert danmaku_turn.cancelled is False

    mic_turn = arb.submit(MIC, "我在", {})
    assert mic_turn.source == MIC
    assert cancelled == [danmaku_turn]
    assert danmaku_turn.cancelled is True
    assert arb.danmaku_active is False


def test_cancel_hook_is_optional():
    clock = FakeClock()
    arb = _arb(clock, batch_window_ms=0, cooldown_ms=0)
    assert arb.submit(DANMAKU, "在吗", {}) is not None
    assert arb.submit(MIC, "在", {}).source == MIC


def test_unknown_source_is_rejected():
    arb = _arb(FakeClock())
    with pytest.raises(ValueError):
        arb.submit("system", "你好", {})


# ---- 混合回复：未消费弹幕被麦总结即消费 ----

def test_mic_turn_carries_pending_danmaku_and_consumes_them():
    clock = FakeClock()
    arb = _arb(clock, batch_window_ms=5000, cooldown_ms=0)
    arb.submit(DANMAKU, "问题一", {"who": "甲"})
    arb.submit(DANMAKU, "问题二", {"who": "乙"})
    assert len(arb.pending) == 2

    mic_turn = arb.submit(MIC, "我来回答", {})
    assert [item.text for item in mic_turn.items] == ["问题一", "问题二"]
    assert arb.pending == ()

    arb.finish(mic_turn)
    clock.advance(10_000)
    assert arb.tick() is None  # 已被麦总结消费，不再独立触发


def test_take_pending_consumes_danmaku_arriving_during_mic_turn():
    clock = FakeClock()
    arb = _arb(clock, batch_window_ms=0, cooldown_ms=0)
    mic_turn = arb.submit(MIC, "我在说话", {})
    assert arb.submit(DANMAKU, "插一句", {"who": "甲"}) is None
    assert arb.tick() is None  # 麦回合进行中，弹幕永不独立出声

    taken = arb.take_pending()
    assert [item.text for item in taken] == ["插一句"]
    assert arb.pending == ()

    arb.finish(mic_turn)
    clock.advance(1)
    assert arb.tick() is None  # 取走即消费


# ---- 弹幕批处理：窗口聚合 + 去重 ----

def test_batch_window_aggregates_and_dedupes():
    clock = FakeClock()
    arb = _arb(clock, batch_window_ms=1000, cooldown_ms=0)
    assert arb.submit(DANMAKU, "A", {"who": "甲", "type": "chat"}) is None
    clock.advance(300)
    assert arb.submit(DANMAKU, "B", {"who": "乙", "type": "chat"}) is None
    assert arb.submit(DANMAKU, "A", {"who": "甲", "type": "chat"}) is None  # 批内去重
    assert arb.submit(DANMAKU, "   ", {"who": "甲"}) is None               # 空文本丢弃

    clock.advance(699)  # t=999，窗口未满
    assert arb.tick() is None
    clock.advance(1)    # t=1000，窗口按首条计时
    turn = arb.tick()
    assert turn is not None
    assert turn.source == DANMAKU
    assert turn.text == "A；B"
    assert [item.text for item in turn.items] == ["A", "B"]
    assert arb.pending == ()

    clock.advance(1)
    assert arb.submit(DANMAKU, "A", {"who": "甲", "type": "chat"}) is None  # 去重窗口内仍拦
    assert arb.pending == ()


def test_duplicate_accepted_after_dedupe_window():
    clock = FakeClock()
    arb = _arb(clock, batch_window_ms=0, cooldown_ms=0, dedupe_window_ms=1000)
    first = arb.submit(DANMAKU, "A", {})
    assert first is not None
    arb.finish(first)

    clock.advance(999)
    assert arb.submit(DANMAKU, "A", {}) is None
    clock.advance(1)  # t=1000，去重窗口过期
    assert arb.submit(DANMAKU, "A", {}) is not None


def test_seen_pruned_incrementally_preserving_window_order():
    clock = FakeClock()
    arb = _arb(clock, batch_window_ms=0, cooldown_ms=0, dedupe_window_ms=1000)
    first = arb.submit(DANMAKU, "A", {"who": "甲"})
    arb.finish(first)
    clock.advance(500)
    second = arb.submit(DANMAKU, "B", {"who": "乙"})
    arb.finish(second)

    clock.advance(500)  # t=1000：A 过期被清理，B 仍在窗口内
    third = arb.submit(DANMAKU, "A", {"who": "甲"})
    assert third is not None
    arb.finish(third)
    assert list(arb._seen) == [("", "乙", "B"), ("", "甲", "A")]
    assert arb.submit(DANMAKU, "B", {"who": "乙"}) is None

    clock.advance(499)  # t=1499：A 重新入表后仍拦重复
    assert arb.submit(DANMAKU, "A", {"who": "甲"}) is None
    clock.advance(1)  # t=1500：B 过期，A 窗口到 2000
    fourth = arb.submit(DANMAKU, "B", {"who": "乙"})
    assert fourth is not None
    arb.finish(fourth)
    assert list(arb._seen) == [("", "甲", "A"), ("", "乙", "B")]


def test_second_batch_waits_for_previous_danmaku_turn_to_finish():
    clock = FakeClock()
    arb = _arb(clock, batch_window_ms=0, cooldown_ms=0)
    first = arb.submit(DANMAKU, "A", {})
    assert arb.submit(DANMAKU, "B", {}) is None
    clock.advance(10)
    assert arb.tick() is None  # 同时只允许一条弹幕链路
    arb.finish(first)
    second = arb.tick()
    assert second is not None
    assert second.text == "B"


# ---- 冷却限流 ----

def test_cooldown_blocks_independent_reply_until_elapsed():
    clock = FakeClock()
    arb = _arb(clock, batch_window_ms=0, cooldown_ms=5000)
    first = arb.submit(DANMAKU, "第一", {})
    assert first is not None
    arb.finish(first)

    clock.advance(1000)
    assert arb.submit(DANMAKU, "第二", {}) is None
    clock.advance(3999)  # t=4999
    assert arb.tick() is None
    clock.advance(1)     # t=5000
    turn = arb.tick()
    assert turn is not None
    assert turn.text == "第二"


def test_mic_never_waits_for_danmaku_cooldown():
    clock = FakeClock()
    arb = _arb(clock, batch_window_ms=0, cooldown_ms=10_000)
    assert arb.submit(DANMAKU, "弹幕", {}) is not None
    clock.advance(1)
    assert arb.submit(MIC, "麦", {}).source == MIC  # 冷却不影响麦


# ---- 相关性筛选（钩子 + 阈值） ----

def test_relevance_hook_and_threshold_filter_water_danmaku():
    clock = FakeClock()
    scores = []

    def score(text, meta):
        scores.append((text, meta))
        return 0.9 if "?" in text or "？" in text else 0.1

    arb = _arb(clock, batch_window_ms=0, cooldown_ms=0,
               min_relevance=0.5, relevance=score)
    assert arb.submit(DANMAKU, "水一下", {"who": "甲"}) is None
    assert arb.pending == ()
    assert scores[0] == ("水一下", {"who": "甲"})

    turn = arb.submit(DANMAKU, "主播这个是啥？", {"who": "乙"})
    assert turn is not None
    assert turn.text == "主播这个是啥？"


def test_default_relevance_passes_everything():
    clock = FakeClock()
    arb = _arb(clock, batch_window_ms=0, cooldown_ms=0)
    assert arb.submit(DANMAKU, "随便聊聊", {}) is not None


# ---- 时钟注入确定性 / 回合生命周期 ----

def test_finish_matches_only_current_turn():
    arb = _arb(FakeClock())
    mic_turn = arb.submit(MIC, "在", {})
    assert arb.finish(mic_turn) is True
    assert arb.finish(mic_turn) is False
    assert arb.mic_active is False


def test_injected_clock_makes_scenario_deterministic():
    def run():
        clock = FakeClock()
        cancelled = []
        arb = _arb(clock, batch_window_ms=500, cooldown_ms=1000,
                   cancel=cancelled.append)
        out = []
        out.append(arb.submit(DANMAKU, "A", {"who": "甲"}))
        clock.advance(200)
        out.append(arb.submit(DANMAKU, "B", {"who": "乙"}))
        clock.advance(300)
        out.append(arb.tick())
        clock.advance(1000)
        out.append(arb.submit(DANMAKU, "C", {"who": "丙"}))
        out.append(arb.submit(MIC, "麦", {}))
        return [(t.source, t.text) if t else None for t in out], len(cancelled)

    first = run()
    assert first == run()
    assert first[0][0] is None            # A/B 都在窗口内缓冲
    assert first[0][2] == (DANMAKU, "A；B")
    assert first[0][3] is None            # C 在跑链路期间只缓冲
    assert first[0][4] == (MIC, "麦")     # 麦立即返回并取消在跑弹幕
    assert first[1] == 1


# 纯逻辑核心层（无 Qt）：快门禁 pytest -m core（2026-12-18 分层）
pytestmark = pytest.mark.core
