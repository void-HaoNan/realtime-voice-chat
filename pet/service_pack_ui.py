# -*- coding: utf-8 -*-
"""语音服务包设置卡片（Qt）：安装状态、用户确认下载、进度、取消、卸载、离线导入。

与 ``realtime_voice_chat/service_pack.py`` 的分工：
- 管理器（纯 stdlib）负责下载/校验/解压/原子安装/回滚/卸载；
- 本模块只做展示与交互：任何下载前都必须经过 ``PackConsentDialog``（许可 + 占用 +
  预检结果，勾选确认后才启用「确认下载并安装」按钮）；
- 后台安装由 ``service_pack_host.PackInstallJob`` 在 daemon 线程执行，进度/结果经
  纯 Python 队列回传，GUI 用 QTimer（100ms）取事件并渲染；worker 线程绝不碰 Qt 对象。

文案/状态映射是纯函数（``install_state_text`` / ``format_packs_summary``），便于单测。
"""
from __future__ import annotations

import time

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import service_pack_host as host
from .settings_widgets import lock_label_height
from realtime_voice_chat.service_pack import PackError

POLL_INTERVAL_MS = 100
PROGRESS_THROTTLE_S = 0.25

STATE_LABELS = {
    "downloading": "正在下载",
    "verifying": "正在校验",
    "installing": "正在安装",
    "updating": "正在更新",
}


def format_mb(value_mb) -> str:
    try:
        number = float(value_mb or 0)
    except (TypeError, ValueError, OverflowError):
        number = 0.0
    if number <= 0:
        return "大小待发布后确定"
    if number >= 1024:
        return f"{number / 1024:.1f} GB"
    return f"{number:.0f} MB"


def manifest_size_mb(manifest) -> float:
    """安装包大小（MB）；安装包未发布时按解压占用估算。"""
    try:
        if manifest.archive.size:
            return float(manifest.archive.size) / (1024 * 1024)
        return float(manifest.disk_mb or 0)
    except Exception:  # noqa: BLE001
        return 0.0


def install_state_text(status, manifest=None) -> tuple[str, str]:
    """服务包安装状态 → ``(主文案, 提示)``（纯函数，每种状态都给出下一步）。"""
    data = status if isinstance(status, dict) else {}
    state = str(data.get("state") or "not_installed").lower()
    reason = str(data.get("reason") or "").strip()
    title = str(getattr(manifest, "title", "") or data.get("title") or "本地语音包")
    if state in STATE_LABELS:
        message = str(data.get("message") or "").strip()
        progress = data.get("progress")
        if isinstance(progress, (int, float)):
            pct = max(0, min(100, int(round(progress * 100))))
            return (f"{title}：{STATE_LABELS[state]} {pct}%",
                    message or "请保持网络畅通；可点击「取消下载」，已下载部分会保留以便续传。")
        return (f"{title}：{STATE_LABELS[state]}…",
                message or "安装完成后会自动刷新状态。")
    if state == "installed":
        version = str(data.get("version") or "")
        version_text = f" v{version}" if version else ""
        return (f"{title}：已安装{version_text}",
                "服务由桌宠按语音对话开关自动启停；需要重启语音对话或重启桌宠后生效。")
    if state == "update_available":
        installed = str(data.get("installed_version") or data.get("version") or "")
        target = str(data.get("manifest_version") or getattr(manifest, "version", "") or "")
        return (f"{title}：已安装 v{installed}，可更新到 v{target}",
                "更新前会保留旧版本目录用于失败回滚；点击「下载并安装」开始更新。")
    if state == "error":
        return (f"{title}：安装失败（{reason or '未知原因'}）",
                "可重试下载安装，或使用「离线导入」导入 .rvcpack.zip；旧版本若存在会自动保留。")
    if manifest is not None and not getattr(manifest.archive, "published", False):
        return (f"{title}：未安装",
                "安装包尚未发布，暂时无法一键下载；可先使用豆包云语音，发布后在此安装。")
    return (f"{title}：未安装",
            "点击「下载并安装」获取本地语音包（需勾选确认许可与占用空间），也可离线导入。")


def format_issue_lines(issues) -> list[str]:
    lines: list[str] = []
    for item in issues or ():
        if isinstance(item, dict):
            text = str(item.get("message") or "").strip()
        else:
            text = str(item or "").strip()
        if text:
            lines.append(f"• {text}")
    return lines


def consent_summary(manifest, *, install_root: str, disk_free_mb=None,
                    issues=None) -> str:
    """确认弹窗里的说明文本（纯函数）：大小 / 路径 / 许可 / 预检结果。"""
    size_mb = manifest_size_mb(manifest)
    lines = [
        f"将下载并安装：{manifest.title}（v{manifest.version}）",
        f"安装包大小：{format_mb(size_mb)}（解压后约 {format_mb(manifest.disk_mb)}，另需 1 GB 余量）",
        f"安装位置：{install_root}",
        f"许可协议：{manifest.license_name or '未声明'}",
    ]
    if disk_free_mb is not None:
        lines.append(f"当前磁盘可用：{format_mb(disk_free_mb)}")
    if manifest.python_min or manifest.python_max:
        lines.append(
            f"运行环境：Python {manifest.python_min or '不限'} – {manifest.python_max or '不限'}"
            f"（使用服务包自带运行时，不依赖系统 Python）")
    if manifest.gpu_vendor or manifest.gpu_min_total_mb:
        lines.append(
            f"显卡要求：{manifest.gpu_vendor or '任意'}，总显存 ≥ {manifest.gpu_min_total_mb} MB"
            + (f"，空闲显存 ≥ {manifest.gpu_min_free_mb} MB" if manifest.gpu_min_free_mb else ""))
    if manifest.description:
        lines.append("")
        lines.append(manifest.description)
    issue_lines = format_issue_lines(issues)
    if issue_lines:
        lines.append("")
        lines.append("当前环境检查未通过，无法安装：")
        lines.extend(issue_lines)
    return "\n".join(lines)


def format_packs_summary(statuses) -> tuple[str, str]:
    """环境体检/汇总行的文案：已安装、未安装、安装异常三类。"""
    installed: list[str] = []
    missing: list[str] = []
    errors: list[str] = []
    for item in statuses or ():
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or item.get("pack_id") or "语音包")
        state = str(item.get("state") or "not_installed")
        if state in ("installed", "update_available"):
            version = str(item.get("version") or "")
            installed.append(f"{title} v{version}" if version else title)
        elif state == "error":
            reason = str(item.get("reason") or "未知原因")
            errors.append(f"{title}（{reason}）")
        elif state in STATE_LABELS:
            continue
        else:
            missing.append(title)
    parts: list[str] = []
    if installed:
        parts.append("已安装：" + "、".join(installed))
    if missing:
        parts.append("未安装：" + "、".join(missing))
    if errors:
        parts.append("安装异常：" + "、".join(errors))
    if not parts:
        return ("语音服务包：尚未检查", "可在「模型与 API」安装本地语音包。")
    text = "语音服务包：" + "；".join(parts)
    hint = ("本地语音包在「模型与 API → 语音识别 / 语音合成」里下载、离线导入或卸载；"
            "服务是否正在运行见上方状态条。")
    return (text, hint)


