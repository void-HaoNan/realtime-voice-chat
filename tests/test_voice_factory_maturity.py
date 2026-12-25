# -*- coding: utf-8 -*-
"""语音工厂成熟度回归（B 工作流）。

覆盖：
- resolve_llm_provider 带上 ChatSettings.web_search；build_voice_chat_service 组装语音
  服务时剥离联网、auto 思考对 DeepSeek 兼容端点降为 disabled（首句延迟兜底）；
- resolve_tts_backend 区分「没动过后端」与「显式选豆包云」；
- context_turns / context_chars / language 下发，端点参数护栏（rms ≥ 20、long ≥ short）；
- GPT-SoVITS 权重同步：/set_gpt_weights & /set_sovits_weights、同组合只调一次、
  失败可重试、WeightSyncedTts 透明代理与构造接线。
"""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from pet import voice_factory as factory
from pet.chat.models import ChatSettings, ProviderConfig, WebSearchSettings
from pet.config import Config


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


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


class StubConfig:
    def __init__(self, data=None):
        self.data = data or {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def chat_settings(self):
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
            web_search=WebSearchSettings(enabled=True, engine="tavily", api_key_ref="websearch/api"),
        )


def test_resolve_llm_provider_carries_web_search_settings(qapp, keys):
    provider = factory.resolve_llm_provider(
        StubConfig({"chat": {"default_system_prompt": "hi"}}))
    assert provider.api_key == "llm-key"
    assert provider.web_search is not None
    assert provider.web_search.enabled is True
    assert provider.web_search.engine == "tavily"


def test_resolve_llm_provider_without_web_search_attribute_still_works(qapp, keys):
    class Minimal(StubConfig):
        def chat_settings(self):
            return SimpleNamespace(active_config=ProviderConfig(
                "openai-main", api_key_ref="provider/openai-main"))

    provider = factory.resolve_llm_provider(Minimal())
    assert provider.api_key == "llm-key"
    assert provider.web_search is None


def test_resolve_tts_backend_respects_explicit_doubao_cloud_choice(qapp):
    cfg = StubConfig({
        "voice_chat_tts_backend": "doubao_cloud",
        "voice_chat_tts_backend_explicit": True,
        "voice_chat_hw_local_recommended": True,
        "voice_chat_tts_ref_audio": r"D:\ref.wav",
    })
    assert factory.resolve_tts_backend(cfg) == "doubao_cloud"


def test_resolve_tts_backend_auto_switches_when_never_chosen(qapp):
    cfg = StubConfig({
        "voice_chat_tts_backend": "doubao_cloud",
        "voice_chat_hw_local_recommended": True,
        "voice_chat_tts_ref_audio": r"D:\ref.wav",
    })
    assert factory.resolve_tts_backend(cfg, log=lambda *_: None) == "gpt_sovits"


def test_resolve_tts_backend_auto_switch_needs_ref_audio(qapp):
    cfg = StubConfig({
        "voice_chat_tts_backend": "doubao_cloud",
        "voice_chat_hw_local_recommended": True,
    })
    logs = []
    assert factory.resolve_tts_backend(cfg, log=logs.append) == "doubao_cloud"
    assert logs


def test_config_set_marks_tts_backend_explicit(tmp_path):
    cfg = Config(base=tmp_path)
    assert cfg.get("voice_chat_tts_backend_explicit") is False
    cfg.set("voice_chat_tts_backend", "doubao_cloud")
    assert cfg.get("voice_chat_tts_backend_explicit") is True
    assert cfg.save() is True
    reloaded = Config(base=tmp_path)
    assert reloaded.get("voice_chat_tts_backend_explicit") is True


def test_factory_passes_context_language_and_endpoint_guards(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig({
        "voice_chat_context_turns": 24,
        "voice_chat_context_chars": 8000,
        "voice_chat_tts_language": "en",
        "voice_chat_endpoint_rms": 0,
        "voice_chat_endpoint_short_ms": 600,
        "voice_chat_endpoint_long_ms": 100,
    }))
    assert svc._context_turns == 24
    assert svc._context_chars == 8000
    assert svc._language == "en"
    assert svc._det._threshold == 20.0
    assert svc._det._short_ms == 600
    assert svc._det._long_ms == 600, "长停顿不得短于短停顿"


def test_factory_clamps_invalid_context_windows(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig({
        "voice_chat_context_turns": 999,
        "voice_chat_context_chars": 5,
    }))
    assert svc._context_turns == 60
    assert svc._context_chars == 1000


