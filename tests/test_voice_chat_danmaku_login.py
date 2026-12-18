# -*- coding: utf-8 -*-
"""B站扫码登录外部引用集成（bit CLI）+ cookie 生效。

测试边界全部替身：runner（status JSON）、spawner（登录子进程）、clock/sleeper、
文件系统（tmp_path 隔离 APPDATA/LOCALAPPDATA）、HTTP/WS 传输（fake session/WS）。
本文件不真正运行 bit auth login/logout，不读真实 cookies.json，不触网。
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import struct
import subprocess
import sys
from contextlib import asynccontextmanager

import pytest


# ---------------------------------------------------------------- 通用替身

class FakeClock:
    def __init__(self, start: float = 0.0):
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, dt: float) -> None:
        self.now += float(dt)


class FakeProc:
    def __init__(self, exit_code=None):
        self.pid = 4321
        self._exit_code = exit_code
        self.terminated = False
        self.killed = False
        self.wait_calls = 0

    def poll(self):
        return self._exit_code

    def terminate(self):
        self.terminated = True
        if self._exit_code is None:
            self._exit_code = 0

    def kill(self):
        self.killed = True
        self._exit_code = 1

    def wait(self, timeout=None):
        self.wait_calls += 1
        return self._exit_code


class FakeSpawner:
    def __init__(self, proc_factory=FakeProc):
        self.proc_factory = proc_factory
        self.calls: list[tuple[list[str], dict]] = []
        self.procs: list[FakeProc] = []

    def __call__(self, argv, **kwargs):
        self.calls.append(([str(a) for a in argv], dict(kwargs)))
        proc = self.proc_factory()
        self.procs.append(proc)
        return proc


class FakeRunner:
    """按队列返回 (returncode, stdout, stderr)；队列见底重复最后一项。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[list[str]] = []
        self.timeouts: list[float] = []

    def __call__(self, argv, timeout=None):
        self.calls.append([str(a) for a in argv])
        self.timeouts.append(timeout)
        if len(self.responses) > 1:
            return self.responses.pop(0)
        return self.responses[0]


def _status_json(payload) -> tuple[int, str, str]:
    return (0, json.dumps(payload, ensure_ascii=False), "")


def _manager(tmp_path, **kwargs):
    from realtime_voice_chat.danmaku_login import DanmakuLoginManager

    env = kwargs.pop("env", None) or {
        "APPDATA": str(tmp_path / "appdata"),
        "LOCALAPPDATA": str(tmp_path / "localappdata"),
        "USERPROFILE": str(tmp_path / "home"),
    }
    kwargs.setdefault("bit_cli", str(tmp_path / "bit.exe"))
    return DanmakuLoginManager(env=env, **kwargs)


# ---------------------------------------------------------------- CLI 解析序

def test_resolve_bit_cli_override_wins(tmp_path):
    from realtime_voice_chat.danmaku_login import resolve_bit_cli

    env = {"LOCALAPPDATA": str(tmp_path), "USERPROFILE": str(tmp_path)}
    assert resolve_bit_cli(str(tmp_path / "custom.exe"), env=env, which=lambda name: "x") == str(
        tmp_path / "custom.exe"
    )


def test_resolve_bit_cli_prefers_managed_copy_before_path(tmp_path):
    from realtime_voice_chat.danmaku_login import resolve_bit_cli

    managed = tmp_path / "AIVideoStudio" / "external-cli" / "bit" / "bit.exe"
    managed.parent.mkdir(parents=True)
    managed.write_bytes(b"")
    env = {"LOCALAPPDATA": str(tmp_path), "USERPROFILE": str(tmp_path)}
    which = lambda name: str(tmp_path / "path-bit.exe")  # noqa: E731
    assert resolve_bit_cli("", env=env, which=which) == str(managed)


def test_resolve_bit_cli_path_then_winget_then_cargo(tmp_path):
    from realtime_voice_chat.danmaku_login import resolve_bit_cli

    env = {"LOCALAPPDATA": str(tmp_path / "local"), "USERPROFILE": str(tmp_path / "home")}
    which_path = str(tmp_path / "on-path.exe")
    assert resolve_bit_cli("", env=env, which=lambda name: which_path) == which_path

    winget = tmp_path / "local" / "Microsoft" / "WinGet" / "Links" / "bit.exe"
    winget.parent.mkdir(parents=True)
    winget.write_bytes(b"")
    assert resolve_bit_cli("", env=env, which=lambda name: None) == str(winget)

    winget.unlink()
    cargo = tmp_path / "home" / ".cargo" / "bin" / "bit.exe"
    cargo.parent.mkdir(parents=True)
    cargo.write_bytes(b"")
    assert resolve_bit_cli("", env=env, which=lambda name: None) == str(cargo)

    cargo.unlink()
    assert resolve_bit_cli("", env=env, which=lambda name: None) == ""


