# -*- coding: utf-8 -*-
"""语音对话设置页（独立模块）：构造 / apply / refresh / 凭据 / 设备 / 依赖显隐。

测试口径（子代理 C 交接口径）：
- 配置用**本地桩**（只实现 ``get`` / ``set``），不依赖 ``config.py`` 的默认值登记——
  那些键由并行子代理登记，本页只按蓝图 §5.1 键表读写。
- 设备枚举与钥匙串一律打桩：本文件不碰真实声卡、不读真实 keyring。
- 页可独立构造、独立 apply/refresh；装配（侧栏域、保存闸门）归对话框。
"""

from __future__ import annotations

import pytest

from PySide6.QtWidgets import QApplication


class StubConfig:
    """只实现设置页用到的两个方法，记录每次 set（证明 refresh 不写配置）。"""

    def __init__(self, data=None):
        self.data = dict(data or {})
        self.writes: list[tuple[str, object]] = []

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.writes.append((key, value))
        self.data[key] = value


@pytest.fixture(scope="module", autouse=True)
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """设备枚举/钥匙串打桩：用例之间不互相污染，也不碰真实硬件。"""
    from pet.voice_chat import settings_page

    monkeypatch.setattr(
        settings_page, "input_devices", lambda: [(0, "麦克风 A"), (1, "麦克风 B")]
    )
    monkeypatch.setattr(settings_page, "output_devices", lambda: [])
    monkeypatch.setattr(settings_page.tts_secrets, "get", lambda ref: "")
    monkeypatch.setattr(settings_page.tts_secrets, "persisted", lambda ref: False)
    monkeypatch.setattr(settings_page.tts_secrets, "set", lambda ref, value: True)
    monkeypatch.setattr(settings_page.tts_secrets, "clear", lambda ref: None)
    monkeypatch.setattr(settings_page, "_query_bili_status", lambda: {
        "installed": True, "logged_in": False, "uid": "", "uname": "",
        "version": "1.0.0", "cli": "", "error": "", "hint": "",
    })
    monkeypatch.setattr(settings_page, "_query_douyin_status", lambda: {
        "installed": True, "running": True, "owned": False,
        "version": "2.0.0", "error": "", "hint": "",
    })


@pytest.fixture
def make_page():
    from pet.voice_chat.settings_page import VoiceChatSettingsPage

    created: list = []

    def factory(data=None):
        cfg = StubConfig(data)
        page = VoiceChatSettingsPage(cfg)
        page.show()
        QApplication.processEvents()
        created.append(page)
        return page, cfg

    yield factory
    for page in created:
        page.close()


# ---------------------------------------------------------------- 构造


def test_page_constructs_from_empty_config(make_page):
    page, cfg = make_page()

    assert page.enabled_check.isChecked() is False
    assert page.interrupt_check.isChecked() is True
    assert page.bubble_check.isChecked() is True
    assert page.tts_backend_select.currentData() == "doubao_cloud"
    assert page.asr_backend_select.currentData() == "doubao_cloud"
    assert page.endpoint_short_ms_spin.value() == 160
    assert page.endpoint_long_ms_spin.value() == 450
    assert page.endpoint_rms_spin.value() == 300
    assert page.asr_language_select.currentData() == "zh"
    assert page.asr_service_dir_edit.text() == ""
    assert page.asr_autostart_check.isChecked() is True
    assert page.asr_model_dir_edit.text() == ""
    assert page.asr_device_select.currentData() == "auto"
    assert page.tts_language_select.currentData() == "zh"
    assert page.tts_url_edit.text() == "http://127.0.0.1:9880"
    assert page.secret_edit.text() == ""
    assert page.secret_edit.echoMode() == page.secret_edit.EchoMode.Password
    assert cfg.writes == [], "构造期不写配置"


def test_bad_config_values_fall_back_without_raising(make_page):
    page, _ = make_page(
        {
            "voice_chat_asr_backend": 123,
            "voice_chat_tts_backend": "nope",
            "voice_chat_input_device": "abc",
            "voice_chat_endpoint_short_ms": "oops",
            "voice_chat_endpoint_long_ms": 5,
            "voice_chat_endpoint_rms": 999999,
        }
    )
    assert page.asr_backend_select.currentData() == "doubao_cloud"
    assert page.tts_backend_select.currentData() == "doubao_cloud"
    assert page.input_device_select.currentData() == -1
    assert page.endpoint_short_ms_spin.value() == 160
    assert page.endpoint_long_ms_spin.value() == 5
    assert page.endpoint_rms_spin.value() == 32768, "区间上限与 config 护栏一致"


# ---------------------------------------------------------------- 写回


