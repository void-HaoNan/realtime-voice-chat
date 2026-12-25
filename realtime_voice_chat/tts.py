# -*- coding: utf-8 -*-
"""TTS provider：本地 GPT-SoVITS（HTTP 流式）+ 豆包云 3.0（JSONL 流式），产 PCM16 直供播放。

本地（优先，显卡充足时）：GPT-SoVITS api_v2 `streaming_mode=true` → chunked audio/wav，
首 44 字节标准 WAV 头（采样率从头解析，v2 权重实测 32000Hz），其后裸 PCM16（2026-12-17 探针实测）。
云（兜底/显卡不足）：豆包 TTS 3.0 HTTP 流式（JSONL 事件 ready/audio/final/error），
audio 事件逐片 base64 PCM（2026-12-17 实测，详见 ``DoubaoCloudTts``）。
资源按账号开通：未获授返回 45000030（2026-12-17 矩阵实测），availability 如实报。

顶层只 import stdlib；不可用抛 TtsUnavailable（消息附原因），不静默出空音频（同 pet/tts 红线）。
"""
from __future__ import annotations

import base64
import http.client
import ipaddress
import json
import struct
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass

from .language_options import canonical_tts_language


class TtsUnavailable(RuntimeError):
    """TTS 不可用（服务离线/未授权/合成失败），消息附原因。"""


@dataclass(frozen=True)
class StreamFormat:
    sample_rate: int
    channels: int = 1
    bits: int = 16


def parse_wav_header(header: bytes) -> StreamFormat:
    """解析 44 字节标准 WAV 头（PCM）。格式不对抛 ValueError。"""
    if len(header) < 44 or header[:4] != b"RIFF" or header[8:12] != b"WAVE":
        raise ValueError("不是 RIFF/WAVE 头")
    audio_format, channels, rate, _byterate, _align, bits = struct.unpack("<HHIIHH", header[20:36])
    if audio_format != 1:
        raise ValueError(f"非 PCM 格式: {audio_format}")
    return StreamFormat(sample_rate=rate, channels=channels, bits=bits)


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def is_loopback_url(url: str) -> bool:
    host = (urllib.parse.urlsplit(str(url or "")).hostname or "").strip().lower()
    if not host:
        return False
    if host in _LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def build_url_opener(url: str):
    """loopback 返回绕过系统代理的 opener；其余返回 None 走默认 urlopen。"""
    if is_loopback_url(url):
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return None


def _open_url(req: urllib.request.Request, timeout: float):
    opener = build_url_opener(req.full_url)
    if opener is None:
        return urllib.request.urlopen(req, timeout=timeout)
    return opener.open(req, timeout=timeout)


class TtsStream:
    """一次流式合成：format 先就绪，迭代产 PCM16 块；close 释放底层响应。"""

    def __init__(self, fmt: StreamFormat, chunks, *, closer=None):
        self.format = fmt
        self._chunks = chunks
        self._closer = closer
        self._closed = False
        self._chunks_closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def __iter__(self):
        return iter(self._chunks)

    def close(self) -> None:
        # 底层响应关闭只做一次（立即解除阻塞读）；生成器若正在别的线程执行，
        # 首次 close 会失败，保留重试机会（播放线程收尾/finally 再关一次）。
        if not self._closed:
            self._closed = True
            closer, self._closer = self._closer, None
            if callable(closer):
                try:
                    closer()
                except Exception:
                    pass
        if not self._chunks_closed:
            chunks = self._chunks
            close_chunks = getattr(chunks, "close", None)
            if callable(close_chunks):
                try:
                    close_chunks()
                    self._chunks_closed = True
                except Exception:
                    pass
            else:
                self._chunks_closed = True


