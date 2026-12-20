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
    wizard.next_button.click()  # welcome -> 服务商与 API Key（合并页）
    assert wizard.stack.currentIndex() == 1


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
        assert wizard.model_edit.text() == "deepseek-flash"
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
        assert wizard.model_edit.text() == "deepseek-flash"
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
        assert wizard.stack.currentIndex() == 1

        wizard.next_button.click()
        assert wizard.completed is True
        assert wizard.stack.currentIndex() == 2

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
        assert wizard.stack.currentIndex() == 2  # 语音输入页
        wizard.next_button.click()  # 语音输入默认豆包云（Key 留空）→ 语音合成
        assert wizard.stack.currentIndex() == 3
        wizard.next_button.click()  # 语音合成默认豆包云（Key 留空）→ 摘要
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
        assert cfg.chat_settings().active_config.model == "deepseek-flash"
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
        assert wizard.stack.currentIndex() == 2  # 进入语音输入页
        wizard.next_button.click()  # 语音输入默认豆包云（Key 留空）→ 语音合成
        assert wizard.stack.currentIndex() == 3
        wizard.next_button.click()  # 语音合成默认豆包云（Key 留空）→ 摘要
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
        assert wizard.stack.currentIndex() == 2  # 进入语音输入页
        wizard.next_button.click()  # 语音输入（可跳过）→ 语音合成
        assert wizard.stack.currentIndex() == 3
        wizard.next_button.click()  # 语音合成（可跳过）→ 摘要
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

# ---------------------------------------------------------------- 获取模型列表
def test_provider_page_fetch_models_uses_draft_and_fills_model_without_saving(
    tmp_path, monkeypatch, app
):
    seen = []

    def fake_fetch(provider, *, capability="chat", timeout=10.0):
        seen.append(
            (
                provider.name,
                provider.base_url,
                provider.api_key,
                provider.model,
                capability,
                timeout,
            )
        )
        return chat_providers.ModelListResult(
            True, ["gpt-4o-mini", "gpt-4o"], "", capability
        )

    monkeypatch.setattr(chat_providers, "fetch_model_list", fake_fetch)
    cfg = Config(base=tmp_path)
    wizard = _make_wizard(cfg)
    try:
        assert wizard.select_template("openai") is True
        wizard.name_edit.setText("我的兼容服务")
        wizard.url_edit.setText("https://relay.example.com/v1")
        wizard.model_edit.setText("old-model")
        wizard.api_key_edit.setText("sk-draft-1234")
        _goto_provider_page(wizard)
        assert wizard.fetch_models_button.isEnabled() is True
        assert wizard.fetch_models_button.text() == "获取模型列表"
        wizard.fetch_models_button.click()
        dialog = wizard._model_dialog
        assert dialog is not None
        assert _wait_until(lambda: dialog.list_widget.count() == 2)
        assert seen == [
            (
                "我的兼容服务",
                "https://relay.example.com/v1",
                "sk-draft-1234",
                "old-model",
                "chat",
                chat_providers.MODELS_TIMEOUT,
            )
        ]
        assert dialog.list_widget.item(0).text() == "gpt-4o-mini"
        assert dialog.apply_button.isEnabled() is True
        dialog.list_widget.setCurrentRow(1)
        dialog.apply_button.click()
        assert wizard.model_edit.text() == "gpt-4o"
        assert "已选择模型：gpt-4o" in wizard.test_result_label.text()
        # 拉取与选择都用草稿，不落盘、不改已保存配置
        assert cfg.get("onboarding_version") == 0
        assert cfg.chat_settings().active_config.model == "deepseek-flash"
        assert not (cfg.dir / "config.json").exists()
    finally:
        _close_wizard(wizard)


def test_fetch_models_failure_keeps_manual_model_and_allows_cancel(
    tmp_path, monkeypatch, app
):
    def failing_fetch(provider, *, capability="chat", timeout=10.0):
        return chat_providers.ModelListResult(
            False,
            [],
            "API Key 无效或无权限（HTTP 401），请检查 API Key 是否正确",
            capability,
        )

    monkeypatch.setattr(chat_providers, "fetch_model_list", failing_fetch)
    cfg = Config(base=tmp_path)
    wizard = _make_wizard(cfg)
    try:
        assert wizard.select_template("openai") is True
        wizard.url_edit.setText("https://relay.example.com/v1")
        wizard.model_edit.setText("manual-model")
        wizard.api_key_edit.setText("sk-bad")
        _goto_provider_page(wizard)
        wizard.fetch_models_button.click()
        dialog = wizard._model_dialog
        assert dialog is not None
        assert _wait_until(lambda: dialog.retry_button.isEnabled())
        assert "API Key 无效或无权限" in dialog.status_label.text()
        assert dialog.apply_button.isEnabled() is False
        dialog.cancel_button.click()
        assert wizard.model_edit.text() == "manual-model"
    finally:
        _close_wizard(wizard)


