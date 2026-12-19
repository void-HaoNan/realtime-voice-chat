# -*- coding: utf-8 -*-
"""语音服务包 UI：状态文案、确认弹窗（必须勾选）、卡片安装/取消/卸载/离线导入。"""
from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pet import service_pack_ui as ui  # noqa: E402
from pet.config import Config  # noqa: E402
from pet.service_pack_host import make_manager  # noqa: E402
from realtime_voice_chat import service_pack_manifest as mp  # noqa: E402


def _qapp():
    return QApplication.instance() or QApplication([])


def _wait_until(predicate, timeout=8.0):
    app = _qapp()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


@pytest.fixture(scope="module", autouse=True)
def _ensure_qapp():
    app = _qapp()
    yield app
    app.processEvents()


def _make_zip(extra_files=None, manifest_payload=None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("runtime/python.exe", b"fake-python")
        zf.writestr("server.py", b"print('ok')")
        zf.writestr("models/demo.bin", b"model")
        if manifest_payload is not None:
            zf.writestr("manifest.json", json.dumps(manifest_payload, ensure_ascii=False))
        for name, data in (extra_files or {}).items():
            zf.writestr(name, data)
    return buffer.getvalue()


def _manifest_doc(*, url="", sha="", size=0, published=True, version="1.0.0",
                  pack_id="asr-demo", kind="asr", title="示例本地语音包"):
    ver = "{}.{}.{}".format(*__import__("sys").version_info[:3])
    major_minor = ".".join(str(x) for x in __import__("sys").version_info[:2])
    return {
        "schema": 1,
        "id": pack_id,
        "kind": kind,
        "version": version,
        "title": title,
        "description": "测试用本地语音包",
        "core": {"min": "0.1.0", "max": "0.2.0"},
        "python": {"min": major_minor, "max": major_minor,
                   "abi": mp.current_python_abi()},
        "platform": mp.detect_platform_tag(),
        "archive": {"name": f"{pack_id}-{version}.zip", "size": size, "sha256": sha,
                    "urls": [url] if url else [], "published": published},
        "license": {"name": "MIT", "url": "https://example.com/license",
                    "accept_required": True},
        "install": {"dir": pack_id, "entry": "runtime/python.exe",
                    "args": ["server.py", "--host", "{host}", "--port", "{port}"]},
        "models": [],
        "requires": {"disk_mb": 1},
        "resume": True,
        "rollback": {"keep_previous": True},
    }


def _index_file(tmp_path, base, archive_bytes, *, pack_id="asr-demo", kind="asr",
                version="1.0.0", title="示例本地语音包"):
    path = f"/{pack_id}-{version}.zip"
    handler_cls.routes[path] = {"data": archive_bytes}
    doc = _manifest_doc(
        url=base + path, sha=hashlib.sha256(archive_bytes).hexdigest(),
        size=len(archive_bytes), pack_id=pack_id, kind=kind, version=version, title=title)
    index_path = tmp_path / f"index-{pack_id}.json"
    index_path.write_text(json.dumps({"schema": 1, "packs": [doc]}, ensure_ascii=False),
                          encoding="utf-8")
    return index_path, mp.parse_manifest(doc)


class _Handler(BaseHTTPRequestHandler):
    routes: dict = {}

    def log_message(self, *_args):
        return

    def do_GET(self):  # noqa: N802
        route = type(self).routes.get(self.path)
        if route is None:
            self.send_response(404)
            self.end_headers()
            return
        data = route["data"]
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


handler_cls = _Handler


@pytest.fixture
def http_server():
    _Handler.routes = {}
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------- 纯文案
def test_install_state_text_covers_all_states():
    manifest = mp.parse_manifest(_manifest_doc(published=False))
    title, hint = ui.install_state_text({"state": "not_installed"}, manifest)
    assert "未安装" in title and "尚未发布" in hint
    title, hint = ui.install_state_text({"state": "installed", "version": "1.0.0"}, manifest)
    assert "已安装 v1.0.0" in title and "重启" in hint
    title, hint = ui.install_state_text(
        {"state": "update_available", "version": "1.0.0", "manifest_version": "2.0.0"},
        manifest)
    assert "更新到 v2.0.0" in title and "回滚" in hint
    title, hint = ui.install_state_text({"state": "error", "reason": "校验失败"}, manifest)
    assert "安装失败" in title and "校验失败" in title and "离线导入" in hint
    title, _hint = ui.install_state_text(
        {"state": "downloading", "progress": 0.5, "message": "正在下载"}, manifest)
    assert "正在下载 50%" in title


def test_format_packs_summary_lists_installed_missing_errors():
    text, hint = ui.format_packs_summary([
        {"pack_id": "asr-qwen3", "title": "Qwen3-ASR 本地语音包", "state": "installed",
         "version": "1.0.0"},
        {"pack_id": "asr-whisper", "title": "faster-whisper 本地语音包",
         "state": "not_installed"},
        {"pack_id": "tts-gpt-sovits", "title": "GPT-SoVITS 本地语音包", "state": "error",
         "reason": "目录被占用"},
    ])
    assert "已安装：Qwen3-ASR 本地语音包 v1.0.0" in text
    assert "未安装：faster-whisper 本地语音包" in text
    assert "安装异常：GPT-SoVITS 本地语音包（目录被占用）" in text
    assert "模型与 API" in hint


def test_consent_summary_contains_size_path_license_and_issues(tmp_path):
    manifest = mp.parse_manifest(_manifest_doc(published=False))
    text = ui.consent_summary(
        manifest, install_root=str(tmp_path / "packs" / "asr-demo"), disk_free_mb=50000,
        issues=[{"code": "gpu", "message": "需要 NVIDIA 显卡"}])
    assert "示例本地语音包" in text
    assert "MIT" in text
    assert str(tmp_path / "packs") in text
    assert "当前环境检查未通过" in text and "需要 NVIDIA 显卡" in text


# ---------------------------------------------------------------- 确认弹窗
def test_consent_dialog_requires_checkbox_and_blocks_on_issues():
    manifest = mp.parse_manifest(_manifest_doc(published=False))
    dialog = ui.PackConsentDialog(manifest, install_root="C:/packs/asr-demo")
    try:
        assert dialog.confirm_button.isEnabled() is False
        dialog.checkbox.setChecked(True)
        assert dialog.confirm_button.isEnabled() is True
        dialog.checkbox.setChecked(False)
        assert dialog.confirm_button.isEnabled() is False
    finally:
        dialog.deleteLater()
    blocked = ui.PackConsentDialog(
        manifest, install_root="C:/packs/asr-demo",
        issues=[{"code": "disk", "message": "磁盘可用空间不足"}])
    try:
        assert blocked.checkbox.isEnabled() is False
        blocked.checkbox.setChecked(True)
        assert blocked.confirm_button.isEnabled() is False
        assert "磁盘可用空间不足" in blocked.summary_label.text()
    finally:
        blocked.deleteLater()


# ---------------------------------------------------------------- 卡片
def test_card_unpublished_pack_disables_download(tmp_path):
    doc = _manifest_doc(published=False, pack_id="asr-qwen3",
                        title="Qwen3-ASR 本地语音包")
    index_path = tmp_path / "index.json"
    index_path.write_text(json.dumps({"schema": 1, "packs": [doc]}, ensure_ascii=False),
                          encoding="utf-8")
    cfg = Config(tmp_path)
    card = ui.ServicePackCard(cfg, "asr", pack_id="asr-qwen3", index_path=index_path)
    try:
        assert card.install_button.isEnabled() is False
        assert "尚未发布" in card.install_button.text()
        assert "未安装" in card.status_label.text()
        assert "尚未发布" in card.hint_label.text()
        assert card.uninstall_button.isEnabled() is False
    finally:
        card.deleteLater()


def test_card_install_and_uninstall_with_local_http(tmp_path, http_server, monkeypatch):
    cfg = Config(tmp_path)
    archive = _make_zip()
    index_path, manifest = _index_file(tmp_path, http_server, archive)
    card = ui.ServicePackCard(cfg, "asr", pack_id="asr-demo", index_path=index_path)
    try:
        assert card.install_button.isEnabled() is True
        card._confirm_dialog = lambda *args, **kwargs: True
        card.install_button.click()
        assert card.progress_bar.isHidden() is False
        assert _wait_until(
            lambda: not card._busy and "已安装" in card.status_label.text())
        pack_dir = cfg.dir / "packs" / "asr-demo"
        assert (pack_dir / "server.py").is_file()
        assert "已安装" in card.status_label.text()
        assert card.progress_bar.isHidden() is True
        assert card.uninstall_button.isEnabled() is True

        (pack_dir / "models" / "custom.bin").write_bytes(b"model")
        assert card._uninstall(keep_models=True) is True
        assert not pack_dir.exists()
        assert (cfg.dir / "packs" / ".models_keep" / "asr-demo" / "models" / "custom.bin").is_file()
        assert "未安装" in card.status_label.text()
        assert "保留" in card.hint_label.text()
    finally:
        card.cleanup()
        card.deleteLater()


def test_card_cancel_dialog_does_not_download(tmp_path, http_server):
    cfg = Config(tmp_path)
    archive = _make_zip()
    index_path, _manifest = _index_file(tmp_path, http_server, archive)
    card = ui.ServicePackCard(cfg, "asr", pack_id="asr-demo", index_path=index_path)
    try:
        card._confirm_dialog = lambda *args, **kwargs: False
        card.install_button.click()
        assert card.progress_bar.isHidden() is True
        assert not (cfg.dir / "packs" / "asr-demo").exists()
        assert "未安装" in card.status_label.text()
    finally:
        card.cleanup()
        card.deleteLater()


def test_card_offline_import_sets_installed(tmp_path):
    cfg = Config(tmp_path)
    doc = _manifest_doc(published=False, pack_id="asr-offline",
                        title="离线语音包")
    archive = _make_zip(manifest_payload=doc)
    zip_path = tmp_path / "asr-offline.rvcpack.zip"
    zip_path.write_bytes(archive)
    empty_index = tmp_path / "index-empty.json"
    empty_index.write_text(json.dumps({"schema": 1, "packs": []}), encoding="utf-8")
    card = ui.ServicePackCard(cfg, "asr", index_path=empty_index)
    try:
        assert card.manifest_ids() == ()
        card._confirm_dialog = lambda *args, **kwargs: True
        assert card.import_archive_file(str(zip_path)) is True
        assert _wait_until(
            lambda: not card._busy and "已安装" in card.status_label.text())
        assert (cfg.dir / "packs" / "asr-offline" / "server.py").is_file()
        assert "已安装" in card.status_label.text()
    finally:
        card.cleanup()
        card.deleteLater()


def test_card_offline_import_invalid_archive_shows_reason(tmp_path):
    cfg = Config(tmp_path)
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not-a-zip")
    empty_index = tmp_path / "index-empty.json"
    empty_index.write_text(json.dumps({"schema": 1, "packs": []}), encoding="utf-8")
    card = ui.ServicePackCard(cfg, "asr", index_path=empty_index)
    try:
        card._confirm_dialog = lambda *args, **kwargs: True
        assert card.import_archive_file(str(bad)) is False
        assert "离线语音包无效" in card.status_label.text()
    finally:
        card.cleanup()
        card.deleteLater()


def test_pack_status_summary_updates_after_install(tmp_path, http_server):
    cfg = Config(tmp_path)
    archive = _make_zip()
    index_path, manifest = _index_file(tmp_path, http_server, archive)
    manager = make_manager(cfg, index_path=index_path)
    summary = ui.PackStatusSummary(
        cfg, index_path=index_path, manager=manager,
        manifest_loader=lambda _p: (manifest,))
    try:
        assert "未安装" in summary.status_label.text()
        manager.install_pack(manifest, consent=True)
        summary.refresh()
        assert "已安装" in summary.status_label.text()
        assert "v1.0.0" in summary.status_label.text()
    finally:
        summary.deleteLater()


def test_environment_panel_includes_pack_summary(tmp_path):
    from pet import settings_environment as env_mod

    cfg = Config(tmp_path)
    panel = env_mod.EnvironmentCheckPanel(cfg)
    try:
        assert panel.packs_summary is not None
        assert panel.packs_summary.status_label.text().startswith("语音服务包：")
    finally:
        panel.deleteLater()
        _qapp().processEvents()
