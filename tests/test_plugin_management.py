# -*- coding: utf-8 -*-
"""插件 P0 管理闭环：功能清单预声明、强制签名、首次安装、远程更新与管理页。"""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from pet import plugin_api, plugin_host, updater
from pet.config import Config
from pet.plugin_api import manifest_signing_bytes
from pet.plugin_host import PluginHost, compute_plugin_sha256

TEST_SEED = bytes.fromhex(
    "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"
)
TEST_PUBLIC = (
    "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
)

FEATURE_GATED_SOURCE = '''
class Source:
    def __init__(self):
        self.started = False

    def start(self, emit, status=None):
        self.started = True
        if status:
            status("running", "ok")

    def stop(self):
        self.started = False

    def status(self):
        return "running" if self.started else "stopped"


class Plugin:
    def __init__(self):
        self.started = False
        self.ctx = None

    def start(self, ctx):
        self.ctx = ctx
        if not ctx.is_feature_active("live_danmaku"):
            return
        ctx.register_feature("live_danmaku", name="直播弹幕")
        ctx.register_source(Source())
        ctx.register_settings_domain({
            "id": "live", "title": "直播弹幕", "order": 50,
            "feature_id": "live_danmaku",
        })

    def stop(self):
        self.started = False


def create_plugin():
    return Plugin()
'''


def _qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _ed_expand(seed: bytes) -> tuple[int, bytes]:
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def _ed_encode(point) -> bytes:
    p = plugin_host._ED_P
    x, y, z, _t = point
    zi = pow(z, p - 2, p)
    ax = x * zi % p
    ay = y * zi % p
    raw = bytearray(ay.to_bytes(32, "little"))
    raw[31] |= (ax & 1) << 7
    return bytes(raw)


def _ed_public_key(seed: bytes) -> bytes:
    a, _prefix = _ed_expand(seed)
    return _ed_encode(plugin_host._ed_mul(plugin_host._ED_BASE, a))


def _ed_sign(seed: bytes, message: bytes) -> bytes:
    a, prefix = _ed_expand(seed)
    pk = _ed_public_key(seed)
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % plugin_host._ED_L
    r_bytes = _ed_encode(plugin_host._ed_mul(plugin_host._ED_BASE, r))
    k = int.from_bytes(
        hashlib.sha512(r_bytes + pk + message).digest(), "little"
    ) % plugin_host._ED_L
    s = (r + k * a) % plugin_host._ED_L
    return r_bytes + s.to_bytes(32, "little")


def _base_manifest(version="1.0.0", *, plugin_id="dsh-pet-live", **overrides):
    doc = {
        "id": plugin_id,
        "name": "直播插件",
        "version": version,
        "api_version": 1,
        "core_requires": ">=0.1.0,<1.0.0",
        "schema_version": 1,
        "kind": "in_process",
        "entrypoint": "plugin.py",
        "capabilities": ["voice.external_input", "settings.domain"],
        "features": [
            {"id": "live_danmaku", "name": "直播弹幕", "default_enabled": True}
        ],
        "license": {
            "type": "proprietary",
            "name": "DSH Pet Live License 1.0",
            "trial_days": 7,
            "edition": "buyout",
            "includes_updates": "all",
        },
        "integrity": {"algorithm": "ed25519"},
    }
    doc.update(overrides)
    return doc


