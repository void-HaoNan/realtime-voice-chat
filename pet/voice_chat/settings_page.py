# -*- coding: utf-8 -*-
"""实时语音对话设置页（独立模块，装配接线归 settings_voice_chat_domain）。

配置键（蓝图 §5.1，顶层平铺，前缀 ``voice_chat_``）：
    voice_chat_enabled / _interrupt_enabled / _bubble_enabled
    voice_chat_asr_backend / _asr_url / _asr_language / _asr_service_dir /
    _asr_autostart / _asr_model_dir / _asr_device
    voice_chat_tts_backend / _tts_url / _tts_model_gpt / _tts_model_sovits /
    _tts_ref_audio / _tts_ref_text / _tts_language / _tts_voice
    voice_chat_input_device / _output_device
    voice_chat_endpoint_short_ms / _endpoint_long_ms / _endpoint_rms
    voice_chat_context_turns / _context_chars
    voice_chat_wake_word_enabled / _wake_word / _scene_assist_enabled
    voice_chat_style_prompt（语音口语风格提示词，可编辑）

场景设定（在哪演、身边有谁）统一由「AI 与对话 → 场景」的场景卡承载，聊天与语音
共用同一份；旧版 ``voice_chat_scene_prompt`` 已下线（不再有界面入口），仅在没有
场景卡时由语音工厂作为旧配置兼容回退读取。

云密钥不进 config：走 ``pet.tts_secrets``（secret_ref ``voice_chat/doubao_key``，钥匙串
service ``dsh-pet-standalone``）。输入框只做一次性投递，保存后立即清空、从不回显已存的
密钥；行提示只说「已保存 / 还没设置 / 没能保存上」。

本页按「行为 / 识别 / 合成」拆成三组行：``apply_behavior_to_config()`` 写开关/设备等
行为键（由「语音对话」域调用）；``apply_asr_to_config()`` 写识别服务键（归语音对话模块，
仅其激活时由对话框写回）；``apply_tts_to_config()`` 写合成服务键与豆包密钥（语音报时与
语音对话共享，页面存在即写回）；``apply_to_config()`` 只写行为键。
人设提示词与模型 API Key 分别归「AI 与对话 · 人设」和「模型与 API · 对话模型」，
场景卡归「AI 与对话 · 场景」，本页不再有重复入口。

设备枚举：输入走 ``mic.MicSource.devices()``（winmm waveIn）；输出走
``sound_winmm.default_api().output_devices()``（winmm waveOutGetCapsW）。
设备枚举在构造设置页时做一次，热插拔后重开设置页即刷新。

自含 QWidget：构造、``apply_to_config``、``refresh_from_config`` 都不依赖
对话框（页可独立构造）。由 settings_voice_chat_domain.py 在「语音对话」域装配并参与
``_write_config`` 保存（带 ``is_active("voice_chat")`` 闸）。
"""

from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from realtime_voice_chat.language_options import (
    asr_language_hint,
    asr_language_options,
    resolve_language_option,
    tts_language_hint,
    tts_language_options,
)
from realtime_voice_chat.service import VOICE_STYLE_SUFFIX

from .. import tts_secrets
from ..settings_widgets import (
    BrowserSpinBox,
    ModernSelect,
    SettingRow,
    ToggleSwitch,
    lock_label_height,
)

#: 豆包云密钥的钥匙串引用（蓝图 §5.1；与 config 键无关，明文不落配置文件）
DOUBAO_KEY_REF = "voice_chat/doubao_key"
#: 旧版语音对话 LLM 密钥的钥匙串引用：UI/保存已迁到「模型与 API · 对话模型」的当前服务商
#: 配置；常量保留供运行期兼容读取老用户的钥匙串值（不再有界面入口）。
#: 清空对话记忆行键（UI-only，不是 config 键）
VOICE_CONTEXT_CLEAR_ROW_KEY = "voice_chat_clear_context"
#: 跨进程清空上下文后的通知标记（配置目录内运行时文件，不写 config 键）
CONTEXT_CLEAR_MARKER_NAME = "voice-chat-context.cleared"

#: 页级兜底默认值
DEFAULT_ASR_BACKEND = "doubao_cloud"
DEFAULT_TTS_BACKEND = "doubao_cloud"
DEFAULT_ASR_LANGUAGE = "zh"
DEFAULT_TTS_LANGUAGE = "zh"
DEFAULT_TTS_URL = "http://127.0.0.1:9880"
DEFAULT_INTERRUPT = True
DEFAULT_BUBBLE = True
DEFAULT_ENDPOINT_SHORT_MS = 160
DEFAULT_ENDPOINT_LONG_MS = 450
DEFAULT_ENDPOINT_RMS = 300
DEFAULT_CONTEXT_TURNS = 12
DEFAULT_CONTEXT_CHARS = 4000
DEFAULT_PET_VOLUME = 100
PET_VOLUME_RANGE = (0, 100)
DEVICE_DEFAULT = -1
ENDPOINT_SHORT_RANGE = (0, 10000)
ENDPOINT_LONG_RANGE = (0, 10000)
ENDPOINT_RMS_RANGE = (20, 32768)
CONTEXT_TURNS_RANGE = (1, 60)
CONTEXT_CHARS_RANGE = (1000, 50000)

HW_RECOMMEND_ROW_KEY = "voice_chat_hw_recommend"
INSTALL_GUIDE_NAME = "GPT-SOVITS-安装指引.md"
logger = logging.getLogger("dsh-pet-standalone")

ASR_BACKENDS = (
    ("doubao_cloud", "豆包云（免安装）"),
    ("qwen3", "Qwen3-ASR（本地）"),
    ("whisper", "faster-whisper（本地）"),
)
ASR_DEVICES = (
    ("auto", "自动（优先显卡）"),
    ("cpu", "只用处理器"),
    ("cuda", "显卡加速"),
)
TTS_BACKENDS = (
    ("doubao_cloud", "豆包云（免安装）"),
    ("gpt_sovits", "GPT-SoVITS（本地）"),
)
ASR_LANGUAGES = asr_language_options("doubao_cloud")
TTS_LANGUAGES = tts_language_options("doubao_cloud")

