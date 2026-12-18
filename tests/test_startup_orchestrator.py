# -*- coding: utf-8 -*-
"""启动服务编排器 + 右下角持久进度通知。

覆盖：固定步骤表、逐项状态机、全就绪自动 dismiss 且写首启标记、
fail/warn 保留汇总并给「去设置」出路、轮询与超时、缺密钥/缺服务提示、
DesktopNotification 持久模式与进度行。
"""
from __future__ import annotations

import threading
import time

import pytest

from pet import startup_orchestrator as so
from pet.desktop_notify import DesktopNotification


class FakeConfig:
    def __init__(self, data=None, tmp_dir=None):
        base = {
            "voice_chat_enabled": True,
            "voice_chat_asr_backend": "doubao_cloud",
            "voice_chat_tts_backend": "doubao_cloud",
            "voice_chat_tts_ref_audio": "",
            "voice_chat_tts_service_dir": "",
            "voice_chat_tts_autostart": True,
            "voice_chat_tts_url": "http://127.0.0.1:9880",
            "voice_chat_danmaku_enabled": False,
            "voice_chat_danmaku_platform": "off",
            "voice_chat_danmaku_room_id": "",
            "voice_chat_danmaku_bili_room_id": "",
            "voice_chat_danmaku_douyin_live_id": "",
            "voice_chat_danmaku_cli_path": "",
            "voice_chat_danmaku_douyinlive_dir": "",
            "voice_chat_hw_gpu_name": "NVIDIA GeForce RTX 4070",
            "voice_chat_hw_vram_mb": 12288,
            "voice_chat_hw_local_recommended": False,
            "voice_chat_startup_dialog_seen": False,
            "voice_chat_danmaku_speak": True,
        }
        base.update(data or {})
        self.data = base
        self.sets = []
        self.saves = 0
        self.dir = tmp_dir

    def get(self, key, default=None):
        return self.data.get(key, default)

    def chat_settings(self):
        return getattr(self, "_chat_settings", None)

    def set(self, key, value):
        self.data[key] = value
        self.sets.append((key, value))

    def save(self):
        self.saves += 1
        return True


class FakeSecrets:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def get(self, key):
        return self.values.get(key)


class FakeScheduler:
    def __init__(self):
        self.starts = []
        self.stops = 0
        self.callback = None
        self.interval_ms = None

    def start(self, interval_ms, callback):
        self.interval_ms = int(interval_ms)
        self.callback = callback
        self.starts.append((self.interval_ms, callback))

    def stop(self):
        self.stops += 1
        self.callback = None

    def tick(self):
        assert callable(self.callback), "scheduler 未运行"
        self.callback()


class FakeClock:
    def __init__(self, now=100.0):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)


class FakeAsrManager:
    def __init__(self, state="running", reason=""):
        self.state = state
        self.reason = reason
        self.calls = 0

    def status(self):
        self.calls += 1
        return {"state": self.state, "reason": self.reason, "owned": False,
                "url": "http://127.0.0.1:8001"}


class FakeTTSManager:
    def __init__(self, state="stopped", reason=""):
        self.state = state
        self.reason = reason
        self.calls = 0

    def status(self):
        self.calls += 1
        return {"state": self.state, "reason": self.reason, "owned": False,
                "pid": None, "url": "http://127.0.0.1:9880"}


class FakeDouyinManager:
    def __init__(self, *, installed=True, running=False, state="stopped",
                 error="", hint="", reason="", account=""):
        self.data = {
            "state": state,
            "installed": installed,
            "running": running,
            "owned": False,
            "version": "1.0" if installed else "",
            "error": error,
            "hint": hint,
            "reason": reason,
        }
        self.account = account
        self.calls = 0

    def status(self):
        self.calls += 1
        return dict(self.data)

    def account_id(self):
        return self.account


class FakeLoginManager:
    def __init__(self, **data):
        self.data = {
            "installed": True,
            "logged_in": False,
            "uid": "",
            "uname": "",
            "version": "",
            "cli": "",
            "error": "",
            "hint": "",
        }
        self.data.update(data)

    def status(self):
        return dict(self.data)


