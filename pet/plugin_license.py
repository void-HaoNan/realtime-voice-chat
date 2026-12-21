# -*- coding: utf-8 -*-
"""插件许可元数据与本地试用/授权状态（纯 stdlib、零 Qt、不联网）。

公开核心只负责**解析、记录与展示**许可信息，不包含支付逻辑、私有密钥或强 DRM，
运行期不做在线心跳/强校验。

- :func:`parse_license`：解析 manifest 的 ``license`` 对象，缺省值对齐计划：
  ``trial_days=7``、``edition="buyout"``、``includes_updates="all"``、
  ``activation.required=False``；未知字段忽略。
- :class:`LicenseStateStore`：本地状态文件（JSON，原子写入）记录每个插件的
  试用开始时间与本地激活标记，提供剩余天数、到期判定与购买提示辅助。
- 试用倒计时只在用户显式开始试用后启动；状态文件损坏/缺失按未开始处理，
  绝不覆盖写坏的原文件（保存前无法解析时另起干净结构）。
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "DEFAULT_ACTIVATION_MODE",
    "DEFAULT_EDITION",
    "DEFAULT_INCLUDES_UPDATES",
    "DEFAULT_LICENSE_NAME",
    "DEFAULT_LICENSE_TYPE",
    "DEFAULT_LICENSE_VERSION",
    "DEFAULT_TRIAL_DAYS",
    "TRIAL_STATE_VERSION",
    "LicenseActivation",
    "LicenseError",
    "LicenseInfo",
    "LicenseStateStore",
    "TrialStatus",
    "build_purchase_prompt",
    "build_trial_prompt",
    "license_to_dict",
    "parse_license",
]

DEFAULT_TRIAL_DAYS = 7
DEFAULT_EDITION = "buyout"
DEFAULT_INCLUDES_UPDATES = "all"
DEFAULT_ACTIVATION_MODE = "local_state"
DEFAULT_LICENSE_TYPE = "proprietary"
DEFAULT_LICENSE_NAME = "DSH Pet Live License 1.0"
DEFAULT_LICENSE_VERSION = "1.0"
TRIAL_STATE_VERSION = 1
SECONDS_PER_DAY = 86400.0

TRIAL_STATE_NOT_STARTED = "not_started"
TRIAL_STATE_TRIAL = "trial"
TRIAL_STATE_EXPIRED = "expired"
TRIAL_STATE_ACTIVATED = "activated"


class LicenseError(ValueError):
    """许可元数据不合法（消息可直接展示给用户或构建者）。"""


@dataclass(frozen=True)
class LicenseActivation:
    required: bool = False
    mode: str = DEFAULT_ACTIVATION_MODE
    public_key: str | None = None

    def to_dict(self) -> dict:
        return {
            "required": bool(self.required),
            "mode": self.mode,
            "public_key": self.public_key,
        }


@dataclass(frozen=True)
class LicenseInfo:
    type: str = DEFAULT_LICENSE_TYPE
    name: str = DEFAULT_LICENSE_NAME
    spdx: str | None = None
    version: str = DEFAULT_LICENSE_VERSION
    url: str = ""
    trial_days: int = DEFAULT_TRIAL_DAYS
    trial_seconds: int | None = None
    edition: str = DEFAULT_EDITION
    includes_updates: str = DEFAULT_INCLUDES_UPDATES
    activation: LicenseActivation = field(default_factory=LicenseActivation)

    def to_dict(self) -> dict:
        return license_to_dict(self)


def _require_bool(value, field_name: str, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raise LicenseError(f"license.{field_name} 必须是布尔值：{value!r}")


def _parse_trial_days(value) -> int:
    if value is None:
        return DEFAULT_TRIAL_DAYS
    if isinstance(value, bool):
        raise LicenseError(f"license.trial_days 必须是非负整数：{value!r}")
    try:
        days = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise LicenseError(f"license.trial_days 必须是非负整数：{value!r}") from exc
    if days < 0:
        raise LicenseError(f"license.trial_days 不能为负数：{value!r}")
    return days


def _parse_trial_seconds(value) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise LicenseError(f"license.trial_seconds 必须是非负整数：{value!r}")
    try:
        seconds = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise LicenseError(f"license.trial_seconds 必须是非负整数：{value!r}") from exc
    if seconds < 0:
        raise LicenseError(f"license.trial_seconds 不能为负数：{value!r}")
    return seconds


def _parse_activation(doc) -> LicenseActivation:
    if doc is None:
        return LicenseActivation()
    if not isinstance(doc, dict):
        raise LicenseError("license.activation 必须是对象")
    required = _require_bool(doc.get("required"), "activation.required", False)
    mode = str(doc.get("mode") or DEFAULT_ACTIVATION_MODE).strip() or DEFAULT_ACTIVATION_MODE
    public_key = doc.get("public_key")
    if public_key is not None:
        public_key = str(public_key).strip() or None
    return LicenseActivation(required=required, mode=mode, public_key=public_key)


def parse_license(doc) -> LicenseInfo:
    """解析 manifest 的 ``license`` 字段；未知字段忽略，非法值抛 ``LicenseError``。"""
    if doc is None:
        return LicenseInfo()
    if not isinstance(doc, dict):
        raise LicenseError("manifest 的 license 必须是对象")
    spdx_raw = doc.get("spdx")
    if spdx_raw is None:
        spdx = None
    else:
        spdx = str(spdx_raw).strip() or None
    includes_raw = doc.get("includes_updates")
    if includes_raw is None:
        includes_updates = DEFAULT_INCLUDES_UPDATES
    elif isinstance(includes_raw, (list, tuple)):
        includes_updates = ",".join(str(item).strip() for item in includes_raw if str(item).strip()) or DEFAULT_INCLUDES_UPDATES
    else:
        includes_updates = str(includes_raw).strip() or DEFAULT_INCLUDES_UPDATES
    return LicenseInfo(
        type=str(doc.get("type") or DEFAULT_LICENSE_TYPE).strip() or DEFAULT_LICENSE_TYPE,
        name=str(doc.get("name") or DEFAULT_LICENSE_NAME).strip() or DEFAULT_LICENSE_NAME,
        spdx=spdx,
        version=str(doc.get("version") or DEFAULT_LICENSE_VERSION).strip() or DEFAULT_LICENSE_VERSION,
        url=str(doc.get("url") or "").strip(),
        trial_days=_parse_trial_days(doc.get("trial_days")),
        trial_seconds=_parse_trial_seconds(doc.get("trial_seconds")),
        edition=str(doc.get("edition") or DEFAULT_EDITION).strip() or DEFAULT_EDITION,
        includes_updates=includes_updates,
        activation=_parse_activation(doc.get("activation")),
    )


def license_to_dict(info: LicenseInfo | None) -> dict | None:
    if info is None:
        return None
    return {
        "type": info.type,
        "name": info.name,
        "spdx": info.spdx,
        "version": info.version,
        "url": info.url,
        "trial_days": info.trial_days,
        "trial_seconds": info.trial_seconds,
        "edition": info.edition,
        "includes_updates": info.includes_updates,
        "activation": info.activation.to_dict(),
    }


@dataclass(frozen=True)
class TrialStatus:
    plugin_id: str
    state: str
    trial_days: int
    started_at: float | None = None
    expires_at: float | None = None
    remaining_seconds: float = 0.0
    remaining_days: int = 0
    activated_at: float | None = None

    @property
    def paid_features_enabled(self) -> bool:
        """试用期内或本地已激活时为 True；到期/未开始为 False。"""
        return self.state in (TRIAL_STATE_TRIAL, TRIAL_STATE_ACTIVATED)

    @property
    def trial_active(self) -> bool:
        return self.state == TRIAL_STATE_TRIAL

    @property
    def expired(self) -> bool:
        return self.state == TRIAL_STATE_EXPIRED

    @property
    def not_started(self) -> bool:
        return self.state == TRIAL_STATE_NOT_STARTED

    @property
    def activated(self) -> bool:
        return self.state == TRIAL_STATE_ACTIVATED

    def to_dict(self) -> dict:
        return {
            "plugin_id": self.plugin_id,
            "state": self.state,
            "trial_days": self.trial_days,
            "started_at": self.started_at,
            "expires_at": self.expires_at,
            "remaining_seconds": self.remaining_seconds,
            "remaining_days": self.remaining_days,
            "activated_at": self.activated_at,
            "paid_features_enabled": self.paid_features_enabled,
        }


def _atomic_write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    last_exc: Exception | None = None
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError as exc:  # Windows 杀软/索引服务短暂占用
            last_exc = exc
            time.sleep(0.05 * (attempt + 1))
    if last_exc is not None:
        raise last_exc
    os.replace(tmp, path)


def _now_or(now) -> float:
    return time.time() if now is None else float(now)


class LicenseStateStore:
    """本地试用/授权状态文件（不联网、不做强校验）。

    文件结构::

        {"version": 1, "plugins": {
            "<plugin_id>": {
                "trial_started_at": 1700000000.0,
                "trial_days": 7,
                "activated": false,
                "activated_at": null
            }
        }}
    """

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self._lock = threading.RLock()

    def _load_locked(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        plugins = data.get("plugins")
        if not isinstance(plugins, dict):
            plugins = {}
        return {"version": TRIAL_STATE_VERSION, "plugins": dict(plugins)}

    def _save_locked(self, data: dict) -> None:
        payload = {"version": TRIAL_STATE_VERSION, "plugins": dict(data.get("plugins") or {})}
        _atomic_write_json(self.path, payload)

    @staticmethod
    def _entry(data: dict, plugin_id: str) -> dict:
        raw = data["plugins"].get(plugin_id)
        if not isinstance(raw, dict):
            raw = {}
        entry = dict(raw)
        data["plugins"][plugin_id] = entry
        return entry

    @staticmethod
    def _build_status(plugin_id: str, entry: dict, *, now, trial_days: int) -> TrialStatus:
        stored_days = entry.get("trial_days")
        if isinstance(stored_days, bool) or not isinstance(stored_days, (int, float)):
            days = int(trial_days)
        else:
            days = max(0, int(stored_days))
        started_raw = entry.get("trial_started_at")
        started = float(started_raw) if isinstance(started_raw, (int, float)) and not isinstance(started_raw, bool) else None
        activated_raw = entry.get("activated_at")
        activated_at = float(activated_raw) if isinstance(activated_raw, (int, float)) and not isinstance(activated_raw, bool) else None
        activated = bool(entry.get("activated"))

        now_ts = _now_or(now)
        expires_at = started + days * SECONDS_PER_DAY if started is not None else None
        remaining_seconds = max(0.0, expires_at - now_ts) if expires_at is not None else 0.0
        remaining_days = math.ceil(remaining_seconds / SECONDS_PER_DAY) if remaining_seconds > 0 else 0

        if activated:
            state = TRIAL_STATE_ACTIVATED
        elif started is None:
            state = TRIAL_STATE_NOT_STARTED
        elif remaining_seconds > 0:
            state = TRIAL_STATE_TRIAL
        else:
            state = TRIAL_STATE_EXPIRED
        return TrialStatus(
            plugin_id=plugin_id,
            state=state,
            trial_days=days,
            started_at=started,
            expires_at=expires_at,
            remaining_seconds=remaining_seconds,
            remaining_days=remaining_days,
            activated_at=activated_at,
        )

    def status(self, plugin_id: str, *, now=None, trial_days: int = DEFAULT_TRIAL_DAYS) -> TrialStatus:
        with self._lock:
            data = self._load_locked()
            entry = data["plugins"].get(plugin_id)
            if not isinstance(entry, dict):
                entry = {}
            return self._build_status(plugin_id, entry, now=now, trial_days=trial_days)

    def start_trial(self, plugin_id: str, *, now=None, trial_days: int = DEFAULT_TRIAL_DAYS) -> TrialStatus:
        """开始试用（幂等：已有开始时间则保留原时间，绝不重置倒计时）。"""
        with self._lock:
            data = self._load_locked()
            entry = self._entry(data, plugin_id)
            if not entry.get("activated") and entry.get("trial_started_at") is None:
                entry["trial_started_at"] = _now_or(now)
                entry["trial_days"] = max(0, int(trial_days))
                entry.setdefault("activated", False)
                entry.setdefault("activated_at", None)
                self._save_locked(data)
            return self._build_status(plugin_id, entry, now=now, trial_days=trial_days)

    def activate(self, plugin_id: str, *, now=None) -> TrialStatus:
        """本地标记为已购买/已激活（不做强校验、不联网）。"""
        with self._lock:
            data = self._load_locked()
            entry = self._entry(data, plugin_id)
            if not entry.get("activated"):
                entry["activated"] = True
                entry["activated_at"] = _now_or(now)
                self._save_locked(data)
            return self._build_status(plugin_id, entry, now=now, trial_days=DEFAULT_TRIAL_DAYS)

    def reset(self, plugin_id: str | None = None) -> None:
        """清除本地试用/激活状态（测试或用户重置用）。"""
        with self._lock:
            if plugin_id is None:
                self._save_locked({"plugins": {}})
                return
            data = self._load_locked()
            if plugin_id in data["plugins"]:
                data["plugins"].pop(plugin_id, None)
                self._save_locked(data)

    def remaining_days(self, plugin_id: str, *, now=None, trial_days: int = DEFAULT_TRIAL_DAYS) -> int:
        return self.status(plugin_id, now=now, trial_days=trial_days).remaining_days

    def is_expired(self, plugin_id: str, *, now=None, trial_days: int = DEFAULT_TRIAL_DAYS) -> bool:
        return self.status(plugin_id, now=now, trial_days=trial_days).expired

    def paid_features_enabled(self, plugin_id: str, *, now=None, trial_days: int = DEFAULT_TRIAL_DAYS) -> bool:
        return self.status(plugin_id, now=now, trial_days=trial_days).paid_features_enabled


def build_trial_prompt(
    info: LicenseInfo | None = None,
    *,
    purchase_url: str = "",
    contact: str = "",
) -> str:
    """首次打开付费功能前的试用说明文案（含 7 天全功能试用与买断说明）。"""
    days = info.trial_days if info is not None else DEFAULT_TRIAL_DAYS
    edition = info.edition if info is not None else DEFAULT_EDITION
    lines = [
        f"本插件提供 {days} 天全功能免费试用；开始试用后才开始倒计时，到期后将关闭全部付费功能。",
        "一次性买断，包含所有版本更新。" if edition == "buyout" else f"授权版本：{edition}。",
    ]
    url = purchase_url or (info.url if info is not None else "")
    if url:
        lines.append(f"购买/获取插件包：{url}")
    if contact:
        lines.append(f"联系方式：{contact}")
    return "\n".join(lines)


def build_purchase_prompt(
    info: LicenseInfo | None = None,
    *,
    expired: bool = True,
    remaining_days: int | None = None,
    purchase_url: str = "",
    contact: str = "",
) -> str:
    """试用到期/剩余提示 + 购买链接与联系方式（本地生成，不联网）。"""
    days = info.trial_days if info is not None else DEFAULT_TRIAL_DAYS
    edition = info.edition if info is not None else DEFAULT_EDITION
    if expired:
        head = "试用已到期，付费功能已关闭。"
    elif remaining_days is not None:
        head = f"试用还剩 {remaining_days} 天（共 {days} 天），到期后将关闭付费功能。"
    else:
        head = f"本插件提供 {days} 天全功能免费试用。"
    lines = [
        head,
        "一次性买断，包含所有版本更新。" if edition == "buyout" else f"授权版本：{edition}。",
    ]
    url = purchase_url or (info.url if info is not None else "")
    if url:
        lines.append(f"购买/获取插件包：{url}")
    if contact:
        lines.append(f"联系方式：{contact}")
    return "\n".join(lines)