SECRET_HINT = "只存系统凭据库，不写进设置文件"
def clean_choice(value, choices, default: str) -> str:
    """下拉值清洗：不在清单里（手改配置/旧值）一律回落默认，绝不抛异常。"""
    text = str(value or "").strip()
    return text if text in {key for key, _ in choices} else default


def install_guide_path() -> Path:
    """GPT-SoVITS 安装指引文档路径（仓库根目录，随源码运行）。"""
    return Path(__file__).resolve().parents[2] / INSTALL_GUIDE_NAME


def open_install_guide(parent=None) -> bool:
    """用系统默认程序打开安装指引（Windows os.startfile）；失败返回 False。"""
    path = install_guide_path()
    startfile = getattr(os, "startfile", None)
    if startfile is None or not path.exists():
        logger.warning("无法打开安装指引：%s", path)
        return False
    try:
        startfile(str(path))
    except OSError as exc:
        logger.warning("打开安装指引失败：%s", exc)
        return False
    return True


def hw_recommendation_text(config) -> str:
    """设置页顶部显卡推荐文案（纯函数）：读 factory 写入的 voice_chat_hw_* 缓存。"""
    if config is None:
        get = lambda key, default=None: default  # noqa: E731
    else:
        get = config.get
    name = clean_text(get("voice_chat_hw_gpu_name", ""))
    try:
        vram_mb = int(get("voice_chat_hw_vram_mb", -1))
    except (TypeError, ValueError):
        vram_mb = -1
    if vram_mb < 0 and not name:
        return "未探测显卡（启用语音对话后自动探测）"
    if bool(get("voice_chat_hw_local_recommended", False)):
        gb = ""
        if vram_mb > 0:
            gb = f" {max(1, int(round(vram_mb / 1024)))}GB"
        return f"检测到 {name}{gb}，推荐本地 GPT-SoVITS v5"
    return "未检测到满足条件的 NVIDIA 显卡（≥6GB），默认使用豆包云"


def clean_text(value) -> str:
    return str(value or "").strip()


def clean_int(value, default: int, bounds: tuple[int, int]) -> int:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    low, high = bounds
    return min(max(number, low), high)


def clean_flag(value, default: bool) -> bool:
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "yes", "on"}:
            return True
        if text in {"0", "false", "no", "off", ""}:
            return False
        return default
    if value is None:
        return default
    return bool(value)


def clean_device_id(value) -> int:
    """设备序号：留空/非法一律 ``-1``（系统默认）；合法值归一成 int。"""
    if value is None or value == "" or isinstance(value, bool):
        return DEVICE_DEFAULT
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return DEVICE_DEFAULT


def input_devices() -> list[tuple[int, str]]:
    """winmm waveIn 设备清单；非 Windows/驱动异常时返回空表（只剩「系统默认」）。"""
    try:
        from realtime_voice_chat.mic import MicSource

        return [(int(index), str(name)) for index, name in MicSource.devices()]
    except Exception:
        return []


def output_devices() -> list[tuple[int, str]]:
    """winmm waveOut 设备清单；非 Windows/驱动异常时返回空表（只剩「系统默认」）。"""
    try:
        from .. import sound_winmm

        api = sound_winmm.default_api()
        if api is None:
            return []
        return [(int(index), str(name)) for index, name in api.output_devices()]
    except Exception:
        return []


