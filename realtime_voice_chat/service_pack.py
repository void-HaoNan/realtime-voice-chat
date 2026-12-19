# -*- coding: utf-8 -*-
"""语音服务包管理器：下载（Range 续传）→ 校验 → 原子安装 → 回滚 / 卸载 / 离线导入。

纯 stdlib（``urllib`` / ``zipfile`` / ``hashlib`` / ``shutil``），不导入 Qt 与 ``pet.*``；
设置进程、首次向导、启动编排都可直接构造。详细设计见 ``docs/ONEDIR_PACKAGING.md`` 与
``docs/OPTIMIZATION-PLAN-2026-12-19.md`` §3.4。

约定与边界：
- 任何在线下载都要求调用方显式传 ``consent=True``（用户已勾选确认许可与占用空间）；
  未确认抛 ``PackError(code="consent_required")``，管理器自身绝不自作主张联网下载。
- 安装包放在 ``<packs_dir>/.downloads/``，下载中写 ``<name>.part`` + ``.part.json``，
  断网/取消保留 ``.part`` 供下次 Range 续传；校验失败删除损坏部分。
- 解压到 ``<packs_dir>/.staging/<id>-<version>-<nonce>/``：拒绝绝对路径、``..``、
  symlink 与越界条目（zip-slip 防护）。
- 切换目录：旧目录改名 ``<dir>.backup-<old_version>`` → staging 原子改名 → 写
  ``registry.json``（tmp + os.replace，Windows 文件锁短暂重试）；失败恢复旧目录并把
  ``state="error"`` + 原因写进注册表。
- 卸载先回调宿主停止自有服务（不碰外部进程）；``keep_models=True`` 时把包内
  ``models/`` 移到 ``.models_keep/<id>/``，重装时自动合并回去。
- 离线导入 ``.rvcpack.zip``：从 zip 读取 ``manifest.json``，走同一校验/解压/切换路径，
  不联网、不校验自引用摘要。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path

from .service_pack_manifest import (
    ManifestError,
    ServicePackManifest,
    archive_available,
    check_compatibility,
    current_python_abi,
    detect_platform_tag,
    parse_manifest,
)

__all__ = [
    "DEFAULT_CHUNK_SIZE",
    "MAX_EXTRACT_BYTES",
    "PACK_STATES",
    "PackCancelled",
    "PackError",
    "ServicePackManager",
]

log = logging.getLogger(__name__)

DEFAULT_CHUNK_SIZE = 1024 * 1024
#: 解压总量硬上限（防 zip 炸弹；单个语音包实际 ≤ 8GB，预算 16GB）。
MAX_EXTRACT_BYTES = 16 * 1024 * 1024 * 1024
#: 预检空闲磁盘的额外缓冲（计划要求：压缩包 + 解压体积 + 1GB）。
DISK_BUFFER_MB = 1024
#: 注册表里记录的包状态。
PACK_STATES = frozenset({
    "not_installed",
    "installing",
    "verifying",
    "installed",
    "update_available",
    "error",
})
_MAX_MANIFEST_BYTES = 1024 * 1024


class PackError(RuntimeError):
    """服务包操作失败（``code`` 为机器可读原因码，``str()`` 为可读中文）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = str(code or "error")
        self.message = str(message or "")


class PackCancelled(PackError):
    """用户取消下载（已下载部分保留，可续传）。"""

    def __init__(self, message: str = "已取消下载，已保留已下载部分，下次可续传"):
        super().__init__("cancelled", message)


def _safe_call(fn, *args, **kwargs):
    if not callable(fn):
        return None
    try:
        return fn(*args, **kwargs)
    except Exception:  # noqa: BLE001 - 进度/停止回调失败不打断安装事务
        log.exception("服务包回调执行失败")
        return None


def _is_cancelled(cancel) -> bool:
    if cancel is None:
        return False
    try:
        is_set = getattr(cancel, "is_set", None)
        if callable(is_set):
            return bool(is_set())
        if callable(cancel):
            return bool(cancel())
    except Exception:  # noqa: BLE001 - 取消检查异常按未取消
        return False
    return False


