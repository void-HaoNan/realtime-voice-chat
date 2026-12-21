# -*- coding: utf-8 -*-
"""插件契约与宿主（pet/plugin_api.py / plugin_host.py / plugin_license.py）回归。

覆盖：未启用不 import、manifest 校验/不兼容拒绝、路径逃逸拒绝、SHA256/Ed25519
校验、状态持久化、生命周期、能力门控、异常隔离/连续故障 fault、许可试用倒计时/
到期/本地状态、live_danmaku 默认关闭。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path

import pytest

from pet import plugin_api as api
from pet import plugin_host as host_mod
from pet import plugin_license as lic
from pet.plugin_host import (
    PluginHost,
    PluginRegistry,
    compute_plugin_sha256,
    verify_ed25519,
)

DEFAULT_LICENSE = {
    "type": "proprietary",
    "name": "DSH Pet Live License 1.0",
    "spdx": None,
    "version": "1.0",
    "url": "https://example.com/license",
    "trial_days": 7,
    "edition": "buyout",
    "includes_updates": "all",
    "activation": {"required": False, "mode": "local_state", "public_key": None},
}

DEFAULT_CAPABILITIES = [
    "voice.external_input",
    "settings.domain",
    "keyring.read",
    "metrics.emit",
]


class FakeKeyring:
    def __init__(self):
        self.data: dict[str, str] = {}

    def get(self, ref: str) -> str:
        return self.data.get(ref, "")

    def set(self, ref: str, value: str) -> bool:
        self.data[ref] = value
        return True

    def clear(self, ref: str) -> None:
        self.data.pop(ref, None)

    def persisted(self, ref: str) -> bool:
        return ref in self.data


def _manifest_doc(
    *,
    plugin_id: str = "dsh-pet-live",
    name: str = "直播插件",
    version: str = "1.0.0",
    api_version=1,
    core_requires: str = ">=0.1.0,<0.2.0",
    schema_version=1,
    kind: str = "in_process",
    entrypoint: str = "plugin.py",
    capabilities=None,
    integrity=None,
    license_doc=None,
    **extra,
) -> dict:
    doc = {
        "id": plugin_id,
        "name": name,
        "version": version,
        "api_version": api_version,
        "core_requires": core_requires,
        "schema_version": schema_version,
        "kind": kind,
        "entrypoint": entrypoint,
        "capabilities": list(DEFAULT_CAPABILITIES if capabilities is None else capabilities),
        "integrity": copy.deepcopy({"sha256": "0" * 64} if integrity is None else integrity),
        "license": copy.deepcopy(DEFAULT_LICENSE if license_doc is None else license_doc),
    }
    doc.update(extra)
    return doc


def _make_plugin(
    plugins_dir: Path,
    *,
    plugin_id: str = "dsh-pet-live",
    version: str = "1.0.0",
    source: str | None = None,
    files: dict[str, str] | None = None,
    manifest_extra: dict | None = None,
    manifest_overrides: dict | None = None,
    write_manifest: bool = True,
):
    plugin_dir = plugins_dir / plugin_id / version
    plugin_dir.mkdir(parents=True, exist_ok=True)
    payload = dict(files or {})
    if source is not None:
        payload.setdefault("plugin.py", source)
    for rel, content in payload.items():
        path = plugin_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    sha = compute_plugin_sha256(plugin_dir)
    if write_manifest:
        doc = _manifest_doc(plugin_id=plugin_id, version=version, integrity={"sha256": sha})
        if manifest_overrides:
            doc.update(manifest_overrides)
        if manifest_extra:
            doc.update(manifest_extra)
        (plugin_dir / "manifest.json").write_text(
            json.dumps(doc, ensure_ascii=False), encoding="utf-8"
        )
    return plugin_dir, sha


def _rewrite_manifest(plugin_dir: Path, doc: dict) -> None:
    (plugin_dir / "manifest.json").write_text(
        json.dumps(doc, ensure_ascii=False), encoding="utf-8"
    )


def _new_host(tmp_path: Path, **kwargs) -> PluginHost:
    kwargs.setdefault("plugins_dir", tmp_path / "plugins")
    kwargs.setdefault("state_path", tmp_path / "plugins.json")
    kwargs.setdefault("keyring_backend", FakeKeyring())
    kwargs.setdefault("core_version", "0.1.0")
    return PluginHost(**kwargs)


def _basic_source(marker: Path) -> str:
    return f'''
from pathlib import Path
from pet.plugin_api import InputEvent

class Source:
    def __init__(self):
        self.started = False
        self.stopped = False
    def start(self, emit, status=None):
        self.started = True
        if status:
            status("running", {{"detail": "ok"}})
        emit(InputEvent(source="live", kind="message", who="alice", text="hello", native_id="1"))
    def stop(self):
        self.stopped = True
    def status(self):
        return "running" if self.started and not self.stopped else "stopped"

class Policy:
    def classify(self, event):
        return None
    def build_proposal(self, items):
        return None

class Plugin:
    def __init__(self):
        self.ctx = None
    def start(self, ctx):
        self.ctx = ctx
        ctx.register_feature("live_danmaku", name="直播弹幕", default_enabled=True)
        ctx.register_source(Source())
        ctx.register_policy(Policy())
        ctx.register_settings_domain({{
            "id": "live", "title": "直播", "order": 5,
            "feature_id": "live_danmaku", "keywords": ("弹幕",),
        }})
        ctx.register_startup_step("live_check", label="直播检查", order=10)
        ctx.metrics.emit("started", 1)
        ctx.config.set("last_start", "yes")
        Path({str(marker)!r}).write_text("started", encoding="utf-8")
    def stop(self):
        Path({str(marker)!r}).write_text("stopped", encoding="utf-8")

def create_plugin():
    return Plugin()
'''


# ---------------------------------------------------------------- manifest / 兼容性
def test_manifest_parse_defaults_and_ignores_unknown_fields():
    doc = _manifest_doc(extra_field="ignored", nested={"x": 1})
    doc["capabilities"] = ["voice.external_input", "unknown.capability", "voice.external_input"]
    manifest = api.parse_manifest(doc)
    assert manifest.id == "dsh-pet-live"
    assert manifest.api_version == 1
    assert manifest.kind == "in_process"
    assert manifest.entrypoint == "plugin.py"
    assert manifest.capabilities == ("voice.external_input",)
    assert manifest.integrity.sha256 == "0" * 64
    assert manifest.license.trial_days == 7
    assert manifest.license.edition == "buyout"
    assert manifest.license.includes_updates == "all"
    assert manifest.license.activation.required is False
    assert manifest.license.activation.mode == "local_state"

    minimal = _manifest_doc()
    minimal.pop("license")
    minimal.pop("capabilities")
    minimal.pop("integrity")
    parsed = api.parse_manifest(minimal)
    assert parsed.license.trial_days == 7
    assert parsed.capabilities == ()
    assert parsed.integrity.sha256 == ""
    assert parsed.to_dict()["license"]["edition"] == "buyout"


@pytest.mark.parametrize("mutate, needle", [
    (lambda d: d.update(id="../evil"), "插件 id 无效"),
    (lambda d: d.update(id="BadId"), "插件 id 无效"),
    (lambda d: d.update(name=""), "name 不能为空"),
    (lambda d: d.update(version="v1"), "version 格式无效"),
    (lambda d: d.update(api_version="abc"), "api_version 必须是整数"),
    (lambda d: d.update(api_version=0), "api_version 必须是正整数"),
    (lambda d: d.update(core_requires=""), "core_requires 不能为空"),
    (lambda d: d.update(core_requires=">=1.0,<"), "core_requires 版本区间格式无效"),
    (lambda d: d.update(schema_version=0), "schema_version 必须是正整数"),
    (lambda d: d.update(kind="content"), "kind 不受支持"),
    (lambda d: d.update(entrypoint="../evil.py"), "不能包含 .."),
    (lambda d: d.update(entrypoint="/abs.py"), "相对路径"),
    (lambda d: d.update(entrypoint="C:/abs.py"), "相对路径"),
    (lambda d: d.update(capabilities="voice.external_input"), "capabilities 必须是字符串列表"),
    (lambda d: d["integrity"].update(sha256="xyz"), "sha256"),
    (lambda d: d.update(license=[]), "license 必须是对象"),
    (lambda d: d["license"].update(trial_days=-1), "trial_days 不能为负数"),
    (lambda d: d["license"]["activation"].update(required="yes"), "activation.required 必须是布尔值"),
])
def test_manifest_rejects_invalid_fields(mutate, needle):
    doc = _manifest_doc()
    mutate(doc)
    with pytest.raises(api.PluginManifestError) as excinfo:
        api.parse_manifest(doc)
    assert needle in str(excinfo.value)


def test_manifest_non_object_rejected():
    with pytest.raises(api.PluginManifestError, match="JSON 对象"):
        api.parse_manifest([])


def test_version_requires_and_compatibility_reasons():
    assert api.version_satisfies("0.1.0", ">=0.1.0,<0.2.0") is True
    assert api.version_satisfies("0.2.0", ">=0.1.0,<0.2.0") is False
    assert api.version_satisfies("1.5.0", "^1.2.0") is True
    assert api.version_satisfies("2.0.0", "^1.2.0") is False
    assert api.version_satisfies("1.2.9", "~1.2.0") is True
    assert api.version_satisfies("1.3.0", "~1.2.0") is False
    assert api.version_satisfies("3.0.0", "*") is True
    assert api.compare_versions("1.2.3", "1.10.0") == -1
    assert api.compare_versions("1.2.0", "1.2") == 0

    good = api.parse_manifest(_manifest_doc())
    result = good.check_compatibility("0.1.5")
    assert result.ok is True and result.reasons == ()
    assert bool(result) is True

    bad_api = api.parse_manifest(_manifest_doc(api_version=2))
    result = bad_api.check_compatibility("0.1.5")
    assert result.ok is False
    assert any("API 版本不兼容" in reason and "v2" in reason for reason in result.reasons)

    bad_core = api.parse_manifest(_manifest_doc(core_requires=">=9.0,<10.0"))
    result = bad_core.check_compatibility("0.1.5")
    assert result.ok is False
    assert any("主程序版本 0.1.5 不满足插件要求" in reason for reason in result.reasons)

    both = api.parse_manifest(_manifest_doc(api_version=9, core_requires=">=9.0"))
    result = api.check_compatibility(both, "0.1.5")
    assert len(result.reasons) == 2


# ---------------------------------------------------------------- 许可与试用
def test_license_parse_defaults_and_prompts():
    defaults = lic.parse_license(None)
    assert defaults.type == "proprietary"
    assert defaults.trial_days == 7
    assert defaults.edition == "buyout"
    assert defaults.includes_updates == "all"
    assert defaults.activation.required is False
    assert defaults.activation.mode == "local_state"

    parsed = lic.parse_license({
        "type": "proprietary",
        "name": "DSH Pet Live License 1.0",
        "spdx": None,
        "version": "1.0",
        "url": "https://example.com/license",
        "trial_days": 7,
        "edition": "buyout",
        "includes_updates": "all",
        "activation": {"required": False, "mode": "local_state", "public_key": None},
        "unknown": "ignored",
    })
    assert parsed == lic.parse_license(DEFAULT_LICENSE)
    assert parsed.to_dict()["activation"]["required"] is False

    with pytest.raises(lic.LicenseError, match="trial_days"):
        lic.parse_license({"trial_days": "seven"})

    trial_text = lic.build_trial_prompt(parsed, purchase_url="https://shop.example/p", contact="wx: demo")
    assert "7 天" in trial_text and "免费试用" in trial_text
    assert "买断" in trial_text and "所有版本更新" in trial_text
    assert "https://shop.example/p" in trial_text and "wx: demo" in trial_text

    expired_text = lic.build_purchase_prompt(parsed, expired=True, purchase_url="https://shop.example/p", contact="wx: demo")
    assert "已到期" in expired_text and "付费功能已关闭" in expired_text
    assert "https://shop.example/p" in expired_text

    running_text = lic.build_purchase_prompt(parsed, expired=False, remaining_days=3)
    assert "还剩 3 天" in running_text


def test_trial_store_countdown_expiry_persistence_and_activation(tmp_path):
    path = tmp_path / "plugin_license.json"
    store = lic.LicenseStateStore(path)
    t0 = 1_700_000_000.0

    status = store.status("dsh-pet-live", now=t0)
    assert status.state == "not_started"
    assert status.paid_features_enabled is False
    assert status.remaining_days == 0
    assert not path.exists()

    started = store.start_trial("dsh-pet-live", now=t0, trial_days=7)
    assert started.state == "trial"
    assert started.started_at == t0
    assert started.expires_at == t0 + 7 * 86400
    assert started.remaining_days == 7
    assert started.paid_features_enabled is True
    assert path.is_file()

    # 幂等：再次调用不重置倒计时
    again = store.start_trial("dsh-pet-live", now=t0 + 86400, trial_days=7)
    assert again.started_at == t0
    assert again.remaining_days == 6

    day3 = store.status("dsh-pet-live", now=t0 + 3 * 86400 + 10)
    assert day3.state == "trial"
    assert day3.remaining_days == 4

    almost = store.status("dsh-pet-live", now=t0 + 7 * 86400 - 1)
    assert almost.state == "trial"
    assert almost.remaining_days == 1
    assert almost.remaining_seconds == pytest.approx(1.0)

    expired = store.status("dsh-pet-live", now=t0 + 7 * 86400)
    assert expired.state == "expired"
    assert expired.expired is True
    assert expired.remaining_days == 0
    assert expired.paid_features_enabled is False
    assert store.is_expired("dsh-pet-live", now=t0 + 7 * 86400) is True

    # 新实例读同一状态文件：倒计时与到期状态保持
    reloaded = lic.LicenseStateStore(path)
    assert reloaded.status("dsh-pet-live", now=t0 + 2 * 86400).remaining_days == 5

    activated = store.activate("dsh-pet-live", now=t0 + 8 * 86400)
    assert activated.state == "activated"
    assert activated.paid_features_enabled is True
    assert activated.activated_at == t0 + 8 * 86400
    assert store.paid_features_enabled("dsh-pet-live", now=t0 + 100 * 86400) is True

    # 损坏状态文件按未开始处理，不崩溃
    path.write_text("{not json", encoding="utf-8")
    assert lic.LicenseStateStore(path).status("dsh-pet-live", now=t0).state == "not_started"


# ---------------------------------------------------------------- 发现 / 不 import / 持久化
def test_uninstalled_and_disabled_have_no_side_effects(tmp_path):
    host = _new_host(tmp_path)
    assert host.discover() == []
    assert host.start_all() == []
    assert not (tmp_path / "plugins.json").exists()
    assert not (tmp_path / "config.json").exists()

    marker = tmp_path / "started.txt"
    import_marker = tmp_path / "imported.txt"
    source = f'''
from pathlib import Path
Path({str(import_marker)!r}).write_text("imported", encoding="utf-8")
class Plugin:
    def start(self, ctx):
        Path({str(marker)!r}).write_text("started", encoding="utf-8")
    def stop(self):
        pass
def create_plugin():
    return Plugin()
'''
    _make_plugin(tmp_path / "plugins", source=source)
    host = _new_host(tmp_path)
    statuses = host.discover()
    assert len(statuses) == 1
    assert statuses[0]["state"] == "disabled"
    assert statuses[0]["enabled"] is False
    assert statuses[0]["installed"] is True
    assert not import_marker.exists()
    assert not marker.exists()
    assert host.start_all() == []
    assert not import_marker.exists()
    assert not (tmp_path / "plugins.json").exists()

    # 启用但宿主未启动（stop_all 后）：仍不 import 插件代码
    host.stop_all()
    assert host.enable("dsh-pet-live") is True
    assert not import_marker.exists()
    assert (tmp_path / "plugins.json").exists()
    state = json.loads((tmp_path / "plugins.json").read_text(encoding="utf-8"))
    assert state["plugins"]["dsh-pet-live"]["enabled"] is True
    assert not (tmp_path / "config.json").exists()

    # 宿主启动后才加载
    assert host.start_all() == ["dsh-pet-live"]
    assert import_marker.exists()
    assert marker.exists()
    assert host.is_running("dsh-pet-live") is True
    assert host.stop_all() == ["dsh-pet-live"]
    assert host.is_running("dsh-pet-live") is False
    assert host.stop_all() == []


def test_path_escape_and_directory_mismatch_rejected(tmp_path):
    plugins_dir = tmp_path / "plugins"
    # entrypoint 路径逃逸：发现阶段拒绝，不 import
    escape_marker = tmp_path / "escape_imported.txt"
    _make_plugin(
        plugins_dir,
        plugin_id="escape-entry",
        source=f'from pathlib import Path\nPath({str(escape_marker)!r}).write_text("x")\n',
        manifest_overrides={"entrypoint": "../outside.py"},
    )
    # manifest.id 与目录名不一致
    _make_plugin(
        plugins_dir,
        plugin_id="mismatch-id",
        source="class Plugin:\n    def start(self, ctx): pass\n    def stop(self): pass\ndef create_plugin(): return Plugin()\n",
        manifest_overrides={"id": "other-plugin"},
    )
    # manifest.version 与版本目录名不一致
    _make_plugin(
        plugins_dir,
        plugin_id="mismatch-version",
        source="class Plugin:\n    def start(self, ctx): pass\n    def stop(self): pass\ndef create_plugin(): return Plugin()\n",
        manifest_overrides={"version": "2.0.0"},
    )
    # 没有合法版本目录
    bad_dir = plugins_dir / "no-version" / "latest"
    bad_dir.mkdir(parents=True, exist_ok=True)
    (bad_dir / "manifest.json").write_text("{}", encoding="utf-8")

    host = _new_host(tmp_path)
    statuses = {item["id"]: item for item in host.discover()}
    assert statuses["escape-entry"]["state"] == "invalid"
    assert "entrypoint" in statuses["escape-entry"]["error"]
    assert statuses["mismatch-id"]["state"] == "invalid"
    assert "manifest.id 与目录名不一致" in statuses["mismatch-id"]["error"]
    assert statuses["mismatch-version"]["state"] == "invalid"
    assert "manifest.version 与版本目录名不一致" in statuses["mismatch-version"]["error"]
    assert statuses["no-version"]["state"] == "invalid"
    assert "未找到有效的插件版本目录" in statuses["no-version"]["error"]
    assert host.enable("escape-entry") is False
    assert host.start_all() == []
    assert not escape_marker.exists()


def test_incompatible_plugin_rejected_with_chinese_reason(tmp_path):
    plugins_dir = tmp_path / "plugins"
    import_marker = tmp_path / "imported.txt"
    source = f'''
from pathlib import Path
Path({str(import_marker)!r}).write_text("imported", encoding="utf-8")
class Plugin:
    def start(self, ctx): pass
    def stop(self): pass
def create_plugin(): return Plugin()
'''
    _make_plugin(plugins_dir, plugin_id="future-api", source=source, manifest_overrides={"api_version": 2})
    _make_plugin(plugins_dir, plugin_id="future-core", source=source, manifest_overrides={"core_requires": ">=9.0,<10.0"})

    host = _new_host(tmp_path)
    statuses = {item["id"]: item for item in host.discover()}
    assert statuses["future-api"]["state"] == "incompatible"
    assert any("API 版本不兼容" in reason for reason in statuses["future-api"]["reasons"])
    assert statuses["future-core"]["state"] == "incompatible"
    assert any("不满足插件要求" in reason for reason in statuses["future-core"]["reasons"])
    assert host.enable("future-api") is False
    assert host.enable("future-core") is False
    assert host.start_all() == []
    assert not import_marker.exists()


def test_sha256_mismatch_and_missing_integrity_rejected(tmp_path):
    plugins_dir = tmp_path / "plugins"
    import_marker = tmp_path / "imported.txt"
    source = f'''
from pathlib import Path
Path({str(import_marker)!r}).write_text("imported", encoding="utf-8")
class Plugin:
    def start(self, ctx): pass
    def stop(self): pass
def create_plugin(): return Plugin()
'''
    plugin_dir, _sha = _make_plugin(plugins_dir, plugin_id="tampered", source=source)
    (plugin_dir / "plugin.py").write_text(source + "\n# tampered\n", encoding="utf-8")
    _make_plugin(plugins_dir, plugin_id="no-integrity", source=source, manifest_overrides={"integrity": {}})

    host = _new_host(tmp_path)
    statuses = {item["id"]: item for item in host.discover()}
    assert statuses["tampered"]["state"] == "invalid"
    assert statuses["tampered"]["integrity_ok"] is False
    assert "SHA256 校验失败" in statuses["tampered"]["error"]
    assert statuses["no-integrity"]["state"] == "invalid"
    assert "缺少 integrity.sha256" in statuses["no-integrity"]["error"]
    assert host.enable("tampered") is False
    assert host.enable("no-integrity") is False
    assert host.start_all() == []
    assert not import_marker.exists()


def _ed_secret_expand(seed: bytes):
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def _ed_public_key(seed: bytes) -> bytes:
    a, _prefix = _ed_secret_expand(seed)
    return host_mod._ed_encode_point(host_mod._ed_mul(host_mod._ED_BASE, a))


def _ed_sign(seed: bytes, message: bytes) -> bytes:
    a, prefix = _ed_secret_expand(seed)
    pk = host_mod._ed_encode_point(host_mod._ed_mul(host_mod._ED_BASE, a))
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % host_mod._ED_L
    r_point = host_mod._ed_encode_point(host_mod._ed_mul(host_mod._ED_BASE, r))
    k = int.from_bytes(hashlib.sha512(r_point + pk + message).digest(), "little") % host_mod._ED_L
    s = (r + k * a) % host_mod._ED_L
    return r_point + s.to_bytes(32, "little")


def test_ed25519_rfc8032_vector_and_signature_integration(tmp_path):
    # RFC 8032 TEST 1（空消息）
    pk = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
    sig = "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
    assert verify_ed25519(pk, b"", sig) is True
    assert verify_ed25519(pk, b"x", sig) is False
    assert verify_ed25519("not-a-key", b"", sig) is False
    assert verify_ed25519(pk, b"", "zz") is False

    seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    assert _ed_public_key(seed).hex() == pk

    plugins_dir = tmp_path / "plugins"
    marker = tmp_path / "started.txt"
    plugin_dir, sha = _make_plugin(plugins_dir, source=_basic_source(marker))
    unsigned_doc = _manifest_doc(integrity={"sha256": sha})
    signature = _ed_sign(seed, host_mod.manifest_signing_bytes(unsigned_doc)).hex()
    manifest_doc = _manifest_doc(integrity={"sha256": sha, "signature": signature})
    _rewrite_manifest(plugin_dir, manifest_doc)

    signed_host = _new_host(tmp_path, public_key=pk)
    status = signed_host.discover()[0]
    assert status["state"] == "disabled"
    assert status["signature_verified"] is True
    assert signed_host.enable("dsh-pet-live", start=True) is True
    assert status["id"] == "dsh-pet-live"
    assert signed_host.is_running("dsh-pet-live") is True

    # 无公钥时跳过签名校验（独立状态文件，避免继承上面已启用状态）
    no_key_host = _new_host(tmp_path, public_key=None, state_path=tmp_path / "nokey.json")
    status = no_key_host.discover()[0]
    assert status["state"] == "disabled"
    assert status["signature_verified"] is None

    # 签名被篡改：拒绝
    bad_doc = _manifest_doc(integrity={"sha256": sha, "signature": "00" * 64})
    _rewrite_manifest(plugin_dir, bad_doc)
    bad_host = _new_host(tmp_path, public_key=pk, state_path=tmp_path / "bad.json")
    status = bad_host.discover()[0]
    assert status["state"] == "invalid"
    assert "Ed25519 签名校验失败" in status["error"]
    assert bad_host.enable("dsh-pet-live") is False

    # 有公钥但缺少签名：拒绝
    missing_doc = _manifest_doc(integrity={"sha256": sha})
    _rewrite_manifest(plugin_dir, missing_doc)
    missing_host = _new_host(tmp_path, public_key=pk, state_path=tmp_path / "missing.json")
    status = missing_host.discover()[0]
    assert status["state"] == "invalid"
    assert "缺少 Ed25519 签名" in status["error"]


# ---------------------------------------------------------------- 生命周期 / 能力 / 持久化
def test_lifecycle_sources_settings_domains_and_disable_retains_config(tmp_path):
    marker = tmp_path / "marker.txt"
    _make_plugin(tmp_path / "plugins", source=_basic_source(marker))
    events = []
    proposals = []
    host = _new_host(
        tmp_path,
        on_event=lambda pid, event: events.append((pid, event)),
        on_proposal=lambda pid, proposal: proposals.append((pid, proposal)),
    )
    host.discover()
    assert host.enable("dsh-pet-live") is True
    assert host.start_all() == ["dsh-pet-live"]
    assert host.is_running("dsh-pet-live") is True
    assert marker.read_text(encoding="utf-8") == "started"

    assert len(events) == 1
    pid, event = events[0]
    assert pid == "dsh-pet-live"
    assert event.source == "live" and event.text == "hello" and event.trust == "external"
    assert len(host.registered_sources("dsh-pet-live")) == 1
    assert len(host.registered_policies("dsh-pet-live")) == 1

    domains = host.settings_domains()
    assert [domain.id for domain in domains] == ["live"]
    assert domains[0].plugin_id == "dsh-pet-live"
    assert domains[0].keywords == ("弹幕",)
    steps = host.startup_steps()
    assert [step.id for step in steps] == ["live_check"]

    status = host.plugin_status("dsh-pet-live")
    assert status["state"] == "running"
    assert status["metrics"]["started"]["count"] == 1
    assert status["last_source_status"]["state"] == "running"
    assert status["settings_domains"][0]["id"] == "live"
    assert status["startup_steps"][0]["id"] == "live_check"
    assert host.config_snapshot("dsh-pet-live")["last_start"] == "yes"

    # 运行中关闭：停止采集与任务、隐藏设置、保留配置
    assert host.disable("dsh-pet-live") is True
    assert marker.read_text(encoding="utf-8") == "stopped"
    assert host.is_running("dsh-pet-live") is False
    assert host.settings_domains() == []
    assert host.startup_steps() == []
    assert host.registered_sources("dsh-pet-live") == []
    assert host.plugin_status("dsh-pet-live")["state"] == "disabled"
    assert host.config_snapshot("dsh-pet-live")["last_start"] == "yes"
    assert host.is_enabled("dsh-pet-live") is False

    # 重新启用：配置保留，插件可再次启动
    assert host.enable("dsh-pet-live", start=True) is True
    assert host.is_running("dsh-pet-live") is True
    assert host.config_snapshot("dsh-pet-live")["last_start"] == "yes"
    assert host.stop_all() == ["dsh-pet-live"]
    assert host.plugin_status("dsh-pet-live")["state"] == "stopped"


def test_live_danmaku_feature_default_off_and_manual_enable_persisted(tmp_path):
    marker = tmp_path / "marker.txt"
    _make_plugin(tmp_path / "plugins", source=_basic_source(marker))
    host = _new_host(tmp_path)
    host.discover()
    host.enable("dsh-pet-live")
    host.start_all()

    status = host.plugin_status("dsh-pet-live")
    feature = status["features"][0]
    assert feature["id"] == "live_danmaku"
    # 即使插件声明 default_enabled=True，live_danmaku 也必须默认关
    assert feature["default_enabled"] is False
    assert feature["enabled"] is False
    assert host.is_feature_enabled("dsh-pet-live", "live_danmaku") is False

    assert host.enable_feature("dsh-pet-live", "live_danmaku") is True
    assert host.is_feature_enabled("dsh-pet-live", "live_danmaku") is True
    state = json.loads((tmp_path / "plugins.json").read_text(encoding="utf-8"))
    assert state["plugins"]["dsh-pet-live"]["enabled_features"] == ["live_danmaku"]

    # 新宿主实例从持久化状态恢复启用与功能开关
    host2 = _new_host(tmp_path)
    host2.discover()
    assert host2.is_enabled("dsh-pet-live") is True
    assert host2.is_feature_enabled("dsh-pet-live", "live_danmaku") is True
    host2.start_all()
    assert host2.is_running("dsh-pet-live") is True

    assert host2.disable_feature("dsh-pet-live", "live_danmaku") is True
    assert host2.is_feature_enabled("dsh-pet-live", "live_danmaku") is False


def test_capability_missing_disables_related_features(tmp_path):
    source = '''
from pet.plugin_api import TurnProposal

class Plugin:
    def start(self, ctx):
        results = {}
        results["source"] = ctx.register_source(type("S", (), {"start": lambda self, emit, status=None: None, "stop": lambda self: None, "status": lambda self: "ok"})())
        results["policy"] = ctx.register_policy(type("P", (), {"classify": lambda self, e: None, "build_proposal": lambda self, items: None})())
        results["domain"] = ctx.register_settings_domain({"id": "live", "title": "直播"})
        results["keyring_set"] = ctx.keyring.set("cookie", "secret")
        results["keyring_get"] = ctx.keyring.get("cookie")
        results["metrics"] = ctx.metrics.emit("m", 1)
        results["submit"] = ctx.voice.submit(TurnProposal(source="live", prompt="hi"))
        ctx.config.set("results", results)
    def stop(self):
        pass

def create_plugin():
    return Plugin()
'''
    _make_plugin(
        tmp_path / "plugins",
        source=source,
        manifest_overrides={"capabilities": ["voice.external_input"]},
    )
    keyring = FakeKeyring()
    proposals = []
    host = _new_host(
        tmp_path,
        keyring_backend=keyring,
        on_proposal=lambda pid, proposal: proposals.append(proposal),
    )
    host.discover()
    host.enable("dsh-pet-live", start=True)
    results = host.config_snapshot("dsh-pet-live")["results"]
    assert results["source"] is True
    assert results["policy"] is True
    assert results["domain"] is False
    assert results["keyring_set"] is False
    assert results["keyring_get"] == ""
    assert results["metrics"] is False
    assert results["submit"] is True
    assert keyring.data == {}
    assert host.settings_domains() == []
    assert len(proposals) == 1 and proposals[0].source == "live"

    diagnostics = host.plugin_status("dsh-pet-live")["diagnostics"]
    disabled_caps = {item.get("capability") for item in diagnostics if item["code"] == "capability_disabled"}
    assert {"settings.domain", "keyring.read", "metrics.emit"} <= disabled_caps


def test_manifest_parses_legacy_keyring_refs():
    manifest = api.parse_manifest(_manifest_doc(
        legacy_keyring_refs=["voice_chat/danmaku_cookie", "  voice_chat/x  ",
                            "voice_chat/danmaku_cookie"]))
    assert manifest.legacy_keyring_refs == ("voice_chat/danmaku_cookie", "voice_chat/x")
    assert api.parse_manifest(_manifest_doc()).legacy_keyring_refs == ()
    with pytest.raises(api.PluginManifestError):
        api.parse_manifest(_manifest_doc(legacy_keyring_refs=["plugin/other/x"]))
    with pytest.raises(api.PluginManifestError):
        api.parse_manifest(_manifest_doc(legacy_keyring_refs="voice_chat/x"))


def test_keyring_namespace_denies_refs_outside_the_plugin(tmp_path):
    source = '''
class Plugin:
    def start(self, ctx):
        results = {
            "own_set": ctx.keyring.set("cookie", "mine"),
            "own_get": ctx.keyring.get("cookie"),
            "own_full_get": ctx.keyring.get("plugin/dsh-pet-live/cookie"),
            "foreign_get": ctx.keyring.get("voice_chat/doubao_key"),
            "foreign_set": ctx.keyring.set("voice_chat/doubao_key", "x"),
            "foreign_persisted": ctx.keyring.persisted("voice_chat/doubao_key"),
            "other_plugin_get": ctx.keyring.get("plugin/other-plugin/cookie"),
        }
        ctx.config.set("results", results)
    def stop(self):
        pass

def create_plugin():
    return Plugin()
'''
    _make_plugin(tmp_path / "plugins", source=source)
    keyring = FakeKeyring()
    keyring.data["voice_chat/doubao_key"] = "host-secret"
    keyring.data["plugin/other-plugin/cookie"] = "theirs"
    host = _new_host(tmp_path, keyring_backend=keyring)
    host.discover()
    host.enable("dsh-pet-live", start=True)

    results = host.config_snapshot("dsh-pet-live")["results"]
    assert results["own_set"] is True
    assert results["own_get"] == "mine"
    assert results["own_full_get"] == "mine"
    assert results["foreign_get"] == ""
    assert results["foreign_set"] is False
    assert results["foreign_persisted"] is False
    assert results["other_plugin_get"] == ""
    assert keyring.data["voice_chat/doubao_key"] == "host-secret"
    assert keyring.data["plugin/other-plugin/cookie"] == "theirs"
    codes = {item["code"] for item in host.plugin_status("dsh-pet-live")["diagnostics"]}
    assert "keyring_denied" in codes


def test_declared_legacy_refs_are_read_and_clear_only(tmp_path):
    source = '''
class Plugin:
    def start(self, ctx):
        results = {
            "legacy_get": ctx.keyring.get("voice_chat/danmaku_cookie"),
            "legacy_persisted": ctx.keyring.persisted("voice_chat/danmaku_cookie"),
            "legacy_set": ctx.keyring.set("voice_chat/danmaku_cookie", "new"),
            "undeclared_get": ctx.keyring.get("voice_chat/douyin_account_id"),
        }
        ctx.config.set("results", results)
        ctx.keyring.clear("voice_chat/danmaku_cookie")
        ctx.config.set("after_clear", ctx.keyring.get("voice_chat/danmaku_cookie"))
    def stop(self):
        pass

def create_plugin():
    return Plugin()
'''
    _make_plugin(
        tmp_path / "plugins",
        source=source,
        manifest_extra={"legacy_keyring_refs": ["voice_chat/danmaku_cookie"]},
    )
    keyring = FakeKeyring()
    keyring.data["voice_chat/danmaku_cookie"] = "old-cookie"
    keyring.data["voice_chat/douyin_account_id"] = "old-account"
    host = _new_host(tmp_path, keyring_backend=keyring)
    host.discover()
    host.enable("dsh-pet-live", start=True)

    snapshot = host.config_snapshot("dsh-pet-live")
    results = snapshot["results"]
    assert results["legacy_get"] == "old-cookie"
    assert results["legacy_persisted"] is True
    assert results["legacy_set"] is False, "声明的旧引用只读可清，写一律拒绝"
    assert results["undeclared_get"] == "", "没声明的旧引用一律拒绝"
    assert snapshot["after_clear"] == ""
    assert "voice_chat/danmaku_cookie" not in keyring.data
    assert keyring.data["voice_chat/douyin_account_id"] == "old-account"


def test_host_keyring_rechecks_prefix_for_plugin_calls(tmp_path):
    source = (
        "class Plugin:\n    def start(self, ctx):\n        pass\n\n"
        "    def stop(self):\n        pass\n\n\ndef create_plugin():\n    return Plugin()\n"
    )
    _make_plugin(
        tmp_path / "plugins",
        source=source,
        manifest_extra={"legacy_keyring_refs": ["voice_chat/danmaku_cookie"]},
    )
    keyring = FakeKeyring()
    keyring.data["voice_chat/doubao_key"] = "host-secret"
    keyring.data["voice_chat/danmaku_cookie"] = "old-cookie"
    keyring.data["plugin/dsh-pet-live/cookie"] = "mine"
    host = _new_host(tmp_path, keyring_backend=keyring)
    host.discover()

    assert host.keyring_get("plugin/dsh-pet-live/cookie", plugin_id="dsh-pet-live") == "mine"
    assert host.keyring_get("voice_chat/danmaku_cookie", plugin_id="dsh-pet-live") == "old-cookie"
    assert host.keyring_get("voice_chat/doubao_key", plugin_id="dsh-pet-live") == ""
    assert host.keyring_set("voice_chat/doubao_key", "x", plugin_id="dsh-pet-live") is False
    assert host.keyring_set("voice_chat/danmaku_cookie", "x", plugin_id="dsh-pet-live") is False
    host.keyring_clear("voice_chat/doubao_key", plugin_id="dsh-pet-live")
    assert keyring.data["voice_chat/doubao_key"] == "host-secret"
    codes = {item["code"] for item in host.plugin_status("dsh-pet-live")["diagnostics"]}
    assert "keyring_denied" in codes


def test_keyring_namespace_config_and_metrics_isolated_from_config_json(tmp_path):
    source = '''
class Plugin:
    def start(self, ctx):
        ctx.config.set("room", "12345")
        ctx.keyring.set("cookie", "secret-token")
        ctx.metrics.emit("events", 2, platform="douyin")
        ctx.metrics.gauge("queue", 5)
    def stop(self):
        pass
def create_plugin():
    return Plugin()
'''
    _make_plugin(tmp_path / "plugins", source=source)
    keyring = FakeKeyring()
    host = _new_host(tmp_path, keyring_backend=keyring)
    host.discover()
    host.enable("dsh-pet-live", start=True)

    assert keyring.data == {"plugin/dsh-pet-live/cookie": "secret-token"}
    snapshot = host.config_snapshot("dsh-pet-live")
    assert snapshot == {"room": "12345"}
    state_text = (tmp_path / "plugins.json").read_text(encoding="utf-8")
    assert "12345" in state_text
    assert "secret-token" not in state_text
    assert not (tmp_path / "config.json").exists()

    status = host.plugin_status("dsh-pet-live")
    assert status["metrics"]["events"]["count"] == 1
    assert status["metrics"]["events"]["last"] == 2
    assert status["metrics"]["events"]["labels"] == {"platform": "douyin"}
    assert status["metrics"]["queue"]["last"] == 5


# ---------------------------------------------------------------- 异常隔离 / fault
def test_start_exception_isolated_and_consecutive_failures_enter_fault(tmp_path):
    source = '''
class Plugin:
    def start(self, ctx):
        raise RuntimeError("boom-start")
    def stop(self):
        raise RuntimeError("boom-stop")
def create_plugin():
    return Plugin()
'''
    _make_plugin(tmp_path / "plugins", source=source)
    host = _new_host(tmp_path)
    host.discover()
    host.enable("dsh-pet-live")

    assert host.start_plugin("dsh-pet-live") is False
    status = host.plugin_status("dsh-pet-live")
    assert status["state"] == "stopped"
    assert status["consecutive_failures"] == 1
    assert "插件启动失败" in status["error"] and "boom-start" in status["error"]

    assert host.start_plugin("dsh-pet-live") is False
    assert host.plugin_status("dsh-pet-live")["state"] == "stopped"

    assert host.start_plugin("dsh-pet-live") is False
    status = host.plugin_status("dsh-pet-live")
    assert status["state"] == "fault"
    assert status["consecutive_failures"] == 3
    assert "连续故障" in status["error"] and "故障隔离" in status["error"]
    assert host.start_all() == []
    assert host.is_running("dsh-pet-live") is False
    host.stop_all()

    # 停用/重新启用后重置 fault 计数，可再次尝试
    assert host.disable("dsh-pet-live") is True
    assert host.plugin_status("dsh-pet-live")["state"] == "disabled"
    assert host.enable("dsh-pet-live") is True
    status = host.plugin_status("dsh-pet-live")
    assert status["state"] == "stopped"
    assert status["consecutive_failures"] == 0


def test_stop_exception_is_isolated_on_disable(tmp_path):
    source = '''
class Plugin:
    def start(self, ctx):
        ctx.config.set("k", "v")
    def stop(self):
        raise RuntimeError("boom-stop")
def create_plugin():
    return Plugin()
'''
    _make_plugin(tmp_path / "plugins", source=source)
    host = _new_host(tmp_path)
    host.discover()
    host.enable("dsh-pet-live", start=True)
    assert host.is_running("dsh-pet-live") is True
    assert host.disable("dsh-pet-live") is True
    status = host.plugin_status("dsh-pet-live")
    assert status["state"] == "disabled"
    assert host.config_snapshot("dsh-pet-live")["k"] == "v"
    assert any(item["code"] == "stop_error" for item in status["diagnostics"])


def test_voice_proposal_submit_and_handler_exception_fault(tmp_path):
    source = '''
from pet.plugin_api import TurnProposal

class Plugin:
    def start(self, ctx):
        results = []
        for index in range(3):
            results.append(ctx.voice.submit(TurnProposal(
                source="live", tier=2, items=("a", "b"), prompt=f"p{index}",
                speak=True, bubble=True, display_prefix="[弹幕]",
                created_ms=10, deadline_ms=20,
            )))
        results.append(ctx.voice.submit({"not": "a proposal"}))
        ctx.config.set("results", results)
    def stop(self):
        pass
def create_plugin():
    return Plugin()
'''
    _make_plugin(tmp_path / "plugins", source=source)
    received = []

    def handler(plugin_id, proposal):
        received.append((plugin_id, proposal))
        raise RuntimeError("handler-boom")

    host = _new_host(tmp_path, on_proposal=handler)
    host.discover()
    host.enable("dsh-pet-live")
    assert host.start_plugin("dsh-pet-live") is False
    status = host.plugin_status("dsh-pet-live")
    assert status["state"] == "fault"
    assert status["consecutive_failures"] == 3
    assert "语音提案处理异常" in status["error"]
    results = host.config_snapshot("dsh-pet-live")["results"]
    assert results[:3] == [False, False, False]
    assert results[3] is False
    assert len(received) == 3
    proposal = received[0][1]
    assert proposal.source == "live" and proposal.tier == 2
    assert proposal.items == ("a", "b")
    assert proposal.prompt == "p0"
    assert proposal.display_prefix == "[弹幕]"
    assert any(item["code"] == "invalid_proposal" for item in status["diagnostics"])
    host.stop_all()


def test_event_handler_exception_faults_and_is_isolated(tmp_path):
    source = '''
from pet.plugin_api import InputEvent

class Source:
    def start(self, emit, status=None):
        for index in range(3):
            emit(InputEvent(source="live", kind="message", text=f"m{index}", native_id=str(index)))
    def stop(self):
        pass
    def status(self):
        return "running"

class Plugin:
    def start(self, ctx):
        ctx.register_source(Source())
    def stop(self):
        pass
def create_plugin():
    return Plugin()
'''
    _make_plugin(tmp_path / "plugins", source=source)
    seen = []

    def handler(plugin_id, event):
        seen.append(event.text)
        raise RuntimeError("event-boom")

    host = _new_host(tmp_path, on_event=handler)
    host.discover()
    host.enable("dsh-pet-live")
    assert host.start_plugin("dsh-pet-live") is False
    status = host.plugin_status("dsh-pet-live")
    assert status["state"] == "fault"
    assert status["consecutive_failures"] == 3
    assert seen == ["m0", "m1", "m2"]
    assert "事件处理异常" in status["error"]
    host.stop_all()


def test_proposal_handler_success_and_return_false(tmp_path):
    source = '''
from pet.plugin_api import TurnProposal

class Plugin:
    def start(self, ctx):
        ctx.config.set("ok", ctx.voice.submit(TurnProposal(source="live", prompt="ok")))
        ctx.config.set("rejected", ctx.voice.submit(TurnProposal(source="live", prompt="no")))
    def stop(self):
        pass
def create_plugin():
    return Plugin()
'''
    _make_plugin(tmp_path / "plugins", source=source)
    calls = []

    def handler(plugin_id, proposal):
        calls.append(proposal.prompt)
        return proposal.prompt == "ok"

    host = _new_host(tmp_path, on_proposal=handler)
    host.discover()
    host.enable("dsh-pet-live", start=True)
    assert host.is_running("dsh-pet-live") is True
    assert calls == ["ok", "no"]
    snapshot = host.config_snapshot("dsh-pet-live")
    assert snapshot == {"ok": True, "rejected": False}


def test_scheduler_wrapper_isolates_callback_errors_and_stops_on_disable(tmp_path):
    source = '''
class Plugin:
    def start(self, ctx):
        self.ctx = ctx
        ctx.scheduler.start(50, self._tick)
    def _tick(self):
        raise RuntimeError("tick-boom")
    def stop(self):
        pass
def create_plugin():
    return Plugin()
'''
    _make_plugin(tmp_path / "plugins", source=source)

    class FakeScheduler:
        def __init__(self):
            self.started = []
            self.stops = 0
            self.callback = None

        def start(self, interval_ms, callback):
            self.started.append(interval_ms)
            self.callback = callback

        def stop(self):
            self.stops += 1

    fake = FakeScheduler()
    host = _new_host(tmp_path, scheduler_factory=lambda: fake)
    host.discover()
    host.enable("dsh-pet-live", start=True)
    assert host.is_running("dsh-pet-live") is True
    assert fake.started == [50]
    assert fake.callback is not None

    fake.callback()
    status = host.plugin_status("dsh-pet-live")
    assert status["state"] == "running"
    assert status["consecutive_failures"] == 1
    assert "定时任务异常" in status["error"]

    fake.callback()
    fake.callback()
    status = host.plugin_status("dsh-pet-live")
    assert status["state"] == "fault"
    assert status["consecutive_failures"] == 3

    # fault 后回调不再执行，stop_all 停止调度器
    fake.callback()
    assert host.plugin_status("dsh-pet-live")["consecutive_failures"] == 3
    host.stop_all()
    assert fake.stops >= 1


# ---------------------------------------------------------------- 许可宿主辅助 / 路径 / 并发
def test_host_trial_helpers_and_purchase_prompt(tmp_path):
    marker = tmp_path / "marker.txt"
    _make_plugin(tmp_path / "plugins", source=_basic_source(marker))
    host = _new_host(tmp_path)
    host.discover()
    t0 = 1_700_000_000.0

    info = host.license_info("dsh-pet-live")
    assert info is not None
    assert info.trial_days == 7 and info.edition == "buyout"
    status = host.trial_status("dsh-pet-live", now=t0)
    assert status.state == "not_started"
    assert host.paid_features_enabled("dsh-pet-live", now=t0) is False

    started = host.start_trial("dsh-pet-live", now=t0)
    assert started.state == "trial" and started.remaining_days == 7
    assert host.paid_features_enabled("dsh-pet-live", now=t0 + 86400) is True
    prompt = host.purchase_prompt("dsh-pet-live", now=t0 + 86400, purchase_url="https://shop.example", contact="QQ 123")
    assert "还剩 6 天" in prompt and "https://shop.example" in prompt and "QQ 123" in prompt

    expired_at = t0 + 7 * 86400 + 1
    assert host.paid_features_enabled("dsh-pet-live", now=expired_at) is False
    expired_prompt = host.purchase_prompt("dsh-pet-live", now=expired_at, purchase_url="https://shop.example")
    assert "已到期" in expired_prompt and "付费功能已关闭" in expired_prompt

    activated = host.activate_plugin("dsh-pet-live", now=expired_at)
    assert activated.state == "activated"
    assert host.paid_features_enabled("dsh-pet-live", now=expired_at + 100) is True
    assert (tmp_path / "plugin_license.json").is_file()
    # 许可状态不写进主配置/插件启用状态
    assert not (tmp_path / "plugins.json").exists()
    assert not (tmp_path / "config.json").exists()


def test_default_plugins_dir_env_override_and_env_public_key(tmp_path, monkeypatch):
    override = tmp_path / "dev-plugins"
    monkeypatch.setenv("DSH_PET_PLUGINS_DIR", str(override))
    assert host_mod.default_plugins_dir() == override

    monkeypatch.delenv("DSH_PET_PLUGINS_DIR", raising=False)
    default_dir = host_mod.default_plugins_dir()
    assert default_dir.name == "plugins"
    assert default_dir.parent.name == "dsh-pet-standalone"

    monkeypatch.setenv("DSH_PET_PLUGIN_PUBLIC_KEY", "ab" * 32)
    host = _new_host(tmp_path)
    assert host.public_key == "ab" * 32


def test_registry_alias_and_status_shape_thread_safe(tmp_path):
    marker = tmp_path / "marker.txt"
    _make_plugin(tmp_path / "plugins", source=_basic_source(marker))
    host = PluginRegistry(
        plugins_dir=tmp_path / "plugins",
        state_path=tmp_path / "plugins.json",
        core_version="0.1.0",
        keyring_backend=FakeKeyring(),
    )
    assert isinstance(host, PluginRegistry)
    assert isinstance(_new_host(tmp_path), PluginHost)
    host.load_plugins()
    status = host.status()
    assert set(status) >= {"plugins_dir", "state_path", "core_version", "api_version", "started", "plugins"}
    assert status["plugins"][0]["id"] == "dsh-pet-live"
    assert status["plugins"][0]["state"] == "disabled"
    assert host.feature_catalog() == []

    # 并发查询/开关不应抛异常
    import threading

    errors = []

    def worker():
        try:
            for _ in range(50):
                host.status()
                host.is_feature_enabled("dsh-pet-live", "live_danmaku")
                host.feature_catalog()
        except Exception as exc:  # pragma: no cover - 失败才进入
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert errors == []


def test_discover_is_repeatable_and_preserves_running_runtime(tmp_path):
    marker = tmp_path / "marker.txt"
    _make_plugin(tmp_path / "plugins", source=_basic_source(marker))
    host = _new_host(tmp_path)
    host.discover()
    host.enable("dsh-pet-live", start=True)
    assert host.is_running("dsh-pet-live") is True
    runtime = host.get_record("dsh-pet-live").runtime
    host.discover()
    record = host.get_record("dsh-pet-live")
    assert record.state == "running"
    assert record.runtime is runtime
    assert host.settings_domains()[0].id == "live"

def test_import_error_isolated_and_never_imported_before_enable(tmp_path):
    import_marker = tmp_path / "imported.txt"
    source = f'''
from pathlib import Path
Path({str(import_marker)!r}).write_text("imported", encoding="utf-8")
raise RuntimeError("import-boom")
'''
    _make_plugin(tmp_path / "plugins", source=source)
    host = _new_host(tmp_path)
    status = host.discover()[0]
    assert status["state"] == "disabled"
    assert not import_marker.exists()
    assert host.start_all() == []
    assert not import_marker.exists()
    host.stop_all()
    assert host.enable("dsh-pet-live") is True
    assert not import_marker.exists()
    assert host.start_plugin("dsh-pet-live") is False
    assert import_marker.exists()
    status = host.plugin_status("dsh-pet-live")
    assert status["state"] == "stopped"
    assert "插件启动失败" in status["error"] and "import-boom" in status["error"]


def test_multiple_installed_versions_select_highest(tmp_path):
    marker = tmp_path / "marker.txt"
    _make_plugin(tmp_path / "plugins", version="1.2.0", source=_basic_source(marker))
    _make_plugin(tmp_path / "plugins", version="1.10.0", source=_basic_source(marker))
    host = _new_host(tmp_path)
    statuses = host.discover()
    assert len(statuses) == 1
    assert statuses[0]["version"] == "1.10.0"
    assert statuses[0]["state"] == "disabled"



# ---------------------------------------------------------------- entrypoint 兼容 / 私有插件联调
def test_manifest_entrypoint_accepts_path_and_module_forms():
    cases = [
        ("dsh_pet_live/plugin.py", ("path", "dsh_pet_live/plugin.py", "")),
        ("plugin.py", ("path", "plugin.py", "")),
        ("dsh_pet_live.plugin:create_plugin", ("module", "dsh_pet_live.plugin", "create_plugin")),
        ("dsh_pet_live.plugin:Plugin", ("module", "dsh_pet_live.plugin", "Plugin")),
        ("dsh_pet_live.plugin", ("module", "dsh_pet_live.plugin", "")),
    ]
    for entrypoint, expected in cases:
        manifest = api.parse_manifest(_manifest_doc(entrypoint=entrypoint))
        assert manifest.entrypoint == entrypoint
        assert api.split_entrypoint(manifest.entrypoint) == expected

    for entrypoint, needle in [
        ("dsh_pet_live.plugin:", "属性名无效"),
        ("dsh_pet_live.plugin:bad-attr", "属性名无效"),
        ("pkg/mod.py:create", "格式无效"),
        ("pkg..mod:create", "不能包含 .."),
        ("a..b", "不能包含 .."),
        ("../evil.py", "不能包含 .."),
        ("/abs/mod.py", "相对路径"),
        ("C:/abs/mod.py", "相对路径"),
    ]:
        with pytest.raises(api.PluginManifestError) as excinfo:
            api.parse_manifest(_manifest_doc(entrypoint=entrypoint))
        assert needle in str(excinfo.value)


def _package_plugin_files() -> dict[str, str]:
    return {
        "pkg/__init__.py": "",
        "pkg/helper.py": 'VALUE = "from-helper"\n',
        "pkg/plugin.py": '''
from .helper import VALUE

class Plugin:
    def start(self, ctx):
        ctx.config.set("value", VALUE)
        ctx.config.set("feature_active", ctx.is_feature_active("live_danmaku"))
    def stop(self):
        pass

def create_plugin():
    return Plugin()
''',
    }


@pytest.mark.parametrize("entrypoint", [
    "pkg.plugin:create_plugin",
    "pkg.plugin:Plugin",
    "pkg.plugin",
    "pkg/plugin.py",
])
def test_module_and_path_entrypoints_load_package_relative_imports(tmp_path, entrypoint):
    case_dir = tmp_path / "case"
    _make_plugin(
        case_dir / "plugins",
        files=_package_plugin_files(),
        manifest_overrides={"entrypoint": entrypoint},
    )
    host = _new_host(case_dir)
    status = host.discover()[0]
    assert status["state"] == "disabled"
    assert host.enable("dsh-pet-live") is True
    assert host.start_all() == ["dsh-pet-live"]
    assert host.is_running("dsh-pet-live") is True
    snapshot = host.config_snapshot("dsh-pet-live")
    assert snapshot["value"] == "from-helper"
    assert snapshot["feature_active"] is False
    host.stop_all()
    assert host.is_running("dsh-pet-live") is False


def test_module_entrypoint_missing_file_and_missing_attr(tmp_path):
    case_dir = tmp_path / "missing-file"
    _make_plugin(
        case_dir / "plugins",
        files={"pkg/__init__.py": "", "pkg/plugin.py": "def create_plugin(): pass\n"},
        manifest_overrides={"entrypoint": "pkg.not_here"},
    )
    host = _new_host(case_dir)
    status = host.discover()[0]
    assert status["state"] == "invalid"
    assert "入口文件不存在" in status["error"]

    case_dir2 = tmp_path / "missing-attr"
    _make_plugin(
        case_dir2 / "plugins",
        files=_package_plugin_files(),
        manifest_overrides={"entrypoint": "pkg.plugin:no_such_factory"},
    )
    host2 = _new_host(case_dir2)
    host2.discover()
    assert host2.enable("dsh-pet-live") is True
    assert host2.start_plugin("dsh-pet-live") is False
    status = host2.plugin_status("dsh-pet-live")
    assert status["state"] == "stopped"
    assert "未找到属性" in status["error"]


def test_entrypoint_symlink_rejected(tmp_path):
    plugin_dir = tmp_path / "plugins" / "dsh-pet-live" / "1.0.0"
    plugin_dir.mkdir(parents=True)
    real = plugin_dir / "real.py"
    real.write_text("def create_plugin(): pass\n", encoding="utf-8")
    link = plugin_dir / "plugin.py"
    try:
        os.symlink(real, link)
    except (OSError, NotImplementedError):
        pytest.skip("当前环境不允许创建符号链接")
    doc = _manifest_doc(integrity={"sha256": "0" * 64})
    (plugin_dir / "manifest.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    host = _new_host(tmp_path)
    status = host.discover()[0]
    assert status["state"] == "invalid"
    assert "符号链接" in status["error"]


def test_entrypoint_symlink_component_rejected_even_without_os_symlink(tmp_path, monkeypatch):
    plugin_dir = tmp_path / "plugins" / "dsh-pet-live" / "1.0.0"
    (plugin_dir / "pkg").mkdir(parents=True)
    (plugin_dir / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    entry = plugin_dir / "pkg" / "plugin.py"
    entry.write_text("def create_plugin(): pass\n", encoding="utf-8")
    doc = _manifest_doc(
        entrypoint="pkg.plugin:create_plugin",
        integrity={"sha256": "0" * 64},
    )
    (plugin_dir / "manifest.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    original = Path.is_symlink

    def fake_is_symlink(self):
        if self.resolve(strict=False) == entry.resolve(strict=False):
            return True
        return original(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    host = _new_host(tmp_path)
    status = host.discover()[0]
    assert status["state"] == "invalid"
    assert "符号链接" in status["error"]


def test_context_compat_feature_data_legacy_keyring_registration_metrics(tmp_path):
    source = '''
class DuckDomain:
    id = "live_duck"
    title = "直播鸭子"
    order = 42
    feature_id = "live_danmaku"
    keywords = ("弹幕", "直播")
    def build_page(self, dialog=None, parent=None):
        return "page"
    def apply(self, config):
        return dict(config or {})

class Plugin:
    def start(self, ctx):
        results = {}
        results["active"] = ctx.is_feature_active("live_danmaku")
        results["data_dir"] = ctx.plugin_data_dir
        results["legacy"] = ctx.legacy_config.get("voice_chat_danmaku_platform", "off")
        results["legacy_missing"] = ctx.legacy_config.get("nope", "fallback")
        results["secrets_alias"] = ctx.secrets is ctx.keyring
        results["kr_set"] = ctx.keyring.set("cookie", "secret")
        results["kr_full_get"] = ctx.keyring.get("plugin/dsh-pet-live/cookie")
        results["kr_persisted"] = ctx.keyring.persisted("plugin/dsh-pet-live/cookie")
        results["kr_legacy"] = ctx.keyring.get("voice_chat/old_cookie")
        sentinel = object()
        results["config_sentinel"] = ctx.config.get("missing_key", sentinel) is sentinel
        results["feature"] = ctx.register_feature("live_danmaku", "直播弹幕")
        results["step"] = ctx.register_startup_step("live_check", lambda: "checked")
        results["domain"] = ctx.register_settings_domain(DuckDomain())
        ctx.metrics.inc("hits", 2)
        ctx.metrics.set_gauge("queue", 3)
        ctx.metrics.observe_ms("latency", 10)
        ctx.metrics.observe_ms("latency", 20)
        results["metrics_get"] = ctx.metrics.get("hits")
        results["snapshot"] = ctx.metrics.snapshot()
        ctx.log("hello from plugin")
        ctx.config.set("results", results)
    def stop(self):
        pass

def create_plugin():
    return Plugin()
'''
    _make_plugin(
        tmp_path / "plugins",
        source=source,
        manifest_extra={"legacy_keyring_refs": ["voice_chat/old_cookie"]},
    )
    keyring = FakeKeyring()
    keyring.data["voice_chat/old_cookie"] = "legacy-cookie"
    data_dir = tmp_path / "custom-data"
    host = _new_host(
        tmp_path,
        data_dir=data_dir,
        legacy_config={"voice_chat_danmaku_platform": "bili"},
        keyring_backend=keyring,
    )
    host.discover()
    assert host.enable("dsh-pet-live") is True
    assert host.enable_feature("dsh-pet-live", "live_danmaku") is True
    assert host.start_all() == ["dsh-pet-live"]

    results = host.config_snapshot("dsh-pet-live")["results"]
    assert results["active"] is True
    assert results["data_dir"] == str(data_dir / "dsh-pet-live")
    assert Path(results["data_dir"]).is_dir()
    assert results["legacy"] == "bili"
    assert results["legacy_missing"] == "fallback"
    assert results["secrets_alias"] is True
    assert results["kr_set"] is True
    assert results["kr_full_get"] == "secret"
    assert results["kr_persisted"] is True
    assert results["kr_legacy"] == "legacy-cookie"
    assert results["config_sentinel"] is True
    assert results["feature"] is True
    assert results["step"] is True
    assert results["domain"] is True
    assert results["metrics_get"] == 2
    assert results["snapshot"]["counters"]["hits"] == 2
    assert results["snapshot"]["gauges"]["queue"] == 3.0
    assert results["snapshot"]["p95"]["latency"] in (10.0, 20.0)

    assert keyring.data["plugin/dsh-pet-live/cookie"] == "secret"
    assert keyring.data["voice_chat/old_cookie"] == "legacy-cookie"

    domains = host.settings_domains()
    assert len(domains) == 1
    domain = domains[0]
    assert domain.id == "live_duck" and domain.title == "直播鸭子"
    assert domain.order == 42 and domain.feature_id == "live_danmaku"
    assert domain.plugin_id == "dsh-pet-live"
    assert domain.keywords == ("弹幕", "直播")
    assert callable(domain.build_page) and domain.build_page() == "page"
    assert callable(domain.apply) and domain.apply({"a": 1}) == {"a": 1}

    steps = host.startup_steps()
    assert len(steps) == 1
    assert steps[0].id == "live_check"
    assert callable(steps[0].check) and steps[0].check() == "checked"
    assert steps[0].plugin_id == "dsh-pet-live"

    feature = host.plugin_status("dsh-pet-live")["features"][0]
    assert feature["id"] == "live_danmaku"
    assert feature["name"] == "直播弹幕"
    host.stop_all()


def test_legacy_config_adapter_supports_mapping_callable_and_missing():
    mapping = api.PluginLegacyConfig({"voice_chat_danmaku_platform": "douyin"})
    assert mapping.get("voice_chat_danmaku_platform", "off") == "douyin"
    assert mapping.get("missing", "fallback") == "fallback"
    assert "voice_chat_danmaku_platform" in mapping
    assert mapping.snapshot() == {"voice_chat_danmaku_platform": "douyin"}

    callable_view = api.PluginLegacyConfig(
        lambda key, default=None: {"voice_chat_danmaku_room_id": "99"}.get(key, default)
    )
    assert callable_view.get("voice_chat_danmaku_room_id", "") == "99"
    assert callable_view.get("missing", "x") == "x"

    empty = api.PluginLegacyConfig(None)
    assert empty.get("voice_chat_danmaku_enabled", False) is False
    assert empty.snapshot() == {}


def test_settings_domain_declarative_fields_roundtrip_and_coerce():
    from pet.plugin_api import PluginContext, SettingsDomain

    groups = lambda: ({"id": "g", "title": "组",
                        "fields": ({"key": "flag", "type": "bool"},)},)
    values = lambda: {"flag": True}

    def run_action(key, *, parent=None):
        return {"ok": True, "message": f"{key}:{parent}"}

    def action_status():
        return {"login": "未登录"}

    class DuckDomain:
        id = "live_duck"
        title = "直播鸭子"
        order = 7
        feature_id = "live_danmaku"
        keywords = ("弹幕",)
        field_groups = staticmethod(groups)
        apply = staticmethod(lambda cfg: dict(cfg or {}))
        build_page = None

    # 类体内同名赋值会遮蔽外层函数，故类创建后再挂载这三个回调
    DuckDomain.values = staticmethod(values)
    DuckDomain.run_action = staticmethod(run_action)
    DuckDomain.action_status = staticmethod(action_status)

    coerced = PluginContext._coerce_settings_domain(DuckDomain())
    assert isinstance(coerced, SettingsDomain)
    assert coerced.field_groups() == groups()
    assert coerced.values() == {"flag": True}
    assert coerced.run_action("login", parent="w") == {"ok": True, "message": "login:w"}
    assert coerced.action_status() == {"login": "未登录"}
    assert coerced.build_page is None
    replaced = coerced.with_plugin("dsh-pet-live")
    assert replaced.plugin_id == "dsh-pet-live"
    assert replaced.field_groups is coerced.field_groups

    bad = DuckDomain()
    bad.field_groups = "not-callable"
    bad.values = 3
    bad.run_action = None
    bad.action_status = []
    coerced_bad = PluginContext._coerce_settings_domain(bad)
    assert coerced_bad.field_groups is None
    assert coerced_bad.values is None
    assert coerced_bad.run_action is None
    assert coerced_bad.action_status is None

    mapping = SettingsDomain(id="m", title="映射", field_groups=groups, values=values,
                             run_action=run_action, action_status=action_status)
    assert callable(mapping.field_groups)
    assert mapping.action_status() == {"login": "未登录"}

def test_license_info_trial_seconds_optional_override():
    parsed = lic.parse_license({"trial_days": 7, "trial_seconds": 30})
    assert parsed.trial_seconds == 30
    assert lic.license_to_dict(parsed)["trial_seconds"] == 30
    default = lic.parse_license({"trial_days": 7})
    assert default.trial_seconds is None
    assert lic.license_to_dict(default)["trial_seconds"] is None
    for bad in (-1, "abc", True):
        with pytest.raises(lic.LicenseError, match="trial_seconds"):
            lic.parse_license({"trial_seconds": bad})


def test_manifest_icon_field_parsed_validated_and_serialized():
    from pet.plugin_api import PluginManifestError, parse_manifest

    parsed = parse_manifest(_manifest_doc(icon="assets/icon.png"))
    assert parsed.icon == "assets/icon.png"
    assert parsed.to_dict()["icon"] == "assets/icon.png"
    assert parse_manifest(_manifest_doc()).icon == ""
    for bad in ("/abs/icon.png", "../icon.png", "assets\\icon.png", "assets/icon.jpg"):
        with pytest.raises(PluginManifestError, match="icon"):
            parse_manifest(_manifest_doc(icon=bad))


def test_host_status_exposes_manifest_icon(tmp_path):
    plugin_dir = tmp_path / "plugins" / "dsh-pet-live" / "1.0.0"
    plugin_dir.mkdir(parents=True)
    doc = _manifest_doc(icon="assets/icon.png")
    doc["integrity"] = {"sha256": "0" * 64}
    (plugin_dir / "manifest.json").write_text(
        json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    host = PluginHost(
        plugins_dir=tmp_path / "plugins", state_path=tmp_path / "plugins.json",
        data_dir=tmp_path / "data", core_version="0.1.0")
    status = host.discover()[0]
    assert status["icon"] == "assets/icon.png"

