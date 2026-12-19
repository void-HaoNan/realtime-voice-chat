"""线程安全的有界 HTTP keep-alive 连接池（仅标准库）。

只负责空闲连接的保存/复用/关闭；请求发送与响应包装由调用方（providers）完成。
连接使用 ``http.client.HTTPConnection`` / ``HTTPSConnection``，SSL 上下文由调用方
注入，避免本模块反向 import providers 造成循环依赖。
"""
from __future__ import annotations

import http.client
import ssl
import threading
import time
from collections import deque


def _close_quietly(conn) -> None:
    try:
        conn.close()
    except Exception:
        pass


class PooledConnection:
    """从池中取出的连接句柄；``reused`` 表示是否复用自空闲池。"""

    def __init__(self, key, conn, reused: bool, pool: "ConnectionPool"):
        self.key = key
        self.conn = conn
        self.reused = reused
        self._pool = pool
        self._lock = threading.Lock()
        self._finished = False

    def _take(self) -> bool:
        with self._lock:
            if self._finished:
                return False
            self._finished = True
            return True

    def close(self) -> None:
        """丢弃连接（不再归还池）。"""
        if not self._take():
            return
        _close_quietly(self.conn)

    def release(self) -> bool:
        """归还连接；池满或连接已断开时关闭并返回 False。"""
        if not self._take():
            return False
        return self._pool._put(self.key, self.conn)


class ConnectionPool:
    """按 (scheme, host, port, ssl 标识) 分桶的有界空闲连接池。"""

    def __init__(self, max_idle_per_key: int = 2, max_idle_total: int = 8,
                 idle_timeout: float = 60.0, clock=None):
        self._lock = threading.Lock()
        self._idle: dict[tuple, deque] = {}
        self._idle_total = 0
        self._max_idle_per_key = max(1, int(max_idle_per_key))
        self._max_idle_total = max(1, int(max_idle_total))
        self._idle_timeout = float(idle_timeout)
        self._clock = clock or time.monotonic

    @staticmethod
    def _make_key(scheme: str, host: str, port: int, ssl_context, ssl_key):
        if scheme == "https":
            tag = ("ssl", ssl_key if ssl_key is not None else (id(ssl_context) if ssl_context is not None else 0))
        else:
            tag = None
        return (scheme.lower(), host.lower(), int(port), tag)

    @property
    def idle_count(self) -> int:
        with self._lock:
            return self._idle_total

    def _prune_locked(self, now: float, close_list: list) -> None:
        if self._idle_timeout <= 0:
            return
        for key in list(self._idle):
            bucket = self._idle.get(key)
            if not bucket:
                self._idle.pop(key, None)
                continue
            kept = deque()
            for conn, ts in bucket:
                if now - ts > self._idle_timeout:
                    close_list.append(conn)
                    self._idle_total -= 1
                else:
                    kept.append((conn, ts))
            if kept:
                self._idle[key] = kept
            else:
                self._idle.pop(key, None)

    @staticmethod
    def _alive(conn) -> bool:
        sock = getattr(conn, "sock", None)
        if sock is None:
            return False
        try:
            return sock.fileno() >= 0
        except Exception:
            return False

    def checkout(self, scheme: str, host: str, port: int, *, ssl_context=None,
                 timeout=None, ssl_key=None, reuse: bool = True) -> PooledConnection:
        scheme = str(scheme).lower()
        host = str(host).lower()
        port = int(port)
        key = self._make_key(scheme, host, port, ssl_context, ssl_key)
        close_list: list = []
        chosen = None
        now = self._clock()
        if reuse:
            with self._lock:
                self._prune_locked(now, close_list)
                bucket = self._idle.get(key)
                while bucket:
                    conn, _ts = bucket.pop()
                    self._idle_total -= 1
                    if self._alive(conn):
                        chosen = conn
                        break
                    close_list.append(conn)
                if bucket is not None and not bucket:
                    self._idle.pop(key, None)
        for conn in close_list:
            _close_quietly(conn)
        if chosen is not None:
            try:
                if timeout is not None:
                    chosen.timeout = timeout
                    if chosen.sock is not None:
                        chosen.sock.settimeout(timeout)
                return PooledConnection(key, chosen, True, self)
            except Exception:
                _close_quietly(chosen)
        if scheme == "https":
            if ssl_context is None:
                ssl_context = ssl.create_default_context()
            conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ssl_context)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            conn.connect()
        except Exception:
            _close_quietly(conn)
            raise
        return PooledConnection(key, conn, False, self)

    def _put(self, key, conn) -> bool:
        if not self._alive(conn):
            _close_quietly(conn)
            return False
        now = self._clock()
        close_list: list = []
        stored = False
        with self._lock:
            self._prune_locked(now, close_list)
            bucket = self._idle.setdefault(key, deque())
            if len(bucket) >= self._max_idle_per_key or self._idle_total >= self._max_idle_total:
                if not bucket:
                    self._idle.pop(key, None)
                stored = False
            else:
                bucket.append((conn, now))
                self._idle_total += 1
                stored = True
        for stale in close_list:
            _close_quietly(stale)
        if not stored:
            _close_quietly(conn)
        return stored

    def release(self, pooled: PooledConnection) -> bool:
        if not isinstance(pooled, PooledConnection):
            raise TypeError("release() expects a PooledConnection")
        return pooled.release()

    def close_all(self) -> None:
        with self._lock:
            items: list = []
            for bucket in self._idle.values():
                for conn, _ts in bucket:
                    items.append(conn)
            self._idle.clear()
            self._idle_total = 0
        for conn in items:
            _close_quietly(conn)


