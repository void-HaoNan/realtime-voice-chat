# -*- coding: utf-8 -*-
"""对话智能 / 鲁棒性成熟度回归（B 工作流）。

覆盖：
- B1 历史裁剪不留孤儿 assistant / build_messages 干净交替 / 记忆向量检索转发 /
  图片消息保留时间与记忆注入 / 视觉模型与独立视觉端点解析；
- B2 打字机待落库回复在再次发送前落库 / resolve_provider 失败不丢输入 /
  会话草稿隔离 / 会话分组按本地时区 / 首条消息立即刷新会话标题 /
  气泡时间标签 / 最后一条助手回复「重新生成」/ Stop 半截回复落库 / 错误脱敏；
- B3 API Key 全链路脱敏 / SSE 错误脱敏 / Service worker 脱敏 / test_connection 负载 /
  临时错误有限重试与取消 / 非 SSE JSON 兜底 / 纯时间问题跳过联网规划 /
  规划器短超时与检索总预算；
- B4 快速对话 Esc 关闭、生成中「停止」按钮、输出区按需显示、「记住」指令、
  provider 异常守卫。
"""
from __future__ import annotations

import http.server
import json
import threading
import time
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

from pet.chat.models import ChatMessage, ChatSettings, ProviderConfig, WebSearchSettings
from pet.chat.prompt import PromptBuilder
from pet.chat.providers import (
    OpenAICompatibleProvider,
    ProviderError,
    StreamEvent,
    _friendly_http_message,
    _is_local_clock_query,
)
from pet.config import Config

SECRET = "sk-test-SUPERSECRET123"


def _qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


# ================================================================ B1 历史裁剪 / 记忆转发


def test_trim_history_never_starts_with_orphan_assistant():
    history = [
        ChatMessage("assistant", "孤儿回复"),
        ChatMessage("user", "问"),
        ChatMessage("assistant", "答"),
    ]
    trimmed = PromptBuilder.trim_history(history, 40, 24000)
    assert trimmed
    assert trimmed[0].role == "user"
    assert [m.content for m in trimmed] == ["问", "答"]


def test_trim_history_keeps_newest_and_respects_limits():
    history = [
        ChatMessage("user", "旧问"),
        ChatMessage("assistant", "旧答"),
        ChatMessage("user", "新问"),
        ChatMessage("assistant", "新答"),
    ]
    trimmed = PromptBuilder.trim_history(history, 2, 24000)
    assert [m.content for m in trimmed] == ["新问", "新答"]


def test_build_messages_drops_unanswered_trailing_user_for_clean_alternation():
    history = [
        ChatMessage("user", "第一问"),
        ChatMessage("assistant", "第一答"),
        ChatMessage("user", "未获回复的第二问"),
    ]
    messages = PromptBuilder().build_messages(
        ChatSettings(default_system_prompt="你是桌宠"), "cat", history, "现在问")
    roles = [m["role"] for m in messages]
    assert roles == ["system", "user", "assistant", "user"]
    assert "未获回复的第二问" not in str(messages)


def test_build_messages_collapses_consecutive_same_role_in_history():
    history = [
        ChatMessage("user", "旧一"),
        ChatMessage("user", "旧二"),
        ChatMessage("assistant", "旧答"),
    ]
    messages = PromptBuilder().build_messages(
        ChatSettings(default_system_prompt="你是桌宠"), "cat", history, "新问")
    roles = [m["role"] for m in messages]
    assert roles == ["system", "user", "assistant", "user"]
    assert "旧一" not in str(messages)
    assert "旧二" in str(messages)


def test_build_messages_forwards_vector_search_to_memory_retrieval(monkeypatch):
    from types import SimpleNamespace

    import pet.chat.prompt as prompt_mod

    captured = {}
    real_build = prompt_mod.build_injection

    def spy(entries, query, **kwargs):
        captured["vector_search"] = kwargs.get("vector_search")
        return real_build(entries, query, **kwargs)

    monkeypatch.setattr(prompt_mod, "build_injection", spy)
    marker = lambda query: []  # noqa: E731
    payload = SimpleNamespace(
        text="", entries=[], session_key="sess",
        note_hits=None, external_text="", vector_search=marker,
    )
    messages = PromptBuilder().build_messages(
        ChatSettings(default_system_prompt="你是桌宠"), "cat",
        [ChatMessage("user", "上一轮"), ChatMessage("assistant", "上一答")],
        "新问题", memory_payload=payload)
    assert messages[-1]["role"] == "user"
    assert captured["vector_search"] is marker


