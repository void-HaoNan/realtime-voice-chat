# -*- coding: utf-8 -*-
"""sleep-time 记忆整理调度测试（纯逻辑注入 clock/spawn + AppShell 退出收口）。"""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta, timezone

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from pet.memory.consolidate import ConsolidateResult
from pet.memory.scheduler import (
    IDLE_SECONDS,
    MemoryScheduler,
    build_chat_llm_call,
    scheduler_enabled,
)

NOW = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)


class _Clock:
    def __init__(self, start: datetime = NOW) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        delta = seconds if isinstance(seconds, timedelta) else timedelta(seconds=seconds)
        self.now = self.now + delta


class _FakeService:
    def __init__(self) -> None:
        self.calls: list = []
        self.flush_calls = 0
        self.close_calls = 0
        self.error: Exception | None = None
        self.started: threading.Event | None = None
        self.release: threading.Event | None = None
        self.result = ConsolidateResult(scanned=1, changed=False)

    def consolidate(self, llm_call=None):
        self.calls.append(llm_call)
        if self.started is not None:
            self.started.set()
        if self.release is not None:
            self.release.wait(5.0)
        if self.error is not None:
            raise self.error
        return self.result

    def flush(self):
        self.flush_calls += 1

    def close(self):
        self.close_calls += 1


def _config(tmp_path, **overrides):
    data = {
        "dir": tmp_path,
        "instance_id": "",
        "chat_memory_enabled": True,
        "chat_memory_auto_extract": True,
    }
    data.update(overrides)
    return data


def _sync_spawn(fn):
    fn()
    return None


# ---------------------------------------------------------------- 开关
@pytest.mark.parametrize(
    "overrides",
    [
        {"chat_memory_enabled": False},
        {"chat_memory_auto_extract": False},
    ],
)
def test_switches_off_never_trigger(tmp_path, overrides):
    clock = _Clock()
    service = _FakeService()
    scheduler = MemoryScheduler(
        _config(tmp_path, **overrides),
        memory_service=service,
        clock=clock,
        spawn=_sync_spawn,
    )
    assert scheduler_enabled(_config(tmp_path, **overrides)) is False
    assert scheduler.start() is False
    clock.advance(IDLE_SECONDS + 1)
    assert scheduler.tick() is False
    assert scheduler.request("manual") is False
    assert scheduler.request("manual", force=True) is False
    assert service.calls == []
    assert scheduler.runs == 0


# ---------------------------------------------------------------- 空闲 10 分钟
def test_idle_10min_triggers_and_activity_resets(tmp_path):
    clock = _Clock()
    service = _FakeService()
    scheduler = MemoryScheduler(
        _config(tmp_path),
        memory_service=service,
        clock=clock,
        spawn=_sync_spawn,
    )
    scheduler.note_activity()
    clock.advance(IDLE_SECONDS - 1)
    assert scheduler.tick() is False
    assert service.calls == []

    # 活动重置空闲计时
    scheduler.note_activity()
    clock.advance(IDLE_SECONDS - 1)
    assert scheduler.tick() is False
    clock.advance(1)
    assert scheduler.tick() is True
    assert len(service.calls) == 1

    # 当天已整理，再次空闲不再触发（每日最多一次）
    clock.advance(IDLE_SECONDS)
    assert scheduler.tick() is False
    assert len(service.calls) == 1


def test_idle_seconds_can_be_injected_by_host(tmp_path):
    clock = _Clock()
    service = _FakeService()
    scheduler = MemoryScheduler(
        _config(tmp_path),
        memory_service=service,
        clock=clock,
        spawn=_sync_spawn,
    )
    assert scheduler.tick(idle_seconds=IDLE_SECONDS - 1) is False
    assert scheduler.tick(idle_seconds=IDLE_SECONDS) is True
    assert len(service.calls) == 1


# ---------------------------------------------------------------- 每日一次
def test_startup_runs_daily_once_and_persists_across_restart(tmp_path):
    clock = _Clock()
    service = _FakeService()
    config = _config(tmp_path)
    scheduler = MemoryScheduler(
        config, memory_service=service, clock=clock, spawn=_sync_spawn)
    assert scheduler.start() is True
    assert len(service.calls) == 1
    assert scheduler.last_run_date == "2026-12-19"
    assert scheduler.state_path is not None and scheduler.state_path.exists()

    # 同一实例重复 start / 手动请求都被每日闸挡住
    assert scheduler.start() is False
    assert scheduler.request("manual") is False
    assert len(service.calls) == 1

    # 重启后同一天仍不重复整理
    service2 = _FakeService()
    restarted = MemoryScheduler(
        config, memory_service=service2, clock=clock, spawn=_sync_spawn)
    assert restarted.start() is False
    assert restarted.request("manual") is False
    assert service2.calls == []

    # 次日恢复可运行
    clock.advance(timedelta(days=1))
    assert restarted.request("manual") is True
    assert len(service2.calls) == 1