def test_apply_writes_every_key(make_page):
    page, cfg = make_page()
    page.enabled_check.setChecked(True)
    page.interrupt_check.setChecked(False)
    page.bubble_check.setChecked(False)
    page.asr_backend_select.setCurrentData("qwen3")
    page.asr_url_edit.setText("  http://127.0.0.1:8001  ")
    page.asr_language_select.setCurrentData("en")
    page.asr_service_dir_edit.setText("  D:/local-asr  ")
    page.asr_autostart_check.setChecked(False)
    page.asr_model_dir_edit.setText("  D:/models/whisper  ")
    page.asr_device_select.setCurrentData("cuda")
    page.tts_backend_select.setCurrentData("gpt_sovits")
    page.tts_url_edit.setText("http://127.0.0.1:9880")
    page.tts_model_gpt_edit.setText("D:/gpt-sovits/GPT_weights/m.ckpt")
    page.tts_model_sovits_edit.setText("D:/gpt-sovits/SoVITS_weights/m.pth")
    page.tts_ref_audio_edit.setText("D:/gpt-sovits/ref.wav")
    page.tts_ref_text_edit.setPlainText("  参考文本  ")
    page.tts_language_select.setCurrentData("zh")
    page.tts_voice_edit.setText("voice-id-1")
    page.input_device_select.setCurrentIndex(2)  # 麦克风 B（设备 id 1）
    page.endpoint_short_ms_spin.setValue(180)
    page.endpoint_long_ms_spin.setValue(520)
    page.endpoint_rms_spin.setValue(420)

    page.apply_to_config()

    assert cfg.data["voice_chat_enabled"] is True
    assert cfg.data["voice_chat_interrupt_enabled"] is False
    assert cfg.data["voice_chat_bubble_enabled"] is False
    assert cfg.data["voice_chat_asr_backend"] == "qwen3"
    assert cfg.data["voice_chat_asr_url"] == "http://127.0.0.1:8001"
    assert cfg.data["voice_chat_asr_language"] == "en"
    assert cfg.data["voice_chat_asr_service_dir"] == "D:/local-asr"
    assert cfg.data["voice_chat_asr_autostart"] is False
    assert cfg.data["voice_chat_asr_model_dir"] == "D:/models/whisper"
    assert cfg.data["voice_chat_asr_device"] == "cuda"
    assert cfg.data["voice_chat_tts_backend"] == "gpt_sovits"
    assert cfg.data["voice_chat_tts_url"] == "http://127.0.0.1:9880"
    assert cfg.data["voice_chat_tts_model_gpt"] == "D:/gpt-sovits/GPT_weights/m.ckpt"
    assert cfg.data["voice_chat_tts_model_sovits"] == "D:/gpt-sovits/SoVITS_weights/m.pth"
    assert cfg.data["voice_chat_tts_ref_audio"] == "D:/gpt-sovits/ref.wav"
    assert cfg.data["voice_chat_tts_ref_text"] == "参考文本"
    assert cfg.data["voice_chat_tts_language"] == "zh"
    assert cfg.data["voice_chat_tts_voice"] == "voice-id-1"
    assert cfg.data["voice_chat_input_device"] == 1
    assert cfg.data["voice_chat_endpoint_short_ms"] == 180
    assert cfg.data["voice_chat_endpoint_long_ms"] == 520
    assert cfg.data["voice_chat_endpoint_rms"] == 420


def test_apply_default_device_is_empty_string(make_page):
    page, cfg = make_page()
    page.apply_to_config()
    assert cfg.data["voice_chat_input_device"] == -1
    assert cfg.data["voice_chat_output_device"] == -1


def test_apply_keeps_values_of_hidden_rows(make_page):
    """后端切到云时本地的模型/参考路径行是隐藏的，但值照旧写回、不被抹掉。"""
    page, cfg = make_page(
        {
            "voice_chat_tts_backend": "gpt_sovits",
            "voice_chat_tts_model_gpt": "D:/keep/gpt.ckpt",
            "voice_chat_tts_ref_audio": "D:/keep/ref.wav",
        }
    )
    page.tts_backend_select.setCurrentData("doubao_cloud")
    QApplication.processEvents()
    assert not page.rows["voice_chat_tts_model_gpt"].isVisible()

    page.apply_to_config()
    assert cfg.data["voice_chat_tts_model_gpt"] == "D:/keep/gpt.ckpt"
    assert cfg.data["voice_chat_tts_ref_audio"] == "D:/keep/ref.wav"


# ---------------------------------------------------------------- 回读


def test_refresh_from_config_reads_back_without_writing(make_page):
    stored = {
        "voice_chat_enabled": True,
        "voice_chat_interrupt_enabled": False,
        "voice_chat_bubble_enabled": False,
        "voice_chat_asr_backend": "whisper",
        "voice_chat_asr_url": "http://127.0.0.1:9001",
        "voice_chat_asr_language": "zh",
        "voice_chat_asr_service_dir": "D:/asr-service",
        "voice_chat_asr_autostart": False,
        "voice_chat_asr_model_dir": "D:/asr-model",
        "voice_chat_asr_device": "cpu",
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_tts_url": "http://127.0.0.1:9880",
        "voice_chat_tts_model_gpt": "D:/m/gpt.ckpt",
        "voice_chat_tts_model_sovits": "D:/m/sovits.pth",
        "voice_chat_tts_ref_audio": "D:/m/ref.wav",
        "voice_chat_tts_ref_text": "参考文本",
        "voice_chat_tts_language": "zh",
        "voice_chat_tts_voice": "voice-2",
        "voice_chat_input_device": 1,
        "voice_chat_output_device": -1,
        "voice_chat_endpoint_short_ms": 200,
        "voice_chat_endpoint_long_ms": 600,
        "voice_chat_endpoint_rms": 350,
    }
    page, cfg = make_page(stored)

    page.enabled_check.setChecked(False)  # 弄脏控件，再回读
    page.tts_model_gpt_edit.setText("dirty")
    page.refresh_from_config()

    assert page.enabled_check.isChecked() is True
    assert page.interrupt_check.isChecked() is False
    assert page.bubble_check.isChecked() is False
    assert page.asr_backend_select.currentData() == "whisper"
    assert page.asr_url_edit.text() == "http://127.0.0.1:9001"
    assert page.asr_language_select.currentData() == "zh"
    assert page.asr_service_dir_edit.text() == "D:/asr-service"
    assert page.asr_autostart_check.isChecked() is False
    assert page.asr_model_dir_edit.text() == "D:/asr-model"
    assert page.asr_device_select.currentData() == "cpu"
    assert page.tts_backend_select.currentData() == "gpt_sovits"
    assert page.tts_model_gpt_edit.text() == "D:/m/gpt.ckpt"
    assert page.tts_model_sovits_edit.text() == "D:/m/sovits.pth"
    assert page.tts_ref_audio_edit.text() == "D:/m/ref.wav"
    assert page.tts_ref_text_edit.toPlainText() == "参考文本"
    assert page.tts_voice_edit.text() == "voice-2"
    assert page.input_device_select.currentData() == 1
    assert page.endpoint_short_ms_spin.value() == 200
    assert page.endpoint_long_ms_spin.value() == 600
    assert page.endpoint_rms_spin.value() == 350
    assert cfg.writes == [], "refresh 只读不写"


# ---------------------------------------------------------------- 凭据


def test_secret_is_written_to_keychain_not_config(make_page, monkeypatch):
    from pet.voice_chat import settings_page

    saved: dict[str, str] = {}

    def fake_set(ref, value):
        saved[ref] = value
        return True

    monkeypatch.setattr(settings_page.tts_secrets, "set", fake_set)
    page, cfg = make_page()

    page.secret_edit.setText("sk-plain-text")
    page.apply_to_config()

    assert saved == {settings_page.DOUBAO_KEY_REF: "sk-plain-text"}
    assert settings_page.DOUBAO_KEY_REF not in cfg.data
    assert "sk-plain-text" not in str(cfg.data)
    assert "voice_chat_doubao_api_key" not in cfg.data
    assert page.secret_edit.text() == "", "保存后输入框清空"


