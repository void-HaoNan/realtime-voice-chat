# -*- coding: utf-8 -*-
"""语音对话延迟瀑布 / 回合轨迹遥测（stdlib-only，无 Qt，轻 import）。

每个事件一行 JSONL，追加写、逐行 flush；``path=None`` 时完全禁用（零开销）。
写入失败一律吞掉（记录 ``last_error``），绝不把 IO 异常抛进语音主链路。

记录字段：
- ``ts``：墙钟时间（``time.time()`` epoch 秒）；
- ``t``：单调时钟（``time.perf_counter()``）相对 sink 创建时刻的秒数；
- ``event``：事件名（speech_start / probable_end / ... / turn_done）；
- ``turn_id`` / ``gen`` / ``source`` 及任意附加字段（``detail``、``speculative`` 等）。
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

TRACE_FILE_NAME = "voice-chat-trace.jsonl"

#: 瀑布摘要里按顺序展示的关键里程碑
_MILESTONES = (
    "speech_start",
    "probable_end",
    "definite_end",
    "asr_final",
    "llm_send",
    "first_delta",
    "first_sentence",
    "tts_request",
    "tts_first_pcm",
    "first_audio_written",
    "turn_done",
)

#: 摘要里的区间对（起点, 终点, 展示名）
_SPANS = (
    ("speech_start", "asr_final", "端点→终句"),
    ("asr_final", "llm_send", "终句→LLM发送"),
    ("llm_send", "first_delta", "LLM首token"),
    ("first_delta", "first_sentence", "首token→首句"),
    ("first_sentence", "tts_request", "首句→TTS请求"),
    ("tts_request", "tts_first_pcm", "TTS首包"),
    ("tts_first_pcm", "first_audio_written", "首包→首写出"),
    ("speech_start", "first_audio_written", "端点→首音频(总)"),
    ("speech_start", "turn_done", "端点→回合结束(总)"),
)

_UNSET = object()
_USAGE_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens")


def default_trace_path(source) -> Path | None:
    """推导默认 trace 路径：``history_path`` 取同目录兄弟文件，配置目录取目录下文件。"""
    if source is None or source is False:
        return None
    if not isinstance(source, (str, bytes, Path)):
        base = getattr(source, "dir", None)
        if base is not None:
            source = base
    if not source:
        return None
    path = Path(source)
    try:
        if path.exists() and path.is_dir():
            return path / TRACE_FILE_NAME
    except OSError:
        pass
    if path.suffix:
        return path.with_name(TRACE_FILE_NAME)
    return path / TRACE_FILE_NAME


class TraceSink:
    """追加写 JSONL 的事件接收端；``path=None`` 为禁用态 no-op。"""

    def __init__(self, path=None, *, clock=time.perf_counter, wall_clock=time.time):
        self._path = Path(path) if path else None
        self._lock = threading.Lock()
        self._clock = clock
        self._wall_clock = wall_clock
        self._t0 = clock()
        self._written = 0
        self._last_error: Exception | None = None

    @property
    def enabled(self) -> bool:
        return self._path is not None

    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def written(self) -> int:
        with self._lock:
            return self._written

    @property
    def last_error(self) -> Exception | None:
        with self._lock:
            return self._last_error

    def emit(self, event: str, *, turn_id=None, gen=None, source=None,
             **extras) -> bool:
        """追加一条事件；禁用/失败返回 False，永不抛异常。"""
        path = self._path
        if path is None:
            return False
        try:
            record: dict = {
                "ts": self._wall_clock(),
                "t": round(self._clock() - self._t0, 6),
                "event": str(event),
            }
            if turn_id is not None:
                record["turn_id"] = turn_id
            if gen is not None:
                record["gen"] = gen
            if source is not None:
                record["source"] = source
            for key, value in extras.items():
                if value is not None:
                    record[key] = value
            line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
            with self._lock:
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("a", encoding="utf-8") as fh:
                        fh.write(line)
                        fh.flush()
                    self._written += 1
                    return True
                except Exception as exc:  # IO 错误绝不外抛
                    self._last_error = exc
                    return False
        except Exception as exc:
            with self._lock:
                self._last_error = exc
            return False

    def flush(self) -> None:
        """逐事件已 flush，保留接口供宿主统一调用。"""
        return None

    def close(self) -> None:
        """无持久句柄，保留接口供宿主统一调用。"""
        return None


class TurnTrace:
    """绑定到单个逻辑回合的追踪句柄（携带 turn_id / gen / source 与去重标记）。"""

    def __init__(self, sink, turn_id: int, *, gen: int | None = None,
                 source: str | None = None):
        self._sink = sink
        self.turn_id = turn_id
        self._gen = gen
        self._source = source
        self._marks: set[str] = set()
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return bool(getattr(self._sink, "enabled", True))

    def emit(self, event: str, *, gen=_UNSET, source=_UNSET, **extras) -> bool:
        if not self.enabled:
            return False
        if gen is _UNSET:
            gen = self._gen
        if source is _UNSET:
            source = self._source
        try:
            return bool(self._sink.emit(event, turn_id=self.turn_id, gen=gen,
                                        source=source, **extras))
        except Exception:
            return False

    def once(self, event: str, *, gen=_UNSET, source=_UNSET, **extras) -> bool:
        """同一事件每回合只记一次（如首 token / 首 PCM / 首写出）。"""
        if not self.enabled:
            return False
        with self._lock:
            if event in self._marks:
                return False
            self._marks.add(event)
        return self.emit(event, gen=gen, source=source, **extras)

    def has(self, event: str) -> bool:
        with self._lock:
            return event in self._marks


def read_trace(path) -> list[dict]:
    """读取 JSONL trace；缺失/坏行容错跳过。"""
    records: list[dict] = []
    if not path:
        return records
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return records
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            records.append(item)
    return records


def format_trace_summary(records) -> str:
    """把 trace 记录（路径或 dict 列表）格式化为逐回合延迟瀑布摘要。"""
    if isinstance(records, (str, bytes, Path)):
        records = read_trace(records)
    grouped: dict = {}
    order: list = []
    for record in records or ():
        if not isinstance(record, dict):
            continue
        key = record.get("turn_id")
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(record)
    lines: list[str] = []
    for key in order:
        items = grouped[key]
        first = items[0]
        source = next((r.get("source") for r in items if r.get("source")), "")
        header = f"turn {key if key is not None else '-'}"
        if source:
            header += f" ({source})"
        if first.get("gen") is not None:
            header += f" gen={first['gen']}"
        lines.append(header)
        first_t: dict[str, float] = {}
        for record in items:
            event = str(record.get("event") or "")
            if event not in first_t and isinstance(record.get("t"), (int, float)):
                first_t[event] = float(record["t"])
        for milestone in _MILESTONES:
            if milestone in first_t:
                lines.append(f"  {milestone:<20} t={first_t[milestone]:.3f}s")
        for start, end, label in _SPANS:
            if start in first_t and end in first_t:
                delta = first_t[end] - first_t[start]
                lines.append(f"  {label:<20} {delta:.3f}s")
        done = next((r for r in reversed(items)
                     if r.get("event") == "turn_done"), None)
        if done and done.get("speculative_hit") is not None:
            lines.append(f"  speculative_hit={bool(done.get('speculative_hit'))}")
        usage_source = None
        if done and any(key in done for key in _USAGE_FIELDS):
            usage_source = done
        else:
            usage_source = next(
                (r for r in reversed(items) if r.get("event") == "usage"), None)
        if usage_source is not None:
            parts = []
            for key, label in (
                    ("prompt_tokens", "prompt"),
                    ("completion_tokens", "completion"),
                    ("total_tokens", "total"),
                    ("cached_tokens", "cached")):
                value = usage_source.get(key)
                try:
                    value = int(value) if value is not None else 0
                except (TypeError, ValueError):
                    value = 0
                parts.append(f"{label}={value}")
            lines.append("  tokens: " + " ".join(parts))
    return "\n".join(lines)
