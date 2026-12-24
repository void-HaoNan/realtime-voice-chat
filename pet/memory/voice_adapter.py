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
import re
import threading
from typing import Any, Mapping

from .service import MemoryService

log = logging.getLogger(__name__)

_MEMORY_CHANNELS = ("chat", "mic", "danmaku", "file", "screen")
_VALID_MEMORY_CHANNELS = frozenset(_MEMORY_CHANNELS)
_TRUE_STRINGS = frozenset({"true", "1", "yes", "on"})
_FALSE_STRINGS = frozenset({"false", "0", "no", "off"})

#: 语音记忆保守过滤（非显式「记住…」）：只写长一些的陈述，跳过问答/命令/寒暄。
_VOICE_MIN_CHARS = 6
_VOICE_FILLERS = frozenset({
    "嗯", "嗯嗯", "好", "好的", "好呀", "哦", "哦哦", "行", "可以", "知道了",
    "谢谢", "谢谢你", "哈哈", "哈哈哈", "你好", "您好", "早上好", "中午好",
    "下午好", "晚上好", "晚安", "再见", "拜拜", "停", "等等", "对的", "是的",
})
_VOICE_QUESTION_WORDS = (
    "吗", "什么", "几点", "多少", "为什么", "怎么", "哪", "谁", "何时", "几时",
    "几号", "星期几", "是不是", "能不能", "可不可以", "有没有", "?", "？",
)
_VOICE_COMMAND_PREFIXES = (
    "打开", "关闭", "设置", "播放", "暂停", "停止", "别说了", "启动", "退出",
    "刷新", "切换", "调大", "调小", "音量", "静音", "开灯", "关灯", "查一下",
    "帮我", "给我", "搜索", "翻译", "计算",
)
_VOICE_GREETING_PREFIXES = (
    "你好", "您好", "早上好", "中午好", "下午好", "晚上好", "嗨", "哈喽",
    "hello", "hi", "晚安", "再见", "拜拜",
)
_PUNCT_RE = re.compile(r"[\s，。！、,.!~～…]+")


def _chat_feature_active() -> bool:
    """chat 功能模块激活门控；无快照（测试/独立脚本）按激活处理。"""
    try:
        from pet.feature_activation import is_active

        return bool(is_active("chat"))
    except Exception:  # noqa: BLE001 - 门控异常按激活处理
        return True


def is_voice_memory_worthy(text: Any) -> bool:
    """语音陈述是否值得作为自动事实写入记忆（保守本地过滤，纯函数）。

    跳过：短句/应答、问句、命令/操作、寒暄、时间查询。仅保留长度足够的
    非问句陈述（随后以 ``trust=derived`` + ``fact`` 层写入，不能进 user 层）。
    """
    raw = str(text or "").strip()
    if not raw:
        return False
    compact = _PUNCT_RE.sub("", raw)
    if not compact:
        return False
    if len(compact) < _VOICE_MIN_CHARS:
        return False
    lowered = compact.lower()
    if lowered in _VOICE_FILLERS or raw in _VOICE_FILLERS:
        return False
    if any(word in raw for word in _VOICE_QUESTION_WORDS):
        return False
    if raw.startswith(_VOICE_COMMAND_PREFIXES) or lowered.startswith(
        tuple(prefix.lower() for prefix in _VOICE_GREETING_PREFIXES)
    ):
        return False
    if any(word in raw for word in ("现在几点", "现在时间", "今天几号", "今天星期")):
        return False
    has_content = any(ch.isalnum() or "\u4e00" <= ch <= "\u9fff" for ch in raw)
    return has_content


def _parse_remember(text: str):
    """懒加载复用 ``pet.chat.memory.parse_remember_command``，避免重依赖/循环。"""
    try:
        from ..chat.memory import parse_remember_command
    except Exception:  # noqa: BLE001 - 导入失败按非显式指令处理
        return None
    try:
        return parse_remember_command(text)
    except Exception:  # noqa: BLE001
        return None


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


