# -*- coding: utf-8 -*-
"""弹幕相关性规则打分器（纯逻辑，无 Qt/网络/IO，可独立单测）。

行为按 ARCHITECTURE-DIRECTION §6 定稿：只回提问 / 互动 / 礼物 / 醒目留言，
水弹幕不逐条回。`rule_scorer(text, meta) -> 0..1`，仲裁器按 `min_relevance`
（默认 0.3）过滤：

| 类别 | 判据 | 分数 |
|---|---|---|
| 礼物/上舰/醒目留言 | meta type ∈ gift/guard/superchat（或带 gift 字段） | 1.0 |
| 问句 | 含 ？/? 或 吗/呢/什么/怎么/为什么/能不能/会不会 等 | 0.85（兼互动 0.95） |
| 互动 | 主播 / up / 点歌 / 连麦 / 抽 / 福利 | 0.65 |
| 纯水 | 纯数字（含 8.5）、纯表情/标点、≤2 字无问句、重复刷屏 | 0.05 |
| 普通陈述 | 其余（无提问/互动信号） | 0.20（低于默认阈值，被滤） |

分数只作阈值比较用，具体数值可调；不改文本、不做去重（去重由仲裁器负责）。
"""
from __future__ import annotations

import re
from typing import Any, Mapping

DEFAULT_MIN_RELEVANCE = 0.3

SCORE_GIFT = 1.0
SCORE_QUESTION = 0.85
SCORE_QUESTION_INTERACTION = 0.95
SCORE_INTERACTION = 0.65
SCORE_NEUTRAL = 0.2
SCORE_WATER = 0.05

#: 这些类型直接判为高价值（礼物/上舰/醒目留言）
GIFT_TYPES = frozenset({"gift", "guard", "superchat", "super_chat", "醒目留言"})

QUESTION_PUNCT = ("？", "?")
QUESTION_WORDS = (
    "吗", "呢", "什么", "怎么", "为什么", "能不能", "会不会",
    "如何", "哪", "谁", "多少", "几个", "是不是", "有没有", "干嘛", "干啥", "为啥", "咋",
)
INTERACTION_WORDS = ("主播", "点歌", "连麦", "抽", "福利")

#: 弹幕常见方括号表情（[doge] / 【笑哭】），剥掉后再判断纯表情水弹幕
_EMOTE_TOKEN = re.compile(r"\[[^\[\]]{1,16}\]|【[^【】]{1,16}】")
_ASCII_UP = re.compile(r"(?<![a-z])up(?![a-z])")
_ORDER_SONG = re.compile(r"点.{0,3}歌")


def _content(text: str) -> str:
    """去掉方括号表情、标点、空白、符号后剩下的内容字符（中文/字母/数字）。"""
    cleaned = _EMOTE_TOKEN.sub("", text)
    return "".join(ch for ch in cleaned if ch.isalnum())


def _is_numeric(text: str) -> bool:
    """纯数字（允许小数点/逗号/空格/正负号/百分号，如 8.5 / 666 / 2333）。"""
    cleaned = _EMOTE_TOKEN.sub("", text).strip()
    if not cleaned:
        return False
    kept = "".join(ch for ch in cleaned if not ch.isspace() and ch not in ".,，。:：+-/%")
    return bool(kept) and kept.isdigit()


def _is_repetitive(core: str) -> bool:
    """重复刷屏：单字连刷（哈哈哈哈）或周期重复（海参海参）。"""
    n = len(core)
    if n < 3:
        return False
    if len(set(core)) == 1:
        return True
    for period in range(1, n // 2 + 1):
        if n % period == 0 and core == core[:period] * (n // period):
            return True
    return False


def _has_question(text: str, core: str) -> bool:
    if any(p in text for p in QUESTION_PUNCT):
        return True
    if len(core) <= 1:
        return False
    return any(w in text for w in QUESTION_WORDS)


def _has_interaction(text: str) -> bool:
    lower = text.casefold()
    if "up主" in lower or _ASCII_UP.search(lower) or _ORDER_SONG.search(lower):
        return True
    return any(w in lower for w in INTERACTION_WORDS)


def rule_scorer(text: Any, meta: Mapping[str, Any] | None = None) -> float:
    """规则打分：返回 0..1；>= DEFAULT_MIN_RELEVANCE 才进入仲裁。"""
    info = meta if isinstance(meta, Mapping) else {}
    kind = str(info.get("type") or info.get("kind") or "").strip().lower()
    if kind in GIFT_TYPES or info.get("gift"):
        return SCORE_GIFT

    raw = str(text or "").strip()
    if not raw:
        return SCORE_WATER
    core = _content(raw)
    if not core:
        return SCORE_WATER  # 纯表情/标点/空白
    if _is_numeric(raw) or _is_repetitive(core):
        return SCORE_WATER
    if len(core) <= 2 and not _has_question(raw, core):
        return SCORE_WATER  # ≤2 字无问句（海参！/卧槽）
    question = _has_question(raw, core)
    interaction = _has_interaction(raw)
    if question:
        return SCORE_QUESTION_INTERACTION if interaction else SCORE_QUESTION
    if interaction:
        return SCORE_INTERACTION
    return SCORE_NEUTRAL
