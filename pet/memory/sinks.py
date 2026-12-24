# -*- coding: utf-8 -*-
"""外部来源记忆写入适配器：文件卡 / 弹幕摘要 / 屏幕元数据。

本模块是宿主侧胶水（纯标准库，不 import PySide6/Qt），把文件解读、直播弹幕、
主动识屏/截图问答这些**外部来源**接到 ``MemoryService``：

- 写入统一受 ``chat_memory_enabled`` 与 ``chat_memory_external_write`` 两个开关
  控制（默认 True；任一关闭即不写入、不建库）；
- 文件卡走 ``MemoryService.remember_file``（external + fact + private，TTL 90 天，
  只存摘要/要点，不存全文）；
- 弹幕走 ``DanmakuMemorySink``：普通弹幕按批次/场次聚合为 topic 摘要
  （external + topic + public，TTL 7 天，限频去重、不存刷屏原文），只有明确
  「记住/我是…」且过相关性门的单条才单独写 fact（仍为 external + public）；
- 屏幕元数据只写进程名 + 活动分类（external + fact + private，TTL 1 天），
  绝不落窗口标题与截图；
- 所有入口异常兜底：写记忆失败只记 warning，绝不打断文件解读/弹幕/识屏主流程；
- 清理入口 ``clear_proactive_memory`` 同时清除 ``proactive_events`` 旧迁移记录与
  ``source_type in (screen, proactive)`` 的记忆条目；旧
  ``proactive_screen_memory.json`` 只由 ``pet.memory.migrate`` 一次性迁移。
"""

from __future__ import annotations

import inspect
import logging
import threading
import time
from datetime import datetime
from typing import Any, Callable, Mapping

from . import extract, policy, text
from .extract import (
    DANMAKU_DEFAULT_MAX_GIFTS,
    DANMAKU_DEFAULT_MAX_TOPICS,
    DANMAKU_MIN_INTERVAL_SECONDS,
    DANMAKU_MIN_RELEVANCE,
    DanmakuAggregator,
)
from .service import MemoryService

log = logging.getLogger(__name__)

_TRUE_STRINGS = frozenset({"true", "1", "yes", "on"})
_FALSE_STRINGS = frozenset({"false", "0", "no", "off"})
_SCREEN_SOURCE_TYPES = ("screen", "proactive")
_DANMAKU_EVENT_TYPES = frozenset({"chat", "superchat", "gift", "guard"})


# ---------------------------------------------------------------- 配置开关 / 服务构建
def _config_get(config: Any, key: str, default: Any = None) -> Any:
    if config is None:
        return default
    if isinstance(config, Mapping):
        return config.get(key, default)
    getter = getattr(config, "get", None)
    if callable(getter):
        try:
            return getter(key, default)
        except TypeError:
            try:
                return getter(key)
            except Exception:  # noqa: BLE001 - 测试替身签名不一致
                return default
        except Exception:  # noqa: BLE001 - 配置读取失败按默认
            return default
    return default


def _as_bool(value: Any, default: bool = False) -> bool:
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


def memory_master_enabled(config: Any) -> bool:
    """记忆总开关（``chat_memory_enabled``，默认开）。"""
    return _as_bool(_config_get(config, "chat_memory_enabled", True), True)


def memory_external_write_enabled(config: Any) -> bool:
    """外部来源写入开关：总开关与 ``chat_memory_external_write`` 必须同时开。"""
    if not memory_master_enabled(config):
        return False
    return _as_bool(_config_get(config, "chat_memory_external_write", True), True)


#: 兼容不同命名习惯的别名
external_write_enabled = memory_external_write_enabled


def memory_semantic_enabled(config: Any) -> bool:
    return _as_bool(_config_get(config, "memory_semantic_enabled", True), True)


