# -*- coding: utf-8 -*-
"""档 B：回复后自动提炼记忆（静默，默认开）。

解析与提炼 prompt 统一复用 ``pet.memory.extract``（``parse_ops`` /
``extract_ops_from_turns``）；合并落 SQLite 记忆库（``ChatMemory.apply_ops``）。
本模块只保留调度护栏（有效字符下限、限频、开关、每 N 轮缓冲、静默后台线程）
与既有 provider 轻量非流式调用适配。

**静默是硬要求**：无气泡、无系统通知、不打断/不延迟正常回复；提炼失败只写
日志；任何异常绝不抛出到对话路径。
"""

from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path
from typing import Any

from .. import feature_activation as _fa
from ..memory import extract as memory_extract_core
from ..memory.text import is_archived
from .memory import ChatMemory
from .providers import thinking_payload

log = logging.getLogger(__name__)

#: 护栏①：用户文本有效字符下限（``\w``：字母/数字/汉字；标点、emoji 不计）。
USER_TEXT_MIN_EFFECTIVE_CHARS = 4
#: 护栏②：同一记忆路径两次提炼的最小间隔（成本控制，进程内口径）。
EXTRACT_INTERVAL_SECONDS = 30.0
#: 提炼响应阅读上限（与 max_tokens=2048 协调，避免正常 JSON 被过早切断）。
_RESPONSE_CHAR_LIMIT = 16000
#: 与 pet.memory.extract 同口径的预算/解析别名。
_DIALOGUE_PART_CHARS = memory_extract_core.DIALOGUE_PART_CHARS
_DIALOGUE_TOTAL_CHARS = memory_extract_core.DIALOGUE_TOTAL_CHARS
_MAX_OPS = memory_extract_core.MAX_OPS
_OP_TEXT_CHARS = memory_extract_core.OP_TEXT_CHARS

_EFFECTIVE_RE = re.compile(r"\w", re.UNICODE)

parse_ops = memory_extract_core.parse_ops

#: 限频状态：记忆路径 → 上次提炼的 monotonic 时间（进程内，不入盘）。
_last_run: dict[str, float] = {}
_turn_count: dict[str, int] = {}
#: 最近 N 轮待提炼对话缓冲：轮次闸放行前的轮次不丢。
_pending_turns: dict[str, list[tuple[str, str]]] = {}
_last_run_lock = threading.Lock()

#: 「每 N 轮回复提炼一次」的默认 N。
DEFAULT_EXTRACT_EVERY_TURNS = 5


def _extract_every_turns(config) -> int:
    """提炼频率（每 N 轮一次）：非法值回落默认，夹到 [1, 20]。"""
    try:
        n = int(config.get("chat_memory_extract_interval", DEFAULT_EXTRACT_EVERY_TURNS))
    except (TypeError, ValueError):
        return DEFAULT_EXTRACT_EVERY_TURNS
    return max(1, min(20, n))


def _dialogue_transcript(turns) -> str:
    """复用 pet.memory.extract 的近期对话拼接（每轮截断 + 总预算左截留最新）。"""
    return memory_extract_core._dialogue_transcript(turns)


def _effective_chars(text: str) -> int:
    """有效字符数：\\w（字母/数字/汉字）计数；纯标点/emoji/空白为 0。"""
    return len(_EFFECTIVE_RE.findall(str(text or "")))


