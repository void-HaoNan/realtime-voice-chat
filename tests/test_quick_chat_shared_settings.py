# -*- coding: utf-8 -*-
"""快速对话与桌宠所有 AI 设置共用同一 API/人设/记忆/气泡方案（热刷新）。"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pet.chat.memory import ChatMemory  # noqa: E402
from pet.config import Config  # noqa: E402
from pet.speech_bubble import BUBBLE_STYLE_PRESETS  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


def _make_bubble(tmp_path, monkeypatch):
    from pet.quick_chat import QuickChatBubble

    cfg = Config(base=tmp_path)
    keys = {"provider/openai-main": "sk-one"}
    monkeypatch.setattr(cfg, "resolve_api_key", lambda provider: keys.get(
        str(getattr(provider, "api_key_ref", "") or ""), ""))
    bubble = QuickChatBubble(cfg)
    sent = []

    def fake_send(messages, provider, request_id=None):
        sent.append((messages, provider))
        return request_id or f"req-{len(sent)}"

    bubble.service.send = fake_send
    return cfg, keys, bubble, sent


def _send(bubble, text):
    bubble.input.setText(text)
    bubble._send()


def test_quick_chat_refreshes_api_persona_and_bubble_style_live(tmp_path, monkeypatch):
    cfg, keys, bubble, sent = _make_bubble(tmp_path, monkeypatch)
    try:
        cfg.data["chat"]["default_system_prompt"] = "旧人设"
        cfg.data["chat"]["providers"]["openai-main"]["model"] = "model-a"
        _send(bubble, "你好")
        messages, provider = sent[-1]
        assert messages[0]["content"].startswith("旧人设")
        assert provider.model == "model-a"
        assert provider.api_key == "sk-one"

        # 设置页（独立进程）保存后，气泡不关闭重开就应拿到新的 API/人设/气泡方案
        cfg.data["chat"]["default_system_prompt"] = "新人设"
        cfg.data["chat"]["providers"]["openai-main"]["model"] = "model-b"
        cfg.data["self_talk_bubble_style"] = "glass_right"
        keys["provider/openai-main"] = "sk-two"
        _send(bubble, "再来")
        messages, provider = sent[-1]
        assert messages[0]["content"].startswith("新人设")
        assert provider.model == "model-b"
        assert provider.api_key == "sk-two"
        assert bubble._preset is BUBBLE_STYLE_PRESETS["glass_right"]
    finally:
        bubble.close()
        QApplication.processEvents()


def test_quick_chat_shares_character_memory_and_obeys_switch(tmp_path, monkeypatch):
    cfg, _keys, bubble, sent = _make_bubble(tmp_path, monkeypatch)
    try:
        memory = ChatMemory(bubble.store.root / bubble.character_id / "memory.json")
        added = memory.add("主人最喜欢蓝莓", layer="user")
        assert added is not None
        _send(bubble, "我喜欢什么")
        # 前缀缓存布局：记忆放本轮 user 末尾的动态上下文块，system 保持跨轮稳定
        user_content = sent[-1][0][-1]["content"]
        assert "主人最喜欢蓝莓" in user_content

        cfg.data["chat_memory_enabled"] = False
        _send(bubble, "还喜欢什么")
        all_content = "\n".join(str(m.get("content", "")) for m in sent[-1][0])
        assert "主人最喜欢蓝莓" not in all_content
    finally:
        bubble.close()
        QApplication.processEvents()


def test_quick_chat_uses_shared_provider_key_fallback(tmp_path, monkeypatch):
    """当前 Provider 空 Key 时与聊天窗一样复用同端点其它 Provider 的 Key。"""
    from pet.quick_chat import QuickChatBubble

    cfg = Config(base=tmp_path)
    cfg.data["chat"]["providers"]["api-2"] = {
        "name": "DeepSeek 副本",
        "base_url": "https://api.deepseek.com",
        "chat_path": "/v1/chat/completions",
        "model": "deepseek-v4-flash",
        "api_key_ref": "provider/api-2",
    }
    cfg.data["chat"]["active_provider"] = "api-2"
    monkeypatch.setattr(cfg, "resolve_api_key", lambda provider: (
        "sk-main" if getattr(provider, "api_key_ref", "") == "provider/openai-main" else ""))
    bubble = QuickChatBubble(cfg)
    sent = []
    bubble.service.send = lambda messages, provider, request_id=None: sent.append(
        (messages, provider)) or "req-1"
    try:
        _send(bubble, "你好")
        assert sent[-1][1].provider_id == "api-2"
        assert sent[-1][1].api_key == "sk-main"
    finally:
        bubble.close()
        QApplication.processEvents()
