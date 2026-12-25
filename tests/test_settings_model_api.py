# -*- coding: utf-8 -*-
"""「模型与 API」域 + 新版信息架构的聚焦回归。"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QLabel, QWidget  # noqa: E402

import pet.modern_settings_dialog as settings_mod  # noqa: E402
from pet.config import Config  # noqa: E402
from pet.modern_settings_dialog import ModernSettingsDialog, SettingRow  # noqa: E402
from pet.settings_widgets import SettingsSection  # noqa: E402


def _qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module", autouse=True)
def _ensure_qapp():
    app = _qapp()
    yield app
    app.processEvents()


def _dialog(tmp_path, monkeypatch, *, include_ai=True):
    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)
    return ModernSettingsDialog(Config(tmp_path), include_ai=include_ai)


def _page(dialog, title):
    index = next(i for i in range(dialog.sidebar.count())
                 if dialog.sidebar.item(i).text() == title)
    return dialog.pages.widget(index)


def _section(dialog, domain, title):
    page = _page(dialog, domain)
    for section in page.findChildren(SettingsSection):
        label = section.findChild(QLabel, "sectionTitle")
        if label is not None and label.text() == title:
            return section
    if title.endswith("（高级）"):
        for section in page.findChildren(SettingsSection):
            if section.toggle is not None and section.toggle.text() == title:
                return section
    raise AssertionError(f"「{domain}」里没有分区「{title}」")


def _row(dialog, key):
    row = dialog.findChild(SettingRow, f"settingRow_{key}")
    assert row is not None, f"缺少设置行 {key}"
    return row


def test_model_api_domain_sits_after_ai_and_contains_four_sections(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        labels = [dialog.sidebar.item(i).text() for i in range(dialog.sidebar.count())]
        assert "模型与 API" in labels
        assert labels.index("模型与 API") == labels.index("AI 与对话") + 1

        page = _page(dialog, "模型与 API")
        content = page.findChild(QWidget, "settingsDomain_model_api")
        assert content is not None
        titles = []
        layout = content.layout()
        for index in range(layout.count()):
            widget = layout.itemAt(index).widget()
            if isinstance(widget, SettingsSection):
                if widget.toggle is not None:
                    titles.append(widget.toggle.text())
                else:
                    label = widget.findChild(QLabel, "sectionTitle")
                    if label is not None:
                        titles.append(label.text())
        # 语音识别/语音合成已迁到「语音对话」域，模型与 API 只保留对话模型四节
        assert titles == [
            "对话模型", "深度思考与联网", "视觉能力", "生成参数（高级）",
        ]

        model_section = _section(dialog, "模型与 API", "对话模型")
        for key in ("provider_list", "provider_name", "api_url", "model", "api_key", "connection_test"):
            assert model_section.isAncestorOf(_row(dialog, key)), key
        assert _section(dialog, "模型与 API", "深度思考与联网").isAncestorOf(
            _row(dialog, "thinking_mode"))
        assert _section(dialog, "模型与 API", "视觉能力").isAncestorOf(
            _row(dialog, "vision_same"))
        generation = _section(dialog, "模型与 API", "生成参数（高级）")
        assert generation.advanced is True
        assert generation.isAncestorOf(_row(dialog, "timeout"))
        assert page.findChild(QLabel, "asrLocalGuide") is None
        assert page.findChild(QLabel, "ttsLocalGuide") is None
        assert page.findChild(QWidget, "servicePackCard") is None
    finally:
        dialog.close()
        _qapp().processEvents()


def test_voice_chat_domain_contains_asr_and_tts_sections(tmp_path, monkeypatch):
    """语音识别/语音合成小节迁入「语音对话」域：行、状态条、组件卡都在这里。"""
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        voice_page = _page(dialog, "语音对话")
        model_page = _page(dialog, "模型与 API")
        asr = _section(dialog, "语音对话", "语音识别")
        for key in ("voice_chat_asr_backend", "voice_chat_asr_url", "voice_chat_asr_language",
                    "voice_chat_asr_service_dir", "voice_chat_asr_autostart",
                    "voice_chat_asr_model_dir", "voice_chat_asr_device"):
            row = _row(dialog, key)
            assert asr.isAncestorOf(row), key
            assert voice_page.isAncestorOf(row), key
            assert not model_page.isAncestorOf(row), key
        assert asr.findChild(QWidget, "localAsrServiceStatus") is not None

        tts = _section(dialog, "语音对话", "语音合成")
        for key in ("voice_chat_tts_backend", "voice_chat_tts_voice", "voice_chat_tts_url",
                    "voice_chat_tts_autostart", "voice_chat_tts_service_dir",
                    "voice_chat_tts_ref_audio", "voice_chat_tts_ref_text",
                    "voice_chat_tts_language", "voice_chat_tts_model_gpt",
                    "voice_chat_tts_model_sovits", "voice_chat_hw_recommend",
                    "voice_chat_doubao_key"):
            row = _row(dialog, key)
            assert tts.isAncestorOf(row), key
            assert voice_page.isAncestorOf(row), key
            assert not model_page.isAncestorOf(row), key
        from pet.settings_voice_chat_domain import ServiceStatusBanner
        from pet.voice_component_ui import VoiceComponentStatus

        assert tts.findChild(ServiceStatusBanner) is not None
        assert asr.findChild(VoiceComponentStatus) is dialog.local_asr_component
        assert tts.findChild(VoiceComponentStatus) is dialog.tts_component
        # 低频的本地服务地址/目录收进各自的「高级」折叠，不占主视线
        for section, expected in (
            (asr, "本地识别服务（高级）"),
            (tts, "本地合成服务（高级）"),
        ):
            nested = [child for child in section.findChildren(SettingsSection)
                      if child.toggle is not None]
            assert [child.toggle.text() for child in nested] == [expected]
            assert nested[0].advanced is True
            assert nested[0].card.isHidden() is True
        # 旧长段说明已移除，改由行内「?」承载短说明
        assert voice_page.findChild(QLabel, "asrLocalGuide") is None
        assert voice_page.findChild(QLabel, "ttsLocalGuide") is None
        assert voice_page.findChild(QWidget, "servicePackCard") is None
    finally:
        dialog.close()
        _qapp().processEvents()


def test_voice_chat_domain_holds_behavior_and_voice_service_rows(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        voice_domain = _page(dialog, "语音对话")
        model_domain = _page(dialog, "模型与 API")
        ai_domain = _page(dialog, "AI 与对话")
        for key in ("voice_chat_enabled", "voice_chat_interrupt_enabled", "pet_volume",
                    "voice_chat_input_device", "voice_chat_endpoint_short_ms",
                    "voice_chat_wake_word_enabled", "voice_chat_wake_word",
                    "voice_chat_scene_assist_enabled"):
            row = _row(dialog, key)
            assert voice_domain.isAncestorOf(row), key
        for key in ("voice_chat_asr_backend", "voice_chat_asr_service_dir",
                    "voice_chat_tts_backend", "voice_chat_tts_url",
                    "voice_chat_doubao_key", "voice_chat_hw_recommend"):
            row = _row(dialog, key)
            assert voice_domain.isAncestorOf(row), key
            assert not model_domain.isAncestorOf(row), key
        # 重复入口已移除
        assert dialog.findChild(SettingRow, "settingRow_voice_chat_persona") is None
        assert dialog.findChild(SettingRow, "settingRow_voice_chat_llm_api_key") is None
        # 场景唯一入口在 AI 域「场景」分区（场景卡），语音域不再有独立的场景提示词行
        assert dialog.findChild(SettingRow, "settingRow_voice_chat_scene_prompt") is None
        assert _section(dialog, "AI 与对话", "场景").isAncestorOf(
            _row(dialog, "roleplay_enabled"))
        assert _section(dialog, "AI 与对话", "场景").isAncestorOf(
            _row(dialog, "roleplay_scene"))
        # 人设行在 AI 域「人设」分区
        assert _section(dialog, "AI 与对话", "人设").isAncestorOf(_row(dialog, "system_prompt"))
        assert ai_domain.isAncestorOf(_row(dialog, "system_prompt"))
        titles = [label.text() for label in voice_domain.findChildren(QLabel)
                  if label.objectName() == "sectionTitle"]
        assert "语音对话" in titles and "语音识别" in titles and "语音合成" in titles
    finally:
        dialog.close()
        _qapp().processEvents()


def test_ai_domain_keeps_behavior_sections(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        page = _page(dialog, "AI 与对话")
        titles = []
        for section in page.findChildren(SettingsSection):
            if section.toggle is not None:
                titles.append(section.toggle.text())
            else:
                label = section.findChild(QLabel, "sectionTitle")
                if label is not None:
                    titles.append(label.text())
        assert titles == [
            "人设", "场景", "系统通知", "助手回复朗读", "对话窗口",
        ]
        for key in ("system_prompt", "roleplay_enabled", "roleplay_scene",
                    "system_notifications_enabled", "chat_reply_voice_enabled",
                    "chat_ui_style"):
            assert page.isAncestorOf(_row(dialog, key)), key
    finally:
        dialog.close()
        _qapp().processEvents()


@pytest.mark.parametrize("alias,title", [
    ("voice_chat", "语音对话"),
    ("ai", "AI 与对话"),
    ("models", "模型与 API"),
    ("model_api", "模型与 API"),
    ("models_api", "模型与 API"),
    ("memory", "记忆"),
    ("memories", "记忆"),
    ("voice", "语音"),
    ("feature", "功能"),
    ("features", "功能"),
])
def test_select_page_accepts_aliases(tmp_path, monkeypatch, alias, title):
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        assert dialog.select_page(alias) is True
        assert dialog.sidebar.currentItem().text() == title
    finally:
        dialog.close()
        _qapp().processEvents()


def test_no_chat_bundle_constructs_and_omits_chat_model_section(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch, include_ai=False)
    try:
        assert dialog.ai_page is None
        # 没有 AI 页 → 模型域没有可挂小节 → 整个侧栏域隐藏
        labels = [dialog.sidebar.item(i).text() for i in range(dialog.sidebar.count())]
        assert "模型与 API" not in labels
        assert "待分类（开发期）" not in [label.text() for label in dialog.findChildren(QLabel)]
    finally:
        dialog.close()
        _qapp().processEvents()


def test_memory_domain_is_independent_sidebar_domain(tmp_path, monkeypatch):
    """2026-12-19 Q6 A：记忆四行迁出「AI 与对话」成独立侧栏域，说明按角色/本机/可管理。"""
    dialog = _dialog(tmp_path, monkeypatch)
    try:
        labels = [dialog.sidebar.item(i).text() for i in range(dialog.sidebar.count())]
        assert "记忆" in labels
        assert labels.index("记忆") == labels.index("模型与 API") + 1
        memory_page = _page(dialog, "记忆")
        ai_page = _page(dialog, "AI 与对话")
        section = _section(dialog, "记忆", "记忆")
        for key in ("chat_memory_enabled", "chat_memory_auto_extract",
                    "chat_memory_extract_interval", "chat_memory_manage"):
            row = _row(dialog, key)
            assert memory_page.isAncestorOf(row), key
            assert not ai_page.isAncestorOf(row), key
            assert section.isAncestorOf(row), key
        description = section.description_label.text()
        assert "按角色" in description and "本机" in description
        assert "查看与管理" in description
        assert "待分类（开发期）" not in [lb.text() for lb in dialog.findChildren(QLabel)]
    finally:
        dialog.close()
        _qapp().processEvents()


def test_no_chat_bundle_hides_memory_domain(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch, include_ai=False)
    try:
        labels = [dialog.sidebar.item(i).text() for i in range(dialog.sidebar.count())]
        assert "记忆" not in labels
    finally:
        dialog.close()
        _qapp().processEvents()
