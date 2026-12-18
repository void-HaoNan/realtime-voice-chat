# -*- coding: utf-8 -*-
"""B站弹幕轻客户端：包编解码/消息提取/WBI/退避/生命周期边界测试（不触网）。

真实 WS 连接由 .scratch/stage56/danmaku_live_probe.py 实机验证；这里 WS 与 HTTP
边界全部替身，只验证纯逻辑与线程/异步生命周期。
"""
import asyncio
import base64
import json
import struct
import threading
import time
import zlib
from contextlib import asynccontextmanager

import pytest

from realtime_voice_chat.danmaku_source import (
    HEADER_SIZE,
    OP_AUTH,
    OP_AUTH_REPLY,
    OP_HEARTBEAT,
    OP_SEND_SMS,
    PRIORITY_CHAT,
    PRIORITY_SUPERCHAT,
    Backoff,
    ConfFetchError,
    DanmakuSource,
    DanmakuUnsupported,
    DouyinAdapter,
    RoomConf,
    build_auth_payload,
    decompress_body,
    extract_danmu_msg,
    extract_events,
    extract_interact,
    extract_super_chat,
    fetch_conf_with_session,
    mixin_key,
    pack_packet,
    parse_conf_payload,
    parse_message_frame,
    parse_messages,
    sign_wbi,
    split_packets,
)


# ---------------------------------------------------------------- 包编解码

def test_pack_packet_header_bytes():
    raw = pack_packet(OP_HEARTBEAT, b"hi", ver=1)
    total, hdr_len, ver, op, seq = struct.unpack(">IHHII", raw[:HEADER_SIZE])
    assert (total, hdr_len, ver, op, seq) == (18, 16, 1, OP_HEARTBEAT, 1)
    assert raw[16:] == b"hi"
    # 实测线格式（参考库 auth 回包）：总长26/头长16/ver1/op8/seq1 + {"code":0}
    expected = struct.pack(">IHHII", 26, 16, 1, 8, 1) + b'{"code":0}'
    assert pack_packet(8, b'{"code":0}', ver=1) == expected


def test_build_auth_payload_fields():
    payload = build_auth_payload(2233, "tok")
    assert payload == {
        "uid": 0, "roomid": 2233, "protover": 2,
        "platform": "web", "type": 2, "key": "tok",
    }
    raw = pack_packet(OP_AUTH, json.dumps(payload).encode("utf-8"), ver=1)
    _total, _hdr, ver, op, _seq = struct.unpack(">IHHII", raw[:HEADER_SIZE])
    assert (ver, op) == (1, OP_AUTH)
    assert json.loads(raw[16:])["key"] == "tok"


def test_split_packets_partial_and_concatenated():
    a = pack_packet(OP_SEND_SMS, b"aaa", ver=0)
    b = pack_packet(OP_HEARTBEAT, b"bbb", ver=1)
    packets, remain = split_packets(a + b + b[:7])
    assert [(v, o, body) for v, o, body in packets] == [(0, OP_SEND_SMS, b"aaa"), (1, OP_HEARTBEAT, b"bbb")]
    assert remain == b[:7]
    # 补齐剩余字节后能拆出第二个包
    packets2, remain2 = split_packets(remain + b[7:])
    assert packets2 == [(1, OP_HEARTBEAT, b"bbb")]
    assert remain2 == b""


def test_split_packets_bad_header_dropped():
    bad = struct.pack(">IHHII", 8, 16, 1, 5, 1)  # 总长小于头长
    packets, remain = split_packets(bad + pack_packet(OP_HEARTBEAT))
    assert packets == []
    assert remain == b""


def test_decode_zlib_message_frame():
    msg = {"cmd": "DANMU_MSG", "info": []}
    inner = pack_packet(OP_SEND_SMS, json.dumps(msg).encode("utf-8"), ver=0)
    body = zlib.compress(inner)
    outer = pack_packet(OP_SEND_SMS, body, ver=2)
    parsed, remain = parse_messages(outer)
    assert parsed == [msg]
    assert remain == b""
    assert parse_message_frame(2, body) == [msg]


