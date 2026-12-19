# -*- coding: utf-8 -*-
"""退出收口：语音快停、本地服务优先停止、单步异常隔离（offscreen，无网络/进程）。"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from realtime_voice_chat.service import VoiceChatService


class _Signal:
    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args):
        for slot in list(self._slots):
            slot(*args)


class _Chat:
    def __init__(self):
        self.delta = _Signal()
        self.finished = _Signal()
        self.error = _Signal()
        self.stops = 0

    def send(self, messages, config):
        return "rid1"

    def stop(self):
        self.stops += 1


class _Tts:
    def open_stream(self, text, plan=None):
        raise AssertionError("stop 不应调用 TTS")


class _Player:
    def __init__(self):
        self.resets = 0

    def reset(self):
        self.resets += 1


class _Writer:
    def __init__(self):
        self.timeouts = []
        self.results = []

    def close(self, timeout=2.0):
        self.timeouts.append(timeout)
        self.results.append(True)
        return True


def _make_service():
    svc = VoiceChatService(
        chat_service=_Chat(), provider_config=object(), tts=_Tts(),
        player=_Player(), asr_key="", log=lambda *_args, **_kw: None)
    writer = _Writer()
    svc._history_writer = writer
    return svc, writer


@pytest.mark.core
def test_stop_fast_path_uses_short_bounded_join_timeouts():
    svc, writer = _make_service()
    svc.submit_external({"source": "plugin", "text": "外部提案"})
    svc.stop(join_timeout=0.8)
    assert writer.timeouts == [0.8]
    assert svc._external_queue.empty()
    assert svc._arbiter.external_active is False
    assert svc._arbiter.pending == ()


@pytest.mark.core
def test_stop_default_path_keeps_existing_timeouts():
    svc, writer = _make_service()
    svc.stop()
    assert writer.timeouts == [2.0]


@pytest.mark.core
def test_stop_releases_active_external_turn_and_pending():
    from realtime_voice_chat.arbiter import TurnProposal

    svc, _writer = _make_service()
    svc._arbiter.submit_external(TurnProposal(source="plugin", text="正在跑"))
    svc._arbiter.submit_external(TurnProposal(source="plugin", text="排队"))
    svc.stop(join_timeout=0.5)
    assert svc._arbiter.external_active is False
    assert svc._arbiter.pending == ()
    assert svc._active_turn is None


# ---------------------------------------------------------------- AppShell 退出顺序/隔离
@pytest.fixture(scope="module")
def qapp():
    PySide6 = pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


def test_app_exit_stops_voice_and_local_services_first_and_isolates_errors(
        qapp, tmp_path, monkeypatch):
    from pet import app as app_mod
    from pet.chat import session_store as session_store_mod
    from pet.config import Config

    shell = app_mod.AppShell(qapp, Config(tmp_path), enable_chat=False)
    events = []

    class _Voice:
        def stop(self, join_timeout=None):
            events.append(("voice_stop", join_timeout))
            if join_timeout is None:
                raise AssertionError("退出路径必须传入短 join_timeout")

    class _BrokenChime:
        def stop(self):
            events.append("chime_stop")
            raise RuntimeError("报时收口异常")

    writer_calls = []
    monkeypatch.setattr(
        session_store_mod, "close_all_writers",
        lambda timeout=10.0, permanent=False:
            writer_calls.append((timeout, permanent)) or True)
    monkeypatch.setattr(
        shell, "_sync_tts_service_lifecycle",
        lambda *, wanted: events.append(("tts_stop", wanted)))
    monkeypatch.setattr(
        shell, "_sync_asr_service_lifecycle",
        lambda *, wanted: events.append(("asr_stop", wanted)))
    shell.voice_chat_service = _Voice()
    shell._voice_chat_started = True
    shell.voice_chime_service = _BrokenChime()
    try:
        shell._on_about_to_quit()  # 报时 stop 抛错不得中断后续收口

        assert ("voice_stop", 0.8) in events
        labels = [e[0] if isinstance(e, tuple) else e for e in events]
        assert labels.index("voice_stop") < labels.index("tts_stop")
        assert labels.index("tts_stop") < labels.index("asr_stop")
        assert ("tts_stop", False) in events
        assert ("asr_stop", False) in events
        assert shell.voice_chat_service is None
        assert shell._voice_chat_started is False
        assert writer_calls == [(2.0, True)]
    finally:
        app_mod.AppShell._shutdown_live_for_tests()


def test_legacy_right_click_quit_routes_to_app_quit_not_close_pet(qapp, tmp_path):
    """右键「退出」必须退出应用；「关闭这只」保留在托盘逐只菜单。"""
    from pet import app as app_mod
    from pet.config import Config

    shell = app_mod.AppShell(qapp, Config(tmp_path), enable_chat=False)

    class _Win:
        cfg = shell.config

    win = _Win()
    shell.instance._wire_window(win)
    calls = []
    shell.request_app_quit = lambda: calls.append("quit")
    shell.instance._wire_window(win)
    win.on_exit_window()
    assert calls == ["quit"]
    app_mod.AppShell._shutdown_live_for_tests()
