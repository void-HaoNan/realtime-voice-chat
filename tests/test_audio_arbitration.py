# -*- coding: utf-8 -*-
"""出声仲裁最小闭环（蓝图 C2 / C3 / C4）的回归守卫。

- C2 二次出声抑制：语音对话专用 ChatService 的回复不进全局完成广播，
  助手回复朗读订阅者收不到它（否则语音回复会被再念一遍造成双声）；
- C3 气泡改道：回复气泡未上屏（不可见/飞行期）时每回合至多一次系统通知降级，
  审批态（_interactive_active）仍直接跳过、不改道；
- C4 出声仲裁：语音对话正在播放（_playing 或 state=="speaking"）时报时让位，
  同一通道上的节日/待办/抽签/自言/回复朗读播报入口复用同一道让位缝。
"""
from __future__ import annotations

import threading
from datetime import datetime

import pytest
from PySide6.QtWidgets import QApplication


def _qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


# --------------------------------------------------------------- 假对象
class _FakeChat:
    """只记属性：验证宿主给语音对话专用 chat 关了全局完成广播。"""

    def __init__(self) -> None:
        self.broadcast_finished = True


class _FakeVoiceChatService:
    """最小语音对话服务替身：播放态 / state / 专用 chat / 回调槽。"""

    def __init__(self, *, playing: bool = False, state: str = "listening") -> None:
        self._playing = threading.Event()
        if playing:
            self._playing.set()
        self.state = state
        self._chat = _FakeChat()
        self.on_sentence = None
        self.on_interrupt = None
        self.on_done = None


class _Win:
    def __init__(self) -> None:
        self.bubbles: list[tuple[str, int | None]] = []
        self.occupied = False

    def isVisible(self) -> bool:  # noqa: N802 - 对齐 Qt API
        return True

    def show_bubble(self, text: str, duration_ms: int | None = None) -> bool:
        if self.occupied:
            return False
        self.bubbles.append((text, duration_ms))
        return True


class _App:
    """假 AppShell：VoiceChimeService 只用到 config / win / system_notify。"""

    def __init__(self, config) -> None:
        self.config = config
        self.win = _Win()
        self.notices: list[tuple[str, str]] = []

    def system_notify(self, title: str, message: str, **_kw) -> None:
        self.notices.append((title, message))


class _WorkerSpy:
    instances: list = []

    def __init__(self, text, attempts, paths, on_done) -> None:
        self.text = text
        self.paths = tuple(paths)
        self.on_done = on_done
        _WorkerSpy.instances.append(self)

    def start(self) -> None:
        pass

    def finish(self, path=None, text=None, error="") -> None:
        self.on_done(path or str(self.paths[0]), text or self.text, error)


@pytest.fixture
def chime_service(tmp_path, monkeypatch):
    """一个不打网络、不碰真实播放器的 VoiceChimeService。"""
    import pet.voice.chime_service as svc_mod
    from pet.config import Config
    from pet.voice.chime_service import VoiceChimeService

    _qapp()
    _WorkerSpy.instances = []
    monkeypatch.setattr(svc_mod, "_TTSWorker", _WorkerSpy)
    cfg = Config(base=tmp_path)
    app = _App(cfg)
    service = VoiceChimeService(app)

    class _FakePlayer:
        def __init__(self) -> None:
            self.plays = 0
            self.sources: list[str] = []

        def setSource(self, url) -> None:  # noqa: N802 - 对齐 Qt API
            self.sources.append(str(url))

        def play(self) -> None:
            self.plays += 1

        def stop(self) -> None:
            pass

    class _FakeAudioOut:
        def setVolume(self, value: float) -> None:  # noqa: N802 - 对齐 Qt API
            pass

    service._player = _FakePlayer()
    service._audio_out = _FakeAudioOut()
    service._ensure_player = lambda: True
    yield service, app, cfg
    service.stop()


# ============================================================ C2 二次出声抑制
def test_chat_service_broadcast_finished_false_skips_global_listeners():
    """broadcast_finished=False 的 ChatService 不再把回复广播给全局订阅者。"""
    from pet.chat.service import ChatService

    seen: list[str] = []
    listener = seen.append
    ChatService.register_global_finished(listener)
    try:
        service = ChatService(provider=object())
        service._request_id = "rid-1"
        assert service.broadcast_finished is True, "默认保持既有行为：仍广播"
        service._finished("rid-1", "第一轮回复")
        assert seen == ["第一轮回复"]

        service._request_id = "rid-2"
        service.broadcast_finished = False
        service._finished("rid-2", "语音回复不该被再念一遍")
        assert seen == ["第一轮回复"], "关掉广播标志后全局订阅者收不到"
    finally:
        ChatService.unregister_global_finished(listener)


def test_chat_service_broadcast_flag_default_true_preserved():
    from pet.chat.service import ChatService

    service = ChatService(provider=object())
    assert service.broadcast_finished is True


