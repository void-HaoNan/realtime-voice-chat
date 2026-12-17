# -*- coding: utf-8 -*-
"""弹幕「扫码一键配置」小白向导：B站 auto_config / 抖音 HTTP 扫码 / 中台 room_id 探测 / UI。

测试边界全部替身：cookie 文件与中台配置用 tmp_path 隔离，HTTP 走 fake runner，
keyring 与设备枚举打桩；不真正运行 bit auth login，不碰真实 douyinLive 账号接口。
"""

from __future__ import annotations

import base64
import json
import os
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from realtime_voice_chat import douyinlive_service as dl_mod  # noqa: E402

pytestmark = pytest.mark.usefixtures("_qt_app")


_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)
_TINY_DATA_URL = "data:image/png;base64," + base64.b64encode(_TINY_PNG).decode("ascii")


# ---------------------------------------------------------------- 通用替身

class FakeSecrets:
    def __init__(self, persisted=True, fail_refs=()):
        self.values: dict[str, str] = {}
        self.persisted = set()
        self._persisted_ok = persisted
        self._fail_refs = set(fail_refs)

    def get(self, ref):
        return self.values.get(ref, "")

    def set(self, ref, value):
        self.values[ref] = value
        ok = self._persisted_ok and ref not in self._fail_refs
        if ok:
            self.persisted.add(ref)
        return ok

    def clear(self, ref):
        self.values.pop(ref, None)
        self.persisted.discard(ref)


class SaveStubConfig:
    def __init__(self, data=None, save_ok=True):
        self.data = dict(data or {})
        self.writes: list[tuple[str, object]] = []
        self.save_calls = 0
        self._save_ok = save_ok

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.writes.append((key, value))
        self.data[key] = value

    def save(self):
        self.save_calls += 1
        return self._save_ok


class FakeHttpRunner:
    """按 (method, url-suffix) 返回 (status, payload)；记录所有请求。"""

    def __init__(self, routes):
        self.routes = list(routes)
        self.calls: list[tuple[str, str, object]] = []

    def __call__(self, method, url, payload=None):
        self.calls.append((method, url, payload))
        if len(self.routes) > 1:
            handler = self.routes.pop(0)
        else:
            handler = self.routes[0]
        if callable(handler):
            return handler(method, url, payload)
        return handler


