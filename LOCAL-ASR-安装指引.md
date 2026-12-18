# 本地语音转写（faster-whisper）安装指引

实时语音对话支持两种语音识别引擎：

- **豆包云识别**：免安装，在「设置 → 模型与 API → 对话模型 / 语音合成」里填好豆包 API Key 即可使用。
- **本地语音转写**：离线、免云密钥，使用随应用自带的 faster-whisper 工作进程，需要本机有一份 faster-whisper 模型。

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
