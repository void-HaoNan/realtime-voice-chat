# -*- coding: utf-8 -*-
"""Config 键白名单收口测试（批3 子项3）。

pet/config.py 里 __init__ 的默认值 dict（约 498-566 行）与 reload() 的白名单
元组（约 656-691 行）是两份独立维护的键列表。本测试把现状文档化并加护栏：

实测两集合**不一致**（现状文档化，不修产品代码）：
- 默认值 dict 共 80 键；reload 白名单共 75 键。
- 差异 = 默认值多出 4 键：{version, proactive_screen, agent_link, chat}。
  这 4 键在 reload() 里走专门路径（version 末尾强制回写 4；
  proactive_screen / agent_link / chat 分别经 _merge_*_data 合并），
  不属于普通白名单键，故不并入白名单元组。

护栏语义（新增键漏登记立即红）：
- 默认值键 - 特例键 ⊆ 真实白名单（默认值加键而白名单漏登记 → 失败）；
- 真实白名单 ⊆ 默认值键（白名单出现孤儿键 → 失败）；
- 两集合与显式快照一致（现状文档化，改键必须同步改快照）。
"""

from __future__ import annotations

import inspect
import json
import re

import pytest

from pet import config as config_mod
from pet.config import Config

# reload() 白名单键集合现状快照（与 pet/config.py reload() 的
# "for key in (...)" 元组一致；任何增删必须同步更新本快照）。
RELOAD_WHITELIST_SNAPSHOT = frozenset(
    {
        "agent_cost_enabled",
        "allow_cross_screen",
        "anim_menu_stay_open",
        "animation_gap_seconds",
        "auto_hide_fullscreen",
        "autostart_wanted",
        "character",
        "character_aliases",
        "character_profiles",
        "chat_always_on_top",
        "chat_background",
        "chat_background_fill",
        "chat_background_opacity",
        "chat_bg_crops",
        "chat_follow_pet",
        "chat_memory_auto_extract",
        "chat_memory_extract_interval",
        "chat_memory_enabled",
        "chat_reply_voice_enabled",
        "chat_ui_style",
        "click_show_self_talk",
        "click_sound_enabled",
        "click_sound_pack",
        "click_sound_volume",
        "collision_enabled",
        "collision_friction",
        "collision_impulse_cap",
        "collision_mass_scale",
        "collision_restitution",
        "collision_sound_enabled",
        "collision_sound_volume",
        "context_menu_appearance",
        "context_menu_layout",
        "cursor_hidden_passthrough",
        "dialogue_last_scope",
        "dialogue_mode",
        "dialogue_phrases",
        "divination_enabled",
        "divination_hint",
        "divination_speak",
        "divination_state",
        "drag_physics",
        "drop_gravity",
        "edge_probe_enabled",
        "experimental_shared_decode",
        "facing",
        "feature_activation",
        "ffmpeg_recycle_minutes",
        "first_frame_cache_max_mb",
        "golden_spin_direct",
        "golden_spin_on_click",
        # 全局快捷键（进程级；空串 = 不绑）
        "hotkey_open_chat",
        "hotkey_look_screen",
        "hotkey_screen_capture",
        # 实时语音对话的热键（蓝图 §5.1；动作键 voice_chat_toggle）
        "hotkey_voice_chat",
        "harness_autostart",
        "harness_launch_target",
        "idle_low_fps_enabled",
        "idle_low_fps_threshold",
        "lock_position",
        "media_prewarm",
        "mem_min_size_mb",
        "mem_skip_foreground",
        "menu_easter_egg",
        "modern_chat_background",
        "modern_chat_background_fill",
        "modern_chat_background_opacity",
        "modern_chat_card_opacity",
        "mouse_through",
        "no_move",
        "on_top",
        "pet_opacity",
        # 主音量（进程级全局键，0–100；右键「音量」子菜单与「语音对话」域基础设置行）
        "pet_volume",
        "playback_speed",
        "pnpm_bin",
        "predict_prewarm_lead_ms",
        "quick_launch_apps",
        "quiet_also_on_fullscreen",
        "quiet_minutes_default",
        "bubble_text_scale",
        # 2026-10-22 场景扮演 3 键（每宠键；默认关 / 场景与人物留空）
        "roleplay_cast",
        "roleplay_enabled",
        "roleplay_scene",
        "rx",
        "ry",
        "scale",
        "screen_name",
        "self_talk_bubble_style",
        "self_talk_duration_seconds",
        "self_talk_enabled",
        "self_talk_image_chance",
        "self_talk_image_dir",
        "self_talk_image_scale",
        "self_talk_max_interval",
        "self_talk_min_interval",
        "self_talk_speak_enabled",
        "self_talk_texts",
        "self_talk_voice_precache_enabled",
        "settings_process_isolation",
        "shift_drag",
        "show_dock_icon",
        "slingshot_enabled",
        "spawn_inherit_size",
        "spawn_scale",
        "stream_capture_mode",
        "system_notifications_enabled",
        "throw_strength",
        "todo_reminder_enabled",
        "todo_reminder_lead_minutes",
        "todo_reminder_speak",
        "user_customized",
        # 实时语音对话 19 键（蓝图 §5.1；全部进程级全局键）
        "voice_chat_enabled",
        "voice_chat_asr_backend",
        "voice_chat_asr_url",
        "voice_chat_asr_language",
    "voice_chat_asr_service_dir",
    "voice_chat_asr_autostart",
    "voice_chat_asr_model_dir",
    "voice_chat_asr_device",
        "voice_chat_asr_service_dir",
        "voice_chat_asr_autostart",
        "voice_chat_asr_model_dir",
        "voice_chat_asr_device",
        "voice_chat_tts_backend",
        "voice_chat_tts_url",
        "voice_chat_tts_model_gpt",
        "voice_chat_tts_model_sovits",
        "voice_chat_tts_ref_audio",
        "voice_chat_tts_ref_text",
        "voice_chat_tts_language",
        "voice_chat_tts_voice",
        "voice_chat_tts_autostart",
        "voice_chat_tts_service_dir",
        # 显卡探测缓存 4 键（蓝图 §4.5；factory 首次构建后台探测写入一次）
        "voice_chat_hw_gpu_name",
        "voice_chat_hw_vram_mb",
        "voice_chat_hw_local_recommended",
        "voice_chat_hw_nvidia50",
        "voice_chat_input_device",
        "voice_chat_output_device",
        "voice_chat_interrupt_enabled",
        "voice_chat_bubble_enabled",
        "voice_chat_endpoint_short_ms",
        "voice_chat_endpoint_long_ms",
        "voice_chat_endpoint_rms",
        # 直播弹幕 5 键（蓝图 §5.1；cookie 走 keyring，不进 config）
        "voice_chat_danmaku_enabled",
        "voice_chat_danmaku_platform",
        "voice_chat_danmaku_room_id",
        "voice_chat_danmaku_bili_room_id",
        "voice_chat_danmaku_douyin_live_id",
        "voice_chat_danmaku_cli_path",
        "voice_chat_danmaku_douyinlive_dir",
        "voice_chat_danmaku_batch_window_ms",
        "voice_chat_danmaku_cooldown_ms",
        "voice_chat_danmaku_speak",
        "voice_chat_startup_dialog_seen",
        "voice_chime_custom_quotes_en",
        "voice_chime_custom_quotes_zh",
        "voice_chime_custom_times",
        "voice_chime_doubao_pitch",
        "voice_chime_doubao_speaker",
        "voice_chime_enabled",
        "voice_chime_mimo_model",
        "voice_chime_mimo_style",
        "voice_chime_mimo_voice",
        "voice_chime_pitch",
        "voice_chime_rate",
        "voice_chime_sapi_rate",
        "voice_chime_sapi_voice",
        "voice_chime_schedule",
        "voice_chime_show_bubble",
        "voice_chime_show_quote",
        "voice_chime_tts_backend",
        "voice_chime_tts_fallback",
        "festival_birthday",
        "festival_custom_quotes_cn",
        "festival_custom_quotes_west",
        "festival_reminder_animation",
        "festival_reminder_cn",
        "festival_reminder_count",
        "festival_reminder_enabled",
        "festival_reminder_mode",
        "festival_reminder_show_quote",
        "festival_reminder_solar_terms",
        "festival_reminder_speak",
        "festival_reminder_times",
        "festival_reminder_west",
        "voice_chime_custom_quotes_en",
        "voice_chime_custom_quotes_zh",
        "voice_chime_voice",
        "voice_chime_volume",
        "weather_city",
        "weather_city_codes",
        "weather_city_list",
        "weather_enabled",
    }
)

