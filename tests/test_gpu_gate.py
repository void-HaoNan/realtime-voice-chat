# -*- coding: utf-8 -*-
"""GPU 空闲显存门纯逻辑：阈值矩阵、回退原因、显式选择保留、缓存探测接入。"""

import pytest

from realtime_voice_chat import gpu_gate
from realtime_voice_chat.gpu_gate import (
    CLOUD_ASR_BACKEND,
    CLOUD_TTS_BACKEND,
    FREE_VRAM_TOLERANCE_MB,
    LOCAL_ASR_BACKEND,
    LOCAL_TTS_BACKEND,
    REASON_FREE_LOW,
    REASON_FREE_UNKNOWN,
    REASON_NO_NVIDIA,
    REASON_NONE,
    REASON_PROBE_FAILED,
    REASON_TOTAL_LOW,
    TIER_FALLBACK,
    TIER_LOCAL_ASR,
    TIER_LOCAL_BOTH,
    WHISPER_BACKEND,
    GpuInfo,
    evaluate_gpu_gate,
    probe_and_evaluate_gpu_gate,
)

NVIDIA_NAME = "NVIDIA GeForce RTX 5060 Laptop GPU"
MB = 1024


def _gpu(total_mb, free_mb, name=NVIDIA_NAME):
    return {"gpu_name": name, "vram_mb": total_mb, "free_mb": free_mb}


# ---- 决策矩阵 ----

@pytest.mark.parametrize("total_mb,free_mb,tier,can_asr,can_tts,rec_asr,rec_tts,reason", [
    (8 * MB, 5 * MB, TIER_LOCAL_BOTH, True, True, LOCAL_ASR_BACKEND,
     LOCAL_TTS_BACKEND, REASON_NONE),                       # 边界：8GB/5GB（新预算）
    (16 * MB, 10 * MB, TIER_LOCAL_BOTH, True, True, LOCAL_ASR_BACKEND,
     LOCAL_TTS_BACKEND, REASON_NONE),
    (8151, 6 * MB, TIER_LOCAL_BOTH, True, True, LOCAL_ASR_BACKEND,
     LOCAL_TTS_BACKEND, REASON_NONE),                       # 8GB 卡实测 8151 MiB
    (8151, 6129, TIER_LOCAL_BOTH, True, True, LOCAL_ASR_BACKEND,
     LOCAL_TTS_BACKEND, REASON_NONE),                       # 实机误报值：6129 MiB
    (8188, 6 * MB, TIER_LOCAL_BOTH, True, True, LOCAL_ASR_BACKEND,
     LOCAL_TTS_BACKEND, REASON_NONE),                       # 8GB 卡实测 8188 MiB
    (8151, 5 * MB - FREE_VRAM_TOLERANCE_MB, TIER_LOCAL_BOTH, True, True,
     LOCAL_ASR_BACKEND, LOCAL_TTS_BACKEND, REASON_NONE),    # 5GB 有效门槛含容差
    (8151, 5 * MB - FREE_VRAM_TOLERANCE_MB - 1, TIER_LOCAL_ASR, True, False,
     LOCAL_ASR_BACKEND, CLOUD_TTS_BACKEND, REASON_NONE),
    (8 * MB - 257, 6 * MB, TIER_LOCAL_ASR, True, False, LOCAL_ASR_BACKEND,
     CLOUD_TTS_BACKEND, REASON_NONE),                       # 超出容差后总显存 <8GB 档
    (6 * MB, 4 * MB, TIER_LOCAL_ASR, True, False, LOCAL_ASR_BACKEND,
     CLOUD_TTS_BACKEND, REASON_NONE),                       # 6GB 卡：ASR 档
    (6 * MB, 3 * MB - FREE_VRAM_TOLERANCE_MB, TIER_LOCAL_ASR, True, False,
     LOCAL_ASR_BACKEND, CLOUD_TTS_BACKEND, REASON_NONE),    # 3GB 有效门槛含容差
    (6 * MB, 3 * MB - FREE_VRAM_TOLERANCE_MB - 1, TIER_FALLBACK, False, False,
     CLOUD_ASR_BACKEND, CLOUD_TTS_BACKEND, REASON_FREE_LOW),
    (6 * MB - 257, 6 * MB, TIER_FALLBACK, False, False, CLOUD_ASR_BACKEND,
     CLOUD_TTS_BACKEND, REASON_TOTAL_LOW),
    (4 * MB, 4 * MB, TIER_FALLBACK, False, False, CLOUD_ASR_BACKEND,
     CLOUD_TTS_BACKEND, REASON_TOTAL_LOW),
])
def test_decision_matrix_thresholds(total_mb, free_mb, tier, can_asr, can_tts,
                                    rec_asr, rec_tts, reason):
    decision = evaluate_gpu_gate(_gpu(total_mb, free_mb))
    assert decision.tier == tier
    assert decision.can_run_local_asr is can_asr
    assert decision.can_run_local_tts is can_tts
    assert decision.recommended_asr_backend == rec_asr
    assert decision.recommended_tts_backend == rec_tts
    assert decision.fallback_reason == reason


