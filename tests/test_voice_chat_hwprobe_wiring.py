# -*- coding: utf-8 -*-
"""hwprobe 接线 + 本地 ASR 如实收口 + 后端键消费（真实 Config/页面/工厂 seam）。

覆盖：
- 首次构建后台探测并写缓存四键（只写一次；已缓存跳过）
- 默认后端切换：推荐 + 有参考音频 → 本地；缺参考音频 → 云 + 日志
- 探测失败/无卡 → 保持豆包云
- 设置页 GPU 推荐文案 + 安装指引按钮（os.startfile 打桩）
- ASR 本地选项 whisper / qwen3 均可选（不再置灰或标注待接入）
- 云 TTS language_code 消费 voice_chat_tts_language
- 权重路径行 hint 如实写「服务端配置，仅记录」
- 未接入的本地 ASR 回退豆包云时同样要求豆包密钥；云 ASR 仍要求
- config 四键默认/归一/落盘往返
"""

from __future__ import annotations

import json
import threading
import time

import pytest
from PySide6.QtWidgets import QApplication


@pytest.fixture(scope="module", autouse=True)
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


class FakePlayer:
    sample_rate = 0

    def open(self, *a, **k):
        pass

    def write(self, pcm):
        pass

    def reset(self):
        pass


@pytest.fixture(autouse=True)
def _fake_player(monkeypatch):
    from pet import voice_factory as factory

    monkeypatch.setattr(factory, "StreamPlayer", FakePlayer)


class FakeConfig:
    """工厂/页面用配置桩：支持 get/set/save，记录写盘次数。"""

    def __init__(self, data=None):
        self.data = dict(data or {})
        self.writes: list[tuple[str, object]] = []
        self.save_count = 0
        self.save_ok = True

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

    def set(self, key, value):
        self.writes.append((key, value))
        self.data[key] = value

    def save(self):
        self.save_count += 1
        return self.save_ok


@pytest.fixture
def keys(monkeypatch):
    store = {"voice_chat/doubao_key": "doubao-key", "provider/openai-main": "llm-key"}
    from pet import voice_factory as factory

    monkeypatch.setattr(factory.tts_secrets, "get", lambda ref: store.get(ref))
    return store


GPU_RESULT = {
    "gpu_name": "NVIDIA GeForce RTX 5060 Laptop GPU",
    "vram_mb": 8151,
    "local_recommended": True,
    "nvidia50": True,
    "driver": "591.86",
}

CACHED_LOCAL = {
    "voice_chat_hw_gpu_name": GPU_RESULT["gpu_name"],
    "voice_chat_hw_vram_mb": GPU_RESULT["vram_mb"],
    "voice_chat_hw_local_recommended": True,
    "voice_chat_hw_nvidia50": True,
}

CACHED_NEGATIVE = {
    "voice_chat_hw_gpu_name": "",
    "voice_chat_hw_vram_mb": 0,
    "voice_chat_hw_local_recommended": False,
    "voice_chat_hw_nvidia50": False,
}


def _wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


# ---------------------------------------------------------------- hwprobe 接线


def test_first_build_starts_background_probe_and_caches_four_keys(qapp, keys, monkeypatch):
    from pet import voice_factory as factory
    from realtime_voice_chat.tts import DoubaoCloudTts

    called = threading.Event()

    def fake_probe():
        called.set()
        return dict(GPU_RESULT)

    monkeypatch.setattr(factory, "probe_gpu", fake_probe)
    cfg = FakeConfig({})
    svc = factory.build_voice_chat_service(cfg)

    assert called.wait(5.0)
    assert _wait_until(lambda: cfg.save_count == 1)
    assert isinstance(svc._tts, DoubaoCloudTts)
    assert cfg.data["voice_chat_hw_gpu_name"] == GPU_RESULT["gpu_name"]
    assert cfg.data["voice_chat_hw_vram_mb"] == GPU_RESULT["vram_mb"]
    assert cfg.data["voice_chat_hw_local_recommended"] is True
    assert cfg.data["voice_chat_hw_nvidia50"] is True
    assert cfg.save_count == 1


def test_cached_probe_result_skips_probe_entirely(qapp, keys, monkeypatch):
    from pet import voice_factory as factory

    def boom():
        raise AssertionError("已有缓存不得再次探测")

    monkeypatch.setattr(factory, "probe_gpu", boom)
    cfg = FakeConfig(dict(CACHED_LOCAL))
    assert factory.start_hw_probe_background(cfg) is None
    assert factory.hw_cache_ready(cfg) is True
    factory.build_voice_chat_service(cfg)
    assert cfg.save_count == 0


