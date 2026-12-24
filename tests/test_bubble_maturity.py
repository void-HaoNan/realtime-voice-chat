# -*- coding: utf-8 -*-
"""气泡成熟度回归：Markdown 规整、纯文本 label、分页预算与常驻/交互翻页。"""
from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QFontMetrics
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

import pet.speech_bubble as sb
from pet.speech_bubble import (
    PAGE_AUTO_MAX_PAGES,
    PAGE_AUTO_MAX_TOTAL_MS,
    PAGE_RETURN_PAUSE_MS,
    SECTION_HEADER_LABEL,
    SECTION_HINT_LABEL,
    PetSpeechBubble,
    append_continuation_marker,
    bounded_bubble_pages,
)
from pet.speech_bubble_text import (
    normalize_bubble_text,
    page_dwell_ms,
    page_dwells_ms,
)


def _app():
    return QApplication.instance() or QApplication([])


def _anchor() -> QRect:
    return QRect(0, 0, 120, 120)


def _wait_until(predicate, timeout_ms: int = 5000, step_ms: int = 10) -> bool:
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        if predicate():
            return True
        QTest.qWait(step_ms)
    return bool(predicate())


LONG_TEXT = "主人～DSH开始干活啦，人家会帮您盯着它的～" * 50


# ============================================================================
# F1：Markdown → 气泡纯文本（代码/URL/标识符/算式不得被破坏）
# ============================================================================

@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "使用 `snake_case_name` 和 **加粗** 以及 [文档](https://example.com/a_b_c)",
            "使用 snake_case_name 和 加粗 以及 文档",
        ),
        ("2*3=6", "2*3=6"),
        ("a * b", "a * b"),
        (
            "https://example.com/a_b_c?x=1_2&y=~foo",
            "https://example.com/a_b_c?x=1_2&y=~foo",
        ),
        ("```python\nmy_var = 2*3\n```", "my_var = 2*3"),
        ("```kotlin\nval x = 1\nval y = 2", "val x = 1 val y = 2"),
        ('[文档](https://example.com/a_b_c "标题")', "文档"),
        ("![示意图](https://example.com/a.png) 说明", "示意图 说明"),
        ("<https://example.com/a_b>", "https://example.com/a_b"),
        ("**加粗** 和 *斜体* 和 __重点__ 和 ~~删除~~", "加粗 和 斜体 和 重点 和 删除"),
        ("# 标题\n- 第一项\n- 第二项\n> 引用", "标题 • 第一项 • 第二项 引用"),
        ("`2*3` 保持原样", "2*3 保持原样"),
        ("| 列A | 列B |\n|---|---|\n| 1 | 2 |", "列A 列B 1 2"),
        (r"转义 \*星号\* 与 \_下划线\_", "转义 *星号* 与 _下划线_"),
        ("**带 `a_b` 的代码**", "带 a_b 的代码"),
    ],
)
def test_normalize_bubble_text_protects_code_urls_math_and_markdown(raw, expected):
    assert normalize_bubble_text(raw) == expected


def test_normalize_bubble_text_strips_llm_html_tags_and_breaks():
    assert normalize_bubble_text("<b>粗体</b><br>第二行") == "粗体 第二行"
    assert normalize_bubble_text("x<br>y<br>z") == "x y z"
    assert normalize_bubble_text("<b>开头</b>正文") == "开头正文"


def test_normalize_bubble_text_keep_breaks_preserves_lines_and_code():
    raw = "# 标题\n\n- 项 `a_b`\n```python\nmy_var = 1\n```"
    assert normalize_bubble_text(raw, keep_breaks=True) == "标题\n• 项 a_b\nmy_var = 1"


def test_normalize_bubble_text_ignores_user_nul_bytes():
    assert normalize_bubble_text("a\x00b `x_y`") == "ab x_y"


def test_normalize_bubble_text_keeps_word_joiner():
    marked = "余\u2060额\u2060 \u2060¥1.00"
    assert normalize_bubble_text(marked) == marked


