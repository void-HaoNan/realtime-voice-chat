# -*- coding: utf-8 -*-
"""AppShell 插件宿主接线 + 启动更新检查/恢复/自动更新 tick 回归。"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from pet import updater  # noqa: E402
from pet.config import Config  # noqa: E402
from pet.plugin_api import TurnProposal  # noqa: E402
from pet.plugin_host import compute_plugin_sha256  # noqa: E402


@pytest.fixture(autouse=True)
def _allow_unsigned_fake_plugins(monkeypatch):
    from pet import plugin_api
    monkeypatch.setattr(plugin_api, "PLUGIN_TRUSTED_PUBLIC_KEY", None)


def _qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module", autouse=True)
def _ensure_qapp():
    app = _qapp()
    yield app
    app.processEvents()


def _write_plugin(plugins_dir: Path, plugin_id: str, source: str, *,
                  version: str = "1.0.0", capabilities=None) -> Path:
    plugin_dir = plugins_dir / plugin_id / version
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.py").write_text(source, encoding="utf-8")
    sha = compute_plugin_sha256(plugin_dir)
    manifest = {
        "id": plugin_id,
        "name": "测试插件",
        "version": version,
        "api_version": 1,
        "core_requires": ">=0.1.0,<1.0.0",
        "schema_version": 1,
        "kind": "in_process",
        "entrypoint": "plugin.py",
        "capabilities": list(capabilities or [
            "voice.external_input", "settings.domain", "keyring.read",
        ]),
        "integrity": {"sha256": sha},
        "license": {"name": "Test License", "type": "proprietary", "trial_days": 7},
    }
    (plugin_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return plugin_dir


def _write_state(config: Config, plugin_id: str, *, enabled: bool = True) -> Path:
    config.dir.mkdir(parents=True, exist_ok=True)
    path = config.dir / "plugins.json"
    path.write_text(json.dumps({
        "schema": 1,
        "plugins": {
            plugin_id: {
                "enabled": enabled,
                "enabled_features": ["live_danmaku"] if enabled else [],
                "config": {},
            },
        },
    }, ensure_ascii=False), encoding="utf-8")
    return path


def _fake_plugin_source(marker: Path) -> str:
    return f'''
from pathlib import Path
from pet.plugin_api import InputEvent

class Source:
    def __init__(self):
        self.started = False
        self.stopped = False
    def start(self, emit, status=None):
        self.started = True
        if status:
            status("running", {{"detail": "ok"}})
        emit(InputEvent(source="fake", kind="message", text="hello"))
    def stop(self):
        self.stopped = True
    def status(self):
        return "running" if self.started and not self.stopped else "stopped"

class Plugin:
    def __init__(self):
        self.ctx = None
    def start(self, ctx):
        self.ctx = ctx
        ctx.register_feature("live_danmaku", name="直播弹幕")
        ctx.register_source(Source())
        ctx.register_settings_domain({{
            "id": "live", "title": "直播", "order": 5,
            "feature_id": "live_danmaku",
        }})
        Path({str(marker)!r}).write_text("started", encoding="utf-8")
    def stop(self):
        Path({str(marker)!r}).write_text("stopped", encoding="utf-8")

def create_plugin():
    return Plugin()
'''


class _FakeWin:
    def __init__(self):
        self.bubbles = []

    def show_bubble(self, text, **kwargs):
        self.bubbles.append((text, kwargs))
        return True

    def isVisible(self):  # noqa: N802
        return True


def _newer_release() -> dict:
    parts = [int(part) for part in updater.APP_VERSION.split(".")]
    parts[-1] += 1
    return {
        "version": ".".join(str(part) for part in parts),
        "channel": "stable",
        "notes": "test notes",
        "html_url": updater.REPO_URL,
        "assets": {},
        "asset_details": {},
    }


# ---------------------------------------------------------------- 插件宿主接线
def test_app_shell_without_plugin_dir_starts_cleanly(tmp_path, monkeypatch):
    from pet import app as app_mod
    from pet import __version__ as core_version

    monkeypatch.setenv("DSH_PET_PLUGINS_DIR", str(tmp_path / "missing-plugins"))
    config = Config(tmp_path / "cfg")
    shell = app_mod.AppShell(_qapp(), config, enable_chat=False)
    try:
        assert shell._start_plugins() == []
        host = shell.plugin_host
        assert host is not None
        assert Path(host.plugins_dir) == tmp_path / "missing-plugins"
        assert Path(host.state_path) == config.dir / "plugins.json"
        assert host.core_version == core_version
        assert shell.plugin_host_status()["plugins"] == []
        assert shell.plugin_settings_domains() == []
        assert not (config.dir / "plugins.json").exists()
        shell._stop_plugins_for_exit()
    finally:
        app_mod.AppShell._shutdown_live_for_tests()


def test_app_shell_plugin_host_creation_failure_is_isolated(tmp_path, monkeypatch):
    from pet import app as app_mod
    from pet import plugin_host as host_mod

    monkeypatch.setenv("DSH_PET_PLUGINS_DIR", str(tmp_path / "plugins"))

    def boom(*_args, **_kwargs):
        raise RuntimeError("host broken")

    monkeypatch.setattr(host_mod, "PluginHost", boom)
    shell = app_mod.AppShell(_qapp(), Config(tmp_path / "cfg"), enable_chat=False)
    try:
        assert shell._start_plugins() == []
        assert shell.plugin_host is None
        assert shell.plugin_host_status() == {}
        assert shell._plugin_host_failed is True
        shell._stop_plugins_for_exit()  # 无宿主时安全 no-op
    finally:
        app_mod.AppShell._shutdown_live_for_tests()


def test_app_shell_loads_fake_plugin_routes_proposal_and_stops(tmp_path, monkeypatch):
    from pet import app as app_mod

    plugins_dir = tmp_path / "plugins"
    marker = tmp_path / "marker.txt"
    monkeypatch.setenv("DSH_PET_PLUGINS_DIR", str(plugins_dir))
    _write_plugin(plugins_dir, "fake-live", _fake_plugin_source(marker))
    config = Config(tmp_path / "cfg")
    _write_state(config, "fake-live", enabled=True)
    config.set("voice_chat_danmaku_platform", "bilibili")

    shell = app_mod.AppShell(_qapp(), config, enable_chat=False)
    try:
        statuses = shell._start_plugins()
        assert len(statuses) == 1
        assert statuses[0]["id"] == "fake-live"
        host = shell.plugin_host
        assert host is not None
        assert host.is_running("fake-live") is True
        assert marker.read_text(encoding="utf-8") == "started"

        # 设置域/功能启用接口
        domains = shell.plugin_settings_domains()
        assert [domain.id for domain in domains] == ["live"]
        assert shell.is_plugin_feature_enabled("fake-live", "live_danmaku") is True
        assert shell.enable_plugin_feature("fake-live", "live_danmaku", False) is True
        assert shell.is_plugin_feature_enabled("fake-live", "live_danmaku") is False

        # 旧弹幕配置只读入口
        provider = getattr(host, "legacy_config_provider", None)
        assert callable(provider)
        assert provider("voice_chat_danmaku_platform") == "bilibili"
        assert provider("voice_chat_enabled", "fallback") == "fallback"
        assert shell._plugin_legacy_config()["voice_chat_danmaku_platform"] == "bilibili"

        # 服务未启动/无窗口：on_proposal 返回 False 不抛
        shell.voice_chat_service = None
        shell._voice_chat_started = False
        assert shell._on_plugin_proposal("fake-live", TurnProposal(source="fake", prompt="hi")) is False
        assert host.submit_proposal("fake-live", TurnProposal(source="fake", prompt="hi")) is False

        # 服务启动后路由到 submit_external
        class _Service:
            def __init__(self):
                self.proposals = []

            def submit_external(self, proposal):
                self.proposals.append(proposal)
                return True

        service = _Service()
        shell.voice_chat_service = service
        shell._voice_chat_started = True
        proposal = TurnProposal(source="fake", prompt="hello")
        assert host.submit_proposal("fake-live", proposal) is True
        assert service.proposals == [proposal]

        # 停止：aboutToQuit 收口路径
        shell._on_about_to_quit()
        assert marker.read_text(encoding="utf-8") == "stopped"
        assert host.is_running("fake-live") is False
        shell.voice_chat_service = None
        shell._voice_chat_started = False
    finally:
        app_mod.AppShell._shutdown_live_for_tests()


def test_plugin_start_exception_is_isolated(tmp_path, monkeypatch):
    from pet import app as app_mod

    plugins_dir = tmp_path / "plugins"
    monkeypatch.setenv("DSH_PET_PLUGINS_DIR", str(plugins_dir))
    source = '''
class Plugin:
    def start(self, ctx):
        raise RuntimeError("plugin start boom")
    def stop(self):
        pass
def create_plugin():
    return Plugin()
'''
    _write_plugin(plugins_dir, "broken-live", source)
    config = Config(tmp_path / "cfg")
    _write_state(config, "broken-live", enabled=True)

    shell = app_mod.AppShell(_qapp(), config, enable_chat=False)
    try:
        statuses = shell._start_plugins()  # 不抛
        assert len(statuses) == 1
        assert statuses[0]["id"] == "broken-live"
        assert statuses[0]["state"] in ("stopped", "fault")
        assert "plugin start boom" in statuses[0]["error"]
        assert shell.plugin_host.is_running("broken-live") is False
        shell._stop_plugins_for_exit()
    finally:
        app_mod.AppShell._shutdown_live_for_tests()


# ---------------------------------------------------------------- 启动更新钩子
def test_startup_update_check_runs_once_and_prompts(tmp_path):
    from pet import app as app_mod
    from pet import update_settings

    update_settings.reset_startup_check_for_tests()
    shell = app_mod.AppShell(_qapp(), Config(tmp_path), enable_chat=False)
    win = _FakeWin()
    shell.instance.win = win
    calls = []
    release = _newer_release()

    def fetcher(timeout=5.0):
        calls.append(1)
        return release

    try:
        first = shell.run_startup_update_check(fetcher=fetcher)
        assert first["skipped_once"] is False
        assert first["should_prompt"] is True
        assert len(calls) == 1
        assert win.bubbles, "有新版本时应调用气泡提示"
        assert f"发现新版本 v{release['version']}" in win.bubbles[0][0]

        second = shell.run_startup_update_check(fetcher=fetcher)
        assert second["skipped_once"] is True
        assert second["should_prompt"] is False
        assert len(calls) == 1
        assert len(win.bubbles) == 1
    finally:
        update_settings.reset_startup_check_for_tests()
        shell.instance.win = None
        app_mod.AppShell._shutdown_live_for_tests()


def test_startup_update_check_async_delivers_result_to_gui(tmp_path):
    from pet import app as app_mod
    from pet import update_settings

    update_settings.reset_startup_check_for_tests()
    shell = app_mod.AppShell(_qapp(), Config(tmp_path), enable_chat=False)
    win = _FakeWin()
    shell.instance.win = win
    release = _newer_release()
    app = _qapp()
    try:
        shell._startup_update_check_async(fetcher=lambda timeout=5.0: release)
        deadline = time.monotonic() + 5.0
        while shell._last_startup_update is None and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert shell._last_startup_update is not None
        assert shell._last_startup_update["should_prompt"] is True
        deadline = time.monotonic() + 5.0
        while not win.bubbles and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert win.bubbles
        assert f"发现新版本 v{release['version']}" in win.bubbles[0][0]
    finally:
        update_settings.reset_startup_check_for_tests()
        shell.instance.win = None
        app_mod.AppShell._shutdown_live_for_tests()


def test_recover_interrupted_update_keeps_rollback_info(tmp_path):
    from pet import app as app_mod

    cache = tmp_path / "updates"
    installer = tmp_path / "installer-v9.exe"
    installer.write_bytes(b"fake")
    updater.launch_update_install(
        installer, "9.9.9", cache_dir=cache,
        current_version=updater.APP_VERSION, launcher=lambda _path: None)
    shell = app_mod.AppShell(_qapp(), Config(tmp_path / "cfg"), enable_chat=False)
    try:
        result = shell._recover_interrupted_update(cache_dir=cache)
        assert result["recovered"] is True
        assert result["completed"] is False
        assert result["failed_version"] == "9.9.9"
        assert "未完成" in result["message"]
        assert shell._last_update_recovery is result
        state = updater.load_update_state(cache)
        assert state["pending"] is None
        assert state["last_failure"]["version"] == "9.9.9"
    finally:
        app_mod.AppShell._shutdown_live_for_tests()


def test_start_wires_recovery_plugins_and_update_schedules(tmp_path, monkeypatch):
    from pet import app as app_mod

    app = _qapp()
    monkeypatch.setattr(app_mod.QTimer, "singleShot", lambda *args, **kwargs: None)
    shell = app_mod.AppShell(app, Config(tmp_path), enable_chat=False)
    calls = []
    shell.instance._create_ui = lambda cid: None
    shell.instance._apply_spawn_offset = lambda: None
    shell._apply_balance_timer = lambda: None
    shell._recover_interrupted_update = lambda: calls.append("recover") or {}
    shell._start_plugins = lambda: calls.append("plugins") or []
    shell._schedule_startup_update_check = lambda: calls.append("startup_update")
    shell._schedule_auto_update_tick = lambda: calls.append("auto_update")
    try:
        shell.start()
        assert "recover" in calls
        assert "plugins" in calls
        assert "startup_update" in calls
        assert "auto_update" in calls
        assert calls.index("recover") < calls.index("plugins") < calls.index("startup_update")
    finally:
        app_mod.AppShell._shutdown_live_for_tests()


def test_auto_update_tick_default_off_and_requires_idle_without_services(tmp_path):
    from pet import app as app_mod
    from pet.update_settings import AUTO_UPDATE_CONFIG_KEY

    config = Config(tmp_path / "cfg")
    shell = app_mod.AppShell(_qapp(), config, enable_chat=False)
    cache = tmp_path / "updates"

    def forbidden(*_args, **_kwargs):
        raise AssertionError("默认关闭时不得联网")

    try:
        result = shell.auto_update_tick(
            idle=True, service_running=False, fetcher=forbidden, cache_dir=cache)
        assert result["status"] == "skipped"
        assert "默认关闭" in result["message"]

        config.set(AUTO_UPDATE_CONFIG_KEY, True)
        result = shell.auto_update_tick(
            idle=False, service_running=False, fetcher=forbidden, cache_dir=cache)
        assert result["status"] == "skipped"
        result = shell.auto_update_tick(
            idle=True, service_running=True, fetcher=forbidden, cache_dir=cache)
        assert result["status"] == "skipped"
        assert "服务" in result["message"]

        # 空闲且无服务运行：按注入的 fetcher/downloader/launcher 走完自动更新
        release = _newer_release()
        installer = tmp_path / "auto-installer.exe"
        installer.write_bytes(b"fake")
        launched = []
        result = shell.auto_update_tick(
            idle=True,
            service_running=False,
            cache_dir=cache,
            fetcher=lambda timeout=5.0: release,
            downloader=lambda _release, _cache: installer,
            launcher=launched.append,
        )
        assert result["started"] is True
        assert result["status"] == "started"
        assert launched == [str(installer.resolve())]
        assert shell._last_auto_update_result is result

        # 服务运行判定
        shell.voice_chat_service = object()
        shell._voice_chat_started = True
        assert shell._auto_update_service_running() is True
        shell.voice_chat_service = None
        shell._voice_chat_started = False
        assert shell._auto_update_service_running() is False
    finally:
        app_mod.AppShell._shutdown_live_for_tests()
