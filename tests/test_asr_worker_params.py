# -*- coding: utf-8 -*-
"""faster-whisper 工作进程推理参数与 CUDA compute_type 测试（假 faster_whisper 模块）。"""

from __future__ import annotations

import sys
import types

import pytest

from realtime_voice_chat import asr_worker as worker_mod
from realtime_voice_chat.asr import build_wav

pytestmark = pytest.mark.core


class FakeSegment:
    def __init__(self, text):
        self.text = text


def make_model_dir(tmp_path):
    model_dir = tmp_path / "model"
    model_dir.mkdir()
    (model_dir / "model.bin").write_bytes(b"model")
    return model_dir


def install_fake_whisper(monkeypatch, *, cuda_transcribe_error="", legacy=False):
    created = []
    attempts = []

    class FakeWhisperModel:
        def __init__(self, model_path, device="auto", **kwargs):
            attempts.append({"device": device, **kwargs})
            self.model_path = model_path
            self.device = device
            self.kwargs = kwargs
            self.calls = []
            created.append(self)

        def transcribe(self, audio, language=None, vad_filter=False, **kwargs):
            if self.device == "cuda" and cuda_transcribe_error:
                raise RuntimeError(cuda_transcribe_error)
            call = {"audio": audio, "language": language, "vad_filter": vad_filter}
            if not legacy:
                call.update(kwargs)
            self.calls.append(call)
            return ([FakeSegment("你好")], None)

    module = types.ModuleType("faster_whisper")
    module.WhisperModel = FakeWhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    return {"attempts": attempts, "created": created}


def test_build_model_cuda_prefers_int8_float16_and_cpu_keeps_int8(tmp_path, monkeypatch):
    fake = install_fake_whisper(monkeypatch)
    model_dir = make_model_dir(tmp_path)
    monkeypatch.setattr(
        worker_mod, "_resolve_device", lambda d: "cuda" if d == "auto" else d)
    logs = []
    engine = worker_mod.AsrEngine(model_dir=str(model_dir), device="auto",
                                  language="zh", log=logs.append)
    assert engine.load() is True
    assert fake["attempts"] == [{"device": "cuda", "compute_type": "int8_float16"}]
    assert engine.health()[1]["device"] == "cuda"

    cpu_engine = worker_mod.AsrEngine(model_dir=str(model_dir), device="cpu",
                                      language="zh", log=logs.append)
    assert cpu_engine.load() is True
    assert fake["attempts"][-1] == {"device": "cpu", "compute_type": "int8"}


@pytest.mark.parametrize("error_type,message", [
    (TypeError, "unexpected keyword argument 'compute_type'"),
    (ValueError, "compute type int8_float16 not supported"),
    (RuntimeError, "compute type int8_float16 is not supported on this device"),
])
def test_build_model_cuda_falls_back_to_default_compute_type(tmp_path, monkeypatch,
                                                             error_type, message):
    attempts = []

    class FakeWhisperModel:
        def __init__(self, model_path, device="auto", **kwargs):
            attempts.append({"device": device, **kwargs})
            if "compute_type" in kwargs and device == "cuda":
                raise error_type(message)
            self.device = device

        def transcribe(self, audio, language=None, vad_filter=False, **kwargs):
            return ([FakeSegment("你好")], None)

    module = types.ModuleType("faster_whisper")
    module.WhisperModel = FakeWhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    model_dir = make_model_dir(tmp_path)
    monkeypatch.setattr(
        worker_mod, "_resolve_device", lambda d: "cuda" if d == "auto" else d)
    engine = worker_mod.AsrEngine(model_dir=str(model_dir), device="auto",
                                  language="zh", log=lambda *_a: None)
    assert engine.load() is True
    assert attempts == [
        {"device": "cuda", "compute_type": "int8_float16"},
        {"device": "cuda"},
    ]
    assert engine.health()[1]["device"] == "cuda"


def test_transcribe_passes_latency_kwargs(tmp_path, monkeypatch):
    fake = install_fake_whisper(monkeypatch)
    model_dir = make_model_dir(tmp_path)
    engine = worker_mod.AsrEngine(model_dir=str(model_dir), device="cpu",
                                  language="zh", log=lambda *_a: None)
    assert engine.load() is True
    assert engine.transcribe(build_wav(b"\x00\x01" * 100), language="en") == "你好"
    call = fake["created"][0].calls[-1]
    assert call["language"] == "en"
    assert call["vad_filter"] is True
    assert call["beam_size"] == 1
    assert call["condition_on_previous_text"] is False
    assert call["without_timestamps"] is True


def test_transcribe_falls_back_when_model_rejects_new_kwargs(tmp_path, monkeypatch):
    fake = install_fake_whisper(monkeypatch, legacy=True)
    model_dir = make_model_dir(tmp_path)
    engine = worker_mod.AsrEngine(model_dir=str(model_dir), device="cpu",
                                  language="zh", log=lambda *_a: None)
    assert engine.load() is True
    assert engine.transcribe(build_wav(b"\x00\x01" * 100)) == "你好"
    call = fake["created"][0].calls[-1]
    assert call["language"] == "zh"
    assert call["vad_filter"] is True


def test_auto_cuda_transcribe_error_falls_back_to_cpu_with_fast_kwargs(tmp_path,
                                                                      monkeypatch):
    fake = install_fake_whisper(monkeypatch, cuda_transcribe_error="CUDA out of memory")
    model_dir = make_model_dir(tmp_path)
    monkeypatch.setattr(
        worker_mod, "_resolve_device", lambda d: "cuda" if d == "auto" else d)
    logs = []
    engine = worker_mod.AsrEngine(model_dir=str(model_dir), device="auto",
                                  language="zh", log=logs.append)
    assert engine.load() is True
    assert engine.transcribe(build_wav(b"\x00\x01" * 100)) == "你好"
    assert [model.device for model in fake["created"]] == ["cuda", "cpu"]
    assert engine.health()[1]["device"] == "cpu"
    assert fake["created"][0].calls == []
    cpu_call = fake["created"][1].calls[-1]
    assert cpu_call["beam_size"] == 1
    assert cpu_call["condition_on_previous_text"] is False
    assert cpu_call["without_timestamps"] is True
    assert cpu_call["vad_filter"] is True
    assert any("回退 CPU" in line for line in logs)
