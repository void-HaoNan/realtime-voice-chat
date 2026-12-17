# -*- coding: utf-8 -*-
"""ASR provider：豆包云流式（WS）实现，本地外部服务留缝（阶段 8）。

协议与生命周期改写自用户 douyin-live 实测实现（asr_doubao_stream.py / asr_stream.py，
2026-11-08/11-17 实测结论），不照搬 Amadeus（AGPL）：
- wss://openspeech.bytedance.com/api/v3/sauc/bigmodel，X-Api-Key + X-Api-Resource-Id；
- 4 字节头 + 4 字节长度 + payload；请求帧 JSON+gzip，音频帧裸 PCM 16k/16bit/mono 100ms；
- 断句看 utterances[].definite；end_window_size=800 实测人声结束约 0.31s 出终句；
- 错误帧可能 flags=0 却带序号：布局靠「长度字段==剩余字节」校验，不靠 flags 猜；
- 按时长计费：调用方必须在没人说话时 stop() 关会话（能量端点门控）。

顶层只 import stdlib；aiohttp 惰性到会话线程内（架构守卫口径同 pet/tts）。
关闭路径全部有超时上限（排空/EOS/终句/关闭），stop() 后会话线程不泄漏。
"""
from __future__ import annotations

import asyncio
import gzip
import json
import queue
import struct
import threading
import uuid

URL = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel"
RESOURCE = "volc.seedasr.sauc.duration"
SAMPLE_RATE = 16000

_PROTOCOL_VERSION = 0b0001
_HEADER_SIZE_CODE = 0b0001
MSG_FULL_CLIENT_REQUEST = 0b0001
MSG_AUDIO_ONLY = 0b0010
MSG_FULL_SERVER_RESPONSE = 0b1001
MSG_ERROR = 0b1111
FLAG_NO_SEQUENCE = 0b0000
FLAG_POSITIVE_SEQUENCE = 0b0001
FLAG_LAST_PACKET = 0b0010
FLAG_LAST_NEGATIVE = 0b0011
SERIALIZATION_NONE = 0b0000
SERIALIZATION_JSON = 0b0001
COMPRESSION_NONE = 0b0000
COMPRESSION_GZIP = 0b0001

CONNECT_TIMEOUT = 10.0
EOS_TIMEOUT = 2.0
SEND_LINGER = 1.0
DRAIN_TIMEOUT = 4.0
CLOSE_TIMEOUT = 2.0
JOIN_TIMEOUT = SEND_LINGER + EOS_TIMEOUT + DRAIN_TIMEOUT + CLOSE_TIMEOUT + 1.0


class AsrUnavailable(RuntimeError):
    """ASR 不可用（无 key/建连失败/协议拒绝），消息附原因。"""


def frame(msg_type: int, flags: int, serialization: int, compression: int,
          payload: bytes = b"") -> bytes:
    """拼一帧：4 字节头 + 4 字节长度 + payload。"""
    header = struct.pack("BBBB", (_PROTOCOL_VERSION << 4) | _HEADER_SIZE_CODE,
                         (msg_type << 4) | flags,
                         (serialization << 4) | compression, 0)
    return header + struct.pack(">I", len(payload)) + payload


def _layout(raw: bytes) -> tuple:
    """定位帧载荷，返回 (载荷起点, 序号, 长度, 压缩标志)。

    长度字段必须与剩余字节精确相等才算命中；带序号 flags 优先 8 字节布局，
    否则优先 4 字节布局；另一位置作有校验的兜底（flags=0 带序号错误帧实测坑）。
    """
    if len(raw) < 8:
        return 4, None, 0, COMPRESSION_NONE
    flags = raw[1] & 0x0F
    compression = raw[2] & 0x0F
    prefer_sequence = flags in (FLAG_POSITIVE_SEQUENCE, FLAG_LAST_NEGATIVE)
    order = (8, 4) if prefer_sequence else (4, 8)
    for offset in order:
        if len(raw) < offset + 4:
            continue
        size = struct.unpack(">I", raw[offset:offset + 4])[0]
        if size == len(raw) - offset - 4:
            sequence = (struct.unpack(">i", raw[4:8])[0]
                        if offset == 8 else None)
            return offset, sequence, size, compression
    offset = order[0]
    if len(raw) < offset + 4:
        offset = 4
    sequence = struct.unpack(">i", raw[4:8])[0] if offset == 8 else None
    size = (struct.unpack(">I", raw[offset:offset + 4])[0]
            if len(raw) >= offset + 4 else 0)
    return offset, sequence, size, compression