def test_fetch_models_without_key_reports_missing_key_in_dialog(
    tmp_path, monkeypatch, app
):
    _install_fake_secret_store(monkeypatch)
    cfg = Config(base=tmp_path)
    wizard = _make_wizard(cfg)
    try:
        assert wizard.select_template("openai") is True
        wizard.url_edit.setText("https://relay.example.com/v1")
        wizard.api_key_edit.setText("")
        _goto_provider_page(wizard)
        wizard.fetch_models_button.click()
        dialog = wizard._model_dialog
        assert dialog is not None
        assert _wait_until(lambda: dialog.retry_button.isEnabled())
        assert "未配置 API Key" in dialog.status_label.text()
        assert dialog.apply_button.isEnabled() is False
        assert "向导" in dialog.manual_hint.text()
        dialog.cancel_button.click()
    finally:
        _close_wizard(wizard)


def test_fetch_models_button_disabled_when_chat_module_missing(tmp_path, monkeypatch, app):
    monkeypatch.setattr(onboarding, "_load_chat_models", lambda: None)
    monkeypatch.setattr(onboarding, "_resolve_fetch_model_list", lambda: (None, 10.0))
    monkeypatch.setattr(onboarding, "_resolve_model_list_dialog_cls", lambda: None)
    cfg = Config(base=tmp_path)
    wizard = _make_wizard(cfg)
    try:
        assert wizard.fetch_models_button.isEnabled() is False
        _goto_provider_page(wizard)
        assert wizard._open_model_list_dialog() is None
        assert wizard._model_dialog is None
        assert "无法获取模型列表" in wizard.test_result_label.text()
    finally:
        _close_wizard(wizard)

# ---------------------------------------------------------------- UI 重构（步骤条 / 卡片 / 链接 / 清单）
def test_wizard_stepper_states_follow_pages_and_click_back(tmp_path, app):
    from PySide6.QtCore import Qt as _Qt
    from PySide6.QtTest import QTest

    cfg = Config(base=tmp_path)
    wizard = _make_wizard(cfg)
    try:
        assert len(wizard._step_buttons) == 5
        assert [b.label.text() for b in wizard._step_buttons] == [
            "欢迎", "服务商与 API Key", "语音输入", "语音合成", "完成"]

        def states():
            return [b.property("state") for b in wizard._step_buttons]

        assert states() == ["active", "todo", "todo", "todo", "todo"]
        _goto_provider_page(wizard)
        assert wizard.stack.currentIndex() == 1
        assert states() == ["done", "active", "todo", "todo", "todo"]
        # 还没走到的步骤不能跳过去
        wizard._on_step_clicked(4)
        assert wizard.stack.currentIndex() == 1
        # 已走过的步骤可真实点击返回
        QTest.mouseClick(wizard._step_buttons[0], _Qt.MouseButton.LeftButton)
        app.processEvents()
        assert wizard.stack.currentIndex() == 0
        assert states() == ["active", "todo", "todo", "todo", "todo"]
    finally:
        _close_wizard(wizard)


def test_provider_and_template_share_one_page_with_five_steps(tmp_path, app):
    cfg = Config(base=tmp_path)
    wizard = _make_wizard(cfg)
    try:
        assert wizard.provider_page is wizard.stack.widget(1)
        merged = wizard.provider_page
        # 模板卡片与表单控件在同一页面（沿父链能找到 merged）
        for widget in (wizard._template_cards["deepseek"], wizard.name_edit,
                       wizard.url_edit, wizard.model_edit, wizard.api_key_edit,
                       wizard.fetch_models_button, wizard.test_button):
            parent = widget
            while parent is not None and parent is not merged:
                parent = parent.parentWidget()
            assert parent is merged, f"{widget} 不在合并页内"
        wizard.next_button.click()  # welcome -> 合并页
        assert wizard.stack.currentIndex() == 1
        wizard._template_cards["openai"].click()
        assert wizard.current_template_id() == "openai"
        assert wizard.model_edit.text() == "gpt-4o-mini"
    finally:
        _close_wizard(wizard)


