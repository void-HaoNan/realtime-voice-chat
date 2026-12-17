# -*- coding: utf-8 -*-
"""语音对话气泡流：回合结束 done / 首音频上屏 / 播放背压 / streaming 直移 / 收泡所有权。

背景（调研读码确认的五个缺口）：
1. 正常回合结束不收气泡（sticky 永挂，挡歌词/自言自语）；
2. 打断收气泡只 hide 不清 sticky → ``on_speech_bubble_hidden`` 把气泡弹回；
3. 气泡在 ``open_stream`` 后、首块 PCM 写出前就投递（可领先音频），全静音也上屏；
4. ``StreamPlayer`` 从不 reap，pending 只增不减，没有背压；
5. 流式逐句刷新走位移动画，相邻两句之间来回滑。

纪律：线程时序一律事件/状态轮询 + 宽预算（不 sleep 猜时序），Qt 全部 offscreen。
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import threading
import time

import pytest
from PySide6.QtCore import QObject, QRect, Signal
from PySide6.QtWidgets import QApplication

import realtime_voice_chat.service as service_module
from pet.speech_bubble import PetSpeechBubble
from realtime_voice_chat.player import StreamPlayer
from realtime_voice_chat.service import VoiceChatService
from realtime_voice_chat.tts import StreamFormat, TtsStream

# 8000 的有符号 16bit 样本（0x1F40）：高于 trim 的 -45dBFS 起音门限
_TONE = b"\x40\x1f" * 1600
_SILENCE = b"\x00\x00" * 1600


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _wait_until(predicate, timeout: float = 5.0, step: float = 0.005) -> bool:
    """轮询目标状态（宽预算），返回是否在预算内成立。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())


class FakeChat(QObject):
    delta = Signal(str, str)
    finished = Signal(str, str)
    error = Signal(str, str)

    def __init__(self):
        super().__init__()
        self.stops = 0

    def send(self, messages, config, request_id=None):
        return "rid1"

    def stop(self):
        self.stops += 1


class FakeTts:
    """可控 TTS：chunks 可全静音；fail=True 模拟合成失败。"""

    def __init__(self, *, chunks=None, fail: bool = False):
        self.asked: list[str] = []
        self._chunks = list(chunks) if chunks is not None else [_TONE]
        self._fail = bool(fail)
        self.called = threading.Event()
        self.stream_done = threading.Event()

    def open_stream(self, text, plan=None):
        self.asked.append(text)
        self.called.set()
        if self._fail:
            raise RuntimeError("tts down")

        def gen():
            yield from self._chunks
            self.stream_done.set()

        return TtsStream(StreamFormat(32000), gen())


class RecordingPlayer:
    """记录写入/回收；pending 可外部调节（背压用例用）。"""

    def __init__(self, *, pending: int = 0):
        self.writes: list[bytes] = []
        self.opens: list[int] = []
        self.sample_rate = 0
        self.pending = int(pending)
        self.reap_calls = 0
        self.write_event = threading.Event()
        self.blocked_event = threading.Event()
        self.on_write = None

    def open(self, rate, channels=1, bits=16):
        self.sample_rate = rate
        self.opens.append(rate)

    def write(self, pcm):
        self.writes.append(pcm)
        self.write_event.set()
        if self.on_write is not None:
            self.on_write()

    def reset(self):
        pass

    def pending_count(self):
        if self.pending > 8:
            self.blocked_event.set()
        return self.pending

    def reap(self):
        self.reap_calls += 1
        return 0


def make_service(*, tts=None, player=None):
    return VoiceChatService(
        chat_service=FakeChat(), provider_config=object(),
        tts=tts or FakeTts(), player=player or RecordingPlayer(), asr_key="")


def _drain_inbox(svc):
    out = []
    while True:
        try:
            out.append(svc._inbox.get_nowait())
        except Exception:
            return out