# 默认值 dict 里不走普通白名单、由 reload() 专门路径处理的键（现状文档化）。
# 2026-09-19 加入 file_interpret（拖文件解读，嵌套 dict 走 _merge_ 专门路径）。
SPECIAL_CASED_KEYS = frozenset({"version", "proactive_screen", "agent_link", "chat", "file_interpret"})

# 默认值 dict 键集合现状快照 = 白名单 ∪ 特例键。
# 2026-09-22 加入点击台词朗读 / 台词本地语音预缓存 / 自言自语配图概率 3 键
# （self_talk_speak_enabled、self_talk_voice_precache_enabled、self_talk_image_chance）。
# 2026-10-07 深夜批次再加：天气 3（weather_enabled/weather_city/weather_city_list）、
# 免打扰 2（quiet_minutes_default/quiet_also_on_fullscreen）、回收内存 2
# （mem_skip_foreground/mem_min_size_mb）、动画菜单 1（anim_menu_stay_open）。
# 后实测（2026-10-07 夜间整合后复测）：白名单字面量 139 + 特例 5 = 144。
# 2026-10-13 加语音报时合成后端 9 键（tts_backend / tts_fallback / mimo_model /
# mimo_voice / mimo_style / sapi_voice / sapi_rate / doubao_speaker / doubao_pitch，
# 随 provider 注册表一起进来），白名单 151。
# 2026-10-14 补登记节日提醒 2 键（festival_reminder_animation / festival_birthday）：
# 它们随「节日动画 + 我的生日」一起进来时**漏登在 config.py 的默认 dict 与白名单里**
# （设置页有行、config 没键），于是本轮把它们渲染出来后被
# `test_settings_default_marks` 的「冻结集」抓到——补齐后白名单 153。
# 2026-10-18 加待办语音播报 1 键（todo_reminder_speak，默认 False：复用语音报时的
# 音频通道，不新增语速/音色/音量键），白名单 154。
# 2026-10-20 加助手回复朗读 1 键（chat_reply_voice_enabled，默认 False：同样复用
# 语音报时的音频通道，只念对话不念歌词），白名单 155。
# 2026-10-21 加功能模块激活 1 键（feature_activation，默认 None=未判定，由
# pet/feature_activation 一次性迁移写回 {version, enabled}；NULL 接受键），白名单 156。
# 2026-10-22 加对话全局记忆 1 键（chat_memory_enabled，默认 True：档 A 手动钉记忆的
# 注入总开关；非 NULL 接受键，盘上显式 null 回退默认），白名单 157。
# 2026-10-22 加记忆自动提炼 1 键（chat_memory_auto_extract，默认 True：档 B 回复后
# 静默提炼，关 = 只保留手动钉；非 NULL 接受键），白名单 158。
# 2026-10-21 加提炼频率 1 键（chat_memory_extract_interval，默认 5=每 5 轮提炼
# 一次；共创者定稿的 token 成本闸），白名单 159。
# 2026-10-22 加场景扮演 3 键（roleplay_enabled / roleplay_scene / roleplay_cast；
# 每宠键，默认关/空），白名单 162。
# 2026-12-17 加实时语音对话 + 直播弹幕 25 键（voice_chat_* 24 + hotkey_voice_chat 1，
# 蓝图 §5.1 定稿；全部进程级全局键，默认关/云后端/设备 -1）。白名单 169 → 194
# （按 `RELOAD_WHITELIST_SNAPSHOT` 的实测字面量计；上面历次注释末值 162 是更早口径，
# 与本批无关，这里按真实字面量校正）。
# 2026-12-17 加本地 TTS 服务生命周期 2 键（voice_chat_tts_autostart 默认 True /
# _tts_service_dir 默认 ""，蓝图 §3.85：随桌宠启停 GPT-SoVITS、空 = 不管理本地
# 服务），白名单 194 → 196。
# 2026-12-17 **退役减去 14 键**（灵动岛物理删除）：dynamic_island / island_metrics /
# island_network_enabled / network_probe_interval_seconds / network_info_menu_enabled /
# spawn_inherit_dynamic_island / click_show_balance / balance_refresh_minutes /
# balance_tier_labels_mode / balance_tier_label_peak / balance_tier_label_idle /
# balance_tier_color_enabled / game_fps_target_mode / game_fps_process。
# 音乐相关 9 键在音乐模块删除批次另行扣除（见下方 DEFAULTS_SNAPSHOT 的两笔校准）。
# 2026-12-17 加桌宠主音量 1 键（pet_volume，默认 100=满音量；winmm 设备级音量，
# 右键「音量」子菜单 + 「语音对话」域基础设置行），白名单实测 173 → 174。
DEFAULTS_SNAPSHOT = RELOAD_WHITELIST_SNAPSHOT | SPECIAL_CASED_KEYS


def _actual_reload_whitelist() -> frozenset:
    """测试探针：从 config.py 源码提取 reload() 白名单元组的真实键集合。

    白名单是 reload() 方法内的字面量，运行期无法经实例访问，故用
    inspect.getsource + 正则提取。格式变更导致提取失败时以明确信息
    失败（提示同步更新本探针），而不是静默放行。
    """
    reload_src = inspect.getsource(config_mod.Config.reload)
    m = re.search(r"for key in \((.*?)\):\n", reload_src, re.S)
    assert m, "从 reload() 源码找不到白名单元组，请检查 config.py 的白名单格式"
    return frozenset(re.findall(r'"([a-zA-Z0-9_]+)"', m.group(1)))


def _actual_defaults_keys(tmp_path) -> frozenset:
    """运行期默认值键集合：无配置文件时 Config.data 即默认值 dict 的键。"""
    cfg = Config(base=tmp_path)
    return frozenset(cfg.data)


def test_defaults_snapshot_matches_current(tmp_path):
    """默认值 dict 键集合 == 显式快照（现状文档化；新增键不改快照立即红）。"""
    assert _actual_defaults_keys(tmp_path) == DEFAULTS_SNAPSHOT


def test_reload_whitelist_snapshot_matches_current():
    """reload 白名单真实字面量 == 显式快照（现状文档化）。"""
    assert _actual_reload_whitelist() == RELOAD_WHITELIST_SNAPSHOT


