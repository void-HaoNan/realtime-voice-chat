# -*- coding: utf-8 -*-
"""语音报时合成后端（豆包云 / 本地 GPT-SoVITS）与共享配置回归。

历史旧后端已从报时注册表退役；本文件覆盖：
1. 纯逻辑：后端清洗迁移、尝试链顺序、共享配置映射、缓存键隔离；
2. 服务层：_TTSWorker 缺 Key/回退、_usable_attempts 可用性过滤、wav 缓存裁剪；
3. provider 契约守卫（只检查报时在用后端）。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from pet import tts, tts_secrets  # noqa: E402
from pet.voice_chime import (  # noqa: E402
    BACKEND_DOUBAO,
    BACKEND_GPT_SOVITS,
    DEFAULT_BACKEND,
    cache_key,
    clean_backend,
    default_chime_config,
    normalize_chime_config,
    synth_attempts,
)


def _attempt(provider_id, **overrides):
    provider = tts.get(provider_id)
    values = provider.values({})
    values.update(overrides)
    return tts.TtsAttempt(provider=provider_id, values=values, plan=provider.plan(values))


# ============================================================ 纯逻辑


def test_registry_only_exposes_new_backends():
    """报时注册表只含豆包云与本地 GPT-SoVITS（旧后端不参与）。"""
    assert tts.get("doubao") is not None
    assert tts.get("gpt_sovits") is not None
    assert DEFAULT_BACKEND == BACKEND_DOUBAO
    assert "voice_chime_tts_backend" not in default_chime_config()


def test_clean_backend_migrates_legacy_values():
    assert clean_backend("gpt_sovits") == "gpt_sovits"
    assert clean_backend("GPT_SOVITS") == "gpt_sovits"
    assert clean_backend("doubao") == "doubao"
    assert clean_backend("doubao_cloud") == "doubao"
    assert clean_backend("NoSuchBackend") == DEFAULT_BACKEND
    for legacy in ("edge", "mimo", "sapi"):
        assert clean_backend(legacy) == BACKEND_DOUBAO


def test_synth_attempts_orders_primary_then_new_fallback():
    """尝试链：主后端在前，回退开关打开时另一个新后端收尾；旧后端绝不出现。"""
    doubao_cfg = normalize_chime_config({"voice_chat_tts_backend": "doubao_cloud"})
    assert [a.provider for a in synth_attempts(doubao_cfg)] == ["doubao", "gpt_sovits"]
    assert [a.ext for a in synth_attempts(doubao_cfg)] == ["mp3", "wav"]

    gpt_cfg = normalize_chime_config({"voice_chat_tts_backend": "gpt_sovits"})
    assert [a.provider for a in synth_attempts(gpt_cfg)] == ["gpt_sovits", "doubao"]
    assert [a.ext for a in synth_attempts(gpt_cfg)] == ["wav", "mp3"]

    no_fallback = normalize_chime_config({
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chime_tts_fallback": False,
    })
    assert [a.provider for a in synth_attempts(no_fallback)] == ["gpt_sovits"]

    for cfg in (doubao_cfg, gpt_cfg, no_fallback):
        providers = {a.provider for a in synth_attempts(cfg)}
        assert providers <= {"doubao", "gpt_sovits"}, f"旧后端不得进入尝试链：{providers}"


def test_cache_key_separates_backends_and_voices():
    text = "现在是上午九点整。加油"
    doubao_cfg = normalize_chime_config({
        "voice_chat_tts_backend": "doubao_cloud",
        "voice_chat_tts_voice": "zh_female_peiqi_uranus_bigtts",
    })
    gpt_cfg = normalize_chime_config({
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_tts_ref_audio": "C:/ref.wav",
        "voice_chat_tts_language": "zh",
    })
    assert cache_key(text, doubao_cfg, "doubao") != cache_key(text, gpt_cfg, "gpt_sovits"), (
        "换后端不得命中同一缓存"
    )
    other_voice = normalize_chime_config({
        "voice_chat_tts_backend": "doubao_cloud",
        "voice_chat_tts_voice": "zh_female_vv_uranus_bigtts",
    })
    assert cache_key(text, doubao_cfg, "doubao") != cache_key(text, other_voice, "doubao"), (
        "换豆包音色必须换缓存"
    )


def test_normalize_chime_config_carries_backend_fields():
    """normalize 输出必须带全部新后端字段（服务层直接消费这些契约键）。"""
    cfg = normalize_chime_config({
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chime_tts_fallback": "false",
        "voice_chat_tts_url": "http://127.0.0.1:9880",
        "voice_chat_tts_ref_audio": "C:/ref.wav",
        "voice_chat_tts_ref_text": "参考文本",
        "voice_chat_tts_language": "en",
    })
    assert cfg["backend"] == BACKEND_GPT_SOVITS
    assert cfg["fallback"] is False, "字符串 'false' 要按假值清洗"
    gpt = cfg["providers"]["gpt_sovits"]
    assert gpt["url"] == "http://127.0.0.1:9880"
    assert gpt["ref_audio"] == "C:/ref.wav"
    assert gpt["prompt_text"] == "参考文本"
    assert gpt["language"] == "en"


# ============================================================ 服务层：worker


def test_worker_without_doubao_key_reports_missing_without_network(tmp_path, monkeypatch):
    """没配豆包 Key：不发请求，回调带回豆包可用性错误码。"""
    import pet.voice.chime_service as svc_mod

    called: list = []
    monkeypatch.setattr("pet.tts.doubao._fetch", lambda *a, **k: called.append(a))
    out = tmp_path / "chime.mp3"
    errors: list[str] = []
    svc_mod._TTSWorker(
        "现在是上午九点整。",
        (_attempt("doubao"),),
        (out,),
        lambda path, text, error: errors.append(error),
    ).run()

    assert errors == [svc_mod.DOUBAO_KEY_MISSING]
    assert called == [], "缺 Key 不该白打一次网络"
    assert not out.exists()


def test_worker_falls_through_to_gpt_sovits_when_doubao_fails(tmp_path, monkeypatch):
    """主后端失败：后备后端接棒，写它自己的缓存文件（wav）并回调成功。"""
    import pet.voice.chime_service as svc_mod

    attempts = (_attempt("doubao", api_key="k"), _attempt("gpt_sovits", ref_audio="C:/ref.wav"))
    paths = (tmp_path / "a.mp3", tmp_path / "b.wav")

    def fake_doubao_synth(text, plan, out_path):
        raise RuntimeError("HTTP 401: invalid api key")

    def fake_gpt_synth(text, plan, out_path):
        Path(out_path).write_bytes(b"RIFF\x00\x00\x00\x00WAVE")

    monkeypatch.setattr(tts.get("doubao"), "synth", fake_doubao_synth)
    monkeypatch.setattr(tts.get("gpt_sovits"), "synth", fake_gpt_synth)

    results: list[tuple] = []
    svc_mod._TTSWorker(
        "现在是上午九点整。", attempts, paths,
        lambda path, text, error: results.append((path, text, error)),
    ).run()

    assert results == [(str(paths[1]), "现在是上午九点整。", "")]
    assert paths[1].read_bytes().startswith(b"RIFF")
    assert not paths[0].exists()


def test_worker_reports_primary_error_when_every_backend_fails(tmp_path, monkeypatch):
    """全失败：回调带走主后端错误（用户选的那个最该知道），后备错误用 | 拼接。"""
    import pet.voice.chime_service as svc_mod

    attempts = (_attempt("doubao", api_key="k"), _attempt("gpt_sovits", ref_audio="C:/ref.wav"))
    paths = (tmp_path / "a.mp3", tmp_path / "b.wav")

    def fake_doubao_synth(text, plan, out_path):
        raise RuntimeError("doubao boom")

    def fake_gpt_synth(text, plan, out_path):
        raise RuntimeError("gpt boom")

    monkeypatch.setattr(tts.get("doubao"), "synth", fake_doubao_synth)
    monkeypatch.setattr(tts.get("gpt_sovits"), "synth", fake_gpt_synth)

    errors: list[str] = []
    svc_mod._TTSWorker(
        "现在是上午九点整。", attempts, paths,
        lambda path, text, error: errors.append(error),
    ).run()

    assert len(errors) == 1
    assert errors[0].startswith("RuntimeError: doubao boom"), "首先报主后端的错"
    assert "gpt boom" in errors[0]


def test_usable_attempts_drops_backends_that_cannot_run(monkeypatch):
    """可用性预判：缺 Key / 缺参考音频的后端直接摘掉，链空时上层走「只有气泡」降级。"""
    import pet.voice.chime_service as svc_mod

    service = svc_mod.VoiceChimeService.__new__(svc_mod.VoiceChimeService)
    service._cfg = normalize_chime_config({"voice_chat_tts_backend": "doubao_cloud"})

    monkeypatch.setattr(svc_mod.tts_secrets, "get", lambda ref: "")
    assert service._usable_attempts() == (), "豆包缺 Key、GPT-SoVITS 缺参考音频 → 全不可用"

    monkeypatch.setattr(svc_mod.tts_secrets, "get", lambda ref: "k")
    assert [a.provider for a in service._usable_attempts()] == [BACKEND_DOUBAO], (
        "有豆包 Key 时只走豆包（GPT-SoVITS 缺参考音频被摘掉）"
    )

    service._cfg = normalize_chime_config({
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_tts_ref_audio": "C:/ref.wav",
    })
    monkeypatch.setattr(svc_mod.tts_secrets, "get", lambda ref: "")
    assert [a.provider for a in service._usable_attempts()] == [BACKEND_GPT_SOVITS], (
        "GPT-SoVITS 配了参考音频即视为可用（服务未启动在 synth 时报错）"
    )


def test_usable_attempts_reads_shared_doubao_key_with_legacy_fallback(monkeypatch):
    """豆包 Key 优先读共享 voice_chat/doubao_key，读不到再回退旧 tts/doubao_api_key。"""
    import pet.voice.chime_service as svc_mod

    service = svc_mod.VoiceChimeService.__new__(svc_mod.VoiceChimeService)
    service._cfg = normalize_chime_config({
        "voice_chat_tts_backend": "doubao_cloud",
        "voice_chime_tts_fallback": False,
    })

    refs: list[str] = []
    monkeypatch.setattr(
        svc_mod.tts_secrets, "get",
        lambda ref: (refs.append(ref) or ("shared-key" if ref == "voice_chat/doubao_key" else "")),
    )
    secrets_map = service._secret_values()
    assert secrets_map == {"doubao": {"api_key": "shared-key"}}
    assert "voice_chat/doubao_key" in refs
    assert "tts/doubao_api_key" not in refs, "共享 Key 存在时不再读旧 ref"

    refs.clear()
    monkeypatch.setattr(
        svc_mod.tts_secrets, "get",
        lambda ref: (refs.append(ref) or ("legacy-key" if ref == "tts/doubao_api_key" else "")),
    )
    secrets_map = service._secret_values()
    assert secrets_map == {"doubao": {"api_key": "legacy-key"}}
    assert refs == ["voice_chat/doubao_key", "tts/doubao_api_key"]


# ============================================================ 缓存维护


def test_prune_cache_counts_wav_files(tmp_path):
    """本地 GPT-SoVITS 的 wav 缓存也必须参与裁剪：只 glob mp3 会让它无上限地涨。"""
    import pet.voice.chime_service as svc_mod

    service = svc_mod.VoiceChimeService.__new__(svc_mod.VoiceChimeService)
    service._cache_dir = tmp_path
    service._last_prune_at = 0.0
    service.MAX_CACHE_FILES = 2
    for index in range(5):
        path = tmp_path / f"chime-{index}.wav"
        path.write_bytes(b"wav")
        os.utime(path, (1000 + index, 1000 + index))

    service._prune_cache()

    remaining = sorted(p.name for p in tmp_path.glob("*.wav"))
    assert len(remaining) == 2, "超上限必须按 mtime 淘汰最旧的 wav"
    assert "chime-0.wav" not in remaining
    assert "chime-4.wav" in remaining


# ============================================================ provider 契约守卫


def test_active_providers_satisfy_the_contract():
    """报时在用后端都必须满足 provider 契约。"""
    from pet.voice_chime import _active_providers

    active = _active_providers()
    assert {p.id for p in active} >= {"doubao", "gpt_sovits"}
    for provider in active:
        assert provider.id and provider.label, f"{provider.id}: 缺少 id/label"
        assert provider.fields, f"{provider.id}: 至少要声明一个可配置字段"
        for spec in provider.fields:
            assert spec.kind in tts.FIELD_KINDS, f"{provider.id}.{spec.name}: 未知控件类型"
            if spec.kind == "secret":
                assert spec.secret_ref, f"{provider.id}.{spec.name}: 密钥字段必须给 secret_ref"
                continue  # 密钥字段的 key 不进 config.json（真值在钥匙串）
            assert spec.key.startswith(("voice_chime_", "voice_chat_tts_")), (
                f"{provider.id}.{spec.name}: 字段键必须是登记过的顶层配置键"
            )
        values = provider.values({})
        plan = provider.plan(values)
        assert plan.get("provider") == provider.id, f"{provider.id}: plan 必须标注 provider"
        assert plan.get("ext"), f"{provider.id}: plan 必须给扩展名（缓存文件名要用）"
        assert provider.flavor(values) == provider.flavor(provider.values({})), (
            f"{provider.id}: flavor 必须只依赖传入的 values（缓存键要稳定）"
        )
        assert isinstance(provider.availability(values), str)


def test_doubao_secret_ref_is_shared_with_voice_chat():
    """豆包 provider 的凭据 ref 指向语音对话共享钥匙串条目。"""
    doubao = tts.get("doubao")
    specs = tts.secret_fields(doubao)
    assert [spec.secret_ref for spec in specs] == ["voice_chat/doubao_key"]
    assert tts_secrets.SERVICE_NAME == "dsh-pet-standalone"


def test_doubao_provider_has_no_retired_chime_fields():
    """退役键随 provider 字段一起删掉：豆包只剩密钥字段，音调固定 15。"""
    doubao = tts.get("doubao")
    assert [spec.name for spec in doubao.fields] == ["api_key"]
    plan = doubao.plan(doubao.values({}))
    assert plan["pitch"] == 15
    assert plan["speaker"] == "zh_female_peiqi_uranus_bigtts"


def test_doubao_secret_field_key_matches_the_settings_row_key():
    """provider 密钥字段的 key 与设置行键同名（voice_chat_doubao_key）。"""
    specs = tts.secret_fields(tts.get("doubao"))
    assert [spec.key for spec in specs] == ["voice_chat_doubao_key"]
    assert [spec.secret_ref for spec in specs] == ["voice_chat/doubao_key"]
