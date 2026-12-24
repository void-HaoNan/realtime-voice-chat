# -*- coding: utf-8 -*-
"""sleep-time 记忆整理调度（纯标准库，零 Qt；可注入 clock / 定时器事件）。

职责：
- 空闲 10 分钟或每日单飞触发一次 ``MemoryService.consolidate``；
- 应用启动 / 空闲由宿主 QTimer 事件驱动，每日最多一次（状态落盘，跨重启也生效）；
- 尊重 ``chat_memory_enabled`` / ``chat_memory_auto_extract``，任一关闭不触发；
- 单飞防重入（实例内 + 进程内按记忆库路径），并发触发立即跳过；
- LLM 可选：仅当配置了共用聊天 provider 时才传入轻量 ``llm_call``；未配置时
  ``llm_call=None``，只做本地去重、不联网；每次最多 1 次 LLM / 20 条由
  ``consolidate`` 自身硬约束保证；
- 任何异常静默（只写日志），不阻塞 UI/语音/退出；
- 退出收口 ``shutdown``：停止注入的定时器、有界等待在途任务、以有界超时执行
  ``flush()``（``MemoryService.flush`` → ``wal_checkpoint(PASSIVE)``）。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

log = logging.getLogger(__name__)

#: 空闲阈值：10 分钟无活动即可整理（§3.2）。
IDLE_SECONDS = 600.0
#: 退出收口默认总预算（秒）：有界，不拖慢退出。
SHUTDOWN_TIMEOUT = 0.5
#: 调度状态文件（每日一次跨重启持久化；按实例后缀隔离）。
STATE_FILE_NAME = "memory-consolidate.json"
#: 单次 LLM 输出读取上限（与 chat 记忆提炼同口径，避免异常长输出占内存）。
_RESPONSE_CHAR_LIMIT = 16000
_LLM_MAX_TOKENS = 2048

#: 进程内单飞登记：正在整理的记忆库标识集合（跨调度器实例防重入）。
_ACTIVE_KEYS: set[str] = set()
_ACTIVE_LOCK = threading.Lock()


def _config_value(config: Any, key: str, default: Any = None) -> Any:
    if config is None:
        return default
    getter = getattr(config, "get", None)
    if callable(getter):
        try:
            return getter(key, default)
        except TypeError:
            try:
                return getter(key)
            except Exception:  # noqa: BLE001 - 测试替身签名不一致
                return default
        except Exception:  # noqa: BLE001
            return default
    if isinstance(config, Mapping):
        return config.get(key, default)
    return default


def _bool_value(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        raw = value.strip().lower()
        if raw in ("0", "false", "no", "off", ""):
            return False
        if raw in ("1", "true", "yes", "on"):
            return True
        return default
    try:
        return bool(value)
    except Exception:  # noqa: BLE001
        return default


def scheduler_enabled(config: Any) -> bool:
    """总开关、自动提取开关与 chat 模块激活同时开启才允许整理（默认开）。"""
    try:
        from ..feature_activation import is_active

        if not is_active("chat"):
            return False
    except Exception:  # noqa: BLE001 - 无功能快照（测试/独立脚本）按激活处理
        pass
    if not _bool_value(_config_value(config, "chat_memory_enabled", True), True):
        return False
    if not _bool_value(_config_value(config, "chat_memory_auto_extract", True), True):
        return False
    return True


def _resolve_state_path(config: Any, explicit: Any = None) -> Path | None:
    if explicit is not None:
        raw = str(explicit).strip()
        return Path(raw) if raw else None
    dir_raw = getattr(config, "dir", None)
    if not dir_raw and isinstance(config, Mapping):
        dir_raw = config.get("dir") or config.get("config_dir")
    if not dir_raw:
        return None
    instance = str(getattr(config, "instance_id", "") or "").strip()
    if not instance and isinstance(config, Mapping):
        instance = str(config.get("instance_id") or "").strip()
    if instance:
        stem = Path(STATE_FILE_NAME).stem
        name = f"{stem}-{instance}.json"
    else:
        name = STATE_FILE_NAME
    return Path(dir_raw) / name


def _load_last_run_date(path: Path | None) -> str:
    if path is None:
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 状态缺失/损坏按未运行处理
        return ""
    if isinstance(data, Mapping):
        return str(data.get("last_run_date") or "")
    return ""


def _save_state(path: Path | None, payload: Mapping[str, Any]) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(dict(payload), ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001 - 状态落盘失败不阻断整理
        log.debug("记忆整理调度状态写入失败: %s", path, exc_info=True)


def _coerce_now(value: Any, clock: Callable[[], Any]) -> datetime:
    if isinstance(value, datetime):
        return value
    if value is not None:
        try:
            return datetime.fromisoformat(str(value))
        except Exception:  # noqa: BLE001
            pass
    raw = clock()
    if isinstance(raw, datetime):
        return raw
    try:
        return datetime.fromisoformat(str(raw))
    except Exception:  # noqa: BLE001
        return datetime.now().astimezone()


def _seconds_between(later: datetime, earlier: datetime) -> float:
    try:
        return (later - earlier).total_seconds()
    except TypeError:
        return (later.replace(tzinfo=None) - earlier.replace(tzinfo=None)).total_seconds()


def _close_service(service: Any) -> None:
    close_fn = getattr(service, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:  # noqa: BLE001
            log.debug("关闭整理用记忆服务失败", exc_info=True)


def build_chat_llm_call(
    config: Any,
    *,
    provider: Any = None,
    provider_config: Any = None,
) -> Callable[[list[dict[str, str]]], str] | None:
    """按共用聊天 provider 构造轻量非流式 ``llm_call``；未配置时返回 None。

    - 复用 ``pet.chat.ai_context.resolve_ai_context`` 的统一 provider/key 解析；
    - 未配置 provider 或没有 API Key → 返回 None（调用方退化为只做本地去重、不联网）；
    - 优先 ``provider._complete_json``（联网检索同款非流式路径），否则 drain
      ``provider.stream``；不新建网络层、不重试（单次调用预算由 consolidate 约束）。
    """
    if provider is None or provider_config is None:
        try:
            from ..chat.ai_context import resolve_ai_context

            ctx = resolve_ai_context(config)
        except Exception:  # noqa: BLE001 - 未配置/配置损坏按无 provider
            return None
        if provider is None:
            provider = ctx.provider
        if provider_config is None:
            provider_config = ctx.provider
    if provider is None or provider_config is None:
        return None
    api_key = str(getattr(provider_config, "api_key", "") or "").strip()
    if not api_key:
        resolver = getattr(config, "resolve_api_key", None)
        if callable(resolver):
            try:
                api_key = str(resolver(provider_config) or "").strip()
            except Exception:  # noqa: BLE001
                api_key = ""
        if api_key:
            try:
                import copy

                provider_config = copy.copy(provider_config)
                provider_config.api_key = api_key
            except Exception:  # noqa: BLE001
                return None
    if not api_key:
        return None
    complete_json = getattr(provider, "_complete_json", None)
    stream = getattr(provider, "stream", None)
    if not callable(complete_json) and not callable(stream):
        return None

    def _llm_call(messages: list[dict[str, str]]) -> str:
        if callable(complete_json):
            payload: dict[str, Any] = {
                "model": getattr(provider_config, "model", ""),
                "messages": messages,
                "stream": False,
                "max_tokens": _LLM_MAX_TOKENS,
                "temperature": 0.2,
            }
            try:
                from ..chat.providers import thinking_payload

                payload.update(thinking_payload(provider_config, force_disable=True))
            except Exception:  # noqa: BLE001 - 旧/替身 provider 无思考参数
                pass
            message = complete_json(payload, provider_config, None)
            if isinstance(message, Mapping):
                content = message.get("content") or ""
            elif isinstance(message, str):
                content = message
            else:
                content = ""
            return str(content)[:_RESPONSE_CHAR_LIMIT]
        cancel = threading.Event()
        parts: list[str] = []
        used = 0
        for chunk in stream(messages, provider_config, cancel):
            if not isinstance(chunk, str):
                continue
            parts.append(chunk)
            used += len(chunk)
            if used > _RESPONSE_CHAR_LIMIT:
                cancel.set()
                break
        return "".join(parts)[:_RESPONSE_CHAR_LIMIT]

    return _llm_call


class MemoryScheduler:
    """sleep-time 记忆整理调度器（纯逻辑；Qt 宿主只负责喂 timer/空闲事件）。"""

    def __init__(
        self,
        config: Any,
        *,
        memory_service: Any = None,
        memory_service_factory: Callable[[], Any] | None = None,
        llm_call_factory: Callable[[], Callable[[list[dict[str, str]]], Any] | None]
        | None = None,
        clock: Callable[[], Any] | None = None,
        idle_seconds: float = IDLE_SECONDS,
        spawn: Callable[[Callable[[], None]], Any] | None = None,
        state_path: Any = None,
        timer_stop: Callable[[], None] | None = None,
    ) -> None:
        self.config = config
        self._memory_service = memory_service
        self._memory_service_factory = memory_service_factory
        self._llm_call_factory = llm_call_factory
        self._clock = clock if callable(clock) else (lambda: datetime.now().astimezone())
        self.idle_seconds = max(0.0, float(idle_seconds))
        self._spawn = spawn if callable(spawn) else self._default_spawn
        self._state_path = _resolve_state_path(config, state_path)
        self._timer_stop = timer_stop
        self._lock = threading.RLock()
        self._closed = False
        self._started = False
        self._running = False
        self._thread: threading.Thread | None = None
        self._last_activity = _coerce_now(None, self._clock)
        self._last_run_date = _load_last_run_date(self._state_path)
        self._last_run_at: datetime | None = None
        self._last_result: Any = None
        self._last_error = ""
        self.runs = 0
        self._flight_key = self._build_flight_key()

    # ------------------------------------------------------------ 属性
    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def running(self) -> bool:
        return self._running

    @property
    def last_run_date(self) -> str:
        return self._last_run_date

    @property
    def last_run_at(self) -> datetime | None:
        return self._last_run_at

    @property
    def last_result(self) -> Any:
        return self._last_result

    @property
    def last_error(self) -> str:
        return self._last_error

    @property
    def state_path(self) -> Path | None:
        return self._state_path

    def _build_flight_key(self) -> str:
        db_path = getattr(self._memory_service, "db_path", None)
        if db_path:
            try:
                return "db:" + os.path.normcase(os.path.abspath(str(db_path)))
            except Exception:  # noqa: BLE001
                return "db:" + str(db_path)
        dir_raw = getattr(self.config, "dir", None)
        if not dir_raw and isinstance(self.config, Mapping):
            dir_raw = self.config.get("dir") or self.config.get("config_dir")
        if dir_raw:
            instance = str(getattr(self.config, "instance_id", "") or "").strip()
            if not instance and isinstance(self.config, Mapping):
                instance = str(self.config.get("instance_id") or "").strip()
            try:
                base = os.path.normcase(os.path.abspath(str(dir_raw)))
            except Exception:  # noqa: BLE001
                base = str(dir_raw)
            return f"cfg:{base}|{instance}"
        return f"id:{id(self)}"

    @staticmethod
    def _default_spawn(fn: Callable[[], None]) -> threading.Thread:
        thread = threading.Thread(target=fn, name="memory-consolidate", daemon=True)
        thread.start()
        return thread

    # ------------------------------------------------------------ 事件入口
    def note_activity(self, now: Any = None) -> None:
        """宿主报告用户活动：重置空闲计时。"""
        moment = _coerce_now(now, self._clock)
        with self._lock:
            self._last_activity = moment

    def start(self, now: Any = None) -> bool:
        """应用启动事件：首次调用按配置尝试一次每日整理（幂等）。"""
        moment = _coerce_now(now, self._clock)
        with self._lock:
            if self._closed:
                return False
            first = not self._started
            self._started = True
            self._last_activity = moment
        if not first:
            return False
        return self.request("startup", now=moment)

    def tick(
        self,
        now: Any = None,
        *,
        idle_seconds: float | None = None,
    ) -> bool:
        """定时器事件：空闲达到阈值时尝试整理；``idle_seconds`` 可由宿主检测注入。"""
        moment = _coerce_now(now, self._clock)
        if idle_seconds is None:
            with self._lock:
                last = self._last_activity
            idle = _seconds_between(moment, last)
        else:
            try:
                idle = float(idle_seconds)
            except (TypeError, ValueError):
                idle = 0.0
        if idle < self.idle_seconds:
            return False
        return self.request("idle", now=moment)

    def request(self, reason: str = "manual", now: Any = None, *, force: bool = False) -> bool:
        """请求一次整理：开关 / 每日一次 / 单飞全过后后台执行，返回是否已调度。"""
        moment = _coerce_now(now, self._clock)
        day = moment.date().isoformat()
        with self._lock:
            if self._closed:
                return False
            if not scheduler_enabled(self.config):
                return False
            if self._running:
                return False
            previous_date = self._last_run_date
            previous_run_at = self._last_run_at
            if not force and self._last_run_date == day:
                return False
            key = self._flight_key
            with _ACTIVE_LOCK:
                if key in _ACTIVE_KEYS:
                    return False
                _ACTIVE_KEYS.add(key)
            self._running = True
            self._last_run_date = day
            self._last_run_at = moment
            self.runs += 1
            self._save_state_locked()
        try:
            spawned = self._spawn(lambda: self._execute(key, reason))
        except Exception as exc:  # noqa: BLE001 - 线程启动失败回滚并静默
            log.warning("记忆整理调度启动失败（已静默）: %s", exc)
            with _ACTIVE_LOCK:
                _ACTIVE_KEYS.discard(key)
            with self._lock:
                self._running = False
                self._last_run_date = previous_date
                self._last_run_at = previous_run_at
                self.runs = max(0, self.runs - 1)
                self._last_error = str(exc)
                self._save_state_locked()
            return False
        if spawned is not None:
            alive = getattr(spawned, "is_alive", None)
            if callable(alive):
                try:
                    if alive():
                        with self._lock:
                            self._thread = spawned
                except Exception:  # noqa: BLE001
                    pass
        return True

    def _save_state_locked(self) -> None:
        payload: dict[str, Any] = {
            "version": 1,
            "last_run_date": self._last_run_date,
        }
        if self._last_run_at is not None:
            payload["last_run_at"] = self._last_run_at.isoformat()
        _save_state(self._state_path, payload)

    # ------------------------------------------------------------ 执行
    def _open_service(self) -> tuple[Any, bool]:
        if self._memory_service is not None:
            return self._memory_service, False
        factory = self._memory_service_factory
        if not callable(factory):
            return None, False
        return factory(), True

    def _resolve_llm_call(self) -> Callable[[list[dict[str, str]]], Any] | None:
        factory = self._llm_call_factory
        if not callable(factory):
            return None
        try:
            llm_call = factory()
        except Exception:  # noqa: BLE001 - provider 解析失败退化为纯本地
            log.debug("记忆整理 LLM provider 解析失败（退化为本地整理）", exc_info=True)
            return None
        return llm_call if callable(llm_call) else None

    def _execute(self, key: str, reason: str) -> None:
        service = None
        owns = False
        try:
            if not scheduler_enabled(self.config):
                return
            try:
                service, owns = self._open_service()
            except Exception as exc:  # noqa: BLE001 - 服务打开失败静默
                log.warning("记忆整理服务打开失败（已静默）: %s", exc)
                with self._lock:
                    self._last_error = str(exc)
                return
            if service is None:
                return
            llm_call = self._resolve_llm_call()
            try:
                result = service.consolidate(llm_call=llm_call)
            except Exception as exc:  # noqa: BLE001 - 整理失败不抛
                log.warning("记忆整理失败（已静默）: %s", exc)
                with self._lock:
                    self._last_error = str(exc)
                return
            with self._lock:
                self._last_result = result
                self._last_error = str(getattr(result, "error", "") or "")
        except Exception as exc:  # noqa: BLE001 - 兜底静默
            log.warning("记忆整理调度执行异常（已静默）: %s", exc)
            with self._lock:
                self._last_error = str(exc)
        finally:
            if owns and service is not None:
                _close_service(service)
            with self._lock:
                self._running = False
                self._thread = None
            with _ACTIVE_LOCK:
                _ACTIVE_KEYS.discard(key)

    # ------------------------------------------------------------ 退出收口
    def _flush_once(self) -> bool:
        service = None
        owns = False
        try:
            service, owns = self._open_service()
            if service is None:
                return False
            flush_fn = getattr(service, "flush", None)
            if not callable(flush_fn):
                return False
            flush_fn()
            return True
        except Exception:  # noqa: BLE001 - 退出路径只记日志
            log.debug("记忆整理调度退出 flush 失败", exc_info=True)
            return False
        finally:
            if owns and service is not None:
                _close_service(service)

    def flush(self, timeout: float = SHUTDOWN_TIMEOUT) -> bool:
        """有界执行一次 ``flush()``（PASSIVE checkpoint）；超时返回 False 不阻塞。"""
        budget = max(0.0, float(timeout)) if timeout is not None else SHUTDOWN_TIMEOUT
        done = threading.Event()
        outcome: dict[str, bool] = {"ok": False}

        def _run() -> None:
            outcome["ok"] = self._flush_once()
            done.set()

        thread = threading.Thread(
            target=_run, name="memory-consolidate-flush", daemon=True)
        try:
            thread.start()
        except Exception:  # noqa: BLE001 - 线程创建失败直接同步尝试
            return self._flush_once()
        done.wait(budget)
        return bool(outcome["ok"]) if done.is_set() else False

    def shutdown(self, timeout: float = SHUTDOWN_TIMEOUT) -> bool:
        """退出收口：停止定时器、有界等待在途任务、有界 flush/checkpoint。"""
        total = max(0.0, float(timeout)) if timeout is not None else SHUTDOWN_TIMEOUT
        deadline = time.monotonic() + total
        with self._lock:
            self._closed = True
            timer_stop = self._timer_stop
            thread = self._thread
        if callable(timer_stop):
            try:
                timer_stop()
            except Exception:  # noqa: BLE001
                log.debug("停止记忆整理定时器失败", exc_info=True)
        if thread is not None and thread is not threading.current_thread():
            remaining = max(0.0, deadline - time.monotonic())
            join_budget = min(0.2, total * 0.4, remaining)
            if join_budget > 0.0:
                try:
                    thread.join(join_budget)
                except RuntimeError:
                    pass
        remaining = max(0.0, deadline - time.monotonic())
        return self.flush(remaining)

    def wait(self, timeout: float | None = None) -> bool:
        """等待当前后台整理结束（测试/收口辅助）；无在途任务返回 True。"""
        with self._lock:
            thread = self._thread
        if thread is None or thread is threading.current_thread():
            return True
        try:
            thread.join(timeout)
        except RuntimeError:
            return True
        return not thread.is_alive()


__all__ = [
    "IDLE_SECONDS",
    "SHUTDOWN_TIMEOUT",
    "STATE_FILE_NAME",
    "MemoryScheduler",
    "build_chat_llm_call",
    "scheduler_enabled",
]
