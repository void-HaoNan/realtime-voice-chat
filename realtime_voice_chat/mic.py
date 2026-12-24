# -*- coding: utf-8 -*-
"""麦克风采集：ctypes winmm waveIn，纯 stdlib，零新依赖。

格式固定 16k/单声道/PCM16/100ms 帧（3200B），与豆包流式 ASR 的音频帧约定一致。
多缓冲轮转（4×100ms），WIM_DATA 回调里拷贝入队并重新挂缓冲；另留 400ms 预录环，
speech_start 时先喂预录再喂活帧，防吞字首（Amadeus/旧桌宠 Silero 预录同思路）。

硬件路径（open/回调/采集）由 headless 脚本与用户亲测覆盖；本模块的结构体、
预录环、失败路径有单测（tests/test_voice_chat_mic.py）。
"""
from __future__ import annotations

import ctypes
import queue
import threading
from collections import deque

SAMPLE_RATE = 16000
CHANNELS = 1
BITS = 16
FRAME_MS = 100
FRAME_BYTES = SAMPLE_RATE * CHANNELS * (BITS // 8) * FRAME_MS // 1000  # 3200
PREROLL_MS = 400
_BUFFER_COUNT = 4

_CALLBACK_FUNCTION = 0x30000
# 缓冲完成消息：本机 Win11 实测回调收到 0x3C0（MM_WIM_DATA 旧值），部分 SDK 文档写 0x3C2
# （WIM_DATA）——两者都认，真正的判据是 WHDR_DONE + dwBytesRecorded（2026-12-17 探针定位）。
_WIM_DATA_VALUES = (0x3C0, 0x3C2)
_WHDR_DONE = 0x00000001
_WAVE_MAPPER = -1


class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1  # Windows 多媒体结构体 1 字节对齐（mmreg.h pshpack1），ABI 18 字节
    _fields_ = [
        ("wFormatTag", ctypes.c_ushort),
        ("nChannels", ctypes.c_ushort),
        ("nSamplesPerSec", ctypes.c_uint),
        ("nAvgBytesPerSec", ctypes.c_uint),
        ("nBlockAlign", ctypes.c_ushort),
        ("wBitsPerSample", ctypes.c_ushort),
        ("cbSize", ctypes.c_ushort),
    ]


class WAVEHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", ctypes.c_uint),
        ("dwBytesRecorded", ctypes.c_uint),
        ("dwUser", ctypes.c_void_p),
        ("dwFlags", ctypes.c_uint),
        ("dwLoops", ctypes.c_uint),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_void_p),
    ]


class WAVEINCAPSW(ctypes.Structure):
    _fields_ = [
        ("wMid", ctypes.c_ushort),
        ("wPid", ctypes.c_ushort),
        ("vDriverVersion", ctypes.c_uint),
        ("szPname", ctypes.c_wchar * 32),
        ("dwFormats", ctypes.c_uint),
        ("wChannels", ctypes.c_ushort),
        ("wReserved1", ctypes.c_ushort),
    ]


