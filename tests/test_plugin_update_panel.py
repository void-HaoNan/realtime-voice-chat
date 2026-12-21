# -*- coding: utf-8 -*-
"""插件更新源弹窗与更新面板：索引地址保存、检查/更新/重载、缓存读取不联网。"""
from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton  # noqa: E402

from pet import updater  # noqa: E402
from pet.config import Config  # noqa: E402
from pet.plugin_update_panel import (  # noqa: E402
    PluginUpdatePanel,
    PluginUpdatesDialog,
    build_plugin_update_manager,
    cached_plugin_status,
    normalize_plugin_status,
    ready_update_items,
    update_items_by_plugin,
)
from pet.settings_widgets import SettingRow  # noqa: E402


def _qapp():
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
    def __init__(self, status=None, cached=None):
        self.status = status if status is not None else _plugin_status()
        self.cached = cached
        self.cached_channels = []
        self.check_calls = []
        self.plugin_updates = []
        self.plugin_item_updates = []

    def cached_status(self, channel):
        self.cached_channels.append(channel)
        return self.cached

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
        assert panel.check_button.text() == "立即检查更新"
        assert panel.check_button.autoDefault() is False
        assert panel.update_button.objectName() == "updatePluginButton"
        assert panel.update_button.autoDefault() is False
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


def test_updates_dialog_index_url_save_and_clear(tmp_path):
    app = _qapp()
    config = Config(tmp_path / "cfg")
    dialog = PluginUpdatesDialog(None, config, _FakeHost(), manager=_FakeManager())
    changed = []
    dialog.changed.connect(lambda: changed.append(1))
    try:
        assert dialog.windowTitle() == "插件更新源"
        assert dialog.objectName() == "pluginUpdatesDialog"
        assert dialog.close_button.objectName() == "pluginUpdatesCloseButton"
        edit = dialog.findChild(QLineEdit, "pluginUpdateIndexEdit")
        assert edit is dialog.index_edit
        assert dialog.findChild(
            SettingRow, "settingRow_plugin_update_index_url") is not None
        check = dialog.findChild(QPushButton, "checkPluginUpdateButton")
        assert check is not None and check.text() == "立即检查更新"
        texts = [lbl.text() for lbl in dialog.findChildren(QLabel)]
        assert any("Ed25519" in text for text in texts)
        assert edit.text() == ""
        assert dialog.index_status_label.isHidden() is True

        edit.setText("https://example.invalid/plugin-index.json")
        edit.editingFinished.emit()
        app.processEvents()
        assert config.get("plugin_update_index_url") == "https://example.invalid/plugin-index.json"
        assert dialog.index_status_label.text() == "已保存更新源。"
        assert dialog.index_status_label.isHidden() is False
        assert changed
        assert Config(tmp_path / "cfg").get(
            "plugin_update_index_url") == "https://example.invalid/plugin-index.json"

        edit.setText("")
        edit.editingFinished.emit()
        app.processEvents()
        assert config.get("plugin_update_index_url") == ""
        assert dialog.index_status_label.text() == "已保存更新源。"
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()


def test_updates_dialog_index_save_failure_reports_message(tmp_path):
    app = _qapp()

    class _BrokenConfig(Config):
        def save(self):
            raise RuntimeError("disk full")

    config = _BrokenConfig(tmp_path / "cfg")
    dialog = PluginUpdatesDialog(None, config, _FakeHost(), manager=_FakeManager())
    try:
        dialog.index_edit.setText("https://example.invalid/index.json")
        assert dialog._save_index_url() is False
        app.processEvents()
        assert dialog.index_status_label.text() == "保存更新源失败。"
        assert dialog.index_status_label.isHidden() is False
        assert dialog.index_edit.text() == "https://example.invalid/index.json"
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()

    dialog2 = PluginUpdatesDialog(None, None, None, manager=_FakeManager())
    try:
        dialog2.index_edit.setText("https://example.invalid/x.json")
        assert dialog2._save_index_url() is False
        assert dialog2.index_status_label.text() == "保存更新源失败。"
    finally:
        dialog2.close()
        dialog2.deleteLater()
        app.processEvents()


