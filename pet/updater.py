# -*- coding: utf-8 -*-
"""联网检查、下载并启动 dsh-pet 更新安装包。

更新协议刻意保持为静态 JSON + 完整 Inno Setup 安装包：manifest 可以通过
GitHub API / CDN 多源获取，安装包则按 manifest 中的 URL 顺序回退。客户端在
启动安装器前校验 HTTPS、大小和 SHA-256，避免把网络错误当成可执行文件运行。
"""

from __future__ import annotations

import base64
import copy
import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import __version__

APP_VERSION = __version__
STABLE_CHANNEL = 'stable'
SUPPORTED_CHANNELS = (STABLE_CHANNEL,)
DEFAULT_CHANNEL = STABLE_CHANNEL
UPDATE_STATE_SCHEMA = 1
UPDATE_CHANNELS_CACHE_SCHEMA = 1
REPO = 'void-HaoNan/realtime-voice-chat'
RELEASE_API = f'https://api.github.com/repos/{REPO}/releases/latest'
REPO_URL = f'https://github.com/{REPO}'
QUARK_PAN_URL = 'https://pan.quark.cn/s/68fc681ae486'
_UPDATE_JSON_URLS = (
    f'https://cdn.jsdelivr.net/gh/{REPO}@main/update.json',
    f'https://fastly.jsdelivr.net/gh/{REPO}@main/update.json',
    f'https://gcore.jsdelivr.net/gh/{REPO}@main/update.json',
)
_USER_AGENT = 'dsh-pet-standalone-updater'
_TRUSTED_ASSET_HOSTS = {
    'github.com',
    'objects.githubusercontent.com',
    'github-releases.githubusercontent.com',
    'release-assets.githubusercontent.com',
    'cdn.jsdelivr.net',
    'fastly.jsdelivr.net',
    'gcore.jsdelivr.net',
    # GitHub 加速镜像（分件下载的回退线路；内容身份由 sha256 校验兜底，
    # 镜像本身不需要可信——投毒只会摘要不过、换下一条）
    'gh-proxy.com',
    'mirror.ghproxy.com',
}
_MAX_MANIFEST_BYTES = 2 * 1024 * 1024
_MAX_DOWNLOAD_BYTES = 1024 * 1024 * 1024


class _TrustedRedirect(urllib.request.HTTPRedirectHandler):
    """逐跳校验重定向：初始 URL 过白名单不够——重定向目标也必须 https +
    白名单主机，不许被跳板带到别的源（素材镜像 host 进白名单后，这条
    就是防"镜像当跳板"的闸）。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _trusted_https_url(newurl):
            raise urllib.error.HTTPError(
                req.full_url, code, f"重定向目标不在可信白名单: {newurl}", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def trusted_urlopen(req_or_url, *, timeout: float):
    """带**逐跳重定向校验**的 urlopen（更新器与素材包下载的统一出口）。"""
    return urllib.request.build_opener(_TrustedRedirect()).open(req_or_url, timeout=timeout)


def _fetch_json_status(url: str, timeout: float) -> tuple[str, object]:
    """GET JSON；区分 404（源尚无该资源）与其它失败。"""
    try:
        req = urllib.request.Request(
            url,
            headers={'Accept': 'application/json', 'User-Agent': _USER_AGENT},
        )
        with trusted_urlopen(req, timeout=timeout) as resp:
            raw = resp.read(_MAX_MANIFEST_BYTES + 1)
            if len(raw) > _MAX_MANIFEST_BYTES:
                return 'error', None
            return 'ok', json.loads(raw.decode('utf-8'))
    except urllib.error.HTTPError as exc:
        if getattr(exc, 'code', None) == 404:
            return 'not_found', None
        return 'error', None
    except (urllib.error.URLError, OSError, ValueError):
        return 'error', None


def _no_release_result() -> dict:
    """本仓尚无 release（源均 404）时代表「已是最新/无可用更新」。"""
    return {
        'version': APP_VERSION,
        'html_url': REPO_URL,
        'notes': '',
        'assets': {},
        'asset_details': {},
        'channel': STABLE_CHANNEL,
        'no_release': True,
    }


def _trusted_https_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(str(url))
    except ValueError:
        return False
    if parsed.scheme.lower() != 'https' or not parsed.hostname:
        return False
    host = parsed.hostname.lower().rstrip('.')
    if host in _TRUSTED_ASSET_HOSTS:
        if host == 'github.com':
            return parsed.path.startswith(f'/{REPO}/')
        return True
    return False


def _asset_details(name: str, value) -> dict | None:
    """把旧版 name -> url 和新版结构化 asset 统一成内部结构。"""
    if isinstance(value, str):
        urls = [value]
        details = {}
    elif isinstance(value, dict):
        details = value
        urls = details.get('urls') or details.get('mirrors') or details.get('url')
        if isinstance(urls, str):
            urls = [urls]
        if not isinstance(urls, list):
            urls = []
    else:
        return None
    # 解析阶段保留旧版/测试/企业镜像地址；真正下载前再做 HTTPS +
    # trusted-origin 校验，这样检查更新仍能展示候选版本，同时不会执行不可信文件。
    urls = [str(url).strip() for url in urls if str(url).strip()]
    if not urls:
        return None
    result = {
        'name': str(details.get('fileName') or details.get('name') or name),
        'urls': urls,
        'url': urls[0],
        'size': int(details['size']) if str(details.get('size', '')).isdigit() else None,
        'sha256': str(details.get('sha256') or details.get('digest') or '').removeprefix('sha256:').strip().lower() or None,
        'platform': str(details.get('platform') or '').lower() or None,
        'kind': str(details.get('kind') or '').lower() or None,
        'variant': str(details.get('variant') or '').lower() or None,
    }
    return result


def _normalise_assets(raw_assets) -> tuple[dict[str, str], dict[str, dict]]:
    assets: dict[str, str] = {}
    details: dict[str, dict] = {}
    if not isinstance(raw_assets, dict):
        return assets, details
    for name, value in raw_assets.items():
        item = _asset_details(str(name), value)
        if item is None:
            continue
        key = str(name)
        assets[key] = item['url']
        details[key] = item
    return assets, details


def _release_from_payload(data: dict) -> dict | None:
    if not isinstance(data, dict) or not data.get('version'):
        return None
    channel = str(data.get('channel') or STABLE_CHANNEL).strip().lower() or STABLE_CHANNEL
    if channel != STABLE_CHANNEL:
        # 更新频道仅 stable：beta/nightly 等清单一律忽略，避免误推测试版本。
        return None
    assets, asset_details = _normalise_assets(data.get('assets') or {})
    return {
        'version': str(data['version']).lstrip('vV'),
        'html_url': str(data.get('html_url') or REPO_URL),
        'notes': str(data.get('notes') or ''),
        'assets': assets,
        'asset_details': asset_details,
        'channel': STABLE_CHANNEL,
    }


def latest_release(timeout: float = 5.0, *, channel: str = STABLE_CHANNEL) -> dict | None:
    """多源查询最新版本信息（GitHub API 优先，静态 CDN 兜底；仅 stable 频道）。"""
    if str(channel or '').strip().lower() != STABLE_CHANNEL:
        raise ValueError(f'更新频道仅支持 {STABLE_CHANNEL}：{channel!r}')
    status, release = _fetch_json_status(RELEASE_API, timeout)
    saw_not_found = status == 'not_found'
    if status == 'ok' and isinstance(release, dict) and release.get('tag_name') \
            and not release.get('draft') and not release.get('prerelease'):
        release_channel = str(release.get('channel') or STABLE_CHANNEL).strip().lower() or STABLE_CHANNEL
        if release_channel == STABLE_CHANNEL:
            assets, asset_details = _normalise_assets({
                str(a['name']): {
                    'url': str(a['browser_download_url']),
                    'size': a.get('size'),
                    'digest': a.get('digest'),
                    'name': str(a['name']),
                }
                for a in release.get('assets', [])
                if a.get('name') and a.get('browser_download_url')
            })
            return {
                'version': str(release['tag_name']).lstrip('vV'),
                'html_url': str(release.get('html_url') or REPO_URL),
                'notes': str(release.get('body') or ''),
                'assets': assets,
                'asset_details': asset_details,
                'channel': STABLE_CHANNEL,
            }
    for url in _UPDATE_JSON_URLS:
        status, data = _fetch_json_status(url, timeout)
        if status == 'not_found':
            saw_not_found = True
            continue
        result = _release_from_payload(data) if isinstance(data, dict) else None
        if result is not None:
            return result
    if saw_not_found:
        return _no_release_result()
    return None


def version_parts(tag: str) -> list[int]:
    out: list[int] = []
    for seg in str(tag).lstrip('vV').split('.'):
        digits = ''
        for ch in seg:
            if ch.isdigit():
                digits += ch
            else:
                break
        out.append(int(digits) if digits else 0)
    return out


def is_newer(latest_tag: str, current: str = APP_VERSION) -> bool:
    return version_parts(latest_tag) > version_parts(current)


def select_windows_installer(release: dict, *, include_chat: bool = True) -> dict | None:
    """按当前 Windows 构建变体选择 Inno Setup 安装包。"""
    if os.name != 'nt' or not isinstance(release, dict):
        return None
    wanted = 'dsh-pet-standalone-webm-chat-setup.exe' if include_chat else 'dsh-pet-standalone-webm-setup.exe'
    details = (release.get('asset_details') or {}).get(wanted)
    if details is not None:
        return details
    url = (release.get('assets') or {}).get(wanted)
    if url:
        return _asset_details(wanted, url)
    return None


def _safe_filename(name: str) -> str:
    value = Path(str(name)).name
    value = re.sub(r'[^A-Za-z0-9._() -]+', '_', value).strip(' .')
    return value or 'dsh-pet-update.exe'


def download_asset(
    asset: dict,
    target_dir: str | os.PathLike,
    *,
    timeout: float = 30.0,
    progress: Callable[[int, int | None], None] | None = None,
) -> Path:
    """下载并验证安装包；某个镜像失败会尝试下一个镜像。"""
    urls = list(asset.get('urls') or ([asset.get('url')] if asset.get('url') else []))
    expected_size = asset.get('size')
    expected_hash = str(asset.get('sha256') or '').lower() or None
    if not any(_trusted_https_url(url) for url in urls):
        raise RuntimeError('untrusted URL: ' + (urls[0] if urls else ''))
    if expected_size is None or expected_hash is None:
        raise ValueError('更新资产缺少 size 或 SHA-256，已停止自动安装')
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    final_path = target_dir / _safe_filename(asset.get('name') or 'dsh-pet-update.exe')
    errors = []
    for url in urls:
        if not _trusted_https_url(url):
            errors.append(f'untrusted URL: {url}')
            continue
        partial = final_path.with_suffix(final_path.suffix + '.part')
        digest = hashlib.sha256()
        total = int(expected_size) if expected_size is not None else None
        received = 0
        try:
            req = urllib.request.Request(url, headers={'User-Agent': _USER_AGENT})
            with trusted_urlopen(req, timeout=timeout) as response, partial.open('wb') as output:
                header_total = response.headers.get('Content-Length')
                if total is None and header_total and header_total.isdigit():
                    total = int(header_total)
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    received += len(chunk)
                    if received > _MAX_DOWNLOAD_BYTES or (total is not None and received > total):
                        raise ValueError('download exceeds declared size')
                    digest.update(chunk)
                    output.write(chunk)
                    if progress:
                        progress(received, total)
            if total is not None and received != total:
                raise ValueError(f'size mismatch: expected {total}, got {received}')
            actual_hash = digest.hexdigest()
            if expected_hash and actual_hash != expected_hash:
                raise ValueError(f'SHA-256 mismatch: expected {expected_hash}, got {actual_hash}')
            partial.replace(final_path)
            return final_path
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
            errors.append(f'{url}: {exc}')
            try:
                partial.unlink(missing_ok=True)
            except OSError:
                pass
    raise RuntimeError('；'.join(errors) or '没有可用的下载地址')


def can_auto_install() -> bool:
    """仅冻结的 Windows 安装版允许自动拉起安装器。"""
    return os.name == 'nt' and bool(getattr(sys, 'frozen', False))


def start_installer(installer_path: str | os.PathLike) -> None:
    """启动 Inno Setup 安装器；调用方随后退出当前应用。"""
    path = str(Path(installer_path).resolve())
    if os.name != 'nt':
        raise RuntimeError('当前平台不支持自动安装，请打开下载页手动更新。')
    if not Path(path).is_file():
        raise FileNotFoundError(path)
    flags = getattr(subprocess, 'DETACHED_PROCESS', 0) | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
    subprocess.Popen(
        [path, '/SILENT', '/CLOSEAPPLICATIONS', '/NORESTART'],
        close_fds=True,
        creationflags=flags,
        cwd=str(Path(path).parent),
    )


def update_cache_dir(config_dir: str | os.PathLike | None = None) -> Path:
    if config_dir:
        return Path(config_dir) / 'updates'
    return Path(tempfile.gettempdir()) / 'dsh-pet-updates'


# ====================================================================== 应用更新状态与启动钩子

UPDATE_STATE_FILENAME = 'update_state.json'
UPDATE_CHANNELS_FILENAME = 'update_channels.json'
AUTO_UPDATE_KEY_DEFAULT = 'update_auto_update'
UPDATE_CHANNEL_KEY_DEFAULT = 'update_channel'


class UpdateChannelError(RuntimeError):
    """更新通道操作失败（``code`` 为机器可读原因码，``str()`` 为可读中文）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = str(code or 'error')
        self.message = str(message or '')


