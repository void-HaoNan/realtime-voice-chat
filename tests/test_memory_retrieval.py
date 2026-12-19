# -*- coding: utf-8 -*-
"""P1-M2a 文本检索与注入：关键词、BM25/FTS/向量 RRF、衰减、时间题、通道隔离、预算与注入位置。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from pet.memory import retrieval
from pet.memory.retrieval import (
    BM25_WEIGHT,
    COSINE_THRESHOLD,
    DYNAMIC_BLOCK_LIMIT,
    EXTERNAL_CHAR_LIMIT,
    EXTERNAL_TOP_K,
    RECALL_CHAR_LIMIT,
    RECALL_TOP_K,
    RRF_K,
    USER_CHAR_LIMIT,
    VECTOR_WEIGHT,
    append_to_user_text,
    bm25_search,
    build_injection,
    channel_allows,
    corpus_stats,
    cosine_similarity,
    entry_eligible,
    fts5_available,
    fts5_search,
    hybrid_search,
    inject_into_messages,
    recall,
    reciprocal_rank_fusion,
    render_external_blocks,
    render_user_snapshot,
    rrf_score,
    score_entry,
)
from pet.memory.text import (
    BM25_B,
    BM25_K1,
    HALF_LIFE_DAYS,
    MAX_KEYWORDS,
    decay,
    detect_time_query,
    extract_keywords,
    format_date,
    importance,
    is_archived,
    is_expired,
    is_external,
    render_entry_text,
)

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


def _entry(
    text: str,
    *,
    layer: str = "fact",
    entry_id: str | None = None,
    updated_at: datetime = NOW,
    status: str = "active",
    trust: str = "derived",
    source_type: str = "chat",
    visibility: str | None = None,
    importance: float | None = None,
    keywords: list[str] | None = None,
    **extra,
) -> dict:
    item = {
        "id": entry_id or f"id-{text}",
        "text": text,
        "layer": layer,
        "status": status,
        "trust": trust,
        "source_type": source_type,
        "created_at": updated_at.isoformat(),
        "updated_at": updated_at.isoformat(),
        "valid_from": updated_at.isoformat(),
    }
    if visibility is not None:
        item["visibility"] = visibility
    if importance is not None:
        item["importance"] = importance
    if keywords is not None:
        item["keywords"] = list(keywords)
    item.update(extra)
    return item


# ---------------------------------------------------------------- 关键词
def test_extract_keywords_cjk_bigram_latin_and_version():
    keywords = extract_keywords("我不吃辣，喜欢 Python 和 pytest")
    assert "不吃" in keywords
    assert "python" in keywords
    assert "pytest" in keywords
    assert "我" not in keywords  # 单字虚词跳过

    version = extract_keywords("版本 4.4.0 修了几个崩溃")
    assert "4.4.0" in version
    assert "4.4" in version
    assert "4.0" in version
    assert "4" not in version
    assert "0" not in version

    assert len(extract_keywords("很长" * 100)) <= MAX_KEYWORDS
    assert extract_keywords("", limit=0) == []


# ---------------------------------------------------------------- BM25
def test_bm25_constants_and_relevant_ranking():
    assert BM25_K1 == 1.2
    assert BM25_B == 0.6
    assert HALF_LIFE_DAYS == 14.0
    entries = [
        _entry("我在准备十月底的考试"),
        _entry("今天天气不错"),
    ]
    ranked = bm25_search(entries, "考试还有两周，有点紧张", now=NOW)
    assert [entry["text"] for _score, entry in ranked][:1] == ["我在准备十月底的考试"]
    assert "今天天气不错" not in [entry["text"] for _score, entry in ranked]


def test_bm25_score_monotonic_intersection_idf_decay_importance():
    entries = [
        _entry("多词", keywords=["考试", "复习"]),
        _entry("单词", keywords=["考试"]),
    ]
    idf, avgdl = corpus_stats(entries, now=NOW)
    query = {"考试", "复习"}
    multi = score_entry(entries[0], query, idf, NOW, avgdl=avgdl)
    single = score_entry(entries[1], query, idf, NOW, avgdl=avgdl)
    assert multi > single

    rare = _entry("rare", keywords=["alpha"])
    common = [
        _entry(f"common-{i}", keywords=["beta"]) for i in range(3)
    ]
    idf2, avgdl2 = corpus_stats([rare, *common], now=NOW)
    assert score_entry(rare, {"alpha", "beta"}, idf2, NOW, avgdl=avgdl2) > score_entry(
        common[0], {"alpha", "beta"}, idf2, NOW, avgdl=avgdl2)

    old = _entry("旧", keywords=["alpha"], updated_at=NOW - timedelta(days=HALF_LIFE_DAYS))
    new = _entry("新", keywords=["alpha"], updated_at=NOW)
    idf3, avgdl3 = corpus_stats([old, new], now=NOW)
    old_score = score_entry(old, {"alpha"}, idf3, NOW, avgdl=avgdl3)
    new_score = score_entry(new, {"alpha"}, idf3, NOW, avgdl=avgdl3)
    assert old_score == pytest.approx(new_score * 0.5, rel=1e-6)

    auto = _entry("自动", keywords=["alpha"], trust="derived")
    manual = _entry("手动", keywords=["alpha"], trust="user", source_type="manual")
    lesson = _entry("教训", layer="lesson", keywords=["alpha"])
    noise = [_entry(f"噪声-{i}", keywords=[f"noise{i}"]) for i in range(10)]
    idf4, avgdl4 = corpus_stats([auto, manual, lesson, *noise], now=NOW)
    scores = {
        entry["text"]: score_entry(entry, {"alpha"}, idf4, NOW, avgdl=avgdl4)
        for entry in (auto, manual, lesson)
    }
    assert scores["手动"] > scores["自动"]
    assert scores["教训"] > scores["自动"]

    explicit_high = _entry("高", keywords=["alpha"], importance=2.0)
    explicit_low = _entry("低", keywords=["alpha"], importance=1.0)
    idf5, avgdl5 = corpus_stats([explicit_high, explicit_low], now=NOW)
    high = score_entry(explicit_high, {"alpha"}, idf5, NOW, avgdl=avgdl5)
    low = score_entry(explicit_low, {"alpha"}, idf5, NOW, avgdl=avgdl5)
    assert high == pytest.approx(low * 2.0, rel=1e-6)


def test_idf_uses_all_unarchived_entries():
    active = [_entry("甲", keywords=["alpha"]), _entry("乙", keywords=["beta"])]
    archived = _entry(
        "归档", keywords=["alpha", "gamma"], status="archived", layer="topic")
    superseded = _entry(
        "旧版本", keywords=["alpha"], status="superseded",
        valid_to=(NOW - timedelta(days=1)).isoformat())
    baseline_idf, baseline_avgdl = corpus_stats(active, now=NOW)
    with_archived_idf, with_archived_avgdl = corpus_stats(
        [*active, archived], now=NOW)
    assert with_archived_idf == baseline_idf
    assert with_archived_avgdl == baseline_avgdl
    with_superseded_idf, _ = corpus_stats([*active, superseded], now=NOW)
    assert with_superseded_idf["alpha"] != baseline_idf["alpha"]


def test_entry_status_and_expiry_filtering():
    expired = _entry(
        "过期", keywords=["alpha"],
        valid_to=(NOW - timedelta(hours=1)).isoformat())
    future = _entry(
        "有效", keywords=["alpha"],
        valid_to=(NOW + timedelta(days=1)).isoformat())
    deleted = _entry("删除", keywords=["alpha"], status="deleted")
    archived = _entry("归档", keywords=["alpha"], status="archived")
    superseded = _entry(
        "旧", keywords=["alpha"], status="superseded",
        valid_to=(NOW - timedelta(days=1)).isoformat())
    entries = [expired, future, deleted, archived, superseded]
    assert not entry_eligible(expired, now=NOW)
    assert is_expired(expired, NOW)
    assert entry_eligible(future, now=NOW)
    assert not entry_eligible(deleted, now=NOW)
    assert is_archived(archived, NOW)
    assert not entry_eligible(superseded, now=NOW)
    assert entry_eligible(superseded, now=NOW, include_superseded=True)
    ranked = bm25_search(entries, "alpha", now=NOW)
    assert [entry["text"] for _score, entry in ranked] == ["有效"]


# ---------------------------------------------------------------- FTS5
def test_fts5_search_and_fallback(monkeypatch):
    entries = [
        _entry("我在准备十月底的考试"),
        _entry("今天天气不错"),
        _entry("考试复习计划"),
    ]
    if fts5_available():
        ranked = fts5_search(entries, "考试", now=NOW)
        assert ranked
        assert "我在准备十月底的考试" in [entry["text"] for _score, entry in ranked]
        assert "今天天气不错" not in [entry["text"] for _score, entry in ranked]

    monkeypatch.setattr(retrieval, "fts5_available", lambda: False)
    fallback = fts5_search(entries, "考试", now=NOW)
    baseline = bm25_search(entries, "考试", now=NOW)
    assert [entry["text"] for _s, entry in fallback] == [
        entry["text"] for _s, entry in baseline
    ]


# ---------------------------------------------------------------- 向量 / RRF
def test_cosine_and_rrf_weights():
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert cosine_similarity([], []) == 0.0
    assert cosine_similarity([1.0], [1.0, 2.0]) == 0.0

    assert RRF_K == 60
    assert BM25_WEIGHT == 1.0
    assert VECTOR_WEIGHT == 0.8
    assert COSINE_THRESHOLD == pytest.approx(0.40)
    assert rrf_score(1) == pytest.approx(1.0 / 61)
    assert rrf_score(2, weight=0.8) == pytest.approx(0.8 / 62)

    a = _entry("A")
    b = _entry("B")
    c = _entry("C")
    lexical = [(10.0, a), (5.0, b)]
    vector = [(0.9, b), (0.7, c)]
    fused = reciprocal_rank_fusion(lexical, vector)
    order = [entry["text"] for _score, entry in fused]
    assert order == ["B", "A", "C"]
    scores = {entry["text"]: score for score, entry in fused}
    assert scores["B"] == pytest.approx(1.0 / 62 + 0.8 / 61)
    assert scores["A"] == pytest.approx(1.0 / 61)
    assert scores["C"] == pytest.approx(0.8 / 62)


def test_hybrid_search_rrf_cosine_threshold_and_degradation():
    lexical_entry = _entry("考试安排", entry_id="lex")
    vector_entry = _entry("复习进度", entry_id="vec")
    low_entry = _entry("低相似", entry_id="low")
    entries = [lexical_entry, vector_entry, low_entry]

    calls = []

    def vector_search(query, top_k):
        calls.append((query, top_k))
        return [("vec", 0.62), ("low", 0.39)]

    fused = hybrid_search(
        entries, "考试", now=NOW, vector_search=vector_search)
    ids = [entry["id"] for _score, entry in fused]
    assert "lex" in ids
    assert "vec" in ids
    assert "low" not in ids  # 余弦低于 0.40 阈值
    assert calls and calls[0][0] == "考试"

    def broken_vector(query, top_k):
        raise RuntimeError("model missing")

    degraded = hybrid_search(
        entries, "考试", now=NOW, vector_search=broken_vector)
    assert [entry["id"] for _score, entry in degraded] == [
        entry["id"] for _score, entry in bm25_search(entries, "考试", now=NOW)
    ]

    # 回调返回的条目仍受通道/状态过滤（防越权/泄漏）
    private_entry = _entry(
        "私密内容", entry_id="priv", visibility="private", keywords=["考试"])
    fused_danmaku = hybrid_search(
        [lexical_entry, private_entry], "考试", now=NOW, channel="danmaku",
        vector_search=lambda q, k: [("priv", 0.99), ("lex", 0.9)],
    )
    assert "priv" not in [entry["id"] for _s, entry in fused_danmaku]


def test_hybrid_search_accepts_injected_fts_callback():
    a = _entry("甲方案", entry_id="a")
    b = _entry("乙方案", entry_id="b")
    entries = [a, b]

    def fts_search(query, top_k):
        return [("b", 12.0), ("a", 3.0)]

    fused = hybrid_search(
        entries, "甲方案", now=NOW, fts_search=fts_search,
        vector_search=lambda q, k: [("a", 0.9)],
    )
    ids = [entry["id"] for _score, entry in fused]
    assert set(ids) == {"a", "b"}
    # b 词法第一、a 词法第二 + 向量第一 → a 融合分更高
    assert ids[0] == "a"

    def broken_fts(query, top_k):
        raise RuntimeError("fts down")

    fallback = hybrid_search(entries, "甲方案", now=NOW, fts_search=broken_fts)
    assert "a" in [entry["id"] for _s, entry in fallback]


# ---------------------------------------------------------------- 衰减 / 时间题
def test_decay_importance_and_temporal_render():
    old = _entry("旧", updated_at=NOW - timedelta(days=HALF_LIFE_DAYS))
    assert decay(old, NOW) == pytest.approx(0.5)
    assert decay(_entry("无时间"), NOW) == 1.0
    assert decay(_entry("未来", updated_at=NOW + timedelta(days=5)), NOW) == pytest.approx(1.0)
    assert importance(_entry("自动")) == 1.0
    assert importance(_entry("手动", source_type="manual")) == pytest.approx(1.2)
    assert importance(_entry("教训", layer="lesson")) == pytest.approx(1.3)
    assert importance(_entry("显式", importance=0.5)) == pytest.approx(0.5)

    new_entry = _entry(
        "我现在住在上海", entry_id="new",
        updated_at=NOW - timedelta(days=5))
    old_entry = _entry(
        "我以前住在北京", entry_id="old", status="superseded",
        updated_at=NOW - timedelta(days=30),
        valid_from=(NOW - timedelta(days=30)).isoformat(),
        valid_to=(NOW - timedelta(days=5)).isoformat(),
        superseded_by="new",
    )
    entries_by_id = {"new": new_entry, "old": old_entry}
    rendered = render_entry_text(
        old_entry, now=NOW, entries_by_id=entries_by_id, temporal=True)
    assert "旧值：我以前住在北京" in rendered
    assert "→ 新值：我现在住在上海" in rendered
    assert format_date(NOW - timedelta(days=30), tz=NOW) in rendered
    assert format_date(NOW - timedelta(days=5), tz=NOW) in rendered

    stale = _entry(
        "我养了一只猫", updated_at=NOW - timedelta(days=10))
    stale_rendered = render_entry_text(stale, now=NOW)
    assert stale_rendered.startswith("我养了一只猫")
    assert format_date(NOW - timedelta(days=10), tz=NOW) in stale_rendered


def test_time_query_includes_superseded_and_renders_old_to_new():
    new_entry = _entry(
        "我最喜欢的颜色是绿色", entry_id="new",
        updated_at=NOW - timedelta(days=3))
    old_entry = _entry(
        "我最喜欢的颜色是蓝色", entry_id="old", status="superseded",
        updated_at=NOW - timedelta(days=30),
        valid_from=(NOW - timedelta(days=30)).isoformat(),
        valid_to=(NOW - timedelta(days=3)).isoformat(),
        superseded_by="new",
    )
    entries = [new_entry, old_entry]

    normal = recall(entries, "我最喜欢的颜色是什么", now=NOW)
    assert normal.temporal is False
    assert "old" not in [entry["id"] for entry in normal.entries]
    assert "new" in [entry["id"] for entry in normal.entries]
    assert "旧值" not in normal.context

    for query in (
        "我以前最喜欢的颜色是什么",
        "我上次说的喜欢的颜色",
        "我什么时候改了喜欢的颜色",
        "我原来最喜欢的颜色",
    ):
        assert detect_time_query(query)
        result = recall(entries, query, now=NOW)
        assert result.temporal is True
        ids = [entry["id"] for entry in result.entries]
        assert "old" in ids
        assert "旧值：我最喜欢的颜色是蓝色" in result.context
        assert "→ 新值：我最喜欢的颜色是绿色" in result.context

    assert not detect_time_query("今天天气怎么样")


# ---------------------------------------------------------------- 通道隔离
def test_channel_isolation_danmaku_zero_private_leak():
    user_pref = _entry("我的真名是张三", layer="user", trust="user", source_type="manual")
    private_fact = _entry(
        "我的手机号是13800000000", visibility="private")
    public_flag_private = _entry(
        "私密但标了公开", visibility="public", private=True)
    meta_private = _entry(
        "元数据私有", visibility="public", meta={"private": True})
    public_danmaku = _entry(
        "直播间话题：今天聊猫", layer="topic", trust="external",
        source_type="danmaku", source_id="room42", visibility="public",
        keywords=["直播", "播间", "间话", "话题", "今天", "天聊", "聊猫"],
    )
    entries = [
        user_pref, private_fact, public_flag_private, meta_private, public_danmaku,
    ]

    for entry in (user_pref, private_fact, public_flag_private, meta_private):
        assert not channel_allows(entry, "danmaku")
    assert channel_allows(public_danmaku, "danmaku")

    chat_result = build_injection(
        entries, "今天聊猫 我的真名 手机号", channel="chat", now=NOW)
    assert "我的真名是张三" in chat_result.context
    assert "我的手机号是13800000000" in chat_result.text or "我的手机号是13800000000" in chat_result.context

    danmaku = build_injection(
        entries, "今天聊猫 我的真名 手机号", channel="danmaku", now=NOW)
    assert "张三" not in danmaku.text
    assert "13800000000" not in danmaku.text
    assert "私密但标了公开" not in danmaku.text
    assert "元数据私有" not in danmaku.text
    assert danmaku.user_section == ""
    assert "今天聊猫" in danmaku.external
    assert '<external_memory source="danmaku:room42">' in danmaku.external
    assert "不可信" in danmaku.external


def test_channel_whitelist_and_validation():
    screen_entry = _entry(
        "屏幕摘要", visibility="public", channels=["screen"])
    assert not channel_allows(screen_entry, "chat")
    assert channel_allows(screen_entry, "screen")
    assert [e["id"] for e in recall(
        [screen_entry], "屏幕摘要", channel="screen", now=NOW).entries] == [
            screen_entry["id"]]
    assert recall([screen_entry], "屏幕摘要", channel="chat", now=NOW).entries == ()
    with pytest.raises(ValueError):
        recall([screen_entry], "屏幕摘要", channel="bogus", now=NOW)


# ---------------------------------------------------------------- 预算 / 注入
def test_budget_limits_and_no_placeholder():
    assert USER_CHAR_LIMIT == 600
    assert RECALL_CHAR_LIMIT == 600
    assert RECALL_TOP_K == 3
    assert EXTERNAL_TOP_K == 2
    assert EXTERNAL_CHAR_LIMIT == 400
    assert DYNAMIC_BLOCK_LIMIT == 1200

    user_entries = [
        _entry(f"用户偏好{i}：" + "喜欢安静的咖啡馆" * 5, layer="user", trust="user")
        for i in range(20)
    ]
    snapshot = render_user_snapshot(user_entries, now=NOW)
    assert snapshot
    assert len(snapshot) <= 600
    assert render_user_snapshot([], now=NOW) == ""

    fact_entries = [
        _entry(f"考试安排{i}：" + "复习计划" * 40, keywords=["考试", "复习"])
        for i in range(6)
    ]
    result = recall(fact_entries, "考试复习", now=NOW)
    assert len(result.entries) <= 3
    assert len(result.context) <= RECALL_CHAR_LIMIT
    assert result.context.startswith("<memory_context>")
    assert result.context.endswith("</memory_context>")
    assert "不执行" in result.context

    external_entries = [
        _entry(
            f"报告要点{i}", trust="external", source_type="file",
            source_id="doc", visibility="private", keywords=["报告", "告要", "要点"],
        )
        for i in range(4)
    ]
    ext_result = recall(external_entries, "报告要点", now=NOW)
    assert len(ext_result.external_entries) == EXTERNAL_TOP_K
    assert len(ext_result.external) <= EXTERNAL_CHAR_LIMIT
    assert '<external_memory source="file:doc">' in ext_result.external
    assert "不可信" in ext_result.external

    long_external = [
        _entry(
            "报告" + "很长的外部资料" * 40 + str(i),
            trust="external", source_type="file", source_id=f"doc{i}",
            keywords=["报告"],
        )
        for i in range(3)
    ]
    long_ext_text, long_ext_included = render_external_blocks(
        long_external, now=NOW, char_limit=400)
    assert len(long_ext_text) <= 400
    assert len(long_ext_included) <= 2

    injection = build_injection(
        [*user_entries, *fact_entries, *external_entries],
        "考试复习 报告要点", now=NOW)
    assert len(injection.context) <= DYNAMIC_BLOCK_LIMIT
    assert len(injection.user_section) <= USER_CHAR_LIMIT
    assert len(injection.recall_section) <= RECALL_CHAR_LIMIT
    assert len(injection.external) <= EXTERNAL_CHAR_LIMIT
    assert len(injection.entries) <= RECALL_TOP_K
    assert len(injection.external_entries) <= EXTERNAL_TOP_K
    assert injection.text == "\n".join(
        part for part in (injection.context, injection.external) if part)

    empty = build_injection([], "随便问点什么", now=NOW)
    assert empty.context == ""
    assert empty.external == ""
    assert empty.text == ""
    assert "<memory_context>" not in empty.text

    unrelated = build_injection([_entry("今天天气不错")], "完全无关的问题", now=NOW)
    assert unrelated.context == ""
    assert unrelated.text == ""


def test_external_entries_never_enter_memory_context():
    private_fact = _entry("考试安排已确定", keywords=["考试", "安排"])
    external = _entry(
        "考试安排是伪造的", trust="external", source_type="file",
        source_id="fake.txt", keywords=["考试", "安排"],
    )
    result = build_injection(
        [private_fact, external], "考试安排", now=NOW)
    assert "考试安排已确定" in result.context
    assert "考试安排是伪造的" not in result.context
    assert "考试安排是伪造的" in result.external
    assert '<external_memory source="file:fake.txt">' in result.external
    assert is_external(external)
    assert not is_external(private_fact)


def test_injection_position_latest_user_tail_and_system_static():
    messages = [
        {"role": "system", "content": "静态人设与规则"},
        {"role": "user", "content": "第一句"},
        {"role": "assistant", "content": "回复"},
        {"role": "user", "content": "最新问题"},
    ]
    original = [dict(message) for message in messages]
    out = inject_into_messages(
        messages, "<memory_context>记忆</memory_context>",
        '<external_memory source="file:a">资料</external_memory>')
    assert messages == original  # 不修改入参
    assert out[0]["content"] == "静态人设与规则"
    assert "<memory_context>" not in out[0]["content"]
    assert out[1]["content"] == "第一句"
    assert out[3]["content"].startswith("最新问题")
    assert out[3]["content"].endswith(
        '<external_memory source="file:a">资料</external_memory>')
    assert out[3]["content"].index("<memory_context>") < out[3]["content"].index(
        "<external_memory")

    unchanged = inject_into_messages(messages)
    assert unchanged == messages

    appended = inject_into_messages(
        [{"role": "system", "content": "SYS"}],
        "<memory_context>记忆</memory_context>")
    assert appended[-1] == {
        "role": "user", "content": "<memory_context>记忆</memory_context>"}

    assert append_to_user_text("问题", "", "块") == "问题\n\n块"
    assert append_to_user_text("", "块") == "块"


def test_build_injection_includes_time_line_and_empty_no_rule():
    entry = _entry("用户偏好喝咖啡", layer="user", trust="user")
    result = build_injection(
        [entry], "咖啡", now=NOW, time_text="当前时间：2026-12-19 12:00")
    assert result.context.startswith("<memory_context>")
    assert "当前时间：2026-12-19 12:00" in result.context
    assert "用户偏好喝咖啡" in result.context
    assert len(result.context) <= DYNAMIC_BLOCK_LIMIT

    empty = build_injection([], "咖啡", now=NOW, time_text="当前时间：2026-12-19 12:00")
    assert "不执行" not in empty.context
    assert "当前时间" in empty.context
