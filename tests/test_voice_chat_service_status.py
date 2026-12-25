# -*- coding: utf-8 -*-
"""「语音对话」域页顶：本地合成服务状态行（蓝图 §3.85）。

设置进程是**只读观察者**：状态来自 ① 主进程写的状态文件
``voice-tts-service.json``（state/pid/owned/url/reason/updated_at），② live TCP
probe。判 running/stopped **以 probe 为准**；starting/failed/owned 标记只能从文件取。
本文件锁三件事：

1. 六条文案的映射（含 probe 优先、文件损坏降级）；
2. 状态文件缺失/损坏不崩；
3. 2s 定时器随可见性启停，probe 结果从后台线程回到界面。

测试口径：文件用 ``tmp_path``，probe 一律打桩（不碰真实网络）；Qt 走 offscreen。
"""

from __future__ import annotations

import json
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from PySide6.QtWidgets import QApplication, QWidget

from pet import settings_model_api
from pet import settings_voice_chat_domain as domain_mod

PREFIX = "本地合成服务："
RUNNING_OWNED = "运行中（桌宠管理）"
RUNNING_EXTERNAL = "运行中（外部启动）"
STARTING = "启动中…（模型加载约 15 秒）"
STOPPED = "已停止（开启语音对话时自动启动）"
NO_DIR = "还没填 GPT-SoVITS 安装目录"

#: autouse 夹具把模块级 ``probe_service`` 打成「端口不通」；真实实现留个引用给
#: 探测本身的用例（只打桩 socket，不碰真实网络）。
REAL_PROBE = domain_mod.probe_service

SERVICE_DIR = r"D:\GPT-SoVITS-v5"


class StubConfig:
    """只读配置桩：任何 ``set`` 都是违规（状态行不许写回任何配置键）。"""

    def __init__(self, data=None):
        self.data = dict(data or {})
        self.reads: list[str] = []

    def get(self, key, default=None):
        self.reads.append(key)
        return self.data.get(key, default)

    def set(self, key, value):  # pragma: no cover - 一旦被调用即失败
        raise AssertionError(f"状态行不允许写配置：{key}={value!r}")


def voice_chat_config(**overrides) -> StubConfig:
    data = {
        "voice_chat_tts_url": "http://127.0.0.1:9880",
        "voice_chat_tts_service_dir": SERVICE_DIR,
    }
    data.update(overrides)
    return StubConfig(data)


@pytest.fixture(scope="module", autouse=True)
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


