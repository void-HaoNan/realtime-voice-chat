# -*- coding: utf-8 -*-
"""跨仓桥接回归：插件提案端到端入 LLM、事件/状态归一、取消钩子与诊断。"""
from __future__ import annotations

import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from pet.plugin_api import InputEvent, TurnProposal
from pet.plugin_host import PluginHost, compute_plugin_sha256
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


class _PluginItem:
    """模拟插件侧 ProposalItem（dataclass/SDK 鸭子类型，带 to_dict）。"""

    def __init__(self, text, who="", kind="chat", meta=None):
        self.text = text
        self.who = who
        self.kind = kind
        self.meta = dict(meta or {})

    def to_dict(self):
        return {"text": self.text, "who": self.who, "kind": self.kind,
                "meta": dict(self.meta)}


def _make_service():
    chat = FakeChat()
    svc = VoiceChatService(
        chat_service=chat, provider_config=object(), tts=FakeTts(),
        player=RecPlayer(), asr_key="")
    return svc, chat


def test_plugin_turn_proposal_reaches_llm_with_speaker_name(qapp):
    svc, chat = _make_service()
    try:
        proposal = TurnProposal(
            source="danmaku",
            tier=1,
            items=(
                _PluginItem("主播今天唱什么歌？", who="小明", kind="chat", meta={"room": "123"}),
                _PluginItem("土豪 送出了 小心心×2", who="土豪", kind="gift"),
            ),
            prompt="",
            speak=True,
            bubble=True,
            display_prefix="【弹幕】",
            created_ms=1000.0,
            deadline_ms=0,
        )
        assert proposal.to_dict()["bubble"] is True
        assert skill_speaker_preserved(proposal)
        assert svc.submit_external(proposal) is True
        svc._pump()
        assert len(chat.sent) == 1, "提案经泵应产出一次 LLM 请求"
        content = chat.sent[0][1][-1]["content"]
        assert "小明" in content
        assert "主播今天唱什么歌" in content
        assert "<external_content" in content
        # 插件旧式非 bool bubble 契约：对象内部强制 bool，显示文本不丢
        legacy = TurnProposal(source="danmaku", prompt="hi", bubble="小明：你好")
        assert legacy.bubble is True
        assert legacy.display_prefix == "小明：你好"
    finally:
        svc.stop()


def skill_speaker_preserved(proposal) -> bool:
    data = proposal.to_dict()
    assert set(data) >= {
        "source", "tier", "items", "prompt", "speak", "bubble",
        "display_prefix", "created_ms", "deadline_ms",
    }
    item = data["items"][0]
    assert item["text"] == "主播今天唱什么歌？"
    assert item["who"] == "小明"
    assert item["kind"] == "chat"
    assert item["meta"]["who"] == "小明"
    assert item["meta"]["room"] == "123"
    assert data["items"][1]["kind"] == "gift"
    return True