def test_decision_defaults_not_explicit_use_recommendation():
    decision = evaluate_gpu_gate(
        _gpu(8 * MB, 6 * MB),
        asr_backend=CLOUD_ASR_BACKEND, tts_backend=CLOUD_TTS_BACKEND)
    assert decision.asr_backend == LOCAL_ASR_BACKEND
    assert decision.tts_backend == LOCAL_TTS_BACKEND
    assert decision.kept_explicit_asr is False
    assert decision.kept_explicit_tts is False
    assert decision.user_message == ""


def test_non_nvidia_large_vram_falls_back():
    decision = evaluate_gpu_gate(_gpu(24 * MB, 20 * MB, name="AMD Radeon RX 7900 XTX"))
    assert decision.tier == TIER_FALLBACK
    assert decision.fallback_reason == REASON_NO_NVIDIA
    assert decision.can_run_local_asr is False
    assert decision.can_run_local_tts is False
    assert decision.recommended_asr_backend == CLOUD_ASR_BACKEND
    assert decision.recommended_tts_backend == CLOUD_TTS_BACKEND


def test_probe_failure_none_falls_back():
    decision = evaluate_gpu_gate(None)
    assert decision.tier == TIER_FALLBACK
    assert decision.fallback_reason == REASON_PROBE_FAILED
    assert decision.recommended_asr_backend == CLOUD_ASR_BACKEND
    assert "豆包云" in decision.user_message


def test_probe_failure_ok_false_falls_back():
    decision = evaluate_gpu_gate({"ok": False})
    assert decision.fallback_reason == REASON_PROBE_FAILED


def test_empty_probe_result_is_no_nvidia_not_probe_failed():
    from realtime_voice_chat.hwprobe import empty_result

    decision = evaluate_gpu_gate(empty_result())
    assert decision.fallback_reason == REASON_NO_NVIDIA


def test_missing_free_vram_is_conservative_fallback():
    decision = evaluate_gpu_gate({"gpu_name": NVIDIA_NAME, "vram_mb": 8 * MB})
    assert decision.tier == TIER_FALLBACK
    assert decision.fallback_reason == REASON_FREE_UNKNOWN
    assert decision.can_run_local_asr is False


def test_accepts_gpuinfo_dataclass_and_memory_dict():
    decision = evaluate_gpu_gate(GpuInfo(
        name=NVIDIA_NAME, total_mb=8 * MB, free_mb=6 * MB))
    assert decision.tier == TIER_LOCAL_BOTH
    mem_decision = evaluate_gpu_gate(
        {"gpu_name": NVIDIA_NAME, "total_mb": 8 * MB, "free_mb": 6 * MB})
    assert mem_decision.tier == TIER_LOCAL_BOTH


def test_whisper_installed_used_in_fallback_asr():
    decision = evaluate_gpu_gate(
        _gpu(4 * MB, 4 * MB), whisper_installed=True)
    assert decision.tier == TIER_FALLBACK
    assert decision.recommended_asr_backend == WHISPER_BACKEND
    assert decision.recommended_tts_backend == CLOUD_TTS_BACKEND
    assert "faster-whisper" in decision.user_message
    assert decision.asr_backend == WHISPER_BACKEND


def test_fallback_user_message_explains_reason():
    decision = evaluate_gpu_gate(_gpu(8 * MB, 2 * MB))
    assert decision.fallback_reason == REASON_FREE_LOW
    assert "空闲显存" in decision.user_message
    assert "豆包云" in decision.user_message


def test_local_asr_tier_message_mentions_tts_fallback():
    decision = evaluate_gpu_gate(_gpu(8 * MB, 4 * MB))
    assert decision.tier == TIER_LOCAL_ASR
    assert decision.tts_backend == CLOUD_TTS_BACKEND
    assert "TTS 回退豆包云" in decision.user_message
    assert "实测空闲 4096 MiB" in decision.user_message
    assert "不足 5GB" in decision.user_message


def test_total_low_message_reports_measured_total():
    decision = evaluate_gpu_gate(_gpu(4 * MB, 4 * MB))
    assert decision.fallback_reason == REASON_TOTAL_LOW
    assert "实测总显存 4096 MiB" in decision.user_message