def test_decode_plain_message_frame_and_skip_non_message():
    msg = {"cmd": "DANMU_MSG"}
    plain = pack_packet(OP_SEND_SMS, json.dumps(msg).encode("utf-8"), ver=0)
    auth_reply = pack_packet(OP_AUTH_REPLY, b"", ver=1)
    heartbeat_reply = pack_packet(3, b"\x00\x00\x00\x01", ver=1)
    parsed, remain = parse_messages(auth_reply + heartbeat_reply + plain)
    assert parsed == [msg]
    assert remain == b""


def test_brotli_ver3_rejected_and_skipped():
    with pytest.raises(DanmakuUnsupported):
        decompress_body(3, b"\x00")
    # 坏压缩包在 parse_messages 里静默跳过，不影响同帧其他包
    good = pack_packet(OP_SEND_SMS, json.dumps({"cmd": "X"}).encode("utf-8"), ver=0)
    brotli_pkt = pack_packet(OP_SEND_SMS, b"\x1b\x00", ver=3)
    parsed, _ = parse_messages(brotli_pkt + good)
    assert parsed == [{"cmd": "X"}]


# ---------------------------------------------------------------- WBI / 房间信息

def test_mixin_key_known_vector():
    img_key = "7cd084941338484aae1ad9425b84077c"
    sub_key = "4932caff0ff746eab6f01bf08b70ac45"
    assert mixin_key(img_key, sub_key) == "ea1db124af3c7062474693fa704f4ff8"


def test_sign_wbi_deterministic():
    img_key = "7cd084941338484aae1ad9425b84077c"
    sub_key = "4932caff0ff746eab6f01bf08b70ac45"
    signed = sign_wbi({"id": 123, "type": 0}, img_key, sub_key, wts=1700000000)
    assert signed["id"] == "123"
    assert signed["type"] == "0"
    assert int(signed["wts"]) == 1700000000
    assert len(signed["w_rid"]) == 32
    # 同参数同 wts 必得同一签名
    again = sign_wbi({"type": 0, "id": 123}, img_key, sub_key, wts=1700000000)
    assert again["w_rid"] == signed["w_rid"]


def test_parse_conf_payload_and_failure():
    conf = parse_conf_payload({
        "code": 0,
        "data": {
            "token": "abc",
            "host_list": [{"host": "broadcastlv.chat.bilibili.com", "wss_port": 443}],
        },
    }, 777)
    assert conf == RoomConf(room_id=777, token="abc", host="broadcastlv.chat.bilibili.com", port=443)
    # 旧版 getConf 实测只有 host_server_list（没有 host_list）
    legacy = parse_conf_payload({
        "code": 0,
        "data": {
            "token": "legacy",
            "host_server_list": [{"host": "h-legacy", "wss_port": 443}],
        },
    }, 778)
    assert legacy == RoomConf(room_id=778, token="legacy", host="h-legacy", port=443)
    with pytest.raises(ConfFetchError):
        parse_conf_payload({"code": -404, "message": "not found"}, 777)
    with pytest.raises(ConfFetchError):
        parse_conf_payload({"code": 0, "data": {"token": "", "host_list": []}}, 777)


class _FakeResponse:
    def __init__(self, status, payload):
        self.status = status
        self._text = json.dumps(payload)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def text(self):
        return self._text


class _FakeSession:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, url, params=None, headers=None):
        self.calls.append((url, dict(params or {})))
        for key, (status, payload) in self.routes.items():
            if key in url:
                return _FakeResponse(status, payload)
        return _FakeResponse(404, {})


def test_fetch_conf_prefers_legacy_get_conf():
    session = _FakeSession({
        "room/v1/Room/get_info": (200, {"code": 0, "data": {"room_id": 555}}),
        "room/v1/Danmu/getConf": (200, {"code": 0, "data": {
            "token": "legacy-token",
            "host_list": [{"host": "h1", "wss_port": 443}],
        }}),
    })
    conf = asyncio.run(fetch_conf_with_session(session, 6))
    assert conf == RoomConf(room_id=555, token="legacy-token", host="h1", port=443)
    urls = [u for u, _ in session.calls]
    assert any("getConf" in u and "room_id=555" in u for u in urls)
    assert not any("getDanmuInfo" in u for u in urls)


