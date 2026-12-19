# -*- coding: utf-8 -*-
"""本地识别服务状态条：状态文案映射、配置现读、线程/队列刷新与按钮动作。"""
from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pet import asr_status_banner as banner_mod  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


class StubConfig:
    def __init__(self, data=None):
        self.data = dict(data or {})
        self.dir = None

    def get(self, key, default=None):
        return self.data.get(key, default)


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    QApplication.processEvents()
    return bool(predicate())


class FakeManager:
    def __init__(self, status=None, error=None, seen=None, kwargs=None):
        self._status = status or {}
        self._error = error
        self._seen = seen
        self._kwargs = kwargs

    def status(self):
        if self._seen is not None:
            self._seen.append(dict(self._kwargs or {}))
        if self._error is not None:
            raise self._error
        return dict(self._status)


@pytest.mark.parametrize("state,needle,reason", [
    ("running", "运行中", ""),
    ("starting", "启动中", ""),
    ("stopped", "未启动（已安装）", ""),
    ("not_installed", "未安装（", "缺少组件"),
    ("model_missing", "模型未下载（", "模型文件不存在"),
    ("failed", "启动失败（", "端口被占用"),
    ("probe_failed", "检测失败（", "连接超时"),
])
def test_format_status_maps_each_state_with_reason(state, needle, reason):
    status = {"state": state, "reason": reason, "owned": False}
    text, hint = banner_mod.format_status(status)
    assert text.startswith(banner_mod.STATUS_PREFIX)
    assert needle in text
    if reason:
        assert reason in text
    assert hint


def test_format_status_unknown_or_invalid_falls_back_to_probe_failed():
    text, _hint = banner_mod.format_status({"state": "weird", "reason": "炸了"})
    assert "检测失败" in text and "炸了" in text
    text, _hint = banner_mod.format_status(None)
    assert "检测失败" in text


def test_banner_probes_in_worker_and_refreshes_only_while_visible(tmp_path):
    seen = []
    cfg = StubConfig({
        "voice_chat_asr_url": "http://127.0.0.1:9001",
        "voice_chat_asr_service_dir": r"D:\asr",
        "voice_chat_asr_model_dir": r"D:\models",
        "voice_chat_asr_device": "cuda",
    })
    cfg.dir = tmp_path

    def factory(kwargs):
        seen.append(dict(kwargs))
        return FakeManager({"state": "running", "owned": True, "url": kwargs["url"]})

    banner = banner_mod.LocalAsrStatusBanner(cfg, manager_factory=factory)
    try:
        assert banner.refresh_timer.interval() == 2000
        assert not banner.refresh_timer.isActive()
        banner.show()
        assert _wait_until(lambda: "运行中" in banner.status_label.text())
        assert banner.refresh_timer.isActive()
        assert seen, "可见后必须发起探测"
        assert seen[-1]["url"] == "http://127.0.0.1:9001"
        assert seen[-1]["service_dir"] == r"D:\asr"
        assert seen[-1]["model_dir"] == r"D:\models"
        assert seen[-1]["device"] == "cuda"
        assert seen[-1]["status_path"].replace("\\", "/").endswith("voice-asr-service.json")
        banner.hide()
        QApplication.processEvents()
        assert not banner.refresh_timer.isActive()
        assert not banner.poll_timer.isActive()
    finally:
        banner.close()


def test_banner_reads_config_live_on_refresh(tmp_path):
    seen = []
    cfg = StubConfig({"voice_chat_asr_service_dir": "D:/first"})
    cfg.dir = tmp_path

    def factory(kwargs):
        seen.append(dict(kwargs))
        return FakeManager({"state": "stopped"})

    banner = banner_mod.LocalAsrStatusBanner(cfg, manager_factory=factory)
    try:
        banner.show()
        assert _wait_until(lambda: "未启动（已安装）" in banner.status_label.text())
        cfg.data["voice_chat_asr_service_dir"] = "D:/second"
        cfg.data["voice_chat_asr_device"] = "cpu"
        banner.refresh()
        assert _wait_until(lambda: len(seen) >= 2)
        assert seen[-1]["service_dir"] == "D:/second"
        assert seen[-1]["device"] == "cpu"
    finally:
        banner.close()


def test_banner_tolerates_manager_errors(tmp_path):
    cfg = StubConfig()
    cfg.dir = tmp_path
    banner = banner_mod.LocalAsrStatusBanner(
        cfg, manager_factory=lambda kwargs: FakeManager(error=RuntimeError("boom")))
    try:
        banner.show()
        assert _wait_until(lambda: "检测失败" in banner.status_label.text())
        assert "boom" in banner.status_label.text()
    finally:
        banner.close()


def test_banner_buttons_call_actions(tmp_path, monkeypatch):
    cfg = StubConfig()
    cfg.dir = tmp_path
    calls = []
    monkeypatch.setattr(banner_mod, "open_install_guide",
                        lambda parent=None: calls.append("guide") or True)
    monkeypatch.setattr(banner_mod, "open_model_download",
                        lambda parent=None, backend="whisper": calls.append("download") or True)
    banner = banner_mod.LocalAsrStatusBanner(
        cfg, manager_factory=lambda kwargs: FakeManager({"state": "stopped"}))
    try:
        banner.recheck_btn.click()
        banner.guide_btn.click()
        banner.download_model_btn.click()
        assert "guide" in calls and "download" in calls
        assert banner.recheck_btn.text() == "重新检测"
        assert banner.guide_btn.text() == "打开安装指引"
        assert banner.download_model_btn.text() == "下载模型"
    finally:
        banner.close()


def test_format_status_model_missing_uses_backend_model_label():
    _text, hint_whisper = banner_mod.format_status(
        {"state": "model_missing", "backend": "whisper", "reason": "缺失"})
    assert "faster-whisper large-v3-turbo" in hint_whisper
    _text, hint_qwen = banner_mod.format_status(
        {"state": "model_missing", "backend": "qwen3", "reason": "缺失"})
    assert "Qwen3-ASR-0.6B" in hint_qwen


def test_qwen3_banner_probes_qwen3_defaults(tmp_path):
    seen = []
    cfg = StubConfig({"voice_chat_asr_backend": "qwen3"})
    cfg.dir = tmp_path
    banner = banner_mod.LocalAsrStatusBanner(
        cfg, manager_factory=lambda kwargs: seen.append(dict(kwargs)) or FakeManager({"state": "stopped"}))
    try:
        banner.show()
        assert _wait_until(lambda: bool(seen))
        assert seen[-1]["backend"] == "qwen3"
        assert seen[-1]["url"] == banner_mod.QWEN3_DEFAULT_ASR_URL
        assert seen[-1]["status_path"].replace("\\", "/").endswith(
            "voice-qwen3-asr-service.json")
    finally:
        banner.close()
