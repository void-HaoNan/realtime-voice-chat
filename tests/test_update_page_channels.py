# -*- coding: utf-8 -*-
"""更新页三通道（应用/服务包/插件）状态与操作 UI 回归（注入 manager/fetcher 不联网）。"""
from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from pet import updater  # noqa: E402
from pet.config import Config  # noqa: E402
from pet.update_settings import UpdatePage, format_channel_status_row  # noqa: E402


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


def _statuses(*, plugin_items=None, service_items=None):
    return {
        "app": updater.UpdateChannelStatus(
            channel="app",
            state="up_to_date",
            message="已是最新版本（v0.1.0）",
            current_version=updater.APP_VERSION,
            latest_version=updater.APP_VERSION,
        ),
        "service_pack": updater.UpdateChannelStatus(
            channel="service_pack",
            state="update_available",
            message="发现服务包「本地识别」新版本 v2.0.0（当前 v1.0.0）",
            current_version="1.0.0",
            latest_version="2.0.0",
            update_available=True,
            can_update=True,
            details={"items": list(service_items if service_items is not None else [{
                "pack_id": "asr-whisper",
                "title": "本地识别",
                "state": "update_available",
                "installed": True,
                "can_update": True,
                "current_version": "1.0.0",
                "latest_version": "2.0.0",
            }])},
        ),
        "plugin": updater.UpdateChannelStatus(
            channel="plugin",
            state="update_available",
            message="发现插件「直播插件」新版本 v2.0.0（当前 v1.0.0）",
            current_version="1.0.0",
            latest_version="2.0.0",
            update_available=True,
            can_update=True,
            details={"items": list(plugin_items if plugin_items is not None else [{
                "plugin_id": "dsh-pet-live",
                "state": "update_available",
                "enabled": True,
                "installed": True,
                "installed_version": "1.0.0",
                "latest_version": "2.0.0",
            }])},
        ),
    }


class _FakeManager:
    def __init__(self, statuses=None, *, on_pack_progress=None):
        self.statuses = dict(statuses or _statuses())
        self.check_all_calls = []
        self.pack_updates = []
        self.plugin_updates = []
        self._on_pack_progress = on_pack_progress

    def cached_status(self, channel):
        return None

    def check_all(self, force=False):
        self.check_all_calls.append(bool(force))
        return dict(self.statuses)

    def update_service_pack(self, pack_id, **kwargs):
        self.pack_updates.append((pack_id, kwargs))
        progress = kwargs.get("progress")
        if callable(progress):
            if self._on_pack_progress is not None:
                self._on_pack_progress(progress)
            else:
                progress({"progress": 0.5, "message": "正在更新服务包…"})
        return {
            "ok": True,
            "status": "updated",
            "version": "2.0.0",
            "message": "服务包「本地识别」已更新到 v2.0.0",
        }

    def update_plugin(self, package_path, **kwargs):
        self.plugin_updates.append((str(package_path), kwargs))
        return {
            "ok": True,
            "status": "updated",
            "version": "2.0.0",
            "message": "插件「直播插件」已更新到 v2.0.0",
        }


def test_update_page_has_three_channel_rows_buttons_and_default_off(tmp_path):
    page = UpdatePage(Config(tmp_path), include_chat=False, manager=_FakeManager())
    try:
        for channel in ("app", "service_pack", "plugin"):
            row = page.channel_labels[channel]
            assert row.objectName() == f"updateChannelRow_{channel}"
            assert "尚未检查" in row.text()
        assert page.findChild(type(page.check_all_button), "checkAllChannelsButton") is not None
        assert page.check_all_button.text() == "检查全部通道"
        assert page.update_service_pack_button.isEnabled() is False
        assert page.update_plugin_button.isEnabled() is False
        assert page.auto_update_checkbox.isChecked() is False
        assert page.findChild(type(page.check_button), "checkUpdateButton") is not None
        assert page.findChild(type(page.install_button), "installUpdateButton") is not None
        assert page.channel_label.text().endswith("stable）")
    finally:
        page.close()


def test_format_channel_status_row_includes_versions_error_and_retry():
    status = updater.UpdateChannelStatus(
        channel="app",
        state="error",
        message="应用更新检查失败：offline",
        current_version="1.0.0",
        latest_version="2.0.0",
        error="offline",
        retry_after=40.0,
    )
    text = format_channel_status_row("app", status)
    assert text.startswith("应用更新：")
    assert "当前 v1.0.0" in text and "可用 v2.0.0" in text
    assert "错误：offline" in text
    assert "40 秒后可重试" in text
    assert "尚未检查" in format_channel_status_row("plugin", None)