# ---------------------------------------------------------------- status 解析

def test_status_parses_top_level_is_login_like_real_bit(tmp_path):
    payload = {
        "is_login": True,
        "level": 4,
        "mid": 3546760693680800,
        "uid": "3546760693680800",
        "uname": "测试用户",
        "raw": {"code": 0, "data": {"isLogin": True}},
    }
    runner = FakeRunner([_status_json(payload)])
    manager = _manager(tmp_path, runner=runner)

    result = manager.status()

    assert result["installed"] is True
    assert result["logged_in"] is True
    assert result["uid"] == "3546760693680800"
    assert result["uname"] == "测试用户"
    assert runner.calls == [[str(tmp_path / "bit.exe"), "auth", "status", "--json"]]
    assert runner.timeouts[0] and runner.timeouts[0] > 0


def test_status_parses_data_envelope_logged_in_and_is_login_false(tmp_path):
    runner = FakeRunner([
        _status_json({"ok": True, "data": {"logged_in": True, "uid": 9}}),
        _status_json({"is_login": False}),
    ])
    manager = _manager(tmp_path, runner=runner)

    first = manager.status()
    assert first["logged_in"] is True
    assert first["uid"] == "9"

    second = manager.status()
    assert second["logged_in"] is False


def test_status_garbage_output_is_not_logged_in_with_error(tmp_path):
    runner = FakeRunner([(1, "not json", "boom")])
    manager = _manager(tmp_path, runner=runner)

    result = manager.status()

    assert result["logged_in"] is False
    assert result["installed"] is True
    assert result["error"]


def test_status_missing_cli_reports_not_installed_without_runner(tmp_path):
    runner = FakeRunner([_status_json({"is_login": True})])
    manager = _manager(tmp_path, bit_cli="", runner=runner, which=lambda _n: None, env={
        "APPDATA": str(tmp_path / "a"),
        "LOCALAPPDATA": str(tmp_path / "l"),
        "USERPROFILE": str(tmp_path / "h"),
    })

    result = manager.status()

    assert result["installed"] is False
    assert result["logged_in"] is False
    assert runner.calls == []


# ---------------------------------------------------------------- 扫码登录

def test_begin_qr_reuse_when_already_logged_in_does_not_spawn(tmp_path):
    runner = FakeRunner([_status_json({"is_login": True, "uid": "42", "uname": "已登录"})])
    spawner = FakeSpawner()
    manager = _manager(tmp_path, runner=runner, spawner=spawner)

    result = manager.begin_qr()

    assert result["reuse"] is True
    assert result["state"] == "reuse"
    assert result["logged_in"] is True
    assert spawner.calls == [], "已登录必须复用，不得起第二个 login 子进程"
    assert not (tmp_path / "localappdata" / "dsh-pet-standalone" / "bit-login.lock").exists()


def test_begin_qr_spawns_hidden_login_and_returns_changed_qr_png(tmp_path):
    qr_path = tmp_path / "appdata" / "bit" / "qrcode.png"
    qr_path.parent.mkdir(parents=True)
    qr_path.write_bytes(b"old-qr")  # 旧二维码：基线必须区分
    png = b"\x89PNG\r\n\x1a\nNEW"

    def write_new_qr():
        qr_path.write_bytes(png)
        return FakeProc()

    spawner = FakeSpawner(write_new_qr)
    clock = FakeClock()
    runner = FakeRunner([_status_json({"is_login": False})])
    manager = _manager(
        tmp_path, runner=runner, spawner=spawner, clock=clock,
        sleeper=lambda dt: clock.advance(dt), qr_wait_s=1.0, qr_poll_interval_s=0.1,
    )

    result = manager.begin_qr()

    assert result["state"] == "pending"
    assert result["reuse"] is False
    assert result["qr_png"] == png
    assert len(spawner.calls) == 1
    argv, _kwargs = spawner.calls[0]
    assert argv == [str(tmp_path / "bit.exe"), "auth", "login", "--method", "qr"]
    lock = tmp_path / "localappdata" / "dsh-pet-standalone" / "bit-login.lock"
    assert lock.exists()
    manager.cancel()


