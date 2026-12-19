# 本地语音转写安装指引（faster-whisper / Qwen3-ASR）

实时语音对话支持三种语音识别引擎（设置 → 模型与 API → 语音识别 → 「识别引擎」）：

- **豆包云识别**：免安装，在「设置 → 模型与 API → 对话模型 / 语音合成」里填好豆包 API Key 即可使用。
- **本地 faster-whisper**：离线、免云密钥，使用应用自带的 faster-whisper 工作进程（默认端口 `8001`，
  状态文件 `voice-asr-service.json`），需要本机有一份 faster-whisper 模型。
- **本地 Qwen3-ASR**：离线、免云密钥，使用应用自带的 Qwen3-ASR 工作进程（默认端口 `8002`，
  状态文件 `voice-qwen3-asr-service.json`），需要本机有 Qwen3-ASR-0.6B 模型与
  `torch` / `qwen-asr` 运行环境。

两个本地引擎对外 HTTP 协议相同（`GET /health`、`POST /v1/audio/transcriptions`），状态条、
缺项弹窗与「下载模型 / 打开安装指引 / 重新检测」按钮按当前所选引擎显示。

## 应用内置与自动检测

- 打包版已随包携带 `faster-whisper`（构建脚本会收集 `faster_whisper` / `ctranslate2` / `tokenizers`），
  设置页「模型与 API → 语音识别」选择「本地语音转写（faster-whisper）」即可。
- 应用会自动查找模型目录（按以下顺序）：
  1. 设置页「模型目录」手填的路径；
  2. 环境变量 `LOCAL_ASR_MODEL_DIR`；
  3. `<配置目录>/models/faster-whisper`；
  4. `%LOCALAPPDATA%\dsh-pet-standalone\models`；
  5. `%LOCALAPPDATA%\AIVideoStudio\cache\models`（复用「视频信息提取台」已下载的 faster-whisper 模型，无需重复下载）。
- 模型目录里需要存在 `model.bin`（HuggingFace 缓存布局 `models--*/snapshots/*/model.bin` 也会被识别）。

## 下载模型

- 推荐模型：`mobiuslabsgmbh/faster-whisper-large-v3-turbo`
  下载页：https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo
- 下载后把包含 `model.bin` 的目录（或其上一级 snapshots 目录）填到设置页的「模型目录」，
  或者放到 `%LOCALAPPDATA%\dsh-pet-standalone\models` 下。

## 常见状态

| 设置页显示 | 含义 / 处理 |
|---|---|
| 运行中 | 本地语音转写服务已在 `http://127.0.0.1:8001` 就绪，可直接使用 |
| 启动中 | 模型正在加载（首次加载可能需要数秒），稍等即可 |
| 未启动 | 组件和模型都已安装，但服务尚未启动；开启语音对话时会按设置自动启动 |
| 未安装（未安装本地语音转写组件） | 当前运行环境缺少 `faster-whisper` 组件；源码运行请执行 `pip install -r requirements.txt`，打包版请确认构建时已收集该依赖 |
| 模型未下载 | 组件已安装但没找到 `model.bin`；按上面的下载步骤补齐模型 |
| 检测失败（原因） | 端口被占用、服务响应异常或地址不可达；检查「识别服务地址」是否被其他程序占用或改成正确端口 |

## Qwen3-ASR 本地引擎

- 模型：`Qwen/Qwen3-ASR-0.6B`（约 1.9 GB），下载页
  https://huggingface.co/Qwen/Qwen3-ASR-0.6B
  目录中需要 `config.json`（`"model_type": "qwen3_asr"`）与 `model.safetensors`。
- 自动查找顺序：
  1. 设置页「模型目录」手填的路径（可直接填模型目录、其上一级如 `models`/`asr`，或 HuggingFace
     `snapshots/<rev>` 的上级目录）；
  2. 环境变量 `LOCAL_QWEN3_ASR_MODEL_DIR`；
  3. `<配置目录>/models/qwen3-asr`、`<配置目录>/models`；
  4. `%LOCALAPPDATA%\dsh-pet-standalone\models`（可放目录或联接到这里，如
     `mklink /J "%LOCALAPPDATA%\dsh-pet-standalone\models\qwen3-asr-0.6b" <模型目录>`）；
  5. 设置页「本地服务目录」及其 `models` 子目录。
- 运行依赖安装（仅源码/开发环境；打包版默认不带 torch）：

  ```powershell
  pip install torch==2.7.0 --index-url https://download.pytorch.org/whl/cu128
  pip install qwen-asr==0.0.6 transformers==4.57.6 accelerate==1.12.0
  ```

- 设备：`auto` 在 `torch.cuda.is_available()` 为真时用 GPU（bf16），否则 CPU（float32）；
  `auto` 下 GPU 加载/转写失败会自动回退 CPU 并重试本次转写；显式 `cuda` 不回退（报错便于排查）。
- 独立排查命令：

  ```powershell
  python -m pet --local-asr-service --engine qwen3 --host 127.0.0.1 --port 8002 --model-dir <模型目录> --device auto --language zh
  ```

## 推理设备与 GPU 加速（faster-whisper）

- 「识别设备」默认 `auto`：有 NVIDIA GPU 且 CUDA 运行时可用时走 GPU，否则自动落到 CPU
  （CPU 使用 int8 量化）。CUDA 运行时在首次转写时才报错（例如缺少 `cublas64_12.dll`）时，
  `auto` 会自动回退 CPU 并重试本次转写，`/health` 的 `device` 会如实变成 `cpu`。
- 显式选择 `cuda` 时不会静默回退：缺运行时会直接报错，便于确认 GPU 环境。
- GPU 需要本机可加载 cuBLAS 12。支持自动发现：`LOCAL_ASR_CUBLAS_DIR` 环境变量、`CUDA_PATH`
  下的 `bin`、当前 venv 里 pip 安装的 `nvidia-cublas-cu12`（`nvidia/cublas/bin`）、以及
  `torch/lib`。不装 CUDA Toolkit 时可直接：

  ```powershell
  pip install nvidia-cublas-cu12==12.4.5.8
  ```

- 参考耗时（RTX 5060 Laptop / large-v3-turbo，3.3 秒中文语音）：GPU 约 0.8 秒；纯 CPU int8
  约 7 秒。没有 GPU 时建议换小模型（如 faster-whisper-small）。

## 开发环境安装

```powershell
pip install faster-whisper>=1.1
```

启动服务（通常由桌宠自动拉起，无需手动执行）：

```powershell
python -m pet --local-asr-service --host 127.0.0.1 --port 8001 --model-dir <包含 model.bin 的目录> --device auto
```

健康检查：`GET http://127.0.0.1:8001/health`
转写接口：`POST http://127.0.0.1:8001/v1/audio/transcriptions`（OpenAI 兼容 multipart WAV）
