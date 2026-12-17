# -*- coding: utf-8 -*-
"""桌宠主音量 ``pet_volume``（0–100）：配置归一 / waveOut 设备级音量 / 菜单档位 / 门面路由。

作用面口径（2026-12-17 用户指令）：
- 主音量是**进程级全局键**，落到 winmm **设备级**音量（``waveOutSetVolume``），不做 PCM 缩放；
- 实时语音对话（``StreamPlayer``）、点击/碰撞音（``click_sound``）共用同一台默认设备，
  因此两处下发的是同一个数；
- 报时/朗读通道没有 live 音量 setter，主音量暂不覆盖它（app 侧如实留缝，不在本文件伪造）。

测试纪律：不碰真实声卡（fake WinmmApi）、不碰钥匙串，Qt 走 offscreen。
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from PySide6.QtWidgets import QApplication, QMenu

from pet.config import Config

app = QApplication.instance() or QApplication([])


# ---------------------------------------------------------------- 配置


def test_default_is_full_volume(tmp_path):
    cfg = Config(base=tmp_path)
    assert cfg.get("pet_volume") == 100


@pytest.mark.parametrize(
    "raw, expected",
    [
        (150, 100),
        (-5, 0),
        ("abc", 100),
        ("55", 55),
        (33.6, 33),
        (None, 100),
        (True, 1),
    ],
)
def test_dirty_persisted_values_are_clamped(tmp_path, raw, expected):
    """磁盘上的脏值在 Config() 构造时被夹回 0–100（不改其它键、不抛异常）。"""
    cfg = Config(base=tmp_path)
    cfg.data["pet_volume"] = raw
    assert cfg.save()
    assert Config(base=tmp_path).get("pet_volume") == expected


def test_set_normalizes_and_roundtrips_through_disk(tmp_path):
    cfg = Config(base=tmp_path)
    cfg.set("pet_volume", 250)
    assert cfg.get("pet_volume") == 100, "set() 也要归一"
    cfg.set("pet_volume", 30)
    assert cfg.save()
    assert Config(base=tmp_path).get("pet_volume") == 30


def test_reload_adopts_pet_volume_from_disk(tmp_path):
    """reload 白名单登记：外部（设置进程）改了主音量，主进程重读要拿到。"""
    cfg = Config(base=tmp_path)
    cfg.set("pet_volume", 30)
    assert cfg.save()
    cfg.data["pet_volume"] = 100
    assert cfg.reload()
    assert cfg.get("pet_volume") == 30


# ---------------------------------------------------------------- 播放器设备音量


class FakeWinmmApi:
    """WaveOut 替身：只记录 open/set_volume，句柄按打开顺序编号。"""

    def __init__(self) -> None:
        self.opened: list[tuple[int, int, int]] = []
        self.volumes: list[tuple[int, int]] = []
        self.writes: list[tuple[int, bytes]] = []

    def open(self, channels: int, sample_rate: int, bits: int = 16) -> int:
        self.opened.append((channels, sample_rate, bits))
        return 100 + len(self.opened) - 1

    def close(self, handle: int) -> None:
        pass

    def write(self, handle: int, pcm: bytes) -> None:
        self.writes.append((handle, bytes(pcm)))

    def reset(self, handle: int) -> None:
        pass

    def pending_count(self, handle: int) -> int:
        return 0

    def reap(self, handle: int) -> int:
        return 0

    def set_volume(self, handle: int, packed: int) -> None:
        self.volumes.append((handle, packed))


def test_stream_player_scales_pcm_not_device_volume():
    """PCM 级缩放：write 乘系数；不碰设备级（系统音量不受影响）。"""
    import array

    from realtime_voice_chat.player import StreamPlayer

    api = FakeWinmmApi()
    player = StreamPlayer(api=api)
    player.open(32000)

    pcm = array.array("h", [10000, -10000, 5000, -5000]).tobytes()
    player.set_volume(50)
    player.write(pcm)
    got = array.array("h")
    got.frombytes(api.writes[-1][1])
    assert list(got) == [5000, -5000, 2500, -2500], "50% = 幅度减半"
    assert api.volumes == [], "绝不 waveOutSetVolume（会改系统音量）"

    player.set_volume(0)
    n = len(api.writes)
    player.write(pcm)
    assert len(api.writes) == n, "静音不写"

    player.set_volume(100)
    player.write(pcm)
    assert api.writes[-1][1] == pcm, "满音量直通零成本"

    player.open(24000)  # 重开不影响 PCM 口径
    player.set_volume(25)
    player.write(pcm)
    got = array.array("h")
    got.frombytes(api.writes[-1][1])
    assert list(got) == [2500, -2500, 1250, -1250]


def test_stream_player_clamps_percent_and_defaults_to_full():
    from realtime_voice_chat.player import StreamPlayer

    api = FakeWinmmApi()
    player = StreamPlayer(api=api)
    player.open(32000)
    assert player.volume == 100

    assert player.set_volume(250) == 100
    assert player.set_volume(-3) == 0
    assert player.set_volume("oops") == 100
    assert player.volume == 100


def test_stream_player_without_handle_never_raises():
    from realtime_voice_chat.player import StreamPlayer

    api = FakeWinmmApi()
    player = StreamPlayer(api=api)
    player.set_volume(55)  # 未 open：安全 no-op
    assert player.volume == 55
    assert api.volumes == []


# ---------------------------------------------------------------- 服务透传


class FakePlayer:
    def __init__(self) -> None:
        self.volumes: list[int] = []

    def set_volume(self, percent) -> None:
        self.volumes.append(percent)

    def open(self, sample_rate: int, channels: int = 1, bits: int = 16) -> None:
        pass

    def write(self, pcm: bytes) -> None:
        pass

    def reset(self) -> None:
        pass

    def pending_count(self) -> int:
        return 0

    def reap(self) -> int:
        return 0


def _service(player):
    from realtime_voice_chat.service import VoiceChatService

    class _Signal:
        def connect(self, *_args, **_kwargs):
            pass

    class _Chat:
        def __init__(self):
            self.delta = _Signal()
            self.finished = _Signal()
            self.error = _Signal()

    return VoiceChatService(
        chat_service=_Chat(),
        provider_config=object(),
        tts=object(),
        player=player,
        log=lambda _message: None,
    )


def test_service_forwards_master_volume_to_player():
    player = FakePlayer()
    service = _service(player)
    service.set_volume(35)
    assert player.volumes == [35]


def test_service_tolerates_player_without_setter():
    class OldPlayer:
        pass

    service = _service(OldPlayer())
    service.set_volume(35)  # 不抛（旧播放器没有 set_volume 时不静默崩）


# ---------------------------------------------------------------- 菜单枚举入口


class _MenuPet:
    """菜单宿主替身：只给 cfg 与「音量」子菜单需要的那一个回调。"""

    def __init__(self, cfg) -> None:
        self.cfg = cfg
        self.volumes: list[int] = []

    def on_set_pet_volume(self, value: int) -> None:
        self.volumes.append(value)


PET_VOLUME_LEVELS = (0, 25, 50, 75, 100)


def _volume_nodes() -> list[dict]:
    """布局模板里「音量」子菜单的同构节点（只取这一支，不拖整套默认菜单）。"""
    return [
        {
            "type": "submenu",
            "id": "pet_volume",
            "label": "音量",
            "visible": True,
            "children": [
                {"type": "action", "id": f"pet_volume_{level}", "visible": True}
                for level in PET_VOLUME_LEVELS
            ],
        }
    ]


def _volume_menu(pet) -> QMenu:
    from pet.context_menus.registry import MENU_ACTIONS

    menu = QMenu()
    MENU_ACTIONS.populate(
        menu, pet, _volume_nodes(), enabled_actions=MENU_ACTIONS.enabled_ids(pet))
    return menu


def _volume_submenu(menu: QMenu) -> QMenu:
    for action in menu.actions():
        if action.text() == "音量" and action.menu() is not None:
            return action.menu()
    raise AssertionError(f"菜单缺「音量」子菜单；实际 = {[a.text() for a in menu.actions()]}")


def test_default_layout_places_volume_submenu_in_tools_section():
    """默认布局模板真的挂了「音量」子菜单，五个叶子 id 都在注册表里。"""
    from pet.context_menus.registry import MENU_ACTIONS
    from pet.menu_layout import load_default_menu_layout

    layout = load_default_menu_layout("modern-default-v1")
    node = next(node for node in layout["nodes"] if node.get("id") == "pet_volume")
    assert node["type"] == "submenu"
    assert node["section"] == "tools" and node["visible"] is True
    assert [child["id"] for child in node["children"]] == [
        f"pet_volume_{level}" for level in PET_VOLUME_LEVELS]
    assert all(child["id"] in MENU_ACTIONS.ids for child in node["children"])


def test_volume_submenu_has_five_levels_with_current_one_checked(tmp_path):
    cfg = Config(base=tmp_path)
    cfg.set("pet_volume", 50)
    pet = _MenuPet(cfg)
    menu = _volume_menu(pet)
    try:
        submenu = _volume_submenu(menu)
        actions = [action for action in submenu.actions() if not action.isSeparator()]
        assert [action.text() for action in actions] == ["静音", "25%", "50%", "75%", "100%"]
        assert [action.isCheckable() for action in actions] == [True] * 5
        checked = [action.text() for action in actions if action.isChecked()]
        assert checked == ["50%"], checked
    finally:
        menu.deleteLater()


def test_volume_menu_click_writes_through_host_callback(tmp_path):
    cfg = Config(base=tmp_path)
    pet = _MenuPet(cfg)
    menu = _volume_menu(pet)
    try:
        submenu = _volume_submenu(menu)
        by_text = {action.text(): action for action in submenu.actions()}
        by_text["25%"].trigger()
        by_text["静音"].trigger()
        assert pet.volumes == [25, 0]
    finally:
        menu.deleteLater()


def test_volume_submenu_disappears_when_host_cannot_set_volume():
    """宿主没有 ``on_set_pet_volume`` 时整条子菜单被布局解析丢掉（不给死开关）。"""
    from pet.context_menus.registry import MENU_ACTIONS
    from pet.menu_layout import load_default_menu_layout, resolve_menu_layout

    class _NoVolumePet:
        class _Cfg:
            @staticmethod
            def get(_key, default=None):
                return default

        cfg = _Cfg()

    result = resolve_menu_layout(
        load_default_menu_layout("modern-default-v1"),
        registered_actions=MENU_ACTIONS.ids,
        available_actions=MENU_ACTIONS.available_ids(_NoVolumePet()),
    )

    def _flat_ids(nodes):
        for node in nodes:
            yield node.get("id")
            yield from _flat_ids(node.get("children", ()))

    flat = list(_flat_ids(result.nodes))
    assert "pet_volume" not in flat
    assert not [action_id for action_id in flat if action_id and action_id.startswith("pet_volume_")]


# ---------------------------------------------------------------- 门面路由


def test_facade_routes_volume_to_app_shell():
    from types import SimpleNamespace

    from pet.sprite_menu_facade import SpriteMenuFacade

    calls: list[int] = []
    app_shell = SimpleNamespace(set_pet_volume=lambda value: calls.append(value))
    facade = SpriteMenuFacade(
        SimpleNamespace(_instance=SimpleNamespace(shell=app_shell)))
    facade.on_set_pet_volume(75)
    assert calls == [75]


def test_facade_has_no_volume_callback_without_shell():
    from types import SimpleNamespace

    from pet.sprite_menu_facade import SpriteMenuFacade

    facade = SpriteMenuFacade(SimpleNamespace(_instance=None))
    assert facade.on_set_pet_volume is None


# ---------------------------------------------------------------- AppShell 落盘 + 实时生效


def _bare_shell(tmp_path, monkeypatch):
    """``__new__`` 拼一个最小 AppShell：只给配置与门面读的两个字段。"""
    import pet.app as app_mod

    cfg = Config(base=tmp_path)
    shell = app_mod.AppShell.__new__(app_mod.AppShell)
    shell.config = cfg
    return shell, cfg


def test_shell_set_pet_volume_persists_and_applies_live(tmp_path, monkeypatch):
    import pet.app as app_mod

    shell, cfg = _bare_shell(tmp_path, monkeypatch)
    service_volumes: list[int] = []
    shell.voice_chat_service = type(
        "S", (), {"set_volume": lambda self, value: service_volumes.append(value)})()
    clicks: list[float] = []
    monkeypatch.setattr(
        app_mod.click_sound, "set_master_volume",
        lambda percent: clicks.append(int(percent)) or percent)

    shell.set_pet_volume(25)

    assert cfg.get("pet_volume") == 25
    assert Config(base=tmp_path).get("pet_volume") == 25, "必须落盘"
    assert service_volumes == [25]
    assert clicks == [25], "点击音主音量因子按百分比下发"


def test_shell_volume_can_go_back_to_full(tmp_path, monkeypatch):
    import pet.app as app_mod

    shell, cfg = _bare_shell(tmp_path, monkeypatch)
    clicks: list[float] = []
    monkeypatch.setattr(
        app_mod.click_sound, "set_master_volume",
        lambda percent: clicks.append(int(percent)) or percent)

    shell.set_pet_volume(25)
    shell.set_pet_volume(100)
    assert clicks == [25, 100], "从低档回到 100% 必须显式下发"


def test_shell_skips_click_channel_when_both_sounds_disabled(tmp_path, monkeypatch):
    """点击/碰撞音都关着时不去开设备（预热也走同一道门）。"""
    import pet.app as app_mod

    shell, cfg = _bare_shell(tmp_path, monkeypatch)
    cfg.set("click_sound_enabled", False)
    cfg.set("collision_sound_enabled", False)
    clicks: list[float] = []
    monkeypatch.setattr(
        app_mod.click_sound, "set_master_volume",
        lambda percent: clicks.append(int(percent)) or percent)

    shell.set_pet_volume(40)
    assert clicks == []


def test_shell_tolerates_service_without_setter(tmp_path, monkeypatch):
    import pet.app as app_mod

    shell, _cfg = _bare_shell(tmp_path, monkeypatch)
    shell.voice_chat_service = object()
    monkeypatch.setattr(app_mod.click_sound, "set_master_volume", lambda percent: percent)
    assert shell._apply_pet_volume() == 100  # 不抛


# ---------------------------------------------------------------- 设置页行


@pytest.fixture
def vc_page(tmp_path, monkeypatch):
    from pet.voice_chat import settings_page

    monkeypatch.setattr(settings_page, "input_devices", lambda: [(0, "麦克风 A")])
    monkeypatch.setattr(settings_page, "output_devices", lambda: [])
    monkeypatch.setattr(settings_page.tts_secrets, "get", lambda ref: "")
    monkeypatch.setattr(settings_page.tts_secrets, "persisted", lambda ref: False)
    monkeypatch.setattr(settings_page.tts_secrets, "set", lambda ref, value: True)

    cfg = Config(base=tmp_path)
    page = settings_page.VoiceChatSettingsPage(cfg)
    page.show()
    QApplication.processEvents()
    yield page, cfg
    page.close()
    QApplication.processEvents()


def test_settings_page_has_pet_volume_row(vc_page):
    page, _cfg = vc_page
    spin = page.pet_volume_spin
    assert (spin.minimum(), spin.maximum()) == (0, 100)
    assert page.rows["pet_volume"].label.text() == "桌宠音量"


def test_settings_page_apply_and_refresh_pet_volume(vc_page):
    page, cfg = vc_page
    page.pet_volume_spin.setValue(35)
    page.apply_to_config()
    assert cfg.get("pet_volume") == 35

    cfg.set("pet_volume", 0)
    page.refresh_from_config()
    assert page.pet_volume_spin.value() == 0
