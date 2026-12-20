# -*- coding: utf-8 -*-
"""语音对话缺项主动弹窗：纯逻辑缺项收集 + 弹窗动作接线（offscreen，无网络/进程）。"""
from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QPushButton

from pet import voice_setup_dialog as vsd


@pytest.fixture(scope="module", autouse=True)
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


class FakeConfig:
    def __init__(self, data=None):
        self.data = dict(data or {})
        self._chat_settings = None

    def get(self, key, default=None):
        return self.data.get(key, default)

    def chat_settings(self):
        if self._chat_settings is not None:
            return self._chat_settings
        return SimpleNamespace(active_config=SimpleNamespace(
            api_key_ref="provider/openai-main", api_key=""))


class FakeSecrets:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def get(self, key):
        return self.values.get(key)


class FakeManager:
    def __init__(self, state="running", reason=""):
        self.state = state
        self.reason = reason
        self.calls = 0

    def status(self):
        self.calls += 1
        return {"state": self.state, "reason": self.reason, "owned": False}


def _base_config(**overrides):
    data = {
        "voice_chat_enabled": True,
        "voice_chat_asr_backend": "doubao_cloud",
        "voice_chat_tts_backend": "doubao_cloud",
        "voice_chat_tts_ref_audio": "",
        "voice_chat_tts_service_dir": "",
        "voice_chat_asr_autostart": True,
        "voice_chat_tts_autostart": True,
    }
    data.update(overrides)
    return FakeConfig(data)


def _all_keys():
    return FakeSecrets({
        "provider/openai-main": "llm-key",
        "voice_chat/doubao_key": "doubao-key",
    })


# ---------------------------------------------------------------- 纯逻辑收集
def test_all_configured_cloud_returns_no_issues():
    issues = vsd.collect_voice_setup_issues(
        _base_config(), secrets=_all_keys())
    assert issues == []


def test_voice_chat_disabled_returns_no_issues():
    cfg = _base_config(voice_chat_enabled=False)
    issues = vsd.collect_voice_setup_issues(cfg, secrets=FakeSecrets({}))
    assert issues == []


def test_missing_llm_key_issue_and_action():
    calls = []
    issues = vsd.collect_voice_setup_issues(
        _base_config(),
        secrets=FakeSecrets({"voice_chat/doubao_key": "doubao"}),
        open_settings=lambda page: calls.append(page),
    )
    by_id = {i["id"]: i for i in issues}
    assert "llm_key" in by_id
    issue = by_id["llm_key"]
    assert issue["title"] == "缺少模型 API Key"
    assert issue["settings_page"] == "models"
    label, callback = issue["actions"][0]
    assert "模型与 API" in label
    callback()
    assert calls == ["models"]


def test_llm_key_uses_active_chat_provider_without_legacy():
    cfg = _base_config()
    cfg._chat_settings = SimpleNamespace(
        active_config=SimpleNamespace(api_key_ref="provider/custom", api_key=""))
    secrets = FakeSecrets({
        "provider/custom": "chat-key",
        "voice_chat/doubao_key": "doubao",
    })
    assert vsd.collect_voice_setup_issues(cfg, secrets=secrets) == []


def test_missing_doubao_key_when_cloud_backend():
    issues = vsd.collect_voice_setup_issues(
        _base_config(),
        secrets=FakeSecrets({"provider/openai-main": "llm"}),
    )
    by_id = {i["id"]: i for i in issues}
    assert "doubao_key" in by_id
    assert "豆包云" in by_id["doubao_key"]["reason"]
    assert by_id["doubao_key"]["settings_page"] == "models"


def test_local_asr_and_local_tts_do_not_require_doubao_key(tmp_path):
    service_dir = tmp_path / "GPT-SoVITS"
    (service_dir / "runtime").mkdir(parents=True)
    exe = "python.exe" if os.name == "nt" else "python"
    (service_dir / "runtime" / exe).write_text("", encoding="utf-8")
    (service_dir / "api_v2.py").write_text("", encoding="utf-8")
    cfg = _base_config(
        voice_chat_asr_backend="whisper",
        voice_chat_tts_backend="gpt_sovits",
        voice_chat_tts_ref_audio=r"D:\ref.wav",
        voice_chat_tts_service_dir=str(service_dir),
    )
    issues = vsd.collect_voice_setup_issues(
        cfg,
        secrets=FakeSecrets({"provider/openai-main": "llm"}),
        asr_manager=FakeManager(state="running"),
        tts_manager=FakeManager(state="running"),
    )
    assert issues == []


@pytest.mark.parametrize("state,expected", [
    ("not_installed", "未安装"),
    ("model_missing", "模型未下载"),
    ("failed", "启动失败"),
    ("probe_failed", "无响应"),
    ("stopped", "未启动"),
])
def test_local_asr_states_collected(state, expected):
    cfg = _base_config(voice_chat_asr_backend="whisper")
    issues = vsd.collect_voice_setup_issues(
        cfg,
        secrets=_all_keys(),
        asr_manager=FakeManager(state=state, reason="原因X"),
    )
    assert len(issues) == 1
    issue = issues[0]
    assert issue["id"] == "asr_service"
    assert expected in issue["title"]
    assert "原因X" in issue["reason"] or state == "stopped"


