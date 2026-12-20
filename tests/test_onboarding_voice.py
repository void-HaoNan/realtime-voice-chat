# -*- coding: utf-8 -*-
"""首次向导语音步骤（拆分后）：「语音输入」与「语音合成」两页、共用豆包 Key 与开通提醒、
向导配置补全（设备 / 语言 / 音色 / 参考音频与文本 / 启用语音对话 / 功能激活）、下载与跳过。"""
from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QFileDialog, QLineEdit  # noqa: E402

import pet.onboarding_wizard as onboarding  # noqa: E402
import pet.tts_secrets as tts_secrets  # noqa: E402
from pet import feature_activation as fa  # noqa: E402
from pet.config import Config  # noqa: E402
from pet.onboarding_wizard import (  # noqa: E402
    DOUBAO_KEY_REF,
    ONBOARDING_VERSION,
    OnboardingWizard,
)

VOICE_URL = "https://www.volcengine.com/product/voice-tech"


def _qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module", autouse=True)
def _ensure_qapp():
    app = _qapp()
    yield app
    app.processEvents()


@pytest.fixture(autouse=True)
def _fake_audio_devices(monkeypatch):
    monkeypatch.setattr(
        onboarding, "_input_devices", lambda: [(0, "麦克风 A"), (1, "麦克风 B")],
        raising=False,
    )
    monkeypatch.setattr(
        onboarding, "_output_devices", lambda: [(0, "扬声器 A"), (1, "扬声器 B")],
        raising=False,
    )


def _close(wizard):
    try:
        wizard.close()
        wizard.deleteLater()
    except Exception:
        pass
    _qapp().processEvents()


def _reach_asr_page(wizard):
    wizard.next_button.click()  # welcome -> 服务商与 API Key（合并页）
    assert wizard.stack.currentIndex() == 1
    wizard.next_button.click()  # save chat -> 语音输入页
    assert wizard.stack.currentIndex() == 2
    return wizard


def _reach_tts_page(wizard):
    _reach_asr_page(wizard)
    wizard.next_button.click()  # 语音输入 -> 语音合成
    assert wizard.stack.currentIndex() == 3
    return wizard


def _reach_summary_page(wizard):
    _reach_tts_page(wizard)
    wizard.next_button.click()  # 语音合成 -> 完成
    assert wizard.stack.currentIndex() == 4
    return wizard


def _manifest(kind="asr", published=True, size_mb=100, *, pid=None, title=None,
              external=False):
    if pid is None:
        pid = "tts-gpt-sovits" if kind == "tts" else "asr-demo"
    if title is None:
        title = "GPT-SoVITS 本地语音合成" if kind == "tts" else "示例本地识别包"
    return SimpleNamespace(
        id=pid,
        kind=kind,
        title=title,
        version="1.0.0",
        license_name="MIT",
        disk_mb=100,
        external=bool(external),
        archive=SimpleNamespace(published=published, size=int(size_mb * 1024 * 1024)),
    )


def _cloud_plan(config):
    return {
        "mode": "cloud",
        "asr_backend": "doubao_cloud",
        "tts_backend": "doubao_cloud",
        "packs": (),
        "cloud_key_needed": True,
        "gpu_text": "显卡：尚未检测到（将按低配推荐豆包云语音）",
        "summary": "推荐豆包云语音（填写豆包语音 Key，无需下载）。",
        "install_root": "",
        "total_size_mb": 0.0,
        "disk_ok": True,
    }


def _local_plan(published=True, *, asr="qwen3", tts="gpt_sovits", packs=None,
                tts_packs=None):
    if packs is None:
        items = []
        if asr in ("qwen3", "whisper"):
            items.append(_manifest("asr", published=published))
        if tts == "gpt_sovits":
            items.append(_manifest("tts", published=published))
        packs = tuple(items)
    return {
        "mode": "local_both" if tts == "gpt_sovits" else "local_whisper_cloud",
        "asr_backend": asr,
        "tts_backend": tts,
        "packs": tuple(packs) if tts_packs is None else tuple(tts_packs),
        "cloud_key_needed": asr == "doubao_cloud" or tts == "doubao_cloud",
        "gpu_text": "显卡：NVIDIA GeForce RTX 5070（显存 8192 MB）",
        "summary": "推荐本地语音（离线可用）",
        "install_root": "C:/packs",
        "total_size_mb": 100.0,
        "disk_ok": True,
    }


class FakeJob:
    def __init__(self, manifest=None):
        self.manifest = manifest
        self._events = []
        self.started = False
        self.cancelled = False
        self._running = False

    def start(self):
        self.started = True
        self._running = True

    def poll(self):
        events = list(self._events)
        self._events = []
        return events

    def push(self, *event):
        self._events.append(event)

    def cancel(self):
        self.cancelled = True
        self._running = False

    def is_running(self):
        return self._running


def _install_fake_tts_secrets(monkeypatch):
    records = {}

    def fake_get(ref):
        return records.get(ref, "")

    def fake_set(ref, value):
        if not ref:
            return False
        if not value:
            records.pop(ref, None)
            return False
        records[ref] = value
        return True

    monkeypatch.setattr(tts_secrets, "get", fake_get)
    monkeypatch.setattr(tts_secrets, "set", fake_set)
    return records


def _make_wizard(cfg, *, plan_fn):
    def factory(config, local=False):
        return plan_fn(config, local=local)

    created = []

    def job_factory(component, config=None):
        job = FakeJob(component)
        created.append(job)
        return job

    wizard = OnboardingWizard(
        cfg, recommend_plan_fn=factory, voice_job_factory=job_factory
    )
    return wizard, created


