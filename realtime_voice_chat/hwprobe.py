# -*- coding: utf-8 -*-
"""显卡探测：决定语音对话的默认后端（本地 GPT-SoVITS / 豆包云），BLUEPRINT §4.5。

nvidia-smi 优先（`shutil.which` 定位，不写死安装路径）→ 无则退 WMI
`Win32_VideoController`（PowerShell）。判据纯逻辑：NVIDIA 且显存 ≥6GB →
`local_recommended`；名字含 RTX 50 / Blackwell / sm_120 → `nvidia50`（推荐 nvidia50 版安装包）。
探测失败一律优雅降级（`local_recommended=False`，不抛）——语音链路照常可走云路径。

顶层只 import stdlib；subprocess/WMI 是唯一 OS 边界，按仓库惯例在单测里 mock。
本机基线（2026-12-17）：RTX 5060 Laptop 8GB → local_recommended=True、nvidia50=True。

性能口径：nvidia-smi 实测 0.04s；WMI 退路 PowerShell 冷启动实测 10–12s（本机 2026-12-17），
调用方应在后台线程跑 probe_gpu()，不要卡 UI 线程。
"""
from __future__ import annotations

import csv
import io
import json
import re
import shutil
import subprocess
import threading
import time

VRAM_MIN_MB = 6 * 1024  # 本地推荐下限 6GB（nvidia-smi memory.total 以 MiB 报）
NVIDIA50_MARKERS = ("RTX 50", "BLACKWELL", "SM_120")  # 大小写不敏感子串匹配

NVIDIA_QUERY = "name,memory.total,driver_version"
NVIDIA_MEMORY_QUERY = "memory.free,memory.total"
GPU_MEMORY_CACHE_TTL = 8.0  # 空闲显存探测缓存 TTL（秒）：门禁评估不必每次拉进程
NVIDIA_TIMEOUT = 5.0
WMI_TIMEOUT = 25.0  # PowerShell Get-CimInstance 冷启动实测 10–12s，留余量防误判失败
WMI_COMMAND = (
    "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
    "Get-CimInstance Win32_VideoController | "
    "Select-Object Name,AdapterRAM,DriverVersion | ConvertTo-Json -Compress"
)

_MIB_RE = re.compile(r"\d+(?:\.\d+)?")
_GPU_MEMORY_LOCK = threading.Lock()
_GPU_MEMORY_CACHE: dict = {"valid": False, "at": 0.0, "value": None}


def empty_result() -> dict:
    """探测失败/无显卡时的兜底结果：键集与成功路径一致，下游无需分支。"""
    return {"gpu_name": "", "vram_mb": 0, "local_recommended": False,
            "nvidia50": False, "driver": ""}


def is_nvidia(name: str) -> bool:
    return "NVIDIA" in (name or "").upper()


def is_nvidia50(name: str) -> bool:
    """50 系（Blackwell）判据：RTX 50 / Blackwell / sm_120 任一命中。"""
    upper = (name or "").upper()
    return any(marker in upper for marker in NVIDIA50_MARKERS)


def recommend_local(name: str, vram_mb: int) -> bool:
    """本地 GPT-SoVITS 推荐：NVIDIA 且显存 ≥6GB（AMD/Intel 再大也走云）。"""
    return is_nvidia(name) and int(vram_mb or 0) >= VRAM_MIN_MB


def build_result(name: str, vram_mb: int, driver: str) -> dict:
    vram = max(0, int(vram_mb or 0))
    return {
        "gpu_name": (name or "").strip(),
        "vram_mb": vram,
        "local_recommended": recommend_local(name, vram),
        "nvidia50": is_nvidia50(name),
        "driver": (driver or "").strip(),
    }


def parse_mib(text: str) -> int:
    """'8188 MiB' → 8188；'N/A'/空/非数字 → 0。"""
    match = _MIB_RE.search(str(text or ""))
    return int(float(match.group(0))) if match else 0


def parse_nvidia_smi(text: str) -> dict | None:
    """解析 `--format=csv,noheader` 输出（多卡取首行；无可解析行 → None）。

    字段顺序 name,memory.total,driver_version；名字含逗号时 nvidia-smi 会加引号，
    交给 csv 处理。驱动版本列缺失按空串。
    """
    for row in csv.reader(io.StringIO(text or "")):
        if len(row) < 2:
            continue
        name = row[0].strip()
        if not name:
            continue
        driver = row[2].strip() if len(row) > 2 else ""
        return build_result(name, parse_mib(row[1]), driver)
    return None


