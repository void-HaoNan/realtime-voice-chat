# -*- coding: utf-8 -*-
"""插件契约（公开核心侧，纯 stdlib、零 Qt）：manifest / 协议 / 上下文 / 许可。

本模块只定义**契约与纯逻辑**，不扫描目录、不 import 插件代码、不碰 Qt：

- :class:`PluginManifest` / :func:`parse_manifest`：manifest 解析与字段校验；
  未知字段忽略，非法值抛 :class:`PluginManifestError`（中文消息）。
- :func:`check_compatibility`：``api_version`` 主版本与 ``core_requires`` 版本区间
  兼容性检查；不满足时返回中文原因列表。
- 协议与数据类：:class:`EventSource` / :class:`InteractionPolicy` /
  :class:`SettingsDomain` / :class:`Capability` / :class:`TurnProposal` /
  :class:`InputEvent` / :class:`Decision` / :class:`Plugin`。
- :class:`PluginContext`：插件访问宿主的唯一入口（注册 source/policy/settings_domain/
  feature/startup_step、voice.submit、config 命名空间、keyring 命名空间、log、
  metrics、scheduler）；缺失 manifest 声明的 capability 时只禁用对应能力并记录诊断。
- 许可元数据与本地试用状态从 :mod:`pet.plugin_license` 再导出。

插件代码约定（私有插件包实现）：
- entrypoint 模块暴露 ``create_plugin()``（优先）、``Plugin`` 类或 ``plugin`` 实例；
- 实例提供 ``start(ctx)`` / ``stop()``；
- 插件只能通过 ``PluginContext`` 访问宿主服务，不得直接改全局配置或持有 Qt 对象。
"""
from __future__ import annotations

import copy
import json
import logging
import re
import threading
from collections import deque
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Mapping, Protocol, Sequence

from .plugin_license import (
    DEFAULT_TRIAL_DAYS,
    LicenseActivation,
    LicenseError,
    LicenseInfo,
    LicenseStateStore,
    TrialStatus,
    build_purchase_prompt,
    build_trial_prompt,
    license_to_dict,
    parse_license,
)

__all__ = [
    "API_VERSION",
    "CAPABILITIES",
    "Capability",
    "CompatibilityResult",
    "DEFAULT_OFF_FEATURES",
    "Decision",
    "EventSource",
    "InputEvent",
    "IntegrityInfo",
    "InteractionPolicy",
    "PLUGIN_API_VERSION",
    "PLUGIN_FEATURE_LIVE_DANMAKU",
    "PLUGIN_TRUSTED_PUBLIC_KEY",
    "PLUGIN_KINDS",
    "Plugin",
    "PluginConfigNamespace",
    "PluginContext",
    "PluginFeature",
    "PluginKeyringNamespace",
    "PluginLegacyConfig",
    "PluginLogger",
    "PluginManifest",
    "PluginManifestError",
    "PluginMetrics",
    "PluginVoiceProxy",
    "SettingsDomain",
    "StartupStep",
    "SUPPORTED_API_VERSIONS",
    "TurnProposal",
    "check_compatibility",
    "compare_versions",
    "current_core_version",
    "normalize_version",
    "manifest_signing_bytes",
    "parse_manifest",
    "parse_requires",
    "split_entrypoint",
    "version_satisfies",
    # 许可与试用（来自 plugin_license）
    "DEFAULT_TRIAL_DAYS",
    "LicenseActivation",
    "LicenseError",
    "LicenseInfo",
    "LicenseStateStore",
    "TrialStatus",
    "build_purchase_prompt",
    "build_trial_prompt",
    "license_to_dict",
    "parse_license",
]

#: 当前主程序支持的插件 API 主版本（api_version 是整数主版本号）。
PLUGIN_API_VERSION = 1
API_VERSION = PLUGIN_API_VERSION
#: 向后兼容窗口：可接受的 api_version 主版本集合。
SUPPORTED_API_VERSIONS: tuple[int, ...] = (1,)

PLUGIN_KINDS = ("in_process", "worker")

#: 直播/弹幕功能默认关闭：不在功能激活迁移基线里，必须用户手动启用。
PLUGIN_FEATURE_LIVE_DANMAKU = "live_danmaku"
DEFAULT_OFF_FEATURES: frozenset[str] = frozenset({PLUGIN_FEATURE_LIVE_DANMAKU})

#: 官方插件发布签名公钥（Ed25519，32 字节十六进制）。发布包强制验签。
PLUGIN_TRUSTED_PUBLIC_KEY: str = "88edaf661e8a365d6eb1fef238886ddb9f5153882c2e79ad58d85b4f443d1d22"

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_MANIFEST_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_RANGE_VERSION_RE = re.compile(r"^v?(\d+(?:\.\d+)*)$")
_CLAUSE_RE = re.compile(r"^(>=|<=|==|!=|>|<|=|\^|~)?\s*(v?\d+(?:\.\d+)*)$")
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class PluginManifestError(ValueError):
    """插件 manifest / 版本区间不合法（消息可直接展示给用户或构建者）。"""


