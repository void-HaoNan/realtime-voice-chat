# -*- coding: utf-8 -*-
"""factory 组装契约 + service 气泡缝（offscreen，密钥/设备边界 mock）。"""
import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from pet import voice_factory as factory
from realtime_voice_chat.service import VoiceChatService
from realtime_voice_chat.tts import DoubaoCloudTts, GptSovitsLocalTts


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


class StubConfig:
    def __init__(self, data=None):
        self.data = data or {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def chat_settings(self):
        from types import SimpleNamespace

        from pet.chat.models import ProviderConfig

        chat = self.data.get("chat") if isinstance(self.data, dict) else None
        prompt = str((chat or {}).get("default_system_prompt") or "") if isinstance(chat, dict) else ""
        return SimpleNamespace(
            active_config=ProviderConfig(
                "openai-main", name="DeepSeek", base_url="https://api.deepseek.com",
                chat_path="/v1/chat/completions", model="deepseek-flash",
                api_key_ref="provider/openai-main", api_key="",
                timeout=60.0, temperature=0.7, max_tokens=512,
            ),
            default_system_prompt=prompt,
        )



@pytest.fixture
def keys(monkeypatch):
    store = {"voice_chat/doubao_key": "asr-key", "provider/openai-main": "llm-key"}
    monkeypatch.setattr(factory.tts_secrets, "get", lambda ref: store.get(ref))
    return store


@pytest.fixture
def fake_player(monkeypatch):
    class P:
        sample_rate = 0

        def open(self, *a, **k):
            pass

        def write(self, pcm):
            pass

        def reset(self):
            pass

    monkeypatch.setattr(factory, "StreamPlayer", P)
    return P



def test_resolve_tts_language_by_backend():
    class Stub:
        def __init__(self, lang):
            self.lang = lang

        def get(self, key, default=None):
            return self.lang if key == "voice_chat_tts_language" else default

    assert factory.resolve_tts_language(
        Stub("zh-cn-x-beijing"), "doubao_cloud") == "zh"
    assert factory.resolve_tts_language(
        Stub("zh-CN-x-beijing"), "gpt_sovits") == "zh"
    assert factory.resolve_tts_language(Stub("yue"), "gpt_sovits") == "zh"
    assert factory.resolve_tts_language(Stub("ja"), "gpt_sovits") == "ja"
    assert factory.resolve_tts_language(Stub("ja"), "doubao_cloud") == "ja"
    assert factory.resolve_tts_language(Stub("ko"), "doubao_cloud") == "zh"
    assert factory.resolve_tts_language(Stub(""), "doubao_cloud") == "zh"

def test_missing_asr_key_raises(qapp, monkeypatch, fake_player):
    monkeypatch.setattr(factory.tts_secrets, "get", lambda ref: None)
    with pytest.raises(factory.VoiceChatUnavailable, match="豆包云密钥"):
        factory.build_voice_chat_service(StubConfig())


def test_missing_llm_key_raises(qapp, monkeypatch, fake_player):
    monkeypatch.setattr(factory.tts_secrets, "get",
                        lambda ref: "k" if ref == "voice_chat/doubao_key" else None)
    with pytest.raises(factory.VoiceChatUnavailable, match="模型 API Key"):
        factory.build_voice_chat_service(StubConfig())


def test_build_cloud_default(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig())
    assert isinstance(svc, VoiceChatService)
    assert isinstance(svc._tts, DoubaoCloudTts)
    assert svc._mic_device is None  # -1/缺省 → 系统默认
    assert svc._asr_key == "asr-key"
    assert svc._asr_backend == "doubao_cloud"


def test_llm_uses_active_chat_provider_key(qapp, monkeypatch, fake_player):
    from types import SimpleNamespace

    from pet.chat.models import ProviderConfig

    class ChatConfig(StubConfig):
        def chat_settings(self):
            return SimpleNamespace(active_config=ProviderConfig(
                "custom", name="Custom", base_url="https://example.test",
                chat_path="/v1/chat", model="my-model",
                api_key_ref="provider/custom", api_key="",
                temperature=0.3, max_tokens=256, verify_ssl=False, timeout=30.0))

        def resolve_api_key(self, provider):
            return "chat-key"

    monkeypatch.setattr(
        factory.tts_secrets, "get",
        lambda ref: "doubao-key" if ref == "voice_chat/doubao_key" else None)
    svc = factory.build_voice_chat_service(ChatConfig())
    cfg = svc._config
    assert cfg.api_key == "chat-key"
    assert cfg.base_url == "https://example.test"
    assert cfg.chat_path == "/v1/chat"
    assert cfg.model == "my-model"
    assert cfg.temperature == 0.3
    assert cfg.max_tokens == 256
    assert cfg.verify_ssl is False


def test_llm_uses_active_chat_provider_defaults(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig())
    cfg = svc._config
    assert cfg.api_key == "llm-key"
    assert cfg.base_url == "https://api.deepseek.com"
    assert cfg.chat_path == "/v1/chat/completions"
    assert cfg.model == "deepseek-flash"


def test_local_asr_build_without_doubao_key(qapp, monkeypatch, fake_player):
    monkeypatch.setattr(
        factory.tts_secrets, "get",
        lambda ref: "llm-key" if ref == "provider/openai-main" else None)
    cfg = StubConfig({
        "voice_chat_asr_backend": "whisper",
        "voice_chat_asr_url": "http://127.0.0.1:9001",
        "voice_chat_asr_language": "en",
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_tts_ref_audio": r"D:\ref.wav",
    })
    svc = factory.build_voice_chat_service(cfg)
    assert svc._asr_backend == "whisper"
    assert svc._asr_url == "http://127.0.0.1:9001"
    assert svc._asr_language == "en"
    assert svc._asr_key == ""


def test_local_asr_with_cloud_tts_still_requires_doubao_key(
        qapp, monkeypatch, fake_player):
    monkeypatch.setattr(
        factory.tts_secrets, "get",
        lambda ref: "llm-key" if ref == "provider/openai-main" else None)
    cfg = StubConfig({"voice_chat_asr_backend": "qwen3"})
    with pytest.raises(factory.VoiceChatUnavailable, match="豆包云密钥"):
        factory.build_voice_chat_service(cfg)


def test_local_sovits_without_ref_audio_fails_fast(qapp, keys, fake_player):
    """本地后端缺参考音频：构建即可见原因，不等到每句 HTTP 400 静默失败。"""
    cfg = StubConfig({"voice_chat_tts_backend": "gpt_sovits"})
    with pytest.raises(factory.VoiceChatUnavailable, match="参考音频"):
        factory.build_voice_chat_service(cfg)


def test_build_local_sovits_and_device(qapp, keys, fake_player):
    cfg = StubConfig({
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_tts_url": "http://127.0.0.1:9880",
        "voice_chat_tts_ref_audio": r"D:\ref.wav",
        "voice_chat_tts_ref_text": "参考文本",
        "voice_chat_input_device": 1,
        "voice_chat_endpoint_short_ms": 200,
        "voice_chat_endpoint_long_ms": 500,
        "voice_chat_endpoint_rms": 400,
        "voice_chat_interrupt_enabled": False,
    })
    svc = factory.build_voice_chat_service(cfg)
    assert isinstance(svc._tts, GptSovitsLocalTts)
    assert svc._mic_device == 1
    assert svc._det._short_ms == 200 and svc._det._long_ms == 500
    assert svc._barge_enabled is False


def test_barge_disabled_masks_endpoint_during_playback(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig({"voice_chat_interrupt_enabled": False}))
    opened = []
    svc._open_asr = lambda force=False: opened.append(force)
    svc._playing.set()
    from tests.test_voice_chat_barge_in import VOICE
    svc._mic._queue.put(VOICE)
    svc._mic._queue.put(VOICE)
    svc._pump()
    assert svc._det._speaking is False  # 关闭打断时播放期端点同样屏蔽（防自声触发）
    assert opened == []


def test_zero_endpoint_settings_are_preserved(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig({
        "voice_chat_endpoint_rms": 0,
        "voice_chat_endpoint_short_ms": 0,
        "voice_chat_endpoint_long_ms": 0,
    }))
    assert svc._det._threshold == 20.0  # 音量阈值下限 20（0 会让静音也锁死说话态）
    assert svc._det._short_ms == 0
    assert svc._det._long_ms == 0


def test_invalid_endpoint_and_device_settings_fall_back(qapp, keys, monkeypatch):
    captured = {}

    class P:
        sample_rate = 0

        def __init__(self, device_id=None):
            captured["device_id"] = device_id

        def open(self, *a, **k):
            pass

        def write(self, pcm):
            pass

        def reset(self):
            pass

    monkeypatch.setattr(factory, "StreamPlayer", P)
    svc = factory.build_voice_chat_service(StubConfig({
        "voice_chat_endpoint_rms": "abc",
        "voice_chat_endpoint_short_ms": "oops",
        "voice_chat_endpoint_long_ms": None,
        "voice_chat_input_device": "mic",
        "voice_chat_output_device": "speaker",
    }))
    assert svc._det._threshold == 300.0
    assert svc._det._short_ms == 160
    assert svc._det._long_ms == 450
    assert svc._mic_device is None
    assert captured["device_id"] == -1


def test_zero_device_ids_are_preserved(qapp, keys, monkeypatch):
    captured = {}

    class P:
        sample_rate = 0

        def __init__(self, device_id=None):
            captured["device_id"] = device_id

        def open(self, *a, **k):
            pass

        def write(self, pcm):
            pass

        def reset(self):
            pass

    monkeypatch.setattr(factory, "StreamPlayer", P)
    svc = factory.build_voice_chat_service(StubConfig({
        "voice_chat_input_device": 0,
        "voice_chat_output_device": 0,
    }))
    assert svc._mic_device == 0
    assert captured["device_id"] == 0


class FakeTts:
    def open_stream(self, text, plan=None):
        from realtime_voice_chat.tts import StreamFormat, TtsStream
        return TtsStream(StreamFormat(32000), [b"\x00\x01" * 1600])


class FakeChat(QObject):
    delta = Signal(str, str)
    finished = Signal(str, str)
    error = Signal(str, str)

    def __init__(self):
        super().__init__()
        self._n = 0
        self.stops = 0

    def send(self, messages, config, request_id=None):
        self._n += 1
        return f"rid{self._n}"

    def stop(self):
        self.stops += 1


def _run_play(svc, qapp, predicate, timeout=3.0):
    import threading
    import time
    svc._play_stop.clear()
    t = threading.Thread(target=svc._play_loop, daemon=True)
    t.start()
    t0 = time.perf_counter()
    while not predicate() and time.perf_counter() - t0 < timeout:
        svc._pump()
        qapp.processEvents()
        time.sleep(0.005)
    svc._play_stop.set()
    svc._sentences.put(None)
    t.join(3.0)


def test_bubble_announced_per_segment_in_playback_order(qapp, keys, fake_player):
    """字幕式分批显示（2026-12-17 用户指令）：气泡=当前播出的那段，随音频切换，
    不是入队即显、也不是累计全文。"""
    svc = factory.build_voice_chat_service(StubConfig())
    svc._tts = FakeTts()
    seen = []
    svc.on_sentence = seen.append
    gen = svc.generation
    svc._sentences.put((gen, "第一句。"))
    svc._sentences.put((gen, "第二句。"))
    _run_play(svc, qapp, lambda: len(seen) >= 2)
    assert seen == ["第一句。", "第二句。"]


def test_bubble_not_announced_at_enqueue(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig())
    seen = []
    svc.on_sentence = seen.append
    svc._enqueue_sentence("你好。")
    svc._pump()
    assert seen == []  # 入队不显：投机句可能被作废，播出才显


def test_speculative_bubble_held_until_confirm(qapp, keys, fake_player):
    import threading
    import time
    svc = factory.build_voice_chat_service(StubConfig())
    svc._tts = FakeTts()
    svc._chat = FakeChat()
    seen = []
    svc.on_sentence = seen.append
    svc._latest_partial = "你好"
    svc._on_endpoint("probable_end")
    rid = svc._llm_rid
    svc._on_delta(rid, "你好呀。")
    svc._play_stop.clear()
    t = threading.Thread(target=svc._play_loop, daemon=True)
    t.start()
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < 0.3:
        svc._pump()
        qapp.processEvents()
        time.sleep(0.005)
    assert seen == []  # 投机未确认：扣住不显
    svc._on_final("你好")  # 全等放行
    t0 = time.perf_counter()
    while not seen and time.perf_counter() - t0 < 3.0:
        svc._pump()
        qapp.processEvents()
        time.sleep(0.005)
    assert seen == ["你好呀。"]
    svc._play_stop.set()
    svc._sentences.put(None)
    t.join(3.0)


def test_bubble_resets_on_new_turn(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig())
    svc._chat = FakeChat()  # 真 ChatService.send 会起 QThread worker，GC 时炸进程
    svc._bubble_text = "旧回合。"
    svc._on_final("新问题")
    assert svc._bubble_text == ""


def test_on_sentence_exception_does_not_break(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig())

    def boom(text):
        raise RuntimeError("气泡炸了")

    svc._tts = FakeTts()
    svc.on_sentence = boom
    gen = svc.generation
    svc._sentences.put((gen, "你好。"))
    _run_play(svc, qapp, lambda: svc._sentences.empty(), timeout=1.0)
    # 气泡回调炸了不影响出声链路：句已被播放线程消费
    assert svc._sentences.empty()


def test_on_interrupt_seam_called(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig())
    svc._rearm_asr_async = lambda: None  # 不打真 ASR 网络
    hits = []
    svc.on_interrupt = lambda: hits.append(1)
    svc._interrupt_playback()
    assert hits == [1]


def test_custom_persona_flows_to_voice_with_style(qapp, keys, fake_player):
    """人设入口接线：设置页人设提示词自定义后，语音 system prompt 跟随 + 风格约束。"""
    cfg = StubConfig({"chat": {"default_system_prompt": "你是傲娇的猫娘小咪"}})
    svc = factory.build_voice_chat_service(cfg)
    assert svc._system_prompt.startswith("你是傲娇的猫娘小咪")
    assert "两三句以内" in svc._system_prompt  # 语音风格约束恒定追加


def test_generic_persona_uses_default_pack(qapp, keys, fake_player):
    from realtime_voice_chat.service import DEFAULT_SYSTEM_PROMPT, GENERIC_DEFAULT_PERSONA
    for persona in ("", GENERIC_DEFAULT_PERSONA):
        svc = factory.build_voice_chat_service(StubConfig({"chat": {"default_system_prompt": persona}}))
        assert svc._system_prompt == DEFAULT_SYSTEM_PROMPT


def test_factory_applies_pet_volume_including_zero(qapp, keys, monkeypatch):
    volumes = []

    class P:
        sample_rate = 0

        def __init__(self, device_id=None):
            pass

        def open(self, *a, **k):
            pass

        def write(self, pcm):
            pass

        def reset(self):
            pass

        def set_volume(self, value):
            volumes.append(value)

    monkeypatch.setattr(factory, "StreamPlayer", P)
    factory.build_voice_chat_service(StubConfig({"pet_volume": 0}))
    assert volumes == [0]


# ---------------------------------------------------------------- 通用仲裁/单 chat


def test_factory_builds_single_chat_arbiter_and_history_path(
        qapp, keys, fake_player, tmp_path):
    from realtime_voice_chat.arbiter import TurnArbiter
    from realtime_voice_chat.context import CONTEXT_FILE_NAME

    cfg = StubConfig()
    cfg.dir = tmp_path
    svc = factory.build_voice_chat_service(cfg)

    assert isinstance(svc._arbiter, TurnArbiter)
    assert svc._chat.broadcast_finished is False
    assert svc._history_path == tmp_path / CONTEXT_FILE_NAME
    assert callable(svc.submit_external)


@pytest.mark.parametrize("backend,expected", [
    ("whisper", "http://127.0.0.1:8001"),
    ("qwen3", "http://127.0.0.1:8002"),
])
def test_resolve_asr_url_defaults_follow_backend(backend, expected):
    assert factory.default_local_asr_url(backend) == expected
    assert factory.resolve_asr_url(StubConfig({}), backend) == expected
    assert factory.resolve_asr_url(
        StubConfig({"voice_chat_asr_url": "http://127.0.0.1:9999"}), backend
    ) == "http://127.0.0.1:9999"


def test_voice_uses_shared_sibling_provider_key(qapp, monkeypatch, fake_player):
    """当前 Provider 空 Key 时，语音对话与聊天窗一样复用同端点其它 Provider 的 Key。"""
    from pet.chat.models import ChatSettings

    keys = {"provider/openai-main": "sk-shared"}

    class SharedConfig:
        def __init__(self):
            self._settings = ChatSettings.from_dict({
                "active_provider": "api-2",
                "providers": {
                    "openai-main": {
                        "name": "DeepSeek",
                        "base_url": "https://api.deepseek.com",
                        "chat_path": "/v1/chat/completions",
                        "model": "deepseek-v4-flash",
                        "api_key_ref": "provider/openai-main",
                    },
                    "api-2": {
                        "name": "DeepSeek 副本",
                        "base_url": "https://api.deepseek.com",
                        "chat_path": "/v1/chat/completions",
                        "model": "deepseek-v4-flash",
                        "api_key_ref": "provider/api-2",
                    },
                },
            })

        def chat_settings(self):
            return self._settings

        def resolve_api_key(self, provider):
            return keys.get(getattr(provider, "api_key_ref", ""), "")

        def get(self, key, default=None):
            return default

    monkeypatch.setattr(
        factory.tts_secrets, "get",
        lambda ref: "doubao-key" if ref == "voice_chat/doubao_key" else "")
    svc = factory.build_voice_chat_service(SharedConfig())
    assert svc._config.provider_id == "api-2"
    assert svc._config.api_key == "sk-shared"


def test_voice_persona_uses_character_manifest_priority(tmp_path, monkeypatch, qapp, fake_player, keys):
    """语音对话人设与聊天窗同源：角色 manifest 人设优先于全局人设。"""
    journal = tmp_path / "characters" / "shenshen"
    journal.mkdir(parents=True)
    (journal / "manifest.json").write_text(
        '{"chat": {"system_prompt": "角色卡人设：蓝鲸女仆"}}', encoding="utf-8")
    from pet.chat import ai_context

    monkeypatch.setattr(ai_context, "characters_root", lambda: tmp_path / "characters")
    cfg = StubConfig({"chat": {"default_system_prompt": "全局人设"}})
    svc = factory.build_voice_chat_service(cfg)
    assert svc._system_prompt.startswith("角色卡人设：蓝鲸女仆")
    assert "两三句以内" in svc._system_prompt


# ---------------------------------------------------------------- HTTP 预热接线


def test_factory_warmups_chat_provider_in_background(
        qapp, keys, fake_player, monkeypatch):
    """build 返回前不阻塞：chat 的 provider.warmup 在后台线程异步调用。"""
    import threading

    from pet.chat.providers import OpenAICompatibleProvider

    calls = []
    done = threading.Event()

    def fake_warmup(self, config, *, timeout=None):
        calls.append((self, config, threading.current_thread().name))
        done.set()
        return True

    monkeypatch.setattr(OpenAICompatibleProvider, "warmup", fake_warmup, raising=False)
    svc = factory.build_voice_chat_service(StubConfig())
    assert done.wait(3.0), "warmup 应在后台线程被 chat 的 provider 调用"
    assert len(calls) == 1
    assert calls[0][0] is svc._chat.provider
    assert calls[0][1] is svc._config
    assert calls[0][2] == "voice-http-warmup"


def test_factory_without_provider_warmup_still_builds(qapp, keys, fake_player, monkeypatch):
    """provider 没有 warmup（或预热抛错）不影响服务构建。"""
    from pet.chat.providers import OpenAICompatibleProvider

    monkeypatch.delattr(OpenAICompatibleProvider, "warmup", raising=False)
    svc = factory.build_voice_chat_service(StubConfig())
    assert isinstance(svc, VoiceChatService)

    def boom(self, config, *, timeout=None):
        raise RuntimeError("warmup 炸了")

    monkeypatch.setattr(OpenAICompatibleProvider, "warmup", boom, raising=False)
    svc2 = factory.build_voice_chat_service(StubConfig())
    assert isinstance(svc2, VoiceChatService)
