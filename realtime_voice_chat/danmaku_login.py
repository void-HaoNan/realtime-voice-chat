# -*- coding: utf-8 -*-
"""B站扫码登录外部引用集成（bit CLI，不安装任何东西）。

外部边界（只读复用，不自带登录引擎）：
- CLI 发现序与 AIVideoStudio 提取台同一套：显式覆盖 → 受控副本
  ``%LOCALAPPDATA%\\AIVideoStudio\\external-cli\\bit\\bit.exe`` → PATH →
  winget Links → ``~/.cargo/bin``。
- 登录态以 ``bit auth status --json`` 为准；已登录时 ``begin_qr`` 默认复用
  （返回 ``reuse=True``，``reuse=False`` 跳过复用强制重新扫码），绝不起第二个
  ``bit auth login`` 子进程。
- 未登录时后台隐藏启动 ``bit auth login --method qr``（stdio 全 DEVNULL +
  Windows CREATE_NO_WINDOW）：不挂 PIPE（不读会在管道写满后把 bit 阻塞死），
  二维码 PNG 由 bit 写到 ``%APPDATA%\\bit\\qrcode.png``，这里记录基线
  (mtime_ns, size) 后只在「出现或变化」时读字节。
- 桌宠侧登录锁：``%LOCALAPPDATA%\\dsh-pet-standalone\\bit-login.lock``
  （O_CREAT|O_EXCL，防重复点击；会话结束/取消即删除）。锁只管桌宠自己；
  bit 自己的会话状态与提取台共享。
- **登出只清桌宠侧**：``logout()`` 只清除桌宠钥匙串里的弹幕 Cookie，
  **绝不调用 ``bit auth logout``**（那会把提取台的登录态一起清掉）；返回
  提示「已退出桌宠侧登录，提取台登录态不受影响」。
- 凭据：只在 ``read_cookie_header`` 里读 ``%APPDATA%\\bit\\cookies.json`` 的
  5 个键（SESSDATA / bili_jct / DedeUserID / buvid3 / buvid4），映射成 Cookie
  头字符串交给调用方存入钥匙串；解析失败（写一半）最多重试 3 次；明文不落盘、
  不写日志。

纯 stdlib；子进程（runner/spawner）、时钟（clock）、sleep 全部可注入，单测
不跑真实 ``bit auth login/logout``，不读真实凭据文件。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time

CLI_NAME = "bit"
CREATE_NO_WINDOW = 0x08000000
LOGIN_METHOD = "qr"

LOGIN_TIMEOUT_S = 180.0
QR_WAIT_S = 3.0
QR_POLL_INTERVAL_S = 0.05
STATUS_TIMEOUT_S = 20.0
COOKIE_RETRIES = 3
COOKIE_RETRY_DELAY_S = 0.05

#: cookies.json 小写键 → Cookie 头名（只取这 5 键，顺序固定）
COOKIE_KEY_MAP = (
    ("SESSDATA", "sessdata"),
    ("bili_jct", "bili_jct"),
    ("DedeUserID", "dede_user_id"),
    ("buvid3", "buvid3"),
    ("buvid4", "buvid4"),
)
#: 弹幕登录 Cookie 的钥匙串引用（与设置页 DANMAKU_COOKIE_REF 同值）
DANMAKU_COOKIE_REF = "voice_chat/danmaku_cookie"

_LOGGED_IN_KEYS = ("logged_in", "loggedIn", "is_login", "isLogin",
                   "authenticated", "authorized")


def _env_value(env: dict, key: str) -> str:
    return str((env or {}).get(key) or "").strip()


def _local_appdata(env) -> str:
    local = _env_value(env, "LOCALAPPDATA")
    if local:
        return local
    home = _env_value(env, "USERPROFILE") or os.path.expanduser("~")
    return os.path.join(home, "AppData", "Local")


def _roaming_appdata(env) -> str:
    base = _env_value(env, "APPDATA")
    if base:
        return base
    home = _env_value(env, "USERPROFILE") or os.path.expanduser("~")
    return os.path.join(home, "AppData", "Roaming")


def resolve_bit_cli(override: str = "", *, env=None, which=None) -> str:
    """按提取台同序解析 bit 可执行文件；找不到返回空串。"""
    env = os.environ if env is None else env
    which = shutil.which if which is None else which

    explicit = str(override or "").strip()
    if explicit:
        return explicit

    # 桌宠私有受控目录（一键安装目标）优先；其次才是提取台受控副本。
    try:
        from . import cli_install

        private = cli_install.managed_cli_path("bit", env=env)
    except Exception:  # noqa: BLE001 - 解析失败按未找到处理
        private = ""
    if private:
        return private

    managed = os.path.join(
        _local_appdata(env), "AIVideoStudio", "external-cli", "bit", "bit.exe")
    if os.path.isfile(managed):
        return managed

    for name in (CLI_NAME, CLI_NAME + ".exe"):
        found = which(name)
        if found:
            return found

    winget = os.path.join(
        _local_appdata(env), "Microsoft", "WinGet", "Links", CLI_NAME + ".exe")
    if os.path.isfile(winget):
        return winget

    home = _env_value(env, "USERPROFILE") or os.path.expanduser("~")
    for name in (CLI_NAME + ".exe", CLI_NAME):
        cargo = os.path.join(home, ".cargo", "bin", name)
        if os.path.isfile(cargo):
            return cargo
    return ""


def bit_qr_path(env=None) -> str:
    return os.path.join(_roaming_appdata(os.environ if env is None else env), "bit", "qrcode.png")


def bit_cookies_path(env=None) -> str:
    return os.path.join(
        _roaming_appdata(os.environ if env is None else env), "bit", "cookies.json")


def _managed_bit_version(exe: str, env) -> str:
    """只读推断 bit 版本：私有受控目录的 managed.json，或提取台的 managed.json。"""
    if not exe:
        return ""
    try:
        from . import cli_install

        private_exe = cli_install.managed_exe("bit", env=env)
        if os.path.normcase(os.path.abspath(exe)) == os.path.normcase(
                os.path.abspath(private_exe)):
            version = cli_install.managed_version("bit", env=env)
            return str(version or cli_install.PINNED_VERSIONS["bit"])
    except Exception:  # noqa: BLE001 - 版本推断失败返回空串
        pass
    base = os.path.join(_local_appdata(env), "AIVideoStudio", "external-cli")
    ext_exe = os.path.join(base, "bit", "bit.exe")
    if os.path.normcase(os.path.abspath(exe)) != os.path.normcase(
            os.path.abspath(ext_exe)):
        return ""
    try:
        with open(os.path.join(base, "managed.json"), encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return ""
    if not isinstance(payload, dict):
        return ""
    entry = payload.get("bili") or payload.get("bit")
    if isinstance(entry, dict):
        return str(entry.get("version") or "").strip()
    return ""


def login_lock_path(env=None) -> str:
    return os.path.join(
        _local_appdata(os.environ if env is None else env),
        "dsh-pet-standalone", "bit-login.lock")


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == 259
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001 - 探测失败按不存活处理
            return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _truthy(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def parse_status_payload(payload) -> dict:
    """解析 ``bit auth status --json``：兼容顶层 is_login 与 data.logged_in。

    真实输出（2026-12-18 本机核对）顶层是 ``is_login/uid/uname/mid/level/raw``；
    也没有 ``data`` 信封。只取登录判据与展示字段，不返回 raw 里的任何凭据。
    """
    result = {"logged_in": False, "uid": "", "uname": "", "error": ""}
    if not isinstance(payload, dict):
        result["error"] = "状态输出不是 JSON 对象"
        return result
    candidates = []
    data = payload.get("data")
    if isinstance(data, dict):
        candidates.append(data)
    candidates.append(payload)
    # 真实 bit 输出是裸顶层 + raw.data（uname 有时只在 raw.data 里）。
    raw = payload.get("raw")
    if isinstance(raw, dict) and isinstance(raw.get("data"), dict):
        candidates.append(raw["data"])
    for node in candidates:
        for key in _LOGGED_IN_KEYS:
            if key in node:
                result["logged_in"] = _truthy(node.get(key))
                break
        else:
            continue
        break
    else:
        # 没有显式布尔键时退回 uid/mid/user 判据（与提取台同口径）
        for node in candidates:
            for key in ("uid", "mid", "user_id"):
                value = node.get(key)
                if value not in (None, "", 0, "0"):
                    result["logged_in"] = True
                    break
            if result["logged_in"]:
                break

    for node in candidates:
        uid = node.get("uid")
        if uid in (None, "", 0, "0"):
            uid = node.get("mid") or node.get("user_id")
        if uid not in (None, "", 0, "0"):
            result["uid"] = str(uid).strip()
            break
    for node in candidates:
        uname = node.get("uname") or node.get("name")
        if isinstance(uname, str) and uname.strip():
            result["uname"] = uname.strip()
            break
    return result


def map_cookie_header(raw) -> str:
    """cookies.json dict → Cookie 头（只取 5 键，固定顺序，空值跳过）。"""
    if not isinstance(raw, dict):
        return ""
    parts: list[str] = []
    for header_name, file_key in COOKIE_KEY_MAP:
        value = raw.get(file_key)
        if value is None:
            continue
        text = str(value).strip()
        if not text:
            continue
        parts.append(f"{header_name}={text}")
    return "; ".join(parts)


def _default_runner(argv, timeout):
    kwargs = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    proc = subprocess.run([str(item) for item in argv], **kwargs)
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _default_spawner(argv):
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    return subprocess.Popen([str(item) for item in argv], **kwargs)


def _unpack_result(result) -> tuple[int | None, str, str]:
    if isinstance(result, tuple) and len(result) >= 3:
        return result[0], str(result[1] or ""), str(result[2] or "")
    return (
        getattr(result, "returncode", None),
        str(getattr(result, "stdout", "") or ""),
        str(getattr(result, "stderr", "") or ""),
    )


def _qr_snapshot(path: str):
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def _qr_changed(path: str, baseline) -> bool:
    current = _qr_snapshot(path)
    return current is not None and current != baseline


def _read_qr_bytes(path: str) -> bytes | None:
    try:
        with open(path, "rb") as handle:
            content = handle.read()
    except OSError:
        return None
    return content or None


def _poll_exit(proc) -> int | None:
    poll = getattr(proc, "poll", None)
    if poll is None:
        return None
    try:
        return poll()
    except Exception:
        return None


def read_cookie_header(path=None, *, env=None, sleeper=None, log=None,
                       retries: int = COOKIE_RETRIES,
                       retry_delay_s: float = COOKIE_RETRY_DELAY_S) -> str:
    """读 bit 的 cookies.json → Cookie 头；只取 5 键，明文不写日志。"""
    cookie_path = str(path or bit_cookies_path(env))
    sleep = sleeper or time.sleep
    attempts = max(1, int(retries))
    for attempt in range(attempts):
        try:
            with open(cookie_path, "r", encoding="utf-8") as handle:
                raw = json.load(handle)
        except (OSError, ValueError):
            if attempt + 1 < attempts:
                sleep(retry_delay_s)
                continue
            if log is not None:
                log(f"读取 B站登录凭据失败：{cookie_path}（已重试 {attempts} 次）")
            return ""
        return map_cookie_header(raw)
    return ""


def read_bit_room_id(path=None, *, env=None) -> str:
    """读 bit 的 cookies.json 里的 room_id（>0 才返回字符串，否则空串）。

    只取这一个字段，其余字段（含凭据）一律不读入调用方、不写日志。
    """
    cookie_path = str(path or bit_cookies_path(env))
    try:
        with open(cookie_path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError):
        return ""
    if not isinstance(raw, dict):
        return ""
    value = raw.get("room_id")
    if isinstance(value, bool) or value in (None, ""):
        return ""
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return ""
    return str(number) if number > 0 else ""


def auto_config(config, secrets=None, *, cookie_header: str | None = None,
                cookies_path: str | None = None, env=None, save: bool = True) -> dict:
    """B站扫码成功后的一键自动配置（纯逻辑，可注入 config/secrets/文件路径）。

    - Cookie 头（参数优先，否则读 bit 的 cookies.json）→ 钥匙串
      ``voice_chat/danmaku_cookie``；
    - cookies.json 的 room_id > 0 时自动填 ``voice_chat_danmaku_room_id``
      （为 0 时不覆盖已有房间号，留给用户填一次）；
    - 自动设 `platform=bili`、`danmaku_enabled=True`，调用 ``config.save()`` 落盘。
    读不到凭据时不改任何配置；钥匙串写不进时如实告知「没能保存上」。
    """
    cookie_path = str(cookies_path) if cookies_path is not None else bit_cookies_path(env)
    header = cookie_header
    if header is None:
        header = read_cookie_header(cookie_path, env=env)
    header = str(header or "").strip()
    result = {
        "ok": False,
        "platform": "bili",
        "room_id": "",
        "room_id_missing": True,
        "room_id_detected": "",
        "cookie_saved": False,
        "saved": False,
        "detail": "",
    }
    if not header:
        result["detail"] = "登录成功但没能读取登录凭据：请重试扫码或手动粘贴 Cookie"
        return result

    if secrets is None:
        raise ValueError("auto_config 需要注入 secrets（get/set 协议，例如 pet.tts_secrets）")

    detected = read_bit_room_id(cookie_path, env=env)
    existing = str(config.get("voice_chat_danmaku_room_id", "") or "").strip()
    effective_room = detected or existing

    config.set("voice_chat_danmaku_platform", "bili")
    config.set("voice_chat_danmaku_enabled", True)
    if detected:
        config.set("voice_chat_danmaku_room_id", detected)

    from .secrets import require_secrets

    secrets = require_secrets(secrets)
    cookie_saved = bool(secrets.set(DANMAKU_COOKIE_REF, header))
    saved = False
    if save:
        save_fn = getattr(config, "save", None)
        if callable(save_fn):
            try:
                saved = bool(save_fn())
            except Exception:  # noqa: BLE001 - 保存失败只降级为如实提示
                saved = False
    room_missing = not effective_room
    if room_missing:
        detail = "B站已就绪：还差直播间号，填一次直播间号即可"
    else:
        detail = f"B站已就绪：房间 {effective_room}"
    if cookie_saved:
        detail += "，登录态已保存"
    else:
        detail += "，登录态没能保存上（重启后需重新扫码）"
    if save and not saved and callable(getattr(config, "save", None)):
        detail += "；配置没能保存到磁盘"
    result.update({
        "ok": True,
        "room_id": effective_room,
        "room_id_missing": room_missing,
        "room_id_detected": detected,
        "cookie_saved": cookie_saved,
        "saved": saved,
        "detail": detail,
    })
    return result


class DanmakuLoginManager:
    """B站扫码登录会话管理器（非 QObject，线程安全）。"""

    def __init__(self, *, bit_cli: str = "", env=None, runner=None, spawner=None,
                 clock=time.monotonic, sleeper=None, log=None, which=None,
                 qr_path: str | None = None, cookies_path: str | None = None,
                 lock_path: str | None = None, secrets=None,
                 timeout_s: float = LOGIN_TIMEOUT_S,
                 qr_wait_s: float = QR_WAIT_S,
                 qr_poll_interval_s: float = QR_POLL_INTERVAL_S,
                 status_timeout_s: float = STATUS_TIMEOUT_S,
                 cookie_retries: int = COOKIE_RETRIES,
                 lock_max_age_s: float = 300.0):
        self._bit_cli = str(bit_cli or "").strip()
        self._env = os.environ if env is None else dict(env)
        self._runner = runner or _default_runner
        self._spawner = spawner or _default_spawner
        self._clock = clock
        self._sleep = sleeper or time.sleep
        self._log = log
        self._secrets = secrets
        self._which = which
        self._qr_path = str(qr_path) if qr_path is not None else bit_qr_path(self._env)
        self._cookies_path = (
            str(cookies_path) if cookies_path is not None else bit_cookies_path(self._env))
        self._lock_path = str(lock_path) if lock_path is not None else login_lock_path(self._env)
        self._timeout_s = float(timeout_s)
        self._qr_wait_s = max(0.0, float(qr_wait_s))
        self._qr_poll_interval_s = max(0.01, float(qr_poll_interval_s))
        self._status_timeout_s = float(status_timeout_s)
        self._cookie_retries = max(1, int(cookie_retries))
        self._lock_max_age_s = float(lock_max_age_s)

        self._lock = threading.RLock()
        self._begin_lock = threading.Lock()
        self._status_lock = threading.Lock()
        self._poll_lock = threading.Lock()
        self._lock_owned = False
        self._proc = None
        self._baseline = None
        self._deadline = 0.0
        self._session_active = False

    # ------------------------------------------------------------------ 路径 / CLI

    def resolve_cli(self) -> str:
        return resolve_bit_cli(self._bit_cli, env=self._env, which=self._which)

    @property
    def qr_path(self) -> str:
        return self._qr_path

    @property
    def cookies_path(self) -> str:
        return self._cookies_path

    @property
    def lock_path(self) -> str:
        return self._lock_path

    # ------------------------------------------------------------------ status

    def _log_detail(self, text: str) -> None:
        if self._log is not None and text:
            try:
                self._log(text)
            except Exception:  # noqa: BLE001 - 日志失败不影响状态返回
                pass

    def _status_error(self, code: str, *, detail: str = "") -> tuple[str, str]:
        from .cli_install import error_pair

        return error_pair(code, detail=detail)

    def status(self) -> dict:
        """只读查询登录态：``bit auth status --json``（不触发登录/登出）。

        返回 ``{"installed", "logged_in", "uid", "uname", "version", "cli",
        "error", "hint"}``；``error`` 是中文主句、``hint`` 是下一步动作，
        技术细节只写日志（不拼进 error/detail）。
        """
        exe = self.resolve_cli()
        if not exe:
            error, hint = self._status_error("not_installed")
            return {
                "installed": False, "logged_in": False, "uid": "", "uname": "",
                "version": "", "cli": "", "error": error, "hint": hint,
            }
        version = _managed_bit_version(exe, self._env)
        argv = [exe, "auth", "status", "--json"]
        with self._status_lock:
            try:
                result = self._runner(argv, self._status_timeout_s)
            except Exception as exc:  # noqa: BLE001 - 子进程边界异常降级
                detail = f"{type(exc).__name__}: {exc}"
                self._log_detail(f"bit 状态查询失败：{detail}")
                error, hint = self._status_error("status_failed", detail=detail)
                return {
                    "installed": True, "logged_in": False, "uid": "", "uname": "",
                    "version": version, "cli": exe, "error": error, "hint": hint,
                }
        returncode, stdout, stderr = _unpack_result(result)
        text = (stdout or "").strip()
        payload = None
        if text:
            try:
                payload = json.loads(text)
            except ValueError:
                payload = None
        if payload is None:
            raw_detail = (stderr or stdout or "").strip().replace("\r", " ").replace("\n", " ")
            raw_detail = raw_detail[:160] or f"exit code {returncode}"
            self._log_detail(f"bit 状态输出不是 JSON：{raw_detail}")
            error, hint = self._status_error("status_failed", detail=raw_detail)
            return {
                "installed": True, "logged_in": False, "uid": "", "uname": "",
                "version": version, "cli": exe, "error": error, "hint": hint,
            }
        parsed = parse_status_payload(payload)
        error = parsed["error"]
        hint = ""
        if error:
            primary, action = self._status_error("status_failed", detail=error)
            error, hint = primary, action
        elif not parsed["logged_in"]:
            _primary, hint = self._status_error("not_logged_in")
        return {
            "installed": True,
            "logged_in": bool(parsed["logged_in"]),
            "uid": parsed["uid"],
            "uname": parsed["uname"],
            "version": version,
            "cli": exe,
            "error": error,
            "hint": hint,
        }

    # ------------------------------------------------------------------ 账号管理

    def _cookie_saved(self) -> bool:
        if self._secrets is None:
            return False
        try:
            return bool(self._secrets.get(DANMAKU_COOKIE_REF))
        except Exception:  # noqa: BLE001 - 钥匙串读取失败按未保存处理
            return False

    def account_info(self) -> dict:
        """账号信息：status 字段 + 桌宠侧是否已保存 Cookie + 展示名。"""
        st = self.status()
        if st.get("logged_in"):
            display = st.get("uname") or st.get("uid") or "已登录"
        else:
            display = "未登录"
        result = dict(st)
        result.update({
            "cookie_saved": self._cookie_saved(),
            "display": display,
        })
        return result

    def logout(self) -> dict:
        """退出桌宠侧登录：只清桌宠钥匙串里的弹幕 Cookie。

        绝不调用 ``bit auth logout`` —— 那会连带清掉提取台（AIVideoStudio）
        的共享登录态；bit 自己的 ``%APPDATA%\\\\bit\\\\cookies.json`` 保持原样。
        """
        detail_prompt = "已退出桌宠侧登录，提取台登录态不受影响"
        cleared = False
        hint = ""
        if self._secrets is None:
            hint = "未接入系统钥匙串：桌宠侧凭据未能清除"
        else:
            try:
                clear_fn = getattr(self._secrets, "clear", None)
                if callable(clear_fn):
                    clear_fn(DANMAKU_COOKIE_REF)
                elif hasattr(self._secrets, "set"):
                    self._secrets.set(DANMAKU_COOKIE_REF, "")
                cleared = True
            except Exception as exc:  # noqa: BLE001 - 钥匙串边界异常降级
                self._log_detail(f"清除桌宠侧 B站 Cookie 失败：{type(exc).__name__}: {exc}")
                hint = "清除桌宠侧凭据失败：系统钥匙串不可用"
        return {
            "ok": cleared,
            "cleared": cleared,
            "detail": detail_prompt,
            "message": detail_prompt,
            "hint": hint,
        }

    # ------------------------------------------------------------------ 扫码登录

    def begin_qr(self, reuse: bool = True) -> dict:
        """开始扫码登录（默认可复用已有登录态；``reuse=False`` 强制重新扫码）。

        返回 dict：``state`` ∈ reuse/pending/busy/not_installed/error，
        附带 ``reuse`` / ``qr_png`` / ``qr_path`` / ``expires_at`` / ``detail``。
        """
        exe = self.resolve_cli()
        if not exe:
            from .cli_install import error_pair

            primary, hint = error_pair("not_installed")
            return self._payload("not_installed", detail=f"{primary}（bit）",
                                 hint=hint)

        with self._begin_lock:
            with self._lock:
                if (self._session_active and self._proc is not None
                        and _poll_exit(self._proc) is None):
                    # 同一管理器的重复点击：沿用当前会话，不再起第二个 login
                    return self._pending_payload_locked("等待扫码确认（二维码见上方）")

            if reuse:
                st = self.status()
                if st["logged_in"]:
                    return {
                        "state": "reuse", "reuse": True, "logged_in": True,
                        "qr_png": None, "qr_path": self._qr_path,
                        "uid": st.get("uid", ""), "uname": st.get("uname", ""),
                        "expires_at": 0.0,
                        "detail": "沿用提取台已登录账号",
                    }

            old_proc = None
            with self._lock:
                if self._session_active:
                    old_proc = self._cleanup_session_locked()
            if old_proc is not None:
                self._terminate(old_proc)

            with self._lock:
                if not self._acquire_lock():
                    return self._payload("busy", detail="已有一次扫码登录正在进行，请先完成或取消",
                                         hint="先完成或取消当前扫码二维码")

                baseline = _qr_snapshot(self._qr_path)
                try:
                    proc = self._spawner([exe, "auth", "login", "--method", LOGIN_METHOD])
                except Exception as exc:  # noqa: BLE001 - 启动失败释放锁
                    self._release_lock_locked()
                    from .cli_install import error_pair

                    primary, hint = error_pair("login_spawn_failed")
                    technical = f"{type(exc).__name__}: {exc}"
                    self._log_detail(f"启动 B站登录进程失败：{technical}")
                    return self._payload(
                        "error",
                        detail=f"{primary}（bit）",
                        hint=hint,
                        tooltip=technical,
                    )
                self._proc = proc
                self._baseline = baseline
                self._deadline = self._clock() + self._timeout_s
                self._session_active = True

            end = self._clock() + self._qr_wait_s
            while self._clock() < end:
                with self._lock:
                    if not self._session_active:
                        return self._payload("expired", detail="登录会话已取消，请重新获取二维码")
                if _qr_changed(self._qr_path, baseline):
                    break
                self._sleep(self._qr_poll_interval_s)
            with self._lock:
                if not self._session_active:
                    return self._payload("expired", detail="登录会话已取消，请重新获取二维码")
                return self._pending_payload_locked(None)

    def poll_once(self) -> dict:
        """查询一次扫码结果：串行 ``auth status``，180s 超时，自拉子进程随会话收尾。"""
        with self._poll_lock:
            st = self.status()
            if st["logged_in"]:
                self._cleanup_session()
                return {
                    "state": "logged_in", "reuse": False, "logged_in": True,
                    "qr_png": None, "uid": st.get("uid", ""),
                    "uname": st.get("uname", ""), "detail": "登录成功",
                }
            with self._lock:
                if not self._session_active:
                    return self._payload("expired", detail="登录会话不存在或已结束，请重新获取二维码")
                if self._clock() >= self._deadline:
                    proc = self._cleanup_session_locked()
                    result = self._payload("expired", detail="二维码已过期，请重新获取二维码")
                elif self._proc is not None and _poll_exit(self._proc) is not None:
                    proc = self._cleanup_session_locked()
                    result = self._payload(
                        "error", detail="登录进程已退出，请重新点击「扫码登录」")
                else:
                    return self._pending_payload_locked("等待扫码确认（二维码见上方）")
            self._terminate(proc)
            return result

    def cancel(self) -> None:
        """取消当前会话：终止本进程拉起的登录子进程并释放桌宠登录锁。"""
        with self._lock:
            proc = self._cleanup_session_locked()
        self._terminate(proc)

    # ------------------------------------------------------------------ cookie

    def read_cookie_header(self) -> str:
        """读 bit 的 cookies.json → Cookie 头（5 键映射；解析失败重试 3 次）。"""
        return read_cookie_header(
            self._cookies_path,
            env=self._env,
            sleeper=self._sleep,
            log=self._log,
            retries=self._cookie_retries,
        )

    # ------------------------------------------------------------------ 内部

    def _payload(self, state: str, *, detail: str = "", reuse: bool = False,
                 qr_png: bytes | None = None, logged_in: bool = False,
                 hint: str = "", tooltip: str = "") -> dict:
        return {
            "state": state,
            "reuse": bool(reuse),
            "logged_in": bool(logged_in),
            "qr_png": qr_png,
            "qr_path": self._qr_path,
            "expires_at": 0.0,
            "detail": detail,
            "hint": hint,
            "tooltip": tooltip,
        }

    def _pending_payload_locked(self, detail: str | None) -> dict:
        qr_png = None
        if _qr_changed(self._qr_path, self._baseline):
            qr_png = _read_qr_bytes(self._qr_path)
        if detail is None:
            detail = ("等待扫码确认（二维码见上方）" if qr_png is not None
                      else "正在获取二维码…（长时间未出现请取消后重新点击「扫码登录」）")
        return {
            "state": "pending",
            "reuse": False,
            "logged_in": False,
            "qr_png": qr_png,
            "qr_path": self._qr_path,
            "expires_at": self._deadline,
            "detail": detail,
        }

    def _cleanup_session(self) -> None:
        with self._lock:
            proc = self._cleanup_session_locked()
        self._terminate(proc)

    def _cleanup_session_locked(self):
        proc, self._proc = self._proc, None
        self._session_active = False
        self._baseline = None
        self._deadline = 0.0
        self._release_lock_locked()
        return proc

    def _terminate(self, proc) -> None:
        if proc is None:
            return
        try:
            if _poll_exit(proc) is None:
                proc.terminate()
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.wait(timeout=1.0)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
            try:
                proc.wait(timeout=1.0)
            except Exception:  # noqa: BLE001
                pass

    # ---- 桌宠侧登录锁（O_CREAT|O_EXCL；只防桌宠重复点击，不碰 bit 会话） ----

    def _acquire_lock(self) -> bool:
        with self._lock:
            if self._lock_owned:
                return True
            path = self._lock_path
            try:
                os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            except OSError:
                return False
            if self._evict_stale_lock(path):
                pass
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except OSError:
                return False
            try:
                os.write(fd, str(os.getpid()).encode("ascii", "ignore"))
            except OSError:
                pass
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass
            self._lock_owned = True
            return True

    def _evict_stale_lock(self, path: str) -> None:
        """残留锁：写着的 pid 已死就移除；无 pid 时才按陈年上限兜底。"""
        try:
            age = time.time() - os.path.getmtime(path)
        except OSError:
            return
        pid = 0
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as handle:
                raw = handle.read().strip()
            if raw:
                pid = int(raw.split()[0])
        except (OSError, ValueError):
            pid = 0
        if pid > 0:
            if _pid_alive(pid):
                return
            try:
                os.remove(path)
            except OSError:
                pass
            return
        if age > self._lock_max_age_s:
            try:
                os.remove(path)
            except OSError:
                pass

    def _release_lock(self) -> None:
        with self._lock:
            self._release_lock_locked()

    def _release_lock_locked(self) -> None:
        if not self._lock_owned:
            return
        self._lock_owned = False
        try:
            os.remove(self._lock_path)
        except OSError:
            pass