def test_explicit_local_tts_warning_in_asr_only_tier_is_not_empty():
    decision = evaluate_gpu_gate(
        _gpu(8 * MB, 4 * MB),
        tts_backend=LOCAL_TTS_BACKEND,
        explicit_tts=True,
    )
    assert "空闲显存不足 5GB" in decision.warnings[0]
    assert "实测空闲 4096 MiB" in decision.warnings[0]


def test_user_reported_6129_mib_free_no_longer_warns_for_explicit_local():
    decision = evaluate_gpu_gate(
        _gpu(8151, 6129),
        asr_backend=LOCAL_ASR_BACKEND,
        tts_backend=LOCAL_TTS_BACKEND,
        explicit_asr=True,
        explicit_tts=True,
    )
    assert decision.tier == TIER_LOCAL_BOTH
    assert decision.can_run_local_asr is True
    assert decision.can_run_local_tts is True
    assert decision.warnings == ()
    assert decision.user_message == ""
    assert decision.asr_block_reason == ""
    assert decision.tts_block_reason == ""


def test_block_reason_fields_are_per_backend():
    decision = evaluate_gpu_gate(
        _gpu(8 * MB, 4 * MB),
        asr_backend=LOCAL_ASR_BACKEND,
        tts_backend=LOCAL_TTS_BACKEND,
        explicit_asr=True,
        explicit_tts=True,
    )
    assert decision.can_run_local_asr is True
    assert decision.can_run_local_tts is False
    assert decision.asr_block_reason == ""
    assert "空闲显存不足 5GB" in decision.tts_block_reason
    assert "TTS 回退豆包云" not in decision.tts_block_reason


# ---- 显式选择保留 ----

def test_explicit_local_asr_and_tts_preserved_with_warnings_on_low_vram():
    decision = evaluate_gpu_gate(
        _gpu(8 * MB, 2 * MB),
        asr_backend=LOCAL_ASR_BACKEND,
        tts_backend=LOCAL_TTS_BACKEND,
        explicit_asr=True,
        explicit_tts=True,
    )
    assert decision.asr_backend == LOCAL_ASR_BACKEND
    assert decision.tts_backend == LOCAL_TTS_BACKEND
    assert decision.kept_explicit_asr is True
    assert decision.kept_explicit_tts is True
    assert decision.can_run_local_asr is False
    assert decision.can_run_local_tts is False
    assert len(decision.warnings) == 2
    assert "显式选择" in decision.warnings[0]
    assert "空闲显存" in decision.warnings[0]
    assert decision.user_message


def test_explicit_local_tts_preserved_in_asr_only_tier():
    decision = evaluate_gpu_gate(
        _gpu(8 * MB, 4 * MB),
        tts_backend=LOCAL_TTS_BACKEND,
        explicit_tts=True,
    )
    assert decision.tts_backend == LOCAL_TTS_BACKEND
    assert decision.kept_explicit_tts is True
    assert decision.can_run_local_tts is False
    assert len(decision.warnings) == 1
    assert "TTS" in decision.warnings[0]


def test_explicit_local_with_sufficient_vram_has_no_warning():
    decision = evaluate_gpu_gate(
        _gpu(8 * MB, 6 * MB),
        asr_backend=LOCAL_ASR_BACKEND,
        tts_backend=LOCAL_TTS_BACKEND,
        explicit_asr=True,
        explicit_tts=True,
    )
    assert decision.asr_backend == LOCAL_ASR_BACKEND
    assert decision.tts_backend == LOCAL_TTS_BACKEND
    assert decision.warnings == ()
    assert decision.kept_explicit_asr is True
    assert decision.kept_explicit_tts is True


def test_explicit_cloud_preserved_when_hardware_supports_local():
    decision = evaluate_gpu_gate(
        _gpu(8 * MB, 6 * MB),
        asr_backend=CLOUD_ASR_BACKEND,
        tts_backend=CLOUD_TTS_BACKEND,
        explicit_asr=True,
        explicit_tts=True,
    )
    assert decision.asr_backend == CLOUD_ASR_BACKEND
    assert decision.tts_backend == CLOUD_TTS_BACKEND
    assert decision.kept_explicit_asr is True
    assert decision.kept_explicit_tts is True
    assert decision.warnings == ()
    assert decision.recommended_asr_backend == LOCAL_ASR_BACKEND


def test_non_explicit_local_falls_back_without_warning():
    decision = evaluate_gpu_gate(
        _gpu(8 * MB, 2 * MB),
        asr_backend=LOCAL_ASR_BACKEND,
        tts_backend=LOCAL_TTS_BACKEND,
    )
    assert decision.asr_backend == CLOUD_ASR_BACKEND
    assert decision.tts_backend == CLOUD_TTS_BACKEND
    assert decision.kept_explicit_asr is False
    assert decision.kept_explicit_tts is False
    assert decision.warnings == ()


