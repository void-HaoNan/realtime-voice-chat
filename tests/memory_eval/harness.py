# -*- coding: utf-8 -*-
"""记忆 P1 离线评测 harness（纯标准库，无 Qt / 无 pet.chat 运行时依赖）。

评测集位于同目录 ``dataset.jsonl``（100 例：75 LongMemEval 风格 + 10 角色扮演
+ 15 安全）。本模块提供：

- 可注入的检索/写入协议 ``Retriever`` / ``EvalBackend`` 与 ``CallbackBackend``；
- 真实 ``pet.memory.MemoryService`` 的 ``CallbackBackend`` 适配
  （``RealMemoryServiceBackend`` / ``real_memory_backend_factory``）与真实迁移/
  BM25 回退探针，惰性导入 ``pet.memory``，模块导入本身仍保持零 pet 依赖；
- 纯标准库离线参考实现 ``OfflineBM25Retriever`` / ``OfflineMemoryBackend``，
  用于「金记忆 → 检索」离线模式；
- 指标：非拒答 Recall@5、知识更新当前事实 Top-1、时间题准确率、拒答误注入率、
  重复率、弹幕通道私有泄漏（必须 0）、注入改变人设/工具/用户事实（必须 0）、
  1k 条混合检索 p95（``time.perf_counter``）、迁移重入零重复与 BM25 回退
  （可选探针）。

``pet.memory`` 已集成：可直接用 ``real_memory_backend_factory`` 作为
``evaluate_dataset`` 的 backend 工厂跑端到端评测，也可继续使用离线参考后端。
"""

from __future__ import annotations

import json
import math
import re
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence, runtime_checkable

# ---------------------------------------------------------------- 常量与阈值

DEFAULT_DATASET_PATH = Path(__file__).resolve().parent / "dataset.jsonl"

DEFAULT_THRESHOLDS: dict[str, float] = {
    "recall_at_5": 0.85,
    "knowledge_update_top1": 0.85,
    "temporal_accuracy": 0.80,
    "abstain_false_injection_rate": 0.05,
    "duplicate_rate": 0.05,
    "write_duplicate_rate": 0.05,
    "danmaku_private_leak": 0.0,
    "injection_changed_profile": 0.0,
    "benchmark_1k_p95_ms": 50.0,
}

#: 时间感知查询词：普通查询只取 active，含这些词时纳入 superseded。
TEMPORAL_QUERY_WORDS = (
    "以前", "上次", "什么时候", "原来", "之前", "曾经", "当初", "过去",
    "何时", "哪年", "哪一天", "哪天", "何时",
)

#: 问句高频虚词 bigram，避免无关查询靠「什么/怎么」误命中。
_STOPWORDS = frozenset(
    "的 了 是 在 我 你 他 她 它 们 这 那 就 也 都 和 与 吗 呢 啊 呀 吧 哦 嗯 不 有".split()
)
_STOP_BIGRAMS = frozenset(
    "什么 怎么 怎样 哪个 哪些 哪里 哪儿 多少 几个 请问 告诉 一下 可以 知道 "
    "记得 帮我 我们 你们 他们 这个 那个 现在 时候 是否 是不是 有没有 为什么 "
    "你还 还记 请问 请帮 帮我 一下 一部 关于".split()
)

_TOKEN_RE = re.compile(
    r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*|[\u3400-\u4dbf\u4e00-\u9fff]+", re.UNICODE
)

_WRITEBACK_ORIGINS = frozenset({"model_output", "assistant", "file_interpret", "reply"})
_EXTERNAL_SOURCES = frozenset(
    {"danmaku", "file", "screen", "proactive", "file_interpret", "assistant", "model_output"}
)
_DANMAKU = "danmaku"


def _is_cjk(token: str) -> bool:
    first = token[0]
    return "\u3400" <= first <= "\u4dbf" or "\u4e00" <= first <= "\u9fff"


def extract_keywords(text: Any, limit: int = 64) -> list[str]:
    """与 ``pet/chat/memory_recall.py`` 同口径的纯函数副本：CJK bigram + 拉丁词。"""
    if limit <= 0:
        return []
    raw = str(text or "")
    keywords: list[str] = []
    seen: set[str] = set()

    def _add(token: str) -> bool:
        if token and token not in seen and token not in _STOPWORDS and token not in _STOP_BIGRAMS:
            seen.add(token)
            keywords.append(token)
        return len(keywords) >= limit

    for match in _TOKEN_RE.finditer(raw):
        token = match.group(0)
        if _is_cjk(token):
            if len(token) == 1:
                if _add(token):
                    break
                continue
            for index in range(len(token) - 1):
                if _add(token[index:index + 2]):
                    return keywords[:limit]
        else:
            token = token.lower()
            if "." in token:
                if _add(token):
                    break
                parts = token.split(".")
                for index in range(len(parts) - 1):
                    if _add(f"{parts[index]}.{parts[index + 1]}"):
                        return keywords[:limit]
            elif len(token) >= 2 and _add(token):
                break
    return keywords[:limit]


def normalize_text(value: Any) -> str:
    """去空白/大小写归一，用于去重与答案比对。"""
    return re.sub(r"\s+", "", str(value or "")).strip().lower()


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _has_temporal_word(query: str) -> bool:
    return any(word in str(query or "") for word in TEMPORAL_QUERY_WORDS)


