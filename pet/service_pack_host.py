# -*- coding: utf-8 -*-
"""桌宠侧语音服务包宿主适配（不导入 Qt，可被设置页/首次向导/启动编排共用）。

职责：
- 定位数据目录里的 ``packs/`` 与仓库/打包内的 ``packs/index.json``（只读缓存解析）；
- 把后端名（``whisper`` / ``qwen3`` / ``gpt_sovits``）映射到服务包 id；
- 按缓存显卡信息给出「语音首配推荐」（本地优先 / 显存不足回退云 / whisper）；
- 构造 ``ServicePackManager``，提供 ``PackInstallJob``（后台安装作业 + 纯 Python
  事件队列，GUI 用 QTimer 取事件，worker 线程绝不碰 Qt 对象）；
- 解析本机已安装的 GPT-SoVITS 服务包目录（配置未手填目录时的兜底）。
"""
from __future__ import annotations

import json
import os
import queue
import sys
import threading
from pathlib import Path

from realtime_voice_chat import gpu_gate
from realtime_voice_chat.service_pack import (
    PackCancelled,
    PackError,
    ServicePackManager,
)
from realtime_voice_chat.service_pack_manifest import (
    ServicePackManifest,
    archive_available,
    parse_index,
)

PACK_IDS = {
    ("asr", "whisper"): "asr-whisper",
    ("asr", "qwen3"): "asr-qwen3",
    ("tts", "gpt_sovits"): "tts-gpt-sovits",
}
ASR_PACK_IDS = ("asr-qwen3", "asr-whisper")
TTS_PACK_IDS = ("tts-gpt-sovits",)
GENERATED_DIR_NAME = "packs"
INDEX_ENV = "DSH_PET_PACKS_INDEX"


def core_version() -> str:
    try:
        from pet import __version__

        return str(__version__ or "")
    except Exception:  # noqa: BLE001
        return ""


def default_index_path() -> Path:
    """服务包索引位置：环境变量覆盖 > 打包内 ``packs/index.json`` > 仓库根 ``packs/index.json``。"""
    override = str(os.environ.get(INDEX_ENV) or "").strip()
    if override:
        return Path(override)
    frozen = bool(getattr(sys, "frozen", False))
    meipass = getattr(sys, "_MEIPASS", None)
    if frozen and meipass:
        candidate = Path(meipass) / "packs" / "index.json"
        if candidate.is_file():
            return candidate
    if frozen:
        candidate = Path(sys.executable).resolve().parent / "packs" / "index.json"
        if candidate.is_file():
            return candidate
    return Path(__file__).resolve().parents[1] / "packs" / "index.json"


def packs_root(config=None) -> Path:
    base = getattr(config, "dir", None)
    if base:
        return Path(base) / GENERATED_DIR_NAME
    if sys.platform == "win32":
        root = Path(os.environ.get("APPDATA") or Path.home())
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        root = Path.home() / ".config"
    return root / "dsh-pet-standalone" / GENERATED_DIR_NAME


_INDEX_CACHE: dict[str, tuple[float, tuple[ServicePackManifest, ...]]] = {}


def load_index(index_path=None) -> tuple[ServicePackManifest, ...]:
    """读取并校验服务包索引；缺失/损坏/无文件时返回空元组（调用方按「无可用包」处理）。"""
    path = Path(index_path) if index_path is not None else default_index_path()
    try:
        stat = path.stat()
    except OSError:
        return ()
    key = str(path.resolve())
    cached = _INDEX_CACHE.get(key)
    if cached is not None and cached[0] == stat.st_mtime:
        return cached[1]
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        packs = parse_index(payload)
    except Exception:  # noqa: BLE001 - 索引损坏不影响文字聊天/首次启动
        return ()
    _INDEX_CACHE[key] = (stat.st_mtime, packs)
    return packs


def manifest_by_id(pack_id: str, *, index_path=None) -> ServicePackManifest | None:
    for manifest in load_index(index_path):
        if manifest.id == pack_id:
            return manifest
    return None


def manifests_for_kind(kind: str, *, index_path=None) -> tuple[ServicePackManifest, ...]:
    return tuple(m for m in load_index(index_path) if m.kind == kind)