def test_local_asr_model_missing_has_download_and_guide_actions():
    calls = {"settings": [], "guides": [], "urls": [], "recheck": 0}

    def recheck():
        calls["recheck"] += 1

    cfg = _base_config(voice_chat_asr_backend="qwen3")
    issues = vsd.collect_voice_setup_issues(
        cfg,
        secrets=_all_keys(),
        asr_manager=FakeManager(state="model_missing"),
        open_settings=lambda page: calls["settings"].append(page),
        open_guide=lambda name: calls["guides"].append(name),
        open_url=lambda url: calls["urls"].append(url),
        recheck=recheck,
    )
    issue = issues[0]
    labels = {label: cb for label, cb in issue["actions"]}
    assert "下载模型" in labels
    assert "打开安装指引" in labels
    assert "重新检查" in labels
    labels["下载模型"]()
    assert calls["urls"] == [vsd.QWEN3_ASR_MODEL_URL]
    labels["打开安装指引"]()
    assert calls["guides"] == [vsd.LOCAL_ASR_GUIDE]
    labels["重新检查"]()
    assert calls["recheck"] == 1


def test_gpt_sovits_missing_ref_audio_and_install_dir(tmp_path):
    cfg = _base_config(
        voice_chat_tts_backend="gpt_sovits",
        voice_chat_tts_ref_audio="",
        voice_chat_tts_service_dir=str(tmp_path / "missing"),
    )
    issues = vsd.collect_voice_setup_issues(cfg, secrets=_all_keys())
    ids = {i["id"] for i in issues}
    assert {"tts_ref_audio", "tts_install"} <= ids
    install = next(i for i in issues if i["id"] == "tts_install")
    assert "缺少 GPT-SoVITS 安装目录" in install["reason"]
    labels = {label for label, _cb in install["actions"]}
    assert "打开安装指引" in labels


def test_gpt_sovits_service_failed_and_stopped(tmp_path):
    service_dir = tmp_path / "GPT-SoVITS"
    (service_dir / "runtime").mkdir(parents=True)
    exe = "python.exe" if os.name == "nt" else "python"
    (service_dir / "runtime" / exe).write_text("", encoding="utf-8")
    (service_dir / "api_v2.py").write_text("", encoding="utf-8")
    cfg = _base_config(
        voice_chat_tts_backend="gpt_sovits",
        voice_chat_tts_ref_audio=r"D:\ref.wav",
        voice_chat_tts_service_dir=str(service_dir),
    )
    failed = vsd.collect_voice_setup_issues(
        cfg, secrets=_all_keys(),
        tts_manager=FakeManager(state="failed", reason="端口被占用"))
    assert any(i["id"] == "tts_service" and "端口被占用" in i["reason"] for i in failed)
    stopped = vsd.collect_voice_setup_issues(
        cfg, secrets=_all_keys(),
        tts_manager=FakeManager(state="stopped"))
    assert any(i["id"] == "tts_service" and "未运行" in i["title"] for i in stopped)


def test_voice_error_collected_and_deduplicated():
    issues = vsd.collect_voice_setup_issues(
        _base_config(voice_chat_asr_backend="whisper"),
        secrets=_all_keys(),
        asr_manager=FakeManager(state="running"),
        voice_error="语音对话启动失败：端口被占用",
    )
    assert [i["id"] for i in issues] == ["voice_error"]
    assert "端口被占用" in issues[0]["reason"]

    # 与已收集的缺密钥重复时不再叠加一条泛化 voice_error
    issues2 = vsd.collect_voice_setup_issues(
        _base_config(),
        secrets=FakeSecrets({}),
        voice_error="语音对话启动失败：缺少模型 API Key",
    )
    assert "voice_error" not in {i["id"] for i in issues2}