def _write_cookies(path, *, room_id, include_secret=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = {
        "sessdata": "SESSDATA_VALUE",
        "bili_jct": "JCT_VALUE",
        "dede_user_id": "42",
        "buvid3": "B3_VALUE",
        "buvid4": "B4_VALUE",
        "room_id": room_id,
    }
    if include_secret:
        raw["refresh_token"] = "TOPSECRET_REFRESH"
    path.write_text(json.dumps(raw), encoding="utf-8")
    return path


# ---------------------------------------------------------------- B站：room_id 探测

def test_read_bit_room_id_positive_and_zero(tmp_path):
    from realtime_voice_chat.danmaku_login import read_bit_room_id

    assert read_bit_room_id(tmp_path / "missing.json") == ""
    positive = tmp_path / "positive.json"
    positive.write_text(json.dumps({"room_id": 12345}), encoding="utf-8")
    assert read_bit_room_id(positive) == "12345"
    zero = tmp_path / "zero.json"
    zero.write_text(json.dumps({"room_id": 0}), encoding="utf-8")
    assert read_bit_room_id(zero) == ""
    text_id = tmp_path / "text.json"
    text_id.write_text(json.dumps({"room_id": " 678 "}), encoding="utf-8")
    assert read_bit_room_id(text_id) == "678"
    negative = tmp_path / "neg.json"
    negative.write_text(json.dumps({"room_id": -5}), encoding="utf-8")
    assert read_bit_room_id(negative) == ""
    bad = tmp_path / "bad.json"
    bad.write_text("{not-json", encoding="utf-8")
    assert read_bit_room_id(bad) == ""


# ---------------------------------------------------------------- B站：auto_config

def test_bili_auto_config_with_room_fills_everything_and_saves(tmp_path):
    from realtime_voice_chat.danmaku_login import auto_config, DANMAKU_COOKIE_REF

    cookies = _write_cookies(tmp_path / "cookies.json", room_id=12345)
    cfg = SaveStubConfig()
    secrets = FakeSecrets()

    result = auto_config(cfg, secrets, cookies_path=str(cookies))

    assert result["ok"] is True
    assert result["platform"] == "bili"
    assert result["room_id"] == "12345"
    assert result["room_id_missing"] is False
    assert result["cookie_saved"] is True
    assert result["saved"] is True
    assert result["detail"] == "B站已就绪：房间 12345，登录态已保存"

    assert cfg.data["voice_chat_danmaku_platform"] == "bili"
    assert cfg.data["voice_chat_danmaku_enabled"] is True
    assert cfg.data["voice_chat_danmaku_room_id"] == "12345"
    assert cfg.save_calls == 1
    assert "voice_chat_danmaku_cookie" not in cfg.data

    saved_cookie = secrets.values[DANMAKU_COOKIE_REF]
    assert saved_cookie == (
        "SESSDATA=SESSDATA_VALUE; bili_jct=JCT_VALUE; DedeUserID=42; "
        "buvid3=B3_VALUE; buvid4=B4_VALUE"
    )
    assert "TOPSECRET_REFRESH" not in saved_cookie


def test_bili_auto_config_without_room_keeps_room_row_for_manual_fill(tmp_path):
    from realtime_voice_chat.danmaku_login import auto_config, DANMAKU_COOKIE_REF

    cookies = _write_cookies(tmp_path / "cookies.json", room_id=0)
    cfg = SaveStubConfig()
    secrets = FakeSecrets()

    result = auto_config(cfg, secrets, cookies_path=str(cookies))

    assert result["ok"] is True
    assert result["room_id"] == ""
    assert result["room_id_missing"] is True
    assert "填一次直播间号即可" in result["detail"]
    assert "12345" not in result["detail"]
    assert cfg.data["voice_chat_danmaku_platform"] == "bili"
    assert cfg.data["voice_chat_danmaku_enabled"] is True
    assert "voice_chat_danmaku_room_id" not in cfg.data
    assert cfg.save_calls == 1
    assert secrets.values[DANMAKU_COOKIE_REF]


def test_bili_auto_config_room_zero_keeps_existing_config_room(tmp_path):
    from realtime_voice_chat.danmaku_login import auto_config

    cookies = _write_cookies(tmp_path / "cookies.json", room_id=0)
    cfg = SaveStubConfig({"voice_chat_danmaku_room_id": "777"})
    secrets = FakeSecrets()

    result = auto_config(cfg, secrets, cookies_path=str(cookies))

    assert result["ok"] is True
    assert result["room_id_missing"] is False
    assert result["room_id"] == "777"
    assert result["detail"] == "B站已就绪：房间 777，登录态已保存"
    assert cfg.data["voice_chat_danmaku_room_id"] == "777"


def test_bili_auto_config_accepts_passed_cookie_header(tmp_path):
    from realtime_voice_chat.danmaku_login import auto_config, DANMAKU_COOKIE_REF

    cookies = _write_cookies(tmp_path / "cookies.json", room_id=555)
    cfg = SaveStubConfig()
    secrets = FakeSecrets()

    result = auto_config(
        cfg, secrets, cookie_header="SESSDATA=FROM_DIALOG", cookies_path=str(cookies))

    assert result["ok"] is True
    assert result["room_id"] == "555"
    assert secrets.values[DANMAKU_COOKIE_REF] == "SESSDATA=FROM_DIALOG"


def test_bili_auto_config_missing_cookie_does_not_touch_config(tmp_path):
    from realtime_voice_chat.danmaku_login import auto_config

    cfg = SaveStubConfig()
    secrets = FakeSecrets()

    result = auto_config(cfg, secrets, cookies_path=str(tmp_path / "absent.json"))

    assert result["ok"] is False
    assert cfg.writes == []
    assert cfg.save_calls == 0
    assert secrets.values == {}
    assert "没能读取登录凭据" in result["detail"]


def test_bili_auto_config_reports_unpersisted_cookie_honestly(tmp_path):
    from realtime_voice_chat.danmaku_login import auto_config

    cookies = _write_cookies(tmp_path / "cookies.json", room_id=123)
    cfg = SaveStubConfig()
    secrets = FakeSecrets(persisted=False)

    result = auto_config(cfg, secrets, cookies_path=str(cookies))

    assert result["ok"] is True
    assert result["cookie_saved"] is False
    assert "没能保存上" in result["detail"]
    assert "登录态已保存" not in result["detail"]


# ---------------------------------------------------------------- 抖音：中台 room_id 探测

def test_read_douyin_room_id_from_midplatform_config(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "live_mode": "douyin",
        "douyin_room_id": " 722967869145 ",
        "netease_cookie": "NETEASE_SECRET",
    }), encoding="utf-8")

    assert dl_mod.read_douyin_room_id(str(path)) == "722967869145"
    assert dl_mod.read_douyin_room_id(str(tmp_path / "missing.json")) == ""
    zero = tmp_path / "zero.json"
    zero.write_text(json.dumps({"douyin_room_id": 0}), encoding="utf-8")
    assert dl_mod.read_douyin_room_id(str(zero)) == ""
    bad = tmp_path / "bad.json"
    bad.write_text("{oops", encoding="utf-8")
    assert dl_mod.read_douyin_room_id(str(bad)) == ""


