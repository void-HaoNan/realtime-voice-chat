# -*- coding: utf-8 -*-
"""插件更新面板（插件页「更新与签名」区）：检查/更新/重载不联网回归。"""
from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from pet import updater  # noqa: E402
from pet.config import Config  # noqa: E402
from pet.plugin_update_panel import PluginUpdatePanel  # noqa: E402


def _qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module", autouse=True)
def _ensure_qapp():
    app = _qapp()
    yield app
    app.processEvents()


def _wait_until(app, predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def _plugin_status(*, plugin_items=None, state="update_available", can_update=True):
    return updater.UpdateChannelStatus(
        channel="plugin",
        state=state,
        message="发现插件「直播插件」新版本 v2.0.0（当前 v1.0.0）",
        current_version="1.0.0",
        latest_version="2.0.0",
        update_available=(state == "update_available"),
        can_update=can_update,
        details={"items": list(plugin_items if plugin_items is not None else [{
            "plugin_id": "dsh-pet-live",
            "state": "update_available",
            "enabled": True,
            "installed": True,
            "installed_version": "1.0.0",
            "latest_version": "2.0.0",
        }])},
    )


class _FakeManager:
    def __init__(self, status=None):
        self.status = status if status is not None else _plugin_status()
        self.check_calls = []
        self.plugin_updates = []
        self.plugin_item_updates = []

    def cached_status(self, channel):
        return None

    def check(self, channel, *, force=False, **kwargs):
        self.check_calls.append((channel, bool(force)))
        return self.status

    def update_plugin(self, package_path, **kwargs):
        self.plugin_updates.append((str(package_path), kwargs))
        return {
            "ok": True,
            "status": "updated",
            "version": "2.0.0",
            "message": "插件「直播插件」已更新到 v2.0.0",
        }

    def update_plugin_from_item(self, item):
        self.plugin_item_updates.append(dict(item))
        return {
            "ok": True,
            "status": "updated",
            "version": "2.0.0",
            "message": "插件「直播插件」已更新到 v2.0.0",
        }


class _FakeHost:
    plugins_dir = ""
    state_path = ""

    def __init__(self):
        self.reloads = 0

    def reload(self):
        self.reloads += 1
        return []


def test_panel_initial_state_and_check_enables_update_button(tmp_path):
    app = _qapp()
    manager = _FakeManager()
    host = _FakeHost()
    panel = PluginUpdatePanel(
        Config(tmp_path / "cfg"), plugin_host=host, manager=manager)
    finished = []
    panel.finished.connect(finished.append)
    try:
        assert panel.status_label.objectName() == "updateChannelRow_plugin"
        assert "尚未检查" in panel.status_label.text()
        assert panel.check_button.objectName() == "checkPluginUpdateButton"
        assert panel.check_button.text() == "检查插件更新"
        assert panel.update_button.objectName() == "updatePluginButton"
        assert panel.update_button.isEnabled() is False
        assert panel.progress_bar.objectName() == "pluginUpdateProgress"
        assert panel.action_label.objectName() == "pluginUpdateActionStatus"

        panel.check_plugin_updates()
        assert _wait_until(app, lambda: bool(finished) and not panel._channels_busy)
        assert manager.check_calls == [("plugin", True)]
        assert "插件更新" in panel.status_label.text()
        assert "2.0.0" in panel.status_label.text()
        assert panel.update_button.isEnabled() is True
        assert "已检查插件更新" in panel.action_label.text()
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_panel_plugin_update_requires_enabled_and_calls_manager(tmp_path):
    app = _qapp()
    status = _plugin_status(plugin_items=[{
        "plugin_id": "dsh-pet-live", "state": "disabled",
        "enabled": False, "installed": True,
    }])
    panel = PluginUpdatePanel(
        Config(tmp_path / "cfg"), manager=_FakeManager(status))
    try:
        panel._apply_status(status)
        assert panel.update_button.isEnabled() is False
        assert panel.choose_and_update_plugin() is False
        assert "没有可更新的插件" in panel.action_label.text()
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_panel_local_package_update_reloads_host_and_emits_plugins_changed(tmp_path):
    app = _qapp()
    package = tmp_path / "dsh-pet-live-2.0.0.zip"
    package.write_bytes(b"fake")
    status = _plugin_status(plugin_items=[{
        "plugin_id": "dsh-pet-live",
        "state": "update_available",
        "enabled": True,
        "installed": True,
        "installed_version": "1.0.0",
        "latest_version": "2.0.0",
        "package_path": str(package),
    }])
    manager = _FakeManager(status)
    host = _FakeHost()
    panel = PluginUpdatePanel(
        Config(tmp_path / "cfg"), plugin_host=host, manager=manager)
    finished = []
    changed = []
    panel.action_finished.connect(finished.append)
    panel.plugins_changed.connect(lambda: changed.append(1))
    try:
        panel._apply_status(status)
        assert panel.update_button.isEnabled() is True
        assert panel.choose_and_update_plugin() is True
        assert _wait_until(app, lambda: bool(finished) and not panel._channel_action_busy)
        assert manager.plugin_updates and manager.plugin_updates[0][0] == str(package)
        assert host.reloads == 1
        assert changed == [1]
        assert "已更新到 v2.0.0" in panel.action_label.text()
        assert panel.update_button.isEnabled() is False
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_panel_remote_item_update_uses_package_url(tmp_path):
    app = _qapp()
    item = {
        "plugin_id": "dsh-pet-live",
        "state": "update_available",
        "enabled": True,
        "installed": True,
        "installed_version": "1.0.0",
        "latest_version": "2.0.0",
        "package_url": "https://example.invalid/dsh-pet-live-2.0.0.zip",
        "package_sha256": "00" * 32,
    }
    status = _plugin_status(plugin_items=[item])
    manager = _FakeManager(status)
    panel = PluginUpdatePanel(Config(tmp_path / "cfg"), manager=manager)
    finished = []
    panel.action_finished.connect(finished.append)
    try:
        panel._apply_status(status)
        assert panel.choose_and_update_plugin() is True
        assert _wait_until(app, lambda: bool(finished) and not panel._channel_action_busy)
        assert manager.plugin_item_updates
        assert manager.plugin_item_updates[0]["package_url"].endswith(
            "dsh-pet-live-2.0.0.zip")
        assert "已更新到 v2.0.0" in panel.action_label.text()
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_panel_check_failure_reports_message(tmp_path):
    app = _qapp()

    class _BrokenManager:
        def cached_status(self, channel):
            return None
        def check(self, channel, *, force=False, **kwargs):
            raise RuntimeError("offline")

    panel = PluginUpdatePanel(
        Config(tmp_path / "cfg"), manager=_BrokenManager())
    finished = []
    panel.finished.connect(finished.append)
    try:
        panel.check_plugin_updates()
        assert _wait_until(app, lambda: bool(finished) and not panel._channels_busy)
        assert "检查插件更新失败" in panel.action_label.text()
        assert "offline" in panel.action_label.text()
        assert panel.update_button.isEnabled() is False
        assert panel.check_button.isEnabled() is True
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()
