# -*- coding: utf-8 -*-
"""「模型与 API」域的本地语音组件状态卡（Qt）。

判断口径单一来源：``pet.voice_components.component_ready`` 与 ``install_component``
（与首次向导同款组件体系）：只按组件真实落盘/配置判断是否已安装。

下载安装：点击「下载并安装」先弹 ``ComponentConsentDialog``（许可 + 占用 + 安装位置，必须
勾选确认），确认后由 ``VoiceComponentJob`` 在后台线程执行，GUI 用 100ms QTimer 取事件，
worker 线程不碰 Qt。安装完成发 ``installed(dict)``（配置更新），由宿主回填到相应控件/配置。
"""
from __future__ import annotations

import shiboken6
from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import voice_components as vc
from .voice_component_consent import ComponentConsentDialog, format_mb

POLL_INTERVAL_MS = 100

STATE_READY = "ok"
STATE_MISSING = "missing"
STATE_BUSY = "busy"


class VoiceComponentStatus(QFrame):
    """单个本地语音组件的状态与安装入口。"""

    installed = Signal(dict)

    def __init__(self, config, kind: str = "asr", *, component_id: str = "",
                 parent=None, job_factory=None):
        super().__init__(parent)
        self.setObjectName("voiceComponentStatus")
        self.config = config
        self.kind = str(kind or "asr").lower()
        self._job_factory = job_factory
        self._component = None
        self._job = None
        self._busy = False

        self.title_label = QLabel(self)
        self.title_label.setObjectName("voiceComponentTitle")
        self.title_label.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

        self.status_label = QLabel(self)
        self.status_label.setObjectName("voiceComponentState")
        self.status_label.setProperty("state", STATE_MISSING)
        self.status_label.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.status_label.setAccessibleName("本地组件安装状态")

        self.install_button = QPushButton("下载并安装", self)
        self.install_button.setObjectName("voiceComponentInstall")
        self.install_button.clicked.connect(self._on_install_clicked)
        self.cancel_button = QPushButton("取消", self)
        self.cancel_button.setObjectName("voiceComponentCancel")
        self.cancel_button.clicked.connect(self._on_cancel_clicked)
        self.cancel_button.setVisible(False)

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setObjectName("voiceComponentProgress")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)

        self.detail_label = QLabel("", self)
        self.detail_label.setObjectName("voiceComponentDetail")
        self.detail_label.setWordWrap(True)
        self.detail_label.setVisible(False)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        header.addWidget(self.title_label)
        header.addWidget(self.status_label)
        header.addStretch(1)
        header.addWidget(self.install_button)
        header.addWidget(self.cancel_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(6)
        layout.addLayout(header)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.detail_label)

        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(POLL_INTERVAL_MS)
        self.poll_timer.timeout.connect(self._poll_job)

        self.set_component_id(component_id)

    # ------------------------------------------------------------------ 状态
    def set_component_id(self, component_id: str) -> None:
        cid = str(component_id or "").strip()
        try:
            component = vc.component_by_id(cid, self.config)
        except Exception:  # noqa: BLE001 - 未知组件按未配置降级
            component = None
        if self._busy and self._job is not None:
            self._job.cancel()
        self._finish_job()
        self._component = component
        self.detail_label.setVisible(False)
        self.progress_bar.setVisible(False)
        self.refresh()

    @property
    def component_id(self) -> str:
        return str(getattr(self._component, "id", "") or "")

    def _is_ready(self) -> bool:
        component = self._component
        if component is None:
            return False
        try:
            return bool(vc.component_ready(component, self.config))
        except Exception:  # noqa: BLE001 - 检测失败按未安装显示
            return False

    def is_installed(self) -> bool:
        return self._is_ready()

    def _set_state(self, state: str) -> None:
        if self.status_label.property("state") == state:
            return
        self.status_label.setProperty("state", state)
        style = self.status_label.style()
        if style is not None:
            style.unpolish(self.status_label)
            style.polish(self.status_label)
        self.status_label.update()

    def refresh(self) -> None:
        if self._busy:
            return
        component = self._component
        if component is None:
            self.title_label.setText("本地语音组件")
            self.status_label.setText("未配置")
            self._set_state(STATE_MISSING)
            self.install_button.setVisible(False)
            self.setToolTip("")
            return
        self.title_label.setText(vc.component_short_title(component.id))
        if self._is_ready():
            self.status_label.setText("已安装")
            self._set_state(STATE_READY)
            self.install_button.setVisible(False)
            self.setToolTip("已就绪；可直接使用")
            return
        size_text = format_mb(component.archive.size / (1024 * 1024))
        self.status_label.setText(f"未安装 · 约 {size_text}")
        self._set_state(STATE_MISSING)
        self.install_button.setVisible(True)
        self.install_button.setEnabled(True)
        self.install_button.setText("下载并安装")
        self.install_button.setToolTip("下载前会确认许可与占用空间")
        self.setToolTip("尚未安装到本机")

    # ------------------------------------------------------------------ 安装
    def _install_root(self) -> str:
        try:
            return str(vc.component_install_dir(self._component, self.config))
        except Exception:  # noqa: BLE001
            return ""

    def _confirm_install(self, component) -> bool:
        try:
            disk_free = vc.disk_free_mb(self.config)
        except Exception:  # noqa: BLE001
            disk_free = None
        dialog = ComponentConsentDialog(
            component,
            install_root=self._install_root(),
            disk_free_mb=disk_free,
            parent=self,
        )
        try:
            return dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            dialog.deleteLater()

    def _on_install_clicked(self) -> None:
        component = self._component
        if component is None or self._busy:
            return
        if self._is_ready():
            self.refresh()
            return
        if not self._confirm_install(component):
            return
        self._start_job(component)

    def _start_job(self, component) -> None:
        self._busy = True
        self.install_button.setEnabled(False)
        self.install_button.setVisible(False)
        self.cancel_button.setVisible(True)
        self.cancel_button.setEnabled(True)
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.detail_label.setVisible(True)
        self.detail_label.setText("正在准备下载…")
        self.status_label.setText("正在下载…")
        self._set_state(STATE_BUSY)
        try:
            if self._job_factory is not None:
                job = self._job_factory(component, self.config)
            else:
                job = vc.VoiceComponentJob(component, self.config, consent=True)
        except Exception as exc:  # noqa: BLE001 - 启动失败给出可读提示并恢复
            self._finish_job()
            self.detail_label.setVisible(True)
            self.detail_label.setText(f"无法开始下载：{exc}")
            self.refresh()
            return
        self._job = job
        job.start()
        self.poll_timer.start()

    def _finish_job(self) -> None:
        self._job = None
        self._busy = False
        self.poll_timer.stop()
        self.cancel_button.setVisible(False)
        self.progress_bar.setVisible(False)
        self.install_button.setEnabled(True)

    def _on_cancel_clicked(self) -> None:
        job = self._job
        if job is None or not self._busy:
            return
        job.cancel()
        self.cancel_button.setEnabled(False)
        self.detail_label.setText("正在取消…（已下载部分会保留）")

    def _poll_job(self) -> None:
        job = self._job
        if job is None:
            self.poll_timer.stop()
            return
        for event in job.poll():
            kind = event[0] if event else ""
            payload = event[1] if len(event) > 1 else {}
            if kind == "progress":
                data = payload if isinstance(payload, dict) else {}
                fraction = data.get("fraction")
                if isinstance(fraction, (int, float)):
                    self.progress_bar.setValue(
                        max(0, min(100, int(round(float(fraction) * 100)))))
                message = str(data.get("message") or "").strip()
                if message:
                    self.detail_label.setText(message)
            elif kind == "done":
                updates = {}
                if isinstance(payload, dict):
                    raw_updates = payload.get("config_updates")
                    if isinstance(raw_updates, dict):
                        updates = dict(raw_updates)
                self._finish_job()
                self.refresh()
                if self._is_ready():
                    self.status_label.setText("已安装")
                    self._set_state(STATE_READY)
                    self.install_button.setVisible(False)
                    self.detail_label.setText("已安装；保存设置后生效。")
                    self.detail_label.setVisible(True)
                    self.installed.emit(updates)
                else:
                    self.detail_label.setText("安装完成，但未检测到组件文件，请重新检测。")
                    self.detail_label.setVisible(True)
                return
            elif kind == "cancelled":
                message = str((payload or {}).get("message") or "已取消下载")
                self._finish_job()
                self.refresh()
                self.detail_label.setText(message)
                self.detail_label.setVisible(True)
                return
            elif kind == "error":
                message = str((payload or {}).get("message") or "安装失败")
                self._finish_job()
                self.refresh()
                self.detail_label.setText(f"安装失败：{message}")
                self.detail_label.setVisible(True)
                return

    # ------------------------------------------------------------------ 生命周期
    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        if not self._busy:
            self.refresh()

    def cleanup(self) -> None:
        """停止轮询并取消进行中的安装（幂等：重复调用不会报错）。"""
        try:
            timer = getattr(self, "poll_timer", None)
            if timer is not None and shiboken6.isValid(timer):
                timer.stop()
        except Exception:  # noqa: BLE001
            pass
        job = getattr(self, "_job", None)
        if job is not None:
            try:
                job.cancel()
            except Exception:  # noqa: BLE001
                pass
        if not shiboken6.isValid(self):
            self._job = None
            self._busy = False
            return
        self._finish_job()