def test_auto_config_douyin_with_room_fills_everything_and_saves(tmp_path):
    room_file = tmp_path / "config.json"
    room_file.write_text(json.dumps({"douyin_room_id": "722967869145"}), encoding="utf-8")
    cfg = SaveStubConfig()
    secrets = FakeSecrets()

    result = dl_mod.auto_config_douyin(
        cfg, secrets, "ACC_123", room_id_path=str(room_file))

    assert result["ok"] is True
    assert result["platform"] == "douyin"
    assert result["room_id"] == "722967869145"
    assert result["room_id_missing"] is False
    assert result["account_saved"] is True
    assert result["saved"] is True
    assert result["detail"] == "抖音已就绪：房间 722967869145，登录态已保存"
    assert cfg.data["voice_chat_danmaku_platform"] == "douyin"
    assert cfg.data["voice_chat_danmaku_enabled"] is True
    assert cfg.data["voice_chat_danmaku_room_id"] == "722967869145"
    assert cfg.save_calls == 1
    assert secrets.values[dl_mod.DOUYIN_ACCOUNT_REF] == "ACC_123"
    assert "voice_chat_douyin_account_id" not in cfg.data


def test_auto_config_douyin_without_room_keeps_room_for_manual_fill(tmp_path):
    cfg = SaveStubConfig()
    secrets = FakeSecrets()

    result = dl_mod.auto_config_douyin(
        cfg, secrets, "ACC_9", room_id_path=str(tmp_path / "missing.json"))

    assert result["ok"] is True
    assert result["room_id_missing"] is True
    assert "填一次直播间号即可" in result["detail"]
    assert cfg.data["voice_chat_danmaku_platform"] == "douyin"
    assert cfg.data["voice_chat_danmaku_enabled"] is True
    assert "voice_chat_danmaku_room_id" not in cfg.data
    assert cfg.save_calls == 1
    assert secrets.values[dl_mod.DOUYIN_ACCOUNT_REF] == "ACC_9"


def test_auto_config_douyin_without_account_id_is_refused(tmp_path):
    cfg = SaveStubConfig()
    secrets = FakeSecrets()

    result = dl_mod.auto_config_douyin(
        cfg, secrets, "", room_id="722967869145")

    assert result["ok"] is False
    assert cfg.writes == []
    assert cfg.save_calls == 0
    assert secrets.values == {}
    assert result["detail"]


# ---------------------------------------------------------------- 抖音：douyinLive HTTP 扫码

def _manager_with_runner(runner, **kwargs):
    defaults = {
        "url": "http://127.0.0.1:1088",
        "status_path": "",
        "log": lambda _m: None,
        "probe": lambda: True,
        "http_runner": runner,
    }
    defaults.update(kwargs)
    return dl_mod.DouyinLiveServiceManager(**defaults)


def test_douyin_begin_login_parses_202_qr_payload():
    runner = FakeHttpRunner([(
        202,
        {"ok": True, "data": {
            "login_id": "L-1",
            "status": "pending",
            "qr_data_url": _TINY_DATA_URL,
            "qr_url": "/api/v1/cli/logins/L-1/qr.png",
            "retry_after_seconds": 3,
            "expires_at": "2026-12-18T12:00:00Z",
        }},
    )])
    manager = _manager_with_runner(runner)

    state = manager.begin_login()

    assert state["state"] == "pending"
    assert state["login_id"] == "L-1"
    assert state["qr_data_url"] == _TINY_DATA_URL
    assert state["qr_url"] == "/api/v1/cli/logins/L-1/qr.png"
    assert state["retry_after_seconds"] == 3.0
    assert state["detail"]
    method, url, payload = runner.calls[0]
    assert method == "POST"
    assert url == "http://127.0.0.1:1088/api/v1/cli/logins"
    assert payload == {}


