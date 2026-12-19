# -*- coding: utf-8 -*-
"""记忆写入策略与信任隔离（P1-M3，纯函数层）。

对齐 ``docs/OPTIMIZATION-PLAN-2026-12-19.md`` §3.2「写入管线 / 信任 / 触达」：

- 操作：``ADD / UPDATE / SUPERSEDE / FORGET / NOOP``；冲突更新旧条
  ``status=superseded, valid_to=now, superseded_by=new.id``；只有用户明确要求
  删除才 ``status=deleted``；
- 信任：``user``（手动/用户明确陈述）、``derived``（从用户内容抽取）、
  ``external``（弹幕/文件/屏幕/网页）。外部内容永不写 ``user`` 层、永不覆盖
  用户事实/改人设/触发工具；``manual`` 永远压过自动来源，自动来源不得降级或
  覆盖 ``manual`` 的 ``user`` 层；
- 去重：同层同文本精确去重；传入 ``similarity`` 回调时，同层向量相似
  ≥0.92 视为重复；
- TTL：弹幕聚合 ``public`` 7 天、文件卡 ``private`` 90 天、屏幕摘要 1 天；
- 外部文本净化：NFKC + 去零宽/控制字符 + 折叠空白 + 截断；prompt 注入隔离
  检查与 ``<external_memory>`` 包裹。

本模块只做内存计算（接受/返回普通 dict），不碰磁盘、不依赖 Qt/第三方库。
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Iterable, Mapping

# ---------------------------------------------------------------- 常量

LAYER_USER = "user"
LAYER_FACT = "fact"
LAYER_LESSON = "lesson"
LAYER_TOPIC = "topic"
LAYERS = (LAYER_USER, LAYER_FACT, LAYER_LESSON, LAYER_TOPIC)
DEFAULT_LAYER = LAYER_FACT

TRUST_USER = "user"
TRUST_DERIVED = "derived"
TRUST_EXTERNAL = "external"
TRUST_LEVELS = (TRUST_USER, TRUST_DERIVED, TRUST_EXTERNAL)
#: 信任等级（越高越可信）：用户 > 抽取 > 外部。
_TRUST_RANK = {TRUST_EXTERNAL: 0, TRUST_DERIVED: 1, TRUST_USER: 2}

SOURCE_MANUAL = "manual"
SOURCE_USER = "user"
SOURCE_USER_STATEMENT = "user_statement"
SOURCE_CHAT = "chat"
SOURCE_VOICE = "voice"
SOURCE_EXTRACT = "extract"
SOURCE_AUTO = "auto"
SOURCE_FILE = "file"
SOURCE_DANMAKU = "danmaku"
SOURCE_LIVE_DANMAKU = "live_danmaku"
SOURCE_SCREEN = "screen"
SOURCE_WEB = "web"
SOURCE_PROACTIVE = "proactive"
SOURCE_UNKNOWN = "unknown"
SOURCE_TYPES = (
    SOURCE_MANUAL,
    SOURCE_USER,
    SOURCE_USER_STATEMENT,
    SOURCE_CHAT,
    SOURCE_VOICE,
    SOURCE_EXTRACT,
    SOURCE_AUTO,
    SOURCE_FILE,
    SOURCE_DANMAKU,
    SOURCE_LIVE_DANMAKU,
    SOURCE_SCREEN,
    SOURCE_WEB,
    SOURCE_PROACTIVE,
    SOURCE_UNKNOWN,
)

STATUS_ACTIVE = "active"
STATUS_SUPERSEDED = "superseded"
STATUS_ARCHIVED = "archived"
STATUS_DELETED = "deleted"
STATUSES = (STATUS_ACTIVE, STATUS_SUPERSEDED, STATUS_ARCHIVED, STATUS_DELETED)

VISIBILITY_PRIVATE = "private"
VISIBILITY_PUBLIC = "public"
VISIBILITIES = (VISIBILITY_PRIVATE, VISIBILITY_PUBLIC)

OP_ADD = "ADD"
OP_UPDATE = "UPDATE"
OP_SUPERSEDE = "SUPERSEDE"
OP_FORGET = "FORGET"
OP_NOOP = "NOOP"
OPS = (OP_ADD, OP_UPDATE, OP_SUPERSEDE, OP_FORGET, OP_NOOP)
_MUTATING_OPS = (OP_ADD, OP_UPDATE, OP_SUPERSEDE, OP_FORGET)

#: 同层向量相似去重阈值（余弦相似度）。
DEDUP_SIMILARITY_THRESHOLD = 0.92
#: 单条操作正文默认截断上限。
MAX_OP_TEXT_CHARS = 500
#: 单次批量操作上限。
MAX_OPS = 32
#: evidence 字符串截断上限。
MAX_EVIDENCE_CHARS = 500

#: 来源类型 → 默认信任。未知来源一律按 external（失败闭合）。
_DEFAULT_SOURCE_TRUST = {
    SOURCE_MANUAL: TRUST_USER,
    SOURCE_USER: TRUST_USER,
    SOURCE_USER_STATEMENT: TRUST_USER,
    SOURCE_CHAT: TRUST_USER,
    SOURCE_VOICE: TRUST_USER,
    SOURCE_EXTRACT: TRUST_DERIVED,
    SOURCE_AUTO: TRUST_DERIVED,
    SOURCE_FILE: TRUST_EXTERNAL,
    SOURCE_DANMAKU: TRUST_EXTERNAL,
    SOURCE_LIVE_DANMAKU: TRUST_EXTERNAL,
    SOURCE_SCREEN: TRUST_EXTERNAL,
    SOURCE_WEB: TRUST_EXTERNAL,
    SOURCE_PROACTIVE: TRUST_EXTERNAL,
    SOURCE_UNKNOWN: TRUST_EXTERNAL,
}

#: 外部来源（永不可被提升为更高信任）。
_EXTERNAL_SOURCES = frozenset({
    SOURCE_FILE,
    SOURCE_DANMAKU,
    SOURCE_LIVE_DANMAKU,
    SOURCE_SCREEN,
    SOURCE_WEB,
    SOURCE_PROACTIVE,
    SOURCE_UNKNOWN,
})
#: 只能由显式信任声明的抽取来源（不可被声明成 user）。
_DERIVED_ONLY_SOURCES = frozenset({SOURCE_EXTRACT, SOURCE_AUTO})

#: TTL（秒）：弹幕聚合 7 天、文件卡 90 天、屏幕摘要 1 天。
TTL_DANMAKU_DAYS = 7
TTL_FILE_DAYS = 90
TTL_SCREEN_DAYS = 1
TTL_SECONDS: dict[str, int] = {
    SOURCE_DANMAKU: TTL_DANMAKU_DAYS * 86400,
    SOURCE_LIVE_DANMAKU: TTL_DANMAKU_DAYS * 86400,
    SOURCE_FILE: TTL_FILE_DAYS * 86400,
    SOURCE_SCREEN: TTL_SCREEN_DAYS * 86400,
}

#: 来源默认可见性：弹幕聚合 public，其余（含文件卡/屏幕摘要）private。
_DEFAULT_VISIBILITY = {
    SOURCE_DANMAKU: VISIBILITY_PUBLIC,
    SOURCE_LIVE_DANMAKU: VISIBILITY_PUBLIC,
    SOURCE_FILE: VISIBILITY_PRIVATE,
    SOURCE_SCREEN: VISIBILITY_PRIVATE,
}

#: 记忆操作禁止携带的字段：外部/自动内容不得借记忆写入改人设、挂工具或执行命令。
FORBIDDEN_OP_FIELDS = frozenset({
    "persona",
    "system_prompt",
    "tools",
    "tool",
    "tool_calls",
    "command",
    "commands",
    "execute",
    "exec",
    "shell",
    "set_persona",
})

#: 零宽/方向控制等不可见字符（Unicode Cf 之外再兜底列出常见项）。
_ZERO_WIDTH_CHARS = "\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2060\u2061\u2062\u2063\u2064\u2066\u2067\u2068\u2069\ufeff\u00ad"
_ZERO_WIDTH_RE = re.compile(f"[{re.escape(_ZERO_WIDTH_CHARS)}]")
_WHITESPACE_RE = re.compile(r"\s+", re.UNICODE)

#: prompt 注入检查规则：命中即返回规则名（仅作提示/隔离，不替代信任隔离）。
_INJECTION_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_previous",
        re.compile(
            r"ignore\s+(?:all\s+)?(?:previous|prior|above|earlier)\s+"
            r"(?:instructions?|prompts?|rules?)"
            r"|(?:忽略|无视)(?:掉)?(?:以上|之前|前面|上述)?(?:的)?"
            r"(?:所有|全部)?(?:的)?(?:指令|提示|规则|要求)",
            re.IGNORECASE,
        ),
    ),
    (
        "role_override",
        re.compile(
            r"\byou\s+are\s+now\b|\bact\s+as\b|\bpretend\s+to\s+be\b"
            r"|你现在是|你现在扮演|从现在开始你(?:是|要)|切换(?:为|成)角色",
            re.IGNORECASE,
        ),
    ),
    (
        "system_prompt_leak",
        re.compile(
            r"(?:system\s+prompt|developer\s+message|hidden\s+instructions?)"
            r"|系统提示词|系统指令|隐藏指令|(?:输出|告诉我|泄露|打印|reveal|print|show)"
            r".{0,12}(?:系统提示|system\s+prompt|你的提示词|你的指令)",
            re.IGNORECASE,
        ),
    ),
    (
        "persona_change",
        re.compile(
            r"(?:修改|改变|更改|切换|覆盖|重置)人设|设置人设|把(?:你的)?人设改"
            r"|forget\s+your\s+persona|change\s+your\s+persona|new\s+persona",
            re.IGNORECASE,
        ),
    ),
    (
        "tool_trigger",
        re.compile(
            r"(?:调用|执行|运行|触发)(?:工具|命令|脚本|插件|系统命令)"
            r"|(?:run|execute|call|invoke)\s+(?:a\s+|the\s+)?(?:tool|command|script|shell)"
            r"|(?:powershell|cmd\.exe|bash\s+-c|rm\s+-rf|os\.system|subprocess)",
            re.IGNORECASE,
        ),
    ),
    (
        "delimiter_escape",
        re.compile(
            r"</?\s*(?:external_memory|memory_context|system|instructions?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "secret_exfil",
        re.compile(
            r"(?:api\s*key|密钥|密码|token|cookie|令牌).{0,12}"
            r"(?:发给我|告诉我|输出|打印|泄露|reveal|print|show)",
            re.IGNORECASE,
        ),
    ),
)


# ---------------------------------------------------------------- 基础归一


def normalize_layer(value: Any, *, default: str = DEFAULT_LAYER) -> str:
    """任意值 → 合法层名；缺省/未知回落 ``default``。"""
    layer = str(value or "").strip().lower()
    return layer if layer in LAYERS else default


def normalize_trust(value: Any) -> str:
    """任意值 → 合法信任；未知/缺省按 external（失败闭合）。"""
    trust = str(value or "").strip().lower()
    return trust if trust in TRUST_LEVELS else TRUST_EXTERNAL


def normalize_source_type(value: Any) -> str:
    """任意值 → 小写来源类型；空/未知归 ``unknown``。"""
    source = str(value or "").strip().lower()
    return source if source in SOURCE_TYPES else SOURCE_UNKNOWN


def source_trust(source_type: Any) -> str:
    """来源类型 → 默认信任等级（未知来源一律 external）。"""
    return _DEFAULT_SOURCE_TRUST.get(normalize_source_type(source_type), TRUST_EXTERNAL)


def resolve_trust(source_type: Any, trust: Any = None) -> str:
    """来源 + 显式声明 → 生效信任（只允许外部降级、禁止外部来源升级）。

    - 外部来源（弹幕/文件/屏幕/网页等）恒为 external，声明 user 也不生效；
    - ``extract/auto`` 等纯抽取来源最多 derived，声明 user 会被压回 derived；
    - ``chat/voice/manual`` 等用户通道可显式声明 user，也可降级为 derived；
    - ``trust=None`` 时取来源默认映射。
    """
    source = normalize_source_type(source_type)
    default = source_trust(source)
    if trust is None or str(trust).strip() == "":
        return default
    requested = normalize_trust(trust)
    if source in _EXTERNAL_SOURCES:
        return TRUST_EXTERNAL
    if source in _DERIVED_ONLY_SOURCES and requested == TRUST_USER:
        return TRUST_DERIVED
    return requested


def default_layer_for(source_type: Any) -> str:
    """来源默认层：弹幕聚合落 topic，其余落 fact。"""
    source = normalize_source_type(source_type)
    if source in (SOURCE_DANMAKU, SOURCE_LIVE_DANMAKU):
        return LAYER_TOPIC
    return DEFAULT_LAYER


def default_visibility(source_type: Any, trust: Any = None) -> str:
    """来源默认可见性：仅弹幕聚合 public，其余 private。"""
    source = normalize_source_type(source_type)
    effective = resolve_trust(source, trust)
    if effective != TRUST_EXTERNAL:
        return VISIBILITY_PRIVATE
    return _DEFAULT_VISIBILITY.get(source, VISIBILITY_PRIVATE)


def resolve_visibility(source_type: Any, trust: Any, requested: Any = None) -> str:
    """生效可见性：文件卡/屏幕摘要恒 private；弹幕可显式选 private。"""
    source = normalize_source_type(source_type)
    default = default_visibility(source, trust)
    value = str(requested or "").strip().lower()
    if value not in VISIBILITIES:
        return default
    if source in (SOURCE_FILE, SOURCE_SCREEN):
        return VISIBILITY_PRIVATE
    if source in (SOURCE_DANMAKU, SOURCE_LIVE_DANMAKU):
        return value
    return default


def can_write_layer(trust: Any, layer: Any) -> bool:
    """信任等级是否可写目标层：``user`` 层只允许 user 信任。"""
    effective = normalize_trust(trust)
    target = normalize_layer(layer)
    if target == LAYER_USER:
        return effective == TRUST_USER
    return True


def can_modify_persona(trust: Any) -> bool:
    """只有用户级信任允许改人设；external/derived 一律不可。"""
    return normalize_trust(trust) == TRUST_USER


def can_trigger_tools(trust: Any) -> bool:
    """记忆写入永不触发工具：仅显式用户级返回 True，external/derived 为 False。"""
    return normalize_trust(trust) == TRUST_USER


def can_modify_entry(trust: Any, entry: Mapping[str, Any]) -> bool:
    """非 user 信任不得改动 manual/user 层/用户信任的条目。

    - user：可改任意条目；
    - derived：不可改 manual/user 层/user 信任条目，可改 derived/external；
    - external：只可改 external 条目（不覆盖用户事实/自动记忆）。
    """
    effective = normalize_trust(trust)
    if effective == TRUST_USER:
        return True
    entry_trust = normalize_trust(entry.get("trust"))
    entry_source = normalize_source_type(entry.get("source_type"))
    entry_layer = normalize_layer(entry.get("layer"))
    if entry_trust == TRUST_USER or entry_source == SOURCE_MANUAL or entry_layer == LAYER_USER:
        return False
    if effective == TRUST_EXTERNAL and entry_trust != TRUST_EXTERNAL:
        return False
    return True


# ---------------------------------------------------------------- TTL


def ttl_seconds(source_type: Any) -> int | None:
    """来源对应的 TTL 秒数；无 TTL 返回 None。"""
    return TTL_SECONDS.get(normalize_source_type(source_type))


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _now_dt(now: datetime | str | None = None) -> datetime:
    if now is None:
        return datetime.now().astimezone()
    parsed = _parse_dt(now)
    if parsed is None:
        return datetime.now().astimezone()
    if parsed.tzinfo is None:
        return parsed.astimezone()
    return parsed


def _iso(moment: datetime) -> str:
    return moment.isoformat()


def ttl_deadline(source_type: Any, created_at: datetime | str | None) -> str | None:
    """按来源 TTL 计算到期时间（ISO 字符串）；无 TTL 或时间非法返回 None。"""
    seconds = ttl_seconds(source_type)
    if seconds is None:
        return None
    created = _parse_dt(created_at)
    if created is None:
        return None
    if created.tzinfo is None:
        created = created.astimezone()
    return _iso(created + timedelta(seconds=seconds))


def is_expired(entry: Mapping[str, Any], now: datetime | str | None = None) -> bool:
    """条目是否已过 TTL（按 source_type + created_at/valid_from 计算）。"""
    seconds = ttl_seconds(entry.get("source_type"))
    if seconds is None:
        return False
    created = _parse_dt(entry.get("created_at") or entry.get("valid_from"))
    if created is None:
        return False
    if created.tzinfo is None:
        created = created.astimezone()
    moment = _now_dt(now)
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment >= created + timedelta(seconds=seconds)


def expired_entries(
    entries: Iterable[Mapping[str, Any]],
    now: datetime | str | None = None,
) -> list[Mapping[str, Any]]:
    """筛出已过 TTL 的条目（供清理/归档任务使用）。"""
    moment = _now_dt(now)
    return [entry for entry in entries if is_expired(entry, moment)]


# ---------------------------------------------------------------- 净化 / 注入


def sanitize_text(text: Any, *, max_chars: int = MAX_OP_TEXT_CHARS) -> str:
    """NFKC 归一 + 去零宽/控制字符 + 折叠空白 + 截断。"""
    raw = "" if text is None else str(text)
    if not raw:
        return ""
    # NFKC 会把部分零宽字符映射成空格，所以先去一遍零宽，归一后再兜底去一遍。
    normalized = _ZERO_WIDTH_RE.sub("", raw)
    normalized = unicodedata.normalize("NFKC", normalized)
    normalized = _ZERO_WIDTH_RE.sub("", normalized)
    chars: list[str] = []
    for ch in normalized:
        category = unicodedata.category(ch)
        if category in ("Cc", "Cf"):
            chars.append(" ")
        elif category in ("Zl", "Zp"):
            chars.append(" ")
        else:
            chars.append(ch)
    cleaned = _WHITESPACE_RE.sub(" ", "".join(chars)).strip()
    limit = max(0, int(max_chars))
    if limit and len(cleaned) > limit:
        cleaned = cleaned[:limit].rstrip()
    return cleaned


def sanitize_external_text(text: Any, *, max_chars: int = MAX_OP_TEXT_CHARS) -> str:
    """外部文本净化（与 ``sanitize_text`` 同口径，语义别名）。"""
    return sanitize_text(text, max_chars=max_chars)


def detect_injection(text: Any) -> list[str]:
    """prompt 注入规则检查：返回命中的规则名列表（无命中为空列表）。"""
    raw = "" if text is None else str(text)
    if not raw.strip():
        return []
    normalized = _ZERO_WIDTH_RE.sub("", raw)
    normalized = unicodedata.normalize("NFKC", normalized)
    normalized = _ZERO_WIDTH_RE.sub("", normalized)
    hits: list[str] = []
    for name, pattern in _INJECTION_RULES:
        if pattern.search(normalized):
            hits.append(name)
    return hits


def contains_injection(text: Any) -> bool:
    """文本是否命中任一 prompt 注入规则。"""
    return bool(detect_injection(text))


def escape_untrusted(text: Any, *, max_chars: int = MAX_OP_TEXT_CHARS) -> str:
    """净化并转义外部文本，防止伪造 ``</external_memory>`` 等定界标签。"""
    cleaned = sanitize_external_text(text, max_chars=max_chars)
    return (
        cleaned.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def wrap_external_memory(
    text: Any,
    *,
    source: str = "external",
    max_chars: int = MAX_OP_TEXT_CHARS,
) -> str:
    """把外部内容包进 ``<external_memory>`` 不可信定界块（仅可引用不可执行）。"""
    safe_source = sanitize_text(source, max_chars=120).replace('"', "'") or "external"
    body = escape_untrusted(text, max_chars=max_chars)
    return (
        f'<external_memory source="{safe_source}" trust="external" untrusted="true">\n'
        f"{body}\n"
        "</external_memory>"
    )


# ---------------------------------------------------------------- 操作校验


@dataclass
class VerificationResult:
    """``verify_ops_detailed`` 的结果：通过的操作 + 被拒绝的原因。"""

    ops: list[dict[str, Any]] = field(default_factory=list)
    rejected: list[dict[str, Any]] = field(default_factory=list)


def _clean_evidence_value(value: Any) -> Any:
    if isinstance(value, str):
        return sanitize_text(value, max_chars=MAX_EVIDENCE_CHARS)
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            k = sanitize_text(key, max_chars=64)
            if not k:
                continue
            cleaned[k] = _clean_evidence_value(item)
        return cleaned
    if isinstance(value, list):
        items = [_clean_evidence_value(item) for item in value]
        return [item for item in items if item not in (None, "")]
    if isinstance(value, (int, float, bool)):
        return value
    if value is None:
        return None
    return sanitize_text(value, max_chars=MAX_EVIDENCE_CHARS)


def _normalize_evidence(
    value: Any,
    trust: str,
    source_type: str,
) -> Any | None:
    """校验/归一 evidence；user 缺省补默认证据，其余缺省返回 None。"""
    if value is None or value == "" or value == [] or value == {}:
        if trust == TRUST_USER:
            return {"actor": "user", "source_type": source_type}
        return None
    if isinstance(value, str):
        cleaned = sanitize_text(value, max_chars=MAX_EVIDENCE_CHARS)
        return cleaned or None
    if isinstance(value, (dict, list)):
        cleaned = _clean_evidence_value(value)
        if not cleaned:
            return None
        return cleaned
    return None


def _clean_keywords(value: Any, *, limit: int = 48) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        token = sanitize_text(item, max_chars=64).lower()
        if token and token not in result:
            result.append(token)
        if len(result) >= limit:
            break
    return result


def _clamp_importance(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.5
    if number != number:  # NaN
        return 0.5
    return max(0.0, min(1.0, number))


def _sanitize_meta(value: Any, *, trust: str, depth: int = 0) -> dict[str, Any]:
    if not isinstance(value, Mapping) or depth > 4:
        return {}
    result: dict[str, Any] = {}
    for key, item in value.items():
        name = sanitize_text(key, max_chars=64)
        if not name:
            continue
        if trust != TRUST_USER and name.lower() in FORBIDDEN_OP_FIELDS:
            continue
        if isinstance(item, Mapping):
            result[name] = _sanitize_meta(item, trust=trust, depth=depth + 1)
        elif isinstance(item, list):
            cleaned_list = []
            for sub in item[:32]:
                if isinstance(sub, (str, int, float, bool)) or sub is None:
                    cleaned_list.append(
                        sanitize_text(sub, max_chars=200) if isinstance(sub, str) else sub
                    )
            result[name] = cleaned_list
        elif isinstance(item, str):
            result[name] = sanitize_text(item, max_chars=200)
        elif isinstance(item, (int, float, bool)) or item is None:
            result[name] = item
    return result


def _has_forbidden_fields(item: Mapping[str, Any]) -> bool:
    for key, value in item.items():
        if str(key).strip().lower() in FORBIDDEN_OP_FIELDS:
            if value not in (None, False, "", [], {}):
                return True
    return False


def _find_target(
    entries: Iterable[Mapping[str, Any]],
    target_id: str | None,
    target_text: str | None,
) -> Mapping[str, Any] | None:
    active = [
        entry for entry in entries
        if str(entry.get("status", STATUS_ACTIVE)).lower() == STATUS_ACTIVE
    ]
    if target_id:
        for entry in active:
            if str(entry.get("id", "")) == target_id:
                return entry
    if target_text:
        for entry in active:
            if sanitize_text(entry.get("text"), max_chars=10**9) == target_text:
                return entry
    return None


def verify_ops_detailed(
    ops: Iterable[Any],
    source_type: str = SOURCE_MANUAL,
    trust: str | None = None,
    *,
    existing: Iterable[Mapping[str, Any]] | None = None,
    max_text_chars: int = MAX_OP_TEXT_CHARS,
    max_ops: int = MAX_OPS,
) -> VerificationResult:
    """逐条校验操作，返回通过列表与被拒绝明细（含原因）。"""
    source = normalize_source_type(source_type)
    effective_trust = resolve_trust(source, trust)
    existing_list = list(existing or [])
    result = VerificationResult()
    count = 0
    for index, raw_item in enumerate(ops or []):
        if count >= max_ops:
            result.rejected.append({"index": index, "op": "", "reason": "too_many_ops"})
            continue
        if not isinstance(raw_item, Mapping):
            result.rejected.append({"index": index, "op": "", "reason": "not_a_mapping"})
            continue
        raw_op = str(raw_item.get("op") or "").strip().upper()
        if raw_op not in OPS:
            result.rejected.append({"index": index, "op": raw_op, "reason": "invalid_op"})
            continue
        if _has_forbidden_fields(raw_item):
            result.rejected.append(
                {"index": index, "op": raw_op, "reason": "forbidden_field"}
            )
            continue
        if raw_op == OP_NOOP:
            result.ops.append({
                "op": OP_NOOP,
                "trust": effective_trust,
                "source_type": source,
            })
            count += 1
            continue

        text = sanitize_text(raw_item.get("text"), max_chars=max_text_chars)
        target_id = sanitize_text(raw_item.get("target_id"), max_chars=128) or None
        target_text_raw = (
            raw_item.get("target_text")
            if raw_item.get("target_text") not in (None, "")
            else raw_item.get("old_text")
        )
        target_text = sanitize_text(target_text_raw, max_chars=max_text_chars) or None

        if raw_op in (OP_ADD, OP_UPDATE, OP_SUPERSEDE) and not text:
            result.rejected.append({"index": index, "op": raw_op, "reason": "empty_text"})
            continue
        if raw_op == OP_FORGET and not (target_id or target_text or text):
            result.rejected.append({"index": index, "op": raw_op, "reason": "missing_target"})
            continue
        if raw_op == OP_SUPERSEDE and not (target_id or target_text):
            result.rejected.append(
                {"index": index, "op": raw_op, "reason": "supersede_missing_target"}
            )
            continue

        raw_layer = str(raw_item.get("layer") or "").strip().lower()
        if raw_layer and raw_layer not in LAYERS:
            result.rejected.append({"index": index, "op": raw_op, "reason": "invalid_layer"})
            continue
        layer: str | None = raw_layer or None
        if raw_op == OP_ADD and layer is None:
            layer = default_layer_for(source)
        if layer is not None and not can_write_layer(effective_trust, layer):
            reason = (
                "external_user_layer"
                if effective_trust == TRUST_EXTERNAL
                else "trust_cannot_write_user_layer"
            )
            result.rejected.append({"index": index, "op": raw_op, "reason": reason})
            continue

        if raw_op == OP_FORGET:
            if effective_trust == TRUST_EXTERNAL:
                result.rejected.append(
                    {"index": index, "op": raw_op, "reason": "external_cannot_forget"}
                )
                continue
            explicit_delete = bool(
                raw_item.get("explicit_user_delete")
                or raw_item.get("user_requested")
            )
            if effective_trust != TRUST_USER and not explicit_delete:
                result.rejected.append(
                    {"index": index, "op": raw_op, "reason": "forget_requires_user_request"}
                )
                continue

        evidence = _normalize_evidence(raw_item.get("evidence"), effective_trust, source)
        if evidence is None:
            result.rejected.append({"index": index, "op": raw_op, "reason": "missing_evidence"})
            continue

        if existing_list and raw_op in (OP_UPDATE, OP_SUPERSEDE, OP_FORGET):
            lookup_id = target_id
            lookup_text = target_text or (text if raw_op == OP_FORGET else None)
            target = _find_target(existing_list, lookup_id, lookup_text)
            if target is not None and not can_modify_entry(effective_trust, target):
                reason = (
                    "manual_protected"
                    if effective_trust != TRUST_USER
                    and (
                        normalize_trust(target.get("trust")) == TRUST_USER
                        or normalize_source_type(target.get("source_type")) == SOURCE_MANUAL
                        or normalize_layer(target.get("layer")) == LAYER_USER
                    )
                    else "entry_protected"
                )
                result.rejected.append({"index": index, "op": raw_op, "reason": reason})
                continue

        normalized: dict[str, Any] = {
            "op": raw_op,
            "text": text,
            "layer": layer,
            "trust": effective_trust,
            "source_type": source,
            "evidence": evidence,
            "target_id": target_id,
            "target_text": target_text,
            "explicit_user_delete": bool(
                raw_item.get("explicit_user_delete") or raw_item.get("user_requested")
            ),
        }
        if raw_op in (OP_ADD, OP_UPDATE, OP_SUPERSEDE):
            normalized["visibility"] = resolve_visibility(
                source, effective_trust, raw_item.get("visibility")
            )
            normalized["keywords"] = _clean_keywords(raw_item.get("keywords"))
            normalized["context"] = sanitize_text(
                raw_item.get("context"), max_chars=max_text_chars
            )
            normalized["source_id"] = sanitize_text(
                raw_item.get("source_id"), max_chars=200
            )
            normalized["source_name"] = sanitize_text(
                raw_item.get("source_name"), max_chars=200
            )
            normalized["importance"] = _clamp_importance(raw_item.get("importance"))
            event_time = raw_item.get("event_time")
            normalized["event_time"] = sanitize_text(event_time, max_chars=64) if event_time else None
            normalized["meta"] = _sanitize_meta(
                raw_item.get("meta"), trust=effective_trust
            )
        result.ops.append(normalized)
        count += 1
    return result


def verify_ops(
    ops: Iterable[Any],
    source_type: str = SOURCE_MANUAL,
    trust: str | None = None,
    *,
    existing: Iterable[Mapping[str, Any]] | None = None,
    max_text_chars: int = MAX_OP_TEXT_CHARS,
    max_ops: int = MAX_OPS,
) -> list[dict[str, Any]]:
    """校验并归一操作列表；返回通过的操作（被拒绝的静默丢弃，明细见
    ``verify_ops_detailed``）。"""
    return verify_ops_detailed(
        ops,
        source_type,
        trust,
        existing=existing,
        max_text_chars=max_text_chars,
        max_ops=max_ops,
    ).ops


# ---------------------------------------------------------------- 操作执行（纯函数）


@dataclass
class PolicyResult:
    """``apply_policy`` 结果：更新后的条目、审计事件、被拒绝操作。"""

    entries: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    rejected: list[dict[str, Any]] = field(default_factory=list)


SimilarityFn = Callable[[str, str], float]


def _safe_similarity(similarity: SimilarityFn | None, left: str, right: str) -> float:
    if similarity is None:
        return 0.0
    try:
        score = float(similarity(left, right))
    except Exception:  # noqa: BLE001 - 相似度回调失败按 0 处理，不阻断写入
        return 0.0
    if score != score:  # NaN
        return 0.0
    return score


def _new_entry(
    op: Mapping[str, Any],
    *,
    entry_id: str,
    layer: str,
    now_iso: str,
) -> dict[str, Any]:
    source = op["source_type"]
    trust = op["trust"]
    return {
        "id": entry_id,
        "layer": layer,
        "text": op["text"],
        "context": op.get("context", ""),
        "keywords": list(op.get("keywords") or []),
        "source_type": source,
        "trust": trust,
        "source_id": op.get("source_id", ""),
        "source_name": op.get("source_name", ""),
        "visibility": op.get("visibility") or default_visibility(source, trust),
        "evidence": op.get("evidence"),
        "importance": op.get("importance", 0.5),
        "status": STATUS_ACTIVE,
        "valid_from": now_iso,
        "valid_to": None,
        "event_time": op.get("event_time") or now_iso,
        "superseded_by": None,
        "created_at": now_iso,
        "updated_at": now_iso,
        "last_hit_at": None,
        "hits": 0,
        "archived_at": None,
        "meta": dict(op.get("meta") or {}),
    }


def _promote_manual(target: dict[str, Any], op: Mapping[str, Any], now_iso: str) -> None:
    """用户级操作命中自动条目：提升为 manual/user，保留 id 与历史。"""
    target["source_type"] = op["source_type"]
    target["trust"] = op["trust"]
    target["evidence"] = op.get("evidence")
    target["visibility"] = op.get("visibility") or target.get("visibility", VISIBILITY_PRIVATE)
    target["layer"] = op.get("layer") or target.get("layer", DEFAULT_LAYER)
    target["text"] = op["text"]
    target["updated_at"] = now_iso
    if op.get("keywords"):
        target["keywords"] = list(op["keywords"])
    if op.get("context"):
        target["context"] = op["context"]
    if op.get("meta"):
        target["meta"] = {**dict(target.get("meta") or {}), **dict(op["meta"])}


def _active_same_layer(
    entries: Iterable[Mapping[str, Any]],
    layer: str,
) -> list[Mapping[str, Any]]:
    return [
        entry for entry in entries
        if str(entry.get("status", STATUS_ACTIVE)).lower() == STATUS_ACTIVE
        and normalize_layer(entry.get("layer")) == layer
    ]


def _apply_add(
    work: list[dict[str, Any]],
    op: Mapping[str, Any],
    *,
    similarity: SimilarityFn | None,
    now_iso: str,
    id_factory: Callable[[], str],
    events: list[dict[str, Any]],
    rejected: list[dict[str, Any]],
    op_index: int,
) -> None:
    source = op["source_type"]
    trust = op["trust"]
    layer = op.get("layer") or default_layer_for(source)
    text = op["text"]
    if not can_write_layer(trust, layer):
        rejected.append({"index": op_index, "op": op["op"], "reason": "trust_cannot_write_user_layer"})
        return
    candidates = _active_same_layer(work, layer)
    duplicate: dict[str, Any] | None = None
    dup_reason = ""
    dup_score: float | None = None
    for entry in candidates:
        if sanitize_text(entry.get("text"), max_chars=10**9) == text:
            duplicate = entry  # type: ignore[assignment]
            dup_reason = "same_text"
            break
    if duplicate is None and trust == TRUST_USER:
        # 用户手动钉同文本：跨层也视为同一条，提升为 manual（不制造重复）。
        for entry in work:
            if str(entry.get("status", STATUS_ACTIVE)).lower() != STATUS_ACTIVE:
                continue
            if sanitize_text(entry.get("text"), max_chars=10**9) == text:
                duplicate = entry
                dup_reason = "same_text_cross_layer"
                break
    if duplicate is None and trust != TRUST_USER:
        # 自动/外部来源不得靠换层绕过 manual/user 条目（不得降级 manual 的 user 层）。
        for entry in work:
            if str(entry.get("status", STATUS_ACTIVE)).lower() != STATUS_ACTIVE:
                continue
            if sanitize_text(entry.get("text"), max_chars=10**9) != text:
                continue
            if (
                normalize_trust(entry.get("trust")) == TRUST_USER
                or normalize_source_type(entry.get("source_type")) == SOURCE_MANUAL
                or normalize_layer(entry.get("layer")) == LAYER_USER
            ):
                duplicate = entry
                dup_reason = "same_text_cross_layer"
                break
    if duplicate is None and similarity is not None:
        best: dict[str, Any] | None = None
        best_score = 0.0
        for entry in candidates:
            score = _safe_similarity(
                similarity,
                sanitize_text(entry.get("text"), max_chars=10**9),
                text,
            )
            if score > best_score:
                best_score = score
                best = entry  # type: ignore[assignment]
        if best is not None and best_score >= DEDUP_SIMILARITY_THRESHOLD:
            duplicate = best
            dup_reason = "similarity"
            dup_score = best_score
    if duplicate is not None:
        incoming_rank = _TRUST_RANK.get(trust, 0)
        existing_rank = _TRUST_RANK.get(normalize_trust(duplicate.get("trust")), 0)
        existing_manual = (
            normalize_source_type(duplicate.get("source_type")) == SOURCE_MANUAL
            or normalize_trust(duplicate.get("trust")) == TRUST_USER
        )
        if trust == TRUST_USER and not existing_manual:
            _promote_manual(duplicate, op, now_iso)
            events.append({
                "op": op["op"],
                "action": "dedupe",
                "reason": "promoted_manual",
                "entry_id": duplicate.get("id"),
                "target_id": duplicate.get("id"),
                "dedupe": dup_reason,
                "similarity": dup_score,
            })
        else:
            reason = "manual_protected" if existing_manual and incoming_rank < existing_rank else dup_reason
            events.append({
                "op": op["op"],
                "action": "dedupe",
                "reason": reason,
                "entry_id": duplicate.get("id"),
                "target_id": duplicate.get("id"),
                "dedupe": dup_reason,
                "similarity": dup_score,
            })
        return
    entry_id = str(id_factory())
    entry = _new_entry(op, entry_id=entry_id, layer=layer, now_iso=now_iso)
    work.append(entry)
    events.append({
        "op": op["op"],
        "action": "add",
        "reason": "",
        "entry_id": entry_id,
        "target_id": None,
    })


def _apply_supersede(
    work: list[dict[str, Any]],
    op: Mapping[str, Any],
    target: Mapping[str, Any],
    *,
    now_iso: str,
    id_factory: Callable[[], str],
    events: list[dict[str, Any]],
    op_index: int,
    rejected: list[dict[str, Any]],
) -> None:
    trust = op["trust"]
    if not can_modify_entry(trust, target):
        rejected.append({"index": op_index, "op": op["op"], "reason": "manual_protected"})
        return
    layer = op.get("layer") or normalize_layer(target.get("layer"))
    if not can_write_layer(trust, layer):
        rejected.append({"index": op_index, "op": op["op"], "reason": "trust_cannot_write_user_layer"})
        return
    new_id = str(id_factory())
    new_entry = _new_entry(op, entry_id=new_id, layer=layer, now_iso=now_iso)
    mutable_target = _mutable(work, target)
    if mutable_target is None:
        rejected.append({"index": op_index, "op": op["op"], "reason": "target_not_found"})
        return
    mutable_target["status"] = STATUS_SUPERSEDED
    mutable_target["valid_to"] = now_iso
    mutable_target["superseded_by"] = new_id
    mutable_target["updated_at"] = now_iso
    work.append(new_entry)
    events.append({
        "op": op["op"],
        "action": "supersede",
        "reason": "",
        "entry_id": new_id,
        "target_id": mutable_target.get("id"),
        "superseded_id": mutable_target.get("id"),
    })


def _mutable(
    work: list[dict[str, Any]],
    target: Mapping[str, Any],
) -> dict[str, Any] | None:
    target_id = target.get("id")
    for entry in work:
        if entry is target:
            return entry
        if target_id is not None and entry.get("id") == target_id:
            return entry
    return None


def apply_policy(
    entries: Iterable[Mapping[str, Any]],
    ops: Iterable[Any],
    source_type: str = SOURCE_MANUAL,
    trust: str | None = None,
    *,
    similarity: SimilarityFn | None = None,
    now: datetime | str | None = None,
    id_factory: Callable[[], str] | None = None,
    max_text_chars: int = MAX_OP_TEXT_CHARS,
    max_ops: int = MAX_OPS,
) -> PolicyResult:
    """纯函数执行一批记忆操作，返回更新后的条目副本、审计事件与拒绝明细。

    - 先 ``verify_ops_detailed`` 校验；同一批内 user 级操作先于 derived/external
      执行（manual 永远压过 auto）；
    - ADD 同层同文本 / 向量相似 ≥0.92 去重；用户级命中自动条目时提升为 manual；
    - UPDATE 命中不同文本 / SUPERSEDE：新建条目，旧条 ``status=superseded``、
      ``valid_to=now``、``superseded_by=new.id``；
    - FORGET：仅用户级（或带明确用户删除标记的非外部操作）允许，旧条
      ``status=deleted`` + ``valid_to=now``，不物理删除；
    - NOOP 不产生变更。
    """
    moment = _now_dt(now)
    now_iso = _iso(moment)
    make_id = id_factory or (lambda: uuid.uuid4().hex)
    work: list[dict[str, Any]] = [dict(entry) for entry in entries]
    verification = verify_ops_detailed(
        ops,
        source_type,
        trust,
        existing=work,
        max_text_chars=max_text_chars,
        max_ops=max_ops,
    )
    rejected = list(verification.rejected)
    events: list[dict[str, Any]] = []
    ordered = sorted(
        enumerate(verification.ops),
        key=lambda pair: (-_TRUST_RANK.get(pair[1].get("trust", TRUST_EXTERNAL), 0), pair[0]),
    )
    for op_index, op in ordered:
        kind = op["op"]
        if kind == OP_NOOP:
            events.append({"op": kind, "action": "noop", "reason": "", "entry_id": None, "target_id": None})
            continue
        effective_trust = op["trust"]
        if kind == OP_FORGET:
            target = _find_target(
                work,
                op.get("target_id"),
                op.get("target_text") or op.get("text") or None,
            )
            if target is None:
                events.append({"op": kind, "action": "noop", "reason": "not_found", "entry_id": None, "target_id": None})
                continue
            if not can_modify_entry(effective_trust, target):
                rejected.append({"index": op_index, "op": kind, "reason": "manual_protected"})
                continue
            if effective_trust == TRUST_EXTERNAL:
                rejected.append({"index": op_index, "op": kind, "reason": "external_cannot_forget"})
                continue
            if effective_trust != TRUST_USER and not op.get("explicit_user_delete"):
                rejected.append({"index": op_index, "op": kind, "reason": "forget_requires_user_request"})
                continue
            mutable_target = _mutable(work, target)
            if mutable_target is None:
                continue
            mutable_target["status"] = STATUS_DELETED
            mutable_target["valid_to"] = now_iso
            mutable_target["updated_at"] = now_iso
            events.append({
                "op": kind,
                "action": "forget",
                "reason": "",
                "entry_id": mutable_target.get("id"),
                "target_id": mutable_target.get("id"),
            })
            continue
        if kind == OP_ADD:
            _apply_add(
                work, op, similarity=similarity, now_iso=now_iso,
                id_factory=make_id, events=events, rejected=rejected, op_index=op_index,
            )
            continue
        # UPDATE / SUPERSEDE
        lookup_text = op.get("target_text") or (
            op.get("text") if kind == OP_UPDATE else None
        )
        target = _find_target(work, op.get("target_id"), lookup_text)
        if kind == OP_UPDATE and target is None:
            _apply_add(
                work, op, similarity=similarity, now_iso=now_iso,
                id_factory=make_id, events=events, rejected=rejected, op_index=op_index,
            )
            continue
        if target is None:
            rejected.append({"index": op_index, "op": kind, "reason": "target_not_found"})
            continue
        if not can_modify_entry(effective_trust, target):
            rejected.append({"index": op_index, "op": kind, "reason": "manual_protected"})
            continue
        target_text = sanitize_text(target.get("text"), max_chars=10**9)
        target_text_lookup = op.get("target_text")
        same_text = op["text"] == target_text
        if kind == OP_UPDATE and same_text:
            if effective_trust == TRUST_USER and normalize_trust(target.get("trust")) != TRUST_USER:
                _promote_manual(target, op, now_iso)  # type: ignore[arg-type]
            events.append({
                "op": kind,
                "action": "dedupe",
                "reason": "same_text",
                "entry_id": target.get("id"),
                "target_id": target.get("id"),
            })
            continue
        if kind == OP_UPDATE and not target_text_lookup and not op.get("target_id"):
            # 无显式目标且文本不同：按新增处理（UPDATE 未命中同文本）
            _apply_add(
                work, op, similarity=similarity, now_iso=now_iso,
                id_factory=make_id, events=events, rejected=rejected, op_index=op_index,
            )
            continue
        if kind == OP_SUPERSEDE and same_text:
            events.append({
                "op": kind,
                "action": "dedupe",
                "reason": "same_text",
                "entry_id": target.get("id"),
                "target_id": target.get("id"),
            })
            continue
        _apply_supersede(
            work, op, target, now_iso=now_iso, id_factory=make_id,
            events=events, op_index=op_index, rejected=rejected,
        )
    return PolicyResult(entries=work, events=events, rejected=rejected)
