# -*- coding: utf-8 -*-
"""API/Provider 列表：设置页可添加、切换、删除多套 API 配置。"""
from __future__ import annotations

from PySide6.QtWidgets import QApplication

from pet.config import Config


def _app():
    return QApplication.instance() or QApplication([])


def test_chat_settings_provider_list_add_switch_delete(tmp_path):
    """AI 设置对话框：API 列表添加后能切换并保留编辑，删除后回到默认项。"""
    from pet.chat.settings_dialog import ChatSettingsDialog

    _app()
    cfg = Config(tmp_path)
    dlg = ChatSettingsDialog(cfg)
    try:
        assert dlg.provider_combo.count() == 1
        assert dlg.settings.active_provider == "openai-main"

        dlg._add_provider()
        new_pid = dlg.settings.active_provider
        assert dlg.provider_combo.count() == 2
        assert new_pid != "openai-main"
        assert new_pid in dlg.settings.providers

        # 修改新 API 后切到默认项再切回，草稿应保留
        dlg.name.setText("Second API")
        dlg.provider_combo.setCurrentIndex(dlg.provider_combo.findData("openai-main"))
        assert dlg.settings.active_provider == "openai-main"
        dlg.provider_combo.setCurrentIndex(dlg.provider_combo.findData(new_pid))
        assert dlg.name.text() == "Second API"

        # 删除新 API 后回到唯一默认项
        dlg._delete_provider()
        assert dlg.provider_combo.count() == 1
        assert dlg.settings.active_provider == "openai-main"
        assert dlg.settings.providers.keys() == {"openai-main"}
    finally:
        dlg.close()
        _app().processEvents()


def test_chat_settings_provider_id_not_reused_after_delete(tmp_path):
    """删除后再次添加不能复用已删除 provider_id，避免保存合并误过滤。"""
    from pet.chat.settings_dialog import ChatSettingsDialog

    _app()
    cfg = Config(tmp_path)
    dlg = ChatSettingsDialog(cfg)
    try:
        dlg._add_provider()
        first_pid = dlg.settings.active_provider
        dlg._delete_provider()
        dlg._add_provider()
        second_pid = dlg.settings.active_provider
        assert second_pid != first_pid
        assert first_pid not in dlg.settings.providers
        assert second_pid in dlg.settings.providers
    finally:
        dlg.close()
        _app().processEvents()


def test_chat_settings_provider_switch_keeps_key_draft(tmp_path):
    """切走再切回后，已录入但未保存的 API Key 不应被空输入框覆盖丢失。"""
    from pet.chat.settings_dialog import ChatSettingsDialog

    _app()
    cfg = Config(tmp_path)
    dlg = ChatSettingsDialog(cfg)
    try:
        dlg._add_provider()
        new_pid = dlg.settings.active_provider
        dlg.key.setText("sk-draft")

        # 切到默认项再切回：_load_provider_ui 会清空 Key 输入框
        dlg.provider_combo.setCurrentIndex(dlg.provider_combo.findData("openai-main"))
        assert dlg.settings.active_provider == "openai-main"
        dlg.provider_combo.setCurrentIndex(dlg.provider_combo.findData(new_pid))
        assert dlg.key.text() == ""
        assert dlg._provider_drafts[new_pid]["key"] == "sk-draft"
    finally:
        dlg.close()
        _app().processEvents()


def test_chat_settings_provider_list_save_persists_active_provider(tmp_path):
    """保存后 active_provider 与新增 Provider 应写入配置。"""
    from pet.chat.settings_dialog import ChatSettingsDialog

    _app()
    cfg = Config(tmp_path)
    dlg = ChatSettingsDialog(cfg)
    try:
        dlg._add_provider()
        new_pid = dlg.settings.active_provider
        dlg.name.setText("Second API")
        dlg.save()

        reloaded = cfg.chat_settings()
        assert reloaded.active_provider == new_pid
        assert new_pid in reloaded.providers
        assert reloaded.providers[new_pid].name == "Second API"
    finally:
        dlg.close()
        _app().processEvents()


def test_modern_ai_page_provider_list_add_switch_delete(tmp_path, monkeypatch):
    """现代设置 AI 页：API 列表同样支持添加/切换/删除。"""
    import pet.modern_settings_dialog as settings_mod

    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)
    _app()
    cfg = Config(tmp_path)
    dlg = settings_mod.ModernSettingsDialog(cfg, include_ai=True)
    try:
        page = dlg.ai_page
        assert page.provider_combo.count() == 1
        assert page.settings.active_provider == "openai-main"

        page._add_provider()
        new_pid = page.settings.active_provider
        assert page.provider_combo.count() == 2
        assert new_pid != "openai-main"

        page.name.setText("Second API")
        page.provider_combo.setCurrentData("openai-main")
        assert page.settings.active_provider == "openai-main"
        page.provider_combo.setCurrentData(new_pid)
        assert page.name.text() == "Second API"

        page._delete_provider()
        assert page.provider_combo.count() == 1
        assert page.settings.providers.keys() == {"openai-main"}
    finally:
        dlg.close()
        _app().processEvents()


