# -*- coding: utf-8 -*-
"""插件设置弹窗（pet/plugin_settings_dialog.py）：许可/激活/声明式字段与回退。"""
from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QLabel,
    QLineEdit,
    QPushButton,
)

from pet import plugin_settings_dialog as psd  # noqa: E402
from pet.plugin_settings_dialog import (  # noqa: E402
    PluginActivationDialog,
    PluginSettingsDialog,
    call_run_action,
)
from pet.settings_widgets import (  # noqa: E402
    BrowserSpinBox,
    ModernSelect,
    SettingRow,
    SettingsSection,
    ToggleSwitch,
)


def _qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module", autouse=True)
def _ensure_qapp():
    app = _qapp()
    yield app
    app.processEvents()


def _status(**overrides):
    doc = {
        "id": "dsh-pet-live",
        "name": "DSH Pet Live",
        "version": "1.0.0",
        "description": "直播弹幕与礼物事件接入，按策略筛选后转为外部对话回合。",
        "icon": "assets/icon.png",
        "plugin_dir": "",
        "enabled": True,
        "state": "running",
        "signature_verified": True,
        "features": [{"id": "live_danmaku", "name": "直播弹幕", "desc": "弹幕", "enabled": True}],
        "license": {"trial_days": 7, "trial_seconds": 30, "edition": "buyout",
                    "includes_updates": "all"},
        "diagnostics": [],
    }
    doc.update(overrides)
    return doc


def _license(state, **extra):
    doc = {
        "not_started": {"state": "not_started", "allowed": False, "trial_seconds": 30,
                        "remaining_seconds": 0.0, "message": "未开始",
                        "purchase_prompt": "请购买", "contact": "联系作者"},
        "trial": {"state": "trial", "allowed": True, "trial_seconds": 30,
                  "remaining_seconds": 25.0, "message": "试用中",
                  "purchase_prompt": "请购买", "contact": "联系作者"},
        "expired": {"state": "expired", "allowed": False, "trial_seconds": 30,
                    "remaining_seconds": 0.0,
                    "purchase_prompt": "试用已到期，请购买", "contact": "微信/QQ 联系作者"},
        "licensed": {"state": "licensed", "allowed": True, "trial_seconds": 30,
                     "remaining_seconds": 0.0, "edition": "buyout",
                     "includes_updates": "all", "license_id": "TEST-001",
                     "message": "已激活"},
    }[state]
    doc.update(extra)
    return dict(doc)


class _FakeHost:
    plugins_dir = ""
    state_path = ""

    def __init__(self, status=None, domains=None, runtime=None):
        self.plugin_status_doc = dict(status or _status())
        self.domains = list(domains or [])
        self.runtime = runtime
        self.runtime_calls = 0

    def status(self):
        return {"plugins": [dict(self.plugin_status_doc)]}

    def plugin_status(self, plugin_id):
        if plugin_id == self.plugin_status_doc.get("id"):
            return dict(self.plugin_status_doc)
        return None

    def settings_domains(self):
        return list(self.domains)

    def plugin_runtime_status(self, plugin_id):
        self.runtime_calls += 1
        if isinstance(self.runtime, dict):
            return dict(self.runtime)
        return self.runtime


