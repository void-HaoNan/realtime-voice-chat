# -*- coding: utf-8 -*-
"""GPU 探测 hwprobe：解析/判据纯逻辑真测，subprocess/WMI 边界按仓库惯例 mock（不依赖本机显卡）。

设计定稿 BLUEPRINT §4.5：nvidia-smi（shutil.which 定位，不写死路径）→ 无则 WMI
Win32_VideoController；NVIDIA 且显存 ≥6GB → local_recommended；名字含 RTX 50 /
Blackwell / sm_120 → nvidia50。探测失败优雅降级（local_recommended=False，不抛）。
本机基线：RTX 5060 Laptop 8GB → local_recommended=True、nvidia50=True。
"""
import json
import subprocess
from types import SimpleNamespace

import pytest

from realtime_voice_chat import hwprobe
from realtime_voice_chat.hwprobe import (
    GPU_MEMORY_CACHE_TTL,
    NVIDIA_MEMORY_QUERY,
    NVIDIA_QUERY,
    empty_result,
    is_nvidia50,
    parse_gpu_memory,
    parse_nvidia_smi,
    parse_wmi_json,
    probe_gpu,
    probe_gpu_memory,
    recommend_local,
    reset_gpu_memory_cache,
)

KEYS = {"gpu_name", "vram_mb", "local_recommended", "nvidia50", "driver"}

NVIDIA_LINE = "NVIDIA GeForce RTX 5060 Laptop GPU, 8188 MiB, 581.42"
WMI_ONE = json.dumps({
    "Name": "NVIDIA GeForce RTX 3060",
    "AdapterRAM": 6442450944,  # 6GB
    "DriverVersion": "552.22",
})
WMI_TWO = json.dumps([
    {"Name": "Intel(R) UHD Graphics", "AdapterRAM": 1073741824, "DriverVersion": "31.0.101"},
    {"Name": "NVIDIA GeForce RTX 5060 Laptop GPU", "AdapterRAM": 8589934592, "DriverVersion": "581.42"},
])


def _proc(stdout, returncode=0):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr="")


def _install(monkeypatch, *, smi=NVIDIA_LINE, smi_rc=0, smi_exc=None, wmi="", wmi_rc=0,
             wmi_exc=None, has_smi=True, has_powershell=True):
    """把 which 与 subprocess.run 换成假边界，返回调用记录 [(kind, payload)]。"""
    calls = []

    def which(name):
        calls.append(("which", name))
        if name == "nvidia-smi":
            return "C:/fake/nvidia-smi.exe" if has_smi else None
        if name == "powershell":
            return "C:/fake/powershell.exe" if has_powershell else None
        return None

    def run(argv, **kwargs):
        calls.append(("run", list(argv)))
        if str(argv[0]).endswith("nvidia-smi.exe"):
            if smi_exc is not None:
                raise smi_exc
            return _proc(smi, smi_rc)
        if wmi_exc is not None:
            raise wmi_exc
        return _proc(wmi, wmi_rc)

    monkeypatch.setattr(hwprobe.shutil, "which", which)
    monkeypatch.setattr(hwprobe.subprocess, "run", run)
    return calls


# ---- nvidia-smi 输出解析（纯逻辑） ----

def test_parse_nvidia_smi_single_gpu():
    result = parse_nvidia_smi(NVIDIA_LINE)
    assert set(result) == KEYS
    assert result == {
        "gpu_name": "NVIDIA GeForce RTX 5060 Laptop GPU",
        "vram_mb": 8188,
        "local_recommended": True,
        "nvidia50": True,
        "driver": "581.42",
    }


def test_parse_nvidia_smi_quoted_comma_in_name():
    result = parse_nvidia_smi('"NVIDIA GeForce RTX 4090, Laptop GPU", 16376 MiB, 552.22')
    assert result["gpu_name"] == "NVIDIA GeForce RTX 4090, Laptop GPU"
    assert result["vram_mb"] == 16376
    assert result["nvidia50"] is False
    assert result["local_recommended"] is True


def test_parse_nvidia_smi_takes_first_of_multi_gpu():
    text = ("NVIDIA GeForce RTX 3060, 12288 MiB, 552.22\n"
            "NVIDIA GeForce RTX 4090, 24564 MiB, 552.22\n")
    assert parse_nvidia_smi(text)["gpu_name"] == "NVIDIA GeForce RTX 3060"


