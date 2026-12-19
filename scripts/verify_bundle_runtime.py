# -*- coding: utf-8 -*-
"""打包产物核心运行时依赖自检：keyring / aiohttp / certifi 必须真的进了包。

**为什么需要它**：PyInstaller 在包装不上某个依赖时常常只打印一行 WARNING
就继续构建，产物静默缺模块；用户拿到包后，语音合成凭据（keyring）或豆包云
流式 ASR（aiohttp）才会在运行期报错——而打包版用户根本没地方 pip install。
构建期判红是唯一能拦住它的位置。

**怎么判**（不依赖网络、不启动 GUI）：

1. 在**打包机环境**里算出核心运行时依赖的导入闭包，这就是应用运行时真正要用的模块集；
   打包机缺依赖就直接判失败。
2. 从**产物 exe** 里读真实清单：CArchive → 内嵌 `PYZ.pyz` → 模块名集合，
   再并上 `_internal` 目录里落盘的 `.py/.pyd/.so`（`--collect-all` 会把包源码
   作为数据文件复制一份，两条路都要认）。
3. 闭包里缺任何一个 → 中止构建。

注意两个**踩过的坑**，都会让判定假红（构建期中止一个本来正常的产物）：

* 只看 `_internal/` 目录会假阴性。纯 Python 依赖只进 exe 内嵌的 PYZ，磁盘上
  根本没有对应目录，漏了它运行时就是 ImportError。
* 闭包不能按「`import <pkg>` 之后 `sys.modules` 里所有非标准库模块」算：那样会
  把启动期注入的模块（`.pth` / `sitecustomize`）与运行时合成模块一并算成"必须有"。
  实际踩到的假红见 `_has_packable_source` 与 `import_closure` 的说明。

用法：
    python scripts/verify_bundle_runtime.py --app-dir dist-onedir/dsh-pet-standalone-webm-chat
    python scripts/verify_bundle_runtime.py --exe <path to exe>
    python scripts/verify_bundle_runtime.py --environment

退出码：0 通过；2 目录/exe 缺失；3 清单读不出来；4 缺模块；
5 打包机缺核心运行时依赖（keyring / aiohttp / certifi 或平台专用依赖）；
6 记忆语义模型/随包合规文件/插件清单等资源缺失或不符；
7 冻结核心含禁止的语音 ML 模块或目录（torch / transformers / faster_whisper /
ctranslate2 / qwen_asr 等）。
stdout 末行打印 JSON 摘要（ASCII），供构建脚本记录。
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path

# 底部兜底清单：即使闭包测量退化（例如打包机装了依赖但 import 抛错被吞），
# 这些模块也必须在包里。
#
# `keyring` 在列（2026-10-17）：豆包云语音合成把 API Key 存系统钥匙串，而
# **no-chat 变体原先把它和 `pet.chat` 一起排除**——用户填了 Key、界面报
# 「已保存」，主宠进程读到的却是空串，后端永远自报「没配 Key」。静默、且看不见，
# 所以放进这份清单：任何变体少带它，构建期就判红（退出码 4）。
# `aiohttp` / `certifi` 是豆包云流式 ASR 的 WS 客户端依赖。
MINIMUM_MODULES = (
    "keyring",
    "keyring.backends",
    "aiohttp",
    "aiohttp.client",
    "certifi",
)

# 新增核心功能模块（2026-12-19 起的设置/向导/回退/本地 ASR 等）：这些模块要么在
# 函数内懒 import、要么依赖运行时动态 seam，PyInstaller 静态分析不保证收全，因此
# 三个构建脚本显式 hidden-import，并在产物侧由本门禁按模块名复核。全部变体都带。
BUNDLED_APP_MODULES = (
    "realtime_voice_chat.gpu_gate",
    "realtime_voice_chat.asr_filter",
    "pet.onboarding_wizard",
    "pet.voice_components",
    "pet.voice_fallback",
    "pet.voice_fallback_dialog",
    "pet.settings_environment",
    "pet.settings_draft",
    "pet.settings_memory_domain",
    "realtime_voice_chat.service_pack_manifest",
    "realtime_voice_chat.service_pack",
    "pet.service_pack_host",
    "pet.service_pack_ui",
    "pet.memory.service",
    "pet.memory.store",
    "pet.memory.migrate",
    "pet.memory.policy",
    "pet.memory.retrieval",
    "pet.memory.embedding",
    "pet.memory.extract",
    "pet.memory.consolidate",
    "pet.memory.scheduler",
    "pet.memory.sinks",
    "pet.memory.voice_adapter",
)

# chat 变体专属（no-chat 变体 --exclude-module pet.chat）：仅当产物里存在 pet.chat 时要求。
CHAT_APP_MODULES = (
    "pet.chat.ai_context",
    "pet.chat.http_pool",
)

# **平台专用**兜底：只在"目标平台就是它"时要求。
#
# 三端共用一个 `verify()`：`build_linux.sh` / `build_macos.sh` 调的就是这个函数。
# 干净的 Linux/macOS 构建不会安装下面这些 Windows-only 依赖，无条件要求会把本来
# 正确的产物判红。要修的是"条件"，不是给另外两个平台也补一份收集参数。
#
# `win32ctypes`（pywin32-ctypes）是**本项目选定的** keyring Windows 后端依赖——不是
# "不显式收就必然不可用"：PyInstaller 自带的 hook 通常收得到它，`keyring.backends.Windows`
# 在 ImportError 时还会回退到 pywin32 的 `pywintypes`/`win32cred`。钉进门禁的理由是：
# 那条收集是**隐式**的，与 keyring 版本失配时会静默丢，而症状（凭据只活在写它的进程
# 内存里、界面仍说"已保存"）在用户侧看不见。显式声明让它在构建期就可知。
WINDOWS_ONLY_MODULES = (
    "win32ctypes.pywin32.win32cred",
)

#: 随包分发的记忆语义模型资源（`resources/memory_models/`）。
#: 构建前 `--environment` 校验仓库资源；产物侧 `--app-dir` 校验包内载荷。
#: 判据是 `manifest.json` 的 SHA256 + 字节大小，并要求模型本体不小于下限，
#: 防止占位文件/截断文件静默通过（模型缺失时产品会静默退化为纯 BM25，
#: 只有构建期能拦住「以为带了语义召回、其实没带」）。
MEMORY_MODEL_RELATIVE_DIR = ("resources", "memory_models")
MEMORY_MODEL_MANIFEST = "manifest.json"
MEMORY_MODEL_REQUIRED_FILES = (
    "bge-small-zh-v1.5-int8.onnx",
    "tokenizer.json",
)
MEMORY_MODEL_MIN_BYTES = 20 * 1024 * 1024

#: 模型资源校验失败的退出码（与缺模块的 4 区分）。
MODEL_GATE_EXIT_CODE = 6

#: 冻结核心禁止携带的语音 ML 模块/目录（核心瘦身红线：这些走服务包/外部安装，
#: 不随核心 onedir 分发；出现即判失败）。
FORBIDDEN_ML_EXIT_CODE = 7
FORBIDDEN_ML_MODULES = (
    "torch",
    "torchaudio",
    "torchvision",
    "transformers",
    "faster_whisper",
    "ctranslate2",
    "qwen_asr",
    "accelerate",
    "safetensors",
    "bitsandbytes",
)

#: 随包合规文件（三端构建都必须打进产物数据根）。
REQUIRED_BUNDLE_DOCS = (
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "PRIVACY.md",
    "TRADEMARK.md",
    "THIRD_PARTY_BUNDLE.md",
)

#: 随包数据清单：服务包索引 + 桥接插件（零依赖红线）。
PACKS_INDEX_RELATIVE = ("packs", "index.json")
BRIDGE_MANIFEST_RELATIVE = ("integrations", "dsh-pet-bridge", "package.json")
ASSET_GATE_EXIT_CODE = MODEL_GATE_EXIT_CODE


def platform_modules(platform: str | None = None) -> tuple[str, ...]:
    """目标平台必须随包的平台专用模块（纯函数，便于按平台直接断言）。"""
    target = sys.platform if platform is None else platform
    return WINDOWS_ONLY_MODULES if target.startswith("win") else ()


def _top_level_modules() -> tuple[str, ...]:
    return tuple(sorted({name.split(".")[0] for name in MINIMUM_MODULES}))


def missing_environment_modules(modules=None) -> list[str]:
    """打包机环境里缺哪些必需模块（只探测 spec，不导入模块本体）。"""
    required = set(modules if modules is not None else MINIMUM_MODULES)
    required |= set(platform_modules())
    missing: list[str] = []
    for name in sorted(required):
        try:
            spec = importlib.util.find_spec(name)
        except (ImportError, ValueError, AttributeError):
            spec = None
        if spec is None:
            missing.append(name)
    return missing


def default_model_resource_dir() -> Path:
    """仓库内的记忆模型资源目录。"""
    return Path(__file__).resolve().parents[1].joinpath(*MEMORY_MODEL_RELATIVE_DIR)


def find_bundle_payload(app_dir: Path, relative: Path) -> Path:
    """在产物里按存在性定位一段相对路径（三端载荷目录不同，不硬编码平台）。

    Windows/Linux onedir 在 ``<app>/_internal/``；macOS ``.app`` 数据在
    ``Contents/Resources``（部分版本在 ``Contents/Frameworks``）；也兼容直接
    落在产物根。找不到时返回常规落点 ``_internal`` 便于报错定位。
    """
    candidates = (
        app_dir / "_internal" / relative,
        app_dir / "Contents" / "Resources" / relative,
        app_dir / "Contents" / "Frameworks" / relative,
        app_dir / relative,
    )
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_model_manifest(raw) -> tuple[dict[str, str], dict[str, int]] | None:
    if not isinstance(raw, dict):
        return None
    files = raw.get("files") if isinstance(raw.get("files"), dict) else raw
    if not isinstance(files, dict):
        return None
    hashes: dict[str, str] = {}
    sizes: dict[str, int] = {}
    for name, value in files.items():
        if not isinstance(name, str) or not name:
            continue
        if isinstance(value, str) and value.strip():
            hashes[name] = value.strip().lower()
        elif isinstance(value, dict):
            digest = value.get("sha256") or value.get("sha")
            if isinstance(digest, str) and digest.strip():
                hashes[name] = digest.strip().lower()
            size = value.get("size")
            if isinstance(size, int) and not isinstance(size, bool) and size >= 0:
                sizes[name] = size
    extra_sizes = raw.get("sizes")
    if isinstance(extra_sizes, dict):
        for name, value in extra_sizes.items():
            if (isinstance(name, str) and name
                    and isinstance(value, int) and not isinstance(value, bool)
                    and value >= 0):
                sizes[name] = value
    if not hashes and not sizes:
        return None
    return hashes, sizes


def verify_model_resources(
    directory: Path | None = None,
    *,
    manifest: dict | None = None,
    min_model_bytes: int = MEMORY_MODEL_MIN_BYTES,
) -> tuple[int, dict]:
    """校验记忆模型目录：必需文件存在 + 清单大小 + SHA256。

    返回 ``(0, summary)`` 或 ``(6, summary)``；不抛异常。
    """
    target = Path(directory) if directory is not None else default_model_resource_dir()
    summary: dict = {
        "model_dir": str(target),
        "exists": target.is_dir(),
        "manifest": MEMORY_MODEL_MANIFEST,
        "required_files": list(MEMORY_MODEL_REQUIRED_FILES),
        "files": [],
        "problems": [],
    }
    if not summary["exists"]:
        summary["problems"].append(f"记忆模型目录不存在：{target}")
        return MODEL_GATE_EXIT_CODE, summary

    raw_manifest = manifest
    if raw_manifest is None:
        manifest_path = target / MEMORY_MODEL_MANIFEST
        if not manifest_path.is_file():
            summary["problems"].append(f"缺少清单：{manifest_path}")
            return MODEL_GATE_EXIT_CODE, summary
        try:
            raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - 清单损坏必须判失败
            summary["problems"].append(f"清单无法解析：{type(exc).__name__}: {exc}")
            return MODEL_GATE_EXIT_CODE, summary
    normalized = _normalize_model_manifest(raw_manifest)
    if normalized is None:
        summary["problems"].append("清单格式非法（缺少 files 摘要表）")
        return MODEL_GATE_EXIT_CODE, summary
    hashes, sizes = normalized

    for name in MEMORY_MODEL_REQUIRED_FILES:
        if name not in hashes or name not in sizes:
            summary["problems"].append(
                f"清单缺少必需文件的 sha256/size：{name}"
            )
    names = sorted(set(hashes) | set(sizes) | set(MEMORY_MODEL_REQUIRED_FILES))
    for name in names:
        path = target / name
        entry: dict = {
            "name": name,
            "exists": path.is_file(),
            "size": None,
            "expected_size": sizes.get(name),
            "sha256": None,
            "expected_sha256": hashes.get(name),
            "ok": False,
        }
        if not entry["exists"]:
            entry["problem"] = "文件不存在"
            summary["problems"].append(f"{name}：文件不存在（{path}）")
            summary["files"].append(entry)
            continue
        try:
            entry["size"] = path.stat().st_size
            entry["sha256"] = _sha256_file(path)
        except OSError as exc:
            entry["problem"] = f"读取失败：{exc}"
            summary["problems"].append(f"{name}：读取失败：{exc}")
            summary["files"].append(entry)
            continue
        problems: list[str] = []
        expected_size = sizes.get(name)
        if expected_size is not None and entry["size"] != expected_size:
            problems.append(
                f"大小不符（期望 {expected_size}，实际 {entry['size']}）"
            )
        if name == MEMORY_MODEL_REQUIRED_FILES[0] and entry["size"] < min_model_bytes:
            problems.append(
                f"模型文件过小（{entry['size']} < {min_model_bytes} 字节）"
            )
        expected_hash = hashes.get(name)
        if expected_hash and entry["sha256"] != expected_hash:
            problems.append(
                f"sha256 不符（期望 {expected_hash}，实际 {entry['sha256']}）"
            )
        if problems:
            entry["problem"] = "；".join(problems)
            summary["problems"].append(f"{name}：{entry['problem']}")
        else:
            entry["ok"] = True
        summary["files"].append(entry)

    if summary["problems"]:
        return MODEL_GATE_EXIT_CODE, summary
    return 0, summary


def forbidden_ml_in_modules(present: set[str]) -> list[str]:
    """冻结模块名集合里命中的禁止语音 ML 顶层包（纯函数）。"""
    forbidden = set(FORBIDDEN_ML_MODULES)
    found: set[str] = set()
    for name in present or ():
        top = str(name).split(".")[0]
        if top in forbidden:
            found.add(top)
    return sorted(found)


def bundle_payload_roots(app_dir: Path) -> tuple[Path, ...]:
    """产物里可能承载模块/数据文件的根目录（三端布局兼容）。"""
    candidates = (
        app_dir / "_internal",
        app_dir / "Contents" / "Resources",
        app_dir / "Contents" / "Frameworks",
    )
    roots: list[Path] = []
    for candidate in candidates:
        try:
            if candidate.is_dir() and candidate not in roots:
                roots.append(candidate)
        except OSError:
            continue
    return tuple(roots) or (app_dir,)


def _ml_name_token(name: str) -> str:
    lower = name.lower()
    for suffix in (".dist-info", ".egg-info", ".py", ".pyd", ".so", ".dll"):
        if lower.endswith(suffix):
            lower = lower[: -len(suffix)]
            break
    lower = lower.split(".")[0]
    if "-" in lower:
        lower = lower.split("-")[0]
    return lower


def _matches_forbidden_ml(token: str, forbidden: set[str]) -> str | None:
    if token in forbidden:
        return token
    for name in forbidden:
        if token.startswith(name + "_"):
            return name
    return None


def forbidden_ml_on_disk(app_dir: Path) -> list[str]:
    """扫描产物数据目录，找出禁止随核心分发的语音 ML 模块/目录。"""
    forbidden = set(FORBIDDEN_ML_MODULES)
    found: set[str] = set()
    for root in bundle_payload_roots(Path(app_dir)):
        try:
            for _dirpath, dirnames, filenames in os.walk(root):
                for dirname in list(dirnames):
                    matched = _matches_forbidden_ml(_ml_name_token(dirname), forbidden)
                    if matched:
                        found.add(matched)
                        dirnames.remove(dirname)
                for filename in filenames:
                    matched = _matches_forbidden_ml(_ml_name_token(filename), forbidden)
                    if matched:
                        found.add(matched)
        except OSError:
            continue
    return sorted(found)


def _verify_manifest_assets(app_root: Path) -> tuple[dict, list[str]]:
    """校验随包合规文件、服务包索引与桥接插件清单。"""
    summary: dict = {
        "docs": [],
        "packs": {},
        "bridge": {},
        "problems": [],
    }
    problems: list[str] = summary["problems"]
    for name in REQUIRED_BUNDLE_DOCS:
        path = find_bundle_payload(app_root, Path(name))
        entry = {"name": name, "path": str(path), "exists": path.is_file(), "size": None}
        if entry["exists"]:
            try:
                entry["size"] = path.stat().st_size
            except OSError:
                entry["exists"] = False
        if not entry["exists"] or (entry["size"] or 0) <= 0:
            problems.append(f"缺少随包合规文件：{name}（{path}）")
        summary["docs"].append(entry)

    packs_path = find_bundle_payload(app_root, Path(*PACKS_INDEX_RELATIVE))
    packs_entry: dict = {
        "path": str(packs_path),
        "exists": packs_path.is_file(),
        "packs": None,
        "problems": [],
    }
    if not packs_entry["exists"]:
        packs_entry["problems"].append(f"缺少服务包索引：{packs_path}")
    else:
        try:
            raw = json.loads(packs_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or not isinstance(raw.get("packs"), list):
                packs_entry["problems"].append("packs/index.json 格式非法（缺少 packs 列表）")
            else:
                packs_entry["packs"] = len(raw["packs"])
        except Exception as exc:  # noqa: BLE001 - 清单损坏必须判失败
            packs_entry["problems"].append(
                f"packs/index.json 无法解析：{type(exc).__name__}: {exc}"
            )
    summary["packs"] = packs_entry
    problems.extend(packs_entry["problems"])

    bridge_path = find_bundle_payload(app_root, Path(*BRIDGE_MANIFEST_RELATIVE))
    bridge_entry: dict = {
        "path": str(bridge_path),
        "exists": bridge_path.is_file(),
        "problems": [],
    }
    if not bridge_entry["exists"]:
        bridge_entry["problems"].append(f"缺少桥接插件清单：{bridge_path}")
    else:
        try:
            raw = json.loads(bridge_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                bridge_entry["problems"].append("桥接插件 package.json 格式非法")
            else:
                declared: list[str] = []
                for field in ("dependencies", "peerDependencies", "optionalDependencies"):
                    value = raw.get(field) or {}
                    if isinstance(value, dict):
                        declared.extend(str(key) for key in value)
                if declared:
                    bridge_entry["problems"].append(
                        "桥接插件声明了运行时依赖（必须零依赖）：" + ", ".join(sorted(declared))
                    )
        except Exception as exc:  # noqa: BLE001 - 清单损坏必须判失败
            bridge_entry["problems"].append(
                f"桥接插件 package.json 无法解析：{type(exc).__name__}: {exc}"
            )
    summary["bridge"] = bridge_entry
    problems.extend(bridge_entry["problems"])
    return summary, problems


def verify_bundle_assets(
    app_root: Path,
    *,
    min_model_bytes: int = MEMORY_MODEL_MIN_BYTES,
) -> tuple[int, dict]:
    """统一门禁：记忆模型资源 + 合规文件 + 服务包索引 + 桥接插件清单。

    返回 ``(0, summary)`` 或 ``(6, summary)``；模型资源先校验，失败时
    ``summary["error"]`` 为 ``memory-model-resources-invalid``，其余资源失败为
    ``bundle-assets-invalid``。
    """
    root = Path(app_root)
    model_dir = find_bundle_payload(root, Path(*MEMORY_MODEL_RELATIVE_DIR))
    model_code, model_summary = verify_model_resources(
        model_dir, min_model_bytes=min_model_bytes
    )
    assets_summary, problems = _verify_manifest_assets(root)
    summary: dict = {
        "model_dir": str(model_dir),
        "memory_model": model_summary,
        "docs": assets_summary["docs"],
        "packs": assets_summary["packs"],
        "bridge": assets_summary["bridge"],
        "problems": list(model_summary.get("problems") or []) + problems,
    }
    if model_code:
        summary["error"] = "memory-model-resources-invalid"
        return model_code, summary
    if problems:
        summary["error"] = "bundle-assets-invalid"
        return ASSET_GATE_EXIT_CODE, summary
    return 0, summary


def verify_environment() -> tuple[int, dict]:
    required = sorted(set(MINIMUM_MODULES) | set(platform_modules()))
    missing = missing_environment_modules(required)
    summary = {
        "required_modules": len(required),
        "checked": required,
        "missing": missing,
    }
    if missing:
        return 5, {**summary, "error": "runtime-dependencies-missing-in-build-env"}
    model_code, model_summary = verify_model_resources()
    summary["memory_model"] = model_summary
    if model_code:
        return model_code, {
            **summary,
            "error": "memory-model-resources-invalid",
        }
    repo_root = Path(__file__).resolve().parents[1]
    assets_summary, problems = _verify_manifest_assets(repo_root)
    summary["assets"] = assets_summary
    if problems:
        summary["error"] = "bundle-assets-invalid"
        return ASSET_GATE_EXIT_CODE, summary
    return 0, summary


def _has_packable_source(module) -> bool:
    """这个模块有值得打进包的源码吗？

    两个「不算」的情形（2026-09-22 实测踩到，两条都曾让真产物被判红）：

    * **运行时合成模块**：``cython_runtime`` 没有 ``__file__``——它由 Cython 生成的
      扩展在 import 时现造，任何产物都不可能也不该为它准备文件；``__file__`` 指向
      已消失路径的残留条目同理。
    * **pkgutil 风格 namespace 空壳**：``backports`` 的 ``__init__.py`` 只有一行
      ``extend_path``，自身没有代码。aiohttp 的 ``from backports.zstd import ...``
      会先把这个空壳建出来再失败（``backports.zstd`` 只是 aiohttp 的 speedups
      extra，未装且包在 ``try/except ImportError`` 里），于是它出现在
      ``sys.modules`` 里——要求一个空壳进包是假要求。
    """
    path = getattr(module, "__file__", None)
    if not path:
        return False
    source_file = Path(path)
    if not source_file.is_file():
        return False
    if source_file.name == "__init__.py":
        try:
            source = source_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return True
        if "extend_path(" in source:
            return False
    return True


def import_closure(module_name: str) -> set[str] | None:
    """打包机环境里 ``module_name`` 的导入闭包（去掉标准库与内建）。

    三条过滤，缺一条就会把无关模块算成"必须有"（都是实测踩出来的）：

    * **按导入前后做差**：``.pth`` / ``sitecustomize`` 在解释器启动时就塞进
      ``sys.modules`` 的模块与被检查的库无关——实测这台打包机启动时已有 ``google``
      / ``mpl_toolkits`` / ``pywin32_bootstrap``。只认"这次 ``import`` 新拉进来的"。
    * **只认有源码的模块**（``_has_packable_source``）。
    * 标准库与内建模块不算。

    返回 ``None`` 表示这个模块在打包机上不可导入——对构建脚本来说这是**失败**，
    不是"跳过"。
    """
    stdlib = set(getattr(sys, "stdlib_module_names", ()))
    before = set(sys.modules)
    try:
        __import__(module_name)
    except Exception:  # noqa: BLE001 - 任何导入失败都等同"没装"
        return None
    closure: set[str] = set()
    for name, module in list(sys.modules.items()):
        if name in before or module is None:
            continue
        top = name.split(".")[0]
        if not top or top.startswith("_"):
            continue
        if top in stdlib or top in sys.builtin_module_names:
            continue
        if not _has_packable_source(module):
            continue
        closure.add(name)
    return closure


def runtime_closure() -> set[str] | None:
    """核心运行时依赖的导入闭包并集；任一顶层包不可导入返回 ``None``。"""
    closure: set[str] = set()
    for module_name in _top_level_modules():
        found = import_closure(module_name)
        if found is None:
            return None
        closure |= found
    return closure


def _disk_module_names(internal_dir: Path) -> set[str]:
    """`_internal` 里落盘的 Python 模块名（.py/.pyd/.so，含包内 __init__）。"""
    names: set[str] = set()
    if not internal_dir.is_dir():
        return names
    for path in internal_dir.rglob("*"):
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix not in (".py", ".pyd", ".so"):
            continue
        rel = path.relative_to(internal_dir)
        parts = list(rel.parts)
        stem = parts[-1]
        if stem == "__init__.py":
            parts = parts[:-1]
        elif suffix == ".py":
            parts[-1] = stem[: -len(".py")]
        else:
            # 扩展模块可能是 pkg/_x.cp311-win_amd64.pyd，取第一个点之前的部分。
            parts[-1] = stem.split(".")[0]
        if parts:
            names.add(".".join(parts))
    return names


def frozen_module_names(exe: Path) -> set[str]:
    """产物 exe 里的模块名集合（内嵌 PYZ + 同级 `_internal` 落盘文件）。

    PYZ 是权威来源：纯 Python 依赖只在这里。`_internal` 一起并入是为了兼容
    `--collect-all` 把包源码当数据复制的情形。
    """
    from PyInstaller.archive.readers import CArchiveReader

    reader = CArchiveReader(str(exe))
    names: set[str] = set()
    for name, entry in reader.toc.items():
        typecode = entry[-1]
        if typecode == "z":  # 内嵌 PYZ
            embedded = reader.open_embedded_archive(name)
            names.update(embedded.toc.keys())
    names |= _disk_module_names(exe.parent / "_internal")
    return names


def missing_modules(present: set[str], required: set[str]) -> list[str]:
    """纯函数：返回缺失模块名（排序，便于稳定断言与阅读）。"""
    return sorted(required - present)


def find_exe(app_dir: Path) -> Path | None:
    """按平台产物布局找主程序：*.app（macOS）/ *.exe（Windows）/ 无后缀（Linux）。"""
    if app_dir.suffix.lower() == ".app":
        macos = app_dir / "Contents" / "MacOS"
        if macos.is_dir():
            candidates = [p for p in sorted(macos.iterdir()) if p.is_file()]
            if candidates:
                return candidates[0]
        return None
    exes = sorted(app_dir.glob("*.exe"))
    if exes:
        return exes[0]
    # Linux onedir：主程序与 _internal 同级，取唯一一个无后缀的普通文件。
    if (app_dir / "_internal").is_dir():
        candidates = [p for p in sorted(app_dir.iterdir()) if p.is_file() and not p.suffix]
        if candidates:
            return candidates[0]
    return None


def verify(app_dir: Path | None, exe: Path | None) -> tuple[int, dict]:
    """返回 (退出码, JSON 摘要)。"""
    code, env_summary = verify_environment()
    if code:
        return code, env_summary
    if exe is None:
        if app_dir is None or not app_dir.is_dir():
            return 2, {"error": "app-dir-missing", "app_dir": str(app_dir)}
        exe = find_exe(app_dir)
        if exe is None or not exe.is_file():
            return 2, {"error": "exe-not-found", "app_dir": str(app_dir)}

    closure = runtime_closure()
    if closure is None:
        return 5, {
            **env_summary,
            "error": "runtime-dependencies-not-importable-in-build-env",
            "hint": "pip install -r requirements.txt",
            "exe": str(exe),
        }
    required = (set(MINIMUM_MODULES) | set(platform_modules())
                | {m.split(".")[0] for m in closure})

    try:
        present = frozen_module_names(exe)
    except Exception as exc:  # noqa: BLE001 - 读不出清单必须中止，不得静默放行
        return 3, {"error": f"archive-read-failed: {type(exc).__name__}: {exc}", "exe": str(exe)}

    required |= set(BUNDLED_APP_MODULES)
    if "pet.chat" in present:
        required |= set(CHAT_APP_MODULES)
    missing = missing_modules(present, required)
    app_root = app_dir
    if app_root is None:
        if exe.parent.name == "MacOS" and exe.parent.parent.name == "Contents":
            app_root = exe.parent.parent.parent
        else:
            app_root = exe.parent
    forbidden_ml = sorted(
        set(forbidden_ml_in_modules(present)) | set(forbidden_ml_on_disk(app_root))
    )
    summary = {
        **env_summary,
        "exe": str(exe),
        "frozen_modules": len(present),
        "required_modules": len(required),
        "missing": missing,
        "checked": sorted(required),
        "forbidden_ml": forbidden_ml,
    }
    if missing:
        return 4, summary
    if forbidden_ml:
        summary["error"] = "forbidden-ml-modules-in-core"
        return FORBIDDEN_ML_EXIT_CODE, summary

    asset_code, asset_summary = verify_bundle_assets(app_root)
    summary["memory_model"] = asset_summary.get("memory_model")
    summary["assets"] = {
        key: value for key, value in asset_summary.items() if key != "memory_model"
    }
    if asset_code:
        summary["error"] = asset_summary.get(
            "error", "bundle-assets-invalid"
        )
        return asset_code, summary
    return 0, summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Verify the bundled core runtime dependencies.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--app-dir", help="onedir 产物目录（或 macOS 的 .app）")
    group.add_argument("--exe", help="产物主程序路径")
    group.add_argument("--environment", action="store_true", help="只检查打包环境依赖")
    args = parser.parse_args(argv)

    code, summary = verify_environment() if args.environment else verify(
        Path(args.app_dir).resolve() if args.app_dir else None,
        Path(args.exe).resolve() if args.exe else None,
    )
    if code == 0 and args.environment:
        print(f"[runtime] build runtime deps OK "
              f"({summary['required_modules']} modules required)")
    elif code == 0:
        print(f"[runtime] bundle runtime OK "
              f"({summary['required_modules']} modules required, "
              f"{summary['frozen_modules']} frozen)")
    elif code == 4:
        print(f"[runtime] FAIL missing runtime modules: {', '.join(summary['missing'])}",
              file=sys.stderr)
    elif code == FORBIDDEN_ML_EXIT_CODE:
        print("[runtime] FAIL forbidden ML modules/dirs in core bundle: "
              + ", ".join(summary.get("forbidden_ml") or []), file=sys.stderr)
    elif code == MODEL_GATE_EXIT_CODE:
        problems = []
        problems.extend((summary.get("memory_model") or {}).get("problems") or [])
        problems.extend((summary.get("assets") or {}).get("problems") or [])
        print("[runtime] FAIL memory model / bundle assets: "
              + ("; ".join(problems) if problems else str(summary.get("error"))),
              file=sys.stderr)
    else:
        print(f"[runtime] FAIL {summary.get('error')}", file=sys.stderr)
    print(json.dumps(summary, ensure_ascii=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