def pack_id_for_backend(kind: str, backend: str) -> str:
    return PACK_IDS.get((str(kind or "").lower(), str(backend or "").lower()), "")


def gpu_info_from_config(config) -> dict | None:
    """从配置缓存读取显卡信息（不触发 nvidia-smi，供同步 UI/预检使用）。"""
    if config is None:
        return None
    try:
        name = str(config.get("voice_chat_hw_gpu_name", "") or "").strip()
        raw_vram = config.get("voice_chat_hw_vram_mb", -1)
        vram = int(raw_vram)
    except Exception:  # noqa: BLE001
        return None
    if not name or vram <= 0:
        return None
    vendor = "nvidia" if any(key in name.lower() for key in ("nvidia", "geforce", "rtx", "gtx")) else ""
    return {"name": name, "gpu_name": name, "total_mb": vram, "vendor": vendor}


def make_manager(config, *, index_path=None, **kwargs) -> ServicePackManager:
    params = {
        "core_version": core_version(),
        "log_fn": kwargs.pop("log_fn", lambda *_a, **_k: None),
    }
    params.update(kwargs)
    return ServicePackManager(packs_root(config), **params)


def recommend_voice_plan(config, *, index_path=None, gpu: dict | None = None,
                         disk_free_mb: int | None = None,
                         whisper_installed: bool = True) -> dict:
    """按本机硬件（缓存的显卡信息）给出语音首配推荐。

    返回字段：``mode``（local_both / local_asr_cloud_tts / cloud）、``asr_backend``、
    ``tts_backend``、``pack_ids``、``cloud_key_needed``、``packs``、``summary``、
    ``gpu_text``、``disk_ok``、``install_root``、``total_size_mb``。
    """
    info = gpu if gpu is not None else gpu_info_from_config(config)
    eval_info = info
    if isinstance(info, dict) and info.get("free_mb") is None and info.get("total_mb"):
        # 推荐阶段只拿得到缓存的总显存：按标称显存取档；真正启动本地服务前
        # 仍由 GPU 空闲显存门做实时检查，不足会回退并提示。
        eval_info = dict(info)
        eval_info["free_mb"] = info.get("total_mb")
    decision = gpu_gate.evaluate_gpu_gate(
        eval_info,
        whisper_installed=bool(whisper_installed),
    )
    manifest_pool = {m.id: m for m in load_index(index_path)}
    tier = decision.tier
    mode = {
        gpu_gate.TIER_LOCAL_BOTH: "local_both",
        gpu_gate.TIER_LOCAL_ASR: "local_asr_cloud_tts",
        gpu_gate.TIER_FALLBACK: "cloud",
    }.get(tier, "cloud")
    if tier == gpu_gate.TIER_LOCAL_BOTH:
        asr_backend = gpu_gate.LOCAL_ASR_BACKEND
        tts_backend = gpu_gate.LOCAL_TTS_BACKEND
    elif tier == gpu_gate.TIER_LOCAL_ASR:
        asr_backend = gpu_gate.LOCAL_ASR_BACKEND
        tts_backend = gpu_gate.CLOUD_TTS_BACKEND
    else:
        asr_backend = gpu_gate.CLOUD_ASR_BACKEND
        tts_backend = gpu_gate.CLOUD_TTS_BACKEND

    pack_ids: list[str] = []
    asr_pack_id = pack_id_for_backend("asr", asr_backend)
    tts_pack_id = pack_id_for_backend("tts", tts_backend)
    if asr_pack_id:
        pack_ids.append(asr_pack_id)
    if tts_pack_id:
        pack_ids.append(tts_pack_id)
    packs = [manifest_pool[pid] for pid in pack_ids if pid in manifest_pool]
    cloud_key_needed = (
        asr_backend == gpu_gate.CLOUD_ASR_BACKEND
        or tts_backend == gpu_gate.CLOUD_TTS_BACKEND
    )
    total_size_mb = round(sum(
        (m.archive.size or m.disk_mb * 1024 * 1024 or 0) for m in packs) / (1024 * 1024), 1)
    root = packs_root(config)
    free_mb = disk_free_mb
    if free_mb is None:
        try:
            manager = make_manager(config, index_path=index_path)
            free_mb = manager.disk_free_mb()
        except Exception:  # noqa: BLE001
            free_mb = None
    required_mb = 0
    for manifest in packs:
        required_mb += int(manifest.required_disk_mb if manifest.archive.size else
                           (manifest.disk_mb + 1024))
    disk_ok = free_mb is None or free_mb >= required_mb

    if not info:
        gpu_text = "显卡：尚未检测到（将按低配推荐豆包云语音）"
    else:
        name = str(info.get("name") or info.get("gpu_name") or "未知显卡")
        total = info.get("total_mb", info.get("vram_mb", 0))
        gpu_text = f"显卡：{name}（显存 {total} MB）"

    if tier == gpu_gate.TIER_LOCAL_BOTH:
        summary = ("推荐本地语音（Qwen3-ASR 识别 + GPT-SoVITS 合成），离线可用；"
                   "需下载本地语音包并确认许可。启动语音对话时会再检查空闲显存。")
    elif tier == gpu_gate.TIER_LOCAL_ASR:
        summary = ("显存余量不足 6GB，推荐本地 Qwen3-ASR 识别 + 豆包云合成，"
                   "需要另外填写豆包语音 Key。")
    else:
        reason_text = {
            gpu_gate.REASON_PROBE_FAILED: "尚未检测到显卡信息",
            gpu_gate.REASON_NO_NVIDIA: "未检测到 NVIDIA 显卡",
            gpu_gate.REASON_FREE_UNKNOWN: "无法获取 NVIDIA 空闲显存",
            gpu_gate.REASON_TOTAL_LOW: (f"NVIDIA 总显存不足 {gpu_gate.LOCAL_ASR_TOTAL_MB // 1024}GB"),
            gpu_gate.REASON_FREE_LOW: (f"NVIDIA 空闲显存不足 {gpu_gate.LOCAL_ASR_FREE_MB // 1024}GB"),
        }.get(decision.fallback_reason, "当前硬件不满足本地语音要求")
        summary = f"{reason_text}，推荐豆包云语音（填写豆包语音 Key，无需下载）。"

    if packs:
        if not all(archive_available(m) for m in packs) and all(
                m.archive.published is False for m in packs):
            summary += "（安装包尚未发布，稍后在设置中下载）"
    if not disk_ok:
        summary += f"；磁盘可用空间可能不足（约需 {required_mb} MB）。"

    return {
        "mode": mode,
        "tier": tier,
        "asr_backend": asr_backend,
        "tts_backend": tts_backend,
        "pack_ids": tuple(pack_ids),
        "packs": tuple(packs),
        "cloud_key_needed": cloud_key_needed,
        "gpu_text": gpu_text,
        "summary": summary,
        "disk_ok": bool(disk_ok),
        "disk_free_mb": free_mb,
        "required_disk_mb": required_mb,
        "total_size_mb": total_size_mb,
        "install_root": str(root),
        "fallback_reason": decision.fallback_reason,
    }