def test_build_messages_tolerates_payload_without_vector_search():
    from types import SimpleNamespace

    payload = SimpleNamespace(
        text="", entries=[], session_key="sess", note_hits=None, external_text="",
    )
    messages = PromptBuilder().build_messages(
        ChatSettings(default_system_prompt="你是桌宠"), "cat",
        [ChatMessage("user", "上一轮"), ChatMessage("assistant", "上一答")],
        "新问题", memory_payload=payload)
    assert messages[-1]["role"] == "user"


# ================================================================ B1/B2 ChatWindow 行为


def _make_window(tmp_path, monkeypatch, provider=None, sent=None):
    from pet.chat.widgets import ChatWindow
    from pet.chat.models import ChatSettings as CS

    _qapp()
    window = ChatWindow(Config(tmp_path), "shenshen")
    provider = provider or ProviderConfig(
        "p", base_url="https://api.example.com", model="deepseek-v4-flash", api_key="sk-chat")
    settings = CS(default_system_prompt="你是桌宠")
    monkeypatch.setattr(
        "pet.chat.ai_context.resolve_provider",
        lambda cfg, current=None: (settings, provider),
    )
    if sent is not None:
        def fake_send(messages, config, request_id=None):
            sent.append((messages, config))
            return request_id or "rid-1"
        monkeypatch.setattr(window.service, "send", fake_send)
    return window


def test_image_message_preserves_built_time_and_memory_text(tmp_path, monkeypatch):
    sent = []
    window = _make_window(tmp_path, monkeypatch, sent=sent)
    try:
        window._begin_generation(
            "请描述这张图",
            image_payloads=[{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}],
        )
        assert sent, "应发出请求"
        messages, _config = sent[-1]
        content = messages[-1]["content"]
        assert isinstance(content, list)
        assert content[0]["type"] == "text"
        assert "请描述这张图" in content[0]["text"]
        assert "【时间信息】" in content[0]["text"], "图片消息不能丢掉时间/记忆注入"
        assert "<memory_context>" in content[0]["text"]
        assert content[1]["type"] == "image_url"
    finally:
        window.close()
        _qapp().processEvents()


def test_image_request_uses_resolved_vision_model_when_same_as_chat(tmp_path, monkeypatch):
    sent = []
    provider = ProviderConfig(
        "p", base_url="https://api.example.com", model="deepseek-v4-flash", api_key="sk-chat")
    window = _make_window(tmp_path, monkeypatch, provider=provider, sent=sent)
    try:
        window._begin_generation("看图", image_payloads=[{"type": "image_url", "image_url": {"url": "x"}}])
        _messages, config = sent[-1]
        assert config.model == "deepseek-v4-flash-vision-exp"
        assert config.api_key == "sk-chat"
    finally:
        window.close()
        _qapp().processEvents()


def test_image_request_uses_independent_vision_endpoint_and_key(tmp_path, monkeypatch):
    sent = []
    provider = ProviderConfig(
        "p", base_url="https://api.example.com", model="chat-model",
        api_key="sk-chat", vision_same_as_chat=False,
        vision_model="vision-model", vision_base_url="https://vision.example.com",
        vision_api_key="sk-vision")
    window = _make_window(tmp_path, monkeypatch, provider=provider, sent=sent)
    try:
        window._begin_generation("看图", image_payloads=[{"type": "image_url", "image_url": {"url": "x"}}])
        _messages, config = sent[-1]
        assert config.model == "vision-model"
        assert config.base_url == "https://vision.example.com"
        assert config.api_key == "sk-vision"
    finally:
        window.close()
        _qapp().processEvents()


