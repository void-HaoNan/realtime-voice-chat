# -*- coding: utf-8 -*-
"""Phase 4 打包/安装器/发布门禁/合规收尾的回归测试。

覆盖：
- Inno Setup：合规 Publisher、许可/隐私/第三方展示页、开始菜单/桌面快捷方式、
  卸载前 `--stop` → `--uninstall-cleanup` → `--uninstall-data` 顺序、ASCII 代码约束；
- 冻结入口：`--stop` 有界停止应用与自有外置服务、`--uninstall-data` 按选择保留/删除；
- `scripts/audit_dist.py` 与 `scripts/release_gate.py` 的缺文件/禁 ML/通过场景；
- `verify_bundle_runtime.py` 的禁 ML 守卫与统一资源门禁（见 test_verify_bundle_runtime）；
- 合规文档与三端构建脚本的模型/插件数据项接线。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
ENTRIES = (
    REPO / "packaging" / "pet_entry.py",
    REPO / "packaging" / "pet_entry_no_chat.py",
)
ISS = REPO / "packaging" / "dsh-pet.iss"
PS1 = REPO / "scripts" / "build_onedir.ps1"
SHELLS = {
    "linux": REPO / "scripts" / "build_linux.sh",
    "macos": REPO / "scripts" / "build_macos.sh",
}
BUILD_SCRIPTS = (PS1, *SHELLS.values())


def _load_entry(path: Path):
    name = "phase4_" + path.stem
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _load_script(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _live_iss_text(text: str) -> str:
    return "\n".join(
        line for line in text.splitlines()
        if line.strip() and not line.strip().startswith(";")
    )


def _code_without_comments(text: str) -> str:
    out: list[str] = []
    in_string = False
    in_comment = False
    for char in text:
        if in_comment:
            in_comment = char != "}"
            continue
        if in_string:
            out.append(char)
            in_string = char != "'"
            continue
        if char == "{":
            in_comment = True
            continue
        if char == "'":
            in_string = True
        out.append(char)
    return "".join(out)


# ---------------------------------------------------------------- Inno Setup


def test_iss_publisher_is_compliant_and_shortcuts_are_kept():
    text = ISS.read_text(encoding="utf-8")
    live = _live_iss_text(text)
    assert "merzlin" not in live.lower(), "AppPublisher 不得再用旧名 merzlin"
    assert "AppPublisher={#MyAppPublisher}" in live
    assert "realtime-voice-chat" in live
    assert 'Name: "{autoprograms}\\{#MyAppShortName}"' in live
    assert 'Name: "{autodesktop}\\{#MyAppShortName}"' in live
    assert "Tasks: desktopicon" in live


def test_iss_displays_license_privacy_and_third_party_pages():
    text = ISS.read_text(encoding="utf-8")
    assert "LicenseFile=..\\LICENSE" in text
    assert "InfoBeforeFile=..\\PRIVACY.md" in text
    assert "InfoAfterFile=..\\THIRD_PARTY_BUNDLE.md" in text
    for name in ("LICENSE", "PRIVACY.md", "THIRD_PARTY_BUNDLE.md"):
        assert (REPO / name).is_file(), f"{name} 必须存在（安装向导许可页引用）"


def test_iss_uninstall_runs_stop_then_cleanup_then_data_prompt():
    text = ISS.read_text(encoding="utf-8")
    live = _live_iss_text(text)
    assert "CurUninstallStepChanged" in live
    assert "usUninstall" in live
    assert "'--stop'" in live
    assert "'--uninstall-cleanup'" in live
    assert "'--uninstall-data'" in live
    assert live.index("'--stop'") < live.index("'--uninstall-cleanup'")
    assert live.index("'--uninstall-cleanup'") < live.index("'--uninstall-data'")
    assert "ResultCode" in live and "Log(" in live
    assert "SuppressibleMsgBox" in live
    assert "[UninstallDelete]" not in live
    assert "_MEI*" not in live
    assert "[InstallDelete]" in live and '"{app}\\_internal"' in live
    code_section = text[text.index("\n[Code]") :]
    _code_without_comments(code_section).encode("ascii")
    assert re.search(r"\{[^{}]*\{", code_section) is None


# ---------------------------------------------------------------- 入口分流与 --stop


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda p: p.name)
def test_entries_route_stop_and_uninstall_data_before_app_import(entry):
    source = entry.read_text(encoding="utf-8")
    app_import = source.index("from pet.app import main")
    for flag in ("--stop", "--uninstall-data", "--uninstall-cleanup"):
        assert f'"{flag}" in sys.argv' in source
        assert source.index(f'"{flag}" in sys.argv') < app_import
    assert "def _run_stop(" in source
    assert "def _run_uninstall_data(" in source
    assert "PySide6" not in source


class _FakeProcess:
    def __init__(self, pid, exe, *, exit_on_terminate=True, exit_on_kill=True,
                 children=()):
        self.pid = pid
        self._exe = exe
        self.running = True
        self.exit_on_terminate = exit_on_terminate
        self.exit_on_kill = exit_on_kill
        self.terminated = False
        self.killed = False
        self._children = list(children)

    def exe(self):
        return self._exe

    def info(self):
        return {"pid": self.pid, "exe": self._exe}

    def children(self, recursive=False):
        return list(self._children)

    def is_running(self):
        return self.running

    def terminate(self):
        self.terminated = True
        if self.exit_on_terminate:
            self.running = False

    def kill(self):
        self.killed = True
        if self.exit_on_kill:
            self.running = False


class _FakePsutil:
    def __init__(self, processes):
        self._processes = {proc.pid: proc for proc in processes}
        self._self = _FakeProcess(os.getpid(), "python.exe")

    def process_iter(self):
        return list(self._processes.values())

    def Process(self, pid):
        if pid == os.getpid():
            return self._self
        if pid in self._processes:
            return self._processes[pid]
        raise ProcessLookupError(pid)


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda p: p.name)
def test_stop_terminates_same_exe_and_owned_services_only(entry, tmp_path):
    module = _load_entry(entry)
    exe = str(tmp_path / "app" / "dsh-pet-standalone-webm-chat.exe")
    config_dir = tmp_path / "config" / "dsh-pet-standalone-webm-chat"
    config_dir.mkdir(parents=True)
    (config_dir / "voice-tts-service.json").write_text(
        json.dumps({"pid": 200, "owned": True}), encoding="utf-8")
    (config_dir / "voice-asr-service.json").write_text(
        json.dumps({"pid": 201, "owned": False}), encoding="utf-8")
    (config_dir / "voice-extra-service.json").write_text(
        json.dumps({"pid": 202, "owned": True}), encoding="utf-8")

    child = _FakeProcess(101, exe)
    main = _FakeProcess(100, exe, children=[child])
    settings = _FakeProcess(102, exe)
    unrelated = _FakeProcess(150, str(tmp_path / "other.exe"))
    owned_tts = _FakeProcess(200, "python.exe")
    external_asr = _FakeProcess(201, "python.exe")
    owned_slow = _FakeProcess(202, "python.exe", exit_on_terminate=False)
    self_proc = _FakeProcess(os.getpid(), exe)
    fake = _FakePsutil([main, settings, unrelated, owned_tts, external_asr,
                        owned_slow, self_proc])

    now = {"t": 0.0}

    def clock():
        return now["t"]

    def sleep(seconds):
        now["t"] += max(0.0, float(seconds))

    code = module._run_stop(
        ["--stop"], timeout=1.0, target_exe=exe, config_dir=config_dir,
        psutil_module=fake, clock=clock, sleep=sleep, log_dir=tmp_path / "logs",
    )
    assert code == 0
    assert main.terminated and settings.terminated and child.terminated
    assert owned_tts.terminated and owned_slow.killed
    assert not unrelated.terminated
    assert not external_asr.terminated, "非自有（owned=false）外部服务不得被终止"
    assert not self_proc.terminated
    assert now["t"] <= 1.05, "停止必须有界退出"
    log = (tmp_path / "logs" / "dsh-pet-stop.log").read_text(encoding="utf-8")
    assert "stopped=" in log and "failed=[]" in log


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda p: p.name)
def test_stop_bounded_failure_returns_nonzero(entry, tmp_path):
    module = _load_entry(entry)
    exe = str(tmp_path / "app" / "pet.exe")
    stuck = _FakeProcess(300, "python.exe", exit_on_terminate=False,
                         exit_on_kill=False)
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "voice-tts-service.json").write_text(
        json.dumps({"pid": 300, "owned": True}), encoding="utf-8")
    fake = _FakePsutil([stuck])
    now = {"t": 0.0}

    code = module._run_stop(
        ["--stop", "--stop-timeout", "1.0"], timeout=None, target_exe=None,
        config_dir=config_dir, psutil_module=fake,
        clock=lambda: now["t"], sleep=lambda s: now.__setitem__("t", now["t"] + s),
        log_dir=tmp_path / "logs",
    )
    assert code == 1
    assert stuck.killed
    assert 0.5 <= now["t"] <= 1.05


_STOP_RUNNER = r"""
import json, runpy, sys, types