def test_app_disables_global_broadcast_on_voice_chat_chat_service(monkeypatch):
    """宿主构建语音对话服务后立刻关掉其专用 chat 的全局完成广播。"""
    from pet.app import AppShell

    fake_service = _FakeVoiceChatService()

    def _build(config, *, log=print):
        return fake_service

    import pet.voice_factory as factory_mod

    monkeypatch.setattr(factory_mod, "build_voice_chat_service", _build)
    shell = AppShell.__new__(AppShell)
    shell.config = {"voice_chat_bubble_enabled": True}
    shell._voice_chat_failure_text = None
    shell._voice_chat_config_sig = None
    shell._voice_chat_log = lambda message: None
    shell._voice_chat_config_signature = lambda: ()
    shell._voice_chat_bubble_text = None
    shell._voice_chat_bubble_fallback_notified = False
    shell._overlay_shell = None
    shell.instance = None

    service = shell._ensure_voice_chat_service()
    assert service is fake_service
    assert service._chat.broadcast_finished is False


# ============================================================ C4 出声仲裁
def test_chime_yields_while_voice_chat_is_playing():
    """_playing 置位或 state==speaking 时，报时让位钩子返回 True。"""
    from pet.app import AppShell

    shell = AppShell.__new__(AppShell)
    shell.voice_chat_service = _FakeVoiceChatService(playing=True)
    shell.festival_service = None
    assert shell._chime_should_yield("2026-02-17T09:00#hourly") is True

    shell.voice_chat_service = _FakeVoiceChatService(playing=False, state="speaking")
    assert shell._chime_should_yield("2026-02-17T09:00#hourly") is True

    shell.voice_chat_service = _FakeVoiceChatService(playing=False, state="listening")
    assert shell._chime_should_yield("2026-02-17T09:00#hourly") is False


def test_chime_yield_still_honours_festival_when_voice_chat_idle():
    from pet.app import AppShell

    class _Festival:
        def __init__(self, answer: bool) -> None:
            self.answer = answer
            self.asked: list[str] = []

        def should_speak_at(self, slot: str) -> bool:
            self.asked.append(slot)
            return self.answer

    shell = AppShell.__new__(AppShell)
    shell.voice_chat_service = _FakeVoiceChatService()
    shell.festival_service = _Festival(True)
    assert shell._chime_should_yield("2026-02-17T09:00#hourly") is True
    assert shell.festival_service.asked == ["2026-02-17T09:00#hourly"]

    shell.festival_service = _Festival(False)
    assert shell._chime_should_yield("2026-02-17T09:00#hourly") is False


def test_scheduled_chime_yields_to_playing_voice_chat(chime_service):
    """注入宿主钩子后，语音对话播放中报时槽位整分钟让位（不合成、不发声）。"""
    from pet.app import AppShell

    service, _app, cfg = chime_service
    cfg.set("voice_chime_enabled", True)
    cfg.set("voice_chime_schedule", "hourly")
    service.apply_config()

    shell = AppShell.__new__(AppShell)
    shell.voice_chat_service = _FakeVoiceChatService(playing=True)
    shell.festival_service = None
    service.yield_slot = shell._chime_should_yield

    fired: list[str] = []
    service._fire = lambda sentence, now, bubble=None, **kw: fired.append(sentence)

    service._on_tick(datetime(2026, 2, 17, 9, 0, 5))
    assert fired == [], "语音对话播放中不得报时叠音"
    assert service._last_slot == "2026-02-17T09:00#hourly", "让位也消费槽位"


def test_chime_speak_yields_when_yield_hook_says_so(chime_service):
    """节日/待办/抽签/回复朗读共用的 speak 入口也走让位缝。"""
    service, _app, _cfg = chime_service
    service.yield_slot = lambda slot: True
    fired: list[str] = []
    service._fire = lambda *a, **k: fired.append(a)

    result = service.speak("节日快乐")

    assert result is True
    assert fired == [], "让位时 speak 不得起合成/播放"


def test_self_talk_play_file_yields_when_yield_hook_says_so(chime_service, tmp_path):
    """点击自言走的本地播放入口（play_file）同样让位。"""
    service, _app, _cfg = chime_service
    audio = tmp_path / "line.wav"
    audio.write_bytes(b"RIFF")
    service.yield_slot = lambda slot: True
    played: list[str] = []
    service._play_only = lambda path: played.append(path) or True

    result = service.play_file(str(audio), log_tag="点击自言自语")

    assert result is False
    assert played == []


def test_say_now_yields_when_yield_hook_says_so(chime_service):
    """手动报时同走 _fire，语音对话播放中同样让位（不浪费一次合成）。"""
    service, _app, _cfg = chime_service
    service.yield_slot = lambda slot: True

    def _fail_attempts():
        raise AssertionError("让位时不该探测/合成语音")

    service._usable_attempts = _fail_attempts
    service.say_now("现在是上午九点整。")

    assert _WorkerSpy.instances == []