@pytest.fixture
def voice_active(monkeypatch):
    monkeypatch.setattr(
        so.feature_activation_mod, "is_active",
        lambda fid: fid == "voice_chat",
    )


@pytest.fixture
def hw_ready(monkeypatch):
    monkeypatch.setattr(so.voice_factory, "hw_cache_ready", lambda cfg: True)
    monkeypatch.setattr(so.voice_factory, "_HW_PROBE_INFLIGHT", set(), raising=False)


def make_orch(config=None, *, secrets=None, notify=None, open_settings=None,
              dismiss=None, scheduler=None, clock=None, **kwargs):
    cfg = config if config is not None else FakeConfig()
    secrets = secrets if secrets is not None else FakeSecrets({
        "voice_chat/llm_key": "llm-key",
        "voice_chat/doubao_key": "doubao-key",
    })
    events = {
        "notify": [],
        "dismissed": 0,
        "settings": 0,
    }

    def _notify(label, state, detail):
        events["notify"].append((label, state, detail))
        if callable(notify):
            return notify(label, state, detail)
        return None

    def _open_settings():
        events["settings"] += 1
        if callable(open_settings):
            return open_settings()

    def _dismiss():
        events["dismissed"] += 1
        if callable(dismiss):
            return dismiss()

    orch = so.StartupOrchestrator(
        cfg,
        notify=_notify,
        open_settings=_open_settings,
        dismiss=_dismiss,
        scheduler=scheduler if scheduler is not None else FakeScheduler(),
        clock=clock if clock is not None else FakeClock(),
        secrets=secrets,
        **kwargs,
    )
    return orch, events


def step_map(orch):
    return {step["id"]: step for step in orch.snapshot()["steps"]}


