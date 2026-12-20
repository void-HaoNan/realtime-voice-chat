# -*- coding: utf-8 -*-
"""语音组件的外部一键下载/安装（核心安装包不内置语音模型与 GPT-SoVITS）。

保持纯 stdlib、无 Qt：
- 组件：``asr-whisper``（模型）、``asr-qwen3``（模型）、``tts-gpt-sovits``（外部整合包）；
- 模型优先走国内 ``https://hf-mirror.com``，可用 ``HF_ENDPOINT`` 覆盖，失败回退 huggingface；
- 下载写 ``.part`` 支持 Range 续传、校验声明大小、原子改名；
- 向导只关心进度/取消/结果事件，线程绝不触碰 Qt；所有安装动作要求显式同意。
"""
from __future__ import annotations

import importlib.util
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from realtime_voice_chat import gpu_gate

HF_ENDPOINT_DEFAULT = "https://hf-mirror.com"
HF_ENDPOINT_FALLBACK = "https://huggingface.co"
DOWNLOAD_CHUNK = 1024 * 1024

WHISPER_REPO = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
WHISPER_REVISION = "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf"
WHISPER_FILES = (
    ("config.json", 2263),
    ("model.bin", 1617884929),
    ("preprocessor_config.json", 340),
    ("tokenizer.json", 2710337),
    ("vocabulary.json", 1068114),
)
QWEN3_REPO = "Qwen/Qwen3-ASR-0.6B"
QWEN3_REVISION = "5eb144179a02acc5e5ba31e748d22b0cf3e303b0"
QWEN3_FILES = (
    ("chat_template.json", 1161),
    ("config.json", 6193),
    ("generation_config.json", 142),
    ("merges.txt", 1671853),
    ("model.safetensors", 1876091704),
    ("preprocessor_config.json", 330),
    ("tokenizer_config.json", 12487),
    ("vocab.json", 2776833),
)
GPT_SOVITS_ARCHIVE = "GPT-SoVITS-v5-20261005nvidia50x0.7z"
GPT_SOVITS_SIZE = 10644626883
GPT_SOVITS_URLS = (
    "https://hf-mirror.com/lj1995/GPT-SoVITS-windows-package/resolve/main/"
    "GPT-SoVITS-v5-20261005nvidia50x0.7z",
    "https://huggingface.co/lj1995/GPT-SoVITS-windows-package/resolve/main/"
    "GPT-SoVITS-v5-20261005nvidia50x0.7z",
)


class ComponentError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class ComponentCancelled(ComponentError):
    def __init__(self, message: str = "已取消下载，已保留已下载部分，下次可续传"):
        super().__init__("cancelled", message)


@dataclass(frozen=True)
class ComponentArchive:
    name: str = ""
    size: int = 0
    urls: tuple[str, ...] = ()
    published: bool = True


@dataclass(frozen=True)
class VoiceComponent:
    """向导用语音组件描述。"""

    id: str
    kind: str  # asr / tts
    engine: str  # whisper / qwen3 / gpt_sovits
    title: str
    version: str
    license_name: str
    disk_mb: int
    archive: ComponentArchive
    repo: str = ""
    revision: str = ""
    files: tuple[tuple[str, int], ...] = ()
    external: bool = True

    @property
    def required_disk_mb(self) -> int:
        return int(self.disk_mb + self.archive.size)

    def __repr__(self) -> str:  # 给调试/日志用，避免 dataclass 巨量输出
        return f"VoiceComponent(id={self.id!r}, title={self.title!r})"


def _hf_endpoint() -> str:
    return (os.environ.get("HF_ENDPOINT") or HF_ENDPOINT_DEFAULT).rstrip("/")


def _hf_urls(repo: str, revision: str, filename: str) -> list[str]:
    encoded = "/".join(part for part in (repo, "resolve", revision, filename) if part)
    mirrors = []
    for endpoint in (_hf_endpoint(), HF_ENDPOINT_FALLBACK):
        endpoint = endpoint.rstrip("/")
        if endpoint and endpoint not in mirrors:
            mirrors.append(endpoint)
    return [f"{endpoint}/{encoded}" for endpoint in mirrors]


def config_root(config) -> Path:
    base = getattr(config, "dir", None)
    if base:
        return Path(base)
    if sys.platform == "win32":
        root = Path(os.environ.get("APPDATA") or Path.home())
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        root = Path.home() / ".config"
    return root / "dsh-pet-standalone"


