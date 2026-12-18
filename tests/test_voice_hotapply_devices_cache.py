# -*- coding: utf-8 -*-
"""语音热生效签名扩展 / 输出设备枚举 / 首句音频缓存（审计 B 档三项）。

覆盖：
- 语音服务配置签名：tts/asr/端点/设备任一变更 → stop + 重建；弹幕键保持；音量 live 不重建
- waveOut 设备枚举（fake api/dll）+ 按设备 open + 设置页真实枚举
- 首句缓存：命中跳过 TTS / 未命中写入 / LRU 上限 8 / >1.5s 不缓存 / 打断停服不清
"""

from __future__ import annotations

import os
import threading
import time
import ctypes
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from pet import sound_winmm
from realtime_voice_chat.player import StreamPlayer
from realtime_voice_chat.service import VoiceChatService
from realtime_voice_chat.tts import StreamFormat, TtsStream

app = QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def qapp():
    yield app


# ---------------------------------------------------------------- 热生效签名


class FakeService:
    def __init__(self):
        self.started = 0
        self.stopped = 0
        self.volumes: list[int] = []

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1

    def set_volume(self, value):
        self.volumes.append(value)


class NoopTtsManager:
    def __init__(self):
        self.ensured = 0
        self.stopped = 0

    def ensure_running(self):
        self.ensured += 1

    def stop_owned(self):
        self.stopped += 1


def _bare_shell(tmp_path, monkeypatch):
    import pet.app as app_mod
    import pet.tts_secrets as tts_secrets
    from pet.config import Config

    monkeypatch.setattr(tts_secrets, "get", lambda ref: "")
    cfg = Config(base=tmp_path)
    shell = app_mod.AppShell.__new__(app_mod.AppShell)
    shell.config = cfg
    shell.voice_chat_service = None
    shell._voice_chat_started = False
    shell._voice_chat_danmaku_signature = None
    return shell, cfg


def _started_shell(tmp_path, monkeypatch):
    shell, cfg = _bare_shell(tmp_path, monkeypatch)
    cfg.set("voice_chat_enabled", True)
    built: list[FakeService] = []

    def ensure():
        existing = getattr(shell, "voice_chat_service", None)
        if existing is not None:
            return existing
        svc = FakeService()
        built.append(svc)
        shell.voice_chat_service = svc
        return svc

    monkeypatch.setattr(shell, "_ensure_voice_chat_service", ensure)
    monkeypatch.setattr(shell, "_ensure_tts_service_manager", lambda: NoopTtsManager())
    monkeypatch.setattr(shell, "_ensure_asr_service_manager", lambda: NoopTtsManager())
    shell._sync_voice_chat_service()
    assert len(built) == 1 and built[0].started == 1
    return shell, cfg, built


@pytest.mark.parametrize(
    "key,value",
    [
        ("voice_chat_tts_backend", "gpt_sovits"),
        ("voice_chat_tts_url", "http://127.0.0.1:9881"),
        ("voice_chat_tts_ref_audio", r"D:\ref.wav"),
        ("voice_chat_tts_ref_text", "参考文本"),
        ("voice_chat_tts_language", "en"),
        ("voice_chat_tts_voice", "zh_female_custom"),
        ("voice_chat_tts_autostart", False),
        ("voice_chat_tts_service_dir", r"D:\GPT-SoVITS-v5"),
        ("voice_chat_hw_local_recommended", True),
        ("voice_chat_asr_backend", "qwen3"),
        ("voice_chat_asr_url", "http://127.0.0.1:9001"),
        ("voice_chat_asr_language", "en"),
        ("voice_chat_asr_service_dir", r"D:\local-asr"),
        ("voice_chat_asr_autostart", False),
        ("voice_chat_asr_model_dir", r"D:\models\asr"),
        ("voice_chat_asr_device", "cpu"),
        ("voice_chat_interrupt_enabled", False),
        ("voice_chat_danmaku_speak", False),
        ("voice_chat_danmaku_bili_room_id", "12345"),
        ("voice_chat_danmaku_douyin_live_id", "722967869145"),
        ("voice_chat_danmaku_cli_path", r"D:\bit.exe"),
        ("voice_chat_danmaku_douyinlive_dir", r"D:\douyinLive"),
        ("voice_chat_endpoint_short_ms", 220),
        ("voice_chat_endpoint_long_ms", 600),
        ("voice_chat_endpoint_rms", 420),
        ("voice_chat_input_device", 1),
        ("voice_chat_output_device", 2),
    ],
)
def test_service_config_change_rebuilds_running_service(tmp_path, monkeypatch, key, value):
    shell, cfg, built = _started_shell(tmp_path, monkeypatch)
    old = built[0]

    cfg.set(key, value)
    shell._sync_voice_chat_service()

    assert old.stopped == 1, "旧服务必须先停"
    assert len(built) == 2, f"{key} 变了要重建服务"
    new = built[1]
    assert new is not old
    assert new.started == 1
    assert shell.voice_chat_service is new
    assert shell._voice_chat_started is True


