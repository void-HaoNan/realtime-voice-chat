# -*- coding: utf-8 -*-
"""本地语音转写（Qwen3-ASR）HTTP 工作进程——第二个本地识别引擎。

与 ``realtime_voice_chat.asr_worker``（faster-whisper）对外暴露完全相同的 HTTP 协议，
因此客户端 ``LocalWhisperAsr`` 与服务管理器 ``LocalAsrServiceManager`` 共用同一套
探活/转写/状态语义：

* ``GET /health``
    200 ``{"ok": true, "ready": true, "engine": "qwen3-asr", "model": "...",
    "device": "cpu|cuda"}``；模型加载中或失败时 503
    ``{"ok": false, "ready": false, "error": "...", "loading": <bool>}``。
* ``POST /v1/audio/transcriptions``
    接受 multipart/form-data（``file``/``audio`` 字段）或裸 WAV 请求体，返回
    ``{"text": "..."}``。

顶层只 import 标准库与同包仅标准库的 ``asr_worker`` 工具；``torch`` /
``qwen_asr`` 一律惰性到使用点，绝不 import PySide6 或 pet.app。

可选环境变量 ``LOCAL_QWEN3_ASR_TORCH_COMPILE=1``：模型加载后尝试
``torch.compile`` 加速推理，失败时自动退回 eager 模式（默认关闭）。
"""
from __future__ import annotations

import argparse
import os
import threading

from .asr_worker import (
    _default_log,
    _describe,
    create_server,
    decode_audio,
)

__all__ = [
    "DEFAULT_HOST",
    "DEFAULT_LANGUAGE",
    "DEFAULT_PORT",
    "ENGINE_NAME",
    "Qwen3AsrEngine",
    "collect_qwen3_text",
    "main",
    "qwen_language_name",
    "resolve_device",
    "serve",
]

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8002
DEFAULT_LANGUAGE = "zh"
ENGINE_NAME = "qwen3-asr"
SAMPLE_RATE = 16000
MAX_NEW_TOKENS = 256
#: 与 Amadeus 一致的按时长收敛上限：10 token/秒、最低 32、最高 256。
#: 短片段不再给固定 256 token 的幻觉/复读空间。
TOKENS_PER_SECOND = 10
MIN_NEW_TOKENS = 32
TORCH_COMPILE_ENV = "LOCAL_QWEN3_ASR_TORCH_COMPILE"


def calc_max_tokens(duration_s: float) -> int:
    """按音频时长计算本次 Qwen 解码上限（秒 → 10 token/秒，[32, 256]）。"""
    try:
        duration = max(0.0, float(duration_s or 0.0))
    except (TypeError, ValueError, OverflowError):
        duration = 0.0
    return max(MIN_NEW_TOKENS, min(int(duration * TOKENS_PER_SECOND), MAX_NEW_TOKENS))


def _torch_compile_enabled() -> bool:
    raw = os.environ.get(TORCH_COMPILE_ENV, "").strip().lower()
    return raw in ("1", "true", "yes", "on")

#: ISO 代码 → Qwen3-ASR 接受的规范语言名（全名）。未知值原样传递（用户可填全名）。
_LANGUAGE_ALIASES = {
    "zh": "Chinese",
    "zh-cn": "Chinese",
    "zh-tw": "Chinese",
    "cmn": "Chinese",
    "chinese": "Chinese",
    "yue": "Cantonese",
    "cantonese": "Cantonese",
    "en": "English",
    "en-us": "English",
    "en-gb": "English",
    "english": "English",
    "ja": "Japanese",
    "jp": "Japanese",
    "japanese": "Japanese",
    "ko": "Korean",
    "korean": "Korean",
}


def qwen_language_name(language: str) -> str | None:
    """映射为 Qwen3-ASR 的 language 参数；空/auto 返回 None（自动检测）。"""
    raw = str(language or "").strip()
    if not raw:
        return None
    key = raw.lower()
    if key in ("auto", "none", "null"):
        return None
    return _LANGUAGE_ALIASES.get(key, raw)


def resolve_device(device: str) -> str:
    """解析设备：auto 在 torch 看到可用 CUDA 时选 cuda，否则 cpu。"""
    value = str(device or "auto").strip().lower() or "auto"
    if value != "auto":
        if value in ("gpu", "cuda:0"):
            return "cuda"
        return value
    try:
        import torch

        if bool(torch.cuda.is_available()) and int(torch.cuda.device_count()) > 0:
            return "cuda"
    except Exception:  # noqa: BLE001 - 没装 torch / 驱动异常一律按 CPU
        pass
    return "cpu"


def collect_qwen3_text(results) -> str:
    """从 Qwen3-ASR 的转写结果（ASRTranscription 列表 / 文本 / 字典）提取纯文本。"""
    if results is None:
        return ""
    if isinstance(results, str):
        return results.strip()
    items = results if isinstance(results, (list, tuple)) else [results]
    parts: list[str] = []
    for item in items:
        if isinstance(item, str):
            text = item
        elif isinstance(item, dict):
            text = item.get("text", "")
        else:
            text = getattr(item, "text", "")
        if text:
            parts.append(str(text))
    return "".join(parts).strip()


