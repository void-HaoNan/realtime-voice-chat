# -*- coding: utf-8 -*-
"""本地 GPT-SoVITS（api_v2）provider —— 与语音对话共用配置与本地服务。

接口与 ``realtime_voice_chat/tts.py::GptSovitsLocalTts`` 同源：
```
POST {url}/tts
body: {"text":…, "text_lang":"zh", "ref_audio_path":…, "prompt_text":…,
       "prompt_lang":"zh", "media_type":"wav", "streaming_mode":false,
       "speed_factor":1.0}
```
非流式一次返回完整 WAV（``RIFF....WAVE``），因此不需要 ffmpeg 转码。
配置项复用「语音对话 → 语音合成」的共享键（``voice_chat_tts_url`` /
``voice_chat_tts_ref_audio`` / ``voice_chat_tts_ref_text`` /
``voice_chat_tts_language``），不再单独维护一份。

回环地址请求走 ``ProxyHandler({})``：系统代理/VPN 不拦截本机 GPT-SoVITS 服务。
"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
import wave
from pathlib import Path

from realtime_voice_chat.language_options import GPT_SOVITS_LANGUAGE_OPTIONS

from .base import TtsField, TtsProvider, TtsUnavailable, register

PROVIDER_ID = "gpt_sovits"
LABEL = "本地 GPT-SoVITS（需本地服务）"
DEFAULT_URL = "http://127.0.0.1:9880"
DEFAULT_LANGUAGE = "zh"
LANGUAGE_OPTIONS = tuple(GPT_SOVITS_LANGUAGE_OPTIONS)
LANGUAGES = tuple(code for code, _label in LANGUAGE_OPTIONS)
AVAILABILITY_CODE = "gpt_sovits_unavailable"
MISSING_MESSAGE = (
    "本地 GPT-SoVITS 不可用：请在「语音对话 → 语音合成」填写参考音频路径，"
    "并确认本地 GPT-SoVITS 服务已启动。"
)
TIMEOUT_S = 120


class GptSovitsTtsProvider(TtsProvider):
    id = PROVIDER_ID
    label = LABEL
    is_fallback = True
    availability_code = AVAILABILITY_CODE
    unavailable_message = MISSING_MESSAGE
    fields = (
        TtsField(
            "url", "voice_chat_tts_url", "服务地址",
            "GPT-SoVITS api_v2 地址",
            kind="text", default=DEFAULT_URL,
        ),
        TtsField(
            "ref_audio", "voice_chat_tts_ref_audio", "参考音频",
            "参考音频路径",
            kind="text", default="",
        ),
        TtsField(
            "prompt_text", "voice_chat_tts_ref_text", "参考文本",
            "参考音频对应文字",
            kind="text", default="",
        ),
        TtsField(
            "language", "voice_chat_tts_language", "合成语言",
            "支持中文、英语、日语",
            kind="select", default=DEFAULT_LANGUAGE,
            options=LANGUAGE_OPTIONS,
            allow_custom=False,
        ),
    )

    def clean(self, spec: TtsField, raw) -> object:
        if spec.name == "language":
            return _clean_language(raw)
        return super().clean(spec, raw)

    # ------------------------------------------------------------ 合同
    def plan(self, values: dict) -> dict:
        language = _clean_language(values.get("language"))
        return {
            "provider": self.id,
            "ext": "wav",
            "url": _clean_url(values.get("url")),
            "ref_audio_path": str(values.get("ref_audio") or "").strip(),
            "prompt_text": str(values.get("prompt_text") or "").strip(),
            "text_lang": language,
            "prompt_lang": language,
            "speed_factor": 1.0,
        }

    def flavor(self, values: dict) -> str:
        plan = self.plan(values)
        return (
            f"gpt_sovits|{plan['url']}|{plan['ref_audio_path']}|"
            f"{plan['prompt_text']}|{plan['text_lang']}"
        )

    def availability(self, values: dict) -> str:
        return "" if str(values.get("ref_audio") or "").strip() else AVAILABILITY_CODE

    def synth(self, text: str, plan: dict, out_path) -> None:
        ref_audio = str(plan.get("ref_audio_path") or "").strip()
        if not ref_audio:
            raise TtsUnavailable(
                AVAILABILITY_CODE,
                "本地 GPT-SoVITS 未配置参考音频：请在「语音对话 → 语音合成」填写参考音频路径。",
            )
        url = _clean_url(plan.get("url"))
        language = _clean_language(plan.get("text_lang"))
        payload = {
            "text": str(text or ""),
            "text_lang": language,
            "ref_audio_path": ref_audio,
            "prompt_text": str(plan.get("prompt_text") or "").strip(),
            "prompt_lang": _clean_language(plan.get("prompt_lang") or language),
            "media_type": "wav",
            "streaming_mode": False,
            "speed_factor": float(plan.get("speed_factor", 1.0) or 1.0),
        }
        request = urllib.request.Request(
            f"{url}/tts",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        # GPT-SoVITS 推理异常时非流式接口会返回 200 + 1 秒全零静音 WAV（服务端先 yield
        # np.zeros(16000) 再抛异常，非流式只 next() 一次便把静音当成功产物返回）。
        # 这类产物与 IncompleteRead 截断响应都重试一次；仍失败则抛 TtsUnavailable 且不写文件，
        # 避免把静音写进语音缓存后永久「播空气」。
        last_error = "GPT-SoVITS 合成失败：服务未能产出有效音频"
        for _attempt in range(2):
            try:
                with _open(request, TIMEOUT_S) as response:
                    audio = response.read()
            except TtsUnavailable:
                raise
            except Exception as exc:  # noqa: BLE001 —— 统一转成可读错误
                last_error = f"GPT-SoVITS 连接失败：{exc}"
                continue
            if len(audio) < 44 or audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
                last_error = "GPT-SoVITS 响应不是有效的 WAV 音频"
                continue
            pcm = _pcm_frames(audio)
            if not pcm:
                last_error = "GPT-SoVITS 响应不是有效的 WAV 音频"
                continue
            if not any(pcm):
                last_error = (
                    "GPT-SoVITS 合成失败：服务返回了全静音音频（本地推理异常），请稍后重试"
                )
                continue
            target = Path(out_path)
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(audio)
            except OSError as exc:
                raise TtsUnavailable(AVAILABILITY_CODE, f"GPT-SoVITS 产物写入失败：{exc}") from exc
            return
        raise TtsUnavailable(AVAILABILITY_CODE, last_error)


def _pcm_frames(audio: bytes) -> bytes | None:
    """从 WAV 字节里取出 PCM16 帧；无法解析为有效 PCM16 WAV 时返回 None。"""
    try:
        with wave.open(io.BytesIO(audio), "rb") as wf:
            if wf.getsampwidth() != 2:
                return None
            return wf.readframes(wf.getnframes())
    except (wave.Error, EOFError, OSError):
        return None


def _open(request, timeout: float = TIMEOUT_S):
    """发请求；回环地址绕过系统代理（与豆包 provider 同一写法，也便于测试打桩）。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(request, timeout=timeout)


def _clean_url(value) -> str:
    text = str(value or "").strip() or DEFAULT_URL
    return text.rstrip("/")


def _clean_language(value) -> str:
    text = str(value or "").strip().lower()
    return text if text in LANGUAGES else DEFAULT_LANGUAGE


PROVIDER = register(GptSovitsTtsProvider())
