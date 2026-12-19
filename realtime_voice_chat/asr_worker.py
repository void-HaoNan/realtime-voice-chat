# -*- coding: utf-8 -*-
"""本地语音转写（faster-whisper）HTTP 工作进程。

``python -m pet --local-asr-service``（冻结包是 ``<exe> --local-asr-service``）。
由 ``realtime_voice_chat.asr_service.LocalAsrServiceManager`` 拉起并托管，也可以
单独运行做排查。

顶层只 import 标准库；``faster_whisper`` / ``numpy`` 一律惰性到使用点。绝不
import PySide6 或 pet.app——这条路径的全部意义是给语音对话提供一个不依赖云端的
本地转写服务。

HTTP 协议（与 OpenAI transcription 近似，便于替换/调试）：

* ``GET /health``
    200 ``{"ok": true, "ready": true, "engine": "faster-whisper",
    "model": "<模型目录>", "device": "<cpu|cuda>"}``
    模型尚未加载完或加载失败时返回 503
    ``{"ok": false, "ready": false, "error": "<原因>", "loading": <bool>}``。
* ``POST /v1/audio/transcriptions``
    接受 ``multipart/form-data``（文件字段 ``file`` 或 ``audio``，可选表单字段
    ``language`` / ``model``）或裸 WAV 请求体。音频按 16k 单声道 16bit PCM 解码，
    立体声/其他采样率用 numpy 就地转换；返回 ``{"text": "..."}``。错误返回 500
    ``{"error": "<原因>"}``。请求体上限 30 MiB。
"""
from __future__ import annotations

import argparse
import email.message
import importlib
import json
import os
import re
import socket
import struct
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

__all__ = [
    "AsrEngine",
    "AsrRequestHandler",
    "DEFAULT_HOST",
    "DEFAULT_LANGUAGE",
    "DEFAULT_PORT",
    "ENGINE_NAME",
    "LocalAsrHttpServer",
    "MAX_BODY_BYTES",
    "REQUEST_TIMEOUT_S",
    "SAMPLE_RATE",
    "collect_text",
    "create_server",
    "decode_audio",
    "decode_wav_bytes",
    "main",
    "parse_multipart",
    "serve",
]

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8001
DEFAULT_LANGUAGE = "zh"
ENGINE_NAME = "faster-whisper"
SAMPLE_RATE = 16000
#: 单次请求体上限：30 MiB（约 16 分钟 16k/16bit 单声道 PCM，足够覆盖长语音）
MAX_BODY_BYTES = 30 * 1024 * 1024
#: 单个连接读写的超时上限（秒）；转写本身不占这个计时，读请求体足够
REQUEST_TIMEOUT_S = 60.0


def _default_log(message: str) -> None:
    try:
        print(message, file=sys.stderr, flush=True)
    except Exception:  # noqa: BLE001 - 冻结的 windowed 包里 stderr 可能是 None
        pass


def _describe(exc: BaseException) -> str:
    detail = str(exc).strip()
    return detail if detail else type(exc).__name__


_CUDA_DLL_HANDLES: list = []
_CUDA_DLL_DIRS_ADDED: set[str] = set()


def _cuda_dll_search_dirs() -> list[str]:
    """候选 cuBLAS / cuDNN 目录：显式目录、CUDA Toolkit、pip 的 nvidia 包与 torch。"""
    found: list[str] = []

    def add(raw) -> None:
        if not raw:
            return
        try:
            path = os.path.abspath(os.path.expanduser(str(raw)))
            if os.path.isdir(path) and path not in found:
                found.append(path)
        except (OSError, TypeError, ValueError):
            pass

    env_dir = os.environ.get("LOCAL_ASR_CUBLAS_DIR", "").strip()
    if env_dir:
        add(env_dir)
        add(os.path.join(env_dir, "bin"))
    for key, value in os.environ.items():
        if key.upper().startswith("CUDA_PATH") and value:
            add(os.path.join(value, "bin"))
            add(os.path.join(value, "bin", "x64"))
    try:
        import site

        roots = list(site.getsitepackages())
        user_site = site.getusersitepackages()
        if user_site:
            roots.append(user_site)
    except Exception:  # noqa: BLE001 - 环境不支持 site 时只看 PATH
        roots = []
    for root in roots:
        add(os.path.join(root, "nvidia", "cublas", "bin"))
        add(os.path.join(root, "nvidia", "cudnn", "bin"))
        add(os.path.join(root, "torch", "lib"))
    return found