def test_chat_settings_delete_provider_clears_keyring_credentials(tmp_path, monkeypatch):
    import pet.chat.settings_dialog as sd
    from pet.chat.settings_dialog import ChatSettingsDialog

    app = _app()
    cleared: list[str] = []

    class FakeStore:
        def __init__(self, *args, **kwargs):
            pass

        def get(self, _ref):
            return ""

        def set(self, _ref, _value):
            return True

        def clear(self, ref):
            cleared.append(ref)
            return True

    monkeypatch.setattr(sd, "SecretStore", FakeStore)
    dlg = ChatSettingsDialog(Config(tmp_path))
    try:
        dlg._add_provider()
        pid = dlg.settings.active_provider
        dlg._delete_provider()
        assert f"provider/{pid}" in cleared
        assert f"provider/{pid}/vision" in cleared
    finally:
        dlg.close()
        app.processEvents()


def test_chat_settings_provider_id_not_reused_after_reopen(tmp_path):
    from pet.chat.settings_dialog import ChatSettingsDialog

    app = _app()
    cfg = Config(tmp_path)
    dlg = ChatSettingsDialog(cfg)
    try:
        dlg._add_provider()
        first_pid = dlg.settings.active_provider
        assert dlg.save() is True
    finally:
        dlg.close()
        app.processEvents()

    dlg2 = ChatSettingsDialog(Config(tmp_path))
    try:
        assert first_pid in dlg2.settings.providers
        dlg2._delete_provider()
        assert first_pid not in dlg2.settings.providers
        assert dlg2.save() is True
    finally:
        dlg2.close()
        app.processEvents()

    dlg3 = ChatSettingsDialog(Config(tmp_path))
    try:
        dlg3._add_provider()
        second_pid = dlg3.settings.active_provider
        assert second_pid != first_pid
        assert second_pid in dlg3.settings.providers
    finally:
        dlg3.close()
        app.processEvents()


def test_chat_settings_test_connection_empty_or_invalid_url_does_not_hang(tmp_path):
    import time

    from pet.chat.settings_dialog import ChatSettingsDialog

    app = _app()
    for url in ("", "not-a-url"):
        dlg = ChatSettingsDialog(Config(tmp_path))
        try:
            dlg.url.setText(url)
            dlg._run_test()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                app.processEvents()
                if dlg.test.isEnabled() and dlg.result.text():
                    break
                time.sleep(0.01)
            assert dlg.test.isEnabled() is True
            assert dlg.test.text() == "测试连接"
            assert dlg.result.text()
            assert "API 地址无效" in dlg.result.text() or "失败" in dlg.result.text()
        finally:
            dlg.close()
            app.processEvents()


