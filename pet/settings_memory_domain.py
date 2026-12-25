# -*- coding: utf-8 -*-
"""设置页「记忆」独立侧栏域（2026-12-19 信息架构改版，Q6 A）。

**为什么独立成域**：记忆原本挂在「AI 与对话」域末尾，用户要翻到该域最下面才找得到；
用户指令（Q6 A）把它迁出成独立侧栏域，一步直达。行仍由 ``_AiSettingsPage`` 构造
（``chat_memory_enabled`` / ``chat_memory_auto_extract`` / ``chat_memory_extract_interval``
/ ``memory_semantic_enabled`` / ``chat_memory_external_write`` / ``chat_memory_manage``），
本域只做认领与装配；保存仍走 ``ai_page.save()``，不新增写回路径。

**两态**：``include_ai=False``（no-chat 打包变体）时没有 AI 页、也没有这些行，
:func:`build_domain` 返回 ``None``，侧栏自动隐藏本域。

**文案口径**：记忆按角色分别存在本机，不上传；管理入口就是「查看与管理…」对话框
（四层分组 / 关键词与语义搜索 / 导出导入文件 / 归档与恢复 / 改层 / 彻底删除 / 清空）。
语义召回与外部内容写入开关如实说明退化与隔离口径。
"""

from __future__ import annotations

from PySide6.QtWidgets import QVBoxLayout, QWidget

from .settings_widgets import SettingsSection

SECTION_TITLE = "记忆"

ROW_KEYS = (
    "chat_memory_enabled",
    "chat_memory_auto_extract",
    "chat_memory_extract_interval",
    "memory_semantic_enabled",
    "chat_memory_external_write",
    "voice_chat_memory_enabled",
    "chat_memory_manage",
)

#: 域页唯一分组的说明：说清「按角色 / 本机 / 管理入口」三件事，并点明两个新开关的边界。
DESCRIPTION = (
    "按角色存在本机；支持语义召回，外部内容单独存放。"
    "「查看与管理」可搜索、导出/导入、归档恢复。"
)


class MemoryDomain(QWidget):
    """「记忆」域页：一张平卡装下记忆相关设置行，不再挂在「AI 与对话」域。"""

    def __init__(self, dialog, rows: list[QWidget]):
        super().__init__(dialog)
        self.setObjectName("settingsDomainMemory")
        self._dialog = dialog
        self.rows = list(rows)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(18)
        if self.rows:
            self.section = SettingsSection(
                SECTION_TITLE, self.rows, self, description=DESCRIPTION)
            layout.addWidget(self.section)
        else:
            self.section = None
        layout.addStretch(1)


def build_domain(dialog, claim) -> QWidget | None:
    """构造「记忆」域页内容；没有 AI 页或行不存在时返回 ``None``（侧栏自动隐藏）。"""
    if getattr(dialog, "ai_page", None) is None:
        return None
    rows = claim(*ROW_KEYS)
    if not rows:
        return None
    # 「语音对话记忆」只在语音对话模块激活时生效（ai_page.save 也按同一闸写回）：
    # 未激活时行照常 claim（防掉「待分类」），但不挂进记忆域，避免出现拨了不落盘的
    # 死开关。
    from . import feature_activation as _fa

    if not _fa.is_active("voice_chat"):
        rows = [row for row in rows
                if row.objectName() != "settingRow_voice_chat_memory_enabled"]
        if not rows:
            return None
    return MemoryDomain(dialog, rows)