def test_blank_secret_does_not_touch_saved_value(make_page, monkeypatch):
    from pet.voice_chat import settings_page

    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        settings_page.tts_secrets, "set", lambda ref, value: calls.append((ref, value)) or True
    )
    page, _ = make_page()

    page.secret_edit.clear()
    page.apply_to_config()

    assert calls == [], "留空 = 不改动已保存的凭据"


def test_secret_row_reports_saved_state(make_page, monkeypatch):
    from pet.voice_chat import settings_page

    monkeypatch.setattr(settings_page.tts_secrets, "get", lambda ref: "sk-saved")
    monkeypatch.setattr(settings_page.tts_secrets, "persisted", lambda ref: True)
    page, _ = make_page()

    assert page.secret_edit.text() == "", "已保存的密钥不回显"
    assert "已保存" in page.rows["voice_chat_doubao_api_key"].hint_label.text()


def test_secret_clear_button_clears_keychain(make_page, monkeypatch):
    from pet.voice_chat import settings_page

    cleared: list[str] = []
    monkeypatch.setattr(settings_page.tts_secrets, "clear", lambda ref: cleared.append(ref))
    page, _ = make_page()

    page.secret_clear_btn.click()

    assert cleared == [settings_page.DOUBAO_KEY_REF]
    assert "还没设置" in page.rows["voice_chat_doubao_api_key"].hint_label.text()


# ---------------------------------------------------------------- 设备


def test_input_devices_come_from_enumeration(make_page):
    page, _ = make_page({"voice_chat_input_device": 1})

    assert page.input_device_select.count() == 3
    assert page.input_device_select.itemData(0) == -1
    assert page.input_device_select.itemText(0).startswith("系统默认")
    assert [page.input_device_select.itemData(i) for i in (1, 2)] == [0, 1]
    assert "麦克风 A" in page.input_device_select.itemText(1)
    assert page.input_device_select.currentData() == 1


def test_output_device_is_system_default_only(make_page):
    page, cfg = make_page()

    assert page.output_device_select.count() == 1
    assert page.output_device_select.currentData() == -1
    assert page.output_device_select.currentText().startswith("系统默认")
    page.apply_to_config()
    assert cfg.data["voice_chat_output_device"] == -1


def test_output_device_keeps_stored_index_not_in_list(make_page):
    page, cfg = make_page({"voice_chat_output_device": 2})

    assert page.output_device_select.count() == 2
    assert page.output_device_select.currentData() == 2
    page.apply_to_config()
    assert cfg.data["voice_chat_output_device"] == 2


# ---------------------------------------------------------------- 依赖显隐


def test_tts_rows_follow_backend(make_page):
    page, _ = make_page()

    page.tts_backend_select.setCurrentData("gpt_sovits")
    QApplication.processEvents()
    for key in (
        "voice_chat_tts_url",
        "voice_chat_tts_ref_audio",
        "voice_chat_tts_ref_text",
    ):
        assert not page.rows[key].isHidden(), f"{key} 在本地后端下必须可见"
    for key in ("voice_chat_tts_model_gpt", "voice_chat_tts_model_sovits"):
        assert not page.rows[key].isHidden(), f"{key} 在本地后端下必须可见"
    assert page.rows["voice_chat_tts_voice"].isHidden()

    page.tts_backend_select.setCurrentData("doubao_cloud")
    QApplication.processEvents()
    for key in (
        "voice_chat_tts_url",
        "voice_chat_tts_model_gpt",
        "voice_chat_tts_model_sovits",
        "voice_chat_tts_ref_audio",
        "voice_chat_tts_ref_text",
    ):
        assert page.rows[key].isHidden(), f"{key} 在云后端下必须收起"
    assert not page.rows["voice_chat_tts_voice"].isHidden()


def test_asr_url_row_only_for_local_backends(make_page):
    page, _ = make_page()

    assert not page.rows["voice_chat_asr_url"].isVisible(), "豆包云 ASR 不需要地址"

    page.asr_backend_select.setCurrentData("qwen3")
    QApplication.processEvents()
    assert page.rows["voice_chat_asr_url"].isVisible()

    page.asr_backend_select.setCurrentData("whisper")
    QApplication.processEvents()
    assert page.rows["voice_chat_asr_url"].isVisible()

    page.asr_backend_select.setCurrentData("doubao_cloud")
    QApplication.processEvents()
    assert not page.rows["voice_chat_asr_url"].isVisible()


def test_behavior_widgets_excludes_model_rows_and_old_section_headers(make_page):
    from pet.voice_chat import settings_page as settings_page_keys

    page, _ = make_page()
    behavior = page.behavior_widgets()
    behavior_objs = set(behavior)
    for widget in behavior:
        behavior_objs.update(widget.findChildren(type(page.rows["voice_chat_enabled"])))
    behavior_ids = {id(w) for w in behavior_objs}
    for key in (
        "voice_chat_asr_backend", "voice_chat_asr_url", "voice_chat_asr_service_dir",
        "voice_chat_tts_backend", "voice_chat_tts_url", "voice_chat_tts_service_dir",
        "voice_chat_tts_model_gpt", "voice_chat_doubao_api_key",
        "voice_chat_hw_recommend",
    ):
        assert id(page.rows[key]) not in behavior_ids, key
    for key in (
        "voice_chat_enabled", "pet_volume", "voice_chat_input_device",
        "voice_chat_danmaku_enabled", "voice_chat_endpoint_short_ms",
        settings_page_keys.DANMAKU_CLI_PATH_KEY,
    ):
        assert id(page.rows[key]) in behavior_ids, key
    from PySide6.QtWidgets import QLabel

    titles = [w.text() for w in behavior if isinstance(w, QLabel)
              and w.objectName() == "sectionTitle"]
    assert "语音识别" not in titles and "语音合成" not in titles
    assert "基础设置" in titles and "直播弹幕" in titles
    assert len(page.domain_widgets()) >= len(behavior)


