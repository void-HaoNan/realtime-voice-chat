# -*- coding: utf-8 -*-
"""记忆库存储层：SQLite 单文件、线程安全 CRUD、事务与 FTS5/BM25 检索。

并发口径：
- 单连接 + 进程内可重入锁串行化所有操作；跨进程靠 SQLite 锁与
  ``BEGIN IMMEDIATE``（``busy_timeout=3000``）；
- 写操作全部在 ``transaction()`` 内完成（条目 + FTS + 审计同事务）；
- FTS5 不可用时自动走 Python BM25 回退，接口与返回类型一致。
"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from . import schema
from .models import (
    ENTRY_FIELDS,
    Entry,
    EmbeddingRecord,
    MemoryEvent,
    ProactiveEvent,
    QUERY_KEYWORD_LIMIT,
    entry_from_mapping,
    entry_from_row,
    event_from_row,
    extract_keywords,
    keywords_for,
    normalize_keywords,
    normalize_layer,
    normalize_source_type,
    normalize_status,
    normalize_trust,
    normalize_visibility,
    parse_iso_ts,
    proactive_from_row,
    utc_now_iso,
)

BM25_K1 = 1.2
BM25_B = 0.6
_WRITE_FIELDS = tuple(name for name in ENTRY_FIELDS if name != "id")
_CHECKPOINT_MODES = frozenset({"PASSIVE", "FULL", "RESTART", "TRUNCATE"})


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _statuses(value: str | Iterable[str] | None) -> tuple[str, ...] | None:
    if value is None:
        return None
    if isinstance(value, str):
        return (normalize_status(value),)
    return tuple(normalize_status(item) for item in value)


class MemoryStore:
    """记忆库门面；所有公开方法线程安全。"""

    def __init__(
        self,
        path: str | Path,
        *,
        network_check: Callable[[str | Path], bool] | None = None,
        enable_fts: bool | None = None,
        clock: Callable[[], Any] | None = None,
    ) -> None:
        self.path = Path(path)
        self._clock = clock or utc_now_iso
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._conn: sqlite3.Connection | None = schema.connect_db(
            self.path, network_check=network_check)
        self._fts_enabled = schema.init_schema(self._conn, enable_fts=enable_fts)

    # ------------------------------------------------------------ 生命周期
    def _connection(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("MemoryStore 已关闭")
        return self._conn

    @property
    def fts_enabled(self) -> bool:
        return self._fts_enabled

    @property
    def fts_mode(self) -> str:
        return schema.FTS_MODE_FTS5 if self._fts_enabled else schema.FTS_MODE_BM25

    def close(self, *, checkpoint: bool = False) -> None:
        with self._lock:
            if self._conn is None:
                return
            if checkpoint:
                try:
                    if self._fts_enabled:
                        self._conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
                except sqlite3.Error:
                    pass
            self._conn.close()
            self._conn = None

    def __enter__(self) -> "MemoryStore":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _now(self) -> str:
        value = self._clock()
        if isinstance(value, datetime):
            return value.isoformat()
        return str(value)

    @contextmanager
    def transaction(self) -> Iterator["MemoryStore"]:
        """写事务：最外层 ``BEGIN IMMEDIATE``，内层复用，异常整体回滚。"""
        with self._lock:
            conn = self._connection()
            if self._tx_depth == 0:
                conn.execute("BEGIN IMMEDIATE")
            self._tx_depth += 1
            try:
                yield self
            except BaseException:
                self._tx_depth -= 1
                if self._tx_depth == 0:
                    try:
                        conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                raise
            else:
                self._tx_depth -= 1
                if self._tx_depth == 0:
                    try:
                        conn.execute("COMMIT")
                    except BaseException:
                        try:
                            conn.execute("ROLLBACK")
                        except sqlite3.Error:
                            pass
                        raise

    # ------------------------------------------------------------ 内部工具
    def _filter_clause(
        self,
        *,
        prefix: str = "",
        character_id: str | None = None,
        status: str | Iterable[str] | None = None,
        visibility: str | None = None,
        layer: str | None = None,
        source_type: str | None = None,
        include_deleted: bool = False,
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        col = (lambda name: f"{prefix}{name}")
        if character_id is not None:
            clauses.append(f"{col('character_id')} = ?")
            params.append(str(character_id))
        statuses = _statuses(status)
        if statuses:
            placeholders = ", ".join("?" for _ in statuses)
            clauses.append(f"{col('status')} IN ({placeholders})")
            params.extend(statuses)
        elif status is None and not include_deleted:
            clauses.append(f"{col('status')} != 'deleted'")
        if visibility is not None:
            clauses.append(f"{col('visibility')} = ?")
            params.append(normalize_visibility(visibility))
        if layer is not None:
            clauses.append(f"{col('layer')} = ?")
            params.append(normalize_layer(layer))
        if source_type is not None:
            clauses.append(f"{col('source_type')} = ?")
            params.append(normalize_source_type(source_type))
        sql = (" AND ".join(clauses)) if clauses else "1 = 1"
        return sql, params

    def _fts_sync(self, entry: Entry) -> None:
        if not self._fts_enabled:
            return
        conn = self._connection()
        conn.execute("DELETE FROM entries_fts WHERE entry_id = ?", (entry.id,))
        if entry.status == "deleted":
            return
        tokens = keywords_for(entry)
        conn.execute(
            "INSERT INTO entries_fts(entry_id, text, context, keywords) "
            "VALUES(?, ?, ?, ?)",
            (entry.id, entry.text, entry.context, " ".join(tokens)),
        )

    def _fts_delete(self, entry_id: str) -> None:
        if not self._fts_enabled:
            return
        self._connection().execute(
            "DELETE FROM entries_fts WHERE entry_id = ?", (str(entry_id),))

    def _insert_event_locked(
        self,
        op: str,
        *,
        entry: Entry | None = None,
        entry_id: str | None = None,
        character_id: str | None = None,
        actor: str = "system",
        source: str | None = None,
        trust: str | None = None,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
        meta: dict[str, Any] | None = None,
        ts: str | None = None,
    ) -> int:
        conn = self._connection()
        if entry is not None:
            entry_id = entry_id or entry.id
            character_id = character_id if character_id is not None else entry.character_id
            source = source if source is not None else entry.source_type
            trust = trust if trust is not None else entry.trust
        cursor = conn.execute(
            "INSERT INTO memory_events"
            "(ts, op, entry_id, character_id, actor, source, trust, before, after, meta) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ts or self._now(),
                str(op),
                entry_id,
                character_id,
                str(actor or "system"),
                source,
                trust,
                _dumps(before) if before is not None else None,
                _dumps(after) if after is not None else None,
                _dumps(meta) if meta is not None else None,
            ),
        )
        return int(cursor.lastrowid or 0)

    # ------------------------------------------------------------ 条目 CRUD
    def add_entry(
        self,
        entry: Entry | dict[str, Any],
        *,
        actor: str = "system",
        log_event: bool = True,
    ) -> Entry:
        item = entry_from_mapping(entry)
        if not item.text.strip():
            raise ValueError("记忆条目 text 不能为空")
        if not item.keywords:
            item.keywords = extract_keywords(f"{item.text} {item.context}".strip())
        row = item.to_db()
        columns = ", ".join(ENTRY_FIELDS)
        placeholders = ", ".join("?" for _ in ENTRY_FIELDS)
        with self.transaction():
            self._connection().execute(
                f"INSERT INTO entries ({columns}) VALUES ({placeholders})",
                [row[name] for name in ENTRY_FIELDS],
            )
            self._fts_sync(item)
            if log_event:
                self._insert_event_locked(
                    "add", entry=item, actor=actor, after=item.as_dict())
        return item

    def get_entry(self, entry_id: str) -> Entry | None:
        with self._lock:
            row = self._connection().execute(
                "SELECT * FROM entries WHERE id = ?", (str(entry_id),)
            ).fetchone()
            return entry_from_row(row) if row is not None else None

    def update_entry(
        self,
        entry_id: str,
        *,
        actor: str = "system",
        log_event: bool = True,
        **fields: Any,
    ) -> Entry | None:
        if not fields:
            return self.get_entry(entry_id)
        unknown = set(fields) - set(_WRITE_FIELDS)
        if unknown:
            raise ValueError(f"未知或不可修改字段: {sorted(unknown)}")
        values: dict[str, Any] = {}
        for name, value in fields.items():
            if name == "keywords":
                values[name] = _dumps(normalize_keywords(value))
            elif name == "meta":
                if isinstance(value, str):
                    values[name] = value
                else:
                    values[name] = _dumps(value if isinstance(value, dict) else {})
            elif name == "layer":
                values[name] = normalize_layer(value)
            elif name == "source_type":
                values[name] = normalize_source_type(value)
            elif name == "trust":
                values[name] = normalize_trust(value)
            elif name == "visibility":
                values[name] = normalize_visibility(value)
            elif name == "status":
                values[name] = normalize_status(value)
            elif name == "importance":
                values[name] = float(value)
            elif name == "hits":
                values[name] = int(value)
            elif name in ("text", "context", "character_id", "source_id",
                          "source_name", "evidence"):
                values[name] = str(value or "")
            else:
                values[name] = value
        with self.transaction():
            conn = self._connection()
            old_row = conn.execute(
                "SELECT * FROM entries WHERE id = ?", (str(entry_id),)
            ).fetchone()
            if old_row is None:
                return None
            old = entry_from_row(old_row)
            if "updated_at" not in values:
                values["updated_at"] = self._now()
            if (values.get("status") == "archived"
                    and "archived_at" not in values
                    and not old.archived_at):
                values["archived_at"] = self._now()
            assignments = ", ".join(f"{name} = ?" for name in values)
            conn.execute(
                f"UPDATE entries SET {assignments} WHERE id = ?",
                [*values.values(), str(entry_id)],
            )
            new_row = conn.execute(
                "SELECT * FROM entries WHERE id = ?", (str(entry_id),)
            ).fetchone()
            new = entry_from_row(new_row)
            self._fts_sync(new)
            if log_event:
                self._insert_event_locked(
                    "update",
                    entry=new,
                    actor=actor,
                    before=old.as_dict(),
                    after=new.as_dict(),
                )
            return new

    def delete_entry(
        self,
        entry_id: str,
        *,
        actor: str = "system",
        hard: bool = False,
        log_event: bool = True,
    ) -> bool:
        with self.transaction():
            conn = self._connection()
            row = conn.execute(
                "SELECT * FROM entries WHERE id = ?", (str(entry_id),)
            ).fetchone()
            if row is None:
                return False
            old = entry_from_row(row)
            if hard:
                self._fts_delete(old.id)
                conn.execute("DELETE FROM embeddings WHERE entry_id = ?", (old.id,))
                conn.execute("DELETE FROM entries WHERE id = ?", (old.id,))
                if log_event:
                    self._insert_event_locked(
                        "purge", entry=old, actor=actor, before=old.as_dict())
                return True
            if old.status == "deleted":
                return True
            now = self._now()
            conn.execute(
                "UPDATE entries SET status = 'deleted', updated_at = ? WHERE id = ?",
                (now, old.id),
            )
            new_row = conn.execute(
                "SELECT * FROM entries WHERE id = ?", (old.id,)
            ).fetchone()
            new = entry_from_row(new_row)
            self._fts_sync(new)
            if log_event:
                self._insert_event_locked(
                    "delete",
                    entry=new,
                    actor=actor,
                    before=old.as_dict(),
                    after=new.as_dict(),
                )
            return True

    def archive_entry(
        self,
        entry_id: str,
        archived: bool = True,
        *,
        actor: str = "system",
    ) -> Entry | None:
        if archived:
            return self.update_entry(
                entry_id, actor=actor, status="archived", archived_at=self._now())
        return self.update_entry(
            entry_id, actor=actor, status="active", archived_at=None)

    def record_hit(self, entry_id: str, *, when: str | None = None) -> bool:
        with self.transaction():
            cursor = self._connection().execute(
                "UPDATE entries SET hits = hits + 1, last_hit_at = ? WHERE id = ?",
                (when or self._now(), str(entry_id)),
            )
            return cursor.rowcount > 0

    def list_entries(
        self,
        character_id: str | None = None,
        *,
        status: str | Iterable[str] | None = None,
        visibility: str | None = None,
        layer: str | None = None,
        source_type: str | None = None,
        include_deleted: bool = False,
        limit: int | None = None,
    ) -> list[Entry]:
        with self._lock:
            clause, params = self._filter_clause(
                character_id=character_id,
                status=status,
                visibility=visibility,
                layer=layer,
                source_type=source_type,
                include_deleted=include_deleted,
            )
            sql = f"SELECT * FROM entries WHERE {clause} ORDER BY updated_at DESC, id ASC"
            if limit is not None:
                sql += " LIMIT ?"
                params.append(max(0, int(limit)))
            rows = self._connection().execute(sql, params).fetchall()
            return [entry_from_row(row) for row in rows]

    def count_entries(
        self,
        character_id: str | None = None,
        *,
        status: str | Iterable[str] | None = None,
        visibility: str | None = None,
        include_deleted: bool = False,
    ) -> int:
        with self._lock:
            clause, params = self._filter_clause(
                character_id=character_id,
                status=status,
                visibility=visibility,
                include_deleted=include_deleted,
            )
            row = self._connection().execute(
                f"SELECT COUNT(*) FROM entries WHERE {clause}", params
            ).fetchone()
            return int(row[0]) if row else 0

    # ------------------------------------------------------------ 检索
    def _fts_query_string(self, query: str) -> str:
        tokens = extract_keywords(query, limit=QUERY_KEYWORD_LIMIT)
        if not tokens:
            return ""
        parts = []
        for token in tokens:
            escaped = token.replace('"', '""')
            parts.append(f'"{escaped}"')
        return " OR ".join(parts)

    def search_fts(
        self,
        query: str,
        *,
        character_id: str | None = None,
        top_k: int = 10,
        status: str | Iterable[str] | None = "active",
        visibility: str | None = None,
    ) -> list[Entry]:
        if not self._fts_enabled:
            raise RuntimeError("FTS5 未启用")
        match = self._fts_query_string(query)
        if not match:
            return []
        limit = max(0, int(top_k))
        if limit == 0:
            return []
        with self._lock:
            clause, params = self._filter_clause(
                prefix="e.",
                character_id=character_id,
                status=status,
                visibility=visibility,
                include_deleted=False,
            )
            sql = (
                "SELECT e.* FROM entries_fts "
                "JOIN entries e ON e.id = entries_fts.entry_id "
                f"WHERE entries_fts MATCH ? AND {clause} "
                "ORDER BY bm25(entries_fts) ASC LIMIT ?"
            )
            rows = self._connection().execute(
                sql, [match, *params, limit]).fetchall()
            return [entry_from_row(row) for row in rows]

    def search_bm25(
        self,
        query: str,
        *,
        character_id: str | None = None,
        top_k: int = 10,
        status: str | Iterable[str] | None = "active",
        visibility: str | None = None,
    ) -> list[Entry]:
        """Python BM25 回退（FTS5 不可用时使用）。"""
        limit = max(0, int(top_k))
        if limit == 0:
            return []
        query_keywords = set(extract_keywords(query, limit=QUERY_KEYWORD_LIMIT))
        if not query_keywords:
            return []
        entries = self.list_entries(
            character_id,
            status=status if status is not None else "active",
            visibility=visibility,
            include_deleted=False,
        )
        if not entries:
            return []
        docs: list[tuple[Entry, set[str], int]] = []
        document_frequency: dict[str, int] = {}
        total_length = 0
        for entry in entries:
            tokens = keywords_for(entry)
            token_set = set(tokens)
            docs.append((entry, token_set, len(tokens)))
            total_length += len(tokens)
            for token in token_set:
                if token in query_keywords:
                    document_frequency[token] = document_frequency.get(token, 0) + 1
        total_docs = len(docs)
        avgdl = total_length / total_docs if total_length else 1.0
        idf = {
            token: math.log(
                1.0 + (total_docs - freq + 0.5) / (freq + 0.5))
            for token, freq in document_frequency.items()
        }
        scored: list[tuple[float, Entry]] = []
        for entry, token_set, length in docs:
            matched = [token for token in token_set if token in query_keywords]
            if not matched or not any(len(token) >= 2 for token in matched):
                continue
            weight = sum(idf.get(token, 0.0) for token in matched)
            if weight <= 0.0:
                continue
            denominator = 1.0 + BM25_K1 * (
                1.0 - BM25_B + BM25_B * length / max(avgdl, 1e-9))
            score = weight * (BM25_K1 + 1.0) / denominator
            if score > 0:
                scored.append((score, entry))
        scored.sort(
            key=lambda item: (
                -item[0],
                -parse_iso_ts(item[1].updated_at),
                item[1].id,
            )
        )
        return [entry for _score, entry in scored[:limit]]

    def search(
        self,
        query: str,
        *,
        character_id: str | None = None,
        top_k: int = 10,
        status: str | Iterable[str] | None = "active",
        visibility: str | None = None,
    ) -> list[Entry]:
        """检索入口：FTS5 可用走 FTS5，失败或不可用自动回退 BM25。"""
        if self._fts_enabled:
            try:
                return self.search_fts(
                    query,
                    character_id=character_id,
                    top_k=top_k,
                    status=status,
                    visibility=visibility,
                )
            except sqlite3.Error:
                pass
        return self.search_bm25(
            query,
            character_id=character_id,
            top_k=top_k,
            status=status,
            visibility=visibility,
        )

    # ------------------------------------------------------------ 审计事件
    def log_event(
        self,
        op: str,
        *,
        entry_id: str | None = None,
        character_id: str | None = None,
        actor: str = "system",
        source: str | None = None,
        trust: str | None = None,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
        meta: dict[str, Any] | None = None,
        ts: str | None = None,
    ) -> int:
        with self.transaction():
            return self._insert_event_locked(
                op,
                entry_id=entry_id,
                character_id=character_id,
                actor=actor,
                source=source,
                trust=trust,
                before=before,
                after=after,
                meta=meta,
                ts=ts,
            )

    def list_events(
        self,
        entry_id: str | None = None,
        *,
        op: str | None = None,
        limit: int | None = 200,
    ) -> list[MemoryEvent]:
        with self._lock:
            clauses: list[str] = []
            params: list[Any] = []
            if entry_id is not None:
                clauses.append("entry_id = ?")
                params.append(str(entry_id))
            if op is not None:
                clauses.append("op = ?")
                params.append(str(op))
            sql = "SELECT * FROM memory_events"
            if clauses:
                sql += " WHERE " + " AND ".join(clauses)
            sql += " ORDER BY id DESC"
            if limit is not None:
                sql += " LIMIT ?"
                params.append(max(0, int(limit)))
            rows = self._connection().execute(sql, params).fetchall()
            return [event_from_row(row) for row in rows]

    # ------------------------------------------------------------ legacy_keys
    def has_legacy_key(self, key: str) -> bool:
        with self._lock:
            row = self._connection().execute(
                "SELECT 1 FROM legacy_keys WHERE key = ?", (str(key),)
            ).fetchone()
            return row is not None

    def mark_legacy_key(self, key: str, *, kind: str = "", ref: str = "") -> bool:
        with self.transaction():
            cursor = self._connection().execute(
                "INSERT OR IGNORE INTO legacy_keys(key, kind, ref, migrated_at) "
                "VALUES(?, ?, ?, ?)",
                (str(key), str(kind or ""), str(ref or ""), self._now()),
            )
            return cursor.rowcount > 0

    def list_legacy_keys(self) -> list[str]:
        with self._lock:
            rows = self._connection().execute(
                "SELECT key FROM legacy_keys ORDER BY key"
            ).fetchall()
            return [str(row[0]) for row in rows]

    # ------------------------------------------------------------ proactive_events
    def add_proactive_event(
        self,
        ts: float,
        *,
        process: str = "",
        activity: str = "",
        legacy_key: str | None = None,
        meta: dict[str, Any] | None = None,
        created_at: str | None = None,
    ) -> int | None:
        with self.transaction():
            cursor = self._connection().execute(
                "INSERT OR IGNORE INTO proactive_events"
                "(ts, process, activity, created_at, legacy_key, meta) "
                "VALUES(?, ?, ?, ?, ?, ?)",
                (
                    float(ts or 0.0),
                    str(process or ""),
                    str(activity or ""),
                    created_at or self._now(),
                    legacy_key,
                    _dumps(meta if isinstance(meta, dict) else {}),
                ),
            )
            if cursor.rowcount <= 0:
                return None
            return int(cursor.lastrowid or 0)

    def list_proactive_events(self, *, limit: int | None = 100) -> list[ProactiveEvent]:
        with self._lock:
            sql = "SELECT * FROM proactive_events ORDER BY ts DESC, id DESC"
            params: list[Any] = []
            if limit is not None:
                sql += " LIMIT ?"
                params.append(max(0, int(limit)))
            rows = self._connection().execute(sql, params).fetchall()
            return [proactive_from_row(row) for row in rows]

    # ------------------------------------------------------------ embeddings
    def upsert_embedding(
        self,
        entry_id: str,
        model: str,
        dim: int,
        vec: bytes,
        *,
        updated_at: str | None = None,
    ) -> None:
        if not isinstance(vec, (bytes, bytearray, memoryview)):
            raise TypeError("vec 必须是 bytes（float32 BLOB）")
        with self.transaction():
            self._connection().execute(
                "INSERT INTO embeddings(entry_id, model, dim, vec, updated_at) "
                "VALUES(?, ?, ?, ?, ?) "
                "ON CONFLICT(entry_id) DO UPDATE SET "
                "model = excluded.model, dim = excluded.dim, "
                "vec = excluded.vec, updated_at = excluded.updated_at",
                (
                    str(entry_id),
                    str(model),
                    int(dim),
                    bytes(vec),
                    updated_at or self._now(),
                ),
            )

    def get_embedding(self, entry_id: str) -> EmbeddingRecord | None:
        with self._lock:
            row = self._connection().execute(
                "SELECT * FROM embeddings WHERE entry_id = ?", (str(entry_id),)
            ).fetchone()
            if row is None:
                return None
            return EmbeddingRecord(
                entry_id=str(row["entry_id"]),
                model=str(row["model"]),
                dim=int(row["dim"]),
                vec=bytes(row["vec"]),
                updated_at=str(row["updated_at"]),
            )

    def delete_embedding(self, entry_id: str) -> bool:
        with self.transaction():
            cursor = self._connection().execute(
                "DELETE FROM embeddings WHERE entry_id = ?", (str(entry_id),))
            return cursor.rowcount > 0

    def get_embeddings(
        self,
        entry_ids: Iterable[str],
        *,
        model: str = "",
    ) -> list[EmbeddingRecord]:
        """按 id 批量读取向量记录（供写入时复用已存向量做相似去重）。"""
        ids = [str(item) for item in entry_ids if str(item or "")]
        if not ids:
            return []
        with self._lock:
            records: list[EmbeddingRecord] = []
            chunk_size = 200
            for start in range(0, len(ids), chunk_size):
                chunk = ids[start:start + chunk_size]
                placeholders = ", ".join("?" for _ in chunk)
                sql = f"SELECT * FROM embeddings WHERE entry_id IN ({placeholders})"
                params: list[Any] = list(chunk)
                if model:
                    sql += " AND model = ?"
                    params.append(str(model))
                rows = self._connection().execute(sql, params).fetchall()
                for row in rows:
                    records.append(EmbeddingRecord(
                        entry_id=str(row["entry_id"]),
                        model=str(row["model"]),
                        dim=int(row["dim"]),
                        vec=bytes(row["vec"]),
                        updated_at=str(row["updated_at"]),
                    ))
            return records

    def list_embeddings(self, *, model: str = "") -> list[EmbeddingRecord]:
        """批量读取向量记录（可选按模型过滤；供检索一次查询替代逐条取）。"""
        with self._lock:
            if model:
                rows = self._connection().execute(
                    "SELECT * FROM embeddings WHERE model = ?", (str(model),)
                ).fetchall()
            else:
                rows = self._connection().execute(
                    "SELECT * FROM embeddings"
                ).fetchall()
            return [
                EmbeddingRecord(
                    entry_id=str(row["entry_id"]),
                    model=str(row["model"]),
                    dim=int(row["dim"]),
                    vec=bytes(row["vec"]),
                    updated_at=str(row["updated_at"]),
                )
                for row in rows
            ]

    # ------------------------------------------------------------ 维护
    def checkpoint(self, mode: str = "PASSIVE") -> tuple[int, ...] | None:
        upper = str(mode or "PASSIVE").upper()
        if upper not in _CHECKPOINT_MODES:
            raise ValueError(f"不支持的 checkpoint 模式: {mode}")
        with self._lock:
            if not self._fts_enabled:
                return None
            row = self._connection().execute(
                f"PRAGMA wal_checkpoint({upper})").fetchone()
            return tuple(row) if row is not None else None


__all__ = ["BM25_B", "BM25_K1", "MemoryStore"]
