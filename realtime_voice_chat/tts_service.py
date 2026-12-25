# -*- coding: utf-8 -*-
"""本地 GPT-SoVITS 服务的生命周期管理（蓝图 §3.85）：随桌宠起停、状态可读、绝不接管外部进程。

所有权语义（红线）：
- 端口已在跑 → state=running / owned=False：这是**用户自己启动**的服务，桌宠只当客户端，
  `stop_owned()` 对它永远是 no-op。
- 端口未跑且服务目录可用 → 后台守护线程 Popen（`runtime\\python.exe api_v2.py -a <host> -p <port>`，
  cwd=服务目录，Windows 加 CREATE_NO_WINDOW）→ starting → 轮询 TCP 就绪 → running / owned=True。
  只有 owned=True 的进程才允许 terminate。
- 状态文件（主进程唯一写者）每次迁移 tmp+os.replace 原子落盘；构造时只读回展示字段，
  进程重启后所有权必然丢失 → 一律 owned=False、pid=None，**绝不杀非本次启动的进程**。

顶层只 import stdlib；Popen/TCP/文件都是可注入边界（`popen=` / `probe=`），状态机纯逻辑可单测。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
from urllib.parse import urlparse

#: 合法的状态集合（状态文件读取时用于校验）
_STATES = ("starting", "running", "stopped", "failed")
#: 终止子进程时先礼后兵的等待秒数
_TERMINATE_WAIT_S = 5.0
#: stop_owned 等待启动线程退出的有界秒数
_STOP_JOIN_TIMEOUT_S = 0.5


SERVER_LOG_FILE_NAME = "voice-tts-server.log"


def server_log_file_path(status_path: str) -> str:
    """本地合成服务日志路径：与状态文件同目录（``voice-tts-server.log``）。"""
    base = os.path.dirname(os.path.abspath(status_path or SERVER_LOG_FILE_NAME))
    return os.path.join(base, SERVER_LOG_FILE_NAME)


def _default_popen(cmd, log_path=None, **kwargs):
    """默认 Popen 包装：stdout/stderr 落文件日志（防管道写满且保留服务端 traceback）。

    文件句柄只在 Popen 创建期间在父进程持有：子进程创建时已继承句柄，返回后父进程
    立即关闭自己的句柄即可，Windows/POSIX 都不影响子进程继续写日志，也避免句柄泄漏。
    """
    kwargs.setdefault("stdin", subprocess.DEVNULL)
    log_handle = None
    if log_path:
        parent = os.path.dirname(os.path.abspath(log_path))
        os.makedirs(parent, exist_ok=True)
        log_handle = open(log_path, "ab", buffering=0)
        kwargs["stdout"] = log_handle
        kwargs["stderr"] = log_handle
    else:
        kwargs.setdefault("stdout", subprocess.DEVNULL)
        kwargs.setdefault("stderr", subprocess.DEVNULL)
    try:
        return subprocess.Popen(cmd, **kwargs)
    finally:
        if log_handle is not None:
            log_handle.close()


def _split_host_port(url: str) -> tuple[str, int | None]:
    """从 HTTP URL 解析 host/port（无端口按 scheme 取 80/443，非法返回 ("", None)）。"""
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
    """子进程已退出则返回退出码；不支持 poll 的替身视为仍在跑。"""
    poll = getattr(proc, "poll", None)
    if poll is None:
        return None
    try:
        return poll()
    except Exception:
        return None


class GptSovitsServiceManager:
    """GPT-SoVITS api_v2 服务管理器（非 QObject，主进程持有，线程安全）。"""

    def __init__(self, *, service_dir: str, url: str, status_path: str, log=print,
                 popen=None, probe=None, ready_timeout_s: float = 180.0,
                 poll_interval_s: float = 1.0, adopt=None, server_log_path=None):
        self._service_dir = str(service_dir or "")
        self._url = str(url or "").rstrip("/")
        self._status_path = str(status_path or "")
        self._server_log_path = str(
            server_log_path
            or (server_log_file_path(self._status_path) if self._status_path else ""))
        self._log = log
        self._popen = popen or _default_popen
        # 宿主注入的进程收养钩子（如 Windows Job Object：父进程被强杀时内核连带结束子进程）
        self._adopt = adopt if callable(adopt) else None
        self._probe_impl = probe
        self._ready_timeout_s = float(ready_timeout_s)
        self._poll_interval_s = max(0.01, float(poll_interval_s))

        self._lock = threading.RLock()
        self._cancel = threading.Event()
        self._gen = 0
        self._thread: threading.Thread | None = None
        # 本进程自拉起的子进程（只有它允许被 terminate）
        self._proc = None
        self._pid: int | None = None
        self._owned = False

        self._host, self._port = _split_host_port(self._url)
        self._state = "stopped"
        self._reason = ""
        self._updated_at = self._now()
        self._restore_status()

    # ------------------------------------------------------------------ 公共契约

    def probe(self) -> bool:
        """端口是否在监听（注入优先；任何异常都按未就绪处理，不打断生命周期）。"""
        fn = self._probe_impl or self._tcp_probe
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
            # 探测期间可能已有并发调用走完了启动流程
            if self._busy():
                return
            if alive:
                self._transition_locked("running", owned=False, pid=None, reason="")
                return
            problem = self._blocker_locked()
            if problem:
                if self._state != "failed" or self._reason != problem:
                    self._transition_locked("failed", owned=False, pid=None, reason=problem)
                    self._log(f"GPT-SoVITS 服务不可用：{problem}")
                return
            self._gen += 1
            gen = self._gen
            cancel = threading.Event()
            self._cancel = cancel
            self._transition_locked("starting", owned=False, pid=None, reason="")
            thread = threading.Thread(
                target=self._start_worker, args=(gen, cancel),
                name="gpt-sovits-service", daemon=True)
            self._thread = thread
            thread.start()

    def stop_owned(self) -> None:
        """仅终止本进程拉起的服务；外部/未知来源的进程一律 no-op。"""
        with self._lock:
            self._gen += 1
            self._cancel.set()
            thread = self._thread
            if self._state == "starting" and self._proc is None:
                # 启动线程还没产出句柄：取消本次启动（线程见 cancel 会就地收拾自己 Popen 的孩子）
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
        """只读内存快照（不做 TCP 探测/磁盘扫描，调用方不会被网络阻塞）。"""
        with self._lock:
            return {
                "state": self._state,
                "pid": self._pid,
                "owned": self._owned,
                "url": self._url,
                "reason": self._reason,
                "updated_at": self._updated_at,
            }

    # ------------------------------------------------------------------ 内部：TCP 探测

    def _tcp_probe(self) -> bool:
        """1s 超时 TCP connect：api_v2 模型加载完才监听，连上即视为就绪。"""
        if not self._host or not self._port:
            return False
        try:
            with socket.create_connection((self._host, self._port), timeout=1.0):
                return True
        except OSError:
            return False

    # ------------------------------------------------------------------ 内部：状态机

    def _busy(self) -> bool:
        """启动中、或本进程持有的运行中服务 → 重入 no-op。"""
        with self._lock:
            return self._state == "starting" or (self._state == "running" and self._owned)

    def _blocker_locked(self) -> str:
        """启动前校验，返回不可启动原因（空串=可以启动）。"""
        if not self._host or not self._port:
            return f"服务地址无效：{self._url or '（空）'}"
        if not self._service_dir:
            return "未配置服务目录"
        if not os.path.isdir(self._service_dir):
            return f"服务目录不存在：{self._service_dir}"
        exe = self._python_exe()
        if not os.path.isfile(exe):
            return f"缺少 runtime\\python.exe：{exe}"
        script = os.path.join(self._service_dir, "api_v2.py")
        if not os.path.isfile(script):
            return f"缺少 api_v2.py：{script}"
        return ""

    def _python_exe(self) -> str:
        name = "python.exe" if os.name == "nt" else "python"
        return os.path.join(self._service_dir, "runtime", name)

    def _start_worker(self, gen: int, cancel: threading.Event) -> None:
        """守护线程：Popen → 轮询就绪 → running；超时/异常/早退 → failed。"""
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
            # 启动窗口内已被 stop_owned 取消：这个句柄还没登记，只能就地收拾
            self._terminate(orphan)
            return

        pid = self._pid
        deadline = time.monotonic() + self._ready_timeout_s
        while True:
            if cancel.is_set() or gen != self._gen:
                return  # 子进程由 stop_owned 负责终止
            if self.probe():
                with self._lock:
                    if cancel.is_set() or gen != self._gen:
                        return
                    self._transition_locked("running", owned=True, pid=pid, reason="")
                self._log(f"GPT-SoVITS 服务就绪：{self._url}（pid {pid}）")
                return
            exit_code = _poll_exit(proc)
            if exit_code is not None:
                self._fail(gen, cancel, f"进程已退出（退出码 {exit_code}），未监听 {self._url}")
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._fail(gen, cancel,
                            f"启动超时（{self._ready_timeout_s:g}s 内未监听 {self._url}）",
                            proc=proc)
                return
            if cancel.wait(min(self._poll_interval_s, remaining)):
                return  # 同上：stop_owned 终止

    @property
    def server_log_path(self) -> str:
        return self._server_log_path

    def _spawn(self):
        cmd = [self._python_exe(), "api_v2.py", "-a", self._host, "-p", str(self._port)]
        env = dict(os.environ)
        # 本机整合包默认开 CUDA Graph 捕获；一旦捕获期异常（如并发/显存抖动），
        # PyTorch CUDA caching allocator 会卡在 captures_underway 内部断言上，进程后续
        # 所有推理都报 INTERNAL ASSERT，客户端表现为静音包 + IncompleteRead 永久失败。
        # 关闭 CUDA Graph 走普通 PyTorch 推理，延迟同样稳定且不会毒化进程。
        env["CUDAGraph"] = "0"
        kwargs = {"cwd": self._service_dir, "env": env}
        if os.name == "nt":
            kwargs["creationflags"] = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if self._server_log_path and self._popen is _default_popen:
            kwargs["log_path"] = self._server_log_path
        self._log(f"启动 GPT-SoVITS 服务：{' '.join(cmd)}（cwd={self._service_dir}）")
        proc = self._popen(cmd, **kwargs)
        if self._adopt is not None:
            try:
                self._adopt(proc)
            except Exception:
                self._log("GPT-SoVITS 子进程收养钩子失败（不影响启动）")
        return proc

    def _fail(self, gen: int, cancel: threading.Event, reason: str, proc=None) -> None:
        """进入 failed（若已被 stop_owned 取消/代次过期则保持现状）。"""
        with self._lock:
            if cancel.is_set() or gen != self._gen:
                return
            self._proc = None
            self._transition_locked("failed", owned=False, pid=None, reason=reason)
        if proc is not None:
            self._terminate(proc)
        self._log(f"GPT-SoVITS 服务启动失败：{reason}")

    def _terminate(self, proc) -> None:
        """先 terminate，超时再 kill；任何异常都不冒泡。"""
        try:
            proc.terminate()
        except Exception as exc:
            self._log(f"终止 GPT-SoVITS 子进程失败：{type(exc).__name__}: {exc}")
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
        """状态迁移 + 原子写状态文件（调用方必须持锁）。"""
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
            self._log(f"GPT-SoVITS 状态文件写入失败：{exc}")

    def _restore_status(self) -> None:
        """读回上次状态仅用于展示：所有权/pid 一律不继承（保守语义）。"""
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
        # 上次进程留下的 starting 已无人在推进 → 收敛为 stopped；running 可由 probe 复核
        self._state = "stopped" if state == "starting" else state
        self._owned = False
        self._pid = None
        self._reason = str(raw.get("reason") or "")
        updated = raw.get("updated_at")
        if isinstance(updated, str) and updated:
            self._updated_at = updated