def test_douyin_poll_login_pending_then_logged_in():
    runner = FakeHttpRunner([
        (202, {"ok": True, "data": {
            "login_id": "L-2", "status": "pending", "retry_after_seconds": 2}}),
        (200, {"ok": True, "data": {"account_id": "OPEN_ID_42"}}),
    ])
    manager = _manager_with_runner(runner)

    first = manager.poll_login("L-2")
    assert first["state"] == "pending"
    assert first["retry_after_seconds"] == 2.0

    second = manager.poll_login("L-2")
    assert second["state"] == "logged_in"
    assert second["account_id"] == "OPEN_ID_42"
    assert second["detail"] == "登录成功"

    for method, url, payload in runner.calls:
        assert method == "POST"
        assert url == "http://127.0.0.1:1088/api/v1/cli/logins/L-2/complete"
        assert payload == {}


def test_douyin_poll_login_expired_and_error_mapping():
    expired = _manager_with_runner(FakeHttpRunner([(410, {
        "ok": False, "error": {"code": "login_expired", "message": "expired"}})]))
    state = expired.poll_login("L-3")
    assert state["state"] == "expired"
    assert "过期" in state["detail"] or "失效" in state["detail"]

    unauthorized = _manager_with_runner(FakeHttpRunner([(401, {
        "ok": False, "error": {"code": "unauthorized", "message": "need key"}})]))
    state = unauthorized.begin_login()
    assert state["state"] == "error"
    assert "Key" in state["detail"]

    offline = _manager_with_runner(FakeHttpRunner([(0, None)]))
    state = offline.begin_login()
    assert state["state"] == "error"
    assert "没有响应" in state["detail"]

    garbage = _manager_with_runner(FakeHttpRunner([(200, "not-a-dict")]))
    state = garbage.begin_login()
    assert state["state"] == "error"
    assert state["detail"]


def test_douyin_session_decodes_qr_and_polls_to_account():
    runner = FakeHttpRunner([
        (202, {"ok": True, "data": {
            "login_id": "L-9", "status": "pending",
            "qr_data_url": _TINY_DATA_URL, "retry_after_seconds": 0.01}}),
        (202, {"ok": True, "data": {
            "login_id": "L-9", "status": "pending", "retry_after_seconds": 0.01}}),
        (200, {"ok": True, "data": {"account_id": "ACC_9"}}),
    ])
    manager = _manager_with_runner(runner)
    session = dl_mod.DouyinLoginSession(manager, ensure_ready=False)

    begin = session.begin_qr()
    assert begin["state"] == "pending"
    assert begin["qr_png"] == _TINY_PNG
    assert begin["retry_after_seconds"] == 0.01

    assert session.poll_once()["state"] == "pending"
    done = session.poll_once()
    assert done["state"] == "logged_in"
    assert done["account_id"] == "ACC_9"
    assert session.account_id == "ACC_9"


def test_douyin_session_falls_back_to_qr_url_png():
    runner = FakeHttpRunner([
        (202, {"ok": True, "data": {
            "login_id": "L-10", "status": "pending",
            "qr_url": "/api/v1/cli/logins/L-10/qr.png"}}),
        (200, _TINY_PNG),
    ])
    manager = _manager_with_runner(runner)
    session = dl_mod.DouyinLoginSession(manager, ensure_ready=False)

    begin = session.begin_qr()

    assert begin["qr_png"] == _TINY_PNG
    assert runner.calls[1] == (
        "GET", "http://127.0.0.1:1088/api/v1/cli/logins/L-10/qr.png", None)


def test_douyin_session_cancel_stops_polling_without_http():
    runner = FakeHttpRunner([
        (202, {"ok": True, "data": {
            "login_id": "L-11", "status": "pending", "qr_data_url": _TINY_DATA_URL}}),
    ])
    manager = _manager_with_runner(runner)
    session = dl_mod.DouyinLoginSession(manager, ensure_ready=False)

    session.begin_qr()
    calls_before = len(runner.calls)
    session.cancel()
    state = session.poll_once()

    assert state["state"] == "expired"
    assert len(runner.calls) == calls_before


