# -*- coding: utf-8 -*-
"""语音报时设置页（简化版）回归：不再重复配置引擎/凭据，只保留行为开关与跳转入口。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pet import tts  # noqa: E402
from pet.settings_widgets import SettingRow  # noqa: E402
from pet.voice_chime import DEFAULT_BACKEND, default_chime_config  # noqa: E402
from pet.voice.chime_settings import VoiceChimeSettingsPage  # noqa: E402

TECHNICAL_MARKERS = (
    "http",
    ".com",
    "www.",
    "seed-tts",
    "uranus",
    "55000000",
    "voices.md",
    "ark-skills",
    "接口",
    "错误码",
    "资源号",
    "uuid",
    "sapi5",
    "ffmpeg",
    "comtypes",
    "keyring",
)


def _qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _page(tmp_path) -> VoiceChimeSettingsPage:
    from pet.config import Config

    _qapp()
    return VoiceChimeSettingsPage(Config(base=tmp_path))


def _keys(page) -> list[str]:
    return [row.objectName().replace("settingRow_", "") for row in page.findChildren(SettingRow)]


def test_page_has_no_old_backend_or_credential_rows(tmp_path):
    """旧的后端下拉 / 各后端参数行 / 凭据输入框全部移除。"""
    page = _page(tmp_path)
    keys = _keys(page)
    for gone in (
        "voice_chime_tts_backend",
        "tts_credentials",
        "voice_chime_voice",
        "voice_chime_rate",
        "voice_chime_pitch",
        "voice_chime_mimo_model",
        "voice_chime_mimo_voice",
        "voice_chime_mimo_style",
        "voice_chime_mimo_api_key",
        "voice_chime_sapi_voice",
        "voice_chime_sapi_rate",
        "voice_chime_doubao_speaker",
        "voice_chime_doubao_pitch",
    ):
        assert gone not in keys, f"旧引擎配置行不该还在：{gone}"
    assert not hasattr(page, "backend_select")
    assert not hasattr(page, "voice_select")
    assert not hasattr(page, "mimo_key_edit")


def test_page_keeps_behavior_rows_and_engine_shortcut(tmp_path):
    """行为设置保留；引擎收敛为一行「语音引擎」+「去配置」按钮。"""
    page = _page(tmp_path)
    keys = _keys(page)
    for kept in (
        "voice_chime_enabled",
        "voice_chime_schedule",
        "voice_chime_custom_times",
        "voice_chime_engine_info",
        "voice_chime_tts_fallback",
        "voice_chime_volume",
        "voice_chime_show_bubble",
        "voice_chime_show_quote",
        "voice_chime_preview",
        "voice_chime_custom_quotes_zh",
        "voice_chime_custom_quotes_en",
    ):
        assert kept in keys, f"行为设置行丢了：{kept}"

    row = page.findChild(SettingRow, "settingRow_voice_chime_engine_info")
    assert row is not None
    assert row.label.text() == "语音引擎"
    assert "语音合成" in row.hint_label.text()
    assert page.engine_info_btn.text() == "去配置"


def test_engine_button_emits_open_tts_settings_signal(tmp_path):
    page = _page(tmp_path)
    fired: list[int] = []
    page.open_tts_settings_requested.connect(lambda: fired.append(1))

    page.engine_info_btn.click()

    assert fired == [1], "「去配置」必须发出 open_tts_settings_requested"


def test_page_never_teaches_technical_details(tmp_path):
    page = _page(tmp_path)
    rows = page.findChildren(SettingRow)
    assert rows
    for row in rows:
        text = f"{row.label.text()} {row.hint_label.text()}".lower()
        for marker in TECHNICAL_MARKERS:
            assert marker not in text, f"{row.objectName()} 又把技术细节摆上界面了：{text}"


def test_field_copy_is_human_and_short():
    """在用 provider 的字段名/提示仍遵守短文案约束。"""
    for provider in tts.providers():
        if provider.id not in ("doubao", "gpt_sovits"):
            continue
        assert provider.fields, f"{provider.id} 必须有字段"
        for spec in provider.fields:
            assert len(spec.label) <= 8, f"{spec.key} 字段名太长：{spec.label}"
            assert 0 < len(spec.hint) <= 20, (
                f"{spec.key} 的提示必须是一句话且不超过 20 字：{spec.hint}"
            )


def test_provider_docstrings_keep_the_technical_details():
    """删掉的技术细节必须还在 provider 模块里（换个地方存档，不是丢掉）。"""
    from pet.tts import doubao, gpt_sovits

    assert "openspeech.bytedance.com" in doubao.__doc__
    assert "seed-tts-2.0" in doubao.__doc__
    assert "55000000" in doubao.__doc__
    assert "voice_chat_tts_url" in gpt_sovits.__doc__


def test_default_backend_is_doubao_shared_with_voice_chat(tmp_path):
    from pet.config import Config

    assert DEFAULT_BACKEND == "doubao"
    assert default_chime_config()["voice_chime_tts_backend"] == "doubao"
    cfg = Config(base=tmp_path)
    assert cfg.data["voice_chat_tts_backend"] in ("doubao_cloud", "gpt_sovits")
    assert tts.get("doubao").is_fallback is True
    assert tts.get("gpt_sovits").is_fallback is True


def test_settings_page_opens_with_invalid_persisted_values(tmp_path):
    """非法持久化值不得让设置页打不开。"""
    from pet.config import Config
    from pet.voice_chime import DEFAULT_VOLUME

    _qapp()
    cfg = Config(base=tmp_path)
    cfg.set("voice_chime_volume", None)
    cfg.set("voice_chime_schedule", "no-such-mode")
    page = VoiceChimeSettingsPage(cfg)
    assert page.volume_spin.value() == DEFAULT_VOLUME
    assert page.schedule_select.currentData() == "hourly"


def test_settings_page_round_trips_behavior_keys_through_save_reload(tmp_path):
    """行为键写回 → 落盘 → 重新加载：值必须活下来（reload 白名单门禁）。"""
    from pet.config import Config

    _qapp()
    cfg = Config(base=tmp_path)
    page = VoiceChimeSettingsPage(cfg)
    page.enabled_check.setChecked(True)
    page.schedule_select.setCurrentData("custom")
    page.custom_edit.setText("08:30, 12:00")
    page.fallback_check.setChecked(False)
    page.volume_spin.setValue(65)
    page.bubble_check.setChecked(False)
    page.quote_check.setChecked(False)
    page.custom_zh_edit.setPlainText("第一句\n第二句")
    page.apply_to_config()
    cfg.save()

    reloaded = Config(base=tmp_path)
    assert reloaded.get("voice_chime_enabled") is True
    assert reloaded.get("voice_chime_schedule") == "custom"
    assert reloaded.get("voice_chime_custom_times") == "08:30, 12:00"
    assert reloaded.get("voice_chime_tts_fallback") is False
    assert reloaded.get("voice_chime_volume") == 65
    assert reloaded.get("voice_chime_show_bubble") is False
    assert reloaded.get("voice_chime_show_quote") is False
    assert reloaded.get("voice_chime_custom_quotes_zh") == "第一句\n第二句"


def test_settings_page_does_not_write_shared_voice_chat_tts_keys(tmp_path):
    """报时设置页不写共享 voice_chat_tts_* 键（引擎配置只在语音合成页）。"""
    from pet.config import Config

    _qapp()
    cfg = Config(base=tmp_path)
    before = {
        key: cfg.get(key)
        for key in (
            "voice_chat_tts_backend",
            "voice_chat_tts_url",
            "voice_chat_tts_ref_audio",
            "voice_chat_tts_ref_text",
            "voice_chat_tts_language",
            "voice_chat_tts_voice",
        )
    }
    page = VoiceChimeSettingsPage(cfg)
    page.apply_to_config()
    for key, value in before.items():
        assert cfg.get(key) == value, f"报时设置页改了共享键：{key}"


def test_settings_page_preview_writes_config_and_requests_preview(tmp_path):
    """「试听」先落配置再发信号（服务端按最新值合成），且不落盘。"""
    from pet.config import Config

    _qapp()
    cfg = Config(base=tmp_path)
    page = VoiceChimeSettingsPage(cfg)
    seen: list[str] = []
    page.preview_requested.connect(seen.append)

    page.volume_spin.setValue(30)
    page.preview_btn.click()

    assert seen == [""], "试听应发出一次 preview_requested"
    assert cfg.get("voice_chime_volume") == 30, "试听前缀值须先写回内存 config"


def test_refresh_backend_rows_is_a_compatible_noop(tmp_path):
    page = _page(tmp_path)
    assert page.refresh_backend_rows() is None


def test_preview_button_is_not_disabled_by_old_engine_guard(tmp_path):
    """试听按钮保持可用；引擎未配置时由服务层气泡说明原因。"""
    page = _page(tmp_path)
    assert page.preview_btn.isEnabled()