def _write_plugin(plugins_dir: Path, source: str, *, plugin_id: str = "bridge-live") -> Path:
    plugin_dir = plugins_dir / plugin_id / "1.0.0"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.py").write_text(source, encoding="utf-8")
    sha = compute_plugin_sha256(plugin_dir)
    manifest = {
        "id": plugin_id,
        "name": "桥接测试插件",
        "version": "1.0.0",
        "api_version": 1,
        "core_requires": ">=0.1.0,<1.0.0",
        "schema_version": 1,
        "kind": "in_process",
        "entrypoint": "plugin.py",
        "capabilities": ["voice.external_input", "settings.domain"],
        "integrity": {"sha256": sha},
        "license": {"name": "Test", "type": "proprietary", "trial_days": 7},
    }
    (plugin_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return plugin_dir


def test_source_emit_coerces_plugin_event_and_single_dict_status(tmp_path):
    source = '''
class Evt:
    def __init__(self, **kw):
        self.__dict__.update(kw)

class Source:
    def start(self, emit, status=None):
        emit(Evt(source="bili", kind="chat", who="小明", text="你好主播",
                 user_id="42", native_id="n1", ts=1700000000.0,
                 meta={"room": "123"}))
        emit({"type": "superchat", "nickname": "老板", "content": "加油",
              "uid": "99", "ts_ms": 1700000000123})
        emit(Evt())  # 真正不可转换（无文本/无人）：只记一次 invalid_event
        if status:
            status({"state": "running", "connected": True, "platform": "bili",
                    "room": "123", "reconnects": 0})
    def stop(self):
        pass
    def status(self):
        return "running"

class Plugin:
    def start(self, ctx):
        ctx.register_source(Source())
    def stop(self):
        pass
    def status(self):
        return {"source": {"state": "running", "connected": True,
                           "platform": "bili", "room": "123"}}

def create_plugin():
    return Plugin()
'''
    plugins_dir = tmp_path / "plugins"
    _write_plugin(plugins_dir, source)
    events = []
    statuses = []
    host = PluginHost(
        plugins_dir=plugins_dir,
        state_path=tmp_path / "plugins.json",
        core_version="0.1.0",
        public_key=None,
        on_event=lambda pid, event: events.append((pid, event)),
        on_source_status=lambda pid, state, detail=None: statuses.append((pid, state, detail)),
    )
    host.discover()
    assert host.enable("bridge-live", start=True) is True
    try:
        assert len(events) == 2
        first = events[0][1]
        assert isinstance(first, InputEvent)
        assert first.who == "小明" and first.text == "你好主播"
        assert first.user_id == "42" and first.meta.get("who") == "小明"
        assert first.meta.get("room") == "123"
        assert first.ts == pytest.approx(1700000000.0)
        second = events[1][1]
        assert second.who == "老板" and second.text == "加油"
        assert second.kind == "superchat"
        assert second.ts == pytest.approx(1700000000.123)

        status = host.plugin_status("bridge-live")
        diagnostics = [item for item in status["diagnostics"]
                       if item.get("code") == "invalid_event"]
        assert len(diagnostics) == 1  # 只有真正无文本事件记诊断，且不刷屏
        assert status["last_source_status"]["state"] == "running"
        assert isinstance(status["last_source_status"]["state"], str)
        assert status["last_source_status"]["connected"] is True
        assert status["last_source_status"]["room"] == "123"
        assert statuses and statuses[-1][1] == "running"

        # 单 dict 状态（插件 source_adapter 形态）再次更新，state 仍是字符串
        emit_status = host._source_status("bridge-live")
        emit_status({"state": "reconnecting", "connected": False,
                     "error": "网络断开", "hint": "检查代理", "reconnects": 3})
        latest = host.plugin_status("bridge-live")["last_source_status"]
        assert latest["state"] == "reconnecting"
        assert latest["connected"] is False
        assert latest["error"] == "网络断开"
        assert latest["hint"] == "检查代理"
        assert latest["reconnects"] == 3

        runtime = host.plugin_runtime_status("bridge-live")
        assert runtime is not None and runtime["source"]["state"]
        assert isinstance(runtime["source"]["state"], str)
    finally:
        host.stop_all()


def test_voice_cancel_hook_and_submit_result_propagation(tmp_path):
    source = '''
class Plugin:
    def start(self, ctx):
        ctx.config.set("submit", ctx.voice.submit(__import__("pet.plugin_api", fromlist=["TurnProposal"]).TurnProposal(source="x", prompt="hi")))
        ctx.config.set("cancel", ctx.voice.cancel_external("danmaku"))
    def stop(self):
        pass
def create_plugin():
    return Plugin()
'''
    plugins_dir = tmp_path / "plugins"
    _write_plugin(plugins_dir, source)
    proposals = []
    cancels = []

    def on_proposal(pid, proposal):
        proposals.append((pid, proposal))
        return False

    def on_cancel(pid, src=None):
        cancels.append((pid, src))
        return True

    host = PluginHost(
        plugins_dir=plugins_dir,
        state_path=tmp_path / "plugins.json",
        core_version="0.1.0",
        public_key=None,
        on_proposal=on_proposal,
        on_cancel=on_cancel,
    )
    host.discover()
    host.enable("bridge-live", start=True)
    try:
        assert host.config_snapshot("bridge-live")["submit"] is False
        assert host.config_snapshot("bridge-live")["cancel"] is True
        assert proposals and proposals[0][0] == "bridge-live"
        assert cancels == [("bridge-live", "danmaku")]
    finally:
        host.stop_all()