def test_asr_local_service_rows_follow_backend(make_page):
    page, _ = make_page()
    assert not page.rows["voice_chat_asr_service_dir"].isVisible()
    assert not page.rows["voice_chat_asr_device"].isVisible()
    page.asr_backend_select.setCurrentData("whisper")
    page.tts_backend_select.setCurrentData("gpt_sovits")
    QApplication.processEvents()
    for key in (
        "voice_chat_asr_url", "voice_chat_asr_service_dir",
        "voice_chat_asr_autostart", "voice_chat_asr_model_dir", "voice_chat_asr_device",
    ):
        assert page.rows[key].isVisible(), key
    assert not page.rows["voice_chat_doubao_api_key"].isVisible()
    page.asr_backend_select.setCurrentData("doubao_cloud")
    QApplication.processEvents()
    assert not page.rows["voice_chat_asr_service_dir"].isVisible()
    assert page.rows["voice_chat_doubao_api_key"].isVisible()


def test_secret_row_only_when_a_cloud_backend_is_selected(make_page):
    page, _ = make_page()
    assert page.rows["voice_chat_doubao_api_key"].isVisible()

    page.asr_backend_select.setCurrentData("whisper")
    page.tts_backend_select.setCurrentData("gpt_sovits")
    QApplication.processEvents()
    assert not page.rows["voice_chat_doubao_api_key"].isVisible(), "全本地时不需要云密钥"

    page.asr_backend_select.setCurrentData("doubao_cloud")
    QApplication.processEvents()
    assert page.rows["voice_chat_doubao_api_key"].isVisible()


def test_persona_row_removed_from_voice_chat_page(make_page):
    """人设提示词只留「AI 与对话 · 人设」入口：本页不再有重复行，也不写 chat 段。"""
    page, cfg = make_page({"chat": {"default_system_prompt": "你是傲娇的猫娘小咪"}})
    assert "voice_chat_persona" not in page.rows
    assert not hasattr(page, "persona_edit")
    page.apply_to_config()
    assert cfg.data["chat"]["default_system_prompt"] == "你是傲娇的猫娘小咪"


# ---------------------------------------------------------------- 直播弹幕


def test_danmaku_rows_construct_with_defaults(make_page):
    from pet.voice_chat import settings_page

    page, cfg = make_page()

    assert page.danmaku_enabled_check.isChecked() is False
    assert page.danmaku_platform_select.currentData() == "off"
    assert [
        page.danmaku_platform_select.itemData(i)
        for i in range(page.danmaku_platform_select.count())
    ] == ["off", "bili", "douyin"]
    assert page.danmaku_bili_room_edit.text() == ""
    assert page.danmaku_douyin_room_edit.text() == ""
    assert page.danmaku_batch_ms_spin.value() == 2000
    assert page.danmaku_cooldown_ms_spin.value() == 3000
    assert (page.danmaku_batch_ms_spin.minimum(), page.danmaku_batch_ms_spin.maximum()) == (0, 60000)
    assert (page.danmaku_cooldown_ms_spin.minimum(), page.danmaku_cooldown_ms_spin.maximum()) == (0, 600000)
    assert page.danmaku_batch_ms_spin.suffix().strip() == "毫秒"
    assert page.danmaku_cooldown_ms_spin.suffix().strip() == "毫秒"
    for key in (
        "voice_chat_danmaku_enabled",
        "voice_chat_danmaku_platform",
        "voice_chat_danmaku_login",
        "voice_chat_danmaku_install",
        settings_page.BILI_ROOM_KEY,
        settings_page.DOUYIN_LIVE_KEY,
        "voice_chat_danmaku_batch_window_ms",
        "voice_chat_danmaku_cooldown_ms",
    ):
        assert key in page.rows, key
    assert "voice_chat_danmaku_cookie" not in page.rows
    assert not hasattr(page, "danmaku_cookie_edit")
    assert "voice_chat_danmaku_oneclick" not in page.rows
    assert not hasattr(page, "bili_oneclick_btn")
    assert not hasattr(page, "douyin_oneclick_btn")
    assert cfg.writes == [], "构造期不写配置"
    assert page.danmaku_shared_title.text() == "弹幕回复节奏（两平台共用）"
    assert page.rows["voice_chat_danmaku_batch_window_ms"].label.text() == "攒弹幕时长"
    assert page.rows["voice_chat_danmaku_cooldown_ms"].label.text() == "回复冷却"
    assert not page.danmaku_start_hint.isHidden()
    assert "选择一个平台开始" in page.danmaku_start_hint.text()


def test_danmaku_rows_roundtrip_with_platform_room_keys(make_page):
    from pet.voice_chat import settings_page

    stored = {
        "voice_chat_danmaku_enabled": True,
        "voice_chat_danmaku_platform": "bili",
        "voice_chat_danmaku_room_id": "12345",
        settings_page.BILI_ROOM_KEY: "12345",
        settings_page.DOUYIN_LIVE_KEY: "722967869145",
        "voice_chat_danmaku_batch_window_ms": 1500,
        "voice_chat_danmaku_cooldown_ms": 5000,
    }
    page, cfg = make_page(stored)

    assert page.danmaku_enabled_check.isChecked() is True
    assert page.danmaku_platform_select.currentData() == "bili"
    assert page.danmaku_bili_room_edit.text() == "12345"
    assert page.danmaku_douyin_room_edit.text() == "722967869145"
    assert page.danmaku_batch_ms_spin.value() == 1500
    assert page.danmaku_cooldown_ms_spin.value() == 5000

    page.danmaku_enabled_check.setChecked(False)
    page.danmaku_platform_select.setCurrentData("douyin")
    page.danmaku_douyin_room_edit.setText(" 98765 ")
    page.danmaku_batch_ms_spin.setValue(2500)
    page.danmaku_cooldown_ms_spin.setValue(4000)
    page.apply_to_config()
    assert cfg.data["voice_chat_danmaku_enabled"] is False
    assert cfg.data["voice_chat_danmaku_platform"] == "douyin"
    assert cfg.data[settings_page.DOUYIN_LIVE_KEY] == "98765"
    assert cfg.data[settings_page.BILI_ROOM_KEY] == "12345"
    assert cfg.data["voice_chat_danmaku_room_id"] == "98765"
    assert cfg.data["voice_chat_danmaku_batch_window_ms"] == 2500
    assert cfg.data["voice_chat_danmaku_cooldown_ms"] == 4000

    page.refresh_from_config()
    assert page.danmaku_batch_ms_spin.value() == 2500
    assert page.danmaku_cooldown_ms_spin.value() == 4000


