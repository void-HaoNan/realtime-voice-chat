# -*- coding: utf-8 -*-
"""设置页「语音对话」域（2026-12-17 改版：从「语音」域迁出为独立侧栏域）。

**为什么独立成域**：用户指令——「功能页开一次 + 语音域翻找一次」太繁琐，要一步直达；
本域同时是**未来新模块的范式**（新模块 = 独立侧栏域 + 这种薄装配模块，对话框只接线，
行数预算红线不变）。

**两态（同一个侧栏域，内容互斥）**：

- 激活态（``feature_activation.is_active("voice_chat")``）：域页 = 语音对话页的**行为行**
  （``SettingsSection("语音对话", rows)``，与「语音报时」同一套压平装配）+ **语音识别**
  小节 + **语音合成**小节（2026-12-25 从「模型与 API」域迁入：两套服务是语音能力的
  直接组成部分，用户在这里一步配齐）。小节内容（状态条 / 本地组件卡 / 高级折叠）
  由本模块的 ``_build_asr_section`` / ``_build_tts_section`` 装配；行对象仍由
  ``VoiceChatSettingsPage`` 创建（搬家不改控件与保存链）。
- 未激活态：域页**只有一行**「启用语音对话」开关 + 重启生效说明，不放别的设置行
  （没激活的模块不摆半套设置：看着能用、点下去全不生效才是误导）。例外：只激活
  「语音报时」时 ``voice_chat_page`` 仍会构造（报时共用同一套合成配置），此时域页
  保留**语音合成**小节供报时配置音色/引擎，不显示语音识别与行为行。

**写回**：激活态调 ``voice_chat_page.apply_behavior_to_config()``（只写行为键；识别服务键
由对话框按模块归属调 ``apply_asr_to_config()``、合成服务键调 ``apply_tts_to_config()``
写回；云密钥进钥匙串不进 config）。未激活态**不直接写 config**：``feature_activation`` 的「下次启动」
集在整个设置窗里只有一份真值——功能页的 staged pending 集（``settings_features``），
本域只是那个开关的第二个界面：拨这里的开关立刻改功能页的 pending（卡片同步），落盘由
功能页的统一写回（``FeaturesPage.write_to_config``）完成——同一套语义：只加/删
``voice_chat``、盘上未知模块 ID 原样保留、没改动就一个字都不写；**绝不写任何
``voice_chat_*`` 行为配置键**（「不写回」守卫的语义不变）。

> 为什么不自己在保存时 ``config.set("feature_activation", ...)``：功能页的写回在
> ``_write_config`` 末尾、按它自己的 pending 集整值提交，两个写者会在同一张表上互相
> 覆盖（实测：本域写的 ``voice_chat`` 被功能页按构造期的 pending 抹掉）。

行键 ``voice_chat_activate`` **不是配置键**：``settings_default_marks`` 的「行键即顶层
键」回落查 ``Config._initial_data()`` 查不到它，整行不参与默认值标记/单项重置；保存链
只走本模块的 :func:`write_to_config`（对话框不按行键泛写），所以它永远不会被当配置键
写盘（``tests/test_feature_modules_gating.py`` 的「不写回」用例盯着这一点）。

**激活态页顶的本地合成服务状态行**（2026-12-17，蓝图 §3.85）：2026-12-25 起识别/合成
小节连同状态条一起从「模型与 API」域迁入本域（状态条挂在「语音合成」小节顶部，由
``_build_tts_section`` 装配）。设置是独立进程，
本地 GPT-SoVITS 由主进程起停，所以这里只是**只读观察窗**——读主进程写的
``voice-tts-service.json``（state/pid/owned/url/reason/updated_at）+ 现场 TCP 探测
（0.5s 超时），每 2 秒刷新一次，且**只在状态行真正可见时跑**：切到别的域或关窗就
停表，不在后台空转。判 running/stopped **以探测为准**（文件里的 running 可能已过时，
服务可能已经退出）；starting/failed/owned 这类「进程自己的说法」只能从文件取。
状态行不写任何配置键、不是设置项——所以它挂在 ``SettingsSection`` 之外，也不参与
默认值标记/单项重置。文案映射是纯函数 :func:`status_text`，控件只做投递与呈现。
"""

