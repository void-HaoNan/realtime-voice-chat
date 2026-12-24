# -*- coding: utf-8 -*-
"""记忆库 SQLite 单文件 schema 与连接配置。

- 单文件 ``<config_dir>/memory[-<instance>].db``；
- 本地盘启用 WAL，网络盘回退 DELETE（``is_network_path`` / ``journal_mode_for`` 可注入测试）；
- ``PRAGMA user_version = 1`` 版本化，建表全部 ``IF NOT EXISTS``，重复打开幂等；
- FTS5 不可用时回退 Python BM25，并在 ``memory_meta`` 写入 ``fts_mode=bm25`` 标记。
"""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path
from typing import Callable

SCHEMA_VERSION = 1
BUSY_TIMEOUT_MS = 3000
FTS_MODE_FTS5 = "fts5"
FTS_MODE_BM25 = "bm25"
DRIVE_REMOTE = 4

_TABLES_SQL = (
    """
    CREATE TABLE IF NOT EXISTS entries (
        id TEXT PRIMARY KEY,
        character_id TEXT NOT NULL DEFAULT '',
        layer TEXT NOT NULL DEFAULT 'fact'
            CHECK (layer IN ('user', 'fact', 'lesson', 'topic')),
        text TEXT NOT NULL,
        context TEXT NOT NULL DEFAULT '',
        keywords TEXT NOT NULL DEFAULT '[]',
        source_type TEXT NOT NULL DEFAULT 'manual'
            CHECK (source_type IN ('manual', 'chat', 'voice', 'file', 'danmaku', 'screen', 'proactive')),
        trust TEXT NOT NULL DEFAULT 'user'
            CHECK (trust IN ('user', 'derived', 'external')),
        source_id TEXT NOT NULL DEFAULT '',
        source_name TEXT NOT NULL DEFAULT '',
        visibility TEXT NOT NULL DEFAULT 'private'
            CHECK (visibility IN ('private', 'public')),
        evidence TEXT NOT NULL DEFAULT '',
        importance REAL NOT NULL DEFAULT 1.0,
        status TEXT NOT NULL DEFAULT 'active'
            CHECK (status IN ('active', 'superseded', 'archived', 'deleted')),
        valid_from TEXT,
        valid_to TEXT,
        event_time TEXT,
        superseded_by TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        last_hit_at TEXT,
        hits INTEGER NOT NULL DEFAULT 0,
        archived_at TEXT,
        meta TEXT NOT NULL DEFAULT '{}',
        CHECK (NOT (trust = 'external' AND layer = 'user'))
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_entries_character_status
        ON entries(character_id, status)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_entries_layer
        ON entries(character_id, layer)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_entries_visibility
        ON entries(character_id, visibility)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_entries_source
        ON entries(source_type, source_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS embeddings (
        entry_id TEXT PRIMARY KEY REFERENCES entries(id) ON DELETE CASCADE,
        model TEXT NOT NULL,
        dim INTEGER NOT NULL,
        vec BLOB NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS memory_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        op TEXT NOT NULL,
        entry_id TEXT,
        character_id TEXT,
        actor TEXT NOT NULL DEFAULT 'system',
        source TEXT,
        trust TEXT,
        before TEXT,
        after TEXT,
        meta TEXT
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_events_entry
        ON memory_events(entry_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_memory_events_ts
        ON memory_events(ts)
    """,
    """
    CREATE TABLE IF NOT EXISTS legacy_keys (
        key TEXT PRIMARY KEY,
        kind TEXT NOT NULL DEFAULT '',
        ref TEXT NOT NULL DEFAULT '',
        migrated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS proactive_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts REAL NOT NULL,
        process TEXT NOT NULL DEFAULT '',
        activity TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        legacy_key TEXT UNIQUE,
        meta TEXT NOT NULL DEFAULT '{}'
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS memory_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
)

_FTS_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
    entry_id UNINDEXED,
    text,
    context,
    keywords
)
"""


def memory_db_path(config_dir: str | Path, instance_id: str = "") -> Path:
    """记忆库路径：``<config_dir>/memory[-<instance>].db``（slot-0 无后缀）。"""
    identity = str(instance_id or "").strip()
    suffix = f"-{identity}" if identity and identity != "slot-0" else ""
    return Path(config_dir) / f"memory{suffix}.db"


def is_network_path(path: str | Path) -> bool:
    """判断路径是否位于网络盘（Windows UNC 或映射的网络驱动器）。"""
    if sys.platform != "win32":
        return False
    raw = str(path)
    if raw.startswith("\\\\") or raw.startswith("//"):
        return True
    try:
        drive = os.path.splitdrive(os.path.abspath(raw))[0]
    except (OSError, ValueError):
        return False
    if not drive:
        return False
    try:
        import ctypes

        return int(ctypes.windll.kernel32.GetDriveTypeW(drive + "\\")) == DRIVE_REMOTE
    except Exception:  # noqa: BLE001 - 探测失败按本地盘处理
        return False


def journal_mode_for(
    path: str | Path,
    *,
    network_check: Callable[[str | Path], bool] | None = None,
) -> str:
    """网络盘回退 DELETE，其余使用 WAL；``network_check`` 供测试注入。"""
    checker = network_check or is_network_path
    try:
        remote = bool(checker(path))
    except Exception:  # noqa: BLE001 - 探测异常按本地盘处理
        remote = False
    return "DELETE" if remote else "WAL"


def connect_db(
    path: str | Path,
    *,
    network_check: Callable[[str | Path], bool] | None = None,
    timeout: float = 3.0,
) -> sqlite3.Connection:
    """打开连接并设置 WAL/DELETE、busy_timeout、外键。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(target),
        timeout=timeout,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys = ON")
    mode = journal_mode_for(target, network_check=network_check)
    actual = ""
    try:
        row = conn.execute(f"PRAGMA journal_mode = {mode}").fetchone()
        actual = str(row[0]).lower() if row else ""
    except sqlite3.OperationalError:
        actual = ""
    if mode == "WAL" and actual != "wal":
        # WAL 设置失败（如只读/特殊文件系统）回退 DELETE，保证仍可写。
        try:
            conn.execute("PRAGMA journal_mode = DELETE")
        except sqlite3.OperationalError:
            pass
    try:
        conn.execute("PRAGMA synchronous = NORMAL")
    except sqlite3.OperationalError:
        pass
    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row else 0


def table_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
    ).fetchall()
    return {str(row[0]) for row in rows}


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    try:
        row = conn.execute(
            "SELECT value FROM memory_meta WHERE key = ?", (str(key),)
        ).fetchone()
    except sqlite3.OperationalError:
        return default
    return str(row[0]) if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO memory_meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (str(key), str(value)),
    )


def _ensure_fts(conn: sqlite3.Connection, *, enable_fts: bool | None) -> bool:
    """创建/检测 FTS5；返回是否可用。"""
    existing = table_names(conn)
    if enable_fts is False:
        set_meta(conn, "fts_mode", FTS_MODE_BM25)
        return False
    if enable_fts is None:
        mode = get_meta(conn, "fts_mode")
        if mode == FTS_MODE_BM25:
            return False
        if mode == FTS_MODE_FTS5 and "entries_fts" in existing:
            return True
    if "entries_fts" in existing and enable_fts is None:
        set_meta(conn, "fts_mode", FTS_MODE_FTS5)
        return True
    try:
        conn.execute(_FTS_SQL)
    except sqlite3.OperationalError:
        set_meta(conn, "fts_mode", FTS_MODE_BM25)
        return False
    set_meta(conn, "fts_mode", FTS_MODE_FTS5)
    return True


def init_schema(
    conn: sqlite3.Connection,
    *,
    enable_fts: bool | None = None,
) -> bool:
    """版本化幂等建表；返回 FTS5 是否启用。

    ``enable_fts=None`` 自动探测并沿用既有 ``memory_meta.fts_mode`` 标记；
    ``enable_fts=False`` 强制 Python BM25 回退（测试/无 FTS5 构建）。
    """
    version = schema_version(conn)
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"记忆库 schema 版本过新: {version} > {SCHEMA_VERSION}")
    fast_path = _fast_path_fts(conn, version=version, enable_fts=enable_fts)
    if fast_path is not None:
        return fast_path
    conn.execute("BEGIN IMMEDIATE")
    try:
        for statement in _TABLES_SQL:
            conn.execute(statement)
        fts_enabled = _ensure_fts(conn, enable_fts=enable_fts)
        if version < SCHEMA_VERSION:
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.execute("COMMIT")
    except BaseException:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    return fts_enabled


_REQUIRED_TABLES = frozenset({
    "entries", "embeddings", "memory_events", "legacy_keys",
    "proactive_events", "memory_meta",
})


def _fast_path_fts(
    conn: sqlite3.Connection,
    *,
    version: int,
    enable_fts: bool | None,
) -> bool | None:
    """已是最新 schema 且表齐全时跳过建表写事务，仅返回 FTS 可用状态。"""
    if version != SCHEMA_VERSION:
        return None
    existing = table_names(conn)
    if not _REQUIRED_TABLES <= existing:
        return None
    mode = get_meta(conn, "fts_mode")
    has_fts = "entries_fts" in existing
    if enable_fts is False:
        if mode == FTS_MODE_BM25:
            return False
        return None
    if enable_fts is True:
        if has_fts and mode != FTS_MODE_BM25:
            return True
        return None
    if mode == FTS_MODE_BM25:
        return False
    if mode == FTS_MODE_FTS5 and has_fts:
        return True
    return None


__all__ = [
    "BUSY_TIMEOUT_MS",
    "FTS_MODE_BM25",
    "FTS_MODE_FTS5",
    "SCHEMA_VERSION",
    "connect_db",
    "get_meta",
    "init_schema",
    "is_network_path",
    "journal_mode_for",
    "memory_db_path",
    "schema_version",
    "set_meta",
    "table_names",
]