def test_unchanged_service_config_keeps_running(tmp_path, monkeypatch):
    shell, _cfg, built = _started_shell(tmp_path, monkeypatch)
    old = built[0]

    shell._sync_voice_chat_service()

    assert len(built) == 1
    assert old.stopped == 0 and old.started == 1
    assert shell.voice_chat_service is old


def test_pet_volume_change_is_live_and_does_not_rebuild(tmp_path, monkeypatch):
    import pet.app as app_mod

    shell, cfg, built = _started_shell(tmp_path, monkeypatch)
    old = built[0]
    monkeypatch.setattr(app_mod.click_sound, "set_master_volume", lambda percent: percent)
    cfg.set("pet_volume", 30)

    shell._sync_voice_chat_service()
    shell._apply_pet_volume()

    assert len(built) == 1, "音量走 live set_volume，不重建服务"
    assert old.stopped == 0
    assert old.volumes == [30]
    assert shell._danmaku_config_signature() == shell._danmaku_config_signature()


def test_danmaku_keys_still_in_signature(tmp_path, monkeypatch):
    shell, cfg, built = _started_shell(tmp_path, monkeypatch)
    old = built[0]

    cfg.set("voice_chat_danmaku_enabled", True)
    cfg.set("voice_chat_danmaku_platform", "bili")
    cfg.set("voice_chat_danmaku_room_id", "12345")
    cfg.set("voice_chat_danmaku_batch_window_ms", 1200)
    cfg.set("voice_chat_danmaku_cooldown_ms", 4500)
    shell._sync_voice_chat_service()

    assert old.stopped == 1
    assert len(built) == 2


def test_persona_change_rebuilds_running_service(tmp_path, monkeypatch):
    shell, cfg, built = _started_shell(tmp_path, monkeypatch)
    old = built[0]

    cfg.set("chat", {"default_system_prompt": "你是一条会吐槽的鱼。"})
    shell._sync_voice_chat_service()

    assert old.stopped == 1
    assert len(built) == 2
    assert built[1].started == 1


# ---------------------------------------------------------------- 输出设备枚举


class FakeDll:
    """winmm.dll 假实现：用普通函数挂在实例上（``_configure`` 要写 argtypes）。"""

    def __init__(self):
        self.open_devices: list[int] = []
        self.names = ["扬声器 A", "扬声器 B"]
        caps_names = self.names

        def waveOutGetNumDevs():
            return len(caps_names)

        def waveOutGetDevCapsW(index, caps_ref, size):
            caps = ctypes.cast(caps_ref, ctypes.POINTER(sound_winmm.WAVEOUTCAPSW)).contents
            caps.szPname = caps_names[index]
            return 0

        def waveOutOpen(phandle, device_id, pwfx, callback, instance, flags):
            self.open_devices.append(int(device_id))
            phandle._obj.value = 7
            return 0

        def noop(*args):
            return 0

        self.waveOutGetNumDevs = waveOutGetNumDevs
        self.waveOutGetDevCapsW = waveOutGetDevCapsW
        self.waveOutOpen = waveOutOpen
        self.waveOutPrepareHeader = noop
        self.waveOutWrite = noop
        self.waveOutUnprepareHeader = noop
        self.waveOutReset = noop
        self.waveOutClose = noop
        self.waveOutSetVolume = noop


def test_winmm_api_enumerates_output_devices():
    dll = FakeDll()
    api = sound_winmm.WinmmApi(dll)
    assert api.output_devices() == [(0, "扬声器 A"), (1, "扬声器 B")]


def test_winmm_api_open_uses_device_id_and_mapper_default():
    dll = FakeDll()
    api = sound_winmm.WinmmApi(dll)
    api.open(1, 32000, 16, device_id=2)
    api.open(1, 32000)
    api.open(1, 32000, device_id=-1)
    assert dll.open_devices == [2, sound_winmm.WAVE_MAPPER, sound_winmm.WAVE_MAPPER]


def test_settings_page_output_devices_uses_winmm_enum(monkeypatch):
    from pet.voice_chat import settings_page

    fake = SimpleNamespace(output_devices=lambda: [(0, "扬声器 A"), (1, "扬声器 B")])
    monkeypatch.setattr(sound_winmm, "default_api", lambda: fake)
    assert settings_page.output_devices() == [(0, "扬声器 A"), (1, "扬声器 B")]


