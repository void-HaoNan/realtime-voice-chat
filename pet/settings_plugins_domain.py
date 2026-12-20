# -*- coding: utf-8 -*-
"""设置页「插件」独立侧栏域：安装/启用/功能开关/状态诊断/许可与远程更新源。"""
from __future__ import annotations

import logging

from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import __version__ as CORE_VERSION
from .plugin_api import PLUGIN_TRUSTED_PUBLIC_KEY
from .settings_widgets import SettingRow, SettingsSection

log = logging.getLogger(__name__)

_INDEX_HINT = (
    "远程插件更新索引的 https 地址，或本机索引文件路径；留空则不检查远程插件更新。"
    "索引中的插件包会强制校验签名与内容完整性。"
)
_SIGNATURE_HINT = (
    "所有安装与更新的插件包都必须通过 Ed25519 签名和内容完整性校验；公钥内置在主程序中。"
)
_STATE_LABELS = {
    "running": "运行中",
    "starting": "启动中",
    "stopped": "已停止",
    "disabled": "未启用",
    "fault": "故障",
    "invalid": "无效",
    "incompatible": "不兼容",
}


def format_plugin_state(status: dict) -> str:
    state = str(status.get("state") or "").strip()
    enabled = bool(status.get("enabled"))
    if state == "stopped" and enabled:
        label = "已启用（未运行）"
    else:
        label = _STATE_LABELS.get(state, state or "未知")
    text = f"状态：{label}"
    error = str(status.get("error") or "").strip()
    if error:
        text += f"（{error}）"
    return text


def format_plugin_diagnostics(status: dict, limit: int = 3) -> str:
    diagnostics = status.get("diagnostics")
    if not isinstance(diagnostics, list):
        diagnostics = []
    entries: list[str] = []
    for item in diagnostics[-max(1, int(limit)):]:
        if isinstance(item, dict):
            code = str(item.get("code") or "").strip()
            message = str(item.get("message") or "").strip()
            value = f"{code}：{message}" if code and message else (message or code)
        else:
            value = str(item or "").strip()
        if value:
            entries.append(value)
    return "诊断：" + ("；".join(entries) if entries else "无")


def _trial_fields(trial) -> tuple[str, str]:
    if trial is None:
        return "", ""
    if isinstance(trial, dict):
        return str(trial.get("state") or ""), str(trial.get("message") or "")
    return str(getattr(trial, "state", "") or ""), str(getattr(trial, "message", "") or "")


def format_plugin_license(status: dict, trial=None, runtime_status=None) -> str:
    license_doc = status.get("license") if isinstance(status.get("license"), dict) else {}
    name = str(license_doc.get("name") or license_doc.get("type") or "未声明").strip()
    parts = [f"许可：{name}"]
    trial_days = license_doc.get("trial_days")
    if trial_days is not None:
        parts.append(f"{trial_days} 天试用")
    edition = str(license_doc.get("edition") or "").strip()
    if edition:
        parts.append(edition)
    runtime_license = None
    if isinstance(runtime_status, dict) and isinstance(runtime_status.get("license"), dict):
        runtime_license = runtime_status["license"]
    head = " · ".join(parts)
    if isinstance(runtime_license, dict):
        runtime_message = str(
            runtime_license.get("message") or runtime_license.get("state") or ""
        ).strip()
        return f"{head}；当前：{runtime_message}" if runtime_message else head
    state_text, message = _trial_fields(trial)
    detail = message or state_text
    return f"{head}；{detail}" if detail else head


