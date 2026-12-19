# -*- coding: utf-8 -*-
"""记忆 P1 评测入口：跑 100 例评测集并输出 JSON / Markdown 指标。

用法：
    ./.venv/Scripts/python.exe scripts/run_memory_eval.py
    ./.venv/Scripts/python.exe scripts/run_memory_eval.py --backend offline
    ./.venv/Scripts/python.exe scripts/run_memory_eval.py --backend real \
        --format json --output-json out.json --output-md out.md --strict

``--backend real``（默认）使用真实 ``pet.memory.MemoryService`` +
``RealMemoryServiceBackend``（每例独立临时 SQLite 库），探针走真实迁移与真实
BM25 回退（模型目录缺失时自动退化纯 BM25，不报错）；``--backend offline``
使用纯标准库离线参考实现（金记忆 BM25 + 策略写入），不依赖 ``pet.memory``
或任何模型文件。1k 条检索 p95 基准统一使用纯标准库 BM25 参考检索器。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.memory_eval.harness import (  # noqa: E402
    DEFAULT_DATASET_PATH,
    OfflineBM25Retriever,
    OfflineMemoryBackend,
    RealMemoryServiceRetriever,
    evaluate_dataset,
    load_dataset,
    offline_bm25_fallback_probe,
    offline_migration_probe,
    real_bm25_fallback_probe,
    real_memory_backend_factory,
    real_migration_probe,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Memory P1 evaluation")
    parser.add_argument(
        "--dataset",
        default=str(DEFAULT_DATASET_PATH),
        help="JSONL 评测集路径（默认 tests/memory_eval/dataset.jsonl）",
    )
    parser.add_argument(
        "--backend",
        choices=("real", "offline"),
        default="real",
        help="评测后端：real=真实 MemoryService（默认，模型缺失自动 BM25）；offline=离线参考实现",
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="标准输出格式（默认 markdown）",
    )
    parser.add_argument("--output-json", default="", help="写入 JSON 报告路径")
    parser.add_argument("--output-md", default="", help="写入 Markdown 报告路径")
    parser.add_argument("--no-benchmark", action="store_true", help="跳过 1k 条混合检索 p95 基准")
    parser.add_argument("--benchmark-entries", type=int, default=1000, help="基准语料条数")
    parser.add_argument(
        "--benchmark-query-limit", type=int, default=50, help="基准查询上限（0 表示全部）"
    )
    parser.add_argument("--no-probes", action="store_true", help="跳过迁移/BM25 回退探针")
    parser.add_argument("--strict", action="store_true", help="阈值未全过时返回非零退出码")
    return parser


def _semantic_available() -> bool:
    """真实后端下语义模型是否可用（只做文件/清单校验，不加载会话）。"""
    try:
        from pet.memory.embedding import EmbeddingEncoder

        encoder = EmbeddingEncoder()
        try:
            return bool(encoder.available())
        finally:
            encoder.close()
    except Exception:  # noqa: BLE001 - 探测失败按不可用处理
        return False


def _real_bm25_fallback_probe() -> dict:
    """真实服务在模型目录缺失时的 BM25 回退探针（显式指向空目录）。"""
    previous = os.environ.get("PET_MEMORY_MODEL_DIR")
    with tempfile.TemporaryDirectory(prefix="memory-eval-missing-model-") as tmp:
        os.environ["PET_MEMORY_MODEL_DIR"] = str(Path(tmp) / "missing_models")
        try:
            return real_bm25_fallback_probe()
        finally:
            if previous is None:
                os.environ.pop("PET_MEMORY_MODEL_DIR", None)
            else:
                os.environ["PET_MEMORY_MODEL_DIR"] = previous


def _with_backend_metadata(markdown: str, backend: str, semantic_available: bool) -> str:
    title = "# Memory P1 Evaluation Report\n"
    meta = (
        f"\n- 评测后端：{backend}\n"
        f"- 语义模型：{'可用' if semantic_available else '不可用（BM25 回退）'}\n"
    )
    if markdown.startswith(title):
        return title + meta + markdown[len(title):]
    return markdown


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001 - 非标准流/旧解释器忽略
        pass
    args = build_parser().parse_args(argv)
    dataset_path = Path(args.dataset)
    if not dataset_path.is_absolute():
        dataset_path = ROOT / dataset_path
    cases = load_dataset(dataset_path)

    benchmark_factory = None
    benchmark_queries = None
    if not args.no_benchmark:
        if args.backend == "real":
            benchmark_factory = lambda entries: RealMemoryServiceRetriever(entries)  # noqa: E731
        else:
            benchmark_factory = lambda entries: OfflineBM25Retriever(entries)  # noqa: E731
        queries = [
            str(case.get("query", ""))
            for case in cases
            if not case.get("should_abstain") and str(case.get("query", "")).strip()
        ]
        if args.benchmark_query_limit > 0:
            queries = queries[: args.benchmark_query_limit]
        benchmark_queries = queries

    if args.backend == "real":
        backend_factory = lambda case: real_memory_backend_factory(case)  # noqa: E731
        migration_probe = None if args.no_probes else real_migration_probe
        bm25_fallback_probe = None if args.no_probes else _real_bm25_fallback_probe
        semantic_available = _semantic_available()
    else:
        backend_factory = lambda case: OfflineMemoryBackend(case)  # noqa: E731
        migration_probe = None if args.no_probes else offline_migration_probe
        bm25_fallback_probe = None if args.no_probes else offline_bm25_fallback_probe
        semantic_available = False

    report = evaluate_dataset(
        cases,
        backend_factory,
        benchmark_factory=benchmark_factory,
        benchmark_queries=benchmark_queries,
        benchmark_n_entries=args.benchmark_entries,
        migration_probe=migration_probe,
        bm25_fallback_probe=bm25_fallback_probe,
    )

    markdown = _with_backend_metadata(
        report.to_markdown(), args.backend, semantic_available)
    payload = report.to_dict()
    payload["backend"] = args.backend
    payload["semantic_available"] = bool(semantic_available)

    if args.output_json:
        out_json = Path(args.output_json)
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    if args.output_md:
        out_md = Path(args.output_md)
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(markdown, encoding="utf-8")

    if args.format == "json":
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(markdown)

    if args.strict and not report.all_thresholds_ok:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