def test_update_page_check_all_channels_updates_rows_and_buttons(tmp_path):
    app = _qapp()
    manager = _FakeManager()
    page = UpdatePage(Config(tmp_path), include_chat=False, manager=manager)
    finished = []
    page.channels_finished.connect(finished.append)
    try:
        page.check_all_channels()
        assert _wait_until(app, lambda: bool(finished) and not page._channels_busy)
        assert manager.check_all_calls == [True]
        assert "应用更新" in page.channel_labels["app"].text()
        assert "服务包更新" in page.channel_labels["service_pack"].text()
        assert "2.0.0" in page.channel_labels["service_pack"].text()
        assert "插件更新" in page.channel_labels["plugin"].text()
        assert "2.0.0" in page.channel_labels["plugin"].text()
        assert page.update_service_pack_button.isEnabled() is True
        assert page.update_plugin_button.isEnabled() is True
        assert "已检查全部通道" in page.channels_action_label.text()
    finally:
        page.close()


def test_update_page_buttons_disabled_when_not_installed_or_not_enabled(tmp_path):
    statuses = _statuses(
        service_items=[{
            "pack_id": "asr-whisper", "state": "update_available",
            "installed": False, "can_update": False,
        }],
        plugin_items=[{
            "plugin_id": "dsh-pet-live", "state": "disabled",
            "enabled": False, "installed": True,
        }],
    )
    page = UpdatePage(Config(tmp_path), include_chat=False, manager=_FakeManager(statuses))
    try:
        page._on_channels_finished(statuses)
        assert page.update_service_pack_button.isEnabled() is False
        assert page.update_plugin_button.isEnabled() is False
        assert page.choose_and_update_plugin() is False
        assert "没有可更新的插件" in page.channels_action_label.text()
        assert page.update_service_packs() is False
        assert "没有可更新的服务包" in page.channels_action_label.text()
    finally:
        page.close()


def test_update_page_service_pack_update_calls_manager_and_reports_progress(tmp_path):
    app = _qapp()
    manager = _FakeManager()
    page = UpdatePage(Config(tmp_path), include_chat=False, manager=manager)
    progress = []
    finished = []
    page.channel_progress.connect(progress.append)
    page.channel_action_finished.connect(finished.append)
    try:
        page._on_channels_finished(_statuses())
        assert page.update_service_pack_button.isEnabled() is True
        assert page.update_service_packs() is True
        assert _wait_until(app, lambda: bool(finished) and not page._channel_action_busy)
        assert len(manager.pack_updates) == 1
        pack_id, kwargs = manager.pack_updates[0]
        assert pack_id == "asr-whisper"
        assert kwargs.get("consent") is True
        assert progress and isinstance(progress[0], dict)
        assert "已更新到 v2.0.0" in page.channels_action_label.text()
        assert "服务包更新" in page.channel_labels["service_pack"].text()
        assert page.update_service_pack_button.isEnabled() is False
    finally:
        page.close()


def test_update_page_plugin_update_requires_enabled_and_calls_manager(tmp_path):
    app = _qapp()
    package = tmp_path / "dsh-pet-live-2.0.0.zip"
    package.write_bytes(b"fake")
    statuses = _statuses(plugin_items=[{
        "plugin_id": "dsh-pet-live",
        "state": "update_available",
        "enabled": True,
        "installed": True,
        "installed_version": "1.0.0",
        "latest_version": "2.0.0",
        "package_path": str(package),
    }])
    manager = _FakeManager(statuses)
    page = UpdatePage(Config(tmp_path), include_chat=False, manager=manager)
    finished = []
    page.channel_action_finished.connect(finished.append)
    try:
        page._on_channels_finished(statuses)
        assert page.update_plugin_button.isEnabled() is True
        assert page.choose_and_update_plugin() is True
        assert _wait_until(app, lambda: bool(finished) and not page._channel_action_busy)
        assert manager.plugin_updates and manager.plugin_updates[0][0] == str(package)
        assert "已更新到 v2.0.0" in page.channels_action_label.text()
        assert "插件更新" in page.channel_labels["plugin"].text()
        assert page.update_plugin_button.isEnabled() is False
    finally:
        page.close()


def test_update_page_update_plugin_package_direct(tmp_path):
    app = _qapp()
    manager = _FakeManager(_statuses())
    page = UpdatePage(Config(tmp_path), include_chat=False, manager=manager)
    finished = []
    page.channel_action_finished.connect(finished.append)
    try:
        assert page.update_plugin_package(str(tmp_path / "custom.zip")) is True
        assert _wait_until(app, lambda: bool(finished) and not page._channel_action_busy)
        assert manager.plugin_updates[0][0].endswith("custom.zip")
    finally:
        page.close()


def test_update_page_injected_fetcher_used_without_network(tmp_path):
    calls = []

    def fetcher(timeout=5.0):
        calls.append(timeout)
        return {
            "version": updater.APP_VERSION,
            "channel": "stable",
            "notes": "",
            "html_url": updater.REPO_URL,
            "assets": {},
            "asset_details": {},
        }

    page = UpdatePage(Config(tmp_path), include_chat=False, fetcher=fetcher)
    try:
        manager = page.update_manager()
        status = manager.check("app", force=True)
        assert status.state == "up_to_date"
        assert calls, "注入的 fetcher 必须被使用（不得联网）"
        assert "已是最新" in format_channel_status_row("app", status)
    finally:
        page.close()
