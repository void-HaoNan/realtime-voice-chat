# -*- coding: utf-8 -*-
"""VoiceChatService：麦→端点→ASR→LLM 抢跑→分句→TTS→播放 的轻量编排器。

非 QObject（蓝图 §3.9）：核心 Qt-free，可 headless 单测/复用。
- 周期泵走注入的 scheduler（默认 ThreadScheduler；桌宠适配器注入 QTimer）；
- ChatService 信号接线走注入的 connect_chat(chat, on_delta, on_finished, on_error)
  （默认按鸭子类型 signal.connect；桌宠适配器注入 QueuedConnection 接线）。

- generation 令牌：每次新回合 +1，异步回调校验，过期丢弃（打断干净不串话）。
- C1 时序：ChatService.send 返回 rid 后立即记录，delta/finished 按 rid 过滤。
- 抢跑：probable_end 用最新 partial 先 send；definite 终句不同则 stop 重发。
- 分句：复用 chat_reply_voice.split_sentences（80 字上限），凑够一句切 TTS；
  finished 冲刷余句。播放在专用线程（TTS HTTP 阻塞不卡事件循环），write 非阻塞。
- 计费门控：definite_end 即关 ASR 会话。
"""
from __future__ import annotations

import inspect
import queue
import threading
import time
from collections import OrderedDict
from pathlib import Path

from .scheduler import Scheduler, ThreadScheduler
from .speech_text import _word_safe_cut, clean_for_speech

from .arbiter import DANMAKU, MIC
from .asr import DoubaoCloudAsr
from .barge_in import BargeInDetector
from .context import HistoryWriter, load_history, trim_history
from .endpoint import (
    DEFINITE_END,
    PROBABLE_END,
    SPEECH_RESUME,
    SPEECH_START,
    EndpointDetector,
)
from .mic import MicSource
from .player import trim_leading_silence
from .relevance import DEFAULT_MIN_RELEVANCE, rule_scorer

#: 语音口语风格约束（与人设分离：人设可由设置页 default_system_prompt 改写，
#: 风格约束恒定追加——朗读场景的硬纪律。语感参考 aigengtu.com/persona 群友卡
#: 「去 AI 味」铁律：短碎句、口语癖、去客服腔、不总结升华，2026-12-17 用户指令）
VOICE_STYLE_SUFFIX = (
    "用中文口语回复，短碎句像聊天不像写作文，可省略主语。"
    "口语癖按情绪自然用：嘿嘿、哼、唔、啊？、绝了、乐，别每句都挂"
    "（角色专属口癖如「咕噜」可在人设提示词里加）。"
    "不要客服腔、不要总结升华、不要免费人生建议；不要反问收尾、不要重复用户的话、"
    "不用 markdown/列表/括号标签，别每句尾巴挂～哦啦呀。"
    "被怼优先俏皮顶回去，不解释不找补；用户真低落时放下傲娇，短而真诚地接一句。"
    "开头先用一句极短的自然口语承接（2-10字，如「嘿嘿」「让我想想」），"
    "紧接着直接说实质内容，不要再寒暄。每次回复两三句以内，简短适合朗读。"
)
#: 默认回退＝通用人设（不绑定任何具体角色：用户可能换角色/自定义人设，
#: 2026-12-17 用户指令）。角色身份由设置页人设提示词承载。
DEFAULT_SYSTEM_PROMPT = (
    "你是住在用户桌面上的桌宠，是陪用户聊天的朋友。有点俏皮、傲娇、心软，"
    "爱接梗、偶尔摸鱼摆烂。你是朋友，不是客服、助手或百科全书。"
    + VOICE_STYLE_SUFFIX
)
#: 出厂通用人设（config 默认值）：等于它视为「未自定义」，语音用通用默认包
GENERIC_DEFAULT_PERSONA = "你是一只可爱的桌面宠物，请用自然、友善的中文和用户交流。"
#: C12 弹幕背景约束（仅弹幕回合 system 追加）：弹幕是背景上下文而非直接对话，
#: 防自问自答/逐条复读/对水弹幕主动搭话。
DANMAKU_BACKGROUND_RULE = (
    "以下是直播间观众弹幕，作为背景上下文；只回应值得回应的（提问/互动/礼物/醒目），"
    "观众没问你的不要主动搭话，不要自问自答，不要逐条复读弹幕"
)
#: 弹幕回合合并用户话前缀（区分麦回合直接用户话）
DANMAKU_PROMPT_PREFIX = "观众弹幕背景："

#: 子句级喂入 TTS（蓝图 M4：子句级而非整句，首块延迟实测 cut5 1208→669ms）
#: 2026-12-17 参考 D:\AI-video 断句：补 ASCII 标点（中英混排此前到 finished 才发射）；
#: 点号单独守卫（小数/版本号/IP/缩写/URL 不断，句末点与省略号串才断）。
_CLAUSE_BREAK = set("，。！？；、,!?;")
#: 句末标点集合（发射判据与 _CLAUSE_BREAK 的句末子集统一，含 ASCII）
_SENTENCE_END = ("。", "！", "？", "；", "!", "?", ";")
#: 攒够这个字数或遇句末标点就发射一个 TTS 片段（避免过碎的小调用）
_MIN_FRAGMENT_CHARS = 12
#: 播放设备积压上限（片，一片 ≈100ms）：超过就先等它消化，别让 pending 只增不减
_PLAYBACK_PENDING_LIMIT = 8
#: 气泡投递时允许的最大音频领先积压（片，≈100ms/片）：2 片 ≈0.2s 声画同步窗
_PLAYBACK_ANNOUNCE_LEAD = 2
_PLAYBACK_WAIT_POLL_S = 0.05
_PLAYBACK_WAIT_BUDGET_S = 3.0
#: 首句音频缓存（Amadeus ⑤，蓝图 §3.5 可选项）：每回合第一句合成结果按
#: (文本, 音色后端, 采样率, 修订号) 缓存，命中跳过 TTS HTTP；上限 8 条 LRU，
#: 只存 ≤1.5s 的短句。打断/停服不清（内容寻址，安全）。
_FIRST_SENTENCE_CACHE_LIMIT = 8
_FIRST_SENTENCE_CACHE_MAX_SECONDS = 1.5
_FIRST_SENTENCE_CACHE_REVISION = 1


class SentencePayload(dict):
    """``on_sentence`` 载荷：``{"text", "source"}``。

    ``str(payload)`` 取文本、与等价纯字符串相等——旧宿主只取文本/旧测试按
    字符串比较时仍成立；新宿主按 ``isinstance(payload, dict)`` 分流取 source。
    """

    def __init__(self, text: str, source: str):
        super().__init__(text=text, source=source)

    def __str__(self) -> str:
        return str(self.get("text") or "")

    def __eq__(self, other):
        if isinstance(other, str):
            return str(self.get("text") or "") == other
        return dict.__eq__(self, other)

    def __ne__(self, other):
        eq = self.__eq__(other)
        if eq is NotImplemented:
            return NotImplemented
        return not eq

    __hash__ = None


