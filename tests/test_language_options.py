# -*- coding: utf-8 -*-
"""语言选项单一事实来源：产品仅支持中文 / 英语 / 日语，含旧值归一与后端集合。"""
from __future__ import annotations

import pytest

from realtime_voice_chat import language_options as lo

pytestmark = pytest.mark.core


def test_supported_catalog_is_chinese_english_japanese_only():
    assert lo.SUPPORTED_LANGUAGE_OPTIONS == (
        ("zh", "中文"), ("en", "英语"), ("ja", "日语"),
    )
    assert lo.tts_language_options("doubao_cloud") == lo.SUPPORTED_LANGUAGE_OPTIONS
    assert lo.tts_language_options("gpt_sovits") == lo.SUPPORTED_LANGUAGE_OPTIONS
    assert lo.asr_language_options("qwen3") == lo.SUPPORTED_LANGUAGE_OPTIONS
    assert lo.asr_language_options("whisper") == lo.SUPPORTED_LANGUAGE_OPTIONS


def test_doubao_cloud_asr_keeps_only_official_chinese_and_english():
    opts = lo.asr_language_options("doubao_cloud")
    assert [code for code, _ in opts] == ["zh", "en"]


def test_catalog_codes_are_accepted_by_installed_local_engines():
    utils = pytest.importorskip("qwen_asr.inference.utils")
    assert set(lo.QWEN3_ASR_LANGUAGE_NAMES.values()) <= set(utils.SUPPORTED_LANGUAGES)
    assert len(lo.QWEN3_ASR_LANGUAGE_NAMES) == 3
    tokenizer = pytest.importorskip("faster_whisper.tokenizer")
    assert {"zh", "en", "ja"} <= set(tokenizer._LANGUAGE_CODES)


def test_normalize_and_resolve_handle_legacy_codes_and_fallbacks():
    assert lo.normalize_language_code(" zh ") == "zh"
    assert lo.normalize_language_code("EN") == "en"
    assert lo.normalize_language_code("ja") == "ja"
    assert lo.normalize_language_code("zh-CN-x-shanghai") == "zh"
    assert lo.normalize_language_code("en-GB") == "en"
    assert lo.normalize_language_code("yue") == "zh"
    assert lo.normalize_language_code("ko") == "zh"
    assert lo.normalize_language_code("fr") == "zh"
    assert lo.normalize_language_code("") == "zh"

    cloud = lo.asr_language_options("doubao_cloud")
    local = lo.asr_language_options("qwen3")
    assert lo.resolve_language_option(cloud, "ja") == "zh"
    assert lo.resolve_language_option(local, "ja") == "ja"
    assert lo.resolve_language_option(local, "EN") == "en"
    assert lo.resolve_language_option(local, "zh-CN-x-beijing") == "zh"
    assert lo.resolve_language_option(local, "ko") == "zh"
    assert lo.resolve_language_option(local, "not-a-language") == "zh"

    assert lo.canonical_tts_language("zh-cn-x-sichuan") == "zh"
    assert lo.canonical_tts_language("en-GB") == "en"
    assert lo.canonical_tts_language("ja") == "ja"
    assert lo.canonical_tts_language("auto") == "zh"
    assert lo.canonical_tts_language("") == "zh"


def test_language_hints_are_concise_and_backend_specific():
    cloud_asr = lo.asr_language_hint("doubao_cloud")
    assert cloud_asr == "支持中文、英语。"
    assert "日语" not in cloud_asr
    for backend in ("qwen3", "whisper"):
        hint = lo.asr_language_hint(backend)
        assert "中文" in hint and "英语" in hint and "日语" in hint
    tts_cloud = lo.tts_language_hint("doubao_cloud")
    assert tts_cloud == "支持中文、英语、日语。"
    gpt = lo.tts_language_hint("gpt_sovits")
    assert "GPT-SoVITS" in gpt and "日语" in gpt
    for hint in (cloud_asr, tts_cloud, gpt,
                 lo.asr_language_hint("qwen3"), lo.asr_language_hint("whisper")):
        assert "119" not in hint and "100" not in hint and "30" not in hint