class _Domain:
    id = "live"
    title = "直播弹幕"
    order = 55
    feature_id = "live_danmaku"
    plugin_id = "dsh-pet-live"
    keywords = ("直播",)

    def __init__(self, groups=None, data=None, statuses=None, *, action_result=None,
                 action_handler=None):
        self.groups = groups if groups is not None else [{
            "id": "main", "title": "基本设置", "fields": (
                {"key": "enabled", "label": "启用直播弹幕", "type": "bool",
                 "default": True, "hint": "总开关"},
                {"key": "mode", "label": "平台", "type": "choice",
                 "choices": (("a", "B站"), ("b", "抖音")), "default": "a"},
                {"key": "room", "label": "直播间号", "type": "text",
                 "default": "100", "hint": "房间号"},
                {"key": "delay", "label": "延迟", "type": "int",
                 "min": 0, "max": 5000, "default": 2000},
                {"key": "probe", "label": "扫码登录", "type": "action",
                 "button_text": "扫码", "hint": "测试动作"},
            ),
        }]
        self.data = dict(data if data is not None else {
            "enabled": True, "mode": "a", "room": "100", "delay": 2000})
        self.statuses = dict(statuses if statuses is not None else {"probe": "未登录"})
        self.applied = []
        self.actions = []
        self.fail_apply = None
        self.reject_apply = None
        self.action_result = action_result
        self.action_handler = action_handler

    def field_groups(self):
        return self.groups

    def values(self):
        return dict(self.data)

    def apply(self, values):
        if self.fail_apply:
            raise RuntimeError(self.fail_apply)
        if self.reject_apply:
            return {"ok": False, "message": self.reject_apply}
        self.applied.append(dict(values))
        self.data.update(values)
        return dict(self.data)

    def run_action(self, key, *, parent=None, value=None):
        self.actions.append((key, value))
        if self.action_handler is not None:
            return self.action_handler(key, value)
        if self.action_result is not None:
            return dict(self.action_result)
        return {"ok": True, "message": f"已执行 {key}"}

    def action_status(self):
        return dict(self.statuses)


def _dispose(*widgets):
    app = _qapp()
    for widget in widgets:
        widget.close()
        widget.deleteLater()
    app.processEvents()


def test_dialog_header_license_not_started_and_start_trial():
    app = _qapp()
    host = _FakeHost(runtime={"license": _license("not_started")})

    def handler(key, value):
        if key == "start_trial":
            host.runtime = {"license": _license("trial")}
            return {"ok": True, "message": "已开始试用"}
        return {"ok": False, "message": "未知操作"}

    domain = _Domain(action_handler=handler)
    host.domains = [domain]
    dlg = PluginSettingsDialog(None, None, host, "dsh-pet-live")
    try:
        assert dlg.windowTitle() == "插件设置 · DSH Pet Live"
        assert dlg.findChild(QLabel, "pluginSettingsTitle").text() == "DSH Pet Live"
        assert dlg.signature_badge.text() == "已验签"
        assert dlg.signature_badge.property("badge") is True
        assert dlg.signature_badge.property("tone") == "ok"
        assert dlg.state_badge.text() == "运行中"
        assert dlg.state_badge.property("tone") == "ok"
        assert dlg.license_card.objectName() == "pluginLicenseCard"
        assert dlg.license_badge.text() == "未开始试用"
        assert dlg.license_badge.property("tone") == "muted"
        assert dlg.license_detail.text() == "可免费试用 30 秒"
        assert dlg.trial_button is not None
        assert dlg.trial_button.text() == "开始 30 秒试用"
        assert dlg.trial_button.objectName() == "pluginTrialButton"
        assert dlg.activate_button is None
        assert dlg.findChild(SettingRow, "settingRow_plugin/dsh-pet-live/0/enabled") is not None
        assert dlg.message_label.isHidden() is True

        dlg.trial_button.click()
        app.processEvents()
        assert domain.actions == [("start_trial", None)]
        assert dlg.license["state"] == "trial"
        assert dlg.license_badge.text() == "试用中 · 00:25"
        assert "试用中 · 剩余 00:25" in dlg.license_detail.text()
        assert "30 秒 全功能试用" in dlg.license_detail.text()
        assert dlg.trial_button is None
        assert dlg.activate_button is not None
        assert dlg.activate_button.text() == "输入激活码…"
        assert dlg.message_label.text() == "已开始试用"
        assert dlg.message_label.isHidden() is False
    finally:
        _dispose(dlg)


