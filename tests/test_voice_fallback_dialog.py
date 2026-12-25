# -*- coding: utf-8 -*-
"""本地语音服务回退弹窗：非阻塞展示、按钮回调与关闭（offscreen）。"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QPushButton

from pet import voice_fallback_dialog as vfd
from pet.voice_fallback import FallbackPrompt


@pytest.fixture(scope="module", autouse=True)
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


def _prompt(message="本地语音识别不可用：服务启动失败。\n\n是否切换到豆包云，或重试本地语音服务？"):
    return FallbackPrompt(
        kinds=("asr",),
        affected=("asr",),
        reason_code="asr_service_failed",
        user_message=message,
        previous_asr_backend="qwen3",
        previous_tts_backend="doubao_cloud",
    )


def test_dialog_shows_message_and_is_modeless():
    dialog = vfd.VoiceFallbackDialog(_prompt())
    try:
        assert dialog.windowTitle() == "本地语音服务不可用"
        assert dialog.isModal() is False
        assert dialog.message_label.wordWrap() is True
        assert "本地语音识别不可用" in dialog.message_label.text()
        assert "豆包云" in dialog.message_label.text()
        buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
        assert {"切到豆包云", "重试本地", "稍后再说"} <= set(buttons)
    finally:
        dialog.deleteLater()
        QApplication.processEvents()


def test_switch_cloud_button_calls_callback_and_closes():
    calls = []
    dialog = vfd.VoiceFallbackDialog(
        _prompt(), on_switch_cloud=lambda: calls.append("cloud"))
    try:
        dialog.show()
        dialog.switch_cloud_button.click()
        assert calls == ["cloud"]
        assert dialog.isVisible() is False
    finally:
        dialog.deleteLater()
        QApplication.processEvents()


def test_retry_local_button_calls_callback_and_closes():
    calls = []
    dialog = vfd.VoiceFallbackDialog(
        _prompt(), on_retry_local=lambda: calls.append("retry"))
    try:
        dialog.show()
        dialog.retry_local_button.click()
        assert calls == ["retry"]
        assert dialog.isVisible() is False
    finally:
        dialog.deleteLater()
        QApplication.processEvents()


def test_later_button_calls_callback_and_closes():
    calls = []
    dialog = vfd.VoiceFallbackDialog(
        _prompt(), on_later=lambda: calls.append("later"))
    try:
        dialog.show()
        dialog.later_button.click()
        assert calls == ["later"]
        assert dialog.isVisible() is False
    finally:
        dialog.deleteLater()
        QApplication.processEvents()


def test_vram_shortage_prompt_uses_vram_title():
    prompt = FallbackPrompt(
        kinds=("tts",),
        affected=("tts",),
        reason_code="gpu_gate",
        user_message="本地语音合成不可用：NVIDIA 空闲显存不足 5GB（当前可用约 4.0GB）",
        previous_asr_backend="doubao_cloud",
        previous_tts_backend="gpt_sovits",
    )
    dialog = vfd.VoiceFallbackDialog(prompt)
    try:
        assert dialog.windowTitle() == vfd.VRAM_DIALOG_TITLE
        assert dialog.title_label.text() == vfd.VRAM_DIALOG_TITLE
        assert "显存不足" in dialog.title_label.text()
        # 更新为普通失败提示时标题回到通用标题
        dialog.update_prompt(_prompt())
        assert dialog.windowTitle() == vfd.DIALOG_TITLE
        assert dialog.title_label.text() == vfd.DIALOG_TITLE
    finally:
        dialog.deleteLater()
        QApplication.processEvents()


def test_none_callbacks_are_safe_and_update_prompt_refreshes_text():
    dialog = vfd.VoiceFallbackDialog(_prompt("旧文案"))
    try:
        dialog.switch_cloud_button.click()
        assert dialog.isVisible() is False
        dialog2 = vfd.VoiceFallbackDialog(_prompt("旧文案"))
        try:
            dialog2.update_prompt(_prompt("新文案：本地语音合成不可用"))
            assert "新文案" in dialog2.message_label.text()
            dialog2.retry_local_button.click()
            dialog2.later_button.click()
        finally:
            dialog2.deleteLater()
    finally:
        dialog.deleteLater()
        QApplication.processEvents()