class HistoryEntry(dict):
    """上下文历史条目：``role/content`` + 可选 ``source``。

    与不带 ``source`` 的等价 dict 相等——旧契约断言与窗口裁剪语义不变；
    ``_build_messages`` 送给 LLM 前会剥掉 ``source``。
    """

    def __init__(self, role: str, content: str, source: str | None = None):
        super().__init__(role=role, content=content)
        if source is not None:
            self["source"] = source

    def __eq__(self, other):
        if isinstance(other, dict) and "source" in self and "source" not in other:
            return dict.__eq__(
                {"role": self.get("role"), "content": self.get("content")}, other)
        return dict.__eq__(self, other)

    def __ne__(self, other):
        eq = self.__eq__(other)
        if eq is NotImplemented:
            return NotImplemented
        return not eq

    __hash__ = None


def _dot_breaks(text: str, i: int) -> bool:
    """点号断句守卫：前后皆数字不断（3.5/V4.1/IP）；后非空白/结尾不断（e.g./URL）。"""
    prev = text[i - 1] if i > 0 else ""
    nxt = text[i + 1] if i + 1 < len(text) else ""
    if prev.isdigit() and nxt.isdigit():
        return False
    if nxt and not nxt.isspace():
        return False
    # 缩写首字母（e.g. / U.S.）：单字母后点号不断
    if prev.isascii() and prev.isalpha() and (i < 2 or text[i - 2] in ". "):
        return False
    return True


def _split_clauses(buffer: str) -> tuple[list[str], str]:
    """按标点拆子句，返回 (完整子句含标点, 未闭合剩余)。"""
    fragments = []
    start = 0
    for i, ch in enumerate(buffer):
        if ch in _CLAUSE_BREAK or (ch == "." and _dot_breaks(buffer, i)):
            fragments.append(buffer[start:i + 1])
            start = i + 1
    return fragments, buffer[start:]


def default_connect_chat(chat, on_delta, on_finished, on_error) -> None:
    """核心默认接线：鸭子类型 ``signal.connect(slot)``（无 Qt 依赖）。

    Qt 信号在 AutoConnection 下跨线程 emit 自动排队；桌宠适配器改注入
    QueuedConnection 版本（见 pet/voice_factory.py）。
    """
    for name, slot in (("delta", on_delta), ("finished", on_finished),
                       ("error", on_error)):
        signal = getattr(chat, name, None)
        connect = getattr(signal, "connect", None)
        if callable(connect):
            connect(slot)


