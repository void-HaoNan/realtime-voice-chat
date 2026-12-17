# -*- coding: utf-8 -*-
"""输入仲裁器（纯逻辑，可单测，无 Qt/网络/硬件依赖）。

行为按 ARCHITECTURE-DIRECTION §6 定稿（规则不得擅改）：
- **麦克风绝对优先**：麦提交立即返回回合；在跑的弹幕回合被标记 cancelled 并经
  注入的 cancel 回调通知编排层（本模块不碰 ChatService/TTS/player）；
- **混合回复**：麦到达时缓冲区里未消费的弹幕随麦回合带走（供合并 prompt 做一句
  总结，总结即消费，之后不再独立触发）；麦回合进行中到达的弹幕用 take_pending()
  取走消费；
- **弹幕批处理**：窗口按首条计时聚合，按（类型+昵称+正文）去重；
- **相关性筛选+限流**：relevance(text, meta)->0..1 打分钩子 + min_relevance 阈值
  + 冷却。构造默认放行（=1.0）；service 通过 set_relevance(rule_scorer, 0.3)
  接入规则打分（§6：只回提问/互动/礼物/醒目留言）。

时间一律通过注入时钟 now_ms 读取（毫秒），测试用假时钟推进；默认时钟
time.monotonic 只为生产接线。非线程安全：调用方在单线程（Qt 主线程）调度
submit/tick/finish。数值均为可调默认，调优留后续配置批。
"""
from __future__ import annotations

import itertools
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

MIC = "mic"
DANMAKU = "danmaku"

#: 批处理合并文本分隔符（items 才是权威，text 只给 prompt_merge 直接读）
BATCH_SEPARATOR = "；"

_Relevance = Callable[[str, Mapping[str, Any]], float]
_CancelHook = Callable[["Turn"], None]
_Clock = Callable[[], float]


@dataclass(frozen=True)
class DanmakuItem:
    """一条通过的弹幕（已过去重/相关性筛选）。"""

    text: str
    meta: Mapping[str, Any] = field(default_factory=dict)
    ts_ms: float = 0.0


@dataclass
class Turn:
    """一个待消费的输入回合（麦回合或弹幕批回合）。

    items：麦回合 = 随带的一句总结素材（已消费）；弹幕回合 = 本批弹幕。
    cancelled：被后续麦回合抢占的弹幕回合（回调已同时通知编排层）。
    """

    id: int
    source: str
    text: str
    meta: dict[str, Any] = field(default_factory=dict)
    items: tuple[DanmakuItem, ...] = ()
    created_ms: float = 0.0
    cancelled: bool = False