# ---------------------------------------------------------------- 单飞防重入
def test_single_flight_blocks_concurrent_requests(tmp_path):
    clock = _Clock()
    service = _FakeService()
    started = threading.Event()
    release = threading.Event()
    service.started = started
    service.release = release
    config = _config(tmp_path)
    scheduler = MemoryScheduler(
        config, memory_service=service, clock=clock)
    other = MemoryScheduler(
        config, memory_service=service, clock=clock)
    try:
        assert scheduler.request("manual", force=True) is True
        assert started.wait(2.0)
        assert scheduler.request("manual", force=True) is False
        assert other.request("manual", force=True) is False
        assert len(service.calls) == 1
        release.set()
        assert scheduler.wait(2.0)
        # 完成后可再次单飞执行
        assert scheduler.request("manual", force=True) is True
        assert scheduler.wait(2.0)
        assert len(service.calls) == 2
    finally:
        release.set()
        scheduler.wait(2.0)


# ---------------------------------------------------------------- 异常静默
def test_consolidate_failure_is_silent(tmp_path):
    clock = _Clock()
    service = _FakeService()
    service.error = RuntimeError("boom")
    scheduler = MemoryScheduler(
        _config(tmp_path),
        memory_service=service,
        clock=clock,
        spawn=_sync_spawn,
    )
    assert scheduler.request("manual") is True
    assert scheduler.last_error == "boom"
    assert scheduler.running is False
    assert scheduler.request("manual", force=True) is True
    assert len(service.calls) == 2


def test_llm_factory_failure_falls_back_to_local_only(tmp_path):
    clock = _Clock()
    service = _FakeService()

    def broken_factory():
        raise RuntimeError("provider unavailable")

    scheduler = MemoryScheduler(
        _config(tmp_path),
        memory_service=service,
        llm_call_factory=broken_factory,
        clock=clock,
        spawn=_sync_spawn,
    )
    assert scheduler.request("manual") is True
    assert service.calls == [None]

    def llm(messages):
        return "[]"

    service2 = _FakeService()
    scheduler2 = MemoryScheduler(
        _config(tmp_path / "other"),
        memory_service=service2,
        llm_call_factory=lambda: llm,
        clock=clock,
        spawn=_sync_spawn,
    )
    assert scheduler2.request("manual") is True
    assert service2.calls == [llm]


def test_service_factory_failure_is_silent(tmp_path):
    clock = _Clock()
    scheduler = MemoryScheduler(
        _config(tmp_path),
        memory_service_factory=lambda: (_ for _ in ()).throw(RuntimeError("db down")),
        clock=clock,
        spawn=_sync_spawn,
    )
    assert scheduler.request("manual") is True
    assert "db down" in scheduler.last_error
    assert scheduler.running is False


def test_factory_owned_service_is_closed_after_run(tmp_path):
    clock = _Clock()
    service = _FakeService()
    scheduler = MemoryScheduler(
        _config(tmp_path),
        memory_service_factory=lambda: service,
        clock=clock,
        spawn=_sync_spawn,
    )
    assert scheduler.request("manual") is True
    assert service.close_calls == 1


# ---------------------------------------------------------------- 退出收口
def test_shutdown_stops_timer_flushes_and_bounds_wait(tmp_path):
    clock = _Clock()
    service = _FakeService()
    started = threading.Event()
    release = threading.Event()
    service.started = started
    service.release = release
    timer_stops = []
    scheduler = MemoryScheduler(
        _config(tmp_path),
        memory_service=service,
        clock=clock,
        timer_stop=lambda: timer_stops.append("stop"),
    )
    try:
        assert scheduler.request("manual") is True
        assert started.wait(2.0)
        began = time.perf_counter()
        assert scheduler.shutdown(timeout=0.3) is True
        elapsed = time.perf_counter() - began
        assert elapsed < 0.8, f"退出收口超时不受控: {elapsed:.3f}s"
        assert timer_stops == ["stop"]
        assert service.flush_calls == 1
        assert scheduler.closed is True
        assert scheduler.request("manual", force=True) is False
    finally:
        release.set()
        scheduler.wait(2.0)


def test_shutdown_without_worker_flushes_factory_service(tmp_path):
    clock = _Clock()
    services = []

    def factory():
        service = _FakeService()
        services.append(service)
        return service

    scheduler = MemoryScheduler(
        _config(tmp_path),
        memory_service_factory=factory,
        clock=clock,
        spawn=_sync_spawn,
    )
    assert scheduler.shutdown(timeout=0.5) is True
    assert len(services) == 1
    assert services[0].flush_calls == 1
    assert services[0].close_calls == 1


