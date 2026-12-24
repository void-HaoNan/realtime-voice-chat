# -*- coding: utf-8 -*-
"""GPT-SoVITS 权重同步：把设置页的 GPT/SoVITS 权重路径下发到本地 api_v2 服务。

api_v2 的 ``/tts`` 不接受权重路径参数，权重通过全局端点
``/set_gpt_weights?weights_path=...`` 与 ``/set_sovits_weights?weights_path=...``
切换。此前设置页的 ``voice_chat_tts_model_gpt`` / ``_model_sovits`` 只落配置、
运行期从未应用。这里按 ``(url, gpt_path, sovits_path)`` 组合在进程内只同步一次，
短超时（5 秒）、失败只记警告并允许下次重试，绝不阻塞或打崩语音服务启动。
"""
from __future__ import annotations

import logging
import threading
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("dsh-pet-standalone")

_SYNC_TIMEOUT = 5.0
_SYNCED: set[tuple[str, str, str]] = set()
_LOCK = threading.Lock()


def sync_gpt_sovits_weights(url, gpt_path="", sovits_path="", *, timeout: float = _SYNC_TIMEOUT,
                            opener=None, log_fn=None) -> bool:
    """调用权重端点一次；相同组合已成功过则直接返回 True（进程内缓存）。"""
    base = str(url or "").strip().rstrip("/")
    gpt = str(gpt_path or "").strip()
    sovits = str(sovits_path or "").strip()
    if not base or (not gpt and not sovits):
        return False
    key = (base, gpt, sovits)
    with _LOCK:
        if key in _SYNCED:
            return True
        _SYNCED.add(key)

    ok = True
    for endpoint, value in (("/set_gpt_weights", gpt), ("/set_sovits_weights", sovits)):
        if not value:
            continue
        query = urllib.parse.urlencode({"weights_path": value})
        target = f"{base}{endpoint}?{query}"
        try:
            req = urllib.request.Request(target, method="GET")
            if callable(opener):
                response = opener(req, timeout=timeout)
            else:
                response = urllib.request.urlopen(req, timeout=timeout)
            try:
                response.read(4096)
            except Exception:
                pass
            finally:
                close = getattr(response, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        pass
        except Exception as exc:
            ok = False
            message = f"本地 GPT-SoVITS 权重同步失败（{endpoint}）：{exc}"
            try:
                if callable(log_fn):
                    log_fn(f"[voice] {message}")
                else:
                    log.warning(message)
            except Exception:
                pass
            break
    if not ok:
        with _LOCK:
            _SYNCED.discard(key)
    return ok


def reset_weight_sync_cache() -> None:
    """测试用：清空已同步缓存。"""
    with _LOCK:
        _SYNCED.clear()


class WeightSyncedTts:
    """GptSovitsLocalTts 的透明代理：后台同步一次权重，首次 open_stream 前等待完成。

    未配置权重路径时不创建本代理（保持 ``isinstance(tts, GptSovitsLocalTts)``）。
    所有其它属性/方法经 ``__getattr__`` 原样委托给内层 TTS。
    """

    def __init__(self, inner, *, url, gpt_path="", sovits_path="",
                 timeout: float = _SYNC_TIMEOUT, log_fn=None):
        self._inner = inner
        self._weights_url = str(url or "")
        self._gpt_path = str(gpt_path or "")
        self._sovits_path = str(sovits_path or "")
        self._timeout = float(timeout)
        self._log_fn = log_fn
        self._sync_lock = threading.Lock()
        self._sync_done = threading.Event()
        self._sync_thread: threading.Thread | None = None
        self._start_sync()

    def _start_sync(self) -> None:
        with self._sync_lock:
            if self._sync_thread is not None:
                return
            def worker():
                try:
                    sync_gpt_sovits_weights(
                        self._weights_url,
                        self._gpt_path,
                        self._sovits_path,
                        timeout=self._timeout,
                        log_fn=self._log_fn,
                    )
                finally:
                    self._sync_done.set()

            thread = threading.Thread(target=worker, name="tts-weights-sync", daemon=True)
            self._sync_thread = thread
            try:
                thread.start()
            except Exception:
                self._sync_thread = None
                self._sync_done.set()

    def open_stream(self, *args, **kwargs):
        self._wait_synced()
        return self._inner.open_stream(*args, **kwargs)

    def warmup(self, *args, **kwargs):
        self._wait_synced()
        return self._inner.warmup(*args, **kwargs)

    def _wait_synced(self):
        if not self._sync_done.is_set():
            self._sync_done.wait(timeout=self._timeout + 0.5)

    def __getattr__(self, name):
        inner = self.__dict__.get("_inner")
        if inner is None:
            raise AttributeError(name)
        return getattr(inner, name)