class PackConsentDialog(QDialog):
    """下载/离线导入前的确认弹窗：许可 + 占用 + 环境预检，必须勾选确认。"""

    def __init__(self, manifest, *, install_root: str, disk_free_mb=None, issues=None,
                 offline: bool = False, parent=None, open_url=None):
        super().__init__(parent)
        self.manifest = manifest
        self._open_url = open_url or self._default_open_url
        self.setObjectName("servicePackConsentDialog")
        self.setWindowTitle("确认下载并安装语音包" if not offline else "确认离线导入语音包")
        self.setModal(True)
        self.setMinimumWidth(520)

        title = QLabel(
            f"确认{'离线导入' if offline else '下载并安装'}「{manifest.title}」", self)
        title.setObjectName("servicePackConsentTitle")
        title.setStyleSheet("font-size: 16px; font-weight: 600;")

        summary = consent_summary(
            manifest, install_root=install_root, disk_free_mb=disk_free_mb, issues=issues)
        self.summary_label = QLabel(summary, self)
        self.summary_label.setObjectName("servicePackConsentSummary")
        self.summary_label.setWordWrap(True)

        self.checkbox = QCheckBox(
            "我已阅读并同意上述许可协议，并确认占用空间与安装位置", self)
        self.checkbox.setObjectName("servicePackConsentCheckbox")
        blocked = bool(issues)
        if blocked:
            self.checkbox.setEnabled(False)
            self.checkbox.setToolTip("请先解决上方环境检查未通过的问题")

        self.license_button = QPushButton("查看许可协议", self)
        self.license_button.setObjectName("servicePackLicenseButton")
        self.license_button.setEnabled(bool(getattr(manifest, "license_url", "")))
        self.license_button.clicked.connect(self._open_license)

        self.cancel_button = QPushButton("取消", self)
        self.cancel_button.setObjectName("servicePackConsentCancel")
        self.cancel_button.clicked.connect(self.reject)
        self.confirm_button = QPushButton(
            "确认离线导入" if offline else "确认下载并安装", self)
        self.confirm_button.setObjectName("servicePackConsentConfirm")
        self.confirm_button.setEnabled(False)
        self.confirm_button.clicked.connect(self.accept)
        self.checkbox.toggled.connect(
            lambda checked: self.confirm_button.setEnabled(bool(checked) and not blocked))

        buttons = QHBoxLayout()
        buttons.addWidget(self.license_button)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.confirm_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)
        layout.addWidget(title)
        layout.addWidget(self.summary_label)
        layout.addWidget(self.checkbox)
        layout.addLayout(buttons)

    @staticmethod
    def _default_open_url(url: str) -> bool:
        try:
            return bool(QDesktopServices.openUrl(QUrl(str(url))))
        except Exception:  # noqa: BLE001
            return False

    def _open_license(self) -> None:
        url = str(getattr(self.manifest, "license_url", "") or "")
        if url:
            self._open_url(url)


class PackStatusSummary(QWidget):
    """环境体检面板里的只读汇总：各语音服务包安装状态（不写配置、不联网）。"""

    def __init__(self, config, *, parent=None, manager=None, index_path=None,
                 manifest_loader=None):
        super().__init__(parent)
        self.setObjectName("servicePackSummary")
        self._config = config
        self._manifest_loader = manifest_loader or host.load_index
        self._manager = manager
        self._index_path = index_path
        self.status_label = QLabel(self)
        self.status_label.setObjectName("servicePackSummaryStatus")
        self.status_label.setWordWrap(True)
        self.hint_label = QLabel(self)
        self.hint_label.setObjectName("settingHint")
        self.hint_label.setWordWrap(True)
        lock_label_height(self.status_label, lines=2)
        lock_label_height(self.hint_label, lines=2)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(self.status_label)
        layout.addWidget(self.hint_label)
        self.refresh()

    def _get_manager(self):
        if self._manager is None:
            self._manager = host.make_manager(self._config, index_path=self._index_path)
        return self._manager

    def refresh(self) -> None:
        try:
            manifests = self._manifest_loader(self._index_path)
            manager = self._get_manager()
            statuses = [manager.status(m.id, manifest=m) for m in manifests]
            text, hint = format_packs_summary(statuses)
        except Exception as exc:  # noqa: BLE001 - 只读汇总失败降级为可读文案
            text = f"语音服务包：检查失败（{type(exc).__name__}: {exc}）"
            hint = "可在「模型与 API」重新查看语音包状态。"
        self.status_label.setText(text)
        self.hint_label.setText(hint)
        self.status_label.setToolTip(text)
        self.hint_label.setToolTip(hint)