class GptSovitsLocalTts:
    """本地 GPT-SoVITS api_v2 流式（外部服务，桌宠只是 HTTP 客户端）。"""

    name = "GPT-SoVITS（本地）"

    def __init__(self, *, url: str = "http://127.0.0.1:9880",
                 ref_audio: str = "", prompt_text: str = "",
                 text_lang: str = "zh", prompt_lang: str = "zh",
                 speed_factor: float = 1.0, timeout: float = 120.0,
                 split_method: str = "cut5", fragment_interval: float = 0.15,
                 streaming_mode: int = 2):
        self._url = url.rstrip("/")
        self._ref_audio = ref_audio
        self._prompt_text = prompt_text
        self._text_lang = text_lang
        self._prompt_lang = prompt_lang
        self._speed = speed_factor
        self._timeout = timeout
        # cut5=标点级切分：首块延迟实测 1208→669ms（2026-12-17 矩阵，长句）
        self._split_method = split_method
        self._fragment_interval = fragment_interval
        # api_v2 把 bool True 当成 mode 1（`True == 1` → 分段返回）：要等整句合成
        # 完才回第一包。int 2 = 块级流式（首包实测 0.12–0.41s，mode 1 在 GPU 忙时
        # 1.3–3.9s），质量中等；int 3 更快但质量更低。默认用 2。
        self._streaming_mode = streaming_mode

    def availability(self) -> str:
        if not self._ref_audio:
            return "no_ref_audio"
        return "ok"

    def warmup(self, texts=("你好。", "我觉得今天特别适合摸鱼，不过别学我，我本来就是条鱼嘛。")):
        """预热：预捕获 CUDA graph 桶，消除首调用冷_outlier（实测 2557ms→稳态 ~600ms）。

        失败静默——预热不影响主链路。 streaming_mode=1（分段返回）对 v2 权重最优，
        mode2/3 块级因果流式反而更慢（2026-12-17 矩阵实测）。
        """
        for text in texts:
            try:
                for _ in self.open_stream(text):
                    pass
            except Exception:
                pass

    def open_stream(self, text: str, plan: dict | None = None) -> TtsStream:
        plan = plan or {}
        payload = {
            "text": text,
            "text_lang": plan.get("text_lang", self._text_lang),
            "ref_audio_path": plan.get("ref_audio", self._ref_audio),
            "prompt_text": plan.get("prompt_text", self._prompt_text),
            "prompt_lang": plan.get("prompt_lang", self._prompt_lang),
            "media_type": "wav",
            "streaming_mode": plan.get("streaming_mode", self._streaming_mode),
            "speed_factor": plan.get("speed_factor", self._speed),
            "text_split_method": plan.get("split_method", self._split_method),
            "batch_size": 1,
            "parallel_infer": True,
            "split_bucket": True,
            "fragment_interval": plan.get("fragment_interval", self._fragment_interval),
        }
        req = urllib.request.Request(
            self._url + "/tts",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            resp = _open_url(req, self._timeout)
        except (urllib.error.URLError, OSError) as exc:
            raise TtsUnavailable(f"GPT-SoVITS 连接失败：{exc}") from exc
        try:
            header = resp.read(44)
        except Exception as exc:
            resp.close()
            raise TtsUnavailable(f"GPT-SoVITS 响应读取失败：{type(exc).__name__}") from exc
        if len(header) < 44:
            resp.close()
            raise TtsUnavailable(
                f"GPT-SoVITS 响应不完整（仅收到 {len(header)} 字节 WAV 头）")
        try:
            fmt = parse_wav_header(header)
        except ValueError as exc:
            resp.close()
            raise TtsUnavailable(f"GPT-SoVITS 响应非 WAV：{exc}") from exc

        def _chunks():
            # GPT-SoVITS 推理异常时，服务端会先发一段 1 秒全零 PCM（np.zeros(16000)）
            # 再抛异常断开 chunked 流。前导纯零块先扣留（最多 1 秒），若随后异常断流
            # 则整段丢弃并抛可读 TtsUnavailable，绝不把「失败静音」播给用户或触发上屏。
            pending_silence: list[bytes] = []
            pending_bytes = 0
            max_hold_bytes = max(1, fmt.sample_rate * fmt.channels * (fmt.bits // 8))
            emitted = False
            try:
                read = getattr(resp, "read1", None)
                if not callable(read):
                    read = resp.read
                while not stream.closed:
                    try:
                        # read1 返回当前可读块即走（read(65536) 会攒满 64KB 才返回）
                        buf = read(16384)
                    except (http.client.HTTPException, OSError, ValueError) as exc:
                        if stream.closed:
                            return
                        raise TtsUnavailable(
                            "GPT-SoVITS 语音流中断（本地服务推理异常或连接提前断开），"
                            "请重试或检查本地合成服务"
                        ) from exc
                    if not buf:
                        for held in pending_silence:
                            if stream.closed:
                                return
                            yield held
                        pending_silence.clear()
                        break
                    if not emitted and not any(buf):
                        pending_silence.append(buf)
                        pending_bytes += len(buf)
                        if pending_bytes <= max_hold_bytes:
                            continue
                        for held in pending_silence:
                            if stream.closed:
                                return
                            yield held
                        pending_silence.clear()
                        emitted = True
                        continue
                    for held in pending_silence:
                        if stream.closed:
                            return
                        yield held
                    pending_silence.clear()
                    emitted = True
                    if stream.closed:
                        return
                    yield buf
            finally:
                resp.close()

        stream = TtsStream(fmt, _chunks(), closer=resp.close)
        return stream


class DoubaoCloudTts:
    """豆包云 TTS 3.0 HTTP 流式（JSONL，PCM 直供）。

    3.0 是独立接口（2026-12-17 实测+官方文档）：主机 voice.cn-beijing.volces.com，
    voice_id 在 URL 路径，仅需 X-Api-Key（无 Resource-Id），扁平请求体，
    响应 JSONL 事件 ready/audio(base64)/final/error。首包实测 476–559ms。
    2.0 的 unidirectional SSE 对 3.0 音色返回 data=null，不通用。
    """

    name = "豆包语音 3.0（云）"
    HOST = "https://voice.cn-beijing.volces.com"

    def __init__(self, api_key: str, *,
                 voice_id: str = "multi_female_sajiaoxuemei_v3_uranus_bigtts",
                 language: str = "auto",
                 sample_rate: int = 24000, speed: float = 1.0, timeout: float = 60.0):
        self._api_key = str(api_key or "").strip()
        self._voice_id = voice_id
        self._language = str(language or "auto").strip() or "auto"
        self._rate = sample_rate
        self._speed = speed
        self._timeout = timeout

    def availability(self) -> str:
        return "ok" if self._api_key else "no_key"

    def open_stream(self, text: str, plan: dict | None = None) -> TtsStream:
        if not self._api_key:
            raise TtsUnavailable("no_key: 豆包 API Key 未配置")
        plan = plan or {}
        rate = int(plan.get("sample_rate", self._rate))
        voice_id = plan.get("voice_id", self._voice_id)
        body = {
            "text": text,
            "model_id": "doubao-seed-tts-3.0",
            "language_code": canonical_tts_language(
                plan.get("language_code", self._language)),
            "output_format": {"format": "pcm", "sample_rate": rate},
            "voice_settings": {"speed": plan.get("speed", self._speed),
                               "fidelity_boost": True},
        }
        req = urllib.request.Request(
            f"{self.HOST}/api/v3/text-to-speech/{voice_id}/streaming",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Api-Key": self._api_key,
                "X-Request-Id": str(uuid.uuid4()),
            },
        )
        try:
            resp = urllib.request.urlopen(req, timeout=self._timeout)
        except (urllib.error.URLError, OSError) as exc:
            raise TtsUnavailable(f"豆包 TTS 连接失败：{exc}") from exc

        def _chunks():
            try:
                for raw in resp:
                    if stream.closed:
                        return
                    line = raw.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    try:
                        evt = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    kind = evt.get("event")
                    if kind == "error":
                        raise TtsUnavailable(f"豆包 TTS 错误：{str(evt.get('error'))[:160]}")
                    if kind == "audio" and evt.get("audio"):
                        yield base64.b64decode(evt["audio"])
                    if kind == "final":
                        break
            except TtsUnavailable:
                raise
            except Exception as exc:  # noqa: BLE001 - 主动关流静默，其余包装为 TTS 错误
                if stream.closed:
                    return
                raise TtsUnavailable(
                    f"豆包 TTS 流中断（{type(exc).__name__}），请稍后重试") from exc
            finally:
                resp.close()

        stream = TtsStream(StreamFormat(sample_rate=rate), _chunks(), closer=resp.close)
        return stream
