# -*- coding: utf-8 -*-
"""首次使用向导（Step 1）聚焦回归：模板、保存/钥匙串、跳过、测试失败仍可保存、
重开入口、chat 不可用降级、配置键持久化。"""
from __future__ import annotations

import json
import os
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

import pet.chat.models as chat_models  # noqa: E402
import pet.chat.providers as chat_providers  # noqa: E402
import pet.onboarding_wizard as onboarding  # noqa: E402
from pet.config import Config  # noqa: E402
from pet.onboarding_wizard import (  # noqa: E402
    ONBOARDING_VERSION,
    OnboardingWizard,
    open_onboarding_wizard,
    should_show_onboarding,
)


def _qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module", autouse=True)
def _ensure_qapp():
    app = _qapp()
    yield app
    app.processEvents()


@pytest.fixture
def app():
    return _qapp()


def _wait_until(predicate, timeout=5.0):
    app = _qapp()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def _install_fake_secret_store(monkeypatch, *, set_ok=True):
    records = {}

    class FakeSecretStore:
        available = True

        def __init__(self, *args, **kwargs):
            pass

        def set(self, ref, value):
            if not set_ok:
                return False
            records[ref] = value
            return True

        def get(self, ref):
            return records.get(ref, "")

        def clear(self, ref):
            records.pop(ref, None)
            return True

    monkeypatch.setattr(chat_models, "SecretStore", FakeSecretStore)
    return records


def _make_wizard(config):
    return OnboardingWizard(config)


def _goto_provider_page(wizard):
    wizard.next_button.click()  # welcome -> template
    wizard.next_button.click()  # template -> provider
    assert wizard.stack.currentIndex() == 2


def _close_wizard(wizard):
    try:
        wizard.close()
        wizard.deleteLater()
    except Exception:
        pass
    _qapp().processEvents()


def _config_file_text(config) -> str:
    path = config.dir / "config.json"
    return path.read_text(encoding="utf-8") if path.is_file() else ""


# ---------------------------------------------------------------- 配置键与准入
def test_onboarding_version_default_and_persistence(tmp_path):
    cfg = Config(base=tmp_path)
    assert cfg.get("onboarding_version") == 0
    assert should_show_onboarding(cfg) is True

    cfg.set("onboarding_version", "1")
    assert cfg.data["onboarding_version"] == 1
    assert cfg.save() is True
    reloaded = Config(base=tmp_path)
    assert reloaded.get("onboarding_version") == 1
    assert should_show_onboarding(reloaded) is False


def test_should_show_onboarding_handles_dirty_values(tmp_path):
    cfg = Config(base=tmp_path)
    for dirty in ("abc", [1], {"a": 1}, None, -1):
        cfg.data["onboarding_version"] = dirty
        assert should_show_onboarding(cfg) is True
    cfg.data["onboarding_version"] = 1
    assert should_show_onboarding(cfg) is False


# ---------------------------------------------------------------- 模板选择
def test_template_selection_changes_defaults(tmp_path, app):
    cfg = Config(base=tmp_path)
    wizard = _make_wizard(cfg)
    try:
        assert wizard.current_template_id() == "deepseek"
        assert wizard.url_edit.text() == "https://api.deepseek.com"
        assert wizard.model_edit.text() == "deepseek-v4-flash"
        assert wizard.name_edit.text() == "DeepSeek"

        assert wizard.select_template("openai") is True
        assert wizard.current_template_id() == "openai"
        assert wizard.url_edit.text() == "https://api.openai.com"
        assert wizard.model_edit.text() == "gpt-4o-mini"

        assert wizard.select_template("custom") is True
        assert wizard.url_edit.text() == ""
        assert wizard.model_edit.text() == ""

        # 通过下拉框切换同样生效
        wizard.template_combo.setCurrentIndex(wizard.template_combo.findData("deepseek"))
        assert wizard.url_edit.text() == "https://api.deepseek.com"
        assert wizard.model_edit.text() == "deepseek-v4-flash"
    finally:
        _close_wizard(wizard)


