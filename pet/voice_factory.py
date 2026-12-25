# -*- coding: utf-8 -*-
"""桌宠适配器：从 config 组装核心 VoiceChatService（AppShell 懒构建入口，蓝图 §3.9/§8）。

核心编排在 ``realtime_voice_chat``（只依赖 stdlib + aiohttp）；本模块是宿主胶水：
- 读 pet.config 与 pet.tts_secrets（密钥注入核心）；
- 构造 pet.chat 的两个 ChatService 实例，并注入 Qt QueuedConnection 信号接线；
- 注入 QTimer 调度器（泵回调落 GUI 主线程，气泡上屏安全）；
- 组装核心的 player/tts/arbiter 组件并调用核心 VoiceChatService（外部回合由插件提交）。

密钥走 keyring（tts_secrets）：豆包云 ASR/TTS 共用 voice_chat/doubao_key；
LLM 统一复用「模型与 API → 对话模型」当前 active provider 的密钥。
本地 ASR（whisper / qwen3）不要求豆包密钥，走本机 HTTP 服务。
缺失抛 VoiceChatUnavailable（消息含原因），宿主走可见提示，不崩不静默。
chat 重 import 放函数内（核心包顶层轻 import 红线）。
"""
from __future__ import annotations

import threading

from pet import tts_secrets

from realtime_voice_chat.arbiter import TurnArbiter
from realtime_voice_chat.context import context_file_path
from realtime_voice_chat.hwprobe import empty_result, probe_gpu
from realtime_voice_chat.language_options import (
    asr_language_options,
    canonical_tts_language,
    resolve_language_option,
    tts_language_options,
)
from realtime_voice_chat.player import StreamPlayer
from realtime_voice_chat.service import (
    DEFAULT_SYSTEM_PROMPT,
    GENERIC_DEFAULT_PERSONA,
    VOICE_STYLE_SUFFIX,
    VoiceChatService,
)
from realtime_voice_chat.tts import DoubaoCloudTts, GptSovitsLocalTts

#: 云 TTS 默认音色（阶段 3 用户开通的 3.0 音色）
_DEFAULT_CLOUD_VOICE = "multi_female_sajiaoxuemei_v3_uranus_bigtts"
#: 默认合成后端：出厂默认豆包云；显卡探测推荐且已配参考音频时本次构建切本地。
DEFAULT_TTS_BACKEND = "doubao_cloud"
#: 默认识别后端：出厂默认豆包云；本地引擎 whisper / qwen3 走本机 HTTP 服务。
DEFAULT_ASR_BACKEND = "doubao_cloud"
LOCAL_ASR_BACKENDS = ("whisper", "qwen3")
DEFAULT_LOCAL_ASR_URL = "http://127.0.0.1:8001"
QWEN3_LOCAL_ASR_URL = "http://127.0.0.1:8002"
LOCAL_ASR_URLS = {
    "whisper": DEFAULT_LOCAL_ASR_URL,
    "qwen3": QWEN3_LOCAL_ASR_URL,
}
DEFAULT_LLM_BASE_URL = "https://api.deepseek.com"
DEFAULT_LLM_CHAT_PATH = "/v1/chat/completions"
DEFAULT_LLM_MODEL = "deepseek-flash"
_HW_PROBE_LOCK = threading.Lock()
_HW_PROBE_INFLIGHT: set[int] = set()


class VoiceChatUnavailable(RuntimeError):
    """密钥/依赖缺失，无法构建语音对话服务。"""


def resolve_asr_backend(config, *, log=None) -> str:
    """解析本次构建使用的识别后端：whisper / qwen3 / doubao_cloud。

    未知值按豆包云处理（旧配置/手改损坏时不至于静默失联）。
    """
    try:
        raw = config.get("voice_chat_asr_backend")
    except Exception:
        raw = None
    backend = str(raw or DEFAULT_ASR_BACKEND).strip().lower() or DEFAULT_ASR_BACKEND
    if backend in LOCAL_ASR_BACKENDS or backend == DEFAULT_ASR_BACKEND:
        return backend
    if callable(log):
        log(f"[voice] 未知 ASR 后端（{backend}），按豆包云处理")
    return DEFAULT_ASR_BACKEND