def parse_frame(raw: bytes) -> tuple:
    """拆一帧，返回 (消息类型, 标志, 序号, JSON 数据或 None)。"""
    if len(raw) < 8:
        return 0, 0, None, None
    header = raw[:4]
    msg_type = (header[1] >> 4) & 0x0F
    flags = header[1] & 0x0F
    serialization = (header[2] >> 4) & 0x0F
    offset, sequence, size, compression = _layout(raw)
    payload = raw[offset + 4: offset + 4 + size]
    if compression == COMPRESSION_GZIP and payload:
        payload = gzip.decompress(payload)
    data = None
    if serialization == SERIALIZATION_JSON and payload:
        try:
            data = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            data = None
    return msg_type, flags, sequence, data


def utterances(payload: dict) -> list:
    """从一帧响应取 (文本, 是否终句)；中间结果与终句都在里面。"""
    result = (payload or {}).get("result") or {}
    found = []
    for item in result.get("utterances") or []:
        text = str(item.get("text") or "").strip()
        if text:
            found.append((text, bool(item.get("definite"))))
    if not found:
        text = str(result.get("text") or "").strip()
        if text:
            found.append((text, False))
    return found


def describe_error(raw: bytes, parsed) -> str:
    """错误帧 → 一句话：已解析 JSON → gzip 解压 → UTF-8 原文 → 十六进制兜底。"""
    if isinstance(parsed, dict):
        for key in ("error", "message", "code"):
            if parsed.get(key):
                return f"{key}={str(parsed[key])[:160]}"
        return str(parsed)[:200]
    offset, _sequence, size, compression = _layout(raw)
    payload = raw[offset + 4: offset + 4 + size] if len(raw) >= offset + 4 else b""
    if not payload:
        return f"未知错误帧（{len(raw)} 字节）"
    if compression == COMPRESSION_GZIP:
        try:
            body = gzip.decompress(payload).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 - 压缩帧解不开退回十六进制
            return payload[:60].hex()
        return body.strip()[:200] if body.strip() else payload[:60].hex()
    body = payload.decode("utf-8", "replace")
    if body.strip():
        return body.strip()[:200]
    return payload[:60].hex()


