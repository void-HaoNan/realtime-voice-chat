# -*- coding: utf-8 -*-
"""语音链路记忆适配器：把 ``MemoryService`` 接到核心 ``memory_provider`` 缝。

核心 ``realtime_voice_chat`` 只认鸭子类型回调（recall / remember_turn / remember），
不 import ``pet.*``；本模块是宿主侧胶水：

- ``recall(query, channel=...)`` 转调 ``MemoryService.recall``，返回注入文本；
  通道默认 ``mic``，传入 ``voice`` 时归一为配置通道（``mic``），``danmaku`` 等
  合法通道按原样透传以保留公开/私有隔离；
- ``remember_turn`` / ``remember`` 只把用户说出口的文本写入记忆（``source_type=
  voice``），忽略助手回复，避免模型输出回写为用户事实；
- 所有调用加进程内可重入锁并兜底异常：失败返回空串/``None``，绝不打断语音链路；
- 配置开关 ``voice_chat_memory_enabled`` 默认开启（缺键按开，且受
  ``chat_memory_enabled`` 总开关约束），构建失败只记日志并返回 ``None``。
"""

from __future__ import annotations

import inspect
import logging
import threading
from typing import Any, Mapping

from .service import MemoryService

log = logging.getLogger(__name__)

_MEMORY_CHANNELS = ("chat", "mic", "danmaku", "file", "screen")
_VALID_MEMORY_CHANNELS = frozenset(_MEMORY_CHANNELS)
_TRUE_STRINGS = frozenset({"true", "1", "yes", "on"})
_FALSE_STRINGS = frozenset({"false", "0", "no", "off"})