def test_updates_dialog_check_emits_changed_and_updates_status(tmp_path):
    app = _qapp()
    manager = _FakeManager()
    dialog = PluginUpdatesDialog(
        None, Config(tmp_path / "cfg"), _FakeHost(), manager=manager)
    changed = []
    dialog.changed.connect(lambda: changed.append(1))
    try:
        dialog.panel.check_plugin_updates()
        assert _wait_until(app, lambda: bool(changed) and not dialog.panel._channels_busy)
        assert manager.check_calls == [("plugin", True)]
        assert "2.0.0" in dialog.panel.status_label.text()
        assert dialog.panel.update_button.isEnabled() is True
        assert changed
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()


def test_updates_dialog_auto_update_item_runs_on_show(tmp_path):
    app = _qapp()
    item = {
        "plugin_id": "dsh-pet-live",
        "state": "update_available",
        "enabled": True,
        "installed": True,
        "latest_version": "2.0.0",
        "package_url": "https://example.invalid/dsh-pet-live-2.0.0.zip",
        "package_sha256": "00" * 32,
    }
    manager = _FakeManager()
    host = _FakeHost()
    dialog = PluginUpdatesDialog(
        None, Config(tmp_path / "cfg"), host, manager=manager, auto_update_item=item)
    changed = []
    dialog.changed.connect(lambda: changed.append(1))
    try:
        dialog.show()
        app.processEvents()
        assert _wait_until(app, lambda: bool(manager.plugin_item_updates))
        assert manager.plugin_item_updates[0]["package_url"].endswith(
            "dsh-pet-live-2.0.0.zip")
        assert _wait_until(app, lambda: host.reloads == 1)
        assert "已更新到 v2.0.0" in dialog.panel.action_label.text()
        assert changed
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()


def test_cached_plugin_status_reads_cache_without_network(tmp_path):
    manager = _FakeManager(cached=_plugin_status())
    status = cached_plugin_status(Config(tmp_path / "cfg"), manager=manager)
    assert status is not None
    assert status.channel == "plugin"
    assert manager.cached_channels == ["plugin"]
    assert manager.check_calls == []
    assert update_items_by_plugin(status)["dsh-pet-live"]["latest_version"] == "2.0.0"

    class _Broken:
        def cached_status(self, channel):
            raise RuntimeError("corrupt")

        def check(self, *args, **kwargs):
            raise AssertionError("不应联网检查")

    assert cached_plugin_status(Config(tmp_path / "cfg2"), manager=_Broken()) is None
    assert cached_plugin_status(
        Config(tmp_path / "cfg3"), manager=_FakeManager(cached=None)) is None

    class _NoCache:
        pass

    assert cached_plugin_status(Config(tmp_path / "cfg4"), manager=_NoCache()) is None
    built = build_plugin_update_manager(Config(tmp_path / "cfg5"))
    assert built.require_plugin_signature is True
    assert callable(built.cached_status)


def test_ready_update_items_and_update_items_by_plugin_filter_rules():
    status = _plugin_status(plugin_items=[
        {"plugin_id": "a", "state": "update_available", "enabled": True,
         "installed": True, "latest_version": "2.0.0"},
        {"plugin_id": "b", "state": "update_available", "enabled": False,
         "installed": True},
        {"plugin_id": "c", "state": "update_available", "enabled": True,
         "installed": False},
        {"plugin_id": "d", "state": "up_to_date", "enabled": True, "installed": True},
    ])
    items = ready_update_items(status)
    assert [item["plugin_id"] for item in items] == ["a"]
    mapping = update_items_by_plugin(status)
    assert set(mapping) == {"a"}
    assert mapping["a"]["latest_version"] == "2.0.0"

    fallback = updater.UpdateChannelStatus(
        channel="plugin", state="update_available", update_available=True,
        can_update=True, details={"items": []})
    assert ready_update_items(fallback) == [{}]
    assert update_items_by_plugin(fallback) == {}
    assert ready_update_items(None) == []

    as_dict = {
        "channel": "plugin",
        "state": "update_available",
        "update_available": True,
        "can_update": True,
        "details": {"items": [{
            "plugin_id": "a", "state": "update_available",
            "enabled": True, "installed": True, "latest_version": "3.0.0",
        }]},
    }
    assert normalize_plugin_status(as_dict) is not None
    assert [item["plugin_id"] for item in ready_update_items(as_dict)] == ["a"]
    assert update_items_by_plugin(as_dict)["a"]["latest_version"] == "3.0.0"
    assert normalize_plugin_status(None) is None
