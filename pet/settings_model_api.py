# -*- coding: utf-8 -*-
"""设置页「模型与 API」独立侧栏域（2026-12-18 信息架构改版；2026-12-20 审计精简）。

把所有「模型 / API / 本地服务」配置集中到一页，按任务分成六节：

1. 对话模型：向导式表单（服务商选择/模板新建、服务商名称、API 地址、模型、API Key、连接测试）；
2. 深度思考与联网：思考模式 / 强度、联网搜索（行来自 AI 页）；
3. 视觉能力：视觉复用 / 模型 / 地址 / 密钥（仅视觉模块激活时挂出，但行照常认领防掉「待分类」）；
4. 生成参数（高级）：超时、温度、最大输出、跳过证书验证（高级折叠）；
5. 语音识别：识别引擎 / 语言 + 本地识别状态条 + 本地组件状态卡；服务地址/目录/自启/
   模型目录/设备收进「本地识别服务（高级）」折叠；
6. 语音合成：合成引擎 / 语言 / 音色 / 参考音频与文本 / 权重 / 显卡探测 / 豆包云密钥 +
   本地合成状态条 + 本地组件状态卡；服务地址/安装目录/自启收进「本地合成服务（高级）」折叠。

行为类设置（人设、场景扮演、系统通知、朗读、对话窗口、记忆）留在「AI 与对话」；语音对话的
开关/音量/设备/弹幕/断句留在「语音对话」。本模块只做域页装配，保存由对话框统一接线
（``voice_chat_page.apply_tts_to_config()`` / ``apply_asr_to_config()`` 与 ``ai_page.save()``；识别分区仅 ``voice_chat`` 激活时挂出）。
"""

from __future__ import annotations

from PySide6.QtWidgets import QVBoxLayout, QWidget

from . import feature_activation as _fa
from .asr_status_banner import LocalAsrStatusBanner
from .settings_voice_chat_domain import ServiceStatusBanner
from .settings_widgets import SettingsSection
from .voice_component_ui import VoiceComponentStatus

SECTION_TITLE = "模型与 API"

CHAT_MODEL_ROW_KEYS = (
    "provider_list",
    "provider_name",
    "api_url",
    "model",
    "api_key",
    "connection_test",
)
THINKING_ROW_KEYS = (
    "thinking_mode",
    "reasoning_effort",
    "web_search_enabled",
    "web_search_engine",
    "web_search_key",
    "web_search_max_results",
    "web_search_fetch_pages",
)
VISION_ROW_KEYS = ("vision_same", "vision_model", "vision_url", "vision_key")
GENERATION_ROW_KEYS = ("timeout", "temperature", "max_tokens", "skip_ssl")

#: 语音识别：主视线只留引擎与语言；服务/目录类低频项收进折叠。
ASR_PRIMARY_ROW_KEYS = ("voice_chat_asr_backend", "voice_chat_asr_language")
ASR_EXTRA_ROW_KEYS = (
    "voice_chat_asr_url",
    "voice_chat_asr_service_dir",
    "voice_chat_asr_autostart",
    "voice_chat_asr_model_dir",
    "voice_chat_asr_device",
)
ASR_ROW_KEYS = ASR_PRIMARY_ROW_KEYS + ASR_EXTRA_ROW_KEYS

#: 语音合成：主视线留引擎、语言、音色/云密钥、参考音频与权重、显卡探测。
TTS_PRIMARY_ROW_KEYS = (
    "voice_chat_tts_backend",
    "voice_chat_tts_language",
    "voice_chat_tts_voice",
    "voice_chat_doubao_key",
    "voice_chat_tts_ref_audio",
    "voice_chat_tts_ref_text",
    "voice_chat_tts_model_gpt",
    "voice_chat_tts_model_sovits",
    "voice_chat_hw_recommend",
)
TTS_EXTRA_ROW_KEYS = (
    "voice_chat_tts_url",
    "voice_chat_tts_autostart",
    "voice_chat_tts_service_dir",
)
TTS_ROW_KEYS = TTS_PRIMARY_ROW_KEYS + TTS_EXTRA_ROW_KEYS

