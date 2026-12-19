# -*- coding: utf-8 -*-
"""P1-M3b 记忆抽取与整理测试：ops 解析、文件卡、弹幕聚合/单条门、屏幕、TTL、sleep-time 整理。"""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timedelta, timezone

import pytest

from pet.memory import consolidate as consolidate_mod
from pet.memory.consolidate import (
    MAX_ENTRIES_PER_LLM_CALL,
    ConsolidateResult,
    consolidate,
    entry_signature,
)
from pet.memory.extract import (
    DANMAKU_TTL_DAYS,
    FILE_CARD_TTL_DAYS,
    SCREEN_TTL_DAYS,
    DanmakuAggregator,
    build_danmaku_digest,
    build_danmaku_single,
    build_file_card,
    build_screen_entry,
    clean_evidence,
    danmaku_relevance,
    entry_expired,
    extract_ops_from_turns,
    is_explicit_danmaku_memory,
    parse_ops,
    remember_danmaku_batch,
    remember_danmaku_single,
    remember_file_card,
    remember_screen,
    should_store_danmaku_single,
)

NOW = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
SHA = hashlib.sha256(b"hello-file").hexdigest()


class FakeStore:
    """可注入存储 fake：记录写入并支持按 id/text 应用 ops。"""

    def __init__(self, entries=None):
        self.entries = [dict(entry) for entry in (entries or [])]
        self.applied: list[list[dict]] = []
        self.emitted: list[dict] = []

    def list_entries(self):
        return [dict(entry) for entry in self.entries]

    def apply_ops(self, ops):
        self.applied.append([dict(op) for op in ops])
        for op in ops:
            kind = str(op.get("op", "")).upper()
            entry_id = op.get("id")
            text = op.get("text")
            if kind == "FORGET":
                self.entries = [
                    entry for entry in self.entries
                    if not ((entry_id and entry.get("id") == entry_id)
                            or (not entry_id and entry.get("text") == text))
                ]
            elif kind == "UPDATE":
                for entry in self.entries:
                    if (entry_id and entry.get("id") == entry_id) or (
                            not entry_id and entry.get("text") == text):
                        entry["text"] = op.get("text", entry.get("text"))
                        break
            elif kind == "ADD":
                self.entries.append(dict(op))
        return True

    def __call__(self, entry):
        self.emitted.append(dict(entry))


# ---------------------------------------------------------------- parse_ops
def test_parse_ops_valid_fields_and_evidence():
    raw = json.dumps([
        {
            "op": "ADD",
            "text": "我不吃辣",
            "layer": "fact",
            "keywords": ["不吃辣", "口味", "口味"],
            "evidence": ["用户：我不吃辣"],
        },
        {"op": "UPDATE", "text": "周三有课", "layer": "topic"},
        {"op": "FORGET", "text": "旧偏好"},
    ], ensure_ascii=False)
    ops = parse_ops(raw)
    assert ops == [
        {
            "op": "ADD",
            "text": "我不吃辣",
            "layer": "fact",
            "keywords": ["不吃辣", "口味"],
            "evidence": ["用户：我不吃辣"],
        },
        {"op": "UPDATE", "text": "周三有课", "layer": "topic"},
        {"op": "FORGET", "text": "旧偏好"},
    ]


def test_parse_ops_extracts_from_prose_and_fences():
    prose = '结果如下：\n[{"op":"ADD","text":"周三有课"}]\n完毕'
    assert parse_ops(prose) == [{"op": "ADD", "text": "周三有课"}]
    fenced = '```json\n[{"op":"UPDATE","text":"我不吃辣"}]\n```'
    assert parse_ops(fenced) == [{"op": "UPDATE", "text": "我不吃辣"}]


@pytest.mark.parametrize("raw", ["", "   ", "not json", "[{broken", "null", "{}", "[]", None])
def test_parse_ops_invalid_output_is_empty(raw):
    assert parse_ops(raw) == []