class VoiceChatSettingsPage(QWidget):
    """自含语音对话设置页（可独立构造/保存/回读）。"""

    tts_backend_changed = Signal(str)
    asr_backend_changed = Signal(str)

    def __init__(self, config, parent: QWidget | None = None):
        super().__init__(parent)
        self.config = config
        self.rows: dict[str, SettingRow] = {}
        self._domain_widgets: list[QWidget] = []
        self._behavior_widgets: list[QWidget] = []
        self._model_widgets: list[QWidget] = []
        self._input_devices = input_devices()
        self._output_devices = output_devices()

        self._last_asr_backend = ""

        # ---- 基础设置 ----
        self.enabled_check = ToggleSwitch(self)
        self.interrupt_check = ToggleSwitch(self)
        self.bubble_check = ToggleSwitch(self)
        # ---- 唤醒与旁听（语音场景理解，2026-12-25）----
        self.wake_enabled_check = ToggleSwitch(self)
        self.wake_enabled_check.toggled.connect(self._refresh_dependencies)
        self.wake_word_edit = QLineEdit(self)
        self.wake_word_edit.setPlaceholderText("留空使用桌宠名字")
        self.scene_assist_check = ToggleSwitch(self)
        # ---- 语音风格（2026-12-25 用户指令：写入人设/系统提示词的内容都要可编辑；
        # 2026-12-26 收口：场景设定统一归「AI 与对话 → 场景」的场景卡，本页只留口语风格）----
        self.style_prompt_edit = QPlainTextEdit(self)
        self.style_prompt_edit.setMinimumSize(320, 80)
        self.style_prompt_edit.setMaximumHeight(160)
        self.style_prompt_edit.setPlaceholderText("留空使用内置的语音口语风格")
        self.clear_context_btn = QPushButton("清空对话记忆", self)
        self.clear_context_btn.setObjectName("voiceChatClearContext")
        self.clear_context_btn.setToolTip("清空已保存的语音对话上下文（正在运行的语音对话会立即同步）")
        self.clear_context_btn.clicked.connect(self._on_clear_context)
        self.clear_context_status = QLabel("", self)
        self.clear_context_status.setObjectName("voiceChatClearContextStatus")
        self.clear_context_status.setWordWrap(True)
        clear_context_box = QWidget(self)
        clear_context_layout = QHBoxLayout(clear_context_box)
        clear_context_layout.setContentsMargins(0, 0, 0, 0)
        clear_context_layout.setSpacing(8)
        # 按钮放盒尾（最右），状态文案放左侧弹性区：整行控件右对齐时按钮右缘与开关/下拉框齐平。
        clear_context_layout.addWidget(self.clear_context_status, 1)
        clear_context_layout.addWidget(self.clear_context_btn, 0)
        self.pet_volume_spin = BrowserSpinBox(self)
        self.pet_volume_spin.setRange(0, 100)
        self.pet_volume_spin.setSuffix(" %")

        # ---- 语音识别 ----
        self.asr_backend_select = ModernSelect(self, width=230)
        for key, label in ASR_BACKENDS:
            self.asr_backend_select.addItem(label, key)
        self.asr_backend_select.currentIndexChanged.connect(self._refresh_dependencies)
        self.asr_url_edit = QLineEdit(self)
        self.asr_url_edit.setPlaceholderText("如 http://127.0.0.1:8001")
        self.asr_language_select = ModernSelect(self, width=170)
        for key, label in ASR_LANGUAGES:
            self.asr_language_select.addItem(label, key)
        self.asr_service_dir_edit = QLineEdit(self)
        self.asr_service_dir_edit.setPlaceholderText("本地识别服务目录（留空用自带）")
        self.asr_autostart_check = ToggleSwitch(self)
        self.asr_model_dir_edit = QLineEdit(self)
        self.asr_model_dir_edit.setPlaceholderText("模型目录（留空自动查找）")
        self.asr_device_select = ModernSelect(self, width=170)
        for key, label in ASR_DEVICES:
            self.asr_device_select.addItem(label, key)

        # ---- 语音合成 ----
        self.tts_backend_select = ModernSelect(self, width=230)
        for key, label in TTS_BACKENDS:
            self.tts_backend_select.addItem(label, key)
        self.tts_backend_select.currentIndexChanged.connect(self._refresh_dependencies)
        self.tts_url_edit = QLineEdit(self)
        self.tts_url_edit.setPlaceholderText("如 http://127.0.0.1:9880")
        self.tts_autostart_check = ToggleSwitch(self)
        self.tts_service_dir_edit = QLineEdit(self)
        self.tts_service_dir_edit.setPlaceholderText("GPT-SoVITS 整合包目录（留空不管理）")
        self.tts_model_gpt_edit = QLineEdit(self)
        self.tts_model_gpt_edit.setPlaceholderText("选择 .ckpt 文件")
        self.tts_model_sovits_edit = QLineEdit(self)
        self.tts_model_sovits_edit.setPlaceholderText("选择 .pth 文件")
        self.tts_ref_audio_edit = QLineEdit(self)
        self.tts_ref_audio_edit.setPlaceholderText("3–10 秒人声 wav")
        self.tts_ref_text_edit = QPlainTextEdit(self)
        self.tts_ref_text_edit.setMinimumSize(280, 56)
        self.tts_ref_text_edit.setMaximumHeight(110)
        self.tts_ref_text_edit.setPlaceholderText("参考音频里说的那句话")
        self.tts_model_gpt_box, self.tts_model_gpt_browse = self._make_path_picker(
            self.tts_model_gpt_edit, "选择 GPT 权重文件",
            "GPT 权重 (*.ckpt);;所有文件 (*)", "voiceChatTtsModelGptBrowse")
        self.tts_model_sovits_box, self.tts_model_sovits_browse = self._make_path_picker(
            self.tts_model_sovits_edit, "选择 SoVITS 权重文件",
            "SoVITS 权重 (*.pth);;所有文件 (*)", "voiceChatTtsModelSovitsBrowse")
        self.tts_ref_audio_box, self.tts_ref_audio_browse = self._make_path_picker(
            self.tts_ref_audio_edit, "选择参考音频",
            "音频文件 (*.wav *.mp3 *.flac);;所有文件 (*)", "voiceChatTtsRefAudioBrowse")
        self.tts_language_select = ModernSelect(self, width=170)
        for key, label in TTS_LANGUAGES:
            self.tts_language_select.addItem(label, key)
        self.tts_voice_edit = QLineEdit(self)
        self.tts_voice_edit.setPlaceholderText("豆包音色 ID，留空用默认")

        # ---- 云密钥（只进钥匙串）----
        self.secret_edit = QLineEdit(self)
        self.secret_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.secret_edit.setPlaceholderText("粘贴豆包 API Key（留空不变）")
        self.secret_state_label = QLabel("", self)
        self.secret_state_label.setObjectName("settingHint")
        self.secret_state_label.setFixedWidth(84)
        self.secret_state_label.setWordWrap(False)
        self.secret_clear_btn = QPushButton("清除", self)
        self.secret_clear_btn.setObjectName("voiceChatSecretClear")
        self.secret_clear_btn.setToolTip("清除已保存的云密钥")
        self.secret_clear_btn.clicked.connect(self._on_secret_clear)
        secret_box = QWidget(self)
        secret_layout = QHBoxLayout(secret_box)
        secret_layout.setContentsMargins(0, 0, 0, 0)
        secret_layout.setSpacing(8)
        secret_layout.addWidget(self.secret_edit)
        secret_layout.addWidget(self.secret_state_label)
        secret_layout.addWidget(self.secret_clear_btn)

        # ---- 设备 ----
        self.input_device_select = ModernSelect(self, width=280)
        self.output_device_select = ModernSelect(self, width=280)

        # ---- 端点（断句）----
        self.endpoint_short_ms_spin = BrowserSpinBox(self)
        self.endpoint_short_ms_spin.setRange(*ENDPOINT_SHORT_RANGE)
        self.endpoint_short_ms_spin.setSuffix(" ms")
        self.endpoint_short_ms_spin.setToolTip("停顿多久算一句话暂告一段（短句抢先回复）")
        self.endpoint_long_ms_spin = BrowserSpinBox(self)
        self.endpoint_long_ms_spin.setRange(*ENDPOINT_LONG_RANGE)
        self.endpoint_long_ms_spin.setSuffix(" ms")
        self.endpoint_long_ms_spin.setToolTip("停顿多久算这句话说完了")
        self.endpoint_rms_spin = BrowserSpinBox(self)
        self.endpoint_rms_spin.setRange(*ENDPOINT_RMS_RANGE)
        self.endpoint_rms_spin.setToolTip("环境噪声大就调高；太低会把噪声当成说话")

        # ---- 上下文窗口 ----
        self.context_turns_spin = BrowserSpinBox(self)
        self.context_turns_spin.setRange(*CONTEXT_TURNS_RANGE)
        self.context_turns_spin.setSuffix(" 轮")
        self.context_turns_spin.setToolTip("语音对话保留最近多少轮问答作为上下文")
        self.context_chars_spin = BrowserSpinBox(self)
        self.context_chars_spin.setRange(*CONTEXT_CHARS_RANGE)
        self.context_chars_spin.setSingleStep(500)
        self.context_chars_spin.setSuffix(" 字")
        self.context_chars_spin.setToolTip("语音对话上下文最多保留多少字符")

        # ---- 显卡推荐 ----
        self.hw_recommend_label = QLabel("", self)
        self.hw_recommend_label.setObjectName("voiceChatHwRecommendText")
        self.hw_recommend_label.setWordWrap(True)
        lock_label_height(self.hw_recommend_label, lines=2)
        self.hw_guide_btn = QPushButton("安装指引", self)
        self.hw_guide_btn.setObjectName("voiceChatHwInstallGuide")
        self.hw_guide_btn.setToolTip("打开本地 GPT-SoVITS 安装指引（含下载链接与 nvidia50 版说明）")
        self.hw_guide_btn.clicked.connect(self._on_open_install_guide)
        hw_box = QWidget(self)
        hw_layout = QHBoxLayout(hw_box)
        hw_layout.setContentsMargins(0, 0, 0, 0)
        hw_layout.setSpacing(8)
        hw_layout.addWidget(self.hw_recommend_label, 1)
        hw_layout.addWidget(self.hw_guide_btn)

        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(0, 0, 0, 0)
        self._root.setSpacing(14)
        self._assemble_layout(hw_box, clear_context_box, secret_box)

        self.refresh_from_config()

    # ------------------------------------------------------------ 布局装配
    def _assemble_layout(self, hw_box, clear_context_box, secret_box) -> None:
        behavior = self._behavior_widgets
        model = self._model_widgets

        self._section("基础设置", behavior)
        for row in (
            self._row("voice_chat_enabled", "启用语音对话",
                      "打开后立刻生效：对着麦克风说话，桌宠用语音回你。要彻底停用整个模块"
                      "（重启后不再加载语音服务），在「功能」页关闭「语音对话」。",
                      self.enabled_check),
            self._row("voice_chat_interrupt_enabled", "允许插话打断",
                      "桌宠朗读时你开口，它立刻停下来听。保存后生效（正在进行的语音对话会重新接入）。",
                      self.interrupt_check),
            self._row("voice_chat_bubble_enabled", "回复气泡",
                      "朗读的同时在头顶显示文字。", self.bubble_check),
            self._row("pet_volume", "桌宠音量",
                      "桌宠的总音量：点击、碰撞等音效与语音对话都按这个系数缩放；"
                      "报时与朗读在「语音」页单独调。",
                      self.pet_volume_spin),
            self._row("voice_chat_context_turns", "上下文轮数",
                      "语音对话记住最近多少轮问答；越大越连贯，也越占用生成时间。",
                      self.context_turns_spin),
            self._row("voice_chat_context_chars", "上下文字符上限",
                      "语音对话上下文最多保留多少字符；超出后从最早的问答开始丢弃。",
                      self.context_chars_spin),
            self._row(VOICE_CONTEXT_CLEAR_ROW_KEY, "清空对话记忆",
                      "清空已保存的语音对话上下文；运行中的语音对话会立即同步，下次开启从空白开始。",
                      clear_context_box),
        ):
            self._mount(row, behavior)

        self._section("唤醒与旁听", behavior)
        for row in (
            self._row("voice_chat_wake_word_enabled", "只叫名字才回应",
                      "开启后，先叫它的名字才回应，没叫名字的话当没听见；关闭后说什么都会回应。",
                      self.wake_enabled_check),
            self._row("voice_chat_wake_word", "唤醒词",
                      "叫这个词才唤醒；留空用桌宠当前的名字。",
                      self.wake_word_edit),
            self._row("voice_chat_scene_assist_enabled", "旁听时给提示",
                      "你在跟别人或别的助手说话时，它不抢话，只在确实有用时用一句很短的话"
                      "补充知识点或提醒；不打断你。",
                      self.scene_assist_check),
        ):
            self._mount(row, behavior)

        # 场景卡是聊天与语音共用的唯一场景入口，本页不再重复放场景提示词；
        # 这里只留语音口语风格（语气/句式/长度，不与人设重复）。
        self._section("语音风格", behavior)
        for row in (
            self._row("voice_chat_style_prompt", "语音口语风格",
                      "只影响语音对话的语气、句式和长度；人设和场景卡分别在「人设」「场景」里改"
                      "（聊天与语音共用）。可直接编辑，留空或保持默认用内置内容。",
                      self.style_prompt_edit, stacked=True),
        ):
            self._mount(row, behavior)

        self._section("设备", behavior)
        for row in (
            self._row("voice_chat_input_device", "麦克风",
                      "用哪只麦收音；默认跟随 Windows。", self.input_device_select),
            self._row("voice_chat_output_device", "扬声器",
                      "用哪个扬声器出声；默认跟随 Windows。设备热插拔后重开设置页刷新列表。",
                      self.output_device_select),
        ):
            self._mount(row, behavior)

        self._section("断句与灵敏度", behavior)
        for row in (
            self._row("voice_chat_endpoint_short_ms", "短句停顿",
                      "停顿这么久就先抢着回一句。保存后生效（正在进行的语音对话会重新接入）。",
                      self.endpoint_short_ms_spin),
            self._row("voice_chat_endpoint_long_ms", "整句停顿",
                      "停顿这么久就算你说完了。保存后生效（正在进行的语音对话会重新接入）。",
                      self.endpoint_long_ms_spin),
            self._row("voice_chat_endpoint_rms", "说话音量阈值",
                      "低于这个音量算安静；环境吵就调高（不低于 20）。保存后生效。",
                      self.endpoint_rms_spin),
        ):
            self._mount(row, behavior)

        # ---- 模型/服务行（由「语音对话」域认领装配；这里保留供独立构造/测试）----
        self._section("语音识别", model)
        for row in (
            self._row("voice_chat_asr_backend", "识别引擎",
                      "豆包云免安装；本地识别需先备好模型，不用云凭据。",
                      self.asr_backend_select),
            self._row("voice_chat_asr_url", "识别服务地址",
                      "本地识别服务地址；豆包云不用填。",
                      self.asr_url_edit),
            self._row("voice_chat_asr_language", "识别语言",
                      asr_language_hint(DEFAULT_ASR_BACKEND),
                      self.asr_language_select),
            self._row("voice_chat_asr_service_dir", "本地服务目录",
                      "本地识别服务目录；留空用桌宠自带服务。",
                      self.asr_service_dir_edit),
            self._row("voice_chat_asr_autostart", "服务随桌宠启停",
                      "开启语音对话时自动拉起本地识别服务，退出时停掉。",
                      self.asr_autostart_check),
            self._row("voice_chat_asr_model_dir", "模型目录",
                      "识别模型目录；留空自动查找缓存。",
                      self.asr_model_dir_edit),
            self._row("voice_chat_asr_device", "识别设备",
                      "自动优先用显卡；也可只用处理器或指定显卡。",
                      self.asr_device_select),
        ):
            self._mount(row, model)

        self._section("语音合成", model)
        for row in (
            self._row("voice_chat_tts_backend", "合成引擎",
                      "桌宠用哪副嗓子；本地合成需备好权重与参考音频。",
                      self.tts_backend_select),
            self._row("voice_chat_tts_voice", "豆包音色",
                      "云合成的音色 ID；留空用默认音色。", self.tts_voice_edit),
            self._row("voice_chat_tts_url", "合成服务地址",
                      "本地 GPT-SoVITS 服务地址（api_v2）。", self.tts_url_edit),
            self._row("voice_chat_tts_autostart", "服务随桌宠启停",
                      "开启语音对话时自动拉起；外部自启的不接管。",
                      self.tts_autostart_check),
            self._row("voice_chat_tts_service_dir", "GPT-SoVITS 安装目录",
                      "GPT-SoVITS 整合包根目录（含 runtime 与 api_v2.py）。",
                      self.tts_service_dir_edit),
            self._row("voice_chat_tts_ref_audio", "参考音频（3–10 秒清晰人声）",
                      "参考音频选 3–10 秒清晰人声，决定桌宠说话音色。",
                      self.tts_ref_audio_box),
            self._row("voice_chat_tts_ref_text", "参考文本（逐字对齐）",
                      "参考音频里说的那句话，需逐字对齐。",
                      self.tts_ref_text_edit, stacked=True),
            self._row("voice_chat_tts_language", "合成语言",
                      tts_language_hint(DEFAULT_TTS_BACKEND),
                      self.tts_language_select),
            self._row("voice_chat_tts_model_gpt", "GPT 权重文件",
                      "选择或填写 GPT 权重文件（.ckpt），与 SoVITS 权重配套决定音色。",
                      self.tts_model_gpt_box),
            self._row("voice_chat_tts_model_sovits", "SoVITS 权重文件",
                      "选择或填写 SoVITS 权重文件（.pth），与 GPT 权重配套。",
                      self.tts_model_sovits_box),
            self._row(HW_RECOMMEND_ROW_KEY, "显卡探测",
                      "自动探测显卡；选本地合成需填好参考音频。",
                      hw_box, stacked=True),
            self._row("voice_chat_doubao_key", "豆包 API Key",
                      SECRET_HINT, secret_box),
        ):
            self._mount(row, model)
        self._root.addStretch(1)

    def _make_path_picker(self, edit: QLineEdit, caption: str, filters: str,
                          object_name: str) -> tuple[QWidget, QPushButton]:
        """给路径输入框配一个「浏览…」按钮；用户也可直接在输入框里填写/覆盖。"""
        box = QWidget(self)
        layout = QHBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(edit)
        button = QPushButton("浏览…", box)
        button.setObjectName(object_name)
        button.setAccessibleName(caption)
        button.setToolTip(caption)
        button.clicked.connect(lambda: self._pick_tts_path(edit, caption, filters))
        layout.addWidget(button)
        return box, button

    def _pick_tts_path(self, edit: QLineEdit, caption: str, filters: str) -> None:
        start = edit.text().strip()
        path, _selected = QFileDialog.getOpenFileName(self, caption, start, filters)
        if path:
            edit.setText(path)

    def _section(self, title: str, bucket: list[QWidget]) -> None:
        label = QLabel(title, self)
        label.setObjectName("sectionTitle")
        label.setWordWrap(True)
        self._root.addWidget(label)
        bucket.append(label)
        self._domain_widgets.append(label)

    def _mount(self, widget: QWidget, bucket: list[QWidget]) -> None:
        self._root.addWidget(widget)
        bucket.append(widget)
        self._domain_widgets.append(widget)

    def domain_widgets(self) -> list[QWidget]:
        """全部显示单元（行为 + 模型），按页内创建序；保留供独立页测试兼容。"""
        return list(self._domain_widgets)

    def behavior_widgets(self) -> list[QWidget]:
        """「语音对话」域的行为行显示单元（创建序 = 显示序，不含模型/服务行）。"""
        return list(self._behavior_widgets)

    def model_widgets(self) -> list[QWidget]:
        """「模型与 API」域的识别/合成显示单元（行由该域按行键认领）。"""
        return list(self._model_widgets)

    # ------------------------------------------------------------ 行与显隐
    def _row(self, key: str, title: str, hint: str, control: QWidget,
             *, stacked: bool = False) -> SettingRow:
        row = SettingRow(key, title, hint, control, stacked=stacked)
        self.rows[key] = row
        return row

    def _on_open_install_guide(self) -> None:
        if not open_install_guide(self):
            text = hw_recommendation_text(self.config) + "（未能打开安装指引）"
            self.hw_recommend_label.setText(text)
            self.hw_recommend_label.setToolTip(text)

    def _confirm(self, title: str, text: str, ok_label: str = "") -> bool:
        _ = ok_label
        answer = QMessageBox.question(
            self,
            title,
            text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _on_clear_context(self) -> None:
        """删掉持久化的语音上下文文件（UI-only 动作：不产生任何 config 键）。"""
        if not self._confirm(
                "清空对话记忆",
                "确定清空已保存的语音对话记忆吗？清空后无法恢复。"):
            return
        from realtime_voice_chat.context import clear_history_file, context_file_path

        path = context_file_path(self.config)
        if path is None:
            self.clear_context_status.setText("未找到配置目录，未能清空")
            return
        if clear_history_file(path):
            self._notify_context_cleared(path)
            self.clear_context_status.setText("已清空（正在运行的语音对话也会立即同步）")
        else:
            self.clear_context_status.setText("清空失败：请稍后重试")

    def _notify_context_cleared(self, history_path: Path) -> None:
        app_mod = sys.modules.get("pet.app")
        handler = getattr(app_mod, "_notify_voice_chat_context_cleared", None)
        if callable(handler):
            try:
                if handler():
                    return
            except Exception:
                logger.debug("同步运行中的语音对话上下文失败", exc_info=True)
        marker = Path(history_path).with_name(CONTEXT_CLEAR_MARKER_NAME)
        try:
            marker.write_text(str(time.time()), encoding="utf-8")
        except OSError:
            logger.warning("写入语音对话上下文清空标记失败：%s", marker)

    def _refresh_hw_recommendation(self) -> None:
        label = getattr(self, "hw_recommend_label", None)
        if label is not None:
            text = hw_recommendation_text(self.config)
            label.setText(text)
            label.setToolTip(text)

    def _refresh_dependencies(self) -> None:
        """按后端编排行显隐并刷新密钥状态。"""
        tts_backend = clean_choice(
            self.tts_backend_select.currentData(), TTS_BACKENDS, DEFAULT_TTS_BACKEND)
        asr_backend = clean_choice(
            self.asr_backend_select.currentData(), ASR_BACKENDS, DEFAULT_ASR_BACKEND)
        local_tts = tts_backend == "gpt_sovits"
        cloud_tts = tts_backend == "doubao_cloud"
        local_asr = asr_backend != "doubao_cloud"

        self._set_row_visible("voice_chat_tts_voice", cloud_tts)
        for key in (
            "voice_chat_tts_url",
            "voice_chat_tts_autostart",
            "voice_chat_tts_service_dir",
            "voice_chat_tts_model_gpt",
            "voice_chat_tts_model_sovits",
            "voice_chat_tts_ref_audio",
            "voice_chat_tts_ref_text",
        ):
            self._set_row_visible(key, local_tts)
        for key in (
            "voice_chat_asr_url",
            "voice_chat_asr_service_dir",
            "voice_chat_asr_autostart",
            "voice_chat_asr_model_dir",
            "voice_chat_asr_device",
        ):
            self._set_row_visible(key, local_asr)
        if asr_backend == "qwen3":
            self.asr_model_dir_edit.setPlaceholderText(
                "Qwen3-ASR 模型目录（留空自动查找）")
            self.asr_url_edit.setPlaceholderText("如 http://127.0.0.1:8002")
        else:
            self.asr_model_dir_edit.setPlaceholderText("模型目录（留空自动查找）")
            self.asr_url_edit.setPlaceholderText("如 http://127.0.0.1:8001")
        self._sync_language_row(
            self.asr_language_select, "voice_chat_asr_language",
            asr_language_options(asr_backend), asr_language_hint(asr_backend))
        self._sync_language_row(
            self.tts_language_select, "voice_chat_tts_language",
            tts_language_options(tts_backend), tts_language_hint(tts_backend))
        self._set_row_visible(
            "voice_chat_doubao_key", cloud_tts or asr_backend == "doubao_cloud")
        self._set_row_visible(
            "voice_chat_wake_word", self.wake_enabled_check.isChecked())
        self.tts_backend_changed.emit(tts_backend)
        if asr_backend != self._last_asr_backend:
            self._last_asr_backend = asr_backend
            self.asr_backend_changed.emit(asr_backend)
        self._refresh_secret_state()

    def _sync_language_row(self, select, row_key: str, options, hint: str) -> None:
        """后端变化时重建语言选项并同步该行说明（不可用的旧值回落 zh）。"""
        self._reload_language_select(select, options, select.currentData() or "zh")
        row = self.rows.get(row_key)
        if row is not None:
            row.hint_label.setText(hint)
            row.hint_label.setToolTip(hint)
            control = getattr(row, "control", None)
            if control is not None:
                control.setAccessibleDescription(hint)

    @staticmethod
    def _reload_language_select(select, options, current) -> None:
        code = resolve_language_option(options, current, "zh")
        select.blockSignals(True)
        select.clear()
        for key, label in options:
            select.addItem(label, key)
        select.setCurrentData(code)
        select.blockSignals(False)
        try:
            width = max(170, min(int(select.suggestedWidth()), 236))
        except Exception:  # noqa: BLE001 - 测试替身/未安装字体时保持默认宽度
            width = 170
        select.setFixedWidth(width)

    def _set_row_visible(self, key: str, visible: bool) -> None:
        row = self.rows.get(key)
        if row is not None:
            row.setVisible(visible)

    def _refresh_secret_state(self) -> None:
        row = self.rows.get("voice_chat_doubao_key")
        if row is not None:
            # 说明文字保持固定，密钥状态放进固定宽度的独立标签，避免行高随文字变化。
            row.hint_label.setText(SECRET_HINT)
            row.hint_label.setToolTip(SECRET_HINT)
        state_text = self._secret_state(DOUBAO_KEY_REF)
        label = getattr(self, "secret_state_label", None)
        if label is not None:
            short = {"已保存": "已保存", "还没设置": "未设置"}.get(state_text, "仅内存")
            label.setText(short)
            label.setToolTip(state_text)

    @staticmethod
    def _secret_state(ref: str = DOUBAO_KEY_REF) -> str:
        if not tts_secrets.get(ref):
            return "还没设置"
        if tts_secrets.persisted(ref):
            return "已保存"
        return "没能保存上（只在本进程内存，重启就没了）"

    def _pet_display_name(self) -> str:
        """当前桌宠显示名（唤醒词留空时的默认叫法）；取不到返回空串。"""
        config = self.config
        if config is None:
            return ""
        try:
            char_id = str(config.get("character", "") or "").strip()
            resolver = getattr(config, "character_display_name", None)
            if char_id and callable(resolver):
                return str(resolver(char_id) or char_id).strip()
        except Exception:  # noqa: BLE001 - 测试替身/无目录时保持占位文案
            return ""
        return ""

    # ------------------------------------------------------------ 设备清单
    def _reload_device_select(
        self, select: ModernSelect, devices: list[tuple[int, str]], current: int
    ) -> None:
        select.blockSignals(True)
        select.clear()
        select.addItem("系统默认（跟随 Windows）", DEVICE_DEFAULT)
        for data, label in devices:
            select.addItem(str(label), data)
        if current >= 0 and select.findData(current) < 0:
            select.addItem(f"当前已存（未检测到）：设备 {current}", current)
        select.setCurrentData(current)
        select.blockSignals(False)

    # ------------------------------------------------------------ 配置读写
    def refresh_from_config(self) -> None:
        """从 config 回读全部控件（只读不写；密钥永不回显）。"""
        if self.config is None:
            return
        get = self.config.get

        self.enabled_check.setChecked(clean_flag(get("voice_chat_enabled", False), False))
        self.interrupt_check.setChecked(
            clean_flag(get("voice_chat_interrupt_enabled", DEFAULT_INTERRUPT), DEFAULT_INTERRUPT))
        self.bubble_check.setChecked(
            clean_flag(get("voice_chat_bubble_enabled", DEFAULT_BUBBLE), DEFAULT_BUBBLE))
        self.wake_enabled_check.setChecked(
            clean_flag(get("voice_chat_wake_word_enabled", False), False))
        self.wake_word_edit.setText(clean_text(get("voice_chat_wake_word", "")))
        self.scene_assist_check.setChecked(
            clean_flag(get("voice_chat_scene_assist_enabled", True), True))
        self.style_prompt_edit.setPlainText(
            clean_text(get("voice_chat_style_prompt", "")) or VOICE_STYLE_SUFFIX)
        pet_name = self._pet_display_name()
        if pet_name:
            self.wake_word_edit.setPlaceholderText(f"留空使用桌宠名字（{pet_name}）")
            hint = f"叫这个词才唤醒；留空用桌宠当前的名字（{pet_name}）。"
            row = self.rows.get("voice_chat_wake_word")
            if row is not None:
                row.hint_label.setText(hint)
                row.hint_label.setToolTip(hint)
        self.pet_volume_spin.setValue(
            clean_int(get("pet_volume", DEFAULT_PET_VOLUME), DEFAULT_PET_VOLUME, PET_VOLUME_RANGE))

        asr_backend = clean_choice(
            get("voice_chat_asr_backend", DEFAULT_ASR_BACKEND),
            ASR_BACKENDS, DEFAULT_ASR_BACKEND)
        self.asr_backend_select.blockSignals(True)
        self.asr_backend_select.setCurrentData(asr_backend)
        self.asr_backend_select.blockSignals(False)
        self.asr_url_edit.setText(clean_text(get("voice_chat_asr_url", "")))
        self._reload_language_select(
            self.asr_language_select,
            asr_language_options(asr_backend),
            get("voice_chat_asr_language", DEFAULT_ASR_LANGUAGE),
        )
        self.asr_service_dir_edit.setText(clean_text(get("voice_chat_asr_service_dir", "")))
        self.asr_autostart_check.setChecked(
            clean_flag(get("voice_chat_asr_autostart", True), True))
        self.asr_model_dir_edit.setText(clean_text(get("voice_chat_asr_model_dir", "")))
        self.asr_device_select.setCurrentData(
            clean_choice(get("voice_chat_asr_device", "auto"), ASR_DEVICES, "auto"))

        tts_backend = clean_choice(
            get("voice_chat_tts_backend", DEFAULT_TTS_BACKEND),
            TTS_BACKENDS, DEFAULT_TTS_BACKEND)
        self.tts_backend_select.blockSignals(True)
        self.tts_backend_select.setCurrentData(tts_backend)
        self.tts_backend_select.blockSignals(False)
        self.tts_url_edit.setText(clean_text(get("voice_chat_tts_url", DEFAULT_TTS_URL)))
        self.tts_autostart_check.setChecked(clean_flag(get("voice_chat_tts_autostart", True), True))
        self.tts_service_dir_edit.setText(clean_text(get("voice_chat_tts_service_dir", "")))
        self.tts_model_gpt_edit.setText(clean_text(get("voice_chat_tts_model_gpt", "")))
        self.tts_model_sovits_edit.setText(clean_text(get("voice_chat_tts_model_sovits", "")))
        self.tts_ref_audio_edit.setText(clean_text(get("voice_chat_tts_ref_audio", "")))
        self.tts_ref_text_edit.setPlainText(clean_text(get("voice_chat_tts_ref_text", "")))
        self._reload_language_select(
            self.tts_language_select,
            tts_language_options(tts_backend),
            get("voice_chat_tts_language", DEFAULT_TTS_LANGUAGE),
        )
        self.tts_voice_edit.setText(clean_text(get("voice_chat_tts_voice", "")))

        self._reload_device_select(
            self.input_device_select,
            self._input_devices,
            clean_device_id(get("voice_chat_input_device", DEVICE_DEFAULT)),
        )
        self._reload_device_select(
            self.output_device_select,
            self._output_devices,
            clean_device_id(get("voice_chat_output_device", DEVICE_DEFAULT)),
        )

        self.endpoint_short_ms_spin.setValue(
            clean_int(get("voice_chat_endpoint_short_ms", DEFAULT_ENDPOINT_SHORT_MS),
                      DEFAULT_ENDPOINT_SHORT_MS, ENDPOINT_SHORT_RANGE))
        self.endpoint_long_ms_spin.setValue(
            clean_int(get("voice_chat_endpoint_long_ms", DEFAULT_ENDPOINT_LONG_MS),
                      DEFAULT_ENDPOINT_LONG_MS, ENDPOINT_LONG_RANGE))
        self.endpoint_rms_spin.setValue(
            clean_int(get("voice_chat_endpoint_rms", DEFAULT_ENDPOINT_RMS),
                      DEFAULT_ENDPOINT_RMS, ENDPOINT_RMS_RANGE))
        self.context_turns_spin.setValue(
            clean_int(get("voice_chat_context_turns", DEFAULT_CONTEXT_TURNS),
                      DEFAULT_CONTEXT_TURNS, CONTEXT_TURNS_RANGE))
        self.context_chars_spin.setValue(
            clean_int(get("voice_chat_context_chars", DEFAULT_CONTEXT_CHARS),
                      DEFAULT_CONTEXT_CHARS, CONTEXT_CHARS_RANGE))

        self.secret_edit.clear()
        self._refresh_dependencies()
        self._refresh_hw_recommendation()

    def apply_to_config(self) -> None:
        """独立页兼容入口：只写行为键（识别/合成服务键由对话框按模块归属写回）。"""
        self.apply_behavior_to_config()

    def apply_asr_to_config(self) -> None:
        """「模型与 API · 语音识别」写回：识别服务键（归语音对话模块）。"""
        if self.config is None:
            return
        set_value = self.config.set

        set_value("voice_chat_asr_backend", self.asr_backend_select.currentData() or DEFAULT_ASR_BACKEND)
        set_value("voice_chat_asr_url", self.asr_url_edit.text().strip())
        set_value("voice_chat_asr_language", self.asr_language_select.currentData() or DEFAULT_ASR_LANGUAGE)
        set_value("voice_chat_asr_service_dir", self.asr_service_dir_edit.text().strip())
        set_value("voice_chat_asr_autostart", self.asr_autostart_check.isChecked())
        set_value("voice_chat_asr_model_dir", self.asr_model_dir_edit.text().strip())
        set_value("voice_chat_asr_device", self.asr_device_select.currentData() or "auto")

    def apply_tts_to_config(self) -> None:
        """「模型与 API · 语音合成」写回：合成服务键 + 豆包云密钥（只进钥匙串）。"""
        if self.config is None:
            return
        set_value = self.config.set

        set_value("voice_chat_tts_backend", self.tts_backend_select.currentData() or DEFAULT_TTS_BACKEND)
        set_value("voice_chat_tts_url", self.tts_url_edit.text().strip())
        set_value("voice_chat_tts_autostart", self.tts_autostart_check.isChecked())
        set_value("voice_chat_tts_service_dir", self.tts_service_dir_edit.text().strip())
        set_value("voice_chat_tts_model_gpt", self.tts_model_gpt_edit.text().strip())
        set_value("voice_chat_tts_model_sovits", self.tts_model_sovits_edit.text().strip())
        set_value("voice_chat_tts_ref_audio", self.tts_ref_audio_edit.text().strip())
        set_value("voice_chat_tts_ref_text", self.tts_ref_text_edit.toPlainText().strip())
        set_value("voice_chat_tts_language", self.tts_language_select.currentData() or DEFAULT_TTS_LANGUAGE)
        set_value("voice_chat_tts_voice", self.tts_voice_edit.text().strip())

        self._apply_secret()

    def apply_behavior_to_config(self) -> None:
        """「语音对话」域写回：开关/音量/设备/断句等行为键。"""
        if self.config is None:
            return
        set_value = self.config.set

        set_value("voice_chat_enabled", self.enabled_check.isChecked())
        set_value("voice_chat_interrupt_enabled", self.interrupt_check.isChecked())
        set_value("voice_chat_bubble_enabled", self.bubble_check.isChecked())
        set_value("pet_volume", self.pet_volume_spin.value())

        input_device = self.input_device_select.currentData()
        set_value("voice_chat_input_device",
                  DEVICE_DEFAULT if input_device is None else input_device)
        output_device = self.output_device_select.currentData()
        set_value("voice_chat_output_device",
                  DEVICE_DEFAULT if output_device is None else output_device)

        set_value("voice_chat_endpoint_short_ms", self.endpoint_short_ms_spin.value())
        set_value("voice_chat_endpoint_long_ms", self.endpoint_long_ms_spin.value())
        set_value("voice_chat_endpoint_rms", self.endpoint_rms_spin.value())
        set_value("voice_chat_context_turns", self.context_turns_spin.value())
        set_value("voice_chat_context_chars", self.context_chars_spin.value())
        set_value("voice_chat_wake_word_enabled", self.wake_enabled_check.isChecked())
        set_value("voice_chat_wake_word", self.wake_word_edit.text().strip())
        set_value("voice_chat_scene_assist_enabled", self.scene_assist_check.isChecked())
        # 语音口语风格：与内置默认一致时归一成空串（= 继续用内置默认，避免改名/升级后文本过期）
        style_text = self.style_prompt_edit.toPlainText().strip()
        set_value("voice_chat_style_prompt",
                  "" if style_text == VOICE_STYLE_SUFFIX.strip() else style_text)

    # ------------------------------------------------------------ 凭据
    def _apply_secret_field(self, edit: QLineEdit, ref: str, title: str) -> None:
        text = edit.text().strip()
        if not text:
            self._refresh_secret_state()
            return
        if not tts_secrets.set(ref, text):
            QMessageBox.warning(
                self,
                title,
                "系统钥匙串不可用：这个密钥只留在本进程内存里——重启就没了，"
                "桌宠本体也读不到它。",
            )
        edit.clear()
        self._refresh_secret_state()

    def _apply_secret(self) -> None:
        self._apply_secret_field(self.secret_edit, DOUBAO_KEY_REF, "密钥没能保存上")

    def _on_secret_clear(self) -> None:
        tts_secrets.clear(DOUBAO_KEY_REF)
        self.secret_edit.clear()
        self._refresh_secret_state()


