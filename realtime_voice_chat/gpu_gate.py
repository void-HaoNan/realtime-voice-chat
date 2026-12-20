# -*- coding: utf-8 -*-
"""GPU 空闲显存门：本地 ASR/TTS 默认后端与回退决策（纯逻辑，stdlib，Qt-free）。

决策矩阵（2026-12-20 预算化修订：按实测模型占用而非固定 6GB 空闲）：
- NVIDIA、总显存 >=8GB 且空闲 >=5GB（容差 256MiB）-> 本地 ASR + 本地 TTS
- NVIDIA、总显存 >=6GB 且空闲 >=3GB（容差 256MiB，未达上档）-> 本地 ASR + 豆包云 TTS
- 空闲低于 3GB / 总显存 <6GB / 无 NVIDIA / 探测失败 -> 已装 whisper 则 whisper，
  否则豆包云；TTS 一律豆包云

空闲预算依据（RTX 5060 Laptop 8GB，nvidia-smi total=8151 MiB 实测）：
Qwen3-ASR ≈ 1953 MiB、GPT-SoVITS ≈ 2685 MiB、合计 ≈ 4639 MiB；5GB/3GB 有效门槛
= 实测占用 + 约 0.5–1.1GB 峰值/碎片余量。旧 6GB/4GB 硬阈值在 8GB 卡上要求 75%
空闲，桌面正常占用 2GB 后实测空闲 6129 MiB 就会误报「显存不足 6GB」。

显式选择语义（``explicit_asr`` / ``explicit_tts``）：
- 用户显式选择的后端**永远保留**（``asr_backend`` / ``tts_backend`` 字段返回原选择），
  门禁不会静默覆盖；若显式选择了本地 GPU 后端但当前硬件不满足，只追加可见警告
  （``warnings`` / ``user_message``），并把 ``kept_explicit_*`` 置 True。
- 未显式选择时，``asr_backend`` / ``tts_backend`` 取本门推荐值（用于选择默认后端）；
  ``recommended_*`` 始终是纯硬件推荐，不受显式选择影响。
- 显式选云端（即使硬件推荐本地）同样保留，不产生警告。
- whisper 是 CPU 兜底后端，显式选择 whisper 不要求空闲显存，不产生警告。

探测失败/无显存信息一律保守降级（不抛）；空闲显存来自
``hwprobe.probe_gpu_memory()``（带 8s TTL 缓存），WMI 只有名称/总量，缺空闲显存
按 ``free_vram_unknown`` 处理。
"""
from __future__ import annotations

from dataclasses import dataclass

from realtime_voice_chat.hwprobe import (
    GPU_MEMORY_CACHE_TTL,
    is_nvidia,
    probe_gpu_memory,
)

LOCAL_ASR_BACKEND = "qwen3"
LOCAL_TTS_BACKEND = "gpt_sovits"
WHISPER_BACKEND = "whisper"
CLOUD_ASR_BACKEND = "doubao_cloud"
CLOUD_TTS_BACKEND = "doubao_cloud"

LOCAL_BOTH_TOTAL_MB = 8 * 1024
#: 空闲显存有效门槛（判定用 free + 容差 >= 门槛）：
#: 实测 ASR ≈1953 MiB / GPT-SoVITS ≈2685 MiB / 合计 ≈4639 MiB；
#: ASR 3GB、两者 5GB = 实测占用 + 峰值/碎片余量（不是旧 6GB/4GB 硬阈值）。
LOCAL_BOTH_FREE_MB = 5 * 1024
LOCAL_ASR_TOTAL_MB = 6 * 1024
LOCAL_ASR_FREE_MB = 3 * 1024

#: 显卡标称显存与实际可用总量之间的容差（MiB）：驱动会预留一小段显存，
#: 8GB 卡常见报告 8151 / 8188 MiB（RTX 5060 Laptop 实测 8151），6GB 卡也会
#: 略低于 6144；按硬阈值 8192/6144 判断会把标称 8GB/6GB 卡误判为下一档。
TOTAL_VRAM_TOLERANCE_MB = 256