def local_voice_plan(config, *, index_path=None, gpu: dict | None = None,
                     disk_free_mb: int | None = None) -> dict:
    """「本地语音包」选项的方案：显卡不足时回退 faster-whisper 识别 + 豆包云合成。

    与 ``recommend_voice_plan`` 字段一致；仅当推荐档位是 fallback 时改写为
    ``mode="local_whisper_cloud"``（仍需要豆包语音 Key 用于语音合成）。
    """
    plan = recommend_voice_plan(
        config, index_path=index_path, gpu=gpu, disk_free_mb=disk_free_mb)
    if plan.get("tier") != gpu_gate.TIER_FALLBACK:
        return plan
    manifest = manifest_by_id("asr-whisper", index_path=index_path)
    packs = (manifest,) if manifest is not None else ()
    root = packs_root(config)
    total_size_mb = round(
        sum((m.archive.size or m.disk_mb * 1024 * 1024) for m in packs) / (1024 * 1024), 1)
    required_mb = sum(
        int(m.required_disk_mb if m.archive.size else (m.disk_mb + 1024)) for m in packs)
    free_mb = plan.get("disk_free_mb")
    out = dict(plan)
    out.update({
        "mode": "local_whisper_cloud",
        "asr_backend": gpu_gate.WHISPER_BACKEND,
        "tts_backend": gpu_gate.CLOUD_TTS_BACKEND,
        "pack_ids": ("asr-whisper",) if manifest is not None else (),
        "packs": packs,
        "cloud_key_needed": True,
        "summary": (
            "未检测到足够显存的 NVIDIA 显卡：本地模式将使用 faster-whisper 识别 + 豆包云合成"
            "（仍需填写豆包语音 Key）。"),
        "total_size_mb": total_size_mb,
        "required_disk_mb": required_mb,
        "disk_ok": free_mb is None or free_mb >= required_mb,
        "install_root": str(root),
    })
    if packs and all(m.archive.published is False for m in packs):
        out["summary"] += "（faster-whisper 安装包尚未发布，可先填写豆包语音 Key）"
    return out


