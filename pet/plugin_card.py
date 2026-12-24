# -*- coding: utf-8 -*-
"""插件卡片（设置 → 插件页）：紧凑图标卡片、许可视图、图标加载与字段 schema 归一。"""
from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .settings_widgets import ToggleSwitch
from .speech_bubble import FlowLayout

log = logging.getLogger(__name__)

_FIELD_TYPES = ("bool", "choice", "text", "int", "action")
_DEFAULT_INT_MAX = 1_000_000_000
_ICON_SIZE = 48
_FALLBACK_COLORS = ("#2563eb", "#0ea5e9", "#10b981", "#8b5cf6", "#f59e0b", "#ef4444")


def format_duration(seconds: Any) -> str:
    try:
        total = max(0, int(round(float(seconds or 0))))
    except (TypeError, ValueError):
        total = 0
    if total < 60:
        return f"{total} 秒"
    if total < 3600:
        return f"{total // 60} 分钟"
    if total % 86400 == 0:
        return f"{total // 86400} 天"
    if total < 86400:
        hours = total // 3600
        minutes = (total % 3600) // 60
        return f"{hours} 小时" + (f" {minutes} 分" if minutes else "")
    days = total // 86400
    hours = (total % 86400) // 3600
    return f"{days} 天" + (f" {hours} 小时" if hours else "")


def format_remaining(seconds: Any) -> str:
    try:
        total = max(0, int(float(seconds or 0)))
    except (TypeError, ValueError):
        total = 0
    if total < 3600:
        minutes, secs = divmod(total, 60)
        return f"{minutes:02d}:{secs:02d}"
    if total < 86400:
        hours, rem = divmod(total, 3600)
        return f"{hours} 小时 {rem // 60} 分"
    days, rem = divmod(total, 86400)
    return f"{days} 天 {rem // 3600} 小时"


def license_view(manifest_license: Any, runtime_status: Any) -> dict[str, Any] | None:
    lic = runtime_status.get("license") if isinstance(runtime_status, Mapping) else None
    if not isinstance(lic, Mapping) or not lic:
        return None
    manifest = manifest_license if isinstance(manifest_license, Mapping) else {}
    state = str(lic.get("state") or "").strip()
    raw_seconds = lic.get("trial_seconds")
    if raw_seconds is None:
        raw_seconds = manifest.get("trial_seconds")
    try:
        if raw_seconds is not None:
            trial_seconds = max(0, int(raw_seconds))
        else:
            trial_seconds = max(0, int(lic.get("trial_days") or manifest.get("trial_days") or 0)) * 86400
    except (TypeError, ValueError):
        trial_seconds = 0
    try:
        remaining_seconds = float(lic.get("remaining_seconds") or 0.0)
    except (TypeError, ValueError):
        remaining_seconds = 0.0
    if state == "trial" and remaining_seconds <= 0:
        try:
            ends = float(lic.get("trial_ends_at") or 0.0)
        except (TypeError, ValueError):
            ends = 0.0
        if ends > 0:
            remaining_seconds = max(0.0, ends - time.time())
    purchase_prompt = str(lic.get("purchase_prompt") or "").strip()
    contact = str(lic.get("contact") or "").strip()
    edition = str(lic.get("edition") or manifest.get("edition") or "buyout").strip()
    includes_updates = str(lic.get("includes_updates") or manifest.get("includes_updates") or "all").strip()
    license_id = str(lic.get("license_id") or "").strip()
    view: dict[str, Any] = {
        "state": state, "allowed": bool(lic.get("allowed")),
        "trial_seconds": trial_seconds, "remaining_seconds": remaining_seconds,
        "message": str(lic.get("message") or "").strip(),
        "purchase_prompt": purchase_prompt, "contact": contact,
        "edition": edition, "includes_updates": includes_updates,
        "license_id": license_id, "badge": state or "未知", "tone": "muted",
        "detail": "", "can_start_trial": False, "can_activate": False,
    }
    if state == "not_started":
        view.update(badge="未开始试用", tone="muted",
                    detail=f"可免费试用 {format_duration(trial_seconds)}",
                    can_start_trial=True, can_activate=True)
    elif state == "trial":
        remaining_label = format_remaining(remaining_seconds)
        view.update(badge=f"试用中 · {remaining_label}", tone="ok",
                    detail=f"试用中 · 剩余 {remaining_label}（{format_duration(trial_seconds)} 全功能试用）",
                    can_activate=True)
    elif state == "expired":
        parts = [purchase_prompt or "免费试用已到期，付费功能已暂停。"]
        if contact:
            parts.append(contact)
        view.update(badge="试用已到期", tone="error",
                    detail="\n".join(parts), can_activate=True)
    elif state == "licensed":
        detail = f"已激活 · {edition or 'buyout'}（{includes_updates or 'all'} 更新）"
        if license_id:
            detail += f"\n授权编号：{license_id}"
        view.update(badge="已激活 · 买断版", tone="ok", detail=detail)
    else:
        view["detail"] = str(lic.get("message") or "")
    return view


