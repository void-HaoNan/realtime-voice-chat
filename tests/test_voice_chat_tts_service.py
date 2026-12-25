import pytest
# -*- coding: utf-8 -*-
"""GptSovitsServiceManager：本地 TTS 服务生命周期（Popen/TCP/状态文件边界 mock，纯逻辑真测）。

覆盖：所有权（用户自启绝不接管/绝不杀）、重入 no-op、启动就绪/超时/子进程早退/目录缺失降级、
状态文件原子落盘与重读保守化、默认 TCP probe 真实连通。
"""
import json
import os
import socket
import subprocess
import sys
import threading
import time

from realtime_voice_chat.tts_service import GptSovitsServiceManager, _default_popen

URL = "http://127.0.0.1:9880"


class FakeProc:
    """subprocess.Popen 的最小替身（只覆盖管理器用到的成员）。"""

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
    """记录调用参数的 popen 边界；on_start 可模拟「进程起来后端口才监听」。"""

    def __init__(self, proc=None, on_start=None):
        self.proc = proc or FakeProc()
        self.on_start = on_start
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append((list(cmd), dict(kwargs)))
        if self.on_start is not None:
            self.on_start()
        return self.proc


def make_service_dir(tmp_path):
    """造一个「看起来装好了」的整合包目录。"""
    root = tmp_path / "GPT-SoVITS-v5"
    (root / "runtime").mkdir(parents=True)
    (root / "runtime" / "python.exe").write_bytes(b"")
    (root / "api_v2.py").write_text("", encoding="utf-8")
    return root