def test_wizard_template_cards_select_provider_and_sync(tmp_path, app):
    cfg = Config(base=tmp_path)
    wizard = _make_wizard(cfg)
    try:
        wizard.next_button.click()  # welcome -> 服务商与 API Key 合并页
        assert wizard.stack.currentIndex() == 1
        assert set(wizard._template_cards) == {"deepseek", "openai", "custom"}
        assert wizard._template_cards["deepseek"].isChecked() is True
        wizard._template_cards["openai"].click()
        assert wizard.current_template_id() == "openai"
        assert wizard.url_edit.text() == "https://api.openai.com"
        assert wizard.model_edit.text() == "gpt-4o-mini"
        assert wizard._template_cards["openai"].isChecked() is True
        assert wizard._template_cards["deepseek"].isChecked() is False
        assert wizard.select_template("custom") is True
        assert wizard._template_cards["custom"].isChecked() is True
        assert wizard.model_edit.text() == ""
    finally:
        _close_wizard(wizard)


def test_wizard_api_key_visibility_toggle(tmp_path, app):
    from PySide6.QtWidgets import QLineEdit

    cfg = Config(base=tmp_path)
    wizard = _make_wizard(cfg)
    try:
        _goto_provider_page(wizard)
        assert wizard.api_key_edit.echoMode() == QLineEdit.EchoMode.Password
        wizard.api_key_visible_button.click()
        assert wizard.api_key_edit.echoMode() == QLineEdit.EchoMode.Normal
        assert wizard.api_key_visible_button.isChecked() is True
        wizard.api_key_visible_button.click()
        assert wizard.api_key_edit.echoMode() == QLineEdit.EchoMode.Password
    finally:
        _close_wizard(wizard)


def test_voice_cards_click_and_official_site_link(tmp_path, app):
    cfg = Config(base=tmp_path)
    wizard = _make_wizard(cfg)
    try:
        _goto_provider_page(wizard)
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 2
        link = wizard.asr_doubao_link
        assert "https://www.volcengine.com/product/voice-tech" in link.text()
        assert link.openExternalLinks() is True
        # 默认豆包卡片选中；改选“稍后配置”隐藏输入区；点豆包卡片可重新选中
        wizard.asr_later_radio.setChecked(True)
        app.processEvents()
        assert wizard.asr_doubao_box.isHidden() is True
        wizard.asr_doubao_card.clicked.emit()
        app.processEvents()
        assert wizard.asr_doubao_radio.isChecked() is True
        assert wizard.asr_doubao_box.isHidden() is False
        # 语音合成页：同样的豆包官网外链与卡片显隐
        wizard.next_button.click()
        assert wizard.stack.currentIndex() == 3
        assert "https://www.volcengine.com/product/voice-tech" in wizard.tts_doubao_link.text()
        assert wizard.tts_doubao_link.openExternalLinks() is True
        wizard.tts_later_radio.setChecked(True)
        app.processEvents()
        assert wizard.tts_doubao_box.isHidden() is True
        wizard.tts_doubao_card.clicked.emit()
        app.processEvents()
        assert wizard.tts_doubao_radio.isChecked() is True
        assert wizard.tts_doubao_box.isHidden() is False
    finally:
        _close_wizard(wizard)


def test_summary_page_renders_checklist_and_summary_label(tmp_path, app):
    from PySide6.QtWidgets import QLabel

    cfg = Config(base=tmp_path)
    wizard = _make_wizard(cfg)
    try:
        wizard._populate_summary(
            name="DeepSeek", base_url="https://api.deepseek.com", model="deepseek-flash")
        wizard._voice_summary_lines = ["语音：豆包云（已保存豆包语音 Key）"]
        wizard._go_to_summary()
        assert wizard.stack.currentIndex() == 4
        assert [b.property("state") for b in wizard._step_buttons] == [
            "done", "done", "done", "done", "active"]
        layout = wizard._summary_checklist_layout
        assert layout.count() == 3  # 模型行 + API 地址行 + 语音行（空行被跳过）
        texts = []
        for i in range(layout.count()):
            row = layout.itemAt(i).widget()
            labels = row.findChildren(QLabel, "onboardingSummaryText")
            assert labels, "每行应有说明文字"
            texts.append(labels[0].text())
        assert any("已完成文字聊天配置：DeepSeek（deepseek-flash）" in t for t in texts)
        assert any("语音：豆包云" in t for t in texts)
        assert "已保存豆包语音 Key" in wizard.summary_label.text()
    finally:
        _close_wizard(wizard)
