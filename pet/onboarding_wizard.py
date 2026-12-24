# -*- coding: utf-8 -*-
"""首次使用向导：欢迎 → 服务商与 API Key → 语音输入 → 语音合成 → 完成摘要。

产品口径（2026-12-19 用户确认）：
- 首次真实启动自动弹出；可跳过；设置页可调用 ``open_onboarding_wizard`` 重开。
- 先选服务商模板（DeepSeek 默认，另有 OpenAI 兼容与自定义），再填写 API Key、
  模型与地址；所有字段都可修改。
- 文字聊天只需要一个 LLM API Key；Key 走 ``pet.chat.models.SecretStore``（系统
  钥匙串），不写明文进 config.json；钥匙串不可用时与现有 AI 设置页同口径——仅保留
  在内存并明确提示，``Config._redacted_data`` 落盘仍剔除明文。
- 测试连接用临时草稿（不落盘）；失败时显示可读原因，允许「重试」「稍后配置」或
  「仍然保存」（明确提示稍后检查）。
- 「获取模型列表」用当前草稿（不落盘）调用 pet.chat.providers.fetch_model_list，
  复用共享的 pet.chat.model_list_dialog.ModelListDialog 点选填入模型；no-chat 变体禁用按钮。
- 语音拆成「语音输入（ASR）」与「语音合成（TTS）」两页：豆包云共用同一把钥匙串
  Key，本地组件按模块单独下载；语音合成页提醒到豆包控制台同时开通语音合成。
  向导同时补全麦克风/扬声器、语言、豆包音色、GPT-SoVITS 参考音频与文本、
  启用语音对话，并把已配置的 chat / voice_chat 模块写入 feature_activation。

本模块刻意只在函数内部懒导入 ``pet.chat``：no-chat 打包变体排除整个 ``pet.chat``，
顶层导入会让向导模块本身不可用；缺少聊天模块时向导仍可打开并优雅跳过模型配置。
Qt 导入在本模块内；宿主应懒 import 本模块（``pet/app.py`` 只在真实入口 main() 里
调度），避免启动/无 Qt 路径负担。
"""
from __future__ import annotations

from .onboarding_style import (
    ClickableCard,
    StepButton,
    StepConnector,
    WrappingLabel,
    make_icon,
    wizard_stylesheet,
)
from .ui_tokens import MOTION_PAGE_MS, animations_enabled, palette, system_dark

from realtime_voice_chat.language_options import (
    asr_language_hint,
    asr_language_options,
    resolve_language_option,
    tts_language_hint,
    tts_language_options,
)

import logging
import threading

from PySide6.QtCore import (
    QEasingCurve,
    QPropertyAnimation,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)


log = logging.getLogger(__name__)

#: 首次向导完成/跳过写入的版本号。0（默认）= 未看过，>=1 = 已处理。
ONBOARDING_VERSION = 1

#: 服务商模板数据在 pet/provider_templates.py（与设置页新建服务商共用；不依赖 pet.chat）。
from .provider_templates import (  # noqa: E402
    DEFAULT_CHAT_PATH,
    DEFAULT_TEMPLATE_ID,
    PROVIDER_TEMPLATES,
    TEMPLATES_BY_ID as _TEMPLATES_BY_ID,
)

#: 豆包云语音 Key 的钥匙串条目（与 ``pet.voice_chat.settings_page`` 同口径）
DOUBAO_KEY_REF = "voice_chat/doubao_key"
#: 豆包语音官网（获取 Key / 开通语音识别与语音合成服务）
DOUBAO_VOICE_URL = "https://www.volcengine.com/product/voice-tech"
VOICE_CHOICE_DOUBAO = "doubao"
VOICE_CHOICE_LOCAL = "local"
VOICE_CHOICE_LATER = "later"
VOICE_POLL_INTERVAL_MS = 100

#: 语音输入 / 语音合成页的初始语言选项（按后端完整集合见 language_options）
ASR_LANGUAGE_OPTIONS = asr_language_options("doubao_cloud")
TTS_LANGUAGE_OPTIONS = tts_language_options("doubao_cloud")
LOCAL_ASR_ENGINE_LABELS = {"qwen3": "Qwen3-ASR", "whisper": "faster-whisper"}

#: 页面索引（与 QStackedWidget 页序一一对应）
PAGE_WELCOME = 0
PAGE_PROVIDER = 1
PAGE_ASR = 2
PAGE_TTS = 3
PAGE_SUMMARY = 4

#: 顶部步骤条标题（与 stack 页序一一对应）。
STEP_TITLES = ("欢迎", "服务商与 API Key", "语音输入", "语音合成", "完成")

#: 服务商卡片标题与一句话说明（短文案，详细字段在下一步仍可改）。
_TEMPLATE_CARD_TITLE = {
    "deepseek": "DeepSeek",
    "openai": "OpenAI 兼容",
    "custom": "自定义",
}
_TEMPLATE_CARD_DESC = {
    "deepseek": "DeepSeek-V4.1-Flash（deepseek-flash）",
    "openai": "兼容 OpenAI 协议",
    "custom": "自填名称、地址与模型",
}


def _is_chat_module_missing(exc: BaseException) -> bool:
    name = str(getattr(exc, "name", "") or "")
    return name == "pet.chat" or name.startswith("pet.chat.")


def _load_chat_models():
    """懒加载 ``pet.chat.models``；no-chat 变体（缺少 pet.chat）返回 None。"""
    try:
        from .chat import models as chat_models
    except ModuleNotFoundError as exc:
        if _is_chat_module_missing(exc):
            return None
        raise
    return chat_models


def _secret_store_class():
    models = _load_chat_models()
    return None if models is None else getattr(models, "SecretStore", None)


def _resolve_test_connection():
    """懒解析 ``pet.chat.providers.test_connection``；缺少聊天模块返回 None。"""
    try:
        from .chat import providers as chat_providers
    except ModuleNotFoundError as exc:
        if _is_chat_module_missing(exc):
            return None
        raise
    return getattr(chat_providers, "test_connection", None)


def test_connection(provider, timeout: float = 10.0):
    """向导的测试连接入口（可在测试中 monkeypatch；内部懒委托真实实现）。"""
    resolver = _resolve_test_connection()
    if resolver is None:
        return False, "当前版本未包含 AI 对话模块，无法测试连接。"
    return resolver(provider, timeout=timeout)


def _resolve_fetch_model_list():
    """懒解析 pet.chat.providers.fetch_model_list 与拉取超时。

    缺少聊天模块（no-chat 变体）返回 (None, 10.0)；与 _resolve_test_connection
    同口径，避免顶层 import pet.chat。
    """
    try:
        from .chat import providers as chat_providers
    except ModuleNotFoundError as exc:
        if _is_chat_module_missing(exc):
            return None, 10.0
        raise
    fetch_models = getattr(chat_providers, "fetch_model_list", None)
    try:
        timeout = float(getattr(chat_providers, "MODELS_TIMEOUT", 10.0) or 10.0)
    except (TypeError, ValueError):
        timeout = 10.0
    return fetch_models, timeout


def _resolve_model_list_dialog_cls():
    """懒解析共享的模型列表选择对话框；缺少聊天模块返回 None。"""
    try:
        from .chat.model_list_dialog import ModelListDialog
    except ModuleNotFoundError as exc:
        if _is_chat_module_missing(exc):
            return None
        raise
    return ModelListDialog


def _safe_emit(obj, signal_name: str, *args) -> None:
    """从 worker 线程向 Qt 对象发信号的安全闸（对话框可能已被关闭销毁）。"""
    try:
        import shiboken6

        if shiboken6.isValid(obj):
            getattr(obj, signal_name).emit(*args)
    except RuntimeError:
        pass
    except Exception:
        pass


def _enable_height_for_width(widget) -> None:
    """让容器把内部换行标签的 heightForWidth 传给父布局（否则卡片只按 sizeHint 高分配）。"""
    policy = widget.sizePolicy()
    policy.setHeightForWidth(True)
    widget.setSizePolicy(policy)


def _input_devices() -> list[tuple[int, str]]:
    """麦克风设备清单；驱动异常返回空表（只剩「系统默认」）。"""
    try:
        from realtime_voice_chat.mic import MicSource

        return [(int(index), str(name)) for index, name in MicSource.devices()]
    except Exception:  # noqa: BLE001
        return []


def _output_devices() -> list[tuple[int, str]]:
    """扬声器设备清单；驱动异常返回空表（只剩「系统默认」）。"""
    try:
        from . import sound_winmm

        api = sound_winmm.default_api()
        if api is None:
            return []
        return [(int(index), str(name)) for index, name in api.output_devices()]
    except Exception:  # noqa: BLE001
        return []


def _doubao_voice_options() -> tuple[tuple[str, str], ...]:
    """豆包 2.0 常用音色（来自 TTS provider 注册表；不可用时为空）。"""
    try:
        from .tts.doubao import VOICE_OPTIONS

        return tuple((str(value), str(label)) for value, label in VOICE_OPTIONS)
    except Exception:  # noqa: BLE001
        return ()


def _pack_kind(manifest) -> str:
    """语音组件属于语音输入（asr）还是语音合成（tts）。"""
    kind = str(getattr(manifest, "kind", "") or "").strip().lower()
    if kind in ("asr", "tts"):
        return kind
    pid = str(getattr(manifest, "id", "") or "").strip().lower()
    if pid.startswith("tts") or "sovits" in pid:
        return "tts"
    return "asr"


def _as_int(value, default: int = -1) -> int:
    if value is None or isinstance(value, bool) or value == "":
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _safe_get(config, key: str, default=None):
    try:
        return config.get(key, default)
    except Exception:  # noqa: BLE001
        return default


def should_show_onboarding(config) -> bool:
    """配置是否尚未完成首次向导（onboarding_version < 1）。

    只读 config，不触发 Qt 导入；脏值按 0（未完成）处理，保证新装/清空配置会弹。
    """
    if config is None:
        return False
    try:
        raw = config.get("onboarding_version", 0)
    except Exception:
        return False
    try:
        version = int(float(raw))
    except (TypeError, ValueError, OverflowError):
        version = 0
    return version < ONBOARDING_VERSION


