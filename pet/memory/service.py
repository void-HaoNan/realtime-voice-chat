# -*- coding: utf-8 -*-
"""记忆系统统一门面 ``MemoryService``。

整合 P1 第一波模块（schema/models/store/migrate/text/retrieval/embedding/
policy/extract/consolidate），对外提供按角色隔离、线程安全的记忆读写/检索/注入/
导出/清空/整理 API；不 import PySide6，不新增第三方依赖（向量模型按需惰性）。

设计要点：
- 单文件 SQLite 由 ``MemoryStore`` 承载，本服务在进程内用 RLock 串行化
  「读现有条目 → policy.apply_policy → 落库」复合写路径；
- 所有写入经 ``policy.apply_policy`` / ``verify_ops`` 做信任隔离与去重，外部来源
  永不写 user 层、manual 条目受保护，superseded/deleted 字段与 TTL 落库；
- 旧 JSON 记忆（sessions*/<character>/memory.json、proactive_screen_memory.json）
  在构造时幂等迁移，失败只记日志不中断服务；
- 向量编码器可用时写入/查询向量并作为 ``hybrid_search`` 的 ``vector_search``
  回调；不可用/失败自动退化为 BM25。
"""

from __future__ import annotations

import json
import logging
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from . import embedding, extract, migrate, policy, retrieval, schema, text
from .consolidate import (
    MAX_ENTRIES_PER_LLM_CALL,
    MAX_LLM_CALLS_PER_RUN,
    ConsolidateResult,
)
from .consolidate import consolidate as run_consolidate
from .models import (
    ENTRY_FIELDS,
    Entry,
    normalize_keywords,
    normalize_layer,
    normalize_source_type,
    normalize_status,
    normalize_trust,
    normalize_visibility,
    utc_now_iso,
)
from .retrieval import (
    BM25_WEIGHT,
    COSINE_THRESHOLD,
    DYNAMIC_BLOCK_LIMIT,
    EXTERNAL_CHAR_LIMIT,
    EXTERNAL_TOP_K,
    RECALL_CHAR_LIMIT,
    RECALL_TOP_K,
    RELATIVE_MIN_RATIO,
    RRF_K,
    VECTOR_WEIGHT,
    InjectionResult,
    RecallResult,
)
from .store import MemoryStore

log = logging.getLogger(__name__)

#: policy 来源类型 → SQLite schema 允许的 source_type。
_POLICY_TO_MODEL_SOURCE = {
    "manual": "manual",
    "user": "manual",
    "user_statement": "manual",
    "chat": "chat",
    "voice": "voice",
    "extract": "chat",
    "auto": "chat",
    "file": "file",
    "danmaku": "danmaku",
    "live_danmaku": "danmaku",
    "screen": "screen",
    "web": "chat",
    "proactive": "proactive",
    "unknown": "chat",
}

_DB_SUFFIXES = frozenset({".db", ".sqlite", ".sqlite3"})

#: 内部记忆（非外部来源）条目数 / 总字符上限；手动记忆不会被自动淘汰。
MAX_ENTRIES = 100
MAX_TOTAL_CHARS = 4000
MAX_ENTRY_CHARS = 500
_EXTERNAL_SOURCE_TYPES = frozenset({"file", "danmaku", "screen", "proactive", "web", "external"})


def is_protected_from_eviction(entry: Any) -> bool:
    """手动/用户层条目受保护：自动上限淘汰绝不删除。"""
    if hasattr(entry, "source_type"):
        source_type = str(getattr(entry, "source_type", "") or "").strip().lower()
        layer = str(getattr(entry, "layer", "") or "").strip().lower()
        meta = getattr(entry, "meta", None)
    else:
        source_type = str(entry.get("source_type") or entry.get("source") or "").strip().lower()
        layer = str(entry.get("layer") or "").strip().lower()
        meta = entry.get("meta")
    if source_type in ("manual", "user", "user_statement"):
        return True
    if layer == "user":
        return True
    if isinstance(meta, Mapping) and bool(meta.get("pinned")):
        return True
    return False


def _entry_is_external(entry: Any) -> bool:
    if hasattr(entry, "source_type"):
        trust = str(getattr(entry, "trust", "") or "").strip().lower()
        source = str(getattr(entry, "source_type", "") or "").strip().lower()
        status = str(getattr(entry, "status", "active") or "active").strip().lower()
    else:
        trust = str(entry.get("trust") or "").strip().lower()
        source = str(entry.get("source_type") or entry.get("source") or "").strip().lower()
        status = str(entry.get("status", "active") or "active").strip().lower()
    return trust == "external" or source in _EXTERNAL_SOURCE_TYPES or status == "deleted"


def _entry_field(entry: Any, name: str, default: Any = None) -> Any:
    if hasattr(entry, name):
        return getattr(entry, name)
    if isinstance(entry, Mapping):
        return entry.get(name, default)
    return default