def test_factory_injects_unified_scene_card_into_voice_contract(qapp, keys, fake_player):
    """统一场景卡（AI 与对话 → 场景）：开启场景扮演时语音与聊天共用同一张卡。"""
    svc = factory.build_voice_chat_service(StubConfig({
        "roleplay_enabled": True,
        "roleplay_scene": "雨夜便利店",
        "roleplay_cast": "店员阿澈：擦杯子",
    }))
    assert "【场景卡】" in svc._scene_contract
    assert "场景：雨夜便利店" in svc._scene_contract
    assert "店员阿澈：擦杯子" in svc._scene_contract
    assert "最重要的一条" in svc._scene_contract


def test_factory_skips_scene_card_when_roleplay_disabled(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig({
        "roleplay_enabled": False,
        "roleplay_scene": "雨夜便利店",
        "roleplay_cast": "店员阿澈：擦杯子",
    }))
    assert "【场景卡】" not in svc._scene_contract
    assert "雨夜便利店" not in svc._scene_contract


def test_factory_legacy_voice_scene_prompt_only_used_without_scene_card(qapp, keys, fake_player):
    """旧版 voice_chat_scene_prompt 兼容：只在没有统一场景卡时回退生效。"""
    legacy_only = factory.build_voice_chat_service(StubConfig({
        "voice_chat_scene_prompt": "只按我的旧自定义场景规则处理。",
    }))
    assert "只按我的旧自定义场景规则处理。" in legacy_only._scene_contract
    assert "最重要的一条" not in legacy_only._scene_contract

    with_card = factory.build_voice_chat_service(StubConfig({
        "roleplay_enabled": True,
        "roleplay_scene": "雨夜便利店",
        "voice_chat_scene_prompt": "只按我的旧自定义场景规则处理。",
    }))
    assert "【场景卡】" in with_card._scene_contract
    assert "只按我的旧自定义场景规则处理。" not in with_card._scene_contract
    assert "最重要的一条" in with_card._scene_contract


def test_weights_sync_calls_global_endpoints_once_per_combination(monkeypatch):
    from pet.tts import weights_sync

    weights_sync.reset_weight_sync_cache()
    calls = []

    class Resp:
        def read(self, n=4096):
            return b"ok"
        def close(self):
            pass

    def fake_opener(req, timeout):
        calls.append((req.full_url, timeout))
        return Resp()

    assert weights_sync.sync_gpt_sovits_weights(
        "http://127.0.0.1:9880", r"D:\gpt.ckpt", r"D:\sovits.pth",
        timeout=5.0, opener=fake_opener) is True
    assert len(calls) == 2
    urls = [url for url, _ in calls]
    assert any("/set_gpt_weights?" in u and "gpt.ckpt" in u for u in urls)
    assert any("/set_sovits_weights?" in u and "sovits.pth" in u for u in urls)
    assert all(timeout == 5.0 for _, timeout in calls)

    # 同组合第二次走缓存，不再发请求
    assert weights_sync.sync_gpt_sovits_weights(
        "http://127.0.0.1:9880", r"D:\gpt.ckpt", r"D:\sovits.pth",
        timeout=5.0, opener=fake_opener) is True
    assert len(calls) == 2

    # 换权重 → 重新同步
    assert weights_sync.sync_gpt_sovits_weights(
        "http://127.0.0.1:9880", r"D:\gpt2.ckpt", r"D:\sovits.pth",
        timeout=5.0, opener=fake_opener) is True
    assert len(calls) == 4
    weights_sync.reset_weight_sync_cache()


def test_weights_sync_failure_does_not_raise_and_allows_retry(monkeypatch):
    from pet.tts import weights_sync

    weights_sync.reset_weight_sync_cache()
    attempts = []

    def failing_opener(req, timeout):
        attempts.append(req.full_url)
        raise OSError("offline")

    logs = []
    assert weights_sync.sync_gpt_sovits_weights(
        "http://127.0.0.1:9880", "g.ckpt", "", opener=failing_opener, log_fn=logs.append) is False
    assert logs
    # 失败不缓存：下一次还会尝试
    assert weights_sync.sync_gpt_sovits_weights(
        "http://127.0.0.1:9880", "g.ckpt", "", opener=failing_opener, log_fn=logs.append) is False
    assert len(attempts) == 2
    weights_sync.reset_weight_sync_cache()


def test_weight_synced_tts_proxy_delegates_and_triggers_once(monkeypatch):
    from pet.tts import weights_sync

    weights_sync.reset_weight_sync_cache()
    started = threading.Event()
    sync_calls = []

    def fake_sync(url, gpt_path="", sovits_path="", *, timeout=5.0, opener=None, log_fn=None):
        sync_calls.append((url, gpt_path, sovits_path))
        started.set()
        return True

    monkeypatch.setattr(weights_sync, "sync_gpt_sovits_weights", fake_sync)

    class Inner:
        name = "GPT-SoVITS（本地）"

        def __init__(self):
            self.calls = []

        def open_stream(self, text, plan=None):
            self.calls.append((text, plan))
            return "stream"

    inner = Inner()
    proxy = weights_sync.WeightSyncedTts(
        inner, url="http://127.0.0.1:9880", gpt_path="g.ckpt", sovits_path="s.pth")
    assert proxy.name == "GPT-SoVITS（本地）"
    assert proxy.open_stream("你好") == "stream"
    assert proxy.open_stream("再见") == "stream"
    assert started.wait(2.0)
    assert len(sync_calls) == 1
    assert inner.calls == [("你好", None), ("再见", None)]


