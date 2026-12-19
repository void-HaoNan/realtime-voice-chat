# -*- coding: utf-8 -*-
"""语音对话 LLM provider 透传深度思考设置（thinking / reasoning_effort）。"""

from types import SimpleNamespace

import pytest

from pet import voice_factory as factory
from pet.chat.models import ProviderConfig


class _Secrets:
    def __init__(self, data=None):
        self.data = dict(data or {})

    def get(self, ref):
        return self.data.get(ref)


class _ChatConfig:
    def __init__(self, provider, key="chat-key"):
        self._provider = provider
        self._key = key

    def chat_settings(self):
        return SimpleNamespace(active_config=self._provider)

    def resolve_api_key(self, provider):
        return self._key


class _LegacyConfig:
    def get(self, key, default=None):
        return default


def _active_provider(**overrides):
    kwargs = {
        "provider_id": "custom",
        "name": "Custom",
        "base_url": "https://example.test",
        "chat_path": "/v1/chat",
        "model": "my-model",
        "api_key_ref": "provider/custom",
        "temperature": 0.3,
        "max_tokens": 256,
    }
    kwargs.update(overrides)
    return ProviderConfig(**kwargs)


def test_active_provider_thinking_enabled_and_effort_max_copied():
    provider = _active_provider(thinking="enabled", reasoning_effort="max")
    result = factory.resolve_llm_provider(_ChatConfig(provider))
    assert result.thinking == "enabled"
    assert result.reasoning_effort == "max"
    assert result.api_key == "chat-key"
    assert result.model == "my-model"


def test_active_provider_thinking_disabled_and_effort_low_copied():
    provider = _active_provider(thinking="disabled", reasoning_effort="low")
    result = factory.resolve_llm_provider(_ChatConfig(provider))
    assert result.thinking == "disabled"
    assert result.reasoning_effort == "low"


def test_active_provider_thinking_auto_and_effort_high_copied():
    provider = _active_provider(thinking="auto", reasoning_effort="high")
    result = factory.resolve_llm_provider(_ChatConfig(provider))
    assert result.thinking == "auto"
    assert result.reasoning_effort == "high"


def test_active_provider_missing_thinking_attrs_uses_defaults():
    provider = SimpleNamespace(
        provider_id="legacy-obj", name="Legacy", base_url="", chat_path="",
        model="m", api_key_ref="provider/legacy-obj", api_key="k",
        timeout=60.0, temperature=0.7, max_tokens=512, verify_ssl=True)
    result = factory.resolve_llm_provider(_ChatConfig(provider))
    assert result.thinking == "auto"
    assert result.reasoning_effort == "high"


def test_active_provider_invalid_thinking_values_normalized():
    provider = _active_provider(thinking="BOGUS", reasoning_effort="ultra")
    result = factory.resolve_llm_provider(_ChatConfig(provider))
    assert result.thinking == "auto"
    assert result.reasoning_effort == "high"


def test_legacy_provider_keeps_default_thinking_and_effort():
    secrets = _Secrets({"voice_chat/llm_key": "llm-key"})
    result = factory.resolve_llm_provider(_LegacyConfig(), secrets=secrets)
    assert result.model == "deepseek-flash"
    assert result.thinking == "auto"
    assert result.reasoning_effort == "high"


def test_missing_key_still_raises():
    secrets = _Secrets()
    with pytest.raises(factory.VoiceChatUnavailable, match="模型 API Key"):
        factory.resolve_llm_provider(_LegacyConfig(), secrets=secrets)


pytestmark = pytest.mark.core