# ============================================================================
# F2：label 一律纯文本（<br>/<b> 不再被当富文本排版）
# ============================================================================

def test_bubble_labels_use_plain_text_format():
    _app()
    bubble = PetSpeechBubble(style_id="classic_top")
    try:
        assert bubble.label.textFormat() == Qt.TextFormat.PlainText
        assert bubble._subtitle_label.textFormat() == Qt.TextFormat.PlainText
        assert bubble._page_indicator.textFormat() == Qt.TextFormat.PlainText
    finally:
        bubble.dismiss()

    bubble = PetSpeechBubble(style_id="classic_top")
    try:
        bubble.show_text(
            "正文",
            _anchor(),
            3200,
            sticky=True,
            buttons=[
                (SECTION_HEADER_LABEL, "<b>小节</b>"),
                (SECTION_HINT_LABEL, "<br>提示"),
                ("同意", lambda: None),
            ],
        )
        labels = bubble._button_row.findChildren(QLabel)
        assert labels, "结构化交互行应创建标题/提示 QLabel"
        for label in labels:
            assert label.textFormat() == Qt.TextFormat.PlainText
    finally:
        bubble.dismiss()


def test_html_like_reply_uses_plain_layout_height():
    _app()
    bubble = PetSpeechBubble(style_id="classic_top")
    try:
        bubble.show_text("x<br>y<br>z", _anchor(), 3200)
        metrics = QFontMetrics(bubble.label.font())
        assert bubble.label.text() == "x y z"
        assert bubble.label.height() == max(20, metrics.lineSpacing() + 2)
    finally:
        bubble.dismiss()


# ============================================================================
# F3：分页预算、截断提示、sticky 播放与交互翻页
# ============================================================================

def test_bounded_bubble_pages_caps_count_and_total_budget():
    page = "字" * 70  # dwell = 1200 + 70*60 = 5400ms
    pages = [page for _ in range(10)]
    shown, total = bounded_bubble_pages(pages, max_pages=10, max_total_ms=24000)
    assert total == 10
    assert len(shown) == 4  # 4 * 5400 = 21600 <= 24000 < 5 * 5400
    shown, total = bounded_bubble_pages(pages, max_pages=10, max_total_ms=12000)
    assert len(shown) == 2
    shown, total = bounded_bubble_pages(pages, max_pages=3)
    assert len(shown) == 3
    assert bounded_bubble_pages([]) == ([], 0)
    single = ["只有一页"]
    assert bounded_bubble_pages(single) == (single, 1)
    assert page_dwell_ms(page) == 5400
    assert page_dwells_ms(pages[:2])[-1] == 5400 + PAGE_RETURN_PAUSE_MS


def test_append_continuation_marker_fits_width():
    _app()
    bubble = PetSpeechBubble(style_id="classic_top")
    try:
        bubble.show_text("宽" * 40, _anchor(), 2000)
        metrics = QFontMetrics(bubble.label.font())
        width = metrics.horizontalAdvance("宽" * 12)
        marked = append_continuation_marker(metrics, "宽" * 12, width)
        assert marked.endswith("…")
        for line in marked.split("\n"):
            assert metrics.horizontalAdvance(line) <= width
    finally:
        bubble.dismiss()