# ---------------------------------------------------------------- 版本与区间
def normalize_version(value) -> tuple[int, ...]:
    """把 ``"1.2.3"`` / ``"v0.1"`` 归一成可比较的整数元组（去掉尾部 0）。"""
    text = str(value or "").strip()
    match = _RANGE_VERSION_RE.match(text)
    if not match:
        raise PluginManifestError(f"版本号格式无效：{value!r}（应为 1.2.3）")
    parts = [int(part) for part in match.group(1).split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def compare_versions(left: str, right: str) -> int:
    """比较两个版本号：left < right 返回 -1，相等 0，大于 1。"""
    a = normalize_version(left)
    b = normalize_version(right)
    return (a > b) - (a < b)


def parse_requires(spec) -> tuple[tuple[str, tuple[int, ...]], ...]:
    """解析 ``core_requires``（如 ``">=5.0,<6.0"``）为 ``(op, version)`` 列表。

    支持 ``>= > <= < == = != ^ ~``，逗号分隔多条约束；``*`` 表示任意版本。
    """
    text = str(spec or "").strip()
    if not text:
        raise PluginManifestError("core_requires 不能为空")
    if text == "*":
        return ()
    clauses: list[tuple[str, tuple[int, ...]]] = []
    for raw in text.split(","):
        part = raw.strip()
        if not part:
            raise PluginManifestError(f"core_requires 版本区间格式无效：{spec!r}")
        match = _CLAUSE_RE.match(part)
        if not match:
            raise PluginManifestError(f"core_requires 版本区间格式无效：{spec!r}")
        op = match.group(1) or "=="
        if op == "=":
            op = "=="
        clauses.append((op, normalize_version(match.group(2))))
    return tuple(clauses)


def version_satisfies(version: str, requires) -> bool:
    """主程序版本是否满足 ``core_requires`` 区间。"""
    ver = normalize_version(version)
    clauses = parse_requires(requires) if isinstance(requires, str) else tuple(requires)
    for op, target in clauses:
        if op == "==" and not (ver == target):
            return False
        if op == "!=" and not (ver != target):
            return False
        if op == ">=" and not (ver >= target):
            return False
        if op == ">" and not (ver > target):
            return False
        if op == "<=" and not (ver <= target):
            return False
        if op == "<" and not (ver < target):
            return False
        if op == "^":
            if not (ver >= target):
                return False
            if target[0] > 0:
                upper: tuple[int, ...] = (target[0] + 1,)
            elif len(target) > 1:
                upper = (0, target[1] + 1)
            else:
                upper = (1,)
            if not (ver < upper):
                return False
        if op == "~":
            if not (ver >= target):
                return False
            upper = (target[0], target[1] + 1) if len(target) > 1 else (target[0] + 1,)
            if not (ver < upper):
                return False
    return True


def current_core_version() -> str:
    try:
        from . import __version__  # noqa: PLC0415 - 惰性读取，避免导入环

        return str(__version__ or "0.0.0")
    except Exception:  # noqa: BLE001 - 版本读取失败按 0.0.0 兜底
        return "0.0.0"


# ---------------------------------------------------------------- Capability
class Capability:
    """插件能力名常量与归一化（manifest.capabilities 声明后才授予）。"""

    VOICE_EXTERNAL_INPUT = "voice.external_input"
    SETTINGS_DOMAIN = "settings.domain"
    NETWORK_REQUEST = "network.request"
    KEYRING_READ = "keyring.read"
    PROCESS_SPAWN = "process.spawn"
    SPEECH_PRESENT = "speech.present"
    METRICS_EMIT = "metrics.emit"

    ALL: frozenset[str] = frozenset({
        VOICE_EXTERNAL_INPUT,
        SETTINGS_DOMAIN,
        NETWORK_REQUEST,
        KEYRING_READ,
        PROCESS_SPAWN,
        SPEECH_PRESENT,
        METRICS_EMIT,
    })

    @classmethod
    def normalize(cls, values) -> tuple[str, ...]:
        """把 manifest 的 capabilities 归一成已知能力集合（未知项忽略、保序去重）。"""
        if values is None:
            return ()
        if not isinstance(values, (list, tuple)):
            raise PluginManifestError("manifest 的 capabilities 必须是字符串列表")
        result: list[str] = []
        seen: set[str] = set()
        for item in values:
            if not isinstance(item, str):
                raise PluginManifestError("manifest 的 capabilities 必须是字符串列表")
            name = item.strip()
            if name in cls.ALL and name not in seen:
                seen.add(name)
                result.append(name)
        return tuple(result)


CAPABILITIES = Capability


# ---------------------------------------------------------------- Manifest
def manifest_signing_bytes(doc) -> bytes:
    """待签名内容：去掉 integrity.signature 后的规范化 JSON（UTF-8）。"""
    payload = copy.deepcopy(doc) if isinstance(doc, dict) else {}
    integrity = payload.get("integrity")
    if isinstance(integrity, dict):
        integrity.pop("signature", None)
        integrity.pop("signed", None)
        if not integrity:
            payload.pop("integrity", None)
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


@dataclass(frozen=True)
class IntegrityInfo:
    """插件包完整性信息：SHA-256 摘要 + 可选 Ed25519 签名。"""

    sha256: str = ""
    signature: str = ""
    algorithm: str = "ed25519"
    key_id: str = ""

    def to_dict(self) -> dict:
        payload = {"sha256": self.sha256, "signature": self.signature}
        if self.algorithm:
            payload["algorithm"] = self.algorithm
        if self.key_id:
            payload["key_id"] = self.key_id
        return payload


def _parse_integrity(doc) -> IntegrityInfo:
    if doc is None:
        return IntegrityInfo()
    if not isinstance(doc, dict):
        raise PluginManifestError("manifest 的 integrity 必须是对象")
    sha256 = str(doc.get("sha256") or "").strip().lower()
    if sha256 and not re.match(r"^[0-9a-f]{64}$", sha256):
        raise PluginManifestError("manifest 的 integrity.sha256 必须是 64 位十六进制摘要")
    algorithm = "ed25519"
    key_id = ""
    signature_raw = doc.get("signature")
    signature = ""
    if isinstance(signature_raw, dict):
        signature = str(signature_raw.get("sig") or signature_raw.get("signature") or "").strip()
        algorithm = str(signature_raw.get("alg") or signature_raw.get("algorithm") or "ed25519").strip().lower()
        key_id = str(signature_raw.get("key_id") or "").strip()
    elif signature_raw is not None:
        signature = str(signature_raw).strip()
    if signature and algorithm != "ed25519":
        raise PluginManifestError(f"不支持的插件签名算法：{algorithm!r}（仅支持 ed25519）")
    return IntegrityInfo(sha256=sha256, signature=signature, algorithm=algorithm, key_id=key_id)


def _require_str(doc: Mapping, key: str, *, field_name: str) -> str:
    value = doc.get(key)
    if not isinstance(value, str):
        raise PluginManifestError(f"{field_name} 必须是字符串")
    text = value.strip()
    if not text:
        raise PluginManifestError(f"{field_name} 不能为空")
    return text


def _require_int(doc: Mapping, key: str, *, field_name: str) -> int:
    value = doc.get(key)
    if isinstance(value, bool) or value is None:
        raise PluginManifestError(f"{field_name} 必须是整数：{value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    raise PluginManifestError(f"{field_name} 必须是整数：{value!r}")


def _validate_module_name(text: str) -> str:
    if ".." in text:
        raise PluginManifestError(f"插件 entrypoint 不能包含 ..：{text!r}")
    parts = text.split(".")
    if not parts or any(not _IDENT_RE.match(part) for part in parts):
        raise PluginManifestError(f"插件 entrypoint 模块名无效：{text!r}")
    return text


def _validate_attr_name(text: str) -> str:
    parts = text.split(".")
    if not parts or any(not _IDENT_RE.match(part) for part in parts):
        raise PluginManifestError(f"插件 entrypoint 属性名无效：{text!r}")
    return text


def _safe_entrypoint(value) -> str:
    text = str(value or "").strip()
    if not text:
        raise PluginManifestError("插件 entrypoint 不能为空")
    normalized = text.replace("\\", "/")
    if normalized.startswith("/") or normalized.startswith("~") or "\x00" in normalized:
        raise PluginManifestError(f"插件 entrypoint 必须是插件目录内的相对路径：{value!r}")
    if len(normalized) >= 2 and normalized[0].isalpha() and normalized[1] == ":":
        raise PluginManifestError(f"插件 entrypoint 必须是插件目录内的相对路径：{value!r}")
    if ":" in normalized:
        if normalized.count(":") != 1:
            raise PluginManifestError(f"插件 entrypoint 格式无效：{value!r}")
        module_part, attr_part = normalized.split(":", 1)
        if "/" in module_part:
            raise PluginManifestError(f"插件 entrypoint 格式无效：{value!r}")
        module_name = _validate_module_name(module_part.strip())
        attr_name = _validate_attr_name(attr_part.strip())
        return f"{module_name}:{attr_name}"
    if "/" in normalized or normalized.endswith(".py"):
        parts = [part for part in normalized.split("/") if part not in ("", ".")]
        if not parts or any(part == ".." for part in parts):
            raise PluginManifestError(f"插件 entrypoint 不能包含 .. 或越出插件目录：{value!r}")
        if any(":" in part for part in parts):
            raise PluginManifestError(f"插件 entrypoint 必须是插件目录内的相对路径：{value!r}")
        return "/".join(parts)
    if ".." in normalized:
        raise PluginManifestError(f"插件 entrypoint 不能包含 .. 或越出插件目录：{value!r}")
    return _validate_module_name(normalized)


def split_entrypoint(entrypoint: str) -> tuple[str, str, str]:
    """拆分 entrypoint 为 ``(kind, target, attr)``。

    ``kind`` 为 ``"path"``（相对文件路径）或 ``"module"``（Python 模块）；
    ``attr`` 是 ``module:attr`` 指定的属性路径（未指定为空字符串）。
    """
    normalized = _safe_entrypoint(entrypoint)
    if ":" in normalized:
        module_name, attr_name = normalized.split(":", 1)
        return "module", module_name, attr_name
    if "/" in normalized or normalized.endswith(".py"):
        return "path", normalized, ""
    return "module", normalized, ""


@dataclass(frozen=True)
class PluginManifest:
    id: str
    name: str
    version: str
    api_version: int
    core_requires: str
    schema_version: int
    kind: str
    entrypoint: str
    capabilities: tuple[str, ...] = ()
    integrity: IntegrityInfo = field(default_factory=IntegrityInfo)
    license: LicenseInfo = field(default_factory=LicenseInfo)
    description: str = ""
    icon: str = ""
    features: tuple[dict, ...] = ()
    #: 允许只读/清除的旧命名空间钥匙串引用（一次性迁移用；写一律拒绝）
    legacy_keyring_refs: tuple[str, ...] = ()
    raw_doc: dict = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_dict(cls, doc) -> "PluginManifest":
        return parse_manifest(doc)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "api_version": self.api_version,
            "core_requires": self.core_requires,
            "schema_version": self.schema_version,
            "kind": self.kind,
            "entrypoint": self.entrypoint,
            "capabilities": list(self.capabilities),
            "integrity": self.integrity.to_dict(),
            "license": license_to_dict(self.license),
            "description": self.description,
            "icon": self.icon,
            "features": [dict(item) for item in self.features],
            "legacy_keyring_refs": list(self.legacy_keyring_refs),
        }

    def check_compatibility(
        self,
        core_version: str | None = None,
        *,
        host_api_version: int = PLUGIN_API_VERSION,
    ) -> "CompatibilityResult":
        return check_compatibility(self, core_version, host_api_version=host_api_version)


def _parse_features(value) -> tuple[dict, ...]:
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise PluginManifestError("manifest 的 features 必须是数组")
    result: list[dict] = []
    for item in value:
        if isinstance(item, str):
            item = {"id": item}
        if not isinstance(item, dict):
            raise PluginManifestError("manifest.features 条目必须是对象")
        fid = str(item.get("id") or "").strip()
        if not fid or not _ID_RE.match(fid):
            raise PluginManifestError(f"manifest.features 的 id 无效：{item.get('id')!r}")
        name = str(item.get("name") or fid).strip() or fid
        desc = str(item.get("desc") or "").strip()
        raw_requires = item.get("requires") or ()
        if not isinstance(raw_requires, (list, tuple)):
            raise PluginManifestError(f"manifest.features.{fid}.requires 必须是数组")
        requires = tuple(str(part).strip() for part in raw_requires if str(part).strip())
        default_raw = item.get("default_enabled")
        if default_raw is not None and not isinstance(default_raw, bool):
            raise PluginManifestError(f"manifest.features.{fid}.default_enabled 必须是布尔值")
        result.append({
            "id": fid,
            "name": name,
            "desc": desc,
            "requires": requires,
            "default_enabled": bool(default_raw) if default_raw is not None else False,
        })
    return tuple(result)


def _parse_legacy_keyring_refs(value) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise PluginManifestError("manifest 的 legacy_keyring_refs 必须是字符串数组")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise PluginManifestError("manifest 的 legacy_keyring_refs 必须是字符串数组")
        text = item.strip()
        if not text:
            continue
        if text.startswith("plugin/"):
            raise PluginManifestError(
                f"legacy_keyring_refs 只能声明旧命名空间引用（plugin/ 前缀由宿主自动补全）：{text!r}")
        if text not in result:
            result.append(text)
    return tuple(result)


def _parse_icon(value) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    normalized = text.replace("\\", "/")
    if "\\" in text or text.startswith("/") or ":" in text:
        raise PluginManifestError("manifest.icon 必须是插件目录内的相对 .png 路径")
    parts = normalized.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise PluginManifestError("manifest.icon 必须是插件目录内的相对 .png 路径")
    if not normalized.lower().endswith(".png"):
        raise PluginManifestError("manifest.icon 必须是插件目录内的相对 .png 路径")
    return normalized


def parse_manifest(doc) -> PluginManifest:
    """校验并解析插件 manifest；未知字段忽略，非法值抛 ``PluginManifestError``。"""
    if not isinstance(doc, dict):
        raise PluginManifestError("插件 manifest 必须是 JSON 对象")
    plugin_id = _require_str(doc, "id", field_name="插件 manifest.id")
    if not _ID_RE.match(plugin_id) or ".." in plugin_id:
        raise PluginManifestError(
            f"插件 id 无效：{plugin_id!r}（只允许小写字母、数字、._-，且不能包含 ..）"
        )
    name = _require_str(doc, "name", field_name=f"插件 {plugin_id} 的 name")
    version = _require_str(doc, "version", field_name=f"插件 {plugin_id} 的 version")
    if not _MANIFEST_VERSION_RE.match(version):
        raise PluginManifestError(f"插件 {plugin_id} 的 version 格式无效：{version!r}（应为 1.2.3）")
    api_version = _require_int(doc, "api_version", field_name=f"插件 {plugin_id} 的 api_version")
    if api_version <= 0:
        raise PluginManifestError(f"插件 {plugin_id} 的 api_version 必须是正整数：{api_version!r}")
    core_requires = _require_str(doc, "core_requires", field_name=f"插件 {plugin_id} 的 core_requires")
    parse_requires(core_requires)
    schema_version = _require_int(doc, "schema_version", field_name=f"插件 {plugin_id} 的 schema_version")
    if schema_version <= 0:
        raise PluginManifestError(f"插件 {plugin_id} 的 schema_version 必须是正整数：{schema_version!r}")
    kind = _require_str(doc, "kind", field_name=f"插件 {plugin_id} 的 kind").lower()
    if kind not in PLUGIN_KINDS:
        raise PluginManifestError(
            f"插件 {plugin_id} 的 kind 不受支持：{kind!r}（只支持 in_process 或 worker）"
        )
    entrypoint = _safe_entrypoint(doc.get("entrypoint"))
    capabilities = Capability.normalize(doc.get("capabilities"))
    integrity = _parse_integrity(doc.get("integrity"))
    try:
        license_info = parse_license(doc.get("license"))
    except LicenseError as exc:
        raise PluginManifestError(str(exc)) from exc
    description = str(doc.get("description") or "").strip()
    icon = _parse_icon(doc.get("icon"))
    features = _parse_features(doc.get("features"))
    legacy_refs = _parse_legacy_keyring_refs(doc.get("legacy_keyring_refs"))
    return PluginManifest(
        id=plugin_id,
        name=name,
        version=version,
        api_version=api_version,
        core_requires=core_requires,
        schema_version=schema_version,
        kind=kind,
        entrypoint=entrypoint,
        capabilities=capabilities,
        integrity=integrity,
        license=license_info,
        description=description,
        icon=icon,
        features=features,
        legacy_keyring_refs=legacy_refs,
        raw_doc=copy.deepcopy(doc),
    )


@dataclass(frozen=True)
class CompatibilityResult:
    ok: bool
    reasons: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return self.ok


def check_compatibility(
    manifest: PluginManifest,
    core_version: str | None = None,
    *,
    host_api_version: int = PLUGIN_API_VERSION,
) -> CompatibilityResult:
    """检查插件与当前主程序/API 的兼容性；不满足返回中文原因。"""
    reasons: list[str] = []
    supported = tuple(dict.fromkeys((*SUPPORTED_API_VERSIONS, int(host_api_version))))
    if manifest.api_version not in supported:
        supported_text = "/".join(f"v{value}" for value in supported)
        reasons.append(
            f"插件 API 版本不兼容：插件需要 API v{manifest.api_version}，"
            f"当前主程序仅支持 API {supported_text}（请获取与当前主程序匹配的新版插件包）"
        )
    core = core_version or current_core_version()
    try:
        satisfied = version_satisfies(core, manifest.core_requires)
    except PluginManifestError as exc:
        reasons.append(f"插件 core_requires 版本区间无效：{exc}")
    else:
        if not satisfied:
            reasons.append(
                f"主程序版本 {core} 不满足插件要求 {manifest.core_requires}"
                "（请升级主程序或获取兼容的插件包）"
            )
    return CompatibilityResult(ok=not reasons, reasons=tuple(reasons))


# ---------------------------------------------------------------- 协议与数据类
@dataclass(frozen=True)
class InputEvent:
    """外部输入事件（弹幕/礼物等）；默认不可信（trust="external"）。"""

    source: str
    kind: str = "message"
    who: str = ""
    text: str = ""
    user_id: str = ""
    native_id: str = ""
    ts: float = 0.0
    trust: str = "external"
    meta: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.meta, dict):
            object.__setattr__(self, "meta", dict(self.meta or {}))

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "kind": self.kind,
            "who": self.who,
            "text": self.text,
            "user_id": self.user_id,
            "native_id": self.native_id,
            "ts": self.ts,
            "trust": self.trust,
            "meta": dict(self.meta),
        }


