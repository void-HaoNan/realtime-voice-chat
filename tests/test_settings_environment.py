# -*- coding: utf-8 -*-
"""更新页「本机环境检查」面板 + 重开设置向导入口（2026-12-19，Q7 C）。"""
from __future__ import annotations

import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pet import settings_environment as env_mod  # noqa: E402
from pet.config import Config  # noqa: E402
from pet.update_settings import UpdatePage  # noqa: E402


def _qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module", autouse=True)
def _ensure_qapp():
    app = _qapp()
    yield app
    app.processEvents()


class _StubConfig:
    def __init__(self, data=None, directory=""):
        self.data = dict(data or {})
        self.dir = directory
        self.writes = []

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.writes.append((key, value))
        self.data[key] = value


def test_format_gpu_cache_states():
    assert "尚未检测" in env_mod.format_gpu_cache(_StubConfig({}))
    assert "推荐本地" in env_mod.format_gpu_cache(_StubConfig({
        "voice_chat_hw_gpu_name": "NVIDIA GeForce RTX 4060",
        "voice_chat_hw_vram_mb": 8192,
    }))
    assert "建议使用云端" in env_mod.format_gpu_cache(_StubConfig({
        "voice_chat_hw_gpu_name": "Intel UHD Graphics",
        "voice_chat_hw_vram_mb": 1024,
    }))
    assert "未检测到可用显卡" in env_mod.format_gpu_cache(_StubConfig({
        "voice_chat_hw_gpu_name": "",
        "voice_chat_hw_vram_mb": 0,
    }))


def test_format_gpu_result_handles_failures_and_unknowns():
    assert "检测失败" in env_mod.format_gpu_result(None)
    assert "检测失败" in env_mod.format_gpu_result({"ok": False, "error": "nvidia-smi 缺失"})
    assert "nvidia-smi 缺失" in env_mod.format_gpu_result({"ok": False, "error": "nvidia-smi 缺失"})
    assert "检测失败" in env_mod.format_gpu_result("bad")
    assert "未检测到可用显卡" in env_mod.format_gpu_result({"gpu_name": "", "vram_mb": 0})
    assert "推荐本地" in env_mod.format_gpu_result({
        "gpu_name": "NVIDIA GeForce RTX 4060", "vram_mb": 8192,
        "local_recommended": True,
    })


def test_format_disk_free_reads_existing_dir_and_handles_empty(tmp_path):
    text, directory = env_mod.format_disk_free(tmp_path)
    assert "GB" in text
    assert directory == str(tmp_path)
    text, _ = env_mod.format_disk_free("")
    assert "无法读取" in text


def test_panel_refreshes_cached_values_and_rechecks_gpu_in_background(tmp_path):
    config = _StubConfig({
        "voice_chat_hw_gpu_name": "NVIDIA GeForce RTX 4060",
        "voice_chat_hw_vram_mb": 8192,
    }, directory=str(tmp_path))
    calls = []

    def fake_probe():
        calls.append(1)
        return {"gpu_name": "NVIDIA GeForce RTX 4070", "vram_mb": 12288,
                "local_recommended": True}

    panel = env_mod.EnvironmentCheckPanel(config, gpu_probe=fake_probe)
    try:
        assert panel.objectName() == "environmentCheckPanel"
        assert panel.findChild(type(panel.recheck_button), "environmentRecheck") is not None
        assert "RTX 4060" in panel.gpu_label.text()
        assert "GB" in panel.disk_label.text()
        assert panel.asr_banner is not None and panel.tts_banner is not None

        panel.recheck()
        deadline = 5.0
        while deadline > 0 and "RTX 4070" not in panel.gpu_label.text():
            _qapp().processEvents()
            time.sleep(0.01)
            deadline -= 0.01
        assert calls == [1]
        assert "RTX 4070" in panel.gpu_label.text()
        assert config.writes == [], "环境检查面板只读，不写配置"
    finally:
        panel.deleteLater()
        _qapp().processEvents()


def test_panel_gpu_probe_failure_shows_readable_label():
    def boom():
        raise RuntimeError("探测程序崩溃")

    panel = env_mod.EnvironmentCheckPanel(_StubConfig({}), gpu_probe=boom)
    try:
        panel.recheck()
        deadline = 5.0
        while deadline > 0 and "检测失败" not in panel.gpu_label.text():
            _qapp().processEvents()
            time.sleep(0.01)
            deadline -= 0.01
        assert "检测失败" in panel.gpu_label.text()
        assert "探测程序崩溃" in panel.gpu_label.text()
    finally:
        panel.deleteLater()
        _qapp().processEvents()


def test_update_page_mounts_environment_panel_without_writing_config(tmp_path):
    config = Config(tmp_path)
    before = config.path.read_bytes() if config.path.exists() else None
    page = UpdatePage(config, include_chat=False)
    try:
        panel = page.findChild(env_mod.EnvironmentCheckPanel)
        assert panel is not None
        assert panel.gpu_label.text().startswith("显卡：")
        assert panel.disk_label.text().startswith("磁盘可用空间：")
        after = config.path.read_bytes() if config.path.exists() else None
        assert after == before
    finally:
        page.close()


def test_update_page_reopen_onboarding_handles_missing_module(tmp_path, monkeypatch):
    _qapp()
    page = UpdatePage(Config(tmp_path), include_chat=False)
    try:
        button = page.findChild(type(page.onboarding_button), "reopenOnboardingButton")
        assert button is not None
        assert button.text() == "重新打开设置向导"
        monkeypatch.setitem(sys.modules, "pet.onboarding_wizard", None)
        button.click()
        _qapp().processEvents()
        assert page.onboarding_hint_label.isHidden() is False
        assert "暂不可用" in page.onboarding_hint_label.text()
    finally:
        page.close()


def test_update_page_reopen_onboarding_calls_wizard_with_config_and_parent(tmp_path, monkeypatch):
    _qapp()
    calls = []

    class _FakeModule:
        @staticmethod
        def open_onboarding_wizard(config, parent):
            calls.append((config, parent))

    monkeypatch.setitem(sys.modules, "pet.onboarding_wizard", _FakeModule)
    page = UpdatePage(Config(tmp_path), include_chat=False)
    try:
        page.onboarding_button.click()
        _qapp().processEvents()
        assert calls and calls[0][0] is page.config
        assert calls[0][1] is page.window()
        assert page.onboarding_hint_label.isHidden() is True
    finally:
        page.close()