def _atomic_write_json(path: str | os.PathLike, payload) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}')
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        last_exc: Exception | None = None
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                return
            except PermissionError as exc:  # Windows 杀软/索引服务短暂占用
                last_exc = exc
                time.sleep(0.05 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _safe_version_component(version: str) -> str:
    text = str(version or '').strip().lstrip('vV')
    text = re.sub(r'[^A-Za-z0-9._-]+', '_', text).strip(' .')
    return text or 'unknown'


def installer_dir(cache_dir: str | os.PathLike, version: str) -> Path:
    """某一版本安装包的独立缓存目录（避免新版覆盖上一版安装包）。"""
    return Path(cache_dir) / 'installers' / f'v{_safe_version_component(version)}'


def update_state_path(cache_dir: str | os.PathLike) -> Path:
    return Path(cache_dir) / UPDATE_STATE_FILENAME


def _default_update_state() -> dict:
    return {
        'schema': UPDATE_STATE_SCHEMA,
        'channel': STABLE_CHANNEL,
        'current_version': APP_VERSION,
        'current_installer': '',
        'pending': None,
        'previous': None,
        'last_failure': None,
        'updated_at': '',
    }


def load_update_state(cache_dir: str | os.PathLike) -> dict:
    """读取应用更新状态；缺失/损坏时返回安全默认值（永不抛）。"""
    state = _default_update_state()
    try:
        raw = json.loads(update_state_path(cache_dir).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return state
    if not isinstance(raw, dict):
        return state
    state.update({key: raw[key] for key in state if key in raw})
    state['schema'] = UPDATE_STATE_SCHEMA
    state['channel'] = STABLE_CHANNEL
    for key in ('pending', 'previous', 'last_failure'):
        if state.get(key) is not None and not isinstance(state.get(key), dict):
            state[key] = None
    state['current_version'] = str(state.get('current_version') or APP_VERSION)
    state['current_installer'] = str(state.get('current_installer') or '')
    return state


def save_update_state(cache_dir: str | os.PathLike, state: dict) -> dict:
    payload = _default_update_state()
    if isinstance(state, dict):
        payload.update(state)
    payload['schema'] = UPDATE_STATE_SCHEMA
    payload['channel'] = STABLE_CHANNEL
    payload['updated_at'] = time.strftime('%Y-%m-%dT%H:%M:%S')
    _atomic_write_json(update_state_path(cache_dir), payload)
    return payload


def download_app_update(
    release: dict,
    cache_dir: str | os.PathLike,
    *,
    include_chat: bool = True,
    timeout: float = 30.0,
    progress: Callable[[int, int | None], None] | None = None,
    asset: dict | None = None,
) -> Path:
    """下载应用安装包到按版本隔离的目录（校验 HTTPS/大小/SHA-256）。"""
    if not isinstance(release, dict):
        raise ValueError('更新清单无效')
    channel = str(release.get('channel') or STABLE_CHANNEL).strip().lower() or STABLE_CHANNEL
    if channel != STABLE_CHANNEL:
        raise ValueError(f'更新频道仅支持 {STABLE_CHANNEL}：{channel!r}')
    tag = str(release.get('version') or '').strip().lstrip('vV')
    if not tag:
        raise ValueError('更新清单缺少版本号')
    if asset is None:
        asset = select_windows_installer(release, include_chat=include_chat)
    if asset is None:
        raise RuntimeError('没有匹配的 Windows 安装包')
    return download_asset(asset, installer_dir(cache_dir, tag), timeout=timeout, progress=progress)


def prepare_update_install(
    installer_path: str | os.PathLike,
    version: str,
    *,
    cache_dir: str | os.PathLike,
    current_version: str = APP_VERSION,
) -> dict:
    """启动安装器前登记 pending 标记，并保留上一版安装包/版本信息。"""
    path = Path(installer_path)
    if not path.is_file():
        raise FileNotFoundError(str(path))
    tag = str(version or '').strip().lstrip('vV')
    if not tag:
        raise ValueError('更新版本号不能为空')
    resolved = str(path.resolve())
    state = load_update_state(cache_dir)
    previous = state.get('previous') if isinstance(state.get('previous'), dict) else None
    current_installer = str(state.get('current_installer') or '')
    pending = state.get('pending') if isinstance(state.get('pending'), dict) else None
    if current_installer and Path(current_installer).is_file() and current_installer != resolved:
        previous = {'version': str(state.get('current_version') or ''), 'installer': current_installer}
    elif pending is not None:
        pending_installer = str(pending.get('installer') or '')
        if pending_installer and pending_installer != resolved and Path(pending_installer).is_file():
            if not previous or str(previous.get('installer') or '') != pending_installer:
                previous = {'version': str(pending.get('version') or ''), 'installer': pending_installer}
    if previous is not None and str(previous.get('installer') or '') == resolved:
        previous = None
    state['channel'] = STABLE_CHANNEL
    state['previous'] = previous
    state['pending'] = {
        'version': tag,
        'installer': resolved,
        'previous_version': str(state.get('current_version') or current_version or ''),
        'started_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
    }
    return save_update_state(cache_dir, state)


def launch_update_install(
    installer_path: str | os.PathLike,
    version: str,
    *,
    cache_dir: str | os.PathLike,
    current_version: str = APP_VERSION,
    launcher: Callable[[str], None] | None = None,
) -> dict:
    """记录 pending 后启动安装器；启动失败写入失败标记并保留上一版。"""
    resolved = str(Path(installer_path).resolve())
    state = prepare_update_install(
        installer_path, version, cache_dir=cache_dir, current_version=current_version)
    try:
        if launcher is not None:
            launcher(resolved)
        else:
            start_installer(resolved)
    except Exception as exc:  # noqa: BLE001 - 失败要落到状态文件并保留上一版
        state = load_update_state(cache_dir)
        state['pending'] = None
        state['last_failure'] = {
            'version': str(version or '').strip().lstrip('vV'),
            'installer': resolved,
            'reason': f'无法启动安装器：{exc}',
            'at': time.strftime('%Y-%m-%dT%H:%M:%S'),
        }
        save_update_state(cache_dir, state)
        raise
    return state


def confirm_update_success(
    *,
    cache_dir: str | os.PathLike,
    current_version: str = APP_VERSION,
) -> dict:
    """启动后确认更新结果：当前版本已是 pending 版本则清掉 pending 标记。"""
    state = load_update_state(cache_dir)
    pending = state.get('pending') if isinstance(state.get('pending'), dict) else None
    if pending is None:
        return state
    pending_version = str(pending.get('version') or '')
    if pending_version and version_parts(pending_version) == version_parts(current_version):
        state['current_version'] = pending_version
        state['current_installer'] = str(pending.get('installer') or '')
        state['pending'] = None
        state['last_failure'] = None
        save_update_state(cache_dir, state)
    return state

def recover_interrupted_update(
    *,
    cache_dir: str | os.PathLike,
    current_version: str = APP_VERSION,
) -> dict:
    """启动时恢复检查：pending 未生效则记录失败并保留上一版回滚入口。"""
    state = load_update_state(cache_dir)
    pending = state.get('pending') if isinstance(state.get('pending'), dict) else None
    previous = state.get('previous') if isinstance(state.get('previous'), dict) else None
    previous_installer = str((previous or {}).get('installer') or '')
    previous_version = str((previous or {}).get('version') or '')
    rollback_available = bool(previous_installer and Path(previous_installer).is_file())
    result = {
        'recovered': False,
        'completed': False,
        'failed_version': '',
        'previous_version': previous_version,
        'previous_installer': previous_installer,
        'rollback_available': rollback_available,
        'message': '未发现未完成的更新',
        'state': state,
    }
    if pending is None:
        return result
    pending_version = str(pending.get('version') or '')
    pending_installer = str(pending.get('installer') or '')
    if pending_version and version_parts(pending_version) == version_parts(current_version):
        state['current_version'] = pending_version
        state['current_installer'] = pending_installer
        state['pending'] = None
        state['last_failure'] = None
        saved = save_update_state(cache_dir, state)
        result.update({
            'recovered': True,
            'completed': True,
            'message': f'更新已完成（v{pending_version}）',
            'state': saved,
        })
        return result
    reason = f'更新到 v{pending_version or "未知版本"} 未完成，当前仍为 v{current_version}'
    state['pending'] = None
    state['last_failure'] = {
        'version': pending_version,
        'installer': pending_installer,
        'reason': reason,
        'at': time.strftime('%Y-%m-%dT%H:%M:%S'),
    }
    saved = save_update_state(cache_dir, state)
    message = reason
    if rollback_available:
        message += f'；可回滚到上一版 v{previous_version}'
    result.update({
        'recovered': True,
        'completed': False,
        'failed_version': pending_version,
        'message': message,
        'state': saved,
    })
    return result


def rollback_to_previous(
    *,
    cache_dir: str | os.PathLike,
    launcher: Callable[[str], None] | None = None,
) -> dict:
    """启动上一版安装包回滚（保留的 previous installer 缺失时给可读失败）。"""
    state = load_update_state(cache_dir)
    previous = state.get('previous') if isinstance(state.get('previous'), dict) else None
    if not previous:
        return {
            'ok': False,
            'version': '',
            'installer': '',
            'message': '没有可用的上一版安装包',
        }
    version = str(previous.get('version') or '')
    installer = str(previous.get('installer') or '')
    path = Path(installer) if installer else None
    if path is None or not path.is_file():
        return {
            'ok': False,
            'version': version,
            'installer': installer,
            'message': '上一版安装包已不存在，无法自动回滚',
        }
    try:
        if launcher is not None:
            launcher(str(path.resolve()))
        else:
            start_installer(path)
    except Exception as exc:  # noqa: BLE001
        return {
            'ok': False,
            'version': version,
            'installer': str(path),
            'message': f'无法启动上一版安装器：{exc}',
        }
    state['pending'] = {
        'version': version,
        'installer': str(path.resolve()),
        'previous_version': str(state.get('current_version') or ''),
        'rollback': True,
        'started_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
    }
    save_update_state(cache_dir, state)
    return {
        'ok': True,
        'version': version,
        'installer': str(path.resolve()),
        'message': f'已启动上一版 v{version} 安装包',
    }


def startup_check(
    *,
    timeout: float = 5.0,
    fetcher: Callable[..., dict | None] | None = None,
) -> dict:
    """每次运行启动时调用一次的检查钩子（app 可据此弹窗提示）。"""
    result = {
        'available': False,
        'version': '',
        'current': APP_VERSION,
        'message': '',
        'release': None,
        'error': '',
    }
    try:
        if fetcher is not None:
            release = _invoke_fetcher(fetcher, timeout)
        else:
            release = latest_release(timeout=timeout, channel=STABLE_CHANNEL)
    except Exception as exc:  # noqa: BLE001 - 启动检查失败不能拖垮启动
        result['error'] = f'{type(exc).__name__}: {exc}'
        result['message'] = f'检查更新失败：{exc}'
        return result
    if release is None or not isinstance(release, dict):
        result['error'] = '无法连接更新服务'
        result['message'] = '检查更新失败：无法连接更新服务，请检查网络后重试。'
        return result
    tag = str(release.get('version') or '').strip().lstrip('vV')
    channel = str(release.get('channel') or STABLE_CHANNEL).strip().lower() or STABLE_CHANNEL
    if channel != STABLE_CHANNEL:
        result['message'] = '仅支持 stable 更新频道，已忽略非 stable 版本。'
        return result
    result['release'] = release
    result['version'] = tag
    if is_newer(tag):
        result['available'] = True
        result['message'] = f'发现新版本 v{tag}（当前 v{APP_VERSION}），是否前往更新？'
    else:
        result['message'] = f'已是最新版本（v{APP_VERSION}）'
    return result


def should_prompt_update(result: dict | None) -> bool:
    return bool(isinstance(result, dict) and result.get('available'))


def _invoke_fetcher(fetcher: Callable[..., object], timeout: float):
    try:
        return fetcher(timeout=timeout)
    except TypeError:
        try:
            return fetcher(timeout)
        except TypeError:
            return fetcher()


def _config_get(config, key: str, default=None):
    if config is None:
        return default
    if isinstance(config, dict):
        return config.get(key, default)
    try:
        return config.get(key, default)
    except Exception:  # noqa: BLE001 - 配置读取失败按默认值
        return default


def auto_update_enabled(config, *, key: str = AUTO_UPDATE_KEY_DEFAULT) -> bool:
    """自动更新开关；默认关闭（配置缺失/损坏/非真值一律 False）。"""
    raw = _config_get(config, key, False)
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    return str(raw or '').strip().lower() in ('1', 'true', 'yes', 'on')


def auto_update_decision(
    *,
    enabled: bool,
    idle: bool,
    service_running: bool,
) -> tuple[bool, str]:
    """自动更新执行门：开关开启 + 空闲 + 无自有服务运行中。"""
    if not enabled:
        return False, '自动更新默认关闭'
    if service_running:
        return False, '本地语音服务运行中，暂不自动更新'
    if not idle:
        return False, '当前非空闲状态，暂不自动更新'
    return True, '空闲且无服务运行，可自动更新'


def _cache_dir_for(config, cache_dir=None) -> Path:
    if cache_dir:
        return Path(cache_dir)
    base = getattr(config, 'dir', None) if config is not None and not isinstance(config, dict) else None
    return update_cache_dir(base)


def maybe_auto_update(
    config=None,
    *,
    idle: bool,
    service_running: bool,
    cache_dir: str | os.PathLike | None = None,
    include_chat: bool = True,
    timeout: float = 5.0,
    fetcher: Callable[..., dict | None] | None = None,
    downloader: Callable[..., str | os.PathLike] | None = None,
    launcher: Callable[[str], None] | None = None,
    key: str = AUTO_UPDATE_KEY_DEFAULT,
) -> dict:
    """自动更新入口：默认关；开启后仅在空闲且服务未运行时检查/下载/安装。"""
    enabled = auto_update_enabled(config, key=key)
    allowed, reason = auto_update_decision(
        enabled=enabled, idle=bool(idle), service_running=bool(service_running))
    if not allowed:
        return {
            'started': False,
            'status': 'skipped',
            'reason': reason,
            'message': reason,
        }
    cache = _cache_dir_for(config, cache_dir)
    try:
        if fetcher is not None:
            release = _invoke_fetcher(fetcher, timeout)
        else:
            release = latest_release(timeout=timeout, channel=STABLE_CHANNEL)
        if release is None or not isinstance(release, dict):
            return {
                'started': False,
                'status': 'error',
                'reason': '无法连接更新服务',
                'message': '自动更新检查失败：无法连接更新服务',
            }
        tag = str(release.get('version') or '').strip().lstrip('vV')
        if not is_newer(tag):
            return {
                'started': False,
                'status': 'up_to_date',
                'reason': '',
                'message': f'已是最新版本（v{APP_VERSION}）',
            }
        if launcher is None and not can_auto_install():
            return {
                'started': False,
                'status': 'unsupported',
                'reason': '当前运行方式不支持自动安装',
                'message': '当前运行方式不支持自动安装，请在更新页手动更新。',
            }
        if downloader is not None:
            try:
                path = downloader(release, cache)
            except TypeError:
                path = downloader(release, cache, include_chat=include_chat, timeout=timeout)
        else:
            path = download_app_update(
                release, cache, include_chat=include_chat, timeout=timeout)
        state = launch_update_install(
            path, tag, cache_dir=cache, current_version=APP_VERSION, launcher=launcher)
        return {
            'started': True,
            'status': 'started',
            'version': tag,
            'installer': str(Path(path).resolve()),
            'message': f'已开始自动更新到 v{tag}',
            'state': state,
        }
    except Exception as exc:  # noqa: BLE001 - 自动更新失败不影响当前运行
        return {
            'started': False,
            'status': 'error',
            'reason': f'{type(exc).__name__}: {exc}',
            'message': f'自动更新失败：{exc}',
        }


# ====================================================================== 服务包更新通道

SERVICE_PACK_CHANNEL = 'service_pack'


def _default_pack_health_check(manifest) -> Callable[[Path], None]:
    """服务包安装后的默认健康检查：目录/入口/内嵌清单版本。"""
    def _check(final_dir: Path) -> None:
        root = Path(final_dir)
        if not root.is_dir():
            raise RuntimeError('服务包安装目录不存在')
        entry = str(getattr(manifest, 'install_entry', '') or '')
        if entry:
            target = root / entry.replace('/', os.sep)
            if not target.is_file():
                raise RuntimeError(f'缺少入口文件 {entry}')
        manifest_file = root / 'manifest.json'
        if manifest_file.is_file():
            try:
                data = json.loads(manifest_file.read_text(encoding='utf-8'))
            except (OSError, ValueError) as exc:
                raise RuntimeError(f'服务包清单无法读取：{exc}') from exc
            embedded = str(data.get('version') or '')
            if embedded and embedded != str(getattr(manifest, 'version', '') or ''):
                raise RuntimeError(
                    f'服务包版本不一致（{embedded} ≠ {getattr(manifest, "version", "")}）')
        try:
            has_files = any(root.iterdir())
        except OSError:
            has_files = False
        if not has_files:
            raise RuntimeError('服务包安装目录为空')
    return _check


def service_pack_updates(
    *,
    config=None,
    index_path=None,
    manager=None,
    packs_dir=None,
    core_version: str | None = None,
    gpu: dict | None = None,
    disk_free_mb: int | None = None,
) -> dict:
    """读取 ``packs/index.json`` 独立版本并检查已安装服务包更新状态（永不抛）。"""
    try:
        from . import service_pack_host as host
        from realtime_voice_chat.service_pack import ServicePackManager
        from realtime_voice_chat.service_pack_manifest import archive_available

        manifests = host.load_index(index_path)
        if not manifests:
            resolved_index = Path(index_path) if index_path is not None else host.default_index_path()
            exists = False
            try:
                exists = resolved_index.is_file()
            except OSError:
                exists = False
            message = ('服务包索引为空或格式无效，无法检查服务包更新' if exists
                       else '未找到服务包索引，无法检查服务包更新')
            return {
                'channel': SERVICE_PACK_CHANNEL,
                'state': 'not_configured' if not exists else 'error',
                'update_available': False,
                'latest_version': '',
                'message': message,
                'items': [],
            }
        if manager is None:
            kwargs: dict = {
                'core_version': str(core_version or host.core_version() or APP_VERSION),
            }
            if disk_free_mb is not None:
                kwargs['disk_probe'] = lambda: int(disk_free_mb) * 1024 * 1024
            if packs_dir is not None:
                manager = ServicePackManager(packs_dir, **kwargs)
            else:
                manager = host.make_manager(config, index_path=index_path, **kwargs)
        items: list[dict] = []
        for manifest in manifests:
            if str(manifest.channel or STABLE_CHANNEL).strip().lower() != STABLE_CHANNEL:
                continue
            status = manager.status(manifest.id, manifest=manifest)
            installed_version = str(status.get('installed_version') or status.get('version') or '')
            installed = bool(status.get('installed'))
            try:
                issues = manager.precheck(manifest, gpu=gpu)
            except Exception as exc:  # noqa: BLE001 - 预检异常转可读问题
                issues = [{'code': 'precheck', 'message': str(exc)}]
            published = bool(archive_available(manifest))
            update_available = False
            can_update = False
            if not installed:
                state = 'not_installed'
                message = f"未安装服务包「{manifest.title}」"
            elif status.get('state') == 'error':
                state = 'error'
                message = f"服务包「{manifest.title}」状态异常：{status.get('reason') or '未知错误'}"
            elif installed_version and is_newer(manifest.version, installed_version):
                update_available = True
                if issues:
                    state = 'incompatible'
                    message = (
                        f"服务包「{manifest.title}」有新版本 v{manifest.version}，"
                        f"但本机不满足要求：{'；'.join(str(i.get('message') or '') for i in issues)}")
                elif not published:
                    state = 'unavailable'
                    message = (f"服务包「{manifest.title}」发现新版本 v{manifest.version}，"
                               "但安装包尚未发布")
                else:
                    state = 'update_available'
                    can_update = True
                    message = (f"发现服务包「{manifest.title}」新版本 v{manifest.version}"
                               f"（当前 v{installed_version}）")
            else:
                state = 'up_to_date'
                message = (f"服务包「{manifest.title}」已是最新版本 "
                           f"v{installed_version or manifest.version}")
            items.append({
                'pack_id': manifest.id,
                'title': manifest.title,
                'state': state,
                'installed': installed,
                'current_version': installed_version,
                'latest_version': manifest.version,
                'update_available': update_available,
                'can_update': can_update,
                'published': published,
                'issues': list(issues),
                'message': message,
            })
        available = [item for item in items if item['state'] == 'update_available']
        errors = [item for item in items if item['state'] == 'error']
        incompatible = [item for item in items if item['state'] == 'incompatible']
        if available:
            overall = 'update_available'
            message = '；'.join(item['message'] for item in available)
        elif incompatible:
            overall = 'incompatible'
            message = '；'.join(item['message'] for item in incompatible)
        elif errors:
            overall = 'error'
            message = '；'.join(item['message'] for item in errors)
        elif items and all(item['state'] == 'not_installed' for item in items):
            overall = 'up_to_date'
            message = '未安装服务包，无需更新'
        else:
            overall = 'up_to_date'
            message = '服务包均为最新版本'
        latest_versions = [item['latest_version'] for item in available]
        return {
            'channel': SERVICE_PACK_CHANNEL,
            'state': overall,
            'update_available': bool(available),
            'latest_version': ', '.join(latest_versions),
            'message': message,
            'items': items,
        }
    except Exception as exc:  # noqa: BLE001 - 状态查询永不抛
        return {
            'channel': SERVICE_PACK_CHANNEL,
            'state': 'error',
            'update_available': False,
            'latest_version': '',
            'message': f'服务包更新检查失败：{type(exc).__name__}: {exc}',
            'error': f'{type(exc).__name__}: {exc}',
            'items': [],
        }


def update_service_pack(
    pack_id: str,
    *,
    config=None,
    index_path=None,
    manager=None,
    packs_dir=None,
    consent: bool = False,
    stop_service: Callable[[], None] | None = None,
    health_check: Callable[[Path], None] | None = None,
    progress: Callable[[dict], None] | None = None,
    cancel=None,
    gpu: dict | None = None,
    core_version: str | None = None,
) -> dict:
    """更新服务包：停自有服务 → staging → 原子换目录 → 健康检查 → 失败恢复 .backup。"""
    from . import service_pack_host as host
    from realtime_voice_chat.service_pack import ServicePackManager
    from realtime_voice_chat.service_pack_manifest import archive_available

    manifests = host.load_index(index_path)
    manifest = next((item for item in manifests if item.id == str(pack_id or '').strip()), None)
    if manifest is None:
        raise UpdateChannelError('not_found', f'服务包索引里没有 {pack_id}')
    if str(manifest.channel or STABLE_CHANNEL).strip().lower() != STABLE_CHANNEL:
        raise UpdateChannelError('channel', '仅支持 stable 频道的服务包')
    if not archive_available(manifest):
        raise UpdateChannelError(
            'not_published',
            f"「{manifest.title}」的安装包尚未发布，暂时无法一键更新")
    if not consent:
        raise UpdateChannelError('consent_required', '更新服务包前需要确认许可协议与占用空间')
    if manager is None:
        kwargs: dict = {
            'core_version': str(core_version or host.core_version() or APP_VERSION),
        }
        if packs_dir is not None:
            manager = ServicePackManager(packs_dir, **kwargs)
        else:
            manager = host.make_manager(config, index_path=index_path, **kwargs)
    check = health_check if callable(health_check) else _default_pack_health_check(manifest)
    return manager.install_pack(
        manifest,
        consent=True,
        progress=progress,
        cancel=cancel,
        gpu=gpu,
        stop_service=stop_service,
        health_check=check,
    )


# ====================================================================== 插件更新通道（公开核心不 import 私有包）

PLUGIN_CHANNEL = 'plugin'
PLUGIN_API_VERSION = 1
PLUGIN_ID_LIVE = 'dsh-pet-live'
PLUGIN_FEATURE_IDS = {PLUGIN_ID_LIVE: 'live_danmaku'}
PLUGINS_DIR_ENV = 'DSH_PET_PLUGINS_DIR'
PLUGIN_INDEX_ENV = 'DSH_PET_PLUGIN_INDEX'
PLUGIN_PUBLIC_KEY_ENV = 'DSH_PET_PLUGIN_PUBLIC_KEY'
_PLUGIN_ID_RE = re.compile(r'^[a-z0-9][a-z0-9._-]{0,63}$')
_PLUGIN_VERSION_RE = re.compile(r'^\d+(?:\.\d+){0,2}$')
_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
_MAX_PLUGIN_ARCHIVE_BYTES = 512 * 1024 * 1024


class PluginManifestError(ValueError):
    """插件清单无效/不兼容（消息可直接展示给用户）。"""


# ---------------------------------------------------------------------- Ed25519 验签（纯 stdlib）

_ED_P = 2 ** 255 - 19
_ED_L = 2 ** 252 + 27742317777372353535851937790883648493
_ED_D = (-121665 * pow(121666, _ED_P - 2, _ED_P)) % _ED_P
_ED_I = pow(2, (_ED_P - 1) // 4, _ED_P)


def _ed_recover_x(y: int, sign: int):
    if y >= _ED_P:
        return None
    x2 = (y * y - 1) * pow(_ED_D * y * y + 1, _ED_P - 2, _ED_P) % _ED_P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_ED_P + 3) // 8, _ED_P)
    if (x * x - x2) % _ED_P != 0:
        x = (x * _ED_I) % _ED_P
    if (x * x - x2) % _ED_P != 0:
        return None
    if (x & 1) != sign:
        x = _ED_P - x
    return x


def _ed_point_add(p, q):
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = ((y1 - x1) * (y2 - x2)) % _ED_P
    b = ((y1 + x1) * (y2 + x2)) % _ED_P
    c = (2 * _ED_D * t1 * t2) % _ED_P
    d = (2 * z1 * z2) % _ED_P
    e = (b - a) % _ED_P
    f = (d - c) % _ED_P
    g = (d + c) % _ED_P
    h = (b + a) % _ED_P
    return ((e * f) % _ED_P, (g * h) % _ED_P, (f * g) % _ED_P, (e * h) % _ED_P)


def _ed_point_double(p):
    return _ed_point_add(p, p)


def _ed_point_mul(p, scalar: int):
    result = (0, 1, 1, 0)
    addend = p
    while scalar > 0:
        if scalar & 1:
            result = _ed_point_add(result, addend)
        addend = _ed_point_double(addend)
        scalar >>= 1
    return result


_ED_BY = (4 * pow(5, _ED_P - 2, _ED_P)) % _ED_P
_ED_BX = _ed_recover_x(_ED_BY, 0)
_ED_B = (_ED_BX, _ED_BY, 1, (_ED_BX * _ED_BY) % _ED_P)


def _ed_decode_point(data: bytes):
    if len(data) != 32:
        return None
    value = int.from_bytes(data, 'little')
    sign = (value >> 255) & 1
    y = value & ((1 << 255) - 1)
    x = _ed_recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, (x * y) % _ED_P)


def _ed_point_equal(p, q) -> bool:
    return ((p[0] * q[2] - q[0] * p[2]) % _ED_P == 0
            and (p[1] * q[2] - q[1] * p[2]) % _ED_P == 0)


def _ed25519_verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    if len(public_key) != 32 or len(signature) != 64:
        return False
    public_point = _ed_decode_point(public_key)
    r_bytes = signature[:32]
    r_point = _ed_decode_point(r_bytes)
    if public_point is None or r_point is None:
        return False
    s = int.from_bytes(signature[32:], 'little')
    if s >= _ED_L:
        return False
    h = int.from_bytes(hashlib.sha512(r_bytes + public_key + message).digest(), 'little') % _ED_L
    lhs = _ed_point_mul(_ED_B, s)
    rhs = _ed_point_add(r_point, _ed_point_mul(public_point, h))
    return _ed_point_equal(lhs, rhs)


def verify_ed25519_signature(public_key: str | bytes, message: bytes, signature: str | bytes) -> bool:
    """校验 Ed25519 签名；公钥/签名接受 32/64 字节 hex 或 base64。"""
    if isinstance(public_key, bytes):
        key_bytes = public_key
    else:
        key_bytes = _decode_key_material(public_key, 32)
    if isinstance(signature, bytes):
        sig_bytes = signature
    else:
        sig_bytes = _decode_key_material(signature, 64)
    if key_bytes is None or sig_bytes is None:
        return False
    return _ed25519_verify(key_bytes, bytes(message or b''), sig_bytes)


def _decode_key_material(value, expected_len: int) -> bytes | None:
    text = str(value or '').strip()
    if not text:
        return None
    if len(text) == expected_len * 2:
        try:
            raw = bytes.fromhex(text)
            if len(raw) == expected_len:
                return raw
        except ValueError:
            pass
    try:
        raw = base64.b64decode(text, validate=True)
    except Exception:  # noqa: BLE001 - 非法 base64 按无效材料
        return None
    return raw if len(raw) == expected_len else None


def plugin_manifest_signing_bytes(doc: dict) -> bytes:
    """待签名内容：去掉 ``integrity.signature`` 后的规范化 JSON（UTF-8）。"""
    payload = copy.deepcopy(doc) if isinstance(doc, dict) else {}
    integrity = payload.get('integrity')
    if isinstance(integrity, dict):
        integrity.pop('signature', None)
        if not integrity:
            payload.pop('integrity', None)
    return json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')


def check_core_requires(core_requires, core_version: str = APP_VERSION) -> tuple[bool, str]:
    """校验 ``core_requires``（如 ``>=0.1.0,<1.0.0``）与当前主程序版本兼容。"""
    text = str(core_requires or '').strip()
    if not text or text == '*':
        return True, ''
    current = version_parts(core_version)

    def _padded(parts: list[int], width: int) -> list[int]:
        return parts + [0] * max(0, width - len(parts))

    for part in [piece.strip() for piece in text.split(',') if piece.strip()]:
        match = re.match(r'^(>=|<=|==|=|>|<)\s*v?(\d+(?:\.\d+){0,2})$', part)
        if not match:
            return False, f'core_requires 格式无效：{part!r}'
        op, ver = match.group(1), match.group(2)
        target = version_parts(ver)
        width = max(len(current), len(target))
        left, right = _padded(current, width), _padded(target, width)
        ok = {
            '>=': left >= right,
            '<=': left <= right,
            '>': left > right,
            '<': left < right,
            '==': left == right,
            '=': left == right,
        }[op]
        if not ok:
            return False, f'需要主程序版本 {text}，当前为 v{core_version}'
    return True, ''


def _plugin_api_compatible(api_version) -> bool:
    if isinstance(api_version, bool):
        return False
    try:
        if isinstance(api_version, str):
            major = int(api_version.strip().lstrip('vV').split('.')[0])
        else:
            major = int(api_version)
    except (TypeError, ValueError):
        return False
    return major == PLUGIN_API_VERSION


def parse_plugin_manifest(
    doc: dict,
    *,
    core_version: str = APP_VERSION,
    public_key: str | None = None,
    require_signature: bool = False,
) -> dict:
    """校验插件 manifest：license / API 版本 / core 兼容 / 签名格式与可选验签。

    公开核心只校验元数据与签名，不校验商业授权/激活状态，也不 import 插件代码。
    """
    if not isinstance(doc, dict):
        raise PluginManifestError('插件清单必须是 JSON 对象')
    plugin_id = str(doc.get('id') or '').strip()
    if not plugin_id or not _PLUGIN_ID_RE.match(plugin_id):
        raise PluginManifestError(f'插件 id 无效：{plugin_id!r}')
    version = str(doc.get('version') or '').strip().lstrip('vV')
    if not _PLUGIN_VERSION_RE.match(version):
        raise PluginManifestError(f'插件版本号格式无效：{doc.get("version")!r}')
    api_version = doc.get('api_version')
    if not _plugin_api_compatible(api_version):
        raise PluginManifestError(
            f'插件 API 版本不兼容（需要 {PLUGIN_API_VERSION}，插件声明 {api_version!r}）')
    core_requires = str(doc.get('core_requires') or '').strip()
    if not core_requires:
        raise PluginManifestError('插件清单缺少 core_requires')
    compatible, reason = check_core_requires(core_requires, core_version)
    if not compatible:
        raise PluginManifestError(f'插件与当前主程序版本不兼容：{reason}')
    schema_version = doc.get('schema_version')
    if isinstance(schema_version, bool) or not isinstance(schema_version, int) or schema_version < 1:
        raise PluginManifestError(f'插件 schema_version 无效：{schema_version!r}')
    license_doc = doc.get('license')
    if not isinstance(license_doc, dict):
        raise PluginManifestError('插件清单缺少 license 信息')
    if not str(license_doc.get('name') or license_doc.get('type') or '').strip():
        raise PluginManifestError('插件 license 缺少 name/type')
    if 'trial_days' in license_doc:
        trial_days = license_doc.get('trial_days')
        if isinstance(trial_days, bool) or not isinstance(trial_days, int) or trial_days < 0:
            raise PluginManifestError(f'插件 license.trial_days 无效：{trial_days!r}')
    integrity = doc.get('integrity')
    if integrity is not None and not isinstance(integrity, dict):
        raise PluginManifestError('插件 integrity 必须是对象')
    integrity = dict(integrity or {})
    sha256 = str(integrity.get('sha256') or '').strip().lower()
    if sha256 and not _SHA256_RE.match(sha256):
        raise PluginManifestError('插件 integrity.sha256 必须是 64 位十六进制摘要')
    algorithm = str(integrity.get('algorithm') or 'ed25519').strip().lower() or 'ed25519'
    if algorithm != 'ed25519':
        raise PluginManifestError(f'不支持的插件签名算法：{algorithm}')
    signature = str(integrity.get('signature') or '').strip()
    signature_verified = False
    if signature:
        sig_bytes = _decode_key_material(signature, 64)
        if sig_bytes is None:
            raise PluginManifestError('插件签名格式无效（需要 64 字节 Ed25519 签名）')
        key_text = public_key if public_key is not None else os.environ.get(PLUGIN_PUBLIC_KEY_ENV, '')
        key_text = str(key_text or '').strip()
        if key_text:
            if not verify_ed25519_signature(key_text, plugin_manifest_signing_bytes(doc), sig_bytes):
                raise PluginManifestError('插件签名校验失败')
            signature_verified = True
        elif require_signature:
            raise PluginManifestError('未配置插件签名公钥，无法校验签名')
    elif require_signature:
        raise PluginManifestError('插件清单缺少 integrity.signature 签名')
    return {
        'id': plugin_id,
        'name': str(doc.get('name') or plugin_id),
        'version': version,
        'api_version': api_version,
        'core_requires': core_requires,
        'schema_version': schema_version,
        'license': dict(license_doc),
        'integrity': integrity,
        'kind': str(doc.get('kind') or '').strip(),
        'entrypoint': str(doc.get('entrypoint') or '').strip(),
        'feature_id': str(doc.get('feature_id') or '').strip(),
        'capabilities': list(doc.get('capabilities') or []) if isinstance(doc.get('capabilities'), list) else [],
        'signature_verified': signature_verified,
        'raw': copy.deepcopy(doc),
    }


def resolve_plugins_root(config=None, *, plugins_dir=None) -> Path:
    """插件根目录：显式参数 > DSH_PET_PLUGINS_DIR > 配置目录/plugins > 默认数据目录。"""
    if plugins_dir:
        return Path(plugins_dir)
    env = str(os.environ.get(PLUGINS_DIR_ENV) or '').strip()
    if env:
        return Path(env)
    base = getattr(config, 'dir', None) if config is not None and not isinstance(config, dict) else None
    if base:
        return Path(base) / 'plugins'
    if sys.platform == 'win32':
        root = Path(os.environ.get('APPDATA') or Path.home())
    elif sys.platform == 'darwin':
        root = Path.home() / 'Library' / 'Application Support'
    else:
        root = Path.home() / '.config'
    return root / 'dsh-pet-standalone' / 'plugins'


def _plugin_state_enabled(plugin_id: str, root: Path) -> bool:
    """兼容插件宿主可能写入的本地启用标记（只读文件，不 import 插件）。"""
    candidates = [
        root / plugin_id / 'state.json',
        root / plugin_id / 'enabled.json',
        root / 'enabled.json',
    ]
    for path in candidates:
        try:
            if not path.is_file():
                continue
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if path.name == 'state.json' and isinstance(data, dict):
            if isinstance(data.get('enabled'), bool) and data['enabled']:
                return True
            if str(data.get('status') or '').strip().lower() == 'enabled':
                return True
        elif path.name == 'enabled.json' and path.parent == root / plugin_id:
            if data is True:
                return True
            if isinstance(data, dict) and data.get('enabled') is True:
                return True
        elif path.name == 'enabled.json':
            if isinstance(data, list) and plugin_id in data:
                return True
            if isinstance(data, dict) and data.get(plugin_id) is True:
                return True
    try:
        if (root / plugin_id / 'enabled').is_file():
            return True
    except OSError:
        pass
    return False


def plugin_enabled(
    plugin_id: str,
    *,
    config=None,
    plugins_root=None,
    enabled_ids=None,
) -> bool:
    """插件是否已启用（默认关）：功能激活集合 / 显式集合 / 插件本地状态。"""
    plugin_id = str(plugin_id or '').strip()
    if not plugin_id:
        return False
    feature_id = PLUGIN_FEATURE_IDS.get(plugin_id, plugin_id)
    if enabled_ids is not None:
        return plugin_id in set(enabled_ids) or feature_id in set(enabled_ids)
    activation = _config_get(config, 'feature_activation')
    if isinstance(activation, dict) and isinstance(activation.get('enabled'), list):
        enabled_list = [str(item) for item in activation['enabled']]
        if plugin_id in enabled_list or feature_id in enabled_list:
            return True
    plugins_cfg = _config_get(config, 'plugins')
    if isinstance(plugins_cfg, dict):
        entry = plugins_cfg.get(plugin_id)
        if entry is True or (isinstance(entry, dict) and entry.get('enabled') is True):
            return True
    for key in (f'plugin_{plugin_id}_enabled', f'plugins_{plugin_id}_enabled'):
        raw = _config_get(config, key, None)
        if raw is True or str(raw or '').strip().lower() in ('1', 'true', 'yes', 'on'):
            return True
    root = resolve_plugins_root(config, plugins_dir=plugins_root)
    return _plugin_state_enabled(plugin_id, Path(root))


plugins_root = resolve_plugins_root


def list_installed_plugins(
    plugins_root_path: str | os.PathLike | None = None,
    *,
    config=None,
    core_version: str = APP_VERSION,
    public_key: str | None = None,
    require_signature: bool = False,
) -> list[dict]:
    """扫描 ``plugins/<id>/<version>/manifest.json``（只读清单，不 import 插件代码）。"""
    root = Path(plugins_root_path) if plugins_root_path is not None else resolve_plugins_root(config)
    try:
        if not root.is_dir():
            return []
        id_dirs = sorted(root.iterdir(), key=lambda item: item.name)
    except OSError:
        return []
    result: list[dict] = []
    for id_dir in id_dirs:
        if not id_dir.is_dir() or id_dir.name.startswith('.'):
            continue
        plugin_id = id_dir.name
        versions: list[dict] = []
        try:
            version_dirs = sorted(id_dir.iterdir(), key=lambda item: item.name)
        except OSError:
            continue
        for ver_dir in version_dirs:
            if not ver_dir.is_dir() or ver_dir.name.startswith('.'):
                continue
            manifest_file = ver_dir / 'manifest.json'
            if not manifest_file.is_file():
                continue
            raw = None
            error = ''
            try:
                raw = json.loads(manifest_file.read_text(encoding='utf-8'))
            except (OSError, ValueError) as exc:
                error = f'插件清单无法解析：{exc}'
            versions.append({
                'id': plugin_id,
                'version': ver_dir.name,
                'dir': str(ver_dir),
                'manifest_file': str(manifest_file),
                'manifest': raw,
                'error': error,
            })
        if not versions:
            continue
        versions.sort(key=lambda item: version_parts(item['version']))
        latest = versions[-1]
        error = str(latest.get('error') or '')
        parsed = None
        if not error:
            try:
                parsed = parse_plugin_manifest(
                    latest['manifest'],
                    core_version=core_version,
                    public_key=public_key,
                    require_signature=require_signature,
                )
            except PluginManifestError as exc:
                error = str(exc)
        result.append({
            'id': plugin_id,
            'version': latest['version'],
            'dir': latest['dir'],
            'manifest': parsed,
            'raw_manifest': latest['manifest'],
            'valid': bool(parsed) and not error,
            'error': error,
            'versions': [item['version'] for item in versions],
        })
    return result


def installed_plugin(
    plugins_root_path: str | os.PathLike | None = None,
    plugin_id: str = '',
    *,
    config=None,
    core_version: str = APP_VERSION,
    public_key: str | None = None,
    require_signature: bool = False,
) -> dict | None:
    plugin_id = str(plugin_id or '').strip()
    for item in list_installed_plugins(
        plugins_root_path,
        config=config,
        core_version=core_version,
        public_key=public_key,
        require_signature=require_signature,
    ):
        if item['id'] == plugin_id:
            return item
    return None


def load_plugin_index(index_path: str | os.PathLike) -> list[dict]:
    path = Path(index_path)
    data = json.loads(path.read_text(encoding='utf-8'))
    if isinstance(data, dict):
        items = data.get('plugins')
    else:
        items = data
    if not isinstance(items, list):
        raise ValueError('插件索引缺少 plugins 列表')
    return [item for item in items if isinstance(item, dict)]


def inspect_plugin_package(package_path: str | os.PathLike) -> dict:
    """读取插件包（目录/zip/单个 manifest.json）内清单，不执行插件代码。"""
    path = Path(package_path)
    if not path.exists():
        raise UpdateChannelError('missing', f'找不到插件包：{path}')
    if path.is_dir():
        manifest_file = path / 'manifest.json'
        if not manifest_file.is_file():
            raise UpdateChannelError('invalid_package', '插件包目录缺少 manifest.json')
        try:
            raw = json.loads(manifest_file.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise UpdateChannelError('invalid_package', f'插件清单无法解析：{exc}') from exc
        return {'manifest': raw, 'path': str(path), 'kind': 'directory'}
    if path.suffix.lower() == '.json':
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise UpdateChannelError('invalid_package', f'插件清单无法解析：{exc}') from exc
        return {'manifest': raw, 'path': str(path), 'kind': 'manifest'}
    if path.suffix.lower() != '.zip':
        raise UpdateChannelError('invalid_package', '插件包必须是目录、zip 或 manifest.json')
    try:
        zf = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise UpdateChannelError('invalid_package', f'插件包不是有效的 zip 文件：{exc}') from exc
    with zf:
        names = [info.filename.replace('\\', '/') for info in zf.infolist() if not info.is_dir()]
        target = 'manifest.json' if 'manifest.json' in names else ''
        if not target:
            for name in names:
                parts = name.split('/')
                if len(parts) == 2 and parts[1] == 'manifest.json':
                    target = name
                    break
        if not target:
            raise UpdateChannelError('invalid_package', '插件包内缺少 manifest.json 清单')
        info = zf.getinfo(target)
        if info.file_size > _MAX_MANIFEST_BYTES:
            raise UpdateChannelError('invalid_package', '插件包清单过大')
        try:
            raw = json.loads(zf.read(target).decode('utf-8'))
        except (ValueError, UnicodeDecodeError) as exc:
            raise UpdateChannelError('invalid_package', f'插件清单无法解析：{exc}') from exc
    return {'manifest': raw, 'path': str(path), 'kind': 'zip'}


def _norm_plugin_zip_name(raw: str) -> list[str]:
    name = str(raw or '').replace('\\', '/')
    if '\x00' in name:
        raise UpdateChannelError('invalid_package', '插件包内文件名非法')
    if name.startswith('/') or ':' in name.split('/')[0]:
        raise UpdateChannelError('invalid_package', f'插件包包含绝对路径条目：{raw!r}')
    parts = [part for part in name.split('/') if part not in ('', '.')]
    if any(part == '..' for part in parts):
        raise UpdateChannelError('invalid_package', f'插件包包含越界路径条目：{raw!r}')
    return parts


def _extract_plugin_package(package_path: Path, kind: str, staging: Path) -> None:
    staging.mkdir(parents=True, exist_ok=True)
    if kind == 'directory':
        base_resolved = staging.resolve()
        for item in package_path.rglob('*'):
            rel = item.relative_to(package_path)
            target = staging / rel
            if item.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if item.is_symlink():
                raise UpdateChannelError('invalid_package', f'插件包包含符号链接：{rel}')
            resolved = target.resolve()
            if os.path.commonpath([str(base_resolved), str(resolved)]) != str(base_resolved):
                raise UpdateChannelError('invalid_package', f'插件包包含越界路径条目：{rel}')
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
        return
    if kind != 'zip':
        raise UpdateChannelError('invalid_package', '插件包必须是目录或 zip')
    base_resolved = staging.resolve()
    total_bytes = 0
    try:
        zf = zipfile.ZipFile(package_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise UpdateChannelError('invalid_package', f'插件包不是有效的 zip 文件：{exc}') from exc
    with zf:
        entries = [(info, _norm_plugin_zip_name(info.filename)) for info in zf.infolist()]
        file_parts = [parts for info, parts in entries if parts and not info.is_dir()]
        has_root_manifest = any(parts == ['manifest.json'] for parts in file_parts)
        common_root = ''
        if not has_root_manifest and file_parts and all(len(parts) >= 2 for parts in file_parts):
            first = file_parts[0][0]
            if all(parts[0] == first for parts in file_parts):
                common_root = first
        for info, parts in entries:
            if not parts:
                continue
            if common_root and parts[0] == common_root:
                parts = parts[1:]
            if not parts:
                continue
            target = staging.joinpath(*parts)
            resolved = target.resolve()
            if os.path.commonpath([str(base_resolved), str(resolved)]) != str(base_resolved):
                raise UpdateChannelError('invalid_package', f'插件包包含越界路径条目：{info.filename!r}')
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise UpdateChannelError('invalid_package', f'插件包包含符号链接条目：{info.filename!r}')
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            total_bytes += max(0, int(info.file_size or 0))
            if total_bytes > _MAX_PLUGIN_ARCHIVE_BYTES:
                raise UpdateChannelError('invalid_package', '插件包解压后体积超过安全上限')
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with zf.open(info) as src, open(target, 'wb') as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
            except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
                raise UpdateChannelError('invalid_package', f'解压插件包失败：{exc}') from exc


def evaluate_plugin_update(
    installed: dict,
    candidate_doc: dict | None,
    *,
    core_version: str = APP_VERSION,
    public_key: str | None = None,
    require_signature: bool = False,
) -> dict:
    """评估单个已装插件的更新状态（不修改磁盘）。"""
    plugin_id = str(installed.get('id') or '')
    installed_version = str(installed.get('version') or '')
    base = {
        'plugin_id': plugin_id,
        'installed_version': installed_version,
        'latest_version': '',
        'update_available': False,
        'can_update': False,
        'manifest': None,
    }
    if not installed.get('valid'):
        return {
            **base,
            'state': 'error',
            'message': f"插件「{plugin_id}」清单无效：{installed.get('error') or '未知原因'}",
        }
    if candidate_doc is None:
        return {
            **base,
            'state': 'up_to_date',
            'message': f"插件「{plugin_id}」已安装 v{installed_version}（未配置插件更新源）",
        }
    try:
        manifest = parse_plugin_manifest(
            candidate_doc,
            core_version=core_version,
            public_key=public_key,
            require_signature=require_signature,
        )
    except PluginManifestError as exc:
        text = str(exc)
        state = 'incompatible' if ('不兼容' in text or 'license' in text or '签名' in text) else 'error'
        return {
            **base,
            'state': state,
            'message': f"插件「{plugin_id}」新版本校验失败：{exc}",
        }
    latest_version = str(manifest['version'])
    if is_newer(latest_version, installed_version):
        return {
            **base,
            'state': 'update_available',
            'latest_version': latest_version,
            'update_available': True,
            'can_update': True,
            'manifest': manifest,
            'message': (f"发现插件「{manifest['name']}」新版本 v{latest_version}"
                        f"（当前 v{installed_version}）"),
        }
    return {
        **base,
        'state': 'up_to_date',
        'latest_version': latest_version,
        'manifest': manifest,
        'message': f"插件「{manifest['name']}」已是最新版本 v{installed_version}",
    }


def install_plugin_package(
    package_path: str | os.PathLike,
    *,
    plugins_dir=None,
    plugins_root=None,
    config=None,
    core_version: str = APP_VERSION,
    public_key: str | None = None,
    require_signature: bool = False,
    enabled_ids=None,
    signature: str | None = None,
    expected_sha256: str | None = None,
    force: bool = False,
) -> dict:
    """更新已安装且已启用的插件到 ``plugins/<id>/<version>/``。

    - 只更新已安装/已启用的插件（未安装或未启用直接拒绝，不改动任何目录）；
    - 校验 manifest 的 license / API 版本 / core 兼容 / 签名；
    - 仅使用 stdlib 解压/换目录，保留旧版本目录，绝不 import 插件代码。
    """
    if plugins_dir is None and plugins_root is not None:
        plugins_dir = plugins_root
    root = resolve_plugins_root(config, plugins_dir=plugins_dir)
    package = Path(package_path)
    if expected_sha256:
        digest = hashlib.sha256()
        try:
            with open(package, 'rb') as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b''):
                    digest.update(chunk)
        except OSError as exc:
            raise UpdateChannelError('invalid_package', f'无法读取插件包：{exc}') from exc
        if digest.hexdigest().lower() != str(expected_sha256).strip().lower():
            raise UpdateChannelError('checksum', '插件包 SHA256 校验失败')
    inspected = inspect_plugin_package(package)
    raw_doc = inspected.get('manifest')
    if signature is not None:
        if not isinstance(raw_doc, dict):
            raise UpdateChannelError('invalid_package', '插件清单无效')
        if public_key is None:
            public_key = os.environ.get(PLUGIN_PUBLIC_KEY_ENV, '') or None
        if not public_key:
            raise UpdateChannelError('signature_required', '未配置插件签名公钥，无法校验签名')
        if not verify_ed25519_signature(public_key, plugin_manifest_signing_bytes(raw_doc), signature):
            raise UpdateChannelError('signature_invalid', '插件签名校验失败')
    try:
        manifest = parse_plugin_manifest(
            raw_doc,
            core_version=core_version,
            public_key=public_key,
            require_signature=require_signature,
        )
    except PluginManifestError as exc:
        raise UpdateChannelError('invalid_manifest', str(exc)) from exc
    plugin_id = manifest['id']
    existing = installed_plugin(
        root,
        plugin_id,
        core_version=core_version,
        public_key=public_key,
        require_signature=require_signature,
    )
    if existing is None:
        raise UpdateChannelError('not_installed', f"插件「{manifest['name']}」尚未安装，仅支持更新已安装插件")
    if not plugin_enabled(plugin_id, config=config, plugins_root=root, enabled_ids=enabled_ids):
        raise UpdateChannelError('plugin_disabled', f"插件「{manifest['name']}」未启用，跳过更新")
    installed_version = str(existing.get('version') or '')
    new_version = str(manifest['version'])
    if not force and not is_newer(new_version, installed_version):
        return {
            'ok': True,
            'status': 'up_to_date',
            'plugin_id': plugin_id,
            'version': installed_version,
            'latest_version': new_version,
            'previous_version': installed_version,
            'dir': str(existing.get('dir') or ''),
            'message': f"插件「{manifest['name']}」已是最新版本 v{installed_version}",
            'manifest': manifest,
        }
    target_parent = root / plugin_id
    target = target_parent / new_version
    staging_root = root / '.staging'
    staging = staging_root / f'{plugin_id}-{new_version}-{uuid.uuid4().hex[:8]}'
    backup: Path | None = None
    try:
        _extract_plugin_package(package, str(inspected.get('kind') or ''), staging)
        staged_manifest_file = staging / 'manifest.json'
        if not staged_manifest_file.is_file():
            raise UpdateChannelError('invalid_package', '插件包缺少 manifest.json 清单')
        try:
            staged_doc = json.loads(staged_manifest_file.read_text(encoding='utf-8'))
            staged_manifest = parse_plugin_manifest(
                staged_doc,
                core_version=core_version,
                public_key=public_key,
                require_signature=require_signature,
            )
        except (OSError, ValueError, PluginManifestError) as exc:
            raise UpdateChannelError('invalid_package', f'插件包内清单无效：{exc}') from exc
        if staged_manifest['id'] != plugin_id or staged_manifest['version'] != new_version:
            raise UpdateChannelError(
                'invalid_package',
                f"插件包内清单与声明不一致（{staged_manifest['id']}@{staged_manifest['version']} "
                f"≠ {plugin_id}@{new_version}）")
        entrypoint = str(staged_manifest.get('entrypoint') or '')
        if entrypoint:
            try:
                from .plugin_api import split_entrypoint
                kind, target_ref, _attr = split_entrypoint(entrypoint)
            except Exception:
                kind, target_ref = 'path', entrypoint
            if kind == 'module':
                module_path = staging.joinpath(*str(target_ref).split('.'))
                entry_target = module_path.with_suffix('.py')
                if not entry_target.is_file():
                    entry_target = module_path / '__init__.py'
            else:
                entry_target = staging / str(target_ref).replace('/', os.sep)
            if not entry_target.is_file():
                raise UpdateChannelError('invalid_package', f'插件包缺少入口文件 {entrypoint}')
        target_parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            backup = target_parent / f'{new_version}.backup-{uuid.uuid4().hex[:6]}'
            os.replace(target, backup)
        try:
            os.replace(staging, target)
        except OSError as exc:
            if backup is not None and backup.exists() and not target.exists():
                try:
                    os.replace(backup, target)
                    backup = None
                except OSError:
                    pass
            raise UpdateChannelError('install_failed', f'无法写入插件目录（文件可能被占用）：{exc}') from exc
        if backup is not None:
            shutil.rmtree(backup, ignore_errors=True)
            backup = None
    except Exception:
        try:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
        except OSError:
            pass
        if backup is not None and backup.exists() and not target.exists():
            try:
                os.replace(backup, target)
            except OSError:
                pass
        raise
    return {
        'ok': True,
        'status': 'updated',
        'plugin_id': plugin_id,
        'version': new_version,
        'latest_version': new_version,
        'previous_version': installed_version,
        'dir': str(target),
        'message': (f"插件「{manifest['name']}」已更新到 v{new_version}"
                    f"（上一版 v{installed_version} 已保留）"),
        'manifest': manifest,
    }


def plugin_updates(
    *,
    config=None,
    plugins_dir=None,
    plugins_root=None,
    index_path=None,
    core_version: str = APP_VERSION,
    public_key: str | None = None,
    require_signature: bool = False,
    enabled_ids=None,
) -> dict:
    """检查已安装插件的更新状态（仅已启用插件参与更新）。"""
    if plugins_dir is None and plugins_root is not None:
        plugins_dir = plugins_root
    root = resolve_plugins_root(config, plugins_dir=plugins_dir)
    installed = list_installed_plugins(
        root,
        core_version=core_version,
        public_key=public_key,
        require_signature=require_signature,
    )
    if not installed:
        return {
            'channel': PLUGIN_CHANNEL,
            'state': 'up_to_date',
            'update_available': False,
            'latest_version': '',
            'message': '未安装插件，无需更新',
            'items': [],
        }
    resolved_index = index_path or os.environ.get(PLUGIN_INDEX_ENV, '')
    candidates: dict[str, dict] = {}
    if resolved_index:
        try:
            for doc in load_plugin_index(resolved_index):
                candidate_id = str(doc.get('id') or '').strip()
                if candidate_id:
                    candidates[candidate_id] = doc
        except Exception as exc:  # noqa: BLE001 - 索引失败返回可读错误
            message = f'插件更新索引无法读取：{type(exc).__name__}: {exc}'
            return {
                'channel': PLUGIN_CHANNEL,
                'state': 'error',
                'update_available': False,
                'latest_version': '',
                'message': message,
                'error': message,
                'items': [],
            }
    items: list[dict] = []
    for item in installed:
        plugin_id = item['id']
        enabled = plugin_enabled(
            plugin_id, config=config, plugins_root=root, enabled_ids=enabled_ids)
        base = {
            'plugin_id': plugin_id,
            'installed_version': item.get('version', ''),
            'enabled': enabled,
            'dir': item.get('dir', ''),
        }
        if not enabled:
            items.append({
                **base,
                'state': 'disabled',
                'latest_version': '',
                'update_available': False,
                'can_update': False,
                'message': f"插件「{plugin_id}」已安装 v{item.get('version', '')}，但未启用，跳过更新",
            })
            continue
        evaluated = evaluate_plugin_update(
            item,
            candidates.get(plugin_id),
            core_version=core_version,
            public_key=public_key,
            require_signature=require_signature,
        )
        items.append({**base, **{k: v for k, v in evaluated.items() if k != 'plugin_id'}})
    available = [item for item in items if item['state'] == 'update_available']
    errors = [item for item in items if item['state'] in ('error', 'incompatible')]
    if available:
        overall = 'update_available'
        message = '；'.join(item['message'] for item in available)
    elif all(item['state'] == 'disabled' for item in items):
        overall = 'disabled'
        message = '已安装插件均未启用，不执行更新'
    elif errors:
        overall = errors[0]['state']
        message = '；'.join(item['message'] for item in errors)
    else:
        overall = 'up_to_date'
        message = '；'.join(item['message'] for item in items)
    latest_versions = [str(item.get('latest_version') or '') for item in available]
    return {
        'channel': PLUGIN_CHANNEL,
        'state': overall,
        'update_available': bool(available),
        'latest_version': ', '.join(version for version in latest_versions if version),
        'message': message,
        'items': items,
    }


# ====================================================================== 三通道统一状态与缓存/退避

APP_CHANNEL = 'app'
CHANNELS = (APP_CHANNEL, SERVICE_PACK_CHANNEL, PLUGIN_CHANNEL)
CHANNEL_LABELS = {
    APP_CHANNEL: '应用更新',
    SERVICE_PACK_CHANNEL: '服务包更新',
    PLUGIN_CHANNEL: '插件更新',
}
STATE_LABELS = {
    'up_to_date': '已是最新',
    'update_available': '有可用更新',
    'error': '检查失败',
    'disabled': '未启用',
    'not_configured': '未配置',
    'incompatible': '不兼容',
    'unavailable': '暂不可用',
    'started': '已开始',
    'skipped': '已跳过',
}


@dataclass
class UpdateChannelStatus:
    """单个更新通道的可读状态（``to_dict`` 可 JSON 缓存/跨进程传递）。"""

    channel: str
    state: str
    message: str = ''
    current_version: str = ''
    latest_version: str = ''
    error: str = ''
    retry_after: float = 0.0
    cached: bool = False
    checked_at: float = 0.0
    update_available: bool = False
    can_update: bool = False
    details: dict = field(default_factory=dict)

    @property
    def channel_label(self) -> str:
        return CHANNEL_LABELS.get(self.channel, self.channel)

    @property
    def state_label(self) -> str:
        return STATE_LABELS.get(self.state, self.state)

    @property
    def text(self) -> str:
        line = f'{self.channel_label}：{self.message or self.state_label}'
        if self.state == 'error' and self.retry_after > 0:
            line += f'（{int(self.retry_after)} 秒后可重试）'
        return line

    def to_dict(self) -> dict:
        return {
            'channel': self.channel,
            'state': self.state,
            'message': self.message,
            'current_version': self.current_version,
            'latest_version': self.latest_version,
            'error': self.error,
            'retry_after': float(self.retry_after or 0.0),
            'cached': bool(self.cached),
            'checked_at': float(self.checked_at or 0.0),
            'update_available': bool(self.update_available),
            'can_update': bool(self.can_update),
            'details': dict(self.details or {}),
        }

    @classmethod
    def from_dict(cls, data: dict) -> 'UpdateChannelStatus':
        data = data if isinstance(data, dict) else {}
        return cls(
            channel=str(data.get('channel') or ''),
            state=str(data.get('state') or 'error'),
            message=str(data.get('message') or ''),
            current_version=str(data.get('current_version') or ''),
            latest_version=str(data.get('latest_version') or ''),
            error=str(data.get('error') or ''),
            retry_after=float(data.get('retry_after') or 0.0),
            cached=bool(data.get('cached', False)),
            checked_at=float(data.get('checked_at') or 0.0),
            update_available=bool(data.get('update_available', False)),
            can_update=bool(data.get('can_update', False)),
            details=dict(data.get('details') or {}) if isinstance(data.get('details'), dict) else {},
        )


def format_channel_status(status) -> str:
    if isinstance(status, UpdateChannelStatus):
        return status.text
    if isinstance(status, dict):
        return UpdateChannelStatus.from_dict(status).text
    return str(status or '')


def format_channel_statuses(statuses) -> str:
    if isinstance(statuses, dict):
        ordered = [statuses[key] for key in CHANNELS if key in statuses]
        ordered += [value for key, value in statuses.items() if key not in CHANNELS]
    else:
        ordered = list(statuses or [])
    return '\n'.join(format_channel_status(item) for item in ordered)


class UpdateManager:
    """统一查询应用/服务包/插件三通道；每通道独立缓存与失败退避，互不覆盖。"""

    def __init__(
        self,
        *,
        config=None,
        cache_dir=None,
        packs_index=None,
        packs_manager=None,
        plugins_dir=None,
        plugins_root=None,
        plugin_index=None,
        include_chat: bool = True,
        channel: str = STABLE_CHANNEL,
        success_ttl: float = 6 * 3600.0,
        error_backoff_base: float = 60.0,
        error_backoff_max: float = 3600.0,
        clock: Callable[[], float] | None = None,
        app_fetcher: Callable[..., dict | None] | None = None,
        app_downloader: Callable[..., str | os.PathLike] | None = None,
        core_version: str | None = None,
        public_key: str | None = None,
        require_plugin_signature: bool = False,
    ):
        normalized_channel = str(channel or STABLE_CHANNEL).strip().lower() or STABLE_CHANNEL
        if normalized_channel != STABLE_CHANNEL:
            raise ValueError(f'更新频道仅支持 {STABLE_CHANNEL}：{channel!r}')
        self.config = config
        self.channel = STABLE_CHANNEL
        self.cache_dir = Path(cache_dir) if cache_dir else update_cache_dir(
            getattr(config, 'dir', None) if config is not None and not isinstance(config, dict) else None)
        self.packs_index = packs_index
        self.packs_manager = packs_manager
        self.plugins_dir = plugins_dir if plugins_dir is not None else plugins_root
        self.plugin_index = plugin_index
        self.include_chat = bool(include_chat)
        self.success_ttl = max(0.0, float(success_ttl))
        self.error_backoff_base = max(0.0, float(error_backoff_base))
        self.error_backoff_max = max(0.0, float(error_backoff_max))
        self.core_version = str(core_version or APP_VERSION)
        self.public_key = public_key
        self.require_plugin_signature = bool(require_plugin_signature)
        self._clock = clock or time.time
        self._app_fetcher = app_fetcher or (
            lambda timeout=5.0: latest_release(timeout=timeout, channel=STABLE_CHANNEL))
        self._app_downloader = app_downloader or download_app_update
        self._lock = threading.RLock()
        self._cache = self._load_cache()

    # ------------------------------------------------------------------ 缓存/退避

    @property
    def cache_path(self) -> Path:
        return self.cache_dir / UPDATE_CHANNELS_FILENAME

    def _load_cache(self) -> dict:
        default = {'schema': UPDATE_CHANNELS_CACHE_SCHEMA, 'channels': {}}
        try:
            raw = json.loads(self.cache_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return default
        if not isinstance(raw, dict) or not isinstance(raw.get('channels'), dict):
            return default
        return {'schema': UPDATE_CHANNELS_CACHE_SCHEMA, 'channels': dict(raw['channels'])}

    def _save_cache(self) -> None:
        try:
            _atomic_write_json(self.cache_path, self._cache)
        except (OSError, TypeError, ValueError):
            pass

    def _store_status(self, channel: str, status: UpdateChannelStatus, *, failure: bool) -> None:
        now = float(self._clock())
        with self._lock:
            previous = self._cache['channels'].get(channel)
            previous = previous if isinstance(previous, dict) else {}
            failure_count = int(previous.get('failure_count') or 0) + 1 if failure else 0
            if failure:
                delay = min(
                    self.error_backoff_base * (2 ** max(0, failure_count - 1)),
                    self.error_backoff_max,
                )
                retry_after = delay
                expires_at = now + delay
            else:
                retry_after = 0.0
                expires_at = now + self.success_ttl
            status.checked_at = now
            status.cached = False
            status.retry_after = retry_after
            self._cache['channels'][channel] = {
                'status': status.to_dict(),
                'failure_count': failure_count,
                'expires_at': expires_at,
                'retry_after': retry_after,
                'checked_at': now,
            }
            self._save_cache()

    def _cached_status(self, channel: str, *, allow_expired: bool = False):
        with self._lock:
            entry = self._cache['channels'].get(channel)
            entry = copy.deepcopy(entry) if isinstance(entry, dict) else None
        if entry is None:
            return None
        status = UpdateChannelStatus.from_dict(entry.get('status') or {})
        if not status.channel:
            status.channel = channel
        status.cached = True
        now = float(self._clock())
        expires_at = float(entry.get('expires_at') or 0.0)
        if not allow_expired and expires_at <= now:
            return None
        if status.state == 'error':
            status.retry_after = max(0.0, expires_at - now)
        else:
            status.retry_after = 0.0
        return status

    def cached_status(self, channel: str) -> UpdateChannelStatus | None:
        return self._cached_status(self._normalize_channel(channel), allow_expired=True)

    def invalidate(self, channel: str | None = None) -> None:
        with self._lock:
            if channel is None:
                self._cache['channels'].clear()
            else:
                self._cache['channels'].pop(self._normalize_channel(channel), None)
            self._save_cache()

    def _normalize_channel(self, channel: str) -> str:
        text = str(channel or '').strip().lower()
        aliases = {'app_update': APP_CHANNEL, 'packs': SERVICE_PACK_CHANNEL,
                   'service_packs': SERVICE_PACK_CHANNEL, 'plugins': PLUGIN_CHANNEL}
        text = aliases.get(text, text)
        if text not in CHANNELS:
            raise ValueError(f'未知更新通道：{channel!r}')
        return text

    # ------------------------------------------------------------------ 查询入口

    def check(self, channel: str, *, force: bool = False, **kwargs) -> UpdateChannelStatus:
        channel = self._normalize_channel(channel)
        if not force:
            cached = self._cached_status(channel)
            if cached is not None:
                return cached
        try:
            if channel == APP_CHANNEL:
                status = self._check_app()
            elif channel == SERVICE_PACK_CHANNEL:
                status = self._check_service_pack(**kwargs)
            else:
                status = self._check_plugin(**kwargs)
            if not isinstance(status, UpdateChannelStatus):
                status = UpdateChannelStatus(**status)
        except Exception as exc:  # noqa: BLE001 - 单通道异常转可读错误并进入退避
            message = f"{CHANNEL_LABELS.get(channel, channel)}检查失败：{exc}"
            status = UpdateChannelStatus(
                channel=channel,
                state='error',
                message=message,
                error=f'{type(exc).__name__}: {exc}',
            )
            self._store_status(channel, status, failure=True)
            return status
        self._store_status(channel, status, failure=(status.state == 'error'))
        return status

    def status(self, channel: str, *, force: bool = False, **kwargs) -> UpdateChannelStatus:
        return self.check(channel, force=force, **kwargs)

    def check_all(self, *, force: bool = False) -> dict[str, UpdateChannelStatus]:
        result: dict[str, UpdateChannelStatus] = {}
        for channel in CHANNELS:
            try:
                result[channel] = self.check(channel, force=force)
            except Exception as exc:  # noqa: BLE001 - 三通道彼此隔离
                result[channel] = UpdateChannelStatus(
                    channel=channel,
                    state='error',
                    message=f"{CHANNEL_LABELS.get(channel, channel)}检查失败：{exc}",
                    error=f'{type(exc).__name__}: {exc}',
                )
        return result

    def all_statuses(self, *, force: bool = False) -> dict[str, UpdateChannelStatus]:
        return self.check_all(force=force)

    def summary_text(self, *, force: bool = False) -> str:
        return format_channel_statuses(self.check_all(force=force))

    def _check_app(self) -> UpdateChannelStatus:
        try:
            release = _invoke_fetcher(self._app_fetcher, 5.0)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f'无法连接更新服务：{exc}') from exc
        if release is None or not isinstance(release, dict):
            raise RuntimeError('无法连接更新服务')
        channel = str(release.get('channel') or STABLE_CHANNEL).strip().lower() or STABLE_CHANNEL
        if channel != STABLE_CHANNEL:
            return UpdateChannelStatus(
                channel=APP_CHANNEL,
                state='up_to_date',
                current_version=APP_VERSION,
                message='仅支持 stable 更新频道，已忽略非 stable 版本。',
                details={'release': release, 'auto_update_enabled': auto_update_enabled(self.config)},
            )
        tag = str(release.get('version') or '').strip().lstrip('vV')
        if not tag:
            raise RuntimeError('更新清单缺少版本号')
        auto_enabled = auto_update_enabled(self.config)
        if not is_newer(tag):
            return UpdateChannelStatus(
                channel=APP_CHANNEL,
                state='up_to_date',
                current_version=APP_VERSION,
                latest_version=tag,
                message=f'已是最新版本（v{APP_VERSION}）',
                details={
                    'release': release,
                    'html_url': str(release.get('html_url') or REPO_URL),
                    'notes': str(release.get('notes') or ''),
                    'auto_update_enabled': auto_enabled,
                },
            )
        asset = select_windows_installer(release, include_chat=self.include_chat)
        integrity_ready = bool(
            asset and asset.get('size') is not None and asset.get('sha256'))
        message = f'发现新版本 v{tag}（当前 v{APP_VERSION}）'
        if asset is None:
            message += '，但没有找到匹配的 Windows 安装包'
        elif not integrity_ready:
            message += '，但安装包缺少完整性校验信息'
        return UpdateChannelStatus(
            channel=APP_CHANNEL,
            state='update_available',
            current_version=APP_VERSION,
            latest_version=tag,
            message=message,
            update_available=True,
            can_update=integrity_ready,
            details={
                'release': release,
                'asset': asset,
                'html_url': str(release.get('html_url') or REPO_URL),
                'notes': str(release.get('notes') or ''),
                'auto_update_enabled': auto_enabled,
            },
        )

    def _check_service_pack(self, **kwargs) -> UpdateChannelStatus:
        summary = service_pack_updates(
            config=self.config,
            index_path=self.packs_index,
            core_version=self.core_version,
            gpu=kwargs.get('gpu'),
            disk_free_mb=kwargs.get('disk_free_mb'),
            manager=kwargs.get('manager', self.packs_manager),
            packs_dir=kwargs.get('packs_dir'),
        )
        state = str(summary.get('state') or 'up_to_date')
        return UpdateChannelStatus(
            channel=SERVICE_PACK_CHANNEL,
            state=state,
            message=str(summary.get('message') or ''),
            latest_version=str(summary.get('latest_version') or ''),
            error=str(summary.get('error') or '') if state == 'error' else '',
            update_available=bool(summary.get('update_available')),
            can_update=bool(summary.get('update_available')),
            details={'items': list(summary.get('items') or [])},
        )

    def _check_plugin(self, **kwargs) -> UpdateChannelStatus:
        summary = plugin_updates(
            config=self.config,
            plugins_dir=self.plugins_dir,
            index_path=self.plugin_index,
            core_version=self.core_version,
            public_key=self.public_key,
            require_signature=self.require_plugin_signature,
            enabled_ids=kwargs.get('enabled_ids'),
        )
        state = str(summary.get('state') or 'up_to_date')
        return UpdateChannelStatus(
            channel=PLUGIN_CHANNEL,
            state=state,
            message=str(summary.get('message') or ''),
            latest_version=str(summary.get('latest_version') or ''),
            error=str(summary.get('error') or '') if state == 'error' else '',
            update_available=bool(summary.get('update_available')),
            can_update=bool(summary.get('update_available')),
            details={'items': list(summary.get('items') or [])},
        )

    # ------------------------------------------------------------------ 执行入口

    def install_app_update(
        self,
        release: dict | None = None,
        *,
        progress=None,
        launcher: Callable[[str], None] | None = None,
    ) -> dict:
        if release is None:
            status = self.check(APP_CHANNEL)
            release = (status.details or {}).get('release')
            if not isinstance(release, dict):
                raise UpdateChannelError('no_release', '没有可用的更新信息，请先检查更新')
        tag = str(release.get('version') or '').strip().lstrip('vV')
        path = self._app_downloader(
            release, self.cache_dir, include_chat=self.include_chat, progress=progress)
        state = launch_update_install(
            path, tag, cache_dir=self.cache_dir, current_version=APP_VERSION, launcher=launcher)
        self.invalidate(APP_CHANNEL)
        return {
            'ok': True,
            'version': tag,
            'installer': str(Path(path).resolve()),
            'state': state,
            'message': f'已准备更新到 v{tag}',
        }

    def update_service_pack(self, pack_id: str, **kwargs) -> dict:
        kwargs.setdefault('config', self.config)
        kwargs.setdefault('index_path', self.packs_index)
        kwargs.setdefault('core_version', self.core_version)
        if self.packs_manager is not None:
            kwargs.setdefault('manager', self.packs_manager)
        result = update_service_pack(pack_id, **kwargs)
        self.invalidate(SERVICE_PACK_CHANNEL)
        return result

    def update_plugin(self, package_path, **kwargs) -> dict:
        kwargs.setdefault('config', self.config)
        kwargs.setdefault('plugins_dir', self.plugins_dir)
        kwargs.setdefault('core_version', self.core_version)
        kwargs.setdefault('public_key', self.public_key)
        kwargs.setdefault('require_signature', self.require_plugin_signature)
        result = install_plugin_package(package_path, **kwargs)
        self.invalidate(PLUGIN_CHANNEL)
        return result

    def auto_update(self, *, idle: bool, service_running: bool, **kwargs) -> dict:
        kwargs.setdefault('config', self.config)
        kwargs.setdefault('cache_dir', self.cache_dir)
        kwargs.setdefault('include_chat', self.include_chat)
        return maybe_auto_update(idle=idle, service_running=service_running, **kwargs)
