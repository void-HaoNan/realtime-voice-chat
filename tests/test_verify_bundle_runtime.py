# -*- coding: utf-8 -*-
"""打包产物核心运行时依赖自检（`scripts/verify_bundle_runtime.py`）的回归。

背景（2026-09-22 实测）：自检脚本对着**真实产物**跑出 FAIL——
``missing: cython_runtime, google, mpl_toolkits, pywin32_bootstrap``——而目标依赖
明明在包里（PYZ 里有对应子模块）。根因是闭包按「``import <pkg>`` 之后
``sys.modules`` 里所有非标准库模块」算，于是三类无关的东西被当成「必须有」，
构建期被判红：

1. **启动期注入**：``.pth`` / ``sitecustomize`` 在解释器启动时就塞进 ``sys.modules``
   的模块（实测这台机器启动时已有 ``google`` / ``mpl_toolkits`` /
   ``pywin32_bootstrap``，来自 Dev-Cpp 自带的 site-packages）；
2. **运行时合成模块**：``cython_runtime`` 由 Cython 生成的扩展在 import 时现造，
   磁盘上根本没有文件，任何产物都不可能也不该为它准备文件；
3. **pkgutil 风格 namespace 空壳**：``backports`` 的 ``__init__.py`` 只有一行
   ``extend_path``，自身没有代码；aiohttp 的 ``from backports.zstd import ...``
   先把这个空壳建出来再失败（``backports.zstd`` 只是 aiohttp 的 speedups extra，
   未装，且包在 ``try/except ImportError`` 里）。

本文件钉住三条过滤，同时保证**真需要的模块仍然被要求**——否则把判定改成永不报错
也是一种"假绿"。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
REQUIRED_MINIMUM = (
    "keyring",
    "keyring.backends",
    "aiohttp",
    "aiohttp.client",
    "certifi",
)


@pytest.fixture(scope="module")
def verify_runtime():
    spec = importlib.util.spec_from_file_location(
        "verify_bundle_runtime", REPO / "scripts" / "verify_bundle_runtime.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["verify_bundle_runtime"] = module
    spec.loader.exec_module(module)
    return module


def _fake_module(name: str, file_path: Path) -> types.ModuleType:
    module = types.ModuleType(name)
    module.__file__ = str(file_path)
    return module


def test_startup_injected_module_is_not_part_of_closure(verify_runtime, tmp_path):
    """``.pth`` 在启动期注入的模块不属于被检查库的闭包。

    探针模块刻意给一个真实存在的 ``.py``——这样唯一能排除它的理由就只剩
    「它在 ``import <pkg>`` 之前就已在 ``sys.modules`` 里」。
    """
    source = tmp_path / "zz_startup_injected_probe.py"
    source.write_text("value = 1\n", encoding="utf-8")
    sys.modules["zz_startup_injected_probe"] = _fake_module(
        "zz_startup_injected_probe", source
    )
    try:
        closure = verify_runtime.import_closure("certifi")
    finally:
        sys.modules.pop("zz_startup_injected_probe", None)

    assert closure is not None
    assert "zz_startup_injected_probe" not in closure


def test_import_closure_returns_none_for_missing_module(verify_runtime):
    assert verify_runtime.import_closure("_no_such_runtime_module_zz") is None


def test_synthesized_module_without_file_is_not_packable(verify_runtime):
    """``cython_runtime`` 那类运行时合成模块没有文件，不该被要求进包。"""
    assert verify_runtime._has_packable_source(types.ModuleType("cython_runtime")) is False


def test_pkgutil_namespace_shim_is_not_packable(verify_runtime, tmp_path):
    """pkgutil 风格 namespace 空壳（实测 ``backports``）自身没有代码。"""
    package = tmp_path / "backports"
    package.mkdir()
    init = package / "__init__.py"
    init.write_text(
        "__path__ = __import__('pkgutil').extend_path(__path__, __name__)  # type: ignore\n",
        encoding="utf-8",
    )
    assert verify_runtime._has_packable_source(_fake_module("backports", init)) is False


def test_regular_package_is_still_packable(verify_runtime, tmp_path):
    """真包必须仍被判为「需要」，否则等于把判定改成永不报错。"""
    package = tmp_path / "yarl"
    package.mkdir()
    init = package / "__init__.py"
    init.write_text("from ._url import URL\n\n__all__ = ('URL',)\n", encoding="utf-8")
    assert verify_runtime._has_packable_source(_fake_module("yarl", init)) is True


def test_module_missing_its_file_is_not_packable(verify_runtime, tmp_path):
    """``__file__`` 指向不存在的路径（陈旧 ``sys.modules`` 残留）不算有源码。"""
    gone = _fake_module("zz_removed_probe", tmp_path / "zz_removed_probe.py")
    assert verify_runtime._has_packable_source(gone) is False


def test_missing_modules_returns_sorted_difference(verify_runtime):
    assert verify_runtime.missing_modules({"a", "b"}, {"b", "c", "d"}) == ["c", "d"]


def test_minimum_modules_are_still_required(verify_runtime):
    """兜底清单不许在过滤里被削掉。"""
    for name in REQUIRED_MINIMUM:
        assert name in verify_runtime.MINIMUM_MODULES


def test_verify_environment_passes_in_build_env(verify_runtime):
    """当前打包/开发环境必须装齐核心运行时依赖（与 --environment 同口径）。"""
    code, summary = verify_runtime.verify_environment()
    assert code == 0, summary
    assert summary["missing"] == []
    assert summary["assets"]["problems"] == []


def test_verify_environment_reports_missing_module(verify_runtime, monkeypatch):
    monkeypatch.setattr(
        verify_runtime, "missing_environment_modules", lambda modules=None: ["aiohttp.client"]
    )
    code, summary = verify_runtime.verify_environment()
    assert code == 5
    assert summary["error"] == "runtime-dependencies-missing-in-build-env"
    assert summary["missing"] == ["aiohttp.client"]


def _seed_bundle_assets(verify_runtime, root: Path) -> None:
    """给临时产物种上随包合规文件、服务包索引与桥接插件清单。"""
    internal = root / "_internal"
    internal.mkdir(parents=True, exist_ok=True)
    for name in verify_runtime.REQUIRED_BUNDLE_DOCS:
        (internal / name).write_text("placeholder\n", encoding="utf-8")
    packs = internal / "packs"
    packs.mkdir(parents=True, exist_ok=True)
    (packs / "index.json").write_text(
        json.dumps({"schema": 1, "packs": []}), encoding="utf-8")
    bridge = internal / "integrations" / "dsh-pet-bridge"
    bridge.mkdir(parents=True, exist_ok=True)
    (bridge / "package.json").write_text(
        json.dumps({"name": "dsh-pet-bridge", "version": "0.0.0"}), encoding="utf-8")


def _gate_with(verify_runtime, monkeypatch, tmp_path, platform, frozen, *,
               include_app=True, model_code=0, model_summary=None,
               seed_assets=True):
    """在指定"目标平台"上跑一次 verify()，返回 (退出码, 摘要)。

    `frozen` 是"包里有这些模块"的模拟；闭包里的点号模块会被要求其顶层包，所以这里
    一并补上顶层名，避免把判定逻辑的顶层推导当成缺模块。默认模拟一个包含新增
    功能模块的完整产物（include_app=True）；测试缺件时传 False 再手工放行。
    """
    exe = tmp_path / "pet"
    exe.write_bytes(b"archive is the OS boundary")
    present = set(frozen) | {m.split(".")[0] for m in frozen}
    if include_app:
        present |= set(verify_runtime.BUNDLED_APP_MODULES)
    if seed_assets:
        _seed_bundle_assets(verify_runtime, tmp_path)
    monkeypatch.setattr(
        verify_runtime, "verify_environment",
        lambda: (0, {"required_modules": 0, "checked": [], "missing": []}),
    )
    monkeypatch.setattr(verify_runtime.sys, "platform", platform)
    monkeypatch.setattr(verify_runtime, "runtime_closure",
                        lambda: set(verify_runtime.MINIMUM_MODULES))
    monkeypatch.setattr(verify_runtime, "frozen_module_names", lambda exe: set(present))
    monkeypatch.setattr(
        verify_runtime, "verify_model_resources",
        lambda directory=None, **kwargs: (
            model_code,
            model_summary if model_summary is not None
            else {"model_dir": str(directory), "problems": []},
        ),
    )
    return verify_runtime.verify(tmp_path, exe)


def test_bundle_with_minimum_modules_passes(verify_runtime, monkeypatch, tmp_path):
    code, summary = _gate_with(verify_runtime, monkeypatch, tmp_path, "linux",
                               set(verify_runtime.MINIMUM_MODULES))
    assert code == 0, summary


def test_bundle_missing_a_minimum_module_fails(verify_runtime, monkeypatch, tmp_path):
    frozen = set(verify_runtime.MINIMUM_MODULES) - {"aiohttp.client"}
    code, summary = _gate_with(verify_runtime, monkeypatch, tmp_path, "linux", frozen)
    assert code == 4, summary
    assert summary["missing"] == ["aiohttp.client"]


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_windows_only_modules_are_not_required_on_other_targets(
        verify_runtime, monkeypatch, tmp_path, platform):
    """干净 Linux/macOS 构建不装 Windows-only 依赖，门禁不许因此判红。"""
    code, summary = _gate_with(verify_runtime, monkeypatch, tmp_path, platform,
                               set(verify_runtime.MINIMUM_MODULES))
    assert code == 0, summary
    assert "win32ctypes.pywin32.win32cred" not in summary["checked"]


def test_windows_target_still_requires_its_backend_dependency(
        verify_runtime, monkeypatch, tmp_path):
    """反过来：Windows 目标少带 win32ctypes 必须判红（别把条件化做成放水）。"""
    code, summary = _gate_with(verify_runtime, monkeypatch, tmp_path, "win32",
                               set(verify_runtime.MINIMUM_MODULES))
    assert code == 4, summary
    assert summary["missing"] == ["win32ctypes.pywin32.win32cred"]

    code, summary = _gate_with(verify_runtime, monkeypatch, tmp_path, "win32",
                               set(verify_runtime.MINIMUM_MODULES)
                               | set(verify_runtime.WINDOWS_ONLY_MODULES))
    assert code == 0, summary


def test_platform_modules_is_empty_off_windows(verify_runtime):
    assert verify_runtime.platform_modules("linux") == ()
    assert verify_runtime.platform_modules("darwin") == ()
    assert verify_runtime.platform_modules("win32") == verify_runtime.WINDOWS_ONLY_MODULES


def test_bundle_missing_new_feature_module_fails(verify_runtime, monkeypatch, tmp_path):
    """新增功能模块（向导/回退/设置域/adapter filter）缺失必须判红。"""
    frozen = set(verify_runtime.MINIMUM_MODULES) | set(verify_runtime.BUNDLED_APP_MODULES)
    frozen.discard("pet.voice_fallback_dialog")
    code, summary = _gate_with(verify_runtime, monkeypatch, tmp_path, "linux", frozen,
                               include_app=False)
    assert code == 4, summary
    assert summary["missing"] == ["pet.voice_fallback_dialog"]


def test_bundle_requires_chat_modules_only_when_chat_present(
        verify_runtime, monkeypatch, tmp_path):
    base = set(verify_runtime.MINIMUM_MODULES) | {"pet.chat"}
    code, summary = _gate_with(verify_runtime, monkeypatch, tmp_path, "linux", base)
    assert code == 4, summary
    assert set(summary["missing"]) == set(verify_runtime.CHAT_APP_MODULES)

    full = base | set(verify_runtime.CHAT_APP_MODULES)
    code, summary = _gate_with(verify_runtime, monkeypatch, tmp_path, "linux", full)
    assert code == 0, summary


# ---------------------------------------------------------------- 记忆模型门禁


def _make_model_dir(tmp_path, *, model_bytes=b"fake-model", tokenizer_bytes=b"tok",
                    manifest=True, sha_override=None, size_override=None,
                    omit_model=False):
    model_dir = tmp_path / "memory_models"
    model_dir.mkdir(parents=True)
    files = {}
    if not omit_model:
        (model_dir / "bge-small-zh-v1.5-int8.onnx").write_bytes(model_bytes)
        files["bge-small-zh-v1.5-int8.onnx"] = {
            "sha256": sha_override or hashlib.sha256(model_bytes).hexdigest(),
            "size": size_override if size_override is not None else len(model_bytes),
        }
    (model_dir / "tokenizer.json").write_bytes(tokenizer_bytes)
    files["tokenizer.json"] = {
        "sha256": hashlib.sha256(tokenizer_bytes).hexdigest(),
        "size": len(tokenizer_bytes),
    }
    if manifest:
        (model_dir / "manifest.json").write_text(
            json.dumps({"files": files}), encoding="utf-8")
    return model_dir


def test_model_gate_accepts_valid_resources(verify_runtime, tmp_path):
    model_dir = _make_model_dir(tmp_path)
    code, summary = verify_runtime.verify_model_resources(
        model_dir, min_model_bytes=1)
    assert code == 0, summary
    assert summary["problems"] == []
    assert all(entry["ok"] for entry in summary["files"])


def test_model_gate_rejects_sha256_mismatch(verify_runtime, tmp_path):
    model_dir = _make_model_dir(tmp_path, sha_override="0" * 64)
    code, summary = verify_runtime.verify_model_resources(
        model_dir, min_model_bytes=1)
    assert code == 6
    assert any("sha256 不符" in problem for problem in summary["problems"])


def test_model_gate_rejects_size_mismatch(verify_runtime, tmp_path):
    model_dir = _make_model_dir(tmp_path, size_override=999)
    code, summary = verify_runtime.verify_model_resources(
        model_dir, min_model_bytes=1)
    assert code == 6
    assert any("大小不符" in problem for problem in summary["problems"])


def test_model_gate_rejects_too_small_model(verify_runtime, tmp_path):
    model_dir = _make_model_dir(tmp_path)
    code, summary = verify_runtime.verify_model_resources(
        model_dir, min_model_bytes=1024)
    assert code == 6
    assert any("模型文件过小" in problem for problem in summary["problems"])


def test_model_gate_rejects_missing_files_and_manifest(verify_runtime, tmp_path):
    missing_model = _make_model_dir(tmp_path / "a", omit_model=True)
    code, summary = verify_runtime.verify_model_resources(
        missing_model, min_model_bytes=1)
    assert code == 6
    assert any("文件不存在" in problem for problem in summary["problems"])

    no_manifest = _make_model_dir(tmp_path / "b", manifest=False)
    code, summary = verify_runtime.verify_model_resources(
        no_manifest, min_model_bytes=1)
    assert code == 6
    assert any("缺少清单" in problem for problem in summary["problems"])

    missing_dir = tmp_path / "nope"
    code, summary = verify_runtime.verify_model_resources(
        missing_dir, min_model_bytes=1)
    assert code == 6
    assert any("目录不存在" in problem for problem in summary["problems"])


def test_model_gate_passes_real_repo_resources(verify_runtime):
    code, summary = verify_runtime.verify_model_resources()
    assert code == 0, summary
    names = {entry["name"] for entry in summary["files"]}
    assert {"bge-small-zh-v1.5-int8.onnx", "tokenizer.json"} <= names


def test_find_bundle_payload_handles_three_platform_layouts(verify_runtime, tmp_path):
    relative = Path("resources") / "memory_models"
    for root, payload in (
        (tmp_path / "win", tmp_path / "win" / "_internal"),
        (tmp_path / "mac", tmp_path / "mac" / "Contents" / "Resources"),
        (tmp_path / "plain", tmp_path / "plain"),
    ):
        target = payload / relative
        target.mkdir(parents=True)
        assert verify_runtime.find_bundle_payload(root, relative) == target


def test_bundle_missing_model_resources_fails_with_exit_6(
        verify_runtime, monkeypatch, tmp_path):
    frozen = set(verify_runtime.MINIMUM_MODULES) | set(verify_runtime.BUNDLED_APP_MODULES)
    code, summary = _gate_with(
        verify_runtime, monkeypatch, tmp_path, "linux", frozen,
        include_app=False, model_code=6,
        model_summary={"problems": ["bge-small-zh-v1.5-int8.onnx：文件不存在"]},
    )
    assert code == 6, summary
    assert summary["error"] == "memory-model-resources-invalid"
    assert summary["memory_model"]["problems"]


def test_verify_passes_bundle_payload_path_to_model_gate(
        verify_runtime, monkeypatch, tmp_path):
    captured = {}

    def fake_model_gate(directory=None, **kwargs):
        captured["dir"] = directory
        return 6, {"model_dir": str(directory), "problems": ["bad"]}

    frozen = set(verify_runtime.MINIMUM_MODULES) | set(verify_runtime.BUNDLED_APP_MODULES)
    monkeypatch.setattr(verify_runtime, "verify_model_resources", fake_model_gate)
    exe = tmp_path / "pet"
    exe.write_bytes(b"archive")
    monkeypatch.setattr(
        verify_runtime, "verify_environment",
        lambda: (0, {"required_modules": 0, "checked": [], "missing": []}),
    )
    monkeypatch.setattr(verify_runtime.sys, "platform", "linux")
    monkeypatch.setattr(verify_runtime, "runtime_closure",
                        lambda: set(verify_runtime.MINIMUM_MODULES))
    monkeypatch.setattr(verify_runtime, "frozen_module_names", lambda e: set(frozen))
    code, summary = verify_runtime.verify(tmp_path, exe)
    assert code == 6
    assert captured["dir"] == tmp_path / "_internal" / "resources" / "memory_models"


def test_verify_environment_fails_when_model_resources_invalid(
        verify_runtime, monkeypatch, tmp_path):
    monkeypatch.setattr(
        verify_runtime, "default_model_resource_dir",
        lambda: tmp_path / "missing_models",
    )
    code, summary = verify_runtime.verify_environment()
    assert code == 6
    assert summary["error"] == "memory-model-resources-invalid"
    assert summary["memory_model"]["problems"]


# ---------------------------------------------------------------- 禁 ML 与统一资源门禁


@pytest.mark.parametrize("module", [
    "torch", "transformers", "faster_whisper", "ctranslate2", "qwen_asr",
])
def test_forbidden_ml_module_in_frozen_bundle_fails(
        verify_runtime, monkeypatch, tmp_path, module):
    frozen = set(verify_runtime.MINIMUM_MODULES) | {module}
    code, summary = _gate_with(verify_runtime, monkeypatch, tmp_path, "linux", frozen)
    assert code == 7, summary
    assert summary["error"] == "forbidden-ml-modules-in-core"
    assert module in summary["forbidden_ml"]


def test_forbidden_ml_directory_on_disk_fails(verify_runtime, monkeypatch, tmp_path):
    (tmp_path / "_internal" / "torch" / "lib").mkdir(parents=True)
    code, summary = _gate_with(verify_runtime, monkeypatch, tmp_path, "linux",
                               set(verify_runtime.MINIMUM_MODULES))
    assert code == 7, summary
    assert "torch" in summary["forbidden_ml"]


def test_bundle_missing_compliance_assets_fails_with_exit_6(
        verify_runtime, monkeypatch, tmp_path):
    code, summary = _gate_with(
        verify_runtime, monkeypatch, tmp_path, "linux",
        set(verify_runtime.MINIMUM_MODULES), seed_assets=False,
    )
    assert code == 6, summary
    assert summary["error"] == "bundle-assets-invalid"
    assert any("缺少随包合规文件" in problem
               for problem in summary["assets"]["problems"])


def test_bundle_missing_packs_or_bridge_manifest_fails(
        verify_runtime, monkeypatch, tmp_path):
    code, summary = _gate_with(verify_runtime, monkeypatch, tmp_path, "linux",
                               set(verify_runtime.MINIMUM_MODULES))
    assert code == 0, summary
    (tmp_path / "_internal" / "packs" / "index.json").unlink()
    code, summary = verify_runtime.verify(tmp_path, tmp_path / "pet")
    assert code == 6, summary
    assert any("服务包索引" in problem
               for problem in summary["assets"]["problems"])

    other = tmp_path / "other"
    other.mkdir()
    code, summary = _gate_with(verify_runtime, monkeypatch, other, "linux",
                               set(verify_runtime.MINIMUM_MODULES))
    assert code == 0, summary
    (other / "_internal" / "integrations" / "dsh-pet-bridge" / "package.json").write_text(
        json.dumps({"dependencies": {"left-pad": "1.0.0"}}), encoding="utf-8")
    code, summary = verify_runtime.verify(other, other / "pet")
    assert code == 6, summary
    assert any("运行时依赖" in problem for problem in summary["assets"]["problems"])


def test_forbidden_ml_helpers_are_pure(verify_runtime, tmp_path):
    assert verify_runtime.forbidden_ml_in_modules({"torch._C", "pet.app"}) == ["torch"]
    assert verify_runtime.forbidden_ml_in_modules({"pet.app"}) == []
    (tmp_path / "faster_whisper").mkdir()
    assert verify_runtime.forbidden_ml_on_disk(tmp_path) == ["faster_whisper"]