def test_scheduler_dedupes_real_memory_service(tmp_path):
    from pet.memory.service import MemoryService

    clock = _Clock()
    service = MemoryService(
        tmp_path / "memory.db",
        character_id="c1",
        semantic_enabled=False,
        clock=lambda: clock.now.isoformat(),
    )
    try:
        first = service.apply_ops(
            [{"op": "ADD", "text": "我喜欢吃苹果和香蕉呀", "layer": "fact",
              "evidence": ["chat:1"]}],
            source_type="extract", trust="derived",
        )
        second = service.apply_ops(
            [{"op": "ADD", "text": "我喜欢吃苹果和香蕉", "layer": "fact",
              "evidence": ["chat:2"]}],
            source_type="extract", trust="derived",
        )
        assert first.ok and second.ok
        scheduler = MemoryScheduler(
            _config(tmp_path),
            memory_service=service,
            clock=clock,
            spawn=_sync_spawn,
        )
        assert scheduler.request("manual") is True
        result = scheduler.last_result
        assert result is not None and result.deduped == 1
        assert scheduler.shutdown(timeout=1.0) is True
    finally:
        service.close()


# ---------------------------------------------------------------- LLM 可选
def test_build_chat_llm_call_returns_none_without_provider():
    assert build_chat_llm_call({}) is None


def test_build_chat_llm_call_uses_shared_provider_light_call():
    class _Provider:
        def __init__(self):
            self.payloads = []

        def _complete_json(self, payload, config, holder):
            self.payloads.append(payload)
            return {"content": "[]"}

    class _ProviderConfig:
        model = "deepseek-test"
        api_key = "sk-test"
        base_url = ""
        chat_path = "/v1/chat/completions"
        thinking = "auto"
        reasoning_effort = "high"

    provider = _Provider()
    llm_call = build_chat_llm_call(
        {}, provider=provider, provider_config=_ProviderConfig())
    assert callable(llm_call)
    assert llm_call([{"role": "user", "content": "x"}]) == "[]"
    assert len(provider.payloads) == 1
    payload = provider.payloads[0]
    assert payload["stream"] is False
    assert payload["model"] == "deepseek-test"
    assert payload["max_tokens"] >= 1024


# ---------------------------------------------------------------- AppShell 接线
@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


def test_app_exit_stops_memory_scheduler_timer_and_flushes(
        qapp, tmp_path, monkeypatch):
    from pet import app as app_mod
    from pet.chat import session_store as session_store_mod
    from pet.config import Config

    monkeypatch.setattr(
        session_store_mod, "close_all_writers", lambda *args, **kwargs: True)
    shell = app_mod.AppShell(qapp, Config(tmp_path), enable_chat=False)
    service = _FakeService()
    monkeypatch.setattr(shell, "_build_memory_scheduler_service", lambda: service)
    monkeypatch.setattr(shell, "_sync_tts_service_lifecycle", lambda *, wanted: None)
    monkeypatch.setattr(shell, "_sync_asr_service_lifecycle", lambda *, wanted: None)
    try:
        shell._sync_memory_scheduler()
        scheduler = shell._memory_scheduler
        timer = shell._memory_scheduler_timer
        assert scheduler is not None and timer is not None
        assert timer.isActive()
        assert scheduler.wait(2.0)
        assert len(service.calls) == 1

        shell._on_about_to_quit()
        assert not timer.isActive()
        assert shell._memory_scheduler is None
        assert service.flush_calls >= 1
    finally:
        app_mod.AppShell._shutdown_live_for_tests()


def test_app_sync_stops_timer_when_switch_off(qapp, tmp_path, monkeypatch):
    from pet import app as app_mod
    from pet.chat import session_store as session_store_mod
    from pet.config import Config

    monkeypatch.setattr(
        session_store_mod, "close_all_writers", lambda *args, **kwargs: True)
    shell = app_mod.AppShell(qapp, Config(tmp_path), enable_chat=False)
    service = _FakeService()
    monkeypatch.setattr(shell, "_build_memory_scheduler_service", lambda: service)
    monkeypatch.setattr(shell, "_sync_tts_service_lifecycle", lambda *, wanted: None)
    monkeypatch.setattr(shell, "_sync_asr_service_lifecycle", lambda *, wanted: None)
    try:
        shell._sync_memory_scheduler()
        timer = shell._memory_scheduler_timer
        assert timer is not None and timer.isActive()
        shell.config.set("chat_memory_auto_extract", False)
        shell._sync_memory_scheduler()
        assert not timer.isActive()
        # 关闭后即使定时器事件到达也不再触发
        calls_before = len(service.calls)
        shell._on_memory_scheduler_tick()
        assert len(service.calls) == calls_before
    finally:
        shell._on_about_to_quit()
        app_mod.AppShell._shutdown_live_for_tests()