def test_parse_nvidia_smi_two_columns_driver_empty():
    result = parse_nvidia_smi("NVIDIA GeForce RTX 3060, 12288 MiB")
    assert result["driver"] == ""
    assert result["vram_mb"] == 12288


def test_parse_nvidia_smi_na_memory_degrades_not_recommended():
    result = parse_nvidia_smi("NVIDIA GeForce RTX 3060, N/A, 552.22")
    assert result["gpu_name"] == "NVIDIA GeForce RTX 3060"
    assert result["vram_mb"] == 0
    assert result["local_recommended"] is False


@pytest.mark.parametrize("text", ["", "\n", "not a gpu line", ", 8192 MiB, 552.22"])
def test_parse_nvidia_smi_garbage_returns_none(text):
    assert parse_nvidia_smi(text) is None


# ---- 判据（纯函数） ----

@pytest.mark.parametrize("name,vram_mb,expected", [
    ("NVIDIA GeForce RTX 5060 Laptop GPU", 8188, True),
    ("NVIDIA GeForce RTX 3060", 6144, True),     # 6GB 恰在阈值上
    ("NVIDIA GeForce RTX 3060", 6143, False),    # 差 1MiB 不算
    ("NVIDIA GeForce GTX 1650", 4096, False),
    ("NVIDIA GeForce RTX 4090", 24564, True),
    ("AMD Radeon RX 7900 XTX", 24560, False),    # 显存再大也非 NVIDIA
    ("Intel(R) UHD Graphics", 128, False),
    ("", 0, False),
])
def test_recommend_local(name, vram_mb, expected):
    assert recommend_local(name, vram_mb) is expected


@pytest.mark.parametrize("name,expected", [
    ("NVIDIA GeForce RTX 5060 Laptop GPU", True),
    ("NVIDIA GeForce RTX 5090", True),
    ("nvidia geforce rtx 5070 ti", True),        # 大小写不敏感
    ("NVIDIA GeForce RTX 4090", False),
    ("NVIDIA RTX 6000 Ada Generation", False),
    ("NVIDIA Blackwell B200", True),
    ("NVIDIA H100 sm_120", True),
    ("AMD Radeon RX 7900 XTX", False),
])
def test_nvidia50_markers(name, expected):
    assert is_nvidia50(name) is expected


def test_empty_result_has_fixed_keys_and_no_recommendation():
    result = empty_result()
    assert set(result) == KEYS
    assert result["local_recommended"] is False
    assert result["nvidia50"] is False


# ---- probe_gpu：nvidia-smi 路径 ----

def test_probe_uses_nvidia_smi_when_found(monkeypatch):
    calls = _install(monkeypatch)
    result = probe_gpu()
    assert result["gpu_name"] == "NVIDIA GeForce RTX 5060 Laptop GPU"
    assert result["vram_mb"] == 8188
    assert result["local_recommended"] is True
    assert result["nvidia50"] is True
    assert result["driver"] == "581.42"
    runs = [payload for kind, payload in calls if kind == "run"]
    assert runs == [["C:/fake/nvidia-smi.exe", f"--query-gpu={NVIDIA_QUERY}",
                     "--format=csv,noheader"]]
    assert ("which", "nvidia-smi") in calls   # 路径由 which 解析，不写死


# ---- probe_gpu：WMI 退路 ----

def test_probe_without_nvidia_smi_falls_back_to_wmi(monkeypatch):
    calls = _install(monkeypatch, has_smi=False, wmi=WMI_TWO)
    result = probe_gpu()
    assert result["gpu_name"] == "NVIDIA GeForce RTX 5060 Laptop GPU"  # 多适配器取 NVIDIA
    assert result["vram_mb"] == 8192
    assert result["local_recommended"] is True
    assert result["nvidia50"] is True
    runs = [payload for kind, payload in calls if kind == "run"]
    assert len(runs) == 1
    assert runs[0][0] == "C:/fake/powershell.exe"
    assert "Win32_VideoController" in runs[0][-1]


def test_probe_wmi_single_object_json(monkeypatch):
    _install(monkeypatch, has_smi=False, wmi=WMI_ONE)
    result = probe_gpu()
    assert result["gpu_name"] == "NVIDIA GeForce RTX 3060"
    assert result["vram_mb"] == 6144
    assert result["local_recommended"] is True
    assert result["nvidia50"] is False


