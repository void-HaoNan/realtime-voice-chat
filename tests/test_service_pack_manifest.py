# -*- coding: utf-8 -*-
"""语音服务包清单/索引校验与兼容性检查（纯逻辑，无网络/无进程）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from realtime_voice_chat import service_pack_manifest as m

pytestmark = pytest.mark.core

REPO = Path(__file__).resolve().parents[1]
SHA = "a" * 64


def _valid_doc(**overrides):
    doc = {
        "schema": 1,
        "id": "asr-demo",
        "kind": "asr",
        "version": "1.0.0",
        "title": "示例语音包",
        "description": "示例",
        "core": {"min": "0.1.0", "max": "0.2.0"},
        "python": {"min": "3.12", "max": "3.12", "abi": "cp312-win_amd64"},
        "platform": "win-x64",
        "channel": "stable",
        "archive": {
            "name": "asr-demo-1.0.0-win-x64.zip",
            "size": 2048,
            "sha256": SHA,
            "urls": ["https://example.com/a.zip"],
        },
        "license": {"name": "MIT", "url": "https://example.com/license", "accept_required": True},
        "install": {"dir": "asr-demo", "entry": "runtime/python.exe",
                    "args": ["server.py", "--port", "{port}"]},
        "models": [],
        "requires": {"gpu": {"vendor": "nvidia", "min_total_mb": 6144, "min_free_mb": 4096},
                     "ram_mb": 8192, "disk_mb": 4500},
        "resume": True,
        "rollback": {"keep_previous": True},
    }
    doc.update(overrides)
    return doc


def test_parse_manifest_roundtrip_and_properties():
    manifest = m.parse_manifest(_valid_doc())
    assert manifest.id == "asr-demo"
    assert manifest.kind == "asr"
    assert manifest.install_folder == "asr-demo"
    assert manifest.archive_size_mb == 0.0
    assert manifest.required_disk_mb == 4500 + 1024 + 1
    assert m.archive_available(manifest) is True


def test_unpublished_manifest_allows_empty_archive_and_is_unavailable():
    doc = _valid_doc()
    doc["archive"] = {"name": "asr-demo-1.0.0-win-x64.zip", "size": 0, "sha256": "",
                      "urls": [], "published": False}
    manifest = m.parse_manifest(doc)
    assert manifest.archive.published is False
    assert m.archive_available(manifest) is False


@pytest.mark.parametrize("mutate,needle", [
    (lambda d: d.update(id="../evil"), "id 无效"),
    (lambda d: d.update(kind="video"), "kind 不受支持"),
    (lambda d: d.update(version="v1"), "版本号格式无效"),
    (lambda d: d.update(title=""), "title 不能为空"),
    (lambda d: d["archive"].update(sha256="xyz"), "sha256"),
    (lambda d: d["archive"].update(urls=[]), "archive.urls"),
    (lambda d: d["archive"].update(urls=["ftp://example.com/a.zip"]), "只支持 http/https"),
    (lambda d: d["archive"].update(name="../evil.zip"), "archive.name"),
    (lambda d: d["install"].update(entry="../python.exe"), "install.entry"),
    (lambda d: d["install"].update(dir="a/b"), "install.dir"),
    (lambda d: d["license"].update(name=""), "license.name"),
    (lambda d: d.update(schema=2), "schema"),
    (lambda d: d["requires"].update(disk_mb=-1), "不能为负数"),
])
def test_parse_manifest_rejects_invalid_docs(mutate, needle):
    doc = _valid_doc()
    mutate(doc)
    with pytest.raises(m.ManifestError) as excinfo:
        m.parse_manifest(doc)
    assert needle in str(excinfo.value)


def test_parse_index_and_repo_index_are_valid():
    repo_index = json.loads((REPO / "packs" / "index.json").read_text(encoding="utf-8"))
    packs = m.parse_index(repo_index)
    ids = [pack.id for pack in packs]
    assert ids == ["asr-qwen3", "asr-whisper", "tts-gpt-sovits"]
    kinds = {pack.id: pack.kind for pack in packs}
    assert kinds["asr-qwen3"] == "asr" and kinds["tts-gpt-sovits"] == "tts"
    # 当前尚未发布安装包：只展示信息，不能一键下载
    assert all(not m.archive_available(pack) for pack in packs)


def test_parse_index_rejects_duplicates_and_bad_payload():
    doc = {"schema": 1, "packs": [_valid_doc(), _valid_doc()]}
    with pytest.raises(m.ManifestError, match="重复"):
        m.parse_index(doc)
    with pytest.raises(m.ManifestError):
        m.parse_index([])
    with pytest.raises(m.ManifestError):
        m.parse_index({"schema": 1, "packs": "bad"})


def test_check_compatibility_passes_on_matching_env():
    manifest = m.parse_manifest(_valid_doc())
    issues = m.check_compatibility(
        manifest,
        core_version="0.1.0",
        python_version="3.12.10",
        python_abi="cp312-win_amd64",
        platform_tag="win-x64",
        gpu={"name": "NVIDIA GeForce RTX 5060", "total_mb": 8151, "free_mb": 7000},
        ram_mb=16384,
        disk_free_mb=50000,
    )
    assert issues == []


def test_check_compatibility_reports_each_violation():
    manifest = m.parse_manifest(_valid_doc())
    issues = m.check_compatibility(
        manifest,
        core_version="0.3.0",
        python_version="3.11.4",
        python_abi="cp311-win_amd64",
        platform_tag="linux-x64",
        gpu={"name": "Intel UHD", "total_mb": 1024, "free_mb": 512},
        ram_mb=2048,
        disk_free_mb=100,
    )
    codes = [item["code"] for item in issues]
    assert "platform" in codes
    assert "python" in codes
    assert "core_version" in codes
    assert "gpu" in codes
    assert "ram" in codes
    assert "disk" in codes
    messages = "；".join(item["message"] for item in issues)
    assert "6144" in messages or "显卡" in messages
    assert "磁盘可用空间不足" in messages


def test_check_compatibility_gpu_free_and_unknown():
    manifest = m.parse_manifest(_valid_doc())
    low_free = m.check_compatibility(
        manifest, gpu={"name": "NVIDIA RTX 3060", "total_mb": 6144, "free_mb": 1000})
    assert any(item["code"] == "gpu" and "空闲显存" in item["message"] for item in low_free)
    missing = m.check_compatibility(manifest, gpu=None)
    assert any(item["code"] == "gpu" for item in missing)
    # 未提供空闲显存时不误报空闲不足（只校验能拿到的总量）
    unknown_free = m.check_compatibility(
        manifest, gpu={"name": "NVIDIA RTX 3060", "total_mb": 6144})
    assert unknown_free == []


def test_version_helpers():
    assert m.compare_versions("0.1.0", "0.1.0") == 0
    assert m.compare_versions("0.1.0", "0.2.0") == -1
    assert m.compare_versions("1.0", "0.9.9") == 1
    assert m.normalize_version("3.12") == (3, 12, 0)
    assert m.current_python_abi().startswith("cp")
    assert m.detect_platform_tag("win32", "AMD64") == "win-x64"
    assert m.detect_platform_tag("darwin", "arm64") == "macos-arm64"