def test_explicit_whisper_has_no_vram_warning():
    decision = evaluate_gpu_gate(
        _gpu(4 * MB, 4 * MB),
        asr_backend=WHISPER_BACKEND,
        explicit_asr=True,
    )
    assert decision.asr_backend == WHISPER_BACKEND
    assert decision.kept_explicit_asr is True
    assert decision.warnings == ()


def test_explicit_local_on_probe_failure_warns():
    decision = evaluate_gpu_gate(
        None,
        asr_backend=LOCAL_ASR_BACKEND,
        explicit_asr=True,
    )
    assert decision.asr_backend == LOCAL_ASR_BACKEND
    assert decision.warnings
    assert "未能探测" in decision.warnings[0]


# ---- 探测接入（缓存 helper 可注入） ----

def test_probe_and_evaluate_merges_free_memory(monkeypatch):
    monkeypatch.setattr(
        gpu_gate, "probe_gpu_memory",
        lambda runner=None, use_cache=True: {"free_mb": 6 * MB, "total_mb": 8 * MB})
    decision = probe_and_evaluate_gpu_gate(
        {"gpu_name": NVIDIA_NAME, "vram_mb": 8 * MB})
    assert decision.tier == TIER_LOCAL_BOTH


def test_probe_and_evaluate_probe_failure_falls_back(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("nvidia-smi failed")

    monkeypatch.setattr(gpu_gate, "probe_gpu_memory", boom)
    decision = probe_and_evaluate_gpu_gate(
        {"gpu_name": NVIDIA_NAME, "vram_mb": 8 * MB})
    assert decision.tier == TIER_FALLBACK
    assert decision.fallback_reason == REASON_FREE_UNKNOWN


def test_probe_and_evaluate_none_gpu_info_keeps_probe_failed(monkeypatch):
    monkeypatch.setattr(
        gpu_gate, "probe_gpu_memory",
        lambda runner=None, use_cache=True: {"free_mb": 6 * MB, "total_mb": 8 * MB})
    decision = probe_and_evaluate_gpu_gate(None)
    assert decision.fallback_reason == REASON_PROBE_FAILED


# ---- 工厂非侵入式 helper ----

class _Config:
    def __init__(self, data):
        self.data = dict(data)

    def get(self, key, default=None):
        return self.data.get(key, default)


def test_configured_gpu_gate_reads_cache_and_does_not_mutate_config():
    from pet import voice_factory as factory

    data = {
        "voice_chat_hw_gpu_name": NVIDIA_NAME,
        "voice_chat_hw_vram_mb": 8 * MB,
        "voice_chat_asr_backend": LOCAL_ASR_BACKEND,
        "voice_chat_tts_backend": LOCAL_TTS_BACKEND,
    }
    cfg = _Config(data)
    decision = factory.configured_gpu_gate(
        cfg, memory_probe=lambda: {"free_mb": 2 * MB, "total_mb": 8 * MB})
    assert decision.asr_backend == LOCAL_ASR_BACKEND
    assert decision.tts_backend == LOCAL_TTS_BACKEND
    assert decision.warnings
    assert cfg.data == data


def test_configured_gpu_gate_unprobed_is_probe_failed():
    from pet import voice_factory as factory

    cfg = _Config({})
    decision = factory.configured_gpu_gate(cfg, memory_probe=lambda: {"free_mb": 1})
    assert decision.fallback_reason == REASON_PROBE_FAILED


def test_gpu_gate_notice_returns_empty_when_capable():
    from pet import voice_factory as factory

    cfg = _Config({
        "voice_chat_hw_gpu_name": NVIDIA_NAME,
        "voice_chat_hw_vram_mb": 8 * MB,
        "voice_chat_asr_backend": LOCAL_ASR_BACKEND,
        "voice_chat_tts_backend": LOCAL_TTS_BACKEND,
    })
    assert factory.gpu_gate_notice(
        cfg, memory_probe=lambda: {"free_mb": 6 * MB, "total_mb": 8 * MB}) == ""


def test_gpu_gate_notice_reports_warning_for_explicit_local_on_low_vram():
    from pet import voice_factory as factory

    cfg = _Config({
        "voice_chat_hw_gpu_name": NVIDIA_NAME,
        "voice_chat_hw_vram_mb": 8 * MB,
        "voice_chat_asr_backend": LOCAL_ASR_BACKEND,
        "voice_chat_tts_backend": LOCAL_TTS_BACKEND,
    })
    notice = factory.gpu_gate_notice(
        cfg, memory_probe=lambda: {"free_mb": 2 * MB, "total_mb": 8 * MB})
    assert "显式选择" in notice


pytestmark = pytest.mark.core
