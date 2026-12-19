# -*- coding: utf-8 -*-
"""设置页「模型与 API」独立侧栏域（2026-12-18 信息架构改版）。

把所有「模型 / API / 本地服务」配置集中到一页，按任务分成六节：

1. 对话模型：服务商清单、当前服务商、地址、模型、密钥、连接测试（行来自 AI 页）；
2. 深度思考与联网：思考模式 / 强度、联网搜索（行来自 AI 页）；
3. 视觉能力：视觉复用 / 模型 / 地址 / 密钥（仅视觉模块激活时挂出，但行照常认领防掉「待分类」）；
4. 生成参数（高级）：超时、温度、最大输出、跳过证书验证（高级折叠）；
5. 语音识别：识别后端 / 地址 / 语言 / 本地服务目录 / 自启 / 模型目录 / 设备 + 本地识别状态条；
6. 语音合成：合成后端 / 音色 / 地址 / 自启 / 服务目录 / 参考音频与文本 / 语言 / 权重路径 /
   显卡推荐 / 豆包云密钥 + 本地合成服务状态条。

行为类设置（人设、场景扮演、系统通知、朗读、对话窗口、记忆）留在「AI 与对话」；语音对话的
开关/音量/设备/弹幕/断句留在「语音对话」。本模块只做域页装配，保存由对话框统一接线
（``voice_chat_page.apply_model_to_config()`` 与 ``ai_page.save()``）。
"""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from . import feature_activation as _fa
from .asr_status_banner import LocalAsrStatusBanner
from .service_pack_host import pack_id_for_backend
from .service_pack_ui import ServicePackCard
from .settings_voice_chat_domain import ServiceStatusBanner
from .settings_widgets import SettingsSection, lock_label_height

SECTION_TITLE = "模型与 API"

#: 语音合成小节顶部的配置说明（固定高度：切换引擎只换文案，不改变页面高度）。
TTS_LOCAL_GUIDE_TEXT = (
    "本地 GPT-SoVITS：选择或填写 GPT 与 SoVITS 权重文件；"
    "参考音频取 3–10 秒清晰人声；参考文本逐字对齐。"
    "服务地址与安装目录决定桌宠如何启动它。"
)
TTS_CLOUD_GUIDE_TEXT = (
    "豆包云合成：填写豆包语音 Key 即可使用；音色留空用默认音色。"
    "本地 GPT-SoVITS 服务参数在切换到本地引擎时显示。"
)
ASR_GUIDE_TEXT = (
    "本地识别服务由桌宠自动启动；切换引擎并保存后会自动重启本地识别服务，"
    "模型加载需要数秒，右下角会显示启动进度与失败原因。"
)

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
ASR_ROW_KEYS = (
    "voice_chat_asr_backend",
    "voice_chat_asr_url",
    "voice_chat_asr_language",
    "voice_chat_asr_service_dir",
    "voice_chat_asr_autostart",
    "voice_chat_asr_model_dir",
    "voice_chat_asr_device",
)
TTS_ROW_KEYS = (
    "voice_chat_tts_backend",
    "voice_chat_tts_voice",
    "voice_chat_tts_url",
    "voice_chat_tts_autostart",
    "voice_chat_tts_service_dir",
    "voice_chat_tts_ref_audio",
    "voice_chat_tts_ref_text",
    "voice_chat_tts_language",
    "voice_chat_tts_model_gpt",
    "voice_chat_tts_model_sovits",
    "voice_chat_hw_recommend",
    "voice_chat_doubao_api_key",
)


def _mount_banner(section: SettingsSection, banner: QWidget) -> None:
    """把状态条插到小节标题/描述之后、设置卡片之前（小节顶部）。"""
    layout = section.layout()
    if layout is not None:
        layout.insertWidget(2, banner)


def _sync_tts_banner(banner: ServiceStatusBanner, backend, guide: QLabel | None = None) -> None:
    local = str(backend or "doubao_cloud") == "gpt_sovits"
    banner.setVisible(local)
    if guide is not None:
        text = TTS_LOCAL_GUIDE_TEXT if local else TTS_CLOUD_GUIDE_TEXT
        guide.setText(text)
        guide.setToolTip(text)