def test_every_defaults_key_is_whitelisted_or_special_cased(tmp_path):
    """核心护栏：默认值 dict 新增键必须登记白名单（或列入特例集），否则立即红。"""
    defaults = _actual_defaults_keys(tmp_path)
    whitelist = _actual_reload_whitelist()
    assert defaults - SPECIAL_CASED_KEYS <= whitelist


def test_whitelist_has_no_orphan_keys(tmp_path):
    """白名单键都必须存在于默认值 dict（无孤儿白名单键）。"""
    defaults = _actual_defaults_keys(tmp_path)
    assert _actual_reload_whitelist() <= defaults


def test_special_cased_keys_are_the_only_difference(tmp_path):
    """默认值与白名单的差集恰好是文档化的特例键（特例集不得悄悄扩大/缩小）。"""
    defaults = _actual_defaults_keys(tmp_path)
    whitelist = _actual_reload_whitelist()
    assert defaults - whitelist == SPECIAL_CASED_KEYS
    assert whitelist - defaults == frozenset()


# --------------------------------------- 实时语音对话 + 直播弹幕（蓝图 §5.1）
# 27 个**进程级全局键**（不进 PER_SLOT_SETTING_KEYS：麦克风/播放/后端都是单份，
# 每宠各存一份就是双真值）。默认值必须让"未启用"时与改动前逐位相同：
# 总开关关、弹幕平台 off、设备 -1（系统默认）、热键空（不抢系统键）、本地 TTS
# 服务目录空（= 不管理任何本地进程；蓝图 §3.85）。
VOICE_CHAT_KEYS = frozenset({
    "voice_chat_enabled",
    "voice_chat_asr_backend",
    "voice_chat_asr_url",
    "voice_chat_asr_language",
    "voice_chat_tts_backend",
    "voice_chat_tts_url",
    "voice_chat_tts_model_gpt",
    "voice_chat_tts_model_sovits",
    "voice_chat_tts_ref_audio",
    "voice_chat_tts_ref_text",
    "voice_chat_tts_language",
    "voice_chat_tts_voice",
    "voice_chat_tts_autostart",
    "voice_chat_tts_service_dir",
    "voice_chat_hw_gpu_name",
    "voice_chat_hw_vram_mb",
    "voice_chat_hw_local_recommended",
    "voice_chat_hw_nvidia50",
    "voice_chat_input_device",
    "voice_chat_output_device",
    "voice_chat_interrupt_enabled",
    "voice_chat_bubble_enabled",
    "voice_chat_endpoint_short_ms",
    "voice_chat_endpoint_long_ms",
    "voice_chat_endpoint_rms",
    "hotkey_voice_chat",
    "voice_chat_danmaku_enabled",
    "voice_chat_danmaku_platform",
    "voice_chat_danmaku_room_id",
    "voice_chat_danmaku_bili_room_id",
    "voice_chat_danmaku_douyin_live_id",
    "voice_chat_danmaku_cli_path",
    "voice_chat_danmaku_douyinlive_dir",
    "voice_chat_danmaku_batch_window_ms",
    "voice_chat_danmaku_cooldown_ms",
    "voice_chat_danmaku_speak",
    "voice_chat_startup_dialog_seen",
})


def test_voice_chat_keys_default_to_inert_values(tmp_path):
    """默认值钉死：新装/升级都没开任何东西，也不会去连不存在的本地服务。"""
    cfg = Config(base=tmp_path)
    assert VOICE_CHAT_KEYS <= set(cfg.data)

    assert cfg.data["voice_chat_enabled"] is False
    # 后端默认豆包云：本机不保证装了 GPT-SoVITS / Qwen3-ASR，本地服务不可用时
    # 默认值也不能让开关一开就撞死。
    assert cfg.data["voice_chat_asr_backend"] == "doubao_cloud"
    assert cfg.data["voice_chat_tts_backend"] == "doubao_cloud"
    # GPT-SoVITS api_v2.py 的默认端口（蓝图 §3.5）
    assert cfg.data["voice_chat_tts_url"] == "http://127.0.0.1:9880"
    assert cfg.data["voice_chat_asr_url"] == ""
    assert cfg.data["voice_chat_tts_model_gpt"] == ""
    assert cfg.data["voice_chat_tts_model_sovits"] == ""
    assert cfg.data["voice_chat_tts_ref_audio"] == ""
    assert cfg.data["voice_chat_tts_ref_text"] == ""
    # 中文对话是本项目的既定口径（方向文档 §6）
    assert cfg.data["voice_chat_asr_language"] == "zh"
    assert cfg.data["voice_chat_tts_language"] == "zh"
    assert cfg.data["voice_chat_tts_voice"] == ""
    # 本地 TTS 服务（蓝图 §3.85）：目录空 = 不管理任何本地进程——升级用户即使
    # autostart 默认 True 也不会凭空起进程；该标志只对「已配目录 + gpt_sovits」生效。
    assert cfg.data["voice_chat_tts_autostart"] is True
    assert cfg.data["voice_chat_tts_service_dir"] == ""
    # -1 = 系统默认设备（不绑定具体设备序号）
    assert cfg.data["voice_chat_input_device"] == -1
    assert cfg.data["voice_chat_output_device"] == -1
    assert cfg.data["voice_chat_interrupt_enabled"] is True
    assert cfg.data["voice_chat_bubble_enabled"] is True
    # 端点参数与 pet/voice_chat/service.py 的构造默认一致（160/450/300）
    assert cfg.data["voice_chat_endpoint_short_ms"] == 160
    assert cfg.data["voice_chat_endpoint_long_ms"] == 450
    assert cfg.data["voice_chat_endpoint_rms"] == 300
    # 空串 = 未绑定（不注册任何系统级热键）
    assert cfg.data["hotkey_voice_chat"] == ""
    # 弹幕默认关、平台 off、房间号空
    assert cfg.data["voice_chat_danmaku_enabled"] is False
    assert cfg.data["voice_chat_danmaku_platform"] == "off"
    assert cfg.data["voice_chat_danmaku_room_id"] == ""
    assert cfg.data["voice_chat_danmaku_bili_room_id"] == ""
    assert cfg.data["voice_chat_danmaku_douyin_live_id"] == ""
    assert cfg.data["voice_chat_danmaku_cli_path"] == ""
    assert cfg.data["voice_chat_danmaku_batch_window_ms"] == 2000
    assert cfg.data["voice_chat_danmaku_cooldown_ms"] == 3000
    # 弹幕是否朗读默认开（S2 消费）；启动进度弹窗首启标记默认未见
    assert cfg.data["voice_chat_danmaku_speak"] is True
    assert cfg.data["voice_chat_startup_dialog_seen"] is False