def test_probe_cache_is_written_only_once(qapp, monkeypatch):
    from pet import voice_factory as factory

    calls = []

    def fake_probe():
        calls.append(1)
        return dict(GPU_RESULT)

    monkeypatch.setattr(factory, "probe_gpu", fake_probe)
    cfg = FakeConfig({})
    assert factory.probe_and_cache_gpu(cfg) is True
    assert factory.probe_and_cache_gpu(cfg) is False
    assert len(calls) == 1
    assert cfg.save_count == 1


def test_recommended_with_ref_audio_switches_default_backend_to_local(qapp, keys):
    from pet import voice_factory as factory
    from realtime_voice_chat.tts import GptSovitsLocalTts, DoubaoCloudTts

    cfg = FakeConfig({
        **CACHED_LOCAL,
        "voice_chat_tts_backend": "doubao_cloud",  # 出厂默认 = 用户未显式选过
        "voice_chat_tts_ref_audio": r"D:\ref.wav",
        "voice_chat_tts_ref_text": "参考文本",
        "voice_chat_tts_language": "en",
    })
    svc = factory.build_voice_chat_service(cfg)
    assert isinstance(svc._tts, GptSovitsLocalTts)
    assert not isinstance(svc._tts, DoubaoCloudTts)
    assert svc._tts._text_lang == "en"


def test_recommended_without_ref_audio_stays_cloud_and_logs(qapp, keys):
    from pet import voice_factory as factory
    from realtime_voice_chat.tts import DoubaoCloudTts

    logs = []
    cfg = FakeConfig({
        **CACHED_LOCAL,
        "voice_chat_tts_backend": "doubao_cloud",
        "voice_chat_tts_ref_audio": "",
    })
    svc = factory.build_voice_chat_service(cfg, log=logs.append)
    assert isinstance(svc._tts, DoubaoCloudTts)
    assert any("参考音频" in line for line in logs), logs


def test_probe_failure_keeps_default_cloud_backend(qapp, keys, monkeypatch):
    from pet import voice_factory as factory
    from realtime_voice_chat.tts import DoubaoCloudTts

    def failing_probe():
        raise RuntimeError("nvidia-smi 挂了")

    monkeypatch.setattr(factory, "probe_gpu", failing_probe)
    logs = []
    cfg = FakeConfig({})
    svc = factory.build_voice_chat_service(cfg, log=logs.append)
    assert _wait_until(lambda: any("显卡探测失败" in line for line in logs))
    assert isinstance(svc._tts, DoubaoCloudTts)
    assert cfg.save_count == 0


def test_empty_probe_result_caches_negative_and_stays_cloud(qapp, keys, monkeypatch):
    from pet import voice_factory as factory
    from realtime_voice_chat.hwprobe import empty_result
    from realtime_voice_chat.tts import DoubaoCloudTts

    monkeypatch.setattr(factory, "probe_gpu", lambda: empty_result())
    cfg = FakeConfig({})
    thread = factory.start_hw_probe_background(cfg)
    assert thread is not None
    thread.join(5.0)
    assert cfg.save_count == 1
    assert cfg.data["voice_chat_hw_vram_mb"] == 0
    assert cfg.data["voice_chat_hw_local_recommended"] is False
    svc = factory.build_voice_chat_service(cfg)
    assert isinstance(svc._tts, DoubaoCloudTts)


def test_probe_failure_sentinel_keeps_cache_unready_and_retries(qapp, monkeypatch):
    """探测失败（None / ok=False）不得写成 vram_mb=0：保持 -1 供下次重试。"""
    from pet import voice_factory as factory

    monkeypatch.setattr(factory, "probe_gpu", lambda: None)
    cfg = FakeConfig({})
    logs = []
    assert factory.probe_and_cache_gpu(cfg, log=logs.append) is False
    assert cfg.save_count == 0
    assert cfg.data.get("voice_chat_hw_vram_mb", -1) == -1
    assert factory.hw_cache_ready(cfg) is False
    assert any("显卡探测失败" in line for line in logs)

    monkeypatch.setattr(factory, "probe_gpu", lambda: {"ok": False})
    assert factory.probe_and_cache_gpu(cfg, log=logs.append) is False
    assert cfg.save_count == 0
    assert factory.hw_cache_ready(cfg) is False

    monkeypatch.setattr(factory, "probe_gpu", lambda: {"vram_mb": -1})
    assert factory.probe_and_cache_gpu(cfg, log=logs.append) is False
    assert cfg.save_count == 0
    assert factory.hw_cache_ready(cfg) is False

    monkeypatch.setattr(factory, "probe_gpu", lambda: dict(GPU_RESULT))
    assert factory.probe_and_cache_gpu(cfg, log=logs.append) is True
    assert cfg.save_count == 1
    assert cfg.data["voice_chat_hw_vram_mb"] == GPU_RESULT["vram_mb"]
    assert factory.hw_cache_ready(cfg) is True


