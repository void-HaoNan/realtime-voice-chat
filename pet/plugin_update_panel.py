# -*- coding: utf-8 -*-
"""插件更新通道面板（设置 → 插件页「更新与签名」区）：检查插件更新与执行更新。"""
from __future__ import annotations

import logging
import threading

import shiboken6

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import updater
from .update_settings import build_update_manager, format_channel_status_row

log = logging.getLogger(__name__)


def _safe_emit(owner, signal_name: str, *args) -> None:
    try:
        if not shiboken6.isValid(owner):
            return
        getattr(owner, signal_name).emit(*args)
    except Exception:
        pass


class PluginUpdatePanel(QWidget):
    finished = Signal(object)
    action_finished = Signal(object)
    progress = Signal(object)
    plugins_changed = Signal()

    def __init__(self, config, *, plugin_host=None, manager=None, fetcher=None,
                 parent=None):
        super().__init__(parent)
        self.config = config
        self.plugin_host = plugin_host
        self._injected_manager = manager
        self._fetcher = fetcher
        self._channels_busy = False
        self._channel_action_busy = False
        self._status = None
        self._plugin_package_path = ""
        self.setObjectName("pluginUpdatePanel")
        self._build_ui()
        self.finished.connect(self._on_finished)
        self.action_finished.connect(self._on_action_finished)
        self.progress.connect(self._on_progress)
        self._load_cached_channels()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.status_label = QLabel(format_channel_status_row("plugin", None), self)
        self.status_label.setObjectName("updateChannelRow_plugin")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.check_button = QPushButton("检查插件更新", self)
        self.check_button.setObjectName("checkPluginUpdateButton")
        self.check_button.clicked.connect(self.check_plugin_updates)
        self.update_button = QPushButton("更新插件", self)
        self.update_button.setObjectName("updatePluginButton")
        self.update_button.setEnabled(False)
        self.update_button.clicked.connect(self.choose_and_update_plugin)
        actions.addWidget(self.check_button)
        actions.addWidget(self.update_button)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.progress_bar = QProgressBar(self)
        self.progress_bar.setObjectName("pluginUpdateProgress")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.hide()
        layout.addWidget(self.progress_bar)
        self.action_label = QLabel("", self)
        self.action_label.setObjectName("pluginUpdateActionStatus")
        self.action_label.setWordWrap(True)
        layout.addWidget(self.action_label)

    def update_manager(self) -> updater.UpdateManager:
        if self._injected_manager is not None:
            return self._injected_manager
        from .plugin_host import default_plugins_dir, default_state_path

        host = self.plugin_host
        base = getattr(self.config, "dir", None)
        plugins_dir = getattr(host, "plugins_dir", None) if host is not None else None
        state_path = getattr(host, "state_path", None) if host is not None else None
        kwargs = {
            "plugins_dir": str(plugins_dir or default_plugins_dir()),
            "state_path": str(state_path or default_state_path(base)),
        }
        if self._fetcher is not None:
            kwargs["plugin_fetcher"] = self._fetcher
        return build_update_manager(self.config, include_chat=False, **kwargs)

    def _load_cached_channels(self) -> None:
        try:
            manager = self.update_manager()
        except Exception:  # noqa: BLE001 - 状态缓存不可用不影响页面
            return
        cached_fn = getattr(manager, "cached_status", None)
        if not callable(cached_fn):
            return
        try:
            status = cached_fn("plugin")
        except Exception:  # noqa: BLE001 - 缓存损坏忽略
            return
        if status is not None:
            self._apply_status(status)

    @staticmethod
    def _normalize_status(status):
        if isinstance(status, dict):
            payload = dict(status)
            payload.setdefault("channel", "plugin")
            try:
                return updater.UpdateChannelStatus.from_dict(payload)
            except Exception:  # noqa: BLE001
                return None
        return status

    def _plugin_update_ready_items(self, status=None) -> list[dict]:
        status = self._normalize_status(status if status is not None else self._status)
        if status is None:
            return []
        details = getattr(status, "details", None)
        items = details.get("items") if isinstance(details, dict) else None
        ready: list[dict] = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            if item.get("state") != "update_available":
                continue
            if item.get("enabled") is not True:
                continue
            if item.get("installed") is False:
                continue
            ready.append(item)
        if items:
            return ready
        if (getattr(status, "state", "") == "update_available"
                and getattr(status, "update_available", False)
                and getattr(status, "can_update", True)):
            return [{}]
        return []

    def _apply_status(self, status) -> None:
        if status is None:
            return
        self._status = status
        text = format_channel_status_row("plugin", status)
        self.status_label.setText(text)
        self.status_label.setToolTip(text)
        self._update_buttons()

    def _update_buttons(self) -> None:
        busy = self._channels_busy or self._channel_action_busy
        self.check_button.setEnabled(not busy)
        self.update_button.setEnabled(
            not busy and bool(self._plugin_update_ready_items()))

    def _set_channels_busy(self, busy: bool, text: str = "") -> None:
        self._channels_busy = bool(busy)
        if text:
            self.action_label.setText(text)
        if busy:
            self.progress_bar.setRange(0, 0)
            self.progress_bar.show()
        else:
            self.progress_bar.hide()
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(0)
        self._update_buttons()

    def _set_channel_action_busy(self, busy: bool, text: str = "") -> None:
        self._channel_action_busy = bool(busy)
        if text:
            self.action_label.setText(text)
        if busy:
            self.progress_bar.setRange(0, 0)
            self.progress_bar.show()
        else:
            self.progress_bar.hide()
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(0)
        self._update_buttons()

    def check_plugin_updates(self) -> None:
        if self._channels_busy or self._channel_action_busy:
            return
        self._set_channels_busy(True, "正在检查插件更新…")
        try:
            manager = self.update_manager()
        except Exception as exc:  # noqa: BLE001
            self._on_finished(exc)
            return

        def worker() -> None:
            try:
                result = manager.check("plugin", force=True)
            except Exception as exc:  # noqa: BLE001
                logging.exception("设置页检查插件更新失败")
                result = exc
            _safe_emit(self, "finished", result)

        threading.Thread(target=worker, daemon=True,
                         name="pet-settings-plugin-update-check").start()

    def _on_finished(self, result) -> None:
        self._channels_busy = False
        self.progress_bar.hide()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        if isinstance(result, Exception) or result is None:
            reason = str(result) if result else "未知错误"
            self.action_label.setText(f"检查插件更新失败：{reason}")
            self._update_buttons()
            return
        status = self._normalize_status(result)
        if status is None:
            self.action_label.setText("检查插件更新失败：返回了无法识别的状态")
            self._update_buttons()
            return
        self._apply_status(status)
        self.action_label.setText("已检查插件更新。")
        self._update_buttons()

    def choose_and_update_plugin(self) -> bool:
        if self._channels_busy or self._channel_action_busy:
            return False
        ready = self._plugin_update_ready_items()
        if not ready:
            self.action_label.setText("没有可更新的插件（仅已安装并启用的插件支持更新）。")
            return False
        remote_item = next(
            (item for item in ready if str(item.get("package_url") or "").strip()),
            None,
        )
        if remote_item is not None:
            return self.update_plugin_from_item(remote_item)
        package_path = ""
        for item in ready:
            for key in ("package_path", "archive_path", "path", "file"):
                candidate = str(item.get(key) or "").strip()
                if candidate:
                    package_path = candidate
                    break
            if package_path:
                break
        if not package_path:
            package_path = str(self._plugin_package_path or "").strip()
        if not package_path:
            selected, _filter = QFileDialog.getOpenFileName(
                self, "选择插件更新包", "", "插件包 (*.zip);;所有文件 (*)")
            package_path = str(selected or "").strip()
        if not package_path:
            self.action_label.setText("已取消选择插件更新包。")
            return False
        return self.update_plugin_package(package_path)

    def update_plugin_from_item(self, item: dict) -> bool:
        if self._channels_busy or self._channel_action_busy:
            return False
        if not isinstance(item, dict) or not str(item.get("package_url") or "").strip():
            self.action_label.setText("插件索引没有提供更新包下载地址。")
            return False
        self._set_channel_action_busy(True, "正在下载并更新插件…")
        try:
            manager = self.update_manager()
        except Exception as exc:  # noqa: BLE001
            self._on_action_finished(exc)
            return False

        def worker() -> None:
            try:
                updater_fn = getattr(manager, "update_plugin_from_item", None)
                if not callable(updater_fn):
                    raise RuntimeError("当前更新管理器不支持远程插件更新")
                result = updater_fn(item)
                if isinstance(result, dict):
                    outcome = {"channel": "plugin", "results": [result], "ok": True}
                else:
                    outcome = {"channel": "plugin",
                               "results": [{"message": str(result or "")}], "ok": True}
            except Exception as exc:  # noqa: BLE001
                logging.exception("设置页远程更新插件失败")
                outcome = exc
            _safe_emit(self, "action_finished", outcome)

        threading.Thread(target=worker, daemon=True,
                         name="pet-settings-update-plugin").start()
        return True

    def update_plugin_package(self, package_path: str) -> bool:
        if self._channels_busy or self._channel_action_busy:
            return False
        path = str(package_path or "").strip()
        if not path:
            self.action_label.setText("未选择插件更新包。")
            return False
        self._set_channel_action_busy(True, "正在更新插件…")
        try:
            manager = self.update_manager()
        except Exception as exc:  # noqa: BLE001
            self._on_action_finished(exc)
            return False

        def worker() -> None:
            try:
                result = manager.update_plugin(path)
                if isinstance(result, dict):
                    outcome = {"channel": "plugin", "results": [result], "ok": True}
                else:
                    outcome = {"channel": "plugin",
                               "results": [{"message": str(result or "")}], "ok": True}
            except Exception as exc:  # noqa: BLE001
                logging.exception("设置页更新插件失败")
                outcome = exc
            _safe_emit(self, "action_finished", outcome)

        threading.Thread(target=worker, daemon=True,
                         name="pet-settings-update-plugin").start()
        return True

    def _on_progress(self, payload) -> None:
        progress = None
        message = ""
        if isinstance(payload, dict):
            message = str(payload.get("message") or "").strip()
            progress = payload.get("progress", payload.get("percent"))
        elif isinstance(payload, (int, float)):
            progress = payload
        if message:
            self.action_label.setText(message)
        if isinstance(progress, (int, float)):
            value = float(progress)
            if 0.0 <= value <= 1.0:
                value *= 100.0
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(max(0, min(100, int(round(value)))))
            self.progress_bar.show()

    def _on_action_finished(self, result) -> None:
        self._channel_action_busy = False
        self.progress_bar.hide()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        if isinstance(result, Exception) or result is None:
            reason = str(result) if result else "未知错误"
            self.action_label.setText(f"更新失败：{reason}")
            self._update_buttons()
            return
        channel = ""
        results = []
        if isinstance(result, dict):
            channel = str(result.get("channel") or "")
            raw_results = result.get("results")
            results = list(raw_results) if isinstance(raw_results, list) else [result]
        elif isinstance(result, list):
            results = list(result)
        messages = []
        failed = False
        for item in results:
            if isinstance(item, dict):
                if (item.get("ok") is False or item.get("status") == "error"
                        or item.get("state") == "error"):
                    failed = True
                message = str(item.get("message") or "").strip()
                if message:
                    messages.append(message)
            elif item is not None:
                messages.append(str(item))
        summary = "；".join(messages) or "更新完成。"
        self.action_label.setText(summary)
        if channel == "plugin" and not failed:
            host = getattr(self, "plugin_host", None)
            reload_fn = getattr(host, "reload", None)
            if callable(reload_fn):
                try:
                    reload_fn()
                except Exception:  # noqa: BLE001 - 插件重载失败不影响结果展示
                    logging.exception("插件更新后重载失败")
        if channel:
            status = updater.UpdateChannelStatus(
                channel="plugin",
                state="error" if failed else "up_to_date",
                message=summary,
                error=summary if failed else "",
            )
            self._apply_status(status)
        if channel == "plugin" and not failed:
            self.plugins_changed.emit()
        self._update_buttons()