def test_image_without_vision_config_shows_friendly_message_and_restores_input(tmp_path, monkeypatch):
    sent = []
    provider = ProviderConfig(
        "p", base_url="https://api.example.com", model="chat-model",
        api_key="sk-chat", vision_same_as_chat=False, vision_model="", vision_api_key="")
    window = _make_window(tmp_path, monkeypatch, provider=provider, sent=sent)
    try:
        window._begin_generation(
            "看图", image_payloads=[{"type": "image_url", "image_url": {"url": "x"}}],
            restore_text="帮我看这张图")
        assert sent == []
        assert window._bubble is not None and window._bubble.state == "error"
        assert "视觉模型" in window._bubble.content
        assert window.input.toPlainText() == "帮我看这张图"
    finally:
        window.close()
        _qapp().processEvents()


def test_pending_finished_reply_flushed_before_new_send(tmp_path, monkeypatch):
    _qapp()
    from pet.chat.widgets import ChatWindow

    window = ChatWindow(Config(tmp_path), "shenshen")
    started = []
    monkeypatch.setattr(window, "_begin_generation", lambda *a, **k: started.append((a, k)))
    try:
        window.session.messages.append(ChatMessage("user", "旧提问"))
        window.store.save(window.session)
        window.store.flush()
        window._active_request_id = "old-rid"
        window._pending_output = "残文"
        window._pending_finish_text = "完整回复"
        window._typewriter_timer.start()
        window.input.setPlainText("新问题")
        window.send_message()
        assert [m.content for m in window.session.messages] == ["旧提问", "完整回复", "新问题"]
        assert window._pending_finish_text is None
        assert started, "新消息应继续进入生成流程"
    finally:
        window.close()
        _qapp().processEvents()


def test_resolve_provider_failure_restores_input_and_shows_friendly_error(tmp_path, monkeypatch):
    from pet.chat.ai_context import AiContextError
    from pet.chat.widgets import ChatWindow

    _qapp()
    window = ChatWindow(Config(tmp_path), "shenshen")
    try:
        window.input.setPlainText("别丢了我的话")

        def boom(_cfg, _settings=None):
            raise AiContextError("AI 服务已关闭")

        monkeypatch.setattr("pet.chat.ai_context.resolve_provider", boom)
        window.send_message()
        assert window.input.toPlainText() == "别丢了我的话"
        assert window._bubble is not None and window._bubble.state == "error"
        assert "AI 服务未就绪" in window._bubble.content
        assert "模型与 API" in window._bubble.content
        assert window._active_request_id is None
    finally:
        window.close()
        _qapp().processEvents()


def test_session_drafts_are_isolated_per_session(tmp_path, monkeypatch):
    _qapp()
    from pet.chat.widgets import ChatWindow

    window = ChatWindow(Config(tmp_path), "shenshen")
    try:
        session_a = window.session
        window.input.setPlainText("A 的草稿")
        window.new_session()
        session_b = window.session
        assert session_b.session_id != session_a.session_id
        assert window.input.toPlainText() == "", "新会话不得继承旧会话未发送输入"

        window.input.setPlainText("B 的草稿")
        window.select_session(session_a.session_id)
        assert window.input.toPlainText() == "A 的草稿"
        window.select_session(session_b.session_id)
        assert window.input.toPlainText() == "B 的草稿"
        # 切到没有草稿的新会话时输入框清空（绝不把 B 的字带到 C）
        window.new_session()
        assert window.input.toPlainText() == ""
    finally:
        window.close()
        _qapp().processEvents()


def test_session_group_compares_in_local_timezone():
    from pet.chat.widgets import _session_group
    from types import SimpleNamespace

    local_tz = datetime.now().astimezone().tzinfo
    now = datetime(2026, 12, 24, 0, 30, tzinfo=local_tz)
    updated = (now - timedelta(minutes=10)).astimezone(timezone.utc).isoformat()
    session = SimpleNamespace(updated_at=updated, pinned=False)
    assert _session_group(session, now=now) == "今天"


def test_sidebar_title_refreshes_immediately_after_user_message(tmp_path, monkeypatch):
    sent = []
    window = _make_window(tmp_path, monkeypatch, sent=sent)
    try:
        window.input.setPlainText("第一句话就标题")
        window.send_message()
        assert sent
        assert window.title_label.text().startswith("第一句话就标题")
    finally:
        window.close()
        _qapp().processEvents()


