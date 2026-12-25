# -*- coding: utf-8 -*-
"""流式播放：winmm waveOut 边收边写（复用 realtime_voice_chat.winmm.WinmmApi）。

独立通道——不碰 VoiceChimeService/QMediaPlayer（报时/朗读），出声仲裁属阶段 5（C4）。
write 非阻塞（~0.2ms 级），reset 立即截断（打断用），close 收尾。

音量底层（2026-12-24 重构）：流式 PCM 的增益缩放由纯逻辑的 :class:`PcmGainStage`
承担——按帧对齐跨任意分块边界拼包、只在整帧上做 16-bit 增益、并在「新的一条流」
开始时丢弃上一流尾部不足一帧的残字节。:class:`StreamPlayer` 只负责设备生命周期与
并发串行；语音服务在每句 TTS 开始写入前调用 ``begin_stream()``。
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

    整条流总字节为奇数时，尾部会剩半个 16-bit 样本（``carry``）——不输出：半个样本
    没有意义，且它若被带到下一句会被当成新流首样本的低字节，整句错位（见
    :class:`PcmGainStage`）。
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
            # 有声后直通，但仍按 2 字节对齐：整条流总字节为奇数时尾部半个样本
            # 留在 carry 里自然丢弃，不会作为残字节漏给下一句。
            data = carry + bytes(chunk)
            usable = len(data) - (len(data) % 2)
            carry = data[usable:]
            if usable > 0:
                yield data[:usable]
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
    # 全静音 / 尾部残字节：不 yield（无有声内容或不足一个样本）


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


class PcmGainStage:
    """流式 PCM 增益级：跨任意分块边界保持帧对齐的纯逻辑音量缩放。

    背景（2026-12-24 爆音根因，两层）：

    1. TTS 流按任意字节分块（实测 GPT-SoVITS ``read1`` 会吐出 8185 / 903 / 9095
       这类奇数块），块长不保证是帧长（``channels * bits // 8``）的整数倍；
    2. 句与句是彼此独立的流，单句总字节数也可能是奇数（尾部截断半个样本）。

    若对每个块独立调用 :func:`realtime_voice_chat.winmm.scale_pcm16`（按 16-bit 样本
    读），奇数块尾部那半个样本会被丢掉，下一块（或下一句）的字节相位整体错开一字节
    ——高字节被当成低字节，缩放结果变成响亮的噪声；而满音量直通时 waveOut 会把相邻
    buffer 的字节接起来，所以 100% 正常、只有 <100% 才爆。

    本类把「对齐 + 增益」收敛成一个可单测的纯逻辑对象：

    - ``process(pcm)``：喂任意字节块，返回当前能写出的整帧字节（已按音量缩放）。
      不足一帧的**原始**字节留在内部 ``_carry``，等下一块拼齐；音量在句子中途变化
      也只影响之后写出的整帧，不会打乱相位。
    - ``begin_stream()``：标记一条新流（下一句 TTS / reset / open）。上一流尾部不足
      一帧的残字节在这里丢弃，新流从帧边界重新起算。
    - 音量 0 = 静音（返回空字节，但仍维护 carry 对齐）；100 = 整帧原样透传；
      非 16-bit 格式无法用 16-bit 增益缩放，原样透传并只警告一次。
    """

    def __init__(self, *, channels: int = 1, bits: int = 16, volume: int = 100):
        self._bits = 16
        self._block_align = 2
        self._volume = clamp_percent(volume)
        self._carry = b""
        self._warned_bits = False
        self.configure(channels=channels, bits=bits)

    @property
    def block_align(self) -> int:
        """帧长（字节）：``channels * bits // 8``，至少 1。"""
        return self._block_align

    @property
    def bits(self) -> int:
        return self._bits

    @property
    def volume(self) -> int:
        return self._volume

    @property
    def carry_bytes(self) -> int:
        """当前滞留的不足一帧原始字节数（0 .. block_align-1）。"""
        return len(self._carry)

    def configure(self, *, channels: int, bits: int) -> None:
        """按新流的格式重设帧对齐；已有残字节作废。"""
        self._bits = max(1, int(bits))
        self._block_align = max(1, int(channels) * self._bits // 8)
        self._carry = b""
        self._warned_bits = False

    def set_volume(self, percent) -> int:
        self._volume = clamp_percent(percent)
        return self._volume

    def begin_stream(self) -> None:
        """一条新流开始：丢弃上一流尾部不足一帧的残字节。"""
        self._carry = b""

    def process(self, pcm: bytes) -> bytes:
        """喂入任意字节块，返回可立即写设备的整帧字节（已缩放）；不足一帧留到下次。"""
        if not pcm:
            return b""
        data = self._carry + bytes(pcm)
        align = self._block_align
        usable = len(data) - (len(data) % align)
        self._carry = data[usable:]
        if usable <= 0:
            return b""
        data = data[:usable]
        if self._volume <= 0:
            return b""
        if self._volume >= 100:
            return data
        if self._bits != 16:
            if not self._warned_bits:
                self._warned_bits = True
                log.warning(
                    "主音量只支持 16-bit PCM，当前 %s-bit：原样透传不缩放", self._bits)
            return data
        from .winmm import scale_pcm16

        return scale_pcm16(data, self._volume / 100.0)


class StreamPlayer:
    """waveOut 流式播放器。open(fmt) 后才能 write；reset 截断当前播放。

    ``set_volume`` 是**主音量**（0–100 百分比）：在 ``write`` 时按系数缩放
    PCM16 样本，不碰 ``waveOutSetVolume``（设备级会改系统默认输出音量、连带
    其它程序）。未 open 时只记值，后续 write 直接按该音量缩放。

    音量与帧对齐全部委托给 :class:`PcmGainStage`（见其 docstring 的爆音根因）；
    本类只做设备生命周期与并发串行。``begin_stream()`` 由调用方在每条独立音频流
    （每句 TTS）开始写入前调用，避免上一流尾部的残字节污染下一流。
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
        self._gain = PcmGainStage(volume=volume)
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
        return self._gain.volume

    def set_volume(self, percent) -> int:
        """设置主音量（0–100），返回收敛后的值。

        **PCM 级缩放**（write 时乘系数），不碰 waveOutSetVolume——设备级会改
        系统默认输出音量、连带其他程序（2026-12-17 主代理纠偏）。
        """
        return self._gain.set_volume(percent)

    def begin_stream(self) -> None:
        """标记一条新音频流开始：丢弃上一流尾部不足一帧的残字节。"""
        with self._lock:
            self._gain.begin_stream()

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
            self._gain.configure(channels=channels, bits=bits)
            self._paused = False

    def write(self, pcm: bytes) -> None:
        with self._lock:
            if self._handle is None:
                raise PlayerError("未 open 就 write")
            if not pcm:
                return
            data = self._gain.process(pcm)
            if data:
                self._api.write(self._handle, data)

    def reset(self) -> None:
        """立即截断（打断）；设备未开时安全空操作。与 write 串行（防 winmm 死锁）。"""
        with self._lock:
            self._paused = False
            # 截断后下一段是新流，从帧边界重新开始：丢掉上一流残留的半个样本。
            self._gain.begin_stream()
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
            self._gain.begin_stream()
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
