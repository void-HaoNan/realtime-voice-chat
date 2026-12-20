# -*- coding: utf-8 -*-
"""对话服务商模板（纯数据，无 Qt / 无 pet.chat 依赖）。

首次向导与设置「模型与 API → 对话模型」的新建服务商共用同一份模板，避免两处
各写一套默认地址与模型。
"""
from __future__ import annotations

DEFAULT_CHAT_PATH = "/v1/chat/completions"

#: 服务商模板。先选模板再填字段；DeepSeek 为默认（与 Config 出厂默认一致）。
PROVIDER_TEMPLATES = (
    {
        "id": "deepseek",
        "label": "DeepSeek（推荐）",
        "description": "默认模板：DeepSeek 官方 API，模型 DeepSeek-V4.1-Flash（deepseek-flash）。",
        "name": "DeepSeek",
        "base_url": "https://api.deepseek.com",
        "chat_path": DEFAULT_CHAT_PATH,
        "model": "deepseek-flash",
    },
    {
        "id": "openai",
        "label": "OpenAI 兼容",
        "description": "OpenAI 官方或兼容 Chat Completions 协议的服务；下一步可修改地址与模型。",
        "name": "OpenAI 兼容",
        "base_url": "https://api.openai.com",
        "chat_path": DEFAULT_CHAT_PATH,
        "model": "gpt-4o-mini",
    },
    {
        "id": "custom",
        "label": "自定义 / 其他 OpenAI 兼容服务",
        "description": "中转站、本地网关或其它 OpenAI 兼容服务：请自行填写名称、API 地址与模型。",
        "name": "自定义服务",
        "base_url": "",
        "chat_path": DEFAULT_CHAT_PATH,
        "model": "",
    },
)
DEFAULT_TEMPLATE_ID = "deepseek"
TEMPLATES_BY_ID = {item["id"]: item for item in PROVIDER_TEMPLATES}

#: 设置页「新建服务商」菜单里的短标题（与向导卡片标题同源）。
TEMPLATE_CARD_TITLES = {
    "deepseek": "DeepSeek",
    "openai": "OpenAI 兼容",
    "custom": "自定义",
}


def template_by_id(template_id) -> dict:
    """按 id 取模板；未知 id 回落默认模板（不抛异常）。"""
    return TEMPLATES_BY_ID.get(str(template_id or ""), TEMPLATES_BY_ID[DEFAULT_TEMPLATE_ID])
