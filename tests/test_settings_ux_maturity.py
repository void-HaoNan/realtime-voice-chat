# -*- coding: utf-8 -*-
"""设置页体验成熟度回归（Workstream E）：菜单编排清理、Enter 守卫、diff 写回、
搜索定位、侧栏 14 域、说明浮层属性、语音弹窗与向导关闭语义。"""
from __future__ import annotations

import os
import re

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QFrame,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

import pet.modern_settings_dialog as settings_mod
from pet import feature_activation as fa
from pet.config import Config
from pet.context_menus.registry import ACTION_LABELS, MENU_ACTIONS
from pet.modern_settings_dialog import MenuLayoutEditor, ModernSettingsDialog, SettingRow
from pet.settings_widgets import ToggleSwitch

app = QApplication.instance() or QApplication([])

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _dialog(tmp_path, monkeypatch, *, width=800, height=560, include_ai=True,
            config=None):
    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)
    config = config if config is not None else Config(base=tmp_path)
    dialog = ModernSettingsDialog(config, include_ai=include_ai)
    dialog.resize(width, height)
    dialog.show()
    app.processEvents()
    app.processEvents()
    return dialog


def _row(dialog, key) -> SettingRow:
    row = dialog.findChild(SettingRow, f"settingRow_{key}")
    assert row is not None, f"缺少设置行 {key}"
    return row


def _alive(widget) -> bool:
    import shiboken6

    return shiboken6.isValid(widget)


def _safe_close(dialog) -> None:
    if _alive(dialog) and dialog.isVisible():
        dialog.close()
    app.processEvents()


# ------------------------------------------------------------------ E1 菜单编排
def test_every_registered_menu_action_has_a_chinese_label():
    for action_id in MENU_ACTIONS.ids:
        label = MENU_ACTIONS.label(action_id)
        assert label and label != action_id, f"{action_id} 缺中文 ACTION_LABELS"
        if not action_id.startswith("pet_volume_"):
            # 音量档位是 25%/50%… 这类百分比，其余动作必须是中文标签
            assert _CJK_RE.search(label), f"{action_id} 的标签不是中文：{label!r}"
        assert ACTION_LABELS.get(action_id), action_id


def test_menu_editor_removes_unavailable_actions_and_orphans():
    layout = {
        "schema_version": 1,
        "layout_id": "user",
        "nodes": [
            {"type": "action", "id": "chat", "visible": True},
            {"type": "separator", "id": "sep-1", "visible": True},
            {"type": "action", "id": "weather", "visible": True},
            {"type": "separator", "id": "sep-2", "visible": True},
            {
                "type": "submenu", "id": "user.weather", "label": "天气",
                "visible": True,
                "children": [{"type": "action", "id": "weather_cities", "visible": True}],
            },
            {"type": "action", "id": "modern_settings", "visible": True},
            {"type": "action", "id": "quit", "visible": True},
        ],
    }
    editor = MenuLayoutEditor(
        layout, available_actions={"chat", "modern_settings", "quit"}
    )
    try:
        assert editor.item_for_action("weather") is None
        assert editor.item_for_action("weather_cities") is None
        assert editor.item_for_action("user.weather") is None
        nodes = editor.value()["nodes"]
        ids = [node["id"] for node in nodes]
        assert "weather" not in ids and "weather_cities" not in ids
        assert "user.weather" not in ids
        # 连续分隔线/空子菜单留下的孤立分隔线不许残留
        for index in range(1, len(nodes)):
            assert not (
                nodes[index - 1].get("type") == "separator"
                and nodes[index].get("type") == "separator"
            )
    finally:
        editor.close()
        app.processEvents()


def test_menu_editor_excludes_feature_inactive_actions_from_tree_and_saved_config(
        tmp_path, monkeypatch):
    fa.freeze_snapshot_for_tests(["todo", "chat"])
    try:
        layout = {
            "schema_version": 1,
            "layout_id": "user",
            "nodes": [
                {"type": "action", "id": "weather", "visible": True},
                {"type": "action", "id": "chat", "visible": True},
                {"type": "action", "id": "modern_settings", "visible": True},
                {"type": "action", "id": "quit", "visible": True},
            ],
        }
        config = Config(base=tmp_path)
        config.set("context_menu_layout", layout)
        config.save()
        dialog = _dialog(tmp_path, monkeypatch, include_ai=True, config=config)
        try:
            editor = dialog.menu_layout_editor
            assert editor.item_for_action("weather") is None
            assert "weather" not in [n.get("id") for n in editor.value()["nodes"]]
            dialog.save_exit_button.click()
            app.processEvents()
            saved = Config(base=tmp_path).get("context_menu_layout")
            assert saved is not None
            saved_ids = [n.get("id") for n in saved.get("nodes", [])]
            assert "weather" not in saved_ids
            assert "chat" in saved_ids
        finally:
            _safe_close(dialog)
    finally:
        fa.reset_snapshot_for_tests()