def _write_plugin_dir(root: Path, doc: dict, *, source: str = FEATURE_GATED_SOURCE,
                      sign_seed: bytes | None = None, files: dict | None = None) -> Path:
    plugin_dir = root / doc["id"] / doc["version"]
    plugin_dir.mkdir(parents=True, exist_ok=True)
    payload = dict(files or {})
    payload.setdefault("plugin.py", source)
    for rel, content in payload.items():
        target = plugin_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
    manifest = json.loads(json.dumps(doc, ensure_ascii=False))
    manifest.setdefault("integrity", {})["sha256"] = compute_plugin_sha256(plugin_dir)
    if sign_seed is not None:
        manifest["integrity"].pop("signature", None)
        manifest["integrity"]["signature"] = _ed_sign(
            sign_seed, manifest_signing_bytes(manifest)).hex()
    (plugin_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return plugin_dir


def _write_plugin_zip(dest: Path, doc: dict, *, source: str = FEATURE_GATED_SOURCE,
                      sign_seed: bytes | None = None) -> Path:
    staging = dest.parent / (dest.stem + "-src")
    plugin_dir = _write_plugin_dir(staging, doc, source=source, sign_seed=sign_seed)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
        for item in sorted(plugin_dir.rglob("*")):
            if item.is_file():
                zf.write(item, item.relative_to(plugin_dir).as_posix())
    return dest


def _new_host(tmp_path, *, public_key=TEST_PUBLIC, state_path=None):
    return PluginHost(
        plugins_dir=tmp_path / "plugins",
        state_path=state_path or (tmp_path / "plugins.json"),
        data_dir=tmp_path / "plugin-data",
        core_version="0.1.0",
        public_key=public_key,
    )


def test_manifest_features_visible_before_start_and_feature_restart(tmp_path):
    _write_plugin_dir(tmp_path / "plugins", _base_manifest(), sign_seed=TEST_SEED)
    host = _new_host(tmp_path)
    status = host.discover()[0]
    assert status["state"] == "disabled"
    features = {item["id"]: item for item in status["features"]}
    assert "live_danmaku" in features
    assert features["live_danmaku"]["enabled"] is False
    assert features["live_danmaku"]["default_enabled"] is False
    assert host.feature_catalog()[0]["id"] == "live_danmaku"

    assert host.enable("dsh-pet-live", start=True) is True
    assert host.is_running("dsh-pet-live") is True
    assert host.registered_sources("dsh-pet-live") == []
    assert host.settings_domains() == []

    assert host.enable_feature("dsh-pet-live", "live_danmaku", True) is True
    assert host.is_feature_enabled("dsh-pet-live", "live_danmaku") is True
    assert host.restart_plugin("dsh-pet-live") is True
    assert len(host.registered_sources("dsh-pet-live")) == 1
    assert [item.id for item in host.settings_domains()] == ["live"]

    assert host.disable_feature("dsh-pet-live", "live_danmaku") is True
    assert host.restart_plugin("dsh-pet-live") is True
    assert host.registered_sources("dsh-pet-live") == []
    assert host.settings_domains() == []


def test_reload_reads_external_state_change(tmp_path):
    _write_plugin_dir(tmp_path / "plugins", _base_manifest(), sign_seed=TEST_SEED)
    host = _new_host(tmp_path)
    assert host.discover()[0]["state"] == "disabled"
    (tmp_path / "plugins.json").write_text(json.dumps({
        "schema": 1,
        "plugins": {"dsh-pet-live": {"enabled": True, "enabled_features": ["live_danmaku"]}},
    }), encoding="utf-8")
    alive = []
    host._on_event = lambda pid, event: alive.append((pid, event))
    host.reload()
    assert host.is_running("dsh-pet-live") is True
    assert [item.id for item in host.settings_domains()] == ["live"]


def test_signature_contract_matches_host_and_updater(tmp_path):
    signed_dir = _write_plugin_dir(
        tmp_path / "plugins", _base_manifest(version="1.0.0"), sign_seed=TEST_SEED)
    manifest_doc = json.loads((signed_dir / "manifest.json").read_text(encoding="utf-8"))
    parsed = updater.parse_plugin_manifest(
        manifest_doc, public_key=TEST_PUBLIC, require_signature=True)
    assert parsed["signature_verified"] is True
    status = _new_host(tmp_path).discover()[0]
    assert status["state"] == "disabled"
    assert status["signature_verified"] is True

    tampered = json.loads(json.dumps(manifest_doc))
    tampered["license"]["trial_days"] = 99
    with pytest.raises(updater.PluginManifestError, match="签名校验失败"):
        updater.parse_plugin_manifest(
            tampered, public_key=TEST_PUBLIC, require_signature=True)
    (signed_dir / "manifest.json").write_text(
        json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    status = _new_host(tmp_path, state_path=tmp_path / "tampered.json").discover()[0]
    assert status["state"] == "invalid"
    assert "签名校验失败" in status["error"]


def test_legacy_keyring_refs_are_covered_by_the_signature(tmp_path):
    """新增字段进签名载荷：改它而不重签，更新通道与宿主都必须判签名失败。"""
    doc = _base_manifest(version="1.0.0")
    doc["legacy_keyring_refs"] = ["voice_chat/danmaku_cookie"]
    signed_dir = _write_plugin_dir(tmp_path / "plugins", doc, sign_seed=TEST_SEED)
    manifest_doc = json.loads((signed_dir / "manifest.json").read_text(encoding="utf-8"))
    assert updater.parse_plugin_manifest(
        manifest_doc, public_key=TEST_PUBLIC, require_signature=True)["signature_verified"] is True

    tampered = json.loads(json.dumps(manifest_doc))
    tampered["legacy_keyring_refs"] = ["voice_chat/doubao_key"]
    with pytest.raises(updater.PluginManifestError, match="签名校验失败"):
        updater.parse_plugin_manifest(tampered, public_key=TEST_PUBLIC, require_signature=True)
    (signed_dir / "manifest.json").write_text(
        json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    status = _new_host(tmp_path, state_path=tmp_path / "tampered.json").discover()[0]
    assert status["state"] == "invalid"
    assert "签名校验失败" in status["error"]


def test_install_plugin_allows_new_and_enforces_signature_and_integrity(tmp_path):
    good_zip = _write_plugin_zip(
        tmp_path / "pkg" / "dsh-pet-live-1.0.0.zip",
        _base_manifest(version="1.0.0"), sign_seed=TEST_SEED)
    plugins_root = tmp_path / "plugins"
    result = updater.install_plugin_package(
        good_zip, plugins_dir=plugins_root, public_key=TEST_PUBLIC,
        require_signature=True, allow_new=True, require_enabled=False)
    assert result["status"] == "installed"
    assert result["ok"] is True
    assert (plugins_root / "dsh-pet-live" / "1.0.0" / "plugin.py").is_file()
    assert not list(plugins_root.glob("dsh-pet-live/*.backup*"))

    unsigned_zip = _write_plugin_zip(
        tmp_path / "pkg" / "unsigned.zip",
        _base_manifest(version="1.1.0", plugin_id="unsigned-plugin"),
        sign_seed=None)
    with pytest.raises(updater.UpdateChannelError) as excinfo:
        updater.install_plugin_package(
            unsigned_zip, plugins_dir=plugins_root, public_key=TEST_PUBLIC,
            require_signature=True, allow_new=True, require_enabled=False)
    assert excinfo.value.code == "invalid_manifest"
    assert "签名" in str(excinfo.value)

    bad_dir = tmp_path / "bad-src"
    bad_plugin = _write_plugin_dir(bad_dir, _base_manifest(version="1.2.0"))
    manifest = json.loads((bad_plugin / "manifest.json").read_text(encoding="utf-8"))
    manifest["integrity"]["sha256"] = "00" * 32
    signed = _base_manifest(version="1.2.0")
    signed["integrity"] = {"algorithm": "ed25519", "sha256": "00" * 32}
    signed["integrity"]["signature"] = _ed_sign(
        TEST_SEED, manifest_signing_bytes(signed)).hex()
    (bad_plugin / "manifest.json").write_text(
        json.dumps(signed, ensure_ascii=False), encoding="utf-8")
    bad_zip = tmp_path / "bad-src.zip"
    with zipfile.ZipFile(bad_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for item in sorted(bad_plugin.rglob("*")):
            if item.is_file():
                zf.write(item, item.relative_to(bad_plugin).as_posix())
    with pytest.raises(updater.UpdateChannelError) as excinfo:
        updater.install_plugin_package(
            bad_zip, plugins_dir=plugins_root, public_key=TEST_PUBLIC,
            require_signature=True, allow_new=True, require_enabled=False)
    assert excinfo.value.code == "invalid_package"
    assert "SHA256" in str(excinfo.value)


def test_remote_index_relative_package_and_update_manager(tmp_path):
    root = tmp_path / "plugins"
    _write_plugin_dir(root, _base_manifest(version="1.0.0"), sign_seed=TEST_SEED)
    pkg_dir = tmp_path / "index"
    pkg_dir.mkdir()
    candidate_zip = _write_plugin_zip(
        pkg_dir / "dsh-pet-live-2.0.0.zip",
        _base_manifest(version="2.0.0"), sign_seed=TEST_SEED)
    pkg_sha = hashlib.sha256(candidate_zip.read_bytes()).hexdigest()
    with zipfile.ZipFile(candidate_zip) as zf:
        candidate = json.loads(zf.read("manifest.json").decode("utf-8"))
    candidate["package"] = {
        "url": candidate_zip.name, "sha256": pkg_sha, "size": candidate_zip.stat().st_size,
    }
    index = pkg_dir / "plugin-index.json"
    index.write_text(json.dumps({"schema": 1, "plugins": [candidate]}, ensure_ascii=False),
                     encoding="utf-8")
    config = Config(tmp_path / "cfg")
    config.set("plugin_update_index_url", str(index))
    config.save()
    state_path = config.dir / "plugins.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(
        {"schema": 1, "plugins": {"dsh-pet-live": {"enabled": True}}}), encoding="utf-8")

    summary = updater.plugin_updates(
        config=config, plugins_dir=root, public_key=TEST_PUBLIC, require_signature=True,
        state_path=state_path)
    assert summary["state"] == "update_available"
    item = summary["items"][0]
    assert item["package_url"] == str(candidate_zip.resolve())
    assert item["package_sha256"] == pkg_sha
    assert item["latest_version"] == "2.0.0"

    manager = updater.UpdateManager(
        config=config, cache_dir=tmp_path / "cache", plugins_dir=root,
        public_key=TEST_PUBLIC, require_plugin_signature=True,
        clock=lambda: 1000.0, state_path=state_path)
    result = manager.update_plugin_from_item(item)
    assert result["ok"] is True and result["status"] == "updated"
    assert result["version"] == "2.0.0"
    assert (root / "dsh-pet-live" / "2.0.0" / "manifest.json").is_file()
    assert (root / "dsh-pet-live" / "1.0.0" / "manifest.json").is_file()


def test_plugins_domain_install_enable_feature_and_config(tmp_path, monkeypatch):
    app = _qapp()
    from PySide6.QtWidgets import QFrame, QLabel, QPushButton
    from pet import settings_plugins_domain as page_mod
    from pet.settings_widgets import SettingRow

    monkeypatch.setattr(page_mod, "PLUGIN_TRUSTED_PUBLIC_KEY", TEST_PUBLIC)
    root = tmp_path / "plugins"
    config = Config(tmp_path / "cfg")
    host = PluginHost(
        plugins_dir=root, state_path=config.dir / "plugins.json",
        data_dir=config.dir / "plugin-data", core_version="0.1.0",
        public_key=TEST_PUBLIC)
    changes = []
    page = page_mod.PluginsDomain(
        None, config, host, standalone=False, on_changed=lambda: changes.append(1))
    try:
        page.refresh()
        assert page.findChild(QFrame, "pluginEmptyCard") is not None
        assert page.findChild(QLabel, "pluginEmptyTitle").text() == "尚未安装插件"
        assert page.findChild(QPushButton, "pluginEmptyInstallZipButton") is not None
        assert page.findChild(QPushButton, "pluginEmptyInstallDirButton") is not None
        assert page.install_zip_button.objectName() == "pluginInstallZipButton"
        assert page.install_dir_button.objectName() == "pluginInstallDirButton"
        assert page.refresh_button.objectName() == "pluginRefreshButton"
        assert page.update_source_button.objectName() == "pluginUpdateSourceButton"
        assert page.action_status_label.isHidden() is True
        assert page.findChild(QLabel, "pluginPageHint") is not None
        assert not hasattr(page, "write_to_config")
        assert not hasattr(page, "update_section")
        assert not hasattr(page, "index_edit")
        assert not hasattr(page, "manage_section")

        unsigned = _write_plugin_zip(
            tmp_path / "pkg" / "unsigned.zip",
            _base_manifest(version="1.0.0", plugin_id="unsigned-plugin"))
        assert page.install_package(str(unsigned)) is False
        assert "签名" in page.action_status_label.text()
        assert page.action_status_label.isHidden() is False

        signed = _write_plugin_zip(
            tmp_path / "pkg" / "dsh-pet-live-1.0.0.zip",
            _base_manifest(version="1.0.0", description="直播弹幕插件",
                           icon="assets/icon.png"),
            sign_seed=TEST_SEED)
        assert page.install_package(str(signed)) is True
        assert "已安装" in page.action_status_label.text()
        assert "dsh-pet-live" in page.plugin_cards
        assert page.empty_card is None
        card = page.plugin_cards["dsh-pet-live"]
        card_widget = card["card"]
        assert card_widget.objectName() == "pluginCard"
        assert card["enabled"].isChecked() is False
        assert card["enabled"].objectName() == "pluginEnabled_dsh-pet-live"
        assert "live_danmaku" in card["features"]
        assert card["features"]["live_danmaku"].isChecked() is False
        assert card_widget.findChild(QLabel, "pluginName").text() == "直播插件"
        assert card_widget.findChild(
            QLabel, "pluginDescription_dsh-pet-live").text() == "直播弹幕插件"
        assert card_widget.findChild(
            QLabel, "pluginStateBadge_dsh-pet-live").text() == "未启用"
        assert card_widget.findChild(
            QLabel, "pluginSignatureBadge_dsh-pet-live").text() == "已验签"
        assert card_widget.findChild(QLabel, "pluginDiagnostics_dsh-pet-live") is None
        assert not card_widget.findChildren(SettingRow)
        assert card_widget.settings_button.objectName() == "pluginSettingsButton_dsh-pet-live"
        assert card_widget.settings_button.text() == "设置"
        assert hasattr(page, "_timer")

        card["enabled"].setChecked(True)
        app.processEvents()
        assert host.is_enabled("dsh-pet-live") is True
        assert host.is_running("dsh-pet-live") is True
        assert host.settings_domains() == []
        card = page.plugin_cards["dsh-pet-live"]
        assert card["card"].findChild(
            QLabel, "pluginStateBadge_dsh-pet-live").text() == "运行中"
        card["features"]["live_danmaku"].setChecked(True)
        app.processEvents()
        assert host.is_feature_enabled("dsh-pet-live", "live_danmaku") is True
        assert [item.id for item in host.settings_domains()] == ["live"]
        assert changes

        page.plugin_cards["dsh-pet-live"]["enabled"].setChecked(False)
        app.processEvents()
        assert host.is_enabled("dsh-pet-live") is False
    finally:
        page.shutdown()
        page.deleteLater()
        app.processEvents()


def test_modern_settings_dialog_plugin_domain_and_save(tmp_path, monkeypatch):
    app = _qapp()
    from PySide6.QtWidgets import QLabel, QLineEdit, QPushButton
    import pet.modern_settings_dialog as settings_mod

    monkeypatch.setattr(settings_mod.autostart_mod, "is_enabled", lambda: False)
    monkeypatch.setenv("DSH_PET_PLUGINS_DIR", str(tmp_path / "no-plugins"))
    config = Config(tmp_path / "cfg")
    dialog = settings_mod.ModernSettingsDialog(config, include_ai=False)
    try:
        labels = [dialog.sidebar.item(i).text() for i in range(dialog.sidebar.count())]
        assert "插件" in labels
        index = labels.index("插件")
        page = dialog.pages.widget(index)
        assert page.findChild(QLabel, "pluginPageHint") is not None
        assert page.findChild(QPushButton, "pluginUpdateSourceButton") is not None
        assert page.findChild(QLineEdit, "pluginUpdateIndexEdit") is None
        assert page.findChild(
            settings_mod.SettingRow, "settingRow_plugin_update_index_url") is None
        assert dialog._write_config() is True
        assert not Config(tmp_path / "cfg").get("plugin_update_index_url")
    finally:
        dialog.close()
        app.processEvents()


def test_build_update_manager_enforces_plugin_signature_by_default(tmp_path):
    from pet import update_settings

    manager = update_settings.build_update_manager(Config(tmp_path / "cfg"))
    assert manager.require_plugin_signature is True
    assert manager.public_key == plugin_api.PLUGIN_TRUSTED_PUBLIC_KEY


def test_plugins_domain_update_badge_and_update_source_dialog(tmp_path, monkeypatch):
    app = _qapp()
    from PySide6.QtWidgets import QLabel
    from pet import settings_plugins_domain as page_mod

    manager = _FakeUpdateManager(cached=_update_status())
    host = _FakeLicenseHost()
    page = page_mod.PluginsDomain(
        None, Config(tmp_path / "cfg"), host, update_manager=manager)
    opened = []

    class _FakeUpdatesDialog:
        def __init__(self, dialog, config, plugin_host, *, manager=None,
                     plugin_fetcher=None, auto_update_item=None, parent=None):
            opened.append(dict(auto_update_item) if auto_update_item else None)
            self.changed = _Signal()

        def exec(self):
            return 0

        def deleteLater(self):
            pass

    monkeypatch.setattr(page_mod, "PluginUpdatesDialog", _FakeUpdatesDialog)
    try:
        page.refresh()
        assert "plugin" in manager.cached_channels
        assert all(channel == "plugin" for channel in manager.cached_channels)
        card = page.plugin_cards["dsh-pet-live"]["card"]
        assert card.update_button is not None and card.update_button.text() == "更新"
        assert card.findChild(
            QLabel, "pluginUpdateBadge_dsh-pet-live").text() == "有新版本 v2.0.0"
        assert page.update_source_button.text() == "更新源设置…（1）"

        card.update_button.click()
        app.processEvents()
        assert opened and opened[-1] is not None
        assert opened[-1]["plugin_id"] == "dsh-pet-live"
        assert opened[-1]["package_url"].endswith("dsh-pet-live-2.0.0.zip")

        page.update_source_button.click()
        app.processEvents()
        assert opened[-1] is None
    finally:
        page.shutdown()
        page.deleteLater()
        app.processEvents()


def test_plugins_domain_standalone_enable_persists_without_starting(tmp_path, monkeypatch):
    app = _qapp()
    from pet import settings_plugins_domain as page_mod

    root = tmp_path / "plugins"
    _write_plugin_dir(root, _base_manifest(), sign_seed=TEST_SEED)
    config = Config(tmp_path / "cfg")
    host = PluginHost(
        plugins_dir=root, state_path=config.dir / "plugins.json",
        data_dir=config.dir / "plugin-data", core_version="0.1.0",
        public_key=TEST_PUBLIC)
    page = page_mod.PluginsDomain(None, config, host, standalone=True)
    try:
        card = page.plugin_cards["dsh-pet-live"]
        card["enabled"].setChecked(True)
        app.processEvents()
        assert host.is_enabled("dsh-pet-live") is True
        assert host.is_running("dsh-pet-live") is False
        state = json.loads((config.dir / "plugins.json").read_text(encoding="utf-8"))
        assert state["plugins"]["dsh-pet-live"]["enabled"] is True
    finally:
        page.shutdown()
        page.deleteLater()
        app.processEvents()


def test_app_shell_reloads_plugin_host_after_standalone_settings_change(tmp_path):
    from pet import app as app_mod

    reloaded = []

    class _FakeHost:
        def reload(self):
            reloaded.append(1)
            return [{"id": "dsh-pet-live"}]

    shell = app_mod.AppShell.__new__(app_mod.AppShell)
    shell.config = Config(tmp_path / "cfg")
    shell.plugin_host = _FakeHost()
    shell._settings_child_active = False
    shell._instances = []
    shell._settings_watch_timer = None
    shell._mark_settings_child(True)
    shell.config.dir.mkdir(parents=True, exist_ok=True)
    (shell.config.dir / "plugins.json").write_text(
        json.dumps({"schema": 1, "plugins": {}}), encoding="utf-8")
    shell._mark_settings_child(False)
    assert reloaded == [1]


def test_get_feature_default_off_even_if_manifest_claims_default_enabled(tmp_path):
    doc = _base_manifest(features=[{"id": "live_danmaku", "name": "直播弹幕",
                                    "default_enabled": True}])
    _write_plugin_dir(tmp_path / "plugins", doc, sign_seed=TEST_SEED)
    host = _new_host(tmp_path)
    status = host.discover()[0]
    feature = status["features"][0]
    assert feature["default_enabled"] is False
    assert feature["enabled"] is False


def test_remote_plugin_index_https_and_fetcher(monkeypatch):
    from pet import http_util

    class _Resp:
        def __init__(self, body):
            self.body = body
        def read(self, limit=-1):
            return self.body if limit < 0 else self.body[:limit]
        def geturl(self):
            return "https://example.test/plugin-index.json"
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    seen = []
    payload = json.dumps({"plugins": [_base_manifest()]}, ensure_ascii=False).encode("utf-8")

    def fake_urlopen(req, *, timeout, context=None, **kwargs):
        seen.append((req.full_url, timeout))
        return _Resp(payload)

    monkeypatch.setattr(http_util, "urlopen", fake_urlopen)
    docs = updater.load_plugin_index("https://example.test/plugin-index.json")
    assert docs[0]["id"] == "dsh-pet-live"
    assert seen and seen[0][0].startswith("https://")
    with pytest.raises(ValueError, match="https"):
        updater.load_plugin_index("http://example.test/plugin-index.json")


def test_download_plugin_update_rejects_plain_http(tmp_path):
    with pytest.raises(updater.UpdateChannelError) as excinfo:
        updater.download_plugin_update("http://example.invalid/pkg.zip", tmp_path)
    assert excinfo.value.code == "invalid_url"


def test_update_manager_uses_plugin_fetcher(tmp_path):
    root = tmp_path / "plugins"
    _write_plugin_dir(root, _base_manifest(version="1.0.0"), sign_seed=TEST_SEED)
    candidate = _base_manifest(version="2.0.0")
    candidate["integrity"] = {"algorithm": "ed25519"}
    candidate["integrity"]["signature"] = _ed_sign(
        TEST_SEED, manifest_signing_bytes(candidate)).hex()
    candidate["package"] = {"url": "https://example.invalid/dsh-pet-live-2.0.0.zip"}
    calls = []

    def fetcher(url):
        calls.append(url)
        return {"plugins": [candidate]}

    state_path = tmp_path / "plugins.json"
    state_path.write_text(json.dumps(
        {"schema": 1, "plugins": {"dsh-pet-live": {"enabled": True}}}), encoding="utf-8")
    manager = updater.UpdateManager(
        config={"plugin_update_index_url": "https://example.invalid/plugin-index.json"},
        cache_dir=tmp_path / "cache", plugins_dir=root,
        public_key=TEST_PUBLIC, require_plugin_signature=True,
        plugin_fetcher=fetcher, clock=lambda: 1000.0, state_path=state_path)
    status = manager.check("plugin", force=True)
    assert status.state == "update_available"
    assert status.details["items"][0]["package_url"] == candidate["package"]["url"]
    assert calls == ["https://example.invalid/plugin-index.json"]

SCHEMA_PLUGIN_SOURCE = '''
class Domain:
    id = "live"
    title = "直播弹幕"
    order = 50
    feature_id = "live_danmaku"
    keywords = ("弹幕",)

    def __init__(self):
        self.data = {"enabled": True, "mode": "a", "room": "100",
                     "delay": 2000, "actions": 0}
        self.applied = []
        self.fail_apply = None
        self.fail_action = None

    def field_groups(self):
        return ({"id": "main", "title": "基本", "fields": (
            {"key": "enabled", "label": "启用直播弹幕", "type": "bool",
             "default": True, "hint": "总开关"},
            {"key": "mode", "label": "平台", "type": "choice",
             "choices": (("a", "B站"), ("b", "抖音")), "default": "a"},
            {"key": "room", "label": "直播间号", "type": "text",
             "default": "", "hint": "房间号"},
            {"key": "delay", "label": "延迟", "type": "int",
             "min": 0, "max": 5000, "default": 2000},
            {"key": "probe", "label": "扫码登录", "type": "action",
             "button_text": "扫码", "hint": "测试动作"},
        )},)

    def values(self):
        return {key: self.data[key] for key in ("enabled", "mode", "room", "delay")}

    def apply(self, values):
        if self.fail_apply:
            raise RuntimeError(self.fail_apply)
        self.applied.append(dict(values))
        self.data.update(values)
        return dict(self.data)

    def run_action(self, key, *, parent=None):
        if self.fail_action:
            raise RuntimeError(self.fail_action)
        self.data["actions"] += 1
        return {"ok": True, "message": f"已执行 {key}"}

    def action_status(self):
        return {"probe": "未登录"}


class Plugin:
    def __init__(self):
        self.domain = Domain()

    def start(self, ctx):
        if not ctx.is_feature_active("live_danmaku"):
            return
        ctx.register_feature("live_danmaku", name="直播弹幕")
        ctx.register_settings_domain(self.domain)

    def stop(self):
        pass


def create_plugin():
    return Plugin()
'''


class _Signal:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, *args):
        for slot in list(self.slots):
            slot(*args)


class _FakeUpdateManager:
    def __init__(self, cached=None):
        self.cached = cached
        self.cached_channels = []

    def cached_status(self, channel):
        self.cached_channels.append(channel)
        return self.cached


def _update_status(item=None):
    return updater.UpdateChannelStatus(
        channel="plugin", state="update_available",
        message="发现插件新版本", update_available=True, can_update=True,
        details={"items": [item or {
            "plugin_id": "dsh-pet-live", "state": "update_available",
            "enabled": True, "installed": True, "installed_version": "1.0.0",
            "latest_version": "2.0.0",
            "package_url": "https://example.invalid/dsh-pet-live-2.0.0.zip",
            "package_sha256": "00" * 32,
        }]},
    )


class _FakeLicenseHost:
    plugins_dir = ""
    state_path = ""

    def __init__(self, *, runtime=None, domains=None, status_doc=None):
        self.status_doc = dict(status_doc or {
            "id": "dsh-pet-live", "name": "直播插件", "version": "1.0.0",
            "enabled": True, "state": "running", "signature_verified": True,
            "features": [{"id": "live_danmaku", "name": "直播弹幕",
                          "desc": "直播弹幕功能", "enabled": True}],
            "license": {"trial_days": 7, "trial_seconds": 30,
                        "edition": "buyout", "includes_updates": "all"},
            "diagnostics": [],
        })
        self.runtime = runtime
        self.domains = list(domains or [])
        self.reloads = 0
        self.enabled_calls = []
        self.feature_calls = []

    def discover(self):
        return [dict(self.status_doc)]

    def status(self):
        return {"plugins": [dict(self.status_doc)]}

    def plugin_status(self, plugin_id):
        if plugin_id == self.status_doc.get("id"):
            return dict(self.status_doc)
        return None

    def settings_domains(self):
        return list(self.domains)

    def plugin_runtime_status(self, plugin_id):
        return dict(self.runtime) if isinstance(self.runtime, dict) else self.runtime

    def enable(self, plugin_id, *, start=None):
        self.enabled_calls.append((plugin_id, bool(start)))
        self.status_doc["enabled"] = True
        self.status_doc["state"] = "running"
        return True

    def disable(self, plugin_id):
        self.status_doc["enabled"] = False
        self.status_doc["state"] = "disabled"
        return True

    def set_feature_enabled(self, plugin_id, feature_id, enabled):
        self.feature_calls.append((plugin_id, feature_id, bool(enabled)))
        return True

    def restart_plugin(self, plugin_id):
        return True

    def reload(self):
        self.reloads += 1
        return []


class _LicenseDomain:
    id = "live_danmaku"
    title = "直播弹幕"
    order = 55
    feature_id = "live_danmaku"
    plugin_id = "dsh-pet-live"
    keywords = ("直播",)

    def __init__(self, host, *, activated_code="DSHL1.good"):
        self.host = host
        self.activated_code = activated_code
        self.actions = []

    def field_groups(self):
        return ({"id": "platform", "title": "直播平台", "fields": (
            {"key": "enabled", "label": "启用直播弹幕", "type": "bool"},)},)

    def values(self):
        return {"enabled": True}

    def apply(self, values):
        return dict(values)

    def run_action(self, key, *, parent=None, value=None):
        self.actions.append((key, value))
        if key == "start_trial":
            self.host.runtime = {"license": {
                "state": "trial", "allowed": True, "trial_seconds": 30,
                "remaining_seconds": 25.0, "message": "试用中",
                "purchase_prompt": "请购买", "contact": "联系作者"}}
            return {"ok": True, "message": "已开始试用"}
        if key == "activate_license":
            if value == self.activated_code:
                self.host.runtime = {"license": {
                    "state": "licensed", "allowed": True, "trial_seconds": 30,
                    "remaining_seconds": 0.0, "edition": "buyout",
                    "includes_updates": "all", "license_id": "TEST-001",
                    "message": "已激活"}}
                return {"ok": True, "message": "已激活 · 买断授权"}
            return {"ok": False, "message": "激活码格式不正确"}
        return {"ok": False, "message": f"未知操作：{key}"}


def _schema_page(tmp_path, monkeypatch):
    from pet import settings_plugins_domain as page_mod

    monkeypatch.setattr(page_mod, "PLUGIN_TRUSTED_PUBLIC_KEY", TEST_PUBLIC)
    root = tmp_path / "plugins"
    _write_plugin_dir(root, _base_manifest(), source=SCHEMA_PLUGIN_SOURCE,
                      sign_seed=TEST_SEED)
    config = Config(tmp_path / "cfg")
    host = PluginHost(
        plugins_dir=root, state_path=config.dir / "plugins.json",
        data_dir=config.dir / "plugin-data", core_version="0.1.0",
        public_key=TEST_PUBLIC)
    changes = []
    page = page_mod.PluginsDomain(
        None, config, host, on_changed=lambda: changes.append(1))
    page.show()
    return page, host, changes


def test_plugin_settings_dialog_with_real_host_domain_writes_and_actions(tmp_path, monkeypatch):
    app = _qapp()
    from PySide6.QtWidgets import QLabel, QPushButton
    from pet.plugin_settings_dialog import PluginSettingsDialog

    page, host, _changes = _schema_page(tmp_path, monkeypatch)
    try:
        page.plugin_cards["dsh-pet-live"]["enabled"].setChecked(True)
        app.processEvents()
        page.plugin_cards["dsh-pet-live"]["features"]["live_danmaku"].setChecked(True)
        app.processEvents()
        assert [d.id for d in host.settings_domains()] == ["live"]
        domain = host.get_record("dsh-pet-live").runtime.plugin.domain
        dlg = PluginSettingsDialog(None, page.config, host, "dsh-pet-live")
        try:
            assert set(dlg.rows) == {
                "plugin/dsh-pet-live/0/enabled",
                "plugin/dsh-pet-live/0/mode",
                "plugin/dsh-pet-live/0/room",
                "plugin/dsh-pet-live/0/delay",
                "plugin/dsh-pet-live/0/probe",
            }
            enabled_row = dlg.rows["plugin/dsh-pet-live/0/enabled"]
            assert enabled_row.control.isChecked() is True
            enabled_row.control.setChecked(False)
            assert domain.applied[-1] == {"enabled": False}
            mode_row = dlg.rows["plugin/dsh-pet-live/0/mode"]
            mode_row.control.setCurrentData("b")
            assert domain.applied[-1] == {"mode": "b"}
            room = dlg.rows["plugin/dsh-pet-live/0/room"].control
            room.setText("200")
            room.editingFinished.emit()
            assert domain.applied[-1] == {"room": "200"}
            dlg.rows["plugin/dsh-pet-live/0/delay"].control.setValue(1500)
            assert domain.applied[-1] == {"delay": 1500}
            assert domain.data["room"] == "200"
            assert domain.data["delay"] == 1500

            probe_row = dlg.rows["plugin/dsh-pet-live/0/probe"]
            button = probe_row.findChild(
                QPushButton, "pluginActionButton_dsh-pet-live_probe")
            assert button is not None
            button.click()
            app.processEvents()
            assert domain.data["actions"] == 1
            assert dlg.findChild(
                QLabel, "pluginActionStatus_dsh-pet-live_probe").text() == "未登录"
            assert dlg.message_label.text() == "已执行 probe"

            domain.fail_action = "no bit"
            button.click()
            app.processEvents()
            assert "操作失败" in dlg.message_label.text()
            assert "no bit" in dlg.message_label.text()

            domain.fail_apply = "disk full"
            toggle = dlg.rows["plugin/dsh-pet-live/0/enabled"].control
            toggle.setChecked(True)
            assert toggle.isChecked() is False
            assert "保存失败" in dlg.message_label.text()
            assert "disk full" in dlg.message_label.text()
        finally:
            dlg.close()
            dlg.deleteLater()
            app.processEvents()
    finally:
        page.shutdown()
        page.deleteLater()
        app.processEvents()


def test_plugins_domain_license_quick_actions_and_activation(tmp_path, monkeypatch):
    app = _qapp()
    from PySide6.QtWidgets import QDialog
    from pet import settings_plugins_domain as page_mod

    host = _FakeLicenseHost(runtime={"license": {
        "state": "not_started", "allowed": False, "trial_seconds": 30,
        "remaining_seconds": 0.0, "message": "未开始",
        "purchase_prompt": "请购买", "contact": "联系作者"}})
    domain = _LicenseDomain(host)
    host.domains = [domain]
    page = page_mod.PluginsDomain(None, Config(tmp_path / "cfg"), host)
    try:
        card = page.plugin_cards["dsh-pet-live"]["card"]
        assert card.license_badge.text() == "未开始试用"
        assert card.trial_button is not None
        assert card.trial_button.text() == "开始 30 秒试用"
        assert card.activate_button is None

        card.trial_button.click()
        app.processEvents()
        assert domain.actions == [("start_trial", None)]
        card = page.plugin_cards["dsh-pet-live"]["card"]
        assert card.license_badge.text() == "试用中 · 00:25"
        assert card.trial_button is None and card.activate_button is None

        host.runtime = {"license": {
            "state": "expired", "allowed": False, "trial_seconds": 30,
            "remaining_seconds": 0.0, "purchase_prompt": "试用已到期，请购买",
            "contact": "联系作者"}}
        page.refresh()
        card = page.plugin_cards["dsh-pet-live"]["card"]
        assert card.license_badge.text() == "试用已到期"
        assert card.activate_button is not None
        assert card.activate_button.text() == "激活…"

        calls = []

        class _FakeActivationDialog:
            def __init__(self, parent, plugin_name, license_doc, submit):
                self.submit = submit
                self.plugin_name = plugin_name
                calls.append(("init", plugin_name))

            def exec(self):
                result = self.submit("DSHL1.good")
                calls.append(("submit", result))
                return (QDialog.DialogCode.Accepted if result.get("ok")
                        else QDialog.DialogCode.Rejected)

            def deleteLater(self):
                pass

        monkeypatch.setattr(page_mod, "PluginActivationDialog", _FakeActivationDialog)
        card.activate_button.click()
        app.processEvents()
        assert calls and calls[0] == ("init", "直播插件")
        assert domain.actions[-1] == ("activate_license", "DSHL1.good")
        card = page.plugin_cards["dsh-pet-live"]["card"]
        assert card.license_badge.text() == "已激活 · 买断版"
        assert card.activate_button is None
        assert "已激活" in page.action_status_label.text()
    finally:
        page.shutdown()
        page.deleteLater()
        app.processEvents()


def test_plugins_domain_license_buttons_require_run_action(tmp_path):
    app = _qapp()
    from PySide6.QtWidgets import QLabel

    from pet import settings_plugins_domain as page_mod

    host = _FakeLicenseHost(runtime={"license": {
        "state": "not_started", "allowed": False, "trial_seconds": 30,
        "remaining_seconds": 0.0}})
    page = page_mod.PluginsDomain(None, Config(tmp_path / "cfg"), host)
    try:
        card = page.plugin_cards["dsh-pet-live"]["card"]
        assert card.trial_button is None
        assert card.activate_button is None
        assert card.license_badge.text() == "未开始试用"
        assert card.findChild(QLabel, "pluginLicenseHint_dsh-pet-live") is not None
    finally:
        page.shutdown()
        page.deleteLater()
        app.processEvents()


def test_plugins_domain_settings_dialog_open_and_close_refreshes(tmp_path, monkeypatch):
    app = _qapp()
    from pet import settings_plugins_domain as page_mod

    host = _FakeLicenseHost()
    page = page_mod.PluginsDomain(None, Config(tmp_path / "cfg"), host)
    opened = []

    class _FakeSettingsDialog:
        def __init__(self, dialog, config, plugin_host, plugin_id, *,
                     standalone=False, parent=None):
            opened.append(plugin_id)

        def exec(self):
            return 1

        def deleteLater(self):
            pass

    monkeypatch.setattr(page_mod, "PluginSettingsDialog", _FakeSettingsDialog)
    try:
        old_card = page.plugin_cards["dsh-pet-live"]["card"]
        old_card.settings_button.click()
        app.processEvents()
        assert opened == ["dsh-pet-live"]
        new_card = page.plugin_cards["dsh-pet-live"]["card"]
        assert new_card is not old_card
    finally:
        page.shutdown()
        page.deleteLater()
        app.processEvents()


def test_plugins_domain_license_timer_follows_visibility_and_expiry(tmp_path):
    app = _qapp()
    from pet import settings_plugins_domain as page_mod

    host = _FakeLicenseHost(runtime={"license": {
        "state": "trial", "allowed": True, "trial_seconds": 30,
        "remaining_seconds": 25.0}})
    domain = _LicenseDomain(host)
    host.domains = [domain]
    page = page_mod.PluginsDomain(None, Config(tmp_path / "cfg"), host)
    try:
        assert page._timer.isActive() is False
        page.show()
        app.processEvents()
        assert page._timer.isActive() is True

        page.hide()
        app.processEvents()
        assert page._timer.isActive() is False

        page.show()
        app.processEvents()
        assert page._timer.isActive() is True

        old_card = page.plugin_cards["dsh-pet-live"]["card"]
        old_card._license_t0 -= 1000.0
        host.runtime = {"license": {
            "state": "expired", "allowed": False, "trial_seconds": 30,
            "remaining_seconds": 0.0, "purchase_prompt": "试用已到期",
            "contact": "联系作者"}}
        page._tick_licenses()
        app.processEvents()
        new_card = page.plugin_cards["dsh-pet-live"]["card"]
        assert new_card is not old_card
        assert new_card.license_badge.text() == "试用已到期"
        assert page._timer.isActive() is False
    finally:
        page.shutdown()
        page.deleteLater()
        app.processEvents()


def test_plugins_domain_update_source_changed_signal_rebuilds_cards(tmp_path, monkeypatch):
    app = _qapp()
    from pet import settings_plugins_domain as page_mod

    changes = []
    host = _FakeLicenseHost()
    page = page_mod.PluginsDomain(
        None, Config(tmp_path / "cfg"), host,
        on_changed=lambda: changes.append(1))
    rebuilt_during_exec = []

    class _FakeUpdatesDialog:
        def __init__(self, dialog, config, plugin_host, *, manager=None,
                     plugin_fetcher=None, auto_update_item=None, parent=None):
            self.changed = _Signal()

        def exec(self):
            self.changed.emit()
            rebuilt_during_exec.append(
                page.plugin_cards["dsh-pet-live"]["card"])
            return 0

        def deleteLater(self):
            pass

    monkeypatch.setattr(page_mod, "PluginUpdatesDialog", _FakeUpdatesDialog)
    try:
        old_card = page.plugin_cards["dsh-pet-live"]["card"]
        page.open_update_source()
        app.processEvents()
        assert rebuilt_during_exec and rebuilt_during_exec[0] is not old_card
        assert len(changes) >= 2, "exec 内 changed 信号与 exec 后刷新都应通知对话框"
    finally:
        page.shutdown()
        page.deleteLater()
        app.processEvents()


def test_plugins_domain_activation_cancel_does_not_leave_failure_status(tmp_path, monkeypatch):
    app = _qapp()
    from PySide6.QtWidgets import QDialog
    from pet import settings_plugins_domain as page_mod

    host = _FakeLicenseHost(runtime={"license": {
        "state": "expired", "allowed": False, "trial_seconds": 30,
        "remaining_seconds": 0.0, "purchase_prompt": "试用已到期",
        "contact": "联系作者"}})
    domain = _LicenseDomain(host)
    host.domains = [domain]
    page = page_mod.PluginsDomain(None, Config(tmp_path / "cfg"), host)

    class _FakeActivationDialog:
        def __init__(self, parent, plugin_name, license_doc, submit):
            self.submit = submit

        def exec(self):
            self.submit("WRONG-CODE")
            return QDialog.DialogCode.Rejected

        def deleteLater(self):
            pass

    monkeypatch.setattr(page_mod, "PluginActivationDialog", _FakeActivationDialog)
    try:
        card = page.plugin_cards["dsh-pet-live"]["card"]
        card.activate_button.click()
        app.processEvents()
        assert domain.actions[-1] == ("activate_license", "WRONG-CODE")
        assert page.action_status_label.text() == ""
        assert page.action_status_label.isHidden() is True
    finally:
        page.shutdown()
        page.deleteLater()
        app.processEvents()

