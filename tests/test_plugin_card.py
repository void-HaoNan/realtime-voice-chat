# -*- coding: utf-8 -*-
"""插件卡片声明式渲染与即时写盘闭环（pet/plugin_card.py）。"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton  # noqa: E402

from pet.plugin_card import (  # noqa: E402
    PluginCard,
    feature_row_key,
    normalize_field_groups,
    row_key,
)
from pet.settings_widgets import (  # noqa: E402
    BrowserSpinBox,
    ModernSelect,
    SettingRow,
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
        "name": "直播插件",
        "version": "1.0.0",
        "enabled": True,
        "state": "running",
        "features": [{
            "id": "live_danmaku", "name": "直播弹幕",
            "desc": "直播弹幕功能", "enabled": True,
        }],
        "license": {"name": "测试许可", "trial_days": 7},
        "diagnostics": [],
    }
    doc.update(overrides)
    return doc


class _FakeDomain:
    id = "live_danmaku"
    title = "直播弹幕"
    order = 55
    feature_id = "live_danmaku"

    def __init__(self, *, with_action=True, fail_apply=False):
        self.data = {"enabled": True, "mode": "a", "room": "100", "delay": 2000}
        self.applied = []
        self.actions = []
        self.fail_apply = fail_apply
        if not with_action:
            self.run_action = None

    def field_groups(self):
        return ({
            "id": "main",
            "title": "主设置",
            "fields": (
                {"key": "enabled", "label": "启用直播弹幕", "type": "bool",
                 "default": True, "hint": "开关"},
                {"key": "mode", "label": "模式", "type": "choice",
                 "choices": (("a", "甲"), ("b", "乙")), "default": "a"},
                {"key": "room", "label": "直播间号", "type": "text", "default": ""},
                {"key": "delay", "label": "延迟", "type": "int", "min": 0,
                 "max": 5000, "suffix": " ms", "default": 2000},
                {"key": "probe", "label": "扫码登录", "type": "action",
                 "button_text": "扫码", "hint": "测试动作"},
                {"bad": "skip"},
                {"key": "skipme", "label": "未知", "type": "nope"},
                {"key": "enabled", "label": "重复", "type": "bool"},
            ),
        },)

    def values(self):
        return dict(self.data)

    def apply(self, values):
        self.applied.append(dict(values))
        if self.fail_apply:
            raise RuntimeError("disk full")
        self.data.update(values)
        return dict(self.data)

    def run_action(self, key, *, parent=None):
        self.actions.append((key, parent))
        return {"ok": True, "message": f"已执行 {key}"}

    def action_status(self):
        return {"probe": "未登录"}


class _FallbackDomain:
    id = "custom"
    title = "自定义页"

    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def build_page(self, dialog=None, parent=None):
        self.calls.append(dialog)
        if self.error is not None:
            raise self.error
        return QLabel("自定义插件页面")


def test_normalize_field_groups_skips_invalid_and_dedupes():
    groups = normalize_field_groups(_FakeDomain().field_groups())
    assert [g["id"] for g in groups] == ["main"]
    fields = groups[0]["fields"]
    assert [f["key"] for f in fields] == ["enabled", "mode", "room", "delay", "probe"]
    assert fields[0]["type"] == "bool" and fields[0]["label"] == "启用直播弹幕"
    assert fields[1]["choices"] == [("a", "甲"), ("b", "乙")]
    assert fields[3]["min"] == 0 and fields[3]["max"] == 5000
    assert fields[3]["suffix"] == " ms"
    assert fields[4]["button_text"] == "扫码"
    assert normalize_field_groups(None) == []
    assert normalize_field_groups(42) == []


def test_normalize_field_groups_dedupes_keys_across_groups():
    groups = normalize_field_groups((
        {"id": "first", "title": "第一组", "fields": (
            {"key": "room", "label": "直播间号", "type": "text"},
        )},
        {"id": "second", "title": "第二组", "fields": (
            {"key": "room", "label": "重复直播间号", "type": "text"},
            {"key": "delay", "label": "延迟", "type": "int"},
        )},
    ))
    assert [g["id"] for g in groups] == ["first", "second"]
    assert [f["key"] for f in groups[0]["fields"]] == ["room"]
    assert [f["key"] for f in groups[1]["fields"]] == ["delay"]
    assert groups[0]["fields"][0]["label"] == "直播间号"


def test_card_renders_declarative_fields_and_overview():
    app = _qapp()
    domain = _FakeDomain()
    card = PluginCard(_status(), [domain])
    card.show()
    app.processEvents()
    try:
        assert card.objectName() == "settingsCard"
        assert card.property("pluginId") == "dsh-pet-live"
        assert card.findChild(QLabel, "pluginTitle").text().startswith("直播插件")
        assert card.findChild(QLabel, "pluginState").text().startswith("状态：")
        assert "许可：" in card.findChild(QLabel, "pluginLicense").text()
        assert card.findChild(QLabel, "pluginDiagnostics").text().startswith("诊断：")
        assert isinstance(card.enabled_toggle, ToggleSwitch)
        assert card.enabled_toggle.isChecked() is True
        assert card.feature_toggles["live_danmaku"].isChecked() is True

        rk = row_key("dsh-pet-live", 0, "enabled")
        assert rk == "plugin/dsh-pet-live/0/enabled"
        assert set(card.rows) >= {
            rk,
            row_key("dsh-pet-live", 0, "mode"),
            row_key("dsh-pet-live", 0, "room"),
            row_key("dsh-pet-live", 0, "delay"),
            row_key("dsh-pet-live", 0, "probe"),
            feature_row_key("dsh-pet-live", "live_danmaku"),
        }
        row = card.findChild(SettingRow, f"settingRow_{rk}")
        assert row is not None and isinstance(row.control, ToggleSwitch)
        mode_row = card.findChild(
            SettingRow, f"settingRow_{row_key('dsh-pet-live', 0, 'mode')}")
        assert isinstance(mode_row.control, ModernSelect)
        assert mode_row.control.currentData() == "a"
        room_row = card.findChild(
            SettingRow, f"settingRow_{row_key('dsh-pet-live', 0, 'room')}")
        assert isinstance(room_row.control, QLineEdit)
        assert room_row.control.text() == "100"
        delay_row = card.findChild(
            SettingRow, f"settingRow_{row_key('dsh-pet-live', 0, 'delay')}")
        assert isinstance(delay_row.control, BrowserSpinBox)
        assert delay_row.control.value() == 2000
        assert delay_row.control.suffix() == " ms"
        probe_row = card.findChild(
            SettingRow, f"settingRow_{row_key('dsh-pet-live', 0, 'probe')}")
        assert probe_row is not None
        button = card.findChild(QPushButton, "pluginActionButton_dsh-pet-live_probe")
        assert button is not None and button.text() == "扫码"
        status = card.findChild(QLabel, "pluginActionStatus_dsh-pet-live_probe")
        assert status is not None and status.text() == "未登录"
        assert all(callable(getattr(r, "_reveal_fold", None)) for r in card.rows.values())
        assert card.settings_body.isVisible() is False
        assert card.settings_toggle.isChecked() is False
        assert card.settings_toggle.text() == "设置"
        assert card.message_label.isVisible() is False
    finally:
        card.close()
        card.deleteLater()
        app.processEvents()


def test_card_expand_toggle_and_reveal_fold():
    app = _qapp()
    expanded = []
    card = PluginCard(
        _status(), [_FakeDomain()],
        on_expand=lambda pid, val: expanded.append((pid, val)),
    )
    card.show()
    app.processEvents()
    try:
        assert card.settings_body.isVisible() is False
        card.settings_toggle.setChecked(True)
        app.processEvents()
        assert card.settings_body.isVisible() is True
        assert card.settings_toggle.text() == "收起设置"
        assert expanded == [("dsh-pet-live", True)]
        card.settings_toggle.setChecked(False)
        app.processEvents()
        assert card.settings_body.isVisible() is False
        assert card.settings_toggle.text() == "设置"
        assert expanded[-1] == ("dsh-pet-live", False)
        rk = row_key("dsh-pet-live", 0, "room")
        card.rows[rk]._reveal_fold()
        app.processEvents()
        assert card.settings_body.isVisible() is True
        assert expanded[-1] == ("dsh-pet-live", True)
    finally:
        card.close()
        card.deleteLater()
        app.processEvents()


def test_card_instant_write_and_failure_revert():
    app = _qapp()
    domain = _FakeDomain()
    applied_rows = []
    card = PluginCard(
        _status(), [domain],
        on_field_applied=lambda pid, rk: applied_rows.append((pid, rk)),
    )
    card.show()
    card.settings_toggle.setChecked(True)
    app.processEvents()
    try:
        enabled_rk = row_key("dsh-pet-live", 0, "enabled")
        enabled = card.rows[enabled_rk].control
        enabled.setChecked(False)
        assert domain.applied[-1] == {"enabled": False}
        assert applied_rows[-1] == ("dsh-pet-live", enabled_rk)

        mode_rk = row_key("dsh-pet-live", 0, "mode")
        mode = card.rows[mode_rk].control
        mode.setCurrentData("b")
        assert domain.applied[-1] == {"mode": "b"}
        assert mode.currentData() == "b"

        room_rk = row_key("dsh-pet-live", 0, "room")
        room = card.rows[room_rk].control
        room.setText("200")
        assert domain.applied[-1] == {"mode": "b"}
        room.editingFinished.emit()
        assert domain.applied[-1] == {"room": "200"}

        delay_rk = row_key("dsh-pet-live", 0, "delay")
        delay = card.rows[delay_rk].control
        delay.setValue(1500)
        assert domain.applied[-1] == {"delay": 1500}

        count = len(domain.applied)
        room.editingFinished.emit()
        assert len(domain.applied) == count

        domain.fail_apply = True
        applied_count = len(applied_rows)
        enabled.setChecked(True)
        assert enabled.isChecked() is False
        assert card.message_label.isVisible() is True
        assert "保存失败" in card.message_label.text()
        assert "disk full" in card.message_label.text()
        assert len(applied_rows) == applied_count

        domain.fail_apply = False
        enabled.setChecked(True)
        assert enabled.isChecked() is True
        assert card.message_label.isVisible() is False
    finally:
        card.close()
        card.deleteLater()
        app.processEvents()


def test_card_action_click_and_missing_runner():
    app = _qapp()
    domain = _FakeDomain()
    calls = []
    card = PluginCard(
        _status(), [domain],
        on_action=lambda pid, dom, key: calls.append((pid, dom, key)),
    )
    card.show()
    card.settings_toggle.setChecked(True)
    app.processEvents()
    try:
        button = card.findChild(QPushButton, "pluginActionButton_dsh-pet-live_probe")
        assert button.isEnabled() is True
        button.click()
        assert calls == [("dsh-pet-live", domain, "probe")]
    finally:
        card.close()
        card.deleteLater()
        app.processEvents()

    plain = _FakeDomain(with_action=False)
    card2 = PluginCard(_status(), [plain])
    card2.show()
    card2.settings_toggle.setChecked(True)
    app.processEvents()
    try:
        btn2 = card2.findChild(QPushButton, "pluginActionButton_dsh-pet-live_probe")
        assert btn2.isEnabled() is False
        assert "未提供操作实现" in btn2.toolTip()
    finally:
        card2.close()
        card2.deleteLater()
        app.processEvents()


def test_card_build_page_fallback_lazy_error_and_precedence():
    app = _qapp()
    fallback = _FallbackDomain()
    card = PluginCard(_status(), [fallback])
    card.show()
    app.processEvents()
    try:
        assert fallback.calls == []
        card.settings_toggle.setChecked(True)
        app.processEvents()
        assert fallback.calls == [None]
        texts = [lbl.text() for lbl in card.findChildren(QLabel)]
        assert "自定义插件页面" in texts
        card.settings_toggle.setChecked(False)
        card.settings_toggle.setChecked(True)
        app.processEvents()
        assert len(fallback.calls) == 1
    finally:
        card.close()
        card.deleteLater()
        app.processEvents()

    broken = _FallbackDomain(error=RuntimeError("boom"))
    card2 = PluginCard(_status(), [broken])
    card2.show()
    card2.settings_toggle.setChecked(True)
    app.processEvents()
    try:
        texts = [lbl.text() for lbl in card2.findChildren(QLabel)]
        assert any("构建插件设置页失败" in text for text in texts)
    finally:
        card2.close()
        card2.deleteLater()
        app.processEvents()

    class _Both(_FakeDomain):
        def build_page(self, dialog=None, parent=None):
            raise AssertionError("声明式优先，不应调用 build_page")

    card3 = PluginCard(_status(), [_Both()])
    card3.show()
    card3.settings_toggle.setChecked(True)
    app.processEvents()
    try:
        assert row_key("dsh-pet-live", 0, "room") in card3.rows
    finally:
        card3.close()
        card3.deleteLater()
        app.processEvents()


def test_card_without_domains_hides_settings_and_shows_hint():
    app = _qapp()
    card = PluginCard(_status(), [])
    card.show()
    app.processEvents()
    try:
        assert card.settings_toggle.isVisible() is False
        assert card.settings_hint.isVisible() is True
        assert "当前没有可用的插件设置" in card.settings_hint.text()
        assert card.settings_body.isVisible() is False
    finally:
        card.close()
        card.deleteLater()
        app.processEvents()


def test_card_purchase_prompt_shown_only_when_expired():
    app = _qapp()
    expired = {"license": {
        "allowed": False, "state": "expired",
        "message": "已到期", "purchase_prompt": "请购买授权",
    }}
    card = PluginCard(_status(), [], runtime=expired)
    card.show()
    app.processEvents()
    try:
        prompt = card.findChild(QLabel, "pluginPurchasePrompt")
        assert prompt is not None and prompt.isVisible() is True
        assert prompt.text() == "请购买授权"
        assert "当前：" in card.findChild(QLabel, "pluginLicense").text()
    finally:
        card.close()
        card.deleteLater()
        app.processEvents()

    not_started = {"license": {
        "allowed": False, "state": "not_started",
        "message": "未开始", "purchase_prompt": "请购买授权",
    }}
    card2 = PluginCard(_status(), [], runtime=not_started)
    card2.show()
    app.processEvents()
    try:
        prompt2 = card2.findChild(QLabel, "pluginPurchasePrompt")
        assert prompt2.isVisible() is False
    finally:
        card2.close()
        card2.deleteLater()
        app.processEvents()