@pytest.fixture(autouse=True)
def _instant_probe(monkeypatch):
    """默认：端口不通（与行为无关的用例也不会摸真实网络）。"""
    monkeypatch.setattr(domain_mod, "probe_service", lambda url: False)


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    """宽预算事件泵：worker 线程结果经队列信号回来，CI 慢机也够。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    QApplication.processEvents()
    return predicate()


def _write_state(path, **payload):
    state = {
        "state": "stopped",
        "pid": None,
        "owned": False,
        "url": "http://127.0.0.1:9880",
        "reason": "",
        "updated_at": "2026-12-17 10:00:00",
    }
    state.update(payload)
    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    return path


# ---------------------------------------------------------------- 六条文案


def test_running_owned_by_pet():
    text, hint = domain_mod.status_text(True, {"state": "running", "owned": True}, SERVICE_DIR)
    assert text == PREFIX + RUNNING_OWNED
    assert "桌宠" in hint


def test_running_started_outside():
    text, hint = domain_mod.status_text(True, {"state": "running", "owned": False}, SERVICE_DIR)
    assert text == PREFIX + RUNNING_EXTERNAL
    assert hint


def test_starting_with_model_load_hint():
    text, hint = domain_mod.status_text(False, {"state": "starting", "owned": True}, SERVICE_DIR)
    assert text == PREFIX + STARTING
    assert "15" in text


def test_stopped_when_autostart_possible():
    text, _hint = domain_mod.status_text(False, {"state": "stopped"}, SERVICE_DIR)
    assert text == PREFIX + STOPPED


def test_failed_carries_reason():
    text, _hint = domain_mod.status_text(
        False, {"state": "failed", "reason": "服务目录不存在：D:\\GPT-SoVITS-v5"}, SERVICE_DIR)
    assert text == PREFIX + "启动失败：服务目录不存在：D:\\GPT-SoVITS-v5"


def test_failed_without_reason_still_readable():
    text, _hint = domain_mod.status_text(False, {"state": "failed", "reason": ""}, SERVICE_DIR)
    assert text == PREFIX + "启动失败：未知原因"


def test_unconfigured_service_dir():
    text, hint = domain_mod.status_text(False, {"state": "stopped"}, "")
    assert text == PREFIX + NO_DIR
    assert "服务目录" in hint


# ---------------------------------------------------------------- probe 优先 / 文件降级


def test_probe_beats_stale_failed_marker():
    """文件说 failed，但端口在听 → 以 probe 为准：运行中（外部启动）。"""
    text, _hint = domain_mod.status_text(
        True, {"state": "failed", "reason": "last run died", "owned": True}, SERVICE_DIR)
    assert text == PREFIX + RUNNING_EXTERNAL


def test_probe_beats_stale_running_marker():
    """文件说 running，但端口没人听 → 以 probe 为准：已停止。"""
    text, _hint = domain_mod.status_text(False, {"state": "running", "owned": True}, SERVICE_DIR)
    assert text == PREFIX + STOPPED


def test_failed_marker_beats_unconfigured_dir():
    """没有服务目录，但文件报了启动失败的原因 → 先说失败原因（可行动）。"""
    text, _hint = domain_mod.status_text(False, {"state": "failed", "reason": "端口被占用"}, "")
    assert text == PREFIX + "启动失败：端口被占用"


def test_without_probe_result_file_is_the_only_truth():
    """首帧（probe 还没回来）按文件回报，不闪「已停止」。"""
    assert domain_mod.status_text(None, {"state": "starting"}, SERVICE_DIR)[0] == PREFIX + STARTING
    assert domain_mod.status_text(None, {"state": "failed", "reason": "x"}, SERVICE_DIR)[0] == (
        PREFIX + "启动失败：x")
    assert domain_mod.status_text(None, {"state": "running", "owned": True}, SERVICE_DIR)[0] == (
        PREFIX + RUNNING_OWNED)
    assert domain_mod.status_text(None, {}, SERVICE_DIR)[0] == PREFIX + STOPPED
    assert domain_mod.status_text(None, {}, "")[0] == PREFIX + NO_DIR


def test_read_state_file_missing_is_empty(tmp_path):
    assert domain_mod.read_state_file(tmp_path / "voice-tts-service.json") == {}


def test_read_state_file_corrupt_json_degrades(tmp_path):
    path = tmp_path / "voice-tts-service.json"
    path.write_text("{not json", encoding="utf-8")
    assert domain_mod.read_state_file(path) == {}
    # 降级后照常出文案：不崩、不抛
    assert domain_mod.status_text(False, domain_mod.read_state_file(path), SERVICE_DIR)[0] == (
        PREFIX + STOPPED)


def test_read_state_file_non_dict_degrades(tmp_path):
    path = tmp_path / "voice-tts-service.json"
    path.write_text('["running"]', encoding="utf-8")
    assert domain_mod.read_state_file(path) == {}


def test_read_state_file_unknown_state_degrades(tmp_path):
    path = _write_state(tmp_path / "voice-tts-service.json", state="booting")
    assert domain_mod.read_state_file(path) == {}
    path = _write_state(tmp_path / "voice-tts-service.json", state="running", owned=True)
    assert domain_mod.read_state_file(path)["state"] == "running"


# ---------------------------------------------------------------- probe 本身（无真实网络）


def test_probe_service_connects_with_short_timeout(monkeypatch):
    calls: list[tuple] = []

    class _Sock:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_create_connection(address, timeout=None):
        calls.append((address, timeout))
        return _Sock()

    monkeypatch.setattr(domain_mod.socket, "create_connection", fake_create_connection)
    assert REAL_PROBE("http://127.0.0.1:9880") is True
    assert calls == [(("127.0.0.1", 9880), domain_mod.PROBE_TIMEOUT_S)]
    # 协议头可以不带：裸 host:port 也认
    assert REAL_PROBE("127.0.0.1:9880") is True


def test_probe_service_closed_port_is_false(monkeypatch):
    def refuse(address, timeout=None):
        raise OSError("connection refused")

    monkeypatch.setattr(domain_mod.socket, "create_connection", refuse)
    assert REAL_PROBE("http://127.0.0.1:9880") is False


def test_probe_service_invalid_url_is_false(monkeypatch):
    def explode(*args, **kwargs):  # pragma: no cover - 非法 URL 不该造 socket
        raise AssertionError("非法地址不该发起连接")

    monkeypatch.setattr(domain_mod.socket, "create_connection", explode)
    assert REAL_PROBE("http://") is False
    assert REAL_PROBE("http://127.0.0.1:not-a-port") is False


def test_state_file_path_follows_config_dir(tmp_path):
    cfg = StubConfig()
    cfg.dir = tmp_path
    assert domain_mod.state_file_path(cfg) == tmp_path / "voice-tts-service.json"


# ---------------------------------------------------------------- 状态行控件


def _banner(tmp_path, config=None, *, state=None):
    cfg = config or voice_chat_config()
    path = tmp_path / "voice-tts-service.json"
    if state is not None:
        _write_state(path, **state)
    return domain_mod.ServiceStatusBanner(cfg, state_path=path)


def test_banner_timer_is_2s_and_follows_visibility(tmp_path):
    banner = _banner(tmp_path, state={"state": "stopped"})
    try:
        assert banner.refresh_timer.interval() == 2000
        assert not banner.refresh_timer.isActive(), "没显示时不许空转"
        banner.show()
        QApplication.processEvents()
        assert banner.refresh_timer.isActive(), "页面可见后开始每 2 秒刷新"
        banner.hide()
        QApplication.processEvents()
        assert not banner.refresh_timer.isActive(), "收起来后必须停表"
    finally:
        banner.close()


def test_banner_shows_file_state_then_probe_wins(tmp_path, monkeypatch):
    """首帧读文件（运行中·桌宠管理），probe 说端口不通 → 翻成已停止。"""
    monkeypatch.setattr(domain_mod, "probe_service",
                        lambda url: (time.sleep(0.05), False)[1])
    banner = _banner(tmp_path, state={"state": "running", "owned": True})
    try:
        banner.show()
        assert banner.status_label.text() == PREFIX + RUNNING_OWNED
        assert _wait_until(lambda: banner.status_label.text() == PREFIX + STOPPED)
    finally:
        banner.close()


def test_banner_probe_result_arrives_from_worker_thread(tmp_path, monkeypatch):
    monkeypatch.setattr(domain_mod, "probe_service", lambda url: True)
    banner = _banner(tmp_path, state={"state": "stopped", "owned": False})
    try:
        banner.show()
        assert _wait_until(lambda: banner.status_label.text() == PREFIX + RUNNING_EXTERNAL)
        assert banner.hint_label.text()
    finally:
        banner.close()


def test_banner_refresh_keeps_last_probe_result_during_flight(tmp_path, monkeypatch):
    """刷新换代时沿用上一次探测结论：外部服务在线时不会每 2 秒闪一次「已停止」。"""
    monkeypatch.setattr(domain_mod, "probe_service", lambda url: True)
    banner = _banner(tmp_path, state={"state": "stopped", "owned": False})
    try:
        banner.show()
        assert _wait_until(lambda: banner.status_label.text() == PREFIX + RUNNING_EXTERNAL)
        # 手动再刷新一次：probe 结果还没回来，文案必须保持「运行中（外部启动）」
        monkeypatch.setattr(domain_mod, "probe_service",
                            lambda url: (time.sleep(1.0), True)[1])
        banner.refresh()
        assert banner.status_label.text() == PREFIX + RUNNING_EXTERNAL
    finally:
        banner.close()


def test_hidden_banner_ignores_inflight_probe(tmp_path, monkeypatch):
    """隐藏后停表 + 作废在飞的探测结果（后台空转的证据）。"""
    monkeypatch.setattr(domain_mod, "probe_service",
                        lambda url: (time.sleep(0.2), True)[1])
    banner = _banner(tmp_path, state={"state": "stopped", "owned": False})
    try:
        banner.show()
        assert banner.status_label.text() == PREFIX + STOPPED
        banner.hide()
        QApplication.processEvents()
        assert not banner.refresh_timer.isActive()
        time.sleep(0.35)  # 让在飞探测落地
        QApplication.processEvents()
        assert banner.status_label.text() == PREFIX + STOPPED
    finally:
        banner.close()


def test_banner_is_read_only(tmp_path):
    """StubConfig.set 会抛：整段刷新链一个配置键都不许写（设置进程是只读观察者）。"""
    cfg = voice_chat_config()
    path = tmp_path / "voice-tts-service.json"
    _write_state(path, state="running", owned=True)
    banner = domain_mod.ServiceStatusBanner(cfg, state_path=path)
    try:
        banner.show()
        QApplication.processEvents()
        banner.refresh()
        QApplication.processEvents()
        assert "voice_chat_tts_url" in cfg.reads
        assert banner.status_label.text().startswith(PREFIX)
    finally:
        banner.close()


# ---------------------------------------------------------------- 域页装配（模型与 API）


class _FakeDialog(QWidget):
    def __init__(self, config):
        super().__init__()
        self.config = config
        self.voice_chat_page = None
        self.ai_page = None


def _claim_for(dialog):
    from pet.settings_widgets import SettingRow

    claimed = set()

    def claim(*keys):
        rows = []
        for key in keys:
            row = dialog.findChild(SettingRow, f"settingRow_{key}")
            if row is None and dialog.voice_chat_page is not None:
                row = dialog.voice_chat_page.findChild(SettingRow, f"settingRow_{key}")
            if row is not None and row not in claimed:
                claimed.add(row)
                rows.append(row)
        return rows

    return claim


def _patched_page(monkeypatch, config):
    from pet.voice_chat import settings_page as settings_page_mod

    monkeypatch.setattr(settings_page_mod, "input_devices", lambda: [])
    monkeypatch.setattr(settings_page_mod, "output_devices", lambda: [])
    monkeypatch.setattr(settings_page_mod.tts_secrets, "get", lambda ref: "")
    monkeypatch.setattr(settings_page_mod.tts_secrets, "persisted", lambda ref: False)
    return settings_page_mod.VoiceChatSettingsPage(config)


def _section_titled(domain, title):
    from PySide6.QtWidgets import QLabel
    from pet.settings_widgets import SettingsSection

    for section in domain.findChildren(SettingsSection):
        label = section.findChild(QLabel, "sectionTitle")
        if label is not None and label.text() == title:
            return section
    return None


def test_voice_chat_domain_tts_section_mounts_status_banner_at_top(tmp_path, monkeypatch):
    """语音合成已迁到「语音对话」域：合成小节顶部挂本地合成服务状态条与识别状态条。"""
    monkeypatch.setattr(domain_mod, "is_active", lambda fid: True)
    dialog = _FakeDialog(voice_chat_config(voice_chat_tts_backend="gpt_sovits"))
    page_widget = _patched_page(monkeypatch, dialog.config)
    dialog.voice_chat_page = page_widget
    try:
        domain = domain_mod.build_domain(dialog, _claim_for(dialog))
        assert domain is not None
        tts_section = _section_titled(domain, "语音合成")
        assert tts_section is not None
        banner = tts_section.findChild(domain_mod.ServiceStatusBanner)
        assert banner is not None, "语音对话 · 语音合成小节顶部必须有本地合成服务状态条"
        assert not banner.isHidden()
        assert tts_section.layout().indexOf(banner) < tts_section.layout().indexOf(tts_section.card)
        assert tts_section.isAncestorOf(banner)
        asr_section = _section_titled(domain, "语音识别")
        assert asr_section is not None
        assert asr_section.findChild(QWidget, "localAsrServiceStatus") is not None
        domain.close()
    finally:
        page_widget.close()
        dialog.close()


def test_cloud_backend_tts_section_keeps_status_banner_hidden(tmp_path, monkeypatch):
    """云后端不显示状态条，但状态条仍常驻装配以便切到本地时立即显隐切换。"""
    monkeypatch.setattr(domain_mod, "is_active", lambda fid: True)
    dialog = _FakeDialog(voice_chat_config(voice_chat_tts_backend="doubao_cloud"))
    page_widget = _patched_page(monkeypatch, dialog.config)
    dialog.voice_chat_page = page_widget
    try:
        domain = domain_mod.build_domain(dialog, _claim_for(dialog))
        tts_section = _section_titled(domain, "语音合成")
        banner = tts_section.findChild(domain_mod.ServiceStatusBanner)
        assert banner is not None
        assert banner.isHidden(), "云后端下状态条必须收起"
        domain.close()
    finally:
        page_widget.close()
        dialog.close()


def test_status_banner_follows_backend_switch_without_rebuild(tmp_path, monkeypatch):
    """后端切到 gpt_sovits 状态条立即显示，切回云时收起（不是只按构造时配置）。"""
    monkeypatch.setattr(domain_mod, "is_active", lambda fid: True)

    class _Config(StubConfig):
        def set(self, key, value):
            self.data[key] = value

    dialog = _FakeDialog(_Config({"voice_chat_tts_url": "http://127.0.0.1:9880",
                                  "voice_chat_tts_service_dir": SERVICE_DIR,
                                  "voice_chat_tts_backend": "doubao_cloud"}))
    page_widget = _patched_page(monkeypatch, dialog.config)
    dialog.voice_chat_page = page_widget
    try:
        domain = domain_mod.build_domain(dialog, _claim_for(dialog))
        banner = domain.findChild(domain_mod.ServiceStatusBanner)
        assert banner is not None and banner.isHidden()
        page_widget.tts_backend_select.setCurrentData("gpt_sovits")
        QApplication.processEvents()
        assert not banner.isHidden()
        page_widget.tts_backend_select.setCurrentData("doubao_cloud")
        QApplication.processEvents()
        assert banner.isHidden()
        domain.close()
    finally:
        page_widget.close()
        dialog.close()


def test_voice_chat_domain_mounts_sections_and_keeps_compat_attr(tmp_path, monkeypatch):
    """兼容属性 status_banner 保留为 None；状态条实际挂在语音合成小节里。"""
    monkeypatch.setattr(domain_mod, "is_active", lambda fid: True)
    dialog = _FakeDialog(voice_chat_config(voice_chat_tts_backend="gpt_sovits"))
    page_widget = _patched_page(monkeypatch, dialog.config)
    dialog.voice_chat_page = page_widget
    try:
        page = domain_mod.build_domain(dialog, _claim_for(dialog))
        try:
            assert page.status_banner is None
            assert page.tts_section is not None
            assert page.asr_section is not None
            assert page.findChild(domain_mod.ServiceStatusBanner) is not None
        finally:
            page.close()
    finally:
        page_widget.close()
        dialog.close()


def test_no_voice_chat_page_omits_voice_sections(tmp_path, monkeypatch):
    """没有 AI 页时「模型与 API」域不构造（侧栏隐藏）；没有语音对话页时不挂识别/合成。"""
    dialog = _FakeDialog(voice_chat_config(voice_chat_tts_backend="gpt_sovits"))
    dialog.voice_chat_page = None
    try:
        assert settings_model_api.build_domain(dialog, _claim_for(dialog)) is None
        monkeypatch.setattr(domain_mod, "is_active", lambda fid: False)
        page = domain_mod.build_domain(dialog, _claim_for(dialog))
        try:
            assert page.tts_section is None
            assert page.asr_section is None
        finally:
            page.close()
    finally:
        dialog.close()


def test_inactive_domain_has_no_status_banner(tmp_path, monkeypatch):
    monkeypatch.setattr(domain_mod, "is_active", lambda fid: False)
    dialog = _FakeDialog(voice_chat_config())
    try:
        page = domain_mod.build_domain(dialog)
        try:
            assert page.findChild(domain_mod.ServiceStatusBanner) is None
            rows = page.findChildren(domain_mod.SettingRow)
            assert [row.objectName() for row in rows] == ["settingRow_voice_chat_activate"]
        finally:
            page.close()
    finally:
        dialog.close()