#: 空闲显存采样容差（MiB）：nvidia-smi 短时抖动约百 MiB，差几十 MiB 不应判失败；
#: 与总显存同口径（free + 容差 >= 门槛），避免 6129 vs 6144 这类边界误报。
FREE_VRAM_TOLERANCE_MB = 256


def _meets_total(total_mb: int, threshold_mb: int) -> bool:
    return int(total_mb or 0) >= int(threshold_mb) - TOTAL_VRAM_TOLERANCE_MB


def _meets_free(free_mb: int, threshold_mb: int) -> bool:
    return int(free_mb or 0) >= int(threshold_mb) - FREE_VRAM_TOLERANCE_MB


def _gb_label(mb: int) -> str:
    gib = float(mb) / 1024.0
    if abs(gib - round(gib)) < 1e-9:
        return f"{int(round(gib))}GB"
    return f"{gib:.2f}".rstrip("0").rstrip(".") + "GB"


TIER_LOCAL_BOTH = "local_both"
TIER_LOCAL_ASR = "local_asr_cloud_tts"
TIER_FALLBACK = "fallback"

REASON_NONE = ""
REASON_PROBE_FAILED = "probe_failed"
REASON_NO_NVIDIA = "no_nvidia"
REASON_FREE_UNKNOWN = "free_vram_unknown"
REASON_TOTAL_LOW = "total_vram_low"
REASON_FREE_LOW = "free_vram_low"

LOCAL_GPU_ASR_BACKENDS = (LOCAL_ASR_BACKEND,)
LOCAL_GPU_TTS_BACKENDS = (LOCAL_TTS_BACKEND,)

_REASON_TEXT = {
    REASON_PROBE_FAILED: "未能探测显卡显存",
    REASON_NO_NVIDIA: "未检测到 NVIDIA 显卡",
    REASON_FREE_UNKNOWN: "无法获取 NVIDIA 空闲显存",
    REASON_TOTAL_LOW: f"NVIDIA 总显存不足 {LOCAL_ASR_TOTAL_MB // 1024}GB",
    REASON_FREE_LOW: f"NVIDIA 空闲显存不足 {_gb_label(LOCAL_ASR_FREE_MB)}",
}

#: 缓存 TTL 常量从 hwprobe 透出，调用方可按门禁需要引用
GPU_GATE_CACHE_TTL = GPU_MEMORY_CACHE_TTL


@dataclass(frozen=True)
class GpuInfo:
    """门禁评估所需的显卡快照（显存单位 MiB）。"""

    name: str = ""
    total_mb: int = 0
    free_mb: int | None = None
    probed: bool = True


@dataclass(frozen=True)
class GateDecision:
    """GPU 门决策结果。

    - ``tier``：local_both / local_asr_cloud_tts / fallback
    - ``recommended_*``：纯硬件推荐默认后端
    - ``asr_backend`` / ``tts_backend``：最终生效后端（显式选择保留，否则取推荐）
    - ``can_run_local_asr`` / ``can_run_local_tts``：当前硬件是否满足本地 GPU 档位
    - ``fallback_reason``：机器可读回退原因码（无回退为 ""）
    - ``user_message``：用户可见原因/警告文案（无回退且无警告为 ""）
    - ``warnings``：显式选择与硬件不匹配等警告
    - ``kept_explicit_asr`` / ``kept_explicit_tts``：是否保留了用户显式选择
    """

    tier: str
    recommended_asr_backend: str
    recommended_tts_backend: str
    asr_backend: str
    tts_backend: str
    can_run_local_asr: bool
    can_run_local_tts: bool
    fallback_reason: str
    user_message: str
    warnings: tuple[str, ...] = ()
    kept_explicit_asr: bool = False
    kept_explicit_tts: bool = False
    #: 分后端阻塞原因（纯原因，不含降档建议；供回退弹窗生成清晰文案）
    asr_block_reason: str = ""
    tts_block_reason: str = ""