def test_inflight_chime_result_dropped_if_voice_chat_started_playing(chime_service):
    """合成期间语音对话开始播放：迟到的报时结果不再起播（只保留气泡语义）。"""
    service, _app, _cfg = chime_service
    service.apply_config()
    allow = {"yield": False}
    service.yield_slot = lambda slot: allow["yield"]
    service.say_now("现在是上午九点整。")
    assert len(_WorkerSpy.instances) == 1

    allow["yield"] = True
    _WorkerSpy.instances[0].finish()

    assert service._player.plays == 0, "让位后不得起播"


# ============================================================ C3 气泡改道
def _bubble_shell(tmp_path, *, show_returns: bool, interactive: bool, notify_enabled: bool = True):
    from pet.app import AppShell
    from pet.config import Config

    shell = AppShell.__new__(AppShell)
    shell.config = Config(base=tmp_path)
    shell.config.set("voice_chat_bubble_enabled", True)
    shell.config.set("system_notifications_enabled", notify_enabled)
    shell._voice_chat_bubble_text = None
    shell._voice_chat_bubble_fallback_notified = False
    shell.instance = None
    notices: list[tuple[str, str]] = []

    class _Bubble:
        _interactive_active = interactive

    class _Target:
        def __init__(self) -> None:
            self._speech_bubble = _Bubble()
            self.shown: list[str] = []

        def show_bubble(self, text, duration_ms=0, **kwargs) -> bool:
            self.shown.append(text)
            return show_returns

    target = _Target()
    shell._overlay_shell = target

    class _FakeToast:
        def __init__(self):
            self.messages: list[str] = []
            self.touches: list[int | None] = []
            self.closed = False

        def is_closed(self) -> bool:
            return self.closed

        def set_message(self, text: str) -> None:
            self.messages.append(text)

        def touch(self, duration_ms=None) -> None:
            self.touches.append(duration_ms)

    toast = _FakeToast()
    shell._test_toast = toast
    shell.system_notify = (
        lambda title, message, **kw: (notices.append((title, message)), toast)[1]
    )
    return shell, target, notices


def test_bubble_fallback_updates_same_notification_for_each_sentence(tmp_path):
    """未上屏时逐句都失败：复用同一只右下角通知原地更新，后续句子不再丢失。"""
    shell, target, notices = _bubble_shell(tmp_path, show_returns=False, interactive=False)

    assert shell._voice_chat_show_bubble("第一句。") is False
    assert shell._voice_chat_show_bubble("第二句。") is False
    assert shell._voice_chat_show_bubble("第三句。") is False

    assert target.shown == ["第一句。", "第二句。", "第三句。"]
    assert len(notices) == 1, "同一回合复用同一只通知，不重复堆叠"
    assert notices[0] == ("语音对话", "第一句。")
    assert shell._test_toast.messages == ["第二句。", "第三句。"], "后续句子必须更新到同一通知"
    assert len(shell._test_toast.touches) == 2, "每次更新重置显示计时"


def test_bubble_fallback_resets_on_turn_end(tmp_path):
    """on_done / on_interrupt 收尾清回合标志，下一回合可再次降级。"""
    shell, _target, notices = _bubble_shell(tmp_path, show_returns=False, interactive=False)
    shell._voice_chat_show_bubble("回合一。")
    assert len(notices) == 1

    shell._voice_chat_hide_bubble()  # on_done / on_interrupt 的落点
    assert shell._voice_chat_bubble_fallback_notified is False

    shell._voice_chat_show_bubble("回合二。")
    assert len(notices) == 2
    assert notices[1] == ("语音对话", "回合二。")


def test_wired_callbacks_clear_fallback_flag_on_done_and_interrupt(tmp_path):
    """真实接线：on_done / on_interrupt 都清掉每回合一次的降级标志。"""
    from pet.app import AppShell
    from pet.config import Config

    shell = AppShell.__new__(AppShell)
    shell.config = Config(base=tmp_path)
    shell._voice_chat_bubble_text = None
    shell._voice_chat_bubble_fallback_notified = False
    shell.instance = None
    shell._overlay_shell = None
    service = _FakeVoiceChatService()
    shell._wire_voice_chat_callbacks(service)

    shell._voice_chat_bubble_fallback_notified = True
    service.on_done()
    assert shell._voice_chat_bubble_fallback_notified is False

    shell._voice_chat_bubble_fallback_notified = True
    service.on_interrupt()
    assert shell._voice_chat_bubble_fallback_notified is False


def test_bubble_approval_state_skips_without_fallback(tmp_path):
    """审批/问题气泡占位时（_interactive_active）跳过且不改道系统通知。"""
    shell, target, notices = _bubble_shell(tmp_path, show_returns=True, interactive=True)

    assert shell._voice_chat_show_bubble("审批中不该冒泡") is False
    assert target.shown == []
    assert notices == [], "审批态仍静默跳过，不得改道通知"


def test_bubble_success_does_not_notify(tmp_path):
    shell, target, notices = _bubble_shell(tmp_path, show_returns=True, interactive=False)

    assert shell._voice_chat_show_bubble("正常上屏。") is True
    assert target.shown == ["正常上屏。"]
    assert notices == []
    assert shell._voice_chat_bubble_text == "正常上屏。"