def test_danmaku_platform_driven_visibility_and_single_account_area(make_page):
    from pet.voice_chat import settings_page

    page, _ = make_page()
    QApplication.processEvents()
    assert not page.rows["voice_chat_danmaku_login"].isVisible()
    assert not page.rows[settings_page.BILI_ROOM_KEY].isVisible()
    assert not page.rows[settings_page.DOUYIN_LIVE_KEY].isVisible()
    assert not page.rows["voice_chat_danmaku_install"].isVisible()
    assert page.danmaku_start_hint.isVisible()

    page.danmaku_platform_select.setCurrentData("bili")
    QApplication.processEvents()
    assert page.rows["voice_chat_danmaku_login"].isVisible()
    assert page.rows[settings_page.BILI_ROOM_KEY].isVisible()
    assert not page.rows[settings_page.DOUYIN_LIVE_KEY].isVisible()
    assert page.danmaku_shared_title.isVisible()
    assert not page.danmaku_start_hint.isVisible()
    assert page.rows["voice_chat_danmaku_batch_window_ms"].isVisible()
    assert page.rows["voice_chat_danmaku_cooldown_ms"].isVisible()
    assert page.rows[settings_page.DANMAKU_CLI_PATH_KEY].isHidden() is False
    assert page.rows[settings_page.DOUYINLIVE_DIR_KEY].isHidden() is True

    page.danmaku_platform_select.setCurrentData("douyin")
    QApplication.processEvents()
    assert page.rows[settings_page.DOUYIN_LIVE_KEY].isVisible()
    assert not page.rows[settings_page.BILI_ROOM_KEY].isVisible()
    assert page.rows[settings_page.DOUYINLIVE_DIR_KEY].isHidden() is False

    page.danmaku_platform_select.setCurrentData("off")
    QApplication.processEvents()
    for key in (
        "voice_chat_danmaku_login",
        "voice_chat_danmaku_install",
        settings_page.BILI_ROOM_KEY,
        settings_page.DOUYIN_LIVE_KEY,
        "voice_chat_danmaku_batch_window_ms",
        "voice_chat_danmaku_cooldown_ms",
    ):
        assert not page.rows[key].isVisible(), key
    assert page.rows["voice_chat_danmaku_enabled"].isVisible()
    assert page.rows["voice_chat_danmaku_platform"].isVisible()
    assert page.danmaku_start_hint.isVisible()


def test_danmaku_paths_live_in_advanced_fold_and_weights_in_model_section(make_page):
    from pet.voice_chat import settings_page
    from pet.settings_widgets import CollapsibleGroup

    page, _ = make_page({"voice_chat_danmaku_platform": "bili"})
    group = page.advanced_group
    assert isinstance(group, CollapsibleGroup)
    assert group.is_expanded() is False
    for key in (
        settings_page.DANMAKU_CLI_PATH_KEY,
        settings_page.DOUYINLIVE_DIR_KEY,
    ):
        row = page.rows[key]
        ancestor = row.parentWidget()
        inside = False
        while ancestor is not None:
            if isinstance(ancestor, CollapsibleGroup):
                inside = True
                break
            ancestor = ancestor.parentWidget()
        assert inside, f"{key} 应在高级折叠里"
    behavior_ids = {id(w) for w in page.behavior_widgets()}
    for key in ("voice_chat_tts_model_gpt", "voice_chat_tts_model_sovits"):
        row = page.rows[key]
        assert id(row) not in behavior_ids
        ancestor = row.parentWidget()
        inside = False
        while ancestor is not None:
            if isinstance(ancestor, CollapsibleGroup):
                inside = True
                break
            ancestor = ancestor.parentWidget()
        assert not inside, f"{key} 已随语音合成归「模型与 API」域，不再在行为域高级折叠里"


def test_asr_language_hint_does_not_promise_auto_mixed_language(make_page):
    page, _ = make_page()
    hint = page.rows["voice_chat_asr_language"].hint_label.text()
    assert "自动识别" not in hint and "中英夹杂" not in hint
    assert [page.asr_language_select.itemData(i)
            for i in range(page.asr_language_select.count())] == ["zh", "en"]


def test_clear_context_button_clears_saved_history_and_is_ui_only(make_page, tmp_path, monkeypatch):
    from realtime_voice_chat import context
    from pet.voice_chat import settings_page
    from PySide6.QtWidgets import QMessageBox

    history_path = tmp_path / context.CONTEXT_FILE_NAME
    context.write_history(history_path, [
        {"role": "user", "content": "旧问"},
        {"role": "assistant", "content": "旧答。"},
    ])
    page, cfg = make_page()
    cfg.dir = tmp_path

    assert settings_page.VOICE_CONTEXT_CLEAR_ROW_KEY in page.rows
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    page.clear_context_btn.click()
    assert history_path.exists()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    page.clear_context_btn.click()

    assert not history_path.exists()
    assert context.load_history(history_path, max_turns=12, max_chars=2000) == []
    assert page.clear_context_status.text()
    page.apply_to_config()
    assert settings_page.VOICE_CONTEXT_CLEAR_ROW_KEY not in cfg.data
    assert settings_page.VOICE_CONTEXT_CLEAR_ROW_KEY not in [k for k, _ in cfg.writes]


def test_clear_context_writes_cross_process_marker_without_live_shell(
        make_page, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from pet import app as app_mod
    from pet.voice_chat import settings_page
    from realtime_voice_chat import context

    history_path = tmp_path / context.CONTEXT_FILE_NAME
    context.write_history(history_path, [{"role": "user", "content": "旧问"}])
    monkeypatch.setattr(app_mod, "_notify_voice_chat_context_cleared", lambda: False)
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)
    page, cfg = make_page()
    cfg.dir = tmp_path
    try:
        page.clear_context_btn.click()
        assert not history_path.exists()
        assert (tmp_path / settings_page.CONTEXT_CLEAR_MARKER_NAME).exists()
        assert "已清空" in page.clear_context_status.text()
    finally:
        page.close()


