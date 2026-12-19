# -*- coding: utf-8 -*-
"""「模型与 API」域 · 语音识别小节顶部的本地识别服务状态条。

设置页是只读观察者：本地识别服务由主进程按 ``voice_chat_asr_*`` 配置起停，这里通过
``realtime_voice_chat.asr_service.LocalAsrServiceManager``（惰性导入，模块缺席时降级为
「检测失败」）读取状态，并把每种状态翻译成一句明确的中文 + 下一步该做什么。

刷新纪律与 TTS 状态条一致：只在控件真正可见时每 2 秒刷新；探测在 worker 线程里跑，
结果只经纯 Python 的 ``queue.Queue`` 投回 GUI 线程（worker 绝不碰 Qt 对象）。
配置每次刷新都现读（``voice_chat_asr_url / _service_dir / _model_dir / _device``），
用户在设置页改完目录后点「重新检测」即可看到新状态。
"""

from __future__ import annotations

import logging
import os
import queue
import re
import threading
from pathlib import Path

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .settings_widgets import lock_label_height

logger = logging.getLogger("dsh-pet-standalone")

#: 与主进程状态文件同名（``pet/startup_orchestrator.py`` 的 ``_asr_manager_for`` 同口径）。
STATUS_FILE_NAME = "voice-asr-service.json"
QWEN3_STATUS_FILE_NAME = "voice-qwen3-asr-service.json"
#: 本地识别服务默认地址（与 ``voice_factory.DEFAULT_LOCAL_ASR_URL`` 同值）。
DEFAULT_ASR_URL = "http://127.0.0.1:8001"
QWEN3_DEFAULT_ASR_URL = "http://127.0.0.1:8002"
#: 刷新间隔（只在可见期间跑）。
REFRESH_INTERVAL_MS = 2000
#: 探测在飞时的结果轮询间隔（仅可见且线程存活时跑，结果回来即停）。
POLL_INTERVAL_MS = 100

ASR_BACKEND_KEY = "voice_chat_asr_backend"
ASR_URL_KEY = "voice_chat_asr_url"
ASR_SERVICE_DIR_KEY = "voice_chat_asr_service_dir"
ASR_MODEL_DIR_KEY = "voice_chat_asr_model_dir"
ASR_DEVICE_KEY = "voice_chat_asr_device"
ASR_LANGUAGE_KEY = "voice_chat_asr_language"

QWEN3_BACKEND = "qwen3"
WHISPER_BACKEND = "whisper"

STATUS_PREFIX = "本地识别服务："
STATE_RUNNING = "运行中"
STATE_STARTING = "启动中…"
STATE_STOPPED = "未启动（已安装）"

#: 本地识别安装指引（仓库根目录）与模型下载页。
GUIDE_FILE_NAME = "LOCAL-ASR-安装指引.md"
MODEL_DOWNLOAD_URL = "https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo"
QWEN3_MODEL_DOWNLOAD_URL = "https://huggingface.co/Qwen/Qwen3-ASR-0.6B"
MODEL_DOWNLOAD_URLS = {
    WHISPER_BACKEND: MODEL_DOWNLOAD_URL,
    QWEN3_BACKEND: QWEN3_MODEL_DOWNLOAD_URL,
}
MODEL_LABELS = {
    WHISPER_BACKEND: "faster-whisper large-v3-turbo",
    QWEN3_BACKEND: "Qwen3-ASR-0.6B",
}


def normalize_backend(value) -> str:
    return QWEN3_BACKEND if str(value or "").strip().lower() == QWEN3_BACKEND else WHISPER_BACKEND


def model_download_url(backend) -> str:
    return MODEL_DOWNLOAD_URLS.get(normalize_backend(backend), MODEL_DOWNLOAD_URL)


def model_label(backend) -> str:
    return MODEL_LABELS.get(normalize_backend(backend), MODEL_LABELS[WHISPER_BACKEND])

_CONFIG_KEY_RE = re.compile(r"voice_chat_[a-z0-9_]+")


def friendly_reason(reason) -> str:
    """把底层原因收敛成用户看得懂的一句话（不露配置键/堆栈）。"""
    text = str(reason or "").strip()
    if not text:
        return ""
    if "Traceback" in text or "Exception" in text:
        return "程序出错，请查看服务日志"
    text = _CONFIG_KEY_RE.sub("对应设置项", text)
    text = " ".join(text.split())
    return text[:120]


def _reason_of(status: dict, *fallbacks: str) -> str:
    for key in ("reason", "dependency", "model_path", "detail", "message"):
        text = friendly_reason(status.get(key))
        if text:
            return text
    for fallback in fallbacks:
        if fallback:
            return fallback
    return "未知原因"


