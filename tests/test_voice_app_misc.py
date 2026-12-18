# -*- coding: utf-8 -*-
"""WP21 应用杂项回归：主窗偏移、overlay 气泡抑制、切角色回滚、自启同步、
Dock 菜单与清空上下文运行期同步。"""
from __future__ import annotations

import logging
import os
import weakref
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from pet import app as app_mod
from pet.app import AppShell, PetInstance
from pet.config import Config


@pytest.fixture(scope="module", autouse=True)
def _qapp():
    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


def test_primary_instance_receives_spawn_offset(tmp_path):
    shell = AppShell(QApplication.instance(), Config(base=tmp_path),
                     enable_chat=False, spawn_offset=5)
    try:
        assert shell.instance._spawn_offset == 0  # 兼容偏移不移动固定 slot0
    finally:
        app_mod._LIVE_SHELLS.discard(shell)


def test_overlay_settings_bubble_suppression_targets_overlay_shell():
    calls: list[bool] = []
    overlay = SimpleNamespace(
        set_bubble_suppressed=lambda value: calls.append(value))
    shell = SimpleNamespace(_overlay_shell=overlay, _settings_child_active=True)
    inst = PetInstance.__new__(PetInstance)
    inst.shell = shell
    inst.win = None
    inst.modern_settings_dialog = None
    inst.chat_settings_dialog = None

    inst._update_bubble_suppression_for_settings()
    assert calls == [True]

    shell._settings_child_active = False
    inst._update_bubble_suppression_for_settings()
    assert calls == [True, False]


class _SwitchShell:
    def __init__(self):
        self.enable_chat = False
        self.instance = None
        self.refreshed = 0

    def _refresh_tray_menu(self):
        self.refreshed += 1


class _OldWin:
    def __init__(self):
        self.agent_link_manager = object()
        self.proactive_watcher = object()
        self.detach_calls = 0

    def detach_decode_sessions(self):
        self.detach_calls += 1


def _switch_instance(tmp_path, monkeypatch):
    cfg = Config(base=tmp_path)
    cfg.set("character", "alpha")
    assert cfg.save() is True
    shell = _SwitchShell()
    inst = PetInstance.__new__(PetInstance)
    inst.shell = shell
    inst.config = cfg
    inst.slot_id = 0
    inst.win = _OldWin()
    inst.legacy_chat_window = None
    inst.modern_chat_window = None
    inst.chat_window = None
    inst.quick_chat = None
    shell.instance = inst
    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(app_mod, "_show_startup_error",
                        lambda title, message: errors.append((title, message)))
    return inst, cfg, errors


def test_switch_character_library_failure_rolls_back_and_keeps_old_window(
        tmp_path, monkeypatch):
    inst, cfg, errors = _switch_instance(tmp_path, monkeypatch)
    old_win = inst.win
    old_agent = old_win.agent_link_manager
    old_proactive = old_win.proactive_watcher

    def boom(_character_id):
        raise RuntimeError("library failed")

    inst._create_library = boom
    inst.switch_character("beta")

    assert cfg.get("character") == "alpha"
    assert inst.win is old_win
    assert old_win.agent_link_manager is old_agent
    assert old_win.proactive_watcher is old_proactive
    assert old_win.detach_calls == 0
    assert errors and errors[0][0] == "切换角色失败"


def test_switch_character_build_failure_rolls_back_and_keeps_old_window_bound(
        tmp_path, monkeypatch):
    inst, cfg, errors = _switch_instance(tmp_path, monkeypatch)
    old_win = inst.win
    old_agent = old_win.agent_link_manager
    old_proactive = old_win.proactive_watcher
    inst._create_library = lambda _character_id: object()

    def boom(*_args, **_kwargs):
        raise RuntimeError("build failed")

    inst._build_window = boom
    inst.switch_character("beta")

    assert cfg.get("character") == "alpha"
    assert inst.win is old_win
    assert old_win.agent_link_manager is old_agent
    assert old_win.proactive_watcher is old_proactive
    assert old_win.detach_calls == 0
    assert errors and errors[0][0] == "切换角色失败"


