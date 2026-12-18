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
    voice_chat_danmaku_enabled / _danmaku_platform / _danmaku_bili_room_id /
    _danmaku_douyin_live_id / _danmaku_cli_path / _danmaku_douyinlive_dir /
    _danmaku_batch_window_ms / _danmaku_cooldown_ms / _danmaku_speak
    （旧 ``voice_chat_danmaku_room_id`` 保留为当前平台兼容镜像，读到旧值迁移到平台键）

云密钥不进 config：走 ``pet.tts_secrets``（secret_ref ``voice_chat/doubao_key``，钥匙串
service ``dsh-pet-standalone``）。输入框只做一次性投递，保存后立即清空、从不回显已存的
密钥；行提示只说「已保存 / 还没设置 / 没能保存上」。弹幕登录凭据全部走后台：B站 cookie
在钥匙串 ``voice_chat/danmaku_cookie``，抖音账号在钥匙串 ``voice_chat/douyin_account_id``，
UI 里没有手动粘贴 cookie 的行。

本页按「行为 / 模型服务」拆成两组行：``apply_behavior_to_config()`` 写开关/设备/弹幕等
行为键（由「语音对话」域调用）；``apply_model_to_config()`` 写识别/合成服务键与豆包密钥
（由「模型与 API」域调用）；``apply_to_config()`` 保留为独立页兼容入口（两者都调）。
人设提示词与模型 API Key 分别归「AI 与对话 · 人设」和「模型与 API · 对话模型」，本页
不再有重复入口。

直播弹幕区按平台驱动分离：先选平台，再只展开当前平台的一个账号区与安装区；
B站匿名可听（登录可选），抖音需要登录；更换/退出都要二次确认。
一键安装、账号状态查询、退出登录都经 U1 契约（``realtime_voice_chat.cli_install`` /
``danmaku_login`` / ``douyinlive_service``）调用，测试通过模块级接缝打桩。

设备枚举：输入走 ``mic.MicSource.devices()``（winmm waveIn）；输出走
``sound_winmm.default_api().output_devices()``（winmm waveOutGetCapsW）。
设备枚举在构造设置页时做一次，热插拔后重开设置页即刷新。