from __future__ import annotations

import json
import os
import queue
import re
import socket
import threading
from pathlib import Path
from urllib.parse import urlparse

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from .asr_status_banner import LocalAsrStatusBanner
from .feature_activation import is_active, pending_enabled
from .settings_widgets import SettingRow, SettingsSection, ToggleSwitch, lock_label_height
from .voice_component_ui import VoiceComponentStatus

#: 未激活态那一行的行键（**不是配置键**，见模块文档）。
ACTIVATE_ROW_KEY = "voice_chat_activate"
ACTIVATE_LABEL = "启用语音对话"
ACTIVATE_HINT = "开启后重启桌宠生效；全部设置项随之出现。"

#: 域页卡名：与侧栏域名一致（``settings_page_guide.SECTION_GUIDE`` 按标题给组描述）。
SECTION_TITLE = "语音对话"

#: 本域作用的模块 id（``features.FEATURES`` 里的键）。
FEATURE_ID = "voice_chat"

# ---------------------------------------------------------------- 本地合成服务状态
#: 主进程写的状态文件名（``tts_service.GptSovitsServiceManager`` 是唯一写者，原子替换）。
STATE_FILE_NAME = "voice-tts-service.json"

#: 状态文件里的合法 state（其余值按「没有状态」处理，不猜）。
VALID_STATES = frozenset({"starting", "running", "stopped", "failed"})

#: TCP 探测地址（``voice_chat_tts_url``）的兜底：与 config.py 默认值同值。
DEFAULT_TTS_URL = "http://127.0.0.1:9880"
TTS_URL_KEY = "voice_chat_tts_url"
SERVICE_DIR_KEY = "voice_chat_tts_service_dir"

#: 探测超时：本机 loopback 的 connect 要么立刻成功、要么立刻拒绝；0.5s 只兜极端情况。
PROBE_TIMEOUT_S = 0.5
#: 刷新间隔（用户指令：2 秒；只在状态行可见期间跑）。
REFRESH_INTERVAL_MS = 2000

STATUS_PREFIX = "本地合成服务："
STATUS_RUNNING_OWNED = "运行中（桌宠管理）"
STATUS_RUNNING_EXTERNAL = "运行中（外部启动）"
STATUS_STARTING = "启动中…（模型加载约 15 秒）"
STATUS_STOPPED = "已停止（开启语音对话时自动启动）"
STATUS_NO_SERVICE_DIR = "还没填 GPT-SoVITS 安装目录"

#: 每种状态下面那句「接下来该做什么」；主文案讲状态，提示讲出路。
STATUS_HINTS = {
    "running_owned": "服务由桌宠启动：停掉语音对话或退出桌宠时，它跟着一起停。",
    "running_external": "这个服务是你自己启动的，桌宠只使用它，不会替你关掉。",
    "starting": "桌宠刚在后台启动 GPT-SoVITS，模型加载完就能合成，不需要操作。",
    "stopped": "打开语音对话时桌宠会自动启动它；也可以先自己启动 GPT-SoVITS。",
    "failed": "详细错误已写入本地合成服务日志（悬停本行查看日志路径），重启语音对话可再试。",
    "no_dir": "在「语音对话」的设置里填好服务目录，桌宠才能替你启动它。",
}


def state_file_path(config=None) -> Path:
    """状态文件位置：优先配置目录（打包变体各用各的），没有配置对象时按共享目录。"""
    base = getattr(config, "dir", None)
    if base:
        return Path(base) / STATE_FILE_NAME
    appdata = os.environ.get("APPDATA") or str(Path.home())
    return Path(appdata) / "dsh-pet-standalone" / STATE_FILE_NAME


