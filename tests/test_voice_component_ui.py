# -*- coding: utf-8 -*-
"""本地语音组件状态卡（VoiceComponentStatus）与体检汇总的组件口径回归。"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pet import voice_components as vc  # noqa: E402
from pet.config import Config  # noqa: E402
from pet.voice_component_consent import ComponentConsentDialog, consent_summary  # noqa: E402
from pet.voice_component_ui import VoiceComponentSummary, VoiceComponentStatus  # noqa: E402


def _app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module", autouse=True)
def _ensure_qapp():
    app = _app()
    yield app
    app.processEvents()


class _FakeJob:
    def __init__(self):
        self.events = []
        self.cancelled = False
        self.started = False

    def start(self):
        self.started = True

    def poll(self):
        items, self.events = self.events, []
        return items

    def cancel(self):
        self.cancelled = True

    def is_running(self):
        return False


def test_component_status_reflects_ready_state_and_switches(tmp_path, monkeypatch):
    cfg = Config(tmp_path)
    ready = {"asr-whisper": False, "tts-gpt-sovits": True}
    monkeypatch.setattr(
        vc, "component_ready", lambda comp, _cfg: ready.get(comp.id, False))

    card = VoiceComponentStatus(cfg, "asr", component_id="asr-whisper")
    try:
        assert card.title_label.text() == "faster-whisper 本地识别"
        assert "未安装" in card.status_label.text()
        assert card.install_button.isVisible() is False or not card.isVisible()
        assert card.install_button.isHidden() is False
        ready["asr-whisper"] = True
        card.refresh()
        assert card.status_label.text() == "已安装"
        assert card.install_button.isHidden() is True
        assert card.is_installed() is True

        card.set_component_id("tts-gpt-sovits")
        assert card.title_label.text() == "GPT-SoVITS 本地合成"
        assert card.status_label.text() == "已安装"
        card.set_component_id("asr-qwen3")
        assert card.title_label.text() == "Qwen3 本地识别"
        assert "未安装" in card.status_label.text()
    finally:
        card.cleanup()
        card.deleteLater()


def test_component_status_install_runs_job_and_emits_updates(tmp_path, monkeypatch):
    cfg = Config(tmp_path)
    ready = [False]
    monkeypatch.setattr(vc, "component_ready", lambda comp, _cfg: ready[0])
    job = _FakeJob()
    card = VoiceComponentStatus(
        cfg, "asr", component_id="asr-whisper",
        job_factory=lambda comp, _cfg: job)
    received = []
    card.installed.connect(received.append)
    card._confirm_install = lambda component: True
    try:
        card.install_button.click()
        assert job.started is True
        assert card.progress_bar.isHidden() is False
        job.events.append(("progress", {"fraction": 0.5, "message": "正在下载 50%"}))
        _app().processEvents()
        card._poll_job()
        assert card.progress_bar.value() == 50
        assert "50%" in card.detail_label.text()
        ready[0] = True
        job.events.append(("done", {"config_updates": {"voice_chat_tts_service_dir": "X"}}))
        card._poll_job()
        assert received == [{"voice_chat_tts_service_dir": "X"}]
        assert card.status_label.text() == "已安装"
        assert card.progress_bar.isHidden() is True
        assert card.install_button.isHidden() is True
        assert "已安装" in card.detail_label.text()
    finally:
        card.cleanup()
        card.deleteLater()


def test_component_status_install_cancel_and_error_are_readable(tmp_path, monkeypatch):
    cfg = Config(tmp_path)
    monkeypatch.setattr(vc, "component_ready", lambda comp, _cfg: False)
    job = _FakeJob()
    card = VoiceComponentStatus(
        cfg, "asr", component_id="asr-whisper",
        job_factory=lambda comp, _cfg: job)
    card._confirm_install = lambda component: False
    try:
        card.install_button.click()
        assert job.started is False
        assert card.status_label.text().startswith("未安装")

        card._confirm_install = lambda component: True
        card.install_button.click()
        job.events.append(("error", {"message": "网络断开"}))
        card._poll_job()
        assert "安装失败" in card.detail_label.text()
        assert "网络断开" in card.detail_label.text()
        assert card.install_button.isEnabled() is True
    finally:
        card.cleanup()
        card.deleteLater()


def test_component_summary_uses_component_readiness(tmp_path, monkeypatch):
    cfg = Config(tmp_path)
    monkeypatch.setattr(
        vc, "component_ready", lambda comp, _cfg: comp.id == "asr-whisper")
    summary = VoiceComponentSummary(cfg)
    try:
        text = summary.status_label.text()
        assert "已安装：faster-whisper 本地识别" in text
        assert "未安装：Qwen3 本地识别、GPT-SoVITS 本地合成" in text
        assert "离线导入" not in summary.hint_label.text()
    finally:
        summary.deleteLater()


def test_component_consent_summary_and_dialog_require_checkbox(tmp_path):
    cfg = Config(tmp_path)
    component = vc.whisper_component(cfg)
    summary = consent_summary(
        component,
        install_root=str(tmp_path / "models" / "faster-whisper-large-v3-turbo"),
        disk_free_mb=50000,
        issues=[{"code": "disk", "message": "磁盘可用空间不足"}],
    )
    assert component.title in summary
    assert "MIT" in summary
    assert str(tmp_path / "models") in summary
    assert "当前环境检查未通过" in summary and "磁盘可用空间不足" in summary

    dialog = ComponentConsentDialog(component, install_root=str(tmp_path / "models"))
    try:
        assert dialog.confirm_button.isEnabled() is False
        dialog.checkbox.setChecked(True)
        assert dialog.confirm_button.isEnabled() is True
        dialog.checkbox.setChecked(False)
        assert dialog.confirm_button.isEnabled() is False
    finally:
        dialog.deleteLater()
    blocked = ComponentConsentDialog(
        component, install_root=str(tmp_path / "models"),
        issues=[{"code": "disk", "message": "磁盘可用空间不足"}],
    )
    try:
        assert blocked.checkbox.isEnabled() is False
        blocked.checkbox.setChecked(True)
        assert blocked.confirm_button.isEnabled() is False
        assert "磁盘可用空间不足" in blocked.summary_label.text()
    finally:
        blocked.deleteLater()
