# -*- coding: utf-8 -*-
"""语音场景理解纯逻辑测试（唤醒词 / 场景判定 / 契约提示词 / 回复标签解析）。"""
from __future__ import annotations

import pytest

from realtime_voice_chat.scene import (
    ACTION_DROP,
    ACTION_REPLY,
    MODE_REPLY,
    MODE_SILENT,
    MODE_TIP,
    SCENE_AMBIENT,
    SCENE_DIRECT,
    SCENE_OTHER_AGENT,
    SCENE_UNCLEAR,
    SceneReplyFilter,
    build_scene_context,
    build_scene_contract,
    evaluate_utterance,
    scene_card_block,
    looks_like_ambient,
    looks_like_continuation,
    looks_like_other_agent,
    match_wake_word,
    normalize_text,
    parse_scene_reply,
    strip_wake_word,
)


# ---------------------------------------------------------------- 唤醒词
@pytest.mark.parametrize("text,expected", [
    ("shenshen 帮我查一下天气", "shenshen"),
    ("嘿 shenshen，你好呀", "shenshen"),
    ("那个，shenshen 帮我看看", "shenshen"),
    ("嗯嗯 shenshen", "shenshen"),
    ("ShenShen，在吗", "shenshen"),
    ("你好 shenshen", "shenshen"),
])
def test_match_wake_word_prefix_variants(text, expected):
    assert match_wake_word(text, ["shenshen"]).lower() == expected.lower()


@pytest.mark.parametrize("text", [
    "帮我查一下天气",
    "我今天看到一个叫 shenshen 的视频",
    "你觉得 shenshen 怎么样",
    "shen",  # 只说了半个名字
    "",
])
def test_match_wake_word_requires_leading_name(text):
    assert match_wake_word(text, ["shenshen"]) == ""


def test_match_wake_word_uses_aliases_and_custom_name():
    assert match_wake_word("深深，帮我看看", ["shenshen", "深深"]) == "深深"
    assert match_wake_word("小助手帮我看看", ["小助手"]) == "小助手"
    # 单字名字只认整句开头
    assert match_wake_word("小，帮我看", ["小"]) == "小"
    assert match_wake_word("我打开小软件了", ["小"]) == ""


def test_strip_wake_word_keeps_remainder():
    assert strip_wake_word("shenshen 帮我查天气", ["shenshen"]) == "帮我查天气"
    assert strip_wake_word("嘿，深深，让 Claude 改一下", ["深深"]) == "让 Claude 改一下"
    assert strip_wake_word("没有名字", ["shenshen"]) == "没有名字"


# ---------------------------------------------------------------- 他方 Agent
@pytest.mark.parametrize("text", [
    "让 Claude 把测试跑一下",
    "告诉 Cursor 把那个函数重构了",
    "跟 cursor 说把样式改一下",
    "@Copilot 帮我写个单元测试",
    "你去让另一个助手把文档整理了",
    "帮我把这段话转告给 Claude",
    "跟他说一下测试失败了",
    "Cursor 刚才把配置文件改坏了",
    "那个 Agent 跑了一晚上还没出结果",
    "让 deepseek 帮我写个脚本",
    "codex 在线吗",
    "cursor 已就绪",
])
def test_other_agent_cues(text):
    assert looks_like_other_agent(text), text


@pytest.mark.parametrize("text", [
    "帮我查一下天气",
    "今天心情怎么样",
    "给我讲个笑话",
    "我打开 VSCode 看一下",
    "这个函数为什么报错",
    "继续",
])
def test_non_other_agent_texts(text):
    assert looks_like_other_agent(text) == "", text


# ---------------------------------------------------------------- 环境音
@pytest.mark.parametrize("text", [
    "嗯",
    "啊？",
    "奇怪",
    "怎么又报错了",
    "我打开 VSCode 看一下",
    "我在 Photoshop 里改一下图",
    "我先把测试跑一下",
    "大家好，欢迎收看本期视频",
    "下面我们来看一下这个案例",
    "点个关注，一键三连",
])
def test_ambient_cues(text):
    assert looks_like_ambient(text), text