entry_path = sys.argv[1]
root = sys.argv[2]
sys.path.insert(0, root)
record = {"app_main": None, "mark": None}

import pet
sanitizer = types.ModuleType("pet.qt_plugin_sanitizer")
sanitizer.sanitize_plugin_path = lambda: None
sys.modules["pet.qt_plugin_sanitizer"] = sanitizer
pet.qt_plugin_sanitizer = sanitizer

runtime_cleanup = types.ModuleType("pet.runtime_cleanup")
runtime_cleanup.mark_frozen_runtime_dir = lambda: record.__setitem__("mark", "called")
sys.modules["pet.runtime_cleanup"] = runtime_cleanup
pet.runtime_cleanup = runtime_cleanup

app = types.ModuleType("pet.app")
app.main = lambda *a, **k: record.__setitem__("app_main", True) or 99
sys.modules["pet.app"] = app
pet.app = app

psutil = types.ModuleType("psutil")
class _P:
    pid = 1
    def exe(self):
        return ""
    def children(self, recursive=False):
        return []
    def parents(self):
        return []
    def is_running(self):
        return False
    def terminate(self):
        pass
    def kill(self):
        pass
psutil.process_iter = lambda: []
psutil.Process = lambda pid: _P()
sys.modules["psutil"] = psutil

