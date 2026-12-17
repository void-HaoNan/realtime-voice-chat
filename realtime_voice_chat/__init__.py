# -*- coding: utf-8 -*-
"""实时语音聊天核心包（独立于桌宠 GUI 与宿主配置）。

定位：产品核心是「实时语音聊天」能力（麦 → 端点 → ASR → LLM → 分句 → TTS → 播放，
外加直播弹幕采集/仲裁），桌宠只是其中一个输出形象/宿主适配器。

依赖红线
--------
- 只依赖 Python 标准库 + aiohttp（aiohttp 惰性在 ASR/弹幕会话线程内导入）；
- 不 import PySide6 / pet.*：Qt 事件泵、ChatService 信号接线、密钥存储、
  宿主配置读取与构建都通过注入（协议）由适配器提供：
  * ``scheduler``：``start(interval_ms, callback) / stop()``，默认
    :class:`realtime_voice_chat.scheduler.ThreadScheduler`（stdlib 线程，headless 可用）；
    桌宠适配器注入 QTimer 实现，保证回调落主线程；
  * ``connect_chat(chat, on_delta, on_finished, on_error)``：接线 ChatService 信号；
    默认按鸭子类型 ``signal.connect(slot)``，Qt 适配器注入 QueuedConnection 接线；
  * ``secrets``：``get/set/persisted/clear`` 协议，桌宠适配器传 ``pet.tts_secrets``；
  * 配置对象与聊天天/合成/播放实现均由调用方构造后传入。
- 顶层保持轻 import：重依赖（aiohttp、ctypes 声卡等）惰性到使用点。

模块
----
音频链路：mic / endpoint / asr / tts / tts_service / player / winmm / barge_in；
编排：service / context / arbiter / relevance / hwprobe；
直播弹幕：danmaku_source / danmaku_login / douyinlive_service；
纯工具：scheduler（线程泵）、speech_text（口语清洗/断句词边界）、secrets（密钥协议）。

宿主适配器在 ``pet/``：``pet/voice_factory.py``（装配 + Qt 注入）、
``pet/voice_chat/settings_page.py`` 与 ``pet/voice_chat/danmaku_login_dialog.py``
（Qt 设置界面）保留在 ``pet.voice_chat`` 包内。
"""