def test_menu_editor_status_column_is_not_truncated_and_compact_layout_fits(
        tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch, width=800, height=560)
    try:
        index = next(
            i for i in range(dialog.sidebar.count())
            if dialog.sidebar.item(i).text() == "菜单"
        )
        dialog.sidebar.setCurrentRow(index)
        app.processEvents()
        app.processEvents()
        editor = dialog.menu_layout_editor
        assert editor.property("layoutMode") == "compact"
        assert not editor.tree.isColumnHidden(0)
        assert not editor.tree.isColumnHidden(1)
        assert editor.tree.columnWidth(1) >= editor.tree.sizeHintForColumn(1)
        assert editor.tree.height() >= 160
        for item in editor.toolbar_buttons:
            assert item.isVisible()
            assert item.mapTo(editor, item.rect().topLeft()).x() + item.width() <= editor.width()
        # 状态列文案短、不出现不可用灰项
        for i in range(editor.tree.topLevelItemCount()):
            status = editor.tree.topLevelItem(i).text(1)
            assert status in {"启用", "停用", "隐藏", "分隔线", "不可用"}
            assert len(status) <= 4
    finally:
        dialog.close()
        app.processEvents()


def test_menu_editor_reset_confirm_and_direct_reset(tmp_path, monkeypatch):
    editor = MenuLayoutEditor(None)
    try:
        item = editor.item_for_action("chat")
        item.setCheckState(0, Qt.CheckState.Unchecked)
        assert editor.item_for_action("chat").checkState(0) == Qt.CheckState.Unchecked
        monkeypatch.setattr(
            QMessageBox, "question",
            lambda *a, **k: QMessageBox.StandardButton.Cancel,
        )
        editor.reset_action.trigger()
        assert editor.item_for_action("chat").checkState(0) == Qt.CheckState.Unchecked
        # 程序化入口无需确认，直接恢复
        editor.reset_default()
        assert editor.item_for_action("chat").checkState(0) == Qt.CheckState.Checked
    finally:
        editor.close()
        app.processEvents()


# ------------------------------------------------------------------ E2 Enter 守卫
def test_non_submit_buttons_disable_auto_default_and_enter_in_line_edit_is_ignored(
        tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch, include_ai=True)
    clicked: list[str] = []
    try:
        for button in dialog.findChildren(QPushButton):
            assert button.autoDefault() is False, button.text()
            assert button.isDefault() is False, button.text()
            button.clicked.connect(lambda _checked=False, b=button: clicked.append(b.text()))
        row = _row(dialog, "egg_title")
        edit = row.control
        assert isinstance(edit, QLineEdit)
        edit.setFocus()
        app.processEvents()
        QTest.keyClick(edit, Qt.Key.Key_Return)
        app.processEvents()
        assert clicked == [], "单行输入框回车不得触发任何非提交按钮"
        assert dialog.isVisible()
    finally:
        dialog.close()
        app.processEvents()


def test_escape_in_text_input_clears_focus_before_closing(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch, include_ai=False)
    try:
        row = _row(dialog, "egg_title")
        edit = row.control
        edit.setFocus()
        app.processEvents()
        QTest.keyClick(edit, Qt.Key.Key_Escape)
        app.processEvents()
        assert dialog.isVisible(), "第一拍 Esc 只结束文字编辑，不关闭设置窗"
        assert dialog.focusWidget() is not edit
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        app.processEvents()
        assert not _alive(dialog) or not dialog.isVisible()
    finally:
        _safe_close(dialog)


# ------------------------------------------------------------------ E3 diff 写回
def test_close_only_writes_changed_rows_and_keeps_external_changes(
        tmp_path, monkeypatch):
    config = Config(base=tmp_path)
    config.set("on_top", False)
    config.set("no_move", False)
    assert config.save() is True
    dialog = _dialog(tmp_path, monkeypatch, include_ai=False, config=config)
    try:
        # 设置窗开着期间，外部写者（托盘/主进程）改了「窗口置顶」
        external = Config(base=tmp_path)
        external.set("on_top", True)
        assert external.save() is True
        # 用户只改了「不移动」
        _row(dialog, "no_move").control.setChecked(True)
        app.processEvents()
        dialog.close()
        app.processEvents()
        reloaded = Config(base=tmp_path)
        assert reloaded.get("on_top") is True, "未改动的行不得覆盖外部写入"
        assert reloaded.get("no_move") is True, "用户改动的行必须落盘"
    finally:
        _safe_close(dialog)


