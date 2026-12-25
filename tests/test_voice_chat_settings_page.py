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
    assert page.asr_service_dir_edit.text() == ""
    assert page.asr_autostart_check.isChecked() is True
    assert page.asr_model_dir_edit.text() == ""
    assert page.asr_device_select.currentData() == "auto"
    assert page.tts_language_select.currentData() == "zh"
    assert page.tts_url_edit.text() == "http://127.0.0.1:9880"
    assert page.secret_edit.text() == ""
    assert page.secret_edit.echoMode() == page.secret_edit.EchoMode.Password
    assert cfg.writes == [], "构造期不写配置"


def test_doubao_key_row_uses_the_short_row_key(make_page):
    """行键与钥匙串条目同名：voice_chat_doubao_key（旧的 ..._api_key 已退役）。"""
    page, _ = make_page()
    assert "voice_chat_doubao_key" in page.rows
    assert "voice_chat_doubao_api_key" not in page.rows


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

    page.apply_asr_to_config()
    page.apply_tts_to_config()
    page.apply_behavior_to_config()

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

    page.apply_tts_to_config()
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
    page.apply_tts_to_config()

    assert saved == {settings_page.DOUBAO_KEY_REF: "sk-plain-text"}
    assert settings_page.DOUBAO_KEY_REF not in cfg.data
    assert "sk-plain-text" not in str(cfg.data)
    assert "voice_chat_doubao_key" not in cfg.data
    assert page.secret_edit.text() == "", "保存后输入框清空"


def test_blank_secret_does_not_touch_saved_value(make_page, monkeypatch):
    from pet.voice_chat import settings_page

    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        settings_page.tts_secrets, "set", lambda ref, value: calls.append((ref, value)) or True
    )
    page, _ = make_page()

    page.secret_edit.clear()
    page.apply_tts_to_config()

    assert calls == [], "留空 = 不改动已保存的凭据"


def test_secret_row_reports_saved_state(make_page, monkeypatch):
    from pet.voice_chat import settings_page

    monkeypatch.setattr(settings_page.tts_secrets, "get", lambda ref: "sk-saved")
    monkeypatch.setattr(settings_page.tts_secrets, "persisted", lambda ref: True)
    page, _ = make_page()

    assert page.secret_edit.text() == "", "已保存的密钥不回显"
    assert "已保存" in page.secret_state_label.text()
    assert "已保存" not in page.rows["voice_chat_doubao_key"].hint_label.text()


def test_secret_clear_button_clears_keychain(make_page, monkeypatch):
    from pet.voice_chat import settings_page

    cleared: list[str] = []
    monkeypatch.setattr(settings_page.tts_secrets, "clear", lambda ref: cleared.append(ref))
    page, _ = make_page()

    page.secret_clear_btn.click()

    assert cleared == [settings_page.DOUBAO_KEY_REF]
    assert "未设置" in page.secret_state_label.text()
    assert "未设置" not in page.rows["voice_chat_doubao_key"].hint_label.text()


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
        "voice_chat_tts_model_gpt", "voice_chat_doubao_key",
        "voice_chat_hw_recommend",
    ):
        assert id(page.rows[key]) not in behavior_ids, key
    for key in (
        "voice_chat_enabled", "pet_volume", "voice_chat_input_device",
        "voice_chat_endpoint_short_ms",
    ):
        assert id(page.rows[key]) in behavior_ids, key
    from PySide6.QtWidgets import QLabel

    titles = [w.text() for w in behavior if isinstance(w, QLabel)
              and w.objectName() == "sectionTitle"]
    assert "语音识别" not in titles and "语音合成" not in titles
    assert "基础设置" in titles and "断句与灵敏度" in titles
    # 场景设定收口到「AI 与对话 → 场景」：本页只留语音风格，不再有「提示词」小节
    assert "语音风格" in titles and "提示词" not in titles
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
    assert not page.rows["voice_chat_doubao_key"].isVisible()
    page.asr_backend_select.setCurrentData("doubao_cloud")
    QApplication.processEvents()
    assert not page.rows["voice_chat_asr_service_dir"].isVisible()
    assert page.rows["voice_chat_doubao_key"].isVisible()


def test_secret_row_only_when_a_cloud_backend_is_selected(make_page):
    page, _ = make_page()
    assert page.rows["voice_chat_doubao_key"].isVisible()

    page.asr_backend_select.setCurrentData("whisper")
    page.tts_backend_select.setCurrentData("gpt_sovits")
    QApplication.processEvents()
    assert not page.rows["voice_chat_doubao_key"].isVisible(), "全本地时不需要云密钥"

    page.asr_backend_select.setCurrentData("doubao_cloud")
    QApplication.processEvents()
    assert page.rows["voice_chat_doubao_key"].isVisible()


def test_persona_row_removed_from_voice_chat_page(make_page):
    """人设提示词只留「AI 与对话 · 人设」入口：本页不再有重复行，也不写 chat 段。"""
    page, cfg = make_page({"chat": {"default_system_prompt": "你是傲娇的猫娘小咪"}})
    assert "voice_chat_persona" not in page.rows
    assert not hasattr(page, "persona_edit")
    page.apply_to_config()
    assert cfg.data["chat"]["default_system_prompt"] == "你是傲娇的猫娘小咪"


def _combo_codes(select):
    return [select.itemData(i) for i in range(select.count())]


