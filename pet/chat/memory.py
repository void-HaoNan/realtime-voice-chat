# -*- coding: utf-8 -*-
"""AI 对话全局记忆（档 A 手动钉 + v2a 四层）— SQLite 统一外观 ``ChatMemory``。

所有构造路径统一映射到被角色/实例隔离的 SQLite ``MemoryService``：

- 旧外观 ``<config_dir>/sessions[-<实例>]/<character_id>/memory.json`` 映射到
  ``<config_dir>/memory[-<实例>].db``（``character_id`` 作为条目隔离列）；
- 任意测试/历史路径（如 ``<tmp>/memory.json``）映射到同目录 ``<stem>.db``
  （``memory.json`` → ``memory.db``、``memory-<实例>.json`` → ``memory-<实例>.db``），
  直接传入 ``*.db`` 则原样使用；
- 旧 ``memory.json`` 只在首次构造时做一次幂等数据迁移（成功后改名
  ``.migrated``，``legacy_keys`` 防重），之后全部读写走 SQLite；不存在任何
  JSON 运行期回退或旁路文件锁。

保留既有公开方法与返回形状（dict 条目）：
``add/load/load_grouped/apply_ops/remove/clear/update_layer/set_archived/
restore_topic/note_recalled/sweep_archive`` 与 ``MemoryPayload`` /
``memory_payload`` / ``parse_remember_command`` / ``injection_text`` /
``render_injection``。

语义召回：``MemoryService`` 默认开启 semantic（受 ``memory_semantic_enabled``
配置与显式参数控制；有编码器时写入/检索向量，编码器缺失自动退化为纯 BM25）。
命中记录 ``note_recalled`` 仍由进程内单飞 daemon 线程异步落盘（GUI 线程零磁盘写）。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from ..memory.retrieval import recall, render_user_snapshot
from ..memory.schema import memory_db_path
from ..memory.text import (
    DEFAULT_LAYER,
    LAYERS,
    MAX_KEYWORDS,
    TOPIC_ARCHIVE_DAYS,
    USER_CHAR_LIMIT,
    clean_keyword_list,
    entry_key,
    extract_keywords,
    is_archived,
    layer_of,
    normalize_layer,
    parse_timestamp,
)
from .session_store import SessionStore

log = logging.getLogger(__name__)

#: 条目数 / 总字符 / 单条字符上限（超限按 hits 少 + 最老淘汰）。
MAX_ENTRIES = 100
MAX_TOTAL_CHARS = 4000
MAX_ENTRY_CHARS = 500
#: 注入段的硬字符上限。
INJECT_CHAR_LIMIT = 1200
#: 兼容旧构造签名保留（SQLite 模式下不再使用旁路文件锁）。
DEFAULT_LOCK_TIMEOUT_MS = 1000

#: 手动钉四前缀（中英文冒号都认；长前缀在前，避免被「记住：」抢匹配）。
_REMEMBER_LAYERS = (
    ("记住偏好：", "user"),
    ("记住偏好:", "user"),
    ("记住教训：", "lesson"),
    ("记住教训:", "lesson"),
    ("记住话题：", "topic"),
    ("记住话题:", "topic"),
    ("记住：", "fact"),
    ("记住:", "fact"),
)
REMEMBER_PREFIXES = tuple(prefix for prefix, _layer in _REMEMBER_LAYERS)


class RememberCommand(str):
    """「记住…：」解析结果：字符串本体 + ``layer``，兼容只读正文的老调用方。"""

    layer: str

    def __new__(cls, value: str, layer: str) -> RememberCommand:
        instance = super().__new__(cls, value)
        instance.layer = normalize_layer(layer)
        return instance


#: 注入段头：说明这是用户事实清单，防止模型逐字复述。
_INJECT_HEADER = (
    "【关于用户的记忆】以下是你记住的关于用户的事，回答时自然地参考这些偏好与事实；"
    "不要在回复里逐字复述这份清单。"
)

#: 命中记录落盘去抖：同一 topic 两次写盘至少隔 60s（内存缓存立即可见）。
HIT_WRITE_DEBOUNCE_SECONDS = 60.0
#: 命中写盘失败后的退避：1s→2s→4s…上限 30s；连续失败达到上限后放弃本批。
_FAIL_RETRY_SECONDS = 1.0
_FAIL_RETRY_MAX_SECONDS = 30.0
MAX_HIT_WRITE_ATTEMPTS = 5
#: 自动来源要新建条目时，与已归档条目的关键词 Jaccard 达到该比例视为同义改写。
ARCHIVE_DUP_RATIO = 0.6
#: 归档巡检最小间隔：无 topic 命中的轮次只做内存判断，不每轮读盘。
ARCHIVE_SWEEP_SECONDS = 60.0
#: 进程内 last_hit_at 缓存上限。
_HIT_CACHE_LIMIT = 512

_DB_SUFFIXES = frozenset({".db", ".sqlite", ".sqlite3"})
_EXTERNAL_SOURCE_LABELS = frozenset({
    "file", "danmaku", "screen", "proactive", "web", "external",
})
_MODEL_SOURCE_TYPES = frozenset({
    "manual", "chat", "voice", "file", "danmaku", "screen", "proactive",
})


def memory_path(config_dir, instance_id: str, character_id: str) -> Path:
    """记忆逻辑路径：``<config_dir>/sessions[-实例]/<character_id>/memory.json``。

    仅作为迁移来源与旧调用方路径标识；实际读写落在同数据根下的
    ``memory[-实例].db``。
    """
    root = SessionStore(config_dir, instance_id).root
    return root / str(character_id) / "memory.json"


def parse_remember_command(text: str) -> str | None:
    """「记住[偏好/教训/话题]：…」开头 → 指令正文；非指令 → None。"""
    stripped = str(text or "").strip()
    for prefix, layer in _REMEMBER_LAYERS:
        if stripped.startswith(prefix):
            return RememberCommand(stripped[len(prefix):].strip(), layer)
    return None


def render_injection(
    entries: list[dict[str, Any]],
    char_limit: int = INJECT_CHAR_LIMIT,
    *,
    include_archived: bool = False,
) -> str:
    """把记忆条目渲染成「关于用户的记忆」段；无条目 → 空串。"""
    if not entries:
        return ""
    limit = max(200, int(char_limit))
    moment = datetime.now().astimezone()

    def _key(entry: dict[str, Any]) -> tuple:
        return (-int(entry.get("hits", 0) or 0), -_iso_sort_key(entry.get("updated_at")))

    section = _INJECT_HEADER
    for entry in sorted(entries, key=_key):
        if not include_archived and is_archived(entry, moment):
            continue
        text = str(entry.get("text", "")).strip()
        if not text:
            continue
        candidate = f"{section}\n- {text}"
        if len(candidate) > limit:
            break
        section = candidate
    return section


def _iso_sort_key(value) -> float:
    """ISO 时间戳 → 可比较的时间值；解析失败按 0（最老）。"""
    return parse_timestamp(value)


def _clean_keyword_list(value: Any) -> list[str]:
    return clean_keyword_list(value, limit=MAX_KEYWORDS)


def _keyword_jaccard(left: str, right: str) -> float:
    """两条文本的关键词 Jaccard（与 ``extract_keywords`` 同一口径）。"""
    left_keywords = set(extract_keywords(left))
    right_keywords = set(extract_keywords(right))
    if not left_keywords or not right_keywords:
        return 0.0
    return len(left_keywords & right_keywords) / len(left_keywords | right_keywords)


def _duplicates_archived(
    text: str,
    entries: list[dict[str, Any]],
    moment: datetime,
) -> bool:
    return any(
        is_archived(entry, moment)
        and _keyword_jaccard(text, str(entry.get("text", ""))) >= ARCHIVE_DUP_RATIO
        for entry in entries
    )


def _resolved_path(path: Path | str) -> Path:
    return Path(path).expanduser().resolve()


def _sessions_layout(path: Path) -> tuple[Path, str, str] | None:
    """识别 ``<config_dir>/sessions[-<实例>]/<character>/memory.json`` 布局。"""
    if path.name != "memory.json":
        return None
    character_dir = path.parent
    sessions_dir = character_dir.parent
    name = sessions_dir.name
    if name == "sessions":
        instance_id = ""
    elif name.startswith("sessions-") and len(name) > len("sessions-"):
        instance_id = name[len("sessions-"):]
    else:
        return None
    character_id = str(character_dir.name or "")
    if not character_id:
        return None
    return sessions_dir.parent, instance_id, character_id


def _resolve_target(
    path: Path,
) -> tuple[Path, Path, str, str, Path | None, bool]:
    """把任意构造路径映射为 ``(db_path, config_dir, instance, character, legacy, sessions)``。"""
    if path.suffix.lower() in _DB_SUFFIXES:
        return path, path.parent, "", "default", None, False
    layout = _sessions_layout(path)
    if layout is not None:
        config_dir, instance_id, character_id = layout
        db_path = memory_db_path(config_dir, instance_id)
        return db_path, config_dir, instance_id, character_id, path, True
    if path.name == "memory.json":
        instance_id = ""
        db_path = path.parent / "memory.db"
    elif path.name.startswith("memory-") and path.suffix.lower() == ".json":
        instance_id = path.stem[len("memory-"):]
        db_path = path.parent / f"memory-{instance_id}.db"
    else:
        stem = path.stem if path.suffix else path.name
        instance_id = ""
        db_path = path.parent / f"{stem}.db"
    return db_path, path.parent, instance_id, "default", path, False


def _resolve_source_label(source: Any) -> tuple[str, str]:
    """旧 ``source`` 文本 → SQLite ``(source_type, trust)``（信任失败闭合）。"""
    label = str(source or "manual").strip().lower() or "manual"
    if label in ("auto", "extract"):
        source_type = "chat"
    elif label in ("user", "user_statement"):
        source_type = "manual"
    elif label in _MODEL_SOURCE_TYPES:
        source_type = label
    else:
        source_type = "chat"
    if source_type == "manual":
        trust = "user"
    elif source_type in ("file", "danmaku", "screen", "proactive"):
        trust = "external"
    else:
        trust = "derived"
    return source_type, trust


def _evidence_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _public_entry(entry: Any) -> dict[str, Any]:
    """SQLite 条目（Entry 或 dict）→ 公开 dict（保留旧字段与检索所需字段）。"""
    data = entry.as_dict() if hasattr(entry, "as_dict") else dict(entry)
    text = str(data.get("text") or "")
    layer = layer_of(data)
    meta = data.get("meta")
    meta = meta if isinstance(meta, dict) else {}
    legacy_source = str(meta.get("legacy_source") or "").strip()
    source_type = str(data.get("source_type") or "").strip().lower()
    if legacy_source:
        source = legacy_source
    elif source_type == "manual":
        source = "manual"
    elif source_type == "chat":
        source = "auto"
    elif source_type:
        source = source_type
    else:
        source = "manual"
    item: dict[str, Any] = {
        "id": str(data.get("id") or ""),
        "text": text,
        "source": source,
        "layer": layer,
        "keywords": _clean_keyword_list(data.get("keywords")) or extract_keywords(text),
        "created_at": str(data.get("created_at") or ""),
        "updated_at": str(data.get("updated_at") or ""),
        "hits": int(data.get("hits", 0) or 0),
    }
    if data.get("last_hit_at"):
        item["last_hit_at"] = str(data.get("last_hit_at"))
    status = str(data.get("status") or "active").strip().lower()
    if status == "archived" or data.get("archived_at"):
        item["archived"] = True
    elif layer == "topic":
        item["archived"] = False
    for name in (
        "source_type", "trust", "context", "visibility", "importance", "status",
        "valid_from", "valid_to", "event_time", "superseded_by", "source_id",
        "source_name",
    ):
        value = data.get(name)
        if value not in (None, ""):
            item[name] = value
    if meta:
        item["meta"] = meta
    return item


def _is_external_entry(entry: dict[str, Any]) -> bool:
    """条目是否外部来源（外部资料需走 ``<external_memory>`` 不可信块）。"""
    if str(entry.get("trust") or "").strip().lower() == "external":
        return True
    for key in ("source", "source_type"):
        if str(entry.get(key) or "").strip().lower() in _EXTERNAL_SOURCE_LABELS:
            return True
    return False


def _normalized_entry(
    entry: dict[str, Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """纯读副本：补 layer / keywords，并把超期 topic 标成 archived（不写盘）。"""
    item = dict(entry)
    item["layer"] = layer_of(item)
    keywords = _clean_keyword_list(item.get("keywords"))
    item["keywords"] = keywords or extract_keywords(item.get("text", ""))
    if item["layer"] == "topic" and not item.get("archived") and is_archived(item, now):
        item["archived"] = True
    return item


def injection_text(
    enabled: bool,
    config_dir,
    instance_id: str,
    character_id: str,
    *,
    user_text: str | None = None,
    turn_index: int = 2,
    seen: frozenset[str] | set[str] | None = None,
    now: datetime | None = None,
) -> str:
    """生成注入段的总入口：关 / 无记忆 / 读不到 → 空串。

    默认只返回 user 快照；显式传 ``user_text`` 时返回「user 快照 + 召回」。
    """
    if not enabled:
        return ""
    memory = ChatMemory(memory_path(config_dir, instance_id, character_id))
    entries = memory.load()
    user_section = render_user_snapshot(entries, now=now)
    if user_text is None:
        return user_section
    recall_text = ""
    if int(turn_index) > 1:
        result = recall(entries, str(user_text), seen=seen, now=now)
        recall_text = "\n\n".join(
            part for part in (result.section, result.external) if part)
    return "\n\n".join(part for part in (user_section, recall_text) if part)


@dataclass
class MemoryPayload:
    """一轮对话要注入的记忆快照（显式传参）。"""

    text: str = ""
    entries: list[dict[str, Any]] = field(default_factory=list)
    session_key: str = ""
    note_hits: Callable[[list[str]], Any] | None = None
    external_text: str = ""


def memory_payload(
    memory: "ChatMemory",
    enabled: bool,
    *,
    char_limit: int = USER_CHAR_LIMIT,
    now: datetime | None = None,
) -> MemoryPayload:
    """纯读地生成一轮注入快照：不暂存、不写盘。"""
    if not enabled:
        return MemoryPayload()
    entries = memory.load()
    if not entries:
        return MemoryPayload(session_key=str(memory.path))
    external_entries = [entry for entry in entries if _is_external_entry(entry)]
    internal_entries = [entry for entry in entries if not _is_external_entry(entry)]
    external_text = ""
    if external_entries:
        from ..memory.retrieval import render_external_blocks

        external_text, _included = render_external_blocks(external_entries, now=now)
    return MemoryPayload(
        text=render_user_snapshot(internal_entries, char_limit=char_limit, now=now),
        entries=internal_entries,
        session_key=str(memory.path),
        note_hits=memory.note_recalled,
        external_text=external_text,
    )


def _fail_retry_delay(failures: int) -> float:
    exponent = max(1, int(failures)) - 1
    return min(_FAIL_RETRY_SECONDS * (2 ** exponent), _FAIL_RETRY_MAX_SECONDS)


class _HitWriteQueue:
    """按记忆逻辑路径共享的命中写盘队列：GUI 线程只入队，daemon 线程单飞落盘。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._cond = threading.Condition()
        self._pending: dict[str, datetime] = {}
        self._cache: dict[str, datetime] = {}
        self._last_write: dict[str, float] = {}
        self._last_sweep: float | None = None
        self._sweep_moment: datetime | None = None
        self._force = False
        self._thread: threading.Thread | None = None
        self._failures = 0
        self._clock: Callable[[], datetime] = lambda: datetime.now().astimezone()

    def record(
        self,
        ids: set[str],
        moment: datetime,
        clock: Callable[[], datetime],
    ) -> None:
        with self._cond:
            self._clock = clock
            for entry_id in ids:
                self._pending[entry_id] = moment
                self._cache.pop(entry_id, None)
                self._cache[entry_id] = moment
            while len(self._cache) > _HIT_CACHE_LIMIT:
                self._cache.pop(next(iter(self._cache)))
            if (self._last_sweep is None
                    or time.monotonic() - self._last_sweep >= ARCHIVE_SWEEP_SECONDS):
                self._sweep_moment = moment
            if not self._pending and self._sweep_moment is None:
                return
            self._ensure_thread_locked()
            self._cond.notify_all()

    def request_sweep(self, moment: datetime) -> None:
        with self._cond:
            self._sweep_moment = moment
            self._ensure_thread_locked()
            self._cond.notify_all()

    def cached_hits(self) -> dict[str, datetime]:
        with self._cond:
            return dict(self._cache)

    def flush(self, timeout: float = 5.0) -> bool:
        with self._cond:
            self._force = True
            self._ensure_thread_locked()
            self._cond.notify_all()
            deadline = time.monotonic() + max(0.0, float(timeout))
            while self._thread is not None and self._thread.is_alive():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(remaining)
            return True

    def _ensure_thread_locked(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="chat-memory-hit-write")
        self._thread.start()

    def _run(self) -> None:
        while True:
            with self._cond:
                work = self._collect_locked()
                if work is None:
                    self._thread = None
                    self._cond.notify_all()
                    return
            succeeded = None
            try:
                succeeded = self._write_batch(*work)
            except Exception:  # noqa: BLE001 - 命中记录失败只记日志
                succeeded = None
            with self._cond:
                now = time.monotonic()
                if succeeded is True:
                    for entry_id in work[0]:
                        self._last_write[entry_id] = now
                if succeeded is not None:
                    if work[1] is not None:
                        self._last_sweep = now
                    self._failures = 0
                else:
                    self._failures += 1
                    if self._failures >= MAX_HIT_WRITE_ATTEMPTS:
                        log.warning(
                            "对话记忆命中记录连续 %d 次写盘失败，放弃本批: %s",
                            self._failures, self.path)
                        self._failures = 0
                    else:
                        for entry_id, moment in work[0].items():
                            self._pending.setdefault(entry_id, moment)
                        if work[1] is not None and (
                                self._sweep_moment is None
                                or work[1] > self._sweep_moment):
                            self._sweep_moment = work[1]
                        self._cond.wait(
                            timeout=_fail_retry_delay(self._failures))
                self._cond.notify_all()

    def _collect_locked(self) -> tuple[dict[str, datetime], datetime | None] | None:
        while True:
            now = time.monotonic()
            if self._force:
                ids = dict(self._pending)
                self._pending.clear()
                sweep = self._sweep_moment
                self._sweep_moment = None
                self._force = False
                return (ids, sweep) if (ids or sweep is not None) else None
            ready: dict[str, datetime] = {}
            wait_for: float | None = None
            for entry_id, moment in self._pending.items():
                last = self._last_write.get(entry_id)
                if last is None or now - last >= HIT_WRITE_DEBOUNCE_SECONDS:
                    ready[entry_id] = moment
                else:
                    remain = HIT_WRITE_DEBOUNCE_SECONDS - (now - last)
                    wait_for = remain if wait_for is None else min(wait_for, remain)
            if ready or self._sweep_moment is not None:
                for entry_id in ready:
                    self._pending.pop(entry_id, None)
                sweep = self._sweep_moment
                self._sweep_moment = None
                return ready, sweep
            if not self._pending:
                return None
            self._cond.wait(timeout=wait_for if wait_for is not None else 1.0)

    def _write_batch(
        self,
        ids: dict[str, datetime],
        sweep_moment: datetime | None,
    ) -> bool | None:
        memory = ChatMemory(self.path, clock=self._clock)
        return memory._apply_hit_batch(ids, sweep_moment)