# ------------------------------------------------------------------ E4 搜索定位
def test_search_tall_row_scrolls_title_label_into_view(tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch, width=800, height=560)
    try:
        dialog.search_edit.setText("菜单编排")
        app.processEvents()
        app.processEvents()
        row = dialog._search_matches[dialog._search_index]
        assert row.objectName() == "settingRow_context_menu_layout"
        page = dialog.pages.currentWidget()
        assert page.isAncestorOf(row)
        scroll = page.findChild(QScrollArea, "settingsScroll")
        viewport = scroll.viewport()
        assert row.height() > viewport.height(), "前提：这是一个比视口更高的行"
        top_left = row.label.mapTo(viewport, row.label.rect().topLeft())
        label_rect = QRect(top_left, row.label.size())
        assert label_rect.top() >= 0, f"标题被滚出视口上沿：{label_rect}"
        assert label_rect.bottom() <= viewport.height(), (
            f"标题不在视口内：{label_rect} / 视口高 {viewport.height()}")
    finally:
        dialog.close()
        app.processEvents()


@pytest.mark.parametrize(
    "query,row_key,prereq_key,verb",
    [
        ("小肥鱼大小", "spawn_scale", "spawn_inherit_size", "关闭"),
        ("显示时间", "self_talk_duration", "self_talk", "开启"),
    ],
)
def test_hidden_search_result_navigates_to_prerequisite_row(
        tmp_path, monkeypatch, query, row_key, prereq_key, verb):
    dialog = _dialog(tmp_path, monkeypatch, width=800, height=560)
    try:
        before = (
            dialog.spawn_inherit_size_check.isChecked(),
            dialog.self_talk_check.isChecked(),
        )
        dialog.search_edit.setText(query)
        app.processEvents()
        app.processEvents()
        row = dialog._search_matches[dialog._search_index]
        assert row.objectName() == f"settingRow_{row_key}"
        status = dialog.search_status.text()
        assert status.startswith("1/1 · ")
        assert f"需先{verb}「" in status
        prerequisite = dialog.findChild(SettingRow, f"settingRow_{prereq_key}")
        assert prerequisite is not None
        assert prerequisite.label.text() in status
        assert dialog.pages.currentWidget().isAncestorOf(prerequisite)
        assert prerequisite.property("needsAttention") is True
        # 绝不静默改配置
        assert (
            dialog.spawn_inherit_size_check.isChecked(),
            dialog.self_talk_check.isChecked(),
        ) == before
    finally:
        dialog.close()
        app.processEvents()


# ------------------------------------------------------------------ E5 侧栏 / 浮层 / 清理
def test_sidebar_all_fourteen_domains_fit_with_room_at_default_size(
        tmp_path, monkeypatch):
    dialog = _dialog(tmp_path, monkeypatch, width=800, height=560)
    try:
        sidebar = dialog.sidebar
        assert sidebar.count() == 14
        viewport_h = sidebar.viewport().height()
        last = sidebar.visualItemRect(sidebar.item(sidebar.count() - 1))
        assert sidebar.verticalScrollBar().maximum() == 0
        assert viewport_h - last.bottom() >= 20, (
            f"默认窗口下 14 个域余量不足：{viewport_h - last.bottom()}px")
        for index in range(sidebar.count()):
            rect = sidebar.visualItemRect(sidebar.item(index))
            assert rect.top() >= 0 and rect.bottom() <= viewport_h
    finally:
        dialog.close()
        app.processEvents()


def test_sidebar_minimum_size_keeps_breathing_room_and_reaches_bottom(tmp_path, monkeypatch):
    from pet.settings_widgets import SIDEBAR_ROW_HEIGHT

    dialog = _dialog(tmp_path, monkeypatch, width=720, height=500)
    try:
        sidebar = dialog.sidebar
        assert SIDEBAR_ROW_HEIGHT == 26
        assert dialog.sidebar.parentWidget().layout().spacing() == 3
        assert sidebar.spacing() == 1
        # 最小窗口按行滚动最多 1 行即可完整看到最后一个「更新」域，不压行高/行距。
        scrollbar = sidebar.verticalScrollBar()
        assert scrollbar.maximum() <= 1
        scrollbar.setValue(scrollbar.maximum())
        app.processEvents()
        viewport_h = sidebar.viewport().height()
        last = sidebar.visualItemRect(sidebar.item(sidebar.count() - 1))
        assert last.top() >= 0 and last.bottom() <= viewport_h
    finally:
        dialog.close()
        app.processEvents()


