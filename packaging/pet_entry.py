# -*- coding: utf-8 -*-
"""
PyInstaller 打包入口。

不能直接用 pet/__main__.py（其中的相对导入 `from .app import main`
在 PyInstaller 冻结模式下会解析失败，导致依赖收集为空）。

构建命令（项目根目录）：
    python -m PyInstaller --noconfirm --clean --onefile --windowed --noupx ^
        --name dsh-pet-standalone-webm ^
        --collect-all imageio_ffmpeg ^
        --add-data "assets/characters;assets/characters" ^
        packaging/pet_entry.py

注意：`--runtime-tmpdir "."` 是按“进程当前工作目录”解析的，不是 exe 所在目录。
因此开机自启（pet/autostart.py）会先用 `start /D` 切到 exe 目录再启动；直接双击
exe 时资源管理器默认工作目录就是 exe 所在目录，行为一致。
"""

import json
import os
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path

# 同 pet/__main__：Qt 插件路径消毒必须最早（issue #323）
from pet.qt_plugin_sanitizer import sanitize_plugin_path as _sanitize_plugin_path

_sanitize_plugin_path()

from pet.runtime_cleanup import mark_frozen_runtime_dir

# onefile 运行目录的归属标记：本次启动标记自己，下一次启动才敢把这个目录当遗留
# 清理（没有本产品标记的 `_MEI*` 一律不删，见 pet/runtime_cleanup.py）。onedir
# 的 _MEIPASS 是安装目录里的 _internal，这里不会写任何东西。
mark_frozen_runtime_dir()

_STOP_DEFAULT_TIMEOUT = 8.0
_SERVICE_STATUS_NAMES = (
    "voice-asr-service.json",
    "voice-qwen3-asr-service.json",
    "voice-tts-service.json",
    "voice-douyinlive-service.json",
)


def _app_dir_name() -> str:
    try:
        from build_variant import VARIANT

        name = str(VARIANT).strip()
        if name:
            return f"dsh-pet-standalone-{name}"
    except Exception:
        pass
    return "dsh-pet-standalone"


def _config_base(env=None) -> Path:
    environ = os.environ if env is None else env
    if sys.platform == "win32":
        return Path(environ.get("APPDATA") or os.path.expanduser("~"))
    if sys.platform == "darwin":
        return Path(os.path.expanduser("~")) / "Library" / "Application Support"
    return Path(os.path.expanduser("~")) / ".config"


def _config_dir(env=None, base=None) -> Path:
    root = Path(base) if base is not None else _config_base(env)
    return root / _app_dir_name()


def _coerce_pid(value):
    if isinstance(value, bool):
        return None
    try:
        pid = int(value)
    except (TypeError, ValueError):
        return None
    return pid if pid > 0 else None


