# -*- coding: utf-8 -*-
"""新增功能模块的打包契约：三端脚本显式 hidden-import + 产物侧门禁覆盖。"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = (
    REPO / "scripts" / "build_onedir.ps1",
    REPO / "scripts" / "build_linux.sh",
    REPO / "scripts" / "build_macos.sh",
)
EXPECTED_BUNDLED = {
    "realtime_voice_chat.gpu_gate",
    "realtime_voice_chat.asr_filter",
    "pet.onboarding_wizard",
    "pet.voice_components",
    "pet.voice_fallback",
    "pet.voice_fallback_dialog",
    "pet.settings_environment",
    "pet.settings_draft",
    "pet.settings_memory_domain",
    "pet.settings_plugins_domain",
    "pet.plugin_card",
    "pet.plugin_settings_dialog",
    "pet.plugin_update_panel",
    "pet.voice_component_ui",
    "pet.voice_component_consent",
    "pet.provider_templates",
    "pet.memory.service",
    "pet.memory.store",
    "pet.memory.migrate",
    "pet.memory.policy",
    "pet.memory.retrieval",
    "pet.memory.embedding",
    "pet.memory.extract",
    "pet.memory.consolidate",
    "pet.memory.scheduler",
    "pet.memory.sinks",
    "pet.memory.voice_adapter",
}
EXPECTED_CHAT = {"pet.chat.ai_context", "pet.chat.http_pool"}


def _verify_runtime():
    spec = importlib.util.spec_from_file_location(
        "verify_bundle_runtime_pack", REPO / "scripts" / "verify_bundle_runtime.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["verify_bundle_runtime_pack"] = module
    spec.loader.exec_module(module)
    return module


def test_verify_gate_covers_new_modules():
    mod = _verify_runtime()
    assert set(mod.BUNDLED_APP_MODULES) == EXPECTED_BUNDLED
    assert set(mod.CHAT_APP_MODULES) == EXPECTED_CHAT


def test_verify_gate_declares_memory_model_resources():
    mod = _verify_runtime()
    assert mod.MEMORY_MODEL_RELATIVE_DIR == ("resources", "memory_models")
    assert mod.MEMORY_MODEL_MANIFEST == "manifest.json"
    assert set(mod.MEMORY_MODEL_REQUIRED_FILES) == {
        "bge-small-zh-v1.5-int8.onnx",
        "tokenizer.json",
    }
    assert mod.MEMORY_MODEL_MIN_BYTES >= 20 * 1024 * 1024
    assert mod.MODEL_GATE_EXIT_CODE == 6
    code, summary = mod.verify_model_resources()
    assert code == 0, summary
    assert summary["problems"] == []


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_all_build_scripts_hidden_import_new_modules(script):
    text = script.read_text(encoding="utf-8")
    # chat 专属模块由 chat 变体的静态 import 进入模块图（no-chat 变体整体排除 pet.chat），
    # 不写入三端公共 hidden-import；公共新增模块必须三端都显式列出。
    for module in sorted(EXPECTED_BUNDLED):
        assert f"--hidden-import {module}" in text, (
            f"{script.name} 缺少 --hidden-import {module}；新增懒加载模块必须显式进包")


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_all_build_scripts_bundle_memory_models(script):
    text = script.read_text(encoding="utf-8")
    is_ps1 = script.suffix.lower() == ".ps1"
    if is_ps1:
        command = text[text.index("python -m PyInstaller"):text.index("$entry\n")]
        source = r"resources\memory_models"
        separator = ";"
    else:
        start = text.index("args=(")
        command = text[start:text.index(")\n", start)]
        source = "resources/memory_models"
        separator = ":"
    expected = f'--add-data "{source}{separator}{source}"'
    assert expected in command, (
        f"{script.name} 缺少 {expected}（记忆语义模型必须随包分发）"
    )
