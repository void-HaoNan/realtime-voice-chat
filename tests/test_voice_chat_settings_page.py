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
        "voice_chat_tts_model_gpt",
        "voice_chat_tts_model_sovits",
        "voice_chat_tts_ref_audio",
        "voice_chat_tts_ref_text",
    ):
        assert page.rows[key].isVisible(), f"{key} 在本地后端下必须可见"
    assert not page.rows["voice_chat_tts_voice"].isVisible()

    page.tts_backend_select.setCurrentData("doubao_cloud")
    QApplication.processEvents()
    for key in (
        "voice_chat_tts_url",
        "voice_chat_tts_model_gpt",
        "voice_chat_tts_model_sovits",
        "voice_chat_tts_ref_audio",
        "voice_chat_tts_ref_text",
    ):
        assert not page.rows[key].isVisible(), f"{key} 在云后端下必须收起"
    assert page.rows["voice_chat_tts_voice"].isVisible()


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


def test_persona_row_roundtrip(make_page):
    """人设入口：语音域可编辑 default_system_prompt（与 AI 对话共用单一真源）。"""
    page, cfg = make_page({"chat": {"default_system_prompt": "你是傲娇的猫娘小咪"}})
    assert page.persona_edit.toPlainText() == "你是傲娇的猫娘小咪"
    page.persona_edit.setPlainText("你是温柔的小鲸")
    page.apply_to_config()
    assert cfg.data["chat"]["default_system_prompt"] == "你是温柔的小鲸"
    page.refresh_from_config()
    assert page.persona_edit.toPlainText() == "你是温柔的小鲸"


# ---------------------------------------------------------------- 直播弹幕


def test_danmaku_rows_construct_with_defaults(make_page):
    page, cfg = make_page()

    assert page.danmaku_enabled_check.isChecked() is False
    assert page.danmaku_platform_select.currentData() == "off"
    assert [
        page.danmaku_platform_select.itemData(i)
        for i in range(page.danmaku_platform_select.count())
    ] == ["off", "bili", "douyin"]
    assert page.danmaku_room_id_edit.text() == ""
    assert page.danmaku_batch_ms_spin.value() == 2000
    assert page.danmaku_cooldown_ms_spin.value() == 3000
    assert (page.danmaku_batch_ms_spin.minimum(), page.danmaku_batch_ms_spin.maximum()) == (0, 60000)
    assert (page.danmaku_cooldown_ms_spin.minimum(), page.danmaku_cooldown_ms_spin.maximum()) == (0, 600000)
    assert page.danmaku_cookie_edit.echoMode() == page.danmaku_cookie_edit.EchoMode.Password
    for key in (
        "voice_chat_danmaku_enabled",
        "voice_chat_danmaku_platform",
        "voice_chat_danmaku_room_id",
        "voice_chat_danmaku_batch_window_ms",
        "voice_chat_danmaku_cooldown_ms",
        "voice_chat_danmaku_cookie",
    ):
        assert key in page.rows, key
    assert cfg.writes == [], "构造期不写配置"


def test_danmaku_rows_roundtrip(make_page):
    stored = {
        "voice_chat_danmaku_enabled": True,
        "voice_chat_danmaku_platform": "bili",
        "voice_chat_danmaku_room_id": "12345",
        "voice_chat_danmaku_batch_window_ms": 1500,
        "voice_chat_danmaku_cooldown_ms": 5000,
    }
    page, cfg = make_page(stored)

    assert page.danmaku_enabled_check.isChecked() is True
    assert page.danmaku_platform_select.currentData() == "bili"
    assert page.danmaku_room_id_edit.text() == "12345"
    assert page.danmaku_batch_ms_spin.value() == 1500
    assert page.danmaku_cooldown_ms_spin.value() == 5000

    page.danmaku_enabled_check.setChecked(False)
    page.danmaku_platform_select.setCurrentData("off")
    page.danmaku_room_id_edit.setText("  ")
    page.danmaku_batch_ms_spin.setValue(2500)
    page.danmaku_cooldown_ms_spin.setValue(4000)
    page.apply_to_config()
    assert cfg.data["voice_chat_danmaku_enabled"] is False
    assert cfg.data["voice_chat_danmaku_platform"] == "off"
    assert cfg.data["voice_chat_danmaku_room_id"] == ""
    assert cfg.data["voice_chat_danmaku_batch_window_ms"] == 2500
    assert cfg.data["voice_chat_danmaku_cooldown_ms"] == 4000

    page.refresh_from_config()
    assert page.danmaku_batch_ms_spin.value() == 2500
    assert page.danmaku_cooldown_ms_spin.value() == 4000


