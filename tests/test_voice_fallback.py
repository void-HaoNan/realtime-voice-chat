# -*- coding: utf-8 -*-
"""本地语音服务回退（Q10 B / Q12 A）：纯逻辑候选/切云/恢复 + App 接线。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from pet import voice_fallback as vf
from realtime_voice_chat.gpu_gate import evaluate_gpu_gate


class FakeConfig:
    def __init__(self, data=None, *, with_save=True):
        self.data = dict(data or {})
        self._with_save = with_save
        self.sets = []
        self.saves = 0

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value
        self.sets.append((key, value))

    def save(self):
        if not self._with_save:
            raise AssertionError("不应调用 save")
        self.saves += 1
        return True


def _cloud_config(**overrides):
    data = {
        "voice_chat_asr_backend": "doubao_cloud",
        "voice_chat_tts_backend": "doubao_cloud",
    }
    data.update(overrides)
    return FakeConfig(data)


# ---------------------------------------------------------------- GPU 门候选
def test_gpu_gate_blocks_local_asr_creates_prompt():
    cfg = _cloud_config(voice_chat_asr_backend="qwen3")
    decision = evaluate_gpu_gate(
        None, asr_backend="qwen3", explicit_asr=True, explicit_tts=True)
    prompt = vf.collect_local_fallback_candidates(cfg, gate_decision=decision)
    assert prompt is not None
    assert prompt.kinds == ("asr",)
    assert prompt.affected == ("asr",)
    assert prompt.reason_code == decision.fallback_reason
    assert prompt.previous_asr_backend == "qwen3"
    assert prompt.previous_tts_backend == "doubao_cloud"
    assert "未能探测显卡显存" in prompt.user_message
    assert "豆包云" in prompt.user_message and "重试本地" in prompt.user_message


def test_gpu_gate_blocks_local_tts_creates_prompt():
    cfg = _cloud_config(voice_chat_tts_backend="gpt_sovits")
    decision = evaluate_gpu_gate(
        {"gpu_name": "AMD Radeon RX 7900 XTX", "vram_mb": 24 * 1024, "free_mb": 20 * 1024},
        asr_backend="doubao_cloud", tts_backend="gpt_sovits",
        explicit_asr=True, explicit_tts=True)
    prompt = vf.collect_local_fallback_candidates(cfg, gate_decision=decision)
    assert prompt is not None
    assert prompt.kinds == ("tts",)
    assert prompt.previous_tts_backend == "gpt_sovits"
    assert "未检测到 NVIDIA 显卡" in prompt.user_message


def test_gpu_gate_blocks_both_local_backends():
    cfg = _cloud_config(
        voice_chat_asr_backend="qwen3", voice_chat_tts_backend="gpt_sovits")
    decision = evaluate_gpu_gate(
        {"gpu_name": "NVIDIA GeForce RTX 3060", "vram_mb": 6 * 1024,
         "free_mb": 2 * 1024},
        asr_backend="qwen3", tts_backend="gpt_sovits",
        explicit_asr=True, explicit_tts=True)
    prompt = vf.collect_local_fallback_candidates(cfg, gate_decision=decision)
    assert prompt is not None
    assert prompt.kinds == ("asr", "tts")
    assert "本地语音识别与本地语音合成不可用" in prompt.user_message
    assert "空闲显存不足" in prompt.user_message


def test_cloud_backends_ignore_gpu_gate_decision():
    cfg = _cloud_config()
    decision = evaluate_gpu_gate(None, explicit_asr=True, explicit_tts=True)
    assert vf.collect_local_fallback_candidates(cfg, gate_decision=decision) is None


def test_whisper_is_cpu_fallback_not_blocked_by_gpu_gate():
    cfg = _cloud_config(voice_chat_asr_backend="whisper")
    decision = evaluate_gpu_gate(
        None, asr_backend="whisper", explicit_asr=True, explicit_tts=True)
    assert vf.collect_local_fallback_candidates(cfg, gate_decision=decision) is None


def test_gate_low_free_does_not_trigger_when_local_service_is_running():
    """本地服务已 running 时不再因自身占用导致的低空闲显存弹回退。"""
    cfg = _cloud_config(
        voice_chat_asr_backend="qwen3", voice_chat_tts_backend="gpt_sovits")
    decision = evaluate_gpu_gate(
        {"gpu_name": "NVIDIA GeForce RTX 5060 Laptop GPU", "vram_mb": 8151,
         "free_mb": 1730},
        asr_backend="qwen3", tts_backend="gpt_sovits",
        explicit_asr=True, explicit_tts=True)
    assert not decision.can_run_local_asr and not decision.can_run_local_tts
    assert vf.collect_local_fallback_candidates(
        cfg, gate_decision=decision,
        asr_status={"state": "running", "reason": ""},
        tts_status={"state": "running", "reason": ""},
    ) is None
    # 只运行其中一个时，另一个仍按门禁提示
    prompt = vf.collect_local_fallback_candidates(
        cfg, gate_decision=decision,
        asr_status={"state": "running", "reason": ""},
        tts_status={"state": "starting", "reason": ""},
    )
    assert prompt is not None and prompt.kinds == ("tts",)


def test_gate_ok_explicit_local_does_not_trigger():
    cfg = _cloud_config(
        voice_chat_asr_backend="qwen3", voice_chat_tts_backend="gpt_sovits")
    decision = evaluate_gpu_gate(
        {"gpu_name": "NVIDIA GeForce RTX 4070", "vram_mb": 8 * 1024,
         "free_mb": 6 * 1024},
        asr_backend="qwen3", tts_backend="gpt_sovits",
        explicit_asr=True, explicit_tts=True)
    assert decision.can_run_local_asr and decision.can_run_local_tts
    assert decision.kept_explicit_asr and decision.kept_explicit_tts
    assert vf.collect_local_fallback_candidates(cfg, gate_decision=decision) is None


# ---------------------------------------------------------------- 本地服务状态候选
@pytest.mark.parametrize("state,reason,expected_text", [
    ("failed", "端口被占用", "端口被占用"),
    ("not_installed", "未安装本地语音转写组件（faster-whisper）", "未安装本地语音转写组件"),
    ("model_missing", "缺少本地语音转写模型，请下载模型", "缺少本地语音转写模型"),
    ("probe_failed", "探测超时（http://127.0.0.1:8001）", "探测超时"),
])
def test_asr_service_failure_states_create_prompt_with_real_reason(state, reason, expected_text):
    cfg = _cloud_config(voice_chat_asr_backend="qwen3")
    prompt = vf.collect_local_fallback_candidates(
        cfg, asr_status={"state": state, "reason": reason})
    assert prompt is not None
    assert prompt.kinds == ("asr",)
    assert prompt.reason_code == f"asr_service_{state}"
    assert expected_text in prompt.user_message
    assert "本地语音识别不可用" in prompt.user_message
    if state in ("not_installed", "model_missing"):
        assert "显卡" not in prompt.user_message


def test_tts_service_failure_state_uses_real_reason():
    cfg = _cloud_config(voice_chat_tts_backend="gpt_sovits")
    prompt = vf.collect_local_fallback_candidates(
        cfg, tts_status={"state": "failed", "reason": "runtime\\python.exe 缺失"})
    assert prompt is not None
    assert prompt.kinds == ("tts",)
    assert "runtime\\python.exe 缺失" in prompt.user_message
    assert prompt.previous_tts_backend == "gpt_sovits"


def test_stopped_requires_autostart_and_starting_requires_failure_reason():
    cfg = _cloud_config(voice_chat_asr_backend="whisper")
    assert vf.collect_local_fallback_candidates(
        cfg, asr_status={"state": "stopped", "reason": "未启动"},
        asr_autostart=False) is None
    stopped = vf.collect_local_fallback_candidates(
        cfg, asr_status={"state": "stopped", "reason": "本地语音转写服务已安装但未启动"},
        asr_autostart=True)
    assert stopped is not None and "已安装但未启动" in stopped.user_message

    assert vf.collect_local_fallback_candidates(
        cfg, asr_status={"state": "starting", "reason": "本地语音转写服务正在启动（模型加载中）"},
        asr_autostart=True) is None
    failed_start = vf.collect_local_fallback_candidates(
        cfg, asr_status={"state": "starting", "reason": "加载模型失败：CUDA out of memory"},
        asr_autostart=True)
    assert failed_start is not None
    assert "加载模型失败" in failed_start.user_message


def test_running_service_creates_no_prompt():
    cfg = _cloud_config(
        voice_chat_asr_backend="qwen3", voice_chat_tts_backend="gpt_sovits")
    assert vf.collect_local_fallback_candidates(
        cfg,
        asr_status={"state": "running", "reason": ""},
        tts_status={"state": "running", "reason": ""},
    ) is None


# ---------------------------------------------------------------- 错误文案候选
def test_error_text_hits_local_tts_and_asr_backends():
    tts_cfg = _cloud_config(voice_chat_tts_backend="gpt_sovits")
    prompt = vf.collect_local_fallback_candidates(
        tts_cfg, error_text="GPT-SoVITS 合成失败：参考音频无效")
    assert prompt is not None and prompt.kinds == ("tts",)
    assert "参考音频无效" in prompt.user_message

    asr_cfg = _cloud_config(voice_chat_asr_backend="qwen3")
    prompt = vf.collect_local_fallback_candidates(
        asr_cfg, error_text="本地语音识别服务连接 http://127.0.0.1:8002 失败")
    assert prompt is not None and prompt.kinds == ("asr",)
    assert "8002" in prompt.user_message


def test_error_text_ignored_for_cloud_backends_or_unrelated_error():
    cfg = _cloud_config()
    assert vf.collect_local_fallback_candidates(
        cfg, error_text="GPT-SoVITS 合成失败：参考音频无效") is None
    tts_cfg = _cloud_config(voice_chat_tts_backend="gpt_sovits")
    assert vf.collect_local_fallback_candidates(
        tts_cfg, error_text="缺少模型 API Key") is None


# ---------------------------------------------------------------- 切云 / 恢复纯逻辑
def test_switch_to_cloud_updates_backends_and_pending_retries():
    cfg = _cloud_config(
        voice_chat_asr_backend="qwen3", voice_chat_tts_backend="gpt_sovits")
    prompt = vf.FallbackPrompt(
        kinds=("asr", "tts"),
        affected=("asr", "tts"),
        reason_code="no_nvidia",
        user_message="x",
        previous_asr_backend="qwen3",
        previous_tts_backend="gpt_sovits",
    )
    updates, saved = vf.switch_to_cloud_updates(cfg, prompt)
    assert updates == {
        "voice_chat_asr_backend": "doubao_cloud",
        "voice_chat_local_retry_asr": "qwen3",
        "voice_chat_tts_backend": "doubao_cloud",
        "voice_chat_local_retry_tts": "gpt_sovits",
    }
    assert saved["asr"] == "qwen3"
    assert saved["voice_chat_local_retry_asr"] == "qwen3"
    assert saved["tts"] == "gpt_sovits"
    assert saved["voice_chat_local_retry_tts"] == "gpt_sovits"


def test_switch_to_cloud_updates_only_affected_backend_and_keeps_whisper():
    cfg = _cloud_config(
        voice_chat_asr_backend="whisper", voice_chat_tts_backend="gpt_sovits")
    prompt = vf.FallbackPrompt(
        kinds=("asr",),
        affected=("asr",),
        reason_code="asr_service_failed",
        user_message="x",
        previous_asr_backend="whisper",
        previous_tts_backend="gpt_sovits",
    )
    updates, _saved = vf.switch_to_cloud_updates(cfg, prompt)
    assert updates == {
        "voice_chat_asr_backend": "doubao_cloud",
        "voice_chat_local_retry_asr": "whisper",
    }


def test_restore_pending_restores_only_when_current_is_cloud_or_empty():
    cfg = FakeConfig({
        "voice_chat_asr_backend": "doubao_cloud",
        "voice_chat_local_retry_asr": "qwen3",
        "voice_chat_tts_backend": "",
        "voice_chat_local_retry_tts": "gpt_sovits",
    })
    updates = vf.restore_pending_local_retries(cfg)
    assert updates == {
        "voice_chat_asr_backend": "qwen3",
        "voice_chat_local_retry_asr": "",
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_local_retry_tts": "",
    }


def test_restore_pending_clears_without_overwriting_manual_choice():
    cfg = FakeConfig({
        "voice_chat_asr_backend": "whisper",
        "voice_chat_local_retry_asr": "qwen3",
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_local_retry_tts": "gpt_sovits",
    })
    updates = vf.restore_pending_local_retries(cfg)
    assert "voice_chat_asr_backend" not in updates
    assert "voice_chat_tts_backend" not in updates
    assert updates == {
        "voice_chat_local_retry_asr": "",
        "voice_chat_local_retry_tts": "",
    }


def test_restore_pending_invalid_value_is_cleared_and_empty_is_noop():
    cfg = FakeConfig({
        "voice_chat_asr_backend": "doubao_cloud",
        "voice_chat_local_retry_asr": "doubao_cloud",
    })
    assert vf.restore_pending_local_retries(cfg) == {
        "voice_chat_local_retry_asr": ""}
    assert vf.restore_pending_local_retries(FakeConfig({})) == {}


# ---------------------------------------------------------------- App 接线
def _bare_shell(config):
    import pet.app as app_mod

    shell = app_mod.AppShell.__new__(app_mod.AppShell)
    shell.config = config
    return shell


def test_app_restore_pending_startup_writes_and_saves():
    cfg = FakeConfig({
        "voice_chat_asr_backend": "doubao_cloud",
        "voice_chat_local_retry_asr": "qwen3",
        "voice_chat_tts_backend": "doubao_cloud",
        "voice_chat_local_retry_tts": "gpt_sovits",
    })
    shell = _bare_shell(cfg)
    updates = shell._restore_pending_local_retries_startup()
    assert updates
    assert cfg.data["voice_chat_asr_backend"] == "qwen3"
    assert cfg.data["voice_chat_local_retry_asr"] == ""
    assert cfg.data["voice_chat_tts_backend"] == "gpt_sovits"
    assert cfg.data["voice_chat_local_retry_tts"] == ""
    assert cfg.saves == 1


def test_app_restore_pending_tolerates_config_without_save():
    class NoSaveConfig:
        def __init__(self):
            self.data = {
                "voice_chat_asr_backend": "doubao_cloud",
                "voice_chat_local_retry_asr": "whisper",
            }

        def get(self, key, default=None):
            return self.data.get(key, default)

        def set(self, key, value):
            self.data[key] = value

    cfg = NoSaveConfig()
    shell = _bare_shell(cfg)
    updates = shell._restore_pending_local_retries_startup()
    assert updates["voice_chat_asr_backend"] == "whisper"
    assert cfg.data["voice_chat_asr_backend"] == "whisper"


def test_app_switch_cloud_writes_config_saves_and_resyncs(monkeypatch):
    cfg = FakeConfig({
        "voice_chat_asr_backend": "qwen3",
        "voice_chat_tts_backend": "gpt_sovits",
        "system_notifications_enabled": False,
    })
    shell = _bare_shell(cfg)
    prompt = vf.FallbackPrompt(
        kinds=("asr", "tts"),
        affected=("asr", "tts"),
        reason_code="no_nvidia",
        user_message="本地语音不可用",
        previous_asr_backend="qwen3",
        previous_tts_backend="gpt_sovits",
    )
    shell._voice_fallback_prompt = prompt
    shell._voice_fallback_dialog = None
    shell._voice_chat_failure_text = "旧失败"
    calls = []
    notices = []
    monkeypatch.setattr(shell, "_sync_voice_chat_service", lambda: calls.append("sync"))
    monkeypatch.setattr(
        shell, "_notify_voice_fallback_user", lambda text: notices.append(text))

    shell._voice_fallback_switch_to_cloud()

    assert cfg.data["voice_chat_asr_backend"] == "doubao_cloud"
    assert cfg.data["voice_chat_local_retry_asr"] == "qwen3"
    assert cfg.data["voice_chat_tts_backend"] == "doubao_cloud"
    assert cfg.data["voice_chat_local_retry_tts"] == "gpt_sovits"
    assert cfg.saves == 1
    assert shell._voice_chat_failure_text is None
    assert calls == ["sync"]
    assert notices and "已切换到豆包云" in notices[0]
    assert "下次启动会自动重试本地语音服务" in notices[0]


def test_app_retry_local_stops_service_sets_ack_and_resyncs(monkeypatch):
    cfg = FakeConfig({"voice_chat_asr_backend": "qwen3"})
    shell = _bare_shell(cfg)

    class FakeService:
        def __init__(self):
            self.stopped = 0

        def stop(self):
            self.stopped += 1

    service = FakeService()
    shell.voice_chat_service = service
    shell._voice_chat_started = True
    shell._voice_chat_config_sig = ("sig",)
    shell._voice_chat_failure_text = "失败原因"
    shell._voice_fallback_dialog = None
    shell._voice_fallback_prompt = SimpleNamespace(user_message="x")
    seen = {}
    notices = []

    def fake_sync():
        seen["ack"] = shell._voice_fallback_retry_ack
        seen["service"] = shell.voice_chat_service
        seen["started"] = shell._voice_chat_started
        seen["signature"] = shell._voice_chat_config_sig

    monkeypatch.setattr(shell, "_sync_voice_chat_service", fake_sync)
    monkeypatch.setattr(shell, "_voice_chat_hide_bubble", lambda: None)
    monkeypatch.setattr(
        shell, "_notify_voice_fallback_user", lambda text: notices.append(text))

    shell._voice_fallback_retry_local()

    assert service.stopped == 1
    assert shell.voice_chat_service is None
    assert seen == {"ack": True, "service": None, "started": False, "signature": None}
    assert shell._voice_fallback_retry_ack is True
    assert shell._voice_chat_failure_text is None
    assert notices and "正在重试本地语音服务" in notices[0]


def test_app_retry_ack_suppresses_followup_fallback_dialog(monkeypatch):
    import pet.feature_activation as fa

    monkeypatch.setattr(fa, "is_active", lambda fid: fid == "voice_chat")
    cfg = FakeConfig({
        "voice_chat_enabled": True,
        "voice_chat_asr_backend": "qwen3",
        "voice_chat_hw_vram_mb": 8192,
    })
    shell = _bare_shell(cfg)
    shell._voice_fallback_retry_ack = True
    called = []
    monkeypatch.setattr(shell, "_collect_voice_fallback_prompt",
                        lambda **_k: called.append(1) or "prompt")
    monkeypatch.setattr(shell, "_schedule_voice_fallback_dialog",
                        lambda *_a, **_k: called.append(2))
    assert shell._maybe_schedule_voice_fallback_dialog(error_text="x") is None
    assert called == []


def test_maybe_schedule_default_skips_gate_and_prestart_uses_it(monkeypatch):
    import pet.feature_activation as fa

    monkeypatch.setattr(fa, "is_active", lambda fid: fid == "voice_chat")
    cfg = FakeConfig({"voice_chat_enabled": True})
    shell = _bare_shell(cfg)
    seen = []
    monkeypatch.setattr(shell, "_collect_voice_fallback_prompt",
                        lambda **kw: seen.append(kw) or None)

    shell._maybe_schedule_voice_fallback_dialog()
    assert seen[-1]["include_gate"] is False
    assert seen[-1]["include_status"] is True

    shell._maybe_schedule_voice_fallback_dialog(
        error_text="", include_gate=True, include_status=False)
    assert seen[-1]["include_gate"] is True
    assert seen[-1]["include_status"] is False
    assert seen[-1]["error_text"] == ""


def test_app_collect_uses_gpu_gate_only_when_cache_present(monkeypatch):
    from pet import voice_factory

    calls = []

    def fake_gate(config, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            can_run_local_asr=False,
            can_run_local_tts=True,
            kept_explicit_asr=True,
            kept_explicit_tts=False,
            fallback_reason="free_vram_low",
            user_message="NVIDIA 空闲显存不足 4GB，已保留显式本地 ASR",
            warnings=("已保留你显式选择的本地 ASR（qwen3）",),
        )

    monkeypatch.setattr(voice_factory, "configured_gpu_gate", fake_gate)

    cfg_no_cache = FakeConfig({
        "voice_chat_asr_backend": "qwen3",
        "voice_chat_hw_vram_mb": -1,
    })
    shell = _bare_shell(cfg_no_cache)
    assert shell._collect_voice_fallback_prompt() is None
    assert calls == []

    cfg = FakeConfig({
        "voice_chat_asr_backend": "qwen3",
        "voice_chat_hw_vram_mb": 8192,
    })
    shell = _bare_shell(cfg)
    prompt = shell._collect_voice_fallback_prompt()
    assert prompt is not None and prompt.kinds == ("asr",)
    assert calls and calls[0]["explicit_asr"] is True
    assert calls[0]["explicit_tts"] is True
    assert "空闲显存不足" in prompt.user_message


def test_app_collect_reads_existing_manager_status_without_constructing(monkeypatch):
    class FakeManager:
        def __init__(self):
            self.calls = 0

        def status(self):
            self.calls += 1
            return {"state": "failed", "reason": "模型加载崩溃"}

    cfg = FakeConfig({
        "voice_chat_asr_backend": "whisper",
        "voice_chat_hw_vram_mb": -1,
    })
    shell = _bare_shell(cfg)
    mgr = FakeManager()
    shell._asr_service_manager = mgr
    prompt = shell._collect_voice_fallback_prompt()
    assert mgr.calls == 1
    assert prompt is not None and "模型加载崩溃" in prompt.user_message


def test_app_error_notify_triggers_fallback_collection(monkeypatch):
    cfg = FakeConfig({
        "voice_chat_enabled": True,
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_hw_vram_mb": -1,
        "system_notifications_enabled": False,
    })
    shell = _bare_shell(cfg)
    seen = []
    monkeypatch.setattr(
        shell, "_maybe_schedule_voice_fallback_dialog",
        lambda **kwargs: seen.append(kwargs))
    monkeypatch.setattr(shell, "_schedule_voice_setup_dialog", lambda *_a, **_k: None)
    shell._voice_chat_error_notify("tts", "GPT-SoVITS 本地合成失败：参考音频无效")
    assert seen and seen[0]["error_text"] == "GPT-SoVITS 本地合成失败：参考音频无效"


def test_bare_shell_close_and_later_tolerate_missing_state():
    shell = _bare_shell(FakeConfig({}))
    shell._voice_fallback_later()
    shell._close_voice_fallback_dialog()


def test_gate_candidate_uses_per_backend_block_reason():
    cfg = _cloud_config(voice_chat_tts_backend="gpt_sovits")
    decision = evaluate_gpu_gate(
        {"gpu_name": "NVIDIA GeForce RTX 5060 Laptop GPU", "vram_mb": 8151,
         "free_mb": 4 * 1024},
        asr_backend="doubao_cloud", tts_backend="gpt_sovits",
        explicit_asr=True, explicit_tts=True)
    prompt = vf.collect_local_fallback_candidates(cfg, gate_decision=decision)
    assert prompt is not None and prompt.kinds == ("tts",)
    assert "空闲显存不足 5GB" in prompt.user_message
    assert "TTS 回退豆包云" not in prompt.user_message
    assert "已保留你显式选择" not in prompt.user_message


def test_vram_shortage_prompt_uses_friendly_copy_and_actions():
    cfg = _cloud_config(voice_chat_tts_backend="gpt_sovits")
    decision = evaluate_gpu_gate(
        {"gpu_name": "NVIDIA GeForce RTX 5060 Laptop GPU", "vram_mb": 8151,
         "free_mb": 2048},
        asr_backend="doubao_cloud", tts_backend="gpt_sovits",
        explicit_asr=True, explicit_tts=True)
    prompt = vf.collect_local_fallback_candidates(cfg, gate_decision=decision)
    assert prompt is not None and prompt.kinds == ("tts",)
    message = prompt.user_message
    assert "空闲显存不足 3GB" in message
    assert "当前可用约 2.0GB" in message
    assert "MiB" not in message
    assert "重试本地" in message and "豆包云" in message
    assert "关闭" in message and "占用显卡" in message
    assert "是否切换到豆包云" not in message


def test_gpu_gate_reason_without_fallback_code_still_gets_vram_copy():
    """3–5GB 空闲档只挡本地 TTS 时 fallback_reason 为空（reason_code=gpu_gate），仍按显存不足提示。"""
    cfg = _cloud_config(voice_chat_tts_backend="gpt_sovits")
    decision = evaluate_gpu_gate(
        {"gpu_name": "NVIDIA GeForce RTX 5060 Laptop GPU", "vram_mb": 8151,
         "free_mb": 4096},
        asr_backend="doubao_cloud", tts_backend="gpt_sovits",
        explicit_asr=True, explicit_tts=True)
    assert decision.fallback_reason == ""
    prompt = vf.collect_local_fallback_candidates(cfg, gate_decision=decision)
    assert prompt is not None and prompt.reason_code == "gpu_gate"
    assert "当前可用约 4.0GB" in prompt.user_message
    assert "关闭" in prompt.user_message and "重试本地" in prompt.user_message


def test_app_prestart_gate_probes_running_local_services(monkeypatch):
    from pet import voice_factory

    def fake_gate(config, **kwargs):
        return SimpleNamespace(
            can_run_local_asr=False,
            can_run_local_tts=False,
            kept_explicit_asr=True,
            kept_explicit_tts=True,
            fallback_reason="free_vram_low",
            user_message="旧文案",
            warnings=("已保留你显式选择的本地 ASR（qwen3）",
                      "已保留你显式选择的本地 TTS（gpt_sovits）"),
            asr_block_reason="NVIDIA 空闲显存不足 3GB（实测空闲 2000 MiB）",
            tts_block_reason="NVIDIA 空闲显存不足 5GB（实测空闲 2000 MiB）",
        )

    monkeypatch.setattr(voice_factory, "configured_gpu_gate", fake_gate)
    alive = {"8002": False, "9880": True}
    probed = []

    def fake_alive(url, **kwargs):
        probed.append(url)
        return any(key in url and value for key, value in alive.items())

    monkeypatch.setattr(voice_factory, "local_endpoint_alive", fake_alive)
    cfg = FakeConfig({
        "voice_chat_asr_backend": "qwen3",
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_asr_url": "http://127.0.0.1:8002",
        "voice_chat_tts_url": "http://127.0.0.1:9880",
        "voice_chat_hw_vram_mb": 8192,
    })
    shell = _bare_shell(cfg)
    prompt = shell._collect_voice_fallback_prompt(
        error_text="", include_gate=True, include_status=False)
    assert probed == ["http://127.0.0.1:8002", "http://127.0.0.1:9880"]
    assert prompt is not None and prompt.kinds == ("asr",)
    assert "本地语音合成不可用" not in prompt.user_message
    assert "本地语音识别不可用" in prompt.user_message

    alive["8002"] = True
    assert shell._collect_voice_fallback_prompt(
        error_text="", include_gate=True, include_status=False) is None


def test_app_prestart_gate_skips_endpoint_probe_when_capable(monkeypatch):
    from pet import voice_factory

    def fake_gate(config, **kwargs):
        return SimpleNamespace(
            can_run_local_asr=True,
            can_run_local_tts=True,
            kept_explicit_asr=True,
            kept_explicit_tts=True,
            fallback_reason="",
            user_message="",
            warnings=(),
            asr_block_reason="",
            tts_block_reason="",
        )

    monkeypatch.setattr(voice_factory, "configured_gpu_gate", fake_gate)
    probed = []
    monkeypatch.setattr(
        voice_factory, "local_endpoint_alive",
        lambda url, **kwargs: probed.append(url) or True)
    cfg = FakeConfig({
        "voice_chat_asr_backend": "qwen3",
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_hw_vram_mb": 8192,
    })
    shell = _bare_shell(cfg)
    assert shell._collect_voice_fallback_prompt(
        error_text="", include_gate=True, include_status=False) is None
    assert probed == []


def test_local_endpoint_alive_only_probes_loopback(monkeypatch):
    import socket

    from pet import voice_factory

    assert voice_factory.local_endpoint_alive("") is False
    assert voice_factory.local_endpoint_alive("http://192.0.2.1:9880") is False
    assert voice_factory.local_endpoint_alive("not a url") is False
    calls = []

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_create(addr, timeout=None):
        calls.append((addr, timeout))
        return _Conn()

    monkeypatch.setattr(socket, "create_connection", fake_create)
    assert voice_factory.local_endpoint_alive("http://127.0.0.1:9880", timeout=0.1) is True
    assert calls == [(("127.0.0.1", 9880), 0.1)]
