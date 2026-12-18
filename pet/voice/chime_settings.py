# -*- coding: utf-8 -*-
"""语音报时设置页（现代设置对话框侧栏页）。

配置键（config.py 顶层平铺键）：
    voice_chime_enabled / voice_chime_schedule / voice_chime_custom_times /
    voice_chime_volume / voice_chime_show_bubble / voice_chime_show_quote /
    voice_chime_custom_quotes_zh / voice_chime_custom_quotes_en /
    voice_chime_tts_fallback

**语音引擎不再在本页重复配置**：报时/提醒与语音对话共用「模型与 API → 语音合成」
的引擎（豆包云或本地 GPT-SoVITS）与豆包 API Key。本页只保留一个「去配置」入口，
发 ``open_tts_settings_requested`` 信号交给对话框跳转。

自含 QWidget 页，提供 apply_to_config，由 modern_settings_dialog.py 注册为侧边栏
「语音」总域下的「语音报时」分组并参与 _write_config 保存。
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..modern_settings_dialog import (
    BrowserSpinBox,
    SettingRow,
    SettingsSection,
    ToggleSwitch,
)
from ..settings_widgets import ModernSelect
from ..voice_chime import (
    DEFAULT_SHOW_BUBBLE,
    DEFAULT_SHOW_QUOTE,
    DEFAULT_TTS_FALLBACK,
    DEFAULT_VOLUME,
    SCHEDULE_KEYS,
    SCHEDULE_LABELS,
    clean_flag,
    clean_schedule,
    clean_volume,
)


class VoiceChimeSettingsPage(QWidget):
    """自含语音报时设置页（仅行为开关；引擎配置在「模型与 API → 语音合成」）。"""

    # 用户点击「试听」时发出（payload: 当前试听文案，空串表示按当前时间组装）
    preview_requested = Signal(str)
    # 用户点击「去配置」时发出（对话框据此跳到「模型与 API → 语音合成」）
    open_tts_settings_requested = Signal()

    def __init__(self, config, parent: QWidget | None = None):
        super().__init__(parent)
        self.config = config

        # ---- 基础设置 ----
        self.enabled_check = ToggleSwitch(self)
        self.enabled_check.setChecked(bool(self.config.get("voice_chime_enabled", False)))

        # ---- 调度 ----
        self.schedule_select = ModernSelect(self, width=170)
        for key in SCHEDULE_KEYS:
            self.schedule_select.addItem(SCHEDULE_LABELS[key], key)
        self.schedule_select.setCurrentData(clean_schedule(self.config.get("voice_chime_schedule", "hourly")))

        self.custom_edit = QLineEdit(self)
        self.custom_edit.setText(str(self.config.get("voice_chime_custom_times", "") or ""))
        self.custom_edit.setPlaceholderText("如 08:30, 12:00, 23:59（逗号分隔）")
        self.schedule_select.currentIndexChanged.connect(self._refresh_custom_enabled)

        # ---- 合成引擎（跳转到共享设置）----
        self.engine_info_btn = QPushButton("去配置", self)
        self.engine_info_btn.setToolTip("打开「模型与 API → 语音合成」配置豆包 Key 或本地 GPT-SoVITS")
        self.engine_info_btn.clicked.connect(self.open_tts_settings_requested.emit)

        self.fallback_check = ToggleSwitch(self)
        self.fallback_check.setChecked(
            clean_flag(
                self.config.get("voice_chime_tts_fallback", DEFAULT_TTS_FALLBACK),
                DEFAULT_TTS_FALLBACK,
            )
        )

        # ---- 语音 ----
        # 音量/数字一律走纯逻辑层清洗：config.json 被手改成非法值时回落默认值，
        # 绝不让设置页在构造期抛异常把用户挡在设置界面之外。
        self.volume_spin = BrowserSpinBox(self)
        self.volume_spin.setRange(0, 100)
        self.volume_spin.setSuffix(" %")
        self.volume_spin.setValue(clean_volume(self.config.get("voice_chime_volume", DEFAULT_VOLUME)))

        self.bubble_check = ToggleSwitch(self)
        self.bubble_check.setChecked(bool(self.config.get("voice_chime_show_bubble", DEFAULT_SHOW_BUBBLE)))

        self.quote_check = ToggleSwitch(self)
        self.quote_check.setChecked(bool(self.config.get("voice_chime_show_quote", DEFAULT_SHOW_QUOTE)))

        # ---- 自定义台词/歌词（一行一条；留空回退内置库）----
        self.custom_zh_edit = QPlainTextEdit(self)
        self.custom_zh_edit.setMinimumSize(280, 56)
        self.custom_zh_edit.setMaximumHeight(90)
        self.custom_zh_edit.setPlaceholderText(
            "每行一条，例如：\n又是元气满满的一天～\n该起来喝口水、动一动啦。"
        )
        self.custom_zh_edit.setPlainText(str(self.config.get("voice_chime_custom_quotes_zh", "") or ""))

        self.custom_en_edit = QPlainTextEdit(self)
        self.custom_en_edit.setMinimumSize(280, 56)
        self.custom_en_edit.setMaximumHeight(90)
        self.custom_en_edit.setPlaceholderText(
            "One quote per line, e.g.\nTake a short break and stretch.\nYou've got this!"
        )
        self.custom_en_edit.setPlainText(str(self.config.get("voice_chime_custom_quotes_en", "") or ""))

        self.preview_btn = QPushButton("立即试听", self)
        self.preview_btn.setToolTip("按当前配置立即播报一句报时+台词（无需等待报时点）")
        self.preview_btn.clicked.connect(self._on_preview_clicked)

        # ---- Layout ----
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(18)

        root.addWidget(
            SettingsSection(
                "基础设置",
                [
                    SettingRow("voice_chime_enabled", "启用语音报时", "到点念一句时间。免打扰期间不出声，气泡照旧攒着。", self.enabled_check),
                    SettingRow("voice_chime_schedule", "报时频率", "多久报一次。", self.schedule_select),
                    SettingRow("voice_chime_custom_times", "自定义时间点", "选了「自定义时间点」才生效。", self.custom_edit),
                ],
                self,
            )
        )

        root.addWidget(
            SettingsSection(
                "合成引擎",
                [
                    SettingRow(
                        "voice_chime_engine_info",
                        "语音引擎",
                        "报时/提醒与语音对话共用「模型与 API → 语音合成」的引擎（豆包云或本地语音）。",
                        self.engine_info_btn,
                    ),
                    SettingRow(
                        "voice_chime_tts_fallback",
                        "失败自动回退",
                        "这套不行就换另一套，都不行只出气泡。",
                        self.fallback_check,
                    ),
                ],
                self,
            )
        )

        root.addWidget(
            SettingsSection(
                "语音",
                [
                    SettingRow("voice_chime_volume", "音量", "报时的声音大小。", self.volume_spin),
                    SettingRow("voice_chime_show_bubble", "报时气泡", "报时时在头顶显示文字。", self.bubble_check),
                    SettingRow("voice_chime_show_quote", "台词/歌词", "顺带念一句台词，每天整套换新。", self.quote_check),
                    SettingRow("voice_chime_preview", "立即试听", "马上按当前配置念一句。", self.preview_btn),
                ],
                self,
            )
        )

        root.addWidget(
            SettingsSection(
                "台词/歌词",
                [
                    SettingRow(
                        "voice_chime_custom_quotes_zh",
                        "自定义台词/歌词（中文）",
                        "每行一条；填了替换内置，中文音色用。",
                        self.custom_zh_edit,
                        stacked=True,
                    ),
                    SettingRow(
                        "voice_chime_custom_quotes_en",
                        "自定义台词/歌词（英文）",
                        "每行一条；填了替换内置，英文音色用。",
                        self.custom_en_edit,
                        stacked=True,
                    ),
                ],
                self,
            )
        )

        self._refresh_custom_enabled()

    # ------------------------------------------------------------ 交互
    def _on_preview_clicked(self) -> None:
        # 先落盘当前控件值，再发试听信号（服务端按最新配置合成播放）
        self.apply_to_config()
        self.preview_requested.emit("")

    def _refresh_custom_enabled(self) -> None:
        is_custom = self.schedule_select.currentData() == "custom"
        self.custom_edit.setEnabled(is_custom)

    def refresh_backend_rows(self) -> None:
        """兼容旧对话框调用：引擎行已收敛为固定入口，无需再编排折叠。"""
        return None

    # ------------------------------------------------------------ 配置读写
    def apply_to_config(self) -> None:
        """把控件值合并写回 config（只写本页行为键；引擎配置由共享设置页负责）。"""
        if self.config is None:
            return
        self.config.set("voice_chime_enabled", self.enabled_check.isChecked())
        self.config.set("voice_chime_schedule", self.schedule_select.currentData() or "hourly")
        self.config.set("voice_chime_custom_times", self.custom_edit.text().strip())
        self.config.set("voice_chime_volume", self.volume_spin.value())
        self.config.set("voice_chime_show_bubble", self.bubble_check.isChecked())
        self.config.set("voice_chime_show_quote", self.quote_check.isChecked())
        self.config.set("voice_chime_custom_quotes_zh", self.custom_zh_edit.toPlainText().strip())
        self.config.set("voice_chime_custom_quotes_en", self.custom_en_edit.toPlainText().strip())
        self.config.set("voice_chime_tts_fallback", self.fallback_check.isChecked())