@dataclass(frozen=True)
class Decision:
    """策略分类结果：tier 1=P1（高价值）…4=P4（丢弃/纯水）。"""

    tier: int = 3
    accept: bool = True
    drop_reason: str = ""
    speak: bool = True
    dedupe_key: str = ""
    ttl: int = 20000

    @classmethod
    def drop(cls, reason: str = "", *, tier: int = 4, **overrides) -> "Decision":
        fields = {"tier": tier, "accept": False, "drop_reason": str(reason), "speak": False}
        fields.update(overrides)
        return cls(**fields)

    def to_dict(self) -> dict:
        return {
            "tier": self.tier,
            "accept": self.accept,
            "drop_reason": self.drop_reason,
            "speak": self.speak,
            "dedupe_key": self.dedupe_key,
            "ttl": self.ttl,
        }


@dataclass(frozen=True)
class TurnProposal:
    """插件提交给公开核心仲裁器的外部回合提案。"""

    source: str
    tier: int = 3
    items: tuple[Any, ...] = ()
    prompt: str = ""
    speak: bool = True
    bubble: bool = True
    display_prefix: str = ""
    created_ms: int = 0
    deadline_ms: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.items, tuple):
            object.__setattr__(self, "items", tuple(self.items or ()))
        raw_bubble = self.bubble
        if not isinstance(raw_bubble, bool):
            text = str(raw_bubble or "").strip()
            object.__setattr__(self, "bubble", bool(text))
            if text and not str(self.display_prefix or "").strip():
                object.__setattr__(self, "display_prefix", text)

    @staticmethod
    def _item_to_dict(item: Any) -> dict:
        if isinstance(item, Mapping):
            data = dict(item)
        elif callable(getattr(item, "to_dict", None)):
            data = dict(item.to_dict())
        else:
            data = {}
            for name in ("text", "who", "kind", "user_id", "native_id", "tier",
                         "speak", "ts_ms", "source", "room", "meta"):
                if hasattr(item, name):
                    data[name] = getattr(item, name)
        meta = data.get("meta")
        meta_dict = dict(meta) if isinstance(meta, Mapping) else {}
        who = str(data.get("who") or meta_dict.get("who") or "" or "")
        data["who"] = who
        if who:
            meta_dict["who"] = who
        data["text"] = str(data.get("text") or "")
        kind = str(data.get("kind") or meta_dict.get("kind") or "").strip()
        if kind:
            data["kind"] = kind
            meta_dict.setdefault("kind", kind)
        data["meta"] = meta_dict
        return data

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "tier": self.tier,
            "items": [self._item_to_dict(item) for item in self.items],
            "prompt": self.prompt,
            "speak": bool(self.speak),
            "bubble": bool(self.bubble),
            "display_prefix": str(self.display_prefix or ""),
            "created_ms": self.created_ms,
            "deadline_ms": self.deadline_ms,
        }