def test_parse_ops_validation_rules():
    raw = json.dumps([
        {"op": "DELETE", "text": "无效 op"},
        {"op": "ADD", "text": "   "},
        {"op": "ADD", "text": "层非法", "layer": "user", "keywords": "不是列表"},
        {"op": "ADD", "text": "层未知", "layer": "secret"},
        "not-a-dict",
        {"op": "ADD", "text": "带 id", "id": "e1"},
    ], ensure_ascii=False)
    ops = parse_ops(raw)
    assert ops == [
        {"op": "ADD", "text": "层非法"},
        {"op": "ADD", "text": "层未知"},
        {"op": "ADD", "text": "带 id", "id": "e1"},
    ]
    assert all(op.get("layer") != "user" for op in ops)


def test_parse_ops_caps_ops_text_keywords_evidence():
    from pet.memory.extract import MAX_KEYWORDS, MAX_OPS, OP_TEXT_CHARS

    raw = "[" + ",".join(
        '{"op":"ADD","text":"条目%d","keywords":%s,"evidence":%s}'
        % (
            i,
            json.dumps([f"k{j}" for j in range(MAX_KEYWORDS + 10)]),
            json.dumps([f"证据{j}" for j in range(10)]),
        )
        for i in range(MAX_OPS + 4)
    ) + "]"
    ops = parse_ops(raw)
    assert len(ops) == MAX_OPS
    assert len(ops[0]["keywords"]) == MAX_KEYWORDS
    assert len(ops[0]["evidence"]) == 5
    long_op = parse_ops('[{"op":"ADD","text":"' + "长" * 500 + '"}]')
    assert len(long_op[0]["text"]) == OP_TEXT_CHARS


def test_parse_ops_salvages_truncated_array():
    raw = '[{"op":"ADD","text":"第一条"},{"op":"ADD","text":"第二'
    assert parse_ops(raw) == [{"op": "ADD", "text": "第一条"}]


def test_clean_evidence_normalizes_and_limits():
    assert clean_evidence("原话") == ["原话"]
    assert clean_evidence([{"quote": "引文"}, "  引文  ", 123, ""]) == ["引文"]
    assert clean_evidence(None) == []
    assert clean_evidence(123) == []
    assert len(clean_evidence([f"e{i}" for i in range(20)])) == 5


# ---------------------------------------------------------------- extract_ops_from_turns
def test_extract_ops_from_turns_calls_llm_and_parses_evidence():
    calls = []

    def fake_llm(messages):
        calls.append(messages)
        return json.dumps([
            {
                "op": "ADD",
                "text": "我喜欢猫",
                "layer": "fact",
                "keywords": ["猫"],
                "evidence": ["用户：我超喜欢猫"],
            }
        ], ensure_ascii=False)

    existing = [{"id": "m1", "text": "我不吃辣", "layer": "fact"}]
    ops = extract_ops_from_turns(
        [("我超喜欢猫", "好可爱"), {"user": "以后叫我阿明", "reply": "好的"}],
        existing,
        fake_llm,
    )
    assert ops == [{
        "op": "ADD",
        "text": "我喜欢猫",
        "layer": "fact",
        "keywords": ["猫"],
        "evidence": ["用户：我超喜欢猫"],
    }]
    assert len(calls) == 1
    assert calls[0][0]["role"] == "system"
    user_prompt = calls[0][1]["content"]
    assert "我超喜欢猫" in user_prompt
    assert "以后叫我阿明" in user_prompt
    assert "我不吃辣" in user_prompt


def test_extract_ops_from_turns_handles_none_dict_and_failures():
    assert extract_ops_from_turns([("hi", "hello")], [], None) == []
    assert extract_ops_from_turns([], [], lambda _m: "[]") == []
    assert extract_ops_from_turns([("hi", "hello")], [], lambda _m: {"content": '[{"op":"ADD","text":"x"}]'}) == [
        {"op": "ADD", "text": "x"}
    ]
    assert extract_ops_from_turns([("hi", "hello")], [], lambda _m: "not json") == []

    def boom(_messages):
        raise RuntimeError("network down")

    assert extract_ops_from_turns([("hi", "hello")], [], boom) == []


def test_extract_ops_from_turns_accepts_message_list_and_truncates_dialogue():
    def fake_llm(messages):
        assert len(messages[1]["content"]) < 4000
        return "[]"

    messages = [
        {"role": "user", "content": "我" * 3000},
        {"role": "assistant", "content": "好" * 3000},
    ]
    assert extract_ops_from_turns(messages, "旧记忆", fake_llm) == []