def test_dialog_license_counts_down_and_expires_then_shows_activation():
    app = _qapp()
    host = _FakeHost(runtime={"license": _license("trial", remaining_seconds=25.0)})
    host.domains = [_Domain()]
    dlg = PluginSettingsDialog(None, None, host, "dsh-pet-live")
    try:
        assert dlg.license_badge.text() == "试用中 · 00:25"
        dlg._license_t0 = time.monotonic() - 10
        dlg._on_tick()
        assert dlg.license_badge.text() == "试用中 · 00:15"
        assert "剩余 00:15" in dlg.license_detail.text()
        host.runtime = {"license": _license("expired")}
        dlg._license_t0 = time.monotonic() - 100
        dlg._on_tick()
        assert dlg.license["state"] == "expired"
        assert dlg.license_badge.text() == "试用已到期"
        assert dlg.license_badge.property("tone") == "error"
        assert dlg.trial_button is None
        assert dlg.activate_button is not None
        assert "试用已到期，请购买" in dlg.license_detail.text()
        assert "联系作者" in dlg.license_detail.text()
        assert dlg._timer.isActive() is False
    finally:
        _dispose(dlg)

    host2 = _FakeHost(runtime={"license": _license("expired")})
    host2.domains = [_Domain()]
    dlg2 = PluginSettingsDialog(None, None, host2, "dsh-pet-live")
    try:
        assert dlg2.activate_button is not None and dlg2.trial_button is None
        host2.runtime = {"license": _license("licensed")}
        dlg2.refresh_state()
        assert dlg2.license_badge.text() == "已激活 · 买断版"
        assert dlg2.license_badge.property("tone") == "ok"
        assert "buyout" in dlg2.license_detail.text()
        assert "TEST-001" in dlg2.license_detail.text()
        assert dlg2.activate_button is None and dlg2.trial_button is None
    finally:
        _dispose(dlg2)


def test_dialog_trial_countdown_ticks_do_not_double_decay(monkeypatch):
    app = _qapp()
    fake = {"now": 1000.0}
    monkeypatch.setattr(psd.time, "monotonic", lambda: fake["now"])
    host = _FakeHost(runtime={"license": _license("trial", remaining_seconds=25.0)})
    host.domains = [_Domain()]
    dlg = PluginSettingsDialog(None, None, host, "dsh-pet-live")
    try:
        assert dlg.license_badge.text() == "试用中 · 00:25"
        fake["now"] += 0.5
        dlg._on_tick()
        assert dlg.license_badge.text() == "试用中 · 00:24"
        assert dlg.license["remaining_seconds"] == pytest.approx(24.5)
        fake["now"] += 0.5
        dlg._on_tick()
        assert dlg.license_badge.text() == "试用中 · 00:24"
        assert dlg.license["remaining_seconds"] == pytest.approx(24.0)
        assert dlg.license["remaining_seconds"] != pytest.approx(23.5)
    finally:
        _dispose(dlg)


