# -*- coding: utf-8 -*-
"""Qwen3-ASR 本地工作进程与分发测试（假 torch/qwen_asr，不加载真实模型）。"""

from __future__ import annotations

import contextlib
import json
import sys
import threading
import types
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from realtime_voice_chat import asr_worker as worker_mod
from realtime_voice_chat import qwen3_asr_worker as qwen_mod
from realtime_voice_chat.asr import build_wav

pytestmark = pytest.mark.core


class _FakeCuda:
    def __init__(self, available: bool):
        self._available = available

    def is_available(self) -> bool:
        return self._available

    def device_count(self) -> int:
        return 1 if self._available else 0


def _fake_torch(available: bool = True):
    module = types.ModuleType("torch")
    module.float32 = "float32"
    module.bfloat16 = "bfloat16"
    module.cuda = _FakeCuda(available)

    class _InferenceMode:
        def __enter__(self):
            return None

        def __exit__(self, *_args):
            return False

    module.inference_mode = _InferenceMode
    return module


def install_fake_qwen3(monkeypatch, *, cuda=True, cuda_load_error="",
                       cuda_transcribe_error="", text="你好世界"):
    attempts = []
    created = []

    class FakeModel:
        def __init__(self, model_path, kwargs):
            self.model_path = model_path
            self.device_map = str(kwargs.get("device_map", ""))
            self.kwargs = kwargs
            self.max_new_tokens = kwargs.get("max_new_tokens")
            self.calls = []
            created.append(self)

        def transcribe(self, audio=None, language=None, context=""):
            if "cuda" in self.device_map and cuda_transcribe_error:
                raise RuntimeError(cuda_transcribe_error)
            self.calls.append({
                "audio": audio, "language": language, "context": context,
                "max_new_tokens": getattr(self, "max_new_tokens", None),
            })
            return [SimpleNamespace(text=text)]

    class FakeQwen3ASRModel:
        @classmethod
        def from_pretrained(cls, model_path, **kwargs):
            device_map = str(kwargs.get("device_map", ""))
            attempts.append(device_map)
            if "cuda" in device_map and cuda_load_error:
                raise RuntimeError(cuda_load_error)
            return FakeModel(model_path, kwargs)

    module = types.ModuleType("qwen_asr")
    module.Qwen3ASRModel = FakeQwen3ASRModel
    monkeypatch.setitem(sys.modules, "qwen_asr", module)
    monkeypatch.setitem(sys.modules, "torch", _fake_torch(cuda))
    return {"attempts": attempts, "created": created}


def make_qwen3_model_dir(root):
    directory = root / "qwen3-asr-0.6b"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "config.json").write_text(
        json.dumps({"model_type": "qwen3_asr",
                    "architectures": ["Qwen3ASRForConditionalGeneration"]}),
        encoding="utf-8")
    (directory / "model.safetensors").write_bytes(b"weights")
    return directory


def http_json(url, *, method="GET", data=None, headers=None, timeout=5.0):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        resp = opener.open(req, timeout=timeout)
        try:
            status = resp.status
            body = resp.read()
        finally:
            resp.close()
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            body = exc.read()
        finally:
            exc.close()
    return status, json.loads(body.decode("utf-8"))


@contextlib.contextmanager
def qwen_server(tmp_path, monkeypatch, *, load=True, **fake_kwargs):
    fake = install_fake_qwen3(monkeypatch, **fake_kwargs)
    model_dir = make_qwen3_model_dir(tmp_path)
    logs = []
    engine = qwen_mod.Qwen3AsrEngine(model_dir=str(model_dir), device="auto",
                                     language="zh", log=logs.append)
    result = engine.load() if load else None
    server = worker_mod.create_server("127.0.0.1", 0, engine, logs.append)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield {"engine": engine, "url": url, "logs": logs, "model_dir": model_dir,
               "result": result, "fake": fake}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


def test_qwen_language_name_mapping():
    assert qwen_mod.qwen_language_name("zh") == "Chinese"
    assert qwen_mod.qwen_language_name("zh-CN") == "Chinese"
    assert qwen_mod.qwen_language_name("en") == "English"
    assert qwen_mod.qwen_language_name("ja") == "Japanese"
    assert qwen_mod.qwen_language_name("Japanese") == "Japanese"
    assert qwen_mod.qwen_language_name("fr") == "fr"  # 未收录值原样透传，不再做产品别名
    assert qwen_mod.qwen_language_name("") is None
    assert qwen_mod.qwen_language_name("auto") is None