class ServicePackCard(QFrame):
    """单个语音服务包的管理卡片：状态 / 下载确认 / 进度取消 / 卸载 / 离线导入。"""

    def __init__(self, config, kind: str, *, pack_id: str = "", manager=None,
                 index_path=None, parent=None, stop_service=None, health_check=None,
                 open_url=None, job_factory=None):
        super().__init__(parent)
        self.setObjectName("servicePackCard")
        self.config = config
        self.kind = str(kind or "asr").lower()
        self._index_path = index_path
        self._manager = manager
        self._stop_service = stop_service
        self._health_check = health_check
        self._open_url = open_url
        self._job_factory = job_factory
        self._manifests = tuple(host.manifests_for_kind(self.kind, index_path=index_path))
        self._manifest = None
        self._job = None
        self._job_generation = 0
        self._last_poll = 0.0
        self._busy = False

        self.title_label = QLabel(self)
        self.title_label.setObjectName("servicePackTitle")
        self.title_label.setStyleSheet("font-weight: 600;")
        self.pack_combo = QComboBox(self)
        self.pack_combo.setObjectName("servicePackSelector")
        for manifest in self._manifests:
            self.pack_combo.addItem(manifest.title, manifest.id)
        self.pack_combo.setVisible(len(self._manifests) > 1)
        self.pack_combo.currentIndexChanged.connect(self._on_combo_changed)

        self.status_label = QLabel(self)
        self.status_label.setObjectName("servicePackStatus")
        self.status_label.setWordWrap(True)
        self.hint_label = QLabel(self)
        self.hint_label.setObjectName("settingHint")
        self.hint_label.setWordWrap(True)
        lock_label_height(self.status_label, lines=2)
        lock_label_height(self.hint_label, lines=2)

        self.meta_label = QLabel(self)
        self.meta_label.setObjectName("servicePackMeta")
        self.meta_label.setWordWrap(True)
        lock_label_height(self.meta_label, lines=2)

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setObjectName("servicePackProgress")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        self.progress_label = QLabel("", self)
        self.progress_label.setObjectName("servicePackProgressText")
        self.progress_label.setVisible(False)

        self.install_button = QPushButton("下载并安装", self)
        self.install_button.setObjectName("servicePackInstall")
        self.install_button.clicked.connect(self._on_install_clicked)
        self.cancel_button = QPushButton("取消下载", self)
        self.cancel_button.setObjectName("servicePackCancel")
        self.cancel_button.setVisible(False)
        self.cancel_button.clicked.connect(self._on_cancel_clicked)
        self.uninstall_button = QPushButton("卸载", self)
        self.uninstall_button.setObjectName("servicePackUninstall")
        self.uninstall_button.clicked.connect(self._on_uninstall_clicked)
        self.import_button = QPushButton("离线导入…", self)
        self.import_button.setObjectName("servicePackImport")
        self.import_button.setToolTip("导入 .rvcpack.zip 或 .zip 离线语音包（不联网）")
        self.import_button.clicked.connect(self._on_import_clicked)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        header.addWidget(self.title_label)
        header.addWidget(self.pack_combo)
        header.addStretch(1)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(8)
        buttons.addWidget(self.install_button)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.uninstall_button)
        buttons.addWidget(self.import_button)
        buttons.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(4)
        layout.addLayout(header)
        layout.addWidget(self.status_label)
        layout.addWidget(self.hint_label)
        layout.addWidget(self.meta_label)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.progress_label)
        layout.addLayout(buttons)

        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(POLL_INTERVAL_MS)
        self.poll_timer.timeout.connect(self._poll_job)

        initial = str(pack_id or "").strip()
        if not initial and self._manifests:
            initial = self._manifests[0].id
        self.set_pack(initial)

    # ------------------------------------------------------------------ 配置/清单

    def _get_manager(self):
        if self._manager is None:
            self._manager = host.make_manager(self.config, index_path=self._index_path)
        return self._manager

    @property
    def pack_id(self) -> str:
        return str(self._manifest.id if self._manifest is not None else "")

    def manifest_ids(self) -> tuple[str, ...]:
        return tuple(m.id for m in self._manifests)

    def _find_manifest(self, pack_id: str):
        for manifest in self._manifests:
            if manifest.id == pack_id:
                return manifest
        return None

    def _on_combo_changed(self, index: int) -> None:
        pack_id = str(self.pack_combo.itemData(index) or "")
        if pack_id:
            self.set_pack(pack_id)

    def set_pack(self, pack_id: str) -> None:
        pack_id = str(pack_id or "").strip()
        manifest = self._find_manifest(pack_id)
        if manifest is None and self._manifests:
            manifest = self._manifests[0]
        self._manifest = manifest
        if manifest is not None:
            index = self.pack_combo.findData(manifest.id)
            if index >= 0 and self.pack_combo.currentIndex() != index:
                self.pack_combo.blockSignals(True)
                self.pack_combo.setCurrentIndex(index)
                self.pack_combo.blockSignals(False)
            self.title_label.setText(f"本地语音包 · {manifest.title}")
        else:
            self.title_label.setText("本地语音包")
        self._render_meta()
        self.refresh_status()

    def _render_meta(self) -> None:
        manifest = self._manifest
        if manifest is None:
            self.meta_label.setText("当前版本未收录该语音包信息。")
            self.meta_label.setToolTip(self.meta_label.text())
            return
        root = host.packs_root(self.config) / manifest.install_folder
        size_text = format_mb(manifest_size_mb(manifest))
        parts = [
            f"大小：{size_text}（解压约 {format_mb(manifest.disk_mb)}）",
            f"安装位置：{root}",
            f"许可：{manifest.license_name or '未声明'}",
        ]
        if manifest.gpu_min_total_mb:
            parts.append(f"需要 {manifest.gpu_vendor or 'NVIDIA'} 显卡（显存 ≥ {manifest.gpu_min_total_mb} MB）")
        text = "；".join(parts)
        self.meta_label.setText(text)
        self.meta_label.setToolTip(text)

    # ------------------------------------------------------------------ 状态渲染

    def refresh_status(self) -> None:
        if self._manifest is None:
            self._render_idle_state({
                "pack_id": "", "state": "not_installed", "installed": False,
                "version": "", "dir": "", "title": "本地语音包", "reason": "",
            })
            return
        try:
            status = self._get_manager().status(self._manifest.id, manifest=self._manifest)
        except Exception as exc:  # noqa: BLE001 - 状态读取失败降级为可读文案
            status = {"pack_id": self._manifest.id, "state": "error",
                      "reason": f"{type(exc).__name__}: {exc}"}
        self._render_idle_state(status)

    def _render_idle_state(self, status: dict) -> None:
        text, hint = install_state_text(status, self._manifest)
        self.status_label.setText(text)
        self.hint_label.setText(hint)
        self.status_label.setToolTip(text)
        self.hint_label.setToolTip(hint)
        manifest = self._manifest
        available = bool(manifest is not None and manifest.archive.published)
        state = str(status.get("state") or "not_installed").lower()
        installed = bool(status.get("installed"))
        if manifest is None:
            self.install_button.setEnabled(False)
            self.install_button.setText("下载并安装")
            self.install_button.setToolTip("当前版本未收录该语音包信息")
        elif available:
            self.install_button.setEnabled(True)
            if state == "update_available":
                self.install_button.setText(f"更新到 v{manifest.version}")
                self.install_button.setToolTip("下载新版本并保留旧版本用于失败回滚")
            elif installed:
                self.install_button.setText("重新安装")
                self.install_button.setToolTip("重新下载并安装当前版本")
            else:
                self.install_button.setText("下载并安装")
                self.install_button.setToolTip("下载前会先弹出许可与占用确认")
        else:
            self.install_button.setEnabled(False)
            self.install_button.setText("下载源尚未发布")
            self.install_button.setToolTip("安装包尚未发布；可先使用豆包云语音，或稍后离线导入")
        self.uninstall_button.setEnabled(installed)
        self.uninstall_button.setVisible(installed or state == "error")
        self.progress_bar.setVisible(False)
        self.progress_label.setVisible(False)
        self.cancel_button.setVisible(False)

    # ------------------------------------------------------------------ 安装流程

    def _precheck_issues(self, manifest):
        manager = self._get_manager()
        gpu = host.gpu_info_from_config(self.config)
        try:
            return manager.precheck(manifest, gpu=gpu), gpu
        except Exception as exc:  # noqa: BLE001 - 预检异常按阻塞处理
            return ([{"code": "precheck", "message": f"环境预检失败：{exc}"}], gpu)

    def _install_root(self, manifest) -> str:
        return str(host.packs_root(self.config) / manifest.install_folder)

    def _confirm_dialog(self, manifest, *, issues, offline_archive=None) -> bool:
        try:
            disk_free = self._get_manager().disk_free_mb()
        except Exception:  # noqa: BLE001
            disk_free = None
        dialog = PackConsentDialog(
            manifest,
            install_root=self._install_root(manifest),
            disk_free_mb=disk_free,
            issues=issues,
            offline=offline_archive is not None,
            parent=self,
            open_url=self._open_url,
        )
        return dialog.exec() == QDialog.DialogCode.Accepted

    def _on_install_clicked(self) -> None:
        if self._busy or self._manifest is None:
            return
        manifest = self._manifest
        if not manifest.archive.published:
            self.hint_label.setText("安装包尚未发布，暂时无法一键下载；可先使用豆包云语音。")
            return
        issues, _gpu = self._precheck_issues(manifest)
        if not self._confirm_dialog(manifest, issues=issues):
            return
        self._start_job(manifest)

    def _start_job(self, manifest, *, offline_archive=None) -> None:
        if self._busy:
            return
        manager = self._get_manager()
        if self._job_factory is not None:
            job = self._job_factory(manager, manifest, offline_archive=offline_archive)
        else:
            job = host.PackInstallJob(
                manager,
                manifest,
                consent=True,
                gpu=host.gpu_info_from_config(self.config),
                stop_service=self._stop_service,
                health_check=self._health_check,
                offline_archive=offline_archive,
                allow_network=offline_archive is None,
            )
        self._job = job
        self._job_generation += 1
        self._busy = True
        self.install_button.setEnabled(False)
        self.uninstall_button.setEnabled(False)
        self.cancel_button.setVisible(offline_archive is None)
        self.cancel_button.setEnabled(True)
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.progress_label.setVisible(True)
        self.progress_label.setText("正在准备…")
        self.status_label.setText(f"{manifest.title}：正在准备安装…")
        self.hint_label.setText("安装过程中请保持网络畅通。")
        job.start()
        self.poll_timer.start()

    def _on_cancel_clicked(self) -> None:
        job = self._job
        if job is None or not self._busy:
            return
        job.cancel()
        self.cancel_button.setEnabled(False)
        self.progress_label.setText("正在取消…（已下载部分会保留，下次可续传）")

    def _finish_job(self) -> None:
        self._job = None
        self._busy = False
        self.poll_timer.stop()
        self.cancel_button.setVisible(False)
        for widget in (self.progress_bar, self.progress_label):
            widget.setVisible(False)

    def _poll_job(self) -> None:
        job = self._job
        if job is None:
            self.poll_timer.stop()
            return
        generation = self._job_generation
        for event in job.poll():
            if generation != self._job_generation:
                break
            kind = event[0] if event else ""
            payload = event[1] if len(event) > 1 else {}
            if kind == "progress":
                self._apply_progress(payload if isinstance(payload, dict) else {})
            elif kind == "done":
                self._finish_job()
                self.refresh_status()
                title = str(getattr(self._manifest, "title", "") or "语音包")
                self.hint_label.setText(f"{title} 已安装完成；重启语音对话或重启桌宠后生效。")
            elif kind == "cancelled":
                self._finish_job()
                self.refresh_status()
                message = str((payload or {}).get("message") or "已取消下载")
                self.hint_label.setText(message)
            elif kind == "error":
                self._finish_job()
                self.refresh_status()
                message = str((payload or {}).get("message") or "安装失败")
                self.hint_label.setText(message)
        if not job.is_running() and not job.poll():
            # 线程已结束但事件还没被取到：下一轮 poll 继续
            pass

    def _apply_progress(self, event: dict) -> None:
        now = time.monotonic()
        stage = str(event.get("stage") or "")
        fraction = event.get("fraction")
        if now - self._last_poll < PROGRESS_THROTTLE_S and stage not in ("installed", "error"):
            return
        self._last_poll = now
        if isinstance(fraction, (int, float)):
            pct = max(0, min(100, int(round(float(fraction) * 100))))
            self.progress_bar.setValue(pct)
        else:
            self.progress_bar.setRange(0, 0)
        label = STATE_LABELS.get(stage, "正在安装")
        message = str(event.get("message") or "").strip()
        self.progress_label.setText(message or f"{label}…")
        if stage == "downloading" and isinstance(fraction, (int, float)):
            total = int(event.get("total") or 0)
            done = int(event.get("done") or 0)
            if total > 0:
                self.progress_label.setText(
                    f"{label} {min(100, int(done * 100 / total))}%"
                    f"（{format_mb(done / (1024 * 1024))} / {format_mb(total / (1024 * 1024))}）")
        if message:
            self.status_label.setText(message)

    # ------------------------------------------------------------------ 卸载 / 离线导入

    def _ask_uninstall_choice(self) -> str:
        box = QMessageBox(self)
        box.setWindowTitle("卸载本地语音包")
        box.setText(
            f"要卸载「{self._manifest.title if self._manifest else '语音包'}」吗？\n"
            "如果语音对话正在使用它，请先关闭语音对话再卸载。")
        keep_btn = box.addButton("保留模型并卸载", QMessageBox.ButtonRole.AcceptRole)
        delete_btn = box.addButton("彻底删除（含模型）", QMessageBox.ButtonRole.DestructiveRole)
        cancel_btn = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked is keep_btn:
            return "keep"
        if clicked is delete_btn:
            return "delete"
        return ""

    def _uninstall(self, keep_models: bool) -> bool:
        if self._manifest is None:
            return False
        try:
            self._get_manager().uninstall_pack(
                self._manifest.id, keep_models=keep_models, stop_service=self._stop_service)
        except PackError as exc:
            self.status_label.setText(f"卸载失败：{exc}")
            self.hint_label.setText("请先关闭语音对话/重启桌宠后再卸载；文件可能仍被占用。")
            return False
        except Exception as exc:  # noqa: BLE001
            self.status_label.setText(f"卸载失败：{type(exc).__name__}: {exc}")
            self.hint_label.setText("请稍后重试；可在「更新 → 本机环境检查」查看状态。")
            return False
        self.refresh_status()
        if keep_models:
            self.hint_label.setText("已卸载；模型文件已保留，重新安装时会自动恢复。")
        else:
            self.hint_label.setText("已卸载并删除安装目录与模型。")
        return True

    def _on_uninstall_clicked(self) -> None:
        if self._busy or self._manifest is None:
            return
        choice = self._ask_uninstall_choice()
        if choice == "keep":
            self._uninstall(True)
        elif choice == "delete":
            self._uninstall(False)

    def _on_import_clicked(self) -> None:
        if self._busy:
            return
        from PySide6.QtWidgets import QFileDialog

        path, _filter = QFileDialog.getOpenFileName(
            self, "选择离线语音包", "", "语音包 (*.zip);;所有文件 (*)",
        )
        if path:
            self.import_archive_file(path)

    def import_archive_file(self, path: str) -> bool:
        """离线导入入口：读取包内清单 → 确认弹窗 → 后台安装。"""
        try:
            manifest = self._get_manager().inspect_archive(path)
        except PackError as exc:
            self.status_label.setText(f"离线语音包无效：{exc}")
            self.hint_label.setText("请确认文件是完整的 .rvcpack.zip / .zip 语音包。")
            return False
        issues, _gpu = self._precheck_issues(manifest)
        if not self._confirm_dialog(manifest, issues=issues, offline_archive=path):
            return False
        # 离线包可能不在索引里：确保卡片当前 manifest 指向它
        if self._find_manifest(manifest.id) is None:
            self._manifests = (*self._manifests, manifest)
            self.pack_combo.addItem(manifest.title, manifest.id)
        self._manifest = manifest
        self._start_job(manifest, offline_archive=path)
        return True

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        if self._busy and self._job is not None:
            self.poll_timer.start()
        elif not self._busy:
            self.refresh_status()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().hideEvent(event)
        # 安装作业不随隐藏中断；只停 GUI 轮询，重新显示时继续
        if self._busy and self._job is not None:
            self.poll_timer.stop()

    def cleanup(self) -> None:
        self.poll_timer.stop()
        job = self._job
        if job is not None:
            job.cancel()