class OnboardingWizard(QDialog):
    """首次使用向导对话框（五页：欢迎/服务商与 API Key/语音输入/语音合成/摘要）。"""

    test_done = Signal(bool, str)

    def __init__(self, config, parent=None, *, secret_store_cls=None, test_connection_fn=None,
                 recommend_plan_fn=None, voice_job_factory=None):
        super().__init__(parent)
        self.config = config
        self._secret_store_cls = secret_store_cls
        self._test_connection_fn = test_connection_fn
        self._recommend_plan_fn = recommend_plan_fn
        self._voice_job_factory = voice_job_factory
        self._chat_path = DEFAULT_CHAT_PATH
        self._test_thread: threading.Thread | None = None
        self._model_dialog = None
        self._test_failed = False
        self._last_test_error = ""
        self._keyring_warning = ""
        self._save_warning = ""
        self._models_unavailable = _load_chat_models() is None
        self._chat_summary_lines: list[str] = []
        self._voice_summary_lines: list[str] = []
        self._voice_plan: dict | None = None
        self._voice_pages_initialized = False
        self._voice_busy = False
        self._voice_busy_stage = ""
        self._close_confirmed = False
        self._voice_jobs_remaining = []
        self._voice_job = None
        self._voice_installed_titles: list[str] = []
        self._voice_config_updates: dict = {}
        self._voice_last_error = ""
        self._voice_pack_timer: QTimer | None = None
        self._asr_installed = False
        self._tts_installed = False
        self._asr_installed_titles: list[str] = []
        self._tts_installed_titles: list[str] = []
        self._asr_config_updates: dict = {}
        self._tts_config_updates: dict = {}
        self._asr_failed_note = ""
        self._tts_failed_note = ""
        self._voice_keyring_warning = ""
        self._syncing_voice_key = False
        self._download_texts = {
            "asr": "下载本地识别组件",
            "tts": "下载本地合成组件",
        }
        self._download_ready = {"asr": False, "tts": False}
        # 重开向导（已完成过）沿用已有开关；首次向导默认勾选「配好后启用语音对话」。
        # 必须在保存模型配置写入 onboarding_version=1 之前记录。
        self._was_onboarded = not should_show_onboarding(config)
        self.completed = False
        self.skipped = False
        self.handled = False

        self.setObjectName("onboardingWizard")
        self.setWindowTitle("首次使用向导")
        self.setModal(True)
        self.setMinimumWidth(680)
        self.test_done.connect(self._on_test_done)

        self._dark_theme = system_dark()
        self._palette = palette(self._dark_theme)
        self.setStyleSheet(wizard_stylesheet(self._dark_theme))
        self._page_animation: QPropertyAnimation | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._stepper_widget = QWidget(self)
        self._stepper_widget.setObjectName("onboardingStepper")
        stepper_layout = QHBoxLayout(self._stepper_widget)
        stepper_layout.setContentsMargins(28, 20, 28, 8)
        stepper_layout.setSpacing(0)
        self._step_buttons: list[StepButton] = []
        self._step_connectors: list[StepConnector] = []
        for i, step_title in enumerate(STEP_TITLES):
            step = StepButton(i, step_title, self._stepper_widget)
            step.clicked.connect(self._on_step_clicked)
            self._step_buttons.append(step)
            stepper_layout.addWidget(step)
            if i < len(STEP_TITLES) - 1:
                connector = StepConnector(
                    self._palette["border"], self._palette["accent"], self._stepper_widget)
                self._step_connectors.append(connector)
                stepper_layout.addWidget(connector, 1)
        root.addWidget(self._stepper_widget)

        self.stack = QStackedWidget(self)
        self.stack.setObjectName("onboardingStack")
        root.addWidget(self.stack, 1)

        self.welcome_page = self._build_welcome_page()
        self.provider_page = self._build_provider_page()
        self.template_page = self.provider_page  # 兼容旧属性名：服务商与 API Key 已合并为同一页
        self.asr_page = self._build_asr_page()
        self.tts_page = self._build_tts_page()
        self.summary_page = self._build_summary_page()
        for page in (self.welcome_page, self.provider_page,
                     self.asr_page, self.tts_page, self.summary_page):
            self.stack.addWidget(page)
        self.stack.currentChanged.connect(self._on_page_changed)

        self._footer_widget = QFrame(self)
        self._footer_widget.setObjectName("onboardingFooter")
        footer = QHBoxLayout(self._footer_widget)
        footer.setContentsMargins(28, 12, 28, 16)
        footer.setSpacing(8)
        self.skip_button = QPushButton("跳过", self._footer_widget)
        self.skip_button.setObjectName("onboardingSkipButton")
        self.skip_note = QLabel("可在 设置 → 更新 重开", self._footer_widget)
        self.skip_note.setObjectName("onboardingStepHint")
        self.back_button = QPushButton("上一步", self._footer_widget)
        self.back_button.setObjectName("onboardingBackButton")
        self.next_button = QPushButton("下一步", self._footer_widget)
        self.next_button.setObjectName("onboardingNextButton")
        self.finish_button = QPushButton("完成", self._footer_widget)
        self.finish_button.setObjectName("onboardingFinishButton")
        self.next_button.setDefault(True)
        footer.addWidget(self.skip_button)
        footer.addWidget(self.skip_note)
        footer.addStretch(1)
        footer.addWidget(self.back_button)
        footer.addWidget(self.next_button)
        footer.addWidget(self.finish_button)
        root.addWidget(self._footer_widget)

        self.skip_button.clicked.connect(self._skip)
        self.back_button.clicked.connect(self._go_back)
        self.next_button.clicked.connect(self._go_next)
        self.finish_button.clicked.connect(self.accept)
        self.template_combo.currentIndexChanged.connect(self._on_template_changed)

        self._apply_template(DEFAULT_TEMPLATE_ID)
        self.stack.setCurrentIndex(0)
        if self._models_unavailable:
            self.chat_unavailable_label.setVisible(True)
            self.test_button.setEnabled(False)
            self.fetch_models_button.setEnabled(False)
        self._sync_stepper(animate=False)
        self._update_navigation()

    # ------------------------------------------------------------ 页面构建
    def _build_welcome_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("onboardingWelcomePage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 10, 32, 18)
        layout.setSpacing(12)
        title = QLabel("欢迎使用桌宠", page)
        title.setObjectName("onboardingTitle")
        layout.addWidget(title)
        layout.addSpacing(6)

        tiles = QHBoxLayout()
        tiles.setSpacing(12)
        accent = self._palette["accent"]
        for kind, tile_title in (
            ("box", "选择服务商"),
            ("key", "填写 API Key"),
            ("mic", "可选语音"),
        ):
            tile = QFrame(page)
            tile.setObjectName("onboardingTile")
            _enable_height_for_width(tile)
            tile_layout = QVBoxLayout(tile)
            tile_layout.setContentsMargins(14, 14, 14, 14)
            tile_layout.setSpacing(6)
            icon = QLabel(tile)
            icon.setObjectName("onboardingTileIcon")
            icon.setFixedSize(36, 36)
            icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            icon.setPixmap(make_icon(kind, accent, 18).pixmap(18, 18))
            name = QLabel(tile_title, tile)
            name.setObjectName("onboardingTileTitle")
            tile_layout.addWidget(icon, 0, Qt.AlignmentFlag.AlignLeft)
            tile_layout.addWidget(name)
            tiles.addWidget(tile, 1)
        layout.addLayout(tiles)

        layout.addStretch(1)
        return page
    def _make_form_label(self, text: str, parent: QWidget) -> QLabel:
        label = QLabel(text, parent)
        label.setObjectName("onboardingFieldLabel")
        return label

    def _build_provider_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("onboardingProviderPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 10, 32, 18)
        layout.setSpacing(8)
        title = QLabel("配置模型服务", page)
        title.setObjectName("onboardingTitle")
        self.provider_hint_label = WrappingLabel("Key 只存本机钥匙串。", page)
        self.provider_hint_label.setObjectName("onboardingSubtitle")
        self.provider_hint_label.setWordWrap(True)
        self.chat_unavailable_label = WrappingLabel(
            "当前版本未包含 AI 对话模块，可跳过，稍后在设置中配置。",
            page,
        )
        self.chat_unavailable_label.setObjectName("onboardingChatUnavailable")
        self.chat_unavailable_label.setWordWrap(True)
        self.chat_unavailable_label.setVisible(False)

        self.template_combo = QComboBox(page)
        self.template_combo.setObjectName("onboardingTemplateCombo")
        for template in PROVIDER_TEMPLATES:
            self.template_combo.addItem(template["label"], template["id"])
        self.template_combo.hide()
        self.template_desc_label = QLabel(page)
        self.template_desc_label.setObjectName("onboardingTemplateDescription")
        self.template_desc_label.setWordWrap(True)
        self.template_desc_label.hide()

        cards_widget = QWidget(page)
        cards_widget.setObjectName("onboardingTemplateCards")
        _enable_height_for_width(cards_widget)
        cards = QHBoxLayout(cards_widget)
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(12)
        self._template_cards: dict[str, QPushButton] = {}
        for template in PROVIDER_TEMPLATES:
            tpl_id = str(template["id"])
            card_title = _TEMPLATE_CARD_TITLE.get(tpl_id, str(template["label"]))
            card_desc = _TEMPLATE_CARD_DESC.get(tpl_id, str(template["description"]))
            card = QPushButton(cards_widget)
            card.setObjectName("onboardingTemplateCard")
            _enable_height_for_width(card)
            card.setCheckable(True)
            card.setAutoExclusive(True)
            card.setCursor(Qt.CursorShape.PointingHandCursor)
            card.setMinimumHeight(78)
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(12, 10, 12, 10)
            card_layout.setSpacing(3)
            header = QHBoxLayout()
            header.setSpacing(8)
            name = QLabel(card_title, card)
            name.setObjectName("onboardingTemplateTitle")
            header.addWidget(name)
            transparent = [name]
            if "推荐" in str(template["label"]) or tpl_id == DEFAULT_TEMPLATE_ID:
                badge = QLabel("推荐", card)
                badge.setObjectName("onboardingBadge")
                header.addWidget(badge)
                transparent.append(badge)
            header.addStretch(1)
            desc = WrappingLabel(card_desc, card)
            desc.setObjectName("onboardingTemplateDesc")
            transparent.append(desc)
            for child in transparent:
                child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            card_layout.addLayout(header)
            card_layout.addWidget(desc)
            card.clicked.connect(lambda _checked=False, tid=tpl_id: self._on_template_card_clicked(tid))
            cards.addWidget(card, 1)
            self._template_cards[tpl_id] = card

        form_card = QFrame(page)
        form_card.setObjectName("onboardingCard")
        form = QFormLayout(form_card)
        form.setContentsMargins(16, 12, 16, 12)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

        self.name_edit = QLineEdit(form_card)
        self.name_edit.setObjectName("onboardingProviderName")
        self.url_edit = QLineEdit(form_card)
        self.url_edit.setObjectName("onboardingProviderUrl")
        self.url_edit.setPlaceholderText("例如 https://api.deepseek.com")
        self.model_edit = QLineEdit(form_card)
        self.model_edit.setObjectName("onboardingProviderModel")
        self.model_edit.setPlaceholderText("例如 deepseek-flash")
        self.fetch_models_button = QPushButton("获取模型列表", form_card)
        self.fetch_models_button.setObjectName("onboardingFetchModelsButton")
        self.fetch_models_button.setAccessibleName("获取对话模型列表")
        self.fetch_models_button.setToolTip("用当前 API 地址与 Key 获取可用模型，点选后填入")
        self.fetch_models_button.clicked.connect(self._open_model_list_dialog)
        self.model_box = QWidget(form_card)
        model_box_layout = QHBoxLayout(self.model_box)
        model_box_layout.setContentsMargins(0, 0, 0, 0)
        model_box_layout.setSpacing(8)
        model_box_layout.addWidget(self.model_edit, 1)
        model_box_layout.addWidget(self.fetch_models_button)

        self.api_key_edit = QLineEdit(form_card)
        self.api_key_edit.setObjectName("onboardingApiKey")
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("留空表示保留已保存的 Key")
        self.api_key_visible_button = QPushButton(form_card)
        self.api_key_visible_button.setObjectName("onboardingEyeButton")
        self.api_key_visible_button.setCheckable(True)
        self.api_key_visible_button.setFixedSize(32, 32)
        self.api_key_visible_button.setIcon(make_icon("eye", self._palette["text_2"], 16))
        self.api_key_visible_button.setIconSize(QSize(16, 16))
        self.api_key_visible_button.setToolTip("显示 / 隐藏 API Key")
        self.api_key_visible_button.setAccessibleName("显示或隐藏 API Key")
        self.api_key_visible_button.clicked.connect(self._toggle_api_key_visibility)
        key_row = QWidget(form_card)
        key_layout = QHBoxLayout(key_row)
        key_layout.setContentsMargins(0, 0, 0, 0)
        key_layout.setSpacing(8)
        key_layout.addWidget(self.api_key_edit, 1)
        key_layout.addWidget(self.api_key_visible_button)

        form.addRow(self._make_form_label("服务商名称", form_card), self.name_edit)
        form.addRow(self._make_form_label("API 地址", form_card), self.url_edit)
        form.addRow(self._make_form_label("模型", form_card), self.model_box)
        form.addRow(self._make_form_label("API Key", form_card), key_row)

        test_row = QHBoxLayout()
        test_row.setSpacing(10)
        self.test_button = QPushButton("测试连接", page)
        self.test_button.setObjectName("onboardingTestButton")
        self.test_result_label = WrappingLabel("未测试", page)
        self.test_result_label.setObjectName("onboardingTestResult")
        self.test_result_label.setWordWrap(True)
        self.test_result_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.test_result = self.test_result_label
        self.result_label = self.test_result_label
        test_row.addWidget(self.test_button)
        test_row.addWidget(self.test_result_label, 1)

        self.warning_box = QWidget(page)
        self.warning_box.setObjectName("onboardingWarningBox")
        warning_layout = QVBoxLayout(self.warning_box)
        warning_layout.setContentsMargins(0, 0, 0, 0)
        warning_layout.setSpacing(6)
        self.warning_label = WrappingLabel(self.warning_box)
        self.warning_label.setObjectName("onboardingWarningLabel")
        self.warning_label.setWordWrap(True)
        warning_buttons = QHBoxLayout()
        warning_buttons.setSpacing(8)
        self.retry_button = QPushButton("重试", self.warning_box)
        self.retry_button.setObjectName("onboardingRetryButton")
        self.later_button = QPushButton("稍后配置", self.warning_box)
        self.later_button.setObjectName("onboardingLaterButton")
        warning_buttons.addWidget(self.retry_button)
        warning_buttons.addWidget(self.later_button)
        warning_buttons.addStretch(1)
        warning_layout.addWidget(self.warning_label)
        warning_layout.addLayout(warning_buttons)
        self.warning_box.setHidden(True)
        self.retry_button.setVisible(False)
        self.later_button.setVisible(False)

        layout.addWidget(title)
        layout.addWidget(self.provider_hint_label)
        layout.addWidget(self.chat_unavailable_label)
        layout.addWidget(cards_widget)
        layout.addWidget(form_card)
        layout.addLayout(test_row)
        layout.addWidget(self.warning_box)
        layout.addStretch(1)

        self.test_button.clicked.connect(self._start_test)
        self.retry_button.clicked.connect(self._start_test)
        self.later_button.clicked.connect(self._skip)
        return page
    # ------------------------------------------------------------ 对话框高度适配
    def _page_content(self, stack_widget):
        """页内容本体：被滚动区包裹时取内层页，测试与布局量测都用同一口径。"""
        if isinstance(stack_widget, QScrollArea):
            return stack_widget.widget()
        return stack_widget

    def _wrap_pages_in_scroll_areas(self, page_heights: dict) -> None:
        """屏幕装不下时把各页包进滚动区：窗口按屏幕收缩，页内控件仍完整可达。"""
        current = self.stack.currentIndex()
        for index in range(self.stack.count()):
            existing = self.stack.widget(index)
            if isinstance(existing, QScrollArea):
                page = existing.widget()
                if page is not None and id(page) in page_heights:
                    page.setMinimumHeight(max(1, int(page_heights[id(page)])))
                continue
            page = existing
            if page is None:
                continue
            self.stack.removeWidget(page)
            scroll = QScrollArea(self.stack)
            scroll.setObjectName("onboardingPageScroll")
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            scroll.setMinimumHeight(0)
            scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            scroll.setStyleSheet(
                "QScrollArea#onboardingPageScroll { background: transparent; border: none; }"
                "QScrollArea#onboardingPageScroll > QWidget > QWidget { background: transparent; }")
            if id(page) in page_heights:
                page.setMinimumHeight(max(1, int(page_heights[id(page)])))
            scroll.setWidget(page)
            self.stack.insertWidget(index, scroll)
        if self.stack.currentIndex() != current:
            self.stack.setCurrentIndex(current)

    def _fit_dialog_to_pages(self) -> None:
        """按各页内容（含自动换行高度）计算所需高度；屏幕装不下时收缩为可滚动窗口。"""
        if getattr(self, "_fit_in_progress", False):
            return
        root = self.layout()
        if root is None:
            return
        self._fit_in_progress = True
        try:
            margins = root.contentsMargins()
            screen = self.screen() or QApplication.primaryScreen()
            available = screen.availableGeometry() if screen is not None else None
            max_w = int(available.width() * 0.92) if available is not None else 0
            max_h = int(available.height() * 0.92) if available is not None else 0
            if available is not None:
                inner_min_w = min(int(self.minimumWidth()), max(420, int(available.width() * 0.9)))
                if self.minimumWidth() > inner_min_w:
                    self.setMinimumWidth(inner_min_w)
            width = max(int(self.width()), int(self.minimumWidth()), 600)
            if max_w > 0:
                width = min(width, max(max_w, int(self.minimumWidth())))
            content_width = max(1, width - margins.left() - margins.right())
            max_page_h = 0
            page_heights: dict[int, int] = {}
            for index in range(self.stack.count()):
                page = self._page_content(self.stack.widget(index))
                if page is None:
                    continue
                page_layout = page.layout()
                page_h = -1
                if page_layout is not None:
                    try:
                        if page_layout.hasHeightForWidth():
                            page_h = page_layout.heightForWidth(content_width)
                    except Exception:  # noqa: BLE001 - 高度估算失败按 sizeHint 兜底
                        page_h = -1
                    if not page_h or page_h <= 0:
                        page_h = page_layout.sizeHint().height()
                if not page_h or page_h <= 0:
                    page_h = page.sizeHint().height()
                page_h = int(page_h)
                page_heights[id(page)] = page_h
                max_page_h = max(max_page_h, page_h)
            chrome_h = 0
            stepper = getattr(self, "_stepper_widget", None)
            if stepper is not None:
                chrome_h += int(stepper.sizeHint().height())
            footer = getattr(self, "_footer_widget", None)
            if footer is not None:
                chrome_h += int(footer.sizeHint().height())
            if not chrome_h:
                for button in (self.skip_button, self.back_button,
                               self.next_button, self.finish_button):
                    try:
                        chrome_h = max(chrome_h, int(button.sizeHint().height()))
                    except Exception:  # noqa: BLE001
                        pass
                chrome_h += 40
            needed = (margins.top() + margins.bottom() + max_page_h
                      + chrome_h + 8)
            if max_h > 0 and needed > max_h:
                self._wrap_pages_in_scroll_areas(page_heights)
                chrome_total = margins.top() + margins.bottom() + chrome_h + 8
                stack_budget = max(160, max_h - chrome_total)
                if self.stack.minimumHeight() != min(max_page_h, stack_budget):
                    self.stack.setMinimumHeight(min(max_page_h, stack_budget))
                if self.minimumHeight() != max_h:
                    self.setMinimumHeight(max_h)
                self.resize(width, max_h)
                return
            if self.stack.minimumHeight() != max_page_h:
                self.stack.setMinimumHeight(max_page_h)
            if self.minimumHeight() != needed:
                self.setMinimumHeight(needed)
            if width != self.width():
                self.resize(width, max(self.height(), needed))
            elif self.height() < needed:
                self.resize(self.width(), needed)
        finally:
            self._fit_in_progress = False
    def _schedule_fit(self) -> None:
        QTimer.singleShot(0, self._fit_dialog_to_pages)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self._schedule_fit()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        width = event.size().width() if event is not None else self.width()
        last = getattr(self, "_last_fit_width", None)
        if last != width:
            self._last_fit_width = width
            self._schedule_fit()

    def _make_small_label(self, text: str, parent) -> QLabel:
        label = QLabel(text, parent)
        label.setObjectName("settingHint")
        return label

    def _make_voice_link(self, parent, text: str) -> QLabel:
        link = QLabel(parent)
        color = self._palette["accent"]
        link.setText(
            f'<a style="color: {color}; text-decoration: none;" '
            f'href="{DOUBAO_VOICE_URL}">{text}</a>')
        link.setObjectName("onboardingVoiceDoubaoLink")
        link.setOpenExternalLinks(True)
        link.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        link.setAccessibleName(text.replace("↗", "").strip())
        return link

    def _make_voice_card(self, page, *, icon_kind, title, desc, radio_object_name,
                         box_object_name, accessible_name):
        accent = self._palette["accent"]
        card = ClickableCard(page)
        card.setObjectName("onboardingVoiceCard")
        card.setProperty("selected", False)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 10, 14, 12)
        card_layout.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(8)
        icon = QLabel(card)
        icon.setPixmap(make_icon(icon_kind, accent, 18).pixmap(18, 18))
        icon.setFixedSize(18, 18)
        title_label = QLabel(title, card)
        title_label.setObjectName("onboardingVoiceCardTitle")
        badge = QLabel("推荐", card)
        badge.setObjectName("onboardingBadge")
        badge.setVisible(False)
        radio = QRadioButton(card)
        radio.setObjectName(radio_object_name)
        radio.setAccessibleName(accessible_name)
        head.addWidget(icon)
        head.addWidget(title_label)
        head.addWidget(badge)
        head.addStretch(1)
        head.addWidget(radio)
        desc_label = QLabel(desc, card)
        desc_label.setObjectName("onboardingVoiceCardDesc")
        box = QWidget(card)
        box.setObjectName(box_object_name)
        box.setVisible(False)
        _enable_height_for_width(box)
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(0, 2, 0, 0)
        box_layout.setSpacing(5)
        card_layout.addLayout(head)
        card_layout.addWidget(desc_label)
        card_layout.addWidget(box)
        card_layout.addStretch(1)
        return card, radio, badge, box, box_layout

    def _make_voice_feedback(self, page, stage: str):
        warning = WrappingLabel("", page)
        warning.setObjectName("onboardingVoiceWarning")
        warning.setWordWrap(True)
        warning.setProperty("tone", "err")
        warning.setVisible(False)
        buttons_layout = QHBoxLayout()
        buttons_layout.setSpacing(8)
        retry = QPushButton("重试下载", page)
        retry.setObjectName("onboardingVoiceRetry")
        continue_button = QPushButton("仅保存选择，稍后下载", page)
        continue_button.setObjectName("onboardingVoiceContinue")
        cancel = QPushButton("取消下载", page)
        cancel.setObjectName("onboardingVoiceCancel")
        for button in (retry, continue_button, cancel):
            button.setVisible(False)
        retry.clicked.connect(lambda: self._on_voice_retry_clicked(stage))
        continue_button.clicked.connect(lambda: self._on_voice_continue_clicked(stage))
        cancel.clicked.connect(lambda: self._on_voice_cancel_clicked(stage))
        buttons_layout.addWidget(retry)
        buttons_layout.addWidget(continue_button)
        buttons_layout.addWidget(cancel)
        buttons_layout.addStretch(1)
        return warning, retry, continue_button, cancel, buttons_layout

    def _build_asr_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("onboardingAsrPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 8, 32, 12)
        layout.setSpacing(6)
        title = QLabel("语音输入", page)
        title.setObjectName("onboardingTitle")
        self._asr_radio_group = QButtonGroup(self)
        self._asr_radio_group.setExclusive(True)
        cards_widget = QWidget(page)
        cards_widget.setObjectName("onboardingVoiceCards")
        _enable_height_for_width(cards_widget)
        cards = QHBoxLayout(cards_widget)
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(12)

        (self.asr_doubao_card, self.asr_doubao_radio, self.asr_doubao_badge,
         self.asr_doubao_box, doubao_box_layout) = self._make_voice_card(
            page, icon_kind="cloud", title="豆包云识别",
            desc="需联网",
            radio_object_name="onboardingAsrDoubaoRadio",
            box_object_name="onboardingAsrDoubaoBox",
            accessible_name="豆包云识别")
        self.asr_doubao_key_edit = QLineEdit(self.asr_doubao_box)
        self.asr_doubao_key_edit.setObjectName("onboardingAsrDoubaoKey")
        self.asr_doubao_key_edit.setAccessibleName("豆包语音 Key（语音输入）")
        self.asr_doubao_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.asr_doubao_key_edit.setPlaceholderText("填写豆包语音 Key")
        self.asr_doubao_key_edit.textChanged.connect(
            lambda text: self._on_doubao_key_changed("asr", text))
        self.asr_doubao_hint = WrappingLabel(
            "与语音合成共用，只存本机钥匙串。", self.asr_doubao_box)
        self.asr_doubao_hint.setObjectName("settingHint")
        self.asr_doubao_hint.setWordWrap(True)
        self.asr_doubao_link = self._make_voice_link(
            self.asr_doubao_box, "去豆包语音官网获取 Key ↗")
        doubao_box_layout.addWidget(self.asr_doubao_key_edit)
        doubao_box_layout.addWidget(self.asr_doubao_hint)
        doubao_box_layout.addWidget(self.asr_doubao_link)

        (self.asr_local_card, self.asr_local_radio, self.asr_local_badge,
         self.asr_local_box, asr_local_layout) = self._make_voice_card(
            page, icon_kind="download", title="本地识别",
            desc="离线可用",
            radio_object_name="onboardingAsrLocalRadio",
            box_object_name="onboardingAsrLocalBox",
            accessible_name="本地识别")
        self.asr_local_detail_label = WrappingLabel(self.asr_local_box)
        self.asr_local_detail_label.setObjectName("onboardingVoiceLocalDetail")
        self.asr_local_detail_label.setWordWrap(True)
        self.asr_download_button = QPushButton("下载本地识别组件", self.asr_local_box)
        self.asr_download_button.setObjectName("onboardingVoiceDownloadButton")
        self.asr_download_button.setAccessibleName("下载本地识别组件")
        self.asr_download_button.setToolTip("下载并安装；点击即表示同意许可协议")
        self.asr_download_button.clicked.connect(
            lambda: self._on_voice_download_clicked("asr"))
        self.asr_progress_bar = QProgressBar(self.asr_local_box)
        self.asr_progress_bar.setObjectName("onboardingVoiceProgressBar")
        self.asr_progress_bar.setRange(0, 100)
        self.asr_progress_bar.setVisible(False)
        self.asr_progress_label = QLabel("", self.asr_local_box)
        self.asr_progress_label.setObjectName("onboardingVoiceProgressText")
        self.asr_progress_label.setVisible(False)
        asr_local_layout.addWidget(self.asr_local_detail_label)
        asr_local_layout.addWidget(
            self.asr_download_button, 0, Qt.AlignmentFlag.AlignLeft)
        asr_local_layout.addWidget(self.asr_progress_bar)
        asr_local_layout.addWidget(self.asr_progress_label)

        self._asr_radio_group.addButton(self.asr_doubao_radio)
        self._asr_radio_group.addButton(self.asr_local_radio)
        cards.addWidget(self.asr_doubao_card, 1)
        cards.addWidget(self.asr_local_card, 1)

        self.asr_later_radio = QRadioButton("稍后配置", page)
        self.asr_later_radio.setObjectName("onboardingVoiceLaterRadio")
        self.asr_later_radio.setToolTip(
            "先保留当前语音输入设置，稍后在 设置 → 模型与 API 修改")
        self._asr_radio_group.addButton(self.asr_later_radio)
        later_row = QHBoxLayout()
        later_row.setContentsMargins(0, 2, 0, 0)
        later_row.addWidget(self.asr_later_radio)
        later_row.addStretch(1)

        asr_options = QFrame(page)
        asr_options.setObjectName("onboardingCard")
        _enable_height_for_width(asr_options)
        asr_options_layout = QHBoxLayout(asr_options)
        asr_options_layout.setContentsMargins(14, 8, 14, 8)
        asr_options_layout.setSpacing(8)
        self.asr_input_device_combo = QComboBox(asr_options)
        self.asr_input_device_combo.setObjectName("onboardingAsrInputDevice")
        self.asr_input_device_combo.setAccessibleName("麦克风")
        self.asr_language_combo = QComboBox(asr_options)
        self.asr_language_combo.setObjectName("onboardingAsrLanguage")
        self.asr_language_combo.setAccessibleName("识别语言")
        for key, label in ASR_LANGUAGE_OPTIONS:
            self.asr_language_combo.addItem(label, key)
        asr_options_layout.addWidget(self._make_form_label("麦克风", asr_options))
        asr_options_layout.addWidget(self.asr_input_device_combo, 3)
        asr_options_layout.addSpacing(6)
        asr_options_layout.addWidget(self._make_form_label("识别语言", asr_options))
        asr_options_layout.addWidget(self.asr_language_combo, 2)

        (self.asr_warning_label, self.asr_retry_button,
         self.asr_continue_button, self.asr_cancel_button,
         asr_warn_layout) = self._make_voice_feedback(page, "asr")

        layout.addWidget(title)
        layout.addSpacing(2)
        layout.addWidget(cards_widget)
        layout.addLayout(later_row)
        layout.addWidget(asr_options)
        layout.addWidget(self.asr_warning_label)
        layout.addLayout(asr_warn_layout)
        layout.addStretch(1)

        self.asr_doubao_card.clicked.connect(
            lambda: self._select_voice_radio(self.asr_doubao_radio))
        self.asr_local_card.clicked.connect(
            lambda: self._select_voice_radio(self.asr_local_radio))
        for radio in (self.asr_doubao_radio, self.asr_local_radio, self.asr_later_radio):
            radio.toggled.connect(self._on_asr_choice_changed)
        return page

    def _build_tts_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("onboardingTtsPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 8, 32, 12)
        layout.setSpacing(5)
        title = QLabel("语音合成", page)
        title.setObjectName("onboardingTitle")
        self._tts_radio_group = QButtonGroup(self)
        self._tts_radio_group.setExclusive(True)
        cards_widget = QWidget(page)
        cards_widget.setObjectName("onboardingVoiceCards")
        _enable_height_for_width(cards_widget)
        cards = QHBoxLayout(cards_widget)
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(12)

        (self.tts_doubao_card, self.tts_doubao_radio, self.tts_doubao_badge,
         self.tts_doubao_box, doubao_box_layout) = self._make_voice_card(
            page, icon_kind="speaker", title="豆包云合成",
            desc="与识别共用 Key",
            radio_object_name="onboardingTtsDoubaoRadio",
            box_object_name="onboardingTtsDoubaoBox",
            accessible_name="豆包云合成")
        self.tts_key_status_label = WrappingLabel("", self.tts_doubao_box)
        self.tts_key_status_label.setObjectName("onboardingVoiceKeyStatus")
        self.tts_key_status_label.setWordWrap(True)
        self.tts_key_status_label.setVisible(False)
        self.tts_doubao_key_edit = QLineEdit(self.tts_doubao_box)
        self.tts_doubao_key_edit.setObjectName("onboardingTtsDoubaoKey")
        self.tts_doubao_key_edit.setAccessibleName("豆包语音 Key（语音合成）")
        self.tts_doubao_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.tts_doubao_key_edit.setPlaceholderText(
            "填写豆包语音 Key（与语音输入共用）")
        self.tts_doubao_key_edit.textChanged.connect(
            lambda text: self._on_doubao_key_changed("tts", text))
        self.tts_doubao_notice = WrappingLabel("", self.tts_doubao_box)
        self.tts_doubao_notice.setObjectName("onboardingVoiceNotice")
        self.tts_doubao_notice.setWordWrap(True)
        self.tts_doubao_link = self._make_voice_link(
            self.tts_doubao_box, "打开豆包语音控制台 ↗")
        voice_label = self._make_small_label("豆包音色", self.tts_doubao_box)
        self.tts_voice_combo = QComboBox(self.tts_doubao_box)
        self.tts_voice_combo.setObjectName("onboardingTtsVoice")
        self.tts_voice_combo.setAccessibleName("豆包音色")
        self.tts_voice_combo.addItem("默认音色", "")
        doubao_box_layout.addWidget(self.tts_key_status_label)
        doubao_box_layout.addWidget(self.tts_doubao_key_edit)
        doubao_box_layout.addWidget(self.tts_doubao_notice)
        doubao_box_layout.addWidget(self.tts_doubao_link)
        doubao_box_layout.addWidget(voice_label)
        doubao_box_layout.addWidget(self.tts_voice_combo)

        (self.tts_local_card, self.tts_local_radio, self.tts_local_badge,
         self.tts_local_box, tts_local_layout) = self._make_voice_card(
            page, icon_kind="speaker", title="本地合成",
            desc="GPT-SoVITS · 离线",
            radio_object_name="onboardingTtsLocalRadio",
            box_object_name="onboardingTtsLocalBox",
            accessible_name="本地合成")
        self.tts_local_detail_label = WrappingLabel(self.tts_local_box)
        self.tts_local_detail_label.setObjectName("onboardingVoiceLocalDetail")
        self.tts_local_detail_label.setWordWrap(True)
        self.tts_download_button = QPushButton("下载本地合成组件", self.tts_local_box)
        self.tts_download_button.setObjectName("onboardingVoiceDownloadButton")
        self.tts_download_button.setAccessibleName("下载本地合成组件")
        self.tts_download_button.setToolTip("下载并安装；点击即表示同意许可协议")
        self.tts_download_button.clicked.connect(
            lambda: self._on_voice_download_clicked("tts"))
        self.tts_progress_bar = QProgressBar(self.tts_local_box)
        self.tts_progress_bar.setObjectName("onboardingVoiceProgressBar")
        self.tts_progress_bar.setRange(0, 100)
        self.tts_progress_bar.setVisible(False)
        self.tts_progress_label = QLabel("", self.tts_local_box)
        self.tts_progress_label.setObjectName("onboardingVoiceProgressText")
        self.tts_progress_label.setVisible(False)
        ref_audio_label = self._make_small_label(
            "参考音频（3–10 秒清晰人声）", self.tts_local_box)
        self.tts_ref_audio_edit = QLineEdit(self.tts_local_box)
        self.tts_ref_audio_edit.setObjectName("onboardingTtsRefAudio")
        self.tts_ref_audio_edit.setAccessibleName("参考音频路径")
        self.tts_ref_audio_edit.setPlaceholderText("参考音频文件路径")
        self.tts_ref_audio_browse_button = QPushButton("浏览…", self.tts_local_box)
        self.tts_ref_audio_browse_button.setObjectName("onboardingBrowseButton")
        self.tts_ref_audio_browse_button.setAccessibleName("浏览参考音频文件")
        self.tts_ref_audio_browse_button.clicked.connect(self._browse_ref_audio)
        ref_audio_row = QHBoxLayout()
        ref_audio_row.setSpacing(6)
        ref_audio_row.addWidget(self.tts_ref_audio_edit, 1)
        ref_audio_row.addWidget(self.tts_ref_audio_browse_button)
        ref_text_label = self._make_small_label(
            "参考文本（与音频逐字一致）", self.tts_local_box)
        self.tts_ref_text_edit = QLineEdit(self.tts_local_box)
        self.tts_ref_text_edit.setObjectName("onboardingTtsRefText")
        self.tts_ref_text_edit.setAccessibleName("参考文本")
        self.tts_ref_text_edit.setPlaceholderText("参考音频对应文字")
        gpt_label = self._make_small_label("GPT 权重（.ckpt）", self.tts_local_box)
        self.tts_model_gpt_edit = QLineEdit(self.tts_local_box)
        self.tts_model_gpt_edit.setObjectName("onboardingTtsModelGpt")
        self.tts_model_gpt_edit.setAccessibleName("GPT 权重文件")
        self.tts_model_gpt_edit.setPlaceholderText("GPT 权重文件路径")
        self.tts_model_gpt_browse_button = QPushButton("浏览…", self.tts_local_box)
        self.tts_model_gpt_browse_button.setObjectName("onboardingBrowseButton")
        self.tts_model_gpt_browse_button.setAccessibleName("选择 GPT 权重文件")
        self.tts_model_gpt_browse_button.clicked.connect(
            lambda _checked=False: self._browse_tts_model("gpt"))
        gpt_row = QHBoxLayout()
        gpt_row.setSpacing(6)
        gpt_row.addWidget(self.tts_model_gpt_edit, 1)
        gpt_row.addWidget(self.tts_model_gpt_browse_button)
        sovits_label = self._make_small_label(
            "SoVITS 权重（.pth）", self.tts_local_box)
        self.tts_model_sovits_edit = QLineEdit(self.tts_local_box)
        self.tts_model_sovits_edit.setObjectName("onboardingTtsModelSovits")
        self.tts_model_sovits_edit.setAccessibleName("SoVITS 权重文件")
        self.tts_model_sovits_edit.setPlaceholderText("SoVITS 权重文件路径")
        self.tts_model_sovits_browse_button = QPushButton("浏览…", self.tts_local_box)
        self.tts_model_sovits_browse_button.setObjectName("onboardingBrowseButton")
        self.tts_model_sovits_browse_button.setAccessibleName("选择 SoVITS 权重文件")
        self.tts_model_sovits_browse_button.clicked.connect(
            lambda _checked=False: self._browse_tts_model("sovits"))
        sovits_row = QHBoxLayout()
        sovits_row.setSpacing(6)
        sovits_row.addWidget(self.tts_model_sovits_edit, 1)
        sovits_row.addWidget(self.tts_model_sovits_browse_button)
        tts_local_layout.addWidget(self.tts_local_detail_label)
        tts_local_layout.addWidget(
            self.tts_download_button, 0, Qt.AlignmentFlag.AlignLeft)
        tts_local_layout.addWidget(self.tts_progress_bar)
        tts_local_layout.addWidget(self.tts_progress_label)
        tts_local_layout.addWidget(ref_audio_label)
        tts_local_layout.addLayout(ref_audio_row)
        tts_local_layout.addWidget(ref_text_label)
        tts_local_layout.addWidget(self.tts_ref_text_edit)
        tts_local_layout.addWidget(gpt_label)
        tts_local_layout.addLayout(gpt_row)
        tts_local_layout.addWidget(sovits_label)
        tts_local_layout.addLayout(sovits_row)

        self._tts_radio_group.addButton(self.tts_doubao_radio)
        self._tts_radio_group.addButton(self.tts_local_radio)
        cards.addWidget(self.tts_doubao_card, 1)
        cards.addWidget(self.tts_local_card, 1)

        self.tts_later_radio = QRadioButton("稍后配置", page)
        self.tts_later_radio.setObjectName("onboardingVoiceLaterRadio")
        self.tts_later_radio.setToolTip(
            "先保留当前语音合成设置，稍后在 设置 → 模型与 API 修改")
        self._tts_radio_group.addButton(self.tts_later_radio)

        tts_options = QFrame(page)
        tts_options.setObjectName("onboardingCard")
        _enable_height_for_width(tts_options)
        tts_options_layout = QHBoxLayout(tts_options)
        tts_options_layout.setContentsMargins(14, 8, 14, 8)
        tts_options_layout.setSpacing(8)
        self.tts_output_device_combo = QComboBox(tts_options)
        self.tts_output_device_combo.setObjectName("onboardingTtsOutputDevice")
        self.tts_output_device_combo.setAccessibleName("扬声器")
        self.tts_language_combo = QComboBox(tts_options)
        self.tts_language_combo.setObjectName("onboardingTtsLanguage")
        self.tts_language_combo.setAccessibleName("合成语言")
        for key, label in TTS_LANGUAGE_OPTIONS:
            self.tts_language_combo.addItem(label, key)
        tts_options_layout.addWidget(self._make_form_label("扬声器", tts_options))
        tts_options_layout.addWidget(self.tts_output_device_combo, 3)
        tts_options_layout.addSpacing(6)
        tts_options_layout.addWidget(self._make_form_label("合成语言", tts_options))
        tts_options_layout.addWidget(self.tts_language_combo, 2)

        enable_row = QHBoxLayout()
        enable_row.setContentsMargins(0, 2, 0, 0)
        enable_row.setSpacing(8)
        self.tts_enable_checkbox = QCheckBox("配好后启用语音对话", page)
        self.tts_enable_checkbox.setObjectName("onboardingTtsEnable")
        self.tts_enable_checkbox.setChecked(True)
        self.tts_enable_hint = QLabel("重启桌宠后生效", page)
        self.tts_enable_hint.setObjectName("settingHint")
        enable_row.addWidget(self.tts_enable_checkbox)
        enable_row.addWidget(self.tts_enable_hint)
        enable_row.addStretch(1)
        enable_row.addWidget(self.tts_later_radio)

        (self.tts_warning_label, self.tts_retry_button,
         self.tts_continue_button, self.tts_cancel_button,
         tts_warn_layout) = self._make_voice_feedback(page, "tts")

        layout.addWidget(title)
        layout.addSpacing(2)
        layout.addWidget(cards_widget)
        layout.addWidget(tts_options)
        layout.addLayout(enable_row)
        layout.addWidget(self.tts_warning_label)
        layout.addLayout(tts_warn_layout)
        layout.addStretch(1)

        self.tts_doubao_card.clicked.connect(
            lambda: self._select_voice_radio(self.tts_doubao_radio))
        self.tts_local_card.clicked.connect(
            lambda: self._select_voice_radio(self.tts_local_radio))
        for radio in (self.tts_doubao_radio, self.tts_local_radio, self.tts_later_radio):
            radio.toggled.connect(self._on_tts_choice_changed)
        return page

    def _build_summary_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("onboardingSummaryPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(32, 10, 32, 18)
        layout.setSpacing(12)
        title = QLabel("配置完成", page)
        title.setObjectName("onboardingTitle")
        self.summary_checklist = QFrame(page)
        self.summary_checklist.setObjectName("onboardingCard")
        _enable_height_for_width(self.summary_checklist)
        self._summary_checklist_layout = QVBoxLayout(self.summary_checklist)
        self._summary_checklist_layout.setContentsMargins(0, 0, 0, 0)
        self._summary_checklist_layout.setSpacing(0)
        self.summary_label = WrappingLabel(page)
        self.summary_label.setObjectName("onboardingSummaryLabel")
        self.summary_label.setWordWrap(True)
        self.summary_label.setText("配置完成。")
        self.summary_label.hide()
        layout.addWidget(title)
        layout.addWidget(self.summary_checklist)
        layout.addWidget(self.summary_label)
        layout.addStretch(1)
        self._refresh_summary_view(["配置完成。"])
        return page
    # ------------------------------------------------------------ 模板与导航
    def current_template_id(self) -> str:
        data = self.template_combo.currentData()
        return str(data or DEFAULT_TEMPLATE_ID)

    def select_template(self, template_id: str) -> bool:
        index = self.template_combo.findData(str(template_id))
        if index < 0:
            return False
        if index == self.template_combo.currentIndex():
            self._apply_template(str(template_id))
        else:
            self.template_combo.setCurrentIndex(index)
        return True

    def _on_template_changed(self, _index: int = -1) -> None:
        self._apply_template(self.current_template_id())

    def _apply_template(self, template_id: str) -> None:
        template = _TEMPLATES_BY_ID.get(str(template_id), _TEMPLATES_BY_ID[DEFAULT_TEMPLATE_ID])
        self._chat_path = template["chat_path"]
        self.name_edit.setText(template["name"])
        self.url_edit.setText(template["base_url"])
        self.model_edit.setText(template["model"])
        self.template_desc_label.setText(template["description"])
        self._sync_template_cards()
        self._reset_test_state()
    def _reset_test_state(self) -> None:
        self._test_failed = False
        self._last_test_error = ""
        self.test_result_label.setText("未测试")
        self._set_label_tone(self.test_result_label, "")
        self._hide_warning()
        if hasattr(self, "next_button"):
            self._update_navigation()
    def _update_navigation(self) -> None:
        index = self.stack.currentIndex()
        if index == 0:
            self.back_button.setVisible(False)
            self.back_button.setText("上一步")
            self.skip_button.setVisible(True)
            self.next_button.setVisible(True)
            self.next_button.setEnabled(True)
            self.next_button.setText("下一步")
            self.finish_button.setVisible(False)
        elif index == 1:
            self.back_button.setVisible(True)
            self.back_button.setText("上一步")
            self.skip_button.setVisible(True)
            self.next_button.setVisible(True)
            self.next_button.setEnabled(True)
            self.chat_unavailable_label.setVisible(self._models_unavailable)
            if self._models_unavailable:
                self.next_button.setText("完成并跳过模型配置")
            elif self._test_failed:
                self.next_button.setText("仍然保存")
            else:
                self.next_button.setText("保存并继续")
            self.finish_button.setVisible(False)
        elif index in (PAGE_ASR, PAGE_TTS):
            self.back_button.setVisible(True)
            self.back_button.setText("上一步")
            self.back_button.setEnabled(not self._voice_busy)
            self.skip_button.setVisible(False)
            self.next_button.setVisible(True)
            self.next_button.setText("正在安装语音包…" if self._voice_busy else "保存并继续")
            self.next_button.setEnabled(not self._voice_busy)
            self.finish_button.setVisible(False)
        else:
            self.back_button.setVisible(True)
            self.back_button.setText("返回修改")
            self.skip_button.setVisible(False)
            self.next_button.setVisible(False)
            self.finish_button.setVisible(True)
        if hasattr(self, "skip_note"):
            self.skip_note.setVisible(index == 0 and not self.skip_button.isHidden())
    def _on_page_changed(self, index: int = -1) -> None:
        if index == PAGE_ASR:
            self._enter_asr_page()
        elif index == PAGE_TTS:
            self._enter_tts_page()
        self._update_navigation()
        self._sync_stepper(animate=True)
        self._animate_page_change(index)
        self._schedule_fit()
    # ------------------------------------------------------------ 步骤条与动效
    def _set_label_tone(self, label, tone: str) -> None:
        label.setProperty("tone", tone or "")
        label.style().unpolish(label)
        label.style().polish(label)
        label.update()

    def _on_step_clicked(self, target: int) -> None:
        current = self.stack.currentIndex()
        if self._voice_busy:
            return
        if 0 <= target < self.stack.count() and target <= current and target != current:
            self.stack.setCurrentIndex(target)

    def _sync_stepper(self, *, animate: bool = True) -> None:
        index = self.stack.currentIndex() if hasattr(self, "stack") else 0
        for i, step in enumerate(getattr(self, "_step_buttons", ())):
            state = "done" if i < index else ("active" if i == index else "todo")
            step.set_state(state)
        for i, connector in enumerate(getattr(self, "_step_connectors", ())):
            connector.set_done(i < index, animate=animate)

    def _animate_page_change(self, index: int) -> None:
        if not animations_enabled() or not hasattr(self, "stack"):
            return
        if self._page_animation is not None:
            try:
                self._page_animation.stop()
            except Exception:  # noqa: BLE001
                pass
            self._page_animation = None
        page = self.stack.widget(index)
        if page is None:
            return
        effect = QGraphicsOpacityEffect(page)
        effect.setOpacity(0.0)
        page.setGraphicsEffect(effect)
        anim = QPropertyAnimation(effect, b"opacity", page)
        anim.setDuration(MOTION_PAGE_MS)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        def _finish() -> None:
            try:
                page.setGraphicsEffect(None)
            except Exception:  # noqa: BLE001
                pass
            if self._page_animation is anim:
                self._page_animation = None
            anim.deleteLater()

        anim.finished.connect(_finish)
        self._page_animation = anim
        anim.start()

    def _on_template_card_clicked(self, template_id: str) -> None:
        index = self.template_combo.findData(str(template_id))
        if index < 0:
            return
        if index == self.template_combo.currentIndex():
            self._apply_template(str(template_id))
            return
        self.template_combo.setCurrentIndex(index)

    def _sync_template_cards(self) -> None:
        current = self.current_template_id()
        for tpl_id, card in getattr(self, "_template_cards", {}).items():
            card.blockSignals(True)
            card.setChecked(tpl_id == current)
            card.blockSignals(False)

    def _toggle_api_key_visibility(self, checked: bool = False) -> None:
        visible = bool(checked)
        self.api_key_edit.setEchoMode(
            QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password)
        self.api_key_visible_button.setIcon(make_icon(
            "eye_off" if visible else "eye", self._palette["text_2"], 16))
        self.api_key_visible_button.setToolTip("隐藏 API Key" if visible else "显示 API Key")

    def _select_voice_radio(self, radio) -> None:
        if radio.isEnabled():
            radio.setChecked(True)

    @staticmethod
    def _sync_card_pair(card, radio) -> None:
        if card is None or radio is None:
            return
        card.setProperty("selected", bool(radio.isChecked()))
        card.style().unpolish(card)
        card.style().polish(card)
        card.update()

    def _refresh_summary_view(self, lines: list[str]) -> None:
        layout = getattr(self, "_summary_checklist_layout", None)
        if layout is None:
            return
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        rows = [str(line) for line in (lines or []) if str(line).strip()] or ["配置完成。"]
        success = self._palette["success"]
        warning = self._palette["warning"]
        muted = self._palette["text_3"]
        warn_tokens = ("⚠", "未通过", "不可用", "未勾选", "尚未发布", "未完成",
                       "尚未填写", "未启用", "请确认")
        for i, line in enumerate(rows):
            row = QFrame(self.summary_checklist)
            row.setObjectName("onboardingSummaryRow")
            _enable_height_for_width(row)
            row.setProperty("last", i == len(rows) - 1)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(14, 10, 14, 10)
            row_layout.setSpacing(10)
            if any(token in line for token in warn_tokens):
                kind, color, tone = "clock", warning, "warn"
            elif line.startswith("说明：") or line.startswith("API 地址："):
                kind, color, tone = "clock", muted, ""
            else:
                kind, color, tone = "check", success, ""
            mark = QLabel(row)
            mark.setPixmap(make_icon(kind, color, 16).pixmap(16, 16))
            mark.setFixedSize(18, 18)
            mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
            text_label = WrappingLabel(line, row)
            text_label.setObjectName("onboardingSummaryText")
            text_label.setWordWrap(True)
            if tone:
                text_label.setProperty("tone", tone)
            row_layout.addWidget(mark, 0, Qt.AlignmentFlag.AlignTop)
            row_layout.addWidget(text_label, 1)
            layout.addWidget(row)
    def _go_next(self) -> None:
        index = self.stack.currentIndex()
        if index == PAGE_WELCOME:
            self.stack.setCurrentIndex(PAGE_PROVIDER)
        elif index == PAGE_PROVIDER:
            self._save_and_finish()
        elif index == PAGE_ASR:
            self._save_asr_and_continue()
        elif index == PAGE_TTS:
            self._save_tts_and_finish()
    def _go_back(self) -> None:
        if self._voice_busy:
            return
        index = self.stack.currentIndex()
        if index == PAGE_SUMMARY:
            self.stack.setCurrentIndex(PAGE_TTS)
        elif index > 0:
            self.stack.setCurrentIndex(index - 1)
    def _skip(self) -> None:
        self.skipped = True
        self.handled = True
        try:
            self.config.set("onboarding_version", ONBOARDING_VERSION)
            self.config.save()
        except Exception:
            log.exception("跳过首次向导时保存配置失败")
        self.reject()

    # ------------------------------------------------------------ 测试连接
    def _resolve_secret_store_cls(self):
        if self._secret_store_cls is not None:
            return self._secret_store_cls
        return _secret_store_class()

    def _resolve_test_connection_fn(self):
        if self._test_connection_fn is not None:
            return self._test_connection_fn
        return test_connection

    def _existing_chat_settings(self):
        if self._models_unavailable:
            return None
        try:
            return self.config.chat_settings()
        except ModuleNotFoundError as exc:
            if _is_chat_module_missing(exc):
                self._models_unavailable = True
                return None
            raise
        except Exception:
            log.exception("读取聊天设置失败")
            return None

    def _provider_identity(self, settings=None) -> tuple[str, str]:
        provider_id = "openai-main"
        api_key_ref = ""
        if settings is not None:
            active = str(getattr(settings, "active_provider", "") or "")
            if active and active in settings.providers:
                provider_id = active
            elif settings.providers:
                provider_id = next(iter(settings.providers))
            provider = settings.providers.get(provider_id)
            if provider is not None:
                api_key_ref = str(getattr(provider, "api_key_ref", "") or "").strip()
        if not api_key_ref:
            api_key_ref = f"provider/{provider_id}"
        return provider_id, api_key_ref

    def provisional_provider(self):
        """当前表单的临时 ProviderConfig（不写入配置，供测试连接使用）。"""
        models = _load_chat_models()
        if models is None:
            return None
        settings = self._existing_chat_settings()
        provider_id, api_key_ref = self._provider_identity(settings)
        key = self.api_key_edit.text().strip()
        if not key:
            try:
                store_cls = self._resolve_secret_store_cls()
                if store_cls is not None:
                    key = str(store_cls().get(api_key_ref) or "")
            except Exception:
                log.exception("读取已保存 API Key 失败")
                key = ""
        template = _TEMPLATES_BY_ID.get(self.current_template_id(), _TEMPLATES_BY_ID[DEFAULT_TEMPLATE_ID])
        name = self.name_edit.text().strip() or template["name"]
        return models.ProviderConfig(
            provider_id=provider_id,
            name=name,
            base_url=self.url_edit.text().strip(),
            chat_path=self._chat_path or DEFAULT_CHAT_PATH,
            model=self.model_edit.text().strip(),
            api_key_ref=api_key_ref,
            api_key=key,
        )

    def _start_test(self) -> None:
        if self._test_thread is not None:
            return
        if self._models_unavailable or _load_chat_models() is None:
            self._mark_chat_unavailable("当前版本未包含 AI 对话模块，无法测试连接。")
            return
        provider = self.provisional_provider()
        if provider is None:
            self.test_result_label.setText("当前版本未包含 AI 对话模块，无法测试连接。")
            return
        connection_fn = self._resolve_test_connection_fn()
        self._test_failed = False
        self._last_test_error = ""
        self.test_button.setEnabled(False)
        self.test_button.setText("测试中…")
        self._set_label_tone(self.test_result_label, "")
        self.test_result_label.setText("正在连接模型服务…")
        self._hide_warning()
        self._update_navigation()
        thread = threading.Thread(
            target=self._test_worker,
            args=(provider, connection_fn),
            daemon=True,
            name="pet-onboarding-connection-test",
        )
        self._test_thread = thread
        thread.start()

    def _test_worker(self, provider, connection_fn) -> None:
        try:
            ok, message = connection_fn(provider, timeout=10.0)
        except Exception as exc:
            ok, message = False, f"测试连接失败：{exc}"
        _safe_emit(self, "test_done", bool(ok), str(message or ""))

    def _on_test_done(self, ok: bool, message: str) -> None:
        self._test_thread = None
        self.test_button.setEnabled(True)
        self.test_button.setText("测试连接")
        if ok:
            self._test_failed = False
            self._last_test_error = ""
            self.test_result_label.setText(message or "连接成功")
            self._set_label_tone(self.test_result_label, "ok")
            self._hide_warning()
        else:
            self._test_failed = True
            self._last_test_error = message or "连接测试失败"
            self.test_result_label.setText(f"连接测试失败：{self._last_test_error}")
            self._set_label_tone(self.test_result_label, "err")
            self._show_test_failure_warning(self._last_test_error)
        self._update_navigation()

    # ------------------------------------------------------------ 获取模型列表
    def _mark_chat_unavailable(self, message: str) -> None:
        """聊天模块缺失时的统一降级：提示 + 禁用两个拉取按钮 + 刷新导航。"""
        self._models_unavailable = True
        self.chat_unavailable_label.setVisible(True)
        self.test_button.setEnabled(False)
        self.fetch_models_button.setEnabled(False)
        self.test_result_label.setText(message)
        self._update_navigation()

    def _open_model_list_dialog(self):
        """用当前草稿的地址与 Key 拉取模型列表并让用户点选；不写配置、不落盘。"""
        if self._models_unavailable or _load_chat_models() is None:
            self._mark_chat_unavailable("当前版本未包含 AI 对话模块，无法获取模型列表。")
            return None
        provider = self.provisional_provider()
        fetch_models, timeout = _resolve_fetch_model_list()
        dialog_cls = _resolve_model_list_dialog_cls()
        if provider is None or fetch_models is None or dialog_cls is None:
            self._mark_chat_unavailable("当前版本未包含 AI 对话模块，无法获取模型列表。")
            return None
        old = self._model_dialog
        if old is not None:
            try:
                old.close()
                old.deleteLater()
            except Exception:  # noqa: BLE001 - 旧对话框可能已销毁
                pass
            self._model_dialog = None
        dialog = dialog_cls(
            self,
            capability="chat",
            provider=provider,
            fetch_models=fetch_models,
            timeout=timeout,
            title="获取模型列表",
            manual_hint="失败或列表不全时可在向导里手动填写模型 ID；取消不会修改当前模型。",
        )
        self._model_dialog = dialog
        dialog.accepted.connect(lambda dlg=dialog: self._on_model_selected(dlg))
        dialog.show()
        return dialog

    def _on_model_selected(self, dialog) -> None:
        model = str(getattr(dialog, "selected_model", "") or "").strip()
        if not model:
            return
        self.model_edit.setText(model)
        self._set_label_tone(self.test_result_label, "ok")
        self.test_result_label.setText(f"已选择模型：{model}")

    def _show_test_failure_warning(self, message: str) -> None:
        self._set_label_tone(self.warning_label, "err")
        self.warning_label.setText(
            f"连接测试失败：{message}\n"
            "你可以点击「重试」再次测试，或点击「仍然保存」先保存当前配置（稍后在设置中检查），"
            "也可以点击「稍后配置」跳过本次配置。"
        )
        self.warning_box.setVisible(True)
        self.retry_button.setVisible(True)
        self.later_button.setVisible(True)

    def _show_form_warning(self, message: str) -> None:
        self._set_label_tone(self.warning_label, "err")
        self.warning_label.setText(message)
        self.warning_box.setVisible(True)
        self.retry_button.setVisible(False)
        self.later_button.setVisible(False)

    def _hide_warning(self) -> None:
        self.retry_button.setVisible(False)
        self.later_button.setVisible(False)
        self.warning_box.setVisible(False)

    # ------------------------------------------------------------ 保存
    def _save_and_finish(self) -> None:
        if _load_chat_models() is None:
            self._models_unavailable = True
        if self._models_unavailable:
            self._complete_without_chat()
            return
        name = self.name_edit.text().strip()
        base_url = self.url_edit.text().strip()
        model = self.model_edit.text().strip()
        if not base_url:
            self._show_form_warning("请填写 API 地址（例如 https://api.deepseek.com）。")
            return
        if not model:
            self._show_form_warning("请填写模型名称（例如 deepseek-flash）。")
            return
        template = _TEMPLATES_BY_ID.get(self.current_template_id(), _TEMPLATES_BY_ID[DEFAULT_TEMPLATE_ID])
        if not name:
            name = template["name"]
        try:
            settings = self.config.chat_settings()
            models = _load_chat_models()
            if models is None:
                self._models_unavailable = True
                self._complete_without_chat()
                return
            provider_id, api_key_ref = self._provider_identity(settings)
            provider = settings.providers.get(provider_id)
            if provider is None:
                provider = models.ProviderConfig(provider_id=provider_id, api_key_ref=api_key_ref)
                settings.providers[provider_id] = provider
            provider.name = name
            provider.base_url = base_url
            provider.chat_path = self._chat_path or DEFAULT_CHAT_PATH
            provider.model = model
            provider.api_key_ref = provider.api_key_ref or api_key_ref
            settings.active_provider = provider_id
            key = self.api_key_edit.text().strip()
            self._keyring_warning = ""
            if key:
                stored = False
                store_cls = self._resolve_secret_store_cls()
                if store_cls is not None:
                    try:
                        stored = bool(store_cls().set(provider.api_key_ref, key))
                    except Exception:
                        log.exception("写入系统钥匙串失败")
                        stored = False
                if stored:
                    provider.api_key = ""
                else:
                    provider.api_key = key
                    self._keyring_warning = (
                        "系统钥匙串不可用：API Key 仅本次运行保留在内存中"
                        "（不会写入 config.json），重启后需要重新填写。"
                    )
            try:
                settings.attach_runtime()
            except Exception:
                pass
            self.config.set_chat_settings(settings)
            self.config.set("onboarding_version", ONBOARDING_VERSION)
            saved = bool(self.config.save())
        except ModuleNotFoundError as exc:
            if _is_chat_module_missing(exc):
                self._models_unavailable = True
                self._complete_without_chat()
                return
            log.exception("保存首次向导配置失败")
            self._show_form_warning(f"保存配置失败：{exc}")
            return
        except Exception as exc:
            log.exception("保存首次向导配置失败")
            self._show_form_warning(f"保存配置失败：{exc}")
            return
        if not saved:
            self._show_form_warning("配置保存失败：无法写入配置文件，请检查权限后重试。")
            return
        self._enable_feature_modules("chat")
        self.completed = True
        self.handled = True
        self._populate_summary(name=name, base_url=base_url, model=model)
        self.stack.setCurrentIndex(PAGE_ASR)
        self._update_navigation()

    def _complete_without_chat(self) -> None:
        try:
            self.config.set("onboarding_version", ONBOARDING_VERSION)
            saved = bool(self.config.save())
        except Exception as exc:
            log.exception("保存首次向导完成状态失败")
            self._show_form_warning(f"保存配置失败：{exc}")
            return
        if not saved:
            self._show_form_warning("配置保存失败：无法写入配置文件，请检查权限后重试。")
            return
        self.completed = True
        self.handled = True
        self._chat_summary_lines = [
            "当前版本未包含 AI 对话模块，已跳过模型服务配置。",
        ]
        self.stack.setCurrentIndex(PAGE_ASR)
        self._update_navigation()

    def _populate_summary(self, *, name: str, base_url: str, model: str) -> None:
        lines = [f"已完成文字聊天配置：{name}（{model}）", f"API 地址：{base_url}"]
        if self._keyring_warning:
            lines.append(f"⚠ {self._keyring_warning}")
        if self._test_failed and self._last_test_error:
            lines.append(
                f"⚠ 连接测试未通过：{self._last_test_error}。已按你的选择保存，"
                "请稍后在「设置 → 模型与 API」中检查。"
            )
        self._chat_summary_lines = lines

    # ------------------------------------------------------------ 语音配置（语音输入 / 语音合成）
    def _recommend_voice_plan(self) -> dict:
        fn = self._recommend_plan_fn
        if fn is not None:
            try:
                plan = fn(self.config)
                if isinstance(plan, dict):
                    return dict(plan)
            except Exception:
                log.exception("向导推荐语音方案失败")
        try:
            from .voice_components import voice_plan

            return dict(voice_plan(self.config))
        except Exception:
            log.exception("推荐语音方案失败，按豆包云兜底")
            return {
                "mode": "cloud",
                "asr_backend": "doubao_cloud",
                "tts_backend": "doubao_cloud",
                "pack_ids": (),
                "packs": (),
                "cloud_key_needed": True,
                "gpu_text": "显卡：尚未检测到",
                "summary": "按当前信息推荐豆包云语音（填写豆包语音 Key 即可使用）。",
                "install_root": "",
                "total_size_mb": 0.0,
                "disk_ok": True,
                "required_disk_mb": 0,
            }

    def _local_voice_plan(self) -> dict:
        fn = self._recommend_plan_fn
        if fn is not None:
            try:
                plan = fn(self.config, local=True)
                if isinstance(plan, dict):
                    return dict(plan)
            except TypeError:
                pass
            except Exception:
                log.exception("向导推荐本地语音方案失败")
        try:
            from .voice_components import local_voice_plan

            return dict(local_voice_plan(self.config))
        except Exception:
            return self._recommend_voice_plan()

    def _doubao_key_present(self) -> bool:
        try:
            from . import tts_secrets

            return bool(str(tts_secrets.get(DOUBAO_KEY_REF) or "").strip())
        except Exception:
            return False

    def _doubao_key_text(self) -> str:
        for attr in ("asr_doubao_key_edit", "tts_doubao_key_edit"):
            edit = getattr(self, attr, None)
            if edit is not None:
                text = edit.text().strip()
                if text:
                    return text
        return ""

    def _on_doubao_key_changed(self, source: str, text: str) -> None:
        if self._syncing_voice_key:
            return
        self._syncing_voice_key = True
        try:
            target_attr = ("tts_doubao_key_edit" if source == "asr"
                           else "asr_doubao_key_edit")
            target = getattr(self, target_attr, None)
            if target is not None and target.text() != text:
                target.blockSignals(True)
                target.setText(text)
                target.blockSignals(False)
        finally:
            self._syncing_voice_key = False
        self._refresh_tts_notice()
        self._apply_tts_choice_state()

    # ------------------------------------------------------------ 进入页面 / 初始化
    def _enter_asr_page(self) -> None:
        if not self._voice_pages_initialized:
            self._sync_voice_pages()
        else:
            self._refresh_asr_labels()
            self._apply_asr_choice_state()
        self._update_navigation()

    def _enter_tts_page(self) -> None:
        if not self._voice_pages_initialized:
            self._sync_voice_pages()
        else:
            self._refresh_tts_labels()
            self._refresh_tts_notice()
            self._apply_tts_choice_state()
        self._update_navigation()

    def _sync_voice_pages(self) -> None:
        self._voice_pages_initialized = True
        self._voice_plan = self._recommend_voice_plan()
        self._populate_voice_option_controls()
        asr_backend = str(_safe_get(self.config, "voice_chat_asr_backend", "") or "").strip()
        tts_backend = str(_safe_get(self.config, "voice_chat_tts_backend", "") or "").strip()
        has_key = self._doubao_key_present()
        plan = self._voice_plan or {}
        recommended_asr = str(plan.get("asr_backend") or "doubao_cloud").strip()
        recommended_tts = str(plan.get("tts_backend") or "doubao_cloud").strip()
        if asr_backend in ("whisper", "qwen3"):
            asr_choice = VOICE_CHOICE_LOCAL
        elif recommended_asr in ("whisper", "qwen3") and not has_key:
            asr_choice = VOICE_CHOICE_LOCAL
        else:
            asr_choice = VOICE_CHOICE_DOUBAO
        if tts_backend == "gpt_sovits":
            tts_choice = VOICE_CHOICE_LOCAL
        elif recommended_tts == "gpt_sovits" and not has_key:
            tts_choice = VOICE_CHOICE_LOCAL
        else:
            tts_choice = VOICE_CHOICE_DOUBAO
        if has_key:
            placeholder = "已保存豆包语音 Key（留空保留）"
            self.asr_doubao_key_edit.setPlaceholderText(placeholder)
            self.tts_doubao_key_edit.setPlaceholderText(placeholder)
        all_radios = (
            self.asr_doubao_radio, self.asr_local_radio, self.asr_later_radio,
            self.tts_doubao_radio, self.tts_local_radio, self.tts_later_radio,
        )
        for radio in all_radios:
            radio.blockSignals(True)
        try:
            {
                VOICE_CHOICE_DOUBAO: self.asr_doubao_radio,
                VOICE_CHOICE_LOCAL: self.asr_local_radio,
                VOICE_CHOICE_LATER: self.asr_later_radio,
            }[asr_choice].setChecked(True)
            {
                VOICE_CHOICE_DOUBAO: self.tts_doubao_radio,
                VOICE_CHOICE_LOCAL: self.tts_local_radio,
                VOICE_CHOICE_LATER: self.tts_later_radio,
            }[tts_choice].setChecked(True)
        finally:
            for radio in all_radios:
                radio.blockSignals(False)
        self._refresh_asr_language_options(self._pending_asr_language)
        self._refresh_tts_language_options(self._pending_tts_language)
        if self._was_onboarded:
            self.tts_enable_checkbox.setChecked(
                bool(_safe_get(self.config, "voice_chat_enabled", False)))
        else:
            self.tts_enable_checkbox.setChecked(True)
        self._refresh_asr_labels()
        self._apply_asr_choice_state()
        self._refresh_tts_labels()
        self._refresh_tts_notice()
        self._apply_tts_choice_state()
        self._apply_download_button_state("asr")
        self._apply_download_button_state("tts")
        self._schedule_fit()

    def _populate_voice_option_controls(self) -> None:
        input_current = _as_int(
            _safe_get(self.config, "voice_chat_input_device", -1), -1)
        output_current = _as_int(
            _safe_get(self.config, "voice_chat_output_device", -1), -1)
        self._fill_device_combo(
            self.asr_input_device_combo, _input_devices(), input_current)
        self._fill_device_combo(
            self.tts_output_device_combo, _output_devices(), output_current)
        self._pending_asr_language = str(
            _safe_get(self.config, "voice_chat_asr_language", "zh") or "zh"
        ).strip() or "zh"
        self._pending_tts_language = str(
            _safe_get(self.config, "voice_chat_tts_language", "zh") or "zh"
        ).strip() or "zh"
        voice_id = str(_safe_get(self.config, "voice_chat_tts_voice", "") or "").strip()
        self._fill_voice_combo(voice_id)
        self.tts_ref_audio_edit.setText(
            str(_safe_get(self.config, "voice_chat_tts_ref_audio", "") or "").strip())
        self.tts_ref_text_edit.setText(
            str(_safe_get(self.config, "voice_chat_tts_ref_text", "") or "").strip())
        self.tts_model_gpt_edit.setText(
            str(_safe_get(self.config, "voice_chat_tts_model_gpt", "") or "").strip())
        self.tts_model_sovits_edit.setText(
            str(_safe_get(self.config, "voice_chat_tts_model_sovits", "") or "").strip())

    @staticmethod
    def _fill_device_combo(combo: QComboBox, devices, current_id: int) -> None:
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("系统默认（跟随 Windows）", -1)
        seen = {-1}
        for device_id, label in devices or ():
            try:
                dev = int(device_id)
            except (TypeError, ValueError):
                continue
            if dev in seen:
                continue
            seen.add(dev)
            combo.addItem(str(label), dev)
        if current_id not in seen:
            combo.addItem(f"当前已存（未检测到）：设备 {current_id}", current_id)
        index = combo.findData(current_id)
        combo.setCurrentIndex(index if index >= 0 else 0)
        combo.blockSignals(False)

    def _fill_voice_combo(self, current_id: str) -> None:
        combo = self.tts_voice_combo
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("默认音色", "")
        known = {""}
        for voice_id, label in _doubao_voice_options():
            if voice_id in known:
                continue
            known.add(voice_id)
            combo.addItem(label, voice_id)
        if current_id and current_id not in known:
            combo.addItem(f"当前音色（{current_id}）", current_id)
        index = combo.findData(current_id) if current_id else 0
        combo.setCurrentIndex(index if index >= 0 else 0)
        combo.blockSignals(False)

    # ------------------------------------------------------------ 选择状态
    def _asr_choice(self) -> str:
        if hasattr(self, "asr_local_radio") and self.asr_local_radio.isChecked():
            return VOICE_CHOICE_LOCAL
        if hasattr(self, "asr_later_radio") and self.asr_later_radio.isChecked():
            return VOICE_CHOICE_LATER
        return VOICE_CHOICE_DOUBAO

    def _tts_choice(self) -> str:
        if hasattr(self, "tts_local_radio") and self.tts_local_radio.isChecked():
            return VOICE_CHOICE_LOCAL
        if hasattr(self, "tts_later_radio") and self.tts_later_radio.isChecked():
            return VOICE_CHOICE_LATER
        return VOICE_CHOICE_DOUBAO

    def _active_asr_language_backend(self) -> str:
        choice = self._asr_choice()
        if choice == VOICE_CHOICE_DOUBAO:
            return "doubao_cloud"
        if choice == VOICE_CHOICE_LOCAL:
            return self._asr_local_backend()
        existing = str(
            _safe_get(self.config, "voice_chat_asr_backend", "") or ""
        ).strip().lower()
        if existing in ("doubao_cloud", "qwen3", "whisper"):
            return existing
        return "doubao_cloud"

    def _active_tts_language_backend(self) -> str:
        choice = self._tts_choice()
        if choice == VOICE_CHOICE_DOUBAO:
            return "doubao_cloud"
        if choice == VOICE_CHOICE_LOCAL:
            return "gpt_sovits"
        existing = str(
            _safe_get(self.config, "voice_chat_tts_backend", "") or ""
        ).strip().lower()
        if existing in ("doubao_cloud", "gpt_sovits"):
            return existing
        return "doubao_cloud"

    def _refresh_asr_language_options(self, preferred=None) -> None:
        combo = getattr(self, "asr_language_combo", None)
        if combo is None:
            return
        if preferred is None:
            preferred = combo.currentData() or "zh"
        backend = self._active_asr_language_backend()
        self._fill_language_combo(
            combo, asr_language_options(backend), preferred,
            asr_language_hint(backend))

    def _refresh_tts_language_options(self, preferred=None) -> None:
        combo = getattr(self, "tts_language_combo", None)
        if combo is None:
            return
        if preferred is None:
            preferred = combo.currentData() or "zh"
        backend = self._active_tts_language_backend()
        self._fill_language_combo(
            combo, tts_language_options(backend), preferred,
            tts_language_hint(backend))

    @staticmethod
    def _fill_language_combo(combo, options, preferred, hint: str) -> None:
        code = resolve_language_option(options, preferred, "zh")
        combo.blockSignals(True)
        combo.clear()
        for key, label in options:
            combo.addItem(label, key)
        index = combo.findData(code)
        combo.setCurrentIndex(index if index >= 0 else 0)
        combo.blockSignals(False)
        combo.setToolTip(hint)
        combo.setAccessibleDescription(hint)

    def _on_asr_choice_changed(self, _checked: bool = False) -> None:
        if not hasattr(self, "asr_local_box"):
            return
        self._refresh_asr_language_options()
        self._refresh_asr_labels()
        self._apply_asr_choice_state()
        self._schedule_fit()

    def _on_tts_choice_changed(self, _checked: bool = False) -> None:
        if not hasattr(self, "tts_local_box"):
            return
        self._refresh_tts_language_options()
        self._refresh_tts_labels()
        self._apply_tts_choice_state()
        self._schedule_fit()

    # ------------------------------------------------------------ 组件计划
    def _asr_local_backend(self) -> str:
        existing = str(_safe_get(self.config, "voice_chat_asr_backend", "") or "").strip()
        if existing in ("qwen3", "whisper"):
            return existing
        try:
            local_plan = self._local_voice_plan()
        except Exception:
            local_plan = None
        backend = str((local_plan or {}).get("asr_backend") or "").strip()
        if backend in ("qwen3", "whisper"):
            return backend
        recommended = str((self._voice_plan or {}).get("asr_backend") or "").strip()
        if recommended in ("qwen3", "whisper"):
            return recommended
        return "whisper"

    def _fallback_local_packs(self, backend: str, stage: str) -> tuple:
        try:
            from . import voice_components as vc
        except Exception:
            return ()
        try:
            if stage == "asr":
                component = (vc.qwen3_component(self.config) if backend == "qwen3"
                             else vc.whisper_component(self.config))
            else:
                component = vc.gpt_sovits_component(self.config)
            if vc.component_ready(component, self.config):
                return ()
            return (component,)
        except Exception:
            return ()

    def _asr_module_plan(self) -> dict:
        base = self._voice_plan or self._recommend_voice_plan()
        try:
            local_plan = self._local_voice_plan()
        except Exception:
            local_plan = None
        backend = self._asr_local_backend()
        packs = ()
        src_has_local = False
        for source in (local_plan, base):
            if not isinstance(source, dict):
                continue
            if str(source.get("asr_backend") or "").strip() not in ("qwen3", "whisper"):
                continue
            src_has_local = True
            filtered = tuple(
                manifest for manifest in (source.get("packs") or ())
                if _pack_kind(manifest) == "asr"
            )
            if filtered:
                packs = filtered
                break
        if not packs and not self._asr_installed and not src_has_local:
            packs = self._fallback_local_packs(backend, "asr")
        if self._asr_installed:
            packs = ()
        install_root = str(
            (local_plan or {}).get("install_root")
            or base.get("install_root")
            or ""
        )
        return {
            "backend": backend,
            "packs": tuple(packs),
            "install_root": install_root,
            "gpu_text": str(base.get("gpu_text") or ""),
        }

    def _tts_module_plan(self) -> dict:
        base = self._voice_plan or self._recommend_voice_plan()
        try:
            local_plan = self._local_voice_plan()
        except Exception:
            local_plan = None
        packs = ()
        src_has_local = False
        for source in (local_plan, base):
            if not isinstance(source, dict):
                continue
            if str(source.get("tts_backend") or "").strip() != "gpt_sovits":
                continue
            src_has_local = True
            filtered = tuple(
                manifest for manifest in (source.get("packs") or ())
                if _pack_kind(manifest) == "tts"
            )
            if filtered:
                packs = filtered
                break
        if not packs and not self._tts_installed and not src_has_local:
            packs = self._fallback_local_packs("gpt_sovits", "tts")
        if self._tts_installed:
            packs = ()
        install_root = str(
            (local_plan or {}).get("install_root")
            or base.get("install_root")
            or ""
        )
        return {
            "backend": "gpt_sovits",
            "packs": tuple(packs),
            "install_root": install_root,
            "gpu_text": str(base.get("gpu_text") or ""),
        }

    @staticmethod
    def _packs_total_mb(packs) -> float:
        total = 0.0
        for manifest in packs:
            archive = getattr(manifest, "archive", None)
            try:
                total += float(getattr(archive, "size", 0) or 0)
            except (TypeError, ValueError):
                continue
        return round(total / (1024 * 1024), 1)

    def _local_component_state(self, stage: str) -> tuple[str, str, bool]:
        """返回 (详情文案, 下载按钮文案, 按钮是否可点)。"""
        if stage == "asr":
            plan = self._asr_module_plan()
            backend = str(plan.get("backend") or "whisper")
            engine = LOCAL_ASR_ENGINE_LABELS.get(backend, backend)
            name = "本地识别组件"
        else:
            plan = self._tts_module_plan()
            engine = "GPT-SoVITS"
            name = "本地合成组件"
        packs = tuple(plan.get("packs") or ())
        root = str(plan.get("install_root") or "")
        if not packs:
            return f"{name}已就绪，可直接继续。", f"{name}已就绪", False
        unpublished = [
            manifest for manifest in packs
            if not bool(getattr(getattr(manifest, "archive", None), "published", False))
        ]
        total = self._packs_total_mb(packs)
        licenses = "、".join(sorted({
            str(getattr(manifest, "license_name", ""))
            for manifest in packs if getattr(manifest, "license_name", "")
        }))
        parts = []
        if licenses:
            parts.append(f"许可：{licenses}")
        if root:
            parts.append(f"安装位置：{root}")
        base = " · ".join(parts)
        if unpublished:
            detail = ((base + "。") if base else "") + "安装包尚未发布，仅保存选择。"
            return detail, "安装包尚未发布", False
        detail = ((base + "。") if base else "") + "点击下载即表示同意许可协议。"
        return detail, f"下载 {engine}（约 {total:.0f} MB）", True

    def _refresh_badges(self, stage: str, rec_local: bool) -> None:
        if stage == "asr":
            doubao_badge, local_badge = self.asr_doubao_badge, self.asr_local_badge
        else:
            doubao_badge, local_badge = self.tts_doubao_badge, self.tts_local_badge
        doubao_badge.setVisible(not rec_local)
        local_badge.setVisible(bool(rec_local))
        (local_badge if rec_local else doubao_badge).setText("推荐")

    def _refresh_asr_labels(self) -> None:
        if not hasattr(self, "asr_local_detail_label"):
            return
        choice = self._asr_choice()
        plan = self._voice_plan or self._recommend_voice_plan()
        recommended_asr = str(plan.get("asr_backend") or "doubao_cloud").strip()
        rec_local = recommended_asr in ("qwen3", "whisper")
        if choice == VOICE_CHOICE_LOCAL:
            detail, button_text, ready = self._local_component_state("asr")
            self._download_texts["asr"] = button_text
            self._download_ready["asr"] = ready
            self.asr_local_detail_label.setText(detail)
            self.asr_local_detail_label.setToolTip(detail)
        else:
            self._download_texts["asr"] = "下载本地识别组件"
            self._download_ready["asr"] = False
        self._refresh_badges("asr", rec_local)
        self._apply_download_button_state("asr")
        self._schedule_fit()

    def _refresh_tts_labels(self) -> None:
        if not hasattr(self, "tts_local_detail_label"):
            return
        choice = self._tts_choice()
        plan = self._voice_plan or self._recommend_voice_plan()
        recommended_tts = str(plan.get("tts_backend") or "doubao_cloud").strip()
        rec_local = recommended_tts == "gpt_sovits"
        if choice == VOICE_CHOICE_LOCAL:
            detail, button_text, ready = self._local_component_state("tts")
            self._download_texts["tts"] = button_text
            self._download_ready["tts"] = ready
            self.tts_local_detail_label.setText(detail)
            self.tts_local_detail_label.setToolTip(detail)
        else:
            self._download_texts["tts"] = "下载本地合成组件"
            self._download_ready["tts"] = False
        self._refresh_badges("tts", rec_local)
        self._apply_download_button_state("tts")
        self._schedule_fit()

    def _refresh_tts_notice(self) -> None:
        if not hasattr(self, "tts_doubao_notice"):
            return
        typed = self._doubao_key_text()
        saved = self._doubao_key_present()
        has_key = bool(typed or saved)
        if has_key:
            status = ("已共用语音输入的豆包 Key" if typed
                      else "已沿用本机保存的豆包 Key")
            notice = "请到豆包控制台同时开通「语音合成」服务，共用同一把 API Key。"
        else:
            status = ""
            notice = "在豆包控制台同时开通语音识别与语音合成，共用同一把 Key。"
        self.tts_key_status_label.setText(status)
        self.tts_key_status_label.setVisible(bool(status))
        self.tts_doubao_key_edit.setVisible(not has_key)
        self.tts_doubao_notice.setText(notice)
        self.tts_doubao_notice.setToolTip(notice)
        self._apply_tts_choice_state()
        self._schedule_fit()

    def _apply_asr_choice_state(self) -> None:
        if not hasattr(self, "asr_doubao_box"):
            return
        choice = self._asr_choice()
        busy = self._voice_busy
        self.asr_doubao_box.setVisible(choice == VOICE_CHOICE_DOUBAO)
        self.asr_local_box.setVisible(choice == VOICE_CHOICE_LOCAL)
        self.asr_doubao_key_edit.setEnabled((not busy) and choice == VOICE_CHOICE_DOUBAO)
        for combo in (self.asr_input_device_combo, self.asr_language_combo):
            combo.setEnabled(not busy)
        self._sync_card_pair(self.asr_doubao_card, self.asr_doubao_radio)
        self._sync_card_pair(self.asr_local_card, self.asr_local_radio)

    def _apply_tts_choice_state(self) -> None:
        if not hasattr(self, "tts_doubao_box"):
            return
        choice = self._tts_choice()
        busy = self._voice_busy
        self.tts_doubao_box.setVisible(choice == VOICE_CHOICE_DOUBAO)
        self.tts_local_box.setVisible(choice == VOICE_CHOICE_LOCAL)
        has_key = bool(self._doubao_key_text() or self._doubao_key_present())
        self.tts_doubao_key_edit.setVisible(not has_key)
        self.tts_doubao_key_edit.setEnabled(
            (not busy) and choice == VOICE_CHOICE_DOUBAO and not has_key)
        self.tts_voice_combo.setEnabled((not busy) and choice == VOICE_CHOICE_DOUBAO)
        for combo in (self.tts_output_device_combo, self.tts_language_combo):
            combo.setEnabled(not busy)
        self.tts_enable_checkbox.setEnabled(not busy)
        for widget in (
            self.tts_ref_audio_edit, self.tts_ref_audio_browse_button,
            self.tts_ref_text_edit,
            self.tts_model_gpt_edit, self.tts_model_gpt_browse_button,
            self.tts_model_sovits_edit, self.tts_model_sovits_browse_button,
        ):
            widget.setEnabled((not busy) and choice == VOICE_CHOICE_LOCAL)
        self._sync_card_pair(self.tts_doubao_card, self.tts_doubao_radio)
        self._sync_card_pair(self.tts_local_card, self.tts_local_radio)

    def _apply_download_button_state(self, stage: str) -> None:
        button = getattr(self, f"{stage}_download_button", None)
        if button is None:
            return
        if self._voice_busy and self._voice_busy_stage == stage:
            button.setText("正在下载并安装…")
            button.setEnabled(False)
            return
        button.setText(self._download_texts.get(stage, "下载本地组件"))
        button.setEnabled(bool(self._download_ready.get(stage, False)))

    def _set_voice_busy(self, busy: bool, stage: str = "") -> None:
        self._voice_busy = bool(busy)
        self._voice_busy_stage = stage if busy else ""
        for widget in (
            self.asr_doubao_radio, self.asr_local_radio, self.asr_later_radio,
            self.tts_doubao_radio, self.tts_local_radio, self.tts_later_radio,
            self.back_button,
        ):
            widget.setEnabled(not busy)
        for name in ("asr", "tts"):
            cancel = getattr(self, f"{name}_cancel_button", None)
            if cancel is not None:
                visible = bool(busy and name == stage)
                cancel.setVisible(visible)
                cancel.setEnabled(visible)
        self._update_navigation()
        self._apply_asr_choice_state()
        self._apply_tts_choice_state()
        self._apply_download_button_state("asr")
        self._apply_download_button_state("tts")
        self._schedule_fit()

    # ------------------------------------------------------------ 下载作业
    def _stage_progress_widgets(self, stage: str):
        if stage == "tts":
            return self.tts_progress_bar, self.tts_progress_label
        return self.asr_progress_bar, self.asr_progress_label

    def _on_voice_download_clicked(self, stage: str) -> None:
        if self._voice_busy:
            return
        if stage == "asr":
            if self._asr_choice() != VOICE_CHOICE_LOCAL:
                return
            plan = self._asr_module_plan()
        else:
            if self._tts_choice() != VOICE_CHOICE_LOCAL:
                return
            plan = self._tts_module_plan()
        packs = tuple(plan.get("packs") or ())
        unpublished = [
            manifest for manifest in packs
            if not bool(getattr(getattr(manifest, "archive", None), "published", False))
        ]
        if not packs or unpublished:
            return
        self._hide_voice_warning(stage)
        self._voice_installed_titles = []
        self._voice_config_updates = {}
        self._voice_jobs_remaining = list(packs)
        self._set_voice_busy(True, stage)
        self._start_next_voice_pack()

    def _show_voice_warning(self, stage: str, message: str, *, retry: bool = False) -> None:
        self._voice_last_error = str(message or "")
        warning = getattr(self, f"{stage}_warning_label", None)
        if warning is None:
            return
        warning.setText(self._voice_last_error)
        warning.setVisible(bool(self._voice_last_error))
        retry_button = getattr(self, f"{stage}_retry_button", None)
        continue_button = getattr(self, f"{stage}_continue_button", None)
        if retry_button is not None:
            retry_button.setVisible(bool(retry))
        if continue_button is not None:
            continue_button.setVisible(bool(retry))
        self._schedule_fit()

    def _hide_voice_warning(self, stage: str) -> None:
        warning = getattr(self, f"{stage}_warning_label", None)
        if warning is not None:
            warning.setVisible(False)
        for suffix in ("retry_button", "continue_button"):
            button = getattr(self, f"{stage}_{suffix}", None)
            if button is not None:
                button.setVisible(False)
        self._schedule_fit()

    def _write_voice_config(self, updates: dict, *, stage: str) -> bool:
        try:
            for key, value in (updates or {}).items():
                self.config.set(key, value)
            self.config.set("onboarding_version", ONBOARDING_VERSION)
            saved = bool(self.config.save())
        except Exception as exc:
            log.exception("保存语音配置失败")
            self._show_voice_warning(stage, f"保存语音配置失败：{exc}")
            return False
        if not saved:
            self._show_voice_warning(
                stage, "配置保存失败：无法写入配置文件，请检查权限后重试。")
            return False
        return True

    def _store_doubao_key(self, key: str) -> bool:
        try:
            from . import tts_secrets

            return bool(tts_secrets.set(DOUBAO_KEY_REF, key))
        except Exception:
            log.exception("写入豆包语音 Key 失败")
            return False

    def _persist_doubao_key(self) -> None:
        key = self._doubao_key_text()
        if not key:
            return
        if self._store_doubao_key(key):
            self._voice_keyring_warning = ""
        else:
            self._voice_keyring_warning = (
                "系统钥匙串不可用：豆包语音 Key 仅本次运行保留在内存中，"
                "重启后需重新填写。")

    def _enable_feature_modules(self, *module_ids: str) -> None:
        try:
            from . import feature_activation

            current = list(feature_activation.pending_enabled(self.config))
            changed = False
            for fid in module_ids:
                fid = str(fid or "").strip()
                if fid and fid not in current:
                    current.append(fid)
                    changed = True
            if changed:
                feature_activation.write_enabled(self.config, current)
        except Exception:
            log.exception("向导启用功能模块失败")

    def _browse_tts_model(self, kind: str) -> None:
        if self._voice_busy:
            return
        if kind == "gpt":
            caption = "选择 GPT 权重文件（.ckpt）"
            filters = "GPT 权重 (*.ckpt);;所有文件 (*.*)"
            edit = self.tts_model_gpt_edit
        else:
            caption = "选择 SoVITS 权重文件（.pth）"
            filters = "SoVITS 权重 (*.pth);;所有文件 (*.*)"
            edit = self.tts_model_sovits_edit
        path, _selected = QFileDialog.getOpenFileName(
            self, caption, str(edit.text().strip() or ""), filters)
        if path:
            edit.setText(str(path))

    def _browse_ref_audio(self) -> None:
        if self._voice_busy:
            return
        start_dir = str(self.tts_ref_audio_edit.text().strip() or "")
        path, _selected = QFileDialog.getOpenFileName(
            self,
            "选择参考音频（3–10 秒清晰人声）",
            start_dir,
            "音频文件 (*.wav *.mp3 *.flac *.m4a *.ogg);;所有文件 (*.*)",
        )
        if path:
            self.tts_ref_audio_edit.setText(str(path))

    # ------------------------------------------------------------ 保存与摘要
    @staticmethod
    def _current_device(combo: QComboBox) -> int:
        return _as_int(combo.currentData(), -1)

    def _asr_updates(self, choice: str) -> dict:
        updates = {
            "voice_chat_input_device": self._current_device(self.asr_input_device_combo),
            "voice_chat_asr_language": str(self.asr_language_combo.currentData() or "zh"),
        }
        if choice == VOICE_CHOICE_DOUBAO:
            updates["voice_chat_asr_backend"] = "doubao_cloud"
        elif choice == VOICE_CHOICE_LOCAL:
            updates["voice_chat_asr_backend"] = self._asr_local_backend()
            updates.update(self._asr_config_updates)
        return updates

    def _tts_updates(self, choice: str) -> dict:
        updates = {
            "voice_chat_output_device": self._current_device(self.tts_output_device_combo),
            "voice_chat_tts_language": str(self.tts_language_combo.currentData() or "zh"),
        }
        if choice == VOICE_CHOICE_DOUBAO:
            updates["voice_chat_tts_backend"] = "doubao_cloud"
            updates["voice_chat_tts_voice"] = str(self.tts_voice_combo.currentData() or "")
        elif choice == VOICE_CHOICE_LOCAL:
            updates["voice_chat_tts_backend"] = "gpt_sovits"
            updates["voice_chat_tts_ref_audio"] = self.tts_ref_audio_edit.text().strip()
            updates["voice_chat_tts_ref_text"] = self.tts_ref_text_edit.text().strip()
            updates["voice_chat_tts_model_gpt"] = self.tts_model_gpt_edit.text().strip()
            updates["voice_chat_tts_model_sovits"] = (
                self.tts_model_sovits_edit.text().strip())
            updates.update(self._tts_config_updates)
        return updates

    def _module_ready(self, stage: str, choice: str, key_present: bool) -> bool:
        if choice == VOICE_CHOICE_DOUBAO:
            return bool(key_present)
        if choice == VOICE_CHOICE_LOCAL:
            if stage == "asr":
                return not bool(self._asr_module_plan().get("packs"))
            return (
                not bool(self._tts_module_plan().get("packs"))
                and bool(self.tts_ref_audio_edit.text().strip())
                and bool(self.tts_ref_text_edit.text().strip())
            )
        return False

    def _save_asr_and_continue(self) -> None:
        if self._voice_busy:
            return
        self._hide_voice_warning("asr")
        choice = self._asr_choice()
        self._persist_doubao_key()
        updates = self._asr_updates(choice)
        if not self._write_voice_config(updates, stage="asr"):
            return
        self.stack.setCurrentIndex(PAGE_TTS)
        self._update_navigation()

    def _save_tts_and_finish(self) -> None:
        if self._voice_busy:
            return
        self._hide_voice_warning("tts")
        asr_choice = self._asr_choice()
        tts_choice = self._tts_choice()
        self._persist_doubao_key()
        key_present = bool(self._doubao_key_text() or self._doubao_key_present())
        updates = self._asr_updates(asr_choice)
        updates.update(self._tts_updates(tts_choice))
        asr_ready = self._module_ready("asr", asr_choice, key_present)
        tts_ready = self._module_ready("tts", tts_choice, key_present)
        want_enable = bool(self.tts_enable_checkbox.isChecked())
        enabled = bool(want_enable and asr_ready and tts_ready)
        updates["voice_chat_enabled"] = enabled
        if not self._write_voice_config(updates, stage="tts"):
            return
        if asr_choice != VOICE_CHOICE_LATER or tts_choice != VOICE_CHOICE_LATER:
            self._enable_feature_modules("voice_chat")
        self._voice_summary_lines = self._build_voice_summary_lines(
            asr_choice=asr_choice,
            tts_choice=tts_choice,
            key_present=key_present,
            enabled=enabled,
            want_enable=want_enable,
            asr_ready=asr_ready,
            tts_ready=tts_ready,
        )
        self._go_to_summary()

    def _go_to_summary(self) -> None:
        lines = list(self._chat_summary_lines)
        if self._voice_summary_lines:
            if lines:
                lines.append("")
            lines.extend(self._voice_summary_lines)
        self.summary_label.setText("\n".join(lines) if lines else "配置完成。")
        self._refresh_summary_view(lines or ["配置完成。"])
        self.stack.setCurrentIndex(PAGE_SUMMARY)
        self._update_navigation()
        self._schedule_fit()

    def _build_voice_summary_lines(self, *, asr_choice: str, tts_choice: str,
                                   key_present: bool, enabled: bool, want_enable: bool,
                                   asr_ready: bool, tts_ready: bool) -> list[str]:
        lines: list[str] = []
        if asr_choice == VOICE_CHOICE_DOUBAO:
            if key_present:
                lines.append("语音输入：豆包云识别（已保存豆包语音 Key）")
            else:
                lines.append("语音输入：豆包云识别（⚠ 尚未填写豆包 Key）")
        elif asr_choice == VOICE_CHOICE_LOCAL:
            backend = self._asr_local_backend()
            engine = LOCAL_ASR_ENGINE_LABELS.get(backend, backend)
            asr_packs = tuple(self._asr_module_plan().get("packs") or ())
            if not asr_packs:
                if self._asr_installed_titles:
                    lines.append(
                        "语音输入：本地识别（" + engine + "，已安装："
                        + "、".join(self._asr_installed_titles) + "）")
                else:
                    lines.append(f"语音输入：本地识别（{engine}，已就绪）")
            else:
                unpublished = any(
                    not bool(getattr(getattr(manifest, "archive", None), "published", False))
                    for manifest in asr_packs
                )
                if unpublished:
                    lines.append(f"语音输入：本地识别（{engine}，安装包尚未发布）")
                    lines.append("说明：安装包尚未发布，仅保存选择。")
                else:
                    lines.append(f"语音输入：本地识别（{engine}，尚未下载识别组件）")
                    lines.append("说明：尚未下载识别组件，可在 设置 → 模型与 API 下载。")
            if self._asr_failed_note:
                lines.append(f"说明：语音包未完成安装（{self._asr_failed_note}）。")
        else:
            lines.append("语音输入：稍后配置")

        if tts_choice == VOICE_CHOICE_DOUBAO:
            if self.tts_voice_combo.currentData():
                voice_label = str(self.tts_voice_combo.currentText() or "").strip()
            else:
                voice_label = "默认"
            lines.append(f"语音合成：豆包云合成（音色：{voice_label}）")
            if key_present:
                lines.append(
                    "⚠ 请确认已在豆包控制台同时开通「语音合成」服务（共用同一把 Key）。")
            else:
                lines.append("⚠ 尚未填写豆包 Key（可在 设置 → 模型与 API 填写）。")
        elif tts_choice == VOICE_CHOICE_LOCAL:
            tts_packs = tuple(self._tts_module_plan().get("packs") or ())
            if not tts_packs:
                if self._tts_installed_titles:
                    lines.append(
                        "语音合成：本地合成（GPT-SoVITS，已安装："
                        + "、".join(self._tts_installed_titles) + "）")
                else:
                    lines.append("语音合成：本地合成（GPT-SoVITS，已就绪）")
            else:
                unpublished = any(
                    not bool(getattr(getattr(manifest, "archive", None), "published", False))
                    for manifest in tts_packs
                )
                if unpublished:
                    lines.append("语音合成：本地合成（GPT-SoVITS，安装包尚未发布）")
                    lines.append("说明：安装包尚未发布，仅保存选择。")
                else:
                    lines.append("语音合成：本地合成（GPT-SoVITS，尚未下载合成组件）")
                    lines.append("说明：尚未下载合成组件，可在 设置 → 模型与 API 下载。")
            if not self.tts_ref_audio_edit.text().strip():
                lines.append("⚠ 尚未填写参考音频")
            if not self.tts_ref_text_edit.text().strip():
                lines.append("⚠ 尚未填写参考文本")
            if self._tts_failed_note:
                lines.append(f"说明：语音包未完成安装（{self._tts_failed_note}）。")
        else:
            lines.append("语音合成：稍后配置")

        if self._voice_keyring_warning:
            lines.append("⚠ 系统钥匙串不可用：豆包语音 Key 仅本次运行保留在内存中。")
        if enabled:
            lines.append("语音对话：已启用（重启后生效）")
        elif not want_enable:
            lines.append("语音对话：未启用")
        else:
            lines.append("语音对话：尚未启用（请补全配置）")
        return lines

    # ------------------------------------------------------------ 下载安装作业循环
    def _ensure_voice_pack_timer(self) -> QTimer:
        if self._voice_pack_timer is None:
            timer = QTimer(self)
            timer.setInterval(VOICE_POLL_INTERVAL_MS)
            timer.timeout.connect(self._poll_voice_pack_job)
            self._voice_pack_timer = timer
        return self._voice_pack_timer

    def _start_next_voice_pack(self) -> None:
        if not self._voice_jobs_remaining:
            self._finish_voice_pack_install()
            return
        manifest = self._voice_jobs_remaining[0]
        stage = self._voice_busy_stage or "asr"
        try:
            if self._voice_job_factory is not None:
                job = self._voice_job_factory(manifest, self.config)
            else:
                from .voice_components import VoiceComponentJob

                job = VoiceComponentJob(manifest, self.config, consent=True)
            job.start()
        except Exception as exc:
            log.exception("启动语音包下载作业失败")
            detail = str(exc).strip() or "无法启动安装进程"
            self._on_voice_pack_failed(f"启动语音包安装失败：{detail}")
            return
        self._voice_job = job
        bar, label = self._stage_progress_widgets(stage)
        bar.setRange(0, 100)
        bar.setValue(0)
        bar.setVisible(True)
        label.setVisible(True)
        label.setText(f"正在安装 {manifest.title}…")
        self._schedule_fit()
        self._ensure_voice_pack_timer().start()

    def _poll_voice_pack_job(self) -> None:
        job = self._voice_job
        if job is None:
            timer = self._voice_pack_timer
            if timer is not None:
                timer.stop()
            return
        stage = self._voice_busy_stage or "asr"
        bar, label = self._stage_progress_widgets(stage)
        for event in job.poll():
            kind = event[0] if event else ""
            payload = event[1] if len(event) > 1 else {}
            if kind == "progress" and isinstance(payload, dict):
                fraction = payload.get("fraction")
                if isinstance(fraction, (int, float)):
                    bar.setRange(0, 100)
                    bar.setValue(max(0, min(100, int(round(float(fraction) * 100)))))
                message = str(payload.get("message") or "").strip()
                if message:
                    label.setText(message)
            elif kind == "done":
                manifest = (self._voice_jobs_remaining.pop(0)
                            if self._voice_jobs_remaining else None)
                if manifest is not None:
                    self._voice_installed_titles.append(manifest.title)
                if isinstance(payload, dict):
                    updates = payload.get("config_updates")
                    if isinstance(updates, dict):
                        self._voice_config_updates.update(updates)
                self._voice_job = None
                self._start_next_voice_pack()
                return
            elif kind == "cancelled":
                self._voice_job = None
                message = str((payload or {}).get("message") or "已取消下载")
                self._on_voice_pack_failed(message)
                return
            elif kind == "error":
                self._voice_job = None
                message = str((payload or {}).get("message") or "安装失败")
                self._on_voice_pack_failed(message)
                return

    def _on_voice_pack_failed(self, message: str) -> None:
        stage = self._voice_busy_stage or "asr"
        timer = self._voice_pack_timer
        if timer is not None:
            timer.stop()
        bar, label = self._stage_progress_widgets(stage)
        bar.setVisible(False)
        label.setVisible(False)
        self._set_voice_busy(False)
        self._schedule_fit()
        self._show_voice_warning(
            stage, f"语音包未完成安装：{message}。", retry=True)

    def _finish_voice_pack_install(self) -> None:
        stage = self._voice_busy_stage or "asr"
        timer = self._voice_pack_timer
        if timer is not None:
            timer.stop()
        bar, label = self._stage_progress_widgets(stage)
        bar.setVisible(False)
        label.setVisible(False)
        config_updates = dict(self._voice_config_updates or {})
        self._voice_config_updates = {}
        titles = list(self._voice_installed_titles)
        if stage == "asr":
            self._asr_installed = True
            self._asr_config_updates.update(config_updates)
            if titles:
                self._asr_installed_titles.extend(titles)
            self._asr_failed_note = ""
            self._refresh_asr_labels()
        else:
            self._tts_installed = True
            self._tts_config_updates.update(config_updates)
            if titles:
                self._tts_installed_titles.extend(titles)
            self._tts_failed_note = ""
            self._refresh_tts_labels()
        self._set_voice_busy(False)
        self._hide_voice_warning(stage)
        self._apply_asr_choice_state()
        self._apply_tts_choice_state()
        self._schedule_fit()

    def _on_voice_retry_clicked(self, stage: str) -> None:
        if self._voice_busy or not self._voice_jobs_remaining:
            return
        self._hide_voice_warning(stage)
        self._set_voice_busy(True, stage)
        self._start_next_voice_pack()

    def _on_voice_cancel_clicked(self, stage: str) -> None:
        if not self._voice_busy or stage != self._voice_busy_stage:
            return
        job = self._voice_job
        if job is None:
            return
        cancel_button = getattr(self, f"{stage}_cancel_button", None)
        if cancel_button is not None:
            cancel_button.setEnabled(False)
        _bar, label = self._stage_progress_widgets(stage)
        label.setText("正在取消下载…")
        try:
            job.cancel()
        except Exception:
            log.exception("取消语音组件下载失败")

    def _on_voice_continue_clicked(self, stage: str) -> None:
        if self._voice_busy:
            return
        self._hide_voice_warning(stage)
        reason = self._voice_last_error or "未知原因"
        if stage == "asr":
            self._asr_failed_note = reason
            self._save_asr_and_continue()
        else:
            self._tts_failed_note = reason
            self._save_tts_and_finish()

    # ------------------------------------------------------------ 关闭语义
    def _cancel_voice_job_for_close(self) -> None:
        job = self._voice_job
        if job is not None:
            try:
                job.cancel()
            except Exception:
                pass
        timer = self._voice_pack_timer
        if timer is not None:
            timer.stop()

    def _confirm_close_while_busy(self) -> bool:
        """下载/安装进行中关闭窗口需确认（程序化 done() 不走这条，测试与内部路径不受阻）。"""
        if not self._voice_busy or self._close_confirmed:
            return True
        answer = QMessageBox.question(
            self,
            "正在下载语音组件",
            "语音组件正在下载/安装中，现在关闭将中断安装，确定取消并关闭吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return False
        self._close_confirmed = True
        return True

    def _record_closed_state(self) -> None:
        """用户显式关闭（X / Esc）与「跳过」同语义：记为已处理，避免每次启动重复弹出。"""
        if self.handled:
            return
        self.skipped = True
        self.handled = True
        try:
            self.config.set("onboarding_version", ONBOARDING_VERSION)
            self.config.save()
        except Exception:
            log.exception("关闭首次向导时保存处理状态失败")

    def reject(self) -> None:  # noqa: D401 - QDialog API
        if not self._confirm_close_while_busy():
            return
        self._cancel_voice_job_for_close()
        self._record_closed_state()
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        if not self._confirm_close_while_busy():
            event.ignore()
            return
        self._cancel_voice_job_for_close()
        self._record_closed_state()
        super().closeEvent(event)

    def done(self, result: int) -> None:  # noqa: D401 - QDialog API
        job = self._voice_job
        if job is not None:
            try:
                job.cancel()
            except Exception:
                pass
        timer = self._voice_pack_timer
        if timer is not None:
            timer.stop()
        super().done(result)


def open_onboarding_wizard(config, parent=None) -> bool:
    """公开重开入口：设置页/更新页按钮调用；返回 True 表示向导已显示并结束。

    Qt 实例不存在或构造/运行失败时返回 False（调用方据此提示或忽略）。
    不检查 ``onboarding_version``——设置页重开不受首次完成状态限制。
    """
    try:
        from PySide6.QtWidgets import QApplication
    except Exception:
        log.exception("加载 Qt 失败，无法打开首次使用向导")
        return False
    if QApplication.instance() is None:
        return False
    try:
        dialog = OnboardingWizard(config, parent=parent)
        dialog.exec()
        return True
    except Exception:
        log.exception("打开首次使用向导失败")
        return False


def schedule_onboarding_on_startup(shell, *, enable_chat: bool = True, delay_ms: int = 800) -> bool:
    """真实入口启动后调度一次首次向导（Q1 A）。

    只在 ``pet.app.main()`` 调用——单元测试直接构造 AppShell/PetInstance 不经过
    main()，因此不会意外弹出模态对话框。``--settings`` / worker 入口在
    ``pet/__main__.py`` 与冻结入口已提前分流，不会到达这里。
    """
    if not enable_chat:
        return False
    try:
        config = getattr(shell, "config", None)
        app = getattr(shell, "app", None)
        if config is None or app is None:
            return False
        if not should_show_onboarding(config):
            return False
        if _load_chat_models() is None:
            # no-chat 构建没有文字聊天可配，不自动弹出向导。
            return False
        from PySide6.QtCore import QTimer

        QTimer.singleShot(max(0, int(delay_ms)), lambda: _auto_open_onboarding(shell, config))
        return True
    except Exception:
        log.exception("调度首次使用向导失败")
        return False


def _auto_open_onboarding(shell, config) -> None:
    try:
        if not should_show_onboarding(config):
            return
        parent = None
        instance = getattr(shell, "instance", None)
        win = getattr(instance, "win", None) if instance is not None else None
        if win is not None:
            try:
                import shiboken6

                if shiboken6.isValid(win):
                    parent = win
            except Exception:
                parent = win
        open_onboarding_wizard(config, parent=parent)
        # 向导把模型/语音配置直接写进了共享 Config + 磁盘；主壳需要把新配置同步到
        # 运行期（语音后端切换、启动编排、热键等），与设置页保存走同一入口。
        apply_change = getattr(shell, "_apply_external_config_change", None)
        if callable(apply_change):
            try:
                apply_change()
            except Exception:
                log.exception("向导结束后应用配置变更失败")
    except Exception:
        log.exception("自动打开首次使用向导失败")