def test_activation_dialog_validation_retry_and_accept():
    app = _qapp()
    calls = []

    def submit(code):
        calls.append(code)
        if code == "DSHL1.bad":
            return {"ok": False, "message": "激活码无效：签名校验失败"}
        if code == "DSHL1.good":
            return {"ok": True, "message": "已激活 · 买断授权"}
        raise RuntimeError("boom")

    dlg = PluginActivationDialog(
        None, "DSH Pet Live",
        {"purchase_prompt": "试用已到期，请购买", "contact": "联系作者"}, submit)
    try:
        assert dlg.windowTitle() == "激活 DSH Pet Live"
        assert dlg.findChild(QLineEdit, "pluginActivationInput") is dlg.input
        assert dlg.confirm_button.objectName() == "pluginActivationConfirm"
        assert dlg.cancel_button.objectName() == "pluginActivationCancel"
        assert dlg.confirm_button.isEnabled() is False
        assert dlg.error_label.isHidden() is True
        texts = [lbl.text() for lbl in dlg.findChildren(QLabel)]
        assert any("试用已到期，请购买" in text and "联系作者" in text for text in texts)

        dlg.input.setText("DSHL1.bad")
        assert dlg.confirm_button.isEnabled() is True
        dlg.confirm_button.click()
        app.processEvents()
        assert calls == ["DSHL1.bad"]
        assert dlg.error_label.isHidden() is False
        assert dlg.error_label.text() == "激活码无效：签名校验失败"
        assert dlg.result() != QDialog.DialogCode.Accepted

        dlg.input.setText("DSHL1.boom")
        assert dlg.error_label.isHidden() is True
        dlg.confirm_button.click()
        app.processEvents()
        assert "操作失败" in dlg.error_label.text()
        assert "boom" in dlg.error_label.text()
        assert dlg.result() != QDialog.DialogCode.Accepted

        dlg.input.setText("DSHL1.good")
        dlg.confirm_button.click()
        app.processEvents()
        assert calls[-1] == "DSHL1.good"
        assert dlg.result() == QDialog.DialogCode.Accepted
    finally:
        _dispose(dlg)

    dlg2 = PluginActivationDialog(None, "DSH Pet Live", {}, submit)
    try:
        assert dlg2.confirm_button.isEnabled() is False
        dlg2.input.setText("   ")
        assert dlg2.confirm_button.isEnabled() is False
        assert dlg2.submit_code() is False
        assert dlg2.error_label.text() == "请输入激活码"
    finally:
        _dispose(dlg2)


def test_open_activation_passes_code_and_refreshes_state(monkeypatch):
    app = _qapp()
    host = _FakeHost(runtime={"license": _license("expired")})

    def handler(key, value):
        if key == "activate_license" and value == "DSHL1.good":
            host.runtime = {"license": _license("licensed")}
            return {"ok": True, "message": "已激活 · 买断授权"}
        return {"ok": False, "message": "激活码格式不正确"}

    domain = _Domain(action_handler=handler)
    host.domains = [domain]
    captured = {}

    class _FakeActivationDialog:
        def __init__(self, parent, plugin_name, license_doc, submit):
            captured["parent"] = parent
            captured["plugin_name"] = plugin_name
            captured["license_doc"] = dict(license_doc)
            captured["submit"] = submit
            captured["exec"] = 0

        def exec(self):
            captured["exec"] += 1
            result = captured["submit"](captured.get("code", "DSHL1.good"))
            captured["result"] = result
            return (QDialog.DialogCode.Accepted if result.get("ok")
                    else QDialog.DialogCode.Rejected)

    monkeypatch.setattr(psd, "PluginActivationDialog", _FakeActivationDialog)
    dlg = PluginSettingsDialog(None, None, host, "dsh-pet-live")
    try:
        assert dlg.license["state"] == "expired"
        dlg.activate_button.click()
        app.processEvents()
        assert captured["exec"] == 1
        assert captured["plugin_name"] == "DSH Pet Live"
        assert captured["license_doc"].get("state") == "expired"
        assert domain.actions == [("activate_license", "DSHL1.good")]
        assert dlg.license["state"] == "licensed"
        assert dlg.license_badge.text() == "已激活 · 买断版"
        assert dlg.message_label.text() == "已激活 · 买断授权"
    finally:
        _dispose(dlg)

    host2 = _FakeHost(runtime={"license": _license("expired")})
    domain2 = _Domain(action_handler=handler)
    host2.domains = [domain2]
    captured.clear()
    captured["code"] = "DSHL1.wrong"
    dlg2 = PluginSettingsDialog(None, None, host2, "dsh-pet-live")
    try:
        dlg2.activate_button.click()
        app.processEvents()
        assert captured["result"]["ok"] is False
        assert dlg2.license["state"] == "expired"
        assert dlg2.license_badge.text() == "试用已到期"
        assert "操作失败" not in dlg2.message_label.text()
    finally:
        _dispose(dlg2)