_HIT_QUEUES: dict[Path, _HitWriteQueue] = {}
_HIT_QUEUES_LOCK = threading.Lock()


def _hit_queue_for(path: Path | str) -> _HitWriteQueue:
    key = _resolved_path(path)
    with _HIT_QUEUES_LOCK:
        queue = _HIT_QUEUES.get(key)
        if queue is None:
            queue = _HitWriteQueue(key)
            _HIT_QUEUES[key] = queue
        return queue


def _cached_hits(path: Path) -> dict[str, datetime]:
    key = _resolved_path(path)
    with _HIT_QUEUES_LOCK:
        queue = _HIT_QUEUES.get(key)
    return queue.cached_hits() if queue is not None else {}


def flush_pending_hits(timeout: float = 2.0) -> int:
    """退出收口：冲刷本进程所有记忆命中/归档队列；失败只记日志不抛出。"""
    with _HIT_QUEUES_LOCK:
        queues = list(_HIT_QUEUES.values())
    if not queues:
        return 0
    deadline = time.monotonic() + max(0.0, float(timeout))
    clean = 0
    for queue in queues:
        remaining = max(0.0, deadline - time.monotonic())
        if remaining <= 0.0:
            log.warning("对话记忆命中队列退出前预算耗尽: %s", queue.path)
            continue
        try:
            if queue.flush(remaining):
                clean += 1
            else:
                log.warning("对话记忆命中队列退出前未写完: %s", queue.path)
        except Exception:  # noqa: BLE001 - 退出路径只记日志
            log.exception("对话记忆命中队列退出前冲刷失败: %s", queue.path)
    return clean


