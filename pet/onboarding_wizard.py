# -*- coding: utf-8 -*-
"""首次使用向导（Step 1）：欢迎/合规说明 → 服务商模板 → API Key/模型/地址 → 完成摘要。

产品口径（2026-12-19 用户确认）：
- 首次真实启动自动弹出；可跳过；设置页可调用 ``open_onboarding_wizard`` 重开。
- 先选服务商模板（DeepSeek 默认，另有 OpenAI 兼容与自定义），再填写 API Key、
  模型与地址；所有字段都可修改。
- 文字聊天只需要一个 LLM API Key；Key 走 ``pet.chat.models.SecretStore``（系统
  钥匙串），不写明文进 config.json；钥匙串不可用时与现有 AI 设置页同口径——仅保留
  在内存并明确提示，``Config._redacted_data`` 落盘仍剔除明文。
- 测试连接用临时草稿（不落盘）；失败时显示可读原因，允许「重试」「稍后配置」或
  「仍然保存」（明确提示稍后检查）。
- 语音配置（麦克风/ASR/TTS）不在本步骤内，完成页提示可在设置中稍后完成。

本模块刻意只在函数内部懒导入 ``pet.chat``：no-chat 打包变体排除整个 ``pet.chat``，
顶层导入会让向导模块本身不可用；缺少聊天模块时向导仍可打开并优雅跳过模型配置。
Qt 导入在本模块内；宿主应懒 import 本模块（``pet/app.py`` 只在真实入口 main() 里
调度），避免启动/无 Qt 路径负担。
"""
from __future__ import annotations

import logging
import threading

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)


log = logging.getLogger(__name__)

#: 首次向导完成/跳过写入的版本号。0（默认）= 未看过，>=1 = 已处理。
ONBOARDING_VERSION = 1
DEFAULT_CHAT_PATH = "/v1/chat/completions"

#: 服务商模板。Q2 B：先选模板再填字段；DeepSeek 为默认（与 Config 出厂默认一致）。
PROVIDER_TEMPLATES = (
    {
        "id": "deepseek",
        "label": "DeepSeek（推荐）",
        "description": "默认模板：DeepSeek 官方 API，模型 deepseek-v4-flash。",
        "name": "DeepSeek",
        "base_url": "https://api.deepseek.com",
        "chat_path": DEFAULT_CHAT_PATH,
        "model": "deepseek-v4-flash",
    },
    {
        "id": "openai",
        "label": "OpenAI 兼容",
        "description": "OpenAI 官方或兼容 Chat Completions 协议的服务；下一步可修改地址与模型。",
        "name": "OpenAI 兼容",
        "base_url": "https://api.openai.com",
        "chat_path": DEFAULT_CHAT_PATH,
        "model": "gpt-4o-mini",
    },
    {
        "id": "custom",
        "label": "自定义 / 其他 OpenAI 兼容服务",
        "description": "中转站、本地网关或其它 OpenAI 兼容服务：请自行填写名称、API 地址与模型。",
        "name": "自定义服务",
        "base_url": "",
        "chat_path": DEFAULT_CHAT_PATH,
        "model": "",
    },
)
DEFAULT_TEMPLATE_ID = "deepseek"
_TEMPLATES_BY_ID = {item["id"]: item for item in PROVIDER_TEMPLATES}