class InputArbiter:
    """submit(source, text, meta) -> Turn | None；时间驱动用 tick()。

    弹幕进入缓冲后，tick()/submit() 在「批窗口满 + 冷却过 + 无在跑链路 +
    麦不活跃」时产出弹幕回合；窗口为 0 时 submit 可直接返回回合。
    已有麦回合在跑时新麦提交仍立即返回（绝对优先），编排层以最新回合为准。
    """

    def __init__(self, *, batch_window_ms: float = 1200.0,
                 cooldown_ms: float = 5000.0,
                 dedupe_window_ms: float = 120_000.0,
                 min_relevance: float = 0.0,
                 relevance: _Relevance | None = None,
                 cancel: _CancelHook | None = None,
                 now_ms: _Clock | None = None):
        self._batch_window_ms = float(batch_window_ms)
        self._cooldown_ms = float(cooldown_ms)
        self._dedupe_window_ms = float(dedupe_window_ms)
        self._min_relevance = float(min_relevance)
        self._relevance = relevance
        self._cancel = cancel
        self._clock = now_ms

        self._ids = itertools.count(1)
        self._mic_turn: Turn | None = None
        self._danmaku_turn: Turn | None = None
        self._buffer: list[DanmakuItem] = []
        self._batch_start_ms: float | None = None
        self._next_danmaku_ms = 0.0
        self._seen: dict[tuple[str, str, str], float] = {}

    @property
    def mic_active(self) -> bool:
        """麦回合进行中（绝对优先，弹幕不产出）。"""
        return self._mic_turn is not None

    @property
    def danmaku_active(self) -> bool:
        """弹幕链路进行中（同时只允许一条）。"""
        return self._danmaku_turn is not None

    @property
    def pending(self) -> tuple[DanmakuItem, ...]:
        """缓冲区里尚未消费的弹幕（只读快照）。"""
        return tuple(self._buffer)

    def submit(self, source: str, text: str,
               meta: Mapping[str, Any] | None = None) -> Turn | None:
        clean = (text or "").strip()
        if not clean:
            return None
        now = self._now()
        if source == MIC:
            return self._submit_mic(clean, meta, now)
        if source == DANMAKU:
            return self._submit_danmaku(clean, meta, now)
        raise ValueError(f"unknown input source: {source!r}")

    def set_relevance(self, scorer: _Relevance | None,
                      min_relevance: float | None = None) -> None:
        """替换相关性打分钩子；min_relevance 省略时保留当前阈值。"""
        self._relevance = scorer
        if min_relevance is not None:
            self._min_relevance = float(min_relevance)

    def tick(self) -> Turn | None:
        """时间推进后的弹幕批次检查；无到期批次返回 None。"""
        return self._maybe_emit(self._now())

    def take_pending(self) -> tuple[DanmakuItem, ...]:
        """取走缓冲（麦回合收尾补一句总结时用）；取走即消费。"""
        items = tuple(self._buffer)
        self._buffer.clear()
        self._batch_start_ms = None
        return items

    def finish(self, turn: Turn | None) -> bool:
        """编排层报告回合结束；只认当前麦/弹幕回合。"""
        if turn is None:
            return False
        if turn is self._mic_turn:
            self._mic_turn = None
            return True
        if turn is self._danmaku_turn:
            self._danmaku_turn = None
            return True
        return False

    def _now(self) -> float:
        if self._clock is not None:
            return float(self._clock())
        return time.monotonic() * 1000.0

    def _submit_mic(self, text: str, meta: Mapping[str, Any] | None,
                    now: float) -> Turn:
        harvested = tuple(self._buffer)
        self._buffer.clear()
        self._batch_start_ms = None

        cancelled: list[Turn] = []
        if self._danmaku_turn is not None:
            self._danmaku_turn.cancelled = True
            cancelled.append(self._danmaku_turn)
            self._danmaku_turn = None

        turn = Turn(id=next(self._ids), source=MIC, text=text,
                    meta=dict(meta or {}), items=harvested, created_ms=now)
        self._mic_turn = turn
        if self._cancel is not None:
            for old in cancelled:
                self._cancel(old)
        return turn

    def _submit_danmaku(self, text: str, meta: Mapping[str, Any] | None,
                        now: float) -> Turn | None:
        if not self._is_relevant(text, meta):
            return None
        key = self._dedupe_key(text, meta)
        self._prune_seen(now)
        last = self._seen.get(key)
        if last is not None and now - last < self._dedupe_window_ms:
            return None
        self._seen[key] = now

        self._buffer.append(DanmakuItem(text=text, meta=dict(meta or {}), ts_ms=now))
        if self._batch_start_ms is None:
            self._batch_start_ms = now
        return self._maybe_emit(now)

    def _maybe_emit(self, now: float) -> Turn | None:
        if self._mic_turn is not None or self._danmaku_turn is not None:
            return None
        if not self._buffer or self._batch_start_ms is None:
            return None
        if now - self._batch_start_ms < self._batch_window_ms:
            return None
        if now < self._next_danmaku_ms:
            return None

        items = tuple(self._buffer)
        self._buffer.clear()
        self._batch_start_ms = None
        turn = Turn(id=next(self._ids), source=DANMAKU,
                    text=BATCH_SEPARATOR.join(item.text for item in items),
                    items=items, created_ms=now)
        self._danmaku_turn = turn
        self._next_danmaku_ms = now + self._cooldown_ms
        return turn

    def _is_relevant(self, text: str, meta: Mapping[str, Any] | None) -> bool:
        if self._relevance is None:
            return True
        return float(self._relevance(text, dict(meta or {}))) >= self._min_relevance

    def _prune_seen(self, now: float) -> None:
        if not self._seen:
            return
        expired = [key for key, ts in self._seen.items()
                   if now - ts >= self._dedupe_window_ms]
        for key in expired:
            del self._seen[key]

    @staticmethod
    def _dedupe_key(text: str,
                    meta: Mapping[str, Any] | None) -> tuple[str, str, str]:
        m = meta or {}
        kind = str(m.get("type") or m.get("kind") or "")
        who = str(m.get("who") or m.get("nickname") or "")
        return (kind, who, " ".join(text.split()))