def test_message_bubble_shows_local_time_label_but_keeps_meta_hidden():
    from pet.chat.widgets import MessageBubble

    _qapp()
    now = datetime.now().astimezone()
    bubble = MessageBubble("assistant", "hi", "shenshen", created_at=now.isoformat())
    assert bubble.meta.isHidden()
    assert bubble.time_label.text() == now.strftime("%H:%M")
    older = MessageBubble("assistant", "hi", "shenshen",
                          created_at=(now - timedelta(days=2)).isoformat())
    assert older.time_label.text() == (now - timedelta(days=2)).strftime("%m-%d %H:%M")


def test_retry_action_on_last_assistant_bubble_and_regenerate_replaces_turn(tmp_path, monkeypatch):
    _qapp()
    from pet.chat.service import ChatService
    from pet.chat.widgets import ChatWindow

    window = ChatWindow(Config(tmp_path), "shenshen")
    sent = []

    def fake_send(messages, config, request_id=None):
        sent.append(messages)
        return request_id or "rid"

    monkeypatch.setattr(window.service, "send", fake_send)
    try:
        window.session.messages.extend([
            ChatMessage("user", "第一问"),
            ChatMessage("assistant", "第一答"),
            ChatMessage("user", "第二问"),
            ChatMessage("assistant", "第二答"),
        ])
        window.store.save(window.session)
        window._load()
        assistant_bubbles = [b for b in window._bubbles if b.role == "assistant"]
        assert len(assistant_bubbles) == 2
        assert assistant_bubbles[0].retry_action_button is None
        last = assistant_bubbles[-1]
        assert last.retry_action_button is not None
        assert last.retry_action_button.objectName() == "message-retry-button"

        last.retry_action_button.click()
        assert len(sent) == 1
        # 旧回复已从会话移除，只保留新生成的回复
        assert [m.role for m in window.session.messages] == ["user", "assistant", "user"]
        request_id = window._active_request_id
        window._finished(request_id, "新的第二答")
        window._flush_pending_reply()
        assert window.session.messages[-1].content == "新的第二答"
        assistants = [m for m in window.session.messages if m.role == "assistant"]
        assert [m.content for m in assistants] == ["第一答", "新的第二答"]
    finally:
        window.close()
        _qapp().processEvents()


def test_stopped_partial_reply_is_persisted_once(tmp_path, monkeypatch):
    _qapp()
    from pet.chat.widgets import ChatWindow

    window = ChatWindow(Config(tmp_path), "shenshen")
    try:
        window.session.messages.append(ChatMessage("user", "问题"))
        window.store.save(window.session)
        window._active_request_id = "rid-stop"
        window._bubble = window._add("assistant", "")
        window._bubble.set_state("streaming")
        window._text = "这是我看到的半截回复"
        window._stopped("rid-stop")
        assert window.session.messages[-1].role == "assistant"
        assert window.session.messages[-1].content == "这是我看到的半截回复"
        # 重复调用/迟到信号不会再次落库
        window._persist_assistant_reply("这是我看到的半截回复", request_id="rid-stop")
        assistants = [m for m in window.session.messages if m.role == "assistant"]
        assert len(assistants) == 1
    finally:
        window.close()
        _qapp().processEvents()


def test_error_text_redacts_api_key(tmp_path, monkeypatch):
    _qapp()
    from pet.chat.widgets import ChatWindow

    window = ChatWindow(Config(tmp_path), "shenshen")
    try:
        window._active_provider_config = ProviderConfig("p", api_key=SECRET)
        window._active_request_id = "rid-err"
        window._bubble = window._add("assistant", "")
        window._error("rid-err", f"HTTP 401: invalid api key {SECRET}")
        assert SECRET not in window._bubble.content
        assert "***" in window._bubble.content
    finally:
        window.close()
        _qapp().processEvents()


# ================================================================ B3 Provider 安全 / 健壮


def test_provider_http_error_maps_status_and_redacts_key():
    exc = OpenAICompatibleProvider._provider_error_from_http(
        401, "Unauthorized", json.dumps({"error": {"message": f"bad key {SECRET}"}}).encode(),
        api_key=SECRET)
    text = str(exc)
    assert SECRET not in text
    assert "HTTP 401" in text
    assert "API Key 无效" in text
    assert exc.status == 401
    assert _friendly_http_message(429, "slow").startswith("请求过于频繁或额度不足")
    assert "模型服务暂时不可用" in _friendly_http_message(503, "")


