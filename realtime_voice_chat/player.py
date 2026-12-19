# -*- coding: utf-8 -*-
"""流式播放：winmm waveOut 边收边写（复用 realtime_voice_chat.winmm.WinmmApi）。

独立通道——不碰 VoiceChimeService/QMediaPlayer（报时/朗读），出声仲裁属阶段 5（C4）。
write 非阻塞（~0.2ms 级），reset 立即截断（打断用），close 收尾。
"""
from __future__ import annotations

import array
import logging
import math
import threading

log = logging.getLogger("realtime_voice_chat.player")


def clamp_percent(value) -> int:
    """把任意输入收敛成 0–100 的整数百分比（非法输入按 100，与 config 默认一致）。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 100
    if number != number:  # NaN
        return 100
    return int(round(max(0.0, min(100.0, number))))


def trim_leading_silence(chunks, sample_rate: int, *,
                         threshold_dbfs: float = -45.0, preroll_ms: int = 50):
    """剪掉 TTS 起音静音，保留 preroll（Amadeus speech_onset 同思路）。

    GPT-SoVITS 每请求前固定生成一段起音静音（本机 v5 实测 ~0.18s，Amadeus v3 ~0.8–1.0s）。
    按 10ms 帧 RMS 找首个有声帧（-45dBFS），从其前 preroll_ms 处开始 yield，其余直通。
    纯逻辑可单测；只缓冲到首个有声样本（几十 KB），不破坏后续流式。
    """
    threshold = (10 ** (threshold_dbfs / 20.0)) * 32768.0
    frame = max(1, sample_rate // 100)  # 10ms
    preroll = sample_rate * preroll_ms // 1000
    pending = array.array("h")
    scanned = 0
    started = False
    carry = b""
    for chunk in chunks:
        if started:
            if carry:
                chunk = carry + bytes(chunk)
                carry = b""
            yield chunk
            continue
        data = carry + bytes(chunk)
        usable = len(data) - len(data) % 2
        pending.frombytes(data[:usable])
        carry = data[usable:]
        while scanned + frame <= len(pending):
            seg = pending[scanned:scanned + frame]
            rms = math.sqrt(sum(x * x for x in seg) / frame)
            if rms > threshold:
                cut = max(0, scanned - preroll)
                started = True
                yield pending[cut:].tobytes()
                pending = array.array("h")
                break
            scanned += frame
    if started and carry:
        yield carry
    # 全静音：不 yield（无有声内容）


def _normalize_device_id(value) -> int:
    """设备序号归整：None/非法/负数 → -1（系统默认 WAVE_MAPPER）。"""
    if value is None or isinstance(value, bool):
        return -1
    try:
        number = int(value)
    except (TypeError, ValueError):
        return -1
    return number if number >= 0 else -1


class PlayerError(RuntimeError):
    """播放设备不可用/状态错误。"""


class StreamPlayer:
    """waveOut 流式播放器。open(fmt) 后才能 write；reset 截断当前播放。

    ``set_volume`` 是**主音量**（0–100 百分比）：在 ``write`` 时按系数缩放
    PCM16 样本，不碰 ``waveOutSetVolume``（设备级会改系统默认输出音量、连带
    其它程序）。未 open 时只记值，后续 write 直接按该音量缩放。
    """

    def __init__(self, api=None, volume: int = 100, device_id: int = -1):
        # 惰性导入：winmm 顶层是 ctypes stdlib，但保持核心包顶层最轻
        if api is None:
            from .winmm import default_api
            api = default_api()
            if api is None:
                raise PlayerError("winmm 不可用（default_api 探测失败）")
        self._api = api
        self._handle: int | None = None
        self._rate = 0
        self._volume = clamp_percent(volume)
        self._device_id = _normalize_device_id(device_id)
        self._paused = False
        # 串行化所有 winmm 调用：waveOutReset（GUI 线程停服/打断）与 waveOutWrite
        # （播放线程）并发会触发 winmm 内部死锁（Reset 等 Write、Write 等缓冲）。
        # write 非阻塞 ~0.2ms，锁持有极短；RLock 因 open→close、close→reset 重入。
        self._lock = threading.RLock()

    @property
    def device_id(self) -> int:
        """当前输出设备序号（-1 = 系统默认 WAVE_MAPPER）。"""
        return self._device_id

    @property
    def sample_rate(self) -> int:
        return self._rate

    @property
    def volume(self) -> int:
        """当前主音量百分比（0–100）。"""
        return self._volume

    def set_volume(self, percent) -> int:
        """设置主音量（0–100），返回收敛后的值。

        **PCM 级缩放**（write 时乘系数），不碰 waveOutSetVolume——设备级会改
        系统默认输出音量、连带其他程序（2026-12-17 主代理纠偏）。
        """
        self._volume = clamp_percent(percent)
        return self._volume

    def open(self, sample_rate: int, channels: int = 1, bits: int = 16,
             device_id: int | None = None) -> None:
        with self._lock:
            if device_id is not None:
                self._device_id = _normalize_device_id(device_id)
            if self._handle is not None:
                self.close()
            try:
                if self._device_id >= 0:
                    self._handle = self._api.open(
                        channels=channels, sample_rate=sample_rate, bits=bits,
                        device_id=self._device_id)
                else:
                    self._handle = self._api.open(
                        channels=channels, sample_rate=sample_rate, bits=bits)
            except Exception as exc:
                self._handle = None
                self._paused = False
                raise PlayerError(f"waveOut 打开失败：{exc}") from exc
            self._rate = sample_rate
            self._paused = False

    def write(self, pcm: bytes) -> None:
        with self._lock:
            if self._handle is None:
                raise PlayerError("未 open 就 write")
            if pcm:
                if self._volume <= 0:
                    return  # 静音：不写（句柄保留，打断/reset 语义不变）
                if self._volume < 100:
                    from .winmm import scale_pcm16

                    pcm = scale_pcm16(pcm, self._volume / 100.0)
                self._api.write(self._handle, pcm)

    def reset(self) -> None:
        """立即截断（打断）；设备未开时安全空操作。与 write 串行（防 winmm 死锁）。"""
        with self._lock:
            self._paused = False
            if self._handle is not None:
                self._api.reset(self._handle)

    @property
    def is_paused(self) -> bool:
        return self._paused

    def pause(self) -> bool:
        """暂停播放（保留设备队列与播放头）；无句柄/后端不支持时安全空操作。"""
        with self._lock:
            if self._handle is None or self._paused:
                return False
            fn = getattr(self._api, "pause", None)
            if not callable(fn):
                return False
            try:
                fn(self._handle)
            except Exception:
                log.debug("waveOutPause 失败 handle=%s", self._handle, exc_info=True)
                return False
            self._paused = True
            return True

    def restart(self) -> bool:
        """从暂停处恢复播放；未暂停/无句柄/后端不支持时安全空操作。"""
        with self._lock:
            if self._handle is None or not self._paused:
                return False
            self._paused = False
            fn = getattr(self._api, "restart", None)
            if not callable(fn):
                return False
            try:
                fn(self._handle)
            except Exception:
                log.debug("waveOutRestart 失败 handle=%s", self._handle, exc_info=True)
                return False
            return True

    def position_ms(self) -> int:
        """当前播放头位置（毫秒）；未开设备或后端不支持时返回 0。"""
        with self._lock:
            if self._handle is None:
                return 0
            fn = getattr(self._api, "position_ms", None)
            if not callable(fn):
                return 0
            try:
                try:
                    value = fn(self._handle, self._rate)
                except TypeError:
                    value = fn(self._handle)
                return max(0, int(value or 0))
            except Exception:
                log.debug("waveOutGetPosition 失败 handle=%s", self._handle, exc_info=True)
                return 0

    def busy(self) -> bool:
        return self.pending_count() > 0

    def pending_count(self) -> int:
        """设备在飞的 buffer 数（未 open 时为 0）。背压按它判断是否该等。"""
        with self._lock:
            if self._handle is None:
                return 0
            return int(self._api.pending_count(self._handle))

    def reap(self) -> int:
        """回收已播完的 buffer（未 open 时为 0）。不回收就会只增不减。"""
        with self._lock:
            if self._handle is None:
                return 0
            return int(self._api.reap(self._handle))

    def close(self) -> None:
        with self._lock:
            if self._handle is not None:
                try:
                    self._api.reset(self._handle)
                    self._api.close(self._handle)
                finally:
                    self._handle = None
                    self._rate = 0
                    self._paused = False
            else:
                self._paused = False