def test_danmaku_dependent_rows_hidden_when_platform_off(make_page):
    page, _ = make_page({"voice_chat_danmaku_platform": "bili"})
    dependent = (
        "voice_chat_danmaku_room_id",
        "voice_chat_danmaku_batch_window_ms",
        "voice_chat_danmaku_cooldown_ms",
        "voice_chat_danmaku_cookie",
    )
    for key in dependent:
        assert page.rows[key].isVisible(), f"{key} 在非 off 平台下必须可见"

    page.danmaku_platform_select.setCurrentData("off")
    QApplication.processEvents()
    for key in dependent:
        assert not page.rows[key].isVisible(), f"{key} 在平台 off 下必须收起"
    assert page.rows["voice_chat_danmaku_enabled"].isVisible()
    assert page.rows["voice_chat_danmaku_platform"].isVisible()

    page.danmaku_platform_select.setCurrentData("douyin")
    QApplication.processEvents()
    assert page.rows["voice_chat_danmaku_room_id"].isVisible()


def test_danmaku_cookie_goes_to_keychain_not_config(make_page, monkeypatch):
    from pet.voice_chat import settings_page

    saved: dict[str, str] = {}
    monkeypatch.setattr(
        settings_page.tts_secrets, "set",
        lambda ref, value: saved.__setitem__(ref, value) or True,
    )
    page, cfg = make_page({"voice_chat_danmaku_platform": "bili"})

    page.danmaku_cookie_edit.setText("SESSDATA=abc")
    page.apply_to_config()

    assert saved == {settings_page.DANMAKU_COOKIE_REF: "SESSDATA=abc"}
    assert settings_page.DANMAKU_COOKIE_REF not in cfg.data
    assert "voice_chat_danmaku_cookie" not in cfg.data
    assert "SESSDATA=abc" not in str(cfg.data)
    assert page.danmaku_cookie_edit.text() == "", "保存后输入框清空"


def test_danmaku_cookie_row_reports_state_and_clear(make_page, monkeypatch):
    from pet.voice_chat import settings_page

    stored = {settings_page.DANMAKU_COOKIE_REF: "SESSDATA=abc"}
    monkeypatch.setattr(settings_page.tts_secrets, "get", lambda ref: stored.get(ref, ""))
    monkeypatch.setattr(
        settings_page.tts_secrets, "persisted",
        lambda ref: ref in stored,
    )
    page, _ = make_page()

    row = page.rows["voice_chat_danmaku_cookie"]
    assert page.danmaku_cookie_edit.text() == "", "已保存的 cookie 不回显"
    assert "已保存" in row.hint_label.text()

    cleared: list[str] = []
    monkeypatch.setattr(
        settings_page.tts_secrets, "clear",
        lambda ref: cleared.append(ref) or stored.pop(ref, None),
    )
    page.danmaku_cookie_clear_btn.click()
    assert cleared == [settings_page.DANMAKU_COOKIE_REF]
    assert "还没设置" in row.hint_label.text()


def test_clear_context_button_clears_saved_history_and_is_ui_only(
        make_page, tmp_path):
    from realtime_voice_chat import context
    from pet.voice_chat import settings_page

    history_path = tmp_path / context.CONTEXT_FILE_NAME
    context.write_history(history_path, [
        {"role": "user", "content": "旧问"},
        {"role": "assistant", "content": "旧答。"},
    ])
    page, cfg = make_page()
    cfg.dir = tmp_path

    assert settings_page.VOICE_CONTEXT_CLEAR_ROW_KEY in page.rows
    page.clear_context_btn.click()

    assert not history_path.exists()
    assert context.load_history(history_path, max_turns=12, max_chars=2000) == []
    assert page.clear_context_status.text()
    page.apply_to_config()
    assert settings_page.VOICE_CONTEXT_CLEAR_ROW_KEY not in cfg.data
    assert settings_page.VOICE_CONTEXT_CLEAR_ROW_KEY not in [k for k, _ in cfg.writes]