# ---------------------------------------------------------------- 保存
def test_save_writes_provider_and_key_to_secret_store_without_plaintext(tmp_path, monkeypatch, app):
    records = _install_fake_secret_store(monkeypatch)
    cfg = Config(base=tmp_path)
    wizard = _make_wizard(cfg)
    try:
        assert wizard.select_template("openai") is True
        wizard.name_edit.setText("我的兼容服务")
        wizard.url_edit.setText("https://relay.example.com/v1")
        wizard.model_edit.setText("gpt-4o-mini")
        wizard.api_key_edit.setText("sk-secret-12345")
        _goto_provider_page(wizard)
        assert wizard.stack.currentIndex() == 2

        wizard.next_button.click()
        assert wizard.completed is True
        assert wizard.stack.currentIndex() == 3

        settings = cfg.chat_settings()
        provider = settings.active_config
        assert provider.name == "我的兼容服务"
        assert provider.base_url == "https://relay.example.com/v1"
        assert provider.model == "gpt-4o-mini"
        assert provider.api_key == ""
        assert records.get(provider.api_key_ref) == "sk-secret-12345"
        assert cfg.get("onboarding_version") == ONBOARDING_VERSION
        assert should_show_onboarding(cfg) is False

        text = _config_file_text(cfg)
        assert text, "保存后应写出 config.json"
        assert "sk-secret-12345" not in text, "API Key 不得明文写入 config.json"
        payload = json.loads(text)
        provider_payload = payload["chat"]["providers"][settings.active_provider]
        assert "api_key" not in provider_payload
        assert provider_payload["base_url"] == "https://relay.example.com/v1"
        assert payload["onboarding_version"] == 1

        reloaded = Config(base=tmp_path)
        assert should_show_onboarding(reloaded) is False
        assert reloaded.chat_settings().active_config.model == "gpt-4o-mini"
    finally:
        _close_wizard(wizard)


def test_keyring_failure_keeps_key_in_memory_only(tmp_path, monkeypatch, app):
    records = _install_fake_secret_store(monkeypatch, set_ok=False)
    cfg = Config(base=tmp_path)
    wizard = _make_wizard(cfg)
    try:
        wizard.api_key_edit.setText("sk-memory-only")
        _goto_provider_page(wizard)
        wizard.next_button.click()
        assert wizard.completed is True
        assert wizard.stack.currentIndex() == 3  # 语音配置页
        wizard.next_button.click()  # 语音默认豆包云（Key 留空）→ 摘要
        assert wizard.stack.currentIndex() == 4
        provider = cfg.chat_settings().active_config
        assert provider.api_key == "sk-memory-only"
        assert "系统钥匙串不可用" in wizard.summary_label.text()
        text = _config_file_text(cfg)
        assert "sk-memory-only" not in text
        assert records == {}
    finally:
        _close_wizard(wizard)


def test_skip_marks_onboarding_version(tmp_path, app):
    cfg = Config(base=tmp_path)
    wizard = _make_wizard(cfg)
    try:
        wizard.skip_button.click()
        assert wizard.skipped is True
        assert wizard.completed is False
        assert cfg.get("onboarding_version") == ONBOARDING_VERSION
        reloaded = Config(base=tmp_path)
        assert reloaded.get("onboarding_version") == ONBOARDING_VERSION
        assert should_show_onboarding(reloaded) is False
    finally:
        _close_wizard(wizard)


# ---------------------------------------------------------------- 测试连接
def test_test_connection_uses_provisional_draft_without_saving(tmp_path, monkeypatch, app):
    captured = []

    def fake_test_connection(provider, timeout=10.0):
        captured.append(provider)
        return True, "连接成功（HTTP 200）"

    monkeypatch.setattr(chat_providers, "test_connection", fake_test_connection)
    cfg = Config(base=tmp_path)
    wizard = _make_wizard(cfg)
    try:
        assert wizard.select_template("openai") is True
        wizard.url_edit.setText("https://example.test/v1")
        wizard.model_edit.setText("demo-model")
        wizard.api_key_edit.setText("sk-draft")
        _goto_provider_page(wizard)
        wizard.test_button.click()
        assert _wait_until(
            lambda: wizard._test_thread is None and "连接成功" in wizard.test_result_label.text()
        )
        assert captured, "应调用测试连接"
        draft = captured[-1]
        assert draft.base_url == "https://example.test/v1"
        assert draft.model == "demo-model"
        assert draft.api_key == "sk-draft"
        # 测试连接不落盘、不改配置
        assert cfg.get("onboarding_version") == 0
        assert cfg.chat_settings().active_config.model == "deepseek-v4-flash"
        assert not (cfg.dir / "config.json").exists()
    finally:
        _close_wizard(wizard)


def test_test_failure_allows_save_with_warning_and_retry_or_later(tmp_path, monkeypatch, app):
    calls = []

    def failing_test_connection(provider, timeout=10.0):
        calls.append(provider)
        return False, "认证失败（HTTP 401）"

    monkeypatch.setattr(chat_providers, "test_connection", failing_test_connection)
    _install_fake_secret_store(monkeypatch)
    cfg = Config(base=tmp_path)
    wizard = _make_wizard(cfg)
    try:
        wizard.api_key_edit.setText("sk-fail")
        _goto_provider_page(wizard)
        wizard.test_button.click()
        assert _wait_until(
            lambda: wizard._test_thread is None and "连接测试失败" in wizard.test_result_label.text()
        )
        assert "认证失败" in wizard.test_result_label.text()
        assert not wizard.warning_box.isHidden()
        assert not wizard.retry_button.isHidden()
        assert not wizard.later_button.isHidden()
        warning_text = wizard.warning_label.text()
        assert "重试" in warning_text and "稍后配置" in warning_text and "仍然保存" in warning_text
        assert wizard.next_button.text() == "仍然保存"
        assert wizard.next_button.isEnabled()

        # 重试按钮再次发起测试
        wizard.retry_button.click()
        assert _wait_until(lambda: len(calls) == 2 and wizard._test_thread is None)
        assert wizard._test_failed is True

        # 失败后仍可保存（Q3 A）
        wizard.next_button.click()
        assert wizard.completed is True
        assert wizard.stack.currentIndex() == 3  # 进入语音配置页
        wizard.next_button.click()  # 语音默认豆包云（Key 留空）→ 摘要
        assert wizard.stack.currentIndex() == 4
        assert "连接测试未通过" in wizard.summary_label.text()
        assert cfg.get("onboarding_version") == ONBOARDING_VERSION
        assert cfg.chat_settings().active_config.api_key == ""
    finally:
        _close_wizard(wizard)