# ---------------------------------------------------------------- 设置页推荐 / 选项 / 文案


@pytest.fixture
def page_factory(monkeypatch):
    from pet.voice_chat import settings_page

    monkeypatch.setattr(settings_page, "input_devices", lambda: [])
    monkeypatch.setattr(settings_page, "output_devices", lambda: [])
    monkeypatch.setattr(settings_page.tts_secrets, "get", lambda ref: "")
    monkeypatch.setattr(settings_page.tts_secrets, "persisted", lambda ref: False)
    created = []

    def factory(data=None):
        cfg = FakeConfig(data)
        page = settings_page.VoiceChatSettingsPage(cfg)
        page.show()
        QApplication.processEvents()
        created.append(page)
        return page, cfg

    yield factory
    for page in created:
        page.close()


def test_hw_recommendation_label_shows_gpu_when_cached(page_factory):
    page, _ = page_factory(dict(CACHED_LOCAL))
    text = page.hw_recommend_label.text()
    assert "检测到" in text
    assert "RTX 5060" in text
    assert "8GB" in text
    assert "推荐本地 GPT-SoVITS v5" in text
    assert page.hw_guide_btn.text() == "安装指引"


def test_hw_recommendation_label_shows_unprobed_without_cache(page_factory):
    page, _ = page_factory({})
    text = page.hw_recommend_label.text()
    assert "探测中" in text or "未探测" in text


def test_hw_recommendation_label_shows_cloud_when_not_recommended(page_factory):
    from pet.voice_chat.settings_page import hw_recommendation_text

    text = hw_recommendation_text(FakeConfig(dict(CACHED_NEGATIVE)))
    assert "豆包云" in text


def test_hw_install_guide_button_opens_markdown(page_factory, monkeypatch):
    from pet.voice_chat import settings_page

    opened = []
    monkeypatch.setattr(
        settings_page.os, "startfile", lambda path: opened.append(path), raising=False)
    page, _ = page_factory(dict(CACHED_LOCAL))
    page.hw_guide_btn.click()
    assert len(opened) == 1
    assert str(opened[0]).replace("\\", "/").endswith("GPT-SOVITS-安装指引.md")
    assert settings_page.install_guide_path().exists()


def test_asr_local_options_whisper_and_qwen3_enabled(page_factory):
    page, _ = page_factory({})
    select = page.asr_backend_select
    assert select.currentData() == "doubao_cloud"
    cloud_index = select.findData("doubao_cloud")
    assert select.isItemDisabled(cloud_index) is False
    whisper_index = select.findData("whisper")
    assert whisper_index >= 0
    assert "本地" in select.itemText(whisper_index)
    assert "待接入" not in select.itemText(whisper_index)
    assert select.isItemDisabled(whisper_index) is False
    qwen_index = select.findData("qwen3")
    assert qwen_index >= 0
    assert "Qwen3-ASR" in select.itemText(qwen_index)
    assert "本地" in select.itemText(qwen_index)
    assert "待接入" not in select.itemText(qwen_index)
    assert select.isItemDisabled(qwen_index) is False


def test_weight_path_hints_explain_model_selection(page_factory):
    """2026-12-19 Q15：权重路径不再写成「仅记录」，而是明确可选/填写并与音色相关。"""
    page, _ = page_factory({"voice_chat_tts_backend": "gpt_sovits"})
    for key in ("voice_chat_tts_model_gpt", "voice_chat_tts_model_sovits"):
        hint = page.rows[key].hint_label.text()
        assert "权重文件" in hint
        assert "选择或填写" in hint
        assert "仅记录" not in hint