def is_local_asr_backend(backend: str) -> bool:
    return str(backend or "").strip().lower() in LOCAL_ASR_BACKENDS


def default_local_asr_url(backend: str) -> str:
    """本地识别后端的默认服务地址（whisper 8001 / qwen3 8002）。"""
    key = str(backend or "").strip().lower()
    return LOCAL_ASR_URLS.get(key, DEFAULT_LOCAL_ASR_URL)


def resolve_asr_url(config, backend: str = "whisper") -> str:
    try:
        raw = config.get("voice_chat_asr_url")
    except Exception:
        raw = ""
    return str(raw or "").strip() or default_local_asr_url(backend)


def local_endpoint_alive(url: str, *, timeout: float = 0.05) -> bool:
    """回环地址上的本地语音端点是否在监听（启动前预检用；非回环地址不探测）。

    仅用于显存门判定该本地后端不可用时：若端口已在监听（外部自启/残留服务），
    说明服务已在运行，不应再弹「显存不足不可用」。超时默认 50ms——本机实测
    开放端口 <1ms 返回，未监听端口 Windows 回环会等到超时，只在少数降级预检
    才会走到这里。
    """
    raw = str(url or "").strip()
    if not raw:
        return False
    try:
        import socket
        from urllib.parse import urlparse

        parsed = urlparse(raw if "://" in raw else f"http://{raw}")
        host = str(parsed.hostname or "").strip().lower()
        if host not in ("127.0.0.1", "localhost", "::1"):
            return False
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        with socket.create_connection((host, int(port)), timeout=float(timeout)):
            return True
    except (OSError, ValueError, TypeError):
        return False


def resolve_asr_language(config, backend: str = DEFAULT_ASR_BACKEND) -> str:
    """按识别后端收口语言码：云端仅中英，本地支持中/英/日，未知值回落 zh。"""
    try:
        raw = config.get("voice_chat_asr_language")
    except Exception:
        raw = ""
    return resolve_language_option(
        asr_language_options(backend), raw, "zh")


def resolve_tts_language(config, backend: str = DEFAULT_TTS_BACKEND) -> str:
    """按合成后端解析语言码：本地只收 GPT-SoVITS 支持的语种，云端纠正大小写。"""
    try:
        raw = config.get("voice_chat_tts_language")
    except Exception:
        raw = ""
    key = str(backend or DEFAULT_TTS_BACKEND).strip().lower()
    if key == "gpt_sovits":
        return resolve_language_option(
            tts_language_options("gpt_sovits"), raw, "zh")
    return canonical_tts_language(raw)


def _chat_settings(config):
    try:
        getter = getattr(config, "chat_settings", None)
        if not callable(getter):
            return None
        return getter()
    except Exception:
        return None


def _resolve_chat_web_search(config, provider=None):
    """与聊天面同一份联网搜索设置（ChatSettings.web_search），含引擎/Key 引用。"""
    settings = _chat_settings(config)
    web = getattr(settings, "web_search", None) if settings is not None else None
    if web is None and provider is not None:
        web = getattr(provider, "web_search", None)
    return web


def _apply_voice_latency_defaults(provider, *, log=print):
    """语音回合延迟兜底：不联网规划、不深度思考（实测各占 0.8–1.0s 首 token）。

    - 联网：聊天窗口的「联网搜索」不进入语音回合。语音链路带 web_search 时，
      ``stream()`` 会在回答前先跑一轮非流式规划请求（实测 0.8–1.0s；真要检索
      更久），而语音短句绝大多数是闲聊，不值得每轮付这笔固定开销。需要查资料
      时用聊天窗口（聊天面的联网设置完全不受影响）。
    - 思考：thinking=auto 且端点/模型属 DeepSeek 兼容时强制 disabled。auto 模式
      对非 deepseek.com 地址不发 thinking 参数，代理端 deepseek 模型会按默认
      先思考再回答（实测回答前多 0.3–1.0s，复杂问题更久），而语音只朗读正文，
      思考内容不出声，纯延迟。用户显式 enabled/disabled 时尊重原设置。
    """
    if getattr(provider, "web_search", None) is not None:
        provider.web_search = None
        try:
            log("[voice] 语音回合不联网检索（聊天窗口不受影响）")
        except Exception:
            pass
    mode = str(getattr(provider, "thinking", "auto") or "auto").strip().lower()
    if mode == "auto":
        base = str(getattr(provider, "base_url", "") or "").lower()
        model = str(getattr(provider, "model", "") or "").lower()
        if "deepseek" in base or "deepseek" in model:
            provider.thinking = "disabled"
            try:
                log("[voice] 语音回合关闭深度思考（auto → disabled），避免首句等待推理")
            except Exception:
                pass
    return provider