def _prepare_cuda_dll_paths() -> None:
    """把找到的 CUDA 运行时目录挂进 DLL 搜索路径（Windows），供 ctranslate2 加载。"""
    if os.name != "nt":
        return
    dirs = _cuda_dll_search_dirs()
    if not dirs:
        return
    path_env = os.environ.get("PATH", "")
    parts = [item for item in path_env.split(os.pathsep) if item]
    changed = False
    for directory in dirs:
        try:
            if directory not in _CUDA_DLL_DIRS_ADDED:
                _CUDA_DLL_DIRS_ADDED.add(directory)
                handle = os.add_dll_directory(directory)
                _CUDA_DLL_HANDLES.append(handle)
        except (AttributeError, OSError):
            pass
        if directory not in parts:
            parts.insert(0, directory)
            changed = True
    if changed:
        os.environ["PATH"] = os.pathsep.join(parts)


def _cuda_runtime_loadable() -> bool:
    """CUDA 推理还需要系统能加载 cuBLAS 12；缺 DLL 时不该把设备判成 CUDA。"""
    if os.name != "nt":
        return True
    _prepare_cuda_dll_paths()
    try:
        import ctypes

        ctypes.WinDLL("cublas64_12.dll")
    except Exception:  # noqa: BLE001 - 缺 DLL / 依赖缺失一律视为 CUDA 不可用
        return False
    return True


def _cuda_usable() -> bool:
    try:
        ctranslate2 = importlib.import_module("ctranslate2")
        if int(ctranslate2.get_cuda_device_count()) <= 0:
            return False
    except Exception:  # noqa: BLE001 - 没装 ctranslate2 / 驱动异常一律按 CPU
        return False
    return _cuda_runtime_loadable()


def _resolve_device(device: str) -> str:
    """解析设备：auto 在 CUDA 设备与 cuBLAS 都可用时选 CUDA，否则落 CPU。"""
    value = str(device or "auto").strip().lower() or "auto"
    if value != "auto":
        return value
    return "cuda" if _cuda_usable() else "cpu"


def _resolve_model_path(model_dir: str) -> str:
    from .asr_service import find_local_asr_model

    found = find_local_asr_model(model_dir)
    if not found:
        raise RuntimeError("缺少本地语音转写模型，请下载模型或在设置中指定模型目录")
    return found