def test_douyin_ensure_ready_reports_running_and_failed():
    running = _manager_with_runner(
        FakeHttpRunner([(0, None)]),
        probe=lambda: True,
    )
    assert running.ensure_ready(timeout_s=0.1) is True
    assert running.status()["state"] == "running"

    failed = _manager_with_runner(
        FakeHttpRunner([(0, None)]),
        probe=lambda: False,
        default_dir="",
        which=lambda _name: None,
        ready_timeout_s=0.05,
        poll_interval_s=0.01,
    )
    assert failed.ensure_ready(timeout_s=0.2) is False
    assert failed.status()["state"] == "failed"


# ---------------------------------------------------------------- 设置页：摘要 / 一键向导

@pytest.fixture(scope="module")
def _qt_app():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


@pytest.fixture
def ui_env(monkeypatch, tmp_path):
    from pet.voice_chat import settings_page

    monkeypatch.setattr(settings_page, "input_devices", lambda: [])
    monkeypatch.setattr(settings_page, "output_devices", lambda: [])
    monkeypatch.setattr(settings_page, "LOGIN_POLL_INTERVAL_S", 0.01)
    values: dict[str, str] = {}

    def fake_get(ref):
        return values.get(ref, "")

    def fake_set(ref, value):
        values[ref] = value
        return True

    def fake_persisted(ref):
        return bool(values.get(ref))

    monkeypatch.setattr(settings_page.tts_secrets, "get", fake_get)
    monkeypatch.setattr(settings_page.tts_secrets, "set", fake_set)
    monkeypatch.setattr(settings_page.tts_secrets, "persisted", fake_persisted)
    monkeypatch.setattr(settings_page.tts_secrets, "clear", lambda ref: values.pop(ref, None))
    monkeypatch.setattr(settings_page, "_query_bili_status", lambda: {
        "installed": True, "logged_in": False, "uid": "", "uname": "",
        "version": "1.0.4", "cli": "", "error": "", "hint": "",
    })
    monkeypatch.setattr(settings_page, "_query_douyin_status", lambda: {
        "installed": True, "running": True, "owned": False,
        "version": "2.4.1", "error": "", "hint": "",
    })
    return SimpleNamespace(settings_page=settings_page, values=values, tmp_path=tmp_path)


def _new_page(data=None, *, save_ok=True):
    from pet.voice_chat.settings_page import VoiceChatSettingsPage

    cfg = SaveStubConfig(data, save_ok=save_ok)
    page = VoiceChatSettingsPage(cfg)
    page.show()
    from PySide6.QtWidgets import QApplication

    QApplication.processEvents()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and getattr(page, "_status_inflight", 0) > 0:
        QApplication.processEvents()
        time.sleep(0.01)
    QApplication.processEvents()
    return page, cfg


def test_danmaku_summary_text_states():
    from pet.voice_chat.settings_page import (
        BILI_ROOM_KEY, DOUYIN_LIVE_KEY, danmaku_summary_text,
    )

    cookie = SimpleNamespace(get=lambda ref: "S" if ref == "voice_chat/danmaku_cookie" else "")
    account = SimpleNamespace(get=lambda ref: "A" if ref == "voice_chat/douyin_account_id" else "")
    empty = SimpleNamespace(get=lambda ref: "")

    ready = SimpleNamespace(get=lambda key, default=None: {
        "voice_chat_danmaku_platform": "bili",
        BILI_ROOM_KEY: "12345",
        "voice_chat_danmaku_enabled": True,
    }.get(key, default))
    text = danmaku_summary_text(ready, cookie)
    assert text.startswith("弹幕已就绪：")
    assert "B站" in text and "12345" in text and "登录态已保存" in text and "已开启" in text

    # B站匿名可连：没有登录也能算就绪
    anon = danmaku_summary_text(ready, empty)
    assert anon.startswith("弹幕已就绪：")
    assert "未登录（匿名也能听）" in anon

    missing_room = SimpleNamespace(get=lambda key, default=None: {
        "voice_chat_danmaku_platform": "douyin",
        DOUYIN_LIVE_KEY: "",
        "voice_chat_danmaku_enabled": True,
    }.get(key, default))
    text = danmaku_summary_text(missing_room, account)
    assert text.startswith("弹幕未就绪：")
    assert "抖音" in text and "未填房间号" in text and "账号已保存" in text

    off = SimpleNamespace(get=lambda key, default=None: {
        "voice_chat_danmaku_platform": "off",
        "voice_chat_danmaku_enabled": False,
    }.get(key, default))
    text = danmaku_summary_text(off, empty)
    assert text.startswith("弹幕未就绪：")
    assert "未选平台" in text and "未登录" in text and "未开启" in text


