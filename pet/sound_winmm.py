# -*- coding: utf-8 -*-
"""兼容 re-export：winmm 直放后端实现已迁到 ``realtime_voice_chat.winmm``。

旧 import（``from pet import sound_winmm`` / ``pet.click_sound``）继续可用。
这里把本模块名直接指向核心模块对象（而非复制名字），确保模块级状态
（live pool 表、``default_api`` 补丁、测试清理钩子）全仓只有一份。
"""
from __future__ import annotations

import sys

from realtime_voice_chat import winmm as _winmm

from realtime_voice_chat.winmm import *  # noqa: F401,F403 - 兼容老式 from pet.sound_winmm import X

sys.modules[__name__] = _winmm
