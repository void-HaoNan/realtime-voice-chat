# -*- coding: utf-8 -*-
"""VoiceChatService 语音场景链路测试（唤醒词硬门 / 场景闸门 / 三标签输出 / 契约注入）。

无硬件无网络：FakeChat 模拟流式回复，FakeTts/RecPlayer 记录合成与播放调用。
"""
from __future__ import annotations

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from realtime_voice_chat.service import VoiceChatService
from realtime_voice_chat.tts import StreamFormat, TtsStream


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


class FakeChat(QObject):
    delta = Signal(str, str)
    finished = Signal(str, str)
    error = Signal(str, str)

    def __init__(self):
        super().__init__()
        self.sent = []
        self.stops = 0
        self._n = 0

    def send(self, messages, config, request_id=None):
        self._n += 1
        rid = f"rid{self._n}"
        self.sent.append((rid, messages))
        return rid

    def stop(self):
        self.stops += 1


class FakeTts:
    def __init__(self):
        self.asked = []

    def open_stream(self, text, plan=None):
        self.asked.append(text)
        return TtsStream(StreamFormat(32000), [b"\x00\x01" * 1600])


class RecPlayer:
    def __init__(self):
        self.writes = []

    def open(self, rate, channels=1, bits=16):
        pass

    def write(self, pcm):
        self.writes.append(pcm)

    def reset(self):
        pass


def make_service(**kwargs):
    chat = FakeChat()
    tts = FakeTts()
    player = RecPlayer()
    svc = VoiceChatService(
        chat_service=chat, provider_config=object(), tts=tts, player=player,
        asr_key="", **kwargs)
    return svc, chat, tts, player


def pump(svc):
    svc._pump()


def drain(svc):
    out = []
    while True:
        try:
            out.append(svc._sentences.get_nowait())
        except Exception:
            return out


def finish_reply(app, svc, chat, rid, chunks, full=None):
    for chunk in chunks:
        chat.delta.emit(rid, chunk)
    chat.finished.emit(rid, full if full is not None else "".join(chunks))
    svc._pump()


def test_wake_miss_drops_without_llm_or_tts(qapp):
    svc, chat, tts, _ = make_service(
        wake_word_enabled=True, wake_names=["shenshen"], pet_name="shenshen")
    done = []
    svc.on_done = done.append
    svc._on_final("让 Claude 把测试跑了")
    assert chat.sent == []
    pump(svc)
    assert done and done[0]["source"] == "mic"
    assert drain(svc) == []
    assert tts.asked == []
    assert svc._history == []


def test_wake_hit_sends_with_contract_and_scene_context(qapp):
    svc, chat, _, _ = make_service(
        wake_word_enabled=True, wake_names=["shenshen"], pet_name="shenshen")
    svc._on_final("shenshen 帮我讲个笑话")
    assert len(chat.sent) == 1
    rid, messages = chat.sent[0]
    system = messages[0]["content"]
    assert "【回应】" in system and "【提醒】" in system and "【沉默】" in system
    assert "不能直接操控电脑" in system
    assert "shenshen" in system
    user = messages[-1]["content"]
    assert user.startswith("shenshen 帮我讲个笑话")
    assert "<scene_context>" in user
    assert "唤醒词：已开启，本轮已呼叫你的名字" in user
    assert "<scene_context>" not in system


def test_wake_hit_other_agent_content_marked_other_agent(qapp):
    svc, chat, _, _ = make_service(
        wake_word_enabled=True, wake_names=["shenshen"], pet_name="shenshen")
    svc._on_final("shenshen，让 Claude 把测试跑了")
    assert len(chat.sent) == 1
    user = chat.sent[0][1][-1]["content"]
    assert "另一个助手" in user


def test_ambient_sent_with_hint_and_model_can_stay_silent(qapp):
    """唤醒词关闭时不本地丢弃环境音：送模型 + 场景提示，模型输出【沉默】才静默。"""
    svc, chat, tts, _ = make_service()
    done = []
    svc.on_done = done.append
    svc._on_final("我打开 VSCode 看一下")
    assert len(chat.sent) == 1
    rid, messages = chat.sent[0]
    assert "背景声或不是对你说的" in messages[-1]["content"]
    finish_reply(qapp, svc, chat, rid, ["【沉默】"])
    pump(svc)
    assert done
    assert drain(svc) == []
    assert tts.asked == []
    assert svc._scene_prev == "ambient"


def test_custom_scene_prompt_is_injected_into_system(qapp):
    svc, chat, _, _ = make_service(scene_prompt="只按我的自定义场景规则处理。")
    svc._on_final("你好")
    system = chat.sent[0][1][0]["content"]
    assert "只按我的自定义场景规则处理。" in system
    assert "最重要的一条" not in system


def test_unified_scene_card_is_injected_into_voice_system(qapp):
    """统一场景卡（聊天与语音共用）：追加进语音契约，规则正文保持内置。"""
    svc, chat, _, _ = make_service(
        scene_card="【场景卡】\n场景：雨夜便利店\n在场人物：\n店员阿澈：擦杯子")
    svc._on_final("你好")
    system = chat.sent[0][1][0]["content"]
    assert "【场景卡】" in system
    assert "场景：雨夜便利店" in system
    assert "店员阿澈：擦杯子" in system
    assert "最重要的一条" in system  # 固定规则不被场景卡替换


