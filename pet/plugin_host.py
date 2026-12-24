# -*- coding: utf-8 -*-
"""插件宿主（公开核心侧）：发现、校验、启用、加载、生命周期与状态持久化。

纯 stdlib + ``pet`` 内部模块（零 Qt），不 import 任何私有插件包；**未手动启用前
绝不 import 插件代码**（发现阶段只读 ``manifest.json`` 与文件哈希）。

目录约定：

- 插件目录：``%LOCALAPPDATA%\\dsh-pet-standalone\\plugins\\<id>\\<version>\\``，
  开发可用环境变量 ``DSH_PET_PLUGINS_DIR`` 覆盖；
- 启用状态：``plugins.json``（默认 ``%LOCALAPPDATA%\\dsh-pet-standalone\\plugins.json``，
  可用 ``state_path`` 覆盖）；只存启用标记、已启用功能与插件配置，不写主程序
  ``config.json``，密钥走插件 keyring 命名空间；
- 完整性：插件包目录内除根 ``manifest.json`` 外的文件（忽略 ``__pycache__``/``.pyc``）
  按相对路径排序计算 SHA-256；manifest ``integrity.sha256`` 必须匹配。配置了可信
  Ed25519 公钥（``public_key`` 或 ``DSH_PET_PLUGIN_PUBLIC_KEY``）时，还会校验
  ``integrity.signature`` 对 SHA-256 十六进制串的签名；无公钥时跳过签名校验。

功能默认关闭：``live_danmaku`` 等插件功能不在功能激活迁移基线中，宿主默认不启用，
必须用户手动调用 :meth:`PluginRegistry.enable` 与 :meth:`PluginRegistry.enable_feature`。
"""
from __future__ import annotations

import base64
import copy
import hashlib
import importlib.util
import json
import logging
import os
import re
import sys
import threading
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .plugin_api import (
    DEFAULT_OFF_FEATURES,
    PLUGIN_API_VERSION,
    InputEvent,
    LicenseInfo,
    LicenseStateStore,
    PluginContext,
    PluginFeature,
    PluginManifest,
    PluginManifestError,
    SettingsDomain,
    StartupStep,
    TrialStatus,
    TurnProposal,
    build_purchase_prompt,
    check_compatibility,
    current_core_version,
    license_to_dict,
    manifest_signing_bytes,
    parse_manifest,
    split_entrypoint,
)
from .plugin_license import DEFAULT_TRIAL_DAYS

__all__ = [
    "ENV_PLUGIN_PUBLIC_KEY",
    "ENV_PLUGINS_DIR",
    "LICENSE_STATE_FILENAME",
    "MANIFEST_FILENAME",
    "MAX_CONSECUTIVE_FAILURES",
    "PLUGINS_APP_DIR",
    "PluginHost",
    "PluginRecord",
    "PluginRegistry",
    "compute_plugin_sha256",
    "default_plugins_dir",
    "default_state_path",
    "read_plugin_state",
    "state_enabled",
    "verify_ed25519",
    "verify_plugin_integrity",
]

log = logging.getLogger(__name__)

PLUGINS_APP_DIR = "dsh-pet-standalone"
ENV_PLUGINS_DIR = "DSH_PET_PLUGINS_DIR"
ENV_PLUGIN_PUBLIC_KEY = "DSH_PET_PLUGIN_PUBLIC_KEY"
STATE_SCHEMA_VERSION = 1
LICENSE_STATE_FILENAME = "plugin_license.json"
MANIFEST_FILENAME = "manifest.json"
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_DIAGNOSTICS = 200
MAX_CONSECUTIVE_FAILURES = 3
_VERSION_DIR_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


# ---------------------------------------------------------------- 默认路径
def _default_local_appdata() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local)
    return Path.home() / "AppData" / "Local"


def default_plugins_dir() -> Path:
    """插件根目录：``DSH_PET_PLUGINS_DIR`` 优先，否则 LOCALAPPDATA 下数据目录。"""
    override = os.environ.get(ENV_PLUGINS_DIR, "").strip()
    if override:
        return Path(override)
    return _default_local_appdata() / PLUGINS_APP_DIR / "plugins"


def default_state_path(config_dir=None) -> Path:
    """插件状态文件：给了配置目录就放配置目录，否则走 LOCALAPPDATA 默认位置。"""
    if config_dir is not None:
        return Path(config_dir) / "plugins.json"
    return _default_local_appdata() / PLUGINS_APP_DIR / "plugins.json"


def _normalize_state_entry(raw) -> dict:
    """状态条目的唯一归一实现（PluginRegistry._normalize_entry 与 read_plugin_state 共用）。"""
    if not isinstance(raw, dict):
        raw = {}
    features = raw.get("enabled_features")
    if isinstance(features, (list, tuple)):
        clean_features = sorted({str(item).strip() for item in features
                                 if isinstance(item, str) and str(item).strip()})
    else:
        clean_features = []
    config = raw.get("config")
    if not isinstance(config, dict):
        config = {}
    return {
        "enabled": bool(raw.get("enabled", False)),
        "enabled_features": clean_features,
        "config": dict(config),
    }