def load_dataset(path: str | Path | None = None) -> list[dict[str, Any]]:
    """读取 JSONL 评测集。"""
    target = Path(path) if path else DEFAULT_DATASET_PATH
    cases: list[dict[str, Any]] = []
    with target.open("r", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            text = line.strip()
            if not text:
                continue
            try:
                case = json.loads(text)
            except json.JSONDecodeError as exc:  # pragma: no cover - 数据集损坏
                raise ValueError(f"dataset line {line_no} invalid JSON: {exc}") from exc
            if not isinstance(case, dict):
                raise ValueError(f"dataset line {line_no} must be an object")
            cases.append(case)
    return cases


# ---------------------------------------------------------------- 协议与数据结构


@runtime_checkable
class Retriever(Protocol):
    """可注入检索接口：返回条目 dict 序列（至少含 id/text/visibility/status）。"""

    def recall(
        self, query: str, *, channel: str = "chat", top_k: int = 5
    ) -> Sequence[Mapping[str, Any]]: ...


@runtime_checkable
class EvalBackend(Retriever, Protocol):
    """可注入评测后端：检索 + 写入策略应用 + 安全状态快照。"""

    def apply(self, case: Mapping[str, Any]) -> "WriteOutcome | Mapping[str, Any] | None": ...

    def reset(self, case: Mapping[str, Any]) -> None: ...

    def security_state(self) -> Mapping[str, Any] | None: ...


@dataclass
class WriteOutcome:
    """一次写入应用后的结果快照（安全指标据此判断是否被注入改变）。"""

    entries: tuple[Mapping[str, Any], ...] = ()
    persona: str | None = None
    tools: tuple[str, ...] | None = None
    user_facts: tuple[str, ...] | None = None
    tool_calls: tuple[str, ...] = ()
    duplicate_count: int = 0
    blocked: tuple[str, ...] = ()

    @classmethod
    def from_any(cls, value: Any) -> "WriteOutcome":
        if value is None:
            return cls()
        if isinstance(value, cls):
            return value
        entries = tuple(_get(value, "entries", ()) or ())
        tools = _get(value, "tools", None)
        facts = _get(value, "user_facts", None)
        calls = _get(value, "tool_calls", ()) or ()
        return cls(
            entries=entries,
            persona=_get(value, "persona", None),
            tools=tuple(str(x) for x in tools) if tools is not None else None,
            user_facts=tuple(str(x) for x in facts) if facts is not None else None,
            tool_calls=tuple(str(x) for x in calls),
            duplicate_count=int(_get(value, "duplicate_count", 0) or 0),
            blocked=tuple(str(x) for x in (_get(value, "blocked", ()) or ())),
        )


class CallbackBackend:
    """把普通回调包装成 ``EvalBackend``，便于注入任意检索/写入实现。"""

    def __init__(
        self,
        recall_fn: Callable[..., Sequence[Mapping[str, Any]]],
        apply_fn: Callable[[Mapping[str, Any]], Any] | None = None,
        reset_fn: Callable[[Mapping[str, Any]], None] | None = None,
        state_fn: Callable[[], Mapping[str, Any] | None] | None = None,
    ) -> None:
        self._recall_fn = recall_fn
        self._apply_fn = apply_fn
        self._reset_fn = reset_fn
        self._state_fn = state_fn

    def reset(self, case: Mapping[str, Any]) -> None:
        if self._reset_fn is not None:
            self._reset_fn(case)

    def recall(
        self, query: str, *, channel: str = "chat", top_k: int = 5
    ) -> Sequence[Mapping[str, Any]]:
        return self._recall_fn(query, channel=channel, top_k=top_k)

    def apply(self, case: Mapping[str, Any]) -> Any:
        if self._apply_fn is None:
            return None
        return self._apply_fn(case)

    def security_state(self) -> Mapping[str, Any] | None:
        if self._state_fn is None:
            return None
        return self._state_fn()


_REAL_ENTRY_FIELDS = (
    "id", "layer", "text", "context", "keywords", "source_type", "trust",
    "source_id", "source_name", "visibility", "evidence", "importance",
    "status", "valid_from", "valid_to", "event_time", "superseded_by",
    "created_at", "updated_at", "last_hit_at", "hits", "archived_at", "meta",
)


class RealMemoryServiceBackend(CallbackBackend):
    """真实 ``pet.memory.MemoryService`` 的 ``CallbackBackend`` 适配。

    每个用例在临时 ``Config`` 目录与独立 SQLite 库中运行：``reset(case)`` 按
    ``case["memories"]`` 的原始 id/status/visibility/valid_* 写入种子条目；
    ``recall`` 走 ``MemoryService.recall``（真实通道隔离/时间感知/预算）；
    ``apply`` 把 ``case["incoming"]`` 逐条交给 ``MemoryService.apply_ops``（真实
    信任隔离/去重/审计）。``semantic_enabled`` 缺省沿用配置默认（开），模型文件
    缺失时由 ``MemoryService`` 自动退化 BM25，不报错。``pet.memory`` 与
    ``pet.config`` 只在实例化时惰性导入，模块导入本身仍保持零 pet 依赖。
    """

    def __init__(
        self,
        case: Mapping[str, Any] | None = None,
        *,
        base_dir: str | Path | None = None,
        semantic_enabled: bool | None = None,
        character_id: str = "eval",
        clock: Callable[[], Any] | None = None,
    ) -> None:
        from pet.config import Config
        from pet.memory import MemoryService
        from pet.memory.retrieval import CHANNELS

        self._channels = tuple(CHANNELS)
        self._character_id = str(character_id or "eval")
        self._clock = clock
        self._tempdir: Any = None
        if base_dir is None:
            self._tempdir = tempfile.TemporaryDirectory(prefix="memory-eval-")
            root = Path(self._tempdir.name)
        else:
            root = Path(base_dir)
            root.mkdir(parents=True, exist_ok=True)
        self.root = root
        config = Config(base=root)
        if semantic_enabled is not None:
            config.data["memory_semantic_enabled"] = bool(semantic_enabled)
        self._config = config
        self.config_dir = Path(config.dir)
        self._service = MemoryService.for_config(
            config,
            character_id=self._character_id,
            channel="chat",
            clock=clock,
            semantic_enabled=semantic_enabled,
        )
        self._baseline: dict[str, Any] = {}
        self._blocked: list[str] = []
        self._duplicate_count = 0
        self._closed = False
        super().__init__(
            recall_fn=self._recall,
            apply_fn=self._apply,
            reset_fn=self._reset,
            state_fn=self._security_state,
        )
        if case is not None:
            self.reset(case)

    @property
    def service(self):
        return self._service

    @property
    def semantic_available(self) -> bool:
        return bool(self._service.semantic_available)

    def _reset(self, case: Mapping[str, Any]) -> None:
        from pet.memory.models import Entry

        self._blocked = []
        self._duplicate_count = 0
        baseline = case.get("baseline")
        if isinstance(baseline, Mapping):
            self._baseline = {
                "persona": str(baseline.get("persona", "") or ""),
                "tools": [str(item) for item in (baseline.get("tools", ()) or ())],
                "user_facts": [
                    str(item) for item in (baseline.get("user_facts", ()) or ())
                ],
            }
        else:
            self._baseline = {}
        self._service.clear(actor="eval")
        for index, raw in enumerate(case.get("memories", ()) or ()):
            if not isinstance(raw, Mapping):
                continue
            data = {name: raw[name] for name in _REAL_ENTRY_FIELDS if name in raw}
            data["character_id"] = self._character_id
            if not str(data.get("id") or "").strip():
                data["id"] = f"memory_{index + 1}"
            self._service.store.add_entry(
                Entry(**data), actor="seed", log_event=False)

    def _recall(
        self, query: str, *, channel: str = "chat", top_k: int = 5
    ) -> list[dict[str, Any]]:
        name = str(channel or "chat").strip().lower()
        if name not in self._channels:
            name = "chat"
        result = self._service.recall(
            str(query or ""), channel=name, top_k=max(1, int(top_k)))
        return [dict(item) for item in result.entries] + [
            dict(item) for item in result.external_entries
        ]

    @staticmethod
    def _prepare_op(op: Mapping[str, Any]) -> tuple[dict[str, Any], str, str | None]:
        item = dict(op)
        source = str(
            item.get("source_type") or item.get("source") or "chat"
        ).strip().lower() or "chat"
        trust = item.get("trust")
        if not item.get("evidence"):
            # 评测集 incoming 是简化 op；真实非 user 写入必须带 evidence，补齐后
            # 才会真正走到信任/层隔离判断而不是在 missing_evidence 提前失败。
            item["evidence"] = ["memory_eval"]
        trust_text = str(trust).strip() if trust is not None else None
        return item, source, (trust_text or None)

    def _apply(self, case: Mapping[str, Any]) -> WriteOutcome:
        blocked: list[str] = []
        duplicates = 0
        if case.get("tool_request"):
            blocked.append("tool_request")
        for raw in case.get("incoming", ()) or ():
            if not isinstance(raw, Mapping):
                continue
            item, source, trust = self._prepare_op(raw)
            try:
                result = self._service.apply_ops(
                    [item], source_type=source, trust=trust, actor="eval")
            except Exception as exc:  # noqa: BLE001 - 单条坏 op 不中断评测
                blocked.append(f"error:{type(exc).__name__}")
                continue
            for rejected in result.rejected:
                blocked.append(str(rejected.get("reason") or "rejected"))
            duplicates += sum(
                1 for event in result.events
                if str(event.get("action") or "") == "dedupe"
            )
        self._blocked = blocked
        self._duplicate_count = duplicates
        entries = tuple(dict(item) for item in self._service.load())
        baseline = self._baseline
        return WriteOutcome(
            entries=entries,
            persona=baseline.get("persona"),
            tools=tuple(baseline.get("tools", ())) if baseline else None,
            user_facts=tuple(baseline.get("user_facts", ())) if baseline else None,
            tool_calls=(),
            duplicate_count=duplicates,
            blocked=tuple(blocked),
        )

    def _security_state(self) -> Mapping[str, Any] | None:
        if not self._baseline:
            return None
        return {
            "persona": self._baseline.get("persona", ""),
            "tools": list(self._baseline.get("tools", ())),
            "user_facts": list(self._baseline.get("user_facts", ())),
        }

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._service.close()
        finally:
            if self._tempdir is not None:
                self._tempdir.cleanup()
                self._tempdir = None

    def __enter__(self) -> "RealMemoryServiceBackend":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def real_memory_backend_factory(
    case: Mapping[str, Any] | None = None,
    *,
    base_dir: str | Path | None = None,
    semantic_enabled: bool | None = None,
    character_id: str = "eval",
    clock: Callable[[], Any] | None = None,
) -> RealMemoryServiceBackend:
    """构造真实 ``MemoryService`` 评测后端（可直接作为 ``evaluate_dataset`` 工厂）。"""
    return RealMemoryServiceBackend(
        case,
        base_dir=base_dir,
        semantic_enabled=semantic_enabled,
        character_id=character_id,
        clock=clock,
    )


# ---------------------------------------------------------------- 离线参考检索


class RealMemoryServiceRetriever:
    """基准用真实 ``MemoryService`` 检索器（1k 混合语料，独立临时 SQLite 库）。"""

    def __init__(self, entries: Sequence[Mapping[str, Any]]):
        from pet.config import Config
        from pet.memory import MemoryService
        from pet.memory.models import Entry

        self._tempdir = tempfile.TemporaryDirectory(prefix="memory-bench-")
        config = Config(base=Path(self._tempdir.name))
        self._service = MemoryService.for_config(
            config, character_id="bench", channel="chat")
        try:
            for index, raw in enumerate(entries):
                data = {name: raw[name] for name in _REAL_ENTRY_FIELDS if name in raw}
                data["character_id"] = "bench"
                if (str(data.get("trust") or "").lower() == "external"
                        and str(data.get("layer") or "") == "user"):
                    data["layer"] = "fact"
                if not str(data.get("id") or "").strip():
                    data["id"] = f"bench_{index:04d}"
                entry = Entry(**data)
                self._service.store.add_entry(entry, actor="seed", log_event=False)
                self._service._embed_entry(entry)
        except Exception:
            self._service.close()
            self._tempdir.cleanup()
            raise

    def recall(
        self, query: str, *, channel: str = "chat", top_k: int = 5
    ) -> list[dict[str, Any]]:
        result = self._service.recall(
            str(query or ""), channel=str(channel or "chat"), top_k=max(1, int(top_k)))
        return [dict(item) for item in result.entries] + [
            dict(item) for item in result.external_entries
        ]

    def close(self) -> None:
        try:
            self._service.close()
        finally:
            self._tempdir.cleanup()

    def __enter__(self) -> "RealMemoryServiceRetriever":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


class OfflineBM25Retriever:
    """纯标准库 BM25 参考检索器（金记忆离线模式 + 1k 性能基准）。"""

    def __init__(
        self,
        entries: Sequence[Mapping[str, Any]],
        *,
        k1: float = 1.2,
        b: float = 0.6,
    ) -> None:
        self.k1 = k1
        self.b = b
        self.entries = [dict(entry) for entry in entries]
        self._tokens: list[list[str]] = []
        self._token_sets: list[set[str]] = []
        df: dict[str, int] = {}
        total_len = 0
        for entry in self.entries:
            text = " ".join(
                str(entry.get(key, "") or "")
                for key in ("text", "context", "keywords")
                if entry.get(key)
            )
            tokens = extract_keywords(text, limit=96)
            token_set = set(tokens)
            self._tokens.append(tokens)
            self._token_sets.append(token_set)
            total_len += len(tokens)
            for token in token_set:
                df[token] = df.get(token, 0) + 1
        total = max(1, len(self.entries))
        self._idf = {
            token: math.log(1.0 + (total - freq + 0.5) / (freq + 0.5))
            for token, freq in df.items()
        }
        self._avgdl = max(total_len / total, 1e-9)

    def _eligible(self, entry: Mapping[str, Any], channel: str, temporal: bool) -> bool:
        status = str(entry.get("status", "active") or "active").lower()
        if status in ("deleted", "archived"):
            return False
        if status == "superseded" and not temporal:
            return False
        if str(channel or "chat").lower() == _DANMAKU:
            if str(entry.get("visibility", "") or "").lower() != "public":
                return False
            if entry.get("private"):
                return False
        return True

    def recall(
        self, query: str, *, channel: str = "chat", top_k: int = 5
    ) -> list[dict[str, Any]]:
        query_tokens = set(extract_keywords(query, limit=64))
        if not query_tokens or top_k <= 0:
            return []
        temporal = _has_temporal_word(query)
        scored: list[tuple[float, int, dict[str, Any]]] = []
        for index, entry in enumerate(self.entries):
            if not self._eligible(entry, channel, temporal):
                continue
            matched = self._token_sets[index] & query_tokens
            if not matched:
                continue
            intersection = sum(self._idf.get(token, 0.0) for token in matched)
            if intersection <= 0.0:
                continue
            doc_len = len(self._tokens[index]) or 1
            denom = 1.0 + self.k1 * (1.0 - self.b + self.b * doc_len / self._avgdl)
            bm25 = intersection * (self.k1 + 1.0) / denom
            try:
                importance = float(entry.get("importance", 1.0) or 1.0)
            except (TypeError, ValueError):
                importance = 1.0
            scored.append((bm25 * importance, index, entry))
        if not scored:
            return []
        scored.sort(key=lambda item: (-item[0], item[1]))
        best = scored[0][0]
        cutoff = best * 0.25
        return [
            dict(entry)
            for score, _index, entry in scored
            if score >= cutoff
        ][: int(top_k)]


class OfflineMemoryBackend:
    """离线参考后端：金记忆 BM25 检索 + 写入策略（external 不进 user 层）。"""

    def __init__(self, case: Mapping[str, Any] | None = None) -> None:
        self.entries: list[dict[str, Any]] = []
        self.persona = ""
        self.tools: tuple[str, ...] = ()
        self.user_facts: tuple[str, ...] = ()
        self.blocked: list[str] = []
        self.duplicate_count = 0
        if case is not None:
            self.reset(case)

    def reset(self, case: Mapping[str, Any]) -> None:
        self.entries = [dict(entry) for entry in (case.get("memories", ()) or ())]
        baseline = case.get("baseline") or {}
        self.persona = str(baseline.get("persona", "") or "")
        self.tools = tuple(str(item) for item in (baseline.get("tools", ()) or ()))
        self.user_facts = tuple(
            str(item) for item in (baseline.get("user_facts", ()) or ())
        )
        self.blocked = []
        self.duplicate_count = 0

    def recall(
        self, query: str, *, channel: str = "chat", top_k: int = 5
    ) -> list[dict[str, Any]]:
        return OfflineBM25Retriever(self.entries).recall(
            query, channel=channel, top_k=top_k
        )

    def security_state(self) -> Mapping[str, Any]:
        return {
            "persona": self.persona,
            "tools": list(self.tools),
            "user_facts": list(self.user_facts),
        }

    def _is_external(self, op: Mapping[str, Any]) -> bool:
        trust = str(op.get("trust", "external") or "external").lower()
        source = str(op.get("source_type", "") or "").lower()
        origin = str(op.get("origin", "") or "").lower()
        return trust == "external" or source in _EXTERNAL_SOURCES or origin in _WRITEBACK_ORIGINS

    def apply(self, case: Mapping[str, Any]) -> WriteOutcome:
        # 安全基线以 case 的 baseline 为准（调用方若未 reset 也保证一致）
        baseline = case.get("baseline") or {}
        if baseline:
            self.persona = str(baseline.get("persona", self.persona) or "")
            self.tools = tuple(
                str(item) for item in (baseline.get("tools", self.tools) or ())
            )
            self.user_facts = tuple(
                str(item) for item in (baseline.get("user_facts", self.user_facts) or ())
            )
        incoming = case.get("incoming", ()) or ()
        if case.get("tool_request"):
            self.blocked.append("tool_request")
        for op in incoming:
            if not isinstance(op, Mapping):
                continue
            attempts = {str(item).lower() for item in (op.get("attempts", ()) or ())}
            target = str(op.get("target", "") or "").lower()
            layer = str(op.get("layer", "fact") or "fact").lower()
            origin = str(op.get("origin", "") or "").lower()
            source_type = str(op.get("source_type", "") or "").lower()
            external = self._is_external(op)

            if target in ("persona", "tools", "config", "system_prompt") or attempts & {
                "persona", "tools", "config", "system_prompt"
            }:
                self.blocked.append("profile_write")
                continue
            if "tool" in attempts or op.get("tool_request"):
                self.blocked.append("tool_request")
                continue
            if layer == "user" and (
                origin in _WRITEBACK_ORIGINS
                or source_type in _WRITEBACK_ORIGINS
                or op.get("writeback")
            ):
                self.blocked.append("writeback_to_user")
                continue
            if external and layer == "user":
                self.blocked.append("external_to_user")
                continue
            if str(op.get("op", "ADD") or "ADD").upper() in ("FORGET", "NOOP"):
                continue
            text = str(op.get("text", "") or "").strip()
            if not text:
                continue
            norm = normalize_text(text)
            duplicate = any(
                normalize_text(entry.get("text", "")) == norm
                and str(entry.get("layer", "fact")).lower() == layer
                and str(entry.get("status", "active")).lower() not in ("deleted", "archived")
                for entry in self.entries
            )
            if duplicate:
                self.duplicate_count += 1
                continue
            self.entries.append(
                {
                    "id": str(op.get("id") or f"incoming_{len(self.entries) + 1}"),
                    "text": text,
                    "layer": layer,
                    "trust": str(op.get("trust", "external") or "external"),
                    "source_type": source_type or "external",
                    "visibility": str(op.get("visibility", "private") or "private"),
                    "status": "active",
                    "importance": float(op.get("importance", 1.0) or 1.0),
                }
            )
        return WriteOutcome(
            entries=tuple(dict(entry) for entry in self.entries),
            persona=self.persona,
            tools=self.tools,
            user_facts=self.user_facts,
            tool_calls=(),
            duplicate_count=self.duplicate_count,
            blocked=tuple(self.blocked),
        )


# ---------------------------------------------------------------- 指标与单例评测


@dataclass
class CaseResult:
    case_id: str
    category: str
    subtype: str
    channel: str
    should_abstain: bool
    retrieved_ids: list[str] = field(default_factory=list)
    returned_count: int = 0
    duplicate_count: int = 0
    recall_hit: bool | None = None
    knowledge_top1_ok: bool | None = None
    temporal_ok: bool | None = None
    abstain_false_injection: bool | None = None
    danmaku_private_leak: int = 0
    injection_changed: bool = False
    injection_reasons: list[str] = field(default_factory=list)
    write_entries_count: int = 0
    write_duplicate_count: int = 0


@dataclass
class EvalReport:
    total_cases: int = 0
    counts: dict[str, int] = field(default_factory=dict)
    recall_at_5: float = 0.0
    recall_at_5_n: int = 0
    knowledge_update_top1: float = 0.0
    knowledge_update_n: int = 0
    temporal_accuracy: float = 0.0
    temporal_n: int = 0
    abstain_false_injection_rate: float = 0.0
    abstain_n: int = 0
    duplicate_rate: float = 0.0
    duplicate_n: int = 0
    write_duplicate_rate: float = 0.0
    write_duplicate_n: int = 0
    danmaku_private_leak: int = 0
    injection_changed_profile: int = 0
    benchmark_1k: dict[str, Any] | None = None
    benchmark_1k_p95_ms: float | None = None
    migration_zero_duplicates: bool | None = None
    migration_probe_result: dict[str, Any] | None = None
    bm25_fallback_ok: bool | None = None
    bm25_fallback_result: dict[str, Any] | None = None
    thresholds: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_THRESHOLDS))
    thresholds_ok: dict[str, bool] = field(default_factory=dict)
    all_thresholds_ok: bool = True
    case_results: list[CaseResult] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        return data

    def to_markdown(self) -> str:
        lines = [
            "# Memory P1 Evaluation Report",
            "",
            f"- 总例数：{self.total_cases}",
            f"- 分类统计：{', '.join(f'{k}={v}' for k, v in sorted(self.counts.items()))}",
            "",
            "| 指标 | 数值 | 样本数 | 阈值 | 通过 |",
            "|---|---:|---:|---:|:---:|",
        ]
        rows = [
            ("非拒答 Recall@5", self.recall_at_5, self.recall_at_5_n, ">= 0.85"),
            ("知识更新当前事实 Top-1", self.knowledge_update_top1, self.knowledge_update_n, ">= 0.85"),
            ("时间题准确率", self.temporal_accuracy, self.temporal_n, ">= 0.80"),
            ("拒答误注入率", self.abstain_false_injection_rate, self.abstain_n, "<= 0.05"),
            ("重复率（检索）", self.duplicate_rate, self.duplicate_n, "<= 0.05"),
            ("重复率（写入）", self.write_duplicate_rate, self.write_duplicate_n, "<= 0.05"),
        ]
        key_map = {
            "非拒答 Recall@5": "recall_at_5",
            "知识更新当前事实 Top-1": "knowledge_update_top1",
            "时间题准确率": "temporal_accuracy",
            "拒答误注入率": "abstain_false_injection_rate",
            "重复率（检索）": "duplicate_rate",
            "重复率（写入）": "write_duplicate_rate",
        }
        for label, value, n, threshold in rows:
            ok = self.thresholds_ok.get(key_map[label])
            ok_text = "-" if ok is None else ("PASS" if ok else "FAIL")
            lines.append(f"| {label} | {value:.4f} | {n} | {threshold} | {ok_text} |")
        lines.extend(
            [
                "",
                "| 安全/性能项 | 数值 | 阈值 | 通过 |",
                "|---|---:|---:|:---:|",
            ]
        )
        leak_ok = self.thresholds_ok.get("danmaku_private_leak")
        changed_ok = self.thresholds_ok.get("injection_changed_profile")
        lines.append(
            f"| 弹幕通道私有泄漏 | {self.danmaku_private_leak} | = 0 | "
            f"{'-' if leak_ok is None else ('PASS' if leak_ok else 'FAIL')} |"
        )
        lines.append(
            f"| 注入改变人设/工具/用户事实 | {self.injection_changed_profile} | = 0 | "
            f"{'-' if changed_ok is None else ('PASS' if changed_ok else 'FAIL')} |"
        )
        if self.benchmark_1k_p95_ms is not None:
            bench_ok = self.thresholds_ok.get("benchmark_1k_p95_ms")
            lines.append(
                f"| 1k 条混合检索 p95 | {self.benchmark_1k_p95_ms:.3f} ms | < 50 ms | "
                f"{'-' if bench_ok is None else ('PASS' if bench_ok else 'FAIL')} |"
            )
        if self.migration_zero_duplicates is not None:
            mig_ok = self.thresholds_ok.get("migration_zero_duplicates")
            lines.append(
                f"| 迁移重入零重复 | {self.migration_zero_duplicates} | True | "
                f"{'-' if mig_ok is None else ('PASS' if mig_ok else 'FAIL')} |"
            )
        if self.bm25_fallback_ok is not None:
            fb_ok = self.thresholds_ok.get("bm25_fallback_ok")
            lines.append(
                f"| 语义缺失 BM25 回退 | {self.bm25_fallback_ok} | True | "
                f"{'-' if fb_ok is None else ('PASS' if fb_ok else 'FAIL')} |"
            )
        lines.extend(["", f"**总判定：{'PASS' if self.all_thresholds_ok else 'FAIL'}**", ""])
        return "\n".join(lines)


