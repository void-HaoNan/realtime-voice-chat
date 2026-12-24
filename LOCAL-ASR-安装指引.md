# 本地语音识别安装指引（faster-whisper / Qwen3-ASR）

实时语音对话支持三种语音识别引擎（**设置 → 模型与 API → 语音识别 → 识别引擎**）：

- **豆包云识别**：免安装，在「设置 → 模型与 API → 语音识别 / 语音合成」填写豆包语音 Key（两项共用一把 Key，需在豆包控制台同时开通对应服务）。
- **本地 faster-whisper**：离线、免云密钥，使用本地 `faster-whisper` 工作进程（默认端口 `8001`，状态文件 `voice-asr-service.json`），需要模型文件与运行 faster-whisper 的 Python 环境。
- **本地 Qwen3-ASR**：离线、免云密钥，使用本地 Qwen3-ASR 工作进程（默认端口 `8002`，状态文件 `voice-qwen3-asr-service.json`），需要 Qwen3-ASR-0.6B 模型与 `torch` / `transformers` / `qwen-asr` 运行环境。

两个本地引擎对外 HTTP 协议相同（`GET /health`、`POST /v1/audio/transcriptions`），状态条、
缺项弹窗与「下载模型 / 打开安装指引 / 重新检测」按钮按当前所选引擎显示。

支持语言：**中文 / 英语 / 日语**（豆包云实时识别仅支持中文、英语）。

## 模型与运行环境

- **模型下载**：首次向导或 **设置 → 模型与 API → 语音识别** 的组件状态卡可一键从 `hf-mirror.com`（失败回退 `huggingface.co`）下载：
  - faster-whisper：`mobiuslabsgmbh/faster-whisper-large-v3-turbo`，落盘到 `<数据目录>/models/faster-whisper-large-v3-turbo`。
  - Qwen3-ASR：`Qwen/Qwen3-ASR-0.6B`，落盘到 `<数据目录>/models/qwen3-asr-0.6b`。
- **运行库不随核心安装包分发**：核心安装包不携带语音 ML 运行时（`faster-whisper` / `ctranslate2` / `torch` / `transformers` / `qwen-asr`）。
  - 源码 / 开发环境：执行 `pip install -r requirements-voice-packs.txt`（或至少 `pip install faster-whisper`）。
  - 核心安装包：可在 **设置 → 模型与 API → 语音识别 → 本地识别服务（高级）→ 本地服务目录** 指向一个已带运行时的本地识别服务目录（含 `runtime/python(.exe)`、`server.py`、`start_asr.bat` 等入口之一），或改用豆包云识别。
- **自动查找模型目录**（设置页「本地识别服务（高级）→ 模型目录」手填优先）：
  - faster-whisper：
    1. 设置页「模型目录」手填路径；
    2. 环境变量 `LOCAL_ASR_MODEL_DIR`；
    3. `<配置目录>/models/faster-whisper`、`<配置目录>/models/faster_whisper`、`<配置目录>/models`、`<配置目录>`；
    4. `%LOCALAPPDATA%\dsh-pet-standalone\models`；
    5. `%LOCALAPPDATA%\AIVideoStudio\cache\models`（复用「视频信息提取台」已下载的 faster-whisper 模型）；
    6. 设置的「本地服务目录」及其 `models` 子目录。
  - Qwen3-ASR：
    1. 设置页「模型目录」手填路径（可直接填模型目录、其上一级目录，或 HuggingFace `snapshots/<rev>` 的上级目录）；
    2. 环境变量 `LOCAL_QWEN3_ASR_MODEL_DIR`；
    3. `<配置目录>/models/qwen3-asr`、`<配置目录>/models/qwen3_asr`、`<配置目录>/models`；
    4. `%LOCALAPPDATA%\dsh-pet-standalone\models`；
    5. 设置的「本地服务目录」及其 `models` 子目录。
- faster-whisper 模型目录里需要存在 `model.bin`（HuggingFace 缓存布局 `models--*/snapshots/*/model.bin` 也会被识别；识别模型至少需要权重文件和一个 `config.json`）。
- Qwen3 模型目录里需要 `config.json`（`"model_type": "qwen3_asr"` 或架构含 qwen3asr）与权重文件（如 `model.safetensors`）。

## 手动下载模型

- faster-whisper：`https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo`
  下载后把包含 `model.bin` 的目录（或其上一级 snapshots 目录）填到设置页「模型目录」，或放到 `%LOCALAPPDATA%\dsh-pet-standalone\models` 下。
