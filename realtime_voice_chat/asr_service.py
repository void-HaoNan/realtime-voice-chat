# -*- coding: utf-8 -*-
"""本地语音转写服务（faster-whisper / Qwen3-ASR）的生命周期管理：探测、拉起、状态文件、只杀自己拉起的进程。

与 ``tts_service.GptSovitsServiceManager`` 同一套所有权语义，但服务端是应用自带的
HTTP 工作进程（``realtime_voice_chat.asr_worker`` / ``qwen3_asr_worker``）：

- 端口已有健康的本地转写服务（无论谁拉起）→ ``state="running"``，``owned`` 仅在
  状态文件声明 owned 且 pid 存活时才是 True；
- 依赖缺失（``faster_whisper`` 未安装/未随包）→ ``not_installed``；
- 模型缺失 → ``model_missing``；模型发现覆盖显式目录、环境变量、配置目录、
  ``%LOCALAPPDATA%`` 下的应用与 AIVideoStudio 缓存（HuggingFace snapshot 布局）；
- 已安装且模型就绪、但端口未监听（connection refused）→ ``stopped``；
- 超时/异常响应等意外探测错误 → ``probe_failed``（reason 带 URL 与原因）。

顶层只 import 标准库（以及同包仅标准库的 tts 的 loopback 助手），Qt-free；设置进程
可以直接构造本管理器读取状态（不会写回配置，也不会杀不是自己拉起的进程）。
"""
from __future__ import annotations

import errno
import importlib.util
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from .tts import build_url_opener, is_loopback_url

__all__ = [
    "APP_DIR_NAME",
    "BACKEND_QWEN3",
    "BACKEND_WHISPER",
    "DEFAULT_URL",
    "QWEN3_DEFAULT_URL",
    "QWEN3_STATE_FILE_NAME",
    "LocalAsrServiceManager",
    "STATE_FILE_NAME",
    "VALID_STATES",
    "default_url_for_backend",
    "find_local_asr_model",
    "find_qwen3_asr_model",
    "normalize_local_asr_backend",
    "probe_local_asr",
    "state_file_name_for_backend",
]

BACKEND_WHISPER = "whisper"
BACKEND_QWEN3 = "qwen3"
LOCAL_ASR_BACKENDS = (BACKEND_WHISPER, BACKEND_QWEN3)
DEFAULT_URL = "http://127.0.0.1:8001"
QWEN3_DEFAULT_URL = "http://127.0.0.1:8002"
STATE_FILE_NAME = "voice-asr-service.json"
QWEN3_STATE_FILE_NAME = "voice-qwen3-asr-service.json"
APP_DIR_NAME = "dsh-pet-standalone"
VALID_STATES = (
    "running",
    "starting",
    "stopped",
    "failed",
    "not_installed",
    "model_missing",
    "probe_failed",
)

REASON_NOT_INSTALLED = "未安装本地语音转写组件（faster-whisper）"
REASON_NOT_INSTALLED_QWEN3 = "未安装本地语音转写组件（Qwen3-ASR：torch / transformers / qwen-asr）"
REASON_MODEL_MISSING = "缺少本地语音转写模型，请下载模型或在设置中指定模型目录"
REASON_MODEL_MISSING_QWEN3 = "缺少本地 Qwen3-ASR 模型，请下载模型或在设置中指定模型目录"


def normalize_local_asr_backend(backend) -> str:
    """本地转写后端归一：qwen3 → qwen3，其余（含空/未知）→ whisper。"""
    value = str(backend or "").strip().lower()
    return BACKEND_QWEN3 if value == BACKEND_QWEN3 else BACKEND_WHISPER


def default_url_for_backend(backend) -> str:
    return QWEN3_DEFAULT_URL if normalize_local_asr_backend(backend) == BACKEND_QWEN3 else DEFAULT_URL


def state_file_name_for_backend(backend) -> str:
    if normalize_local_asr_backend(backend) == BACKEND_QWEN3:
        return QWEN3_STATE_FILE_NAME
    return STATE_FILE_NAME


REASON_STOPPED = "本地语音转写服务已安装但未启动"
REASON_STARTING = "本地语音转写服务正在启动（模型加载中）"
REASON_FAILED = "本地语音转写服务启动失败"

_TERMINATE_WAIT_S = 5.0
_STARTING_STALE_S = 300.0


# ------------------------------------------------------------------ 路径与模型发现


def _default_config_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home())
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path.home() / ".config"
    return base / APP_DIR_NAME


def _model_bin_in(directory) -> str:
    try:
        path = Path(directory)
        if (path / "model.bin").is_file():
            return str(path)
    except (OSError, TypeError, ValueError):
        pass
    return ""


def _snapshot_model_in(root) -> str:
    try:
        root = Path(root)
        hits = sorted(root.glob("snapshots/*/model.bin"))
    except (OSError, TypeError, ValueError):
        hits = []
    for hit in hits:
        try:
            if hit.is_file():
                return str(hit.parent)
        except OSError:
            continue
    return ""