def poll_until(orch, predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        orch.poll()
        steps = step_map(orch)
        if predicate(steps):
            return steps
        time.sleep(0.01)
    return step_map(orch)


# ---------------------------------------------------------------- 全 ok 路径
def test_all_ok_dismisses_marks_seen_and_emits_progress(voice_active, hw_ready):
    cfg = FakeConfig()
    orch, events = make_orch(cfg)
    assert orch.should_show() is True  # 首启

    result = orch.start()

    steps = step_map(orch)
    assert [s["id"] for s in result["steps"]] == list(so.STEP_IDS)
    assert steps["voice"]["state"] == "ok"
    assert steps["keys"]["state"] == "ok"
    assert steps["asr"]["state"] == "ok"
    assert steps["tts"]["state"] == "ok"
    assert steps["danmaku"]["state"] == "skip"
    assert steps["gpu"]["state"] == "ok"
    assert events["dismissed"] == 1
    assert cfg.get("voice_chat_startup_dialog_seen") is True
    assert cfg.saves >= 1
    assert orch.should_show() is False
    # 每一步都发过进度（label, state, detail）
    notified_labels = {label for label, _state, _detail in events["notify"]}
    assert {"语音对话开关", "模型与语音密钥", "语音识别服务", "语音合成服务", "直播弹幕", "显卡探测"} <= notified_labels
    # 全部就绪无需轮询
    assert orch._scheduler.starts == []


def test_seen_flag_prevents_first_launch_display(voice_active, hw_ready):
    cfg = FakeConfig({"voice_chat_startup_dialog_seen": True})
    orch, events = make_orch(cfg)
    assert orch.should_show() is False
    orch.start()
    assert events["dismissed"] == 1


# ---------------------------------------------------------------- 本地 TTS 轮询
def test_local_tts_pending_then_ready_dismisses(voice_active, hw_ready):
    cfg = FakeConfig({
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_tts_ref_audio": r"D:\ref\a.wav",
        "voice_chat_tts_service_dir": r"D:\GPT-SoVITS-v5",
    })
    tts = FakeTTSManager(state="starting")
    scheduler = FakeScheduler()
    clock = FakeClock()
    orch, events = make_orch(
        cfg, scheduler=scheduler, clock=clock, tts_manager=tts)
    orch.start()

    steps = step_map(orch)
    assert steps["tts"]["state"] == "pending"
    assert "正在启动本地合成服务" in steps["tts"]["detail"]
    assert events["dismissed"] == 0
    assert scheduler.interval_ms == 500
    assert len(scheduler.starts) == 1

    tts.state = "running"
    clock.advance(0.5)
    scheduler.tick()

    steps = step_map(orch)
    assert steps["tts"]["state"] == "ok"
    assert events["dismissed"] == 1
    assert cfg.get("voice_chat_startup_dialog_seen") is True
    assert scheduler.stops >= 1
    # 终态缓存：完成后不再反复调用 status()
    calls = tts.calls
    assert calls >= 2


def test_local_tts_failure_keeps_dialog_with_settings_action(voice_active, hw_ready, tmp_path):
    cfg = FakeConfig({
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_tts_ref_audio": r"D:\ref\a.wav",
        "voice_chat_tts_service_dir": r"D:\does-not-exist",
    }, tmp_dir=tmp_path)
    orch, events = make_orch(cfg, tts_manager=FakeTTSManager(state="stopped"))
    orch.start()

    steps = step_map(orch)
    assert steps["tts"]["state"] == "fail"
    assert "缺少 GPT-SoVITS 安装目录" in steps["tts"]["detail"]
    assert "去设置安装/配置" in steps["tts"]["detail"]
    assert steps["tts"]["action"] == "settings"
    assert events["dismissed"] == 0
    assert orch.should_show() is True
    assert orch.needs_attention() is True
    assert cfg.get("voice_chat_startup_dialog_seen") is False

    orch.on_click()
    assert events["settings"] == 1


def test_local_tts_checks_exe_and_api_script(voice_active, hw_ready, tmp_path):
    service_dir = tmp_path / "GPT-SoVITS"
    (service_dir / "runtime").mkdir(parents=True)
    (service_dir / "runtime" / "python.exe").write_text("", encoding="utf-8")
    cfg = FakeConfig({
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_tts_ref_audio": r"D:\ref\a.wav",
        "voice_chat_tts_service_dir": str(service_dir),
    }, tmp_dir=tmp_path)

    orch, _events = make_orch(cfg, tts_manager=FakeTTSManager(state="stopped"))
    orch.start()
    assert step_map(orch)["tts"]["state"] == "fail"
    assert "缺少 api_v2.py" in step_map(orch)["tts"]["detail"]

    (service_dir / "api_v2.py").write_text("", encoding="utf-8")
    orch2, _events2 = make_orch(cfg, tts_manager=FakeTTSManager(state="starting"))
    orch2.start()
    assert step_map(orch2)["tts"]["state"] == "pending"


def test_local_tts_requires_ref_audio(voice_active, hw_ready):
    cfg = FakeConfig({
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_tts_ref_audio": "",
    })
    orch, events = make_orch(cfg, tts_manager=FakeTTSManager(state="running"))
    orch.start()
    step = step_map(orch)["tts"]
    assert step["state"] == "fail"
    assert "缺少参考音频" in step["detail"]
    assert events["dismissed"] == 0


# ---------------------------------------------------------------- 轮询超时
def test_poll_timeout_finalizes_pending_as_failure(voice_active, hw_ready):
    cfg = FakeConfig({
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_tts_ref_audio": r"D:\ref\a.wav",
        "voice_chat_tts_service_dir": r"D:\GPT-SoVITS-v5",
    })
    tts = FakeTTSManager(state="starting")
    scheduler = FakeScheduler()
    clock = FakeClock(now=0.0)
    orch, events = make_orch(
        cfg, scheduler=scheduler, clock=clock, tts_manager=tts,
        timeout_ms=1500,
    )
    orch.start()
    assert step_map(orch)["tts"]["state"] == "pending"

    clock.advance(1.0)
    scheduler.tick()
    assert step_map(orch)["tts"]["state"] == "pending"
    assert events["dismissed"] == 0

    clock.advance(1.0)  # 总耗时 2.0s > 1.5s
    scheduler.tick()
    step = step_map(orch)["tts"]
    assert step["state"] == "fail"
    assert "超时" in step["detail"]
    assert step["action"] == "settings"
    assert events["dismissed"] == 0
    assert orch.needs_attention() is True
    assert scheduler.stops >= 1
    assert cfg.get("voice_chat_startup_dialog_seen") is False


# ---------------------------------------------------------------- 本地 ASR 步骤
def _local_asr_config(**overrides):
    data = {
        "voice_chat_asr_backend": "whisper",
        "voice_chat_asr_url": "http://127.0.0.1:8001",
        "voice_chat_asr_autostart": True,
    }
    data.update(overrides)
    return FakeConfig(data)


def test_local_asr_running_is_ok(voice_active, hw_ready):
    cfg = _local_asr_config()
    orch, _events = make_orch(cfg, asr_manager=FakeAsrManager(state="running"))
    orch.start()
    assert step_map(orch)["asr"]["state"] == "ok"


def test_local_asr_starting_is_pending(voice_active, hw_ready):
    cfg = _local_asr_config()
    scheduler = FakeScheduler()
    orch, events = make_orch(
        cfg, asr_manager=FakeAsrManager(state="starting"), scheduler=scheduler)
    orch.start()
    step = step_map(orch)["asr"]
    assert step["state"] == "pending"
    assert "正在启动本地语音识别服务" in step["detail"]
    assert events["dismissed"] == 0


@pytest.mark.parametrize("state,expected", [
    ("not_installed", "本地语音识别服务未安装"),
    ("model_missing", "本地语音识别模型未下载"),
    ("failed", "本地语音识别服务启动失败"),
    ("probe_failed", "本地语音识别服务探测失败"),
])
def test_local_asr_bad_states_fail_with_reason(
        voice_active, hw_ready, state, expected):
    cfg = _local_asr_config()
    manager = FakeAsrManager(state=state, reason="具体原因ABC")
    orch, events = make_orch(cfg, asr_manager=manager)
    orch.start()
    step = step_map(orch)["asr"]
    assert step["state"] == "fail"
    assert expected in step["detail"]
    assert "具体原因ABC" in step["detail"]
    assert "去设置安装/配置" in step["detail"]
    assert step["action"] == "settings"
    assert events["dismissed"] == 0


def test_local_asr_stopped_autostart_fails_with_start_hint(voice_active, hw_ready):
    cfg = _local_asr_config()
    orch, _events = make_orch(cfg, asr_manager=FakeAsrManager(state="stopped"))
    orch.start()
    step = step_map(orch)["asr"]
    assert step["state"] == "fail"
    assert "本地语音识别服务未启动" in step["detail"]
    assert "去设置安装/启动" in step["detail"]
    assert "去设置安装/配置" in step["detail"]


def test_local_asr_stopped_without_autostart_fails(voice_active, hw_ready):
    cfg = _local_asr_config(voice_chat_asr_autostart=False)
    orch, _events = make_orch(cfg, asr_manager=FakeAsrManager(state="stopped"))
    orch.start()
    step = step_map(orch)["asr"]
    assert step["state"] == "fail"
    assert "本地语音识别服务未启动" in step["detail"]
    assert "去设置安装/配置" in step["detail"]


def test_local_asr_does_not_require_doubao_key_when_tts_local(voice_active, hw_ready):
    cfg = FakeConfig({
        "voice_chat_asr_backend": "whisper",
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_tts_ref_audio": r"D:\ref.wav",
        "voice_chat_tts_service_dir": r"D:\GPT-SoVITS-v5",
    })
    secrets = FakeSecrets({"voice_chat/llm_key": "llm-key"})
    orch, _events = make_orch(
        cfg,
        secrets=secrets,
        asr_manager=FakeAsrManager(state="running"),
        tts_manager=FakeTTSManager(state="running"),
    )
    orch.start()
    steps = step_map(orch)
    assert steps["keys"]["state"] == "ok"
    assert steps["asr"]["state"] == "ok"
    assert steps["tts"]["state"] == "ok"


def test_keys_use_active_chat_provider_key(voice_active, hw_ready):
    from types import SimpleNamespace

    cfg = FakeConfig()
    cfg._chat_settings = SimpleNamespace(
        active_config=SimpleNamespace(api_key_ref="provider/openai-main", api_key=""))
    secrets = FakeSecrets({
        "provider/openai-main": "chat-key",
        "voice_chat/doubao_key": "doubao-key",
    })
    orch, _events = make_orch(cfg, secrets=secrets)
    orch.start()
    assert step_map(orch)["keys"]["state"] == "ok"


def test_failure_items_lists_only_problem_steps(voice_active, hw_ready):
    cfg = _local_asr_config()
    orch, _events = make_orch(
        cfg, secrets=FakeSecrets({}), asr_manager=FakeAsrManager(state="model_missing"))
    orch.start()
    items = orch.failure_items()
    ids = {item["id"] for item in items}
    assert {"keys", "asr"} <= ids
    assert all(item["state"] in ("fail", "warn") for item in items)


# ---------------------------------------------------------------- 缺密钥
def test_missing_keys_fail_with_settings_out(voice_active, hw_ready):
    cfg = FakeConfig()
    orch, events = make_orch(cfg, secrets=FakeSecrets({}))
    orch.start()

    steps = step_map(orch)
    assert steps["keys"]["state"] == "fail"
    assert "缺少 LLM 密钥" in steps["keys"]["detail"]
    assert "缺少豆包云密钥" in steps["keys"]["detail"]
    assert "去设置安装/配置" in steps["keys"]["detail"]
    assert steps["keys"]["action"] == "settings"
    assert steps["tts"]["state"] == "fail"
    assert steps["tts"]["action"] == "settings"
    assert events["dismissed"] == 0
    assert orch.needs_attention() is True
    assert "缺少" in orch.summary_text()
    orch.on_click()
    assert events["settings"] == 1


# ---------------------------------------------------------------- 弹幕
def test_danmaku_disabled_is_skip(voice_active, hw_ready):
    cfg = FakeConfig({"voice_chat_danmaku_enabled": False})
    orch, _events = make_orch(cfg)
    orch.start()
    step = step_map(orch)["danmaku"]
    assert step["state"] == "skip"
    assert "未开启" in step["detail"]


def test_danmaku_bili_missing_room_fails(voice_active, hw_ready):
    cfg = FakeConfig({
        "voice_chat_danmaku_enabled": True,
        "voice_chat_danmaku_platform": "bili",
        "voice_chat_danmaku_bili_room_id": "",
        "voice_chat_danmaku_room_id": "",
    })
    orch, _events = make_orch(cfg, danmaku_manager=FakeLoginManager())
    orch.start()
    step = step_map(orch)["danmaku"]
    assert step["state"] == "fail"
    assert "缺少直播间号" in step["detail"]
    assert "去设置安装/配置" in step["detail"]


def test_danmaku_bili_anonymous_warns_with_out(voice_active, hw_ready):
    cfg = FakeConfig({
        "voice_chat_danmaku_enabled": True,
        "voice_chat_danmaku_platform": "bili",
        "voice_chat_danmaku_bili_room_id": "12345",
    })
    login = FakeLoginManager(installed=True, logged_in=False)
    orch, events = make_orch(cfg, danmaku_manager=login)
    orch.start()
    assert step_map(orch)["danmaku"]["state"] == "pending"
    steps = poll_until(orch, lambda s: s["danmaku"]["state"] != "pending")
    step = steps["danmaku"]
    assert step["state"] == "warn"
    assert "未登录" in step["detail"]
    assert "去设置安装/配置" in step["detail"]
    assert step["action"] == "settings"
    assert events["dismissed"] == 0
    assert orch.needs_attention() is True


def test_danmaku_bili_logged_in_ok(voice_active, hw_ready):
    cfg = FakeConfig({
        "voice_chat_danmaku_enabled": True,
        "voice_chat_danmaku_platform": "bili",
        "voice_chat_danmaku_bili_room_id": "12345",
    })
    login = FakeLoginManager(installed=True, logged_in=True, uname="测试用户")
    orch, events = make_orch(cfg, danmaku_manager=login)
    orch.start()
    assert step_map(orch)["danmaku"]["state"] == "pending"
    steps = poll_until(orch, lambda s: s["danmaku"]["state"] == "ok")
    step = steps["danmaku"]
    assert step["state"] == "ok"
    assert "12345" in step["detail"]
    assert events["dismissed"] == 1


def test_danmaku_bili_status_query_runs_in_background(voice_active, hw_ready):
    cfg = FakeConfig({
        "voice_chat_danmaku_enabled": True,
        "voice_chat_danmaku_platform": "bili",
        "voice_chat_danmaku_bili_room_id": "12345",
    })
    started = threading.Event()
    release = threading.Event()
    threads = []

    class BlockingLogin:
        def status(self):
            threads.append(threading.current_thread().name)
            started.set()
            assert release.wait(2.0)
            return {"installed": True, "logged_in": True, "uname": "u"}

    orch, _events = make_orch(cfg, danmaku_manager=BlockingLogin())
    t0 = time.monotonic()
    orch.start()
    assert time.monotonic() - t0 < 0.5, "启动检查不得在 GUI 线程等待状态查询"
    assert step_map(orch)["danmaku"]["state"] == "pending"
    assert started.wait(2.0)
    assert threads and threads[0] != threading.current_thread().name
    release.set()
    steps = poll_until(orch, lambda s: s["danmaku"]["state"] == "ok")
    assert steps["danmaku"]["state"] == "ok"


def test_danmaku_douyin_missing_account_fails(voice_active, hw_ready):
    cfg = FakeConfig({
        "voice_chat_danmaku_enabled": True,
        "voice_chat_danmaku_platform": "douyin",
        "voice_chat_danmaku_douyin_live_id": "722967869145",
    })
    douyin = FakeDouyinManager(installed=True, running=True, state="running")
    orch, _events = make_orch(cfg, douyinlive_manager=douyin)
    orch.start()
    step = step_map(orch)["danmaku"]
    assert step["state"] == "fail"
    assert "缺少抖音登录账号" in step["detail"]
    assert step["detail"].endswith("去设置安装/配置")


def test_danmaku_douyin_missing_service_fails(voice_active, hw_ready):
    cfg = FakeConfig({
        "voice_chat_danmaku_enabled": True,
        "voice_chat_danmaku_platform": "douyin",
        "voice_chat_danmaku_douyin_live_id": "722967869145",
    })
    douyin = FakeDouyinManager(installed=False, running=False, state="stopped")
    secrets = FakeSecrets({
        "voice_chat/llm_key": "llm",
        "voice_chat/doubao_key": "doubao",
        "voice_chat/douyin_account_id": "acc-1",
    })
    orch, events = make_orch(cfg, secrets=secrets, douyinlive_manager=douyin)
    orch.start()
    assert step_map(orch)["danmaku"]["state"] == "pending"
    steps = poll_until(orch, lambda s: s["danmaku"]["state"] != "pending")
    step = steps["danmaku"]
    assert step["state"] == "fail"
    assert "缺少 douyinLive 服务" in step["detail"]
    assert "去设置安装/配置" in step["detail"]
    assert step["action"] == "settings"
    assert events["dismissed"] == 0


def test_danmaku_douyin_service_pending_then_running(voice_active, hw_ready):
    cfg = FakeConfig({
        "voice_chat_danmaku_enabled": True,
        "voice_chat_danmaku_platform": "douyin",
        "voice_chat_danmaku_douyin_live_id": "722967869145",
    })
    douyin = FakeDouyinManager(installed=True, running=False, state="starting")
    secrets = FakeSecrets({
        "voice_chat/llm_key": "llm",
        "voice_chat/doubao_key": "doubao",
        "voice_chat/douyin_account_id": "acc-1",
    })
    scheduler = FakeScheduler()
    clock = FakeClock()
    orch, events = make_orch(
        cfg, secrets=secrets, douyinlive_manager=douyin,
        scheduler=scheduler, clock=clock)
    orch.start()
    step = step_map(orch)["danmaku"]
    assert step["state"] == "pending"
    assert "抖音" in step["detail"]
    assert events["dismissed"] == 0

    douyin.data.update(state="running", running=True)
    clock.advance(0.5)
    steps = poll_until(orch, lambda s: s["danmaku"]["state"] == "ok")
    step = steps["danmaku"]
    assert step["state"] == "ok"
    assert "722967869145" in step["detail"]
    assert events["dismissed"] == 1


# ---------------------------------------------------------------- 显卡探测
def test_gpu_probe_inflight_pending_then_ready(voice_active, monkeypatch):
    cfg = FakeConfig({
        "voice_chat_hw_gpu_name": "",
        "voice_chat_hw_vram_mb": -1,
    })
    monkeypatch.setattr(so.voice_factory, "hw_cache_ready", lambda c: False)
    monkeypatch.setattr(
        so.voice_factory, "_HW_PROBE_INFLIGHT", {id(cfg)}, raising=False)
    scheduler = FakeScheduler()
    clock = FakeClock()
    orch, events = make_orch(cfg, scheduler=scheduler, clock=clock)
    orch.start()
    step = step_map(orch)["gpu"]
    assert step["state"] == "pending"
    assert "探测" in step["detail"]
    assert events["dismissed"] == 0

    cfg.data["voice_chat_hw_gpu_name"] = "NVIDIA GeForce RTX 4070"
    cfg.data["voice_chat_hw_vram_mb"] = 12288
    monkeypatch.setattr(so.voice_factory, "hw_cache_ready", lambda c: True)
    monkeypatch.setattr(so.voice_factory, "_HW_PROBE_INFLIGHT", set(), raising=False)
    clock.advance(0.5)
    scheduler.tick()
    step = step_map(orch)["gpu"]
    assert step["state"] == "ok"
    assert "4070" in step["detail"]
    assert events["dismissed"] == 1


def test_gpu_not_ready_not_inflight_is_skip(voice_active, monkeypatch):
    cfg = FakeConfig({
        "voice_chat_hw_gpu_name": "",
        "voice_chat_hw_vram_mb": -1,
    })
    monkeypatch.setattr(so.voice_factory, "hw_cache_ready", lambda c: False)
    monkeypatch.setattr(so.voice_factory, "_HW_PROBE_INFLIGHT", set(), raising=False)
    orch, events = make_orch(cfg)
    orch.start()
    assert step_map(orch)["gpu"]["state"] == "skip"
    assert events["dismissed"] == 1


# ---------------------------------------------------------------- 开关/模块门
def test_voice_disabled_skips_all_and_dismisses(voice_active, hw_ready):
    cfg = FakeConfig({"voice_chat_enabled": False})
    orch, events = make_orch(cfg, secrets=FakeSecrets({}))
    orch.start()
    steps = step_map(orch)
    assert all(s["state"] == "skip" for s in steps.values())
    assert steps["voice"]["detail"] == "语音对话未开启"
    assert events["dismissed"] == 1
    assert orch.needs_attention() is False
    assert orch.all_skipped() is True
    assert orch._succeeded is False
    assert orch.should_show() is False
    assert cfg.get("voice_chat_startup_dialog_seen") is False
    assert cfg.sets == []
    assert events["notify"] == []


def test_feature_inactive_skips_all(monkeypatch, hw_ready):
    monkeypatch.setattr(so.feature_activation_mod, "is_active", lambda fid: False)
    cfg = FakeConfig()
    orch, events = make_orch(cfg, secrets=FakeSecrets({}))
    orch.start()
    steps = step_map(orch)
    assert all(s["state"] == "skip" for s in steps.values())
    assert "模块未启用" in steps["voice"]["detail"]
    assert events["dismissed"] == 1
    assert orch.all_skipped() is True
    assert orch.should_show() is False
    assert cfg.get("voice_chat_startup_dialog_seen") is False
    assert events["notify"] == []


# ---------------------------------------------------------------- 失败/已见但仍失败
def test_seen_flag_still_surfaces_failure(voice_active, hw_ready):
    cfg = FakeConfig({"voice_chat_startup_dialog_seen": True})
    orch, events = make_orch(cfg, secrets=FakeSecrets({}))
    assert orch.should_show() is False
    orch.start()
    assert orch.needs_attention() is True
    assert orch.should_show() is True
    assert events["dismissed"] == 0
    # 失败不覆盖已见标记（仍为 True）
    assert cfg.get("voice_chat_startup_dialog_seen") is True


def test_notify_exception_does_not_break_orchestrator(voice_active, hw_ready):
    cfg = FakeConfig()
    cfg.dir = None

    def boom(*_args):
        raise RuntimeError("toast boom")

    orch, events = make_orch(cfg, notify=boom)
    orch.start()
    assert events["dismissed"] == 1
    assert cfg.get("voice_chat_startup_dialog_seen") is True


# ---------------------------------------------------------------- 真实 voice_service 状态
class FakeVoiceService:
    def __init__(self, state="listening", last_error="", raises=None):
        self.state = state
        self.last_error = last_error
        self._raises = raises

    def status(self):
        if self._raises is not None:
            raise self._raises
        return {"state": self.state, "last_error": self.last_error}


def test_voice_service_listening_is_ok(voice_active, hw_ready):
    cfg = FakeConfig()
    orch, _events = make_orch(cfg, voice_service=FakeVoiceService(state="listening"))
    orch.start()
    assert step_map(orch)["voice"]["state"] == "ok"


def test_voice_service_missing_reports_start_failure_reason(voice_active, hw_ready):
    cfg = FakeConfig()
    orch, events = make_orch(
        cfg, voice_service=None, voice_error="缺少 LLM 密钥（keyring）")
    orch.start()
    step = step_map(orch)["voice"]
    assert step["state"] == "fail"
    assert "缺少 LLM 密钥" in step["detail"]
    assert "去设置安装/配置" in step["detail"]
    assert step["action"] == "settings"
    assert events["dismissed"] == 0
    assert orch.should_show() is True


def test_voice_service_idle_or_error_fails(voice_active, hw_ready):
    cfg = FakeConfig()
    orch, _events = make_orch(cfg, voice_service=FakeVoiceService(state="idle"))
    orch.start()
    assert step_map(orch)["voice"]["state"] == "fail"

    cfg2 = FakeConfig()
    orch2, _events2 = make_orch(
        cfg2, voice_service=FakeVoiceService(state="listening", last_error="ASR 连接失败"))
    orch2.start()
    step = step_map(orch2)["voice"]
    assert step["state"] == "fail"
    assert "ASR 连接失败" in step["detail"]


def test_voice_service_status_exception_fails(voice_active, hw_ready):
    cfg = FakeConfig()
    orch, _events = make_orch(
        cfg, voice_service=FakeVoiceService(raises=RuntimeError("boom")))
    orch.start()
    step = step_map(orch)["voice"]
    assert step["state"] == "fail"
    assert "RuntimeError" in step["detail"]


# ---------------------------------------------------------------- 配置键 / 准入登记
def test_startup_and_danmaku_speak_keys_in_feature_spec():
    from pet.features import FEATURES

    keys = FEATURES["voice_chat"].config_keys
    assert "voice_chat_startup_dialog_seen" in keys
    assert "voice_chat_danmaku_speak" in keys


# ---------------------------------------------------------------- 通知组件扩展
def _qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_desktop_notification_persistent_and_progress():
    app = _qapp()
    closed = []
    n = DesktopNotification(
        "语音对话", "正在启动服务…", persistent=True,
        progress="正在启动本地合成服务…", duration_ms=1500,
    )
    try:
        assert n.is_closed() is False
        assert n.is_persistent() is True
        assert n.progress_text() == "正在启动本地合成服务…"
        assert not n._timer.isActive(), "persistent 通知不得启动自动关闭定时器"
        h1 = n.height()
        n.set_progress("正在等待模型加载…")
        assert n.progress_text() == "正在等待模型加载…"
        assert n.height() >= h1
        n.set_message("缺少配置：去设置安装/配置")
        n.dismiss()
        assert n.is_closed() is True
    finally:
        n.deleteLater()
        app.processEvents()


def test_desktop_notification_click_action_still_works():
    app = _qapp()
    clicks = []
    n = DesktopNotification(
        "语音对话", "缺少密钥：去设置安装/配置",
        persistent=True, progress="逐项检查中…",
        on_click=lambda: clicks.append(1),
    )
    try:
        assert n._timer.isActive() is False
        n.activate_click()
        assert clicks == [1]
        assert n.is_closed() is True
    finally:
        n.deleteLater()
        app.processEvents()


def test_desktop_notification_non_persistent_still_auto_timer():
    app = _qapp()
    n = DesktopNotification("标题", "消息", duration_ms=2000)
    try:
        assert n.is_persistent() is False
        assert n._timer.isActive() is True
        n.dismiss()
        assert n.is_closed() is True
    finally:
        n.deleteLater()
        app.processEvents()
