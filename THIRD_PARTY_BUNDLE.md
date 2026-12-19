# 随包第三方组件、模型与许可清单

本文件汇总**公开核心安装包/便携包/三端 onedir 产物**中随包分发的第三方组件、模型与素材及其许可口径，便于用户在安装目录内直接查阅。各依赖的完整许可正文与上游声明以 `THIRD_PARTY_NOTICES.md`、各依赖 wheel 内的许可文件以及 `resources/*/LICENSE*` / `NOTICE.md` 为准。

> 范围说明：语音 ML 大模型（Qwen3-ASR、faster-whisper、GPT-SoVITS）与私有直播插件 `dsh-pet-live` **不随公开核心包分发**；语音组件由用户在确认许可后从外部下载/安装，插件由独立渠道单独分发。下表中“不随核心包”的条目仅用于说明边界。

---

## 1. 运行时与基础依赖（随包）

| 组件 | 用途 | 许可 | 说明 |
|---|---|---|---|
| CPython 3.12 运行时（PyInstaller 打包） | 应用运行时 | PSF License | onedir 自带，不依赖系统 Python |
| PyInstaller | 冻结打包（构建工具，产物含 bootloader） | GPL-2.0-or-later with bootloader exception | bootloader 例外允许分发冻结应用 |
| PySide6 / Qt 6 / shiboken6 | 桌面 UI、多媒体与网络 | LGPL-3.0（另有 GPLv3/商业许可） | 动态链接；Qt 许可与声明随包，详见上游 |
| aiohttp | 豆包云流式 ASR WebSocket 客户端 | Apache-2.0 | 惰性导入 |
| aiofiles | 异步文件辅助 | Apache-2.0 | 随包收集 |
| certifi | TLS 证书包 | MPL-2.0 | 随包收集 |
| keyring | 系统钥匙串凭据存储 | MIT | 所有变体随包；Windows 后端另需 `win32ctypes` |
| pywin32-ctypes（`win32ctypes`） | keyring Windows 后端依赖 | BSD-3-Clause | 仅 Windows 目标 |
| psutil | 进程/系统信息 | BSD-3-Clause | 随包收集 |
| Pillow | 图像处理 | MIT-CMU（HPND） | 随包 |
| imageio-ffmpeg（含 FFmpeg 二进制） | 视频/GIF 解码与转码 | BSD-2-Clause（imageio-ffmpeg）；FFmpeg 按其构建为 LGPL/GPL | 随包，许可与构建信息见上游 wheel |
| tzdata | 时区数据 | Apache-2.0 | 随包收集 |
| pycaw / comtypes | Windows 音频会话与 COM 辅助 | MIT | 仅 Windows 相关 |
| winrt-Windows.* 系列 | Windows 媒体/播放状态查询 | MIT | 仅 Windows 相关 |
| lunar-python | 农历与 24 节气换算 | MIT | 钉 1.4.8；不使用 GPL 的 lunardate/zhdate |
| rapidocr | 本地 OCR 流水线（检测/识别/方向分类） | Apache-2.0 | 模型与配置见第 2 节 |
| onnxruntime | 本地 ONNX 推理引擎（CPU） | MIT | 供 OCR 与记忆语义模型使用 |
| numpy | 数值计算 / 图像与向量运算 | BSD-3-Clause | OCR 与语义记忆直接使用 |
| opencv-python-headless（`cv2`） | OCR 图像预处理 | Apache-2.0 | 随包 |
| omegaconf | rapidocr 配置容器 | BSD-3-Clause | 随包 |
| tokenizers | 记忆语义模型分词器 | Apache-2.0 | 随包（不携带 transformers） |

## 2. 随包模型与数据资源

