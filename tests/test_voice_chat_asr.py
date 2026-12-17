# -*- coding: utf-8 -*-
"""豆包云流式 ASR：协议纯函数 + 生命周期边界测试（无网络）。

协议参照用户 douyin-live 实测实现（2026-11-08/11-17 实测结论）：
4 字节头 + 4 字节长度 + payload；flags=0 也可能带序号的错误帧靠长度校验定布局。
WS 建连/推流路径由 headless 脚本 + 用户亲测覆盖（阶段 2 验收门）。
"""
import gzip
import json
import struct

import pytest

from realtime_voice_chat.asr import (
    COMPRESSION_GZIP,
    COMPRESSION_NONE,
    FLAG_LAST_PACKET,
    FLAG_NO_SEQUENCE,
    FLAG_POSITIVE_SEQUENCE,
    MSG_AUDIO_ONLY,
    MSG_ERROR,
    MSG_FULL_CLIENT_REQUEST,
    MSG_FULL_SERVER_RESPONSE,
    SERIALIZATION_JSON,
    SERIALIZATION_NONE,
    AsrUnavailable,
    DoubaoCloudAsr,
    describe_error,
    frame,
    parse_frame,
    utterances,
)


def test_audio_frame_header_bytes():
    raw = frame(MSG_AUDIO_ONLY, FLAG_NO_SEQUENCE, SERIALIZATION_NONE, COMPRESSION_NONE, b"abc")
    assert raw[:4] == b"\x11\x20\x00\x00"
    assert raw[4:8] == struct.pack(">I", 3)
    assert raw[8:] == b"abc"


def test_request_frame_json_gzip_roundtrip():
    body = {"user": {"uid": "test"}, "audio": {"format": "pcm"}}
    raw = frame(MSG_FULL_CLIENT_REQUEST, FLAG_NO_SEQUENCE, SERIALIZATION_JSON,
                COMPRESSION_GZIP, gzip.compress(json.dumps(body).encode("utf-8")))
    msg_type, flags, seq, data = parse_frame(raw)
    assert msg_type == MSG_FULL_CLIENT_REQUEST
    assert flags == FLAG_NO_SEQUENCE
    assert seq is None
    assert data == body


def test_audio_frame_roundtrip_no_json():
    pcm = b"\x01\x02" * 1600
    raw = frame(MSG_AUDIO_ONLY, FLAG_LAST_PACKET, SERIALIZATION_NONE, COMPRESSION_NONE, pcm)
    msg_type, flags, _seq, data = parse_frame(raw)
    assert msg_type == MSG_AUDIO_ONLY
    assert flags == FLAG_LAST_PACKET
    assert data is None


def test_response_frame_with_positive_sequence():
    body = {"result": {"text": "你好"}}
    payload = json.dumps(body).encode("utf-8")
    header = bytes([0x11, (MSG_FULL_SERVER_RESPONSE << 4) | FLAG_POSITIVE_SEQUENCE,
                    (SERIALIZATION_JSON << 4) | COMPRESSION_NONE, 0])
    raw = header + struct.pack(">i", 7) + struct.pack(">I", len(payload)) + payload
    msg_type, flags, seq, data = parse_frame(raw)
    assert msg_type == MSG_FULL_SERVER_RESPONSE
    assert seq == 7
    assert data == body


def test_error_frame_flags0_but_sequenced_layout():
    # 2026-11-17 实测坑：flags=0 的错误帧实际带序号（前缀 11f01000 02aea591 00000099）
    payload = json.dumps({"error": "quota exceeded"}).encode("utf-8")
    header = bytes([0x11, (MSG_ERROR << 4) | FLAG_NO_SEQUENCE,
                    (SERIALIZATION_JSON << 4) | COMPRESSION_NONE, 0])
    raw = header + struct.pack(">i", 0x02AEA591) + struct.pack(">I", len(payload)) + payload
    msg_type, _flags, seq, data = parse_frame(raw)
    assert msg_type == MSG_ERROR
    assert seq == 0x02AEA591
    assert data == {"error": "quota exceeded"}


def test_utterances_definite_and_partial():
    payload = {"result": {"utterances": [
        {"text": "你好", "definite": False},
        {"text": "你好世界", "definite": True},
    ]}}
    assert utterances(payload) == [("你好", False), ("你好世界", True)]


def test_utterances_fallback_to_result_text():
    assert utterances({"result": {"text": "喂"}}) == [("喂", False)]
    assert utterances({}) == []
    assert utterances(None) == []


def test_describe_error_variants():
    assert "error=quota" in describe_error(b"", {"error": "quota"})
    gz = gzip.compress("服务端炸了".encode("utf-8"))
    raw = frame(MSG_ERROR, FLAG_NO_SEQUENCE, SERIALIZATION_NONE, COMPRESSION_GZIP, gz)
    assert "服务端炸了" in describe_error(raw, None)
    raw_text = frame(MSG_ERROR, FLAG_NO_SEQUENCE, SERIALIZATION_NONE, COMPRESSION_NONE, b"plain fail")
    assert "plain fail" in describe_error(raw_text, None)
    assert describe_error(b"\x11\xf0\x00\x00", None)  # 不抛，给兜底描述


def test_start_without_key_raises_unavailable():
    asr = DoubaoCloudAsr(api_key="")
    with pytest.raises(AsrUnavailable):
        asr.start(timeout=1.0)
    assert asr.is_closed()


def test_availability_reflects_key():
    assert DoubaoCloudAsr(api_key="").availability() == "no_key"
    assert DoubaoCloudAsr(api_key="k").availability() == "ok"


def test_final_dedup_and_partial_callbacks():
    finals, partials = [], []
    asr = DoubaoCloudAsr(api_key="k", on_final=finals.append, on_partial=partials.append)
    asr._emit_partial("你")
    asr._emit_final("你好")
    asr._emit_final("你好")  # 重复终句只报一次
    asr._emit_final("你好世界")
    assert partials == ["你"]
    assert finals == ["你好", "你好世界"]


def test_stop_without_start_is_safe():
    asr = DoubaoCloudAsr(api_key="k")
    asr.stop()
    asr.join(timeout=0.1)

# 纯逻辑核心层（无 Qt）：快门禁 pytest -m core（2026-12-18 分层）
pytestmark = pytest.mark.core