def test_fetch_conf_falls_back_to_wbi_get_danmu_info():
    session = _FakeSession({
        "room/v1/Room/get_info": (200, {"code": 0, "data": {"room_id": 555}}),
        "room/v1/Danmu/getConf": (200, {"code": -404, "message": "not found"}),
        "x/web-interface/nav": (200, {"code": 0, "data": {"wbi_img": {
            "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
            "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
        }}}),
        "index/getDanmuInfo": (200, {"code": 0, "data": {
            "token": "wbi-token",
            "host_list": [{"host": "h2", "wss_port": 443}],
        }}),
    })
    conf = asyncio.run(fetch_conf_with_session(session, 555))
    assert conf == RoomConf(room_id=555, token="wbi-token", host="h2", port=443)
    danmu_calls = [(u, p) for u, p in session.calls if "getDanmuInfo" in u]
    assert len(danmu_calls) == 1
    params = danmu_calls[0][1]
    assert str(params["id"]) == "555"
    assert "w_rid" in params and "wts" in params


def test_fetch_conf_reports_both_failures():
    session = _FakeSession({
        "room/v1/Room/get_info": (200, {"code": 0, "data": {"room_id": 555}}),
        "room/v1/Danmu/getConf": (404, {"code": -404}),
        "x/web-interface/nav": (500, {"code": -500}),
    })
    with pytest.raises(ConfFetchError) as info:
        asyncio.run(fetch_conf_with_session(session, 555))
    assert "getConf" in str(info.value)
    assert "getDanmuInfo" in str(info.value)


# ---------------------------------------------------------------- 消息提取

def _danmu_info(uid=42, name="小明", text="你好", native_block=None):
    info = [[0] * 15 + [native_block if native_block is not None else {}], text, [uid, name, 0]]
    return info


def test_extract_danmu_msg_native_id_from_extra_json():
    extra = {"msg_id": "998877"}
    data = {"info": _danmu_info(native_block={"extra": json.dumps(extra)})}
    evt = extract_danmu_msg(data, ts=123.5)
    assert evt["type"] == "chat"
    assert evt["who"] == "小明"
    assert evt["text"] == "你好"
    assert evt["user_id"] == "42"
    assert evt["native_id"] == "998877"
    assert evt["priority"] == PRIORITY_CHAT == 3
    assert evt["ts"] == 123.5


def test_extract_danmu_msg_real_top_level_shape():
    # 真实 WS 报文：cmd 与 info 同级，没有 data 包裹
    msg = {"cmd": "DANMU_MSG", "dm_v2": "", "info": _danmu_info(31, "真实用户", "外星人甜")}
    events = extract_events(msg, ts=6.0)
    assert len(events) == 1
    assert events[0]["type"] == "chat"
    assert events[0]["who"] == "真实用户"
    assert events[0]["text"] == "外星人甜"
    assert events[0]["user_id"] == "31"
    assert events[0]["priority"] == 3


def test_extract_danmu_msg_native_id_from_msg_id_and_cmd_suffix():
    data = {"info": _danmu_info(), "msg_id": "555"}
    events = extract_events({"cmd": "DANMU_MSG:4:0:2:2:2:0", "data": data}, ts=1.0)
    assert len(events) == 1
    assert events[0]["native_id"] == "555"
    # 缺字段/空文本不产出
    assert extract_danmu_msg({"info": [[], "x"]}) is None
    assert extract_danmu_msg({"info": _danmu_info(text="")}) is None


def test_extract_super_chat():
    msg = {"cmd": "SUPER_CHAT_MESSAGE", "data": {
        "message_id": "9001",
        "data": {
            "message": "醒目留言内容",
            "user_info": {"uname": "土豪", "uid": 888},
        },
    }}
    evt = extract_super_chat(msg, ts=2.0)
    assert evt["type"] == "superchat"
    assert evt["who"] == "土豪"
    assert evt["text"] == "醒目留言内容"
    assert evt["user_id"] == "888"
    assert evt["native_id"] == "9001"
    assert evt["priority"] == PRIORITY_SUPERCHAT == 5