def format_component_summary(statuses) -> tuple[str, str]:
    """组件汇总行的文案：已安装 / 未安装 / 检查异常三类（纯函数）。"""
    installed: list[str] = []
    missing: list[str] = []
    errors: list[str] = []
    for item in statuses or ():
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or item.get("pack_id") or "本地语音组件")
        state = str(item.get("state") or "not_installed")
        if state == "installed":
            version = str(item.get("version") or "").strip()
            installed.append(f"{title} v{version}" if version else title)
        elif state == "error":
            reason = str(item.get("reason") or "未知原因")
            errors.append(f"{title}（{reason}）")
        else:
            missing.append(title)
    parts: list[str] = []
    if installed:
        parts.append("已安装：" + "、".join(installed))
    if missing:
        parts.append("未安装：" + "、".join(missing))
    if errors:
        parts.append("检查异常：" + "、".join(errors))
    if not parts:
        return ("本地语音组件：尚未检查", "可在「模型与 API」查看并安装本地语音组件。")
    hint = ("可在「模型与 API → 语音识别 / 语音合成」查看或安装；"
            "服务是否正在运行见上方状态条。")
    return ("本地语音组件：" + "；".join(parts), hint)


class VoiceComponentSummary(QWidget):
    """环境体检面板的只读汇总：各本地语音组件安装状态（按 component_ready）。"""

    def __init__(self, config, *, parent=None):
        super().__init__(parent)
        self.setObjectName("voiceComponentSummary")
        self._config = config
        self.status_label = QLabel(self)
        self.status_label.setObjectName("voiceComponentSummaryStatus")
        self.status_label.setWordWrap(True)
        self.hint_label = QLabel(self)
        self.hint_label.setObjectName("settingHint")
        self.hint_label.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(self.status_label)
        layout.addWidget(self.hint_label)
        self.refresh()

    def refresh(self) -> None:
        try:
            statuses = []
            for factory in (vc.whisper_component, vc.qwen3_component,
                            vc.gpt_sovits_component):
                component = factory(self._config)
                ready = bool(vc.component_ready(component, self._config))
                statuses.append({
                    "pack_id": component.id,
                    "title": vc.component_short_title(component.id),
                    "state": "installed" if ready else "not_installed",
                    "version": "",
                })
            text, hint = format_component_summary(statuses)
        except Exception as exc:  # noqa: BLE001 - 只读汇总失败降级为可读文案
            text = f"本地语音组件：检查失败（{exc}）"
            hint = "可在「模型与 API」重新查看语音组件状态。"
        self.status_label.setText(text)
        self.hint_label.setText(hint)
        self.status_label.setToolTip(text)
        self.hint_label.setToolTip(hint)