def _fallback_icon(name: str, plugin_id: str) -> QPixmap:
    size = _ICON_SIZE * 2
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        seed = sum(ord(ch) for ch in (plugin_id or name or "p"))
        color = QColor(_FALLBACK_COLORS[seed % len(_FALLBACK_COLORS)])
        path = QPainterPath()
        path.addRoundedRect(0.0, 0.0, float(size), float(size), size * 0.22, size * 0.22)
        painter.fillPath(path, color)
        text = (name or plugin_id or "P").strip()[:1].upper() or "P"
        font = QFont()
        font.setPixelSize(int(size * 0.48))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, text)
    finally:
        painter.end()
    return pixmap.scaled(_ICON_SIZE, _ICON_SIZE, Qt.AspectRatioMode.KeepAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)


def load_plugin_icon(plugin_dir: Any, icon_rel: Any, name: str, plugin_id: str = "") -> QPixmap:
    rel = str(icon_rel or "").strip()
    root = str(plugin_dir or "").strip()
    if rel and root:
        try:
            root_path = Path(root).resolve()
            candidate = (root_path / rel).resolve()
            if candidate.is_relative_to(root_path) and candidate.is_file():
                pixmap = QPixmap(str(candidate))
                if not pixmap.isNull():
                    scaled = pixmap.scaled(
                        _ICON_SIZE, _ICON_SIZE, Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation)
                    if not scaled.isNull():
                        return scaled
        except (OSError, ValueError, RuntimeError):
            log.debug("加载插件图标失败：%s/%s", root, rel, exc_info=True)
    return _fallback_icon(name, plugin_id)


def _as_choices(raw: Any) -> list[tuple[Any, str]]:
    if raw is None:
        return []
    if isinstance(raw, Mapping):
        return [(value, str(label)) for value, label in raw.items()]
    try:
        items = list(raw)
    except TypeError:
        return []
    pairs: list[tuple[Any, str]] = []
    for item in items:
        if isinstance(item, str):
            pairs.append((item, item))
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            pairs.append((item[0], str(item[1])))
        elif isinstance(item, Mapping) and "value" in item:
            pairs.append((item["value"], str(item.get("label") or item["value"])))
    return pairs


