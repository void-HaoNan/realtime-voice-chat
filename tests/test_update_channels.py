# -*- coding: utf-8 -*-
"""三通道更新（应用/服务包/插件）与回滚/缓存/退避测试。"""
from __future__ import annotations

import hashlib
import io
import json
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from pet import updater
from realtime_voice_chat.service_pack import PackError, ServicePackManager

APP_ASSET_NAME = "dsh-pet-standalone-webm-chat-setup.exe"


# ------------------------------------------------------------------ 测试替身与工具


class _Response:
    def __init__(self, payload: bytes):
        self._payload = payload
        self.headers = {"Content-Length": str(len(payload))}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, size=-1):
        chunk, self._payload = self._payload, b""
        return chunk


def _app_release(version="9.9.9", payload=b"installer-bytes", *, channel="stable"):
    digest = hashlib.sha256(payload).hexdigest()
    url = (f"https://github.com/void-HaoNan/realtime-voice-chat/releases/download/"
           f"v{version}/{APP_ASSET_NAME}")
    return {
        "version": version,
        "channel": channel,
        "notes": "notes",
        "html_url": updater.REPO_URL,
        "assets": {APP_ASSET_NAME: url},
        "asset_details": {
            APP_ASSET_NAME: {
                "name": APP_ASSET_NAME,
                "urls": [url],
                "url": url,
                "size": len(payload),
                "sha256": digest,
                "platform": "windows",
                "kind": "installer",
                "variant": "webm-chat",
            },
        },
    }


def _patch_app_download(monkeypatch, payloads_by_url):
    def fake_urlopen(req, *args, **kwargs):
        url = getattr(req, "full_url", str(req))
        payload = payloads_by_url.get(url)
        if payload is None:
            raise RuntimeError(f"unexpected url: {url}")
        return _Response(payload)

    monkeypatch.setattr(updater, "trusted_urlopen", fake_urlopen)


# ------------------------------------------------------------------ 应用更新


def test_app_download_verifies_integrity_and_rejects_mismatch(tmp_path, monkeypatch):
    payload = b"installer-v2"
    release = _app_release("2.0.0", payload)
    asset = release["asset_details"][APP_ASSET_NAME]
    _patch_app_download(monkeypatch, {asset["url"]: payload})

    path = updater.download_app_update(release, tmp_path / "updates")
    assert path.read_bytes() == payload
    assert path.parent.name == "v2.0.0"

    bad_release = _app_release("2.0.1", payload)
    bad_asset = bad_release["asset_details"][APP_ASSET_NAME]
    bad_asset["sha256"] = "0" * 64
    _patch_app_download(monkeypatch, {bad_asset["url"]: payload})
    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        updater.download_app_update(bad_release, tmp_path / "updates")
    bad_dir = tmp_path / "updates" / "installers" / "v2.0.1"
    assert not bad_dir.exists() or not any(bad_dir.iterdir())


