from __future__ import annotations

import http.server
import json
import socket
import threading

import pytest

from pet.chat import providers
from pet.chat.http_pool import ConnectionPool
from pet.chat.models import ProviderConfig
from pet.chat.providers import OpenAICompatibleProvider, ProviderError


def _sse_body(text: str = "ok", usage=None) -> bytes:
    chunks = [
        b"data: " + json.dumps({"choices": [{"delta": {"content": text}}]}).encode("utf-8") + b"\n\n",
    ]
    if usage is not None:
        chunks.append(
            b"data: " + json.dumps({"choices": [], "usage": usage}).encode("utf-8") + b"\n\n")
    chunks.append(b"data: [DONE]\n\n")
    return b"".join(chunks)


class _KeepAliveServer:
    """本地 HTTP/1.1 keep-alive 端点，记录连接数与请求的客户端源端口。"""

    def __init__(self, responder=None):
        self.requests: list[dict] = []
        self.connections = 0
        self.client_ports: list[int] = []
        self.connection_event = threading.Event()
        self.lock = threading.Lock()
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self):
                with outer.lock:
                    outer.connections += 1
                    outer.client_ports.append(self.client_address[1])
                outer.connection_event.set()
                super().setup()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length)
                with outer.lock:
                    outer.requests.append({
                        "path": self.path,
                        "body": raw,
                        "client_port": self.client_address[1],
                    })
                    index = len(outer.requests)
                if responder is not None:
                    responder(self, index, raw)
                    return
                out = _sse_body("ok", {
                    "prompt_tokens": 5,
                    "completion_tokens": 2,
                    "total_tokens": 7,
                    "prompt_tokens_details": {"cached_tokens": 3},
                })
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"


def _cfg(url: str, **kw) -> ProviderConfig:
    return ProviderConfig("t", name="t", base_url=url, model="m", **kw)


class _FakeSSEResponse:
    def __init__(self, body: bytes = b"", *, chunks=None):
        self._chunks = list(chunks) if chunks is not None else [body]
        self.closed = False

    def read(self, size=4096):
        if not self._chunks:
            return b""
        return self._chunks.pop(0)

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def _clean_pool():
    providers.close_http_pool()
    yield
    providers.close_http_pool()


@pytest.fixture
def no_proxy(monkeypatch):
    monkeypatch.setattr(providers.urllib.request, "getproxies", lambda: {})
    monkeypatch.setattr(providers.urllib.request, "proxy_bypass", lambda host: False)


def test_pool_reuses_tcp_connection_across_two_streams(no_proxy):
    with _KeepAliveServer() as srv:
        provider = OpenAICompatibleProvider()
        cfg = _cfg(srv.url)
        holder1, holder2, responses = [], [], []
        out1 = list(provider.stream(
            [{"role": "user", "content": "a"}], cfg, threading.Event(),
            response_holder=responses, usage_holder=holder1))
        out2 = list(provider.stream(
            [{"role": "user", "content": "b"}], cfg, threading.Event(),
            usage_holder=holder2))
        assert out1 == ["ok"] and out2 == ["ok"]
        assert holder1[0]["cached_tokens"] == 3
        assert holder2[0]["cached_tokens"] == 3
        assert responses[0].status == 200
        assert responses[0].getcode() == 200
        assert responses[0].headers.get("Content-Type") == "text/event-stream"
        assert responses[0].closed is True
        assert len(srv.requests) == 2
        assert srv.connections == 1
        assert srv.requests[0]["client_port"] == srv.requests[1]["client_port"]
        provider.close()


def test_connection_pool_bounded_checkout_release_and_close_all():
    with _KeepAliveServer() as srv:
        port = srv.server.server_address[1]
        pool = ConnectionPool(max_idle_per_key=1, max_idle_total=1)
        c1 = pool.checkout("http", "127.0.0.1", port, timeout=2.0)
        assert c1.reused is False
        pool.release(c1)
        assert pool.idle_count == 1
        c2 = pool.checkout("http", "127.0.0.1", port, timeout=2.0)
        assert c2.reused is True
        c3 = pool.checkout("http", "127.0.0.1", port, timeout=2.0, reuse=False)
        assert c3.reused is False
        pool.release(c2)
        assert pool.idle_count == 1
        pool.release(c3)
        assert pool.idle_count == 1
        pool.close_all()
        assert pool.idle_count == 0


def test_monkeypatched_urlopen_bypasses_pool(monkeypatch):
    calls = []

    def fake_urlopen(req, *args, **kwargs):
        calls.append(req.full_url)
        return _FakeSSEResponse(_sse_body("via-urlopen"))

    monkeypatch.setattr(providers.urllib.request, "urlopen", fake_urlopen)
    provider = OpenAICompatibleProvider()
    out = list(provider.stream(
        [{"role": "user", "content": "hi"}], _cfg("http://127.0.0.1:9"), threading.Event()))
    assert out == ["via-urlopen"]
    assert calls == ["http://127.0.0.1:9/v1/chat/completions"]


def test_proxy_env_variable_falls_back_to_urlopen(monkeypatch):
    calls = []

    def fake_urlopen(req, timeout=None, context=None):
        calls.append(req.full_url)
        return _FakeSSEResponse(_sse_body("via-urlopen"))

    monkeypatch.setattr(providers, "_urlopen", fake_urlopen)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setattr(providers.urllib.request, "proxy_bypass", lambda host: False)
    provider = OpenAICompatibleProvider()
    out = list(provider.stream(
        [{"role": "user", "content": "hi"}], _cfg("http://api.example.com"), threading.Event()))
    assert out == ["via-urlopen"]
    assert calls == ["http://api.example.com/v1/chat/completions"]


