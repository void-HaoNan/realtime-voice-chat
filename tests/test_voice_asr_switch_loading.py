# -*- coding: utf-8 -*-
"""运行期切换识别引擎：重启语音服务后必须重新拉起启动进度气泡。"""
from __future__ import annotations

import pytest

import pet.app as app_mod
import pet.feature_activation as feature_activation_mod
from pet.config import Config


class _FakeService:
    def __init__(self):
        self.started = 0
        self.stopped = 0
        self.status_calls = 0

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1

    def status(self):
        self.status_calls += 1
        return {"state": "listening", "last_error": ""}


def _shell(tmp_path, monkeypatch, *, started_once: bool):
    monkeypatch.setattr(
        feature_activation_mod, "is_active", lambda fid: fid == "voice_chat")
    cfg = Config(base=tmp_path)
    cfg.set("voice_chat_enabled", True)
    cfg.set("voice_chat_asr_backend", "qwen3")
    shell = app_mod.AppShell.__new__(app_mod.AppShell)
    shell.config = cfg
    old = _FakeService()
    shell.voice_chat_service = old
    shell._voice_chat_started = True
    shell._voice_chat_config_sig = ("stale-signature",)
    shell._started_once = started_once
    new = _FakeService()
    monkeypatch.setattr(shell, "_ensure_voice_chat_service", lambda: new)
    monkeypatch.setattr(shell, "_sync_tts_service_lifecycle", lambda **_k: None)
    monkeypatch.setattr(shell, "_sync_asr_service_lifecycle", lambda **_k: None)
    monkeypatch.setattr(shell, "_gate_local_tts_warmup", lambda *_a, **_k: None)
    monkeypatch.setattr(shell, "_voice_chat_hide_bubble", lambda: None)
    monkeypatch.setattr(shell, "_close_voice_setup_dialog", lambda: None)
    calls = []
    monkeypatch.setattr(
        shell, "_start_voice_startup_orchestrator", lambda: calls.append(1))
    return shell, old, new, calls


def test_runtime_asr_switch_restarts_and_shows_startup_progress(tmp_path, monkeypatch):
    shell, old, new, calls = _shell(tmp_path, monkeypatch, started_once=True)

    shell._sync_voice_chat_service()

    assert old.stopped == 1, "切换识别引擎应先停止旧语音服务"
    assert new.started == 1, "新服务应按新配置重建并启动"
    assert calls == [1], "运行期重启必须重新拉起启动进度气泡（显示加载提示）"


def test_initial_startup_does_not_double_trigger_orchestrator(tmp_path, monkeypatch):
    shell, _old, new, calls = _shell(tmp_path, monkeypatch, started_once=False)

    shell._sync_voice_chat_service()

    assert new.started == 1
    assert calls == [], "首次启动由 AppShell.start() 末尾统一拉起编排器，避免重复"


def test_runtime_restart_orchestrator_emits_loading_then_ready(tmp_path, monkeypatch):
    """完整链路：运行期切换 ASR 后真实启动编排器应发出「正在启动本地语音识别服务」并在就绪后收起。"""
    from PySide6.QtWidgets import QApplication

    import pet.tts_secrets as tts_secrets
    import pet.voice_factory as voice_factory

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(
        feature_activation_mod, "is_active", lambda fid: fid == "voice_chat")
    monkeypatch.setattr(tts_secrets, "get", lambda ref: "test-key")
    monkeypatch.setattr(voice_factory, "hw_cache_ready", lambda cfg: True)
    monkeypatch.setattr(voice_factory, "_HW_PROBE_INFLIGHT", set(), raising=False)

    class _AsrMgr:
        def __init__(self):
            self.state = "starting"

        def status(self):
            reason = "本地语音转写服务正在加载模型" if self.state == "starting" else ""
            return {"state": self.state, "reason": reason, "owned": True}

    class _VoiceSvc:
        def status(self):
            return {"state": "listening", "last_error": ""}

    cfg = Config(base=tmp_path)
    cfg.set("voice_chat_enabled", True)
    cfg.set("voice_chat_asr_backend", "whisper")
    cfg.set("voice_chat_asr_autostart", True)
    cfg.set("voice_chat_tts_backend", "doubao_cloud")
    shell = app_mod.AppShell.__new__(app_mod.AppShell)
    shell.config = cfg
    old = _FakeService()
    shell.voice_chat_service = old
    shell._voice_chat_started = True
    shell._voice_chat_config_sig = ("stale-signature",)
    shell._started_once = True
    shell._startup_orchestrator = None
    shell._startup_toast = None
    shell._startup_t0 = 0.0
    shell._tts_service_manager = None
    shell._asr_service_manager = _AsrMgr()
    shell._voice_chat_failure_text = ""
    new = _FakeService()
    monkeypatch.setattr(shell, "_ensure_voice_chat_service", lambda: new)
    monkeypatch.setattr(shell, "_sync_tts_service_lifecycle", lambda **_k: None)
    monkeypatch.setattr(shell, "_sync_asr_service_lifecycle", lambda **_k: None)
    monkeypatch.setattr(shell, "_gate_local_tts_warmup", lambda *_a, **_k: None)
    monkeypatch.setattr(shell, "_voice_chat_hide_bubble", lambda: None)
    monkeypatch.setattr(shell, "_close_voice_setup_dialog", lambda: None)
    monkeypatch.setattr(shell, "_schedule_voice_setup_dialog", lambda *_a, **_k: None)
    monkeypatch.setattr(shell, "_open_voice_chat_settings", lambda: None)
    events = []
    dismissed = []
    shell._startup_notify = lambda label, state, detail="": events.append((label, state, detail))
    shell._startup_dismiss = lambda: dismissed.append(1)

    shell._sync_voice_chat_service()
    orch = shell._startup_orchestrator
    assert orch is not None, "运行期切换后应创建启动编排器"
    steps = {s["id"]: s for s in orch.snapshot()["steps"]}
    assert steps["asr"]["state"] == "pending"
    assert "正在启动本地语音识别服务" in steps["asr"]["detail"]
    assert any(label == "语音识别服务" and "正在启动本地语音识别服务" in detail
               for label, _state, detail in events), "应通过进度气泡通知正在启动"
    assert dismissed == []
    orch.stop()

    # 服务就绪后：重新启动编排应全部 ok 并触发气泡收起（全部服务已就绪）
    orch.stop()
    events.clear()
    ok_asr = _AsrMgr()
    ok_asr.state = "running"
    shell._asr_service_manager = ok_asr
    shell._startup_orchestrator = None
    shell._start_voice_startup_orchestrator()
    # 全部就绪时编排器收尾并直接清空自身引用（_startup_notify 为测试替身）
    assert any(label == "语音识别服务" and state == "ok"
               and detail == "本地语音识别服务已就绪"
               for label, state, detail in events)
    assert dismissed == [1], "全部服务就绪后应收起进度气泡"
    assert shell._startup_orchestrator is None
    app.processEvents()
