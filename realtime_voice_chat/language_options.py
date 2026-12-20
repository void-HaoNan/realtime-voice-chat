# -*- coding: utf-8 -*-
"""语音识别 / 合成语言选项（单一事实来源，纯数据 + 纯函数，仅标准库）。

产品当前只支持中文、英文、日语三种语言；按后端声明可用集合，供首次向导、
设置页与核心工作进程共用。核心包红线：不 import Qt、不依赖可选第三方包。

豆包云实时识别（双向流式 /api/v3/sauc/bigmodel）官方仅支持中文、英文及中文
方言，不提供日语；因此云端识别保持中英两项，本地识别与合成统一为三项。
"""
from __future__ import annotations

__all__ = [
    "DOUBAO_ASR_LANGUAGE_OPTIONS",
    "DOUBAO_TTS_LANGUAGES",
    "GPT_SOVITS_LANGUAGE_OPTIONS",
    "QWEN3_ASR_LANGUAGE_NAMES",
    "QWEN3_ASR_LANGUAGE_OPTIONS",
    "SUPPORTED_LANGUAGE_OPTIONS",
    "TTS_LANGUAGE_OPTIONS",
    "WHISPER_ASR_LANGUAGE_OPTIONS",
    "asr_language_hint",
    "asr_language_options",
    "canonical_tts_language",
    "normalize_language_code",
    "resolve_language_option",
    "tts_language_hint",
    "tts_language_options",
]

#: 产品统一支持的三语种（向导 / 设置页 / 配置清洗共用）。
SUPPORTED_LANGUAGE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("zh", "中文"),
    ("en", "英语"),
    ("ja", "日语"),
)

#: 豆包云实时识别：官方实时双向流式接口仅中英文（默认模型含中文方言）。
DOUBAO_ASR_LANGUAGE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("zh", "中文"),
    ("en", "英语"),
)

#: Qwen3-ASR 在本产品内开放的语种（模型要求的规范英文名）。
QWEN3_ASR_LANGUAGE_NAMES: dict[str, str] = {
    "zh": "Chinese",
    "en": "English",
    "ja": "Japanese",
}

QWEN3_ASR_LANGUAGE_OPTIONS: tuple[tuple[str, str], ...] = SUPPORTED_LANGUAGE_OPTIONS

#: faster-whisper 在本产品内开放的语种。
WHISPER_ASR_LANGUAGE_OPTIONS: tuple[tuple[str, str], ...] = SUPPORTED_LANGUAGE_OPTIONS

#: GPT-SoVITS v5（api_v2 v2+）在本产品内开放的合成语言。
GPT_SOVITS_LANGUAGE_OPTIONS: tuple[tuple[str, str], ...] = SUPPORTED_LANGUAGE_OPTIONS

#: 豆包语音合成 3.0 在本产品内开放的 language_code。
DOUBAO_TTS_LANGUAGES: tuple[tuple[str, str], ...] = SUPPORTED_LANGUAGE_OPTIONS

ASR_LANGUAGE_OPTIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "doubao_cloud": DOUBAO_ASR_LANGUAGE_OPTIONS,
    "qwen3": QWEN3_ASR_LANGUAGE_OPTIONS,
    "whisper": WHISPER_ASR_LANGUAGE_OPTIONS,
}

TTS_LANGUAGE_OPTIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "doubao_cloud": DOUBAO_TTS_LANGUAGES,
    "gpt_sovits": GPT_SOVITS_LANGUAGE_OPTIONS,
}

_ASR_HINTS = {
    "doubao_cloud": "支持中文、英语。",
    "qwen3": "支持中文、英语、日语。",
    "whisper": "支持中文、英语、日语。",
}

_TTS_HINTS = {
    "doubao_cloud": "支持中文、英语、日语。",
    "gpt_sovits": "GPT-SoVITS：支持中文、英语、日语，与参考音频一致。",
}

_BASE_ALIASES = {
    "zh": "zh",
    "cmn": "zh",
    "yue": "zh",
    "en": "en",
    "ja": "ja",
    "jp": "ja",
}


def _norm_backend(backend: object) -> str:
    return str(backend or "").strip().lower()


def asr_language_options(backend: object) -> tuple[tuple[str, str], ...]:
    """按识别后端返回语言选项；未知后端回落到豆包云实时列表。"""
    return ASR_LANGUAGE_OPTIONS.get(_norm_backend(backend), DOUBAO_ASR_LANGUAGE_OPTIONS)


def tts_language_options(backend: object) -> tuple[tuple[str, str], ...]:
    """按合成后端返回语言选项；未知后端回落到豆包云列表。"""
    return TTS_LANGUAGE_OPTIONS.get(_norm_backend(backend), DOUBAO_TTS_LANGUAGES)


def asr_language_hint(backend: object) -> str:
    return _ASR_HINTS.get(_norm_backend(backend), _ASR_HINTS["doubao_cloud"])


def tts_language_hint(backend: object) -> str:
    return _TTS_HINTS.get(_norm_backend(backend), _TTS_HINTS["doubao_cloud"])


def normalize_language_code(value: object, default: str = "zh") -> str:
    """把旧配置 / 手改值归一到支持的三语种码；方言与未知值回落到默认。

    兼容此前版本可能落盘的写法：zh-CN-x-shanghai / en-GB / yue 等归到对应
    语言（zh / en），ko、fr 等已下线的语种与未知值一律回默认 zh。
    """
    raw = str(value or "").strip()
    if not raw:
        return default
    lowered = raw.lower()
    if lowered in ("zh", "en", "ja"):
        return lowered
    base = lowered.replace("_", "-").split("-")[0]
    return _BASE_ALIASES.get(base, default)


def resolve_language_option(
    options: tuple[tuple[str, str], ...], value: object, default: str = "zh"
) -> str:
    """把配置值解析为选项里的规范代码（大小写不敏感）；不在列表则回落默认。"""
    raw = str(value or "").strip()
    if not raw:
        return default
    for code, _label in options:
        if code == raw:
            return code
    lowered = raw.lower()
    for code, _label in options:
        if code.lower() == lowered:
            return code
    normalized = normalize_language_code(raw, default)
    codes = {code for code, _label in options}
    if normalized in codes:
        return normalized
    return default


def canonical_tts_language(value: object) -> str:
    """TTS 语种码规范化：旧方言/地区码归到中文或英文，未知值回 zh。"""
    return normalize_language_code(value, "zh")