def test_other_agent_tip_reply_is_spoken_and_updates_prev_scene(qapp):
    svc, chat, tts, _ = make_service()
    svc._on_final("让 Claude 把测试跑一下")
    assert len(chat.sent) == 1
    rid, messages = chat.sent[0]
    assert "另一个助手" in messages[-1]["content"]
    finish_reply(qapp, svc, chat, rid, ["【提", "醒】", "术语：幂等。", "提示词：先写测试。"])
    queued = drain(svc)
    assert queued, "提醒模式应进入分句/TTS 队列"
    assert all("【" not in item[1] for item in queued)
    assert "术语：幂等。" in "".join(item[1] for item in queued)
    assert svc._scene_prev == "other_agent"


def test_other_agent_silent_reply_drops_turn_and_preserves_prev_scene(qapp):
    svc, chat, tts, _ = make_service()
    done = []
    svc.on_done = done.append
    svc._on_final("让 Claude 把测试跑一下")
    rid = chat.sent[0][0]
    finish_reply(qapp, svc, chat, rid, ["【沉默】"])
    assert drain(svc) == []
    assert tts.asked == []
    assert svc._history == []
    assert done and done[-1]["source"] == "mic"
    assert svc._scene_prev == "other_agent"
    assert svc.state == "listening"
    # 下一轮短接话仍应识别为 other_agent 延续
    svc._on_final("继续")
    assert len(chat.sent) == 2
    assert "上一轮在跟别人或另一个助手说话" in chat.sent[1][1][-1]["content"]


def test_silent_tag_split_across_chunks_still_drops(qapp):
    svc, chat, tts, _ = make_service()
    svc._on_final("今天天气怎么样")
    rid = chat.sent[0][0]
    finish_reply(qapp, svc, chat, rid, ["【沉", "默", "】", "不该说出去的话"])
    assert drain(svc) == []
    assert tts.asked == []
    assert svc._history == []


def test_plain_reply_without_tag_still_works(qapp):
    svc, chat, tts, _ = make_service()
    svc._on_final("你好")
    rid = chat.sent[0][0]
    finish_reply(qapp, svc, chat, rid, ["你好呀。", "今天怎么样？"])
    queued = drain(svc)
    assert "你好呀。" in "".join(item[1] for item in queued)
    assert svc._scene_prev == "direct"


def test_continuation_after_other_agent_is_marked(qapp):
    svc, chat, _, _ = make_service()
    svc._on_final("让 Claude 把测试跑一下")
    rid = chat.sent[0][0]
    finish_reply(qapp, svc, chat, rid, ["【提醒】术语：幂等。"])
    assert svc._scene_prev == "other_agent"
    svc._on_final("继续")
    assert len(chat.sent) == 2
    user = chat.sent[1][1][-1]["content"]
    assert "另一个助手" in user
    assert "上一轮在跟别人或另一个助手说话" in user


def test_speculative_skipped_when_wake_miss(qapp):
    svc, chat, _, _ = make_service(
        wake_word_enabled=True, wake_names=["shenshen"], pet_name="shenshen")
    svc._latest_partial = "让 Claude 把测试"
    svc._on_endpoint("probable_end")
    assert chat.sent == []
    assert svc._spec_text is None


def test_speculative_runs_when_wake_hit(qapp):
    svc, chat, _, _ = make_service(
        wake_word_enabled=True, wake_names=["shenshen"], pet_name="shenshen")
    svc._latest_partial = "shenshen 帮我讲个"
    svc._on_endpoint("probable_end")
    assert len(chat.sent) == 1
    assert svc._spec_text == "shenshen 帮我讲个"


def test_scene_understanding_disabled_keeps_legacy_behavior(qapp):
    svc, chat, _, _ = make_service(
        scene_understanding=False, wake_word_enabled=True, wake_names=["shenshen"])
    svc._on_final("没有叫名字也会回复")
    assert len(chat.sent) == 1
    system = chat.sent[0][1][0]["content"]
    assert "【回应】" not in system
    assert svc._scene_filter is None


def test_wake_miss_while_turn_active_does_not_clobber_inflight_turn(qapp):
    svc, chat, _, _ = make_service(
        wake_word_enabled=True, wake_names=["shenshen"], pet_name="shenshen")
    svc._on_final("shenshen 讲个故事")
    assert len(chat.sent) == 1
    rid = chat.sent[0][0]
    chat.delta.emit(rid, "【回应】从前")
    assert svc._llm_active is True
    assert svc._turn_user_text == "shenshen 讲个故事"
    inflight_filter = svc._scene_filter
    assert inflight_filter is not None
    # 在途回合尚未结束时进来一句未叫名字的杂音：应直接忽略，不抹掉在途回合状态
    svc._on_final("旁边有人随便说了一句")
    assert len(chat.sent) == 1
    assert svc._llm_active is True
    assert svc._turn_user_text == "shenshen 讲个故事"
    assert svc._scene_filter is inflight_filter