def resolve_tts_service_dir(config) -> str:
    """本地 TTS 服务目录：优先用户手填；留空时使用已安装的 ``tts-gpt-sovits`` 服务包目录。"""
    try:
        raw = str(config.get("voice_chat_tts_service_dir", "") or "").strip()
    except Exception:  # noqa: BLE001
        raw = ""
    if raw:
        return raw
    try:
        manager = make_manager(config)
        pack_id = pack_id_for_backend("tts", "gpt_sovits")
        status = manager.status(pack_id)
        if status.get("installed") and status.get("dir"):
            target = Path(str(status["dir"]))
            if target.is_dir():
                return str(target)
    except Exception:  # noqa: BLE001
        return ""
    return ""


def resolve_asr_pack_dir(config, backend: str) -> str:
    """本地 ASR 服务包目录（已安装返回目录，否则空串）。"""
    pack_id = pack_id_for_backend("asr", backend)
    if not pack_id:
        return ""
    try:
        manager = make_manager(config)
        status = manager.status(pack_id)
        if status.get("installed") and status.get("dir"):
            target = Path(str(status["dir"]))
            if target.is_dir():
                return str(target)
    except Exception:  # noqa: BLE001
        return ""
    return ""


class PackInstallJob:
    """后台语音包安装作业：worker 线程跑 ``ServicePackManager``，事件经纯 Python 队列回 GUI。"""

    def __init__(self, manager: ServicePackManager, manifest: ServicePackManifest, *,
                 consent: bool = True, gpu: dict | None = None, stop_service=None,
                 health_check=None, offline_archive=None, allow_network: bool = True):
        self.manager = manager
        self.manifest = manifest
        self._consent = bool(consent)
        self._gpu = gpu
        self._stop_service = stop_service
        self._health_check = health_check
        self._offline_archive = offline_archive
        self._allow_network = bool(allow_network)
        self._events: queue.Queue = queue.Queue()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_status: dict | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run, name=f"pet-service-pack-{self.manifest.id}", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        def progress(event):
            self._events.put(("progress", dict(event or {})))

        try:
            if self._offline_archive is not None:
                status = self.manager.import_archive(
                    self._offline_archive,
                    progress=progress,
                    cancel=self._cancel,
                    gpu=self._gpu,
                    stop_service=self._stop_service,
                    health_check=self._health_check,
                )
            else:
                status = self.manager.install_pack(
                    self.manifest,
                    consent=self._consent,
                    allow_network=self._allow_network,
                    progress=progress,
                    cancel=self._cancel,
                    gpu=self._gpu,
                    stop_service=self._stop_service,
                    health_check=self._health_check,
                )
            self._last_status = status
            self._events.put(("done", status))
        except PackCancelled as exc:
            self._events.put(("cancelled", {"code": exc.code, "message": str(exc)}))
        except PackError as exc:
            self._events.put(("error", {"code": exc.code, "message": str(exc)}))
        except Exception as exc:  # noqa: BLE001 - 兜底把异常变成可读事件
            self._events.put(("error", {
                "code": "install_failed",
                "message": f"安装语音包失败：{type(exc).__name__}: {exc}",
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
    def last_status(self) -> dict | None:
        return self._last_status