def test_app_update_keeps_previous_installer_and_recovers_failed_start(tmp_path, monkeypatch):
    cache = tmp_path / "updates"
    payload_v2 = b"installer-v2"
    payload_v3 = b"installer-v3"
    release_v2 = _app_release("2.0.0", payload_v2)
    release_v3 = _app_release("3.0.0", payload_v3)
    asset_v2 = release_v2["asset_details"][APP_ASSET_NAME]
    asset_v3 = release_v3["asset_details"][APP_ASSET_NAME]
    _patch_app_download(monkeypatch, {asset_v2["url"]: payload_v2, asset_v3["url"]: payload_v3})

    path_v2 = updater.download_app_update(release_v2, cache)
    launched = []
    state = updater.launch_update_install(
        path_v2, "2.0.0", cache_dir=cache, current_version="1.0.0",
        launcher=launched.append)
    assert state["pending"]["version"] == "2.0.0"
    assert launched == [str(path_v2.resolve())]

    # 安装器启动后进程崩溃/未生效：启动恢复标记失败
    recovered = updater.recover_interrupted_update(cache_dir=cache, current_version="1.0.0")
    assert recovered["recovered"] is True
    assert recovered["completed"] is False
    assert recovered["failed_version"] == "2.0.0"
    assert "未完成" in recovered["message"]
    assert recovered["state"]["last_failure"]["version"] == "2.0.0"

    # 重试成功：当前版本变成 2.0.0
    updater.launch_update_install(
        path_v2, "2.0.0", cache_dir=cache, current_version="1.0.0",
        launcher=launched.append)
    completed = updater.recover_interrupted_update(cache_dir=cache, current_version="2.0.0")
    assert completed["completed"] is True
    assert completed["state"]["current_version"] == "2.0.0"
    assert completed["state"]["current_installer"] == str(path_v2.resolve())

    # 升级到 3.0.0 时保留上一版 2.0.0 安装包
    path_v3 = updater.download_app_update(release_v3, cache)
    state = updater.launch_update_install(
        path_v3, "3.0.0", cache_dir=cache, current_version="2.0.0",
        launcher=launched.append)
    assert state["previous"]["version"] == "2.0.0"
    assert state["previous"]["installer"] == str(path_v2.resolve())
    assert path_v2.is_file()

    # 3.0.0 启动失败 -> 记录失败，仍可回滚到保留的 2.0.0
    failed = updater.recover_interrupted_update(cache_dir=cache, current_version="2.0.0")
    assert failed["failed_version"] == "3.0.0"
    assert failed["rollback_available"] is True
    assert failed["previous_installer"] == str(path_v2.resolve())
    rollback = updater.rollback_to_previous(cache_dir=cache, launcher=launched.append)
    assert rollback["ok"] is True
    assert rollback["version"] == "2.0.0"
    assert launched[-1] == str(path_v2.resolve())

    # 启动器抛错：写入失败标记且清掉 pending
    def boom(_path):
        raise OSError("cannot launch")

    with pytest.raises(OSError, match="cannot launch"):
        updater.launch_update_install(
            path_v3, "3.0.0", cache_dir=cache, current_version="2.0.0", launcher=boom)
    state = updater.load_update_state(cache)
    assert state["pending"] is None
    assert "无法启动安装器" in state["last_failure"]["reason"]


def test_app_update_stable_channel_only_and_startup_prompt():
    assert updater._release_from_payload({"version": "1.0.0", "channel": "beta"}) is None
    with pytest.raises(ValueError, match="stable"):
        updater.latest_release(channel="beta")
    beta = _app_release("9.9.9", channel="beta")
    with pytest.raises(ValueError, match="stable"):
        updater.download_app_update(beta, "unused")

    newer = updater.startup_check(fetcher=lambda timeout=5.0: _app_release("9.9.9"))
    assert newer["available"] is True
    assert updater.should_prompt_update(newer) is True
    assert "发现新版本 v9.9.9" in newer["message"]
    same = updater.startup_check(
        fetcher=lambda timeout=5.0: _app_release(updater.APP_VERSION))
    assert same["available"] is False
    assert updater.should_prompt_update(same) is False
    assert "已是最新版本" in same["message"]
    offline = updater.startup_check(fetcher=lambda timeout=5.0: None)
    assert offline["available"] is False
    assert "无法连接更新服务" in offline["message"]
    beta_result = updater.startup_check(
        fetcher=lambda timeout=5.0: _app_release("9.9.9", channel="beta"))
    assert beta_result["available"] is False
    assert "stable" in beta_result["message"]