def schedule_extraction(
    *,
    config,
    memory_path: Path | str,
    user_text: str,
    reply_text: str,
    provider,
    provider_config,
) -> bool:
    """护栏全过后在**后台线程**安排一次记忆提炼；返回这次有没有真的安排上。"""
    try:
        if not _fa.is_active("chat"):
            return False
        if not bool(config.get("chat_memory_enabled", True)):
            return False
        if not bool(config.get("chat_memory_auto_extract", True)):
            return False
        user_text = str(user_text or "").strip()
        reply_text = str(reply_text or "").strip()
        if _effective_chars(user_text) < USER_TEXT_MIN_EFFECTIVE_CHARS:
            return False
        if not reply_text:
            return False
        path = Path(memory_path)
        key = str(path)
        now = time.monotonic()
        with _last_run_lock:
            count = _turn_count.get(key, 0) + 1
            _turn_count[key] = count
            n = _extract_every_turns(config)
            buf = _pending_turns.setdefault(key, [])
            buf.append((user_text, reply_text))
            del buf[:-n]
            if count % n != 0:
                return False
            if now - _last_run.get(key, -1e18) < EXTRACT_INTERVAL_SECONDS:
                return False
            _last_run[key] = now
            turns = list(buf)
            buf.clear()
        thread = threading.Thread(
            target=_run_safely,
            args=(path, turns, provider, provider_config),
            daemon=True,
            name="chat-memory-extract",
        )
        thread.start()
        return True
    except Exception:
        log.exception("记忆提炼调度失败（已静默）: %s", memory_path)
        return False


def _run_safely(path: Path, turns: list[tuple[str, str]], provider, provider_config) -> None:
    """后台线程入口：提炼失败只写日志，异常绝不穿出线程。"""
    try:
        _run(path, turns, provider, provider_config)
    except Exception:
        log.exception("记忆提炼失败（已静默）: %s", path)


def _run(path: Path, turns: list[tuple[str, str]], provider, provider_config) -> None:
    memory = ChatMemory(path)
    existing = [entry for entry in memory.load() if not is_archived(entry)]
    raw_holder: dict[str, Any] = {"raw": None}

    def llm_call(messages: list[dict[str, Any]]) -> str:
        raw = _complete(provider, messages, provider_config)
        raw_holder["raw"] = raw
        return raw

    ops = memory_extract_core.extract_ops_from_turns(turns, existing, llm_call)
    if ops:
        memory.apply_ops(ops, source="auto")
    elif str(raw_holder["raw"] or "").strip():
        log.warning(
            "记忆提炼输出无法解析为操作（%d 字符），本批丢弃",
            len(str(raw_holder["raw"])),
        )


def _complete(provider, messages: list[dict[str, Any]], config) -> str:
    """轻量非流式调用，复用既有网络层：优先 ``_complete_json``，否则 drain stream()。"""
    complete_json = getattr(provider, "_complete_json", None)
    if callable(complete_json):
        payload: dict[str, Any] = {
            "model": config.model,
            "messages": messages,
            "stream": False,
            "max_tokens": 2048,
            "temperature": 0.2,
        }
        payload.update(thinking_payload(config, force_disable=True))
        message = complete_json(payload, config, None)
        if isinstance(message, dict) and message.get("finish_reason") == "length":
            log.warning("记忆提炼输出被 max_tokens 截断，本批可能丢失")
        content = message.get("content") if isinstance(message, dict) else ""
        text = str(content or "")
        if len(text) > _RESPONSE_CHAR_LIMIT:
            log.warning(
                "记忆提炼输出超过 %d 字符被截断（%d 字符），可能丢失部分操作",
                _RESPONSE_CHAR_LIMIT, len(text),
            )
            text = text[:_RESPONSE_CHAR_LIMIT]
        return text
    cancel = threading.Event()
    parts: list[str] = []
    used = 0
    truncated = False
    for chunk in provider.stream(messages, config, cancel):
        if not isinstance(chunk, str):
            continue
        parts.append(chunk)
        used += len(chunk)
        if used > _RESPONSE_CHAR_LIMIT:
            truncated = True
            cancel.set()
            break
    text = "".join(parts)
    if truncated or len(text) > _RESPONSE_CHAR_LIMIT:
        log.warning(
            "记忆提炼输出超过 %d 字符被截断，可能丢失部分操作",
            _RESPONSE_CHAR_LIMIT,
        )
        text = text[:_RESPONSE_CHAR_LIMIT]
    return text