@pytest.mark.parametrize("text", [
    "你好",
    "今天天气怎么样",
    "帮我查一下天气",
    "嗯，帮我看看今天几号",
    "我在想这个问题怎么解决",
    "我打开 VSCode 后为什么没有反应？",
    "讲个笑话",
])
def test_direct_or_question_not_ambient(text):
    assert looks_like_ambient(text) == "", text


def test_continuation_detection():
    assert looks_like_continuation("继续")
    assert looks_like_continuation("把测试也跑了")
    assert looks_like_continuation("再改一下样式")
    assert not looks_like_continuation("你帮我查一下天气")
    assert not looks_like_continuation("今天天气怎么样")


# ---------------------------------------------------------------- 入口判定
def test_wake_enabled_miss_drops_without_llm():
    d = evaluate_utterance("让 Claude 把测试跑了", wake_enabled=True, wake_names=["shenshen"])
    assert d.action == ACTION_DROP
    assert d.drop_reason == "wake_miss"
    assert d.scene == SCENE_AMBIENT


def test_wake_enabled_hit_direct():
    d = evaluate_utterance("shenshen 帮我讲个笑话", wake_enabled=True,
                           wake_names=["shenshen"])
    assert d.action == ACTION_REPLY
    assert d.scene == SCENE_DIRECT
    assert d.wake_name == "shenshen"


def test_wake_enabled_hit_but_other_agent_content():
    d = evaluate_utterance("shenshen，让 Claude 把测试跑了", wake_enabled=True,
                           wake_names=["shenshen"])
    assert d.action == ACTION_REPLY
    assert d.scene == SCENE_OTHER_AGENT
    assert d.wake_name == "shenshen"


def test_wake_disabled_other_agent_detected():
    d = evaluate_utterance("让 Claude 把测试跑一下", wake_enabled=False,
                           wake_names=["shenshen"])
    assert d.action == ACTION_REPLY
    assert d.scene == SCENE_OTHER_AGENT


def test_wake_disabled_ambient_is_hint_not_dropped():
    """唤醒词关闭时不在本地丢弃任何话：环境音只作初判提示，交给模型决定沉默。"""
    d = evaluate_utterance("嗯", wake_enabled=False)
    assert d.action == ACTION_REPLY
    assert d.scene == SCENE_AMBIENT
    assert d.drop_reason == ""
    d2 = evaluate_utterance("我打开 VSCode 看一下", wake_enabled=False)
    assert d2.action == ACTION_REPLY
    assert d2.scene == SCENE_AMBIENT


def test_wake_disabled_continuation_of_other_agent():
    d = evaluate_utterance("继续", wake_enabled=False, prev_scene=SCENE_OTHER_AGENT)
    assert d.action == ACTION_REPLY
    assert d.scene == SCENE_OTHER_AGENT
    assert d.reason == "continuation_other_agent"


def test_wake_disabled_continuation_not_when_previous_direct():
    d = evaluate_utterance("继续", wake_enabled=False, prev_scene=SCENE_DIRECT)
    assert d.scene == SCENE_UNCLEAR


def test_wake_disabled_direct_command_unclear_for_llm():
    d = evaluate_utterance("帮我写一个排序函数", wake_enabled=False)
    assert d.action == ACTION_REPLY
    assert d.scene == SCENE_UNCLEAR


# ---------------------------------------------------------------- 契约提示词
def test_scene_contract_states_boundaries_and_tags():
    text = build_scene_contract(pet_name="深深", wake_enabled=True, assist_enabled=True)
    assert "不能直接操控电脑" in text and "别的助手" in text
    assert "【回应】" in text and "【提醒】" in text and "【沉默】" in text
    assert "深深" in text
    assert "唤醒词" in text
    assert "旁听提醒已关闭" not in text


def test_scene_contract_custom_prompt_replaces_default_body():
    text = build_scene_contract(pet_name="深深", custom_prompt="只按我的自定义规则回应。")
    assert "只按我的自定义规则回应。" in text
    assert "最重要的一条" not in text  # 内置正文被用户编辑内容替换
    assert "深深" in text  # 动态名字说明仍由程序追加


