# -*- coding: utf-8 -*-
"""桌宠语音对话适配层（仅保留 Qt 界面页）。

核心能力已迁出为顶层独立包 ``realtime_voice_chat``（只依赖 stdlib + aiohttp）；
本包保留包名以容纳宿主 Qt 设置页/扫码登录对话框，以及避免既有 import 路径大改：
- ``settings_page.py``：语音对话设置页；
- ``danmaku_login_dialog.py``：弹幕扫码登录二维码窗。
装配入口移到 ``pet/voice_factory.py``（注入 Qt 调度器/信号接线/pet.tts_secrets）。
"""
