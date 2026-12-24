# -*- coding: utf-8 -*-
"""语音对话上下文键 / 端点护栏 / 设置页新行回归（B 工作流）。"""
from __future__ import annotations

import json

import pytest
from PySide6.QtWidgets import QApplication

from pet import config as config_mod
from pet.config import Config


def _load_with(tmp_path, **payload):
    cfg_dir = tmp_path / config_mod.APP_DIR_NAME
    cfg_dir.mkdir(parents=True, exist_ok=True)
    payload.setdefault("version", 4)
    (cfg_dir / "config.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return Config(base=tmp_path)


def test_context_and_explicit_keys_have_defaults(tmp_path):
    cfg = Config(base=tmp_path)
    assert cfg.data["voice_chat_context_turns"] == 12
    assert cfg.data["voice_chat_context_chars"] == 4000
    assert cfg.data["voice_chat_tts_backend_explicit"] is False


def test_context_keys_dirty_values_are_clamped(tmp_path):
    cfg = _load_with(
        tmp_path / "a",
        voice_chat_context_turns="abc",
        voice_chat_context_chars=10,
        voice_chat_tts_backend_explicit="false",
    )
    assert cfg.data["voice_chat_context_turns"] == 12
    assert cfg.data["voice_chat_context_chars"] == 1000
    assert cfg.data["voice_chat_tts_backend_explicit"] is False

    cfg2 = _load_with(
        tmp_path / "b",
        voice_chat_context_turns=999,
        voice_chat_context_chars=10 ** 9,
        voice_chat_tts_backend_explicit="yes",
    )
    assert cfg2.data["voice_chat_context_turns"] == 60
    assert cfg2.data["voice_chat_context_chars"] == 50000
    assert cfg2.data["voice_chat_tts_backend_explicit"] is True

    cfg3 = _load_with(tmp_path / "c", voice_chat_context_turns=0, voice_chat_context_chars=3999)
    assert cfg3.data["voice_chat_context_turns"] == 1
    assert cfg3.data["voice_chat_context_chars"] == 3999


def test_endpoint_validation_rms_minimum_and_long_ge_short(tmp_path):
    cfg = _load_with(
        tmp_path / "a",
        voice_chat_endpoint_rms=0,
        voice_chat_endpoint_short_ms=800,
        voice_chat_endpoint_long_ms=200,
    )
    assert cfg.data["voice_chat_endpoint_rms"] == 20
    assert cfg.data["voice_chat_endpoint_long_ms"] == 800


def test_set_normalizes_context_keys_and_marks_explicit_backend(tmp_path):
    cfg = Config(base=tmp_path)
    cfg.set("voice_chat_context_turns", "abc")
    assert cfg.data["voice_chat_context_turns"] == 12
    cfg.set("voice_chat_context_turns", 120)
    assert cfg.data["voice_chat_context_turns"] == 60
    cfg.set("voice_chat_context_chars", 200)
    assert cfg.data["voice_chat_context_chars"] == 1000
    cfg.set("voice_chat_tts_backend_explicit", "false")
    assert cfg.data["voice_chat_tts_backend_explicit"] is False
    cfg.set("voice_chat_tts_backend", "doubao_cloud")
    assert cfg.data["voice_chat_tts_backend_explicit"] is True


# ---------------------------------------------------------------- 设置页新行 / 范围


class StubConfig:
    def __init__(self, data=None):
        self.data = dict(data or {})
        self.writes = []

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.writes.append((key, value))
        self.data[key] = value


@pytest.fixture(scope="module", autouse=True)
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    from pet.voice_chat import settings_page

    monkeypatch.setattr(settings_page, "input_devices", lambda: [])
    monkeypatch.setattr(settings_page, "output_devices", lambda: [])
    monkeypatch.setattr(settings_page.tts_secrets, "get", lambda ref: "")
    monkeypatch.setattr(settings_page.tts_secrets, "persisted", lambda ref: False)
    monkeypatch.setattr(settings_page.tts_secrets, "set", lambda ref, value: True)
    monkeypatch.setattr(settings_page.tts_secrets, "clear", lambda ref: None)


def _page(data=None):
    from pet.voice_chat.settings_page import VoiceChatSettingsPage

    cfg = StubConfig(data)
    page = VoiceChatSettingsPage(cfg)
    return page, cfg


def test_settings_page_context_rows_and_rms_minimum():
    page, cfg = _page()
    try:
        assert page.endpoint_rms_spin.minimum() == 20
        assert page.rows["voice_chat_context_turns"] is not None
        assert page.rows["voice_chat_context_chars"] is not None
        assert page.context_turns_spin.minimum() == 1
        assert page.context_turns_spin.maximum() == 60
        assert page.context_turns_spin.value() == 12
        assert page.context_chars_spin.minimum() == 1000
        assert page.context_chars_spin.maximum() == 50000
        assert page.context_chars_spin.value() == 4000
        assert page.context_chars_spin.singleStep() == 500
        assert cfg.writes == []
    finally:
        page.close()


def test_settings_page_reads_and_writes_context_keys():
    page, cfg = _page({
        "voice_chat_context_turns": 24,
        "voice_chat_context_chars": 8000,
        "voice_chat_endpoint_rms": 5,
    })
    try:
        assert page.context_turns_spin.value() == 24
        assert page.context_chars_spin.value() == 8000
        assert page.endpoint_rms_spin.value() == 20, "低于下限回落到 20"
        page.context_turns_spin.setValue(30)
        page.context_chars_spin.setValue(12000)
        page.apply_behavior_to_config()
        assert cfg.data["voice_chat_context_turns"] == 30
        assert cfg.data["voice_chat_context_chars"] == 12000
        assert "voice_chat_context_turns" in dict(cfg.writes)
        assert "voice_chat_context_chars" in dict(cfg.writes)
    finally:
        page.close()


def test_settings_page_context_rows_in_behavior_group():
    page, _cfg = _page()
    try:
        behavior = set(page.behavior_widgets())
        for widget in page.behavior_widgets():
            behavior.update(widget.findChildren(type(page.rows["voice_chat_enabled"])))
        ids = {id(w) for w in behavior}
        for key in ("voice_chat_context_turns", "voice_chat_context_chars"):
            assert id(page.rows[key]) in ids
    finally:
        page.close()
