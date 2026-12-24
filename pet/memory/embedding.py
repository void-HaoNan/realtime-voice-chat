# -*- coding: utf-8 -*-
"""记忆语义向量层：bge-small-zh-v1.5 int8 ONNX 编码器封装 + 向量/RRF 纯函数。

设计约束：
- 纯标准库；``onnxruntime`` / ``tokenizers`` / ``numpy`` 只在真正加载/推理时
  惰性导入，缺失即降级；
- 模型目录默认 ``resources/memory_models/``（冻结包取 ``sys._MEIPASS`` 为根），
  可通过构造参数或环境变量 ``PET_MEMORY_MODEL_DIR`` 覆盖；模型固定为
  ``bge-small-zh-v1.5-int8.onnx``，清单 ``manifest.json`` 存在时校验文件大小与
  SHA256；
- 模型缺失、清单校验失败、加载失败、推理失败一律不抛异常：
  ``available()`` 变为 False，``encode()`` 返回 None，调用方退化为纯 BM25；
- 提供 float32 BLOB 编解码、余弦相似度与词法/向量 RRF 合并（k=60，BM25 权重
  1.0 / 向量权重 0.8，余弦阈值 0.40）。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sys
import threading
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

MODEL_NAME = "bge-small-zh-v1.5"
MODEL_DIM = 512
MAX_SEQ_LEN = 512
MODEL_FILE = "bge-small-zh-v1.5-int8.onnx"
TOKENIZER_FILE = "tokenizer.json"
MANIFEST_FILE = "manifest.json"

#: BGE 中文检索查询指令（查询侧加前缀，文档侧不加）。
QUERY_INSTRUCTION = "为这个句子生成表示以用于检索相关文章："

RRF_K = 60
BM25_WEIGHT = 1.0
VECTOR_WEIGHT = 0.8
COSINE_THRESHOLD = 0.40

ENV_MODEL_DIR = "PET_MEMORY_MODEL_DIR"

_HASH_CHUNK = 1024 * 1024

_VERIFY_CACHE: dict[tuple[Any, ...], "ModelCheck"] = {}
_VERIFY_CACHE_LOCK = threading.Lock()
_VERIFY_CACHE_LIMIT = 32

_SHARED_ENCODERS: dict[str, "EmbeddingEncoder"] = {}
_SHARED_ENCODERS_LOCK = threading.Lock()


def default_model_dir() -> Path:
    """默认模型目录：``resources/memory_models/``，环境变量可覆盖。

    冻结包按 ``sys._MEIPASS`` 为根（PyInstaller onedir 载荷目录）；macOS ``.app``
    若把数据放在 ``Contents/Resources``，而 ``_MEIPASS`` 指向 ``Contents/Frameworks``，
    则回退到同级的 ``Contents/Resources/resources/memory_models``。
    """
    env = os.environ.get(ENV_MODEL_DIR)
    if env:
        return Path(env)
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        root = Path(meipass)
        candidate = root / "resources" / "memory_models"
        if candidate.is_dir():
            return candidate
        mac_candidate = root.parent / "Resources" / "resources" / "memory_models"
        if mac_candidate.is_dir():
            return mac_candidate
        return candidate
    return Path(__file__).resolve().parents[2] / "resources" / "memory_models"


@dataclass(frozen=True)
class ModelCheck:
    """模型文件校验结果。"""

    ok: bool
    missing: tuple[str, ...] = ()
    mismatched: tuple[str, ...] = ()
    size_mismatched: tuple[str, ...] = ()
    model_file: str = ""
    error: str = ""


def sha256_file(path: str | os.PathLike[str]) -> str:
    """分块计算文件 SHA256 十六进制摘要。"""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(_HASH_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_manifest(raw: Any) -> tuple[dict[str, str], dict[str, int]] | None:
    """把 manifest 归一为 ``(hashes, sizes)``。

    支持两种条目形式：``{"file": "sha256"}``（简写）与
    ``{"file": {"sha256": "...", "size": 123}}``（结构化，资源目录使用）。
    根节点可带 ``files`` 包装或直接以文件名为键；非法返回 None。
    """
    if not isinstance(raw, dict):
        return None
    files = raw.get("files") if isinstance(raw.get("files"), dict) else raw
    if not isinstance(files, dict):
        return None
    hashes: dict[str, str] = {}
    sizes: dict[str, int] = {}
    for key, value in files.items():
        if not isinstance(key, str) or not key:
            continue
        if isinstance(value, str) and value.strip():
            hashes[key] = value.strip().lower()
        elif isinstance(value, dict):
            digest = value.get("sha256") or value.get("sha")
            if isinstance(digest, str) and digest.strip():
                hashes[key] = digest.strip().lower()
            size = value.get("size")
            if isinstance(size, int) and not isinstance(size, bool) and size >= 0:
                sizes[key] = size
    extra_sizes = raw.get("sizes")
    if isinstance(extra_sizes, dict):
        for key, value in extra_sizes.items():
            if (isinstance(key, str) and key
                    and isinstance(value, int) and not isinstance(value, bool)
                    and value >= 0):
                sizes[key] = value
    if not hashes and not sizes:
        return None
    return hashes, sizes


def _read_manifest(model_dir: Path) -> tuple[dict[str, str], dict[str, int]] | None:
    """读取 ``manifest.json``；缺失或格式非法返回 None（清单可缺省）。"""
    path = model_dir / MANIFEST_FILE
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return _normalize_manifest(raw)


def _file_signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (int(stat.st_mtime_ns), int(stat.st_size))


def _verify_cache_key(
    base: Path,
    hashes: dict[str, str],
    sizes: dict[str, int],
) -> tuple[Any, ...] | None:
    names = [MODEL_FILE, TOKENIZER_FILE, MANIFEST_FILE, *sorted(set(hashes) | set(sizes))]
    signature: list[tuple[str, tuple[int, int] | None]] = []
    for name in dict.fromkeys(names):
        signature.append((name, _file_signature(base / name)))
    manifest_items = tuple(sorted(hashes.items()))
    size_items = tuple(sorted(sizes.items()))
    return (
        str(base.resolve()) if base.exists() else str(base),
        tuple(signature),
        manifest_items,
        size_items,
    )


def verify_model_files(
    model_dir: str | os.PathLike[str] | None = None,
    manifest: dict[str, Any] | None = None,
) -> ModelCheck:
    """校验模型目录：必需文件存在 + 清单文件大小/SHA256（清单可缺省）。

    ``manifest`` 显式传入时优先使用；否则尝试读取目录内 ``manifest.json``。
    清单列出的文件缺失、大小不符或 SHA256 不符都判失败；不抛异常。
    校验结果按「路径 + 文件 mtime/size + 清单内容」缓存，避免重复哈希大模型文件。
    """
    try:
        base = Path(model_dir) if model_dir is not None else default_model_dir()
    except Exception as exc:  # 路径非法
        return ModelCheck(ok=False, error=str(exc))
    normalized = _normalize_manifest(manifest) if manifest is not None else _read_manifest(base)
    hashes, sizes = normalized if normalized is not None else ({}, {})
    cache_key = _verify_cache_key(base, hashes, sizes)
    if cache_key is not None:
        with _VERIFY_CACHE_LOCK:
            cached = _VERIFY_CACHE.get(cache_key)
        if cached is not None:
            return cached
    result = _verify_model_files_uncached(base, hashes, sizes)
    if cache_key is not None:
        with _VERIFY_CACHE_LOCK:
            if len(_VERIFY_CACHE) >= _VERIFY_CACHE_LIMIT:
                _VERIFY_CACHE.clear()
            _VERIFY_CACHE[cache_key] = result
    return result


def _verify_model_files_uncached(
    base: Path,
    hashes: dict[str, str],
    sizes: dict[str, int],
) -> ModelCheck:
    model_path = base / MODEL_FILE
    if not model_path.is_file():
        return ModelCheck(
            ok=False,
            missing=(MODEL_FILE,),
            error="model file missing",
        )
    tokenizer_path = base / TOKENIZER_FILE
    if not tokenizer_path.is_file():
        return ModelCheck(
            ok=False,
            missing=(TOKENIZER_FILE,),
            model_file=MODEL_FILE,
            error="tokenizer file missing",
        )
    missing: list[str] = []
    mismatched: list[str] = []
    size_mismatched: list[str] = []
    for name in sorted(set(hashes) | set(sizes)):
        path = base / name
        if not path.is_file():
            missing.append(name)
            continue
        try:
            actual_size = path.stat().st_size
        except OSError:
            missing.append(name)
            continue
        expected_size = sizes.get(name)
        if expected_size is not None and actual_size != expected_size:
            size_mismatched.append(name)
        expected_hash = hashes.get(name)
        if expected_hash:
            try:
                actual_hash = sha256_file(path)
            except Exception:
                mismatched.append(name)
                continue
            if actual_hash.lower() != expected_hash:
                mismatched.append(name)
    if missing:
        return ModelCheck(
            ok=False,
            missing=tuple(missing),
            model_file=MODEL_FILE,
            error="manifest file missing",
        )
    if size_mismatched:
        return ModelCheck(
            ok=False,
            mismatched=tuple(mismatched),
            size_mismatched=tuple(size_mismatched),
            model_file=MODEL_FILE,
            error="size mismatch",
        )
    if mismatched:
        return ModelCheck(
            ok=False,
            mismatched=tuple(mismatched),
            model_file=MODEL_FILE,
            error="sha256 mismatch",
        )
    return ModelCheck(ok=True, model_file=MODEL_FILE)


# ---------------------------------------------------------------------------
# float32 BLOB 编解码 / 余弦
# ---------------------------------------------------------------------------


def encode_vector(vec: Sequence[float]) -> bytes:
    """float32 小端 BLOB 编码（用于 ``embeddings.vec`` 列）。"""
    arr = array("f", (float(x) for x in vec))
    if sys.byteorder != "little":
        arr.byteswap()
    return arr.tobytes()


def decode_vector(blob: bytes | bytearray | memoryview) -> list[float]:
    """float32 小端 BLOB 解码；长度非法抛 ValueError。"""
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        raise TypeError("blob must be bytes-like")
    data = bytes(blob)
    if len(data) % 4 != 0:
        raise ValueError("invalid float32 blob length")
    arr = array("f")
    arr.frombytes(data)
    if sys.byteorder != "little":
        arr.byteswap()
    return list(arr)


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """余弦相似度；维度不一致、空向量或零向量返回 0.0。"""
    if len(a) != len(b) or not a:
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        fx = float(x)
        fy = float(y)
        dot += fx * fy
        na += fx * fx
        nb += fy * fy
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


# ---------------------------------------------------------------------------
# RRF 合并
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RRFResult:
    """混合检索合并结果条目。"""

    entry_id: Any
    score: float
    lexical_score: float | None = None
    vector_score: float | None = None
    lexical_rank: int | None = None
    vector_rank: int | None = None


def _rank_list(items: Iterable[tuple[Any, float]]) -> list[tuple[Any, float]]:
    """按分数降序去重（同一 id 取最高分），稳定排序。"""
    best: dict[Any, float] = {}
    order: list[Any] = []
    for entry_id, score in items:
        try:
            value = float(score)
        except (TypeError, ValueError):
            continue
        if math.isnan(value):
            continue
        if entry_id not in best:
            best[entry_id] = value
            order.append(entry_id)
        elif value > best[entry_id]:
            best[entry_id] = value
    order.sort(key=lambda eid: -best[eid])
    return [(eid, best[eid]) for eid in order]


def merge_rrf(
    lexical: Iterable[tuple[Any, float]] | None,
    vector: Iterable[tuple[Any, float]] | None,
    *,
    k: int = RRF_K,
    bm25_weight: float = BM25_WEIGHT,
    vector_weight: float = VECTOR_WEIGHT,
    cosine_threshold: float = COSINE_THRESHOLD,
    top_k: int | None = 3,
) -> list[RRFResult]:
    """词法（BM25）与向量结果做加权 RRF 合并。

    - 两侧各自按分数降序排秩（1 起），同一 id 只保留最高分；
    - 向量侧先按 ``cosine_threshold`` 过滤（含等号）；
    - 融合分 = ``bm25_weight/(k+rank_lex)`` + ``vector_weight/(k+rank_vec)``；
    - 按融合分降序（并列时词法分高者优先、再按 id 字符串稳定）返回 top_k。
    """
    lex_ranked = _rank_list(lexical or ())
    vec_filtered: list[tuple[Any, float]] = []
    for entry_id, score in vector or ():
        try:
            value = float(score)
        except (TypeError, ValueError):
            continue
        if not math.isnan(value) and value >= cosine_threshold:
            vec_filtered.append((entry_id, value))
    vec_ranked = _rank_list(vec_filtered)

    lex_info: dict[Any, tuple[int, float]] = {}
    for idx, (eid, score) in enumerate(lex_ranked, start=1):
        lex_info[eid] = (idx, score)
    vec_info: dict[Any, tuple[int, float]] = {}
    for idx, (eid, score) in enumerate(vec_ranked, start=1):
        vec_info[eid] = (idx, score)

    merged: list[RRFResult] = []
    for eid in set(lex_info) | set(vec_info):
        lex_rank, lex_score = lex_info.get(eid, (None, None))
        vec_rank, vec_score = vec_info.get(eid, (None, None))
        score = 0.0
        if lex_rank is not None:
            score += bm25_weight / (k + lex_rank)
        if vec_rank is not None:
            score += vector_weight / (k + vec_rank)
        merged.append(
            RRFResult(
                entry_id=eid,
                score=score,
                lexical_score=lex_score,
                vector_score=vec_score,
                lexical_rank=lex_rank,
                vector_rank=vec_rank,
            )
        )
    merged.sort(
        key=lambda r: (
            -r.score,
            -(r.lexical_score if r.lexical_score is not None else float("-inf")),
            str(r.entry_id),
        )
    )
    if top_k is not None and top_k > 0:
        merged = merged[:top_k]
    return merged


# ---------------------------------------------------------------------------
# 编码器
# ---------------------------------------------------------------------------


def _import_onnxruntime():
    import onnxruntime as ort

    return ort


def _import_tokenizer_class():
    from tokenizers import Tokenizer

    return Tokenizer


class EmbeddingEncoder:
    """bge-small-zh-v1.5 int8 ONNX 编码器（懒加载 + 后台预热 + 优雅降级）。

    线程安全：``load`` 串行化，推理串行化；任何异常都被吞掉并降级为
    ``available() == False`` / ``encode() is None``。
    """

    def __init__(
        self,
        model_dir: str | os.PathLike[str] | None = None,
        *,
        manifest: dict[str, str] | None = None,
        intra_op_threads: int = 2,
        auto_warmup: bool = False,
    ) -> None:
        self._model_dir = Path(model_dir) if model_dir is not None else default_model_dir()
        self._manifest = manifest
        self._intra_op_threads = max(1, int(intra_op_threads))
        self._load_lock = threading.RLock()
        self._infer_lock = threading.Lock()
        self._session: Any = None
        self._tokenizer: Any = None
        self._model_file = ""
        self._closed = False
        self._failed = False
        self._verify_cache: ModelCheck | None = None
        self._warmup_thread: threading.Thread | None = None
        if auto_warmup:
            self.warmup()

    # -- 属性 --------------------------------------------------------------

    @property
    def model_dir(self) -> Path:
        return self._model_dir

    @property
    def model_name(self) -> str:
        return MODEL_NAME

    @property
    def dim(self) -> int:
        return MODEL_DIM

    # -- 校验 / 状态 -------------------------------------------------------

    def verify(self) -> ModelCheck:
        """校验模型文件与清单（结果缓存；失败不抛异常）。"""
        with self._load_lock:
            if self._verify_cache is None:
                try:
                    self._verify_cache = verify_model_files(self._model_dir, self._manifest)
                except Exception as exc:
                    self._verify_cache = ModelCheck(ok=False, error=str(exc))
            return self._verify_cache

    def available(self) -> bool:
        """当前是否可提供语义向量。

        - 已加载且未关闭 -> True；
        - 已关闭 / 加载或推理失败 -> False；
        - 尚未加载 -> 按文件校验结果判断（不触发加载，懒加载由 encode/warmup 触发）。
        """
        if self._closed or self._failed:
            return False
        if self._session is not None and self._tokenizer is not None:
            return True
        return self.verify().ok

    @property
    def loaded(self) -> bool:
        return self._session is not None and self._tokenizer is not None

    # -- 加载 / 预热 / 关闭 ------------------------------------------------

    def load(self) -> bool:
        """懒加载 tokenizer + onnxruntime 会话；任何失败返回 False 并置不可用。"""
        with self._load_lock:
            if self._closed:
                return False
            if self._failed:
                return False
            if self._session is not None and self._tokenizer is not None:
                return True
            try:
                check = self.verify()
                if not check.ok:
                    self._failed = True
                    return False
                model_path = self._model_dir / check.model_file
                tokenizer_path = self._model_dir / TOKENIZER_FILE
                tokenizer_cls = _import_tokenizer_class()
                tokenizer = tokenizer_cls.from_file(str(tokenizer_path))
                try:
                    tokenizer.enable_truncation(max_length=MAX_SEQ_LEN)
                except Exception:
                    pass
                ort = _import_onnxruntime()
                options = ort.SessionOptions()
                try:
                    options.intra_op_num_threads = self._intra_op_threads
                    options.inter_op_num_threads = 1
                except Exception:
                    pass
                session = ort.InferenceSession(
                    str(model_path),
                    sess_options=options,
                    providers=["CPUExecutionProvider"],
                )
                if self._closed:
                    return False
                self._tokenizer = tokenizer
                self._session = session
                self._model_file = check.model_file
                return True
            except Exception:
                self._session = None
                self._tokenizer = None
                self._failed = True
                return False

    def warmup(self, *, wait: bool = False) -> threading.Thread | None:
        """后台预热模型（不阻塞调用方）；已加载或已关闭时直接返回。"""
        if self._closed or self._failed:
            return None
        if self._session is not None and self._tokenizer is not None:
            return None
        with self._load_lock:
            if self._closed or self._failed:
                return None
            if self._warmup_thread is not None and self._warmup_thread.is_alive():
                thread = self._warmup_thread
            else:
                thread = threading.Thread(
                    target=self.load,
                    name="memory-embedding-warmup",
                    daemon=True,
                )
                self._warmup_thread = thread
                thread.start()
        if wait:
            thread.join()
        return thread

    def wait_ready(self, timeout: float | None = None) -> bool:
        """等待后台预热线程结束，返回是否已加载。"""
        thread = self._warmup_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)
        if self._session is not None and self._tokenizer is not None and not self._closed:
            return True
        return False

    def close(self) -> None:
        """释放会话与分词器（幂等）；关闭后 encode 返回 None。"""
        with self._infer_lock:
            with self._load_lock:
                self._closed = True
                self._session = None
                self._tokenizer = None

    def __enter__(self) -> "EmbeddingEncoder":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # -- 推理 --------------------------------------------------------------

    def _run_model(self, session: Any, input_ids: Any, attention_mask: Any) -> Any:
        """按会话实际输入名喂数据，兼容 input_ids/attention_mask/token_type_ids。"""
        import numpy as np

        input_names = [inp.name for inp in session.get_inputs()]
        feeds: dict[str, Any] = {}
        for name in input_names:
            if name == "input_ids":
                feeds[name] = np.asarray(input_ids, dtype=np.int64)
            elif name == "attention_mask":
                feeds[name] = np.asarray(attention_mask, dtype=np.int64)
            elif name == "token_type_ids":
                feeds[name] = np.zeros_like(np.asarray(input_ids, dtype=np.int64))
        outputs = session.run(None, feeds)
        if outputs is None:
            return None
        if isinstance(outputs, (list, tuple)):
            return outputs[0] if outputs else None
        return outputs

    @staticmethod
    def _pool_and_normalize(output: Any) -> list[float] | None:
        """CLS 池化（BGE 约定）并 L2 归一化。"""
        import numpy as np

        arr = np.asarray(output, dtype=np.float32)
        if arr.ndim == 3:
            vec = arr[0, 0]
        elif arr.ndim == 2:
            vec = arr[0]
        elif arr.ndim == 1:
            vec = arr
        else:
            return None
        norm = float(np.linalg.norm(vec))
        if not math.isfinite(norm) or norm <= 0.0:
            return None
        vec = vec / norm
        return [float(x) for x in vec]

    def encode(self, text: str, *, is_query: bool = False) -> list[float] | None:
        """编码单条文本为 L2 归一化 float32 向量；任何失败返回 None。"""
        if not isinstance(text, str):
            return None
        stripped = text.strip()
        if not stripped:
            return None
        if self._closed or self._failed:
            return None
        try:
            if not self.load():
                return None
            content = QUERY_INSTRUCTION + stripped if is_query else stripped
            with self._infer_lock:
                if self._closed or self._failed:
                    return None
                tokenizer = self._tokenizer
                session = self._session
                if tokenizer is None or session is None:
                    return None
                try:
                    encoding = tokenizer.encode(content)
                    ids = list(encoding.ids)
                    mask = list(getattr(encoding, "attention_mask", None) or [1] * len(ids))
                    if not ids:
                        return None
                    output = self._run_model(session, [ids], [mask])
                    vec = self._pool_and_normalize(output)
                    if vec is None:
                        return None
                    return vec
                except Exception:
                    self._failed = True
                    self._session = None
                    self._tokenizer = None
                    return None
        except Exception:
            self._failed = True
            return None

    def encode_query(self, text: str) -> list[float] | None:
        return self.encode(text, is_query=True)

    def encode_document(self, text: str) -> list[float] | None:
        return self.encode(text, is_query=False)

    def encode_many(self, texts: Sequence[str], *, is_query: bool = False) -> list[list[float] | None]:
        """逐条编码；单条失败返回 None，不抛异常。"""
        return [self.encode(t, is_query=is_query) for t in texts]


def shared_encoder(model_dir: str | os.PathLike[str] | None = None) -> "EmbeddingEncoder":
    """进程级共享编码器：同一模型目录只有一个 ONNX 会话与一份校验缓存。"""
    from pathlib import Path as _Path

    base = _Path(model_dir) if model_dir is not None else default_model_dir()
    try:
        key = str(base.resolve())
    except OSError:
        key = str(base)
    with _SHARED_ENCODERS_LOCK:
        encoder = _SHARED_ENCODERS.get(key)
        if encoder is None:
            encoder = EmbeddingEncoder(base)
            _SHARED_ENCODERS[key] = encoder
        return encoder


def schedule_warmup(encoder: Any) -> Any:
    """后台预热编码器（有 warmup 的编码器才预热；失败静默）。"""
    if encoder is None:
        return None
    warmup = getattr(encoder, "warmup", None)
    if not callable(warmup):
        return None
    try:
        return warmup()
    except Exception:  # noqa: BLE001 - 预热失败降级为懒加载
        return None


def reset_shared_encoder_for_tests() -> None:
    """测试用：释放并清空进程共享编码器。"""
    with _SHARED_ENCODERS_LOCK:
        encoders = list(_SHARED_ENCODERS.values())
        _SHARED_ENCODERS.clear()
    for encoder in encoders:
        close = getattr(encoder, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass


__all__ = [
    "BM25_WEIGHT",
    "COSINE_THRESHOLD",
    "ENV_MODEL_DIR",
    "EmbeddingEncoder",
    "MANIFEST_FILE",
    "MAX_SEQ_LEN",
    "MODEL_DIM",
    "MODEL_FILE",
    "MODEL_NAME",
    "ModelCheck",
    "QUERY_INSTRUCTION",
    "RRF_K",
    "RRFResult",
    "TOKENIZER_FILE",
    "VECTOR_WEIGHT",
    "cosine_similarity",
    "decode_vector",
    "default_model_dir",
    "encode_vector",
    "merge_rrf",
    "reset_shared_encoder_for_tests",
    "schedule_warmup",
    "sha256_file",
    "shared_encoder",
    "verify_model_files",
]