class DoubaoCloudAsr:
    """一个豆包流式会话：start() 建连，feed() 推 PCM，stop() 收尾。

    回调在识别线程里跑，别在回调里做重活（调用方往队列塞事件）。
    建连失败 start() 抛 AsrUnavailable；重复 start 直接返回（一会话一消费者）。
    """

    name = "豆包流式识别"

    def __init__(self, api_key: str, *, url: str = URL, resource: str = RESOURCE,
                 end_window_size: int = 800, on_partial=None, on_final=None,
                 on_error=None, log=print, tag: str = "语音对话"):
        self._api_key = str(api_key or "").strip()
        self._url = url
        self._resource = resource
        self._end_window_size = int(end_window_size)
        self._on_partial = on_partial
        self._on_final = on_final
        self._on_error = on_error
        self._log = log
        self._tag = tag
        self._queue: queue.Queue = queue.Queue()
        self._ready = threading.Event()
        self._connected = threading.Event()
        self._start_error = ""
        self._start_finished = threading.Event()
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_final = ""
        self._start_lock = threading.Lock()
        self._started = False
        self._stop_requested = threading.Event()
        self._terminated = threading.Event()
        self._wake_lock = threading.Lock()
        self._woken = False
        self._error_lock = threading.Lock()
        self._error_reported = False

    def availability(self) -> str:
        return "ok" if self._api_key else "no_key"

    # ---- 对外动作 ----
    def start(self, timeout: float = CONNECT_TIMEOUT) -> None:
        if not self._api_key:
            self._shutdown()
            raise AsrUnavailable("没有豆包 API Key（设置 → 语音对话 填密钥）")
        with self._start_lock:
            if self._closed.is_set():
                raise AsrUnavailable(f"{self.name}已关闭，不能重新 start")
            if self._started:
                return
            self._started = True
            self._thread = threading.Thread(target=self._run, name=self.name, daemon=True)
            self._thread.start()
        if not self._ready.wait(timeout):
            self._shutdown()
            raise AsrUnavailable(f"{self.name}连接超时")
        if self._closed.is_set():
            self._start_finished.wait(1.0)
        if self._start_error:
            self._shutdown()
            raise AsrUnavailable(self._start_error)
        if self._closed.is_set():
            raise AsrUnavailable(f"{self.name}在启动过程中已关闭")

    def feed(self, pcm: bytes) -> None:
        if pcm and not self._closed.is_set():
            self._queue.put(bytes(pcm))

    def stop(self) -> None:
        self._stop_requested.set()
        self._shutdown()

    def join(self, timeout: float = JOIN_TIMEOUT) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def is_closed(self) -> bool:
        return self._closed.is_set()

    # ---- 回调 ----
    def _emit_partial(self, text: str) -> None:
        if text and callable(self._on_partial):
            self._on_partial(text)

    def _emit_final(self, text: str) -> None:
        if not text or text == self._last_final:
            return
        self._last_final = text
        if callable(self._on_final):
            self._on_final(text)

    def _notify_error(self, error) -> None:
        with self._error_lock:
            if self._error_reported:
                return
            self._error_reported = True
        if callable(self._on_error):
            self._on_error(error)

    def _fail(self, message: str) -> None:
        self._log(f"[{self._tag}] {self.name}报错：{message}")
        self._notify_error(message)

    def _shutdown(self) -> None:
        self._closed.set()
        self._terminated.set()
        self._ready.set()
        with self._wake_lock:
            if self._woken:
                return
            self._woken = True
        self._queue.put(None)

    # ---- 协议钩子 ----
    def _request(self) -> dict:
        return {
            "user": {"uid": "realtime-voice-chat"},
            "audio": {"format": "pcm", "rate": SAMPLE_RATE, "bits": 16, "channel": 1},
            "request": {
                "model_name": "bigmodel",
                "enable_itn": True,
                "enable_punc": True,
                "show_utterances": True,
                "result_type": "single",
                "end_window_size": self._end_window_size,
            },
        }

    async def _open(self) -> tuple[str, dict]:
        headers = {
            "X-Api-Key": self._api_key,
            "X-Api-Resource-Id": self._resource,
            "X-Api-Request-Id": str(uuid.uuid4()),
            "X-Api-Sequence": "-1",
        }
        return self._url, headers

    async def _handshake(self, ws) -> None:
        import aiohttp
        body = gzip.compress(json.dumps(self._request()).encode("utf-8"))
        await ws.send_bytes(frame(MSG_FULL_CLIENT_REQUEST, FLAG_NO_SEQUENCE,
                                  SERIALIZATION_JSON, COMPRESSION_GZIP, body))
        first = await ws.receive(timeout=CONNECT_TIMEOUT)
        if first.type != aiohttp.WSMsgType.BINARY:
            kind = getattr(first.type, "name", str(first.type))
            detail = str(getattr(first, "data", ""))[:120]
            raise RuntimeError(f"豆包握手收到 {kind} 帧，不是二进制响应：{detail}")
        msg_type, _flags, _seq, hello = parse_frame(first.data)
        if msg_type == MSG_ERROR:
            raise RuntimeError(f"豆包拒绝：{describe_error(first.data, hello)}")
        if hello and hello.get("error"):
            raise RuntimeError(f"豆包拒绝：{str(hello['error'])[:120]}")

    async def _send_audio(self, ws, chunk: bytes) -> None:
        await ws.send_bytes(frame(MSG_AUDIO_ONLY, FLAG_NO_SEQUENCE,
                                  SERIALIZATION_NONE, COMPRESSION_NONE, chunk))

    async def _send_eos(self, ws) -> None:
        await ws.send_bytes(frame(MSG_AUDIO_ONLY, FLAG_LAST_PACKET,
                                  SERIALIZATION_NONE, COMPRESSION_NONE))

    async def _handle(self, message) -> bool:
        import aiohttp
        if message.type != aiohttp.WSMsgType.BINARY:
            return False
        msg_type, _flags, _seq, data = parse_frame(message.data)
        if msg_type == MSG_ERROR:
            detail = describe_error(message.data, data)
            self._log(f"[{self._tag}] 服务端报错：{detail}")
            self._notify_error(RuntimeError(detail))
            return True
        if msg_type != MSG_FULL_SERVER_RESPONSE or not data:
            return False
        for text, definite in utterances(data):
            if definite:
                self._emit_final(text)
            else:
                self._emit_partial(text)
        return False

    # ---- 线程 + asyncio 壳 ----
    def _run(self) -> None:
        try:
            asyncio.run(self._main())
        except Exception as error:  # noqa: BLE001 - 线程异常交回 start()/on_error
            if not self._connected.is_set():
                self._start_error = f"{type(error).__name__}: {str(error)[:120]}"
            elif self._stop_requested.is_set():
                self._log(f"[{self._tag}] {self.name}关闭时中断："
                          f"{type(error).__name__} {str(error)[:100]}")
            else:
                self._log(f"[{self._tag}] {self.name}断开：{type(error).__name__} {str(error)[:100]}")
                self._notify_error(error)
        finally:
            self._ready.set()
            self._shutdown()
            self._start_finished.set()

    async def _main(self) -> None:
        import aiohttp
        tasks: list[asyncio.Task] = []
        try:
            url, headers = await self._open()
            timeout = aiohttp.ClientTimeout(total=None, sock_connect=CONNECT_TIMEOUT)
            async with (aiohttp.ClientSession(timeout=timeout) as http,
                        http.ws_connect(url, headers=headers, max_msg_size=0,
                                        timeout=aiohttp.ClientWSTimeout(
                                            ws_close=CLOSE_TIMEOUT)) as ws):
                stopper = asyncio.create_task(asyncio.to_thread(self._terminated.wait))
                tasks.append(stopper)
                handshake = asyncio.create_task(self._handshake(ws))
                tasks.append(handshake)
                done, _ = await asyncio.wait(
                    {handshake, stopper}, return_when=asyncio.FIRST_COMPLETED)
                if stopper in done:
                    return
                handshake.result()
                if self._closed.is_set():
                    return
                self._connected.set()
                self._ready.set()
                receiver = asyncio.create_task(self._receive(ws))
                tasks.append(receiver)
                sender = asyncio.create_task(self._send_loop(ws))
                tasks.append(sender)
                done, _ = await asyncio.wait(
                    {receiver, sender, stopper}, return_when=asyncio.FIRST_COMPLETED)
                if self._stop_requested.is_set() or stopper in done:
                    await self._graceful_stop(ws, sender, receiver)
                elif receiver in done:
                    receiver.result()
                else:
                    sender.result()
                    await self._graceful_stop(ws, sender, receiver)
        finally:
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self._shutdown()

    async def _graceful_stop(self, ws, sender, receiver) -> None:
        """主动 stop：排空发送 → EOS（有超时）→ 等终句（有上限）。"""
        if not sender.done():
            try:
                await asyncio.wait_for(asyncio.shield(sender), timeout=SEND_LINGER)
            except Exception:  # noqa: BLE001, S110 - 发送异常下面统一记录
                pass
        if sender.done():
            if not sender.cancelled():
                error = sender.exception()
                if error is not None:
                    self._log(f"[{self._tag}] {self.name}收尾时发送已中断："
                              f"{type(error).__name__} {str(error)[:80]}")
        else:
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
        try:
            await asyncio.wait_for(self._send_eos(ws), timeout=EOS_TIMEOUT)
        except Exception as error:  # noqa: BLE001 - EOS 发不出也要继续关
            self._log(f"[{self._tag}] {self.name}收尾帧未发出："
                      f"{type(error).__name__} {str(error)[:80]}")
        try:
            await asyncio.wait_for(receiver, timeout=DRAIN_TIMEOUT)
        except TimeoutError:
            self._log(f"[{self._tag}] {self.name}在 {DRAIN_TIMEOUT:g} 秒内没等到终句，关闭")
            receiver.cancel()
        except Exception as error:  # noqa: BLE001 - 收尾接收异常只记录不误报
            self._log(f"[{self._tag}] {self.name}收尾时接收结束："
                      f"{type(error).__name__} {str(error)[:80]}")
            receiver.cancel()

    async def _send_loop(self, ws) -> None:
        loop = asyncio.get_running_loop()
        while True:
            chunk = await loop.run_in_executor(None, self._queue.get)
            if chunk is None:
                return
            await self._send_audio(ws, chunk)

    async def _receive(self, ws) -> None:
        import aiohttp
        async for message in ws:
            if message.type == aiohttp.WSMsgType.ERROR:
                detail = getattr(message, "data", "")
                raise RuntimeError(f"WebSocket 错误：{str(detail)[:120]}")
            if message.type in (aiohttp.WSMsgType.CLOSE,
                                aiohttp.WSMsgType.CLOSING,
                                aiohttp.WSMsgType.CLOSED):
                return
            if await self._handle(message):
                return