def test_auto_update_default_off_and_requires_idle_without_services(tmp_path):
    assert updater.auto_update_enabled(None) is False
    assert updater.auto_update_enabled({}) is False
    assert updater.auto_update_enabled({"update_auto_update": True}) is True

    assert updater.auto_update_decision(enabled=False, idle=True, service_running=False) == (
        False, "自动更新默认关闭")
    allowed, reason = updater.auto_update_decision(
        enabled=True, idle=False, service_running=False)
    assert allowed is False and "空闲" in reason
    allowed, reason = updater.auto_update_decision(
        enabled=True, idle=True, service_running=True)
    assert allowed is False and "服务" in reason
    assert updater.auto_update_decision(
        enabled=True, idle=True, service_running=False)[0] is True

    def forbidden_fetcher(*_args, **_kwargs):
        raise AssertionError("auto update must not fetch when disabled/non-idle/busy")

    disabled = updater.maybe_auto_update(
        {}, idle=True, service_running=False, cache_dir=tmp_path,
        fetcher=forbidden_fetcher)
    assert disabled["status"] == "skipped" and "默认关闭" in disabled["message"]
    non_idle = updater.maybe_auto_update(
        {"update_auto_update": True}, idle=False, service_running=False,
        cache_dir=tmp_path, fetcher=forbidden_fetcher)
    assert non_idle["status"] == "skipped"
    busy = updater.maybe_auto_update(
        {"update_auto_update": True}, idle=True, service_running=True,
        cache_dir=tmp_path, fetcher=forbidden_fetcher)
    assert busy["status"] == "skipped" and "服务" in busy["message"]

    fake_installer = tmp_path / "fake-installer.exe"
    fake_installer.write_bytes(b"fake")
    launched = []
    result = updater.maybe_auto_update(
        {"update_auto_update": True},
        idle=True,
        service_running=False,
        cache_dir=tmp_path / "updates",
        fetcher=lambda timeout=5.0: _app_release("9.9.9"),
        downloader=lambda _release, _cache: fake_installer,
        launcher=launched.append,
    )
    assert result["started"] is True
    assert result["status"] == "started"
    assert launched == [str(fake_installer.resolve())]
    assert updater.load_update_state(tmp_path / "updates")["pending"]["version"] == "9.9.9"


# ------------------------------------------------------------------ 服务包通道