def test_default_spawner_uses_devnull_and_create_no_window(monkeypatch):
    from realtime_voice_chat import danmaku_login

    captured = {}

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        captured.update(kwargs)
        return "proc"

    monkeypatch.setattr(danmaku_login.subprocess, "Popen", fake_popen)
    assert danmaku_login._default_spawner(["bit", "auth", "login", "--method", "qr"]) == "proc"
    assert captured["stdin"] is subprocess.DEVNULL
    assert captured["stdout"] is subprocess.DEVNULL
    assert captured["stderr"] is subprocess.DEVNULL
    if sys.platform == "win32":
        assert captured["creationflags"] == 0x08000000


def test_begin_qr_pending_without_new_qr_then_poll_reads_late_qr(tmp_path):
    qr_path = tmp_path / "appdata" / "bit" / "qrcode.png"
    qr_path.parent.mkdir(parents=True)
    qr_path.write_bytes(b"old")
    clock = FakeClock()
    runner = FakeRunner([_status_json({"is_login": False}), _status_json({"is_login": False})])
    manager = _manager(
        tmp_path, runner=runner, spawner=FakeSpawner(), clock=clock,
        sleeper=lambda dt: clock.advance(dt), qr_wait_s=0.3, qr_poll_interval_s=0.1,
    )

    first = manager.begin_qr()
    assert first["state"] == "pending"
    assert first["qr_png"] is None, "二维码未变化时不给字节"

    qr_path.write_bytes(b"new-late-qr")
    second = manager.poll_once()
    assert second["state"] == "pending"
    assert second["qr_png"] == b"new-late-qr"
    manager.cancel()


def test_begin_qr_reuse_false_skips_reuse_even_if_bit_logged_in(tmp_path):
    qr_path = tmp_path / "appdata" / "bit" / "qrcode.png"
    qr_path.parent.mkdir(parents=True)
    qr_path.write_bytes(b"old")
    png = b"\x89PNG\r\n\x1a\nNEW"

    def write_new_qr():
        qr_path.write_bytes(png)
        return FakeProc()

    runner = FakeRunner([_status_json({"is_login": True, "uid": "42", "uname": "旧号"})])
    spawner = FakeSpawner(write_new_qr)
    clock = FakeClock()
    manager = _manager(
        tmp_path, runner=runner, spawner=spawner, clock=clock,
        sleeper=lambda dt: clock.advance(dt), qr_wait_s=1.0, qr_poll_interval_s=0.1,
    )

    result = manager.begin_qr(reuse=False)

    assert result["state"] == "pending"
    assert result["reuse"] is False
    assert len(spawner.calls) == 1
    assert runner.calls == [], "不复用时不需要先跑 status"
    manager.cancel()


def test_concurrent_begin_qr_same_manager_spawns_single_process(tmp_path):
    import threading

    spawn_entered = threading.Event()
    release_spawn = threading.Event()
    second_status = threading.Event()
    status_calls = {"count": 0}

    class _Runner:
        def __call__(self, argv, timeout=None):
            status_calls["count"] += 1
            if status_calls["count"] > 1:
                second_status.set()
            return _status_json({"is_login": False})

    class _Spawner:
        def __init__(self):
            self.calls = []
            self.procs = []

        def __call__(self, argv, **kwargs):
            self.calls.append(argv)
            if len(self.calls) == 1:
                spawn_entered.set()
                release_spawn.wait(2.0)
            proc = FakeProc()
            self.procs.append(proc)
            return proc

    spawner = _Spawner()
    clock = FakeClock()
    manager = _manager(
        tmp_path, runner=_Runner(), spawner=spawner, clock=clock,
        sleeper=lambda dt: clock.advance(dt), qr_wait_s=0.0,
    )
    results: list[dict] = []

    def call():
        results.append(manager.begin_qr())

    t1 = threading.Thread(target=call)
    t1.start()
    assert spawn_entered.wait(2.0)
    t2 = threading.Thread(target=call)
    t2.start()
    second_status.wait(0.2)
    release_spawn.set()
    t1.join(2.0)
    t2.join(2.0)

    assert len(spawner.calls) == 1, "同一管理器并发 begin 不得起第二个 login 进程"
    assert sorted(item["state"] for item in results) == ["pending", "pending"]
    manager.cancel()