def format_status(status) -> tuple[str, str]:
    """状态 → ``(主文案, 提示)``（纯函数）。

    每种 ``state`` 都给一句明确的中文状态；失败类把原因放进括号里，并给一条出路。
    """
    data = status if isinstance(status, dict) else {}
    state = str(data.get("state") or "").strip().lower()
    if state == "running":
        owned = bool(data.get("owned"))
        if owned:
            return (STATUS_PREFIX + STATE_RUNNING,
                    "服务由桌宠启动：关闭语音对话或退出桌宠时，它跟着一起停。")
        return (STATUS_PREFIX + STATE_RUNNING,
                "这个服务是你自己启动的，桌宠只使用它，不会替你关掉。")
    if state == "starting":
        return (STATUS_PREFIX + STATE_STARTING,
                "桌宠刚在后台启动本地识别服务，模型加载完就能转写，不需要操作。")
    if state == "stopped":
        return (STATUS_PREFIX + STATE_STOPPED,
                "打开语音对话时桌宠会自动启动它；也可以点「重新检测」看看最新状态。")
    if state == "not_installed":
        reason = _reason_of(data, "未找到本地识别组件")
        return (STATUS_PREFIX + f"未安装（{reason}）",
                "点「打开安装指引」按步骤装好本地识别组件，再点「重新检测」。")
    if state == "model_missing":
        reason = _reason_of(data, "未找到模型文件")
        backend = normalize_backend(data.get("backend"))
        return (STATUS_PREFIX + f"模型未下载（{reason}）",
                f"点「下载模型」下载 {model_label(backend)}，放好后重新检测。")
    if state == "failed":
        reason = _reason_of(data, "未知原因")
        return (STATUS_PREFIX + f"启动失败（{reason}）",
                "看服务目录里的启动日志，改好后点「重新检测」。")
    if state == "probe_failed":
        reason = _reason_of(data, "无法连接本地识别服务")
        return (STATUS_PREFIX + f"检测失败（{reason}）",
                "点「重新检测」重试；仍失败请查看服务日志。")
    reason = _reason_of(data, "未返回有效状态")
    return (STATUS_PREFIX + f"检测失败（{reason}）",
            "点「重新检测」重试。")


def install_guide_path() -> Path:
    """本地识别安装指引文档路径（仓库根目录，随源码运行）。"""
    return Path(__file__).resolve().parents[1] / GUIDE_FILE_NAME


def open_install_guide(parent=None) -> bool:
    """用系统默认程序打开安装指引（Windows ``os.startfile``，其余走桌面服务）。"""
    path = install_guide_path()
    if not path.exists():
        logger.warning("无法打开本地识别安装指引：%s", path)
        return False
    startfile = getattr(os, "startfile", None)
    if startfile is not None:
        try:
            startfile(str(path))
            return True
        except OSError as exc:
            logger.warning("打开本地识别安装指引失败：%s", exc)
    try:
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))))
    except Exception:  # noqa: BLE001 - 打开失败由调用方提示
        return False


def open_model_download(parent=None, backend="whisper") -> bool:
    """在系统浏览器打开本地识别模型下载页（按后端区分 whisper / qwen3）。"""
    try:
        return bool(QDesktopServices.openUrl(QUrl(model_download_url(backend))))
    except Exception:  # noqa: BLE001 - 打开失败由调用方提示
        return False


def create_manager(kwargs: dict):
    """惰性构造 ``LocalAsrServiceManager``（模块缺失/参数不兼容由 worker 兜底成检测失败）。"""
    from realtime_voice_chat.asr_service import LocalAsrServiceManager

    params = dict(kwargs)
    params.setdefault("model", "")
    params.setdefault("log", lambda *_args: None)
    try:
        return LocalAsrServiceManager(**params)
    except TypeError:
        params.pop("status_path", None)
        return LocalAsrServiceManager(**params)