def _whisper_model_dir(config) -> Path:
    return config_root(config) / "models" / "faster-whisper-large-v3-turbo"


def _qwen3_model_dir(config) -> Path:
    return config_root(config) / "models" / "qwen3-asr-0.6b"


def _gpt_sovits_dir(config) -> Path:
    return config_root(config) / "packs" / "tts-gpt-sovits"

#: 界面用短标题（与完整 title 分开：标题含体积说明，状态卡/汇总只要名字）。
COMPONENT_SHORT_TITLES = {
    "asr-whisper": "faster-whisper 本地识别",
    "asr-qwen3": "Qwen3 本地识别",
    "tts-gpt-sovits": "GPT-SoVITS 本地合成",
}


def component_short_title(component_id: str) -> str:
    cid = str(component_id or "").strip()
    return COMPONENT_SHORT_TITLES.get(cid, cid or "本地语音组件")


def component_install_dir(component: VoiceComponent, config) -> Path:
    """组件的落盘目录：Qwen3 / whisper 在 models/，GPT-SoVITS 在 packs/ 下。"""
    cid = str(getattr(component, "id", "") or "")
    if cid == "asr-qwen3":
        return _qwen3_model_dir(config)
    if cid == "tts-gpt-sovits":
        return _gpt_sovits_dir(config)
    return _whisper_model_dir(config)


def disk_free_mb(config) -> int | None:
    """数据目录所在磁盘的可用空间（MB）；读不到返回 None。"""
    return _disk_free_mb(config)


def qwen_runtime_available() -> bool:
    return all(
        importlib.util.find_spec(name) is not None
        for name in ("torch", "transformers", "qwen_asr")
    )


def _files_ready(root: Path, files: tuple[tuple[str, int], ...]) -> bool:
    if not files:
        return False
    for name, size in files:
        path = root / name
        try:
            if not path.is_file() or path.stat().st_size != int(size):
                return False
        except OSError:
            return False
    return True


def _sovits_dir_ready(directory) -> bool:
    raw = str(directory or "").strip()
    if not raw:
        return False
    path = Path(raw)
    try:
        return (path / "api_v2.py").is_file() and (
            (path / "runtime" / "python.exe").is_file() or (path / "runtime" / "python").is_file()
        )
    except OSError:
        return False


def configured_tts_service_dir(config) -> str:
    raw = ""
    try:
        raw = str(config.get("voice_chat_tts_service_dir", "") or "").strip()
    except Exception:  # noqa: BLE001
        raw = ""
    if raw and _sovits_dir_ready(raw):
        return raw
    managed = _gpt_sovits_dir(config)
    return str(managed) if _sovits_dir_ready(managed) else ""


def resolve_tts_service_dir(config) -> str:
    """本地 TTS 服务目录：用户手填优先（原样返回）；留空时回退已装好的 GPT-SoVITS 目录。"""
    try:
        raw = str(config.get("voice_chat_tts_service_dir", "") or "").strip()
    except Exception:  # noqa: BLE001
        raw = ""
    if raw:
        return raw
    managed = _gpt_sovits_dir(config)
    return str(managed) if _sovits_dir_ready(managed) else ""


def whisper_component(config) -> VoiceComponent:
    total = sum(size for _name, size in WHISPER_FILES)
    return VoiceComponent(
        id="asr-whisper",
        kind="asr",
        engine="whisper",
        title="faster-whisper 本地语音识别（约 1.6GB）",
        version="1.0.0",
        license_name="MIT",
        disk_mb=600,
        archive=ComponentArchive(
            name="faster-whisper-large-v3-turbo", size=total, published=True),
        repo=WHISPER_REPO,
        revision=WHISPER_REVISION,
        files=WHISPER_FILES,
    )


def qwen3_component(config) -> VoiceComponent:
    total = sum(size for _name, size in QWEN3_FILES)
    return VoiceComponent(
        id="asr-qwen3",
        kind="asr",
        engine="qwen3",
        title="Qwen3-ASR 本地语音识别（约 1.8GB）",
        version="1.0.0",
        license_name="Apache-2.0",
        disk_mb=800,
        archive=ComponentArchive(
            name="Qwen3-ASR-0.6B", size=total, published=True),
        repo=QWEN3_REPO,
        revision=QWEN3_REVISION,
        files=QWEN3_FILES,
    )