def enforce_entry_limits(
    store: Any,
    entries: list[Any],
    protected_ids: set[str] | None = None,
    *,
    max_entries: int = MAX_ENTRIES,
    max_total_chars: int = MAX_TOTAL_CHARS,
    actor: str = "system",
    now_iso: str | None = None,
) -> list[Any]:
    """按内部记忆预算淘汰低命中/最老条目（软归档，保护手动与用户层）。

    只统计 active 的内部条目；外部资料/已归档条目不计入。被淘汰条目置为
    ``archived`` 并带 ``meta.evicted=True``，可在归档视图找回。
    返回淘汰后的 entries 列表（原地同步调用方列表）。
    """
    protected = {str(item) for item in (protected_ids or set())}
    moment = now_iso or utc_now_iso()

    def _eligible(item: Any) -> bool:
        if _entry_is_external(item):
            return False
        status = str(_entry_field(item, "status", "active") or "active").strip().lower()
        return status == "active"

    active = [entry for entry in entries if _eligible(entry)]

    def _key(entry: Any) -> tuple:
        return (
            int(_entry_field(entry, "hits", 0) or 0),
            text.parse_timestamp(_entry_field(entry, "created_at", "")),
        )

    def _over() -> bool:
        return (
            len(active) > max(1, int(max_entries))
            or sum(len(str(_entry_field(entry, "text", "") or "")) for entry in active)
            > int(max_total_chars)
        )

    while _over():
        candidates = [
            entry for entry in active
            if str(_entry_field(entry, "id", "")) not in protected
            and not is_protected_from_eviction(entry)
        ]
        if not candidates:
            break
        victim = min(candidates, key=_key)
        victim_id = str(_entry_field(victim, "id", ""))
        try:
            meta = _entry_field(victim, "meta", None)
            meta = dict(meta) if isinstance(meta, Mapping) else {}
            meta["evicted"] = True
            store.update_entry(
                victim_id,
                actor=actor,
                status="archived",
                archived_at=moment,
                updated_at=str(_entry_field(victim, "updated_at", moment) or moment),
                meta=meta,
            )
        except Exception:  # noqa: BLE001 - 淘汰失败不让写入回滚
            log.warning("记忆上限淘汰失败: %s", victim_id)
            break
        active.remove(victim)
        try:
            entries.remove(victim)
        except ValueError:
            pass
    return entries


@dataclass
class ApplyResult:
    """一次 ``apply_ops`` 的落库结果。"""

    entries: list[Entry] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    rejected: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.rejected

    @property
    def changed(self) -> bool:
        return bool(self.entries)


@dataclass
class _ResolvedTarget:
    db_path: Path
    config_dir: Path | None
    instance_id: str
    semantic_enabled: bool


def _validate_channel(channel: Any) -> str:
    value = str(channel or retrieval.DEFAULT_CHANNEL).strip().lower()
    if value not in retrieval.CHANNELS:
        raise ValueError(f"unknown memory channel: {channel!r}")
    return value


def _evidence_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _coerce_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return text.now_of(value)
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return text.now_of(datetime.fromisoformat(raw))
    except ValueError:
        return None


def _resolve_target(
    db_path_or_config: Any,
    instance_id: str = "",
) -> _ResolvedTarget:
    """把 Config 对象 / 配置目录 / db 路径统一解析为建库与迁移目标。"""
    explicit_instance = str(instance_id or "").strip()
    if isinstance(db_path_or_config, Mapping):
        raw_dir = (
            db_path_or_config.get("dir")
            or db_path_or_config.get("config_dir")
            or db_path_or_config.get("data_dir")
        )
        config_dir = Path(raw_dir) if raw_dir is not None else None
        resolved_instance = explicit_instance or str(
            db_path_or_config.get("instance_id") or "").strip()
        raw_db = db_path_or_config.get("db_path")
        if raw_db:
            db_path = Path(raw_db)
        elif config_dir is not None:
            db_path = schema.memory_db_path(config_dir, resolved_instance)
        else:
            raise ValueError("配置缺少 dir/config_dir/db_path")
        semantic = db_path_or_config.get("memory_semantic_enabled", True)
        data = db_path_or_config.get("data")
        if isinstance(data, Mapping) and "memory_semantic_enabled" in data:
            semantic = data["memory_semantic_enabled"]
        return _ResolvedTarget(
            db_path=db_path,
            config_dir=config_dir,
            instance_id=resolved_instance,
            semantic_enabled=bool(semantic),
        )
    if hasattr(db_path_or_config, "dir"):
        config_dir = Path(db_path_or_config.dir)
        resolved_instance = explicit_instance or str(
            getattr(db_path_or_config, "instance_id", "") or "").strip()
        data = getattr(db_path_or_config, "data", None)
        semantic = True
        if isinstance(data, Mapping) and "memory_semantic_enabled" in data:
            semantic = bool(data.get("memory_semantic_enabled"))
        return _ResolvedTarget(
            db_path=schema.memory_db_path(config_dir, resolved_instance),
            config_dir=config_dir,
            instance_id=resolved_instance,
            semantic_enabled=semantic,
        )
    if isinstance(db_path_or_config, (str, Path)):
        path = Path(db_path_or_config)
        if path.suffix.lower() in _DB_SUFFIXES:
            return _ResolvedTarget(
                db_path=path,
                config_dir=path.parent,
                instance_id=explicit_instance,
                semantic_enabled=True,
            )
        return _ResolvedTarget(
            db_path=schema.memory_db_path(path, explicit_instance),
            config_dir=path,
            instance_id=explicit_instance,
            semantic_enabled=True,
        )
    raise TypeError("db_path_or_config 必须是路径、Config 或映射")