def test_cancel_during_spawn_terminates_child_and_releases_lock(tmp_path):
    import threading
    import time

    spawn_entered = threading.Event()
    release_spawn = threading.Event()

    class _Spawner:
        def __init__(self):
            self.calls = []
            self.procs = []

        def __call__(self, argv, **kwargs):
            self.calls.append(argv)
            spawn_entered.set()
            release_spawn.wait(2.0)
            proc = FakeProc()
            self.procs.append(proc)
            return proc

    spawner = _Spawner()
    clock = FakeClock()
    manager = _manager(
        tmp_path, runner=FakeRunner([_status_json({"is_login": False})]),
        spawner=spawner, clock=clock,
        sleeper=lambda dt: (time.sleep(0.01), clock.advance(dt)),
        qr_wait_s=5.0, qr_poll_interval_s=0.1,
    )
    result: dict = {}
    worker = threading.Thread(target=lambda: result.update(manager.begin_qr()))
    worker.start()
    assert spawn_entered.wait(2.0)
    canceller = threading.Thread(target=manager.cancel)
    canceller.start()
    time.sleep(0.05)
    release_spawn.set()
    worker.join(2.0)
    canceller.join(2.0)

    assert result.get("state") == "expired"
    assert spawner.procs and spawner.procs[0].terminated is True
    lock = tmp_path / "localappdata" / "dsh-pet-standalone" / "bit-login.lock"
    assert not lock.exists()


def test_begin_qr_evicts_stale_lock_with_dead_pid(tmp_path):
    lock = tmp_path / "localappdata" / "dsh-pet-standalone" / "bit-login.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("99999999", encoding="utf-8")
    clock = FakeClock()
    spawner = FakeSpawner()
    manager = _manager(
        tmp_path, runner=FakeRunner([_status_json({"is_login": False})]),
        spawner=spawner, clock=clock, sleeper=lambda dt: clock.advance(dt),
        qr_wait_s=0.0,
    )

    result = manager.begin_qr()

    assert result["state"] == "pending"
    assert len(spawner.calls) == 1
    manager.cancel()


def test_login_lock_is_mutually_exclusive_and_released_on_cancel(tmp_path):
    clock = FakeClock()
    runner1 = FakeRunner([_status_json({"is_login": False})])
    spawner1 = FakeSpawner()
    manager1 = _manager(tmp_path, runner=runner1, spawner=spawner1, clock=clock,
                        sleeper=lambda dt: clock.advance(dt), qr_wait_s=0.0)
    assert manager1.begin_qr()["state"] == "pending"

    runner2 = FakeRunner([_status_json({"is_login": False})])
    spawner2 = FakeSpawner()
    manager2 = _manager(tmp_path, runner=runner2, spawner=spawner2, clock=clock,
                        sleeper=lambda dt: clock.advance(dt), qr_wait_s=0.0)
    busy = manager2.begin_qr()

    assert busy["state"] == "busy"
    assert spawner2.calls == [], "持锁期间不得再起 login 子进程"
    assert len(spawner1.calls) == 1

    manager1.cancel()
    lock = tmp_path / "localappdata" / "dsh-pet-standalone" / "bit-login.lock"
    assert not lock.exists()
    assert spawner1.procs[0].terminated is True

    again = manager2.begin_qr()
    assert again["state"] == "pending"
    assert len(spawner2.calls) == 1
    manager2.cancel()


def test_poll_once_serial_status_and_logged_in_cleans_child_and_lock(tmp_path):
    clock = FakeClock()
    runner = FakeRunner([
        _status_json({"is_login": False}),   # begin_qr
        _status_json({"is_login": False}),   # poll 1
        _status_json({"is_login": True, "uid": "42"}),  # poll 2
    ])
    spawner = FakeSpawner()
    manager = _manager(tmp_path, runner=runner, spawner=spawner, clock=clock,
                       sleeper=lambda dt: clock.advance(dt), qr_wait_s=0.0)

    assert manager.begin_qr()["state"] == "pending"
    assert manager.poll_once()["state"] == "pending"

    done = manager.poll_once()
    assert done["state"] == "logged_in"
    assert done["logged_in"] is True
    assert spawner.procs[0].terminated is True
    lock = tmp_path / "localappdata" / "dsh-pet-standalone" / "bit-login.lock"
    assert not lock.exists()
    # 串行 status：每次 poll 恰一次 status 调用
    assert len(runner.calls) == 3


def test_poll_once_expires_after_180s_and_kills_child(tmp_path):
    clock = FakeClock()
    runner = FakeRunner([_status_json({"is_login": False})])
    spawner = FakeSpawner()
    manager = _manager(tmp_path, runner=runner, spawner=spawner, clock=clock,
                       sleeper=lambda dt: clock.advance(dt), qr_wait_s=0.0)

    assert manager.begin_qr()["state"] == "pending"
    clock.advance(181.0)
    result = manager.poll_once()

    assert result["state"] == "expired"
    assert spawner.procs[0].terminated is True
    lock = tmp_path / "localappdata" / "dsh-pet-standalone" / "bit-login.lock"
    assert not lock.exists()