# ---------------------------------------------------------------- 文件卡
def test_build_file_card_fields_and_ttl():
    entry = build_file_card(
        "report.pdf",
        SHA.upper(),
        "一份季度报告摘要",
        ["收入增长", "成本下降"],
        now=NOW,
    )
    assert entry is not None
    assert entry["source_type"] == "file"
    assert entry["trust"] == "external"
    assert entry["layer"] == "fact"
    assert entry["visibility"] == "private"
    assert entry["source_name"] == "report.pdf"
    assert entry["source_id"] == SHA
    assert entry["text"] == "一份季度报告摘要"
    assert entry["context"] == "收入增长\n成本下降"
    assert entry["meta"]["ttl_days"] == FILE_CARD_TTL_DAYS == 90
    expires = datetime.fromisoformat(entry["meta"]["expires_at"])
    assert expires == NOW + timedelta(days=90)
    assert entry["meta"]["filename"] == "report.pdf"
    assert entry["meta"]["sha256"] == SHA
    assert entry["meta"]["key_points"] == ["收入增长", "成本下降"]
    assert entry["keywords"]
    assert "全文" not in json.dumps(entry, ensure_ascii=False)


def test_file_card_never_stores_full_text():
    full_text = "正文内容" * 1000
    entry = build_file_card("a.txt", SHA, full_text, now=NOW)
    assert entry is not None
    assert len(entry["text"]) == 500
    assert full_text not in json.dumps(entry, ensure_ascii=False)
    # 函数签名不接受全文参数：传了也进不了条目
    with pytest.raises(TypeError):
        build_file_card("a.txt", SHA, "摘要", now=NOW, full_text=full_text)


def test_build_file_card_validation_and_expiry():
    assert build_file_card("", SHA, "摘要", now=NOW) is None
    assert build_file_card("a.txt", "not-a-sha", "摘要", now=NOW) is None
    assert build_file_card("a.txt", SHA, "   ", now=NOW) is None
    entry = build_file_card("a.txt", SHA, "摘要", now=NOW)
    assert not entry_expired(entry, NOW + timedelta(days=89))
    assert entry_expired(entry, NOW + timedelta(days=90, seconds=1))


def test_remember_file_card_uses_store_callback():
    store = FakeStore()
    entry = remember_file_card(store, "notes.md", SHA, "摘要", ["要点"], now=NOW)
    assert entry is not None
    assert len(store.applied) == 1
    assert store.applied[0][0]["op"] == "ADD"
    assert store.applied[0][0]["source_type"] == "file"

    def bad_sink(_entry):
        raise OSError("disk full")

    assert remember_file_card(bad_sink, "notes.md", SHA, "摘要", now=NOW) is None


# ---------------------------------------------------------------- 弹幕聚合
def test_build_danmaku_digest_aggregates_without_raw_spam():
    spam = "这是一条很长的刷屏原文ABCD"
    events = [
        {"user": "u1", "text": spam},
        {"user": "u1", "text": spam},
        {"user": "u2", "text": "主播怎么配置语音"},
        {"user": "u3", "kind": "gift", "gift": "小心心"},
        {"user": "u4", "kind": "gift", "gift": "小心心"},
        {"user": "u5", "kind": "gift", "gift": "火箭"},
    ]
    entry = build_danmaku_digest(events, session_id="room-1", now=NOW)
    assert entry is not None
    assert entry["source_type"] == "danmaku"
    assert entry["trust"] == "external"
    assert entry["layer"] == "topic"
    assert entry["visibility"] == "public"
    assert entry["source_id"] == "room-1"
    assert entry["meta"]["ttl_days"] == DANMAKU_TTL_DAYS == 7
    assert datetime.fromisoformat(entry["meta"]["expires_at"]) == NOW + timedelta(days=7)
    assert entry["meta"]["message_count"] == 6
    assert entry["meta"]["viewer_count"] == 5
    assert entry["meta"]["gifts"] == {"小心心": 2, "火箭": 1}
    assert "小心心×2" in entry["text"]
    assert "6 条消息" in entry["text"]
    dumped = json.dumps(entry, ensure_ascii=False)
    assert spam not in dumped
    assert "主播怎么配置语音" not in dumped