def test_dialog_fields_render_instant_apply_action_reload_and_rollback():
    app = _qapp()
    groups = [
        {"id": "main", "title": "基本设置", "fields": (
            {"key": "enabled", "label": "启用直播弹幕", "type": "bool",
             "default": True, "hint": "总开关"},
            {"key": "mode", "label": "平台", "type": "choice",
             "choices": (("a", "B站"), ("b", "抖音")), "default": "a"},
            {"key": "room", "label": "直播间号", "type": "text",
             "default": "100", "hint": "房间号"},
        )},
        {"id": "more", "title": "高级", "fields": (
            {"key": "delay", "label": "延迟", "type": "int",
             "min": 0, "max": 5000, "default": 2000},
            {"key": "probe", "label": "扫码登录", "type": "action",
             "button_text": "扫码", "hint": "测试动作"},
        )},
    ]

    def handler(key, value):
        assert key == "probe"
        domain.statuses["probe"] = "已登录"
        domain.data["room"] = "999"
        return {"ok": True, "message": "已执行 probe"}

    domain = _Domain(groups=groups, data={
        "enabled": True, "mode": "a", "room": "100", "delay": 2000},
        statuses={"probe": "未登录"}, action_handler=handler)
    host = _FakeHost(runtime=None, domains=[domain])
    dlg = PluginSettingsDialog(None, None, host, "dsh-pet-live")
    try:
        assert dlg.license_card.isHidden() is True
        enabled_row = dlg.findChild(SettingRow, "settingRow_plugin/dsh-pet-live/0/enabled")
        mode_row = dlg.findChild(SettingRow, "settingRow_plugin/dsh-pet-live/0/mode")
        room_row = dlg.findChild(SettingRow, "settingRow_plugin/dsh-pet-live/0/room")
        delay_row = dlg.findChild(SettingRow, "settingRow_plugin/dsh-pet-live/0/delay")
        probe_row = dlg.findChild(SettingRow, "settingRow_plugin/dsh-pet-live/0/probe")
        assert enabled_row is not None and isinstance(enabled_row.control, ToggleSwitch)
        assert mode_row is not None and isinstance(mode_row.control, ModernSelect)
        assert mode_row.control.findData("b") >= 0
        assert room_row is not None and isinstance(room_row.control, QLineEdit)
        assert delay_row is not None and isinstance(delay_row.control, BrowserSpinBox)
        assert probe_row is not None
        button = probe_row.findChild(QPushButton, "pluginActionButton_dsh-pet-live_probe")
        status = probe_row.findChild(QLabel, "pluginActionStatus_dsh-pet-live_probe")
        assert button is not None and button.text() == "扫码"
        assert status is not None and status.text() == "未登录"
        sections = dlg.findChildren(SettingsSection)
        assert len(sections) == 2
        assert any(section_titles(section) for section in sections)

        enabled_row.control.setChecked(False)
        assert domain.applied[-1] == {"enabled": False}
        mode_row.control.setCurrentData("b")
        assert domain.applied[-1] == {"mode": "b"}
        room_row.control.setText("200")
        assert domain.applied[-1] == {"mode": "b"}
        room_row.control.editingFinished.emit()
        assert domain.applied[-1] == {"room": "200"}
        delay_row.control.setValue(1500)
        assert domain.applied[-1] == {"delay": 1500}
        assert domain.data["room"] == "200"
        assert domain.data["delay"] == 1500

        button.click()
        app.processEvents()
        assert domain.actions == [("probe", None)]
        assert dlg.findChild(QLabel, "pluginActionStatus_dsh-pet-live_probe").text() == "已登录"
        assert dlg.findChild(
            SettingRow, "settingRow_plugin/dsh-pet-live/0/room").control is room_row.control
        assert room_row.control.text() == "999"
        assert dlg.message_label.text() == "已执行 probe"

        domain.fail_apply = "disk full"
        enabled_row.control.setChecked(True)
        app.processEvents()
        assert enabled_row.control.isChecked() is False
        assert "保存失败" in dlg.message_label.text()
        assert "disk full" in dlg.message_label.text()

        domain.fail_apply = None
        domain.reject_apply = "nope"
        delay_row.control.setValue(1600)
        assert delay_row.control.value() == 1500
        assert dlg.message_label.text() == "保存失败：nope"

        domain.reject_apply = None
        domain.fail_apply = "disk full"
        mode_row.control.setCurrentData("a")
        app.processEvents()
        assert mode_row.control.currentData() == "b"
        assert "保存失败" in dlg.message_label.text()
        assert "disk full" in dlg.message_label.text()
    finally:
        _dispose(dlg)