#: 后端 → voice_components 组件 id（云端后端没有本地组件卡）。
ASR_COMPONENT_BY_BACKEND = {"whisper": "asr-whisper", "qwen3": "asr-qwen3"}
TTS_COMPONENT_BY_BACKEND = {"gpt_sovits": "tts-gpt-sovits"}

ASR_EXTRA_DESCRIPTION = "服务地址、目录与识别设备；默认即可用，一般不用改。"
TTS_EXTRA_DESCRIPTION = "服务地址、安装目录与随桌宠启停；默认即可用。"


def _mount_banner(section: SettingsSection, banner: QWidget) -> None:
    """把状态条插到小节标题/描述之后、设置卡片之前（小节顶部）。"""
    layout = section.layout()
    if layout is not None:
        layout.insertWidget(2, banner)


def _mount_after_banner(section: SettingsSection, widget: QWidget) -> None:
    layout = section.layout()
    if layout is not None:
        layout.insertWidget(3, widget)


def _component_for_backend(kind: str, backend) -> str:
    key = str(backend or "").strip().lower()
    if kind == "asr":
        return ASR_COMPONENT_BY_BACKEND.get(key, "")
    return TTS_COMPONENT_BY_BACKEND.get(key, "")


def _backend_value(dialog, page, select_attr: str, config_key: str, default: str) -> str:
    backend = default
    config = getattr(dialog, "config", None)
    if config is not None:
        try:
            backend = str(config.get(config_key) or backend)
        except Exception:  # noqa: BLE001 - 读配置失败按默认后端
            backend = default
    select = getattr(page, select_attr, None)
    if select is not None:
        backend = str(select.currentData() or backend)
    return backend


def _sync_tts_banner(banner: ServiceStatusBanner, backend) -> None:
    local = str(backend or "doubao_cloud") == "gpt_sovits"
    banner.setVisible(local)


def _build_ai_sections(content: QWidget, dialog, claim) -> list[QWidget]:
    if dialog.ai_page is None:
        return []
    sections: list[QWidget] = []
    chat_rows = claim(*CHAT_MODEL_ROW_KEYS)
    if chat_rows:
        sections.append(SettingsSection("对话模型", chat_rows, content))
    thinking_rows = claim(*THINKING_ROW_KEYS)
    if thinking_rows:
        sections.append(SettingsSection("深度思考与联网", thinking_rows, content))
    # 视觉行即使模块停用也要认领（防掉「待分类」），挂不挂出看模块激活态。
    vision_rows = claim(*VISION_ROW_KEYS)
    if vision_rows and _fa.is_active("vision"):
        sections.append(SettingsSection("视觉能力", vision_rows, content))
    generation_rows = claim(*GENERATION_ROW_KEYS)
    if generation_rows:
        sections.append(SettingsSection(
            "生成参数（高级）", generation_rows, content, advanced=True))
    return sections


def _build_asr_section(content: QWidget, dialog, claim) -> QWidget | None:
    page = getattr(dialog, "voice_chat_page", None)
    if page is None:
        return None
    # 行照常 claim（防掉「待分类」并保有控件），但识别分区只归语音对话模块：
    # 只开「语音报时」时不挂出，也不写回识别键。
    primary_rows = claim(*ASR_PRIMARY_ROW_KEYS)
    extra_rows = claim(*ASR_EXTRA_ROW_KEYS)
    if not primary_rows or not _fa.is_active("voice_chat"):
        return None
    section = SettingsSection("语音识别", primary_rows, content)
    banner = LocalAsrStatusBanner(dialog.config, parent=section)
    _mount_banner(section, banner)
    component = VoiceComponentStatus(dialog.config, "asr", parent=section)
    _mount_after_banner(section, component)
    extra_section = None
    if extra_rows:
        extra_section = SettingsSection(
            "本地识别服务（高级）", extra_rows, section, advanced=True,
            description=ASR_EXTRA_DESCRIPTION)
        layout = section.layout()
        if layout is not None:
            layout.addWidget(extra_section)

    def _sync(backend=None):
        if backend is None:
            backend = _backend_value(
                dialog, page, "asr_backend_select", "voice_chat_asr_backend", "whisper")
        local = str(backend or "").strip().lower() != "doubao_cloud"
        if local:
            was_visible = banner.isVisible()
            banner.setVisible(True)
            if was_visible:
                banner.refresh()
        else:
            banner.setVisible(False)
        cid = _component_for_backend("asr", backend)
        if cid:
            component.setVisible(True)
            if component.component_id != cid:
                component.set_component_id(cid)
            else:
                component.refresh()
        else:
            component.setVisible(False)
        section.card.refresh_separators()
        if extra_section is not None:
            extra_section.card.refresh_separators()

    _sync()
    signal = getattr(page, "asr_backend_changed", None)
    if signal is not None:
        signal.connect(lambda value: _sync(value))
    dialog.local_asr_banner = banner
    dialog.local_asr_component = component
    return section


