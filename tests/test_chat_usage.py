from __future__ import annotations

import threading
import time

import pytest

from pet.chat.models import ProviderConfig
from pet.chat.providers import (
    OpenAICompatibleProvider,
    SSEParser,
    _supports_stream_usage,
    normalize_usage,
)


def test_sse_parser_openai_usage_and_cached_tokens():
    parser = SSEParser()
    assert parser.usage is None
    events = parser.feed_events(
        b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
        b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":null}\n\n'
        b'data: {"choices":[],"usage":{"prompt_tokens":120,"completion_tokens":8,'
        b'"total_tokens":128,"prompt_tokens_details":{"cached_tokens":96},'
        b'"completion_tokens_details":{"reasoning_tokens":3}}}\n\n'
        b'data: [DONE]\n\n'
    )
    assert [e["content"] for e in events] == ["hi", ""]
    assert parser.done is True
    assert parser.finish_reason == "stop"
    usage = parser.usage
    assert usage["prompt_tokens"] == 120
    assert usage["completion_tokens"] == 8
    assert usage["total_tokens"] == 128
    assert usage["cached_tokens"] == 96
    assert usage["reasoning_tokens"] == 3
    assert {"prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens"} <= set(usage)


def test_sse_parser_deepseek_prompt_cache_hit_tokens():
    parser = SSEParser()
    events = parser.feed_events(
        b'data: {"choices":[],"usage":{"prompt_tokens":200,"completion_tokens":30,'
        b'"total_tokens":230,"prompt_cache_hit_tokens":128,"prompt_cache_miss_tokens":72}}\n\n'
    )
    assert events == []
    assert parser.usage["prompt_tokens"] == 200
    assert parser.usage["completion_tokens"] == 30
    assert parser.usage["total_tokens"] == 230
    assert parser.usage["cached_tokens"] == 128


def test_sse_parser_pure_usage_tail_packet_fragmented_keeps_feed_behavior():
    parser = SSEParser()
    assert parser.feed(b'data: {"choices":[{"delta":{"content":"A"}}]}\n\n') == ["A"]
    assert parser.usage is None
    tail = (
        b'data: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":2,'
        b'"total_tokens":12}}\n\n'
    )
    assert parser.feed_events(tail[:24]) == []
    assert parser.feed_events(tail[24:]) == []
    assert parser.usage == {
        "prompt_tokens": 10,
        "completion_tokens": 2,
        "total_tokens": 12,
        "cached_tokens": 0,
    }
    assert parser.feed(b"data: [DONE]\n\n") == []
    assert parser.done is True


def test_normalize_usage_stable_keys_when_fields_missing():
    usage = normalize_usage({"prompt_tokens": 5})
    assert {"prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens"} <= set(usage)
    assert usage["prompt_tokens"] == 5
    assert usage["completion_tokens"] == 0
    assert usage["total_tokens"] == 5
    assert usage["cached_tokens"] == 0
    assert normalize_usage(None) is None
    assert normalize_usage({}) is None


@pytest.mark.parametrize(
    "base_url,expected",
    [
        ("https://api.deepseek.com", True),
        ("https://api.openai.com/v1", True),
        ("https://my-resource.openai.azure.com/openai/deployments/x", True),
        ("https://api.example.com", False),
        ("https://api.deepseek.com.evil.example", False),
        ("https://evil-openai.com", False),
        ("http://127.0.0.1:8080", False),
    ],
)
def test_supports_stream_usage_hosts(base_url, expected):
    cfg = ProviderConfig("t", base_url=base_url, model="m")
    assert _supports_stream_usage(cfg) is expected


class _FakeSSEResponse:
    def __init__(self, body: bytes):
        self.body = body
        self.pos = 0
        self.closed = False

    def read(self, size=4096):
        if self.pos >= len(self.body):
            return b""
        chunk = self.body[self.pos:self.pos + size]
        self.pos += len(chunk)
        return chunk

    def close(self):
        self.closed = True