@dataclass(frozen=True)
class SettingsDomain:
    """插件注册到设置页的设置域。

    声明式回调（推荐）：宿主在「插件」页的插件卡片内统一渲染设置；
    ``build_page`` 仅作自定义页面兜底（``field_groups`` 可调用时优先走声明式）。
    """

    id: str
    title: str
    order: int = 100
    feature_id: str = ""
    build_page: Callable | None = None
    apply: Callable | None = None
    keywords: tuple[str, ...] = ()
    plugin_id: str = ""
    field_groups: Callable | None = None
    values: Callable | None = None
    run_action: Callable | None = None
    action_status: Callable | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.keywords, tuple):
            object.__setattr__(self, "keywords", tuple(self.keywords or ()))

    def with_plugin(self, plugin_id: str) -> "SettingsDomain":
        return replace(self, plugin_id=plugin_id)


@dataclass(frozen=True)
class PluginFeature:
    """插件向功能管理页登记的功能条目（默认关闭，live_danmaku 强制默认关）。"""

    id: str
    name: str = ""
    desc: str = ""
    requires: tuple[str, ...] = ()
    default_enabled: bool = False
    plugin_id: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.requires, tuple):
            object.__setattr__(self, "requires", tuple(self.requires or ()))
        if not self.name:
            object.__setattr__(self, "name", self.id)

    @property
    def feature_id(self) -> str:
        return self.id