def _search_models_root(root) -> str:
    try:
        root = Path(root)
        if not root.is_dir():
            return ""
    except (OSError, TypeError, ValueError):
        return ""
    hit = _model_bin_in(root)
    if hit:
        return hit
    for sub in ("faster-whisper", "faster_whisper",
                "models/faster-whisper", "models/faster_whisper"):
        hit = _model_bin_in(root / sub)
        if hit:
            return hit
    hit = _snapshot_model_in(root)
    if hit:
        return hit
    try:
        entries = sorted(root.iterdir(), key=lambda item: item.name.lower())
    except OSError:
        return ""
    for entry in entries:
        try:
            if not entry.is_dir():
                continue
        except OSError:
            continue
        if "whisper" in entry.name.lower():
            hit = _model_bin_in(entry)
            if hit:
                return hit
            hit = _snapshot_model_in(entry)
            if hit:
                return hit
    return ""


def _model_dir_from_candidate(candidate) -> str:
    if not candidate:
        return ""
    raw = str(candidate).strip()
    if not raw:
        return ""
    try:
        path = Path(os.path.expanduser(raw))
        if path.is_file():
            if path.name.lower() == "model.bin":
                return str(path.parent)
            return ""
        if not path.is_dir():
            return ""
    except (OSError, ValueError):
        return ""
    return _search_models_root(path)