def test_single_account_area_and_summary_exist(ui_env):
    from PySide6.QtWidgets import QApplication

    page, _ = _new_page({"voice_chat_danmaku_platform": "bili",
                         "voice_chat_danmaku_bili_room_id": "123"})
    try:
        QApplication.processEvents()
        assert "voice_chat_danmaku_oneclick" not in page.rows
        assert "voice_chat_danmaku_login" in page.rows
        assert page.danmaku_scan_btn.text() == "扫码登录"
        assert page.danmaku_change_btn.text() == "更换账号"
        assert page.danmaku_logout_btn.text() == "退出登录"
        assert page.rows["voice_chat_danmaku_login"].isVisible()
        assert "B站" in page.danmaku_summary_label.text()
        assert "123" in page.danmaku_summary_label.text()
        page.danmaku_platform_select.setCurrentData("off")
        QApplication.processEvents()
        assert not page.rows["voice_chat_danmaku_login"].isVisible()
        assert "选择一个平台开始" in page.danmaku_start_hint.text()
    finally:
        page.close()


class _FakeBiliManager:
    def __init__(self, begin_state, poll_states=(), cookie=""):
        self.begin_state = dict(begin_state)
        self.poll_states = [dict(s) for s in poll_states]
        self.cookie = cookie
        self.cancelled = False

    def begin_qr(self):
        return dict(self.begin_state)

    def poll_once(self):
        if self.poll_states:
            return dict(self.poll_states.pop(0))
        return {"state": "pending", "qr_png": None}

    def cancel(self):
        self.cancelled = True

    def read_cookie_header(self):
        return self.cookie


def test_bili_oneclick_reuse_auto_configs_room_login_and_saves(ui_env, monkeypatch):
    from pet.voice_chat import settings_page
    from PySide6.QtWidgets import QApplication

    appdata = ui_env.tmp_path / "appdata"
    cookies = appdata / "bit" / "cookies.json"
    _write_cookies(cookies, room_id=12345)
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(ui_env.tmp_path / "localappdata"))

    fake = _FakeBiliManager(
        {"state": "reuse", "reuse": True, "logged_in": True},
        cookie="SESSDATA=S; DedeUserID=42",
    )
    seen: list[tuple] = []
    monkeypatch.setattr(
        settings_page, "_make_danmaku_login_manager",
        lambda cfg, override: seen.append((cfg, override)) or fake,
    )
    page, cfg = _new_page({"voice_chat_danmaku_platform": "bili"})
    try:
        page.danmaku_cli_path_edit.setText(r"  D:\tools\bit.exe  ")
        # 故意留一处与弹幕无关的未保存编辑：一键配置不得把它吞掉
        page.asr_url_edit.setText("http://127.0.0.1:9999")
        page.persona_edit.setPlainText("未保存的人设草稿")
        page.danmaku_scan_btn.click()
        QApplication.processEvents()

        assert seen and seen[0][1] == r"D:\tools\bit.exe"
        assert cfg.data["voice_chat_danmaku_platform"] == "bili"
        assert cfg.data["voice_chat_danmaku_enabled"] is True
        assert cfg.data[settings_page.BILI_ROOM_KEY] == "12345"
        assert cfg.data["voice_chat_danmaku_room_id"] == "12345"
        assert cfg.save_calls == 1
        assert ui_env.values[settings_page.DANMAKU_COOKIE_REF] == "SESSDATA=S; DedeUserID=42"
        assert "B站已就绪：房间 12345，登录态已保存" in page.danmaku_oneclick_status.text()
        assert page.danmaku_platform_select.currentData() == "bili"
        assert page.danmaku_enabled_check.isChecked() is True
        assert page.danmaku_bili_room_edit.text() == "12345"
        assert page.asr_url_edit.text() == "http://127.0.0.1:9999", "一键配置不得整页回读控件"
        assert page.persona_edit.toPlainText() == "未保存的人设草稿"
        assert "B站" in page.danmaku_summary_label.text()
        assert "12345" in page.danmaku_summary_label.text()
        assert page.rows[settings_page.BILI_ROOM_KEY].property("needsAttention") in (None, False)
    finally:
        page.close()