def test_scene_card_block_matches_chat_card_format():
    assert scene_card_block("", "") == ""
    assert scene_card_block("  雨夜便利店  ", "") == "【场景卡】\n场景：雨夜便利店"
    assert scene_card_block("", "阿澈：擦杯子") == "【场景卡】\n在场人物：\n阿澈：擦杯子"
    both = scene_card_block("雨夜便利店", "阿澈：擦杯子")
    assert both == "【场景卡】\n场景：雨夜便利店\n在场人物：\n阿澈：擦杯子"


def test_scene_contract_appends_unified_scene_card_after_rules():
    card = scene_card_block("雨夜便利店", "阿澈：擦杯子")
    text = build_scene_contract(pet_name="深深", scene_card=card)
    assert card in text
    # 场景卡只追加，不替换固定的三标签/边界规则；动态名字说明仍在
    assert "最重要的一条" in text and "【回应】" in text
    assert "深深" in text
    assert text.index("最重要的一条") < text.index("【场景卡】")
    # 空场景卡不产生多余空段
    assert "【场景卡】" not in build_scene_contract(pet_name="深深", scene_card="  ")


def test_scene_contract_assist_off_disables_tips_not_replies():
    text = build_scene_contract(pet_name="深深", wake_enabled=False, assist_enabled=False)
    assert "旁听提醒已关闭" in text
    assert "不是对你说的内容只输出【沉默】" in text
    assert "对你说的话照常【回应】" in text


def test_scene_context_block():
    block = build_scene_context(scene_hint=SCENE_OTHER_AGENT, reason="name:claude:addressed",
                                wake_enabled=True, wake_hit=False, prev_scene=SCENE_DIRECT)
    assert block.startswith("<scene_context>") and block.endswith("</scene_context>")
    assert "另一个助手" in block
    assert "上一轮在对你说" in block
    assert "【回应】" in block


# ---------------------------------------------------------------- 回复标签解析
def test_parse_scene_reply_tags():
    assert parse_scene_reply("【回应】你好呀") == (MODE_REPLY, "你好呀")
    assert parse_scene_reply("【提醒】术语：幂等。提示词：加一句先写测试") == (
        MODE_TIP, "术语：幂等。提示词：加一句先写测试")
    assert parse_scene_reply("【沉默】") == (MODE_SILENT, "")
    assert parse_scene_reply("【沉默】嗯") == (MODE_SILENT, "")
    assert parse_scene_reply("  【回应】\n你好") == (MODE_REPLY, "你好")


def test_parse_scene_reply_plain_text_is_reply():
    assert parse_scene_reply("你好呀") == (MODE_REPLY, "你好呀")
    assert parse_scene_reply("") == (MODE_REPLY, "")
    assert parse_scene_reply("[SILENT]") == (MODE_SILENT, "")
    assert parse_scene_reply("[tip] 术语：幂等") == (MODE_TIP, "术语：幂等")


def test_stream_filter_handles_split_tag_and_silence():
    f = SceneReplyFilter()
    assert f.feed("【沉") == ("", False)
    assert f.feed("默") == ("", False)
    assert f.feed("】") == ("", True)
    assert f.feed("后面还有字") == ("", True)
    assert f.finish() == ("", True)
    assert f.mode == MODE_SILENT


def test_stream_filter_tip_strips_tag_across_chunks():
    f = SceneReplyFilter()
    out = []
    for chunk in ["【提", "醒】", "术语：幂等。", "提示词：先写测试"]:
        text, silent = f.feed(chunk)
        assert silent is False
        out.append(text)
    tail, silent = f.finish()
    assert silent is False
    assert "".join(out) + tail == "术语：幂等。提示词：先写测试"
    assert f.mode == MODE_TIP


def test_stream_filter_plain_reply_passes_through():
    f = SceneReplyFilter()
    assert f.feed("你好。") == ("你好。", False)
    assert f.feed("今天不错") == ("今天不错", False)
    assert f.finish() == ("", False)
    assert f.mode == MODE_REPLY


def test_stream_filter_unknown_bracket_text_passes_through():
    f = SceneReplyFilter()
    out = ""
    for chunk in ["【重点】", "看这里"]:
        text, silent = f.feed(chunk)
        assert silent is False
        out += text
    assert out == "【重点】看这里"


def test_normalize_text_handles_fullwidth_and_punctuation():
    assert normalize_text("ＳＨＥＮＳＨＥＮ，你好！") == "shenshen你好"
