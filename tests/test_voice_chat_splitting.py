# -*- coding: utf-8 -*-
"""分句改进（参考 D:\\AI-video 字幕断句优势迁移，2026-12-17）：
ASCII 标点断句 + 数字/缩写守卫、尾碎块持一拍、均衡硬切、整词不拆、阈值参数化。
"""
import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from pet.chat_reply_voice import split_sentences
from realtime_voice_chat.service import VoiceChatService, _split_clauses
from realtime_voice_chat.tts import StreamFormat, TtsStream


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


# ---- _split_clauses：ASCII 标点 + 点号守卫 ----

def test_ascii_punctuation_breaks():
    frags, rest = _split_clauses("Hello world! How are you? Fine; ok")
    assert frags == ["Hello world!", " How are you?", " Fine;"]
    assert rest == " ok"


def test_dot_between_digits_not_break():
    frags, rest = _split_clauses("版本V4.1和3.5万还有192.168.0.1结束")
    assert frags == []
    assert rest == "版本V4.1和3.5万还有192.168.0.1结束"


def test_dot_abbreviation_not_break():
    frags, rest = _split_clauses("e.g. this is fine")
    assert frags == []
    assert rest == "e.g. this is fine"


def test_dot_sentence_end_breaks():
    frags, rest = _split_clauses("Done. Next one")
    assert frags == ["Done."]
    assert rest == " Next one"


def test_ellipsis_run_breaks_after_run():
    frags, rest = _split_clauses("Wait... then go")
    assert frags == ["Wait..."]
    assert rest == " then go"


def test_url_dot_not_break():
    frags, rest = _split_clauses("见 http://x.com/a 说明")
    assert frags == []


def test_cjk_still_breaks():
    frags, rest = _split_clauses("你好，世界。再见")
    assert frags == ["你好，", "世界。"]
    assert rest == "再见"


# ---- 均衡硬切 + 整词不拆 ----

def test_hard_split_balanced_no_tiny_tail():
    text = "字" * 167
    parts = split_sentences(text)
    assert all(len(p) <= 80 for p in parts)
    assert sum(len(p) for p in parts) == 167
    assert min(len(p) for p in parts) >= 40, parts  # 不许 80/80/7 的小尾巴


def test_hard_split_keeps_latin_word_whole():
    text = "前缀" * 30 + "DeepSeek" + "后缀" * 30
    parts = split_sentences(text)
    joined = "".join(parts)
    assert "DeepSeek" in joined
    assert not any(p.endswith("Deep") or p.startswith("Seek") for p in parts), parts


def test_hard_split_no_loss_300():
    parts = split_sentences("啊" * 300)
    assert sum(len(p) for p in parts) == 300
    assert all(len(p) <= 80 for p in parts)


# ---- service：句末集合统一 + 尾碎块持一拍 + 阈值参数化 ----

class FakeChat(QObject):
    delta = Signal(str, str)
    finished = Signal(str, str)
    error = Signal(str, str)

    def __init__(self):
        super().__init__()
        self._n = 0

    def send(self, messages, config, request_id=None):
        self._n += 1
        return f"rid{self._n}"

    def stop(self):
        pass


class FakeTts:
    def open_stream(self, text, plan=None):
        return TtsStream(StreamFormat(32000), [b"\x00\x01" * 1600])


class RecPlayer:
    sample_rate = 32000

    def open(self, *a, **k):
        pass

    def write(self, pcm):
        pass

    def reset(self):
        pass


def make_service(**kwargs):
    return VoiceChatService(chat_service=FakeChat(), provider_config=object(),
                            tts=FakeTts(), player=RecPlayer(), asr_key="", **kwargs)


def drain(svc):
    out = []
    while True:
        try:
            out.append(svc._sentences.get_nowait()[1])
        except Exception:
            return out


def test_ascii_sentence_end_emits_early(qapp):
    svc = make_service()
    svc._on_final("问")
    svc._on_delta(svc._llm_rid, "Really good! ")
    assert drain(svc) == ["Really good!"]


def test_semicolon_counts_as_sentence_end(qapp):
    svc = make_service()
    svc._on_final("问")
    svc._on_delta(svc._llm_rid, "第一句；")
    assert drain(svc) == ["第一句；"]


def test_first_fragment_not_held(qapp):
    svc = make_service()
    svc._on_final("问")
    svc._on_delta(svc._llm_rid, "我觉得今天适合摸鱼，")
    assert drain(svc) == ["我觉得今天适合摸鱼，"]


def test_nonfirst_tail_fragment_held_one_beat(qapp):
    svc = make_service()
    svc._on_final("问")
    svc._on_delta(svc._llm_rid, "第一句完整在这里，")  # 首块发射
    drain(svc)
    svc._on_delta(svc._llm_rid, "第二句也完整，")  # 非首块、非句末 → 持一拍
    assert drain(svc) == []
    svc._on_delta(svc._llm_rid, "第三句来了。")  # 下一拍合并释放
    got = drain(svc)
    assert got == ["第二句也完整，第三句来了。"]


def test_finished_flushes_held(qapp):
    svc = make_service()
    svc._on_final("问")
    svc._on_delta(svc._llm_rid, "第一句完整在这里，")
    drain(svc)
    svc._on_delta(svc._llm_rid, "嗯")
    assert drain(svc) == []
    svc._on_finished(svc._llm_rid, "第一句完整在这里，嗯")
    assert drain(svc) == ["嗯"]


def test_thresholds_parameterized(qapp):
    svc = make_service(first_fragment_chars=4, min_fragment_chars=20)
    svc._on_final("问")
    svc._on_delta(svc._llm_rid, "四字首块，")
    assert drain(svc) == ["四字首块，"]


def test_netflix_cap_emits_long_clause_without_punctuation(qapp):
    """奈飞口径上限（中文两行×16字≈32）：无标点长子句到上限也发射（整词守卫）。"""
    svc = make_service()
    svc._on_final("问")
    svc._on_delta(svc._llm_rid, "啊" * 40)
    got = drain(svc)
    assert got and all(len(s) <= 32 for s in got), got
    assert sum(len(s) for s in got) + len(svc._pending) + len(svc._held) + len(svc._buffer) == 40


def test_word_safe_cut_protects_decimal_number():
    from realtime_voice_chat.speech_text import _word_safe_cut

    text = "价格是3.5元"
    cut = _word_safe_cut(text, 4)  # 切在 '3' 与 '.' 之间
    assert text[:cut] == "价格是3.5"
    assert _word_safe_cut("版本V4.1好", 4) == 6
    assert _word_safe_cut("3.5", 1) == 3