def test_bili_oneclick_missing_room_highlights_room_row(ui_env, monkeypatch):
    from pet.voice_chat import settings_page
    from PySide6.QtWidgets import QApplication

    appdata = ui_env.tmp_path / "appdata"
    _write_cookies(appdata / "bit" / "cookies.json", room_id=0)
    monkeypatch.setenv("APPDATA", str(appdata))

    fake = _FakeBiliManager(
        {"state": "pending", "qr_png": _TINY_PNG},
        poll_states=[{"state": "logged_in", "logged_in": True}],
        cookie="SESSDATA=S; DedeUserID=42",
    )
    monkeypatch.setattr(
        settings_page, "_make_danmaku_login_manager", lambda cfg, override: fake)
    page, cfg = _new_page({"voice_chat_danmaku_platform": "bili"})
    try:
        page.danmaku_scan_btn.click()
        QApplication.processEvents()

        assert cfg.data["voice_chat_danmaku_platform"] == "bili"
        assert cfg.data["voice_chat_danmaku_enabled"] is True
        assert "voice_chat_danmaku_room_id" not in cfg.data
        assert cfg.save_calls == 1
        assert "填一次直播间号即可" in page.danmaku_oneclick_status.text()
        room_row = page.rows[settings_page.BILI_ROOM_KEY]
        assert bool(room_row.property("needsAttention")) is True
        assert "填一次直播间号即可" in room_row.hint_label.text()

        page.danmaku_bili_room_edit.setText("999")
        QApplication.processEvents()
        assert not room_row.property("needsAttention")
    finally:
        page.close()


def _dismiss_dialog_when_expired(timeout_ms=4000):
    """过期不再自动关窗（契约）：测试里等「重新获取二维码」出现后再关掉模态框。"""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    started = time.monotonic()
    seen = {"expired": False}

    def _watch():
        dialog = QApplication.activeModalWidget()
        if dialog is not None and hasattr(dialog, "retry_btn"):
            if dialog.retry_btn.isVisible() or getattr(dialog, "_expired", False):
                seen["expired"] = True
                dialog.reject()
                return
        if time.monotonic() - started > timeout_ms / 1000.0:
            if dialog is not None:
                dialog.reject()
            return
        QTimer.singleShot(20, _watch)

    QTimer.singleShot(20, _watch)
    return seen


def test_bili_oneclick_expired_reports_message_without_config_writes(ui_env, monkeypatch):
    from pet.voice_chat import settings_page
    from PySide6.QtWidgets import QApplication

    fake = _FakeBiliManager(
        {"state": "expired", "detail": "二维码已过期，请重新获取二维码"})
    monkeypatch.setattr(
        settings_page, "_make_danmaku_login_manager", lambda cfg, override: fake)
    page, cfg = _new_page({"voice_chat_danmaku_platform": "bili"})
    try:
        seen = _dismiss_dialog_when_expired()
        page.danmaku_scan_btn.click()
        QApplication.processEvents()

        assert seen["expired"] is True
        assert cfg.save_calls == 0
        assert "voice_chat_danmaku_platform" not in [k for k, _ in cfg.writes]
        assert "过期" in page.danmaku_oneclick_status.text()
        assert page.danmaku_scan_btn.isEnabled()
    finally:
        page.close()


def _douyin_manager_with_runner(runner):
    return dl_mod.DouyinLiveServiceManager(
        url="http://127.0.0.1:1088",
        status_path="",
        log=lambda _m: None,
        probe=lambda: True,
        http_runner=runner,
    )


def test_douyin_oneclick_polls_and_auto_configs(ui_env, monkeypatch):
    from pet.voice_chat import settings_page
    from PySide6.QtWidgets import QApplication

    runner = FakeHttpRunner([
        (202, {"ok": True, "data": {
            "login_id": "L-20", "status": "pending",
            "qr_data_url": _TINY_DATA_URL, "retry_after_seconds": 0.01}}),
        (202, {"ok": True, "data": {
            "login_id": "L-20", "status": "pending", "retry_after_seconds": 0.01}}),
        (200, {"ok": True, "data": {"account_id": "ACC_20"}}),
    ])
    monkeypatch.setattr(
        settings_page, "_make_douyinlive_manager",
        lambda cfg: _douyin_manager_with_runner(runner),
    )
    monkeypatch.setattr(settings_page, "_read_douyin_room_id", lambda: "722967869145")

    page, cfg = _new_page({"voice_chat_danmaku_platform": "douyin"})
    try:
        page.danmaku_scan_btn.click()
        QApplication.processEvents()

        assert cfg.data["voice_chat_danmaku_platform"] == "douyin"
        assert cfg.data["voice_chat_danmaku_enabled"] is True
        assert cfg.data[settings_page.DOUYIN_LIVE_KEY] == "722967869145"
        assert cfg.data["voice_chat_danmaku_room_id"] == "722967869145"
        assert cfg.save_calls == 1
        assert ui_env.values[dl_mod.DOUYIN_ACCOUNT_REF] == "ACC_20"
        assert "抖音已就绪：房间 722967869145，登录态已保存" in page.danmaku_oneclick_status.text()
        assert page.danmaku_platform_select.currentData() == "douyin"
        assert "抖音" in page.danmaku_summary_label.text()
        assert page.danmaku_scan_btn.isEnabled()
    finally:
        page.close()