def test_build_danmaku_digest_empty_and_remember_batch():
    assert build_danmaku_digest([], session_id="x", now=NOW) is None
    assert build_danmaku_digest([{"user": "u"}], session_id="x", now=NOW) is None
    store = FakeStore()
    entry = remember_danmaku_batch(store, "s1", [{"user": "u", "text": "主播好"}], now=NOW)
    assert entry is not None
    assert len(store.applied) == 1
    assert store.applied[0][0]["layer"] == "topic"


def test_danmaku_aggregator_rate_limit_and_dedupe():
    store = FakeStore()
    now = [1000.0]
    agg = DanmakuAggregator(store, min_interval_seconds=60.0, clock=lambda: now[0])
    batch_a = [{"user": "u1", "text": "主播怎么配置语音"}]
    batch_b = [{"user": "u2", "text": "今天直播聊什么"}]

    first = agg.ingest("s1", batch_a)
    assert first is not None
    # 限频窗口内不同批次被跳过
    now[0] = 1030.0
    assert agg.ingest("s1", batch_b) is None
    # 窗口外相同内容按签名去重
    now[0] = 1060.0
    assert agg.ingest("s1", batch_a) is None
    # 窗口外新内容放行
    assert agg.ingest("s1", batch_b) is not None
    # 不同场次独立限频
    assert agg.ingest("s2", batch_a) is not None
    assert len(store.applied) == 3


# ---------------------------------------------------------------- 弹幕单条门
def test_danmaku_single_explicit_and_relevance_gate():
    assert is_explicit_danmaku_memory("记住：我喜欢猫")
    assert is_explicit_danmaku_memory("我是小明，喜欢猫")
    assert not is_explicit_danmaku_memory("今天天气不错")
    assert danmaku_relevance("记住：我喜欢猫") >= 0.3
    assert danmaku_relevance("今天天气不错") < 0.3

    entry = build_danmaku_single("记住：我喜欢喝美式", session_id="s1", now=NOW)
    assert entry is not None
    assert entry["source_type"] == "danmaku"
    assert entry["trust"] == "external"
    assert entry["layer"] == "fact"
    assert entry["visibility"] == "public"
    assert entry["meta"]["ttl_days"] == 7
    assert entry["meta"]["explicit"] is True

    self_intro = build_danmaku_single("我是小明，喜欢猫", session_id="s1", now=NOW)
    assert self_intro is not None
    assert self_intro["layer"] != "user"

    assert build_danmaku_single("今天天气不错", session_id="s1", now=NOW) is None
    assert build_danmaku_single("我是谁？", session_id="s1", now=NOW) is None
    assert build_danmaku_single("记住 哈哈哈哈哈哈", session_id="s1", now=NOW) is None
    assert should_store_danmaku_single("记住：我喜欢猫", relevance_gate=lambda _t, _m: False) is False
    assert should_store_danmaku_single("记住：我喜欢猫", relevance_gate=lambda _t, _m: True) is True
    assert build_danmaku_single("记住：我喜欢猫", relevance=0.1, min_relevance=0.3, now=NOW) is None
    assert build_danmaku_single("记住：我喜欢猫", relevance=0.9, now=NOW) is not None


def test_remember_danmaku_single_uses_store():
    store = FakeStore()
    entry = remember_danmaku_single(store, "记住：我喜欢猫", session_id="s1", now=NOW)
    assert entry is not None
    assert len(store.applied) == 1
    assert store.applied[0][0]["layer"] == "fact"
    assert remember_danmaku_single(store, "随便聊聊", session_id="s1", now=NOW) is None
    assert len(store.applied) == 1


