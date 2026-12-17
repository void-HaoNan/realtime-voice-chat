# -*- coding: utf-8 -*-
"""一键安装（cli_install）+ 账号管理/状态友好化（bit / douyinLive / 弹窗）。

测试边界全部替身：下载器、spawner、子进程 runner、HTTP runner、时钟、文件系统
（tmp_path 隔离 LOCALAPPDATA/APPDATA）；**不做任何真实下载/安装**。
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import threading
import time
import zipfile
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from realtime_voice_chat import cli_install  # noqa: E402
from realtime_voice_chat import danmaku_login as dl_login  # noqa: E402
from realtime_voice_chat import douyinlive_service as dl_live  # noqa: E402

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


# ---------------------------------------------------------------- 通用替身

def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buf.getvalue()


class FakeDownloader:
    """URL → bytes/异常；有 on_progress 时按两段回报字节进度。"""

    def __init__(self, routes: dict):
        self.routes = dict(routes)
        self.calls: list[str] = []

    def __call__(self, url, timeout=None, on_progress=None):
        self.calls.append(str(url))
        value = self.routes.get(url)
        if value is None:
            raise OSError(f"HTTP 404: {url}")
        if isinstance(value, Exception):
            raise value
        data = bytes(value)
        if on_progress is not None:
            on_progress(max(1, len(data) // 2), len(data))
            on_progress(len(data), len(data))
        return data


class FakeSecrets:
    def __init__(self, values=None):
        self.values = dict(values or {})
        self.cleared: list[str] = []
        self.set_calls: list[tuple[str, str]] = []

    def get(self, ref):
        return self.values.get(ref, "")

    def set(self, ref, value):
        self.set_calls.append((ref, value))
        self.values[ref] = value
        return True

    def clear(self, ref):
        self.cleared.append(ref)
        self.values.pop(ref, None)


def _env(tmp_path):
    return {
        "LOCALAPPDATA": str(tmp_path / "localappdata"),
        "APPDATA": str(tmp_path / "appdata"),
        "USERPROFILE": str(tmp_path / "home"),
    }


@pytest.fixture(autouse=True)
def _clean_install_state():
    cli_install.reset_state()
    yield
    cli_install.reset_state()


def _bit_package(tmp_path, *, tamper_digest=False):
    zip_bytes = _make_zip({"bit.exe": b"MZ-bit", "skills/readme.txt": b"hi"})
    digest = hashlib.sha256(zip_bytes).hexdigest()
    if tamper_digest:
        digest = "0" * 64
    name = cli_install._spec("bit").zip_filename
    routes = {
        cli_install.zip_url("bit"): zip_bytes,
        cli_install.checksum_urls("bit")[0]: f"{digest}  {name}\n".encode(),
    }
    return zip_bytes, digest, routes


def _douyinlive_package():
    zip_bytes = _make_zip({
        "douyinLive-v2.4.1-c79f2ee64603-windows-amd64/douyinLive.exe": b"MZ-dl",
        "douyinLive-v2.4.1-c79f2ee64603-windows-amd64/sign/README.md": b"sign",
    })
    digest = hashlib.sha256(zip_bytes).hexdigest()
    filename = cli_install._spec("douyinLive").zip_filename
    routes = {
        cli_install.zip_url("douyinLive"): zip_bytes,
        cli_install.checksum_urls("douyinLive")[0]:
            f"{digest}  {filename}\n".encode(),
    }
    return zip_bytes, digest, routes


# ================================================================ cli_install

def test_pinned_versions_and_private_controlled_root(tmp_path):
    env = _env(tmp_path)
    assert cli_install.PINNED_VERSIONS == {"bit": "1.0.4", "douyinLive": "v2.4.1"}
    assert cli_install.cli_root(env=env) == str(
        tmp_path / "localappdata" / "dsh-pet-standalone" / "cli")
    assert cli_install.managed_exe("bit", env=env) == str(
        tmp_path / "localappdata" / "dsh-pet-standalone" / "cli" / "bit" / "bit.exe")
    assert cli_install.managed_exe("douyinLive", env=env) == str(
        tmp_path / "localappdata" / "dsh-pet-standalone" / "cli"
        / "douyinLive" / "douyinLive.exe")
    # 下载顺序含 GitHub 直连 + ghproxy 回退
    assert len(cli_install.download_urls("bit")) == 2
    assert cli_install.download_urls("douyinLive")[1].startswith("https://ghproxy.net/")


def test_install_bit_success_state_machine_progress_and_files(tmp_path):
    env = _env(tmp_path)
    zip_bytes, digest, routes = _bit_package(tmp_path)
    downloader = FakeDownloader(routes)
    events: list[tuple] = []
    result = cli_install.install_bit(
        progress=lambda state, downloaded, total: events.append((state, downloaded, total)),
        downloader=downloader, env=env)
    assert result["state"] == "done"
    assert result["version"] == "1.0.4"
    assert result["downloaded_bytes"] == len(zip_bytes)
    assert result["total_bytes"] == len(zip_bytes)
    assert result["error"] == ""
    assert "已安装" in result["hint"]
    states = [item[0] for item in events]
    assert "downloading" in states and "installing" in states and states[-1] == "done"
    assert states.index("downloading") < states.index("installing") < states.index("done")
    assert any(item[1] > 0 for item in events if item[0] == "downloading")
    exe = cli_install.managed_exe("bit", env=env)
    assert os.path.isfile(exe)
    assert open(exe, "rb").read() == b"MZ-bit"
    assert os.path.isfile(os.path.join(os.path.dirname(exe), "skills", "readme.txt"))
    assert cli_install.managed_version("bit", env=env) == "1.0.4"
    assert cli_install.progress("bit")["state"] == "done"
    # 已对齐版本再次安装：直接 done，不再下载
    downloader2 = FakeDownloader({})
    again = cli_install.install_bit(downloader=downloader2, env=env)
    assert again["state"] == "done"
    assert downloader2.calls == []
    # 不写提取台目录
    assert not (tmp_path / "localappdata" / "AIVideoStudio").exists()


def test_install_douyinlive_success_extracts_nested_release(tmp_path):
    env = _env(tmp_path)
    zip_bytes, _digest, routes = _douyinlive_package()
    result = cli_install.install_douyinlive(
        downloader=FakeDownloader(routes), env=env)
    assert result["state"] == "done"
    assert result["version"] == "v2.4.1"
    root = cli_install.managed_root("douyinLive", env=env)
    assert os.path.isfile(os.path.join(root, "douyinLive.exe"))
    assert os.path.isfile(os.path.join(root, "sign", "README.md"))
    assert cli_install.managed_version("douyinLive", env=env) == "v2.4.1"


def test_install_falls_back_to_mirror_and_second_checksum_source(tmp_path):
    env = _env(tmp_path)
    zip_bytes, digest, _routes = _douyinlive_package()
    urls = cli_install.download_urls("douyinLive")
    checksum_urls = cli_install._spec("douyinLive").checksum
    filename = cli_install._spec("douyinLive").zip_filename
    routes = {
        urls[0]: OSError("connection reset"),
        urls[1]: zip_bytes,
        cli_install.GH_PROXY_PREFIX + checksum_urls[0][0]: OSError("blocked"),
        cli_install.checksum_urls("douyinLive")[1]:
            json.dumps({"assets": [{"name": filename,
                                    "digest": "sha256:" + digest}]}).encode(),
    }
    downloader = FakeDownloader(routes)
    result = cli_install.install_douyinlive(downloader=downloader, env=env)
    assert result["state"] == "done", result
    assert urls[0] in downloader.calls and urls[1] in downloader.calls
    assert cli_install.checksum_urls("douyinLive")[1] in downloader.calls


def test_checksum_sources_never_use_ghproxy_mirror(tmp_path):
    env = _env(tmp_path)
    for key in cli_install.PLATFORMS:
        for url, _kind in cli_install._checksum_attempts(key):
            assert not url.startswith(cli_install.GH_PROXY_PREFIX)
    zip_bytes, digest, _routes = _douyinlive_package()
    filename = cli_install._spec("douyinLive").zip_filename
    urls = cli_install.download_urls("douyinLive")
    checksum_urls = cli_install.checksum_urls("douyinLive")
    mirror_checksum = cli_install.GH_PROXY_PREFIX + checksum_urls[0]
    routes = {
        urls[0]: zip_bytes,
        mirror_checksum: f"{digest}  {filename}\n".encode(),
    }
    downloader = FakeDownloader(routes)
    result = cli_install.install_douyinlive(downloader=downloader, env=env)
    assert result["state"] == "error"
    assert "校验" in result["error"]
    assert mirror_checksum not in downloader.calls


@pytest.mark.parametrize("name", [
    "a/../b", "../evil", "C:/evil", "C:evil", "a/b:c", "a/C:/b",
    "a/..hidden", "a\\..\\b", "/abs", "\\\\server\\share\\x",
])
def test_safe_member_path_rejects_unsafe_segments(name):
    assert cli_install._safe_member_path(name) == ""


@pytest.mark.parametrize("name,expected", [
    ("bit.exe", "bit.exe"),
    ("a/./b.txt", "a/b.txt"),
    ("dir/sub/file.bin", "dir/sub/file.bin"),
])
def test_safe_member_path_accepts_normal_members(name, expected):
    assert cli_install._safe_member_path(name) == expected


def test_path_within_target_blocks_escape(tmp_path):
    target = tmp_path / "staging"
    target.mkdir()
    assert cli_install._path_within_target(str(target), str(target / "a" / "b")) is True
    assert cli_install._path_within_target(str(target), str(tmp_path / "evil")) is False
    assert cli_install._path_within_target(
        str(target), os.path.join(str(target), "..", "evil")) is False
    assert cli_install._path_within_target(
        str(target), str(target) + "-sibling/x") is False


def test_extract_rechecks_destination_against_target(tmp_path, monkeypatch):
    real = cli_install._safe_member_path

    def leaky(name):
        if name == "evil.txt":
            return "../evil.txt"
        return real(name)

    monkeypatch.setattr(cli_install, "_safe_member_path", leaky)
    zip_bytes = _make_zip({"bit.exe": b"MZ-bit", "evil.txt": b"evil"})
    target = tmp_path / "stage"
    target.mkdir()
    with pytest.raises(cli_install.InstallError):
        cli_install._extract("bit", zip_bytes, str(target))
    assert not (tmp_path / "evil.txt").exists()


def test_install_skips_zip_slip_members(tmp_path):
    env = _env(tmp_path)
    zip_bytes = _make_zip({
        "bit.exe": b"MZ-bit",
        "../escape.txt": b"evil",
        "skills/../../escape2.txt": b"evil",
    })
    digest = hashlib.sha256(zip_bytes).hexdigest()
    name = cli_install._spec("bit").zip_filename
    routes = {
        cli_install.zip_url("bit"): zip_bytes,
        cli_install.checksum_urls("bit")[0]: f"{digest}  {name}\n".encode(),
    }
    result = cli_install.install_bit(downloader=FakeDownloader(routes), env=env)
    assert result["state"] == "done"
    root = Path(cli_install.managed_root("bit", env=env))
    assert (root / "bit.exe").is_file()
    assert not (root.parent / "escape.txt").exists()
    assert not (root.parent.parent / "escape2.txt").exists()


def test_record_managed_retries_transient_replace_errors(tmp_path, monkeypatch):
    env = _env(tmp_path)
    _zip_bytes, _digest, routes = _bit_package(tmp_path)
    real_replace = os.replace
    attempts = {"count": 0}

    def flaky(src, dst):
        if str(dst).endswith(cli_install.MANIFEST_FILENAME):
            attempts["count"] += 1
            if attempts["count"] <= 2:
                raise PermissionError("sharing violation")
        return real_replace(src, dst)

    monkeypatch.setattr(cli_install.os, "replace", flaky)
    result = cli_install.install_bit(downloader=FakeDownloader(routes), env=env)
    assert result["state"] == "done", result
    assert attempts["count"] == 3
    assert cli_install.managed_version("bit", env=env) == "1.0.4"


def test_install_checksum_mismatch_is_chinese_error_and_preserves_old_copy(tmp_path):
    env = _env(tmp_path)
    zip_bytes, _digest, routes = _bit_package(tmp_path)
    first = cli_install.install_bit(downloader=FakeDownloader(routes), env=env)
    assert first["state"] == "done"
    exe = Path(cli_install.managed_exe("bit", env=env))
    # 让旧副本不再是「已对齐版本」，这样下一次会真正进入下载/校验流程
    exe.write_bytes(b"OLD-bit")
    os.remove(cli_install._manifest_path(env=env))
    # 篡改校验和 → 失败关闭；旧副本保持原样，状态进 error
    _zip2, _digest2, bad_routes = _bit_package(tmp_path, tamper_digest=True)
    cli_install.reset_state()
    events = []
    result = cli_install.install_bit(
        progress=lambda s, d, t: events.append(s),
        downloader=FakeDownloader(bad_routes), env=env)
    assert result["state"] == "error"
    assert "校验失败" in result["error"]
    assert result["hint"] and "重试" in result["hint"]
    assert "expected=" in result["detail"] and "actual=" in result["detail"]
    assert events[-1] == "error"
    assert open(exe, "rb").read() == b"OLD-bit"


def test_install_missing_checksum_fails_closed(tmp_path):
    env = _env(tmp_path)
    zip_bytes, _digest, routes = _bit_package(tmp_path)
    routes = {cli_install.zip_url("bit"): zip_bytes}
    result = cli_install.install_bit(downloader=FakeDownloader(routes), env=env)
    assert result["state"] == "error"
    assert "校验" in result["error"]
    assert result["hint"]
    assert not os.path.exists(cli_install.managed_exe("bit", env=env))


def test_install_download_failure_all_sources_reports_hint_not_exception(tmp_path):
    env = _env(tmp_path)
    routes = {
        cli_install.download_urls("bit")[0]: OSError("timeout"),
        cli_install.download_urls("bit")[1]: b"<html>502</html>",
    }
    result = cli_install.install_bit(downloader=FakeDownloader(routes), env=env)
    assert result["state"] == "error"
    assert "下载失败" in result["error"]
    assert result["hint"] and ("网络" in result["hint"] or "代理" in result["hint"])
    assert "timeout" in result["detail"]


def test_install_spawner_verify_failure_keeps_old_copy_and_maps_error(tmp_path):
    env = _env(tmp_path)
    zip_bytes, _digest, routes = _bit_package(tmp_path)
    ok = cli_install.install_bit(
        spawner=lambda argv, timeout=None: (0, "bit 1.0.4", ""),
        downloader=FakeDownloader(routes), env=env)
    assert ok["state"] == "done"
    exe = Path(cli_install.managed_exe("bit", env=env))
    exe.write_bytes(b"OLD-bit")
    os.remove(cli_install._manifest_path(env=env))
    cli_install.reset_state()
    bad = cli_install.install_bit(
        spawner=lambda argv, timeout=None: (1, "", "access denied"),
        downloader=FakeDownloader(routes), env=env)
    assert bad["state"] == "error"
    assert "无法运行" in bad["error"]
    assert "杀毒" in bad["hint"]
    assert "access denied" in bad["detail"]
    assert open(exe, "rb").read() == b"OLD-bit", "自检失败时旧副本保持原样"


def test_install_busy_returns_busy_for_same_platform(tmp_path):
    env = _env(tmp_path)
    zip_bytes, digest, routes = _bit_package(tmp_path)
    zip_url = cli_install.zip_url("bit")
    started = threading.Event()
    release = threading.Event()

    def slow(url, timeout=None, on_progress=None):
        if url == zip_url:
            started.set()
            release.wait(5.0)
            return zip_bytes
        return routes[url]

    holder: dict = {}

    def run_first():
        holder["result"] = cli_install.install_bit(downloader=slow, env=env)

    thread = threading.Thread(target=run_first)
    thread.start()
    assert started.wait(3.0)
    busy = cli_install.install_bit(downloader=slow, env=env)
    assert busy["state"] == "busy"
    assert busy["hint"]
    assert busy["version"] == "1.0.4"
    release.set()
    thread.join(5.0)
    assert holder["result"]["state"] == "done"
    assert cli_install.progress("bit")["state"] == "done"


def test_install_unexpected_exception_is_mapped_without_raw_message(tmp_path, monkeypatch):
    env = _env(tmp_path)

    def boom(*_args, **_kwargs):
        raise RuntimeError("kaboom-secret-trace")

    monkeypatch.setattr(cli_install, "_download", boom)
    result = cli_install.install_bit(env=env)
    assert result["state"] == "error"
    assert "kaboom-secret-trace" not in result["error"]
    assert "kaboom-secret-trace" not in result["hint"]
    assert "RuntimeError" in result["detail"]


def test_error_mapping_table_covers_required_codes():
    required = {
        "not_installed", "not_logged_in", "service_not_running",
        "network", "checksum", "download_failed", "busy", "verify_failed",
        "install_failed", "login_failed",
    }
    assert required <= set(cli_install.ERROR_MESSAGES)
    for code in required:
        error, hint = cli_install.ERROR_MESSAGES[code]
        assert error and hint, code
        info = cli_install.error_text(code, detail="Traceback: boom")
        assert info["error"] == error and info["hint"] == hint
        assert "Traceback" not in info["error"]
        assert info["detail"] == "Traceback: boom"
    fallback = cli_install.error_text("unknown-code", detail="x")
    assert fallback["error"] == cli_install.ERROR_MESSAGES["internal"][0]


# ================================================================ resolve 序

def test_resolve_bit_cli_private_before_extraction_and_path(tmp_path):
    env = _env(tmp_path)
    which_path = str(tmp_path / "path-bit.exe")
    private = tmp_path / "localappdata" / "dsh-pet-standalone" / "cli" / "bit" / "bit.exe"
    extraction = tmp_path / "localappdata" / "AIVideoStudio" / "external-cli" / "bit" / "bit.exe"
    extraction.parent.mkdir(parents=True)
    extraction.write_bytes(b"")
    assert dl_login.resolve_bit_cli("", env=env, which=lambda _n: which_path) == str(extraction)
    private.parent.mkdir(parents=True)
    private.write_bytes(b"")
    assert dl_login.resolve_bit_cli("", env=env, which=lambda _n: which_path) == str(private)
    override = str(tmp_path / "override.exe")
    assert dl_login.resolve_bit_cli(override, env=env, which=lambda _n: which_path) == override


def test_resolve_douyinlive_private_before_default_and_path(tmp_path):
    env = _env(tmp_path)
    default_dir = tmp_path / "default"
    default_dir.mkdir()
    (default_dir / dl_live._exe_name()).write_bytes(b"")
    private = (tmp_path / "localappdata" / "dsh-pet-standalone" / "cli"
               / "douyinLive" / dl_live._exe_name())
    private.parent.mkdir(parents=True)
    private.write_bytes(b"")
    assert dl_live.resolve_douyinlive_exe(
        "", default_dir=str(default_dir), which=lambda _n: "path-exe",
        env=env) == str(private)
    override = tmp_path / "custom" / dl_live._exe_name()
    override.parent.mkdir(parents=True)
    override.write_bytes(b"")
    assert dl_live.resolve_douyinlive_exe(
        str(override.parent), default_dir=str(default_dir),
        which=lambda _n: "path-exe", env=env) == str(override)
    private.unlink()
    assert dl_live.resolve_douyinlive_exe(
        "", default_dir=str(default_dir), which=lambda _n: "path-exe",
        env=env) == str(default_dir / dl_live._exe_name())


# ================================================================ bit status / 账号

class FakeRunner:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[list[str]] = []

    def __call__(self, argv, timeout=None):
        self.calls.append([str(a) for a in argv])
        if len(self.responses) > 1:
            return self.responses.pop(0)
        return self.responses[0]


def _status_json(payload):
    return (0, json.dumps(payload, ensure_ascii=False), "")


def _bit_manager(tmp_path, **kwargs):
    env = kwargs.pop("env", None) or _env(tmp_path)
    kwargs.setdefault("bit_cli", str(tmp_path / "bit.exe"))
    return dl_login.DanmakuLoginManager(env=env, **kwargs)


def test_bit_status_contract_fields_and_uname_from_raw(tmp_path):
    payload = {
        "is_login": True,
        "uid": "42",
        "raw": {"code": 0, "data": {"isLogin": True, "mid": 42, "uname": "阿B"}},
    }
    manager = _bit_manager(tmp_path, runner=FakeRunner([_status_json(payload)]))
    st = manager.status()
    assert {"installed", "logged_in", "uid", "uname", "version", "cli", "error", "hint"} <= set(st)
    assert st["installed"] is True
    assert st["logged_in"] is True
    assert st["uid"] == "42"
    assert st["uname"] == "阿B"
    assert st["error"] == ""
    assert st["hint"] == ""


def test_bit_status_version_reads_private_manifest(tmp_path):
    env = _env(tmp_path)
    zip_bytes, _digest, routes = _bit_package(tmp_path)
    assert cli_install.install_bit(downloader=FakeDownloader(routes), env=env)["state"] == "done"
    runner = FakeRunner([_status_json({"is_login": False})])
    manager = dl_login.DanmakuLoginManager(bit_cli="", env=env, runner=runner,
                                           which=lambda _n: None)
    st = manager.status()
    assert st["cli"] == cli_install.managed_exe("bit", env=env)
    assert st["version"] == "1.0.4"
    assert st["logged_in"] is False
    assert st["error"] == ""
    assert st["hint"] and "扫码登录" in st["hint"]


def test_bit_status_version_reads_extraction_manifest(tmp_path):
    env = _env(tmp_path)
    base = tmp_path / "localappdata" / "AIVideoStudio" / "external-cli"
    exe = base / "bit" / "bit.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    (base / "managed.json").write_text(json.dumps({"bili": {"version": "1.0.4"}}),
                                       encoding="utf-8")
    manager = dl_login.DanmakuLoginManager(bit_cli="", env=env,
                                           runner=FakeRunner([_status_json({"is_login": True})]),
                                           which=lambda _n: None)
    st = manager.status()
    assert st["cli"] == str(exe)
    assert st["version"] == "1.0.4"


def test_bit_status_not_installed_and_failure_use_friendly_mapping(tmp_path):
    manager = dl_login.DanmakuLoginManager(bit_cli="", env=_env(tmp_path),
                                           runner=FakeRunner([_status_json({"is_login": True})]),
                                           which=lambda _n: None)
    st = manager.status()
    assert st["installed"] is False
    assert st["error"] == cli_install.ERROR_MESSAGES["not_installed"][0]
    assert st["hint"] == cli_install.ERROR_MESSAGES["not_installed"][1]

    def explode(argv, timeout=None):
        raise OSError("CreateProcess failed: 5")

    boom = _bit_manager(tmp_path, runner=explode)
    st2 = boom.status()
    assert st2["installed"] is True
    assert "OSError" not in st2["error"]
    assert "CreateProcess" not in st2["error"]
    assert st2["error"] == cli_install.ERROR_MESSAGES["status_failed"][0]
    assert st2["hint"] == cli_install.ERROR_MESSAGES["status_failed"][1]


def test_bit_status_garbage_output_error_is_friendly(tmp_path):
    manager = _bit_manager(tmp_path, runner=FakeRunner([(1, "Traceback: boom", "stderr")]))
    st = manager.status()
    assert st["logged_in"] is False
    assert st["error"] == cli_install.ERROR_MESSAGES["status_failed"][0]
    assert "Traceback" not in st["error"]
    assert st["hint"]


def test_bit_logout_only_clears_pet_keyring_never_calls_bit_logout(tmp_path):
    secrets = FakeSecrets({dl_login.DANMAKU_COOKIE_REF: "SESSDATA=S"})
    runner = FakeRunner([(0, "", "")])
    manager = _bit_manager(tmp_path, runner=runner, secrets=secrets)
    result = manager.logout()
    assert result["ok"] is True and result["cleared"] is True
    assert result["detail"] == "已退出桌宠侧登录，提取台登录态不受影响"
    assert result["message"] == result["detail"]
    assert dl_login.DANMAKU_COOKIE_REF in secrets.cleared
    assert secrets.get(dl_login.DANMAKU_COOKIE_REF) == ""
    assert runner.calls == [], "logout 绝不能调用 bit auth logout 子进程"


def test_bit_logout_without_secrets_reports_hint(tmp_path):
    manager = _bit_manager(tmp_path, runner=FakeRunner([(0, "", "")]))
    result = manager.logout()
    assert result["ok"] is False
    assert result["detail"] == "已退出桌宠侧登录，提取台登录态不受影响"
    assert result["hint"]


def test_bit_account_info_and_spawn_failure_mapping(tmp_path):
    secrets = FakeSecrets({dl_login.DANMAKU_COOKIE_REF: "SESSDATA=S"})
    runner = FakeRunner([_status_json({"is_login": True, "uid": "7", "uname": "小明"})])
    manager = _bit_manager(tmp_path, runner=runner, secrets=secrets)
    info = manager.account_info()
    assert info["logged_in"] is True
    assert info["uname"] == "小明"
    assert info["cookie_saved"] is True
    assert info["display"] == "小明"

    def bad_spawn(argv, **_kwargs):
        raise FileNotFoundError("no such file")

    failing = _bit_manager(tmp_path, runner=FakeRunner([_status_json({"is_login": False})]),
                           spawner=bad_spawn)
    result = failing.begin_qr()
    assert result["state"] == "error"
    assert "FileNotFoundError" not in result["detail"]
    assert "no such file" not in result["detail"]
    assert result["hint"] == cli_install.ERROR_MESSAGES["login_spawn_failed"][1]
    assert "FileNotFoundError" in result["tooltip"]


# ================================================================ douyinLive status / 账号

def _make_dl_manager(tmp_path, *, service_dir=None, probe=lambda: False, **kwargs):
    kwargs.setdefault("default_dir", str(tmp_path / "no-default"))
    kwargs.setdefault("which", lambda _n: None)
    kwargs.setdefault("status_path", str(tmp_path / "voice-douyinlive-service.json"))
    kwargs.setdefault("log", lambda _m: None)
    kwargs.setdefault("env", _env(tmp_path))
    return dl_live.DouyinLiveServiceManager(
        service_dir=str(service_dir or ""), probe=probe, **kwargs)


def test_douyinlive_status_contract_fields_running_external(tmp_path):
    exe_dir = tmp_path / "external"
    exe_dir.mkdir()
    (exe_dir / dl_live._exe_name()).write_bytes(b"")
    manager = _make_dl_manager(tmp_path, service_dir=exe_dir, probe=lambda: True)
    st = manager.status()
    assert {"installed", "running", "owned", "version", "error", "hint"} <= set(st)
    assert st["installed"] is True
    assert st["running"] is True
    assert st["owned"] is False
    assert st["error"] == ""
    assert st["hint"] == ""
    # 兼容旧字段
    assert st["state"] == "stopped"


def test_douyinlive_status_not_installed_and_not_running_mapping(tmp_path):
    missing = _make_dl_manager(tmp_path, probe=lambda: False)
    st = missing.status()
    assert st["installed"] is False and st["running"] is False
    assert st["error"] == cli_install.ERROR_MESSAGES["not_installed"][0]
    assert st["hint"] == cli_install.ERROR_MESSAGES["not_installed"][1]

    exe_dir = tmp_path / "installed"
    exe_dir.mkdir()
    (exe_dir / dl_live._exe_name()).write_bytes(b"")
    stopped = _make_dl_manager(tmp_path, service_dir=exe_dir, probe=lambda: False)
    st2 = stopped.status()
    assert st2["installed"] is True and st2["running"] is False
    assert st2["error"] == cli_install.ERROR_MESSAGES["service_not_running"][0]
    assert st2["hint"] == cli_install.ERROR_MESSAGES["service_not_running"][1]


def test_douyinlive_status_uses_health_probe_and_private_version(tmp_path):
    env = _env(tmp_path)
    _zip, _digest, routes = _douyinlive_package()
    assert cli_install.install_douyinlive(downloader=FakeDownloader(routes), env=env)["state"] == "done"
    alive = {"value": False}
    manager = dl_live.DouyinLiveServiceManager(
        url="http://127.0.0.1:1088", status_path="", log=lambda _m: None,
        probe=lambda: alive["value"], default_dir="", which=lambda _n: None, env=env)
    st = manager.status()
    assert st["installed"] is True
    assert st["running"] is False
    assert st["version"] == "v2.4.1"
    alive["value"] = True
    st2 = manager.status()
    assert st2["running"] is True
    assert st2["error"] == "" and st2["hint"] == ""


def test_douyinlive_status_failed_state_maps_to_friendly_error(tmp_path):
    manager = _make_dl_manager(tmp_path, probe=lambda: False)
    manager.ensure_running()
    st = manager.status()
    assert st["state"] == "failed"
    assert st["error"] == cli_install.ERROR_MESSAGES["service_failed"][0]
    assert st["hint"] == cli_install.ERROR_MESSAGES["service_failed"][1]
    assert st["detail"]


def test_douyinlive_logout_clears_account_id_without_touching_service(tmp_path):
    secrets = FakeSecrets({dl_live.DOUYIN_ACCOUNT_REF: "acc-123"})
    http_calls = []

    def http_runner(method, url, payload=None):
        http_calls.append((method, url))
        return 200, {"ok": True}

    manager = _make_dl_manager(
        tmp_path, probe=lambda: False, secrets=secrets, http_runner=http_runner)
    assert manager.account_id() == "acc-123"
    info = manager.account_info()
    assert info["logged_in"] is True
    assert info["account_id"] == "acc-123"
    assert info["display"] == "已登录"
    result = manager.logout()
    assert result["ok"] is True and result["cleared"] is True
    assert result["detail"] == "已退出桌宠侧登录，douyinLive 服务登录态不受影响"
    assert dl_live.DOUYIN_ACCOUNT_REF in secrets.cleared
    assert manager.account_id() == ""
    assert manager.account_info()["logged_in"] is False
    assert http_calls == []
    # 不停止/不接管外部服务
    assert manager.status()["owned"] is False


def test_douyinlive_logout_without_clear_or_set_does_not_report_success(tmp_path):
    class GetOnlySecrets:
        def get(self, ref):
            return "acc-123"

    manager = _make_dl_manager(
        tmp_path, probe=lambda: False, secrets=GetOnlySecrets())
    result = manager.logout()
    assert result["ok"] is False
    assert result["cleared"] is False
    assert result["hint"]

    class RefusingSecrets(GetOnlySecrets):
        def set(self, ref, value):
            return False

    refusing = _make_dl_manager(
        tmp_path, probe=lambda: False, secrets=RefusingSecrets())
    result2 = refusing.logout()
    assert result2["ok"] is False
    assert result2["cleared"] is False
    assert result2["hint"]


def test_douyinlive_session_can_restart_after_cancel(tmp_path):
    begin_states = [
        (202, {"ok": True, "data": {"login_id": "L-1", "status": "pending",
                                    "qr_data_url": "data:image/png;base64," +
                                    base64.b64encode(TINY_PNG).decode("ascii")}}),
        (202, {"ok": True, "data": {"login_id": "L-2", "status": "pending",
                                    "qr_data_url": "data:image/png;base64," +
                                    base64.b64encode(TINY_PNG).decode("ascii")}}),
    ]

    def runner(method, url, payload=None):
        return begin_states.pop(0)

    manager = _make_dl_manager(tmp_path, probe=lambda: True, http_runner=runner)
    session = dl_live.DouyinLoginSession(manager, ensure_ready=False, runner=runner)
    first = session.begin_qr()
    assert first["state"] == "pending"
    session.cancel()
    assert session.poll_once()["state"] == "expired"
    second = session.begin_qr()
    assert second["state"] == "pending"
    assert second["login_id"] == "L-2"


# ================================================================ 扫码弹窗

@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


class FakeClock:
    def __init__(self, start=0.0):
        self.now = float(start)

    def __call__(self):
        return self.now

    def advance(self, dt):
        self.now += float(dt)


class ScriptedLoginManager:
    """按脚本返回状态，记录 cancel/begin 次数；用于弹窗倒计时/过期/重试。"""

    def __init__(self, begin_script, poll_script=()):
        self.begin_script = list(begin_script)
        self.poll_script = list(poll_script)
        self.cancels = 0
        self.begins = 0
        self.cookie = ""

    def _next(self, seq, default):
        if seq:
            return dict(seq.pop(0))
        return dict(default)

    def begin_qr(self):
        self.begins += 1
        return self._next(self.begin_script,
                          {"state": "pending", "qr_png": TINY_PNG,
                           "expires_at": 0.0})

    def poll_once(self):
        return self._next(self.poll_script,
                          {"state": "pending", "qr_png": TINY_PNG,
                           "expires_at": 0.0})

    def cancel(self):
        self.cancels += 1

    def read_cookie_header(self):
        return self.cookie


def _wait_until(qapp, predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    qapp.processEvents()
    return predicate()


def test_login_dialog_loading_placeholder_and_countdown(qapp):
    from pet.voice_chat.danmaku_login_dialog import DanmakuLoginDialog

    clock = FakeClock(100.0)
    fake = ScriptedLoginManager([{
        "state": "pending", "qr_png": None, "expires_at": 180.0,
    }], poll_script=[
        {"state": "pending", "qr_png": TINY_PNG, "expires_at": 180.0},
    ])
    dialog = DanmakuLoginDialog(fake, poll_interval_s=0.05, clock=clock)
    assert dialog.status_label.text() == "正在获取二维码…"
    dialog.show()
    try:
        assert _wait_until(qapp, lambda: not dialog.qr_label.pixmap().isNull())
        assert "有效期剩余" in dialog.countdown_label.text()
        assert dialog.countdown_label.text() == "有效期剩余 01:20"
        clock.advance(10.0)
        dialog._tick_countdown()
        assert dialog.countdown_label.text() == "有效期剩余 01:10"
        assert not dialog.retry_btn.isVisible()
    finally:
        dialog.reject()
        dialog.close()


def test_login_dialog_expired_keeps_window_and_retry_restarts(qapp):
    from pet.voice_chat.danmaku_login_dialog import DanmakuLoginDialog

    clock = FakeClock(0.0)
    fake = ScriptedLoginManager([
        {"state": "pending", "qr_png": TINY_PNG, "expires_at": 1.0},
    ], poll_script=[
        {"state": "expired", "detail": "二维码已过期，请重新获取二维码"},
    ])
    dialog = DanmakuLoginDialog(fake, poll_interval_s=0.02, clock=clock)
    dialog.show()
    try:
        assert _wait_until(qapp, lambda: dialog.retry_btn.isVisible())
        assert dialog.isVisible(), "过期不能自动关窗"
        assert dialog.result() != 1
        assert "过期" in dialog.status_label.text()
        assert dialog.result_message and "过期" in dialog.result_message
        # 点「重新获取二维码」：重新开始一轮，成功后才关窗
        fake.begin_script = [{"state": "pending", "qr_png": TINY_PNG,
                              "expires_at": 0.0}]
        fake.poll_script = [{"state": "logged_in", "uid": "9", "uname": "小明"}]
        fake.cookie = "SESSDATA=S"
        dialog.retry_btn.click()
        assert _wait_until(qapp, lambda: not dialog.isVisible(), timeout=3.0)
        assert fake.begins == 2
        assert fake.cancels >= 1
        assert dialog.result() == 1
        assert dialog.result_message == "扫码登录成功"
        assert dialog.cookie_header == "SESSDATA=S"
    finally:
        dialog.close()


def test_login_dialog_expired_by_countdown_shows_retry_in_window(qapp):
    from pet.voice_chat.danmaku_login_dialog import DanmakuLoginDialog

    clock = FakeClock(0.0)
    fake = ScriptedLoginManager([{
        "state": "pending", "qr_png": TINY_PNG, "expires_at": 5.0,
    }])
    dialog = DanmakuLoginDialog(fake, poll_interval_s=5.0, clock=clock)
    dialog.show()
    try:
        assert _wait_until(qapp, lambda: not dialog.qr_label.pixmap().isNull())
        clock.advance(6.0)
        dialog._tick_countdown()
        qapp.processEvents()
        assert dialog.isVisible()
        assert dialog.retry_btn.isVisible()
        assert "过期" in dialog.countdown_label.text()
        assert dialog.result_message == "二维码已过期，请重新获取二维码"
    finally:
        dialog.reject()
        dialog.close()


def test_login_dialog_error_maps_chinese_and_keeps_tech_in_tooltip(qapp):
    from pet.voice_chat.danmaku_login_dialog import DanmakuLoginDialog

    class BoomManager(ScriptedLoginManager):
        def begin_qr(self):
            raise RuntimeError("secret-stack-trace")

    dialog = DanmakuLoginDialog(BoomManager([]), poll_interval_s=0.05)
    dialog.show()
    try:
        assert _wait_until(qapp, lambda: not dialog.isVisible())
        assert "RuntimeError" not in dialog.result_message
        assert "secret-stack-trace" not in dialog.result_message
        assert dialog.result_message == cli_install.ERROR_MESSAGES["login_failed"][0]
        assert "RuntimeError" in dialog.status_label.toolTip()
    finally:
        dialog.close()


def test_login_dialog_cancel_sets_cancelled_message(qapp):
    from pet.voice_chat.danmaku_login_dialog import DanmakuLoginDialog

    fake = ScriptedLoginManager([{
        "state": "pending", "qr_png": TINY_PNG, "expires_at": 100.0,
    }])
    dialog = DanmakuLoginDialog(fake, poll_interval_s=0.5, clock=FakeClock(0.0))
    dialog.show()
    try:
        assert _wait_until(qapp, lambda: not dialog.qr_label.pixmap().isNull())
        dialog.reject()
        qapp.processEvents()
        assert dialog.result_message == "已取消扫码"
        assert fake.cancels == 1
    finally:
        dialog.close()


def test_login_dialog_not_installed_uses_error_mapping(qapp):
    from pet.voice_chat.danmaku_login_dialog import DanmakuLoginDialog

    fake = ScriptedLoginManager([{
        "state": "not_installed", "detail": cli_install.ERROR_MESSAGES["not_installed"][0],
        "hint": cli_install.ERROR_MESSAGES["not_installed"][1],
    }])
    dialog = DanmakuLoginDialog(fake, poll_interval_s=0.05)
    dialog.show()
    try:
        assert _wait_until(qapp, lambda: not dialog.isVisible())
        assert cli_install.ERROR_MESSAGES["not_installed"][1] in dialog.status_label.text()
        assert dialog.result_message == cli_install.ERROR_MESSAGES["not_installed"][0]
    finally:
        dialog.close()