def test_extract_interact_old_and_v2_pb():
    old = {"cmd": "INTERACT_WORD", "data": {"data": {
        "uid": 7, "uname": "路人", "msg_type": 2}}}
    evts = extract_events(old, ts=3.0)
    assert len(evts) == 1
    assert evts[0]["type"] == "follow"
    assert evts[0]["who"] == "路人"
    assert evts[0]["user_id"] == "7"
    assert evts[0]["priority"] == 1

    # 构造最小 pb：1=uid(varint) 2=uname(bytes) 5=msg_type(varint)
    def varint(v):
        out = bytearray()
        while True:
            b = v & 0x7F
            v >>= 7
            if v:
                out.append(b | 0x80)
            else:
                out.append(b)
                return bytes(out)
    name = "舰长观众".encode("utf-8")
    pb = b"".join([
        b"\x08" + varint(99),
        b"\x12" + varint(len(name)) + name,
        b"\x28" + varint(1),
    ])
    v2 = {"cmd": "INTERACT_WORD_V2", "data": {"data": {
        "pb": base64.b64encode(pb).decode("ascii")}}}
    evts2 = extract_events(v2, ts=4.0)
    assert len(evts2) == 1
    assert evts2[0]["type"] == "enter"
    assert evts2[0]["who"] == "舰长观众"
    assert evts2[0]["user_id"] == "99"
    assert extract_interact({"cmd": "INTERACT_WORD", "data": {"data": {}}}) is None


def test_extract_gift_and_guard_only_type():
    gift = extract_events({"cmd": "SEND_GIFT_V2", "data": {"message_id": "g1"}})
    guard = extract_events({"cmd": "GUARD_BUY", "data": {"message_id": "b1"}})
    assert [e["type"] for e in gift] == ["gift"]
    assert [e["type"] for e in guard] == ["guard"]
    assert gift[0]["who"] == "" and gift[0]["text"] == ""
    assert gift[0]["priority"] == 4
    assert extract_events({"cmd": "UNKNOWN_CMD", "data": {}}) == []


def test_evt_contract_keys():
    evt = extract_danmu_msg({"info": _danmu_info()}, ts=5.0)
    assert set(evt) == {"type", "who", "text", "ts", "user_id", "native_id", "priority"}


# ---------------------------------------------------------------- 退避 / 生命周期

def test_backoff_sequence_and_reset():
    b = Backoff(initial=3.0, factor=1.5, max_delay=60.0)
    seq = [b.next() for _ in range(9)]
    assert seq[:5] == [3.0, 4.5, 6.75, 10.125, 15.1875]
    assert seq[-1] == 60.0
    assert all(v <= 60.0 for v in seq)
    b.reset()
    assert b.next() == 3.0


class _Msg:
    def __init__(self, data=None, type_name="BINARY"):
        self.type = type("_T", (), {"name": type_name})
        self.data = data


def _binary_frame(packet_bytes):
    return _Msg(packet_bytes, "BINARY")


def _close_frame():
    return _Msg(None, "CLOSE")


class _FakeWS:
    def __init__(self, frames=(), block_after=True):
        self.sent = []
        self.auth_payload = None
        self._frames = list(frames)
        self._block = block_after
        self.closed = False

    async def send_bytes(self, data):
        self.sent.append(data)
        op = struct.unpack(">IHHII", data[:HEADER_SIZE])[3]
        if op == OP_AUTH:
            self.auth_payload = json.loads(data[HEADER_SIZE:].decode("utf-8"))

    async def receive(self):
        if self._frames:
            frame = self._frames.pop(0)
            if isinstance(frame, BaseException):
                raise frame
            return frame
        if self._block:
            await asyncio.Event().wait()
        raise ConnectionError("closed")


def _make_source(on_event=None, **kwargs):
    logs = []
    events = on_event if on_event is not None else logs.append  # 不该单用，测试自行传
    source = DanmakuSource(on_event=events, log=logs.append, **kwargs)
    return source, logs