def gpt_sovits_component(config) -> VoiceComponent:
    return VoiceComponent(
        id="tts-gpt-sovits",
        kind="tts",
        engine="gpt_sovits",
        title="GPT-SoVITS 本地语音合成（约 10.6GB）",
        version="v5",
        license_name="MIT",
        disk_mb=18000,
        archive=ComponentArchive(
            name=GPT_SOVITS_ARCHIVE, size=GPT_SOVITS_SIZE,
            urls=GPT_SOVITS_URLS, published=True),
    )


def component_by_id(component_id: str, config) -> VoiceComponent | None:
    mapping = {
        "asr-whisper": whisper_component,
        "asr-qwen3": qwen3_component,
        "tts-gpt-sovits": gpt_sovits_component,
    }
    factory = mapping.get(str(component_id or "").strip())
    return factory(config) if factory is not None else None


def _asr_service_model_installed(config, backend: str) -> bool:
    try:
        from realtime_voice_chat import asr_service

        return bool(asr_service.find_local_asr_model(
            config_dir=str(config_root(config)), backend=backend))
    except Exception:  # noqa: BLE001
        return False


def component_ready(component: VoiceComponent, config) -> bool:
    if component.id == "asr-whisper":
        return _files_ready(_whisper_model_dir(config), component.files) or (
            _asr_service_model_installed(config, "whisper"))
    if component.id == "asr-qwen3":
        return qwen_runtime_available() and (
            _files_ready(_qwen3_model_dir(config), component.files)
            or _asr_service_model_installed(config, "qwen3"))
    if component.id == "tts-gpt-sovits":
        return bool(configured_tts_service_dir(config))
    return False


def _gpu_info_from_config(config) -> dict | None:
    if config is None:
        return None
    try:
        name = str(config.get("voice_chat_hw_gpu_name", "") or "").strip()
        total = int(config.get("voice_chat_hw_vram_mb", -1))
    except Exception:  # noqa: BLE001
        return None
    if not name or total <= 0:
        return None
    vendor = "nvidia" if any(key in name.lower() for key in ("nvidia", "geforce", "rtx", "gtx")) else ""
    return {"name": name, "gpu_name": name, "total_mb": total, "vendor": vendor}


def _disk_free_mb(config) -> int | None:
    try:
        root = config_root(config)
        while not root.exists() and root != root.parent:
            root = root.parent
        return int(shutil.disk_usage(root).free / (1024 * 1024))
    except OSError:
        return None


def _plan_tier(config, gpu=None) -> tuple[str, str, dict | None]:
    info = gpu if gpu is not None else _gpu_info_from_config(config)
    eval_info = info
    if isinstance(info, dict) and info.get("free_mb") is None and info.get("total_mb"):
        eval_info = dict(info)
        eval_info["free_mb"] = info.get("total_mb")
    decision = gpu_gate.evaluate_gpu_gate(eval_info, whisper_installed=True)
    return decision.tier, decision.fallback_reason, info


