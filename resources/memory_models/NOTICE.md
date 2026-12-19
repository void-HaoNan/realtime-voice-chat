# bge-small-zh-v1.5 int8 ONNX 模型资源

本目录随桌面三端产物分发，供 `pet/memory/embedding.py` 的本地语义召回使用（512 维、
`CLS` 池化、`L2` 归一化；模型缺失/校验失败时自动退化为纯 BM25，不报错）。

## 来源

- **基座模型**：[BAAI/bge-small-zh-v1.5](https://hf-mirror.com/BAAI/bge-small-zh-v1.5)
  （BAAI / FlagEmbedding，MIT License）。
- **ONNX int8 权重**：[Xenova/bge-small-zh-v1.5](https://hf-mirror.com/Xenova/bge-small-zh-v1.5)
  的 `onnx/model_int8.onnx`（BAAI 官方仓库当前不含 `onnx/` 目录，此为同源单文件 int8
  转换权重），落盘更名为 `bge-small-zh-v1.5-int8.onnx`。
- **tokenizer 与配置**：逐字节取自 BAAI/bge-small-zh-v1.5 原仓的 `tokenizer.json`、
  `config.json`、`tokenizer_config.json`、`special_tokens_map.json`。
- **下载镜像**：`https://hf-mirror.com/.../resolve/main/...`（2026-12-19 下载）。

## 文件清单

| 文件 | 字节 | SHA256 |
| --- | ---: | --- |
| `bge-small-zh-v1.5-int8.onnx` | 23,903,394 | `b9837c19ce154ff0726d398ee77abbc03a7faf0476c6f93016c84e531be7ebb5` |
| `tokenizer.json` | 439,125 | `48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26` |
| `config.json` | 776 | `3853a7979202c348751b753e36f579c41d8da7d36af617d3d907e1fc9b441f2a` |
| `tokenizer_config.json` | 367 | `e6f3b96db926a37d4039995fbf5ad17de158dfb8f6343d607e4dbaad18d75f5a` |
| `special_tokens_map.json` | 125 | `b6d346be366a7d1d48332dbc9fdf3bf8960b5d879522b7799ddba59e76237ee3` |

机器可读摘要见同目录 `manifest.json`（构建期由 `scripts/verify_bundle_runtime.py`
按「存在 + 大小 + SHA256」校验；运行期 `EmbeddingEncoder` 也会校验 manifest）。

## 许可

模型与转换权重沿用 **MIT License**，全文见同目录 `LICENSE`（随模型一起进包）。
