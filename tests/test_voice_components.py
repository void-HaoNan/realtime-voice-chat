# -*- coding: utf-8 -*-
"""外部语音组件下载/安装器：计划选择、续传、取消、GPT-SoVITS 安装与作业事件。"""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

import pet.voice_components as vc
from pet.config import Config


@pytest.fixture(autouse=True)
def _isolate_local_model_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    monkeypatch.delenv("LOCAL_ASR_MODEL_DIR", raising=False)
    monkeypatch.delenv("LOCAL_QWEN3_ASR_MODEL_DIR", raising=False)


def _gpu_config(tmp_path):
    cfg = Config(tmp_path)
    cfg.set("voice_chat_hw_gpu_name", "NVIDIA GeForce RTX 5070")
    cfg.set("voice_chat_hw_vram_mb", 8192)
    return cfg


def test_local_plan_prefers_qwen_on_gpu_and_falls_back_to_whisper_without_runtime(
        tmp_path, monkeypatch):
    cfg = _gpu_config(tmp_path)
    monkeypatch.setattr(vc, "qwen_runtime_available", lambda: True)
    plan = vc.local_voice_plan(cfg, disk_free_mb=100_000)
    assert plan["mode"] == "local_both"
    assert plan["asr_backend"] == "qwen3"
    assert plan["tts_backend"] == "gpt_sovits"
    ids = [m.id for m in plan["packs"]]
    assert ids == ["asr-qwen3", "tts-gpt-sovits"]
    assert all(m.external and m.archive.published for m in plan["packs"])
    assert plan["total_size_mb"] > 10000  # 1.8GB 模型 + 10.6GB GPT-SoVITS

    monkeypatch.setattr(vc, "qwen_runtime_available", lambda: False)
    fallback = vc.local_voice_plan(cfg, disk_free_mb=100_000)
    assert fallback["asr_backend"] == "whisper"
    assert [m.id for m in fallback["packs"]] == ["asr-whisper", "tts-gpt-sovits"]
    assert "faster-whisper" in fallback["summary"]


def test_local_plan_detects_existing_gpt_sovits_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(vc, "qwen_runtime_available", lambda: False)
    cfg = _gpu_config(tmp_path)
    service_dir = tmp_path / "GPT-SoVITS-v5"
    (service_dir / "runtime").mkdir(parents=True)
    (service_dir / "runtime" / "python.exe").write_bytes(b"x")
    (service_dir / "api_v2.py").write_text("", encoding="utf-8")
    cfg.set("voice_chat_tts_service_dir", str(service_dir))
    plan = vc.local_voice_plan(cfg, disk_free_mb=100_000)
    assert [m.id for m in plan["packs"]] == ["asr-whisper"]


def test_local_plan_reports_disk_shortage(tmp_path, monkeypatch):
    monkeypatch.setattr(vc, "qwen_runtime_available", lambda: False)
    cfg = _gpu_config(tmp_path)
    plan = vc.local_voice_plan(cfg, disk_free_mb=10)
    assert plan["disk_ok"] is False
    assert "磁盘可用空间可能不足" in plan["summary"]


class _FakeResponse:
    def __init__(self, data: bytes, status: int = 200):
        self._data = data
        self._pos = 0
        self.status = status
        self.code = status

    def read(self, n: int = -1) -> bytes:
        if self._pos >= len(self._data):
            return b""
        end = len(self._data) if n < 0 else self._pos + n
        chunk = self._data[self._pos:end]
        self._pos = end
        return chunk


def test_download_file_resumes_from_part_and_verifies_size(tmp_path, monkeypatch):
    data = b"abcdefghij"
    target = tmp_path / "model.bin"
    part = target.with_name(target.name + ".part")
    part.write_bytes(data[:4])
    seen = {}

    def fake_open(url, headers=None, timeout=30.0):
        seen["range"] = (headers or {}).get("Range")
        start = int(seen["range"].split("=")[1].rstrip("-"))
        return _FakeResponse(data[start:], status=206)

    monkeypatch.setattr(vc, "_open_url", fake_open)
    events = []
    vc._download_file(["https://example.test/model.bin"], target, len(data),
                      progress=events.append, label="model")
    assert seen["range"] == "bytes=4-"
    assert target.read_bytes() == data
    assert not part.exists()
    assert events and events[-1]["downloaded"] == len(data)


def test_download_file_rejects_size_mismatch_and_supports_cancel(tmp_path, monkeypatch):
    target = tmp_path / "bad.bin"
    monkeypatch.setattr(
        vc, "_open_url",
        lambda url, headers=None, timeout=30.0: _FakeResponse(b"short", status=200))
    with pytest.raises(vc.ComponentError) as exc:
        vc._download_file(["https://example.test/bad.bin"], target, 100, label="bad")
    assert exc.value.code == "size_mismatch"
    assert not target.exists()

    cancel = threading.Event()
    cancel.set()
    calls = []

    def fake_open(url, headers=None, timeout=30.0):
        calls.append(url)
        return _FakeResponse(b"chunk" * 10, status=200)

    monkeypatch.setattr(vc, "_open_url", fake_open)
    with pytest.raises(vc.ComponentCancelled):
        vc._download_file(["https://example.test/a.bin"], tmp_path / "a.bin",
                          50, cancel=cancel, label="a")
    assert calls and calls[0] == "https://example.test/a.bin"


def test_install_gpt_sovits_downloads_extracts_and_returns_config_updates(
        tmp_path, monkeypatch):
    cfg = Config(tmp_path)
    comp = vc.gpt_sovits_component(cfg)
    archive_name = comp.archive.name

    def fake_download(urls, target, expected_size, **kwargs):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"archive")

    def fake_extract(archive_path, staging, **kwargs):
        root = staging / "GPT-SoVITS-v5-20261006nvidia50x0"
        (root / "runtime").mkdir(parents=True)
        (root / "runtime" / "python.exe").write_bytes(b"x")
        (root / "api_v2.py").write_text("", encoding="utf-8")
        return root

    monkeypatch.setattr(vc, "_download_file", fake_download)
    monkeypatch.setattr(vc, "_extract_archive", fake_extract)
    monkeypatch.setattr(vc, "_disk_free_mb", lambda _cfg: 999_999)
    updates = vc.install_component(comp, cfg)
    dest = vc._gpt_sovits_dir(cfg)
    assert (dest / "api_v2.py").is_file()
    assert updates["voice_chat_tts_service_dir"] == str(dest)
    assert not (vc.config_root(cfg) / "cache" / "voice_components" / archive_name).exists()


def test_voice_component_job_requires_consent_and_emits_config_updates(tmp_path, monkeypatch):
    cfg = Config(tmp_path)
    comp = vc.whisper_component(cfg)
    monkeypatch.setattr(vc, "install_component", lambda *a, **k: {"x": 1})

    denied = vc.VoiceComponentJob(comp, cfg, consent=False)
    denied.start()
    denied._thread.join(timeout=5)
    events = denied.poll()
    assert events[0][0] == "error" and events[0][1]["code"] == "consent_required"

    job = vc.VoiceComponentJob(comp, cfg, consent=True)
    job.start()
    job._thread.join(timeout=5)
    events = job.poll()
    assert events[-1][0] == "done"
    assert events[-1][1]["config_updates"] == {"x": 1}
    assert job.config_updates == {"x": 1}