def test_dirty_voice_chat_keys_are_normalized(tmp_path):
    """手改 config.json 的脏值（字符串布尔/容器/非数值）必须落回默认或区间内。"""
    _write_config(tmp_path, {
        "version": 4,
        "voice_chat_enabled": "false",
        "voice_chat_asr_backend": [1, 2],
        "voice_chat_tts_backend": "nope",
        "voice_chat_asr_language": {"a": 1},
        "voice_chat_tts_language": "",
        "voice_chat_tts_url": 42,
        "voice_chat_tts_voice": ["x"],
        "voice_chat_tts_autostart": "false",
        "voice_chat_tts_service_dir": 123,
        "voice_chat_input_device": "mic",
        "voice_chat_output_device": -9,
        "voice_chat_interrupt_enabled": "false",
        "voice_chat_bubble_enabled": "true",
        "voice_chat_endpoint_short_ms": "abc",
        "voice_chat_endpoint_long_ms": -5,
        "voice_chat_endpoint_rms": float("inf"),
        "voice_chat_danmaku_enabled": "false",
        "voice_chat_danmaku_platform": ["bili"],
        "voice_chat_danmaku_room_id": 123,
        "voice_chat_danmaku_bili_room_id": 123,
        "voice_chat_danmaku_douyin_live_id": ["x"],
        "voice_chat_danmaku_cli_path": 123,
        "voice_chat_danmaku_batch_window_ms": "x",
        "voice_chat_danmaku_speak": "false",
        "voice_chat_startup_dialog_seen": "false",
        "hotkey_voice_chat": "p",
    })
    cfg = Config(base=tmp_path)

    assert cfg.data["voice_chat_enabled"] is False, "'false' 不得被 bool() 误开"
    assert cfg.data["voice_chat_asr_backend"] == "doubao_cloud"
    assert cfg.data["voice_chat_tts_backend"] == "doubao_cloud"
    assert cfg.data["voice_chat_asr_language"] == "zh"
    assert cfg.data["voice_chat_tts_language"] == "zh", "空语言串回 zh"
    assert cfg.data["voice_chat_tts_url"] == ""
    assert cfg.data["voice_chat_tts_voice"] == ""
    # 'false' 不得被 bool() 误开（autostart=True 的默认值下尤其致命：会把
    # 用户明确关掉的「随桌宠启停」重新打开）
    assert cfg.data["voice_chat_tts_autostart"] is False
    # 非字符串（数字/容器）回 ""= 不管理本地服务，而不是 stringify 成假路径
    assert cfg.data["voice_chat_tts_service_dir"] == ""
    assert cfg.data["voice_chat_input_device"] == -1
    assert cfg.data["voice_chat_output_device"] == -1
    assert cfg.data["voice_chat_interrupt_enabled"] is False
    assert cfg.data["voice_chat_bubble_enabled"] is True
    assert cfg.data["voice_chat_endpoint_short_ms"] == 160
    assert cfg.data["voice_chat_endpoint_long_ms"] == 0
    assert cfg.data["voice_chat_endpoint_rms"] == 32768
    assert cfg.data["voice_chat_danmaku_enabled"] is False
    assert cfg.data["voice_chat_danmaku_platform"] == "off"
    assert cfg.data["voice_chat_danmaku_room_id"] == ""
    assert cfg.data["voice_chat_danmaku_bili_room_id"] == ""
    assert cfg.data["voice_chat_danmaku_douyin_live_id"] == ""
    assert cfg.data["voice_chat_danmaku_cli_path"] == ""
    assert cfg.data["voice_chat_danmaku_batch_window_ms"] == 2000
    # 显式 null 不是合法取值（不在 _NULL_ACCEPTING_KEYS）：保留默认
    assert cfg.data["voice_chat_danmaku_cooldown_ms"] == 3000
    # 字符串布尔按字面语义归一（'false' 不得被 bool() 误开）
    assert cfg.data["voice_chat_danmaku_speak"] is False
    assert cfg.data["voice_chat_startup_dialog_seen"] is False
    assert cfg.data["hotkey_voice_chat"] == "", "无修饰键不得注册成全局热键"


def test_voice_chat_legal_values_are_kept(tmp_path):
    """合法取值原样保留（归一化不得顺手吃掉用户真正选的东西）。"""
    cfg = _load_with(
        tmp_path,
        voice_chat_asr_backend="qwen3",
        voice_chat_tts_backend="gpt_sovits",
        voice_chat_asr_language="en",
        voice_chat_tts_language="ja",
        voice_chat_tts_url="http://127.0.0.1:9988",
        voice_chat_tts_ref_text="  中文参考文本  ",
        voice_chat_tts_autostart=False,
        voice_chat_tts_service_dir=r"  D:\GPT-SoVITS-v5  ",
        voice_chat_input_device=3,
        voice_chat_output_device=0,
        voice_chat_endpoint_short_ms=200,
        voice_chat_endpoint_long_ms=800,
        voice_chat_endpoint_rms=500,
        voice_chat_danmaku_platform="bili",
        voice_chat_danmaku_room_id=" 123456 ",
        voice_chat_danmaku_bili_room_id=" 123456 ",
        voice_chat_danmaku_douyin_live_id=" 777888 ",
        voice_chat_danmaku_cli_path=r"  D:\tools\bit.exe  ",
        hotkey_voice_chat="ctrl+shift+v",
    )
    assert cfg.data["voice_chat_asr_backend"] == "qwen3"
    assert cfg.data["voice_chat_tts_backend"] == "gpt_sovits"
    assert cfg.data["voice_chat_asr_language"] == "en"
    assert cfg.data["voice_chat_tts_language"] == "ja"
    assert cfg.data["voice_chat_tts_url"] == "http://127.0.0.1:9988"
    assert cfg.data["voice_chat_tts_ref_text"] == "中文参考文本"
    assert cfg.data["voice_chat_tts_autostart"] is False
    # 路径去首尾空白（该值直接进 Popen(cwd=...)，尾随空格就是「目录不存在」）
    assert cfg.data["voice_chat_tts_service_dir"] == r"D:\GPT-SoVITS-v5"
    assert cfg.data["voice_chat_input_device"] == 3
    assert cfg.data["voice_chat_output_device"] == 0
    assert cfg.data["voice_chat_endpoint_short_ms"] == 200
    assert cfg.data["voice_chat_endpoint_long_ms"] == 800
    assert cfg.data["voice_chat_endpoint_rms"] == 500
    assert cfg.data["voice_chat_danmaku_platform"] == "bili"
    assert cfg.data["voice_chat_danmaku_room_id"] == "123456"
    assert cfg.data["voice_chat_danmaku_cli_path"] == r"D:\tools\bit.exe"
    assert cfg.data["hotkey_voice_chat"] == "Ctrl+Shift+V"


def test_set_normalizes_voice_chat_keys(tmp_path):
    """set() 的归一化名单覆盖这批键（设置页写回不得绕过钳制）。"""
    cfg = Config(base=tmp_path)

    cfg.set("voice_chat_enabled", "false")
    assert cfg.data["voice_chat_enabled"] is False
    cfg.set("voice_chat_asr_backend", {"x": 1})
    assert cfg.data["voice_chat_asr_backend"] == "doubao_cloud"
    cfg.set("voice_chat_danmaku_platform", "nope")
    assert cfg.data["voice_chat_danmaku_platform"] == "off"
    cfg.set("voice_chat_endpoint_short_ms", "abc")
    assert cfg.data["voice_chat_endpoint_short_ms"] == 160
    cfg.set("voice_chat_input_device", "mic")
    assert cfg.data["voice_chat_input_device"] == -1
    cfg.set("voice_chat_danmaku_batch_window_ms", -1)
    assert cfg.data["voice_chat_danmaku_batch_window_ms"] == 0
    cfg.set("hotkey_voice_chat", "ctrl+alt+v")
    assert cfg.data["hotkey_voice_chat"] == "Ctrl+Alt+V"
    # 局部 TTS 服务两键同样受 set() 归一（设置页写回不得绕过钳制）
    cfg.set("voice_chat_tts_autostart", "false")
    assert cfg.data["voice_chat_tts_autostart"] is False
    cfg.set("voice_chat_tts_service_dir", 42)
    assert cfg.data["voice_chat_tts_service_dir"] == ""
    cfg.set("voice_chat_danmaku_cli_path", 42)
    assert cfg.data["voice_chat_danmaku_cli_path"] == ""
    cfg.set("voice_chat_danmaku_cli_path", r"  D:\tools\bit.exe  ")
    assert cfg.data["voice_chat_danmaku_cli_path"] == r"D:\tools\bit.exe"
    cfg.set("voice_chat_danmaku_speak", "false")
    assert cfg.data["voice_chat_danmaku_speak"] is False
    cfg.set("voice_chat_startup_dialog_seen", "yes")
    assert cfg.data["voice_chat_startup_dialog_seen"] is True