@dataclass(frozen=True)
class StartupStep:
    """插件注册到启动编排的检查步骤。"""

    id: str
    label: str = ""
    check: Callable | None = None
    order: int = 100
    required: bool = False
    plugin_id: str = ""


class EventSource(Protocol):
    """外部事件源：宿主在插件启动后调用 start(emit, status)，停止时调用 stop()。"""

    def start(self, emit: Callable[[InputEvent], None], status: Callable[..., None] | None = None) -> None: ...

    def stop(self) -> None: ...

    def status(self) -> Any: ...


class InteractionPolicy(Protocol):
    """交互策略：事件分类 + 构建回合提案。"""

    def classify(self, event: InputEvent) -> Decision: ...

    def build_proposal(self, items: Sequence[InputEvent]) -> TurnProposal: ...


class Plugin(Protocol):
    """插件实例生命周期。"""

    def start(self, ctx: "PluginContext") -> None: ...

    def stop(self) -> None: ...


# ---------------------------------------------------------------- 日志/指标/调度辅助
class PluginLogger:
    """插件命名空间日志器：异常不向插件抛出。"""

    def __init__(self, plugin_id: str):
        self.plugin_id = plugin_id
        self._logger = logging.getLogger(f"dsh-pet-standalone.plugin.{plugin_id}")

    def _log(self, level: int, message, *args, **kwargs) -> None:
        try:
            self._logger.log(level, message, *args, **kwargs)
        except Exception:  # noqa: BLE001 - 日志失败不影响插件
            pass

    def debug(self, message, *args, **kwargs) -> None:
        self._log(logging.DEBUG, message, *args, **kwargs)

    def info(self, message, *args, **kwargs) -> None:
        self._log(logging.INFO, message, *args, **kwargs)

    def warning(self, message, *args, **kwargs) -> None:
        self._log(logging.WARNING, message, *args, **kwargs)

    def error(self, message, *args, **kwargs) -> None:
        self._log(logging.ERROR, message, *args, **kwargs)

    def exception(self, message, *args, **kwargs) -> None:
        self._log(logging.ERROR, message, *args, exc_info=True, **kwargs)

    def __call__(self, message, *args, **kwargs) -> None:
        """兼容插件把 ``ctx.log`` 当作可调用函数的写法。"""
        self.info(message, *args, **kwargs)


class PluginLegacyConfig:
    """旧主配置的只读适配视图（供插件一次性迁移 ``voice_chat_danmaku_*`` 键）。"""

    def __init__(self, source: Any = None):
        self._source = source

    def get(self, key: str, default=None):
        source = self._source
        if source is None:
            return default
        if isinstance(source, Mapping):
            return source.get(key, default)
        getter = getattr(source, "get", None)
        if callable(getter):
            try:
                return getter(key, default)
            except TypeError:
                try:
                    return getter(key)
                except Exception:  # noqa: BLE001 - 旧配置读取失败按缺失处理
                    return default
            except Exception:  # noqa: BLE001
                return default
        if callable(source):
            try:
                return source(key, default)
            except TypeError:
                try:
                    return source(key)
                except TypeError:
                    pass
                except Exception:  # noqa: BLE001
                    return default
                try:
                    data = source()
                except Exception:  # noqa: BLE001
                    return default
                if isinstance(data, Mapping):
                    return data.get(key, default)
            except Exception:  # noqa: BLE001
                return default
        return default

    def __contains__(self, key: object) -> bool:
        sentinel = object()
        return isinstance(key, str) and self.get(key, sentinel) is not sentinel

    def __getitem__(self, key: str):
        sentinel = object()
        value = self.get(key, sentinel)
        if value is sentinel:
            raise KeyError(key)
        return value

    def snapshot(self) -> dict:
        source = self._source
        if isinstance(source, Mapping):
            return dict(source)
        if callable(source):
            try:
                data = source()
            except Exception:  # noqa: BLE001
                data = None
            if isinstance(data, Mapping):
                return dict(data)
        return {}

    def __bool__(self) -> bool:
        return True


class _NullScheduler:
    def start(self, interval_ms, callback) -> None:
        return None

    def stop(self) -> None:
        return None


class PluginConfigNamespace:
    """插件自己的配置命名空间（不写主程序 config.json，不存密钥）。"""

    def __init__(self, ctx: "PluginContext"):
        self._ctx = ctx

    def get(self, key: str, default=None):
        if not self._ctx._ensure_open():
            return default
        try:
            return self._ctx._backend.config_get(self._ctx.plugin_id, key, default)
        except Exception:  # noqa: BLE001 - 宿主异常隔离
            self._ctx.log.exception("读取插件配置失败：%s", key)
            return default

    def set(self, key: str, value) -> bool:
        if not self._ctx._ensure_open():
            return False
        if not isinstance(key, str) or not key.strip():
            self._ctx._note_diagnostic("invalid_config_key", f"配置键无效：{key!r}")
            return False
        try:
            return bool(self._ctx._backend.config_set(self._ctx.plugin_id, key, value))
        except Exception as exc:  # noqa: BLE001
            self._ctx.log.exception("写入插件配置失败：%s", key)
            self._ctx._note_diagnostic("config_error", f"写入插件配置失败：{exc}")
            return False

    def delete(self, key: str) -> bool:
        if not self._ctx._ensure_open():
            return False
        try:
            return bool(self._ctx._backend.config_delete(self._ctx.plugin_id, key))
        except Exception as exc:  # noqa: BLE001
            self._ctx.log.exception("删除插件配置失败：%s", key)
            self._ctx._note_diagnostic("config_error", f"删除插件配置失败：{exc}")
            return False

    def snapshot(self) -> dict:
        if not self._ctx._ensure_open():
            return {}
        try:
            return dict(self._ctx._backend.config_snapshot(self._ctx.plugin_id))
        except Exception:  # noqa: BLE001
            self._ctx.log.exception("读取插件配置快照失败")
            return {}

    def all(self) -> dict:
        return self.snapshot()

    def __getitem__(self, key: str):
        return self.get(key)

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key in self.snapshot()


