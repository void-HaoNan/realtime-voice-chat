# -*- coding: utf-8 -*-
"""统一 AI 上下文解析：所有调用大模型的桌宠功能共用同一套模型 API 与人设。

背景：桌宠的聊天窗、快速对话、文件解读、看看屏幕、截图问答、文本翻译、主动识屏、
语音对话都调用大模型。此前各功能各自解析 ``chat_settings().active_config`` /
``default_system_prompt`` / ``resolve_api_key``，出现了三类不一致：

1. 有的功能读「人设」只看全局 ``default_system_prompt``，忽略角色 manifest 里
   的角色人设（``PromptBuilder.effective_system_prompt`` 的优先级更完整）；
2. 当前 Provider 的 Key 为空（例如「添加副本」生成的新 Provider）时，聊天面直接
   拿到空 Key 失败，各功能表现不一致；
3. 切换模型 API / 人设后，各功能刷新时机不一致（快速对话在气泡已创建时沿用旧快照）。

本模块是**唯一**解析入口：
- :func:`resolve_ai_context` → ``(settings, provider 副本, persona, character_id)``；
- :func:`resolve_api_key` → 自身凭据 → 同端点其它 Provider 共用凭据，所有功能同一口径；
- :func:`provider_fingerprint` / :func:`persona_fingerprint` → 给语音对话等
  长生命周期服务判断是否需要热重建（只输出哈希，不落明文 Key）。

本模块不 import Qt；对测试替身（只有 ``chat_settings`` / ``resolve_api_key`` 的
假 Config）保持鸭子类型兼容。
"""
from __future__ import annotations

import copy
import hashlib
from dataclasses import dataclass
from pathlib import Path

from .prompt import PromptBuilder

GENERIC_DEFAULT_PERSONA = "你是一只可爱的桌面宠物，请用自然、友善的中文和用户交流。"


class AiContextError(RuntimeError):
    """AI 服务不可用（已关闭 / 未配置 Provider / 缺 Key）。"""


def characters_root() -> Path:
    return Path(__file__).resolve().parents[2] / "assets" / "characters"


def _config_get(config, key: str, default=None):
    getter = getattr(config, "get", None)
    if not callable(getter):
        return default
    try:
        return getter(key, default)
    except TypeError:
        try:
            return getter(key)
        except Exception:  # noqa: BLE001 - 测试替身签名不一致
            return default
    except Exception:  # noqa: BLE001
        return default


def resolve_character_id(config, fallback: str = "shenshen") -> str:
    raw = _config_get(config, "character", fallback)
    text = str(raw or "").strip()
    if text:
        return text
    try:
        from .. import catalog

        return str(getattr(catalog, "DEFAULT_CHARACTER", fallback) or fallback)
    except Exception:  # noqa: BLE001
        return fallback


def _load_settings(config):
    getter = getattr(config, "chat_settings", None)
    if callable(getter):
        try:
            return getter()
        except Exception:  # noqa: BLE001
            pass
    from .models import ChatSettings

    raw = _config_get(config, "chat", {}) or {}
    return ChatSettings.from_dict(raw if isinstance(raw, dict) else {})


def effective_persona(config, settings=None, character_id=None, *, role_prompt=None) -> str:
    """统一人设：角色 manifest 人设优先，其次「AI 与对话 → 人设」全局提示词。"""
    settings = settings if settings is not None else _load_settings(config)
    cid = str(character_id or resolve_character_id(config))
    return PromptBuilder(characters_root()).effective_system_prompt(
        settings, cid, role_prompt=role_prompt)


def roleplay_kwargs(config) -> dict:
    """场景扮演三键（每宠键，走 config.get 路由）。"""
    return {
        "roleplay_enabled": bool(_config_get(config, "roleplay_enabled", False)),
        "roleplay_scene": str(_config_get(config, "roleplay_scene", "") or ""),
        "roleplay_cast": str(_config_get(config, "roleplay_cast", "") or ""),
    }


def scene_card_text(config) -> str:
    """统一场景卡（聊天与语音对话共用同一份设定）。

    场景扮演开启且场景/人物非空时返回 ``【场景卡】…`` 块（与聊天侧
    ``roleplay_context`` 逐字同格式）；未开启或留空返回 ``""``。
    """
    data = roleplay_kwargs(config)
    if not data["roleplay_enabled"]:
        return ""
    from realtime_voice_chat.scene import scene_card_block

    return scene_card_block(data["roleplay_scene"], data["roleplay_cast"])


def _secret_store(secrets=None):
    if secrets is not None:
        return secrets
    from .. import tts_secrets

    return tts_secrets


def _own_provider_key(config, provider, secrets=None) -> str:
    resolver = getattr(config, "resolve_api_key", None)
    if callable(resolver):
        try:
            key = str(resolver(provider) or "").strip()
        except Exception:  # noqa: BLE001
            key = ""
        if key:
            return key
    store = _secret_store(secrets)
    ref = str(getattr(provider, "api_key_ref", "") or "").strip()
    if ref:
        try:
            key = str(store.get(ref) or "").strip()
        except Exception:  # noqa: BLE001
            key = ""
        if key:
            return key
    return str(getattr(provider, "api_key", "") or "").strip()


