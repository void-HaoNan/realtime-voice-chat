# -*- coding: utf-8 -*-
"""本地 douyinLive 服务生命周期管理（随桌宠启停、状态可读、绝不接管外部进程）。

所有权语义与 tts_service.GptSovitsServiceManager 同规：
- /health 已在响应 → state=running / owned=False：这是用户自己启动的服务，桌宠只当
  客户端，`stop_owned()` 对它是 no-op，绝不杀。
- 未在跑且能找到 douyinLive 可执行文件 → 后台守护线程 Popen（cwd=exe 目录，
  Windows 加 CREATE_NO_WINDOW）→ starting → 轮询 /health 就绪 → running / owned=True。
  只有 owned=True 的进程才允许 terminate。
- 可执行文件查找顺序：配置覆盖（voice_chat_danmaku_douyinlive_dir）→
  D:\\douyinLive\\douyinLive.exe → PATH。
- 状态文件（主进程唯一写者）每次迁移 tmp+os.replace 原子落盘；构造时只读回展示字段，
  进程重启后所有权必然丢失 → 一律 owned=False、pid=None，绝不杀非本次启动的进程。

顶层只 import stdlib；Popen/HTTP health/文件都是可注入边界（`popen=` / `probe=`）。
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import shutil
import subprocess
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urljoin, urlparse
from urllib.request import ProxyHandler, Request, build_opener

#: 默认服务地址（douyinLive 默认端口 1088）
DEFAULT_URL = "http://127.0.0.1:1088"
#: 默认安装目录（Windows 实机约定；非 Windows 不猜路径，交给配置/PATH）
DEFAULT_DOUYINLIVE_DIR = r"D:\douyinLive" if os.name == "nt" else ""
#: 状态文件名（与 tts_service 的 voice-tts-service.json 同目录范式）
STATUS_FILE_NAME = "voice-douyinlive-service.json"
#: 抖音扫码账号 ID 的钥匙串引用（不进 config.json）
DOUYIN_ACCOUNT_REF = "voice_chat/douyin_account_id"
#: 中台（大肥鱼直播控制台）配置的外部引用路径：只读其中的 douyin_room_id 作房间号便利来源
TAIA_CONFIG_PATH = r"D:\大肥鱼直播控制台\data\config.json" if os.name == "nt" else ""
#: 扫码 HTTP 接口超时
_LOGIN_HTTP_TIMEOUT_S = 10.0
#: 扫码等待时缺省轮询秒数（接口没给 retry_after_seconds 时兜底）
_DEFAULT_RETRY_AFTER_S = 2.0
#: 健康检查超时与探测间隔
_HEALTH_TIMEOUT_S = 1.5
#: 合法的状态集合（状态文件读取时用于校验）
_STATES = ("starting", "running", "stopped", "failed")
#: 终止子进程时先礼后兵的等待秒数
_TERMINATE_WAIT_S = 5.0
#: stop_owned 等待启动线程退出的有界秒数
_STOP_JOIN_TIMEOUT_S = 0.5


def _exe_name() -> str:
    return "douyinLive.exe" if os.name == "nt" else "douyinLive"


def _default_popen(cmd, **kwargs):
    """默认 Popen 包装：stdio 全 DEVNULL，避免隐藏控制台的管道被写满卡死。"""
    kwargs.setdefault("stdin", subprocess.DEVNULL)
    kwargs.setdefault("stdout", subprocess.DEVNULL)
    kwargs.setdefault("stderr", subprocess.DEVNULL)
    return subprocess.Popen(cmd, **kwargs)


def _default_http_runner(method: str, url: str, payload=None):
    """默认 HTTP 调用：本机回环绕过系统代理，返回 (status, dict|bytes|None)。

    传输失败/连接被拒返回 (0, None)，由调用方映射成中文提示。
    """
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = Request(url, data=data, headers=headers, method=str(method or "GET"))
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(request, timeout=_LOGIN_HTTP_TIMEOUT_S) as resp:
            status = int(getattr(resp, "status", None) or resp.getcode() or 0)
            body = resp.read()
    except HTTPError as exc:
        status = int(exc.code or 0)
        try:
            body = exc.read()
        except Exception:  # noqa: BLE001 - 错误体读取失败按空处理
            body = b""
    except (URLError, OSError, ValueError):
        return 0, None
    try:
        parsed = json.loads(body.decode("utf-8", "ignore"))
    except (ValueError, AttributeError):
        parsed = body if isinstance(body, (bytes, bytearray)) else None
    return status, parsed


def read_douyin_room_id(path=None) -> str:
    """只读中台配置里的 ``douyin_room_id``（缺失/不可读/为 0 返回空串）。

    其他字段（例如第三方平台 cookie）一律不读入调用方、不写日志。
    """
    config_path = TAIA_CONFIG_PATH if path is None else str(path)
    if not config_path:
        return ""
    try:
        with open(config_path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError):
        return ""
    if not isinstance(raw, dict):
        return ""
    value = raw.get("douyin_room_id")
    if isinstance(value, bool) or value in (None, ""):
        return ""
    text = str(value).strip()
    if not text or text == "0":
        return ""
    return text


def auto_config_douyin(config, secrets=None, account_id: str = "", *,
                       room_id: str | None = None, room_id_path=None,
                       save: bool = True) -> dict:
    """抖音扫码成功后的一键自动配置（纯逻辑，可注入 config/secrets/房间来源）。

    - account_id → 钥匙串 ``voice_chat/douyin_account_id``；
    - 房间号优先用传入值/中台配置的 ``douyin_room_id``（只读外部引用），没有则留空
      给用户填一次（不伪造）；
    - 自动设 `platform=douyin`、`danmaku_enabled=True`，调用 ``config.save()``。
    """
    result = {
        "ok": False,
        "platform": "douyin",
        "room_id": "",
        "room_id_missing": True,
        "room_id_detected": "",
        "account_saved": False,
        "saved": False,
        "detail": "",
    }
    account = str(account_id or "").strip()
    if not account:
        result["detail"] = "扫码成功但没拿到账号标识：请重试扫码"
        return result
    if secrets is None:
        raise ValueError(
            "auto_config_douyin 需要注入 secrets（get/set 协议，例如 pet.tts_secrets）")
    from .secrets import require_secrets

    secrets = require_secrets(secrets)

    detected = (str(room_id).strip() if room_id is not None
                else read_douyin_room_id(room_id_path))
    existing = str(config.get("voice_chat_danmaku_room_id", "") or "").strip()
    effective = detected or existing

    config.set("voice_chat_danmaku_platform", "douyin")
    config.set("voice_chat_danmaku_enabled", True)
    if detected:
        config.set("voice_chat_danmaku_room_id", detected)

    account_saved = bool(secrets.set(DOUYIN_ACCOUNT_REF, account))
    saved = False
    if save:
        save_fn = getattr(config, "save", None)
        if callable(save_fn):
            try:
                saved = bool(save_fn())
            except Exception:  # noqa: BLE001 - 保存失败只降级为如实提示
                saved = False
    room_missing = not effective
    if room_missing:
        detail = "抖音已就绪：还差直播间号，填一次直播间号即可"
    else:
        detail = f"抖音已就绪：房间 {effective}"
    if account_saved:
        detail += "，登录态已保存"
    else:
        detail += "，登录态没能保存上（重启后需重新扫码）"
    if save and not saved and callable(getattr(config, "save", None)):
        detail += "；配置没能保存到磁盘"
    result.update({
        "ok": True,
        "room_id": effective,
        "room_id_missing": room_missing,
        "room_id_detected": detected,
        "account_saved": account_saved,
        "saved": saved,
        "detail": detail,
    })
    return result


def _decode_qr_data_url(data_url: str) -> bytes:
    """``data:image/png;base64,...`` → PNG 字节；不是 data URL 或解码失败返回 b""。"""
    text = str(data_url or "").strip()
    if not text.startswith("data:") or "," not in text:
        return b""
    encoded = text.split(",", 1)[1].strip()
    if not encoded:
        return b""
    try:
        return base64.b64decode(encoded, validate=False)
    except (binascii.Error, ValueError):
        return b""


def _split_host_port(url: str) -> tuple[str, int | None]:
    raw = str(url or "").strip()
    if not raw:
        return "", None
    try:
        parsed = urlparse(raw if "://" in raw else f"http://{raw}")
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        return "", None
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    return host, port


def _poll_exit(proc) -> int | None:
    poll = getattr(proc, "poll", None)
    if poll is None:
        return None
    try:
        return poll()
    except Exception:
        return None


def resolve_douyinlive_exe(override: str = "", *, default_dir: str = DEFAULT_DOUYINLIVE_DIR,
                           which=None, env=None) -> str:
    """按 配置覆盖 → 桌宠私有受控目录 → 默认目录 → PATH 找 douyinLive；找不到返回 ""。"""
    name = _exe_name()
    text = str(override or "").strip()
    candidates: list[str] = []
    if text:
        if os.path.isfile(text):
            return text
        if text.lower().endswith(".exe"):
            candidates.append(text)
        else:
            candidates.append(os.path.join(text, name))
    try:
        from . import cli_install

        private = cli_install.managed_cli_path("douyinLive", env=env)
    except Exception:  # noqa: BLE001 - 解析失败按未找到处理
        private = ""
    if private:
        candidates.append(private)
    if default_dir:
        candidates.append(os.path.join(str(default_dir), name))
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    finder = which if which is not None else shutil.which
    try:
        found = finder(name)
    except Exception:
        found = None
    return str(found or "")


class DouyinLiveServiceManager:
    """douyinLive 服务管理器（非 QObject，主进程持有，线程安全）。"""

    def __init__(self, *, service_dir: str = "", url: str = DEFAULT_URL,
                 status_path: str = "", log=print, popen=None, probe=None,
                 ready_timeout_s: float = 15.0, poll_interval_s: float = 0.5,
                 default_dir: str = DEFAULT_DOUYINLIVE_DIR, which=None,
                 http_runner=None, env=None, secrets=None):
        self._service_dir = str(service_dir or "")
        self._default_dir = default_dir
        self._which = which
        self._env = os.environ if env is None else dict(env)
        self._secrets = secrets
        self._url = str(url or DEFAULT_URL).rstrip("/")
        self._status_path = str(status_path or "")
        self._log = log
        self._popen = popen or _default_popen
        self._probe_impl = probe
        self._http_runner = http_runner
        self._ready_timeout_s = float(ready_timeout_s)
        self._poll_interval_s = max(0.01, float(poll_interval_s))

        self._lock = threading.RLock()
        self._cancel = threading.Event()
        self._gen = 0
        self._thread: threading.Thread | None = None
        self._proc = None
        self._pid: int | None = None
        self._owned = False
        self._exe = ""

        self._host, self._port = _split_host_port(self._url)
        self._state = "stopped"
        self._reason = ""
        self._updated_at = self._now()
        self._restore_status()

    # ------------------------------------------------------------------ 公共契约

    @property
    def service_dir(self) -> str:
        return self._service_dir

    @property
    def url(self) -> str:
        return self._url

    def resolve_exe(self) -> str:
        return resolve_douyinlive_exe(
            self._service_dir, default_dir=self._default_dir,
            which=self._which, env=self._env)

    def probe(self) -> bool:
        """服务是否就绪（注入优先；任何异常都按未就绪处理，不打断生命周期）。"""
        fn = self._probe_impl or self._http_probe
        try:
            return bool(fn())
        except Exception:
            return False

    def ensure_running(self) -> None:
        """确保服务在跑（非阻塞）：外部已跑→只认状态；未跑→后台线程拉起。"""
        if self._busy():
            return
        alive = self.probe()
        with self._lock:
            if self._busy():
                return
            if self._state == "running" and self._owned and not self._owned_proc_alive_locked():
                self._proc = None
            if alive:
                self._transition_locked("running", owned=False, pid=None, reason="")
                return
            problem = self._blocker_locked()
            if problem:
                if self._state != "failed" or self._reason != problem:
                    self._transition_locked("failed", owned=False, pid=None, reason=problem)
                    self._log(f"douyinLive 服务不可用：{problem}")
                return
            self._gen += 1
            gen = self._gen
            cancel = threading.Event()
            self._cancel = cancel
            self._transition_locked("starting", owned=False, pid=None, reason="")
            thread = threading.Thread(
                target=self._start_worker, args=(gen, cancel),
                name="douyinlive-service", daemon=True)
            self._thread = thread
            thread.start()

    def ensure_ready(self, *, timeout_s: float = 15.0, poll_interval_s: float = 0.1,
                     clock=time.monotonic, sleeper=time.sleep) -> bool:
        """阻塞确认服务就绪：ensure_running 探测一次后轮询内部状态（不重复扫描/探测）。"""
        self.ensure_running()
        deadline = clock() + max(0.0, float(timeout_s))
        interval = max(0.01, float(poll_interval_s))
        while True:
            with self._lock:
                state = self._state
            if state == "running":
                return True
            if state == "failed":
                return False
            if clock() >= deadline:
                return False
            sleeper(interval)

    # ------------------------------------------------------------------ 扫码登录 HTTP

    def _run_http(self, method: str, url: str, payload=None, runner=None):
        fn = runner or self._http_runner or _default_http_runner
        try:
            result = fn(method, url, payload)
        except Exception:  # noqa: BLE001 - 传输边界异常统一降级
            return 0, None
        if not isinstance(result, tuple) or len(result) < 2:
            return 0, None
        try:
            status = int(result[0])
        except (TypeError, ValueError):
            status = 0
        return status, result[1]

    @staticmethod
    def _error_detail(status: int, payload, fallback: str) -> str:
        if status == 0:
            return "douyinLive 服务没有响应：请确认服务已在运行"
        if status == 401:
            return "douyinLive 要求 API Key，当前无法匿名扫码"
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict):
                message = str(error.get("message") or "").strip()
                code = str(error.get("code") or "").strip()
                if message:
                    return f"{fallback}：{message}"
                if code:
                    return f"{fallback}（{code}）"
            elif isinstance(error, str) and error.strip():
                return f"{fallback}：{error.strip()}"
        return f"{fallback}（HTTP {status}）"

    @staticmethod
    def _retry_after(data: dict) -> float:
        try:
            value = float(data.get("retry_after_seconds"))
        except (TypeError, ValueError):
            return _DEFAULT_RETRY_AFTER_S
        return max(0.0, value)

    def begin_login(self, *, runner=None) -> dict:
        """发起抖音扫码：POST /api/v1/cli/logins {} → 202 data.*。"""
        status, payload = self._run_http(
            "POST", f"{self._url}/api/v1/cli/logins", {}, runner)
        data = payload.get("data") if isinstance(payload, dict) else None
        if status in (200, 202) and isinstance(data, dict):
            login_id = str(data.get("login_id") or "").strip()
            account_id = str(data.get("account_id") or "").strip()
            if account_id:
                return {
                    "state": "logged_in", "login_id": login_id,
                    "account_id": account_id, "qr_data_url": "", "qr_url": "",
                    "retry_after_seconds": self._retry_after(data),
                    "expires_at": data.get("expires_at") or "",
                    "detail": "登录成功",
                }
            if login_id:
                return {
                    "state": "pending", "login_id": login_id,
                    "qr_data_url": str(data.get("qr_data_url") or ""),
                    "qr_url": str(data.get("qr_url") or ""),
                    "retry_after_seconds": self._retry_after(data),
                    "expires_at": data.get("expires_at") or "",
                    "detail": "请用抖音 App 扫码并确认登录",
                }
        if status == 0 or status == 401 or status >= 400:
            return {"state": "error",
                    "detail": self._error_detail(status, payload, "发起抖音扫码失败")}
        return {"state": "error",
                "detail": "douyinLive 返回了无法识别的数据，请确认服务版本"}

    def poll_login(self, login_id: str, *, runner=None) -> dict:
        """查询一次扫码结果：POST /api/v1/cli/logins/{id}/complete。"""
        ident = str(login_id or "").strip()
        if not ident:
            return {"state": "expired", "detail": "登录会话不存在，请重新获取二维码"}
        url = f"{self._url}/api/v1/cli/logins/{quote(ident, safe='')}/complete"
        status, payload = self._run_http("POST", url, {}, runner)
        data = payload.get("data") if isinstance(payload, dict) else None
        if status == 200 and isinstance(data, dict):
            account_id = str(data.get("account_id") or "").strip()
            if account_id:
                return {"state": "logged_in", "account_id": account_id,
                        "detail": "登录成功"}
            if str(data.get("status") or "") == "pending":
                return {"state": "pending",
                        "retry_after_seconds": self._retry_after(data),
                        "detail": "等待手机确认…"}
        if status == 202 and isinstance(data, dict):
            return {"state": "pending",
                    "retry_after_seconds": self._retry_after(data),
                    "detail": "等待手机确认…"}
        if status in (404, 410):
            return {"state": "expired",
                    "detail": "二维码已过期或失效，请重新获取二维码"}
        if status == 0 or status == 401 or status >= 400:
            return {"state": "error",
                    "detail": self._error_detail(status, payload, "确认抖音扫码失败")}
        return {"state": "error",
                "detail": "douyinLive 返回了无法识别的数据，请确认服务版本"}

    def fetch_qr_png(self, qr_url: str, *, runner=None) -> bytes:
        """下载这次扫码的 PNG（qr_url 可为相对路径）；失败返回 b""。"""
        raw = str(qr_url or "").strip()
        if not raw:
            return b""
        url = urljoin(self._url + "/", raw)
        status, payload = self._run_http("GET", url, None, runner)
        if status != 200:
            return b""
        if isinstance(payload, (bytes, bytearray)):
            return bytes(payload)
        return b""

    def stop_owned(self) -> None:
        """仅终止本进程拉起的服务；外部/未知来源的进程一律 no-op。"""
        with self._lock:
            self._gen += 1
            self._cancel.set()
            thread = self._thread
            if self._state == "starting" and self._proc is None:
                self._transition_locked("stopped", owned=False, pid=None, reason="")
                proc = None
            elif self._owned and self._proc is not None:
                proc = self._proc
                self._proc = None
                self._transition_locked("stopped", owned=False, pid=None, reason="")
            else:
                proc = None
        if proc is not None:
            self._terminate(proc)
        self._join_thread(thread)

    def _join_thread(self, thread) -> None:
        if thread is None or thread is threading.current_thread():
            return
        try:
            thread.join(_STOP_JOIN_TIMEOUT_S)
        except Exception:  # noqa: BLE001 - 边界线程已结束时忽略
            pass
        with self._lock:
            if self._thread is thread:
                self._thread = None

    def status(self) -> dict:
        """服务与账号友好状态：状态机字段 + ``installed/running/version/error/hint``。

        同步 API：最多做一次有界 ``/health`` 探测（``_HEALTH_TIMEOUT_S``）与一次
        可执行文件解析；``running`` 以探测为准，已退出的自有子进程按未运行报告。
        ``error`` 为中文主句、``hint`` 为动作，原始 ``reason`` 留作诊断/日志。
        """
        with self._lock:
            state = self._state
            owned = self._owned
            pid = self._pid
            if state == "running" and owned and not self._owned_proc_alive_locked():
                state = "stopped"
                owned = False
                pid = None
            base = {
                "state": state,
                "pid": pid,
                "owned": owned,
                "url": self._url,
                "reason": self._reason,
                "updated_at": self._updated_at,
            }
        exe = self.resolve_exe()
        installed = bool(exe)
        alive = False if state == "starting" else self.probe()
        running = bool(alive)
        base.update({
            "installed": installed,
            "running": running,
            "version": self._installed_version(exe),
            "error": "",
            "hint": "",
            "detail": self._reason,
        })
        from .cli_install import error_pair

        if running:
            return base
        if state == "starting":
            base["hint"] = "服务正在启动…"
            return base
        if state == "failed":
            error, hint = error_pair("service_failed")
            base["error"] = error
            base["hint"] = hint
            return base
        if not installed:
            error, hint = error_pair("not_installed")
            base["error"] = error
            base["hint"] = hint
            return base
        error, hint = error_pair("service_not_running")
        base["error"] = error
        base["hint"] = hint
        return base

    # ------------------------------------------------------------------ 账号管理

    def _installed_version(self, exe: str) -> str:
        if not exe:
            return ""
        try:
            from . import cli_install

            private_exe = cli_install.managed_exe("douyinLive", env=self._env)
            if os.path.normcase(os.path.abspath(exe)) == os.path.normcase(
                    os.path.abspath(private_exe)):
                version = cli_install.managed_version(
                    "douyinLive", env=self._env, exe=exe)
                return str(version or cli_install.PINNED_VERSIONS["douyinLive"])
        except Exception:  # noqa: BLE001 - 版本推断失败返回空串
            pass
        return ""

    def account_id(self) -> str:
        """读取桌宠钥匙串里保存的抖音账号标识（不落盘、不写日志）。"""
        if self._secrets is None:
            return ""
        try:
            return str(self._secrets.get(DOUYIN_ACCOUNT_REF) or "").strip()
        except Exception:  # noqa: BLE001 - 钥匙串读取失败按未登录处理
            return ""

    def account_info(self) -> dict:
        """服务状态 + 账号标识：``logged_in`` 以钥匙串 account_id 为准。"""
        result = self.status()
        account = self.account_id()
        result.update({
            "logged_in": bool(account),
            "account_id": account,
            "display": "已登录" if account else "未登录",
        })
        return result

    def logout(self) -> dict:
        """退出桌宠侧抖音登录：只清钥匙串里的 account_id。

        douyinLive 服务自身的登录态（服务进程/官方 CLI）不受影响，不停止服务。
        """
        detail_prompt = "已退出桌宠侧登录，douyinLive 服务登录态不受影响"
        cleared = False
        hint = ""
        if self._secrets is None:
            hint = "未接入系统钥匙串：桌宠侧账号标识未能清除"
        else:
            clear_fn = getattr(self._secrets, "clear", None)
            set_fn = getattr(self._secrets, "set", None)
            if not callable(clear_fn) and not callable(set_fn):
                hint = "系统钥匙串不支持清除：桌宠侧账号标识未能清除"
            else:
                try:
                    if callable(clear_fn):
                        outcome = clear_fn(DOUYIN_ACCOUNT_REF)
                    else:
                        outcome = set_fn(DOUYIN_ACCOUNT_REF, "")
                    cleared = outcome is not False
                    if not cleared:
                        hint = "清除桌宠侧账号标识失败：系统钥匙串不可用"
                except Exception as exc:  # noqa: BLE001 - 钥匙串边界异常降级
                    try:
                        self._log(f"清除桌宠侧抖音账号标识失败：{type(exc).__name__}: {exc}")
                    except Exception:  # noqa: BLE001
                        pass
                    hint = "清除桌宠侧账号标识失败：系统钥匙串不可用"
        return {
            "ok": cleared,
            "cleared": cleared,
            "detail": detail_prompt,
            "message": detail_prompt,
            "hint": hint,
        }

    # ------------------------------------------------------------------ 内部：health 探测

    def _http_probe(self) -> bool:
        if not self._host or not self._port:
            return False
        request = Request(f"{self._url}/health", method="GET")
        opener = build_opener(ProxyHandler({}))  # 本机回环绕过系统代理
        try:
            with opener.open(request, timeout=_HEALTH_TIMEOUT_S) as resp:
                status = int(getattr(resp, "status", None) or resp.getcode() or 0)
                body = resp.read(65536)
        except (URLError, OSError, ValueError):
            return False
        if status != 200:
            return False
        try:
            payload = json.loads(body.decode("utf-8", "ignore"))
        except ValueError:
            return False
        if isinstance(payload, dict) and "ok" in payload:
            return bool(payload.get("ok"))
        return True

    # ------------------------------------------------------------------ 内部：状态机

    def _busy(self) -> bool:
        with self._lock:
            if self._state == "starting":
                return True
            if self._state == "running" and self._owned:
                return self._owned_proc_alive_locked()
            return False

    def _owned_proc_alive_locked(self) -> bool:
        proc = self._proc
        if proc is None:
            return False
        return _poll_exit(proc) is None

    def _blocker_locked(self) -> str:
        if not self._host or not self._port:
            return f"服务地址无效：{self._url or '（空）'}"
        exe = self.resolve_exe()
        if not exe:
            tried = self._service_dir or self._default_dir or "（未配置目录）"
            return f"找不到 douyinLive 可执行文件：{tried}"
        self._exe = exe
        return ""

    def _start_worker(self, gen: int, cancel: threading.Event) -> None:
        try:
            proc = self._spawn()
        except Exception as exc:  # 启动失败只降级，绝不冒泡
            self._fail(gen, cancel, f"启动失败：{type(exc).__name__}: {exc}")
            return

        with self._lock:
            if cancel.is_set() or gen != self._gen:
                orphan = proc
            else:
                orphan = None
                self._proc = proc
                self._pid = getattr(proc, "pid", None)
                self._transition_locked("starting", owned=True, pid=self._pid, reason="")
        if orphan is not None:
            self._terminate(orphan)
            return

        pid = self._pid
        deadline = time.monotonic() + self._ready_timeout_s
        while True:
            if cancel.is_set() or gen != self._gen:
                return
            if self.probe():
                with self._lock:
                    if cancel.is_set() or gen != self._gen:
                        return
                    self._transition_locked("running", owned=True, pid=pid, reason="")
                self._log(f"douyinLive 服务就绪：{self._url}（pid {pid}）")
                return
            exit_code = _poll_exit(proc)
            if exit_code is not None:
                self._fail(gen, cancel, f"进程已退出（退出码 {exit_code}），未监听 {self._url}")
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._fail(gen, cancel,
                            f"启动超时（{self._ready_timeout_s:g}s 内未通过 /health）",
                            proc=proc)
                return
            if cancel.wait(min(self._poll_interval_s, remaining)):
                return

    def _spawn(self):
        exe = self.resolve_exe()
        self._exe = exe
        if not exe:
            raise FileNotFoundError("找不到 douyinLive 可执行文件")
        cwd = os.path.dirname(os.path.abspath(exe))
        kwargs: dict = {"cwd": cwd}
        if os.name == "nt":
            kwargs["creationflags"] = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self._log(f"启动 douyinLive 服务：{exe}（cwd={cwd}）")
        return self._popen([exe], **kwargs)

    def _fail(self, gen: int, cancel: threading.Event, reason: str, proc=None) -> None:
        with self._lock:
            if cancel.is_set() or gen != self._gen:
                return
            self._proc = None
            self._transition_locked("failed", owned=False, pid=None, reason=reason)
        if proc is not None:
            self._terminate(proc)
        self._log(f"douyinLive 服务启动失败：{reason}")

    def _terminate(self, proc) -> None:
        try:
            proc.terminate()
        except Exception as exc:
            self._log(f"终止 douyinLive 子进程失败：{type(exc).__name__}: {exc}")
            return
        try:
            proc.wait(timeout=_TERMINATE_WAIT_S)
            return
        except Exception:
            pass
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=_TERMINATE_WAIT_S)
        except Exception:
            pass

    # ------------------------------------------------------------------ 内部：状态落盘

    @staticmethod
    def _now() -> str:
        return time.strftime("%Y-%m-%d %H:%M:%S")

    def _transition_locked(self, state: str, *, owned: bool, pid: int | None, reason: str) -> None:
        self._state = state
        self._owned = bool(owned)
        self._pid = pid
        self._reason = reason or ""
        self._updated_at = self._now()
        self._write_status_locked()

    def _write_status_locked(self) -> None:
        if not self._status_path:
            return
        payload = {
            "state": self._state,
            "pid": self._pid,
            "owned": self._owned,
            "url": self._url,
            "reason": self._reason,
            "updated_at": self._updated_at,
        }
        tmp = f"{self._status_path}.tmp"
        try:
            parent = os.path.dirname(os.path.abspath(self._status_path))
            os.makedirs(parent, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self._status_path)
        except OSError as exc:
            self._log(f"douyinLive 状态文件写入失败：{exc}")

    def _restore_status(self) -> None:
        if not self._status_path:
            return
        try:
            with open(self._status_path, "r", encoding="utf-8") as handle:
                raw = json.load(handle)
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        state = raw.get("state")
        if state not in _STATES:
            return
        self._state = "stopped" if state == "starting" else state
        self._owned = False
        self._pid = None
        self._reason = str(raw.get("reason") or "")
        updated = raw.get("updated_at")
        if isinstance(updated, str) and updated:
            self._updated_at = updated


def status_file_path(config) -> str:
    """状态文件位置：优先配置目录（打包变体各用各的），否则共享 AppData 目录。"""
    base = getattr(config, "dir", None)
    if base:
        return str(os.path.join(str(base), STATUS_FILE_NAME))
    appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
    return str(os.path.join(appdata, "dsh-pet-standalone", STATUS_FILE_NAME))


class DouyinLoginSession:
    """把 douyinLive HTTP 扫码流程包成二维码弹窗认得的会话对象。

    与 ``DanmakuLoginManager`` 同一套弹窗协议：``begin_qr`` / ``poll_once`` / ``cancel``；
    成功状态里带 ``account_id``（由设置页写入钥匙串并自动配置）。
    """

    def __init__(self, manager, *, runner=None, ensure_ready: bool = True,
                 ready_timeout_s: float = 15.0):
        self.manager = manager
        self._runner = runner
        self._ensure_ready = bool(ensure_ready)
        self._ready_timeout_s = float(ready_timeout_s)
        self._login_id = ""
        self._cancelled = False
        self.account_id = ""

    def begin_qr(self) -> dict:
        self._cancelled = False
        self._login_id = ""
        if self._ensure_ready:
            ready_fn = getattr(self.manager, "ensure_ready", None)
            ready = bool(ready_fn(timeout_s=self._ready_timeout_s)) if callable(ready_fn) else True
            if not ready:
                status = {}
                status_fn = getattr(self.manager, "status", None)
                if callable(status_fn):
                    try:
                        status = status_fn() or {}
                    except Exception:  # noqa: BLE001
                        status = {}
                reason = str(status.get("reason") or "").strip()
                detail = "douyinLive 服务未就绪"
                if reason:
                    detail = f"{detail}：{reason}"
                return {"state": "error", "detail": detail}
        state = dict(self.manager.begin_login(runner=self._runner) or {})
        if state.get("state") != "pending":
            return state
        self._login_id = str(state.get("login_id") or "").strip()
        if not self._login_id:
            return {"state": "error",
                    "detail": "douyinLive 返回了无法识别的数据，请确认服务版本"}
        png = _decode_qr_data_url(state.get("qr_data_url") or "")
        if not png and state.get("qr_url"):
            fetch = getattr(self.manager, "fetch_qr_png", None)
            if callable(fetch):
                try:
                    png = fetch(state.get("qr_url"), runner=self._runner) or b""
                except Exception:  # noqa: BLE001 - 图片下载失败按空处理
                    png = b""
        state["qr_png"] = png or None
        state.setdefault("detail", "请用抖音 App 扫码并确认登录")
        return state

    def poll_once(self) -> dict:
        if self._cancelled:
            return {"state": "expired", "detail": "登录会话已取消，请重新获取二维码"}
        if not self._login_id:
            return {"state": "expired",
                    "detail": "登录会话不存在或已结束，请重新获取二维码"}
        state = dict(self.manager.poll_login(self._login_id, runner=self._runner) or {})
        if state.get("state") == "logged_in" and state.get("account_id"):
            self.account_id = str(state.get("account_id"))
        return state

    def cancel(self) -> None:
        self._cancelled = True
        self._login_id = ""