class PluginsDomain(QWidget):
    """「插件」域页：管理已安装插件与远程更新源。"""

    def __init__(self, dialog, config, plugin_host, *, standalone: bool = False,
                 on_changed=None, owned_host=None):
        super().__init__(dialog)
        self.setObjectName("settingsDomainPlugins")
        self.dialog = dialog
        self.config = config
        self.plugin_host = plugin_host
        self.standalone = bool(standalone)
        self._on_changed = on_changed
        self._owned_host = owned_host
        self.plugin_cards: dict[str, dict] = {}
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(18)

        panel = QWidget(self)
        panel.setObjectName("pluginsPanel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(10)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.install_zip_button = QPushButton("安装插件包…", panel)
        self.install_zip_button.setObjectName("pluginInstallZipButton")
        self.install_zip_button.clicked.connect(self._choose_zip)
        self.install_dir_button = QPushButton("从文件夹安装…", panel)
        self.install_dir_button.setObjectName("pluginInstallDirButton")
        self.install_dir_button.clicked.connect(self._choose_dir)
        self.refresh_button = QPushButton("刷新", panel)
        self.refresh_button.setObjectName("pluginRefreshButton")
        self.refresh_button.clicked.connect(self.refresh)
        actions.addWidget(self.install_zip_button)
        actions.addWidget(self.install_dir_button)
        actions.addWidget(self.refresh_button)
        actions.addStretch(1)
        panel_layout.addLayout(actions)
        self.action_status_label = QLabel("", panel)
        self.action_status_label.setObjectName("pluginActionStatus")
        self.action_status_label.setWordWrap(True)
        panel_layout.addWidget(self.action_status_label)
        self.list_host = QWidget(panel)
        self.list_host.setObjectName("pluginListHost")
        self.list_layout = QVBoxLayout(self.list_host)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(8)
        panel_layout.addWidget(self.list_host)
        self.manage_section = SettingsSection("插件管理", [panel], self)
        layout.addWidget(self.manage_section)

        self.index_edit = QLineEdit(self)
        self.index_edit.setObjectName("pluginUpdateIndexEdit")
        try:
            raw_index = self.config.get("plugin_update_index_url", "") if self.config is not None else ""
        except Exception:  # noqa: BLE001
            raw_index = ""
        self.index_edit.setText(str(raw_index or "").strip())
        self.index_edit.setPlaceholderText("https://…/plugin-index.json")
        self.index_edit.setClearButtonEnabled(True)
        self.index_row = SettingRow(
            "plugin_update_index_url", "插件更新索引地址", _INDEX_HINT, self.index_edit, self)
        self.signature_label = QLabel("强制 Ed25519", self)
        self.signature_label.setObjectName("pluginSignaturePolicy")
        self.signature_row = SettingRow(
            "plugin_signature_policy", "插件签名校验", _SIGNATURE_HINT,
            self.signature_label, self)
        self.update_section = SettingsSection(
            "更新与签名", [self.index_row, self.signature_row], self)
        layout.addWidget(self.update_section)
        layout.addStretch(1)

    def write_to_config(self, config) -> None:
        if config is None:
            return
        try:
            config.set("plugin_update_index_url", self.index_edit.text().strip())
        except Exception:  # noqa: BLE001
            log.debug("写入插件更新索引地址失败", exc_info=True)

    def _notify_changed(self) -> None:
        callback = self._on_changed
        if callable(callback):
            try:
                callback()
            except Exception:  # noqa: BLE001
                log.debug("插件变更回调失败", exc_info=True)

    def _clear_cards(self) -> None:
        self.plugin_cards = {}
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def refresh(self) -> None:
        host = self.plugin_host
        if host is None:
            return
        discover = getattr(host, "discover", None)
        if callable(discover):
            try:
                discover()
            except Exception:  # noqa: BLE001
                log.debug("插件发现失败", exc_info=True)
        self._clear_cards()
        try:
            status_doc = host.status() if callable(getattr(host, "status", None)) else {}
        except Exception:  # noqa: BLE001
            status_doc = {}
        plugins = list((status_doc or {}).get("plugins") or []) if isinstance(status_doc, dict) else []
        if not plugins:
            empty = QLabel("尚未安装插件。点击「安装插件包…」选择 zip，或从文件夹安装。", self.list_host)
            empty.setObjectName("pluginEmptyLabel")
            empty.setWordWrap(True)
            self.list_layout.addWidget(empty)
            self.list_layout.addStretch(1)
            return
        for status in plugins:
            if isinstance(status, dict):
                self.list_layout.addWidget(self._build_card(status))
        self.list_layout.addStretch(1)

    def _build_card(self, status: dict) -> QWidget:
        plugin_id = str(status.get("id") or "").strip()
        name = str(status.get("name") or plugin_id).strip()
        version = str(status.get("version") or "").strip()
        card = QFrame(self.list_host)
        card.setObjectName(f"pluginCard_{plugin_id}")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(0, 4, 0, 4)
        card_layout.setSpacing(4)
        title = QLabel(f"{name}  v{version}  ({plugin_id})", card)
        title.setObjectName("pluginTitle")
        title.setWordWrap(True)
        card_layout.addWidget(title)
        state_label = QLabel(format_plugin_state(status), card)
        state_label.setObjectName("pluginState")
        state_label.setWordWrap(True)
        card_layout.addWidget(state_label)
        runtime = None
        runtime_fn = getattr(self.plugin_host, "plugin_runtime_status", None)
        if callable(runtime_fn):
            try:
                runtime = runtime_fn(plugin_id)
            except Exception:  # noqa: BLE001
                runtime = None
        trial = None
        trial_fn = getattr(self.plugin_host, "trial_status", None)
        if callable(trial_fn):
            try:
                trial = trial_fn(plugin_id)
            except Exception:  # noqa: BLE001
                trial = None
        license_label = QLabel(format_plugin_license(status, trial, runtime), card)
        license_label.setObjectName("pluginLicense")
        license_label.setWordWrap(True)
        card_layout.addWidget(license_label)
        diagnostics_label = QLabel(format_plugin_diagnostics(status), card)
        diagnostics_label.setObjectName("pluginDiagnostics")
        diagnostics_label.setWordWrap(True)
        card_layout.addWidget(diagnostics_label)

        enabled_check = QCheckBox("启用插件", card)
        enabled_check.setObjectName(f"pluginEnabled_{plugin_id}")
        enabled_check.setChecked(bool(status.get("enabled")))
        enabled_check.toggled.connect(
            lambda checked, pid=plugin_id: self._toggle_plugin(pid, bool(checked)))
        card_layout.addWidget(enabled_check)
        feature_checks: dict[str, QCheckBox] = {}
        features = status.get("features") if isinstance(status.get("features"), list) else []
        for feature in features:
            if not isinstance(feature, dict):
                continue
            feature_id = str(feature.get("id") or "").strip()
            if not feature_id:
                continue
            feature_name = str(feature.get("name") or feature_id).strip()
            check = QCheckBox(feature_name, card)
            check.setObjectName(f"pluginFeature_{plugin_id}_{feature_id}")
            check.setChecked(bool(feature.get("enabled")))
            check.setToolTip(str(feature.get("desc") or ""))
            check.toggled.connect(
                lambda checked, pid=plugin_id, fid=feature_id: self._toggle_feature(
                    pid, fid, bool(checked)))
            card_layout.addWidget(check)
            feature_checks[feature_id] = check
        self.plugin_cards[plugin_id] = {
            "card": card,
            "enabled": enabled_check,
            "features": feature_checks,
            "status": status,
        }
        return card

    def _toggle_plugin(self, plugin_id: str, enabled: bool) -> bool:
        host = self.plugin_host
        try:
            if enabled:
                fn = getattr(host, "enable", None)
                ok = bool(fn(plugin_id, start=not self.standalone)) if callable(fn) else False
            else:
                fn = getattr(host, "disable", None)
                ok = bool(fn(plugin_id)) if callable(fn) else False
        except Exception as exc:  # noqa: BLE001
            ok = False
            self.action_status_label.setText(f"操作失败：{exc}")
        if not ok:
            if not self.action_status_label.text():
                self.action_status_label.setText("插件状态更新失败。")
        self.refresh()
        self._notify_changed()
        return ok

    def _toggle_feature(self, plugin_id: str, feature_id: str, enabled: bool) -> bool:
        host = self.plugin_host
        try:
            fn = getattr(host, "set_feature_enabled", None) or getattr(host, "enable_feature", None)
            ok = bool(fn(plugin_id, feature_id, enabled)) if callable(fn) else False
            if ok and not self.standalone:
                restart = getattr(host, "restart_plugin", None)
                if callable(restart):
                    try:
                        restart(plugin_id)
                    except Exception:  # noqa: BLE001
                        log.debug("插件重启失败", exc_info=True)
        except Exception as exc:  # noqa: BLE001
            ok = False
            self.action_status_label.setText(f"功能开关更新失败：{exc}")
        if not ok and not self.action_status_label.text():
            self.action_status_label.setText("功能开关更新失败。")
        self.refresh()
        self._notify_changed()
        return ok

    def _choose_zip(self) -> None:
        selected, _filter = QFileDialog.getOpenFileName(
            self, "选择插件包", "", "插件包 (*.zip);;所有文件 (*)")
        if selected:
            self.install_package(selected)

    def _choose_dir(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, "选择插件文件夹")
        if selected:
            self.install_package(selected)

    def install_package(self, package_path: str) -> bool:
        path = str(package_path or "").strip()
        if not path:
            self.action_status_label.setText("未选择插件包。")
            return False
        try:
            from . import updater
            result = updater.install_plugin_package(
                path,
                plugins_dir=getattr(self.plugin_host, "plugins_dir", None),
                config=self.config,
                core_version=CORE_VERSION,
                public_key=PLUGIN_TRUSTED_PUBLIC_KEY,
                require_signature=True,
                allow_new=True,
                require_enabled=False,
            )
        except Exception as exc:  # noqa: BLE001
            self.action_status_label.setText(f"安装失败：{exc}")
            return False
        message = str((result or {}).get("message") or "插件包已安装。")
        self.action_status_label.setText(message)
        try:
            discover = getattr(self.plugin_host, "discover", None)
            if callable(discover):
                discover()
        except Exception:  # noqa: BLE001
            log.debug("安装后刷新插件列表失败", exc_info=True)
        self.refresh()
        self._notify_changed()
        return True

    def shutdown(self) -> None:
        if self._owned_host is None:
            return
        stop_all = getattr(self._owned_host, "stop_all", None)
        if callable(stop_all):
            try:
                stop_all()
            except Exception:  # noqa: BLE001
                pass


def build_domain(dialog, config, *, plugin_host=None, standalone: bool = False,
                 on_changed=None) -> PluginsDomain:
    host = plugin_host
    owned = None
    if host is None:
        from .plugin_host import PluginHost, default_plugins_dir, default_state_path

        config_dir = getattr(config, "dir", None) if config is not None else None
        if standalone or not config_dir:
            plugins_dir = default_plugins_dir()
        else:
            plugins_dir = config_dir / "plugins"
        state_path = (config_dir / "plugins.json") if config_dir else default_state_path()
        host = PluginHost(
            plugins_dir=plugins_dir,
            state_path=state_path,
            data_dir=state_path.parent / "plugin-data",
            core_version=CORE_VERSION,
            public_key=PLUGIN_TRUSTED_PUBLIC_KEY,
        )
        try:
            host.discover()
        except Exception:  # noqa: BLE001
            log.debug("插件宿主初始化失败", exc_info=True)
        owned = host
    return PluginsDomain(
        dialog, config, host, standalone=standalone,
        on_changed=on_changed, owned_host=owned)
