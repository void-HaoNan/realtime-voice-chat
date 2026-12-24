# -*- coding: utf-8 -*-
"""语音对话上下文持久化（C7/§13）：自有 JSON 而非 SessionStore。

裁定：语音上下文是单一滚动窗口 ``{history, updated_at}``，没有角色/提供商/
会话列表等 ChatSession 结构；会话文件目录按 character_id 分目录、还带跨窗口
读改写锁与列表扫描，套用只为存 4 个键的窗口反而引入模型依赖（``pet.chat``
顶层轻 import 红线）和无关语义。故自有 ``voice-chat-context.json``：
- 原子写：临时文件 + fsync + os.replace（Windows 瞬时占用带退避重试）；
- 读取容错：缺失/损坏/结构不对一律返回空历史，不抛；
- 窗口裁剪：加载时按 ``context_turns``/``context_chars`` 成对裁到预算；
- 异步写：``HistoryWriter`` 单后台线程合并最新快照，提交侧只复制快照，
  不阻塞编排主线程；``flush`` 供停服/测试等确定性落盘。
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

CONTEXT_FILE_NAME = "voice-chat-context.json"

#: Windows 上杀软/索引服务短暂占用目标文件（WinError 5/32）：有界退避重试，
#: 与 ``pet.chat.session_store._replace_with_retry`` 同口径。
_REPLACE_RETRY_DELAYS = (0.05, 0.1, 0.2, 0.4, 0.8)


#: 历史条目可携带的扩展字段（落盘/裁剪保留；渲染时只读不改存储）
_EXTRA_FIELDS = ("source", "trust", "created_at", "label")


class HistoryEntry(dict):
    """上下文历史条目：``role/content`` + 可选 ``source``/``trust``/``created_at``/``label``。

    与不带扩展字段的等价 dict 相等——旧契约断言与窗口裁剪语义不变；
    ``_sanitize`` 保留已知扩展字段（类型安全），未知键丢弃。
    """

    def __init__(self, role: str, content: str, source: str | None = None,
                 trust: str | None = None, created_at: float | None = None,
                 label: str | None = None):
        super().__init__(role=role, content=content)
        if source is not None:
            self["source"] = source
        if trust is not None:
            self["trust"] = trust
        if created_at is not None:
            self["created_at"] = created_at
        if label is not None:
            self["label"] = label

    def __eq__(self, other):
        if isinstance(other, dict):
            extra = [k for k in _EXTRA_FIELDS if k in self and k not in other]
            if extra:
                base = {k: v for k, v in self.items() if k not in extra}
                return dict.__eq__(base, other)
        return dict.__eq__(self, other)

    def __ne__(self, other):
        eq = self.__eq__(other)
        if eq is NotImplemented:
            return NotImplemented
        return not eq

    __hash__ = None


def context_file_path(config) -> Path | None:
    """配置目录下的上下文文件路径；配置没有目录（纯测试桩）返回 None。"""
    base = getattr(config, "dir", None)
    if not base:
        return None
    return Path(base) / CONTEXT_FILE_NAME


def _sanitize(history) -> list[dict]:
    clean: list[dict] = []
    if not isinstance(history, (list, tuple)):
        return clean
    for item in history:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str):
            continue
        entry = {"role": role, "content": content}
        source = item.get("source")
        if isinstance(source, str) and source:
            entry["source"] = source
        trust = item.get("trust")
        if isinstance(trust, str) and trust:
            entry["trust"] = trust
        created_at = item.get("created_at")
        if isinstance(created_at, (int, float)) and not isinstance(created_at, bool):
            entry["created_at"] = float(created_at)
        label = item.get("label")
        if isinstance(label, str) and label:
            entry["label"] = label
        clean.append(entry)
    return clean


def trim_history(history, max_turns: int, max_chars: int) -> list[dict]:
    """成对删除最旧消息直到满足轮数/字数预算（与编排层窗口口径一致）。

    最新一对消息永不丢弃：仅剩一对/单条仍超预算时按预算尾保留截断内容。
    """
    out = _sanitize(history)
    max_messages = max(0, int(max_turns)) * 2
    budget = max(0, int(max_chars))
    if max_messages == 0:
        return []
    while len(out) > max_messages:
        if len(out) >= 2:
            del out[:2]
        else:
            return []
    if budget <= 0:
        return []
    while len(out) >= 4 and sum(len(m["content"]) for m in out) > budget:
        del out[:2]
    total = sum(len(m["content"]) for m in out)
    if total > budget and out:
        count = len(out)
        base = budget // count
        extra = budget % count
        allocs = [base] * count
        for i in range(extra):
            allocs[count - 1 - i] += 1
        trimmed_items = []
        for item, alloc in zip(out, allocs):
            content = item["content"]
            trimmed_items.append({**item, "content": content[-alloc:] if alloc > 0 else ""})
        out = trimmed_items
    return out


def serialize_history(history) -> bytes:
    payload = {
        "history": _sanitize(history),
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


def _replace_with_retry(temp: Path, path: Path) -> None:
    for delay in _REPLACE_RETRY_DELAYS:
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            time.sleep(delay)
    os.replace(temp, path)


def _fsync_dir(folder: Path) -> None:
    if os.name == "nt":
        return
    fd = os.open(str(folder), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_history(path, history) -> None:
    """原子写上下文快照：tmp + fsync + os.replace + 清理临时文件。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = serialize_history(history)
    temp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{threading.get_ident():x}")
    try:
        with temp.open("wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        _replace_with_retry(temp, path)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
    _fsync_dir(path.parent)


def load_history(path, *, max_turns: int, max_chars: int) -> list[dict]:
    """读取并按窗口预算裁剪；缺失/损坏/结构异常返回空列表。"""
    if path is None:
        return []
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return []
    if not isinstance(data, dict):
        return []
    return trim_history(data.get("history"), max_turns, max_chars)


def clear_history_file(path) -> bool:
    """删除已保存的上下文（设置页按钮用）；不存在也算成功，失败返回 False。"""
    if path is None:
        return False
    try:
        Path(path).unlink(missing_ok=True)
        return True
    except OSError:
        return False


class HistoryWriter:
    """单后台线程异步写盘：同路径合并最新快照，提交不阻塞调用方。"""

    def __init__(self, path, *, log=None):
        self.path = Path(path)
        self._log = log or (lambda _message: None)
        self._cond = threading.Condition()
        self._seq = 0
        self._done_seq = 0
        self._pending: tuple[int, list[dict]] | None = None
        self._closed = False
        self._last_error: Exception | None = None
        self._thread: threading.Thread | None = None

    @property
    def last_error(self) -> Exception | None:
        with self._cond:
            return self._last_error

    def submit(self, history) -> bool:
        snapshot = _sanitize(history)
        with self._cond:
            if self._closed:
                return False
            self._seq += 1
            self._pending = (self._seq, snapshot)
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._loop, name="voice-context-writer", daemon=True)
                self._thread.start()
            self._cond.notify_all()
            return True

    def _loop(self) -> None:
        while True:
            with self._cond:
                while self._pending is None and not self._closed:
                    self._cond.wait()
                if self._pending is None and self._closed:
                    return
                seq, history = self._pending
                self._pending = None
            error: Exception | None = None
            try:
                write_history(self.path, history)
            except Exception as exc:
                error = exc
                self._log(f"[voice] 上下文落盘失败：{exc}")
            finally:
                with self._cond:
                    if seq > self._done_seq:
                        self._done_seq = seq
                    self._last_error = error
                    self._cond.notify_all()

    def flush(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + float(timeout)
        with self._cond:
            target = self._seq
            while self._done_seq < target:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(remaining)
            return self._last_error is None

    def close(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + float(timeout)
        with self._cond:
            self._closed = True
            self._cond.notify_all()
            thread = self._thread
        remaining = max(0.0, deadline - time.monotonic())
        ok = self.flush(timeout=remaining)
        if thread is not None and thread is not threading.current_thread():
            remaining = max(0.0, deadline - time.monotonic())
            thread.join(timeout=remaining)
            if thread.is_alive():
                return False
        return ok