def make_manager(tmp_path, service_dir, *, probe=None, popen=None, url=URL, **kwargs):
    logs = []
    manager = GptSovitsServiceManager(
        service_dir=str(service_dir),
        url=url,
        status_path=str(tmp_path / "voice-tts-service.json"),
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


def read_status_file(tmp_path):
    path = tmp_path / "voice-tts-service.json"
    assert path.exists()
    return json.loads(path.read_text(encoding="utf-8"))


def test_defaults_are_stopped_and_not_owned(tmp_path):
    manager = make_manager(tmp_path, tmp_path / "missing")
    status = manager.status()
    assert status["state"] == "stopped"
    assert status["owned"] is False
    assert status["pid"] is None
    assert status["url"] == URL
    assert status["reason"] == ""
    assert isinstance(status["updated_at"], str) and status["updated_at"]


def test_externally_started_service_is_never_owned_or_killed(tmp_path):
    """端口已在跑：只认状态，不接管、不启动、不 terminate。"""
    popen = FakePopen()
    manager = make_manager(tmp_path, make_service_dir(tmp_path), probe=lambda: True, popen=popen)

    manager.ensure_running()

    status = manager.status()
    assert status["state"] == "running"
    assert status["owned"] is False
    assert status["pid"] is None
    assert popen.calls == []

    manager.stop_owned()
    assert manager.status()["state"] == "running"  # 外部进程原样保留
    assert popen.calls == []


def test_ensure_running_spawns_then_reports_running_owned(tmp_path):
    service_dir = make_service_dir(tmp_path)
    started = {"value": False}
    popen = FakePopen(on_start=lambda: started.update(value=True))
    manager = make_manager(tmp_path, service_dir, probe=lambda: started["value"], popen=popen)

    manager.ensure_running()

    status = wait_state(manager, "running")
    assert status["owned"] is True
    assert status["pid"] == 4321
    assert status["reason"] == ""

    assert len(popen.calls) == 1
    cmd, kwargs = popen.calls[0]
    assert cmd == [str(service_dir / "runtime" / "python.exe"),
                   "api_v2.py", "-a", "127.0.0.1", "-p", "9880"]
    assert kwargs["cwd"] == str(service_dir)
    assert kwargs["env"]["CUDAGraph"] == "0"
    if os.name == "nt":
        assert kwargs["creationflags"] == 0x08000000  # CREATE_NO_WINDOW


def test_spawn_disables_cuda_graph_without_mutating_parent_env(tmp_path, monkeypatch):
    monkeypatch.setenv("CUDAGraph", "1")
    monkeypatch.setenv("DSH_TTS_ENV_SENTINEL", "keep-me")
    service_dir = make_service_dir(tmp_path)
    started = {"value": False}
    popen = FakePopen(on_start=lambda: started.update(value=True))
    manager = make_manager(tmp_path, service_dir, probe=lambda: started["value"], popen=popen)

    manager.ensure_running()
    wait_state(manager, "running")

    env = popen.calls[0][1]["env"]
    assert env["CUDAGraph"] == "0"
    assert env["DSH_TTS_ENV_SENTINEL"] == "keep-me"
    assert os.environ["CUDAGraph"] == "1"
    assert os.environ["DSH_TTS_ENV_SENTINEL"] == "keep-me"


def test_default_popen_writes_server_output_to_log_file(tmp_path):
    log_file = tmp_path / "logs" / "voice-tts-server.log"
    cmd = [
        sys.executable, "-c",
        "import sys; sys.stdout.write('stdout-line\\n'); sys.stderr.write('traceback-line\\n')",
    ]
    proc = _default_popen(cmd, cwd=str(tmp_path), log_path=str(log_file))
    assert proc.wait(timeout=15) == 0
    deadline = time.monotonic() + 3.0
    content = ""
    while time.monotonic() < deadline:
        content = log_file.read_text(encoding="utf-8", errors="replace") if log_file.exists() else ""
        if "stdout-line" in content and "traceback-line" in content:
            break
        time.sleep(0.02)
    assert "stdout-line" in content
    assert "traceback-line" in content


def test_reentry_while_starting_is_noop(tmp_path):
    service_dir = make_service_dir(tmp_path)
    popen = FakePopen()
    manager = make_manager(tmp_path, service_dir, probe=lambda: False, popen=popen,
                           ready_timeout_s=5.0, poll_interval_s=0.01)

    manager.ensure_running()
    wait_state(manager, "starting")
    manager.ensure_running()  # 重入：不得再起第二个进程
    manager.ensure_running()

    # 事件同步：等启动线程真把 Popen 句柄登记上（starting 置位先于 Popen，
    # 负载下直接 stop 会走「句柄未登记」取消分支，terminated 异步才到）
    deadline = time.monotonic() + 5.0
    while not popen.calls and time.monotonic() < deadline:
        time.sleep(0.005)
    assert len(popen.calls) == 1
    assert manager.status()["state"] == "starting"

    manager.stop_owned()
    assert manager.status()["state"] == "stopped"
    deadline = time.monotonic() + 5.0
    while popen.proc.terminated != 1 and time.monotonic() < deadline:
        time.sleep(0.005)
    assert popen.proc.terminated == 1


def test_reentry_while_running_owned_is_noop(tmp_path):
    service_dir = make_service_dir(tmp_path)
    started = {"value": False}
    popen = FakePopen(on_start=lambda: started.update(value=True))
    manager = make_manager(tmp_path, service_dir, probe=lambda: started["value"], popen=popen)

    manager.ensure_running()
    wait_state(manager, "running")
    manager.ensure_running()
    assert len(popen.calls) == 1

    manager.stop_owned()


def test_start_timeout_marks_failed_and_cleans_child(tmp_path):
    service_dir = make_service_dir(tmp_path)
    popen = FakePopen()
    manager = make_manager(tmp_path, service_dir, probe=lambda: False, popen=popen,
                           ready_timeout_s=0.05, poll_interval_s=0.01)

    manager.ensure_running()

    status = wait_state(manager, "failed")
    assert status["owned"] is False
    assert status["pid"] is None
    assert "超时" in status["reason"]
    assert popen.proc.terminated == 1

    saved = read_status_file(tmp_path)
    assert saved["state"] == "failed"
    assert "超时" in saved["reason"]
    assert saved["owned"] is False


def test_failed_state_is_visible_when_service_dir_missing(tmp_path):
    popen = FakePopen()
    manager = make_manager(tmp_path, tmp_path / "nope", probe=lambda: False, popen=popen)

    manager.ensure_running()  # 不抛不崩

    status = manager.status()
    assert status["state"] == "failed"
    assert "目录" in status["reason"]
    assert status["owned"] is False
    assert popen.calls == []
    assert read_status_file(tmp_path)["state"] == "failed"


def test_failed_state_when_runtime_python_missing(tmp_path):
    service_dir = tmp_path / "GPT-SoVITS-v5"
    service_dir.mkdir()
    (service_dir / "api_v2.py").write_text("", encoding="utf-8")
    popen = FakePopen()
    manager = make_manager(tmp_path, service_dir, probe=lambda: False, popen=popen)

    manager.ensure_running()

    status = manager.status()
    assert status["state"] == "failed"
    assert "python" in status["reason"]
    assert popen.calls == []


def test_failed_state_when_api_script_missing(tmp_path):
    service_dir = tmp_path / "GPT-SoVITS-v5"
    (service_dir / "runtime").mkdir(parents=True)
    (service_dir / "runtime" / "python.exe").write_bytes(b"")
    popen = FakePopen()
    manager = make_manager(tmp_path, service_dir, probe=lambda: False, popen=popen)

    manager.ensure_running()

    assert manager.status()["state"] == "failed"
    assert "api_v2.py" in manager.status()["reason"]
    assert popen.calls == []


def test_spawn_exception_degrades_to_failed(tmp_path):
    service_dir = make_service_dir(tmp_path)

    def boom(cmd, **kwargs):
        raise OSError("拒绝访问")

    manager = make_manager(tmp_path, service_dir, probe=lambda: False, popen=boom)
    manager.ensure_running()

    status = wait_state(manager, "failed")
    assert "启动失败" in status["reason"]
    assert status["owned"] is False
    assert status["pid"] is None


def test_child_exit_before_ready_degrades_to_failed(tmp_path):
    service_dir = make_service_dir(tmp_path)
    proc = FakeProc()
    proc.returncode = 3
    popen = FakePopen(proc=proc)
    manager = make_manager(tmp_path, service_dir, probe=lambda: False, popen=popen,
                           ready_timeout_s=5.0, poll_interval_s=0.01)

    manager.ensure_running()

    status = wait_state(manager, "failed")
    assert "退出码 3" in status["reason"]
    assert status["owned"] is False


def test_stop_owned_terminates_and_marks_stopped(tmp_path):
    service_dir = make_service_dir(tmp_path)
    started = {"value": False}
    popen = FakePopen(on_start=lambda: started.update(value=True))
    manager = make_manager(tmp_path, service_dir, probe=lambda: started["value"], popen=popen)

    manager.ensure_running()
    wait_state(manager, "running")
    manager.stop_owned()

    status = manager.status()
    assert status["state"] == "stopped"
    assert status["owned"] is False
    assert status["pid"] is None
    assert popen.proc.terminated == 1
    assert popen.proc.waited >= 1

    saved = read_status_file(tmp_path)
    assert saved["state"] == "stopped"
    assert saved["owned"] is False
    assert saved["pid"] is None


def test_spawn_adopts_child_process_and_adopt_failure_is_nonfatal(tmp_path):
    """子进程必须交给宿主收养钩子（Job Object）以便父进程被强杀时一并回收。"""
    service_dir = make_service_dir(tmp_path)
    started = {"value": False}
    popen = FakePopen(on_start=lambda: started.update(value=True))
    adopted = []
    manager = make_manager(tmp_path, service_dir, probe=lambda: started["value"],
                           popen=popen, adopt=lambda proc: adopted.append(proc))
    manager.ensure_running()
    wait_state(manager, "running")
    try:
        assert adopted == [popen.proc]

        def boom(_proc):
            raise RuntimeError("adopt failed")

        second = tmp_path / "second"
        second.mkdir()
        started2 = {"value": False}
        popen2 = FakePopen(on_start=lambda: started2.update(value=True))
        manager2 = make_manager(second, service_dir, probe=lambda: started2["value"],
                                popen=popen2, adopt=boom)
        manager2.ensure_running()
        wait_state(manager2, "running")
        assert popen2.calls, "收养钩子抛异常不得阻断服务启动"
        manager2.stop_owned()
    finally:
        manager.stop_owned()


def test_stop_owned_is_noop_before_any_start(tmp_path):
    popen = FakePopen()
    manager = make_manager(tmp_path, make_service_dir(tmp_path), probe=lambda: False, popen=popen)

    manager.stop_owned()

    assert manager.status()["state"] == "stopped"
    assert popen.calls == []


def test_stop_during_spawn_cancels_the_orphan(tmp_path):
    """Popen 尚未返回时 stop_owned：取消启动，线程就地终止自己刚拉起的子进程。"""
    gate = threading.Event()
    holder = {}

    def slow_popen(cmd, **kwargs):
        gate.wait(5)
        proc = FakeProc()
        holder["proc"] = proc
        return proc

    manager = make_manager(tmp_path, make_service_dir(tmp_path),
                           probe=lambda: False, popen=slow_popen, ready_timeout_s=5.0,
                           poll_interval_s=0.01)
    manager.ensure_running()
    wait_state(manager, "starting")

    manager.stop_owned()
    assert manager.status()["state"] == "stopped"

    gate.set()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and holder.get("proc") is None:
        time.sleep(0.01)
    assert holder["proc"] is not None
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and holder["proc"].terminated == 0:
        time.sleep(0.01)
    assert holder["proc"].terminated == 1
    assert manager.status()["state"] == "stopped"  # 取消后不得被 worker 改回 running


def test_old_worker_generation_cannot_overwrite_new_state_or_orphan(tmp_path):
    service_dir = make_service_dir(tmp_path)
    gate = threading.Event()
    procs = {}
    calls = []
    started = {"value": False}

    def popen(cmd, **kwargs):
        calls.append(cmd)
        if len(calls) == 1:
            gate.wait(5)
            proc = FakeProc(pid=1111)
            procs["old"] = proc
            return proc
        proc = FakeProc(pid=2222)
        procs["new"] = proc
        started["value"] = True
        return proc

    manager = make_manager(tmp_path, service_dir, probe=lambda: started["value"],
                           popen=popen, ready_timeout_s=5.0, poll_interval_s=0.01)
    manager.ensure_running()
    wait_state(manager, "starting")
    deadline = time.monotonic() + 5.0
    while len(calls) < 1 and time.monotonic() < deadline:
        time.sleep(0.005)
    assert len(calls) == 1
    old_cancel = manager._cancel

    begin = time.monotonic()
    manager.stop_owned()
    assert time.monotonic() - begin < 2.0  # join 有界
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


def test_status_file_is_atomic_and_has_frozen_keys(tmp_path):
    service_dir = make_service_dir(tmp_path)
    started = {"value": False}
    popen = FakePopen(on_start=lambda: started.update(value=True))
    manager = make_manager(tmp_path, service_dir, probe=lambda: started["value"], popen=popen)

    manager.ensure_running()
    wait_state(manager, "running")

    saved = read_status_file(tmp_path)
    assert set(saved) == {"state", "pid", "owned", "url", "reason", "updated_at"}
    assert saved["state"] == "running"
    assert saved["pid"] == 4321
    assert saved["owned"] is True
    assert saved["url"] == URL
    assert not (tmp_path / "voice-tts-service.json.tmp").exists()

    manager.stop_owned()


def test_restored_status_is_conservative_about_ownership(tmp_path):
    """进程重启后读回上次 running，但绝不认领 pid：stop_owned 不杀外部进程。"""
    path = tmp_path / "voice-tts-service.json"
    path.write_text(json.dumps({
        "state": "running", "pid": 9999, "owned": True,
        "url": URL, "reason": "", "updated_at": "2026-12-17 10:00:00",
    }, ensure_ascii=False), encoding="utf-8")

    manager = make_manager(tmp_path, make_service_dir(tmp_path), probe=lambda: True)

    status = manager.status()
    assert status["state"] == "running"
    assert status["owned"] is False
    assert status["pid"] is None

    manager.stop_owned()
    assert manager.status()["state"] == "running"  # 非本次启动 → 原样保留
    assert read_status_file(tmp_path)["owned"] is True  # 未写回、未改写


def test_restored_starting_collapses_to_stopped(tmp_path):
    path = tmp_path / "voice-tts-service.json"
    path.write_text(json.dumps({
        "state": "starting", "pid": 9999, "owned": True,
        "url": URL, "reason": "", "updated_at": "2026-12-17 10:00:00",
    }, ensure_ascii=False), encoding="utf-8")

    manager = make_manager(tmp_path, make_service_dir(tmp_path))
    assert manager.status()["state"] == "stopped"
    assert manager.status()["pid"] is None


def test_corrupt_status_file_is_ignored(tmp_path):
    (tmp_path / "voice-tts-service.json").write_text("{not json", encoding="utf-8")
    manager = make_manager(tmp_path, make_service_dir(tmp_path))
    assert manager.status()["state"] == "stopped"


def test_default_probe_uses_real_tcp_connect(tmp_path):
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    manager = make_manager(tmp_path, tmp_path, url=f"http://127.0.0.1:{port}")

    assert manager.probe() is True
    server.close()
    assert manager.probe() is False


# 纯逻辑核心层（无 Qt）：快门禁 pytest -m core（2026-12-18 分层）
pytestmark = pytest.mark.core
