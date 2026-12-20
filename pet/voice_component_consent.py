# -*- coding: utf-8 -*-
"""本地语音组件下载确认弹窗（Qt）。

下载安装前必须经过本弹窗：展示组件大小 / 安装位置 / 许可协议 / 磁盘可用空间，
用户勾选确认后才能开始下载。仅服务 ``pet.voice_component_ui.VoiceComponentStatus``。
"""
from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)


def format_mb(value_mb) -> str:
    try:
        number = float(value_mb or 0)
    except (TypeError, ValueError, OverflowError):
        number = 0.0
    if number <= 0:
        return "0 MB"
    if number >= 1024:
        return f"{number / 1024:.1f} GB"
    return f"{number:.0f} MB"


def manifest_size_mb(manifest) -> float:
    """组件下载大小（MB）；缺失时按解压占用估算。"""
    try:
        if manifest.archive.size:
            return float(manifest.archive.size) / (1024 * 1024)
        return float(manifest.disk_mb or 0)
    except Exception:  # noqa: BLE001
        return 0.0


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
    version = str(getattr(manifest, "version", "") or "").strip()
    version_text = ""
    if version:
        version_text = f"（{version if version.lower().startswith('v') else 'v' + version}）"
    lines = [
        f"将下载并安装：{manifest.title}{version_text}",
        f"下载大小：{format_mb(size_mb)}（解压后约 {format_mb(manifest.disk_mb)}，另需 1 GB 余量）",
        f"安装位置：{install_root}",
        f"许可协议：{manifest.license_name or '未声明'}",
    ]
    if disk_free_mb is not None:
        lines.append(f"当前磁盘可用：{format_mb(disk_free_mb)}")
    description = getattr(manifest, "description", "")
    if description:
        lines.append("")
        lines.append(description)
    issue_lines = format_issue_lines(issues)
    if issue_lines:
        lines.append("")
        lines.append("当前环境检查未通过，无法安装：")
        lines.extend(issue_lines)
    return "\n".join(lines)


class ComponentConsentDialog(QDialog):
    """下载本地语音组件前的确认弹窗：许可 + 占用 + 安装位置，必须勾选确认。"""

    def __init__(self, manifest, *, install_root: str, disk_free_mb=None, issues=None,
                 parent=None):
        super().__init__(parent)
        self.manifest = manifest
        self.setObjectName("voiceComponentConsentDialog")
        self.setWindowTitle("确认下载并安装语音组件")
        self.setModal(True)
        self.setMinimumWidth(520)

        title = QLabel(f"确认下载并安装「{manifest.title}」", self)
        title.setObjectName("voiceComponentConsentTitle")
        title.setStyleSheet("font-size: 16px; font-weight: 600;")

        summary = consent_summary(
            manifest, install_root=install_root, disk_free_mb=disk_free_mb, issues=issues)
        self.summary_label = QLabel(summary, self)
        self.summary_label.setObjectName("voiceComponentConsentSummary")
        self.summary_label.setWordWrap(True)

        self.checkbox = QCheckBox(
            "我已阅读并同意上述许可协议，并确认占用空间与安装位置", self)
        self.checkbox.setObjectName("voiceComponentConsentCheckbox")
        blocked = bool(issues)
        if blocked:
            self.checkbox.setEnabled(False)
            self.checkbox.setToolTip("请先解决上方环境检查未通过的问题")

        self.cancel_button = QPushButton("取消", self)
        self.cancel_button.setObjectName("voiceComponentConsentCancel")
        self.cancel_button.clicked.connect(self.reject)
        self.confirm_button = QPushButton("确认下载并安装", self)
        self.confirm_button.setObjectName("voiceComponentConsentConfirm")
        self.confirm_button.setEnabled(False)
        self.confirm_button.clicked.connect(self.accept)
        self.checkbox.toggled.connect(
            lambda checked: self.confirm_button.setEnabled(bool(checked) and not blocked))

        buttons = QHBoxLayout()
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