def test_collect_qwen3_text_variants():
    assert qwen_mod.collect_qwen3_text(" 直接文本 ") == "直接文本"
    assert qwen_mod.collect_qwen3_text([SimpleNamespace(text=" 你好")]) == "你好"
    assert qwen_mod.collect_qwen3_text([{"text": "a"}, {"text": "b"}]) == "ab"
    assert qwen_mod.collect_qwen3_text(None) == ""


def test_resolve_device_auto_uses_cuda_only_when_torch_cuda_ready(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", _fake_torch(True))
    assert qwen_mod.resolve_device("auto") == "cuda"
    monkeypatch.setitem(sys.modules, "torch", _fake_torch(False))
    assert qwen_mod.resolve_device("auto") == "cpu"
    assert qwen_mod.resolve_device("cuda") == "cuda"
    assert qwen_mod.resolve_device("cpu") == "cpu"


def test_qwen_worker_loading_then_ready(tmp_path, monkeypatch):
    with qwen_server(tmp_path, monkeypatch, load=False) as ctx:
        status, data = http_json(ctx["url"] + "/health")
        assert status == 503
        assert data["ok"] is False and data["loading"] is True
        assert data["engine"] == qwen_mod.ENGINE_NAME
        assert ctx["engine"].load() is True
        status, data = http_json(ctx["url"] + "/health")
        assert status == 200
        assert data["ready"] is True
        assert data["engine"] == "qwen3-asr"
        assert data["device"] == "cuda"
        assert data["model"] == str(ctx["model_dir"])


def test_qwen_worker_transcribe_roundtrip(tmp_path, monkeypatch):
    with qwen_server(tmp_path, monkeypatch) as ctx:
        pcm = b"\x00\x01" * 800
        wav = build_wav(pcm)
        status, data = http_json(
            ctx["url"] + "/v1/audio/transcriptions", method="POST", data=wav,
            headers={"Content-Type": "audio/wav"})
        assert status == 200
        assert data == {"text": "你好世界"}
        model = ctx["fake"]["created"][-1]
        assert model.device_map == "cuda:0"
        call = model.calls[-1]
        assert call["language"] == "Chinese"
        audio, sample_rate = call["audio"]
        assert sample_rate == 16000
        assert len(audio) == 800


def test_qwen_worker_auto_cuda_load_error_falls_back_to_cpu(tmp_path, monkeypatch):
    with qwen_server(tmp_path, monkeypatch, cuda_load_error="CUDA OOM") as ctx:
        assert ctx["result"] is True
        assert ctx["fake"]["attempts"] == ["cuda:0", "cpu"]
        status, data = http_json(ctx["url"] + "/health")
        assert status == 200 and data["device"] == "cpu"
        assert any("回退 CPU" in line for line in ctx["logs"])


def test_qwen_worker_auto_cuda_transcribe_error_falls_back_to_cpu(tmp_path, monkeypatch):
    with qwen_server(tmp_path, monkeypatch,
                     cuda_transcribe_error="CUDA out of memory") as ctx:
        wav = build_wav(b"\x00\x01" * 100)
        status, data = http_json(
            ctx["url"] + "/v1/audio/transcriptions", method="POST", data=wav,
            headers={"Content-Type": "audio/wav"})
        assert status == 200 and data["text"] == "你好世界"
        status, health = http_json(ctx["url"] + "/health")
        assert status == 200 and health["device"] == "cpu"
        assert [model.device_map for model in ctx["fake"]["created"]] == ["cuda:0", "cpu"]
        assert any("回退 CPU" in line for line in ctx["logs"])


def test_qwen_worker_explicit_cuda_error_is_not_swallowed(tmp_path, monkeypatch):
    fake = install_fake_qwen3(
        monkeypatch, cuda_transcribe_error="Library cublas64_12.dll is not found")
    model_dir = make_qwen3_model_dir(tmp_path)
    engine = qwen_mod.Qwen3AsrEngine(model_dir=str(model_dir), device="cuda",
                                     language="zh", log=lambda *_a, **_k: None)
    assert engine.load() is True
    with pytest.raises(RuntimeError):
        engine.transcribe(build_wav(b"\x00\x01" * 100))
    assert fake["attempts"] == ["cuda:0"]


def test_qwen_worker_build_kwargs_cuda_and_cpu(tmp_path, monkeypatch):
    with qwen_server(tmp_path, monkeypatch) as ctx:
        cuda_model = ctx["fake"]["created"][-1]
        assert cuda_model.kwargs["device_map"] == "cuda:0"
        assert cuda_model.kwargs["dtype"] == "bfloat16"

    model_dir = make_qwen3_model_dir(tmp_path)
    fake = install_fake_qwen3(monkeypatch, cuda=False)
    engine = qwen_mod.Qwen3AsrEngine(model_dir=str(model_dir), device="cpu",
                                     language="zh", log=lambda *_a: None)
    assert engine.load() is True
    cpu_model = fake["created"][-1]
    assert cpu_model.kwargs["device_map"] == "cpu"
    assert cpu_model.kwargs["dtype"] == "float32"


def test_qwen_worker_torch_compile_default_off(tmp_path, monkeypatch):
    monkeypatch.delenv(qwen_mod.TORCH_COMPILE_ENV, raising=False)
    with qwen_server(tmp_path, monkeypatch) as ctx:
        assert ctx["result"] is True
        assert ctx["fake"]["created"][-1].kwargs["device_map"] == "cuda:0"


def test_qwen_worker_torch_compile_env_enabled_and_fallback(tmp_path, monkeypatch):
    compiled = []

    class CompilingModel:
        def __init__(self, inner):
            self.inner = inner
            self.device_map = inner.device_map
            self.kwargs = inner.kwargs

        def transcribe(self, *args, **kwargs):
            return self.inner.transcribe(*args, **kwargs)

    def _fake_compile(model):
        compiled.append(model)
        return CompilingModel(model)

    model_dir = make_qwen3_model_dir(tmp_path)
    fake = install_fake_qwen3(monkeypatch, cuda=False)
    torch_module = sys.modules["torch"]
    torch_module.compile = _fake_compile
    monkeypatch.setenv(qwen_mod.TORCH_COMPILE_ENV, "1")
    logs = []
    engine = qwen_mod.Qwen3AsrEngine(model_dir=str(model_dir), device="cpu",
                                     language="zh", log=logs.append)
    assert engine.load() is True
    assert len(compiled) == 1
    assert isinstance(engine._model, CompilingModel)
    assert engine.transcribe(build_wav(b"\x00\x01" * 100)) == "你好世界"
    assert fake["created"][-1].calls

    def _failing_compile(_model):
        raise RuntimeError("compile unsupported")

    torch_module.compile = _failing_compile
    logs.clear()
    fake2 = install_fake_qwen3(monkeypatch, cuda=False)
    sys.modules["torch"].compile = _failing_compile
    engine2 = qwen_mod.Qwen3AsrEngine(model_dir=str(model_dir), device="cpu",
                                      language="zh", log=logs.append)
    assert engine2.load() is True
    assert engine2._model is fake2["created"][-1]
    assert engine2.transcribe(build_wav(b"\x00\x01" * 100)) == "你好世界"
    assert any("退回 eager" in line for line in logs)


def test_pet_main_dispatches_qwen3_worker(monkeypatch):
    from pet import __main__ as pet_main

    called = []
    monkeypatch.setattr(
        qwen_mod, "main", lambda argv: called.append(("qwen3", list(argv))) or 0)
    monkeypatch.setattr(
        worker_mod, "main", lambda argv: called.append(("whisper", list(argv))) or 0)
    monkeypatch.setattr(
        sys, "argv",
        ["pet", "--local-asr-service", "--engine", "qwen3", "--port", "8002"])
    assert pet_main._run_local_asr_worker() == 0
    assert called == [("qwen3", ["--local-asr-service", "--engine", "qwen3",
                                 "--port", "8002"])]

    called.clear()
    monkeypatch.setattr(
        sys, "argv", ["pet", "--local-asr-service", "--engine", "whisper"])
    assert pet_main._run_local_asr_worker() == 0
    assert called == [("whisper", ["--local-asr-service", "--engine", "whisper"])]


def test_calc_max_tokens_by_duration():
    assert qwen_mod.calc_max_tokens(0.0) == 32
    assert qwen_mod.calc_max_tokens(0.5) == 32
    assert qwen_mod.calc_max_tokens(5.0) == 50
    assert qwen_mod.calc_max_tokens(30.0) == 256
    assert qwen_mod.calc_max_tokens(120.0) == 256


def test_qwen_worker_limits_max_tokens_for_short_audio_and_restores(tmp_path, monkeypatch):
    with qwen_server(tmp_path, monkeypatch) as ctx:
        pcm = bytes([0, 1]) * 800  # 50ms → 32 token 上限
        wav = build_wav(pcm)
        status, data = http_json(
            ctx["url"] + "/v1/audio/transcriptions", method="POST", data=wav,
            headers={"Content-Type": "audio/wav"})
        assert status == 200 and data["text"] == "你好世界"
        model = ctx["fake"]["created"][-1]
        assert model.calls[-1]["max_new_tokens"] == 32
        assert model.max_new_tokens == qwen_mod.MAX_NEW_TOKENS
