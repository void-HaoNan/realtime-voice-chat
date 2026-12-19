# -*- coding: utf-8 -*-
"""构建产物清单式审核（发布门禁的独立审核层）。

用法（仓库根目录）::

    python scripts/audit_dist.py --app-dir dist-onedir/dsh-pet-standalone-webm-chat
    python scripts/audit_dist.py --exe dist-onedir/dsh-pet-standalone-webm-chat/dsh-pet-standalone-webm-chat.exe
    python scripts/audit_dist.py --environment

审核只读取本地文件，不运行 PyInstaller / Inno Setup、不启动应用、不联网。
检查项按清单逐条输出：

- 可执行入口与产物总大小（默认上限 350 MiB）；
- 必需文件（记忆语义模型、本地 OCR 模型与配置、服务包索引、桥接插件清单、
  应用图标、合规文档）；
- 禁用文件/模块（核心包不得携带 torch / transformers / faster_whisper /
  ctranslate2 / qwen_asr 等语音 ML；桥接插件不得带 node_modules）；
- 模型资源完整性（记忆模型 manifest 大小 + SHA256；OCR 模型存在且非空）；
- 注入依赖（keyring / aiohttp / certifi 及平台专用依赖）；
- 版本一致性（pet/__init__.py 与 packaging/dsh-pet.iss 默认版本）；
- 许可文件（LICENSE / THIRD_PARTY_NOTICES.md / PRIVACY.md / TRADEMARK.md /
  THIRD_PARTY_BUNDLE.md）。

退出码：0 = 全部通过；2 = 有阻断级失败项。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import verify_bundle_runtime as runtime_gate  # noqa: E402

SCHEMA_VERSION = 1
MAX_BUNDLE_BYTES = 350 * 1024 * 1024

REQUIRED_DOCS = (
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "PRIVACY.md",
    "TRADEMARK.md",
    "THIRD_PARTY_BUNDLE.md",
)
REQUIRED_RAPIDOCR_FILES = (
    "PP-OCRv6_det_small.onnx",
    "PP-OCRv6_rec_small.onnx",
    "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
)
REQUIRED_OCR_CONFIG_FILES = ("config.yaml", "default_models.yaml")
REQUIRED_PAYLOAD_FILES = (
    "assets/icon.ico",
    "packs/index.json",
    "integrations/dsh-pet-bridge/package.json",
)
REQUIRED_DEPENDENCIES = tuple(runtime_gate.MINIMUM_MODULES)
DOC_CONTENT_HINTS = {
    "LICENSE": ("Permission is hereby granted",),
    "THIRD_PARTY_NOTICES.md": ("Third-Party", "License"),
    "PRIVACY.md": ("零遥测", "外发数据", "接收方", "触发条件"),
    "TRADEMARK.md": ("MIT", "商标"),
    "THIRD_PARTY_BUNDLE.md": ("PySide6", "aiohttp", "rapidocr"),
}


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _check(checks, check_id, category, path, status, detail):
    checks.append({
        "id": check_id,
        "category": category,
        "path": str(path),
        "status": status,
        "detail": detail,
    })


def _file_check(checks, check_id, category, path: Path, *, min_bytes=1):
    path = Path(path)
    if not path.is_file():
        _check(checks, check_id, category, path, "fail", "缺失")
        return False
    try:
        size = path.stat().st_size
    except OSError as exc:
        _check(checks, check_id, category, path, "fail", f"无法读取大小：{exc}")
        return False
    if size < min_bytes:
        _check(checks, check_id, category, path, "fail",
               f"文件过小（{size} 字节 < {min_bytes}）")
        return False
    _check(checks, check_id, category, path, "pass", f"存在（{size} 字节）")
    return True


def _read_version(root: Path) -> tuple[str | None, str | None]:
    pet_version = None
    iss_version = None
    try:
        text = (root / "pet" / "__init__.py").read_text(encoding="utf-8")
        match = re.search(r"^__version__\s*=\s*['\"]([^'\"]+)['\"]", text, re.M)
        if match:
            pet_version = match.group(1)
    except OSError:
        pass
    try:
        text = (root / "packaging" / "dsh-pet.iss").read_text(encoding="utf-8")
        match = re.search(r'#define\s+MyAppVersion\s+"([^"]+)"', text)
        if match:
            iss_version = match.group(1)
    except OSError:
        pass
    return pet_version, iss_version


def _payload_path(root: Path, relative: str) -> Path:
    return runtime_gate.find_bundle_payload(root, Path(*relative.split("/")))


def _resolve_app_root(exe: Path, app_dir: Path | None) -> Path:
    if app_dir is not None:
        return app_dir
    parent = exe.parent
    if parent.name == "MacOS" and parent.parent.name == "Contents":
        return parent.parent.parent
    return parent


def _tree_size(root: Path) -> int:
    total = 0
    try:
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                try:
                    total += os.path.getsize(os.path.join(dirpath, name))
                except OSError:
                    continue
    except OSError:
        pass
    return total


def _disk_module_names(app_root: Path) -> set[str]:
    names: set[str] = set()
    for payload_root in runtime_gate.bundle_payload_roots(app_root):
        names |= runtime_gate._disk_module_names(payload_root)
    return names


def _collect_present_modules(exe: Path, app_root: Path, module_names=None):
    """返回 (模块名集合, archive_readable)。"""
    if module_names is not None:
        return set(module_names), True
    try:
        names = runtime_gate.frozen_module_names(exe)
        return names, True
    except Exception:
        return _disk_module_names(app_root), False


def _audit_version(checks, repo: Path):
    pet_version, iss_version = _read_version(repo)
    path = repo / "packaging" / "dsh-pet.iss"
    if not pet_version or not iss_version:
        _check(checks, "version.consistency", "version", path, "fail",
               f"读不到版本号（pet={pet_version!r}, iss={iss_version!r}）")
        return
    if pet_version != iss_version:
        _check(checks, "version.consistency", "version", path, "fail",
               f"版本不一致（pet={pet_version}，iss={iss_version}）")
        return
    _check(checks, "version.consistency", "version", path, "pass",
           f"版本一致：{pet_version}")


def _audit_docs(checks, root: Path, *, environment: bool):
    for name in REQUIRED_DOCS:
        path = root / name if environment else _payload_path(root, name)
        if not _file_check(checks, f"compliance.doc.{name}", "compliance", path):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        hints = DOC_CONTENT_HINTS.get(name) or ()
        missing = [hint for hint in hints if hint not in text]
        if missing:
            _check(checks, f"compliance.doc.{name}.content", "compliance", path,
                   "fail", "缺少关键口径：" + "、".join(missing))


def _audit_models(checks, root: Path, *, environment: bool, min_model_bytes=None):
    model_dir = (root / "resources" / "memory_models") if environment else _payload_path(
        root, "resources/memory_models"
    )
    kwargs = {}
    if min_model_bytes is not None:
        kwargs["min_model_bytes"] = int(min_model_bytes)
    code, summary = runtime_gate.verify_model_resources(model_dir, **kwargs)
    if code == 0:
        _check(checks, "model.memory", "models", model_dir, "pass",
               f"清单/大小/SHA256 校验通过（{len(summary.get('files') or [])} 个文件）")
    else:
        problems = summary.get("problems") or ["记忆模型资源校验失败"]
        _check(checks, "model.memory", "models", model_dir, "fail", "；".join(problems))

    rapidocr_dir = (root / "resources" / "rapidocr_models") if environment else _payload_path(
        root, "resources/rapidocr_models"
    )
    for name in REQUIRED_RAPIDOCR_FILES:
        _file_check(checks, f"model.rapidocr.{name}", "models", rapidocr_dir / name)
    for name in REQUIRED_OCR_CONFIG_FILES:
        config_path = (root / "rapidocr" / name) if environment else _payload_path(
            root, f"rapidocr/{name}"
        )
        if environment:
            # 源仓库没有 rapidocr wheel 的 yaml，只有打包产物才落盘。
            continue
        _file_check(checks, f"model.ocr_config.{name}", "models", config_path)


def _audit_manifest_assets(checks, root: Path, *, environment: bool):
    for relative in REQUIRED_PAYLOAD_FILES:
        path = (root / relative) if environment else _payload_path(root, relative)
        _file_check(checks, f"required.{relative}", "required", path)

    packs_path = (root / "packs" / "index.json") if environment else _payload_path(
        root, "packs/index.json"
    )
    if packs_path.is_file():
        try:
            raw = json.loads(packs_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or not isinstance(raw.get("packs"), list):
                _check(checks, "packs.schema", "required", packs_path, "fail",
                       "packs/index.json 缺少 packs 列表")
            else:
                _check(checks, "packs.schema", "required", packs_path, "pass",
                       f"schema={raw.get('schema')}，{len(raw['packs'])} 个服务包")
        except Exception as exc:  # noqa: BLE001 - 清单损坏必须判失败
            _check(checks, "packs.schema", "required", packs_path, "fail",
                   f"packs/index.json 无法解析：{type(exc).__name__}: {exc}")

    bridge_path = (root / "integrations" / "dsh-pet-bridge" / "package.json") if environment else _payload_path(
        root, "integrations/dsh-pet-bridge/package.json"
    )
    if bridge_path.is_file():
        try:
            raw = json.loads(bridge_path.read_text(encoding="utf-8"))
            declared = []
            if isinstance(raw, dict):
                for field in ("dependencies", "peerDependencies", "optionalDependencies"):
                    value = raw.get(field) or {}
                    if isinstance(value, dict):
                        declared.extend(str(key) for key in value)
            if declared:
                _check(checks, "bridge.zero_deps", "required", bridge_path, "fail",
                       "桥接插件声明了运行时依赖：" + ", ".join(sorted(declared)))
            else:
                _check(checks, "bridge.zero_deps", "required", bridge_path, "pass",
                       "零运行时依赖")
        except Exception as exc:  # noqa: BLE001 - 清单损坏必须判失败
            _check(checks, "bridge.zero_deps", "required", bridge_path, "fail",
                   f"package.json 无法解析：{type(exc).__name__}: {exc}")


def _audit_forbidden(checks, app_root: Path, present_modules: set[str], *,
                     check_modules: bool, check_disk: bool = True):
    if check_modules:
        found = runtime_gate.forbidden_ml_in_modules(present_modules)
        if found:
            _check(checks, "forbidden.ml_modules", "forbidden", app_root, "fail",
                   "冻结核心含禁止的语音 ML 模块：" + ", ".join(found))
        else:
            _check(checks, "forbidden.ml_modules", "forbidden", app_root, "pass",
                   "未发现禁止的语音 ML 模块")
    if not check_disk:
        return
    disk_found = runtime_gate.forbidden_ml_on_disk(app_root)
    if disk_found:
        _check(checks, "forbidden.ml_dirs", "forbidden", app_root, "fail",
               "产物目录含禁止的语音 ML 模块/目录：" + ", ".join(disk_found))
    else:
        _check(checks, "forbidden.ml_dirs", "forbidden", app_root, "pass",
               "产物目录未发现禁止的语音 ML 模块/目录")

    bridge_dirs = []
    for payload_root in runtime_gate.bundle_payload_roots(app_root):
        candidate = payload_root / "integrations" / "dsh-pet-bridge" / "node_modules"
        if candidate.exists():
            bridge_dirs.append(str(candidate))
    if bridge_dirs:
        _check(checks, "forbidden.bridge_node_modules", "forbidden", app_root, "fail",
               "桥接插件含 node_modules：" + "; ".join(bridge_dirs))
    else:
        _check(checks, "forbidden.bridge_node_modules", "forbidden", app_root, "pass",
               "桥接插件无 node_modules")


def _audit_dependencies(checks, app_root: Path, present_modules: set[str], *,
                        archive_readable: bool, target_platform: str | None):
    required = set(REQUIRED_DEPENDENCIES) | set(runtime_gate.platform_modules(target_platform))
    missing = runtime_gate.missing_modules(present_modules, required)
    if missing:
        _check(checks, "deps.required", "dependencies", app_root, "fail",
               "缺少运行时依赖：" + ", ".join(missing))
    else:
        _check(checks, "deps.required", "dependencies", app_root, "pass",
               f"{len(required)} 个运行时依赖齐全")
    if not archive_readable:
        _check(checks, "deps.archive", "dependencies", app_root, "skip",
               "exe 内嵌 PYZ 不可读，已回退到磁盘模块扫描")


def _audit_environment(checks, repo: Path):
    missing = runtime_gate.missing_environment_modules(
        set(REQUIRED_DEPENDENCIES) | set(runtime_gate.platform_modules())
    )
    if missing:
        _check(checks, "deps.environment", "dependencies", repo, "fail",
               "打包机缺少核心运行时依赖：" + ", ".join(missing))
    else:
        _check(checks, "deps.environment", "dependencies", repo, "pass",
               "打包机核心运行时依赖齐全")
    _audit_version(checks, repo)
    _audit_docs(checks, repo, environment=True)
    _audit_models(checks, repo, environment=True)
    _audit_manifest_assets(checks, repo, environment=True)


def run_audit(app_dir=None, exe=None, *, environment=False, repo=None,
              max_bytes=MAX_BUNDLE_BYTES, min_model_bytes=None,
              target_platform=None, module_names=None) -> dict:
    repo_root = Path(repo) if repo is not None else _repo_root()
    checks: list[dict] = []
    if environment:
        _check(checks, "environment.repo", "environment", repo_root, "pass",
               "检查源仓库清单与打包环境")
        _audit_environment(checks, repo_root)
        target = str(repo_root)
        total_bytes = None
    else:
        app_dir_path = Path(app_dir).resolve() if app_dir is not None else None
        exe_path = Path(exe).resolve() if exe is not None else None
        if exe_path is None and app_dir_path is not None:
            exe_path = runtime_gate.find_exe(app_dir_path)
        if app_dir_path is None and exe_path is not None:
            app_dir_path = _resolve_app_root(exe_path, None)
        if exe_path is None or not exe_path.is_file():
            _check(checks, "executable.main", "executable",
                   exe_path or app_dir_path or "", "fail", "未找到可执行入口")
            return _finish(checks, str(app_dir_path or exe_path or ""), None)
        app_root = _resolve_app_root(exe_path, app_dir_path)
        target = str(app_root)
        _file_check(checks, "executable.main", "executable", exe_path)
        total_bytes = _tree_size(app_root)
        if total_bytes <= 0:
            _check(checks, "size.total", "size", app_root, "fail", "产物为空")
        elif total_bytes > int(max_bytes):
            _check(checks, "size.total", "size", app_root, "fail",
                   f"产物过大（{total_bytes} 字节 > 上限 {int(max_bytes)} 字节）")
        else:
            _check(checks, "size.total", "size", app_root, "pass",
                   f"产物总大小 {total_bytes} 字节（上限 {int(max_bytes)}）")

        _audit_version(checks, repo_root)
        _audit_docs(checks, app_root, environment=False)
        _audit_models(checks, app_root, environment=False,
                      min_model_bytes=min_model_bytes)
        _audit_manifest_assets(checks, app_root, environment=False)
        present_modules, archive_readable = _collect_present_modules(
            exe_path, app_root, module_names
        )
        _audit_forbidden(checks, app_root, present_modules, check_modules=True)
        _audit_dependencies(
            checks, app_root, present_modules,
            archive_readable=archive_readable,
            target_platform=target_platform,
        )
    return _finish(checks, target, total_bytes)


def _finish(checks: list[dict], target: str, total_bytes) -> dict:
    failed = sum(1 for check in checks if check["status"] == "fail")
    passed = sum(1 for check in checks if check["status"] == "pass")
    skipped = sum(1 for check in checks if check["status"] == "skip")
    return {
        "schema_version": SCHEMA_VERSION,
        "target": target,
        "ok": failed == 0,
        "checks": checks,
        "total_bytes": total_bytes,
        "summary": {
            "total": len(checks),
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
        },
    }


def format_report(report: dict) -> str:
    lines = [f"dist 清单审核：{report.get('target', '')}", ""]
    for check in report.get("checks", []):
        lines.append(
            "[%s] %s / %s  %s"
            % (check["status"].upper(), check["category"], check["id"], check["detail"])
        )
    summary = report.get("summary", {})
    lines.append("")
    lines.append(
        "汇总：PASS %d / FAIL %d / SKIP %d（共 %d 项）"
        % (
            summary.get("passed", 0),
            summary.get("failed", 0),
            summary.get("skipped", 0),
            summary.get("total", 0),
        )
    )
    lines.append("结果：%s" % ("通过" if report.get("ok") else "阻断（退出码 2）"))
    return "\n".join(lines)


def _write_json(report: dict, path: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)


def build_parser():
    parser = argparse.ArgumentParser(
        description="按清单审核 onedir 产物/打包环境完整性（失败退出码 2）"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--app-dir", help="onedir 产物目录（或 macOS 的 .app）")
    group.add_argument("--exe", help="产物主程序路径")
    group.add_argument("--environment", action="store_true", help="只审核源仓库与打包环境")
    parser.add_argument("--json", nargs="?", const="-", metavar="PATH",
                        help="输出 JSON 报告；省略 PATH 或传 - 时写到 stdout")
    parser.add_argument("--max-bytes", type=int, default=MAX_BUNDLE_BYTES,
                        help="产物总大小上限（字节）")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    report = run_audit(
        app_dir=args.app_dir,
        exe=args.exe,
        environment=args.environment,
        max_bytes=args.max_bytes,
    )
    code = 0 if report["ok"] else 2
    if args.json == "-":
        print(json.dumps(report, ensure_ascii=True, indent=2))
        return code
    if args.json:
        _write_json(report, args.json)
    print(format_report(report))
    return code


if __name__ == "__main__":
    sys.exit(main())