def _safe_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return int(default)


def _coerce_gpu_info(gpu_info) -> GpuInfo | None:
    """把 dict / GpuInfo / None 统一成 GpuInfo；探测失败返回 None。"""
    if isinstance(gpu_info, GpuInfo):
        return gpu_info
    if gpu_info is None:
        return None
    if not isinstance(gpu_info, dict):
        return None
    if gpu_info.get("ok") is False:
        return None
    if not gpu_info:
        return None
    name = str(gpu_info.get("gpu_name") or gpu_info.get("name") or "").strip()
    if "total_mb" in gpu_info:
        total_raw = gpu_info.get("total_mb")
    else:
        total_raw = gpu_info.get("vram_mb")
    total_mb = max(0, _safe_int(total_raw, 0))
    free_raw = gpu_info.get("free_mb")
    free_mb = None
    if free_raw is not None:
        try:
            free_mb = max(0, int(free_raw))
        except (TypeError, ValueError, OverflowError):
            free_mb = None
    return GpuInfo(name=name, total_mb=total_mb, free_mb=free_mb, probed=True)


def evaluate_gpu_gate(
    gpu_info,
    *,
    asr_backend: str = CLOUD_ASR_BACKEND,
    tts_backend: str = CLOUD_TTS_BACKEND,
    explicit_asr: bool = False,
    explicit_tts: bool = False,
    whisper_installed: bool = False,
) -> GateDecision:
    """按显存门评估默认后端与回退原因（纯函数，不启动进程、不读写配置）。"""
    info = _coerce_gpu_info(gpu_info)
    reason = REASON_NONE
    if info is None:
        reason = REASON_PROBE_FAILED
    elif not is_nvidia(info.name):
        reason = REASON_NO_NVIDIA
    elif not _meets_total(info.total_mb, LOCAL_ASR_TOTAL_MB):
        reason = REASON_TOTAL_LOW
    elif info.free_mb is None:
        reason = REASON_FREE_UNKNOWN
    elif not _meets_free(info.free_mb, LOCAL_ASR_FREE_MB):
        reason = REASON_FREE_LOW

    if reason == REASON_NONE:
        can_asr = True
        if (_meets_total(info.total_mb, LOCAL_BOTH_TOTAL_MB)
                and info.free_mb is not None
                and _meets_free(info.free_mb, LOCAL_BOTH_FREE_MB)):
            can_tts = True
            tier = TIER_LOCAL_BOTH
            rec_asr = LOCAL_ASR_BACKEND
            rec_tts = LOCAL_TTS_BACKEND
        else:
            can_tts = False
            tier = TIER_LOCAL_ASR
            rec_asr = LOCAL_ASR_BACKEND
            rec_tts = CLOUD_TTS_BACKEND
    else:
        can_asr = False
        can_tts = False
        tier = TIER_FALLBACK
        rec_asr = WHISPER_BACKEND if whisper_installed else CLOUD_ASR_BACKEND
        rec_tts = CLOUD_TTS_BACKEND

    def _reason_text(reason_code: str) -> str:
        """带实测值的回退原因（让用户/日志能直接看出是总显存还是空闲显存）。"""
        if reason_code == REASON_TOTAL_LOW and info is not None:
            return (f"NVIDIA 总显存不足 {LOCAL_ASR_TOTAL_MB // 1024}GB"
                    f"（实测总显存 {info.total_mb} MiB）")
        if reason_code == REASON_FREE_LOW and info is not None:
            return (f"NVIDIA 空闲显存不足 {_gb_label(LOCAL_ASR_FREE_MB)}"
                    f"（实测空闲 {info.free_mb} MiB）")
        return _REASON_TEXT.get(reason_code, reason_code)

    def _local_both_block_text() -> str:
        if info is not None and not _meets_total(info.total_mb, LOCAL_BOTH_TOTAL_MB):
            return (f"NVIDIA 总显存不足 {LOCAL_BOTH_TOTAL_MB // 1024}GB"
                    f"（实测总显存 {info.total_mb} MiB）")
        free = getattr(info, "free_mb", None) if info is not None else None
        return (f"NVIDIA 空闲显存不足 {_gb_label(LOCAL_BOTH_FREE_MB)}"
                f"（实测空闲 {free if free is not None else '未知'} MiB）")

    warnings: list[str] = []

    def _resolve(requested, explicit, recommended, local_backends, can_local,
                 label, block_text):
        backend = str(requested or "").strip().lower() or recommended
        if not explicit:
            return recommended, False
        if backend in local_backends and not can_local:
            warnings.append(
                f"已保留你显式选择的本地{label}（{backend}），但当前"
                f"{block_text}，可能启动失败或性能不足")
        return backend, True

    asr_block_text = _reason_text(reason) if reason else _local_both_block_text()
    tts_block_text = _reason_text(reason) if reason else _local_both_block_text()
    effective_asr, kept_asr = _resolve(
        asr_backend, explicit_asr, rec_asr, LOCAL_GPU_ASR_BACKENDS,
        can_asr, " ASR", asr_block_text)
    effective_tts, kept_tts = _resolve(
        tts_backend, explicit_tts, rec_tts, LOCAL_GPU_TTS_BACKENDS,
        can_tts, " TTS", tts_block_text)

    if tier == TIER_LOCAL_BOTH:
        base_message = ""
    elif tier == TIER_LOCAL_ASR:
        base_message = (
            f"{_local_both_block_text()}，"
            "TTS 回退豆包云，ASR 使用本地 Qwen3-ASR")
    else:
        reason_text = _reason_text(reason)
        if rec_asr == WHISPER_BACKEND:
            base_message = (
                f"{reason_text}，本地 GPU ASR/TTS 不可用，"
                "ASR 回退已安装的 faster-whisper，TTS 回退豆包云")
        else:
            base_message = (
                f"{reason_text}，本地 GPU ASR/TTS 不可用，"
                "ASR 与 TTS 回退豆包云")

    parts = [part for part in [base_message, *warnings] if part]
    return GateDecision(
        tier=tier,
        recommended_asr_backend=rec_asr,
        recommended_tts_backend=rec_tts,
        asr_backend=effective_asr,
        tts_backend=effective_tts,
        can_run_local_asr=can_asr,
        can_run_local_tts=can_tts,
        fallback_reason=reason,
        user_message="；".join(parts),
        warnings=tuple(warnings),
        kept_explicit_asr=kept_asr,
        kept_explicit_tts=kept_tts,
        asr_block_reason="" if can_asr else asr_block_text,
        tts_block_reason="" if can_tts else tts_block_text,
    )


def probe_and_evaluate_gpu_gate(
    gpu_info,
    *,
    asr_backend: str = CLOUD_ASR_BACKEND,
    tts_backend: str = CLOUD_TTS_BACKEND,
    explicit_asr: bool = False,
    explicit_tts: bool = False,
    whisper_installed: bool = False,
    runner=None,
    use_cache: bool = True,
) -> GateDecision:
    """便捷入口：探测空闲显存（带缓存）并与 gpu_info 合并后评估；探测失败不抛。"""
    merged = dict(gpu_info) if isinstance(gpu_info, dict) else gpu_info
    try:
        memory = probe_gpu_memory(runner=runner, use_cache=use_cache)
    except Exception:
        memory = None
    if memory and isinstance(merged, dict):
        merged = dict(merged)
        merged.setdefault("free_mb", memory.get("free_mb"))
        if not merged.get("total_mb") and not merged.get("vram_mb"):
            merged["total_mb"] = memory.get("total_mb", 0)
    return evaluate_gpu_gate(
        merged,
        asr_backend=asr_backend,
        tts_backend=tts_backend,
        explicit_asr=explicit_asr,
        explicit_tts=explicit_tts,
        whisper_installed=whisper_installed,
    )