def _install_fakes(source, conf, ws_holder, frames=(), block_after=True):
    async def fake_fetch(room_id):
        return conf

    def fake_open(conf_arg):
        @asynccontextmanager
        async def cm():
            ws = _FakeWS(list(frames), block_after=block_after)
            ws_holder.append(ws)
            try:
                yield ws
            finally:
                ws.closed = True
        return cm()

    source._fetch_conf = fake_fetch
    source._open_ws = fake_open


def _wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def test_reconnect_backoff_sequence_with_fake_connection():
    conf = RoomConf(room_id=100, token="t", host="h", port=443)
    holder = []
    source, logs = _make_source(on_event=lambda e: None,
                                idle_timeout=90.0, backoff_initial=3.0)
    _install_fakes(source, conf, holder, frames=[ConnectionError("drop")] * 10,
                   block_after=False)
    delays = []

    async def fake_sleep(delay):
        delays.append(delay)
        if len(delays) >= 3:
            source._stop.set()
        await asyncio.sleep(0)

    source._sleep = fake_sleep
    source.start({"room_id": 100})
    assert source._thread is not None
    source._thread.join(timeout=8.0)
    assert not source._thread.is_alive()
    assert delays == [3.0, 4.5, 6.75]
    assert len(holder) >= 3
    # 每次连接都发了 op=7 鉴权包，字段符合契约
    assert holder[0].auth_payload == {
        "uid": 0, "roomid": 100, "protover": 2,
        "platform": "web", "type": 2, "key": "t",
    }
    assert all(ws.closed for ws in holder)


def test_idle_timeout_uses_injected_clock():
    conf = RoomConf(room_id=200, token="t", host="h", port=443)
    holder = []
    ticks = iter([0.0, 100.0, 200.0, 300.0, 400.0, 500.0])
    source, logs = _make_source(on_event=lambda e: None, idle_timeout=90.0,
                                clock=lambda: next(ticks, 999.0))
    _install_fakes(source, conf, holder, frames=[], block_after=True)
    delays = []

    async def fake_sleep(delay):
        delays.append(delay)
        source._stop.set()

    source._sleep = fake_sleep
    source.start(200)
    source._thread.join(timeout=8.0)
    assert not source._thread.is_alive()
    # clock 第一次取值作 last_data=0，第二次 100 → 90 秒无数据判假活
    assert delays == [3.0]
    assert any("假活" in line for line in logs)
    assert holder and holder[0].closed


def test_stop_is_idempotent_and_closes_ws():
    conf = RoomConf(room_id=300, token="t", host="h", port=443)
    holder = []
    events = []

    source, logs = _make_source(on_event=events.append)
    # 先发鉴权回包，之后 receive 永久阻塞等 stop 取消
    auth_ok = pack_packet(OP_AUTH_REPLY, b"", ver=1)
    _install_fakes(source, conf, holder, frames=[_binary_frame(auth_ok)], block_after=True)
    source.start({"room_id": 300})
    assert _wait_until(lambda: bool(holder) and source.connected)
    source.stop()
    source.stop()
    assert not source.running
    assert holder[0].closed
    # 未启动过也可安全 stop
    fresh, _ = _make_source(on_event=lambda e: None)
    fresh.stop()
    fresh.stop()