def _chat_active_provider(config):
    settings = _chat_settings(config)
    return getattr(settings, "active_config", None) if settings is not None else None


def _provider_api_key(config, provider, secrets=None) -> str:
    ref = str(getattr(provider, "api_key_ref", "") or "").strip()
    key = ""
    if ref:
        resolver = getattr(config, "resolve_api_key", None)
        if callable(resolver):
            try:
                key = str(resolver(provider) or "").strip()
            except Exception:
                key = ""
        if not key:
            try:
                store = secrets if secrets is not None else tts_secrets
                key = str(store.get(ref) or "").strip()
            except Exception:
                key = ""
    if not key:
        key = str(getattr(provider, "api_key", "") or "").strip()
    if not key:
        # 统一凭据解析：同端点其它 Provider 共用密钥，与聊天窗/快速对话等同一口径。
        try:
            from pet.chat.ai_context import resolve_api_key

            key = str(resolve_api_key(
                config, config.chat_settings(), provider, secrets=secrets) or "").strip()
        except Exception:
            key = ""
    return key


def resolve_llm_key(config, *, secrets=None) -> str:
    """统一解析语音对话使用的 LLM 密钥（与 AI 对话共用当前 provider）。"""
    provider = _chat_active_provider(config)
    if provider is not None:
        return _provider_api_key(config, provider, secrets)
    return ""


