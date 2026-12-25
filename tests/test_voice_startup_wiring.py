# -*- coding: utf-8 -*-
"""WP05 应用接线：启动编排器展示门、本地 TTS 启停/预热顺序、启动失败收口。"""
from __future__ import annotations

import threading

import pytest

import pet.app as app_mod
import pet.feature_activation as feature_activation_mod
import pet.tts_secrets as tts_secrets
import pet.voice_factory as voice_factory
from pet.config import Config


def _bare_shell(tmp_path, monkeypatch):
    monkeypatch.setattr(
        feature_activation_mod, "is_active", lambda fid: fid == "voice_chat")
    monkeypatch.setattr(tts_secrets, "get", lambda ref: "")
    cfg = Config(base=tmp_path)
    shell = app_mod.AppShell.__new__(app_mod.AppShell)
    shell.config = cfg
    shell.voice_chat_service = None
    shell._voice_chat_started = False
    shell._voice_chat_config_sig = None
    shell._voice_chat_failure_text = None
    shell._startup_orchestrator = None
    shell._startup_toast = None
    shell._startup_t0 = 0.0
    return shell, cfg


def _voice_startup_env(monkeypatch):
    monkeypatch.setattr(
        feature_activation_mod, "is_active", lambda fid: fid == "voice_chat")
    monkeypatch.setattr(voice_factory, "hw_cache_ready", lambda cfg: True)
    monkeypatch.setattr(voice_factory, "_HW_PROBE_INFLIGHT", set(), raising=False)


class _VoiceOk:
    def status(self):
        return {"state": "listening", "last_error": ""}


class _FakeOrch:
    def __init__(self, skipped=False):
        self._skipped = skipped
        self.stops = 0

    def stop(self):
        self.stops += 1

    def all_skipped(self):
        return self._skipped


class _FakeToast:
    def __init__(self):
        self._closed = False
        self.progress = []
        self.messages = []
        self.titles = []
        self.dismissed = 0

    def set_progress(self, text):
        self.progress.append(text)

    def set_message(self, text):
        self.messages.append(text)

    def set_title(self, text):
        self.titles.append(text)

    def dismiss(self):
        self._closed = True
        self.dismissed += 1


# ---------------------------------------------------------------- 编排器展示门
def test_orchestrator_evaluates_before_should_show(tmp_path, monkeypatch):
    shell, cfg = _bare_shell(tmp_path, monkeypatch)
    _voice_startup_env(monkeypatch)
    cfg.set("voice_chat_enabled", True)
    cfg.set("voice_chat_tts_backend", "doubao_cloud")
    shell._voice_chat_failure_text = "语音对话启动失败：缺少 LLM 密钥"
    notified = []
    shell._startup_notify = lambda label, state, detail="": notified.append(
        (label, state, detail))
    dismissed = []
    shell._startup_dismiss = lambda: dismissed.append(1)
    shell._open_voice_chat_settings = lambda: None

    shell._start_voice_startup_orchestrator()

    orch = shell._startup_orchestrator
    assert orch is not None
    steps = {s["id"]: s for s in orch.snapshot()["steps"]}
    assert steps["voice"]["state"] == "fail"
    assert steps["keys"]["state"] == "fail"
    assert orch.should_show() is True
    assert notified, "缺项仍应发出可见提示"
    assert any(state == "fail" for _label, state, _detail in notified)
    assert dismissed == []


def test_all_ok_still_shows_startup_progress_bubble(tmp_path, monkeypatch):
    """每次启动都展示「哪些服务正在启动」进度，全部就绪后自动收起。"""
    shell, cfg = _bare_shell(tmp_path, monkeypatch)
    _voice_startup_env(monkeypatch)
    monkeypatch.setattr(
        tts_secrets, "get",
        lambda ref: "key" if ref in ("provider/openai-main", "voice_chat/doubao_key") else "",
    )
    cfg.set("voice_chat_enabled", True)
    cfg.set("voice_chat_tts_backend", "doubao_cloud")
    shell.voice_chat_service = _VoiceOk()
    notified = []
    dismissed = []
    shell._startup_notify = lambda *args: notified.append(args)
    shell._startup_dismiss = lambda: dismissed.append(1)
    shell._open_voice_chat_settings = lambda: None

    shell._start_voice_startup_orchestrator()

    assert notified, "应发出启动进度，列出正在检查/启动的服务"
    labels = {args[0] for args in notified if args}
    assert "语音合成服务" in labels and "语音识别服务" in labels
    assert dismissed == [1], "全部就绪后应结束气泡"
    assert "voice_chat_startup_dialog_seen" not in cfg.data, "退役键不得再被写回内存"
    assert shell._startup_orchestrator is None


