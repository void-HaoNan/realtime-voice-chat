# -*- coding: utf-8 -*-
"""记忆系统 P1 的纯文本工具层：关键词、衰减/重要性、时间感知与渲染。

纯标准库、零 Qt、零第三方依赖；不 import ``pet.chat``。
- 关键词：CJK bigram + 拉丁/数字 token（版本号整串 + 相邻段 bigram）；
- 衰减：14 天半衰期（``0.5 ** (age_days / 14)``）；
- importance：显式数值优先，否则 manual=1.2 / 其他=1.0，lesson 层恒 ×1.3；
- 时间感知：含「以前/上次/什么时候/原来」等词的查询纳入 superseded 条目，
  按 ``valid_from/valid_to`` 渲染旧值→新值；超过 7 天的事实带日期；
- 状态/可见性口径：``status`` 缺省 active，``visibility`` 缺省 private（安全默认）。
"""

from __future__ import annotations

import hashlib
import math
import re
from datetime import datetime
from typing import Any

LAYERS = ("user", "fact", "lesson", "topic")
DEFAULT_LAYER = "fact"
LAYER_LABELS = {
    "user": "用户偏好",
    "fact": "事实",
    "lesson": "教训",
    "topic": "话题",
}

HALF_LIFE_DAYS = 14.0
TOPIC_ARCHIVE_DAYS = 14.0
STALE_FACT_DAYS = 7.0
USER_CHAR_LIMIT = 600
RECALL_CHAR_LIMIT = 600
RECALL_TOP_K = 3
MAX_KEYWORDS = 48

#: BM25 长度归一常数（Robertson & Zaragoza 2009 / Lucene 默认同值）。
BM25_K1 = 1.2
BM25_B = 0.6
#: 相对门槛：只保留本轮最高分 25% 以上的条目，避免绝对 idf 门槛随 df/N 漂移。
RELATIVE_MIN_RATIO = 0.25