def test_cancel_terminates_own_child_and_is_idempotent(tmp_path):
    clock = FakeClock()
    runner = FakeRunner([_status_json({"is_login": False})])
    spawner = FakeSpawner()
    manager = _manager(tmp_path, runner=runner, spawner=spawner, clock=clock,
                       sleeper=lambda dt: clock.advance(dt), qr_wait_s=0.0)
    assert manager.begin_qr()["state"] == "pending"

    manager.cancel()
    manager.cancel()

    assert spawner.procs[0].terminated is True
    assert manager.poll_once()["state"] == "expired"


def test_begin_qr_spawn_failure_returns_error_and_releases_lock(tmp_path):
    class BoomSpawner:
        def __call__(self, argv, **kwargs):
            raise OSError("no such file")

    clock = FakeClock()
    runner = FakeRunner([_status_json({"is_login": False})])
    manager = _manager(tmp_path, runner=runner, spawner=BoomSpawner(), clock=clock,
                       sleeper=lambda dt: clock.advance(dt), qr_wait_s=0.0)

    result = manager.begin_qr()

    assert result["state"] == "error"
    assert "no such file" in result["detail"] or "启动" in result["detail"]
    lock = tmp_path / "localappdata" / "dsh-pet-standalone" / "bit-login.lock"
    assert not lock.exists()


# ---------------------------------------------------------------- cookie 映射

def test_read_cookie_header_maps_only_five_keys_in_order(tmp_path):
    from realtime_voice_chat.danmaku_login import read_cookie_header, map_cookie_header

    raw = {
        "dede_user_id": "42",
        "dede_user_id_ck_md5": "ignored",
        "sessdata": "S",
        "bili_jct": "J",
        "buvid3": "B3",
        "buvid4": "B4",
        "refresh_token": "ignored",
        "room_id": 0,
        "live_key": "ignored",
    }
    assert map_cookie_header(raw) == (
        "SESSDATA=S; bili_jct=J; DedeUserID=42; buvid3=B3; buvid4=B4"
    )
    assert map_cookie_header({"sessdata": "S", "bili_jct": "J"}) == "SESSDATA=S; bili_jct=J"

    path = tmp_path / "cookies.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    logs: list[str] = []
    assert read_cookie_header(path, log=logs.append) == (
        "SESSDATA=S; bili_jct=J; DedeUserID=42; buvid3=B3; buvid4=B4"
    )
    assert logs == [], "凭据明文不得写日志"


def test_read_cookie_header_retries_partial_write_then_succeeds(tmp_path):
    path = tmp_path / "cookies.json"
    path.write_text('{"sessdata": "S"', encoding="utf-8")  # 写一半
    sleeps: list[float] = []

    def sleeper(dt):
        sleeps.append(dt)
        path.write_text(json.dumps({"sessdata": "S", "bili_jct": "J"}), encoding="utf-8")

    result = read_cookie_header_for_test(path, sleeper=sleeper)
    assert result == "SESSDATA=S; bili_jct=J"
    assert len(sleeps) == 1


def read_cookie_header_for_test(path, sleeper):
    from realtime_voice_chat.danmaku_login import read_cookie_header

    return read_cookie_header(path, sleeper=sleeper)


def test_read_cookie_header_gives_up_after_three_attempts(tmp_path):
    path = tmp_path / "cookies.json"
    path.write_text("not-json", encoding="utf-8")
    sleeps: list[float] = []
    result = read_cookie_header_for_test(path, sleeper=sleeps.append)
    assert result == ""
    assert len(sleeps) == 2, "最多 3 次尝试（中间 2 次重试间隔）"


def test_read_cookie_header_missing_file_returns_empty(tmp_path):
    sleeps: list[float] = []
    assert read_cookie_header_for_test(tmp_path / "missing.json", sleeper=sleeps.append) == ""


# ---------------------------------------------------------------- danmaku_source cookie 生效

class _RecordingSession:
    def __init__(self, routes, responses):
        self.routes = routes
        self.responses = list(responses)
        self.calls: list[dict] = []

    def get(self, url, params=None, headers=None):
        self.calls.append({"url": url, "params": dict(params or {}), "headers": dict(headers or {})})
        for key, payload in self.routes.items():
            if key in url:
                return _Resp(payload)
        return _Resp({})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Resp:
    def __init__(self, payload, status=200):
        self.status = status
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def text(self):
        return json.dumps(self._payload)


