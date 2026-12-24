# -*- coding: utf-8 -*-
"""语音对话缺项主动提示弹窗（非阻塞 QDialog）+ 纯逻辑缺项收集。

``collect_voice_setup_issues`` 只读配置/密钥/服务状态，不启动/不杀任何进程，
供宿主在语音对话缺组件或服务未就绪时收集可行动的问题卡片：
- 模型 API Key 缺失（与 AI 对话当前 active provider 共用，兼容遗留 key）；
- 豆包云密钥缺失（仅当实际 ASR / TTS 后端需要豆包云）；
- 本地 ASR 未安装 / 模型未下载 / 启动失败 / 探测失败 / 未启动；
- 本地 GPT-SoVITS 缺参考音频 / 安装目录不完整 / 服务失败 / 未运行；
- 语音对话服务自身构建/启动失败原因（voice_error）。

``VoiceSetupDialog`` 为 modeless 对话框：每个问题一张卡片（图标/标题/原因/动作），
底部「打开设置」/「稍后再说」。打开指引与链接走 ``os.startfile`` /
``QDesktopServices`` 兜底，失败只记日志并显示状态文本，绝不静默吞掉。
Qt 导入只在本模块（宿主应懒 import 本模块，避免启动/无 Qt 路径负担）。
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import feature_activation as feature_activation_mod
from . import tts_secrets
from . import voice_factory

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
ASR_MODEL_URL = "https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo"
QWEN3_ASR_MODEL_URL = "https://huggingface.co/Qwen/Qwen3-ASR-0.6B"
ASR_MODEL_URLS = {"whisper": ASR_MODEL_URL, "qwen3": QWEN3_ASR_MODEL_URL}
ASR_MODEL_LABELS = {"whisper": "faster-whisper-large-v3-turbo", "qwen3": "Qwen3-ASR-0.6B"}
LOCAL_ASR_GUIDE = "LOCAL-ASR-安装指引.md"
GPT_SOVITS_GUIDE = "GPT-SOVITS-安装指引.md"
DOUBAO_SECRET = "voice_chat/doubao_key"


def guide_path(filename: str, *, repo_root=None) -> Path:
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    return root / str(filename)


def open_guide_file(filename: str, *, repo_root=None) -> bool:
    """打开仓库根目录的安装指引；成功返回 True，失败记日志返回 False。"""
    path = guide_path(filename, repo_root=repo_root)
    if not path.is_file():
        log.warning("安装指引文件不存在：%s", path)
        return False
    if os.name == "nt" and hasattr(os, "startfile"):
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]
            return True
        except Exception:
            log.exception("os.startfile 打开安装指引失败：%s", path)
    try:
        if QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            return True
        log.warning("QDesktopServices 打开安装指引返回 False：%s", path)
    except Exception:
        log.exception("QDesktopServices 打开安装指引失败：%s", path)
    return False


def open_url(url: str) -> bool:
    """用系统浏览器打开链接；成功返回 True，失败记日志返回 False。"""
    try:
        if QDesktopServices.openUrl(QUrl(str(url))):
            return True
    except Exception:
        log.exception("QDesktopServices 打开链接失败：%s", url)
    try:
        import webbrowser

        if webbrowser.open(str(url)):
            return True
    except Exception:
        log.exception("webbrowser 打开链接失败：%s", url)
    log.warning("无法打开链接：%s", url)
    return False


def _cfg(config, key, default=None):
    try:
        return config.get(key, default)
    except Exception:
        return default


def _secret(secrets, key) -> str:
    store = secrets if secrets is not None else tts_secrets
    try:
        return str(store.get(key) or "").strip()
    except Exception:
        log.exception("读取密钥失败：%s", key)
        return ""


def _settings_cb(open_settings, page: str):
    if callable(open_settings):
        return lambda: open_settings(page)
    return None


def _guide_cb(open_guide, filename: str):
    if callable(open_guide):
        return lambda: open_guide(filename)
    return None


def _url_cb(open_url_cb, url: str):
    if callable(open_url_cb):
        return lambda: open_url_cb(url)
    return None


def _recheck_cb(recheck):
    if callable(recheck):
        return lambda: recheck()
    return None


def _default_asr_manager(config):
    try:
        from realtime_voice_chat.asr_service import (
            LocalAsrServiceManager,
            normalize_local_asr_backend,
            state_file_name_for_backend,
        )

        base_dir = getattr(config, "dir", None)
        backend = normalize_local_asr_backend(
            _cfg(config, "voice_chat_asr_backend", "whisper"))
        status_path = (
            str(Path(base_dir) / state_file_name_for_backend(backend))
            if base_dir else ""
        )
        return LocalAsrServiceManager(
            service_dir=str(_cfg(config, "voice_chat_asr_service_dir", "") or "").strip(),
            url=(
                str(_cfg(config, "voice_chat_asr_url", "") or "").strip()
                or voice_factory.default_local_asr_url(backend)
            ),
            status_path=status_path,
            model_dir=str(_cfg(config, "voice_chat_asr_model_dir", "") or "").strip(),
            model="",
            device=str(_cfg(config, "voice_chat_asr_device", "auto") or "auto").strip() or "auto",
            config_dir=str(base_dir) if base_dir else "",
            language=str(_cfg(config, "voice_chat_asr_language", "zh") or "zh").strip() or "zh",
            backend=backend,
            log=lambda *_args: None,
        )
    except Exception:
        log.debug("构造本地语音识别服务管理器失败", exc_info=True)
        return None


def _tts_service_dir(config) -> str:
    """GPT-SoVITS 服务目录：手填优先，留空则使用已安装的 ``tts-gpt-sovits`` 服务包。"""
    raw = str(_cfg(config, "voice_chat_tts_service_dir", "") or "").strip()
    if raw:
        return raw
    try:
        from .voice_components import resolve_tts_service_dir

        return resolve_tts_service_dir(config)
    except Exception:
        log.debug("解析本地 TTS 服务包目录失败", exc_info=True)
        return ""


def _default_tts_manager(config):
    try:
        from realtime_voice_chat.tts_service import GptSovitsServiceManager

        base_dir = getattr(config, "dir", None)
        status_path = (
            str(Path(base_dir) / "voice-tts-service.json") if base_dir else ""
        )
        return GptSovitsServiceManager(
            service_dir=_tts_service_dir(config),
            url=(
                str(_cfg(config, "voice_chat_tts_url", "") or "").strip()
                or "http://127.0.0.1:9880"
            ),
            status_path=status_path,
            log=lambda *_args: None,
        )
    except Exception:
        log.debug("构造本地合成服务管理器失败", exc_info=True)
        return None


def _tts_path_problem(config) -> str:
    service_dir = _tts_service_dir(config)
    if not service_dir or not os.path.isdir(service_dir):
        return "缺少 GPT-SoVITS 安装目录"
    exe_name = "python.exe" if os.name == "nt" else "python"
    if not os.path.isfile(os.path.join(service_dir, "runtime", exe_name)):
        return "缺少 runtime\\python.exe" if os.name == "nt" else "缺少 runtime/python"
    if not os.path.isfile(os.path.join(service_dir, "api_v2.py")):
        return "缺少 api_v2.py"
    return ""


def _error_covered(error_text: str, issues: list[dict]) -> bool:
    ids = {issue.get("id") for issue in issues}
    if "llm_key" in ids and ("API Key" in error_text or "LLM" in error_text):
        return True
    if "doubao_key" in ids and "豆包" in error_text:
        return True
    if "asr_service" in ids and (
            "识别" in error_text or "ASR" in error_text or "asr" in error_text):
        return True
    if any(i in ids for i in ("tts_install", "tts_ref_audio", "tts_service")) and (
            "合成" in error_text or "GPT-SoVITS" in error_text or "TTS" in error_text):
        return True
    return False


def collect_voice_setup_issues(
    config,
    *,
    secrets=None,
    tts_manager=None,
    asr_manager=None,
    voice_error="",
    open_settings=None,
    open_guide=None,
    open_url=None,
    recheck=None,
) -> list[dict]:
    """收集语音对话缺项，返回 ``[{id,title,reason,settings_page,actions}]``。

    ``actions`` 为 ``[(label, callback)]``；callback 为 None 时由弹窗按 label
    走默认路由。``voice_chat_enabled`` 关闭或模块未激活时返回空列表。
    """
    issues: list[dict] = []
    if not bool(_cfg(config, "voice_chat_enabled", False)):
        return issues
    try:
        if not feature_activation_mod.is_active("voice_chat"):
            return issues
    except Exception:
        log.debug("查询语音对话模块激活状态失败", exc_info=True)

    try:
        llm_key = voice_factory.resolve_llm_key(config, secrets=secrets)
    except Exception:
        log.debug("解析模型密钥失败", exc_info=True)
        llm_key = ""
    if not llm_key:
        issues.append({
            "id": "llm_key",
            "title": "缺少模型 API Key",
            "reason": "语音对话的回复模型还没配置 API Key，请在「模型与 API → 对话模型」里填写。",
            "settings_page": "models",
            "actions": [
                ("去「模型与 API」配置",
                 _settings_cb(open_settings, "models")),
            ],
        })

    try:
        asr_backend = voice_factory.resolve_asr_backend(
            config, log=lambda *_args: None)
    except Exception:
        asr_backend = voice_factory.DEFAULT_ASR_BACKEND
    try:
        tts_backend = voice_factory.resolve_tts_backend(
            config, log=lambda *_args: None)
    except Exception:
        tts_backend = voice_factory.DEFAULT_TTS_BACKEND
    tts_backend = (
        str(tts_backend or voice_factory.DEFAULT_TTS_BACKEND).strip().lower()
        or voice_factory.DEFAULT_TTS_BACKEND
    )

    needs_doubao = (
        asr_backend == voice_factory.DEFAULT_ASR_BACKEND
        or tts_backend == "doubao_cloud"
    )
    if needs_doubao and not _secret(secrets, DOUBAO_SECRET):
        cloud_parts = []
        if asr_backend == voice_factory.DEFAULT_ASR_BACKEND:
            cloud_parts.append("语音识别")
        if tts_backend == "doubao_cloud":
            cloud_parts.append("语音合成")
        joined = "与".join(cloud_parts) or "语音服务"
        issues.append({
            "id": "doubao_key",
            "title": "缺少豆包云密钥",
            "reason": f"当前使用豆包云{joined}，需要在「模型与 API → 语音合成」里填写豆包云 API Key。",
            "settings_page": "models",
            "actions": [
                ("去「模型与 API」填写",
                 _settings_cb(open_settings, "models")),
                ("改用本地语音包",
                 _settings_cb(open_settings, "models")),
            ],
        })

    if voice_factory.is_local_asr_backend(asr_backend):
        manager = asr_manager if asr_manager is not None else _default_asr_manager(config)
        if manager is None:
            issues.append({
                "id": "asr_service",
                "title": "本地语音识别服务不可用",
                "reason": "没有找到本地语音识别服务管理组件。",
                "settings_page": "models",
                "actions": [
                    ("下载本地语音包", _settings_cb(open_settings, "models")),
                    ("打开安装指引", _guide_cb(open_guide, LOCAL_ASR_GUIDE)),
                    ("重新检查", _recheck_cb(recheck)),
                ],
            })
        else:
            status = {}
            failed_query = ""
            try:
                raw = manager.status()
                status = raw if isinstance(raw, dict) else {}
            except Exception as exc:
                failed_query = f"{type(exc).__name__}: {exc}"
            if failed_query:
                issues.append({
                    "id": "asr_service",
                    "title": "本地语音识别服务状态查询失败",
                    "reason": failed_query,
                    "settings_page": "models",
                    "actions": [
                        ("下载本地语音包", _settings_cb(open_settings, "models")),
                        ("打开安装指引", _guide_cb(open_guide, LOCAL_ASR_GUIDE)),
                        ("重新检查", _recheck_cb(recheck)),
                    ],
                })
            else:
                state = str(status.get("state") or "").strip().lower()
                reason = str(status.get("reason") or "").strip()
                if state == "not_installed":
                    issues.append({
                        "id": "asr_service",
                        "title": "本地语音识别服务未安装",
                        "reason": reason or "还没有安装本地语音识别运行环境，安装后才能离线转写。",
                        "settings_page": "models",
                        "actions": [
                            ("下载本地语音包", _settings_cb(open_settings, "models")),
                            ("打开安装指引", _guide_cb(open_guide, LOCAL_ASR_GUIDE)),
                            ("重新检查", _recheck_cb(recheck)),
                        ],
                    })
                elif state == "model_missing":
                    asr_key = "qwen3" if asr_backend == "qwen3" else "whisper"
                    issues.append({
                        "id": "asr_service",
                        "title": "本地语音识别模型未下载",
                        "reason": reason or f"需要下载 {ASR_MODEL_LABELS[asr_key]} 模型文件。",
                        "settings_page": "models",
                        "actions": [
                            ("下载本地语音包", _settings_cb(open_settings, "models")),
                            ("下载模型", _url_cb(open_url, ASR_MODEL_URLS[asr_key])),
                            ("打开安装指引", _guide_cb(open_guide, LOCAL_ASR_GUIDE)),
                            ("重新检查", _recheck_cb(recheck)),
                        ],
                    })
                elif state in ("failed", "probe_failed"):
                    title = (
                        "本地语音识别服务启动失败"
                        if state == "failed"
                        else "本地语音识别服务无响应"
                    )
                    default_reason = (
                        "本地语音识别服务启动失败，请检查安装与端口占用。"
                        if state == "failed"
                        else "探测不到本地语音识别服务，请确认服务已启动。"
                    )
                    issues.append({
                        "id": "asr_service",
                        "title": title,
                        "reason": reason or default_reason,
                        "settings_page": "models",
                        "actions": [
                            ("下载本地语音包", _settings_cb(open_settings, "models")),
                            ("打开安装指引", _guide_cb(open_guide, LOCAL_ASR_GUIDE)),
                            ("重新检查", _recheck_cb(recheck)),
                        ],
                    })
                elif state == "stopped":
                    autostart = bool(_cfg(config, "voice_chat_asr_autostart", True))
                    default_reason = (
                        "本地语音识别服务当前没有运行，开启语音对话时会自动启动。"
                        if autostart
                        else "本地语音识别服务当前没有运行，且自动启动已关闭。"
                    )
                    issues.append({
                        "id": "asr_service",
                        "title": "本地语音识别服务未启动",
                        "reason": reason or default_reason,
                        "settings_page": "models",
                        "actions": [
                            ("去设置启动", _settings_cb(open_settings, "models")),
                            ("重新检查", _recheck_cb(recheck)),
                        ],
                    })

    if tts_backend == "gpt_sovits":
        ref_audio = str(_cfg(config, "voice_chat_tts_ref_audio", "") or "").strip()
        if not ref_audio:
            issues.append({
                "id": "tts_ref_audio",
                "title": "缺少参考音频",
                "reason": "本地 GPT-SoVITS 需要一段参考音频和对应文本才能克隆音色。",
                "settings_page": "models",
                "actions": [
                    ("去设置配置", _settings_cb(open_settings, "models")),
                    ("打开安装指引", _guide_cb(open_guide, GPT_SOVITS_GUIDE)),
                ],
            })
        problem = _tts_path_problem(config)
        if problem:
            issues.append({
                "id": "tts_install",
                "title": "GPT-SoVITS 未安装或不完整",
                "reason": problem,
                "settings_page": "models",
                "actions": [
                    ("下载本地语音包", _settings_cb(open_settings, "models")),
                    ("打开安装指引", _guide_cb(open_guide, GPT_SOVITS_GUIDE)),
                ],
            })
        else:
            manager = tts_manager if tts_manager is not None else _default_tts_manager(config)
            if manager is not None:
                status = {}
                failed_query = ""
                try:
                    raw = manager.status()
                    status = raw if isinstance(raw, dict) else {}
                except Exception as exc:
                    failed_query = f"{type(exc).__name__}: {exc}"
                if failed_query:
                    issues.append({
                        "id": "tts_service",
                        "title": "本地语音合成服务状态查询失败",
                        "reason": failed_query,
                        "settings_page": "models",
                        "actions": [
                            ("打开安装指引", _guide_cb(open_guide, GPT_SOVITS_GUIDE)),
                            ("重新检查", _recheck_cb(recheck)),
                        ],
                    })
                else:
                    state = str(status.get("state") or "").strip().lower()
                    reason = str(status.get("reason") or "").strip()
                    if state in ("failed", "probe_failed"):
                        default_reason = (
                            "GPT-SoVITS 本地合成服务启动失败。"
                            if state == "failed"
                            else "探测不到 GPT-SoVITS 本地合成服务。"
                        )
                        issues.append({
                            "id": "tts_service",
                            "title": "本地语音合成服务启动失败",
                            "reason": reason or default_reason,
                            "settings_page": "models",
                            "actions": [
                                ("下载本地语音包", _settings_cb(open_settings, "models")),
                                ("打开安装指引", _guide_cb(open_guide, GPT_SOVITS_GUIDE)),
                                ("重新检查", _recheck_cb(recheck)),
                            ],
                        })
                    elif state == "stopped":
                        autostart = bool(_cfg(config, "voice_chat_tts_autostart", True))
                        default_reason = (
                            "GPT-SoVITS 本地合成服务当前没有运行，开启语音对话时会自动启动。"
                            if autostart
                            else "GPT-SoVITS 本地合成服务当前没有运行，且自动启动已关闭。"
                        )
                        issues.append({
                            "id": "tts_service",
                            "title": "本地语音合成服务未运行",
                            "reason": reason or default_reason,
                            "settings_page": "models",
                            "actions": [
                                ("打开安装指引", _guide_cb(open_guide, GPT_SOVITS_GUIDE)),
                                ("去设置启动", _settings_cb(open_settings, "models")),
                                ("重新检查", _recheck_cb(recheck)),
                            ],
                        })

    error_text = str(voice_error or "").strip()
    if error_text and not _error_covered(error_text, issues):
        issues.append({
            "id": "voice_error",
            "title": "语音对话启动失败",
            "reason": error_text,
            "settings_page": "models",
            "actions": [
                ("重新检查", _recheck_cb(recheck)),
                ("打开设置", _settings_cb(open_settings, "models")),
            ],
        })
    return issues


_DIALOG_QSS = """
QDialog#voiceSetupDialog {
    background: #f7f8fb;
}
QLabel#voiceSetupTitle {
    font-size: 20px;
    font-weight: 700;
    color: #1f2430;
}
QLabel#voiceSetupSubtitle {
    font-size: 13px;
    color: #5c6475;
}
QFrame#voiceSetupCard {
    background: #ffffff;
    border: 1px solid #e2e6ef;
    border-radius: 12px;
}
QLabel#voiceSetupIcon {
    background: #fff1e0;
    color: #b45309;
    border-radius: 16px;
    font-size: 16px;
    font-weight: 700;
    min-width: 32px;
    max-width: 32px;
    min-height: 32px;
    max-height: 32px;
    qproperty-alignment: AlignCenter;
}
QLabel#voiceSetupIssueTitle {
    font-size: 14px;
    font-weight: 600;
    color: #1f2430;
}
QLabel#voiceSetupIssueReason {
    font-size: 12px;
    color: #5c6475;
}
QPushButton#voiceSetupOpenSettings {
    background: #2563eb;
    color: #ffffff;
    border: none;
    border-radius: 8px;
    padding: 8px 18px;
    font-weight: 600;
}
QPushButton#voiceSetupOpenSettings:hover {
    background: #1d4ed8;
}
QPushButton#voiceSetupLater, QPushButton#voiceSetupRecheck {
    background: #eef1f6;
    color: #374151;
    border: none;
    border-radius: 8px;
    padding: 8px 18px;
}
QLabel#voiceSetupStatus {
    font-size: 12px;
    color: #b45309;
}
"""


class VoiceSetupDialog(QDialog):
    """语音对话缺项主动提示（modeless，不阻塞桌宠交互）。"""

    #: 用户点了底部「重新检查」：宿主据此重算缺项并调 ``update_issues``（异步也支持）。
    recheckRequested = Signal()

    def __init__(
        self,
        issues,
        *,
        parent=None,
        open_settings=None,
        open_guide=None,
        open_url=None,
        recheck=None,
        on_recheck=None,
        repo_root=None,
    ):
        super().__init__(parent)
        self.setObjectName("voiceSetupDialog")
        self.setWindowTitle("语音对话配置")
        self.setModal(False)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setStyleSheet(_DIALOG_QSS)
        self.setMinimumWidth(560)
        self.setSizeGripEnabled(True)
        self._open_settings_cb = open_settings
        self._open_guide_cb = open_guide
        self._open_url_cb = open_url
        self._recheck_cb = recheck
        self._on_recheck_cb = on_recheck
        self._repo_root = repo_root
        self.issues: list[dict] = []
        self._cards: list[QWidget] = []
        self._build_ui()
        self.update_issues(issues)

    # ------------------------------------------------------------ 构建
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 18)
        root.setSpacing(14)

        self.title_label = QLabel("语音对话还差一点配置", self)
        self.title_label.setObjectName("voiceSetupTitle")
        root.addWidget(self.title_label)

        self.subtitle_label = QLabel(
            "补齐下面这些项目后，桌宠就能听见你并开口说话。", self)
        self.subtitle_label.setObjectName("voiceSetupSubtitle")
        self.subtitle_label.setWordWrap(True)
        root.addWidget(self.subtitle_label)

        self._cards_host = QWidget(self)
        self._cards_layout = QVBoxLayout(self._cards_host)
        self._cards_layout.setContentsMargins(0, 0, 0, 0)
        self._cards_layout.setSpacing(12)
        self._cards_layout.addStretch(1)

        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setWidget(self._cards_host)
        root.addWidget(self._scroll, 1)

        self.status_label = QLabel("", self)
        self.status_label.setObjectName("voiceSetupStatus")
        self.status_label.setWordWrap(True)
        self.status_label.setVisible(False)
        root.addWidget(self.status_label)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self.recheck_button = QPushButton("重新检查", self)
        self.recheck_button.setObjectName("voiceSetupRecheck")
        self.recheck_button.setAutoDefault(False)
        self.recheck_button.setDefault(False)
        self.recheck_button.clicked.connect(self._on_recheck_clicked)
        footer.addWidget(self.recheck_button)
        self.later_button = QPushButton("稍后再说", self)
        self.later_button.setObjectName("voiceSetupLater")
        self.later_button.setAutoDefault(False)
        self.later_button.setDefault(False)
        self.later_button.clicked.connect(self.reject)
        footer.addWidget(self.later_button)
        self.open_settings_button = QPushButton("打开设置", self)
        self.open_settings_button.setObjectName("voiceSetupOpenSettings")
        self.open_settings_button.setAutoDefault(False)
        self.open_settings_button.setDefault(False)
        self.open_settings_button.clicked.connect(self._on_open_settings_clicked)
        footer.addWidget(self.open_settings_button)
        root.addLayout(footer)

    # ------------------------------------------------------------ 数据
    def update_issues(self, issues):
        issues = [issue for issue in (issues or []) if isinstance(issue, dict)]
        self.issues = list(issues)
        for card in self._cards:
            try:
                self._cards_layout.removeWidget(card)
                card.deleteLater()
            except Exception:
                log.debug("清理语音配置卡片失败", exc_info=True)
        self._cards = []
        for issue in issues:
            card = self._build_card(issue)
            self._cards.append(card)
            self._cards_layout.insertWidget(
                max(0, self._cards_layout.count() - 1), card)
        if not issues:
            empty = QLabel("配置已补齐，可以开始语音对话了。", self._cards_host)
            empty.setObjectName("voiceSetupIssueReason")
            empty.setWordWrap(True)
            self._cards.append(empty)
            self._cards_layout.insertWidget(
                max(0, self._cards_layout.count() - 1), empty)
        if self.status_label.text() == "正在重新检查…":
            self._set_status("")
        self.adjustSize()

    def _build_card(self, issue: dict) -> QWidget:
        issue_id = str(issue.get("id") or "")
        card = QFrame(self._cards_host)
        card.setObjectName("voiceSetupCard")
        card.setProperty("issueId", issue_id)
        layout = QHBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(12)

        icon = QLabel("!", card)
        icon.setObjectName("voiceSetupIcon")
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)

        body = QVBoxLayout()
        body.setSpacing(6)
        title = QLabel(str(issue.get("title") or "配置项缺失"), card)
        title.setObjectName("voiceSetupIssueTitle")
        title.setWordWrap(True)
        body.addWidget(title)
        reason = QLabel(str(issue.get("reason") or ""), card)
        reason.setObjectName("voiceSetupIssueReason")
        reason.setWordWrap(True)
        reason.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        body.addWidget(reason)

        actions = issue.get("actions") or []
        if actions:
            row = QHBoxLayout()
            row.setSpacing(8)
            for index, action in enumerate(actions):
                if isinstance(action, (tuple, list)) and len(action) >= 2:
                    label, callback = action[0], action[1]
                else:
                    label, callback = str(action), None
                button = QPushButton(str(label), card)
                button.setObjectName(f"voiceSetupAction_{issue_id}_{index}")
                button.setAutoDefault(False)
                button.setDefault(False)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.clicked.connect(
                    lambda _checked=False, cb=callback, iid=issue_id, lbl=str(label):
                    self._invoke_action(cb, iid, lbl))
                row.addWidget(button)
            row.addStretch(1)
            body.addLayout(row)
        layout.addLayout(body, 1)
        return card

    # ------------------------------------------------------------ 动作
    def _set_status(self, text: str):
        self.status_label.setText(str(text or ""))
        self.status_label.setVisible(bool(text))

    def _on_open_settings_clicked(self):
        page = "models"
        for issue in self.issues:
            page = str(issue.get("settings_page") or "") or page
            break
        self._open_settings_page(page)

    def _open_settings_page(self, page: str):
        if callable(self._open_settings_cb):
            try:
                self._open_settings_cb(page)
                return
            except Exception as exc:
                log.exception("打开设置页失败：%s", page)
                self._set_status(f"打开设置失败：{exc}")
                return
        log.warning("未提供打开设置回调（page=%s）", page)
        self._set_status("没有可用的设置入口，请手动打开设置。")

    def _open_guide(self, filename: str):
        if callable(self._open_guide_cb):
            try:
                ok = self._open_guide_cb(filename)
                if ok is False:
                    self._set_status(f"打开安装指引失败：{filename}")
                return
            except Exception as exc:
                log.exception("打开安装指引失败：%s", filename)
                self._set_status(f"打开安装指引失败：{exc}")
                return
        if not open_guide_file(filename, repo_root=self._repo_root):
            self._set_status(f"安装指引不存在或无法打开：{filename}")

    def _open_url(self, url: str):
        if callable(self._open_url_cb):
            try:
                ok = self._open_url_cb(url)
                if ok is False:
                    self._set_status(f"无法打开链接：{url}")
                return
            except Exception as exc:
                log.exception("打开链接失败：%s", url)
                self._set_status(f"打开链接失败：{exc}")
                return
        if not open_url(url):
            self._set_status(f"无法打开链接：{url}")

    def _on_recheck_clicked(self):
        """底部「重新检查」：给宿主信号，同时兼容传入的同步重新检查回调。"""
        self._set_status("正在重新检查…")
        callback = self._on_recheck_cb if callable(self._on_recheck_cb) else self._recheck_cb
        if callable(callback):
            try:
                result = callback()
            except Exception as exc:
                log.exception("重新检查语音配置失败")
                self._set_status(f"重新检查失败：{exc}")
                return
            if isinstance(result, list):
                self.update_issues(result)
                if not result:
                    self.close()
        self.recheckRequested.emit()

    def _run_recheck(self):
        if not callable(self._recheck_cb) and not callable(self._on_recheck_cb):
            log.warning("未提供重新检查回调")
            return
        self._on_recheck_clicked()

    def _invoke_action(self, callback, issue_id: str, label: str):
        if callable(callback):
            try:
                result = callback()
            except Exception as exc:
                log.exception("语音配置动作执行失败：%s", label)
                self._set_status(f"操作失败：{exc}")
                return
            if isinstance(result, list):
                self.update_issues(result)
                if not result and "重新检查" in label:
                    self.close()
            return
        if isinstance(callback, str):
            self._route_action(callback, issue_id, label)
            return
        self._route_action("", issue_id, label)

    def _route_action(self, action_id: str, issue_id: str, label: str):
        if action_id.startswith("settings:"):
            self._open_settings_page(action_id.split(":", 1)[1] or "voice_chat")
            return
        if action_id.startswith("guide:"):
            self._open_guide(action_id.split(":", 1)[1])
            return
        if action_id.startswith("url:"):
            self._open_url(action_id.split(":", 1)[1])
            return
        if action_id == "recheck" or "重新检查" in label:
            self._run_recheck()
            return
        if "模型与 API" in label:
            self._open_settings_page("models")
            return
        if "下载模型" in label:
            self._open_url(ASR_MODEL_URL)
            return
        if "安装指引" in label:
            guide = LOCAL_ASR_GUIDE if issue_id.startswith("asr") else GPT_SOVITS_GUIDE
            self._open_guide(guide)
            return
        if "设置" in label:
            self._open_settings_page("voice_chat")
            return
        log.warning("未知语音配置动作：%s（issue=%s）", label, issue_id)
        self._set_status(f"未知操作：{label}")