def _read_owned_service_pids(config_dir, self_pid) -> list[int]:
    directory = Path(config_dir)
    if not directory.is_dir():
        return []
    names = list(_SERVICE_STATUS_NAMES)
    try:
        for path in sorted(directory.glob("*-service.json")):
            if path.name not in names:
                names.append(path.name)
    except OSError:
        pass
    result: list[int] = []
    for name in names:
        try:
            raw = json.loads((directory / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(raw, dict) or raw.get("owned") is not True:
            continue
        pid = _coerce_pid(raw.get("pid"))
        if pid is None or pid == self_pid or pid in result:
            continue
        result.append(pid)
    return result


def _normalize_path(path) -> str:
    try:
        return os.path.normcase(os.path.realpath(os.path.abspath(str(path))))
    except (OSError, ValueError):
        return os.path.normcase(str(path))


def _proc_exe(proc) -> str:
    try:
        value = proc.exe()
    except Exception:
        value = ""
    if not value:
        info = getattr(proc, "info", None)
        if isinstance(info, dict):
            value = info.get("exe") or ""
    return str(value or "")


def _excluded_pids(psutil_module) -> set[int]:
    excluded = {os.getpid()}
    try:
        ppid = os.getppid()
        if ppid > 0:
            excluded.add(ppid)
    except OSError:
        pass
    if psutil_module is not None:
        try:
            parent = psutil_module.Process(os.getpid())
            for ancestor in parent.parents():
                pid = _coerce_pid(getattr(ancestor, "pid", 0))
                if pid:
                    excluded.add(pid)
        except Exception:
            pass
    return excluded


def _collect_stop_targets(psutil_module, target_exe, config_dir, excluded) -> dict:
    targets: dict[int, object] = {}
    if psutil_module is not None and target_exe:
        wanted = _normalize_path(target_exe)
        try:
            processes = list(psutil_module.process_iter())
        except Exception:
            processes = []
        for proc in processes:
            pid = _coerce_pid(getattr(proc, "pid", 0))
            if pid is None or pid in excluded:
                continue
            if _normalize_path(_proc_exe(proc)) != wanted:
                continue
            targets[pid] = proc
            try:
                for child in proc.children(recursive=True):
                    cpid = _coerce_pid(getattr(child, "pid", 0))
                    if cpid and cpid not in excluded:
                        targets[cpid] = child
            except Exception:
                pass
    if psutil_module is None:
        return targets
    for pid in _read_owned_service_pids(config_dir, os.getpid()):
        if pid in excluded or pid in targets:
            continue
        try:
            proc = psutil_module.Process(pid)
        except Exception:
            continue
        targets[pid] = proc
        try:
            for child in proc.children(recursive=True):
                cpid = _coerce_pid(getattr(child, "pid", 0))
                if cpid and cpid not in excluded:
                    targets.setdefault(cpid, child)
        except Exception:
            pass
    return targets


def _proc_alive(proc) -> bool:
    try:
        return bool(proc.is_running())
    except Exception:
        return False


def _stop_targets(targets: dict, timeout: float, *, clock=time.monotonic,
                  sleep=time.sleep) -> dict:
    result = {"stopped": [], "killed": [], "failed": []}
    if not targets:
        return result
    start = clock()
    budget = max(0.5, float(timeout))
    deadline = start + budget
    graceful_deadline = start + max(0.2, budget * 0.6)
    alive = dict(targets)
    for proc in list(alive.values()):
        try:
            proc.terminate()
        except Exception:
            pass
    while alive and clock() < graceful_deadline:
        for pid, proc in list(alive.items()):
            if not _proc_alive(proc):
                result["stopped"].append(pid)
                alive.pop(pid, None)
        if alive:
            sleep(min(0.05, max(0.0, graceful_deadline - clock())))
    for proc in list(alive.values()):
        try:
            proc.kill()
        except Exception:
            pass
    while alive and clock() < deadline:
        for pid, proc in list(alive.items()):
            if not _proc_alive(proc):
                result["killed"].append(pid)
                alive.pop(pid, None)
        if alive:
            sleep(min(0.05, max(0.0, deadline - clock())))
    result["failed"] = sorted(alive)
    result["stopped"].sort()
    result["killed"].sort()
    return result


def _write_stop_log(lines, log_dir=None) -> None:
    directory = Path(log_dir) if log_dir is not None else Path(tempfile.gettempdir())
    try:
        directory.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with (directory / "dsh-pet-stop.log").open("a", encoding="utf-8") as handle:
            for line in lines:
                handle.write(f"[{stamp}] {line}\n")
    except OSError:
        pass


def _run_stop(argv=None, *, env=None, timeout=None, target_exe=None, config_dir=None,
              psutil_module=None, clock=time.monotonic, sleep=time.sleep,
              log_dir=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if timeout is None:
        timeout = _STOP_DEFAULT_TIMEOUT
        if "--stop-timeout" in argv:
            index = argv.index("--stop-timeout")
            if index + 1 < len(argv):
                try:
                    timeout = max(0.5, min(30.0, float(argv[index + 1])))
                except (TypeError, ValueError):
                    pass
    if target_exe is None and getattr(sys, "frozen", False):
        target_exe = sys.executable
    directory = Path(config_dir) if config_dir is not None else _config_dir(env)
    if psutil_module is None:
        try:
            import psutil as psutil_module
        except Exception:
            psutil_module = None
    excluded = _excluded_pids(psutil_module)
    targets = _collect_stop_targets(psutil_module, target_exe, directory, excluded)
    result = _stop_targets(targets, timeout, clock=clock, sleep=sleep)
    lines = [
        f"stop targets={sorted(targets)} stopped={result['stopped']} "
        f"killed={result['killed']} failed={result['failed']}"
    ]
    _write_stop_log(lines, log_dir)
    return 1 if result["failed"] else 0


def _uninstall_data_targets(env=None, base=None) -> list[Path]:
    environ = os.environ if env is None else env
    root = Path(base) if base is not None else _config_base(environ)
    name = _app_dir_name()
    targets = [root / name]
    if name != "dsh-pet-standalone":
        legacy = root / "dsh-pet-standalone"
        if legacy.is_dir():
            targets.append(legacy)
    if sys.platform == "win32":
        local = environ.get("LOCALAPPDATA") or ""
        if local:
            shared = Path(local) / "dsh-pet-standalone"
            if shared.is_dir():
                targets.append(shared)
    return targets


def _is_link_like(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    attrs = getattr(info, "st_file_attributes", 0)
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _remove_data_dir(path: Path) -> str:
    if not path.exists() and not path.is_symlink():
        return "missing"
    if not path.name.startswith("dsh-pet-standalone"):
        return "skipped-unsafe-name"
    if _is_link_like(path):
        return "skipped-link"
    try:
        shutil.rmtree(path)
    except OSError as exc:
        return f"failed: {type(exc).__name__}: {exc}"
    return "deleted"


def _write_uninstall_data_log(lines, log_dir=None) -> None:
    directory = Path(log_dir) if log_dir is not None else Path(tempfile.gettempdir())
    try:
        directory.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with (directory / "dsh-pet-uninstall-data.log").open("a", encoding="utf-8") as handle:
            for line in lines:
                handle.write(f"[{stamp}] {line}\n")
    except OSError:
        pass


def _prompt_keep_data(targets, prompt=None) -> bool:
    text = (
        "是否保留配置、记忆、服务包与模型？\n\n"
        "选择「是」：保留以下目录，重新安装后可继续使用。\n"
        "选择「否」：彻底删除以下目录，删除后无法恢复：\n"
        + "\n".join(f"  {target}" for target in targets)
    )
    if prompt is not None:
        return bool(prompt("卸载确认", text))
    if sys.platform == "win32":
        try:
            import ctypes

            mb_yesno = 0x4
            mb_iconquestion = 0x20
            mb_defbutton1 = 0x0
            idno = 7
            code = ctypes.windll.user32.MessageBoxW(
                None, text, "卸载确认", mb_yesno | mb_iconquestion | mb_defbutton1
            )
            return code != idno
        except Exception:
            return True
    return True


def _run_uninstall_data(argv=None, *, env=None, prompt=None, log_dir=None,
                        base=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    targets = _uninstall_data_targets(env, base)
    if "--delete-data" in argv:
        keep = False
    elif "--keep-data" in argv:
        keep = True
    else:
        keep = _prompt_keep_data(targets, prompt=prompt)
    lines: list[str] = [f"action={'keep' if keep else 'delete'}"]
    failed = False
    for target in targets:
        if keep:
            lines.append(f"{target}: kept")
            continue
        status = _remove_data_dir(target)
        lines.append(f"{target}: {status}")
        if status.startswith("failed"):
            failed = True
    _write_uninstall_data_log(lines, log_dir)
    return 1 if failed else 0


if "--stop" in sys.argv:
    sys.exit(_run_stop())

if "--uninstall-data" in sys.argv:
    sys.exit(_run_uninstall_data())

if "--uninstall-cleanup" in sys.argv:
    # 卸载清理同样必须在 import pet.app 之前分流：否则参数会当成普通启动
    #（拉起素材库/ffmpeg/托盘），清理根本不执行。入口只透传退出码。
    from pet.uninstall_cleanup import main as uninstall_cleanup_main

    sys.exit(uninstall_cleanup_main())

if "--settings" in sys.argv:
    # exe 自启动参数分流：设置页独立进程必须在 import pet.app 之前分流，否则子进程
    # 会把整个桌宠（素材库/ffmpeg/托盘）再拉一份，独立进程省内存的前提就没了。
    # 用绝对导入：pet/__main__.py 的相对导入在 PyInstaller 顶层入口会解析失败
    #（见本文件模块 docstring），但作为包内模块 import 进来时相对导入正常。
    from pet.__main__ import _run_settings

    sys.exit(_run_settings())

if "--ocr-worker" in sys.argv:
    # 本地 OCR 的识别子进程（切片 5）。冻结包里 exe 自己就是解释器，所以识别子进程
    # 是"本 exe 加一个内部子命令"，路由**必须**登记在这里——冻结启动走的是本文件，
    # pet/__main__.py 不参与。同样必须在 import pet.app 之前分流：这条路径要的正是
    # "别把 Qt / 素材库 / 托盘拖进来"。
    from pet.__main__ import _run_ocr_worker

    sys.exit(_run_ocr_worker())

if "--local-asr-service" in sys.argv:
    # 本地语音转写（faster-whisper）HTTP 工作进程：同 --ocr-worker，冻结包里的
    # 子进程是"本 exe 加内部子命令"，必须在 import pet.app 之前分流。
    from pet.__main__ import _run_local_asr_worker

    sys.exit(_run_local_asr_worker())

from pet.app import main

if __name__ == "__main__":
    sys.exit(main())