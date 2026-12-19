# -*- coding: utf-8 -*-
"""Modern settings page for online updates."""

from __future__ import annotations

import logging
import threading

import shiboken6

from PySide6.QtCore import QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from . import __version__, updater
from .settings_about import build_author_section
from .settings_environment import EnvironmentCheckPanel

_DEFAULT_NOTES_TEXT = "检查到新版本后，这里会显示版本说明。"

#: 新增更新设置键（尚未登记进 pet/config.py 的 _initial_data / 归一化）：
#: - ``update_auto_update``：自动更新开关，默认关闭；开启后仅在空闲且无服务运行时执行；
#: - ``update_channel``：仅允许 ``stable``（Q31 A），其它值读取时归一为 stable。
#: 主代理接线时需在 pet/config.py 登记默认值与清洗；未登记前 config.get 缺省按关闭/stable 处理。
AUTO_UPDATE_CONFIG_KEY = "update_auto_update"
UPDATE_CHANNEL_CONFIG_KEY = "update_channel"
STABLE_CHANNEL = updater.STABLE_CHANNEL

_STARTUP_CHECKED = False


def read_auto_update(config) -> bool:
    """读取自动更新开关（缺失/损坏默认 False）。"""
    return updater.auto_update_enabled(config, key=AUTO_UPDATE_CONFIG_KEY)


def write_auto_update(config, enabled: bool) -> bool:
    """写入自动更新开关并保存；config 不可用时返回 False。"""
    if config is None:
        return False
    config.set(AUTO_UPDATE_CONFIG_KEY, bool(enabled))
    save = getattr(config, "save", None)
    return bool(save()) if callable(save) else True


def read_channel(config) -> str:
    """读取更新频道；仅支持 stable，其它值按 stable 处理。"""
    if config is None:
        return STABLE_CHANNEL
    try:
        raw = str(config.get(UPDATE_CHANNEL_CONFIG_KEY, STABLE_CHANNEL) or "").strip().lower()
    except Exception:  # noqa: BLE001 - 配置读取失败按 stable
        raw = STABLE_CHANNEL
    return raw if raw == STABLE_CHANNEL else STABLE_CHANNEL


def write_channel(config, channel: str) -> bool:
    """写入更新频道；非 stable 频道拒绝写入。"""
    if config is None:
        return False
    if str(channel or "").strip().lower() != STABLE_CHANNEL:
        return False
    config.set(UPDATE_CHANNEL_CONFIG_KEY, STABLE_CHANNEL)
    save = getattr(config, "save", None)
    return bool(save()) if callable(save) else True


def build_update_manager(
    config=None,
    *,
    cache_dir=None,
    packs_index=None,
    plugins_dir=None,
    plugin_index=None,
    include_chat: bool = True,
    **kwargs,
) -> updater.UpdateManager:
    """构造三通道更新管理器（应用/服务包/插件）。"""
    if cache_dir is None:
        base = getattr(config, "dir", None) if config is not None else None
        cache_dir = updater.update_cache_dir(base)
    return updater.UpdateManager(
        config=config,
        cache_dir=cache_dir,
        packs_index=packs_index,
        plugins_dir=plugins_dir,
        plugin_index=plugin_index,
        include_chat=include_chat,
        channel=STABLE_CHANNEL,
        **kwargs,
    )


def startup_update_check(
    config=None,
    *,
    timeout: float = 5.0,
    fetcher=None,
) -> dict:
    """每次运行启动时调用一次的新版本检查；返回含 ``should_prompt`` 的结果。"""
    result = updater.startup_check(timeout=timeout, fetcher=fetcher)
    result["should_prompt"] = updater.should_prompt_update(result)
    return result


def run_startup_update_check(
    config=None,
    *,
    timeout: float = 5.0,
    fetcher=None,
    force: bool = False,
) -> dict:
    """带「每次运行只检查一次」进程级守卫的启动检查钩子。"""
    global _STARTUP_CHECKED
    if _STARTUP_CHECKED and not force:
        return {
            "available": False,
            "version": "",
            "current": updater.APP_VERSION,
            "message": "",
            "release": None,
            "error": "",
            "should_prompt": False,
            "skipped_once": True,
        }
    _STARTUP_CHECKED = True
    result = startup_update_check(config, timeout=timeout, fetcher=fetcher)
    result["skipped_once"] = False
    return result