def read_state_file(path) -> dict:
    """读状态文件；缺失/损坏/未知 state 一律返回空 dict（降级，不抛）。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("state") not in VALID_STATES:
        return {}
    return data


def service_address(url: str) -> tuple[str, int] | None:
    """URL → (host, port)；解析不出可用地址时返回 ``None``（调用方按「不在跑」处理）。"""
    text = str(url or "").strip() or DEFAULT_TTS_URL
    try:
        parsed = urlparse(text if "://" in text else f"http://{text}")
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        return None
    if not host:
        return None
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    return host, int(port)


def probe_service(url: str, timeout: float = PROBE_TIMEOUT_S) -> bool:
    """端口是否在监听（api_v2 起来即监听；模型没加载完也照样算「在跑」）。"""
    address = service_address(url)
    if address is None:
        return False
    try:
        with socket.create_connection(address, timeout=timeout):
            return True
    except OSError:
        return False


_CONFIG_KEY_RE = re.compile(r"voice_chat_[a-z0-9_]+")


def friendly_failure_reason(reason) -> str:
    """把状态文件里的原始原因收敛成用户看得懂的一句话（不露配置键/堆栈）。"""
    text = str(reason or "").strip()
    if not text:
        return "未知原因"
    if "Traceback" in text or "Error" in text or "Exception" in text:
        return "程序没能启动，详细错误已写入本地合成服务日志"
    text = _CONFIG_KEY_RE.sub("对应设置项", text)
    text = text.replace("提取台", "其他软件")
    text = " ".join(text.split())
    return text[:120] or "未知原因"


def status_text(probe_running, state, service_dir) -> tuple[str, str]:
    """状态映射（纯函数）：``(主文案, 提示)``。

    ``probe_running``：``True``/``False`` 是现场探测结论，``None`` 表示「还没测」
    （首帧只按文件回报，避免每次刷新先闪一下「已停止」）。判 running/stopped 以探测
    为准；starting/failed/owned 从文件取。没有服务目录且没有更具体的运行时说法时，
    才说「未配置服务目录」——那是用户唯一能动手的出路。
    """
    raw = state if isinstance(state, dict) else {}
    name = str(raw.get("state") or "")
    if name not in VALID_STATES:
        name = ""
    owned = bool(raw.get("owned"))
    reason = str(raw.get("reason") or "").strip()
    has_dir = bool(str(service_dir or "").strip())

    if probe_running is True:
        if owned and name in ("running", "starting"):
            return STATUS_PREFIX + STATUS_RUNNING_OWNED, STATUS_HINTS["running_owned"]
        # 文件说 failed/stopped 但端口在听：以探测为准，按用户自启处理（桌宠不接管）
        return STATUS_PREFIX + STATUS_RUNNING_EXTERNAL, STATUS_HINTS["running_external"]
    if name == "starting":
        return STATUS_PREFIX + STATUS_STARTING, STATUS_HINTS["starting"]
    if name == "failed":
        return STATUS_PREFIX + f"启动失败：{friendly_failure_reason(reason)}", STATUS_HINTS["failed"]
    if probe_running is None and name == "running":
        # 首帧：文件说在跑就照实说在跑（owned 决定是谁管理的），探测结果随即校正
        key = "running_owned" if owned else "running_external"
        text = STATUS_RUNNING_OWNED if owned else STATUS_RUNNING_EXTERNAL
        return STATUS_PREFIX + text, STATUS_HINTS[key]
    if has_dir:
        return STATUS_PREFIX + STATUS_STOPPED, STATUS_HINTS["stopped"]
    return STATUS_PREFIX + STATUS_NO_SERVICE_DIR, STATUS_HINTS["no_dir"]


# worker → GUI 投递用 queue.Queue（纯 Python，线程安全）：worker 线程**绝不碰 Qt 对象**
# （isValid+emit 仍有「判断后、调用前 C++ 对象被析构」的竞态，×3 满载实测段错误；
# 2026-12-18 根治：GUI 线程 QTimer 取队列，与服务泵同范式）。


class ServiceStatusBanner(QWidget):
    """激活态页顶的只读状态行：一句状态 + 一句提示。

    可见才刷新：``showEvent`` 立刻读一次并起表，``hideEvent`` 停表并**作废在飞探测**
    （切到别的域/关窗后，迟到的结果不许再改文案——这就是「不在后台空转」的可验证面）。
    刷新沿用上一次探测结论，直到新结论回来：外部服务在线时不会每 2 秒闪一次「已停止」。
    """

    def __init__(self, config, *, state_path=None, parent=None):
        super().__init__(parent)
        self.setObjectName("voiceChatServiceStatus")
        self._config = config
        self._state_path = Path(state_path) if state_path is not None else state_file_path(config)
        self._last_state: dict = {}
        self._last_running: bool | None = None
        self._generation = 0
        self._probe_thread: threading.Thread | None = None
        self._probe_queue: queue.Queue = queue.Queue()

        self.status_label = QLabel(self)
        self.status_label.setObjectName("voiceChatServiceStatusText")
        self.status_label.setWordWrap(True)
        self.status_label.setAccessibleName("本地合成服务状态")
        self.hint_label = QLabel(self)
        self.hint_label.setObjectName("settingHint")
        self.hint_label.setWordWrap(True)
        lock_label_height(self.status_label, lines=2)
        lock_label_height(self.hint_label, lines=2)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(self.status_label)
        layout.addWidget(self.hint_label)

        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(REFRESH_INTERVAL_MS)
        self.refresh_timer.timeout.connect(self.refresh)
        self._render()

    # ------------------------------------------------------------ 只读配置
    def _config_value(self, key: str, default: str = "") -> str:
        config = self._config
        raw = config.get(key, default) if config is not None else default
        value = str(raw or "").strip()
        if key == SERVICE_DIR_KEY and not value and config is not None:
            try:
                from .voice_components import resolve_tts_service_dir

                value = str(resolve_tts_service_dir(config) or "").strip()
            except Exception:  # noqa: BLE001 - 解析失败按未配置目录展示
                value = ""
        return value

    def _url(self) -> str:
        return self._config_value(TTS_URL_KEY, DEFAULT_TTS_URL) or DEFAULT_TTS_URL

    # ------------------------------------------------------------ 刷新
    def refresh(self) -> None:
        """GUI 线程：取 worker 投递的探测结论→读状态文件→渲染→起新探测。"""
        while True:
            try:
                generation, running = self._probe_queue.get_nowait()
            except queue.Empty:
                break
            if generation == self._generation:
                self._last_running = bool(running)
        self._last_state = read_state_file(self._state_path)
        self._render()
        self._start_probe()

    def _render(self) -> None:
        text, hint = status_text(
            self._last_running, self._last_state, self._config_value(SERVICE_DIR_KEY)
        )
        self.status_label.setText(text)
        self.hint_label.setText(hint)
        self.status_label.setToolTip(text)
        self.hint_label.setToolTip(hint)
        from realtime_voice_chat.tts_service import server_log_file_path

        self.setToolTip(
            f"服务地址：{self._url()}\n"
            f"状态文件：{self._state_path}（主进程写，这里只读）\n"
            f"服务日志：{server_log_file_path(str(self._state_path))}"
        )

    def _start_probe(self) -> None:
        thread = self._probe_thread
        if thread is not None and thread.is_alive():
            return  # 上一轮还没回来：沿用旧结论，不排队
        self._generation += 1
        generation = self._generation
        url = self._url()
        result_queue = self._probe_queue

        def worker() -> None:
            # 只投队列（纯 Python），不碰任何 Qt 对象——控件析构竞态根治
            result_queue.put((generation, probe_service(url)))

        self._probe_thread = threading.Thread(
            target=worker, name="voice-tts-status-probe", daemon=True)
        self._probe_thread.start()

    def _stop(self) -> None:
        self.refresh_timer.stop()
        self._generation += 1

    # ------------------------------------------------------------ 可见性
    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self.refresh()
        self.refresh_timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().hideEvent(event)
        self._stop()


# ---------------------------------------------------------------- 识别/合成小节装配
#: 语音识别：主视线只留引擎与语言；服务/目录类低频项收进折叠。
ASR_PRIMARY_ROW_KEYS = ("voice_chat_asr_backend", "voice_chat_asr_language")
ASR_EXTRA_ROW_KEYS = (
    "voice_chat_asr_url",
    "voice_chat_asr_service_dir",
    "voice_chat_asr_autostart",
    "voice_chat_asr_model_dir",
    "voice_chat_asr_device",
)
ASR_ROW_KEYS = ASR_PRIMARY_ROW_KEYS + ASR_EXTRA_ROW_KEYS

#: 语音合成：主视线留引擎、语言、音色/云密钥、参考音频与权重、显卡探测。
TTS_PRIMARY_ROW_KEYS = (
    "voice_chat_tts_backend",
    "voice_chat_tts_language",
    "voice_chat_tts_voice",
    "voice_chat_doubao_key",
    "voice_chat_tts_ref_audio",
    "voice_chat_tts_ref_text",
    "voice_chat_tts_model_gpt",
    "voice_chat_tts_model_sovits",
    "voice_chat_hw_recommend",
)
TTS_EXTRA_ROW_KEYS = (
    "voice_chat_tts_url",
    "voice_chat_tts_autostart",
    "voice_chat_tts_service_dir",
)
TTS_ROW_KEYS = TTS_PRIMARY_ROW_KEYS + TTS_EXTRA_ROW_KEYS

#: 后端 → voice_components 组件 id（云端后端没有本地组件卡）。
ASR_COMPONENT_BY_BACKEND = {"whisper": "asr-whisper", "qwen3": "asr-qwen3"}
TTS_COMPONENT_BY_BACKEND = {"gpt_sovits": "tts-gpt-sovits"}

ASR_EXTRA_DESCRIPTION = "服务地址、目录与识别设备；默认即可用，一般不用改。"
TTS_EXTRA_DESCRIPTION = "服务地址、安装目录与随桌宠启停；默认即可用。"


def _mount_banner(section: SettingsSection, banner: QWidget) -> None:
    """把状态条插到小节标题/描述之后、设置卡片之前（小节顶部）。"""
    layout = section.layout()
    if layout is not None:
        layout.insertWidget(2, banner)


def _mount_after_banner(section: SettingsSection, widget: QWidget) -> None:
    layout = section.layout()
    if layout is not None:
        layout.insertWidget(3, widget)


def _component_for_backend(kind: str, backend) -> str:
    key = str(backend or "").strip().lower()
    if kind == "asr":
        return ASR_COMPONENT_BY_BACKEND.get(key, "")
    return TTS_COMPONENT_BY_BACKEND.get(key, "")


def _backend_value(dialog, page, select_attr: str, config_key: str, default: str) -> str:
    backend = default
    config = getattr(dialog, "config", None)
    if config is not None:
        try:
            backend = str(config.get(config_key) or backend)
        except Exception:  # noqa: BLE001 - 读配置失败按默认后端
            backend = default
    select = getattr(page, select_attr, None)
    if select is not None:
        backend = str(select.currentData() or backend)
    return backend


def _build_asr_section(host: QWidget, dialog, claim) -> QWidget | None:
    """语音识别小节（激活态挂出；未激活也认领行防掉「待分类」）。"""
    page = getattr(dialog, "voice_chat_page", None)
    if page is None:
        return None
    # 行照常 claim（防掉「待分类」并保有控件），但识别分区只归语音对话模块：
    # 只开「语音报时」时不挂出，也不写回识别键。
    primary_rows = claim(*ASR_PRIMARY_ROW_KEYS)
    extra_rows = claim(*ASR_EXTRA_ROW_KEYS)
    if not primary_rows or not is_active(FEATURE_ID):
        return None
    section = SettingsSection("语音识别", primary_rows, host)
    banner = LocalAsrStatusBanner(dialog.config, parent=section)
    _mount_banner(section, banner)
    component = VoiceComponentStatus(dialog.config, "asr", parent=section)
    _mount_after_banner(section, component)
    extra_section = None
    if extra_rows:
        extra_section = SettingsSection(
            "本地识别服务（高级）", extra_rows, section, advanced=True,
            description=ASR_EXTRA_DESCRIPTION)
        layout = section.layout()
        if layout is not None:
            layout.addWidget(extra_section)

    def _sync(backend=None):
        if backend is None:
            backend = _backend_value(
                dialog, page, "asr_backend_select", "voice_chat_asr_backend", "whisper")
        local = str(backend or "").strip().lower() != "doubao_cloud"
        if local:
            was_visible = banner.isVisible()
            banner.setVisible(True)
            if was_visible:
                banner.refresh()
        else:
            banner.setVisible(False)
        cid = _component_for_backend("asr", backend)
        if cid:
            component.setVisible(True)
            if component.component_id != cid:
                component.set_component_id(cid)
            else:
                component.refresh()
        else:
            component.setVisible(False)
        section.card.refresh_separators()
        if extra_section is not None:
            extra_section.card.refresh_separators()

    _sync()
    signal = getattr(page, "asr_backend_changed", None)
    if signal is not None:
        signal.connect(lambda value: _sync(value))
    dialog.local_asr_banner = banner
    dialog.local_asr_component = component
    return section


def _build_tts_section(host: QWidget, dialog, claim) -> QWidget | None:
    """语音合成小节（语音对话与语音报时共用合成配置；页面存在即挂出）。"""
    page = getattr(dialog, "voice_chat_page", None)
    if page is None:
        return None
    primary_rows = claim(*TTS_PRIMARY_ROW_KEYS)
    extra_rows = claim(*TTS_EXTRA_ROW_KEYS)
    if not primary_rows:
        return None
    section = SettingsSection("语音合成", primary_rows, host)
    banner = ServiceStatusBanner(dialog.config, parent=section)
    _mount_banner(section, banner)
    component = VoiceComponentStatus(dialog.config, "tts", parent=section)
    _mount_after_banner(section, component)
    extra_section = None
    if extra_rows:
        extra_section = SettingsSection(
            "本地合成服务（高级）", extra_rows, section, advanced=True,
            description=TTS_EXTRA_DESCRIPTION)
        layout = section.layout()
        if layout is not None:
            layout.addWidget(extra_section)

    def _sync(backend=None):
        if backend is None:
            backend = _backend_value(
                dialog, page, "tts_backend_select", "voice_chat_tts_backend", "doubao_cloud")
        local = str(backend or "doubao_cloud") == "gpt_sovits"
        banner.setVisible(local)
        cid = _component_for_backend("tts", backend)
        if cid:
            component.setVisible(True)
            if component.component_id != cid:
                component.set_component_id(cid)
            else:
                component.refresh()
        else:
            component.setVisible(False)
        section.card.refresh_separators()
        if extra_section is not None:
            extra_section.card.refresh_separators()

    def _apply_install_updates(updates):
        # 安装完成后的配置更新：有对应输入框就回填输入框（随「保存并退出」落盘），
        # 没有输入框的键直接写入当前 Config。
        edits = {"voice_chat_tts_service_dir": getattr(page, "tts_service_dir_edit", None)}
        for key, value in (updates or {}).items():
            edit = edits.get(key)
            if edit is not None:
                edit.setText(str(value or ""))
                continue
            try:
                dialog.config.set(key, value)
            except Exception:  # noqa: BLE001 - 回填失败不影响安装结果
                pass

    component.installed.connect(_apply_install_updates)
    _sync()
    signal = getattr(page, "tts_backend_changed", None)
    if signal is not None:
        signal.connect(lambda value: _sync(value))
    dialog.tts_status_banner = banner
    dialog.tts_component = component
    return section


class VoiceChatDomain(QWidget):
    """「语音对话」域页：行为行 + 语音识别 + 语音合成；未激活态只挂启用开关（+报时共用合成）。"""

    def __init__(self, dialog, claim=None):
        super().__init__(dialog)
        self.setObjectName("settingsDomainVoiceChat")
        self._dialog = dialog
        self._active = is_active(FEATURE_ID)
        self._claim = claim if callable(claim) else _fallback_claim(dialog)
        #: 未激活态的启用行（激活态为 ``None``）。
        self.activate_row: SettingRow | None = None
        self.activate_toggle: ToggleSwitch | None = None
        #: 兼容属性：状态条现挂在「语音合成」小节顶部（不再是域页直属）。
        self.status_banner: ServiceStatusBanner | None = None
        self.asr_section: QWidget | None = None
        self.tts_section: QWidget | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(18)
        # 先构造识别/合成小节（无论激活与否都认领行，防掉「待分类」）；顺序不能反：
        # claim 是一次性认领，先认领行为行会把识别/合成行也吞掉，小节就挂不出来。
        asr_section = _build_asr_section(self, dialog, self._claim)
        tts_section = _build_tts_section(self, dialog, self._claim)
        # 行为行也必须经 claim 登记（激活态会挂进本域，未激活态留在页里不挂出——
        # 不登记会掉进「待分类（开发期）」）。
        page = getattr(dialog, "voice_chat_page", None)
        if page is not None:
            self._claim(*list(getattr(page, "rows", {}) or {}))
        self.asr_section = asr_section
        self.tts_section = tts_section
        if self._active:
            rows = self._page_widgets()
            if rows:
                layout.addWidget(SettingsSection(SECTION_TITLE, rows, self))
            if asr_section is not None:
                layout.addWidget(asr_section)
            if tts_section is not None:
                layout.addWidget(tts_section)
        else:
            self.activate_toggle = ToggleSwitch(self)
            # 初值取**盘上的「下次启动」集**（不是本次运行快照）：设置进程必须反映待
            # 生效状态；已勾但还没重启时开关就是开的，说明文字也照实写「重启后生效」。
            self.activate_toggle.setChecked(FEATURE_ID in pending_enabled(dialog.config))
            self.activate_row = SettingRow(
                ACTIVATE_ROW_KEY, ACTIVATE_LABEL, ACTIVATE_HINT, self.activate_toggle
            )
            layout.addWidget(SettingsSection(SECTION_TITLE, [self.activate_row], self))
            # 只开「语音报时」时：合成配置与报时共用，仍需在这里可配。
            if tts_section is not None:
                layout.addWidget(tts_section)
        layout.addStretch(1)

    def bind_features_page(self, page) -> None:
        """与「功能」页接成**同一个开关**：两处改动都落在功能页的 pending 集上。

        两个入口若各存各的状态，同一次保存里两个写者会互相覆盖（功能页按它自己的
        pending 集整值提交）；所以这里不留第二份状态，只做双向显示同步。
        """
        if page is None or self.activate_toggle is None:
            return
        self.activate_toggle.setChecked(FEATURE_ID in page.pending())
        self.activate_toggle.toggled.connect(
            lambda checked: page.set_pending_feature(FEATURE_ID, checked))
        card_toggle = page.feature_toggle(FEATURE_ID)
        if card_toggle is not None:
            card_toggle.toggled.connect(self.activate_toggle.setChecked)

    def _sync_status_banner(self, backend) -> None:
        """本地合成服务状态条只在 gpt_sovits 后端显示（切换即时生效）。"""
        banner = getattr(self, "status_banner", None)
        if banner is None:
            return
        banner.setVisible(str(backend or "doubao_cloud") == "gpt_sovits")

    def _page_widgets(self) -> list[QWidget]:
        """语音对话页的行为显示单元（创建序 = 页内显示序）。页没构造 = 没有行。"""
        page = getattr(self._dialog, "voice_chat_page", None)
        if page is None:
            return []
        builder = getattr(page, "behavior_widgets", None)
        if callable(builder):
            return list(builder())
        builder = getattr(page, "domain_widgets", None)
        if callable(builder):
            return list(builder())
        return list(getattr(page, "rows", {}).values())

    # ------------------------------------------------------------ 保存
    def write_to_config(self, config) -> None:
        """写回本域在本次保存里该写的东西（staged，不自己 save）。"""
        if not self._active:
            # 未激活态：pending 集由功能页在本次保存里统一写回（拨开关时已即时改它），
            # 这里再写一次就是把同一张表交给两个写者——不写。
            return
        page = getattr(self._dialog, "voice_chat_page", None)
        if page is not None:
            writer = getattr(page, "apply_behavior_to_config", None)
            if callable(writer):
                writer()
            else:
                page.apply_to_config()


def _fallback_claim(dialog):
    """独立构造（无对话框 claim）时的兜底认领：直接按行键在 dialog 里找 SettingRow。"""
    def claim(*keys):
        rows = []
        for key in keys:
            row = dialog.findChild(SettingRow, f"settingRow_{key}")
            if row is not None:
                rows.append(row)
        return rows
    return claim


def build_domain(dialog, claim=None) -> QWidget:
    """构造「语音对话」域页内容（由设置对话框调用；保存走对话框的统一写回）。

    ``claim`` 是对话框 ``_rebuild_domain_navigation`` 的认领函数：识别/合成行要从
    ``VoiceChatSettingsPage`` 搬进本域，必须经它登记（防掉「待分类」）。
    """
    return VoiceChatDomain(dialog, claim)


def write_to_config(dialog, config) -> None:
    """对话框保存链入口：把域页的改动写给 ``config``（没有域页时静默跳过）。"""
    domain = getattr(dialog, "voice_chat_domain", None)
    if domain is not None:
        domain.write_to_config(config)
