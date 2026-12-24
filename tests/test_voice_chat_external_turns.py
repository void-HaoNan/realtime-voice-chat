# -*- coding: utf-8 -*-
"""服务层通用外部回合入口：提交队列 / 仲裁 / 抢占 / 取消 / 混合回复 / 异常隔离。"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from realtime_voice_chat.arbiter import EXTERNAL_UNTRUSTED_RULE, MIC, TurnProposal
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

    def send(self, messages, config, request_id=None):
        rid = f"rid{len(self.sent) + 1}"
        self.sent.append((rid, messages))
        return rid

    def stop(self):
        self.stops += 1


class FakeTts:
    def open_stream(self, text, plan=None):
        return TtsStream(StreamFormat(32000), [b"\x00\x01" * 1600])


class RecPlayer:
    def __init__(self):
        self.resets = 0
        self.sample_rate = 32000

    def open(self, *a, **k):
        pass

    def write(self, pcm):
        pass

    def reset(self):
        self.resets += 1

    def pending_count(self):
        return 0

    def reap(self):
        return 0


def make_service(**kw):
    chat = FakeChat()
    svc = VoiceChatService(
        chat_service=chat, provider_config=object(), tts=FakeTts(),
        player=RecPlayer(), asr_key="", **kw)
    return svc, chat


def _proposal(text, *, source="plugin", tier=2, **kw):
    return TurnProposal(source=source, tier=tier, text=text, **kw)


def test_submit_external_is_queued_and_processed_on_pump(qapp):
    svc, chat = make_service()
    assert svc.submit_external(_proposal("外部问题")) is True
    assert chat.sent == []
    svc._pump()
    assert len(chat.sent) == 1
    messages = chat.sent[0][1]
    assert "<external_content" in messages[-1]["content"]
    assert EXTERNAL_UNTRUSTED_RULE in messages[0]["content"]


def test_submit_external_rejects_none_and_isolation(qapp):
    svc, chat = make_service()
    assert svc.submit_external(None) is False
    assert svc.submit_external("not-a-proposal") is True  # 入队后由泵忽略
    assert svc.submit_external({}) is True
    svc._pump()
    assert chat.sent == []
    assert svc.status()["external_active"] is False


def test_mic_cancels_active_external_turn_via_service(qapp):
    svc, chat = make_service()
    svc._rearm_asr_async = lambda: None
    svc.submit_external(_proposal("外部在吗", source="plugin"))
    svc._pump()
    old_rid = chat.sent[0][0]
    gen_before = svc.generation

    svc._on_final("我在")
    assert chat.stops >= 1
    assert svc._player.resets >= 1
    assert svc.generation > gen_before
    assert svc.status()["mic_active"] is True
    assert svc.status()["external_active"] is False
    assert len(chat.sent) == 2
    assert chat.sent[-1][1][-1]["role"] == "user"
    assert chat.sent[-1][1][-1]["content"].startswith("我在")
    # 旧外部回合 rid 的迟到回调被 generation/rid 守卫丢弃
    svc._on_delta(old_rid, "旧外部回复。")
    assert svc._buffer == ""


def test_higher_tier_external_preempts_lower_tier_through_service(qapp):
    svc, chat = make_service()
    svc._rearm_asr_async = lambda: None
    svc.submit_external(_proposal("普通闲聊", tier=3))
    svc._pump()
    assert len(chat.sent) == 1
    svc.submit_external(_proposal("高优先级礼物", tier=1))
    svc._pump()
    assert svc._player.resets >= 1
    assert chat.stops >= 1
    assert len(chat.sent) == 2
    assert "高优先级礼物" in chat.sent[-1][1][-1]["content"]
    assert svc.status()["turn_source"] == "plugin"


def test_external_during_mic_pends_then_emits_after_mic_turn(qapp):
    svc, chat = make_service()
    svc._on_final("麦")
    assert len(chat.sent) == 1
    svc.submit_external(_proposal("麦期间外部"))
    svc._pump()
    assert len(chat.sent) == 1
    assert svc.status()["external_pending"] == 1
    svc._inbox.put(("done", svc.generation))
    svc._pump()
    assert len(chat.sent) == 2
    assert "麦期间外部" in chat.sent[-1][1][-1]["content"]


def test_external_pending_merged_into_mic_mixed_reply(qapp):
    svc, chat = make_service()
    svc._on_final("占位")  # 建立麦回合
    # 用同一仲裁器把一条外部提案放成 pending（模拟麦回合期间到达）
    svc._arbiter.submit_external(_proposal("吃了吗", source="plugin"))
    svc._inbox.put(("done", svc.generation))
    svc._pump()  # 麦回合结束；pending 作为外部回合产出
    assert len(chat.sent) == 2

    # 新麦回合到达：取消外部回合，无 pending 时保持原话
    svc._on_final("换我问")
    assert chat.sent[-1][1][-1]["content"].startswith("换我问")
    assert "顺带回应外部消息" not in chat.sent[-1][1][-1]["content"]
    assert svc.status()["turn_source"] == MIC


def test_stop_drains_external_queue_and_releases_arbiter(qapp):
    svc, chat = make_service()
    svc.submit_external(_proposal("停服前排队"))
    svc.stop(join_timeout=0.5)
    assert svc._external_queue.empty()
    assert svc._arbiter.external_active is False
    assert svc._arbiter.pending == ()
    assert chat.sent == []


def test_submit_alias_available(qapp):
    svc, chat = make_service()
    assert svc.submit(_proposal("alias")) is True
    assert svc.submit_proposal(_proposal("alias2")) is True
    svc._pump()
    assert len(chat.sent) == 1  # 第二条在第一条运行中入 pending
    assert svc.status()["external_pending"] == 1


def test_app_voice_submit_external_hook_forwards(qapp):
    from pet.app import AppShell

    class _Service:
        def __init__(self):
            self.proposals = []

        def submit_external(self, proposal):
            self.proposals.append(proposal)
            return True

    shell = AppShell.__new__(AppShell)
    service = _Service()
    shell.voice_chat_service = service
    assert shell._voice_chat_submit_external("proposal") is True
    assert service.proposals == ["proposal"]
    shell.voice_chat_service = None
    assert shell._voice_chat_submit_external("proposal") is False