def reset_startup_check_for_tests() -> None:
    global _STARTUP_CHECKED
    _STARTUP_CHECKED = False


def auto_update_tick(
    config=None,
    *,
    idle: bool,
    service_running: bool,
    cache_dir=None,
    **kwargs,
) -> dict:
    """自动更新执行入口（默认关；仅空闲且非服务运行中执行）。"""
    if cache_dir is None:
        base = getattr(config, "dir", None) if config is not None else None
        cache_dir = updater.update_cache_dir(base)
    return updater.maybe_auto_update(
        config,
        idle=idle,
        service_running=service_running,
        cache_dir=cache_dir,
        key=AUTO_UPDATE_CONFIG_KEY,
        **kwargs,
    )


def load_channel_statuses(
    config=None,
    *,
    force: bool = False,
    include_chat: bool = True,
    **manager_kwargs,
) -> dict:
    """查询三通道更新状态（应用/服务包/插件），返回 ``{channel: UpdateChannelStatus}``。"""
    manager = build_update_manager(config, include_chat=include_chat, **manager_kwargs)
    return manager.check_all(force=force)


def format_channel_statuses(statuses) -> str:
    return updater.format_channel_statuses(statuses)


def format_channel_status_row(channel: str, status) -> str:
    """把单通道状态格式化成一行可读文本（渠道名/版本/状态/错误/重试倒计时）。"""
    label = updater.CHANNEL_LABELS.get(channel, channel)
    if status is None:
        return f"{label}：尚未检查"
    if isinstance(status, dict):
        payload = dict(status)
        payload.setdefault("channel", channel)
        try:
            status = updater.UpdateChannelStatus.from_dict(payload)
        except Exception:  # noqa: BLE001 - 损坏状态按尚未检查展示
            return f"{label}：尚未检查"
    if not hasattr(status, "state"):
        return f"{label}：{status}"
    state_label = getattr(status, "state_label", "") or updater.STATE_LABELS.get(
        str(getattr(status, "state", "") or ""), str(getattr(status, "state", "") or ""))
    parts = [f"{label}：{state_label}"]
    current = str(getattr(status, "current_version", "") or "")
    latest = str(getattr(status, "latest_version", "") or "")
    if current and latest:
        parts.append(f"当前 v{current}，可用 v{latest}")
    elif current:
        parts.append(f"当前 v{current}")
    elif latest:
        parts.append(f"可用 v{latest}")
    message = str(getattr(status, "message", "") or "").strip()
    if message:
        parts.append(message)
    error = str(getattr(status, "error", "") or "").strip()
    if error:
        parts.append(f"错误：{error}")
    try:
        retry_after = float(getattr(status, "retry_after", 0.0) or 0.0)
    except (TypeError, ValueError):
        retry_after = 0.0
    if retry_after > 0:
        parts.append(f"{int(retry_after)} 秒后可重试")
    return " · ".join(parts)


def _safe_emit(owner, signal_name: str, *args) -> None:
    try:
        if not shiboken6.isValid(owner):
            return
        getattr(owner, signal_name).emit(*args)
    except Exception:
        pass