def test_fetch_conf_sends_cookie_header_only_when_cookie_given():
    from realtime_voice_chat.danmaku_source import fetch_conf_with_session

    routes = {
        "room/v1/Room/get_info": {"code": 0, "data": {"room_id": 555}},
        "room/v1/Danmu/getConf": {"code": 0, "data": {
            "token": "tok", "host_list": [{"host": "h1", "wss_port": 443}]}},
    }
    cookie = "SESSDATA=S; bili_jct=J; DedeUserID=42; buvid3=B3; buvid4=B4"
    session = _RecordingSession(routes, [])
    conf = asyncio.run(fetch_conf_with_session(session, 6, cookie=cookie))
    assert conf.token == "tok"
    assert session.calls
    for call in session.calls:
        assert call["headers"].get("Cookie") == cookie

    anon_session = _RecordingSession(routes, [])
    asyncio.run(fetch_conf_with_session(anon_session, 6))
    for call in anon_session.calls:
        assert "Cookie" not in call["headers"], "匿名行为不变：不带 Cookie 头"


class _FakeWS:
    def __init__(self):
        self.auth_payload = None

    async def send_bytes(self, data):
        op = struct.unpack(">IHHII", data[:16])[3]
        if op == 7:
            self.auth_payload = json.loads(data[16:].decode("utf-8"))

    async def receive(self):
        await asyncio.Event().wait()


def test_danmaku_source_uses_cookie_for_http_and_auth_payload():
    from realtime_voice_chat.danmaku_source import DanmakuSource, RoomConf

    conf = RoomConf(room_id=100, token="t", host="h", port=443)
    cookie = "SESSDATA=S; bili_jct=J; DedeUserID=42; buvid3=B3; buvid4=B4"
    fetch_kwargs: list[dict] = []
    open_kwargs: list[dict] = []
    ws_holder: list[_FakeWS] = []

    async def fake_fetch(room_id, **kwargs):
        fetch_kwargs.append(dict(kwargs))
        return conf

    def fake_open(conf_arg, **kwargs):
        open_kwargs.append(dict(kwargs))

        @asynccontextmanager
        async def cm():
            ws = _FakeWS()
            ws_holder.append(ws)
            yield ws

        return cm()

    logs: list[str] = []
    source = DanmakuSource(on_event=lambda e: None, log=logs.append)
    source._fetch_conf = fake_fetch
    source._open_ws = fake_open
    source.start({"room_id": 100, "cookie": cookie})
    try:
        import time
        deadline = time.monotonic() + 5.0
        while not (ws_holder and ws_holder[0].auth_payload) and time.monotonic() < deadline:
            time.sleep(0.005)
        assert fetch_kwargs and fetch_kwargs[0].get("cookie") == cookie
        assert open_kwargs and open_kwargs[0].get("cookie") == cookie
        payload = ws_holder[0].auth_payload
        assert payload["uid"] == 42
        assert payload["buvid3"] == "B3"
        assert payload["key"] == "t"
    finally:
        source.stop()


def test_danmaku_source_anonymous_payload_unchanged():
    from realtime_voice_chat.danmaku_source import DanmakuSource, RoomConf

    conf = RoomConf(room_id=100, token="t", host="h", port=443)
    fetch_kwargs: list[dict] = []
    open_kwargs: list[dict] = []
    ws_holder: list[_FakeWS] = []

    async def fake_fetch(room_id, **kwargs):
        fetch_kwargs.append(dict(kwargs))
        return conf

    def fake_open(conf_arg, **kwargs):
        open_kwargs.append(dict(kwargs))

        @asynccontextmanager
        async def cm():
            ws = _FakeWS()
            ws_holder.append(ws)
            yield ws

        return cm()

    source = DanmakuSource(on_event=lambda e: None, log=lambda _m: None)
    source._fetch_conf = fake_fetch
    source._open_ws = fake_open
    source.start({"room_id": 100})
    try:
        import time
        deadline = time.monotonic() + 5.0
        while not (ws_holder and ws_holder[0].auth_payload) and time.monotonic() < deadline:
            time.sleep(0.005)
        assert fetch_kwargs == [{}], "匿名不带 cookie 关键字"
        assert open_kwargs == [{}]
        assert ws_holder[0].auth_payload == {
            "uid": 0, "roomid": 100, "protover": 2,
            "platform": "web", "type": 2, "key": "t",
        }
    finally:
        source.stop()


# ---------------------------------------------------------------- 设置页 + 登录弹窗

@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


class _StubConfig:
    def __init__(self, data=None):
        self.data = dict(data or {})
        self.writes: list[tuple[str, object]] = []

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.writes.append((key, value))
        self.data[key] = value