def test_asr_language_options_follow_backend_and_hint(make_page):
    page, cfg = make_page()
    assert _combo_codes(page.asr_language_select) == ["zh", "en"]
    hint = page.rows["voice_chat_asr_language"].hint_label.text()
    assert hint == "支持中文、英语。"

    page.asr_backend_select.setCurrentData("qwen3")
    QApplication.processEvents()
    qwen_codes = _combo_codes(page.asr_language_select)
    assert qwen_codes == ["zh", "en", "ja"]
    assert "中文、英语、日语" in page.rows["voice_chat_asr_language"].hint_label.text()
    page.asr_language_select.setCurrentData("ja")
    page.apply_asr_to_config()
    assert cfg.data["voice_chat_asr_language"] == "ja"

    page.asr_backend_select.setCurrentData("doubao_cloud")
    QApplication.processEvents()
    assert _combo_codes(page.asr_language_select) == ["zh", "en"]
    assert page.asr_language_select.currentData() == "zh", "ja 不在云端实时列表 → 回落默认"

    page.asr_backend_select.setCurrentData("whisper")
    QApplication.processEvents()
    assert _combo_codes(page.asr_language_select) == ["zh", "en", "ja"]
    assert "中文、英语、日语" in page.rows["voice_chat_asr_language"].hint_label.text()


def test_tts_language_options_are_complete_and_follow_backend(make_page):
    page, cfg = make_page()
    cloud_codes = _combo_codes(page.tts_language_select)
    assert cloud_codes == ["zh", "en", "ja"]
    assert page.rows["voice_chat_tts_language"].hint_label.text() == "支持中文、英语、日语。"
    page.tts_language_select.setCurrentData("ja")
    page.apply_tts_to_config()
    assert cfg.data["voice_chat_tts_language"] == "ja"

    page.tts_backend_select.setCurrentData("gpt_sovits")
    QApplication.processEvents()
    local_codes = _combo_codes(page.tts_language_select)
    assert local_codes == ["zh", "en", "ja"]
    assert "GPT-SoVITS" in page.rows["voice_chat_tts_language"].hint_label.text()
    assert page.tts_language_select.currentData() == "ja"
    page.tts_language_select.setCurrentData("ja")
    page.apply_tts_to_config()
    assert cfg.data["voice_chat_tts_language"] == "ja"


def test_saved_legacy_dialect_code_falls_back_to_chinese(make_page):
    page, cfg = make_page({"voice_chat_tts_language": "zh-cn-x-beijing"})
    assert page.tts_language_select.currentData() == "zh"
    assert page.tts_language_select.currentText() == "中文"
    page.apply_tts_to_config()
    assert cfg.data["voice_chat_tts_language"] == "zh"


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
        assert "voice_chat/llm_key" not in saved
        assert "voice_chat_llm_api_key" not in cfg.data
    finally:
        page.close()


def test_apply_split_model_and_behavior_keys(make_page):
    """保存拆分：行为 / 识别 / 合成各归各的入口；apply_to_config 只写行为键。"""
    page, cfg = make_page()
    page.enabled_check.setChecked(True)
    page.asr_url_edit.setText("http://127.0.0.1:8001")
    page.tts_voice_edit.setText("voice-x")
    page.apply_behavior_to_config()
    assert cfg.data["voice_chat_enabled"] is True
    assert "voice_chat_asr_url" not in cfg.data
    assert "voice_chat_tts_voice" not in cfg.data

    page, cfg2 = make_page()
    page.asr_url_edit.setText("http://127.0.0.1:8001")
    page.apply_asr_to_config()
    assert cfg2.data["voice_chat_asr_url"] == "http://127.0.0.1:8001"
    assert "voice_chat_enabled" not in cfg2.data
    assert "voice_chat_tts_voice" not in cfg2.data

    page, cfg3 = make_page()
    page.tts_voice_edit.setText("voice-x")
    page.apply_tts_to_config()
    assert cfg3.data["voice_chat_tts_voice"] == "voice-x"
    assert "voice_chat_asr_url" not in cfg3.data
    assert "voice_chat_enabled" not in cfg3.data

    page, cfg4 = make_page()
    page.asr_url_edit.setText("http://127.0.0.1:8001")
    page.tts_voice_edit.setText("voice-x")
    page.apply_to_config()
    assert "voice_chat_asr_url" not in cfg4.data, "apply_to_config 不再写识别键"
    assert "voice_chat_tts_voice" not in cfg4.data, "apply_to_config 不再写合成键"
    page.close()


def test_voice_scene_prompt_row_removed_and_style_prompt_stays_editable(make_page):
    """场景设定收口到「AI 与对话 → 场景」场景卡：本页不再有场景提示词入口，只留口语风格。"""
    from realtime_voice_chat.service import VOICE_STYLE_SUFFIX

    page, cfg = make_page()
    assert "voice_chat_scene_prompt" not in page.rows
    assert not hasattr(page, "scene_prompt_edit")
    assert "voice_chat_style_prompt" in page.rows
    assert page.style_prompt_edit.toPlainText().strip() == VOICE_STYLE_SUFFIX.strip()
    # 未改动直接保存：归一成空串（继续用内置默认）；不再写旧的场景提示词键
    page.apply_behavior_to_config()
    assert cfg.data["voice_chat_style_prompt"] == ""
    assert "voice_chat_scene_prompt" not in [key for key, _ in cfg.writes]

    page.style_prompt_edit.setPlainText("说话简短一点。")
    page.apply_behavior_to_config()
    assert cfg.data["voice_chat_style_prompt"] == "说话简短一点。"

    # 回读：用户编辑后的文本原样回到编辑框
    page2, _ = make_page({"voice_chat_style_prompt": "自定义风格"})
    assert page2.style_prompt_edit.toPlainText() == "自定义风格"
    page.close()
    page2.close()