def test_douyin_oneclick_without_room_highlights_room_row(ui_env, monkeypatch):
    from pet.voice_chat import settings_page
    from PySide6.QtWidgets import QApplication

    runner = FakeHttpRunner([
        (202, {"ok": True, "data": {
            "login_id": "L-21", "status": "pending",
            "qr_data_url": _TINY_DATA_URL, "retry_after_seconds": 0.01}}),
        (200, {"ok": True, "data": {"account_id": "ACC_21"}}),
    ])
    monkeypatch.setattr(
        settings_page, "_make_douyinlive_manager",
        lambda cfg: _douyin_manager_with_runner(runner),
    )
    monkeypatch.setattr(settings_page, "_read_douyin_room_id", lambda: "")

    page, cfg = _new_page({"voice_chat_danmaku_platform": "douyin"})
    try:
        page.danmaku_scan_btn.click()
        QApplication.processEvents()

        assert cfg.data["voice_chat_danmaku_platform"] == "douyin"
        assert cfg.data["voice_chat_danmaku_enabled"] is True
        assert "voice_chat_danmaku_room_id" not in cfg.data
        assert "填一次直播间号即可" in page.danmaku_oneclick_status.text()
        room_row = page.rows[settings_page.DOUYIN_LIVE_KEY]
        assert bool(room_row.property("needsAttention")) is True
        assert "填一次直播间号即可" in room_row.hint_label.text()
    finally:
        page.close()


def test_douyin_oneclick_expired_reports_message_without_config_writes(ui_env, monkeypatch):
    from pet.voice_chat import settings_page
    from PySide6.QtWidgets import QApplication

    runner = FakeHttpRunner([
        (202, {"ok": True, "data": {
            "login_id": "L-22", "status": "pending",
            "qr_data_url": _TINY_DATA_URL, "retry_after_seconds": 0.01}}),
        (410, {"ok": False, "error": {"code": "login_expired", "message": "expired"}}),
    ])
    monkeypatch.setattr(
        settings_page, "_make_douyinlive_manager",
        lambda cfg: _douyin_manager_with_runner(runner),
    )
    monkeypatch.setattr(settings_page, "_read_douyin_room_id", lambda: "")

    page, cfg = _new_page({"voice_chat_danmaku_platform": "douyin"})
    try:
        seen = _dismiss_dialog_when_expired()
        page.danmaku_scan_btn.click()
        QApplication.processEvents()

        assert seen["expired"] is True
        assert cfg.save_calls == 0
        assert "过期" in page.danmaku_oneclick_status.text() or \
            "失效" in page.danmaku_oneclick_status.text()
        assert page.danmaku_scan_btn.isEnabled()
    finally:
        page.close()


def test_oneclick_auto_switch_platform_reports_in_status(ui_env, monkeypatch):
    from pet.voice_chat import settings_page
    from PySide6.QtWidgets import QApplication

    page, cfg = _new_page({"voice_chat_danmaku_platform": "off"})
    try:
        page._apply_oneclick_result({
            "ok": True, "platform": "bili", "room_id": "555",
            "room_id_missing": False,
            "detail": "B站已就绪：房间 555，登录态已保存",
        })
        QApplication.processEvents()
        assert page.danmaku_platform_select.currentData() == "bili"
        assert page.danmaku_bili_room_edit.text() == "555"
        assert "已自动切换到B站" in page.danmaku_status_label.text()
        assert cfg.data[settings_page.BILI_ROOM_KEY] == "555"
    finally:
        page.close()
