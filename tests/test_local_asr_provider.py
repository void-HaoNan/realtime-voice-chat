# -*- coding: utf-8 -*-
"""本地语音转写 provider（LocalWhisperAsr）与 HTTP 工作进程（asr_worker）测试。

网络边界全部用 127.0.0.1 临时端口上的真实本地 HTTP 服务；faster-whisper 用注入
sys.modules 的假模块替代（不加载真实模型、不联网）。
"""

from __future__ import annotations

import contextlib
import http.client
import json
import socket
import struct
import sys
import threading
import types
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from realtime_voice_chat import asr as asr_mod
from realtime_voice_chat import asr_worker as worker_mod
from realtime_voice_chat.asr import (
    MAX_BUFFER_BYTES,
    AsrUnavailable,
    LocalWhisperAsr,
    build_wav,
)
from realtime_voice_chat.asr_service import DEFAULT_URL

pytestmark = pytest.mark.core


# ------------------------------------------------------------------ 本地 HTTP 服务桩


class Recorder:
    def __init__(self):
        self.health_status = 200
        self.health_body = {"ok": True, "ready": True}
        self.health_sequence = []
        self.transcribe_status = 200
        self.transcribe_body = {"text": "你好世界"}
        self.health_calls = 0
        self.requests = []
        self.lock = threading.Lock()