def _bool_value(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _TRUE_STRINGS:
            return True
        if normalized in _FALSE_STRINGS:
            return False
    if value is None:
        return bool(default)
    try:
        return bool(value)
    except Exception:  # noqa: BLE001 - 非法布尔按默认
        return bool(default)


def _normalize_channel(channel: Any, default: str = "mic") -> str:
    name = str(channel or "").strip().lower()
    if name in _VALID_MEMORY_CHANNELS:
        return name
    fallback = str(default or "mic").strip().lower()
    return fallback if fallback in _VALID_MEMORY_CHANNELS else "mic"


def _coerce_recall_text(result: Any) -> str:
    """把 recall 返回值归一为注入文本：字符串 / ``text`` / ``context``。"""
    if result is None:
        return ""
    if isinstance(result, str):
        return result.strip()
    if isinstance(result, Mapping):
        for key in ("text", "context"):
            value = result.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""
    for attr in ("text", "context"):
        try:
            value = getattr(result, attr, None)
        except Exception:  # noqa: BLE001 - 属性读取失败继续试下一个
            continue
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _invoke_with_channel(fn, query: str, channel: str):
    candidates = (
        ((query,), {"channel": channel}),
        ((query, channel), {}),
        ((query,), {}),
        ((), {"query": query, "channel": channel}),
        ((), {"query": query}),
    )
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        sig = None
    if sig is not None:
        for args, kwargs in candidates:
            try:
                sig.bind(*args, **kwargs)
            except TypeError:
                continue
            return fn(*args, **kwargs)
        return None
    for args, kwargs in candidates:
        try:
            return fn(*args, **kwargs)
        except TypeError:
            continue
    return None


def _invoke_add(fn, text: str, meta: dict[str, Any]):
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        sig = None
    if sig is not None:
        params = sig.parameters
        has_var_kw = any(
            param.kind == inspect.Parameter.VAR_KEYWORD
            for param in params.values()
        )
        kwargs: dict[str, Any] = {}
        if "source_type" in params or has_var_kw:
            kwargs["source_type"] = "voice"
        if "meta" in params or has_var_kw:
            kwargs["meta"] = meta
        try:
            sig.bind(text, **kwargs)
        except TypeError:
            kwargs = {}
            if "source_type" in params or has_var_kw:
                kwargs["source_type"] = "voice"
            try:
                sig.bind(text, **kwargs)
            except TypeError:
                kwargs = {}
        return fn(text, **kwargs)
    try:
        return fn(text, source_type="voice", meta=meta)
    except TypeError:
        return fn(text)


class VoiceMemoryAdapter:
    """线程安全、异常安全的 ``MemoryService`` → 语音记忆回调适配器。"""

    def __init__(self, memory_service: Any = None, *, channel: str = "mic",
                 log_fn=None, log=None):
        self._service = memory_service
        self._channel = _normalize_channel(channel, default="mic")
        self._log = log_fn if log_fn is not None else log
        self._lock = threading.RLock()

    @property
    def memory_service(self):
        return self._service

    @property
    def channel(self) -> str:
        return self._channel

    def _resolve_channel(self, channel: Any) -> str:
        name = str(channel or "").strip().lower()
        if not name or name == "voice":
            return self._channel
        if name in _VALID_MEMORY_CHANNELS:
            return name
        return self._channel

    def _log_failure(self, action: str, exc: Exception) -> None:
        logger = self._log
        try:
            if callable(logger):
                logger(f"[voice] 记忆{action}失败（{type(exc).__name__}）")
            else:
                log.warning("语音记忆%s失败: %s", action, type(exc).__name__)
        except Exception:  # noqa: BLE001 - 日志失败不影响主链路
            pass

    def recall(self, query: str, channel: str | None = None, **kwargs) -> str:
        """召回当前查询相关的记忆文本；失败/空服务返回空串。"""
        query_text = str(query or "").strip()
        service = self._service
        if service is None or not query_text:
            return ""
        target_channel = self._resolve_channel(channel)
        try:
            with self._lock:
                fn = getattr(service, "recall", None)
                if not callable(fn):
                    if callable(service):
                        fn = service
                    else:
                        return ""
                result = _invoke_with_channel(fn, query_text, target_channel)
                return _coerce_recall_text(result)
        except Exception as exc:  # noqa: BLE001 - 记忆失败不得打断语音
            self._log_failure("召回", exc)
            return ""

    def remember_turn(self, user_text: str, reply: str = "", *,
                      channel: str | None = None, **kwargs):
        """记录用户说出口的文本（忽略助手回复，防写回循环）；失败返回 None。"""
        text = str(user_text or "").strip()
        service = self._service
        if service is None or not text:
            return None
        target_channel = self._resolve_channel(channel)
        meta = {"channel": target_channel, "via": "voice"}
        try:
            with self._lock:
                fn = getattr(service, "add", None)
                if callable(fn):
                    return _invoke_add(fn, text, meta)
                fn = getattr(service, "remember", None)
                if callable(fn):
                    return _invoke_with_channel(fn, text, target_channel)
                return None
        except Exception as exc:  # noqa: BLE001 - 记忆失败不得打断语音
            self._log_failure("写入", exc)
            return None

    def remember(self, text: str, reply: str = "", **kwargs):
        """``remember_turn`` 的兼容别名。"""
        return self.remember_turn(text, reply, **kwargs)


def voice_memory_enabled(config: Any) -> bool:
    """语音记忆开关：voice_chat_memory_enabled 缺键按开，受 chat_memory_enabled 总开关约束。"""
    try:
        raw = config.get("voice_chat_memory_enabled", True)
    except Exception:  # noqa: BLE001 - 配置异常按关闭处理
        return False
    if raw is None:
        raw = True
    if not _bool_value(raw, True):
        return False
    try:
        master = config.get("chat_memory_enabled", True)
    except Exception:  # noqa: BLE001
        master = True
    return _bool_value(master, True)


def build_voice_memory_adapter(config: Any, *, log_fn=None, log=None):
    """按配置构建语音记忆适配器；关闭/缺配置目录/构建失败均返回 ``None``。"""
    logger = log_fn if log_fn is not None else log
    try:
        if not voice_memory_enabled(config):
            return None
        config_dir = getattr(config, "dir", None)
        if not config_dir:
            return None
        character_id = "default"
        try:
            from pet.chat.ai_context import resolve_character_id

            character_id = resolve_character_id(config)
        except Exception:  # noqa: BLE001 - 角色解析失败用默认角色
            pass
        try:
            semantic_raw = config.get("memory_semantic_enabled", True)
        except Exception:  # noqa: BLE001
            semantic_raw = True
        semantic_enabled = _bool_value(semantic_raw, True)
        service = MemoryService.for_config(
            config,
            character_id=character_id,
            channel="mic",
            semantic_enabled=semantic_enabled,
        )
        return VoiceMemoryAdapter(service, channel="mic", log_fn=logger)
    except Exception as exc:  # noqa: BLE001 - 适配器失败不得阻断语音构建
        try:
            if callable(logger):
                logger(f"[voice] 语音记忆适配器初始化失败（{type(exc).__name__}）")
            else:
                log.warning("语音记忆适配器初始化失败: %s", type(exc).__name__)
        except Exception:  # noqa: BLE001
            pass
        return None


#: 兼容不同命名习惯的别名
VoiceMemoryProvider = VoiceMemoryAdapter
MemoryVoiceAdapter = VoiceMemoryAdapter

__all__ = [
    "MemoryVoiceAdapter",
    "VoiceMemoryAdapter",
    "VoiceMemoryProvider",
    "build_voice_memory_adapter",
    "voice_memory_enabled",
]
