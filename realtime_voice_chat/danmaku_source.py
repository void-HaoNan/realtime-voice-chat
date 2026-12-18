# -*- coding: utf-8 -*-
"""B站直播弹幕轻客户端（零新依赖：aiohttp WS + stdlib）。

契约（WORK-PACKAGES §0）：
    DanmakuSource.start(cfg) / stop(); on_event(evt)
    evt = {type, who, text, ts, user_id, native_id, priority}

实现要点：
- 房间信息先试旧版 `room/v1/Danmu/getConf`（返回 token + host_list，免签名）；
  失败（HTTP 非 200 / code 非 0）再走 `xlive/web-room/v1/index/getDanmuInfo`，
  需 WBI 签名（nav 取 img_key/sub_key → 固定重排表 → md5）。短号先由
  `room/v1/Room/get_info` 解析成真实房间号。
- WS 鉴权 op=7 请求 protover=2（zlib，stdlib 可解），不引 brotli；
  收到 ver=3 的 brotli 包只记日志跳过（服务端不会在 protover=2 时发）。
- 心跳 op=2 每 30s；op=8 鉴权成功；op=5 为消息包；op=3 心跳回包。
- 包格式：16 字节大端头（总长 4 / 头长 2 / ver 2 / op 4 / 序号 4）。
- 消息提取：DANMU_MSG→chat(priority=3)；SUPER_CHAT_MESSAGE→superchat(5)；
  SEND_GIFT_V2→gift(4)：纯 stdlib varint 解 pb 取昵称/礼物名/数量（礼物块
  字段号不固定，按「1=id、2=短字符串」自动找；解不出降级为类型事件不崩）；
  GUARD_BUY→guard(4)：解 username/guard_level 得总督/提督/舰长名；
  INTERACT_WORD(_V2)→enter/follow/share(1)。
- daemon 线程跑独立 asyncio 事件循环；断线退避 3s×1.5 上限 60s；
  90s 无任何数据判假活重连；stop 取消任务并关闭 WS（幂等）。
- on_event 在工作线程里调用，回调自身应只投队列、不做重活。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import struct
import threading
import time
import urllib.parse
import zlib
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Callable

import aiohttp

#: 包 op 常量
OP_HEARTBEAT = 2
OP_HEARTBEAT_REPLY = 3
OP_SEND_SMS = 5
OP_AUTH = 7
OP_AUTH_REPLY = 8

#: 头部：总长(uint32) / 头长(uint16) / 协议版本(uint16) / 操作码(uint32) / 序号(uint32)
#: 实测与参考库一致：>IHHII，16 字节（不是 4 个 uint32）
HEADER_SIZE = 16
_HEADER = struct.Struct(">IHHII")

#: 事件优先级（chat=3、superchat=5 照参考 policy 档位）
PRIORITY_ENTER = 1
PRIORITY_CHAT = 3
PRIORITY_GIFT = 4
PRIORITY_SUPERCHAT = 5

#: WBI 固定重排表（公开算法）
MIXIN_KEY_ENC_TAB = (
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
)

_API_GET_INFO = "https://api.live.bilibili.com/room/v1/Room/get_info?room_id={room_id}"
_API_GET_CONF = "https://api.live.bilibili.com/room/v1/Danmu/getConf?room_id={room_id}"
_API_GET_DANMU_INFO = "https://api.live.bilibili.com/xlive/web-room/v1/index/getDanmuInfo"
_API_NAV = "https://api.bilibili.com/x/web-interface/nav"

_HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Referer": "https://live.bilibili.com/",
    "Origin": "https://live.bilibili.com",
}


class DanmakuUnsupported(Exception):
    """服务端下发了本客户端不支持的压缩/格式（如 brotli ver=3）。"""


class ConfFetchError(RuntimeError):
    """两条房间信息通道都拿不到 token。"""


@dataclass(frozen=True)
class RoomConf:
    room_id: int
    token: str
    host: str
    port: int = 443


# ---------------------------------------------------------------- 包编解码纯函数

def pack_packet(op: int, body: bytes = b"", ver: int = 1, seq: int = 1) -> bytes:
    """按 16 字节大端头封包（总长/头长 16/版本/op/序号）。"""
    return _HEADER.pack(HEADER_SIZE + len(body), HEADER_SIZE, ver, op, seq) + body


def split_packets(buf: bytes) -> tuple[list[tuple[int, int, bytes]], bytes]:
    """从字节流拆出完整包 [(ver, op, body)] 与未收全的剩余字节。"""
    packets: list[tuple[int, int, bytes]] = []
    pos = 0
    total_len = len(buf)
    while total_len - pos >= HEADER_SIZE:
        pkt_len, hdr_len, ver, op, _seq = _HEADER.unpack_from(buf, pos)
        if pkt_len < HEADER_SIZE or hdr_len < HEADER_SIZE or hdr_len > pkt_len:
            # 坏包：无法定位下一包边界，丢弃可读部分
            return packets, b""
        if pos + pkt_len > total_len:
            break
        packets.append((ver, op, buf[pos + hdr_len:pos + pkt_len]))
        pos += pkt_len
    return packets, buf[pos:]


def decompress_body(ver: int, body: bytes) -> bytes:
    """按协议版本解包体：ver=2 为 zlib，ver=0/1 明文，ver=3 brotli（未支持）。"""
    if ver == 2:
        return zlib.decompress(body)
    if ver in (0, 1):
        return body
    raise DanmakuUnsupported(f"unsupported protover: {ver}")


def parse_message_frame(ver: int, body: bytes) -> list[dict[str, Any]]:
    """解码一个 op=5 消息包的 body，返回其中的 JSON 消息列表。

    ver=2 时包体是 zlib 压缩的内层包序列（内层仍带 16 字节头，ver 通常为 0）；
    ver=0/1 时包体直接是 JSON。不支持的 ver（如 brotli ver=3）抛 DanmakuUnsupported。
    """
    payload = decompress_body(ver, body)
    if ver == 2:
        # 外层已解压；内层包体直接是明文 JSON（内层 ver 字段保留原值，不能再解一次）
        inner_packets, _ = split_packets(payload)
        inner_bodies = [inner_body for _iv, _io, inner_body in inner_packets]
    else:
        inner_bodies = [payload]
    messages: list[dict[str, Any]] = []
    for raw in inner_bodies:
        try:
            obj = json.loads(raw.decode("utf-8", "ignore"))
        except ValueError:
            continue
        if isinstance(obj, dict):
            messages.append(obj)
    return messages


def parse_messages(buf: bytes) -> tuple[list[dict[str, Any]], bytes]:
    """拆包 + 只取 op=5 消息包解析；返回 (消息 dict 列表, 剩余字节)。

    非 op=5 的包（心跳回包 op=3、鉴权回包 op=8）跳过；坏包/不支持的压缩跳过，
    避免一条坏包断整条连接。
    """
    packets, remain = split_packets(buf)
    messages: list[dict[str, Any]] = []
    for ver, op, body in packets:
        if op != OP_SEND_SMS:
            continue
        try:
            messages.extend(parse_message_frame(ver, body))
        except (DanmakuUnsupported, zlib.error):
            continue
    return messages, remain


def build_auth_payload(room_id: int, token: str, *, uid: int = 0,
                       buvid3: str = "") -> dict[str, Any]:
    """op=7 鉴权包 JSON；protover=2 让服务端发 zlib 压缩包。

    匿名（uid=0 且 buvid3 空）时字段与改动前逐位相同；带 cookie 时补 uid/buvid3。
    """
    payload: dict[str, Any] = {
        "uid": int(uid or 0),
        "roomid": int(room_id),
        "protover": 2,
        "platform": "web",
        "type": 2,
        "key": token,
    }
    if buvid3:
        payload["buvid3"] = str(buvid3)
    return payload


def parse_cookie_header(cookie: str) -> dict[str, str]:
    """Cookie 头字符串 → dict（只做简单 name=value 切分）。"""
    out: dict[str, str] = {}
    for part in str(cookie or "").split(";"):
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        if name:
            out[name] = value.strip()
    return out


def cookie_identity(cookie: str) -> tuple[int, str]:
    """从 Cookie 头取 WS 鉴权身份：uid（DedeUserID）+ buvid3；匿名返回 (0, "")。"""
    values = parse_cookie_header(cookie)
    try:
        uid = int(str(values.get("DedeUserID") or "0").strip() or 0)
    except (TypeError, ValueError):
        uid = 0
    if uid < 0:
        uid = 0
    return uid, str(values.get("buvid3") or "").strip()


def http_headers(cookie: str = "") -> dict[str, str]:
    """请求头：匿名不带 Cookie；有 cookie 时附加 Cookie 头。"""
    headers = dict(_HTTP_HEADERS)
    text = str(cookie or "").strip()
    if text:
        headers["Cookie"] = text
    return headers


# ---------------------------------------------------------------- WBI 签名

def mixin_key(img_key: str, sub_key: str) -> str:
    """从 img_key+sub_key 按固定表重排取前 32 位。"""
    raw = img_key + sub_key
    return "".join(raw[i] for i in MIXIN_KEY_ENC_TAB if i < len(raw))[:32]


def sign_wbi(params: dict[str, Any], img_key: str, sub_key: str,
             *, wts: int | None = None) -> dict[str, Any]:
    """给查询参数加 wts 与 w_rid（md5(query + mixin_key)）。"""
    mixed = mixin_key(img_key, sub_key)
    stamped = dict(params)
    stamped["wts"] = int(wts if wts is not None else time.time())
    items = sorted(stamped.items())
    filtered = [
        (k, "".join(ch for ch in str(v) if ch not in "!'()*"))
        for k, v in items
    ]
    query = urllib.parse.urlencode(filtered)
    w_rid = hashlib.md5((query + mixed).encode("utf-8")).hexdigest()
    result = dict(filtered)
    result["w_rid"] = w_rid
    return result


def _key_from_url(url: str) -> str:
    """从 WBI 图片 URL 取文件名（去扩展名）作为 key。"""
    name = str(url).rsplit("/", 1)[-1]
    return name.split(".", 1)[0]


# ---------------------------------------------------------------- 房间信息

def parse_get_info_room_id(payload: dict[str, Any], fallback: int) -> int:
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, dict):
        try:
            real = int(data.get("room_id") or 0)
        except (TypeError, ValueError):
            real = 0
        if real > 0:
            return real
    return fallback


def parse_conf_payload(payload: dict[str, Any], room_id: int) -> RoomConf:
    """解析 getConf / getDanmuInfo 的响应（两者 data 结构相同）。"""
    if not isinstance(payload, dict) or int(payload.get("code", -1)) != 0:
        code = payload.get("code") if isinstance(payload, dict) else None
        msg = payload.get("message") if isinstance(payload, dict) else ""
        raise ConfFetchError(f"conf code={code} message={msg}")
    data = payload.get("data") or {}
    token = str(data.get("token") or "")
    # getDanmuInfo 返回 host_list；旧版 getConf 实测只给 host_server_list（没有 host_list）
    hosts = data.get("host_list") or data.get("host_server_list") or []
    if not token or not hosts:
        raise ConfFetchError("conf 缺少 token 或 host_list")
    first = hosts[0] if isinstance(hosts[0], dict) else {}
    host = str(first.get("host") or "")
    try:
        port = int(first.get("wss_port") or 443)
    except (TypeError, ValueError):
        port = 443
    if not host:
        raise ConfFetchError("conf 缺少 host")
    return RoomConf(room_id=int(room_id), token=token, host=host, port=port)


async def _get_json(session: aiohttp.ClientSession, url: str,
                    params: dict[str, Any] | None = None,
                    headers: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    async with session.get(url, params=params, headers=headers or _HTTP_HEADERS) as resp:
        status = int(resp.status)
        text = await resp.text()
    try:
        payload = json.loads(text)
    except ValueError:
        payload = {}
    return status, payload if isinstance(payload, dict) else {}


async def resolve_real_room_id(session: aiohttp.ClientSession, room_id: int,
                               *, cookie: str = "") -> int:
    """短号→真实房间号；接口失败时退回原值。"""
    try:
        status, payload = await _get_json(
            session, _API_GET_INFO.format(room_id=int(room_id)),
            headers=http_headers(cookie))
    except Exception:
        return int(room_id)
    if status != 200:
        return int(room_id)
    return parse_get_info_room_id(payload, int(room_id))


async def fetch_conf_with_session(session: aiohttp.ClientSession,
                                  room_id: int, *, cookie: str = "") -> RoomConf:
    """先 getConf（免签名），失败再 getDanmuInfo（WBI 签名）。"""
    headers = http_headers(cookie)
    real_id = await resolve_real_room_id(session, room_id, cookie=cookie)
    errors: list[str] = []

    # 1) 旧版 getConf
    try:
        status, payload = await _get_json(
            session, _API_GET_CONF.format(room_id=real_id), headers=headers)
        if status == 200:
            return parse_conf_payload(payload, real_id)
        errors.append(f"getConf http={status} code={payload.get('code')}")
    except ConfFetchError as exc:
        errors.append(f"getConf {exc}")
    except Exception as exc:  # noqa: BLE001 - 网络异常转下一条通道
        errors.append(f"getConf {type(exc).__name__}")

    # 2) 新版 getDanmuInfo（WBI 签名）
    try:
        nav_status, nav = await _get_json(session, _API_NAV, headers=headers)
        wbi = (nav.get("data") or {}).get("wbi_img") if isinstance(nav, dict) else None
        if nav_status != 200 or not isinstance(wbi, dict):
            raise ConfFetchError(f"nav http={nav_status} code={nav.get('code')}")
        img_key = _key_from_url(wbi.get("img_url") or "")
        sub_key = _key_from_url(wbi.get("sub_url") or "")
        if not img_key or not sub_key:
            raise ConfFetchError("nav 缺少 wbi_img key")
        signed = sign_wbi({"id": real_id, "type": 0}, img_key, sub_key)
        status, payload = await _get_json(
            session, _API_GET_DANMU_INFO, params=signed, headers=headers)
        if status != 200:
            errors.append(f"getDanmuInfo http={status} code={payload.get('code')}")
        else:
            return parse_conf_payload(payload, real_id)
    except ConfFetchError as exc:
        errors.append(f"getDanmuInfo {exc}")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"getDanmuInfo {type(exc).__name__}")

    raise ConfFetchError("；".join(errors) or "房间信息获取失败")


async def fetch_room_conf(room_id: int, *, timeout: float = 10.0,
                          cookie: str = "") -> RoomConf:
    """对外入口：自建 aiohttp 会话（trust_env 走系统代理）。"""
    client_timeout = aiohttp.ClientTimeout(total=timeout)
    async with aiohttp.ClientSession(timeout=client_timeout, trust_env=True) as session:
        return await fetch_conf_with_session(session, room_id, cookie=cookie)


@asynccontextmanager
async def open_danmaku_ws(conf: RoomConf, *, timeout: float = 10.0,
                          cookie: str = ""):
    """打开弹幕 WS（wss://host:port/sub）。

    WS 建连后总超时会掐断长连接，所以会话只保留 sock_connect 超时。
    """
    url = f"wss://{conf.host}:{conf.port}/sub"
    client_timeout = aiohttp.ClientTimeout(total=None, sock_connect=timeout)
    headers = http_headers(cookie)
    async with aiohttp.ClientSession(timeout=client_timeout, trust_env=True) as session:
        async with session.ws_connect(
                url, headers=headers, heartbeat=None,
                max_msg_size=0, autoping=True) as ws:
            yield ws


# ---------------------------------------------------------------- 消息提取

def _native_id_of(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    for key in ("msg_id", "message_id"):
        value = str(data.get(key) or "").strip()
        if value and value != "0":
            return value
    return ""


def _danmaku_native_id(info: list[Any], data: dict[str, Any]) -> str:
    direct = _native_id_of(data)
    if not direct and isinstance(data.get("data"), dict):
        direct = _native_id_of(data["data"])
    if direct:
        return direct
    try:
        extra_block = info[0][15]
    except (IndexError, TypeError):
        return ""
    if isinstance(extra_block, dict):
        found = _native_id_of(extra_block)
        if found:
            return found
        raw_extra = extra_block.get("extra")
        if isinstance(raw_extra, str) and raw_extra:
            try:
                parsed = json.loads(raw_extra)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                return _native_id_of(parsed)
    return ""


def _event(kind: str, *, who: str = "", text: str = "", user_id: str = "",
           native_id: str = "", priority: int, ts: float | None = None,
           **extra: Any) -> dict[str, Any]:
    evt = {
        "type": kind,
        "who": who,
        "text": text,
        "ts": time.time() if ts is None else float(ts),
        "user_id": user_id,
        "native_id": native_id,
        "priority": priority,
    }
    evt.update(extra)
    return evt


def extract_danmu_msg(data: dict[str, Any], *, ts: float | None = None) -> dict[str, Any] | None:
    # 真实 WS 报文里 DANMU_MSG 的 info 在顶层（没有 data 包裹）；兼容 data.info 形态
    info = data.get("info")
    if not isinstance(info, list):
        inner = data.get("data")
        info = inner.get("info") if isinstance(inner, dict) else None
    if not isinstance(info, list):
        return None
    try:
        text = str(info[1])
        user = info[2]
        who = str(user[1])
        user_id = str(user[0])
    except (IndexError, TypeError):
        return None
    if not text or not who:
        return None
    return _event("chat", who=who, text=text, user_id=user_id,
                  native_id=_danmaku_native_id(info, data),
                  priority=PRIORITY_CHAT, ts=ts)


def extract_super_chat(data: dict[str, Any], *, ts: float | None = None) -> dict[str, Any] | None:
    message = data.get("data") if isinstance(data, dict) else None
    chat = message.get("data") if isinstance(message, dict) else None
    if not isinstance(chat, dict):
        chat = message if isinstance(message, dict) else {}
    user = chat.get("user_info") or {}
    who = str(user.get("uname") or "")
    if not who:
        return None
    native_id = _native_id_of(chat) or _native_id_of(message) or _native_id_of(data)
    return _event("superchat", who=who, text=str(chat.get("message") or ""),
                  user_id=str(user.get("uid") or ""), native_id=native_id,
                  priority=PRIORITY_SUPERCHAT, ts=ts)


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7


def pb_map(blob: bytes) -> dict[int, Any]:
    """最小 protobuf 一层解码（字段号→varint/bytes）；仅供 INTERACT_WORD_V2 取昵称。"""
    out: dict[int, Any] = {}
    pos = 0
    size = len(blob)
    while pos < size:
        try:
            key, pos = _read_varint(blob, pos)
            field, wire = key >> 3, key & 7
            if wire == 0:
                out[field], pos = _read_varint(blob, pos)
            elif wire == 2:
                length, pos = _read_varint(blob, pos)
                out[field] = blob[pos:pos + length]
                pos += length
            elif wire == 5:
                out[field] = blob[pos:pos + 4]
                pos += 4
            elif wire == 1:
                out[field] = blob[pos:pos + 8]
                pos += 8
            else:
                break
        except (IndexError, KeyError):
            break
    return out


def _pb_text(value: Any) -> str:
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return ""
    return ""


def _pb_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def pick_gift_block(top: dict[int, Any]) -> dict[int, Any]:
    """从 SEND_GIFT_V2 顶层 pb 找礼物块：字段号不固定（打call 6/人气票 10）。

    统一规则：嵌套消息里 1 号是 id（varint）、2 号是短字符串礼物名。
    """
    for field in (6, 10, 11, 13, 15, 9):
        block = top.get(field)
        if not isinstance(block, bytes):
            continue
        nested = pb_map(block)
        name = _pb_text(nested.get(2))
        if name and 1 <= len(name) <= 20 and 1 in nested:
            return nested
    for field in sorted(top):
        block = top.get(field)
        if not isinstance(block, bytes):
            continue
        nested = pb_map(block)
        name = _pb_text(nested.get(2))
        if name and 1 <= len(name) <= 20 and 1 in nested:
            return nested
    return {}


def _message_body(msg: dict[str, Any]) -> dict[str, Any]:
    """取消息体：data.data 优先（真实 SEND_GIFT_V2/GUARD_BUY 的 pb/字段在里层）。"""
    data = msg.get("data") if isinstance(msg, dict) else None
    if not isinstance(data, dict):
        return {}
    body = data.get("data")
    return body if isinstance(body, dict) else data


def extract_gift_v2(msg: dict[str, Any], *, ts: float | None = None) -> dict[str, Any]:
    """SEND_GIFT_V2：纯 stdlib 解 pb（1=uid、2=昵称、礼物块=id/名称/数量）。

    解不出（无 pb/坏 base64/坏 pb/无昵称）时降级为类型事件（who/text 空），不抛异常。
    """
    data = msg.get("data") if isinstance(msg, dict) else None
    body = _message_body(msg if isinstance(msg, dict) else {})
    native_id = _native_id_of(data if isinstance(data, dict) else {}) or _native_id_of(msg)
    raw = body.get("pb") if isinstance(body, dict) else None
    who = ""
    uid = ""
    gift_name = ""
    count = 1
    if isinstance(raw, (str, bytes, bytearray)) and raw:
        try:
            blob = base64.b64decode(raw) if isinstance(raw, str) else bytes(raw)
            top = pb_map(blob)
            who = _pb_text(top.get(2))
            uid_value = _pb_int(top.get(1))
            uid = str(uid_value) if uid_value else ""
            gift = pick_gift_block(top)
            if gift:
                gift_name = _pb_text(gift.get(2))
                count = max(1, _pb_int(gift.get(3), 1))
        except Exception:  # noqa: BLE001 - 坏礼物包降级为类型事件
            who, uid, gift_name, count = "", "", "", 1
    if not who:
        return _event("gift", native_id=native_id, priority=PRIORITY_GIFT, ts=ts)
    gift_name = gift_name or "礼物"
    count = max(1, int(count))
    return _event("gift", who=who, text=f"{who} 送了 {gift_name}×{count}",
                  user_id=uid, native_id=native_id, priority=PRIORITY_GIFT, ts=ts,
                  gift=gift_name, count=count)


def extract_guard_buy(msg: dict[str, Any], *, ts: float | None = None) -> dict[str, Any]:
    """GUARD_BUY：解 username/guard_level/num → 总督/提督/舰长；缺昵称降级。"""
    data = msg.get("data") if isinstance(msg, dict) else None
    body = _message_body(msg if isinstance(msg, dict) else {})
    native_id = _native_id_of(data if isinstance(data, dict) else {}) or _native_id_of(msg)
    who = str(body.get("username") or body.get("uname") or "").strip()
    if not who:
        return _event("guard", native_id=native_id, priority=PRIORITY_GIFT, ts=ts)
    try:
        level = int(body.get("guard_level") or 3)
    except (TypeError, ValueError):
        level = 3
    gift_name = {1: "总督", 2: "提督", 3: "舰长"}.get(level, "大航海")
    try:
        count = max(1, int(body.get("num") or 1))
    except (TypeError, ValueError):
        count = 1
    uid = str(body.get("uid") or "")
    return _event("guard", who=who, text=f"{who} 送了 {gift_name}×{count}",
                  user_id=uid, native_id=native_id, priority=PRIORITY_GIFT, ts=ts,
                  gift=gift_name, count=count, guard_level=level)


def extract_interact(data: dict[str, Any], *, ts: float | None = None) -> dict[str, Any] | None:
    """INTERACT_WORD / INTERACT_WORD_V2 → enter / follow / share。"""
    message = data.get("data") if isinstance(data, dict) else None
    body = message.get("data") if isinstance(message, dict) else None
    if not isinstance(body, dict):
        body = message if isinstance(message, dict) else {}
    name = str(body.get("uname") or "")
    uid = body.get("uid")
    kind_value = body.get("msg_type")
    if not name:
        raw = body.get("pb")
        if isinstance(raw, str) and raw:
            try:
                top = pb_map(base64.b64decode(raw))
                name = _pb_text(top.get(2))
                uid = top.get(1)
                kind_value = top.get(5)
            except Exception:  # noqa: BLE001 - 坏 pb 跳过
                name = ""
    if not name:
        return None
    try:
        kind = int(kind_value or 1)
    except (TypeError, ValueError):
        kind = 1
    event_type = {1: "enter", 2: "follow", 3: "share"}.get(kind, "enter")
    return _event(event_type, who=name, text="", user_id=str(uid or body.get("uid") or ""),
                  native_id=_native_id_of(body) or _native_id_of(data),
                  priority=PRIORITY_ENTER, ts=ts)


def extract_events(msg: dict[str, Any], *, ts: float | None = None) -> list[dict[str, Any]]:
    """把一条 JSON 消息（cmd/data）映射成事件列表；未关注 cmd 返回空列表。"""
    if not isinstance(msg, dict):
        return []
    cmd = str(msg.get("cmd") or "")
    # 新版会带后缀（如 DANMU_MSG:4:0:2:2:2:0），按冒号前主名匹配
    base_cmd = cmd.split(":", 1)[0]
    if base_cmd == "DANMU_MSG":
        evt = extract_danmu_msg(msg, ts=ts)
        return [evt] if evt else []
    if base_cmd == "SUPER_CHAT_MESSAGE":
        evt = extract_super_chat(msg, ts=ts)
        return [evt] if evt else []
    if base_cmd == "SEND_GIFT_V2":
        return [extract_gift_v2(msg, ts=ts)]
    if base_cmd == "GUARD_BUY":
        return [extract_guard_buy(msg, ts=ts)]
    if base_cmd in ("INTERACT_WORD", "INTERACT_WORD_V2"):
        evt = extract_interact(msg, ts=ts)
        return [evt] if evt else []
    return []


# ---------------------------------------------------------------- 重连退避

class Backoff:
    """指数退避：初始 3s，每次 ×1.5，上限 60s；成功后 reset。"""

    def __init__(self, initial: float = 3.0, factor: float = 1.5,
                 max_delay: float = 60.0):
        self._initial = float(initial)
        self._factor = float(factor)
        self._max = float(max_delay)
        self._current = 0.0

    @property
    def current(self) -> float:
        return self._current

    def next(self) -> float:
        if self._current <= 0.0:
            self._current = self._initial
        else:
            self._current = min(self._max, self._current * self._factor)
        return self._current

    def reset(self) -> None:
        self._current = 0.0


# ---------------------------------------------------------------- 客户端

def _ws_message_bytes(msg: Any) -> bytes | None:
    """从 aiohttp WSMessage 或测试替身取出二进制数据；关闭/错误帧返回 None。"""
    if isinstance(msg, (bytes, bytearray)):
        return bytes(msg)
    msg_type = getattr(msg, "type", None)
    type_name = getattr(msg_type, "name", "")
    if type_name == "TEXT":
        data = getattr(msg, "data", "")
        return data.encode("utf-8") if isinstance(data, str) else None
    if type_name == "BINARY":
        data = getattr(msg, "data", b"")
        return bytes(data) if isinstance(data, (bytes, bytearray)) else None
    # 无 type 属性的替身：只要带二进制 data 就当数据帧
    if msg_type is None:
        data = getattr(msg, "data", None)
        if isinstance(data, (bytes, bytearray)):
            return bytes(data)
    return None


def _auth_reply_code(body: bytes) -> int | None:
    """op=8 回包 body 的 code；无 body/非 JSON/无 code 返回 None（按旧行为兼容）。"""
    text = (body or b"").decode("utf-8", "ignore").strip()
    if not text:
        return None
    try:
        payload = json.loads(text)
    except ValueError:
        return None
    if not isinstance(payload, dict) or "code" not in payload:
        return None
    try:
        return int(payload.get("code"))
    except (TypeError, ValueError):
        return -1


class DanmakuSource:
    """B站直播弹幕轻客户端。

    on_event 在采集线程里调用；回调只应投递队列，不要在里面阻塞或碰 Qt。
    cfg 支持 {"room_id": 123} 或直接传整数房间号。
    """

    def __init__(self, *, on_event: Callable[[dict[str, Any]], None],
                 log: Callable[[str], None] = print,
                 idle_timeout: float = 90.0, heartbeat_interval: float = 30.0,
                 backoff_initial: float = 3.0, backoff_factor: float = 1.5,
                 backoff_max: float = 60.0,
                 clock: Callable[[], float] = time.monotonic):
        self._on_event = on_event
        self._log = log
        self._idle_timeout = float(idle_timeout)
        self._heartbeat_interval = float(heartbeat_interval)
        self._backoff = Backoff(backoff_initial, backoff_factor, backoff_max)
        self._clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._main_task: asyncio.Task | None = None
        self._state_lock = threading.Lock()
        self._generation = 0
        self._connected = False
        self._room_id = 0
        self._cookie = ""
        self._auth_uid = 0
        self._auth_buvid3 = ""
        # 可注入边界（单测替换，不触网）
        self._fetch_conf = fetch_room_conf
        self._open_ws = open_danmaku_ws
        self._sleep = asyncio.sleep

    @property
    def running(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    @property
    def connected(self) -> bool:
        return self._connected

    def _set_connected(self, gen: int, stop: threading.Event,
                       value: bool) -> None:
        with self._state_lock:
            if gen != self._generation:
                return
            if value and stop.is_set():
                return
            self._connected = value

    # ---- 生命周期 ----
    def start(self, cfg: Any = None) -> None:
        """启动采集线程；重复 start 在已运行时直接返回。"""
        with self._state_lock:
            thread = self._thread
            if (thread is not None and thread.is_alive()
                    and not self._stop.is_set()):
                return
            room_id = self._room_id_from_cfg(cfg)
            if not room_id:
                raise ValueError("DanmakuSource.start 需要 cfg.room_id")
            self._room_id = room_id
            self._cookie = self._cookie_from_cfg(cfg)
            self._auth_uid, self._auth_buvid3 = cookie_identity(self._cookie)
            self._generation += 1
            gen = self._generation
            stop = threading.Event()
            self._stop = stop
            self._loop = None
            self._main_task = None
            self._backoff.reset()
            self._connected = False
            self._thread = threading.Thread(
                target=self._thread_main, args=(gen, stop),
                name="voice-danmaku", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """停止采集并关闭 WS；可重复调用。"""
        with self._state_lock:
            gen = self._generation
            stop = self._stop
            stop.set()
            loop = self._loop
            task = self._main_task
            thread = self._thread
        if loop is not None and task is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        with self._state_lock:
            if gen == self._generation:
                self._connected = False

    @staticmethod
    def _room_id_from_cfg(cfg: Any) -> int:
        if isinstance(cfg, int):
            return int(cfg)
        if isinstance(cfg, str) and cfg.strip().isdigit():
            return int(cfg.strip())
        if isinstance(cfg, dict):
            try:
                return int(cfg.get("room_id") or 0)
            except (TypeError, ValueError):
                return 0
        return 0

    @staticmethod
    def _cookie_from_cfg(cfg: Any) -> str:
        if isinstance(cfg, dict):
            return str(cfg.get("cookie") or "").strip()
        return ""

    # ---- 线程入口 ----
    def _thread_main(self, gen: int, stop: threading.Event) -> None:
        loop = asyncio.new_event_loop()
        with self._state_lock:
            if gen != self._generation:
                loop.close()
                return
            self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            task = loop.create_task(self._run_forever(gen, stop))
            with self._state_lock:
                if gen == self._generation:
                    self._main_task = task
            try:
                loop.run_until_complete(task)
            except asyncio.CancelledError:
                pass
        except Exception as exc:  # noqa: BLE001 - 线程顶层兜底
            self._log(f"[弹幕] 采集线程退出：{type(exc).__name__}: {str(exc)[:80]}")
        finally:
            self._set_connected(gen, stop, False)
            try:
                pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                for t in pending:
                    t.cancel()
                if pending:
                    loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True))
            except Exception:  # noqa: BLE001
                pass
            loop.close()
            with self._state_lock:
                if gen == self._generation:
                    self._loop = None
                    self._main_task = None

    async def _run_forever(self, gen: int | None = None,
                           stop: threading.Event | None = None) -> None:
        if gen is None:
            gen = self._generation
        if stop is None:
            stop = self._stop
        while not stop.is_set():
            try:
                await self._run_once(gen, stop)
                # 正常返回也按断线处理
                self._log("[弹幕] 连接结束")
            except asyncio.CancelledError:
                if stop.is_set():
                    raise
                # 非 stop 的取消（少见）：走重连
            except Exception as exc:  # noqa: BLE001 - 断线重连
                self._set_connected(gen, stop, False)
                self._log(f"[弹幕] 断开：{type(exc).__name__}: {str(exc)[:80]}")
            finally:
                self._set_connected(gen, stop, False)
            if stop.is_set():
                break
            delay = self._backoff.next()
            self._log(f"[弹幕] {delay:.1f} 秒后重连")
            try:
                await self._sleep(delay)
            except asyncio.CancelledError:
                if stop.is_set():
                    raise

    async def _run_once(self, gen: int | None = None,
                        stop: threading.Event | None = None) -> None:
        if gen is None:
            gen = self._generation
        if stop is None:
            stop = self._stop
        if self._cookie:
            conf = await self._fetch_conf(self._room_id, cookie=self._cookie)
        else:
            conf = await self._fetch_conf(self._room_id)
        if stop.is_set() or gen != self._generation:
            return
        if self._cookie:
            ws_cm = self._open_ws(conf, cookie=self._cookie)
        else:
            ws_cm = self._open_ws(conf)
        async with ws_cm as ws:
            if stop.is_set() or gen != self._generation:
                return
            auth = json.dumps(build_auth_payload(
                conf.room_id, conf.token,
                uid=self._auth_uid, buvid3=self._auth_buvid3)).encode("utf-8")
            await ws.send_bytes(pack_packet(OP_AUTH, auth, ver=1))
            heartbeat = asyncio.create_task(self._heartbeat_loop(ws, stop))
            try:
                await self._read_loop(ws, gen, stop)
            finally:
                heartbeat.cancel()
                try:
                    await heartbeat
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass

    async def _heartbeat_loop(self, ws: Any,
                              stop: threading.Event | None = None) -> None:
        if stop is None:
            stop = self._stop
        try:
            while not stop.is_set():
                await asyncio.sleep(self._heartbeat_interval)
                if stop.is_set():
                    return
                await ws.send_bytes(pack_packet(OP_HEARTBEAT, b"[object Object]", ver=1))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 发送失败由读循环/关闭带走
            self._log(f"[弹幕] 心跳发送失败：{type(exc).__name__}")

    async def _read_loop(self, ws: Any, gen: int | None = None,
                         stop: threading.Event | None = None) -> None:
        if gen is None:
            gen = self._generation
        if stop is None:
            stop = self._stop
        buffer = b""
        last_data = self._clock()
        while not stop.is_set() and gen == self._generation:
            remaining = self._idle_timeout - (self._clock() - last_data)
            if remaining <= 0:
                raise TimeoutError(f"{self._idle_timeout:.0f} 秒无数据，判定假活")
            try:
                msg = await asyncio.wait_for(ws.receive(), timeout=remaining)
            except asyncio.TimeoutError:
                raise TimeoutError(f"{self._idle_timeout:.0f} 秒无数据，判定假活")
            if stop.is_set() or gen != self._generation:
                return
            raw = _ws_message_bytes(msg)
            if raw is None:
                raise ConnectionError("WS 已关闭")
            last_data = self._clock()
            packets, buffer = split_packets(buffer + raw)
            for ver, op, body in packets:
                if stop.is_set() or gen != self._generation:
                    return
                self._handle_packet(op, ver, body, ws, gen, stop)

    def _handle_packet(self, op: int, ver: int, body: bytes, ws: Any,
                       gen: int | None = None,
                       stop: threading.Event | None = None) -> None:
        if gen is None:
            gen = self._generation
        if stop is None:
            stop = self._stop
        if stop.is_set() or gen != self._generation:
            return
        if op == OP_AUTH_REPLY:
            code = _auth_reply_code(body)
            if code not in (None, 0):
                self._set_connected(gen, stop, False)
                raise ConnectionError(f"鉴权失败 code={code}")
            self._set_connected(gen, stop, True)
            self._backoff.reset()
            self._log(f"[弹幕] 已鉴权连上房间 {self._room_id}")
            return
        if op in (OP_HEARTBEAT_REPLY, OP_HEARTBEAT):
            return
        if op != OP_SEND_SMS:
            return
        try:
            messages = parse_message_frame(ver, body)
        except DanmakuUnsupported as exc:
            self._log(f"[弹幕] 不支持的压缩协议：{exc}")
            return
        except zlib.error:
            return
        for msg in messages:
            if stop.is_set() or gen != self._generation:
                return
            for evt in extract_events(msg):
                try:
                    self._on_event(evt)
                except Exception as exc:  # noqa: BLE001 - 回调异常不能打断采集
                    self._log(f"[弹幕] on_event 异常：{type(exc).__name__}: {str(exc)[:80]}")


# ---------------------------------------------------------------- 抖音（douyinLive 外部服务）

#: 本地 douyinLive 服务默认地址（HTTP 基址；WS 走 ws://host:port/ws/<live_id>）
DEFAULT_DOUYINLIVE_URL = "http://127.0.0.1:1088"


def build_douyin_ws_url(base_url: str, live_id: Any) -> str:
    """HTTP/WS 基址 + live_id → douyinLive 的本地 WebSocket 地址。"""
    text = str(base_url or "").strip() or DEFAULT_DOUYINLIVE_URL
    if "://" not in text:
        text = f"http://{text}"
    if text.startswith("https://"):
        text = "wss://" + text[len("https://"):]
    elif text.startswith("http://"):
        text = "ws://" + text[len("http://"):]
    return f"{text.rstrip('/')}/ws/{live_id}"


@asynccontextmanager
async def open_douyin_ws(base_url: str, live_id: Any, *, timeout: float = 10.0):
    """连接本机 douyinLive 的 WebSocket（trust_env=False：本机回环不走系统代理）。"""
    url = build_douyin_ws_url(base_url, live_id)
    client_timeout = aiohttp.ClientTimeout(total=None, sock_connect=timeout)
    async with aiohttp.ClientSession(timeout=client_timeout, trust_env=False) as session:
        async with session.ws_connect(
                url, heartbeat=None, max_msg_size=0, autoping=True) as ws:
            yield ws


def _douyin_user(msg: dict[str, Any]) -> tuple[str, str]:
    user = msg.get("user") if isinstance(msg.get("user"), dict) else {}
    who = ""
    for key in ("nickname", "nick_name", "nickName"):
        value = user.get(key)
        if not value:
            value = msg.get(key)
        if value:
            who = str(value).strip()
            break
    uid = ""
    for source in (user, msg):
        for key in ("id", "uid", "user_id", "userId", "id_str", "idStr"):
            value = source.get(key)
            if value not in (None, ""):
                uid = str(value)
                break
        if uid:
            break
    return who, uid


def _douyin_native_id(msg: dict[str, Any]) -> str:
    containers = [msg]
    for key in ("common", "data"):
        if isinstance(msg.get(key), dict):
            containers.append(msg[key])
    for source in containers:
        for key in ("msg_id", "message_id", "msgId", "messageId"):
            value = source.get(key)
            if value not in (None, "", "0"):
                return str(value)
    return ""


def extract_douyin_events(msg: dict[str, Any],
                          *, ts: float | None = None) -> list[dict[str, Any]]:
    """把 douyinLive 业务消息（method=Webcast*）映射成 evt 契约事件列表。

    chat(3) / gift(4) / enter/follow/like(1)；system 与未知 method 返回空列表。
    """
    if not isinstance(msg, dict) or msg.get("type") == "system":
        return []
    method = str(msg.get("method") or "")
    if not method:
        return []
    who, uid = _douyin_user(msg)
    native_id = _douyin_native_id(msg)
    if method == "WebcastChatMessage":
        text = str(msg.get("content") or msg.get("text") or "")
        if not text.strip():
            return []
        return [_event("chat", who=who, text=text, user_id=uid,
                       native_id=native_id, priority=PRIORITY_CHAT, ts=ts)]
    if method == "WebcastGiftMessage":
        gift = msg.get("gift") if isinstance(msg.get("gift"), dict) else {}
        name = (gift.get("name") or gift.get("gift_name") or gift.get("giftName")
                or msg.get("gift_name") or msg.get("giftName") or "")
        return [_event("gift", who=who, text=str(name), user_id=uid,
                       native_id=native_id, priority=PRIORITY_GIFT, ts=ts)]
    if method == "WebcastMemberMessage":
        kind = "enter"
    elif method == "WebcastSocialMessage":
        kind = "follow"
    elif method == "WebcastLikeMessage":
        kind = "like"
    else:
        return []
    return [_event(kind, who=who, text="", user_id=uid,
                   native_id=native_id, priority=PRIORITY_ENTER, ts=ts)]


def _ws_message_text(msg: Any) -> str | None:
    """从 aiohttp WSMessage 或测试替身取出文本帧；关闭/错误帧返回 None。"""
    if isinstance(msg, str):
        return msg
    msg_type = getattr(msg, "type", None)
    type_name = getattr(msg_type, "name", "")
    if type_name == "TEXT":
        data = getattr(msg, "data", "")
        return data if isinstance(data, str) else None
    if type_name == "BINARY":
        data = getattr(msg, "data", b"")
        if isinstance(data, (bytes, bytearray)):
            return bytes(data).decode("utf-8", "ignore")
        return None
    if msg_type is None:
        data = getattr(msg, "data", None)
        if isinstance(data, str):
            return data
        if isinstance(data, (bytes, bytearray)):
            return bytes(data).decode("utf-8", "ignore")
    return None


class DouyinAdapter:
    """抖音弹幕适配器（经本机 douyinLive 服务，同 DanmakuSource 门面）。

    cfg 支持 {"room_id": live_id} / {"live_id": live_id} 或直接传 live_id；
    可选 {"base_url": "http://127.0.0.1:1088"} 覆盖服务地址。
    system/live_status 只记日志 + 状态回调，不投 on_event（不参与仲裁）。
    """

    PLATFORM = "douyin"

    def __init__(self, *, on_event: Callable[[dict[str, Any]], None],
                 log: Callable[[str], None] = print,
                 on_status: Callable[[dict[str, Any]], None] | None = None,
                 url: str = DEFAULT_DOUYINLIVE_URL,
                 idle_timeout: float = 90.0, ping_interval: float = 30.0,
                 backoff_initial: float = 3.0, backoff_factor: float = 1.5,
                 backoff_max: float = 60.0,
                 clock: Callable[[], float] = time.monotonic):
        self._on_event = on_event
        self._on_status = on_status
        self._log = log
        self._base_url = str(url or DEFAULT_DOUYINLIVE_URL).strip().rstrip("/")
        self._idle_timeout = float(idle_timeout)
        self._ping_interval = float(ping_interval)
        self._backoff = Backoff(backoff_initial, backoff_factor, backoff_max)
        self._clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._main_task: asyncio.Task | None = None
        self._state_lock = threading.Lock()
        self._generation = 0
        self._connected = False
        self._live_id = ""
        self._status: dict[str, Any] = {}
        # 可注入边界（单测替换，不触网）
        self._open_ws = open_douyin_ws
        self._sleep = asyncio.sleep

    @property
    def running(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def status(self) -> dict[str, Any]:
        return dict(self._status)

    def _set_connected(self, gen: int, stop: threading.Event,
                       value: bool) -> None:
        with self._state_lock:
            if gen != self._generation:
                return
            if value and stop.is_set():
                return
            self._connected = value

    # ---- 生命周期 ----
    def start(self, cfg: Any = None) -> None:
        with self._state_lock:
            thread = self._thread
            if (thread is not None and thread.is_alive()
                    and not self._stop.is_set()):
                return
            live_id, base_url = self._cfg_values(cfg)
            if not live_id:
                raise ValueError("DouyinAdapter.start 需要 cfg.live_id")
            self._live_id = live_id
            if base_url:
                self._base_url = base_url.rstrip("/")
            self._generation += 1
            gen = self._generation
            stop = threading.Event()
            self._stop = stop
            self._loop = None
            self._main_task = None
            self._backoff.reset()
            self._connected = False
            self._thread = threading.Thread(
                target=self._thread_main, args=(gen, stop),
                name="voice-danmaku-douyin", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        with self._state_lock:
            gen = self._generation
            stop = self._stop
            stop.set()
            loop = self._loop
            task = self._main_task
            thread = self._thread
        if loop is not None and task is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        with self._state_lock:
            if gen == self._generation:
                self._connected = False

    @staticmethod
    def _cfg_values(cfg: Any) -> tuple[str, str]:
        if isinstance(cfg, int):
            return str(cfg), ""
        if isinstance(cfg, str):
            return cfg.strip(), ""
        if isinstance(cfg, dict):
            live_id = cfg.get("live_id") or cfg.get("room_id") or ""
            base_url = str(cfg.get("base_url") or cfg.get("url") or "").strip()
            return str(live_id).strip(), base_url
        return "", ""

    # ---- 线程入口 ----
    def _thread_main(self, gen: int, stop: threading.Event) -> None:
        loop = asyncio.new_event_loop()
        with self._state_lock:
            if gen != self._generation:
                loop.close()
                return
            self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            task = loop.create_task(self._run_forever(gen, stop))
            with self._state_lock:
                if gen == self._generation:
                    self._main_task = task
            try:
                loop.run_until_complete(task)
            except asyncio.CancelledError:
                pass
        except Exception as exc:  # noqa: BLE001 - 线程顶层兜底
            self._log(f"[抖音弹幕] 采集线程退出：{type(exc).__name__}: {str(exc)[:80]}")
        finally:
            self._set_connected(gen, stop, False)
            try:
                pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                for t in pending:
                    t.cancel()
                if pending:
                    loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True))
            except Exception:  # noqa: BLE001
                pass
            loop.close()
            with self._state_lock:
                if gen == self._generation:
                    self._loop = None
                    self._main_task = None

    async def _run_forever(self, gen: int | None = None,
                           stop: threading.Event | None = None) -> None:
        if gen is None:
            gen = self._generation
        if stop is None:
            stop = self._stop
        while not stop.is_set():
            try:
                await self._run_once(gen, stop)
                self._log("[抖音弹幕] 连接结束")
            except asyncio.CancelledError:
                if stop.is_set():
                    raise
            except Exception as exc:  # noqa: BLE001 - 断线重连
                self._set_connected(gen, stop, False)
                self._log(f"[抖音弹幕] 断开：{type(exc).__name__}: {str(exc)[:80]}")
            finally:
                self._set_connected(gen, stop, False)
            if stop.is_set():
                break
            delay = self._backoff.next()
            self._log(f"[抖音弹幕] {delay:.1f} 秒后重连")
            try:
                await self._sleep(delay)
            except asyncio.CancelledError:
                if stop.is_set():
                    raise

    async def _run_once(self, gen: int | None = None,
                        stop: threading.Event | None = None) -> None:
        if gen is None:
            gen = self._generation
        if stop is None:
            stop = self._stop
        async with self._open_ws(self._base_url, self._live_id) as ws:
            if stop.is_set() or gen != self._generation:
                return
            self._set_connected(gen, stop, True)
            self._log(f"[抖音弹幕] 已连接房间 {self._live_id}")
            ping = asyncio.create_task(self._ping_loop(ws, stop))
            try:
                await self._read_loop(ws, gen, stop)
            finally:
                ping.cancel()
                try:
                    await ping
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass

    async def _ping_loop(self, ws: Any,
                         stop: threading.Event | None = None) -> None:
        if stop is None:
            stop = self._stop
        try:
            while not stop.is_set():
                await self._sleep(self._ping_interval)
                if stop.is_set():
                    return
                await ws.send_str("ping")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 发送失败由读循环/关闭带走
            self._log(f"[抖音弹幕] 心跳发送失败：{type(exc).__name__}")

    async def _read_loop(self, ws: Any, gen: int | None = None,
                         stop: threading.Event | None = None) -> None:
        if gen is None:
            gen = self._generation
        if stop is None:
            stop = self._stop
        last_data = self._clock()
        while not stop.is_set() and gen == self._generation:
            remaining = self._idle_timeout - (self._clock() - last_data)
            if remaining <= 0:
                raise TimeoutError(f"{self._idle_timeout:.0f} 秒无数据，判定假活")
            try:
                msg = await asyncio.wait_for(ws.receive(), timeout=remaining)
            except asyncio.TimeoutError:
                raise TimeoutError(f"{self._idle_timeout:.0f} 秒无数据，判定假活")
            if stop.is_set() or gen != self._generation:
                return
            text = _ws_message_text(msg)
            if text is None:
                raise ConnectionError("WS 已关闭")
            last_data = self._clock()
            self._backoff.reset()
            self._handle_text(text, gen, stop)

    def _handle_text(self, text: str, gen: int | None = None,
                     stop: threading.Event | None = None) -> None:
        if gen is None:
            gen = self._generation
        if stop is None:
            stop = self._stop
        if stop.is_set() or gen != self._generation:
            return
        clean = text.strip()
        if not clean or clean == "pong":
            return
        try:
            payload = json.loads(clean)
        except ValueError:
            return
        if not isinstance(payload, dict):
            return
        if payload.get("type") == "system":
            if payload.get("event") == "live_status":
                self._handle_live_status(payload)
            return
        for evt in extract_douyin_events(payload):
            if stop.is_set() or gen != self._generation:
                return
            try:
                self._on_event(evt)
            except Exception as exc:  # noqa: BLE001 - 回调异常不能打断采集
                self._log(f"[抖音弹幕] on_event 异常：{type(exc).__name__}: {str(exc)[:80]}")

    def _handle_live_status(self, payload: dict[str, Any]) -> None:
        status = dict(payload)
        self._status = status
        code = str(status.get("code") or "")
        desc = str(status.get("status_text") or status.get("message") or status.get("status") or "")
        if desc:
            self._log(f"[抖音弹幕] 直播状态 {code}：{desc}")
        else:
            self._log(f"[抖音弹幕] 直播状态 {code}")
        callback = self._on_status
        if callback is not None:
            try:
                callback(status)
            except Exception as exc:  # noqa: BLE001
                self._log(f"[抖音弹幕] on_status 异常：{type(exc).__name__}: {str(exc)[:80]}")


def create_danmaku_source(platform: str, *, on_event: Callable[[dict[str, Any]], None],
                          log: Callable[[str], None] = print,
                          on_status: Callable[[dict[str, Any]], None] | None = None,
                          url: str | None = None):
    """按平台分发适配器：bili→DanmakuSource；douyin→DouyinAdapter。"""
    name = str(platform or "").strip().lower()
    if name == "bili":
        return DanmakuSource(on_event=on_event, log=log)
    if name == "douyin":
        kwargs: dict[str, Any] = {"on_event": on_event, "log": log, "on_status": on_status}
        if url:
            kwargs["url"] = url
        return DouyinAdapter(**kwargs)
    raise ValueError(f"unsupported danmaku platform: {platform!r}")