def test_clear_context_clears_live_shell_history(make_page, tmp_path, monkeypatch):
    import weakref

    from PySide6.QtWidgets import QMessageBox

    from pet import app as app_mod
    from pet.voice_chat import settings_page
    from realtime_voice_chat import context

    history_path = tmp_path / context.CONTEXT_FILE_NAME
    context.write_history(history_path, [{"role": "user", "content": "旧问"}])

    class _FakeService:
        def __init__(self):
            self.cleared = 0
            self._history = [{"role": "user", "content": "旧问"}]

        def clear_history(self):
            self.cleared += 1
            self._history = []

    shell = app_mod.AppShell.__new__(app_mod.AppShell)
    shell.voice_chat_service = _FakeService()
    shell._voice_chat_started = True
    monkeypatch.setattr(app_mod, "_LIVE_SHELLS", weakref.WeakSet([shell]))
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)
    page, cfg = make_page()
    cfg.dir = tmp_path
    try:
        page.clear_context_btn.click()
        assert shell.voice_chat_service.cleared == 1
        assert shell.voice_chat_service._history == []
        assert not (tmp_path / settings_page.CONTEXT_CLEAR_MARKER_NAME).exists()
    finally:
        page.close()


# ---------------------------------------------------------------- 账号区 / 徽章 / 确认


def _page_with_status(make_page, platform, bili_status=None, douyin_status=None,
                      extra=None, secrets=None, monkeypatch=None):
    from pet.voice_chat import settings_page

    if monkeypatch is not None:
        if bili_status is not None:
            monkeypatch.setattr(settings_page, "_query_bili_status", lambda: dict(bili_status))
        if douyin_status is not None:
            monkeypatch.setattr(settings_page, "_query_douyin_status", lambda: dict(douyin_status))
        if secrets is not None:
            monkeypatch.setattr(settings_page.tts_secrets, "get",
                                lambda ref: secrets.get(ref, ""))
    data = {"voice_chat_danmaku_platform": platform}
    if extra:
        data.update(extra)
    return make_page(data)


def test_account_badge_and_button_matrix_for_bili(make_page, monkeypatch):
    from pet.voice_chat import settings_page

    page, _ = _page_with_status(
        make_page, "bili",
        bili_status={"installed": False, "logged_in": False, "uid": "", "uname": "",
                     "version": "", "cli": "", "error": "", "hint": ""},
        monkeypatch=monkeypatch)
    assert _wait_until(lambda: page.danmaku_account_badge.text() == "未安装")
    assert not page.danmaku_scan_btn.isVisible()
    assert not page.danmaku_change_btn.isVisible()
    assert not page.danmaku_logout_btn.isVisible()
    assert page.rows["voice_chat_danmaku_install"].isVisible()
    page.close()

    page, _ = _page_with_status(
        make_page, "bili",
        bili_status={"installed": True, "logged_in": False, "uid": "", "uname": "",
                     "version": "1.0.4", "cli": "", "error": "", "hint": ""},
        monkeypatch=monkeypatch)
    assert _wait_until(lambda: page.danmaku_account_badge.text() == "已安装未登录")
    assert "未登录（匿名也能听）" in page.danmaku_account_meta.text()
    assert page.danmaku_scan_btn.isVisible()
    assert not page.danmaku_change_btn.isVisible()
    assert not page.danmaku_logout_btn.isVisible()
    assert "B站" in page.danmaku_summary_label.text()
    page.close()

    page, _ = _page_with_status(
        make_page, "bili",
        bili_status={"installed": True, "logged_in": True, "uid": "42",
                     "uname": "小电视", "version": "1.0.4", "cli": "",
                     "error": "", "hint": ""},
        secrets={settings_page.DANMAKU_COOKIE_REF: "SESSDATA=S"},
        monkeypatch=monkeypatch)
    assert _wait_until(lambda: page.danmaku_account_badge.text() == "已就绪")
    assert "小电视" in page.danmaku_account_meta.text()
    assert "UID 42" in page.danmaku_account_meta.text()
    assert not page.danmaku_scan_btn.isVisible()
    assert page.danmaku_change_btn.isVisible()
    assert page.danmaku_logout_btn.isVisible()
    assert "登录态已保存" in page.danmaku_summary_label.text()
    page.close()


def test_bili_logged_in_follows_keychain_cookie_not_bit_status(make_page, monkeypatch):
    from pet.voice_chat import settings_page

    page, _ = _page_with_status(
        make_page, "bili",
        bili_status={"installed": True, "logged_in": True, "uid": "42",
                     "uname": "小电视", "version": "1.0.4", "cli": "",
                     "error": "", "hint": ""},
        secrets={},
        monkeypatch=monkeypatch)
    assert _wait_until(lambda: page.danmaku_account_badge.text() == "已安装未登录")
    assert page.danmaku_scan_btn.isVisible()
    assert not page.danmaku_change_btn.isVisible()
    assert "未登录（匿名也能听）" in page.danmaku_summary_label.text()
    page.close()

    page, _ = _page_with_status(
        make_page, "bili",
        bili_status={"installed": True, "logged_in": False, "uid": "", "uname": "",
                     "version": "1.0.4", "cli": "", "error": "", "hint": ""},
        secrets={settings_page.DANMAKU_COOKIE_REF: "SESSDATA=S"},
        monkeypatch=monkeypatch)
    assert _wait_until(lambda: page.danmaku_account_badge.text() == "已就绪")
    assert page.danmaku_change_btn.isVisible()
    page.close()


