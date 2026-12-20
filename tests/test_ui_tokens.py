# -*- coding: utf-8 -*-
"""设计 token 与动效开关：三处界面共用的取值口径。"""
from __future__ import annotations

from pet import ui_tokens


def test_light_and_dark_palettes_share_keys():
    assert set(ui_tokens.LIGHT_PALETTE) == set(ui_tokens.DARK_PALETTE)
    for key in ("accent", "bg_app", "text_1", "border", "success", "danger"):
        assert ui_tokens.LIGHT_PALETTE[key] != ui_tokens.DARK_PALETTE[key]


def test_palette_returns_copy():
    p = ui_tokens.palette(False)
    p["accent"] = "#000000"
    assert ui_tokens.LIGHT_PALETTE["accent"] != "#000000"


def test_animations_disabled_by_env_and_offscreen(monkeypatch):
    monkeypatch.setenv("PET_REDUCE_MOTION", "1")
    assert ui_tokens.animations_enabled() is False
    monkeypatch.setenv("PET_REDUCE_MOTION", "0")
    assert ui_tokens.animations_enabled() is True
    monkeypatch.delenv("PET_REDUCE_MOTION", raising=False)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    assert ui_tokens.animations_enabled() is False


def test_theme_override_env(monkeypatch):
    monkeypatch.setenv("PET_UI_THEME", "dark")
    assert ui_tokens.system_dark() is True
    monkeypatch.setenv("PET_UI_THEME", "light")
    assert ui_tokens.system_dark() is False