def test_voice_disabled_startup_orchestrator_stays_quiet(tmp_path, monkeypatch):
    shell, cfg = _bare_shell(tmp_path, monkeypatch)
    _voice_startup_env(monkeypatch)
    cfg.set("voice_chat_enabled", False)
    notified = []
    shell._startup_notify = lambda *args: notified.append(args)
    shell._startup_dismiss = lambda: None
    shell._open_voice_chat_settings = lambda: None

    shell._start_voice_startup_orchestrator()

    assert notified == []
    assert shell._startup_orchestrator is None


def test_app_dismiss_all_skipped_does_not_show_all_ready(tmp_path, monkeypatch):
    shell, _cfg = _bare_shell(tmp_path, monkeypatch)
    toast = _FakeToast()
    shell._startup_toast = toast
    shell._startup_orchestrator = _FakeOrch(skipped=True)
    shell._prune_toasts = lambda: None

    shell._startup_dismiss()

    assert toast.progress == []
    assert toast.dismissed == 1
    assert shell._startup_toast is None


def test_teardown_stops_orchestrator_and_dismisses_toast(tmp_path, monkeypatch):
    shell, _cfg = _bare_shell(tmp_path, monkeypatch)
    orch = _FakeOrch()
    toast = _FakeToast()
    shell._startup_orchestrator = orch
    shell._startup_toast = toast
    shell._prune_toasts = lambda: None

    shell._teardown_voice_startup_orchestrator()

    assert orch.stops == 1
    assert toast.dismissed == 1
    assert shell._startup_orchestrator is None
    assert shell._startup_toast is None


def test_startup_notify_renders_service_list_and_dismiss_marks_ready(tmp_path, monkeypatch):
    shell, _cfg = _bare_shell(tmp_path, monkeypatch)
    toast = _FakeToast()
    shell._startup_toast = toast
    shell._toast_windows = [toast]
    shell._prune_toasts = lambda: None

    class _Orch:
        def should_show(self):
            return True

        def snapshot(self):
            return {"steps": [
                {"id": "voice", "label": "语音对话开关", "state": "ok", "detail": "已开启"},
                {"id": "keys", "label": "模型与语音密钥", "state": "ok", "detail": "已配置"},
                {"id": "tts", "label": "语音合成服务", "state": "pending",
                 "detail": "正在启动本地合成服务…"},
                {"id": "gpu", "label": "显卡探测", "state": "ok", "detail": "ok"},
            ]}

        def all_skipped(self):
            return False

        def is_finished(self):
            return True

    shell._startup_orchestrator = _Orch()
    monkeypatch.setattr("pet.desktop_notify.position_stack", lambda *_a, **_k: None)
    shell._startup_notify("语音合成服务", "pending", "正在启动本地合成服务…")
    assert toast.messages, "启动通知必须列出正在启动的服务清单"
    message = toast.messages[-1]
    assert "语音对话开关" in message and "语音合成服务" in message
    assert "正在启动本地合成服务" in message
    assert "正在启动语音服务" in toast.progress[-1]

    shell._startup_dismiss()
    assert toast.progress[-1] == "✓ 全部服务已就绪"
    assert toast.titles[-1] == "语音服务已就绪"
    # 用直接收口避免测试里等待 1.5s 定时器
    shell._startup_dismiss_now()
    assert toast.dismissed == 1
    assert shell._startup_toast is None


# ---------------------------------------------------------------- 本地 TTS 启停顺序
class _FakeTtsManager:
    def __init__(self, events, state="running"):
        self.events = events
        self.state = state
        self.ensured = 0
        self.stopped = 0

    def ensure_running(self):
        self.ensured += 1
        self.events.append("tts_ensure")

    def stop_owned(self):
        self.stopped += 1
        self.events.append("tts_stop")

    def status(self):
        return {"state": self.state}


class _FakeService:
    def __init__(self, events, start_error=None):
        self.events = events
        self.start_error = start_error
        self.started = 0
        self.stopped = 0

    def start(self):
        self.started += 1
        self.events.append("service_start")
        if self.start_error is not None:
            raise self.start_error

    def stop(self):
        self.stopped += 1
        self.events.append("service_stop")


