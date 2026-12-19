# -*- coding: utf-8 -*-
"""语音服务包管理器：下载/续传/校验/zip-slip/原子安装与回滚/卸载/离线导入（无 Qt）。"""
from __future__ import annotations

import hashlib
import io
import json
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from realtime_voice_chat import service_pack as sp
from realtime_voice_chat.service_pack import (
    PackCancelled,
    PackError,
    ServicePackManager,
)
from realtime_voice_chat.service_pack_manifest import parse_manifest

pytestmark = pytest.mark.core


# ------------------------------------------------------------------ 本地 HTTP 镜像


class _Handler(BaseHTTPRequestHandler):
    routes: dict = {}
    requests: list = []

    def log_message(self, *_args):  # noqa: D401 - 静默测试服务器
        return

    def do_GET(self):  # noqa: N802 - http.server API
        cls = type(self)
        cls.requests.append((self.path, dict(self.headers)))
        route = cls.routes.get(self.path)
        if route is None:
            self.send_response(404)
            self.end_headers()
            return
        if route.get("fail_first"):
            route["fail_first"] -= 1
            self.send_response(500)
            self.end_headers()
            return
        data = route["data"]
        range_header = self.headers.get("Range")
        if range_header and route.get("support_range", True):
            start = int(range_header.split("=")[1].split("-")[0])
            body = data[start:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        else:
            body = data
            self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def http_server():
    _Handler.routes = {}
    _Handler.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        yield base, _Handler
    finally:
        server.shutdown()
        server.server_close()


def _make_zip(extra_files=None, manifest_payload=None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("runtime/python.exe", b"fake-python")
        zf.writestr("server.py", b"print('ok')")
        zf.writestr("models/demo.bin", b"model-bytes")
        if manifest_payload is not None:
            zf.writestr("manifest.json", json.dumps(manifest_payload, ensure_ascii=False))
        for name, data in (extra_files or {}).items():
            zf.writestr(name, data)
    return buffer.getvalue()


def _manifest_doc(*, url="", sha="", size=0, version="1.0.0", pack_id="asr-demo",
                  kind="asr", published=True, extra_requires=None):
    requires = {"disk_mb": 1}
    if extra_requires is not None:
        requires = extra_requires
    return {
        "schema": 1,
        "id": pack_id,
        "kind": kind,
        "version": version,
        "title": "示例本地语音包",
        "description": "测试用",
        "core": {"min": "0.1.0", "max": "0.2.0"},
        "python": {"min": "3.12", "max": "3.12", "abi": "cp312-win_amd64"},
        "platform": "win-x64",
        "archive": {"name": f"{pack_id}-{version}-win-x64.zip", "size": size,
                    "sha256": sha, "urls": [url] if url else [], "published": published},
        "license": {"name": "MIT", "url": "https://example.com/license", "accept_required": True},
        "install": {"dir": pack_id, "entry": "runtime/python.exe",
                    "args": ["server.py", "--host", "{host}", "--port", "{port}"]},
        "models": [],
        "requires": requires,
        "resume": True,
        "rollback": {"keep_previous": True},
    }


def _publish(base, handler, archive_bytes, *, path="/demo.zip", manifest_doc=None, **route_kw):
    digest = hashlib.sha256(archive_bytes).hexdigest()
    handler.routes[path] = {"data": archive_bytes, **route_kw}
    doc = manifest_doc or _manifest_doc()
    doc["archive"].update({
        "name": Path(path).name,
        "size": len(archive_bytes),
        "sha256": digest,
        "urls": [base + path],
        "published": True,
    })
    return parse_manifest(doc)


def _manager(tmp_path, **kwargs):
    defaults = dict(core_version="0.1.0", python_version="3.12.10",
                    python_abi="cp312-win_amd64", platform_tag="win-x64",
                    disk_probe=lambda: 100 * 1024 ** 3)
    defaults.update(kwargs)
    return ServicePackManager(tmp_path / "packs", **defaults)


# ------------------------------------------------------------------ 预检 & 确认闸门


def test_precheck_reports_gpu_and_disk_violations(tmp_path):
    manager = _manager(tmp_path, disk_probe=lambda: 10 * 1024 * 1024)
    manifest = parse_manifest(_manifest_doc(
        published=False, extra_requires={"gpu": {"vendor": "nvidia", "min_total_mb": 8192},
                                         "disk_mb": 5000}))
    issues = manager.precheck(manifest, gpu={"name": "Intel UHD", "total_mb": 1024})
    codes = {item["code"] for item in issues}
    assert "gpu" in codes and "disk" in codes


def test_install_requires_consent_before_network(tmp_path, http_server):
    base, handler = http_server
    archive = _make_zip()
    manifest = _publish(base, handler, archive)
    manager = _manager(tmp_path)
    with pytest.raises(PackError) as excinfo:
        manager.install_pack(manifest, consent=False)
    assert excinfo.value.code == "consent_required"
    assert handler.requests == []
    assert manager.status("asr-demo")["state"] == "not_installed"


def test_install_unpublished_pack_reports_not_published(tmp_path, http_server):
    manager = _manager(tmp_path)
    manifest = parse_manifest(_manifest_doc(published=False))
    with pytest.raises(PackError) as excinfo:
        manager.install_pack(manifest, consent=True)
    assert excinfo.value.code == "not_published"
    assert "尚未发布" in str(excinfo.value)


def test_install_requirements_failure_blocks_before_network(tmp_path, http_server):
    base, handler = http_server
    archive = _make_zip()
    manifest = _publish(base, handler, archive, manifest_doc=_manifest_doc(
        extra_requires={"gpu": {"vendor": "nvidia", "min_total_mb": 8192}}))
    manager = _manager(tmp_path)
    with pytest.raises(PackError) as excinfo:
        manager.install_pack(manifest, consent=True, gpu={"name": "Intel UHD", "total_mb": 512})
    assert excinfo.value.code == "requirements"
    assert handler.requests == []


# ------------------------------------------------------------------ 下载 / 续传 / 校验 / 镜像


def test_install_downloads_verifies_and_installs(tmp_path, http_server):
    base, handler = http_server
    archive = _make_zip()
    manifest = _publish(base, handler, archive)
    events = []
    manager = _manager(tmp_path)
    status = manager.install_pack(manifest, consent=True, progress=events.append)

    assert status["state"] == "installed"
    assert status["installed"] is True
    assert status["version"] == "1.0.0"
    pack_dir = Path(status["dir"])
    assert (pack_dir / "server.py").is_file()
    assert (pack_dir / "runtime" / "python.exe").is_file()
    assert manager.runtime_python("asr-demo") == str(pack_dir / "runtime" / "python.exe")
    assert manager.status("asr-demo")["state"] == "installed"
    # 进度包含下载 → 校验 → 安装 → 完成
    stages = [event["stage"] for event in events]
    assert "downloading" in stages and "verifying" in stages
    assert "installing" in stages and stages[-1] == "installed"
    assert events[-1]["fraction"] == 1.0
    # 再次查询索引版本一致；不同版本号报告 update_available
    newer = parse_manifest(_manifest_doc(published=False, version="2.0.0"))
    assert manager.status("asr-demo", manifest=newer)["state"] == "update_available"


def test_download_resumes_partial_file_with_range(tmp_path, http_server):
    base, handler = http_server
    archive = _make_zip()
    manifest = _publish(base, handler, archive, path="/resume.zip")
    manager = _manager(tmp_path)
    downloads = manager.downloads_dir
    downloads.mkdir(parents=True, exist_ok=True)
    part = downloads / (manifest.archive.name + ".part")
    half = len(archive) // 2
    part.write_bytes(archive[:half])
    (downloads / (manifest.archive.name + ".part.json")).write_text(
        json.dumps({"url": manifest.archive.urls[0], "size": len(archive)}), encoding="utf-8")

    status = manager.install_pack(manifest, consent=True)
    assert status["state"] == "installed"
    ranges = [headers.get("Range") for path, headers in handler.requests if path == "/resume.zip"]
    assert any(value == f"bytes={half}-" for value in ranges)
    assert (Path(status["dir"]) / "server.py").is_file()


def test_download_falls_back_to_second_mirror(tmp_path, http_server):
    base, handler = http_server
    archive = _make_zip()
    manifest = _publish(base, handler, archive, path="/mirror.zip")
    doc = json.loads(json.dumps(manifest.raw))
    doc["archive"]["urls"] = [base + "/missing.zip", base + "/mirror.zip"]
    manifest = parse_manifest(doc)
    manager = _manager(tmp_path)
    status = manager.install_pack(manifest, consent=True)
    assert status["state"] == "installed"
    paths = [path for path, _headers in handler.requests]
    assert "/missing.zip" in paths and "/mirror.zip" in paths


def test_checksum_mismatch_rejects_and_cleans_partial(tmp_path, http_server):
    base, handler = http_server
    archive = _make_zip()
    manifest = _publish(base, handler, archive, path="/bad.zip")
    doc = json.loads(json.dumps(manifest.raw))
    doc["archive"]["sha256"] = "0" * 64
    manifest = parse_manifest(doc)
    manager = _manager(tmp_path)
    with pytest.raises(PackError) as excinfo:
        manager.install_pack(manifest, consent=True)
    assert excinfo.value.code == "checksum"
    assert "校验失败" in str(excinfo.value)
    part = manager.downloads_dir / (manifest.archive.name + ".part")
    assert not part.exists()
    assert not (manager.packs_dir / "asr-demo").exists()
    assert manager.status("asr-demo")["state"] == "error"


def test_cancel_during_download_keeps_part_for_resume(tmp_path, http_server):
    base, handler = http_server
    archive = _make_zip()
    manifest = _publish(base, handler, archive, path="/cancel.zip")
    manager = _manager(tmp_path, chunk_size=64)
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(PackCancelled):
        manager.install_pack(manifest, consent=True, cancel=cancel)
    assert not (manager.packs_dir / "asr-demo").exists()
    assert manager.status("asr-demo")["state"] == "not_installed"
    # 取消后再装（重新确认）正常完成
    status = manager.install_pack(manifest, consent=True)
    assert status["state"] == "installed"


# ------------------------------------------------------------------ 安全 / 回滚


def test_zip_slip_archive_is_rejected(tmp_path):
    bad = _make_zip(extra_files={"../evil.txt": b"oops"})
    archive_path = tmp_path / "bad.rvcpack.zip"
    archive_path.write_bytes(bad)
    manifest = parse_manifest(_manifest_doc(published=False, pack_id="asr-bad", kind="asr"))
    manager = _manager(tmp_path)
    with pytest.raises(PackError) as excinfo:
        manager.install_pack(manifest, consent=True, archive_path=archive_path)
    assert excinfo.value.code == "invalid_archive"
    assert not (tmp_path / "evil.txt").exists()
    assert not (manager.packs_dir / "asr-bad").exists()
    assert manager.status("asr-bad")["state"] == "error"


def test_health_check_failure_rolls_back_to_previous_version(tmp_path, http_server):
    base, handler = http_server
    archive_v1 = _make_zip()
    manifest_v1 = _publish(base, handler, archive_v1, path="/v1.zip")
    manager = _manager(tmp_path)
    status = manager.install_pack(manifest_v1, consent=True)
    pack_dir = Path(status["dir"])
    (pack_dir / "old-marker.txt").write_text("v1", encoding="utf-8")

    archive_v2 = _make_zip(extra_files={"new.txt": b"v2"})
    manifest_v2 = _publish(base, handler, archive_v2, path="/v2.zip",
                           manifest_doc=_manifest_doc(version="2.0.0"))
    with pytest.raises(PackError) as excinfo:
        manager.install_pack(manifest_v2, consent=True,
                             health_check=lambda _dir: (_ for _ in ()).throw(RuntimeError("冒烟失败")))
    assert excinfo.value.code == "health_failed"
    assert (pack_dir / "old-marker.txt").read_text(encoding="utf-8") == "v1"
    assert not (pack_dir / "new.txt").exists()
    assert manager.status("asr-demo")["state"] == "error"
    assert "冒烟失败" in manager.status("asr-demo")["reason"]


def test_update_installs_and_keeps_previous_backup(tmp_path, http_server):
    base, handler = http_server
    manager = _manager(tmp_path)
    manifest_v1 = _publish(base, handler, _make_zip(), path="/v1.zip")
    manager.install_pack(manifest_v1, consent=True)
    manifest_v2 = _publish(base, handler, _make_zip(extra_files={"v2.txt": b"2"}),
                           path="/v2.zip", manifest_doc=_manifest_doc(version="2.0.0"))
    status = manager.install_pack(manifest_v2, consent=True)
    assert status["version"] == "2.0.0"
    assert (Path(status["dir"]) / "v2.txt").is_file()
    backup = manager.packs_dir / "asr-demo.backup-1.0.0"
    assert backup.is_dir()
    assert (backup / "server.py").is_file()


# ------------------------------------------------------------------ 卸载 / 离线导入


def test_uninstall_keeps_models_and_reinstall_restores_them(tmp_path, http_server):
    base, handler = http_server
    manifest = _publish(base, handler, _make_zip())
    manager = _manager(tmp_path)
    status = manager.install_pack(manifest, consent=True)
    pack_dir = Path(status["dir"])
    (pack_dir / "models" / "custom.bin").write_bytes(b"user-model")
    stopped = []
    result = manager.uninstall_pack("asr-demo", keep_models=True, stop_service=lambda: stopped.append(1))
    assert result["state"] == "not_installed"
    assert stopped == [1]
    assert not pack_dir.exists()
    assert (manager.kept_models_root / "asr-demo" / "models" / "custom.bin").is_file()
    assert manager.status("asr-demo")["state"] == "not_installed"
    # 重装时把保留的模型合并回去
    status2 = manager.install_pack(manifest, consent=True)
    assert (Path(status2["dir"]) / "models" / "custom.bin").read_bytes() == b"user-model"


def test_uninstall_without_keep_models_deletes_them(tmp_path, http_server):
    base, handler = http_server
    manager = _manager(tmp_path)
    status = manager.install_pack(_publish(base, handler, _make_zip()), consent=True)
    (Path(status["dir"]) / "models" / "custom.bin").write_bytes(b"x")
    manager.uninstall_pack("asr-demo", keep_models=False)
    assert not (manager.kept_models_root / "asr-demo").exists()
    assert manager.status("asr-demo")["state"] == "not_installed"


def test_offline_import_from_rvcpack_zip(tmp_path):
    manifest_doc = _manifest_doc(published=False, pack_id="asr-offline")
    manifest_doc["archive"]["urls"] = []
    archive = _make_zip(manifest_payload=manifest_doc)
    archive_path = tmp_path / "asr-offline-1.0.0.rvcpack.zip"
    archive_path.write_bytes(archive)
    manager = _manager(tmp_path)
    status = manager.import_archive(archive_path)
    assert status["state"] == "installed"
    assert status["pack_id"] == "asr-offline"
    assert (Path(status["dir"]) / "manifest.json").is_file()
    assert manager.runtime_python("asr-offline") == str(Path(status["dir"]) / "runtime" / "python.exe")


def test_offline_import_rejects_missing_or_invalid_manifest(tmp_path):
    manager = _manager(tmp_path)
    archive_path = tmp_path / "no-manifest.zip"
    archive_path.write_bytes(_make_zip())
    with pytest.raises(PackError) as excinfo:
        manager.import_archive(archive_path)
    assert excinfo.value.code == "invalid_archive"
    missing = tmp_path / "missing.zip"
    with pytest.raises(PackError) as excinfo2:
        manager.import_archive(missing)
    assert excinfo2.value.code == "archive_missing"


def test_status_never_raises_on_corrupt_registry(tmp_path):
    manager = _manager(tmp_path)
    manager.packs_dir.mkdir(parents=True, exist_ok=True)
    manager.registry_path.write_text("{broken", encoding="utf-8")
    status = manager.status("asr-demo")
    assert status["state"] == "not_installed"
    assert manager.installed_version("asr-demo") == ""