def _decode_wav_with_numpy(data: bytes, np):
    pos = 12
    fmt = None
    pcm = b""
    while pos + 8 <= len(data):
        chunk_id = data[pos:pos + 4]
        size = struct.unpack("<I", data[pos + 4:pos + 8])[0]
        start = pos + 8
        end = min(len(data), start + size)
        chunk = data[start:end]
        if chunk_id == b"fmt " and len(chunk) >= 16:
            audio_format, channels, rate, _byte_rate, _align, bits = struct.unpack(
                "<HHIIHH", chunk[:16])
            fmt = (int(audio_format), int(channels), int(rate), int(bits))
        elif chunk_id == b"data":
            pcm = chunk
            if fmt is not None:
                break
        pos = start + size + (size & 1)
    if fmt is None:
        raise ValueError("WAV 缺少 fmt 块")
    audio_format, channels, rate, bits = fmt
    if audio_format == 3 and bits == 32:
        usable = len(pcm) // 4 * 4
        samples = np.frombuffer(pcm[:usable], dtype="<f4").astype(np.float32)
    elif audio_format == 1 and bits == 16:
        usable = len(pcm) // 2 * 2
        samples = np.frombuffer(pcm[:usable], dtype="<i2").astype(np.float32) / 32768.0
    elif audio_format == 1 and bits == 8:
        samples = (np.frombuffer(pcm, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif audio_format == 1 and bits == 32:
        usable = len(pcm) // 4 * 4
        samples = np.frombuffer(pcm[:usable], dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"不支持的 WAV 格式（format={audio_format}, bits={bits}）")
    channels = channels or 1
    rate = rate or SAMPLE_RATE
    if channels > 1:
        usable = len(samples) // channels * channels
        samples = samples[:usable].reshape(-1, channels).mean(axis=1)
    if rate != SAMPLE_RATE and len(samples) > 1:
        new_len = max(1, int(round(len(samples) * SAMPLE_RATE / float(rate))))
        old_x = np.linspace(0.0, 1.0, num=len(samples), endpoint=False)
        new_x = np.linspace(0.0, 1.0, num=new_len, endpoint=False)
        samples = np.interp(new_x, old_x, samples).astype(np.float32)
    return np.ascontiguousarray(samples, dtype=np.float32)


def decode_audio(data: bytes):
    """WAV / 裸 PCM16 → 16k 单声道 float32 numpy 数组（faster-whisper 直接吃）。"""
    import numpy as np

    if not data:
        return np.zeros(0, dtype=np.float32)
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return _decode_wav_with_numpy(data, np)
    pcm = data[: len(data) - (len(data) % 2)]
    if not pcm:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0


def decode_wav_bytes(data: bytes):
    """别名：解码上传的音频字节（保持 WAV 语义，便于测试/调用方阅读）。"""
    return decode_audio(data)


def _boundary_from_content_type(content_type: str) -> str:
    msg = email.message.Message()
    msg["content-type"] = content_type
    boundary = msg.get_param("boundary")
    if isinstance(boundary, tuple):
        boundary = boundary[2]
    if boundary:
        return str(boundary).strip().strip('"')
    match = re.search(r'boundary="?([^";]+)"?', content_type or "", re.I)
    return match.group(1) if match else ""


def parse_multipart(content_type: str, body: bytes) -> tuple[dict[str, str], dict[str, bytes]]:
    """解析 multipart/form-data，返回 ``(文本字段, 文件字段)``。"""
    boundary = _boundary_from_content_type(content_type)
    if not boundary:
        raise ValueError("multipart 请求缺少 boundary")
    delimiter = b"--" + boundary.encode("latin-1", "ignore")
    fields: dict[str, str] = {}
    files: dict[str, bytes] = {}
    for segment in body.split(delimiter)[1:]:
        if segment.startswith(b"--"):
            break
        if segment.startswith(b"\r\n"):
            segment = segment[2:]
        elif segment.startswith(b"\n"):
            segment = segment[1:]
        if not segment:
            continue
        header_blob, sep, data = segment.partition(b"\r\n\r\n")
        if not sep:
            header_blob, sep, data = segment.partition(b"\n\n")
            if not sep:
                continue
        if data.endswith(b"\r\n"):
            data = data[:-2]
        elif data.endswith(b"\n"):
            data = data[:-1]
        header_text = header_blob.decode("utf-8", "replace")
        disposition = ""
        for line in header_text.splitlines():
            if line.lower().startswith("content-disposition:"):
                disposition = line.split(":", 1)[1].strip()
                break
        if not disposition:
            continue
        msg = email.message.Message()
        msg["content-disposition"] = disposition
        name = msg.get_param("name", header="content-disposition")
        if isinstance(name, tuple):
            name = name[2]
        filename = msg.get_param("filename", header="content-disposition")
        if isinstance(filename, tuple):
            filename = filename[2]
        if not name:
            continue
        name = str(name)
        if filename is not None:
            files[name] = data
        else:
            fields[name] = data.decode("utf-8", "replace").strip()
    return fields, files


#: 默认推理参数：贪心单 beam、不跨段续写、不出时间戳（延迟优先；VAD 仍开）
_FAST_TRANSCRIBE_KWARGS = {
    "beam_size": 1,
    "condition_on_previous_text": False,
    "without_timestamps": True,
}


def _transcribe_with_fast_kwargs(model, samples, lang):
    """优先带延迟优化参数调用；旧版 faster-whisper/测试替身不认这些参数时退回基础调用。"""
    kwargs = {"language": lang, "vad_filter": True, **_FAST_TRANSCRIBE_KWARGS}
    try:
        return model.transcribe(samples, **kwargs)
    except TypeError:
        return model.transcribe(samples, language=lang, vad_filter=True)


def collect_text(result) -> str:
    """兼容 faster-whisper 的 ``(segments, info)`` 与测试替身的多种返回形态。"""
    if isinstance(result, tuple) and result:
        segments = result[0]
    else:
        segments = getattr(result, "segments", result)
    if isinstance(segments, str):
        return segments.strip()
    try:
        iterator = iter(segments)
    except TypeError:
        return str(getattr(segments, "text", segments) or "").strip()
    parts: list[str] = []
    for segment in iterator:
        if isinstance(segment, dict):
            text = segment.get("text", "")
        else:
            text = getattr(segment, "text", segment)
        if text:
            parts.append(str(text))
    return "".join(parts).strip()


class AsrEngine:
    """faster-whisper 模型持有者：后台加载、/health 状态、单次转写。"""

    def __init__(self, *, model_dir: str = "", device: str = "auto",
                 language: str = DEFAULT_LANGUAGE, log=None):
        self._model_dir = str(model_dir or "").strip()
        self._device = str(device or "auto").strip().lower() or "auto"
        self._language = str(language or DEFAULT_LANGUAGE).strip() or DEFAULT_LANGUAGE
        self._log = log if callable(log) else _default_log
        self._lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._model = None
        self._ready = False
        self._error = ""
        self._model_path = ""
        self._resolved_device = ""
        self._load_started = False

    @property
    def default_language(self) -> str:
        return self._language

    @property
    def model_path(self) -> str:
        with self._lock:
            return self._model_path

    def start_loading(self) -> threading.Thread:
        with self._lock:
            if self._load_started:
                return threading.current_thread()
            self._load_started = True
        thread = threading.Thread(target=self.load, name="local-asr-load", daemon=True)
        thread.start()
        return thread

    def _build_model(self, model_path: str, device: str):
        import faster_whisper

        if device == "cpu":
            return faster_whisper.WhisperModel(
                model_path, device="cpu", compute_type="int8")
        try:
            return faster_whisper.WhisperModel(
                model_path, device=device, compute_type="int8_float16")
        except (TypeError, ValueError):
            # 旧版 faster-whisper 或该设备不支持 int8_float16 时退回默认 compute_type
            return faster_whisper.WhisperModel(model_path, device=device)
        except RuntimeError as exc:
            if "compute" not in str(exc).lower():
                raise
            return faster_whisper.WhisperModel(model_path, device=device)

    def _fallback_to_cpu(self, reason: str, model_path: str):
        """auto 模式下 CUDA 不可用/出错时重建 CPU 模型（int8）。"""
        self._log(f"[local-asr] CUDA 不可用（{reason}），自动回退 CPU")
        model = self._build_model(model_path, "cpu")
        with self._lock:
            self._model = model
            self._resolved_device = "cpu"
        return model

    def load(self) -> bool:
        try:
            model_path = _resolve_model_path(self._model_dir)
            with self._lock:
                self._model_path = model_path
            device = _resolve_device(self._device)
            self._log(f"[local-asr] 加载模型：{model_path}（device={device}）")
            try:
                model = self._build_model(model_path, device)
            except Exception as exc:  # noqa: BLE001 - 仅 auto+cuda 时回退 CPU
                if device != "cuda" or self._device != "auto":
                    raise
                device = "cpu"
                model = self._build_model(model_path, "cpu")
                self._log(f"[local-asr] CUDA 加载失败（{_describe(exc)}），自动回退 CPU")
        except Exception as exc:  # noqa: BLE001 - 加载失败要落成 /health 可读原因
            message = f"本地语音转写模型加载失败：{_describe(exc)}"
            with self._lock:
                self._error = message
                self._ready = False
                self._model = None
            self._log(f"[local-asr] {message}")
            return False
        with self._lock:
            self._model = model
            self._model_path = model_path
            self._resolved_device = device
            self._error = ""
            self._ready = True
        self._log(f"[local-asr] 模型就绪：{model_path}（device={device}）")
        return True

    def health(self) -> tuple[int, dict]:
        with self._lock:
            if self._ready:
                return 200, {
                    "ok": True,
                    "ready": True,
                    "engine": ENGINE_NAME,
                    "model": self._model_path,
                    "device": self._resolved_device,
                }
            error = self._error
            loading = not bool(error)
            payload = {
                "ok": False,
                "ready": False,
                "engine": ENGINE_NAME,
                "error": error or "模型加载中",
                "loading": loading,
            }
            if self._model_path:
                payload["model"] = self._model_path
            if self._resolved_device:
                payload["device"] = self._resolved_device
            return 503, payload

    def transcribe(self, audio: bytes, language: str = "") -> str:
        samples = decode_audio(audio)
        if getattr(samples, "size", 0) == 0:
            return ""
        with self._lock:
            if not self._ready or self._model is None:
                raise RuntimeError(self._error or "本地语音转写模型尚未就绪")
            model = self._model
        lang = str(language or self._language or DEFAULT_LANGUAGE).strip()
        if lang.lower() in ("", "auto"):
            lang = None
        with self._infer_lock:
            try:
                result = _transcribe_with_fast_kwargs(model, samples, lang)
                return collect_text(result)
            except Exception as exc:  # noqa: BLE001 - auto+cuda 的 CUDA 运行时错误回退 CPU
                if self._resolved_device != "cuda" or self._device != "auto":
                    raise
                cpu_model = self._fallback_to_cpu(_describe(exc), self._model_path)
            result = _transcribe_with_fast_kwargs(cpu_model, samples, lang)
            return collect_text(result)


class LocalAsrHttpServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, engine: AsrEngine, log=None):
        self.engine = engine
        self.log = log if callable(log) else _default_log
        super().__init__(address, AsrRequestHandler)


class AsrRequestHandler(BaseHTTPRequestHandler):
    timeout = REQUEST_TIMEOUT_S
    server_version = "dsh-pet-local-asr/1.0"

    def log_message(self, fmt, *args):
        log = getattr(self.server, "log", None)
        if callable(log):
            try:
                log("[local-asr] " + (fmt % args))
            except Exception:  # noqa: BLE001 - 日志失败不能影响请求
                pass

    def _send_json(self, code: int, payload: dict) -> None:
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
        path = urllib.parse.urlsplit(self.path).path
        if path != "/health":
            self._send_json(404, {"ok": False, "error": "not found"})
            return
        code, payload = self.server.engine.health()
        self._send_json(code, payload)

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if path != "/v1/audio/transcriptions":
            self._send_json(404, {"error": "not found"})
            return
        try:
            length_header = self.headers.get("Content-Length")
            if length_header is None:
                self._send_json(411, {"error": "缺少 Content-Length"})
                return
            try:
                length = int(length_header)
            except (TypeError, ValueError):
                self._send_json(400, {"error": "Content-Length 无效"})
                return
            if length < 0:
                self._send_json(400, {"error": "Content-Length 无效"})
                return
            if length > MAX_BODY_BYTES:
                self._send_json(413, {
                    "error": f"音频数据过大（{length} 字节，上限 {MAX_BODY_BYTES} 字节）",
                })
                return
            body = self.rfile.read(length) if length else b""
            if len(body) != length:
                self._send_json(400, {"error": "请求体不完整"})
                return
            if not body:
                self._send_json(400, {"error": "请求体为空"})
                return
            content_type = self.headers.get("Content-Type", "") or ""
            fields: dict[str, str] = {}
            audio = b""
            if "multipart/form-data" in content_type.lower():
                fields, files = parse_multipart(content_type, body)
                audio = files.get("file") or files.get("audio") or next(iter(files.values()), b"")
            elif content_type.lower().startswith("application/json"):
                self._send_json(400, {"error": "不支持 JSON 请求体，请上传 WAV"})
                return
            else:
                audio = body
            if not audio:
                self._send_json(400, {"error": "缺少音频数据（需要 file 字段或 WAV 请求体）"})
                return
            engine = self.server.engine
            health_code, health_payload = engine.health()
            if health_code != 200:
                self._send_json(503, {
                    "error": health_payload.get("error") or "模型尚未就绪",
                })
                return
            language = fields.get("language") or engine.default_language
            try:
                text = engine.transcribe(audio, language=language)
            except Exception as exc:  # noqa: BLE001 - 转写失败按协议回 500 JSON
                self._send_json(500, {"error": f"{type(exc).__name__}: {_describe(exc)}"})
                return
            self._send_json(200, {"text": text})
        except Exception as exc:  # noqa: BLE001 - 请求处理兜底，保证总有 JSON 响应
            try:
                self._send_json(500, {"error": f"内部错误：{type(exc).__name__}: {_describe(exc)}"})
            except Exception:  # noqa: BLE001
                pass


def create_server(host: str, port: int, engine: AsrEngine, log=None) -> LocalAsrHttpServer:
    """建好 HTTP 服务器（不启动 serve_forever），测试可用 port=0 拿临时端口。"""
    host = str(host or DEFAULT_HOST)
    if ":" in host:
        class _V6Server(LocalAsrHttpServer):
            address_family = socket.AF_INET6

        return _V6Server((host, int(port)), engine, log)
    return LocalAsrHttpServer((host, int(port)), engine, log)


def serve(host: str, port: int, *, model_dir: str = "", device: str = "auto",
          language: str = DEFAULT_LANGUAGE, log=None) -> int:
    log_fn = log if callable(log) else _default_log
    engine = AsrEngine(model_dir=model_dir, device=device, language=language, log=log_fn)
    try:
        server = create_server(host, port, engine, log_fn)
    except OSError as exc:
        log_fn(f"[local-asr] 无法监听 {host}:{port}：{_describe(exc)}")
        return 1
    engine.start_loading()
    log_fn(f"[local-asr] 服务监听 http://{host}:{port}（模型加载中）")
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            server.server_close()
        except Exception:  # noqa: BLE001
            pass
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="pet --local-asr-service")
    parser.add_argument("--local-asr-service", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--engine", default="whisper", help=argparse.SUPPRESS)
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--model-dir", default="")
    parser.add_argument("--device", default="auto")
    parser.add_argument("--language", default=DEFAULT_LANGUAGE)
    args = parser.parse_args(argv)
    return serve(args.host, args.port, model_dir=args.model_dir, device=args.device,
                 language=args.language)


if __name__ == "__main__":  # pragma: no cover - 由宿主/测试以子进程方式驱动
    raise SystemExit(main())