class UpdatePage(QWidget):
    """检查、下载并安装更新；仅自动更新开关在用户切换时写配置（一次性命令不落盘）。"""

    check_finished = Signal(object)
    download_finished = Signal(object)
    download_progress = Signal(int, int)
    channels_finished = Signal(object)
    channel_action_finished = Signal(object)
    channel_progress = Signal(object)

    def __init__(self, config, *, include_chat: bool = True, parent=None,
                 plugin_host=None, manager=None, fetcher=None):
        super().__init__(parent)
        self.config = config
        self.include_chat = bool(include_chat)
        self.plugin_host = plugin_host
        self._injected_manager = manager
        self._app_fetcher = fetcher
        self.release: dict | None = None
        self._busy = False
        self._pending_version = ""
        self._channels_busy = False
        self._channel_action_busy = False
        self._channel_statuses: dict = {}
        self._plugin_package_path = ""
        self._build_ui()
        self.check_finished.connect(self._on_check_finished)
        self.download_finished.connect(self._on_download_finished)
        self.download_progress.connect(self._on_download_progress)
        self.channels_finished.connect(self._on_channels_finished)
        self.channel_action_finished.connect(self._on_channel_action_finished)
        self.channel_progress.connect(self._on_channel_progress)
        self._load_cached_channels()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        intro = QLabel(
            f"当前版本 v{__version__}。更新检查会优先使用 GitHub API，连接失败时自动切换到 CDN 镜像。",
            self,
        )
        intro.setWordWrap(True)
        intro.setObjectName("updateIntro")
        layout.addWidget(intro)

        status_card = QFrame(self)
        status_card.setObjectName("updateStatusCard")
        status_layout = QVBoxLayout(status_card)
        status_layout.setContentsMargins(16, 14, 16, 14)
        status_layout.setSpacing(8)
        self.version_label = QLabel(f"当前版本  v{__version__}", status_card)
        self.version_label.setObjectName("updateCurrentVersion")
        self.status_label = QLabel("尚未检查更新", status_card)
        self.status_label.setObjectName("updateStatus")
        self.status_label.setWordWrap(True)
        status_layout.addWidget(self.version_label)
        status_layout.addWidget(self.status_label)
        layout.addWidget(status_card)

        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        self.check_button = QPushButton("检查更新", self)
        self.check_button.setObjectName("checkUpdateButton")
        self.check_button.clicked.connect(self.check_for_updates)
        self.install_button = QPushButton("下载并安装", self)
        self.install_button.setObjectName("installUpdateButton")
        self.install_button.setEnabled(False)
        self.install_button.clicked.connect(self.download_and_install)
        self.manual_button = QPushButton("打开下载页", self)
        self.manual_button.setObjectName("manualUpdateButton")
        self.manual_button.setEnabled(False)
        self.manual_button.clicked.connect(self.open_download_page)
        action_row.addWidget(self.check_button)
        action_row.addWidget(self.install_button)
        action_row.addWidget(self.manual_button)
        action_row.addStretch(1)
        layout.addLayout(action_row)

        self.auto_update_checkbox = QCheckBox(
            "空闲时自动下载并安装更新（默认关闭；仅空闲且语音服务未运行时执行）", self)
        self.auto_update_checkbox.setObjectName("autoUpdateCheckBox")
        self.auto_update_checkbox.setChecked(read_auto_update(self.config))
        self.auto_update_checkbox.toggled.connect(self._on_auto_update_toggled)
        layout.addWidget(self.auto_update_checkbox)

        self.channel_label = QLabel("更新频道：稳定版（stable）", self)
        self.channel_label.setObjectName("updateChannelLabel")
        layout.addWidget(self.channel_label)

        channels_card = QFrame(self)
        channels_card.setObjectName("updateChannelsCard")
        channels_layout = QVBoxLayout(channels_card)
        channels_layout.setContentsMargins(16, 14, 16, 14)
        channels_layout.setSpacing(6)
        channels_title = QLabel("更新通道状态（应用 / 服务包 / 插件）", channels_card)
        channels_title.setObjectName("updateChannelsTitle")
        channels_layout.addWidget(channels_title)
        self.channel_labels: dict[str, QLabel] = {}
        for channel in updater.CHANNELS:
            row = QLabel(format_channel_status_row(channel, None), channels_card)
            row.setObjectName(f"updateChannelRow_{channel}")
            row.setWordWrap(True)
            row.setTextInteractionFlags(
                row.textInteractionFlags()
                | Qt.TextInteractionFlag.TextSelectableByMouse
                | Qt.TextInteractionFlag.TextSelectableByKeyboard
            )
            self.channel_labels[channel] = row
            channels_layout.addWidget(row)
        channel_actions = QHBoxLayout()
        channel_actions.setSpacing(8)
        self.check_all_button = QPushButton("检查全部通道", channels_card)
        self.check_all_button.setObjectName("checkAllChannelsButton")
        self.check_all_button.clicked.connect(self.check_all_channels)
        self.update_service_pack_button = QPushButton("更新服务包", channels_card)
        self.update_service_pack_button.setObjectName("updateServicePackButton")
        self.update_service_pack_button.setEnabled(False)
        self.update_service_pack_button.clicked.connect(self.update_service_packs)
        self.update_plugin_button = QPushButton("更新插件", channels_card)
        self.update_plugin_button.setObjectName("updatePluginButton")
        self.update_plugin_button.setEnabled(False)
        self.update_plugin_button.clicked.connect(self.choose_and_update_plugin)
        channel_actions.addWidget(self.check_all_button)
        channel_actions.addWidget(self.update_service_pack_button)
        channel_actions.addWidget(self.update_plugin_button)
        channel_actions.addStretch(1)
        channels_layout.addLayout(channel_actions)
        self.channels_progress = QProgressBar(channels_card)
        self.channels_progress.setObjectName("updateChannelsProgress")
        self.channels_progress.setRange(0, 100)
        self.channels_progress.setValue(0)
        self.channels_progress.hide()
        channels_layout.addWidget(self.channels_progress)
        self.channels_action_label = QLabel("", channels_card)
        self.channels_action_label.setObjectName("updateChannelsActionStatus")
        self.channels_action_label.setWordWrap(True)
        channels_layout.addWidget(self.channels_action_label)
        layout.addWidget(channels_card)

        self.progress = QProgressBar(self)
        self.progress.setObjectName("updateProgress")
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(True)
        self.progress.hide()
        layout.addWidget(self.progress)

        notes_card = QFrame(self)
        notes_card.setObjectName("updateNotesCard")
        notes_layout = QVBoxLayout(notes_card)
        notes_layout.setContentsMargins(16, 14, 16, 14)
        notes_layout.setSpacing(6)
        notes_title = QLabel("新版本说明", notes_card)
        notes_title.setObjectName("updateNotesTitle")
        self.notes_label = QLabel(_DEFAULT_NOTES_TEXT, notes_card)
        self.notes_label.setObjectName("updateNotes")
        self.notes_label.setWordWrap(True)
        self.notes_label.setTextInteractionFlags(
            self.notes_label.textInteractionFlags()
            | Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self.notes_label.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        notes_layout.addWidget(notes_title)
        notes_layout.addWidget(self.notes_label)
        layout.addWidget(notes_card)

        self.environment_panel = EnvironmentCheckPanel(self.config, self)
        layout.addWidget(self.environment_panel)

        onboarding_row = QHBoxLayout()
        onboarding_row.setContentsMargins(0, 0, 0, 0)
        onboarding_row.setSpacing(8)
        self.onboarding_button = QPushButton("重新打开设置向导", self)
        self.onboarding_button.setObjectName("reopenOnboardingButton")
        self.onboarding_button.setToolTip("重新打开首次配置向导（模型与语音二选一）")
        self.onboarding_button.clicked.connect(self.open_onboarding_wizard)
        self.onboarding_hint_label = QLabel("", self)
        self.onboarding_hint_label.setObjectName("onboardingHint")
        self.onboarding_hint_label.setWordWrap(True)
        self.onboarding_hint_label.hide()
        onboarding_row.addWidget(self.onboarding_button)
        onboarding_row.addWidget(self.onboarding_hint_label, 1)
        layout.addLayout(onboarding_row)

        layout.addWidget(build_author_section(self))
        layout.addStretch(1)

    def check_for_updates(self) -> None:
        if self._busy:
            return
        self._busy = True
        self._set_state("正在检查更新…", checking=True)

        def worker() -> None:
            try:
                result = updater.latest_release()
            except Exception as exc:  # noqa: BLE001
                logging.exception("设置页检查更新失败")
                result = exc
            _safe_emit(self, "check_finished", result)

        threading.Thread(target=worker, daemon=True, name="pet-settings-update-check").start()

    def _on_check_finished(self, result) -> None:
        self._busy = False
        if isinstance(result, Exception) or result is None:
            self.release = None
            self.install_button.setEnabled(False)
            self.progress.setValue(0)
            self.progress.hide()
            self.notes_label.setText(_DEFAULT_NOTES_TEXT)
            self._set_state("无法连接更新服务，请检查网络后重试。", checking=False)
            self.manual_button.setEnabled(True)
            return
        self.release = result
        tag = str(result.get("version") or "")
        self.manual_button.setEnabled(bool(result.get("html_url")))
        if not updater.is_newer(tag):
            self.install_button.setEnabled(False)
            self._set_state(f"已经是最新版本（v{__version__}）。", checking=False)
            self.notes_label.setText("当前没有可用更新。")
            return
        asset = updater.select_windows_installer(result, include_chat=self.include_chat)
        notes = str(result.get("notes") or "暂无版本说明。")
        self.notes_label.setText(notes)
        integrity_ready = bool(asset and asset.get("size") is not None and asset.get("sha256"))
        self.install_button.setEnabled(integrity_ready and updater.can_auto_install())
        if asset is None:
            state = f"发现 v{tag}，但没有找到匹配的 Windows 安装包，请打开下载页。"
        elif not integrity_ready:
            state = f"发现 v{tag}，但安装包缺少完整性校验信息，请打开下载页手动更新。"
        elif not updater.can_auto_install():
            state = f"发现 v{tag}。当前运行方式不支持自动安装，请打开下载页手动更新。"
        else:
            state = f"发现新版本 v{tag}，下载后会自动关闭并重启安装。"
        self._set_state(state, checking=False)

    def download_and_install(self) -> None:
        if self._busy or self.release is None:
            return
        tag = str(self.release.get("version") or "").strip().lstrip("vV")
        self._pending_version = tag
        asset = updater.select_windows_installer(self.release, include_chat=self.include_chat)
        if asset is None:
            self._set_state("没有可用的 Windows 安装包，请打开下载页。", checking=False)
            return
        self._busy = True
        self.check_button.setEnabled(False)
        self.install_button.setEnabled(False)
        self.progress.setValue(0)
        self.progress.show()
        self._set_state("正在下载更新…", checking=False)

        def worker() -> None:
            try:
                path = updater.download_app_update(
                    self.release,
                    updater.update_cache_dir(self.config.dir),
                    include_chat=self.include_chat,
                    asset=asset,
                    progress=lambda current, total: _safe_emit(
                        self, "download_progress", current, total or 0),
                )
                _safe_emit(self, "download_finished", path)
            except Exception as exc:  # noqa: BLE001
                logging.exception("下载更新失败")
                _safe_emit(self, "download_finished", exc)

        threading.Thread(target=worker, daemon=True, name="pet-settings-update-download").start()

    def _on_download_progress(self, current: int, total: int) -> None:
        if total > 0:
            self.progress.setValue(min(100, int(current * 100 / total)))
            self.progress.setFormat(f"{current / 1024 / 1024:.1f} / {total / 1024 / 1024:.1f} MB")
        else:
            self.progress.setFormat(f"已下载 {current / 1024 / 1024:.1f} MB")

    def _on_download_finished(self, result) -> None:
        self._busy = False
        self.check_button.setEnabled(True)
        if isinstance(result, Exception):
            self.install_button.setEnabled(True)
            self._set_state(f"下载或校验失败：{result}", checking=False)
            return
        try:
            cache_dir = updater.update_cache_dir(self.config.dir)
            updater.launch_update_install(
                result,
                self._pending_version or str((self.release or {}).get("version") or ""),
                cache_dir=cache_dir,
                current_version=__version__,
            )
        except Exception as exc:  # noqa: BLE001
            self.install_button.setEnabled(True)
            self._set_state(f"无法启动安装器：{exc}", checking=False)
            return
        self._set_state("安装器已启动，软件将关闭并自动重启。", checking=False)
        self.install_button.setEnabled(False)
        self.window().close()

    def _on_auto_update_toggled(self, checked: bool) -> None:
        if not write_auto_update(self.config, bool(checked)):
            self._set_state("无法保存自动更新设置。", checking=False)

    def update_manager(self) -> updater.UpdateManager:
        if self._injected_manager is not None:
            return self._injected_manager
        kwargs = {}
        plugins_dir = getattr(self.plugin_host, "plugins_dir", None) if self.plugin_host is not None else None
        if plugins_dir:
            kwargs["plugins_dir"] = plugins_dir
        if self._app_fetcher is not None:
            kwargs["app_fetcher"] = self._app_fetcher
        return build_update_manager(self.config, include_chat=self.include_chat, **kwargs)

    # ------------------------------------------------------------ 三通道状态/操作
    def _load_cached_channels(self) -> None:
        try:
            manager = self.update_manager()
        except Exception:  # noqa: BLE001 - 状态缓存不可用不影响页面
            return
        cached_fn = getattr(manager, "cached_status", None)
        if not callable(cached_fn):
            return
        statuses = {}
        for channel in updater.CHANNELS:
            try:
                status = cached_fn(channel)
            except Exception:  # noqa: BLE001 - 单通道缓存损坏忽略
                continue
            if status is not None:
                statuses[channel] = status
        if statuses:
            self._apply_channel_statuses(statuses)

    def _apply_channel_statuses(self, statuses) -> None:
        if not isinstance(statuses, dict):
            return
        for channel in updater.CHANNELS:
            if channel not in statuses:
                continue
            status = statuses[channel]
            self._channel_statuses[channel] = status
            row = self.channel_labels.get(channel)
            if row is not None:
                text = format_channel_status_row(channel, status)
                row.setText(text)
                row.setToolTip(text)
        self._update_channel_buttons()

    @staticmethod
    def _normalize_status(channel: str, status):
        if isinstance(status, dict):
            payload = dict(status)
            payload.setdefault("channel", channel)
            try:
                return updater.UpdateChannelStatus.from_dict(payload)
            except Exception:  # noqa: BLE001
                return None
        return status

    def _service_pack_update_ids(self, status=None) -> list[str]:
        status = self._normalize_status(
            "service_pack", status if status is not None else self._channel_statuses.get("service_pack"))
        if status is None:
            return []
        details = getattr(status, "details", None)
        items = details.get("items") if isinstance(details, dict) else None
        ids: list[str] = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            if item.get("state") != "update_available":
                continue
            if item.get("installed") is False or item.get("can_update") is False:
                continue
            pack_id = str(item.get("pack_id") or "").strip()
            if pack_id and pack_id not in ids:
                ids.append(pack_id)
        return ids

    def _plugin_update_ready_items(self, status=None) -> list[dict]:
        status = self._normalize_status(
            "plugin", status if status is not None else self._channel_statuses.get("plugin"))
        if status is None:
            return []
        details = getattr(status, "details", None)
        items = details.get("items") if isinstance(details, dict) else None
        ready: list[dict] = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            if item.get("state") != "update_available":
                continue
            if item.get("enabled") is not True:
                continue
            if item.get("installed") is False:
                continue
            ready.append(item)
        if items:
            return ready
        if (getattr(status, "state", "") == "update_available"
                and getattr(status, "update_available", False)
                and getattr(status, "can_update", True)):
            return [{}]
        return []

    def _update_channel_buttons(self) -> None:
        busy = self._channels_busy or self._channel_action_busy
        self.check_all_button.setEnabled(not busy)
        self.update_service_pack_button.setEnabled(
            not busy and bool(self._service_pack_update_ids()))
        self.update_plugin_button.setEnabled(
            not busy and bool(self._plugin_update_ready_items()))

    def _set_channels_busy(self, busy: bool, text: str = "") -> None:
        self._channels_busy = bool(busy)
        if text:
            self.channels_action_label.setText(text)
        if busy:
            self.channels_progress.setRange(0, 0)
            self.channels_progress.show()
        else:
            self.channels_progress.hide()
            self.channels_progress.setRange(0, 100)
            self.channels_progress.setValue(0)
        self._update_channel_buttons()

    def _set_channel_action_busy(self, busy: bool, text: str = "") -> None:
        self._channel_action_busy = bool(busy)
        if text:
            self.channels_action_label.setText(text)
        if busy:
            self.channels_progress.setRange(0, 0)
            self.channels_progress.show()
        else:
            self.channels_progress.hide()
            self.channels_progress.setRange(0, 100)
            self.channels_progress.setValue(0)
        self._update_channel_buttons()

    def check_all_channels(self) -> None:
        if self._channels_busy or self._channel_action_busy:
            return
        self._set_channels_busy(True, "正在检查全部通道…")
        try:
            manager = self.update_manager()
        except Exception as exc:  # noqa: BLE001
            self._on_channels_finished(exc)
            return

        def worker() -> None:
            try:
                result = manager.check_all(force=True)
            except Exception as exc:  # noqa: BLE001
                logging.exception("设置页检查全部更新通道失败")
                result = exc
            _safe_emit(self, "channels_finished", result)

        threading.Thread(target=worker, daemon=True, name="pet-settings-update-channels").start()

    def _on_channels_finished(self, result) -> None:
        self._channels_busy = False
        self.channels_progress.hide()
        self.channels_progress.setRange(0, 100)
        self.channels_progress.setValue(0)
        if isinstance(result, Exception) or result is None:
            reason = str(result) if result else "未知错误"
            self.channels_action_label.setText(f"检查全部通道失败：{reason}")
            self._update_channel_buttons()
            return
        self._apply_channel_statuses(result)
        self.channels_action_label.setText("已检查全部通道。")
        self._update_channel_buttons()

    @staticmethod
    def _call_with_optional_progress(fn, *args, progress=None, **kwargs):
        if progress is None:
            return fn(*args, **kwargs)
        try:
            import inspect

            params = inspect.signature(fn).parameters
            accepts = "progress" in params or any(
                item.kind == inspect.Parameter.VAR_KEYWORD for item in params.values())
        except (TypeError, ValueError):
            accepts = False
        if accepts:
            kwargs["progress"] = progress
        return fn(*args, **kwargs)

    def update_service_packs(self) -> bool:
        if self._channels_busy or self._channel_action_busy:
            return False
        pack_ids = self._service_pack_update_ids()
        if not pack_ids:
            self.channels_action_label.setText("没有可更新的服务包。")
            return False
        self._set_channel_action_busy(True, "正在更新服务包…")
        try:
            manager = self.update_manager()
        except Exception as exc:  # noqa: BLE001
            self._on_channel_action_finished(exc)
            return False

        def report_progress(payload) -> None:
            _safe_emit(self, "channel_progress", payload)

        def worker() -> None:
            try:
                results = []
                for pack_id in pack_ids:
                    result = self._call_with_optional_progress(
                        manager.update_service_pack, pack_id, consent=True,
                        progress=report_progress)
                    if isinstance(result, dict):
                        results.append(result)
                    else:
                        results.append({"message": str(result or "")})
                outcome = {"channel": "service_pack", "results": results, "ok": True}
            except Exception as exc:  # noqa: BLE001
                logging.exception("设置页更新服务包失败")
                outcome = exc
            _safe_emit(self, "channel_action_finished", outcome)

        threading.Thread(target=worker, daemon=True, name="pet-settings-update-packs").start()
        return True

    def choose_and_update_plugin(self) -> bool:
        if self._channels_busy or self._channel_action_busy:
            return False
        ready = self._plugin_update_ready_items()
        if not ready:
            self.channels_action_label.setText("没有可更新的插件（仅已安装并启用的插件支持更新）。")
            return False
        package_path = ""
        for item in ready:
            for key in ("package_path", "archive_path", "path", "file"):
                candidate = str(item.get(key) or "").strip()
                if candidate:
                    package_path = candidate
                    break
            if package_path:
                break
        if not package_path:
            package_path = str(self._plugin_package_path or "").strip()
        if not package_path:
            selected, _filter = QFileDialog.getOpenFileName(
                self, "选择插件更新包", "", "插件包 (*.zip);;所有文件 (*)")
            package_path = str(selected or "").strip()
        if not package_path:
            self.channels_action_label.setText("已取消选择插件更新包。")
            return False
        return self.update_plugin_package(package_path)

    def update_plugin_package(self, package_path: str) -> bool:
        if self._channels_busy or self._channel_action_busy:
            return False
        path = str(package_path or "").strip()
        if not path:
            self.channels_action_label.setText("未选择插件更新包。")
            return False
        self._set_channel_action_busy(True, "正在更新插件…")
        try:
            manager = self.update_manager()
        except Exception as exc:  # noqa: BLE001
            self._on_channel_action_finished(exc)
            return False

        def worker() -> None:
            try:
                result = manager.update_plugin(path)
                if isinstance(result, dict):
                    outcome = {"channel": "plugin", "results": [result], "ok": True}
                else:
                    outcome = {"channel": "plugin", "results": [{"message": str(result or "")}], "ok": True}
            except Exception as exc:  # noqa: BLE001
                logging.exception("设置页更新插件失败")
                outcome = exc
            _safe_emit(self, "channel_action_finished", outcome)

        threading.Thread(target=worker, daemon=True, name="pet-settings-update-plugin").start()
        return True

    def _on_channel_progress(self, payload) -> None:
        progress = None
        message = ""
        if isinstance(payload, dict):
            message = str(payload.get("message") or "").strip()
            progress = payload.get("progress", payload.get("percent"))
        elif isinstance(payload, (int, float)):
            progress = payload
        if message:
            self.channels_action_label.setText(message)
        if isinstance(progress, (int, float)):
            value = float(progress)
            if 0.0 <= value <= 1.0:
                value *= 100.0
            self.channels_progress.setRange(0, 100)
            self.channels_progress.setValue(max(0, min(100, int(round(value)))))
            self.channels_progress.show()

    def _on_channel_action_finished(self, result) -> None:
        self._channel_action_busy = False
        self.channels_progress.hide()
        self.channels_progress.setRange(0, 100)
        self.channels_progress.setValue(0)
        if isinstance(result, Exception) or result is None:
            reason = str(result) if result else "未知错误"
            self.channels_action_label.setText(f"更新失败：{reason}")
            self._update_channel_buttons()
            return
        channel = ""
        results = []
        if isinstance(result, dict):
            channel = str(result.get("channel") or "")
            raw_results = result.get("results")
            results = list(raw_results) if isinstance(raw_results, list) else [result]
        elif isinstance(result, list):
            results = list(result)
        messages = []
        failed = False
        for item in results:
            if isinstance(item, dict):
                if (item.get("ok") is False or item.get("status") == "error"
                        or item.get("state") == "error"):
                    failed = True
                message = str(item.get("message") or "").strip()
                if message:
                    messages.append(message)
            elif item is not None:
                messages.append(str(item))
        summary = "；".join(messages) or "更新完成。"
        self.channels_action_label.setText(summary)
        if channel:
            status = updater.UpdateChannelStatus(
                channel=channel,
                state="error" if failed else "up_to_date",
                message=summary,
                error=summary if failed else "",
            )
            self._apply_channel_statuses({channel: status})
        self._update_channel_buttons()

    def open_download_page(self) -> None:
        url = str((self.release or {}).get("html_url") or updater.REPO_URL)
        QDesktopServices.openUrl(QUrl(url))

    def open_onboarding_wizard(self) -> None:
        """从更新页重开首次设置向导；向导模块缺席/打不开时给可读提示，不抛异常。"""
        try:
            from .onboarding_wizard import open_onboarding_wizard
        except ImportError:
            self.onboarding_hint_label.setText("设置向导暂不可用（当前版本未包含向导模块）。")
            self.onboarding_hint_label.show()
            return
        try:
            open_onboarding_wizard(self.config, self.window())
        except Exception as exc:  # noqa: BLE001 - 向导失败不能拖垮设置窗
            self.onboarding_hint_label.setText(f"无法打开设置向导：{exc}")
            self.onboarding_hint_label.show()
            return
        self.onboarding_hint_label.hide()

    def _set_state(self, text: str, *, checking: bool) -> None:
        self.status_label.setText(text)
        self.check_button.setEnabled(not checking and not self._busy)


__all__ = [
    "AUTO_UPDATE_CONFIG_KEY",
    "STABLE_CHANNEL",
    "UPDATE_CHANNEL_CONFIG_KEY",
    "UpdatePage",
    "auto_update_tick",
    "build_update_manager",
    "format_channel_status_row",
    "format_channel_statuses",
    "load_channel_statuses",
    "read_auto_update",
    "read_channel",
    "reset_startup_check_for_tests",
    "run_startup_update_check",
    "startup_update_check",
    "write_auto_update",
    "write_channel",
]
