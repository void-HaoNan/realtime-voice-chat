# -*- coding: utf-8 -*-
"""菜单布局编辑器：损坏布局、子菜单删除、空 label 别名与空 available_actions。"""
from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from pet.modern_settings_dialog import MenuLayoutEditor


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _top_item_by_id(editor, node_id):
    for index in range(editor.tree.topLevelItemCount()):
        item = editor.tree.topLevelItem(index)
        data = item.data(0, Qt.ItemDataRole.UserRole) or {}
        if data.get("id") == node_id:
            return item
    return None


def test_menu_layout_editor_survives_corrupted_layout_shapes(qapp):
    for layout in ("broken", [], {"nodes": "oops"}, {"schema_version": 1, "nodes": [None, 5]}):
        editor = MenuLayoutEditor(layout)
        try:
            assert editor.tree.topLevelItemCount() > 0
        finally:
            editor.close()
            qapp.processEvents()

    corrupted = {
        "schema_version": 1,
        "layout_id": "user",
        "nodes": [
            "bad-node",
            42,
            {"type": "action", "id": "chat", "visible": True, "children": 5},
            {
                "type": "submenu",
                "id": "user.work",
                "label": "工作",
                "visible": True,
                "children": [
                    "bad-child",
                    {"type": "action", "id": "no_move", "visible": True},
                ],
            },
        ],
    }
    editor = MenuLayoutEditor(corrupted)
    try:
        assert editor.item_for_action("chat") is not None
        assert editor.item_for_action("no_move") is not None
        chat_data = editor.item_for_action("chat").data(0, Qt.ItemDataRole.UserRole)
        assert chat_data.get("type") == "action"
    finally:
        editor.close()
        qapp.processEvents()


def test_menu_editor_delete_nested_submenu_moves_children_to_root(qapp, monkeypatch):
    layout = {
        "schema_version": 1,
        "layout_id": "user",
        "nodes": [
            {
                "type": "submenu",
                "id": "user.outer",
                "label": "外层",
                "visible": True,
                "children": [
                    {
                        "type": "submenu",
                        "id": "user.inner",
                        "label": "内层",
                        "visible": True,
                        "children": [
                            {"type": "action", "id": "chat", "visible": True},
                            {"type": "action", "id": "no_move", "visible": True},
                        ],
                    },
                ],
            },
        ],
    }
    editor = MenuLayoutEditor(layout)
    try:
        outer = _top_item_by_id(editor, "user.outer")
        inner = outer.child(0)
        editor.tree.setCurrentItem(inner)
        monkeypatch.setattr(
            QMessageBox, "question",
            lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
        )
        editor.delete_submenu_action.trigger()
        nodes = editor.value()["nodes"]
        root_ids = [node.get("id") for node in nodes]
        assert "user.inner" not in root_ids
        assert "chat" in root_ids
        assert "no_move" in root_ids
        assert root_ids.index("chat") < root_ids.index("no_move")
    finally:
        editor.close()
        qapp.processEvents()


def test_menu_editor_empty_label_alias_roundtrip_no_double_nesting(qapp):
    layout = {
        "schema_version": 1,
        "layout_id": "user",
        "nodes": [
            {
                "type": "submenu",
                "id": "user.empty",
                "label": "",
                "visible": True,
                "children": [{"type": "action", "id": "chat", "visible": True}],
            },
        ],
    }
    editor = MenuLayoutEditor(layout)
    try:
        item = _top_item_by_id(editor, "user.empty")
        editor.tree.setCurrentItem(item)
        editor._set_item_alias(item, "别名")
        saved = editor.value()
    finally:
        editor.close()
        qapp.processEvents()

    node = next(n for n in saved["nodes"] if n.get("id") == "user.empty")
    assert node["alias"] == "别名"
    assert "别名" not in node["label"]

    reopened = MenuLayoutEditor(saved)
    try:
        item2 = _top_item_by_id(reopened, "user.empty")
        text = item2.text(0)
        assert text.count("别名") == 1
        assert "别名（别名" not in text
    finally:
        reopened.close()
        qapp.processEvents()


def test_menu_editor_hides_unregistered_retired_actions(qapp):
    layout = {
        "schema_version": 1,
        "layout_id": "user",
        "nodes": [
            {"type": "action", "id": "chat", "visible": True},
            {
                "type": "submenu", "id": "music", "label": "音乐", "visible": True,
                "children": [
                    {"type": "action", "id": "music_pause", "visible": True},
                    {"type": "action", "id": "music_lyric_align", "visible": True},
                ],
            },
            {"type": "action", "id": "quit", "visible": True},
        ],
    }
    editor = MenuLayoutEditor(layout)
    try:
        assert editor.item_for_action("chat") is not None
        assert editor.item_for_action("music_pause") is None
        assert editor.item_for_action("music_lyric_align") is None
        assert _top_item_by_id(editor, "music") is None
        saved_ids = [
            node.get("id") for node in editor.value()["nodes"]
        ]
        assert "music" not in saved_ids
        assert "music_pause" not in saved_ids
    finally:
        editor.close()
        qapp.processEvents()


def test_menu_editor_empty_available_actions_is_not_treated_as_all(qapp):
    """显式传入空可用集 = 平台/功能当前没有可用菜单项：全部清掉（不残留灰项）。"""
    editor = MenuLayoutEditor(None, available_actions=[])
    try:
        assert editor.available_actions == frozenset()
        assert editor.enabled_actions == frozenset()
        assert editor.tree.topLevelItemCount() == 0
        assert editor.item_for_action("chat") is None
        assert editor.value()["nodes"] == []
    finally:
        editor.close()
        qapp.processEvents()


def test_menu_editor_default_availability_filters_unavailable_actions(qapp):
    """不传 available_actions 时默认用运行时可用集（平台/功能模块投影）。"""
    from pet.context_menus.registry import MENU_ACTIONS

    editor = MenuLayoutEditor(None)
    try:
        assert editor.available_actions == MENU_ACTIONS.settings_available_ids(
            chat_capable=True
        )
        for node in editor.value()["nodes"]:
            if node.get("type") == "action":
                assert node["id"] in editor.available_actions
    finally:
        editor.close()
        qapp.processEvents()
