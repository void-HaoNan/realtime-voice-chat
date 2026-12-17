# -*- coding: utf-8 -*-
"""桌宠私有受控 CLI 一键安装 + 统一错误映射表。

只管理桌宠自己安装的副本，目录固定为::

    %LOCALAPPDATA%\\dsh-pet-standalone\\cli\\bit\\bit.exe
    %LOCALAPPDATA%\\dsh-pet-standalone\\cli\\douyinLive\\douyinLive.exe

不写提取台（AIVideoStudio）目录，避免两边互改；`bit` 的登录态仍只读复用
``%APPDATA%\\bit\\cookies.json``（共享登录态，不写不登出）。

安全边界（参考提取台 ``app/cli_install.py``）：
- 下载后必须用 SHA256 校验和核对；校验和缺失或不匹配都**失败关闭**；
- 校验和只从 GitHub 官方/API 获取，ghproxy 镜像仅用于回退下载 zip；
- 只替换受控目录，失败时旧副本保持原样；
- zip 在内存中解包到临时目录，再原子替换目标目录；越界路径忽略并做 commonpath 复核。

状态机：``idle → downloading → installing → done``，任何失败进入 ``error``（中文
主句 + 下一步动作提示，技术细节只进 ``detail``/日志，不抛原始异常）。
每个平台一把锁：安装进行中再次请求返回 ``state="busy"``。

纯 stdlib；下载器（``downloader=``/``fetcher=``）、子进程边界（``spawner=``）、
时钟全部可注入，单测不做真实下载或安装。
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import logging
import os
import posixpath
import re
import shutil
import tempfile
import threading
import time
import urllib.request
import uuid
import zipfile
from datetime import datetime, timezone

APP_DIR_NAME = "dsh-pet-standalone"
CLI_SUBDIR = "cli"
MANIFEST_FILENAME = "managed.json"
ENV_ROOT = "DSH_PET_CLI_DIR"
FETCH_TIMEOUT = 60
GH_PROXY_PREFIX = "https://ghproxy.net/"

PROGRESS_STATES = ("idle", "downloading", "installing", "done", "error", "busy")

#: 锁定的受支持版本；不跟随上游 latest，避免未验证的新版本。
PINNED_VERSIONS = {"bit": "1.0.4", "douyinLive": "v2.4.1"}
PLATFORMS = ("bit", "douyinLive")

#: 锁定安装包 SHA256 校验来源（仅 GitHub 官方/API；ghproxy 镜像只用于下载 zip）
_MANIFEST_WRITE_ATTEMPTS = 5
_MANIFEST_RETRY_DELAY_S = 0.05
_BIT_ZIP = "bit-v1.0.4-windows-amd64.zip"
_BIT_RELEASE = ("https://github.com/qwerprog/bili-tools/releases/download/"
                "v1.0.4/")
_BIT_API = ("https://api.github.com/repos/qwerprog/bili-tools/releases/tags/"
            "v1.0.4")

_DOUYINLIVE_ZIP = "douyinLive-v2.4.1-c79f2ee64603-windows-amd64.zip"
_DOUYINLIVE_CHECKSUMS = "douyinLive-v2.4.1-c79f2ee64603-checksums.txt"
_DOUYINLIVE_RELEASE = ("https://github.com/jwwsjlm/douyinLive/releases/download/"
                       "v2.4.1/")
_DOUYINLIVE_API = ("https://api.github.com/repos/jwwsjlm/douyinLive/releases/"
                   "tags/v2.4.1")

_log = logging.getLogger("realtime_voice_chat.cli_install")


# ------------------------------------------------------------------ 统一错误映射
#: code → (主句状态, 次句动作)。技术细节只进 detail/tooltip/日志。
ERROR_MESSAGES = {
    "not_installed": (
        "未安装工具",
        "点「一键安装」，自动装到桌宠专用目录（不影响提取台）",
    ),
    "not_logged_in": (
        "未登录",
        "点「扫码登录」，用手机扫码即可",
    ),
    "service_not_running": (
        "服务未运行",
        "点「启动服务」，或先在本机手动启动 douyinLive",
    ),
    "service_failed": (
        "服务启动失败",
        "确认端口未被占用后点「启动服务」重试；仍失败请查看日志",
    ),
    "network": (
        "网络不通",
        "检查网络或代理后点「重试」",
    ),
    "checksum": (
        "安装包校验失败",
        "已阻止安装未通过校验的文件；请点「重试安装」或更换网络",
    ),
    "download_failed": (
        "安装包下载失败",
        "检查网络或代理后点「重试安装」",
    ),
    "busy": (
        "正在安装中",
        "请等待当前安装完成",
    ),
    "verify_failed": (
        "安装后无法运行",
        "检查杀毒软件是否拦截，或点「重试安装」",
    ),
    "install_failed": (
        "安装失败",
        "请点「重试安装」；仍失败请查看日志",
    ),
    "status_failed": (
        "状态查询失败",
        "请确认工具可正常运行，或点「一键安装」",
    ),
    "login_failed": (
        "扫码登录失败",
        "请重新获取二维码；多次失败可改用手机客户端重新扫码",
    ),
    "login_spawn_failed": (
        "无法启动登录程序",
        "点「一键安装」重装修复，或检查安全软件拦截",
    ),
    "login_timeout": (
        "二维码已过期",
        "点「重新获取二维码」",
    ),
    "internal": (
        "出现了一点问题",
        "请重试；若仍失败请查看日志",
    ),
}


def error_pair(code: str, *, detail: str = "") -> tuple[str, str]:
    """返回 ``(主句状态, 次句动作)``；未知 code 按 internal 映射。"""
    primary, hint = ERROR_MESSAGES.get(code, ERROR_MESSAGES["internal"])
    return primary, hint


def error_text(code: str, *, detail: str = "") -> dict:
    """统一错误结构：``error`` 主句、``hint`` 动作、``detail`` 仅作 tooltip/日志。"""
    primary, hint = error_pair(code, detail=detail)
    return {"code": code, "error": primary, "hint": hint, "detail": detail or ""}


friendly_error = error_text


class InstallError(Exception):
    """安装失败基类；message 为中文主句，hint 为动作提示，detail 为技术细节。"""

    category = "install_error"

    def __init__(self, message: str, *, code: str = "install_failed",
                 hint: str = "", detail: str = ""):
        super().__init__(message)
        self.message = message
        self.code = code
        self.hint = hint or error_pair(code, detail=detail)[1]
        self.detail = detail


class InstallBusyError(InstallError):
    category = "busy"

    def __init__(self, message: str = "", **kwargs):
        super().__init__(message or error_pair("busy")[0], code="busy", **kwargs)


class ChecksumError(InstallError):
    category = "checksum"

    def __init__(self, message: str, *, code: str = "checksum", **kwargs):
        super().__init__(message, code=code, **kwargs)


class _Spec(object):
    __slots__ = ("key", "directory", "exe_name", "zip_filename", "zip_url",
                 "checksum")

    def __init__(self, key, directory, exe_name, zip_filename, zip_url,
                 checksum):
        self.key = key
        self.directory = directory
        self.exe_name = exe_name
        self.zip_filename = zip_filename
        self.zip_url = zip_url
        self.checksum = tuple(checksum)


_SPECS = {
    "bit": _Spec(
        "bit", "bit", "bit.exe", _BIT_ZIP,
        _BIT_RELEASE + _BIT_ZIP,
        [(_BIT_RELEASE + _BIT_ZIP + ".sha256", "sums"),
         (_BIT_RELEASE + "SHA256SUMS", "sums"),
         (_BIT_API, "release_body")],
    ),
    "douyinLive": _Spec(
        "douyinLive", "douyinLive", "douyinLive.exe", _DOUYINLIVE_ZIP,
        _DOUYINLIVE_RELEASE + _DOUYINLIVE_ZIP,
        [(_DOUYINLIVE_RELEASE + _DOUYINLIVE_CHECKSUMS, "sums"),
         (_DOUYINLIVE_API, "release_body")],
    ),
}

_LABELS = {"bit": "B站 CLI（bit）", "douyinLive": "抖音弹幕服务（douyinLive）"}


def _spec(key: str) -> _Spec:
    try:
        return _SPECS[key]
    except KeyError:
        raise ValueError("不支持的平台：%s" % key)


def _label(key: str) -> str:
    return _LABELS.get(key, key)


def zip_url(key: str) -> str:
    return _spec(key).zip_url


def checksum_urls(key: str) -> tuple[str, ...]:
    return tuple(url for url, _kind in _spec(key).checksum)


def download_urls(key: str) -> tuple[str, ...]:
    """下载顺序：GitHub 直连 → ghproxy 镜像（校验和只取官方来源，镜像不能绕过校验）。"""
    spec = _spec(key)
    urls = [spec.zip_url]
    if spec.zip_url.startswith("https://github.com/"):
        urls.append(GH_PROXY_PREFIX + spec.zip_url)
    return tuple(urls)


def _checksum_attempts(key: str):
    spec = _spec(key)
    for url, kind in spec.checksum:
        yield url, kind


# ------------------------------------------------------------------ 受控目录
def _env_value(env, key: str) -> str:
    return str((env or {}).get(key) or "").strip()


def cli_root(env=None, base=None) -> str:
    """受控 CLI 根目录：显式 base > 环境变量 > LOCALAPPDATA\\dsh-pet-standalone\\cli。"""
    if base:
        return os.path.abspath(base)
    env = os.environ if env is None else env
    override = _env_value(env, ENV_ROOT)
    if override:
        return os.path.abspath(os.path.expanduser(override))
    local = _env_value(env, "LOCALAPPDATA")
    if not local:
        home = _env_value(env, "USERPROFILE") or os.path.expanduser("~")
        local = os.path.join(home, "AppData", "Local")
    return os.path.abspath(os.path.join(local, APP_DIR_NAME, CLI_SUBDIR))


def managed_root(key: str, env=None, base=None) -> str:
    return os.path.join(cli_root(env=env, base=base), _spec(key).directory)


def managed_exe(key: str, env=None, base=None) -> str:
    return os.path.join(managed_root(key, env=env, base=base), _spec(key).exe_name)


def managed_cli_path(key: str, env=None, base=None) -> str:
    """受控副本可执行路径；没有受控副本时返回空字符串。"""
    exe = managed_exe(key, env=env, base=base)
    return exe if os.path.isfile(exe) else ""


_MANIFEST_LOCK = threading.RLock()


def _manifest_path(env=None, base=None) -> str:
    return os.path.join(cli_root(env=env, base=base), MANIFEST_FILENAME)


def _read_manifest(env=None, base=None) -> dict:
    try:
        with open(_manifest_path(env=env, base=base), encoding="utf-8") as file:
            payload = json.load(file)
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def managed_version(key: str, env=None, base=None, *, exe=None):
    """受控副本已记录的版本；没有可执行文件或没有记录时返回 None。"""
    _spec(key)
    path = str(exe) if exe else managed_exe(key, env=env, base=base)
    if not os.path.isfile(path):
        return None
    entry = _read_manifest(env=env, base=base).get(key)
    if not isinstance(entry, dict):
        return None
    version = str(entry.get("version") or "").strip()
    return version or None


# ------------------------------------------------------------------ 状态机与进度
_STATE_LOCK = threading.RLock()
_PROGRESS: dict[str, dict] = {}
_LOCKS = {key: threading.Lock() for key in PLATFORMS}


def _fresh_progress(key: str) -> dict:
    return {
        "state": "idle",
        "version": PINNED_VERSIONS[key],
        "downloaded_bytes": 0,
        "total_bytes": None,
        "error": "",
        "hint": "",
        "detail": "",
    }


for _key in PLATFORMS:
    _PROGRESS[_key] = _fresh_progress(_key)


def reset_state(key=None) -> None:
    """把进度重置为 idle（测试与失败重试用；不会结束正在进行的安装）。"""
    keys = PLATFORMS if key is None else (_spec(key).key,)
    with _STATE_LOCK:
        for item in keys:
            _PROGRESS[item] = _fresh_progress(item)


def progress(key: str) -> dict:
    """只读进度快照；字段与 UI 契约一致。"""
    _spec(key)
    with _STATE_LOCK:
        return dict(_PROGRESS[key])


def install_in_progress(key: str) -> bool:
    _spec(key)
    return _LOCKS[key].locked()


def _emit(progress_cb, snapshot: dict) -> None:
    if progress_cb is None:
        return
    try:
        progress_cb(snapshot.get("state") or "idle",
                    int(snapshot.get("downloaded_bytes") or 0),
                    snapshot.get("total_bytes"))
    except Exception:  # noqa: BLE001 - 回调失败不影响安装状态机
        pass


def _update(key: str, progress_cb=None, **fields) -> dict:
    with _STATE_LOCK:
        current = _PROGRESS[key]
        current.update(fields)
        snapshot = dict(current)
    _emit(progress_cb, snapshot)
    return snapshot


def _safe_text(value, limit: int = 300) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    return text[:limit]


# ------------------------------------------------------------------ 下载与校验
def default_fetcher(url, timeout=FETCH_TIMEOUT, on_progress=None):
    """真实 HTTP 下载 bytes；``on_progress(已下载, 总大小或 None)`` 可观测。"""
    request = urllib.request.Request(
        url, headers={"User-Agent": "dsh-pet-standalone/4.4 (+cli-install)"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        try:
            total = int(response.headers.get("Content-Length") or 0) or None
        except (TypeError, ValueError):
            total = None
        chunks = []
        downloaded = 0
        while True:
            chunk = response.read(64 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
            downloaded += len(chunk)
            if on_progress is not None:
                on_progress(downloaded, total)
        return b"".join(chunks)


def _fetch(fetcher, url, on_progress=None):
    fetcher = default_fetcher if fetcher is None else fetcher
    try:
        data = fetcher(url, FETCH_TIMEOUT, on_progress)
    except TypeError:
        # 兼容只接受 (url, timeout) 或 (url) 的注入下载器。
        try:
            data = fetcher(url, FETCH_TIMEOUT)
        except TypeError:
            data = fetcher(url)
        if on_progress is not None and data:
            on_progress(len(data), len(data))
    if isinstance(data, str):
        data = data.encode("utf-8")
    return bytes(data or b"")


def _download(key: str, fetcher, progress_cb) -> bytes:
    spec = _spec(key)

    def report(downloaded, total):
        try:
            size = int(downloaded or 0)
            total_value = None if total is None else int(total)
        except (TypeError, ValueError):
            return
        _update(key, progress_cb, downloaded_bytes=size, total_bytes=total_value)

    errors = []
    for index, url in enumerate(download_urls(key)):
        if index:
            # 回退到镜像时进度重新计数，避免两段下载叠加成超过 100%。
            _update(key, progress_cb, downloaded_bytes=0, total_bytes=None)
        try:
            data = _fetch(fetcher, url, report)
        except Exception as exc:  # noqa: BLE001 - 网络边界统一收集
            errors.append(_safe_text(exc))
            continue
        if not data:
            errors.append("空文件")
            continue
        if not zipfile.is_zipfile(io.BytesIO(data)):
            errors.append("返回内容不是有效安装包（可能是网络错误页）")
            continue
        _update(key, progress_cb, downloaded_bytes=len(data),
                total_bytes=len(data))
        return data
    detail = "；".join(error for error in errors if error) or "无可用下载地址"
    message, _hint = error_pair("download_failed")
    raise InstallError(
        "%s：%s" % (message, spec.zip_filename),
        code="download_failed",
        detail=detail,
    )


_SUM_LINE = re.compile(r"^([0-9a-fA-F]{64})[ \t]+\*?(\S.*)$")
_BARE_HASH = re.compile(r"^([0-9a-fA-F]{64})$")
_BSD_SUM = re.compile(r"^SHA256\s*\((.+)\)\s*=\s*([0-9a-fA-F]{64})$", re.I)


def _checksums_from_text(text):
    """解析校验和文本，返回 ``(文件名→sha256, 裸 sha256 列表)``。"""
    named, bare = {}, []
    for raw in str(text or "").replace("\r", "\n").split("\n"):
        line = raw.strip().replace("`", "").replace("\u00a0", " ")
        if not line:
            continue
        if line.startswith("|"):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            cells = [cell for cell in cells if cell]
            hashes = [cell for cell in cells if _BARE_HASH.match(cell)]
            if hashes:
                others = [cell for cell in cells if cell not in hashes]
                name = others[-1] if others else ""
                if name:
                    named[os.path.basename(name).lower()] = hashes[0].lower()
                else:
                    bare.append(hashes[0].lower())
                continue
        line = line.lstrip("-*+ ").strip()
        match = _BSD_SUM.match(line)
        if match:
            named[os.path.basename(match.group(1)).strip().lower()] = \
                match.group(2).lower()
            continue
        match = _SUM_LINE.match(line)
        if match:
            name = match.group(2).strip().lstrip("*").strip()
            if name:
                named[os.path.basename(name).lower()] = match.group(1).lower()
            else:
                bare.append(match.group(1).lower())
            continue
        match = _BARE_HASH.match(line)
        if match:
            bare.append(match.group(1).lower())
    return named, bare


def _digest_for(text, filename):
    named, bare = _checksums_from_text(text)
    digest = named.get(os.path.basename(filename).lower())
    if digest:
        return digest
    if len(bare) == 1:
        return bare[0]
    return None


def _digest_from_release(payload, filename):
    """从 GitHub Release JSON 的 assets.digest 或 body 文本里找校验和。"""
    if not isinstance(payload, dict):
        return None
    assets = payload.get("assets")
    if isinstance(assets, list):
        wanted = os.path.basename(filename).lower()
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            if os.path.basename(str(asset.get("name") or "")).lower() != wanted:
                continue
            digest = str(asset.get("digest") or "").strip()
            if digest.lower().startswith("sha256:"):
                return digest.split(":", 1)[1].strip().lower()
    return _digest_for(payload.get("body") or "", filename)


def _expected_digest(key: str, fetcher) -> str:
    """按候选顺序找锁定安装包的 SHA256；全部找不到则失败关闭。"""
    spec = _spec(key)
    attempted = 0
    for url, kind in _checksum_attempts(key):
        attempted += 1
        try:
            raw = _fetch(fetcher, url, None)
        except Exception:  # noqa: BLE001 - 尝试下一个来源
            continue
        text = raw.decode("utf-8", "replace")
        digest = None
        if kind == "release_body":
            try:
                digest = _digest_from_release(json.loads(text),
                                              spec.zip_filename)
            except ValueError:
                digest = None
        if digest is None:
            digest = _digest_for(text, spec.zip_filename)
        if digest:
            return digest
    message, _hint = error_pair("checksum")
    raise ChecksumError(
        "%s（未找到 %s 的 SHA256 校验和，已尝试 %d 个来源）" % (
            message, spec.zip_filename, attempted),
        detail="checksum sources tried: %d" % attempted,
    )


# ------------------------------------------------------------------ 解包与原子替换
def _safe_member_path(name):
    """归一 zip 成员路径；绝对路径、盘符、冒号与任意含 ``..`` 的段返回空字符串。"""
    text = str(name or "").replace("\\", "/").strip()
    if not text or text.startswith("/") or "\x00" in text:
        return ""
    parts = []
    for part in text.split("/"):
        if part in ("", "."):
            continue
        if ":" in part or ".." in part or re.match(r"^[A-Za-z]:", part):
            return ""
        parts.append(part)
    if not parts:
        return ""
    return "/".join(parts)


def _path_within_target(target: str, destination: str) -> bool:
    """commonpath 复核目标路径未越出解包目录。"""
    try:
        root = os.path.abspath(target)
        dest = os.path.abspath(destination)
        common = os.path.commonpath([root, dest])
    except (OSError, ValueError):
        return False
    return os.path.normcase(common) == os.path.normcase(root)


def _find_executable(archive, spec):
    wanted = {spec.exe_name.lower()}
    if spec.exe_name.lower().endswith(".exe"):
        wanted.add(spec.exe_name[:-4].lower())
    for info in archive.infolist():
        if info.is_dir():
            continue
        path = _safe_member_path(info.filename)
        if path and posixpath.basename(path).lower() in wanted:
            return info, path
    return None, ""


def _extract(key: str, data: bytes, target: str) -> None:
    spec = _spec(key)
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise InstallError(
            "%s：安装包不是有效的 zip" % error_pair("install_failed")[0],
            code="install_failed", detail=_safe_text(exc))
    with archive:
        exe_info, exe_path = _find_executable(archive, spec)
        if exe_info is None:
            raise InstallError(
                "%s：安装包中未找到可执行文件 %s" % (
                    error_pair("install_failed")[0], spec.exe_name),
                code="install_failed",
                detail="missing exe: %s" % spec.exe_name)
        parent = posixpath.dirname(exe_path)
        members = [(exe_info, spec.exe_name)]
        for info in archive.infolist():
            if info.is_dir():
                continue
            path = _safe_member_path(info.filename)
            if not path or path == exe_path:
                continue
            if parent:
                if not path.startswith(parent + "/"):
                    continue
                relative = path[len(parent) + 1:]
            else:
                relative = path
            if relative:
                members.append((info, relative))
        for info, relative in members:
            destination = os.path.join(target, *relative.split("/"))
            if not _path_within_target(target, destination):
                raise InstallError(
                    "%s：安装包包含越界路径" % error_pair("install_failed")[0],
                    code="install_failed",
                    detail="unsafe member path: %s" % _safe_text(relative))
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            with archive.open(info) as source, open(destination, "wb") as output:
                shutil.copyfileobj(source, output)


def _replace_managed_dir(staged: str, target: str) -> None:
    backup = None
    if os.path.isdir(target):
        backup = "%s.old-%s" % (target, uuid.uuid4().hex[:8])
        try:
            os.replace(target, backup)
        except OSError as exc:
            raise InstallError(
                "%s：无法替换受控目录（可能仍在运行）" % error_pair("install_failed")[0],
                code="install_failed", detail=_safe_text(exc))
    try:
        os.replace(staged, target)
    except OSError as exc:
        if backup is not None:
            try:
                os.replace(backup, target)
            except OSError:
                pass
        raise InstallError(
            "%s：写入受控目录失败" % error_pair("install_failed")[0],
            code="install_failed", detail=_safe_text(exc))
    if backup is not None:
        shutil.rmtree(backup, ignore_errors=True)


def _stage_archive(key: str, data: bytes, env, base) -> str:
    root = cli_root(env=env, base=base)
    os.makedirs(root, exist_ok=True)
    staged = tempfile.mkdtemp(prefix=".staging-%s-" % _spec(key).directory, dir=root)
    try:
        _extract(key, data, staged)
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    return staged


def _apply_archive(key: str, data: bytes, env, base) -> None:
    staged = _stage_archive(key, data, env, base)
    try:
        _replace_managed_dir(staged, managed_root(key, env=env, base=base))
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        raise


def _record_managed(key: str, env, base, digest: str) -> None:
    root = cli_root(env=env, base=base)
    exe = managed_exe(key, env=env, base=base)
    record = {
        "version": PINNED_VERSIONS[key],
        "exe": os.path.relpath(exe, root).replace(os.sep, "/"),
        "sha256": digest,
        "installed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    with _MANIFEST_LOCK:
        payload = _read_manifest(env=env, base=base)
        payload[key] = record
        path = _manifest_path(env=env, base=base)
        last_exc = None
        for attempt in range(_MANIFEST_WRITE_ATTEMPTS):
            temp = "%s.%d.%d.tmp" % (path, threading.get_ident(), attempt)
            try:
                with open(temp, "w", encoding="utf-8") as file:
                    json.dump(payload, file, ensure_ascii=False, indent=2)
                    file.flush()
                    os.fsync(file.fileno())
                os.replace(temp, path)
                last_exc = None
                break
            except OSError as exc:
                last_exc = exc
                try:
                    os.remove(temp)
                except OSError:
                    pass
                if attempt + 1 < _MANIFEST_WRITE_ATTEMPTS:
                    time.sleep(_MANIFEST_RETRY_DELAY_S * (attempt + 1))
        if last_exc is not None:
            raise InstallError(
                "%s：写入安装记录失败" % error_pair("install_failed")[0],
                code="install_failed", detail=_safe_text(last_exc))


# ------------------------------------------------------------------ 安装后自检
def _run_spawner_check(spawner, exe: str):
    """用注入的 spawner 跑一次 ``--version``；返回 (是否可用, 技术细节)。"""
    argv = [exe, "--version"]
    try:
        try:
            result = spawner(argv, timeout=10.0)
        except TypeError:
            result = spawner(argv)
    except Exception as exc:  # noqa: BLE001 - 注入边界异常转技术细节
        return False, "%s: %s" % (type(exc).__name__, _safe_text(exc))
    if isinstance(result, tuple) and len(result) >= 3:
        rc, out, err = result[0], str(result[1] or ""), str(result[2] or "")
        return rc in (0, None), _safe_text(err or out)
    if isinstance(result, tuple) and len(result) == 2:
        rc, out = result[0], str(result[1] or "")
        return rc in (0, None), _safe_text(out)
    returncode = getattr(result, "returncode", None)
    return returncode in (0, None), _safe_text(
        getattr(result, "stderr", "") or getattr(result, "stdout", ""))


# ------------------------------------------------------------------ 安装入口
def _is_current(key: str, env, base) -> bool:
    exe = managed_exe(key, env=env, base=base)
    return (os.path.isfile(exe)
            and managed_version(key, env=env, base=base) == PINNED_VERSIONS[key])


def _install_sync(key: str, *, progress_cb=None, spawner=None, downloader=None,
                  env=None, base=None) -> dict:
    spec = _spec(key)
    pin = PINNED_VERSIONS[key]
    _update(key, progress_cb, state="downloading", version=pin,
            downloaded_bytes=0, total_bytes=None, error="", hint="", detail="")
    data = _download(key, downloader, progress_cb)
    expected = _expected_digest(key, downloader)
    actual = hashlib.sha256(data).hexdigest()
    if not hmac.compare_digest(actual.lower(), expected.lower()):
        message, hint = error_pair("checksum")
        raise ChecksumError(
            "%s（%s 校验未通过，已中止安装）" % (message, spec.zip_filename),
            hint=hint,
            detail="expected=%s actual=%s" % (expected, actual),
        )
    _update(key, progress_cb, state="installing")
    staged = _stage_archive(key, data, env, base)
    try:
        if spawner is not None:
            staged_exe = os.path.join(staged, spec.exe_name)
            ok, detail = _run_spawner_check(spawner, staged_exe)
            if not ok:
                message, hint = error_pair("verify_failed")
                raise InstallError(message, code="verify_failed", hint=hint,
                                   detail=detail)
        _replace_managed_dir(staged, managed_root(key, env=env, base=base))
        staged = ""
    finally:
        if staged:
            shutil.rmtree(staged, ignore_errors=True)
    _record_managed(key, env, base, actual)
    return _update(key, progress_cb, state="done", downloaded_bytes=len(data),
                   total_bytes=len(data), error="", hint="", detail="")


def _install_cli(key: str, *, progress=None, spawner=None, downloader=None,
                 fetcher=None, env=None, base=None, clock=None) -> dict:
    _spec(key)
    progress_cb = progress
    fetch = downloader if downloader is not None else fetcher
    lock = _LOCKS[key]
    pin = PINNED_VERSIONS[key]
    if not lock.acquire(blocking=False):
        _message, hint = error_pair("busy")
        current = progress_snapshot(key)
        return {
            "state": "busy",
            "version": pin,
            "downloaded_bytes": current.get("downloaded_bytes", 0),
            "total_bytes": current.get("total_bytes"),
            "error": "",
            "hint": hint,
            "detail": "",
        }
    try:
        if _is_current(key, env, base):
            snapshot = _update(key, progress_cb, state="done", version=pin,
                               error="", hint="", detail="")
            return snapshot
        snapshot = _install_sync(
            key, progress_cb=progress_cb, spawner=spawner, downloader=fetch,
            env=env, base=base)
        snapshot = dict(snapshot)
        if not snapshot.get("error"):
            snapshot["hint"] = "已安装 %s %s" % (_label(key), pin)
        return snapshot
    except InstallError as exc:
        _log.warning("%s 安装失败：%s（%s）", key, exc.message, exc.detail)
        snapshot = _update(key, progress_cb, state="error",
                           error=_safe_text(exc.message, 200),
                           hint=_safe_text(exc.hint, 200),
                           detail=_safe_text(exc.detail))
        return dict(snapshot)
    except Exception as exc:  # noqa: BLE001 - 兜底不外抛原始异常
        technical = "%s: %s" % (type(exc).__name__, _safe_text(exc))
        _log.warning("%s 安装异常：%s", key, technical)
        message, hint = error_pair("install_failed")
        snapshot = _update(key, progress_cb, state="error", error=message,
                           hint=hint, detail=technical)
        return dict(snapshot)
    finally:
        try:
            lock.release()
        except RuntimeError:
            pass


def progress_snapshot(key: str) -> dict:
    """内部别名：返回进度快照（与 ``progress(key)`` 同义）。"""
    return progress(key)


def install_bit(*, progress=None, spawner=None, downloader=None, fetcher=None,
                env=None, base=None, clock=None) -> dict:
    """一键安装 bit v1.0.4 到桌宠受控目录（``%LOCALAPPDATA%\\dsh-pet-standalone\\cli\\bit``）。

    ``progress(state, downloaded_bytes, total_bytes)`` 回调；返回
    ``{state, version, downloaded_bytes, total_bytes, error, hint, detail}``；
    同平台互斥时返回 ``state="busy"``。``spawner`` 为可选安装后版本自检边界。
    """
    return _install_cli("bit", progress=progress, spawner=spawner,
                        downloader=downloader, fetcher=fetcher, env=env,
                        base=base, clock=clock)


def install_douyinlive(*, progress=None, downloader=None, fetcher=None,
                       spawner=None, env=None, base=None, clock=None) -> dict:
    """一键安装 douyinLive v2.4.1 到桌宠受控目录（不影响已有外部服务）。"""
    return _install_cli("douyinLive", progress=progress, spawner=spawner,
                        downloader=downloader, fetcher=fetcher, env=env,
                        base=base, clock=clock)