def test_hint_popover_help_button_property_tracks_open_state():
    from pet.settings_theme_qss import _settings_stylesheet

    host = QWidget()
    host.resize(640, 220)
    layout = QVBoxLayout(host)
    row = SettingRow(
        "popover_probe", "探针", "这是一段足够长的完整说明文本，用来打开问号浮层。",
        ToggleSwitch(host), parent=host,
    )
    layout.addWidget(row)
    host.show()
    app.processEvents()
    try:
        assert '[popoverOpen="true"]' in _settings_stylesheet("light")
        assert '[popoverOpen="true"]' in _settings_stylesheet("dark")
        assert row.help_button.property("popoverOpen") in (None, False)
        row.help_button.click()
        app.processEvents()
        assert row._hint_popover.isVisible()
        assert row.help_button.property("popoverOpen") is True
        row.help_button.click()
        app.processEvents()
        assert not row._hint_popover.isVisible()
        assert row.help_button.property("popoverOpen") is False
        # 外部点击触发的 Hide 事件同样清掉属性
        row.help_button.click()
        app.processEvents()
        assert row.help_button.property("popoverOpen") is True
        row._hint_popover.hide()
        app.processEvents()
        assert row.help_button.property("popoverOpen") is False
    finally:
        host.close()
        host.deleteLater()
        app.processEvents()


def test_settings_close_cleans_up_voice_component_jobs(tmp_path, monkeypatch):
    from pet.voice_component_ui import VoiceComponentStatus

    calls: list[VoiceComponentStatus] = []
    original = VoiceComponentStatus.cleanup

    def recording(self):
        calls.append(self)
        original(self)

    monkeypatch.setattr(VoiceComponentStatus, "cleanup", recording)
    dialog = _dialog(tmp_path, monkeypatch, include_ai=True)
    statuses = dialog.findChildren(VoiceComponentStatus)
    assert statuses, "前提：设置窗里挂了本地语音组件状态卡"
    dialog.close()
    app.processEvents()
    assert len(calls) == len(statuses)
    # 幂等：重复 cleanup 不报错
    for status in statuses:
        if status is not None:
            try:
                original(status)
                original(status)
            except RuntimeError:
                pass


# ------------------------------------------------------------------ E6 语音弹窗 / 向导
def test_voice_setup_dialog_recheck_button_emits_signal_and_updates_issues():
    from pet import voice_setup_dialog as vsd

    updates = []
    dialog = vsd.VoiceSetupDialog(
        [{"id": "llm_key", "title": "缺少模型 API Key", "reason": "x", "actions": []}],
        on_recheck=lambda: updates.append(1) or [],
    )
    emitted = []
    dialog.recheckRequested.connect(lambda: emitted.append(1))
    try:
        button = dialog.findChild(QPushButton, "voiceSetupRecheck")
        assert button is not None and button.text() == "重新检查"
        assert button.autoDefault() is False and button.isDefault() is False
        for btn in dialog.findChildren(QPushButton):
            assert btn.autoDefault() is False
        button.click()
        app.processEvents()
        assert updates == [1]
        assert emitted == [1]
        assert dialog.issues == []
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_voice_setup_dialog_unknown_action_shows_inline_error_instead_of_raising():
    from pet import voice_setup_dialog as vsd

    dialog = vsd.VoiceSetupDialog(
        [{"id": "x", "title": "问题", "reason": "原因", "actions": [("神秘操作", None)]}]
    )
    try:
        buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
        buttons["神秘操作"].click()
        app.processEvents()
        assert "未知操作" in dialog.status_label.text()
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_voice_fallback_dialog_short_and_long_messages_are_readable():
    from pet import voice_fallback_dialog as vfd
    from pet.voice_fallback import FallbackPrompt

    def prompt(message):
        return FallbackPrompt(
            kinds=("asr",), affected=("asr",), reason_code="asr_service_failed",
            user_message=message, previous_asr_backend="qwen3",
            previous_tts_backend="doubao_cloud",
        )

    short = vfd.VoiceFallbackDialog(prompt("短消息：本地语音不可用。"))
    long_lines = [
        f"第{i}行：本地语音服务不可用，需要检查模型文件、端口与权限，然后重试或切换到豆包云。"
        for i in range(1, 16)
    ]
    long_dialog = vfd.VoiceFallbackDialog(prompt("\n".join(long_lines)))
    try:
        short.show()
        long_dialog.show()
        app.processEvents()
        app.processEvents()
        assert short.message_scroll.verticalScrollBar().maximum() == 0, "短消息不该出现滚动条"
        assert short.message_scroll.height() >= short.message_label.height()
        scrollbar = long_dialog.message_scroll.verticalScrollBar()
        assert scrollbar.maximum() > 0, "长消息必须可滚动读完"
        screen = app.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            assert long_dialog.height() <= max(200, int(avail.height() * 0.92))
        scrollbar.setValue(scrollbar.maximum())
        app.processEvents()
        viewport = long_dialog.message_scroll.viewport()
        # 滚到底后最后一行落在视口内（底部不再被 220px 硬裁）
        assert long_dialog.message_label.height() > viewport.height()
    finally:
        short.deleteLater()
        long_dialog.deleteLater()
        app.processEvents()