def test_on_event_enqueues_only_and_callback_error_isolated():
    import queue
    conf = RoomConf(room_id=400, token="t", host="h", port=443)
    holder = []
    q = queue.Queue()
    calls = {"n": 0}

    def on_event(evt):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("回调炸了也不能断采集")
        q.put(evt)

    source, logs = _make_source(on_event=on_event)
    msg1 = {"cmd": "DANMU_MSG", "data": {"info": _danmu_info(1, "甲", "第一条")}}
    msg2 = {"cmd": "DANMU_MSG", "data": {"info": _danmu_info(2, "乙", "第二条")}}
    inner = (pack_packet(OP_SEND_SMS, json.dumps(msg1).encode("utf-8"), ver=0)
             + pack_packet(OP_SEND_SMS, json.dumps(msg2).encode("utf-8"), ver=0))
    zlib_frame = pack_packet(OP_SEND_SMS, zlib.compress(inner), ver=2)
    frames = [_binary_frame(pack_packet(OP_AUTH_REPLY, b"", ver=1)),
              _binary_frame(zlib_frame)]
    _install_fakes(source, conf, holder, frames=frames, block_after=True)
    source.start({"room_id": 400})
    assert _wait_until(lambda: calls["n"] >= 2)
    evt = q.get(timeout=2.0)
    assert evt["type"] == "chat"
    assert evt["who"] == "乙"
    assert evt["text"] == "第二条"
    assert evt["priority"] == 3
    assert "回调" in " ".join(logs) or any("on_event" in line for line in logs)
    source.stop()
    assert not source.running


def test_heartbeat_sent_after_interval():
    conf = RoomConf(room_id=500, token="t", host="h", port=443)
    holder = []
    source, logs = _make_source(on_event=lambda e: None, heartbeat_interval=0.02)
    _install_fakes(source, conf, holder, frames=[], block_after=True)
    source.start({"room_id": 500})
    assert _wait_until(lambda: bool(holder) and any(
        struct.unpack(">IHHII", raw[:HEADER_SIZE])[3] == OP_HEARTBEAT
        for raw in holder[0].sent))
    source.stop()
    assert not source.running
    hb_raw = [raw for raw in holder[0].sent
              if struct.unpack(">IHHII", raw[:HEADER_SIZE])[3] == OP_HEARTBEAT][0]
    assert hb_raw[16:] == b"[object Object]"


def test_ws_close_frame_triggers_reconnect():
    conf = RoomConf(room_id=600, token="t", host="h", port=443)
    holder = []
    source, logs = _make_source(on_event=lambda e: None)
    _install_fakes(source, conf, holder, frames=[_close_frame()], block_after=False)
    delays = []

    async def fake_sleep(delay):
        delays.append(delay)
        source._stop.set()

    source._sleep = fake_sleep
    source.start(600)
    source._thread.join(timeout=8.0)
    assert not source._thread.is_alive()
    assert delays == [3.0]


def test_auth_reply_code_parsing():
    from realtime_voice_chat.danmaku_source import _auth_reply_code

    assert _auth_reply_code(b"") is None
    assert _auth_reply_code(b"not-json") is None
    assert _auth_reply_code(b'{"foo": 1}') is None
    assert _auth_reply_code(b'{"code": 0}') == 0
    assert _auth_reply_code(b'{"code": -101, "message": "bad"}') == -101


def test_auth_reply_code_zero_marks_connected():
    conf = RoomConf(room_id=700, token="t", host="h", port=443)
    holder = []
    source, logs = _make_source(on_event=lambda e: None)
    frames = [_binary_frame(pack_packet(OP_AUTH_REPLY, b'{"code":0}', ver=1))]
    _install_fakes(source, conf, holder, frames=frames, block_after=True)
    source.start({"room_id": 700})
    assert _wait_until(lambda: source.connected)
    source.stop()
    assert not source.connected


def test_auth_reply_nonzero_code_not_connected_and_keeps_backoff():
    conf = RoomConf(room_id=701, token="t", host="h", port=443)
    holder = []
    source, logs = _make_source(on_event=lambda e: None,
                                backoff_initial=3.0, backoff_factor=1.5)
    frames = [_binary_frame(pack_packet(
        OP_AUTH_REPLY, b'{"code":-101,"message":"bad"}', ver=1))]
    _install_fakes(source, conf, holder, frames=frames, block_after=False)
    delays = []

    async def fake_sleep(delay):
        delays.append(delay)
        if len(delays) >= 2:
            source._stop.set()

    source._sleep = fake_sleep
    source.start({"room_id": 701})
    source._thread.join(timeout=8.0)
    assert not source._thread.is_alive()
    assert delays == [3.0, 4.5]
    assert source.connected is False
    assert any("鉴权失败" in line for line in logs)


