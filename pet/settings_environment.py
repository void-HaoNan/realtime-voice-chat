# -*- coding: utf-8 -*-
"""「更新」页里的本机环境检查面板（2026-12-19，Q7 C）。

**口径**：只读体检、不写配置、不联网、不阻塞 GUI：
- 显卡：优先显示 ``voice_chat_hw_*`` 缓存；点「重新检测」在 daemon 线程里调
  ``realtime_voice_chat.hwprobe.probe_gpu()``，结果只投纯 Python 队列，GUI 定时器取回；
  面板**不写回**配置缓存（更新页是只读状态页，写盘归首次启用语音对话的探测流程）。
- 本地识别 / 合成服务：复用既有的 ``LocalAsrStatusBanner`` / ``ServiceStatusBanner``
  （它们本身只在可见时异步探测本机端口/状态文件，不联网）。
- 磁盘：用 stdlib ``shutil.disk_usage`` 读配置目录所在卷的可用空间；目录尚未创建时
  向上找最近存在的父目录，读不到就显示可读的失败文案，绝不抛异常。
"""

from __future__ import annotations

import queue
import shutil
import threading
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from realtime_voice_chat.hwprobe import probe_gpu, recommend_local

from .asr_status_banner import LocalAsrStatusBanner
from .voice_component_ui import VoiceComponentSummary
from .settings_voice_chat_domain import ServiceStatusBanner
from .settings_widgets import lock_label_height

GPU_POLL_INTERVAL_MS = 100

GPU_KEY_NAME = "voice_chat_hw_gpu_name"
GPU_KEY_VRAM = "voice_chat_hw_vram_mb"


def _config_get(config, key, default=None):
    if config is None:
        return default
    try:
        return config.get(key, default)
    except Exception:  # noqa: BLE001 - 只读体检，配置读取失败按缺失处理
        return default


def _config_int(config, key, default: int) -> int:
    try:
        return int(_config_get(config, key, default))
    except (TypeError, ValueError, OverflowError):
        return default


def format_gpu_cache(config) -> str:
    """把缓存的显卡信息翻译成一句可读状态（纯函数）。"""
    name = str(_config_get(config, GPU_KEY_NAME, "") or "").strip()
    vram_mb = _config_int(config, GPU_KEY_VRAM, -1)
    if vram_mb < 0 and not name:
        return "显卡：尚未检测（启用语音对话后自动探测，或点「重新检测」）"
    if not name:
        return "显卡：未检测到可用显卡（本地语音合成建议使用云端）"
    vram_text = f"，显存 {vram_mb} MB" if vram_mb > 0 else ""
    if recommend_local(name, vram_mb):
        return f"显卡：{name}{vram_text}（推荐本地语音合成）"
    return f"显卡：{name}{vram_text}（本地合成可能较慢，建议使用云端）"


def format_gpu_result(result) -> str:
    """把一次现场探测结果翻译成可读状态（纯函数，失败也给明确说法）。"""
    if result is None:
        return "显卡：检测失败（未取得有效结果，可稍后重试；不影响文字聊天）"
    if not isinstance(result, dict):
        return "显卡：检测失败（探测结果格式异常，可稍后重试）"
    if result.get("ok") is False:
        reason = str(result.get("error") or result.get("reason") or "").strip()
        suffix = f"：{reason}" if reason else ""
        return f"显卡：检测失败{suffix}（不影响文字聊天，可稍后重试）"
    name = str(result.get("gpu_name") or "").strip()
    try:
        vram_mb = int(result.get("vram_mb") or 0)
    except (TypeError, ValueError, OverflowError):
        vram_mb = 0
    if not name:
        return "显卡：未检测到可用显卡（本地语音合成建议使用云端）"
    vram_text = f"，显存 {vram_mb} MB" if vram_mb > 0 else ""
    recommended = bool(result.get("local_recommended")) or recommend_local(name, vram_mb)
    if recommended:
        return f"显卡：{name}{vram_text}（推荐本地语音合成）"
    return f"显卡：{name}{vram_text}（本地合成可能较慢，建议使用云端）"


def _existing_dir(path) -> Path | None:
    try:
        candidate = Path(path)
    except TypeError:
        return None
    for item in (candidate, *candidate.parents):
        try:
            if item.exists():
                return item
        except OSError:
            return None
    return None


def format_disk_free(config_dir) -> tuple[str, str]:
    """返回 ``(可读文案, 配置目录)``；读不到时给可读的失败文案。"""
    raw_dir = str(config_dir or "").strip()
    if not raw_dir:
        return "磁盘可用空间：无法读取（未配置数据目录）", ""
    target = _existing_dir(raw_dir)
    if target is None:
        return f"磁盘可用空间：无法读取（目录不存在：{raw_dir}）", raw_dir
    try:
        usage = shutil.disk_usage(str(target))
    except OSError:
        return f"磁盘可用空间：无法读取（{raw_dir}）", raw_dir
    free_gb = usage.free / (1024 ** 3)
    return f"磁盘可用空间：{free_gb:.1f} GB（数据目录所在磁盘）", raw_dir


