# -*- coding: utf-8 -*-
"""TTS provider：WAV 头解析 + 本地/云流式（mock 网络边界，无真实服务）。"""
import base64
import json
import struct

import pytest

from realtime_voice_chat import tts as tts_mod
from realtime_voice_chat.tts import (
    DoubaoCloudTts,
    GptSovitsLocalTts,
    StreamFormat,
    TtsUnavailable,
    parse_wav_header,
)


def wav_header(rate=32000, channels=1, bits=16):
    fmt = struct.pack("<HHIIHH", 1, channels, rate, rate * channels * bits // 8,
                      channels * bits // 8, bits)
    return b"RIFF" + struct.pack("<I", 36) + b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", 0)


class FakeResp:
    def __init__(self, header=b"", chunks=(), lines=()):
        self._header = header
        self._chunks = list(chunks)
        self._lines = list(lines)
        self.closed = False

    def read(self, n=-1):
        if self._header:
            out, self._header = self._header[:n], self._header[n:]
            return out
        if self._chunks:
            return self._chunks.pop(0)
        return b""

    def __iter__(self):
        return iter(self._lines)

    def close(self):
        self.closed = True


def test_parse_wav_header_ok():
    assert parse_wav_header(wav_header()) == StreamFormat(32000, 1, 16)
    assert parse_wav_header(wav_header(rate=24000)).sample_rate == 24000


def test_parse_wav_header_rejects():
    with pytest.raises(ValueError):
        parse_wav_header(b"NOTWAV" + b"\x00" * 40)
    with pytest.raises(ValueError):
        parse_wav_header(wav_header()[:20])


def test_local_stream_parses_header_and_yields_pcm(monkeypatch):
    header = wav_header()
    resp = FakeResp(header=header, chunks=[b"\x01\x02" * 100, b"\x03\x04" * 50])
    monkeypatch.setattr(tts_mod.urllib.request, "urlopen", lambda *a, **k: resp)
    prov = GptSovitsLocalTts(ref_audio="x.wav", prompt_text="你好")
    stream = prov.open_stream("测试句子")
    assert stream.format == StreamFormat(32000, 1, 16)
    assert b"".join(stream) == b"\x01\x02" * 100 + b"\x03\x04" * 50
    assert resp.closed


def test_local_connect_fail_raises(monkeypatch):
    def boom(*a, **k):
        raise OSError("connection refused")
    monkeypatch.setattr(tts_mod.urllib.request, "urlopen", boom)
    with pytest.raises(TtsUnavailable):
        GptSovitsLocalTts(ref_audio="x.wav").open_stream("测试")


def test_local_non_wav_raises(monkeypatch):
    resp = FakeResp(header=b"<html>error</html>" + b"\x00" * 40)
    monkeypatch.setattr(tts_mod.urllib.request, "urlopen", lambda *a, **k: resp)
    with pytest.raises(TtsUnavailable):
        GptSovitsLocalTts(ref_audio="x.wav").open_stream("测试")
    assert resp.closed


def test_local_availability():
    assert GptSovitsLocalTts().availability() == "no_ref_audio"
    assert GptSovitsLocalTts(ref_audio="x.wav").availability() == "ok"


def test_local_warmup_drains_and_swallows_errors(monkeypatch):
    header = wav_header()
    calls = []

    def fake_open(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("cold fail")
        return FakeResp(header=header, chunks=[b"\x00\x01" * 100])

    monkeypatch.setattr(tts_mod.urllib.request, "urlopen", fake_open)
    GptSovitsLocalTts(ref_audio="x.wav").warmup(texts=("a", "b"))
    assert len(calls) == 2  # 首次失败静默，第二次正常排空


def test_cloud_no_key():
    prov = DoubaoCloudTts("")
    assert prov.availability() == "no_key"
    with pytest.raises(TtsUnavailable):
        prov.open_stream("测试")


def test_cloud_jsonl_yields_pcm(monkeypatch):
    pcm = b"\x10\x20" * 800
    lines = [
        json.dumps({"event": "ready", "session_id": "s"}).encode(),
        json.dumps({"event": "audio", "audio": base64.b64encode(pcm[:800]).decode()}).encode(),
        json.dumps({"event": "audio", "audio": base64.b64encode(pcm[800:]).decode()}).encode(),
        json.dumps({"event": "final", "is_final": True}).encode(),
    ]
    resp = FakeResp(lines=lines)
    monkeypatch.setattr(tts_mod.urllib.request, "urlopen", lambda *a, **k: resp)
    stream = DoubaoCloudTts("k").open_stream("测试")
    assert stream.format.sample_rate == 24000
    assert b"".join(stream) == pcm
    assert resp.closed


def test_cloud_error_event_raises(monkeypatch):
    lines = [json.dumps({"event": "error", "error": {"code": "45000030", "message": "not granted"}}).encode()]
    resp = FakeResp(lines=lines)
    monkeypatch.setattr(tts_mod.urllib.request, "urlopen", lambda *a, **k: resp)
    with pytest.raises(TtsUnavailable, match="45000030"):
        list(DoubaoCloudTts("k").open_stream("测试"))


def test_local_stream_close_before_iter_closes_response(monkeypatch):
    resp = FakeResp(header=wav_header(), chunks=[b"\x01\x02" * 100])
    monkeypatch.setattr(tts_mod.urllib.request, "urlopen", lambda *a, **k: resp)
    stream = GptSovitsLocalTts(ref_audio="x.wav").open_stream("测试")
    stream.close()
    assert resp.closed
    stream.close()  # 幂等


def test_local_stream_close_mid_iteration_closes_response(monkeypatch):
    resp = FakeResp(header=wav_header(), chunks=[b"\x01\x02" * 100, b"\x03\x04" * 100])
    monkeypatch.setattr(tts_mod.urllib.request, "urlopen", lambda *a, **k: resp)
    stream = GptSovitsLocalTts(ref_audio="x.wav").open_stream("测试")
    it = iter(stream)
    assert next(it) == b"\x01\x02" * 100
    stream.close()
    assert resp.closed


def test_cloud_stream_close_before_iter_closes_response(monkeypatch):
    lines = [json.dumps({"event": "audio", "audio": base64.b64encode(b"\x10\x20" * 10).decode()}).encode()]
    resp = FakeResp(lines=lines)
    monkeypatch.setattr(tts_mod.urllib.request, "urlopen", lambda *a, **k: resp)
    stream = DoubaoCloudTts("k").open_stream("测试")
    stream.close()
    assert resp.closed

# 纯逻辑核心层（无 Qt）：快门禁 pytest -m core（2026-12-18 分层）
pytestmark = pytest.mark.core
