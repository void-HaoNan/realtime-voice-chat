# -*- coding: utf-8 -*-
"""实时语音对话设置页（独立模块，装配接线归 modern_settings_dialog）。

配置键（蓝图 §5.1，顶层平铺，前缀 ``voice_chat_``）：
    voice_chat_enabled / _interrupt_enabled / _bubble_enabled
    voice_chat_asr_backend / _asr_url / _asr_language
    voice_chat_tts_backend / _tts_url / _tts_model_gpt / _tts_model_sovits /
    _tts_ref_audio / _tts_ref_text / _tts_language / _tts_voice
    voice_chat_input_device / _output_device
    voice_chat_endpoint_short_ms / _endpoint_long_ms / _endpoint_rms
    voice_chat_danmaku_enabled / _danmaku_platform / _danmaku_room_id /
    _danmaku_cli_path / _danmaku_douyinlive_dir / _danmaku_batch_window_ms /
    _danmaku_cooldown_ms

云密钥不进 config：走 ``pet.tts_secrets``（secret_ref ``voice_chat/doubao_key``，
钥匙串 service ``dsh-pet-standalone``）。输入框只做一次性投递，保存后立即清空、
从不回显已存的密钥；行提示只说「已保存 / 还没设置 / 没能保存上」。
弹幕登录 Cookie 同规：secret_ref ``voice_chat/danmaku_cookie``，行键
``voice_chat_danmaku_cookie`` 只是 UI 行键，不是 config 键；抖音扫码账号 ID 存钥匙串
``voice_chat/douyin_account_id``（同不进 config）。弹幕区顶部一键配置行
``voice_chat_danmaku_oneclick`` 也仅是 UI 行键。

设备枚举：输入走 ``mic.MicSource.devices()``（winmm waveIn）；输出走
``sound_winmm.default_api().output_devices()``（winmm waveOutGetDevCapsW）。
扬声器下拉给「系统默认（跟随 Windows）」+ 枚举到的设备；配置里已存但当前没
检测到的设备序号原样保留并写回，不静默清空。设备枚举在构造设置页时做一次，
热插拔后重开设置页即刷新（页面生命周期内不反复碰 winmm）。

设备键的口径与 config.py 一致：``-1`` = 系统默认（不绑定具体序号），其余为非负
设备序号。

行按后端依赖显隐：TTS 本地（GPT-SoVITS）显示地址/权重/参考音频/参考文本，
云后端显示豆包音色；ASR 本地引擎显示服务地址；任一后端是云时才显示云密钥行。

自含 QWidget：构造、``apply_to_config``、``refresh_from_config`` 都不依赖
对话框（页可独立构造）。由 modern_settings_dialog.py 在「语音」域装配并参与
``_write_config`` 保存（带 ``is_active("voice_chat")`` 闸）。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import tts_secrets
from ..settings_widgets import (
    BrowserSpinBox,
    ModernSelect,
    SettingRow,
    SettingsSection,
    ToggleSwitch,
)
from realtime_voice_chat.douyinlive_service import DOUYIN_ACCOUNT_REF

#: 豆包云密钥的钥匙串引用（蓝图 §5.1；与 config 键无关，明文不落配置文件）
DOUBAO_KEY_REF = "voice_chat/doubao_key"
#: 弹幕登录 cookie 的钥匙串引用（UI 行键 voice_chat_danmaku_cookie 不是 config 键）
DANMAKU_COOKIE_REF = "voice_chat/danmaku_cookie"
#: 弹幕扫码登录行键（UI-only，不是 config 键）
DANMAKU_LOGIN_ROW_KEY = "voice_chat_danmaku_login"
#: 弹幕扫码一键配置行键（UI-only，不是 config 键）：两个大按钮 + 一行就绪摘要
DANMAKU_ONECLICK_ROW_KEY = "voice_chat_danmaku_oneclick"
#: bit 登录工具路径覆盖（config 键；空 = 按提取台同序自动查找）
DANMAKU_CLI_PATH_KEY = "voice_chat_danmaku_cli_path"
#: douyinLive 外部服务目录覆盖（config 键；空 = 默认目录/系统命令目录自动查找）
DOUYINLIVE_DIR_KEY = "voice_chat_danmaku_douyinlive_dir"
#: 扫码登录轮询间隔（秒；与提取台一致 2s）
LOGIN_POLL_INTERVAL_S = 2.0
#: 清空对话记忆行键（UI-only，不是 config 键）
VOICE_CONTEXT_CLEAR_ROW_KEY = "voice_chat_clear_context"

#: 页级兜底默认值：config.py 才是默认值的唯一来源（并行子代理登记），
#: 这里只在键缺失/被手改成非法值时兜底，保证页面构造不抛异常。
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
#: 主音量（进程级全局键，0–100）：默认满音量 = 与改动前逐位相同。
DEFAULT_PET_VOLUME = 100
PET_VOLUME_RANGE = (0, 100)

#: ``-1`` = 系统默认设备（与 config.py 的设备键口径一致：不绑定具体序号）。
DEVICE_DEFAULT = -1

#: 端点区间与 config.py 的护栏同值（0–10s / 0–32768）：上限只为防手改出天文数字，
#: 不是调优值。比 config 更窄的区间会在保存时把用户配好的合法值悄悄夹掉。
ENDPOINT_SHORT_RANGE = (0, 10000)
ENDPOINT_LONG_RANGE = (0, 10000)
ENDPOINT_RMS_RANGE = (0, 32768)

#: 显卡推荐行键（UI-only，不是 config 键；缓存键为 voice_chat_hw_*）
HW_RECOMMEND_ROW_KEY = "voice_chat_hw_recommend"
#: 安装指引文件名（仓库根目录文档，安装指引按钮用 os.startfile 打开）
INSTALL_GUIDE_NAME = "GPT-SOVITS-安装指引.md"
logger = logging.getLogger("dsh-pet-standalone")

#: （值, 文案）。值就是写进 config 的字符串，换引擎只换值不改代码。
#: 本地 ASR 尚未接入：选项保留但弹窗里置灰并如实标注，避免「看着能选、选了不生效」。
ASR_BACKENDS = (
    ("doubao_cloud", "豆包云（免安装）"),
    ("qwen3", "Qwen3-ASR（本地）（待接入，暂走豆包云）"),
    ("whisper", "faster-whisper（本地）（待接入，暂走豆包云）"),
)
TTS_BACKENDS = (
    ("doubao_cloud", "豆包云（免安装）"),
    ("gpt_sovits", "GPT-SoVITS（本地）"),
)
#: 语言码与蓝图 §6 一致（中文/英文；合成额外给日文）。只列现场真的会读的值，
#: 不提供「自动」这类没人消费的选项。
ASR_LANGUAGES = (
    ("zh", "中文"),
    ("en", "英文"),
)
TTS_LANGUAGES = (
    ("zh", "中文"),
    ("ja", "日文"),
    ("en", "英文"),
)

#: 云密钥行：存放位置与状态都由这一行交代（页里不重复）
SECRET_HINT = "只存系统凭据库，不写进设置文件"
#: 弹幕 cookie 行：B站匿名可连；扫码登录或手动粘贴均可
DANMAKU_COOKIE_HINT = "B站匿名可连；扫码登录或手动粘贴均可，只存系统凭据库"
#: 房间号行的常态说明与缺房间时的醒目提示
ROOM_ROW_HINT = "B站直播间号（短号亦可），匿名即可连。"
ROOM_NEEDS_INPUT_HINT = "填一次直播间号即可（其他已自动保存）"

#: 弹幕平台（值, 文案）
DANMAKU_PLATFORMS = (
    ("off", "关闭"),
    ("bili", "B站"),
    ("douyin", "抖音（douyinLive 外部服务）"),
)
DEFAULT_DANMAKU_ENABLED = False
DEFAULT_DANMAKU_PLATFORM = "off"
DEFAULT_DANMAKU_BATCH_MS = 2000
DEFAULT_DANMAKU_COOLDOWN_MS = 3000
#: 区间与 config.py 归一化护栏同值（0–60s / 0–10min）
DANMAKU_BATCH_RANGE = (0, 60000)
DANMAKU_COOLDOWN_RANGE = (0, 600000)
#: platform=off 时收起的弹幕子行
DANMAKU_DEPENDENT_ROWS = (
    "voice_chat_danmaku_room_id",
    "voice_chat_danmaku_batch_window_ms",
    "voice_chat_danmaku_cooldown_ms",
    "voice_chat_danmaku_cookie",
    DANMAKU_LOGIN_ROW_KEY,
    DANMAKU_CLI_PATH_KEY,
)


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
        return "显卡探测中/未探测（首次启用语音对话后自动探测）"
    if bool(get("voice_chat_hw_local_recommended", False)):
        gb = ""
        if vram_mb > 0:
            gb = f" {max(1, int(round(vram_mb / 1024)))}GB"
        text = f"检测到 {name}{gb}，推荐本地 GPT-SoVITS v5"
        if bool(get("voice_chat_hw_nvidia50", False)):
            text += "（50 系请用 nvidia50 版安装包）"
        return text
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


def danmaku_summary_text(config, secrets=None) -> str:
    """一行就绪摘要（平台/房间/登录态/开关）：给小白一眼看懂还差什么。"""
    if config is None:
        get = lambda key, default=None: default  # noqa: E731
    else:
        get = config.get
    secrets = tts_secrets if secrets is None else secrets
    platform = clean_choice(
        get("voice_chat_danmaku_platform", DEFAULT_DANMAKU_PLATFORM),
        DANMAKU_PLATFORMS,
        DEFAULT_DANMAKU_PLATFORM,
    )
    enabled = clean_flag(
        get("voice_chat_danmaku_enabled", DEFAULT_DANMAKU_ENABLED),
        DEFAULT_DANMAKU_ENABLED,
    )
    room = clean_text(get("voice_chat_danmaku_room_id", ""))
    if platform == "bili":
        platform_label = "B站"
        login = "登录态已保存" if secrets.get(DANMAKU_COOKIE_REF) else "未登录"
    elif platform == "douyin":
        platform_label = "抖音"
        login = "账号已保存" if secrets.get(DOUYIN_ACCOUNT_REF) else "未登录"
    else:
        platform_label = "未选平台"
        login = "未登录"
    room_label = room or "未填房间号"
    switch = "已开启" if enabled else "未开启"
    ready = bool(enabled) and platform != "off" and bool(room) and login != "未登录"
    prefix = "弹幕已就绪" if ready else "弹幕未就绪"
    return f"{prefix}：{platform_label} · 房间 {room_label} · {login} · {switch}"


class VoiceChatSettingsPage(QWidget):
    """自含语音对话设置页（可独立构造/保存/回读）。"""

    def __init__(self, config, parent: QWidget | None = None):
        super().__init__(parent)
        self.config = config
        #: 配置键 → 行（显隐与行提示的索引用；secret 行的键不是配置键）
        self.rows: dict[str, SettingRow] = {}
        # 设备枚举一次、页面生命周期内复用：热插拔要重开设置页才刷新（够用且不反复碰 winmm）
        self._input_devices = input_devices()
        self._output_devices = output_devices()

        # ---- 基础设置 ----
        self.enabled_check = ToggleSwitch(self)
        self.interrupt_check = ToggleSwitch(self)
        self.bubble_check = ToggleSwitch(self)
        self.persona_edit = QPlainTextEdit(self)
        self.persona_edit.setMinimumSize(280, 56)
        self.persona_edit.setPlaceholderText(
            "它是谁：写角色身份与口癖，如「你是大肥鱼，爱吐泡泡咕噜咕噜」。留空用通用默认人设。")
        # 清空语音对话记忆（C7/§13 上下文持久化）：只清上下文文件，不写任何 config 键
        self.clear_context_btn = QPushButton("清空对话记忆", self)
        self.clear_context_btn.setObjectName("voiceChatClearContext")
        self.clear_context_btn.setToolTip("清空已保存的语音对话上下文（下次开启语音对话从空白开始）")
        self.clear_context_btn.clicked.connect(self._on_clear_context)
        self.clear_context_status = QLabel("", self)
        self.clear_context_status.setObjectName("voiceChatClearContextStatus")
        self.clear_context_status.setWordWrap(True)
        clear_context_box = QWidget(self)
        clear_context_layout = QHBoxLayout(clear_context_box)
        clear_context_layout.setContentsMargins(0, 0, 0, 0)
        clear_context_layout.setSpacing(8)
        clear_context_layout.addWidget(self.clear_context_btn)
        clear_context_layout.addWidget(self.clear_context_status, 1)
        # 主音量（进程级全局键 pet_volume）：点击音效与语音对话共用一台输出设备，
        # 报时/朗读的音量仍在「语音」页单独调。
        self.pet_volume_spin = BrowserSpinBox(self)
        self.pet_volume_spin.setRange(0, 100)
        self.pet_volume_spin.setSuffix(" %")

        # ---- 语音识别 ----
        self.asr_backend_select = ModernSelect(self, width=230)
        for index, (key, label) in enumerate(ASR_BACKENDS):
            self.asr_backend_select.addItem(label, key)
            if key != DEFAULT_ASR_BACKEND:
                # 本地 ASR 尚未接入：弹窗置灰不可选，文案如实标注暂走豆包云
                self.asr_backend_select.setItemDisabled(index, True)
        self.asr_backend_select.currentIndexChanged.connect(self._refresh_dependencies)

        self.asr_url_edit = QLineEdit(self)
        self.asr_url_edit.setPlaceholderText("如 http://127.0.0.1:8001（本地引擎）")

        self.asr_language_select = ModernSelect(self, width=170)
        for key, label in ASR_LANGUAGES:
            self.asr_language_select.addItem(label, key)

        # ---- 语音合成 ----
        self.tts_backend_select = ModernSelect(self, width=230)
        for key, label in TTS_BACKENDS:
            self.tts_backend_select.addItem(label, key)
        self.tts_backend_select.currentIndexChanged.connect(self._refresh_dependencies)

        self.tts_url_edit = QLineEdit(self)
        self.tts_url_edit.setPlaceholderText("http://127.0.0.1:9880（GPT-SoVITS api_v2）")

        self.tts_autostart_check = ToggleSwitch(self)
        self.tts_service_dir_edit = QLineEdit(self)
        self.tts_service_dir_edit.setPlaceholderText(
            "GPT-SoVITS 整合包目录，如 D:/GPT-SoVITS-v5（留空＝不管理服务）")

        self.tts_model_gpt_edit = QLineEdit(self)
        self.tts_model_gpt_edit.setPlaceholderText("GPT 权重文件，如 D:/GPT-SoVITS/…/m.ckpt")

        self.tts_model_sovits_edit = QLineEdit(self)
        self.tts_model_sovits_edit.setPlaceholderText("SoVITS 权重文件，如 D:/GPT-SoVITS/…/m.pth")

        self.tts_ref_audio_edit = QLineEdit(self)
        self.tts_ref_audio_edit.setPlaceholderText("3–10 秒清晰人声 wav")

        self.tts_ref_text_edit = QPlainTextEdit(self)
        self.tts_ref_text_edit.setMinimumSize(280, 56)
        self.tts_ref_text_edit.setMaximumHeight(110)
        self.tts_ref_text_edit.setPlaceholderText("参考音频里说的那句话（逐字对齐）")

        self.tts_language_select = ModernSelect(self, width=170)
        for key, label in TTS_LANGUAGES:
            self.tts_language_select.addItem(label, key)

        self.tts_voice_edit = QLineEdit(self)
        self.tts_voice_edit.setPlaceholderText("豆包音色 ID，留空用默认音色")

        # ---- 云密钥（只进钥匙串）----
        self.secret_edit = QLineEdit(self)
        self.secret_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.secret_edit.setPlaceholderText("粘贴豆包 API Key（留空不变）")
        self.secret_clear_btn = QPushButton("清除", self)
        self.secret_clear_btn.setObjectName("voiceChatSecretClear")
        self.secret_clear_btn.setToolTip("清除已保存的云密钥")
        self.secret_clear_btn.clicked.connect(self._on_secret_clear)
        secret_box = QWidget(self)
        secret_layout = QHBoxLayout(secret_box)
        secret_layout.setContentsMargins(0, 0, 0, 0)
        secret_layout.setSpacing(8)
        secret_layout.addWidget(self.secret_edit)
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

        # ---- 直播弹幕 ----
        self.danmaku_enabled_check = ToggleSwitch(self)
        self.danmaku_platform_select = ModernSelect(self, width=230)
        for key, label in DANMAKU_PLATFORMS:
            self.danmaku_platform_select.addItem(label, key)
        self.danmaku_platform_select.currentIndexChanged.connect(self._refresh_dependencies)

        self.danmaku_room_id_edit = QLineEdit(self)
        self.danmaku_room_id_edit.setPlaceholderText("B站直播间号（短号亦可）")

        self.danmaku_batch_ms_spin = BrowserSpinBox(self)
        self.danmaku_batch_ms_spin.setRange(*DANMAKU_BATCH_RANGE)
        self.danmaku_batch_ms_spin.setSuffix(" ms")
        self.danmaku_batch_ms_spin.setToolTip("攒够这么久的弹幕再一起回一句")

        self.danmaku_cooldown_ms_spin = BrowserSpinBox(self)
        self.danmaku_cooldown_ms_spin.setRange(*DANMAKU_COOLDOWN_RANGE)
        self.danmaku_cooldown_ms_spin.setSuffix(" ms")
        self.danmaku_cooldown_ms_spin.setToolTip("两段弹幕回复之间至少隔这么久，防止刷屏")

        self.danmaku_cookie_edit = QLineEdit(self)
        self.danmaku_cookie_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.danmaku_cookie_edit.setPlaceholderText("粘贴B站登录 Cookie（留空不变）")
        self.danmaku_cookie_clear_btn = QPushButton("清除", self)
        self.danmaku_cookie_clear_btn.setObjectName("voiceChatDanmakuCookieClear")
        self.danmaku_cookie_clear_btn.setToolTip("清除已保存的弹幕登录 Cookie")
        self.danmaku_cookie_clear_btn.clicked.connect(self._on_danmaku_cookie_clear)
        cookie_box = QWidget(self)
        cookie_layout = QHBoxLayout(cookie_box)
        cookie_layout.setContentsMargins(0, 0, 0, 0)
        cookie_layout.setSpacing(8)
        cookie_layout.addWidget(self.danmaku_cookie_edit)
        cookie_layout.addWidget(self.danmaku_cookie_clear_btn)

        self.danmaku_login_btn = QPushButton("扫码登录", self)
        self.danmaku_login_btn.setObjectName("voiceChatDanmakuLogin")
        self.danmaku_login_btn.clicked.connect(self._on_danmaku_login)
        self.danmaku_login_status = QLabel("", self)
        self.danmaku_login_status.setObjectName("voiceChatDanmakuLoginStatus")
        self.danmaku_login_status.setWordWrap(True)
        login_box = QWidget(self)
        login_layout = QHBoxLayout(login_box)
        login_layout.setContentsMargins(0, 0, 0, 0)
        login_layout.setSpacing(8)
        login_layout.addWidget(self.danmaku_login_btn)
        login_layout.addWidget(self.danmaku_login_status, 1)

        # ---- 扫码一键配置：两个大按钮 + 一行就绪摘要 ----
        self.bili_oneclick_btn = QPushButton("B站扫码一键配置", self)
        self.bili_oneclick_btn.setObjectName("voiceChatDanmakuBiliOneClick")
        self.bili_oneclick_btn.setMinimumHeight(34)
        self.bili_oneclick_btn.clicked.connect(self._on_bili_oneclick)
        self.douyin_oneclick_btn = QPushButton("抖音扫码一键配置", self)
        self.douyin_oneclick_btn.setObjectName("voiceChatDanmakuDouyinOneClick")
        self.douyin_oneclick_btn.setMinimumHeight(34)
        self.douyin_oneclick_btn.clicked.connect(self._on_douyin_oneclick)
        self.danmaku_summary_label = QLabel("", self)
        self.danmaku_summary_label.setObjectName("voiceChatDanmakuSummary")
        self.danmaku_summary_label.setWordWrap(True)
        self.danmaku_oneclick_status = QLabel("", self)
        self.danmaku_oneclick_status.setObjectName("voiceChatDanmakuOneClickStatus")
        self.danmaku_oneclick_status.setWordWrap(True)
        self.danmaku_oneclick_status.hide()
        oneclick_buttons = QHBoxLayout()
        oneclick_buttons.setContentsMargins(0, 0, 0, 0)
        oneclick_buttons.setSpacing(8)
        oneclick_buttons.addWidget(self.bili_oneclick_btn)
        oneclick_buttons.addWidget(self.douyin_oneclick_btn)
        oneclick_buttons.addStretch(1)
        oneclick_box = QWidget(self)
        oneclick_layout = QVBoxLayout(oneclick_box)
        oneclick_layout.setContentsMargins(0, 0, 0, 0)
        oneclick_layout.setSpacing(6)
        oneclick_layout.addLayout(oneclick_buttons)
        oneclick_layout.addWidget(self.danmaku_summary_label)
        oneclick_layout.addWidget(self.danmaku_oneclick_status)

        self.danmaku_room_id_edit.textChanged.connect(self._on_room_text_changed)
        self.danmaku_enabled_check.toggled.connect(
            lambda *_args: self._refresh_danmaku_summary())

        self.danmaku_cli_path_edit = QLineEdit(self)
        self.danmaku_cli_path_edit.setPlaceholderText(
            "留空自动查找 bit 登录工具；一般不用填")

        self.danmaku_douyinlive_dir_edit = QLineEdit(self)
        self.danmaku_douyinlive_dir_edit.setPlaceholderText(
            "留空自动查找（默认 D:\\douyinLive）")

        # ---- 显卡推荐（读 factory 缓存的 voice_chat_hw_*；只读展示）----
        self.hw_recommend_label = QLabel("", self)
        self.hw_recommend_label.setObjectName("voiceChatHwRecommendText")
        self.hw_recommend_label.setWordWrap(True)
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

        # ---- Layout ----
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(18)

        root.addWidget(
            self._row(
                HW_RECOMMEND_ROW_KEY,
                "显卡探测",
                "首次启用语音对话后自动探测显卡；推荐本地时需填好参考音频才会启用本地合成。",
                hw_box,
                stacked=True,
            )
        )

        root.addWidget(
            SettingsSection(
                "基础设置",
                [
                    self._row(
                        "voice_chat_enabled",
                        "启用语音对话",
                        "对着麦克风说话，桌宠用语音回你。",
                        self.enabled_check,
                    ),
                    self._row(
                        "voice_chat_interrupt_enabled",
                        "允许插话打断",
                        "桌宠朗读时你开口，它立刻停下来听。",
                        self.interrupt_check,
                    ),
                    self._row(
                        "voice_chat_bubble_enabled",
                        "回复气泡",
                        "朗读的同时在头顶显示文字。",
                        self.bubble_check,
                    ),
                    self._row(
                        "pet_volume",
                        "桌宠音量",
                        "点击与碰撞音、语音对话共用的总音量；报时与朗读仍由「语音」页单独控制。",
                        self.pet_volume_spin,
                    ),
                    self._row(
                        "voice_chat_persona",
                        "人设提示词",
                        "决定「它是谁」：语音回复跟随这人设 + 固定口语风格；与聊天设置的人设共用。",
                        self.persona_edit,
                        stacked=True,
                    ),
                    self._row(
                        VOICE_CONTEXT_CLEAR_ROW_KEY,
                        "清空对话记忆",
                        "清空已保存的语音对话上下文；下次开启语音对话时从空白开始。",
                        clear_context_box,
                    ),
                ],
                self,
            )
        )

        root.addWidget(
            SettingsSection(
                "语音识别",
                [
                    self._row(
                        "voice_chat_asr_backend",
                        "识别引擎",
                        "把你说的转成文字。本地引擎待接入，现在一律走豆包云。",
                        self.asr_backend_select,
                    ),
                    self._row(
                        "voice_chat_asr_url",
                        "识别服务地址",
                        "本地引擎的地址（待接入）；豆包云走官方接口，不用填。",
                        self.asr_url_edit,
                    ),
                    self._row(
                        "voice_chat_asr_language",
                        "识别语言",
                        "你说的主要语言；自动识别适合中英夹杂。",
                        self.asr_language_select,
                    ),
                ],
                self,
            )
        )

        root.addWidget(
            SettingsSection(
                "语音合成",
                [
                    self._row(
                        "voice_chat_tts_backend",
                        "合成引擎",
                        "桌宠用哪套嗓子；它的参数就在下面。",
                        self.tts_backend_select,
                    ),
                    self._row(
                        "voice_chat_tts_voice",
                        "豆包音色",
                        "云合成的音色 ID；留空用默认音色。",
                        self.tts_voice_edit,
                    ),
                    self._row(
                        "voice_chat_tts_url",
                        "合成服务地址",
                        "本地 GPT-SoVITS 的 api_v2 地址（它得先在跑）。",
                        self.tts_url_edit,
                    ),
                    self._row(
                        "voice_chat_tts_autostart",
                        "服务随桌宠启停",
                        "开启语音对话时自动拉起本地合成服务，退出时带走（外部自启的服务不接管）。",
                        self.tts_autostart_check,
                    ),
                    self._row(
                        "voice_chat_tts_service_dir",
                        "服务目录",
                        "GPT-SoVITS 整合包根目录（含 runtime 与 api_v2.py）；状态见本页顶部。",
                        self.tts_service_dir_edit,
                    ),
                    self._row(
                        "voice_chat_tts_model_gpt",
                        "GPT 权重路径",
                        "权重由 GPT-SoVITS 服务端配置，此处仅记录。",
                        self.tts_model_gpt_edit,
                    ),
                    self._row(
                        "voice_chat_tts_model_sovits",
                        "SoVITS 权重路径",
                        "权重由 GPT-SoVITS 服务端配置，此处仅记录。",
                        self.tts_model_sovits_edit,
                    ),
                    self._row(
                        "voice_chat_tts_ref_audio",
                        "参考音频路径",
                        "决定音色的那段人声。",
                        self.tts_ref_audio_edit,
                    ),
                    self._row(
                        "voice_chat_tts_ref_text",
                        "参考文本",
                        "参考音频里说的那句话，要逐字对齐。",
                        self.tts_ref_text_edit,
                        stacked=True,
                    ),
                    self._row(
                        "voice_chat_tts_language",
                        "合成语言",
                        "中文就用中文参考音频 + 中文。",
                        self.tts_language_select,
                    ),
                    self._row(
                        "voice_chat_doubao_api_key",
                        "豆包 API Key",
                        SECRET_HINT,
                        secret_box,
                    ),
                ],
                self,
            )
        )

        root.addWidget(
            SettingsSection(
                "设备",
                [
                    self._row(
                        "voice_chat_input_device",
                        "麦克风",
                        "用哪只麦收音；默认跟随 Windows。",
                        self.input_device_select,
                    ),
                    self._row(
                        "voice_chat_output_device",
                        "扬声器",
                        "用哪个扬声器出声；默认跟随 Windows。设备热插拔后重开设置页刷新列表。",
                        self.output_device_select,
                    ),
                ],
                self,
            )
        )

        root.addWidget(
            SettingsSection(
                "直播弹幕",
                [
                    self._row(
                        DANMAKU_ONECLICK_ROW_KEY,
                        "扫码一键配置",
                        "点上方按钮用手机扫码：自动填好平台、房间号与登录态并保存；只差房间号时会提醒你填一次。",
                        oneclick_box,
                        stacked=True,
                    ),
                    self._row(
                        "voice_chat_danmaku_enabled",
                        "启用弹幕接入",
                        "听直播间弹幕，批聚合后语音回话；麦绝对优先。",
                        self.danmaku_enabled_check,
                    ),
                    self._row(
                        "voice_chat_danmaku_platform",
                        "平台",
                        "B站匿名即可连；抖音经本机 douyinLive 服务接入（随桌宠启停，已在跑就直接复用）。",
                        self.danmaku_platform_select,
                    ),
                    self._row(
                        "voice_chat_danmaku_room_id",
                        "房间号",
                        ROOM_ROW_HINT,
                        self.danmaku_room_id_edit,
                    ),
                    self._row(
                        "voice_chat_danmaku_batch_window_ms",
                        "批聚合窗口(ms)",
                        "攒够这么久的弹幕再一起回一句。",
                        self.danmaku_batch_ms_spin,
                    ),
                    self._row(
                        "voice_chat_danmaku_cooldown_ms",
                        "回复冷却(ms)",
                        "两段弹幕回复之间至少隔这么久，防止刷屏。",
                        self.danmaku_cooldown_ms_spin,
                    ),
                    self._row(
                        "voice_chat_danmaku_cookie",
                        "登录 Cookie",
                        DANMAKU_COOKIE_HINT,
                        cookie_box,
                    ),
                    self._row(
                        DANMAKU_LOGIN_ROW_KEY,
                        "扫码登录",
                        "用手机 B站客户端扫码授权，登录 Cookie 自动存进系统凭据库；已登录时沿用提取台账号。",
                        login_box,
                    ),
                    self._row(
                        DANMAKU_CLI_PATH_KEY,
                        "登录工具路径",
                        "扫码登录用的 bit 可执行文件路径；留空自动查找（提取台内置副本、系统命令目录、winget、cargo）。",
                        self.danmaku_cli_path_edit,
                    ),
                    self._row(
                        DOUYINLIVE_DIR_KEY,
                        "douyinLive 服务目录",
                        "douyinLive 所在目录（含 douyinLive.exe）；留空按 D:\\douyinLive 或系统命令目录自动查找。需 douyinLive 服务（随桌宠启停）。",
                        self.danmaku_douyinlive_dir_edit,
                    ),
                ],
                self,
            )
        )

        root.addWidget(
            SettingsSection(
                "断句与灵敏度",
                [
                    self._row(
                        "voice_chat_endpoint_short_ms",
                        "短句停顿",
                        "停顿这么久就先抢着回一句。",
                        self.endpoint_short_ms_spin,
                    ),
                    self._row(
                        "voice_chat_endpoint_long_ms",
                        "整句停顿",
                        "停顿这么久就算你说完了。",
                        self.endpoint_long_ms_spin,
                    ),
                    self._row(
                        "voice_chat_endpoint_rms",
                        "说话音量阈值",
                        "低于这个音量算安静；环境吵就调高。",
                        self.endpoint_rms_spin,
                    ),
                ],
                self,
            )
        )

        self.refresh_from_config()

    # ------------------------------------------------------------ 行与显隐
    def _row(self, key: str, title: str, hint: str, control: QWidget, *, stacked: bool = False) -> SettingRow:
        row = SettingRow(key, title, hint, control, stacked=stacked)
        self.rows[key] = row
        return row

    def _on_open_install_guide(self) -> None:
        if not open_install_guide(self):
            self.hw_recommend_label.setText(
                hw_recommendation_text(self.config) + "（未能打开安装指引）")

    def _on_clear_context(self) -> None:
        """删掉持久化的语音上下文文件（UI-only 动作：不产生任何 config 键）。"""
        from realtime_voice_chat.context import clear_history_file, context_file_path

        path = context_file_path(self.config)
        if path is None:
            self.clear_context_status.setText("未找到配置目录，未能清空")
            return
        if clear_history_file(path):
            self.clear_context_status.setText("已清空（下次开启语音对话生效）")
        else:
            self.clear_context_status.setText("清空失败：请稍后重试")

    def _refresh_hw_recommendation(self) -> None:
        label = getattr(self, "hw_recommend_label", None)
        if label is not None:
            label.setText(hw_recommendation_text(self.config))

    def _refresh_dependencies(self) -> None:
        """按后端编排行显隐：本地的地址/权重/参考与云的音色/密钥各归其位。"""
        tts_backend = clean_choice(
            self.tts_backend_select.currentData(), TTS_BACKENDS, DEFAULT_TTS_BACKEND
        )
        asr_backend = clean_choice(
            self.asr_backend_select.currentData(), ASR_BACKENDS, DEFAULT_ASR_BACKEND
        )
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
        self._set_row_visible("voice_chat_asr_url", local_asr)
        # 任一后端是云就需要密钥；全本地时这一行收起（钥匙串里的旧值不动）
        self._set_row_visible(
            "voice_chat_doubao_api_key", cloud_tts or asr_backend == "doubao_cloud"
        )
        # 直播弹幕：平台 off 时房间号/窗口/冷却/cookie 行全部收起（旧值原地保留）
        danmaku_platform = clean_choice(
            self.danmaku_platform_select.currentData(), DANMAKU_PLATFORMS, DEFAULT_DANMAKU_PLATFORM
        )
        for key in DANMAKU_DEPENDENT_ROWS:
            self._set_row_visible(key, danmaku_platform != "off")
        # douyinLive 目录只在抖音平台显示；B站/关闭时收起（旧值原地保留）
        self._set_row_visible(DOUYINLIVE_DIR_KEY, danmaku_platform == "douyin")
        self._refresh_danmaku_summary()

    def _set_row_visible(self, key: str, visible: bool) -> None:
        row = self.rows.get(key)
        if row is not None:
            row.setVisible(visible)

    def _refresh_secret_state(self) -> None:
        row = self.rows.get("voice_chat_doubao_api_key")
        if row is not None:
            row.hint_label.setText(f"{SECRET_HINT} · {self._secret_state()}")
        danmaku_row = self.rows.get("voice_chat_danmaku_cookie")
        if danmaku_row is not None:
            danmaku_row.hint_label.setText(
                f"{DANMAKU_COOKIE_HINT} · {self._secret_state(DANMAKU_COOKIE_REF)}"
            )
        self._refresh_danmaku_login_status()
        self._refresh_danmaku_summary()

    def _refresh_danmaku_summary(self) -> None:
        label = getattr(self, "danmaku_summary_label", None)
        if label is None:
            return
        label.setText(danmaku_summary_text(self.config))

    def _set_oneclick_status(self, message: str) -> None:
        label = getattr(self, "danmaku_oneclick_status", None)
        if label is None:
            return
        text = str(message or "").strip()
        label.setText(text)
        label.setVisible(bool(text))

    def _set_oneclick_busy(self, busy: bool) -> None:
        for btn in (self.bili_oneclick_btn, self.douyin_oneclick_btn,
                    self.danmaku_login_btn):
            btn.setEnabled(not busy)

    def _on_room_text_changed(self, text: str) -> None:
        if str(text or "").strip():
            self._highlight_room_row(False)
        self._refresh_danmaku_summary()

    def _highlight_room_row(self, needs_input: bool) -> None:
        row = self.rows.get("voice_chat_danmaku_room_id")
        if row is None:
            return
        missing = bool(needs_input) and not self.danmaku_room_id_edit.text().strip()
        row.setProperty("needsAttention", missing)
        row.hint_label.setText(ROOM_NEEDS_INPUT_HINT if missing else ROOM_ROW_HINT)
        style = row.style()
        if style is not None:
            style.unpolish(row)
            style.polish(row)

    def _refresh_danmaku_login_status(self, message: str = "") -> None:
        label = getattr(self, "danmaku_login_status", None)
        if label is None:
            return
        if message:
            label.setText(message)
        elif tts_secrets.get(DANMAKU_COOKIE_REF):
            label.setText("已保存登录 Cookie（可手动清除后重新扫码）")
        else:
            label.setText("未扫码登录：点「扫码登录」用 B站客户端扫码，也可手动粘贴 Cookie")

    @staticmethod
    def _secret_state(ref: str = DOUBAO_KEY_REF) -> str:
        if not tts_secrets.get(ref):
            return "还没设置"
        if tts_secrets.persisted(ref):
            return "已保存"
        # 写失败时值只在**写它的那个进程**内存里；设置页默认是独立进程，
        # 主程序读不到，所以不能说「已保存」也不能说「本次运行有效」。
        return "没能保存上（只在本进程内存，重启就没了）"

    # ------------------------------------------------------------ 设备清单
    def _reload_device_select(
        self, select: ModernSelect, devices: list[tuple[int, str]], current: int
    ) -> None:
        """重建下拉：系统默认 → 枚举项 → （必要时）已存但没检测到的旧序号。"""
        select.blockSignals(True)
        select.clear()
        select.addItem("系统默认（跟随 Windows）", DEVICE_DEFAULT)
        for data, label in devices:
            select.addItem(str(label), data)
        if current >= 0 and select.findData(current) < 0:
            # 设备拔了/换了机器：旧序号照样显示并原样写回，绝不静默清空用户配置
            select.addItem(f"当前已存（未检测到）：设备 {current}", current)
        select.setCurrentData(current)
        select.blockSignals(False)

    # ------------------------------------------------------------ 配置读写
    def refresh_from_config(self) -> None:
        """从 config 回读全部控件（只读不写；密钥永不回显）。"""
        if self.config is None:
            return
        get = self.config.get

        chat_section = get("chat", {}) or {}
        self.persona_edit.setPlainText(
            clean_text(chat_section.get("default_system_prompt", "")))
        self.enabled_check.setChecked(clean_flag(get("voice_chat_enabled", False), False))
        self.interrupt_check.setChecked(
            clean_flag(get("voice_chat_interrupt_enabled", DEFAULT_INTERRUPT), DEFAULT_INTERRUPT)
        )
        self.bubble_check.setChecked(
            clean_flag(get("voice_chat_bubble_enabled", DEFAULT_BUBBLE), DEFAULT_BUBBLE)
        )
        self.pet_volume_spin.setValue(
            clean_int(get("pet_volume", DEFAULT_PET_VOLUME), DEFAULT_PET_VOLUME, PET_VOLUME_RANGE)
        )

        self.asr_backend_select.setCurrentData(
            clean_choice(get("voice_chat_asr_backend", DEFAULT_ASR_BACKEND), ASR_BACKENDS, DEFAULT_ASR_BACKEND)
        )
        self.asr_url_edit.setText(clean_text(get("voice_chat_asr_url", "")))
        self.asr_language_select.setCurrentData(
            clean_choice(get("voice_chat_asr_language", DEFAULT_ASR_LANGUAGE), ASR_LANGUAGES, DEFAULT_ASR_LANGUAGE)
        )

        self.tts_backend_select.setCurrentData(
            clean_choice(get("voice_chat_tts_backend", DEFAULT_TTS_BACKEND), TTS_BACKENDS, DEFAULT_TTS_BACKEND)
        )
        self.tts_url_edit.setText(clean_text(get("voice_chat_tts_url", DEFAULT_TTS_URL)))
        self.tts_autostart_check.setChecked(clean_flag(get("voice_chat_tts_autostart", True), True))
        self.tts_service_dir_edit.setText(clean_text(get("voice_chat_tts_service_dir", "")))
        self.tts_model_gpt_edit.setText(clean_text(get("voice_chat_tts_model_gpt", "")))
        self.tts_model_sovits_edit.setText(clean_text(get("voice_chat_tts_model_sovits", "")))
        self.tts_ref_audio_edit.setText(clean_text(get("voice_chat_tts_ref_audio", "")))
        self.tts_ref_text_edit.setPlainText(clean_text(get("voice_chat_tts_ref_text", "")))
        self.tts_language_select.setCurrentData(
            clean_choice(get("voice_chat_tts_language", DEFAULT_TTS_LANGUAGE), TTS_LANGUAGES, DEFAULT_TTS_LANGUAGE)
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
            clean_int(
                get("voice_chat_endpoint_short_ms", DEFAULT_ENDPOINT_SHORT_MS),
                DEFAULT_ENDPOINT_SHORT_MS,
                ENDPOINT_SHORT_RANGE,
            )
        )
        self.endpoint_long_ms_spin.setValue(
            clean_int(
                get("voice_chat_endpoint_long_ms", DEFAULT_ENDPOINT_LONG_MS),
                DEFAULT_ENDPOINT_LONG_MS,
                ENDPOINT_LONG_RANGE,
            )
        )
        self.endpoint_rms_spin.setValue(
            clean_int(
                get("voice_chat_endpoint_rms", DEFAULT_ENDPOINT_RMS),
                DEFAULT_ENDPOINT_RMS,
                ENDPOINT_RMS_RANGE,
            )
        )

        self.danmaku_enabled_check.setChecked(
            clean_flag(get("voice_chat_danmaku_enabled", DEFAULT_DANMAKU_ENABLED), DEFAULT_DANMAKU_ENABLED)
        )
        self.danmaku_platform_select.setCurrentData(
            clean_choice(
                get("voice_chat_danmaku_platform", DEFAULT_DANMAKU_PLATFORM),
                DANMAKU_PLATFORMS,
                DEFAULT_DANMAKU_PLATFORM,
            )
        )
        self.danmaku_room_id_edit.setText(clean_text(get("voice_chat_danmaku_room_id", "")))
        self.danmaku_batch_ms_spin.setValue(
            clean_int(
                get("voice_chat_danmaku_batch_window_ms", DEFAULT_DANMAKU_BATCH_MS),
                DEFAULT_DANMAKU_BATCH_MS,
                DANMAKU_BATCH_RANGE,
            )
        )
        self.danmaku_cooldown_ms_spin.setValue(
            clean_int(
                get("voice_chat_danmaku_cooldown_ms", DEFAULT_DANMAKU_COOLDOWN_MS),
                DEFAULT_DANMAKU_COOLDOWN_MS,
                DANMAKU_COOLDOWN_RANGE,
            )
        )

        self.danmaku_cli_path_edit.setText(clean_text(get(DANMAKU_CLI_PATH_KEY, "")))
        self.danmaku_douyinlive_dir_edit.setText(clean_text(get(DOUYINLIVE_DIR_KEY, "")))

        self.secret_edit.clear()
        self.danmaku_cookie_edit.clear()
        self._refresh_dependencies()
        self._refresh_secret_state()
        self._refresh_hw_recommendation()

    def apply_to_config(self) -> None:
        """把控件值写回 config；云密钥只进钥匙串，不产生任何 config 键。"""
        if self.config is None:
            return
        set_value = self.config.set

        # 人设真源在 chat 嵌套段（与 AI 对话页同源）：整段读改写，保留其他 chat 键
        chat_section = dict(self.config.get("chat", {}) or {})
        chat_section["default_system_prompt"] = self.persona_edit.toPlainText().strip()
        set_value("chat", chat_section)
        set_value("voice_chat_enabled", self.enabled_check.isChecked())
        set_value("voice_chat_interrupt_enabled", self.interrupt_check.isChecked())
        set_value("voice_chat_bubble_enabled", self.bubble_check.isChecked())
        set_value("pet_volume", self.pet_volume_spin.value())

        set_value("voice_chat_asr_backend", self.asr_backend_select.currentData() or DEFAULT_ASR_BACKEND)
        set_value("voice_chat_asr_url", self.asr_url_edit.text().strip())
        set_value("voice_chat_asr_language", self.asr_language_select.currentData() or DEFAULT_ASR_LANGUAGE)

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

        # 0 是合法设备序号，不能用 ``or -1`` 折叠
        input_device = self.input_device_select.currentData()
        set_value(
            "voice_chat_input_device",
            DEVICE_DEFAULT if input_device is None else input_device,
        )
        output_device = self.output_device_select.currentData()
        set_value(
            "voice_chat_output_device",
            DEVICE_DEFAULT if output_device is None else output_device,
        )

        set_value("voice_chat_endpoint_short_ms", self.endpoint_short_ms_spin.value())
        set_value("voice_chat_endpoint_long_ms", self.endpoint_long_ms_spin.value())
        set_value("voice_chat_endpoint_rms", self.endpoint_rms_spin.value())

        set_value("voice_chat_danmaku_enabled", self.danmaku_enabled_check.isChecked())
        set_value(
            "voice_chat_danmaku_platform",
            self.danmaku_platform_select.currentData() or DEFAULT_DANMAKU_PLATFORM,
        )
        set_value("voice_chat_danmaku_room_id", self.danmaku_room_id_edit.text().strip())
        set_value("voice_chat_danmaku_batch_window_ms", self.danmaku_batch_ms_spin.value())
        set_value("voice_chat_danmaku_cooldown_ms", self.danmaku_cooldown_ms_spin.value())
        set_value(DANMAKU_CLI_PATH_KEY, self.danmaku_cli_path_edit.text().strip())
        set_value(DOUYINLIVE_DIR_KEY, self.danmaku_douyinlive_dir_edit.text().strip())

        self._apply_secret()
        self._apply_danmaku_cookie()

    # ------------------------------------------------------------ 凭据
    def _apply_secret(self) -> None:
        """非空即写钥匙串，输入框随即清空；留空 = 不改动已保存的值。"""
        text = self.secret_edit.text().strip()
        if not text:
            self._refresh_secret_state()
            return
        if not tts_secrets.set(DOUBAO_KEY_REF, text):
            # 值与主程序跨进程不共享：写不进钥匙串就等于没配好，必须让用户看见
            QMessageBox.warning(
                self,
                "密钥没能保存上",
                "系统钥匙串不可用：这个密钥只留在本进程内存里——重启就没了，"
                "桌宠本体也读不到它。",
            )
        self.secret_edit.clear()
        self._refresh_secret_state()

    def _on_secret_clear(self) -> None:
        tts_secrets.clear(DOUBAO_KEY_REF)
        self.secret_edit.clear()
        self._refresh_secret_state()

    def _apply_danmaku_cookie(self) -> None:
        """同豆包密钥口径：非空即写钥匙串，输入框随即清空；留空不改动已存值。"""
        text = self.danmaku_cookie_edit.text().strip()
        if not text:
            self._refresh_secret_state()
            return
        if not tts_secrets.set(DANMAKU_COOKIE_REF, text):
            QMessageBox.warning(
                self,
                "Cookie 没能保存上",
                "系统钥匙串不可用：这个 cookie 只留在本进程内存里——重启就没了，"
                "桌宠本体也读不到它。",
            )
        self.danmaku_cookie_edit.clear()
        self._refresh_secret_state()

    def _on_danmaku_cookie_clear(self) -> None:
        tts_secrets.clear(DANMAKU_COOKIE_REF)
        self.danmaku_cookie_edit.clear()
        self._refresh_secret_state()

    # ------------------------------------------------------------ 扫码登录
    def _on_danmaku_login(self) -> None:
        """启动扫码登录弹窗：worker 线程跑 begin_qr/poll，成功把 Cookie 写进钥匙串。"""
        from .danmaku_login_dialog import DanmakuLoginDialog

        override = self.danmaku_cli_path_edit.text().strip()
        manager = _make_danmaku_login_manager(self.config, override)
        dialog = DanmakuLoginDialog(manager, self, poll_interval_s=LOGIN_POLL_INTERVAL_S)
        self.danmaku_login_btn.setEnabled(False)
        try:
            dialog.exec()
        finally:
            self.danmaku_login_btn.setEnabled(True)
        if dialog.cookie_header:
            if tts_secrets.set(DANMAKU_COOKIE_REF, dialog.cookie_header):
                self._refresh_secret_state()
                self._refresh_danmaku_login_status(
                    f"{dialog.result_message}：登录 Cookie 已保存")
            else:
                QMessageBox.warning(
                    self,
                    "Cookie 没能保存上",
                    "系统钥匙串不可用：这个 cookie 只留在本进程内存里——重启就没了，"
                    "桌宠本体也读不到它。",
                )
                self._refresh_secret_state()
                self._refresh_danmaku_login_status(
                    f"{dialog.result_message}：Cookie 没能保存上")
        elif dialog.result_message:
            self._refresh_danmaku_login_status(dialog.result_message)
        else:
            self._refresh_danmaku_login_status()

    # ------------------------------------------------------------ 扫码一键配置

    def _apply_oneclick_result(self, result: dict) -> None:
        detail = str(result.get("detail") or "")
        if result.get("ok"):
            # 把自动写入的配置同步回控件，避免稍后整表保存把旧控件值写回去
            self.refresh_from_config()
            self._refresh_danmaku_login_status(detail)
            self._highlight_room_row(bool(result.get("room_id_missing")))
        else:
            detail = detail or "自动配置失败"
            self._refresh_danmaku_login_status(detail)
        self._set_oneclick_status(detail)
        self._refresh_danmaku_summary()

    def _on_bili_oneclick(self) -> None:
        """B站扫码一键配置：扫码成功（或复用）后自动保存 cookie/房间号/平台/开关。"""
        from realtime_voice_chat.danmaku_login import auto_config
        from .danmaku_login_dialog import DanmakuLoginDialog

        override = self.danmaku_cli_path_edit.text().strip()
        manager = _make_danmaku_login_manager(self.config, override)
        dialog = DanmakuLoginDialog(manager, self, poll_interval_s=LOGIN_POLL_INTERVAL_S)
        self._set_oneclick_busy(True)
        try:
            dialog.exec()
        finally:
            self._set_oneclick_busy(False)
        if dialog.result() == QDialog.DialogCode.Accepted:
            result = auto_config(
                self.config, tts_secrets, cookie_header=dialog.cookie_header)
            self._apply_oneclick_result(result)
            return
        self._set_oneclick_status(dialog.result_message or "已取消扫码")
        self._refresh_danmaku_summary()

    def _on_douyin_oneclick(self) -> None:
        """抖音扫码一键配置：douyinLive 扫码成功后自动保存账号/房间号/平台/开关。"""
        from .danmaku_login_dialog import DanmakuLoginDialog
        from realtime_voice_chat.douyinlive_service import DouyinLoginSession, auto_config_douyin

        manager = _make_douyinlive_manager(self.config)
        session = DouyinLoginSession(manager)
        dialog = DanmakuLoginDialog(
            session,
            self,
            poll_interval_s=LOGIN_POLL_INTERVAL_S,
            title="抖音扫码登录",
            pending_hint="请用抖音 App 扫码并确认登录",
            qr_accessible_name="抖音登录二维码",
        )
        self._set_oneclick_busy(True)
        try:
            dialog.exec()
        finally:
            self._set_oneclick_busy(False)
        if (dialog.result() == QDialog.DialogCode.Accepted
                and dialog.account_id):
            result = auto_config_douyin(
                self.config,
                tts_secrets,
                dialog.account_id,
                room_id=_read_douyin_room_id(),
            )
            self._apply_oneclick_result(result)
            return
        self._set_oneclick_status(dialog.result_message or "已取消扫码")
        self._refresh_danmaku_summary()


def _make_danmaku_login_manager(config, override: str = ""):
    """构造 DanmakuLoginManager 的接缝（测试替换；真实实现走外部 bit CLI）。"""
    from realtime_voice_chat.danmaku_login import DanmakuLoginManager

    return DanmakuLoginManager(bit_cli=override)


def _make_douyinlive_manager(config):
    """构造 DouyinLiveServiceManager 的接缝（测试替换；真实实现走本机服务）。"""
    from realtime_voice_chat.douyinlive_service import DEFAULT_URL, DouyinLiveServiceManager, status_file_path

    logger = logging.getLogger("dsh-pet-standalone")

    def _log(message):
        logger.info("%s", message)

    return DouyinLiveServiceManager(
        service_dir=str(config.get(DOUYINLIVE_DIR_KEY, "") or ""),
        url=DEFAULT_URL,
        status_path=status_file_path(config),
        log=_log,
    )


def _read_douyin_room_id() -> str:
    """中台配置的 douyin_room_id 便利来源（测试替换接缝）。"""
    from realtime_voice_chat.douyinlive_service import read_douyin_room_id

    return read_douyin_room_id()