class MemoryService:
    """记忆系统统一门面（按角色隔离；线程安全；可作上下文管理器）。"""

    def __init__(
        self,
        db_path_or_config: Any,
        character_id: str = "default",
        channel: str = "chat",
        instance_id: str = "",
        embedding_encoder: Any = None,
        clock: Callable[[], Any] | None = None,
        *,
        semantic_enabled: bool | None = None,
        enable_fts: bool | None = None,
        network_check: Callable[[str | Path], bool] | None = None,
        max_entries: int = MAX_ENTRIES,
        max_total_chars: int = MAX_TOTAL_CHARS,
    ) -> None:
        self.character_id = str(character_id or "default")
        self.channel = _validate_channel(channel)
        self._clock = clock
        self._lock = threading.RLock()
        self.max_entries = max(1, int(max_entries))
        self.max_total_chars = max(MAX_ENTRY_CHARS, int(max_total_chars))
        target = _resolve_target(db_path_or_config, instance_id)
        self.db_path = target.db_path
        self.config_dir = target.config_dir
        self.instance_id = target.instance_id
        self.semantic_enabled = (
            target.semantic_enabled if semantic_enabled is None else bool(semantic_enabled)
        )
        self._closed = False
        self._owns_encoder = False
        self._encoder = embedding_encoder
        if self._encoder is None and self.semantic_enabled:
            self._encoder = embedding.shared_encoder()
            self._owns_encoder = False
            embedding.schedule_warmup(self._encoder)
        self._store = MemoryStore(
            self.db_path,
            network_check=network_check,
            enable_fts=enable_fts,
            clock=clock,
        )
        self._consolidate_list = self.load
        self._consolidate_apply = self._apply_consolidate_ops
        self._migration_report = None
        if self.config_dir is not None:
            try:
                self._migration_report = migrate.migrate(
                    self.config_dir,
                    store=self._store,
                    instance_id=self.instance_id,
                    clock=clock,
                    rename=True,
                )
            except Exception:  # noqa: BLE001 - 迁移失败不得中断服务
                log.warning("旧记忆迁移失败（服务继续运行）: %s", self.config_dir)

    @classmethod
    def for_config(
        cls,
        config: Any,
        character_id: str = "default",
        channel: str = "chat",
        *,
        instance_id: str = "",
        embedding_encoder: Any = None,
        clock: Callable[[], Any] | None = None,
        semantic_enabled: bool | None = None,
        enable_fts: bool | None = None,
        network_check: Callable[[str | Path], bool] | None = None,
        max_entries: int = MAX_ENTRIES,
        max_total_chars: int = MAX_TOTAL_CHARS,
    ) -> "MemoryService":
        return cls(
            config,
            character_id=character_id,
            channel=channel,
            instance_id=instance_id,
            embedding_encoder=embedding_encoder,
            clock=clock,
            semantic_enabled=semantic_enabled,
            enable_fts=enable_fts,
            network_check=network_check,
            max_entries=max_entries,
            max_total_chars=max_total_chars,
        )

    # ------------------------------------------------------------ 属性 / 生命周期
    @property
    def store(self) -> MemoryStore:
        return self._store

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def migration_report(self):
        return self._migration_report

    @property
    def fts_enabled(self) -> bool:
        return self._store.fts_enabled

    @property
    def semantic_available(self) -> bool:
        return self._encoder_available()

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("MemoryService 已关闭")

    def flush(self):
        """把 WAL 落盘（PASSIVE checkpoint）；已关闭返回 None。"""
        with self._lock:
            if self._closed:
                return None
            return self._store.checkpoint("PASSIVE")

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._store.close()
            finally:
                if self._owns_encoder and self._encoder is not None:
                    try:
                        close_fn = getattr(self._encoder, "close", None)
                        if callable(close_fn):
                            close_fn()
                    except Exception:  # noqa: BLE001 - 关闭失败不抛
                        pass

    def __enter__(self) -> "MemoryService":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # ------------------------------------------------------------ 时间 / 编码器
    def _now_iso(self) -> str:
        if self._clock is None:
            return utc_now_iso()
        value = self._clock()
        if isinstance(value, datetime):
            return value.isoformat()
        return str(value)

    def _now_dt(self) -> datetime | None:
        if self._clock is None:
            return None
        return _coerce_datetime(self._clock())

    def _encoder_available(self) -> bool:
        enc = self._encoder
        if enc is None:
            return False
        try:
            available_fn = getattr(enc, "available", None)
            if callable(available_fn):
                return bool(available_fn())
            return True
        except Exception:  # noqa: BLE001 - 编码器异常按不可用
            return False

    def _model_name(self) -> str:
        try:
            return str(getattr(self._encoder, "model_name", "") or "embedding")
        except Exception:  # noqa: BLE001
            return "embedding"

    def _encoder_known_unloaded(self) -> bool:
        """真实懒加载编码器尚未预热完成（fake 编码器无 ``loaded`` 属性）。"""
        try:
            loaded = getattr(self._encoder, "loaded", None)
        except Exception:  # noqa: BLE001
            return False
        return isinstance(loaded, bool) and not loaded

    def _encode(self, value: str, *, is_query: bool) -> list[float] | None:
        enc = self._encoder
        if enc is None or not isinstance(value, str) or not value.strip():
            return None
        if self._encoder_known_unloaded():
            # 不在写入/检索热路径阻塞 ONNX 冷加载；预热完成后自动恢复语义能力。
            return None
        try:
            if is_query:
                fn = getattr(enc, "encode_query", None)
                if callable(fn):
                    vec = fn(value)
                else:
                    fn = getattr(enc, "encode_document", None)
                    if callable(fn):
                        vec = fn(value)
                    else:
                        fn = getattr(enc, "encode", None)
                        if not callable(fn):
                            return None
                        try:
                            vec = fn(value, is_query=True)
                        except TypeError:
                            vec = fn(value)
            else:
                fn = getattr(enc, "encode_document", None)
                if callable(fn):
                    vec = fn(value)
                else:
                    fn = getattr(enc, "encode", None)
                    if not callable(fn):
                        return None
                    try:
                        vec = fn(value, is_query=False)
                    except TypeError:
                        vec = fn(value)
        except Exception:  # noqa: BLE001 - 推理失败降级
            return None
        if vec is None:
            return None
        try:
            result = [float(item) for item in vec]
        except (TypeError, ValueError):
            return None
        return result or None

    def _embed_entry(
        self,
        entry: Entry,
        *,
        clear_on_failure: bool = False,
        vec: list[float] | None = None,
    ) -> None:
        if not self._encoder_available():
            return
        if vec is None and self._encoder_known_unloaded():
            return
        source = f"{entry.text} {entry.context}".strip()
        if vec is None:
            vec = self._encode(source, is_query=False) if source else None
        try:
            if vec is None:
                if clear_on_failure:
                    self._store.delete_embedding(entry.id)
                return
            self._store.upsert_embedding(
                entry.id,
                self._model_name(),
                len(vec),
                embedding.encode_vector(vec),
            )
        except Exception:  # noqa: BLE001 - 向量写入失败不影响主流程
            log.warning("写入记忆向量失败: %s", entry.id)

    def _make_vector_search(
        self,
        entries: list[dict[str, Any]],
    ) -> Callable[[str, int], list[tuple[str, float]]] | None:
        if not self._encoder_available():
            return None
        model_name = self._model_name()

        def _search(query_text: str, top_k: int) -> list[tuple[str, float]]:
            query_vec = self._encode(query_text, is_query=True)
            if not query_vec:
                return []
            limit = max(1, int(top_k))
            try:
                records = self._store.list_embeddings(model=model_name or "")
            except Exception:  # noqa: BLE001 - 已关闭/读失败退化为纯词法
                return []
            wanted = {str(entry.get("id") or "") for entry in entries}
            rows = [
                record for record in records
                if record.entry_id in wanted and record.dim == len(query_vec)
                and not (model_name and record.model and record.model != model_name)
            ]
            if not rows:
                return []
            try:
                import numpy as np

                query_array = np.asarray(query_vec, dtype=np.float32)
                query_norm = float(np.linalg.norm(query_array))
                if query_norm <= 0.0:
                    return []
                matrix = np.vstack([
                    np.frombuffer(record.vec, dtype="<f4", count=len(query_vec))
                    for record in rows
                ])
                norms = np.linalg.norm(matrix, axis=1)
                valid = norms > 0.0
                if not valid.any():
                    return []
                scores = (matrix @ query_array) / (norms * query_norm)
                hits = [
                    (rows[index].entry_id, float(score))
                    for index, score in enumerate(scores.tolist())
                    if valid[index] and score > 0.0
                ]
            except Exception:  # noqa: BLE001 - numpy 缺失/异常回退 Python 余弦
                hits = []
                for record in rows:
                    try:
                        vec = embedding.decode_vector(record.vec)
                    except (TypeError, ValueError):
                        continue
                    score = embedding.cosine_similarity(query_vec, vec)
                    if score > 0.0:
                        hits.append((record.entry_id, score))
            hits.sort(key=lambda item: (-item[1], item[0]))
            return hits[:limit]

        return _search

    def _similarity_fn(
        self,
        entries: list[dict[str, Any]] | None = None,
    ) -> Callable[[str, str], float] | None:
        """向量相似去重回调：复用已存向量，仅编码新文本（不再逐候选推理）。

        候选缺少已存向量时按词法 Jaccard 兜底，避免每次 add 都做 N 次 ONNX 推理。
        """
        if not self._encoder_available():
            return None
        model_name = self._model_name()
        vectors: dict[str, list[float]] = {}
        id_by_text: dict[str, str] = {}
        if entries:
            try:
                ids = [str(item.get("id") or "") for item in entries if item.get("id")]
                records = self._store.get_embeddings(ids, model=model_name or "")
                for record in records:
                    if model_name and record.model and record.model != model_name:
                        continue
                    try:
                        vectors[record.entry_id] = embedding.decode_vector(record.vec)
                    except (TypeError, ValueError):
                        continue
            except Exception:  # noqa: BLE001 - 读不到向量时退化为词法兜底
                records = []
            for item in entries:
                entry_id = str(item.get("id") or "")
                text_value = policy.sanitize_text(
                    item.get("text"), max_chars=10**9)
                if entry_id and text_value:
                    id_by_text.setdefault(text_value, entry_id)
        cache: dict[str, list[float]] = {}

        def _right_vec(value: str) -> list[float]:
            if value not in cache:
                cache[value] = self._encode(value, is_query=False) or []
            return cache[value]

        def _similarity(left: str, right: str) -> float:
            left_text = str(left or "")
            right_text = str(right or "")
            right_vec = _right_vec(right_text)
            entry_id = id_by_text.get(left_text)
            left_vec = vectors.get(entry_id, []) if entry_id else []
            if left_vec and right_vec:
                return embedding.cosine_similarity(left_vec, right_vec)
            # 缺已存向量：词法兜底（不触发候选侧 ONNX 编码）。
            left_words = set(text.extract_keywords(left_text))
            right_words = set(text.extract_keywords(right_text))
            if not left_words or not right_words:
                return 0.0
            return len(left_words & right_words) / len(left_words | right_words)

        # 供 apply_ops 复用本轮已编码的新文本向量（避免新条目二次推理）。
        setattr(_similarity, "_vector_cache", cache)
        return _similarity

    # ------------------------------------------------------------ 读 / 导出
    def _load_dicts(
        self,
        *,
        status: Any = None,
        visibility: str | None = None,
        layer: str | None = None,
        source_type: str | None = None,
        include_deleted: bool = False,
    ) -> list[dict[str, Any]]:
        entries = self._store.list_entries(
            self.character_id,
            status=status,
            visibility=visibility,
            layer=layer,
            source_type=source_type,
            include_deleted=include_deleted,
        )
        return [entry.as_dict() for entry in entries]

    def load(
        self,
        *,
        status: Any = None,
        visibility: str | None = None,
        layer: str | None = None,
        source_type: str | None = None,
        include_deleted: bool = False,
    ) -> list[dict[str, Any]]:
        """读取当前角色的记忆条目（默认不含 deleted；含 archived/superseded）。"""
        with self._lock:
            self._ensure_open()
            return self._load_dicts(
                status=status,
                visibility=visibility,
                layer=layer,
                source_type=source_type,
                include_deleted=include_deleted,
            )

    def export(
        self,
        *,
        include_deleted: bool = False,
        format: str = "dict",
    ) -> Any:
        """导出当前角色记忆；``format='json'`` 返回 JSON 字符串。"""
        with self._lock:
            self._ensure_open()
            entries = self._store.list_entries(
                self.character_id, include_deleted=include_deleted)
            payload = {
                "version": 1,
                "character_id": self.character_id,
                "exported_at": self._now_iso(),
                "count": len(entries),
                "entries": [entry.as_dict() for entry in entries],
            }
        if str(format or "").strip().lower() == "json":
            return json.dumps(payload, ensure_ascii=False, indent=2)
        return payload

    # ------------------------------------------------------------ 写入管线
    def _normalize_ops(self, ops: Any) -> list[Any]:
        if isinstance(ops, Mapping):
            items: list[Any] = [ops]
        elif ops is None:
            items = []
        else:
            try:
                items = list(ops)
            except TypeError:
                items = [ops]
        normalized: list[Any] = []
        for raw in items:
            if not isinstance(raw, Mapping):
                normalized.append(raw)
                continue
            item = dict(raw)
            if "id" in item and not item.get("target_id"):
                item["target_id"] = item.get("id")
            normalized.append(item)
        return normalized

    @staticmethod
    def _batch_source_and_trust(
        ops: list[Any],
        source_type: str | None,
        trust: str | None,
    ) -> tuple[str, str | None]:
        if source_type is not None:
            return str(source_type), trust
        sources = {
            str(item.get("source_type") or "").strip().lower()
            for item in ops
            if isinstance(item, Mapping) and str(item.get("source_type") or "").strip()
        }
        resolved_source = next(iter(sources)) if len(sources) == 1 else "chat"
        resolved_trust = trust
        if resolved_trust is None:
            trusts = {
                str(item.get("trust") or "").strip().lower()
                for item in ops
                if isinstance(item, Mapping) and str(item.get("trust") or "").strip()
            }
            if len(trusts) == 1:
                resolved_trust = next(iter(trusts))
        return resolved_source, resolved_trust

    def _apply_ttl_fields(self, data: dict[str, Any], now_iso: str) -> None:
        source = str(data.get("source_type") or "")
        seconds = policy.ttl_seconds(source)
        if not seconds:
            return
        created = str(data.get("created_at") or now_iso)
        deadline = policy.ttl_deadline(source, created)
        if not deadline:
            return
        if not data.get("valid_to"):
            data["valid_to"] = deadline
        meta = data.get("meta")
        if not isinstance(meta, dict):
            meta = {}
        meta.setdefault("expires_at", deadline)
        meta.setdefault("ttl_days", seconds // 86400)
        data["meta"] = meta

    def _normalize_policy_entry(
        self,
        item: Mapping[str, Any],
        now_iso: str,
        *,
        is_new: bool,
    ) -> dict[str, Any]:
        data = dict(item)
        data["character_id"] = self.character_id
        raw_source = str(data.get("source_type") or "chat").strip().lower()
        data["source_type"] = _POLICY_TO_MODEL_SOURCE.get(
            raw_source, normalize_source_type(raw_source))
        trust = normalize_trust(data.get("trust"))
        layer = normalize_layer(data.get("layer"))
        if trust == "external" and layer == "user":
            layer = "fact"
        data["layer"] = layer
        data["trust"] = trust
        data["visibility"] = normalize_visibility(data.get("visibility"))
        data["status"] = normalize_status(data.get("status"))
        data["text"] = str(data.get("text") or "")
        data["context"] = str(data.get("context") or "")
        data["keywords"] = normalize_keywords(data.get("keywords"))
        meta = data.get("meta")
        data["meta"] = meta if isinstance(meta, dict) else {}
        try:
            data["importance"] = float(data.get("importance", 1.0))
        except (TypeError, ValueError):
            data["importance"] = 1.0
        data["evidence"] = _evidence_text(data.get("evidence"))
        data["created_at"] = str(data.get("created_at") or now_iso)
        data["updated_at"] = str(data.get("updated_at") or data["created_at"])
        for name in ("source_id", "source_name"):
            data[name] = str(data.get(name) or "")
        if is_new:
            self._apply_ttl_fields(data, now_iso)
        return {name: data.get(name) for name in ENTRY_FIELDS if name != "id"}

    def apply_ops(
        self,
        ops: Any,
        *,
        source_type: str | None = None,
        trust: str | None = None,
        actor: str | None = None,
        now: Any = None,
        similarity: Callable[[str, str], float] | None = None,
        max_text_chars: int = policy.MAX_OP_TEXT_CHARS,
        max_ops: int = policy.MAX_OPS,
    ) -> ApplyResult:
        """经 policy 信任隔离执行一批记忆操作并落库（含审计事件）。"""
        with self._lock:
            self._ensure_open()
            normalized_ops = self._normalize_ops(ops)
            resolved_source, resolved_trust = self._batch_source_and_trust(
                normalized_ops, source_type, trust)
            now_iso = str(now) if isinstance(now, str) and now.strip() else self._now_iso()
            if isinstance(now, datetime):
                now_iso = text.now_of(now).isoformat()
            effective_actor = str(actor or resolved_source or "system")
            existing = self._load_dicts()
            old_by_id = {str(item["id"]): item for item in existing}
            sim_fn = (
                similarity if similarity is not None
                else self._similarity_fn(existing)
            )
            result = policy.apply_policy(
                existing,
                normalized_ops,
                resolved_source,
                resolved_trust,
                similarity=sim_fn,
                now=now_iso,
                id_factory=lambda: uuid.uuid4().hex,
                max_text_chars=max_text_chars,
                max_ops=max_ops,
            )
            effective_trust = policy.resolve_trust(resolved_source, resolved_trust)
            persisted: list[Entry] = []
            pending_embeds: list[tuple[Entry, bool]] = []
            with self._store.transaction():
                for item in result.entries:
                    entry_id = str(item.get("id") or "")
                    if not entry_id:
                        continue
                    if entry_id not in old_by_id:
                        data = self._normalize_policy_entry(item, now_iso, is_new=True)
                        entry = Entry(id=entry_id, **data)
                        added = self._store.add_entry(entry, actor=effective_actor)
                        pending_embeds.append((added, False))
                        persisted.append(added)
                        continue
                    old = old_by_id[entry_id]
                    data = self._normalize_policy_entry(item, now_iso, is_new=False)
                    changed = {
                        name: data[name]
                        for name in data
                        if data.get(name) != old.get(name)
                    }
                    if not changed:
                        continue
                    updated = self._store.update_entry(
                        entry_id, actor=effective_actor, **changed)
                    if updated is not None:
                        if "text" in changed or "context" in changed:
                            pending_embeds.append((updated, True))
                        persisted.append(updated)
                for event in result.events:
                    action = str(event.get("action") or "event")
                    entry_id = event.get("entry_id") or event.get("target_id")
                    self._store.log_event(
                        f"policy_{action}",
                        entry_id=str(entry_id) if entry_id else None,
                        character_id=self.character_id,
                        actor=effective_actor,
                        source=resolved_source,
                        trust=effective_trust,
                        meta=dict(event),
                    )
                for rejected in result.rejected:
                    self._store.log_event(
                        "policy_rejected",
                        entry_id=None,
                        character_id=self.character_id,
                        actor=effective_actor,
                        source=resolved_source,
                        trust=effective_trust,
                        meta=dict(rejected),
                    )
            # 向量编码在写事务提交之后：编码失败/超时绝不回滚记忆写入。
            sim_cache = getattr(sim_fn, "_vector_cache", None)
            for entry, clear_on_failure in pending_embeds:
                vec = None
                if isinstance(sim_cache, dict):
                    source = f"{entry.text} {entry.context}".strip()
                    cached = sim_cache.get(entry.text)
                    if source == entry.text and cached:
                        vec = cached
                self._embed_entry(
                    entry, clear_on_failure=clear_on_failure, vec=vec)
            if persisted:
                self._enforce_limits_after_ops(
                    {entry.id for entry in persisted}, now_iso)
            return ApplyResult(
                entries=persisted,
                events=list(result.events),
                rejected=list(result.rejected),
            )

    def _enforce_limits_after_ops(self, protected_ids: set[str], now_iso: str) -> None:
        try:
            entries = self._store.list_entries(self.character_id)
            enforce_entry_limits(
                self._store,
                entries,
                protected_ids,
                max_entries=self.max_entries,
                max_total_chars=self.max_total_chars,
                actor="system",
                now_iso=now_iso,
            )
        except Exception:  # noqa: BLE001 - 上限淘汰失败不影响已提交写入
            log.warning("记忆上限检查失败: %s", self.character_id)

    def _result_entry(
        self,
        result: ApplyResult,
        fallback_text: str | None = None,
    ) -> Entry | None:
        if result.entries:
            return result.entries[-1]
        for event in reversed(result.events or ()):
            reason = str(event.get("reason") or "")
            if reason in ("manual_protected", "entry_protected"):
                continue
            entry_id = event.get("entry_id") or event.get("target_id")
            if not entry_id:
                continue
            entry = self._store.get_entry(str(entry_id))
            if entry is not None and entry.character_id == self.character_id:
                return entry
        if fallback_text:
            for entry in self._store.list_entries(self.character_id):
                if entry.text == fallback_text:
                    return entry
        return None

    def add(
        self,
        text: str,
        *,
        layer: str | None = None,
        context: str = "",
        keywords: list[str] | None = None,
        source_type: str = "manual",
        trust: str | None = None,
        source_id: str = "",
        source_name: str = "",
        visibility: str | None = None,
        importance: float | None = None,
        evidence: Any = None,
        meta: Mapping[str, Any] | None = None,
        actor: str | None = None,
        now: Any = None,
    ) -> Entry | None:
        """新增一条记忆（默认 manual/user 信任；经 policy 去重与信任隔离）。"""
        if not str(text or "").strip():
            raise ValueError("记忆条目 text 不能为空")
        op: dict[str, Any] = {
            "op": "ADD",
            "text": str(text),
            "context": context or "",
            "source_type": source_type,
        }
        if layer is not None:
            op["layer"] = layer
        if keywords:
            op["keywords"] = list(keywords)
        if trust is not None:
            op["trust"] = trust
        if source_id:
            op["source_id"] = source_id
        if source_name:
            op["source_name"] = source_name
        if visibility is not None:
            op["visibility"] = visibility
        op["importance"] = 1.0 if importance is None else importance
        if evidence is not None:
            op["evidence"] = evidence
        if meta is not None:
            op["meta"] = dict(meta)
        with self._lock:
            result = self.apply_ops(
                [op],
                source_type=source_type,
                trust=trust,
                actor=actor or source_type,
                now=now,
            )
            entry = self._result_entry(result, fallback_text=str(text))
            if entry is None and result.rejected:
                log.warning("记忆写入被策略拒绝: %s", result.rejected[0])
            return entry

    def forget(
        self,
        target_id: str | None = None,
        *,
        text: str | None = None,
        target_text: str | None = None,
        source_type: str = "manual",
        trust: str | None = None,
        actor: str | None = "user",
        now: Any = None,
    ) -> ApplyResult:
        """用户明确要求删除：标记 status=deleted + valid_to（软删除，可审计）。"""
        op: dict[str, Any] = {"op": "FORGET", "explicit_user_delete": True}
        if target_id:
            op["target_id"] = str(target_id)
        if target_text is not None:
            op["target_text"] = target_text
        if text is not None:
            op["text"] = text
        with self._lock:
            return self.apply_ops(
                [op],
                source_type=source_type,
                trust=trust,
                actor=actor,
                now=now,
            )

    def archive(
        self,
        entry_id: str,
        archived: bool = True,
        *,
        actor: str = "user",
    ) -> Entry | None:
        """归档/取消归档当前角色的一条记忆；恢复时清除自动淘汰标记。"""
        with self._lock:
            self._ensure_open()
            entry = self._store.get_entry(str(entry_id))
            if entry is None or entry.character_id != self.character_id:
                return None
            if not archived and isinstance(entry.meta, dict) and entry.meta.get("evicted"):
                meta = {k: v for k, v in entry.meta.items() if k != "evicted"}
                return self._store.update_entry(
                    str(entry_id),
                    actor=actor,
                    status="active",
                    archived_at=None,
                    meta=meta,
                )
            return self._store.archive_entry(str(entry_id), archived, actor=actor)

    def restore(self, entry_id: str, *, actor: str = "user") -> Entry | None:
        return self.archive(entry_id, False, actor=actor)

    def clear(self, *, actor: str = "user") -> int:
        """彻底删除当前角色的全部记忆（含软删除条目与向量），返回删除条数。"""
        with self._lock:
            self._ensure_open()
            entries = self._store.list_entries(
                self.character_id, include_deleted=True)
            if not entries:
                return 0
            with self._store.transaction():
                for entry in entries:
                    self._store.delete_entry(entry.id, actor=actor, hard=True)
                self._store.log_event(
                    "clear",
                    character_id=self.character_id,
                    actor=actor,
                    meta={"count": len(entries)},
                )
            return len(entries)

    # ------------------------------------------------------------ 提取器入口
    def remember_file(
        self,
        filename: Any,
        sha256: Any,
        summary: Any,
        key_points: Any = None,
        *,
        source_id: str | None = None,
        now: Any = None,
        actor: str = "file",
    ) -> Entry | None:
        """文件解读完成写文件卡：external + fact + private，TTL 90 天。"""
        moment = _coerce_datetime(now) or self._now_dt() or text.now_of()
        card = extract.build_file_card(
            filename, sha256, summary, key_points,
            now=moment, source_id=source_id,
        )
        if card is None:
            return None
        with self._lock:
            result = self.apply_ops(
                [{"op": "ADD", **card}],
                source_type="file",
                trust="external",
                actor=actor,
                now=moment.isoformat(),
            )
            return self._result_entry(result, fallback_text=card["text"])

    def remember_danmaku(
        self,
        events: Any = None,
        *,
        session_id: str = "",
        text: Any = None,
        meta: Mapping[str, Any] | None = None,
        now: Any = None,
        relevance: float | None = None,
        relevance_gate: Callable[[str, Mapping[str, Any]], Any] | None = None,
        min_relevance: float = extract.DANMAKU_MIN_RELEVANCE,
        max_topics: int = extract.DANMAKU_DEFAULT_MAX_TOPICS,
        max_gifts: int = extract.DANMAKU_DEFAULT_MAX_GIFTS,
        single: bool | None = None,
        actor: str = "danmaku",
    ) -> Entry | None:
        """写弹幕记忆：默认聚合 topic 摘要（public/TTL 7 天），或单条明确记忆。"""
        moment = _coerce_datetime(now) or self._now_dt() or text.now_of()
        if text is None and isinstance(events, str):
            text = events
            events = None
        if single is None:
            single = events is None and text is not None
        if single:
            if text is None:
                return None
            built = extract.build_danmaku_single(
                text,
                session_id=session_id,
                now=moment,
                meta=meta,
                relevance=relevance,
                relevance_gate=relevance_gate,
                min_relevance=min_relevance,
            )
        else:
            event_items: Any = events
            if isinstance(events, Mapping):
                event_items = [events]
            built = extract.build_danmaku_digest(
                event_items or [],
                session_id=session_id,
                now=moment,
                max_topics=max_topics,
                max_gifts=max_gifts,
            )
        if built is None:
            return None
        with self._lock:
            result = self.apply_ops(
                [{"op": "ADD", **built}],
                source_type="danmaku",
                trust="external",
                actor=actor,
                now=moment.isoformat(),
            )
            return self._result_entry(result, fallback_text=built["text"])

    # ------------------------------------------------------------ 检索 / 注入
    def recall(
        self,
        query: str = "",
        *,
        channel: str | None = None,
        top_k: int = RECALL_TOP_K,
        char_limit: int = RECALL_CHAR_LIMIT,
        seen: Any = None,
        temporal: bool | None = None,
        external_top_k: int = EXTERNAL_TOP_K,
        external_char_limit: int = EXTERNAL_CHAR_LIMIT,
        lexical_weight: float = BM25_WEIGHT,
        vector_weight: float = VECTOR_WEIGHT,
        rrf_k: int = RRF_K,
        cosine_threshold: float = COSINE_THRESHOLD,
        min_ratio: float = RELATIVE_MIN_RATIO,
        now: Any = None,
    ) -> RecallResult:
        """按需召回：内部记忆 top3/600 字 + 外部资料 top2/400 字。"""
        with self._lock:
            self._ensure_open()
            channel_name = _validate_channel(channel or self.channel)
            entries = self._load_dicts()
            vector_fn = self._make_vector_search(entries)
            moment = _coerce_datetime(now) or self._now_dt()
            return retrieval.recall(
                entries,
                query,
                channel=channel_name,
                now=moment,
                top_k=top_k,
                char_limit=char_limit,
                vector_search=vector_fn,
                seen=seen,
                temporal=temporal,
                external_top_k=external_top_k,
                external_char_limit=external_char_limit,
                lexical_weight=lexical_weight,
                vector_weight=vector_weight,
                rrf_k=rrf_k,
                cosine_threshold=cosine_threshold,
                min_ratio=min_ratio,
            )

    def inject(
        self,
        query: str = "",
        *,
        channel: str | None = None,
        now: Any = None,
        seen: Any = None,
        temporal: bool | None = None,
        top_k: int = RECALL_TOP_K,
        char_limit: int = DYNAMIC_BLOCK_LIMIT,
        external_top_k: int = EXTERNAL_TOP_K,
        external_char_limit: int = EXTERNAL_CHAR_LIMIT,
        time_text: str = "",
        lexical_weight: float = BM25_WEIGHT,
        vector_weight: float = VECTOR_WEIGHT,
        rrf_k: int = RRF_K,
        cosine_threshold: float = COSINE_THRESHOLD,
        min_ratio: float = RELATIVE_MIN_RATIO,
        as_text: bool = False,
    ) -> InjectionResult | str:
        """拼装一轮动态注入块（user 快照 ≤600 + 召回 ≤600 + 外部 ≤400）。"""
        with self._lock:
            self._ensure_open()
            channel_name = _validate_channel(channel or self.channel)
            entries = self._load_dicts()
            vector_fn = self._make_vector_search(entries)
            moment = _coerce_datetime(now) or self._now_dt()
            result = retrieval.build_injection(
                entries,
                query,
                channel=channel_name,
                now=moment,
                vector_search=vector_fn,
                top_k=top_k,
                char_limit=char_limit,
                external_top_k=external_top_k,
                external_char_limit=external_char_limit,
                seen=seen,
                temporal=temporal,
                time_text=time_text,
                lexical_weight=lexical_weight,
                vector_weight=vector_weight,
                rrf_k=rrf_k,
                cosine_threshold=cosine_threshold,
                min_ratio=min_ratio,
            )
            return result.text if as_text else result

    def search(
        self,
        query: str,
        *,
        mode: str = "hybrid",
        channel: str | None = None,
        top_k: int = 10,
        include_superseded: bool | None = None,
        temporal: bool | None = None,
        lexical_weight: float = BM25_WEIGHT,
        vector_weight: float = VECTOR_WEIGHT,
        rrf_k: int = RRF_K,
        cosine_threshold: float = COSINE_THRESHOLD,
        min_ratio: float = RELATIVE_MIN_RATIO,
        now: Any = None,
    ) -> list[tuple[float, dict[str, Any]]]:
        """检索：``mode=hybrid|fts|bm25``，返回 ``[(score, entry_dict), ...]``。"""
        query_text = str(query or "").strip()
        limit = max(0, int(top_k))
        if not query_text or limit == 0:
            return []
        with self._lock:
            self._ensure_open()
            channel_name = _validate_channel(channel or self.channel)
            entries = self._load_dicts()
            moment = _coerce_datetime(now) or self._now_dt()
            temporal_flag = (
                temporal
                if temporal is not None
                else (
                    bool(include_superseded)
                    if include_superseded is not None
                    else text.detect_time_query(query_text)
                )
            )
            normalized_mode = str(mode or "hybrid").strip().lower()
            if normalized_mode == "bm25":
                ranked = retrieval.bm25_search(
                    entries,
                    query_text,
                    now=moment,
                    channel=channel_name,
                    include_superseded=temporal_flag,
                    top_k=limit,
                    min_ratio=min_ratio,
                )
            elif normalized_mode in ("fts", "fts5"):
                ranked = retrieval.fts5_search(
                    entries,
                    query_text,
                    now=moment,
                    channel=channel_name,
                    include_superseded=temporal_flag,
                    limit=limit,
                    min_ratio=min_ratio,
                )
            else:
                vector_fn = self._make_vector_search(entries)

                def _fts_search(query_value: str, top: int):
                    return retrieval.fts5_search(
                        entries,
                        query_value,
                        now=moment,
                        channel=channel_name,
                        include_superseded=temporal_flag,
                        limit=top,
                        min_ratio=min_ratio,
                    )

                ranked = retrieval.hybrid_search(
                    entries,
                    query_text,
                    now=moment,
                    channel=channel_name,
                    include_superseded=temporal_flag,
                    vector_search=vector_fn,
                    fts_search=_fts_search,
                    top_k=limit,
                    lexical_weight=lexical_weight,
                    vector_weight=vector_weight,
                    rrf_k=rrf_k,
                    cosine_threshold=cosine_threshold,
                    min_ratio=min_ratio,
                )
            return list(ranked[:limit])

    # ------------------------------------------------------------ 整理
    def _apply_consolidate_ops(self, ops: Any) -> ApplyResult:
        normalized: list[dict[str, Any]] = []
        for raw in ops or ():
            if not isinstance(raw, Mapping):
                continue
            item = dict(raw)
            if not item.get("evidence"):
                item["evidence"] = ["consolidate"]
            if str(item.get("op") or "").upper() == "FORGET":
                item["explicit_user_delete"] = True
            normalized.append(item)
        if not normalized:
            return ApplyResult()
        return self.apply_ops(
            normalized,
            source_type="extract",
            trust="derived",
            actor="consolidate",
        )

    def consolidate(
        self,
        llm_call: Callable[[list[dict[str, str]]], Any] | None = None,
        *,
        now: Any = None,
        max_entries_per_call: int = MAX_ENTRIES_PER_LLM_CALL,
        max_llm_calls: int = MAX_LLM_CALLS_PER_RUN,
    ) -> ConsolidateResult:
        """sleep-time 整理：本地去重 + 最多 1 次 LLM 合并（≤20 条），单飞。"""
        self._ensure_open()
        moment = _coerce_datetime(now) or self._now_dt()
        return run_consolidate(
            self,
            llm_call,
            now=moment,
            list_entries=self._consolidate_list,
            apply_ops=self._consolidate_apply,
            max_entries_per_call=max_entries_per_call,
            max_llm_calls=max_llm_calls,
            single_flight=True,
        )


__all__ = [
    "ApplyResult",
    "MAX_ENTRIES",
    "MAX_ENTRY_CHARS",
    "MAX_TOTAL_CHARS",
    "MemoryService",
    "enforce_entry_limits",
    "is_protected_from_eviction",
]