def resolve_character_id(config: Any, fallback: str = "shenshen") -> str:
    """按聊天/语音同一口径解析当前角色 ID（配置读取失败回退默认角色）。"""
    raw = _config_get(config, "character", None)
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    try:
        from pet.chat.ai_context import resolve_character_id as _resolve

        value = str(_resolve(config) or "").strip()
        if value:
            return value
    except Exception:  # noqa: BLE001 - 无 chat 变体/测试替身回退
        pass
    return fallback


def build_memory_service(
    config: Any,
    *,
    character_id: str | None = None,
    channel: str = "chat",
    semantic_enabled: bool | None = None,
) -> MemoryService | None:
    """按配置构建 ``MemoryService``；缺配置目录/构建失败返回 ``None``。"""
    if config is None:
        return None
    config_dir = getattr(config, "dir", None)
    if config_dir is None and isinstance(config, Mapping):
        config_dir = (
            config.get("dir") or config.get("config_dir") or config.get("data_dir")
        )
    if not config_dir:
        return None
    char = str(character_id or resolve_character_id(config) or "default")
    semantic = (
        memory_semantic_enabled(config)
        if semantic_enabled is None
        else bool(semantic_enabled)
    )
    try:
        return MemoryService.for_config(
            config,
            character_id=char,
            channel=channel,
            semantic_enabled=semantic,
        )
    except Exception as exc:  # noqa: BLE001 - 记忆服务不可用不得阻断主流程
        log.warning("外部记忆服务初始化失败: %s", type(exc).__name__)
        return None