# ---------------------------------------------------------------- 配置 / 编码器
_CONFIG_SEMANTIC_CACHE: dict[tuple[str, int, int], bool | None] = {}
_CONFIG_SEMANTIC_LOCK = threading.Lock()
_ENCODERS: dict[str, Any] = {}
_ENCODERS_LOCK = threading.Lock()


def _read_config_semantic_enabled(config_dir: Path | None, instance_id: str) -> bool | None:
    if config_dir is None:
        return None
    name = f"config-{instance_id}.json" if instance_id else "config.json"
    path = Path(config_dir) / name
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _CONFIG_SEMANTIC_LOCK:
        if key in _CONFIG_SEMANTIC_CACHE:
            return _CONFIG_SEMANTIC_CACHE[key]
    result: bool | None = None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = None
    if isinstance(raw, dict) and "memory_semantic_enabled" in raw:
        value = raw.get("memory_semantic_enabled")
        if isinstance(value, bool):
            result = value
        elif isinstance(value, str):
            result = value.strip().lower() in ("1", "true", "yes", "on")
        elif value is not None:
            result = bool(value)
    with _CONFIG_SEMANTIC_LOCK:
        _CONFIG_SEMANTIC_CACHE[key] = result
        if len(_CONFIG_SEMANTIC_CACHE) > 64:
            _CONFIG_SEMANTIC_CACHE.clear()
            _CONFIG_SEMANTIC_CACHE[key] = result
    return result


