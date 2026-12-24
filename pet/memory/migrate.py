# -*- coding: utf-8 -*-
"""旧 JSON 记忆幂等迁移。

来源：
1. ``<config_dir>/sessions[-<instance>]/<character_id>/memory.json`` → ``entries``；
2. ``<config_dir>/proactive_screen_memory.json`` → ``proactive_events``。

纪律：
- 每个文件在独立 ``BEGIN IMMEDIATE`` 事务中迁移，``legacy_keys`` 防重；
- 重复迁移/旧文件被复制回来重跑均零重复；
- 损坏 JSON 或迁移异常整文件回滚，旧文件原样保留、不改名；
- 成功提交后旧文件改名为 ``<name>.migrated`` 保留回滚；
- 旧条目缺 ``layer`` 映射 ``fact``，缺 ``source`` 映射 ``manual``。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import schema
from .models import (
    LAYERS,
    Entry,
    extract_keywords,
    iso_from_timestamp,
    normalize_keywords,
    utc_now_iso,
)
from .store import MemoryStore

log = logging.getLogger(__name__)

_LEGACY_SOURCE_MAP = {
    "manual": "manual",
    "auto": "chat",
    "chat": "chat",
    "voice": "voice",
    "file": "file",
    "danmaku": "danmaku",
    "screen": "screen",
    "proactive": "proactive",
}
_EXTERNAL_SOURCES = frozenset({"file", "danmaku", "screen", "proactive"})


@dataclass(frozen=True)
class LegacyFile:
    kind: str
    path: Path
    character_id: str = ""


@dataclass
class FileMigrationResult:
    kind: str
    path: Path
    character_id: str = ""
    ok: bool = False
    inserted: int = 0
    skipped: int = 0
    error: str | None = None
    renamed_to: Path | None = None


@dataclass
class MigrationReport:
    results: list[FileMigrationResult] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(result.ok for result in self.results)

    @property
    def inserted(self) -> int:
        return sum(result.inserted for result in self.results)

    @property
    def skipped(self) -> int:
        return sum(result.skipped for result in self.results)

    @property
    def errors(self) -> list[str]:
        return [result.error for result in self.results if result.error]

    @property
    def files(self) -> list[Path]:
        return [result.path for result in self.results]


def _matches_instance_dir_name(name: str, instance_id: str | None) -> bool:
    if instance_id is None:
        return name == "sessions" or name.startswith("sessions-")
    identity = str(instance_id or "").strip()
    if identity in ("", "slot-0"):
        return name in ("sessions", "sessions-slot-0")
    return name == f"sessions-{identity}"


def discover_legacy_files(
    config_dir: str | Path,
    *,
    instance_id: str | None = None,
) -> list[LegacyFile]:
    """按稳定顺序发现待迁移旧文件。

    ``instance_id=None`` 保持旧的「全部 sessions* 目录」发现口径；显式传实例 id
    时只扫描该实例自己的 sessions 目录（主实例兼容 sessions 与 sessions-slot-0），
    避免多实例首启动把其他实例的旧文件迁走并改名。
    """
    root = Path(config_dir)
    found: list[LegacyFile] = []
    if not root.is_dir():
        return found
    try:
        children = sorted(root.iterdir(), key=lambda item: item.name)
    except OSError:
        return found
    for child in children:
        try:
            if not child.is_dir():
                continue
        except OSError:
            continue
        name = child.name
        if not _matches_instance_dir_name(name, instance_id):
            continue
        try:
            char_dirs = sorted(child.iterdir(), key=lambda item: item.name)
        except OSError:
            continue
        for char_dir in char_dirs:
            try:
                if not char_dir.is_dir():
                    continue
                memory_file = char_dir / "memory.json"
                if memory_file.is_file():
                    found.append(LegacyFile("chat", memory_file, char_dir.name))
            except OSError:
                continue
    include_proactive = (
        instance_id is None
        or str(instance_id or "").strip() in ("", "slot-0")
    )
    proactive = root / "proactive_screen_memory.json"
    if include_proactive:
        try:
            if proactive.is_file():
                found.append(LegacyFile("proactive", proactive, ""))
        except OSError:
            pass
    return found


def _load_json(path: Path) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"读取失败: {exc}") from exc
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ValueError(f"JSON 解析失败: {exc}") from exc


def _now(clock: Callable[[], Any] | None) -> str:
    if clock is None:
        return utc_now_iso()
    value = clock()
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _coerce_iso(value: Any, fallback: str | None) -> str | None:
    if isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            datetime.fromisoformat(text)
        except ValueError:
            pass
        else:
            return text
    elif isinstance(value, (int, float)) and value > 0:
        try:
            return iso_from_timestamp(float(value))
        except (OverflowError, OSError, ValueError):
            pass
    return fallback


def _chat_legacy_key(character_id: str, raw: dict[str, Any], index: int) -> str:
    raw_id = str(raw.get("id", "") or "").strip()
    if raw_id:
        return f"chat:{character_id}:id:{raw_id}"
    text = str(raw.get("text", "") or "")
    created = str(raw.get("created_at", "") or "")
    digest = hashlib.sha1(f"{text}\x00{created}".encode("utf-8")).hexdigest()
    return f"chat:{character_id}:text:{digest}:{index}"


def _proactive_legacy_key(raw: dict[str, Any], index: int) -> str:
    payload = json.dumps(raw, ensure_ascii=False, sort_keys=True, default=str)
    digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()
    return f"proactive:{digest}:{index}"


def _map_legacy_entry(
    raw: dict[str, Any],
    character_id: str,
    now: str,
) -> Entry | None:
    """旧 memory.json 条目 → Entry；空正文返回 None。"""
    text = str(raw.get("text", "") or "").strip()
    if not text:
        return None
    layer = str(raw.get("layer", "") or "").strip().lower()
    if layer not in LAYERS:
        layer = "fact"
    legacy_source = str(raw.get("source", "") or "").strip().lower()
    if not legacy_source:
        legacy_source = "manual"
    source_type = _LEGACY_SOURCE_MAP.get(legacy_source, "chat")
    if source_type == "manual":
        trust = "user"
    elif source_type in _EXTERNAL_SOURCES:
        trust = "external"
    else:
        trust = "derived"
    if trust == "external" and layer == "user":
        layer = "fact"
    keywords = normalize_keywords(raw.get("keywords"))
    if not keywords:
        keywords = extract_keywords(text)
    created_at = _coerce_iso(raw.get("created_at"), now) or now
    updated_at = _coerce_iso(raw.get("updated_at"), created_at) or created_at
    last_hit_at = _coerce_iso(raw.get("last_hit_at"), None)
    try:
        hits = int(raw.get("hits", 1) or 0)
    except (TypeError, ValueError):
        hits = 1
    archived = bool(raw.get("archived"))
    raw_id = str(raw.get("id", "") or "").strip()
    meta: dict[str, Any] = {
        "migrated_from": "chat_memory",
        "legacy_source": legacy_source,
    }
    if raw_id:
        meta["legacy_id"] = raw_id
    if archived:
        meta["legacy_archived"] = True
    return Entry(
        id=raw_id or uuid.uuid4().hex,
        character_id=str(character_id or ""),
        layer=layer,
        text=text,
        context="",
        keywords=keywords,
        source_type=source_type,
        trust=trust,
        source_id="",
        source_name="memory.json",
        visibility="private",
        evidence="",
        importance=1.2 if source_type == "manual" else 1.0,
        status="archived" if archived else "active",
        valid_from=created_at,
        valid_to=None,
        event_time=None,
        superseded_by=None,
        created_at=created_at,
        updated_at=updated_at,
        last_hit_at=last_hit_at,
        hits=max(0, hits),
        archived_at=updated_at if archived else None,
        meta=meta,
    )


def _migrate_chat_file(
    store: MemoryStore,
    path: Path,
    character_id: str,
    now: str,
) -> tuple[int, int]:
    payload = _load_json(path)
    if not isinstance(payload, dict) or not isinstance(payload.get("entries"), list):
        raise ValueError("memory.json 结构无效：缺少 entries 列表")
    inserted = 0
    skipped = 0
    with store.transaction():
        for index, raw in enumerate(payload["entries"]):
            if not isinstance(raw, dict):
                continue
            legacy_key = _chat_legacy_key(character_id, raw, index)
            if store.has_legacy_key(legacy_key):
                skipped += 1
                continue
            entry = _map_legacy_entry(raw, character_id, now)
            if entry is None:
                store.mark_legacy_key(
                    legacy_key, kind="chat", ref=str(path))
                skipped += 1
                continue
            if store.get_entry(entry.id) is not None:
                entry.id = uuid.uuid4().hex
            store.add_entry(entry, actor="migration")
            store.mark_legacy_key(legacy_key, kind="chat", ref=str(path))
            inserted += 1
    return inserted, skipped


def _migrate_proactive_file(
    store: MemoryStore,
    path: Path,
    now: str,
) -> tuple[int, int]:
    payload = _load_json(path)
    if isinstance(payload, dict) and isinstance(payload.get("entries"), list):
        items = payload["entries"]
    elif isinstance(payload, list):
        items = payload
    else:
        raise ValueError("proactive_screen_memory.json 结构无效")
    inserted = 0
    skipped = 0
    with store.transaction():
        for index, raw in enumerate(items):
            if not isinstance(raw, dict):
                continue
            legacy_key = _proactive_legacy_key(raw, index)
            if store.has_legacy_key(legacy_key):
                skipped += 1
                continue
            try:
                ts_value = float(raw.get("ts", 0.0) or 0.0)
            except (TypeError, ValueError):
                ts_value = 0.0
            process = str(raw.get("process", "") or "").strip()
            activity = str(raw.get("activity", "") or "").strip()
            event_id = store.add_proactive_event(
                ts_value,
                process=process,
                activity=activity,
                legacy_key=legacy_key,
                meta={"migrated_from": "proactive_screen_memory"},
                created_at=now,
            )
            store.mark_legacy_key(
                legacy_key, kind="proactive", ref=str(path))
            if event_id is None:
                skipped += 1
            else:
                inserted += 1
    return inserted, skipped


def _rename_migrated(path: Path) -> Path:
    target = path.with_name(path.name + ".migrated")
    os.replace(path, target)
    return target


def _migrate_one(
    store: MemoryStore,
    item: LegacyFile,
    *,
    now: str,
    rename: bool,
) -> FileMigrationResult:
    result = FileMigrationResult(
        kind=item.kind, path=item.path, character_id=item.character_id)
    try:
        if item.kind == "chat":
            inserted, skipped = _migrate_chat_file(
                store, item.path, item.character_id, now)
        elif item.kind == "proactive":
            inserted, skipped = _migrate_proactive_file(
                store, item.path, now)
        else:
            raise ValueError(f"未知迁移类型: {item.kind}")
    except Exception as exc:  # noqa: BLE001 - 单文件失败不影响其它文件
        log.warning("记忆迁移失败（保留旧文件）: %s (%s)", item.path, exc)
        result.ok = False
        result.error = f"{type(exc).__name__}: {exc}"
        return result
    result.ok = True
    result.inserted = inserted
    result.skipped = skipped
    if rename:
        try:
            result.renamed_to = _rename_migrated(item.path)
        except OSError as exc:
            log.warning("记忆迁移旧文件改名失败: %s (%s)", item.path, exc)
            result.ok = False
            result.error = f"rename failed: {exc}"
    return result


def migrate(
    config_dir: str | Path,
    db_path: str | Path | None = None,
    *,
    store: MemoryStore | None = None,
    instance_id: str | None = None,
    rename: bool = True,
    clock: Callable[[], Any] | None = None,
    network_check: Callable[[str | Path], bool] | None = None,
    enable_fts: bool | None = None,
) -> MigrationReport:
    """把 config_dir 下旧 JSON 记忆幂等迁入 SQLite。

    ``instance_id=None``（缺省）扫描全部 sessions* 目录；显式传入实例 id 时只迁移
    该实例对应的旧文件，避免多实例互相抢迁/改名。
    """
    legacy_files = discover_legacy_files(
        config_dir,
        instance_id=instance_id,
    )
    owns_store = store is None
    active_store = store
    if active_store is None:
        target = (
            Path(db_path)
            if db_path is not None
            else schema.memory_db_path(config_dir, instance_id)
        )
        active_store = MemoryStore(
            target,
            network_check=network_check,
            enable_fts=enable_fts,
            clock=clock,
        )
    report = MigrationReport()
    try:
        now = _now(clock)
        for item in legacy_files:
            report.results.append(
                _migrate_one(active_store, item, now=now, rename=rename))
    finally:
        if owns_store:
            active_store.close()
    return report


migrate_legacy = migrate

__all__ = [
    "FileMigrationResult",
    "LegacyFile",
    "MigrationReport",
    "discover_legacy_files",
    "migrate",
    "migrate_legacy",
]
