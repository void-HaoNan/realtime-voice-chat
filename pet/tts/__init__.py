# -*- coding: utf-8 -*-
"""TTS 提供者包：注册表 + 内置 provider。

接入新 TTS 的流程见 ``pet/tts/base.py`` 的模块文档。内置 provider 在这里 import
即完成注册（模块顶层无重量级依赖，import 成本可忽略）。
"""

from __future__ import annotations

from .base import (
    FIELD_KINDS,
    TtsAttempt,
    TtsField,
    TtsProvider,
    TtsUnavailable,
    fallback_ids,
    get,
    labels,
    provider_ids,
    providers,
    register,
    secret_fields,
    unregister,
)
from . import doubao, gpt_sovits  # noqa: F401 —— import 即注册（仅豆包云 + 本地 GPT-SoVITS）

__all__ = [
    "FIELD_KINDS",
    "TtsAttempt",
    "TtsField",
    "TtsProvider",
    "TtsUnavailable",
    "doubao",
    "fallback_ids",
    "get",
    "gpt_sovits",
    "labels",
    "provider_ids",
    "providers",
    "register",
    "secret_fields",
    "unregister",
]