def section_titles(section):
    return section.findChild(QLabel, "sectionTitle")


def test_dialog_build_page_fallback_error_and_empty_placeholder():
    app = _qapp()

    class _Fallback:
        id = "custom"
        title = "自定义"
        plugin_id = "dsh-pet-live"

        def build_page(self, dialog=None):
            return QLabel("自定义页面内容")

    host = _FakeHost(runtime=None, domains=[_Fallback()])
    dlg = PluginSettingsDialog(None, None, host, "dsh-pet-live")
    try:
        texts = [lbl.text() for lbl in dlg.findChildren(QLabel)]
        assert "自定义页面内容" in texts
    finally:
        _dispose(dlg)

    class _Broken:
        id = "broken"
        title = "坏页"
        plugin_id = "dsh-pet-live"

        def build_page(self, dialog=None):
            raise RuntimeError("boom")

    host2 = _FakeHost(runtime=None, domains=[_Broken()])
    dlg2 = PluginSettingsDialog(None, None, host2, "dsh-pet-live")
    try:
        texts = [lbl.text() for lbl in dlg2.findChildren(QLabel)]
        assert any("构建插件设置页失败：boom" in text for text in texts)
    finally:
        _dispose(dlg2)

    class _Plain:
        id = "plain"
        title = "只有标题"
        plugin_id = "dsh-pet-live"

        def build_page(self, dialog=None):
            return None

    host3 = _FakeHost(runtime=None, domains=[_Plain()])
    dlg3 = PluginSettingsDialog(None, None, host3, "dsh-pet-live")
    try:
        texts = [lbl.text() for lbl in dlg3.findChildren(QLabel)]
        assert "只有标题" in texts
    finally:
        _dispose(dlg3)

    host4 = _FakeHost(runtime=None, domains=[])
    dlg4 = PluginSettingsDialog(None, None, host4, "dsh-pet-live")
    try:
        texts = [lbl.text() for lbl in dlg4.findChildren(QLabel)]
        assert "此插件没有可配置的设置项。" in texts
        assert dlg4.license_card.isHidden() is True
    finally:
        _dispose(dlg4)

    host5 = _FakeHost(runtime={"license": _license("not_started")}, domains=[])
    dlg5 = PluginSettingsDialog(None, None, host5, "dsh-pet-live")
    try:
        texts = [lbl.text() for lbl in dlg5.findChildren(QLabel)]
        assert "此插件没有可配置的设置项。" not in texts
        assert "启用插件功能后可开始试用并配置设置。" in texts
        assert dlg5.license_card.isHidden() is False
    finally:
        _dispose(dlg5)