@pytest.fixture
def local_asr_server():
    rec = Recorder()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def _send(self, code, payload):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(int(code))
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass

        def do_GET(self):
            if self.path != "/health":
                self._send(404, {"error": "not found"})
                return
            rec.health_calls += 1
            if rec.health_sequence:
                status, body = rec.health_sequence.pop(0)
            else:
                status, body = rec.health_status, rec.health_body
            self._send(status, body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = self.rfile.read(length) if length else b""
            with rec.lock:
                rec.requests.append({
                    "path": self.path,
                    "content_type": self.headers.get("Content-Type", ""),
                    "body": body,
                })
            if self.path != "/v1/audio/transcriptions":
                self._send(404, {"error": "not found"})
                return
            self._send(rec.transcribe_status, rec.transcribe_body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield rec, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


def _wav_payload(wav: bytes) -> bytes:
    assert wav[:4] == b"RIFF"
    assert wav[8:12] == b"WAVE"
    size = struct.unpack("<I", wav[40:44])[0]
    return wav[44:44 + size]


# ------------------------------------------------------------------ LocalWhisperAsr


def test_build_wav_header_fields():
    pcm = b"\x01\x02" * 10
    wav = build_wav(pcm)
    assert len(wav) == 44 + len(pcm)
    audio_format, channels, rate, byte_rate, align, bits = struct.unpack(
        "<HHIIHH", wav[20:36])
    assert (audio_format, channels, rate, bits) == (1, 1, 16000, 16)
    assert byte_rate == 32000
    assert align == 2
    assert _wav_payload(wav) == pcm


def test_provider_availability_and_defaults():
    assert LocalWhisperAsr().availability() == "ok"
    assert LocalWhisperAsr(url="").availability() == "no_url"
    assert LocalWhisperAsr.name == "本地语音转写"
    assert LocalWhisperAsr()._url == DEFAULT_URL.rstrip("/")


def test_start_transcribe_roundtrip(local_asr_server):
    rec, url = local_asr_server
    finals, errors, logs = [], [], []
    asr = LocalWhisperAsr(url, language="zh", timeout=5.0,
                          on_final=finals.append, on_error=errors.append,
                          log=logs.append)
    asr.start()
    assert asr.is_closed() is False
    pcm = b"\x10\x00" * 800
    asr.feed(pcm)
    asr.stop()
    asr.join(5.0)
    assert finals == ["你好世界"]
    assert errors == []
    assert rec.health_calls >= 1
    assert len(rec.requests) == 1
    request = rec.requests[0]
    assert request["path"] == "/v1/audio/transcriptions"
    assert "multipart/form-data" in request["content_type"]
    fields, files = worker_mod.parse_multipart(
        request["content_type"], request["body"])
    assert fields["language"] == "zh"
    assert fields["response_format"] == "json"
    assert _wav_payload(files["file"]) == pcm
    audio_format, channels, rate, _br, _al, bits = struct.unpack(
        "<HHIIHH", files["file"][20:36])
    assert (audio_format, channels, rate, bits) == (1, 1, 16000, 16)


def test_start_health_503_raises_unavailable(local_asr_server):
    rec, url = local_asr_server
    rec.health_status = 503
    rec.health_body = {"ok": False, "ready": False, "error": "模型加载中",
                       "loading": True}
    errors = []
    asr = LocalWhisperAsr(url, timeout=3.0, on_error=errors.append,
                          log=lambda *_a, **_k: None)
    with pytest.raises(AsrUnavailable) as excinfo:
        asr.start(timeout=0.3)
    assert "模型加载中" in str(excinfo.value)
    assert asr.is_closed() is True
    asr.stop()
    asr.join(1.0)
    assert rec.requests == []
    assert errors == []


def test_start_waits_while_model_loading_then_succeeds(local_asr_server):
    rec, url = local_asr_server
    loading = (503, {"ok": False, "ready": False, "error": "模型加载中",
                     "loading": True})
    rec.health_sequence = [loading, loading, (200, {"ok": True, "ready": True})]
    asr = LocalWhisperAsr(url, language="zh", timeout=5.0,
                          on_error=lambda *_a: None, log=lambda *_a, **_k: None)
    asr.start(timeout=2.0)
    assert asr.is_closed() is False
    assert rec.health_calls == 3
    asr.stop()


def test_start_health_200_not_ok_raises(local_asr_server):
    rec, url = local_asr_server
    rec.health_status = 200
    rec.health_body = {"ok": False, "error": "模型加载失败"}
    asr = LocalWhisperAsr(url, timeout=3.0, log=lambda *_a, **_k: None)
    with pytest.raises(AsrUnavailable) as excinfo:
        asr.start(timeout=2.0)
    assert "模型加载失败" in str(excinfo.value)


def test_start_connection_refused_raises():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    asr = LocalWhisperAsr(f"http://127.0.0.1:{port}", timeout=2.0,
                          log=lambda *_a, **_k: None)
    with pytest.raises(AsrUnavailable) as excinfo:
        asr.start(timeout=1.0)
    assert "连接失败" in str(excinfo.value)
    assert asr.is_closed() is True


def test_stop_without_audio_no_request_no_callbacks(local_asr_server):
    rec, url = local_asr_server
    finals, errors = [], []
    asr = LocalWhisperAsr(url, timeout=3.0, on_final=finals.append,
                          on_error=errors.append, log=lambda *_a, **_k: None)
    asr.start()
    asr.stop()
    asr.join(1.0)
    assert rec.requests == []
    assert finals == []
    assert errors == []
    assert asr.is_closed() is True


def test_stop_idempotent_and_callbacks_once(local_asr_server):
    rec, url = local_asr_server
    finals, errors = [], []
    asr = LocalWhisperAsr(url, timeout=3.0, on_final=finals.append,
                          on_error=errors.append, log=lambda *_a, **_k: None)
    asr.start()
    asr.feed(b"\x01\x00" * 400)
    asr.stop()
    asr.feed(b"\x02\x00" * 400)  # 关闭后的 feed 必须被忽略
    asr.stop()
    asr.join(5.0)
    assert len(rec.requests) == 1
    assert finals == ["你好世界"]
    assert errors == []


def test_transcribe_error_calls_on_error_once(local_asr_server):
    rec, url = local_asr_server
    rec.transcribe_status = 500
    rec.transcribe_body = {"error": "识别失败"}
    finals, errors = [], []
    asr = LocalWhisperAsr(url, timeout=3.0, on_final=finals.append,
                          on_error=errors.append, log=lambda *_a, **_k: None)
    asr.start()
    asr.feed(b"\x01\x00" * 400)
    asr.stop()
    asr.stop()
    asr.join(5.0)
    assert finals == []
    assert len(errors) == 1
    assert "本地语音转写失败" in errors[0]
    assert "识别失败" in errors[0]


def test_empty_text_does_not_call_final(local_asr_server):
    rec, url = local_asr_server
    rec.transcribe_body = {"text": "   "}
    finals, errors = [], []
    asr = LocalWhisperAsr(url, timeout=3.0, on_final=finals.append,
                          on_error=errors.append, log=lambda *_a, **_k: None)
    asr.start()
    asr.feed(b"\x01\x00" * 400)
    asr.stop()
    asr.join(5.0)
    assert finals == []
    assert errors == []
    assert len(rec.requests) == 1


def test_buffer_capped_at_30_seconds(local_asr_server):
    rec, url = local_asr_server
    logs = []
    asr = LocalWhisperAsr(url, timeout=3.0, log=logs.append)
    asr.start()
    asr.feed(b"\x01\x00" * (MAX_BUFFER_BYTES // 2))
    asr.feed(b"\x02\x00" * 500)
    assert len(asr._buffer) <= MAX_BUFFER_BYTES
    asr.stop()
    asr.join(5.0)
    request = rec.requests[0]
    _fields, files = worker_mod.parse_multipart(
        request["content_type"], request["body"])
    payload = _wav_payload(files["file"])
    assert len(payload) == MAX_BUFFER_BYTES
    assert payload.endswith(b"\x02\x00" * 500)
    assert any("丢弃" in line for line in logs)


# ------------------------------------------------------------------ asr_worker


class FakeSegment:
    def __init__(self, text):
        self.text = text


def install_fake_faster_whisper(monkeypatch, *, load_error="", transcribe_error=""):
    created = []

    class FakeWhisperModel:
        def __init__(self, model_path, device="auto", **kwargs):
            if load_error:
                raise RuntimeError(load_error)
            self.model_path = model_path
            self.device = device
            self.kwargs = kwargs
            self.calls = []
            created.append(self)

        def transcribe(self, audio, language=None, vad_filter=False, **kwargs):
            if transcribe_error:
                raise RuntimeError(transcribe_error)
            self.calls.append({"audio": audio, "language": language,
                               "vad_filter": vad_filter, **kwargs})
            return ([FakeSegment(" 你好"), FakeSegment("世界")], None)

    module = types.ModuleType("faster_whisper")
    module.WhisperModel = FakeWhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    return created


@contextlib.contextmanager
def worker_server(tmp_path, monkeypatch, *, load=True, load_error="",
                  transcribe_error=""):
    created = install_fake_faster_whisper(
        monkeypatch, load_error=load_error, transcribe_error=transcribe_error)
    model_dir = tmp_path / "model"
    model_dir.mkdir(exist_ok=True)
    (model_dir / "model.bin").write_bytes(b"model")
    logs = []
    engine = worker_mod.AsrEngine(model_dir=str(model_dir), device="cpu",
                                  language="zh", log=logs.append)
    load_result = engine.load() if load else None
    server = worker_mod.create_server("127.0.0.1", 0, engine, logs.append)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield {
            "engine": engine,
            "url": url,
            "created": created,
            "logs": logs,
            "model_dir": model_dir,
            "load_result": load_result,
            "server": server,
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


def http_json(url, *, method="GET", data=None, headers=None, timeout=5.0):
    req = urllib.request.Request(url, data=data, headers=headers or {},
                                 method=method)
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


def build_multipart(fields, files, boundary):
    chunks = []
    for name, value in fields.items():
        chunks.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'
            f"\r\n\r\n{value}\r\n".encode("utf-8"))
    for name, filename, data in files:
        chunks.append(
            (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; '
             f'filename="{filename}"\r\nContent-Type: audio/wav\r\n\r\n').encode("utf-8"))
        chunks.append(data)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("ascii"))
    return b"".join(chunks)


def test_worker_health_loading_then_ready(tmp_path, monkeypatch):
    with worker_server(tmp_path, monkeypatch, load=False) as ctx:
        url = ctx["url"]
        status, data = http_json(url + "/health")
        assert status == 503
        assert data["ok"] is False
        assert data["loading"] is True
        assert "加载中" in data["error"]

        assert ctx["engine"].load() is True
        status, data = http_json(url + "/health")
        assert status == 200
        assert data["ok"] is True
        assert data["ready"] is True
        assert data["engine"] == "faster-whisper"
        assert data["model"] == str(ctx["model_dir"])
        assert data["device"] == "cpu"
        assert len(ctx["created"]) == 1
        assert ctx["created"][0].model_path == str(ctx["model_dir"])
        assert ctx["created"][0].device == "cpu"

        status, data = http_json(url + "/nope")
        assert status == 404


def test_worker_health_load_failure(tmp_path, monkeypatch):
    with worker_server(tmp_path, monkeypatch, load=False,
                       load_error="boom load") as ctx:
        assert ctx["engine"].load() is False
        status, data = http_json(ctx["url"] + "/health")
        assert status == 503
        assert data["ok"] is False
        assert data["loading"] is False
        assert "boom load" in data["error"]
        assert any("加载失败" in line for line in ctx["logs"])


def test_worker_transcribe_multipart_and_raw(tmp_path, monkeypatch):
    with worker_server(tmp_path, monkeypatch) as ctx:
        url = ctx["url"]
        pcm = b"\x00\x01" * 800
        wav = build_wav(pcm)
        boundary = "TESTBOUNDARY123"
        body = build_multipart(
            {"language": "en", "response_format": "json"},
            [("file", "audio.wav", wav)],
            boundary,
        )
        status, data = http_json(
            url + "/v1/audio/transcriptions", method="POST", data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        assert status == 200
        assert data == {"text": "你好世界"}
        model = ctx["created"][0]
        call = model.calls[-1]
        assert call["language"] == "en"
        assert call["vad_filter"] is True
        assert call["beam_size"] == 1
        assert call["condition_on_previous_text"] is False
        assert call["without_timestamps"] is True
        assert len(call["audio"]) == len(pcm) // 2

        # 裸 WAV 请求体，language 走引擎默认 zh
        status, data = http_json(
            url + "/v1/audio/transcriptions", method="POST", data=wav,
            headers={"Content-Type": "audio/wav"})
        assert status == 200
        assert data == {"text": "你好世界"}
        assert model.calls[-1]["language"] == "zh"

        # 文件字段名 audio 也接受
        body = build_multipart({}, [("audio", "a.wav", wav)], boundary)
        status, data = http_json(
            url + "/v1/audio/transcriptions", method="POST", data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        assert status == 200
        assert data["text"] == "你好世界"


def test_worker_transcribe_error_returns_500(tmp_path, monkeypatch):
    with worker_server(tmp_path, monkeypatch,
                       transcribe_error="boom infer") as ctx:
        wav = build_wav(b"\x00\x01" * 100)
        status, data = http_json(
            ctx["url"] + "/v1/audio/transcriptions", method="POST", data=wav,
            headers={"Content-Type": "audio/wav"})
        assert status == 500
        assert "boom infer" in data["error"]


def test_worker_rejects_oversize_body(tmp_path, monkeypatch):
    with worker_server(tmp_path, monkeypatch) as ctx:
        port = ctx["server"].server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.putrequest("POST", "/v1/audio/transcriptions")
            conn.putheader("Content-Type", "audio/wav")
            conn.putheader("Content-Length", str(worker_mod.MAX_BODY_BYTES + 1))
            conn.endheaders()
            resp = conn.getresponse()
            body = resp.read()
            assert resp.status == 413
            assert "过大" in json.loads(body.decode("utf-8"))["error"]
        finally:
            conn.close()


def test_worker_decode_audio_converts_stereo_and_rate():
    frames = [(1000, -1000), (2000, 0), (-1000, 1000), (0, 0)]
    pcm = b"".join(struct.pack("<hh", left, right) for left, right in frames)
    wav = build_wav(pcm, sample_rate=32000, channels=2)
    samples = worker_mod.decode_audio(wav)
    assert len(samples) == 2
    assert samples.dtype.name == "float32"

    raw = worker_mod.decode_audio(b"\x01\x00" * 10)
    assert len(raw) == 10
    assert float(raw[0]) == pytest.approx(1.0 / 32768.0)

    with pytest.raises(ValueError):
        worker_mod.decode_audio(b"RIFF" + b"\x00" * 4 + b"WAVE" + b"\x00" * 8)


def test_resolve_device_auto_uses_cuda_only_when_runtime_loadable(monkeypatch):
    monkeypatch.setattr(worker_mod, "_cuda_usable", lambda: True)
    assert worker_mod._resolve_device("auto") == "cuda"
    monkeypatch.setattr(worker_mod, "_cuda_usable", lambda: False)
    assert worker_mod._resolve_device("auto") == "cpu"
    assert worker_mod._resolve_device("cpu") == "cpu"
    assert worker_mod._resolve_device("cuda") == "cuda"


def test_worker_auto_cuda_load_error_falls_back_to_cpu(tmp_path, monkeypatch):
    attempts = []

    class FakeWhisperModel:
        def __init__(self, model_path, device="auto", **kwargs):
            attempts.append(device)
            if device == "cuda":
                raise RuntimeError("CUDA driver init failed")
            self.device = device

        def transcribe(self, audio, language=None, vad_filter=False):
            return ([FakeSegment("你好")], None)

    module = types.ModuleType("faster_whisper")
    module.WhisperModel = FakeWhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    monkeypatch.setattr(
        worker_mod, "_resolve_device", lambda d: "cuda" if d == "auto" else d)
    model_dir = tmp_path / "model"
    model_dir.mkdir()
    (model_dir / "model.bin").write_bytes(b"model")
    logs = []
    engine = worker_mod.AsrEngine(model_dir=str(model_dir), device="auto",
                                  language="zh", log=logs.append)
    assert engine.load() is True
    code, payload = engine.health()
    assert code == 200
    assert payload["device"] == "cpu"
    assert attempts == ["cuda", "cpu"]
    assert any("回退 CPU" in line for line in logs)


def test_worker_auto_cuda_transcribe_error_falls_back_to_cpu(tmp_path, monkeypatch):
    created = []

    class FakeWhisperModel:
        def __init__(self, model_path, device="auto", **kwargs):
            self.device = device
            self.kwargs = kwargs
            created.append(self)

        def transcribe(self, audio, language=None, vad_filter=False, **kwargs):
            if self.device == "cuda":
                raise RuntimeError(
                    "Library cublas64_12.dll is not found or cannot be loaded")
            return ([FakeSegment("你好"), FakeSegment("世界")], None)

    module = types.ModuleType("faster_whisper")
    module.WhisperModel = FakeWhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    monkeypatch.setattr(
        worker_mod, "_resolve_device", lambda d: "cuda" if d == "auto" else d)
    model_dir = tmp_path / "model"
    model_dir.mkdir()
    (model_dir / "model.bin").write_bytes(b"model")
    logs = []
    engine = worker_mod.AsrEngine(model_dir=str(model_dir), device="auto",
                                  language="zh", log=logs.append)
    assert engine.load() is True
    wav = build_wav(b"\x00\x01" * 100)
    assert engine.transcribe(wav) == "你好世界"
    code, payload = engine.health()
    assert code == 200
    assert payload["device"] == "cpu"
    assert [model.device for model in created] == ["cuda", "cpu"]
    assert any("回退 CPU" in line for line in logs)
    # 后续请求直接用 CPU 模型，不再重复重建
    assert engine.transcribe(wav) == "你好世界"
    assert len(created) == 2


def test_worker_explicit_cuda_error_is_not_swallowed(tmp_path, monkeypatch):
    class FakeWhisperModel:
        def __init__(self, model_path, device="auto", **kwargs):
            pass

        def transcribe(self, audio, language=None, vad_filter=False):
            raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")

    module = types.ModuleType("faster_whisper")
    module.WhisperModel = FakeWhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    model_dir = tmp_path / "model"
    model_dir.mkdir()
    (model_dir / "model.bin").write_bytes(b"model")
    engine = worker_mod.AsrEngine(model_dir=str(model_dir), device="cuda",
                                  language="zh", log=lambda *_a, **_k: None)
    assert engine.load() is True
    with pytest.raises(RuntimeError):
        engine.transcribe(build_wav(b"\x00\x01" * 100))


def test_worker_collect_text_variants():
    assert worker_mod.collect_text(([FakeSegment(" 你"), FakeSegment("好")], None)) == "你好"
    assert worker_mod.collect_text(([{"text": "a"}, {"text": " b"}], None)) == "a b"
    assert worker_mod.collect_text("直接文本") == "直接文本"
    assert worker_mod.collect_text(([], None)) == ""


def test_low_information_transcript_is_dropped_before_on_final(local_asr_server):
    rec, url = local_asr_server
    rec.transcribe_body = {"text": "嗯。"}
    finals, errors, logs = [], [], []
    asr = LocalWhisperAsr(url, timeout=3.0, on_final=finals.append,
                          on_error=errors.append, log=logs.append)
    asr.start()
    asr.feed(b"\x10\x00" * 800)  # 50ms 低能量片段
    asr.stop()
    asr.join(5.0)
    assert finals == []
    assert errors == []
    assert len(rec.requests) == 1
    assert any("丢弃低信息量转写" in line for line in logs)


def test_punctuation_only_transcript_is_dropped_before_on_final(local_asr_server):
    rec, url = local_asr_server
    rec.transcribe_body = {"text": "。"}
    finals, errors, logs = [], [], []
    asr = LocalWhisperAsr(url, timeout=3.0, on_final=finals.append,
                          on_error=errors.append, log=logs.append)
    asr.start()
    asr.feed(b"\x10\x00" * 800)
    asr.stop()
    asr.join(5.0)
    assert finals == []
    assert errors == []
    assert any("丢弃低信息量转写" in line for line in logs)
