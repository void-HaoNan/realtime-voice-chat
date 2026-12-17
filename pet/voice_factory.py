# -*- coding: utf-8 -*-
"""桌宠适配器：从 config 组装核心 VoiceChatService（AppShell 懒构建入口，蓝图 §3.9/§8）。

核心编排在 ``realtime_voice_chat``（只依赖 stdlib + aiohttp）；本模块是宿主胶水：
- 读 pet.config 与 pet.tts_secrets（密钥注入核心）；
- 构造 pet.chat 的两个 ChatService 实例，并注入 Qt QueuedConnection 信号接线；
- 注入 QTimer 调度器（泵回调落 GUI 主线程，气泡上屏安全）；
- 组装核心的 player/tts/arbiter/danmaku 组件并调用核心 VoiceChatService。

密钥走 keyring（tts_secrets）：豆包云 ASR/TTS 共用 voice_chat/doubao_key，
LLM 用 voice_chat/llm_key（DeepSeek deepseek-flash，首 token 快）。
缺失抛 VoiceChatUnavailable（消息含原因），宿主走可见提示，不崩不静默。
chat 重 import 放函数内（核心包顶层轻 import 红线）。
"""
from __future__ import annotations

import queue
import threading

from pet import tts_secrets

from realtime_voice_chat.context import context_file_path
from realtime_voice_chat.hwprobe import empty_result, probe_gpu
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
_HW_PROBE_LOCK = threading.Lock()
_HW_PROBE_INFLIGHT: set[int] = set()


class VoiceChatUnavailable(RuntimeError):
    """密钥/依赖缺失，无法构建语音对话服务。"""


