# -*- coding: utf-8 -*-
"""Provider「获取模型列表」：/models 拉取、过滤、中文错误与设置页接线。"""
from __future__ import annotations

import json
import os
import ssl
import time
import urllib.error

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pet.chat import providers  # noqa: E402
from pet.chat.models import ProviderConfig  # noqa: E402
from pet.config import Config  # noqa: E402


class _FakeResponse:
    def __init__(self, payload=None, *, status=200, raw=None):
        if raw is None:
            raw = json.dumps(payload).encode("utf-8")
        self._body = raw
        self.status = status
        self.closed = False

    def read(self, size=-1):
        if size is None or size < 0:
            return self._body
        return self._body[:size]

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def _patch_urlopen(monkeypatch, *, response=None, exc=None):
    calls = []

    def fake_urlopen(req, timeout=None, context=None):
        calls.append((req, timeout, context))
        if exc is not None:
            raise exc
        return response

    monkeypatch.setattr(providers, "_urlopen", fake_urlopen)
    return calls


def _cfg(**kwargs):
    defaults = {
        "base_url": "https://api.example.com",
        "api_key": "sk-test-secret-1234",
    }
    defaults.update(kwargs)
    return ProviderConfig("t", **defaults)


def _app():
    return QApplication.instance() or QApplication([])


