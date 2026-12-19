# -*- coding: utf-8 -*-
"""主动识屏记忆的 SQLite 跨进程行为。

旧 JSON ``ProactiveMemory`` 已删除；主动识屏记忆改由 ``ScreenMemorySink`` 写入
``<config.dir>/memory.db``（SQLite WAL + BEGIN IMMEDIATE）。本文件用**真子进程**
验证新实现的产品路径（主进程后台识屏 record 与独立设置页 clear 共享同一 DB）：

- 两个进程并发写唯一记录不丢写；
- 独立进程清空后条目与 ``proactive_events`` 均消失；
- 旧 ``proactive_screen_memory.json`` 只做一次性迁移，之后不再生成。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from pet.config import Config
from pet.memory import MemoryService
from pet.memory.sinks import ScreenMemorySink, clear_proactive_memory

REPO = str(Path(__file__).resolve().parent.parent)
WAIT = 60.0

_CHILD = r"""
import os, sys
from pathlib import Path
sys.path.insert(0, os.environ["PM_REPO"])
from pet.memory.sinks import ScreenMemorySink, clear_proactive_memory

class Cfg:
    def __init__(self, d):
        self.dir = Path(d)
        self.instance_id = ""
    def get(self, key, default=None):
        if key == "character":
            return "shenshen"
        if key == "memory_semantic_enabled":
            return False
        return default

cfg = Cfg(os.environ["PM_DIR"])
mode = os.environ["PM_MODE"]
if mode == "write":
    sink = ScreenMemorySink(cfg, source_type="proactive")
    n = int(os.environ.get("PM_COUNT", "10"))
    for i in range(n):
        sink.record("p%d-%d.exe" % (os.getpid(), i), "t", "上网")
    sink.close()
    print("DONE", flush=True)
elif mode == "clear":
    ok = clear_proactive_memory(cfg)
    print("CLEARED" if ok else "CLEAR-FAILED", flush=True)
    sys.exit(0 if ok else 3)
"""


def _child_env(config_dir: Path, mode: str, count: int = 10) -> dict:
    env = dict(os.environ)
    env.update({
        "QT_QPA_PLATFORM": "offscreen",
        "PM_REPO": REPO,
        "PM_DIR": str(config_dir),
        "PM_MODE": mode,
        "PM_COUNT": str(count),
    })
    return env


def _run_child(config_dir: Path, mode: str, count: int = 10) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", _CHILD],
        env=_child_env(config_dir, mode, count),
        capture_output=True,
        text=True,
        timeout=WAIT,
    )


def _entries(config_dir: Path) -> list[dict]:
    service = MemoryService.for_config(
        type("Cfg", (), {"dir": config_dir, "instance_id": ""})(),
        character_id="shenshen",
        channel="screen",
        semantic_enabled=False,
    )
    try:
        return service.load()
    finally:
        service.close()


# ---------------------------------------------------------------- 真并发不丢写
def test_two_processes_unique_records_all_kept(tmp_path):
    """两个真进程各写 10 条唯一屏幕记录 → 20 条必须一条不少。"""
    config = Config(base=tmp_path)
    count = 10
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", _CHILD],
            env=_child_env(config.dir, "write", count),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    outs = [proc.communicate(timeout=WAIT) for proc in procs]
    codes = [proc.returncode for proc in procs]
    assert codes == [0, 0], f"子进程异常退出 {codes} {[o[1][:300] for o in outs]}"

    entries = _entries(config.dir)
    names = sorted(
        str((item.get("meta") or {}).get("process") or "")
        for item in entries
    )
    assert len(names) == 2 * count, f"跨进程丢写：实得 {len(names)}/{2 * count}"
    assert len(set(names)) == 2 * count, "记录被覆盖（非唯一）"
    assert not (config.dir / "proactive_screen_memory.json").exists(), \
        "新实现不得生成旧 JSON 记忆文件"


# ---------------------------------------------------------------- 独立进程清空
def test_clear_in_separate_process_removes_entries_and_events(tmp_path):
    config = Config(base=tmp_path)
    sink = ScreenMemorySink(config, source_type="proactive")
    try:
        sink.record("A.exe", "", "上网")
    finally:
        sink.close()
    service = MemoryService.for_config(
        config, character_id="shenshen", channel="screen", semantic_enabled=False
    )
    try:
        service.store.add_proactive_event(1.0, process="old.exe", activity="上网")
        assert len(service.load()) == 1
        assert len(service.store.list_proactive_events()) == 1
    finally:
        service.close()

    result = _run_child(config.dir, "clear")
    assert result.returncode == 0, result.stderr
    assert "CLEARED" in result.stdout

    verify = MemoryService.for_config(
        config, character_id="shenshen", channel="screen", semantic_enabled=False
    )
    try:
        assert verify.load() == []
        assert verify.store.list_proactive_events() == []
    finally:
        verify.close()


# ---------------------------------------------------------------- 旧 JSON 一次性迁移
def test_legacy_json_migrates_once_and_is_not_recreated(tmp_path):
    config = Config(base=tmp_path)
    legacy = config.dir / "proactive_screen_memory.json"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text(
        json.dumps({"entries": [
            {"ts": 1.0, "process": "old.exe", "activity": "上网"},
        ]}, ensure_ascii=False),
        encoding="utf-8",
    )

    service = MemoryService.for_config(
        config, character_id="shenshen", channel="screen", semantic_enabled=False
    )
    try:
        assert len(service.store.list_proactive_events()) == 1
    finally:
        service.close()
    assert not legacy.exists(), "迁移成功后旧 JSON 应改名为 .migrated"
    assert (config.dir / "proactive_screen_memory.json.migrated").exists()

    sink = ScreenMemorySink(config, source_type="proactive")
    try:
        sink.record("A.exe", "", "写代码")
    finally:
        sink.close()
    assert not legacy.exists(), "新写入不得重新生成旧 JSON 文件"

    assert clear_proactive_memory(config) is True
    verify = MemoryService.for_config(
        config, character_id="shenshen", channel="screen", semantic_enabled=False
    )
    try:
        assert verify.store.list_proactive_events() == []
        assert verify.load() == []
    finally:
        verify.close()