def _pump_until(svc, predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        svc._pump()
        if predicate():
            return True
        time.sleep(0.005)
    svc._pump()
    return bool(predicate())


def _start_loop(svc):
    svc._play_stop.clear()
    thread = threading.Thread(target=svc._play_loop, daemon=True)
    thread.start()
    return thread


def _stop_loop(svc, thread):
    svc._play_stop.set()
    svc._sentences.put(None)
    thread.join(5.0)
    assert not thread.is_alive()


# ---------------------------------------------------------------- 1. done
def test_natural_turn_end_calls_on_done_once(qapp):
    player = RecordingPlayer()
    svc = make_service(player=player)
    calls = []
    svc.on_done = lambda: calls.append(1)
    thread = _start_loop(svc)
    try:
        gen = svc.generation
        svc._sentences.put((gen, "你好。"))
        assert _wait_until(player.write_event.is_set)
        assert _pump_until(svc, lambda: calls)
        assert calls == [1]
        assert svc._playing_gen == gen
        # 收尾只投一次：继续转空泵不许重复回调
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            svc._pump()
            time.sleep(0.005)
        assert calls == [1]
    finally:
        _stop_loop(svc, thread)


def test_interrupt_does_not_emit_done(qapp):
    player = RecordingPlayer()
    svc = make_service(player=player)
    calls = []
    svc.on_done = lambda: calls.append(1)
    thread = _start_loop(svc)
    try:
        svc._sentences.put((svc.generation, "你好。"))
        assert _wait_until(player.write_event.is_set)
        svc._interrupt_playback()
        assert svc._playing.is_set() is False
        # 打断清了几何位：播放线程转空后也不许投 done
        deadline = time.monotonic() + 0.6
        while time.monotonic() < deadline:
            svc._pump()
            time.sleep(0.005)
        assert calls == []
    finally:
        _stop_loop(svc, thread)


def test_done_for_stale_generation_is_dropped(qapp):
    svc = make_service()
    calls = []
    svc.on_done = lambda: calls.append(1)
    stale = svc.generation
    svc._inbox.put(("done", stale))
    svc._generation += 1
    svc._pump()
    assert calls == []
    svc._inbox.put(("done", svc.generation))
    svc._pump()
    assert calls == [1]


def test_on_done_exception_does_not_break_pump(qapp):
    svc = make_service()
    svc.on_done = lambda: (_ for _ in ()).throw(RuntimeError("宿主炸了"))
    svc._inbox.put(("done", svc.generation))
    svc._pump()  # 不抛 = 容错成立
    svc._inbox.put(("partial", "还在跑"))
    svc._pump()
    assert svc._latest_partial == "还在跑"


# ---------------------------------------------------------------- 2. 首音频才上屏
def test_sentence_posted_before_first_pcm_write_only_once(qapp):
    player = RecordingPlayer()
    tts = FakeTts()
    svc = make_service(tts=tts, player=player)
    gen = svc.generation
    seen_at_first_write = []

    def on_write():
        if not seen_at_first_write:
            seen_at_first_write.append(_drain_inbox(svc))

    player.on_write = on_write
    thread = _start_loop(svc)
    try:
        svc._sentences.put((gen, "第一句。"))
        assert _wait_until(player.write_event.is_set)
        assert seen_at_first_write, "写入回调没跑"
        first_batch = seen_at_first_write[0]
        sentences = [payload for kind, payload in first_batch if kind == "sentence"]
        assert sentences == ["第一句。"], "首片 PCM 写出前必须已投递且只投一次"
        assert svc._bubble_text == "第一句。"
        assert _wait_until(tts.stream_done.is_set)
        # 同一句只投一次（不再出现第二条 sentence）
        assert [m for m in _drain_inbox(svc) if m[0] == "sentence"] == []
    finally:
        _stop_loop(svc, thread)


def test_all_silence_stream_never_shows_bubble(qapp):
    player = RecordingPlayer()
    tts = FakeTts(chunks=[_SILENCE])
    svc = make_service(tts=tts, player=player)
    seen = []
    done = []
    svc.on_sentence = seen.append
    svc.on_done = lambda: done.append(1)
    thread = _start_loop(svc)
    try:
        svc._sentences.put((svc.generation, "只有静音。"))
        assert _wait_until(tts.stream_done.is_set)
        assert player.writes == []
        assert svc._bubble_text == ""
        deadline = time.monotonic() + 3.0
        while not done and time.monotonic() < deadline:
            svc._pump()
            time.sleep(0.01)
        assert done == [1], "零音频回合也要收尾释放回合"
        assert seen == [], "零音频不上屏"
        assert svc.state == "listening"
        assert svc._history == []
        assert svc._spoken_text == ""
        assert [m for m in _drain_inbox(svc) if m[0] in ("sentence", "done")] == []
    finally:
        _stop_loop(svc, thread)


def test_tts_failure_never_shows_bubble(qapp):
    player = RecordingPlayer()
    tts = FakeTts(fail=True)
    svc = make_service(tts=tts, player=player)
    thread = _start_loop(svc)
    try:
        svc._sentences.put((svc.generation, "合成会失败。"))
        assert _wait_until(tts.called.is_set)
        assert _wait_until(lambda: svc._sentences.empty())
        assert svc._bubble_text == ""
        assert player.writes == []
        assert [m for m in _drain_inbox(svc) if m[0] == "sentence"] == []
    finally:
        _stop_loop(svc, thread)


# ---------------------------------------------------------------- 3. 背压
def test_backpressure_waits_for_player_room_before_write(qapp):
    player = RecordingPlayer(pending=12)
    svc = make_service(player=player)
    thread = _start_loop(svc)
    try:
        svc._sentences.put((svc.generation, "积压时先等。"))
        assert _wait_until(player.blocked_event.is_set)
        assert player.reap_calls >= 1, "每句开始必须调 reap（否则 pending 只增不减）"
        assert player.writes == [], "设备积压 >8 片时不许继续写"
        player.pending = 0  # 模拟设备消化完
        assert _wait_until(player.write_event.is_set)
    finally:
        _stop_loop(svc, thread)


def test_await_player_room_aborts_on_generation_or_stop(qapp):
    player = RecordingPlayer(pending=99)
    svc = make_service(player=player)
    gen = svc.generation
    svc._generation += 1
    assert svc._await_player_room(gen) is False
    svc._play_stop.set()
    assert svc._await_player_room(svc.generation) is False


def test_await_player_room_gives_up_at_budget(qapp, monkeypatch):
    """上限到点不再等（防整段语音卡死）：注入假钟，1s/次推进。"""
    player = RecordingPlayer(pending=99)
    svc = make_service(player=player)

    class FakeClock:
        def __init__(self):
            self.now = 0.0
            self.sleeps = 0

        def monotonic(self):
            self.now += 1.0
            return self.now

        def sleep(self, _seconds):
            self.sleeps += 1

    clock = FakeClock()
    monkeypatch.setattr(service_module, "time", clock)
    assert svc._await_player_room(svc.generation) is True
    assert clock.sleeps <= 4, "3s 预算内必须退出等待"


class FakeWinmmApi:
    def __init__(self):
        self.pending = 3
        self.reap_calls = 0
        self.calls = []

    def open(self, channels, sample_rate, bits=16):
        self.calls.append(("open", channels, sample_rate, bits))
        return 9

    def write(self, handle, pcm):
        self.calls.append(("write", handle, pcm))

    def reset(self, handle):
        self.calls.append(("reset", handle))

    def close(self, handle):
        self.calls.append(("close", handle))

    def pending_count(self, handle):
        return self.pending

    def reap(self, handle):
        self.reap_calls += 1
        return 2


def test_stream_player_pending_count_and_reap():
    api = FakeWinmmApi()
    player = StreamPlayer(api=api)
    assert player.pending_count() == 0  # 未 open 安全
    assert player.reap() == 0
    player.open(32000)
    assert player.pending_count() == 3
    assert player.reap() == 2
    assert api.reap_calls == 1


# ---------------------------------------------------------------- 4. streaming 直移
def test_streaming_show_text_places_without_slide_animation(qapp):
    bubble = PetSpeechBubble(style_id="classic_top")
    animate_flags = []
    original_place = bubble._place

    def record_place(anchor_rect, *, animate=True):
        animate_flags.append(animate)
        return original_place(anchor_rect, animate=animate)

    bubble._place = record_place
    try:
        anchor = QRect(0, 0, 120, 120)
        bubble.show_text("流式第一句", anchor, 5000, streaming=True)
        assert animate_flags == [False], "streaming=True 必须直移（不播位移动画）"
        bubble.show_text("流式第二句", anchor, 5000, streaming=True)
        assert animate_flags == [False, False]
        bubble.show_text("普通气泡", anchor, 5000)
        assert animate_flags[-1] is True, "非 streaming 保持原滑动落位"
    finally:
        bubble.dismiss()


# ---------------------------------------------------------------- 5. hide_voice_bubble
class FakeBubble(QObject):
    """记录型气泡（window 宿主 / 跟随器透传用）。"""

    hidden_signal = Signal()
    clicked = Signal()

    def __init__(self):
        super().__init__()
        self.shown: list[dict] = []
        self.hide_calls = 0
        self._raw_text = ""
        self._interactive_active = False

    def show_text(self, text, anchor, duration_ms, *, pet_scale=None,
                  subtitle="", sticky=False, buttons=None,
                  title_first=False, width_locked=False, streaming=False):
        self._raw_text = str(text)
        self.shown.append({"text": str(text), "sticky": bool(sticky),
                           "streaming": bool(streaming)})

    def hide(self):
        self.hide_calls += 1

    def isVisible(self):
        return True

    def dismiss(self):
        pass


def test_window_hide_voice_bubble_owns_text(tmp_path, qapp):
    from tests.pet_window_fakes import make_pet_window

    win = make_pet_window(tmp_path)
    try:
        bubble = FakeBubble()
        win._speech_bubble = bubble
        assert win.show_bubble("语音回复", 0, sticky=True) is True
        assert win._sticky_text == "语音回复"

        assert win.hide_voice_bubble("别人的气泡") is False
        assert bubble.hide_calls == 0
        assert win._sticky_text == "语音回复"

        win._alert_current = {"id": "approval", "text": "语音回复"}
        assert win.hide_voice_bubble("语音回复") is False
        assert bubble.hide_calls == 0, "提醒占位期间绝不代关"
        win._alert_current = None

        assert win.hide_voice_bubble("语音回复") is True
        assert bubble.hide_calls == 1
        assert win._sticky_bubble_active is False
        assert win._sticky_text == ""
        assert win._sticky_buttons is None
        # 关键回归（缺口②）：hidden 链路不得按残留 sticky 把气泡弹回
        shown_before = len(bubble.shown)
        win._on_speech_bubble_hidden()
        assert len(bubble.shown) == shown_before

        # 非 sticky 流式路径（app 接线后的形态）：streaming 必须透到气泡控件
        assert win.show_bubble("流式回复", 5000, streaming=True) is True
        assert bubble.shown[-1]["text"] == "流式回复"
        assert bubble.shown[-1]["streaming"] is True
    finally:
        win.close()


class _StubFollower:
    def __init__(self, bubble):
        self.bubble = bubble


class _FakeOverlay(QObject):
    def geometry(self):
        return QRect(0, 0, 1920, 1080)

    def add_position_listener(self, sprite, listener):
        pass

    def remove_position_listener(self, sprite, listener):
        pass


class _StubSprite:
    scale = 1.0

    def rect(self):
        return QRect(0, 0, 120, 120)


def test_sprite_follower_forwards_streaming(qapp, monkeypatch):
    """overlay 子宠气泡跟随器：streaming 必须透到 PetSpeechBubble.show_text。"""
    import pet.sprite_bubble as sprite_bubble_module

    monkeypatch.setattr(sprite_bubble_module, "PetSpeechBubble",
                        lambda **kwargs: FakeBubble())
    follower = sprite_bubble_module.SpriteBubbleFollower(_FakeOverlay(), _StubSprite())
    try:
        assert follower.show("流式回复", 5000, streaming=True) is True
        assert follower.bubble.shown[-1]["streaming"] is True
        assert follower.show("普通回复", 5000) is True
        assert follower.bubble.shown[-1]["streaming"] is False
    finally:
        follower.close()


def test_overlay_show_bubble_forwards_streaming(qapp):
    """壳层 show_bubble：非 sticky 路径把 streaming 透给 _show_bubble_text。"""
    from pet.overlay_shell import OverlayShell

    shell = OverlayShell.__new__(OverlayShell)
    shell._alert_current = None
    shell._sticky_bubble_active = False
    shell._sticky_text = ""
    shell._sticky_subtitle = ""
    shell._sticky_buttons = None
    shell._bubble_busy_until = 0.0
    shell._bubble_followers = {}
    shell._bubble_follower = _StubFollower(FakeBubble())
    shell.sprite = object()
    shell.alert_target_sprite = lambda: shell.sprite
    shell.isVisible = lambda: True
    shell._bubble_blocked = lambda: False
    shell._apply_bubble_interactive = lambda: None
    calls = []
    shell._show_bubble_text = (
        lambda text, duration_ms, **kwargs: calls.append((text, kwargs)) or True)

    assert shell.show_bubble("流式回复", 5000, streaming=True) is True
    assert calls[-1][0] == "流式回复"
    assert calls[-1][1]["streaming"] is True


def _make_overlay_stub():
    """真实 ``OverlayShell.hide_voice_bubble`` + 真实 ``PetSpeechBubble``，壳用最小替身。

    整壳构造当前被 ``pet/config.py`` 的并行脏改动挡住（``PER_PET_KEYS`` 仍含
    ``click_show_balance``，默认表已被删，``normalize_pet_profile_snapshot``
    抛 KeyError——与本次气泡改动无关，整族 overlay 测试同样红）。方法本身只读
    sticky 状态与气泡表，故用 ``__new__`` 装配它真正消费的那几项。
    """
    from pet.overlay_shell import OverlayShell

    shell = OverlayShell.__new__(OverlayShell)
    shell._alert_current = None
    shell._sticky_bubble_active = False
    shell._sticky_text = ""
    shell._sticky_subtitle = ""
    shell._sticky_buttons = None
    shell._bubble_followers = {}
    bubble = PetSpeechBubble(style_id="classic_top")
    shell._bubble_follower = _StubFollower(bubble)
    shell.sprite = object()
    shell.alert_target_sprite = lambda: shell.sprite
    return shell, bubble


def test_overlay_hide_voice_bubble_owns_sticky_text(qapp):
    shell, bubble = _make_overlay_stub()
    try:
        bubble.show_text("语音回复", QRect(0, 0, 120, 120), 0, sticky=True)
        shell._sticky_bubble_active = True
        shell._sticky_text = "语音回复"
        assert bubble._raw_text == "语音回复"
        assert bubble.isVisible() is True

        assert shell.hide_voice_bubble("别人的气泡") is False
        assert shell._sticky_text == "语音回复"
        assert bubble.isVisible() is True

        shell._alert_current = {"id": "approval", "text": "语音回复"}
        assert shell.hide_voice_bubble("语音回复") is False
        assert bubble.isVisible() is True, "提醒占位期间绝不代关"
        shell._alert_current = None

        assert shell.hide_voice_bubble("语音回复") is True
        assert shell._sticky_bubble_active is False
        assert shell._sticky_text == ""
        assert bubble.isVisible() is False
    finally:
        bubble.dismiss()


def test_overlay_hide_voice_bubble_finds_main_bubble_when_pet_hidden(qapp):
    """全部隐藏（alert_target_sprite=None）时仍按文本认领主跟随器的气泡。"""
    shell, bubble = _make_overlay_stub()
    try:
        bubble.show_text("语音回复", QRect(0, 0, 120, 120), 0, sticky=True)
        shell._sticky_bubble_active = True
        shell._sticky_text = "语音回复"
        shell.alert_target_sprite = lambda: None
        assert shell.hide_voice_bubble("语音回复") is True
        assert shell._sticky_bubble_active is False
        assert shell._sticky_text == ""
    finally:
        bubble.dismiss()


def test_overlay_hide_voice_bubble_works_for_non_sticky_stream(qapp):
    """非 sticky 流式气泡（app 接线后的形态）同样按文本所有权收得掉。"""
    shell, bubble = _make_overlay_stub()
    try:
        bubble.show_text("流式回复", QRect(0, 0, 120, 120), 5000)
        assert shell._sticky_bubble_active is False
        assert bubble._raw_text == "流式回复"
        assert shell.hide_voice_bubble("流式回复") is True
        assert bubble.isVisible() is False
    finally:
        bubble.dismiss()


# ---------------------------------------------------------------- 8. 声画同步


def test_done_waits_for_waveout_drain(qapp):
    """写完≠播完：done 必须等 waveOut 缓冲播干才投（否则气泡早收）。
    pending=2：在气泡领先窗（≤2）内不阻写，但 >0 足以验证 done 等播干。"""
    player = RecordingPlayer(pending=2)
    svc = make_service(player=player)
    svc._llm_active = False
    svc._sentences.put((svc.generation, "第一句。"))
    thread = _start_loop(svc)
    try:
        assert player.write_event.wait(3.0)
        time.sleep(0.15)
        assert ("done", svc.generation) not in _drain_inbox(svc), "缓冲未播干不得投 done"
        player.pending = 0
        deadline = time.monotonic() + 3.0
        got = []
        while time.monotonic() < deadline:
            got += _drain_inbox(svc)
            if any(k == "done" for k, _ in got):
                break
            time.sleep(0.01)
        assert any(k == "done" for k, _ in got), "播干后应投 done"
    finally:
        player.pending = 0
        _stop_loop(svc, thread)


def test_announce_waits_for_playback_catchup(qapp):
    """气泡不领先音频：上一句积压未消化到 ≤2 片前，不投递下一句气泡。"""
    player = RecordingPlayer(pending=5)
    svc = make_service(player=player)
    svc._llm_active = False
    seen = []
    svc.on_sentence = seen.append
    svc._sentences.put((svc.generation, "第二句。"))
    thread = _start_loop(svc)
    try:
        time.sleep(0.2)
        assert seen == [], "积压 5 片（~0.5s）时气泡不得领先投递"
        assert player.writes == []
        player.pending = 1
        deadline = time.monotonic() + 3.0
        while not seen and time.monotonic() < deadline:
            svc._pump()
            time.sleep(0.01)
        assert seen == ["第二句。"]
    finally:
        player.pending = 0
        _stop_loop(svc, thread)


def test_tts_stream_closed_when_playback_interrupted(qapp):
    closed = threading.Event()
    gate = threading.Event()

    class ClosingTts:
        def open_stream(self, text, plan=None):
            def chunks():
                try:
                    yield _TONE
                    gate.wait(3.0)
                    yield _TONE
                finally:
                    closed.set()

            return TtsStream(StreamFormat(32000), chunks())

    player = RecordingPlayer()
    svc = make_service(tts=ClosingTts(), player=player)
    svc._llm_active = True
    thread = _start_loop(svc)
    try:
        svc._sentences.put((svc.generation, "第一句。"))
        assert _wait_until(player.write_event.is_set)
        svc._interrupt_playback()
        gate.set()
        assert _wait_until(closed.is_set), "打断后必须显式关闭 TTS 流"
    finally:
        gate.set()
        _stop_loop(svc, thread)


def test_tts_stream_closed_when_playback_raises(qapp):
    closed = threading.Event()

    class BoomPlayer(RecordingPlayer):
        def write(self, pcm):
            super().write(pcm)
            raise RuntimeError("device gone")

    class ClosingTts:
        def open_stream(self, text, plan=None):
            def chunks():
                try:
                    yield _TONE
                    yield _TONE
                finally:
                    closed.set()

            return TtsStream(StreamFormat(32000), chunks())

    svc = make_service(tts=ClosingTts(), player=BoomPlayer())
    thread = _start_loop(svc)
    try:
        svc._sentences.put((svc.generation, "第一句。"))
        assert _wait_until(closed.is_set), "播放异常后必须显式关闭 TTS 流"
    finally:
        _stop_loop(svc, thread)
