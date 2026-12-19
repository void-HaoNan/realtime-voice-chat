# -*- coding: utf-8 -*-
"""AI 设置页密钥三态（空=保留 / 输入=覆盖 / 清除按钮=删除）（2026-12-19，Q5 A）。"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from pet.config import Config  # noqa: E402


def _qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module", autouse=True)
def _ensure_qapp():
    app = _qapp()
    yield app
    app.processEvents()


@pytest.fixture
def store_box(monkeypatch):
    from pet.chat import models

    store = {"provider/openai-main": "sk-old", "provider/openai-main/vision": "sk-v-old"}
    cleared: list[str] = []

    class FakeStore:
        def __init__(self, *args, **kwargs):
            pass

        def get(self, ref):
            return store.get(ref, "")

        def set(self, ref, value):
            store[ref] = value
            return True

        def clear(self, ref):
            cleared.append(ref)
            store.pop(ref, None)
            return True

    monkeypatch.setattr(models, "SecretStore", FakeStore)
    return store, cleared


def _page(tmp_path, monkeypatch):
    from pet.chat.ai_settings_page import _AiSettingsPage

    monkeypatch.setattr("pet.chat.ai_settings_page.QMessageBox.warning", lambda *a, **k: None)
    cfg = Config(tmp_path)
    page = _AiSettingsPage(cfg)
    return cfg, page


def test_key_rows_have_clear_buttons_and_keep_placeholder(tmp_path, monkeypatch, store_box):
    store, _cleared = store_box
    _cfg, page = _page(tmp_path, monkeypatch)
    try:
        clear_key = page.findChild(QPushButton, "aiClearApiKey")
        clear_vision = page.findChild(QPushButton, "aiClearVisionKey")
        assert clear_key is not None and clear_vision is not None
        assert clear_key.accessibleName() == "清除 API Key"
        assert clear_vision.accessibleName() == "清除视觉 API Key"
        assert "清除" in clear_key.toolTip()
        assert "留空保留" in page.key.placeholderText()
        assert "留空保留" in page.vision_key.placeholderText()
        # 密码框在复合控件里，设置行仍挂在原行键上
        from pet.modern_settings_dialog import SettingRow

        assert page.findChild(SettingRow, "settingRow_api_key") is not None
        assert page.findChild(SettingRow, "settingRow_vision_key") is not None
        assert store  # 前提：已有保存的 Key
    finally:
        page.deleteLater()
        _qapp().processEvents()


def test_blank_input_keeps_existing_key(tmp_path, monkeypatch, store_box):
    store, cleared = store_box
    cfg, page = _page(tmp_path, monkeypatch)
    try:
        page.key.clear()
        page.vision_key.clear()
        page.save()
        assert store["provider/openai-main"] == "sk-old"
        assert store["provider/openai-main/vision"] == "sk-v-old"
        assert cleared == []
        cfg.save()
        reloaded = Config(tmp_path).chat_settings().active_config
        assert reloaded.api_key == "" and reloaded.vision_api_key == ""
        raw = cfg.path.read_text(encoding="utf-8")
        assert "sk-old" not in raw and "sk-v-old" not in raw
    finally:
        page.deleteLater()
        _qapp().processEvents()


def test_entered_key_overwrites_keyring_not_plaintext(tmp_path, monkeypatch, store_box):
    store, cleared = store_box
    cfg, page = _page(tmp_path, monkeypatch)
    try:
        page.key.setText("sk-new")
        page.vision_key.setText("sk-v-new")
        page.save()
        assert store["provider/openai-main"] == "sk-new"
        assert store["provider/openai-main/vision"] == "sk-v-new"
        assert cleared == []
        cfg.save()
        reloaded = Config(tmp_path).chat_settings().active_config
        assert reloaded.api_key == "" and reloaded.vision_api_key == ""
        raw = cfg.path.read_text(encoding="utf-8")
        assert "sk-new" not in raw and "sk-v-new" not in raw
    finally:
        page.deleteLater()
        _qapp().processEvents()


def test_clear_button_marks_intent_and_save_removes_key(tmp_path, monkeypatch, store_box):
    store, cleared = store_box
    cfg, page = _page(tmp_path, monkeypatch)
    try:
        page.clear_key_btn.click()
        assert page._key_clear_pending is True
        assert page.key.text() == ""
        assert "清除" in page.key.placeholderText()
        assert page.provisional_config().api_key == ""

        page.clear_vision_key_btn.click()
        assert page._vision_key_clear_pending is True
        assert page.vision_key.text() == ""
        assert "清除" in page.vision_key.placeholderText()

        page.save()
        assert "provider/openai-main" in cleared
        assert "provider/openai-main/vision" in cleared
        assert "provider/openai-main" not in store
        assert "provider/openai-main/vision" not in store
        assert page._key_clear_pending is False
        assert page._vision_key_clear_pending is False
        cfg.save()
        reloaded = Config(tmp_path).chat_settings().active_config
        assert reloaded.api_key == "" and reloaded.vision_api_key == ""
        assert reloaded.api_key_ref == "provider/openai-main"
        assert reloaded.vision_api_key_ref == "provider/openai-main/vision"
        raw = cfg.path.read_text(encoding="utf-8")
        assert "sk-old" not in raw and "sk-v-old" not in raw
    finally:
        page.deleteLater()
        _qapp().processEvents()


def test_typing_after_clear_cancels_clear_intent(tmp_path, monkeypatch, store_box):
    store, cleared = store_box
    _cfg, page = _page(tmp_path, monkeypatch)
    try:
        page.clear_key_btn.click()
        assert page._key_clear_pending is True
        page.key.setText("sk-replacement")
        assert page._key_clear_pending is False
        assert "留空保留" in page.key.placeholderText()
        page.save()
        assert cleared == []
        assert store["provider/openai-main"] == "sk-replacement"
    finally:
        page.deleteLater()
        _qapp().processEvents()


def test_clear_intent_survives_provider_switch(tmp_path, monkeypatch, store_box):
    store, cleared = store_box
    store["provider/second"] = "sk-second"
    cfg, page = _page(tmp_path, monkeypatch)
    try:
        page._add_provider()
        second_pid = page.settings.active_provider
        assert second_pid != "openai-main"
        page.provider_combo.setCurrentData("openai-main")
        page.clear_key_btn.click()
        assert page._key_clear_pending is True
        page.provider_combo.setCurrentData(second_pid)
        assert page._key_clear_pending is False
        page.provider_combo.setCurrentData("openai-main")
        assert page._key_clear_pending is True
        assert "清除" in page.key.placeholderText()
        page.save()
        assert "provider/openai-main" in cleared
        assert "provider/openai-main" not in store
        assert store["provider/second"] == "sk-second"
    finally:
        page.deleteLater()
        _qapp().processEvents()