# ---------------------------------------------------------------- 弹窗
def test_dialog_shows_cards_and_runs_callbacks():
    calls = {"settings": [], "guides": [], "urls": [], "recheck": 0}
    cfg = _base_config(
        voice_chat_asr_backend="whisper",
        voice_chat_tts_backend="gpt_sovits",
        voice_chat_tts_ref_audio="",
        voice_chat_tts_service_dir="",
    )

    def recheck():
        calls["recheck"] += 1
        return []

    issues = vsd.collect_voice_setup_issues(
        cfg,
        secrets=FakeSecrets({}),
        asr_manager=FakeManager(state="model_missing"),
        open_settings=lambda page: calls["settings"].append(page),
        open_guide=lambda name: calls["guides"].append(name),
        open_url=lambda url: calls["urls"].append(url),
        recheck=recheck,
    )
    dialog = vsd.VoiceSetupDialog(
        issues,
        open_settings=lambda page: calls["settings"].append(page),
        open_guide=lambda name: calls["guides"].append(name),
        open_url=lambda url: calls["urls"].append(url),
        recheck=recheck,
    )
    try:
        assert dialog.title_label.text() == "语音对话还差一点配置"
        assert dialog.isModal() is False
        ids = [card.property("issueId") for card in dialog._cards]
        assert "llm_key" in ids and "asr_service" in ids
        buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
        assert "打开设置" in buttons and "稍后再说" in buttons

        buttons["下载模型"].click()
        assert calls["urls"] == [vsd.ASR_MODEL_URL]
        buttons["去「模型与 API」配置"].click()
        assert calls["settings"] == ["models"]
        buttons["打开设置"].click()
        assert calls["settings"][-1] == "models"
        buttons["稍后再说"].click()
        assert dialog.isVisible() is False
    finally:
        dialog.deleteLater()
        QApplication.processEvents()


def test_dialog_recheck_updates_issues_and_closes_when_resolved():
    cfg = _base_config()
    issues = vsd.collect_voice_setup_issues(
        cfg, secrets=FakeSecrets({}), recheck=lambda: [])
    dialog = vsd.VoiceSetupDialog(issues, recheck=lambda: [])
    try:
        assert dialog.issues
        dialog._run_recheck()
        assert dialog.issues == []
    finally:
        dialog.deleteLater()
        QApplication.processEvents()


def test_dialog_default_action_routing_uses_guide_url_helpers(monkeypatch):
    calls = {"guides": [], "urls": [], "settings": []}
    monkeypatch.setattr(
        vsd, "open_guide_file",
        lambda name, **_kw: calls["guides"].append(name) or True)
    monkeypatch.setattr(
        vsd, "open_url",
        lambda url: calls["urls"].append(url) or True)
    dialog = vsd.VoiceSetupDialog(
        [{
            "id": "asr_service",
            "title": "本地语音识别模型未下载",
            "reason": "x",
            "actions": [
                ("下载模型", None),
                ("打开安装指引", None),
                ("去「模型与 API」配置", None),
            ],
        }],
        open_settings=lambda page: calls["settings"].append(page),
    )
    try:
        buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
        buttons["下载模型"].click()
        buttons["打开安装指引"].click()
        buttons["去「模型与 API」配置"].click()
        assert calls["urls"] == [vsd.ASR_MODEL_URL]
        assert calls["guides"] == [vsd.LOCAL_ASR_GUIDE]
        assert calls["settings"] == ["models"]
    finally:
        dialog.deleteLater()
        QApplication.processEvents()


def test_open_guide_file_missing_returns_false(tmp_path):
    assert vsd.open_guide_file("not-there.md", repo_root=tmp_path) is False


def test_open_guide_file_and_url_use_desktop_services(monkeypatch, tmp_path):
    guide = tmp_path / "LOCAL-ASR-安装指引.md"
    guide.write_text("guide", encoding="utf-8")
    opened = []
    monkeypatch.setattr(
        vsd, "QDesktopServices",
        SimpleNamespace(openUrl=lambda url: opened.append(url.toString()) or True))
    monkeypatch.delattr(vsd.os, "startfile", raising=False)
    assert vsd.open_guide_file(guide.name, repo_root=tmp_path) is True
    assert vsd.open_url(vsd.ASR_MODEL_URL) is True
    assert len(opened) == 2
    assert opened[0].endswith(guide.name)
    assert opened[1] == vsd.ASR_MODEL_URL


def test_whisper_model_missing_still_uses_whisper_download_url():
    calls = {"urls": []}
    cfg = _base_config(voice_chat_asr_backend="whisper")
    issues = vsd.collect_voice_setup_issues(
        cfg,
        secrets=_all_keys(),
        asr_manager=FakeManager(state="model_missing"),
        open_url=lambda url: calls["urls"].append(url),
    )
    labels = {label: cb for label, cb in issues[0]["actions"]}
    labels["下载模型"]()
    assert calls["urls"] == [vsd.ASR_MODEL_URL]


def test_default_asr_manager_passes_qwen3_backend(monkeypatch, tmp_path):
    captured = {}

    class FakeServiceManager:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def status(self):
            return {"state": "stopped"}

    monkeypatch.setattr(
        "realtime_voice_chat.asr_service.LocalAsrServiceManager", FakeServiceManager)
    cfg = _base_config(voice_chat_asr_backend="qwen3")
    cfg.dir = tmp_path
    manager = vsd._default_asr_manager(cfg)
    assert manager is not None
    assert captured["backend"] == "qwen3"
    assert captured["url"] == vsd.voice_factory.QWEN3_LOCAL_ASR_URL
    assert captured["status_path"].replace("\\", "/").endswith(
        "voice-qwen3-asr-service.json")
