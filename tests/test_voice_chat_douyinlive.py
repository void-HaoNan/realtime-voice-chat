# -*- coding: utf-8 -*-
"""抖音平台经 douyinLive 外部服务接入：适配器 / 服务管理器 / 配置 / 工厂 / 设置页。

边界全部替身（WS、Popen、HTTP health、keyring、设备枚举），只测纯逻辑与生命周期；
真实服务链路由 .scratch/stage56/douyinlive_probe.py 实机验证。
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from realtime_voice_chat.danmaku_source import (
    PRIORITY_CHAT,
    PRIORITY_ENTER,
    PRIORITY_GIFT,
    DanmakuSource,
    DouyinAdapter,
    build_douyin_ws_url,
    create_danmaku_source,
    extract_douyin_events,
)


# ================================================================ 抖音适配器


class _TextMsg:
    def __init__(self, data=None, type_name="TEXT"):
        self.type = type("_T", (), {"name": type_name})
        self.data = data


class _FakeDouyinWS:
    def __init__(self, frames=(), block_after=True):
        self.frames = list(frames)
        self.sent = []
        self._block = block_after
        self.closed = False

    async def send_str(self, text):
        self.sent.append(text)

    async def receive(self):
        if self.frames:
            frame = self.frames.pop(0)
            if isinstance(frame, BaseException):
                raise frame
            return frame
        if self._block:
            await asyncio.Event().wait()
        raise ConnectionError("closed")


def _text_frame(obj):
    return _TextMsg(json.dumps(obj, ensure_ascii=False), "TEXT")


def _install_fake_ws(adapter, holder, frames=(), block_after=True):
    def fake_open(base_url, live_id):
        @asynccontextmanager
        async def cm():
            ws = _FakeDouyinWS(list(frames), block_after=block_after)
            holder.append((base_url, live_id, ws))
            try:
                yield ws
            finally:
                ws.closed = True
        return cm()

    adapter._open_ws = fake_open


def _wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def _make_adapter(events=None, statuses=None, **kwargs):
    logs = []
    events = events if events is not None else []

    def on_status(payload):
        if statuses is not None:
            statuses.append(payload)

    adapter = DouyinAdapter(
        on_event=events.append, log=logs.append, on_status=on_status, **kwargs
    )
    return adapter, logs


def test_build_douyin_ws_url():
    assert build_douyin_ws_url("http://127.0.0.1:1088", "722967869145") == \
        "ws://127.0.0.1:1088/ws/722967869145"
    assert build_douyin_ws_url("ws://127.0.0.1:1088/", 123) == \
        "ws://127.0.0.1:1088/ws/123"
    assert build_douyin_ws_url("https://host:443/", "9") == "wss://host:443/ws/9"
    assert build_douyin_ws_url("127.0.0.1:1088", "9") == "ws://127.0.0.1:1088/ws/9"


def test_extract_douyin_event_mapping_and_contract():
    chat = extract_douyin_events({
        "method": "WebcastChatMessage",
        "user": {"nickname": "小明", "id": "42"},
        "content": "你好",
        "msg_id": "c1",
    }, ts=1.5)
    assert len(chat) == 1
    evt = chat[0]
    assert set(evt) == {"type", "who", "text", "ts", "user_id", "native_id", "priority"}
    assert evt == {
        "type": "chat", "who": "小明", "text": "你好", "ts": 1.5,
        "user_id": "42", "native_id": "c1", "priority": PRIORITY_CHAT,
    }

    gift = extract_douyin_events({
        "method": "WebcastGiftMessage",
        "user": {"nickname": "土豪"},
        "gift": {"name": "小心心"},
        "msg_id": "g1",
    }, ts=2.0)
    assert len(gift) == 1
    assert gift[0]["type"] == "gift"
    assert gift[0]["who"] == "土豪"
    assert gift[0]["text"] == "小心心"
    assert gift[0]["priority"] == PRIORITY_GIFT == 4
    assert gift[0]["native_id"] == "g1"

    member = extract_douyin_events({
        "method": "WebcastMemberMessage",
        "user": {"nickname": "路人"},
    }, ts=3.0)
    assert member[0]["type"] == "enter"
    assert member[0]["who"] == "路人"
    assert member[0]["priority"] == PRIORITY_ENTER == 1

    social = extract_douyin_events({
        "method": "WebcastSocialMessage",
        "user": {"nickname": "粉丝"},
    }, ts=4.0)
    assert social[0]["type"] == "follow"
    assert social[0]["who"] == "粉丝"
    assert social[0]["priority"] == PRIORITY_ENTER

    like = extract_douyin_events({
        "method": "WebcastLikeMessage",
        "user": {"nickname": "点赞哥"},
    }, ts=5.0)
    assert like[0]["type"] == "like"
    assert like[0]["who"] == "点赞哥"
    assert like[0]["priority"] == PRIORITY_ENTER

    assert extract_douyin_events({"method": "WebcastChatMessage",
                                  "user": {"nickname": "x"}, "content": ""}) == []
    assert extract_douyin_events({"method": "WebcastUnknown"}) == []
    assert extract_douyin_events({"type": "system"}) == []


def test_adapter_maps_live_message_stream():
    frames = [
        _text_frame({"method": "WebcastChatMessage",
                     "user": {"nickname": "小明", "id": "42"},
                     "content": "你好", "msg_id": "c1"}),
        _text_frame({"method": "WebcastGiftMessage",
                     "user": {"nickname": "土豪"}, "gift": {"name": "小心心"},
                     "msg_id": "g1"}),
        _text_frame({"method": "WebcastMemberMessage",
                     "user": {"nickname": "路人"}, "msg_id": "m1"}),
        _text_frame({"method": "WebcastSocialMessage",
                     "user": {"nickname": "粉丝"}, "msg_id": "s1"}),
        _text_frame({"method": "WebcastLikeMessage",
                     "user": {"nickname": "点赞哥"}, "msg_id": "l1"}),
        _TextMsg("pong", "TEXT"),
        _TextMsg("not-json", "TEXT"),
        _text_frame({"method": "WebcastUnknownMessage"}),
        ConnectionError("drop"),
    ]
    events = []
    adapter, logs = _make_adapter(events=events, idle_timeout=600.0)
    holder = []
    _install_fake_ws(adapter, holder, frames=frames, block_after=False)
    delays = []

    async def fake_sleep(delay):
        delays.append(delay)
        adapter._stop.set()
        raise asyncio.CancelledError

    adapter._sleep = fake_sleep
    adapter.start({"room_id": "722967869145"})
    assert adapter._thread is not None
    adapter._thread.join(timeout=8.0)
    assert not adapter._thread.is_alive()

    types = [e["type"] for e in events]
    assert types == ["chat", "gift", "enter", "follow", "like"]
    assert events[0]["who"] == "小明" and events[0]["text"] == "你好"
    assert events[0]["priority"] == PRIORITY_CHAT
    assert events[1]["text"] == "小心心" and events[1]["priority"] == PRIORITY_GIFT
    assert all(e["priority"] == PRIORITY_ENTER for e in events[2:])
    assert holder[0][0] == "http://127.0.0.1:1088"
    assert holder[0][1] == "722967869145"
    assert holder[0][2].closed
    # 连接收过数据后断开：重置退避后 3.0 秒重连
    assert delays == [3.0]
    assert any("已连接" in line for line in logs)


def test_adapter_system_live_status_not_emitted_to_event_callback():
    statuses = []
    events = []
    frames = [
        _text_frame({
            "type": "system", "event": "live_status", "code": "ROOM_OFFLINE",
            "status": "offline", "status_text": "直播间未开播",
            "live": False, "room_id": "722967869145",
            "message": "直播间当前未开播，服务端会保持连接并继续轮询",
            "retry_interval_seconds": 30,
        }),
        _text_frame({
            "type": "system", "event": "live_status", "code": "ROOM_ONLINE",
            "status": "online", "status_text": "直播间已开播",
            "live": True, "room_id": "722967869145",
        }),
    ]
    adapter, logs = _make_adapter(events=events, statuses=statuses, idle_timeout=600.0)
    holder = []
    _install_fake_ws(adapter, holder, frames=frames, block_after=True)
    adapter.start({"live_id": "722967869145"})
    assert _wait_until(lambda: len(statuses) == 2)
    adapter.stop()
    adapter.stop()

    assert events == [], "system 状态消息绝不投给 on_event / 仲裁"
    assert [s["code"] for s in statuses] == ["ROOM_OFFLINE", "ROOM_ONLINE"]
    assert adapter.status["code"] == "ROOM_ONLINE"
    assert any("ROOM_OFFLINE" in line for line in logs)
    assert any("ROOM_ONLINE" in line for line in logs)
    assert holder[0][2].closed
    assert not adapter.running and adapter.connected is False


def test_adapter_ping_interval_uses_injected_sleep():
    adapter, logs = _make_adapter(ping_interval=30.0, idle_timeout=600.0)
    holder = []
    _install_fake_ws(adapter, holder, frames=[], block_after=True)
    slept = []

    async def fake_sleep(delay):
        slept.append(delay)
        if len(slept) >= 4:
            adapter.stop()
            return
        await asyncio.sleep(0)

    adapter._sleep = fake_sleep
    adapter.start({"room_id": "722967869145"})
    adapter._thread.join(timeout=8.0)
    assert not adapter._thread.is_alive()
    assert slept[:3] == [30.0, 30.0, 30.0]
    assert holder[0][2].sent[:3] == ["ping", "ping", "ping"]
    # 未收到业务消息就退出：不重置退避（这里被 fake_sleep 取消，未进入重连等待）
    assert holder[0][2].closed


def test_adapter_reconnects_with_exponential_backoff():
    attempts = []

    def fake_open(base_url, live_id):
        attempts.append((base_url, live_id))
        raise ConnectionError("connection refused")

    adapter, logs = _make_adapter(
        backoff_initial=3.0, backoff_factor=1.5, backoff_max=60.0
    )
    adapter._open_ws = fake_open
    delays = []

    async def fake_sleep(delay):
        delays.append(delay)
        if len(delays) >= 3:
            adapter._stop.set()
            raise asyncio.CancelledError
        await asyncio.sleep(0)

    adapter._sleep = fake_sleep
    adapter.start({"live_id": "722967869145"})
    adapter._thread.join(timeout=8.0)
    assert not adapter._thread.is_alive()
    assert delays == [3.0, 4.5, 6.75]
    assert len(attempts) >= 3
    assert all(live_id == "722967869145" for _url, live_id in attempts)


def test_adapter_idle_timeout_uses_injected_clock():
    ticks = iter([0.0, 100.0, 200.0, 300.0, 400.0])
    adapter, logs = _make_adapter(
        idle_timeout=90.0, clock=lambda: next(ticks, 999.0)
    )
    holder = []
    _install_fake_ws(adapter, holder, frames=[], block_after=True)
    delays = []

    async def fake_sleep(delay):
        delays.append(delay)
        adapter._stop.set()
        raise asyncio.CancelledError

    adapter._sleep = fake_sleep
    adapter.start({"room_id": "722967869145"})
    adapter._thread.join(timeout=8.0)
    assert not adapter._thread.is_alive()
    assert delays == [3.0]
    assert any("假活" in line for line in logs)
    assert holder and holder[0][2].closed


def test_create_danmaku_source_dispatches_platform():
    bili = create_danmaku_source("bili", on_event=lambda e: None)
    assert isinstance(bili, DanmakuSource)
    dy = create_danmaku_source("douyin", on_event=lambda e: None)
    assert isinstance(dy, DouyinAdapter)
    with pytest.raises(ValueError):
        create_danmaku_source("off", on_event=lambda e: None)


# ================================================================ 服务管理器

from realtime_voice_chat import douyinlive_service as dl_mod  # noqa: E402
from realtime_voice_chat.douyinlive_service import (  # noqa: E402
    DouyinLiveServiceManager,
    STATUS_FILE_NAME,
    resolve_douyinlive_exe,
)

EXE_NAME = "douyinLive.exe" if os.name == "nt" else "douyinLive"


class FakeProc:
    def __init__(self, pid=4321):
        self.pid = pid
        self.terminated = 0
        self.killed = 0
        self.waited = 0
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated += 1
        self.returncode = 0

    def kill(self):
        self.killed += 1
        self.returncode = -9

    def wait(self, timeout=None):
        self.waited += 1
        return self.returncode


class FakePopen:
    def __init__(self, proc=None, on_start=None):
        self.proc = proc or FakeProc()
        self.on_start = on_start
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append((list(cmd), dict(kwargs)))
        if self.on_start is not None:
            self.on_start()
        return self.proc


def make_exe_dir(tmp_path, name="douyinLive"):
    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    (root / EXE_NAME).write_bytes(b"")
    return root


def make_dl_manager(tmp_path, service_dir, *, probe=None, popen=None, **kwargs):
    logs = []
    kwargs.setdefault("default_dir", str(tmp_path / "no-default-dir"))
    kwargs.setdefault("which", lambda _name: None)
    kwargs.setdefault("url", "http://127.0.0.1:1088")
    manager = DouyinLiveServiceManager(
        service_dir=str(service_dir),
        status_path=str(tmp_path / STATUS_FILE_NAME),
        log=logs.append,
        popen=popen,
        probe=probe,
        **kwargs,
    )
    manager.logs = logs
    return manager


def wait_state(manager, state, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if manager.status()["state"] == state:
            return manager.status()
        time.sleep(0.01)
    raise AssertionError(f"状态未到 {state}：{manager.status()}，日志={manager.logs}")


def test_resolve_douyinlive_exe_priority(tmp_path):
    override_dir = make_exe_dir(tmp_path, "override")
    default_dir = make_exe_dir(tmp_path, "default")
    which_calls = []

    def fake_which(name):
        which_calls.append(name)
        return r"C:\bin\douyinLive.exe"

    assert resolve_douyinlive_exe(
        str(override_dir), default_dir=str(default_dir), which=fake_which
    ) == str(override_dir / EXE_NAME)
    assert which_calls == []
    # 覆盖目录无效 → 回退默认目录
    assert resolve_douyinlive_exe(
        str(tmp_path / "missing"), default_dir=str(default_dir), which=fake_which
    ) == str(default_dir / EXE_NAME)
    assert which_calls == []
    # 两者都没有 → PATH 查找
    assert resolve_douyinlive_exe(
        "", default_dir=str(tmp_path / "missing"), which=fake_which
    ) == r"C:\bin\douyinLive.exe"
    assert which_calls == [EXE_NAME]
    # 覆盖值直接是 exe 路径
    exe = override_dir / EXE_NAME
    assert resolve_douyinlive_exe(str(exe), default_dir="", which=fake_which) == str(exe)
    # 全部找不到 → ""
    assert resolve_douyinlive_exe(
        "", default_dir=str(tmp_path / "missing"), which=lambda _n: None
    ) == ""


def test_externally_running_service_is_never_owned_or_killed(tmp_path):
    popen = FakePopen()
    manager = make_dl_manager(
        tmp_path, make_exe_dir(tmp_path), probe=lambda: True, popen=popen
    )

    manager.ensure_running()

    status = manager.status()
    assert status["state"] == "running"
    assert status["owned"] is False
    assert status["pid"] is None
    assert popen.calls == []
    saved = json.loads((tmp_path / STATUS_FILE_NAME).read_text(encoding="utf-8"))
    assert saved["state"] == "running" and saved["owned"] is False

    manager.stop_owned()
    assert manager.status()["state"] == "running"
    assert manager.status()["owned"] is False
    assert popen.calls == []


def test_ensure_running_spawns_exe_and_reports_running_owned(tmp_path):
    exe_dir = make_exe_dir(tmp_path)
    started = {"value": False}
    popen = FakePopen(on_start=lambda: started.update(value=True))
    manager = make_dl_manager(
        tmp_path, exe_dir, probe=lambda: started["value"], popen=popen
    )

    manager.ensure_running()

    status = wait_state(manager, "running")
    assert status["owned"] is True
    assert status["pid"] == 4321
    assert status["reason"] == ""
    assert status["url"] == "http://127.0.0.1:1088"
    assert len(popen.calls) == 1
    cmd, kwargs = popen.calls[0]
    assert cmd == [str(exe_dir / EXE_NAME)]
    assert kwargs["cwd"] == str(exe_dir)
    if os.name == "nt":
        assert kwargs["creationflags"] == 0x08000000
    saved = json.loads((tmp_path / STATUS_FILE_NAME).read_text(encoding="utf-8"))
    assert saved["state"] == "running" and saved["owned"] is True and saved["pid"] == 4321

    manager.ensure_running()  # 运行中 owned：重入 no-op
    assert len(popen.calls) == 1


def test_stop_owned_terminates_only_own_child(tmp_path):
    exe_dir = make_exe_dir(tmp_path)
    started = {"value": False}
    popen = FakePopen(on_start=lambda: started.update(value=True))
    manager = make_dl_manager(
        tmp_path, exe_dir, probe=lambda: started["value"], popen=popen
    )
    manager.ensure_running()
    wait_state(manager, "running")

    manager.stop_owned()
    status = manager.status()
    assert status["state"] == "stopped"
    assert status["owned"] is False
    assert status["pid"] is None
    assert popen.proc.terminated == 1
    assert popen.proc.waited >= 1

    manager.stop_owned()
    assert popen.proc.terminated == 1
    saved = json.loads((tmp_path / STATUS_FILE_NAME).read_text(encoding="utf-8"))
    assert saved["state"] == "stopped" and saved["owned"] is False


def test_missing_exe_marks_failed_without_spawn(tmp_path):
    popen = FakePopen()
    manager = make_dl_manager(
        tmp_path, tmp_path / "missing", probe=lambda: False, popen=popen
    )

    manager.ensure_running()

    status = manager.status()
    assert status["state"] == "failed"
    assert status["owned"] is False
    assert status["pid"] is None
    assert "douyinLive" in status["reason"] or "可执行" in status["reason"]
    assert popen.calls == []
    saved = json.loads((tmp_path / STATUS_FILE_NAME).read_text(encoding="utf-8"))
    assert saved["state"] == "failed"


def test_spawn_exception_degrades_to_failed(tmp_path):
    def boom(cmd, **kwargs):
        raise OSError("拒绝访问")

    manager = make_dl_manager(
        tmp_path, make_exe_dir(tmp_path), probe=lambda: False, popen=boom
    )
    manager.ensure_running()
    status = wait_state(manager, "failed")
    assert "启动失败" in status["reason"]
    assert status["owned"] is False
    assert status["pid"] is None


def test_child_exit_before_ready_degrades_to_failed(tmp_path):
    proc = FakeProc()
    proc.returncode = 3
    popen = FakePopen(proc=proc)
    manager = make_dl_manager(
        tmp_path, make_exe_dir(tmp_path), probe=lambda: False, popen=popen,
        ready_timeout_s=5.0, poll_interval_s=0.01,
    )
    manager.ensure_running()
    status = wait_state(manager, "failed")
    assert "退出码 3" in status["reason"]
    assert status["owned"] is False


def test_start_timeout_marks_failed_and_cleans_child(tmp_path):
    popen = FakePopen()
    manager = make_dl_manager(
        tmp_path, make_exe_dir(tmp_path), probe=lambda: False, popen=popen,
        ready_timeout_s=0.05, poll_interval_s=0.01,
    )
    manager.ensure_running()
    status = wait_state(manager, "failed")
    assert "超时" in status["reason"]
    assert status["owned"] is False
    assert popen.proc.terminated == 1


def test_reentry_while_starting_is_noop(tmp_path):
    popen = FakePopen()
    manager = make_dl_manager(
        tmp_path, make_exe_dir(tmp_path), probe=lambda: False, popen=popen,
        ready_timeout_s=5.0, poll_interval_s=0.01,
    )
    manager.ensure_running()
    wait_state(manager, "starting")
    manager.ensure_running()
    manager.ensure_running()
    deadline = time.monotonic() + 5.0
    while not popen.calls and time.monotonic() < deadline:
        time.sleep(0.005)
    assert len(popen.calls) == 1
    manager.stop_owned()
    deadline = time.monotonic() + 5.0
    while popen.proc.terminated != 1 and time.monotonic() < deadline:
        time.sleep(0.005)
    assert popen.proc.terminated == 1


def test_owned_running_crash_is_detected_and_relaunched(tmp_path):
    exe_dir = make_exe_dir(tmp_path)
    alive = {"value": False}
    procs = [FakeProc(pid=1111), FakeProc(pid=2222)]
    calls = []

    def popen(cmd, **kwargs):
        calls.append(cmd)
        alive["value"] = True
        return procs[len(calls) - 1]

    manager = make_dl_manager(
        tmp_path, exe_dir, probe=lambda: alive["value"], popen=popen,
        ready_timeout_s=5.0, poll_interval_s=0.01,
    )
    manager.ensure_running()
    status = wait_state(manager, "running")
    assert status["pid"] == 1111 and status["owned"] is True

    procs[0].returncode = 1
    alive["value"] = False
    crashed = manager.status()
    assert crashed["running"] is False
    assert crashed["state"] != "running"
    assert crashed["owned"] is False and crashed["pid"] is None
    assert crashed["error"] == "服务未运行"

    manager.ensure_running()
    status2 = wait_state(manager, "running")
    assert status2["pid"] == 2222 and status2["owned"] is True
    assert len(calls) == 2


def test_old_worker_generation_cannot_overwrite_new_state_or_orphan(tmp_path):
    exe_dir = make_exe_dir(tmp_path)
    gate = threading.Event()
    procs = {}
    calls = []
    alive = {"value": False}

    def popen(cmd, **kwargs):
        calls.append(cmd)
        if len(calls) == 1:
            gate.wait(5)
            proc = FakeProc(pid=1111)
            procs["old"] = proc
            return proc
        proc = FakeProc(pid=2222)
        procs["new"] = proc
        alive["value"] = True
        return proc

    manager = make_dl_manager(
        tmp_path, exe_dir, probe=lambda: alive["value"], popen=popen,
        ready_timeout_s=5.0, poll_interval_s=0.01,
    )
    manager.ensure_running()
    wait_state(manager, "starting")
    deadline = time.monotonic() + 5.0
    while len(calls) < 1 and time.monotonic() < deadline:
        time.sleep(0.005)
    assert len(calls) == 1
    old_cancel = manager._cancel
    begin = time.monotonic()
    manager.stop_owned()
    assert time.monotonic() - begin < 2.0
    assert manager.status()["state"] == "stopped"
    assert old_cancel.is_set()

    manager.ensure_running()
    status = wait_state(manager, "running")
    assert status["pid"] == 2222 and status["owned"] is True
    assert manager._cancel is not old_cancel

    gate.set()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and procs.get("old") is None:
        time.sleep(0.01)
    assert procs["old"] is not None
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and procs["old"].terminated == 0:
        time.sleep(0.01)
    assert procs["old"].terminated == 1
    assert manager.status()["state"] == "running"
    assert manager.status()["pid"] == 2222
    assert procs["new"].terminated == 0
    manager.stop_owned()


def test_ensure_ready_probes_once_and_status_single_probe(tmp_path):
    calls = []

    def probe():
        calls.append(1)
        return True

    manager = make_dl_manager(tmp_path, make_exe_dir(tmp_path), probe=probe)
    assert manager.ensure_ready(timeout_s=1.0) is True
    assert len(calls) == 1
    status = manager.status()
    assert status["running"] is True
    assert len(calls) == 2


def test_restore_starting_collapses_to_stopped_without_ownership(tmp_path):
    status_path = tmp_path / STATUS_FILE_NAME
    status_path.write_text(json.dumps({
        "state": "starting", "pid": 999, "owned": True,
        "url": "http://127.0.0.1:1088", "reason": "",
        "updated_at": "2026-12-18 00:00:00",
    }), encoding="utf-8")
    manager = make_dl_manager(tmp_path, make_exe_dir(tmp_path), probe=lambda: False)
    status = manager.status()
    assert status["state"] == "stopped"
    assert status["owned"] is False
    assert status["pid"] is None


def test_status_file_restore_drops_ownership(tmp_path):
    status_path = tmp_path / STATUS_FILE_NAME
    status_path.write_text(json.dumps({
        "state": "running", "pid": 999, "owned": True,
        "url": "http://127.0.0.1:1088", "reason": "",
        "updated_at": "2026-12-18 00:00:00",
    }), encoding="utf-8")
    manager = make_dl_manager(tmp_path, make_exe_dir(tmp_path))
    status = manager.status()
    assert status["state"] == "running"
    assert status["owned"] is False
    assert status["pid"] is None


def test_default_health_probe_over_http(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        ok = True

        def do_GET(self):  # noqa: N802 - http.server API
            if self.path != "/health":
                self.send_response(404)
                self.end_headers()
                return
            body = json.dumps({"ok": Handler.ok, "data": {"status": "ok"}}).encode()
            self.send_response(200 if Handler.ok else 500)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        manager = make_dl_manager(
            tmp_path, make_exe_dir(tmp_path),
            url=f"http://127.0.0.1:{port}",
        )
        Handler.ok = True
        assert manager.probe() is True
        Handler.ok = False
        assert manager.probe() is False
    finally:
        server.shutdown()
        server.server_close()


# ================================================================ 工厂 / 服务接线 / 设置页 / 配置


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


class _ConfigStub:
    def __init__(self, data=None, directory=None):
        self.data = dict(data or {})
        self.dir = directory
        self.writes = []

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.writes.append((key, value))
        self.data[key] = value


@pytest.fixture
def factory_env(qapp, monkeypatch, tmp_path):
    from pet import voice_factory as factory

    store = {"voice_chat/doubao_key": "asr-key", "voice_chat/llm_key": "llm-key"}
    monkeypatch.setattr(factory.tts_secrets, "get", lambda ref: store.get(ref))
    monkeypatch.setattr(factory, "StreamPlayer", lambda: type(
        "P", (), {"sample_rate": 0, "open": lambda self, *a, **k: None,
                  "write": lambda self, pcm: None, "reset": lambda self: None})())
    return factory, store


def test_factory_builds_douyin_adapter_and_service_manager(factory_env, tmp_path):
    factory, _store = factory_env
    exe_dir = make_exe_dir(tmp_path)
    cfg = _ConfigStub({
        "voice_chat_danmaku_enabled": True,
        "voice_chat_danmaku_platform": "douyin",
        "voice_chat_danmaku_room_id": "722967869145",
        "voice_chat_danmaku_douyinlive_dir": str(exe_dir),
    }, directory=tmp_path)
    svc = factory.build_voice_chat_service(cfg)
    assert isinstance(svc._danmaku_source, DouyinAdapter)
    assert isinstance(svc._danmaku_service_manager, DouyinLiveServiceManager)
    assert svc._danmaku_service_manager._service_dir == str(exe_dir)
    assert svc._danmaku_cfg["room_id"] == "722967869145"
    assert svc._danmaku_cfg["platform"] == "douyin"
    assert svc._danmaku_cfg["live_id"] == "722967869145"


def test_factory_keeps_bili_source_without_service_manager(factory_env):
    factory, _store = factory_env
    cfg = _ConfigStub({
        "voice_chat_danmaku_enabled": True,
        "voice_chat_danmaku_platform": "bili",
        "voice_chat_danmaku_room_id": "2233",
    })
    svc = factory.build_voice_chat_service(cfg)
    assert isinstance(svc._danmaku_source, DanmakuSource)
    assert svc._danmaku_service_manager is None


def test_service_start_stop_drives_douyinlive_manager(qapp):
    from PySide6.QtCore import QObject, Signal

    from realtime_voice_chat.service import VoiceChatService
    from realtime_voice_chat.tts import StreamFormat, TtsStream

    class FakeChat(QObject):
        delta = Signal(str, str)
        finished = Signal(str, str)
        error = Signal(str, str)

        def __init__(self):
            super().__init__()
            self.stops = 0

        def send(self, messages, config, request_id=None):
            return "rid1"

        def stop(self):
            self.stops += 1

    class FakeTts:
        def open_stream(self, text, plan=None):
            return TtsStream(StreamFormat(32000), [b"\x00\x01" * 1600])

    class RecPlayer:
        sample_rate = 0

        def open(self, *a, **k):
            pass

        def write(self, pcm):
            pass

        def reset(self):
            pass

    class FakeSource:
        def __init__(self):
            self.starts = []
            self.stops = 0

        def start(self, cfg=None):
            self.starts.append(cfg)

        def stop(self):
            self.stops += 1

    class FakeManager:
        def __init__(self):
            self.ensured = 0
            self.stopped_owned = 0

        def ensure_running(self):
            self.ensured += 1

        def stop_owned(self):
            self.stopped_owned += 1

    src = FakeSource()
    mgr = FakeManager()
    cfg = {"room_id": "722967869145", "live_id": "722967869145", "platform": "douyin"}
    svc = VoiceChatService(
        chat_service=FakeChat(), provider_config=object(), tts=FakeTts(),
        player=RecPlayer(), asr_key="", danmaku_source=src, danmaku_cfg=cfg,
        danmaku_service_manager=mgr,
    )
    svc._mic.start = lambda device_id=None: None

    svc.start()
    assert mgr.ensured == 1
    assert src.starts == [cfg]
    svc.stop()
    svc.stop()
    assert src.stops == 1
    assert mgr.stopped_owned == 1


@pytest.fixture
def settings_page_env(qapp, monkeypatch):
    from pet.voice_chat import settings_page

    monkeypatch.setattr(settings_page, "input_devices", lambda: [])
    monkeypatch.setattr(settings_page, "output_devices", lambda: [])
    monkeypatch.setattr(settings_page.tts_secrets, "get", lambda ref: "")
    monkeypatch.setattr(settings_page.tts_secrets, "persisted", lambda ref: False)
    monkeypatch.setattr(settings_page.tts_secrets, "set", lambda ref, value: True)
    monkeypatch.setattr(settings_page.tts_secrets, "clear", lambda ref: None)
    monkeypatch.setattr(settings_page, "_query_bili_status", lambda: {
        "installed": True, "logged_in": False, "uid": "", "uname": "",
        "version": "1.0.4", "cli": "", "error": "", "hint": "",
    })
    monkeypatch.setattr(settings_page, "_query_douyin_status", lambda: {
        "installed": True, "running": True, "owned": False,
        "version": "2.4.1", "error": "", "hint": "",
    })
    return settings_page


def test_settings_douyin_option_copy_and_hint(settings_page_env):
    settings_page = settings_page_env
    page = settings_page.VoiceChatSettingsPage(_ConfigStub())
    try:
        labels = [
            page.danmaku_platform_select.itemText(i)
            for i in range(page.danmaku_platform_select.count())
        ]
        assert labels == ["关闭", "B站", "抖音"]
        assert not any("未接入" in label for label in labels)
        assert not any("外部服务" in label for label in labels)
        platform_hint = page.rows["voice_chat_danmaku_platform"].hint_label.text()
        assert "B站" in platform_hint and "抖音" in platform_hint
        assert "提取台" not in platform_hint
        dir_hint = page.rows["voice_chat_danmaku_douyinlive_dir"].hint_label.text()
        assert "抖音" in dir_hint
        assert "提取台" not in dir_hint
    finally:
        page.close()


def test_settings_douyinlive_dir_row_visibility_and_roundtrip(settings_page_env):
    from PySide6.QtWidgets import QApplication

    settings_page = settings_page_env
    cfg = _ConfigStub({
        "voice_chat_danmaku_platform": "douyin",
        "voice_chat_danmaku_douyinlive_dir": r"  D:\douyinLive  ",
    })
    page = settings_page.VoiceChatSettingsPage(cfg)
    page.show()
    try:
        QApplication.processEvents()
        assert "voice_chat_danmaku_douyinlive_dir" in page.rows
        assert page.danmaku_douyinlive_dir_edit.text() == r"D:\douyinLive"
        assert page.rows["voice_chat_danmaku_douyinlive_dir"].isHidden() is False

        page.danmaku_platform_select.setCurrentData("bili")
        QApplication.processEvents()
        assert page.rows["voice_chat_danmaku_douyinlive_dir"].isHidden() is True

        page.danmaku_platform_select.setCurrentData("off")
        QApplication.processEvents()
        assert page.rows["voice_chat_danmaku_douyinlive_dir"].isHidden() is True

        page.danmaku_platform_select.setCurrentData("douyin")
        QApplication.processEvents()
        assert page.rows["voice_chat_danmaku_douyinlive_dir"].isHidden() is False
        page.danmaku_douyinlive_dir_edit.setText(r"  E:\tools\douyinLive  ")
        page.apply_to_config()
        assert cfg.data["voice_chat_danmaku_douyinlive_dir"] == r"E:\tools\douyinLive"
        page.refresh_from_config()
        assert page.danmaku_douyinlive_dir_edit.text() == r"E:\tools\douyinLive"
    finally:
        page.close()
        QApplication.processEvents()


def test_config_douyinlive_dir_default_normalize_and_roundtrip(tmp_path):
    from pet.config import Config

    cfg = Config(base=tmp_path)
    assert cfg.data["voice_chat_danmaku_douyinlive_dir"] == ""
    cfg.set("voice_chat_danmaku_douyinlive_dir", 42)
    assert cfg.data["voice_chat_danmaku_douyinlive_dir"] == ""
    cfg.set("voice_chat_danmaku_douyinlive_dir", r"  D:\douyinLive  ")
    assert cfg.data["voice_chat_danmaku_douyinlive_dir"] == r"D:\douyinLive"
    cfg.set("voice_chat_danmaku_platform", "douyin")
    assert cfg.save() is True

    loaded = Config(base=tmp_path)
    assert loaded.data["voice_chat_danmaku_douyinlive_dir"] == r"D:\douyinLive"

    # 手改脏值（非字符串）走构造归一化回 ""
    cfg_dir = config_mod_dir(tmp_path)
    (cfg_dir / "config.json").write_text(
        json.dumps({"version": 4, "voice_chat_danmaku_douyinlive_dir": 123}),
        encoding="utf-8",
    )
    dirty = Config(base=tmp_path)
    assert dirty.data["voice_chat_danmaku_douyinlive_dir"] == ""


def config_mod_dir(tmp_path):
    from pet import config as config_mod

    return tmp_path / config_mod.APP_DIR_NAME