def test_proxy_bypass_host_can_use_pool(monkeypatch):
    monkeypatch.setattr(providers.urllib.request, "getproxies",
                        lambda: {"http": "http://127.0.0.1:9"})
    monkeypatch.setattr(providers.urllib.request, "proxy_bypass", lambda host: host == "127.0.0.1")
    with _KeepAliveServer() as srv:
        provider = OpenAICompatibleProvider()
        out = list(provider.stream(
            [{"role": "user", "content": "hi"}], _cfg(srv.url), threading.Event()))
        assert out == ["ok"]
        assert len(srv.requests) == 1
        provider.close()


def test_stale_reused_connection_is_retried_with_new_connection(no_proxy):
    first_sent = threading.Event()
    allow_close = threading.Event()
    closed_first = threading.Event()

    def responder(handler, index, raw):
        out = _sse_body("ok")
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Content-Length", str(len(out)))
        handler.end_headers()
        handler.wfile.write(out)
        handler.wfile.flush()
        if index == 1:
            first_sent.set()
            allow_close.wait(5.0)
            handler.close_connection = True
            try:
                handler.connection.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                handler.connection.close()
            except Exception:
                pass
            closed_first.set()

    with _KeepAliveServer(responder) as srv:
        provider = OpenAICompatibleProvider()
        cfg = _cfg(srv.url)
        out1 = list(provider.stream(
            [{"role": "user", "content": "a"}], cfg, threading.Event()))
        assert out1 == ["ok"]
        assert first_sent.wait(2.0)
        assert provider._pool.idle_count == 1
        allow_close.set()
        assert closed_first.wait(2.0)
        out2 = list(provider.stream(
            [{"role": "user", "content": "b"}], cfg, threading.Event()))
        assert out2 == ["ok"]
        assert len(srv.requests) == 2
        assert srv.connections == 2
        assert srv.requests[0]["client_port"] != srv.requests[1]["client_port"]
        provider.close()


def test_pool_failure_falls_back_to_urlopen(no_proxy, monkeypatch):
    calls = []

    def fake_urlopen(req, timeout, context):
        calls.append(req.full_url)
        return _FakeSSEResponse(_sse_body("fallback"))

    monkeypatch.setattr(providers, "_urlopen", fake_urlopen)
    pool = ConnectionPool()

    def boom(*args, **kwargs):
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(pool, "checkout", boom)
    provider = OpenAICompatibleProvider(pool=pool)
    out = list(provider.stream(
        [{"role": "user", "content": "hi"}], _cfg("http://127.0.0.1:1"), threading.Event()))
    assert out == ["fallback"]
    assert calls == ["http://127.0.0.1:1/v1/chat/completions"]


def test_pool_http_error_maps_to_provider_error(no_proxy):
    def responder(handler, index, raw):
        out = json.dumps({"error": {"message": "bad key"}}).encode("utf-8")
        handler.send_response(401)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(out)))
        handler.end_headers()
        handler.wfile.write(out)

    with _KeepAliveServer(responder) as srv:
        provider = OpenAICompatibleProvider()
        with pytest.raises(ProviderError) as excinfo:
            list(provider.stream(
                [{"role": "user", "content": "hi"}], _cfg(srv.url), threading.Event()))
        assert excinfo.value.status == 401
        assert "HTTP 401" in str(excinfo.value)
        assert "bad key" in str(excinfo.value)
        assert provider._pool.idle_count == 0
        provider.close()


def test_warmup_connects_and_reuses_connection(no_proxy):
    with _KeepAliveServer() as srv:
        provider = OpenAICompatibleProvider()
        cfg = _cfg(srv.url)
        assert provider.warmup(cfg, timeout=2.0) is True
        assert srv.connection_event.wait(2.0)
        assert srv.connections == 1
        assert provider._pool.idle_count == 1
        out = list(provider.stream(
            [{"role": "user", "content": "hi"}], cfg, threading.Event()))
        assert out == ["ok"]
        assert len(srv.requests) == 1
        assert srv.connections == 1
        assert srv.requests[0]["client_port"] == srv.client_ports[0]
        provider.close()


def test_warmup_returns_false_on_proxy_and_bad_targets(monkeypatch):
    provider = OpenAICompatibleProvider()
    monkeypatch.setattr(providers.urllib.request, "getproxies",
                        lambda: {"https": "http://127.0.0.1:9"})
    monkeypatch.setattr(providers.urllib.request, "proxy_bypass", lambda host: False)
    assert provider.warmup(_cfg("https://api.example.com", verify_ssl=False), timeout=0.5) is False
    monkeypatch.setattr(providers.urllib.request, "getproxies", lambda: {})
    assert provider.warmup(_cfg("not-a-url"), timeout=0.5) is False
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    assert provider.warmup(_cfg(f"http://127.0.0.1:{port}"), timeout=0.5) is False
    monkeypatch.setattr(providers.urllib.request, "urlopen", lambda *a, **k: None)
    assert provider.warmup(_cfg("http://127.0.0.1:1"), timeout=0.5) is False
