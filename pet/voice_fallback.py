# -*- coding: utf-8 -*-
"""本地语音服务回退决策（纯逻辑，stdlib，Qt-free）。

回退策略：
- 显存不足（GPU 门判定本地后端不可运行）或本地服务启动失败时，收集回退候选，
  由宿主弹窗让用户选择「切到豆包云 / 重试本地」；
- 切到豆包云时把原先后端写入 pending 重试键（``voice_chat_local_retry_asr`` /
  ``voice_chat_local_retry_tts``）；下次启动若对应后端仍是豆包云（或空），自动
  恢复为原先后端，实现「切云后下次启动自动重试本地」；用户手动改成其他非云
  后端时不覆盖。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

LOCAL_ASR_BACKEND = "qwen3"
WHISPER_BACKEND = "whisper"
LOCAL_TTS_BACKEND = "gpt_sovits"
CLOUD_BACKEND = "doubao_cloud"

LOCAL_ASR_BACKENDS = (LOCAL_ASR_BACKEND, WHISPER_BACKEND)
LOCAL_TTS_BACKENDS = (LOCAL_TTS_BACKEND,)

PENDING_ASR_KEY = "voice_chat_local_retry_asr"
PENDING_TTS_KEY = "voice_chat_local_retry_tts"

KIND_ASR = "asr"
KIND_TTS = "tts"
KIND_ORDER = (KIND_ASR, KIND_TTS)

#: 本地服务明确失败状态（与 asr_service/tts_service 的 state 对齐）
FAILURE_STATES = frozenset({"failed", "not_installed", "probe_failed", "model_missing"})

_REASON_TEXT = {
    "probe_failed": "未能探测显卡显存",
    "no_nvidia": "未检测到 NVIDIA 显卡",
    "free_vram_unknown": "无法获取 NVIDIA 空闲显存",
    "total_vram_low": "NVIDIA 总显存不足",
    "free_vram_low": "NVIDIA 空闲显存不足",
    "gpu_gate": "当前显卡不满足本地语音运行条件",
}

_TTS_ERROR_HINTS = (
    "gpt-sovits", "gpt_sovits", "gptsovits", "sovits", "参考音频",
    "9880", "本地合成", "本地语音合成", "本地 tts", "本地tts",
    "tts 服务", "tts服务", "语音合成失败", "合成失败",
)
_ASR_ERROR_HINTS = (
    "本地语音识别", "本地语音转写", "本地 asr", "本地asr",
    "asr 服务", "asr服务", "asr 失败", "asr失败",
    "8001", "8002", "qwen3-asr", "qwen3_asr", "faster-whisper", "whisper",
)
_GENERIC_LOCAL_HINTS = ("本地语音服务", "本地语音不可用")

_FAILURE_REASON_HINTS = (
    "失败", "错误", "异常", "超时", "占用", "拒绝", "无法", "未能",
    "崩溃", "退出", "error", "failed", "fail", "timeout", "exception",
)

#: 显存不足类原因码（GPU 门/回退提示据此换更易懂的文案与标题）
VRAM_REASON_CODES = frozenset({"free_vram_low", "total_vram_low"})

_VRAM_DETAIL_RE = re.compile(r"（实测(空闲|总显存)\s*(\d+)\s*MiB）")


def is_vram_shortage(reason_code: str = "", detail: str = "") -> bool:
    """是否属于显存不足类提示（原因码或详情文本命中）。"""
    return str(reason_code or "") in VRAM_REASON_CODES or "显存不足" in str(detail or "")


def _friendly_vram_detail(detail: str) -> str:
    """把「（实测空闲 4210 MiB）」换成更直观的 GB 表达，保留前面不足阈值原样。"""
    def _to_gb(match):
        kind, raw = match.group(1), match.group(2)
        try:
            gib = float(raw) / 1024.0
        except (TypeError, ValueError):
            return match.group(0)
        label = "当前可用约" if kind == "空闲" else "当前显卡约"
        return f"（{label} {gib:.1f}GB）"

    return _VRAM_DETAIL_RE.sub(_to_gb, str(detail or ""))


@dataclass(frozen=True)
class FallbackPrompt:
    """本地语音不可用的回退提示（宿主据此弹窗与写配置）。"""

    kinds: tuple[str, ...]
    reason_code: str
    user_message: str
    previous_asr_backend: str
    previous_tts_backend: str
    affected: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()

    @property
    def kind(self) -> str:
        if len(self.kinds) > 1:
            return "both"
        return self.kinds[0] if self.kinds else ""

    def to_dict(self) -> dict:
        return {
            "kinds": list(self.kinds),
            "affected": list(self.affected or self.kinds),
            "kind": self.kind,
            "reason_code": self.reason_code,
            "reasons": list(self.reasons),
            "user_message": self.user_message,
            "previous_asr_backend": self.previous_asr_backend,
            "previous_tts_backend": self.previous_tts_backend,
        }


def _cfg_get(config, key, default=None):
    try:
        return config.get(key, default)
    except Exception:
        return default


def _clean_text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _clean_backend(value, default: str = CLOUD_BACKEND) -> str:
    text = _clean_text(value).lower()
    return text or default


def _field(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _gate_blocks(decision, can_attr: str, kept_attr: str, label: str) -> bool:
    if decision is None:
        return False
    can_run = _field(decision, can_attr, True)
    if can_run is False:
        return True
    if _field(decision, kept_attr, False):
        warnings = _field(decision, "warnings", ()) or ()
        for warning in warnings:
            if label in str(warning):
                return True
    return False


def _gate_detail(decision, kind: str = "") -> str:
    if kind:
        field = "asr_block_reason" if kind == KIND_ASR else "tts_block_reason"
        detail = _clean_text(_field(decision, field, ""))
        if detail:
            return detail
    message = _clean_text(_field(decision, "user_message", ""))
    if message:
        return message
    reason = _clean_text(_field(decision, "fallback_reason", ""))
    return _REASON_TEXT.get(reason, reason or _REASON_TEXT["gpu_gate"])


def _status_reason(status: dict) -> str:
    for key in ("reason", "message", "error", "detail", "last_error"):
        text = _clean_text(status.get(key))
        if text:
            return text
    return ""


def _looks_like_failure_reason(reason: str) -> bool:
    lowered = str(reason or "").lower()
    return any(hint in lowered for hint in _FAILURE_REASON_HINTS)


def _status_candidate(kind: str, status, autostart: bool):
    if not isinstance(status, dict):
        return None
    state = _clean_text(status.get("state")).lower()
    reason = _status_reason(status)
    if state in FAILURE_STATES:
        pass
    elif state == "stopped":
        if not autostart:
            return None
    elif state == "starting":
        if not autostart or not _looks_like_failure_reason(reason):
            return None
    else:
        return None

    label = "本地语音识别" if kind == KIND_ASR else "本地语音合成"
    if state == "failed":
        detail = "服务启动失败"
    elif state == "not_installed":
        detail = "服务未安装"
    elif state == "model_missing":
        detail = "模型未下载"
    elif state == "probe_failed":
        detail = "服务无响应"
    elif state == "stopped":
        detail = "服务未运行"
    else:
        detail = "服务启动异常"
    if reason:
        detail = f"{detail}：{reason}"
    else:
        detail = f"{detail}（{label}当前不可用）"
    return {
        "kind": kind,
        "reason_code": f"{kind}_service_{state}",
        "detail": detail,
    }


def _error_candidate(kind: str, error_text: str, backend: str):
    if not error_text:
        return None
    lowered = error_text.lower()
    if kind == KIND_ASR:
        if backend not in LOCAL_ASR_BACKENDS:
            return None
        hints = _ASR_ERROR_HINTS
    else:
        if backend not in LOCAL_TTS_BACKENDS:
            return None
        hints = _TTS_ERROR_HINTS
    if not any(hint in lowered for hint in hints + _GENERIC_LOCAL_HINTS):
        return None
    return {
        "kind": kind,
        "reason_code": f"{kind}_service_error",
        "detail": f"服务调用失败：{error_text.strip()}",
    }


def _compose_user_message(by_kind: dict, kinds: tuple[str, ...], *,
                          vram_shortage: bool = False) -> str:
    asr_detail = by_kind.get(KIND_ASR, {}).get("detail", "")
    tts_detail = by_kind.get(KIND_TTS, {}).get("detail", "")
    if vram_shortage:
        asr_detail = _friendly_vram_detail(asr_detail)
        tts_detail = _friendly_vram_detail(tts_detail)
    if kinds == (KIND_ASR, KIND_TTS) and asr_detail and asr_detail == tts_detail:
        body = f"本地语音识别与本地语音合成不可用：{asr_detail}"
    else:
        lines = []
        for kind in kinds:
            label = "本地语音识别" if kind == KIND_ASR else "本地语音合成"
            detail = asr_detail if kind == KIND_ASR else tts_detail
            lines.append(f"{label}不可用：{detail}")
        body = "\n".join(lines)
    if vram_shortage:
        return (
            f"{body}\n\n"
            "通常是游戏、浏览器或剪辑软件占用了显卡。"
            "关闭部分占用显卡的程序后，点「重试本地」即可；"
            "也可以先切到豆包云继续使用语音。"
        )
    return f"{body}\n\n是否切换到豆包云，或重试本地语音服务？"


def collect_local_fallback_candidates(
    config,
    *,
    gate_decision=None,
    asr_status=None,
    tts_status=None,
    error_text="",
    asr_autostart=True,
    tts_autostart=True,
):
    """收集本地语音不可用的回退候选；无候选返回 None。

    触发来源：
    a) GPU 门判定当前配置的本地 GPU 后端不可运行（qwen3 / gpt_sovits；
       whisper 是 CPU 兜底不按显存门判）；
    b) 本地服务状态失败（failed / not_installed / probe_failed / model_missing，
       或 autostart 开启时 stopped / 带失败原因的 starting）；
    c) 错误文案命中本地服务失败特征且当前后端为本地。
    """
    asr_backend = _clean_backend(
        _cfg_get(config, "voice_chat_asr_backend", CLOUD_BACKEND))
    tts_backend = _clean_backend(
        _cfg_get(config, "voice_chat_tts_backend", CLOUD_BACKEND))

    candidates = []

    def _status_running(status) -> bool:
        return (isinstance(status, dict)
                and _clean_text(status.get("state")).lower() == "running")

    if gate_decision is not None:
        gate_asr_detail = _gate_detail(gate_decision, KIND_ASR)
        gate_tts_detail = _gate_detail(gate_decision, KIND_TTS)
        gate_reason = _clean_text(_field(gate_decision, "fallback_reason", ""))
        gate_code = gate_reason or "gpu_gate"
        # 本地服务已在运行说明当前显存足够承载该后端；空闲显存低常是本服务自身
        # 占用造成的，不能再据此弹「显存不足」回退提示。
        if (asr_backend == LOCAL_ASR_BACKEND
                and not _status_running(asr_status)
                and _gate_blocks(gate_decision, "can_run_local_asr",
                                 "kept_explicit_asr", "ASR")):
            candidates.append({
                "kind": KIND_ASR,
                "reason_code": gate_code,
                "detail": gate_asr_detail,
            })
        if (tts_backend == LOCAL_TTS_BACKEND
                and not _status_running(tts_status)
                and _gate_blocks(gate_decision, "can_run_local_tts",
                                 "kept_explicit_tts", "TTS")):
            candidates.append({
                "kind": KIND_TTS,
                "reason_code": gate_code,
                "detail": gate_tts_detail,
            })

    if asr_backend in LOCAL_ASR_BACKENDS:
        item = _status_candidate(KIND_ASR, asr_status, bool(asr_autostart))
        if item is not None:
            candidates.append(item)
    if tts_backend in LOCAL_TTS_BACKENDS:
        item = _status_candidate(KIND_TTS, tts_status, bool(tts_autostart))
        if item is not None:
            candidates.append(item)

    text = _clean_text(error_text)
    if text:
        for kind, backend in ((KIND_ASR, asr_backend), (KIND_TTS, tts_backend)):
            item = _error_candidate(kind, text, backend)
            if item is not None:
                candidates.append(item)

    if not candidates:
        return None

    by_kind: dict[str, dict] = {}
    reason_codes: list[str] = []
    for item in candidates:
        kind = item["kind"]
        entry = by_kind.get(kind)
        if entry is None:
            by_kind[kind] = {
                "reason_code": item["reason_code"],
                "details": [item["detail"]],
            }
        elif item["detail"] not in entry["details"]:
            entry["details"].append(item["detail"])
        if item["reason_code"] and item["reason_code"] not in reason_codes:
            reason_codes.append(item["reason_code"])

    kinds = tuple(kind for kind in KIND_ORDER if kind in by_kind)
    for kind in kinds:
        details = by_kind[kind]["details"]
        by_kind[kind]["detail"] = "；".join(details)

    previous_asr = asr_backend or CLOUD_BACKEND
    previous_tts = tts_backend or CLOUD_BACKEND
    vram_shortage = any(is_vram_shortage(code) for code in reason_codes) or any(
        is_vram_shortage("", by_kind[kind]["detail"]) for kind in kinds
    )
    return FallbackPrompt(
        kinds=kinds,
        affected=kinds,
        reason_code=reason_codes[0] if reason_codes else "",
        reasons=tuple(reason_codes),
        user_message=_compose_user_message(
            by_kind, kinds, vram_shortage=vram_shortage),
        previous_asr_backend=previous_asr,
        previous_tts_backend=previous_tts,
    )


def _prompt_kinds(prompt) -> tuple[str, ...]:
    if prompt is None:
        return ()
    raw = _field(prompt, "kinds", None)
    if not raw:
        raw = _field(prompt, "affected", None)
    if not raw:
        single = _field(prompt, "kind", "")
        raw = (single,) if single else ()
    if isinstance(raw, str):
        if raw == "both":
            return (KIND_ASR, KIND_TTS)
        raw = (raw,)
    kinds = []
    for item in raw or ():
        kind = _clean_text(item).lower()
        if kind in KIND_ORDER and kind not in kinds:
            kinds.append(kind)
    return tuple(kind for kind in KIND_ORDER if kind in kinds)


def switch_to_cloud_updates(config, prompt) -> tuple[dict, dict]:
    """生成切到豆包云的配置更新与 pending 重试记录（纯函数，不写盘）。"""
    kinds = _prompt_kinds(prompt)
    if not kinds:
        return {}, {}

    previous_asr = _clean_backend(
        _field(prompt, "previous_asr_backend", None)
        or _cfg_get(config, "voice_chat_asr_backend", CLOUD_BACKEND))
    previous_tts = _clean_backend(
        _field(prompt, "previous_tts_backend", None)
        or _cfg_get(config, "voice_chat_tts_backend", CLOUD_BACKEND))

    updates: dict = {}
    saved: dict = {}
    if KIND_ASR in kinds and previous_asr in LOCAL_ASR_BACKENDS:
        updates["voice_chat_asr_backend"] = CLOUD_BACKEND
        updates[PENDING_ASR_KEY] = previous_asr
        saved[KIND_ASR] = previous_asr
        saved[PENDING_ASR_KEY] = previous_asr
    if KIND_TTS in kinds and previous_tts in LOCAL_TTS_BACKENDS:
        updates["voice_chat_tts_backend"] = CLOUD_BACKEND
        updates[PENDING_TTS_KEY] = previous_tts
        saved[KIND_TTS] = previous_tts
        saved[PENDING_TTS_KEY] = previous_tts
    return updates, saved


def restore_pending_local_retries(config) -> dict:
    """启动时恢复切云前的本地后端（仅当前仍为云/空时），并清空 pending 键。"""
    updates: dict = {}

    raw_asr_value = _cfg_get(config, PENDING_ASR_KEY, "")
    raw_asr_pending = _clean_text(raw_asr_value)
    pending_asr = raw_asr_pending.lower()
    if pending_asr in LOCAL_ASR_BACKENDS:
        current_asr = _clean_backend(
            _cfg_get(config, "voice_chat_asr_backend", CLOUD_BACKEND))
        if current_asr in (CLOUD_BACKEND, ""):
            updates["voice_chat_asr_backend"] = pending_asr
    if raw_asr_value not in (None, ""):
        updates[PENDING_ASR_KEY] = ""

    raw_tts_value = _cfg_get(config, PENDING_TTS_KEY, "")
    raw_tts_pending = _clean_text(raw_tts_value)
    pending_tts = raw_tts_pending.lower()
    if pending_tts in LOCAL_TTS_BACKENDS:
        current_tts = _clean_backend(
            _cfg_get(config, "voice_chat_tts_backend", CLOUD_BACKEND))
        if current_tts in (CLOUD_BACKEND, ""):
            updates["voice_chat_tts_backend"] = pending_tts
    if raw_tts_value not in (None, ""):
        updates[PENDING_TTS_KEY] = ""

    return updates
