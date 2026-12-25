# -*- coding: utf-8 -*-
"""设置页「模型与 API」独立侧栏域（2026-12-18 信息架构改版；2026-12-20 审计精简；
2026-12-25 语音识别/合成迁出到「语音对话」域）。

本域只放**对话模型相关**配置，按任务分成四节：

1. 对话模型：向导式表单（服务商选择/模板新建、服务商名称、API 地址、模型、API Key、连接测试）；
2. 深度思考与联网：思考模式 / 强度、联网搜索（行来自 AI 页）；
3. 视觉能力：视觉复用 / 模型 / 地址 / 密钥（仅视觉模块激活时挂出，但行照常认领防掉「待分类」）；
4. 生成参数（高级）：超时、温度、最大输出、跳过证书验证（高级折叠）。

**语音识别 / 语音合成已迁到「语音对话」域**（``pet/settings_voice_chat_domain.py``）：
两套服务是语音能力的直接组成部分，用户在「语音对话」一步就能配齐；本域不再挂它们。
行为类设置（人设、场景、系统通知、朗读、对话窗口、记忆）留在「AI 与对话」；
语音对话的开关/音量/设备/弹幕/断句/唤醒词留在「语音对话」。本模块只做域页装配，
保存由对话框统一接线（``ai_page.save()``）。
"""

from __future__ import annotations

from PySide6.QtWidgets import QVBoxLayout, QWidget

from . import feature_activation as _fa
from .settings_widgets import SettingsSection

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


def build_domain(dialog, claim) -> QWidget | None:
    """构造「模型与 API」域页内容；没有任何可挂小节时返回 ``None``（侧栏自动隐藏）。"""
    content = QWidget(dialog)
    content.setObjectName("settingsDomain_model_api")
    layout = QVBoxLayout(content)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(18)
    sections = _build_ai_sections(content, dialog, claim)
    if not sections:
        content.deleteLater()
        return None
    for section in sections:
        layout.addWidget(section)
    layout.addStretch(1)
    return content
