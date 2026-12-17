# -*- coding: utf-8 -*-
"""弹幕配置 live 生效：服务在跑且弹幕签名变了 → stop + 重建服务。"""

from __future__ import annotations

import pytest


class FakeService:
    def __init__(self):
        self.started = 0
        self.stopped = 0

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1


def _bare_shell(tmp_path):
    import pet.app as app_mod
    from pet.config import Config

    cfg = Config(base=tmp_path)
    shell = app_mod.AppShell.__new__(app_mod.AppShell)
    shell.config = cfg
    shell.voice_chat_service = None
    shell._voice_chat_started = False
    shell._voice_chat_danmaku_signature = None
    return shell, cfg


def _wire_builder(shell, monkeypatch, built):
    def ensure():
        existing = getattr(shell, "voice_chat_service", None)
        if existing is not None:
            return existing
        svc = FakeService()
        built.append(svc)
        shell.voice_chat_service = svc
        return svc

    monkeypatch.setattr(shell, "_ensure_voice_chat_service", ensure)


def _started_shell(tmp_path, monkeypatch):
    shell, cfg = _bare_shell(tmp_path)
    cfg.set("voice_chat_enabled", True)
    built: list[FakeService] = []
    _wire_builder(shell, monkeypatch, built)
    shell._sync_voice_chat_service()
    assert len(built) == 1 and built[0].started == 1
    return shell, cfg, built


def test_unchanged_danmaku_config_keeps_running_service(tmp_path, monkeypatch):
    shell, cfg, built = _started_shell(tmp_path, monkeypatch)
    svc = built[0]

    shell._sync_voice_chat_service()

    assert len(built) == 1
    assert svc.stopped == 0 and svc.started == 1
    assert shell.voice_chat_service is svc


@pytest.mark.parametrize(
    "key,value",
    [
        ("voice_chat_danmaku_enabled", True),
        ("voice_chat_danmaku_platform", "bili"),
        ("voice_chat_danmaku_room_id", "12345"),
        ("voice_chat_danmaku_bili_room_id", "12345"),
        ("voice_chat_danmaku_douyin_live_id", "722967869145"),
        ("voice_chat_danmaku_speak", False),
        ("voice_chat_danmaku_batch_window_ms", 1200),
        ("voice_chat_danmaku_cooldown_ms", 4500),
    ],
)
def test_danmaku_config_change_rebuilds_running_service(tmp_path, monkeypatch, key, value):
    shell, cfg, built = _started_shell(tmp_path, monkeypatch)
    old = built[0]

    cfg.set(key, value)
    shell._sync_voice_chat_service()

    assert old.stopped == 1, "旧服务必须先停"
    assert len(built) == 2, "签名变了要重建服务"
    new = built[1]
    assert new is not old
    assert new.started == 1
    assert shell.voice_chat_service is new
    assert shell._voice_chat_started is True


def test_danmaku_cookie_appearing_rebuilds_running_service(tmp_path, monkeypatch):
    import pet.tts_secrets as tts_secrets

    # 先隔离钥匙串再建壳：真机 keyring 里可能已有 cookie（实测存入），
    # 不隔离会让初始签名带 cookie，第一次 sync 就误重建。
    monkeypatch.setattr(tts_secrets, "get", lambda ref: "")
    shell, cfg, built = _started_shell(tmp_path, monkeypatch)
    old = built[0]

    shell._sync_voice_chat_service()
    assert len(built) == 1 and old.stopped == 0

    monkeypatch.setattr(
        tts_secrets,
        "get",
        lambda ref: "SESSDATA=abc" if ref == "voice_chat/danmaku_cookie" else "",
    )
    shell._sync_voice_chat_service()

    assert old.stopped == 1
    assert len(built) == 2 and built[1].started == 1


def test_disable_voice_chat_stops_service_and_clears_signature(tmp_path, monkeypatch):
    shell, cfg, built = _started_shell(tmp_path, monkeypatch)
    old = built[0]

    cfg.set("voice_chat_enabled", False)
    shell._sync_voice_chat_service()

    assert old.stopped == 1
    assert shell.voice_chat_service is None
    assert shell._voice_chat_started is False
    assert shell._voice_chat_danmaku_signature is None


# 纯逻辑核心层（无 Qt）：快门禁 pytest -m core（2026-12-18 分层）
pytestmark = pytest.mark.core