def _endpoint(provider) -> tuple[str, str]:
    base = str(getattr(provider, "base_url", "") or "").strip().rstrip("/").lower()
    path = str(getattr(provider, "chat_path", "") or "/v1/chat/completions").strip().lower()
    return base, path


def resolve_api_key(config, settings, provider, *, secrets=None) -> str:
    """统一凭据解析：自身凭据 → 同端点其它 Provider 共用的凭据。"""
    key = _own_provider_key(config, provider, secrets=secrets)
    if key:
        return key
    providers = getattr(settings, "providers", None)
    if isinstance(providers, dict):
        active_ep = _endpoint(provider)
        active_id = str(getattr(provider, "provider_id", "") or "")
        for pid, other in providers.items():
            if other is provider or str(pid) == active_id:
                continue
            if _endpoint(other) != active_ep:
                continue
            key = _own_provider_key(config, other, secrets=secrets)
            if key:
                return key
    return ""


def resolve_provider(config, settings=None, *, secrets=None):
    """返回 ``(settings, provider 副本)``：当前 Provider 的拷贝 + 解析后的 API Key。"""
    settings = settings if settings is not None else _load_settings(config)
    if not bool(getattr(settings, "enabled", True)):
        raise AiContextError("AI 服务已关闭")
    try:
        active = settings.active_config
    except Exception as exc:  # noqa: BLE001
        raise AiContextError("未配置可用的 AI 服务") from exc
    if active is None:
        raise AiContextError("未配置可用的 AI 服务")
    provider = copy.copy(active)
    provider.api_key = resolve_api_key(config, settings, provider, secrets=secrets)
    return settings, provider


@dataclass(frozen=True)
class AiContext:
    settings: object
    provider: object
    persona: str
    character_id: str

    @property
    def provider_id(self) -> str:
        return str(getattr(self.provider, "provider_id", "") or "")

    @property
    def model(self) -> str:
        return str(getattr(self.provider, "model", "") or "")


def resolve_ai_context(config, *, character_id=None, settings=None,
                       secrets=None, require_key: bool = False) -> AiContext:
    settings, provider = resolve_provider(config, settings, secrets=secrets)
    cid = str(character_id or resolve_character_id(config))
    persona = effective_persona(config, settings, cid)
    if require_key and not str(getattr(provider, "api_key", "") or "").strip():
        raise AiContextError("未配置模型 API Key：请在设置页「模型与 API → 对话模型」配置")
    return AiContext(settings, provider, persona, cid)


def _hash_text(text: str) -> str:
    value = str(text or "")
    if not value:
        return ""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def provider_fingerprint(config, settings=None) -> tuple:
    """当前模型 API 配置指纹（含 Key 哈希，供长生命周期服务判断是否热重建）。"""
    try:
        settings, provider = resolve_provider(config, settings)
    except Exception as exc:  # noqa: BLE001
        return ("unavailable", type(exc).__name__, str(exc))
    web = getattr(settings, "web_search", None)
    web_sig = None
    if web is not None:
        try:
            web_key = str(web.resolve_api_key() or "")
        except Exception:  # noqa: BLE001
            web_key = ""
        web_sig = (
            bool(getattr(web, "enabled", False)),
            str(getattr(web, "engine", "") or ""),
            int(getattr(web, "max_results", 5) or 5),
            bool(getattr(web, "fetch_pages", True)),
            _hash_text(web_key)[:8],
        )
    return (
        str(getattr(provider, "provider_id", "") or ""),
        str(getattr(provider, "name", "") or ""),
        str(getattr(provider, "base_url", "") or ""),
        str(getattr(provider, "chat_path", "") or ""),
        str(getattr(provider, "model", "") or ""),
        str(getattr(provider, "api_key_ref", "") or ""),
        _hash_text(str(getattr(provider, "api_key", "") or "")),
        str(getattr(provider, "thinking", "auto") or "auto"),
        str(getattr(provider, "reasoning_effort", "high") or "high"),
        getattr(provider, "timeout", None),
        getattr(provider, "temperature", None),
        getattr(provider, "max_tokens", None),
        bool(getattr(provider, "verify_ssl", True)),
        web_sig,
    )


def persona_fingerprint(config, settings=None, character_id=None) -> str:
    try:
        persona = effective_persona(config, settings, character_id)
    except Exception:  # noqa: BLE001
        persona = ""
    return _hash_text(persona)


__all__ = [
    "AiContext",
    "AiContextError",
    "GENERIC_DEFAULT_PERSONA",
    "characters_root",
    "effective_persona",
    "persona_fingerprint",
    "provider_fingerprint",
    "resolve_ai_context",
    "resolve_api_key",
    "resolve_character_id",
    "resolve_provider",
    "roleplay_kwargs",
    "scene_card_text",
]