def _default_relevance(text, meta) -> float:
    """相关性钩子默认放行（=1.0）：相关性打分纯函数留后续接入缝（WP2）。"""
    return 1.0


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

    用户显式选 gpt_sovits 走本地；其余视为未显式选过（出厂默认豆包云）——
    若缓存推荐本地且已配参考音频，本次构建切 gpt_sovits；缺参考音频仍走云并记日志。
    """
    raw = config.get("voice_chat_tts_backend", DEFAULT_TTS_BACKEND)
    backend = str(raw or "").strip() or DEFAULT_TTS_BACKEND
    if backend == "gpt_sovits":
        return backend
    if backend != DEFAULT_TTS_BACKEND:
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


def build_voice_chat_service(config, *, log=print) -> VoiceChatService:
    from pet.chat.models import ProviderConfig
    from pet.chat.providers import OpenAICompatibleProvider
    from pet.chat.service import ChatService

    start_hw_probe_background(config, log=log)

    # 本地 ASR（qwen3 / whisper）尚未接入：voice_chat_asr_url / voice_chat_asr_language
    # 为将来本地引擎预留的配置留缝，这里暂不消费（当前 ASR 仍走豆包云）。
    # 未接入的后端按实际落地的豆包云归一，后续密钥门禁也必须按豆包云要求密钥，
    # 否则会出现「构建成功但麦克风 ASR 静默失联」。
    asr_backend = str(config.get("voice_chat_asr_backend") or "doubao_cloud").strip().lower()
    if asr_backend not in ("doubao_cloud",):
        log(f"[voice] 本地 ASR（{asr_backend}）尚未接入，暂走豆包云")
        asr_backend = "doubao_cloud"

    backend = resolve_tts_backend(config, log=log)
    doubao_key = tts_secrets.get("voice_chat/doubao_key")
    llm_key = tts_secrets.get("voice_chat/llm_key")
    needs_doubao_key = asr_backend == "doubao_cloud" or backend == "doubao_cloud"
    if needs_doubao_key and not doubao_key:
        raise VoiceChatUnavailable("缺少豆包云密钥：请在设置页「语音对话」里配置")
    if not llm_key:
        raise VoiceChatUnavailable("缺少 LLM 密钥（keyring voice_chat/llm_key）")
    asr_key = str(doubao_key or "")

    provider = ProviderConfig(
        "deepseek", name="DeepSeek", base_url="https://api.deepseek.com",
        chat_path="/v1/chat/completions", model="deepseek-flash",
        api_key_ref="voice_chat/llm_key", api_key=llm_key,
        temperature=0.7, max_tokens=512,
    )
    chat = ChatService(provider=OpenAICompatibleProvider())
    # C7 会话隔离：弹幕回合用独立 ChatService 实例（同 provider 配置），
    # 麦/弹幕的 rid 与信号回调互不串话。
    danmaku_chat = ChatService(provider=OpenAICompatibleProvider())
    # C2 二次出声抑制：两条回复都已由语音 TTS 念过，关闭进程级完成广播。
    chat.broadcast_finished = False
    danmaku_chat.broadcast_finished = False

    if backend == "gpt_sovits":
        ref_audio = config.get("voice_chat_tts_ref_audio") or ""
        if not ref_audio:
            raise VoiceChatUnavailable(
                "本地 GPT-SoVITS 需要参考音频：请在设置页「语音对话」填写参考音频与参考文本")
        tts = GptSovitsLocalTts(
            url=config.get("voice_chat_tts_url") or "http://127.0.0.1:9880",
            ref_audio=ref_audio,
            prompt_text=config.get("voice_chat_tts_ref_text") or "",
            text_lang=config.get("voice_chat_tts_language") or "zh",
        )
    else:
        tts = DoubaoCloudTts(
            asr_key, voice_id=config.get("voice_chat_tts_voice") or _DEFAULT_CLOUD_VOICE,
            language=config.get("voice_chat_tts_language") or "zh")

    # 人设入口：设置页人设提示词，真源在 config 的 chat 嵌套段（与 AI 对话页同源，
    # 2026-12-17 实测顶层键会被 reload 白名单丢弃——曾读错位）。
    # 自定义人设 + 恒定语音风格约束；未自定义（空/出厂通用）用通用默认包。
    chat_section = config.get("chat") or {}
    persona = str(chat_section.get("default_system_prompt") or "").strip()
    if persona and persona != GENERIC_DEFAULT_PERSONA:
        system_prompt = persona + "\n" + VOICE_STYLE_SUFFIX
    else:
        system_prompt = DEFAULT_SYSTEM_PROMPT

    mic_device = _device_setting(config, "voice_chat_input_device")
    if mic_device < 0:
        mic_device = None
    output_device = _device_setting(config, "voice_chat_output_device")
    # 主音量（pet_volume，0–100）：播放器一 open 就按设备级音量下发（见 player.set_volume）。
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

    # 弹幕采集 + 输入仲裁（方向 §6 定稿）：开关/平台/房间号三门齐开才构建；
    # 默认配置关着（老用户不自动连播），新建的采集/仲裁只随服务 start/stop。
    arbiter = None
    danmaku_source = None
    danmaku_queue = None
    danmaku_cfg = None
    danmaku_service_manager = None
    platform = str(config.get("voice_chat_danmaku_platform") or "off").strip().lower()
    room_id = str(config.get("voice_chat_danmaku_room_id") or "").strip()
    if (_bool_setting(config, "voice_chat_danmaku_enabled", False)
            and platform != "off" and room_id):
        from realtime_voice_chat.arbiter import InputArbiter
        from realtime_voice_chat.danmaku_source import create_danmaku_source

        batch_ms = _number_setting(
            config, "voice_chat_danmaku_batch_window_ms", 2000.0,
            minimum=0.0, maximum=60000.0)
        cooldown_ms = _number_setting(
            config, "voice_chat_danmaku_cooldown_ms", 3000.0,
            minimum=0.0, maximum=600000.0)
        # cookie 属敏感信息走 keyring；B 站匿名连接可空（采集器暂不消费 cookie，留 cfg 缝）
        cookie = tts_secrets.get("voice_chat/danmaku_cookie") or ""
        danmaku_queue = queue.Queue()

        def _on_danmaku_event(evt, _q=danmaku_queue):
            _q.put(evt)  # 采集线程只投队列，重活留给主线程泵

        if platform == "douyin":
            from realtime_voice_chat.douyinlive_service import (
                DEFAULT_URL as DOUYINLIVE_URL,
                DouyinLiveServiceManager,
                status_file_path,
            )

            douyinlive_dir = str(config.get("voice_chat_danmaku_douyinlive_dir") or "")
            danmaku_service_manager = DouyinLiveServiceManager(
                service_dir=douyinlive_dir,
                url=DOUYINLIVE_URL,
                status_path=status_file_path(config),
                log=log,
            )
        danmaku_source = create_danmaku_source(
            platform, on_event=_on_danmaku_event, log=log)
        arbiter = InputArbiter(
            batch_window_ms=batch_ms,
            cooldown_ms=cooldown_ms,
            relevance=_default_relevance,  # 默认放行；相关性纯函数接入缝
        )
        danmaku_cfg = {"room_id": room_id, "platform": platform, "cookie": cookie}
        if platform == "douyin":
            danmaku_cfg["live_id"] = room_id

    danmaku_speak = _bool_setting(config, "voice_chat_danmaku_speak", True)
    base_dir = getattr(config, "dir", None)
    history_path = (context_file_path(config) if base_dir else None)
    svc = VoiceChatService(
        chat_service=chat, danmaku_chat=danmaku_chat,
        provider_config=provider, tts=tts, player=player,
        asr_key=asr_key, mic_device=mic_device, system_prompt=system_prompt,
        rms_threshold=_number_setting(
            config, "voice_chat_endpoint_rms", 300.0, minimum=0.0, maximum=32768.0),
        short_ms=int(_number_setting(
            config, "voice_chat_endpoint_short_ms", 160.0, minimum=0.0, maximum=10000.0)),
        long_ms=int(_number_setting(
            config, "voice_chat_endpoint_long_ms", 450.0, minimum=0.0, maximum=10000.0)),
        barge_in_enabled=_bool_setting(config, "voice_chat_interrupt_enabled", True),
        arbiter=arbiter, danmaku_source=danmaku_source, danmaku_cfg=danmaku_cfg,
        danmaku_service_manager=danmaku_service_manager,
        history_path=history_path,
        danmaku_speak=danmaku_speak,
        log=log,
        scheduler=QtScheduler(),
        connect_chat=qt_connect_chat,
    )
    if danmaku_queue is not None:
        # on_event 闭包与主线程泵共用同一队列对象（service 默认队列被替换）
        svc._danmaku_queue = danmaku_queue
    return svc
