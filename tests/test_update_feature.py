# -*- coding: utf-8 -*-
"""自动更新功能的 UI/进程接线回归。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")


def _qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_settings_has_version_footer_and_update_page(tmp_path, monkeypatch):
    import pet.modern_settings_dialog as settings_mod
    from pet.config import Config

    _qapp()
    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)
    dialog = settings_mod.ModernSettingsDialog(Config(tmp_path), include_ai=False)
    try:
        labels = [dialog.sidebar.item(i).text() for i in range(dialog.sidebar.count())]
        assert labels[-1] == "更新"
        assert dialog.version_footer.objectName() == "settingsVersion"
        assert dialog.version_footer.text().startswith("版本 v")
        assert dialog.update_page.findChild(settings_mod.QPushButton, "checkUpdateButton") is not None
        assert dialog.update_page.findChild(settings_mod.QPushButton, "installUpdateButton") is not None
        assert dialog.select_page("更新") is True
        assert dialog.sidebar.currentItem().text() == "更新"
    finally:
        dialog.close()


def test_settings_update_page_does_not_write_config(tmp_path, monkeypatch):
    from pet import updater
    from pet.config import Config
    from pet.update_settings import UpdatePage

    _qapp()
    config = Config(tmp_path)
    before = config.path.read_bytes() if config.path.exists() else None
    page = UpdatePage(config, include_chat=False)
    # 模拟版本必须比当前 __version__ 新（版本号会随发布上涨，写死必腐坏）
    from pet import __version__ as _cur
    _parts = [int(x) for x in _cur.split(".")]
    _parts[-1] += 1
    newer = ".".join(str(x) for x in _parts)
    release = {
        "version": newer,
        "notes": "notes",
        "assets": {},
        "asset_details": {},
        "html_url": "https://github.com/MerZlin/dsh-pet-indesktop/releases",
    }
    page._on_check_finished(release)
    assert page.status_label.text().startswith(f"发现 v{newer}")
    after = config.path.read_bytes() if config.path.exists() else None
    assert after == before
    page.close()


def test_settings_process_page_deep_link_is_passed(tmp_path, monkeypatch):
    from pet.app import AppShell
    from pet.config import Config

    shell = AppShell.__new__(AppShell)
    shell.config = Config(tmp_path)
    shell._settings_process_running = lambda: False
    shell._settings_launch_pending = lambda: False
    shell._install_config_watcher = lambda: None
    shell._mark_settings_child = lambda active: None
    calls = []
    monkeypatch.setattr(
        shell,
        "_launch_settings_process",
        lambda instance=None, *, page=None: calls.append((instance, page)) or True,
    )
    instance = object()
    assert shell.open_settings_process(instance, page="更新") is True
    assert calls == [(instance, "更新")]


def test_failed_recheck_disables_install_and_resets_notes(tmp_path):
    from pet import __version__ as current
    from pet.config import Config
    from pet.update_settings import UpdatePage, _DEFAULT_NOTES_TEXT

    _qapp()
    page = UpdatePage(Config(tmp_path), include_chat=False)
    parts = [int(x) for x in current.split(".")]
    parts[-1] += 1
    newer = ".".join(str(x) for x in parts)
    page._on_check_finished({
        "version": newer,
        "notes": "新版本说明",
        "assets": {},
        "asset_details": {},
        "html_url": "https://github.com/MerZlin/dsh-pet-indesktop/releases",
    })
    page.install_button.setEnabled(True)
    page.progress.show()

    page._on_check_finished(RuntimeError("offline"))

    assert page.release is None
    assert page.install_button.isEnabled() is False
    assert page.notes_label.text() == _DEFAULT_NOTES_TEXT
    assert page.progress.isHidden()
    page.close()


def test_safe_emit_ignores_deleted_or_exploding_receiver(monkeypatch):
    from PySide6.QtCore import QObject

    import pet.update_settings as update_mod

    obj = QObject()
    obj.deleteLater()
    _qapp().processEvents()
    update_mod._safe_emit(obj, "destroyed")

    class _Signal:
        def emit(self, *args):
            raise RuntimeError("already deleted")

    class _Owner:
        check_finished = _Signal()

    monkeypatch.setattr(update_mod.shiboken6, "isValid", lambda owner: True)
    update_mod._safe_emit(_Owner(), "check_finished", None)