def _cloud_wizard(cfg):
    return _make_wizard(cfg, plan_fn=lambda config, local=False: _cloud_plan(config))


def _cloud_with_local_wizard(cfg, local_plan):
    return _make_wizard(
        cfg,
        plan_fn=lambda config, local=False: local_plan if local else _cloud_plan(config),
    )


# ---------------------------------------------------------------- 拆分页 / 共用 Key / 提醒
def test_voice_pages_are_split_into_asr_and_tts_steps(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, _ = _cloud_wizard(cfg)
    try:
        _reach_asr_page(wizard)
        assert wizard.asr_page is wizard.stack.widget(2)
        assert wizard.tts_page is wizard.stack.widget(3)
        assert wizard.asr_doubao_radio.isChecked() is True
        assert wizard.asr_doubao_box.isHidden() is False
        assert wizard.asr_local_box.isHidden() is True
        assert "volcengine.com/product/voice-tech" in wizard.asr_doubao_link.text()
        assert wizard.asr_doubao_link.openExternalLinks() is True
        assert wizard.asr_doubao_key_edit.echoMode() == QLineEdit.EchoMode.Password
        assert "共用" in wizard.asr_doubao_hint.text()
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 3
        assert wizard.tts_doubao_radio.isChecked() is True
        assert wizard.tts_doubao_box.isHidden() is False
        assert wizard.tts_local_box.isHidden() is True
        assert "volcengine.com/product/voice-tech" in wizard.tts_doubao_link.text()
        assert wizard.tts_doubao_link.openExternalLinks() is True
        assert wizard.tts_doubao_key_edit.echoMode() == QLineEdit.EchoMode.Password
    finally:
        _close(wizard)


def test_asr_doubao_key_shared_and_tts_page_reminds_enable_tts(tmp_path, monkeypatch):
    records = _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, _ = _cloud_wizard(cfg)
    try:
        _reach_asr_page(wizard)
        wizard.asr_doubao_key_edit.setText("db-secret-1")
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 3
        assert records[DOUBAO_KEY_REF] == "db-secret-1"
        assert wizard.tts_key_status_label.isHidden() is False
        assert "已共用" in wizard.tts_key_status_label.text()
        assert "语音输入" in wizard.tts_key_status_label.text()
        assert wizard.tts_doubao_key_edit.isHidden() is True
        notice = wizard.tts_doubao_notice.text()
        assert "同时开通" in notice and "语音合成" in notice
        assert "共用" in notice and "API Key" in notice
        assert "volcengine.com/product/voice-tech" in wizard.tts_doubao_link.text()
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        summary = wizard.summary_label.text()
        assert "语音输入：豆包云识别" in summary
        assert "已保存豆包语音 Key" in summary
        assert "语音合成：豆包云合成" in summary
        assert "请确认已在豆包控制台同时开通「语音合成」" in summary
        assert "语音对话：已启用" in summary
        assert cfg.get("voice_chat_asr_backend") == "doubao_cloud"
        assert cfg.get("voice_chat_tts_backend") == "doubao_cloud"
        assert cfg.get("voice_chat_enabled") is True
        assert cfg.get("onboarding_version") == ONBOARDING_VERSION
        text = (cfg.dir / "config.json").read_text(encoding="utf-8")
        assert "db-secret-1" not in text
    finally:
        _close(wizard)


def test_tts_doubao_key_can_be_entered_on_tts_page_and_shares_with_asr(tmp_path, monkeypatch):
    records = _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, _ = _cloud_wizard(cfg)
    try:
        _reach_asr_page(wizard)
        assert wizard.asr_doubao_key_edit.text() == ""
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 3
        assert wizard.tts_key_status_label.isHidden() is True
        assert wizard.tts_doubao_key_edit.isHidden() is False
        assert "同时开通" in wizard.tts_doubao_notice.text()
        wizard.tts_doubao_key_edit.setText("db-shared-2")
        _qapp().processEvents()
        assert wizard.asr_doubao_key_edit.text() == "db-shared-2"
        assert wizard.tts_key_status_label.isHidden() is False
        assert wizard.tts_doubao_key_edit.isHidden() is True
        assert "已共用" in wizard.tts_key_status_label.text()
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        assert records[DOUBAO_KEY_REF] == "db-shared-2"
        assert cfg.get("voice_chat_enabled") is True
        summary = wizard.summary_label.text()
        assert "已保存豆包语音 Key" in summary
        assert "db-shared-2" not in (cfg.dir / "config.json").read_text(encoding="utf-8")
    finally:
        _close(wizard)


def test_shared_key_fields_stay_synced_and_notice_switches(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, _ = _cloud_wizard(cfg)
    try:
        _reach_asr_page(wizard)
        wizard.asr_doubao_key_edit.setText("abc")
        assert wizard.tts_doubao_key_edit.text() == "abc"
        wizard.asr_doubao_key_edit.setText("")
        _qapp().processEvents()
        assert wizard.tts_doubao_key_edit.text() == ""
        assert wizard.tts_key_status_label.isHidden() is True
        assert wizard.tts_doubao_key_edit.isHidden() is False
        wizard.tts_doubao_key_edit.setText("xyz")
        _qapp().processEvents()
        assert wizard.asr_doubao_key_edit.text() == "xyz"
        assert wizard.tts_key_status_label.isHidden() is False
        assert "同时开通" in wizard.tts_doubao_notice.text()
    finally:
        _close(wizard)


def test_asr_doubao_without_key_warns_and_does_not_enable_voice(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, _ = _cloud_wizard(cfg)
    try:
        _reach_summary_page(wizard)
        summary = wizard.summary_label.text()
        assert "尚未填写豆包 Key" in summary
        assert "尚未启用" in summary
        assert cfg.get("voice_chat_enabled") is False
    finally:
        _close(wizard)


def test_later_choices_save_version_and_keep_existing_backends(tmp_path):
    cfg = Config(tmp_path)
    cfg.set("voice_chat_asr_backend", "whisper")
    cfg.set("voice_chat_tts_backend", "gpt_sovits")
    wizard, created = _cloud_wizard(cfg)
    try:
        _reach_asr_page(wizard)
        wizard.asr_later_radio.setChecked(True)
        assert wizard.asr_local_box.isHidden() is True
        assert wizard.asr_doubao_box.isHidden() is True
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 3
        wizard.tts_later_radio.setChecked(True)
        assert wizard.tts_doubao_box.isHidden() is True
        assert wizard.tts_local_box.isHidden() is True
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        assert wizard.summary_label.text().count("稍后配置") >= 2
        assert cfg.get("voice_chat_asr_backend") == "whisper"
        assert cfg.get("voice_chat_tts_backend") == "gpt_sovits"
        assert cfg.get("voice_chat_enabled") is False
        assert cfg.get("onboarding_version") == ONBOARDING_VERSION
        assert created == []
    finally:
        _close(wizard)


# ---------------------------------------------------------------- 语音输入：本地识别
def test_asr_local_without_download_saves_selection_with_note(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, created = _cloud_with_local_wizard(cfg, _local_plan(published=True))
    try:
        _reach_asr_page(wizard)
        wizard.asr_local_radio.setChecked(True)
        assert wizard.asr_local_box.isHidden() is False
        assert wizard.asr_doubao_box.isHidden() is True
        assert "许可" in wizard.asr_local_detail_label.text()
        assert "Qwen3-ASR" in wizard.asr_download_button.text()
        assert not hasattr(wizard, "asr_local_consent_checkbox")
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 3
        # 语音合成保持默认豆包云，Key 留空
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        summary = wizard.summary_label.text()
        assert "尚未下载" in summary
        assert "语音输入：本地识别" in summary
        assert created == []
        assert cfg.get("voice_chat_asr_backend") == "qwen3"
        assert cfg.get("voice_chat_enabled") is False
    finally:
        _close(wizard)


def test_asr_local_download_progress_and_completion(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, created = _cloud_with_local_wizard(cfg, _local_plan(published=True))
    try:
        _reach_asr_page(wizard)
        wizard.asr_local_radio.setChecked(True)
        assert wizard.asr_download_button.isEnabled() is True
        assert "下载" in wizard.asr_download_button.text()
        wizard.asr_download_button.click()
        assert wizard._voice_busy is True
        assert wizard.stack.currentIndex() == 2
        assert len(created) == 1 and created[0].started is True
        assert wizard.asr_progress_bar.isHidden() is False
        created[0].push(
            "progress",
            {"stage": "downloading", "fraction": 0.5, "message": "正在下载 示例本地识别包…"},
        )
        wizard._poll_voice_pack_job()
        assert wizard.asr_progress_bar.value() == 50
        created[0].push("done", {"state": "installed", "version": "1.0.0"})
        wizard._poll_voice_pack_job()
        assert wizard._voice_busy is False
        assert wizard.stack.currentIndex() == 2
        assert wizard.asr_progress_bar.isHidden() is True
        assert wizard.asr_download_button.isEnabled() is False
        assert "已就绪" in wizard.asr_download_button.text()
        assert "已就绪" in wizard.asr_local_detail_label.text()
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 3
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        summary = wizard.summary_label.text()
        assert "已安装" in summary and "示例本地识别包" in summary
        assert cfg.get("voice_chat_asr_backend") == "qwen3"
    finally:
        _close(wizard)


def test_asr_local_unpublished_pack_saves_selection_only(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, created = _cloud_with_local_wizard(cfg, _local_plan(published=False))
    try:
        _reach_asr_page(wizard)
        wizard.asr_local_radio.setChecked(True)
        assert wizard.asr_download_button.isEnabled() is False
        assert "尚未发布" in wizard.asr_download_button.text()
        assert "尚未发布" in wizard.asr_local_detail_label.text()
        wizard.next_button.click()
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        assert created == []
        assert "尚未发布" in wizard.summary_label.text()
        assert cfg.get("voice_chat_asr_backend") == "qwen3"
    finally:
        _close(wizard)


def test_asr_local_install_failure_retry_and_continue_to_tts(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, created = _cloud_with_local_wizard(cfg, _local_plan(published=True))
    try:
        _reach_asr_page(wizard)
        wizard.asr_local_radio.setChecked(True)
        wizard.asr_download_button.click()
        first = created[0]
        first.push("error", {"code": "download_failed", "message": "网络断开"})
        wizard._poll_voice_pack_job()
        assert wizard._voice_busy is False
        assert wizard.asr_warning_label.isHidden() is False
        assert "网络断开" in wizard.asr_warning_label.text()
        assert wizard.asr_retry_button.isHidden() is False
        assert wizard.asr_continue_button.isHidden() is False

        wizard.asr_retry_button.click()
        assert wizard._voice_busy is True
        assert len(created) == 2
        second = created[1]
        second.push("error", {"code": "download_failed", "message": "仍然失败"})
        wizard._poll_voice_pack_job()
        assert wizard._voice_busy is False

        wizard.asr_continue_button.click()
        assert wizard.stack.currentIndex() == 3
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        summary = wizard.summary_label.text()
        assert "未完成安装" in summary and "仍然失败" in summary
        assert cfg.get("voice_chat_asr_backend") == "qwen3"
    finally:
        _close(wizard)


def test_asr_local_cancel_button_cancels_active_job(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, created = _cloud_with_local_wizard(cfg, _local_plan(published=True))
    try:
        _reach_asr_page(wizard)
        wizard.asr_local_radio.setChecked(True)
        wizard.asr_download_button.click()
        job = created[0]
        assert wizard.asr_cancel_button.isHidden() is False
        wizard.asr_cancel_button.click()
        assert job.cancelled is True
        job.push("cancelled", {"message": "已取消下载"})
        wizard._poll_voice_pack_job()
        assert wizard._voice_busy is False
        assert "已取消下载" in wizard.asr_warning_label.text()
        assert wizard.asr_retry_button.isHidden() is False
    finally:
        _close(wizard)


def test_voice_pages_back_navigation_and_close_cancels_job(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, created = _cloud_with_local_wizard(cfg, _local_plan(published=True))
    try:
        _reach_summary_page(wizard)
        wizard.back_button.click()
        assert wizard.stack.currentIndex() == 3
        wizard.back_button.click()
        assert wizard.stack.currentIndex() == 2
        wizard.back_button.click()
        assert wizard.stack.currentIndex() == 1
        wizard._on_step_clicked(4)
        assert wizard.stack.currentIndex() == 1
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 2
        wizard.asr_local_radio.setChecked(True)
        wizard.asr_download_button.click()
        job = created[0]
        assert wizard._voice_busy is True
        wizard.done(0)
        assert job.cancelled is True
    finally:
        _close(wizard)


# ---------------------------------------------------------------- 语音合成：本地合成与参考音频
def test_tts_local_download_requires_ref_audio_and_text_then_saves(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, created = _cloud_with_local_wizard(cfg, _local_plan(published=True))
    try:
        _reach_asr_page(wizard)
        wizard.asr_doubao_key_edit.setText("db-key")
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 3
        wizard.tts_local_radio.setChecked(True)
        assert wizard.tts_local_box.isHidden() is False
        assert wizard.tts_doubao_box.isHidden() is True
        detail = wizard.tts_local_detail_label.text()
        assert "许可" in detail and "安装位置" in detail
        assert "GPT-SoVITS" in wizard.tts_download_button.text()
        assert not hasattr(wizard, "tts_local_consent_checkbox")
        assert wizard.tts_ref_audio_edit.isHidden() is False
        assert wizard.tts_ref_text_edit.isHidden() is False
        assert wizard.tts_download_button.isEnabled() is True
        assert "下载" in wizard.tts_download_button.text()

        wizard.tts_download_button.click()
        assert wizard._voice_busy is True
        assert len(created) == 1 and created[0].started is True
        assert wizard.tts_progress_bar.isHidden() is False
        created[0].push("progress", {"fraction": 0.4, "message": "正在下载 GPT-SoVITS…"})
        wizard._poll_voice_pack_job()
        assert wizard.tts_progress_bar.value() == 40
        created[0].push(
            "done",
            {
                "state": "installed",
                "version": "v5",
                "config_updates": {"voice_chat_tts_service_dir": "X:/tts/gpt-sovits"},
            },
        )
        wizard._poll_voice_pack_job()
        assert wizard._voice_busy is False
        assert wizard.stack.currentIndex() == 3
        assert wizard.tts_progress_bar.isHidden() is True
        assert wizard.tts_download_button.isEnabled() is False
        assert "已就绪" in wizard.tts_download_button.text()

        # 未填参考音频与参考文本：保存选择但不启用语音对话，并在摘要提醒
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        summary = wizard.summary_label.text()
        assert "已安装" in summary and "GPT-SoVITS 本地语音合成" in summary
        assert "尚未填写参考音频" in summary
        assert "尚未填写参考文本" in summary
        assert "尚未启用" in summary
        assert cfg.get("voice_chat_tts_backend") == "gpt_sovits"
        assert cfg.get("voice_chat_tts_service_dir") == "X:/tts/gpt-sovits"
        assert cfg.get("voice_chat_enabled") is False

        # 返回补填参考音频与参考文本后即可启用
        wizard.back_button.click()
        assert wizard.stack.currentIndex() == 3
        monkeypatch.setattr(
            QFileDialog, "getOpenFileName",
            staticmethod(lambda *a, **k: ("C:/voice/ref.wav", "音频 (*.wav)")),
        )
        wizard.tts_ref_audio_browse_button.click()
        _qapp().processEvents()
        assert wizard.tts_ref_audio_edit.text() == "C:/voice/ref.wav"
        wizard.tts_ref_text_edit.setText("你好呀，很高兴认识你")
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        summary = wizard.summary_label.text()
        assert "尚未填写参考音频" not in summary
        assert "语音对话：已启用" in summary
        assert cfg.get("voice_chat_tts_ref_audio") == "C:/voice/ref.wav"
        assert cfg.get("voice_chat_tts_ref_text") == "你好呀，很高兴认识你"
        assert cfg.get("voice_chat_enabled") is True
    finally:
        _close(wizard)


def test_tts_ref_audio_browse_cancel_keeps_current_text(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, _ = _cloud_with_local_wizard(cfg, _local_plan(published=True))
    try:
        _reach_tts_page(wizard)
        wizard.tts_local_radio.setChecked(True)
        wizard.tts_ref_audio_edit.setText("C:/already.wav")
        monkeypatch.setattr(
            QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: ("", ""))
        )
        wizard.tts_ref_audio_browse_button.click()
        assert wizard.tts_ref_audio_edit.text() == "C:/already.wav"
    finally:
        _close(wizard)


def test_tts_model_weights_browse_and_save(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, _ = _cloud_with_local_wizard(cfg, _local_plan(published=True))
    try:
        _reach_tts_page(wizard)
        wizard.tts_local_radio.setChecked(True)
        assert wizard.tts_model_gpt_edit.isHidden() is False
        assert wizard.tts_model_sovits_edit.isHidden() is False
        assert wizard.tts_model_gpt_edit.text() == ""
        assert wizard.tts_model_sovits_edit.text() == ""

        # 取消选择时保留当前路径
        wizard.tts_model_gpt_edit.setText("C:/keep.ckpt")
        monkeypatch.setattr(
            QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: ("", ""))
        )
        wizard.tts_model_gpt_browse_button.click()
        assert wizard.tts_model_gpt_edit.text() == "C:/keep.ckpt"

        calls = []

        def fake_open(parent, caption, directory, filters):
            calls.append((caption, directory, filters))
            if "GPT" in caption:
                return ("C:/gsv/gpt.ckpt", "")
            return ("C:/gsv/sovits.pth", "")

        monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(fake_open))
        wizard.tts_model_gpt_browse_button.click()
        wizard.tts_model_sovits_browse_button.click()
        assert wizard.tts_model_gpt_edit.text() == "C:/gsv/gpt.ckpt"
        assert wizard.tts_model_sovits_edit.text() == "C:/gsv/sovits.pth"
        assert any(".ckpt" in item[2] for item in calls)
        assert any(".pth" in item[2] for item in calls)

        wizard.tts_ref_audio_edit.setText("C:/ref.wav")
        wizard.tts_ref_text_edit.setText("参考文本")
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        assert cfg.get("voice_chat_tts_model_gpt") == "C:/gsv/gpt.ckpt"
        assert cfg.get("voice_chat_tts_model_sovits") == "C:/gsv/sovits.pth"
        assert cfg.get("voice_chat_tts_backend") == "gpt_sovits"
    finally:
        _close(wizard)


def test_tts_model_weights_prefilled_from_config(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    cfg.set("voice_chat_tts_backend", "gpt_sovits")
    cfg.set("voice_chat_tts_model_gpt", "C:/gpt.ckpt")
    cfg.set("voice_chat_tts_model_sovits", "C:/sovits.pth")
    wizard, _ = _cloud_with_local_wizard(cfg, _local_plan(published=True))
    try:
        _reach_tts_page(wizard)
        assert wizard.tts_local_radio.isChecked() is True
        assert wizard.tts_model_gpt_edit.text() == "C:/gpt.ckpt"
        assert wizard.tts_model_sovits_edit.text() == "C:/sovits.pth"
    finally:
        _close(wizard)


def test_tts_local_unpublished_pack_saves_selection_only(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, created = _cloud_with_local_wizard(cfg, _local_plan(published=False))
    try:
        _reach_tts_page(wizard)
        wizard.tts_local_radio.setChecked(True)
        assert wizard.tts_download_button.isEnabled() is False
        assert "尚未发布" in wizard.tts_download_button.text()
        assert "尚未发布" in wizard.tts_local_detail_label.text()
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        assert created == []
        assert "尚未发布" in wizard.summary_label.text()
        assert cfg.get("voice_chat_tts_backend") == "gpt_sovits"
    finally:
        _close(wizard)


def test_tts_local_ready_components_skip_download_and_enable_with_refs(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    ready_local = _local_plan(published=True, asr="whisper", tts="gpt_sovits", packs=())
    wizard, created = _cloud_with_local_wizard(cfg, ready_local)
    try:
        _reach_asr_page(wizard)
        wizard.asr_doubao_key_edit.setText("db-key")
        wizard.next_button.click()
        wizard.tts_local_radio.setChecked(True)
        assert "已就绪" in wizard.tts_local_detail_label.text()
        assert wizard.tts_download_button.isEnabled() is False
        assert "已就绪" in wizard.tts_download_button.text()
        wizard.tts_ref_audio_edit.setText("C:/ref.wav")
        wizard.tts_ref_text_edit.setText("参考文本")
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        assert created == []
        assert "已就绪" in wizard.summary_label.text()
        assert "语音对话：已启用" in wizard.summary_label.text()
        assert cfg.get("voice_chat_tts_backend") == "gpt_sovits"
        assert cfg.get("voice_chat_enabled") is True
    finally:
        _close(wizard)


def test_tts_local_ready_components_warn_missing_refs(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    ready_local = _local_plan(published=True, asr="whisper", tts="gpt_sovits", packs=())
    wizard, _ = _cloud_with_local_wizard(cfg, ready_local)
    try:
        _reach_tts_page(wizard)
        wizard.tts_local_radio.setChecked(True)
        assert "已就绪" in wizard.tts_download_button.text()
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        summary = wizard.summary_label.text()
        assert "尚未填写参考音频" in summary
        assert cfg.get("voice_chat_enabled") is False
    finally:
        _close(wizard)


def test_tts_local_external_component_job_writes_config_updates(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    import pet.voice_components as vc

    manifest = _manifest("tts", published=True, pid="tts-gpt-sovits",
                         title="GPT-SoVITS 本地语音合成", external=True)
    manifest.archive = SimpleNamespace(published=True, size=10_644_626_883)
    cfg = Config(tmp_path)
    created = []

    class FakeExternalJob:
        def __init__(self, component, config, *, consent=True):
            self.component = component
            self.config = config
            self.consent = consent
            self._events = []
            self.started = False
            self.cancelled = False
            created.append(self)

        def start(self):
            self.started = True

        def poll(self):
            events = list(self._events)
            self._events = []
            return events

        def push(self, *event):
            self._events.append(event)

        def cancel(self):
            self.cancelled = True

    monkeypatch.setattr(vc, "VoiceComponentJob", FakeExternalJob)

    def plan_fn(config, local=False):
        if local:
            return _local_plan(published=True, asr="whisper", tts="gpt_sovits",
                               packs=(manifest,))
        return _cloud_plan(config)

    wizard = OnboardingWizard(cfg, recommend_plan_fn=plan_fn)
    try:
        _reach_tts_page(wizard)
        wizard.tts_local_radio.setChecked(True)
        assert wizard.tts_download_button.isEnabled() is True
        wizard.tts_download_button.click()
        assert wizard._voice_busy is True
        assert len(created) == 1 and created[0].started is True
        assert created[0].consent is True
        assert wizard.tts_cancel_button.isHidden() is False
        created[0].push("progress", {"fraction": 0.25, "message": "正在下载 GPT-SoVITS…"})
        wizard._poll_voice_pack_job()
        assert wizard.tts_progress_bar.value() == 25
        created[0].push(
            "done",
            {
                "state": "installed",
                "version": "v5",
                "config_updates": {"voice_chat_tts_service_dir": "X:/tts/gpt-sovits"},
            },
        )
        wizard._poll_voice_pack_job()
        assert wizard._voice_busy is False
        assert wizard.stack.currentIndex() == 3
        assert wizard.tts_cancel_button.isHidden() is True
        wizard.tts_ref_audio_edit.setText("C:/ref.wav")
        wizard.tts_ref_text_edit.setText("参考文本")
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        assert cfg.get("voice_chat_tts_service_dir") == "X:/tts/gpt-sovits"
        assert cfg.get("voice_chat_tts_backend") == "gpt_sovits"
        assert "已安装" in wizard.summary_label.text()
    finally:
        _close(wizard)


def test_tts_local_failure_allows_retry_or_continue(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, created = _cloud_with_local_wizard(cfg, _local_plan(published=True))
    try:
        _reach_tts_page(wizard)
        wizard.tts_local_radio.setChecked(True)
        wizard.tts_download_button.click()
        first = created[0]
        first.push("error", {"code": "download_failed", "message": "网络断开"})
        wizard._poll_voice_pack_job()
        assert wizard._voice_busy is False
        assert wizard.tts_warning_label.isHidden() is False
        assert "网络断开" in wizard.tts_warning_label.text()
        assert wizard.tts_retry_button.isHidden() is False
        assert wizard.tts_continue_button.isHidden() is False
        wizard.tts_retry_button.click()
        assert wizard._voice_busy is True
        assert len(created) == 2
        second = created[1]
        second.push("error", {"code": "download_failed", "message": "仍然失败"})
        wizard._poll_voice_pack_job()
        wizard.tts_continue_button.click()
        assert wizard.stack.currentIndex() == 4
        assert "未完成安装" in wizard.summary_label.text()
        assert cfg.get("voice_chat_tts_backend") == "gpt_sovits"
    finally:
        _close(wizard)


# ---------------------------------------------------------------- 向导配置补全
def test_audio_devices_languages_and_voice_options_are_saved(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, _ = _cloud_wizard(cfg)
    try:
        _reach_asr_page(wizard)
        assert wizard.asr_input_device_combo.itemData(0) == -1
        assert wizard.asr_input_device_combo.count() == 3
        assert wizard.asr_language_combo.currentData() == "zh"
        wizard.asr_input_device_combo.setCurrentIndex(
            wizard.asr_input_device_combo.findData(0)
        )
        wizard.asr_language_combo.setCurrentIndex(
            wizard.asr_language_combo.findData("en")
        )
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 3
        assert wizard.tts_output_device_combo.itemData(0) == -1
        assert wizard.tts_output_device_combo.count() == 3
        assert wizard.tts_language_combo.currentData() == "zh"
        assert wizard.tts_voice_combo.currentData() == ""
        voice_index = 1 if wizard.tts_voice_combo.count() > 1 else 0
        voice_id = wizard.tts_voice_combo.itemData(voice_index)
        voice_label = wizard.tts_voice_combo.itemText(voice_index)
        wizard.tts_output_device_combo.setCurrentIndex(
            wizard.tts_output_device_combo.findData(1)
        )
        wizard.tts_language_combo.setCurrentIndex(
            wizard.tts_language_combo.findData("ja")
        )
        wizard.tts_voice_combo.setCurrentIndex(voice_index)
        wizard.tts_doubao_key_edit.setText("db-key")
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        assert cfg.get("voice_chat_input_device") == 0
        assert cfg.get("voice_chat_asr_language") == "en"
        assert cfg.get("voice_chat_output_device") == 1
        assert cfg.get("voice_chat_tts_language") == "ja"
        assert cfg.get("voice_chat_tts_voice") == voice_id
        assert cfg.get("voice_chat_enabled") is True
        assert ("音色：" + (voice_label if voice_id else "默认")) in wizard.summary_label.text()
    finally:
        _close(wizard)


def test_wizard_language_options_follow_backend_supported_three(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, _ = _cloud_wizard(cfg)
    try:
        _reach_asr_page(wizard)
        wizard.asr_doubao_key_edit.setText("db-key")
        assert [wizard.asr_language_combo.itemData(i)
                for i in range(wizard.asr_language_combo.count())] == ["zh", "en"]

        wizard.asr_local_radio.setChecked(True)
        QApplication.processEvents()
        assert [wizard.asr_language_combo.itemData(i)
                for i in range(wizard.asr_language_combo.count())] == ["zh", "en", "ja"]
        wizard.asr_doubao_radio.setChecked(True)
        QApplication.processEvents()
        assert wizard.asr_language_combo.count() == 2

        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 3
        tts_codes = [wizard.tts_language_combo.itemData(i)
                     for i in range(wizard.tts_language_combo.count())]
        assert tts_codes == ["zh", "en", "ja"]
        wizard.tts_language_combo.setCurrentIndex(
            wizard.tts_language_combo.findData("ja"))

        wizard.tts_local_radio.setChecked(True)
        QApplication.processEvents()
        assert [wizard.tts_language_combo.itemData(i)
                for i in range(wizard.tts_language_combo.count())] == ["zh", "en", "ja"]
        assert wizard.tts_language_combo.currentData() == "ja"

        wizard.tts_doubao_radio.setChecked(True)
        QApplication.processEvents()
        assert wizard.tts_language_combo.currentData() == "ja"
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        assert cfg.get("voice_chat_tts_language") == "ja"
    finally:
        _close(wizard)


def test_wizard_local_asr_language_options_use_recommended_qwen3(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, _ = _cloud_with_local_wizard(
        cfg, _local_plan(asr="qwen3", tts="gpt_sovits"))
    try:
        _reach_asr_page(wizard)
        wizard.asr_local_radio.setChecked(True)
        QApplication.processEvents()
        codes = [wizard.asr_language_combo.itemData(i)
                 for i in range(wizard.asr_language_combo.count())]
        assert codes == ["zh", "en", "ja"]
        wizard.asr_language_combo.setCurrentIndex(
            wizard.asr_language_combo.findData("ja"))
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 3
        assert cfg.get("voice_chat_asr_backend") == "qwen3"
        assert cfg.get("voice_chat_asr_language") == "ja"
    finally:
        _close(wizard)


def test_enable_checkbox_off_keeps_voice_chat_disabled(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, _ = _cloud_wizard(cfg)
    try:
        _reach_asr_page(wizard)
        wizard.asr_doubao_key_edit.setText("db-key")
        wizard.next_button.click()
        assert wizard.tts_enable_checkbox.isChecked() is True
        wizard.tts_enable_checkbox.setChecked(False)
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        assert cfg.get("voice_chat_enabled") is False
        assert "语音对话：未启用" in wizard.summary_label.text()
    finally:
        _close(wizard)


def test_wizard_activates_chat_and_voice_chat_feature_modules(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    fa.freeze_snapshot_for_tests([])
    wizard, _ = _cloud_wizard(cfg)
    try:
        _reach_asr_page(wizard)
        wizard.asr_doubao_key_edit.setText("db-key")
        wizard.next_button.click()
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        assert cfg.get("voice_chat_enabled") is True
        raw = cfg.get("feature_activation")
        assert isinstance(raw, dict)
        enabled = set(raw.get("enabled") or [])
        assert {"chat", "voice_chat"} <= enabled
        reloaded = Config(base=tmp_path)
        reloaded_enabled = set(
            (reloaded.get("feature_activation") or {}).get("enabled") or []
        )
        assert {"chat", "voice_chat"} <= reloaded_enabled
    finally:
        fa.reset_snapshot_for_tests()
        _close(wizard)


def test_wizard_does_not_activate_voice_chat_when_both_later(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    fa.freeze_snapshot_for_tests([])
    wizard, _ = _cloud_wizard(cfg)
    try:
        _reach_asr_page(wizard)
        wizard.asr_later_radio.setChecked(True)
        wizard.next_button.click()
        wizard.tts_later_radio.setChecked(True)
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        raw = cfg.get("feature_activation")
        enabled = set((raw or {}).get("enabled") or [])
        assert "chat" in enabled
        assert "voice_chat" not in enabled
    finally:
        fa.reset_snapshot_for_tests()
        _close(wizard)


# ---------------------------------------------------------------- 卡片对称 / 不裁切 / 不拉长
def test_voice_cards_symmetric_and_cards_selectable(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, _ = _cloud_with_local_wizard(cfg, _local_plan(published=True))
    try:
        _reach_asr_page(wizard)
        assert not hasattr(wizard, "asr_local_consent_checkbox")
        assert wizard.asr_doubao_box.isHidden() is False
        assert wizard.asr_local_box.isHidden() is True
        wizard.asr_later_radio.setChecked(True)
        _qapp().processEvents()
        assert wizard.asr_doubao_box.isHidden() is True
        wizard.asr_doubao_card.clicked.emit()
        _qapp().processEvents()
        assert wizard.asr_doubao_radio.isChecked() is True
        assert wizard.asr_doubao_box.isHidden() is False
        wizard.asr_local_card.clicked.emit()
        _qapp().processEvents()
        assert wizard.asr_local_radio.isChecked() is True
        assert wizard.asr_local_box.isHidden() is False
        assert wizard.asr_doubao_box.isHidden() is True

        wizard.asr_doubao_radio.setChecked(True)
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 3
        assert not hasattr(wizard, "tts_local_consent_checkbox")
        assert wizard.tts_doubao_box.isHidden() is False
        assert wizard.tts_local_box.isHidden() is True
        wizard.tts_local_radio.setChecked(True)
        _qapp().processEvents()
        assert wizard.tts_local_box.isHidden() is False
        assert wizard.tts_doubao_box.isHidden() is True
        wizard.tts_later_radio.setChecked(True)
        _qapp().processEvents()
        assert wizard.tts_local_box.isHidden() is True
        wizard.tts_doubao_card.clicked.emit()
        _qapp().processEvents()
        assert wizard.tts_doubao_radio.isChecked() is True
        assert wizard.tts_doubao_box.isHidden() is False
    finally:
        _close(wizard)


def test_voice_page_labels_wrap_without_clipping(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, _ = _cloud_with_local_wizard(cfg, _local_plan(published=True))
    try:
        _reach_asr_page(wizard)
        wizard.asr_local_radio.setChecked(True)
        wizard.next_button.click()
        wizard.tts_local_radio.setChecked(True)
        for label in (
            wizard.asr_doubao_hint,
            wizard.asr_local_detail_label,
            wizard.tts_doubao_notice,
            wizard.tts_local_detail_label,
        ):
            assert label.wordWrap() is True
            assert label.maximumHeight() >= 16777215, "说明文字不得锁死高度导致裁切"
        assert "许可" in wizard.asr_local_detail_label.text()
        assert "许可" in wizard.tts_local_detail_label.text()
        assert "安装位置" in wizard.tts_local_detail_label.text()
        assert "同时开通" in wizard.tts_doubao_notice.text()
    finally:
        _close(wizard)


def test_voice_pages_dialog_grows_so_labels_and_controls_are_not_clipped(
    tmp_path, monkeypatch
):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, _ = _cloud_with_local_wizard(cfg, _local_plan(published=False))
    try:
        wizard.show()
        _qapp().processEvents()
        _reach_asr_page(wizard)
        wizard.asr_local_radio.setChecked(True)
        wizard._fit_dialog_to_pages()
        _qapp().processEvents()
        page = wizard.asr_page
        page_hfw = page.layout().heightForWidth(page.width())
        if page_hfw and page_hfw > 0:
            assert wizard.stack.minimumHeight() >= page_hfw
            assert page.height() >= page_hfw
        detail = wizard.asr_local_detail_label
        detail_hfw = detail.heightForWidth(detail.width())
        if detail_hfw and detail_hfw > 0:
            assert detail.height() >= detail_hfw
        for radio in (wizard.asr_doubao_radio, wizard.asr_local_radio,
                      wizard.asr_later_radio):
            hint_h = radio.sizeHint().height()
            if hint_h > 0:
                assert radio.height() >= hint_h, f"{radio.objectName()} 被压缩裁切"

        wizard.asr_doubao_radio.setChecked(True)
        wizard.next_button.click()
        wizard.tts_local_radio.setChecked(True)
        wizard._fit_dialog_to_pages()
        _qapp().processEvents()
        page = wizard.tts_page
        page_hfw = page.layout().heightForWidth(page.width())
        if page_hfw and page_hfw > 0:
            assert wizard.stack.minimumHeight() >= page_hfw
            assert page.height() >= page_hfw
        for radio in (wizard.tts_doubao_radio, wizard.tts_local_radio,
                      wizard.tts_later_radio):
            hint_h = radio.sizeHint().height()
            if hint_h > 0:
                assert radio.height() >= hint_h, f"{radio.objectName()} 被压缩裁切"
        for widget in (
            wizard.tts_ref_audio_edit,
            wizard.tts_ref_text_edit,
            wizard.tts_model_gpt_edit,
            wizard.tts_model_sovits_edit,
        ):
            assert widget.height() >= widget.sizeHint().height()
        assert wizard.stack.minimumHeight() > 0
    finally:
        _close(wizard)


def test_voice_toggle_choices_do_not_grow_dialog_repeatedly(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, _ = _cloud_with_local_wizard(cfg, _local_plan(published=True))
    try:
        wizard.resize(680, 520)
        wizard.show()
        _qapp().processEvents()
        _reach_asr_page(wizard)
        wizard._fit_dialog_to_pages()
        _qapp().processEvents()

        def cycle(asr_radio_local, asr_radio_doubao):
            asr_radio_local.setChecked(True)
            _qapp().processEvents()
            _qapp().processEvents()
            asr_radio_doubao.setChecked(True)
            _qapp().processEvents()
            _qapp().processEvents()

        heights = []
        for _ in range(8):
            cycle(wizard.asr_local_radio, wizard.asr_doubao_radio)
            heights.append(wizard.height())
        assert heights[-1] == heights[2], heights
        assert max(heights) <= heights[2] + 1, heights
        asr_hint_min = wizard.asr_doubao_hint.minimumHeight()

        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 3
        wizard._fit_dialog_to_pages()
        _qapp().processEvents()
        heights = []
        for _ in range(8):
            cycle(wizard.tts_local_radio, wizard.tts_doubao_radio)
            heights.append(wizard.height())
        assert heights[-1] == heights[2], heights
        assert max(heights) <= heights[2] + 1, heights
        tts_notice_min = wizard.tts_doubao_notice.minimumHeight()

        wizard.back_button.click()
        _qapp().processEvents()
        wizard.asr_local_radio.setChecked(True)
        _qapp().processEvents()
        wizard.asr_doubao_radio.setChecked(True)
        _qapp().processEvents()
        assert wizard.asr_doubao_hint.minimumHeight() == asr_hint_min
        wizard.next_button.click()
        wizard.tts_local_radio.setChecked(True)
        _qapp().processEvents()
        wizard.tts_doubao_radio.setChecked(True)
        _qapp().processEvents()
        assert wizard.tts_doubao_notice.minimumHeight() == tts_notice_min
    finally:
        _close(wizard)
