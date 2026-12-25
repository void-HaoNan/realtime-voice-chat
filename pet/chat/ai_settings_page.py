# -*- coding: utf-8 -*-
"""Modern settings AI 设置页 _AiSettingsPage。

从 modern_settings_dialog.py 纯机械搬移。现位于 pet/chat/ 下，原 `from .chat.xxx`
改为 `from .xxx`，其余 `from .xxx` 改为 `from ..xxx`（级别变化）。
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..config import ROLEPLAY_CAST_MAX_CHARS, ROLEPLAY_SCENE_MAX_CHARS
from ..onboarding_style import make_icon
from ..provider_templates import PROVIDER_TEMPLATES, TEMPLATE_CARD_TITLES, template_by_id
from ..settings_widgets import (
    ModernSelect,
    _line_edit,
    BrowserSpinBox,
    BrowserDoubleSpinBox,
    ToggleSwitch,
    ResourcePathPicker,
    ResponsiveActionRow,
    SettingsPopupMenu,
    SettingsSection,
    SettingRow,
    SettingsCard,
    configure_settings_action_popup,
)
from ..ui_tokens import palette as ui_palette, system_dark as ui_system_dark
from ..memory.models import LAYERS, normalize_layer
from ..memory.text import (
    LAYER_LABELS,
    entry_status,
    is_archived,
    is_expired,
    layer_of,
)
from .memory import ChatMemory, memory_path
from .themes import CHAT_UI_STYLE_LABELS, CHAT_UI_VIEW_ASPECT, theme_names
from .utils import _safe_emit
from .model_list_dialog import ModelListDialog

log = logging.getLogger(__name__)

_PROVIDER_TEST_SENSITIVE_FIELDS = frozenset({
    "base_url", "model", "key", "timeout", "temperature", "max_tokens",
    "verify_ssl", "thinking", "reasoning_effort",
})
_CHAT_MEMORY_SEARCH_DEBOUNCE_MS = 200


def _disable_auto_default(*buttons) -> None:
    """非提交按钮不允许回车触发（避免输入框回车误点「获取模型列表」等）。"""
    for button in buttons:
        if button is None:
            continue
        try:
            button.setAutoDefault(False)
            button.setDefault(False)
        except Exception:  # noqa: BLE001
            pass


def _key_input_box(edit, button, parent, reveal=None) -> QWidget:
    """密码输入框 + 可选显隐按钮 + 独立「清除」按钮（密钥三态：空=保留、输入=覆盖、清除=删除）。"""
    box = QWidget(parent)
    layout = QHBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    layout.addWidget(edit, 1)
    if reveal is not None:
        layout.addWidget(reveal)
    layout.addWidget(button)
    return box


def _model_input_box(edit, button, parent) -> QWidget:
    """模型输入框 + 「获取模型列表」按钮：保持手动输入，同时支持拉取后选择。"""
    box = QWidget(parent)
    layout = QHBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    layout.addWidget(edit, 1)
    layout.addWidget(button)
    return box


class _AiSettingsPage(QWidget):
    test_done = Signal(bool, str)

    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.setObjectName("aiSettingsContent")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        # No-chat bundles exclude pet.chat and never construct this optional page.
        from .models import ProviderConfig, SecretStore, WEB_SEARCH_KEYED_ENGINES
        from .providers import MODELS_TIMEOUT, fetch_model_list, test_connection
        from .web_search import ENGINE_LABELS

        self.config = config
        self._provider_config_type = ProviderConfig
        self._secret_store_type = SecretStore
        self._test_connection = test_connection
        self._fetch_model_list = fetch_model_list
        self._models_timeout = MODELS_TIMEOUT
        self.settings = config.chat_settings()
        provider = self.settings.active_config
        self._test_thread = None
        self._test_provider_id: str | None = None
        self._model_dialog = None
        self._vision_model_dialog = None
        self._secret_presence: dict[str, bool] = {}
        self._provider_drafts: dict[str, dict] = {}
        self._provider_dirty_fields: set[str] = set()
        self._deleted_provider_ids: set[str] = set()
        self._added_provider_ids: set[str] = set()
        self._web_dirty_fields: set[str] = set()
        self._loading_provider = False
        self.test_done.connect(self._on_test_done)

        self.provider_combo = ModernSelect(self, width=230)
        self.add_provider_btn = QPushButton("添加", self)
        self.delete_provider_btn = QPushButton("删除", self)
        for pid, provider_item in self.settings.providers.items():
            self.provider_combo.addItem(self._provider_label(provider_item), pid)
        self.provider_combo.setCurrentData(self.settings.active_provider)

        self.name = _line_edit(provider.name)
        self.url = _line_edit(provider.base_url)
        self.model = _line_edit(provider.model)
        self.fetch_models_btn = QPushButton("获取模型列表", self)
        self.fetch_models_btn.setObjectName("aiFetchModels")
        self.fetch_models_btn.setAccessibleName("获取对话模型列表")
        _disable_auto_default(self.fetch_models_btn)
        self.fetch_models_btn.clicked.connect(lambda: self._open_model_list("chat"))
        self.model_box = _model_input_box(
            self.model, self.fetch_models_btn, self)
        self.key = _line_edit(password=True)
        self.key.setPlaceholderText("留空保留已有 Key；输入新值覆盖")
        self._key_clear_pending = False
        self.key_visible_btn = QPushButton(self)
        self.key_visible_btn.setObjectName("aiKeyVisibility")
        self.key_visible_btn.setCheckable(True)
        self.key_visible_btn.setFixedSize(32, 32)
        self.key_visible_btn.setIcon(self._eye_icon(False))
        self.key_visible_btn.setIconSize(QSize(16, 16))
        self.key_visible_btn.setToolTip("显示 API Key")
        self.key_visible_btn.setAccessibleName("显示或隐藏 API Key")
        self.key_visible_btn.toggled.connect(self._toggle_key_visibility)
        self.clear_key_btn = QPushButton("清除", self)
        self.clear_key_btn.setObjectName("aiClearApiKey")
        self.clear_key_btn.setAccessibleName("清除 API Key")
        self.clear_key_btn.setToolTip("清除已保存的 API Key（保存后生效）")
        self.clear_key_btn.clicked.connect(self._on_clear_key)
        self.key_box = _key_input_box(
            self.key, self.clear_key_btn, self, self.key_visible_btn)
        self.prompt = QPlainTextEdit(self.settings.default_system_prompt)
        self.prompt.setMinimumSize(240, 80)
        self._prompt_dirty = False
        self.prompt.textChanged.connect(self._on_prompt_edited)
        self.timeout = BrowserSpinBox()
        self.timeout.setRange(1, 600)
        self.timeout.setSuffix(" 秒")
        self.timeout.setValue(int(provider.timeout))
        self.temperature = BrowserDoubleSpinBox()
        self.temperature.setRange(0.0, 2.0)
        self.temperature.setSingleStep(0.1)
        self.temperature.setValue(provider.temperature)
        self.tokens = BrowserSpinBox()
        self.tokens.setRange(1, 131072)
        self.tokens.setValue(provider.max_tokens)
        self.skip_ssl = ToggleSwitch()
        self.skip_ssl.setChecked(not provider.verify_ssl)
        # 深度思考（按 provider 保存）
        self.thinking_mode = ModernSelect(self, width=230)
        self.thinking_mode.addItem("跟随模型默认", "auto")
        self.thinking_mode.addItem("开启深度思考", "enabled")
        self.thinking_mode.addItem("关闭深度思考", "disabled")
        self.thinking_mode.setCurrentData(provider.thinking)
        self.reasoning_effort = ModernSelect(self, width=230)
        self.reasoning_effort.addItem("低（更快）", "low")
        self.reasoning_effort.addItem("高（默认）", "high")
        self.reasoning_effort.addItem("最大（最慢、最深入）", "max")
        self.reasoning_effort.setCurrentData(provider.reasoning_effort)
        # 联网搜索（全局，所有 provider 共用）
        self._web_keyed_engines = WEB_SEARCH_KEYED_ENGINES
        web = self.settings.web_search
        self.web_search_enabled = ToggleSwitch()
        self.web_search_enabled.setChecked(bool(web.enabled))
        self.web_search_engine = ModernSelect(self, width=230)
        for engine_id, engine_label in ENGINE_LABELS.items():
            self.web_search_engine.addItem(engine_label, engine_id)
        self.web_search_engine.setCurrentData(web.engine)
        self.web_search_key = _line_edit(password=True)
        self.web_search_key.setPlaceholderText("已保存则留空；输入新值将覆盖")
        self.web_search_results = BrowserSpinBox()
        self.web_search_results.setRange(1, 10)
        self.web_search_results.setSuffix(" 条")
        self.web_search_results.setValue(int(web.max_results))
        self.web_search_fetch = ToggleSwitch()
        self.web_search_fetch.setChecked(bool(web.fetch_pages))
        # 助手回复朗读（全局，默认关）：复用语音报时那条音频通道，只念对话不念歌词。
        self.chat_reply_voice = ToggleSwitch()
        self.chat_reply_voice.setChecked(bool(config.get("chat_reply_voice_enabled", False)))
        # 对话全局记忆（档 A 手动钉，全局，默认开）：注入总开关 + 记忆管理入口。
        self.chat_memory_enabled = ToggleSwitch()
        self.chat_memory_enabled.setChecked(bool(config.get("chat_memory_enabled", True)))
        # 档 B 自动提炼（默认开：被动形成；文案如实写明会多用模型调用）。
        self.chat_memory_auto_extract = ToggleSwitch()
        self.chat_memory_auto_extract.setChecked(bool(config.get("chat_memory_auto_extract", True)))
        self.chat_memory_extract_interval = QSpinBox()
        self.chat_memory_extract_interval.setRange(1, 20)
        self.chat_memory_extract_interval.setValue(int(config.get("chat_memory_extract_interval", 5) or 5))
        self.memory_semantic_enabled = ToggleSwitch()
        self.memory_semantic_enabled.setChecked(bool(config.get("memory_semantic_enabled", True)))
        self.chat_memory_external_write = ToggleSwitch()
        self.chat_memory_external_write.setChecked(bool(config.get("chat_memory_external_write", True)))
        self.voice_chat_memory_enabled = ToggleSwitch()
        self.voice_chat_memory_enabled.setChecked(bool(config.get("voice_chat_memory_enabled", True)))
        self.chat_memory_manage_btn = QPushButton("查看与管理…", self)
        self.chat_memory_manage_btn.setProperty("variant", "ghost")
        self.chat_memory_manage_btn.clicked.connect(self._open_memory_manager)
        self.system_notify_check = ToggleSwitch()
        # 系统通知键：构造期快照无条件回写会把打开期间外部（老聊天设置即存入口
        # settings_dialog.py:437）对该键的改动静默回滚，所以只在用户实际拨动过
        # （脏标记）时才写；toggled 连接晚于这里的 setChecked，构造期不会误标。
        self._system_notify_dirty = False
        self.system_notify_check.setChecked(bool(config.get("system_notifications_enabled", True)))
        self.chat_ui_style = ModernSelect(self, width=190)
        # 展示名与顺序（modern 在前 classic 在后）都取自 themes 的单一来源
        for style_id, style_label in CHAT_UI_STYLE_LABELS.items():
            self.chat_ui_style.addItem(style_label, style_id)
        self.chat_ui_style.setCurrentData(str(config.get("chat_ui_style", "modern")))
        self.vision_same = ToggleSwitch()
        self.vision_same.setChecked(bool(provider.vision_same_as_chat))
        self.vision_model = _line_edit(provider.vision_model)
        self.vision_fetch_models_btn = QPushButton("获取模型列表", self)
        self.vision_fetch_models_btn.setObjectName("aiFetchVisionModels")
        self.vision_fetch_models_btn.setAccessibleName("获取视觉模型列表")
        self.vision_fetch_models_btn.clicked.connect(lambda: self._open_model_list("vision"))
        self.vision_model_box = _model_input_box(
            self.vision_model, self.vision_fetch_models_btn, self)
        self.vision_url = _line_edit(provider.vision_base_url)
        self.vision_key = _line_edit(password=True)
        self.vision_key.setPlaceholderText("留空保留已有视觉 Key；输入新值覆盖")
        self._vision_key_clear_pending = False
        self.clear_vision_key_btn = QPushButton("清除", self)
        self.clear_vision_key_btn.setObjectName("aiClearVisionKey")
        self.clear_vision_key_btn.setAccessibleName("清除视觉 API Key")
        self.clear_vision_key_btn.setToolTip("清除已保存的视觉 API Key（保存后生效）")
        self.clear_vision_key_btn.clicked.connect(self._on_clear_vision_key)
        self.vision_key_box = _key_input_box(
            self.vision_key, self.clear_vision_key_btn, self)
        # 场景（每宠键，聊天与语音对话共用的唯一场景入口）：人设决定「它是谁」，
        # 场景卡决定「在哪演」，两组互独立。真值走 config.get/set 的每宠路由，
        # 不塞进 chat 全局段。
        self.roleplay_enabled = ToggleSwitch()
        self.roleplay_enabled.setChecked(bool(config.get("roleplay_enabled", False)))
        self._roleplay_scene = str(config.get("roleplay_scene") or "")
        self._roleplay_cast = str(config.get("roleplay_cast") or "")
        self.roleplay_scene_btn = QPushButton("场景卡…", self)
        self.roleplay_scene_btn.clicked.connect(self._edit_roleplay_scene)

        self._background_themes = list(theme_names())
        self._background_values = {
            "classic": str(config.get("chat_background", "") or ""),
            "modern": str(config.get("modern_chat_background", "") or ""),
        }
        self._background_display = {
            "classic": {
                "opacity": int(config.get("chat_background_opacity", 100) or 100),
                "fill": str(config.get("chat_background_fill", "cover") or "cover"),
            },
            "modern": {
                "opacity": int(config.get("modern_chat_background_opacity", 100) or 100),
                "fill": str(config.get("modern_chat_background_fill", "cover") or "cover"),
            },
        }
        self._background_style = str(self.chat_ui_style.currentData() or "modern")
        self.background_select = ModernSelect(self, width=180)
        self.background_picker = ResourcePathPicker(
            "",
            parent=self,
        )
        self.background_opacity = BrowserSpinBox(self)
        self.background_opacity.setRange(10, 100)
        self.background_opacity.setSuffix(" %")
        self.message_card_opacity = BrowserSpinBox(self)
        self.message_card_opacity.setRange(10, 100)
        self.message_card_opacity.setSuffix(" %")
        self.message_card_opacity.setValue(
            int(config.get("modern_chat_card_opacity", 84) or 84)
        )
        self.background_fill = ModernSelect(self, width=160)
        self.background_fill.addItem("填充裁剪", "cover")
        self.background_fill.addItem("完整适应", "contain")
        self.background_fill.addItem("拉伸铺满", "stretch")
        # 裁切取景：编辑器结果按背景值记成编辑集（值为 None = 重置删除），save()
        # 时读磁盘最新配置后只合并编辑过的背景——整字典快照回写会把主设置窗打开
        # 期间外部（老聊天设置即存入口）对其他背景的裁切改动静默回滚。本页风格键
        # 的落盘粒度只到"按风格脏标记"（见下），裁切这一路才是按背景值合并。
        self._bg_crop_edits: dict[str, list | None] = {}
        # 背景风格键（两种对话风格各自的图片/不透明度/填充）同理：构造期快照无条件
        # 回写会把打开期间外部对另一风格的即存改动静默回滚，所以按风格脏标记只回写
        # 本窗口实际编辑过的风格；组内三键仍是整组回写，不承诺按键粒度。
        # _loading_background 挡住程序化赋值的误标。
        self._bg_edited_styles: set[str] = set()
        self._loading_background = False
        self.background_crop_btn = QPushButton("裁切取景…", self)
        self.background_crop_btn.clicked.connect(self._crop_background)
        self._populate_background_options(self._background_style)
        self.chat_ui_style.currentIndexChanged.connect(self._on_chat_ui_style_changed)
        self.background_select.currentIndexChanged.connect(self._on_background_edited)
        self.background_picker.edit.textChanged.connect(self._on_background_edited)
        # 路径变化要重新评估裁切按钮可用性：禁用后修好路径必须恢复可点
        self.background_picker.edit.textChanged.connect(self._update_background_visibility)
        self.background_opacity.valueChanged.connect(self._on_background_edited)
        self.background_fill.currentIndexChanged.connect(self._on_background_edited)
        # 填充方式改动要重估裁切行可见性：contain/stretch 下取景框不生效（themes.py 的 fill 语义）
        self.background_fill.currentIndexChanged.connect(self._update_background_visibility)
        self.test_button = QPushButton("测试连接")
        self.test_button.clicked.connect(self._run_test)
        self.test_result = QLabel("未测试")
        self.test_result.setObjectName("aiTestResult")
        self.test_result.setProperty("tone", "")
        self.test_result.setWordWrap(True)
        self.test_result.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.test_result.setAccessibleName("连接测试结果")
        self.test_result.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        self.test_box = QWidget(self)
        test_layout = QHBoxLayout(self.test_box)
        test_layout.setContentsMargins(0, 0, 0, 0)
        test_layout.setSpacing(8)
        test_layout.addWidget(self.test_button)
        test_layout.addWidget(self.test_result, 1)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(18)
        provider_row = ResponsiveActionRow(
            self.provider_combo,
            [self.add_provider_btn, self.delete_provider_btn],
        )
        # 对话模型：向导式表单（与首次向导服务商页同一套字段顺序与样式）。
        root.addWidget(SettingsSection("对话模型", [
            SettingRow(
                "provider_list", "服务商", "选择要编辑的服务商；保存后生效。",
                provider_row, self, form=True,
            ),
            SettingRow(
                "provider_name", "服务商名称", "用于区分不同的模型服务。",
                self.name, self, form=True,
            ),
            SettingRow(
                "api_url", "API 地址", "兼容 OpenAI 协议的接口地址。",
                self.url, self, form=True,
            ),
            SettingRow(
                "model", "模型", "模型标识；可手填或点「获取模型列表」选择。",
                self.model_box, self, form=True,
            ),
            SettingRow(
                "api_key", "API Key",
                "只存系统钥匙串；留空保留，点「清除」可删除。",
                self.key_box, self, form=True,
            ),
            SettingRow(
                "connection_test", "连接测试", "验证地址、模型与 Key 是否可用。",
                self.test_box, self, form=True,
            ),
        ], self))
        root.addWidget(SettingsSection("人设", [
            SettingRow(
                "system_prompt", "人设提示词", "定义它对话时的身份、语气和行为。",
                self.prompt, stacked=True,
            ),
        ], self))
        root.addWidget(SettingsSection("场景", [
            SettingRow(
                "roleplay_enabled", "场景扮演",
                "开启后 AI 会演这个场景：动作 + 台词，并且自己带出环境细节、在场其他人的动静和"
                "场景推进，不再只是你一句我一句。场景卡约定在哪演、现场有谁；人设决定它是谁，"
                "两组互不影响。聊天和语音对话共用这张场景卡（语音仍按语音规则回应）。",
                self.roleplay_enabled,
            ),
            SettingRow(
                "roleplay_scene", "场景卡",
                "留空则只开启扮演格式，不约束设定；聊天和语音对话共用这一张卡。",
                self.roleplay_scene_btn,
            ),
        ], self))
        thinking_web_rows = [
            SettingRow(
                "thinking_mode", "深度思考",
                "开启后模型先推理再回答；「跟随模型默认」不额外传参。",
                self.thinking_mode,
            ),
            SettingRow("reasoning_effort", "思考强度", "深度思考开启时生效；越高越慢。", self.reasoning_effort),
            SettingRow(
                "web_search_enabled", "联网搜索",
                "需要查资料时自动搜索并阅读网页。",
                self.web_search_enabled,
            ),
            SettingRow(
                "web_search_engine", "搜索引擎",
                "国内直连用百度；要稳定可选博查或 Tavily（需 Key）。",
                self.web_search_engine,
            ),
            SettingRow("web_search_key", "搜索 API Key", "博查 / Tavily 的 API Key，优先存系统钥匙串。", self.web_search_key),
            SettingRow("web_search_max_results", "结果条数", "每次搜索交给模型的结果条数。", self.web_search_results),
            SettingRow("web_search_fetch_pages", "阅读网页正文", "打开网页读正文，更准但更慢。", self.web_search_fetch),
        ]
        root.addWidget(SettingsSection("深度思考与联网", thinking_web_rows, self))
        self._reasoning_effort_row = thinking_web_rows[1]
        self._web_detail_rows = thinking_web_rows[3:]
        self._web_key_row = thinking_web_rows[4]
        self.thinking_mode.currentIndexChanged.connect(self._update_thinking_web_visibility)
        self.web_search_enabled.toggled.connect(self._update_thinking_web_visibility)
        self.web_search_engine.currentIndexChanged.connect(self._update_thinking_web_visibility)
        self.web_search_enabled.toggled.connect(lambda *_: self._mark_web_dirty("enabled"))
        self.web_search_engine.currentIndexChanged.connect(lambda *_: self._mark_web_dirty("engine"))
        self.web_search_results.valueChanged.connect(lambda *_: self._mark_web_dirty("max_results"))
        self.web_search_fetch.toggled.connect(lambda *_: self._mark_web_dirty("fetch_pages"))
        self.web_search_key.textChanged.connect(lambda *_: self._mark_web_dirty("key"))
        self._update_thinking_web_visibility()
        root.addWidget(SettingsSection("系统通知", [
            SettingRow(
                "system_notifications_enabled", "系统通知",
                "对话完成 / 生成失败 / 需要授权时，即使切走窗口也会在桌面右下角提醒。",
                self.system_notify_check,
            ),
        ], self))
        root.addWidget(SettingsSection("助手回复朗读", [
            SettingRow(
                "chat_reply_voice_enabled", "念出回复",
                "AI 回复到达后按句念出来（含识图提问的回答）。与语音报时共用同一条"
                "音频通道，因此不会叠音；只念对话内容，不念歌词与代码。默认关闭。",
                self.chat_reply_voice,
            ),
        ], self))
        root.addWidget(SettingsSection("记忆", [
            SettingRow(
                "chat_memory_enabled", "记住用户的事",
                "开启后，每次对话都会带上你的记忆：偏好恒注，事实/教训/话题按需命中。"
                "对话里可说「记住：……」（事实）、「记住偏好：……」「记住教训：……」"
                "「记住话题：……」，或点消息气泡上的图钉添加；关闭只是不再带入，"
                "已存的记忆保留。默认开启。",
                self.chat_memory_enabled,
            ),
            SettingRow(
                "chat_memory_auto_extract", "自动整理记忆",
                "回复后自动整理记忆（会多用一点模型调用）：每轮对话后在后台静默提炼"
                "值得长期记住的事，不打断对话、失败不打扰；关闭后自动整理和语音自动写入停止，"
                "只保留手动钉与明确「记住：……」的记忆。默认开启。",
                self.chat_memory_auto_extract,
            ),
            SettingRow(
                "chat_memory_extract_interval", "提炼频率",
                "每几轮回复整理一次记忆：1 = 每轮都整理，5 = 每 5 轮整理一次（默认，"
                "模型调用更少）；几轮里的内容会合在一起提炼，不影响记忆效果。",
                self.chat_memory_extract_interval,
            ),
            SettingRow(
                "memory_semantic_enabled", "语义召回",
                "开启后，除了关键词，还会按意思相近来找相关记忆（换个说法也能想起来）；"
                "本机缺少语义模型时自动退回关键词匹配，不影响使用。默认开启。",
                self.memory_semantic_enabled,
            ),
            SettingRow(
                "chat_memory_external_write", "外部内容写入记忆",
                "开启后，弹幕、文件解读等外部内容也会写入记忆，作为不可信的外部资料"
                "单独存放，不会覆盖你的记忆或改变人设；关闭后这些内容不再写入。默认开启。",
                self.chat_memory_external_write,
            ),
            SettingRow(
                "voice_chat_memory_enabled", "语音对话记忆",
                "开启后，语音对话里你说出口的有意义陈述会作为自动推断记住，并在后续对话中"
                "按需带入；「记住：……」「记住偏好：……」等明确指令始终按手动记忆写入。"
                "问句、命令、寒暄和未播出的投机文本不写入，自动推断无法写入用户偏好层。"
                "受上方总开关约束。默认开启。",
                self.voice_chat_memory_enabled,
            ),
            SettingRow(
                "chat_memory_manage", "记忆管理",
                "按角色保存在本地（最多 100 条 / 4000 字，手动记忆不会被自动淘汰），按四层分组；"
                "可新增、搜索、导出或导入文件、查看归档并恢复，单条改层、删除或一键清空全部四层。",
                self.chat_memory_manage_btn,
            ),
        ], self))
        vision_rows = [
            SettingRow("vision_same", "复用聊天模型", "「看看屏幕」自动选兼容视觉模型。", self.vision_same, parent=self),
            SettingRow("vision_model", "视觉模型", "多模态模型标识；留空自动推导。", self.vision_model_box, parent=self),
            SettingRow("vision_url", "视觉 API 地址", "留空复用聊天服务地址。", self.vision_url, parent=self),
            SettingRow(
                "vision_key", "视觉 API Key",
                "留空保留已有 Key；点「清除」保存后删除。",
                self.vision_key_box,
                parent=self,
            ),
        ]
        root.addWidget(SettingsSection("视觉能力", vision_rows, self))
        self._vision_override_rows = vision_rows[1:]
        self.vision_same.toggled.connect(self._update_vision_visibility)
        self._update_vision_visibility(self.vision_same.isChecked())
        # 用户拨动系统通知开关才置脏；连接晚于构造期 setChecked，程序化赋值不置脏。
        self.system_notify_check.toggled.connect(self._on_system_notify_edited)
        self._test_row = self.findChild(SettingRow, "settingRow_connection_test")
        root.addWidget(SettingsSection("生成参数（高级）", [
            SettingRow("timeout", "请求超时", "等待模型服务响应的时间。", self.timeout),
            SettingRow("temperature", "随机程度", "数值越高，回答越随机。", self.temperature),
            SettingRow("max_tokens", "最大输出 Token", "单次回复最大长度；深度思考建议 8192 以上。", self.tokens),
            SettingRow("skip_ssl", "跳过 SSL 证书验证", "仅用于本地网关或自签名证书。", self.skip_ssl),
        ], self, advanced=True))
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        self.add_provider_btn.setToolTip("新建服务商（可选模板或复制当前服务）")
        self.add_provider_btn.clicked.connect(self._on_add_provider_clicked)
        self.delete_provider_btn.clicked.connect(self._delete_provider)
        self.name.textChanged.connect(lambda *_: self._mark_provider_dirty("name"))
        self.name.textChanged.connect(lambda *_: self._update_provider_combo_label())
        self.url.textChanged.connect(lambda *_: self._mark_provider_dirty("base_url"))
        self.url.textChanged.connect(lambda *_: self._update_model_fetch_buttons())
        self.model.textChanged.connect(lambda *_: self._mark_provider_dirty("model"))
        self.model.textChanged.connect(lambda *_: self._update_provider_combo_label())
        self.key.textChanged.connect(self._on_key_text_changed)
        self.key.textChanged.connect(lambda *_: self._update_model_fetch_buttons())
        self.timeout.valueChanged.connect(lambda *_: self._mark_provider_dirty("timeout"))
        self.temperature.valueChanged.connect(lambda *_: self._mark_provider_dirty("temperature"))
        self.tokens.valueChanged.connect(lambda *_: self._mark_provider_dirty("max_tokens"))
        self.vision_same.toggled.connect(lambda *_: self._mark_provider_dirty("vision_same_as_chat"))
        self.vision_same.toggled.connect(lambda *_: self._update_model_fetch_buttons())
        self.vision_model.textChanged.connect(lambda *_: self._mark_provider_dirty("vision_model"))
        self.vision_url.textChanged.connect(lambda *_: self._mark_provider_dirty("vision_base_url"))
        self.vision_url.textChanged.connect(lambda *_: self._update_model_fetch_buttons())
        self.vision_key.textChanged.connect(self._on_vision_key_text_changed)
        self.vision_key.textChanged.connect(lambda *_: self._update_model_fetch_buttons())
        self.skip_ssl.toggled.connect(lambda *_: self._mark_provider_dirty("verify_ssl"))
        self.thinking_mode.currentIndexChanged.connect(lambda *_: self._mark_provider_dirty("thinking"))
        self.reasoning_effort.currentIndexChanged.connect(lambda *_: self._mark_provider_dirty("reasoning_effort"))
        self._update_provider_buttons()
        for button in self.findChildren(QPushButton):
            _disable_auto_default(button)
        root.addStretch(1)

    def appearance_rows(self) -> list[SettingRow]:
        """Controls visually owned by the Appearance page, persisted with AI settings.

        行建在 ``_AiSettingsPage`` 上（``parent=self``）：下面那句
        ``_update_background_visibility`` 在返回之前就按当前背景值决定详情行显隐——
        无父控件的 ``setVisible(True)`` 会当场开出一个顶层窗口（用户看到的无标题
        小窗），进卡片之前无人回收。
        """
        rows = [
            SettingRow(
                "chat_ui_style", "对话窗口",
                "肥鱼版 DeepSeek 提供宽屏现代体验；肥鱼牌小手机保留紧凑经典体验。",
                self.chat_ui_style,
                parent=self,
            ),
            SettingRow(
                "chat_background", "对话背景",
                "肥鱼版 DeepSeek 与肥鱼牌小手机均支持纯色、内置主题或自定义图片。",
                self.background_select,
                parent=self,
            ),
            SettingRow("chat_background_file", "自定义背景图片", "支持常见图片格式，使用绝对路径。", self.background_picker, parent=self),
            SettingRow("chat_background_opacity", "图片不透明度", "调节背景图可见强度；消息卡片会独立保证正文可读。", self.background_opacity, parent=self),
            SettingRow("chat_background_fill", "填充方式", "选择裁剪铺满、完整显示或拉伸铺满窗口；仅「填充裁剪」支持自定义取景。", self.background_fill, parent=self),
            SettingRow("chat_bg_crops", "裁切取景", "拖拽移动 + 滚轮缩放选区，决定背景取哪一块；不裁则按主题默认主体取景。", self.background_crop_btn, parent=self),
            SettingRow(
                "modern_chat_card_opacity", "消息卡片不透明度",
                "调节肥鱼版 DeepSeek 消息卡片透出背景的程度。",
                self.message_card_opacity,
                parent=self,
            ),
        ]
        self._background_file_row = rows[-5]
        self._background_detail_rows = rows[-4:-1]
        self._background_crop_row = self._background_detail_rows[-1]
        self._message_card_opacity_row = rows[-1]
        self.background_select.currentIndexChanged.connect(self._update_background_visibility)
        self._update_background_visibility()
        return rows

    def _current_background_value(self) -> str:
        value = self.background_select.currentData()
        return self.background_picker.text() if value == "custom" else str(value or "")

    def _capture_background_value(self) -> None:
        self._background_values[self._background_style] = self._current_background_value()
        self._background_display[self._background_style] = {
            "opacity": self.background_opacity.value(),
            "fill": str(self.background_fill.currentData() or "cover"),
        }

    def _populate_background_options(self, style: str) -> None:
        self._loading_background = True  # 程序化赋值不得误标脏
        try:
            self.background_select.clear()
            self.background_select.addItem("纯色背景", "")
            # 内置主题两种对话窗口风格都可用（肥鱼版 DeepSeek 与肥鱼牌小手机一致）
            for key, label in self._background_themes:
                self.background_select.addItem(label, f"builtin:{key}")
            self.background_select.addItem("自定义图片", "custom")
            value = str(self._background_values.get(style, "") or "")
            if value.startswith("builtin:") and self.background_select.findData(value) >= 0:
                self.background_select.setCurrentData(value)
                self.background_picker.setText("")
            elif value:
                self.background_select.setCurrentData("custom")
                self.background_picker.setText(value)
            else:
                self.background_select.setCurrentData("")
                self.background_picker.setText("")
            display = self._background_display.get(style, {})
            self.background_opacity.setValue(int(display.get("opacity", 100)))
            self.background_fill.setCurrentData(str(display.get("fill", "cover")))
        finally:
            self._loading_background = False
        self._update_background_visibility()

    def _on_background_edited(self, *_args) -> None:
        """用户在当前风格上动了背景控件 → 该风格落盘脏标记（程序化赋值除外）。"""
        if not self._loading_background:
            self._bg_edited_styles.add(self._background_style)

    def _on_system_notify_edited(self, _checked: bool = False) -> None:
        """用户拨动系统通知开关 → 该键落盘脏标记（未拨动则保留外部即存值）。"""
        self._system_notify_dirty = True

    def _on_chat_ui_style_changed(self, _index: int = -1) -> None:
        self._capture_background_value()
        self._background_style = str(self.chat_ui_style.currentData() or "modern")
        self._populate_background_options(self._background_style)

    def _update_thinking_web_visibility(self, *_args) -> None:
        self._reasoning_effort_row.setVisible(self.thinking_mode.currentData() == "enabled")
        web_on = self.web_search_enabled.isChecked()
        for row in self._web_detail_rows:
            row.setVisible(web_on)
        self._web_key_row.setVisible(web_on and self.web_search_engine.currentData() in self._web_keyed_engines)
        card = self._reasoning_effort_row.parentWidget()
        if isinstance(card, SettingsCard):
            card.refresh_separators()

    def _update_vision_visibility(self, reuse_chat_model: bool) -> None:
        for row in self._vision_override_rows:
            row.setVisible(not reuse_chat_model)
        card = self._vision_override_rows[0].parentWidget() if self._vision_override_rows else None
        if isinstance(card, SettingsCard):
            card.refresh_separators()

    def _background_style_label(self) -> str:
        """当前对话窗口风格的展示名（裁切行标签、编辑器标题共用）。"""
        return CHAT_UI_STYLE_LABELS.get(self._background_style, self._background_style)

    def _background_fill_mode(self) -> str:
        return str(self.background_fill.currentData() or "cover")

    def _update_background_visibility(self, _index: int = -1) -> None:
        crop_row = getattr(self, "_background_crop_row", None)
        row = getattr(self, "_background_file_row", None)
        if row is not None:
            row.setVisible(self.background_select.currentData() == "custom")
            has_image = bool(self.background_select.currentData())
            for detail_row in getattr(self, "_background_detail_rows", []):
                detail_row.setVisible(has_image)
            # contain/stretch 下取景框被渲染路径整体忽略（见 themes.py 的 fill 语义），
            # 裁切入口一并隐藏，免得用户存下一个不生效的框。
            if crop_row is not None:
                crop_row.setVisible(has_image and self._background_fill_mode() == "cover")
            card = row.parentWidget()
            if isinstance(card, SettingsCard):
                card.refresh_separators()
        card_opacity_row = getattr(self, "_message_card_opacity_row", None)
        if card_opacity_row is not None:
            card_opacity_row.setVisible(self._background_style == "modern")
        if crop_row is not None:
            title = f"裁切取景（{self._background_style_label()}）"
            if crop_row.label.text() != title:
                crop_row.label.setText(title)
                crop_row.control.setAccessibleName(title)
        if getattr(self, "background_crop_btn", None) is not None:
            self.background_crop_btn.setText("裁切取景…")
            self.background_crop_btn.setEnabled(True)

    def _crop_background(self) -> None:
        """打开裁切取景编辑器：结果记入 _bg_crop_edits，save() 时按背景值合并落盘。"""
        from .crop_dialog import CropDialog
        from .themes import get_theme
        from .widgets import resolve_bg_pixmap

        self.config.reload()  # 打开期间外部可能即存改动：初始框必须读磁盘最新
        value = self._current_background_value()
        pix = resolve_bg_pixmap(value) if value else None
        if pix is None or pix.isNull() or pix.width() <= 0 or pix.height() <= 0:
            self.background_crop_btn.setText("无可裁背景")
            self.background_crop_btn.setEnabled(False)
            return
        _unset = object()
        initial = self._bg_crop_edits.get(value, _unset)
        if initial is _unset:  # 会话编辑集里没有才读配置（上面已 reload 到磁盘最新）
            raw_crops = self.config.get('chat_bg_crops', {})
            crops = raw_crops if isinstance(raw_crops, dict) else {}
            initial = crops.get(value)
        if initial is None and value.startswith("builtin:"):
            theme = get_theme(value[8:])
            initial = tuple(theme["focus"]) if theme else None
        aspect = CHAT_UI_VIEW_ASPECT.get(self._background_style, CHAT_UI_VIEW_ASPECT["classic"])
        dlg = CropDialog(pix, initial, self, self._background_style_label(), aspect)
        accepted = dlg.exec()
        reset, box = dlg.result_box() if accepted else (False, None)
        dlg.deleteLater()  # 延迟析构：对话框持有整张背景 QPixmap，不随使用次数累积
        if accepted:
            self._bg_crop_edits[value] = None if reset else [round(float(v), 4) for v in box]

    # ------------------------------------------------------------ API 列表管理
    @staticmethod
    def _provider_label(p) -> str:
        name = str(p.name or p.provider_id)
        model = str(p.model or '').strip()
        return f"{name} · {model}" if model else name

    @staticmethod
    def _eye_icon(visible: bool):
        color = ui_palette(ui_system_dark())["text_2"]
        return make_icon("eye_off" if visible else "eye", color, 16)

    def _toggle_key_visibility(self, checked: bool = False) -> None:
        visible = bool(checked)
        self.key.setEchoMode(
            QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password)
        self.key_visible_btn.setIcon(self._eye_icon(visible))
        self.key_visible_btn.setToolTip("隐藏 API Key" if visible else "显示 API Key")

    def _update_provider_combo_label(self) -> None:
        if self._loading_provider:
            return
        pid = self.provider_combo.currentData()
        if not pid or pid not in self.settings.providers:
            return
        index = self.provider_combo.findData(pid)
        if index < 0:
            return
        name = self.name.text().strip() or str(pid)
        model = self.model.text().strip()
        label = f"{name} · {model}" if model else name
        if self.provider_combo.itemText(index) != label:
            self.provider_combo.setItemText(index, label)

    def _on_add_provider_clicked(self) -> None:
        menu = SettingsPopupMenu(self)
        configure_settings_action_popup(menu)
        for template in PROVIDER_TEMPLATES:
            title = TEMPLATE_CARD_TITLES.get(template["id"], template["label"])
            action = menu.addAction(f"{title} 模板")
            action.triggered.connect(
                lambda _checked=False, tid=template["id"]: self._add_provider(tid))
        menu.addSeparator()
        copy_action = menu.addAction("复制当前服务")
        copy_action.triggered.connect(lambda _checked=False: self._add_provider())
        menu.popup(self.add_provider_btn.mapToGlobal(
            self.add_provider_btn.rect().bottomLeft()))

    def _mark_provider_dirty(self, field: str) -> None:
        if self._loading_provider:
            return
        self._provider_dirty_fields.add(field)
        if field in _PROVIDER_TEST_SENSITIVE_FIELDS:
            self._reset_test_result()

    def _mark_web_dirty(self, field: str) -> None:
        self._web_dirty_fields.add(field)

    def _on_key_text_changed(self, text: str) -> None:
        if self._loading_provider:
            return
        if text and self._key_clear_pending:
            self._key_clear_pending = False
            self._refresh_key_clear_ui()
        self._mark_provider_dirty("key")

    def _on_vision_key_text_changed(self, text: str) -> None:
        if self._loading_provider:
            return
        if text and self._vision_key_clear_pending:
            self._vision_key_clear_pending = False
            self._refresh_key_clear_ui()
        self._mark_provider_dirty("vision_key")

    def _on_clear_key(self) -> None:
        self._key_clear_pending = True
        self.key.clear()
        self._mark_provider_dirty("key")
        self._refresh_key_clear_ui()
        self._update_model_fetch_buttons()

    def _on_clear_vision_key(self) -> None:
        self._vision_key_clear_pending = True
        self.vision_key.clear()
        self._mark_provider_dirty("vision_key")
        self._refresh_key_clear_ui()
        self._update_model_fetch_buttons()

    def _refresh_key_clear_ui(self) -> None:
        self.key.setPlaceholderText(
            "保存后将清除已保存的 Key；输入新值可覆盖" if self._key_clear_pending
            else "留空保留已有 Key；输入新值覆盖")
        self.vision_key.setPlaceholderText(
            "保存后将清除已保存的视觉 Key；输入新值可覆盖"
            if self._vision_key_clear_pending
            else "留空保留已有视觉 Key；输入新值覆盖")
        self.clear_key_btn.setToolTip(
            "已标记清除：保存后删除已保存的 API Key" if self._key_clear_pending
            else "清除已保存的 API Key（保存后生效）")
        self.clear_vision_key_btn.setToolTip(
            "已标记清除：保存后删除已保存的视觉 API Key"
            if self._vision_key_clear_pending
            else "清除已保存的视觉 API Key（保存后生效）")

    def _capture_current_draft(self) -> None:
        """把当前表单里真正改过的字段保存到草稿，未编辑字段不落草稿（脏写原则）。"""
        pid = self.settings.active_provider
        if not pid or pid not in self.settings.providers:
            return
        dirty = self._provider_dirty_fields
        if not dirty:
            return
        draft = dict(self._provider_drafts.get(pid, {}))
        if "name" in dirty:
            draft["name"] = self.name.text().strip()
        if "base_url" in dirty:
            draft["base_url"] = self.url.text().strip()
        if "model" in dirty:
            draft["model"] = self.model.text().strip()
        # 输入框为空表示“不修改/不覆盖”，保留草稿里已录入但尚未保存的 Key；
        # 否则 _load_provider_ui() 清空输入框后会把草稿 Key 覆盖成空。
        key_text = self.key.text()
        if self._key_clear_pending and not key_text:
            draft["key"] = ""
            draft["key_clear"] = True
        elif key_text:
            draft["key"] = key_text
            draft["key_clear"] = False
        if "timeout" in dirty:
            draft["timeout"] = float(self.timeout.value())
        if "temperature" in dirty:
            draft["temperature"] = float(self.temperature.value())
        if "max_tokens" in dirty:
            draft["max_tokens"] = int(self.tokens.value())
        if "vision_model" in dirty:
            draft["vision_model"] = self.vision_model.text().strip()
        if "vision_same_as_chat" in dirty:
            draft["vision_same_as_chat"] = self.vision_same.isChecked()
        if "vision_base_url" in dirty:
            draft["vision_base_url"] = self.vision_url.text().strip()
        vkey_text = self.vision_key.text()
        if self._vision_key_clear_pending and not vkey_text:
            draft["vision_key"] = ""
            draft["vision_key_clear"] = True
        elif vkey_text:
            draft["vision_key"] = vkey_text
            draft["vision_key_clear"] = False
        if "verify_ssl" in dirty:
            draft["verify_ssl"] = not self.skip_ssl.isChecked()
        if "thinking" in dirty:
            draft["thinking"] = str(self.thinking_mode.currentData() or "auto")
        if "reasoning_effort" in dirty:
            draft["reasoning_effort"] = str(self.reasoning_effort.currentData() or "high")
        self._provider_drafts[pid] = draft
        dirty.clear()

    def _load_provider_ui(self, provider_id: str) -> None:
        p = self.settings.providers.get(provider_id)
        if p is None:
            return
        draft = self._provider_drafts.get(provider_id, {})
        prev_loading = self._loading_provider
        self._loading_provider = True
        try:
            self.settings.active_provider = provider_id
            self.name.setText(draft.get("name") if draft.get("name") is not None else p.name)
            self.url.setText(draft.get("base_url") if draft.get("base_url") is not None else p.base_url)
            self.model.setText(draft.get("model") if draft.get("model") is not None else p.model)
            self._key_clear_pending = bool(draft.get("key_clear"))
            self._vision_key_clear_pending = bool(draft.get("vision_key_clear"))
            self.key.clear()
            self.timeout.setValue(int(draft.get("timeout", p.timeout)))
            self.temperature.setValue(float(draft.get("temperature", p.temperature)))
            self.tokens.setValue(int(draft.get("max_tokens", p.max_tokens)))
            self.vision_model.setText(draft.get("vision_model", p.vision_model))
            self.vision_same.setChecked(bool(draft.get("vision_same_as_chat", p.vision_same_as_chat)))
            self.vision_url.setText(draft.get("vision_base_url", p.vision_base_url))
            self.vision_key.clear()
            self.skip_ssl.setChecked(not bool(draft.get("verify_ssl", p.verify_ssl)))
            self.thinking_mode.setCurrentData(draft.get("thinking", p.thinking))
            self.reasoning_effort.setCurrentData(draft.get("reasoning_effort", p.reasoning_effort))
        finally:
            self._loading_provider = prev_loading
            self._provider_dirty_fields.clear()
        self._refresh_key_clear_ui()
        self._update_thinking_web_visibility()
        self._reset_test_result()
        self._update_provider_buttons()

    def _set_test_tone(self, tone: str) -> None:
        tone = str(tone or "")
        if self.test_result.property("tone") == tone:
            return
        self.test_result.setProperty("tone", tone)
        style = self.test_result.style()
        if style is not None:
            style.unpolish(self.test_result)
            style.polish(self.test_result)
        self.test_result.update()

    def _reset_test_result(self) -> None:
        if self._test_thread is not None and self._test_thread.is_alive():
            self.test_result.setText("正在连接模型服务…")
        else:
            self.test_result.setText("未测试")
        self._set_test_tone("")

    def _on_prompt_edited(self) -> None:
        self._prompt_dirty = True

    def _on_provider_changed(self, _index: int = -1) -> None:
        if self._loading_provider:
            return
        self._capture_current_draft()
        pid = self.provider_combo.currentData()
        if pid and pid in self.settings.providers:
            self._load_provider_ui(pid)

    def _new_provider_id(self) -> str:
        # 唯一 ID：删除后重启/重开设置也不复用旧 ID（否则新 Provider 会继承旧钥匙串凭据）。
        used = set(self.settings.providers) | set(self._deleted_provider_ids)
        while True:
            candidate = f"api-{uuid.uuid4().hex[:8]}"
            if candidate not in used:
                return candidate

    def _add_provider(self, template_id: str | None = None) -> None:
        self._capture_current_draft()
        base = self.settings.active_config
        new_id = self._new_provider_id()
        template = template_by_id(template_id) if template_id else None
        # 模板/副本一律从干净的 ProviderConfig 默认值构造：模板新建不继承当前
        # 服务商的生成参数（thinking / temperature / verify_ssl 等），避免把
        # DeepSeek 的思考参数带进 OpenAI 兼容模板导致 400；复制当前服务才继承。
        if template is not None:
            name = str(template.get("name") or "自定义服务")
            base_url = str(template.get("base_url") or "")
            model = str(template.get("model") or "")
            chat_path = str(template.get("chat_path") or "/v1/chat/completions")
            new = self._provider_config_type(
                new_id,
                name=name,
                base_url=base_url,
                chat_path=chat_path,
                model=model,
                api_key_ref=f"provider/{new_id}",
                vision_api_key_ref=f"provider/{new_id}/vision",
            )
            vision_model = str(template.get("vision_model") or "")
            if vision_model:
                new.vision_model = vision_model
        else:
            name = f"{base.name} 副本"
            new = self._provider_config_type(
                new_id,
                name=name,
                base_url=base.base_url,
                chat_path=base.chat_path,
                model=base.model,
                api_key_ref=f"provider/{new_id}",
                timeout=base.timeout,
                temperature=base.temperature,
                max_tokens=base.max_tokens,
                vision_model=base.vision_model,
                vision_same_as_chat=base.vision_same_as_chat,
                vision_base_url=base.vision_base_url,
                vision_api_key_ref=f"provider/{new_id}/vision",
                verify_ssl=base.verify_ssl,
                thinking=base.thinking,
                reasoning_effort=base.reasoning_effort,
            )
        # 副本与源 Provider 共用同一套 API 凭据：复制到新 Provider 自己的钥匙串
        # 条目（草稿随保存落盘），否则复制出空 Key 的副本并切为 active 后，聊天窗 /
        # 快速对话/识屏全部 401，只有回退遗留 Key 的语音对话还能用。
        base_key = ""
        if template is None:
            base_key = str(base.api_key or "").strip()
            if not base_key:
                ref = str(base.api_key_ref or "").strip()
                if ref:
                    try:
                        base_key = str(self._secret_store_type().get(ref) or "").strip()
                    except Exception:  # noqa: BLE001 - 钥匙串读取失败按无 Key 处理
                        base_key = ""
        self.settings.providers[new_id] = new
        self._added_provider_ids.add(new_id)
        self._provider_drafts[new_id] = {
            "name": new.name,
            "base_url": new.base_url,
            "model": new.model,
            "key": base_key,
            "timeout": new.timeout,
            "temperature": new.temperature,
            "max_tokens": new.max_tokens,
            "vision_model": new.vision_model,
            "vision_same_as_chat": new.vision_same_as_chat,
            "vision_base_url": new.vision_base_url,
            "vision_key": "",
            "vision_key_clear": False,
            "key_clear": False,
            "verify_ssl": new.verify_ssl,
            "thinking": new.thinking,
            "reasoning_effort": new.reasoning_effort,
        }
        self._loading_provider = True
        try:
            self.provider_combo.addItem(self._provider_label(new), new_id)
            self.provider_combo.setCurrentIndex(self.provider_combo.count() - 1)
        finally:
            self._loading_provider = False
        self.settings.active_provider = new_id
        self._load_provider_ui(new_id)
        self._update_provider_buttons()

    def _delete_provider(self) -> None:
        if len(self.settings.providers) <= 1:
            return
        pid = self.provider_combo.currentData()
        if not pid or pid not in self.settings.providers:
            return
        self.settings.providers.pop(pid, None)
        self._provider_drafts.pop(pid, None)
        self._provider_dirty_fields.clear()
        self._deleted_provider_ids.add(pid)
        self._added_provider_ids.discard(pid)
        self._clear_provider_credentials(pid)
        self._loading_provider = True
        try:
            self.provider_combo.clear()
            for p in self.settings.providers.values():
                self.provider_combo.addItem(self._provider_label(p), p.provider_id)
            self.settings.active_provider = next(iter(self.settings.providers))
            self.provider_combo.setCurrentData(self.settings.active_provider)
        finally:
            self._loading_provider = False
        self._load_provider_ui(self.settings.active_provider)
        self._update_provider_buttons()

    def _clear_secret_refs(self, refs) -> None:
        for ref in refs:
            self._secret_presence[str(ref)] = False
        store = self._secret_store_type()
        clear = getattr(store, "clear", None)
        if callable(clear):
            for ref in refs:
                try:
                    clear(ref)
                except Exception:  # noqa: BLE001 - 清理失败不影响保存/删除配置
                    pass
            return
        keyring_mod = getattr(store, "_keyring", None)
        service_name = getattr(store, "service_name", None)
        if keyring_mod is not None and service_name:
            for ref in refs:
                try:
                    keyring_mod.delete_password(service_name, ref)
                except Exception:  # noqa: BLE001 - 凭据不存在/不可用均忽略
                    pass
            return
        setter = getattr(store, "set", None)
        if callable(setter):
            for ref in refs:
                try:
                    setter(ref, "")
                except Exception:  # noqa: BLE001
                    pass

    def _clear_provider_credentials(self, provider_id: str) -> None:
        self._clear_secret_refs((f"provider/{provider_id}", f"provider/{provider_id}/vision"))

    def _update_provider_buttons(self) -> None:
        self.delete_provider_btn.setEnabled(len(self.settings.providers) > 1)
        self._update_model_fetch_buttons()

    def _draft_api_key(self) -> str:
        provider = self.settings.active_config
        draft = self._provider_drafts.get(provider.provider_id, {})
        key_text = self.key.text().strip()
        if self._key_clear_pending and not key_text:
            return ""
        if key_text:
            return key_text
        key = str(draft.get("key") or "").strip()
        if key:
            return key
        key = str(provider.api_key or "").strip()
        if key:
            return key
        ref = str(provider.api_key_ref or "").strip()
        if ref:
            try:
                return str(self._secret_store_type().get(ref) or "").strip()
            except Exception:  # noqa: BLE001 - 钥匙串读取失败按无 Key 处理
                return ""
        return ""

    def _draft_vision_key(self) -> str:
        provider = self.settings.active_config
        draft = self._provider_drafts.get(provider.provider_id, {})
        vkey_text = self.vision_key.text().strip()
        if self._vision_key_clear_pending and not vkey_text:
            return ""
        key = vkey_text or str(draft.get("vision_key") or "").strip()
        if not key:
            key = str(provider.vision_api_key or "").strip()
        if not key:
            ref = str(provider.vision_api_key_ref or "").strip()
            if ref:
                try:
                    key = str(self._secret_store_type().get(ref) or "").strip()
                except Exception:  # noqa: BLE001
                    key = ""
        return key

    def _has_saved_secret(self, ref: str) -> bool:
        if not ref:
            return False
        cached = self._secret_presence.get(ref)
        if cached is not None:
            return cached
        try:
            present = bool(str(self._secret_store_type().get(ref) or "").strip())
        except Exception:  # noqa: BLE001 - 钥匙串读取失败按无 Key 处理
            present = False
        self._secret_presence[ref] = present
        return present

    def _has_chat_key(self) -> bool:
        key_text = self.key.text().strip()
        if self._key_clear_pending and not key_text:
            return False
        if key_text:
            return True
        provider = self.settings.active_config
        draft = self._provider_drafts.get(provider.provider_id, {})
        if str(draft.get("key") or "").strip():
            return True
        if str(provider.api_key or "").strip():
            return True
        return self._has_saved_secret(str(provider.api_key_ref or ""))

    def _has_vision_key(self) -> bool:
        vkey_text = self.vision_key.text().strip()
        if self._vision_key_clear_pending and not vkey_text:
            return False
        if vkey_text:
            return True
        provider = self.settings.active_config
        draft = self._provider_drafts.get(provider.provider_id, {})
        if str(draft.get("vision_key") or "").strip():
            return True
        if str(provider.vision_api_key or "").strip():
            return True
        return self._has_saved_secret(str(provider.vision_api_key_ref or ""))

    def _update_model_fetch_buttons(self) -> None:
        chat_url = self.url.text().strip()
        chat_key = self._has_chat_key()
        chat_ready = bool(chat_url and chat_key)
        self.fetch_models_btn.setEnabled(chat_ready)
        self.fetch_models_btn.setToolTip(
            "用当前填写的 API 地址与 Key 获取可用对话模型（不会保存设置）"
            if chat_ready else
            ("请先填写 API 地址" if not chat_url else "请先填写 API Key")
        )
        if self.vision_same.isChecked():
            vision_url = chat_url
            vision_key = chat_key
        else:
            vision_url = self.vision_url.text().strip() or chat_url
            vision_key = self._has_vision_key()
        vision_ready = bool(vision_url and vision_key)
        self.vision_fetch_models_btn.setEnabled(vision_ready)
        self.vision_fetch_models_btn.setToolTip(
            "用当前填写的视觉 API 地址与 Key 获取支持视觉理解的模型（不会保存设置）"
            if vision_ready else
            ("请先填写视觉 API 地址" if not vision_url else "请先填写视觉 API Key")
        )

    def _apply_draft_to_provider(self, provider_id: str) -> None:
        p = self.settings.providers.get(provider_id)
        draft = self._provider_drafts.get(provider_id)
        if p is None or not draft:
            return
        if draft.get("name"):
            p.name = draft["name"]
        p.base_url = draft.get("base_url") or p.base_url
        p.model = draft.get("model") or p.model
        p.timeout = float(draft.get("timeout", p.timeout))
        p.temperature = float(draft.get("temperature", p.temperature))
        p.max_tokens = int(draft.get("max_tokens", p.max_tokens))
        p.vision_model = draft.get("vision_model", p.vision_model)
        p.vision_same_as_chat = bool(draft.get("vision_same_as_chat", p.vision_same_as_chat))
        p.vision_base_url = draft.get("vision_base_url", p.vision_base_url)
        p.verify_ssl = bool(draft.get("verify_ssl", p.verify_ssl))
        p.thinking = str(draft.get("thinking", p.thinking) or "auto")
        p.reasoning_effort = str(draft.get("reasoning_effort", p.reasoning_effort) or "high")
        key = str(draft.get("key") or "")
        if key:
            p.api_key_ref = p.api_key_ref or f"provider/{provider_id}"
            if self._secret_store_type().set(p.api_key_ref, key):
                self._secret_presence[p.api_key_ref] = True
            else:
                p.api_key = key
                QMessageBox.warning(self, "安全存储不可用", "无法使用系统安全存储，Key 仅本次运行保留，重启需重输。")
        elif draft.get("key_clear"):
            ref = p.api_key_ref or f"provider/{provider_id}"
            self._clear_secret_refs((ref,))
            p.api_key = ""
            p.api_key_ref = ref
            draft["key"] = ""
            draft["key_clear"] = False
        vkey = str(draft.get("vision_key") or "")
        if vkey:
            p.vision_api_key_ref = p.vision_api_key_ref or f"provider/{provider_id}/vision"
            if self._secret_store_type().set(p.vision_api_key_ref, vkey):
                self._secret_presence[p.vision_api_key_ref] = True
            else:
                p.vision_api_key = vkey
                QMessageBox.warning(self, "安全存储不可用", "无法使用系统安全存储，Key 仅本次运行保留，重启需重输。")
        elif draft.get("vision_key_clear"):
            ref = p.vision_api_key_ref or f"provider/{provider_id}/vision"
            self._clear_secret_refs((ref,))
            p.vision_api_key = ""
            p.vision_api_key_ref = ref
            draft["vision_key"] = ""
            draft["vision_key_clear"] = False

    def _apply_web_search_settings(self) -> None:
        web = self.settings.web_search
        dirty = self._web_dirty_fields
        if "enabled" in dirty:
            web.enabled = self.web_search_enabled.isChecked()
        if "engine" in dirty:
            web.engine = str(self.web_search_engine.currentData() or "baidu")
        if "max_results" in dirty:
            web.max_results = int(self.web_search_results.value())
        if "fetch_pages" in dirty:
            web.fetch_pages = self.web_search_fetch.isChecked()
        key = self.web_search_key.text().strip()
        if key:
            web.api_key_ref = web.api_key_ref or "websearch/api"
            if self._secret_store_type().set(web.api_key_ref, key):
                web.api_key = ""
            else:
                web.api_key = key
                QMessageBox.warning(self, "安全存储不可用", "无法使用系统安全存储，搜索 API Key 仅本次运行保留，重启需重输。")
            self.web_search_key.clear()
        self.settings.attach_runtime()
        self._web_dirty_fields.clear()

    def provisional_config(self):
        provider = self.settings.active_config
        return self._provider_config_type(
            provider.provider_id,
            self.name.text().strip() or provider.name,
            self.url.text().strip(),
            provider.chat_path,
            self.model.text().strip(),
            provider.api_key_ref,
            # 表单未填时回退草稿/钥匙串：凭据默认存系统钥匙串，直接读 api_key 为空
            self._draft_api_key(),
            float(self.timeout.value()),
            float(self.temperature.value()),
            int(self.tokens.value()),
            verify_ssl=not self.skip_ssl.isChecked(),
            thinking=str(self.thinking_mode.currentData() or "auto"),
            reasoning_effort=str(self.reasoning_effort.currentData() or "high"),
        )

    def _provisional_vision_config(self):
        provider = self.provisional_config()
        same = self.vision_same.isChecked()
        if same:
            base_url = provider.base_url
            api_key = provider.api_key
        else:
            base_url = self.vision_url.text().strip() or provider.base_url
            # 与 vision.py 同一口径：独立视觉端点不回退聊天 Key。
            api_key = self._draft_vision_key()
        return self._provider_config_type(
            provider.provider_id,
            provider.name,
            base_url,
            provider.chat_path,
            self.vision_model.text().strip() or provider.model,
            provider.api_key_ref,
            api_key,
            provider.timeout,
            provider.temperature,
            provider.max_tokens,
            verify_ssl=provider.verify_ssl,
            thinking=provider.thinking,
            reasoning_effort=provider.reasoning_effort,
        )

    def _open_model_list(self, capability: str = "chat"):
        """用当前草稿打开模型列表对话框；不写配置、不清「已修改」标记。"""
        capability = "vision" if capability == "vision" else "chat"
        if capability == "vision":
            provider = self._provisional_vision_config()
            old = self._vision_model_dialog
            title = "获取视觉模型列表"
        else:
            provider = self.provisional_config()
            old = self._model_dialog
            title = "获取模型列表"
        if old is not None:
            try:
                old.close()
                old.deleteLater()
            except Exception:  # noqa: BLE001 - 旧对话框可能已销毁
                pass
            if capability == "vision":
                self._vision_model_dialog = None
            else:
                self._model_dialog = None
        if not str(provider.base_url or "").strip():
            return None
        if not str(provider.api_key or "").strip():
            return None
        dialog = ModelListDialog(
            self,
            capability=capability,
            provider=provider,
            fetch_models=self._fetch_model_list,
            timeout=self._models_timeout,
            title=title,
        )
        if capability == "vision":
            self._vision_model_dialog = dialog
        else:
            self._model_dialog = dialog
        dialog.accepted.connect(
            lambda cap=capability, dlg=dialog: self._on_models_selected(cap, dlg))
        dialog.show()
        return dialog

    def _on_models_selected(self, capability: str, dialog) -> None:
        model = str(getattr(dialog, "selected_model", "") or "").strip()
        if not model:
            return
        if capability == "vision":
            self.vision_model.setText(model)
            self._mark_provider_dirty("vision_model")
        else:
            self.model.setText(model)
            self._mark_provider_dirty("model")
        # 只更新内存草稿，不落盘；「已修改」标记由控件值变化/现有脏标记决定。
        self._capture_current_draft()

    def _run_test(self) -> None:
        if self._test_thread is not None:
            return
        provider = self.provisional_config()
        self._test_provider_id = provider.provider_id
        self.test_button.setEnabled(False)
        self.test_button.setText("测试中…")
        self.test_result.setText("正在连接模型服务…")
        self._set_test_tone("")
        self._test_thread = threading.Thread(
            target=self._run_test_worker,
            args=(provider,),
            daemon=True,
            name="pet-modern-settings-connection-test",
        )
        self._test_thread.start()

    def _run_test_worker(self, provider) -> None:
        try:
            ok, message = self._test_connection(provider, timeout=10.0)
        except Exception as exc:
            ok, message = False, f"测试连接失败：{exc}"
        # 对话框可能在测试在飞时被关闭销毁（WA_DeleteOnClose）：直接
        # self.test_done.emit 会对已删 C++ 对象 RuntimeError。
        _safe_emit(self, "test_done", ok, message)

    def _on_test_done(self, ok: bool, message: str) -> None:
        target = self._test_provider_id
        self._test_provider_id = None
        self._test_thread = None
        self.test_button.setEnabled(True)
        self.test_button.setText("测试连接")
        if target is not None and target != self.settings.active_provider:
            self.test_result.setText("已切换服务，本次测试结果已忽略。")
            self._set_test_tone("")
            return
        self.test_result.setText(message)
        self._set_test_tone("ok" if ok else "err")

    def _edit_roleplay_scene(self) -> None:
        """打开场景卡编辑窗；结果先留在本页，随宿主的 save() 一起按每宠键落盘。"""
        dialog = RoleplaySceneDialog(self._roleplay_scene, self._roleplay_cast, self)
        accepted = dialog.exec()
        if accepted == QDialog.DialogCode.Accepted:
            self._roleplay_scene, self._roleplay_cast = dialog.values()
        dialog.deleteLater()

    def save(self) -> None:
        # 保存前基于磁盘最新配置重取快照：另一个设置窗口（AI 设置/桌宠设置 AI 页）
        # 可能在本窗口打开期间改过 Provider 结构；先保留本窗口的 provider 草稿/
        # 新增/删除，再与磁盘快照合并，避免覆盖其它窗口新增的结构。
        old_settings = self.settings
        self._capture_current_draft()
        self.settings = self.config.chat_settings()
        for pid in list(self.settings.providers):
            if pid in self._deleted_provider_ids:
                self.settings.providers.pop(pid, None)
        for pid, provider in old_settings.providers.items():
            if (pid in self._added_provider_ids
                    and pid not in self.settings.providers
                    and pid not in self._deleted_provider_ids):
                self.settings.providers[pid] = provider
        active_pid = self.provider_combo.currentData()
        if active_pid in self.settings.providers:
            self.settings.active_provider = active_pid
        elif self.settings.providers:
            self.settings.active_provider = next(iter(self.settings.providers))
        for pid in list(self.settings.providers):
            self._apply_draft_to_provider(pid)
        if self._prompt_dirty:
            self.settings.default_system_prompt = self.prompt.toPlainText().strip()
        # 场景扮演三键是每宠键：SlotRoutedConfig 会把它们写进这只宠的 slot 档案。
        self.config.set("roleplay_enabled", self.roleplay_enabled.isChecked())
        self.config.set("roleplay_scene", self._roleplay_scene)
        self.config.set("roleplay_cast", self._roleplay_cast)
        self._apply_web_search_settings()
        self.config.set("chat_ui_style", self.chat_ui_style.currentData())
        self._capture_background_value()
        # 按风格脏标记合并：只回写本窗口编辑过的风格，未触风格保持磁盘最新值
        # （宿主 save 前已 reload），打开期间外部对它们的即存改动不被快照回滚。
        # 粒度是风格而非按键：动过某风格即整组写回该风格的三个键。
        if "classic" in self._bg_edited_styles:
            self.config.set("chat_background", self._background_values["classic"])
            self.config.set("chat_background_opacity", self._background_display["classic"]["opacity"])
            self.config.set("chat_background_fill", self._background_display["classic"]["fill"])
        if "modern" in self._bg_edited_styles:
            self.config.set("modern_chat_background", self._background_values["modern"])
            self.config.set("modern_chat_background_opacity", self._background_display["modern"]["opacity"])
            self.config.set("modern_chat_background_fill", self._background_display["modern"]["fill"])
        if self._bg_crop_edits:
            # save() 跑在宿主 config.reload() 之后，这里读到的是磁盘最新：只覆盖
            # 本窗口编辑/重置过的键，外部对其他背景的即存改动原样保留。
            # 注意：此处绝不能再 reload()——本页 save 之前宿主已写入其它页的键，
            # reload 会把它们全部冲掉。
            raw_crops = self.config.get("chat_bg_crops", {})
            crops = dict(raw_crops) if isinstance(raw_crops, dict) else {}
            for key, box in self._bg_crop_edits.items():
                if box is None:
                    crops.pop(key, None)
                else:
                    crops[key] = box
            self.config.set("chat_bg_crops", crops)
            self._bg_crop_edits.clear()  # 落盘后编辑集失效：页面若复用，None 删除标记不得再次删外部新写入
        self.config.set("modern_chat_card_opacity", self.message_card_opacity.value())
        # 系统通知按脏标记合并：未拨动开关保持磁盘最新值（宿主 save 前已 reload），
        # 打开期间外部（老聊天设置即存）对该键的改动不被构造期快照回滚。
        if self._system_notify_dirty:
            self.config.set("system_notifications_enabled", self.system_notify_check.isChecked())
        self.config.set("chat_reply_voice_enabled", self.chat_reply_voice.isChecked())
        self.config.set("chat_memory_enabled", self.chat_memory_enabled.isChecked())
        self.config.set("chat_memory_auto_extract", self.chat_memory_auto_extract.isChecked())
        self.config.set("chat_memory_extract_interval", int(self.chat_memory_extract_interval.value()))
        self.config.set("memory_semantic_enabled", self.memory_semantic_enabled.isChecked())
        self.config.set("chat_memory_external_write", self.chat_memory_external_write.isChecked())
        try:
            from .. import feature_activation as _feature_activation
            _voice_chat_active = _feature_activation.is_active("voice_chat")
        except Exception:  # noqa: BLE001
            _voice_chat_active = True
        if _voice_chat_active:
            self.config.set("voice_chat_memory_enabled", self.voice_chat_memory_enabled.isChecked())
        self.config.set_chat_settings(self.settings)
        self._key_clear_pending = False
        self._vision_key_clear_pending = False
        self._refresh_key_clear_ui()
        self._update_model_fetch_buttons()

    def _chat_memory(self) -> ChatMemory:
        """当前角色的对话全局记忆（与聊天窗同一份 SQLite 记忆库；设置页常是独立进程）。"""
        character = str(self.config.get("character") or "")
        return ChatMemory(memory_path(self.config.dir, getattr(self.config, "instance_id", ""), character))

    def _open_memory_manager(self):
        dialog = ChatMemoryDialog(
            self._chat_memory(),
            self,
            semantic_enabled=bool(self.memory_semantic_enabled.isChecked()),
        )
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dialog.show()
        return dialog


class RoleplaySceneDialog(QDialog):
    """场景卡编辑窗：场景描述多行 + 在场人物多行（每行一个「名字：描述」）。"""

    SCENE_PLACEHOLDER = "示例：雨夜的便利店，灯管忽明忽暗，货架上只剩最后一盒草莓牛奶。"
    CAST_PLACEHOLDER = "示例：店员阿澈：总在擦同一个杯子，说话前先叹口气。"

    def __init__(self, scene: str = "", cast: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("roleplay-scene-dialog")
        self.setWindowTitle("场景卡")
        self.setMinimumWidth(520)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(10)

        intro = QLabel(
            "场景卡决定「在哪演」，人设决定「它是谁」，两组互不影响。"
            "聊天和语音对话共用这一张卡；留空则只开启扮演格式，不约束设定。",
            self,
        )
        intro.setWordWrap(True)
        root.addWidget(intro)

        scene_label = QLabel(f"场景描述（时间 / 地点 / 氛围，≤{ROLEPLAY_SCENE_MAX_CHARS} 字）", self)
        root.addWidget(scene_label)
        self.scene_edit = QPlainTextEdit(self)
        self.scene_edit.setPlaceholderText(self.SCENE_PLACEHOLDER)
        self.scene_edit.setPlainText(str(scene or ""))
        self.scene_edit.setMinimumHeight(100)
        root.addWidget(self.scene_edit)
        self.scene_counter = QLabel(self)
        self.scene_counter.setObjectName("roleplay-scene-counter")
        root.addWidget(self.scene_counter)

        cast_label = QLabel(
            f"在场人物（每行一个「名字：一句辨识度描述」，≤{ROLEPLAY_CAST_MAX_CHARS} 字）",
            self,
        )
        root.addWidget(cast_label)
        self.cast_edit = QPlainTextEdit(self)
        self.cast_edit.setPlaceholderText(self.CAST_PLACEHOLDER)
        self.cast_edit.setPlainText(str(cast or ""))
        self.cast_edit.setMinimumHeight(120)
        root.addWidget(self.cast_edit)
        self.cast_counter = QLabel(self)
        self.cast_counter.setObjectName("roleplay-cast-counter")
        root.addWidget(self.cast_counter)

        self.truncation_hint = QLabel(self)
        self.truncation_hint.setObjectName("roleplay-truncation-hint")
        self.truncation_hint.setWordWrap(True)
        self.truncation_hint.setStyleSheet("color: #c9362b;")
        self.truncation_hint.hide()
        root.addWidget(self.truncation_hint)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        self.save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        self.save_button.setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._on_save_clicked)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._truncated = False       # 本次 values() 是否发生了截断（防御分支用）
        self.scene_edit.textChanged.connect(self._on_edited)
        self.cast_edit.textChanged.connect(self._on_edited)
        self._update_counters()

    @staticmethod
    def _truncate_scene(text: str) -> tuple[str, bool]:
        """场景按字符截断，保留末尾 ``…``（总长仍不超过上限）。"""
        if len(text) <= ROLEPLAY_SCENE_MAX_CHARS:
            return text, False
        return text[: ROLEPLAY_SCENE_MAX_CHARS - 1] + "…", True

    @staticmethod
    def _truncate_cast(text: str) -> tuple[str, bool]:
        """人物按整行截断：放不下的整行直接不要，绝不从某一行中间切断。"""
        kept: list[str] = []
        used = 0
        for line in text.split("\n"):
            extra = len(line) + (1 if kept else 0)
            if used + extra > ROLEPLAY_CAST_MAX_CHARS:
                return "\n".join(kept), True
            kept.append(line)
            used += extra
        return text, False

    @staticmethod
    def _set_counter(label: QLabel, length: int, limit: int) -> bool:
        label.setText(f"{length}/{limit}")
        over = length > limit
        label.setStyleSheet("color: #c9362b;" if over else "color: rgba(128,128,128,0.9);")
        return over

    def _update_counters(self) -> None:
        # 计数与禁用判据必须和 values() 的落盘口径一致：先 strip 再算长度。
        # 否则尾随空行会让计数超限、保存按钮被锁死，而 values() 实际存的是合规内容。
        scene_over = self._set_counter(
            self.scene_counter, len(self.scene_edit.toPlainText().strip()),
            ROLEPLAY_SCENE_MAX_CHARS)
        cast_over = self._set_counter(
            self.cast_counter, len(self.cast_edit.toPlainText().strip()),
            ROLEPLAY_CAST_MAX_CHARS)
        over = scene_over or cast_over
        if over:
            # 超限就不让保存：用户看得见红计数与这句话，自己删到范围内。
            # 不做「保存时静默截断」——那是把用户写的内容无声丢掉。
            self.truncation_hint.setText("超出上限，请删减到上限以内再保存（不会自动截断）")
            self.truncation_hint.show()
        else:
            self.truncation_hint.hide()
        self.save_button.setEnabled(not over)

    def _on_edited(self) -> None:
        self._update_counters()

    def _show_truncation(self, scene_cut: bool, cast_cut: bool) -> None:
        parts: list[str] = []
        if scene_cut:
            parts.append(f"场景描述超出 {ROLEPLAY_SCENE_MAX_CHARS} 字，已截断并补「…」。")
        if cast_cut:
            parts.append(
                f"在场人物超出 {ROLEPLAY_CAST_MAX_CHARS} 字，已按整行截断（没有切断某一行）。")
        self.truncation_hint.setText(" ".join(parts))
        self.truncation_hint.show()

    def _on_save_clicked(self) -> None:
        """保存。内容超限时保存按钮是禁用的（见 ``_update_counters``），点不动。

        下面这条 ``_truncated`` 分支只是防御：万一外部代码绕开按钮直接 accept，
        也不会把截断后的内容当成用户原样内容静默存下去。
        """
        self.values()
        if self._truncated:
            return
        self.accept()

    def values(self) -> tuple[str, str]:
        """返回 (场景描述, 在场人物)，多行内部换行原样保留。

        正常路径（用户在对话框里操作）不会走到截断：超限时保存按钮禁用，用户必须先删。
        这里的截断只是**防御性兜底**（外部代码直接调 values 时），场景按字符截断并补
        ``…``、人物按整行截断，一旦发生就把提示摆出来。
        """
        scene_raw = self.scene_edit.toPlainText().strip()
        cast_raw = self.cast_edit.toPlainText().strip()
        scene, scene_cut = self._truncate_scene(scene_raw)
        cast, cast_cut = self._truncate_cast(cast_raw)
        self._truncated = scene_cut or cast_cut
        if self._truncated:
            self._show_truncation(scene_cut, cast_cut)
        return scene, cast


class _AddMemoryDialog(QDialog):
    """「新增记忆」小弹窗：正文 + 层选择（偏好/事实/教训/话题）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("新增记忆")
        self.setMinimumWidth(380)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)
        tip = QLabel("新增一条手动记忆（不会被自动整理或上限淘汰删除）。", self)
        tip.setWordWrap(True)
        root.addWidget(tip)
        self.text_edit = QPlainTextEdit(self)
        self.text_edit.setObjectName("chat-memory-add-text")
        self.text_edit.setPlaceholderText("例如：我不吃辣 / 喜欢晚上安静一点")
        self.text_edit.setMinimumHeight(90)
        root.addWidget(self.text_edit)
        self.layer_combo = QComboBox(self)
        self.layer_combo.setObjectName("chat-memory-add-layer")
        for name in LAYERS:
            self.layer_combo.addItem(LAYER_LABELS[name], name)
        root.addWidget(self.layer_combo)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.addStretch(1)
        cancel_btn = QPushButton("取消", self)
        cancel_btn.clicked.connect(self.reject)
        ok_btn = QPushButton("添加", self)
        ok_btn.setObjectName("chat-memory-add-confirm")
        ok_btn.clicked.connect(self._on_confirm)
        _disable_auto_default(cancel_btn, ok_btn)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(ok_btn)
        root.addLayout(buttons)
        self._accepted_values: tuple[str, str] | None = None

    def _on_confirm(self) -> None:
        if not self._read_values():
            self.text_edit.setFocus()
            return
        self.accept()

    def _read_values(self) -> tuple[str, str] | None:
        text = self.text_edit.toPlainText().strip()
        if not text:
            return None
        layer = str(self.layer_combo.currentData() or "fact")
        return text, normalize_layer(layer)

    def values(self) -> tuple[str, str] | None:
        if self._accepted_values is not None:
            return self._accepted_values
        return self._read_values()

    def accept(self) -> None:
        values = self._read_values()
        if values is None:
            return
        self._accepted_values = values
        super().accept()