def test_auth_reply_unknown_body_stays_compatible():
    conf = RoomConf(room_id=702, token="t", host="h", port=443)
    holder = []
    source, logs = _make_source(on_event=lambda e: None)
    frames = [_binary_frame(pack_packet(OP_AUTH_REPLY, b"not-json", ver=1))]
    _install_fakes(source, conf, holder, frames=frames, block_after=True)
    source.start({"room_id": 702})
    assert _wait_until(lambda: source.connected)
    source.stop()


def test_restart_after_stop_timeout_isolates_old_thread():
    conf = RoomConf(room_id=800, token="t", host="h", port=443)
    holder = []
    entered = threading.Event()
    release = threading.Event()
    calls = {"n": 0}

    async def fake_fetch(room_id, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            entered.set()
            while not release.is_set():
                try:
                    await asyncio.sleep(0.01)
                except asyncio.CancelledError:
                    continue
        return conf

    auth_ok = _binary_frame(pack_packet(OP_AUTH_REPLY, b'{"code":0}', ver=1))

    def fake_open(conf_arg):
        @asynccontextmanager
        async def cm():
            ws = _FakeWS([auth_ok], block_after=True)
            holder.append(ws)
            try:
                yield ws
            finally:
                ws.closed = True
        return cm()

    source, logs = _make_source(on_event=lambda e: None)
    source._fetch_conf = fake_fetch
    source._open_ws = fake_open
    source.start({"room_id": 800})
    assert entered.wait(timeout=3.0)
    old_thread = source._thread
    old_stop = source._stop
    source.stop(timeout=0.05)
    assert old_thread.is_alive()

    source.start({"room_id": 800})
    new_thread = source._thread
    new_stop = source._stop
    assert new_thread is not old_thread
    assert new_stop is not old_stop and old_stop.is_set()
    assert _wait_until(lambda: source.connected)
    new_loop = source._loop
    new_task = source._main_task
    assert new_loop is not None and new_task is not None

    release.set()
    old_thread.join(timeout=3.0)
    assert not old_thread.is_alive()
    assert source._loop is new_loop
    assert source._main_task is new_task
    assert source.connected is True
    assert new_thread.is_alive()

    source.stop()
    assert not source.running


def test_douyin_restart_after_stop_timeout_isolates_old_thread():
    entered = threading.Event()
    release = threading.Event()
    attempts = {"n": 0}
    holder = []

    class _WS:
        def __init__(self):
            self.closed = False

        async def send_str(self, text):
            return None

        async def receive(self):
            await asyncio.Event().wait()

    @asynccontextmanager
    async def fake_open(base_url, live_id):
        attempts["n"] += 1
        if attempts["n"] == 1:
            entered.set()
            while not release.is_set():
                try:
                    await asyncio.sleep(0.01)
                except asyncio.CancelledError:
                    continue
        ws = _WS()
        holder.append(ws)
        try:
            yield ws
        finally:
            ws.closed = True

    adapter = DouyinAdapter(on_event=lambda e: None, log=lambda m: None)
    adapter._open_ws = fake_open
    adapter.start({"live_id": "123"})
    assert entered.wait(timeout=3.0)
    old_thread = adapter._thread
    old_stop = adapter._stop
    adapter.stop(timeout=0.05)
    assert old_thread.is_alive()

    adapter.start({"live_id": "123"})
    new_thread = adapter._thread
    new_stop = adapter._stop
    assert new_thread is not old_thread
    assert new_stop is not old_stop and old_stop.is_set()
    assert _wait_until(lambda: adapter.connected)
    new_loop = adapter._loop
    new_task = adapter._main_task
    assert new_loop is not None and new_task is not None

    release.set()
    old_thread.join(timeout=3.0)
    assert not old_thread.is_alive()
    assert adapter._loop is new_loop
    assert adapter._main_task is new_task
    assert adapter.connected is True
    assert new_thread.is_alive()

    adapter.stop()
    assert not adapter.running


# 纯逻辑核心层（无 Qt）：快门禁 pytest -m core（2026-12-18 分层）
pytestmark = pytest.mark.core