def _invoke_add(
    fn,
    text: str,
    meta: dict[str, Any],
    *,
    source_type: str = "voice",
    trust: str | None = None,
    layer: str | None = None,
    evidence: Any = None,
):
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
        candidates: list[dict[str, Any]] = []
        full: dict[str, Any] = {}
        if "source_type" in params or has_var_kw:
            full["source_type"] = source_type
        if "meta" in params or has_var_kw:
            full["meta"] = meta
        if trust is not None and ("trust" in params or has_var_kw):
            full["trust"] = trust
        if layer is not None and ("layer" in params or has_var_kw):
            full["layer"] = layer
        if evidence is not None and ("evidence" in params or has_var_kw):
            full["evidence"] = evidence
        candidates.append(full)
        for drop in ("evidence", "layer", "trust", "meta", "source_type"):
            if drop in full:
                reduced = {k: v for k, v in full.items() if k != drop}
                if reduced not in candidates:
                    candidates.append(reduced)
        candidates.append({})
        for kwargs in candidates:
            try:
                sig.bind(text, **kwargs)
            except TypeError:
                continue
            return fn(text, **kwargs)
        return fn(text)
    kwargs: dict[str, Any] = {
        "source_type": source_type,
        "meta": meta,
    }
    if trust is not None:
        kwargs["trust"] = trust
    if layer is not None:
        kwargs["layer"] = layer
    if evidence is not None:
        kwargs["evidence"] = evidence
    try:
        return fn(text, **kwargs)
    except TypeError:
        try:
            return fn(text, source_type=source_type, meta=meta)
        except TypeError:
            return fn(text)


class VoiceMemoryAdapter:
    """线程安全、异常安全的 ``MemoryService`` → 语音记忆回调适配器。"""

    def __init__(self, memory_service: Any = None, *, channel: str = "mic",
                 log_fn=None, log=None, config: Any = None):
        self._service = memory_service
        self._config = config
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

    def _config_allows(self, *, auto: bool) -> bool:
        """实时读取配置开关：总开关/语音开关/自动写入开关 + chat 模块激活。"""
        if not _chat_feature_active():
            return False
        config = self._config
        if config is None:
            return True
        if not voice_memory_enabled(config):
            return False
        if auto:
            try:
                raw_auto = config.get("chat_memory_auto_extract", True)
            except Exception:  # noqa: BLE001
                raw_auto = True
            if not _bool_value(raw_auto, True):
                return False
        return True

    def recall(self, query: str, channel: str | None = None, **kwargs) -> str:
        """召回当前查询相关的记忆文本；失败/空服务/开关关闭返回空串。"""
        query_text = str(query or "").strip()
        service = self._service
        if service is None or not query_text:
            return ""
        if not self._config_allows(auto=False):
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

    def _write_add(self, text: str, meta: dict[str, Any], *,
                   source_type: str, trust: str | None, layer: str | None,
                   evidence: Any = None):
        service = self._service
        fn = getattr(service, "add", None)
        if callable(fn):
            return _invoke_add(
                fn,
                text,
                meta,
                source_type=source_type,
                trust=trust,
                layer=layer,
                evidence=evidence,
            )
        fn = getattr(service, "remember", None)
        if callable(fn):
            return _invoke_with_channel(fn, text, self._channel)
        return None

    def remember_turn(self, user_text: str, reply: str = "", *,
                      channel: str | None = None, **kwargs):
        """记录值得记住的用户文本（忽略助手回复，防写回循环）；失败返回 None。

        - 显式「记住[偏好/教训/话题]：…」：manual/user 信任写入对应层，仅受
          总开关 + 语音记忆开关 + chat 模块激活约束；
        - 其他语音陈述：保守过滤后以 ``voice`` + ``derived`` + ``fact`` 写入，
          且要求 ``chat_memory_auto_extract`` 开启；不会进入 user 层。
        """
        text = str(user_text or "").strip()
        service = self._service
        if service is None or not text:
            return None
        if not self._config_allows(auto=True):
            # 自动写入关闭时，显式「记住…」仍允许（手动记忆非自动抽取）。
            if not _chat_feature_active():
                return None
            if self._config is not None and not voice_memory_enabled(self._config):
                return None
        target_channel = self._resolve_channel(channel)
        meta = {"channel": target_channel, "via": "voice"}
        try:
            with self._lock:
                parsed = _parse_remember(text)
                if parsed is not None and str(parsed).strip():
                    body = str(parsed).strip()
                    layer = str(getattr(parsed, "layer", "") or "fact")
                    meta["explicit"] = True
                    return self._write_add(
                        body,
                        meta,
                        source_type="manual",
                        trust="user",
                        layer=layer,
                    )
                # 非显式：需要自动写入开关开启，且通过保守可记性过滤。
                if not self._config_allows(auto=True):
                    return None
                if not is_voice_memory_worthy(text):
                    return None
                meta["auto"] = True
                return self._write_add(
                    text,
                    meta,
                    source_type="voice",
                    trust="derived",
                    layer="fact",
                    evidence={"via": "voice", "channel": target_channel},
                )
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
        return VoiceMemoryAdapter(
            service, channel="mic", log_fn=logger, config=config)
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
    "is_voice_memory_worthy",
    "voice_memory_enabled",
]