| 资源 | 路径 | 来源 | 许可 | 随包状态 |
|---|---|---|---|---|
| 记忆语义模型 bge-small-zh-v1.5（int8 ONNX） | `resources/memory_models/bge-small-zh-v1.5-int8.onnx` 及 tokenizer/config | BAAI/bge-small-zh-v1.5（MIT）；ONNX int8 转换权重来自 Xenova/bge-small-zh-v1.5 | MIT | 随三端包分发；`manifest.json` 记录大小与 SHA256，`LICENSE`/`NOTICE.md` 同目录 |
| 本地 OCR 模型 PP-OCRv6_det_small / PP-OCRv6_rec_small / ch_ppocr_mobile_v2.0_cls_mobile | `resources/rapidocr_models/*.onnx` | PaddleOCR 官方模型，经 RapidOCR 转为 ONNX；逐字节取自 `rapidocr` wheel | Apache-2.0 | 随三端包分发；`LICENSE.txt`/`MODEL_LICENSES.md`/`NOTICE.md` 同目录 |
| 服务包索引与清单 | `packs/index.json` | 本项目维护 | MIT | 随包；三包当前 `published=false`，不随包分发语音 ML 权重 |
| 桥接插件 | `integrations/dsh-pet-bridge/` | 本项目 | MIT | 随包；零运行时依赖（无 `node_modules`） |

## 3. 素材与第三方资产

| 素材 | 路径 | 来源 / 权利人 | 许可 / 限制 |
|---|---|---|---|
| 点击音效 | `assets/sounds/duck/Ya1.mp3`、`Ya2.mp3` | MeteorNOX/DeepSeek-Balance-Whale-Widget | MIT（正文见 `THIRD_PARTY_NOTICES.md` 第 1 节） |
| 角色动画素材（WebM/GIF） | `assets/characters/**`、`assets/characters_gif/**` | PC2005-cloud/dsh-pet 等；角色 OC「溟月」出自画师上善无形 | CC BY-NC-SA 类，**仅限个人非商业使用**，须保留署名与来源（见 `THIRD_PARTY_NOTICES.md` 第 2 节） |
| 节日提醒文案 | `pet/festival_quotes_*.py` | 公有领域作品与少量受版权短句引用 | 见 `THIRD_PARTY_NOTICES.md` 第 4/5 节（含剥离说明） |
| DeepSeek 鲸鱼标识（加载动画） | `assets/chat/ds_whale.png` | simple-icons 路径（CC0）；商标归深度求索 | 指示性使用，不代表官方背书（见 `THIRD_PARTY_NOTICES.md` 第 8 节） |
| PresentMon 2.6.0（Windows 构建，如启用） | `resources/presentmon/`（存在时） | GameTechDev/PresentMon | MIT（`LICENSE.txt` 随目录） |

## 4. 不随公开核心包分发（按需外部安装）

| 组件 / 模型 | 分发方式 | 许可提示 |
|---|---|---|
| faster-whisper large-v3-turbo 模型与运行时 | 用户在首次向导/设置页确认后从 `hf-mirror.com` / `huggingface.co` 下载；或通过独立服务包 | 模型与 faster-whisper 上游许可（MIT / CTranslate2 MIT 等） |
| Qwen3-ASR-0.6B 模型与 torch / transformers / qwen-asr 运行时 | 仅当用户环境已具备或自行安装；不随核心包 | Apache-2.0（模型）；各库按其上游许可 |
| GPT-SoVITS v5 整合包 | 用户确认后外部下载，解压到数据目录或使用已有服务目录 | 以 GPT-SoVITS 上游许可为准；参考音频/文本需用户确认许可 |
| 私有直播插件 `dsh-pet-live` | 独立私有仓/插件包渠道分发，默认不安装不启用 | 独立专有许可与 7 天试用说明，见插件内 `LICENSE` 与 manifest `license` |

## 5. 合规文件随包位置

三端构建脚本都会把以下文件打进产物数据根（`_internal/`，macOS 在 `Contents/Resources`）：

- `LICENSE`（本项目 MIT 全文）
- `THIRD_PARTY_NOTICES.md`（第三方素材/组件声明与许可正文）
- `PRIVACY.md`（隐私政策与外发数据表）
- `TRADEMARK.md`（代码许可与品牌/商标边界）
- `THIRD_PARTY_BUNDLE.md`（本清单）

构建/发布门禁 `scripts/verify_bundle_runtime.py` 与 `scripts/audit_dist.py` 会核对这些文件是否随包存在。