_QUERY_KEYWORD_LIMIT = 64
_SECONDS_PER_DAY = 86400.0
_TOKEN_RE = re.compile(
    r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*|[\u3400-\u4dbf\u4e00-\u9fff]+", re.UNICODE)
_STOPWORDS = frozenset(
    "的 了 是 在 我 你 他 她 它 们 这 那 就 也 都 和 与 吗 呢 啊 呀 吧 哦 嗯 不 有".split()
)

#: 时间感知查询词：命中任一即纳入 superseded 并渲染旧值→新值。
TIME_QUERY_WORDS = (
    "以前", "之前", "上次", "原来", "原本", "原先", "曾经", "什么时候", "何时",
    "当时", "过去", "历史", "改过", "改成", "变成", "变了", "变化", "旧值",
    "先前", "早先",
)

EXTERNAL_TRUST = "external"
_EXTERNAL_SOURCE_TYPES = frozenset(("file", "danmaku", "screen", "web", "external"))


def normalize_layer(value: Any) -> str:
    """任意值 → 合法层名；缺省/未知一律 ``fact``。"""
    layer = str(value or "").strip().lower()
    return layer if layer in LAYERS else DEFAULT_LAYER


def layer_of(entry: dict[str, Any]) -> str:
    """条目层名（缺省 fact）。"""
    return normalize_layer(entry.get("layer"))


def _is_cjk_token(token: str) -> bool:
    first = token[0]
    return "\u3400" <= first <= "\u4dbf" or "\u4e00" <= first <= "\u9fff"


def extract_keywords(text: Any, limit: int = MAX_KEYWORDS) -> list[str]:
    """从文本提取关键词：CJK bigram + 拉丁/数字词，去重、保序、截到 ``limit``。

    - 单字 CJK 在虚词表里的跳过；双字 bigram 不拆；
    - ASCII/数字词长度 ≥2 才入关键词；点分版本号整串保留并产出相邻段 bigram
      （``4.4.0`` → ``4.4.0`` / ``4.4`` / ``4.0``，不产出裸 ``4`` / ``0``）；
    - 同一套函数用于写入与查询，避免两边口径漂移。
    """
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


def clean_keyword_list(value: Any, limit: int = MAX_KEYWORDS) -> list[str]:
    """条目里的 keywords → 去重、小写、≤limit 的字符串列表。"""
    if not isinstance(value, list):
        return []
    cleaned: list[str] = []
    for item in value:
        token = str(item or "").strip().lower()
        if token and token not in cleaned:
            cleaned.append(token)
            if len(cleaned) >= limit:
                break
    return cleaned


def entry_keywords(entry: dict[str, Any]) -> list[str]:
    """条目关键词：持久化 ``keywords`` 与正文/上下文 bigram 的并集（保序）。

    只看持久化 keywords 会漏掉 LLM 没列出的中文词，导致 FTS/BM25 漏召回；
    与 ``models.keywords_for`` 同口径（上限 96）。
    """
    limit = MAX_KEYWORDS * 2
    cleaned = clean_keyword_list(entry.get("keywords"), limit=limit)
    tokens = list(cleaned)
    seen = set(tokens)
    text = str(entry.get("text") or "")
    context = str(entry.get("context") or "")
    source = f"{text} {context}".strip() if context else text
    for token in extract_keywords(source, limit=limit):
        if len(tokens) >= limit:
            break
        if token not in seen:
            seen.add(token)
            tokens.append(token)
    return tokens


def entry_key(entry: dict[str, Any]) -> str:
    """条目去重键：优先持久化 ``id``；缺 id 时用正文 sha1（仅进程内使用）。"""
    entry_id = str(entry.get("id", "") or "").strip()
    if entry_id:
        return entry_id
    text = str(entry.get("text", ""))
    return "text:" + hashlib.sha1(text.encode("utf-8")).hexdigest()


def parse_timestamp(value: Any) -> float:
    """ISO 字符串 / epoch 数值 → Unix 时间戳；缺失或非法返回 0.0。"""
    if value is None or value == "" or isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0
    text = str(value).strip()
    if not text:
        return 0.0
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return 0.0


def _first_time(entry: dict[str, Any], keys: tuple[str, ...]) -> float:
    for key in keys:
        stamp = parse_timestamp(entry.get(key))
        if stamp > 0:
            return stamp
    return 0.0


def entry_time(entry: dict[str, Any], *keys: str) -> float:
    """按给定字段顺序取首个可解析时间戳；全缺失返回 0.0。"""
    return _first_time(entry, tuple(keys))


def now_of(now: datetime | None = None) -> datetime:
    """统一时区：naive 按本地时区补齐，缺省取当前本地时间。"""
    moment = now or datetime.now().astimezone()
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment


def format_date(value: Any, *, tz: datetime | None = None) -> str:
    """时间戳/ISO → ``YYYY-MM-DD``；非法返回空串。"""
    stamp = parse_timestamp(value)
    if stamp <= 0:
        return ""
    base = tz or now_of()
    try:
        return datetime.fromtimestamp(stamp, base.tzinfo).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return ""


def decay(entry: dict[str, Any], now: datetime | None = None) -> float:
    """艾宾浩斯衰减：``0.5 ** (age_days / 14)``；未来按 0 天，缺时间戳按中性 1.0。"""
    stamp = _first_time(entry, ("updated_at", "created_at", "event_time", "valid_from"))
    if stamp <= 0:
        return 1.0
    age_days = max(0.0, (now_of(now).timestamp() - stamp) / _SECONDS_PER_DAY)
    return 0.5 ** (age_days / HALF_LIFE_DAYS)


def importance(entry: dict[str, Any]) -> float:
    """importance：显式数值优先；否则 manual=1.2 / 其他=1.0；lesson 层恒 ×1.3。"""
    raw = entry.get("importance")
    weight: float | None = None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        value = float(raw)
        if math.isfinite(value) and value > 0:
            weight = value
    if weight is None:
        source = str(entry.get("source_type") or entry.get("source") or "").strip().lower()
        weight = 1.2 if source == "manual" else 1.0
    if layer_of(entry) == "lesson":
        weight *= 1.3
    return weight


def entry_status(entry: dict[str, Any]) -> str:
    """条目状态：active / superseded / archived / deleted（缺省 active）。"""
    raw = str(entry.get("status") or "").strip().lower()
    if raw in ("deleted", "superseded"):
        return raw
    if raw == "archived" or bool(entry.get("archived")):
        return "archived"
    return "active"


def is_superseded(entry: dict[str, Any]) -> bool:
    return entry_status(entry) == "superseded"


def _topic_last_activity(entry: dict[str, Any]) -> float:
    return max(
        parse_timestamp(entry.get("last_hit_at")),
        parse_timestamp(entry.get("updated_at")),
        parse_timestamp(entry.get("created_at")),
    )


def is_archived(entry: dict[str, Any], now: datetime | None = None) -> bool:
    """归档判定：显式 archived 状态，或 topic 连续 14 天未命中。"""
    status = entry_status(entry)
    if status == "archived":
        return True
    if layer_of(entry) != "topic":
        return False
    last = _topic_last_activity(entry)
    if last <= 0:
        return False
    return (now_of(now).timestamp() - last) / _SECONDS_PER_DAY >= TOPIC_ARCHIVE_DAYS


def is_expired(entry: dict[str, Any], now: datetime | None = None) -> bool:
    """active 条目是否已过期（``valid_to`` 已过）。"""
    valid_to = parse_timestamp(entry.get("valid_to"))
    if valid_to <= 0:
        return False
    return valid_to <= now_of(now).timestamp()


def trust_of(entry: dict[str, Any]) -> str:
    """信任等级：显式 ``trust`` 优先；否则按来源推断（外部来源默认 external）。"""
    raw = str(entry.get("trust") or "").strip().lower()
    if raw in ("user", "derived", "external"):
        return raw
    source = str(entry.get("source_type") or entry.get("source") or "").strip().lower()
    if source in _EXTERNAL_SOURCE_TYPES:
        return EXTERNAL_TRUST
    return "derived"


def is_external(entry: dict[str, Any]) -> bool:
    return trust_of(entry) == EXTERNAL_TRUST


def is_private(entry: dict[str, Any]) -> bool:
    """私有判定：visibility 缺省 private；``private`` 标记（含 meta）也视为私有。"""
    visibility = str(entry.get("visibility") or "private").strip().lower()
    if visibility != "public":
        return True
    if bool(entry.get("private")):
        return True
    meta = entry.get("meta")
    if isinstance(meta, dict) and bool(meta.get("private")):
        return True
    return False


def detect_time_query(query: Any) -> bool:
    """查询是否带时间感知词（以前/上次/什么时候/原来…）。"""
    text = str(query or "")
    if not text:
        return False
    return any(word in text for word in TIME_QUERY_WORDS)


def archive_stale_topics(entries: list[dict[str, Any]], now: datetime | None = None) -> bool:
    """把连续 14 天未命中的 topic 标成 ``archived``；返回是否有改动（纯内存）。"""
    moment = now_of(now)
    changed = False
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if layer_of(entry) != "topic" or entry_status(entry) != "active":
            continue
        last = _topic_last_activity(entry)
        if last <= 0:
            continue
        if (moment.timestamp() - last) / _SECONDS_PER_DAY >= TOPIC_ARCHIVE_DAYS:
            entry["archived"] = True
            changed = True
    return changed


_SOURCE_TAGS = {
    "voice": "语音",
    "danmaku": "弹幕",
    "live_danmaku": "弹幕",
    "file": "文件",
    "screen": "屏幕",
    "proactive": "主动",
    "chat": "自动",
    "auto": "自动",
    "extract": "自动",
    "web": "网页",
}


def _speaker_of(entry: dict[str, Any]) -> str:
    meta = entry.get("meta")
    if isinstance(meta, dict):
        for key in ("speaker", "who", "user", "nickname", "nick"):
            value = str(meta.get(key) or "").strip()
            if value:
                return value[:32]
    for key in ("speaker", "who"):
        value = str(entry.get(key) or "").strip()
        if value:
            return value[:32]
    return ""


def _entry_meta_suffix(entry: dict[str, Any], moment: datetime, stamp: float) -> str:
    """紧凑元信息：日期/来源/弹幕说话人，附加在正文后括号内。"""
    parts: list[str] = []
    if stamp > 0:
        age_days = (moment.timestamp() - stamp) / _SECONDS_PER_DAY
        if age_days >= 1.0:
            if age_days > STALE_FACT_DAYS:
                date_text = format_date(stamp, tz=moment)
            else:
                try:
                    date_text = datetime.fromtimestamp(
                        stamp, moment.tzinfo).strftime("%m-%d")
                except (OverflowError, OSError, ValueError):
                    date_text = ""
            if date_text:
                parts.append(date_text)
    source = str(
        entry.get("source_type") or entry.get("source") or "").strip().lower()
    tag = _SOURCE_TAGS.get(source)
    if tag:
        parts.append(tag)
    speaker = _speaker_of(entry)
    if speaker:
        parts.append(f"说话人：{speaker}")
    return "·".join(parts)


def render_entry_text(
    entry: dict[str, Any],
    *,
    now: datetime | None = None,
    entries_by_id: dict[str, dict[str, Any]] | None = None,
    temporal: bool = False,
) -> str:
    """渲染单条记忆正文（供注入段使用）。

    - superseded：按 valid_from/valid_to 渲染「旧值：…（起 至 止）→ 新值：…」；
    - active：正文后附紧凑元信息（超过 7 天带 ``YYYY-MM-DD``，1-7 天带
      ``MM-DD``；非手动来源带来源标签；弹幕带 ``说话人：…``），仅当日手动记忆
      保持纯正文。
    """
    text = str(entry.get("text", "")).strip()
    if not text:
        return ""
    moment = now_of(now)
    if entry_status(entry) == "superseded":
        start = format_date(entry.get("valid_from"), tz=moment)
        end = format_date(
            entry.get("valid_to") or entry.get("updated_at") or entry.get("archived_at"),
            tz=moment,
        )
        span = f"{start or '?'} 至 {end or '?'}"
        old_part = f"旧值：{text}（{span}）"
        target = str(entry.get("superseded_by") or "").strip()
        new_text = ""
        if target and entries_by_id:
            newer = entries_by_id.get(target)
            if isinstance(newer, dict):
                new_text = str(newer.get("text", "")).strip()
        if new_text:
            return f"{old_part} → 新值：{new_text}"
        return f"{old_part}（已更新）"
    stamp = _first_time(
        entry, ("event_time", "valid_from", "created_at", "updated_at"))
    suffix = _entry_meta_suffix(entry, moment, stamp)
    if suffix:
        return f"{text}（{suffix}）"
    return text