def voice_plan(config, *, local: bool = False, gpu: dict | None = None,
               disk_free_mb: int | None = None) -> dict:
    """向导用语音组件计划。"""
    tier, fallback_reason, info = _plan_tier(config, gpu)
    qwen_ok = qwen_runtime_available()
    if tier == gpu_gate.TIER_LOCAL_BOTH:
        asr_backend = "qwen3" if qwen_ok else "whisper"
        tts_backend = "gpt_sovits"
        mode = "local_both"
    elif tier == gpu_gate.TIER_LOCAL_ASR:
        asr_backend = "qwen3" if qwen_ok else "whisper"
        tts_backend = "doubao_cloud"
        mode = "local_asr_cloud_tts"
    else:
        asr_backend = "doubao_cloud"
        tts_backend = "doubao_cloud"
        mode = "cloud"
    if local and mode == "cloud":
        asr_backend = "whisper"
        mode = "local_whisper_cloud"

    components: list[VoiceComponent] = []
    if asr_backend in ("whisper", "qwen3"):
        comp = whisper_component(config) if asr_backend == "whisper" else qwen3_component(config)
        if not component_ready(comp, config):
            components.append(comp)
    if tts_backend == "gpt_sovits":
        comp = gpt_sovits_component(config)
        if not component_ready(comp, config):
            components.append(comp)

    cloud_key_needed = asr_backend == "doubao_cloud" or tts_backend == "doubao_cloud"
    total_size_mb = round(sum(c.archive.size for c in components) / (1024 * 1024), 1)
    free_mb = disk_free_mb if disk_free_mb is not None else _disk_free_mb(config)
    required_mb = sum(c.archive.size for c in components) // (1024 * 1024) + sum(
        c.disk_mb for c in components) + 1024
    disk_ok = free_mb is None or free_mb >= required_mb

    if not info:
        gpu_text = "显卡：尚未检测到（将按低配推荐豆包云语音）"
    else:
        name = str(info.get("name") or info.get("gpu_name") or "未知显卡")
        total = info.get("total_mb", info.get("vram_mb", 0))
        gpu_text = f"显卡：{name}（显存 {total} MB）"

    if mode == "local_both":
        summary = ("推荐本地语音（识别 " + ("Qwen3-ASR" if asr_backend == "qwen3" else "faster-whisper")
                   + " + GPT-SoVITS 合成），在向导里一键从外部源下载安装；也可跳过后在设置中安装。")
    elif mode == "local_asr_cloud_tts":
        summary = (f"显存余量不足 {gpu_gate.LOCAL_BOTH_FREE_MB // 1024}GB，"
                   "推荐本地语音识别 + 豆包云合成；"
                   "需要另外填写豆包语音 Key。")
    elif mode == "local_whisper_cloud":
        summary = ("本地模式使用 faster-whisper 识别 + 豆包云合成（仍需填写豆包语音 Key）；"
                   "识别模型可在向导里一键下载安装。")
    else:
        reason_text = {
            gpu_gate.REASON_PROBE_FAILED: "尚未检测到显卡信息",
            gpu_gate.REASON_NO_NVIDIA: "未检测到 NVIDIA 显卡",
            gpu_gate.REASON_FREE_UNKNOWN: "无法获取 NVIDIA 空闲显存",
            gpu_gate.REASON_TOTAL_LOW: (f"NVIDIA 总显存不足 {gpu_gate.LOCAL_ASR_TOTAL_MB // 1024}GB"),
            gpu_gate.REASON_FREE_LOW: (f"NVIDIA 空闲显存不足 {gpu_gate.LOCAL_ASR_FREE_MB // 1024}GB"),
        }.get(fallback_reason, "当前硬件不满足本地语音要求")
        summary = f"{reason_text}，推荐豆包云语音（填写豆包语音 Key，无需下载）。"

    if not qwen_ok and tier in (gpu_gate.TIER_LOCAL_BOTH, gpu_gate.TIER_LOCAL_ASR):
        summary += "（当前环境未内置 Qwen3 运行时，已改用 faster-whisper）"
    if not disk_ok:
        summary += f"；磁盘可用空间可能不足（约需 {required_mb} MB）。"

    return {
        "mode": mode,
        "tier": tier,
        "asr_backend": asr_backend,
        "tts_backend": tts_backend,
        "pack_ids": tuple(c.id for c in components),
        "packs": tuple(components),
        "cloud_key_needed": cloud_key_needed,
        "gpu_text": gpu_text,
        "summary": summary,
        "disk_ok": bool(disk_ok),
        "disk_free_mb": free_mb,
        "required_disk_mb": required_mb,
        "total_size_mb": total_size_mb,
        "install_root": str(config_root(config)),
        "fallback_reason": fallback_reason,
    }


def local_voice_plan(config, *, gpu: dict | None = None, disk_free_mb: int | None = None) -> dict:
    return voice_plan(config, local=True, gpu=gpu, disk_free_mb=disk_free_mb)


# ------------------------------------------------------------------ 下载/安装
def _is_cancelled(cancel) -> bool:
    return bool(cancel is not None and cancel.is_set())


def _emit(progress, **payload) -> None:
    if progress is not None:
        try:
            progress(payload)
        except Exception:  # noqa: BLE001
            pass


def _open_url(url: str, headers: dict | None = None, timeout: float = 30.0):
    req = urllib.request.Request(url, headers=headers or {})
    return urllib.request.urlopen(req, timeout=timeout)


