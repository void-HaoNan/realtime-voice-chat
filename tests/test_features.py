# -*- coding: utf-8 -*-
"""`pet/features.py` 的静态契约体检。

本文件只管**数据与纯函数**，不起 Qt、不读配置、不碰磁盘。三块：

1. 清单自洽（抄漏/写错 id 的第一道门）：id 唯一、依赖边指向真实模块、
   硬依赖无环、菜单动作与配置键不为空、分组/批次在登记范围内；
2. `normalize_enabled`：合法数组、保序去重、未知 id 分流、损坏形状抛错；
3. `resolve_dependencies`：硬依赖未满足进 blocked、闭包传递、可选增强不影响
   active、未知 id 忽略。

另有一条「零 Qt」的进程级检查：`pet/features.py` 要在任何可选服务创建之前
被 import，所以它连间接拉进 Qt 都不允许——用子进程验证，因为本进程早就被
其它测试 import 过 Qt 了。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from pet import features
from pet.features import FEATURES, MIGRATION_BASELINE, FeatureSpec

#: SPEC §3 里可停用的模块全集（核心能力一律不在内）。
EXPECTED_IDS = {
    "weather",
    "divination",
    "todo",
    "festival",
    "voice",
    "chat",
    "file_interpret",
    "vision",
    "proactive",
    "agent_link",
    "quick_launch",
    "system_tools",
    "stream_capture",
    "cross_screen",
    # 第三批新增：实时语音对话。它**不进** MIGRATION_BASELINE（新模块老用户默认关）。
    "voice_chat",
}

REPO_ROOT = Path(__file__).resolve().parents[1]


def _chain_spec(feature_id: str, requires: tuple[str, ...] = ()) -> FeatureSpec:
    """只为传递闭包用例造的合成模块（不进真实清单）。"""
    return FeatureSpec(
        id=feature_id,
        name=feature_id,
        desc="合成用例",
        category=features.CATEGORY_SYSTEM,
        search_aliases=(feature_id,),
        requires=requires,
        optional_deps=(),
        menu_action_ids=(feature_id,),
        config_keys=(feature_id,),
        needs_network=False,
        needs_paid=False,
        needs_external_process=False,
        batch=features.BATCH_TOOLS,
    )


# ---------------------------------------------------------------- 清单自洽
class TestInventory:
    def test_exact_module_set(self):
        assert set(FEATURES) == EXPECTED_IDS

    def test_keys_match_spec_ids(self):
        for key, spec in FEATURES.items():
            assert spec.id == key

    def test_dependency_edges_point_to_real_modules(self):
        for spec in FEATURES.values():
            for dep in spec.requires + spec.optional_deps:
                assert dep in FEATURES, f"{spec.id} 依赖了不存在的模块 {dep}"

    def test_no_self_dependency(self):
        for spec in FEATURES.values():
            assert spec.id not in spec.requires
            assert spec.id not in spec.optional_deps

    def test_hard_dependencies_are_acyclic(self):
        # Kahn 拓扑排序：解不出来就是有环（环会让激活层永远等不到可运行集合）。
        indegree = {fid: 0 for fid in FEATURES}
        for spec in FEATURES.values():
            for dep in spec.requires:
                indegree[spec.id] += 1
                assert dep in FEATURES
        ready = [fid for fid, deg in indegree.items() if deg == 0]
        resolved = 0
        while ready:
            current = ready.pop()
            resolved += 1
            for spec in FEATURES.values():
                if current in spec.requires:
                    indegree[spec.id] -= 1
                    if indegree[spec.id] == 0:
                        ready.append(spec.id)
        assert resolved == len(FEATURES)

    def test_menu_action_ids_not_empty_unless_documented(self):
        # 每个模块至少一条菜单动作，防数据抄漏；唯一例外是清单里登记过的
        # 「没有菜单动作」的模块（文件解读只靠拖文件触发，见 MENU_LESS_FEATURES）。
        for spec in FEATURES.values():
            if spec.id in features.MENU_LESS_FEATURES:
                assert spec.menu_action_ids == ()
            else:
                assert spec.menu_action_ids, f"{spec.id} 没登记菜单动作"

    def test_menu_less_whitelist_only_names_real_modules(self):
        assert features.MENU_LESS_FEATURES <= set(FEATURES)

    def test_config_keys_not_empty(self):
        for spec in FEATURES.values():
            assert spec.config_keys, f"{spec.id} 没登记配置键"

    def test_text_fields(self):
        for spec in FEATURES.values():
            assert spec.name
            assert spec.desc
            assert "\n" not in spec.desc and "\r" not in spec.desc
            assert spec.search_aliases, f"{spec.id} 没登记搜索别名"
            assert spec.category in features.CATEGORY_ORDER
            assert spec.batch in {
                features.BATCH_FIRST,
                features.BATCH_SECOND,
                features.BATCH_THIRD,
                features.BATCH_TOOLS,
            }

    def test_batches_follow_spec_order(self):
        declared = {
            1: {"weather", "divination", "todo", "festival"},
            2: {"voice"},
            3: {"voice_chat", "chat", "file_interpret", "vision", "proactive",
                "agent_link"},
            4: {"quick_launch", "system_tools", "stream_capture", "cross_screen"},
        }
        for batch, ids in declared.items():
            assert {fid for fid, spec in FEATURES.items() if spec.batch == batch} == ids

    def test_dependency_edges_match_spec(self):
        # SPEC §3 的依赖边（硬/可选分开钉住，改动必须显式改这里）。
        assert FEATURES["file_interpret"].requires == ("chat",)
        assert FEATURES["proactive"].requires == ("chat",)
        assert FEATURES["vision"].requires == ("chat",)
        assert FEATURES["chat"].requires == ()
        for fid in ("divination", "todo", "festival"):
            assert FEATURES[fid].requires == ()
            assert FEATURES[fid].optional_deps == ("voice",)


class TestQuerySurface:
    def test_all_features_sorted_by_batch_and_category(self):
        specs = features.all_features()
        assert len(specs) == len(FEATURES)
        groups = [
            (spec.batch, features.CATEGORY_ORDER.index(spec.category)) for spec in specs
        ]
        assert groups == sorted(groups)

    def test_all_features_keeps_declaration_order_inside_group(self):
        # 组内不按 id 重排：声明顺序 = SPEC §3 的实施顺序。
        got = [spec.id for spec in features.all_features()]
        declared = list(FEATURES)
        for batch in {spec.batch for spec in FEATURES.values()}:
            for category in features.CATEGORY_ORDER:
                group = [
                    fid
                    for fid in declared
                    if FEATURES[fid].batch == batch and FEATURES[fid].category == category
                ]
                assert [fid for fid in got if fid in group] == group

    def test_all_features_is_stable(self):
        assert features.all_features() == features.all_features()

    def test_get(self):
        assert features.get("weather") is FEATURES["weather"]
        assert features.get("nope") is None

    def test_migration_baseline_is_all_ids_in_order(self):
        # 这张表刻意写死（老用户升级继承历史全集，新模块默认关）。2026-12-17 起
        # 它与 FEATURES 不再相等：voice_chat 是新能力，升级用户**不继承**，
        # 于是这里从「相等」改成「子集 + 显式点名不进基线的模块」。
        baseline_order = [spec.id for spec in features.all_features()
                          if spec.id in set(MIGRATION_BASELINE)]
        assert MIGRATION_BASELINE == tuple(baseline_order)
        assert len(set(MIGRATION_BASELINE)) == len(MIGRATION_BASELINE)
        assert set(MIGRATION_BASELINE) <= set(FEATURES)
        assert set(FEATURES) - set(MIGRATION_BASELINE) == {"voice_chat"}
        # 2026-12-17 退役先例：灵动岛被物理删除后，基线里不再有它。
        # 老用户盘上的这些 id 走「未知 ID 保留不执行」（normalize_enabled 的未知分支）。
        assert "dynamic_island" not in MIGRATION_BASELINE


# ---------------------------------------------------------------- 启用集合归一化
class TestNormalizeEnabled:
    def test_legal_list_splits_known_and_unknown(self):
        enabled, unknown = features.normalize_enabled(["weather", "nope", "todo"])
        assert enabled == ["weather", "todo"]
        assert unknown == ["nope"]

    def test_dedup_keeps_first_position(self):
        enabled, unknown = features.normalize_enabled(
            ["todo", "weather", "todo", "nope", "nope"]
        )
        assert enabled == ["todo", "weather"]
        assert unknown == ["nope"]

    def test_empty_list_is_legal_and_stays_empty(self):
        # SPEC §4：合法空列表 = 用户明确选择纯核心，绝不回退成全部启用。
        assert features.normalize_enabled([]) == ([], [])

    def test_all_known(self):
        enabled, unknown = features.normalize_enabled(list(EXPECTED_IDS))
        assert enabled == list(EXPECTED_IDS)
        assert unknown == []

    @pytest.mark.parametrize(
        "broken",
        [
            {"enabled": ["weather"]},
            "weather",
            "",
            3,
            0,
            1.5,
            True,
            None,
            [["weather"]],
            ["weather", 3],
            ["weather", None],
            [None],
        ],
    )
    def test_corrupt_shape_raises(self, broken):
        # 损坏不冒充新装：抛错让调用方保留原数据 + 给诊断，绝不返回默认集。
        with pytest.raises(ValueError):
            features.normalize_enabled(broken)

    def test_unknown_only(self):
        assert features.normalize_enabled(["nope", "also-nope"]) == ([], ["nope", "also-nope"])


# ---------------------------------------------------------------- 依赖解算
class TestResolveDependencies:
    def test_chat_alone_is_active(self):
        resolved = features.resolve_dependencies(["chat"])
        assert resolved.active == frozenset({"chat"})
        assert resolved.blocked == {}

    def test_file_interpret_alone_is_blocked_on_chat(self):
        resolved = features.resolve_dependencies(["file_interpret"])
        assert resolved.active == frozenset()
        assert resolved.blocked == {"file_interpret": ("chat",)}

    def test_file_interpret_with_chat_is_active(self):
        resolved = features.resolve_dependencies(["file_interpret", "chat"])
        assert resolved.active == frozenset({"file_interpret", "chat"})
        assert resolved.blocked == {}

    def test_transitive_closure_blocks_every_layer(self, monkeypatch):
        # 合成一条 A→B→C 的链：闭包要传递，每一层各自报「我缺谁」。
        chain = {
            "chain_a": _chain_spec("chain_a", requires=("chain_b",)),
            "chain_b": _chain_spec("chain_b", requires=("chain_c",)),
            "chain_c": _chain_spec("chain_c"),
        }
        monkeypatch.setattr(features, "FEATURES", {**FEATURES, **chain})
        resolved = features.resolve_dependencies(["chain_a"])
        assert resolved.active == frozenset()
        assert resolved.blocked == {"chain_a": ("chain_b",), "chain_b": ("chain_c",)}

    def test_optional_deps_do_not_block(self):
        # 可选增强缺了只是少一块能力：抽签/待办/节日没有语音照样激活。
        for fid in ("divination", "todo", "festival"):
            resolved = features.resolve_dependencies([fid])
            assert resolved.active == frozenset({fid}), fid
            assert resolved.blocked == {}, fid

    def test_optional_deps_do_not_change_active_set(self):
        without = features.resolve_dependencies(["voice_chat"])
        with_deps = features.resolve_dependencies(["voice_chat", "chat", "voice"])
        assert without.active <= with_deps.active

    def test_every_hard_edge_blocks_when_opened_alone(self):
        for spec in FEATURES.values():
            if not spec.requires:
                continue
            resolved = features.resolve_dependencies([spec.id])
            assert resolved.active == frozenset()
            assert resolved.blocked[spec.id] == spec.requires

    def test_hard_edge_satisfied_becomes_active(self):
        for spec in FEATURES.values():
            if not spec.requires:
                continue
            resolved = features.resolve_dependencies([spec.id, *spec.requires])
            assert spec.id in resolved.active
            assert resolved.blocked == {}

    def test_empty_input(self):
        resolved = features.resolve_dependencies([])
        assert resolved.active == frozenset()
        assert resolved.blocked == {}

    def test_unknown_ids_are_ignored(self):
        # 未知 id 的保留/诊断归 normalize_enabled，这里不参与解算。
        resolved = features.resolve_dependencies(["weather", "nope", 3])
        assert resolved.active == frozenset({"weather"})
        assert resolved.blocked == {}

    def test_all_enabled_is_fully_active(self):
        resolved = features.resolve_dependencies(EXPECTED_IDS)
        assert resolved.active == frozenset(EXPECTED_IDS)
        assert resolved.blocked == {}

    def test_accepts_any_iterable(self):
        assert features.resolve_dependencies(iter(["chat"])) == features.resolve_dependencies(
            ["chat"]
        )


def test_voice_chat_feature_config_keys_match_config_defaults():
    """voice_chat 模块的配置键与 Config 默认值双向一致（漏登记/孤儿键立即红）。"""
    from pet.config import Config

    defaults = {key for key in Config._initial_data() if key.startswith("voice_chat_")}
    declared = {
        key for key in FEATURES["voice_chat"].config_keys if key.startswith("voice_chat_")
    }
    assert declared == defaults
    assert "hotkey_voice_chat" in FEATURES["voice_chat"].config_keys
    assert "hotkey_voice_chat" in Config._initial_data()


def test_shared_speech_keys_are_declared_by_voice_and_voice_chat():
    """合成/显卡探测键由两个模块共享声明（消费方定归属）。"""
    from pet.features import SHARED_SPEECH_CONFIG_KEYS

    assert SHARED_SPEECH_CONFIG_KEYS
    assert all(key.startswith(("voice_chat_tts_", "voice_chat_hw_"))
               for key in SHARED_SPEECH_CONFIG_KEYS)
    assert set(SHARED_SPEECH_CONFIG_KEYS) <= set(FEATURES["voice"].config_keys)
    assert set(SHARED_SPEECH_CONFIG_KEYS) <= set(FEATURES["voice_chat"].config_keys)


def test_feature_top_level_config_keys_exist_in_config_defaults():
    from pet.config import Config

    defaults = set(Config._initial_data())
    missing = [
        (spec.id, key)
        for spec in FEATURES.values()
        for key in spec.config_keys
        if "." not in key and key not in defaults
    ]
    assert missing == []


# ---------------------------------------------------------------- 零 Qt 与轻量
def test_import_does_not_pull_in_qt():
    """启动早期就要 import：这个模块连间接拉进 Qt 都不允许。"""
    code = (
        "import sys, pet.features;"
        "bad=[m for m in sys.modules if m.split('.')[0] in {'PySide6','PyQt5','PyQt6','shiboken6'}];"
        "print(','.join(bad))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""


def test_no_chat_entry_sanitizes_qt_plugin_path_before_startup(monkeypatch, tmp_path):
    """无聊天打包入口与 pet_entry.py 一致：启动最前面消毒 Qt 插件路径。"""
    import os
    import runpy
    import types

    import pet

    source = (REPO_ROOT / "packaging" / "pet_entry_no_chat.py").read_text(encoding="utf-8")
    sanitize_at = source.index("sanitize_plugin_path")
    mark_at = source.index("mark_frozen_runtime_dir()")
    app_at = source.index("from pet.app import main")
    assert sanitize_at < mark_at < app_at
    assert "_sanitize_plugin_path()" in source

    called = []
    runtime_cleanup = types.ModuleType("pet.runtime_cleanup")
    runtime_cleanup.mark_frozen_runtime_dir = lambda: called.append("mark")
    uninstall = types.ModuleType("pet.uninstall_cleanup")
    uninstall.main = lambda: called.append("cleanup") or 0
    monkeypatch.setitem(sys.modules, "pet.runtime_cleanup", runtime_cleanup)
    monkeypatch.setitem(sys.modules, "pet.uninstall_cleanup", uninstall)
    monkeypatch.setattr(pet, "runtime_cleanup", runtime_cleanup, raising=False)
    monkeypatch.setattr(pet, "uninstall_cleanup", uninstall, raising=False)
    monkeypatch.setenv("QT_PLUGIN_PATH", str(tmp_path / "plugins"))
    monkeypatch.setenv("QT_QPA_PLATFORM_PLUGIN_PATH", str(tmp_path / "platforms"))
    monkeypatch.setattr(sys, "argv", ["dsh-pet-standalone", "--uninstall-cleanup"])

    with pytest.raises(SystemExit) as excinfo:
        runpy.run_path(
            str(REPO_ROOT / "packaging" / "pet_entry_no_chat.py"), run_name="__main__")

    assert excinfo.value.code == 0
    assert "QT_PLUGIN_PATH" not in os.environ
    assert "QT_QPA_PLATFORM_PLUGIN_PATH" not in os.environ
    assert called == ["mark", "cleanup"]