自含 QWidget：构造、``apply_to_config``、``refresh_from_config`` 都不依赖
对话框（页可独立构造）。由 settings_voice_chat_domain.py 在「语音对话」域装配并参与
``_write_config`` 保存（带 ``is_active("voice_chat")`` 闸）。
"""

from __future__ import annotations

import inspect
import logging
import os
import queue
import re
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import tts_secrets
from ..settings_widgets import (
    BrowserSpinBox,
    CollapsibleGroup,
    ModernSelect,
    SettingRow,
    ToggleSwitch,
)
from realtime_voice_chat.douyinlive_service import DOUYIN_ACCOUNT_REF

#: 豆包云密钥的钥匙串引用（蓝图 §5.1；与 config 键无关，明文不落配置文件）
DOUBAO_KEY_REF = "voice_chat/doubao_key"
#: 旧版语音对话 LLM 密钥的钥匙串引用：UI/保存已迁到「模型与 API · 对话模型」的当前服务商
#: 配置；常量保留供运行期兼容读取老用户的钥匙串值（不再有界面入口）。
LLM_KEY_REF = "voice_chat/llm_key"
LLM_API_KEY_REF = LLM_KEY_REF
#: 弹幕登录 cookie 的钥匙串引用（只在后台读写，不再有手动粘贴行）
DANMAKU_COOKIE_REF = "voice_chat/danmaku_cookie"
#: 弹幕回复是否语音朗读（config 键）
DANMAKU_SPEAK_KEY = "voice_chat_danmaku_speak"
DEFAULT_DANMAKU_SPEAK = True
#: 账号/服务状态查询结果缓存时长（秒）
STATUS_CACHE_TTL_S = 10.0
#: 弹幕账号区行键（UI-only，不是 config 键）
DANMAKU_LOGIN_ROW_KEY = "voice_chat_danmaku_login"
DANMAKU_ACCOUNT_ROW_KEY = DANMAKU_LOGIN_ROW_KEY
#: 一键安装区行键（UI-only，不是 config 键）
DANMAKU_INSTALL_ROW_KEY = "voice_chat_danmaku_install"
#: 旧一键配置行键（UI-only；新界面并入账号区，保留常量供旧引用）
DANMAKU_ONECLICK_ROW_KEY = "voice_chat_danmaku_oneclick"
#: bit 登录工具路径覆盖（config 键；空 = 自动查找）
DANMAKU_CLI_PATH_KEY = "voice_chat_danmaku_cli_path"
#: douyinLive 外部服务目录覆盖（config 键；空 = 自动查找）
DOUYINLIVE_DIR_KEY = "voice_chat_danmaku_douyinlive_dir"
#: 扫码登录轮询间隔（秒）
LOGIN_POLL_INTERVAL_S = 2.0
#: 清空对话记忆行键（UI-only，不是 config 键）
VOICE_CONTEXT_CLEAR_ROW_KEY = "voice_chat_clear_context"
#: 跨进程清空上下文后的通知标记（配置目录内运行时文件，不写 config 键）
CONTEXT_CLEAR_MARKER_NAME = "voice-chat-context.cleared"

#: 房间号按平台分键 + 旧键兼容镜像
BILI_ROOM_KEY = "voice_chat_danmaku_bili_room_id"
DOUYIN_LIVE_KEY = "voice_chat_danmaku_douyin_live_id"
LEGACY_ROOM_KEY = "voice_chat_danmaku_room_id"
ROOM_KEYS = {"bili": BILI_ROOM_KEY, "douyin": DOUYIN_LIVE_KEY}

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
DEFAULT_PET_VOLUME = 100
PET_VOLUME_RANGE = (0, 100)
DEVICE_DEFAULT = -1
ENDPOINT_SHORT_RANGE = (0, 10000)
ENDPOINT_LONG_RANGE = (0, 10000)
ENDPOINT_RMS_RANGE = (0, 32768)

HW_RECOMMEND_ROW_KEY = "voice_chat_hw_recommend"
INSTALL_GUIDE_NAME = "GPT-SOVITS-安装指引.md"
logger = logging.getLogger("dsh-pet-standalone")

ASR_BACKENDS = (
    ("doubao_cloud", "豆包云（免安装）"),
    ("qwen3", "Qwen3-ASR（本地）（待接入）"),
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
ASR_LANGUAGES = (
    ("zh", "中文"),
    ("en", "英文"),
)
TTS_LANGUAGES = (
    ("zh", "中文"),
    ("ja", "日文"),
    ("en", "英文"),
)

SECRET_HINT = "只存系统凭据库，不写进设置文件"
#: 平台/房间提示（按当前平台动态替换）
BILI_ROOM_HINT = "B站直播间号（短号亦可）；匿名就能连。"
DOUYIN_ROOM_HINT = "抖音直播间号。"
ROOM_NEEDS_INPUT_HINT = "填一次直播间号即可（其他已自动保存）"

DANMAKU_PLATFORMS = (
    ("off", "关闭"),
    ("bili", "B站"),
    ("douyin", "抖音"),
)
DEFAULT_DANMAKU_ENABLED = False
DEFAULT_DANMAKU_PLATFORM = "off"
DEFAULT_DANMAKU_BATCH_MS = 2000
DEFAULT_DANMAKU_COOLDOWN_MS = 3000
DANMAKU_BATCH_RANGE = (0, 60000)
DANMAKU_COOLDOWN_RANGE = (0, 600000)

PLATFORM_LABELS = {"off": "关闭", "bili": "B站", "douyin": "抖音"}
ACCOUNT_BADGE_LABELS = {
    "not_installed": "未安装",
    "service_stopped": "服务未运行",
    "not_logged_in": "已安装未登录",
    "logging_in": "登录中",
    "ready": "已就绪",
}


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


def _platform_room_key(platform: str) -> str:
    return ROOM_KEYS.get(platform, "")


def _safe_user_text(value, fallback: str = "") -> str:
    """面向用户的错误/提示文本：去掉原始异常与内部名词。"""
    text = clean_text(value)
    if not text:
        return fallback
    if "Traceback" in text or "Exception" in text:
        return fallback or "请稍后重试"
    text = text.replace("提取台", "其他工具")
    text = re.sub(r"voice_chat_[a-z0-9_]+", "对应设置项", text)
    text = " ".join(text.split())
    return text[:120] or fallback


def friendly_error_text(error, fallback: str = "请重试") -> str:
    return _safe_user_text(error, fallback)


def _format_bytes(value) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if number < 0:
        return ""
    if number >= 1024 * 1024:
        return f"{number / (1024 * 1024):.1f} MB"
    if number >= 1024:
        return f"{number / 1024:.0f} KB"
    return f"{int(number)} B"


def install_progress_text(payload) -> str:
    """安装进度文案（纯函数）：下载 → 校验安装 → 完成 / 失败原因。"""
    data = payload if isinstance(payload, dict) else {}
    state = clean_text(data.get("state")).lower()
    version = clean_text(data.get("version"))
    v = f" v{version}" if version else ""
    if state in ("done", "installed", "success"):
        return f"安装完成{v}"
    if state in ("error", "failed"):
        reason = friendly_error_text(data.get("error"), "请重试")
        return f"安装失败：{reason}"
    if state in ("installing", "verifying"):
        return f"正在校验并安装{v}…"
    if state in ("busy",):
        return "已有安装正在进行，请稍候…"
    downloaded = data.get("downloaded_bytes")
    total = data.get("total_bytes")
    dl_text = _format_bytes(downloaded)
    total_text = _format_bytes(total)
    if total_text:
        return f"正在下载{v}… {dl_text or '0 B'} / {total_text}"
    if dl_text:
        return f"正在下载{v}… 已下载 {dl_text}"
    return f"正在下载{v}…"


def _account_badge(platform: str, status: dict, logged_in: bool,
                   busy: bool) -> tuple[str, str]:
    if busy:
        return "logging_in", ACCOUNT_BADGE_LABELS["logging_in"]
    installed = bool((status or {}).get("installed"))
    if not installed:
        return "not_installed", ACCOUNT_BADGE_LABELS["not_installed"]
    if platform == "douyin" and not bool((status or {}).get("running")):
        return "service_stopped", ACCOUNT_BADGE_LABELS["service_stopped"]
    if not logged_in:
        return "not_logged_in", ACCOUNT_BADGE_LABELS["not_logged_in"]
    return "ready", ACCOUNT_BADGE_LABELS["ready"]


def _short_account_id(value, limit: int = 10) -> str:
    text = clean_text(value)
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def danmaku_summary_text(config, secrets=None, *, platform=None, enabled=None,
                         room=None, logged_in=None) -> str:
    """一行就绪摘要（平台/房间/登录态/开关）：按当前平台取房间号与登录态。"""
    if config is None:
        get = lambda key, default=None: default  # noqa: E731
    else:
        get = config.get
    secrets = tts_secrets if secrets is None else secrets
    if platform is None:
        platform = clean_choice(
            get("voice_chat_danmaku_platform", DEFAULT_DANMAKU_PLATFORM),
            DANMAKU_PLATFORMS, DEFAULT_DANMAKU_PLATFORM)
    else:
        platform = clean_choice(platform, DANMAKU_PLATFORMS, DEFAULT_DANMAKU_PLATFORM)
    if enabled is None:
        enabled = clean_flag(
            get("voice_chat_danmaku_enabled", DEFAULT_DANMAKU_ENABLED),
            DEFAULT_DANMAKU_ENABLED)
    else:
        enabled = bool(enabled)
    if room is None:
        room = ""
        if platform in ROOM_KEYS:
            room = clean_text(get(ROOM_KEYS[platform], ""))
        if not room:
            room = clean_text(get(LEGACY_ROOM_KEY, ""))
    else:
        room = clean_text(room)
    if platform == "bili":
        platform_label = "B站"
        logged = (bool(logged_in) if logged_in is not None
                  else bool(secrets.get(DANMAKU_COOKIE_REF)))
        login = "登录态已保存" if logged else "未登录（匿名也能听）"
        ready_login = True
    elif platform == "douyin":
        platform_label = "抖音"
        logged = (bool(logged_in) if logged_in is not None
                  else bool(secrets.get(DOUYIN_ACCOUNT_REF)))
        login = "账号已保存" if logged else "未登录"
        ready_login = logged
    else:
        platform_label = "未选平台"
        login = "未登录"
        ready_login = False
    room_label = room or "未填房间号"
    switch = "已开启" if enabled else "未开启"
    ready = bool(enabled) and platform != "off" and bool(room) and ready_login
    prefix = "弹幕已就绪" if ready else "弹幕未就绪"
    return f"{prefix}：{platform_label} · 房间 {room_label} · {login} · {switch}"


# ---------------------------------------------------------------- U1 契约接缝

def _accepts_config(fn) -> bool:
    """测试常把接缝替换成无参 lambda；有位置参数时才把 config 传进去。"""
    try:
        params = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return False
    for param in params:
        if param.kind in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.VAR_POSITIONAL):
            return True
    return False


def _normalize_bili_status(data) -> dict:
    data = data if isinstance(data, dict) else {}
    return {
        "installed": bool(data.get("installed")),
        "logged_in": bool(data.get("logged_in")),
        "uid": clean_text(data.get("uid")),
        "uname": clean_text(data.get("uname")),
        "version": clean_text(data.get("version")),
        "cli": clean_text(data.get("cli")),
        "error": clean_text(data.get("error")),
        "hint": clean_text(data.get("hint")),
    }


def _query_bili_status(config=None) -> dict:
    """B站登录工具/账号状态（U1 契约；失败时退回本地可观察事实）。"""
    try:
        from realtime_voice_chat import danmaku_login

        fn = getattr(danmaku_login, "status", None)
        if callable(fn):
            data = fn()
            if isinstance(data, dict):
                status = _normalize_bili_status(data)
                return status
        manager_cls = getattr(danmaku_login, "DanmakuLoginManager", None)
        if manager_cls is not None:
            override = ""
            if config is not None:
                override = clean_text(config.get(DANMAKU_CLI_PATH_KEY, ""))
            manager = manager_cls(bit_cli=override, secrets=tts_secrets)
            status = _normalize_bili_status(manager.status())
            if status["logged_in"] and not (status["uname"] or status["uid"]):
                info_fn = getattr(manager, "account_info", None)
                if callable(info_fn):
                    info = info_fn()
                    if isinstance(info, dict):
                        status["uname"] = status["uname"] or clean_text(
                            info.get("uname") or info.get("name"))
                        status["uid"] = status["uid"] or clean_text(
                            info.get("uid") or info.get("id") or info.get("mid"))
            return status
    except Exception as exc:  # noqa: BLE001 - 查询失败降级，不把原始异常带给界面
        logger.debug("查询 B站登录状态失败：%s", exc)
    installed = False
    try:
        from realtime_voice_chat.danmaku_login import resolve_bit_cli

        installed = bool(resolve_bit_cli(
            clean_text(config.get(DANMAKU_CLI_PATH_KEY, "")) if config is not None else ""))
    except Exception:
        installed = False
    return {
        "installed": installed,
        "logged_in": bool(tts_secrets.get(DANMAKU_COOKIE_REF)),
        "uid": "", "uname": "", "version": "", "cli": "",
        "error": "", "hint": "",
    }


def _query_douyin_status(config=None) -> dict:
    """抖音弹幕服务状态（U1 契约；失败时退回本地可观察事实）。"""
    try:
        from realtime_voice_chat import douyinlive_service

        fn = getattr(douyinlive_service, "status", None)
        if callable(fn):
            data = fn()
            if isinstance(data, dict):
                return {
                    "installed": bool(data.get("installed")),
                    "running": bool(data.get("running")),
                    "owned": bool(data.get("owned")),
                    "version": clean_text(data.get("version")),
                    "error": clean_text(data.get("error")),
                    "hint": clean_text(data.get("hint")),
                }
        manager_cls = getattr(douyinlive_service, "DouyinLiveServiceManager", None)
        if manager_cls is not None:
            service_dir = ""
            status_path = ""
            if config is not None:
                service_dir = clean_text(config.get(DOUYINLIVE_DIR_KEY, ""))
                status_file = getattr(douyinlive_service, "status_file_path", None)
                if callable(status_file):
                    try:
                        status_path = str(status_file(config) or "")
                    except Exception:
                        status_path = ""
            manager = manager_cls(
                service_dir=service_dir,
                url=getattr(douyinlive_service, "DEFAULT_URL", "http://127.0.0.1:1088"),
                status_path=status_path,
                log=lambda _message: None,
                secrets=tts_secrets,
            )
            data = manager.status()
            if isinstance(data, dict):
                return {
                    "installed": bool(data.get("installed")),
                    "running": bool(data.get("running")),
                    "owned": bool(data.get("owned")),
                    "version": clean_text(data.get("version")),
                    "error": clean_text(data.get("error")),
                    "hint": clean_text(data.get("hint")),
                }
    except Exception as exc:  # noqa: BLE001 - 查询失败降级，不把原始异常带给界面
        logger.debug("查询抖音弹幕服务状态失败：%s", exc)
    installed = False
    try:
        from realtime_voice_chat.douyinlive_service import resolve_douyinlive_exe

        override = clean_text(config.get(DOUYINLIVE_DIR_KEY, "")) if config is not None else ""
        installed = bool(resolve_douyinlive_exe(override))
    except Exception:
        installed = False
    return {
        "installed": installed, "running": False, "owned": False,
        "version": "", "error": "", "hint": "",
    }


def _logout_bili() -> None:
    try:
        from realtime_voice_chat import danmaku_login

        fn = getattr(danmaku_login, "logout", None)
        if callable(fn):
            fn()
        else:
            manager_cls = getattr(danmaku_login, "DanmakuLoginManager", None)
            if manager_cls is not None:
                manager_cls(secrets=tts_secrets).logout()
    except Exception as exc:  # noqa: BLE001 - 钥匙串清理失败仍继续清本地引用
        logger.debug("退出 B站登录失败：%s", exc)
    tts_secrets.clear(DANMAKU_COOKIE_REF)


def _logout_douyin() -> None:
    try:
        from realtime_voice_chat import douyinlive_service

        fn = getattr(douyinlive_service, "logout", None)
        if callable(fn):
            fn()
        else:
            manager_cls = getattr(douyinlive_service, "DouyinLiveServiceManager", None)
            if manager_cls is not None:
                manager_cls(
                    url=getattr(douyinlive_service, "DEFAULT_URL", "http://127.0.0.1:1088"),
                    status_path="", log=lambda _message: None, secrets=tts_secrets,
                ).logout()
    except Exception as exc:  # noqa: BLE001 - 钥匙串清理失败仍继续清本地引用
        logger.debug("退出抖音账号失败：%s", exc)
    tts_secrets.clear(DOUYIN_ACCOUNT_REF)


def _install_bit(progress=None) -> dict:
    from realtime_voice_chat import cli_install

    return cli_install.install_bit(progress=progress)


def _install_douyinlive(progress=None) -> dict:
    from realtime_voice_chat import cli_install

    fn = getattr(cli_install, "install_douyinlive", None) or getattr(
        cli_install, "install_douyin_live", None)
    if fn is None:
        return {"state": "error", "error": "安装功能暂不可用", "hint": ""}
    return fn(progress=progress)


def _coerce_progress(*args) -> dict:
    if len(args) == 1 and isinstance(args[0], dict):
        return dict(args[0])
    if len(args) >= 3:
        state, downloaded, total = args[0], args[1], args[2]
        return {
            "state": clean_text(state) or "downloading",
            "downloaded_bytes": downloaded,
            "total_bytes": total,
        }
    if len(args) == 2:
        return {
            "state": "downloading",
            "downloaded_bytes": args[0],
            "total_bytes": args[1],
        }
    return {}


class VoiceChatSettingsPage(QWidget):
    """自含语音对话设置页（可独立构造/保存/回读）。"""

    tts_backend_changed = Signal(str)

    def __init__(self, config, parent: QWidget | None = None):
        super().__init__(parent)
        self.config = config
        self.rows: dict[str, SettingRow] = {}
        self._domain_widgets: list[QWidget] = []
        self._behavior_widgets: list[QWidget] = []
        self._model_widgets: list[QWidget] = []
        self._input_devices = input_devices()
        self._output_devices = output_devices()

        self._current_platform = DEFAULT_DANMAKU_PLATFORM
        self._account_status: dict = {}
        self._account_platform = ""
        self._account_logged_in = False
        self._account_busy = False
        self._install_busy = False
        self._install_platform = ""
        self._install_state: dict = {}
        self._install_queue: queue.Queue | None = None
        self._install_timer = QTimer(self)
        self._install_timer.setInterval(60)
        self._install_timer.timeout.connect(self._poll_install)
        self._status_cache: dict[str, tuple[float, dict]] = {}
        self._status_generation = 0
        self._status_inflight = 0
        self._status_pending_platform = ""
        self._status_queue: queue.Queue = queue.Queue()
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(30)
        self._status_timer.timeout.connect(self._poll_account_status)
        self._force_relogin = False

        # ---- 基础设置 ----
        self.enabled_check = ToggleSwitch(self)
        self.interrupt_check = ToggleSwitch(self)
        self.bubble_check = ToggleSwitch(self)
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
        clear_context_layout.addWidget(self.clear_context_btn)
        clear_context_layout.addWidget(self.clear_context_status, 1)
        self.pet_volume_spin = BrowserSpinBox(self)
        self.pet_volume_spin.setRange(0, 100)
        self.pet_volume_spin.setSuffix(" %")

        # ---- 语音识别 ----
        self.asr_backend_select = ModernSelect(self, width=230)
        for index, (key, label) in enumerate(ASR_BACKENDS):
            self.asr_backend_select.addItem(label, key)
            if key == "qwen3":
                self.asr_backend_select.setItemDisabled(index, True)
        self.asr_backend_select.currentIndexChanged.connect(self._refresh_dependencies)
        self.asr_url_edit = QLineEdit(self)
        self.asr_url_edit.setPlaceholderText("如 http://127.0.0.1:8001（本地引擎）")
        self.asr_language_select = ModernSelect(self, width=170)
        for key, label in ASR_LANGUAGES:
            self.asr_language_select.addItem(label, key)
        self.asr_service_dir_edit = QLineEdit(self)
        self.asr_service_dir_edit.setPlaceholderText(
            "本地识别服务目录（留空＝用桌宠自带的服务）")
        self.asr_autostart_check = ToggleSwitch(self)
        self.asr_model_dir_edit = QLineEdit(self)
        self.asr_model_dir_edit.setPlaceholderText("模型目录（留空＝自动查找缓存）")
        self.asr_device_select = ModernSelect(self, width=170)
        for key, label in ASR_DEVICES:
            self.asr_device_select.addItem(label, key)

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

        # ---- 直播弹幕：平台驱动分离 ----
        self.danmaku_enabled_check = ToggleSwitch(self)
        self.danmaku_platform_select = ModernSelect(self, width=230)
        for key, label in DANMAKU_PLATFORMS:
            self.danmaku_platform_select.addItem(label, key)
        self.danmaku_platform_select.currentIndexChanged.connect(self._on_platform_changed)

        self.danmaku_start_hint = QLabel(
            "选择一个平台开始：B站匿名也能听，抖音需要扫码登录账号。", self)
        self.danmaku_start_hint.setObjectName("sectionDescription")
        self.danmaku_start_hint.setWordWrap(True)

        self.danmaku_bili_room_edit = QLineEdit(self)
        self.danmaku_bili_room_edit.setPlaceholderText("B站直播间号（短号亦可）")
        self.danmaku_bili_room_edit.textChanged.connect(
            lambda text: self._on_room_text_changed("bili", text))
        self.danmaku_douyin_room_edit = QLineEdit(self)
        self.danmaku_douyin_room_edit.setPlaceholderText("抖音直播间号")
        self.danmaku_douyin_room_edit.textChanged.connect(
            lambda text: self._on_room_text_changed("douyin", text))
        # 兼容旧属性：始终指向当前平台的房间号输入框
        self.danmaku_room_id_edit = self.danmaku_bili_room_edit

        self.danmaku_shared_title = QLabel("弹幕回复节奏（两平台共用）", self)
        self.danmaku_shared_title.setObjectName("settingLabel")
        self.danmaku_shared_title.setWordWrap(True)

        self.danmaku_batch_ms_spin = BrowserSpinBox(self)
        self.danmaku_batch_ms_spin.setRange(*DANMAKU_BATCH_RANGE)
        self.danmaku_batch_ms_spin.setSuffix(" 毫秒")
        self.danmaku_batch_ms_spin.setToolTip("攒够这么久的弹幕再一起回一句")
        self.danmaku_cooldown_ms_spin = BrowserSpinBox(self)
        self.danmaku_cooldown_ms_spin.setRange(*DANMAKU_COOLDOWN_RANGE)
        self.danmaku_cooldown_ms_spin.setSuffix(" 毫秒")
        self.danmaku_cooldown_ms_spin.setToolTip("两段弹幕回复之间至少隔这么久，防止刷屏")
        self.danmaku_speak_check = ToggleSwitch(self)

        # 账号区（单平台一个，替换旧双按钮 + 手动 cookie 行）
        self.danmaku_account_badge = QLabel("", self)
        self.danmaku_account_badge.setObjectName("voiceChatDanmakuAccountBadge")
        self.danmaku_account_badge.setWordWrap(True)
        self.danmaku_account_meta = QLabel("", self)
        self.danmaku_account_meta.setObjectName("voiceChatDanmakuAccountMeta")
        self.danmaku_account_meta.setWordWrap(True)
        self.danmaku_account_badge.setAccessibleName("平台账号状态")
        account_top = QHBoxLayout()
        account_top.setContentsMargins(0, 0, 0, 0)
        account_top.setSpacing(8)
        account_top.addWidget(self.danmaku_account_badge)
        account_top.addWidget(self.danmaku_account_meta, 1)

        self.danmaku_scan_btn = QPushButton("扫码登录", self)
        self.danmaku_scan_btn.setObjectName("voiceChatDanmakuScan")
        self.danmaku_scan_btn.clicked.connect(self._on_scan_login)
        self.danmaku_change_btn = QPushButton("更换账号", self)
        self.danmaku_change_btn.setObjectName("voiceChatDanmakuChange")
        self.danmaku_change_btn.clicked.connect(self._on_change_account)
        self.danmaku_logout_btn = QPushButton("退出登录", self)
        self.danmaku_logout_btn.setObjectName("voiceChatDanmakuLogout")
        self.danmaku_logout_btn.clicked.connect(self._on_logout_account)
        # 兼容旧测试/调用方属性
        self.danmaku_login_btn = self.danmaku_scan_btn
        account_buttons = QHBoxLayout()
        account_buttons.setContentsMargins(0, 0, 0, 0)
        account_buttons.setSpacing(8)
        account_buttons.addWidget(self.danmaku_scan_btn)
        account_buttons.addWidget(self.danmaku_change_btn)
        account_buttons.addWidget(self.danmaku_logout_btn)
        account_buttons.addStretch(1)

        self.danmaku_summary_label = QLabel("", self)
        self.danmaku_summary_label.setObjectName("voiceChatDanmakuSummary")
        self.danmaku_summary_label.setWordWrap(True)
        self.danmaku_status_label = QLabel("", self)
        self.danmaku_status_label.setObjectName("voiceChatDanmakuLoginStatus")
        self.danmaku_status_label.setWordWrap(True)
        self.danmaku_status_label.hide()
        self.danmaku_login_status = self.danmaku_status_label
        self.danmaku_oneclick_status = self.danmaku_status_label
        account_box = QWidget(self)
        account_layout = QVBoxLayout(account_box)
        account_layout.setContentsMargins(0, 0, 0, 0)
        account_layout.setSpacing(6)
        account_layout.addLayout(account_top)
        account_layout.addWidget(self.danmaku_summary_label)
        account_layout.addLayout(account_buttons)
        account_layout.addWidget(self.danmaku_status_label)

        # 一键安装区（进度 + 四段文案）
        self.danmaku_install_btn = QPushButton("一键安装", self)
        self.danmaku_install_btn.setObjectName("voiceChatDanmakuInstallButton")
        self.danmaku_install_btn.setMinimumHeight(32)
        self.danmaku_install_btn.clicked.connect(self._on_install_clicked)
        self.danmaku_install_status = QLabel("", self)
        self.danmaku_install_status.setObjectName("voiceChatDanmakuInstallStatus")
        self.danmaku_install_status.setWordWrap(True)
        self.danmaku_install_progress = QProgressBar(self)
        self.danmaku_install_progress.setObjectName("voiceChatDanmakuInstallProgress")
        self.danmaku_install_progress.setTextVisible(False)
        self.danmaku_install_progress.setRange(0, 100)
        self.danmaku_install_progress.setValue(0)
        self.danmaku_install_progress.setFixedHeight(8)
        self.danmaku_install_progress.hide()
        install_top = QHBoxLayout()
        install_top.setContentsMargins(0, 0, 0, 0)
        install_top.setSpacing(8)
        install_top.addWidget(self.danmaku_install_btn)
        install_top.addWidget(self.danmaku_install_status, 1)
        install_box = QWidget(self)
        install_layout = QVBoxLayout(install_box)
        install_layout.setContentsMargins(0, 0, 0, 0)
        install_layout.setSpacing(6)
        install_layout.addLayout(install_top)
        install_layout.addWidget(self.danmaku_install_progress)

        self.danmaku_enabled_check.toggled.connect(
            lambda *_args: self._on_danmaku_enabled_toggled())

        self.danmaku_cli_path_edit = QLineEdit(self)
        self.danmaku_cli_path_edit.setPlaceholderText(
            "留空自动查找登录工具；一般不用填")
        self.danmaku_douyinlive_dir_edit = QLineEdit(self)
        self.danmaku_douyinlive_dir_edit.setPlaceholderText(
            "留空自动查找，一般不用填")

        # ---- 显卡推荐 ----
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

        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(0, 0, 0, 0)
        self._root.setSpacing(14)
        self._assemble_layout(
            hw_box, clear_context_box, secret_box,
            account_box, install_box)

        self.refresh_from_config()

    # ------------------------------------------------------------ 布局装配
    def _assemble_layout(self, hw_box, clear_context_box, secret_box,
                         account_box, install_box) -> None:
        behavior = self._behavior_widgets
        model = self._model_widgets

        self._section("基础设置", behavior)
        for row in (
            self._row("voice_chat_enabled", "启用语音对话",
                      "对着麦克风说话，桌宠用语音回你。", self.enabled_check),
            self._row("voice_chat_interrupt_enabled", "允许插话打断",
                      "桌宠朗读时你开口，它立刻停下来听。", self.interrupt_check),
            self._row("voice_chat_bubble_enabled", "回复气泡",
                      "朗读的同时在头顶显示文字。", self.bubble_check),
            self._row("pet_volume", "桌宠音量",
                      "点击与碰撞音、语音对话共用的总音量；报时与朗读仍由「语音」页单独控制。",
                      self.pet_volume_spin),
            self._row(VOICE_CONTEXT_CLEAR_ROW_KEY, "清空对话记忆",
                      "清空已保存的语音对话上下文；运行中的语音对话会立即同步，下次开启从空白开始。",
                      clear_context_box),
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

        self._section("直播弹幕", behavior)
        for row in (
            self._row("voice_chat_danmaku_enabled", "启用弹幕接入",
                      "听直播间弹幕，攒一会儿后语音回话；麦克风永远优先。",
                      self.danmaku_enabled_check),
            self._row("voice_chat_danmaku_platform", "平台",
                      "选一个平台开始：B站匿名也能听；抖音需要扫码登录账号。",
                      self.danmaku_platform_select),
        ):
            self._mount(row, behavior)
        self._mount(self.danmaku_start_hint, behavior)
        self._mount(self._row(
            DANMAKU_ACCOUNT_ROW_KEY,
            "账号与登录",
            "B站匿名也能听，登录是可选的；更换或退出只影响桌宠这边。",
            account_box,
            stacked=True,
        ), behavior)
        self._mount(self._row(
            DANMAKU_INSTALL_ROW_KEY,
            "一键安装",
            "从官方地址下载并安装到桌宠自己的目录，自动完成下载与校验。",
            install_box,
            stacked=True,
        ), behavior)
        self._mount(self._row(
            BILI_ROOM_KEY, "B站直播间号", BILI_ROOM_HINT,
            self.danmaku_bili_room_edit), behavior)
        self._mount(self._row(
            DOUYIN_LIVE_KEY, "抖音直播间号", DOUYIN_ROOM_HINT,
            self.danmaku_douyin_room_edit), behavior)
        self._mount(self.danmaku_shared_title, behavior)
        self._mount(self._row(
            "voice_chat_danmaku_batch_window_ms", "攒弹幕时长",
            "攒够这么久的弹幕再一起回一句。", self.danmaku_batch_ms_spin), behavior)
        self._mount(self._row(
            "voice_chat_danmaku_cooldown_ms", "回复冷却",
            "两段弹幕回复之间至少隔这么久，防止刷屏。", self.danmaku_cooldown_ms_spin), behavior)
        self._mount(self._row(
            DANMAKU_SPEAK_KEY, "朗读弹幕回复",
            "关闭后弹幕回复只显示气泡、不朗读；麦克风对话不受影响。",
            self.danmaku_speak_check), behavior)

        self._section("断句与灵敏度", behavior)
        for row in (
            self._row("voice_chat_endpoint_short_ms", "短句停顿",
                      "停顿这么久就先抢着回一句。", self.endpoint_short_ms_spin),
            self._row("voice_chat_endpoint_long_ms", "整句停顿",
                      "停顿这么久就算你说完了。", self.endpoint_long_ms_spin),
            self._row("voice_chat_endpoint_rms", "说话音量阈值",
                      "低于这个音量算安静；环境吵就调高。", self.endpoint_rms_spin),
        ):
            self._mount(row, behavior)

        # 高级折叠：行为域只留弹幕路径覆盖（权重路径归「模型与 API · 语音合成」）。
        # 不用 CollapsibleGroup.add_group（那会再嵌一层 SettingsSection，把独立域
        # 的"单组"计数变成 2）；行直接放进折叠体，仍受 CollapsibleGroup 披露层级保护。
        self.advanced_group = CollapsibleGroup("高级（一般不用改）", self)
        advanced_rows = [
            self._row(DANMAKU_CLI_PATH_KEY, "登录工具路径",
                      "扫码登录工具路径；留空自动查找，一般不用填。",
                      self.danmaku_cli_path_edit),
            self._row(DOUYINLIVE_DIR_KEY, "抖音弹幕服务目录",
                      "抖音弹幕服务所在目录；留空自动查找，一般不用填。",
                      self.danmaku_douyinlive_dir_edit),
        ]
        for advanced_row in advanced_rows:
            self.advanced_group.body_layout.addWidget(advanced_row)
        self._root.addWidget(self.advanced_group)
        behavior.append(self.advanced_group)

        # ---- 模型/服务行（由「模型与 API」域认领；这里保留供独立构造/测试）----
        self._section("语音识别", model)
        for row in (
            self._row("voice_chat_asr_backend", "识别引擎",
                      "把你说的转成文字：豆包云免安装，本地 faster-whisper 需下载模型、不用云凭据。",
                      self.asr_backend_select),
            self._row("voice_chat_asr_url", "识别服务地址",
                      "本地识别服务的地址；豆包云走官方接口，不用填。",
                      self.asr_url_edit),
            self._row("voice_chat_asr_language", "识别语言",
                      "你说的主要语言（当前支持中文 / 英文）。",
                      self.asr_language_select),
            self._row("voice_chat_asr_service_dir", "本地服务目录",
                      "本地识别服务所在目录；留空用桌宠自带的服务。",
                      self.asr_service_dir_edit),
            self._row("voice_chat_asr_autostart", "服务随桌宠启停",
                      "开启语音对话时自动拉起本地识别服务，退出时一并停掉。",
                      self.asr_autostart_check),
            self._row("voice_chat_asr_model_dir", "模型目录",
                      "识别模型存放的目录；留空自动查找缓存目录。",
                      self.asr_model_dir_edit),
            self._row("voice_chat_asr_device", "识别设备",
                      "自动优先用显卡；也可以只用处理器或指定显卡加速。",
                      self.asr_device_select),
        ):
            self._mount(row, model)

        self._section("语音合成", model)
        for row in (
            self._row("voice_chat_tts_backend", "合成引擎",
                      "桌宠用哪套嗓子；它的参数就在下面。", self.tts_backend_select),
            self._row("voice_chat_tts_voice", "豆包音色",
                      "云合成的音色 ID；留空用默认音色。", self.tts_voice_edit),
            self._row("voice_chat_tts_url", "合成服务地址",
                      "本地 GPT-SoVITS 的 api_v2 地址（它得先在跑）。", self.tts_url_edit),
            self._row("voice_chat_tts_autostart", "服务随桌宠启停",
                      "开启语音对话时自动拉起本地合成服务，退出时带走（外部自启的服务不接管）。",
                      self.tts_autostart_check),
            self._row("voice_chat_tts_service_dir", "服务目录",
                      "GPT-SoVITS 整合包根目录（含 runtime 与 api_v2.py）；状态见本区顶部。",
                      self.tts_service_dir_edit),
            self._row("voice_chat_tts_ref_audio", "参考音频路径",
                      "决定音色的那段人声。", self.tts_ref_audio_edit),
            self._row("voice_chat_tts_ref_text", "参考文本",
                      "参考音频里说的那句话，要逐字对齐。",
                      self.tts_ref_text_edit, stacked=True),
            self._row("voice_chat_tts_language", "合成语言",
                      "中文就用中文参考音频 + 中文。", self.tts_language_select),
            self._row("voice_chat_tts_model_gpt", "GPT 权重路径",
                      "权重由 GPT-SoVITS 服务端配置，此处仅记录。",
                      self.tts_model_gpt_edit),
            self._row("voice_chat_tts_model_sovits", "SoVITS 权重路径",
                      "权重由 GPT-SoVITS 服务端配置，此处仅记录。",
                      self.tts_model_sovits_edit),
            self._row(HW_RECOMMEND_ROW_KEY, "显卡探测",
                      "首次启用语音对话后自动探测显卡；推荐本地时需填好参考音频才会启用本地合成。",
                      hw_box, stacked=True),
            self._row("voice_chat_doubao_api_key", "豆包 API Key",
                      SECRET_HINT, secret_box),
        ):
            self._mount(row, model)
        self._root.addStretch(1)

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

    def _room_edit(self, platform: str) -> QLineEdit:
        if platform == "douyin":
            return self.danmaku_douyin_room_edit
        return self.danmaku_bili_room_edit

    def _room_row_key(self, platform: str) -> str:
        return DOUYIN_LIVE_KEY if platform == "douyin" else BILI_ROOM_KEY

    def _on_open_install_guide(self) -> None:
        if not open_install_guide(self):
            self.hw_recommend_label.setText(
                hw_recommendation_text(self.config) + "（未能打开安装指引）")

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
            label.setText(hw_recommendation_text(self.config))

    def _refresh_dependencies(self) -> None:
        """按后端/平台编排行显隐，同时刷新账号区与摘要。"""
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
        self._set_row_visible(
            "voice_chat_doubao_api_key", cloud_tts or asr_backend == "doubao_cloud")
        self.tts_backend_changed.emit(tts_backend)
        self._refresh_platform_dependencies()
        self._refresh_secret_state()

    def _refresh_platform_dependencies(self) -> None:
        platform = clean_choice(
            self.danmaku_platform_select.currentData(), DANMAKU_PLATFORMS,
            DEFAULT_DANMAKU_PLATFORM)
        changed = platform != self._current_platform
        self._current_platform = platform
        active = platform in ("bili", "douyin")
        self.danmaku_room_id_edit = self._room_edit(platform) if active else self.danmaku_bili_room_edit

        if hasattr(self, "danmaku_start_hint"):
            self.danmaku_start_hint.setVisible(not active)
        self._set_row_visible(DANMAKU_ACCOUNT_ROW_KEY, active)
        self._set_row_visible(BILI_ROOM_KEY, platform == "bili")
        self._set_row_visible(DOUYIN_LIVE_KEY, platform == "douyin")
        self._set_row_visible("voice_chat_danmaku_batch_window_ms", active)
        self._set_row_visible("voice_chat_danmaku_cooldown_ms", active)
        self._refresh_speak_row_visibility()
        self.danmaku_shared_title.setVisible(active)
        # 路径覆盖收在高级折叠里，按平台显示各自那一项
        self._set_row_visible(DANMAKU_CLI_PATH_KEY, platform == "bili")
        self._set_row_visible(DOUYINLIVE_DIR_KEY, platform == "douyin")
        if active:
            self._update_account_row_text(platform)
        self._refresh_account_area(
            query=active and self._status_pending_platform != platform and (
                changed or self._account_platform != platform
                or platform not in self._status_cache),
            force=changed,
        )
        self._refresh_install_visibility(platform)

    def _refresh_speak_row_visibility(self) -> None:
        platform = clean_choice(
            self.danmaku_platform_select.currentData(), DANMAKU_PLATFORMS,
            DEFAULT_DANMAKU_PLATFORM)
        active = platform in ("bili", "douyin")
        self._set_row_visible(
            DANMAKU_SPEAK_KEY,
            active and self.danmaku_enabled_check.isChecked(),
        )

    def _on_danmaku_enabled_toggled(self) -> None:
        self._refresh_speak_row_visibility()
        self._refresh_danmaku_summary()

    def _update_account_row_text(self, platform: str) -> None:
        row = self.rows.get(DANMAKU_ACCOUNT_ROW_KEY)
        if row is None:
            return
        if platform == "bili":
            row.label.setText("B站账号")
            row.hint_label.setText(
                "B站匿名也能听，登录是可选的；更换或退出只影响桌宠这边。")
        elif platform == "douyin":
            row.label.setText("抖音账号")
            row.hint_label.setText(
                "抖音需要先登录账号；更换或退出只影响桌宠这边。")

    def _set_row_visible(self, key: str, visible: bool) -> None:
        row = self.rows.get(key)
        if row is not None:
            row.setVisible(visible)

    def _refresh_secret_state(self) -> None:
        row = self.rows.get("voice_chat_doubao_api_key")
        if row is not None:
            row.hint_label.setText(f"{SECRET_HINT} · {self._secret_state(DOUBAO_KEY_REF)}")
        self._refresh_danmaku_summary()

    def _refresh_account_logged_flag(self, platform: str, status: dict) -> bool:
        if platform == "bili":
            return bool(tts_secrets.get(DANMAKU_COOKIE_REF))
        if platform == "douyin":
            return bool(tts_secrets.get(DOUYIN_ACCOUNT_REF))
        return False

    def _fresh_cached_status(self, platform: str) -> dict | None:
        entry = self._status_cache.get(platform)
        if not entry:
            return None
        timestamp, status = entry
        if time.monotonic() - timestamp > STATUS_CACHE_TTL_S:
            return None
        return dict(status)

    def _request_account_status(self, platform: str, *, force: bool = False) -> None:
        if not force:
            if self._status_pending_platform == platform:
                return
            cached = self._fresh_cached_status(platform)
            if cached is not None:
                self._account_status = cached
                self._account_platform = platform
                self._render_account_area(platform)
                return
        self._status_generation += 1
        generation = self._status_generation
        seam = _query_bili_status if platform == "bili" else _query_douyin_status
        accepts_config = _accepts_config(seam)
        config = self.config
        out = self._status_queue

        def worker() -> None:
            try:
                data = seam(config) if accepts_config else seam()
                if not isinstance(data, dict):
                    data = {}
            except Exception as exc:  # noqa: BLE001 - 后台查询失败降级为空状态
                logger.debug("查询弹幕账号状态失败：%s", exc)
                data = {}
            out.put((generation, platform, data))

        self._status_inflight += 1
        self._status_pending_platform = platform
        threading.Thread(
            target=worker, name="voice-chat-account-status", daemon=True).start()
        if not self._status_timer.isActive():
            self._status_timer.start()

    def _poll_account_status(self) -> None:
        while True:
            try:
                generation, platform, status = self._status_queue.get_nowait()
            except queue.Empty:
                break
            self._status_inflight = max(0, self._status_inflight - 1)
            if generation != self._status_generation:
                continue
            if platform != self._current_platform:
                continue
            self._status_pending_platform = ""
            self._account_status = dict(status or {})
            self._account_platform = platform
            self._status_cache[platform] = (
                time.monotonic(), dict(self._account_status))
            self._render_account_area(platform)
        if self._status_inflight <= 0:
            self._status_timer.stop()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        if self._status_inflight > 0 and not self._status_timer.isActive():
            self._status_timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._status_timer.stop()
        super().hideEvent(event)

    def _refresh_account_area(self, *, query: bool = True, force: bool = False) -> None:
        platform = self._current_platform
        if platform not in ("bili", "douyin"):
            self._account_status = {}
            self._account_platform = ""
            self._account_logged_in = False
            self._refresh_danmaku_summary()
            return
        if self._account_platform != platform:
            cached = self._fresh_cached_status(platform)
            self._account_status = dict(cached) if cached is not None else {}
            self._account_platform = platform
        self._render_account_area(platform)
        if query:
            self._request_account_status(platform, force=force)

    def _render_account_area(self, platform: str) -> None:
        status = dict(self._account_status or {})
        installed = bool(status.get("installed"))
        logged_in = self._refresh_account_logged_flag(platform, status)
        if platform == "douyin" and not status.get("installed"):
            logged_in = bool(tts_secrets.get(DOUYIN_ACCOUNT_REF))
        self._account_logged_in = logged_in
        state_key, badge_text = _account_badge(
            platform, status, logged_in, self._account_busy)
        self.danmaku_account_badge.setText(badge_text)
        self.danmaku_account_badge.setProperty("accountState", state_key)

        meta = self._account_meta_text(platform, status, logged_in)
        if meta:
            hint = _safe_user_text(status.get("hint"), "")
            if hint and hint not in meta and state_key != "ready":
                meta = f"{meta} · {hint}"
        self.danmaku_account_meta.setText(meta)

        show_scan = installed and not logged_in
        show_authed = installed and logged_in
        self.danmaku_scan_btn.setVisible(show_scan)
        self.danmaku_change_btn.setVisible(show_authed)
        self.danmaku_logout_btn.setVisible(show_authed)
        action_enabled = installed and not self._account_busy and not self._install_busy
        for button in (self.danmaku_scan_btn, self.danmaku_change_btn,
                       self.danmaku_logout_btn):
            button.setEnabled(action_enabled)
        self._refresh_install_visibility(platform)
        self._refresh_danmaku_summary()

    def _account_meta_text(self, platform: str, status: dict, logged_in: bool) -> str:
        if platform == "bili":
            if logged_in:
                name = clean_text(status.get("uname")) or "已登录账号"
                uid = clean_text(status.get("uid"))
                return f"{name} · UID {uid}" if uid else name
            text = "未登录（匿名也能听）"
            if not status.get("installed"):
                text += " · 登录工具未安装"
            return text
        account_id = clean_text(tts_secrets.get(DOUYIN_ACCOUNT_REF))
        if account_id:
            return f"OpenID {_short_account_id(account_id)}"
        if not status.get("installed"):
            return "未登录 · 抖音弹幕服务未安装"
        return "未登录"

    def _refresh_danmaku_summary(self) -> None:
        label = getattr(self, "danmaku_summary_label", None)
        if label is None:
            return
        platform = clean_choice(
            self.danmaku_platform_select.currentData(), DANMAKU_PLATFORMS,
            DEFAULT_DANMAKU_PLATFORM)
        room = ""
        if platform in ("bili", "douyin"):
            room = self._room_edit(platform).text().strip()
        label.setText(danmaku_summary_text(
            self.config,
            platform=platform,
            enabled=self.danmaku_enabled_check.isChecked(),
            room=room,
            logged_in=self._account_logged_in if platform in ("bili", "douyin") else None,
        ))

    def _set_danmaku_status(self, message: str) -> None:
        label = getattr(self, "danmaku_status_label", None)
        if label is None:
            return
        text = _safe_user_text(message, "")
        label.setText(text)
        label.setVisible(bool(text))

    def _on_platform_changed(self, *_args) -> None:
        if not self._install_busy:
            self._install_state = {}
            self._install_platform = ""
            self._install_timer.stop()
        platform = clean_choice(
            self.danmaku_platform_select.currentData(), DANMAKU_PLATFORMS,
            DEFAULT_DANMAKU_PLATFORM)
        self._set_danmaku_status(self._default_account_status_text(platform))
        self._refresh_dependencies()

    def _on_room_text_changed(self, platform: str, text: str) -> None:
        if clean_text(text):
            self._highlight_room_row(platform, False)
        self._refresh_danmaku_summary()

    def _highlight_room_row(self, platform: str, needs_input: bool) -> None:
        row = self.rows.get(self._room_row_key(platform))
        if row is None:
            return
        edit = self._room_edit(platform)
        missing = bool(needs_input) and not edit.text().strip()
        row.setProperty("needsAttention", missing)
        base_hint = BILI_ROOM_HINT if platform == "bili" else DOUYIN_ROOM_HINT
        row.hint_label.setText(ROOM_NEEDS_INPUT_HINT if missing else base_hint)
        style = row.style()
        if style is not None:
            style.unpolish(row)
            style.polish(row)

    @staticmethod
    def _secret_state(ref: str = DOUBAO_KEY_REF) -> str:
        if not tts_secrets.get(ref):
            return "还没设置"
        if tts_secrets.persisted(ref):
            return "已保存"
        return "没能保存上（只在本进程内存，重启就没了）"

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
        self.pet_volume_spin.setValue(
            clean_int(get("pet_volume", DEFAULT_PET_VOLUME), DEFAULT_PET_VOLUME, PET_VOLUME_RANGE))

        self.asr_backend_select.setCurrentData(
            clean_choice(get("voice_chat_asr_backend", DEFAULT_ASR_BACKEND), ASR_BACKENDS, DEFAULT_ASR_BACKEND))
        self.asr_url_edit.setText(clean_text(get("voice_chat_asr_url", "")))
        self.asr_language_select.setCurrentData(
            clean_choice(get("voice_chat_asr_language", DEFAULT_ASR_LANGUAGE), ASR_LANGUAGES, DEFAULT_ASR_LANGUAGE))
        self.asr_service_dir_edit.setText(clean_text(get("voice_chat_asr_service_dir", "")))
        self.asr_autostart_check.setChecked(
            clean_flag(get("voice_chat_asr_autostart", True), True))
        self.asr_model_dir_edit.setText(clean_text(get("voice_chat_asr_model_dir", "")))
        self.asr_device_select.setCurrentData(
            clean_choice(get("voice_chat_asr_device", "auto"), ASR_DEVICES, "auto"))

        self.tts_backend_select.setCurrentData(
            clean_choice(get("voice_chat_tts_backend", DEFAULT_TTS_BACKEND), TTS_BACKENDS, DEFAULT_TTS_BACKEND))
        self.tts_url_edit.setText(clean_text(get("voice_chat_tts_url", DEFAULT_TTS_URL)))
        self.tts_autostart_check.setChecked(clean_flag(get("voice_chat_tts_autostart", True), True))
        self.tts_service_dir_edit.setText(clean_text(get("voice_chat_tts_service_dir", "")))
        self.tts_model_gpt_edit.setText(clean_text(get("voice_chat_tts_model_gpt", "")))
        self.tts_model_sovits_edit.setText(clean_text(get("voice_chat_tts_model_sovits", "")))
        self.tts_ref_audio_edit.setText(clean_text(get("voice_chat_tts_ref_audio", "")))
        self.tts_ref_text_edit.setPlainText(clean_text(get("voice_chat_tts_ref_text", "")))
        self.tts_language_select.setCurrentData(
            clean_choice(get("voice_chat_tts_language", DEFAULT_TTS_LANGUAGE), TTS_LANGUAGES, DEFAULT_TTS_LANGUAGE))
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

        self.danmaku_enabled_check.setChecked(
            clean_flag(get("voice_chat_danmaku_enabled", DEFAULT_DANMAKU_ENABLED),
                       DEFAULT_DANMAKU_ENABLED))
        self.danmaku_speak_check.setChecked(
            clean_flag(get(DANMAKU_SPEAK_KEY, DEFAULT_DANMAKU_SPEAK),
                       DEFAULT_DANMAKU_SPEAK))
        platform = clean_choice(
            get("voice_chat_danmaku_platform", DEFAULT_DANMAKU_PLATFORM),
            DANMAKU_PLATFORMS, DEFAULT_DANMAKU_PLATFORM)
        self.danmaku_platform_select.blockSignals(True)
        self.danmaku_platform_select.setCurrentData(platform)
        self.danmaku_platform_select.blockSignals(False)
        self._current_platform = platform

        legacy_room = clean_text(get(LEGACY_ROOM_KEY, ""))
        bili_room = clean_text(get(BILI_ROOM_KEY, ""))
        douyin_room = clean_text(get(DOUYIN_LIVE_KEY, ""))
        if legacy_room:
            if platform == "douyin" and not douyin_room:
                douyin_room = legacy_room
            elif platform != "douyin" and not bili_room:
                bili_room = legacy_room
        self.danmaku_bili_room_edit.blockSignals(True)
        self.danmaku_bili_room_edit.setText(bili_room)
        self.danmaku_bili_room_edit.blockSignals(False)
        self.danmaku_douyin_room_edit.blockSignals(True)
        self.danmaku_douyin_room_edit.setText(douyin_room)
        self.danmaku_douyin_room_edit.blockSignals(False)

        self.danmaku_batch_ms_spin.setValue(
            clean_int(get("voice_chat_danmaku_batch_window_ms", DEFAULT_DANMAKU_BATCH_MS),
                      DEFAULT_DANMAKU_BATCH_MS, DANMAKU_BATCH_RANGE))
        self.danmaku_cooldown_ms_spin.setValue(
            clean_int(get("voice_chat_danmaku_cooldown_ms", DEFAULT_DANMAKU_COOLDOWN_MS),
                      DEFAULT_DANMAKU_COOLDOWN_MS, DANMAKU_COOLDOWN_RANGE))
        self.danmaku_cli_path_edit.setText(clean_text(get(DANMAKU_CLI_PATH_KEY, "")))
        self.danmaku_douyinlive_dir_edit.setText(clean_text(get(DOUYINLIVE_DIR_KEY, "")))

        self.secret_edit.clear()
        self._set_danmaku_status(self._default_account_status_text(platform))
        self._refresh_dependencies()
        self._refresh_hw_recommendation()

    def apply_to_config(self) -> None:
        """独立页兼容入口：模型/服务键 + 行为键一起写回。"""
        self.apply_model_to_config()
        self.apply_behavior_to_config()

    def apply_model_to_config(self) -> None:
        """「模型与 API」域写回：识别/合成服务参数 + 豆包云密钥（只进钥匙串）。"""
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
        """「语音对话」域写回：开关/音量/设备/断句/弹幕等行为键。"""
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

        platform = self.danmaku_platform_select.currentData() or DEFAULT_DANMAKU_PLATFORM
        bili_room = self.danmaku_bili_room_edit.text().strip()
        douyin_room = self.danmaku_douyin_room_edit.text().strip()
        set_value("voice_chat_danmaku_enabled", self.danmaku_enabled_check.isChecked())
        set_value("voice_chat_danmaku_platform", platform)
        set_value(BILI_ROOM_KEY, bili_room)
        set_value(DOUYIN_LIVE_KEY, douyin_room)
        # 旧键兼容镜像：当前平台的房间号（运行期消费方仍读旧键）
        if platform == "douyin":
            set_value(LEGACY_ROOM_KEY, douyin_room)
        elif platform == "bili":
            set_value(LEGACY_ROOM_KEY, bili_room)
        else:
            set_value(LEGACY_ROOM_KEY, bili_room)
        set_value("voice_chat_danmaku_batch_window_ms", self.danmaku_batch_ms_spin.value())
        set_value("voice_chat_danmaku_cooldown_ms", self.danmaku_cooldown_ms_spin.value())
        set_value(DANMAKU_SPEAK_KEY, self.danmaku_speak_check.isChecked())
        set_value(DANMAKU_CLI_PATH_KEY, self.danmaku_cli_path_edit.text().strip())
        set_value(DOUYINLIVE_DIR_KEY, self.danmaku_douyinlive_dir_edit.text().strip())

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

    # ------------------------------------------------------------ 账号区动作
    def _set_account_busy_flag(self, busy: bool) -> None:
        self._account_busy = bool(busy)
        self._refresh_account_area(query=False)

    def _confirm_change_text(self, platform: str) -> str:
        label = PLATFORM_LABELS.get(platform, "账号")
        if platform == "bili":
            return ("将退出当前B站账号并重新扫码登录；只清桌宠这边的登录状态，"
                    "不影响其他工具。")
        return f"将退出当前{label}账号并重新扫码登录；只清桌宠这边的登录状态。"

    def _confirm_logout_text(self, platform: str) -> str:
        if platform == "bili":
            return "只清桌宠这边的B站登录状态，不影响其他工具；确定退出吗？"
        return "退出后将清除桌宠这边保存的抖音账号登录状态；确定退出吗？"

    @staticmethod
    def _default_account_status_text(platform: str) -> str:
        if platform == "bili":
            return "B站匿名也能听；需要登录时点「扫码登录」。"
        if platform == "douyin":
            return "抖音需要先登录账号；点「扫码登录」用手机扫码。"
        return ""

    def _on_scan_login(self) -> None:
        if self._account_busy or self._install_busy:
            self._force_relogin = False
            return
        platform = self._current_platform
        if platform not in ("bili", "douyin"):
            self._force_relogin = False
            return
        force_relogin = self._force_relogin
        self._force_relogin = False
        self._set_account_busy_flag(True)
        try:
            if platform == "bili":
                self._run_bili_login(force_relogin=force_relogin)
            else:
                self._run_douyin_login()
        finally:
            self._account_busy = False
            self._refresh_account_area(query=True, force=True)

    def _run_bili_login(self, *, force_relogin: bool = False) -> None:
        from realtime_voice_chat.danmaku_login import auto_config
        from .danmaku_login_dialog import DanmakuLoginDialog

        override = self.danmaku_cli_path_edit.text().strip()
        manager = _make_danmaku_login_manager(self.config, override)
        dialog = DanmakuLoginDialog(
            manager, self, poll_interval_s=LOGIN_POLL_INTERVAL_S,
            reuse=not force_relogin)
        dialog.exec()
        if dialog.result() == QDialog.DialogCode.Accepted:
            result = auto_config(
                self.config, tts_secrets, cookie_header=dialog.cookie_header)
            self._apply_oneclick_result(result, "bili")
            return
        self._set_danmaku_status(dialog.result_message or "已取消扫码")
        self._refresh_danmaku_summary()

    def _run_douyin_login(self) -> None:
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
        dialog.exec()
        if (dialog.result() == QDialog.DialogCode.Accepted
                and dialog.account_id):
            result = auto_config_douyin(
                self.config,
                tts_secrets,
                dialog.account_id,
                room_id=_read_douyin_room_id(),
            )
            self._apply_oneclick_result(result, "douyin")
            return
        self._set_danmaku_status(dialog.result_message or "已取消扫码")
        self._refresh_danmaku_summary()

    def _perform_logout(self, platform: str) -> None:
        if platform == "bili":
            _logout_bili()
        elif platform == "douyin":
            _logout_douyin()
        self._status_cache.pop(platform, None)
        self._status_pending_platform = ""
        self._account_logged_in = False

    def _on_change_account(self) -> None:
        if self._account_busy or self._install_busy:
            return
        platform = self._current_platform
        if platform not in ("bili", "douyin"):
            return
        label = PLATFORM_LABELS.get(platform, "账号")
        if not self._confirm(f"更换{label}账号", self._confirm_change_text(platform)):
            return
        self._perform_logout(platform)
        self._force_relogin = platform == "bili"
        self._on_scan_login()

    def _on_logout_account(self) -> None:
        if self._account_busy or self._install_busy:
            return
        platform = self._current_platform
        if platform not in ("bili", "douyin"):
            return
        label = PLATFORM_LABELS.get(platform, "账号")
        if not self._confirm(f"退出{label}账号", self._confirm_logout_text(platform)):
            return
        self._perform_logout(platform)
        self._set_danmaku_status(f"已退出{label}账号")
        self._refresh_account_area(query=True, force=True)

    # ------------------------------------------------------------ 扫码一键配置
    def _apply_oneclick_result(self, result: dict, platform: str | None = None) -> None:
        """自动配置成功只回写相关控件，不整页 refresh_from_config（不吞别的未保存编辑）。"""
        result = result if isinstance(result, dict) else {}
        detail = _safe_user_text(result.get("detail"), "")
        default_platform = platform or self._current_platform
        if not result.get("ok"):
            self._set_danmaku_status(detail or "自动配置失败")
            self._refresh_danmaku_summary()
            return
        new_platform = clean_choice(
            result.get("platform") or default_platform,
            DANMAKU_PLATFORMS, default_platform if default_platform in ("bili", "douyin") else "bili")
        if new_platform not in ("bili", "douyin"):
            new_platform = default_platform if default_platform in ("bili", "douyin") else "bili"
        old_platform = clean_choice(
            self.danmaku_platform_select.currentData(), DANMAKU_PLATFORMS,
            DEFAULT_DANMAKU_PLATFORM)
        # 只写回开关/平台/房间/登录态相关控件
        enabled = clean_flag(
            self.config.get("voice_chat_danmaku_enabled", True), True) if self.config is not None else True
        self.danmaku_enabled_check.blockSignals(True)
        self.danmaku_enabled_check.setChecked(enabled)
        self.danmaku_enabled_check.blockSignals(False)
        if self.danmaku_platform_select.currentData() != new_platform:
            self.danmaku_platform_select.blockSignals(True)
            self.danmaku_platform_select.setCurrentData(new_platform)
            self.danmaku_platform_select.blockSignals(False)
        self._current_platform = new_platform
        room = clean_text(result.get("room_id"))
        if not room and self.config is not None:
            room = clean_text(self.config.get(_platform_room_key(new_platform), ""))
        if room:
            edit = self._room_edit(new_platform)
            edit.blockSignals(True)
            edit.setText(room)
            edit.blockSignals(False)
            if self.config is not None and hasattr(self.config, "set"):
                self.config.set(_platform_room_key(new_platform), room)
                self.config.set(LEGACY_ROOM_KEY, room)
        message = detail
        if old_platform != new_platform:
            message = (message + " " if message else "") + (
                f"已自动切换到{PLATFORM_LABELS.get(new_platform, '新平台')}并填好相关设置。")
        self._set_danmaku_status(message)
        self._status_cache.pop(new_platform, None)
        self._status_pending_platform = ""
        self._refresh_dependencies()
        self._highlight_room_row(new_platform, bool(result.get("room_id_missing")))
        self._refresh_danmaku_summary()

    def _on_bili_oneclick(self) -> None:
        """兼容旧调用：B站登录 + 自动配置。"""
        if self.danmaku_platform_select.currentData() != "bili":
            self.danmaku_platform_select.setCurrentData("bili")
        self._on_scan_login()

    def _on_douyin_oneclick(self) -> None:
        """兼容旧调用：抖音登录 + 自动配置。"""
        if self.danmaku_platform_select.currentData() != "douyin":
            self.danmaku_platform_select.setCurrentData("douyin")
        self._on_scan_login()

    # ------------------------------------------------------------ 一键安装
    def _on_install_clicked(self) -> None:
        platform = self._current_platform
        if platform not in ("bili", "douyin") or self._install_busy:
            return
        self._start_install(platform)

    def _start_install(self, platform: str) -> None:
        self._install_busy = True
        self._install_platform = platform
        self._install_state = {
            "state": "downloading", "version": "", "downloaded_bytes": 0,
            "total_bytes": None, "error": "", "hint": "",
        }
        self._install_queue = queue.Queue()
        self.danmaku_platform_select.setEnabled(False)
        self._render_install_state()
        self._refresh_account_area(query=False)
        out = self._install_queue
        thread = threading.Thread(
            target=self._install_worker, args=(platform, out),
            name="voice-chat-danmaku-install", daemon=True)
        thread.start()
        self._install_timer.start()

    def _install_worker(self, platform: str, out: queue.Queue) -> None:
        def progress_cb(*args) -> None:
            out.put(("progress", _coerce_progress(*args)))

        try:
            result = _install_bit(progress_cb) if platform == "bili" else _install_douyinlive(progress_cb)
            if not isinstance(result, dict):
                result = {"state": "error", "error": "安装失败，请重试"}
            out.put(("result", dict(result)))
        except Exception as exc:  # noqa: BLE001 - 工作线程兜底，不给界面漏原始异常
            logger.warning("弹幕组件安装失败：%s", exc)
            out.put(("error", "安装失败，请稍后重试"))

    def _poll_install(self) -> None:
        out = self._install_queue
        if out is None:
            self._install_timer.stop()
            return
        finished = False
        while True:
            try:
                kind, payload = out.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                if isinstance(payload, dict):
                    self._install_state.update(payload)
                    self._install_state.setdefault("state", "downloading")
                    self._render_install_state()
            elif kind == "result":
                state = clean_text(payload.get("state")).lower()
                if state in ("installed", "success"):
                    state = "done"
                if state not in ("downloading", "installing", "done", "error", "busy"):
                    state = "done" if not payload.get("error") else "error"
                self._install_state.update(payload)
                self._install_state["state"] = "error" if state == "busy" else state
                if state == "busy":
                    self._install_state["error"] = payload.get("hint") or "已有安装正在进行"
                finished = True
                self._render_install_state()
            elif kind == "error":
                self._install_state.update({
                    "state": "error", "error": _safe_user_text(payload, "安装失败，请重试"),
                })
                finished = True
                self._render_install_state()
        if finished:
            self._finish_install()

    def _finish_install(self) -> None:
        self._install_timer.stop()
        self._install_queue = None
        self._install_busy = False
        self.danmaku_platform_select.setEnabled(True)
        if self._install_state.get("state") == "done":
            self._set_danmaku_status("安装完成，可以扫码登录了。")
        self._render_install_state()
        self._refresh_account_area(query=True, force=True)

    def _render_install_state(self) -> None:
        state = clean_text((self._install_state or {}).get("state")).lower()
        if not state:
            return
        platform = self._install_platform or self._current_platform
        label = PLATFORM_LABELS.get(platform, "")
        text = install_progress_text(self._install_state)
        self.danmaku_install_status.setText(text)
        self.danmaku_install_status.setAccessibleName(text)
        if state in ("done", "installed", "success"):
            self.danmaku_install_progress.setRange(0, 100)
            self.danmaku_install_progress.setValue(100)
            self.danmaku_install_progress.show()
        elif state == "error":
            self.danmaku_install_progress.hide()
        elif state in ("installing", "verifying"):
            self.danmaku_install_progress.setRange(0, 100)
            self.danmaku_install_progress.setValue(100)
            self.danmaku_install_progress.show()
        else:
            total = self._install_state.get("total_bytes")
            downloaded = self._install_state.get("downloaded_bytes") or 0
            try:
                total_num = float(total) if total is not None else 0
            except (TypeError, ValueError):
                total_num = 0
            if total_num > 0:
                self.danmaku_install_progress.setRange(0, 100)
                self.danmaku_install_progress.setValue(
                    max(0, min(100, int(round(float(downloaded) / total_num * 100)))))
            else:
                self.danmaku_install_progress.setRange(0, 0)
            self.danmaku_install_progress.show()
        busy = self._install_busy
        self.danmaku_install_btn.setText("重试安装" if state == "error" else "一键安装")
        self.danmaku_install_btn.setEnabled(not busy)
        row = self.rows.get(DANMAKU_INSTALL_ROW_KEY)
        if row is not None:
            row.setVisible(True)
            row.label.setText(f"一键安装（{label}）" if label else "一键安装")

    def _refresh_install_visibility(self, platform: str) -> None:
        row = self.rows.get(DANMAKU_INSTALL_ROW_KEY)
        if row is None:
            return
        active = platform in ("bili", "douyin")
        if not active:
            row.setVisible(False)
            return
        installed = bool((self._account_status or {}).get("installed"))
        state = clean_text((self._install_state or {}).get("state")).lower()
        show = (not installed) or self._install_busy or state in (
            "downloading", "installing", "done", "error")
        row.setVisible(show)
        if show:
            label = PLATFORM_LABELS.get(platform, "")
            row.label.setText(f"一键安装（{label}）" if label else "一键安装")
            if not state and not installed:
                self.danmaku_install_status.setText("点「一键安装」自动下载并校验。")
                self.danmaku_install_progress.hide()
            self.danmaku_install_btn.setText("重试安装" if state == "error" else "一键安装")
            self.danmaku_install_btn.setEnabled(
                not self._install_busy and not self._account_busy)
        else:
            self.danmaku_install_status.setText("")
            self.danmaku_install_progress.hide()
            self.danmaku_install_btn.setEnabled(False)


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