def _shared_encoder():
    """按模型目录缓存共享编码器（不随短生命周期 service 关闭）。"""
    from ..memory.embedding import EmbeddingEncoder, default_model_dir

    key = str(default_model_dir())
    with _ENCODERS_LOCK:
        encoder = _ENCODERS.get(key)
        if encoder is None:
            encoder = EmbeddingEncoder()
            _ENCODERS[key] = encoder
        return encoder


def _clock_iso(clock: Callable[[], Any]) -> str:
    value = clock()
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


class ChatMemory:
    """按角色的对话全局记忆管理器（统一 SQLite MemoryService 后端）。"""

    def __init__(
        self,
        path: Path | str,
        *,
        clock: Callable[[], datetime] | None = None,
        max_entries: int = MAX_ENTRIES,
        max_total_chars: int = MAX_TOTAL_CHARS,
        lock_timeout_ms: int = DEFAULT_LOCK_TIMEOUT_MS,
        semantic_enabled: bool | None = None,
        embedding_encoder: Any = None,
    ) -> None:
        self.path = _resolved_path(path)
        self._clock = clock or (lambda: datetime.now().astimezone())
        self.max_entries = max(1, int(max_entries))
        self.max_total_chars = max(MAX_ENTRY_CHARS, int(max_total_chars))
        self._lock_timeout_ms = max(1, int(lock_timeout_ms))
        (
            self._db_path,
            self._config_dir,
            self._instance_id,
            self._character_id,
            self._legacy_path,
            self._sessions_layout,
        ) = _resolve_target(self.path)
        self._embedding_encoder = embedding_encoder
        if semantic_enabled is None:
            configured = _read_config_semantic_enabled(
                self._config_dir, self._instance_id)
            self._semantic_enabled = True if configured is None else bool(configured)
        else:
            self._semantic_enabled = bool(semantic_enabled)
        self.db_path = self._db_path
        self.character_id = self._character_id
        self._migration_report = self._run_initial_migration()
        self.migration_report = self._migration_report

    # ------------------------------------------------------------ 迁移
    def _needs_migration(self) -> bool:
        if self._legacy_path is None:
            return False
        try:
            if self._legacy_path.is_file():
                return True
        except OSError:
            return False
        if self._sessions_layout and self._config_dir is not None:
            try:
                return (self._config_dir / "proactive_screen_memory.json").is_file()
            except OSError:
                return False
        return False

    def _run_initial_migration(self):
        from ..memory import migrate as migrate_mod

        report = migrate_mod.MigrationReport()
        if not self._needs_migration():
            return report
        from ..memory.store import MemoryStore

        if self._sessions_layout:
            try:
                with MemoryStore(self._db_path, clock=self._clock) as store:
                    return migrate_mod.migrate(
                        self._config_dir,
                        store=store,
                        instance_id=self._instance_id,
                        rename=True,
                        clock=self._clock,
                    )
            except Exception:  # noqa: BLE001 - 迁移失败不得中断构造
                log.warning(
                    "对话记忆迁移失败（服务继续运行）: %s",
                    self._config_dir, exc_info=True)
                return report
        result = migrate_mod.FileMigrationResult(
            kind="chat", path=self._legacy_path, character_id=self._character_id)
        try:
            with MemoryStore(self._db_path, clock=self._clock) as store:
                inserted, skipped = migrate_mod._migrate_chat_file(
                    store,
                    self._legacy_path,
                    self._character_id,
                    _clock_iso(self._clock),
                )
            result.ok = True
            result.inserted = inserted
            result.skipped = skipped
            target = self._legacy_path.with_name(self._legacy_path.name + ".migrated")
            try:
                os.replace(self._legacy_path, target)
                result.renamed_to = target
            except OSError as exc:
                log.warning(
                    "对话记忆迁移旧文件改名失败: %s (%s)", self._legacy_path, exc)
                result.ok = False
                result.error = f"rename failed: {exc}"
        except Exception as exc:  # noqa: BLE001 - 损坏文件保留并继续
            log.warning(
                "对话记忆迁移失败（保留旧文件）: %s (%s)", self._legacy_path, exc)
            result.ok = False
            result.error = f"{type(exc).__name__}: {exc}"
        report.results.append(result)
        return report

    @contextmanager
    def _memory_service(self):
        """短生命周期 ``MemoryService``（SQLite；semantic 按配置/编码器启用）。"""
        from ..memory.service import MemoryService

        encoder = None
        if self._semantic_enabled:
            encoder = self._embedding_encoder
            if encoder is None:
                encoder = _shared_encoder()
        service = MemoryService(
            {
                "db_path": str(self._db_path),
                "memory_semantic_enabled": self._semantic_enabled,
            },
            character_id=self._character_id,
            instance_id=self._instance_id,
            embedding_encoder=encoder,
            clock=self._clock,
        )
        try:
            yield service
        finally:
            service.close()

    def _embed_entry(self, service, entry, *, force: bool = False) -> None:
        try:
            available = getattr(service, "_encoder_available", None)
            if not callable(available) or not available():
                return
            if not force:
                try:
                    if service.store.get_embedding(entry.id) is not None:
                        return
                except Exception:  # noqa: BLE001 - 读不到向量按缺失补写
                    pass
            embed = getattr(service, "_embed_entry", None)
            if callable(embed):
                embed(entry, clear_on_failure=force)
        except Exception:  # noqa: BLE001 - 向量写入失败不影响主流程
            log.warning(
                "对话记忆向量写入失败: %s",
                getattr(entry, "id", ""), exc_info=True)

    # ------------------------------------------------------------ 读
    def load(self) -> list[dict[str, Any]]:
        """读取记忆列表（新条目在前）；读失败降级空列表。"""
        try:
            with self._memory_service() as service:
                raw_entries = service.load()
        except Exception:  # noqa: BLE001 - 纯读失败降级空列表
            log.warning("对话记忆 SQLite 读取失败: %s", self._db_path, exc_info=True)
            return []
        moment = self._clock()
        cached = _cached_hits(self.path)
        loaded: list[dict[str, Any]] = []
        for data in raw_entries:
            item = _public_entry(data)
            hit = cached.get(entry_key(item))
            if hit is not None and layer_of(item) == "topic":
                item["last_hit_at"] = hit.isoformat()
            loaded.append(_normalized_entry(item, now=moment))
        return loaded

    def load_grouped(self) -> dict[str, list[dict[str, Any]]]:
        """按四层分组读取；组内按 updated_at 倒序，四个键恒存在。"""
        groups: dict[str, list[dict[str, Any]]] = {layer: [] for layer in LAYERS}
        for entry in self.load():
            groups[layer_of(entry)].append(entry)
        for items in groups.values():
            items.sort(
                key=lambda entry: (
                    _iso_sort_key(entry.get("updated_at")),
                    str(entry.get("id", "")),
                ),
                reverse=True,
            )
        return groups

    # ------------------------------------------------------------ 写
    def _enforce_db_limits(self, store, entries: list[Any], protected_ids: set[str]) -> None:
        protected = set(protected_ids)

        def over() -> bool:
            return (
                len(entries) > self.max_entries
                or sum(len(str(getattr(entry, "text", "") or "")) for entry in entries)
                > self.max_total_chars
            )

        while over():
            candidates = [entry for entry in entries if entry.id not in protected]
            if not candidates:
                break
            victim = min(
                candidates,
                key=lambda entry: (
                    int(getattr(entry, "hits", 0) or 0),
                    _iso_sort_key(getattr(entry, "created_at", "")),
                ),
            )
            store.delete_entry(victim.id, actor="system", hard=True)
            entries.remove(victim)

    def add(
        self,
        text: str,
        source: str = "manual",
        *,
        layer: str | None = None,
    ) -> tuple[dict[str, Any], bool] | None:
        """新增/刷新一条记忆；返回 ``(entry, created)``，失败返回 None。"""
        layer_hint = layer or getattr(text, "layer", None)
        raw = str(text or "").strip()
        if not layer_hint:
            parsed = parse_remember_command(raw)
            if parsed is not None:
                layer_hint = getattr(parsed, "layer", None)
                raw = str(parsed).strip()
        raw = raw[:MAX_ENTRY_CHARS]
        if not raw:
            return None
        explicit_layer = normalize_layer(layer_hint) if layer_hint else None
        keywords = extract_keywords(raw)
        source_label = str(source or "manual").strip() or "manual"
        manual = source_label.lower() == "manual"
        source_type, trust = _resolve_source_label(source_label)
        try:
            from ..memory.models import Entry as MemoryEntry
        except Exception:  # noqa: BLE001
            log.warning("对话记忆 SQLite 模型加载失败: %s", self._db_path, exc_info=True)
            return None
        try:
            with self._memory_service() as service:
                store = service.store
                with store.transaction():
                    entries = store.list_entries(self._character_id)
                    found = next((entry for entry in entries if entry.text == raw), None)
                    now = self._clock().isoformat()
                    if found is not None:
                        target_layer = (
                            explicit_layer if explicit_layer is not None else found.layer
                        )
                        fields: dict[str, Any] = {
                            "updated_at": now,
                            "hits": int(found.hits or 0) + 1,
                            "layer": target_layer,
                            "keywords": _clean_keyword_list(found.keywords) or keywords,
                        }
                        if (explicit_layer is not None or target_layer == "topic") and (
                            found.status == "archived" or found.archived_at
                        ):
                            fields["status"] = "active"
                            fields["archived_at"] = None
                        if target_layer == "topic":
                            fields["last_hit_at"] = now
                        if manual and (
                            found.source_type != "manual" or found.trust != "user"
                        ):
                            fields["source_type"] = "manual"
                            fields["trust"] = "user"
                            fields["importance"] = max(float(found.importance or 1.0), 1.2)
                            meta = dict(found.meta or {})
                            meta["legacy_source"] = "manual"
                            fields["meta"] = meta
                        updated = store.update_entry(found.id, actor="manual", **fields)
                        if updated is None:
                            return None
                        entries = [
                            updated if entry.id == found.id else entry for entry in entries
                        ]
                        self._enforce_db_limits(store, entries, {updated.id})
                        self._embed_entry(service, updated, force=False)
                        return _public_entry(updated), False
                    entry_layer = explicit_layer or DEFAULT_LAYER
                    if trust == "external" and entry_layer == "user":
                        entry_layer = "fact"
                    entry = MemoryEntry(
                        id=uuid.uuid4().hex,
                        character_id=self._character_id,
                        layer=entry_layer,
                        text=raw,
                        keywords=keywords,
                        source_type=source_type,
                        trust=trust,
                        importance=1.2 if manual else 1.0,
                        status="active",
                        valid_from=now,
                        created_at=now,
                        updated_at=now,
                        last_hit_at=now if entry_layer == "topic" else None,
                        hits=1,
                        meta={"legacy_source": source_label},
                    )
                    added = store.add_entry(entry, actor=source_label)
                    entries.insert(0, added)
                    self._enforce_db_limits(store, entries, {added.id})
                    self._embed_entry(service, added, force=True)
                    return _public_entry(added), True
        except Exception:  # noqa: BLE001 - 写失败如实返回 None
            log.warning("对话记忆 SQLite 写入失败: %s", self._db_path, exc_info=True)
            return None

    def apply_ops(self, ops: list[dict[str, Any]], source: str = "auto") -> bool:
        """合并一批记忆操作（ADD/UPDATE/FORGET），返回是否真的落盘。"""
        normalized = []
        for item in ops or []:
            if not isinstance(item, dict):
                continue
            op = str(item.get("op", "")).strip().upper()
            text = str(item.get("text", "")).strip()[:MAX_ENTRY_CHARS]
            if op not in ("ADD", "UPDATE", "FORGET") or not text:
                continue
            explicit_layer = (
                normalize_layer(item.get("layer")) if item.get("layer") else None
            )
            keywords = _clean_keyword_list(item.get("keywords"))
            evidence = _evidence_text(item.get("evidence"))
            normalized.append((op, text, explicit_layer, keywords, evidence))
        if not normalized:
            return False
        source_label = str(source or "auto").strip() or "auto"
        manual = source_label.lower() == "manual"
        source_type, trust = _resolve_source_label(source_label)
        try:
            from ..memory.models import Entry as MemoryEntry
        except Exception:  # noqa: BLE001
            log.warning("对话记忆 SQLite 模型加载失败: %s", self._db_path, exc_info=True)
            return False
        try:
            with self._memory_service() as service:
                store = service.store
                with store.transaction():
                    entries = store.list_entries(self._character_id)
                    moment = self._clock()
                    now = moment.isoformat()
                    changed = False
                    added_ids: list[str] = []
                    for op, text, explicit_layer, keywords, evidence in normalized:
                        found = next((entry for entry in entries if entry.text == text), None)
                        if op == "FORGET":
                            if found is not None:
                                store.delete_entry(
                                    found.id, actor=source_label, hard=True)
                                entries.remove(found)
                                if found.id in added_ids:
                                    added_ids.remove(found.id)
                                changed = True
                            continue
                        if found is not None:
                            archived_now = is_archived(_public_entry(found), moment)
                            fields: dict[str, Any] = {
                                "hits": int(found.hits or 0) + 1,
                                "updated_at": now if manual else found.updated_at,
                            }
                            if not manual and archived_now:
                                updated = store.update_entry(
                                    found.id, actor=source_label, **fields)
                                if updated is not None:
                                    entries[entries.index(found)] = updated
                                    self._embed_entry(service, updated, force=False)
                                    changed = True
                                continue
                            restored = manual and explicit_layer is not None
                            if manual and explicit_layer is not None:
                                target_layer = explicit_layer
                                if found.status == "archived" or found.archived_at:
                                    fields["status"] = "active"
                                    fields["archived_at"] = None
                            else:
                                target_layer = found.layer
                            fields["layer"] = target_layer
                            fields["keywords"] = (
                                keywords
                                or _clean_keyword_list(found.keywords)
                                or extract_keywords(text)
                            )
                            if manual and target_layer == "topic" and (
                                restored or not archived_now
                            ):
                                fields["last_hit_at"] = now
                            if manual and (
                                found.source_type != "manual" or found.trust != "user"
                            ):
                                fields["source_type"] = "manual"
                                fields["trust"] = "user"
                                fields["importance"] = max(
                                    float(found.importance or 1.0), 1.2)
                                meta = dict(found.meta or {})
                                meta["legacy_source"] = "manual"
                                fields["meta"] = meta
                            if evidence:
                                fields["evidence"] = evidence
                            updated = store.update_entry(
                                found.id, actor=source_label, **fields)
                            if updated is not None:
                                entries[entries.index(found)] = updated
                                self._embed_entry(service, updated, force=False)
                                changed = True
                            continue
                        legacy_entries = [_public_entry(entry) for entry in entries]
                        if not manual and _duplicates_archived(
                            text, legacy_entries, moment
                        ):
                            continue
                        entry_layer = explicit_layer or DEFAULT_LAYER
                        entry_trust = trust
                        if entry_trust == "external" and entry_layer == "user":
                            entry_layer = "fact"
                        entry = MemoryEntry(
                            id=uuid.uuid4().hex,
                            character_id=self._character_id,
                            layer=entry_layer,
                            text=text,
                            keywords=keywords or extract_keywords(text),
                            source_type=source_type,
                            trust=entry_trust,
                            importance=1.2 if manual else 1.0,
                            status="active",
                            valid_from=now,
                            created_at=now,
                            updated_at=now,
                            last_hit_at=now if entry_layer == "topic" else None,
                            hits=1,
                            evidence=evidence,
                            meta={"legacy_source": source_label},
                        )
                        added = store.add_entry(entry, actor=source_label)
                        entries.insert(0, added)
                        added_ids.append(added.id)
                        self._embed_entry(service, added, force=True)
                        changed = True
                    if not changed:
                        return False
                    self._enforce_db_limits(store, entries, set(added_ids))
                    return True
        except Exception:  # noqa: BLE001 - 合并失败如实返回 False
            log.warning("对话记忆 SQLite 合并失败: %s", self._db_path, exc_info=True)
            return False

    def update_layer(self, entry_id: str, layer: str) -> bool:
        """单条改层（UI 下拉）；目标不存在 = 已达成 → True。"""
        target = normalize_layer(layer)
        try:
            with self._memory_service() as service:
                store = service.store
                with store.transaction():
                    entry = store.get_entry(str(entry_id))
                    if entry is None or entry.character_id != self._character_id:
                        return True
                    now = self._clock().isoformat()
                    fields: dict[str, Any] = {"layer": target, "updated_at": now}
                    if target != "topic" and (
                        entry.status == "archived" or entry.archived_at
                    ):
                        fields["status"] = "active"
                        fields["archived_at"] = None
                    if target == "topic":
                        fields["last_hit_at"] = now
                    updated = store.update_entry(entry.id, actor="user", **fields)
                    return updated is not None
        except Exception:  # noqa: BLE001
            log.warning("对话记忆 SQLite 改层失败: %s", self._db_path, exc_info=True)
            return False

    def set_archived(self, entry_id: str, archived: bool) -> bool:
        """归档 / 恢复一条 topic；恢复时刷新 last_hit_at。"""
        archived = bool(archived)
        try:
            with self._memory_service() as service:
                store = service.store
                with store.transaction():
                    entry = store.get_entry(str(entry_id))
                    if entry is None or entry.character_id != self._character_id:
                        return True
                    now = self._clock().isoformat()
                    if archived:
                        fields: dict[str, Any] = {
                            "status": "archived",
                            "archived_at": now,
                            "updated_at": entry.updated_at,
                        }
                    else:
                        fields = {
                            "status": "active",
                            "archived_at": None,
                            "last_hit_at": now,
                            "updated_at": now,
                        }
                    updated = store.update_entry(entry.id, actor="user", **fields)
                    return updated is not None
        except Exception:  # noqa: BLE001
            log.warning("对话记忆 SQLite 改归档态失败: %s", self._db_path, exc_info=True)
            return False

    def restore_topic(self, entry_id: str) -> bool:
        """恢复归档 topic（UI「恢复」按钮）。"""
        return self.set_archived(entry_id, False)

    def note_recalled(
        self,
        entry_ids: list[str],
        *,
        now: datetime | None = None,
    ) -> None:
        """记录一次命中：GUI 线程只更新内存缓存并入队，不碰磁盘。"""
        ids = {str(item) for item in (entry_ids or [])}
        moment = now or self._clock()
        _hit_queue_for(self.path).record(ids, moment, self._clock)

    def sweep_archive(self, *, now: datetime | None = None) -> None:
        """主动安排一次超期 topic 归档巡检（异步；测试可随后 ``flush_hits``）。"""
        _hit_queue_for(self.path).request_sweep(now or self._clock())

    def flush_hits(self, timeout: float = 5.0) -> bool:
        """等本路径所有排队中的命中/归档写盘完成。"""
        return _hit_queue_for(self.path).flush(timeout)

    def _apply_hit_batch(
        self,
        hits: dict[str, datetime],
        sweep_moment: datetime | None,
    ) -> bool | None:
        """worker 专用：一次读改写落盘命中时间 + 超期 topic 归档。

        ``True`` = 已写盘；``False`` = 无需写盘；``None`` = 写盘失败（保留重试）。
        """
        try:
            with self._memory_service() as service:
                store = service.store
                with store.transaction():
                    changed = False
                    for entry_id, moment in hits.items():
                        entry = store.get_entry(str(entry_id))
                        if entry is None or entry.character_id != self._character_id:
                            continue
                        fields: dict[str, Any] = {
                            "hits": int(entry.hits or 0) + 1,
                            "updated_at": entry.updated_at,
                        }
                        if entry.layer == "topic":
                            fields["last_hit_at"] = moment.isoformat()
                        updated = store.update_entry(
                            entry.id, actor="system", **fields)
                        if updated is not None:
                            changed = True
                    if sweep_moment is not None:
                        for entry in store.list_entries(self._character_id):
                            if entry.layer != "topic":
                                continue
                            if entry.status == "archived" or entry.archived_at:
                                continue
                            last = max(
                                _iso_sort_key(entry.last_hit_at),
                                _iso_sort_key(entry.updated_at),
                                _iso_sort_key(entry.created_at),
                            )
                            if last <= 0:
                                continue
                            age_days = (sweep_moment.timestamp() - last) / 86400.0
                            if age_days >= TOPIC_ARCHIVE_DAYS:
                                store.update_entry(
                                    entry.id,
                                    actor="system",
                                    status="archived",
                                    archived_at=sweep_moment.isoformat(),
                                    updated_at=entry.updated_at,
                                )
                                changed = True
                    return True if changed else False
        except Exception:  # noqa: BLE001 - 命中落盘失败保留批次重试
            log.warning("对话记忆 SQLite 命中落盘失败: %s", self._db_path, exc_info=True)
            return None

    def remove(self, entry_id: str) -> bool:
        """按 id 删除一条；目标不存在 = 已达成 → True。"""
        try:
            with self._memory_service() as service:
                store = service.store
                with store.transaction():
                    entry = store.get_entry(str(entry_id))
                    if entry is None or entry.character_id != self._character_id:
                        return True
                    store.delete_entry(entry.id, actor="user", hard=True)
                    return True
        except Exception:  # noqa: BLE001
            log.warning("对话记忆 SQLite 删除失败: %s", self._db_path, exc_info=True)
            return False

    def clear(self) -> bool:
        """清空当前角色的全部记忆，返回这次是否成功。"""
        try:
            with self._memory_service() as service:
                service.clear(actor="user")
            return True
        except Exception:  # noqa: BLE001
            log.warning("对话记忆 SQLite 清空失败: %s", self._db_path, exc_info=True)
            return False