def parse_gpu_memory(text: str) -> dict | None:
    """解析 `--query-gpu=memory.free,memory.total --format=csv,noheader,nounits`。

    返回 {"free_mb": int, "total_mb": int}；多卡取首行；空行/N/A/非数字行跳过，
    无可解析行 → None。不改变 parse_nvidia_smi 的固定键集。
    """
    for row in csv.reader(io.StringIO(text or "")):
        if len(row) < 2:
            continue
        free_match = _MIB_RE.search(str(row[0] or ""))
        total_match = _MIB_RE.search(str(row[1] or ""))
        if not free_match or not total_match:
            continue
        return {
            "free_mb": max(0, int(float(free_match.group(0)))),
            "total_mb": max(0, int(float(total_match.group(0)))),
        }
    return None


def _probe_nvidia_smi_memory(runner=None) -> dict | None:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    argv = [exe, f"--query-gpu={NVIDIA_MEMORY_QUERY}",
            "--format=csv,noheader,nounits"]
    try:
        if runner is not None:
            out = runner(argv)
        else:
            out = _run(argv, NVIDIA_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_gpu_memory(out) if out is not None else None


def reset_gpu_memory_cache() -> None:
    """清空空闲显存探测缓存（测试用；进程运行时通常无需调用）。"""
    with _GPU_MEMORY_LOCK:
        _GPU_MEMORY_CACHE["valid"] = False
        _GPU_MEMORY_CACHE["at"] = 0.0
        _GPU_MEMORY_CACHE["value"] = None


def probe_gpu_memory(*, runner=None, use_cache: bool = True,
                     ttl: float = GPU_MEMORY_CACHE_TTL, clock=None) -> dict | None:
    """探测 NVIDIA 空闲/总显存（MiB）；失败/无 nvidia-smi → None，不抛。

    - 默认结果按 ``ttl``（默认 8s）缓存，成功与失败都缓存，避免门禁评估频繁拉起
      nvidia-smi；``use_cache=False`` 强制重新探测。
    - ``runner(argv) -> str | None`` 可注入（测试边界）；默认走 ``_run``。
    - ``clock`` 可注入单调时钟（测试 TTL）；默认 ``time.monotonic``。
    """
    now = float((clock or time.monotonic)())
    if use_cache:
        with _GPU_MEMORY_LOCK:
            if (_GPU_MEMORY_CACHE["valid"]
                    and now - float(_GPU_MEMORY_CACHE["at"]) < max(0.0, float(ttl))):
                value = _GPU_MEMORY_CACHE["value"]
                return dict(value) if isinstance(value, dict) else None
    value = _probe_nvidia_smi_memory(runner)
    if use_cache:
        with _GPU_MEMORY_LOCK:
            _GPU_MEMORY_CACHE["valid"] = True
            _GPU_MEMORY_CACHE["at"] = now
            _GPU_MEMORY_CACHE["value"] = dict(value) if isinstance(value, dict) else None
    return value


def _adapterram_mb(value) -> int:
    """WMI AdapterRAM 是字节数（uint32）：>4GB 显存实测被截到 4293918720（≈4095MiB）。

    本机 RTX 5060 8GB 经 WMI 只报 4095MiB（2026-12-17 实测），所以此路径对 ≥4GB 卡
    给不出 ≥6GB 结论、local_recommended 保守为 False；NVIDIA 机器的正常路径是
    nvidia-smi。解析失败按 0。
    """
    try:
        raw = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, int(round(raw / (1024 * 1024))))


def parse_wmi_json(text: str) -> dict | None:
    """解析 `ConvertTo-Json` 输出（单对象或数组）；优先取显存最大的 NVIDIA 适配器。"""
    try:
        data = json.loads(text or "")
    except (TypeError, ValueError):
        return None
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return None
    adapters = []
    for item in data:
        if not isinstance(item, dict):
            continue
        name = str(item.get("Name") or "").strip()
        if not name:
            continue
        adapters.append((name, _adapterram_mb(item.get("AdapterRAM")),
                         str(item.get("DriverVersion") or "")))
    if not adapters:
        return None
    nvidia = [adapter for adapter in adapters if is_nvidia(adapter[0])]
    name, vram_mb, driver = max(nvidia, key=lambda item: item[1]) if nvidia else adapters[0]
    return build_result(name, vram_mb, driver)


def _run(argv: list[str], timeout: float) -> str | None:
    """跑一次只读探测命令：非零退出/异常/超时 → None（边界静默降级）。"""
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout or ""


def _probe_nvidia_smi() -> dict | None:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    out = _run([exe, f"--query-gpu={NVIDIA_QUERY}", "--format=csv,noheader"], NVIDIA_TIMEOUT)
    return parse_nvidia_smi(out) if out is not None else None


def _probe_wmi() -> dict | None:
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if not powershell:
        return None
    out = _run([powershell, "-NoProfile", "-NonInteractive", "-Command", WMI_COMMAND], WMI_TIMEOUT)
    return parse_wmi_json(out) if out is not None else None


def probe_gpu() -> dict | None:
    """探测一次 GPU（调用方负责把结果缓存进 config 的 voice_chat_hw_*）；任何失败都不抛，失败返回 None。"""
    return _probe_nvidia_smi() or _probe_wmi()