@pytest.fixture
def ui_env(qapp, monkeypatch):
    from pet.voice_chat import settings_page

    monkeypatch.setattr(settings_page, "input_devices", lambda: [])
    monkeypatch.setattr(settings_page, "output_devices", lambda: [])
    monkeypatch.setattr(settings_page.tts_secrets, "get", lambda ref: "")
    monkeypatch.setattr(settings_page.tts_secrets, "persisted", lambda ref: False)
    saved: dict[str, str] = {}
    monkeypatch.setattr(
        settings_page.tts_secrets, "set",
        lambda ref, value: saved.__setitem__(ref, value) or True,
    )
    monkeypatch.setattr(settings_page.tts_secrets, "clear", lambda ref: saved.pop(ref, None))
    monkeypatch.setattr(settings_page, "LOGIN_POLL_INTERVAL_S", 0.01)
    monkeypatch.setattr(settings_page, "_query_bili_status", lambda: {
        "installed": True, "logged_in": False, "uid": "", "uname": "",
        "version": "1.0.4", "cli": "", "error": "", "hint": "",
    })
    monkeypatch.setattr(settings_page, "_query_douyin_status", lambda: {
        "installed": True, "running": True, "owned": False,
        "version": "2.4.1", "error": "", "hint": "",
    })
    return saved


_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


class _FakeLoginManager:
    def __init__(self, begin_state, poll_states=(), cookie=""):
        self.begin_state = dict(begin_state)
        self.poll_states = [dict(s) for s in poll_states]
        self.cookie = cookie
        self.cancelled = False
        self.polls = 0

    def begin_qr(self):
        return dict(self.begin_state)

    def poll_once(self):
        self.polls += 1
        if self.poll_states:
            return dict(self.poll_states.pop(0))
        return {"state": "pending", "qr_png": None}

    def cancel(self):
        self.cancelled = True

    def read_cookie_header(self):
        return self.cookie


def _new_page(data=None):
    from pet.voice_chat.settings_page import VoiceChatSettingsPage

    cfg = _StubConfig(data)
    page = VoiceChatSettingsPage(cfg)
    page.show()
    import time
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and getattr(page, "_status_inflight", 0) > 0:
        QApplication.processEvents()
        time.sleep(0.01)
    QApplication.processEvents()
    return page, cfg


def test_danmaku_login_row_and_cli_path_row_exist(ui_env):
    page, cfg = _new_page({"voice_chat_danmaku_platform": "bili"})
    try:
        assert "voice_chat_danmaku_login" in page.rows
        assert "voice_chat_danmaku_cli_path" in page.rows
        assert page.danmaku_login_btn.text() == "扫码登录"
        assert page.danmaku_login_status.text()
        assert page.danmaku_cli_path_edit.text() == ""
        page.danmaku_cli_path_edit.setText(r"  D:\tools\bit.exe  ")
        page.apply_to_config()
        assert cfg.data["voice_chat_danmaku_cli_path"] == r"D:\tools\bit.exe"
    finally:
        page.close()


def test_danmaku_login_and_cli_rows_hidden_when_platform_off(ui_env):
    page, _ = _new_page({"voice_chat_danmaku_platform": "bili"})
    try:
        assert page.rows["voice_chat_danmaku_login"].isVisible()
        assert page.rows["voice_chat_danmaku_cli_path"].isHidden() is False
        page.danmaku_platform_select.setCurrentData("off")
        from PySide6.QtWidgets import QApplication
        QApplication.processEvents()
        assert not page.rows["voice_chat_danmaku_login"].isVisible()
        assert page.rows["voice_chat_danmaku_cli_path"].isHidden() is True
    finally:
        page.close()


def test_scan_login_reuse_saves_cookie_and_reports_reuse(ui_env, monkeypatch):
    from pet.voice_chat import settings_page

    fake = _FakeLoginManager(
        {"state": "reuse", "reuse": True, "logged_in": True},
        cookie="SESSDATA=S; bili_jct=J; DedeUserID=42; buvid3=B3; buvid4=B4",
    )
    seen: list[tuple] = []

    def factory(cfg, override):
        seen.append((cfg, override))
        return fake

    monkeypatch.setattr(settings_page, "_make_danmaku_login_manager", factory)
    page, cfg = _new_page({"voice_chat_danmaku_platform": "bili"})
    try:
        page.danmaku_cli_path_edit.setText(r"  D:\tools\bit.exe  ")
        page.danmaku_login_btn.click()
        assert seen == [(page.config, r"D:\tools\bit.exe")]
        assert ui_env[settings_page.DANMAKU_COOKIE_REF] == (
            "SESSDATA=S; bili_jct=J; DedeUserID=42; buvid3=B3; buvid4=B4"
        )
        assert "B站已就绪" in page.danmaku_login_status.text()
        assert "提取台" not in page.danmaku_login_status.text()
        assert "voice_chat_danmaku_cookie" not in cfg.data
    finally:
        page.close()


