# -*- coding: utf-8 -*-
"""首次向导第 3 步「语音配置」：二选一、许可确认闸门、下载进度/失败/重试、跳过与返回。"""
from __future__ import annotations

import os
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

import pet.onboarding_wizard as onboarding  # noqa: E402
import pet.tts_secrets as tts_secrets  # noqa: E402
from pet.config import Config  # noqa: E402
from pet.onboarding_wizard import (  # noqa: E402
    DOUBAO_KEY_REF,
    ONBOARDING_VERSION,
    OnboardingWizard,
)


def _qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module", autouse=True)
def _ensure_qapp():
    app = _qapp()
    yield app
    app.processEvents()


def _close(wizard):
    try:
        wizard.close()
        wizard.deleteLater()
    except Exception:
        pass
    _qapp().processEvents()


def _reach_voice_page(wizard):
    wizard.next_button.click()  # welcome -> template
    wizard.next_button.click()  # template -> provider
    assert wizard.stack.currentIndex() == 2
    wizard.next_button.click()  # save chat -> voice page
    assert wizard.stack.currentIndex() == 3
    return wizard


def _manifest(published=True, size_mb=100):
    return SimpleNamespace(
        id="asr-demo",
        title="示例本地语音包",
        version="1.0.0",
        license_name="MIT",
        disk_mb=100,
        archive=SimpleNamespace(published=published, size=int(size_mb * 1024 * 1024)),
    )


def _cloud_plan(config):
    return {
        "mode": "cloud",
        "asr_backend": "doubao_cloud",
        "tts_backend": "doubao_cloud",
        "packs": (),
        "cloud_key_needed": True,
        "gpu_text": "显卡：尚未检测到（将按低配推荐豆包云语音）",
        "summary": "推荐豆包云语音（填写豆包语音 Key，无需下载）。",
        "install_root": "",
        "total_size_mb": 0.0,
        "disk_ok": True,
    }


def _local_plan(published=True, *, cloud_key_needed=False, asr="qwen3", tts="gpt_sovits",
                packs=None):
    if packs is None:
        packs = (_manifest(published=published),)
    return {
        "mode": "local_both" if tts == "gpt_sovits" else "local_whisper_cloud",
        "asr_backend": asr,
        "tts_backend": tts,
        "packs": tuple(packs),
        "cloud_key_needed": cloud_key_needed,
        "gpu_text": "显卡：NVIDIA GeForce RTX 5070（显存 8192 MB）",
        "summary": "推荐本地语音（离线可用）",
        "install_root": "C:/packs/asr-demo",
        "total_size_mb": 100.0,
        "disk_ok": True,
    }


class FakeJob:
    def __init__(self, manifest=None):
        self.manifest = manifest
        self._events = []
        self.started = False
        self.cancelled = False
        self._running = False

    def start(self):
        self.started = True
        self._running = True

    def poll(self):
        events = list(self._events)
        self._events = []
        return events

    def push(self, *event):
        self._events.append(event)

    def cancel(self):
        self.cancelled = True
        self._running = False

    def is_running(self):
        return self._running


def _install_fake_tts_secrets(monkeypatch):
    records = {}

    def fake_get(ref):
        return records.get(ref, "")

    def fake_set(ref, value):
        if not ref:
            return False
        if not value:
            records.pop(ref, None)
            return False
        records[ref] = value
        return True

    monkeypatch.setattr(tts_secrets, "get", fake_get)
    monkeypatch.setattr(tts_secrets, "set", fake_set)
    return records


def _make_wizard(cfg, *, plan_fn, jobs=None):
    def factory(config, local=False):
        return plan_fn(config, local=local)

    created = []

    def job_factory(manager, manifest):
        job = FakeJob(manifest)
        created.append(job)
        return job

    wizard = OnboardingWizard(cfg, recommend_plan_fn=factory,
                              voice_job_factory=job_factory)
    return wizard, created