class PluginKeyringNamespace:
    """插件 keyring 命名空间：``plugin/<plugin_id>/<key>``，密钥永不进配置。

    三类引用：
    - 自有：``plugin/<plugin_id>/…`` 或裸键（补全前缀）——读 / 写 / 清除 / persisted 全放行；
    - manifest ``legacy_keyring_refs`` 声明的旧引用：**只放行读、清除与 persisted**，写一律拒绝
      （旧引用只用于一次性迁移读取与清理）；
    - 其它任何引用（含 ``voice_chat/doubao_key``、别的插件命名空间）：全部拒绝并记
      ``keyring_denied`` 诊断。
    """

    def __init__(self, ctx: "PluginContext"):
        self._ctx = ctx

    def _resolve(self, key: str) -> tuple[str, str]:
        """返回 ``(完整引用, 类别)``；类别取值 ``own`` / ``legacy`` / ``denied``。"""
        text = str(key or "").strip()
        if not text:
            return "", "denied"
        own_prefix = f"plugin/{self._ctx.plugin_id}/"
        if text.startswith(own_prefix):
            return text, "own"
        if "/" not in text:
            return f"{own_prefix}{text}", "own"
        if text in self._ctx.manifest.legacy_keyring_refs:
            return text, "legacy"
        return text, "denied"

    def ref(self, key: str) -> str:
        """完整钥匙串引用（插件自省用）；权限判定在四个访问方法里做。"""
        return self._resolve(key)[0]

    def _allowed(self, ref: str, kind: str, *, write: bool) -> bool:
        if not self._ctx._ensure_open():
            return False
        if not self._ctx.has_capability(Capability.KEYRING_READ):
            self._ctx._note_disabled(Capability.KEYRING_READ, "keyring")
            return False
        if kind == "denied" or (write and kind == "legacy"):
            self._ctx._note_diagnostic(
                "keyring_denied",
                f"拒绝访问插件命名空间之外的钥匙串引用：{ref}",
                ref=ref,
            )
            return False
        return True

    def get(self, key: str, default: Any = "") -> Any:
        ref, kind = self._resolve(key)
        if not ref or not self._allowed(ref, kind, write=False):
            return default
        try:
            value = self._ctx._backend.keyring_get(ref, plugin_id=self._ctx.plugin_id)
            return str(value) if value else default
        except Exception as exc:  # noqa: BLE001
            self._ctx.log.exception("读取插件凭据失败：%s", key)
            self._ctx._note_diagnostic("keyring_error", f"读取插件凭据失败：{exc}")
            return default

    def set(self, key: str, value: str) -> bool:  # noqa: A003 - 与 SecretStore 命名对齐
        ref, kind = self._resolve(key)
        if not ref or not self._allowed(ref, kind, write=True):
            return False
        try:
            return bool(self._ctx._backend.keyring_set(
                ref, str(value or ""), plugin_id=self._ctx.plugin_id))
        except Exception as exc:  # noqa: BLE001
            self._ctx.log.exception("写入插件凭据失败：%s", key)
            self._ctx._note_diagnostic("keyring_error", f"写入插件凭据失败：{exc}")
            return False

    def clear(self, key: str) -> None:
        ref, kind = self._resolve(key)
        if not ref or not self._allowed(ref, kind, write=False):
            return
        try:
            self._ctx._backend.keyring_clear(ref, plugin_id=self._ctx.plugin_id)
        except Exception as exc:  # noqa: BLE001
            self._ctx.log.exception("清除插件凭据失败：%s", key)
            self._ctx._note_diagnostic("keyring_error", f"清除插件凭据失败：{exc}")

    def persisted(self, key: str) -> bool:
        ref, kind = self._resolve(key)
        if not ref or not self._allowed(ref, kind, write=False):
            return False
        try:
            return bool(self._ctx._backend.keyring_persisted(ref, plugin_id=self._ctx.plugin_id))
        except Exception:  # noqa: BLE001
            return False


class PluginMetrics:
    """插件指标接口；缺少 metrics.emit capability 时丢弃并记录诊断。

    同时兼容私有插件的计数器/延迟样本写法：``inc/set_gauge/observe_ms/get/
    snapshot/reset``（本地保留一份快照，不依赖宿主指标后端）。
    """

    def __init__(self, ctx: "PluginContext"):
        self._ctx = ctx
        self._lock = threading.Lock()
        self._counters: dict[str, int] = {}
        self._gauges: dict[str, float] = {}
        self._samples: dict[str, deque[float]] = {}

    def emit(self, name: str, value=1, **labels) -> bool:
        if not self._ctx._ensure_open():
            return False
        if not self._ctx.has_capability(Capability.METRICS_EMIT):
            self._ctx._note_disabled(Capability.METRICS_EMIT, "metrics.emit")
            return False
        if not isinstance(name, str) or not name.strip():
            return False
        try:
            return bool(self._ctx._backend.record_metric(self._ctx.plugin_id, name, value, dict(labels)))
        except Exception:  # noqa: BLE001
            self._ctx.log.exception("记录插件指标失败：%s", name)
            return False

    def increment(self, name: str, amount=1, **labels) -> bool:
        return self.emit(name, amount, **labels)

    def gauge(self, name: str, value, **labels) -> bool:
        return self.emit(name, value, **labels)

    def timing(self, name: str, ms, **labels) -> bool:
        return self.emit(name, ms, **labels)

    def inc(self, name: str, amount: int = 1) -> None:
        key = str(name)
        with self._lock:
            self._counters[key] = int(self._counters.get(key, 0)) + int(amount)
        if self._ctx.has_capability(Capability.METRICS_EMIT):
            self.emit(key, amount)

    def set_gauge(self, name: str, value: float) -> None:
        key = str(name)
        with self._lock:
            self._gauges[key] = float(value)
        if self._ctx.has_capability(Capability.METRICS_EMIT):
            self.emit(key, value)

    def observe_ms(self, name: str, value_ms: float) -> None:
        key = str(name)
        with self._lock:
            samples = self._samples.get(key)
            if samples is None:
                samples = deque(maxlen=2000)
                self._samples[key] = samples
            samples.append(float(value_ms))
        if self._ctx.has_capability(Capability.METRICS_EMIT):
            self.emit(key, value_ms)

    def get(self, name: str) -> int:
        with self._lock:
            return int(self._counters.get(str(name), 0))

    def snapshot(self) -> dict:
        with self._lock:
            data = {
                "counters": dict(self._counters),
                "gauges": dict(self._gauges),
                "p95": {},
            }
            for key, samples in self._samples.items():
                if not samples:
                    continue
                ordered = sorted(samples)
                index = min(len(ordered) - 1, int(len(ordered) * 0.95))
                data["p95"][key] = ordered[index]
            return data

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
            self._gauges.clear()
            self._samples.clear()


