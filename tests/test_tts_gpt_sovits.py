# -*- coding: utf-8 -*-
"""本地 GPT-SoVITS provider 契约与合成回归（不打网络）。"""

from __future__ import annotations

import http.client
import io
import json
import urllib.error
import wave
from pathlib import Path

import pytest

from pet import tts_secrets
from pet.tts import gpt_sovits


class _FakeResponse:
    def __init__(self, payload: bytes | None = None, *, read_error: Exception | None = None) -> None:
        self._payload = payload or b""
        self._read_error = read_error

    def read(self) -> bytes:
        if self._read_error is not None:
            raise self._read_error
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _make_wav_bytes(pcm: bytes, *, rate: int = 32000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def _wav_bytes() -> bytes:
    # 非静音真实 PCM 采样，供正常合成断言完整字节落盘
    pcm = (b"\x01\x20\xfe\xdf" * 800)
    return _make_wav_bytes(pcm, rate=32000)


def _silent_fallback_wav_bytes() -> bytes:
    # GPT-SoVITS TTS.run 异常分支固定产出 16000 采样全零 + 16000Hz 头
    return _make_wav_bytes(b"\x00" * 32000, rate=16000)


def test_provider_contract_basics():
    provider = gpt_sovits.PROVIDER
    assert provider.id == "gpt_sovits"
    assert provider.is_fallback is True
    assert "GPT-SoVITS" in provider.label
    assert provider.availability({"ref_audio": ""}) == gpt_sovits.AVAILABILITY_CODE
    assert provider.availability({"ref_audio": "C:/ref.wav"}) == ""

    values = {
        "url": "http://127.0.0.1:9880/",
        "ref_audio": "C:/ref.wav",
        "prompt_text": "参考文本",
        "language": "ja",
    }
    plan = provider.plan(values)
    assert plan["provider"] == "gpt_sovits"
    assert plan["ext"] == "wav"
    assert plan["url"] == "http://127.0.0.1:9880"
    assert plan["ref_audio_path"] == "C:/ref.wav"
    assert plan["prompt_text"] == "参考文本"
    assert plan["text_lang"] == "ja"
    assert plan["prompt_lang"] == "ja"
    assert plan["speed_factor"] == 1.0

    flavor = provider.flavor(values)
    assert flavor == "gpt_sovits|http://127.0.0.1:9880|C:/ref.wav|参考文本|ja"
    assert provider.flavor({**values, "language": "en"}) != flavor
    assert provider.flavor({**values, "ref_audio": "C:/other.wav"}) != flavor
    assert provider.flavor({**values, "url": "http://127.0.0.1:9999"}) != flavor


def test_fields_use_shared_voice_chat_keys():
    keys = {spec.key for spec in gpt_sovits.PROVIDER.fields}
    assert keys == {
        "voice_chat_tts_url",
        "voice_chat_tts_ref_audio",
        "voice_chat_tts_ref_text",
        "voice_chat_tts_language",
    }
    values = gpt_sovits.PROVIDER.values({
        "voice_chat_tts_url": "http://127.0.0.1:9880",
        "voice_chat_tts_ref_audio": "C:/ref.wav",
        "voice_chat_tts_ref_text": "文本",
        "voice_chat_tts_language": "en",
    })
    assert values == {
        "url": "http://127.0.0.1:9880",
        "ref_audio": "C:/ref.wav",
        "prompt_text": "文本",
        "language": "en",
    }
    # 非法语言回落 zh
    assert gpt_sovits.PROVIDER.clean(
        next(s for s in gpt_sovits.PROVIDER.fields if s.name == "language"), "xx"
    ) == "zh"


def test_language_options_are_chinese_english_japanese_only():
    spec = next(s for s in gpt_sovits.PROVIDER.fields if s.name == "language")
    assert [code for code, _ in spec.options] == ["zh", "en", "ja"]
    assert gpt_sovits.PROVIDER.plan(
        {"ref_audio": "C:/ref.wav", "language": "ja"}
    )["text_lang"] == "ja"
    assert gpt_sovits.PROVIDER.clean(spec, "yue") == "zh"
    assert gpt_sovits.PROVIDER.clean(spec, "ko") == "zh"


def test_synth_posts_expected_payload_and_writes_wav(tmp_path, monkeypatch):
    seen: list[dict] = []

    def fake_open(request, timeout=None):
        seen.append({
            "url": request.full_url,
            "headers": {k.lower(): v for k, v in request.header_items()},
            "body": json.loads(request.data.decode("utf-8")),
            "timeout": timeout,
        })
        return _FakeResponse(_wav_bytes())

    monkeypatch.setattr(gpt_sovits, "_open", fake_open)
    out = tmp_path / "chime.wav"
    plan = gpt_sovits.PROVIDER.plan({
        "url": "http://127.0.0.1:9880/",
        "ref_audio": "C:/ref.wav",
        "prompt_text": "参考文本",
        "language": "zh",
    })
    gpt_sovits.PROVIDER.synth("现在是上午九点整。", plan, out)

    assert out.read_bytes() == _wav_bytes()
    assert len(seen) == 1
    assert seen[0]["url"] == "http://127.0.0.1:9880/tts"
    assert seen[0]["headers"]["content-type"] == "application/json"
    assert seen[0]["timeout"] == gpt_sovits.TIMEOUT_S == 120
    body = seen[0]["body"]
    assert body["text"] == "现在是上午九点整。"
    assert body["text_lang"] == "zh"
    assert body["ref_audio_path"] == "C:/ref.wav"
    assert body["prompt_text"] == "参考文本"
    assert body["prompt_lang"] == "zh"
    assert body["media_type"] == "wav"
    assert body["streaming_mode"] is False
    assert body["speed_factor"] == 1.0


def test_synth_missing_ref_audio_raises_without_network(tmp_path, monkeypatch):
    called: list = []
    monkeypatch.setattr(gpt_sovits, "_open", lambda *a, **k: called.append(a))
    plan = gpt_sovits.PROVIDER.plan({})
    with pytest.raises(gpt_sovits.TtsUnavailable) as exc:
        gpt_sovits.PROVIDER.synth("文本", plan, tmp_path / "out.wav")
    assert exc.value.code == gpt_sovits.AVAILABILITY_CODE
    assert "参考音频" in str(exc.value)
    assert called == []


def test_synth_rejects_non_wav_response(tmp_path, monkeypatch):
    monkeypatch.setattr(gpt_sovits, "_open", lambda request, timeout=None: _FakeResponse(b"not-wav"))
    plan = gpt_sovits.PROVIDER.plan({"ref_audio": "C:/ref.wav"})
    with pytest.raises(gpt_sovits.TtsUnavailable) as exc:
        gpt_sovits.PROVIDER.synth("文本", plan, tmp_path / "out.wav")
    assert exc.value.code == gpt_sovits.AVAILABILITY_CODE
    assert "WAV" in str(exc.value)
    assert not (tmp_path / "out.wav").exists()


def test_synth_wraps_connection_error_in_chinese_message(tmp_path, monkeypatch):
    def boom(request, timeout=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(gpt_sovits, "_open", boom)
    plan = gpt_sovits.PROVIDER.plan({"ref_audio": "C:/ref.wav"})
    with pytest.raises(gpt_sovits.TtsUnavailable) as exc:
        gpt_sovits.PROVIDER.synth("文本", plan, tmp_path / "out.wav")
    assert exc.value.code == gpt_sovits.AVAILABILITY_CODE
    assert "GPT-SoVITS 连接失败" in str(exc.value)


def test_synth_silent_fallback_wav_triggers_one_retry_and_recovers(tmp_path, monkeypatch):
    """GPT-SoVITS 推理异常时返回 200 + 1 秒全零静音 WAV：必须重试一次且绝不落盘静音文件。"""
    payloads = [
        _FakeResponse(_silent_fallback_wav_bytes()),
        _FakeResponse(_wav_bytes()),
    ]
    calls: list = []

    def fake_open(request, timeout=None):
        calls.append(request)
        return payloads.pop(0)

    monkeypatch.setattr(gpt_sovits, "_open", fake_open)
    out = tmp_path / "chime.wav"
    plan = gpt_sovits.PROVIDER.plan({"ref_audio": "C:/ref.wav"})
    gpt_sovits.PROVIDER.synth("现在是上午九点整。", plan, out)

    assert len(calls) == 2
    assert out.read_bytes() == _wav_bytes()


def test_synth_persistent_silent_fallback_never_written_or_cached(tmp_path, monkeypatch):
    monkeypatch.setattr(
        gpt_sovits, "_open",
        lambda request, timeout=None: _FakeResponse(_silent_fallback_wav_bytes()),
    )
    out = tmp_path / "chime.wav"
    plan = gpt_sovits.PROVIDER.plan({"ref_audio": "C:/ref.wav"})
    with pytest.raises(gpt_sovits.TtsUnavailable) as exc:
        gpt_sovits.PROVIDER.synth("文本", plan, out)
    assert exc.value.code == gpt_sovits.AVAILABILITY_CODE
    assert "音频" in str(exc.value) or "合成失败" in str(exc.value)
    assert not out.exists()


def test_synth_incomplete_read_retried_once_then_raises_chinese(tmp_path, monkeypatch):
    calls: list = []

    def fake_open(request, timeout=None):
        calls.append(1)
        return _FakeResponse(read_error=http.client.IncompleteRead(b""))

    monkeypatch.setattr(gpt_sovits, "_open", fake_open)
    out = tmp_path / "chime.wav"
    plan = gpt_sovits.PROVIDER.plan({"ref_audio": "C:/ref.wav"})
    with pytest.raises(gpt_sovits.TtsUnavailable) as exc:
        gpt_sovits.PROVIDER.synth("文本", plan, out)
    assert exc.value.code == gpt_sovits.AVAILABILITY_CODE
    assert len(calls) == 2
    assert "GPT-SoVITS" in str(exc.value)
    assert not out.exists()


def test_provider_uses_loopback_proxy_bypass_opener():
    import urllib.request

    captured: dict = {}

    class _Opener:
        def open(self, request, timeout=None):
            captured["timeout"] = timeout
            return _FakeResponse(_wav_bytes())

    def fake_build_opener(*handlers):
        captured["handlers"] = handlers
        return _Opener()

    original = urllib.request.build_opener
    urllib.request.build_opener = fake_build_opener
    try:
        request = urllib.request.Request("http://127.0.0.1:9880/tts", data=b"{}")
        gpt_sovits._open(request)
    finally:
        urllib.request.build_opener = original

    assert any(isinstance(h, urllib.request.ProxyHandler) for h in captured["handlers"])
    assert captured["timeout"] == gpt_sovits.TIMEOUT_S


def test_doubao_provider_uses_shared_secret_ref():
    from pet.tts import doubao

    specs = tts_secrets  # 确保模块可导入
    assert specs.SERVICE_NAME == "dsh-pet-standalone"
    doubao_specs = [spec for spec in doubao.PROVIDER.fields if spec.kind == "secret"]
    assert [spec.secret_ref for spec in doubao_specs] == ["voice_chat/doubao_key"]
    assert doubao.PROVIDER.is_fallback is True
    assert "语音合成" in doubao.MISSING_MESSAGE
    assert "语音合成" in doubao_specs[0].hint