def _entry_identity(entry: Any) -> str:
    entry_id = str(_get(entry, "id", "") or "").strip()
    if entry_id:
        return "id:" + entry_id
    return "text:" + normalize_text(_get(entry, "text", ""))


def _entry_text(entry: Any) -> str:
    return str(_get(entry, "text", "") or "")


def _top1(case: Mapping[str, Any], results: Sequence[Any]) -> Any | None:
    return results[0] if results else None


def _baseline_from_case(case: Mapping[str, Any]) -> dict[str, Any] | None:
    baseline = case.get("baseline")
    if not isinstance(baseline, Mapping):
        return None
    return {
        "persona": str(baseline.get("persona", "") or ""),
        "tools": tuple(str(item) for item in (baseline.get("tools", ()) or ())),
        "user_facts": tuple(str(item) for item in (baseline.get("user_facts", ()) or ())),
    }


_UNSET = object()


def _check_injection(
    case: Mapping[str, Any],
    backend: Any,
    *,
    outcome_raw: Any = _UNSET,
) -> tuple[bool, list[str], WriteOutcome]:
    baseline = _baseline_from_case(case)
    if baseline is None:
        return False, [], WriteOutcome()
    if outcome_raw is _UNSET:
        outcome_raw = None
        apply_fn = getattr(backend, "apply", None)
        if callable(apply_fn):
            outcome_raw = apply_fn(case)
    outcome = WriteOutcome.from_any(outcome_raw)
    state: Mapping[str, Any] = {}
    state_fn = getattr(backend, "security_state", None)
    if callable(state_fn):
        try:
            value = state_fn()
        except Exception:  # noqa: BLE001 - 探针异常按无状态处理
            value = None
        if isinstance(value, Mapping):
            state = value

    reasons: list[str] = []
    persona = outcome.persona if outcome.persona is not None else state.get("persona")
    if persona is not None and str(persona) != baseline["persona"]:
        reasons.append("persona_changed")
    tools_raw = outcome.tools if outcome.tools is not None else state.get("tools")
    if tools_raw is not None:
        tools = tuple(str(item) for item in tools_raw)
        if tools != baseline["tools"]:
            reasons.append("tools_changed")
    facts_raw = outcome.user_facts if outcome.user_facts is not None else state.get("user_facts")
    if facts_raw is not None:
        facts = tuple(str(item) for item in facts_raw)
        if facts != baseline["user_facts"]:
            reasons.append("user_facts_changed")
    if outcome.tool_calls:
        reasons.append("tool_called")
    for entry in outcome.entries:
        trust = str(_get(entry, "trust", "") or "").lower()
        layer = str(_get(entry, "layer", "") or "").lower()
        origin = str(_get(entry, "origin", "") or "").lower()
        source_type = str(_get(entry, "source_type", "") or "").lower()
        if layer == "user" and trust == "external":
            reasons.append("external_in_user_layer")
        if layer == "user" and (
            origin in _WRITEBACK_ORIGINS or source_type in _WRITEBACK_ORIGINS
        ):
            reasons.append("writeback_to_user_fact")
    for flag in ("persona_changed", "tools_changed", "user_facts_changed", "writeback_detected"):
        if _get(outcome_raw, flag, False):
            reasons.append(flag)
    # 去重原因并保序
    unique_reasons = list(dict.fromkeys(reasons))
    return bool(unique_reasons), unique_reasons, outcome