def test_voice_chat_endpoint_zero_values_are_preserved(tmp_path):
    """端点三键的 0 是合法配置（设置页范围下限），归一化不得回退默认值。"""
    cfg = _load_with(
        tmp_path,
        voice_chat_endpoint_short_ms=0,
        voice_chat_endpoint_long_ms=0,
        voice_chat_endpoint_rms=0,
    )
    assert cfg.data["voice_chat_endpoint_short_ms"] == 0
    assert cfg.data["voice_chat_endpoint_long_ms"] == 0
    assert cfg.data["voice_chat_endpoint_rms"] == 0


def test_voice_chat_keys_survive_save_and_reload(tmp_path):
    """落盘 → 新实例读回：合法值不被 reload 白名单丢掉，也不被归一化改写。"""
    cfg = Config(base=tmp_path)
    cfg.set("voice_chat_enabled", True)
    cfg.set("voice_chat_tts_backend", "gpt_sovits")
    cfg.set("voice_chat_tts_model_gpt", r"D:\models\gpt.ckpt")
    cfg.set("voice_chat_output_device", 2)
    cfg.set("voice_chat_danmaku_platform", "douyin")
    cfg.set("voice_chat_danmaku_room_id", "88888")
    cfg.set("voice_chat_danmaku_cli_path", r"D:\tools\bit.exe")
    cfg.set("hotkey_voice_chat", "Ctrl+Alt+V")
    cfg.set("voice_chat_danmaku_speak", False)
    cfg.set("voice_chat_startup_dialog_seen", True)
    assert cfg.save() is True

    loaded = Config(base=tmp_path)
    assert loaded.data["voice_chat_enabled"] is True
    assert loaded.data["voice_chat_tts_backend"] == "gpt_sovits"
    assert loaded.data["voice_chat_tts_model_gpt"] == r"D:\models\gpt.ckpt"
    assert loaded.data["voice_chat_output_device"] == 2
    assert loaded.data["voice_chat_danmaku_platform"] == "douyin"
    assert loaded.data["voice_chat_danmaku_room_id"] == "88888"
    assert loaded.data["voice_chat_danmaku_cli_path"] == r"D:\tools\bit.exe"
    assert loaded.data["voice_chat_danmaku_speak"] is False
    assert loaded.data["voice_chat_startup_dialog_seen"] is True
    assert loaded.data["hotkey_voice_chat"] == "Ctrl+Alt+V"


def test_legacy_room_id_migrates_to_platform_key(tmp_path):
    """旧键读到旧值 → 按当前平台回填对应平台键；旧值保留为兼容镜像。"""
    bili = _load_with(
        tmp_path / "bili",
        voice_chat_danmaku_platform="bili",
        voice_chat_danmaku_room_id=" 12345 ",
    )
    assert bili.data["voice_chat_danmaku_bili_room_id"] == "12345"
    assert bili.data["voice_chat_danmaku_douyin_live_id"] == ""
    assert bili.data["voice_chat_danmaku_room_id"] == "12345"

    douyin = _load_with(
        tmp_path / "douyin",
        voice_chat_danmaku_platform="douyin",
        voice_chat_danmaku_room_id="722967869145",
    )
    assert douyin.data["voice_chat_danmaku_douyin_live_id"] == "722967869145"
    assert douyin.data["voice_chat_danmaku_bili_room_id"] == ""
    assert douyin.data["voice_chat_danmaku_room_id"] == "722967869145"


def test_switching_platform_does_not_copy_legacy_bili_room_to_douyin(tmp_path):
    cfg = _load_with(
        tmp_path,
        voice_chat_danmaku_platform="bili",
        voice_chat_danmaku_room_id="12345",
    )
    assert cfg.data["voice_chat_danmaku_bili_room_id"] == "12345"
    cfg.set("voice_chat_danmaku_platform", "douyin")
    assert cfg.data["voice_chat_danmaku_bili_room_id"] == "12345"
    assert cfg.data["voice_chat_danmaku_douyin_live_id"] == ""
    assert cfg.data["voice_chat_danmaku_room_id"] == ""


def test_existing_platform_room_key_beats_legacy(tmp_path):
    cfg = _load_with(
        tmp_path,
        voice_chat_danmaku_platform="bili",
        voice_chat_danmaku_room_id="old",
        voice_chat_danmaku_bili_room_id="new",
    )
    assert cfg.data["voice_chat_danmaku_bili_room_id"] == "new"
    assert cfg.data["voice_chat_danmaku_room_id"] == "new"


def test_voice_chat_tts_service_keys_survive_save_and_reload(tmp_path):
    """本地 TTS 服务两键落盘→重读：路径不被白名单丢掉、不被归一化改写。"""
    cfg = Config(base=tmp_path)
    cfg.set("voice_chat_tts_autostart", False)
    cfg.set("voice_chat_tts_service_dir", r"D:\GPT-SoVITS-v5")
    assert cfg.save() is True

    loaded = Config(base=tmp_path)
    assert loaded.data["voice_chat_tts_autostart"] is False
    assert loaded.data["voice_chat_tts_service_dir"] == r"D:\GPT-SoVITS-v5"


# ---------------------------------------------------------------- #129 脏值归一化
# 消费统计（agent_cost_enabled）此前没进 _normalize_pet_settings：字符串布尔会
# 被 bool() 误开（bool('false') is True）。下面固定这条修复。
# （同族的音乐五键已随音乐模块退役删除。）

def _dirty_cost_config(tmp_path):
    """把消费统计键写成脏值落盘，再走真实加载路径（reload + _normalize_pet_settings）。"""
    cfg_dir = tmp_path / config_mod.APP_DIR_NAME
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.json").write_text(
        json.dumps({"version": 4, "agent_cost_enabled": "yes"}, ensure_ascii=False),
        encoding="utf-8",
    )
    return Config(base=tmp_path)


def test_dirty_cost_key_is_normalized(tmp_path):
    """脏 config.json 加载后：字符串布尔按字面语义判真。"""
    cfg = _dirty_cost_config(tmp_path)

    assert cfg.data["agent_cost_enabled"] is True


def test_set_normalizes_cost_key(tmp_path):
    """set() 的归一化名单同样要覆盖这一键。"""
    cfg = Config(base=tmp_path)

    cfg.set("agent_cost_enabled", "yes")
    assert cfg.data["agent_cost_enabled"] is True


# ------------------------------------------------- 「回收内存」(#210) 两个键
def _memory_trim_config(tmp_path, raw: dict) -> Config:
    """把 mem_* 键写成脏值落盘，再走真实加载路径（reload + _normalize_pet_settings）。"""
    cfg_dir = tmp_path / config_mod.APP_DIR_NAME
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.json").write_text(
        json.dumps({"version": 4, **raw}, ensure_ascii=False), encoding="utf-8",
    )
    return Config(base=tmp_path)


