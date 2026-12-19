# -*- coding: utf-8 -*-
"""记忆系统数据模型与纯函数工具（标准库 only）。

对外数据结构：
- ``Entry``：核心记忆条目，对应 ``entries`` 表一行；
- ``MemoryEvent``：审计事件，对应 ``memory_events``；
- ``EmbeddingRecord``：向量记录，对应 ``embeddings``；
- ``ProactiveEvent``：主动识屏元数据，对应 ``proactive_events``；
- ``extract_keywords``：CJK bigram + 拉丁/数字词，写入与查询共用同一口径。
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

LAYERS = ("user", "fact", "lesson", "topic")
DEFAULT_LAYER = "fact"
SOURCE_TYPES = ("manual", "chat", "voice", "file", "danmaku", "screen", "proactive")
TRUST_LEVELS = ("user", "derived", "external")
VISIBILITIES = ("private", "public")
STATUSES = ("active", "superseded", "archived", "deleted")

MAX_KEYWORDS = 48
QUERY_KEYWORD_LIMIT = 64

_TOKEN_RE = re.compile(
    r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*|[\u3400-\u4dbf\u4e00-\u9fff]+", re.UNICODE)

#: 高频虚词不单独成为关键词；只影响单字/整词，不影响含实义字的 bigram。
_STOPWORDS = frozenset(
    "的 了 是 在 我 你 他 她 它 们 这 那 就 也 都 和 与 吗 呢 啊 呀 吧 哦 嗯 不 有".split()
)

ENTRY_FIELDS = (
    "id",
    "character_id",
    "layer",
    "text",
    "context",
    "keywords",
    "source_type",
    "trust",
    "source_id",
    "source_name",
    "visibility",
    "evidence",
    "importance",
    "status",
    "valid_from",
    "valid_to",
    "event_time",
    "superseded_by",
    "created_at",
    "updated_at",
    "last_hit_at",
    "hits",
    "archived_at",
    "meta",
)


def utc_now_iso() -> str:
    """当前本地时区 ISO 时间戳（与旧记忆 JSON 的 ``datetime.now().astimezone()`` 一致）。"""
    return datetime.now().astimezone().isoformat()


def normalize_layer(value: Any) -> str:
    layer = str(value or "").strip().lower()
    return layer if layer in LAYERS else DEFAULT_LAYER


def normalize_source_type(value: Any) -> str:
    source = str(value or "").strip().lower()
    return source if source in SOURCE_TYPES else "chat"


def normalize_trust(value: Any) -> str:
    trust = str(value or "").strip().lower()
    return trust if trust in TRUST_LEVELS else "derived"


def normalize_visibility(value: Any) -> str:
    visibility = str(value or "").strip().lower()
    return visibility if visibility in VISIBILITIES else "private"


def normalize_status(value: Any) -> str:
    status = str(value or "").strip().lower()
    return status if status in STATUSES else "active"


def _is_cjk_token(token: str) -> bool:
    first = token[0]
    return "\u3400" <= first <= "\u4dbf" or "\u4e00" <= first <= "\u9fff"


def extract_keywords(text: Any, limit: int = MAX_KEYWORDS) -> list[str]:
    """CJK bigram + 拉丁/数字词，去重保序截断（与旧 memory_recall 同口径）。"""
    if limit <= 0:
        return []
    raw = str(text or "")
    keywords: list[str] = []
    seen: set[str] = set()
    scanned = 0

    def _add(token: str) -> bool:
        nonlocal scanned
        if scanned >= limit:
            return True
        scanned += 1
        if token and token not in seen and token not in _STOPWORDS:
            seen.add(token)
            keywords.append(token)
        return scanned >= limit

    for match in _TOKEN_RE.finditer(raw):
        token = match.group(0)
        if _is_cjk_token(token):
            if len(token) == 1:
                if _add(token):
                    break
                continue
            for index in range(len(token) - 1):
                if _add(token[index:index + 2]):
                    return keywords[:limit]
        elif "." in token:
            token = token.lower()
            if _add(token):
                return keywords[:limit]
            parts = token.split(".")
            for index in range(len(parts) - 1):
                if _add(f"{parts[index]}.{parts[index + 1]}"):
                    return keywords[:limit]
        else:
            token = token.lower()
            if len(token) >= 2 and _add(token):
                break
    return keywords[:limit]


def normalize_keywords(value: Any, *, limit: int = MAX_KEYWORDS) -> list[str]:
    """关键词输入（list 或 JSON 字符串）→ 去重、小写、≤limit 的列表。"""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = text.split()
        value = parsed
    if not isinstance(value, (list, tuple)):
        return []
    cleaned: list[str] = []
    for item in value:
        token = str(item or "").strip().lower()
        if token and token not in cleaned:
            cleaned.append(token)
        if len(cleaned) >= limit:
            break
    return cleaned


def keywords_for(entry: "Entry") -> list[str]:
    """条目检索关键词：持久化 keywords 与正文/上下文 bigram 的并集（保序）。"""
    tokens = list(entry.keywords)
    seen = set(tokens)
    source = f"{entry.text} {entry.context}".strip()
    for token in extract_keywords(source, limit=MAX_KEYWORDS * 2):
        if token not in seen:
            seen.add(token)
            tokens.append(token)
        if len(tokens) >= MAX_KEYWORDS * 2:
            break
    return tokens


def _json_dump(value: Any, default: str) -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return default


def _json_load(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(str(value))
    except (TypeError, ValueError):
        return default


@dataclass
class Entry:
    """核心记忆条目；字段与 ``entries`` 表一一对应。"""

    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    character_id: str = ""
    layer: str = DEFAULT_LAYER
    text: str = ""
    context: str = ""
    keywords: list[str] = field(default_factory=list)
    source_type: str = "manual"
    trust: str | None = None
    source_id: str = ""
    source_name: str = ""
    visibility: str = "private"
    evidence: str = ""
    importance: float = 1.0
    status: str = "active"
    valid_from: str | None = None
    valid_to: str | None = None
    event_time: str | None = None
    superseded_by: str | None = None
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    last_hit_at: str | None = None
    hits: int = 0
    archived_at: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.id = str(self.id or "").strip() or uuid.uuid4().hex
        self.character_id = str(self.character_id or "")
        self.layer = normalize_layer(self.layer)
        self.text = str(self.text or "")
        self.context = str(self.context or "")
        self.keywords = normalize_keywords(self.keywords)
        self.source_type = normalize_source_type(self.source_type)
        if not self.trust:
            if self.source_type == "manual":
                self.trust = "user"
            elif self.source_type in ("file", "danmaku", "screen", "proactive"):
                self.trust = "external"
            else:
                self.trust = "derived"
        else:
            self.trust = normalize_trust(self.trust)
        self.source_id = str(self.source_id or "")
        self.source_name = str(self.source_name or "")
        self.visibility = normalize_visibility(self.visibility)
        self.evidence = str(self.evidence or "")
        try:
            self.importance = float(self.importance)
        except (TypeError, ValueError):
            self.importance = 1.0
        self.status = normalize_status(self.status)
        try:
            self.hits = int(self.hits or 0)
        except (TypeError, ValueError):
            self.hits = 0
        if not isinstance(self.meta, dict):
            self.meta = _json_load(self.meta, {})
        if not self.created_at:
            self.created_at = utc_now_iso()
        if not self.updated_at:
            self.updated_at = self.created_at

    def as_dict(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in ENTRY_FIELDS}

    def to_db(self) -> dict[str, Any]:
        """SQLite 可绑定值（keywords/meta 转 JSON 文本）。"""
        row = self.as_dict()
        row["keywords"] = _json_dump(self.keywords, "[]")
        row["meta"] = _json_dump(self.meta, "{}")
        return row


def entry_from_row(row: Any) -> Entry:
    """sqlite3.Row / mapping → Entry。"""
    data = dict(row)
    keywords = _json_load(data.get("keywords"), [])
    meta = _json_load(data.get("meta"), {})
    return Entry(
        id=data.get("id", ""),
        character_id=data.get("character_id", ""),
        layer=data.get("layer", DEFAULT_LAYER),
        text=data.get("text", ""),
        context=data.get("context", ""),
        keywords=keywords if isinstance(keywords, list) else [],
        source_type=data.get("source_type", "manual"),
        trust=data.get("trust", "user"),
        source_id=data.get("source_id", ""),
        source_name=data.get("source_name", ""),
        visibility=data.get("visibility", "private"),
        evidence=data.get("evidence", ""),
        importance=data.get("importance", 1.0),
        status=data.get("status", "active"),
        valid_from=data.get("valid_from"),
        valid_to=data.get("valid_to"),
        event_time=data.get("event_time"),
        superseded_by=data.get("superseded_by"),
        created_at=data.get("created_at") or utc_now_iso(),
        updated_at=data.get("updated_at") or data.get("created_at") or utc_now_iso(),
        last_hit_at=data.get("last_hit_at"),
        hits=data.get("hits", 0),
        archived_at=data.get("archived_at"),
        meta=meta if isinstance(meta, dict) else {},
    )


def entry_from_mapping(value: Entry | dict[str, Any]) -> Entry:
    """Entry 或 dict → Entry（未知键忽略）。"""
    if isinstance(value, Entry):
        return value
    if not isinstance(value, dict):
        raise TypeError("entry 必须是 Entry 或 dict")
    filtered = {key: value[key] for key in ENTRY_FIELDS if key in value}
    return Entry(**filtered)


@dataclass
class MemoryEvent:
    """审计事件；before/after 为操作前后的条目快照（dict 或 None）。"""

    id: int
    ts: str
    op: str
    entry_id: str | None = None
    character_id: str | None = None
    actor: str = "system"
    source: str | None = None
    trust: str | None = None
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    meta: dict[str, Any] = field(default_factory=dict)


def event_from_row(row: Any) -> MemoryEvent:
    data = dict(row)
    before = _json_load(data.get("before"), None)
    after = _json_load(data.get("after"), None)
    meta = _json_load(data.get("meta"), {})
    return MemoryEvent(
        id=int(data.get("id") or 0),
        ts=str(data.get("ts") or ""),
        op=str(data.get("op") or ""),
        entry_id=data.get("entry_id"),
        character_id=data.get("character_id"),
        actor=str(data.get("actor") or "system"),
        source=data.get("source"),
        trust=data.get("trust"),
        before=before if isinstance(before, dict) else None,
        after=after if isinstance(after, dict) else None,
        meta=meta if isinstance(meta, dict) else {},
    )


@dataclass(frozen=True)
class EmbeddingRecord:
    entry_id: str
    model: str
    dim: int
    vec: bytes
    updated_at: str


@dataclass(frozen=True)
class ProactiveEvent:
    id: int
    ts: float
    process: str
    activity: str
    created_at: str
    legacy_key: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


def proactive_from_row(row: Any) -> ProactiveEvent:
    data = dict(row)
    meta = _json_load(data.get("meta"), {})
    return ProactiveEvent(
        id=int(data.get("id") or 0),
        ts=float(data.get("ts") or 0.0),
        process=str(data.get("process") or ""),
        activity=str(data.get("activity") or ""),
        created_at=str(data.get("created_at") or ""),
        legacy_key=data.get("legacy_key"),
        meta=meta if isinstance(meta, dict) else {},
    )


def parse_iso_ts(value: Any) -> float:
    """ISO 字符串/数字 → 秒级时间戳；失败返回 0。"""
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return 0.0


def iso_from_timestamp(value: float) -> str:
    return datetime.fromtimestamp(value, tz=timezone.utc).astimezone().isoformat()


__all__ = [
    "DEFAULT_LAYER",
    "ENTRY_FIELDS",
    "EmbeddingRecord",
    "Entry",
    "LAYERS",
    "MAX_KEYWORDS",
    "MemoryEvent",
    "ProactiveEvent",
    "QUERY_KEYWORD_LIMIT",
    "SOURCE_TYPES",
    "STATUSES",
    "TRUST_LEVELS",
    "VISIBILITIES",
    "entry_from_mapping",
    "entry_from_row",
    "event_from_row",
    "extract_keywords",
    "iso_from_timestamp",
    "keywords_for",
    "normalize_keywords",
    "normalize_layer",
    "normalize_source_type",
    "normalize_status",
    "normalize_trust",
    "normalize_visibility",
    "parse_iso_ts",
    "proactive_from_row",
    "utc_now_iso",
]