class PooledHTTPResponse:
    """把 ``http.client.HTTPResponse`` 包装成类 urllib response。

    支持 ``read(n)`` / ``close()`` / 上下文管理器 / ``status`` / ``headers`` 等。
    只有响应体完整读完后 ``close()`` 才把连接归还池；中途关闭、异常或连接已断开
    则丢弃连接。
    """

    def __init__(self, pooled: PooledConnection, response, *, url: str = ""):
        self._pooled = pooled
        self._response = response
        self._url = url
        self._lock = threading.Lock()
        self._closed = False
        self._complete = False
        self._discard = False
        self.status = getattr(response, "status", None)
        self.reason = getattr(response, "reason", "")
        self.headers = getattr(response, "headers", None)
        self.msg = self.headers

    def _mark_after_read(self, data, amt) -> None:
        with self._lock:
            if self._closed:
                return
            resp = self._response
            try:
                isclosed = resp.isclosed()
            except Exception:
                isclosed = False
            length = getattr(resp, "length", None)
            remaining = length not in (None, 0)
            unbounded = amt is None or (isinstance(amt, int) and amt > 0)
            eof = unbounded and data == b""
            if isclosed:
                if remaining:
                    self._discard = True
                elif eof or length == 0 or getattr(resp, "chunked", False):
                    self._complete = True
            elif eof and length in (None, 0):
                self._complete = True

    def read(self, amt=None):
        with self._lock:
            if self._closed:
                return b""
        try:
            if amt is None:
                data = self._response.read()
            else:
                data = self._response.read(amt)
        except Exception:
            with self._lock:
                self._discard = True
            raise
        self._mark_after_read(data, amt)
        return data

    def readline(self, limit=-1):
        with self._lock:
            if self._closed:
                return b""
        try:
            data = self._response.readline(limit)
        except Exception:
            with self._lock:
                self._discard = True
            raise
        self._mark_after_read(data, None if limit is None or limit < 0 else limit)
        return data

    def readinto(self, b):
        with self._lock:
            if self._closed:
                return 0
        try:
            n = self._response.readinto(b)
        except Exception:
            with self._lock:
                self._discard = True
            raise
        self._mark_after_read(bytes(b[:n]) if n else b"", len(b))
        return n

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            reusable = self._complete and not self._discard
        resp = self._response
        try:
            resp.close()
        except Exception:
            pass
        if reusable and not getattr(resp, "will_close", False) and ConnectionPool._alive(self._pooled.conn):
            try:
                if self._pooled.release():
                    return
            except Exception:
                pass
        self._pooled.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def getcode(self):
        return self.status

    def info(self):
        return self.headers

    def getheaders(self):
        if self.headers is None:
            return []
        try:
            return list(self.headers.items())
        except Exception:
            return []

    def geturl(self) -> str:
        return self._url

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed
