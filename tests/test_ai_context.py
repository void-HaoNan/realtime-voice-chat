# -*- coding: utf-8 -*-
"""统一 AI 上下文：一个 API + 一个人设（纯逻辑，无 Qt）。"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from pet.chat import ai_context as ctx_mod
from pet.chat.models import ChatSettings, ProviderConfig

pytestmark = pytest.mark.core


class FakeConfig:
    def __init__(self, settings, keys=None, *, data=None):
        self._settings = settings
        self._keys = dict(keys or {})
        self._data = dict(data or {})

    def chat_settings(self):
        return self._settings

    def resolve_api_key(self, provider):
        ref = str(getattr(provider, "api_key_ref", "") or "")
        return self._keys.get(ref, "") or str(getattr(provider, "api_key", "") or "")

    def get(self, key, default=None):
        return self._data.get(key, default)


def _settings(active="api-2", *, other_url="https://api.deepseek.com"):
    return ChatSettings.from_dict({
        "active_provider": active,
        "default_system_prompt": "全局人设",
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
                "base_url": other_url,
                "chat_path": "/v1/chat/completions",
                "model": "deepseek-v4-flash",
                "api_key_ref": "provider/api-2",
            },
        },
    })


def test_same_endpoint_provider_shares_api_key():
    cfg = FakeConfig(_settings(), {"provider/openai-main": "sk-shared"})
    ctx = ctx_mod.resolve_ai_context(cfg)
    assert ctx.provider_id == "api-2"
    assert ctx.provider.api_key == "sk-shared"
    # 解析结果是副本：不污染共享 settings 里的 provider
    assert ctx.provider is not ctx.settings.providers["api-2"]


def test_different_endpoint_does_not_share_api_key():
    cfg = FakeConfig(_settings(other_url="https://other.example/v1"),
                     {"provider/openai-main": "sk-other"})
    ctx = ctx_mod.resolve_ai_context(cfg)
    assert ctx.provider.api_key == ""


def test_legacy_key_is_not_used_by_chat_context(monkeypatch):
    monkeypatch.setattr(
        "pet.tts_secrets.get",
        lambda ref: "sk-legacy" if ref == "voice_chat/llm_key" else "")
    cfg = FakeConfig(_settings(other_url="https://other.example/v1"), {})
    ctx = ctx_mod.resolve_ai_context(cfg)
    assert ctx.provider.api_key == ""


def test_persona_prefers_character_manifest_over_global(tmp_path, monkeypatch):
    root = tmp_path / "characters"
    hero = root / "hero"
    hero.mkdir(parents=True)
    (hero / "manifest.json").write_text(
        json.dumps({"chat": {"system_prompt": "角色人设"}}, ensure_ascii=False),
        encoding="utf-8")
    monkeypatch.setattr(ctx_mod, "characters_root", lambda: root)
    settings = SimpleNamespace(default_system_prompt="全局人设")
    cfg = FakeConfig(settings, data={"character": "hero"})
    assert ctx_mod.effective_persona(cfg) == "角色人设"
    cfg2 = FakeConfig(settings, data={"character": "other"})
    assert ctx_mod.effective_persona(cfg2) == "全局人设"


def test_ai_context_closure_and_persona_for_roleplay():
    cfg = FakeConfig(
        SimpleNamespace(enabled=False, active_config=None),
        data={"roleplay_enabled": True, "roleplay_scene": "雨夜", "roleplay_cast": "阿澈"})
    with pytest.raises(ctx_mod.AiContextError, match="关闭"):
        ctx_mod.resolve_ai_context(cfg)
    assert ctx_mod.roleplay_kwargs(cfg) == {
        "roleplay_enabled": True, "roleplay_scene": "雨夜", "roleplay_cast": "阿澈"}


def test_scene_card_text_shared_by_chat_and_voice():
    """统一场景卡文本：仅开启场景扮演且填了场景/人物时生成，未开启返回空串。"""
    off = FakeConfig(
        SimpleNamespace(enabled=False, active_config=None),
        data={"roleplay_enabled": False, "roleplay_scene": "雨夜", "roleplay_cast": "阿澈"})
    assert ctx_mod.scene_card_text(off) == ""

    on = FakeConfig(
        SimpleNamespace(enabled=False, active_config=None),
        data={"roleplay_enabled": True, "roleplay_scene": "雨夜", "roleplay_cast": "阿澈"})
    assert ctx_mod.scene_card_text(on) == "【场景卡】\n场景：雨夜\n在场人物：\n阿澈"

    empty = FakeConfig(
        SimpleNamespace(enabled=False, active_config=None),
        data={"roleplay_enabled": True, "roleplay_scene": "", "roleplay_cast": ""})
    assert ctx_mod.scene_card_text(empty) == ""


def test_provider_and_persona_fingerprints_track_shared_api(monkeypatch):
    settings = _settings()
    keys = {"provider/openai-main": "sk-a"}
    cfg = FakeConfig(settings, keys)
    fp1 = ctx_mod.provider_fingerprint(cfg)
    # 指纹里绝不能出现明文 Key
    assert "sk-a" not in repr(fp1)
    person1 = ctx_mod.persona_fingerprint(cfg)

    # 共享来源 Key 变化 → 指纹变化
    cfg._keys["provider/openai-main"] = "sk-b"
    fp2 = ctx_mod.provider_fingerprint(cfg)
    assert fp2 != fp1

    # 模型变化 → 指纹变化
    settings.providers["api-2"].model = "deepseek-v4-max"
    fp3 = ctx_mod.provider_fingerprint(cfg)
    assert fp3 != fp2

    # 人设变化 → 人设指纹变化
    settings.default_system_prompt = "新的全局人设"
    assert ctx_mod.persona_fingerprint(cfg) != person1


def test_installed_character_prompt_is_cached_per_character(monkeypatch):
    """角色包发现含磁盘扫描（实测 9–14ms），PromptBuilder 每轮调用必须命中缓存。"""
    from pet.chat import prompt as prompt_mod

    calls = []

    def fake_manifest(character_id):
        calls.append(character_id)
        return {"chat": {"system_prompt": "角色卡人设"}}

    monkeypatch.setattr("pet.catalog.load_character_manifest", fake_manifest)
    prompt_mod.load_installed_character_prompt.cache_clear()
    try:
        assert prompt_mod.load_installed_character_prompt("hero-cache-test") == "角色卡人设"
        assert prompt_mod.load_installed_character_prompt("hero-cache-test") == "角色卡人设"
        assert calls == ["hero-cache-test"]
    finally:
        prompt_mod.load_installed_character_prompt.cache_clear()