def test_later_config_button_skips_after_failure(tmp_path, monkeypatch, app):
    monkeypatch.setattr(
        chat_providers, "test_connection",
        lambda provider, timeout=10.0: (False, "网络连接失败"),
    )
    cfg = Config(base=tmp_path)
    wizard = _make_wizard(cfg)
    try:
        _goto_provider_page(wizard)
        wizard.test_button.click()
        assert _wait_until(
            lambda: wizard._test_thread is None and "连接测试失败" in wizard.test_result_label.text()
        )
        wizard.later_button.click()
        assert wizard.skipped is True
        assert cfg.get("onboarding_version") == ONBOARDING_VERSION
        assert should_show_onboarding(Config(base=tmp_path)) is False
    finally:
        _close_wizard(wizard)


# ---------------------------------------------------------------- 重开入口 / 降级
def test_reopen_function_opens_wizard_even_after_completion(tmp_path, monkeypatch, app):
    cfg = Config(base=tmp_path)
    cfg.set("onboarding_version", ONBOARDING_VERSION)
    cfg.save()
    opened = []

    def fake_exec(self):
        opened.append(self)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(OnboardingWizard, "exec", fake_exec)
    assert open_onboarding_wizard(cfg) is True
    assert len(opened) == 1
    assert isinstance(opened[0], OnboardingWizard)
    assert should_show_onboarding(cfg) is False


def test_chat_unavailable_graceful_path(tmp_path, monkeypatch, app):
    monkeypatch.setattr(onboarding, "_load_chat_models", lambda: None)
    monkeypatch.setattr(onboarding, "_resolve_test_connection", lambda: None)
    cfg = Config(base=tmp_path)
    wizard = _make_wizard(cfg)
    try:
        assert wizard._models_unavailable is True
        _goto_provider_page(wizard)
        assert not wizard.chat_unavailable_label.isHidden()
        assert wizard.test_button.isEnabled() is False
        assert wizard.next_button.text() == "完成并跳过模型配置"
        wizard.next_button.click()
        assert wizard.completed is True
        assert wizard.stack.currentIndex() == 3  # 进入语音配置页
        wizard.next_button.click()  # 语音配置（可跳过）→ 摘要
        assert wizard.stack.currentIndex() == 4
        assert "未包含 AI 对话模块" in wizard.summary_label.text()
        assert cfg.get("onboarding_version") == ONBOARDING_VERSION
    finally:
        _close_wizard(wizard)


def test_auto_open_notifies_shell_after_dialog(tmp_path, monkeypatch):
    cfg = SimpleNamespace(get=lambda *a, **k: 0, data={})
    calls = []
    shell = SimpleNamespace(
        config=cfg,
        app=object(),
        instance=SimpleNamespace(win=None),
        _apply_external_config_change=lambda: calls.append("apply"),
    )
    monkeypatch.setattr(onboarding, "open_onboarding_wizard", lambda c, parent=None: True)
    onboarding._auto_open_onboarding(shell, cfg)
    assert calls == ["apply"]


def test_startup_schedule_respects_flag_and_enable_chat(tmp_path, monkeypatch, app):
    cfg = Config(base=tmp_path)
    # 防止 0ms 定时器在后续 processEvents 里真的弹模态框
    monkeypatch.setattr(onboarding, "_auto_open_onboarding", lambda shell, config: None)

    class FakeShell:
        def __init__(self, config):
            self.config = config
            self.app = app
            self.instance = None

    assert onboarding.schedule_onboarding_on_startup(
        FakeShell(cfg), enable_chat=False, delay_ms=0) is False
    assert onboarding.schedule_onboarding_on_startup(
        FakeShell(cfg), enable_chat=True, delay_ms=0) is True

    cfg.set("onboarding_version", ONBOARDING_VERSION)
    assert onboarding.schedule_onboarding_on_startup(
        FakeShell(cfg), enable_chat=True, delay_ms=0) is False
