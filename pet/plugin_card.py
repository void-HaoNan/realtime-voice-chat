# -*- coding: utf-8 -*-
"""插件卡片（设置 → 插件页）：概览 + 功能开关 + 折叠的声明式设置区。"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .settings_widgets import (
    BrowserSpinBox,
    ModernSelect,
    SettingRow,
    ToggleSwitch,
)

log = logging.getLogger(__name__)

_FIELD_TYPES = ("bool", "choice", "text", "int", "action")
_DEFAULT_INT_MAX = 1_000_000_000
_STATE_LABELS = {
    "running": "运行中",
    "starting": "启动中",
    "stopped": "已停止",
    "disabled": "未启用",
    "fault": "故障",
    "invalid": "无效",
    "incompatible": "不兼容",
}


def format_plugin_state(status: dict) -> str:
    state = str(status.get("state") or "").strip()
    enabled = bool(status.get("enabled"))
    if state == "stopped" and enabled:
        label = "已启用（未运行）"
    else:
        label = _STATE_LABELS.get(state, state or "未知")
    text = f"状态：{label}"
    error = str(status.get("error") or "").strip()
    if error:
        text += f"（{error}）"
    return text


def format_plugin_diagnostics(status: dict, limit: int = 3) -> str:
    diagnostics = status.get("diagnostics")
    if not isinstance(diagnostics, list):
        diagnostics = []
    entries: list[str] = []
    for item in diagnostics[-max(1, int(limit)):]:
        if isinstance(item, dict):
            code = str(item.get("code") or "").strip()
            message = str(item.get("message") or "").strip()
            value = f"{code}：{message}" if code and message else (message or code)
        else:
            value = str(item or "").strip()
        if value:
            entries.append(value)
    return "诊断：" + ("；".join(entries) if entries else "无")


def _trial_fields(trial) -> tuple[str, str]:
    if trial is None:
        return "", ""
    if isinstance(trial, dict):
        return str(trial.get("state") or ""), str(trial.get("message") or "")
    return str(getattr(trial, "state", "") or ""), str(getattr(trial, "message", "") or "")


def format_plugin_license(status: dict, trial=None, runtime_status=None) -> str:
    license_doc = status.get("license") if isinstance(status.get("license"), dict) else {}
    name = str(license_doc.get("name") or license_doc.get("type") or "未声明").strip()
    parts = [f"许可：{name}"]
    trial_days = license_doc.get("trial_days")
    if trial_days is not None:
        parts.append(f"{trial_days} 天试用")
    edition = str(license_doc.get("edition") or "").strip()
    if edition:
        parts.append(edition)
    runtime_license = None
    if isinstance(runtime_status, dict) and isinstance(runtime_status.get("license"), dict):
        runtime_license = runtime_status["license"]
    head = " · ".join(parts)
    if isinstance(runtime_license, dict):
        runtime_message = str(
            runtime_license.get("message") or runtime_license.get("state") or ""
        ).strip()
        return f"{head}；当前：{runtime_message}" if runtime_message else head
    state_text, message = _trial_fields(trial)
    detail = message or state_text
    return f"{head}；{detail}" if detail else head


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
    label = str(raw.get("label") or "").strip() or key
    hint = str(raw.get("hint") or "").strip()
    field: dict[str, Any] = {
        "key": key,
        "type": field_type,
        "label": label,
        "hint": hint,
        "default": raw.get("default"),
        "button_text": str(raw.get("button_text") or "").strip() or label,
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
    for raw_group in groups:
        if not isinstance(raw_group, Mapping):
            continue
        raw_fields = raw_group.get("fields")
        try:
            raw_fields = list(raw_fields or ())
        except TypeError:
            raw_fields = []
        fields: list[dict[str, Any]] = []
        seen: set[str] = set()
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


def feature_row_key(plugin_id: str, feature_id: str) -> str:
    return f"plugin/{plugin_id}/feature/{feature_id}"


class PluginCard(QFrame):
    """一张卡片 = 一个插件：概览/开关常驻，声明式设置折叠区。"""

    def __init__(self, status: dict, domains: list, *, runtime=None, trial=None,
                 dialog=None, standalone: bool = False, expanded: bool = False,
                 message: str = "", on_toggle_enabled=None, on_toggle_feature=None,
                 on_expand=None, on_action=None, on_field_applied=None, parent=None):
        super().__init__(parent)
        self.status = dict(status or {})
        self.plugin_id = str(self.status.get("id") or "").strip()
        self.domains = list(domains or [])
        self.dialog = dialog
        self.standalone = bool(standalone)
        self._on_toggle_enabled = on_toggle_enabled
        self._on_toggle_feature = on_toggle_feature
        self._on_expand = on_expand
        self._on_action = on_action
        self._on_field_applied = on_field_applied
        self._expanded = bool(expanded)
        self._custom_pages: list[tuple[object, QWidget]] = []
        self._custom_built = False
        self.feature_toggles: dict[str, ToggleSwitch] = {}
        self.rows: dict[str, SettingRow] = {}
        self.has_settings = any(
            callable(getattr(domain, "field_groups", None))
            or callable(getattr(domain, "build_page", None))
            for domain in self.domains
        )
        self._build_ui(runtime, trial, str(message or ""))
        self.set_expanded(self._expanded)

    # ------------------------------------------------------------ 构建

    def _build_ui(self, runtime, trial, message: str) -> None:
        self.setObjectName("settingsCard")
        self.setProperty("pluginId", self.plugin_id)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(10)
        info = QVBoxLayout()
        info.setContentsMargins(0, 0, 0, 0)
        info.setSpacing(3)
        name = str(self.status.get("name") or self.plugin_id).strip()
        version = str(self.status.get("version") or "").strip()
        self.title_label = QLabel(f"{name}  v{version}  ({self.plugin_id})", self)
        self.title_label.setObjectName("pluginTitle")
        self.title_label.setWordWrap(True)
        info.addWidget(self.title_label)
        self.state_label = QLabel(format_plugin_state(self.status), self)
        self.state_label.setObjectName("pluginState")
        self.state_label.setWordWrap(True)
        info.addWidget(self.state_label)
        self.license_label = QLabel(
            format_plugin_license(self.status, trial, runtime), self)
        self.license_label.setObjectName("pluginLicense")
        self.license_label.setWordWrap(True)
        info.addWidget(self.license_label)
        self.purchase_prompt_label = QLabel("", self)
        self.purchase_prompt_label.setObjectName("pluginPurchasePrompt")
        self.purchase_prompt_label.setWordWrap(True)
        runtime_license = runtime.get("license") if isinstance(runtime, dict) else None
        if isinstance(runtime_license, dict) and runtime_license.get("allowed") is False:
            prompt = str(runtime_license.get("purchase_prompt") or "").strip()
            if prompt and runtime_license.get("state") != "not_started":
                self.purchase_prompt_label.setText(prompt)
        self.purchase_prompt_label.setVisible(bool(self.purchase_prompt_label.text()))
        info.addWidget(self.purchase_prompt_label)
        self.diagnostics_label = QLabel(format_plugin_diagnostics(self.status), self)
        self.diagnostics_label.setObjectName("pluginDiagnostics")
        self.diagnostics_label.setWordWrap(True)
        info.addWidget(self.diagnostics_label)
        header.addLayout(info, 1)

        self.enabled_toggle = ToggleSwitch(self)
        self.enabled_toggle.setObjectName(f"pluginEnabled_{self.plugin_id}")
        self.enabled_toggle.setAccessibleName(f"启用插件：{name}")
        self.enabled_toggle.setChecked(bool(self.status.get("enabled")))
        self.enabled_toggle.toggled.connect(self._emit_enabled)
        header.addWidget(self.enabled_toggle, 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(header)

        features = [
            feature for feature in (self.status.get("features") or [])
            if isinstance(feature, dict) and str(feature.get("id") or "").strip()
        ]
        if features:
            feature_title = QLabel("功能", self)
            feature_title.setObjectName("sectionTitle")
            outer.addWidget(feature_title)
            for index, feature in enumerate(features):
                if index:
                    outer.addWidget(self._separator(self))
                outer.addWidget(self._build_feature_row(feature, self))

        self.settings_toggle = QPushButton("设置", self)
        self.settings_toggle.setObjectName(f"pluginSettingsToggle_{self.plugin_id}")
        self.settings_toggle.setCheckable(True)
        self.settings_toggle.setAutoDefault(False)
        self.settings_toggle.setDefault(False)
        self.settings_toggle.toggled.connect(self._handle_settings_toggled)
        self.settings_toggle.setVisible(self.has_settings)
        outer.addWidget(self.settings_toggle, 0, Qt.AlignmentFlag.AlignLeft)
        self.settings_hint = QLabel(
            "当前没有可用的插件设置；启用插件及其功能后显示。", self)
        self.settings_hint.setObjectName(f"pluginSettingsHint_{self.plugin_id}")
        self.settings_hint.setWordWrap(True)
        self.settings_hint.setVisible(not self.has_settings)
        outer.addWidget(self.settings_hint)

        self.message_label = QLabel("", self)
        self.message_label.setObjectName(f"pluginActionMessage_{self.plugin_id}")
        self.message_label.setWordWrap(True)
        self.message_label.setVisible(False)
        outer.addWidget(self.message_label)

        self.settings_body = QWidget(self)
        self.settings_body.setObjectName(f"pluginSettingsBody_{self.plugin_id}")
        body_layout = QVBoxLayout(self.settings_body)
        body_layout.setContentsMargins(0, 4, 0, 0)
        body_layout.setSpacing(8)
        self._build_body(body_layout)
        outer.addWidget(self.settings_body)
        if message:
            self.show_message(message)

    def _separator(self, parent: QWidget) -> QFrame:
        line = QFrame(parent)
        line.setObjectName("cardSeparator")
        line.setFixedHeight(1)
        return line

    def _build_feature_row(self, feature: dict, parent: QWidget) -> SettingRow:
        feature_id = str(feature.get("id") or "").strip()
        name = str(feature.get("name") or feature_id).strip()
        desc = str(feature.get("desc") or "").strip()
        toggle = ToggleSwitch(parent)
        toggle.setObjectName(f"pluginFeature_{self.plugin_id}_{feature_id}")
        toggle.setAccessibleName(name)
        toggle.setChecked(bool(feature.get("enabled")))
        toggle.toggled.connect(
            lambda checked, fid=feature_id: self._emit_feature(fid, bool(checked)))
        rkey = feature_row_key(self.plugin_id, feature_id)
        row = SettingRow(rkey, name, desc, toggle, parent)
        row._reveal_fold = self.expand
        self.rows[rkey] = row
        self.feature_toggles[feature_id] = toggle
        return row

    def _build_body(self, layout: QVBoxLayout) -> None:
        rendered_any = False
        for domain_index, domain in enumerate(self.domains):
            groups_getter = getattr(domain, "field_groups", None)
            builder = getattr(domain, "build_page", None)
            if callable(groups_getter):
                rendered_any = True
                try:
                    raw_groups = groups_getter()
                except Exception as exc:
                    log.exception("读取插件设置分组失败：%s", getattr(domain, "id", ""))
                    self._add_body_message(layout, f"读取插件设置失败：{exc}")
                    continue
                groups = normalize_field_groups(raw_groups)
                if not groups:
                    self._add_body_message(layout, "此插件没有可配置的设置项。")
                    continue
                values = self._read_domain_values(domain)
                statuses = self._read_action_status(domain)
                for group in groups:
                    if group["title"]:
                        title = QLabel(group["title"], self.settings_body)
                        title.setObjectName("sectionTitle")
                        title.setWordWrap(True)
                        layout.addWidget(title)
                    for field_index, field in enumerate(group["fields"]):
                        if field_index:
                            layout.addWidget(self._separator(self.settings_body))
                        row = self._build_field_row(
                            domain_index, domain, field, values, statuses,
                            self.settings_body,
                        )
                        layout.addWidget(row)
                    rendered_any = True
            elif callable(builder):
                rendered_any = True
                placeholder = QWidget(self.settings_body)
                placeholder_layout = QVBoxLayout(placeholder)
                placeholder_layout.setContentsMargins(0, 0, 0, 0)
                placeholder_layout.setSpacing(4)
                layout.addWidget(placeholder)
                self._custom_pages.append((domain, placeholder))
        if not rendered_any:
            self._add_body_message(layout, "此插件没有可配置的设置项。")

    def _add_body_message(self, layout: QVBoxLayout, text: str) -> None:
        label = QLabel(text, self.settings_body)
        label.setObjectName("settingHint")
        label.setWordWrap(True)
        layout.addWidget(label)

    def _read_domain_values(self, domain) -> dict[str, Any]:
        getter = getattr(domain, "values", None)
        if not callable(getter):
            return {}
        try:
            values = getter()
        except Exception as exc:
            log.exception("读取插件设置值失败：%s", getattr(domain, "id", ""))
            self.show_message(f"读取插件设置失败：{exc}")
            return {}
        return dict(values) if isinstance(values, Mapping) else {}

    def _read_action_status(self, domain) -> dict[str, str]:
        getter = getattr(domain, "action_status", None)
        if not callable(getter):
            return {}
        try:
            raw = getter()
        except Exception:
            log.debug("读取插件动作状态失败", exc_info=True)
            return {}
        if not isinstance(raw, Mapping):
            return {}
        return {str(key): str(value) for key, value in raw.items() if value is not None}

    def _build_field_row(self, domain_index: int, domain, field: dict,
                         values: dict, statuses: dict, parent: QWidget) -> SettingRow:
        field_type = field["type"]
        key = field["key"]
        rkey = row_key(self.plugin_id, domain_index, key)
        initial = values.get(key, field.get("default"))
        if field_type == "bool":
            control = ToggleSwitch(parent)
            control.setChecked(bool(initial))
            state = {"value": bool(initial), "reverting": False}
            control.toggled.connect(
                lambda checked, c=control, k=key, d=domain, rk=rkey, st=state:
                self._commit_field(
                    k, bool(checked), d, rk, st,
                    lambda value: c.setChecked(bool(value)),
                )
            )
        elif field_type == "choice":
            control = ModernSelect(parent)
            for value, text in field["choices"]:
                control.addItem(text, value)
            index = control.findData(initial)
            control.setCurrentIndex(index if index >= 0 else 0)
            state = {"value": control.currentData(), "reverting": False}
            control.currentIndexChanged.connect(
                lambda _index, c=control, k=key, d=domain, rk=rkey, st=state:
                self._commit_field(
                    k, c.currentData(), d, rk, st,
                    lambda value: self._revert_select(c, value),
                )
            )
        elif field_type == "text":
            control = QLineEdit(parent)
            control.setText("" if initial is None else str(initial))
            control.setClearButtonEnabled(True)
            state = {"value": control.text(), "reverting": False}
            control.editingFinished.connect(
                lambda c=control, k=key, d=domain, rk=rkey, st=state:
                self._commit_field(
                    k, c.text(), d, rk, st,
                    lambda value: c.setText(str(value or "")),
                )
            )
        elif field_type == "int":
            control = BrowserSpinBox(parent)
            control.setRange(int(field["min"]), int(field["max"]))
            suffix = str(field.get("suffix") or "")
            if suffix:
                control.setSuffix(suffix)
            try:
                number = int(initial)
            except (TypeError, ValueError):
                number = int(field["min"])
            number = max(int(field["min"]), min(int(field["max"]), number))
            control.setValue(number)
            state = {"value": int(control.value()), "reverting": False}
            control.valueChanged.connect(
                lambda new_value, c=control, k=key, d=domain, rk=rkey, st=state:
                self._commit_field(
                    k, int(new_value), d, rk, st,
                    lambda value: c.setValue(int(value)),
                )
            )
        else:
            control, state = self._build_action_control(domain, field, statuses, parent)
        row = SettingRow(
            rkey, field["label"], field["hint"], control, parent,
            stacked=(field_type == "action"),
        )
        row._reveal_fold = self.expand
        self.rows[rkey] = row
        return row

    def _build_action_control(self, domain, field: dict, statuses: dict,
                              parent: QWidget) -> tuple[QWidget, dict]:
        holder = QWidget(parent)
        layout = QHBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        button = QPushButton(field["button_text"], holder)
        button.setObjectName(f"pluginActionButton_{self.plugin_id}_{field['key']}")
        button.setAutoDefault(False)
        button.setDefault(False)
        status = QLabel(str(statuses.get(field["key"], "")), holder)
        status.setObjectName(f"pluginActionStatus_{self.plugin_id}_{field['key']}")
        status.setWordWrap(True)
        layout.addWidget(button, 0)
        layout.addWidget(status, 1)
        if callable(getattr(domain, "run_action", None)):
            button.clicked.connect(
                lambda _checked=False, d=domain, k=field["key"]:
                self._trigger_action(d, k)
            )
        else:
            button.setEnabled(False)
            button.setToolTip("该插件未提供操作实现")
        return holder, {"value": None, "reverting": False}

    @staticmethod
    def _revert_select(control: ModernSelect, value) -> None:
        if control.findData(value) >= 0:
            control.setCurrentData(value)
            return
        control.blockSignals(True)
        try:
            control.setCurrentIndex(0)
        finally:
            control.blockSignals(False)

    # ------------------------------------------------------------ 写盘

    def _commit_field(self, field_key: str, new_value, domain, rkey: str,
                      state: dict, revert_fn) -> bool:
        if state["reverting"]:
            return False
        if new_value == state["value"]:
            return False
        apply_fn = getattr(domain, "apply", None)
        ok = True
        message = ""
        if not callable(apply_fn):
            ok = False
            message = "插件未提供保存实现"
        else:
            try:
                result = apply_fn({field_key: new_value})
                if isinstance(result, Mapping) and result.get("ok") is False:
                    ok = False
                    message = str(result.get("message") or "保存失败")
            except Exception as exc:
                log.exception("写入插件设置失败：%s/%s", self.plugin_id, field_key)
                ok = False
                message = f"{type(exc).__name__}: {exc}"
        if ok:
            state["value"] = new_value
            self.show_message("")
            callback = self._on_field_applied
            if callable(callback):
                try:
                    callback(self.plugin_id, rkey)
                except Exception:
                    log.debug("插件字段写回回调失败", exc_info=True)
            return True
        state["reverting"] = True
        try:
            revert_fn(state["value"])
        except Exception:
            log.debug("回滚插件字段控件失败", exc_info=True)
        finally:
            state["reverting"] = False
        self.show_message(f"保存失败：{message}")
        return False

    # ------------------------------------------------------------ 交互/状态

    def _emit_enabled(self, checked: bool) -> None:
        callback = self._on_toggle_enabled
        if callable(callback):
            callback(self.plugin_id, bool(checked))

    def _emit_feature(self, feature_id: str, checked: bool) -> None:
        callback = self._on_toggle_feature
        if callable(callback):
            callback(self.plugin_id, feature_id, bool(checked))

    def _trigger_action(self, domain, key: str) -> None:
        callback = self._on_action
        if callable(callback):
            callback(self.plugin_id, domain, key)

    def _handle_settings_toggled(self, checked: bool) -> None:
        self.set_expanded(bool(checked))
        callback = self._on_expand
        if callable(callback):
            callback(self.plugin_id, bool(checked))

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        self.settings_toggle.blockSignals(True)
        try:
            self.settings_toggle.setChecked(self._expanded)
        finally:
            self.settings_toggle.blockSignals(False)
        self.settings_toggle.setText("收起设置" if self._expanded else "设置")
        self.settings_toggle.setAccessibleName(
            "收起插件设置" if self._expanded else "展开插件设置")
        self.settings_body.setVisible(self._expanded and self.has_settings)
        if self._expanded and self.has_settings:
            self._ensure_custom_pages_built()

    def expand(self) -> None:
        if not self.has_settings:
            return
        if not self._expanded:
            self.settings_toggle.setChecked(True)

    def show_message(self, text: str) -> None:
        clean = str(text or "")
        self.message_label.setText(clean)
        self.message_label.setVisible(bool(clean))

    def _ensure_custom_pages_built(self) -> None:
        if self._custom_built or not self._custom_pages:
            return
        self._custom_built = True
        for domain, host_widget in self._custom_pages:
            layout = host_widget.layout()
            builder = getattr(domain, "build_page", None)
            try:
                try:
                    content = builder(self.dialog)
                except TypeError:
                    content = builder()
            except Exception as exc:
                log.exception("构建插件设置页失败：%s", getattr(domain, "id", ""))
                label = QLabel(f"构建插件设置页失败：{exc}", host_widget)
                label.setObjectName("settingHint")
                label.setWordWrap(True)
                layout.addWidget(label)
                continue
            if not isinstance(content, QWidget):
                title = str(
                    getattr(domain, "title", "") or getattr(domain, "id", "") or "插件设置")
                placeholder = QLabel(title, host_widget)
                placeholder.setWordWrap(True)
                layout.addWidget(placeholder)
                continue
            layout.addWidget(content)