class LocalAsrStatusBanner(QWidget):
    """本地识别服务只读状态条 + 三个操作按钮（重新检测 / 打开安装指引 / 下载模型）。"""

    def __init__(self, config, *, parent=None, manager_factory=None):
        super().__init__(parent)
        self.setObjectName("localAsrServiceStatus")
        self._config = config
        self._manager_factory = manager_factory
        self._last_status: dict | None = None
        self._generation = 0
        self._probe_thread: threading.Thread | None = None
        self._probe_queue: queue.Queue = queue.Queue()

        self.status_label = QLabel(self)
        self.status_label.setObjectName("localAsrServiceStatusText")
        self.status_label.setWordWrap(True)
        self.status_label.setAccessibleName("本地识别服务状态")
        self.hint_label = QLabel(self)
        self.hint_label.setObjectName("settingHint")
        self.hint_label.setWordWrap(True)
        lock_label_height(self.status_label, lines=2)
        lock_label_height(self.hint_label, lines=2)

        self.recheck_btn = QPushButton("重新检测", self)
        self.recheck_btn.setObjectName("localAsrRecheck")
        self.recheck_btn.clicked.connect(lambda *_args: self.refresh())
        self.guide_btn = QPushButton("打开安装指引", self)
        self.guide_btn.setObjectName("localAsrInstallGuide")
        self.guide_btn.clicked.connect(self._on_open_guide)
        self.download_model_btn = QPushButton("下载模型", self)
        self.download_model_btn.setObjectName("localAsrDownloadModel")
        self.download_model_btn.clicked.connect(self._on_download_model)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(8)
        buttons.addWidget(self.recheck_btn)
        buttons.addWidget(self.guide_btn)
        buttons.addWidget(self.download_model_btn)
        buttons.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self.status_label)
        layout.addWidget(self.hint_label)
        layout.addLayout(buttons)

        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(REFRESH_INTERVAL_MS)
        self.refresh_timer.timeout.connect(self.refresh)
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(POLL_INTERVAL_MS)
        self.poll_timer.timeout.connect(self._poll_result)
        self._render()

    # ------------------------------------------------------------ 只读配置（现读）
    def _config_value(self, key: str, default: str = "") -> str:
        config = self._config
        if config is None:
            return str(default or "")
        try:
            raw = config.get(key, default)
        except Exception:  # noqa: BLE001 - 配置读取异常按默认值
            raw = default
        return str(raw or "").strip()

    def _backend(self) -> str:
        return normalize_backend(self._config_value(ASR_BACKEND_KEY, WHISPER_BACKEND))

    def _manager_kwargs(self) -> dict:
        base_dir = str(getattr(self._config, "dir", "") or "")
        backend = self._backend()
        if backend == QWEN3_BACKEND:
            default_url = QWEN3_DEFAULT_ASR_URL
            status_name = QWEN3_STATUS_FILE_NAME
        else:
            default_url = DEFAULT_ASR_URL
            status_name = STATUS_FILE_NAME
        return {
            "service_dir": self._config_value(ASR_SERVICE_DIR_KEY),
            "url": self._config_value(ASR_URL_KEY) or default_url,
            "status_path": str(Path(base_dir) / status_name) if base_dir else "",
            "model_dir": self._config_value(ASR_MODEL_DIR_KEY),
            "model": "",
            "device": self._config_value(ASR_DEVICE_KEY, "auto") or "auto",
            "config_dir": base_dir,
            "language": self._config_value(ASR_LANGUAGE_KEY, "zh") or "zh",
            "backend": backend,
            "log": lambda *_args: None,
        }

    # ------------------------------------------------------------ 刷新与探测
    def refresh(self) -> None:
        """GUI 线程：取 worker 投递的状态 → 渲染 → 起新探测。"""
        self._drain_queue()
        self._render()
        self._start_probe()

    def _drain_queue(self) -> bool:
        changed = False
        while True:
            try:
                generation, status = self._probe_queue.get_nowait()
            except queue.Empty:
                break
            if generation == self._generation:
                self._last_status = dict(status or {})
                changed = True
        return changed

    def _poll_result(self) -> None:
        if self._drain_queue():
            self._render()
        thread = self._probe_thread
        if thread is None or not thread.is_alive():
            if self._probe_queue.empty():
                self.poll_timer.stop()

    def _render(self) -> None:
        if self._last_status is None:
            text = STATUS_PREFIX + "检测中…"
            hint = "正在检查本机识别服务状态。"
        else:
            text, hint = format_status(self._last_status)
        self.status_label.setText(text)
        self.hint_label.setText(hint)
        self.status_label.setToolTip(text)
        self.hint_label.setToolTip(hint)
        kwargs = self._manager_kwargs()
        self.setToolTip(
            f"服务地址：{kwargs.get('url') or DEFAULT_ASR_URL}\n"
            f"状态文件：{kwargs.get('status_path') or '（未指定配置目录）'}"
        )

    def _start_probe(self) -> None:
        thread = self._probe_thread
        if thread is not None and thread.is_alive():
            return  # 上一轮还没回来：沿用旧状态，不排队
        self._generation += 1
        generation = self._generation
        kwargs = self._manager_kwargs()
        result_queue = self._probe_queue
        factory = self._manager_factory or create_manager

        def worker() -> None:
            # 只投队列（纯 Python），绝不碰 Qt 对象
            try:
                status = factory(kwargs).status()
                if not isinstance(status, dict):
                    status = {"state": "probe_failed", "reason": "状态返回格式异常"}
            except Exception as exc:  # noqa: BLE001 - 探测失败降级为检测失败
                status = {"state": "probe_failed", "reason": str(exc) or type(exc).__name__}
            result_queue.put((generation, status))

        self._probe_thread = threading.Thread(
            target=worker, name="voice-asr-status-probe", daemon=True)
        self._probe_thread.start()
        if (self.refresh_timer.isActive() or self.isVisible()) and not self.poll_timer.isActive():
            self.poll_timer.start()

    def _stop(self) -> None:
        self.refresh_timer.stop()
        self.poll_timer.stop()
        self._generation += 1

    # ------------------------------------------------------------ 按钮动作
    def _on_open_guide(self) -> None:
        if not open_install_guide(self):
            self.hint_label.setText(
                f"没找到安装指引：{GUIDE_FILE_NAME}（请确认文件在程序目录里）")

    def _on_download_model(self) -> None:
        backend = self._backend()
        if not open_model_download(self, backend):
            self.hint_label.setText(
                f"没能打开下载页，请手动访问：{model_download_url(backend)}")

    # ------------------------------------------------------------ 可见性
    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self.refresh_timer.start()
        self.refresh()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().hideEvent(event)
        self._stop()