# ---------------------------------------------------------------- 屏幕元数据
def test_screen_entry_metadata_only_and_ttl_one_day():
    entry = build_screen_entry("Code.exe", "coding", now=NOW)
    assert entry is not None
    assert entry["source_type"] == "screen"
    assert entry["trust"] == "external"
    assert entry["layer"] == "fact"
    assert entry["visibility"] == "private"
    assert entry["meta"]["ttl_days"] == SCREEN_TTL_DAYS == 1
    assert datetime.fromisoformat(entry["meta"]["expires_at"]) == NOW + timedelta(days=1)
    assert entry["meta"]["process"] == "Code.exe"
    assert entry["meta"]["activity"] == "coding"
    dumped = json.dumps(entry, ensure_ascii=False)
    assert "title" not in entry["meta"]
    assert "screenshot" not in dumped
    assert build_screen_entry("", "", now=NOW) is None
    proactive = build_screen_entry("chrome.exe", "browsing", source_type="proactive", now=NOW)
    assert proactive["source_type"] == "proactive"
    assert entry_expired(entry, NOW + timedelta(days=1, seconds=1))


def test_remember_screen_uses_store():
    store = FakeStore()
    entry = remember_screen(store, "Code.exe", "coding", now=NOW)
    assert entry is not None
    assert store.applied[0][0]["source_type"] == "screen"


# ---------------------------------------------------------------- sleep-time consolidate
def _auto(entry_id, text, *, layer="fact", source_type="chat", trust="derived", hits=1, updated="2026-12-19T10:00:00+00:00"):
    return {
        "id": entry_id,
        "text": text,
        "layer": layer,
        "source_type": source_type,
        "trust": trust,
        "hits": hits,
        "updated_at": updated,
        "created_at": updated,
        "status": "active",
        "keywords": [],
    }


def test_consolidate_dedupes_and_protects_manual():
    manual = {
        "id": "m1",
        "text": "我喜欢喝美式",
        "layer": "user",
        "source_type": "manual",
        "trust": "user",
        "hits": 5,
        "updated_at": "2026-12-19T11:00:00+00:00",
        "created_at": "2026-12-19T09:00:00+00:00",
        "status": "active",
        "keywords": [],
    }
    entries = [
        manual,
        _auto("a1", "我喜欢喝美式", hits=1, updated="2026-12-19T10:00:00+00:00"),
        _auto("a2", "我喜欢喝美式咖啡", hits=2, updated="2026-12-19T10:00:00+00:00"),
        _auto("a3", "我喜欢喝美式咖啡", hits=1, updated="2026-12-19T09:00:00+00:00"),
        _auto("a4", "我喜欢猫", hits=1),
    ]
    store = FakeStore(entries)
    result = consolidate(store, llm_call=None)
    assert not result.skipped
    assert result.deduped == 2
    assert result.llm_calls == 0
    assert result.changed is True
    assert len(store.applied) == 1
    forget_ops = [op for op in result.ops if op["op"] == "FORGET"]
    assert {op.get("id") for op in forget_ops} == {"a1", "a3"}
    assert all(op.get("id") != "m1" for op in result.ops)
    assert all("我喜欢喝美式" != op.get("text") for op in result.ops if op["op"] != "FORGET")
    remaining_ids = {entry["id"] for entry in store.entries}
    assert "m1" in remaining_ids
    assert "a2" in remaining_ids
    assert "a4" in remaining_ids


def test_consolidate_never_overwrites_manual_or_user_from_llm():
    manual = {
        "id": "m1",
        "text": "我叫阿明",
        "layer": "user",
        "source_type": "manual",
        "trust": "user",
        "status": "active",
        "keywords": [],
    }
    user_layer = _auto("u1", "用户偏好安静", layer="user", source_type="chat", trust="user")
    auto = _auto("a1", "用户喜欢猫", hits=1)
    store = FakeStore([manual, user_layer, auto])

    def llm(messages):
        assert len(messages) == 2
        return json.dumps([
            {"op": "UPDATE", "id": "m1", "text": "我是坏蛋"},
            {"op": "FORGET", "id": "m1", "text": "我叫阿明"},
            {"op": "UPDATE", "id": "u1", "text": "用户偏好吵闹"},
            {"op": "FORGET", "text": "用户偏好安静"},
            {"op": "ADD", "text": "我叫阿明", "layer": "fact"},
            {"op": "UPDATE", "id": "a1", "text": "用户很喜欢猫"},
            {"op": "FORGET", "id": "ghost", "text": "不存在的条目"},
        ], ensure_ascii=False)

    result = consolidate(store, llm_call=llm)
    assert result.llm_calls == 1
    assert result.changed is True
    update_ops = [op for op in result.ops if op["op"] == "UPDATE"]
    assert update_ops == [{"op": "UPDATE", "id": "a1", "text": "用户很喜欢猫"}]
    assert all(op.get("id") not in ("m1", "u1") for op in result.ops)
    assert not any(op["op"] == "ADD" for op in result.ops)
    assert not any(op["op"] == "FORGET" for op in result.ops)
    # 手动/用户条目原样保留
    by_id = {entry["id"]: entry for entry in store.entries}
    assert by_id["m1"]["text"] == "我叫阿明"
    assert by_id["u1"]["text"] == "用户偏好安静"