class Qwen3AsrEngine:
    """Qwen3-ASR 模型持有者：后台加载、/health 状态、单次转写。"""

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
        thread = threading.Thread(target=self.load, name="local-qwen3-asr-load", daemon=True)
        thread.start()
        return thread

    def _resolve_model_path(self, model_dir: str) -> str:
        from .asr_service import find_local_asr_model

        found = find_local_asr_model(model_dir, backend="qwen3")
        if not found:
            raise RuntimeError("缺少本地 Qwen3-ASR 模型，请下载模型或在设置中指定模型目录")
        return found

    def _build_model(self, model_path: str, device: str):
        import torch
        from qwen_asr import Qwen3ASRModel

        if device == "cuda":
            try:
                torch.backends.cuda.matmul.allow_tf32 = True
            except Exception:  # noqa: BLE001 - 旧版/CPU-only torch 没有该开关
                pass
        dtype = torch.bfloat16 if device == "cuda" else torch.float32
        device_map = "cuda:0" if device == "cuda" else "cpu"
        model = Qwen3ASRModel.from_pretrained(
            model_path,
            local_files_only=True,
            dtype=dtype,
            device_map=device_map,
            max_inference_batch_size=1,
            max_new_tokens=MAX_NEW_TOKENS,
        )
        eval_fn = getattr(model, "eval", None)
        if callable(eval_fn):
            try:
                eval_fn()
            except Exception:  # noqa: BLE001 - 包装层不提供可用的 eval 时忽略
                pass
        if _torch_compile_enabled():
            try:
                model = torch.compile(model)
            except Exception as exc:  # noqa: BLE001 - 编译失败退回 eager
                self._log(f"[local-qwen3-asr] torch.compile 失败（{_describe(exc)}），退回 eager")
        return model

    def _fallback_to_cpu(self, reason: str, model_path: str):
        self._log(f"[local-qwen3-asr] CUDA 不可用（{reason}），自动回退 CPU")
        model = self._build_model(model_path, "cpu")
        with self._lock:
            self._model = model
            self._resolved_device = "cpu"
        return model

    def load(self) -> bool:
        try:
            model_path = self._resolve_model_path(self._model_dir)
            with self._lock:
                self._model_path = model_path
            device = resolve_device(self._device)
            self._log(f"[local-qwen3-asr] 加载模型：{model_path}（device={device}）")
            try:
                model = self._build_model(model_path, device)
            except Exception as exc:  # noqa: BLE001 - 仅 auto+cuda 时回退 CPU
                if device != "cuda" or self._device != "auto":
                    raise
                device = "cpu"
                model = self._build_model(model_path, "cpu")
                self._log(f"[local-qwen3-asr] CUDA 加载失败（{_describe(exc)}），自动回退 CPU")
        except Exception as exc:  # noqa: BLE001 - 加载失败要落成 /health 可读原因
            message = f"本地语音转写模型加载失败：{_describe(exc)}"
            with self._lock:
                self._error = message
                self._ready = False
                self._model = None
            self._log(f"[local-qwen3-asr] {message}")
            return False
        with self._lock:
            self._model = model
            self._model_path = model_path
            self._resolved_device = device
            self._error = ""
            self._ready = True
        self._log(f"[local-qwen3-asr] 模型就绪：{model_path}（device={device}）")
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
            payload = {
                "ok": False,
                "ready": False,
                "engine": ENGINE_NAME,
                "error": error or "模型加载中",
                "loading": not bool(error),
            }
            if self._model_path:
                payload["model"] = self._model_path
            if self._resolved_device:
                payload["device"] = self._resolved_device
            return 503, payload

    def _run_model(self, model, samples, language) -> str:
        import torch

        duration_s = len(samples) / float(SAMPLE_RATE)
        limit = calc_max_tokens(duration_s)
        had_limit = hasattr(model, "max_new_tokens")
        previous = getattr(model, "max_new_tokens", None)
        try:
            setattr(model, "max_new_tokens", limit)
            with torch.inference_mode():
                results = model.transcribe(
                    audio=(samples, SAMPLE_RATE), language=language, context="")
        finally:
            if had_limit:
                try:
                    setattr(model, "max_new_tokens", previous)
                except Exception:  # noqa: BLE001
                    pass
            else:
                try:
                    delattr(model, "max_new_tokens")
                except Exception:  # noqa: BLE001
                    pass
        return collect_qwen3_text(results)

    def transcribe(self, audio: bytes, language: str = "") -> str:
        samples = decode_audio(audio)
        if getattr(samples, "size", 0) == 0:
            return ""
        with self._lock:
            if not self._ready or self._model is None:
                raise RuntimeError(self._error or "本地语音转写模型尚未就绪")
            model = self._model
        lang = qwen_language_name(language or self._language or DEFAULT_LANGUAGE)
        with self._infer_lock:
            try:
                return self._run_model(model, samples, lang)
            except Exception as exc:  # noqa: BLE001 - auto+cuda 的 CUDA 运行时错误回退 CPU
                if self._resolved_device != "cuda" or self._device != "auto":
                    raise
                cpu_model = self._fallback_to_cpu(_describe(exc), self._model_path)
            return self._run_model(cpu_model, samples, lang)


def serve(host: str, port: int, *, model_dir: str = "", device: str = "auto",
          language: str = DEFAULT_LANGUAGE, log=None) -> int:
    log_fn = log if callable(log) else _default_log
    engine = Qwen3AsrEngine(model_dir=model_dir, device=device,
                            language=language, log=log_fn)
    try:
        server = create_server(host, port, engine, log_fn)
    except OSError as exc:
        log_fn(f"[local-qwen3-asr] 无法监听 {host}:{port}：{_describe(exc)}")
        return 1
    engine.start_loading()
    log_fn(f"[local-qwen3-asr] 服务监听 http://{host}:{port}（模型加载中）")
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
    parser = argparse.ArgumentParser(prog="pet --local-asr-service --engine qwen3")
    parser.add_argument("--local-asr-service", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--engine", default="qwen3", help=argparse.SUPPRESS)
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
