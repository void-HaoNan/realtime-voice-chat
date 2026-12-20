# -*- coding: utf-8 -*-
"""气泡 UI 优化回归：吐气水泡安全区、按钮分层、玻璃描边、思考三点与进出场动效。"""
from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPointF, QRect, QRectF
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import pet.speech_bubble as sb
from pet.speech_bubble import BUBBLE_STYLE_PRESETS, PetSpeechBubble


def _app():
    return QApplication.instance() or QApplication([])


def _wait_until(pred, timeout_ms=5000, step_ms=10):
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        if pred():
            return True
        QTest.qWait(step_ms)
    return bool(pred())


def test_glass_style_has_outer_light_ring():
    ring = sb.bubble_surface_ring(BUBBLE_STYLE_PRESETS["glass_right"])
    assert ring is not None
    assert ring.alpha() > 0
    assert ring.lightness() > 180
    assert sb.bubble_surface_ring(BUBBLE_STYLE_PRESETS["classic_top"]) is None


def test_breath_short_sentence_stays_on_one_line():
    _app()
    bubble = PetSpeechBubble(style_id="breath_bubble")
    text = "好的，已经帮你打开设置了。"
    try:
        bubble.show_text(text, QRect(500, 400, 120, 120), 3200, pet_scale=1.0)
        _app().processEvents()
        assert "\n" not in bubble.label.text()
        metrics = bubble.label.fontMetrics()
        assert bubble.label.width() >= metrics.horizontalAdvance(text) - 4
        assert bubble.width() <= 320
    finally:
        bubble.dismiss()


def test_breath_interactive_buttons_stay_inside_bubble_and_wrap():
    _app()
    bubble = PetSpeechBubble(style_id="breath_bubble")
    clicks = []
    try:
        bubble.show_text(
            "要执行这个操作吗？",
            QRect(500, 400, 120, 120),
            0,
            sticky=True,
            buttons=[("同意", lambda: clicks.append("yes")),
                     ("拒绝", lambda: clicks.append("no")),
                     ("稍后提醒", lambda: clicks.append("later"))],
            pet_scale=0.8,
        )
        _app().processEvents()
        main = bubble._main_bubble_path.boundingRect()
        label_rect = QRectF(bubble.label.geometry())
        assert main.contains(label_rect.center())
        row_rect = bubble._button_row.geometry()
        assert row_rect.left() >= 0 and row_rect.right() <= bubble.width()
        for btn in bubble._interactive_buttons:
            geo = btn.geometry()
            mapped = QRectF(btn.mapTo(bubble, btn.rect().topLeft()), geo.size())
            assert geo.right() <= bubble._button_row.width()
            assert main.adjusted(1, 1, -1, -1).contains(mapped), mapped
        assert len(bubble._interactive_buttons) == 3
        bubble._interactive_buttons[0].click()
        assert clicks == ["yes"]
    finally:
        bubble.dismiss()


def test_breath_interactive_many_buttons_wrap_inside_canvas():
    _app()
    bubble = PetSpeechBubble(style_id="breath_bubble")
    try:
        buttons = [(f"选项 {i}", lambda: None) for i in range(8)]
        bubble.show_text("请选择下一步操作：", QRect(500, 400, 120, 120), 0,
                         sticky=True, buttons=buttons, pet_scale=1.0)
        _app().processEvents()
        assert len(bubble._interactive_buttons) == 8
        ys = {btn.geometry().top() for btn in bubble._interactive_buttons}
        assert len(ys) >= 2, "按钮放不下时应自动换行"
        main = bubble._main_bubble_path.boundingRect()
        for btn in bubble._interactive_buttons:
            geo = btn.geometry()
            mapped = QRectF(btn.mapTo(bubble, btn.rect().topLeft()), geo.size())
            assert main.adjusted(1, 1, -1, -1).contains(mapped), mapped
        assert bubble.width() <= 320
    finally:
        bubble.dismiss()


def test_button_hierarchy_primary_danger_secondary_and_explicit_kind():
    _app()
    bubble = PetSpeechBubble(style_id="paper_left")
    try:
        bubble.show_text(
            "要执行这个操作吗？", QRect(500, 400, 120, 120), 0, sticky=True,
            buttons=[("同意", lambda: None), ("拒绝", lambda: None),
                     ("稍后提醒", lambda: None)],
        )
        kinds = [btn.property("buttonKind") for btn in bubble._interactive_buttons]
        assert kinds == ["primary", "danger", "secondary"]
        assert sb.classify_bubble_button("允许一次") == "primary"
        assert sb.classify_bubble_button("不同意") == "danger"
        assert sb.classify_bubble_button("再看看") == "secondary"
        assert sb.classify_bubble_button("自定义", 0, "danger") == "danger"
        bubble.dismiss()
        bubble.show_text(
            "显式类型", QRect(500, 400, 120, 120), 0, sticky=True,
            buttons=[("自定义", lambda: None, "primary")],
        )
        assert bubble._interactive_buttons[0].property("buttonKind") == "primary"
    finally:
        bubble.dismiss()


def test_thinking_state_shows_three_dots_and_animation(monkeypatch):
    _app()
    bubble = PetSpeechBubble(style_id="soft_blue_top")
    try:
        monkeypatch.setattr(sb, "animations_enabled", lambda: False)
        bubble.show_thinking(QRect(500, 400, 120, 120), sticky=True)
        _app().processEvents()
        assert bubble._content_kind == "thinking"
        assert bubble._thinking_widget.isVisible()
        assert bubble._thinking_widget.dot_count == 3
        assert not bubble._thinking_widget._timer.isActive()
        assert bubble.label.isHidden()
        monkeypatch.setattr(sb, "animations_enabled", lambda: True)
        bubble.show_thinking(QRect(500, 400, 120, 120), sticky=True)
        assert bubble._thinking_widget._timer.isActive()
        before = bubble._thinking_widget.phase
        bubble._thinking_widget._advance()
        assert bubble._thinking_widget.phase != before
        bubble.show_text("完成", QRect(500, 400, 120, 120), 2000)
        assert bubble._thinking_widget.isHidden()
        assert not bubble._thinking_widget._timer.isActive()
    finally:
        bubble.dismiss()


def test_enter_and_exit_animations_respect_motion(monkeypatch):
    _app()
    monkeypatch.setattr(sb, "BUBBLE_ENTER_MS", 1)
    monkeypatch.setattr(sb, "BUBBLE_EXIT_MS", 1)
    monkeypatch.setattr(sb, "animations_enabled", lambda: True)
    bubble = PetSpeechBubble(style_id="classic_top")
    hidden = []
    bubble.hidden_signal.connect(lambda: hidden.append(True))
    try:
        bubble.show_text("进场", QRect(500, 400, 120, 120), 60000)
        assert bubble._enter_anim is not None
        assert _wait_until(lambda: bubble._enter_anim is None)
        assert abs(bubble.windowOpacity() - 1.0) < 0.01
        bubble._on_hide_timeout()
        assert bubble._exit_anim is not None
        assert _wait_until(lambda: not bubble.isVisible())
        assert hidden == [True]
        assert abs(bubble.windowOpacity() - 1.0) < 0.01
    finally:
        bubble.dismiss()
    monkeypatch.setattr(sb, "animations_enabled", lambda: False)
    instant = PetSpeechBubble(style_id="classic_top")
    try:
        instant.show_text("无动效", QRect(500, 400, 120, 120), 60000)
        assert instant._enter_anim is None
        assert abs(instant.windowOpacity() - 1.0) < 0.01
        instant._on_hide_timeout()
        assert not instant.isVisible()
    finally:
        instant.dismiss()