def test_consolidate_llm_call_budget_one_call_twenty_entries():
    entries = [
        _auto(f"e{i}", f"独立事实{chr(0x4E00 + i)}{chr(0x5200 + i)}")
        for i in range(25)
    ]
    store = FakeStore(entries)
    calls = []

    def llm(messages):
        calls.append(messages)
        return "[]"

    result = consolidate(store, llm_call=llm, max_llm_calls=5, max_entries_per_call=50)
    assert result.llm_calls == 1
    assert len(calls) == 1
    assert result.processed == MAX_ENTRIES_PER_LLM_CALL == 20
    user_content = calls[0][1]["content"]
    payload = json.loads(user_content.split("【待整理条目】\n", 1)[1].split("\n\n", 1)[0])
    assert len(payload) == 20

    # llm_call 为 None 时不调用
    store2 = FakeStore(entries)
    result2 = consolidate(store2, llm_call=None)
    assert result2.llm_calls == 0
    assert result2.processed == 20


def test_consolidate_single_flight():
    store = FakeStore([_auto("a1", "条目一"), _auto("a2", "条目二")])
    started = threading.Event()
    release = threading.Event()

    def blocking_llm(_messages):
        started.set()
        release.wait(5)
        return "[]"

    holder = {}

    def run_first():
        holder["first"] = consolidate(store, llm_call=blocking_llm)

    thread = threading.Thread(target=run_first)
    thread.start()
    assert started.wait(5)
    second = consolidate(store, llm_call=blocking_llm)
    assert second.skipped is True
    release.set()
    thread.join(5)
    assert holder["first"].skipped is False
    # 完成后可再次整理
    third = consolidate(store, llm_call=None)
    assert third.skipped is False


def test_consolidate_no_count_based_auto_archive():
    entries = [
        _auto(f"e{i}", f"独立事实{chr(0x4E00 + i)}{chr(0x5200 + i)}")
        for i in range(60)
    ]
    store = FakeStore(entries)
    result = consolidate(store, llm_call=None)
    assert result.ops == []
    assert result.changed is False
    assert result.deduped == 0
    assert store.applied == []
    assert not any(str(op.get("op", "")).upper() in ("ARCHIVE", "DELETE") for op in result.ops)


def test_consolidate_llm_failure_still_applies_local_dedupe():
    entries = [_auto("a1", "重复条目"), _auto("a2", "重复条目"), _auto("a3", "其他条目")]
    store = FakeStore(entries)

    def boom(_messages):
        raise RuntimeError("llm down")

    result = consolidate(store, llm_call=boom)
    assert result.llm_calls == 1
    assert result.error
    assert result.deduped == 1
    assert result.changed is True
    assert [op.get("id") for op in result.ops] == ["a2"]


def test_consolidate_supports_explicit_callbacks_and_signature():
    entries = [_auto("a1", "重复条目"), _auto("a2", "重复条目")]
    applied = []
    result = consolidate(
        entries,
        llm_call=None,
        list_entries=lambda: entries,
        apply_ops=lambda ops: applied.extend(ops),
    )
    assert result.deduped == 1
    assert len(applied) == 1
    assert applied[0]["op"] == "FORGET"
    assert isinstance(result, ConsolidateResult)
    assert entry_signature(entries[0]) == entry_signature(entries[1])
    # 清理单飞登记，避免测试间残留
    assert not consolidate_mod._ACTIVE