#: 豆包云语音 Key 的钥匙串条目（与 ``pet.voice_chat.settings_page`` 同口径）
DOUBAO_KEY_REF = "voice_chat/doubao_key"
VOICE_CHOICE_DOUBAO = "doubao"
VOICE_CHOICE_LOCAL = "local"
VOICE_CHOICE_LATER = "later"
VOICE_POLL_INTERVAL_MS = 100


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
    """首次使用向导对话框（QStackedWidget 五页：欢迎/模板/模型/语音/摘要）。"""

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
        self._test_failed = False
        self._last_test_error = ""
        self._keyring_warning = ""
        self._save_warning = ""
        self._models_unavailable = _load_chat_models() is None
        self._chat_summary_lines: list[str] = []
        self._voice_summary_lines: list[str] = []
        self._voice_plan: dict | None = None
        self._voice_page_initialized = False
        self._voice_busy = False
        self._voice_jobs_remaining = []
        self._voice_job = None
        self._voice_installed_titles: list[str] = []
        self._voice_config_updates: dict = {}
        self._voice_last_error = ""
        self._voice_pack_timer: QTimer | None = None
        self.completed = False
        self.skipped = False
        self.handled = False

        self.setObjectName("onboardingWizard")
        self.setWindowTitle("首次使用向导")
        self.setModal(True)
        self.setMinimumWidth(600)
        self.test_done.connect(self._on_test_done)

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(12)
        self.stack = QStackedWidget(self)
        root.addWidget(self.stack, 1)

        self.welcome_page = self._build_welcome_page()
        self.template_page = self._build_template_page()
        self.provider_page = self._build_provider_page()
        self.voice_page = self._build_voice_page()
        self.summary_page = self._build_summary_page()
        self.stack.addWidget(self.welcome_page)
        self.stack.addWidget(self.template_page)
        self.stack.addWidget(self.provider_page)
        self.stack.addWidget(self.voice_page)
        self.stack.addWidget(self.summary_page)
        self.stack.currentChanged.connect(self._on_page_changed)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.skip_button = QPushButton("跳过", self)
        self.skip_button.setObjectName("onboardingSkipButton")
        self.back_button = QPushButton("上一步", self)
        self.back_button.setObjectName("onboardingBackButton")
        self.next_button = QPushButton("下一步", self)
        self.next_button.setObjectName("onboardingNextButton")
        self.finish_button = QPushButton("完成", self)
        self.finish_button.setObjectName("onboardingFinishButton")
        self.next_button.setDefault(True)
        footer.addWidget(self.skip_button)
        footer.addStretch(1)
        footer.addWidget(self.back_button)
        footer.addWidget(self.next_button)
        footer.addWidget(self.finish_button)
        root.addLayout(footer)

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
        self._update_navigation()

    # ------------------------------------------------------------ 页面构建
    def _build_welcome_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("onboardingWelcomePage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        title = QLabel("欢迎使用桌宠", page)
        title.setStyleSheet("font-size: 18px; font-weight: 600;")
        body = QLabel(
            "只需几步即可配置文字聊天：选择模型服务商模板并填写 API Key。\n\n"
            "• API Key 只保存在本机系统钥匙串（安全存储），不会以明文写入 config.json；\n"
            "• 本应用不收集遥测或使用数据，所有设置只保存在本机；\n"
            "• 你可以跳过本向导，之后可在「设置 → 更新」中重新打开；\n"
            "• 下一步可顺手配置语音（填写豆包语音 Key 或下载本地语音包），也可以稍后再配。",
            page,
        )
        body.setObjectName("onboardingComplianceNote")
        body.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(body)
        layout.addStretch(1)
        return page

    def _build_template_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("onboardingTemplatePage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        title = QLabel("选择模型服务商模板", page)
        title.setStyleSheet("font-size: 18px; font-weight: 600;")
        hint = QLabel("先选择服务商模板；下一步再填写 API Key、模型与地址，所有字段都可以修改。", page)
        hint.setWordWrap(True)
        self.template_combo = QComboBox(page)
        self.template_combo.setObjectName("onboardingTemplateCombo")
        for template in PROVIDER_TEMPLATES:
            self.template_combo.addItem(template["label"], template["id"])
        self.template_desc_label = QLabel(page)
        self.template_desc_label.setObjectName("onboardingTemplateDescription")
        self.template_desc_label.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addWidget(self.template_combo)
        layout.addWidget(self.template_desc_label)
        layout.addStretch(1)
        return page

    def _build_provider_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("onboardingProviderPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        title = QLabel("填写模型服务信息", page)
        title.setStyleSheet("font-size: 18px; font-weight: 600;")
        self.provider_hint_label = QLabel(
            "API Key 会保存到本机系统钥匙串，不会明文写入 config.json。"
            "测试连接使用当前草稿，不会保存配置。",
            page,
        )
        self.provider_hint_label.setWordWrap(True)
        self.chat_unavailable_label = QLabel(
            "当前版本未包含 AI 对话模块，无法在此配置模型服务；可继续完成向导，稍后在设置中配置。",
            page,
        )
        self.chat_unavailable_label.setObjectName("onboardingChatUnavailableLabel")
        self.chat_unavailable_label.setWordWrap(True)
        self.chat_unavailable_label.setStyleSheet("color: #b26a00;")
        self.chat_unavailable_label.setVisible(False)

        form = QFormLayout()
        form.setSpacing(8)
        self.name_edit = QLineEdit(page)
        self.name_edit.setObjectName("onboardingProviderName")
        self.url_edit = QLineEdit(page)
        self.url_edit.setObjectName("onboardingProviderUrl")
        self.url_edit.setPlaceholderText("例如 https://api.deepseek.com")
        self.model_edit = QLineEdit(page)
        self.model_edit.setObjectName("onboardingProviderModel")
        self.model_edit.setPlaceholderText("例如 deepseek-v4-flash")
        self.api_key_edit = QLineEdit(page)
        self.api_key_edit.setObjectName("onboardingApiKey")
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("首次使用请填写；留空表示保留已保存的 Key")
        form.addRow("服务商名称", self.name_edit)
        form.addRow("API 地址", self.url_edit)
        form.addRow("模型", self.model_edit)
        form.addRow("API Key", self.api_key_edit)

        test_row = QHBoxLayout()
        test_row.setSpacing(8)
        self.test_button = QPushButton("测试连接", page)
        self.test_button.setObjectName("onboardingTestButton")
        self.test_result_label = QLabel("可先测试连接；也可以直接保存，稍后测试。", page)
        self.test_result_label.setObjectName("onboardingTestResult")
        self.test_result_label.setWordWrap(True)
        self.test_result = self.test_result_label
        self.result_label = self.test_result_label
        test_row.addWidget(self.test_button)
        test_row.addWidget(self.test_result_label, 1)

        self.warning_box = QWidget(page)
        self.warning_box.setObjectName("onboardingWarningBox")
        warning_layout = QVBoxLayout(self.warning_box)
        warning_layout.setContentsMargins(0, 0, 0, 0)
        warning_layout.setSpacing(6)
        self.warning_label = QLabel(self.warning_box)
        self.warning_label.setObjectName("onboardingWarningLabel")
        self.warning_label.setWordWrap(True)
        self.warning_label.setStyleSheet("color: #c9362b;")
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
        layout.addLayout(form)
        layout.addLayout(test_row)
        layout.addWidget(self.warning_box)
        layout.addStretch(1)

        self.test_button.clicked.connect(self._start_test)
        self.retry_button.clicked.connect(self._start_test)
        self.later_button.clicked.connect(self._skip)
        return page

    # ------------------------------------------------------------ 对话框高度适配
    def _fit_dialog_to_pages(self) -> None:
        """按各页内容（含自动换行高度）计算所需高度，避免切页后压缩/裁切选项。

        QDialog 的 sizeHint 对 wordWrap QLabel 只看初始宽度，切换页面后不会自动长高；
        不显式设置最小高度时，布局会把页面压缩到旧高度，说明文字与单选按钮图标都会被
        裁掉。这里用各页布局的 ``heightForWidth`` 取最大值作为 stack 最小高度，并把
        对话框最小高度撑到能放下当前页 + 底部按钮。
        """
        if getattr(self, "_fit_in_progress", False):
            return
        root = self.layout()
        if root is None:
            return
        self._fit_in_progress = True
        try:
            margins = root.contentsMargins()
            width = max(int(self.width()), int(self.minimumWidth()), 600)
            content_width = max(1, width - margins.left() - margins.right())
            max_page_h = 0
            for index in range(self.stack.count()):
                page = self.stack.widget(index)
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
                max_page_h = max(max_page_h, int(page_h))
            footer_h = 0
            for button in (self.skip_button, self.back_button,
                           self.next_button, self.finish_button):
                try:
                    footer_h = max(footer_h, int(button.sizeHint().height()))
                except Exception:  # noqa: BLE001
                    pass
            needed = (margins.top() + margins.bottom() + max_page_h
                      + int(root.spacing()) + footer_h + 4)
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

    def _build_voice_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("onboardingVoicePage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        title = QLabel("语音配置（二选一，可稍后）", page)
        title.setStyleSheet("font-size: 18px; font-weight: 600;")
        intro = QLabel(
            "文字聊天已配置完成。语音可以现在二选一：填写豆包语音 Key 马上能用，"
            "或下载本地语音包离线使用；也可以稍后在「设置 → 模型与 API」里修改。",
            page,
        )
        intro.setObjectName("onboardingVoiceIntro")
        intro.setWordWrap(True)

        self.voice_gpu_label = QLabel(page)
        self.voice_gpu_label.setObjectName("onboardingVoiceGpu")
        self.voice_gpu_label.setWordWrap(True)
        self.voice_plan_label = QLabel(page)
        self.voice_plan_label.setObjectName("onboardingVoicePlan")
        self.voice_plan_label.setWordWrap(True)

        self.voice_doubao_radio = QRadioButton(
            "填写豆包语音 Key（推荐，马上能用，需要联网）", page)
        self.voice_doubao_radio.setObjectName("onboardingVoiceDoubaoRadio")
        self.voice_local_radio = QRadioButton(
            "一键下载安装本地语音组件（从外部源下载，离线可用；需确认许可与占用空间）", page)
        self.voice_local_radio.setObjectName("onboardingVoiceLocalRadio")
        self.voice_later_radio = QRadioButton(
            "稍后配置（先保留当前设置，稍后在 设置 → 模型与 API 修改）", page)
        self.voice_later_radio.setObjectName("onboardingVoiceLaterRadio")
        options = QVBoxLayout()
        options.setContentsMargins(0, 0, 0, 0)
        options.setSpacing(4)
        options.addWidget(self.voice_doubao_radio)
        options.addWidget(self.voice_local_radio)
        options.addWidget(self.voice_later_radio)

        key_row = QHBoxLayout()
        key_row.setSpacing(8)
        key_label = QLabel("豆包语音 Key", page)
        self.voice_doubao_key_edit = QLineEdit(page)
        self.voice_doubao_key_edit.setObjectName("onboardingVoiceDoubaoKey")
        self.voice_doubao_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.voice_doubao_key_edit.setPlaceholderText("填写豆包语音 Key；留空表示稍后再填")
        key_row.addWidget(key_label)
        key_row.addWidget(self.voice_doubao_key_edit, 1)
        self.voice_doubao_hint = QLabel(
            "豆包云识别与合成共用一个 Key；只保存在系统钥匙串，不会明文写入 config.json。",
            page,
        )
        self.voice_doubao_hint.setObjectName("settingHint")
        self.voice_doubao_hint.setWordWrap(True)

        self.voice_local_box = QWidget(page)
        self.voice_local_box.setObjectName("onboardingVoiceLocalBox")
        local_layout = QVBoxLayout(self.voice_local_box)
        local_layout.setContentsMargins(0, 0, 0, 0)
        local_layout.setSpacing(4)
        self.voice_local_detail_label = QLabel(self.voice_local_box)
        self.voice_local_detail_label.setObjectName("onboardingVoiceLocalDetail")
        self.voice_local_detail_label.setWordWrap(True)
        self.voice_local_consent_checkbox = QCheckBox(
            "我已确认下载并同意许可协议与占用空间", self.voice_local_box)
        self.voice_local_consent_checkbox.setObjectName("onboardingVoiceLocalConsent")
        self.voice_local_progress_bar = QProgressBar(self.voice_local_box)
        self.voice_local_progress_bar.setObjectName("onboardingVoiceProgressBar")
        self.voice_local_progress_bar.setRange(0, 100)
        self.voice_local_progress_bar.setVisible(False)
        self.voice_local_progress_label = QLabel("", self.voice_local_box)
        self.voice_local_progress_label.setObjectName("onboardingVoiceProgressText")
        self.voice_local_progress_label.setVisible(False)
        local_layout.addWidget(self.voice_local_detail_label)
        local_layout.addWidget(self.voice_local_consent_checkbox)
        local_layout.addWidget(self.voice_local_progress_bar)
        local_layout.addWidget(self.voice_local_progress_label)

        self.voice_warning_label = QLabel("", page)
        self.voice_warning_label.setObjectName("onboardingVoiceWarning")
        self.voice_warning_label.setWordWrap(True)
        self.voice_warning_label.setStyleSheet("color: #c9362b;")
        self.voice_warning_label.setVisible(False)
        voice_warn_buttons = QHBoxLayout()
        voice_warn_buttons.setSpacing(8)
        self.voice_retry_button = QPushButton("重试下载", page)
        self.voice_retry_button.setObjectName("onboardingVoiceRetry")
        self.voice_continue_button = QPushButton("仅保存选择，稍后下载", page)
        self.voice_continue_button.setObjectName("onboardingVoiceContinue")
        self.voice_cancel_button = QPushButton("取消下载", page)
        self.voice_cancel_button.setObjectName("onboardingVoiceCancel")
        self.voice_retry_button.setVisible(False)
        self.voice_continue_button.setVisible(False)
        self.voice_cancel_button.setVisible(False)
        voice_warn_buttons.addWidget(self.voice_retry_button)
        voice_warn_buttons.addWidget(self.voice_continue_button)
        voice_warn_buttons.addWidget(self.voice_cancel_button)
        voice_warn_buttons.addStretch(1)

        layout.addWidget(title)
        layout.addWidget(intro)
        layout.addWidget(self.voice_gpu_label)
        layout.addWidget(self.voice_plan_label)
        layout.addLayout(options)
        layout.addLayout(key_row)
        layout.addWidget(self.voice_doubao_hint)
        layout.addWidget(self.voice_local_box)
        layout.addWidget(self.voice_warning_label)
        layout.addLayout(voice_warn_buttons)
        layout.addStretch(1)

        for radio in (self.voice_doubao_radio, self.voice_local_radio, self.voice_later_radio):
            radio.toggled.connect(self._on_voice_choice_changed)
        self.voice_retry_button.clicked.connect(self._on_voice_retry_clicked)
        self.voice_continue_button.clicked.connect(self._on_voice_continue_clicked)
        self.voice_cancel_button.clicked.connect(self._on_voice_cancel_clicked)
        return page

    def _build_summary_page(self) -> QWidget:
        page = QWidget(self)
        page.setObjectName("onboardingSummaryPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        title = QLabel("配置完成", page)
        title.setStyleSheet("font-size: 18px; font-weight: 600;")
        self.summary_label = QLabel(page)
        self.summary_label.setObjectName("onboardingSummaryLabel")
        self.summary_label.setWordWrap(True)
        self.summary_label.setText("配置完成。")
        layout.addWidget(title)
        layout.addWidget(self.summary_label)
        layout.addStretch(1)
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
        self._reset_test_state()

    def _reset_test_state(self) -> None:
        self._test_failed = False
        self._last_test_error = ""
        self.test_result_label.setText("可先测试连接；也可以直接保存，稍后测试。")
        self.test_result_label.setStyleSheet("")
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
            self.next_button.setText("下一步")
            self.finish_button.setVisible(False)
        elif index == 1:
            self.back_button.setVisible(True)
            self.back_button.setText("上一步")
            self.skip_button.setVisible(True)
            self.next_button.setVisible(True)
            self.next_button.setText("下一步")
            self.finish_button.setVisible(False)
        elif index == 2:
            self.back_button.setVisible(True)
            self.back_button.setText("上一步")
            self.skip_button.setVisible(True)
            self.next_button.setVisible(True)
            self.chat_unavailable_label.setVisible(self._models_unavailable)
            if self._models_unavailable:
                self.next_button.setText("完成并跳过模型配置")
            elif self._test_failed:
                self.next_button.setText("仍然保存")
            else:
                self.next_button.setText("保存并继续")
            self.finish_button.setVisible(False)
        elif index == 3:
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

    def _on_page_changed(self, index: int = -1) -> None:
        if index == 3:
            self._enter_voice_page()
        self._update_navigation()
        self._schedule_fit()

    def _go_next(self) -> None:
        index = self.stack.currentIndex()
        if index == 0:
            self.stack.setCurrentIndex(1)
        elif index == 1:
            self.stack.setCurrentIndex(2)
        elif index == 2:
            self._save_and_finish()
        elif index == 3:
            self._save_voice_and_finish()

    def _go_back(self) -> None:
        index = self.stack.currentIndex()
        if index == 4:
            self.stack.setCurrentIndex(3)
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
            self._models_unavailable = True
            self.chat_unavailable_label.setVisible(True)
            self.test_button.setEnabled(False)
            self.test_result_label.setText("当前版本未包含 AI 对话模块，无法测试连接。")
            self._update_navigation()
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
        self.test_result_label.setStyleSheet("")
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
            self.test_result_label.setStyleSheet("color: #16843b;")
            self._hide_warning()
        else:
            self._test_failed = True
            self._last_test_error = message or "连接测试失败"
            self.test_result_label.setText(f"连接测试失败：{self._last_test_error}")
            self.test_result_label.setStyleSheet("color: #c9362b;")
            self._show_test_failure_warning(self._last_test_error)
        self._update_navigation()

    def _show_test_failure_warning(self, message: str) -> None:
        self.warning_label.setStyleSheet("color: #c9362b;")
        self.warning_label.setText(
            f"连接测试失败：{message}\n"
            "你可以点击「重试」再次测试，或点击「仍然保存」先保存当前配置（稍后在设置中检查），"
            "也可以点击「稍后配置」跳过本次配置。"
        )
        self.warning_box.setVisible(True)
        self.retry_button.setVisible(True)
        self.later_button.setVisible(True)

    def _show_form_warning(self, message: str) -> None:
        self.warning_label.setStyleSheet("color: #c9362b;")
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
            self._show_form_warning("请填写模型名称（例如 deepseek-v4-flash）。")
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
        self.completed = True
        self.handled = True
        self._populate_summary(name=name, base_url=base_url, model=model)
        self.stack.setCurrentIndex(3)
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
        self.stack.setCurrentIndex(3)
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

    # ------------------------------------------------------------ 语音配置（Step 3）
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
            log.exception("推荐本地语音方案失败")
            return self._recommend_voice_plan()

    def _doubao_key_present(self) -> bool:
        try:
            from . import tts_secrets

            return bool(str(tts_secrets.get(DOUBAO_KEY_REF) or "").strip())
        except Exception:
            return False

    def _enter_voice_page(self) -> None:
        if not self._voice_page_initialized:
            self._voice_page_initialized = True
            self._sync_voice_page()
        else:
            self._refresh_voice_plan_labels()
        self._update_navigation()

    def _sync_voice_page(self) -> None:
        self._voice_plan = self._recommend_voice_plan()
        try:
            asr_backend = str(self.config.get("voice_chat_asr_backend") or "").strip()
            tts_backend = str(self.config.get("voice_chat_tts_backend") or "").strip()
        except Exception:
            asr_backend = tts_backend = ""
        existing_local = asr_backend in ("whisper", "qwen3") or tts_backend == "gpt_sovits"
        has_key = self._doubao_key_present()
        if has_key:
            self.voice_doubao_key_edit.setPlaceholderText(
                "已保存豆包语音 Key（留空表示保留已保存的 Key）")
        if existing_local:
            choice = VOICE_CHOICE_LOCAL
        elif has_key:
            choice = VOICE_CHOICE_DOUBAO
        elif str(self._voice_plan.get("mode") or "") == "local_both":
            choice = VOICE_CHOICE_LOCAL
        else:
            choice = VOICE_CHOICE_DOUBAO
        radio = {
            VOICE_CHOICE_DOUBAO: self.voice_doubao_radio,
            VOICE_CHOICE_LOCAL: self.voice_local_radio,
            VOICE_CHOICE_LATER: self.voice_later_radio,
        }[choice]
        radio.setChecked(True)
        self._refresh_voice_plan_labels()
        self._apply_voice_choice_state()

    def _selected_voice_choice(self) -> str:
        if self.voice_local_radio.isChecked():
            return VOICE_CHOICE_LOCAL
        if self.voice_later_radio.isChecked():
            return VOICE_CHOICE_LATER
        return VOICE_CHOICE_DOUBAO

    def _on_voice_choice_changed(self, _checked: bool = False) -> None:
        if not hasattr(self, "voice_local_box"):
            return
        self._refresh_voice_plan_labels()
        self._apply_voice_choice_state()

    def _active_voice_plan(self) -> dict:
        if self._selected_voice_choice() == VOICE_CHOICE_LOCAL:
            return self._local_voice_plan()
        return self._voice_plan or self._recommend_voice_plan()

    def _refresh_voice_plan_labels(self) -> None:
        plan = self._active_voice_plan()
        if self._selected_voice_choice() == VOICE_CHOICE_LOCAL:
            self._voice_plan = plan if plan.get("mode") != "cloud" else self._voice_plan
        gpu_text = str(plan.get("gpu_text") or "显卡：尚未检测到")
        summary = str(plan.get("summary") or "")
        self.voice_gpu_label.setText(gpu_text)
        self.voice_gpu_label.setToolTip(gpu_text)
        self.voice_plan_label.setText(summary)
        self.voice_plan_label.setToolTip(summary)
        packs = tuple(plan.get("packs") or ())
        if packs:
            titles = "、".join(m.title for m in packs)
            total = float(plan.get("total_size_mb") or 0)
            root = str(plan.get("install_root") or "")
            licenses = "、".join(sorted({m.license_name for m in packs if m.license_name}))
            detail = (
                f"需要下载：{titles}；预计占用：{total:.0f} MB；"
                f"安装位置：{root}；许可：{licenses or '见确认弹窗'}。"
            )
            published = all(bool(getattr(m.archive, "published", False)) for m in packs)
            if published:
                detail += " 下载前会要求勾选确认许可与占用空间。"
                self.voice_local_consent_checkbox.setEnabled(not self._voice_busy)
                self.voice_local_consent_checkbox.setText(
                    f"我已确认下载并同意上述许可协议（预计占用约 {total:.0f} MB）")
            else:
                detail += " 安装包尚未发布：本次只保存本地引擎选择，稍后在 设置 → 模型与 API 下载。"
                self.voice_local_consent_checkbox.setEnabled(False)
                self.voice_local_consent_checkbox.setChecked(False)
                self.voice_local_consent_checkbox.setText(
                    "安装包尚未发布：本次不会下载，稍后下载前仍会再次确认许可")
        elif self._selected_voice_choice() == VOICE_CHOICE_LOCAL and not plan.get("cloud_key_needed"):
            detail = "本地语音组件已就绪，无需下载；可直接继续。"
            self.voice_local_consent_checkbox.setEnabled(False)
            self.voice_local_consent_checkbox.setChecked(False)
            self.voice_local_consent_checkbox.setText("本地语音组件已就绪，无需勾选下载")
        else:
            detail = "按当前硬件推荐使用豆包云语音，无需下载本地语音组件；如仍想离线使用，可切换本地选项。"
            self.voice_local_consent_checkbox.setEnabled(False)
            self.voice_local_consent_checkbox.setChecked(False)
            self.voice_local_consent_checkbox.setText("当前没有可下载的本地语音组件")
        self.voice_local_detail_label.setText(detail)
        self.voice_local_detail_label.setToolTip(detail)
        self._schedule_fit()

    def _apply_voice_choice_state(self) -> None:
        choice = self._selected_voice_choice()
        busy = self._voice_busy
        self.voice_doubao_key_edit.setEnabled((not busy) and choice == VOICE_CHOICE_DOUBAO)
        self.voice_local_box.setVisible(choice == VOICE_CHOICE_LOCAL)
        if choice == VOICE_CHOICE_LOCAL:
            published_all = bool(self._active_voice_plan().get("packs")) and all(
                bool(getattr(m.archive, "published", False))
                for m in (self._active_voice_plan().get("packs") or ()))
            self.voice_local_consent_checkbox.setEnabled((not busy) and published_all)

    def _set_voice_busy(self, busy: bool) -> None:
        self._voice_busy = bool(busy)
        for widget in (
            self.voice_doubao_radio, self.voice_local_radio, self.voice_later_radio,
            self.back_button,
        ):
            widget.setEnabled(not busy)
        self.voice_cancel_button.setVisible(bool(busy))
        self.voice_cancel_button.setEnabled(bool(busy))
        self._update_navigation()
        self._apply_voice_choice_state()
        self._schedule_fit()

    def _show_voice_warning(self, message: str, *, retry: bool = False) -> None:
        self._voice_last_error = str(message or "")
        self.voice_warning_label.setText(self._voice_last_error)
        self.voice_warning_label.setVisible(bool(self._voice_last_error))
        self.voice_retry_button.setVisible(bool(retry))
        self.voice_continue_button.setVisible(bool(retry))
        self._schedule_fit()

    def _hide_voice_warning(self) -> None:
        self.voice_warning_label.setVisible(False)
        self.voice_retry_button.setVisible(False)
        self.voice_continue_button.setVisible(False)
        self._schedule_fit()

    def _write_voice_config(self, updates: dict) -> bool:
        try:
            for key, value in (updates or {}).items():
                self.config.set(key, value)
            self.config.set("onboarding_version", ONBOARDING_VERSION)
            saved = bool(self.config.save())
        except Exception as exc:
            log.exception("保存语音配置失败")
            self._show_voice_warning(f"保存语音配置失败：{exc}")
            return False
        if not saved:
            self._show_voice_warning("配置保存失败：无法写入配置文件，请检查权限后重试。")
            return False
        return True

    def _store_doubao_key(self, key: str) -> bool:
        try:
            from . import tts_secrets

            return bool(tts_secrets.set(DOUBAO_KEY_REF, key))
        except Exception:
            log.exception("写入豆包语音 Key 失败")
            return False

    def _go_to_summary(self) -> None:
        lines = list(self._chat_summary_lines)
        if self._voice_summary_lines:
            if lines:
                lines.append("")
            lines.extend(self._voice_summary_lines)
        self.summary_label.setText("\n".join(lines) if lines else "配置完成。")
        self.stack.setCurrentIndex(4)
        self._update_navigation()
        self._schedule_fit()

    def _voice_key_summary(self) -> str:
        key = self.voice_doubao_key_edit.text().strip()
        if key:
            if self._store_doubao_key(key):
                return "语音：豆包云（已保存豆包语音 Key）"
            return ("语音：豆包云（⚠ 系统钥匙串不可用：豆包语音 Key 仅本次运行保留在内存中，"
                    "重启后需要重新填写）")
        if self._doubao_key_present():
            return "语音：豆包云（沿用已保存的豆包语音 Key）"
        return "语音：豆包云（尚未填写豆包语音 Key：开启语音对话前请到 设置 → 模型与 API → 语音合成 填写）"

    def _save_voice_and_finish(self) -> None:
        if self._voice_busy:
            return
        self._hide_voice_warning()
        choice = self._selected_voice_choice()
        if choice == VOICE_CHOICE_LATER:
            if not self._write_voice_config({}):
                return
            self._voice_summary_lines = [
                "语音：稍后配置（可在 设置 → 模型与 API 填写豆包语音 Key 或安装本地语音包）",
            ]
            self._go_to_summary()
            return
        if choice == VOICE_CHOICE_DOUBAO:
            line = self._voice_key_summary()
            if not self._write_voice_config({
                "voice_chat_asr_backend": "doubao_cloud",
                "voice_chat_tts_backend": "doubao_cloud",
            }):
                return
            self._voice_summary_lines = [line]
            self._go_to_summary()
            return
        plan = self._local_voice_plan()
        self._voice_plan = plan
        packs = tuple(plan.get("packs") or ())
        unpublished = [m for m in packs if not getattr(m.archive, "published", False)]
        confirmed = (
            self.voice_local_consent_checkbox.isEnabled()
            and self.voice_local_consent_checkbox.isChecked()
        )
        if not packs or unpublished or not confirmed:
            if packs and unpublished:
                note = ("说明：本地语音组件安装包尚未发布，本次只保存本地引擎选择；"
                        "请稍后到 设置 → 模型与 API 下载安装或离线导入。")
            elif packs and not confirmed:
                note = ("说明：未勾选下载确认，本次只保存本地引擎选择、不会自动下载；"
                        "请稍后到 设置 → 模型与 API 下载并勾选确认许可。")
            elif not plan.get("cloud_key_needed"):
                note = "说明：本地语音组件已就绪，无需额外下载。"
            else:
                note = "说明：当前没有可下载的本地语音组件，本次只保存本地引擎选择。"
            self._save_local_selection(plan, note)
            return
        self._voice_installed_titles = []
        self._voice_config_updates = {}
        self._voice_jobs_remaining = list(packs)
        self._set_voice_busy(True)
        self._start_next_voice_pack()

    def _save_local_selection(self, plan: dict, note: str) -> None:
        updates = {
            "voice_chat_asr_backend": str(plan.get("asr_backend") or "doubao_cloud"),
            "voice_chat_tts_backend": str(plan.get("tts_backend") or "doubao_cloud"),
        }
        key_line = ""
        if plan.get("cloud_key_needed"):
            key_line = self._voice_key_summary()
        if not self._write_voice_config(updates):
            return
        lines = [
            f"语音：本地引擎（识别 {updates['voice_chat_asr_backend']}，"
            f"合成 {updates['voice_chat_tts_backend']}）",
            note,
        ]
        if key_line:
            lines.append(key_line)
        self._voice_summary_lines = lines
        self._go_to_summary()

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
        try:
            if self._voice_job_factory is not None:
                from . import service_pack_host as host

                manager = host.make_manager(self.config)
                job = self._voice_job_factory(manager, manifest)
            elif getattr(manifest, "external", False):
                from .voice_components import VoiceComponentJob

                job = VoiceComponentJob(manifest, self.config, consent=True)
            else:
                from . import service_pack_host as host

                manager = host.make_manager(self.config)
                job = host.PackInstallJob(
                    manager,
                    manifest,
                    consent=True,
                    gpu=host.gpu_info_from_config(self.config),
                )
            job.start()
        except Exception as exc:
            log.exception("启动语音包下载作业失败")
            self._on_voice_pack_failed(f"启动语音包安装失败：{type(exc).__name__}: {exc}")
            return
        self._voice_job = job
        self.voice_local_progress_bar.setRange(0, 100)
        self.voice_local_progress_bar.setValue(0)
        self.voice_local_progress_bar.setVisible(True)
        self.voice_local_progress_label.setVisible(True)
        self.voice_local_progress_label.setText(f"正在安装 {manifest.title}…")
        self._schedule_fit()
        self._ensure_voice_pack_timer().start()

    def _poll_voice_pack_job(self) -> None:
        job = self._voice_job
        if job is None:
            timer = self._voice_pack_timer
            if timer is not None:
                timer.stop()
            return
        for event in job.poll():
            kind = event[0] if event else ""
            payload = event[1] if len(event) > 1 else {}
            if kind == "progress" and isinstance(payload, dict):
                fraction = payload.get("fraction")
                if isinstance(fraction, (int, float)):
                    self.voice_local_progress_bar.setRange(0, 100)
                    self.voice_local_progress_bar.setValue(
                        max(0, min(100, int(round(float(fraction) * 100)))))
                message = str(payload.get("message") or "").strip()
                if message:
                    self.voice_local_progress_label.setText(message)
            elif kind == "done":
                manifest = self._voice_jobs_remaining.pop(0) if self._voice_jobs_remaining else None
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
        timer = self._voice_pack_timer
        if timer is not None:
            timer.stop()
        self.voice_local_progress_bar.setVisible(False)
        self.voice_local_progress_label.setVisible(False)
        self._set_voice_busy(False)
        self._schedule_fit()
        self._show_voice_warning(
            f"语音包未完成安装：{message}。可点击「重试下载」，或先保存选择稍后在设置中继续。",
            retry=True,
        )

    def _finish_voice_pack_install(self) -> None:
        timer = self._voice_pack_timer
        if timer is not None:
            timer.stop()
        self.voice_local_progress_bar.setVisible(False)
        self.voice_local_progress_label.setVisible(False)
        config_updates = dict(self._voice_config_updates or {})
        self._voice_config_updates = {}
        self._set_voice_busy(False)
        self._hide_voice_warning()
        self._schedule_fit()
        plan = self._voice_plan or self._local_voice_plan()
        updates = {
            "voice_chat_asr_backend": str(plan.get("asr_backend") or "doubao_cloud"),
            "voice_chat_tts_backend": str(plan.get("tts_backend") or "doubao_cloud"),
        }
        updates.update(config_updates)
        key_line = ""
        if plan.get("cloud_key_needed"):
            key_line = self._voice_key_summary()
        if not self._write_voice_config(updates):
            return
        installed = "、".join(self._voice_installed_titles) or "本地语音组件"
        lines = [
            f"语音：本地语音组件已安装（{installed}）",
            f"引擎：识别 {updates['voice_chat_asr_backend']}，合成 {updates['voice_chat_tts_backend']}",
            "安装后请重启语音对话或重启桌宠生效；GPT-SoVITS 还需在设置里选择参考音频与参考文本。",
        ]
        if key_line:
            lines.append(key_line)
        self._voice_summary_lines = lines
        self._go_to_summary()

    def _on_voice_retry_clicked(self) -> None:
        if self._voice_busy or not self._voice_jobs_remaining:
            return
        self._hide_voice_warning()
        self._set_voice_busy(True)
        self._start_next_voice_pack()

    def _on_voice_cancel_clicked(self) -> None:
        job = self._voice_job
        if not self._voice_busy or job is None:
            return
        self.voice_cancel_button.setEnabled(False)
        self.voice_local_progress_label.setText("正在取消下载…")
        try:
            job.cancel()
        except Exception:
            log.exception("取消语音组件下载失败")

    def _on_voice_continue_clicked(self) -> None:
        if self._voice_busy:
            return
        self._hide_voice_warning()
        plan = self._voice_plan or self._local_voice_plan()
        note = (f"说明：语音包未完成安装（{self._voice_last_error or '未知原因'}）；"
                "可稍后到 设置 → 模型与 API 重试下载或离线导入。")
        self._save_local_selection(plan, note)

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