sys.argv = ["dsh-pet-standalone", "--stop"]
exit_code = 0
try:
    runpy.run_path(entry_path, run_name="__main__")
except SystemExit as exc:
    exit_code = exc.code if isinstance(exc.code, int) else 1
qt = sorted(n for n in sys.modules if n == "PySide6" or n.startswith("PySide6."))
print(json.dumps({"exit": exit_code, "app_main": record["app_main"],
                  "mark": record["mark"], "qt": qt}))
"""


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda p: p.name)
def test_stop_cli_runs_without_qt_or_normal_app(entry, tmp_path):
    runner = tmp_path / "_stop_runner.py"
    runner.write_text(_STOP_RUNNER, encoding="utf-8")
    env = dict(os.environ, TEMP=str(tmp_path), TMP=str(tmp_path),
               APPDATA=str(tmp_path / "appdata"))
    completed = subprocess.run(
        [sys.executable, str(runner), str(entry), str(REPO)],
        capture_output=True, text=True, cwd=str(REPO), env=env, timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload["exit"] == 0
    assert payload["app_main"] is None
    assert payload["mark"] == "called"
    assert payload["qt"] == []


# ---------------------------------------------------------------- 卸载保留数据


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda p: p.name)
def test_uninstall_data_keep_leaves_dirs_and_writes_log(entry, tmp_path, monkeypatch):
    module = _load_entry(entry)
    monkeypatch.setattr(module, "_app_dir_name", lambda: "dsh-pet-standalone-webm-chat")
    monkeypatch.setattr(module, "sys", types.SimpleNamespace(platform="win32"))
    base = tmp_path / "appdata"
    variant = base / "dsh-pet-standalone-webm-chat"
    variant.mkdir(parents=True)
    (variant / "config.json").write_text("{}", encoding="utf-8")
    local = tmp_path / "localappdata"
    shared = local / "dsh-pet-standalone" / "packs"
    shared.mkdir(parents=True)
    log_dir = tmp_path / "logs"

    code = module._run_uninstall_data(
        ["--keep-data"], env={"LOCALAPPDATA": str(local)}, base=base,
        log_dir=log_dir,
    )
    assert code == 0
    assert (variant / "config.json").is_file()
    assert shared.is_dir()
    log = (log_dir / "dsh-pet-uninstall-data.log").read_text(encoding="utf-8")
    assert "action=keep" in log and "kept" in log


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda p: p.name)
def test_uninstall_data_delete_removes_managed_dirs_only(entry, tmp_path, monkeypatch):
    module = _load_entry(entry)
    monkeypatch.setattr(module, "_app_dir_name", lambda: "dsh-pet-standalone-webm-chat")
    monkeypatch.setattr(module, "sys", types.SimpleNamespace(platform="win32"))
    base = tmp_path / "appdata"
    variant = base / "dsh-pet-standalone-webm-chat"
    legacy = base / "dsh-pet-standalone"
    unrelated = base / "other-app"
    for directory in (variant / "models", legacy / "sessions", unrelated):
        directory.mkdir(parents=True)
    (variant / "config.json").write_text("{}", encoding="utf-8")
    local = tmp_path / "localappdata"
    shared = local / "dsh-pet-standalone" / "plugins"
    shared.mkdir(parents=True)
    log_dir = tmp_path / "logs"

    code = module._run_uninstall_data(
        ["--delete-data"], env={"LOCALAPPDATA": str(local)}, base=base,
        log_dir=log_dir,
    )
    assert code == 0
    assert not variant.exists()
    assert not legacy.exists()
    assert not (local / "dsh-pet-standalone").exists()
    assert unrelated.is_dir(), "只删除本产品数据目录"
    log = (log_dir / "dsh-pet-uninstall-data.log").read_text(encoding="utf-8")
    assert "action=delete" in log and "deleted" in log


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda p: p.name)
def test_uninstall_data_prompt_yes_keeps_no_deletes(entry, tmp_path, monkeypatch):
    module = _load_entry(entry)
    monkeypatch.setattr(module, "_app_dir_name", lambda: "dsh-pet-standalone-webm-chat")
    base = tmp_path / "appdata"
    variant = base / "dsh-pet-standalone-webm-chat"
    variant.mkdir(parents=True)
    (variant / "config.json").write_text("{}", encoding="utf-8")
    seen = {}

    def prompt(title, text):
        seen["title"] = title
        seen["text"] = text
        return True

    assert module._run_uninstall_data(
        [], env={}, base=base, prompt=prompt, log_dir=tmp_path / "logs1") == 0
    assert variant.is_dir()
    assert "是否保留配置、记忆、服务包与模型" in seen["text"]
    assert str(variant) in seen["text"]

    assert module._run_uninstall_data(
        [], env={}, base=base, prompt=lambda title, text: False,
        log_dir=tmp_path / "logs2") == 0
    assert not variant.exists()


# ---------------------------------------------------------------- audit_dist / release_gate


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_bundle(tmp_path: Path, *, forbidden: bool = False,
                 missing_doc: str | None = None) -> tuple[Path, Path]:
    app_dir = tmp_path / "app"
    internal = app_dir / "_internal"
    internal.mkdir(parents=True)
    exe = app_dir / "dsh-pet-standalone-webm-chat.exe"
    exe.write_bytes(b"MZ fake exe")

    docs = {
        "LICENSE": "Permission is hereby granted, free of charge\n",
        "THIRD_PARTY_NOTICES.md": "Third-Party License notices\n",
        "PRIVACY.md": "零遥测 外发数据 接收方 触发条件\n",
        "TRADEMARK.md": "MIT 商标 品牌\n",
        "THIRD_PARTY_BUNDLE.md": "PySide6 aiohttp rapidocr\n",
    }
    for name, content in docs.items():
        if name == missing_doc:
            continue
        (internal / name).write_text(content, encoding="utf-8")

    model_dir = internal / "resources" / "memory_models"
    model_dir.mkdir(parents=True)
    model_bytes = b"fake-model"
    tokenizer_bytes = b"tok"
    (model_dir / "bge-small-zh-v1.5-int8.onnx").write_bytes(model_bytes)
    (model_dir / "tokenizer.json").write_bytes(tokenizer_bytes)
    (model_dir / "manifest.json").write_text(
        json.dumps({"files": {
            "bge-small-zh-v1.5-int8.onnx": {
                "sha256": _sha256(model_bytes), "size": len(model_bytes)},
            "tokenizer.json": {
                "sha256": _sha256(tokenizer_bytes), "size": len(tokenizer_bytes)},
        }}),
        encoding="utf-8",
    )

    ocr_dir = internal / "resources" / "rapidocr_models"
    ocr_dir.mkdir(parents=True)
    for name in (
        "PP-OCRv6_det_small.onnx",
        "PP-OCRv6_rec_small.onnx",
        "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
    ):
        (ocr_dir / name).write_bytes(b"onnx")
    (internal / "rapidocr").mkdir()
    (internal / "rapidocr" / "config.yaml").write_text("a: 1\n", encoding="utf-8")
    (internal / "rapidocr" / "default_models.yaml").write_text("a: 1\n", encoding="utf-8")

    (internal / "assets").mkdir()
    (internal / "assets" / "icon.ico").write_bytes(b"ico")
    (internal / "packs").mkdir()
    (internal / "packs" / "index.json").write_text(
        json.dumps({"schema": 1, "packs": []}), encoding="utf-8")
    bridge = internal / "integrations" / "dsh-pet-bridge"
    bridge.mkdir(parents=True)
    (bridge / "package.json").write_text(
        json.dumps({"name": "dsh-pet-bridge", "version": "0.0.0"}), encoding="utf-8")

    for package, modules in (
        ("keyring", ("__init__.py", "backends/__init__.py")),
        ("aiohttp", ("__init__.py", "client.py")),
        ("certifi", ("__init__.py",)),
        ("win32ctypes", ("__init__.py", "pywin32/__init__.py", "pywin32/win32cred.py")),
    ):
        for relative in modules:
            path = internal / package / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# stub\n", encoding="utf-8")

    if forbidden:
        (internal / "torch").mkdir()
        (internal / "torch" / "__init__.py").write_text("# ml\n", encoding="utf-8")
    return app_dir, exe


def test_audit_dist_passes_complete_bundle_and_exe_mode(tmp_path):
    audit = _load_script(REPO / "scripts" / "audit_dist.py", "phase4_audit_dist")
    app_dir, exe = _make_bundle(tmp_path)
    report = audit.run_audit(app_dir=app_dir, min_model_bytes=1)
    assert report["ok"], report
    ids = {check["id"] for check in report["checks"]}
    for expected in (
        "executable.main", "size.total", "compliance.doc.PRIVACY.md",
        "model.memory", "model.rapidocr.PP-OCRv6_det_small.onnx",
        "deps.required", "forbidden.ml_dirs", "version.consistency",
    ):
        assert expected in ids
    assert report["summary"]["failed"] == 0
    assert report["total_bytes"] > 0

    exe_report = audit.run_audit(exe=exe, min_model_bytes=1)
    assert exe_report["ok"], exe_report


def test_audit_dist_rejects_missing_file_and_forbidden_ml(tmp_path):
    audit = _load_script(REPO / "scripts" / "audit_dist.py", "phase4_audit_dist2")
    app_dir, exe = _make_bundle(tmp_path / "missing", missing_doc="PRIVACY.md")
    report = audit.run_audit(app_dir=app_dir, min_model_bytes=1)
    assert not report["ok"]
    failed_ids = {check["id"] for check in report["checks"]
                  if check["status"] == "fail"}
    assert "compliance.doc.PRIVACY.md" in failed_ids

    ml_dir, _ = _make_bundle(tmp_path / "ml", forbidden=True)
    report = audit.run_audit(app_dir=ml_dir, min_model_bytes=1)
    assert not report["ok"]
    assert any(check["id"] == "forbidden.ml_dirs" and check["status"] == "fail"
               for check in report["checks"])

    clean_dir, _ = _make_bundle(tmp_path / "module_ml")
    report = audit.run_audit(app_dir=clean_dir, min_model_bytes=1,
                             module_names={"torch", "pet.app"})
    assert not report["ok"]
    assert any(check["id"] == "forbidden.ml_modules" and check["status"] == "fail"
               for check in report["checks"])

    empty = tmp_path / "empty"
    empty.mkdir()
    report = audit.run_audit(app_dir=empty)
    assert not report["ok"]
    assert any(check["id"] == "executable.main" for check in report["checks"])


def test_audit_dist_cli_modes_return_nonzero(tmp_path, monkeypatch, capsys):
    audit = _load_script(REPO / "scripts" / "audit_dist.py", "phase4_audit_cli")
    assert audit.main(["--environment"]) == 0
    assert "结果：通过" in capsys.readouterr().out
    assert audit.main(["--app-dir", str(tmp_path / "nope")]) == 2
    assert audit.main(["--exe", str(tmp_path / "nope.exe")]) == 2
    capsys.readouterr()

    ml_dir, _ = _make_bundle(tmp_path / "cli_ml", forbidden=True)
    monkeypatch.setattr(audit.runtime_gate, "verify_model_resources",
                        lambda directory=None, **kwargs: (0, {"files": [], "problems": []}))
    assert audit.main(["--app-dir", str(ml_dir)]) == 2
    out = capsys.readouterr().out
    assert "forbidden.ml_dirs" in out


def test_release_gate_environment_and_blocking_scenarios(tmp_path):
    gate = _load_script(REPO / "scripts" / "release_gate.py", "phase4_gate")
    env_report = gate.run_gate(environment=True)
    assert env_report["ok"], env_report
    assert [step["name"] for step in env_report["steps"]] == ["audit", "runtime"]

    bad_dir, _ = _make_bundle(tmp_path / "bad", missing_doc="THIRD_PARTY_BUNDLE.md")
    runtime_called = []
    report = gate.run_gate(
        app_dir=bad_dir, min_model_bytes=1,
        runtime_fn=lambda: runtime_called.append("runtime") or (0, {}),
    )
    assert not report["ok"]
    assert "清单审核未通过" in report["error"]
    assert runtime_called == [], "审核失败后不得继续跑运行时门禁"

    good_dir, _ = _make_bundle(tmp_path / "good")
    report = gate.run_gate(
        app_dir=good_dir, min_model_bytes=1,
        runtime_fn=lambda: (0, {"required_modules": 6, "forbidden_ml": []}),
    )
    assert report["ok"], report
    assert [step["name"] for step in report["steps"]] == ["audit", "runtime"]

    runtime_fail = gate.run_gate(
        app_dir=good_dir, min_model_bytes=1,
        runtime_fn=lambda: (7, {
            "error": "forbidden-ml-modules-in-core",
            "forbidden_ml": ["torch"],
        }),
    )
    assert not runtime_fail["ok"]
    assert "forbidden_ml=torch" in runtime_fail["error"]


def test_release_gate_cli_and_smoke_failure_paths(tmp_path, capsys):
    gate = _load_script(REPO / "scripts" / "release_gate.py", "phase4_gate_cli")
    assert gate.main(["--environment"]) == 0
    assert "release gate: PASS" in capsys.readouterr().out
    assert gate.main(["--app-dir", str(tmp_path / "missing")]) == 1

    class _FakeProc:
        def __init__(self, exit_code=None):
            self._code = exit_code

        def poll(self):
            return self._code

        def terminate(self):
            self._code = 0

        def kill(self):
            self._code = 0

    now = {"t": 0.0}
    early = gate._run_smoke(
        tmp_path / "pet.exe", timeout=1.0,
        launch=lambda exe, env: _FakeProc(exit_code=3),
        stop=lambda exe, env, timeout: 0,
        clock=lambda: now["t"], sleep=lambda s: now.__setitem__("t", now["t"] + s),
    )
    assert not early["ok"] and early["early_exit"] == 3

    process = _FakeProc()

    def stop_ok(exe, env, timeout):
        process._code = 0
        return 0

    ok = gate._run_smoke(
        tmp_path / "pet.exe", timeout=1.0,
        launch=lambda exe, env: process,
        stop=stop_ok,
        clock=lambda: now["t"], sleep=lambda s: now.__setitem__("t", now["t"] + s),
    )
    assert ok["ok"] and ok["stopped"]


# ---------------------------------------------------------------- 合规文档


def test_compliance_documents_exist_and_state_key_boundaries():
    privacy = (REPO / "PRIVACY.md").read_text(encoding="utf-8")
    assert "零遥测" in privacy
    assert "本地日志" in privacy and "主动导出" in privacy
    for header in ("功能", "外发数据", "接收方", "触发条件"):
        assert header in privacy
    for token in (
        "openspeech.bytedance.com", "DeepSeek", "GitHub", "jsdelivr",
        "hf-mirror.com", "keyring", "dsh-pet-live", "卸载",
    ):
        assert token in privacy

    trademark = (REPO / "TRADEMARK.md").read_text(encoding="utf-8")
    assert "MIT" in trademark and "商标" in trademark
    assert "assets/icon.ico" in trademark
    assert "dsh-pet-live" in trademark
    assert "CC BY-NC-SA" in trademark

    bundle = (REPO / "THIRD_PARTY_BUNDLE.md").read_text(encoding="utf-8")
    for token in (
        "PySide6", "aiohttp", "certifi", "keyring", "rapidocr", "PP-OCR",
        "bge-small-zh-v1.5", "lunar-python", "MeteorNOX", "PC2005-cloud",
        "PresentMon", "dsh-pet-live",
    ):
        assert token in bundle


# ---------------------------------------------------------------- 三端构建脚本


@pytest.mark.parametrize("script", BUILD_SCRIPTS, ids=lambda p: p.name)
def test_build_scripts_keep_model_and_plugin_data_items(script):
    text = script.read_text(encoding="utf-8")
    sep = ";" if script == PS1 else ":"
    for source, target in (
        ("resources/memory_models", "resources/memory_models"),
        ("resources/rapidocr_models", "resources/rapidocr_models"),
        ("packs", "packs"),
        ("integrations", "integrations"),
        ("LICENSE", "."),
        ("THIRD_PARTY_NOTICES.md", "."),
        ("PRIVACY.md", "."),
        ("TRADEMARK.md", "."),
        ("THIRD_PARTY_BUNDLE.md", "."),
    ):
        if script == PS1:
            needle = (f'{source.replace("/", "\\")}{sep}'
                      f'{target.replace("/", "\\")}')
        else:
            needle = f'{source}{sep}{target}'
        assert needle in text, f"{script.name} 缺少数据项 {needle}"


@pytest.mark.parametrize("script", BUILD_SCRIPTS, ids=lambda p: p.name)
def test_build_scripts_exclude_speech_ml_and_wire_release_gates(script):
    text = script.read_text(encoding="utf-8")
    assert "--collect-all faster_whisper" not in text
    assert "--collect-all ctranslate2" not in text
    for module in ("torch", "transformers", "faster_whisper", "ctranslate2", "qwen_asr"):
        if script == PS1:
            assert f"'{module}'" in text, f"{script.name} 未排除 {module}"
        else:
            assert f"--exclude-module {module}" in text, f"{script.name} 未排除 {module}"
    anchor = (text.index("python -m PyInstaller") if script == PS1
              else text.index("-m PyInstaller"))
    for gate in ("verify_bundle_runtime.py --app-dir", "audit_dist.py --app-dir"):
        assert gate in text, f"{script.name} 未接入 {gate}"
        assert text.index(gate) > anchor, f"{script.name} 的 {gate} 必须在产物之后"