def test_call_run_action_compat_and_error_handling():
    class _Old:
        def run_action(self, key):
            return {"ok": True, "message": key}

    class _ParentOnly:
        def run_action(self, key, *, parent=None):
            return {"message": key, "parent": parent is not None}

    class _Flaky:
        def run_action(self, key, *, parent=None, value=None):
            raise RuntimeError("boom")

    class _Value:
        def __init__(self):
            self.seen = None

        def run_action(self, key, *, parent=None, value=None):
            self.seen = (key, value)
            return {"ok": True, "message": "ok"}

    assert call_run_action(_Old(), "start_trial", parent="w") == {
        "ok": True, "message": "start_trial"}
    res = call_run_action(_ParentOnly(), "probe", parent="w")
    assert res["ok"] is True and res["message"] == "probe"
    bad = call_run_action(_Flaky(), "probe", parent="w")
    assert bad["ok"] is False and "操作失败：boom" in bad["message"]
    none = call_run_action(object(), "probe")
    assert none["ok"] is False and "不支持该操作" in none["message"]
    value = _Value()
    assert call_run_action(
        value, "activate_license", parent="w", value="CODE", with_value=True)["ok"] is True
    assert value.seen == ("activate_license", "CODE")

    class _InternalTypeError:
        def __init__(self):
            self.calls = 0

        def run_action(self, key, *, parent=None, value=None):
            self.calls += 1
            raise TypeError("helper() takes 1 positional argument but 2 were given")

    broken = _InternalTypeError()
    broken_result = call_run_action(broken, "probe", parent="w")
    assert broken_result["ok"] is False
    assert "操作失败" in broken_result["message"]
    assert broken.calls == 1

    class _UnknownAction:
        def run_action(self, key, *, parent=None, value=None):
            return {"ok": False, "message": f"未知操作：{key}"}

    unknown = call_run_action(_UnknownAction(), "foo")
    assert unknown["ok"] is False
    assert unknown["message"] == psd.UNSUPPORTED_ACTION_MESSAGE
    assert psd.UNSUPPORTED_ACTION_MESSAGE == "当前插件版本不支持该操作，请更新插件"

    class _StringOk:
        def run_action(self, key, *, parent=None, value=None):
            return {"ok": "false", "message": "x"}

    assert call_run_action(_StringOk(), "probe")["ok"] is False


def test_dialog_runtime_summary_polling_and_disabled_hint():
    app = _qapp()
    diagnostics = [
        {"code": "invalid_event", "message": "事件源 emit 需要带文本的事件"},
        {"code": "keyring_error", "message": "读取插件凭据失败：钥匙串不可用"},
    ]
    host = _FakeHost(
        status=_status(diagnostics=diagnostics),
        runtime={"license": _license("trial"),
                 "source": {"state": "running", "connected": True,
                            "platform": "bili", "room": "888"}},
        domains=[_Domain(statuses={"probe": "未登录"})],
    )
    dlg = PluginSettingsDialog(None, None, host, "dsh-pet-live")
    try:
        source_label = dlg.findChild(QLabel, "pluginSourceStatusSummary")
        diag_label = dlg.findChild(QLabel, "pluginLatestDiagnostic")
        assert source_label is not None and "已连接" in source_label.text()
        assert source_label.property("tone") == "ok"
        assert diag_label is not None and "keyring_error" in diag_label.text()
        assert dlg._poll_timer.isActive() is False

        dlg.show()
        app.processEvents()
        assert dlg._poll_timer.isActive() is True

        host.runtime = {"license": _license("trial"),
                        "source": {"state": "error", "connected": False,
                                   "error": "Cookie 已过期"}}
        host.domains[0].statuses["probe"] = "已登录"
        dlg._refresh_action_status()
        assert "Cookie 已过期" in dlg.findChild(
            QLabel, "pluginSourceStatusSummary").text()
        assert dlg.findChild(
            QLabel, "pluginActionStatus_dsh-pet-live_probe").text() == "已登录"

        dlg._dispose if hasattr(dlg, "_dispose") else None
        dlg.close()
        app.processEvents()
        assert dlg._poll_timer.isActive() is False
        assert dlg._timer.isActive() is False
    finally:
        _dispose(dlg)

    host_disabled = _FakeHost(
        status=_status(enabled=False, state="disabled"),
        runtime=None, domains=[])
    dlg_disabled = PluginSettingsDialog(None, None, host_disabled, "dsh-pet-live")
    try:
        texts = [lbl.text() for lbl in dlg_disabled.findChildren(QLabel)]
        assert any("请先启用插件后再配置直播参数" in text for text in texts)
        assert not any("此插件没有可配置的设置项" in text for text in texts)
    finally:
        _dispose(dlg_disabled)