def _download_file(urls, target: Path, expected_size: int, *, progress=None,
                   cancel=None, label: str = "") -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    try:
        if target.is_file() and (expected_size <= 0 or target.stat().st_size == expected_size):
            return
    except OSError:
        pass
    last_error = ""
    last_code = "download_failed"
    for url in urls:
        try:
            existing = part.stat().st_size if part.is_file() else 0
            if expected_size > 0 and existing > expected_size:
                part.unlink(missing_ok=True)
                existing = 0
            headers = {"User-Agent": "dsh-pet-voice-component/1.0"}
            if existing > 0:
                headers["Range"] = f"bytes={existing}-"
            response = _open_url(url, headers=headers)
            status = int(getattr(response, "status", 0) or getattr(response, "code", 0) or 0)
            mode = "ab"
            if existing > 0 and status == 200:
                mode = "wb"
                existing = 0
            with open(part, mode) as out:
                downloaded = existing
                while True:
                    if _is_cancelled(cancel):
                        raise ComponentCancelled()
                    chunk = response.read(DOWNLOAD_CHUNK)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if progress is not None and expected_size > 0:
                        _emit(progress, downloaded=downloaded, total=expected_size,
                              fraction=min(0.999, downloaded / expected_size),
                              message=f"正在下载 {label}…")
            size = part.stat().st_size if part.is_file() else 0
            if expected_size > 0 and size != expected_size:
                raise ComponentError(
                    "size_mismatch",
                    f"{label or target.name} 大小不符：期望 {expected_size}，实际 {size}")
            os.replace(part, target)
            return
        except ComponentCancelled:
            raise
        except ComponentError as exc:
            last_error = exc.message
            last_code = exc.code
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
        except (urllib.error.URLError, OSError, ValueError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            # 保留 .part 供下次续传；镜像失败换下一个
    raise ComponentError(
        last_code,
        f"下载失败：{label or target.name}" + (f"（{last_error}）" if last_error else ""))


def _download_model_component(component: VoiceComponent, dest: Path, *, progress=None,
                               cancel=None) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    total = sum(size for _name, size in component.files)
    completed = 0
    for index, (name, size) in enumerate(component.files, start=1):
        if _is_cancelled(cancel):
            raise ComponentCancelled()
        target = dest / name
        if target.is_file() and target.stat().st_size == int(size):
            completed += int(size)
            _emit(progress, downloaded=completed, total=total,
                  fraction=min(0.999, completed / total) if total else 0.0,
                  message=f"已存在 {name}（{index}/{len(component.files)}）")
            continue

        def _file_progress(payload, _completed=completed, _index=index, _name=name):
            _emit(progress, downloaded=_completed + int(payload.get("downloaded", 0)),
                  total=total,
                  fraction=min(0.999, (_completed + int(payload.get("downloaded", 0))) / total)
                  if total else 0.0,
                  message=f"正在下载 {component.title}（{_index}/{len(component.files)}）{_name}…")

        _download_file(
            _hf_urls(component.repo, component.revision, name),
            target, int(size), progress=_file_progress, cancel=cancel,
            label=name,
        )
        completed += int(size)
        _emit(progress, downloaded=completed, total=total,
              fraction=min(0.999, completed / total) if total else 0.0,
              message=f"已完成 {name}（{index}/{len(component.files)}）")
    if not _files_ready(dest, component.files):
        raise ComponentError("verify_failed", "模型文件校验失败：文件不完整")
    _emit(progress, downloaded=total, total=total, fraction=1.0,
          message=f"{component.title} 下载完成")


def _tar_executable() -> str:
    if sys.platform == "win32":
        candidate = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tar.exe"
        if candidate.is_file():
            return str(candidate)
    found = shutil.which("tar")
    if not found:
        raise ComponentError("extractor_missing", "未找到解压工具（Windows tar/bsdtar）")
    return found


def _extract_archive(archive_path: Path, staging: Path, *, progress=None, cancel=None) -> Path:
    tar = _tar_executable()
    staging.mkdir(parents=True, exist_ok=True)
    _emit(progress, fraction=1.0, message="正在解压 GPT-SoVITS（可能需要几分钟）…")
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        [tar, "-xf", str(archive_path), "-C", str(staging)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs,
    )
    while proc.poll() is None:
        if _is_cancelled(cancel):
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass
            raise ComponentCancelled("已取消解压")
        time.sleep(0.1)
    if proc.returncode != 0:
        err = (proc.stderr.read() if proc.stderr else b"").decode("utf-8", "replace")
        raise ComponentError("extract_failed", f"解压 GPT-SoVITS 失败：{err.strip()[:200]}")
    roots = [p for p in staging.iterdir() if p.is_dir()]
    candidates = roots + [staging]
    for candidate in candidates:
        if _sovits_dir_ready(candidate):
            return candidate
    raise ComponentError("install_layout", "解压完成但未找到 runtime/python.exe 与 api_v2.py")


def _install_gpt_sovits(component: VoiceComponent, config, *, progress=None,
                        cancel=None) -> dict:
    existing = configured_tts_service_dir(config)
    if existing:
        return {"voice_chat_tts_service_dir": existing}
    dest = _gpt_sovits_dir(config)
    cache_dir = config_root(config) / "cache" / "voice_components"
    archive_path = cache_dir / component.archive.name
    free_mb = _disk_free_mb(config)
    needed_mb = component.archive.size // (1024 * 1024) + component.disk_mb + 1024
    if free_mb is not None and free_mb < needed_mb:
        raise ComponentError(
            "disk_insufficient",
            f"磁盘空间不足：需要约 {needed_mb} MB，当前可用约 {free_mb} MB")
    urls = list(component.archive.urls or ()) or _hf_urls(
        "lj1995/GPT-SoVITS-windows-package", "main", component.archive.name)
    _download_file(
        urls, archive_path, int(component.archive.size),
        progress=lambda payload: progress(payload) if progress else None,
        cancel=cancel, label="GPT-SoVITS 整合包",
    )
    staging = Path(tempfile.mkdtemp(prefix="gpt-sovits-stage-", dir=str(cache_dir)))
    try:
        root = _extract_archive(archive_path, staging, progress=progress, cancel=cancel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        backup = None
        if dest.exists():
            backup = dest.with_name(dest.name + f".backup-{int(time.time())}")
            os.replace(dest, backup)
        shutil.move(str(root), str(dest))
        if backup is not None:
            shutil.rmtree(backup, ignore_errors=True)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    shutil.rmtree(staging, ignore_errors=True)
    try:
        archive_path.unlink(missing_ok=True)
    except OSError:
        pass
    if not _sovits_dir_ready(dest):
        raise ComponentError("install_layout", "GPT-SoVITS 安装目录校验失败")
    _emit(progress, fraction=1.0, message="GPT-SoVITS 安装完成")
    return {"voice_chat_tts_service_dir": str(dest)}


def install_component(component: VoiceComponent, config, *, progress=None, cancel=None) -> dict:
    if component_ready(component, config):
        _emit(progress, fraction=1.0, message=f"{component.title} 已就绪")
        return {}
    if component.id == "asr-whisper":
        _download_model_component(component, _whisper_model_dir(config),
                                  progress=progress, cancel=cancel)
        return {}
    if component.id == "asr-qwen3":
        if not qwen_runtime_available():
            raise ComponentError(
                "runtime_missing",
                "当前环境缺少 Qwen3 运行时（torch / transformers / qwen-asr），请改用 faster-whisper 或豆包云")
        _download_model_component(component, _qwen3_model_dir(config),
                                  progress=progress, cancel=cancel)
        return {}
    if component.id == "tts-gpt-sovits":
        return _install_gpt_sovits(component, config, progress=progress, cancel=cancel)
    raise ComponentError("unknown_component", f"未知语音组件：{component.id}")


class VoiceComponentJob:
    """后台语音组件安装作业（进度/完成/失败事件经队列回传）。"""

    def __init__(self, component: VoiceComponent, config, *, consent: bool = True):
        self.component = component
        self.config = config
        self._consent = bool(consent)
        self._events: queue.Queue = queue.Queue()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._config_updates: dict = {}

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run, name=f"pet-voice-component-{self.component.id}", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        def progress(payload):
            data = dict(payload or {})
            fraction = data.get("fraction")
            if fraction is not None:
                try:
                    data["fraction"] = max(0.0, min(1.0, float(fraction)))
                except (TypeError, ValueError):
                    data.pop("fraction", None)
            data.setdefault("stage", "downloading")
            self._events.put(("progress", data))

        try:
            if not self._consent:
                raise ComponentError("consent_required", "下载安装前需要用户确认")
            updates = install_component(
                self.component, self.config, progress=progress, cancel=self._cancel)
            self._config_updates = dict(updates or {})
            self._events.put(("done", {
                "state": "installed",
                "version": self.component.version,
                "config_updates": dict(self._config_updates),
            }))
        except ComponentCancelled as exc:
            self._events.put(("cancelled", {"code": exc.code, "message": str(exc)}))
        except ComponentError as exc:
            self._events.put(("error", {"code": exc.code, "message": exc.message}))
        except Exception as exc:  # noqa: BLE001
            self._events.put(("error", {
                "code": "install_failed",
                "message": f"安装语音组件失败：{type(exc).__name__}: {exc}",
            }))

    def poll(self) -> list[tuple]:
        events: list[tuple] = []
        while True:
            try:
                events.append(self._events.get_nowait())
            except queue.Empty:
                break
        return events

    def cancel(self) -> None:
        self._cancel.set()

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def config_updates(self) -> dict:
        return dict(self._config_updates)
