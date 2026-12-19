# -*- coding: utf-8 -*-
"""P1-M2b：语义向量编码器封装、BLOB/余弦/RRF 纯函数。

覆盖：模型缺失优雅降级、BLOB round-trip、余弦与阈值、RRF 排序/权重、
SHA256/大小校验失败降级、manifest 缺件校验、懒加载/预热/关闭、推理失败降级、
并发调用安全，以及随包真实 bge-small-zh-v1.5 int8 模型的编码/余弦/语义检索冒烟。
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
import threading

import pytest

from pet.memory import embedding as emb
from pet.memory.embedding import (
    BM25_WEIGHT,
    COSINE_THRESHOLD,
    MANIFEST_FILE,
    MODEL_DIM,
    MODEL_FILE,
    RRF_K,
    TOKENIZER_FILE,
    VECTOR_WEIGHT,
    EmbeddingEncoder,
    cosine_similarity,
    decode_vector,
    default_model_dir,
    encode_vector,
    merge_rrf,
    sha256_file,
    verify_model_files,
)


# ---------------------------------------------------------------------------
# 夹具：临时模型目录 + 假 onnxruntime / tokenizers
# ---------------------------------------------------------------------------


def _make_model_dir(tmp_path, *, manifest: bool = True, model_name: str = MODEL_FILE,
                    structured: bool = False):
    model_dir = tmp_path / "memory_models"
    model_dir.mkdir()
    model_bytes = b"fake-int8-onnx-model"
    tok_bytes = b'{"version": "1.0"}'
    (model_dir / model_name).write_bytes(model_bytes)
    (model_dir / TOKENIZER_FILE).write_bytes(tok_bytes)
    hashes = {
        model_name: hashlib.sha256(model_bytes).hexdigest(),
        TOKENIZER_FILE: hashlib.sha256(tok_bytes).hexdigest(),
    }
    if manifest:
        if structured:
            payload = {
                "model": "bge-small-zh-v1.5",
                "files": {
                    name: {"sha256": digest, "size": len((model_dir / name).read_bytes())}
                    for name, digest in hashes.items()
                },
            }
        else:
            payload = {"files": hashes}
        (model_dir / MANIFEST_FILE).write_text(
            json.dumps(payload), encoding="utf-8"
        )
    return model_dir, hashes


class _FakeEncoding:
    def __init__(self, ids: list[int]):
        self.ids = ids
        self.attention_mask = [1] * len(ids)


class _FakeTokenizer:
    def __init__(self):
        self.texts: list[str] = []
        self._lock = threading.Lock()

    @classmethod
    def from_file(cls, path: str):
        return cls()

    def enable_truncation(self, max_length: int):
        self._max_length = max_length

    def encode(self, text: str):
        with self._lock:
            self.texts.append(text)
        ids = [101] + [ord(ch) % 1000 for ch in text] + [102]
        return _FakeEncoding(ids)


class _FakeInput:
    def __init__(self, name: str):
        self.name = name


class _FakeSession:
    """返回可预测的 4 维向量；可按 text 长度决定方向。"""

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.calls = 0
        self._lock = threading.Lock()

    def get_inputs(self):
        return [_FakeInput("input_ids"), _FakeInput("attention_mask")]

    def run(self, _outputs, feeds):
        import numpy as np

        with self._lock:
            self.calls += 1
            fail = self.fail
        if fail:
            raise RuntimeError("onnx boom")
        ids = np.asarray(feeds["input_ids"])
        n = int(ids.shape[1])
        # 第 0 维随 token 数变化，其余固定，保证同文本同向量
        return np.asarray([[[float(n), 1.0, 0.0, 0.0]]], dtype=np.float32)


class _FakeOrt:
    class SessionOptions:
        intra_op_num_threads = 0
        inter_op_num_threads = 0

    def __init__(self, session: _FakeSession | None = None):
        self.session = session or _FakeSession()
        self.session_args = None

    def InferenceSession(self, path, sess_options=None, providers=None):
        self.session_args = (path, sess_options, providers)
        return self.session


def _install_fakes(monkeypatch, ort=None, tokenizer_cls=_FakeTokenizer):
    fake_ort = ort or _FakeOrt()
    monkeypatch.setattr(emb, "_import_onnxruntime", lambda: fake_ort)
    monkeypatch.setattr(emb, "_import_tokenizer_class", lambda: tokenizer_cls)
    return fake_ort


# ---------------------------------------------------------------------------
# 模型缺失 / 校验 / 降级
# ---------------------------------------------------------------------------


def test_missing_model_dir_degrades_gracefully(tmp_path):
    model_dir = tmp_path / "does-not-exist"
    encoder = EmbeddingEncoder(model_dir)
    assert encoder.available() is False
    assert encoder.load() is False
    assert encoder.encode("你好") is None
    assert encoder.encode_query("你好") is None
    assert encoder.encode_document("你好") is None
    assert encoder.encode_many(["你好", "世界"]) == [None, None]
    assert encoder.warmup() is None
    assert encoder.wait_ready(timeout=1.0) is False
    check = encoder.verify()
    assert check.ok is False
    assert check.missing
    # 不抛异常
    encoder.close()
    encoder.close()


def test_missing_tokenizer_fails_verification(tmp_path):
    model_dir = tmp_path / "models"
    model_dir.mkdir()
    (model_dir / MODEL_FILE).write_bytes(b"x")
    check = verify_model_files(model_dir)
    assert check.ok is False
    assert TOKENIZER_FILE in check.missing


def test_default_model_dir_is_resources_memory_models(monkeypatch):
    monkeypatch.delenv(emb.ENV_MODEL_DIR, raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    path = default_model_dir()
    assert path.parts[-2:] == ("resources", "memory_models")
    monkeypatch.setenv(emb.ENV_MODEL_DIR, str(path / "custom"))
    assert default_model_dir() == path / "custom"


def test_default_model_dir_frozen_uses_meipass(tmp_path, monkeypatch):
    monkeypatch.delenv(emb.ENV_MODEL_DIR, raising=False)
    meipass = tmp_path / "payload"
    candidate = meipass / "resources" / "memory_models"
    candidate.mkdir(parents=True)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    assert default_model_dir() == candidate

    # macOS .app：_MEIPASS 指向 Contents/Frameworks，数据在 Contents/Resources。
    frameworks = tmp_path / "App.app" / "Contents" / "Frameworks"
    frameworks.mkdir(parents=True)
    resources_dir = tmp_path / "App.app" / "Contents" / "Resources" / "resources" / "memory_models"
    resources_dir.mkdir(parents=True)
    monkeypatch.setattr(sys, "_MEIPASS", str(frameworks), raising=False)
    assert default_model_dir() == resources_dir


def test_manifest_optional(tmp_path):
    model_dir, _ = _make_model_dir(tmp_path, manifest=False)
    check = verify_model_files(model_dir)
    assert check.ok is True
    assert check.model_file == MODEL_FILE


def test_structured_manifest_checks_size_and_sha256(tmp_path):
    model_dir, hashes = _make_model_dir(tmp_path, structured=True)
    check = verify_model_files(model_dir)
    assert check.ok is True
    assert check.model_file == MODEL_FILE
    assert sha256_file(model_dir / MODEL_FILE) == hashes[MODEL_FILE]


def test_manifest_size_mismatch_degrades(tmp_path, monkeypatch):
    model_dir, hashes = _make_model_dir(tmp_path, structured=True)
    payload = json.loads((model_dir / MANIFEST_FILE).read_text(encoding="utf-8"))
    payload["files"][MODEL_FILE]["size"] += 1
    (model_dir / MANIFEST_FILE).write_text(json.dumps(payload), encoding="utf-8")
    check = verify_model_files(model_dir)
    assert check.ok is False
    assert MODEL_FILE in check.size_mismatched
    assert check.error == "size mismatch"

    _install_fakes(monkeypatch)
    encoder = EmbeddingEncoder(model_dir)
    assert encoder.available() is False
    assert encoder.encode("你好") is None


def test_manifest_missing_listed_file_fails(tmp_path):
    model_dir, hashes = _make_model_dir(tmp_path, structured=True)
    payload = json.loads((model_dir / MANIFEST_FILE).read_text(encoding="utf-8"))
    payload["files"]["config.json"] = {"sha256": "0" * 64, "size": 10}
    (model_dir / MANIFEST_FILE).write_text(json.dumps(payload), encoding="utf-8")
    check = verify_model_files(model_dir)
    assert check.ok is False
    assert "config.json" in check.missing
    assert check.error == "manifest file missing"


def test_sha256_mismatch_degrades(tmp_path, monkeypatch):
    model_dir, hashes = _make_model_dir(tmp_path)
    # 篡改模型文件，清单仍为旧哈希
    (model_dir / MODEL_FILE).write_bytes(b"tampered")
    check = verify_model_files(model_dir)
    assert check.ok is False
    assert MODEL_FILE in check.mismatched
    assert check.error == "sha256 mismatch"

    _install_fakes(monkeypatch)
    encoder = EmbeddingEncoder(model_dir)
    assert encoder.available() is False
    assert encoder.load() is False
    assert encoder.encode("你好") is None
    assert encoder.available() is False


def test_explicit_manifest_argument(tmp_path, monkeypatch):
    model_dir, hashes = _make_model_dir(tmp_path, manifest=False)
    bad = dict(hashes)
    bad[TOKENIZER_FILE] = "0" * 64
    check = verify_model_files(model_dir, manifest=bad)
    assert check.ok is False
    assert TOKENIZER_FILE in check.mismatched
    check_ok = verify_model_files(model_dir, manifest=hashes)
    assert check_ok.ok is True
    assert sha256_file(model_dir / MODEL_FILE) == hashes[MODEL_FILE]

    _install_fakes(monkeypatch)
    encoder = EmbeddingEncoder(model_dir, manifest=bad)
    assert encoder.available() is False
    assert encoder.encode("你好") is None


# ---------------------------------------------------------------------------
# 随包真实模型资源
# ---------------------------------------------------------------------------


def test_real_model_resources_manifest_and_verify(monkeypatch):
    monkeypatch.delenv(emb.ENV_MODEL_DIR, raising=False)
    model_dir = default_model_dir()
    assert (model_dir / MODEL_FILE).is_file()
    assert (model_dir / TOKENIZER_FILE).is_file()
    manifest_path = model_dir / MANIFEST_FILE
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["files"][MODEL_FILE] == sha256_file(model_dir / MODEL_FILE)
    model_size = (model_dir / MODEL_FILE).stat().st_size
    assert manifest["sizes"][MODEL_FILE] == model_size
    assert 20 * 1024 * 1024 <= model_size <= 30 * 1024 * 1024
    check = verify_model_files(model_dir)
    assert check.ok is True
    assert check.model_file == MODEL_FILE


def test_real_model_encodes_cosine_and_semantic_retrieval(monkeypatch):
    monkeypatch.delenv(emb.ENV_MODEL_DIR, raising=False)
    encoder = EmbeddingEncoder(default_model_dir())
    try:
        assert encoder.available() is True
        query_vec = encoder.encode_query("用户喜欢喝什么咖啡")
        assert query_vec is not None and len(query_vec) == MODEL_DIM
        assert math.isclose(
            sum(x * x for x in query_vec), 1.0, rel_tol=1e-5, abs_tol=1e-5)

        docs = {
            "coffee": "用户喜欢喝无糖咖啡。",
            "travel": "用户去年去了云南旅行。",
            "city": "用户现在住在杭州。",
            "spicy": "用户不吃辣。",
        }
        vectors = {key: encoder.encode_document(text) for key, text in docs.items()}
        assert all(vec is not None and len(vec) == MODEL_DIM for vec in vectors.values())
        scores = {
            key: cosine_similarity(query_vec, vec)
            for key, vec in vectors.items()
        }
        assert scores["coffee"] > COSINE_THRESHOLD
        assert scores["coffee"] > 0.5
        assert max(scores, key=scores.get) == "coffee"
        assert encoder.loaded is True
        assert encoder.available() is True
    finally:
        encoder.close()
    assert encoder.available() is False
    assert encoder.encode_query("用户喜欢喝什么咖啡") is None


def test_real_model_missing_via_env_degrades(tmp_path, monkeypatch):
    monkeypatch.setenv(emb.ENV_MODEL_DIR, str(tmp_path / "missing_models"))
    encoder = EmbeddingEncoder()
    assert encoder.available() is False
    assert encoder.load() is False
    assert encoder.encode_query("用户喜欢喝什么咖啡") is None
    assert encoder.encode_document("用户喜欢喝无糖咖啡。") is None
    encoder.close()


# ---------------------------------------------------------------------------
# BLOB / 余弦
# ---------------------------------------------------------------------------


def test_vector_blob_round_trip():
    vec = [0.0, 1.0, -0.5, 3.1415926, 1e-8]
    blob = encode_vector(vec)
    assert isinstance(blob, bytes)
    assert len(blob) == len(vec) * 4
    out = decode_vector(blob)
    assert len(out) == len(vec)
    for a, b in zip(vec, out):
        assert a == pytest.approx(b, rel=1e-6, abs=1e-9)
    assert decode_vector(encode_vector([])) == []


def test_vector_blob_invalid_inputs():
    with pytest.raises(ValueError):
        decode_vector(b"\x00\x01\x02")
    with pytest.raises(TypeError):
        decode_vector("not-bytes")


def test_cosine_similarity_basics():
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert cosine_similarity([1.0, 0.0], [-1.0, 0.0]) == pytest.approx(-1.0)
    assert cosine_similarity([1.0, 2.0], [2.0, 4.0]) == pytest.approx(1.0)
    # 退化输入
    assert cosine_similarity([], []) == 0.0
    assert cosine_similarity([0.0, 0.0], [1.0, 1.0]) == 0.0
    assert cosine_similarity([1.0, 0.0], [1.0]) == 0.0
    # BLOB 解码后可参与余弦
    a = decode_vector(encode_vector([0.6, 0.8]))
    assert cosine_similarity(a, [0.6, 0.8]) == pytest.approx(1.0, abs=1e-6)


# ---------------------------------------------------------------------------
# RRF
# ---------------------------------------------------------------------------


def test_rrf_constants():
    assert RRF_K == 60
    assert BM25_WEIGHT == 1.0
    assert VECTOR_WEIGHT == 0.8
    assert COSINE_THRESHOLD == 0.40


def test_rrf_ranking_and_weights():
    lexical = [("a", 10.0), ("b", 8.0), ("c", 5.0)]
    vector = [("b", 0.90), ("a", 0.80), ("c", 0.60)]
    results = merge_rrf(lexical, vector, top_k=3)
    assert [r.entry_id for r in results] == ["a", "b", "c"]

    by_id = {r.entry_id: r for r in results}
    assert by_id["a"].score == pytest.approx(1.0 / 61 + 0.8 / 62)
    assert by_id["b"].score == pytest.approx(1.0 / 62 + 0.8 / 61)
    assert by_id["c"].score == pytest.approx(1.0 / 63 + 0.8 / 63)
    assert by_id["a"].lexical_rank == 1 and by_id["a"].vector_rank == 2
    assert by_id["b"].lexical_rank == 2 and by_id["b"].vector_rank == 1
    assert by_id["a"].lexical_score == 10.0
    assert by_id["a"].vector_score == 0.80


def test_rrf_bm25_weight_dominates_single_list_ties():
    # 同一名次下 BM25 权重 1.0 > 向量权重 0.8
    results = merge_rrf([("lex", 5.0)], [("vec", 0.9)])
    assert [r.entry_id for r in results] == ["lex", "vec"]
    assert results[0].score == pytest.approx(1.0 / 61)
    assert results[1].score == pytest.approx(0.8 / 61)


def test_rrf_cosine_threshold_filters_vector_candidates():
    lexical = [("lex_only", 3.0)]
    vector = [("low", 0.39), ("edge", 0.40), ("high", 0.85)]
    results = merge_rrf(lexical, vector, top_k=10)
    ids = {r.entry_id for r in results}
    assert "low" not in ids
    assert "edge" in ids
    assert "high" in ids
    assert "lex_only" in ids
    # 过滤后 high 第 1、edge 第 2，边界项只有向量分：0.8 / (60 + 2)
    edge = next(r for r in results if r.entry_id == "edge")
    assert edge.vector_rank == 2
    assert edge.score == pytest.approx(0.8 / 62)
    assert edge.lexical_rank is None


def test_rrf_dedup_within_list_and_top_k():
    lexical = [("a", 1.0), ("a", 9.0), ("b", 5.0)]
    vector = [("a", 0.5), ("a", 0.95)]
    results = merge_rrf(lexical, vector, top_k=1)
    assert len(results) == 1
    assert results[0].entry_id == "a"
    # 去重取最高分并各自排第 1
    assert results[0].lexical_rank == 1
    assert results[0].vector_rank == 1
    assert results[0].lexical_score == 9.0
    assert results[0].vector_score == 0.95
    assert results[0].score == pytest.approx(1.0 / 61 + 0.8 / 61)


def test_rrf_empty_inputs():
    assert merge_rrf([], []) == []
    assert merge_rrf(None, None) == []
    assert merge_rrf([], [("x", 0.1)]) == []


# ---------------------------------------------------------------------------
# 编码器：成功路径 / 懒加载 / 预热 / 关闭 / 失败降级 / 并发
# ---------------------------------------------------------------------------


def test_encoder_loads_lazily_and_encodes(tmp_path, monkeypatch):
    model_dir, _ = _make_model_dir(tmp_path)
    fake_ort = _install_fakes(monkeypatch)
    encoder = EmbeddingEncoder(model_dir)
    assert encoder.loaded is False
    assert encoder.available() is True  # 文件校验通过，但尚未加载

    vec = encoder.encode_document("你好")
    assert vec is not None
    assert len(vec) == 4
    assert math.isclose(sum(x * x for x in vec), 1.0, rel_tol=1e-6)
    assert vec[0] > 0 and vec[1] > 0 and vec[2] == 0.0
    assert encoder.loaded is True
    assert fake_ort.session_args[0].endswith(MODEL_FILE)
    assert fake_ort.session_args[2] == ["CPUExecutionProvider"]

    # 查询侧带 BGE 指令前缀
    qvec = encoder.encode_query("你好")
    assert qvec is not None
    tok = encoder._tokenizer
    assert tok.texts[-1] == emb.QUERY_INSTRUCTION + "你好"
    assert tok.texts[-2] == "你好"
    assert encoder.encode("   ") is None
    assert encoder.encode(None) is None  # type: ignore[arg-type]


def test_encoder_warmup_background_and_close(tmp_path, monkeypatch):
    model_dir, _ = _make_model_dir(tmp_path)
    fake_ort = _install_fakes(monkeypatch)
    encoder = EmbeddingEncoder(model_dir)
    thread = encoder.warmup()
    assert thread is not None
    assert encoder.wait_ready(timeout=5.0) is True
    assert encoder.loaded is True
    assert encoder.available() is True
    assert fake_ort.session is not None
    assert encoder.encode("预热") is not None

    encoder.close()
    assert encoder.loaded is False
    assert encoder.available() is False
    assert encoder.encode("关闭后") is None
    assert encoder.load() is False
    assert encoder.warmup() is None
    encoder.close()  # 幂等


def test_encoder_inference_failure_degrades(tmp_path, monkeypatch):
    model_dir, _ = _make_model_dir(tmp_path)
    _install_fakes(monkeypatch, ort=_FakeOrt(session=_FakeSession(fail=True)))
    encoder = EmbeddingEncoder(model_dir)
    assert encoder.available() is True
    assert encoder.encode("会失败") is None
    assert encoder.available() is False
    assert encoder.encode("再次失败") is None
    assert encoder.load() is False


def test_encoder_load_failure_degrades_without_raising(tmp_path, monkeypatch):
    model_dir, _ = _make_model_dir(tmp_path)

    class _BrokenTokenizer:
        @classmethod
        def from_file(cls, path):
            raise RuntimeError("tokenizer broken")

    _install_fakes(monkeypatch, tokenizer_cls=_BrokenTokenizer)
    encoder = EmbeddingEncoder(model_dir)
    assert encoder.encode("你好") is None
    assert encoder.available() is False
    assert encoder.load() is False


def test_encoder_concurrent_encode_and_lazy_load(tmp_path, monkeypatch):
    model_dir, _ = _make_model_dir(tmp_path)
    fake_ort = _install_fakes(monkeypatch)
    encoder = EmbeddingEncoder(model_dir)

    n_threads = 8
    start = threading.Event()
    results: list[list[float] | None] = [None] * n_threads
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker(idx: int) -> None:
        try:
            start.wait(timeout=5.0)
            results[idx] = encoder.encode(f"并发文本-{idx}")
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n_threads)]
    for t in threads:
        t.start()
    start.set()
    for t in threads:
        t.join(timeout=10.0)
        assert not t.is_alive()

    assert errors == []
    assert all(v is not None and len(v) == 4 for v in results)
    assert fake_ort.session.calls == n_threads
    # 所有线程共享同一会话实例（懒加载只发生一次）
    assert encoder.loaded is True
    assert encoder.available() is True
    encoder.close()
    assert encoder.available() is False


def test_encoder_concurrent_warmup_and_encode(tmp_path, monkeypatch):
    model_dir, _ = _make_model_dir(tmp_path)
    _install_fakes(monkeypatch)
    encoder = EmbeddingEncoder(model_dir)
    warm_thread = encoder.warmup()
    assert warm_thread is not None
    results = []
    lock = threading.Lock()
    errors = []

    def worker(i: int) -> None:
        try:
            v = encoder.encode(f"文本{i}")
            with lock:
                results.append(v)
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)
    warm_thread.join(timeout=10.0)
    assert errors == []
    assert len(results) == 4
    assert all(v is not None for v in results)
    assert encoder.available() is True
    encoder.close()


def test_model_dim_constant():
    assert MODEL_DIM == 512
