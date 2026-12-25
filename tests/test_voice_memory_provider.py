# -*- coding: utf-8 -*-
"""语音链路记忆回调接线（memory_provider）与宿主适配器测试。

覆盖：
1. 核心 ``VoiceChatService`` 可选 ``memory_provider``：ASR 终句召回、只注入最新
   user 尾部、system 静态前缀与历史不变、无 provider 行为不变、异常降级不阻断；
2. 只有真正播出过的麦回合才把用户说出口的文本写入记忆（投机作废/错误/未播不入）；
3. ``pet.memory.voice_adapter.VoiceMemoryAdapter``：通道归一、异常兜底、线程安全、
   只写用户文本不写助手回复；
4. ``pet/voice_factory`` 按配置开关可选注入适配器（默认开启、构建失败不阻断）；
5. 核心包 import 隔离：``realtime_voice_chat.service`` 不得拉起 ``pet`` / PySide6。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from realtime_voice_chat.arbiter import MIC
from realtime_voice_chat.service import DEFAULT_SYSTEM_PROMPT, VoiceChatService
from realtime_voice_chat.tts import StreamFormat, TtsStream

REPO_ROOT = Path(__file__).resolve().parents[1]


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
    def __init__(self):
        self.asked = []

    def open_stream(self, text, plan=None):
        self.asked.append(text)
        return TtsStream(StreamFormat(32000), [b"\x00\x01" * 1600])


class RecPlayer:
    sample_rate = 0

    def open(self, rate, channels=1, bits=16):
        self.sample_rate = rate

    def write(self, pcm):
        pass

    def reset(self):
        pass


def make_service(**kwargs):
    chat = FakeChat()
    tts = FakeTts()
    player = RecPlayer()
    # 本文件聚焦记忆召回注入的旧消息形状；语音场景契约由 test_voice_scene 覆盖。
    kwargs.setdefault("scene_understanding", False)
    svc = VoiceChatService(
        chat_service=chat, provider_config=object(),
        tts=tts, player=player, asr_key="", **kwargs)
    return svc, chat, tts, player


_TIME_CONTEXT_RE = re.compile(
    r"\n*<time_context>.*?</time_context>\n*", re.DOTALL)


def _without_time_block(content: str) -> str:
    """剥离核心服务附加的 <time_context> 动态块，聚焦记忆注入位置断言。"""
    return _TIME_CONTEXT_RE.sub("\n\n", str(content or "")).strip()


class FakeMemoryProvider:
    def __init__(self, recall_result="<memory_context>\n【相关记忆】用户喜欢乌龙茶\n</memory_context>",
                 *, fail_recall=False, fail_remember=False):
        self.recall_result = recall_result
        self.fail_recall = fail_recall
        self.fail_remember = fail_remember
        self.recalls = []
        self.remembered = []

    def recall(self, query, channel="mic"):
        if self.fail_recall:
            raise RuntimeError("recall boom")
        self.recalls.append((query, channel))
        return self.recall_result

    def remember_turn(self, user_text, reply="", channel="mic"):
        if self.fail_remember:
            raise RuntimeError("remember boom")
        self.remembered.append((user_text, reply, channel))


# ---------------------------------------------------------------- 核心回调注入位置


def test_recall_injected_only_at_latest_user_tail(qapp):
    from realtime_voice_chat.service import HistoryEntry

    memory_text = "<memory_context>\n【相关记忆】用户喜欢乌龙茶\n</memory_context>"
    provider = FakeMemoryProvider(recall_result=memory_text)
    svc, chat, _, _ = make_service(memory_provider=provider)
    svc._history = [
        HistoryEntry("user", "旧问题"),
        HistoryEntry("assistant", "旧回答"),
    ]
    svc._on_final("我渴了")

    assert provider.recalls == [("我渴了", "mic")]
    assert len(chat.sent) == 1
    _, messages = chat.sent[0]
    assert messages[0]["content"].startswith(DEFAULT_SYSTEM_PROMPT)
    assert messages[1] == {"role": "user", "content": "旧问题"}
    assert messages[2] == {"role": "assistant", "content": "旧回答"}
    assert messages[-1]["role"] == "user"
    content = _without_time_block(messages[-1]["content"])
    assert content == f"我渴了\n\n{memory_text}"
    assert memory_text not in messages[0]["content"]


def test_build_messages_accepts_text_or_context_result(qapp):
    class ContextProvider:
        def recall(self, query, channel="mic"):
            return {"context": "上下文记忆块"}

    svc, _, _, _ = make_service(memory_provider=ContextProvider())
    messages = svc._build_messages("你好")
    assert messages[0]["content"].startswith(DEFAULT_SYSTEM_PROMPT)
    assert _without_time_block(messages[-1]["content"]) == "你好\n\n上下文记忆块"

    class AttrProvider:
        class Result:
            text = "属性文本记忆"
            context = "属性上下文"

        def recall(self, query, channel="mic"):
            return self.Result()

    svc2, _, _, _ = make_service(memory_provider=AttrProvider())
    messages2 = svc2._build_messages("在吗")
    assert _without_time_block(messages2[-1]["content"]) == "在吗\n\n属性文本记忆"


def test_callable_memory_provider_is_supported(qapp):
    calls = []

    def provider(query, channel="mic"):
        calls.append((query, channel))
        return "可调用记忆"

    svc, chat, _, _ = make_service(memory_provider=provider)
    svc._on_final("测试")
    assert calls == [("测试", "mic")]
    assert _without_time_block(
        chat.sent[0][1][-1]["content"]) == "测试\n\n可调用记忆"


def test_no_provider_keeps_old_messages_unchanged(qapp):
    svc, chat, _, _ = make_service()
    svc._on_final("你好")
    _, messages = chat.sent[0]
    assert messages[0]["content"].startswith(DEFAULT_SYSTEM_PROMPT)
    assert len(messages) == 2
    assert messages[1]["role"] == "user"
    assert _without_time_block(messages[1]["content"]) == "你好"


def test_memory_provider_exceptions_do_not_break_voice_chain(qapp):
    provider = FakeMemoryProvider(fail_recall=True, fail_remember=True)
    svc, chat, _, _ = make_service(memory_provider=provider)
    svc._on_final("你好")
    assert len(chat.sent) == 1
    assert _without_time_block(chat.sent[0][1][-1]["content"]) == "你好"

    svc._turn_user_text = "你好"
    svc._spoken_text = "我在。"
    svc._turn_source = MIC
    svc._commit_turn()  # remember 抛错也不得影响入史/语音链路
    assert [m["content"] for m in svc._history] == ["你好", "我在。"]
    assert svc._turn_user_text == ""


def test_remember_only_for_spoken_mic_turn(qapp):
    provider = FakeMemoryProvider(recall_result="")
    svc, chat, _, _ = make_service(memory_provider=provider)

    # 未播出（TTS 失败/静音）：不入史也不入记忆
    svc._turn_user_text = "没播出的话"
    svc._spoken_text = ""
    svc._turn_source = MIC
    svc._commit_turn()
    assert provider.remembered == []

    # 投机作废轮：清空用户文本，不入记忆
    svc._turn_user_text = "投机作废"
    svc._spoken_text = "作废回复"
    svc._speculative = True
    svc._spec_text = "投机"
    svc._on_endpoint("speech_resume")
    svc._commit_turn()
    assert provider.remembered == []

    # 正常播出回合经 done 收尾：只记录用户说出口的文本
    svc._on_final("记住我喜欢猫")
    svc._turn_user_text = "记住我喜欢猫"
    svc._spoken_text = "好的，记住了。"
    svc._turn_source = MIC
    svc._inbox.put(("done", svc._generation))
    svc._pump()
    assert len(provider.remembered) == 1
    user_text, reply, channel = provider.remembered[0]
    assert user_text == "记住我喜欢猫"
    assert "记住我喜欢猫" in user_text
    assert reply == "好的，记住了。"
    assert channel == "mic"


def test_external_turn_skips_memory_recall_and_remember(qapp):
    from realtime_voice_chat.arbiter import TurnProposal

    provider = FakeMemoryProvider(recall_result="")
    svc, chat, _, _ = make_service(memory_provider=provider)
    svc.submit_external(TurnProposal(source="plugin", text="外部问题"))
    svc._pump()
    assert len(chat.sent) == 1
    assert provider.recalls == []
    svc._turn_user_text = "<external_content>外部问题</external_content>"
    svc._spoken_text = "欢迎"
    svc._turn_source = "plugin"
    svc._commit_turn()
    assert provider.remembered == []


# ---------------------------------------------------------------- 适配器


class FakeMemoryService:
    def __init__(self):
        self.recalls = []
        self.added = []
        self.fail = False

    def recall(self, query, channel=None, **kwargs):
        if self.fail:
            raise RuntimeError("service recall boom")
        self.recalls.append((query, channel))
        return {"text": "记忆内容"}

    def add(self, text, **kwargs):
        if self.fail:
            raise RuntimeError("service add boom")
        self.added.append((text, kwargs))
        return {"text": text}


def test_adapter_recall_channel_normalization_and_exception_safe():
    from pet.memory.voice_adapter import VoiceMemoryAdapter

    service = FakeMemoryService()
    adapter = VoiceMemoryAdapter(service, channel="mic")
    assert adapter.recall("你好") == "记忆内容"
    assert service.recalls[-1] == ("你好", "mic")
    assert adapter.recall("你好", channel="voice") == "记忆内容"
    assert service.recalls[-1] == ("你好", "mic")  # voice 归一为配置通道 mic
    assert adapter.recall("你好", channel="file") == "记忆内容"
    assert service.recalls[-1] == ("你好", "file")

    service.fail = True
    assert adapter.recall("你好") == ""
    assert adapter.remember_turn("你好") is None
    assert adapter.remember("你好") is None


def test_adapter_remember_only_user_text_ignores_reply():
    from pet.memory.voice_adapter import VoiceMemoryAdapter

    service = FakeMemoryService()
    adapter = VoiceMemoryAdapter(service, channel="mic")
    adapter.remember_turn("我喜欢喝乌龙茶", "哈哈我也喜欢")
    assert len(service.added) == 1
    text, kwargs = service.added[0]
    assert text == "我喜欢喝乌龙茶"
    assert "哈哈我也喜欢" not in str(kwargs)
    assert kwargs["source_type"] == "voice"
    assert kwargs["meta"]["channel"] == "mic"


def test_adapter_with_real_memory_service(tmp_path):
    from pet.memory.service import MemoryService
    from pet.memory.voice_adapter import VoiceMemoryAdapter

    service = MemoryService(
        tmp_path / "memory.db", character_id="c1", channel="mic",
        semantic_enabled=False)
    try:
        adapter = VoiceMemoryAdapter(service, channel="mic")
        adapter.remember_turn("我喜欢喝乌龙茶", "好的")
        entries = service.load()
        assert len(entries) == 1
        assert entries[0]["text"] == "我喜欢喝乌龙茶"
        assert entries[0]["source_type"] == "voice"
        assert "好的" not in str(entries[0])
        recalled = adapter.recall("乌龙茶")
        assert "乌龙茶" in recalled
    finally:
        service.close()


def test_adapter_is_thread_safe():
    from pet.memory.voice_adapter import VoiceMemoryAdapter

    service = FakeMemoryService()
    adapter = VoiceMemoryAdapter(service, channel="mic")
    errors = []

    def worker(i):
        try:
            for j in range(5):
                adapter.recall(f"查询{i}-{j}")
                adapter.remember_turn(f"用户{i}喜欢喝乌龙茶{j}", "回复")
        except Exception as exc:  # pragma: no cover - 失败时给出原因
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5.0)
    assert errors == []
    assert len(service.added) == 40
    assert len(service.recalls) == 40


def test_voice_memory_enabled_defaults_on_and_respects_switches():
    """缺键按开（与 config 默认值、设置页默认一致）；显式假值与总开关仍能关掉。"""
    from pet.memory.voice_adapter import voice_memory_enabled

    assert voice_memory_enabled({}) is True
    assert voice_memory_enabled({"voice_chat_memory_enabled": None}) is True
    assert voice_memory_enabled({"voice_chat_memory_enabled": "false"}) is False
    assert voice_memory_enabled({"voice_chat_memory_enabled": False}) is False
    assert voice_memory_enabled({"voice_chat_memory_enabled": True,
                                 "chat_memory_enabled": False}) is False


def test_voice_memory_default_is_on_in_config_and_adapter(tmp_path):
    """缺省口径两处一致：Config 默认值与适配器缺键。"""
    from pet.config import Config
    from pet.memory.voice_adapter import voice_memory_enabled

    assert Config(base=tmp_path).data["voice_chat_memory_enabled"] is True
    assert voice_memory_enabled({}) is True


# ---------------------------------------------------------------- factory 接线


class StubConfig:
    def __init__(self, data=None):
        self.data = dict(data or {})

    def get(self, key, default=None):
        return self.data.get(key, default)

    def chat_settings(self):
        from types import SimpleNamespace

        from pet.chat.models import ProviderConfig

        return SimpleNamespace(active_config=ProviderConfig(
            "openai-main", name="DeepSeek", base_url="https://api.deepseek.com",
            chat_path="/v1/chat/completions", model="deepseek-flash",
            api_key_ref="provider/openai-main", api_key="",
            timeout=60.0, temperature=0.7, max_tokens=512,
        ))



@pytest.fixture
def factory_keys(monkeypatch):
    from pet import voice_factory as factory

    store = {"voice_chat/doubao_key": "asr-key", "provider/openai-main": "llm-key"}
    monkeypatch.setattr(factory.tts_secrets, "get", lambda ref: store.get(ref))
    return store


@pytest.fixture
def factory_fake_player(monkeypatch):
    from pet import voice_factory as factory

    class P:
        sample_rate = 0

        def open(self, *a, **k):
            pass

        def write(self, pcm):
            pass

        def reset(self):
            pass

    monkeypatch.setattr(factory, "StreamPlayer", P)
    return P


def test_factory_memory_provider_defaults_and_switches(
        qapp, factory_keys, factory_fake_player, tmp_path):
    from pet import voice_factory as factory
    from pet.memory.voice_adapter import VoiceMemoryAdapter

    cfg = StubConfig({"memory_semantic_enabled": False})  # 缺键 = 默认开
    cfg.dir = tmp_path
    svc = factory.build_voice_chat_service(cfg)
    try:
        assert isinstance(svc._memory_provider, VoiceMemoryAdapter)
    finally:
        service = getattr(svc._memory_provider, "memory_service", None)
        if service is not None:
            service.close()

    cfg_off = StubConfig({"voice_chat_memory_enabled": "false"})
    cfg_off.dir = tmp_path
    svc_off = factory.build_voice_chat_service(cfg_off)
    assert svc_off._memory_provider is None

    cfg_master_off = StubConfig({
        "voice_chat_memory_enabled": True,
        "chat_memory_enabled": False,
    })
    cfg_master_off.dir = tmp_path
    svc_master_off = factory.build_voice_chat_service(cfg_master_off)
    assert svc_master_off._memory_provider is None


def test_factory_injects_memory_adapter_when_enabled(
        qapp, factory_keys, factory_fake_player, tmp_path):
    from pet import voice_factory as factory
    from pet.memory.voice_adapter import VoiceMemoryAdapter

    cfg = StubConfig({
        "voice_chat_memory_enabled": True,
        "memory_semantic_enabled": False,
    })
    cfg.dir = tmp_path
    svc = factory.build_voice_chat_service(cfg)
    try:
        assert isinstance(svc._memory_provider, VoiceMemoryAdapter)
        assert svc._memory_provider.channel == "mic"
        assert svc._memory_provider.memory_service is not None
    finally:
        service = getattr(svc._memory_provider, "memory_service", None)
        if service is not None:
            service.close()


def test_factory_explicit_memory_service_injection(
        qapp, factory_keys, factory_fake_player):
    from pet import voice_factory as factory
    from pet.memory.voice_adapter import VoiceMemoryAdapter

    fake_service = FakeMemoryService()
    svc = factory.build_voice_chat_service(StubConfig(), memory_service=fake_service)
    assert isinstance(svc._memory_provider, VoiceMemoryAdapter)
    assert svc._memory_provider.memory_service is fake_service
    assert svc._memory_provider.channel == "mic"


def test_factory_memory_adapter_failure_is_isolated(
        qapp, factory_keys, factory_fake_player, tmp_path, monkeypatch):
    from pet import voice_factory as factory
    from pet.memory.service import MemoryService

    def boom(*args, **kwargs):
        raise RuntimeError("memory db unavailable")

    monkeypatch.setattr(MemoryService, "for_config", classmethod(boom))
    cfg = StubConfig({
        "voice_chat_memory_enabled": True,
        "memory_semantic_enabled": False,
    })
    cfg.dir = tmp_path
    svc = factory.build_voice_chat_service(cfg)
    assert isinstance(svc, VoiceChatService)
    assert svc._memory_provider is None


# ---------------------------------------------------------------- import 隔离


def test_core_service_import_does_not_load_pet_or_qt():
    code = (
        "import sys\n"
        "import realtime_voice_chat.service\n"
        "bad = [m for m in sys.modules if "
        "m == 'pet' or m.startswith('pet.') or "
        "m == 'PySide6' or m.startswith('PySide6.')]\n"
        "print(','.join(sorted(bad)))\n"
        "raise SystemExit(1 if bad else 0)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, (
        f"核心包 import 隔离被破坏，额外加载：{result.stdout.strip()} "
        f"{result.stderr.strip()}"
    )