def test_local_tts_starts_before_voice_service_start(tmp_path, monkeypatch):
    shell, cfg = _bare_shell(tmp_path, monkeypatch)
    cfg.set("voice_chat_enabled", True)
    cfg.set("voice_chat_tts_backend", "doubao_cloud")
    cfg.set("voice_chat_tts_backend_explicit", False)
    cfg.set("voice_chat_hw_local_recommended", True)
    cfg.set("voice_chat_tts_ref_audio", r"D:\ref.wav")
    cfg.set("voice_chat_tts_autostart", True)
    events = []
    manager = _FakeTtsManager(events)
    service = _FakeService(events)
    monkeypatch.setattr(shell, "_ensure_voice_chat_service", lambda: service)

    def ensure_manager():
        shell._tts_service_manager = manager
        return manager

    monkeypatch.setattr(shell, "_ensure_tts_service_manager", ensure_manager)

    shell._sync_voice_chat_service()

    assert events == ["tts_ensure", "service_start"]
    assert service.started == 1
    assert shell.voice_chat_service is service
    assert shell._voice_chat_started is True


def test_build_failure_stops_owned_local_tts(tmp_path, monkeypatch):
    shell, cfg = _bare_shell(tmp_path, monkeypatch)
    cfg.set("voice_chat_enabled", True)
    events = []
    manager = _FakeTtsManager(events)
    shell._tts_service_manager = manager
    monkeypatch.setattr(shell, "_ensure_voice_chat_service", lambda: None)

    shell._sync_voice_chat_service()

    assert manager.stopped == 1
    assert shell.voice_chat_service is None


def test_start_failure_cleans_half_started_service_and_reports_reason(tmp_path, monkeypatch):
    shell, cfg = _bare_shell(tmp_path, monkeypatch)
    cfg.set("voice_chat_enabled", True)
    cfg.set("voice_chat_tts_backend", "gpt_sovits")
    cfg.set("voice_chat_tts_ref_audio", r"D:\ref.wav")
    cfg.set("voice_chat_tts_autostart", True)
    events = []
    manager = _FakeTtsManager(events)
    service = _FakeService(events, start_error=RuntimeError("音频设备被占用"))
    shell.voice_chat_service = service
    monkeypatch.setattr(shell, "_ensure_voice_chat_service", lambda: service)

    def ensure_manager():
        shell._tts_service_manager = manager
        return manager

    monkeypatch.setattr(shell, "_ensure_tts_service_manager", ensure_manager)
    notices = []
    monkeypatch.setattr(
        shell, "_notify_voice_chat_unavailable", lambda text: notices.append(text))

    shell._sync_voice_chat_service()

    assert shell.voice_chat_service is None
    assert shell._voice_chat_started is False
    assert shell._voice_chat_config_sig is None
    assert service.stopped == 1
    assert manager.stopped == 1
    assert notices and "音频设备被占用" in notices[0]
    assert "语音设置" in notices[0]


class _FakeTts:
    def __init__(self, events):
        self.events = events

    def warmup(self):
        self.events.append("warmup")


class _GatedTtsManager(_FakeTtsManager):
    def __init__(self, events, state="starting"):
        super().__init__(events, state=state)
        self.status_seen = threading.Event()

    def status(self):
        self.status_seen.set()
        return super().status()


class _ServiceWithTts(_FakeService):
    def __init__(self, events, tts):
        super().__init__(events)
        self._tts = tts


def test_local_tts_warmup_waits_until_service_running(tmp_path, monkeypatch):
    shell, cfg = _bare_shell(tmp_path, monkeypatch)
    cfg.set("voice_chat_enabled", True)
    cfg.set("voice_chat_tts_backend", "doubao_cloud")
    cfg.set("voice_chat_tts_backend_explicit", False)
    cfg.set("voice_chat_hw_local_recommended", True)
    cfg.set("voice_chat_tts_ref_audio", r"D:\ref.wav")
    cfg.set("voice_chat_tts_autostart", True)
    events = []
    manager = _GatedTtsManager(events)
    tts = _FakeTts(events)
    service = _ServiceWithTts(events, tts)
    shell.voice_chat_service = service
    monkeypatch.setattr(shell, "_ensure_voice_chat_service", lambda: service)

    def ensure_manager():
        shell._tts_service_manager = manager
        return manager

    monkeypatch.setattr(shell, "_ensure_tts_service_manager", ensure_manager)

    shell._sync_voice_chat_service()
    assert "warmup" not in events

    thread = threading.Thread(target=service._tts.warmup)
    thread.start()
    try:
        assert manager.status_seen.wait(2.0)
        assert "warmup" not in events
        manager.state = "running"
        thread.join(2.0)
        assert not thread.is_alive()
        assert "warmup" in events
    finally:
        if thread.is_alive():
            manager.state = "failed"
            thread.join(2.0)