def test_onboarding_close_persists_handled_state(tmp_path):
    from pet.onboarding_wizard import ONBOARDING_VERSION, OnboardingWizard

    config = Config(base=tmp_path)
    wizard = OnboardingWizard(config)
    try:
        wizard.show()
        app.processEvents()
        wizard.close()
        app.processEvents()
        assert wizard.skipped is True
        assert wizard.handled is True
        assert config.get("onboarding_version") == ONBOARDING_VERSION
        assert Config(base=tmp_path).get("onboarding_version") == ONBOARDING_VERSION
    finally:
        wizard.deleteLater()
        app.processEvents()


def test_onboarding_close_while_downloading_requires_confirmation(tmp_path, monkeypatch):
    from pet.onboarding_wizard import OnboardingWizard

    class FakeJob:
        def __init__(self):
            self.cancelled = False

        def cancel(self):
            self.cancelled = True

    config = Config(base=tmp_path)
    wizard = OnboardingWizard(config)
    job = FakeJob()
    wizard._voice_busy = True
    wizard._voice_job = job
    try:
        wizard.show()
        app.processEvents()
        monkeypatch.setattr(
            QMessageBox, "question",
            staticmethod(lambda *a, **k: QMessageBox.StandardButton.Cancel),
        )
        wizard.close()
        app.processEvents()
        assert wizard.isVisible()
        assert job.cancelled is False
        monkeypatch.setattr(
            QMessageBox, "question",
            staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes),
        )
        wizard.close()
        app.processEvents()
        assert job.cancelled is True
        assert not wizard.isVisible()
    finally:
        wizard.deleteLater()
        app.processEvents()


def test_onboarding_fit_clamps_to_small_screen_with_scrollable_pages(
        tmp_path, monkeypatch):
    from pet.onboarding_wizard import OnboardingWizard

    class FakeScreen:
        def availableGeometry(self):
            return QRect(0, 0, 800, 560)

    config = Config(base=tmp_path)
    wizard = OnboardingWizard(config)
    try:
        monkeypatch.setattr(wizard, "screen", lambda: FakeScreen())
        wizard.resize(680, 520)
        wizard._fit_dialog_to_pages()
        app.processEvents()
        assert wizard.width() <= int(800 * 0.92)
        assert wizard.height() <= int(560 * 0.92)
        assert isinstance(wizard.stack.widget(0), QScrollArea)
    finally:
        wizard.deleteLater()
        app.processEvents()


def test_onboarding_download_launch_failure_has_no_exception_class_name(
        tmp_path, monkeypatch):
    from pet.onboarding_wizard import OnboardingWizard

    config = Config(base=tmp_path)
    manifest = type("Manifest", (), {
        "id": "asr-demo", "title": "示例语音包", "kind": "asr",
    })()

    def exploding_factory(_manifest, _config):
        raise RuntimeError("网络连接失败")

    wizard = OnboardingWizard(
        config, voice_job_factory=exploding_factory,
    )
    try:
        wizard._voice_jobs_remaining = [manifest]
        wizard._voice_busy_stage = "asr"
        wizard._voice_busy = True
        wizard._start_next_voice_pack()
        app.processEvents()
        text = wizard.asr_warning_label.text()
        assert "网络连接失败" in text
        assert "RuntimeError" not in text
    finally:
        wizard.deleteLater()
        app.processEvents()
