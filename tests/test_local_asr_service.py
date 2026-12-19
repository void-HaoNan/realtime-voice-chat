# -*- coding: utf-8 -*-
"""本地语音转写服务管理器：状态机、模型发现、拉起参数与所有权边界（无 Qt、无真实进程）。"""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from realtime_voice_chat import asr_service as svc
from realtime_voice_chat.asr_service import (
    DEFAULT_URL,
    QWEN3_DEFAULT_URL,
    QWEN3_STATE_FILE_NAME,
    STATE_FILE_NAME,
    VALID_STATES,
    LocalAsrServiceManager,
    find_local_asr_model,
    find_qwen3_asr_model,
    probe_local_asr,
)

pytestmark = pytest.mark.core


# ------------------------------------------------------------------ 夹具/桩


def make_model(root):
    directory = root / "model"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "model.bin").write_bytes(b"model")
    return directory


def write_status(path, **payload):
    state = {
        "state": "stopped",
        "pid": None,
        "owned": False,
        "url": DEFAULT_URL,
        "reason": "",
        "model_path": "",
        "device": "cpu",
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    state.update(payload)
    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    return state


def read_status(path):
    return json.loads(path.read_text(encoding="utf-8"))


def healthy_probe(_url):
    return {
        "healthy": True,
        "kind": "ok",
        "status": 200,
        "data": {"ok": True, "ready": True, "engine": "faster-whisper",
                 "model": "/model", "device": "cpu"},
        "error": "",
    }


def refused_probe(_url):
    return {"healthy": False, "kind": "refused", "status": None, "data": None,
            "error": "connection refused"}


def timeout_probe(_url):
    return {"healthy": False, "kind": "timeout", "status": None, "data": None,
            "error": "timed out"}


def http_503_loading(_url):
    return {
        "healthy": False,
        "kind": "http",
        "status": 503,
        "data": {"ok": False, "ready": False, "error": "模型加载中", "loading": True},
        "error": "模型加载中",
    }


def http_503_failed(_url):
    return {
        "healthy": False,
        "kind": "http",
        "status": 503,
        "data": {"ok": False, "ready": False,
                 "error": "本地语音转写模型加载失败：bad", "loading": False},
        "error": "本地语音转写模型加载失败：bad",
    }


class FakeProc:
    def __init__(self, pid=4321):
        self.pid = pid
        self.returncode = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


def build_manager(tmp_path, *, model_dir=None, status_path=None, **overrides):
    kwargs = {
        "status_path": str(status_path or (tmp_path / STATE_FILE_NAME)),
        "config_dir": str(tmp_path),
        "model_dir": str(model_dir) if model_dir is not None else "",
        "device": "cpu",
        "dependency_check": lambda: True,
        "health_probe": refused_probe,
        "poll_interval_s": 0.01,
        "start_timeout_s": 3.0,
        "log": lambda *_a, **_k: None,
    }
    kwargs.update(overrides)
    return LocalAsrServiceManager(**kwargs)


def wait_for(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


# ------------------------------------------------------------------ 模型发现


def test_find_local_asr_model_explicit_and_env(tmp_path, monkeypatch):
    monkeypatch.delenv("LOCAL_ASR_MODEL_DIR", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    explicit = make_model(tmp_path / "explicit")
    assert find_local_asr_model(str(explicit), config_dir=str(tmp_path / "empty")) == str(explicit)
    # 显式目录无效时落到环境变量
    env_dir = make_model(tmp_path / "env")
    monkeypatch.setenv("LOCAL_ASR_MODEL_DIR", str(env_dir))
    assert find_local_asr_model(str(tmp_path / "missing"),
                                config_dir=str(tmp_path / "empty")) == str(env_dir)
    # 指向 model.bin 文件本身也认
    assert find_local_asr_model(str(env_dir / "model.bin"),
                                config_dir=str(tmp_path / "empty")) == str(env_dir)


def test_find_local_asr_model_aivideostudio_snapshot_layout(tmp_path, monkeypatch):
    monkeypatch.delenv("LOCAL_ASR_MODEL_DIR", raising=False)
    local = tmp_path / "LocalAppData"
    snapshot = (local / "AIVideoStudio" / "cache" / "models"
                / "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo"
                / "snapshots" / "abc123")
    snapshot.mkdir(parents=True)
    (snapshot / "model.bin").write_bytes(b"model")
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    found = find_local_asr_model("", config_dir=str(tmp_path / "empty-config"))
    assert found == str(snapshot)


def test_find_local_asr_model_direct_snapshot_and_app_models(tmp_path, monkeypatch):
    monkeypatch.delenv("LOCAL_ASR_MODEL_DIR", raising=False)
    local = tmp_path / "LocalAppData"
    direct = local / "dsh-pet-standalone" / "models" / "snapshots" / "s1"
    direct.mkdir(parents=True)
    (direct / "model.bin").write_bytes(b"model")
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    assert find_local_asr_model("", config_dir=str(tmp_path / "empty")) == str(direct)


def test_find_local_asr_model_config_dir_and_service_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("LOCAL_ASR_MODEL_DIR", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    config_dir = tmp_path / "cfg"
    model_dir = config_dir / "models" / "faster-whisper"
    model_dir.mkdir(parents=True)
    (model_dir / "model.bin").write_bytes(b"model")
    assert find_local_asr_model("", config_dir=str(config_dir)) == str(model_dir)
    # 清掉 config 候选，只看 service_dir
    service_dir = tmp_path / "service"
    service_dir.mkdir()
    (service_dir / "model.bin").write_bytes(b"model")
    assert find_local_asr_model("", config_dir=str(tmp_path / "none"),
                                service_dir=str(service_dir)) == str(service_dir)


def test_find_local_asr_model_none(tmp_path, monkeypatch):
    monkeypatch.delenv("LOCAL_ASR_MODEL_DIR", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    assert find_local_asr_model("", config_dir=str(tmp_path)) == ""


# ------------------------------------------------------------------ 状态机


def test_status_not_installed(tmp_path):
    manager = build_manager(tmp_path, dependency_check=lambda: False)
    status = manager.status()
    assert status["state"] == "not_installed"
    assert status["installed"] is False
    assert status["dependency"] is False
    assert "faster-whisper" in status["reason"]
    assert set(("state", "owned", "url", "reason", "installed", "dependency",
                "model_path", "model_found", "device")).issubset(status)


def test_status_model_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(svc, "find_local_asr_model", lambda *a, **k: "")
    manager = build_manager(tmp_path)
    status = manager.status()
    assert status["state"] == "model_missing"
    assert status["model_found"] is False
    assert status["model_path"] == ""
    assert "模型" in status["reason"]


def test_status_stopped(tmp_path):
    model = make_model(tmp_path)
    manager = build_manager(tmp_path, model_dir=model)
    status = manager.status()
    assert status["state"] == "stopped"
    assert status["owned"] is False
    assert status["model_found"] is True
    assert status["model_path"] == str(model)
    assert "未启动" in status["reason"]


def test_status_external_service_dir_installed_but_not_running(tmp_path):
    """已安装的外部本地转写服务目录：缺内置依赖也应按「已安装未启动」展示并带原因。"""
    service_dir = tmp_path / "external-asr"
    service_dir.mkdir()
    (service_dir / "start_asr.bat").write_text("@echo off", encoding="utf-8")
    manager = build_manager(tmp_path, service_dir=str(service_dir),
                            dependency_check=lambda: False)
    status = manager.status()
    assert status["state"] == "stopped"
    assert status["installed"] is True
    assert status["dependency"] is False
    assert status["external_service"] is True
    assert "服务目录" in status["reason"]
    with pytest.raises(RuntimeError, match="服务目录"):
        manager.ensure_running()


def test_status_external_service_running_is_read(tmp_path):
    service_dir = tmp_path / "external-asr"
    service_dir.mkdir()
    (service_dir / "asr_server.py").write_text("", encoding="utf-8")
    manager = build_manager(tmp_path, service_dir=str(service_dir),
                            dependency_check=lambda: False,
                            health_probe=healthy_probe)
    status = manager.status()
    assert status["state"] == "running"
    assert status["installed"] is True


def test_status_running_external(tmp_path):
    model = make_model(tmp_path)
    manager = build_manager(tmp_path, model_dir=model, health_probe=healthy_probe)
    status = manager.status()
    assert status["state"] == "running"
    assert status["owned"] is False
    assert status["reason"] == ""
    assert status["device"] == "cpu"


def test_status_running_owned_from_status_file(tmp_path, monkeypatch):
    model = make_model(tmp_path)
    status_path = tmp_path / STATE_FILE_NAME
    write_status(status_path, state="running", owned=True, pid=4242)
    monkeypatch.setattr(svc, "_pid_alive", lambda pid: int(pid) == 4242)
    manager = build_manager(tmp_path, model_dir=model, health_probe=healthy_probe,
                            status_path=status_path)
    status = manager.status()
    assert status["state"] == "running"
    assert status["owned"] is True
    assert status["pid"] == 4242
    # pid 已死 → owned=False
    monkeypatch.setattr(svc, "_pid_alive", lambda pid: False)
    status = manager.status()
    assert status["state"] == "running"
    assert status["owned"] is False


def test_status_probe_failed_on_timeout_and_exception(tmp_path):
    model = make_model(tmp_path)
    # 非本机地址的超时才归为检测失败；本机 127.0.0.1 连接超时按「未启动」展示
    manager = build_manager(tmp_path, model_dir=model, url="http://192.0.2.1:8001",
                            health_probe=timeout_probe)
    status = manager.status()
    assert status["state"] == "probe_failed"
    assert "http://192.0.2.1:8001" in status["reason"]
    assert "timed out" in status["reason"]

    def boom(_url):
        raise RuntimeError("boom-probe")

    manager = build_manager(tmp_path, model_dir=model, health_probe=boom)
    status = manager.status()
    assert status["state"] == "probe_failed"
    assert "boom-probe" in status["reason"]


def test_status_http_503_loading_and_failed(tmp_path):
    model = make_model(tmp_path)
    manager = build_manager(tmp_path, model_dir=model, health_probe=http_503_loading)
    status = manager.status()
    assert status["state"] == "starting"
    assert "加载" in status["reason"]

    manager = build_manager(tmp_path, model_dir=model, health_probe=http_503_failed)
    status = manager.status()
    assert status["state"] == "failed"
    assert "bad" in status["reason"]


def test_status_file_starting_alive_and_stale(tmp_path, monkeypatch):
    model = make_model(tmp_path)
    status_path = tmp_path / STATE_FILE_NAME
    write_status(status_path, state="starting", owned=True, pid=555)
    monkeypatch.setattr(svc, "_pid_alive", lambda pid: int(pid) == 555)
    manager = build_manager(tmp_path, model_dir=model, status_path=status_path)
    status = manager.status()
    assert status["state"] == "starting"
    assert status["owned"] is True
    assert status["pid"] == 555

    # 时间戳过旧 → 不再当 starting，回落到 stopped
    write_status(status_path, state="starting", owned=True, pid=555,
                 updated_at="2000-01-01 00:00:00")
    status = manager.status()
    assert status["state"] == "stopped"


def test_status_file_failed_reason(tmp_path):
    model = make_model(tmp_path)
    status_path = tmp_path / STATE_FILE_NAME
    write_status(status_path, state="failed", owned=True, pid=777,
                 reason="启动炸了")
    manager = build_manager(tmp_path, model_dir=model, status_path=status_path)
    status = manager.status()
    assert status["state"] == "failed"
    assert status["reason"] == "启动炸了"


def test_status_never_raises(tmp_path, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("discovery exploded")

    monkeypatch.setattr(svc, "find_local_asr_model", boom)
    manager = build_manager(tmp_path)
    status = manager.status()
    assert status["state"] in VALID_STATES
    assert "discovery exploded" in status["reason"]


# ------------------------------------------------------------------ ensure_running / 进程所有权


def test_ensure_running_raises_for_unavailable_states(tmp_path, monkeypatch):
    manager = build_manager(tmp_path, dependency_check=lambda: False)
    with pytest.raises(RuntimeError, match="faster-whisper"):
        manager.ensure_running()

    monkeypatch.setattr(svc, "find_local_asr_model", lambda *a, **k: "")
    manager = build_manager(tmp_path)
    with pytest.raises(RuntimeError, match="模型"):
        manager.ensure_running()

    model = make_model(tmp_path)
    monkeypatch.setattr(svc, "find_local_asr_model", lambda *a, **k: str(model))
    manager = build_manager(tmp_path, model_dir=model, url="http://192.0.2.1:8001",
                            health_probe=timeout_probe)
    with pytest.raises(RuntimeError, match="探测"):
        manager.ensure_running()


def test_ensure_running_already_running_does_not_spawn(tmp_path):
    model = make_model(tmp_path)

    def fail_popen(*_a, **_k):
        raise AssertionError("已在运行不应再拉起进程")

    manager = build_manager(tmp_path, model_dir=model, health_probe=healthy_probe,
                            popen=fail_popen)
    status = manager.ensure_running()
    assert status["state"] == "running"


def test_ensure_running_spawn_args_and_stop_owned(tmp_path):
    model = make_model(tmp_path)
    calls = []
    proc = FakeProc(pid=4321)

    def fake_popen(cmd, **kwargs):
        calls.append((list(cmd), dict(kwargs)))
        return proc

    status_path = tmp_path / STATE_FILE_NAME
    manager = build_manager(
        tmp_path, model_dir=model, status_path=status_path, popen=fake_popen,
        poll_interval_s=10.0, start_timeout_s=5.0, language="zh")
    status = manager.ensure_running()
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd[:4] == [sys.executable, "-m", "pet", "--local-asr-service"]
    assert "--host" in cmd and cmd[cmd.index("--host") + 1] == "127.0.0.1"
    assert "--port" in cmd and cmd[cmd.index("--port") + 1] == "8001"
    assert "--model-dir" in cmd and cmd[cmd.index("--model-dir") + 1] == str(model)
    assert "--device" in cmd and cmd[cmd.index("--device") + 1] == "cpu"
    assert "--language" in cmd and cmd[cmd.index("--language") + 1] == "zh"
    assert "cwd" in kwargs
    assert "env" in kwargs
    if sys.platform == "win32":
        assert kwargs.get("creationflags")
    assert status["state"] == "starting"
    assert status["owned"] is True
    assert status["pid"] == 4321
    on_disk = read_status(status_path)
    assert on_disk["state"] == "starting"
    assert on_disk["owned"] is True
    assert on_disk["pid"] == 4321
    assert on_disk["model_path"] == str(model)

    manager.stop_owned()
    assert proc.terminated is True
    on_disk = read_status(status_path)
    assert on_disk["state"] == "stopped"
    assert on_disk["owned"] is False
    assert on_disk["pid"] is None
    # 幂等
    manager.stop_owned()


def test_ensure_running_adopts_child_process(tmp_path):
    model = make_model(tmp_path)
    proc = FakeProc(pid=4400)
    adopted = []
    manager = build_manager(
        tmp_path, model_dir=model, status_path=tmp_path / STATE_FILE_NAME,
        popen=lambda cmd, **kw: proc, poll_interval_s=10.0,
        adopt=lambda child: adopted.append(child))
    try:
        manager.ensure_running()
        assert adopted == [proc]
    finally:
        manager.stop_owned()


def test_ensure_running_frozen_command(tmp_path, monkeypatch):
    model = make_model(tmp_path)
    monkeypatch.setattr(svc.sys, "frozen", True, raising=False)
    calls = []

    def fake_popen(cmd, **kwargs):
        calls.append((list(cmd), dict(kwargs)))
        return FakeProc(pid=999)

    manager = build_manager(tmp_path, model_dir=model, popen=fake_popen,
                            poll_interval_s=10.0)
    manager.ensure_running()
    cmd, _kwargs = calls[0]
    assert cmd[:2] == [sys.executable, "--local-asr-service"]
    assert "--model-dir" in cmd
    manager.stop_owned()


def test_ensure_running_custom_url_host_port(tmp_path):
    model = make_model(tmp_path)
    calls = []
    manager = build_manager(
        tmp_path, model_dir=model, url="http://127.0.0.1:9123",
        popen=lambda cmd, **kw: calls.append(list(cmd)) or FakeProc(pid=10),
        poll_interval_s=10.0)
    manager.ensure_running()
    cmd = calls[0]
    assert cmd[cmd.index("--port") + 1] == "9123"
    manager.stop_owned()


def test_monitor_updates_status_to_running(tmp_path):
    model = make_model(tmp_path)
    status_path = tmp_path / STATE_FILE_NAME
    probe_calls = []

    def probe(_url):
        probe_calls.append(1)
        if len(probe_calls) == 1:
            return refused_probe(_url)
        return healthy_probe(_url)

    proc = FakeProc(pid=4322)
    manager = build_manager(
        tmp_path, model_dir=model, status_path=status_path,
        health_probe=probe, popen=lambda cmd, **kw: proc,
        poll_interval_s=0.01, start_timeout_s=3.0)
    manager.ensure_running()
    assert wait_for(lambda: read_status(status_path).get("state") == "running")
    on_disk = read_status(status_path)
    assert on_disk["owned"] is True
    assert on_disk["pid"] == 4322
    assert on_disk["reason"] == ""
    manager.stop_owned()
    assert read_status(status_path)["state"] == "stopped"


def test_monitor_updates_status_to_failed_on_load_error(tmp_path):
    model = make_model(tmp_path)
    status_path = tmp_path / STATE_FILE_NAME
    proc = FakeProc(pid=4323)
    manager = build_manager(
        tmp_path, model_dir=model, status_path=status_path,
        health_probe=http_503_failed, popen=lambda cmd, **kw: proc,
        poll_interval_s=0.01, start_timeout_s=3.0)
    manager.ensure_running()
    assert wait_for(lambda: read_status(status_path).get("state") == "failed")
    on_disk = read_status(status_path)
    assert "bad" in on_disk["reason"]
    assert on_disk["owned"] is False
    assert proc.terminated is True


def test_monitor_updates_status_to_failed_on_early_exit(tmp_path):
    model = make_model(tmp_path)
    status_path = tmp_path / STATE_FILE_NAME
    proc = FakeProc(pid=4324)
    proc.returncode = 3
    manager = build_manager(
        tmp_path, model_dir=model, status_path=status_path,
        health_probe=refused_probe, popen=lambda cmd, **kw: proc,
        poll_interval_s=0.01, start_timeout_s=3.0)
    manager.ensure_running()
    assert wait_for(lambda: read_status(status_path).get("state") == "failed")
    on_disk = read_status(status_path)
    assert "退出码 3" in on_disk["reason"]


def test_stop_owned_never_kills_external_process(tmp_path, monkeypatch):
    model = make_model(tmp_path)
    status_path = tmp_path / STATE_FILE_NAME
    write_status(status_path, state="running", owned=True, pid=8888)
    monkeypatch.setattr(svc, "_pid_alive", lambda pid: int(pid) == 8888)
    manager = build_manager(tmp_path, model_dir=model, status_path=status_path,
                            health_probe=healthy_probe)
    manager.stop_owned()
    on_disk = read_status(status_path)
    assert on_disk["state"] == "running"
    assert on_disk["owned"] is True
    assert on_disk["pid"] == 8888


def test_ensure_running_spawn_failure_marks_failed(tmp_path):
    model = make_model(tmp_path)
    status_path = tmp_path / STATE_FILE_NAME

    def boom_popen(*_a, **_k):
        raise OSError("no such executable")

    manager = build_manager(tmp_path, model_dir=model, status_path=status_path,
                            popen=boom_popen)
    with pytest.raises(RuntimeError, match="no such executable"):
        manager.ensure_running()
    on_disk = read_status(status_path)
    assert on_disk["state"] == "failed"
    assert "no such executable" in on_disk["reason"]


# ------------------------------------------------------------------ 真实 HTTP 探测


def test_status_real_http_health_probe(tmp_path):
    model = make_model(tmp_path)
    state = {"status": 200, "body": {"ok": True, "ready": True, "engine": "faster-whisper",
                                     "model": str(model), "device": "cpu"}}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            body = json.dumps(state["body"], ensure_ascii=False).encode("utf-8")
            self.send_response(state["status"])
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        manager = build_manager(tmp_path, model_dir=model, url=url, health_probe=None)
        status = manager.status()
        assert status["state"] == "running"
        assert status["device"] == "cpu"
        state["status"] = 503
        state["body"] = {"ok": False, "ready": False, "error": "模型加载中",
                         "loading": True}
        status = manager.status()
        assert status["state"] == "starting"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


def test_status_real_connection_refused_is_stopped(tmp_path):
    model = make_model(tmp_path)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    manager = build_manager(tmp_path, model_dir=model,
                            url=f"http://127.0.0.1:{port}", probe_timeout=0.5,
                            health_probe=None)
    status = manager.status()
    assert status["state"] == "stopped"


# ------------------------------------------------------------------ 便捷入口


def test_probe_local_asr_reads_config(monkeypatch, tmp_path):
    captured = {}

    class FakeManager:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def status(self):
            return {"state": "stopped", "reason": "stub"}

    monkeypatch.setattr(svc, "LocalAsrServiceManager", FakeManager)

    class Cfg:
        dir = tmp_path

        def get(self, key, default=None):
            values = {
                "voice_chat_asr_url": "http://127.0.0.1:9123",
                "voice_chat_asr_service_dir": "/svc",
                "voice_chat_asr_model_dir": "/models",
                "voice_chat_asr_device": "cuda",
                "voice_chat_asr_language": "en",
            }
            return values.get(key, default)

    status = probe_local_asr(Cfg())
    assert status == {"state": "stopped", "reason": "stub"}
    assert captured["url"] == "http://127.0.0.1:9123"
    assert captured["service_dir"] == "/svc"
    assert captured["model_dir"] == "/models"
    assert captured["device"] == "cuda"
    assert captured["language"] == "en"
    assert captured["config_dir"] == str(tmp_path)


# ------------------------------------------------------------------ Qwen3-ASR 第二本地引擎


def make_qwen3_model(root, name="qwen3-asr-0.6b"):
    directory = root / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "config.json").write_text(
        json.dumps({"model_type": "qwen3_asr",
                    "architectures": ["Qwen3ASRForConditionalGeneration"]}),
        encoding="utf-8")
    (directory / "model.safetensors").write_bytes(b"weights")
    return directory


def test_find_qwen3_asr_model_discovers_versions_and_snapshots(tmp_path, monkeypatch):
    monkeypatch.delenv("LOCAL_QWEN3_ASR_MODEL_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "no-local-app-data"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "no-app-data"))
    models_root = tmp_path / "models"
    model = make_qwen3_model(models_root)
    assert find_qwen3_asr_model(str(model)) == str(model)
    assert find_qwen3_asr_model(str(models_root)) == str(model)
    config_root = tmp_path / "cfg"
    config_model = make_qwen3_model(config_root / "models")
    assert find_qwen3_asr_model("", config_dir=str(config_root)) == str(config_model)

    hub = tmp_path / "hub"
    snapshot = hub / "models--Qwen--Qwen3-ASR-0.6B" / "snapshots" / "rev1"
    snapshot.mkdir(parents=True)
    (snapshot / "config.json").write_text(
        json.dumps({"model_type": "qwen3_asr"}), encoding="utf-8")
    (snapshot / "model.safetensors").write_bytes(b"weights")
    assert find_qwen3_asr_model(str(hub)) == str(snapshot)

    monkeypatch.setenv("LOCAL_QWEN3_ASR_MODEL_DIR", str(model))
    assert find_qwen3_asr_model("", config_dir=str(tmp_path / "empty")) == str(model)

    monkeypatch.delenv("LOCAL_QWEN3_ASR_MODEL_DIR", raising=False)
    whisper_only = tmp_path / "whisper"
    whisper_only.mkdir()
    (whisper_only / "model.bin").write_bytes(b"model")
    assert find_qwen3_asr_model(str(whisper_only)) == ""
    assert find_local_asr_model(str(whisper_only)) == str(whisper_only)
    assert find_local_asr_model(
        "", config_dir=str(config_root), backend="qwen3") == str(config_model)
    assert find_local_asr_model(
        str(whisper_only), config_dir=str(config_root), backend="qwen3") == str(config_model)


def test_qwen3_manager_defaults_and_reasons(tmp_path, monkeypatch):
    monkeypatch.setattr(svc, "find_local_asr_model", lambda *a, **k: "")
    manager = LocalAsrServiceManager(
        config_dir=str(tmp_path), backend="qwen3", dependency_check=lambda: False,
        health_probe=refused_probe, log=lambda *_a, **_k: None)
    assert manager._url == QWEN3_DEFAULT_URL
    assert manager.status_path.replace("\\", "/").endswith(QWEN3_STATE_FILE_NAME)
    status = manager.status()
    assert status["backend"] == "qwen3"
    assert status["state"] == "not_installed"
    assert "Qwen3-ASR" in status["reason"]

    missing = LocalAsrServiceManager(
        config_dir=str(tmp_path), backend="qwen3", dependency_check=lambda: True,
        health_probe=refused_probe, log=lambda *_a, **_k: None).status()
    assert missing["state"] == "model_missing"
    assert "Qwen3-ASR" in missing["reason"]


def test_qwen3_manager_spawn_uses_engine_flag_and_port(tmp_path):
    model_dir = make_qwen3_model(tmp_path / "models")
    calls = []
    manager = build_manager(
        tmp_path, backend="qwen3", model_dir=str(model_dir),
        status_path=tmp_path / QWEN3_STATE_FILE_NAME,
        popen=lambda cmd, **kw: calls.append(list(cmd)) or FakeProc(pid=5001))
    try:
        manager.ensure_running()
        cmd = calls[0]
        assert cmd[:4] == [sys.executable, "-m", "pet", "--local-asr-service"]
        assert cmd[cmd.index("--engine") + 1] == "qwen3"
        assert cmd[cmd.index("--port") + 1] == "8002"
        assert cmd[cmd.index("--model-dir") + 1] == str(model_dir)
    finally:
        manager.stop_owned()


def test_qwen3_dependency_uses_spec_probe(tmp_path, monkeypatch):
    seen = []

    def fake_spec(name):
        seen.append(name)
        return object()

    monkeypatch.setattr(svc.importlib.util, "find_spec", fake_spec)
    manager = LocalAsrServiceManager(
        config_dir=str(tmp_path), backend="qwen3", health_probe=refused_probe,
        log=lambda *_a, **_k: None)
    assert manager._dependency_available() is True
    assert seen == ["torch", "transformers", "qwen_asr"]
    monkeypatch.setattr(
        svc.importlib.util, "find_spec",
        lambda name: None if name == "torch" else object())
    assert manager._dependency_available() is False


def test_probe_local_asr_reads_qwen3_backend(monkeypatch, tmp_path):
    captured = {}

    class FakeManager:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def status(self):
            return {"state": "stopped"}

    monkeypatch.setattr(svc, "LocalAsrServiceManager", FakeManager)

    class Cfg:
        dir = tmp_path

        def get(self, key, default=None):
            return {"voice_chat_asr_backend": "qwen3"}.get(key, default)

    probe_local_asr(Cfg())
    assert captured["backend"] == "qwen3"
    assert captured["url"] == ""