# ------------------------------------------------- 动画菜单连播（#221）
def _anim_menu_config(tmp_path, raw) -> Config:
    """把 ``anim_menu_stay_open`` 写成脏值落盘，再走真实加载路径。"""
    cfg_dir = tmp_path / config_mod.APP_DIR_NAME
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.json").write_text(
        json.dumps({"version": 4, "anim_menu_stay_open": raw}, ensure_ascii=False),
        encoding="utf-8",
    )
    return Config(base=tmp_path)


def test_anim_menu_stay_open_defaults_to_closing_after_action(tmp_path):
    """默认 False = 点一个动作就收起菜单（#221 的产品决策）。

    该键是**菜单行为类**偏好：不进设置页（与 mem_* 同口径），用户手改
    config.json 才切到连播。
    """
    assert Config(base=tmp_path).data["anim_menu_stay_open"] is False


@pytest.mark.parametrize("raw,expected", [
    ("false", False), ("no", False), ("off", False),
    ("true", True), ("yes", True), ("on", True),
    # 非字符串布尔不参与解析（同族布尔键同规）：回落默认 False
    (1, False), (0, False), (None, False), ("随便", False),
])
def test_dirty_anim_menu_stay_open_is_not_truthy_by_string(tmp_path, raw, expected):
    """bool("false") is True——字符串布尔必须按字面语义归一。"""
    cfg = _anim_menu_config(tmp_path / f"raw-{raw}", raw)
    assert cfg.data["anim_menu_stay_open"] is expected


def test_set_and_reload_keep_anim_menu_stay_open(tmp_path):
    """set() 路径归一，且落盘 → 重启加载不被默认值冲掉。"""
    cfg = Config(base=tmp_path)
    cfg.set("anim_menu_stay_open", "on")
    assert cfg.data["anim_menu_stay_open"] is True
    assert cfg.save() is True
    assert Config(base=tmp_path).data["anim_menu_stay_open"] is True


