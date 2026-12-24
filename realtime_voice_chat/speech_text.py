# -*- coding: utf-8 -*-
"""口语文本清洗与整词切分（核心内置，避免依赖 pet.chat_reply_voice）。

与 ``pet/chat_reply_voice.py`` 的 ``clean_for_speech`` / ``_word_safe_cut`` 同口径：
只保留语音编排需要的两个纯函数与对应正则，纯 stdlib。
"""
from __future__ import annotations

import re

_CODE_BLOCK = re.compile(r"```[\s\S]*?```|~~~[\s\S]*?~~~")
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_BARE_URL = re.compile(
    r"(?:https?://|www\.)[^\s\u3000，。！？；、（）【】]+", re.IGNORECASE)
_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0E\uFE0F\u200D\u20E3]")
_INLINE_CODE = re.compile(r"`([^`]*)`")
_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]*", re.M)
_QUOTE = re.compile(r"^[ \t]{0,3}>[ \t]?", re.M)
_BULLET = re.compile(r"^[ \t]{0,3}(?:[-*+]|\d{1,2}[.)])[ \t]+", re.M)
_TABLE_RULE = re.compile(
    r"^[ \t]*\|?[ \t]*:?-{2,}:?[ \t]*(?:\|[ \t]*:?-{2,}:?[ \t]*)+\|?[ \t]*$", re.M)
_EMPHASIS = re.compile(r"\*\*|__|~~|(?<!\*)\*(?!\*)|(?<!_)_(?!_)")
_ANGLE_TAG = re.compile(r"<[^>\n]{1,120}>")
_SPACES = re.compile(r"[ \t]{2,}")


def clean_for_speech(text: str) -> str:
    """把一段 markdown 回复清成「能念」的纯文本（去代码块/链接目标/强调记号等）。"""
    if not text:
        return ""
    result = _CODE_BLOCK.sub(" 代码略 ", text)
    result = _IMAGE.sub(" ", result)
    result = _LINK.sub(r"\1", result)
    result = _BARE_URL.sub(" ", result)
    result = _EMOJI.sub("", result)
    result = _INLINE_CODE.sub(r"\1", result)
    result = _TABLE_RULE.sub("", result)
    result = _HEADING.sub("", result)
    result = _QUOTE.sub("", result)
    result = _BULLET.sub("", result)
    result = _EMPHASIS.sub("", result)
    result = _ANGLE_TAG.sub(" ", result)
    lines = []
    for line in result.splitlines():
        collapsed = _SPACES.sub(" ", line).strip()
        if collapsed:
            lines.append(collapsed)
    return "\n".join(lines).strip()


def _word_safe_cut(piece: str, cut: int) -> int:
    """整词不拆：切点落在拉丁词中间或小数/版本号点号上时向右移到词边界。"""
    n = len(piece)
    while 0 < cut < n:
        a, b = piece[cut - 1], piece[cut]
        if a.isascii() and a.isalnum() and b.isascii() and b.isalnum():
            cut += 1
            continue
        if a.isdigit() and b == "." and cut + 1 < n and piece[cut + 1].isdigit():
            cut += 1
            continue
        if a == "." and b.isdigit() and cut >= 2 and piece[cut - 2].isdigit():
            cut += 1
            continue
        break
    return cut