class ChatMemoryDialog(QDialog):
    """「记忆管理」对话框：四层分组 / 搜索 / 导出导入 / 归档恢复 / 改层 / 删除 / 清空。

    数据来自当前角色独立的 SQLite 记忆库（``ChatMemory`` 的 SQLite 外观或直接传入
    ``MemoryService``）；每次操作后重新读取，展示以库内为准。
    """

    import_finished = Signal(object)

    def __init__(
        self,
        memory,
        parent=None,
        *,
        file_dialog=None,
        default_export_path=None,
        semantic_enabled=None,
    ):
        super().__init__(parent)
        self.memory = memory
        self._file_dialog = file_dialog
        self._export_path_override = (
            Path(default_export_path) if default_export_path else None)
        self._semantic_enabled = (
            True if semantic_enabled is None else bool(semantic_enabled))
        self._is_service = (
            callable(getattr(memory, "search", None))
            and hasattr(memory, "store")
        )
        self._owned_service = None
        self._rows: list[QWidget] = []  # 只数条目行（组标题不计）
        self._load_error = ""
        self._import_thread: threading.Thread | None = None
        self.setObjectName("chat-memory-dialog")
        self.setWindowTitle("记忆管理")
        self.setMinimumWidth(520)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(8)
        self.search_edit = QLineEdit(self)
        self.search_edit.setObjectName("chat-memory-search")
        self.search_edit.setPlaceholderText("搜索记忆（关键词或意思相近）…")
        self.search_edit.setClearButtonEnabled(True)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(_CHAT_MEMORY_SEARCH_DEBOUNCE_MS)
        self._search_timer.timeout.connect(self._reload)
        self.search_edit.textChanged.connect(self._on_search_changed)
        toolbar.addWidget(self.search_edit, 1)
        self.add_btn = QPushButton("新增记忆", self)
        self.add_btn.setObjectName("chat-memory-add")
        self.add_btn.setProperty("variant", "ghost")
        self.add_btn.clicked.connect(self._open_add_memory_dialog)
        _disable_auto_default(self.add_btn)
        toolbar.addWidget(self.add_btn)
        self.archive_toggle = QPushButton("归档视图", self)
        self.archive_toggle.setObjectName("chat-memory-archive-toggle")
        self.archive_toggle.setCheckable(True)
        self.archive_toggle.setProperty("variant", "ghost")
        self.archive_toggle.toggled.connect(self._reload)
        _disable_auto_default(self.archive_toggle)
        toolbar.addWidget(self.archive_toggle)
        root.addLayout(toolbar)

        self.error_banner = QLabel(self)
        self.error_banner.setObjectName("chat-memory-error-banner")
        self.error_banner.setWordWrap(True)
        self.error_banner.setStyleSheet(
            "color: rgba(220,120,80,0.95); font-size: 12px;")
        self.error_banner.hide()
        root.addWidget(self.error_banner)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setMinimumHeight(180)
        self.scroll.setMaximumHeight(380)
        self.host = QWidget()
        self.host_layout = QVBoxLayout(self.host)
        self.host_layout.setContentsMargins(0, 0, 0, 0)
        self.host_layout.setSpacing(6)
        self.scroll.setWidget(self.host)
        root.addWidget(self.scroll, 1)

        self.status_label = QLabel(self)
        self.status_label.setObjectName("chat-memory-status")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        self.count_label = QLabel(self)
        self.count_label.setObjectName("chat-memory-count")
        footer.addWidget(self.count_label)
        footer.addStretch(1)
        self.export_btn = QPushButton("导出…", self)
        self.export_btn.setObjectName("chat-memory-export")
        self.export_btn.setProperty("variant", "ghost")
        self.export_btn.clicked.connect(lambda _checked=False: self._export_memory())
        footer.addWidget(self.export_btn)
        self.import_btn = QPushButton("导入…", self)
        self.import_btn.setObjectName("chat-memory-import")
        self.import_btn.setProperty("variant", "ghost")
        self.import_btn.clicked.connect(lambda _checked=False: self._start_import())
        footer.addWidget(self.import_btn)
        self.clear_btn = QPushButton("全部清空…", self)
        self.clear_btn.setProperty("variant", "ghost")
        self.clear_btn.clicked.connect(self._clear_all)
        footer.addWidget(self.clear_btn)
        close_btn = QPushButton("关闭", self)
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        for button in (self.export_btn, self.import_btn, self.clear_btn, close_btn):
            _disable_auto_default(button)
        root.addLayout(footer)
        self.import_finished.connect(self._on_import_finished)
        self._reload()
        self._prewarm_encoder()

    def _on_search_changed(self, _text: str = "") -> None:
        if self._search_timer.isActive():
            self._search_timer.stop()
        self._search_timer.start()

    def _flush_search(self) -> None:
        """立即应用当前搜索词（测试/需要同步刷新时调用）。"""
        if self._search_timer.isActive():
            self._search_timer.stop()
        self._reload()

    def _prewarm_encoder(self) -> None:
        """语义检索可用时后台预热编码器，避免首次搜索卡 GUI 线程。"""
        if not self._semantic_enabled:
            return
        try:
            service = self._ensure_service()
            encoder = getattr(service, "_encoder", None)
            if encoder is None:
                return
            from ..memory.embedding import schedule_warmup

            schedule_warmup(encoder)
        except Exception:  # noqa: BLE001 - 预热失败静默
            pass

    # ------------------------------------------------------------ 服务 / 生命周期
    def _ensure_service(self):
        if self._is_service:
            return self.memory
        if self._owned_service is not None:
            return self._owned_service
        db_path = getattr(self.memory, "db_path", None)
        if not db_path:
            return None
        try:
            from ..memory.service import MemoryService

            self._owned_service = MemoryService(
                db_path,
                character_id=str(getattr(self.memory, "character_id", "") or "default"),
                semantic_enabled=self._semantic_enabled,
            )
        except Exception:  # noqa: BLE001 - 打不开数据库时退化为 ChatMemory 读取
            self._owned_service = None
        return self._owned_service

    def _close_service(self, *_args) -> None:
        service = self._owned_service
        if service is None:
            return
        self._owned_service = None
        try:
            service.close()
        except Exception:  # noqa: BLE001
            pass

    def done(self, result: int) -> None:
        if self._search_timer.isActive():
            self._search_timer.stop()
        self._close_service()
        super().done(result)

    def closeEvent(self, event) -> None:
        if self._search_timer.isActive():
            self._search_timer.stop()
        self._close_service()
        super().closeEvent(event)

    # ------------------------------------------------------------ 数据读取
    @staticmethod
    def _display_entry(raw) -> dict:
        entry = dict(raw)
        entry["layer"] = layer_of(entry)
        return entry

    @staticmethod
    def _archive_bucket(entry: dict, now: datetime) -> str:
        status = entry_status(entry)
        if status == "superseded":
            return "superseded"
        if status == "archived" or is_archived(entry, now):
            return "archived"
        return ""

    @staticmethod
    def _source_label(entry: dict) -> str:
        labels = {
            "manual": "手动", "user": "手动", "user_statement": "手动",
            "chat": "自动", "auto": "自动", "extract": "自动",
            "voice": "语音", "file": "文件", "danmaku": "弹幕",
            "live_danmaku": "弹幕", "screen": "屏幕", "proactive": "主动",
            "web": "网页", "unknown": "外部",
        }
        raw = str(entry.get("source") or "").strip().lower()
        if raw:
            return labels.get(raw, raw)
        raw = str(entry.get("source_type") or "").strip().lower()
        return labels.get(raw, "自动" if raw else "手动")

    def _all_entries(self) -> list[dict]:
        self._load_error = ""
        service = self._ensure_service()
        errors: list[Exception] = []
        if service is not None:
            try:
                entries = [self._display_entry(item) for item in service.load()]
                self._load_error = ""
                return entries
            except Exception as exc:  # noqa: BLE001 - 读库失败退化为 ChatMemory 读取
                errors.append(exc)
        try:
            entries = [self._display_entry(item) for item in self.memory.load()]
            self._load_error = ""
            return entries
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        if errors:
            self._load_error = str(errors[-1])[:160] or type(errors[-1]).__name__
        return []

    @staticmethod
    def _entry_matches(entry: dict, lowered: str) -> bool:
        keywords = entry.get("keywords") or []
        if not isinstance(keywords, (list, tuple)):
            keywords = [keywords]
        haystack = " ".join([
            str(entry.get("text", "")),
            str(entry.get("context", "")),
            " ".join(str(item) for item in keywords),
            LAYER_LABELS.get(layer_of(entry), ""),
        ]).lower()
        return lowered in haystack

    def _filter_local(self, entries: list[dict], query: str) -> list[dict]:
        lowered = query.lower()
        return [entry for entry in entries if self._entry_matches(entry, lowered)]

    def _search_entries(self, query: str, now: datetime) -> list[dict]:
        target = self.memory if callable(getattr(self.memory, "search", None)) else None
        if target is None:
            target = self._ensure_service()
        if target is not None:
            try:
                hits = target.search(query, mode="hybrid", top_k=50)
                results = [self._display_entry(item) for _score, item in hits]
                return [
                    entry for entry in results
                    if not self._archive_bucket(entry, now)
                    and not is_expired(entry, now)
                ]
            except Exception:  # noqa: BLE001 - 检索失败退化本地词法过滤
                pass
        lowered = query.lower()
        return [
            entry for entry in self._all_entries()
            if not self._archive_bucket(entry, now)
            and not is_expired(entry, now)
            and self._entry_matches(entry, lowered)
        ]

    # ------------------------------------------------------------ 渲染
    def _row_count(self) -> int:
        return len(self._rows)

    def _reload(self, *_args) -> None:
        # 清空所有布局项（含上一次的 stretch），避免反复改层/恢复后残留 spacer。
        while self.host_layout.count():
            item = self.host_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._rows = []
        now = datetime.now().astimezone()
        query = self.search_edit.text().strip()
        archive_view = self.archive_toggle.isChecked()
        entries = self._all_entries()
        if self._load_error:
            self.error_banner.setText(
                f"记忆库读取失败：{self._load_error}，请检查磁盘或稍后重试。")
            self.error_banner.show()
        else:
            self.error_banner.setText("")
            self.error_banner.hide()
        total = len(entries)
        shown = 0

        if archive_view:
            archived = [e for e in entries if self._archive_bucket(e, now) == "archived"]
            superseded = [e for e in entries if self._archive_bucket(e, now) == "superseded"]
            expired = [
                e for e in entries
                if not self._archive_bucket(e, now) and is_expired(e, now)
            ]
            if query:
                archived = self._filter_local(archived, query)
                superseded = self._filter_local(superseded, query)
                expired = self._filter_local(expired, query)
            for title, items, key in (
                ("已归档", archived, "archived"),
                ("已被替换", superseded, "superseded"),
                ("已过期", expired, "expired"),
            ):
                if not items:
                    continue
                header = QLabel(f"{title}（{len(items)}）", self.host)
                header.setObjectName(f"chat-memory-archive-{key}")
                header.setStyleSheet(
                    "font-weight: 600; color: rgba(160,160,160,0.95); margin-top: 4px;")
                self.host_layout.addWidget(header)
                for entry in items:
                    row = self._entry_row(entry, layer_of(entry), now)
                    self.host_layout.addWidget(row)
                    self._rows.append(row)
                    shown += 1
            if not shown:
                empty = QLabel(
                    "归档里没有找到匹配的记忆。" if query
                    else "还没有归档或已被替换的记忆。",
                    self.host,
                )
                empty.setWordWrap(True)
                self.host_layout.addWidget(empty)
                self._rows.append(empty)
        elif query:
            results = self._search_entries(query, now)
            if results:
                header = QLabel(f"搜索结果（{len(results)}）", self.host)
                header.setObjectName("chat-memory-search-results")
                header.setStyleSheet(
                    "font-weight: 600; color: rgba(160,160,160,0.95); margin-top: 4px;")
                self.host_layout.addWidget(header)
                for entry in results:
                    row = self._entry_row(entry, layer_of(entry), now)
                    self.host_layout.addWidget(row)
                    self._rows.append(row)
                    shown += 1
            else:
                empty = QLabel("没有找到匹配的记忆。", self.host)
                empty.setWordWrap(True)
                self.host_layout.addWidget(empty)
                self._rows.append(empty)
        else:
            active_entries = [
                e for e in entries
                if not self._archive_bucket(e, now) and not is_expired(e, now)
            ]
            groups = {layer: [] for layer in LAYERS}
            for entry in active_entries:
                groups[layer_of(entry)].append(entry)
            for layer in LAYERS:
                items = groups[layer]
                if not items:
                    continue
                header = QLabel(f"{LAYER_LABELS[layer]}（{len(items)}）", self.host)
                header.setObjectName(f"chat-memory-group-{layer}")
                header.setStyleSheet(
                    "font-weight: 600; color: rgba(160,160,160,0.95); margin-top: 4px;")
                self.host_layout.addWidget(header)
                for entry in items:
                    row = self._entry_row(entry, layer, now)
                    self.host_layout.addWidget(row)
                    self._rows.append(row)
                    shown += 1
            if not total:
                empty = QLabel(
                    "还没有记忆。在对话里说「记住：……」「记住偏好：……」「记住教训：……」"
                    "「记住话题：……」，或点消息气泡上的图钉添加。",
                    self.host,
                )
                empty.setWordWrap(True)
                self.host_layout.addWidget(empty)
                self._rows.append(empty)
            elif not active_entries:
                empty = QLabel(
                    "当前没有生效中的记忆；可切到「归档视图」查看已归档、已过期或已被替换的记忆。",
                    self.host,
                )
                empty.setWordWrap(True)
                self.host_layout.addWidget(empty)
                self._rows.append(empty)
        self.host_layout.addStretch(1)
        if archive_view:
            self.count_label.setText(
                f"归档与历史 {shown} 条（全部 {total} 条）" if total else "")
        elif query:
            self.count_label.setText(
                f"找到 {shown} 条（全部 {total} 条）" if total else "")
        else:
            self.count_label.setText(
                f"共 {shown} 条（全部 {total} 条；上限 100 条 / 4000 字，手动记忆不会被自动淘汰）"
                if total else "")
        self.clear_btn.setEnabled(total > 0)

    @staticmethod
    def _format_entry_time(entry: dict) -> str:
        raw = str(entry.get("created_at") or entry.get("updated_at") or "").strip()
        if not raw:
            return ""
        try:
            moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return raw[:16]
        return moment.astimezone().strftime("%Y-%m-%d %H:%M")

    def _entry_row(self, entry: dict, layer: str, now: datetime) -> QWidget:
        row = QWidget(self.host)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        source_badge = QLabel(self._source_label(entry), row)
        source_badge.setObjectName("chat-memory-source")
        source_badge.setStyleSheet(
            "color: rgba(128,128,128,0.9); font-size: 11px;"
            "border: 1px solid rgba(128,128,128,0.35); border-radius: 4px; padding: 0 4px;")
        source_badge.setToolTip(
            f"来源：{self._source_label(entry)}；信任：{entry.get('trust') or 'derived'}")
        layout.addWidget(source_badge, 0, Qt.AlignmentFlag.AlignTop)
        archived = bool(self._archive_bucket(entry, now)) or is_expired(entry, now)
        entry_id = str(entry.get("id", ""))
        text_box = QWidget(row)
        text_layout = QVBoxLayout(text_box)
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(2)
        text = QLabel(str(entry.get("text", "")), text_box)
        text.setWordWrap(True)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        if archived:
            text.setStyleSheet("color: rgba(128,128,128,0.6);")
        text_layout.addWidget(text)
        if entry_status(entry) == "superseded":
            badge = QLabel("已被新记忆替换", text_box)
            badge.setObjectName(f"chat-memory-superseded-{entry_id}")
            badge.setWordWrap(True)
            badge.setStyleSheet(
                "color: rgba(180,130,80,0.95); font-size: 11px;")
            text_layout.addWidget(badge)
        when = self._format_entry_time(entry)
        meta_parts = [part for part in (when, self._source_label(entry)) if part]
        if meta_parts:
            meta_label = QLabel(" · ".join(meta_parts), text_box)
            meta_label.setObjectName(f"chat-memory-meta-{entry_id}")
            meta_label.setStyleSheet(
                "color: rgba(128,128,128,0.85); font-size: 11px;")
            meta_label.setToolTip(
                f"创建：{entry.get('created_at') or '未知'}\n"
                f"更新：{entry.get('updated_at') or '未知'}\n"
                f"来源：{self._source_label(entry)}\n"
                f"信任：{entry.get('trust') or 'derived'}")
            text_layout.addWidget(meta_label)
        layout.addWidget(text_box, 1)
        if not archived:
            layer_combo = QComboBox(row)
            layer_combo.setObjectName(f"chat-memory-layer-{entry_id}")
            layer_combo.setFixedWidth(92)
            for name in LAYERS:
                layer_combo.addItem(LAYER_LABELS[name], name)
            layer_combo.setCurrentIndex(LAYERS.index(layer_of(entry)))
            layer_combo.currentIndexChanged.connect(
                lambda _index, eid=entry_id, combo=layer_combo: self._change_layer(
                    eid, str(combo.currentData())))
            layout.addWidget(layer_combo, 0, Qt.AlignmentFlag.AlignTop)
        if archived:
            restore_btn = QPushButton("恢复", row)
            restore_btn.setObjectName(f"chat-memory-restore-{entry_id}")
            restore_btn.setProperty("variant", "ghost")
            _disable_auto_default(restore_btn)
            restore_btn.clicked.connect(
                lambda _checked=False, eid=entry_id: self._restore_entry(eid))
            layout.addWidget(restore_btn, 0, Qt.AlignmentFlag.AlignTop)
        delete_btn = QPushButton("删除", row)
        delete_btn.setObjectName(f"chat-memory-delete-{entry_id}")
        delete_btn.setProperty("variant", "ghost")
        _disable_auto_default(delete_btn)
        delete_btn.clicked.connect(
            lambda _checked=False, eid=entry_id: self._confirm_delete_entry(eid))
        layout.addWidget(delete_btn, 0, Qt.AlignmentFlag.AlignTop)
        return row

    # ------------------------------------------------------------ 条目操作
    def _open_add_memory_dialog(self) -> None:
        dialog = _AddMemoryDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        if not values:
            return
        self._add_memory(*values)

    def _add_memory(self, text: str, layer: str = "fact") -> bool:
        """手动新增一条记忆（source_type=manual / trust=user），刷新列表并反馈。"""
        body = str(text or "").strip()
        target_layer = normalize_layer(layer)
        if not body:
            self.status_label.setText("新增失败：记忆内容不能为空。")
            return False
        ok = False
        try:
            if self._is_service:
                entry = self.memory.add(
                    body,
                    layer=target_layer,
                    source_type="manual",
                    trust="user",
                    actor="user",
                )
                ok = entry is not None
            else:
                added = self.memory.add(body, source="manual", layer=target_layer)
                ok = added is not None
        except Exception:  # noqa: BLE001 - 不向 UI 泄漏 traceback
            ok = False
        self.status_label.setText(
            f"已新增记忆（{LAYER_LABELS.get(target_layer, target_layer)}）"
            if ok else "新增失败：记忆库正被占用或内容未通过校验，请稍后再试。")
        self._reload()
        return ok

    def _change_layer(self, entry_id: str, layer: str) -> None:
        target = normalize_layer(layer)
        if self._is_service:
            ok = False
            try:
                with self.memory.store.transaction():
                    entry = self.memory.store.get_entry(str(entry_id))
                    if entry is None or entry.character_id != self.memory.character_id:
                        ok = True
                    else:
                        now = datetime.now().astimezone().isoformat()
                        fields = {"layer": target, "updated_at": now}
                        if target != "topic" and (
                            entry.status == "archived" or entry.archived_at
                        ):
                            fields["status"] = "active"
                            fields["archived_at"] = None
                        if target == "topic":
                            fields["last_hit_at"] = now
                        ok = self.memory.store.update_entry(
                            entry.id, actor="user", **fields) is not None
            except Exception:  # noqa: BLE001
                ok = False
        else:
            ok = self.memory.update_layer(entry_id, target)
        if not ok:
            QMessageBox.warning(self, "改层失败", "记忆库正被占用，请稍后再试。")
        self._reload()

    def _restore_entry(self, entry_id: str) -> None:
        if self._is_service:
            ok = False
            try:
                with self.memory.store.transaction():
                    entry = self.memory.store.get_entry(str(entry_id))
                    if entry is None or entry.character_id != self.memory.character_id:
                        ok = True
                    else:
                        now = datetime.now().astimezone().isoformat()
                        conflict_id = str(entry.superseded_by or "").strip()
                        fields = {
                            "status": "active",
                            "archived_at": None,
                            "updated_at": now,
                        }
                        if entry.layer == "topic":
                            fields["last_hit_at"] = now
                        if entry.status == "superseded" or entry.superseded_by:
                            fields["superseded_by"] = None
                            fields["valid_to"] = None
                        elif is_expired(entry.as_dict(), datetime.now().astimezone()):
                            fields["valid_to"] = None
                        meta = entry.meta if isinstance(entry.meta, dict) else {}
                        if meta.get("evicted"):
                            fields["meta"] = {
                                key: value for key, value in meta.items()
                                if key != "evicted"
                            }
                        if conflict_id and conflict_id != entry.id:
                            replacement = self.memory.store.get_entry(conflict_id)
                            if (
                                replacement is not None
                                and replacement.character_id == self.memory.character_id
                                and replacement.status == "active"
                            ):
                                self.memory.store.update_entry(
                                    replacement.id,
                                    actor="user",
                                    status="archived",
                                    archived_at=now,
                                    updated_at=replacement.updated_at,
                                )
                        ok = self.memory.store.update_entry(
                            entry.id, actor="user", **fields) is not None
            except Exception:  # noqa: BLE001
                ok = False
        else:
            ok = self.memory.restore_topic(entry_id)
        if not ok:
            QMessageBox.warning(self, "恢复失败", "记忆库正被占用，请稍后再试。")
        self._reload()

    def _confirm_delete_entry(self, entry_id: str) -> None:
        answer = QMessageBox.question(
            self,
            "删除记忆",
            "确定彻底删除这条记忆吗？此操作不可撤销。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._delete_entry(entry_id)

    def _delete_entry(self, entry_id: str) -> None:
        if self._is_service:
            ok = False
            try:
                with self.memory.store.transaction():
                    self.memory.store.delete_entry(
                        str(entry_id), actor="user", hard=True)
                ok = True
            except Exception:  # noqa: BLE001
                ok = False
        else:
            ok = self.memory.remove(entry_id)
        if not ok:
            QMessageBox.warning(self, "删除失败", "记忆库正被占用，请稍后再试。")
        self._reload()

    def _clear_all(self) -> None:
        entries = self._all_entries()
        if not entries:
            return
        answer = QMessageBox.question(
            self,
            "清空全部记忆",
            f"确定彻底删除全部 {len(entries)} 条记忆吗？此操作不可撤销。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self._is_service:
            ok = False
            try:
                self.memory.clear(actor="user")
                ok = True
            except Exception:  # noqa: BLE001
                ok = False
        else:
            ok = self.memory.clear()
        if not ok:
            QMessageBox.warning(self, "记忆清空失败", "记忆库正被占用，请稍后再试。")
        self._reload()

    # ------------------------------------------------------------ 导出 / 导入
    def _default_export_path(self) -> Path:
        if self._export_path_override is not None:
            return self._export_path_override
        db_path = getattr(self.memory, "db_path", None)
        if db_path:
            path = Path(db_path)
            return path.with_name(f"{path.stem}-export.json")
        path = getattr(self.memory, "path", None)
        if path:
            path = Path(path)
            return path.with_name(f"{path.stem}-export.json")
        return Path.cwd() / "memory-export.json"

    def _ask_path(self, *, save: bool, default_path: Path) -> str:
        caption = "导出记忆" if save else "导入记忆"
        filt = "JSON 文件 (*.json)"
        dialog = self._file_dialog
        if dialog is not None:
            if save and hasattr(dialog, "get_save_file_name"):
                result = dialog.get_save_file_name(self, caption, str(default_path), filt)
            elif not save and hasattr(dialog, "get_open_file_name"):
                result = dialog.get_open_file_name(self, caption, str(default_path), filt)
            elif callable(dialog):
                result = dialog(save, str(default_path))
            else:
                result = dialog
        elif save:
            result = QFileDialog.getSaveFileName(
                self, caption, str(default_path), filt)
        else:
            result = QFileDialog.getOpenFileName(
                self, caption, str(default_path), filt)
        if isinstance(result, (tuple, list)):
            result = result[0] if result else ""
        return str(result or "").strip()

    def _build_export_payload(self) -> dict:
        service = self._ensure_service()
        entries: list[dict]
        exported_at = datetime.now().astimezone().isoformat()
        character_id = str(getattr(self.memory, "character_id", "") or "")
        if service is not None:
            try:
                payload = service.export()
                entries = [dict(item) for item in payload.get("entries", [])]
                exported_at = str(payload.get("exported_at") or exported_at)
                character_id = str(payload.get("character_id") or character_id)
            except Exception:  # noqa: BLE001
                entries = self._all_entries()
        else:
            entries = self._all_entries()
        layer_counts = {layer: 0 for layer in LAYERS}
        status_counts: dict[str, int] = {}
        for entry in entries:
            layer_counts[layer_of(entry)] = layer_counts.get(layer_of(entry), 0) + 1
            status = entry_status(entry)
            status_counts[status] = status_counts.get(status, 0) + 1
        return {
            "version": 1,
            "format": "dsh-pet-memory",
            "character_id": character_id,
            "exported_at": exported_at,
            "count": len(entries),
            "layers": layer_counts,
            "status_counts": status_counts,
            "entries": entries,
        }

    def _export_memory(self, path=None) -> Path | None:
        if path is None:
            default_path = self._default_export_path()
            chosen = self._ask_path(save=True, default_path=default_path)
            if not chosen:
                return None
            path = chosen
        target = Path(path)
        try:
            payload = self._build_export_payload()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导出失败", f"无法写入记忆导出文件：{exc}")
            return None
        self.status_label.setText(f"已导出 {payload['count']} 条记忆到 {target.name}")
        return target

    @staticmethod
    def _import_source_trust(item: dict) -> tuple[str, str]:
        from ..memory.policy import normalize_source_type, resolve_trust

        raw_source = item.get("source_type")
        if not raw_source:
            legacy = str(item.get("source") or "").strip().lower()
            raw_source = {
                "manual": "manual",
                "user": "manual",
                "user_statement": "manual",
                "auto": "chat",
                "extract": "chat",
                "chat": "chat",
                "voice": "voice",
                "file": "file",
                "danmaku": "danmaku",
                "live_danmaku": "danmaku",
                "screen": "screen",
                "proactive": "proactive",
                "web": "web",
            }.get(legacy, "unknown")
        source_type = normalize_source_type(raw_source)
        raw_trust = item.get("trust")
        if raw_trust is None or str(raw_trust).strip() == "":
            raw_trust = "user" if source_type == "manual" else "derived"
        trust = resolve_trust(source_type, raw_trust)
        return source_type, trust

    def _import_into_service(self, service, item: dict, text: str) -> dict:
        from ..memory.policy import normalize_layer as _policy_layer

        source_type, trust = self._import_source_trust(item)
        layer = _policy_layer(item.get("layer"))
        if layer == "user" and trust != "user":
            layer = "fact"
        op = {
            "op": "ADD",
            "text": text,
            "layer": layer,
            "context": str(item.get("context") or ""),
            "keywords": item.get("keywords") if isinstance(item.get("keywords"), list) else [],
            "visibility": item.get("visibility"),
            "importance": item.get("importance", 1.0),
            "source_id": item.get("source_id", ""),
            "source_name": item.get("source_name", ""),
            "meta": item.get("meta") if isinstance(item.get("meta"), dict) else {},
            "evidence": item.get("evidence") or "import",
        }
        result = service.apply_ops(
            [op], source_type=source_type, trust=trust, actor="import")
        if not result.entries:
            if result.rejected:
                return {"status": "rejected"}
            return {"status": "duplicate"}
        entry = result.entries[-1]
        original_status = str(item.get("status") or "").strip().lower()
        archived = original_status == "archived" or bool(item.get("archived"))
        if archived:
            service.archive(entry.id, True, actor="import")
        elif original_status == "superseded":
            try:
                service.store.update_entry(
                    entry.id,
                    actor="import",
                    status="superseded",
                    superseded_by=item.get("superseded_by"),
                    valid_to=item.get("valid_to"),
                )
            except Exception:  # noqa: BLE001 - 历史状态写不进去不影响已导入正文
                pass
        return {"status": "added", "archived": archived, "entry": entry}

    @staticmethod
    def _read_import_payload(path) -> dict:
        source = Path(path)
        try:
            payload = json.loads(source.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"无法读取记忆文件：{exc}") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("entries"), list):
            raise ValueError(
                "记忆文件格式无效：需要包含 entries 列表的 JSON 对象。")
        return payload

    def _import_payload(self, payload: dict) -> dict:
        """把已解析的导出内容写入当前记忆库；返回统计摘要（可后台线程调用）。"""
        existing = self._all_entries()
        existing_texts = {
            str(entry.get("text", "")).strip()
            for entry in existing
            if str(entry.get("text", "")).strip()
        }
        seen_imported: set[str] = set()
        summary = {
            "added": 0, "duplicates": 0, "invalid": 0, "rejected": 0, "archived": 0,
        }
        service = self._ensure_service()
        for item in payload["entries"]:
            if not isinstance(item, dict):
                summary["invalid"] += 1
                continue
            raw_text = item.get("text")
            if not isinstance(raw_text, str) or not raw_text.strip():
                summary["invalid"] += 1
                continue
            text = raw_text.strip()
            if text in existing_texts or text in seen_imported:
                summary["duplicates"] += 1
                continue
            if service is not None:
                try:
                    outcome = self._import_into_service(service, item, text)
                except Exception:  # noqa: BLE001
                    outcome = {"status": "rejected"}
                status = outcome.get("status")
                if status == "added":
                    summary["added"] += 1
                    if outcome.get("archived"):
                        summary["archived"] += 1
                    existing_texts.add(text)
                    seen_imported.add(text)
                elif status == "duplicate":
                    summary["duplicates"] += 1
                    seen_imported.add(text)
                else:
                    summary["rejected"] += 1
            else:
                source_type, trust = self._import_source_trust(item)
                layer = normalize_layer(item.get("layer"))
                if layer == "user" and trust != "user":
                    layer = "fact"
                legacy_source = "manual" if source_type == "manual" else source_type
                added = self.memory.add(text, source=legacy_source, layer=layer)
                if added is None:
                    summary["rejected"] += 1
                    continue
                entry, created = added
                if not created:
                    summary["duplicates"] += 1
                    seen_imported.add(text)
                    continue
                summary["added"] += 1
                existing_texts.add(text)
                seen_imported.add(text)
                if str(item.get("status") or "").lower() == "archived" or item.get("archived"):
                    self.memory.set_archived(entry["id"], True)
                    summary["archived"] += 1
        return summary

    @staticmethod
    def _import_summary_text(summary: dict) -> str:
        return (
            f"导入完成：新增 {summary['added']} 条，跳过重复 {summary['duplicates']} 条，"
            f"忽略无效 {summary['invalid']} 条，未通过校验 {summary['rejected']} 条")

    def _import_memory(self, path=None) -> dict | None:
        if path is None:
            chosen = self._ask_path(
                save=False, default_path=self._default_export_path())
            if not chosen:
                return None
            path = chosen
        try:
            payload = self._read_import_payload(path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导入失败", str(exc))
            return None
        summary = self._import_payload(payload)
        self.status_label.setText(self._import_summary_text(summary))
        self._reload()
        return summary

    def _start_import(self) -> None:
        """工具栏「导入…」：选文件后后台线程导入，完成经 Qt 信号回 GUI 线程刷新。"""
        if self._import_thread is not None and self._import_thread.is_alive():
            return
        chosen = self._ask_path(
            save=False, default_path=self._default_export_path())
        if not chosen:
            return
        self.import_btn.setEnabled(False)
        self.status_label.setText("正在导入…")
        self._import_thread = threading.Thread(
            target=self._import_worker,
            args=(chosen,),
            daemon=True,
            name="chat-memory-import",
        )
        self._import_thread.start()

    def _import_worker(self, path: str) -> None:
        try:
            payload = self._read_import_payload(path)
            summary = self._import_payload(payload)
            result: dict = {"summary": summary}
        except Exception as exc:  # noqa: BLE001 - 后台失败只回传友好文案
            message = str(exc)
            if not message.startswith(("无法读取", "记忆文件格式无效")):
                message = f"导入失败：{type(exc).__name__}"
            result = {"error": message}
        try:
            self.import_finished.emit(result)
        except Exception:  # noqa: BLE001 - 对话框已销毁
            pass

    def _on_import_finished(self, result: object) -> None:
        self._import_thread = None
        self.import_btn.setEnabled(True)
        if not isinstance(result, dict):
            self.status_label.setText("导入失败，请稍后再试。")
            return
        if result.get("error"):
            message = str(result["error"])
            self.status_label.setText(message)
            QMessageBox.warning(self, "导入失败", message)
            return
        summary = result.get("summary") or {}
        self.status_label.setText(self._import_summary_text(summary))
        self._reload()
