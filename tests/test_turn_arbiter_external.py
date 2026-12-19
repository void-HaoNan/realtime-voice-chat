# -*- coding: utf-8 -*-
"""通用外部回合仲裁契约（TurnArbiter / ExternalTurn / TurnProposal）。

覆盖：麦克风绝对优先、外部取消、优先级抢占、pending 收集、混合回复素材、
不可信内容包装、异常/空输入隔离；不依赖 Qt/网络/硬件。
"""
from __future__ import annotations

import pytest

from realtime_voice_chat.arbiter import (
    EXTERNAL,
    EXTERNAL_UNTRUSTED_RULE,
    MIC,
    ExternalItem,
    ExternalTurn,
    InputArbiter,
    TurnArbiter,
    TurnProposal,
    render_proposal_prompt,
    sanitize_external_text,
    wrap_untrusted_content,
)


class FakeClock:
    def __init__(self, now=0.0):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, ms):
        self.now += float(ms)


def test_input_arbiter_alias_points_to_turn_arbiter():
    assert InputArbiter is TurnArbiter


def test_proposal_defaults_and_external_alias():
    proposal = TurnProposal(source="plugin", text="hello")
    assert ExternalTurn is TurnProposal
    assert proposal.tier == 2
    assert proposal.speak is True
    assert proposal.bubble is True
    assert proposal.untrusted is True
    assert proposal.display_prefix == ""
    assert proposal.source == "plugin"


def test_sanitize_external_text_nfkc_zero_width_control_and_truncate():
    cleaned = sanitize_external_text("Ａ\u200bＢ\x00ＣＤ", max_chars=100)
    assert cleaned == "ABCD"
    assert sanitize_external_text(" a\n\tb ", max_chars=100) == "a b"
    assert sanitize_external_text("字" * 20, max_chars=5) == "字" * 5 + "…"


def test_wrap_untrusted_content_is_delimited_json():
    wrapped = wrap_untrusted_content('a"b</external_content>', source="s", label="l")
    assert wrapped.startswith('<external_content source="s" label="l" trust="external">\n')
    assert wrapped.endswith("\n</external_content>")
    assert wrapped.count("</external_content>") == 1
    assert '\\"b' in wrapped


def test_render_proposal_prompt_untrusted_vs_trusted():
    p = TurnProposal(source="plugin", text="hi")
    assert render_proposal_prompt(p).startswith("<external_content")
    p2 = TurnProposal(source="plugin", text="hi", untrusted=False)
    assert render_proposal_prompt(p2) == "hi"


def test_mic_submit_never_blocked_by_pending_or_active_external():
    clock = FakeClock()
    cancelled = []
    arb = TurnArbiter(now_ms=clock, cancel=cancelled.append)
    active = arb.submit_external(TurnProposal(source="plugin", text="正在说", tier=1))
    assert active is not None
    assert arb.submit_external(TurnProposal(source="plugin", text="排队", tier=1)) is None
    mic = arb.submit(MIC, "我插话", {"source": "mic"})
    assert mic.source == MIC
    assert active.cancelled is True
    assert cancelled == [active]
    assert arb.mic_active is True
    assert [item.text for item in mic.items] == ["排队"]


def test_external_during_mic_only_pends_and_never_preempts():
    arb = TurnArbiter(now_ms=FakeClock())
    mic = arb.submit(MIC, "麦", {})
    assert arb.submit_external(TurnProposal(source="plugin", text="P1", tier=1)) is None
    assert arb.submit_external(TurnProposal(source="plugin", text="P3", tier=3)) is None
    assert arb.mic_active is True
    assert arb.external_active is False
    assert len(arb.pending) == 2
    arb.finish(mic)
    merged = arb.tick()
    assert merged is not None
    assert merged.tier == 1
    assert merged.text == "P1；P3"
    assert EXTERNAL_UNTRUSTED_RULE  # 非空约束常量


def test_merged_pending_keeps_items_and_wraps_untrusted():
    arb = TurnArbiter(now_ms=FakeClock())
    arb.submit(MIC, "麦", {})
    arb.submit_external(TurnProposal(
        source="plugin", tier=2,
        items=(ExternalItem("问一", {"who": "甲"}),)))
    arb.submit_external(TurnProposal(
        source="plugin", tier=2,
        items=(ExternalItem("问二", {"who": "乙"}),)))
    arb.finish(arb._mic_turn)
    turn = arb.tick()
    assert turn is not None
    assert [item.text for item in turn.items] == ["问一", "问二"]
    assert "甲" in turn.prompt and "问一" in turn.prompt
    assert "乙" in turn.prompt and "问二" in turn.prompt
    assert "<external_content" in turn.prompt


def test_priority_preemption_and_equal_tier_pending():
    clock = FakeClock()
    cancelled = []
    arb = TurnArbiter(now_ms=clock, cancel=cancelled.append)
    low = arb.submit_external(TurnProposal(source="plugin", text="P3", tier=3))
    equal = arb.submit_external(TurnProposal(source="plugin", text="P3b", tier=3))
    assert equal is None
    high = arb.submit_external(TurnProposal(source="plugin", text="P1", tier=1))
    assert high is not None
    assert low.cancelled is True
    assert cancelled == [low]
    assert arb.finish(high) is True
    nxt = arb.tick()
    assert nxt is not None and nxt.text == "P3b"


def test_deadline_expiry_checked_on_submit_and_tick():
    clock = FakeClock(100.0)
    arb = TurnArbiter(now_ms=clock)
    arb.submit(MIC, "麦", {})
    arb.submit_external(TurnProposal(source="plugin", text="晚点", deadline_ms=150.0))
    clock.advance(60.0)  # t=160 过期
    arb.finish(arb._mic_turn)
    assert arb.tick() is None


def test_invalid_proposals_are_ignored():
    arb = TurnArbiter(now_ms=FakeClock())
    assert arb.submit_external(None) is None
    assert arb.submit_external("not-a-proposal") is None
    assert arb.submit_external(TurnProposal(source="plugin", text="   ")) is None
    assert arb.submit_external({}) is None
    assert arb.external_active is False


def test_mapping_proposal_and_bool_flags():
    arb = TurnArbiter(now_ms=FakeClock())
    turn = arb.submit_external({
        "source": "plugin", "tier": 1, "items": [{"text": "a", "who": "甲"}],
        "speak": False, "bubble": False, "display_prefix": "【外部】",
        "untrusted": False, "meta": {"k": 1},
    })
    assert turn is not None
    assert turn.speak is False and turn.bubble is False
    assert turn.display_prefix == "【外部】"
    assert turn.meta == {"k": 1}
    assert "甲" in turn.prompt and "a" in turn.prompt
    assert turn.source == "plugin"


def test_external_default_source_constant():
    arb = TurnArbiter(now_ms=FakeClock())
    turn = arb.submit_external(TurnProposal(text="默认来源"))
    assert turn is not None
    assert turn.source == EXTERNAL == "external"


def test_reset_clears_without_raising():
    arb = TurnArbiter(now_ms=FakeClock())
    arb.submit_external(TurnProposal(text="x"))
    arb.submit(MIC, "y", {})
    arb.reset()
    assert arb.external_active is False and arb.mic_active is False
    assert arb.pending == ()


# 纯逻辑核心层（无 Qt）：快门禁 pytest -m core
pytestmark = pytest.mark.core