class EnvironmentCheckPanel(QFrame):
    """本机环境体检面板：显卡 / 本地识别 / 本地合成 / 磁盘 + 重新检测。"""

    def __init__(self, config, parent=None, *, gpu_probe=None):
        super().__init__(parent)
        self.setObjectName("environmentCheckPanel")
        self.config = config
        self._gpu_probe = gpu_probe or probe_gpu
        self._gpu_generation = 0
        self._gpu_thread: threading.Thread | None = None
        self._gpu_queue: queue.Queue = queue.Queue()

        self.title_label = QLabel("本机环境检查", self)
        self.title_label.setObjectName("environmentCheckTitle")
        self.intro_label = QLabel(
            "只做本机只读检查：显卡、本地语音识别与合成服务、磁盘空间；不联网、不写设置。",
            self,
        )
        self.intro_label.setObjectName("settingHint")
        self.intro_label.setWordWrap(True)

        self.gpu_label = QLabel(self)
        self.gpu_label.setObjectName("environmentGpuStatus")
        self.gpu_label.setWordWrap(True)
        self.gpu_label.setAccessibleName("显卡检查结果")
        self.disk_label = QLabel(self)
        self.disk_label.setObjectName("environmentDiskStatus")
        self.disk_label.setWordWrap(True)
        self.disk_label.setAccessibleName("磁盘空间检查结果")
        lock_label_height(self.gpu_label, lines=2)
        lock_label_height(self.disk_label, lines=2)

        self.asr_banner = LocalAsrStatusBanner(config, parent=self)
        self.tts_banner = ServiceStatusBanner(config, parent=self)
        self.components_summary = VoiceComponentSummary(config, parent=self)

        self.recheck_button = QPushButton("重新检测", self)
        self.recheck_button.setObjectName("environmentRecheck")
        self.recheck_button.setToolTip("重新检查显卡、本地识别/合成服务与磁盘空间")
        self.recheck_button.clicked.connect(self.recheck)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)
        layout.addWidget(self.title_label)
        layout.addWidget(self.intro_label)
        layout.addWidget(self.gpu_label)
        layout.addWidget(self.asr_banner)
        layout.addWidget(self.tts_banner)
        layout.addWidget(self.components_summary)
        layout.addWidget(self.disk_label)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.recheck_button)
        row.addStretch(1)
        layout.addLayout(row)

        self.gpu_poll_timer = QTimer(self)
        self.gpu_poll_timer.setInterval(GPU_POLL_INTERVAL_MS)
        self.gpu_poll_timer.timeout.connect(self._poll_gpu_result)

        self.refresh_cached()

    # ------------------------------------------------------------ 只读刷新
    def refresh_cached(self) -> None:
        gpu_text = format_gpu_cache(self.config)
        self.gpu_label.setText(gpu_text)
        self.gpu_label.setToolTip(gpu_text)
        try:
            self.components_summary.refresh()
        except Exception:  # noqa: BLE001 - 汇总失败不拖垮体检面板
            pass
        text, config_dir = format_disk_free(getattr(self.config, "dir", ""))
        self.disk_label.setText(text)
        self.disk_label.setToolTip(f"{text}\n数据目录：{config_dir}" if config_dir else text)

    def recheck(self, *_args) -> None:
        """重新检测：缓存/磁盘立即刷新，服务状态条异步刷新，显卡在后台线程探测。"""
        self.refresh_cached()
        for banner in (self.asr_banner, self.tts_banner):
            refresh = getattr(banner, "refresh", None)
            if callable(refresh):
                try:
                    refresh()
                except Exception:  # noqa: BLE001 - 单个状态条失败不拖垮面板
                    pass
        self._start_gpu_probe()

    # ------------------------------------------------------------ 显卡异步探测
    def _start_gpu_probe(self) -> None:
        thread = self._gpu_thread
        if thread is not None and thread.is_alive():
            return
        self._gpu_generation += 1
        generation = self._gpu_generation
        probe = self._gpu_probe
        result_queue = self._gpu_queue
        self.gpu_label.setText("显卡：正在检测…")

        def worker() -> None:
            try:
                result = probe()
            except Exception as exc:  # noqa: BLE001 - 探测失败降级为可读文案
                result = {"ok": False, "error": str(exc) or type(exc).__name__}
            result_queue.put((generation, result))

        self._gpu_thread = threading.Thread(
            target=worker, name="pet-environment-gpu-probe", daemon=True)
        self._gpu_thread.start()
        if not self.gpu_poll_timer.isActive():
            self.gpu_poll_timer.start()

    def _poll_gpu_result(self) -> None:
        while True:
            try:
                generation, result = self._gpu_queue.get_nowait()
            except queue.Empty:
                break
            if generation == self._gpu_generation:
                text = format_gpu_result(result)
                self.gpu_label.setText(text)
                self.gpu_label.setToolTip(text)
        thread = self._gpu_thread
        if thread is None or not thread.is_alive():
            if self._gpu_queue.empty():
                self.gpu_poll_timer.stop()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().hideEvent(event)
        self.gpu_poll_timer.stop()
        self._gpu_generation += 1