def _invoke(fn: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
    """按可调用对象签名过滤 kwargs（兼容测试替身/简化 fake 签名）。"""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(*args, **kwargs)
    params = sig.parameters
    has_var_kw = any(
        param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()
    )
    if has_var_kw:
        return fn(*args, **kwargs)
    filtered = {name: value for name, value in kwargs.items() if name in params}
    return fn(*args, **filtered)


def _last_entry(result: Any, fallback_text: str = "") -> Any:
    if result is None:
        return None
    entries = getattr(result, "entries", None)
    if entries:
        return entries[-1]
    if isinstance(result, Mapping):
        if result.get("entries"):
            return result["entries"][-1]
        if result.get("id"):
            return result
    if isinstance(result, (list, tuple)) and result:
        return result[-1]
    return result if not fallback_text else None


def _parse_ts(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    raw = str(value or "").strip()
    if not raw:
        return 0.0
    try:
        return datetime.fromisoformat(raw).timestamp()
    except ValueError:
        return 0.0


def _now_moment(now: Any = None) -> datetime:
    if isinstance(now, datetime):
        return now if now.tzinfo else now.astimezone()
    if isinstance(now, (int, float)):
        return extract._moment(now)  # noqa: SLF001 - 与 extract 时间口径共用
    return datetime.now().astimezone()


# ---------------------------------------------------------------- 基类
def _looks_like_memory_service(value: Any) -> bool:
    if value is None or isinstance(value, (str, bytes, Mapping)):
        return False
    if hasattr(value, "dir") or callable(getattr(value, "get", None)):
        return False
    return any(
        callable(getattr(value, name, None))
        for name in (
            "remember_file",
            "remember_danmaku",
            "remember_screen",
            "apply_ops",
        )
    )


class _ExternalSink:
    """外部来源 sink 基类：开关门禁 + 惰性 MemoryService + 异常兜底。"""

    channel = "chat"

    def __init__(
        self,
        config: Any = None,
        *,
        memory_service: Any = None,
        service: Any = None,
        character_id: str | None = None,
        character_id_provider: Callable[[], Any] | None = None,
    ) -> None:
        if memory_service is None and service is not None:
            memory_service = service
        if memory_service is None and _looks_like_memory_service(config):
            memory_service = config
            config = None
        self._config = config
        self._injected_service = memory_service
        self._service = memory_service
        self._owned_service = False
        self._character_id = character_id
        self._character_id_provider = (
            character_id_provider if callable(character_id_provider) else None
        )
        self._lock = threading.RLock()

    @property
    def config(self) -> Any:
        return self._config

    @property
    def memory_service(self) -> Any:
        return (
            self._injected_service
            if self._injected_service is not None
            else self._service
        )

    def enabled(self) -> bool:
        return memory_external_write_enabled(self._config)

    def _resolve_character(self) -> str:
        if self._character_id_provider is not None:
            try:
                value = self._character_id_provider()
                if value:
                    return str(value)
            except Exception:  # noqa: BLE001 - 身份解析失败回退配置
                pass
        if self._character_id:
            return str(self._character_id)
        return resolve_character_id(self._config)

    def _get_service(self) -> Any:
        if not self.enabled():
            return None
        if self._injected_service is not None:
            return self._injected_service
        with self._lock:
            if self._service is not None:
                return self._service
            service = build_memory_service(
                self._config,
                character_id=self._resolve_character(),
                channel=self.channel,
            )
            if service is None:
                return None
            self._service = service
            self._owned_service = True
            return service

    def close(self) -> None:
        with self._lock:
            service = self._service
            owned = self._owned_service
            self._service = None
            self._owned_service = False
        if owned and service is not None:
            try:
                service.close()
            except Exception:  # noqa: BLE001 - 关闭失败不影响主流程
                pass


# ---------------------------------------------------------------- 文件卡
def _call_remember_file(
    service: Any,
    filename: Any,
    sha256: Any,
    summary: Any,
    key_points: Any = None,
    *,
    source_id: str | None = None,
    now: Any = None,
) -> Any:
    fn = getattr(service, "remember_file", None)
    if callable(fn):
        kwargs: dict[str, Any] = {"source_id": source_id}
        if now is not None:
            kwargs["now"] = now
        return _invoke(fn, (filename, sha256, summary, key_points), kwargs)
    apply_ops = getattr(service, "apply_ops", None)
    if callable(apply_ops):
        moment = _now_moment(now)
        card = extract.build_file_card(
            filename, sha256, summary, key_points, now=moment, source_id=source_id
        )
        if card is None:
            return None
        result = _invoke(
            apply_ops,
            ([{"op": "ADD", **card}],),
            {
                "source_type": "file",
                "trust": "external",
                "actor": "file",
                "now": moment.isoformat(),
            },
        )
        return _last_entry(result, str(card.get("text") or ""))
    return None


class FileMemorySink(_ExternalSink):
    """文件解读完成写文件卡（external + fact + private，TTL 90 天，不存全文）。"""

    channel = "file"

    def record(
        self,
        filename: Any,
        sha256: Any,
        summary: Any,
        key_points: Any = None,
        *,
        source_id: str | None = None,
        now: Any = None,
    ) -> Any:
        if not self.enabled():
            return None
        service = self._get_service()
        if service is None:
            return None
        try:
            return _call_remember_file(
                service,
                filename,
                sha256,
                summary,
                key_points,
                source_id=source_id,
                now=now,
            )
        except Exception as exc:  # noqa: BLE001 - 写记忆失败不得打断文件解读
            log.warning("文件卡记忆写入失败: %s", type(exc).__name__)
            return None

    remember = record
    remember_file = record


# ---------------------------------------------------------------- 弹幕
def _danmaku_event_text(event: Mapping[str, Any]) -> str:
    for key in ("text", "content", "message"):
        value = event.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _normalize_danmaku_event(event: Any) -> dict[str, Any] | None:
    if not isinstance(event, Mapping):
        return None
    kind = str(event.get("type") or event.get("kind") or "").strip().lower()
    if kind not in _DANMAKU_EVENT_TYPES:
        return None
    item = dict(event)
    if not kind:
        return None
    who = str(
        item.get("who") or item.get("speaker") or item.get("nickname")
        or item.get("nick") or ""
    ).strip()
    if not who:
        for key in ("user_id", "uid", "user"):
            value = str(item.get(key) or "").strip()
            if value:
                who = value
                break
    if who:
        item.setdefault("who", who)
        item["speaker"] = who
        if not any(
            item.get(key)
            for key in ("user_id", "uid", "user", "nickname", "nick")
        ):
            item["user"] = who
    if kind in ("gift", "guard") and not item.get("kind"):
        item["kind"] = kind
    text_value = _danmaku_event_text(item)
    gift = item.get("gift") or item.get("gift_name")
    if not text_value and not gift:
        return None
    return item


def _call_remember_danmaku(
    service: Any,
    *,
    events: Any = None,
    text_value: str | None = None,
    session_id: str = "",
    meta: Mapping[str, Any] | None = None,
    single: bool | None = None,
    now: Any = None,
) -> Any:
    fn = getattr(service, "remember_danmaku", None)
    if callable(fn):
        kwargs: dict[str, Any] = {"session_id": session_id}
        if meta is not None:
            kwargs["meta"] = dict(meta)
        if single is not None:
            kwargs["single"] = single
        if now is not None:
            kwargs["now"] = now
        if text_value is not None:
            kwargs["text"] = text_value
            return _invoke(fn, (), kwargs)
        return _invoke(fn, (list(events or []),), kwargs)
    apply_ops = getattr(service, "apply_ops", None)
    if not callable(apply_ops):
        return None
    moment = _now_moment(now)
    if text_value is not None:
        entry = extract.build_danmaku_single(
            text_value, session_id=session_id, now=moment, meta=meta
        )
    else:
        entry = extract.build_danmaku_digest(
            list(events or []), session_id=session_id, now=moment
        )
    if entry is None:
        return None
    result = _invoke(
        apply_ops,
        ([{"op": "ADD", **entry}],),
        {
            "source_type": "danmaku",
            "trust": "external",
            "actor": "danmaku",
            "now": moment.isoformat(),
        },
    )
    return _last_entry(result, str(entry.get("text") or ""))


class DanmakuMemorySink(_ExternalSink):
    """弹幕记忆 sink：批次/场次聚合 + 明确记忆单条写入。

    - 普通弹幕进入批次缓冲，窗口到期/达到批量上限/flush/stop 时聚合为 topic
      摘要（external + topic + public，TTL 7 天），限频与内容签名去重由
      ``DanmakuAggregator`` 负责，不落任何刷屏原文；
    - 仅明确「记住/我是…」且过相关性门（默认 ``extract.danmaku_relevance``）的
      单条才额外写 fact（仍为 external + public）；
    - 开关关闭时 ``ingest`` 直接 no-op；服务不可用/写入异常只记日志不抛出。
    """

    channel = "danmaku"

    def __init__(
        self,
        config: Any = None,
        *,
        memory_service: Any = None,
        service: Any = None,
        session_id: str = "",
        batch_window_seconds: float | None = None,
        min_interval_seconds: float = DANMAKU_MIN_INTERVAL_SECONDS,
        relevance_gate: Callable[[str, Mapping[str, Any]], Any] | None = None,
        min_relevance: float = DANMAKU_MIN_RELEVANCE,
        max_batch_events: int = 50,
        max_topics: int = DANMAKU_DEFAULT_MAX_TOPICS,
        max_gifts: int = DANMAKU_DEFAULT_MAX_GIFTS,
        clock: Callable[[], float] | None = None,
        character_id: str | None = None,
        character_id_provider: Callable[[], Any] | None = None,
        aggregator: DanmakuAggregator | None = None,
    ) -> None:
        super().__init__(
            config,
            memory_service=memory_service,
            service=service,
            character_id=character_id,
            character_id_provider=character_id_provider,
        )
        sid = str(session_id or "").strip()
        if not sid:
            platform = str(
                _config_get(config, "voice_chat_danmaku_platform", "") or ""
            ).strip()
            room = str(
                _config_get(config, "voice_chat_danmaku_room_id", "") or ""
            ).strip()
            sid = f"{platform}:{room}" if platform and room else "danmaku"
        self.session_id = sid
        if batch_window_seconds is None:
            raw_ms = _config_get(
                config, "voice_chat_danmaku_batch_window_ms", 2000.0
            )
            try:
                window_ms = float(raw_ms)
            except (TypeError, ValueError):
                window_ms = 2000.0
            batch_window_seconds = max(0.0, window_ms / 1000.0)
        self.batch_window_seconds = max(0.0, float(batch_window_seconds))
        self._batch_window_seconds = self.batch_window_seconds
        self._clock = clock or time.time
        self._aggregator = aggregator or DanmakuAggregator(
            None,
            min_interval_seconds=min_interval_seconds,
            clock=self._clock,
            max_topics=max_topics,
            max_gifts=max_gifts,
        )
        self._relevance_gate = relevance_gate
        self._min_relevance = float(min_relevance)
        self._max_batch_events = max(1, int(max_batch_events))
        self._pending: list[dict[str, Any]] = []
        self._batch_started: float | None = None
        self._buffer_lock = threading.RLock()

    def _timestamp(self, now: Any) -> float:
        if isinstance(now, datetime):
            return _now_moment(now).timestamp()
        if isinstance(now, (int, float)):
            return float(now)
        return float(self._clock())

    def _write_batch(self, service: Any, batch: list[dict[str, Any]], now: Any) -> Any:
        if not batch:
            return None
        try:
            entry = self._aggregator.ingest(self.session_id, batch, now=now)
        except Exception as exc:  # noqa: BLE001 - 聚合异常不得打断主流程
            log.warning("弹幕摘要聚合失败: %s", type(exc).__name__)
            return None
        if entry is None:
            return None
        try:
            return _call_remember_danmaku(
                service,
                events=batch,
                session_id=self.session_id,
                single=False,
                now=now,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("弹幕摘要记忆写入失败: %s", type(exc).__name__)
            return None

    def ingest(self, event: Any, *, now: Any = None) -> Any:
        """接收一条（或一批）弹幕事件：明确记忆即时单条，其余进批次缓冲/按窗口落摘要。"""
        if isinstance(event, (list, tuple)):
            result = None
            for item in event:
                value = self.ingest(item, now=now)
                if value is not None:
                    result = value
            return result
        if not self.enabled():
            return None
        service = self._get_service()
        if service is None:
            return None
        item = _normalize_danmaku_event(event)
        if item is None:
            return None
        ts = self._timestamp(now)
        moment = now if isinstance(now, datetime) else _now_moment(ts)
        single_entry = None
        single_handled = False
        text_value = _danmaku_event_text(item)
        if text_value and extract.should_store_danmaku_single(
            text_value,
            item,
            relevance_gate=self._relevance_gate,
            min_relevance=self._min_relevance,
        ):
            single_handled = True
            try:
                single_entry = _call_remember_danmaku(
                    service,
                    text_value=text_value,
                    session_id=self.session_id,
                    meta=item,
                    single=True,
                    now=moment,
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("弹幕单条记忆写入失败: %s", type(exc).__name__)
        if single_handled:
            return single_entry
        batches: list[list[dict[str, Any]]] = []
        with self._buffer_lock:
            if (
                self._pending
                and self._batch_window_seconds > 0
                and self._batch_started is not None
                and ts - self._batch_started >= self._batch_window_seconds
            ):
                batches.append(self._pending)
                self._pending = []
                self._batch_started = None
            if self._batch_started is None:
                self._batch_started = ts
            self._pending.append(item)
            if (
                self._batch_window_seconds <= 0
                or len(self._pending) >= self._max_batch_events
            ):
                batches.append(self._pending)
                self._pending = []
                self._batch_started = None
        last = None
        for batch in batches:
            result = self._write_batch(service, batch, moment)
            if result is not None:
                last = result
        return single_entry if single_entry is not None else last

    def flush(self, *, now: Any = None) -> Any:
        """立即刷出当前批次；关闭开关/无服务/无待写事件返回 None。"""
        if not self.enabled():
            with self._buffer_lock:
                self._pending = []
                self._batch_started = None
            return None
        service = self._get_service()
        if service is None:
            with self._buffer_lock:
                self._pending = []
                self._batch_started = None
            return None
        with self._buffer_lock:
            batch = self._pending
            self._pending = []
            self._batch_started = None
        if not batch:
            return None
        moment = _now_moment(now) if now is not None else _now_moment()
        return self._write_batch(service, batch, moment)

    def clear(self) -> bool:
        """清除当前角色的弹幕记忆条目（保留其它来源）。"""
        service = self._injected_service
        if service is None:
            service = self._service
        owned = False
        if service is None:
            if self._config is None:
                return True
            service = build_memory_service(
                self._config,
                character_id=self._resolve_character(),
                channel=self.channel,
            )
            owned = service is not None
        if service is None:
            return False
        try:
            return _clear_entries_by_source(
                service,
                source_types=("danmaku",),
                character_id=self._resolve_character(),
            )
        finally:
            if owned:
                try:
                    service.close()
                except Exception:  # noqa: BLE001
                    pass

    def close(self) -> None:
        try:
            self.flush()
        except Exception:  # noqa: BLE001
            pass
        super().close()

    on_event = ingest
    handle = ingest
    record = ingest
    add_event = ingest
    add = ingest


# ---------------------------------------------------------------- 屏幕元数据
def _zero_similarity(left: Any, right: Any) -> float:
    """屏幕元数据只按同文本精确去重：语义相似会把不同进程/活动合并成旧条目。"""
    return 0.0


def _call_remember_screen(
    service: Any,
    process: Any,
    activity: Any,
    *,
    source_type: str = "screen",
    now: Any = None,
) -> Any:
    moment = _now_moment(now)
    fn = getattr(service, "remember_screen", None)
    if callable(fn):
        kwargs: dict[str, Any] = {"source_type": source_type}
        if now is not None:
            kwargs["now"] = moment
        return _invoke(fn, (process, activity), kwargs)
    entry = extract.build_screen_entry(
        process, activity, source_type=source_type, now=moment
    )
    if entry is None:
        return None
    apply_ops = getattr(service, "apply_ops", None)
    if callable(apply_ops):
        result = _invoke(
            apply_ops,
            ([{"op": "ADD", **entry}],),
            {
                "source_type": source_type,
                "trust": "external",
                "actor": source_type,
                "now": moment.isoformat(),
                "similarity": _zero_similarity,
            },
        )
        out = _last_entry(result, str(entry.get("text") or ""))
        if (
            out is not None
            and source_type == "proactive"
            and getattr(out, "valid_to", None) is None
        ):
            deadline = policy.ttl_deadline("screen", getattr(out, "created_at", None))
            store = getattr(service, "store", None)
            updater = getattr(store, "update_entry", None)
            if callable(updater) and deadline:
                try:
                    updated = updater(out.id, actor=source_type, valid_to=deadline)
                    if updated is not None:
                        out = updated
                except Exception:  # noqa: BLE001 - TTL 补写失败不阻断写入
                    pass
        return out
    add = getattr(service, "add", None)
    if callable(add):
        kwargs = {
            "layer": "fact",
            "source_type": source_type,
            "trust": "external",
            "visibility": "private",
            "meta": dict(entry.get("meta") or {}),
            "source_id": str(entry.get("source_id") or ""),
            "source_name": str(entry.get("source_name") or ""),
            "evidence": list(entry.get("evidence") or []),
            "now": moment,
        }
        return _invoke(add, (entry["text"],), kwargs)
    return None


class ScreenMemorySink(_ExternalSink):
    """屏幕/主动识屏元数据 sink：只写进程名 + 活动分类，TTL 1 天。

    ``record(process, title, activity)`` 保留旧调用签名；``title`` 仅作兼容占位，
    **永不写入**（窗口标题可能含文档名/网页标题等敏感信息）。
    """

    channel = "screen"

    def __init__(
        self,
        config: Any = None,
        *,
        memory_service: Any = None,
        service: Any = None,
        source_type: str = "screen",
        character_id: str | None = None,
        character_id_provider: Callable[[], Any] | None = None,
        clock: Callable[[], Any] | None = None,
        max_entries: int | None = None,
    ) -> None:
        super().__init__(
            config,
            memory_service=memory_service,
            service=service,
            character_id=character_id,
            character_id_provider=character_id_provider,
        )
        kind = str(source_type or "screen").strip().lower()
        self.source_type = kind if kind in _SCREEN_SOURCE_TYPES else "screen"
        self._clock = clock
        self.max_entries = max_entries

    def _now(self, now: Any = None) -> datetime:
        if now is not None:
            return _now_moment(now)
        if self._clock is not None:
            try:
                return _now_moment(self._clock())
            except Exception:  # noqa: BLE001
                pass
        return datetime.now().astimezone()

    def record(
        self,
        process: Any,
        title: Any = "",
        activity: Any = "",
        *,
        source_type: str | None = None,
        now: Any = None,
    ) -> Any:
        if not self.enabled():
            return None
        service = self._get_service()
        if service is None:
            return None
        kind = str(source_type or self.source_type).strip().lower()
        if kind not in _SCREEN_SOURCE_TYPES:
            kind = self.source_type
        try:
            return _call_remember_screen(
                service,
                process,
                activity,
                source_type=kind,
                now=self._now(now),
            )
        except Exception as exc:  # noqa: BLE001 - 识屏记忆失败不得打断主流程
            log.warning("屏幕元数据记忆写入失败: %s", type(exc).__name__)
            return None

    def record_process(
        self, process: Any, activity: Any = "", *, now: Any = None
    ) -> Any:
        return self.record(process, "", activity, now=now)

    remember = record
    remember_screen = record

    def load(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        """读取屏幕元数据（按时间倒序；含旧迁移的 proactive_events）。"""
        service = self._injected_service
        if service is None:
            service = self._service
        if service is None:
            service = self._get_service()
        if service is None:
            return []
        moment = self._now()
        items: list[tuple[float, dict[str, Any]]] = []
        loader = getattr(service, "load", None)
        if callable(loader):
            try:
                raw_entries = _invoke(loader, (), {})
            except Exception:  # noqa: BLE001
                raw_entries = []
            for raw in raw_entries or []:
                if not isinstance(raw, Mapping):
                    continue
                source = str(raw.get("source_type") or "screen").strip().lower()
                if source not in _SCREEN_SOURCE_TYPES:
                    continue
                status = str(raw.get("status") or "active").strip().lower()
                if status in ("deleted", "archived"):
                    continue
                if extract.entry_expired(dict(raw), moment) or text.is_expired(
                    dict(raw), moment
                ):
                    continue
                meta = raw.get("meta")
                meta = meta if isinstance(meta, Mapping) else {}
                process = str(
                    meta.get("process") or raw.get("source_id") or ""
                ).strip()
                activity = str(meta.get("activity") or "").strip()
                if not process and not activity:
                    continue
                ts = _parse_ts(raw.get("created_at") or raw.get("updated_at"))
                item = {
                    "ts": ts,
                    "process": process,
                    "activity": activity,
                    "source_type": source,
                }
                entry_id = raw.get("id")
                if entry_id:
                    item["id"] = str(entry_id)
                items.append((ts, item))
        store = getattr(service, "store", None)
        lister = getattr(store, "list_proactive_events", None)
        if callable(lister):
            try:
                events = _invoke(lister, (), {"limit": None})
            except Exception:  # noqa: BLE001
                events = []
            for event in events or []:
                ts = float(getattr(event, "ts", 0.0) or 0.0)
                process = str(getattr(event, "process", "") or "").strip()
                activity = str(getattr(event, "activity", "") or "").strip()
                if not process and not activity:
                    continue
                items.append(
                    (
                        ts,
                        {
                            "ts": ts,
                            "process": process,
                            "activity": activity,
                            "source_type": "proactive",
                        },
                    )
                )
        items.sort(key=lambda pair: pair[0], reverse=True)
        result = [item for _ts, item in items]
        if limit is not None:
            result = result[: max(0, int(limit))]
        return result

    def latest(self) -> dict[str, Any] | None:
        items = self.load(limit=1)
        return items[0] if items else None

    def clear(self) -> bool:
        service = self._injected_service
        if service is None:
            service = self._service
        owned = False
        if service is None:
            if self._config is None:
                return True
            service = build_memory_service(
                self._config,
                character_id=self._resolve_character(),
                channel=self.channel,
            )
            owned = service is not None
        if service is None:
            return False
        try:
            return _clear_screen_memory(service)
        finally:
            if owned:
                try:
                    service.close()
                except Exception:  # noqa: BLE001
                    pass


#: 兼容旧命名
ProactiveMemorySink = ScreenMemorySink


# ---------------------------------------------------------------- 清理
def _clear_entries_by_source(
    service: Any,
    *,
    source_types: tuple[str, ...],
    character_id: str | None = None,
) -> bool:
    store = getattr(service, "store", None)
    if store is None:
        return False
    try:
        entries = store.list_entries(character_id, include_deleted=True)
        targets = [
            entry
            for entry in entries
            if str(getattr(entry, "source_type", "") or "").lower()
            in source_types
        ]
        with store.transaction():
            for entry in targets:
                store.delete_entry(entry.id, actor="user", hard=True)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("清理记忆源失败: %s", type(exc).__name__)
        return False


def _clear_screen_memory(service: Any) -> bool:
    store = getattr(service, "store", None)
    if store is None:
        return False
    try:
        entries = store.list_entries(None, include_deleted=True)
        targets = [
            entry
            for entry in entries
            if str(getattr(entry, "source_type", "") or "").lower()
            in _SCREEN_SOURCE_TYPES
        ]
        with store.transaction():
            for entry in targets:
                store.delete_entry(entry.id, actor="user", hard=True)
            conn = getattr(store, "_connection", None)
            connection = conn() if callable(conn) else None
            if connection is not None:
                connection.execute("DELETE FROM proactive_events")
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("清空主动识屏记忆失败: %s", type(exc).__name__)
        return False


def clear_proactive_memory(config: Any, *, character_id: str | None = None) -> bool:
    """清空主动识屏陪伴记忆（proactive_events + screen/proactive 条目）。

    返回本次是否确实清空；失败（DB 不可用/被锁/异常）如实返回 ``False``，由设置页
    走可见的失败提示，绝不静默假装成功。旧 ``proactive_screen_memory.json`` 由
    ``MemoryService`` 构造时一次性迁移后随事件一并清除。
    """
    if config is None:
        return False
    service = build_memory_service(
        config,
        character_id=character_id or resolve_character_id(config),
        channel="screen",
    )
    if service is None:
        return False
    try:
        return _clear_screen_memory(service)
    finally:
        try:
            service.close()
        except Exception:  # noqa: BLE001
            pass


def clear_danmaku_memory(config: Any, *, character_id: str | None = None) -> bool:
    """清除弹幕记忆条目（按当前角色；失败返回 False）。"""
    if config is None:
        return False
    service = build_memory_service(
        config,
        character_id=character_id or resolve_character_id(config),
        channel="danmaku",
    )
    if service is None:
        return False
    try:
        return _clear_entries_by_source(
            service,
            source_types=("danmaku",),
            character_id=character_id or resolve_character_id(config),
        )
    finally:
        try:
            service.close()
        except Exception:  # noqa: BLE001
            pass


__all__ = [
    "DanmakuMemorySink",
    "FileMemorySink",
    "ProactiveMemorySink",
    "ScreenMemorySink",
    "build_memory_service",
    "clear_danmaku_memory",
    "clear_proactive_memory",
    "external_write_enabled",
    "memory_external_write_enabled",
    "memory_master_enabled",
    "memory_semantic_enabled",
    "resolve_character_id",
]
