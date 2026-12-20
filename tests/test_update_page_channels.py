# -*- coding: utf-8 -*-
"""更新页（应用单通道）状态与操作 UI 回归（注入 manager/fetcher 不联网）。"""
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


class _FakeManager:
    def __init__(self):
        self.app_status = updater.UpdateChannelStatus(
            channel="app",
            state="up_to_date",
            message="已是最新版本（v0.1.0）",
            current_version=updater.APP_VERSION,
            latest_version=updater.APP_VERSION,
        )
        self.check_calls = []

    def cached_status(self, channel):
        return None

    def check(self, channel, *, force=False, **kwargs):
        self.check_calls.append((channel, bool(force)))
        return self.app_status


def test_update_page_only_has_app_channel_and_controls(tmp_path):
    page = UpdatePage(Config(tmp_path), include_chat=False, manager=_FakeManager())
    try:
        assert list(page.channel_labels) == ["app"]
        row = page.channel_labels["app"]
        assert row.objectName() == "updateChannelRow_app"
        assert "尚未检查" in row.text()
        assert page.findChild(type(page.check_app_channel_button),
                              "checkAppChannelButton") is not None
        assert page.check_app_channel_button.text() == "检查应用更新"
        assert page.findChild(type(page.check_app_channel_button),
                              "checkAllChannelsButton") is None
        assert page.findChild(type(page.check_app_channel_button),
                              "updatePluginButton") is None
        assert not hasattr(page, "update_plugin_button")
        assert not hasattr(page, "choose_and_update_plugin")
        assert not hasattr(page, "update_plugin_package")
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


def test_update_page_check_app_channel_updates_row_only(tmp_path):
    app = _qapp()
    manager = _FakeManager()
    page = UpdatePage(Config(tmp_path), include_chat=False, manager=manager)
    finished = []
    page.channels_finished.connect(finished.append)
    try:
        page.check_app_channel()
        assert _wait_until(app, lambda: bool(finished) and not page._channels_busy)
        assert manager.check_calls == [("app", True)]
        assert "应用更新" in page.channel_labels["app"].text()
        assert "已是最新" in page.channel_labels["app"].text()
        assert "已检查应用更新" in page.channels_action_label.text()
        assert page.check_app_channel_button.isEnabled() is True
    finally:
        page.close()


def test_update_page_cached_app_status_and_plugin_cache_ignored(tmp_path):
    manager = _FakeManager()
    calls = []

    def cached(channel):
        calls.append(channel)
        if channel == "app":
            return updater.UpdateChannelStatus(
                channel="app", state="up_to_date", message="缓存的应用状态")
        return updater.UpdateChannelStatus(
            channel="plugin", state="up_to_date", message="不该显示的插件状态")

    manager.cached_status = cached
    page = UpdatePage(Config(tmp_path), include_chat=False, manager=manager)
    try:
        assert calls == ["app"]
        assert "缓存的应用状态" in page.channel_labels["app"].text()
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