def _sse_usage_body() -> bytes:
    return (
        b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
        b'data: {"choices":[],"usage":{"prompt_tokens":11,"completion_tokens":4,'
        b'"total_tokens":15,"prompt_tokens_details":{"cached_tokens":7}}}\n\n'
        b'data: [DONE]\n\n'
    )


def test_stream_adds_stream_options_only_for_supported_host_and_fills_usage_holder(monkeypatch):
    provider = OpenAICompatibleProvider()
    seen = []

    def fake_open(payload, config, accept):
        seen.append(payload)
        return _FakeSSEResponse(_sse_usage_body())

    monkeypatch.setattr(provider, "_open", fake_open)
    supported = ProviderConfig("t", base_url="https://api.deepseek.com", model="m")
    holder = []
    out = list(provider.stream(
        [{"role": "user", "content": "hi"}], supported, threading.Event(), usage_holder=holder))
    assert out == ["hi"]
    assert seen[-1]["stream_options"] == {"include_usage": True}
    assert holder == [{
        "prompt_tokens": 11,
        "completion_tokens": 4,
        "total_tokens": 15,
        "cached_tokens": 7,
    }]

    other = ProviderConfig("t", base_url="https://api.example.com", model="m")
    holder2 = []
    out2 = list(provider.stream(
        [{"role": "user", "content": "hi"}], other, threading.Event(), usage_holder=holder2))
    assert "stream_options" not in seen[-1]
    assert out2 == ["hi"]
    assert holder2[0]["cached_tokens"] == 7

    # 旧调用方不传 usage_holder 仍可用
    out3 = list(provider.stream([{"role": "user", "content": "hi"}], other, threading.Event()))
    assert out3 == ["hi"]


def _qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


class _UsageFakeProvider:
    def __init__(self, usage=None):
        self.usage = usage
        self.seen_usage_holder = False

    def stream(self, messages, config, cancel, response_holder=None, usage_holder=None):
        if usage_holder is not None:
            self.seen_usage_holder = True
        yield "hello"
        if usage_holder is not None and self.usage is not None:
            usage_holder.append(dict(self.usage))


def test_chat_service_emits_usage_before_finished_and_resets_on_next_send():
    from pet.chat.service import ChatService

    app = _qapp()
    usage = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12, "cached_tokens": 4}
    provider = _UsageFakeProvider(usage)
    service = ChatService(provider=provider)
    order = []
    usage_events = []
    finished = []
    service.usage.connect(lambda rid, data: (usage_events.append((rid, data)), order.append("usage")))
    service.finished.connect(lambda rid, text: (finished.append(text), order.append("finished")))
    cfg = ProviderConfig("t", name="t", base_url="http://invalid", model="m")

    rid = service.send([{"role": "user", "content": "hi"}], cfg)
    assert service.last_usage is None
    deadline = time.time() + 5.0
    while not finished and time.time() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()

    assert finished == ["hello"]
    assert provider.seen_usage_holder is True
    assert len(usage_events) == 1 and usage_events[0][0] == rid
    assert usage_events[0][1] == usage
    assert service.last_usage == usage
    assert service.last_usage is not usage_events[0][1]
    assert order.index("usage") < order.index("finished")

    provider.usage = None
    finished.clear()
    usage_events.clear()
    order.clear()
    service.send([{"role": "user", "content": "again"}], cfg)
    assert service.last_usage is None
    deadline = time.time() + 5.0
    while not finished and time.time() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    assert finished == ["hello"]
    assert usage_events == []
    assert service.last_usage is None

    service.shutdown()
    app.processEvents()


def test_chat_service_usage_ignores_non_current_request():
    from pet.chat.service import ChatService

    app = _qapp()
    service = ChatService(provider=_UsageFakeProvider())
    seen = []
    service.usage.connect(lambda rid, data: seen.append((rid, data)))
    service._request_id = "current"
    service._usage("other", {"prompt_tokens": 1})
    assert service.last_usage is None
    assert seen == []
    service._usage("current", {"prompt_tokens": 2})
    assert service.last_usage == {"prompt_tokens": 2}
    assert seen == [("current", {"prompt_tokens": 2})]
    service.shutdown()
    app.processEvents()