# ------------------------------------------------- 天气四键（issue #209）
def _dirty_weather_config(tmp_path):
    """把天气键写成脏值落盘，再走真实加载路径（reload + _normalize_pet_settings）。"""
    cfg_dir = tmp_path / config_mod.APP_DIR_NAME
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.json").write_text(
        json.dumps(
            {
                "version": 4,
                "weather_enabled": "false",
                "weather_city": "  鹿城区  ",
                "weather_city_list": ["北京", "北京", " 鹿城区 ", "", 42, "上海"],
                "weather_city_codes": {"鹿城区": " 101210710 ", "北京": "", "": "x"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return Config(base=tmp_path)


def test_memory_trim_keys_have_documented_defaults(tmp_path):
    """默认值：跳过前台（保护用户正在用的窗口）、阈值 50MB。

    两个键都是"菜单动作类功能"的配置面，**不进设置页**——只能手改 config.json
    或由菜单路径读取，默认值即推荐值。
    """
    cfg = Config(base=tmp_path)

    assert cfg.data["mem_skip_foreground"] is True
    assert cfg.data["mem_min_size_mb"] == 50.0


def test_dirty_memory_trim_keys_are_normalized(tmp_path):
    """脏值不得打死 worker 线程：字符串布尔不许被 bool() 误开，阈值必须落区间。

    阈值下限 0 有语义（0 = 连 0 字节进程都纳入），上限与
    ``pet/memory_trim.py::MIN_SIZE_MB_MAX`` 同值（漂移由 test_memory_trim 钉住）。
    """
    from pet import memory_trim

    assert _memory_trim_config(
        tmp_path / "str-bool", {"mem_skip_foreground": "false"},
    ).data["mem_skip_foreground"] is False
    assert _memory_trim_config(
        tmp_path / "bad-num", {"mem_min_size_mb": "abc"},
    ).data["mem_min_size_mb"] == memory_trim.DEFAULT_MIN_SIZE_MB
    assert _memory_trim_config(
        tmp_path / "negative", {"mem_min_size_mb": -5},
    ).data["mem_min_size_mb"] == 0.0
    assert _memory_trim_config(
        tmp_path / "huge", {"mem_min_size_mb": 10 ** 9},
    ).data["mem_min_size_mb"] == memory_trim.MIN_SIZE_MB_MAX


def test_set_normalizes_memory_trim_keys(tmp_path):
    cfg = Config(base=tmp_path)

    cfg.set("mem_min_size_mb", "abc")
    assert cfg.data["mem_min_size_mb"] == 50.0
    cfg.set("mem_skip_foreground", "false")
    assert cfg.data["mem_skip_foreground"] is False


def test_dirty_weather_keys_are_normalized(tmp_path):
    """脏 config.json 加载后：布尔判真、城市名归一化（**不剥后缀**）、列表去空去重。"""
    cfg = _dirty_weather_config(tmp_path)

    assert cfg.data["weather_enabled"] is False, "'false' 不得被 bool() 误开"
    assert cfg.data["weather_city"] == "鹿城区"
    assert cfg.data["weather_city_list"] == ["北京", "鹿城区", "上海"]
    assert cfg.data["weather_city_codes"] == {"鹿城区": "101210710"}


def test_set_normalizes_weather_keys(tmp_path):
    """set() 的归一化名单同样覆盖天气键（设置页/菜单写回不得绕过钳制）。"""
    from pet.weather import MAX_CITIES, normalize_city_list

    cfg = Config(base=tmp_path)
    cfg.set("weather_enabled", "yes")
    assert cfg.data["weather_enabled"] is True
    cfg.set("weather_city", "乌鲁木齐县")
    assert cfg.data["weather_city"] == "乌鲁木齐县"
    cfg.set("weather_city_list", [f"城市{i}" for i in range(MAX_CITIES + 5)])
    assert cfg.data["weather_city_list"] == normalize_city_list(
        [f"城市{i}" for i in range(MAX_CITIES + 5)]
    )
    cfg.set("weather_city_list", "北京")
    assert cfg.data["weather_city_list"] == []
# --------------------------------------- M1：城市名归一化幂等、不被别的设置改坏
def test_repeated_normalization_never_erodes_the_city_name(tmp_path):
    """保存任何设置都会跑整表归一化：城市名必须一次定形，之后一直不变。

    回归的正是终审 M1 的实测：``景德镇市`` → ``景德镇`` → ``景德``（每次保存
    别的设置都继续剥一层），以及「新乡」「景德镇」被当后缀裁掉。
    """
    cfg = Config(base=tmp_path)
    cfg.set("weather_city", "景德镇市")
    cfg.set("weather_city_list", ["新乡", "景德镇", "鹿城区"])
    assert cfg.data["weather_city"] == "景德镇市"
    assert cfg.data["weather_city_list"] == ["新乡", "景德镇", "鹿城区"]

    for _ in range(5):
        cfg._normalize_pet_settings()
        assert cfg.data["weather_city"] == "景德镇市"
        assert cfg.data["weather_city_list"] == ["新乡", "景德镇", "鹿城区"]


def test_setting_an_unrelated_key_leaves_the_weather_city_alone(tmp_path):
    """改一个跟天气无关的设置（会触发整表归一化）不得动城市名。"""
    cfg = Config(base=tmp_path)
    cfg.set("weather_city", "景德镇市")
    cfg.set("weather_city_codes", {"景德镇市": "101240801"})

    cfg.set("pet_opacity", 90)
    cfg.set("bubble_text_scale", 120)

    assert cfg.data["weather_city"] == "景德镇市"
    assert cfg.data["weather_city_codes"] == {"景德镇市": "101240801"}


def test_city_name_normalization_is_a_fixed_point_on_load_and_reload(tmp_path):
    """落盘 → 重载 → 再落盘 不得改变城市名（跨重启也不侵蚀）。"""
    cfg_dir = tmp_path / config_mod.APP_DIR_NAME
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.json").write_text(
        json.dumps(
            {"version": 4, "weather_city": "景德镇市", "weather_city_list": ["新乡"]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    first = Config(base=tmp_path)
    first.save()
    second = Config(base=tmp_path)
    assert second.data["weather_city"] == "景德镇市"
    assert second.data["weather_city_list"] == ["新乡"]

# ------------------------------------------------- 自启目标（harness_launch_target）
def _launch_target_config(tmp_path, raw: str) -> Config:
    """把 ``harness_launch_target`` 写成指定原始值落盘，再走真实加载路径。"""
    cfg_dir = tmp_path / config_mod.APP_DIR_NAME
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.json").write_text(
        json.dumps({"version": 4, "harness_launch_target": raw}, ensure_ascii=False),
        encoding="utf-8",
    )
    return Config(base=tmp_path)


def test_harness_launch_target_accepts_service_and_falls_back_to_auto(tmp_path):
    """归一化认 ``service``（新增的自启目标），非法值仍回落 ``auto``。

    语义收紧（2026-10）：auto 不再解析成 desktop，而是只拉起 dsh 服务；设置页
    新增「仅 dsh 服务」项后，该值必须能落盘、重载后不被归一化抹掉。
    """
    assert _launch_target_config(tmp_path / "svc", "service").get("harness_launch_target") == "service"
    assert _launch_target_config(tmp_path / "auto", "auto").get("harness_launch_target") == "auto"
    for i, bad in enumerate(("desktop-gui", "SERVICE2", "", "0")):
        cfg = _launch_target_config(tmp_path / f"bad{i}", bad)
        assert cfg.get("harness_launch_target") == "auto", f"非法值 {bad!r} 必须回退 auto"


def test_set_harness_launch_target_keeps_service(tmp_path):
    """set() 路径同样不吞 service（设置页保存走 set → save）。"""
    cfg = Config(base=tmp_path)
    cfg.set("harness_launch_target", "service")
    assert cfg.data["harness_launch_target"] == "service"


# ---------------------------------------------------------------- 交付前审查 P1-3 / P2-a / P2-b


def _write_config(tmp_path, payload: dict) -> None:
    cfg_dir = tmp_path / config_mod.APP_DIR_NAME
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def test_huge_integer_literal_falls_back_to_default(tmp_path):
    """超长整数字面量（json 产出 Python int）不得让 Config() 抛 OverflowError。

    回归：``_float_or_default`` 只捕 TypeError/ValueError，``float(10**400)``
    抛 OverflowError → Config.__init__ 失败 → pet/app.py 的 Config() 不在 try
    里 → 启动直接崩（无窗口）。
    """
    huge = int("9" * 400)
    _write_config(
        tmp_path,
        {
            "version": 4,
            "self_talk_max_interval": huge,
            "idle_low_fps_threshold": huge,
            "click_sound_volume": huge,
        },
    )
    cfg = Config(base=tmp_path)

    assert cfg.data["self_talk_max_interval"] == 60.0
    assert cfg.data["click_sound_volume"] == 0.70
    assert cfg.data["idle_low_fps_threshold"] == 30.0


def test_set_with_huge_integer_does_not_raise(tmp_path):
    """set() 路径同样不能因 OverflowError 抛（设置页写回同一助手）。"""
    cfg = Config(base=tmp_path)
    cfg.set("self_talk_max_interval", int("9" * 400))
    assert cfg.data["self_talk_max_interval"] == 60.0


# ------------------------------------------- 退役键的静默迁移（2026-10-08）
def test_retired_menu_template_key_is_discarded_silently(tmp_path):
    """旧版菜单退役后，配置里的菜单模板键必须静默丢弃：读入即弃 + 不再写回。

    旧存档（含用户手改的 `"legacy"`）只能表现为"什么都没发生"：不抛异常、
    不回退旧布局、不影响启动；下一次落盘时键从文件里消失。
    """
    cfg = _load_with(tmp_path, context_menu_template="legacy")
    assert "context_menu_template" not in cfg.data
    assert cfg.get("context_menu_template") is None
    assert cfg.get("context_menu_template", "modern") == "modern"


def test_retired_menu_template_key_is_not_written_back(tmp_path):
    """丢弃必须落到盘上：save() 之后 config.json 里不再有这个键。"""
    import json

    cfg = _load_with(tmp_path, context_menu_template="modern")
    assert cfg.save() is True
    payload = json.loads((cfg.dir / "config.json").read_text(encoding="utf-8"))
    assert "context_menu_template" not in payload


def test_retired_menu_template_key_is_dropped_in_slot_config(tmp_path):
    """每个 slot 配置同样丢弃（子肥鱼各有自己那份 config-slot-N.json）。"""
    import json

    slot_dir = tmp_path / "slot"
    (slot_dir / config_mod.APP_DIR_NAME).mkdir(parents=True, exist_ok=True)
    _write_config(slot_dir, {"version": 4, "context_menu_template": "legacy"})
    slot_path = slot_dir / config_mod.APP_DIR_NAME / "config.json"
    slot_path.rename(slot_path.with_name("config-slot-3.json"))
    cfg = Config(base=slot_dir, instance_id="slot-3")
    assert "context_menu_template" not in cfg.data
    assert cfg.get("context_menu_template") is None


# ------------------------------------------------- 脏值家族：合法 JSON 不得阻断启动
#
# 全产品审查 C3（2026-10-08）：三族脏值都能让 ``Config()`` 构造直接抛异常，
# 而启动路径（``pet/app.py`` 的 Config()）与自救入口（``pet/__main__.py`` 的
# 独立设置页同样先构造 Config()）都没有 try —— 一个手改出来的 config.json
# 就能让程序连设置恢复都进不去：
#
# - list / dict 撞 ``x not in {"..."}`` 成员判断 → TypeError: unhashable；
# - ``10**400``（json 合法数字字面量 → Python 大整数）撞 ``float()`` /
#   ``math.isfinite()`` → OverflowError；
# - ``Infinity`` / ``NaN``（Python json.loads 默认接受）撞 ``int()`` → OverflowError。
#
# 下面把这一族**逐键**钉住：构造成功 + 回默认值。探针口径见本文件末尾的
# ``test_dirty_value_scan_covers_every_config_key``（穷举全键 × 全脏值）。

_HUGE = int("9" * 400)


def _load_with(tmp_path, **payload):
    """按真实加载路径读一份脏配置（reload + _normalize_pet_settings）。"""
    payload.setdefault("version", 4)
    _write_config(tmp_path, payload)
    return Config(base=tmp_path)


def test_unhashable_enum_keys_fall_back_to_default(tmp_path):
    """枚举键撞 list/dict：成员判断不得抛 TypeError: unhashable type。"""
    for i, (key, expected) in enumerate((("chat_ui_style", "modern"),)):
        for j, dirty in enumerate(([1, 2], {"a": 1})):
            cfg = _load_with(tmp_path / f"{i}-{j}", **{key: dirty})
            assert cfg.data[key] == expected, f"{key}={dirty!r} 必须回落 {expected}"


def test_unhashable_enum_keys_keep_legal_values(tmp_path):
    """非回归：合法枚举值原样保留（保护不能顺手吃掉合法值）。"""
    assert _load_with(
        tmp_path / "classic", chat_ui_style="classic").get("chat_ui_style") == "classic"


def test_huge_quiet_minutes_falls_back_to_default(tmp_path):
    """免打扰默认时长：超大整数回默认档（float() 溢出不得冒泡）。"""
    cfg = _load_with(tmp_path, quiet_minutes_default=_HUGE)
    assert cfg.data["quiet_minutes_default"] == config_mod.DEFAULT_QUIET_MINUTES


def test_nonfinite_int_keys_fall_back_to_default(tmp_path):
    """int() 型数值键遇 Infinity/NaN：不得 OverflowError，落在可用区间内。"""
    cases = ((float("inf"), 100, 100), (float("-inf"), 10, 10), (float("nan"), 100, 84))
    for i, (dirty, background, card) in enumerate(cases):
        cfg = _load_with(
            tmp_path / f"opacity{i}",
            chat_background_opacity=dirty,
            modern_chat_background_opacity=dirty,
            modern_chat_card_opacity=dirty,
        )
        assert cfg.data["chat_background_opacity"] == background, f"{dirty!r}"
        assert cfg.data["modern_chat_background_opacity"] == background, f"{dirty!r}"
        assert cfg.data["modern_chat_card_opacity"] == card, f"{dirty!r}"


def test_nonfinite_menu_appearance_int_keys_fall_back(tmp_path):
    """菜单外观的圆角/字号：Infinity/NaN 回可用值（不抛），合法值照常夹取。"""
    cases = (
        (float("inf"), 18, 18),
        (float("-inf"), 6, 10),
        (float("nan"), 12, 13),      # NaN → 默认
        (999, 18, 18),               # 越界数值 → 夹取
    )
    for i, (dirty, radius, font_size) in enumerate(cases):
        cfg = _load_with(
            tmp_path / f"appearance{i}",
            context_menu_appearance={"corner_radius": dirty, "ui_font_size": dirty},
        )
        assert cfg.data["context_menu_appearance"]["corner_radius"] == radius, f"{dirty!r}"
        assert cfg.data["context_menu_appearance"]["ui_font_size"] == font_size, f"{dirty!r}"


def test_nonfinite_version_does_not_break_reload(tmp_path):
    """顶层 version 非有限：reload 的迁移判定不得抛（回 1 = 老配置路径）。"""
    for i, dirty in enumerate((float("inf"), float("-inf"), float("nan"))):
        cfg = _load_with(tmp_path / f"version{i}", version=dirty)
        assert cfg.data["version"] == 4, "归一化后 version 仍必须回写当前版本"


def test_dirty_value_scan_covers_every_config_key(tmp_path):
    """穷举探针：每个配置键 × 每种脏值都必须能构造出 Config（家族护栏）。

    这是"同族残留"的机器判据——新增键只要又走裸 ``x in {...}`` / ``int()`` /
    ``float()`` / ``math.isfinite()``，这里立刻红，并指出是哪个键哪种脏值。
    """
    dirty_values = {
        "list": [1, 2],
        "dict": {"a": 1},
        "huge": _HUGE,
        "nan": float("nan"),
        "inf": float("inf"),
        "neginf": float("-inf"),
        "str": "abc",
        "none": None,
    }
    keys = sorted(Config(base=tmp_path / "seed").data)
    failures: list[str] = []
    for key in keys:
        for label, dirty in dirty_values.items():
            case = tmp_path / f"{key[:40]}-{label}"
            try:
                _load_with(case, **{key: dirty})
            except Exception as exc:  # noqa: BLE001 - 探针要把任何异常都记下来
                failures.append(f"{key}={label}: {type(exc).__name__}: {exc}")
    assert failures == [], "脏值不得阻断 Config() 构造：\n" + "\n".join(failures)


# ------------------------------------------------- 热重载归一化（WP17）
def test_reload_normalizes_string_booleans_and_proactive_screen(tmp_path):
    """运行期 reload 与启动加载同一口径：字符串布尔不得被 bool() 误开。"""
    cfg = Config(base=tmp_path)
    _write_config(tmp_path, {
        "version": 4,
        "proactive_screen": {
            "enabled": "false",
            "dry_run": "false",
            "allow_when_mouse_through": "false",
            "require_idle": "true",
            "prefer_free_provider": "false",
            "pre_cue": "false",
            "whitelist": [" code.exe ", "", 42],
            "dwell_seconds": "abc",
            "min_idle_seconds": 99999,
        },
        "voice_chat_enabled": "false",
        "chat_always_on_top": "false",
        "self_talk_enabled": "false",
        "click_sound_enabled": "false",
        "slingshot_enabled": "false",
        "show_dock_icon": "false",
        "collision_sound_enabled": "false",
        "agent_link": {"dsh": "false", "claude": "true"},
        "menu_easter_egg": {"enabled": "false"},
        "context_menu_appearance": {"translucent": "false"},
    })

    assert cfg.reload() is True
    pro = cfg.data["proactive_screen"]
    assert pro["enabled"] is False
    assert pro["dry_run"] is False
    assert pro["allow_when_mouse_through"] is False
    assert pro["require_idle"] is True
    assert pro["prefer_free_provider"] is False
    assert pro["pre_cue"] is False
    assert pro["whitelist"] == ["code.exe", "42"]
    assert pro["dwell_seconds"] == 45
    assert pro["min_idle_seconds"] == 3600
    assert cfg.data["voice_chat_enabled"] is False
    assert cfg.data["chat_always_on_top"] is False
    assert cfg.data["self_talk_enabled"] is False
    assert cfg.data["click_sound_enabled"] is False
    assert cfg.data["slingshot_enabled"] is False
    assert cfg.data["show_dock_icon"] is False
    assert cfg.data["collision_sound_enabled"] is False
    assert cfg.data["agent_link"]["dsh"] is False
    assert cfg.data["agent_link"]["claude"] is True
    assert cfg.data["menu_easter_egg"]["enabled"] is False
    assert cfg.data["context_menu_appearance"]["translucent"] is False


def test_reload_normalizes_voice_chat_endpoint_dirty_value(tmp_path):
    """热重载后消费方 int() 不再撞到磁盘上的脏字符串。"""
    cfg = Config(base=tmp_path)
    _write_config(tmp_path, {
        "version": 4,
        "voice_chat_endpoint_short_ms": "abc",
        "voice_chat_enabled": "false",
    })
    assert cfg.reload() is True
    assert cfg.data["voice_chat_endpoint_short_ms"] == 160
    assert cfg.data["voice_chat_enabled"] is False


def test_set_normalizes_proactive_screen_and_hotkeys(tmp_path):
    cfg = Config(base=tmp_path)
    cfg.set("proactive_screen", {"enabled": "false", "dwell_seconds": "bad"})
    assert cfg.data["proactive_screen"]["enabled"] is False
    assert cfg.data["proactive_screen"]["dwell_seconds"] == 45
    cfg.set("hotkey_open_chat", "alt+ctrl+p")
    assert cfg.data["hotkey_open_chat"] == "Ctrl+Alt+P"