def test_settings_page_output_devices_returns_empty_on_failure(monkeypatch):
    from pet.voice_chat import settings_page

    def boom():
        raise RuntimeError("winmm 挂了")

    monkeypatch.setattr(sound_winmm, "default_api", boom)
    assert settings_page.output_devices() == []


class DeviceApi:
    def __init__(self):
        self.opened: list[tuple[int, int, int, int]] = []
        self.calls = []

    def open(self, channels, sample_rate, bits=16, device_id=-1):
        self.opened.append((channels, sample_rate, bits, device_id))
        return 7 + len(self.opened)

    def write(self, handle, pcm):
        pass

    def reset(self, handle):
        pass

    def close(self, handle):
        pass

    def pending_count(self, handle):
        return 0


def test_stream_player_opens_configured_device():
    api = DeviceApi()
    player = StreamPlayer(api=api, device_id=2)
    player.open(32000)
    assert api.opened == [(1, 32000, 16, 2)]

    player.open(24000, device_id=3)
    assert api.opened[-1] == (1, 24000, 16, 3)


def test_factory_passes_output_device_to_player(monkeypatch):
    from pet import voice_factory as factory

    captured = {}

    class FakePlayer:
        sample_rate = 0

        def __init__(self, *args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs

        def open(self, *a, **k):
            pass

        def write(self, pcm):
            pass

        def reset(self):
            pass

    monkeypatch.setattr(factory, "StreamPlayer", FakePlayer)
    monkeypatch.setattr(
        factory.tts_secrets, "get",
        lambda ref: "k" if ref in ("voice_chat/doubao_key", "voice_chat/llm_key") else None,
    )
    cfg = SimpleNamespace(data={"voice_chat_output_device": 2}, get=lambda k, d=None: {
        "voice_chat_output_device": 2,
    }.get(k, d))
    factory.build_voice_chat_service(cfg)
    assert captured["kwargs"].get("device_id") == 2


def test_settings_page_enumerates_output_devices(monkeypatch):
    from pet.voice_chat import settings_page

    class StubConfig:
        data = {}

        def get(self, key, default=None):
            return self.data.get(key, default)

        def set(self, key, value):
            self.data[key] = value

    monkeypatch.setattr(settings_page, "input_devices", lambda: [])
    monkeypatch.setattr(settings_page, "output_devices", lambda: [(0, "扬声器 A"), (1, "扬声器 B")])
    monkeypatch.setattr(settings_page.tts_secrets, "get", lambda ref: "")
    monkeypatch.setattr(settings_page.tts_secrets, "persisted", lambda ref: False)
    page = settings_page.VoiceChatSettingsPage(StubConfig())
    page.show()
    QApplication.processEvents()
    try:
        assert page.output_device_select.count() == 3
        assert [page.output_device_select.itemData(i) for i in (1, 2)] == [0, 1]
        assert page.output_device_select.itemText(1) == "扬声器 A"
        page.output_device_select.setCurrentIndex(2)
        cfg = StubConfig()
        page.config = cfg
        page.apply_to_config()
        assert cfg.data["voice_chat_output_device"] == 1
    finally:
        page.close()


# ---------------------------------------------------------------- 首句缓存


class FakeChat(QObject):
    delta = Signal(str, str)
    finished = Signal(str, str)
    error = Signal(str, str)

    def __init__(self):
        super().__init__()
        self.stops = 0

    def send(self, messages, config, request_id=None):
        return "rid"

    def stop(self):
        self.stops += 1


class RecordingTts:
    def __init__(self, chunks=None, sample_rate=32000):
        self.asked: list[str] = []
        self._chunks = chunks if chunks is not None else [b"\x00\x10" * 1600]
        self._rate = sample_rate

    def open_stream(self, text, plan=None):
        self.asked.append(text)
        return TtsStream(StreamFormat(self._rate), list(self._chunks))


class RecPlayer:
    def __init__(self):
        self.writes: list[bytes] = []
        self.opens: list[int] = []
        self.sample_rate = 0
        self.resets = 0

    def open(self, rate, channels=1, bits=16):
        self.sample_rate = rate
        self.opens.append(rate)

    def write(self, pcm):
        self.writes.append(bytes(pcm))

    def reset(self):
        self.resets += 1


def make_service(tts=None):
    tts = tts or RecordingTts()
    player = RecPlayer()
    svc = VoiceChatService(
        chat_service=FakeChat(), provider_config=object(),
        tts=tts, player=player, asr_key="",
    )
    return svc, tts, player


def wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def start_play(svc):
    svc._play_stop.clear()
    thread = threading.Thread(target=svc._play_loop, daemon=True)
    thread.start()
    return thread


def stop_play(svc, thread):
    svc._play_stop.set()
    svc._sentences.put(None)
    thread.join(5.0)
    assert not thread.is_alive()


def test_first_sentence_cache_hit_skips_tts(qapp):
    svc, tts, player = make_service()
    thread = start_play(svc)
    try:
        gen = svc._generation
        svc._sentences.put((gen, "你好呀。"))
        assert wait_until(lambda: len(player.writes) > 0)
        assert wait_until(lambda: len(svc._first_sentence_cache) == 1)
        assert wait_until(lambda: not svc._playing.is_set())
        first_writes = len(player.writes)

        svc._generation += 1
        gen2 = svc._generation
        svc._sentences.put((gen2, "你好呀。"))
        assert wait_until(lambda: len(player.writes) > first_writes)
        assert wait_until(lambda: not svc._playing.is_set())

        assert tts.asked == ["你好呀。"], "命中缓存必须跳过 TTS HTTP"
    finally:
        stop_play(svc, thread)


def test_first_sentence_cache_miss_writes_second_sentence_not_cached(qapp):
    svc, tts, player = make_service()
    thread = start_play(svc)
    try:
        gen = svc._generation
        svc._sentences.put((gen, "第一句。"))
        assert wait_until(lambda: len(player.writes) > 0)
        assert wait_until(lambda: len(svc._first_sentence_cache) == 1)
        assert wait_until(lambda: not svc._playing.is_set())

        svc._sentences.put((gen, "第二句。"))
        assert wait_until(lambda: len(tts.asked) == 2)
        assert wait_until(lambda: not svc._playing.is_set())

        assert svc._first_sentence_cache
        assert all(k[0] == "第一句。" for k in svc._first_sentence_cache)
    finally:
        stop_play(svc, thread)


def test_first_sentence_cache_lru_limit_8(qapp):
    svc, tts, player = make_service()
    thread = start_play(svc)
    try:
        for i in range(9):
            sentence = f"第{i}句。"
            gen = svc._generation
            baseline = len(player.writes)
            svc._sentences.put((gen, sentence))
            assert wait_until(lambda: len(player.writes) > baseline)
            assert wait_until(lambda s=sentence: s in tts.asked)
            assert wait_until(lambda: len(svc._first_sentence_cache) == min(i + 1, 8))
            assert wait_until(lambda: not svc._playing.is_set())
            svc._generation += 1
        keys_text = [k[0] for k in svc._first_sentence_cache]
        assert len(svc._first_sentence_cache) == 8
        assert "第0句。" not in keys_text, "最旧的缓存条目被 LRU 淘汰"
        assert "第8句。" in keys_text
    finally:
        stop_play(svc, thread)


def test_first_sentence_overlong_audio_not_cached(qapp):
    # 2 秒（32000Hz PCM16 单声道 = 128000 字节）超过 1.5s 上限
    overlong = RecordingTts(chunks=[b"\x00\x10" * 64000], sample_rate=32000)
    svc, tts, player = make_service(overlong)
    thread = start_play(svc)
    try:
        gen = svc._generation
        svc._sentences.put((gen, "很长很长的一句。"))
        assert wait_until(lambda: len(player.writes) > 0)
        assert wait_until(lambda: not svc._playing.is_set())
        assert len(svc._first_sentence_cache) == 0, "超过 1.5s 的音频不缓存"
    finally:
        stop_play(svc, thread)


def test_first_sentence_cache_survives_interrupt_and_stop(qapp):
    svc, tts, player = make_service()
    thread = start_play(svc)
    try:
        gen = svc._generation
        svc._sentences.put((gen, "你好呀。"))
        assert wait_until(lambda: len(svc._first_sentence_cache) == 1)
        assert wait_until(lambda: not svc._playing.is_set())

        svc._rearm_asr_async = lambda: None
        svc._interrupt_playback()
        assert len(svc._first_sentence_cache) == 1, "打断不清缓存"
    finally:
        stop_play(svc, thread)
    svc.stop()
    assert len(svc._first_sentence_cache) == 1, "停服不清缓存"


def test_first_sentence_cache_revision_invalidates_key(qapp):
    svc, tts, player = make_service()
    thread = start_play(svc)
    try:
        gen = svc._generation
        svc._sentences.put((gen, "你好呀。"))
        assert wait_until(lambda: len(svc._first_sentence_cache) == 1)
        assert wait_until(lambda: not svc._playing.is_set())

        svc._cache_revision += 1
        svc._generation += 1
        gen2 = svc._generation
        svc._sentences.put((gen2, "你好呀。"))
        assert wait_until(lambda: len(tts.asked) == 2), "修订号变了必须重合成"
        assert wait_until(lambda: not svc._playing.is_set())
    finally:
        stop_play(svc, thread)