def test_cloud_tts_consumes_configured_language(qapp, keys, monkeypatch):
    from pet import voice_factory as factory
    from realtime_voice_chat import tts as tts_mod

    captured = {}

    class FakeResp:
        def read(self, *a):
            return b""

        def __iter__(self):
            return iter([json.dumps({"event": "final", "is_final": True}).encode()])

        def close(self):
            pass

    def fake_open(req, timeout=None):
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return FakeResp()

    monkeypatch.setattr(tts_mod.urllib.request, "urlopen", fake_open)
    cfg = FakeConfig({
        **CACHED_NEGATIVE,
        "voice_chat_tts_backend": "doubao_cloud",
        "voice_chat_tts_language": "ja",
    })
    svc = factory.build_voice_chat_service(cfg)
    list(svc._tts.open_stream("你好"))
    assert captured["body"]["language_code"] == "ja"


# ---------------------------------------------------------------- 本地 ASR 后端密钥门禁


@pytest.mark.parametrize("asr_backend", ["qwen3", "whisper"])
def test_local_asr_with_cloud_tts_requires_doubao_key(
        qapp, monkeypatch, asr_backend):
    from pet import voice_factory as factory

    monkeypatch.setattr(
        factory.tts_secrets, "get",
        lambda ref: "llm-key" if ref == "provider/openai-main" else None,
    )
    cfg = FakeConfig({
        **CACHED_NEGATIVE,
        "voice_chat_asr_backend": asr_backend,
        "voice_chat_tts_backend": "doubao_cloud",
    })
    with pytest.raises(factory.VoiceChatUnavailable, match="豆包云密钥"):
        factory.build_voice_chat_service(cfg)


@pytest.mark.parametrize("asr_backend", ["qwen3", "whisper"])
def test_local_asr_with_local_tts_builds_without_doubao_key(
        qapp, monkeypatch, asr_backend):
    from pet import voice_factory as factory

    monkeypatch.setattr(
        factory.tts_secrets, "get",
        lambda ref: "llm-key" if ref == "provider/openai-main" else None,
    )
    cfg = FakeConfig({
        **CACHED_NEGATIVE,
        "voice_chat_asr_backend": asr_backend,
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_tts_ref_audio": r"D:\ref.wav",
    })
    svc = factory.build_voice_chat_service(cfg)
    assert svc._asr_backend == asr_backend
    assert svc._asr_url == factory.default_local_asr_url(asr_backend)
    assert svc._asr_key == ""


def test_cloud_asr_still_requires_doubao_key(qapp, monkeypatch):
    from pet import voice_factory as factory

    monkeypatch.setattr(
        factory.tts_secrets, "get",
        lambda ref: "llm-key" if ref == "provider/openai-main" else None,
    )
    cfg = FakeConfig({
        **CACHED_NEGATIVE,
        "voice_chat_asr_backend": "doubao_cloud",
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_tts_ref_audio": r"D:\ref.wav",
    })
    with pytest.raises(factory.VoiceChatUnavailable, match="豆包云密钥"):
        factory.build_voice_chat_service(cfg)


# ---------------------------------------------------------------- config 四键


def test_hw_cache_keys_registered_normalized_and_roundtrip(tmp_path):
    from pet.config import Config

    cfg = Config(base=tmp_path)
    assert cfg.data["voice_chat_hw_gpu_name"] == ""
    assert cfg.data["voice_chat_hw_vram_mb"] == -1
    assert cfg.data["voice_chat_hw_local_recommended"] is False
    assert cfg.data["voice_chat_hw_nvidia50"] is False

    cfg.set("voice_chat_hw_gpu_name", 123)
    assert cfg.data["voice_chat_hw_gpu_name"] == ""
    cfg.set("voice_chat_hw_vram_mb", "oops")
    assert cfg.data["voice_chat_hw_vram_mb"] == -1
    cfg.set("voice_chat_hw_local_recommended", "false")
    assert cfg.data["voice_chat_hw_local_recommended"] is False
    cfg.set("voice_chat_hw_nvidia50", "true")
    assert cfg.data["voice_chat_hw_nvidia50"] is True

    cfg.set("voice_chat_hw_gpu_name", "  NVIDIA GeForce RTX 5060 Laptop GPU  ")
    cfg.set("voice_chat_hw_vram_mb", 8151)
    cfg.set("voice_chat_hw_local_recommended", True)
    cfg.set("voice_chat_hw_nvidia50", True)
    assert cfg.save() is True
    loaded = Config(base=tmp_path)
    assert loaded.data["voice_chat_hw_gpu_name"] == "NVIDIA GeForce RTX 5060 Laptop GPU"
    assert loaded.data["voice_chat_hw_vram_mb"] == 8151
    assert loaded.data["voice_chat_hw_local_recommended"] is True
    assert loaded.data["voice_chat_hw_nvidia50"] is True