def test_probe_wmi_non_nvidia_not_recommended(monkeypatch):
    wmi = json.dumps({"Name": "Intel(R) UHD Graphics", "AdapterRAM": 1073741824,
                      "DriverVersion": "31.0.101"})
    _install(monkeypatch, has_smi=False, wmi=wmi)
    result = probe_gpu()
    assert result["gpu_name"] == "Intel(R) UHD Graphics"
    assert result["vram_mb"] == 1024
    assert result["local_recommended"] is False
    assert result["nvidia50"] is False


def test_nvidia_smi_failure_falls_back_to_wmi(monkeypatch):
    calls = _install(monkeypatch, smi_rc=1, wmi=WMI_ONE)
    result = probe_gpu()
    assert result["gpu_name"] == "NVIDIA GeForce RTX 3060"
    runs = [payload for kind, payload in calls if kind == "run"]
    assert len(runs) == 2
    assert runs[1][0] == "C:/fake/powershell.exe"


def test_nvidia_smi_timeout_falls_back_to_wmi(monkeypatch):
    _install(monkeypatch, smi_exc=subprocess.TimeoutExpired("nvidia-smi", 5.0), wmi=WMI_ONE)
    assert probe_gpu()["gpu_name"] == "NVIDIA GeForce RTX 3060"


def test_nvidia_smi_missing_binary_falls_back_to_wmi(monkeypatch):
    _install(monkeypatch, smi_exc=FileNotFoundError("nvidia-smi"), wmi=WMI_ONE)
    assert probe_gpu()["gpu_name"] == "NVIDIA GeForce RTX 3060"


# ---- probe_gpu：全失败优雅降级（不抛） ----

def test_probe_all_paths_fail_degrades(monkeypatch):
    _install(monkeypatch, has_smi=False, wmi="not json")
    result = probe_gpu()
    assert result is None


def test_probe_without_powershell_degrades(monkeypatch):
    calls = _install(monkeypatch, has_smi=False, has_powershell=False)
    assert probe_gpu() is None
    assert [payload for kind, payload in calls if kind == "run"] == []


def test_probe_both_commands_raise_degrades(monkeypatch):
    _install(monkeypatch, smi_exc=OSError("boom"), wmi_exc=OSError("boom"), wmi="")
    assert probe_gpu() is None


def test_probe_wmi_invalid_and_empty_payloads_degrade(monkeypatch):
    for wmi in ("", "[]", "null", "{broken"):
        _install(monkeypatch, has_smi=False, wmi=wmi)
        assert probe_gpu() is None


# ---- WMI JSON 解析（纯逻辑） ----

def test_parse_wmi_json_adapterram_null_is_unknown():
    result = parse_wmi_json(json.dumps({"Name": "NVIDIA GeForce RTX 3060",
                                        "AdapterRAM": None, "DriverVersion": "552.22"}))
    assert result["vram_mb"] == 0
    assert result["local_recommended"] is False


def test_parse_wmi_json_picks_largest_nvidia_adapter():
    wmi = json.dumps([
        {"Name": "NVIDIA GeForce GTX 1650", "AdapterRAM": 4294967296, "DriverVersion": "552.22"},
        {"Name": "NVIDIA GeForce RTX 4090", "AdapterRAM": 25757220864, "DriverVersion": "552.22"},
    ])
    assert parse_wmi_json(wmi)["gpu_name"] == "NVIDIA GeForce RTX 4090"


# ---- 空闲显存探测（probe_gpu_memory：独立函数，不改变 probe_gpu 键集） ----

@pytest.fixture(autouse=True)
def _clear_gpu_memory_cache():
    reset_gpu_memory_cache()
    yield
    reset_gpu_memory_cache()


def test_parse_gpu_memory_plain_nounits():
    assert parse_gpu_memory("6144, 8188\n") == {"free_mb": 6144, "total_mb": 8188}


def test_parse_gpu_memory_takes_first_valid_row():
    text = "N/A, N/A\n4096, 8192\n2048, 8192\n"
    assert parse_gpu_memory(text) == {"free_mb": 4096, "total_mb": 8192}


@pytest.mark.parametrize("text", ["", "\n", "N/A, 8188", "6144", "garbage"])
def test_parse_gpu_memory_garbage_returns_none(text):
    assert parse_gpu_memory(text) is None