- Qwen3-ASR：`https://huggingface.co/Qwen/Qwen3-ASR-0.6B`（约 1.9 GB）
  下载后填到设置页「模型目录」，或放到 `%LOCALAPPDATA%\dsh-pet-standalone\models`（可放目录或联接到这里，如
  `mklink /J "%LOCALAPPDATA%\dsh-pet-standalone\models\qwen3-asr-0.6b" <模型目录>`）。

## 常见状态

| 设置页显示 | 含义 / 处理 |
|---|---|
| 运行中 | 本地语音转写服务已在对应地址就绪，可直接使用 |
| 启动中 | 模型正在加载（首次加载可能需要数秒），稍等即可 |
| 未启动 | 组件和模型都已安装，但服务尚未启动；开启语音对话时会按设置自动启动 |
| 未安装（未安装本地语音转写组件） | 当前运行环境缺少对应运行库或服务入口；源码运行请执行 `pip install -r requirements-voice-packs.txt`，核心安装包请配置「本地服务目录」或改用豆包云识别 |
| 模型未下载 | 运行库已具备但没找到模型文件；按上面的下载步骤补齐模型 |
| 检测失败（原因） | 端口被占用、服务响应异常或地址不可达；检查「服务地址」是否被其他程序占用或改成正确端口 |

## 断句、短句与识别衔接行为（排查「话被截断 / 短句没反应 / 嗯被吞」先看这里）

- **端点参数防呆**：「语音对话」域的「静音能量阈值」（`voice_chat_endpoint_rms`）最小值为 20（填 0 会被夹到 20，防止 `rms >= 0` 永久卡在说话态）；长静音时长（`long_ms`）始终不小于短静音（`short_ms`）。这些参数保存后会重建语音服务生效（可能打断当前这一句）。
- **云端早回 final 不再截断后半句**：豆包云 ASR 可能在短暂停顿时就返回一版最终结果，而本地端点还在认为你在说话；桌宠会暂存这版结果到端点长静音再发给模型，若你接着往下说则丢弃这版早到结果，避免半句话先答、后半句再重答一遍。
- **慢连接下的短句不丢**：开始说话即缓冲音频。如果一句话很短（如「好」「停」）、说完时本地 ASR 会话还没连上，连接建立后桌宠仍会把这句缓存的音频补送进去并立即收尾取转写结果（未开口时的重臂预滚音频仍会丢弃，防自己打断自己）。
- **短语气词按能量区分**：本地 ASR 的低信息过滤只把**低能量**（`peak_rms < 300`）的短填充词（「嗯」「啊」「哦」等）当噪声丢掉；正常音量说出的「嗯」「对」会正常进入对话。云端 ASR 音频片段不走本地这条过滤。
- **30 秒最长连续说话保护**：端点一直判定在说话、连续超过 30 秒时，桌宠会强制触发一次端点结束并收尾当前识别会话，避免本地音频缓冲撞到 30 秒上限丢旧帧、或云端持续计费不结束。
- **端点免打扰窗口不插话**：外部弹幕/插件回合在麦克风正在说话或本句识别尚未收尾时不会抢先启动回复，等麦回合完成后由仲裁器统一处理。

## Qwen3-ASR 本地引擎

- 运行依赖安装（仅源码 / 开发环境；核心安装包默认不带 torch）：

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

- 「识别设备」默认 `auto`：有 NVIDIA GPU 且 CUDA 运行时可用时走 GPU，否则自动落到 CPU（CPU 使用 int8 量化）。
  CUDA 运行时在首次转写时才报错（例如缺少 `cublas64_12.dll`）时，`auto` 会自动回退 CPU 并重试本次转写，
  `/health` 的 `device` 会如实变成 `cpu`。
- 显式选择 `cuda` 时不会静默回退：缺运行时会直接报错，便于确认 GPU 环境。
- GPU 需要本机可加载 cuBLAS 12。支持自动发现：`LOCAL_ASR_CUBLAS_DIR` 环境变量、`CUDA_PATH`
  下的 `bin`、当前 venv 里 pip 安装的 `nvidia-cublas-cu12`（`nvidia/cublas/bin`）、以及 `torch/lib`。
  不装 CUDA Toolkit 时可直接：

  ```powershell
  pip install nvidia-cublas-cu12==12.4.5.8
  ```

- 没有 GPU 时建议换小模型（如 faster-whisper-small），纯 CPU 转写会明显变慢。

## 开发环境安装与本地调试

```powershell
pip install -r requirements-voice-packs.txt
```

启动服务（通常由桌宠自动拉起，无需手动执行）：

```powershell
python -m pet --local-asr-service --host 127.0.0.1 --port 8001 --model-dir <包含 model.bin 的目录> --device auto
```

健康检查：`GET http://127.0.0.1:8001/health`
转写接口：`POST http://127.0.0.1:8001/v1/audio/transcriptions`（OpenAI 兼容 multipart WAV）