def _bind_tts_banner(dialog, banner: ServiceStatusBanner, guide: QLabel | None = None) -> None:
    page = getattr(dialog, "voice_chat_page", None)
    backend = "doubao_cloud"
    config = getattr(dialog, "config", None)
    if config is not None:
        try:
            backend = config.get("voice_chat_tts_backend") or backend
        except Exception:  # noqa: BLE001 - 读配置失败按默认云后端
            backend = "doubao_cloud"
    select = getattr(page, "tts_backend_select", None)
    if select is not None:
        backend = select.currentData() or backend
    signal = getattr(page, "tts_backend_changed", None)
    if signal is not None:
        signal.connect(lambda value: _sync_tts_banner(banner, value, guide))
    _sync_tts_banner(banner, backend, guide)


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


def _build_voice_sections(content: QWidget, dialog, claim) -> list[QWidget]:
    page = getattr(dialog, "voice_chat_page", None)
    if page is None:
        return []
    sections: list[QWidget] = []
    asr_rows = claim(*ASR_ROW_KEYS)
    if asr_rows:
        asr_section = SettingsSection("语音识别", asr_rows, content)
        banner = LocalAsrStatusBanner(dialog.config, parent=asr_section)
        _mount_banner(asr_section, banner)
        # 固定高度的说明：切换引擎并保存后主程序会自动重启本地识别服务并显示启动进度。
        asr_guide = QLabel(ASR_GUIDE_TEXT, asr_section)
        asr_guide.setObjectName("asrLocalGuide")
        asr_guide.setWordWrap(True)
        asr_guide.setAccessibleName("本地语音识别配置说明")
        lock_label_height(asr_guide, lines=2)
        asr_guide.setToolTip(ASR_GUIDE_TEXT)
        layout = asr_section.layout()
        if layout is not None:
            layout.insertWidget(3, asr_guide)
        asr_signal = getattr(page, "asr_backend_changed", None)
        if asr_signal is not None:
            asr_signal.connect(lambda _backend: banner.refresh())
        dialog.local_asr_banner = banner
        asr_pack_card = ServicePackCard(dialog.config, "asr", parent=asr_section)
        initial_asr_pack = "asr-qwen3"
        try:
            cfg_backend = str(dialog.config.get("voice_chat_asr_backend") or "").strip()
        except Exception:  # noqa: BLE001 - 读配置失败按默认本地包展示
            cfg_backend = ""
        initial_asr_pack = pack_id_for_backend("asr", cfg_backend) or initial_asr_pack
        asr_pack_card.set_pack(initial_asr_pack)
        if asr_signal is not None:
            def _sync_asr_pack(_backend, _card=asr_pack_card):
                pack_id = pack_id_for_backend("asr", _backend)
                if pack_id:
                    _card.set_pack(pack_id)
            asr_signal.connect(_sync_asr_pack)
        asr_layout = asr_section.layout()
        if asr_layout is not None:
            asr_layout.insertWidget(4, asr_pack_card)
        dialog.local_asr_pack_card = asr_pack_card
        sections.append(asr_section)
    tts_rows = claim(*TTS_ROW_KEYS)
    if tts_rows:
        tts_section = SettingsSection("语音合成", tts_rows, content)
        banner = ServiceStatusBanner(dialog.config, parent=tts_section)
        _mount_banner(tts_section, banner)
        guide = QLabel(TTS_CLOUD_GUIDE_TEXT, tts_section)
        guide.setObjectName("ttsLocalGuide")
        guide.setWordWrap(True)
        guide.setAccessibleName("语音合成配置说明")
        lock_label_height(guide, lines=2)
        guide.setToolTip(TTS_CLOUD_GUIDE_TEXT)
        layout = tts_section.layout()
        if layout is not None:
            layout.insertWidget(3, guide)
        _bind_tts_banner(dialog, banner, guide)
        dialog.tts_status_banner = banner
        dialog.tts_local_guide = guide
        tts_pack_card = ServicePackCard(dialog.config, "tts", parent=tts_section)
        tts_layout = tts_section.layout()
        if tts_layout is not None:
            tts_layout.insertWidget(4, tts_pack_card)
        dialog.tts_pack_card = tts_pack_card
        sections.append(tts_section)
    return sections


def build_domain(dialog, claim) -> QWidget | None:
    """构造「模型与 API」域页内容；没有任何可挂小节时返回 ``None``（侧栏自动隐藏）。"""
    content = QWidget(dialog)
    content.setObjectName("settingsDomain_model_api")
    layout = QVBoxLayout(content)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(18)
    sections = _build_ai_sections(content, dialog, claim)
    sections.extend(_build_voice_sections(content, dialog, claim))
    if not sections:
        content.deleteLater()
        return None
    for section in sections:
        layout.addWidget(section)
    layout.addStretch(1)
    return content
