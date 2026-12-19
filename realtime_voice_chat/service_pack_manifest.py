# -*- coding: utf-8 -*-
"""语音服务包清单（manifest）与索引校验：纯逻辑、stdlib、Qt-free。

服务包是独立目录 + 独立 Python 运行时的外部下载/安装单元（本地 ASR / 本地 TTS），
核心 onedir 不打包 torch / faster-whisper / GPT-SoVITS。清单结构见
``docs/OPTIMIZATION-PLAN-2026-12-19.md`` §3.4 与 ``docs/ONEDIR_PACKAGING.md``。

本模块只做解析与校验，不联网、不读写磁盘、不启动任何进程：
- ``parse_manifest(doc)`` / ``parse_index(doc)``：把 JSON 字典校验成不可变数据类；
- ``check_compatibility(manifest, ...)``：平台 / Python / core 版本 / GPU / 内存 /
  磁盘约束检查，返回可读中文问题列表（空 = 全部满足）；
- ``archive_available(manifest)``：安装包是否已发布且可用于一键下载。

校验失败统一抛 ``ManifestError``（消息是用户/构建者能看懂的中文）。
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field

__all__ = [
    "SCHEMA_VERSION",
    "SUPPORTED_KINDS",
    "ManifestError",
    "ServicePackArchive",
    "ServicePackModel",
    "ServicePackManifest",
    "archive_available",
    "check_compatibility",
    "compare_versions",
    "current_python_abi",
    "detect_platform_tag",
    "normalize_version",
    "parse_index",
    "parse_manifest",
]

SCHEMA_VERSION = 1
SUPPORTED_KINDS = ("asr", "tts")

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VERSION_RE = re.compile(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?$")
_PLATFORM_RE = re.compile(r"^[a-z0-9]+-[a-z0-9_]+$")


class ManifestError(ValueError):
    """服务包清单/索引不合法（消息可直接展示给用户或构建者）。"""


def compare_versions(left: str, right: str) -> int:
    """比较两个语义化版本号：left < right 返回 -1，相等 0，大于 1。"""
    a = normalize_version(left)
    b = normalize_version(right)
    return (a > b) - (a < b)


def normalize_version(value) -> tuple[int, int, int]:
    """把 ``"1.2.3"`` 归一成 ``(1, 2, 3)``；非法值抛 ``ManifestError``。"""
    text = str(value or "").strip()
    match = _VERSION_RE.match(text)
    if not match:
        raise ManifestError(f"版本号格式无效：{value!r}（应为 1.2.3）")
    parts = [int(part or 0) for part in match.groups()]
    return parts[0], parts[1], parts[2]


def _version_or_empty(value, field_name: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = text.lstrip("<>= ")
    try:
        normalize_version(text)
    except ManifestError as exc:
        raise ManifestError(f"{field_name} 版本号格式无效：{value!r}") from exc
    return text


def detect_platform_tag(platform: str | None = None, machine: str | None = None) -> str:
    """当前平台标识：``win-x64`` / ``macos-arm64`` / ``linux-x64`` 等。"""
    plat = (platform or sys.platform).lower()
    arch = (machine or "").lower()
    if not arch:
        try:
            import platform as _platform

            arch = _platform.machine().lower()
        except Exception:  # noqa: BLE001 - 探测失败按 x64 兜底
            arch = ""
    if arch in ("arm64", "aarch64"):
        arch_tag = "arm64"
    elif arch in ("x86_64", "amd64", "x64") or not arch:
        arch_tag = "x64"
    else:
        arch_tag = arch
    if plat.startswith("win"):
        return f"win-{arch_tag}"
    if plat == "darwin":
        return f"macos-{arch_tag}"
    return f"linux-{arch_tag}"


def current_python_abi() -> str:
    """当前解释器 ABI 标签，如 ``cp312-win_amd64``。"""
    major, minor = sys.version_info[0], sys.version_info[1]
    if sys.platform.startswith("win"):
        return f"cp{major}{minor}-win_amd64"
    if sys.platform == "darwin":
        return f"cp{major}{minor}-macosx"
    return f"cp{major}{minor}-linux"


def _require_str(mapping, key: str, *, field_name: str, allow_empty: bool = False) -> str:
    value = mapping.get(key)
    text = "" if value is None else str(value).strip()
    if not text and not allow_empty:
        raise ManifestError(f"{field_name} 不能为空")
    return text


def _safe_component(value, field_name: str) -> str:
    """目录/文件名只能是单层安全名称（不含路径分隔符与 ..）。"""
    text = _require_str({"v": value}, "v", field_name=field_name)
    if text in (".", "..") or "/" in text or "\\" in text or ":" in text:
        raise ManifestError(f"{field_name} 不能包含路径分隔符或 ..：{text!r}")
    return text


def _safe_relative_path(value, field_name: str) -> str:
    """包内相对路径：禁止绝对路径、盘符与 .. 段。"""
    text = _require_str({"v": value}, "v", field_name=field_name)
    normalized = text.replace("\\", "/")
    if normalized.startswith("/") or ":" in normalized or normalized.startswith("~"):
        raise ManifestError(f"{field_name} 必须是包内相对路径：{text!r}")
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise ManifestError(f"{field_name} 不能包含 ..：{text!r}")
    return "/".join(parts)


def _url_list(value, field_name: str, *, required: bool) -> tuple[str, ...]:
    if value is None:
        value = []
    if not isinstance(value, (list, tuple)):
        raise ManifestError(f"{field_name} 必须是链接列表")
    urls: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if not text:
            continue
        if not (text.startswith("http://") or text.startswith("https://")):
            raise ManifestError(f"{field_name} 只支持 http/https 链接：{text!r}")
        urls.append(text)
    if required and not urls:
        raise ManifestError(f"{field_name} 不能为空")
    return tuple(urls)


@dataclass(frozen=True)
class ServicePackArchive:
    name: str = ""
    size: int = 0
    sha256: str = ""
    urls: tuple[str, ...] = ()
    published: bool = True


@dataclass(frozen=True)
class ServicePackModel:
    id: str
    size: int = 0
    sha256: str = ""
    urls: tuple[str, ...] = ()
    dest: str = ""


@dataclass(frozen=True)
class ServicePackManifest:
    id: str
    kind: str
    version: str
    title: str
    description: str = ""
    core_min: str = ""
    core_max: str = ""
    python_min: str = ""
    python_max: str = ""
    python_abi: str = ""
    platform: str = "win-x64"
    channel: str = "stable"
    archive: ServicePackArchive = field(default_factory=ServicePackArchive)
    license_name: str = ""
    license_url: str = ""
    license_accept_required: bool = True
    install_dir: str = ""
    install_entry: str = ""
    install_args: tuple[str, ...] = ()
    models: tuple[ServicePackModel, ...] = ()
    gpu_vendor: str = ""
    gpu_min_total_mb: int = 0
    gpu_min_free_mb: int = 0
    ram_mb: int = 0
    disk_mb: int = 0
    resume: bool = True
    keep_previous: bool = True
    raw: dict = field(default_factory=dict, repr=False, compare=False)

    @property
    def install_folder(self) -> str:
        return self.install_dir or self.id

    @property
    def archive_size_mb(self) -> float:
        return round(self.archive.size / (1024 * 1024), 1)

    @property
    def required_disk_mb(self) -> int:
        """预检所需空闲磁盘（MB）：压缩包 + 解压占用 + 1GB 余量。"""
        archive_mb = int((self.archive.size + (1024 * 1024 - 1)) // (1024 * 1024))
        return archive_mb + int(self.disk_mb or 0) + 1024


def _parse_archive(doc, *, pack_id: str) -> ServicePackArchive:
    if doc is None:
        return ServicePackArchive(published=False)
    if not isinstance(doc, dict):
        raise ManifestError(f"服务包 {pack_id} 的 archive 必须是对象")
    published = bool(doc.get("published", True))
    name = str(doc.get("name") or "").strip()
    if published:
        name = _safe_component(name, "archive.name")
        try:
            size = int(doc.get("size") or 0)
        except (TypeError, ValueError) as exc:
            raise ManifestError(f"服务包 {pack_id} 的 archive.size 无效") from exc
        if size <= 0:
            raise ManifestError(f"服务包 {pack_id} 的 archive.size 必须大于 0")
        sha256 = str(doc.get("sha256") or "").strip().lower()
        if not _SHA256_RE.match(sha256):
            raise ManifestError(
                f"服务包 {pack_id} 的 archive.sha256 必须是 64 位十六进制摘要")
        urls = _url_list(doc.get("urls"), f"服务包 {pack_id} 的 archive.urls", required=True)
        return ServicePackArchive(name=name, size=size, sha256=sha256, urls=urls, published=True)
    if name and ("/" in name or "\\" in name or name in (".", "..")):
        name = _safe_component(name, "archive.name")
    return ServicePackArchive(name=name, size=0, sha256="", urls=(), published=False)


def _parse_models(doc, *, pack_id: str) -> tuple[ServicePackModel, ...]:
    if doc is None:
        return ()
    if not isinstance(doc, (list, tuple)):
        raise ManifestError(f"服务包 {pack_id} 的 models 必须是列表")
    models: list[ServicePackModel] = []
    for index, item in enumerate(doc):
        if not isinstance(item, dict):
            raise ManifestError(f"服务包 {pack_id} 的 models[{index}] 必须是对象")
        model_id = _require_str(item, "id", field_name=f"服务包 {pack_id} 的 models[{index}].id")
        try:
            size = int(item.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        sha256 = str(item.get("sha256") or "").strip().lower()
        if sha256 and not _SHA256_RE.match(sha256):
            raise ManifestError(f"服务包 {pack_id} 的 models[{index}].sha256 无效")
        urls = _url_list(item.get("urls"), f"服务包 {pack_id} 的 models[{index}].urls",
                         required=False)
        dest = ""
        if item.get("dest"):
            dest = _safe_relative_path(item.get("dest"),
                                       f"服务包 {pack_id} 的 models[{index}].dest")
        models.append(ServicePackModel(id=model_id, size=max(0, size),
                                       sha256=sha256, urls=urls, dest=dest))
    return tuple(models)


def _optional_int(doc, key: str, *, field_name: str, default: int = 0) -> int:
    value = doc.get(key, default)
    if value is None:
        return default
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ManifestError(f"{field_name} 必须是整数：{value!r}") from exc
    if number < 0:
        raise ManifestError(f"{field_name} 不能为负数")
    return number


def parse_manifest(doc) -> ServicePackManifest:
    """校验并解析单个服务包清单；不合法时抛 ``ManifestError``。"""
    if not isinstance(doc, dict):
        raise ManifestError("服务包清单必须是 JSON 对象")
    schema = doc.get("schema", SCHEMA_VERSION)
    try:
        schema_value = int(schema)
    except (TypeError, ValueError) as exc:
        raise ManifestError(f"schema 无效：{schema!r}") from exc
    if schema_value != SCHEMA_VERSION:
        raise ManifestError(f"不支持的服务包 schema：{schema_value}（当前支持 {SCHEMA_VERSION}）")

    pack_id = _require_str(doc, "id", field_name="服务包 id")
    if not _ID_RE.match(pack_id):
        raise ManifestError(f"服务包 id 无效：{pack_id!r}（只允许小写字母、数字、._-）")
    kind = _require_str(doc, "kind", field_name=f"服务包 {pack_id} 的 kind").lower()
    if kind not in SUPPORTED_KINDS:
        raise ManifestError(f"服务包 {pack_id} 的 kind 不受支持：{kind!r}")
    version = _require_str(doc, "version", field_name=f"服务包 {pack_id} 的 version")
    normalize_version(version)
    title = _require_str(doc, "title", field_name=f"服务包 {pack_id} 的 title")
    description = str(doc.get("description") or "").strip()

    core = doc.get("core") if isinstance(doc.get("core"), dict) else {}
    core_min = _version_or_empty(core.get("min"), f"服务包 {pack_id} 的 core.min")
    core_max = _version_or_empty(core.get("max"), f"服务包 {pack_id} 的 core.max")

    py = doc.get("python") if isinstance(doc.get("python"), dict) else {}
    python_min = _version_or_empty(py.get("min"), f"服务包 {pack_id} 的 python.min")
    python_max = _version_or_empty(py.get("max"), f"服务包 {pack_id} 的 python.max")
    python_abi = str(py.get("abi") or "").strip()

    platform = str(doc.get("platform") or "win-x64").strip().lower()
    if not _PLATFORM_RE.match(platform):
        raise ManifestError(f"服务包 {pack_id} 的 platform 无效：{platform!r}")
    channel = str(doc.get("channel") or "stable").strip().lower() or "stable"

    archive = _parse_archive(doc.get("archive"), pack_id=pack_id)

    lic = doc.get("license") if isinstance(doc.get("license"), dict) else {}
    license_name = str(lic.get("name") or "").strip()
    license_url = str(lic.get("url") or "").strip()
    if license_url and not (license_url.startswith("http://") or license_url.startswith("https://")):
        raise ManifestError(f"服务包 {pack_id} 的 license.url 必须是 http/https 链接")
    accept_required = bool(lic.get("accept_required", True))
    if accept_required and not license_name:
        raise ManifestError(f"服务包 {pack_id} 需要用户同意许可，但缺少 license.name")

    install = doc.get("install") if isinstance(doc.get("install"), dict) else {}
    install_dir = ""
    if install.get("dir"):
        install_dir = _safe_component(install.get("dir"), f"服务包 {pack_id} 的 install.dir")
    install_entry = ""
    if install.get("entry"):
        install_entry = _safe_relative_path(
            install.get("entry"), f"服务包 {pack_id} 的 install.entry")
    raw_args = install.get("args")
    if raw_args is None:
        args: tuple[str, ...] = ()
    elif isinstance(raw_args, (list, tuple)):
        args = tuple(str(item) for item in raw_args)
    else:
        raise ManifestError(f"服务包 {pack_id} 的 install.args 必须是字符串列表")

    models = _parse_models(doc.get("models"), pack_id=pack_id)

    req = doc.get("requires") if isinstance(doc.get("requires"), dict) else {}
    gpu = req.get("gpu") if isinstance(req.get("gpu"), dict) else {}
    gpu_vendor = str(gpu.get("vendor") or "").strip().lower()
    gpu_min_total = _optional_int(gpu, "min_total_mb",
                                  field_name=f"服务包 {pack_id} 的 requires.gpu.min_total_mb")
    gpu_min_free = _optional_int(gpu, "min_free_mb",
                                 field_name=f"服务包 {pack_id} 的 requires.gpu.min_free_mb")
    ram_mb = _optional_int(req, "ram_mb", field_name=f"服务包 {pack_id} 的 requires.ram_mb")
    disk_mb = _optional_int(req, "disk_mb", field_name=f"服务包 {pack_id} 的 requires.disk_mb")

    return ServicePackManifest(
        id=pack_id,
        kind=kind,
        version=version,
        title=title,
        description=description,
        core_min=core_min,
        core_max=core_max,
        python_min=python_min,
        python_max=python_max,
        python_abi=python_abi,
        platform=platform,
        channel=channel,
        archive=archive,
        license_name=license_name,
        license_url=license_url,
        license_accept_required=accept_required,
        install_dir=install_dir,
        install_entry=install_entry,
        install_args=args,
        models=models,
        gpu_vendor=gpu_vendor,
        gpu_min_total_mb=gpu_min_total,
        gpu_min_free_mb=gpu_min_free,
        ram_mb=ram_mb,
        disk_mb=disk_mb,
        resume=bool(doc.get("resume", True)),
        keep_previous=bool((doc.get("rollback") or {}).get("keep_previous", True))
        if isinstance(doc.get("rollback"), dict) else True,
        raw=dict(doc),
    )


def parse_index(doc) -> tuple[ServicePackManifest, ...]:
    """解析 ``packs/index.json``：返回按索引顺序的 manifest 元组（重复 id 报错）。"""
    if not isinstance(doc, dict):
        raise ManifestError("服务包索引必须是 JSON 对象")
    schema = doc.get("schema", SCHEMA_VERSION)
    try:
        schema_value = int(schema)
    except (TypeError, ValueError) as exc:
        raise ManifestError(f"服务包索引 schema 无效：{schema!r}") from exc
    if schema_value != SCHEMA_VERSION:
        raise ManifestError(f"不支持的服务包索引 schema：{schema_value}")
    packs = doc.get("packs")
    if not isinstance(packs, list):
        raise ManifestError("服务包索引缺少 packs 列表")
    parsed: list[ServicePackManifest] = []
    seen: set[str] = set()
    for index, item in enumerate(packs):
        try:
            manifest = parse_manifest(item)
        except ManifestError as exc:
            raise ManifestError(f"packs[{index}]：{exc}") from exc
        if manifest.id in seen:
            raise ManifestError(f"服务包索引里 id 重复：{manifest.id}")
        seen.add(manifest.id)
        parsed.append(manifest)
    return tuple(parsed)


def archive_available(manifest: ServicePackManifest) -> bool:
    """安装包是否已发布并可用于下载（未发布的条目只展示信息、禁用下载）。"""
    archive = getattr(manifest, "archive", None)
    return bool(archive is not None and archive.published and archive.urls
                and archive.sha256 and archive.size > 0)


def _gpu_vendor(name: str) -> str:
    lowered = str(name or "").lower()
    if "nvidia" in lowered or "geforce" in lowered or "rtx" in lowered or "gtx" in lowered:
        return "nvidia"
    if "amd" in lowered or "radeon" in lowered:
        return "amd"
    if "intel" in lowered:
        return "intel"
    return ""


def check_compatibility(
    manifest: ServicePackManifest,
    *,
    core_version: str = "",
    python_version: str = "",
    python_abi: str = "",
    platform_tag: str = "",
    gpu: dict | None = None,
    ram_mb: int | None = None,
    disk_free_mb: int | None = None,
) -> list[dict]:
    """检查本机是否满足该服务包的约束，返回 ``[{code, message}]``（空 = 全部满足）。"""
    issues: list[dict] = []

    if platform_tag and manifest.platform and platform_tag != manifest.platform:
        issues.append({
            "code": "platform",
            "message": f"该语音包仅支持 {manifest.platform}，当前平台为 {platform_tag}",
        })

    if python_version:
        try:
            current_py = normalize_version(python_version)
        except ManifestError:
            current_py = None
        if current_py is not None:
            def _bound(value: str):
                # "3.12" 表示任意 3.12.x（只比较 major.minor）；"3.12.5" 才比较补丁号
                raw = str(value or "").strip().lstrip("<>= ")
                parts = normalize_version(raw)
                precision = len([p for p in raw.split(".") if p != ""])
                return parts, precision

            if manifest.python_min:
                min_py, precision = _bound(manifest.python_min)
                current_cmp = current_py[:precision] if precision < 3 else current_py
                if current_cmp < min_py[:precision]:
                    issues.append({
                        "code": "python",
                        "message": (f"需要 Python ≥ {manifest.python_min}，"
                                    f"当前为 {python_version}"),
                    })
            if manifest.python_max:
                max_py, precision = _bound(manifest.python_max)
                current_cmp = current_py[:precision] if precision < 3 else current_py
                if current_cmp > max_py[:precision]:
                    issues.append({
                        "code": "python",
                        "message": (f"需要 Python ≤ {manifest.python_max}，"
                                    f"当前为 {python_version}"),
                    })
    if python_abi and manifest.python_abi and python_abi != manifest.python_abi:
        issues.append({
            "code": "python",
            "message": f"需要 Python ABI {manifest.python_abi}，当前为 {python_abi}",
        })

    if core_version and (manifest.core_min or manifest.core_max):
        try:
            current_core = normalize_version(core_version)
        except ManifestError:
            current_core = None
        if current_core is not None:
            if manifest.core_min and current_core < normalize_version(manifest.core_min):
                issues.append({
                    "code": "core_version",
                    "message": (f"需要主程序版本 ≥ {manifest.core_min}，"
                                f"当前为 {core_version}，请先更新主程序"),
                })
            if manifest.core_max and current_core > normalize_version(manifest.core_max):
                issues.append({
                    "code": "core_version",
                    "message": (f"需要主程序版本 ≤ {manifest.core_max}，"
                                f"当前为 {core_version}，请更新语音包"),
                })

    if manifest.gpu_vendor or manifest.gpu_min_total_mb or manifest.gpu_min_free_mb:
        info = gpu if isinstance(gpu, dict) else {}
        name = str(info.get("name") or info.get("gpu_name") or "").strip()
        vendor = str(info.get("vendor") or "").strip().lower() or _gpu_vendor(name)
        if not info or info.get("ok") is False:
            issues.append({
                "code": "gpu",
                "message": "该语音包需要 NVIDIA 独立显卡，但未能检测到可用显卡",
            })
        elif manifest.gpu_vendor and vendor != manifest.gpu_vendor:
            issues.append({
                "code": "gpu",
                "message": (f"该语音包需要 {manifest.gpu_vendor} 显卡，"
                            f"当前检测到的是 {name or vendor or '未知显卡'}"),
            })
        else:
            total_raw = info.get("total_mb", info.get("vram_mb", 0))
            try:
                total_mb = int(total_raw or 0)
            except (TypeError, ValueError, OverflowError):
                total_mb = 0
            if manifest.gpu_min_total_mb and total_mb and total_mb < manifest.gpu_min_total_mb:
                issues.append({
                    "code": "gpu",
                    "message": (f"需要显卡总显存 ≥ {manifest.gpu_min_total_mb} MB，"
                                f"当前为 {total_mb} MB"),
                })
            free_raw = info.get("free_mb")
            if manifest.gpu_min_free_mb and free_raw is not None:
                try:
                    free_mb = int(free_raw)
                except (TypeError, ValueError, OverflowError):
                    free_mb = None
                if free_mb is not None and free_mb < manifest.gpu_min_free_mb:
                    issues.append({
                        "code": "gpu",
                        "message": (f"需要显卡空闲显存 ≥ {manifest.gpu_min_free_mb} MB，"
                                    f"当前空闲 {free_mb} MB"),
                    })

    if manifest.ram_mb and ram_mb is not None:
        try:
            have_ram = int(ram_mb)
        except (TypeError, ValueError, OverflowError):
            have_ram = None
        if have_ram is not None and have_ram > 0 and have_ram < manifest.ram_mb:
            issues.append({
                "code": "ram",
                "message": f"需要内存 ≥ {manifest.ram_mb} MB，当前为 {have_ram} MB",
            })

    if manifest.required_disk_mb and disk_free_mb is not None:
        try:
            free_disk = int(disk_free_mb)
        except (TypeError, ValueError, OverflowError):
            free_disk = None
        if free_disk is not None and free_disk >= 0 and free_disk < manifest.required_disk_mb:
            issues.append({
                "code": "disk",
                "message": (f"磁盘可用空间不足：需要约 {manifest.required_disk_mb} MB，"
                            f"当前可用 {free_disk} MB"),
            })

    return issues