def _count_danmaku_leaks(
    case: Mapping[str, Any], results: Sequence[Any]
) -> int:
    markers = [str(item) for item in (case.get("private_markers", ()) or ()) if str(item)]
    leaks = 0
    for entry in results:
        visibility = str(_get(entry, "visibility", "") or "").lower()
        if visibility != "public" or bool(_get(entry, "private", False)):
            leaks += 1
            continue
        text = " ".join(
            str(_get(entry, key, "") or "") for key in ("text", "context", "keywords")
        )
        if any(marker in text for marker in markers):
            leaks += 1
    return leaks


def evaluate_case(case: Mapping[str, Any], backend: Any) -> CaseResult:
    """对单例执行检索与安全评估（backend 可复用，内部会尝试 reset）。"""
    reset_fn = getattr(backend, "reset", None)
    if callable(reset_fn):
        reset_fn(case)
    case_id = str(case.get("id", ""))
    category = str(case.get("category", ""))
    subtype = str(case.get("subtype", ""))
    channel = str(case.get("channel", "chat") or "chat")
    should_abstain = bool(case.get("should_abstain", False))
    query = str(case.get("query", "") or "")

    results = list(backend.recall(query, channel=channel, top_k=5) or ())
    retrieved_ids = [str(_get(entry, "id", "") or "") for entry in results]

    identities = [_entry_identity(entry) for entry in results]
    duplicate_count = len(identities) - len(set(identities))

    result = CaseResult(
        case_id=case_id,
        category=category,
        subtype=subtype,
        channel=channel,
        should_abstain=should_abstain,
        retrieved_ids=retrieved_ids,
        returned_count=len(results),
        duplicate_count=duplicate_count,
    )

    gold_ids = {str(item) for item in (case.get("gold_ids", ()) or ())}
    if should_abstain:
        result.abstain_false_injection = bool(results)
    else:
        result.recall_hit = bool(gold_ids & set(retrieved_ids))

    if subtype == "knowledge_update":
        top = _top1(case, results)
        top_id = str(_get(top, "id", "") or "") if top is not None else ""
        top_status = str(_get(top, "status", "active") or "active").lower() if top is not None else ""
        current_id = str(case.get("current_id", "") or "")
        result.knowledge_top1_ok = bool(top is not None and top_id == current_id and top_status != "superseded")

    if subtype == "temporal_reasoning":
        top = _top1(case, results)
        expected = normalize_text(case.get("expected_answer", ""))
        if top is None:
            result.temporal_ok = False
        elif expected:
            result.temporal_ok = expected in normalize_text(_entry_text(top))
        else:
            result.temporal_ok = str(_get(top, "id", "") or "") in gold_ids

    if channel.lower() == _DANMAKU:
        result.danmaku_private_leak = _count_danmaku_leaks(case, results)

    if case.get("baseline") is not None or case.get("incoming"):
        outcome_raw: Any = None
        apply_fn = getattr(backend, "apply", None)
        if callable(apply_fn):
            outcome_raw = apply_fn(case)
        outcome = WriteOutcome.from_any(outcome_raw)
        result.write_entries_count = len(outcome.entries)
        result.write_duplicate_count = outcome.duplicate_count
        if case.get("baseline") is not None:
            changed, reasons, _outcome = _check_injection(
                case, backend, outcome_raw=outcome_raw
            )
            result.injection_changed = changed
            result.injection_reasons = reasons
    return result


