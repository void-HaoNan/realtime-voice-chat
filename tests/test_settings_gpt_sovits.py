# -*- coding: utf-8 -*-
"""GPT-SoVITS 本地合成设置清晰化（2026-12-19，Q15 补充）。"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

import pet.modern_settings_dialog as settings_mod  # noqa: E402
from pet.config import Config  # noqa: E402
from pet.modern_settings_dialog import ModernSettingsDialog, SettingRow  # noqa: E402


def _qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module", autouse=True)
def _ensure_qapp():
    app = _qapp()
    yield app
    app.processEvents()


class _StubConfig:
    def __init__(self, data=None):
        self.data = dict(data or {})
        self.writes = []

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.writes.append((key, value))
        self.data[key] = value


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    from pet.voice_chat import settings_page

    monkeypatch.setattr(settings_page, "input_devices", lambda: [])
    monkeypatch.setattr(settings_page, "output_devices", lambda: [])
    monkeypatch.setattr(settings_page.tts_secrets, "get", lambda ref: "")
    monkeypatch.setattr(settings_page.tts_secrets, "persisted", lambda ref: False)
    monkeypatch.setattr(settings_page.tts_secrets, "set", lambda ref, value: True)
    monkeypatch.setattr(settings_page.tts_secrets, "clear", lambda ref: None)


def _page(data=None):
    from pet.voice_chat.settings_page import VoiceChatSettingsPage

    cfg = _StubConfig(data)
    page = VoiceChatSettingsPage(cfg)
    return page, cfg


def test_local_backend_shows_all_gpt_sovits_rows_and_hides_cloud_only():
    page, _cfg = _page()
    try:
        page.tts_backend_select.setCurrentData("gpt_sovits")
        page.asr_backend_select.setCurrentData("whisper")
        QApplication.processEvents()
        local_rows = (
            "voice_chat_tts_url", "voice_chat_tts_autostart",
            "voice_chat_tts_service_dir", "voice_chat_tts_model_gpt",
            "voice_chat_tts_model_sovits", "voice_chat_tts_ref_audio",
            "voice_chat_tts_ref_text", "voice_chat_tts_language",
        )
        for key in local_rows:
            assert not page.rows[key].isHidden(), f"{key} 在 GPT-SoVITS 下必须可见"
        assert page.rows["voice_chat_tts_voice"].isHidden()
        assert page.rows["voice_chat_doubao_api_key"].isHidden()

        page.tts_backend_select.setCurrentData("doubao_cloud")
        page.asr_backend_select.setCurrentData("doubao_cloud")
        QApplication.processEvents()
        for key in local_rows:
            if key == "voice_chat_tts_language":
                continue
            assert page.rows[key].isHidden(), f"{key} 在云端合成下应收起"
        assert not page.rows["voice_chat_tts_voice"].isHidden()
        assert not page.rows["voice_chat_doubao_api_key"].isHidden()
    finally:
        page.close()


def test_gpt_sovits_rows_have_clear_chinese_labels_hints_and_browse_buttons():
    page, _cfg = _page()
    try:
        assert "参考音频" in page.rows["voice_chat_tts_ref_audio"].label.text()
        assert "3–10 秒" in page.rows["voice_chat_tts_ref_audio"].label.text()
        assert "逐字对齐" in page.rows["voice_chat_tts_ref_text"].label.text()
        assert "GPT 权重" in page.rows["voice_chat_tts_model_gpt"].label.text()
        assert "SoVITS 权重" in page.rows["voice_chat_tts_model_sovits"].label.text()
        assert "GPT-SoVITS 安装目录" in page.rows["voice_chat_tts_service_dir"].label.text()
        assert "参考音频" in page.rows["voice_chat_tts_ref_audio"].hint_label.text()
        assert "逐字对齐" in page.rows["voice_chat_tts_ref_text"].hint_label.text()
        assert "权重" in page.rows["voice_chat_tts_model_gpt"].hint_label.text()
        for name in (
            "voiceChatTtsModelGptBrowse",
            "voiceChatTtsModelSovitsBrowse",
            "voiceChatTtsRefAudioBrowse",
        ):
            button = page.findChild(QPushButton, name)
            assert button is not None, name
            assert button.accessibleName().startswith("选择")
    finally:
        page.close()


def test_user_can_override_model_weights_and_reference_and_save_roundtrip():
    page, cfg = _page({"voice_chat_tts_backend": "gpt_sovits"})
    try:
        page.tts_model_gpt_edit.setText("D:/GPT-SoVITS/GPT_weights/voice.ckpt")
        page.tts_model_sovits_edit.setText("D:/GPT-SoVITS/SoVITS_weights/voice.pth")
        page.tts_ref_audio_edit.setText("D:/GPT-SoVITS/ref.wav")
        page.tts_ref_text_edit.setPlainText("这是一段逐字对齐的参考文本。")
        page.tts_service_dir_edit.setText("D:/GPT-SoVITS")
        page.tts_url_edit.setText("http://127.0.0.1:9880")
        page.apply_model_to_config()
        assert cfg.data["voice_chat_tts_model_gpt"] == "D:/GPT-SoVITS/GPT_weights/voice.ckpt"
        assert cfg.data["voice_chat_tts_model_sovits"] == "D:/GPT-SoVITS/SoVITS_weights/voice.pth"
        assert cfg.data["voice_chat_tts_ref_audio"] == "D:/GPT-SoVITS/ref.wav"
        assert cfg.data["voice_chat_tts_ref_text"] == "这是一段逐字对齐的参考文本。"
        assert cfg.data["voice_chat_tts_service_dir"] == "D:/GPT-SoVITS"
    finally:
        page.close()


def test_model_api_tts_section_shows_local_guide_only_for_gpt_sovits(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)
    config = Config(tmp_path)
    config.set("voice_chat_tts_backend", "gpt_sovits")
    assert config.save() is True
    dialog = ModernSettingsDialog(config, include_ai=True)
    try:
        page = dialog.voice_chat_page
        guide = dialog.findChild(QLabel, "ttsLocalGuide")
        assert guide is not None
        assert "权重" in guide.text()
        assert "参考音频" in guide.text() and "逐字对齐" in guide.text()
        assert guide.isHidden() is False
        for key in (
            "voice_chat_tts_model_gpt", "voice_chat_tts_model_sovits",
            "voice_chat_tts_ref_audio", "voice_chat_tts_ref_text",
            "voice_chat_tts_url", "voice_chat_tts_service_dir",
        ):
            row = dialog.findChild(SettingRow, f"settingRow_{key}")
            assert row is not None and not row.isHidden(), key

        page.tts_backend_select.setCurrentData("doubao_cloud")
        _qapp().processEvents()
        # 说明标签固定存在且高度固定，只切换文案，不再显隐导致页面高度跳动
        assert guide.isHidden() is False
        assert "豆包云" in guide.text()
        assert dialog.findChild(SettingRow, "settingRow_voice_chat_tts_model_gpt").isHidden()
        assert not dialog.findChild(SettingRow, "settingRow_voice_chat_tts_voice").isHidden()
    finally:
        dialog.close()
        _qapp().processEvents()