def test_stream_sse_error_payload_redacts_key(monkeypatch):
    class Resp:
        headers = {}
        def __init__(self):
            self.body = (f'data: {{"error":{{"message":"invalid {SECRET}"}}}}\n\n').encode()
            self.pos = 0
        def read(self, n=4096):
            chunk = self.body[self.pos:self.pos + n]
            self.pos += len(chunk)
            return chunk
        def close(self):
            pass

    provider = OpenAICompatibleProvider()
    monkeypatch.setattr(provider, "_open", lambda *a, **k: Resp())
    cfg = ProviderConfig("p", base_url="https://api.example.com", model="m", api_key=SECRET)
    with pytest.raises(ProviderError) as excinfo:
        list(provider.stream([{"role": "user", "content": "hi"}], cfg, threading.Event()))
    assert SECRET not in str(excinfo.value)


def test_provider_url_error_redacts_key(monkeypatch):
    import pet.chat.providers as providers_mod

    provider = OpenAICompatibleProvider()
    monkeypatch.setattr(
        providers_mod, "_urlopen",
        lambda *a, **k: (_ for _ in ()).throw(
            urllib.error.URLError(f"proxy echoed {SECRET}")))
    monkeypatch.setattr(providers_mod, "_pool_eligible", lambda _e: False)
    cfg = ProviderConfig("p", base_url="https://api.example.com", model="m", api_key=SECRET)
    with pytest.raises(ProviderError) as excinfo:
        list(provider.stream([{"role": "user", "content": "hi"}], cfg, threading.Event()))
    assert SECRET not in str(excinfo.value)


def test_chat_service_worker_error_redacts_key():
    from pet.chat.service import _Worker

    class BoomProvider:
        def stream(self, messages, config, cancel):
            raise RuntimeError(f"upstream said {SECRET}")

    cfg = ProviderConfig("p", api_key=SECRET)
    worker = _Worker(BoomProvider(), [], cfg, threading.Event())
    failed = []
    worker.failed.connect(failed.append)
    worker.run()
    assert failed and SECRET not in failed[0]


def test_test_connection_omits_thinking_and_uses_8_max_tokens(monkeypatch):
    import pet.chat.providers as providers_mod
    from pet.chat.providers import test_connection

    captured = {}

    class Resp:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *exc):
            return False
        def read(self, n=4096):
            return b"{}"

    def fake_urlopen(req, timeout, context):
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return Resp()

    monkeypatch.setattr(providers_mod, "_urlopen", fake_urlopen)
    cfg = ProviderConfig(
        "p", base_url="https://api.example.com", model="m", api_key=SECRET,
        thinking="enabled", reasoning_effort="high")
    ok, _message = test_connection(cfg)
    assert ok is True
    body = captured["body"]
    assert body["max_tokens"] == 8
    assert "thinking" not in body
    assert "reasoning_effort" not in body


class _FakeResponse:
    def __init__(self, chunks, headers=None):
        self._chunks = list(chunks)
        self.headers = headers or {}
        self.closed = False

    def read(self, size=4096):
        if not self._chunks:
            return b""
        item = self._chunks.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def close(self):
        self.closed = True