class _PackHandler(BaseHTTPRequestHandler):
    routes: dict = {}

    def log_message(self, *_args):
        return

    def do_GET(self):  # noqa: N802 - http.server API
        cls = type(self)
        data = cls.routes.get(self.path)
        if data is None:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def pack_http_server():
    _PackHandler.routes = {}
    server = ThreadingHTTPServer(("127.0.0.1", 0), _PackHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        yield base, _PackHandler
    finally:
        server.shutdown()
        server.server_close()


def _make_pack_zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buffer.getvalue()


def _pack_manifest_doc(version, *, url="", sha="", size=0, published=True, pack_id="asr-demo"):
    return {
        "schema": 1,
        "id": pack_id,
        "kind": "asr",
        "version": version,
        "title": "示例本地语音包",
        "description": "测试用",
        "archive": {
            "name": f"{pack_id}-{version}.zip",
            "size": size,
            "sha256": sha,
            "urls": [url] if url else [],
            "published": published,
        },
        "license": {"name": "MIT", "url": "https://example.com/license", "accept_required": True},
        "install": {"dir": pack_id, "entry": "runtime/python.exe", "args": []},
        "models": [],
        "requires": {"disk_mb": 1},
        "resume": True,
        "rollback": {"keep_previous": True},
    }


def _pack_manager(tmp_path):
    return ServicePackManager(
        tmp_path / "packs",
        core_version=updater.APP_VERSION,
        platform_tag="win-x64",
        disk_probe=lambda: 100 * 1024 ** 3,
    )


def _write_index(path: Path, doc: dict) -> None:
    path.write_text(json.dumps({"schema": 1, "packs": [doc]}, ensure_ascii=False), encoding="utf-8")


def test_service_pack_channel_update_backup_and_failure_recovery(tmp_path, pack_http_server):
    base, handler = pack_http_server
    v1_zip = _make_pack_zip({
        "runtime/python.exe": b"py",
        "server.py": b"print(1)",
        "old-marker.txt": b"v1",
    })
    handler.routes["/v1.zip"] = v1_zip
    doc_v1 = _pack_manifest_doc(
        "1.0.0", url=base + "/v1.zip",
        sha=hashlib.sha256(v1_zip).hexdigest(), size=len(v1_zip))
    index = tmp_path / "index.json"
    _write_index(index, doc_v1)
    manager = _pack_manager(tmp_path)

    summary = updater.service_pack_updates(index_path=index, manager=manager)
    assert summary["state"] == "up_to_date"
    assert summary["items"][0]["state"] == "not_installed"

    stopped = []
    status = updater.update_service_pack(
        "asr-demo", index_path=index, manager=manager, consent=True,
        stop_service=lambda: stopped.append("stop"))
    assert status["state"] == "installed" and status["version"] == "1.0.0"
    assert stopped == ["stop"]
    pack_dir = Path(status["dir"])

    v2_zip = _make_pack_zip({
        "runtime/python.exe": b"py",
        "server.py": b"print(2)",
        "new-marker.txt": b"v2",
    })
    handler.routes["/v2.zip"] = v2_zip
    doc_v2 = _pack_manifest_doc(
        "2.0.0", url=base + "/v2.zip",
        sha=hashlib.sha256(v2_zip).hexdigest(), size=len(v2_zip))
    _write_index(index, doc_v2)
    summary = updater.service_pack_updates(index_path=index, manager=manager)
    assert summary["state"] == "update_available"
    assert "发现服务包" in summary["message"]
    assert "2.0.0" in summary["message"]

    with pytest.raises(updater.UpdateChannelError) as excinfo:
        updater.update_service_pack("asr-demo", index_path=index, manager=manager, consent=False)
    assert excinfo.value.code == "consent_required"

    stopped.clear()
    status = updater.update_service_pack(
        "asr-demo", index_path=index, manager=manager, consent=True,
        stop_service=lambda: stopped.append("stop"))
    assert status["version"] == "2.0.0"
    assert stopped == ["stop"]
    assert (pack_dir / "new-marker.txt").is_file()
    backup = manager.packs_dir / "asr-demo.backup-1.0.0"
    assert backup.is_dir() and (backup / "old-marker.txt").is_file()

    v3_zip = _make_pack_zip({
        "runtime/python.exe": b"py",
        "server.py": b"print(3)",
        "v3-marker.txt": b"v3",
    })
    handler.routes["/v3.zip"] = v3_zip
    doc_v3 = _pack_manifest_doc(
        "3.0.0", url=base + "/v3.zip",
        sha=hashlib.sha256(v3_zip).hexdigest(), size=len(v3_zip))
    _write_index(index, doc_v3)
    with pytest.raises(PackError) as excinfo:
        updater.update_service_pack(
            "asr-demo", index_path=index, manager=manager, consent=True,
            health_check=lambda _dir: (_ for _ in ()).throw(RuntimeError("冒烟失败")))
    assert excinfo.value.code == "health_failed"
    # 失败恢复旧版目录，新版本内容不残留
    assert (pack_dir / "new-marker.txt").is_file()
    assert not (pack_dir / "v3-marker.txt").exists()
    assert "冒烟失败" in manager.status("asr-demo")["reason"]


# ------------------------------------------------------------------ 插件通道


def _plugin_doc(version="1.0.0", *, plugin_id="dsh-pet-live", **overrides):
    doc = {
        "id": plugin_id,
        "name": "直播插件",
        "version": version,
        "api_version": 1,
        "core_requires": ">=0.1.0,<1.0.0",
        "schema_version": 1,
        "kind": "in_process",
        "entrypoint": "plugin.py",
        "license": {
            "type": "proprietary",
            "name": "DSH Pet Live License 1.0",
            "trial_days": 7,
            "edition": "buyout",
            "includes_updates": "all",
        },
        "integrity": {},
    }
    doc.update(overrides)
    return doc


def _write_plugin(root: Path, doc: dict) -> Path:
    target = root / doc["id"] / doc["version"]
    target.mkdir(parents=True, exist_ok=True)
    (target / "manifest.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    entrypoint = str(doc.get("entrypoint") or "")
    if entrypoint:
        (target / entrypoint).write_text("# plugin\n", encoding="utf-8")
    return target


def _write_plugin_package(directory: Path, doc: dict) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "manifest.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    entrypoint = str(doc.get("entrypoint") or "")
    if entrypoint:
        (directory / entrypoint).write_text("# plugin\n", encoding="utf-8")
    return directory


def _ed_sign(seed_hex: str, message: bytes) -> tuple[str, str]:
    """测试用 Ed25519 签名（RFC 8032 口径，复用被测模块的群运算）。"""
    seed = bytes.fromhex(seed_hex)
    digest = hashlib.sha512(seed).digest()
    scalar = int.from_bytes(digest[:32], "little")
    scalar &= (1 << 254) - 8
    scalar |= 1 << 254
    prefix = digest[32:]
    p = updater._ED_P

    def encode(point):
        x, y, z, _t = point
        zi = pow(z, p - 2, p)
        ax = x * zi % p
        ay = y * zi % p
        raw = bytearray(ay.to_bytes(32, "little"))
        raw[31] |= (ax & 1) << 7
        return bytes(raw)

    public = encode(updater._ed_point_mul(updater._ED_B, scalar))
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % updater._ED_L
    r_bytes = encode(updater._ed_point_mul(updater._ED_B, r))
    k = int.from_bytes(
        hashlib.sha512(r_bytes + public + message).digest(), "little") % updater._ED_L
    s = (r + k * scalar) % updater._ED_L
    return public.hex(), (r_bytes + s.to_bytes(32, "little")).hex()


def test_plugin_update_requires_enabled_and_installed_and_keeps_previous(tmp_path):
    root = tmp_path / "plugins"
    _write_plugin(root, _plugin_doc("1.0.0"))
    candidate_dir = _write_plugin_package(tmp_path / "pkg-v2", _plugin_doc("2.0.0"))
    index = tmp_path / "plugin-index.json"
    index.write_text(json.dumps({"plugins": [_plugin_doc("2.0.0")]}, ensure_ascii=False),
                     encoding="utf-8")
    enabled_config = {"feature_activation": {"version": 1, "enabled": ["live_danmaku"]}}

    summary = updater.plugin_updates(
        config=enabled_config, plugins_dir=root, index_path=index)
    assert summary["state"] == "update_available"
    assert "发现插件" in summary["message"]
    assert "2.0.0" in summary["message"]
    assert summary["items"][0]["enabled"] is True

    result = updater.install_plugin_package(
        candidate_dir, plugins_dir=root, config=enabled_config)
    assert result["ok"] is True and result["status"] == "updated"
    assert result["version"] == "2.0.0"
    assert result["previous_version"] == "1.0.0"
    assert "已更新到 v2.0.0" in result["message"]
    assert (root / "dsh-pet-live" / "2.0.0" / "manifest.json").is_file()
    assert (root / "dsh-pet-live" / "1.0.0" / "manifest.json").is_file()

    again = updater.install_plugin_package(
        candidate_dir, plugins_dir=root, config=enabled_config)
    assert again["status"] == "up_to_date"
    assert "已是最新版本" in again["message"]

    # 未启用：检查显示 disabled，更新被拒绝且不写目录
    disabled_config = {}
    summary = updater.plugin_updates(
        config=disabled_config, plugins_dir=root, index_path=index)
    assert summary["state"] == "disabled"
    assert "未启用" in summary["message"]
    with pytest.raises(updater.UpdateChannelError) as excinfo:
        updater.install_plugin_package(
            _write_plugin_package(tmp_path / "pkg-v3", _plugin_doc("3.0.0")),
            plugins_dir=root, config=disabled_config)
    assert excinfo.value.code == "plugin_disabled"
    assert not (root / "dsh-pet-live" / "4.0.0").exists()

    # 未安装：拒绝通过更新通道安装
    empty_root = tmp_path / "empty-plugins"
    with pytest.raises(updater.UpdateChannelError) as excinfo:
        updater.install_plugin_package(
            candidate_dir, plugins_dir=empty_root, config=enabled_config)
    assert excinfo.value.code == "not_installed"
    assert not (empty_root / "dsh-pet-live").exists()


def test_plugin_manifest_validates_license_core_api_and_signature():
    base = _plugin_doc()
    parsed = updater.parse_plugin_manifest(base)
    assert parsed["license"]["trial_days"] == 7
    assert parsed["signature_verified"] is False

    bad_license = _plugin_doc(license={"name": "", "type": ""})
    with pytest.raises(updater.PluginManifestError, match="license"):
        updater.parse_plugin_manifest(bad_license)
    bad_core = _plugin_doc(core_requires=">=9.0.0")
    with pytest.raises(updater.PluginManifestError, match="不兼容"):
        updater.parse_plugin_manifest(bad_core)
    bad_api = _plugin_doc(api_version=99)
    with pytest.raises(updater.PluginManifestError, match="API"):
        updater.parse_plugin_manifest(bad_api)
    bad_sig = _plugin_doc(integrity={"signature": "zzzz"})
    with pytest.raises(updater.PluginManifestError, match="签名"):
        updater.parse_plugin_manifest(bad_sig)
    with pytest.raises(updater.PluginManifestError, match="签名"):
        updater.parse_plugin_manifest(base, require_signature=True)

    seed = "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"
    unsigned = _plugin_doc()
    public_hex, signature_hex = _ed_sign(seed, updater.plugin_manifest_signing_bytes(unsigned))
    signed = _plugin_doc(integrity={"signature": signature_hex})
    verified = updater.parse_plugin_manifest(signed, public_key=public_hex)
    assert verified["signature_verified"] is True
    with pytest.raises(updater.PluginManifestError, match="签名校验失败"):
        updater.parse_plugin_manifest(signed, public_key="00" * 32)

    # RFC 8032 测试向量 1（空消息）
    assert updater.verify_ed25519_signature(
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
        b"",
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
    ) is True


def test_plugin_zip_package_update_and_zip_slip_rejected(tmp_path):
    root = tmp_path / "plugins"
    _write_plugin(root, _plugin_doc("1.0.0"))
    config = {"feature_activation": {"version": 1, "enabled": ["live_danmaku"]}}
    doc = _plugin_doc("2.0.0")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(doc, ensure_ascii=False))
        zf.writestr("plugin.py", b"# plugin\n")
    package = tmp_path / "dsh-pet-live-2.0.0.zip"
    package.write_bytes(buffer.getvalue())
    result = updater.install_plugin_package(package, plugins_dir=root, config=config)
    assert result["status"] == "updated"
    assert (root / "dsh-pet-live" / "2.0.0" / "plugin.py").is_file()

    # 带单层顶层目录的插件包（常见 zip 打包形态）也能更新
    wrapped_doc = _plugin_doc("2.1.0")
    wrapped = io.BytesIO()
    with zipfile.ZipFile(wrapped, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("dsh-pet-live-2.1.0/", b"")
        zf.writestr("dsh-pet-live-2.1.0/manifest.json",
                    json.dumps(wrapped_doc, ensure_ascii=False))
        zf.writestr("dsh-pet-live-2.1.0/plugin.py", b"# plugin\n")
    wrapped_path = tmp_path / "dsh-pet-live-2.1.0.zip"
    wrapped_path.write_bytes(wrapped.getvalue())
    wrapped_result = updater.install_plugin_package(
        wrapped_path, plugins_dir=root, config=config)
    assert wrapped_result["status"] == "updated"
    assert (root / "dsh-pet-live" / "2.1.0" / "plugin.py").is_file()

    evil = io.BytesIO()
    with zipfile.ZipFile(evil, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(_plugin_doc("4.0.0"), ensure_ascii=False))
        zf.writestr("../evil.txt", b"bad")
    evil_path = tmp_path / "evil.zip"
    evil_path.write_bytes(evil.getvalue())
    with pytest.raises(updater.UpdateChannelError) as excinfo:
        updater.install_plugin_package(evil_path, plugins_dir=root, config=config)
    assert excinfo.value.code == "invalid_package"
    assert not (tmp_path / "evil.txt").exists()
    assert not (root / "dsh-pet-live" / "4.0.0").exists()


# ------------------------------------------------------------------ 三通道统一管理器


def test_update_manager_channels_isolated_cache_and_backoff(tmp_path):
    cache = tmp_path / "cache"
    now = [1000.0]
    calls = {"app": 0}
    fail_app = [False]

    def app_fetcher(timeout=5.0):
        calls["app"] += 1
        if fail_app[0]:
            raise RuntimeError("offline")
        return _app_release(updater.APP_VERSION, b"same")

    index = tmp_path / "index.json"
    _write_index(index, _pack_manifest_doc("1.0.0", published=False))
    pack_manager = _pack_manager(tmp_path)
    plugin_root = tmp_path / "plugins"
    manager = updater.UpdateManager(
        config={},
        cache_dir=cache,
        packs_index=index,
        packs_manager=pack_manager,
        plugins_dir=plugin_root,
        clock=lambda: now[0],
        app_fetcher=app_fetcher,
        success_ttl=100.0,
        error_backoff_base=50.0,
        error_backoff_max=200.0,
    )

    statuses = manager.check_all(force=True)
    assert set(statuses) == {"app", "service_pack", "plugin"}
    assert statuses["app"].state == "up_to_date"
    assert "已是最新版本" in statuses["app"].message
    assert statuses["service_pack"].state == "up_to_date"
    assert statuses["plugin"].state == "up_to_date"
    assert calls["app"] == 1

    # 命中缓存：不再发起查询
    cached = manager.check_all()
    assert calls["app"] == 1
    assert cached["app"].cached is True
    assert cached["app"].state == "up_to_date"

    # 只有应用通道失败：服务包/插件缓存不被覆盖
    fail_app[0] = True
    now[0] += 101.0
    app_error = manager.check("app")
    assert app_error.state == "error"
    assert "检查失败" in app_error.message or "无法连接" in app_error.message
    assert app_error.retry_after == 50.0
    assert calls["app"] == 2
    sp_cached = manager.cached_status("service_pack")
    assert sp_cached is not None and sp_cached.state == "up_to_date"

    # 退避窗口内直接返回缓存错误与剩余等待时间
    now[0] += 10.0
    during_backoff = manager.check("app")
    assert during_backoff.cached is True
    assert during_backoff.state == "error"
    assert during_backoff.retry_after == 40.0
    assert calls["app"] == 2
    assert "秒后可重试" in during_backoff.text

    # 退避结束后重试，连续失败退避时间翻倍
    now[0] += 41.0
    second_error = manager.check("app")
    assert calls["app"] == 3
    assert second_error.retry_after == 100.0

    # 恢复成功：重置失败计数
    fail_app[0] = False
    now[0] += 101.0
    recovered = manager.check("app")
    assert recovered.state == "up_to_date"
    assert calls["app"] == 4

    data = json.loads((cache / "update_channels.json").read_text(encoding="utf-8"))
    assert set(data["channels"]) == {"app", "service_pack", "plugin"}
    # 单独失效某个通道不会清掉其它通道
    manager.invalidate("app")
    data = json.loads((cache / "update_channels.json").read_text(encoding="utf-8"))
    assert "app" not in data["channels"]
    assert "service_pack" in data["channels"] and "plugin" in data["channels"]


def test_update_manager_reports_update_available_and_readable_text(tmp_path):
    release = _app_release("9.9.9")
    manager = updater.UpdateManager(
        config={},
        cache_dir=tmp_path / "cache",
        app_fetcher=lambda timeout=5.0: release,
    )
    status = manager.check("app", force=True)
    assert status.state == "update_available"
    assert status.update_available is True
    assert status.can_update is True
    assert "发现新版本 v9.9.9" in status.message
    assert status.text.startswith("应用更新：")
    assert status.details["auto_update_enabled"] is False

    plugin_root = tmp_path / "plugins"
    _write_plugin(plugin_root, _plugin_doc("1.0.0"))
    index = tmp_path / "plugin-index.json"
    index.write_text(json.dumps({"plugins": [_plugin_doc("2.0.0")]}), encoding="utf-8")
    config = {"feature_activation": {"version": 1, "enabled": ["live_danmaku"]}}
    plugin_manager = updater.UpdateManager(
        config=config,
        cache_dir=tmp_path / "cache2",
        plugins_dir=plugin_root,
        plugin_index=index,
    )
    plugin_status = plugin_manager.check("plugin", force=True)
    assert plugin_status.state == "update_available"
    assert "发现插件" in plugin_status.message
    assert "2.0.0" in plugin_status.message
    assert plugin_status.text.startswith("插件更新：")


# ------------------------------------------------------------------ 更新设置暴露面


def test_update_settings_keys_and_helpers(tmp_path):
    import pet.update_settings as settings

    assert settings.AUTO_UPDATE_CONFIG_KEY == "update_auto_update"
    assert settings.UPDATE_CHANNEL_CONFIG_KEY == "update_channel"
    assert settings.STABLE_CHANNEL == "stable"

    class _Cfg:
        def __init__(self):
            self.data = {}
            self.saved = 0

        def get(self, key, default=None):
            return self.data.get(key, default)

        def set(self, key, value):
            self.data[key] = value

        def save(self):
            self.saved += 1
            return True

    cfg = _Cfg()
    assert settings.read_auto_update(cfg) is False
    assert settings.write_auto_update(cfg, True) is True
    assert cfg.data["update_auto_update"] is True
    assert settings.read_auto_update(cfg) is True
    assert settings.read_channel(cfg) == "stable"
    assert settings.write_channel(cfg, "beta") is False
    assert "update_channel" not in cfg.data
    assert settings.write_channel(cfg, "stable") is True
    assert cfg.data["update_channel"] == "stable"

    default_cfg = _Cfg()
    result = settings.auto_update_tick(
        default_cfg, idle=True, service_running=False, cache_dir=tmp_path)
    assert result["status"] == "skipped"  # 默认关闭不联网


def test_startup_update_check_runs_once_per_process_and_prompts():
    import pet.update_settings as settings

    settings.reset_startup_check_for_tests()
    calls = []

    def fetcher(timeout=5.0):
        calls.append(1)
        return _app_release("9.9.9")

    try:
        first = settings.run_startup_update_check(fetcher=fetcher)
        assert first["skipped_once"] is False
        assert first["should_prompt"] is True
        assert "发现新版本 v9.9.9" in first["message"]
        assert len(calls) == 1

        second = settings.run_startup_update_check(fetcher=fetcher)
        assert second["skipped_once"] is True
        assert second["should_prompt"] is False
        assert len(calls) == 1

        forced = settings.run_startup_update_check(fetcher=fetcher, force=True)
        assert forced["skipped_once"] is False
        assert len(calls) == 2
    finally:
        settings.reset_startup_check_for_tests()


def test_update_page_auto_update_checkbox_defaults_off(tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from pet.config import Config
    from pet.update_settings import AUTO_UPDATE_CONFIG_KEY, UpdatePage

    QApplication.instance() or QApplication([])
    config = Config(tmp_path)
    page = UpdatePage(config, include_chat=False)
    try:
        assert page.auto_update_checkbox.objectName() == "autoUpdateCheckBox"
        assert page.auto_update_checkbox.isChecked() is False
        assert page.channel_label.text().endswith("stable）")
        page.auto_update_checkbox.setChecked(True)
        assert config.get(AUTO_UPDATE_CONFIG_KEY, False) is True
    finally:
        page.close()