def pcm_format() -> WAVEFORMATEX:
    fmt = WAVEFORMATEX()
    fmt.wFormatTag = 1  # WAVE_FORMAT_PCM
    fmt.nChannels = CHANNELS
    fmt.nSamplesPerSec = SAMPLE_RATE
    fmt.nAvgBytesPerSec = SAMPLE_RATE * CHANNELS * (BITS // 8)
    fmt.nBlockAlign = CHANNELS * (BITS // 8)
    fmt.wBitsPerSample = BITS
    fmt.cbSize = 0
    return fmt


class MicUnavailable(RuntimeError):
    """麦克风不可用（设备不存在/被占用/打开失败），code 附在消息里。"""


_WAVEIN_OPEN_HINTS = {
    2: "没有可用的音频设备",
    3: "没有可用的麦克风设备",
    4: "麦克风被其他程序占用或无法打开",
    5: "麦克风设备不存在或已拔出",
    11: "没有可用的麦克风设备",
}


def mic_open_error_message(rc: int, device_id: int | None) -> str:
    """waveInOpen 返回码 → 可行动的中文错误提示（保留 rc 技术细节）。"""
    base = _WAVEIN_OPEN_HINTS.get(int(rc))
    if base is None:
        return f"无法打开麦克风（waveInOpen rc={rc}，device={device_id}）"
    if int(rc) == 4:
        action = "请关闭占用麦克风的程序后重试"
    else:
        action = "请检查麦克风连接与系统录音权限后重试"
    return f"{base}（waveInOpen rc={rc}，device={device_id}）：{action}"


class PreRollRing:
    """最近 N 帧的预录环（纯逻辑）。"""

    def __init__(self, capacity_frames: int = PREROLL_MS // FRAME_MS):
        self._frames: deque[bytes] = deque(maxlen=max(1, capacity_frames))

    def append(self, frame: bytes) -> None:
        self._frames.append(bytes(frame))

    def snapshot(self) -> bytes:
        return b"".join(self._frames)

    def clear(self) -> None:
        self._frames.clear()


class MicSource:
    """waveIn 采集会话：start/stop/frames/preroll。

    frames() 是阻塞生成器（队列取帧），stop() 后以 None 哨兵收尾；
    回调在 winmm 线程里只做拷贝+入队+重挂缓冲，不做重活。
    """

    def __init__(self):
        self._winmm = None
        self._handle = ctypes.c_void_p()
        self._queue: queue.Queue = queue.Queue()
        self._ring = PreRollRing()
        self._buffers: list = []
        self._headers: list[WAVEHDR] = []
        self._callback = None  # 必须持引用防 GC（ctypes 回调被释放=崩溃）
        self._started = False
        self._closing = False
        self._lock = threading.Lock()
        self._cb_lock = threading.Lock()

    @staticmethod
    def devices() -> list[tuple[int, str]]:
        winmm = ctypes.windll.winmm
        count = winmm.waveInGetNumDevs()
        found = []
        for i in range(count):
            caps = WAVEINCAPSW()
            if winmm.waveInGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
                found.append((i, caps.szPname))
        return found

    def start(self, device_id: int | None = None) -> None:
        with self._lock:
            if self._started:
                return
            self._drain_queue()
            self._ring.clear()
            with self._cb_lock:
                self._closing = False
            winmm = ctypes.windll.winmm
            self._winmm = winmm
            fmt = pcm_format()
            callback_type = ctypes.WINFUNCTYPE(
                None, ctypes.c_void_p, ctypes.c_uint,
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
            self._callback = callback_type(self._on_wave_in)
            device = _WAVE_MAPPER if device_id is None else int(device_id)
            rc = winmm.waveInOpen(
                ctypes.byref(self._handle), device, ctypes.byref(fmt),
                self._callback, None, _CALLBACK_FUNCTION)
            if rc != 0:
                self._callback = None
                raise MicUnavailable(mic_open_error_message(rc, device_id))
            try:
                for _ in range(_BUFFER_COUNT):
                    buf = ctypes.create_string_buffer(FRAME_BYTES)
                    hdr = WAVEHDR()
                    hdr.lpData = ctypes.cast(buf, ctypes.c_void_p)
                    hdr.dwBufferLength = FRAME_BYTES
                    self._buffers.append(buf)
                    self._headers.append(hdr)
                    rc = winmm.waveInPrepareHeader(self._handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
                    if rc != 0:
                        raise MicUnavailable(f"waveInPrepareHeader 失败 rc={rc}")
                    rc = winmm.waveInAddBuffer(self._handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
                    if rc != 0:
                        raise MicUnavailable(f"waveInAddBuffer 失败 rc={rc}")
                rc = winmm.waveInStart(self._handle)
                if rc != 0:
                    raise MicUnavailable(f"waveInStart 失败 rc={rc}")
            except Exception:
                self._close_device()
                raise
            self._started = True

    def _on_wave_in(self, hwo, msg, instance, param1, param2):
        if msg not in _WIM_DATA_VALUES:
            return
        with self._cb_lock:
            if not self._started or self._closing:
                return
            winmm = self._winmm
            handle = self._handle
            if winmm is None or not handle:
                return
            hdr = ctypes.cast(param1, ctypes.POINTER(WAVEHDR)).contents
            size = int(hdr.dwBytesRecorded)
            if size > 0:
                data = ctypes.string_at(hdr.lpData, size)
                self._ring.append(data)
                self._queue.put(data)
            if self._started and not self._closing:
                hdr.dwFlags &= ~_WHDR_DONE
                winmm.waveInAddBuffer(handle, ctypes.byref(hdr), ctypes.sizeof(hdr))

    def frames(self, timeout: float = 0.5):
        """阻塞生成器：yield PCM 帧；stop 后 yield None 收尾。"""
        while True:
            try:
                item = self._queue.get(timeout=timeout)
            except queue.Empty:
                if not self._started:
                    return
                continue
            if item is None:
                return
            yield item

    def preroll(self) -> bytes:
        return self._ring.snapshot()

    def _drain_queue(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return

    def stop(self) -> None:
        with self._lock:
            was_started = self._started
            self._started = False
            if was_started:
                self._close_device()
            self._drain_queue()
            self._ring.clear()
            self._queue.put(None)

    def _close_device(self) -> None:
        winmm = self._winmm
        handle = self._handle
        if winmm is None or not handle:
            return
        with self._cb_lock:
            self._closing = True
        winmm.waveInStop(handle)
        winmm.waveInReset(handle)
        with self._cb_lock:
            pass
        for hdr in self._headers:
            winmm.waveInUnprepareHeader(handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
        winmm.waveInClose(handle)
        self._handle = ctypes.c_void_p()
        self._winmm = None
        self._headers = []
        self._buffers = []
        self._callback = None