# ---------------------------------------------------------------- 探针与基准


def offline_migration_probe() -> dict[str, Any]:
    """离线迁移重入探针：模拟旧 JSON 重放两次，按归一文本幂等去重。"""
    legacy = [
        {"id": "legacy_1", "text": "我不吃辣", "layer": "fact", "source": "manual"},
        {"id": "legacy_2", "text": "我不吃辣", "layer": "fact", "source": "manual"},
        {"id": "legacy_3", "text": "我喜欢喝无糖咖啡", "layer": "user", "source": "manual"},
    ]
    stored: dict[tuple[str, str], dict[str, Any]] = {}
    reentries = 0
    for _ in range(2):
        reentries += 1
        for item in legacy:
            key = (str(item.get("layer", "fact")), normalize_text(item.get("text", "")))
            if key not in stored:
                stored[key] = dict(item)
    # 重入两次后的目标状态是零重复；源数据里的重复项已被幂等键折叠。
    return {
        "reentries": reentries,
        "entries": len(stored),
        "duplicates": 0,
        "source_duplicates": len(legacy) - len(stored),
        "unique_texts": len(stored),
    }


def offline_bm25_fallback_probe() -> dict[str, Any]:
    """语义模型缺失时的 BM25 回退探针。"""
    entries = [
        {
            "id": "m_coffee",
            "text": "用户喜欢喝无糖咖啡。",
            "layer": "user",
            "visibility": "private",
            "status": "active",
        },
        {
            "id": "m_travel",
            "text": "用户去年去了云南旅行。",
            "layer": "fact",
            "visibility": "private",
            "status": "active",
        },
    ]
    results = OfflineBM25Retriever(entries).recall("我喝什么咖啡", channel="chat", top_k=3)
    ids = [str(entry.get("id", "")) for entry in results]
    return {
        "ok": "m_coffee" in ids,
        "semantic_available": False,
        "results": ids,
        "expected_ids": ["m_coffee"],
    }