def _build_tts_section(content: QWidget, dialog, claim) -> QWidget | None:
    page = getattr(dialog, "voice_chat_page", None)
    if page is None:
        return None
    primary_rows = claim(*TTS_PRIMARY_ROW_KEYS)
    extra_rows = claim(*TTS_EXTRA_ROW_KEYS)
    if not primary_rows:
        return None
    section = SettingsSection("语音合成", primary_rows, content)
    banner = ServiceStatusBanner(dialog.config, parent=section)
    _mount_banner(section, banner)
    component = VoiceComponentStatus(dialog.config, "tts", parent=section)
    _mount_after_banner(section, component)
    extra_section = None
    if extra_rows:
        extra_section = SettingsSection(
            "本地合成服务（高级）", extra_rows, section, advanced=True,
            description=TTS_EXTRA_DESCRIPTION)
        layout = section.layout()
        if layout is not None:
            layout.addWidget(extra_section)

    def _sync(backend=None):
        if backend is None:
            backend = _backend_value(
                dialog, page, "tts_backend_select", "voice_chat_tts_backend", "doubao_cloud")
        _sync_tts_banner(banner, backend)
        cid = _component_for_backend("tts", backend)
        if cid:
            component.setVisible(True)
            if component.component_id != cid:
                component.set_component_id(cid)
            else:
                component.refresh()
        else:
            component.setVisible(False)
        section.card.refresh_separators()
        if extra_section is not None:
            extra_section.card.refresh_separators()

    def _apply_install_updates(updates):
        # 安装完成后的配置更新：有对应输入框就回填输入框（随「保存并退出」落盘），
        # 没有输入框的键直接写入当前 Config。
        edits = {"voice_chat_tts_service_dir": getattr(page, "tts_service_dir_edit", None)}
        for key, value in (updates or {}).items():
            edit = edits.get(key)
            if edit is not None:
                edit.setText(str(value or ""))
                continue
            try:
                dialog.config.set(key, value)
            except Exception:  # noqa: BLE001 - 回填失败不影响安装结果
                pass

    component.installed.connect(_apply_install_updates)
    _sync()
    signal = getattr(page, "tts_backend_changed", None)
    if signal is not None:
        signal.connect(lambda value: _sync(value))
    dialog.tts_status_banner = banner
    dialog.tts_component = component
    return section


def build_domain(dialog, claim) -> QWidget | None:
    """构造「模型与 API」域页内容；没有任何可挂小节时返回 ``None``（侧栏自动隐藏）。"""
    content = QWidget(dialog)
    content.setObjectName("settingsDomain_model_api")
    layout = QVBoxLayout(content)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(18)
    sections = _build_ai_sections(content, dialog, claim)
    asr_section = _build_asr_section(content, dialog, claim)
    if asr_section is not None:
        sections.append(asr_section)
    tts_section = _build_tts_section(content, dialog, claim)
    if tts_section is not None:
        sections.append(tts_section)
    if not sections:
        content.deleteLater()
        return None
    for section in sections:
        layout.addWidget(section)
    layout.addStretch(1)
    return content
