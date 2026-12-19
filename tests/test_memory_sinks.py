# -*- coding: utf-8 -*-
"""外部来源记忆接线测试：文件卡 / 弹幕 / 屏幕元数据 + 旧 JSON 迁移清理。

覆盖：触发点、两个开关、external/fact/private(public) 信任与可见性、TTL、
去重/限频、不存全文/刷屏原文/标题、异常隔离、设置清理。
"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from pet.config import Config
from pet.memory import MemoryService
from pet.memory.sinks import (
    DanmakuMemorySink,
    FileMemorySink,
    ScreenMemorySink,
    build_memory_service,
    clear_danmaku_memory,
    clear_proactive_memory,
    memory_external_write_enabled,
)

SHA = hashlib.sha256(b"hello-file").hexdigest()


def _config(tmp_path, **overrides) -> Config:
    cfg = Config(base=tmp_path)
    cfg.set("memory_semantic_enabled", False)
    for key, value in overrides.items():
        cfg.set(key, value)
    return cfg


def _service(config, channel: str = "chat") -> MemoryService:
    return MemoryService.for_config(
        config,
        character_id="shenshen",
        channel=channel,
        semantic_enabled=False,
    )


def _dump(entries) -> str:
    return json.dumps(entries, ensure_ascii=False)


# ---------------------------------------------------------------- 开关
def test_switches_gate_all_external_sinks(tmp_path):
    cfg = _config(tmp_path, chat_memory_enabled=False)
    assert memory_external_write_enabled(cfg) is False
    assert FileMemorySink(cfg).record("a.txt", SHA, "摘要") is None
    assert ScreenMemorySink(cfg).record("Code.exe", "", "写代码") is None
    danmaku = DanmakuMemorySink(cfg, batch_window_seconds=0)
    assert danmaku.ingest({"type": "chat", "who": "甲", "text": "记住：我喜欢猫"}) is None
    assert not (cfg.dir / "memory.db").exists()

    cfg.set("chat_memory_enabled", True)
    cfg.set("chat_memory_external_write", False)
    assert memory_external_write_enabled(cfg) is False
    assert FileMemorySink(cfg).record("a.txt", SHA, "摘要") is None
    assert ScreenMemorySink(cfg).record("Code.exe", "", "写代码") is None
    assert DanmakuMemorySink(cfg).ingest({"type": "chat", "text": "你好"}) is None
    assert not (cfg.dir / "memory.db").exists()


def test_external_write_string_switch_values(tmp_path):
    cfg = _config(tmp_path, chat_memory_external_write="no")
    assert memory_external_write_enabled(cfg) is False
    cfg.set("chat_memory_external_write", "yes")
    assert memory_external_write_enabled(cfg) is True
    cfg.set("chat_memory_enabled", "0")
    assert memory_external_write_enabled(cfg) is False


# ---------------------------------------------------------------- 文件卡
def test_file_memory_sink_writes_card_metadata_ttl_and_no_full_text(tmp_path):
    cfg = _config(tmp_path)
    sink = FileMemorySink(cfg)
    try:
        entry = sink.record(
            "notes.md",
            SHA,
            "这是文件摘要",
            ["要点一", "要点二"],
            source_id=SHA,
        )
        assert entry is not None
        assert entry.source_type == "file"
        assert entry.trust == "external"
        assert entry.layer == "fact"
        assert entry.visibility == "private"
        assert entry.valid_to is not None
        assert entry.meta.get("ttl_days") == 90
        assert entry.meta.get("filename") == "notes.md"
        assert entry.meta.get("sha256") == SHA
        assert entry.meta.get("key_points") == ["要点一", "要点二"]
        assert "这是文件摘要" in entry.text
        assert "要点一" in entry.context
        service = sink.memory_service
        assert service is not None
        assert len(service.load()) == 1
    finally:
        sink.close()

    verify = _service(cfg)
    try:
        loaded = verify.load()
        assert len(loaded) == 1
        assert loaded[0]["source_type"] == "file"
        assert loaded[0]["trust"] == "external"
        assert loaded[0]["layer"] == "fact"
        assert loaded[0]["visibility"] == "private"
    finally:
        verify.close()


def test_file_interpret_finished_writes_file_card_without_full_text(tmp_path):
    from tests.test_file_interpret import (
        FakeChatService,
        _FakeWin,
        _confirm_button,
        _qapp,
    )

    _qapp()
    win = _FakeWin(tmp_path, data={"memory_semantic_enabled": False})
    chat = FakeChatService()
    from pet.file_interpret import FileInterpretController

    controller = FileInterpretController(win, service_factory=lambda: chat)
    note = tmp_path / "note.md"
    full_text = "FULL_FILE_BODY_SECRET_SHOULD_NOT_BE_STORED"
    note.write_text(full_text, encoding="utf-8")
    digest = hashlib.sha256(note.read_bytes()).hexdigest()

    controller.offer([str(note)])
    _confirm_button(win)()
    reply = "摘要：这是一份测试笔记\n- 要点A\n- 要点B"
    chat.finished.emit("rid-1", reply)
    _qapp().processEvents()

    service = MemoryService.for_config(
        win.cfg, character_id="shenshen", channel="file", semantic_enabled=False
    )
    try:
        entries = service.load()
        assert len(entries) == 1
        item = entries[0]
        assert item["source_type"] == "file"
        assert item["trust"] == "external"
        assert item["layer"] == "fact"
        assert item["visibility"] == "private"
        assert item["valid_to"] is not None
        assert item["meta"]["ttl_days"] == 90
        assert item["meta"]["filename"] == "note.md"
        assert item["meta"]["sha256"] == digest
        assert "摘要" in item["text"]
        assert any("要点A" in point for point in item["meta"]["key_points"])
        assert full_text not in _dump(entries), "文件卡不得保存文件全文"
    finally:
        service.close()


def test_file_interpret_respects_switch_and_error_path(tmp_path):
    from tests.test_file_interpret import (
        FakeChatService,
        _FakeWin,
        _confirm_button,
        _qapp,
    )

    from pet.file_interpret import FileInterpretController

    _qapp()
    win = _FakeWin(tmp_path, data={
        "memory_semantic_enabled": False,
        "chat_memory_external_write": False,
    })
    chat = FakeChatService()
    controller = FileInterpretController(win, service_factory=lambda: chat)
    note = tmp_path / "off.md"
    note.write_text("内容", encoding="utf-8")
    controller.offer([str(note)])
    _confirm_button(win)()
    chat.finished.emit("rid-1", "摘要")
    _qapp().processEvents()
    assert not (tmp_path / "memory.db").exists(), "关闭外部写入开关时不得建库/写入"

    # 失败路径（error/stopped）不写文件卡
    win2 = _FakeWin(tmp_path / "second", data={"memory_semantic_enabled": False})
    chat2 = FakeChatService()
    controller2 = FileInterpretController(win2, service_factory=lambda: chat2)
    note2 = win2.cfg.dir / "err.md"
    note2.parent.mkdir(parents=True, exist_ok=True)
    note2.write_text("内容", encoding="utf-8")
    controller2.offer([str(note2)])
    _confirm_button(win2)()
    chat2.error.emit("rid-1", "网络失败")
    _qapp().processEvents()
    assert not (win2.cfg.dir / "memory.db").exists()


# ---------------------------------------------------------------- 弹幕
def test_danmaku_sink_batches_digest_ttl_public_and_no_raw_spam(tmp_path):
    cfg = _config(tmp_path)
    service = _service(cfg, channel="danmaku")
    now = [1000.0]
    sink = DanmakuMemorySink(
        cfg,
        memory_service=service,
        session_id="bili:2233",
        batch_window_seconds=100.0,
        min_interval_seconds=0,
        clock=lambda: now[0],
    )
    try:
        spam = "刷屏原文ABCDEFG不落盘"
        sink.ingest(
            {"type": "chat", "who": "甲", "user_id": "u1", "text": spam},
            now=now[0],
        )
        sink.ingest(
            {"type": "gift", "who": "乙", "user_id": "u2", "gift": "小心心"},
            now=now[0],
        )
        assert sink.flush(now=now[0]) is not None
        entries = service.load()
        assert len(entries) == 1
        item = entries[0]
        assert item["source_type"] == "danmaku"
        assert item["trust"] == "external"
        assert item["layer"] == "topic"
        assert item["visibility"] == "public"
        assert item["valid_to"] is not None
        assert item["meta"]["ttl_days"] == 7
        assert item["meta"]["session_id"] == "bili:2233"
        assert item["meta"]["message_count"] == 2
        assert "弹幕摘要" in item["text"]
        dumped = _dump(entries)
        assert spam not in dumped, "聚合摘要不得保存刷屏原文"
        assert "小心心" in dumped
    finally:
        sink.close()
        service.close()


def test_danmaku_sink_single_requires_explicit_and_relevance_gate(tmp_path):
    cfg = _config(tmp_path)
    service = _service(cfg, channel="danmaku")
    gate_ok = lambda _text, _meta: True  # noqa: E731
    sink = DanmakuMemorySink(
        cfg,
        memory_service=service,
        session_id="s1",
        batch_window_seconds=100.0,
        min_interval_seconds=0,
        relevance_gate=gate_ok,
    )
    try:
        sink.ingest({"type": "chat", "who": "甲", "text": "记住：我喜欢猫"})
        sink.ingest({"type": "chat", "who": "乙", "text": "今天天气不错"})
        facts = [
            item for item in service.load()
            if item["source_type"] == "danmaku" and item["layer"] == "fact"
        ]
        assert len(facts) == 1
        item = facts[0]
        assert item["trust"] == "external"
        assert item["visibility"] == "public"
        assert item["meta"]["ttl_days"] == 7
        assert item["meta"]["explicit"] is True
        assert "我喜欢猫" in item["text"]
    finally:
        sink.close()

    service2 = _service(cfg, channel="danmaku")
    sink2 = DanmakuMemorySink(
        cfg,
        memory_service=service2,
        session_id="s2",
        batch_window_seconds=100.0,
        min_interval_seconds=0,
        relevance_gate=lambda _text, _meta: False,
    )
    try:
        sink2.ingest({"type": "chat", "who": "甲", "text": "记住：我喜欢猫"})
        assert not [
            item for item in service2.load()
            if item["layer"] == "fact" and item["source_id"] == "s2"
        ], "相关性门拒绝时不得写单条"
        sink2.ingest({"type": "chat", "who": "甲", "text": "我是小明"})
        assert not [
            item for item in service2.load()
            if item["layer"] == "fact" and item["source_id"] == "s2"
        ]
    finally:
        sink2.close()
        service2.close()
        service.close()


def test_danmaku_sink_rate_limit_and_window_flush(tmp_path):
    cfg = _config(tmp_path)
    service = _service(cfg, channel="danmaku")
    now = [1000.0]
    sink = DanmakuMemorySink(
        cfg,
        memory_service=service,
        session_id="s1",
        batch_window_seconds=2.0,
        min_interval_seconds=60.0,
        clock=lambda: now[0],
    )
    try:
        sink.ingest({"type": "chat", "who": "a", "text": "主播怎么配置"}, now=now[0])
        # 窗口内不刷出
        assert service.load() == []
        # 窗口到期后下一条触发上一批刷出
        now[0] = 1003.0
        sink.ingest({"type": "chat", "who": "b", "text": "今天聊什么"}, now=now[0])
        assert len(service.load()) == 1
        # 限频窗口内不同批次被跳过
        now[0] = 1010.0
        sink.flush(now=now[0])
        assert len(service.load()) == 1
    finally:
        sink.close()
        service.close()


def test_danmaku_clear_removes_only_danmaku_entries(tmp_path):
    cfg = _config(tmp_path)
    service = _service(cfg, channel="danmaku")
    sink = DanmakuMemorySink(
        cfg,
        memory_service=service,
        session_id="s1",
        batch_window_seconds=0,
        min_interval_seconds=0,
    )
    try:
        sink.ingest({"type": "chat", "who": "a", "text": "主播好"})
        service.add("用户事实", layer="user", source_type="manual")
    finally:
        sink.close()
        service.close()
    assert clear_danmaku_memory(cfg) is True
    verify = _service(cfg)
    try:
        loaded = verify.load()
        assert len(loaded) == 1
        assert loaded[0]["source_type"] == "manual"
    finally:
        verify.close()


# ---------------------------------------------------------------- 屏幕
def test_screen_sink_metadata_only_ttl_one_day_and_no_title(tmp_path):
    cfg = _config(tmp_path)
    sink = ScreenMemorySink(cfg, source_type="screen")
    try:
        entry = sink.record("chrome.exe", "机密标题.docx", "上网")
        assert entry is not None
        assert entry.source_type == "screen"
        assert entry.trust == "external"
        assert entry.layer == "fact"
        assert entry.visibility == "private"
        assert entry.valid_to is not None
        assert entry.meta.get("ttl_days") == 1
        assert entry.meta.get("process") == "chrome.exe"
        assert entry.meta.get("activity") == "上网"
        service = sink.memory_service
        assert service is not None
        dumped = _dump(service.load())
        assert "机密" not in dumped
        assert "title" not in dumped
        latest = sink.latest()
        assert latest["process"] == "chrome.exe"
        assert latest["activity"] == "上网"
        assert sink.clear() is True
        assert sink.load() == []
    finally:
        sink.close()


def test_proactive_source_sink_has_one_day_ttl(tmp_path):
    cfg = _config(tmp_path)
    sink = ScreenMemorySink(cfg, source_type="proactive")
    try:
        entry = sink.record("Code.exe", "", "写代码")
        assert entry is not None
        assert entry.source_type == "proactive"
        assert entry.trust == "external"
        assert entry.layer == "fact"
        assert entry.visibility == "private"
        assert entry.valid_to is not None
        assert entry.meta.get("ttl_days") == 1
    finally:
        sink.close()


def test_vision_bridge_writes_screen_metadata_without_title(tmp_path):
    from PySide6.QtGui import QImage

    from pet import vision as vision_mod
    from pet.screen_capture import vision_bridge

    cfg = _config(tmp_path)
    service = _service(cfg, channel="screen")
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(
            vision_bridge, "resolve_chat_context",
            lambda _cfg: (SimpleNamespace(), "sys"),
        )
        monkeypatch.setattr(
            vision_bridge, "image_to_jpeg_bytes", lambda *_a, **_k: b"jpeg"
        )
        monkeypatch.setattr(
            vision_mod, "foreground_app_info",
            lambda: "chrome.exe | 机密网页标题",
        )
        monkeypatch.setattr(
            vision_mod, "ask_about_screen", lambda *_a, **_k: "看到了"
        )
        channel = vision_bridge.ChatVisionChannel(cfg, memory_service=service)
        image = QImage(4, 4, QImage.Format.Format_RGB32)
        assert channel(image) == "看到了"
        entries = service.load()
        assert len(entries) == 1
        item = entries[0]
        assert item["source_type"] == "screen"
        assert item["trust"] == "external"
        assert item["layer"] == "fact"
        assert item["visibility"] == "private"
        assert item["meta"]["ttl_days"] == 1
        assert item["meta"]["process"] == "chrome.exe"
        assert item["meta"]["activity"] == "上网"
        assert "机密" not in _dump(entries)

        # 多轮截图问答：成功回复后同样只写进程/活动元数据
        monkeypatch.setattr(
            vision_mod, "foreground_window_info",
            lambda: {"process": "code.exe", "title": "机密项目.py"},
        )
        monkeypatch.setattr(
            vision_mod, "post_vision_messages", lambda _messages, _p: "答"
        )
        conversation = vision_bridge.VisionConversation(cfg, memory_service=service)
        conversation.start(image)
        assert conversation.ask("这是什么") == "答"
        entries = service.load()
        assert len(entries) == 2
        by_process = {item["meta"]["process"]: item for item in entries}
        newest = by_process["code.exe"]
        assert newest["meta"]["activity"] == "写代码"
        assert "机密" not in _dump(entries)
    finally:
        monkeypatch.undo()
        service.close()


def test_screen_sink_switch_off_does_not_write(tmp_path):
    cfg = _config(tmp_path, chat_memory_external_write=False)
    sink = ScreenMemorySink(cfg, source_type="screen")
    assert sink.record("chrome.exe", "标题", "上网") is None
    assert sink.load() == []
    assert sink.latest() is None
    assert not (cfg.dir / "memory.db").exists()


# ---------------------------------------------------------------- 清理 / 迁移 / 异常
def test_clear_proactive_memory_migrates_and_clears_legacy_json(tmp_path):
    cfg = _config(tmp_path)
    legacy = cfg.dir / "proactive_screen_memory.json"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text(
        json.dumps({"entries": [
            {"ts": 1.0, "process": "old.exe", "activity": "上网"},
        ]}, ensure_ascii=False),
        encoding="utf-8",
    )
    assert clear_proactive_memory(cfg) is True
    assert not legacy.exists(), "旧 JSON 迁移后不得保留原名文件"
    assert (cfg.dir / "proactive_screen_memory.json.migrated").exists()
    verify = _service(cfg, channel="screen")
    try:
        assert verify.store.list_proactive_events() == []
        assert verify.load() == []
    finally:
        verify.close()


def test_clear_proactive_memory_reports_failure_on_service_error(tmp_path, monkeypatch, caplog):
    cfg = _config(tmp_path)
    monkeypatch.setattr(
        MemoryService,
        "for_config",
        classmethod(lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db locked"))),
    )
    with caplog.at_level("WARNING"):
        assert clear_proactive_memory(cfg) is False
    assert clear_proactive_memory(None) is False
    assert "记忆服务初始化失败" in caplog.text


def test_sink_exception_isolation_never_raises(tmp_path):
    cfg = _config(tmp_path)

    class _BrokenService:
        def remember_file(self, *args, **kwargs):
            raise RuntimeError("file boom")

        def remember_danmaku(self, *args, **kwargs):
            raise RuntimeError("danmaku boom")

        def apply_ops(self, *args, **kwargs):
            raise RuntimeError("screen boom")

    assert FileMemorySink(cfg, memory_service=_BrokenService()).record(
        "a.txt", SHA, "摘要"
    ) is None
    sink = ScreenMemorySink(cfg, memory_service=_BrokenService())
    assert sink.record("Code.exe", "", "写代码") is None
    danmaku = DanmakuMemorySink(
        cfg,
        memory_service=_BrokenService(),
        batch_window_seconds=0,
        min_interval_seconds=0,
    )
    assert danmaku.ingest({"type": "chat", "who": "甲", "text": "记住：我喜欢猫"}) is None
    assert danmaku.ingest("not-a-mapping") is None
    assert build_memory_service(None) is None