def test_bili_logout_returns_to_not_logged_in(make_page, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from pet.voice_chat import settings_page

    store = {settings_page.DANMAKU_COOKIE_REF: "SESSDATA=S"}
    monkeypatch.setattr(settings_page.tts_secrets, "get", lambda ref: store.get(ref, ""))
    monkeypatch.setattr(settings_page.tts_secrets, "clear", lambda ref: store.pop(ref, None))
    page, _ = make_page({
        "voice_chat_danmaku_enabled": True,
        "voice_chat_danmaku_platform": "bili",
        settings_page.BILI_ROOM_KEY: "12345",
    })
    try:
        assert _wait_until(lambda: page.danmaku_account_badge.text() == "已就绪")
        monkeypatch.setattr(QMessageBox, "question",
                            lambda *a, **k: QMessageBox.StandardButton.Yes)
        page.danmaku_logout_btn.click()
        assert _wait_until(lambda: page.danmaku_account_badge.text() == "已安装未登录")
        assert page.danmaku_scan_btn.isVisible()
        assert not page.danmaku_logout_btn.isVisible()
        assert "未登录（匿名也能听）" in page.danmaku_summary_label.text()
    finally:
        page.close()


def test_account_badge_states_for_douyin(make_page, monkeypatch):
    from pet.voice_chat import settings_page

    page, _ = _page_with_status(
        make_page, "douyin",
        douyin_status={"installed": True, "running": False, "owned": False,
                       "version": "2.4.1", "error": "", "hint": ""},
        secrets={settings_page.DOUYIN_LIVE_KEY: "x"},
        monkeypatch=monkeypatch)
    assert _wait_until(lambda: page.danmaku_account_badge.text() == "服务未运行")
    page.close()

    page, _ = _page_with_status(
        make_page, "douyin",
        douyin_status={"installed": True, "running": True, "owned": False,
                       "version": "2.4.1", "error": "", "hint": ""},
        secrets={},
        monkeypatch=monkeypatch)
    assert _wait_until(lambda: page.danmaku_account_badge.text() == "已安装未登录")
    page.close()

    page, _ = _page_with_status(
        make_page, "douyin",
        douyin_status={"installed": True, "running": True, "owned": False,
                       "version": "2.4.1", "error": "", "hint": ""},
        secrets={"voice_chat/douyin_account_id": "OPENID_1234567890"},
        monkeypatch=monkeypatch)
    assert _wait_until(lambda: page.danmaku_account_badge.text() == "已就绪")
    assert "OpenID" in page.danmaku_account_meta.text()
    assert "OPENID_12" in page.danmaku_account_meta.text()
    assert page.danmaku_change_btn.isVisible()
    assert page.danmaku_logout_btn.isVisible()
    page.close()


def test_account_busy_shows_logging_in_badge(make_page, monkeypatch):
    page, _ = _page_with_status(
        make_page, "bili",
        bili_status={"installed": True, "logged_in": False, "uid": "", "uname": "",
                     "version": "", "cli": "", "error": "", "hint": ""},
        monkeypatch=monkeypatch)
    page._account_busy = True
    page._refresh_account_area(query=False)
    assert page.danmaku_account_badge.text() == "登录中"
    assert not page.danmaku_scan_btn.isEnabled()
    page.close()


def test_logout_requires_confirmation_and_bili_copy_is_pet_only(make_page, monkeypatch):
    from pet.voice_chat import settings_page
    from PySide6.QtWidgets import QMessageBox

    page, _ = _page_with_status(
        make_page, "bili",
        bili_status={"installed": True, "logged_in": True, "uid": "42",
                     "uname": "小电视", "version": "", "cli": "", "error": "", "hint": ""},
        secrets={settings_page.DANMAKU_COOKIE_REF: "SESSDATA=S"},
        monkeypatch=monkeypatch)
    assert _wait_until(lambda: page.danmaku_account_badge.text() == "已就绪")
    calls: list[int] = []
    monkeypatch.setattr(settings_page, "_logout_bili", lambda: calls.append(1))
    prompts: list[str] = []

    def fake_question(_p, _t, text, *a, **k):
        prompts.append(text)
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", fake_question)
    page.danmaku_logout_btn.click()
    assert calls == []
    assert prompts and "只清桌宠" in prompts[0]
    assert "提取台" not in prompts[0]
    page.close()

    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    page.danmaku_logout_btn.click()
    assert calls == [1]
    assert "已退出B站账号" in page.danmaku_status_label.text()
    page.close()


def test_change_account_confirms_then_logs_out_and_scans(make_page, monkeypatch):
    from pet.voice_chat import settings_page
    from PySide6.QtWidgets import QMessageBox

    page, _ = _page_with_status(
        make_page, "douyin",
        douyin_status={"installed": True, "running": True, "owned": False,
                       "version": "", "error": "", "hint": ""},
        secrets={"voice_chat/douyin_account_id": "OPENID_1"},
        monkeypatch=monkeypatch)
    assert _wait_until(lambda: page.danmaku_account_badge.text() == "已就绪")
    calls: list[str] = []
    monkeypatch.setattr(settings_page, "_logout_douyin", lambda: calls.append("logout"))
    monkeypatch.setattr(page, "_on_scan_login", lambda: calls.append("scan"))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    page.danmaku_change_btn.click()
    assert calls == []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    page.danmaku_change_btn.click()
    assert calls == ["logout", "scan"]
    page.close()


# ---------------------------------------------------------------- 一键安装区


def test_install_flow_progress_done_and_disables_buttons(make_page, monkeypatch):
    import threading
    from pet.voice_chat import settings_page

    page, _ = _page_with_status(
        make_page, "bili",
        bili_status={"installed": False, "logged_in": False, "uid": "", "uname": "",
                     "version": "", "cli": "", "error": "", "hint": ""},
        monkeypatch=monkeypatch)
    gate = threading.Event()
    seen = {"called": False}

    def fake_install(progress=None):
        seen["called"] = True
        progress("downloading", 1024, 4096)
        gate.wait(2.0)
        progress("installing", 4096, 4096)
        return {"state": "done", "version": "1.0.4", "downloaded_bytes": 4096,
                "total_bytes": 4096, "error": "", "hint": "ok"}

    monkeypatch.setattr(settings_page, "_install_bit", fake_install)
    page.danmaku_install_btn.click()
    _wait_until(lambda: page.danmaku_install_status.text().startswith("正在下载"))
    assert "正在下载" in page.danmaku_install_status.text()
    assert not page.danmaku_install_btn.isEnabled()
    assert page.rows["voice_chat_danmaku_install"].isVisible()
    gate.set()
    _wait_until(lambda: "安装完成" in page.danmaku_install_status.text())
    assert seen["called"] is True
    assert "安装完成" in page.danmaku_install_status.text()
    assert page.danmaku_install_progress.value() == 100
    page.close()


def test_install_error_shows_reason_and_retry(make_page, monkeypatch):
    from pet.voice_chat import settings_page

    page, _ = _page_with_status(
        make_page, "douyin",
        douyin_status={"installed": False, "running": False, "owned": False,
                       "version": "", "error": "", "hint": ""},
        monkeypatch=monkeypatch)

    def fake_install(progress=None):
        return {"state": "error", "version": "2.4.1", "error": "网络超时",
                "hint": "检查网络后重试"}

    monkeypatch.setattr(settings_page, "_install_douyinlive", fake_install)
    page.danmaku_install_btn.click()
    _wait_until(lambda: "安装失败" in page.danmaku_install_status.text())
    assert "网络超时" in page.danmaku_install_status.text()
    assert page.danmaku_install_btn.text() == "重试安装"
    assert page.danmaku_install_btn.isEnabled()
    page.close()


def test_install_progress_text_four_phases():
    from pet.voice_chat import settings_page

    downloading = settings_page.install_progress_text(
        {"state": "downloading", "version": "1.0.4",
         "downloaded_bytes": 1024 * 1024, "total_bytes": 2 * 1024 * 1024})
    assert "正在下载" in downloading and "MB" in downloading
    assert settings_page.install_progress_text(
        {"state": "installing", "version": "1.0.4"}) == "正在校验并安装 v1.0.4…"
    assert settings_page.install_progress_text(
        {"state": "done", "version": "1.0.4"}) == "安装完成 v1.0.4"
    assert "安装失败：网络超时" == settings_page.install_progress_text(
        {"state": "error", "error": "网络超时"})


# ---------------------------------------------------------------- 新增回归：密钥 / 朗读 / 后台状态

def test_legacy_llm_key_ui_removed_and_not_written(make_page, monkeypatch):
    """旧模型 API Key 行已移除（由「模型与 API · 对话模型」当前服务商密钥取代）。"""
    from pet.voice_chat import settings_page

    saved: dict[str, str] = {}
    monkeypatch.setattr(
        settings_page.tts_secrets, "set",
        lambda ref, value: saved.__setitem__(ref, value) or True)
    page, cfg = make_page()
    try:
        assert "voice_chat_llm_api_key" not in page.rows
        assert not hasattr(page, "llm_key_edit")
        assert not hasattr(page, "llm_secret_edit")
        page.apply_to_config()
        assert settings_page.LLM_KEY_REF not in saved
        assert "voice_chat_llm_api_key" not in cfg.data
    finally:
        page.close()


def test_danmaku_speak_row_roundtrip_and_visibility(make_page):
    page, cfg = make_page({
        "voice_chat_danmaku_enabled": True,
        "voice_chat_danmaku_platform": "bili",
        "voice_chat_danmaku_speak": False,
    })
    try:
        QApplication.processEvents()
        row = page.rows["voice_chat_danmaku_speak"]
        assert row.isVisible()
        assert page.danmaku_speak_check.isChecked() is False
        page.danmaku_speak_check.setChecked(True)
        page.apply_to_config()
        assert cfg.data["voice_chat_danmaku_speak"] is True
        page.danmaku_enabled_check.setChecked(False)
        QApplication.processEvents()
        assert not row.isVisible()
        page.danmaku_enabled_check.setChecked(True)
        page.danmaku_platform_select.setCurrentData("off")
        QApplication.processEvents()
        assert not row.isVisible()
        page.refresh_from_config()
        assert page.danmaku_speak_check.isChecked() is True
    finally:
        page.close()


def test_danmaku_speak_defaults_to_on(make_page):
    page, _ = make_page()
    assert page.danmaku_speak_check.isChecked() is True
    page.close()


def test_apply_split_model_and_behavior_keys(make_page):
    """保存拆分：行为键与模型键各归各的入口；apply_to_config 仍兼容两者都写。"""
    page, cfg = make_page()
    page.enabled_check.setChecked(True)
    page.asr_url_edit.setText("http://127.0.0.1:8001")
    page.apply_behavior_to_config()
    assert cfg.data["voice_chat_enabled"] is True
    assert "voice_chat_asr_url" not in cfg.data

    page, cfg2 = make_page()
    page.asr_url_edit.setText("http://127.0.0.1:8001")
    page.apply_model_to_config()
    assert cfg2.data["voice_chat_asr_url"] == "http://127.0.0.1:8001"
    assert "voice_chat_enabled" not in cfg2.data
    page.close()


def test_account_status_query_runs_off_gui_thread_and_uses_cache(make_page, monkeypatch):
    import threading
    from pet.voice_chat import settings_page

    calls: list[int] = []
    on_main_thread: list[bool] = []

    def fake_query():
        calls.append(1)
        on_main_thread.append(threading.current_thread() is threading.main_thread())
        return {"installed": True, "logged_in": False, "uid": "", "uname": "",
                "version": "1.0.4", "cli": "", "error": "", "hint": ""}

    monkeypatch.setattr(settings_page, "_query_bili_status", fake_query)
    page, _ = make_page({"voice_chat_danmaku_platform": "bili"})
    try:
        assert _wait_until(lambda: page.danmaku_account_badge.text() == "已安装未登录")
        assert on_main_thread and on_main_thread[0] is False
        count = len(calls)
        page.tts_backend_select.setCurrentData("gpt_sovits")
        QApplication.processEvents()
        assert len(calls) == count, "TTS/ASR 切换不应重复查询账号状态"
    finally:
        page.close()


def test_change_account_bili_requests_no_reuse(make_page, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from pet.voice_chat import settings_page

    store = {settings_page.DANMAKU_COOKIE_REF: "SESSDATA=S"}
    monkeypatch.setattr(settings_page.tts_secrets, "get", lambda ref: store.get(ref, ""))
    monkeypatch.setattr(settings_page.tts_secrets, "clear", lambda ref: store.pop(ref, None))
    page, _ = make_page({"voice_chat_danmaku_platform": "bili"})
    try:
        assert _wait_until(lambda: page.danmaku_account_badge.text() == "已就绪")
        seen: list[bool] = []
        monkeypatch.setattr(page, "_on_scan_login",
                            lambda: seen.append(page._force_relogin))
        monkeypatch.setattr(QMessageBox, "question",
                            lambda *a, **k: QMessageBox.StandardButton.Yes)
        page.danmaku_change_btn.click()
        assert seen == [True]
        assert settings_page.DANMAKU_COOKIE_REF not in store
    finally:
        page.close()


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    QApplication.processEvents()
    return bool(predicate())
