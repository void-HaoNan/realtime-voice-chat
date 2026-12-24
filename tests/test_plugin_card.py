# -*- coding: utf-8 -*-
"""插件卡片（pet/plugin_card.py）：紧凑图标卡片、许可视图与图标回退。"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtGui import QColor, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QWidget  # noqa: E402

from pet.plugin_card import (  # noqa: E402
    PluginCard,
    format_duration,
    format_remaining,
    license_view,
    load_plugin_icon,
    normalize_field_groups,
    row_key,
)
from pet.settings_widgets import SettingRow, ToggleSwitch  # noqa: E402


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
        "diagnostics": [],
    }
    doc.update(overrides)
    return doc


def test_format_duration_and_remaining():
    assert format_duration(30) == "30 秒"
    assert format_duration(120) == "2 分钟"
    assert format_duration(7 * 86400) == "7 天"
    assert format_remaining(30) == "00:30"
    assert format_remaining(65) == "01:05"
    assert format_remaining(3660) == "1 小时 1 分"
    assert format_remaining(2 * 86400 + 3 * 3600) == "2 天 3 小时"


def test_license_view_states_use_trial_seconds_override():
    manifest = {"trial_days": 7, "trial_seconds": 30, "edition": "buyout",
                "includes_updates": "all"}
    not_started = license_view(manifest, {"license": {
        "state": "not_started", "allowed": False, "trial_days": 7,
        "trial_seconds": 30, "remaining_seconds": 0.0,
        "message": "未开始", "purchase_prompt": "请购买", "contact": "联系作者",
    }})
    assert not_started["badge"] == "未开始试用"
    assert not_started["detail"] == "可免费试用 30 秒"
    assert not_started["can_start_trial"] is True and not_started["can_activate"] is True

    trial = license_view(manifest, {"license": {
        "state": "trial", "allowed": True, "trial_seconds": 30,
        "remaining_seconds": 28.0, "message": "",
    }})
    assert trial["badge"] == "试用中 · 00:28"
    assert trial["tone"] == "ok"
    assert trial["can_activate"] is True and trial["can_start_trial"] is False

    expired = license_view(manifest, {"license": {
        "state": "expired", "allowed": False, "trial_seconds": 30,
        "remaining_seconds": 0.0, "purchase_prompt": "试用已到期，请联系作者",
        "contact": "微信/QQ 联系作者",
    }})
    assert expired["badge"] == "试用已到期" and expired["tone"] == "error"
    assert "联系作者" in expired["detail"]
    assert expired["can_activate"] is True

    licensed = license_view(manifest, {"license": {
        "state": "licensed", "allowed": True, "edition": "buyout",
        "includes_updates": "all", "license_id": "TEST-001",
        "remaining_seconds": 0.0,
    }})
    assert licensed["badge"] == "已激活 · 买断版" and licensed["tone"] == "ok"
    assert "TEST-001" in licensed["detail"]

    # manifest 无 trial_seconds 时回退 trial_days
    fallback = license_view({"trial_days": 7}, {"license": {
        "state": "not_started", "allowed": False, "trial_days": 7,
        "remaining_seconds": 0.0,
    }})
    assert fallback["detail"] == "可免费试用 7 天"
    assert license_view(manifest, {"source": {}}) is None
    assert license_view({}, {"license": {}}) is None


def test_card_license_hint_without_callbacks():
    app = _qapp()
    manifest = {"trial_days": 7, "trial_seconds": 30}
    card = PluginCard(
        _status(),
        runtime={"license": {"state": "not_started", "allowed": False,
                             "trial_seconds": 30, "remaining_seconds": 0.0}},
        manifest_license=manifest,
    )
    card_with_cb = PluginCard(
        _status(),
        runtime={"license": {"state": "not_started", "allowed": False,
                             "trial_seconds": 30, "remaining_seconds": 0.0}},
        manifest_license=manifest,
        on_start_trial=lambda pid: None,
    )
    card_expired = PluginCard(
        _status(),
        runtime={"license": {"state": "expired", "allowed": False,
                             "trial_seconds": 30, "remaining_seconds": 0.0}},
        manifest_license=manifest,
    )
    app.processEvents()
    try:
        hint = card.findChild(QLabel, "pluginLicenseHint_dsh-pet-live")
        assert hint is not None
        assert "启用插件功能后可开始试用并配置设置。" in hint.text()
        assert card_with_cb.findChild(QLabel, "pluginLicenseHint_dsh-pet-live") is None
        expired_hint = card_expired.findChild(QLabel, "pluginLicenseHint_dsh-pet-live")
        assert expired_hint is not None
        assert "可激活" in expired_hint.text()
    finally:
        for widget in (card, card_with_cb, card_expired):
            widget.deleteLater()
        app.processEvents()


def test_normalize_field_groups_skips_invalid_and_dedupes():
    raw = ({
        "id": "main",
        "title": "主设置",
        "fields": (
            {"key": "enabled", "label": "启用", "type": "bool"},
            {"key": "mode", "label": "模式", "type": "choice",
             "choices": (("a", "甲"), ("b", "乙"))},
            {"key": "room", "label": "房间", "type": "text"},
            {"key": "delay", "label": "延迟", "type": "int", "max": 5000},
            {"key": "probe", "label": "扫码", "type": "action", "button_text": "扫码"},
            {"bad": "skip"}, {"key": "x", "type": "unknown"},
            {"key": "enabled", "label": "重复", "type": "bool"},
        ),
    }, {"id": "empty", "title": "空", "fields": ({"key": "y", "type": "nope"},)})
    groups = normalize_field_groups(raw)
    assert [g["id"] for g in groups] == ["main"]
    fields = groups[0]["fields"]
    assert [f["key"] for f in fields] == ["enabled", "mode", "room", "delay", "probe"]
    assert fields[1]["choices"] == [("a", "甲"), ("b", "乙")]
    assert fields[3]["min"] == 0 and fields[3]["max"] == 5000
    assert fields[4]["button_text"] == "扫码"
    assert row_key("dsh-pet-live", 0, "room") == "plugin/dsh-pet-live/0/room"
    assert normalize_field_groups(None) == []


def test_normalize_field_groups_dedupes_keys_across_groups():
    groups = normalize_field_groups((
        {"id": "a", "fields": ({"key": "mode", "type": "choice", "choices": ("x",)},)},
        {"id": "b", "fields": ({"key": "mode", "type": "text"}, {"key": "room", "type": "text"})},
    ))
    assert [g["id"] for g in groups] == ["a", "b"]
    assert [f["key"] for f in groups[1]["fields"]] == ["room"]


def test_load_plugin_icon_reads_png_and_falls_back(tmp_path):
    plugin_root = tmp_path / "plugin"
    icon_dir = plugin_root / "assets"
    icon_dir.mkdir(parents=True)
    source = QPixmap(32, 32)
    source.fill(QColor("#00ff00"))
    assert source.save(str(icon_dir / "icon.png"))
    outside_source = QPixmap(32, 32)
    outside_source.fill(QColor("#ff00ff"))
    assert outside_source.save(str(tmp_path / "outside.png"))
    loaded = load_plugin_icon(plugin_root, "assets/icon.png", "DSH Pet Live", "dsh-pet-live")
    assert not loaded.isNull() and loaded.width() == 48 and loaded.height() == 48
    center = loaded.toImage().pixelColor(24, 24)
    assert center.red() < 60 and center.green() > 200 and center.blue() < 60
    fallback = load_plugin_icon(plugin_root, "assets/missing.png", "DSH Pet Live", "dsh-pet-live")
    assert not fallback.isNull()
    outside = load_plugin_icon(plugin_root, "../outside.png", "DSH Pet Live", "dsh-pet-live")
    assert not outside.isNull()
    outside_center = outside.toImage().pixelColor(24, 24)
    assert not (outside_center.red() > 200 and outside_center.green() < 60 and outside_center.blue() > 200)
    assert outside.toImage() == fallback.toImage()


def test_card_overview_badges_feature_toggle_and_no_setting_rows():
    app = _qapp()
    events = []
    card = PluginCard(
        _status(),
        runtime={"license": {
            "state": "trial", "allowed": True, "trial_seconds": 30,
            "remaining_seconds": 25.0,
        }},
        manifest_license={"trial_days": 7, "trial_seconds": 30},
        update_item={"plugin_id": "dsh-pet-live", "latest_version": "2.0.0"},
        on_toggle_enabled=lambda pid, val: events.append(("enabled", pid, val)),
        on_toggle_feature=lambda pid, fid, val: events.append(("feature", pid, fid, val)),
        on_open_settings=lambda pid: events.append(("settings", pid)),
        on_start_trial=lambda pid: events.append(("trial", pid)),
        on_activate=lambda pid: events.append(("activate", pid)),
        on_update=lambda pid, item: events.append(("update", pid, item)),
    )
    card.show()
    app.processEvents()
    try:
        assert card.objectName() == "pluginCard"
        assert card.property("pluginId") == "dsh-pet-live"
        assert card.findChild(QLabel, "pluginName").text() == "DSH Pet Live"
        assert card.findChild(QLabel, "pluginLicenseBadge_dsh-pet-live").text().startswith("试用中 · 00:")
        assert card.findChild(QLabel, "pluginSignatureBadge_dsh-pet-live").text() == "已验签"
        assert card.findChild(QLabel, "pluginStateBadge_dsh-pet-live").property("tone") == "ok"
        assert card.findChild(QLabel, "pluginUpdateBadge_dsh-pet-live").text() == "有新版本 v2.0.0"
        assert card.findChild(QLabel, "pluginDescription_dsh-pet-live") is not None
        assert card.diagnostics_label is None
        assert not card.findChildren(SettingRow)
        assert card.label is not None and "DSH Pet Live" in card.label.text()
        assert "dsh-pet-live" in card.hint_label.text()
        assert isinstance(card.enabled_toggle, ToggleSwitch)
        assert isinstance(card.feature_toggles["live_danmaku"], ToggleSwitch)
        card.enabled_toggle.setChecked(False)
        card.feature_toggles["live_danmaku"].setChecked(False)
        card.settings_button.click()
        card.update_button.click()
        assert ("enabled", "dsh-pet-live", False) in events
        assert ("feature", "dsh-pet-live", "live_danmaku", False) in events
        assert ("settings", "dsh-pet-live") in events
        assert any(item[0] == "update" and item[1] == "dsh-pet-live" for item in events)
    finally:
        card.close()
        card.deleteLater()
        app.processEvents()


def test_card_license_quick_actions_and_tick_expiry():
    app = _qapp()
    calls = []
    card = PluginCard(
        _status(),
        runtime={"license": {"state": "expired", "allowed": False,
                             "trial_seconds": 30, "remaining_seconds": 0.0,
                             "purchase_prompt": "已到期", "contact": "联系作者"}},
        manifest_license={"trial_days": 7, "trial_seconds": 30},
        on_activate=lambda pid: calls.append(("activate", pid)),
        on_start_trial=lambda pid: calls.append(("trial", pid)),
    )
    card2 = PluginCard(
        _status(),
        runtime={"license": {"state": "trial", "allowed": True,
                             "trial_seconds": 30, "remaining_seconds": 0.0}},
        manifest_license={"trial_days": 7, "trial_seconds": 30},
        on_start_trial=lambda pid: calls.append(("trial", pid)),
        on_activate=lambda pid: calls.append(("activate", pid)),
    )
    card4 = PluginCard(
        _status(),
        runtime={"license": {"state": "licensed", "allowed": True,
                             "trial_seconds": 30, "remaining_seconds": 0.0}},
        manifest_license={"trial_days": 7, "trial_seconds": 30},
        on_start_trial=lambda pid: calls.append(("trial", pid)),
        on_activate=lambda pid: calls.append(("activate", pid)),
    )
    card3 = PluginCard(
        _status(),
        runtime={"license": {"state": "not_started", "allowed": False,
                             "trial_seconds": 30, "remaining_seconds": 0.0}},
        manifest_license={"trial_days": 7, "trial_seconds": 30},
        on_start_trial=lambda pid: calls.append(("trial", pid)),
    )
    card.show(); card2.show(); card3.show(); card4.show()
    app.processEvents()
    try:
        assert card.activate_button is not None and card.trial_button is None
        card.activate_button.click()
        assert calls[-1] == ("activate", "dsh-pet-live")
        assert card3.trial_button is not None and card3.activate_button is None
        assert card3.trial_button.text() == "开始 30 秒试用"
        card3.trial_button.click()
        assert calls[-1] == ("trial", "dsh-pet-live")
        # trial 期间不显示快捷按钮（激活入口只在设置弹窗中）
        assert card2.activate_button is None and card2.trial_button is None
        # licensed 不显示试用/激活快捷按钮
        assert card4.activate_button is None and card4.trial_button is None
        assert card.needs_license_tick() is False
        assert card2.needs_license_tick() is True
        # remaining=0 的 trial 卡首次 tick 返回 True（通知页面刷新）
        assert card2.tick_license() is True
        assert card2.tick_license() is False
        assert card2.needs_license_tick() is False
    finally:
        for w in (card, card2, card3, card4):
            w.close(); w.deleteLater()
        app.processEvents()


def test_card_diagnostics_fault_and_unsigned_badges():
    app = _qapp()
    card = PluginCard(_status(
        state="fault",
        error="boom",
        signature_verified=False,
        diagnostics=[{"code": "E1", "message": "出错了"}],
    ))
    card.show()
    app.processEvents()
    try:
        diag = card.findChild(QLabel, "pluginDiagnostics_dsh-pet-live")
        assert diag is not None
        assert "E1：出错了" in diag.text() and "boom" in diag.text()
        sig = card.findChild(QLabel, "pluginSignatureBadge_dsh-pet-live")
        assert sig.text() == "未验签" and sig.property("tone") == "warn"
        state = card.findChild(QLabel, "pluginStateBadge_dsh-pet-live")
        assert state.property("tone") == "error"
    finally:
        card.close()
        card.deleteLater()
        app.processEvents()
    empty = PluginCard(_status(state="fault"))
    try:
        assert empty.diagnostics_label is None
    finally:
        empty.deleteLater()
        app.processEvents()


def test_card_geometry_fits_narrow_column_without_clipping():
    """720×500 最小窗下卡片必须折行而不是横向裁切（主列可用宽约 320px）。"""
    app = _qapp()
    cards = []
    for runtime in (
        {"license": {"state": "trial", "allowed": True, "trial_seconds": 30,
                     "remaining_seconds": 25.0}},
        {"license": {"state": "not_started", "allowed": False,
                     "trial_seconds": 30, "remaining_seconds": 0.0}},
    ):
        cards.append(PluginCard(
            _status(),
            runtime=runtime,
            manifest_license={"trial_days": 7, "trial_seconds": 30},
            update_item={"plugin_id": "dsh-pet-live", "latest_version": "2.0.0"},
            on_toggle_enabled=lambda pid, val: None,
            on_toggle_feature=lambda pid, fid, val: None,
            on_open_settings=lambda pid: None,
            on_start_trial=lambda pid: None,
            on_activate=lambda pid: None,
            on_update=lambda pid, item: None,
        ))
    try:
        for card in cards:
            assert card.minimumSizeHint().width() <= 430
            target_height = card.heightForWidth(430)
            assert target_height > 0, "卡片必须提供 heightForWidth 以便折行后量高"
            card.resize(430, target_height)
            card.show()
            app.processEvents()
            app.processEvents()
            assert card.height() >= card.heightForWidth(430)
            for child in card.findChildren(QWidget):
                if child.isHidden():
                    continue
                pos = child.mapTo(card, QPoint(0, 0))
                assert pos.x() >= 0 and pos.y() >= 0, (
                    f"{child.objectName()} 越出卡片左上：{pos.x()},{pos.y()}")
                assert pos.x() + child.width() <= card.width(), (
                    f"{child.objectName()} 右侧超出卡片："
                    f"{pos.x() + child.width()} > {card.width()}")
                assert pos.y() + child.height() <= card.height(), (
                    f"{child.objectName()} 底部超出卡片："
                    f"{pos.y() + child.height()} > {card.height()}")
            for button in (card.trial_button, card.update_button, card.settings_button):
                if button is None:
                    continue
                assert button.mapTo(card, QPoint(0, 0)).x() + button.width() <= card.width()
    finally:
        for card in cards:
            card.close()
            card.deleteLater()
        app.processEvents()


def test_card_source_status_line_renders_tones_and_updates_without_rebuild():
    app = _qapp()
    card = PluginCard(
        _status(),
        runtime={"source": {"state": "running", "connected": True,
                            "platform": "bili", "room": "12345"}},
    )
    try:
        label = card.findChild(QLabel, "pluginSourceStatus_dsh-pet-live")
        assert label is not None
        assert not label.isHidden()
        assert "已连接" in label.text() and "B站" in label.text() and "12345" in label.text()
        assert label.property("tone") == "ok"

        assert card.update_source_status({"source": {
            "state": "reconnecting", "connected": False, "error": "网络断开",
            "reconnects": 3}}) is True
        assert "重连中" in label.text() and "第 3 次" in label.text()
        assert label.property("tone") == "warn"

        assert card.update_source_status({"source": {
            "state": "error", "connected": False,
            "error": "Cookie 已失效，请重新扫码登录"}}) is True
        assert "Cookie 已失效" in label.text()
        assert label.property("tone") == "error"
        assert card.update_source_status({"source": {
            "state": "error", "connected": False,
            "error": "Cookie 已失效，请重新扫码登录"}}) is False

        assert card.update_source_status({"source": {"state": "inactive"}}) is True
        assert label.isHidden() is True
    finally:
        card.close()
        card.deleteLater()
        app.processEvents()
