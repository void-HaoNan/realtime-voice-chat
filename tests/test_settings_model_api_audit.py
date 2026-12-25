# -*- coding: utf-8 -*-
"""「模型与 API」2026-12-20 审计：向导式对话模型表单、连接测试可见性、组件状态卡挂载。"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

import pet.modern_settings_dialog as settings_mod  # noqa: E402
from pet.config import Config  # noqa: E402
from pet.modern_settings_dialog import ModernSettingsDialog, SettingRow  # noqa: E402


def _app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module", autouse=True)
def _ensure_qapp():
    app = _app()
    yield app
    app.processEvents()


def _dialog(tmp_path, monkeypatch, *, config=None, width=800, height=560):
    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)
    dialog = ModernSettingsDialog(config or Config(tmp_path), include_ai=True)
    dialog.resize(width, height)
    dialog.show()
    for index in range(dialog.sidebar.count()):
        if dialog.sidebar.item(index).text() == "模型与 API":
            dialog.sidebar.setCurrentRow(index)
            break
    _app().processEvents()
    return dialog


def _select_domain(dialog, title):
    for index in range(dialog.sidebar.count()):
        if dialog.sidebar.item(index).text() == title:
            dialog.sidebar.setCurrentRow(index)
            break
    _app().processEvents()


def test_chat_model_section_uses_wizard_form_rows(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        page = dialog.ai_page
        for key in ("provider_list", "provider_name", "api_url", "model",
                    "api_key", "connection_test"):
            row = dialog.findChild(SettingRow, f"settingRow_{key}")
            assert row is not None, key
            assert row.property("formStyle") is True, key
            assert row.hint_label.isHidden() is True, key
            assert row.help_button.isVisible() is True, key
        labels = {
            "provider_list": "服务商",
            "provider_name": "服务商名称",
            "api_url": "API 地址",
            "model": "模型",
            "api_key": "API Key",
            "connection_test": "连接测试",
        }
        for key, title in labels.items():
            row = dialog.findChild(SettingRow, f"settingRow_{key}")
            assert row.label.text() == title, key
        # 表单控件伸展占满右侧（不再挤在 220px 固定列里）
        row = dialog.findChild(SettingRow, "settingRow_api_url")
        assert row.control.width() > 220, row.control.width()
        assert row.control.width() >= row.width() - 104 - 16 - 16 - 12 - 4
        # 人设提示词在 AI 域而不是模型页
        prompt_row = dialog.findChild(SettingRow, "settingRow_system_prompt")
        assert prompt_row is not None and prompt_row.label.text() == "人设提示词"
        assert not dialog.pages.currentWidget().isAncestorOf(prompt_row)
        # API Key 可显隐
        assert page.key.echoMode().name == "Password"
        page.key_visible_btn.setChecked(True)
        _app().processEvents()
        assert page.key.echoMode().name == "Normal"
        page.key_visible_btn.setChecked(False)
        assert page.key.echoMode().name == "Password"
    finally:
        dialog.close()
        _app().processEvents()


def test_connection_test_result_label_is_visible_inside_row(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        page = dialog.ai_page
        assert page.test_result.objectName() == "aiTestResult"
        assert page.test_result.isVisible() is True
        assert page.test_result.text() == "未测试"
        row = dialog.findChild(SettingRow, "settingRow_connection_test")
        assert row.control.isAncestorOf(page.test_result)
        assert row.hint_label.text() == "验证地址、模型与 Key 是否可用。"
        page._on_test_done(True, "连接成功")
        assert page.test_result.text() == "连接成功"
        assert page.test_result.property("tone") == "ok"
        assert page.test_result.isVisible() is True
    finally:
        dialog.close()
        _app().processEvents()


def test_add_provider_from_wizard_template_and_live_label(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        page = dialog.ai_page
        # 输入服务商名称/模型时下拉标签实时跟随
        page.name.setText("我的服务")
        page.model.setText("my-model")
        assert page.provider_combo.currentText() == "我的服务 · my-model"

        page._add_provider("deepseek")
        pid = page.settings.active_provider
        provider = page.settings.providers[pid]
        assert pid != "openai-main"
        assert provider.name == "DeepSeek"
        assert provider.base_url == "https://api.deepseek.com"
        assert provider.model == "deepseek-flash"
        # 模板新建不继承旧服务的 API Key
        assert page._provider_drafts[pid]["key"] == ""
        assert page.provider_combo.currentData() == pid

        page._add_provider("custom")
        custom_pid = page.settings.active_provider
        custom = page.settings.providers[custom_pid]
        assert custom.name == "自定义服务"
        assert custom.base_url == ""
        assert custom_pid not in ("openai-main", pid)
    finally:
        dialog.close()
        _app().processEvents()


def test_installed_components_show_installed_in_voice_chat_page(tmp_path, monkeypatch):
    # GPT-SoVITS 指向带 api_v2.py + runtime/python.exe 的目录 → 应显示已安装
    gpt_dir = tmp_path / "GPT-SoVITS"
    (gpt_dir / "runtime").mkdir(parents=True)
    (gpt_dir / "api_v2.py").write_text("# api", encoding="utf-8")
    (gpt_dir / "runtime" / "python.exe").write_bytes(b"")
    cfg = Config(tmp_path / "data")
    cfg.set("voice_chat_asr_backend", "whisper")
    cfg.set("voice_chat_tts_backend", "gpt_sovits")
    cfg.set("voice_chat_tts_service_dir", str(gpt_dir))
    assert cfg.save() is True

    import realtime_voice_chat.asr_service as asr_service

    monkeypatch.setattr(
        asr_service, "find_local_asr_model",
        lambda config_dir="", backend="": (str(tmp_path / "whisper-model")
                                           if backend == "whisper" else None))
    dialog = _dialog(tmp_path, monkeypatch, config=cfg)
    try:
        # 识别/合成小节已迁到「语音对话」域，切到该页再看可见性
        _select_domain(dialog, "语音对话")
        asr_card = dialog.local_asr_component
        tts_card = dialog.tts_component
        assert asr_card.isVisible() is True
        assert asr_card.status_label.text() == "已安装"
        assert tts_card.isVisible() is True
        assert tts_card.component_id == "tts-gpt-sovits"
        assert tts_card.status_label.text() == "已安装"
        # 旧服务包卡不再挂载，也不会出现「未安装」误导文案
        assert dialog.findChild(QLabel, "servicePackStatus") is None
    finally:
        dialog.close()
        _app().processEvents()


def test_component_cards_follow_backend_switches(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        _select_domain(dialog, "语音对话")
        page = dialog.voice_chat_page
        asr_card = dialog.local_asr_component
        tts_card = dialog.tts_component
        page.asr_backend_select.setCurrentData("qwen3")
        page.tts_backend_select.setCurrentData("gpt_sovits")
        _app().processEvents()
        assert asr_card.isVisible() is True
        assert asr_card.component_id == "asr-qwen3"
        assert tts_card.isVisible() is True
        assert tts_card.component_id == "tts-gpt-sovits"
        page.asr_backend_select.setCurrentData("doubao_cloud")
        page.tts_backend_select.setCurrentData("doubao_cloud")
        _app().processEvents()
        assert asr_card.isVisible() is False
        assert tts_card.isVisible() is False
    finally:
        dialog.close()
        _app().processEvents()