def test_stream_retries_transient_status_before_first_token(monkeypatch):
    provider = OpenAICompatibleProvider()
    cfg = ProviderConfig("p", base_url="https://api.example.com", model="m", api_key=SECRET)
    calls = []

    def fake_open(payload, config, accept):
        calls.append(config)
        if len(calls) < 3:
            raise ProviderError("busy", 503, retry_after=0.0)
        return _FakeResponse([b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'])

    monkeypatch.setattr(provider, "_open", fake_open)
    out = list(provider.stream([{"role": "user", "content": "hi"}], cfg, threading.Event()))
    assert out == ["ok"]
    assert len(calls) == 3


def test_stream_does_not_retry_after_partial_content(monkeypatch):
    provider = OpenAICompatibleProvider()
    cfg = ProviderConfig("p", base_url="https://api.example.com", model="m", api_key=SECRET)
    calls = []

    def fake_open(payload, config, accept):
        calls.append(1)
        return _FakeResponse([
            b'data: {"choices":[{"delta":{"content":"half"}}]}\n\n',
            OSError("connection reset"),
        ])

    monkeypatch.setattr(provider, "_open", fake_open)
    with pytest.raises(ProviderError):
        list(provider.stream([{"role": "user", "content": "hi"}], cfg, threading.Event()))
    assert len(calls) == 1, "已向调用方产出内容后不得重试"


def test_stream_retry_aborts_when_cancelled(monkeypatch):
    provider = OpenAICompatibleProvider()
    cfg = ProviderConfig("p", base_url="https://api.example.com", model="m", api_key=SECRET)
    cancel = threading.Event()
    calls = []

    def fake_open(payload, config, accept):
        calls.append(1)
        cancel.set()
        raise ProviderError("busy", 503, retry_after=3.0)

    monkeypatch.setattr(provider, "_open", fake_open)
    start = time.monotonic()
    out = list(provider.stream([{"role": "user", "content": "hi"}], cfg, cancel))
    assert out == []
    assert len(calls) == 1
    assert time.monotonic() - start < 1.0


def test_stream_non_sse_json_fallback_yields_content_and_reasoning(monkeypatch):
    provider = OpenAICompatibleProvider()
    cfg = ProviderConfig("p", base_url="https://api.example.com", model="m", api_key=SECRET)
    body = json.dumps({
        "choices": [{"message": {"content": "hello", "reasoning_content": "think"}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
    }).encode()
    monkeypatch.setattr(provider, "_open", lambda *a, **k: _FakeResponse([body]))
    usage = []
    out = list(provider.stream(
        [{"role": "user", "content": "hi"}], cfg, threading.Event(), usage_holder=usage))
    assert "hello" in out
    assert StreamEvent("reasoning", "think") in out
    assert usage and usage[0]["total_tokens"] == 5


def test_stream_follows_same_origin_redirect_handler_used_by_web_search(monkeypatch):
    from pet.chat import web_search as ws

    # 跨源重定向：目标主机不得收到 Authorization；搜索侧应抛出明确的拒绝错误。
    received = []

    class Target(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(self.headers.get("Authorization", ""))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok": true}')
        def log_message(self, *a):
            pass

    class Source(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            target_url = f"http://127.0.0.1:{target_port}/api"
            self.send_response(302)
            self.send_header("Location", target_url)
            self.end_headers()
        def log_message(self, *a):
            pass

    target_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Target)
    target_port = target_srv.server_address[1]
    source_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Source)
    tt = threading.Thread(target=target_srv.serve_forever, daemon=True)
    st = threading.Thread(target=source_srv.serve_forever, daemon=True)
    tt.start()
    st.start()
    try:
        url = f"http://127.0.0.1:{source_srv.server_address[1]}/api"
        with pytest.raises(ws.WebSearchError) as excinfo:
            ws._http_post_json(url, {"q": "x"}, {"Authorization": f"Bearer {SECRET}"},
                               timeout=2.0, verify_ssl=False)
        assert "拒绝" in str(excinfo.value)
        assert SECRET not in str(excinfo.value)
        assert received == []
    finally:
        source_srv.shutdown(); source_srv.server_close()
        target_srv.shutdown(); target_srv.server_close()


def test_web_search_http_post_redacts_api_key_in_error_body(monkeypatch):
    from pet.chat import web_search as ws

    class Resp:
        headers = {}
        def __enter__(self):
            return self
        def __exit__(self, *exc):
            return False
        def read(self, n=4096):
            return b""

    def fake_urlopen(req, timeout, context):
        raise urllib.error.HTTPError(
            req.full_url, 500, "err", {}, None)

    monkeypatch.setattr(ws.urllib.request, "urlopen", fake_urlopen)
    # 走 providers._urlopen 的 monkeypatch 分支时，HTTPError 被包装成 WebSearchError
    with pytest.raises(ws.WebSearchError) as excinfo:
        ws._http_post_json("https://api.tavily.com/search", {"q": "x"},
                           {"Authorization": f"Bearer {SECRET}"}, timeout=1.0, verify_ssl=True)
    assert SECRET not in str(excinfo.value)


def test_local_clock_query_fast_path_matcher():
    for text in ("现在几点", "现在几点了？", "今天几号", "今天星期几", "现在时间", "what time is it?",
                 "What's the time?", "what day is it", "current time"):
        assert _is_local_clock_query(text), text
    for text in ("今天天气怎么样", "今天新闻", "今天股市如何", "明天几点开会", "帮我查现在几点的汇率"):
        assert not _is_local_clock_query(text), text


def test_stream_skips_planner_for_pure_clock_question(monkeypatch):
    provider = OpenAICompatibleProvider()
    cfg = ProviderConfig("p", base_url="https://api.example.com", model="m")
    cfg.web_search = WebSearchSettings(enabled=True, engine="duckduckgo")
    research_calls = []

    def fake_research(messages, config, cancel_event, response_holder):
        research_calls.append(1)
        if False:
            yield None
        return ""

    def fake_stream_answer(messages, config, cancel_event, response_holder, usage_holder=None):
        yield "answer"

    monkeypatch.setattr(provider, "_research", fake_research)
    monkeypatch.setattr(provider, "_stream_answer", fake_stream_answer)
    out = list(provider.stream(
        [{"role": "system", "content": "s"}, {"role": "user", "content": "现在几点"}],
        cfg, threading.Event()))
    assert out == ["answer"]
    assert research_calls == []

    # 真实 PromptBuilder 会把 <memory_context>（含当前时间与记忆）追加在用户原话后，
    # 快路径仍须识别出用户原话是纯时间问题，不能因注入块而退化成慢检索。
    injected = "现在几点了？\n\n<memory_context>\n【时间信息】当前时间：2026-12-24\n</memory_context>"
    out3 = list(provider.stream(
        [{"role": "system", "content": "s"}, {"role": "user", "content": injected}],
        cfg, threading.Event()))
    assert out3 == ["answer"]
    assert research_calls == []

    voice_injected = "现在几点\n\n<time_context>\n当前时间：2026-12-24 10:00\n</time_context>"
    out4 = list(provider.stream(
        [{"role": "system", "content": "s"}, {"role": "user", "content": voice_injected}],
        cfg, threading.Event()))
    assert out4 == ["answer"]
    assert research_calls == []

    out2 = list(provider.stream(
        [{"role": "system", "content": "s"}, {"role": "user", "content": "今天天气怎么样"}],
        cfg, threading.Event()))
    assert out2 == ["answer"]
    assert research_calls == [1]


def test_research_planner_uses_short_timeout_and_skips_after_budget(monkeypatch):
    provider = OpenAICompatibleProvider()
    cfg = ProviderConfig("p", base_url="https://api.example.com", model="m", timeout=60.0)
    cfg.web_search = WebSearchSettings(enabled=True, engine="duckduckgo")
    seen_timeouts = []

    def fake_complete_json(payload, config, holder):
        seen_timeouts.append(config.timeout)
        return {"tool_calls": [{"id": "c1", "function": {"name": "unknown", "arguments": "{}"}}]}

    monkeypatch.setattr(provider, "_complete_json", fake_complete_json)
    tool_calls = []
    monkeypatch.setattr(provider, "_run_tool", lambda *a, **k: (tool_calls.append(a) or ("x", False, [])))

    def collect(gen):
        yielded = []
        try:
            while True:
                yielded.append(next(gen))
        except StopIteration as stop:
            return yielded, stop.value

    events, out = collect(provider._research(
        [{"role": "user", "content": "今天天气"}], cfg, threading.Event(), None))
    assert out == ""
    assert events, "检索阶段应有进度事件"
    assert seen_timeouts and all(t <= 12.0 for t in seen_timeouts)

    # 预算耗尽后不再继续下一轮工具请求
    provider2 = OpenAICompatibleProvider()
    calls = []

    def fake_complete_json2(payload, config, holder):
        calls.append(1)
        if len(calls) == 1:
            # 让下一次循环看到预算已过期
            import pet.chat.providers as providers_mod
            monkeypatch.setattr(providers_mod.time, "monotonic", lambda: 10 ** 9)
        return {"tool_calls": [{"id": "c1", "function": {"name": "unknown", "arguments": "{}"}}]}

    monkeypatch.setattr(provider2, "_complete_json", fake_complete_json2)
    list(provider2._research([{"role": "user", "content": "今天天气"}], cfg, threading.Event(), None))
    assert len(calls) == 1


# ================================================================ B4 QuickChat


def _make_quick(tmp_path):
    from pet.quick_chat import QuickChatBubble

    _qapp()
    return QuickChatBubble(Config(tmp_path))


def test_quick_chat_escape_closes_bubble(tmp_path):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    bubble = _make_quick(tmp_path)
    try:
        bubble.show()
        _qapp().processEvents()
        event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        app = _qapp()
        app.sendEvent(bubble, event)
        assert not bubble.isVisible()
    finally:
        bubble.close()
        _qapp().processEvents()


def test_quick_chat_generating_shows_stop_button_and_enter_does_nothing(tmp_path, monkeypatch):
    bubble = _make_quick(tmp_path)
    stopped = []
    sent = []

    class _RunningWorker:
        def isRunning(self):
            return True

    try:
        monkeypatch.setattr(bubble.service, "stop", lambda: stopped.append(1))
        monkeypatch.setattr(bubble, "_send", lambda: sent.append(1))
        bubble._active_request_id = "rid"
        bubble.service._worker = _RunningWorker()  # 模拟真实在途 worker 存在
        bubble._sync_send_button()
        assert bubble.send_btn.text() == "停止"
        bubble._on_return_pressed()
        assert sent == [], "生成中回车不得发送/停止"
        bubble.send_btn.click()
        assert stopped == [1]
        bubble._active_request_id = None
        bubble.service._worker = None
        bubble.service.stop = lambda: None
        bubble._sync_send_button()
        assert bubble.send_btn.text() == "发送"
    finally:
        bubble._active_request_id = None
        bubble.service._worker = None
        bubble.close()
        _qapp().processEvents()


def test_quick_chat_output_hidden_until_reply(tmp_path, monkeypatch):
    bubble = _make_quick(tmp_path)
    try:
        assert bubble.output_scroll.isHidden()
        bubble._send  # no-op reference
        bubble.input.setText("你好")
        monkeypatch.setattr(bubble.service, "send", lambda *a, **k: "rid")
        bubble._send()
        assert bubble.output_scroll.isHidden(), "还没回复时输出区不占位"
        bubble._delta("rid", "回复内容")
        assert not bubble.output_scroll.isHidden()
        assert "回复内容" in bubble.output.text()
    finally:
        bubble.close()
        _qapp().processEvents()


def test_quick_chat_remember_command_handles_locally(tmp_path, monkeypatch):
    bubble = _make_quick(tmp_path)
    sent = []
    try:
        monkeypatch.setattr(bubble.service, "send", lambda *a, **k: sent.append(1) or "rid")
        bubble.input.setText("记住：我不吃辣")
        bubble._send()
        assert sent == [], "记住指令不应发给模型"
        assert bubble.session.messages[0].role == "user"
        assert bubble.session.messages[-1].role == "assistant"
        assert "记住" in bubble.session.messages[-1].content
        assert not bubble.output_scroll.isHidden()
    finally:
        bubble.close()
        _qapp().processEvents()


def test_quick_chat_provider_error_guard_restores_input(tmp_path, monkeypatch):
    from pet.chat.ai_context import AiContextError

    bubble = _make_quick(tmp_path)
    try:
        def boom(_cfg, settings=None):
            raise AiContextError("AI 服务已关闭")

        monkeypatch.setattr("pet.quick_chat.resolve_provider", boom)
        bubble.input.setText("别让我卡在思考中")
        bubble._send()
        assert bubble._active_request_id is None
        assert bubble.hint_label.text() == ""
        assert bubble.send_btn.text() == "发送"
        assert bubble.input.text() == "别让我卡在思考中"
        assert "AI 服务未就绪" in bubble.output.text() or "AI 服务未就绪" in bubble._reply_text
    finally:
        bubble.close()
        _qapp().processEvents()
