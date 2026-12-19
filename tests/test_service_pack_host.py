# -*- coding: utf-8 -*-
"""服务包宿主适配：索引/推荐/本机 GPU 门/已安装包目录解析（无 Qt）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pet import service_pack_host as host

pytestmark = pytest.mark.core

REPO = Path(__file__).resolve().parents[1]


class _Config:
    def __init__(self, tmp_path, data=None):
        self.dir = tmp_path
        self.data = dict(data or {})

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value


def test_repo_index_loads_three_packs():
    manifests = host.load_index(REPO / "packs" / "index.json")
    assert [m.id for m in manifests] == ["asr-qwen3", "asr-whisper", "tts-gpt-sovits"]
    assert host.pack_id_for_backend("asr", "qwen3") == "asr-qwen3"
    assert host.pack_id_for_backend("asr", "whisper") == "asr-whisper"
    assert host.pack_id_for_backend("tts", "gpt_sovits") == "tts-gpt-sovits"
    assert host.pack_id_for_backend("asr", "doubao_cloud") == ""


def test_load_index_tolerates_missing_and_corrupt(tmp_path):
    assert host.load_index(tmp_path / "missing.json") == ()
    bad = tmp_path / "bad.json"
    bad.write_text("{broken", encoding="utf-8")
    assert host.load_index(bad) == ()


def test_recommend_voice_plan_local_both_on_8gb_nvidia(tmp_path):
    cfg = _Config(tmp_path, {
        "voice_chat_hw_gpu_name": "NVIDIA GeForce RTX 5070",
        "voice_chat_hw_vram_mb": 8192,
    })
    plan = host.recommend_voice_plan(cfg, index_path=REPO / "packs" / "index.json",
                                     disk_free_mb=100_000)
    assert plan["mode"] == "local_both"
    assert plan["asr_backend"] == "qwen3"
    assert plan["tts_backend"] == "gpt_sovits"
    assert plan["pack_ids"] == ("asr-qwen3", "tts-gpt-sovits")
    assert plan["cloud_key_needed"] is False
    assert len(plan["packs"]) == 2
    assert "RTX 5070" in plan["gpu_text"]
    assert "本地语音" in plan["summary"]
    # 尚未发布时摘要要如实说明
    assert "尚未发布" in plan["summary"]


def test_recommend_voice_plan_cloud_without_gpu_or_cached_info(tmp_path):
    cfg = _Config(tmp_path, {})
    plan = host.recommend_voice_plan(cfg, index_path=REPO / "packs" / "index.json",
                                     disk_free_mb=100_000)
    assert plan["mode"] == "cloud"
    assert plan["asr_backend"] == "doubao_cloud"
    assert plan["tts_backend"] == "doubao_cloud"
    assert plan["pack_ids"] == ()
    assert plan["cloud_key_needed"] is True
    assert "豆包云" in plan["summary"]
    assert "not" not in plan["summary"]  # 人话文案，不漏代码字段


def test_recommend_voice_plan_reports_low_vram_and_disk(tmp_path):
    low_cfg = _Config(tmp_path, {
        "voice_chat_hw_gpu_name": "NVIDIA GeForce GTX 1650",
        "voice_chat_hw_vram_mb": 4096,
    })
    low_plan = host.recommend_voice_plan(
        low_cfg, index_path=REPO / "packs" / "index.json", disk_free_mb=100_000)
    assert low_plan["mode"] == "cloud"
    assert "显存不足" in low_plan["summary"]

    good_cfg = _Config(tmp_path, {
        "voice_chat_hw_gpu_name": "NVIDIA GeForce RTX 5070",
        "voice_chat_hw_vram_mb": 8192,
    })
    plan = host.recommend_voice_plan(
        good_cfg, index_path=REPO / "packs" / "index.json", disk_free_mb=100)
    assert plan["mode"] == "local_both"
    assert plan["disk_ok"] is False
    assert "磁盘可用空间可能不足" in plan["summary"]


def test_local_voice_plan_falls_back_to_whisper_plus_cloud_tts(tmp_path):
    cfg = _Config(tmp_path, {})
    plan = host.local_voice_plan(cfg, index_path=REPO / "packs" / "index.json",
                                 disk_free_mb=100_000)
    assert plan["mode"] == "local_whisper_cloud"
    assert plan["asr_backend"] == "whisper"
    assert plan["tts_backend"] == "doubao_cloud"
    assert plan["pack_ids"] == ("asr-whisper",)
    assert plan["cloud_key_needed"] is True
    assert [m.id for m in plan["packs"]] == ["asr-whisper"]
    assert "faster-whisper" in plan["summary"]


def test_resolve_tts_service_dir_prefers_config_then_installed_pack(tmp_path):
    cfg = _Config(tmp_path, {"voice_chat_tts_service_dir": ""})
    assert host.resolve_tts_service_dir(cfg) == ""
    pack_dir = tmp_path / "packs" / "tts-gpt-sovits"
    pack_dir.mkdir(parents=True)
    (pack_dir / "api_v2.py").write_text("", encoding="utf-8")
    registry = tmp_path / "packs" / "registry.json"
    registry.write_text(json.dumps({
        "schema": 1,
        "packs": {"tts-gpt-sovits": {
            "pack_id": "tts-gpt-sovits", "version": "1.0.0", "kind": "tts",
            "title": "GPT-SoVITS", "dir": "tts-gpt-sovits", "state": "installed",
            "entry": "runtime/python.exe",
        }},
    }), encoding="utf-8")
    assert host.resolve_tts_service_dir(cfg) == str(pack_dir)
    cfg.set("voice_chat_tts_service_dir", str(tmp_path / "custom"))
    assert host.resolve_tts_service_dir(cfg) == str(tmp_path / "custom")


def test_asr_service_pack_layout_and_command(tmp_path):
    from realtime_voice_chat.asr_service import LocalAsrServiceManager

    cfg_dir = tmp_path
    pack_dir = cfg_dir / "packs" / "asr-whisper"
    (pack_dir / "runtime").mkdir(parents=True)
    (pack_dir / "models" / "faster-whisper").mkdir(parents=True)
    (pack_dir / "models" / "faster-whisper" / "model.bin").write_bytes(b"m")
    entry_name = "python.exe" if __import__("os").name == "nt" else "python"
    (pack_dir / "runtime" / entry_name).write_bytes(b"")
    (pack_dir / "manifest.json").write_text(json.dumps({
        "schema": 1,
        "id": "asr-whisper",
        "kind": "asr",
        "version": "1.0.0",
        "title": "faster-whisper",
        "install": {"dir": "asr-whisper", "entry": f"runtime/{entry_name}",
                    "args": ["server.py", "--host", "{host}", "--port", "{port}",
                             "--model-dir", "{model_dir}", "--language", "{language}"]},
    }), encoding="utf-8")
    manager = LocalAsrServiceManager(config_dir=str(cfg_dir), backend="whisper",
                                     status_path=str(tmp_path / "status.json"),
                                     health_probe=lambda _url=None: {"healthy": False, "kind": "refused"})
    status = manager.status()
    assert status["state"] == "stopped"
    assert status["installed"] is True and status["model_found"] is True
    command = manager._build_command(status["model_path"])
    assert command[0] == str(pack_dir / "runtime" / entry_name)
    assert command[1] == "server.py"
    assert "--port" in command and "8001" in command
    assert "--model-dir" in command
    assert command[command.index("--model-dir") + 1] == status["model_path"]
    kwargs = manager._build_popen_kwargs()
    assert kwargs["cwd"] == str(pack_dir)
    assert kwargs["env"].get("PYTHONNOUSERSITE") == "1"
    assert "PYTHONPATH" not in kwargs["env"]