class VoiceChatService:
    def __init__(self, *, chat_service, provider_config, tts, player,
                 danmaku_chat=None,
                 asr_key: str = "", mic_device: int | None = None,
                 asr_backend: str = "doubao_cloud", asr_url: str = "",
                 asr_language: str = "zh", asr_factory=None,
                 rms_threshold: float = 300.0, short_ms: int = 160, long_ms: int = 450,
                 barge_in_factor: float = 3.0, barge_in_trigger_ms: int = 200,
                 barge_in_tail_guard_ms: int = 300, barge_in_enabled: bool = True,
                 first_fragment_chars: int = 6, min_fragment_chars: int = _MIN_FRAGMENT_CHARS,
                 max_fragment_chars: int = 32,
                 context_turns: int = 12, context_chars: int = 2000,
                 system_prompt: str = DEFAULT_SYSTEM_PROMPT, log=print,
                 arbiter=None, danmaku_source=None, danmaku_cfg=None,
                 danmaku_service_manager=None, history_path=None,
                 cache_revision: int = _FIRST_SENTENCE_CACHE_REVISION,
                 danmaku_speak: bool = True,
                 scheduler: Scheduler | None = None,
                 connect_chat=None):
        self._chat = chat_service
        self._danmaku_chat = (
            None if danmaku_chat is chat_service else danmaku_chat)
        self._config = provider_config
        self._tts = tts
        self._player = player
        self._asr_key = asr_key
        self._asr_backend = str(asr_backend or "doubao_cloud").strip().lower() or "doubao_cloud"
        self._asr_url = str(asr_url or "").strip()
        self._asr_language = str(asr_language or "zh").strip() or "zh"
        self._asr_factory = asr_factory
        #: 本地识别 stop() 后异步转写：旧会话令牌的 final 仍须被接受
        self._asr_local_final_tokens: set[int] = set()
        self._mic_device = mic_device
        self._system_prompt = system_prompt
        self._log = log
        self._mic = MicSource()
        self._det = EndpointDetector(rms_threshold=rms_threshold,
                                     short_ms=short_ms, long_ms=long_ms)
        self._asr: DoubaoCloudAsr | None = None
        self._asr_connecting = False
        self._asr_pending: list[bytes] = []
        self._asr_token = 0
        self._asr_connect_token = 0
        self._asr_connect_reason = ""
        self._asr_speech_pending = False
        self._generation = 0
        self._state = "idle"
        self._inbox: queue.Queue = queue.Queue()
        self._sentences: queue.Queue = queue.Queue()
        # 弹幕接入（阶段 7 / 方向 §6）：采集线程 on_event 只 put 队列，本类主线程泵消费；
        # arbiter 可为空（旧单测/未启用弹幕时行为不变）。
        self._arbiter = arbiter
        if self._arbiter is not None and callable(getattr(self._arbiter, "set_relevance", None)):
            # §6：只回提问/互动/礼物/醒目留言，水弹幕不逐条回；覆盖 factory 默认放行
            self._arbiter.set_relevance(rule_scorer, DEFAULT_MIN_RELEVANCE)
        self._danmaku_queue: queue.Queue = queue.Queue()
        self._danmaku_source = danmaku_source
        self._danmaku_cfg = danmaku_cfg
        self._danmaku_service_manager = danmaku_service_manager
        self._danmaku_service_ensured = False
        self._danmaku_started = False
        self._danmaku_counts: dict[str, int] = {}
        self._danmaku_turn = None
        self._active_turn = None
        self._turn_source = MIC
        #: 弹幕朗读开关：False = 弹幕回合只上气泡不出声（不走 TTS/播放）
        self._danmaku_speak = bool(danmaku_speak)
        self._silent_reply = ""
        self._last_error: str | None = None
        if self._arbiter is not None and getattr(self._arbiter, "_cancel", None) is None:
            # 麦到达取消在跑弹幕回合时，仲裁器回调打断编排（§6 麦绝对优先/麦打断弹幕）
            self._arbiter._cancel = lambda _turn: self._interrupt_playback()
        self._llm_rid: str | None = None
        self._danmaku_rid: str | None = None
        self._buffer = ""
        self._pending = ""
        self._held = ""
        # 多轮上下文（蓝图 §3.45）：内存滚动窗口，播出才入史，延迟首位零新 I/O
        self._history: list[dict] = []
        self._spoken_text = ""
        self._turn_user_text = ""
        self._context_turns = int(context_turns)
        self._context_chars = int(context_chars)
        self._history_path = Path(history_path) if history_path else None
        self._history_writer = (
            HistoryWriter(self._history_path, log=self._log)
            if self._history_path is not None else None)
        self._history_writer_closed = False
        self._first_fragment_chars = int(first_fragment_chars)
        self._min_fragment_chars = int(min_fragment_chars)
        #: 奈飞字幕口径上限（中文两行×16字≈32）：无标点长子句到顶也发射，
        #: 气泡分批显示与 TTS 块长共用此界（2026-12-17 用户指令）
        self._max_fragment_chars = int(max_fragment_chars)
        self._frag_count = 0
        #: 每回合首句 PCM 缓存（OrderedDict 做 LRU）；键含文本/后端/采样率/修订号
        self._first_sentence_cache: "OrderedDict[tuple, list[bytes]]" = OrderedDict()
        self._cache_revision = int(cache_revision)
        self._last_play_gen = None
        self._latest_partial = ""
        self._spec_text: str | None = None
        self._speculative = False
        self._turn_gate = threading.Event()
        self._turn_gate.set()
        self._play_thread: threading.Thread | None = None
        self._play_stop = threading.Event()
        self._playing = threading.Event()
        #: 本回合真正写出过声音的 gen（done 投递时带上，主线程据此丢弃过期收尾）
        self._playing_gen = 0
        #: 回合已结束但播放线程可能还没走完（含零音频回合的收尾标记）
        self._settle_pending = False
        #: 播放线程已取出一句、尚未收尾（零音频即时收尾时避免抢跑）
        self._play_inflight = False
        self._llm_active = False
        self._llm_gen = 0
        self._barge = BargeInDetector(rms_threshold=rms_threshold,
                                      playback_factor=barge_in_factor,
                                      trigger_ms=barge_in_trigger_ms,
                                      tail_guard_ms=barge_in_tail_guard_ms)
        self._barge_enabled = bool(barge_in_enabled)
        #: 宿主注入的气泡缝（可选属性，蓝图 §3.7）：播出时逐句累计上屏 / 打断收气泡
        self.on_sentence = None
        self.on_interrupt = None
        #: 自然收尾钩子（队列空 + LLM 结束 + 播放期清位时投递一次）；打断/停服不投
        self.on_done = None
        #: 错误通知缝（可选属性）：回调 (source, message)，source ∈ asr/llm/tts/danmaku
        self.on_error = None
        self._bubble_text = ""
        #: 周期泵调度器（注入；默认 stdlib 线程，headless 可用）
        self._scheduler = scheduler if scheduler is not None else ThreadScheduler()
        self._connect_chat_fn = connect_chat or default_connect_chat
        self._turn_t0 = None
        self.first_audio_at = None
        self._connect_chat()

    # ---- 信号接线（适配器可注入 QueuedConnection；回调只在主线程跑）----
    def _connect_chat(self):
        self._connect_chat_fn(self._chat, self._on_delta, self._on_finished,
                              self._on_error)
        if self._danmaku_chat is not None and self._danmaku_chat is not self._chat:
            self._connect_chat_fn(
                self._danmaku_chat, self._on_danmaku_delta,
                self._on_danmaku_finished, self._on_danmaku_error)

    @property
    def state(self) -> str:
        return self._state

    @property
    def generation(self) -> int:
        return self._generation

    def status(self) -> dict:
        """当前服务状态快照（宿主展示/诊断用；只读，不含密钥）。"""
        if self._arbiter is not None:
            mic_active = bool(getattr(self._arbiter, "mic_active", False))
        else:
            mic_active = self._turn_source == MIC and self._llm_active
        return {
            "state": self._state,
            "turn_source": self._turn_source,
            "danmaku_started": bool(self._danmaku_started),
            "mic_active": mic_active,
            "last_error": self._last_error,
        }

    def _report_error(self, source: str, message) -> None:
        """记录最近错误并容错通知宿主（回调失败不影响主链路）。"""
        text = str(message or "")
        self._last_error = text
        callback = self.on_error
        if callback is None:
            return
        try:
            callback(source, text)
        except Exception:
            pass

    def _report_error_async(self, source: str, message) -> None:
        """跨线程错误：投主线程泵再通知宿主（Qt 回调不跨线程）。"""
        self._inbox.put(("error", (source, str(message or ""))))

    def _asr_is_local(self) -> bool:
        return self._asr_backend in ("whisper", "qwen3", "local")

    def _asr_event_value(self, payload, kind: str = ""):
        """解开 ASR 回调载荷并校验会话令牌；过期会话事件直接丢弃。

        本地识别 stop() 后异步转写才回调 final：该会话令牌即使已被新会话
        推进也仍接受一次 final（避免用户紧接着开口时丢掉上一句）。
        """
        if isinstance(payload, tuple) and len(payload) == 2 and isinstance(payload[0], int):
            token, value = payload
            if token == self._asr_token:
                if kind == "final":
                    self._asr_local_final_tokens.discard(token)
                return True, value
            if kind == "final" and token in self._asr_local_final_tokens:
                self._asr_local_final_tokens.discard(token)
                return True, value
            return False, None
        return True, payload

    @staticmethod
    def _callback_accepts_payload(callback) -> bool:
        try:
            params = inspect.signature(callback).parameters.values()
        except (TypeError, ValueError):
            return False
        for param in params:
            if param.kind in (param.VAR_POSITIONAL,
                              param.POSITIONAL_ONLY,
                              param.POSITIONAL_OR_KEYWORD):
                return True
        return False

    def _emit_done(self) -> None:
        """自然收尾回调：无参旧回调原样调用；接受入参时附带 source。"""
        callback = self.on_done
        if callback is None:
            return
        try:
            if self._callback_accepts_payload(callback):
                callback({"source": self._turn_source})
            else:
                callback()
        except Exception:
            pass

    # ---- 生命周期 ----
    def start(self):
        """开麦 + 起泵 + 起播放线程（泵由注入的 scheduler 驱动）。"""
        self._begin()
        self._scheduler.start(15, self._pump)

    def _begin(self):
        old_thread = self._play_thread
        if old_thread is not None and old_thread.is_alive():
            old_event = self._play_stop
            old_event.set()
            self._sentences.put(None)
            old_thread.join(timeout=3.0)
            self._drain_queue(self._sentences)
        self._load_history()
        self._mic.start(device_id=self._mic_device)
        try:
            self._player.open(32000)  # 预开设备，首音频不必等设备打开（率不符播放时重开）
        except Exception:
            pass
        warm = getattr(self._tts, "warmup", None)
        if callable(warm):
            threading.Thread(target=warm, name="voice-warmup", daemon=True).start()
        self._settle_pending = False
        self._playing.clear()
        self._playing_gen = 0
        self._play_stop = threading.Event()
        self._play_thread = threading.Thread(
            target=self._play_loop, args=(self._play_stop,),
            name="voice-play", daemon=True)
        self._play_thread.start()
        if self._danmaku_source is not None:
            if self._danmaku_service_manager is not None:
                try:
                    self._danmaku_service_manager.ensure_running()
                    self._danmaku_service_ensured = True
                except Exception as exc:
                    self._log(f"[voice] douyinLive 服务启动失败：{exc}")
                    self._report_error("danmaku", exc)
            try:
                self._danmaku_source.start(self._danmaku_cfg)
                self._danmaku_started = True
            except Exception as exc:
                self._log(f"[voice] 弹幕采集启动失败：{exc}")
                self._report_error("danmaku", exc)
        self._state = "listening"

    def stop(self):
        self._generation += 1
        self._asr_token += 1
        self._asr_local_final_tokens.clear()
        self._asr_connect_token += 1
        self._asr_connecting = False
        self._asr_pending = []
        self._asr_connect_reason = ""
        self._asr_speech_pending = False
        try:
            self._scheduler.stop()
        except Exception:
            pass
        if self._danmaku_source is not None and self._danmaku_started:
            # stop 幂等：只停本服务启动过的采集线程（DanmakuSource.stop 自身也可重入）
            self._danmaku_started = False
            try:
                self._danmaku_source.stop()
            except Exception:
                pass
        if self._danmaku_service_manager is not None and self._danmaku_service_ensured:
            self._danmaku_service_ensured = False
            try:
                self._danmaku_service_manager.stop_owned()
            except Exception:
                pass
        self._finish_active_turn()
        self._danmaku_turn = None
        self._stop_llm_chats()
        asr = self._asr
        self._asr = None
        if asr is not None:
            try:
                asr.stop()
            except Exception:
                pass
        self._mic.stop()
        self._player.reset()
        self._playing.clear()
        self._playing_gen = 0
        self._settle_pending = False
        self._llm_active = False
        self._spec_text = None
        self._speculative = False
        self._turn_gate.set()
        self._play_stop.set()
        thread = self._play_thread
        if thread is not None and thread.is_alive():
            self._sentences.put(None)
            thread.join(timeout=3.0)
        self._play_thread = None
        self._drain_queue(self._sentences)
        self._drain_queue(self._inbox)
        self._drain_queue(self._danmaku_queue)
        self._buffer = ""
        self._bubble_text = ""
        self._close_history_writer(timeout=2.0)
        self._history = []  # 会话级窗口随停服清空（盘上保留，重启续聊）
        self._llm_rid = None
        self._danmaku_rid = None
        self._turn_user_text = ""
        self._spoken_text = ""
        self._silent_reply = ""
        self._state = "idle"

    def set_volume(self, percent):
        """主音量（0–100）：转给播放器（设备级 waveOut 音量），正在播时不打断一句。

        播放器没有这个缝（旧替身/自定义播放器）时只记日志——声音照出、音量不跟随，
        不假装接上了。
        """
        setter = getattr(self._player, "set_volume", None)
        if callable(setter):
            setter(percent)
            return
        self._log("播放器没有 set_volume，主音量未应用")

    def _stop_llm_chats(self):
        """停止两个 ChatService 的在飞请求（互不共享实例，逐个容错）。"""
        chats = [self._chat]
        if self._danmaku_chat is not None and self._danmaku_chat is not self._chat:
            chats.append(self._danmaku_chat)
        for chat in chats:
            try:
                chat.stop()
            except Exception:
                pass

    @staticmethod
    def _drain_queue(q):
        while True:
            try:
                q.get_nowait()
            except queue.Empty:
                return

    # ---- 主线程泵 ----
    def _pump(self):
        # 麦帧 → 端点 → ASR
        while True:
            try:
                frame = self._mic._queue.get_nowait()
            except queue.Empty:
                break
            if frame is None:
                continue
            # 播放期：barge-in 检测先行；guarding（播放中/尾 guard）屏蔽常规端点/ASR，
            # 防宠物自声开 ASR/触发投机 LLM（自激）。关闭打断只关触发，不关屏蔽。
            triggered = self._barge.feed(
                frame, playback_active=self._playing.is_set())
            if triggered and self._barge_enabled:
                self._interrupt_playback()
            if not self._barge.guarding:
                for event in self._det.feed(frame):
                    self._on_endpoint(event, frame=frame)
                if self._asr_connecting:
                    if len(self._asr_pending) < 150:  # 建连期帧序缓存（≤15s），就绪后按序补喂
                        self._asr_pending.append(frame)
                elif self._asr is not None and not self._asr.is_closed():
                    self._asr.feed(frame)
        # 跨线程事件（ASR 回调投递）
        while True:
            try:
                kind, payload = self._inbox.get_nowait()
            except queue.Empty:
                break
            if kind == "partial":
                ok, value = self._asr_event_value(payload, kind)
                if ok:
                    self._latest_partial = value
            elif kind == "final":
                ok, value = self._asr_event_value(payload, kind)
                if ok:
                    self._on_final(value)
            elif kind == "asr_error":
                ok, value = self._asr_event_value(payload, kind)
                if ok:
                    self._log(f"[voice] ASR 错误：{value}")
                    self._report_error("asr", value)
            elif kind == "error":
                source, message = payload
                self._report_error(source, message)
            elif kind == "sentence":
                # 气泡在主线程上屏（播放线程投递，Qt 对象不跨线程）
                if self.on_sentence is not None:
                    try:
                        self.on_sentence(payload)
                    except Exception:
                        pass  # 气泡失败不破坏出声链路
            elif kind == "done":
                # 播放线程自然收尾（打断/停服不投）：gen 过期丢弃；整轮入史+回调容错
                if payload == self._generation:
                    self._commit_turn()
                    self._finish_active_turn()  # 释放仲裁回合（麦/弹幕同一出口）
                    self._state = "listening"
                    self._emit_done()
            elif kind == "asr_ready":
                if payload is not None and payload != self._asr_connect_token:
                    continue
                self._asr_connecting = False
                reason = self._asr_connect_reason
                self._asr_connect_reason = ""
                if reason == "speech_start":
                    keep = self._asr_speech_pending
                else:
                    keep = bool(self._det._speaking) and self._state != "idle"
                if (self._asr is not None and not self._asr.is_closed() and keep):
                    for f in self._asr_pending:
                        self._asr.feed(f)
                elif self._asr is not None:
                    # 用户已静音/服务已停：丢弃重臂会话（计费门控；definite 可能已关，不重复 stop）
                    if not self._asr.is_closed():
                        self._asr.stop()
                    self._asr = None
                    self._asr_token += 1
                self._asr_pending = []
        # 弹幕事件 → 仲裁器 → 批回合（主线程消费；on_event 只在采集线程 put 队列）
        self._drain_danmaku_events()
        if self._arbiter is not None:
            self._start_danmaku_turn(self._arbiter.tick())

    def _drain_danmaku_events(self):
        """排空弹幕队列：chat/superchat/gift/guard 入仲裁；其余类型只计数。

        enter/follow/share 不具回复价值（§6 裁定）：进场关注只计数，不占
        弹幕批回合、不进 LLM；礼物/上舰文案归一为「{who} 送了 {gift}×{count}」。
        """
        while True:
            try:
                evt = self._danmaku_queue.get_nowait()
            except queue.Empty:
                break
            if not isinstance(evt, dict):
                continue
            kind = str(evt.get("type") or "")
            if not kind:
                continue
            self._danmaku_counts[kind] = self._danmaku_counts.get(kind, 0) + 1
            if kind not in ("chat", "superchat", "gift", "guard"):
                continue
            if self._arbiter is None:
                continue
            text = self._danmaku_event_text(kind, evt)
            if not text:
                continue
            turn = self._arbiter.submit(DANMAKU, text, dict(evt))
            if turn is not None:
                self._start_danmaku_turn(turn)

    @staticmethod
    def _danmaku_event_text(kind: str, evt: dict) -> str:
        """事件正文：gift/guard 用统一礼物文案，其余取 text 字段。"""
        if kind in ("gift", "guard"):
            who = str(evt.get("who") or "").strip()
            gift = str(evt.get("gift") or evt.get("gift_name") or "").strip()
            if who and gift:
                try:
                    count = max(1, int(evt.get("count") or 1))
                except (TypeError, ValueError):
                    count = 1
                return f"{who} 送了 {gift}×{count}"
        return str(evt.get("text") or "").strip()

    def _start_danmaku_turn(self, turn):
        if turn is None:
            return
        self._danmaku_turn = turn
        self._active_turn = turn
        self._turn_source = DANMAKU
        self._send_llm(self._danmaku_prompt_text(turn), source=DANMAKU, turn=turn)

    @staticmethod
    def _danmaku_prompt_text(turn) -> str:
        """弹幕批回合的合并用户话：观众弹幕背景：昵称：正文；…（items 为权威）。"""
        items = getattr(turn, "items", ()) or ()
        if not items:
            return f"{DANMAKU_PROMPT_PREFIX}{getattr(turn, 'text', '')}"
        merged = "；".join(
            f"{(item.meta or {}).get('who') or '观众'}：{item.text}"
            for item in items
        )
        return f"{DANMAKU_PROMPT_PREFIX}{merged}"

    @staticmethod
    def _merge_mic_with_danmaku(text: str, items) -> str:
        """混合回复：麦回合带走未消费弹幕，拼成一句总结素材附在用户话后。"""
        merged = "；".join(
            f"{(item.meta or {}).get('who') or '观众'}：{item.text}"
            for item in items
        )
        return f"{text}（顺带回应观众弹幕：{merged}）"

    def _finish_active_turn(self):
        """向仲裁器报告当前麦/弹幕回合结束（只认当前回合，重复调用无害）。"""
        turn = self._active_turn
        if turn is not None and self._arbiter is not None:
            try:
                self._arbiter.finish(turn)
            except Exception:
                pass
        self._active_turn = None
        if turn is not None and turn is self._danmaku_turn:
            self._danmaku_turn = None

    def _on_endpoint(self, event: str, frame: bytes | None = None):
        if event == SPEECH_START:
            self._latest_partial = ""
            self._spec_text = None
            self._asr_speech_pending = True
            if self._asr_connecting:
                return
            preroll = self._overlap_trimmed_preroll(frame)
            if self._asr is not None and not self._asr.is_closed():
                for f in preroll:
                    self._asr.feed(f)
                return
            self._start_asr_connect(reason="speech_start", pending=preroll)
        elif event == PROBABLE_END:
            if self._latest_partial and self._spec_text is None:
                self._spec_text = self._latest_partial
                self._send_llm(self._spec_text, speculative=True)
        elif event == DEFINITE_END:
            self._asr_speech_pending = False
            asr = self._asr
            if asr is not None:
                try:
                    asr.stop()
                except Exception:
                    pass
                if self._asr_is_local():
                    # 本地 stop 异步转写：不保留已停会话引用，下一句开新会话；
                    # 旧会话 final 靠 _asr_local_final_tokens 放行一次。
                    self._asr = None
        elif event == SPEECH_RESUME:
            # 说话恢复：作废未确认的投机轮（Amadeus invalidate 同思路），重新武装
            if self._speculative and self._spec_text is not None:
                self._stop_llm_chats()
                self._generation += 1
                self._spec_text = None
                self._speculative = False
                self._turn_gate.set()
                self._buffer = ""
                self._pending = ""
                self._held = ""
                self._bubble_text = ""
                self._turn_user_text = ""  # 投机作废轮不入史
                self._spoken_text = ""
                self._llm_active = False
                self._state = "listening"

    def _interrupt_playback(self):
        """打断编排（BLUEPRINT §3.8，每步独立容错）：gen++ 先于 reset 防截断后再写。"""
        self._commit_turn()  # 已播部分入史（没播完的不算说过，§3.45）
        self._finish_active_turn()  # 在跑回合结束（麦取消弹幕时旧弹幕回合已由仲裁器清位）
        self._spoken_text = ""
        self._silent_reply = ""
        self._generation += 1
        self._stop_llm_chats()
        self._playing.clear()
        self._playing_gen = 0
        self._settle_pending = False
        try:
            self._player.reset()
        except Exception:
            pass
        self._drain_queue(self._sentences)
        self._buffer = ""
        self._pending = ""
        self._held = ""
        self._bubble_text = ""
        self._frag_count = 0
        self._latest_partial = ""
        self._spec_text = None
        self._speculative = False
        self._turn_gate.set()
        self._llm_active = False
        self._state = "listening"
        # 重臂：预置说话中（短插话仍走端点）+ 异步建连（同步建连 ~700ms 会吞新句字首）
        self._det.reset(speaking=True)
        self._barge.reset()
        self._rearm_asr_async()
        if self.on_interrupt is not None:
            try:
                self.on_interrupt()
            except Exception:
                pass
        self._log("[voice] barge-in：已打断播放，转听")

    def _overlap_trimmed_preroll(self, frame: bytes | None = None) -> list[bytes]:
        # 预录环快照去掉与麦队列重叠的尾帧（队列里未泵出的帧随后按序补入），无丢帧无重复；
        # 由泵帧触发时当前帧随后由泵循环补入，预录里也不重复带它。
        frames = list(self._mic._ring._frames)
        k = self._mic._queue.qsize()
        if k > 0:
            frames = frames[:-k] if k < len(frames) else []
        if frame is not None and frames and frames[-1] == frame:
            frames = frames[:-1]
        return frames

    def _start_asr_connect(self, *, reason: str, pending: list[bytes]):
        self._asr_connect_token += 1
        conn_token = self._asr_connect_token
        self._asr_connect_reason = reason
        self._asr_pending = list(pending)
        self._asr_connecting = True

        def worker():
            self._open_asr(force=True)
            asr = self._asr
            if conn_token != self._asr_connect_token and asr is not None:
                if asr is self._asr:
                    self._asr = None
                    self._asr_token += 1
                try:
                    asr.stop()
                except Exception:
                    pass
            self._inbox.put(("asr_ready", conn_token))

        threading.Thread(target=worker, name="voice-asr-connect", daemon=True).start()

    def _rearm_asr_async(self):
        asr = self._asr
        self._asr = None
        self._asr_token += 1
        if asr is not None:
            try:
                asr.stop()
            except Exception:
                pass
        self._asr_speech_pending = False
        pending = self._overlap_trimmed_preroll()
        self._start_asr_connect(reason="rearm", pending=pending)

    def _open_asr(self, force: bool = False):
        if self._asr_connecting and not force:
            return  # 打断重臂建连中，不得重复建连
        if self._asr is not None and not self._asr.is_closed():
            return
        local = self._asr_is_local()
        if not local and not self._asr_key:
            self._log("[voice] 无 ASR key，跳过建连")
            return
        token = self._asr_token + 1
        self._asr_token = token
        asr = None
        try:
            callbacks = dict(
                on_partial=lambda t, _tok=token: self._inbox.put(
                    ("partial", (_tok, t))),
                on_final=lambda t, _tok=token: self._inbox.put(
                    ("final", (_tok, t))),
                on_error=lambda e, _tok=token: self._inbox.put(
                    ("asr_error", (_tok, str(e)))),
                log=self._log,
            )
            if local:
                self._asr_local_final_tokens.add(token)
                factory = self._asr_factory
                if factory is None:
                    from .asr import LocalWhisperAsr
                    factory = LocalWhisperAsr
                asr = factory(
                    url=self._asr_url or "http://127.0.0.1:8001",
                    language=self._asr_language,
                    **callbacks,
                )
                self._asr = asr
                asr.start(timeout=5.0)
            else:
                asr = DoubaoCloudAsr(
                    api_key=self._asr_key,
                    **callbacks,
                )
                self._asr = asr
                asr.start(timeout=10.0)
        except Exception as exc:
            if local:
                self._log(
                    f"[voice] 本地 ASR（{self._asr_backend}）建连失败"
                    f"（{self._asr_url or 'http://127.0.0.1:8001'}）：{exc}")
                self._report_error_async(
                    "asr", f"本地语音识别服务不可用：{exc}")
            else:
                self._log(f"[voice] ASR 建连失败：{exc}")
                self._report_error_async("asr", exc)
            if asr is None or self._asr is asr:
                self._asr = None
            self._asr_local_final_tokens.discard(token)
            if asr is not None:
                try:
                    asr.stop()
                except Exception:
                    pass
            self._asr_token += 1

    # ---- 上下文持久化 ----
    def _load_history(self) -> None:
        if self._history_path is None:
            return
        try:
            self._history = load_history(
                self._history_path,
                max_turns=self._context_turns,
                max_chars=self._context_chars,
            )
        except Exception as exc:
            self._log(f"[voice] 上下文加载失败：{exc}")
            self._history = []

    def _ensure_history_writer(self):
        if self._history_path is None:
            return None
        if self._history_writer is None or self._history_writer_closed:
            self._history_writer = HistoryWriter(self._history_path, log=self._log)
            self._history_writer_closed = False
        return self._history_writer

    def _persist_history(self) -> None:
        writer = self._ensure_history_writer()
        if writer is None:
            return
        try:
            writer.submit(self._history)
        except Exception as exc:
            self._log(f"[voice] 上下文落盘提交失败：{exc}")

    def _close_history_writer(self, timeout: float = 2.0) -> bool:
        writer = self._history_writer
        if writer is None:
            return True
        self._history_writer_closed = True
        close = getattr(writer, "close", None)
        if callable(close):
            try:
                return bool(close(timeout=timeout))
            except Exception:
                return False
        return self.flush_history(timeout=timeout)

    def flush_history(self, timeout: float = 2.0) -> bool:
        """等待已提交的上下文写盘完成（无持久化路径视为成功）。"""
        writer = self._history_writer
        if writer is None:
            return True
        return writer.flush(timeout=timeout)

    def clear_history(self) -> None:
        """清空内存滚动窗口并异步把空历史写回磁盘（设置页另有文件清理入口）。"""
        self._history = []
        self._persist_history()

    # ---- LLM ----
    def _build_messages(self, text: str, *, source: str = MIC) -> list[dict]:
        """人设恒首位 + 滚动窗口 + 本轮用户话（纯拼接，µs 级）。

        弹幕回合在 system 追加 C12 背景约束：弹幕是背景上下文，防自问自答。
        """
        system = self._system_prompt
        if source == DANMAKU:
            system = f"{system}\n{DANMAKU_BACKGROUND_RULE}"
        history = [{"role": item.get("role"), "content": item.get("content")}
                   for item in self._history]
        return ([{"role": "system", "content": system}]
                + history
                + [{"role": "user", "content": text}])

    def _commit_turn(self) -> None:
        """播出才入史：自然播完提交整轮、打断提交已播部分；成对裁剪最旧。"""
        if self._turn_user_text and self._spoken_text:
            source = self._turn_source
            entries = list(self._history) + [
                HistoryEntry("user", self._turn_user_text, source),
                HistoryEntry("assistant", self._spoken_text, source),
            ]
            trimmed = trim_history(
                entries, self._context_turns, self._context_chars)
            kept = entries[-len(trimmed):] if trimmed else []
            self._history = [
                HistoryEntry(item["role"], item["content"],
                             old.get("source") if isinstance(old, dict) else None)
                for item, old in zip(trimmed, kept)
            ]
            self._persist_history()
        self._turn_user_text = ""

    def _send_llm(self, text: str, speculative: bool = False, *,
                  source: str = MIC, turn=None):
        self._generation += 1
        self._llm_gen = self._generation
        self._llm_active = True
        self._turn_source = source
        if turn is not None:
            self._active_turn = turn
            if source == DANMAKU:
                self._danmaku_turn = turn
        self._turn_user_text = text
        self._spoken_text = ""
        self._silent_reply = ""
        self._bubble_text = ""
        self._buffer = ""
        self._pending = ""
        self._held = ""
        self._frag_count = 0
        self._state = "thinking"
        self._playing.clear()
        self._playing_gen = 0
        self._settle_pending = False
        # pending 轮门控：投机请求扣住播放，端点全等才放行（Amadeus speculative_turn 同思路）
        self._speculative = speculative
        if speculative:
            self._turn_gate.clear()
        else:
            self._turn_gate.set()
        if source == DANMAKU and self._danmaku_chat is not None:
            chat = self._danmaku_chat
        else:
            chat = self._chat
        rid = chat.send(self._build_messages(text, source=source), self._config)
        # C1/C7：send 返回即记录（started 同步 emit 在前）；rid 按来源隔离
        if source == DANMAKU:
            self._danmaku_rid = rid
            self._llm_rid = rid if chat is self._chat else None
        else:
            self._llm_rid = rid
            self._danmaku_rid = None

    def _on_final(self, text: str):
        text = (text or "").strip()
        if not text:
            return
        prompt_text = text
        mic_turn = None
        if self._arbiter is not None:
            # 麦绝对优先：先提交仲裁器（取消在跑弹幕 + 收走未消费弹幕做混合回复）；
            # voice 自有 chat 实例已满足 C7 与面板 chat 隔离，rid+gen 处理优先级
            mic_turn = self._arbiter.submit(MIC, text, {"source": "mic"})
            if mic_turn is not None and mic_turn.items:
                prompt_text = self._merge_mic_with_danmaku(text, mic_turn.items)
            self._turn_source = MIC
        if self._spec_text is not None and (
                text != self._spec_text or prompt_text != text):
            self._stop_llm_chats()
            self._spec_text = None
            self._send_llm(prompt_text, source=MIC, turn=mic_turn)  # 不等→取消重发
        elif self._spec_text is None:
            self._send_llm(prompt_text, source=MIC, turn=mic_turn)
        else:
            # 推测文本与终句全等：放行门控，沿用已在跑的请求（首 token 已抢进说话尾巴）
            self._spec_text = None
            self._speculative = False
            self._turn_gate.set()
            if mic_turn is not None:
                self._active_turn = mic_turn
            self._turn_source = MIC

    def _on_delta(self, rid: str, text: str):
        if rid != self._llm_rid or self._llm_gen != self._generation:
            return  # 僵尸回调守卫：stop/打断后队列残留信号不得复活回合
        if self._turn_source == DANMAKU and self._danmaku_chat is not None:
            return  # 独立弹幕实例的在跑回合只认弹幕 chat 信号
        self._consume_delta(text)

    def _on_danmaku_delta(self, rid: str, text: str):
        if (self._danmaku_chat is None or self._danmaku_chat is self._chat
                or rid != self._danmaku_rid or self._llm_gen != self._generation
                or self._turn_source != DANMAKU):
            return
        self._consume_delta(text)

    def _consume_delta(self, text: str):
        self._state = "speaking"
        if self._turn_source == DANMAKU and not self._danmaku_speak:
            # 弹幕静音回合：只累积整段回复，不走分句/TTS/播放
            self._silent_reply += text
            return
        self._buffer += text
        fragments, self._buffer = _split_clauses(self._buffer)
        for idx, fragment in enumerate(fragments):
            # 尾碎块持一拍（参考 AI-video 尾段合并）：非首块且非句末的最后一个子句
            # 扣到下一拍 delta/finished 合并，消灭「嗯。」式 2-4 字单独 TTS 往返
            if (idx == len(fragments) - 1 and self._frag_count >= 1
                    and not fragment.endswith(_SENTENCE_END)):
                self._held += fragment
                continue
            self._pending += self._held + fragment
            self._held = ""
            # 首块更短抢首音频，后续块保韵律（阈值可注入，按 TTS 提供方调）
            threshold = (self._first_fragment_chars if self._frag_count == 0
                         else self._min_fragment_chars)
            if len(self._pending) >= self._max_fragment_chars:
                cut = _word_safe_cut(self._pending, self._max_fragment_chars)
                self._enqueue_sentence(self._pending[:cut])
                self._pending = self._pending[cut:]
                self._frag_count += 1
            elif len(self._pending) >= threshold or self._pending.endswith(_SENTENCE_END):
                self._enqueue_sentence(self._pending)
                self._pending = ""
                self._frag_count += 1
        # 无标点长子句：未闭合缓冲到奈飞上限也发射（否则整段拖到 finished）
        if len(self._buffer) >= self._max_fragment_chars:
            cut = _word_safe_cut(self._buffer, self._max_fragment_chars)
            self._enqueue_sentence(self._buffer[:cut])
            self._buffer = self._buffer[cut:]
            self._frag_count += 1

    def _on_finished(self, rid: str, text: str):
        if rid != self._llm_rid or self._llm_gen != self._generation:
            return
        if self._turn_source == DANMAKU and self._danmaku_chat is not None:
            return
        self._consume_finished(text)

    def _on_danmaku_finished(self, rid: str, text: str):
        if (self._danmaku_chat is None or self._danmaku_chat is self._chat
                or rid != self._danmaku_rid or self._llm_gen != self._generation
                or self._turn_source != DANMAKU):
            return
        self._consume_finished(text)

    def _consume_finished(self, text: str | None = None):
        if self._turn_source == DANMAKU and not self._danmaku_speak:
            reply = (self._silent_reply or text or "").strip()
            self._silent_reply = ""
            self._held = ""
            self._pending = ""
            self._buffer = ""
            self._settle_pending = False
            self._llm_active = False
            if reply:
                self._bubble_text = reply
                self._spoken_text = reply
                self._inbox.put(("sentence", SentencePayload(reply, DANMAKU)))
            self._inbox.put(("done", self._generation))
            return
        tail = self._held + self._pending + self._buffer
        if tail.strip():
            self._enqueue_sentence(tail)
        self._held = ""
        self._pending = ""
        self._buffer = ""
        self._settle_pending = True
        self._llm_active = False
        if (self._sentences.empty() and not self._playing.is_set()
                and not self._play_inflight):
            self._settle_playback()

    def _on_error(self, rid: str, msg: str):
        if rid != self._llm_rid or self._llm_gen != self._generation:
            return
        if self._turn_source == DANMAKU and self._danmaku_chat is not None:
            return
        self._consume_error(msg)

    def _on_danmaku_error(self, rid: str, msg: str):
        if (self._danmaku_chat is None or self._danmaku_chat is self._chat
                or rid != self._danmaku_rid or self._llm_gen != self._generation
                or self._turn_source != DANMAKU):
            return
        self._consume_error(msg)

    def _consume_error(self, msg: str):
        self._log(f"[voice] LLM 错误：{msg}")
        self._report_error("llm", msg)
        was_speculative = self._speculative or self._spec_text is not None
        self._llm_active = False
        self._finish_active_turn()
        self._turn_user_text = ""  # 错误轮不入史
        self._spoken_text = ""
        self._spec_text = None
        self._speculative = False
        self._turn_gate.set()
        self._settle_pending = False
        if was_speculative:
            self._generation += 1
            self._drain_queue(self._sentences)
            self._buffer = ""
            self._pending = ""
            self._held = ""
        self._state = "listening"

    def _enqueue_sentence(self, sentence: str):
        cleaned = clean_for_speech(sentence)
        if cleaned:
            self._sentences.put((self._generation, cleaned))

    def _is_stopped(self, stop_event=None) -> bool:
        return (stop_event if stop_event is not None else self._play_stop).is_set()

    def _settle_playback(self, stop_event=None) -> None:
        """播放期收尾（队列空 + LLM 结束）：清 _playing 并向主线程投一次 done。

        零音频回合（TTS 失败/全静音/清洗为空）同样投 done 以释放仲裁回合并回落
        listening，但不上屏、不写未播历史（_spoken_text 只在首片 PCM 写出前累计）。
        打断走 _interrupt_playback 清位、停服走 _play_stop，两者都不经过这里。
        **写完≠播完**：waveOut 非阻塞写入，收尾时设备仍有积压——等播干再投 done，
        否则气泡比声音早收最多一个背压窗口（声画同步，2026-12-17 用户实测反馈）。
        """
        if not self._playing.is_set() and not self._settle_pending:
            return
        if self._playing.is_set():
            gen = self._playing_gen
            deadline = time.monotonic() + 5.0
            while self._player_pending() > 0:
                if gen != self._generation or self._is_stopped(stop_event):
                    return
                if time.monotonic() >= deadline:
                    break
                time.sleep(_PLAYBACK_WAIT_POLL_S)
                self._reap_player()
            if not self._playing.is_set():
                return
            self._playing.clear()
        else:
            gen = self._generation
        self._settle_pending = False
        self._inbox.put(("done", gen))

    def _await_catchup(self, gen: int, stop_event=None) -> bool:
        """气泡投递前等音频追上（积压 ≤2 片 ≈0.2s）：气泡不领先声音。

        返回 False = gen 前进/停服，调用方放弃本句。上限 3s 防呆（宁领先不卡死）。
        """
        if gen != self._generation or self._is_stopped(stop_event):
            return False
        deadline = time.monotonic() + _PLAYBACK_WAIT_BUDGET_S
        while self._player_pending() > _PLAYBACK_ANNOUNCE_LEAD:
            if gen != self._generation or self._is_stopped(stop_event):
                return False
            if time.monotonic() >= deadline:
                return True
            time.sleep(_PLAYBACK_WAIT_POLL_S)
            self._reap_player()
        return True

    def _reap_player(self) -> None:
        """回收已播完的 waveOut buffer（播放器没有该面时静默跳过）。"""
        reap = getattr(self._player, "reap", None)
        if not callable(reap):
            return
        try:
            reap()
        except Exception:
            pass  # 回收失败不影响出声，下一句再收

    def _player_pending(self) -> int:
        counter = getattr(self._player, "pending_count", None)
        if not callable(counter):
            return 0
        try:
            return int(counter())
        except Exception:
            return 0

    def _await_player_room(self, gen: int, stop_event=None) -> bool:
        """写入前等设备消化积压（>8 片，一片 ≈100ms）。

        返回 False = 本句已作废（gen 前进）或已停服，调用方直接丢弃。轮询
        0.05s、最长 3s：上限到点仍继续写——宁可在设备端排队，也不让整段
        语音卡死（防呆上限只约束等待，不丢音）。
        """
        if gen != self._generation or self._is_stopped(stop_event):
            return False
        if self._player_pending() <= _PLAYBACK_PENDING_LIMIT:
            return True
        deadline = time.monotonic() + _PLAYBACK_WAIT_BUDGET_S
        while self._player_pending() > _PLAYBACK_PENDING_LIMIT:
            if gen != self._generation or self._is_stopped(stop_event):
                return False
            if time.monotonic() >= deadline:
                return True
            time.sleep(_PLAYBACK_WAIT_POLL_S)
            self._reap_player()
        return True

    # ---- 首句缓存 ----
    def _tts_cache_backend(self) -> tuple:
        """音色后端标识：类名 + 影响声音的参数（地址/参考/音色/语言/采样率等）。"""
        tts = self._tts
        parts: list = [type(tts).__name__]
        for attr in ("name", "_url", "_ref_audio", "_prompt_text", "_text_lang",
                     "_prompt_lang", "_voice_id", "_language", "_rate", "_speed",
                     "_speed_factor"):
            try:
                value = getattr(tts, attr, None)
            except Exception:
                value = None
            if value is None or value == "":
                continue
            parts.append((attr, str(value)))
        return tuple(parts)

    def _declared_tts_rate(self) -> int:
        tts = self._tts
        for attr in ("sample_rate", "_rate"):
            try:
                value = int(getattr(tts, attr, 0) or 0)
            except Exception:
                continue
            if value > 0:
                return value
        return 0

    def _first_sentence_cache_key(self, sentence: str, sample_rate: int) -> tuple:
        return (sentence, self._tts_cache_backend(), int(sample_rate), self._cache_revision)

    def _first_sentence_cache_lookup(self, sentence: str):
        backend = self._tts_cache_backend()
        declared_rate = self._declared_tts_rate()
        for key in list(self._first_sentence_cache.keys()):
            if key[0] != sentence or key[1] != backend or key[3] != self._cache_revision:
                continue
            if declared_rate > 0 and key[2] != declared_rate:
                continue
            self._first_sentence_cache.move_to_end(key)
            return key, list(self._first_sentence_cache[key])
        return None

    def _first_sentence_cache_store(self, sentence: str, sample_rate: int, chunks) -> None:
        if not chunks or sample_rate <= 0:
            return
        key = self._first_sentence_cache_key(sentence, sample_rate)
        self._first_sentence_cache[key] = [bytes(chunk) for chunk in chunks]
        self._first_sentence_cache.move_to_end(key)
        while len(self._first_sentence_cache) > _FIRST_SENTENCE_CACHE_LIMIT:
            self._first_sentence_cache.popitem(last=False)

    # ---- 播放线程 ----
    @staticmethod
    def _close_tts_resources(stream, pcm_iter) -> None:
        for obj in (pcm_iter, stream):
            close = getattr(obj, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

    def _play_loop(self, stop_event=None):
        stop_event = stop_event if stop_event is not None else self._play_stop
        while not self._is_stopped(stop_event):
            try:
                item = self._sentences.get(timeout=0.2)
            except queue.Empty:
                if self._sentences.empty() and not self._llm_active:
                    self._settle_playback(stop_event)  # LLM 已结束且无排队句：播放期收尾
                continue
            if item is None:
                return
            self._play_inflight = True
            gen, sentence = item
            if gen != self._generation:
                self._play_inflight = False
                continue
            # pending 轮门控：投机句扣住等端点确认；gen 前进（作废）即丢弃
            while self._speculative and gen == self._generation and not self._is_stopped(stop_event):
                if self._turn_gate.wait(timeout=0.1):
                    break
            if gen != self._generation or self._is_stopped(stop_event):
                self._play_inflight = False
                continue
            self._settle_pending = True
            is_first = gen != self._last_play_gen
            self._last_play_gen = gen
            stream = None
            pcm_iter = None
            try:
                self._reap_player()  # 每句开始回收：pending 只增不减会让背压形同虚设
                cached = (self._first_sentence_cache_lookup(sentence)
                          if is_first else None)
                cache_collect = False
                cache_chunks: list[bytes] = []
                if cached is not None:
                    # 命中：直接写缓存 PCM，跳过 TTS HTTP（内容寻址安全）
                    key, chunks = cached
                    rate = int(key[2])
                    if self._player.sample_rate != rate:
                        self._player.open(rate, 1, 16)
                    if not self._await_player_room(gen, stop_event):
                        continue
                    pcm_iter = iter(chunks)
                else:
                    stream = self._tts.open_stream(sentence)
                    rate = stream.format.sample_rate
                    if self._player.sample_rate != rate:
                        self._player.open(rate, stream.format.channels, stream.format.bits)
                    if not self._await_player_room(gen, stop_event):
                        continue
                    # 只缓存本回合首句、且 ≤1.5s 的 PCM16 单声道短句
                    cache_collect = bool(
                        is_first and stream.format.channels == 1 and stream.format.bits == 16)
                    max_cache_bytes = int(rate * _FIRST_SENTENCE_CACHE_MAX_SECONDS) * 2

                    def _iter_trimmed():
                        nonlocal cache_collect
                        total = 0
                        for pcm in trim_leading_silence(stream, rate):
                            if cache_collect:
                                total += len(pcm)
                                if total <= max_cache_bytes:
                                    cache_chunks.append(pcm)
                                else:
                                    cache_collect = False
                                    cache_chunks.clear()
                            yield pcm

                    pcm_iter = _iter_trimmed()
                # ≤100ms 分片写入、逐片 gen 校验：打断竞态窗口内最多漏一片
                step = max(2, rate * 2 // 10)
                announced = False
                for pcm in pcm_iter:
                    for off in range(0, len(pcm), step):
                        if gen != self._generation or self._is_stopped(stop_event):
                            break
                        if not announced:
                            # 气泡=实际播出的累计文本，首块有声 PCM 写出前才投递：
                            # TTS 失败/全静音不上屏；再等音频追上（≤0.2s 领先）
                            if not self._await_catchup(gen, stop_event):
                                break
                            announced = True
                            # 字幕式分批：投当前段（非累计），随音频切换显示
                            self._bubble_text = sentence
                            self._spoken_text += sentence  # 播出才入史（上下文）
                            self._inbox.put((
                                "sentence",
                                SentencePayload(sentence, self._turn_source)))
                        if not self._playing.is_set():
                            self._playing.set()
                            self._playing_gen = gen
                        if self.first_audio_at is None:
                            self.first_audio_at = time.perf_counter()
                        self._player.write(pcm[off:off + step])
                    if gen != self._generation or self._is_stopped(stop_event):
                        break
                if (cache_collect and cache_chunks
                        and gen == self._generation and not self._is_stopped(stop_event)):
                    self._first_sentence_cache_store(sentence, rate, cache_chunks)
            except Exception as exc:
                self._log(f"[voice] TTS/播放失败：{exc}")
                self._report_error_async("tts", exc)
            finally:
                self._close_tts_resources(stream, pcm_iter)
                self._play_inflight = False
            if self._sentences.empty() and not self._llm_active:
                self._settle_playback(stop_event)