def test_chat_settings_test_worker_exception_always_reports_done(tmp_path, monkeypatch):
    import time

    import pet.chat.settings_dialog as sd
    from pet.chat.settings_dialog import ChatSettingsDialog

    app = _app()
    monkeypatch.setattr(sd, "test_connection", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    dlg = ChatSettingsDialog(Config(tmp_path))
    try:
        dlg._run_test()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            app.processEvents()
            if dlg.test.isEnabled() and dlg.result.text():
                break
            time.sleep(0.01)
        assert dlg.test.isEnabled() is True
        assert dlg.test.text() == "测试连接"
        assert "boom" in dlg.result.text()
    finally:
        dlg.close()
        app.processEvents()


def test_chat_settings_save_failure_keeps_dialog_open(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog

    import pet.chat.settings_dialog as sd
    from pet.chat.settings_dialog import ChatSettingsDialog

    app = _app()
    cfg = Config(tmp_path)
    warnings: list = []
    monkeypatch.setattr(sd.QMessageBox, "warning", lambda *a, **k: warnings.append(a))
    monkeypatch.setattr(cfg, "save", lambda: False)
    dlg = ChatSettingsDialog(cfg)
    try:
        dlg.prompt.setPlainText("未保存的新人设")
        assert dlg.save() is False
        assert warnings
        assert QDialog.result(dlg) != QDialog.DialogCode.Accepted
        assert dlg.prompt.toPlainText() == "未保存的新人设"
    finally:
        dlg.close()
        app.processEvents()


def test_chat_settings_dirty_fields_preserve_external_edits(tmp_path):
    from pet.chat.settings_dialog import ChatSettingsDialog

    app = _app()
    cfg = Config(tmp_path)
    assert cfg.save() is True
    dlg = ChatSettingsDialog(cfg)
    try:
        external = Config(tmp_path)
        settings = external.chat_settings()
        settings.default_system_prompt = "外部人设"
        settings.active_config.model = "external-model"
        external.set_chat_settings(settings)
        external.set("system_notifications_enabled", False)
        assert external.save() is True

        assert dlg.save() is True
        reloaded = Config(tmp_path).chat_settings()
        assert reloaded.default_system_prompt == "外部人设"
        assert reloaded.active_config.model == "external-model"
        assert Config(tmp_path).get("system_notifications_enabled") is False
    finally:
        dlg.close()
        app.processEvents()


def test_chat_settings_edited_prompt_and_provider_persist(tmp_path):
    from pet.chat.settings_dialog import ChatSettingsDialog

    app = _app()
    cfg = Config(tmp_path)
    dlg = ChatSettingsDialog(cfg)
    try:
        dlg.prompt.setPlainText("本地新人设")
        dlg.model.setText("local-model")
        dlg.system_notify_check.setChecked(False)
        assert dlg.save() is True
        reloaded = Config(tmp_path).chat_settings()
        assert reloaded.default_system_prompt == "本地新人设"
        assert reloaded.active_config.model == "local-model"
        assert Config(tmp_path).get("system_notifications_enabled") is False
    finally:
        dlg.close()
        app.processEvents()


def _modern_ai_page(tmp_path):
    from pet.chat.ai_settings_page import _AiSettingsPage

    app = _app()
    return app, _AiSettingsPage(Config(tmp_path))


def test_modern_ai_page_test_worker_exception_always_reports_done(tmp_path):
    import time

    app, page = _modern_ai_page(tmp_path)
    page._test_connection = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    try:
        page._run_test()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            app.processEvents()
            if page.test_button.isEnabled() and page.test_result.text():
                break
            time.sleep(0.01)
        assert page.test_button.isEnabled() is True
        assert page.test_button.text() == "测试连接"
        assert "boom" in page.test_result.text()
    finally:
        page.deleteLater()
        app.processEvents()


def test_modern_ai_page_ignores_stale_test_result_after_provider_switch(tmp_path):
    import threading
    import time

    app, page = _modern_ai_page(tmp_path)
    started = threading.Event()
    release = threading.Event()

    def fake_test(provider, timeout=10.0):
        started.set()
        release.wait(5.0)
        return True, "旧 Provider 成功"

    page._test_connection = fake_test
    try:
        page._add_provider()
        page._run_test()
        assert started.wait(2.0)
        page.provider_combo.setCurrentData("openai-main")
        assert page.settings.active_provider == "openai-main"
        release.set()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            app.processEvents()
            if page.test_button.isEnabled():
                break
            time.sleep(0.01)
        assert page.test_button.isEnabled() is True
        assert "旧 Provider 成功" not in page.test_result.text()
    finally:
        release.set()
        page.deleteLater()
        app.processEvents()


def test_modern_ai_page_test_uses_draft_key_after_switch(tmp_path):
    import time

    app, page = _modern_ai_page(tmp_path)
    seen: list[str] = []
    page._test_connection = lambda provider, timeout=10.0: (
        seen.append(provider.api_key), (True, "ok")
    )[1]
    try:
        page._add_provider()
        new_pid = page.settings.active_provider
        page.key.setText("sk-draft")
        page.provider_combo.setCurrentData("openai-main")
        page.provider_combo.setCurrentData(new_pid)
        assert page.key.text() == ""
        assert page._provider_drafts[new_pid]["key"] == "sk-draft"
        page._run_test()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            app.processEvents()
            if seen and page.test_button.isEnabled():
                break
            time.sleep(0.01)
        assert seen == ["sk-draft"]
    finally:
        page.deleteLater()
        app.processEvents()


def test_modern_ai_page_save_does_not_revive_externally_deleted_provider(tmp_path):
    from pet.chat.models import ProviderConfig

    cfg = Config(tmp_path)
    settings = cfg.chat_settings()
    settings.providers["second"] = ProviderConfig(
        "second", name="Second", base_url="https://second.example/v1", model="m2"
    )
    cfg.set_chat_settings(settings)
    assert cfg.save() is True

    app = _app()
    page_cfg = Config(tmp_path)
    from pet.chat.ai_settings_page import _AiSettingsPage

    page = _AiSettingsPage(page_cfg)
    try:
        external = Config(tmp_path)
        ext_settings = external.chat_settings()
        ext_settings.providers.pop("second")
        external.set_chat_settings(ext_settings)
        assert external.save() is True
        page_cfg.reload()
        page.save()
        assert page_cfg.save() is True
        reloaded = Config(tmp_path).chat_settings()
        assert "second" not in reloaded.providers
        assert "openai-main" in reloaded.providers
    finally:
        page.deleteLater()
        app.processEvents()


def test_modern_ai_page_save_preserves_external_provider_and_web_edits(tmp_path):
    app, page = _modern_ai_page(tmp_path)
    try:
        external = Config(tmp_path)
        settings = external.chat_settings()
        settings.active_config.model = "external-model"
        settings.active_config.base_url = "https://external.example/v1"
        settings.active_config.timeout = 77
        settings.web_search.max_results = 9
        settings.web_search.engine = "tavily"
        external.set_chat_settings(settings)
        assert external.save() is True

        page.name.setText("本地名称")
        page.config.reload()
        page.save()
        assert page.config.save() is True
        reloaded = Config(tmp_path).chat_settings()
        assert reloaded.active_config.name == "本地名称"
        assert reloaded.active_config.model == "external-model"
        assert reloaded.active_config.base_url == "https://external.example/v1"
        assert reloaded.active_config.timeout == 77
        assert reloaded.web_search.max_results == 9
        assert reloaded.web_search.engine == "tavily"
    finally:
        page.deleteLater()
        app.processEvents()


def test_modern_ai_page_add_provider_copies_shared_api_key(tmp_path, monkeypatch):
    """添加副本沿用当前服务的 API Key（共用一个 API），不会切到空 Key 的副本。"""
    import pet.modern_settings_dialog as settings_mod
    from pet.chat import models as chat_models

    store = {"provider/openai-main": "sk-shared-base"}

    class FakeStore:
        def __init__(self, *args, **kwargs):
            pass

        def get(self, ref):
            return store.get(ref, "")

        def set(self, ref, value):
            store[ref] = value
            return True

        def clear(self, ref):
            store.pop(ref, None)
            return True

    monkeypatch.setattr(chat_models, "SecretStore", FakeStore)
    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)
    _app()
    cfg = Config(tmp_path)
    dlg = settings_mod.ModernSettingsDialog(cfg, include_ai=True)
    try:
        page = dlg.ai_page
        page._add_provider()
        new_pid = page.settings.active_provider
        assert new_pid != "openai-main"
        assert page._provider_drafts[new_pid]["key"] == "sk-shared-base"
        assert page.provisional_config().api_key == "sk-shared-base"
        page.save()
        assert store.get(f"provider/{new_pid}") == "sk-shared-base"
        assert "voice_chat/llm_key" not in store
    finally:
        dlg.close()
        _app().processEvents()


def test_modern_ai_page_model_list_button_uses_draft_without_saving(tmp_path, monkeypatch):
    """「获取模型列表」按钮跟随草稿 Key/地址，拉取后选择只更新草稿不落盘。"""
    import time

    from pet.chat import models as chat_models
    from pet.chat import providers

    store = {}

    class FakeStore:
        def __init__(self, *args, **kwargs):
            pass

        def get(self, ref):
            return store.get(ref, "")

        def set(self, ref, value):
            store[ref] = value
            return True

        def clear(self, ref):
            store.pop(ref, None)
            return True

    monkeypatch.setattr(chat_models, "SecretStore", FakeStore)
    app = _app()
    cfg = Config(tmp_path)
    assert cfg.save() is True
    before = cfg.path.read_bytes()
    from pet.chat.ai_settings_page import _AiSettingsPage

    page = _AiSettingsPage(cfg)
    seen = []

    def fake_fetch(provider, *, capability="chat", timeout=10.0):
        seen.append((provider.base_url, provider.api_key, capability))
        return providers.ModelListResult(True, ["deepseek-chat"], "", capability)

    page._fetch_model_list = fake_fetch
    try:
        assert page.fetch_models_btn.isEnabled() is False
        assert page.vision_fetch_models_btn.isEnabled() is False
        page.url.setText("https://draft.example.com/v1")
        page.key.setText("sk-draft-1234")
        assert page.fetch_models_btn.isEnabled() is True
        page.fetch_models_btn.click()
        dialog = page._model_dialog
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            app.processEvents()
            if dialog is not None and dialog.list_widget.count() == 1:
                break
            time.sleep(0.01)
        assert seen == [("https://draft.example.com/v1", "sk-draft-1234", "chat")]
        dialog.apply_button.click()
        assert page.model.text() == "deepseek-chat"
        assert page._provider_drafts[page.settings.active_provider]["model"] == "deepseek-chat"
        assert cfg.path.read_bytes() == before
    finally:
        page.deleteLater()
        app.processEvents()