def _is_qwen3_model_dir(directory) -> bool:
    """目录是否是 Qwen3-ASR 模型目录（config.json 声明 qwen3_asr + 有模型权重）。"""
    try:
        path = Path(directory)
        if not path.is_dir():
            return False
        has_weights = False
        try:
            for entry in path.iterdir():
                if entry.is_file() and (
                        entry.suffix.lower() == ".safetensors"
                        or entry.name.lower() in ("model.bin", "pytorch_model.bin")
                        or entry.name.endswith(".safetensors.index.json")):
                    has_weights = True
                    break
        except OSError:
            return False
        if not has_weights:
            return False
        try:
            raw = json.loads((Path(directory) / "config.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        if isinstance(raw, dict):
            model_type = str(raw.get("model_type") or "").lower()
            archs = " ".join(str(item).lower() for item in (raw.get("architectures") or []))
            if model_type == "qwen3_asr" or "qwen3asr" in archs:
                return True
        return "qwen3" in path.name.lower()
    except (OSError, TypeError, ValueError):
        return False


def _qwen3_model_under(root) -> str:
    """在候选根目录下找 Qwen3-ASR 模型（直接目录 / asr 子目录 / qwen 子目录 / HF 快照）。"""
    if not root:
        return ""
    try:
        base = Path(os.path.expanduser(str(root).strip()))
        if not base.is_dir():
            return ""
    except (OSError, TypeError, ValueError):
        return ""
    if _is_qwen3_model_dir(base):
        return str(base)
    candidates: list[Path] = [base / "asr"]
    try:
        children = sorted(base.iterdir(), key=lambda item: item.name.lower())
    except OSError:
        children = []
    candidates.extend(children)
    # HuggingFace 缓存布局：models--Qwen--Qwen3-ASR-0.6B/snapshots/<rev>/
    for child in children:
        try:
            snapshots = child / "snapshots"
            if snapshots.is_dir():
                candidates.extend(sorted(snapshots.iterdir(), key=lambda item: item.name.lower()))
        except OSError:
            continue
    for candidate in candidates:
        try:
            if not candidate.is_dir():
                continue
        except OSError:
            continue
        if _is_qwen3_model_dir(candidate):
            return str(candidate)
    return ""


def find_qwen3_asr_model(model_dir: str = "", *, config_dir: str = "",
                         service_dir: str = "") -> str:
    """按优先级找本地 Qwen3-ASR 模型目录；找不到返回空串。"""
    roots: list = []
    explicit = str(model_dir or "").strip()
    if explicit:
        roots.append(explicit)
    env_dir = os.environ.get("LOCAL_QWEN3_ASR_MODEL_DIR", "").strip()
    if env_dir:
        roots.append(env_dir)
    config_root = (Path(config_dir) if str(config_dir or "").strip()
                   else _default_config_dir())
    roots.extend((config_root / "models" / "qwen3-asr",
                  config_root / "models" / "qwen3_asr",
                  config_root / "models"))
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        roots.append(Path(local_app_data) / APP_DIR_NAME / "models")
    service_dir_raw = str(service_dir or "").strip()
    if service_dir_raw:
        roots.extend((service_dir_raw, Path(service_dir_raw) / "models"))
    for root in roots:
        hit = _qwen3_model_under(root)
        if hit:
            return hit
    return ""


def find_local_asr_model(model_dir: str = "", *, config_dir: str = "",
                         service_dir: str = "", backend: str = BACKEND_WHISPER) -> str:
    """按优先级找本地识别模型目录；backend 决定引擎（whisper / qwen3）。"""
    if normalize_local_asr_backend(backend) == BACKEND_QWEN3:
        return find_qwen3_asr_model(
            model_dir, config_dir=config_dir, service_dir=service_dir)
    if model_dir:
        hit = _model_dir_from_candidate(model_dir)
        if hit:
            return hit
    env_dir = os.environ.get("LOCAL_ASR_MODEL_DIR", "").strip()
    if env_dir:
        hit = _model_dir_from_candidate(env_dir)
        if hit:
            return hit
    config_root = (Path(config_dir) if str(config_dir or "").strip()
                   else _default_config_dir())
    for candidate in (config_root / "models" / "faster-whisper",
                      config_root / "models" / "faster_whisper",
                      config_root / "models",
                      config_root):
        hit = _model_dir_from_candidate(candidate)
        if hit:
            return hit
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        for candidate in (Path(local_app_data) / APP_DIR_NAME / "models",
                          Path(local_app_data) / "AIVideoStudio" / "cache" / "models"):
            hit = _model_dir_from_candidate(candidate)
            if hit:
                return hit
    if service_dir:
        hit = _model_dir_from_candidate(service_dir)
        if hit:
            return hit
        hit = _model_dir_from_candidate(Path(service_dir) / "models")
        if hit:
            return hit
    return ""


# ------------------------------------------------------------------ 通用小工具


def _split_host_port(url: str) -> tuple[str, int]:
    raw = str(url or "").strip() or DEFAULT_URL
    try:
        parsed = urlparse(raw if "://" in raw else f"http://{raw}")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port
    except ValueError:
        return "127.0.0.1", 8001
    if port is None:
        port = 443 if parsed.scheme == "https" else 8001
    return host, int(port)


def _poll_exit(proc) -> int | None:
    poll = getattr(proc, "poll", None)
    if poll is None:
        return None
    try:
        return poll()
    except Exception:  # noqa: BLE001 - 替身/边界对象异常视为仍在跑
        return None


def _proc_alive(proc) -> bool:
    if proc is None:
        return False
    return _poll_exit(proc) is None


def _pid_alive(pid) -> bool:
    """跨平台判断 pid 是否存活（Windows 不走 os.kill(pid, 0)——那会 TerminateProcess）。"""
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_int <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, pid_int)  # QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return int(code.value) == 259  # STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001 - 探测失败走 POSIX 分支/返回 False
            pass
    try:
        os.kill(pid_int, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _is_recent(stamp, max_age_s: float) -> bool:
    if not isinstance(stamp, str) or not stamp.strip():
        return True
    try:
        parsed = time.mktime(time.strptime(stamp.strip(), "%Y-%m-%d %H:%M:%S"))
    except (ValueError, OverflowError):
        return True
    return abs(time.time() - parsed) <= float(max_age_s)


def _parse_json(body: bytes):
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (UnicodeDecodeError, ValueError):
        return None


def _extract_error(data, fallback: str) -> str:
    if isinstance(data, dict):
        for key in ("error", "message", "detail", "reason"):
            value = data.get(key)
            if value:
                return str(value)[:300]
    return fallback


def _classify_probe_exception(exc: BaseException) -> tuple[str, str]:
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, ConnectionRefusedError) or isinstance(exc, ConnectionRefusedError):
        return "refused", str(reason)
    if isinstance(reason, (TimeoutError, socket.timeout)) or isinstance(
            exc, (TimeoutError, socket.timeout)):
        return "timeout", str(reason)
    errno_value = getattr(reason, "errno", None)
    winerror = getattr(reason, "winerror", None)
    if errno_value == errno.ECONNREFUSED or winerror == 10061:
        return "refused", str(reason)
    if errno_value == errno.ETIMEDOUT:
        return "timeout", str(reason)
    detail = str(reason).strip() or type(reason).__name__
    return "error", f"{type(reason).__name__}: {detail}"


def _normalize_health(raw) -> dict:
    if isinstance(raw, dict):
        if "healthy" in raw:
            out = dict(raw)
            out.setdefault("kind", "ok" if out.get("healthy") else "error")
            out.setdefault("status", None)
            out.setdefault("data", None)
            out.setdefault("error", "")
            return out
        ok = raw.get("ok")
        healthy = bool(ok) and raw.get("ready", True) is not False
        return {
            "healthy": healthy,
            "kind": "ok" if healthy else "http",
            "status": 200 if healthy else 503,
            "data": raw,
            "error": "" if healthy else str(raw.get("error") or "服务未就绪"),
        }
    if raw is True:
        return {"healthy": True, "kind": "ok", "status": 200, "data": {}, "error": ""}
    if raw is False or raw is None:
        return {"healthy": False, "kind": "refused", "status": None, "data": None, "error": ""}
    return {"healthy": False, "kind": "error", "status": None, "data": None,
            "error": f"未知探测结果：{raw!r}"}


# ------------------------------------------------------------------ 管理器


class LocalAsrServiceManager:
    """本地语音转写服务管理器（非 QObject；主进程与设置进程都可构造）。"""

    def __init__(self, *, service_dir: str = "", url: str = "",
                 status_path: str = "", model_dir: str = "", model: str = "",
                 device: str = "auto", config_dir: str = "", log=print,
                 language: str = "zh", popen=None, health_probe=None,
                 dependency_check=None, probe_timeout: float = 0.6,
                 poll_interval_s: float = 0.5, start_timeout_s: float = 120.0,
                 adopt=None, backend: str = BACKEND_WHISPER, pack_dir: str = ""):
        self._backend = normalize_local_asr_backend(backend)
        self._service_dir = str(service_dir or "").strip()
        self._explicit_pack_dir = str(pack_dir or "").strip()
        self._url = (str(url or "").strip()
                     or default_url_for_backend(self._backend)).rstrip("/")
        self._config_dir = str(config_dir or "").strip()
        self._status_path = (str(status_path or "").strip()
                             or str(self._default_status_path()))
        self._model_dir = str(model_dir or "").strip()
        self._model = str(model or "").strip()
        self._device = str(device or "auto").strip().lower() or "auto"
        self._language = str(language or "zh").strip() or "zh"
        self._log = log if callable(log) else (lambda *_a, **_k: None)
        self._popen = popen or subprocess.Popen
        self._adopt = adopt if callable(adopt) else None
        self._health_probe_impl = health_probe
        self._dependency_check_impl = dependency_check
        self._probe_timeout = max(0.05, float(probe_timeout))
        self._poll_interval_s = max(0.01, float(poll_interval_s))
        self._start_timeout_s = max(0.1, float(start_timeout_s))
        self._lock = threading.RLock()
        self._start_lock = threading.Lock()
        self._proc = None
        self._pid = None
        self._owned = False
        self._monitor_thread: threading.Thread | None = None
        self._monitor_stop = threading.Event()
        self._host, self._port = _split_host_port(self._url)
        self._pack_dir = (self._explicit_pack_dir or self._discover_pack_dir())
        self._pack = self._pack_layout(self._pack_dir)

    # ------------------------------------------------------------------ 服务包（独立运行时）

    def _discover_pack_dir(self) -> str:
        """数据目录下已安装的服务包目录：``<config_dir>/packs/asr-<backend>``。"""
        if not self._config_dir:
            return ""
        return str(Path(self._config_dir) / "packs" / f"asr-{self._backend}")

    @staticmethod
    def _pack_layout(directory: str) -> dict:
        """读取服务包布局：包内 ``manifest.json`` 声明入口，入口文件必须真实存在。"""
        if not directory:
            return {}
        try:
            base = Path(directory)
            if not base.is_dir():
                return {}
            manifest_file = base / "manifest.json"
            if not manifest_file.is_file():
                return {}
            doc = json.loads(manifest_file.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {}
        if not isinstance(doc, dict):
            return {}
        install = doc.get("install") if isinstance(doc.get("install"), dict) else {}
        default_entry = "runtime/python.exe" if os.name == "nt" else "runtime/python"
        entry = str(install.get("entry") or default_entry).replace("\\", "/")
        raw_args = install.get("args")
        if isinstance(raw_args, (list, tuple)) and raw_args:
            args = [str(item) for item in raw_args]
        else:
            args = ["server.py", "--host", "{host}", "--port", "{port}",
                    "--model-dir", "{model_dir}", "--device", "{device}",
                    "--language", "{language}"]
        python_path = base / entry
        try:
            if not python_path.is_file():
                return {}
        except OSError:
            return {}
        return {"python": str(python_path), "args": args, "dir": str(base)}

    # ------------------------------------------------------------------ 默认路径

    def _default_status_path(self) -> Path:
        base = Path(self._config_dir) if self._config_dir else _default_config_dir()
        return base / state_file_name_for_backend(self._backend)

    def _reason_not_installed(self) -> str:
        if self._backend == BACKEND_QWEN3:
            return REASON_NOT_INSTALLED_QWEN3
        return REASON_NOT_INSTALLED

    def _reason_model_missing(self) -> str:
        if self._backend == BACKEND_QWEN3:
            return REASON_MODEL_MISSING_QWEN3
        return REASON_MODEL_MISSING

    def _find_model(self, model_dir: str = "") -> str:
        hit = find_local_asr_model(
            model_dir if model_dir else self._model_dir,
            config_dir=self._config_dir,
            service_dir=self._service_dir,
            backend=self._backend,
        )
        if hit or not self._pack:
            return hit
        models_root = Path(self._pack["dir"]) / "models"
        if self._backend == BACKEND_QWEN3:
            return _qwen3_model_under(models_root)
        return _model_dir_from_candidate(models_root)

    @property
    def status_path(self) -> str:
        return self._status_path

    # ------------------------------------------------------------------ 探测

    def _external_service_present(self) -> bool:
        """配置的服务目录里是否有已安装的本地转写服务入口（不依赖内置 faster-whisper）。"""
        if not self._service_dir:
            return False
        try:
            base = Path(self._service_dir)
            if not base.is_dir():
                return False
            markers = (
                "runtime/python.exe", "runtime/python", "python.exe",
                "asr_server.py", "server.py", "api.py", "start_asr.bat",
                "start_asr.ps1", "start_asr.sh",
            )
            for rel in markers:
                try:
                    if (base / rel).exists():
                        return True
                except OSError:
                    continue
            try:
                return any(base.glob("*asr*.py")) or any(base.glob("*asr*.exe"))
            except OSError:
                return False
        except (OSError, TypeError, ValueError):
            return False

    def _dependency_available(self) -> bool:
        if self._dependency_check_impl is not None:
            try:
                return bool(self._dependency_check_impl())
            except Exception:  # noqa: BLE001
                return False
        if self._pack:
            # 服务包自带独立 Python 运行时与依赖，不看当前解释器里装了没有
            return True
        modules = (("torch", "transformers", "qwen_asr")
                   if self._backend == BACKEND_QWEN3 else ("faster_whisper",))
        try:
            for module in modules:
                if importlib.util.find_spec(module) is None:
                    return False
            return True
        except (ImportError, ValueError, AttributeError):
            return False

    def _http_health_probe(self) -> dict:
        url = f"{self._url}/health"
        req = urllib.request.Request(url, method="GET")
        opener = build_url_opener(url)
        try:
            if opener is not None:
                resp = opener.open(req, timeout=self._probe_timeout)
            else:
                resp = urllib.request.urlopen(req, timeout=self._probe_timeout)
            try:
                status = getattr(resp, "status", None) or resp.getcode()
                body = resp.read(65536)
            finally:
                close = getattr(resp, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:  # noqa: BLE001
                        pass
        except urllib.error.HTTPError as exc:
            status = int(getattr(exc, "code", 0) or 0)
            try:
                body = exc.read(65536)
            except Exception:  # noqa: BLE001
                body = b""
            finally:
                try:
                    exc.close()
                except Exception:  # noqa: BLE001
                    pass
            data = _parse_json(body)
            return {
                "healthy": False,
                "kind": "http",
                "status": status,
                "data": data if isinstance(data, dict) else None,
                "error": _extract_error(data, f"HTTP {status}"),
            }
        except Exception as exc:  # noqa: BLE001 - 探测失败落成可读状态，不冒泡
            kind, detail = _classify_probe_exception(exc)
            return {
                "healthy": False,
                "kind": kind,
                "status": None,
                "data": None,
                "error": detail,
                "exc": exc,
            }
        data = _parse_json(body)
        healthy = (int(status or 0) == 200 and isinstance(data, dict)
                   and data.get("ok") is True and data.get("ready", True) is not False)
        error = "" if healthy else _extract_error(data, f"HTTP {status}")
        return {
            "healthy": healthy,
            "kind": "ok" if healthy else "http",
            "status": int(status or 0),
            "data": data if isinstance(data, dict) else None,
            "error": error,
        }

    def _probe_health(self) -> dict:
        if self._health_probe_impl is not None:
            try:
                raw = self._health_probe_impl(self._url)
            except Exception as exc:  # noqa: BLE001 - 注入探测抛错按探测失败处理
                kind, detail = _classify_probe_exception(exc)
                return {
                    "healthy": False,
                    "kind": kind,
                    "status": None,
                    "data": None,
                    "error": detail,
                    "exc": exc,
                }
            return _normalize_health(raw)
        return self._http_health_probe()

    # ------------------------------------------------------------------ 状态文件

    @staticmethod
    def _now() -> str:
        return time.strftime("%Y-%m-%d %H:%M:%S")

    def _read_status_file(self) -> dict:
        if not self._status_path:
            return {}
        try:
            with open(self._status_path, "r", encoding="utf-8") as handle:
                raw = json.load(handle)
        except (OSError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def _write_status_file(self, state: str, *, pid, owned: bool, reason: str,
                           model_path: str = "", device: str = "") -> None:
        if not self._status_path:
            return
        payload = {
            "state": state,
            "pid": pid,
            "owned": bool(owned),
            "url": self._url,
            "backend": self._backend,
            "reason": str(reason or ""),
            "model_path": str(model_path or ""),
            "device": str(device or self._device),
            "updated_at": self._now(),
        }
        tmp = f"{self._status_path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            parent = os.path.dirname(os.path.abspath(self._status_path))
            os.makedirs(parent, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            last_exc = None
            for _attempt in range(12):
                try:
                    os.replace(tmp, self._status_path)
                    last_exc = None
                    break
                except OSError as exc:
                    last_exc = exc  # Windows 上状态读者瞬开目标文件时 replace 会共享冲突，短暂重试即可
                    time.sleep(0.02)
            if last_exc is not None:
                raise last_exc
        except OSError as exc:
            self._log(f"[语音对话] 本地语音转写状态文件写入失败：{exc}")
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass

    # ------------------------------------------------------------------ 所有权判定

    def _tracked_pid(self):
        if self._proc is None:
            return self._pid
        return self._pid or getattr(self._proc, "pid", None)

    def _tracked_alive(self) -> bool:
        return bool(self._owned and self._proc is not None and _proc_alive(self._proc))

    def _owned_from_file(self, file_info: dict) -> tuple[bool, object]:
        tracked_alive = self._tracked_alive()
        tracked_pid = self._tracked_pid()
        if bool(file_info.get("owned")):
            pid = file_info.get("pid")
            if tracked_alive and (pid is None or pid == tracked_pid):
                return True, tracked_pid
            if pid is not None and _pid_alive(pid):
                return True, pid
        if tracked_alive:
            return True, tracked_pid
        return False, None

    def _starting_owned(self, file_info: dict) -> tuple[bool, object]:
        state = str(file_info.get("state") or "")
        if self._tracked_alive() and state in ("", "starting"):
            return True, self._tracked_pid()
        if state == "starting":
            pid = file_info.get("pid")
            if (pid is not None and _pid_alive(pid)
                    and _is_recent(file_info.get("updated_at"), _STARTING_STALE_S)):
                return bool(file_info.get("owned")), pid
        return False, None

    def _failed_reason(self, file_info: dict) -> str | None:
        if str(file_info.get("state") or "") != "failed":
            return None
        return str(file_info.get("reason") or REASON_FAILED)

    def _make_status(self, state: str, *, owned: bool = False, reason: str = "",
                     dependency: bool | None = None, installed: bool | None = None,
                     model_path: str = "", model_found: bool | None = None,
                     device: str = "", pid=None) -> dict:
        if dependency is None:
            dependency = self._dependency_available()
        if installed is None:
            installed = dependency
        if model_found is None:
            model_found = bool(model_path)
        return {
            "state": state,
            "owned": bool(owned),
            "url": self._url,
            "backend": self._backend,
            "reason": str(reason or ""),
            "installed": bool(installed),
            "dependency": bool(dependency),
            "model_path": str(model_path or ""),
            "model_found": bool(model_found),
            "device": str(device or self._device),
            "pid": pid,
            "updated_at": self._now(),
        }

    # ------------------------------------------------------------------ 公共 API

    def probe(self) -> dict:
        """刷新一次状态（等价于 :meth:`status`）。"""
        return self.status()

    def status(self) -> dict:
        """当前状态快照；**永不抛异常**（探测/文件/依赖异常都收敛成状态字段）。"""
        try:
            return self._status()
        except Exception as exc:  # noqa: BLE001 - 契约要求永不抛
            try:
                dependency = self._dependency_available()
            except Exception:  # noqa: BLE001
                dependency = False
            return self._make_status(
                "probe_failed",
                owned=False,
                reason=f"本地语音转写服务状态检测失败：{type(exc).__name__}: {exc}",
                dependency=dependency,
                installed=dependency,
                model_path="",
                model_found=False,
                device=self._device,
            )

    def _status(self) -> dict:
        dependency = self._dependency_available()
        external = self._external_service_present()
        installed = bool(dependency or external)
        model_path = self._find_model()
        model_found = bool(model_path) or external
        file_info = self._read_status_file()
        health = self._probe_health()

        def make(state: str, **kwargs) -> dict:
            out = self._make_status(
                state, dependency=dependency, installed=installed,
                model_path=model_path, model_found=model_found, **kwargs)
            out["external_service"] = external
            return out

        if health.get("healthy"):
            data = health.get("data") if isinstance(health.get("data"), dict) else {}
            owned, pid = self._owned_from_file(file_info)
            device = str(data.get("device") or self._device)
            return make("running", owned=owned, reason="", device=device, pid=pid)

        if health.get("kind") == "http" and int(health.get("status") or 0) == 503:
            data = health.get("data") if isinstance(health.get("data"), dict) else {}
            error = str(health.get("error") or "").strip()
            loading = data.get("loading")
            is_loading = (loading is True) or (
                loading is None and ("加载中" in error or "loading" in error.lower()))
            if is_loading:
                owned, pid = self._starting_owned(file_info)
                return make("starting", owned=owned, pid=pid,
                            reason="本地语音转写服务正在加载模型")
            return make("failed", owned=False, pid=None,
                        reason=error or "本地语音转写服务加载模型失败")

        starting, start_pid = self._starting_owned(file_info)
        if starting:
            return make("starting", owned=bool(file_info.get("owned")) or self._tracked_alive(),
                        pid=start_pid, reason=REASON_STARTING)

        failed_reason = self._failed_reason(file_info)
        if failed_reason is not None:
            return make("failed", owned=False, pid=None, reason=failed_reason)

        if not installed:
            return make("not_installed", owned=False, pid=None,
                        reason=self._reason_not_installed())
        if not model_found:
            return make("model_missing", owned=False, pid=None,
                        reason=self._reason_model_missing())

        kind = health.get("kind")
        if kind == "refused":
            if external and not dependency:
                return make(
                    "stopped", owned=False, pid=None,
                    reason="检测到本地语音转写服务目录但服务未启动，请启动服务或留空改用随包组件")
            return make("stopped", owned=False, pid=None, reason=REASON_STOPPED)
        detail = str(health.get("error") or "").strip()
        if kind == "timeout" and is_loopback_url(self._url):
            # Windows 上连接本机未监听端口可能表现为 SYN 超时而非 refused：
            # 未持有自有进程/状态文件也未声明启动中时，按「未启动」如实展示。
            if external and not dependency:
                return make(
                    "stopped", owned=False, pid=None,
                    reason="检测到本地语音转写服务目录但服务未启动，请启动服务或留空改用随包组件")
            return make("stopped", owned=False, pid=None,
                        reason="本地语音转写服务未启动（连接超时）")
        if kind == "timeout":
            reason = f"本地语音转写服务探测超时（{self._url}）"
        else:
            reason = f"本地语音转写服务探测失败（{self._url}）"
        if detail:
            reason = f"{reason}：{detail}"
        return make("probe_failed", owned=False, pid=None, reason=reason)

    def ensure_running(self) -> dict:
        """确保服务在跑：已运行返回状态；不可用抛 RuntimeError；否则拉起并返回 starting。"""
        with self._start_lock:
            current = self.status()
            state = current["state"]
            if state == "running":
                return current
            if state == "starting":
                return current
            if state in ("not_installed", "model_missing", "probe_failed"):
                raise RuntimeError(current["reason"] or "本地语音转写服务不可用")
            if state == "failed":
                if self._tracked_alive():
                    raise RuntimeError(current["reason"] or REASON_FAILED)
                # 上次失败进程已不在：允许重试拉起
            if not self._host or not self._port:
                raise RuntimeError(f"本地语音转写服务地址无效：{self._url}")
            if not is_loopback_url(self._url):
                raise RuntimeError(f"本地语音转写服务地址不是本机地址：{self._url}")
            if not current["dependency"]:
                if current.get("external_service"):
                    raise RuntimeError(
                        current.get("reason")
                        or "检测到本地语音转写服务目录但服务未启动，请启动服务或留空改用随包组件")
                raise RuntimeError(self._reason_not_installed())
            model_path = current["model_path"] or self._find_model()
            if not model_path:
                raise RuntimeError(self._reason_model_missing())

            with self._lock:
                # 清掉已退出的旧句柄，避免状态文件/owned 残留
                if self._proc is not None and not _proc_alive(self._proc):
                    self._proc = None
                    self._pid = None
                    self._owned = False
                self._monitor_stop = threading.Event()
                stop_event = self._monitor_stop

            cmd = self._build_command(model_path)
            kwargs = self._build_popen_kwargs()
            self._log(f"[语音对话] 启动本地语音转写服务：{' '.join(cmd)}")
            try:
                proc = self._popen(cmd, **kwargs)
                if self._adopt is not None:
                    try:
                        self._adopt(proc)
                    except Exception:  # noqa: BLE001 - 收养失败不阻断服务启动
                        self._log("[语音对话] 本地语音转写子进程收养钩子失败（不影响启动）")
            except Exception as exc:  # noqa: BLE001 - 启动失败写状态并让调用方看到原因
                reason = f"本地语音转写服务启动失败：{type(exc).__name__}: {exc}"
                self._write_status_file("failed", pid=None, owned=False, reason=reason,
                                        model_path=model_path, device=self._device)
                self._log(f"[语音对话] {reason}")
                raise RuntimeError(reason) from exc

            pid = getattr(proc, "pid", None)
            with self._lock:
                self._proc = proc
                self._pid = pid
                self._owned = True
            self._write_status_file("starting", pid=pid, owned=True,
                                    reason=REASON_STARTING, model_path=model_path,
                                    device=self._device)
            monitor = threading.Thread(
                target=self._monitor, args=(proc, pid, model_path, stop_event),
                name="local-asr-monitor", daemon=True)
            with self._lock:
                self._monitor_thread = monitor
            monitor.start()
            return self.status()

    def stop_owned(self) -> None:
        """只终止本管理器自己拉起的进程；外部进程/状态文件里的他人 pid 一律不碰。"""
        with self._lock:
            proc = self._proc if self._owned else None
            self._proc = None
            self._pid = None
            self._owned = False
            self._monitor_stop.set()
            thread = self._monitor_thread
        if proc is None:
            return
        self._terminate_proc(proc)
        self._write_status_file("stopped", pid=None, owned=False,
                                reason="本地语音转写服务已停止",
                                model_path=self._model_path_hint(), device=self._device)
        self._log("[语音对话] 已停止本地语音转写服务")
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(0.5)
            except Exception:  # noqa: BLE001
                pass
        with self._lock:
            if self._monitor_thread is thread:
                self._monitor_thread = None

    def refresh_owned(self) -> bool:
        """检查本管理器持有的子进程是否仍存活；已退出则落 failed 状态。"""
        with self._lock:
            proc = self._proc if self._owned else None
            if proc is None:
                return False
            if _proc_alive(proc):
                return True
            self._proc = None
            self._pid = None
            self._owned = False
            self._monitor_stop.set()
        reason = "本地语音转写服务进程已退出"
        self._write_status_file("failed", pid=None, owned=False, reason=reason,
                                model_path=self._model_path_hint(), device=self._device)
        self._log(f"[语音对话] {reason}")
        return False

    def shutdown(self) -> None:
        self.stop_owned()

    # ------------------------------------------------------------------ 启动与监控

    def _model_path_hint(self) -> str:
        file_info = self._read_status_file()
        hint = str(file_info.get("model_path") or "").strip()
        if hint:
            return hint
        return self._find_model()

    def _build_command(self, model_path: str) -> list[str]:
        if self._pack:
            values = {
                "{host}": self._host or "127.0.0.1",
                "{port}": str(self._port or 8001),
                "{model_dir}": str(model_path),
                "{device}": self._device,
                "{language}": self._language,
            }
            args: list[str] = []
            for arg in self._pack.get("args") or []:
                text = str(arg)
                for token, value in values.items():
                    text = text.replace(token, value)
                args.append(text)
            return [str(self._pack["python"]), *args]
        args = [
            "--engine", self._backend,
            "--host", self._host or "127.0.0.1",
            "--port", str(self._port or 8001),
            "--model-dir", str(model_path),
            "--device", self._device,
            "--language", self._language,
        ]
        if getattr(sys, "frozen", False):
            return [sys.executable, "--local-asr-service", *args]
        return [sys.executable, "-m", "pet", "--local-asr-service", *args]

    def _working_dir(self) -> str | None:
        if self._pack:
            candidate = str(self._pack["dir"])
        elif getattr(sys, "frozen", False):
            candidate = os.path.dirname(os.path.abspath(sys.executable))
        else:
            candidate = str(Path(__file__).resolve().parent.parent)
        return candidate if candidate and os.path.isdir(candidate) else None

    def _build_popen_kwargs(self) -> dict:
        env = os.environ.copy()
        frozen = bool(getattr(sys, "frozen", False))
        repo_root = str(Path(__file__).resolve().parent.parent)
        if self._pack:
            # 独立运行时隔离：不吃仓库 PYTHONPATH / 用户 site-packages
            env.pop("PYTHONPATH", None)
            env["PYTHONNOUSERSITE"] = "1"
        elif not frozen:
            current = env.get("PYTHONPATH", "")
            parts = [part for part in current.split(os.pathsep) if part]
            if repo_root not in parts:
                env["PYTHONPATH"] = repo_root + (
                    os.pathsep + current if current else "")
        kwargs = {
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        cwd = self._working_dir()
        if cwd:
            kwargs["cwd"] = cwd
        if os.name == "nt":
            kwargs["creationflags"] = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return kwargs

    def _monitor(self, proc, pid, model_path: str, stop_event: threading.Event) -> None:
        deadline = time.monotonic() + self._start_timeout_s
        while not stop_event.is_set():
            if not _proc_alive(proc):
                exit_code = _poll_exit(proc)
                detail = (f"进程已退出（退出码 {exit_code}）" if exit_code is not None
                          else "进程已退出")
                self._fail_start(proc, f"本地语音转写服务启动失败：{detail}", stop_event,
                                 model_path=model_path)
                return
            health = self._probe_health()
            if stop_event.is_set():
                return
            if health.get("healthy"):
                with self._lock:
                    if self._proc is proc and not stop_event.is_set():
                        self._write_status_file("running", pid=pid, owned=True, reason="",
                                                model_path=model_path, device=self._device)
                self._log(f"[语音对话] 本地语音转写服务就绪：{self._url}（pid {pid}）")
                return
            if health.get("kind") == "http":
                data = health.get("data") if isinstance(health.get("data"), dict) else {}
                error = str(health.get("error") or "").strip()
                loading = data.get("loading")
                is_loading = (loading is True) or (
                    loading is None and ("加载中" in error or "loading" in error.lower()))
                if not is_loading:
                    self._fail_start(proc, error or "本地语音转写服务加载模型失败",
                                     stop_event, terminate=True, model_path=model_path)
                    return
            if time.monotonic() >= deadline:
                self._fail_start(
                    proc,
                    f"本地语音转写服务启动超时（{self._start_timeout_s:g} 秒）",
                    stop_event, terminate=True, model_path=model_path)
                return
            stop_event.wait(self._poll_interval_s)

    def _fail_start(self, proc, reason: str, stop_event: threading.Event, *,
                    terminate: bool = False, model_path: str = "") -> None:
        with self._lock:
            if stop_event.is_set():
                return
            if self._proc is proc:
                self._proc = None
                self._pid = None
                self._owned = False
                self._write_status_file("failed", pid=None, owned=False, reason=reason,
                                        model_path=model_path or self._model_path_hint(),
                                        device=self._device)
        self._log(f"[语音对话] {reason}")
        if terminate and proc is not None:
            self._terminate_proc(proc)

    @staticmethod
    def _terminate_proc(proc) -> None:
        terminate = getattr(proc, "terminate", None)
        if callable(terminate):
            try:
                terminate()
            except Exception:  # noqa: BLE001
                pass
        wait = getattr(proc, "wait", None)
        if callable(wait):
            try:
                wait(timeout=_TERMINATE_WAIT_S)
                return
            except Exception:  # noqa: BLE001
                pass
        kill = getattr(proc, "kill", None)
        if callable(kill):
            try:
                kill()
            except Exception:  # noqa: BLE001
                pass
        if callable(wait):
            try:
                wait(timeout=_TERMINATE_WAIT_S)
            except Exception:  # noqa: BLE001
                pass


def probe_local_asr(config, *, status_path: str = "", config_dir: str = "") -> dict:
    """从配置对象/字典构造管理器并返回一次状态快照（设置页可直接消费）。"""
    def get(key: str, default=None):
        if config is None:
            return default
        if isinstance(config, dict):
            value = config.get(key, default)
        else:
            getter = getattr(config, "get", None)
            if callable(getter):
                try:
                    value = getter(key, default)
                except TypeError:
                    value = getter(key)
            else:
                value = getattr(config, key, default)
        return default if value is None else value

    if not config_dir:
        dir_attr = getattr(config, "dir", None)
        if dir_attr:
            config_dir = str(dir_attr)
    backend = normalize_local_asr_backend(get("voice_chat_asr_backend", BACKEND_WHISPER))
    manager = LocalAsrServiceManager(
        service_dir=str(get("voice_chat_asr_service_dir", "") or ""),
        url=str(get("voice_chat_asr_url", "") or ""),
        status_path=status_path,
        model_dir=str(get("voice_chat_asr_model_dir", "") or ""),
        model=str(get("voice_chat_asr_model", "") or ""),
        device=str(get("voice_chat_asr_device", "auto") or "auto"),
        config_dir=config_dir,
        language=str(get("voice_chat_asr_language", "zh") or "zh"),
        backend=backend,
    )
    return manager.status()