def test_scan_login_success_polls_until_logged_in_and_saves_cookie(ui_env, monkeypatch):
    from pet.voice_chat import settings_page

    fake = _FakeLoginManager(
        {"state": "pending", "qr_png": _TINY_PNG},
        poll_states=[{"state": "pending", "qr_png": None}, {"state": "logged_in", "logged_in": True}],
        cookie="SESSDATA=S; buvid3=B3",
    )
    monkeypatch.setattr(settings_page, "_make_danmaku_login_manager", lambda cfg, override: fake)
    page, _ = _new_page({"voice_chat_danmaku_platform": "bili"})
    try:
        page.danmaku_login_btn.click()
        assert ui_env[settings_page.DANMAKU_COOKIE_REF] == "SESSDATA=S; buvid3=B3"
        assert fake.polls >= 1
    finally:
        page.close()


def test_login_dialog_shows_qr_and_cancel_stops_manager(ui_env):
    from pet.voice_chat.danmaku_login_dialog import DanmakuLoginDialog
    from PySide6.QtWidgets import QApplication
    import time

    fake = _FakeLoginManager({"state": "pending", "qr_png": _TINY_PNG})
    dialog = DanmakuLoginDialog(fake, poll_interval_s=0.05)
    dialog.show()
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            QApplication.processEvents()
            if not dialog.qr_label.pixmap().isNull():
                break
            time.sleep(0.01)
        assert not dialog.qr_label.pixmap().isNull()
        dialog.reject()
        QApplication.processEvents()
    finally:
        dialog.close()
    assert fake.cancelled is True


def test_login_dialog_passes_reuse_false_to_manager(qapp):
    import time
    from pet.voice_chat.danmaku_login_dialog import DanmakuLoginDialog
    from PySide6.QtWidgets import QApplication

    class _Manager:
        def __init__(self):
            self.reuse_args: list[bool] = []
            self.cancelled = False

        def begin_qr(self, reuse=True):
            self.reuse_args.append(reuse)
            return {"state": "pending", "qr_png": None}

        def poll_once(self):
            return {"state": "pending", "qr_png": None}

        def cancel(self):
            self.cancelled = True

        def read_cookie_header(self):
            return ""

    manager = _Manager()
    dialog = DanmakuLoginDialog(manager, poll_interval_s=0.05, reuse=False)
    dialog.show()
    try:
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not manager.reuse_args:
            QApplication.processEvents()
            time.sleep(0.01)
        assert manager.reuse_args == [False]
    finally:
        dialog.reject()
        dialog.close()


def test_login_dialog_retry_waits_old_worker_before_new_begin(qapp):
    import threading
    import time
    from pet.voice_chat.danmaku_login_dialog import DanmakuLoginDialog
    from PySide6.QtWidgets import QApplication

    release_first = threading.Event()
    first_started = threading.Event()
    state = {"active": 0, "max_active": 0, "begins": 0}

    class _SlowManager:
        def begin_qr(self):
            state["begins"] += 1
            call_no = state["begins"]
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            try:
                if call_no == 1:
                    first_started.set()
                    release_first.wait(2.0)
                    return {"state": "expired",
                            "detail": "二维码已过期，请重新获取二维码"}
                return {"state": "pending", "qr_png": None}
            finally:
                state["active"] -= 1

        def poll_once(self):
            return {"state": "pending", "qr_png": None}

        def cancel(self):
            pass

        def read_cookie_header(self):
            return ""

    dialog = DanmakuLoginDialog(_SlowManager(), poll_interval_s=0.05)
    dialog.show()
    try:
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not first_started.is_set():
            QApplication.processEvents()
            time.sleep(0.01)
        assert first_started.is_set()
        dialog._restart_login()
        QApplication.processEvents()
        time.sleep(0.05)
        assert state["begins"] == 1, "旧 worker 未退出前不得启动新一轮 begin_qr"
        release_first.set()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and state["begins"] < 2:
            QApplication.processEvents()
            time.sleep(0.01)
        assert state["begins"] == 2
        assert state["max_active"] == 1
    finally:
        release_first.set()
        dialog.reject()
        dialog.close()


def test_manual_cookie_paste_wording_removed():
    """Cookie 只在后台存：UI/结果文案不再引导手动粘贴，改为重新扫码登录。"""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for rel in ("pet/voice_chat/danmaku_login_dialog.py", "realtime_voice_chat/danmaku_login.py"):
        text = (root / rel).read_text(encoding="utf-8")
        assert "手动粘贴" not in text, rel
    from realtime_voice_chat import danmaku_login

    result = danmaku_login.auto_config(object(), secrets=object(), cookie_header="", save=False)
    assert "重新扫码" in result["detail"]
    assert "手动粘贴" not in result["detail"]