def _sha256_file(path: Path, *, cancel=None) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            if _is_cancelled(cancel):
                raise PackCancelled()
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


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


def _existing_dir(path: Path) -> Path:
    candidate = Path(path)
    for item in (candidate, *candidate.parents):
        try:
            if item.exists():
                return item
        except OSError:
            continue
    return candidate


def _norm_zip_name(raw: str) -> list[str]:
    name = str(raw or "").replace("\\", "/")
    if "\x00" in name:
        raise PackError("invalid_archive", "安装包内文件名非法")
    if name.startswith("/") or ":" in name.split("/")[0]:
        raise PackError("invalid_archive", f"安装包包含绝对路径条目：{raw!r}")
    parts = [part for part in name.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise PackError("invalid_archive", f"安装包包含越界路径条目：{raw!r}")
    return parts


class ServicePackManager:
    """语音服务包安装/卸载/状态管理器（非 QObject，线程安全）。"""

    def __init__(
        self,
        packs_dir,
        *,
        core_version: str = "",
        python_version: str = "",
        python_abi: str = "",
        platform_tag: str = "",
        gpu_probe=None,
        disk_probe=None,
        ram_mb: int | None = None,
        urlopen=None,
        timeout_s: float = 30.0,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        log_fn=None,
    ):
        self.packs_dir = Path(packs_dir)
        self._core_version = str(core_version or "")
        self._python_version = str(python_version) or (
            f"{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}")
        self._python_abi = str(python_abi) or current_python_abi()
        self._platform_tag = str(platform_tag) or detect_platform_tag()
        self._gpu_probe = gpu_probe
        self._disk_probe = disk_probe
        self._ram_mb = ram_mb
        self._urlopen = urlopen or urllib.request.urlopen
        self._timeout_s = max(1.0, float(timeout_s))
        self._chunk_size = max(1024, int(chunk_size))
        self._log = log_fn if callable(log_fn) else (lambda *_a, **_k: None)
        self._lock = threading.RLock()
        self._active: dict[str, dict] = {}

    # ------------------------------------------------------------------ 路径与注册表

    @property
    def registry_path(self) -> Path:
        return self.packs_dir / "registry.json"

    @property
    def downloads_dir(self) -> Path:
        return self.packs_dir / ".downloads"

    @property
    def staging_root(self) -> Path:
        return self.packs_dir / ".staging"

    @property
    def kept_models_root(self) -> Path:
        return self.packs_dir / ".models_keep"

    def load_registry(self) -> dict:
        try:
            data = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict) or not isinstance(data.get("packs"), dict):
            data = {"schema": 1, "packs": {}}
        return data

    def _save_registry(self, data: dict) -> None:
        payload = {
            "schema": 1,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "packs": dict(data.get("packs") or {}),
        }
        _atomic_write_json(self.registry_path, payload)

    def _record(self, pack_id: str) -> dict:
        record = self.load_registry().get("packs", {}).get(pack_id)
        return dict(record) if isinstance(record, dict) else {}

    def _write_record(self, pack_id: str, record: dict | None) -> None:
        with self._lock:
            data = self.load_registry()
            packs = dict(data.get("packs") or {})
            if record is None:
                packs.pop(pack_id, None)
            else:
                packs[pack_id] = dict(record)
            data["packs"] = packs
            self._save_registry(data)

    def pack_dir(self, pack_id: str) -> Path:
        record = self._record(pack_id)
        folder = str(record.get("dir") or "").strip() or str(pack_id)
        return self.packs_dir / folder

    def disk_free_mb(self) -> int | None:
        if callable(self._disk_probe):
            try:
                value = self._disk_probe()
                return None if value is None else int(int(value) // (1024 * 1024))
            except Exception:  # noqa: BLE001
                return None
        try:
            usage = shutil.disk_usage(str(_existing_dir(self.packs_dir)))
            return int(usage.free // (1024 * 1024))
        except OSError:
            return None

    # ------------------------------------------------------------------ 状态查询

    def status(self, pack_id: str, *, manifest: ServicePackManifest | None = None) -> dict:
        """当前状态快照（永不抛异常）：安装瞬态优先，其次注册表与实际目录。"""
        pack_id = str(pack_id or "").strip()
        try:
            with self._lock:
                active = dict(self._active.get(pack_id) or {})
            if active:
                return {
                    "pack_id": pack_id,
                    "state": str(active.get("stage") or "installing"),
                    "installed": False,
                    "version": str(active.get("version") or ""),
                    "dir": str(active.get("dir") or ""),
                    "title": str(active.get("title") or ""),
                    "kind": str(active.get("kind") or ""),
                    "reason": str(active.get("message") or ""),
                    "progress": active.get("progress"),
                    "active": True,
                    "installed_version": "",
                    "manifest_version": str(getattr(manifest, "version", "") or ""),
                }
            record = self._record(pack_id)
            manifest_version = str(getattr(manifest, "version", "") or "")
            if not record:
                return {
                    "pack_id": pack_id,
                    "state": "not_installed",
                    "installed": False,
                    "version": "",
                    "dir": str(self.packs_dir / pack_id),
                    "title": str(getattr(manifest, "title", "") or ""),
                    "kind": str(getattr(manifest, "kind", "") or ""),
                    "reason": "",
                    "progress": None,
                    "active": False,
                    "installed_version": "",
                    "manifest_version": manifest_version,
                }
            folder = str(record.get("dir") or "").strip() or pack_id
            target = self.packs_dir / folder
            version = str(record.get("version") or "")
            state = str(record.get("state") or "installed")
            reason = str(record.get("error") or record.get("reason") or "")
            if state != "error":
                if not target.is_dir():
                    state = "error"
                    reason = f"安装目录缺失：{target}"
                elif manifest_version and version and manifest_version != version:
                    state = "update_available"
            return {
                "pack_id": pack_id,
                "state": state,
                "installed": state in ("installed", "update_available"),
                "version": version,
                "dir": str(target),
                "title": str(record.get("title") or getattr(manifest, "title", "") or ""),
                "kind": str(record.get("kind") or getattr(manifest, "kind", "") or ""),
                "reason": reason,
                "progress": None,
                "active": False,
                "installed_version": version,
                "manifest_version": manifest_version,
                "backup": str(record.get("backup") or ""),
                "entry": str(record.get("entry") or ""),
                "args": list(record.get("args") or []),
            }
        except Exception as exc:  # noqa: BLE001 - 状态查询契约：永不抛
            return {
                "pack_id": pack_id,
                "state": "error",
                "installed": False,
                "version": "",
                "dir": "",
                "title": "",
                "kind": "",
                "reason": f"服务包状态检测失败：{type(exc).__name__}: {exc}",
                "progress": None,
                "active": False,
                "installed_version": "",
                "manifest_version": "",
            }

    def installed_version(self, pack_id: str) -> str:
        record = self._record(pack_id)
        if not record or record.get("state") == "error":
            return ""
        target = self.packs_dir / (str(record.get("dir") or "").strip() or pack_id)
        if not target.is_dir():
            return ""
        return str(record.get("version") or "")

    def runtime_python(self, pack_id: str) -> str:
        """已安装服务包的包内解释器路径（未声明/缺失时返回空串）。"""
        record = self._record(pack_id)
        if not record or record.get("state") == "error":
            return ""
        entry = str(record.get("entry") or "").strip()
        if not entry:
            return ""
        target = self.packs_dir / (str(record.get("dir") or "").strip() or pack_id)
        candidate = target / entry.replace("/", os.sep)
        try:
            return str(candidate) if candidate.is_file() else ""
        except OSError:
            return ""

    # ------------------------------------------------------------------ 预检

    def precheck(self, manifest: ServicePackManifest, *, gpu: dict | None = None) -> list[dict]:
        """兼容性 + 磁盘空间预检；返回 ``[{code, message}]``（空 = 可安装）。"""
        if gpu is None and callable(self._gpu_probe):
            try:
                gpu = self._gpu_probe()
            except Exception:  # noqa: BLE001 - 探测失败按无显卡信息处理
                gpu = None
        issues = check_compatibility(
            manifest,
            core_version=self._core_version,
            python_version=self._python_version,
            python_abi=self._python_abi,
            platform_tag=self._platform_tag,
            gpu=gpu if isinstance(gpu, dict) else None,
            ram_mb=self._ram_mb,
            disk_free_mb=self.disk_free_mb(),
        )
        return issues

    # ------------------------------------------------------------------ 进度

    def _emit(self, progress, pack_id: str, stage: str, *, done: int = 0,
              total: int = 0, fraction: float | None = None, message: str = "") -> None:
        event = {
            "pack_id": pack_id,
            "stage": stage,
            "done": int(done),
            "total": int(total),
            "fraction": fraction,
            "message": message,
        }
        with self._lock:
            active = self._active.get(pack_id)
            if active is not None:
                active["stage"] = stage
                active["progress"] = fraction
                active["message"] = message
        _safe_call(progress, event)

    # ------------------------------------------------------------------ 下载

    def _download(self, manifest: ServicePackManifest, *, progress=None, cancel=None) -> Path:
        archive = manifest.archive
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        final = self.downloads_dir / archive.name
        if final.is_file():
            try:
                if (archive.size <= 0 or final.stat().st_size == archive.size) and \
                        _sha256_file(final, cancel=cancel) == archive.sha256:
                    return final
            except PackCancelled:
                raise
            except OSError:
                pass
            try:
                final.unlink()
            except OSError:
                pass
        part = self.downloads_dir / f"{archive.name}.part"
        meta_path = self.downloads_dir / f"{archive.name}.part.json"
        errors: list[str] = []
        verify_error: PackError | None = None
        for url in archive.urls:
            if _is_cancelled(cancel):
                raise PackCancelled()
            try:
                self._download_one(manifest, url, part, meta_path, progress=progress, cancel=cancel)
                return self._verify_download(manifest, part, final, progress=progress, cancel=cancel)
            except PackCancelled:
                raise
            except PackError as exc:
                errors.append(str(exc))
                if exc.code in ("checksum", "size_mismatch"):
                    verify_error = exc
                    self._unlink(part, meta_path)
                continue
            except Exception as exc:  # noqa: BLE001 - 该镜像失败后换下一个镜像
                errors.append(f"{url}：{exc}")
                continue
        if verify_error is not None:
            raise verify_error
        detail = "；".join(errors[-2:]) or "没有可用的下载源"
        raise PackError("download_failed", f"下载语音包失败：{detail}")

    def _download_one(self, manifest: ServicePackManifest, url: str, part: Path,
                      meta_path: Path, *, progress, cancel) -> None:
        archive = manifest.archive
        total = int(archive.size or 0)
        offset = 0
        if part.is_file():
            try:
                offset = int(part.stat().st_size)
            except OSError:
                offset = 0
            if total and offset > total:
                try:
                    part.unlink()
                except OSError:
                    pass
                offset = 0
        headers = {"User-Agent": "realtime-voice-chat-service-pack/1"}
        if offset > 0 and manifest.resume:
            headers["Range"] = f"bytes={offset}-"
        elif offset > 0:
            try:
                part.unlink()
            except OSError:
                pass
            offset = 0
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            response = self._urlopen(request, timeout=self._timeout_s)
        except urllib.error.HTTPError as exc:
            if int(getattr(exc, "code", 0) or 0) == 416 and total and offset >= total:
                return
            raise PackError("download_failed", f"HTTP {getattr(exc, 'code', '?')}") from exc
        try:
            status = int(getattr(response, "status", None) or response.getcode() or 0)
            if status == 416 and total and offset >= total:
                return
            if status not in (200, 206):
                raise PackError("download_failed", f"服务器返回异常状态 HTTP {status}")
            append = status == 206 and offset > 0
            if not append:
                offset = 0
            mode = "ab" if append else "wb"
            _atomic_write_json(meta_path, {"url": url, "size": total, "updated_at": time.time()})
            self._emit(progress, manifest.id, "downloading", done=offset, total=total,
                       fraction=(offset / total) if total else 0.0,
                       message=f"正在下载 {manifest.title}…")
            with open(part, mode) as handle:
                while True:
                    if _is_cancelled(cancel):
                        raise PackCancelled()
                    chunk = response.read(self._chunk_size)
                    if not chunk:
                        break
                    handle.write(chunk)
                    offset += len(chunk)
                    self._emit(progress, manifest.id, "downloading", done=offset, total=total,
                               fraction=min(1.0, offset / total) if total else 0.0,
                               message=f"正在下载 {manifest.title}…")
            if total and offset < total:
                raise PackError(
                    "download_incomplete",
                    f"下载未完成（已下载 {offset} / {total} 字节），可重试续传")
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001
                    pass

    def _verify_download(self, manifest: ServicePackManifest, part: Path, final: Path,
                         *, progress, cancel) -> Path:
        archive = manifest.archive
        self._emit(progress, manifest.id, "verifying", done=0, total=archive.size,
                   fraction=0.0, message="正在校验安装包（SHA256）…")
        try:
            actual_size = part.stat().st_size
        except OSError as exc:
            raise PackError("download_failed", f"找不到下载好的安装包：{exc}") from exc
        if archive.size > 0 and actual_size != archive.size:
            raise PackError(
                "size_mismatch",
                f"安装包大小不符（期望 {archive.size}，实际 {actual_size}），已丢弃损坏部分")
        digest = _sha256_file(part, cancel=cancel)
        if digest.lower() != archive.sha256.lower():
            raise PackError(
                "checksum",
                f"安装包 SHA256 校验失败（期望 {archive.sha256[:12]}…，实际 {digest[:12]}…）")
        os.replace(part, final)
        meta = self.downloads_dir / f"{archive.name}.part.json"
        try:
            meta.unlink()
        except OSError:
            pass
        return final

    @staticmethod
    def _unlink(*paths: Path) -> None:
        for path in paths:
            try:
                Path(path).unlink()
            except OSError:
                pass

    # ------------------------------------------------------------------ 解压与切换

    def _safe_extract(self, archive_file: Path, staging: Path) -> None:
        staging.mkdir(parents=True, exist_ok=True)
        base_resolved = staging.resolve()
        total_bytes = 0
        try:
            zf = zipfile.ZipFile(archive_file)
        except (zipfile.BadZipFile, OSError) as exc:
            raise PackError("invalid_archive", f"语音包不是有效的 zip 压缩包：{exc}") from exc
        with zf:
            for info in zf.infolist():
                parts = _norm_zip_name(info.filename)
                if not parts:
                    continue
                target = staging.joinpath(*parts)
                try:
                    resolved = target.resolve()
                except OSError as exc:
                    raise PackError("invalid_archive", f"无法解析包内路径：{info.filename!r}") from exc
                if os.path.commonpath([str(base_resolved), str(resolved)]) != str(base_resolved):
                    raise PackError("invalid_archive", f"安装包包含越界路径条目：{info.filename!r}")
                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise PackError("invalid_archive", f"安装包包含符号链接条目：{info.filename!r}")
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                total_bytes += max(0, int(info.file_size or 0))
                if total_bytes > MAX_EXTRACT_BYTES:
                    raise PackError("invalid_archive", "安装包解压后体积超过安全上限（16 GB）")
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    with zf.open(info) as src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst, length=1024 * 1024)
                except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
                    raise PackError("invalid_archive", f"解压安装包失败：{exc}") from exc
                if os.name != "nt":
                    perms = (info.external_attr >> 16) & 0o777
                    if perms:
                        try:
                            os.chmod(target, perms)
                        except OSError:
                            pass

    def _verify_staged_manifest(self, staging: Path, manifest: ServicePackManifest) -> None:
        manifest_file = staging / "manifest.json"
        if not manifest_file.is_file():
            return
        try:
            payload = json.loads(manifest_file.read_text(encoding="utf-8"))
            embedded = parse_manifest(payload)
        except (OSError, ValueError, ManifestError) as exc:
            raise PackError("invalid_archive", f"安装包内清单无效：{exc}") from exc
        if embedded.id != manifest.id or embedded.version != manifest.version:
            raise PackError(
                "invalid_archive",
                f"安装包内清单与索引不一致（{embedded.id}@{embedded.version} "
                f"≠ {manifest.id}@{manifest.version}）")

    def _merge_kept_models(self, pack_id: str, final_dir: Path) -> None:
        kept_dir = self.kept_models_root / pack_id / "models"
        if not kept_dir.is_dir():
            return
        target_root = final_dir / "models"
        target_root.mkdir(parents=True, exist_ok=True)
        for item in list(kept_dir.iterdir()):
            destination = target_root / item.name
            try:
                if destination.exists():
                    continue
                shutil.move(str(item), str(destination))
            except OSError:
                log.exception("恢复保留的模型文件失败：%s", item)
        try:
            shutil.rmtree(self.kept_models_root / pack_id, ignore_errors=True)
        except OSError:
            pass

    def _cleanup_dir(self, path: Path) -> None:
        try:
            if path.exists():
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            pass

    # ------------------------------------------------------------------ 安装

    def install_pack(
        self,
        manifest: ServicePackManifest,
        *,
        consent: bool = False,
        archive_path=None,
        allow_network: bool = True,
        progress=None,
        cancel=None,
        gpu: dict | None = None,
        stop_service=None,
        health_check=None,
    ) -> dict:
        """安装/更新语音包（在线下载或离线压缩包），成功返回最新状态字典。"""
        if isinstance(manifest, dict):
            try:
                manifest = parse_manifest(manifest)
            except ManifestError as exc:
                raise PackError("invalid_manifest", str(exc)) from exc
        if not isinstance(manifest, ServicePackManifest):
            raise PackError("invalid_manifest", "服务包清单类型无效")
        pack_id = manifest.id
        offline = archive_path is not None
        if _is_cancelled(cancel):
            raise PackCancelled()

        issues = self.precheck(manifest, gpu=gpu)
        if issues:
            raise PackError("requirements", "；".join(item["message"] for item in issues))

        if not offline:
            if not archive_available(manifest):
                raise PackError(
                    "not_published",
                    f"「{manifest.title}」的安装包尚未发布，暂时无法一键下载；"
                    "可在「设置 → 模型与 API」填写豆包语音 Key，或手动指定本地安装目录。")
            if not allow_network:
                raise PackError("network_disabled", "当前已禁用联网下载")
            if manifest.license_accept_required and not consent:
                raise PackError(
                    "consent_required",
                    "下载并安装语音包前需要勾选确认许可协议与占用空间")
            if not manifest.license_accept_required and not consent:
                raise PackError("consent_required", "下载安装前需要用户确认")

        archive_file: Path | None = None
        staging: Path | None = None
        final_dir = self.packs_dir / manifest.install_folder
        backup_dir: Path | None = None
        moved_old = False
        swapped = False
        old_record = self._record(pack_id)
        transient_stage = "downloading" if not offline else "installing"
        with self._lock:
            self._active[pack_id] = {
                "stage": transient_stage,
                "progress": 0.0 if not offline else None,
                "message": f"正在准备安装 {manifest.title}…",
                "version": manifest.version,
                "title": manifest.title,
                "kind": manifest.kind,
                "dir": str(final_dir),
            }

        try:
            if offline:
                archive_file = Path(archive_path)
                if not archive_file.is_file():
                    raise PackError("archive_missing", f"找不到离线语音包：{archive_file}")
                self._emit(progress, pack_id, "verifying", done=0, total=0,
                           fraction=None, message="正在检查离线语音包…")
            else:
                self._emit(progress, pack_id, "downloading", done=0, total=manifest.archive.size,
                           fraction=0.0, message=f"正在下载 {manifest.title}…")
                archive_file = self._download(manifest, progress=progress, cancel=cancel)

            if _is_cancelled(cancel):
                raise PackCancelled()
            self._emit(progress, pack_id, "installing", done=0, total=0,
                       fraction=None, message=f"正在解压安装 {manifest.title}…")

            self.packs_dir.mkdir(parents=True, exist_ok=True)
            self.staging_root.mkdir(parents=True, exist_ok=True)
            staging = self.staging_root / (
                f"{pack_id}-{manifest.version}-{uuid.uuid4().hex[:8]}")
            self._safe_extract(archive_file, staging)
            self._verify_staged_manifest(staging, manifest)
            if manifest.install_entry:
                entry_file = staging / manifest.install_entry.replace("/", os.sep)
                if not entry_file.is_file():
                    raise PackError(
                        "invalid_archive",
                        f"安装包内容不完整：缺少入口文件 {manifest.install_entry}")

            _safe_call(stop_service)

            if final_dir.exists():
                old_version = str(old_record.get("version") or "previous")
                backup_dir = final_dir.parent / f"{final_dir.name}.backup-{old_version}"
                if backup_dir.exists():
                    shutil.rmtree(backup_dir, ignore_errors=True)
                os.replace(final_dir, backup_dir)
                moved_old = True
            try:
                os.replace(staging, final_dir)
            except OSError:
                if moved_old and backup_dir is not None and backup_dir.exists() \
                        and not final_dir.exists():
                    try:
                        os.replace(backup_dir, final_dir)
                        moved_old = False
                    except OSError:
                        pass
                raise PackError("install_failed", "无法写入安装目录（文件可能被占用）")
            staging = None
            swapped = True

            self._merge_kept_models(pack_id, final_dir)

            record = {
                "pack_id": pack_id,
                "version": manifest.version,
                "kind": manifest.kind,
                "title": manifest.title,
                "dir": final_dir.name,
                "state": "installed",
                "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "archive_sha256": manifest.archive.sha256 if not offline else "",
                "backup": backup_dir.name if moved_old and backup_dir is not None
                and backup_dir.exists() else "",
                "entry": manifest.install_entry,
                "args": list(manifest.install_args),
                "error": "",
            }
            self._write_record(pack_id, record)

            if callable(health_check):
                try:
                    health_check(final_dir)
                except Exception as exc:  # noqa: BLE001 - 健康检查失败回滚
                    raise PackError("health_failed", f"安装后健康检查失败：{exc}") from exc
        except PackCancelled:
            self._cleanup_dir(staging) if staging is not None else None
            with self._lock:
                self._active.pop(pack_id, None)
            raise
        except Exception as exc:
            if staging is not None:
                self._cleanup_dir(staging)
            err = exc if isinstance(exc, PackError) else PackError(
                "install_failed", f"安装语音包失败：{type(exc).__name__}: {exc}")
            # 本次已经替换到新目录而失败（如健康检查失败）：删掉新目录并恢复旧版
            if swapped and final_dir.exists():
                try:
                    shutil.rmtree(final_dir, ignore_errors=True)
                except OSError:
                    log.exception("回滚新版本语音包目录失败：%s", final_dir)
            if moved_old and backup_dir is not None and backup_dir.exists() \
                    and not final_dir.exists():
                try:
                    os.replace(backup_dir, final_dir)
                except OSError:
                    log.exception("恢复旧版本语音包目录失败：%s", backup_dir)
            try:
                self._write_record(pack_id, {
                    "pack_id": pack_id,
                    "version": manifest.version,
                    "kind": manifest.kind,
                    "title": manifest.title,
                    "dir": final_dir.name,
                    "state": "error",
                    "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "archive_sha256": "",
                    "backup": "",
                    "entry": manifest.install_entry,
                    "args": list(manifest.install_args),
                    "error": err.message,
                })
            except Exception:  # noqa: BLE001 - 记录错误不能掩盖原始失败
                log.exception("写入服务包错误状态失败")
            with self._lock:
                self._active.pop(pack_id, None)
            self._emit(progress, pack_id, "error", fraction=None, message=err.message)
            raise err from exc

        with self._lock:
            self._active.pop(pack_id, None)
        self._emit(progress, pack_id, "installed", fraction=1.0,
                   message=f"{manifest.title} 已安装")
        return self.status(pack_id, manifest=manifest)

    # ------------------------------------------------------------------ 离线导入

    def _manifest_from_archive(self, archive_path: Path) -> ServicePackManifest:
        try:
            zf = zipfile.ZipFile(archive_path)
        except (zipfile.BadZipFile, OSError) as exc:
            raise PackError("invalid_archive", f"离线语音包不是有效的 zip 文件：{exc}") from exc
        candidates: list[str] = []
        with zf:
            names = [info.filename.replace("\\", "/") for info in zf.infolist()
                     if not info.is_dir()]
            for name in ("manifest.json", "pack.json"):
                if name in names:
                    candidates.append(name)
            if not candidates:
                for name in names:
                    parts = name.split("/")
                    if len(parts) == 2 and parts[1] in ("manifest.json", "pack.json"):
                        candidates.append(name)
                        break
            if not candidates:
                raise PackError("invalid_archive", "离线语音包内缺少 manifest.json 清单")
            target = candidates[0]
            info = zf.getinfo(target)
            if info.file_size > _MAX_MANIFEST_BYTES:
                raise PackError("invalid_archive", "离线语音包清单过大")
            try:
                payload = json.loads(zf.read(target).decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                raise PackError("invalid_archive", f"离线语音包清单无法解析：{exc}") from exc
        try:
            return parse_manifest(payload)
        except ManifestError as exc:
            raise PackError("invalid_archive", f"离线语音包清单无效：{exc}") from exc

    def inspect_archive(self, archive_path) -> ServicePackManifest:
        """读取离线语音包内的清单（不安装，供确认弹窗展示许可与占用）。"""
        path = Path(archive_path)
        if not path.is_file():
            raise PackError("archive_missing", f"找不到离线语音包：{path}")
        return self._manifest_from_archive(path)

    def import_archive(self, archive_path, *, progress=None, cancel=None, gpu: dict | None = None,
                       stop_service=None, health_check=None) -> dict:
        """离线导入 ``.rvcpack.zip``：读清单 → 与在线安装同一校验/解压/切换路径。"""
        path = Path(archive_path)
        if not path.is_file():
            raise PackError("archive_missing", f"找不到离线语音包：{path}")
        manifest = self._manifest_from_archive(path)
        return self.install_pack(
            manifest,
            consent=True,
            archive_path=path,
            allow_network=False,
            progress=progress,
            cancel=cancel,
            gpu=gpu,
            stop_service=stop_service,
            health_check=health_check,
        )

    # ------------------------------------------------------------------ 卸载

    def uninstall_pack(self, pack_id: str, *, keep_models: bool = True,
                       stop_service=None) -> dict:
        """卸载服务包：先停自有服务（回调），可保留 ``models/``，删除安装目录与记录。"""
        pack_id = str(pack_id or "").strip()
        record = self._record(pack_id)
        if not record:
            raise PackError("not_installed", f"语音包 {pack_id} 尚未安装")
        target = self.packs_dir / (str(record.get("dir") or "").strip() or pack_id)
        _safe_call(stop_service)
        kept_path = self.kept_models_root / pack_id
        models_kept = ""
        if target.is_dir():
            models_dir = target / "models"
            if keep_models and models_dir.is_dir():
                try:
                    if kept_path.exists():
                        shutil.rmtree(kept_path, ignore_errors=True)
                    kept_path.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(models_dir), str(kept_path / "models"))
                    models_kept = str(kept_path / "models")
                except OSError as exc:
                    raise PackError("uninstall_failed", f"保留模型文件失败：{exc}") from exc
            trash = self.packs_dir / f".trash-{target.name}-{uuid.uuid4().hex[:6]}"
            try:
                os.replace(target, trash)
            except OSError as exc:
                raise PackError(
                    "uninstall_failed",
                    f"卸载失败：文件可能被占用，请先关闭正在使用该语音包的服务（{exc}）") from exc
            shutil.rmtree(trash, ignore_errors=True)
        # 清理本包的历史备份目录
        try:
            for child in self.packs_dir.glob(f"{target.name}.backup-*"):
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
        except OSError:
            pass
        self._write_record(pack_id, None)
        return {
            "pack_id": pack_id,
            "state": "not_installed",
            "installed": False,
            "version": "",
            "dir": str(target),
            "title": str(record.get("title") or ""),
            "kind": str(record.get("kind") or ""),
            "reason": "已卸载",
            "progress": None,
            "active": False,
            "installed_version": "",
            "manifest_version": "",
            "models_kept": models_kept,
        }