class _FakeAsrManager(_FakeTtsManager):
    def ensure_running(self):
        self.ensured += 1
        self.events.append("asr_ensure")

    def stop_owned(self):
        self.stopped += 1
        self.events.append("asr_stop")


def test_local_asr_starts_before_voice_service_start(tmp_path, monkeypatch):
    shell, cfg = _bare_shell(tmp_path, monkeypatch)
    cfg.set("voice_chat_enabled", True)
    cfg.set("voice_chat_asr_backend", "whisper")
    cfg.set("voice_chat_asr_autostart", True)
    events = []
    manager = _FakeAsrManager(events)
    service = _FakeService(events)
    monkeypatch.setattr(shell, "_ensure_voice_chat_service", lambda: service)

    def ensure_manager():
        shell._asr_service_manager = manager
        return manager

    monkeypatch.setattr(shell, "_ensure_asr_service_manager", ensure_manager)

    shell._sync_voice_chat_service()

    assert events == ["asr_ensure", "service_start"]
    assert service.started == 1
    assert shell.voice_chat_service is service


def test_build_failure_stops_owned_local_asr(tmp_path, monkeypatch):
    shell, cfg = _bare_shell(tmp_path, monkeypatch)
    cfg.set("voice_chat_enabled", True)
    cfg.set("voice_chat_asr_backend", "qwen3")
    events = []
    manager = _FakeAsrManager(events)
    shell._asr_service_manager = manager
    monkeypatch.setattr(shell, "_ensure_voice_chat_service", lambda: None)

    shell._sync_voice_chat_service()

    assert manager.stopped == 1
    assert shell.voice_chat_service is None


def test_disabling_voice_chat_stops_owned_local_asr(tmp_path, monkeypatch):
    shell, cfg = _bare_shell(tmp_path, monkeypatch)
    cfg.set("voice_chat_enabled", False)
    cfg.set("voice_chat_asr_backend", "whisper")
    events = []
    manager = _FakeAsrManager(events)
    shell._asr_service_manager = manager

    shell._sync_voice_chat_service()

    assert manager.stopped == 1


def test_restart_orchestrator_dismisses_previous_toast_instead_of_leaking(tmp_path, monkeypatch):
    """重试/重启编排器时先收掉旧气泡，不能再出现两只且旧气泡残留。"""
    shell, cfg = _bare_shell(tmp_path, monkeypatch)
    _voice_startup_env(monkeypatch)
    monkeypatch.setattr(
        tts_secrets, "get",
        lambda ref: "key" if ref in ("provider/openai-main", "voice_chat/doubao_key") else "",
    )
    cfg.set("voice_chat_enabled", True)
    cfg.set("voice_chat_tts_backend", "doubao_cloud")
    old_toast = _FakeToast()
    old_orch = _FakeOrch()
    shell._startup_toast = old_toast
    shell._startup_orchestrator = old_orch
    shell._toast_windows = [old_toast]
    shell._prune_toasts = lambda: None
    shell._startup_notify = lambda *args: None
    shell._startup_dismiss = lambda: None
    shell._open_voice_chat_settings = lambda: None

    shell._start_voice_startup_orchestrator()

    assert old_orch.stops == 1
    assert old_toast.dismissed == 1, "旧启动气泡必须被收起"
    assert old_toast not in shell._toast_windows, "旧气泡必须从通知栈移除"
    assert shell._startup_toast is None, "新气泡由下一次 notify 重建，不应残留旧引用"


def test_dismiss_timer_bound_to_old_toast_does_not_close_new_toast(tmp_path, monkeypatch):
    shell, _cfg = _bare_shell(tmp_path, monkeypatch)
    old_toast = _FakeToast()
    new_toast = _FakeToast()
    shell._startup_toast = new_toast
    shell._prune_toasts = lambda: None

    shell._startup_dismiss_now(expected_toast=old_toast)

    assert new_toast.dismissed == 0
    assert shell._startup_toast is new_toast


# 纯逻辑核心层（无 Qt）：快门禁 pytest -m core（2026-12-18 分层）
pytestmark = pytest.mark.core