def test_factory_wraps_local_tts_with_weight_sync_when_paths_configured(qapp, keys, fake_player, monkeypatch):
    from pet.tts import weights_sync

    weights_sync.reset_weight_sync_cache()
    calls = []
    monkeypatch.setattr(
        weights_sync, "sync_gpt_sovits_weights",
        lambda url, gpt_path="", sovits_path="", **k: calls.append((url, gpt_path, sovits_path)) or True)
    svc = factory.build_voice_chat_service(StubConfig({
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_tts_url": "http://127.0.0.1:9880",
        "voice_chat_tts_ref_audio": r"D:\ref.wav",
        "voice_chat_tts_model_gpt": r"D:\g.ckpt",
        "voice_chat_tts_model_sovits": r"D:\s.pth",
    }))
    assert isinstance(svc._tts, weights_sync.WeightSyncedTts)
    assert svc._tts.name == "GPT-SoVITS（本地）"
    deadline = __import__("time").time() + 2.0
    while not calls and __import__("time").time() < deadline:
        __import__("time").sleep(0.01)
    assert calls == [("http://127.0.0.1:9880", r"D:\g.ckpt", r"D:\s.pth")]
    weights_sync.reset_weight_sync_cache()


def test_resolve_wake_names_uses_only_current_character_alias():
    class AliasConfig(StubConfig):
        def character_display_name(self, char_id):
            return {"cat": "橘猫", "dog": "小柴"}.get(char_id, char_id)

    cfg = AliasConfig({
        "character": "cat",
        "voice_chat_wake_word": "阿橘",
        "character_aliases": {"cat": "橘猫", "dog": "小柴"},
    })
    names = factory.resolve_wake_names(cfg)
    assert "阿橘" in names
    assert "橘猫" in names
    assert "小柴" not in names


def test_apply_voice_latency_defaults_strips_web_search_and_disables_auto_thinking():
    provider = ProviderConfig(
        "custom", name="Proxy", base_url="https://zhugeai.cn/v1",
        chat_path="/v1/chat/completions", model="deepseek-v4.1-flash",
        api_key_ref="provider/custom", api_key="k", thinking="auto",
        reasoning_effort="high")
    provider.web_search = WebSearchSettings(
        enabled=True, engine="baidu", api_key_ref="websearch/api")
    logs = []
    out = factory._apply_voice_latency_defaults(provider, log=logs.append)
    assert out is provider
    assert provider.web_search is None
    assert provider.thinking == "disabled"
    assert any("联网" in line for line in logs)
    assert any("深度思考" in line for line in logs)


def test_apply_voice_latency_defaults_respects_explicit_thinking_and_non_deepseek():
    explicit = ProviderConfig(
        "custom", base_url="https://zhugeai.cn/v1", model="deepseek-v4.1-flash",
        api_key="k", thinking="enabled")
    factory._apply_voice_latency_defaults(explicit, log=lambda *_: None)
    assert explicit.thinking == "enabled"

    other = ProviderConfig(
        "custom", base_url="https://api.openai.com/v1", model="gpt-4o-mini",
        api_key="k", thinking="auto")
    factory._apply_voice_latency_defaults(other, log=lambda *_: None)
    assert other.thinking == "auto"


def test_build_voice_chat_service_drops_chat_web_search_and_auto_thinking(
        qapp, monkeypatch, fake_player):
    class ChatConfig(StubConfig):
        def chat_settings(self):
            return SimpleNamespace(
                active_config=ProviderConfig(
                    "custom", name="Proxy", base_url="https://zhugeai.cn/v1",
                    chat_path="/v1/chat/completions", model="deepseek-v4.1-flash",
                    api_key_ref="provider/openai-main", api_key="",
                    timeout=60.0, temperature=0.7, max_tokens=2048,
                    thinking="auto", reasoning_effort="high"),
                default_system_prompt="",
                web_search=WebSearchSettings(
                    enabled=True, engine="baidu", api_key_ref="websearch/api"),
            )

    monkeypatch.setattr(
        factory.tts_secrets, "get",
        lambda ref: {"voice_chat/doubao_key": "asr-key",
                     "provider/openai-main": "llm-key"}.get(ref))
    svc = factory.build_voice_chat_service(ChatConfig())
    assert svc._config.web_search is None
    assert svc._config.thinking == "disabled"