class PluginVoiceProxy:
    """voice.submit(proposal) 入口：只提交提案，不直接触碰 TTS/播放器。"""

    def __init__(self, ctx: "PluginContext", cancel_handler: Callable | None = None):
        self._ctx = ctx
        self._cancel_handler = cancel_handler

    def submit(self, proposal: TurnProposal) -> bool:
        if not self._ctx._ensure_open():
            return False
        if not self._ctx.has_capability(Capability.VOICE_EXTERNAL_INPUT):
            self._ctx._note_disabled(Capability.VOICE_EXTERNAL_INPUT, "voice.submit")
            return False
        if not isinstance(proposal, TurnProposal):
            self._ctx._note_diagnostic("invalid_proposal", "voice.submit 需要 TurnProposal 对象")
            return False
        try:
            return bool(self._ctx._backend.submit_proposal(self._ctx.plugin_id, proposal))
        except Exception as exc:  # noqa: BLE001
            self._ctx.log.exception("提交语音回合提案失败")
            self._ctx._note_diagnostic("submit_error", f"提交语音回合提案失败：{exc}")
            return False

    def cancel_external(self, source: str | None = None) -> bool:
        """请求宿主取消当前外部回合（麦克风抢占 / 插件级取消）。"""
        if not self._ctx._ensure_open():
            return False
        if not self._ctx.has_capability(Capability.VOICE_EXTERNAL_INPUT):
            self._ctx._note_disabled(Capability.VOICE_EXTERNAL_INPUT, "voice.cancel_external")
            return False
        handler = self._cancel_handler
        if not callable(handler):
            return False
        try:
            try:
                result = handler(source)
            except TypeError:
                result = handler()
            return True if result is None else bool(result)
        except Exception as exc:  # noqa: BLE001
            self._ctx.log.exception("取消外部语音回合失败")
            self._ctx._note_diagnostic("cancel_error", f"取消外部语音回合失败：{exc}")
            return False