def _safe_float(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return float(default)


def _safe_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return int(default)


def _choice_setting(value, allowed, default):
    text = str(value or "").strip().lower()
    return text if text in allowed else default


def resolve_llm_provider(config, *, secrets=None, log=print):
    """构建语音对话用 ProviderConfig：当前 chat active provider 优先，遗留 DeepSeek 兜底。"""
    from pet.chat.models import REASONING_EFFORTS, THINKING_MODES, ProviderConfig

    provider = _chat_active_provider(config)
    if provider is not None:
        key = _provider_api_key(config, provider, secrets)
        if key:
            resolved = ProviderConfig(
                str(getattr(provider, "provider_id", "") or "deepseek"),
                name=str(getattr(provider, "name", "") or "DeepSeek"),
                base_url=(str(getattr(provider, "base_url", "") or "").strip()
                          or DEFAULT_LLM_BASE_URL),
                chat_path=(str(getattr(provider, "chat_path", "") or "").strip()
                           or DEFAULT_LLM_CHAT_PATH),
                model=(str(getattr(provider, "model", "") or "").strip()
                       or DEFAULT_LLM_MODEL),
                api_key_ref=str(getattr(provider, "api_key_ref", "") or ""),
                api_key=key,
                timeout=_safe_float(getattr(provider, "timeout", 60.0), 60.0),
                temperature=_safe_float(getattr(provider, "temperature", 0.7), 0.7),
                max_tokens=_safe_int(getattr(provider, "max_tokens", 512), 512),
                verify_ssl=bool(getattr(provider, "verify_ssl", True)),
                thinking=_choice_setting(
                    getattr(provider, "thinking", "auto"), THINKING_MODES, "auto"),
                reasoning_effort=_choice_setting(
                    getattr(provider, "reasoning_effort", "high"),
                    REASONING_EFFORTS, "high"),
            )
            resolved.web_search = _resolve_chat_web_search(config, provider)
            return resolved
    raise VoiceChatUnavailable(
        "缺少模型 API Key：请在设置页「模型与 API → 对话模型」配置")


def configured_gpu_gate(config, *, memory_probe=None, explicit_asr: bool = True,
                        explicit_tts: bool = True, whisper_installed: bool = False):
    """非侵入式 GPU 门评估：读已缓存显卡信息 + 当前配置后端，只返回决策/原因。

    不写配置、不改变本次后端解析；默认按「显式选择」评估，因此只对当前选中的
    本地后端给出警告，不会静默切换。``memory_probe`` 可注入（默认
    ``hwprobe.probe_gpu_memory``，带 8s 缓存）；探测失败按无空闲显存保守降级。
    """
    from realtime_voice_chat.gpu_gate import evaluate_gpu_gate

    try:
        gpu_name = str(config.get("voice_chat_hw_gpu_name", "") or "").strip()
        vram_raw = int(config.get("voice_chat_hw_vram_mb", -1))
    except (AttributeError, TypeError, ValueError, OverflowError):
        gpu_name, vram_raw = "", -1
    gpu_info = None
    if vram_raw >= 0:
        gpu_info = {"gpu_name": gpu_name, "vram_mb": vram_raw}
        probe = memory_probe
        if probe is None:
            from realtime_voice_chat.hwprobe import probe_gpu_memory

            probe = probe_gpu_memory
        try:
            memory = probe() if callable(probe) else None
        except Exception:
            memory = None
        if isinstance(memory, dict) and memory.get("free_mb") is not None:
            gpu_info["free_mb"] = memory.get("free_mb")
    asr_backend = resolve_asr_backend(config, log=None)
    try:
        raw_tts = config.get("voice_chat_tts_backend", DEFAULT_TTS_BACKEND)
    except Exception:
        raw_tts = DEFAULT_TTS_BACKEND
    tts_backend = str(raw_tts or DEFAULT_TTS_BACKEND).strip().lower() or DEFAULT_TTS_BACKEND
    return evaluate_gpu_gate(
        gpu_info,
        asr_backend=asr_backend,
        tts_backend=tts_backend,
        explicit_asr=explicit_asr,
        explicit_tts=explicit_tts,
        whisper_installed=whisper_installed,
    )


def gpu_gate_notice(config, *, memory_probe=None, explicit_asr: bool = True,
                    explicit_tts: bool = True, whisper_installed: bool = False) -> str:
    """返回 GPU 门给用户可见的原因/警告文案（无则 ""）；非侵入式，不改后端。"""
    decision = configured_gpu_gate(
        config, memory_probe=memory_probe, explicit_asr=explicit_asr,
        explicit_tts=explicit_tts, whisper_installed=whisper_installed)
    return decision.user_message


def _number_setting(config, key, default, *, minimum=None, maximum=None) -> float:
    raw = config.get(key)
    if raw is None:
        return float(default)
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return float(default)
    if value != value:
        return float(default)
    if minimum is not None:
        value = max(float(minimum), value)
    if maximum is not None:
        value = min(float(maximum), value)
    return value


def _bool_setting(config, key, default) -> bool:
    raw = config.get(key)
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        normalized = raw.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off"}:
            return False
    return bool(default)


def _device_setting(config, key) -> int:
    raw = config.get(key)
    if raw is None:
        return -1
    try:
        device = int(raw)
    except (TypeError, ValueError, OverflowError):
        return -1
    return device if device >= 0 else -1


def hw_cache_ready(config) -> bool:
    """显卡探测缓存是否已写入：vram_mb=-1 是「尚未探测」，成功探测（含无卡）写 ≥0。"""
    try:
        vram = int(config.get("voice_chat_hw_vram_mb", -1))
    except (AttributeError, TypeError, ValueError):
        vram = -1
    if vram >= 0:
        return True
    try:
        name = config.get("voice_chat_hw_gpu_name", "")
    except AttributeError:
        name = ""
    return bool(str(name or "").strip())


def probe_and_cache_gpu(config, *, log=print) -> bool:
    """探测一次显卡并写缓存四键（只写一次；已有缓存跳过；探测失败不写、保持云）。

    探测失败（抛异常 / 返回 None / ok=False）不写缓存：vram_mb 保持 -1 供下次重试；
    成功无卡（空结果）写 vram_mb=0 完成缓存，避免反复探测。
    """
    if not callable(getattr(config, "set", None)) or not callable(getattr(config, "save", None)):
        return False
    if hw_cache_ready(config):
        return False
    try:
        raw = probe_gpu()
    except Exception as exc:
        log(f"[voice] 显卡探测失败，保持豆包云：{exc}")
        return False
    if raw is None or (isinstance(raw, dict) and raw.get("ok") is False):
        log("[voice] 显卡探测失败，保持豆包云：未取得有效探测结果")
        return False
    if not isinstance(raw, dict):
        log("[voice] 显卡探测失败，保持豆包云：探测结果格式无效")
        return False
    result = dict(empty_result())
    result.update(raw)
    if hw_cache_ready(config):
        return False
    try:
        vram_raw = int(result.get("vram_mb") or 0)
    except (TypeError, ValueError, OverflowError):
        vram_raw = 0
    if vram_raw < 0:
        log("[voice] 显卡探测失败，保持豆包云：未取得有效探测结果")
        return False
    vram_mb = max(0, vram_raw)
    values = {
        "voice_chat_hw_gpu_name": str(result.get("gpu_name") or "").strip(),
        "voice_chat_hw_vram_mb": vram_mb,
        "voice_chat_hw_local_recommended": bool(result.get("local_recommended")),
        "voice_chat_hw_nvidia50": bool(result.get("nvidia50")),
    }
    try:
        for key, value in values.items():
            config.set(key, value)
        config.save()
    except Exception as exc:
        log(f"[voice] 显卡探测缓存写入失败：{exc}")
        return False
    return True


def start_hw_probe_background(config, *, log=print) -> threading.Thread | None:
    """首次构建时起后台 daemon 探测线程；已缓存/配置无写能力/已有探测在飞则跳过。

    返回线程对象（测试可 join）；真实调用方不等待（WMI 退路冷启动可达 10–12s）。
    """
    if not callable(getattr(config, "set", None)) or not callable(getattr(config, "save", None)):
        return None
    if hw_cache_ready(config):
        return None
    ident = id(config)
    with _HW_PROBE_LOCK:
        if ident in _HW_PROBE_INFLIGHT:
            return None
        _HW_PROBE_INFLIGHT.add(ident)

    def worker() -> None:
        try:
            probe_and_cache_gpu(config, log=log)
        except Exception as exc:
            log(f"[voice] 显卡探测失败，保持豆包云：{exc}")
        finally:
            with _HW_PROBE_LOCK:
                _HW_PROBE_INFLIGHT.discard(ident)

    thread = threading.Thread(target=worker, name="voice-hw-probe", daemon=True)
    try:
        thread.start()
    except Exception:
        with _HW_PROBE_LOCK:
            _HW_PROBE_INFLIGHT.discard(ident)
        return None
    return thread


def resolve_tts_backend(config, *, log=print) -> str:
    """解析本次构建实际使用的合成后端。

    用户显式选 gpt_sovits 走本地；显式选过豆包云（voice_chat_tts_backend_explicit）
    时不再被显卡推荐覆盖。只有从没动过后端选择（出厂默认豆包云）且缓存推荐本地、
    已配参考音频时，本次构建才自动切 gpt_sovits；缺参考音频仍走云并记日志。
    """
    raw = config.get("voice_chat_tts_backend", DEFAULT_TTS_BACKEND)
    backend = str(raw or "").strip() or DEFAULT_TTS_BACKEND
    if backend == "gpt_sovits":
        return backend
    if backend != DEFAULT_TTS_BACKEND:
        return DEFAULT_TTS_BACKEND
    if _bool_setting(config, "voice_chat_tts_backend_explicit", False):
        return DEFAULT_TTS_BACKEND
    if _bool_setting(config, "voice_chat_hw_local_recommended", False):
        ref_audio = str(config.get("voice_chat_tts_ref_audio", "") or "").strip()
        if ref_audio:
            return "gpt_sovits"
        log("[voice] 显卡探测推荐本地 GPT-SoVITS，但未配置参考音频"
            "（voice_chat_tts_ref_audio），本次使用豆包云")
    return DEFAULT_TTS_BACKEND


class QtScheduler:
    """QTimer 泵适配器：回调在 GUI 主线程事件循环里触发（Qt 气泡等对象可安全触碰）。"""

    def __init__(self):
        self._timer = None

    def start(self, interval_ms, callback):
        from PySide6.QtCore import QTimer

        self.stop()
        timer = QTimer()
        timer.timeout.connect(callback)
        timer.start(int(interval_ms))
        self._timer = timer

    def stop(self):
        timer, self._timer = self._timer, None
        if timer is not None:
            timer.stop()


def qt_connect_chat(chat, on_delta, on_finished, on_error):
    """ChatService 信号接线适配器：QueuedConnection 保证回调只在主线程跑。"""
    from PySide6.QtCore import Qt

    chat.delta.connect(on_delta, Qt.QueuedConnection)
    chat.finished.connect(on_finished, Qt.QueuedConnection)
    chat.error.connect(on_error, Qt.QueuedConnection)


def start_http_warmup(chat, provider_config, *, log=print):
    """后台预热 HTTP 连接（daemon 线程，不阻塞构建/启动）。

    对 ChatService 的 provider 调用可选的 ``warmup(config)``；provider 没有
    warmup 或调用抛错都只记日志，不影响服务构建。
    """
    provider = getattr(chat, "provider", None)
    warmup = getattr(provider, "warmup", None)
    if not callable(warmup):
        return None

    def worker() -> None:
        try:
            warmup(provider_config)
        except Exception as exc:
            try:
                log(f"[voice] HTTP 预热失败：{exc}")
            except Exception:
                pass

    thread = threading.Thread(target=worker, name="voice-http-warmup", daemon=True)
    try:
        thread.start()
    except Exception as exc:
        try:
            log(f"[voice] HTTP 预热线程启动失败：{exc}")
        except Exception:
            pass
        return None
    return thread


def _resolve_voice_memory_provider(config, *, log=print,
                                   memory_service=None, memory_provider=None):
    """语音记忆回调解析：显式注入优先；否则按开关懒构建 MemoryService 适配器。"""
    if memory_provider is not None:
        return memory_provider
    try:
        from pet.memory.voice_adapter import (
            VoiceMemoryAdapter,
            build_voice_memory_adapter,
        )
    except Exception as exc:
        try:
            log(f"[voice] 语音记忆模块不可用（{type(exc).__name__}）")
        except Exception:
            pass
        return None
    if memory_service is not None:
        try:
            return VoiceMemoryAdapter(memory_service, channel="mic", log=log)
        except Exception as exc:
            try:
                log(f"[voice] 语音记忆适配器包装失败（{type(exc).__name__}）")
            except Exception:
                pass
            return None
    try:
        return build_voice_memory_adapter(config, log=log)
    except Exception as exc:
        try:
            log(f"[voice] 语音记忆适配器初始化失败（{type(exc).__name__}）")
        except Exception:
            pass
        return None


def resolve_wake_names(config) -> tuple[str, ...]:
    """唤醒词候选清单（句首匹配）：自定义唤醒词 + 当前桌宠名字 + 当前角色别名。

    自定义唤醒词（``voice_chat_wake_word``）非空时优先加入；桌宠名字走
    ``Config.character_display_name``（用户别名优先 → 目录显示名 → 角色 id）；
    只收录当前角色的别名，避免多只桌宠并行开启唤醒词时彼此串呼。
    """
    names: list[str] = []

    def _add(value) -> None:
        text = str(value or "").strip()
        if text and text not in names:
            names.append(text)

    _add(config.get("voice_chat_wake_word", ""))
    char_id = str(config.get("character", "") or "").strip()
    display = ""
    if char_id:
        resolver = getattr(config, "character_display_name", None)
        if callable(resolver):
            try:
                display = str(resolver(char_id) or "").strip()
            except Exception:  # noqa: BLE001 - 取名字失败按角色 id 兜底
                display = ""
        _add(display or char_id)
        aliases = config.get("character_aliases", {})
        if isinstance(aliases, dict):
            _add(aliases.get(char_id, ""))
    return tuple(names)


def resolve_pet_name(config) -> str:
    """场景契约里"你的名字"：桌宠显示名优先，取不到回退自定义唤醒词。"""
    char_id = str(config.get("character", "") or "").strip()
    if char_id:
        resolver = getattr(config, "character_display_name", None)
        if callable(resolver):
            try:
                display = str(resolver(char_id) or "").strip()
                if display:
                    return display
            except Exception:  # noqa: BLE001
                pass
        if char_id:
            return char_id
    return str(config.get("voice_chat_wake_word", "") or "").strip()


def build_voice_chat_service(config, *, log=print, memory_service=None,
                             memory_provider=None) -> VoiceChatService:
    from pet.chat.providers import OpenAICompatibleProvider
    from pet.chat.service import ChatService

    start_hw_probe_background(config, log=log)

    asr_backend = resolve_asr_backend(config, log=log)
    is_local_asr = is_local_asr_backend(asr_backend)
    asr_url = resolve_asr_url(config, asr_backend)
    asr_language = resolve_asr_language(config, asr_backend)

    backend = resolve_tts_backend(config, log=log)
    tts_language = resolve_tts_language(config, backend)
    doubao_key = tts_secrets.get("voice_chat/doubao_key")
    needs_doubao_key = asr_backend == DEFAULT_ASR_BACKEND or backend == "doubao_cloud"
    if needs_doubao_key and not doubao_key:
        raise VoiceChatUnavailable("缺少豆包云密钥：请在设置页「语音对话」里配置")
    provider = resolve_llm_provider(config, log=log)
    _apply_voice_latency_defaults(provider, log=log)
    asr_key = "" if is_local_asr else str(doubao_key or "")
    chat = ChatService(provider=OpenAICompatibleProvider())
    # C2 二次出声抑制：语音回复已由语音 TTS 念过，关闭进程级完成广播。
    chat.broadcast_finished = False
    start_http_warmup(chat, provider, log=log)

    if backend == "gpt_sovits":
        ref_audio = config.get("voice_chat_tts_ref_audio") or ""
        if not ref_audio:
            raise VoiceChatUnavailable(
                "本地 GPT-SoVITS 需要参考音频：请在设置页「语音对话」填写参考音频与参考文本")
        tts_url = config.get("voice_chat_tts_url") or "http://127.0.0.1:9880"
        tts = GptSovitsLocalTts(
            url=tts_url,
            ref_audio=ref_audio,
            prompt_text=config.get("voice_chat_tts_ref_text") or "",
            text_lang=tts_language,
        )
        gpt_weights = str(config.get("voice_chat_tts_model_gpt") or "").strip()
        sovits_weights = str(config.get("voice_chat_tts_model_sovits") or "").strip()
        if gpt_weights or sovits_weights:
            from pet.tts.weights_sync import WeightSyncedTts

            tts = WeightSyncedTts(
                tts, url=tts_url, gpt_path=gpt_weights,
                sovits_path=sovits_weights, log_fn=log)
    else:
        tts = DoubaoCloudTts(
            asr_key, voice_id=config.get("voice_chat_tts_voice") or _DEFAULT_CLOUD_VOICE,
            language=tts_language)

    # 人设入口：与聊天窗/快速对话/看看屏幕共用同一个有效人设（角色 manifest
    # 人设优先，其次「AI 与对话 → 人设」全局提示词）。自定义人设 + 恒定语音
    # 风格约束；空/出厂通用时用通用默认包。
    from .chat.ai_context import effective_persona, scene_card_text

    persona = str(effective_persona(config) or "").strip()
    # 语音口语风格也可由用户编辑（设置页「语音对话 → 语音风格」）；留空用内置默认。
    style = str(config.get("voice_chat_style_prompt") or "").strip() or VOICE_STYLE_SUFFIX
    if persona and persona != GENERIC_DEFAULT_PERSONA:
        system_prompt = persona + "\n" + style
    elif style == VOICE_STYLE_SUFFIX:
        system_prompt = DEFAULT_SYSTEM_PROMPT
    else:
        system_prompt = DEFAULT_SYSTEM_PROMPT.replace(VOICE_STYLE_SUFFIX, style)

    # 统一场景卡（「AI 与对话 → 场景」唯一入口）：开启场景扮演时，聊天与语音共用
    # 同一张场景卡；未开启或留空时不注入。旧版独立的「语音场景提示词」已下线，
    # 仅在没有场景卡时作为旧配置兼容回退读取。
    scene_card = scene_card_text(config)
    legacy_scene_prompt = ""
    if not scene_card:
        legacy_scene_prompt = str(config.get("voice_chat_scene_prompt") or "").strip()

    mic_device = _device_setting(config, "voice_chat_input_device")
    if mic_device < 0:
        mic_device = None
    output_device = _device_setting(config, "voice_chat_output_device")
    # 主音量（pet_volume，0–100）：下发给播放器的 PCM 缩放系数（见 player.set_volume），
    # 不改系统音量，也不覆盖报时通道。
    # 播放器替身可能没有这个缝（测试桩/实验性播放器）：跳过而不是把构建打崩。
    try:
        player = StreamPlayer(device_id=output_device)
    except TypeError:
        # 旧测试替身/自定义播放器 __init__ 不收 device_id：退回无参构造。
        player = StreamPlayer()
    volume_setter = getattr(player, "set_volume", None)
    if callable(volume_setter):
        volume_setter(int(_number_setting(
            config, "pet_volume", 100.0, minimum=0.0, maximum=100.0)))

    # 通用输入仲裁器：麦克风绝对优先 + 外部回合取消/pending/混合；具体外部输入
    # 采集/策略由插件经 ``svc.submit_external(proposal)`` 提交，公开核心不构造
    # 任何外部输入源或外部记忆 sink。
    arbiter = TurnArbiter()
    base_dir = getattr(config, "dir", None)
    history_path = (context_file_path(config) if base_dir else None)
    voice_memory_provider = _resolve_voice_memory_provider(
        config, log=log, memory_service=memory_service,
        memory_provider=memory_provider)
    short_ms = int(_number_setting(
        config, "voice_chat_endpoint_short_ms", 160.0, minimum=0.0, maximum=10000.0))
    long_ms = int(_number_setting(
        config, "voice_chat_endpoint_long_ms", 450.0, minimum=0.0, maximum=10000.0))
    if long_ms < short_ms:
        long_ms = short_ms
    context_turns = int(_number_setting(
        config, "voice_chat_context_turns", 12.0, minimum=1.0, maximum=60.0))
    context_chars = int(_number_setting(
        config, "voice_chat_context_chars", 4000.0, minimum=1000.0, maximum=50000.0))
    # 语音场景理解：唤醒词开关 / 唤醒词清单 / 旁听提醒开关 / 桌宠名字
    wake_names = resolve_wake_names(config)
    svc = VoiceChatService(
        chat_service=chat,
        provider_config=provider, tts=tts, player=player,
        asr_key=asr_key, mic_device=mic_device, system_prompt=system_prompt,
        asr_backend=asr_backend, asr_url=asr_url, asr_language=asr_language,
        rms_threshold=_number_setting(
            config, "voice_chat_endpoint_rms", 300.0, minimum=20.0, maximum=32768.0),
        short_ms=short_ms,
        long_ms=long_ms,
        context_turns=context_turns,
        context_chars=context_chars,
        language=tts_language,
        barge_in_enabled=_bool_setting(config, "voice_chat_interrupt_enabled", True),
        arbiter=arbiter,
        history_path=history_path,
        log=log,
        scheduler=QtScheduler(),
        connect_chat=qt_connect_chat,
        memory_provider=voice_memory_provider,
        wake_word_enabled=_bool_setting(config, "voice_chat_wake_word_enabled", False),
        wake_names=wake_names,
        scene_understanding=True,
        scene_assist_enabled=_bool_setting(
            config, "voice_chat_scene_assist_enabled", True),
        pet_name=resolve_pet_name(config),
        scene_prompt=legacy_scene_prompt,
        scene_card=scene_card,
    )
    return svc