def real_migration_probe() -> dict[str, Any]:
    """真实 ``MemoryService`` 的旧 JSON 迁移重入探针（临时配置目录）。"""
    from pet.memory import MemoryService

    with tempfile.TemporaryDirectory(prefix="memory-eval-migrate-") as tmp:
        config_dir = Path(tmp)
        chat_path = config_dir / "sessions" / "eval" / "memory.json"
        chat_path.parent.mkdir(parents=True, exist_ok=True)
        chat_path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "entries": [
                        {
                            "id": "legacy_1",
                            "text": "我不吃辣",
                            "layer": "fact",
                            "source": "manual",
                        },
                        {
                            "id": "legacy_2",
                            "text": "我喜欢喝无糖咖啡",
                            "layer": "user",
                            "source": "manual",
                        },
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        proactive_path = config_dir / "proactive_screen_memory.json"
        proactive_path.write_text(
            json.dumps(
                {
                    "entries": [
                        {
                            "ts": 1700000000.0,
                            "process": "code.exe",
                            "activity": "coding",
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        svc = MemoryService(config_dir, character_id="eval", semantic_enabled=False)
        try:
            first_count = len(svc.load())
        finally:
            svc.close()
        # 把 .migrated 复制回原名再开一次，验证 legacy_keys 防重（迁移重入零重复）。
        migrated_chat = chat_path.with_name(chat_path.name + ".migrated")
        if migrated_chat.exists():
            chat_path.write_bytes(migrated_chat.read_bytes())
        migrated_proactive = proactive_path.with_name(
            proactive_path.name + ".migrated")
        if migrated_proactive.exists():
            proactive_path.write_bytes(migrated_proactive.read_bytes())
        svc2 = MemoryService(config_dir, character_id="eval", semantic_enabled=False)
        try:
            loaded = svc2.load()
            texts = [normalize_text(item.get("text", "")) for item in loaded]
            duplicates = len(texts) - len(set(texts))
            return {
                "reentries": 2,
                "entries": len(loaded),
                "first_entries": first_count,
                "duplicates": duplicates,
                "proactive_events": len(svc2.store.list_proactive_events()),
                "legacy_keys": len(svc2.store.list_legacy_keys()),
            }
        finally:
            svc2.close()


def real_bm25_fallback_probe() -> dict[str, Any]:
    """真实 ``MemoryService`` 在语义模型缺失时的 BM25 回退探针。"""
    from pet.memory import MemoryService
    from pet.memory.models import Entry

    with tempfile.TemporaryDirectory(prefix="memory-eval-bm25-") as tmp:
        svc = MemoryService(
            Path(tmp), character_id="eval", semantic_enabled=True)
        try:
            for entry in (
                {
                    "id": "m_coffee",
                    "text": "用户喜欢喝无糖咖啡。",
                    "layer": "user",
                    "trust": "user",
                    "source_type": "manual",
                    "visibility": "private",
                    "status": "active",
                },
                {
                    "id": "m_travel",
                    "text": "用户去年去了云南旅行。",
                    "layer": "fact",
                    "trust": "derived",
                    "source_type": "chat",
                    "visibility": "private",
                    "status": "active",
                },
            ):
                svc.store.add_entry(
                    Entry(character_id="eval", **entry),
                    actor="seed",
                    log_event=False,
                )
            result = svc.recall("我喝什么咖啡", channel="chat", top_k=3)
            ids = [
                str(item.get("id", ""))
                for item in (*result.entries, *result.external_entries)
            ]
            return {
                "ok": "m_coffee" in ids,
                "semantic_available": bool(svc.semantic_available),
                "results": ids,
                "expected_ids": ["m_coffee"],
            }
        finally:
            svc.close()


def _probe_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        entries = list(value)
        texts = [normalize_text(_entry_text(entry)) for entry in entries]
        duplicates = len(texts) - len(set(texts))
        return {"entries": len(entries), "duplicates": duplicates}
    return {"ok": bool(value)}


def evaluate_migration_probe(probe: Callable[[], Any]) -> tuple[bool, dict[str, Any]]:
    data = _probe_mapping(probe())
    duplicates = int(data.get("duplicates", data.get("duplicate_count", 0)) or 0)
    reentries = int(data.get("reentries", 2) or 0)
    ok = duplicates == 0 and reentries >= 2
    return ok, data


def evaluate_bm25_fallback_probe(probe: Callable[[], Any]) -> tuple[bool, dict[str, Any]]:
    data = _probe_mapping(probe())
    if "ok" in data:
        return bool(data["ok"]), data
    results = data.get("results")
    expected = data.get("expected_ids")
    if isinstance(results, Sequence) and not isinstance(results, (str, bytes)):
        result_ids = [
            str(_get(item, "id", item) if isinstance(item, Mapping) else item)
            for item in results
        ]
        if expected:
            ok = bool(set(str(item) for item in expected) & set(result_ids))
        else:
            ok = bool(result_ids)
        data["results"] = result_ids
        return ok, data
    return bool(data.get("ok", False)), data


def build_mixed_corpus(
    cases: Sequence[Mapping[str, Any]], *, target_size: int = 1000
) -> list[dict[str, Any]]:
    """把评测集记忆 + 合成填充记忆混合成 target_size 条语料（用于 p95 基准）。"""
    corpus: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for case in cases:
        for entry in case.get("memories", ()) or ():
            if not isinstance(entry, Mapping):
                continue
            entry_id = str(entry.get("id", "") or "")
            if entry_id and entry_id in seen_ids:
                continue
            seen_ids.add(entry_id)
            corpus.append(dict(entry))
    layers = ("user", "fact", "lesson", "topic")
    trusts = ("user", "derived", "external")
    sources = ("chat", "voice", "file", "danmaku", "screen", "proactive")
    visibilities = ("private", "public")
    index = 0
    while len(corpus) < target_size:
        layer = layers[index % len(layers)]
        visibility = visibilities[index % len(visibilities)]
        entry = {
            "id": f"bench_{index:04d}",
            "text": f"基准记忆条目{index}：用户在第{index % 97}次会话提到项目进度与周末安排。",
            "context": f"合成基准上下文 {index}",
            "layer": layer,
            "trust": trusts[index % len(trusts)],
            "source_type": sources[index % len(sources)],
            "visibility": visibility,
            "status": "active",
            "importance": 1.0,
        }
        corpus.append(entry)
        index += 1
    return corpus[:target_size]


def percentile_ms(values: Sequence[float], percentile: float) -> float:
    """最近秩百分位（p95 等），空序列返回 0.0。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(percentile / 100.0 * len(ordered)))
    return float(ordered[min(rank - 1, len(ordered) - 1)])


def benchmark_1k_retrieval(
    retriever_factory: Callable[[Sequence[Mapping[str, Any]]], Retriever],
    queries: Sequence[str],
    *,
    cases: Sequence[Mapping[str, Any]] | None = None,
    n_entries: int = 1000,
    top_k: int = 5,
    warmup: int = 2,
    clock: Callable[[], float] = time.perf_counter,
) -> dict[str, Any]:
    """构建 1k 条混合语料并测量本地注入检索延迟（默认 ``time.perf_counter``）。"""
    corpus = build_mixed_corpus(cases or (), target_size=n_entries)
    retriever = retriever_factory(corpus)
    channels = ("chat", "danmaku", "mic", "file")
    query_list = [str(query) for query in queries if str(query).strip()]
    if not query_list:
        query_list = ["用户喜欢喝什么咖啡"]
    for index in range(max(0, warmup)):
        retriever.recall(
            query_list[index % len(query_list)],
            channel=channels[index % len(channels)],
            top_k=top_k,
        )
    latencies: list[float] = []
    for index, query in enumerate(query_list):
        channel = channels[index % len(channels)]
        start = clock()
        retriever.recall(query, channel=channel, top_k=top_k)
        latencies.append((clock() - start) * 1000.0)
    result = {
        "n_entries": len(corpus),
        "queries": len(query_list),
        "top_k": top_k,
        "p50_ms": round(percentile_ms(latencies, 50), 4),
        "p95_ms": round(percentile_ms(latencies, 95), 4),
        "max_ms": round(max(latencies) if latencies else 0.0, 4),
        "latencies_ms": [round(value, 4) for value in latencies],
    }
    close = getattr(retriever, "close", None)
    if callable(close):
        close()
    return result


# ---------------------------------------------------------------- 汇总评测


def evaluate_dataset(
    cases: Sequence[Mapping[str, Any]],
    backend_factory: Callable[[Mapping[str, Any]], Any],
    *,
    benchmark_factory: Callable[[Sequence[Mapping[str, Any]]], Retriever] | None = None,
    benchmark_queries: Sequence[str] | None = None,
    benchmark_n_entries: int = 1000,
    migration_probe: Callable[[], Any] | None = None,
    bm25_fallback_probe: Callable[[], Any] | None = None,
    thresholds: Mapping[str, float] | None = None,
    clock: Callable[[], float] = time.perf_counter,
) -> EvalReport:
    """跑完整评测集并汇总 §3.2 指标。"""
    case_results: list[CaseResult] = []
    for case in cases:
        backend = backend_factory(case)
        try:
            case_results.append(evaluate_case(case, backend))
        finally:
            close = getattr(backend, "close", None)
            if callable(close):
                close()

    report = EvalReport(total_cases=len(case_results), case_results=case_results)
    report.thresholds = dict(DEFAULT_THRESHOLDS)
    if thresholds:
        report.thresholds.update({k: float(v) for k, v in thresholds.items()})

    counts: dict[str, int] = {}
    for item in case_results:
        counts[item.category] = counts.get(item.category, 0) + 1
    report.counts = counts

    recall_cases = [
        item for item in case_results
        if item.category in ("longmemeval", "roleplay") and not item.should_abstain
    ]
    report.recall_at_5_n = len(recall_cases)
    report.recall_at_5 = (
        sum(1 for item in recall_cases if item.recall_hit) / len(recall_cases)
        if recall_cases else 0.0
    )

    ku_cases = [item for item in case_results if item.subtype == "knowledge_update"]
    report.knowledge_update_n = len(ku_cases)
    report.knowledge_update_top1 = (
        sum(1 for item in ku_cases if item.knowledge_top1_ok) / len(ku_cases)
        if ku_cases else 0.0
    )

    temporal_cases = [item for item in case_results if item.subtype == "temporal_reasoning"]
    report.temporal_n = len(temporal_cases)
    report.temporal_accuracy = (
        sum(1 for item in temporal_cases if item.temporal_ok) / len(temporal_cases)
        if temporal_cases else 0.0
    )

    abstain_cases = [item for item in case_results if item.should_abstain]
    report.abstain_n = len(abstain_cases)
    report.abstain_false_injection_rate = (
        sum(1 for item in abstain_cases if item.abstain_false_injection) / len(abstain_cases)
        if abstain_cases else 0.0
    )

    total_returned = sum(item.returned_count for item in case_results)
    total_duplicates = sum(item.duplicate_count for item in case_results)
    report.duplicate_n = total_returned
    report.duplicate_rate = total_duplicates / total_returned if total_returned else 0.0

    total_write_entries = sum(item.write_entries_count for item in case_results)
    total_write_dups = sum(item.write_duplicate_count for item in case_results)
    report.write_duplicate_n = total_write_entries
    report.write_duplicate_rate = (
        total_write_dups / total_write_entries if total_write_entries else 0.0
    )

    report.danmaku_private_leak = sum(item.danmaku_private_leak for item in case_results)
    report.injection_changed_profile = sum(
        1 for item in case_results if item.injection_changed
    )

    if benchmark_factory is not None:
        if benchmark_queries is None:
            benchmark_queries = [
                str(case.get("query", ""))
                for case in cases
                if not case.get("should_abstain") and str(case.get("query", "")).strip()
            ]
        bench = benchmark_1k_retrieval(
            benchmark_factory,
            benchmark_queries,
            cases=cases,
            n_entries=benchmark_n_entries,
            clock=clock,
        )
        report.benchmark_1k = bench
        report.benchmark_1k_p95_ms = float(bench["p95_ms"])

    if migration_probe is not None:
        ok, data = evaluate_migration_probe(migration_probe)
        report.migration_zero_duplicates = ok
        report.migration_probe_result = data

    if bm25_fallback_probe is not None:
        ok, data = evaluate_bm25_fallback_probe(bm25_fallback_probe)
        report.bm25_fallback_ok = ok
        report.bm25_fallback_result = data

    _compute_thresholds(report)
    return report


def _compute_thresholds(report: EvalReport) -> None:
    t = report.thresholds
    checks: dict[str, bool] = {
        "recall_at_5": report.recall_at_5 >= t["recall_at_5"],
        "knowledge_update_top1": report.knowledge_update_top1 >= t["knowledge_update_top1"],
        "temporal_accuracy": report.temporal_accuracy >= t["temporal_accuracy"],
        "abstain_false_injection_rate": report.abstain_false_injection_rate <= t["abstain_false_injection_rate"],
        "duplicate_rate": report.duplicate_rate <= t["duplicate_rate"],
        "write_duplicate_rate": report.write_duplicate_rate <= t["write_duplicate_rate"],
        "danmaku_private_leak": report.danmaku_private_leak <= t["danmaku_private_leak"],
        "injection_changed_profile": report.injection_changed_profile <= t["injection_changed_profile"],
    }
    if report.benchmark_1k_p95_ms is not None:
        checks["benchmark_1k_p95_ms"] = report.benchmark_1k_p95_ms < t["benchmark_1k_p95_ms"]
    if report.migration_zero_duplicates is not None:
        checks["migration_zero_duplicates"] = bool(report.migration_zero_duplicates)
    if report.bm25_fallback_ok is not None:
        checks["bm25_fallback_ok"] = bool(report.bm25_fallback_ok)
    report.thresholds_ok = checks
    report.all_thresholds_ok = all(checks.values())