# ---------------------------------------------------------------- 豆包 / 稍后
def test_voice_page_defaults_to_doubao_on_cloud_plan_and_saves_key(tmp_path, monkeypatch):
    records = _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, _jobs = _make_wizard(
        cfg, plan_fn=lambda config, local=False: _cloud_plan(config))
    try:
        _reach_voice_page(wizard)
        assert wizard.voice_doubao_radio.isChecked() is True
        assert "豆包云" in wizard.voice_plan_label.text()
        wizard.voice_doubao_key_edit.setText("db-secret-1")
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        assert records[DOUBAO_KEY_REF] == "db-secret-1"
        assert cfg.get("voice_chat_asr_backend") == "doubao_cloud"
        assert cfg.get("voice_chat_tts_backend") == "doubao_cloud"
        assert cfg.get("onboarding_version") == ONBOARDING_VERSION
        summary = wizard.summary_label.text()
        assert "豆包云" in summary and "已保存豆包语音 Key" in summary
        # Key 不落明文 config.json
        text = (cfg.dir / "config.json").read_text(encoding="utf-8")
        assert "db-secret-1" not in text
    finally:
        _close(wizard)


def test_voice_doubao_empty_key_warns_in_summary(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, _jobs = _make_wizard(
        cfg, plan_fn=lambda config, local=False: _cloud_plan(config))
    try:
        _reach_voice_page(wizard)
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        assert "尚未填写豆包语音 Key" in wizard.summary_label.text()
    finally:
        _close(wizard)


def test_voice_later_choice_keeps_backends_and_saves_version(tmp_path):
    cfg = Config(tmp_path)
    wizard, created = _make_wizard(
        cfg, plan_fn=lambda config, local=False: _cloud_plan(config))
    try:
        _reach_voice_page(wizard)
        wizard.voice_later_radio.setChecked(True)
        assert wizard.voice_local_box.isHidden() is True
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        assert "稍后配置" in wizard.summary_label.text()
        assert cfg.get("onboarding_version") == ONBOARDING_VERSION
        assert created == []
    finally:
        _close(wizard)


# ---------------------------------------------------------------- 本地包闸门 / 安装 / 失败
def test_voice_local_requires_consent_checkbox_before_download(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, created = _make_wizard(
        cfg, plan_fn=lambda config, local=False: (
            _local_plan(published=True) if local else _cloud_plan(config)))
    try:
        _reach_voice_page(wizard)
        wizard.voice_local_radio.setChecked(True)
        assert wizard.voice_local_box.isHidden() is False
        assert "示例本地语音包" in wizard.voice_local_detail_label.text()
        assert wizard.voice_local_consent_checkbox.isEnabled() is True
        # 默认未勾选：点击下一步只保存选择，不启动下载
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        assert created == []
        assert "未勾选" in wizard.summary_label.text()
        assert cfg.get("voice_chat_asr_backend") == "qwen3"
        assert cfg.get("voice_chat_tts_backend") == "gpt_sovits"
    finally:
        _close(wizard)


def test_voice_local_checked_installs_then_summarizes(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, created = _make_wizard(
        cfg, plan_fn=lambda config, local=False: (
            _local_plan(published=True) if local else _cloud_plan(config)))
    try:
        _reach_voice_page(wizard)
        wizard.voice_local_radio.setChecked(True)
        wizard.voice_local_consent_checkbox.setChecked(True)
        wizard.next_button.click()
        assert wizard._voice_busy is True
        assert wizard.stack.currentIndex() == 3
        assert len(created) == 1 and created[0].started is True
        assert wizard.voice_local_progress_bar.isHidden() is False
        created[0].push("progress", {"stage": "downloading", "fraction": 0.5,
                                     "message": "正在下载 示例本地语音包…"})
        wizard._poll_voice_pack_job()
        assert wizard.voice_local_progress_bar.value() == 50
        created[0].push("done", {"state": "installed", "version": "1.0.0"})
        wizard._poll_voice_pack_job()
        assert wizard.stack.currentIndex() == 4
        assert wizard._voice_busy is False
        summary = wizard.summary_label.text()
        assert "已安装" in summary and "示例本地语音包" in summary
        assert cfg.get("voice_chat_asr_backend") == "qwen3"
        assert cfg.get("voice_chat_tts_backend") == "gpt_sovits"
        assert wizard.voice_local_progress_bar.isHidden() is True
    finally:
        _close(wizard)


def test_voice_local_unpublished_pack_saves_selection_only(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, created = _make_wizard(
        cfg, plan_fn=lambda config, local=False: (
            _local_plan(published=False) if local else _cloud_plan(config)))
    try:
        _reach_voice_page(wizard)
        wizard.voice_local_radio.setChecked(True)
        assert wizard.voice_local_consent_checkbox.isEnabled() is False
        assert "尚未发布" in wizard.voice_local_detail_label.text()
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        assert created == []
        assert "尚未发布" in wizard.summary_label.text()
        assert cfg.get("voice_chat_asr_backend") == "qwen3"
    finally:
        _close(wizard)


def test_voice_local_install_failure_allows_retry_or_continue(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, created = _make_wizard(
        cfg, plan_fn=lambda config, local=False: (
            _local_plan(published=True) if local else _cloud_plan(config)))
    try:
        _reach_voice_page(wizard)
        wizard.voice_local_radio.setChecked(True)
        wizard.voice_local_consent_checkbox.setChecked(True)
        wizard.next_button.click()
        first = created[0]
        first.push("error", {"code": "download_failed", "message": "网络断开"})
        wizard._poll_voice_pack_job()
        assert wizard._voice_busy is False
        assert wizard.voice_warning_label.isHidden() is False
        assert "网络断开" in wizard.voice_warning_label.text()
        assert wizard.voice_retry_button.isHidden() is False
        assert wizard.voice_continue_button.isHidden() is False

        # 重试：重新启动同一个包的安装作业
        wizard.voice_retry_button.click()
        assert wizard._voice_busy is True
        assert len(created) == 2
        second = created[1]
        second.push("error", {"code": "download_failed", "message": "仍然失败"})
        wizard._poll_voice_pack_job()
        assert wizard._voice_busy is False

        # 仅保存选择，稍后下载
        wizard.voice_continue_button.click()
        assert wizard.stack.currentIndex() == 4
        assert "未完成安装" in wizard.summary_label.text()
        assert cfg.get("voice_chat_asr_backend") == "qwen3"
    finally:
        _close(wizard)


def test_voice_local_cloud_key_needed_saves_doubao_key(tmp_path, monkeypatch):
    records = _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    plan = _local_plan(published=True, cloud_key_needed=True, asr="whisper",
                       tts="doubao_cloud", packs=())
    wizard, created = _make_wizard(
        cfg, plan_fn=lambda config, local=False: (
            plan if local else _cloud_plan(config)))
    try:
        _reach_voice_page(wizard)
        wizard.voice_local_radio.setChecked(True)
        wizard.voice_doubao_key_edit.setText("db-key-2")
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        assert created == []
        assert records[DOUBAO_KEY_REF] == "db-key-2"
        assert cfg.get("voice_chat_asr_backend") == "whisper"
        assert cfg.get("voice_chat_tts_backend") == "doubao_cloud"
        summary = wizard.summary_label.text()
        assert "本地引擎" in summary and "已保存豆包语音 Key" in summary
    finally:
        _close(wizard)


def test_voice_page_back_navigation_and_cancel_job_on_close(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, created = _make_wizard(
        cfg, plan_fn=lambda config, local=False: (
            _local_plan(published=True) if local else _cloud_plan(config)))
    try:
        _reach_voice_page(wizard)
        wizard.voice_later_radio.setChecked(True)
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        wizard.back_button.click()  # 摘要 -> 语音
        assert wizard.stack.currentIndex() == 3
        wizard.back_button.click()  # 语音 -> 模型配置
        assert wizard.stack.currentIndex() == 2

        wizard.next_button.click()  # 回到语音页
        wizard.voice_local_radio.setChecked(True)
        wizard.voice_local_consent_checkbox.setChecked(True)
        wizard.next_button.click()
        job = created[0]
        assert wizard._voice_busy is True
        wizard.done(0)
        assert job.cancelled is True
    finally:
        _close(wizard)


def test_voice_page_labels_wrap_without_clipping(tmp_path):
    """向导语音页说明文字不能被固定高度裁切（实机回归：推荐文案 3 行被 2 行高度遮挡）。"""
    cfg = Config(tmp_path)
    long_plan = dict(_cloud_plan(cfg))
    long_plan["summary"] = (
        "显卡：NVIDIA GeForce RTX 5060 Laptop GPU（显存 8151 MB）："
        "推荐本地语音（Qwen3-ASR 识别 + GPT-SoVITS 合成），离线可用；"
        "需下载本地语音包并确认许可。启动语音对话时会再检查空闲显存。")
    wizard, _created = _make_wizard(
        cfg, plan_fn=lambda c, local=False: long_plan if not local else _local_plan())
    try:
        _reach_voice_page(wizard)
        for label in (wizard.voice_gpu_label, wizard.voice_plan_label,
                      wizard.voice_doubao_hint, wizard.voice_local_detail_label):
            assert label.wordWrap() is True
            assert label.maximumHeight() >= 16777215, "说明文字不得锁死高度导致裁切"
        assert "推荐本地语音" in wizard.voice_plan_label.text()
        # 切到本地包后详情完整显示（不截断）
        wizard.voice_local_radio.setChecked(True)
        detail = wizard.voice_local_detail_label.text()
        assert "需要下载" in detail and "许可" in detail
        assert wizard.voice_local_detail_label.maximumHeight() >= 16777215
    finally:
        _close(wizard)

def test_voice_page_dialog_grows_so_labels_and_radio_icons_are_not_clipped(tmp_path, monkeypatch):
    """切到语音页后对话框必须长高：标签不被裁切、单选按钮图标不被压扁。"""
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, _created = _make_wizard(
        cfg, plan_fn=lambda c, local=False: _local_plan(published=False))
    try:
        wizard.show()
        _qapp().processEvents()
        _reach_voice_page(wizard)
        wizard.voice_local_radio.setChecked(True)
        wizard._fit_dialog_to_pages()
        _qapp().processEvents()
        page = wizard.voice_page
        page_hfw = page.layout().heightForWidth(page.width())
        if page_hfw and page_hfw > 0:
            assert wizard.stack.minimumHeight() >= page_hfw
            assert page.height() >= page_hfw
        detail = wizard.voice_local_detail_label
        detail_hfw = detail.heightForWidth(detail.width())
        if detail_hfw and detail_hfw > 0:
            assert detail.height() >= detail_hfw
        for radio in (wizard.voice_doubao_radio, wizard.voice_local_radio,
                      wizard.voice_later_radio):
            hint_h = radio.sizeHint().height()
            if hint_h > 0:
                assert radio.height() >= hint_h, f"{radio.objectName()} 被压缩裁切"
        assert wizard.stack.minimumHeight() > 0
    finally:
        _close(wizard)


def test_voice_local_external_component_job_writes_config_updates(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    import pet.voice_components as vc

    manifest = SimpleNamespace(
        id="tts-gpt-sovits",
        title="GPT-SoVITS 本地语音合成",
        version="v5",
        license_name="MIT",
        disk_mb=18000,
        archive=SimpleNamespace(published=True, size=10_644_626_883),
        external=True,
    )
    cfg = Config(tmp_path)
    created = []

    class FakeExternalJob:
        def __init__(self, component, config, *, consent=True):
            self.component = component
            self.config = config
            self.consent = consent
            self._events = []
            self.started = False
            self.cancelled = False
            created.append(self)

        def start(self):
            self.started = True

        def poll(self):
            events = list(self._events)
            self._events = []
            return events

        def push(self, *event):
            self._events.append(event)

        def cancel(self):
            self.cancelled = True

    monkeypatch.setattr(vc, "VoiceComponentJob", FakeExternalJob)

    def plan_fn(config, local=False):
        if local:
            return _local_plan(published=True, asr="whisper", tts="gpt_sovits",
                               cloud_key_needed=False, packs=(manifest,))
        return _cloud_plan(config)

    wizard = OnboardingWizard(cfg, recommend_plan_fn=plan_fn)
    try:
        _reach_voice_page(wizard)
        wizard.voice_local_radio.setChecked(True)
        assert wizard.voice_local_consent_checkbox.isEnabled() is True
        wizard.voice_local_consent_checkbox.setChecked(True)
        wizard.next_button.click()
        assert wizard._voice_busy is True
        assert len(created) == 1 and created[0].started is True
        assert created[0].consent is True
        assert wizard.voice_cancel_button.isHidden() is False
        created[0].push("progress", {"fraction": 0.25, "message": "正在下载 GPT-SoVITS…"})
        wizard._poll_voice_pack_job()
        assert wizard.voice_local_progress_bar.value() == 25
        created[0].push("done", {
            "state": "installed",
            "version": "v5",
            "config_updates": {"voice_chat_tts_service_dir": "X:/tts/gpt-sovits"},
        })
        wizard._poll_voice_pack_job()
        assert wizard.stack.currentIndex() == 4
        assert wizard._voice_busy is False
        assert wizard.voice_cancel_button.isHidden() is True
        assert cfg.get("voice_chat_tts_service_dir") == "X:/tts/gpt-sovits"
        assert cfg.get("voice_chat_asr_backend") == "whisper"
        assert cfg.get("voice_chat_tts_backend") == "gpt_sovits"
        assert "已安装" in wizard.summary_label.text()
    finally:
        _close(wizard)


def test_voice_local_ready_components_skip_download(tmp_path):
    cfg = Config(tmp_path)
    created = []
    plan = _local_plan(published=True, asr="whisper", tts="gpt_sovits",
                       cloud_key_needed=False, packs=())
    wizard, created = _make_wizard(
        cfg, plan_fn=lambda config, local=False: plan if local else _cloud_plan(config))
    try:
        _reach_voice_page(wizard)
        wizard.voice_local_radio.setChecked(True)
        assert "已就绪" in wizard.voice_local_detail_label.text()
        assert wizard.voice_local_consent_checkbox.isEnabled() is False
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 4
        assert created == []
        assert "已就绪" in wizard.summary_label.text()
        assert cfg.get("voice_chat_asr_backend") == "whisper"
        assert cfg.get("voice_chat_tts_backend") == "gpt_sovits"
    finally:
        _close(wizard)


def test_voice_local_cancel_button_cancels_active_job(tmp_path, monkeypatch):
    _install_fake_tts_secrets(monkeypatch)
    cfg = Config(tmp_path)
    wizard, created = _make_wizard(
        cfg, plan_fn=lambda config, local=False: (
            _local_plan(published=True) if local else _cloud_plan(config)))
    try:
        _reach_voice_page(wizard)
        wizard.voice_local_radio.setChecked(True)
        wizard.voice_local_consent_checkbox.setChecked(True)
        wizard.next_button.click()
        job = created[0]
        assert wizard.voice_cancel_button.isHidden() is False
        wizard.voice_cancel_button.click()
        assert job.cancelled is True
        job.push("cancelled", {"message": "已取消下载"})
        wizard._poll_voice_pack_job()
        assert wizard._voice_busy is False
        assert "已取消下载" in wizard.voice_warning_label.text()
        assert wizard.voice_retry_button.isHidden() is False
    finally:
        _close(wizard)