def _normalize_field(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    key = str(raw.get("key") or "").strip()
    if not key:
        log.debug("插件设置字段缺少 key，已跳过：%r", raw)
        return None
    field_type = str(raw.get("type") or "").strip().lower()
    if field_type not in _FIELD_TYPES:
        log.debug("插件设置字段类型未知，已跳过：%s/%s", key, field_type)
        return None
    field: dict[str, Any] = {
        "key": key,
        "type": field_type,
        "label": str(raw.get("label") or "").strip() or key,
        "hint": str(raw.get("hint") or "").strip(),
        "default": raw.get("default"),
        "button_text": str(raw.get("button_text") or "").strip() or (str(raw.get("label") or "").strip() or key),
    }
    if field_type == "choice":
        choices = _as_choices(raw.get("choices"))
        if not choices:
            log.debug("插件设置 choice 字段没有选项，已跳过：%s", key)
            return None
        field["choices"] = choices
    elif field_type == "int":
        try:
            low = int(raw.get("min", 0))
            high = int(raw.get("max", _DEFAULT_INT_MAX))
        except (TypeError, ValueError):
            low, high = 0, _DEFAULT_INT_MAX
        if low > high:
            low, high = 0, _DEFAULT_INT_MAX
        field["min"] = low
        field["max"] = high
        field["suffix"] = str(raw.get("suffix") or "")
    return field


def normalize_field_groups(raw_groups: Any) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    if raw_groups is None:
        return result
    try:
        groups = list(raw_groups)
    except TypeError:
        return result
    seen: set[str] = set()
    for raw_group in groups:
        if not isinstance(raw_group, Mapping):
            continue
        try:
            raw_fields = list(raw_group.get("fields") or ())
        except TypeError:
            raw_fields = []
        fields: list[dict[str, Any]] = []
        for raw_field in raw_fields:
            field = _normalize_field(raw_field)
            if field is None:
                continue
            if field["key"] in seen:
                log.debug("插件设置字段 key 重复，已跳过：%s", field["key"])
                continue
            seen.add(field["key"])
            fields.append(field)
        if not fields:
            continue
        result.append({
            "id": str(raw_group.get("id") or "").strip(),
            "title": str(raw_group.get("title") or "").strip(),
            "fields": fields,
        })
    return result


def row_key(plugin_id: str, domain_index: int, field_key: str) -> str:
    return f"plugin/{plugin_id}/{int(domain_index)}/{field_key}"


def plugin_state_badge(status: dict) -> tuple[str, str]:
    state = str(status.get("state") or "").strip()
    enabled = bool(status.get("enabled"))
    mapping = {
        "running": ("运行中", "ok"),
        "starting": ("启动中", "warn"),
        "stopped": ("已启用未运行" if enabled else "已停止", "warn" if enabled else "muted"),
        "disabled": ("未启用", "muted"),
        "fault": ("故障", "error"),
        "invalid": ("无效", "error"),
        "incompatible": ("不兼容", "error"),
    }
    return mapping.get(state, (state or "未知", "muted"))


def _source_status_mapping(status: Any, runtime: Any) -> dict[str, Any] | None:
    for container in (runtime, status):
        if not isinstance(container, Mapping):
            continue
        for key in ("source", "last_source_status"):
            value = container.get(key)
            if isinstance(value, Mapping) and value:
                merged = dict(value)
                detail = merged.get("detail")
                if isinstance(detail, Mapping):
                    for field in ("state", "connected", "error", "hint", "room",
                                  "platform", "reconnects"):
                        if field not in merged and detail.get(field) is not None:
                            merged[field] = detail.get(field)
                return merged
    return None


def source_status_view(status: Any, runtime: Any = None) -> dict[str, Any] | None:
    """把插件运行时 source 状态归一成卡片/弹窗的一行摘要（无状态返回 None）。"""
    source = _source_status_mapping(status, runtime)
    if not source:
        return None
    raw_state = source.get("state")
    if isinstance(raw_state, Mapping):
        nested = dict(raw_state)
        raw_state = nested.get("state") or nested.get("status") or ""
        for field in ("connected", "error", "hint", "room", "platform", "reconnects"):
            if source.get(field) is None and nested.get(field) is not None:
                source[field] = nested.get(field)
    state = str(raw_state or "").strip().lower()
    if not state:
        return None
    platform = str(source.get("platform") or "").strip().lower()
    platform_label = {"bili": "B站", "douyin": "抖音"}.get(platform, platform)
    room = str(source.get("room") or source.get("room_id") or "").strip()
    location = " ".join(part for part in (platform_label, f"房间 {room}" if room else "") if part)
    connected = bool(source.get("connected"))
    if connected is False and state == "running":
        connected = False
    error = str(source.get("error") or source.get("message") or "").strip()
    hint = str(source.get("hint") or "").strip()
    try:
        reconnects = int(source.get("reconnects") or 0)
    except (TypeError, ValueError):
        reconnects = 0

    if state in ("running", "connected") and connected:
        text = "直播连接：已连接"
        if location:
            text += f"（{location}）"
        return {"state": state, "tone": "ok", "text": text,
                "connected": True, "error": error, "hint": hint,
                "platform": platform, "room": room, "reconnects": reconnects}
    if state in ("connecting", "starting"):
        text = "直播连接：连接中…"
        if location:
            text += f"（{location}）"
        return {"state": state, "tone": "warn", "text": text,
                "connected": False, "error": error, "hint": hint,
                "platform": platform, "room": room, "reconnects": reconnects}
    if state == "reconnecting":
        suffix = f"（第 {reconnects} 次）" if reconnects > 0 else "…"
        text = f"直播连接：重连中{suffix}"
        if error:
            text += f" · {error}"
        return {"state": state, "tone": "warn", "text": text,
                "connected": False, "error": error, "hint": hint,
                "platform": platform, "room": room, "reconnects": reconnects}
    if state in ("error", "service_not_running", "failed", "license_expired"):
        reason = error or ("免费试用已到期，付费功能已关闭" if state == "license_expired" else "连接失败")
        text = f"直播连接：错误：{reason}"
        if hint and hint not in reason:
            text += f"（{hint}）"
        return {"state": state, "tone": "error", "text": text,
                "connected": False, "error": error, "hint": hint,
                "platform": platform, "room": room, "reconnects": reconnects}
    if state in ("disabled", "stopped", "manual_stopped", "inactive", "off"):
        if state == "inactive":
            return None
        reason = error
        text = "直播连接：未连接" + (f" · {reason}" if reason else "")
        return {"state": state, "tone": "muted", "text": text,
                "connected": False, "error": error, "hint": hint,
                "platform": platform, "room": room, "reconnects": reconnects}
    text = f"直播连接：{state}" + (f" · {error}" if error else "")
    return {"state": state, "tone": "muted" if not error else "warn",
            "text": text, "connected": connected, "error": error, "hint": hint,
            "platform": platform, "room": room, "reconnects": reconnects}


def plugin_state_tooltip(status: dict) -> str:
    text, _tone = plugin_state_badge(status)
    error = str(status.get("error") or "").strip()
    return f"{text}：{error}" if error else text



class _FlowHost(QWidget):
    """流式布局容器：宽窗按单行自然宽度，窄窗收缩到最宽子项并折行。

    ``FlowLayout.sizeHint()`` 返回最宽子项（只保证折行下界）；放进 ``QHBoxLayout``
    的按钮区需要单行总宽才能靠右排成一行，所以这里把 ``sizeHint()`` 还原为单行
    总宽，``minimumSizeHint()`` 留给折行下界，并让 ``heightForWidth`` 透传给布局。
    """

    def __init__(self, parent=None, *, h_spacing: int = 6, v_spacing: int = 4,
                 expanding: bool = True):
        super().__init__(parent)
        self._h_spacing = h_spacing
        self.flow = FlowLayout(self, h_spacing=h_spacing, v_spacing=v_spacing)
        horizontal = (QSizePolicy.Policy.Expanding if expanding
                      else QSizePolicy.Policy.Preferred)
        policy = QSizePolicy(horizontal, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def add(self, widget) -> None:
        self.flow.addWidget(widget)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        items = [self.flow.itemAt(i) for i in range(self.flow.count())]
        items = [item for item in items if item is not None]
        if not items:
            return super().sizeHint()
        width = sum(item.sizeHint().width() for item in items)
        width += self._h_spacing * max(0, len(items) - 1)
        height = max(item.sizeHint().height() for item in items)
        return QSize(width, height)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return self.flow.minimumSize()

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt API
        return self.flow.heightForWidth(width)


class PluginCard(QFrame):
    """一张插件一张紧凑概览卡（图标 + 概览徽标 + 开关 + 明显动作）。"""

    def __init__(self, status: dict, *, runtime=None, manifest_license=None,
                 update_item=None, on_toggle_enabled=None, on_toggle_feature=None,
                 on_open_settings=None, on_start_trial=None, on_activate=None,
                 on_update=None, parent=None):
        super().__init__(parent)
        self.status = dict(status or {})
        self.plugin_id = str(self.status.get("id") or "").strip()
        self.runtime = runtime if isinstance(runtime, dict) else None
        self.manifest_license = manifest_license if isinstance(manifest_license, Mapping) else None
        self._on_toggle_enabled = on_toggle_enabled
        self._on_toggle_feature = on_toggle_feature
        self._on_open_settings = on_open_settings
        self._on_start_trial = on_start_trial
        self._on_activate = on_activate
        self._on_update = on_update
        self._update_item = dict(update_item) if isinstance(update_item, Mapping) else None
        self._license = license_view(self.manifest_license, self.runtime)
        self._license_t0 = time.monotonic()
        self._license_expired_local = False
        self.enabled_toggle = None
        self.feature_toggles: dict[str, ToggleSwitch] = {}
        self.settings_button = None
        self.trial_button = None
        self.activate_button = None
        self.update_button = None
        self.license_badge = None
        self.license_hint_label = None
        self.update_badge = None
        self.signature_badge = None
        self.state_badge = None
        self.diagnostics_label = None
        self.label = None
        self.hint_label = None
        self.description_label = None
        self.source_status_label = None
        self._source_view = source_status_view(self.status, self.runtime)
        self._build_ui()
        self.update_source_status(self.runtime)

    def _badge(self, text: str, tone: str, object_name: str, tooltip: str = "") -> QLabel:
        label = QLabel(text, self)
        label.setObjectName(object_name)
        label.setProperty("badge", True)
        label.setProperty("tone", tone)
        if tooltip:
            label.setToolTip(tooltip)
        return label

    @staticmethod
    def _state_badge(status: dict) -> tuple[str, str]:
        return plugin_state_badge(status)

    def _build_ui(self) -> None:
        self.setObjectName("pluginCard")
        self.setProperty("pluginId", self.plugin_id)
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(14, 12, 14, 12)
        root_layout.setSpacing(8)
        outer = QHBoxLayout()
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(12)
        root_layout.addLayout(outer, 0)

        name = str(self.status.get("name") or self.plugin_id).strip()
        icon = QLabel(self)
        icon.setObjectName(f"pluginIcon_{self.plugin_id}")
        icon.setFixedSize(_ICON_SIZE, _ICON_SIZE)
        icon.setPixmap(load_plugin_icon(
            self.status.get("plugin_dir"), self.status.get("icon"), name, self.plugin_id))
        outer.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)

        main = QVBoxLayout()
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(4)
        head_host = _FlowHost(self, h_spacing=6, v_spacing=4)
        self.label = QLabel(name, head_host)
        self.label.setObjectName("pluginName")
        head_host.add(self.label)
        version = str(self.status.get("version") or "").strip()
        if version:
            version_label = QLabel(f"v{version}", head_host)
            version_label.setObjectName("pluginVersion")
            head_host.add(version_label)
        signed = bool(self.status.get("signature_verified"))
        self.signature_badge = self._badge(
            "已验签" if signed else "未验签", "ok" if signed else "warn",
            f"pluginSignatureBadge_{self.plugin_id}",
            "插件包已通过 Ed25519 签名与内容完整性校验" if signed else "插件包未通过签名校验",
        )
        head_host.add(self.signature_badge)
        state_text, state_tone = self._state_badge(self.status)
        error = str(self.status.get("error") or "").strip()
        self.state_badge = self._badge(
            state_text, state_tone, f"pluginStateBadge_{self.plugin_id}",
            plugin_state_tooltip(self.status))
        head_host.add(self.state_badge)
        if self._license is not None:
            self.license_badge = self._badge(
                self._license["badge"], self._license["tone"], f"pluginLicenseBadge_{self.plugin_id}")
            head_host.add(self.license_badge)
        if self._update_item is not None:
            latest = str(self._update_item.get("latest_version") or "").strip()
            self.update_badge = self._badge(
                f"有新版本 v{latest}" if latest else "有新版本", "warn",
                f"pluginUpdateBadge_{self.plugin_id}")
            head_host.add(self.update_badge)
        main.addWidget(head_host)

        features = [
            feature for feature in (self.status.get("features") or [])
            if isinstance(feature, dict) and str(feature.get("id") or "").strip()
        ]
        description = str(self.status.get("description") or "").strip()
        if not description and features:
            description = str(features[0].get("desc") or "").strip()
        if description:
            self.description_label = QLabel(description, self)
            self.description_label.setObjectName(f"pluginDescription_{self.plugin_id}")
            self.description_label.setProperty("hintStyle", True)
            self.description_label.setWordWrap(True)
            self.description_label.setToolTip(description)
            main.addWidget(self.description_label)
        self.source_status_label = QLabel("", self)
        self.source_status_label.setObjectName(f"pluginSourceStatus_{self.plugin_id}")
        self.source_status_label.setWordWrap(True)
        self.source_status_label.setProperty("hintStyle", True)
        self.source_status_label.hide()
        main.addWidget(self.source_status_label)
        if self._license is not None and not any(
            callable(cb) for cb in (self._on_start_trial, self._on_activate)
        ):
            state = str(self._license.get("state") or "")
            hint_text = ""
            if state == "not_started":
                hint_text = "启用插件功能后可开始试用并配置设置。"
            elif state == "expired":
                hint_text = "启用插件功能后可激活并配置设置。"
            if hint_text:
                self.license_hint_label = QLabel(hint_text, self)
                self.license_hint_label.setObjectName(f"pluginLicenseHint_{self.plugin_id}")
                self.license_hint_label.setProperty("hintStyle", True)
                self.license_hint_label.setWordWrap(True)
                main.addWidget(self.license_hint_label)
        search_text = " ".join([
            description, self.plugin_id,
            " ".join(str(f.get("name") or f.get("id") or "") for f in features),
            "已验签" if signed else "未验签",
        ]).strip()
        self.hint_label = QLabel(search_text, self)
        self.hint_label.setObjectName(f"pluginSearchHint_{self.plugin_id}")
        self.hint_label.hide()

        diagnostics = self.status.get("diagnostics") if isinstance(self.status.get("diagnostics"), list) else []
        state = str(self.status.get("state") or "").strip()
        if diagnostics or error or state in ("fault", "invalid", "incompatible"):
            parts = []
            for item in diagnostics[-3:]:
                if isinstance(item, Mapping):
                    code = str(item.get("code") or "").strip()
                    message = str(item.get("message") or "").strip()
                    parts.append(f"{code}：{message}" if code and message else (message or code))
                elif item:
                    parts.append(str(item))
            if error:
                parts.append(error)
            diagnostics_text = "；".join(p for p in parts if p)
            if diagnostics_text:
                self.diagnostics_label = QLabel(diagnostics_text, self)
                self.diagnostics_label.setObjectName(f"pluginDiagnostics_{self.plugin_id}")
                self.diagnostics_label.setWordWrap(True)
                main.addWidget(self.diagnostics_label)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addStretch(1)

        actions_host = _FlowHost(self, h_spacing=8, v_spacing=4, expanding=False)
        if self._license is not None:
            if self._license.get("can_start_trial") and callable(self._on_start_trial):
                self.trial_button = QPushButton(
                    f"开始 {format_duration(self._license['trial_seconds'])}试用", actions_host)
                self.trial_button.setObjectName(f"pluginTrialButton_{self.plugin_id}")
                self.trial_button.setAutoDefault(False)
                self.trial_button.clicked.connect(lambda _=False: self._on_start_trial(self.plugin_id))
                actions_host.add(self.trial_button)
            elif (self._license.get("state") == "expired"
                  and self._license.get("can_activate") and callable(self._on_activate)):
                self.activate_button = QPushButton("激活…", actions_host)
                self.activate_button.setObjectName(f"pluginActivateButton_{self.plugin_id}")
                self.activate_button.setAutoDefault(False)
                self.activate_button.clicked.connect(lambda _=False: self._on_activate(self.plugin_id))
                actions_host.add(self.activate_button)
        if self._update_item is not None and callable(self._on_update):
            self.update_button = QPushButton("更新", actions_host)
            self.update_button.setObjectName(f"pluginUpdateButton_{self.plugin_id}")
            self.update_button.setAutoDefault(False)
            self.update_button.clicked.connect(
                lambda _=False: self._on_update(self.plugin_id, dict(self._update_item)))
            actions_host.add(self.update_button)
        self.settings_button = QPushButton("设置", actions_host)
        self.settings_button.setObjectName(f"pluginSettingsButton_{self.plugin_id}")
        self.settings_button.setAutoDefault(False)
        self.settings_button.clicked.connect(lambda _=False: self._emit_open_settings())
        actions_host.add(self.settings_button)
        foot.addWidget(actions_host, 0)
        main.addLayout(foot)
        outer.addLayout(main, 1)

        # 与功能页一致：总开关与插件功能开关全部贴在卡片最右边，右缘对齐。
        self.enabled_toggle = ToggleSwitch(self)
        self.enabled_toggle.setObjectName(f"pluginEnabled_{self.plugin_id}")
        self.enabled_toggle.setAccessibleName(f"启用插件：{name}")
        self.enabled_toggle.setChecked(bool(self.status.get("enabled")))
        self.enabled_toggle.toggled.connect(self._emit_enabled)
        outer.addWidget(
            self.enabled_toggle, 0,
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        for feature in features:
            feature_id = str(feature.get("id") or "").strip()
            widget = QWidget(self)
            row = QHBoxLayout(widget)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            label = QLabel(str(feature.get("name") or feature_id), widget)
            label.setObjectName("settingLabel")
            toggle = ToggleSwitch(widget)
            toggle.setObjectName(f"pluginFeature_{self.plugin_id}_{feature_id}")
            toggle.setAccessibleName(str(feature.get("name") or feature_id))
            toggle.setChecked(bool(feature.get("enabled")))
            toggle.toggled.connect(
                lambda checked, fid=feature_id: self._emit_feature(fid, bool(checked)))
            row.addWidget(label, 1)
            row.addWidget(toggle, 0, Qt.AlignmentFlag.AlignVCenter)
            self.feature_toggles[feature_id] = toggle
            root_layout.addWidget(widget, 0)

    def update_source_status(self, runtime: Any = None) -> bool:
        """刷新直播连接状态行（只改文本不重建卡片，避免闪烁）。"""
        if runtime is not None:
            self.runtime = runtime if isinstance(runtime, dict) else None
        view = source_status_view(self.status, self.runtime)
        label = self.source_status_label
        if label is None:
            return False
        if view is None:
            changed = (not label.isHidden()) or self._source_view is not None
            if not label.isHidden():
                label.hide()
            self._source_view = None
            return changed
        changed = self._source_view != view or label.text() != view["text"]
        self._source_view = view
        if not changed:
            return False
        label.setText(view["text"])
        label.setToolTip("\n".join(part for part in (view["text"], view.get("hint", "")) if part))
        label.setProperty("tone", view["tone"])
        label.show()
        label.style().unpolish(label)
        label.style().polish(label)
        label.update()
        return True

    def _emit_enabled(self, checked: bool) -> None:
        if callable(self._on_toggle_enabled):
            self._on_toggle_enabled(self.plugin_id, bool(checked))

    def _emit_feature(self, feature_id: str, checked: bool) -> None:
        if callable(self._on_toggle_feature):
            self._on_toggle_feature(self.plugin_id, feature_id, bool(checked))

    def _emit_open_settings(self) -> None:
        if callable(self._on_open_settings):
            self._on_open_settings(self.plugin_id)

    def needs_license_tick(self) -> bool:
        return bool(
            self._license is not None
            and self._license.get("state") == "trial"
            and not self._license_expired_local
        )

    def tick_license(self) -> bool:
        if not self.needs_license_tick():
            return False
        remaining = max(
            0.0,
            float(self._license.get("remaining_seconds") or 0.0)
            - (time.monotonic() - self._license_t0),
        )
        if remaining <= 0:
            self._license_expired_local = True
            if self.license_badge is not None:
                self.license_badge.setText("试用已到期")
                self.license_badge.setProperty("tone", "error")
                self.license_badge.style().unpolish(self.license_badge)
                self.license_badge.style().polish(self.license_badge)
                self.license_badge.update()
            return True
        if self.license_badge is not None:
            self.license_badge.setText(f"试用中 · {format_remaining(remaining)}")
        return False