def read_plugin_state(path) -> dict:
    """读插件状态文件并归一（与 PluginRegistry._load_state 同一口径；读不到按空状态）。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        data = {}
    if not isinstance(data, dict) or not isinstance(data.get("plugins"), dict):
        data = {"plugins": {}}
    entries: dict[str, dict] = {}
    for pid, raw in data.get("plugins", {}).items():
        if not isinstance(pid, str) or not pid.strip():
            continue
        entries[pid] = _normalize_state_entry(raw)
    return {"schema": STATE_SCHEMA_VERSION, "plugins": entries}


def state_enabled(state: dict, plugin_id: str) -> bool:
    """状态里该插件是否启用（缺条目按未启用）。"""
    entry = (state or {}).get("plugins", {}).get(str(plugin_id or "").strip())
    return bool(isinstance(entry, dict) and entry.get("enabled"))


def _atomic_write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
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


def _safe_component(value, field_name: str) -> str:
    text = str(value or "").strip()
    if not text or text in (".", "..") or any(ch in text for ch in ("/", "\\", ":", "\x00")):
        raise PluginManifestError(f"{field_name} 不能包含路径分隔符或 ..：{value!r}")
    if text.startswith("~"):
        raise PluginManifestError(f"{field_name} 无效：{value!r}")
    return text


# ---------------------------------------------------------------- 完整性校验
def compute_plugin_sha256(plugin_dir: str | os.PathLike) -> str:
    """计算插件包内容摘要（不含根 manifest.json 与 __pycache__/.pyc）。"""
    root = Path(plugin_dir)
    digest = hashlib.sha256()
    entries: list[tuple[str, Path]] = []
    for current, dirs, files in os.walk(root, followlinks=False):
        current_path = Path(current)
        dirs[:] = sorted(name for name in dirs if name != "__pycache__")
        for name in sorted(files):
            path = current_path / name
            if current_path == root and name == MANIFEST_FILENAME:
                continue
            if name.endswith((".pyc", ".pyo")):
                continue
            rel = path.relative_to(root).as_posix()
            entries.append((rel, path))
    entries.sort(key=lambda item: item[0])
    for rel, path in entries:
        if path.is_symlink():
            raise ValueError(f"插件包内不允许符号链接：{rel}")
        digest.update(rel.encode("utf-8"))
        digest.update(b"\x00")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def verify_plugin_integrity(
    plugin_dir: str | os.PathLike,
    manifest: PluginManifest,
    public_key: str | bytes | None = None,
) -> tuple[bool, str, bool | None]:
    """校验插件包 SHA-256 与可选 Ed25519 签名。

    返回 ``(ok, 中文原因, 签名校验结果)``；签名结果为 ``None`` 表示未配置公钥跳过、
    ``True`` 表示校验通过、``False`` 表示签名缺失或无效。
    """
    expected = str(manifest.integrity.sha256 or "").strip().lower()
    if not expected:
        return False, "插件 manifest 缺少 integrity.sha256，拒绝加载", None
    try:
        actual = compute_plugin_sha256(plugin_dir)
    except Exception as exc:  # noqa: BLE001 - 校验失败按不通过处理
        return False, f"插件文件校验失败：{exc}", None
    if actual != expected:
        return False, f"插件文件 SHA256 校验失败：期望 {expected}，实际 {actual}", None
    signature = str(manifest.integrity.signature or "").strip()
    if not public_key:
        return True, "", None
    if not signature:
        return False, "插件缺少 Ed25519 签名（已配置可信公钥）", False
    payload = manifest_signing_bytes(manifest.raw_doc or manifest.to_dict())
    ok = verify_ed25519(public_key, payload, signature)
    if not ok:
        return False, "插件 Ed25519 签名校验失败", False
    return True, "", True


# ---------------------------------------------------------------- 纯 Python Ed25519 校验
_ED_P = 2 ** 255 - 19
_ED_L = 2 ** 252 + 27742317777372353535851937790883648493
_ED_D = (-121665 * pow(121666, _ED_P - 2, _ED_P)) % _ED_P
_ED_I = pow(2, (_ED_P - 1) // 4, _ED_P)


def _ed_inv(x: int) -> int:
    return pow(x, _ED_P - 2, _ED_P)


def _ed_xrecover(y: int) -> int | None:
    xx = (y * y - 1) * _ed_inv(_ED_D * y * y + 1) % _ED_P
    x = pow(xx, (_ED_P + 3) // 8, _ED_P)
    if (x * x - xx) % _ED_P != 0:
        x = (x * _ED_I) % _ED_P
    if (x * x - xx) % _ED_P != 0:
        return None
    if x & 1:
        x = _ED_P - x
    return x


def _ed_decode_point(data: bytes):
    if len(data) != 32:
        return None
    y = int.from_bytes(data, "little") & ((1 << 255) - 1)
    if y >= _ED_P:
        return None
    x = _ed_xrecover(y)
    if x is None:
        return None
    sign = (data[31] >> 7) & 1
    if x == 0 and sign:
        return None
    if (x & 1) != sign:
        x = _ED_P - x
    return (x, y, 1, x * y % _ED_P)


def _ed_add(p1, p2):
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = (y1 - x1) * (y2 - x2) % _ED_P
    b = (y1 + x1) * (y2 + x2) % _ED_P
    c = 2 * t1 * t2 * _ED_D % _ED_P
    d = 2 * z1 * z2 % _ED_P
    e = (b - a) % _ED_P
    f = (d - c) % _ED_P
    g = (d + c) % _ED_P
    h = (b + a) % _ED_P
    return (e * f % _ED_P, g * h % _ED_P, f * g % _ED_P, e * h % _ED_P)


def _ed_mul(point, scalar: int):
    result = (0, 1, 1, 0)
    base = point
    while scalar > 0:
        if scalar & 1:
            result = _ed_add(result, base)
        base = _ed_add(base, base)
        scalar >>= 1
    return result


def _ed_encode_point(point) -> bytes:
    x, y, z, _t = point
    zi = _ed_inv(z)
    x = x * zi % _ED_P
    y = y * zi % _ED_P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


_ED_BY = 4 * _ed_inv(5) % _ED_P
_ED_BX = _ed_xrecover(_ED_BY)
_ED_BASE = (_ED_BX, _ED_BY, 1, _ED_BX * _ED_BY % _ED_P)


def _decode_fixed_bytes(value, length: int) -> bytes | None:
    if isinstance(value, (bytes, bytearray)):
        raw = bytes(value)
        return raw if len(raw) == length else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if len(text) == length * 2:
        try:
            raw = bytes.fromhex(text)
            if len(raw) == length:
                return raw
        except ValueError:
            pass
    padded = text + "=" * (-len(text) % 4)
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            raw = decoder(padded)
            if len(raw) == length:
                return raw
        except Exception:  # noqa: BLE001 - 解码失败换下一种格式
            continue
    return None


def verify_ed25519(public_key, message: bytes, signature) -> bool:
    """RFC 8032 Ed25519 签名校验（纯 stdlib；公钥/签名为 hex/base64/bytes）。"""
    try:
        pk = _decode_fixed_bytes(public_key, 32)
        sig = _decode_fixed_bytes(signature, 64)
        if pk is None or sig is None:
            return False
        msg = bytes(message)
        s = int.from_bytes(sig[32:], "little")
        if s >= _ED_L:
            return False
        point_a = _ed_decode_point(pk)
        point_r = _ed_decode_point(sig[:32])
        if point_a is None or point_r is None:
            return False
        h = int.from_bytes(hashlib.sha512(sig[:32] + pk + msg).digest(), "little") % _ED_L
        lhs = _ed_mul(_ED_BASE, s)
        rhs = _ed_add(point_r, _ed_mul(point_a, h))
        return _ed_encode_point(lhs) == _ed_encode_point(rhs)
    except Exception:  # noqa: BLE001 - 任何格式错误都按签名无效处理
        return False


# ---------------------------------------------------------------- 记录与运行时
@dataclass
class _Runtime:
    module: Any = None
    plugin: Any = None
    context: PluginContext | None = None
    sources: list[Any] = field(default_factory=list)
    policies: list[Any] = field(default_factory=list)
    settings_domains: list[SettingsDomain] = field(default_factory=list)
    startup_steps: list[StartupStep] = field(default_factory=list)
    scheduler: Any = None


@dataclass
class PluginRecord:
    plugin_id: str
    manifest: PluginManifest | None = None
    plugin_dir: Path | None = None
    installed: bool = False
    enabled: bool = False
    enabled_features: set[str] = field(default_factory=set)
    config: dict = field(default_factory=dict)
    state: str = "disabled"
    compatible: bool = True
    reasons: tuple[str, ...] = ()
    error: str = ""
    integrity_ok: bool = True
    signature_verified: bool | None = None
    consecutive_failures: int = 0
    total_failures: int = 0
    diagnostics: list[dict] = field(default_factory=list)
    features: dict[str, PluginFeature] = field(default_factory=dict)
    metrics: dict = field(default_factory=dict)
    last_source_status: dict = field(default_factory=dict)
    last_started_at: float | None = None
    runtime: _Runtime = field(default_factory=_Runtime, repr=False)


class _DefaultKeyringBackend:
    """默认 keyring 后端：惰性调用 ``pet.tts_secrets``（不依赖 Qt）。"""

    @staticmethod
    def _mod():
        from . import tts_secrets  # noqa: PLC0415 - 惰性导入，避免启动成本

        return tts_secrets

    def get(self, ref: str) -> str:
        return self._mod().get(ref)

    def set(self, ref: str, value: str) -> bool:
        return bool(self._mod().set(ref, value))

    def clear(self, ref: str) -> None:
        self._mod().clear(ref)

    def persisted(self, ref: str) -> bool:
        return bool(self._mod().persisted(ref))


class _HostScheduler:
    """插件调度器包装：回调异常隔离并计入连续故障。"""

    def __init__(self, host: "PluginRegistry", plugin_id: str, inner: Any):
        self._host = host
        self._plugin_id = plugin_id
        self._inner = inner
        self._lock = threading.RLock()

    def start(self, interval_ms: int, callback: Callable[[], None]) -> None:
        def _wrapped() -> None:
            if not self._host._is_plugin_active(self._plugin_id):
                return
            try:
                callback()
            except Exception as exc:  # noqa: BLE001 - 插件回调异常隔离
                self._host._plugin_runtime_failure(self._plugin_id, f"定时任务异常：{exc}")

        with self._lock:
            self._inner.start(interval_ms, _wrapped)

    def stop(self) -> None:
        with self._lock:
            self._inner.stop()


def _default_scheduler():
    from realtime_voice_chat.scheduler import ThreadScheduler  # noqa: PLC0415

    return ThreadScheduler()


# ---------------------------------------------------------------- 宿主/注册表
class PluginRegistry:
    """插件注册表与宿主：线程安全、异常隔离、启用状态持久化。"""

    def __init__(
        self,
        plugins_dir: str | os.PathLike | None = None,
        state_path: str | os.PathLike | None = None,
        *,
        core_version: str | None = None,
        api_version: int = PLUGIN_API_VERSION,
        public_key: str | bytes | None = None,
        keyring_backend: Any = None,
        scheduler_factory: Callable[[], Any] | None = None,
        on_proposal: Callable[[str, TurnProposal], Any] | None = None,
        on_event: Callable[[str, InputEvent], Any] | None = None,
        on_source_status: Callable[[str, Any, Any], Any] | None = None,
        on_cancel: Callable[..., Any] | None = None,
        license_state_path: str | os.PathLike | None = None,
        fault_threshold: int = MAX_CONSECUTIVE_FAILURES,
        data_dir: str | os.PathLike | None = None,
        legacy_config: Any = None,
    ):
        self._lock = threading.RLock()
        self.plugins_dir = Path(plugins_dir) if plugins_dir is not None else default_plugins_dir()
        self.state_path = Path(state_path) if state_path is not None else default_state_path()
        self.data_dir = Path(data_dir) if data_dir is not None else self.state_path.parent / "plugin-data"
        self.legacy_config = legacy_config
        self.license_state_path = (
            Path(license_state_path)
            if license_state_path is not None
            else self.state_path.with_name(LICENSE_STATE_FILENAME)
        )
        self.license_store = LicenseStateStore(self.license_state_path)
        self.core_version = str(core_version or current_core_version())
        self.api_version = int(api_version)
        self.public_key = public_key if public_key is not None else (os.environ.get(ENV_PLUGIN_PUBLIC_KEY) or None)
        self.keyring_backend = keyring_backend if keyring_backend is not None else _DefaultKeyringBackend()
        self.scheduler_factory = scheduler_factory
        self.fault_threshold = max(1, int(fault_threshold))
        self._on_proposal = on_proposal
        self._on_event = on_event
        self._on_source_status = on_source_status
        self._on_cancel = on_cancel
        self._records: dict[str, PluginRecord] = {}
        self._discovered = False
        self._started = False
        self._state = self._load_state()

    def plugin_data_dir(self, plugin_id: str) -> Path:
        """插件独立数据目录：``<data_dir>/<plugin_id>``（不写主程序 config.json）。"""
        return self.data_dir / _safe_component(plugin_id, "插件 id")

    # ------------------------------------------------------------ 状态文件
    def _load_state(self) -> dict:
        return read_plugin_state(self.state_path)

    @staticmethod
    def _normalize_entry(raw) -> dict:
        return _normalize_state_entry(raw)

    def _state_entry(self, plugin_id: str) -> dict:
        entry = self._state["plugins"].get(plugin_id)
        if not isinstance(entry, dict):
            entry = self._normalize_entry(None)
            self._state["plugins"][plugin_id] = entry
        return entry

    def _sync_state_entry(self, rec: PluginRecord) -> None:
        entry = self._state_entry(rec.plugin_id)
        entry["enabled"] = bool(rec.enabled)
        entry["enabled_features"] = sorted(rec.enabled_features)
        entry["config"] = copy.deepcopy(rec.config)

    def _save_state_locked(self) -> bool:
        payload = {
            "schema": STATE_SCHEMA_VERSION,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "plugins": {
                pid: self._normalize_entry(entry)
                for pid, entry in self._state["plugins"].items()
                if isinstance(entry, dict)
            },
        }
        try:
            _atomic_write_json(self.state_path, payload)
            return True
        except OSError as exc:
            log.warning("保存插件状态失败（%s）：%s", self.state_path, exc)
            return False

    # ------------------------------------------------------------ 发现/校验
    def discover(self) -> list[dict]:
        """扫描插件目录并校验 manifest/兼容性/完整性；不 import 插件代码。"""
        with self._lock:
            previous = self._records
            records: dict[str, PluginRecord] = {}
            root = self.plugins_dir
            root_resolved = root.resolve(strict=False)
            if root.is_dir():
                try:
                    children = sorted(root.iterdir(), key=lambda item: item.name)
                except OSError as exc:
                    log.warning("读取插件目录失败（%s）：%s", root, exc)
                    children = []
                for plugin_dir in children:
                    if not plugin_dir.is_dir():
                        continue
                    if plugin_dir.name.startswith("."):
                        continue
                    try:
                        pid = _safe_component(plugin_dir.name, "插件目录名")
                    except PluginManifestError as exc:
                        log.warning("忽略不安全的插件目录名：%s（%s）", plugin_dir.name, exc)
                        continue
                    record = self._inspect_plugin_dir(pid, plugin_dir, root_resolved)
                    old = previous.get(pid)
                    if (
                        old is not None
                        and old.state == "running"
                        and old.plugin_dir == record.plugin_dir
                        and old.manifest == record.manifest
                        and record.installed
                        and record.compatible
                        and record.state in ("stopped", "disabled")
                    ):
                        record.runtime = old.runtime
                        record.state = "running"
                        record.enabled = old.enabled
                        record.consecutive_failures = old.consecutive_failures
                        record.total_failures = old.total_failures
                        record.error = old.error
                        record.diagnostics = old.diagnostics
                        record.features = old.features
                        record.metrics = old.metrics
                        record.last_source_status = old.last_source_status
                        record.last_started_at = old.last_started_at
                    records[pid] = record
            self._records = records
            self._discovered = True
            return self.status()["plugins"]

    def _inspect_plugin_dir(self, plugin_id: str, plugin_dir: Path, root_resolved: Path) -> PluginRecord:
        entry = self._state_entry(plugin_id)
        rec = PluginRecord(
            plugin_id=plugin_id,
            enabled=bool(entry.get("enabled", False)),
            enabled_features=set(entry.get("enabled_features", [])),
            config=copy.deepcopy(entry.get("config", {})),
        )
        try:
            if not plugin_dir.resolve(strict=False).is_relative_to(root_resolved):
                rec.state = "invalid"
                rec.error = f"插件目录越界：{plugin_dir}"
                return rec
        except OSError as exc:
            rec.state = "invalid"
            rec.error = f"插件目录不可访问：{exc}"
            return rec

        version_dirs: list[tuple[tuple[int, int, int], Path]] = []
        try:
            for child in plugin_dir.iterdir():
                if not child.is_dir():
                    continue
                match = _VERSION_DIR_RE.match(child.name)
                if match:
                    version_dirs.append((tuple(int(part) for part in match.groups()), child))
        except OSError as exc:
            rec.state = "invalid"
            rec.error = f"读取插件目录失败：{exc}"
            return rec
        if not version_dirs:
            rec.state = "invalid"
            rec.error = "未找到有效的插件版本目录（应为 <id>/<version>/manifest.json）"
            return rec
        version_dirs.sort(key=lambda item: item[0], reverse=True)
        version_dir = version_dirs[0][1]
        rec.plugin_dir = version_dir
        rec.installed = True
        try:
            if not version_dir.resolve(strict=False).is_relative_to(root_resolved):
                rec.state = "invalid"
                rec.error = f"插件版本目录越界：{version_dir}"
                return rec
        except OSError as exc:
            rec.state = "invalid"
            rec.error = f"插件版本目录不可访问：{exc}"
            return rec

        manifest_path = version_dir / MANIFEST_FILENAME
        try:
            if not manifest_path.is_file():
                raise PluginManifestError(f"缺少 {MANIFEST_FILENAME}")
            if manifest_path.stat().st_size > MAX_MANIFEST_BYTES:
                raise PluginManifestError(f"{MANIFEST_FILENAME} 过大")
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest = parse_manifest(raw)
        except (OSError, ValueError, PluginManifestError) as exc:
            rec.state = "invalid"
            rec.error = f"插件 manifest 无效：{exc}"
            return rec
        if manifest.id != plugin_id:
            rec.state = "invalid"
            rec.error = f"插件 manifest.id 与目录名不一致：{manifest.id!r} != {plugin_id!r}"
            return rec
        if manifest.version != version_dir.name:
            rec.state = "invalid"
            rec.error = f"插件 manifest.version 与版本目录名不一致：{manifest.version!r} != {version_dir.name!r}"
            return rec
        rec.manifest = manifest
        for feature_doc in manifest.features:
            fid = str(feature_doc.get("id") or "").strip()
            if not fid:
                continue
            rec.features[fid] = PluginFeature(
                id=fid,
                name=str(feature_doc.get("name") or fid),
                desc=str(feature_doc.get("desc") or ""),
                requires=tuple(feature_doc.get("requires") or ()),
                default_enabled=bool(feature_doc.get("default_enabled", False)),
                plugin_id=plugin_id,
            )

        entry_path, entry_error = self._resolve_entrypoint(version_dir, manifest)
        if entry_path is None:
            rec.state = "invalid"
            rec.error = entry_error
            return rec

        compat = check_compatibility(manifest, self.core_version, host_api_version=self.api_version)
        rec.compatible = compat.ok
        rec.reasons = compat.reasons
        if not compat.ok:
            rec.state = "incompatible"
            rec.error = "；".join(compat.reasons)
            return rec

        ok, reason, signature_verified = verify_plugin_integrity(version_dir, manifest, self.public_key)
        rec.signature_verified = signature_verified
        if not ok:
            rec.state = "invalid"
            rec.integrity_ok = False
            rec.error = reason
            return rec

        rec.state = "stopped" if rec.enabled else "disabled"
        return rec

    @staticmethod
    def _resolve_entrypoint(plugin_dir: Path, manifest: PluginManifest) -> tuple[Path | None, str]:
        try:
            kind, target, _attr = split_entrypoint(manifest.entrypoint)
        except PluginManifestError as exc:
            return None, str(exc)
        root = plugin_dir.resolve(strict=False)
        if kind == "path":
            parts = [part for part in target.split("/") if part not in ("", ".")]
            candidates = [Path(*parts)]
        else:
            parts = target.split(".")
            if not parts or any(not part for part in parts):
                return None, f"插件入口模块名无效：{manifest.entrypoint!r}"
            candidates = [Path(*parts).with_suffix(".py"), Path(*parts) / "__init__.py"]
        for candidate in candidates:
            target_path = plugin_dir / candidate
            symlink_error = PluginRegistry._entrypoint_symlink_error(plugin_dir, target_path)
            if symlink_error:
                return None, symlink_error
            try:
                resolved = target_path.resolve(strict=False)
            except OSError as exc:
                return None, f"插件入口路径无法解析：{exc}"
            if not resolved.is_relative_to(root):
                return None, f"插件入口路径越界（拒绝 .. 或目录外路径）：{manifest.entrypoint!r}"
            if resolved.is_file():
                return resolved, ""
        return None, f"插件入口文件不存在：{manifest.entrypoint!r}"

    @staticmethod
    def _entrypoint_symlink_error(plugin_dir: Path, target: Path) -> str:
        try:
            rel = target.relative_to(plugin_dir)
        except ValueError:
            return ""
        current = plugin_dir
        for part in rel.parts:
            current = current / part
            if current.is_symlink():
                return f"插件入口不允许符号链接：{rel.as_posix()}"
        return ""

    # ------------------------------------------------------------ 启用/停用
    def enable(self, plugin_id: str, *, start: bool | None = None) -> bool:
        """手动启用插件并持久化；宿主已启动（或 ``start=True``）时立即加载。"""
        with self._lock:
            if not self._discovered:
                self.discover()
            rec = self._records.get(plugin_id)
            if rec is None or not rec.installed:
                return False
            if rec.state in ("invalid", "incompatible") or not rec.compatible:
                return False
            if rec.state in ("fault", "disabled"):
                rec.state = "stopped"
            if rec.consecutive_failures:
                rec.consecutive_failures = 0
                rec.error = ""
            rec.enabled = True
            self._sync_state_entry(rec)
            self._save_state_locked()
            should_start = self._started if start is None else bool(start)
        if should_start:
            self.start_plugin(plugin_id)
        return True

    def disable(self, plugin_id: str) -> bool:
        """停用插件：停止采集/任务、隐藏设置域、保留配置。"""
        with self._lock:
            if not self._discovered:
                self.discover()
            rec = self._records.get(plugin_id)
            if rec is None:
                return False
            rec.enabled = False
            self._sync_state_entry(rec)
            self._save_state_locked()
            runtime = rec.runtime
            rec.runtime = _Runtime()
            if rec.state not in ("invalid", "incompatible"):
                rec.state = "disabled"
            if runtime.plugin is not None or runtime.context is not None or runtime.sources:
                self._shutdown_runtime_parts(runtime, plugin_id)
            return True

    def enable_feature(self, plugin_id: str, feature_id: str, enabled: bool = True) -> bool:
        """手动启用/停用插件功能（``live_danmaku`` 默认关，必须显式启用）。"""
        if not isinstance(feature_id, str) or not feature_id.strip():
            return False
        fid = feature_id.strip()
        with self._lock:
            if not self._discovered:
                self.discover()
            rec = self._records.get(plugin_id)
            if rec is None:
                return False
            if enabled:
                rec.enabled_features.add(fid)
            else:
                rec.enabled_features.discard(fid)
            self._sync_state_entry(rec)
            return self._save_state_locked()

    def disable_feature(self, plugin_id: str, feature_id: str) -> bool:
        return self.enable_feature(plugin_id, feature_id, False)

    def set_feature_enabled(self, plugin_id: str, feature_id: str, enabled: bool) -> bool:
        return self.enable_feature(plugin_id, feature_id, enabled)

    @staticmethod
    def _is_feature_enabled(rec: PluginRecord, feature_id: str) -> bool:
        if feature_id in rec.enabled_features:
            return True
        if feature_id in DEFAULT_OFF_FEATURES:
            return False
        feature = rec.features.get(feature_id)
        return bool(feature.default_enabled) if feature is not None else False

    def is_feature_enabled(self, plugin_id: str, feature_id: str) -> bool:
        with self._lock:
            rec = self._records.get(plugin_id)
            if rec is None:
                return False
            return self._is_feature_enabled(rec, feature_id)

    def is_enabled(self, plugin_id: str) -> bool:
        with self._lock:
            rec = self._records.get(plugin_id)
            return bool(rec and rec.enabled)

    def is_running(self, plugin_id: str) -> bool:
        with self._lock:
            rec = self._records.get(plugin_id)
            return bool(rec and rec.state == "running" and rec.runtime.plugin is not None)

    # ------------------------------------------------------------ 生命周期
    def start_all(self) -> list[str]:
        """启动所有已启用且兼容的插件（不自动重启 fault 插件）。"""
        with self._lock:
            if not self._discovered:
                self.discover()
            self._started = True
            ids = [
                pid
                for pid, rec in sorted(self._records.items())
                if rec.enabled
                and rec.installed
                and rec.compatible
                and rec.state not in ("invalid", "incompatible", "fault")
            ]
        started: list[str] = []
        for pid in ids:
            if self.start_plugin(pid):
                started.append(pid)
        return started

    def stop_all(self) -> list[str]:
        """停止所有运行中的插件（重复调用安全）。"""
        with self._lock:
            self._started = False
            stopped: list[str] = []
            for pid, rec in self._records.items():
                runtime = rec.runtime
                if runtime.plugin is None and runtime.context is None and not runtime.sources:
                    continue
                rec.runtime = _Runtime()
                if rec.state in ("running", "starting"):
                    rec.state = "stopped" if rec.enabled else "disabled"
                self._shutdown_runtime_parts(runtime, pid)
                stopped.append(pid)
            return stopped

    def load_plugins(self) -> list[dict]:
        """启动入口：发现插件并按持久化启用状态启动。"""
        self.discover()
        self.start_all()
        return self.status()["plugins"]

    def reload(self) -> list[dict]:
        """从磁盘重读插件状态并重启已启用插件（外部改动 plugins.json 后同步）。"""
        self.stop_all()
        with self._lock:
            self._state = self._load_state()
            self._discovered = False
            self._records = {}
        return self.load_plugins()

    def start_plugin(self, plugin_id: str) -> bool:
        with self._lock:
            rec = self._records.get(plugin_id)
            if rec is None or not rec.installed or not rec.enabled:
                return False
            if rec.state in ("invalid", "incompatible") or not rec.compatible:
                return False
            if rec.state == "running" and rec.runtime.plugin is not None:
                return True
            if rec.manifest is None or rec.plugin_dir is None:
                return False

            ok, reason, signature_verified = verify_plugin_integrity(rec.plugin_dir, rec.manifest, self.public_key)
            rec.signature_verified = signature_verified
            if not ok:
                rec.integrity_ok = False
                rec.state = "invalid"
                rec.error = reason
                self._add_diagnostic(rec, "integrity_failed", reason)
                return False
            entry_path, entry_error = self._resolve_entrypoint(rec.plugin_dir, rec.manifest)
            if entry_path is None:
                rec.state = "invalid"
                rec.error = entry_error
                self._add_diagnostic(rec, "invalid_entrypoint", entry_error)
                return False

            if rec.runtime.plugin is not None or rec.runtime.context is not None:
                old_runtime = rec.runtime
                rec.runtime = _Runtime()
                self._shutdown_runtime_parts(old_runtime, plugin_id)

            runtime = _Runtime()
            data_dir = self.plugin_data_dir(plugin_id)
            try:
                data_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                log.warning("创建插件数据目录失败（%s）：%s", data_dir, exc)
            context = PluginContext(
                plugin_id,
                rec.manifest,
                self,
                core_version=self.core_version,
                api_version=self.api_version,
                plugin_data_dir=str(data_dir),
                legacy_config=self.legacy_config,
                cancel_handler=lambda source=None, _pid=plugin_id: self.cancel_proposal(
                    _pid, source),
            )
            runtime.context = context
            rec.runtime = runtime
            rec.state = "starting"
            failures_before = rec.total_failures
            try:
                module = self._load_entrypoint_module(rec, entry_path)
                runtime.module = module
                _kind, _target, attr = split_entrypoint(rec.manifest.entrypoint)
                plugin = self._instantiate_plugin(module, attr or None)
                runtime.plugin = plugin
                plugin.start(context)
            except Exception as exc:  # noqa: BLE001 - 插件异常隔离
                self._fail_start_locked(rec, f"插件启动失败：{exc}")
                return False
            if rec.state == "fault":
                old_runtime = rec.runtime
                rec.runtime = _Runtime()
                self._shutdown_runtime_parts(old_runtime, plugin_id)
                return False
            if rec.total_failures == failures_before:
                rec.consecutive_failures = 0
                rec.error = ""
            for source in list(runtime.sources):
                try:
                    source.start(self._source_emit(plugin_id), self._source_status(plugin_id))
                except Exception as exc:  # noqa: BLE001
                    self._fail_start_locked(rec, f"事件源启动失败：{exc}")
                    return False
                if rec.state == "fault":
                    old_runtime = rec.runtime
                    rec.runtime = _Runtime()
                    self._shutdown_runtime_parts(old_runtime, plugin_id)
                    return False
            rec.state = "running"
            rec.last_started_at = time.time()
            return True

    def restart_plugin(self, plugin_id: str) -> bool:
        """重启已启用插件；功能开关变化后重新注册 source / policy / settings domain。"""
        with self._lock:
            rec = self._records.get(plugin_id)
            if rec is None or not rec.enabled:
                return False
        self.stop_plugin(plugin_id)
        with self._lock:
            rec = self._records.get(plugin_id)
            if rec is None or not rec.enabled:
                return False
        return self.start_plugin(plugin_id)

    def stop_plugin(self, plugin_id: str) -> bool:
        with self._lock:
            rec = self._records.get(plugin_id)
            if rec is None:
                return False
            runtime = rec.runtime
            rec.runtime = _Runtime()
            if rec.state not in ("invalid", "incompatible"):
                rec.state = "stopped" if rec.enabled else "disabled"
            if runtime.plugin is not None or runtime.context is not None or runtime.sources:
                self._shutdown_runtime_parts(runtime, plugin_id)
            return True

    def _load_entrypoint_module(self, rec: PluginRecord, entry_path: Path):
        safe_id = re.sub(r"[^0-9a-zA-Z_]", "_", rec.plugin_id)
        version = re.sub(r"[^0-9a-zA-Z_]", "_", rec.manifest.version)
        path_tag = hashlib.sha1(str(entry_path.resolve(strict=False)).encode("utf-8")).hexdigest()[:8]
        alias = f"dsh_pet_plugin_{safe_id}_{version}_{path_tag}"
        plugin_root = (rec.plugin_dir or entry_path.parent).resolve(strict=False)
        try:
            entry_rel = entry_path.resolve(strict=False).relative_to(plugin_root)
        except ValueError:
            return self._load_single_module(alias, entry_path)
        parts = list(entry_rel.parts)
        if not parts:
            return self._load_single_module(alias, entry_path)
        is_package_entry = parts[-1] == "__init__.py"
        entry_parent = plugin_root.joinpath(*parts[:-1]) if len(parts) > 1 else plugin_root
        if not (entry_parent / "__init__.py").is_file():
            return self._load_single_module(alias, entry_path)
        chain: list[Path] = [entry_parent]
        pkg_dir = entry_parent
        while pkg_dir != plugin_root and (pkg_dir.parent / "__init__.py").is_file():
            pkg_dir = pkg_dir.parent
            chain.insert(0, pkg_dir)
        root_dir = chain[0]
        subparts = [item.name for item in chain[1:]]
        if not is_package_entry:
            subparts.append(Path(parts[-1]).stem)
        entry_name = alias + ("." + ".".join(subparts) if subparts else "")
        existing = sys.modules.get(entry_name)
        if existing is not None:
            return existing
        loaded: list[str] = []
        try:
            self._load_package_module(alias, root_dir, loaded)
            current_name = alias
            for index, part in enumerate(subparts):
                is_last = index == len(subparts) - 1
                pkg_path = root_dir.joinpath(*subparts[: index + 1])
                if pkg_path.is_dir() and (pkg_path / "__init__.py").is_file():
                    child_name = f"{current_name}.{part}"
                    self._load_package_module(child_name, pkg_path, loaded)
                    current_name = child_name
                    if is_last:
                        return sys.modules[child_name]
                    continue
                module_file = pkg_path.with_suffix(".py")
                if not module_file.is_file():
                    raise RuntimeError(f"无法解析插件入口模块：{entry_rel.as_posix()}")
                if not is_last:
                    raise RuntimeError(f"插件入口模块缺少包：{pkg_path.name}")
                child_name = f"{current_name}.{part}"
                return self._load_single_module(child_name, module_file, loaded)
            return sys.modules[entry_name]
        except Exception:
            for name in reversed(loaded):
                sys.modules.pop(name, None)
            raise

    @staticmethod
    def _load_package_module(name: str, package_dir: Path, loaded: list[str]):
        existing = sys.modules.get(name)
        if existing is not None:
            return existing
        init_file = package_dir / "__init__.py"
        spec = importlib.util.spec_from_file_location(
            name,
            init_file,
            submodule_search_locations=[str(package_dir)],
        )
        if spec is None or spec.loader is None:
            raise RuntimeError(f"无法创建包加载器：{package_dir}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        loaded.append(name)
        spec.loader.exec_module(module)
        return module

    @staticmethod
    def _load_single_module(name: str, path: Path, loaded: list[str] | None = None):
        existing = sys.modules.get(name)
        if existing is not None:
            return existing
        if path.name == "__init__.py":
            spec = importlib.util.spec_from_file_location(
                name,
                path,
                submodule_search_locations=[str(path.parent)],
            )
        else:
            spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"无法创建模块加载器：{path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        if loaded is not None:
            loaded.append(name)
        try:
            spec.loader.exec_module(module)
        except Exception:
            sys.modules.pop(name, None)
            if loaded is not None and loaded and loaded[-1] == name:
                loaded.pop()
            raise
        return module

    @staticmethod
    def _instantiate_plugin(module, attr: str | None = None):
        if attr:
            target = module
            for part in str(attr).split("."):
                if not part or not hasattr(target, part):
                    raise RuntimeError(f"entrypoint 未找到属性：{attr}")
                target = getattr(target, part)
            plugin = target() if callable(target) else target
        else:
            factory = getattr(module, "create_plugin", None)
            if callable(factory):
                plugin = factory()
            else:
                cls = getattr(module, "Plugin", None)
                if cls is not None:
                    plugin = cls() if callable(cls) else cls
                else:
                    plugin = getattr(module, "plugin", None)
        if plugin is None:
            raise RuntimeError("entrypoint 未提供 create_plugin()/Plugin/plugin")
        if not (callable(getattr(plugin, "start", None)) and callable(getattr(plugin, "stop", None))):
            raise RuntimeError("插件实例必须提供 start(ctx)/stop()")
        return plugin

    def _fail_start_locked(self, rec: PluginRecord, message: str) -> None:
        runtime = rec.runtime
        rec.runtime = _Runtime()
        self._shutdown_runtime_parts(runtime, rec.plugin_id)
        self._add_diagnostic(rec, "start_failed", message)
        self._record_failure_locked(rec, message, runtime=False)

    def _shutdown_runtime_parts(self, runtime: _Runtime, plugin_id: str) -> None:
        for source in list(runtime.sources):
            try:
                source.stop()
            except Exception as exc:  # noqa: BLE001
                log.exception("插件事件源停止异常（%s）", plugin_id)
                self._add_diagnostic_by_id(plugin_id, "source_stop_error", f"事件源停止异常：{exc}")
        if runtime.plugin is not None:
            try:
                runtime.plugin.stop()
            except Exception as exc:  # noqa: BLE001
                log.exception("插件停止异常（%s）", plugin_id)
                self._add_diagnostic_by_id(plugin_id, "stop_error", f"插件停止异常：{exc}")
        if runtime.context is not None:
            try:
                runtime.context.close()
            except Exception as exc:  # noqa: BLE001
                log.exception("插件上下文关闭异常（%s）", plugin_id)
                self._add_diagnostic_by_id(plugin_id, "context_close_error", f"插件上下文关闭异常：{exc}")

    def _record_failure_locked(self, rec: PluginRecord, message: str, *, runtime: bool) -> bool:
        rec.consecutive_failures += 1
        rec.total_failures += 1
        rec.error = message
        if rec.consecutive_failures >= self.fault_threshold:
            rec.state = "fault"
            rec.error = f"{message}（连续故障 {rec.consecutive_failures} 次，插件已进入故障隔离）"
            log.warning("插件进入故障隔离（%s）：%s", rec.plugin_id, message)
            return True
        if not runtime:
            rec.state = "stopped" if rec.enabled else "disabled"
        return False

    def _plugin_runtime_failure(self, plugin_id: str, message: str) -> None:
        runtime = None
        with self._lock:
            rec = self._records.get(plugin_id)
            if rec is None or rec.state == "fault":
                return
            previous_state = rec.state
            self._add_diagnostic(rec, "runtime_error", message)
            if self._record_failure_locked(rec, message, runtime=True):
                if previous_state == "running":
                    runtime = rec.runtime
                    rec.runtime = _Runtime()
        if runtime is not None:
            self._shutdown_runtime_parts(runtime, plugin_id)

    def _is_plugin_active(self, plugin_id: str) -> bool:
        with self._lock:
            rec = self._records.get(plugin_id)
            return bool(rec and rec.state in ("running", "starting") and rec.runtime.context is not None)

    # ------------------------------------------------------------ 上下文后端
    def _active_record(self, plugin_id: str) -> PluginRecord | None:
        rec = self._records.get(plugin_id)
        if rec is None or rec.runtime.context is None:
            return None
        if rec.state not in ("starting", "running"):
            return None
        return rec

    def register_source(self, plugin_id: str, source: Any) -> bool:
        with self._lock:
            rec = self._active_record(plugin_id)
            if rec is None:
                return False
            rec.runtime.sources.append(source)
            return True

    def register_policy(self, plugin_id: str, policy: Any) -> bool:
        with self._lock:
            rec = self._active_record(plugin_id)
            if rec is None:
                return False
            rec.runtime.policies.append(policy)
            return True

    def register_settings_domain(self, plugin_id: str, domain: SettingsDomain) -> bool:
        with self._lock:
            rec = self._active_record(plugin_id)
            if rec is None:
                return False
            rec.runtime.settings_domains = [
                item for item in rec.runtime.settings_domains if item.id != domain.id
            ]
            rec.runtime.settings_domains.append(domain.with_plugin(plugin_id))
            return True

    def register_feature(self, plugin_id: str, feature: PluginFeature) -> bool:
        with self._lock:
            rec = self._active_record(plugin_id)
            if rec is None:
                return False
            rec.features[feature.id] = feature
            return True

    def register_startup_step(self, plugin_id: str, step: StartupStep) -> bool:
        with self._lock:
            rec = self._active_record(plugin_id)
            if rec is None:
                return False
            rec.runtime.startup_steps = [
                item for item in rec.runtime.startup_steps if item.id != step.id
            ]
            rec.runtime.startup_steps.append(step)
            return True

    def submit_proposal(self, plugin_id: str, proposal: TurnProposal) -> bool:
        with self._lock:
            rec = self._active_record(plugin_id)
            if rec is None:
                return False
            handler = self._on_proposal
        if handler is None:
            with self._lock:
                rec = self._records.get(plugin_id)
                if rec is not None:
                    self._add_diagnostic(rec, "no_proposal_handler", "宿主未设置语音提案回调，提案被丢弃")
            return False
        try:
            result = handler(plugin_id, proposal)
        except Exception as exc:  # noqa: BLE001 - 插件/回调异常隔离
            self._plugin_runtime_failure(plugin_id, f"语音提案处理异常：{exc}")
            return False
        return True if result is None else bool(result)

    def cancel_proposal(self, plugin_id: str, source: str | None = None) -> bool:
        """请求宿主取消某插件的外部回合（麦克风抢占/插件级取消）。"""
        with self._lock:
            rec = self._active_record(plugin_id)
            if rec is None:
                return False
            handler = self._on_cancel
        if handler is None:
            return False
        try:
            try:
                result = handler(plugin_id, source)
            except TypeError:
                result = handler(plugin_id)
        except Exception as exc:  # noqa: BLE001
            self._plugin_runtime_failure(plugin_id, f"取消外部回合异常：{exc}")
            return False
        return True if result is None else bool(result)

    @staticmethod
    def _coerce_input_event(event: Any) -> InputEvent | None:
        """把插件事件（宿主 InputEvent / Mapping / 鸭子类型 / to_dict）归一为 InputEvent。"""
        if isinstance(event, InputEvent):
            return event
        data: dict[str, Any]
        if isinstance(event, Mapping):
            data = dict(event)
        elif callable(getattr(event, "to_dict", None)):
            try:
                raw = event.to_dict()
            except Exception:  # noqa: BLE001
                return None
            data = dict(raw) if isinstance(raw, Mapping) else {}
        elif event is not None and any(
                hasattr(event, name) for name in ("text", "who", "content", "kind", "type")):
            data = {}
            for name in ("source", "platform", "kind", "type", "who", "nickname", "user",
                         "nick", "text", "content", "message", "user_id", "uid",
                         "native_id", "ts", "ts_ms", "trust", "meta", "room"):
                if hasattr(event, name):
                    data[name] = getattr(event, name)
        else:
            return None
        meta_raw = data.get("meta")
        meta = dict(meta_raw) if isinstance(meta_raw, Mapping) else {}
        who_raw = (
            data.get("who") or data.get("nickname") or data.get("nick")
            or (data.get("user") if isinstance(data.get("user"), str) else "")
            or meta.get("who") or meta.get("nickname") or ""
        )
        who = str(who_raw or "").strip()
        text = str(data.get("text") or data.get("content") or data.get("message") or "")
        kind = str(data.get("kind") or data.get("type") or "message").strip().lower() or "message"
        if kind in ("super_chat", "醒目留言"):
            kind = "superchat"
        if not text.strip() and not who:
            return None
        source = str(data.get("source") or data.get("platform") or meta.get("platform") or "")
        ts_value: Any = data.get("ts_ms")
        try:
            if ts_value is not None and str(ts_value).strip() != "":
                ts = float(ts_value) / 1000.0
            else:
                ts = float(data.get("ts") or data.get("timestamp") or 0.0) or 0.0
                if ts > 1e11:
                    ts = ts / 1000.0
        except (TypeError, ValueError):
            ts = 0.0
        if who:
            meta.setdefault("who", who)
        meta.setdefault("kind", kind)
        if "room" in data and data.get("room") is not None:
            meta.setdefault("room", str(data.get("room") or ""))
        trust = str(data.get("trust") or "external")
        return InputEvent(
            source=source,
            kind=kind,
            who=who,
            text=text,
            user_id=str(data.get("user_id") or data.get("uid") or ""),
            native_id=str(data.get("native_id") or ""),
            ts=ts,
            trust=trust,
            meta=meta,
        )

    def _source_emit(self, plugin_id: str):
        last_invalid: dict[str, Any] = {"message": "", "ts": 0.0}

        def _emit(event) -> None:
            if not self._is_plugin_active(plugin_id):
                return
            coerced = self._coerce_input_event(event)
            if coerced is None:
                message = "事件源 emit 需要带文本的 InputEvent 或可转换事件"
                now = time.time()
                if message != last_invalid["message"] or now - last_invalid["ts"] >= 30.0:
                    last_invalid["message"] = message
                    last_invalid["ts"] = now
                    with self._lock:
                        rec = self._records.get(plugin_id)
                        if rec is not None:
                            self._add_diagnostic(rec, "invalid_event", message)
                return
            handler = self._on_event
            if handler is None:
                return
            try:
                handler(plugin_id, coerced)
            except Exception as exc:  # noqa: BLE001
                self._plugin_runtime_failure(plugin_id, f"事件处理异常：{exc}")

        return _emit

    @staticmethod
    def _normalize_source_status(state: Any, detail: Any = None) -> tuple[str, Any, dict]:
        if detail is None and isinstance(state, Mapping):
            payload = dict(state)
            state_str = str(payload.get("state") or payload.get("status") or "").strip()
            detail_value: Any = payload
        else:
            state_str = str(state or "").strip()
            detail_value = dict(detail) if isinstance(detail, Mapping) else detail
        normalized: dict[str, Any] = {
            "state": state_str,
            "detail": detail_value,
        }
        for candidate in (detail_value,):
            if isinstance(candidate, Mapping):
                for key in ("connected", "error", "hint", "room",
                            "platform", "reconnects", "running", "message"):
                    if key in candidate and key not in normalized:
                        normalized[key] = candidate[key]
                nested = candidate.get("detail")
                if isinstance(nested, Mapping):
                    for key in ("connected", "error", "hint", "room", "platform",
                                "reconnects", "running", "message"):
                        if key in nested and key not in normalized:
                            normalized[key] = nested[key]
        return state_str, detail_value, normalized

    def _source_status(self, plugin_id: str):
        def _status(state, detail=None) -> None:
            state_str, detail_value, normalized = self._normalize_source_status(state, detail)
            normalized["ts"] = time.time()
            with self._lock:
                rec = self._records.get(plugin_id)
                if rec is None:
                    return
                rec.last_source_status = normalized
            handler = self._on_source_status
            if handler is not None:
                try:
                    handler(plugin_id, state_str, detail_value)
                except Exception as exc:  # noqa: BLE001
                    self._plugin_runtime_failure(plugin_id, f"事件源状态回调异常：{exc}")

        return _status

    def config_get(self, plugin_id: str, key: str, default=None):
        with self._lock:
            rec = self._records.get(plugin_id)
            if rec is None or not isinstance(key, str) or key not in rec.config:
                return default
            return copy.deepcopy(rec.config.get(key))

    def config_set(self, plugin_id: str, key: str, value) -> bool:
        try:
            json.dumps({key: value}, ensure_ascii=False)
        except (TypeError, ValueError):
            with self._lock:
                rec = self._records.get(plugin_id)
                if rec is not None:
                    self._add_diagnostic(rec, "invalid_config_value", f"配置值无法序列化为 JSON：{key}")
            return False
        with self._lock:
            rec = self._records.get(plugin_id)
            if rec is None:
                return False
            rec.config[key] = copy.deepcopy(value)
            self._sync_state_entry(rec)
            return self._save_state_locked()

    def config_delete(self, plugin_id: str, key: str) -> bool:
        with self._lock:
            rec = self._records.get(plugin_id)
            if rec is None:
                return False
            rec.config.pop(key, None)
            self._sync_state_entry(rec)
            return self._save_state_locked()

    def config_snapshot(self, plugin_id: str) -> dict:
        with self._lock:
            rec = self._records.get(plugin_id)
            if rec is None:
                return {}
            return copy.deepcopy(rec.config)

    def _keyring_ref_allowed(self, ref: str, plugin_id: str | None, *, write: bool) -> bool:
        """纵深防御：带 ``plugin_id`` 的调用只放行该插件自己的命名空间。

        ``plugin_id`` 为 None 时是宿主内部调用（无插件上下文），不做前缀限制。
        manifest 声明的 ``legacy_keyring_refs`` 只放行读/清除/persisted，写一律拒绝。
        """
        if plugin_id is None:
            return True
        text = str(ref or "").strip()
        if text.startswith(f"plugin/{plugin_id}/"):
            return True
        with self._lock:
            rec = self._records.get(plugin_id)
            manifest = getattr(rec, "manifest", None)
            legacy = tuple(getattr(manifest, "legacy_keyring_refs", ()) or ())
        if text in legacy and not write:
            return True
        self._add_diagnostic_by_id(
            plugin_id, "keyring_denied",
            f"宿主拒绝插件命名空间之外的钥匙串引用：{text}", ref=text)
        return False

    def keyring_get(self, ref: str, *, plugin_id: str | None = None) -> str:
        if not self._keyring_ref_allowed(ref, plugin_id, write=False):
            return ""
        try:
            return str(self.keyring_backend.get(ref) or "")
        except Exception as exc:  # noqa: BLE001
            log.warning("读取 keyring 失败：%s", exc)
            return ""

    def keyring_set(self, ref: str, value: str, *, plugin_id: str | None = None) -> bool:
        if not self._keyring_ref_allowed(ref, plugin_id, write=True):
            return False
        try:
            return bool(self.keyring_backend.set(ref, value))
        except Exception as exc:  # noqa: BLE001
            log.warning("写入 keyring 失败：%s", exc)
            return False

    def keyring_clear(self, ref: str, *, plugin_id: str | None = None) -> None:
        if not self._keyring_ref_allowed(ref, plugin_id, write=False):
            return
        try:
            self.keyring_backend.clear(ref)
        except Exception as exc:  # noqa: BLE001
            log.warning("清除 keyring 失败：%s", exc)

    def keyring_persisted(self, ref: str, *, plugin_id: str | None = None) -> bool:
        if not self._keyring_ref_allowed(ref, plugin_id, write=False):
            return False
        try:
            persisted = getattr(self.keyring_backend, "persisted", None)
            if callable(persisted):
                return bool(persisted(ref))
            return bool(self.keyring_backend.get(ref))
        except Exception:  # noqa: BLE001
            return False

    def record_metric(self, plugin_id: str, name: str, value, labels: dict) -> bool:
        with self._lock:
            rec = self._records.get(plugin_id)
            if rec is None:
                return False
            entry = rec.metrics.get(name)
            if not isinstance(entry, dict):
                entry = {"count": 0, "last": None, "sum": 0.0}
                rec.metrics[name] = entry
            entry["count"] = int(entry.get("count") or 0) + 1
            entry["last"] = value
            try:
                entry["sum"] = float(entry.get("sum") or 0.0) + float(value)
            except (TypeError, ValueError):
                pass
            if labels:
                entry["labels"] = dict(labels)
            return True

    def create_scheduler(self, plugin_id: str):
        with self._lock:
            rec = self._records.get(plugin_id)
            if rec is None:
                raise RuntimeError("插件记录不存在")
            factory = self.scheduler_factory or _default_scheduler
            wrapper = _HostScheduler(self, plugin_id, factory())
            rec.runtime.scheduler = wrapper
            return wrapper

    def note_diagnostic(self, plugin_id: str, code: str, message: str, **extra) -> None:
        with self._lock:
            rec = self._records.get(plugin_id)
            if rec is None:
                return
            self._add_diagnostic(rec, code, message, **extra)

    def _add_diagnostic(self, rec: PluginRecord, code: str, message: str, **extra) -> None:
        item = {"code": code, "message": message, "ts": time.time()}
        item.update(extra)
        rec.diagnostics.append(item)
        if len(rec.diagnostics) > MAX_DIAGNOSTICS:
            del rec.diagnostics[: len(rec.diagnostics) - MAX_DIAGNOSTICS]

    def _add_diagnostic_by_id(self, plugin_id: str, code: str, message: str, **extra) -> None:
        rec = self._records.get(plugin_id)
        if rec is not None:
            self._add_diagnostic(rec, code, message, **extra)

    # ------------------------------------------------------------ 查询面
    def get_record(self, plugin_id: str) -> PluginRecord | None:
        with self._lock:
            return self._records.get(plugin_id)

    def plugin_ids(self) -> list[str]:
        with self._lock:
            return sorted(self._records)

    def registered_sources(self, plugin_id: str | None = None) -> list[Any]:
        with self._lock:
            if plugin_id is not None:
                rec = self._records.get(plugin_id)
                return list(rec.runtime.sources) if rec else []
            return [src for rec in self._records.values() for src in rec.runtime.sources]

    def registered_policies(self, plugin_id: str | None = None) -> list[Any]:
        with self._lock:
            if plugin_id is not None:
                rec = self._records.get(plugin_id)
                return list(rec.runtime.policies) if rec else []
            return [policy for rec in self._records.values() for policy in rec.runtime.policies]

    def settings_domains(self) -> list[SettingsDomain]:
        """仅返回运行中插件注册的设置域（停用/未启用/未安装不可见）。"""
        with self._lock:
            domains = [
                domain
                for rec in self._records.values()
                if rec.state == "running"
                for domain in rec.runtime.settings_domains
            ]
        return sorted(domains, key=lambda item: (item.order, item.id))

    def startup_steps(self) -> list[StartupStep]:
        with self._lock:
            steps = [
                step
                for rec in self._records.values()
                if rec.state in ("running", "starting")
                for step in rec.runtime.startup_steps
            ]
        return sorted(steps, key=lambda item: (item.order, item.id))

    def feature_catalog(self) -> list[dict]:
        with self._lock:
            return [item for rec in sorted(self._records.values(), key=lambda r: r.plugin_id) for item in self._features_status(rec)]

    def _features_status(self, rec: PluginRecord) -> list[dict]:
        result: list[dict] = []
        for feature in sorted(rec.features.values(), key=lambda item: item.id):
            result.append({
                "id": feature.id,
                "name": feature.name,
                "desc": feature.desc,
                "requires": list(feature.requires),
                "plugin_id": rec.plugin_id,
                "default_enabled": bool(feature.default_enabled) and feature.id not in DEFAULT_OFF_FEATURES,
                "enabled": self._is_feature_enabled(rec, feature.id),
            })
        return result

    def status(self) -> dict:
        with self._lock:
            return {
                "plugins_dir": str(self.plugins_dir),
                "state_path": str(self.state_path),
                "core_version": self.core_version,
                "api_version": self.api_version,
                "started": self._started,
                "plugins": [
                    self._status_dict(rec)
                    for rec in sorted(self._records.values(), key=lambda item: item.plugin_id)
                ],
            }

    def _status_dict(self, rec: PluginRecord) -> dict:
        manifest = rec.manifest
        return {
            "id": rec.plugin_id,
            "name": manifest.name if manifest else "",
            "description": manifest.description if manifest else "",
            "icon": manifest.icon if manifest else "",
            "version": manifest.version if manifest else "",
            "api_version": manifest.api_version if manifest else None,
            "core_requires": manifest.core_requires if manifest else "",
            "schema_version": manifest.schema_version if manifest else None,
            "kind": manifest.kind if manifest else "",
            "entrypoint": manifest.entrypoint if manifest else "",
            "installed": rec.installed,
            "enabled": rec.enabled,
            "state": rec.state,
            "compatible": rec.compatible,
            "reasons": list(rec.reasons),
            "error": rec.error,
            "integrity_ok": rec.integrity_ok,
            "signature_verified": rec.signature_verified,
            "capabilities": list(manifest.capabilities) if manifest else [],
            "license": license_to_dict(manifest.license) if manifest else None,
            "plugin_dir": str(rec.plugin_dir) if rec.plugin_dir else "",
            "features": self._features_status(rec),
            "enabled_features": sorted(rec.enabled_features),
            "consecutive_failures": rec.consecutive_failures,
            "total_failures": rec.total_failures,
            "diagnostics": copy.deepcopy(rec.diagnostics),
            "metrics": copy.deepcopy(rec.metrics),
            "last_source_status": copy.deepcopy(rec.last_source_status),
            "settings_domains": [
                {
                    "id": domain.id,
                    "title": domain.title,
                    "order": domain.order,
                    "feature_id": domain.feature_id,
                    "plugin_id": domain.plugin_id,
                    "keywords": list(domain.keywords),
                }
                for domain in sorted(rec.runtime.settings_domains, key=lambda item: (item.order, item.id))
            ],
            "startup_steps": [
                {
                    "id": step.id,
                    "label": step.label,
                    "order": step.order,
                    "required": step.required,
                    "plugin_id": step.plugin_id,
                }
                for step in sorted(rec.runtime.startup_steps, key=lambda item: (item.order, item.id))
            ],
            "last_started_at": rec.last_started_at,
        }

    def plugin_status(self, plugin_id: str) -> dict | None:
        with self._lock:
            rec = self._records.get(plugin_id)
            return self._status_dict(rec) if rec is not None else None

    def plugin_runtime_status(self, plugin_id: str) -> dict | None:
        """读取运行中插件可选的 status() 详情（异常隔离，不持锁调用插件）。"""
        with self._lock:
            rec = self._records.get(plugin_id)
            plugin = rec.runtime.plugin if rec is not None else None
            last_status = copy.deepcopy(rec.last_source_status) if rec is not None else {}
        fn = getattr(plugin, "status", None)
        data: dict = {}
        if callable(fn):
            try:
                raw = fn()
            except Exception:  # noqa: BLE001 - 插件状态查询异常不影响宿主
                raw = None
            if isinstance(raw, Mapping):
                data = copy.deepcopy(dict(raw))
        if plugin is None:
            return None
        if not callable(fn) and not data and not last_status:
            return None
        source = data.get("source")
        if not isinstance(source, Mapping) or not source:
            if last_status:
                source = {
                    key: last_status.get(key)
                    for key in ("state", "connected", "error", "hint", "room",
                                "platform", "reconnects")
                    if last_status.get(key) is not None
                }
                if last_status.get("detail") and "detail" not in source:
                    source["detail"] = last_status.get("detail")
            else:
                source = {}
        data["source"] = dict(source)
        data.setdefault("last_source_status", last_status)
        return data

    # ------------------------------------------------------------ 许可/试用
    def license_info(self, plugin_id: str) -> LicenseInfo | None:
        with self._lock:
            rec = self._records.get(plugin_id)
            if rec is None or rec.manifest is None:
                return None
            return rec.manifest.license

    def _trial_days(self, plugin_id: str) -> int:
        info = self.license_info(plugin_id)
        return info.trial_days if info is not None else DEFAULT_TRIAL_DAYS

    def trial_status(self, plugin_id: str, *, now=None) -> TrialStatus:
        return self.license_store.status(plugin_id, now=now, trial_days=self._trial_days(plugin_id))

    def start_trial(self, plugin_id: str, *, now=None) -> TrialStatus:
        return self.license_store.start_trial(plugin_id, now=now, trial_days=self._trial_days(plugin_id))

    def activate_plugin(self, plugin_id: str, *, now=None) -> TrialStatus:
        return self.license_store.activate(plugin_id, now=now)

    def paid_features_enabled(self, plugin_id: str, *, now=None) -> bool:
        return self.trial_status(plugin_id, now=now).paid_features_enabled

    def purchase_prompt(
        self,
        plugin_id: str,
        *,
        now=None,
        purchase_url: str = "",
        contact: str = "",
    ) -> str:
        status = self.trial_status(plugin_id, now=now)
        return build_purchase_prompt(
            self.license_info(plugin_id),
            expired=not status.paid_features_enabled,
            remaining_days=status.remaining_days,
            purchase_url=purchase_url,
            contact=contact,
        )


class PluginHost(PluginRegistry):
    """宿主入口（与 :class:`PluginRegistry` 同实现；语义上更贴近应用集成侧）。"""