def test_set_autostart_failure_syncs_wanted_to_real_system_state(tmp_path, monkeypatch):
    cfg = Config(base=tmp_path)
    cfg.set("autostart_wanted", False)
    assert cfg.save() is True
    inst = PetInstance.__new__(PetInstance)
    inst.config = cfg
    inst.win = None
    bubbles: list[str] = []
    target = SimpleNamespace(show_bubble=lambda text, **_k: bubbles.append(text))
    monkeypatch.setattr(app_mod.autostart_mod, "set_enabled", lambda _enabled: False)
    monkeypatch.setattr(app_mod.autostart_mod, "is_enabled", lambda: False)

    assert inst._set_autostart(True, win=target) is False
    assert cfg.get("autostart_wanted") is False
    assert Config(base=tmp_path).get("autostart_wanted") is False
    assert bubbles and "失败" in bubbles[0]

    monkeypatch.setattr(app_mod.autostart_mod, "set_enabled", lambda _enabled: True)
    monkeypatch.setattr(app_mod.autostart_mod, "is_enabled", lambda: True)
    assert inst._set_autostart(True, win=target) is True
    assert cfg.get("autostart_wanted") is True
    assert Config(base=tmp_path).get("autostart_wanted") is True


def test_macos_dock_menu_shows_overlay_pet_and_uses_request_app_quit(monkeypatch):
    qapp = QApplication.instance() or QApplication([])
    controller = AppShell.__new__(AppShell)
    controller.app = qapp
    controller.enable_chat = False
    controller.instance = PetInstance.__new__(PetInstance)
    controller.instance.win = None
    selected: list[int] = []
    controller._overlay_shell = SimpleNamespace(
        select_slot=lambda slot: selected.append(slot) or True)
    quits: list[str] = []
    controller.request_app_quit = lambda: quits.append("request_app_quit")
    monkeypatch.setattr(app_mod.sys, "platform", "darwin")

    menu = controller._install_macos_dock_menu()
    try:
        next(a for a in menu.actions() if a.text() == "显示桌宠").trigger()
        assert selected == [0]
        next(a for a in menu.actions() if a.text() == "退出").trigger()
        assert quits == ["request_app_quit"]
    finally:
        menu.close()
        qapp.processEvents()



class _FakeVoiceService:
    def __init__(self):
        self.cleared = 0
        self._history = [{"role": "user", "content": "旧问"},
                         {"role": "assistant", "content": "旧答"}]

    def clear_history(self):
        self.cleared += 1
        self._history = []


def _bare_shell_with_voice(tmp_path):
    shell = AppShell.__new__(AppShell)
    shell.config = Config(base=tmp_path)
    shell.voice_chat_service = _FakeVoiceService()
    shell._voice_chat_started = True
    return shell


def test_context_clear_marker_consumed_and_clears_live_history(tmp_path):
    from pet.voice_chat.settings_page import CONTEXT_CLEAR_MARKER_NAME

    shell = _bare_shell_with_voice(tmp_path)
    marker = shell.config.dir / CONTEXT_CLEAR_MARKER_NAME
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("1", encoding="utf-8")

    assert shell._consume_voice_chat_context_clear_marker() is True
    assert not marker.exists()
    assert shell.voice_chat_service.cleared == 1
    assert shell.voice_chat_service._history == []


def test_context_file_removal_also_clears_live_history(tmp_path):
    from realtime_voice_chat import context

    shell = _bare_shell_with_voice(tmp_path)
    path = shell.config.dir / context.CONTEXT_FILE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    context.write_history(path, [{"role": "user", "content": "旧"}])
    shell._voice_chat_context_present = True
    path.unlink()

    shell._sync_voice_chat_context_presence()
    assert shell.voice_chat_service.cleared == 1
    assert shell._voice_chat_context_present is False


def test_notify_voice_chat_context_cleared_fans_out_to_live_shells(tmp_path, monkeypatch):
    shell = _bare_shell_with_voice(tmp_path)
    monkeypatch.setattr(app_mod, "_LIVE_SHELLS", weakref.WeakSet([shell]))
    assert app_mod._notify_voice_chat_context_cleared() is True
    assert shell.voice_chat_service.cleared == 1