@pytest.mark.parametrize("length", [1100, 2200])
def test_long_bubble_auto_paging_is_bounded_with_visible_continuation(length):
    _app()
    bubble = PetSpeechBubble(style_id="classic_top")
    text = ("主人～DSH开始干活啦，人家会帮您盯着它的～" * ((length // 22) + 1))[:length]
    try:
        bubble.show_text(text, _anchor())
        assert len(bubble._pages) > 1
        assert len(bubble._pages) <= PAGE_AUTO_MAX_PAGES
        assert bubble._truncated_total_pages > len(bubble._pages)
        assert sum(bubble._page_dwells) <= PAGE_AUTO_MAX_TOTAL_MS + PAGE_RETURN_PAUSE_MS
        assert bubble._hide_total_ms <= PAGE_AUTO_MAX_TOTAL_MS + PAGE_RETURN_PAUSE_MS
        assert bubble._pages[-1].endswith("…")
        indicator = bubble._page_indicator.text()
        assert f"共 {bubble._truncated_total_pages} 页" in indicator
        metrics = QFontMetrics(bubble.label.font())
        for page in bubble._pages:
            for line in page.split("\n"):
                assert metrics.horizontalAdvance(line) <= bubble.label.width()
        # 仍可自动翻到最后一页（截断后的末页）并停住
        bubble._on_page_timeout()
        assert bubble._page_index == 1
        while bubble._page_index < len(bubble._pages) - 1:
            bubble._on_page_timeout()
        bubble._on_page_timeout()
        assert bubble._page_index == len(bubble._pages) - 1
    finally:
        bubble.dismiss()


def test_short_bubble_single_page_dwell_is_unchanged():
    _app()
    bubble = PetSpeechBubble(style_id="classic_top")
    try:
        bubble.show_text("短文本", _anchor(), 3200)
        assert bubble._hide_total_ms == 3200
        assert bubble._hide_timer.isActive() is True
        assert bubble._pages == []
        assert bubble._page_indicator.isHidden() is True
        assert bubble.label.text() == "短文本"
        assert page_dwell_ms("短") == 2500
    finally:
        bubble.dismiss()


def test_sticky_long_bubble_plays_all_pages_without_auto_hide(monkeypatch):
    _app()
    monkeypatch.setattr(sb, "PAGE_FADE_OUT_MS", 1)
    monkeypatch.setattr(sb, "PAGE_FADE_IN_MS", 1)
    bubble = PetSpeechBubble(style_id="classic_top")
    try:
        bubble.show_text(LONG_TEXT, _anchor(), 3200, sticky=True)
        assert len(bubble._pages) > 1
        assert bubble._hide_timer.isActive() is False
        assert bubble._page_timer.isActive() is True
        total = len(bubble._pages)
        assert f"1/{total}" in bubble._page_indicator.text()
        bubble._on_page_timeout()
        assert bubble._page_index == 1
        assert _wait_until(lambda: f"2/{total}" in bubble._page_indicator.text())
        while bubble._page_index < total - 1:
            bubble._on_page_timeout()
        assert bubble._page_index == total - 1
        bubble._on_page_timeout()
        assert bubble._page_index == total - 1
        assert bubble._page_timer.isActive() is False
        assert bubble._hide_timer.isActive() is False
    finally:
        bubble.dismiss()


def test_interactive_long_bubble_click_advances_pages_and_keeps_buttons(monkeypatch):
    _app()
    monkeypatch.setattr(sb, "PAGE_FADE_OUT_MS", 1)
    monkeypatch.setattr(sb, "PAGE_FADE_IN_MS", 1)
    clicks: list[int] = []
    bubble = PetSpeechBubble(style_id="classic_top")
    try:
        bubble.show_text(
            LONG_TEXT,
            _anchor(),
            3200,
            sticky=True,
            buttons=[("同意", lambda: clicks.append(1))],
        )
        assert len(bubble._pages) > 1
        assert bubble._page_timer.isActive() is False
        total = len(bubble._pages)
        assert "点击翻页 1/" in bubble._page_indicator.text()
        button = bubble._interactive_buttons[0]

        def _click() -> None:
            QTest.mouseClick(bubble, Qt.MouseButton.LeftButton, pos=QPoint(5, 5))

        _click()
        assert bubble._page_index == 1
        assert _wait_until(lambda: f"2/{total}" in bubble._page_indicator.text())
        assert bubble._interactive_buttons == [button]
        assert button.isEnabled()

        while bubble._page_index < total - 1:
            _click()
        assert bubble._page_index == total - 1
        _click()  # 末页：不消费点击，保持既有交互行为
        assert bubble._page_index == total - 1
        button.click()
        assert clicks == [1]
    finally:
        bubble.dismiss()
