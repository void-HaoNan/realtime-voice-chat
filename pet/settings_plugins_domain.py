# -*- coding: utf-8 -*-
"""设置页「插件」独立侧栏域：安装/启停/功能开关、插件卡片内设置与插件更新源。"""
from __future__ import annotations

import logging
from collections.abc import Mapping

from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import __version__ as CORE_VERSION
from . import settings_draft
from .plugin_api import PLUGIN_TRUSTED_PUBLIC_KEY
from .plugin_card import (
    PluginCard,
    format_plugin_diagnostics,
    format_plugin_license,
    format_plugin_state,
)
from .plugin_update_panel import PluginUpdatePanel
from .settings_widgets import SettingRow, SettingsSection

log = logging.getLogger(__name__)

_INDEX_HINT = (
    "远程插件更新索引的 https 地址，或本机索引文件路径；留空则不检查远程插件更新。"
    "索引中的插件包会强制校验签名与内容完整性。"
)
_SIGNATURE_HINT = (
    "所有安装与更新的插件包都必须通过 Ed25519 签名和内容完整性校验；公钥内置在主程序中。"
)

__all__ = [
    "PluginsDomain",
    "build_domain",
    "format_plugin_diagnostics",
    "format_plugin_license",
    "format_plugin_state",
]


class PluginsDomain(QWidget):
    """「插件」域页：管理已安装插件、卡片内插件设置与远程更新源。"""

    def __init__(self, dialog, config, plugin_host, *, standalone: bool = False,
                 on_changed=None, owned_host=None, update_manager=None,
                 plugin_fetcher=None):
        super().__init__(dialog)
        self.setObjectName("settingsDomainPlugins")
        self.dialog = dialog
        self.config = config
        self.plugin_host = plugin_host
        self.standalone = bool(standalone)
        self._on_changed = on_changed
        self._owned_host = owned_host
        self.plugin_cards: dict[str, dict] = {}
        self._expanded: set[str] = set()
        self._action_messages: dict[str, str] = {}
        self._update_manager_injected = update_manager
        self._plugin_fetcher = plugin_fetcher
        self._build_ui()
        self._rebuild_cards()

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
            raw_index = (
                self.config.get("plugin_update_index_url", "")
                if self.config is not None else "")
        except Exception:  # noqa: BLE001
            raw_index = ""
        self.index_edit.setText(str(raw_index or "").strip())
        self.index_edit.setPlaceholderText("https://…/plugin-index.json")
        self.index_edit.setClearButtonEnabled(True)
        self.index_row = SettingRow(
            "plugin_update_index_url", "插件更新索引地址", _INDEX_HINT,
            self.index_edit, self)
        self.signature_label = QLabel("强制 Ed25519", self)
        self.signature_label.setObjectName("pluginSignaturePolicy")
        self.signature_row = SettingRow(
            "plugin_signature_policy", "插件签名校验", _SIGNATURE_HINT,
            self.signature_label, self)
        self.update_panel = PluginUpdatePanel(
            self.config, plugin_host=self.plugin_host,
            manager=self._update_manager_injected, fetcher=self._plugin_fetcher,
            parent=self)
        self.update_panel.plugins_changed.connect(self.refresh)
        self.update_section = SettingsSection(
            "更新与签名", [self.update_panel, self.index_row, self.signature_row], self)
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
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    def _plugin_domains(self, host, plugin_id: str) -> list:
        getter = getattr(host, "settings_domains", None)
        if not callable(getter):
            return []
        try:
            domains = list(getter() or [])
        except Exception:  # noqa: BLE001
            log.debug("读取插件设置域失败", exc_info=True)
            return []
        return [
            domain for domain in domains
            if str(getattr(domain, "plugin_id", "") or "") == plugin_id
        ]

    def _rebuild_cards(self) -> None:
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
            empty = QLabel(
                "尚未安装插件。点击「安装插件包…」选择 zip，或从文件夹安装。",
                self.list_host)
            empty.setObjectName("pluginEmptyLabel")
            empty.setWordWrap(True)
            self.list_layout.addWidget(empty)
        else:
            for status in plugins:
                if isinstance(status, dict):
                    self.list_layout.addWidget(self._build_card(status))
        self.list_layout.addStretch(1)
        self._sync_draft_rows()

    def _sync_draft_rows(self) -> None:
        if self.dialog is None:
            return
        try:
            settings_draft.sync_rows_with_prefix(self.dialog, "plugin/")
        except Exception:  # noqa: BLE001
            log.debug("同步插件设置草稿基线失败", exc_info=True)

    def _build_card(self, status: dict) -> PluginCard:
        host = self.plugin_host
        plugin_id = str(status.get("id") or "").strip()
        runtime = None
        runtime_fn = getattr(host, "plugin_runtime_status", None)
        if callable(runtime_fn):
            try:
                runtime = runtime_fn(plugin_id)
            except Exception:  # noqa: BLE001
                runtime = None
        trial = None
        trial_fn = getattr(host, "trial_status", None)
        if callable(trial_fn):
            try:
                trial = trial_fn(plugin_id)
            except Exception:  # noqa: BLE001
                trial = None
        domains = self._plugin_domains(host, plugin_id)
        card = PluginCard(
            status, domains, runtime=runtime, trial=trial,
            dialog=self.dialog, standalone=self.standalone,
            expanded=plugin_id in self._expanded,
            message=self._action_messages.get(plugin_id, ""),
            on_toggle_enabled=self._toggle_plugin,
            on_toggle_feature=self._toggle_feature,
            on_expand=self._set_expanded,
            on_action=self._run_action,
            on_field_applied=self._on_field_applied,
            parent=self.list_host,
        )
        self.plugin_cards[plugin_id] = {
            "card": card,
            "enabled": card.enabled_toggle,
            "features": card.feature_toggles,
            "status": status,
            "settings_toggle": card.settings_toggle,
            "settings_body": card.settings_body,
            "rows": card.rows,
            "message_label": card.message_label,
        }
        return card

    def refresh(self) -> None:
        self._rebuild_cards()
        self._notify_changed()

    def _set_expanded(self, plugin_id: str, expanded: bool) -> None:
        if expanded:
            self._expanded.add(plugin_id)
        else:
            self._expanded.discard(plugin_id)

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
        if not ok and not self.action_status_label.text():
            self.action_status_label.setText("插件状态更新失败。")
        self._action_messages.pop(plugin_id, None)
        self.refresh()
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
        return ok

    def _run_action(self, plugin_id: str, domain, field_key: str) -> bool:
        runner = getattr(domain, "run_action", None)
        if not callable(runner):
            self._action_messages[plugin_id] = "该插件未提供操作实现。"
            self.refresh()
            return False
        ok = True
        message = ""
        try:
            result = runner(field_key, parent=self.window())
        except Exception as exc:  # noqa: BLE001
            log.exception("执行插件动作失败：%s/%s", plugin_id, field_key)
            ok = False
            message = f"操作失败：{exc}"
        else:
            if result is None:
                ok, message = True, ""
            elif isinstance(result, Mapping):
                ok = bool(result.get("ok", True))
                message = str(result.get("message") or "")
            else:
                ok, message = True, str(result)
            if not ok and not message:
                message = "操作失败。"
        self._action_messages[plugin_id] = message
        self.refresh()
        return ok

    def _on_field_applied(self, plugin_id: str, row_key: str) -> None:
        if self.dialog is None:
            return
        try:
            settings_draft.mark_saved(self.dialog, [row_key])
        except Exception:  # noqa: BLE001
            log.debug("标记插件设置行已保存失败", exc_info=True)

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
        self.refresh()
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
                 on_changed=None, update_manager=None, plugin_fetcher=None) -> PluginsDomain:
    host = plugin_host
    owned = None
    if host is None:
        from .plugin_host import PluginHost, default_plugins_dir, default_state_path

        config_dir = getattr(config, "dir", None) if config is not None else None
        plugins_dir = default_plugins_dir()
        state_path = default_state_path(config_dir)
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
        on_changed=on_changed, owned_host=owned,
        update_manager=update_manager, plugin_fetcher=plugin_fetcher)