def test_probe_gpu_memory_uses_runner_and_memory_query(monkeypatch):
    calls = []

    def which(name):
        return "C:/fake/nvidia-smi.exe" if name == "nvidia-smi" else None

    def runner(argv):
        calls.append(argv)
        return "5120, 8188"

    monkeypatch.setattr(hwprobe.shutil, "which", which)
    result = probe_gpu_memory(runner=runner)
    assert result == {"free_mb": 5120, "total_mb": 8188}
    assert calls == [[
        "C:/fake/nvidia-smi.exe", f"--query-gpu={NVIDIA_MEMORY_QUERY}",
        "--format=csv,noheader,nounits"]]


def test_probe_gpu_memory_default_path_via_subprocess(monkeypatch):
    _install(monkeypatch, smi="5120, 8188")
    assert probe_gpu_memory() == {"free_mb": 5120, "total_mb": 8188}


def test_probe_gpu_memory_missing_nvidia_smi_returns_none(monkeypatch):
    calls = []
    monkeypatch.setattr(
        hwprobe.shutil, "which",
        lambda name: calls.append(name) or None)
    assert probe_gpu_memory(runner=lambda argv: "1, 2") is None
    assert calls == ["nvidia-smi"]


def test_probe_gpu_memory_runner_failure_returns_none(monkeypatch):
    monkeypatch.setattr(
        hwprobe.shutil, "which",
        lambda name: "C:/fake/nvidia-smi.exe" if name == "nvidia-smi" else None)
    assert probe_gpu_memory(runner=lambda argv: None) is None
    assert probe_gpu_memory(runner=lambda argv: "") is None

    def boom(argv):
        raise OSError("boom")

    assert probe_gpu_memory(runner=boom) is None


def test_probe_gpu_memory_cache_ttl_and_refresh(monkeypatch):
    now = [100.0]
    calls = []

    def which(name):
        return "C:/fake/nvidia-smi.exe" if name == "nvidia-smi" else None

    def runner(argv):
        calls.append(argv)
        return f"{5120 + len(calls)}, 8188"

    monkeypatch.setattr(hwprobe.shutil, "which", which)
    clock = lambda: now[0]  # noqa: E731

    first = probe_gpu_memory(runner=runner, clock=clock)
    assert first == {"free_mb": 5121, "total_mb": 8188}
    assert len(calls) == 1

    # TTL 内命中缓存
    now[0] += GPU_MEMORY_CACHE_TTL - 0.5
    assert probe_gpu_memory(runner=runner, clock=clock) == first
    assert len(calls) == 1

    # TTL 过期重新探测
    now[0] += 1.0
    second = probe_gpu_memory(runner=runner, clock=clock)
    assert second == {"free_mb": 5122, "total_mb": 8188}
    assert len(calls) == 2

    # use_cache=False 强制探测
    third = probe_gpu_memory(runner=runner, clock=clock, use_cache=False)
    assert third == {"free_mb": 5123, "total_mb": 8188}
    assert len(calls) == 3


def test_probe_gpu_memory_caches_failure_within_ttl(monkeypatch):
    now = [50.0]
    calls = []

    def which(name):
        return "C:/fake/nvidia-smi.exe" if name == "nvidia-smi" else None

    def runner(argv):
        calls.append(argv)
        return None

    monkeypatch.setattr(hwprobe.shutil, "which", which)
    clock = lambda: now[0]  # noqa: E731
    assert probe_gpu_memory(runner=runner, clock=clock) is None
    assert probe_gpu_memory(runner=runner, clock=clock) is None
    assert len(calls) == 1
    now[0] += GPU_MEMORY_CACHE_TTL + 0.1
    assert probe_gpu_memory(runner=runner, clock=clock) is None
    assert len(calls) == 2


def test_probe_gpu_unchanged_does_not_run_memory_query(monkeypatch):
    calls = _install(monkeypatch)
    result = probe_gpu()
    assert set(result) == KEYS
    runs = [payload for kind, payload in calls if kind == "run"]
    assert all(NVIDIA_MEMORY_QUERY not in " ".join(argv) for argv in runs)


# 纯逻辑核心层（无 Qt）：快门禁 pytest -m core（2026-12-18 分层）
pytestmark = pytest.mark.core