class PluginContext:
    """插件访问宿主的唯一入口（由宿主构造并注入 ``start(ctx)``）。"""

    def __init__(
        self,
        plugin_id: str,
        manifest: PluginManifest,
        backend: Any,
        *,
        core_version: str | None = None,
        api_version: int = PLUGIN_API_VERSION,
        plugin_data_dir: str | None = None,
        legacy_config: Any = None,
        feature_checker: Callable[[str], bool] | None = None,
        cancel_handler: Callable | None = None,
    ):
        self.plugin_id = plugin_id
        self.manifest = manifest
        self._backend = backend
        self.api_version = api_version
        self.core_version = core_version or current_core_version()
        self.plugin_data_dir = str(plugin_data_dir) if plugin_data_dir else ""
        self.legacy_config = PluginLegacyConfig(legacy_config)
        self._feature_checker = feature_checker
        self._closed = False
        self._scheduler = None
        self.log = PluginLogger(plugin_id)
        self.config = PluginConfigNamespace(self)
        self.keyring = PluginKeyringNamespace(self)
        self.metrics = PluginMetrics(self)
        self.voice = PluginVoiceProxy(self, cancel_handler=cancel_handler)

    @property
    def secrets(self) -> PluginKeyringNamespace:
        """兼容插件把宿主密钥接口命名为 ``ctx.secrets`` 的鸭子类型写法。"""
        return self.keyring

    def is_feature_active(self, feature_id: str = PLUGIN_FEATURE_LIVE_DANMAKU) -> bool:
        """委托宿主判断插件功能是否已手动启用（默认关功能未启用时为 False）。"""
        if not self._ensure_open():
            return False
        fid = str(feature_id or "").strip()
        if not fid:
            return False
        if callable(self._feature_checker):
            try:
                return bool(self._feature_checker(fid))
            except Exception as exc:  # noqa: BLE001 - 功能查询失败按未启用处理
                self.log.exception("查询插件功能状态失败：%s", fid)
                self._note_diagnostic("feature_check_error", f"查询插件功能状态失败：{exc}")
                return False
        backend = self._backend
        checker = getattr(backend, "is_feature_enabled", None)
        if not callable(checker):
            checker = getattr(backend, "is_feature_active", None)
        if callable(checker):
            try:
                return bool(checker(self.plugin_id, fid))
            except Exception as exc:  # noqa: BLE001
                self.log.exception("查询插件功能状态失败：%s", fid)
                self._note_diagnostic("feature_check_error", f"查询插件功能状态失败：{exc}")
                return False
        return False

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def capabilities(self) -> tuple[str, ...]:
        return self.manifest.capabilities

    @property
    def logger(self) -> PluginLogger:
        return self.log

    @property
    def scheduler(self):
        if self._scheduler is None:
            if self._closed or self._backend is None:
                return _NullScheduler()
            factory = getattr(self._backend, "create_scheduler", None)
            if callable(factory):
                try:
                    self._scheduler = factory(self.plugin_id)
                except Exception as exc:  # noqa: BLE001
                    self.log.exception("创建插件调度器失败")
                    self._note_diagnostic("scheduler_error", f"创建插件调度器失败：{exc}")
                    self._scheduler = _NullScheduler()
            else:
                try:
                    from realtime_voice_chat.scheduler import ThreadScheduler  # noqa: PLC0415

                    self._scheduler = ThreadScheduler()
                except Exception:  # noqa: BLE001
                    self._scheduler = _NullScheduler()
        return self._scheduler

    def has_capability(self, capability: str) -> bool:
        return capability in Capability.ALL and capability in self.manifest.capabilities

    def require_capability(self, capability: str) -> bool:
        if self.has_capability(capability):
            return True
        self._note_disabled(capability, f"require:{capability}")
        return False

    def _ensure_open(self) -> bool:
        if self._closed or self._backend is None:
            return False
        return True

    def _note_disabled(self, capability: str, feature: str) -> None:
        self._note_diagnostic(
            "capability_disabled",
            f"缺少插件能力 {capability}，已禁用相关功能：{feature}",
            capability=capability,
            feature=feature,
        )

    def _note_diagnostic(self, code: str, message: str, **extra) -> None:
        backend = self._backend
        if backend is None:
            return
        hook = getattr(backend, "note_diagnostic", None)
        if callable(hook):
            try:
                hook(self.plugin_id, code, message, **extra)
            except Exception:  # noqa: BLE001 - 诊断失败不影响插件
                pass

    def register_source(self, source: Any) -> bool:
        if not self._ensure_open():
            return False
        if not self.has_capability(Capability.VOICE_EXTERNAL_INPUT):
            self._note_disabled(Capability.VOICE_EXTERNAL_INPUT, "register_source")
            return False
        if not (callable(getattr(source, "start", None)) and callable(getattr(source, "stop", None))):
            self._note_diagnostic("invalid_source", "EventSource 必须提供 start/stop 方法")
            return False
        try:
            return bool(self._backend.register_source(self.plugin_id, source))
        except Exception as exc:  # noqa: BLE001
            self.log.exception("注册事件源失败")
            self._note_diagnostic("register_error", f"注册事件源失败：{exc}")
            return False

    def register_policy(self, policy: Any) -> bool:
        if not self._ensure_open():
            return False
        if not self.has_capability(Capability.VOICE_EXTERNAL_INPUT):
            self._note_disabled(Capability.VOICE_EXTERNAL_INPUT, "register_policy")
            return False
        if not (callable(getattr(policy, "classify", None)) and callable(getattr(policy, "build_proposal", None))):
            self._note_diagnostic("invalid_policy", "InteractionPolicy 必须提供 classify/build_proposal 方法")
            return False
        try:
            return bool(self._backend.register_policy(self.plugin_id, policy))
        except Exception as exc:  # noqa: BLE001
            self.log.exception("注册交互策略失败")
            self._note_diagnostic("register_error", f"注册交互策略失败：{exc}")
            return False

    def register_settings_domain(self, domain: Any) -> bool:
        if not self._ensure_open():
            return False
        if not self.has_capability(Capability.SETTINGS_DOMAIN):
            self._note_disabled(Capability.SETTINGS_DOMAIN, "register_settings_domain")
            return False
        if isinstance(domain, Mapping):
            try:
                domain = SettingsDomain(**dict(domain))
            except Exception as exc:  # noqa: BLE001
                self._note_diagnostic("invalid_settings_domain", f"设置域定义无效：{exc}")
                return False
        elif not isinstance(domain, SettingsDomain):
            domain = self._coerce_settings_domain(domain)
            if domain is None:
                self._note_diagnostic(
                    "invalid_settings_domain",
                    "register_settings_domain 需要 SettingsDomain 对象或具备 id/title 的设置域",
                )
                return False
        if not str(domain.id or "").strip():
            self._note_diagnostic("invalid_settings_domain", "设置域 id 不能为空")
            return False
        try:
            return bool(self._backend.register_settings_domain(self.plugin_id, domain.with_plugin(self.plugin_id)))
        except Exception as exc:  # noqa: BLE001
            self.log.exception("注册设置域失败")
            self._note_diagnostic("register_error", f"注册设置域失败：{exc}")
            return False

    @staticmethod
    def _coerce_settings_domain(domain: Any) -> SettingsDomain | None:
        """把私有插件鸭子类型 SettingsDomain 标准化为公开 SettingsDomain。"""
        if domain is None:
            return None
        domain_id = getattr(domain, "id", None)
        if not isinstance(domain_id, str) or not domain_id.strip():
            return None
        title = getattr(domain, "title", "") or domain_id
        if not isinstance(title, str):
            title = str(title)
        raw_order = getattr(domain, "order", 100)
        try:
            order = int(raw_order)
        except (TypeError, ValueError):
            order = 100
        feature_id = getattr(domain, "feature_id", "") or ""
        if not isinstance(feature_id, str):
            feature_id = str(feature_id)
        build_page = getattr(domain, "build_page", None)
        apply = getattr(domain, "apply", None)
        keywords = getattr(domain, "keywords", ()) or ()
        if isinstance(keywords, str):
            keywords = (keywords,)
        else:
            try:
                keywords = tuple(keywords)
            except TypeError:
                keywords = ()
        field_groups = getattr(domain, "field_groups", None)
        values = getattr(domain, "values", None)
        run_action = getattr(domain, "run_action", None)
        action_status = getattr(domain, "action_status", None)
        return SettingsDomain(
            id=domain_id.strip(),
            title=title,
            order=order,
            feature_id=feature_id,
            build_page=build_page if callable(build_page) else None,
            apply=apply if callable(apply) else None,
            keywords=tuple(str(item) for item in keywords),
            field_groups=field_groups if callable(field_groups) else None,
            values=values if callable(values) else None,
            run_action=run_action if callable(run_action) else None,
            action_status=action_status if callable(action_status) else None,
        )

    def register_feature(self, feature, name: str | None = None, **fields) -> bool:
        if not self._ensure_open():
            return False
        if isinstance(feature, str):
            payload = dict(fields)
            if name is not None and str(name).strip():
                payload.setdefault("name", str(name).strip())
            payload.setdefault("name", feature)
            try:
                feature = PluginFeature(id=feature, **payload)
            except Exception as exc:  # noqa: BLE001
                self._note_diagnostic("invalid_feature", f"功能定义无效：{exc}")
                return False
        if isinstance(feature, Mapping):
            payload = dict(feature)
            if name is not None and str(name).strip():
                payload.setdefault("name", str(name).strip())
            try:
                feature = PluginFeature(**payload)
            except Exception as exc:  # noqa: BLE001
                self._note_diagnostic("invalid_feature", f"功能定义无效：{exc}")
                return False
        if not isinstance(feature, PluginFeature) or not str(feature.id or "").strip():
            self._note_diagnostic("invalid_feature", "register_feature 需要 PluginFeature 或功能 id")
            return False
        try:
            return bool(self._backend.register_feature(self.plugin_id, replace(feature, plugin_id=self.plugin_id)))
        except Exception as exc:  # noqa: BLE001
            self.log.exception("注册插件功能失败")
            self._note_diagnostic("register_error", f"注册插件功能失败：{exc}")
            return False

    def register_startup_step(self, step, check: Callable | None = None, **fields) -> bool:
        if not self._ensure_open():
            return False
        if isinstance(step, str):
            payload = dict(fields)
            payload.setdefault("label", step)
            if check is not None:
                payload.setdefault("check", check)
            try:
                step = StartupStep(id=step, **payload)
            except Exception as exc:  # noqa: BLE001
                self._note_diagnostic("invalid_startup_step", f"启动步骤定义无效：{exc}")
                return False
        if isinstance(step, Mapping):
            payload = dict(step)
            if check is not None:
                payload.setdefault("check", check)
            try:
                step = StartupStep(**payload)
            except Exception as exc:  # noqa: BLE001
                self._note_diagnostic("invalid_startup_step", f"启动步骤定义无效：{exc}")
                return False
        if isinstance(step, StartupStep) and check is not None:
            step = replace(step, check=check)
        if not isinstance(step, StartupStep) or not str(step.id or "").strip():
            self._note_diagnostic("invalid_startup_step", "register_startup_step 需要 StartupStep 或步骤 id")
            return False
        try:
            return bool(self._backend.register_startup_step(self.plugin_id, replace(step, plugin_id=self.plugin_id)))
        except Exception as exc:  # noqa: BLE001
            self.log.exception("注册启动步骤失败")
            self._note_diagnostic("register_error", f"注册启动步骤失败：{exc}")
            return False

    def close(self) -> None:
        """宿主停止插件后调用：关闭上下文并停止调度器。"""
        self._closed = True
        scheduler, self._scheduler = self._scheduler, None
        if scheduler is not None:
            try:
                scheduler.stop()
            except Exception:  # noqa: BLE001 - 关闭阶段异常不外抛
                self.log.exception("停止插件调度器失败")
        self._backend = None