def _wait(app, predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return predicate()


class _FakeStore:
    def __init__(self, store):
        self._store = store

    def get(self, ref):
        return self._store.get(ref, "")

    def set(self, ref, value):
        self._store[ref] = value
        return True

    def clear(self, ref):
        self._store.pop(ref, None)
        return True


def _patch_store(monkeypatch, store):
    from pet.chat import models as chat_models

    monkeypatch.setattr(
        chat_models, "SecretStore", lambda *a, **k: _FakeStore(store))
    return store


@pytest.mark.parametrize(
    "base,expected",
    [
        ("https://api.deepseek.com", "https://api.deepseek.com/models"),
        ("https://api.deepseek.com/", "https://api.deepseek.com/models"),
        ("https://api.openai.com/v1", "https://api.openai.com/v1/models"),
        (
            "https://api.example.com/v1/chat/completions",
            "https://api.example.com/v1/models",
        ),
        ("https://api.example.com/v1/models", "https://api.example.com/v1/models"),
        ("", ""),
        ("   ", ""),
    ],
)
def test_normalize_models_endpoint(base, expected):
    assert providers.normalize_models_endpoint(base) == expected


def test_fetch_model_list_get_models_with_bearer_and_short_timeout(monkeypatch):
    response = _FakeResponse({
        "data": [
            {"id": "deepseek-chat"},
            {"id": "text-embedding-3-small"},
        ]
    })
    calls = _patch_urlopen(monkeypatch, response=response)
    cfg = _cfg(
        base_url="https://api.example.com/v1/",
        api_key="sk-secret-123456",
        verify_ssl=False,
    )

    result = providers.fetch_model_list(cfg)

    assert result.ok is True
    assert result.models == ["deepseek-chat"]
    assert result.error == ""
    assert result.capability == "chat"
    assert response.closed is True
    assert len(calls) == 1
    req, timeout, context = calls[0]
    assert req.get_method() == "GET"
    assert req.full_url == "https://api.example.com/v1/models"
    assert req.get_header("Authorization") == "Bearer sk-secret-123456"
    assert req.get_header("Accept") == "application/json"
    assert timeout == providers.MODELS_TIMEOUT
    assert timeout <= 10.0
    assert context.verify_mode == ssl.CERT_NONE


def test_fetch_model_list_passes_explicit_timeout_and_verify_ssl(monkeypatch):
    calls = _patch_urlopen(monkeypatch, response=_FakeResponse({"data": []}))
    providers.fetch_model_list(_cfg(verify_ssl=True), timeout=3.5)
    _req, timeout, context = calls[0]
    assert timeout == 3.5
    assert context.verify_mode == ssl.CERT_REQUIRED


def test_parse_models_payload_filters_chat_and_vision():
    payload = {
        "data": [
            {"id": "deepseek-chat"},
            {"id": "deepseek-v4-flash"},
            {"id": "gpt-4o-mini"},
            {"id": "qwen2.5-vl-72b-instruct"},
            {"id": "glm-4.6v-flash"},
            {"id": "claude-3-5-sonnet"},
            {"id": "text-embedding-3-small"},
            {"id": "tts-1"},
            {"id": "gpt-image-1"},
            {"id": "whisper-1"},
            {"id": "omni-moderation-latest"},
            {"id": "deepseek-chat"},
            "string-model",
            {"id": ""},
        ]
    }

    assert providers.parse_models_payload(payload, "chat") == [
        "deepseek-chat",
        "deepseek-v4-flash",
        "gpt-4o-mini",
        "qwen2.5-vl-72b-instruct",
        "glm-4.6v-flash",
        "claude-3-5-sonnet",
        "string-model",
    ]
    assert providers.parse_models_payload(payload, "vision") == [
        "gpt-4o-mini",
        "qwen2.5-vl-72b-instruct",
        "glm-4.6v-flash",
        "claude-3-5-sonnet",
    ]


def test_parse_models_payload_honors_capability_metadata():
    payload = {
        "data": [
            {"id": "custom-a", "capabilities": {"vision": True}},
            {"id": "custom-b", "capabilities": ["vision", "chat"]},
            {"id": "gpt-4o-custom", "capabilities": {"vision": False}},
            {"id": "embed-custom", "type": "embedding"},
            {"id": "custom-c", "architecture": {"modality": "text+image->text"}},
            {"id": "custom-d", "modalities": {"input": ["text"]}},
        ]
    }

    assert providers.parse_models_payload(payload, "vision") == [
        "custom-a",
        "custom-b",
        "custom-c",
    ]
    assert providers.parse_models_payload(payload, "chat") == [
        "custom-a",
        "custom-b",
        "gpt-4o-custom",
        "custom-c",
        "custom-d",
    ]


def test_filter_models_helper():
    assert providers.filter_models(
        ["gpt-4o", "text-embedding-3-large", "qwen2.5-vl-max", "tts-1"], "vision"
    ) == ["gpt-4o", "qwen2.5-vl-max"]
    assert providers.filter_models(["gpt-4o", "deepseek-chat"], "chat") == [
        "gpt-4o",
        "deepseek-chat",
    ]


@pytest.mark.parametrize(
    "code,phrase",
    [
        (401, "API Key 无效或无权限"),
        (403, "API Key 无效或无权限"),
        (404, "不支持模型列表"),
        (429, "请求过于频繁"),
        (500, "服务商暂时不可用"),
        (503, "服务商暂时不可用"),
        (418, "获取模型列表失败"),
    ],
)
def test_fetch_model_list_http_errors_are_chinese_and_do_not_leak_key(
    monkeypatch, code, phrase
):
    key = "sk-very-secret-123456"
    exc = urllib.error.HTTPError(
        "https://api.example.com/models", code, f"bad {key}", {}, None)
    _patch_urlopen(monkeypatch, exc=exc)

    result = providers.fetch_model_list(_cfg(api_key=key))

    assert result.ok is False
    assert result.models == []
    assert phrase in result.error
    assert f"HTTP {code}" in result.error
    assert key not in result.error


@pytest.mark.parametrize(
    "exc",
    [
        TimeoutError("timed out"),
        urllib.error.URLError(TimeoutError("timed out")),
        urllib.error.URLError("timeout"),
    ],
)
def test_fetch_model_list_timeout_reports_chinese_reason(monkeypatch, exc):
    _patch_urlopen(monkeypatch, exc=exc)

    result = providers.fetch_model_list(_cfg(), timeout=7.5)

    assert result.ok is False
    assert "超时" in result.error
    assert "7.5" in result.error


def test_fetch_model_list_network_error_and_cert_hint(monkeypatch):
    _patch_urlopen(monkeypatch, exc=urllib.error.URLError(OSError("connection refused")))
    result = providers.fetch_model_list(_cfg())
    assert result.ok is False
    assert "无法连接 API 地址" in result.error

    _patch_urlopen(
        monkeypatch,
        exc=urllib.error.URLError(ssl.SSLError("certificate verify failed")),
    )
    result = providers.fetch_model_list(_cfg())
    assert result.ok is False
    assert "无法连接 API 地址" in result.error
    assert "跳过 SSL 证书验证" in result.error


def test_fetch_model_list_requires_key_and_valid_url(monkeypatch):
    calls = _patch_urlopen(monkeypatch, response=_FakeResponse({"data": []}))

    no_key = providers.fetch_model_list(_cfg(api_key=""))
    assert no_key.ok is False
    assert "API Key" in no_key.error
    assert calls == []

    for base in ("", "not-a-url"):
        result = providers.fetch_model_list(_cfg(base_url=base))
        assert result.ok is False
        assert "API 地址无效" in result.error
    assert calls == []


def test_fetch_model_list_payload_errors(monkeypatch):
    _patch_urlopen(monkeypatch, response=_FakeResponse(raw=b"not json"))
    result = providers.fetch_model_list(_cfg())
    assert result.ok is False
    assert "不是有效 JSON" in result.error

    _patch_urlopen(monkeypatch, response=_FakeResponse({"foo": 1}))
    result = providers.fetch_model_list(_cfg())
    assert result.ok is False
    assert "缺少 data 数组" in result.error

    _patch_urlopen(
        monkeypatch,
        response=_FakeResponse(raw=b"x" * (providers.MODELS_MAX_BYTES + 1)),
    )
    result = providers.fetch_model_list(_cfg())
    assert result.ok is False
    assert "响应过大" in result.error


def test_fetch_model_list_redacts_key_in_exception_and_error_payload(monkeypatch):
    key = "sk-super-secret-key-999"
    _patch_urlopen(
        monkeypatch,
        response=_FakeResponse({"error": {"message": f"bad key {key}"}}),
    )
    result = providers.fetch_model_list(_cfg(api_key=key))
    assert result.ok is False
    assert "获取模型列表失败" in result.error
    assert key not in result.error

    _patch_urlopen(monkeypatch, exc=RuntimeError(f"boom {key}"))
    result = providers.fetch_model_list(_cfg(api_key=key))
    assert result.ok is False
    assert key not in result.error


def test_fetch_model_list_redirect_refusal_is_readable(monkeypatch):
    key = "sk-secret-redirect-123"
    exc = urllib.error.HTTPError(
        "https://api.example.com/models",
        302,
        "拒绝重定向到非受信或降级地址",
        {},
        None,
    )
    _patch_urlopen(monkeypatch, exc=exc)

    result = providers.fetch_model_list(_cfg(api_key=key))

    assert result.ok is False
    assert "重定向" in result.error
    assert "API Key" in result.error
    assert key not in result.error


def test_ai_page_model_fetch_buttons_follow_draft_url_and_key(tmp_path, monkeypatch):
    from pet.chat.ai_settings_page import _AiSettingsPage

    store = _patch_store(monkeypatch, {})
    app = _app()
    page = _AiSettingsPage(Config(tmp_path))
    try:
        assert page.fetch_models_btn.isEnabled() is False
        assert "API Key" in page.fetch_models_btn.toolTip()

        page.key.setText("sk-draft-1234")
        assert page.fetch_models_btn.isEnabled() is True
        page.url.setText("")
        assert page.fetch_models_btn.isEnabled() is False
        assert "API 地址" in page.fetch_models_btn.toolTip()
        page.url.setText("https://api.example.com/v1")
        assert page.fetch_models_btn.isEnabled() is True

        # 已保存到钥匙串的 Key 也能启用按钮；清除三态时禁用
        provider = page.settings.active_config
        ref = provider.api_key_ref or f"provider/{provider.provider_id}"
        store[ref] = "sk-saved-key"
        page._secret_presence.clear()
        page._on_clear_key()
        assert page.fetch_models_btn.isEnabled() is False
        page.key.setText("")
        page._key_clear_pending = False
        page._refresh_key_clear_ui()
        page._update_model_fetch_buttons()
        assert page.fetch_models_btn.isEnabled() is True

        # 视觉：复用聊天模型时跟随聊天 Key；独立端点只认视觉 Key
        page.vision_same.setChecked(True)
        assert page.vision_fetch_models_btn.isEnabled() is True
        page.vision_same.setChecked(False)
        assert page.vision_fetch_models_btn.isEnabled() is False
        assert "视觉 API Key" in page.vision_fetch_models_btn.toolTip()
        page.vision_key.setText("sk-vision-1234")
        assert page.vision_fetch_models_btn.isEnabled() is True
    finally:
        page.deleteLater()
        app.processEvents()


def test_ai_page_fetch_models_uses_draft_and_updates_model_without_persisting(
    tmp_path, monkeypatch
):
    from pet.chat.ai_settings_page import _AiSettingsPage

    store = _patch_store(monkeypatch, {})
    app = _app()
    cfg = Config(tmp_path)
    assert cfg.save() is True
    before = cfg.path.read_bytes()
    page = _AiSettingsPage(cfg)
    initial_model = page.settings.active_config.model
    seen = []

    def fake_fetch(provider, *, capability="chat", timeout=10.0):
        seen.append(
            (provider.base_url, provider.api_key, provider.model, capability, timeout)
        )
        return providers.ModelListResult(
            True, ["deepseek-chat", "gpt-4o-mini"], "", capability
        )

    page._fetch_model_list = fake_fetch
    try:
        page.url.setText("https://draft.example.com/v1")
        page.key.setText("sk-draft-only-999")
        page.model.setText("old-model")
        page._provider_dirty_fields.clear()
        page._provider_drafts.clear()

        page.fetch_models_btn.click()
        dialog = page._model_dialog
        assert dialog is not None
        assert _wait(app, lambda: dialog.list_widget.count() == 2)
        assert seen == [
            (
                "https://draft.example.com/v1",
                "sk-draft-only-999",
                "old-model",
                "chat",
                providers.MODELS_TIMEOUT,
            )
        ]
        assert dialog.list_widget.item(0).text() == "deepseek-chat"
        assert dialog.apply_button.isEnabled() is True

        dialog.list_widget.setCurrentRow(1)
        dialog.apply_button.click()
        assert page.model.text() == "gpt-4o-mini"
        assert page._provider_drafts[page.settings.active_provider]["model"] == "gpt-4o-mini"
        assert page.settings.active_config.model == initial_model
        assert cfg.path.read_bytes() == before
        assert store == {}
    finally:
        page.deleteLater()
        app.processEvents()


def test_ai_page_model_fetch_failure_shows_reason_and_retry_keeps_manual_input(
    tmp_path, monkeypatch
):
    from pet.chat.ai_settings_page import _AiSettingsPage

    _patch_store(monkeypatch, {})
    app = _app()
    page = _AiSettingsPage(Config(tmp_path))
    calls = []

    def fake_fetch(provider, *, capability="chat", timeout=10.0):
        calls.append(capability)
        if len(calls) == 1:
            return providers.ModelListResult(
                False,
                [],
                "API Key 无效或无权限（HTTP 401），请检查 API Key 是否正确",
                capability,
            )
        return providers.ModelListResult(True, ["deepseek-chat"], "", capability)

    page._fetch_model_list = fake_fetch
    try:
        page.url.setText("https://api.example.com/v1")
        page.key.setText("sk-draft-1234")
        page.model.setText("manual-model")
        page.fetch_models_btn.click()
        dialog = page._model_dialog
        assert dialog is not None
        assert _wait(app, lambda: dialog.retry_button.isEnabled())
        assert "API Key 无效或无权限" in dialog.status_label.text()
        assert dialog.apply_button.isEnabled() is False
        assert page.model.text() == "manual-model"

        dialog.retry_button.click()
        assert _wait(app, lambda: dialog.list_widget.count() == 1)
        assert dialog.list_widget.item(0).text() == "deepseek-chat"
        assert page.model.text() == "manual-model"

        dialog.cancel_button.click()
        assert page.model.text() == "manual-model"
        assert len(calls) == 2
    finally:
        page.deleteLater()
        app.processEvents()


def test_ai_page_vision_fetch_uses_vision_draft_and_updates_vision_model(
    tmp_path, monkeypatch
):
    from pet.chat.ai_settings_page import _AiSettingsPage

    _patch_store(monkeypatch, {})
    app = _app()
    page = _AiSettingsPage(Config(tmp_path))
    seen = []

    def fake_fetch(provider, *, capability="chat", timeout=10.0):
        seen.append((provider.base_url, provider.api_key, provider.model, capability))
        return providers.ModelListResult(
            True, ["gpt-4o", "qwen2.5-vl-72b-instruct"], "", capability
        )

    page._fetch_model_list = fake_fetch
    try:
        page.vision_same.setChecked(False)
        page.url.setText("https://chat.example.com/v1")
        page.key.setText("sk-chat-key-1234")
        page.vision_url.setText("https://vision.example.com/v1")
        page.vision_key.setText("sk-vision-key-5678")
        page.vision_model.setText("manual-vision")
        page.vision_fetch_models_btn.click()
        dialog = page._vision_model_dialog
        assert dialog is not None
        assert _wait(app, lambda: dialog.list_widget.count() == 2)
        assert seen == [
            (
                "https://vision.example.com/v1",
                "sk-vision-key-5678",
                "manual-vision",
                "vision",
            )
        ]

        dialog.list_widget.setCurrentRow(1)
        dialog.apply_button.click()
        assert page.vision_model.text() == "qwen2.5-vl-72b-instruct"
        assert (
            page._provider_drafts[page.settings.active_provider]["vision_model"]
            == "qwen2.5-vl-72b-instruct"
        )
    finally:
        page.deleteLater()
        app.processEvents()


def test_model_fetch_does_not_clear_unsaved_marker_or_write_config(tmp_path, monkeypatch):
    import pet.modern_settings_dialog as settings_mod
    from pet import settings_draft

    _patch_store(monkeypatch, {})
    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)
    app = _app()
    cfg = Config(tmp_path)
    assert cfg.save() is True
    before = cfg.path.read_bytes()
    dlg = settings_mod.ModernSettingsDialog(cfg, include_ai=True)
    try:
        page = dlg.ai_page
        page.name.setText("本地改名")
        assert settings_draft.refresh_save_button(dlg) is True
        assert settings_draft.has_unsaved_changes(dlg) is True

        page._fetch_model_list = lambda provider, *, capability="chat", timeout=10.0: (
            providers.ModelListResult(
                False, [], "请求过于频繁（HTTP 429），请稍后再试", capability
            )
        )
        page.url.setText("https://api.example.com/v1")
        page.key.setText("sk-draft-1234")
        page.fetch_models_btn.click()
        dialog = page._model_dialog
        assert dialog is not None
        assert _wait(app, lambda: dialog.retry_button.isEnabled())
        assert "429" in dialog.status_label.text()
        assert settings_draft.has_unsaved_changes(dlg) is True
        assert dlg.save_exit_button.property("unsavedChanges") is True
        assert cfg.path.read_bytes() == before
    finally:
        dlg.close()
        app.processEvents()
