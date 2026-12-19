# -*- coding: utf-8 -*-
"""发布门禁：清单审核 + 运行时自检（+ 可选启动/停止冒烟）。

用法（仓库根目录）::

    python scripts/release_gate.py --app-dir dist-onedir/dsh-pet-standalone-webm-chat
    python scripts/release_gate.py --exe dist-onedir/.../dsh-pet-standalone-webm-chat.exe
    python scripts/release_gate.py --environment
    python scripts/release_gate.py --app-dir ... --smoke --report gate-report.json

门禁步骤：
1. ``audit``：调用 ``scripts/audit_dist.py`` 的清单审核（大小/必需文件/禁用
   ML/模型资源/注入依赖/可执行入口/版本/许可文件）；
2. ``runtime``：调用 ``scripts/verify_bundle_runtime.py``（模块兜底、禁 ML 守卫、
   模型/合规文件/插件清单统一门禁；``--environment`` 走环境模式）；
3. ``smoke``（仅显式 ``--smoke`` 且非环境模式）：用隔离的临时数据目录启动产物，
   确认进程存活，再用官方 ``--stop`` 有界停止并确认退出。

任何一步失败都会留下 JSON 报告并返回非零；不会触碰用户真实配置目录。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import audit_dist  # noqa: E402
import verify_bundle_runtime as runtime_gate  # noqa: E402

CREATE_NO_WINDOW = 0x08000000
SMOKE_ALIVE_SECONDS = 2.0


def _resolve_exe(app_dir: Path | None, exe: Path | None) -> Path | None:
    if exe is not None:
        return Path(exe)
    if app_dir is not None:
        return runtime_gate.find_exe(Path(app_dir))
    return None


def _smoke_env(temp_root: Path) -> dict:
    env = dict(os.environ)
    appdata = temp_root / "appdata"
    local = temp_root / "localappdata"
    appdata.mkdir(parents=True, exist_ok=True)
    local.mkdir(parents=True, exist_ok=True)
    env["APPDATA"] = str(appdata)
    env["LOCALAPPDATA"] = str(local)
    env["XDG_CONFIG_HOME"] = str(appdata)
    return env


def _default_launch(exe: Path, env: dict):
    kwargs = {
        "cwd": str(Path(exe).parent),
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    return subprocess.Popen([str(exe)], **kwargs)


def _default_stop(exe: Path, env: dict, timeout: float) -> int:
    command = [str(exe), "--stop", "--stop-timeout", str(max(1, int(timeout)))]
    result = subprocess.run(
        command,
        cwd=str(Path(exe).parent),
        env=env,
        capture_output=True,
        timeout=max(5.0, float(timeout) + 5.0),
    )
    return int(result.returncode)


def _run_smoke(exe: Path, *, timeout: float = 30.0, launch=None, stop=None,
               sleep=time.sleep, clock=time.monotonic) -> dict:
    launch = launch or _default_launch
    stop = stop or _default_stop
    temp_root = Path(tempfile.mkdtemp(prefix="dsh-pet-gate-"))
    env = _smoke_env(temp_root)
    process = None
    result = {"ok": False, "exe": str(exe), "stopped": False, "early_exit": None}
    try:
        process = launch(Path(exe), env)
        deadline = clock() + min(max(0.1, float(timeout)), SMOKE_ALIVE_SECONDS)
        while clock() < deadline:
            code = process.poll()
            if code is not None:
                result["early_exit"] = code
                result["error"] = f"应用启动后提前退出（退出码 {code}）"
                return result
            sleep(0.05)
        stop_code = stop(Path(exe), env, timeout)
        wait_deadline = clock() + max(0.5, float(timeout))
        while clock() < wait_deadline:
            if process.poll() is not None:
                result["stopped"] = True
                break
            sleep(0.05)
        if not result["stopped"]:
            try:
                process.terminate()
            except Exception:
                pass
            result["error"] = "--stop 超时，进程未在预算内退出"
            return result
        if stop_code != 0:
            result["error"] = f"--stop 返回非零退出码：{stop_code}"
            return result
        result["ok"] = True
        return result
    finally:
        if process is not None:
            try:
                if process.poll() is None:
                    process.kill()
            except Exception:
                pass
        shutil.rmtree(temp_root, True)


def run_gate(app_dir=None, exe=None, *, environment=False, repo=None,
             max_bytes=audit_dist.MAX_BUNDLE_BYTES, min_model_bytes=None,
             target_platform=None, module_names=None, report_path=None,
             smoke=False, timeout=30.0, audit_fn=None, runtime_fn=None,
             smoke_fn=None) -> dict:
    repo_root = Path(repo) if repo is not None else audit_dist._repo_root()
    app_dir_path = Path(app_dir).resolve() if app_dir is not None else None
    exe_path = Path(exe).resolve() if exe is not None else None
    report = {
        "ok": False,
        "environment": bool(environment),
        "app_dir": str(app_dir_path) if app_dir_path else None,
        "exe": str(exe_path) if exe_path else None,
        "steps": [],
    }
    failure = None

    def step(name, action):
        nonlocal failure
        try:
            value = action()
        except Exception as exc:  # noqa: BLE001 - 门禁失败必须写入报告
            report["steps"].append({
                "name": name,
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
            })
            failure = failure or exc
            return None
        report["steps"].append({"name": name, "ok": True})
        return value

    def _audit():
        if audit_fn is not None:
            result = audit_fn()
        else:
            result = audit_dist.run_audit(
                app_dir=app_dir_path,
                exe=exe_path,
                environment=environment,
                repo=repo_root,
                max_bytes=max_bytes,
                min_model_bytes=min_model_bytes,
                target_platform=target_platform,
                module_names=module_names,
            )
        if not isinstance(result, dict) or not result.get("ok"):
            checks = result.get("checks", []) if isinstance(result, dict) else []
            failed = [
                str(check.get("id")) for check in checks
                if isinstance(check, dict) and check.get("status") == "fail"
            ]
            raise RuntimeError(
                "清单审核未通过：%d 项失败%s"
                % (len(failed), ("：" + ", ".join(failed[:10])) if failed else "")
            )
        report["audit"] = {
            "ok": True,
            "summary": result.get("summary", {}),
            "total_bytes": result.get("total_bytes"),
        }
        return result

    def _runtime():
        if runtime_fn is not None:
            code, summary = runtime_fn()
        elif environment:
            code, summary = runtime_gate.verify_environment()
        else:
            code, summary = runtime_gate.verify(app_dir_path, exe_path)
        if code != 0:
            error = summary.get("error") or f"runtime gate exit {code}"
            if summary.get("missing"):
                error += "；missing=" + ", ".join(summary["missing"])
            if summary.get("forbidden_ml"):
                error += "；forbidden_ml=" + ", ".join(summary["forbidden_ml"])
            raise RuntimeError(f"运行时门禁未通过（exit {code}）：{error}")
        report["runtime"] = {
            "ok": True,
            "exit_code": code,
            "required_modules": summary.get("required_modules"),
            "forbidden_ml": summary.get("forbidden_ml") or [],
        }
        return summary

    def _smoke():
        if environment:
            raise RuntimeError("--environment 模式不能执行启动冒烟")
        resolved = _resolve_exe(app_dir_path, exe_path)
        if resolved is None or not Path(resolved).is_file():
            raise RuntimeError("找不到可执行入口，无法执行启动冒烟")
        if smoke_fn is not None:
            result = smoke_fn(Path(resolved))
        else:
            result = _run_smoke(Path(resolved), timeout=timeout)
        if not result.get("ok"):
            raise RuntimeError(result.get("error") or "启动冒烟失败")
        report["smoke"] = result
        return result

    try:
        step("audit", _audit)
        if failure is None:
            step("runtime", _runtime)
        if failure is None and smoke:
            step("smoke", _smoke)
    except Exception as exc:  # noqa: BLE001
        failure = failure or exc

    report["ok"] = failure is None
    if failure is not None:
        report["error"] = f"{type(failure).__name__}: {failure}"
    if report_path:
        _write_report(report, report_path)
    return report


def _write_report(report: dict, path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def build_parser():
    parser = argparse.ArgumentParser(
        description="发布门禁：清单审核 → 运行时门禁 → 可选启动/停止冒烟"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--app-dir", help="onedir 产物目录（或 macOS 的 .app）")
    group.add_argument("--exe", help="产物主程序路径")
    group.add_argument("--environment", action="store_true", help="只审核源仓库与打包环境")
    parser.add_argument("--smoke", action="store_true", help="执行启动→--stop 冒烟")
    parser.add_argument("--timeout", type=float, default=30.0,
                        help="启动/停止冒烟超时秒数")
    parser.add_argument("--report", help="门禁 JSON 报告路径")
    parser.add_argument("--max-bytes", type=int, default=audit_dist.MAX_BUNDLE_BYTES,
                        help="产物总大小上限（字节）")
    parser.add_argument("--json", action="store_true", help="stdout 输出 JSON 报告")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    report = run_gate(
        app_dir=args.app_dir,
        exe=args.exe,
        environment=args.environment,
        max_bytes=args.max_bytes,
        report_path=args.report,
        smoke=args.smoke,
        timeout=args.timeout,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=True, indent=2))
    else:
        print(
            "release gate: %s" % ("PASS" if report["ok"] else "FAIL"),
            flush=True,
        )
        for item in report.get("steps", []):
            state = "ok" if item.get("ok") else "fail"
            detail = item.get("error") or ""
            print(f"  [{state}] {item.get('name')} {detail}".rstrip())
        if report.get("error"):
            print("error: " + report["error"], file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
