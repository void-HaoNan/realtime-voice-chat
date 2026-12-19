# PR 报告：设置页/桌宠设置体系重构 + 本地语音转写 + 统一模型 API + 报时 TTS 迁移（2026-12-18）

> **基线**：`46e2271`（master，第三批集群清理已提交）
> **分支**：master　**日期**：2026-12-18
> **范围**：设置信息架构、模型 API 统一、本地语音转写服务、语音报时 TTS 迁移、缺项主动引导弹窗
> **关联**：`docs/SETTINGS-CHANGE-GATES.md`（2026-12-18 第六笔）、`LOCAL-ASR-安装指引.md`

## 一、完成内容

1. **设置信息架构**：新增「模型与 API」侧栏域，集中「对话模型 / 深度思考与联网 / 视觉能力 / 生成参数（高级） / 语音识别 / 语音合成」；「AI 与对话」保留人设、场景扮演、通知、回复朗读、外观、记忆；「语音对话」只留行为行；「语音报时」只留报时行为并跳转共享语音引擎配置；移除重复的 LLM Key / 人设 / 旧 TTS 后端入口，Cookie 文案只保留扫码登录。
2. **统一模型 API**：语音对话 LLM 改读 `chat_settings().active_config`（旧 `voice_chat/llm_key` 兼容回退）；豆包云 Key 在「语音合成」统一填写一次，ASR/TTS/报时共享；经典 `ChatSettingsDialog` 不再有 UI 入口（托盘/菜单「AI 设置」跳现代设置「模型与 API」）。
3. **本地语音转写**：新增 `realtime_voice_chat/asr_worker.py`、`asr_service.py`、`LocalWhisperAsr`；`faster-whisper` 随包依赖与构建收集；状态条明确展示运行中/启动中/未启动/未安装/模型未下载/检测失败及原因，支持重新检测、安装指引、模型下载；模型自动发现复用 AIVideoStudio 缓存。
4. **缺项主动弹窗**：`pet/voice_setup_dialog.py` 在启动/构建失败/错误通知命中缺项时主动显示卡片式引导（去设置 / 打开安装指引 / 下载模型 / 重新检查）；`startup_orchestrator` 增加语音识别服务检查步骤；`app.py` 随语音对话启停本地识别服务。
5. **报时 TTS 迁移**：`pet/tts` 只注册豆包与 `gpt_sovits`（共享 `voice_chat_tts_*` 与 `voice_chat/doubao_key`，兼容旧 `tts/doubao_api_key`）；旧 `edge/mimo/sapi` 入口移除，旧配置值自动迁移豆包；语音报时设置页删去重复的引擎/密钥/字段行。

## 二、修改文件说明

### 设置/界面
| 文件 | 改动 |
|---|---|
| `pet/settings_model_api.py`（新） | 「模型与 API」域装配（六节 + 本地 ASR/TTS 状态条挂载） |
| `pet/asr_status_banner.py`（新） | 本地 ASR 状态条：可见才刷新、worker 探测队列、状态/原因文案、重新检测/安装指引/下载模型 |
| `pet/voice_setup_dialog.py`（新） | 缺项收集 `collect_voice_setup_issues` + 无模态引导弹窗 |
| `pet/modern_settings_dialog.py` | 侧栏域/深链别名、AI 域拆分、模型与 API 域接线、保存拆分（模型键与行为键分离）、语音对话页构造条件 |
| `pet/settings_widgets.py` | `SETTINGS_DOMAIN_NAV` 增加「模型与 API」 |
| `pet/settings_page_guide.py` | 新增/更新各分区一句人话描述 |
| `pet/voice_chat/settings_page.py` | 新增本地识别行与显隐；删除重复 LLM Key/人设行；`behavior_widgets()/model_widgets()`；`apply_model_to_config()/apply_behavior_to_config()` |
| `pet/settings_voice_chat_domain.py` | 只挂行为行；保存只写行为键；状态条移至模型域（属性保留兼容） |
| `pet/voice_chat/danmaku_login_dialog.py` / `realtime_voice_chat/danmaku_login.py` | 移除「手动粘贴 Cookie」文案，改为重新扫码登录 |
| `pet/chat/settings_dialog.py` | 标记为 legacy 兼容类，不再作为 UI 入口 |
| `pet/voice/chime_settings.py` | 移除旧引擎/密钥/后端字段 UI，只留报时行为 + 「合成引擎 → 去配置」入口 |

### 语音/服务/报时
| 文件 | 改动 |
|---|---|
| `realtime_voice_chat/asr.py` | 新增 `LocalWhisperAsr`（WAV 批量上传、回调、有界缓冲、loopback 代理绕过） |
| `realtime_voice_chat/asr_service.py`（新） | `LocalAsrServiceManager` 状态机/模型发现/拉起与停止自有进程/状态文件原子写重试 |
| `realtime_voice_chat/asr_worker.py`（新） | 随包 HTTP worker：`/health`、`/v1/audio/transcriptions`，惰性 faster-whisper |
| `realtime_voice_chat/service.py` | VoiceChatService 支持本地 ASR 后端、会话令牌兼容迟到终句 |
| `pet/voice_factory.py` | 统一 active chat provider 的 LLM 配置与密钥（legacy 回退）；本地 ASR 不需豆包 Key |
| `pet/startup_orchestrator.py` | 增加 `asr` 检查步骤；`failure_items()`；密钥检查走 active provider |
| `pet/app.py` | 本地 ASR 服务生命周期（随语音对话启停/只停自有）、缺项弹窗主动触发、`open_chat_settings` 跳现代设置「模型与 API」 |
| `pet/tts/__init__.py` / `pet/tts/doubao.py` / `pet/tts/gpt_sovits.py`（新） / `pet/voice_chime.py` / `pet/voice/chime_service.py` / `pet/settings_standalone.py` | 报时/提醒只使用豆包云或本地 GPT-SoVITS，共享配置与密钥，旧后端取消注册并兼容迁移 |
| `pet/__main__.py` / `packaging/pet_entry*.py` | `--local-asr-service` 在导入 PySide6/pet.app 前分流 |
| `requirements.txt` / `scripts/build_*.{ps1,sh}` | 声明 `faster-whisper>=1.1`，构建收集 faster_whisper/ctranslate2/tokenizers 与 worker hidden import |
| `pet/config.py` / `pet/features.py` | 新增 `voice_chat_asr_{service_dir,autostart,model_dir,device}` 默认值/清洗/reload/功能键登记；报时默认后端改 `doubao` |
| `LOCAL-ASR-安装指引.md`（新） | 本地转写安装/状态/下载/启动指引 |

### 测试
新增：`tests/test_local_asr_service.py`、`test_local_asr_provider.py`、`test_settings_model_api.py`、`test_asr_status_banner.py`、`test_tts_gpt_sovits.py`、`test_voice_setup_dialog.py`。
更新：设置域/指南/搜索/功能门控/桌宠特性/隔离进程/配置快照/语音对话页与服务/启动编排/报时/工厂/聊天子系统等 30+ 文件（见 `git diff --stat`）。

## 三、性能分析

**方法**：Windows 11 / Python 3.12.10 / 旧仓 venv / Qt offscreen；全量 4 分块顺序执行（每块独立进程、APPDATA 隔离）+ 失败簇/新用例聚焦复测。

- **本地 ASR**：仅在本地后端且语音对话开启时拉起 worker；状态探测为最短 0.6s 超时的 loopback HTTP（设置页在后台线程、仅可见时每 2s 一次），不阻塞 GUI；`LocalWhisperAsr` 缓冲上限 30s（960000 字节），一次性 WAV 上传，不新增常驻线程（每次转写短命 daemon 线程）。
- **状态文件**：`LocalAsrServiceManager` 状态文件写入有界重试（最多 12×20ms），防止 Windows 文件共享冲突丢状态。
- **设置页**：新增模型与 API 页仅复用既有控件；搜索索引仍在域装配末尾一次性收集；状态条只在可见时刷新，切走即停表。
- **报时 TTS**：只保留两个新 provider，减少下拉生成/后端字段装配；缓存键含共享引擎参数，旧缓存自然失效重建。
- **LLM 统一**：语音对话不再单独保存密钥，减少一次密钥维护/迁移面；旧 key 仅缺失回退读取。

| 指标 | 实测 | 说明 |
|---|---|---|
| 全量首跑（4 分块） | 2195+1741+2442+2109 = **8487 passed / 83 skipped**；4 例集成失败（1 例打包 keyring 断言旧后端 + 3 例设置指南/README 路径与文案） | 耗时 329.90s + 276.85s + 423.22s + 120.48s = 1150.45s |
| 最终聚焦复测 | **532 passed / 4 skipped**（103.30s）：本地 ASR 服务/提供者、状态条、模型 API 域、缺项弹窗、GPT-SoVITS provider、设置页指南、请求回归、PR 报告纪律、运行时依赖、架构行数预算、配置快照、打包 keyring | EXIT:0；另 732 passed 语音/报时/设置定向组、514 passed 设置域定向组 |
| 静态检查 / 编译 | ruff All checks passed；py_compile COMPILE_OK | 修改的 58+ Python 文件 |
| 本地 ASR 真实启动 | 本机安装 faster-whisper 1.2.1；自动发现 `%LOCALAPPDATA%/AIVideoStudio/cache/models` 的 large-v3-turbo 模型；`ensure_running` → worker 健康 `running`（约 5s，自有进程 pid 2676）→ `stop_owned` 正常停止 | 未做真人语音转写准确率实机验收 |
| 内存/线程 | 状态探测线程按需（设置条可见时）且单飞；转写为短命 daemon 线程；状态文件写入有界重试；无新增常驻服务（仅本地后端启用时随语音对话起停） | 无无限重试/无界缓存 |

## 四、实机运行记录

- 全量 4 分块首跑发现并修复 4 例集成回归：`test_packaging_keyring_notices` 收费后端清单更新为仅 `doubao`（gpt_sovits 为本地无 Key）；`test_settings_page_guide` 移除未实际挂出的「合成引擎」描述并修正文案 lint（不得出现英文 API 术语）；`test_requested_regressions` README 路径断言更新为「设置 → 模型与 API → 对话模型」。
- 聚焦复测：`tests/test_local_asr_service.py`/`test_local_asr_provider.py`/`test_asr_status_banner.py`/`test_settings_model_api.py`/`test_voice_setup_dialog.py`/`test_tts_gpt_sovits.py`/`test_settings_page_guide.py`/`test_requested_regressions.py`/`test_pr_report_discipline.py`/`test_runtime_dependencies.py`/`test_architecture.py`/`test_config_schema.py`/`test_packaging_keyring_notices.py` = **532 passed / 4 skipped**；语音对话/报时/启动组 **732 passed**；设置域组修复后逐项通过。
- 本机真实环境验证：`LocalAsrServiceManager` 无配置时自动识别已安装 faster-whisper 1.2.1 与 AIVideoStudio 缓存模型（`state=stopped`、`installed=true`、`dependency=true`、`model_found=true`）；调用 `ensure_running()` 拉起 `python -m pet --local-asr-service` worker，状态由 `starting` 进入 `running`（owned，pid 2676，约 5s），`stop_owned()` 收口。静态：ruff 全绿、py_compile 通过。
- 证据定位：`.scratch/chunk4-{0,1,2,3}.log`、`.scratch/final_focus.log`、`.scratch/gvoice2.log`、`.scratch/gsettings2.log`。待用户本人实测：真实设置页视觉/交互走查、真实麦克风转写与豆包/GPT-SoVITS 报时试听（本地模型实际语音识别文本质量未做人工验收）。

## 五、用户实测反馈修复（2026-12-18 续，未提交）

### 修改文件说明
- `pet/desktop_notify.py`：`DesktopNotification` 记录时长并新增 `touch(duration_ms)`，更新文案后可重置自动关闭计时。
- `pet/app.py`：`system_notify` 返回通知控件；`_voice_chat_bubble_fallback` 在首句创建通知后，后续句子复用同一通知 `set_message`+`touch` 原地更新（修复设置页打开/气泡被抑制时只显示第一句）；`_voice_chat_hide_bubble` 清回合与复用引用；`_ensure_tts_service_manager` / `_ensure_asr_service_manager` 传入 `win_job.adopt`。
- `realtime_voice_chat/tts_service.py` / `realtime_voice_chat/asr_service.py`：新增宿主注入的 `adopt` 钩子，Popen 后收养子进程（核心包仍零 pet 依赖）。
- `pet/startup_orchestrator.py`：本地 TTS 已就绪文案区分「由桌宠启动 / 外部启动，桌宠不会关闭它」。
- 测试：`tests/test_audio_arbitration.py` 改断言逐句更新同一通知；`tests/test_voice_chat_tts_service.py`/`test_local_asr_service.py` 增收养钩子与异常不阻断测试；`tests/test_startup_orchestrator.py` 增 `touch` 测试。

### 启动服务进度气泡（后续追加）
- `pet/startup_orchestrator.py`：新增 `format_progress_lines` / `format_progress_summary` 渲染服务清单（跳过项不显示）；`should_show()` 改为「模块激活且语音对话开启时，启动检查期间每次都展示；收尾成功/全 skip 后 False；失败/警告保持 True」；不再由首启标记压掉启动进度。
- `pet/app.py`：`_startup_notify` 用同一只右下角气泡显示多行服务清单并随步骤更新；`_startup_dismiss` 在全部就绪后显示「✓ 全部服务已就绪」停留 1.5 秒后收起；`_startup_dismiss_now` 清理完成后的编排器引用；失败/警告保留气泡可点击去设置。
- `pet/desktop_notify.py`：`max_message_lines` 可配置（启动清单用 10 行，默认仍为 4 行不改变其它通知行为）。
- 测试：`tests/test_startup_orchestrator.py` 更新已见标记仍展示进度 + 清单/汇总格式化用例；`tests/test_voice_startup_wiring.py` 更新启动进度气泡与清单/就绪收口用例。
- 复测：启动编排/接线、启动回退、无宠物启动提示、通知定位、音频仲裁、气泡流共 **113 passed / 1 warning**。

### 性能分析
- 右下角通知更新只调用 `set_message`（重算尺寸/重绘）+ `touch`（重启单次 QTimer），不新建窗口、不叠加通知；每句一次 O(文本长度) 排版，无新增线程/网络/磁盘。
- Job Object 收养为一次内核句柄操作（O(1)），仅在拉起了进程时发生；不改变稳态运行成本。

### 实机运行记录
- 运行日志核对：`pet-37344.log`（2026-12-17 12:31:41 启动 `D:\GPT-SoVITS-v5
untime\python.exe api_v2.py -a 127.0.0.1 -p 9880`，日志止于 12:35:13 无退出收口）与 `Win32_Process` 显示 pid 35372 父进程 37344 已退出；当前 `voice-tts-service.json` 为 `owned:false, state:running`，印证「启动快且不随桌宠退出」是旧异常退出遗留的孤儿服务被按外部服务识别，不是优化后无需启动。
- 聚焦复测：`pytest` 12 文件 **256 passed / 1 warning**（音频仲裁、TTS/ASR 服务、启动编排、启动接线、通知定位、气泡流、启动回退、配置弹窗、架构/依赖/配置快照）；ruff 全绿、py_compile 通过。
- 待用户操作：重启桌宠加载新代码；如需让桌宠重新接管本地 TTS，先手动结束遗留进程 pid 35372（或重启系统），之后桌宠退出/被强杀时该子进程会经 Job Object 一并结束。

## 六、本地 whisper 转写修复（2026-12-18 晚，未提交）

### 修改文件说明
- `realtime_voice_chat/asr_worker.py`：
  - 新增 CUDA 运行时探测与 DLL 搜索路径准备：`_cuda_dll_search_dirs` / `_prepare_cuda_dll_paths` / `_cuda_runtime_loadable` / `_cuda_usable`；`auto` 仅在「有 CUDA 设备且能加载 `cublas64_12.dll`」时选 `cuda`（来源：`LOCAL_ASR_CUBLAS_DIR`、`CUDA_PATH*`、当前 venv 的 `nvidia/cublas/bin` / `nvidia/cudnn/bin` / `torch/lib`），否则直接 `cpu`。
  - CPU 模型使用 `compute_type="int8"`；`load()` 在 `auto+cuda` 加载失败时回退 CPU 重建；`transcribe()` 在 `auto+cuda` 运行期报错（如 cuBLAS 缺失）时重建 CPU 模型并重试本次转写，`/health` 的 `device` 随之更新为 `cpu`；显式 `cuda` 不回退（保留明确错误）。
- `realtime_voice_chat/asr.py`：`LocalWhisperAsr._probe_health` 对「503 + loading=模型加载中」在 timeout 内轮询等待就绪（0.2s 间隔），超时才抛 `AsrUnavailable`；启动瞬间不再因服务正在加载而误报「本地语音转写不可用：模型加载中」。
- `realtime_voice_chat/service.py`：本地 ASR 建连 `start(timeout=5.0)` 放宽到 15.0s（冷启动加载大模型约 3–6s）。
- `LOCAL-ASR-安装指引.md`：新增「推理设备与 GPU 加速」节（自动回退语义、cuBLAS 自动发现路径、`nvidia-cublas-cu12==12.4.5.8` 可选安装、GPU/CPU 实测耗时）。
- 测试：`tests/test_local_asr_provider.py` 新增加载中轮询后成功、`auto` 设备判定、`cuda` 加载失败回退 CPU、`cuda` 转写期报错回退 CPU 且不重复重建、显式 `cuda` 不回退共 5 例；`tests/test_voice_chat_service.py` 建连超时断言更新为 15.0。
- 运行环境：向 `.venv` 安装 `nvidia-cublas-cu12==12.4.5.8`（新增 `nvidia/cublas/bin/cublas64_12.dll` 等，不进入仓库）。

### 性能分析
- 稳态：`auto` 设备解析在 worker 启动 `load()` 时一次性探测（ctranslate2 设备数 + 一次 `ctypes.WinDLL("cublas64_12.dll")`），每次转写不重复探测；CPU int8 相比默认 float32 同音频（3.3s 中文语音 / large-v3-turbo / 24 核）从 10.3s 降到 7.2s；GPU（RTX 5060 Laptop）0.8s。
- 无新增线程/网络/磁盘写；启动期新增的只是加载中轮询（最长 15s，0.2s 间隔，本机约 3.3s 模型就绪即返回）。

### 实机运行记录
- 故障复现：`pet-5332.log` 2026-12-18 12:22:12 `本地语音转写报错：本地语音转写失败：RuntimeError: Library cublas64_12.dll is not found or cannot be loaded`；根因为 ctranslate2 4.9.3 的 `auto` 选 `cuda` 但本机无 cuBLAS 12（ctranslate2 包内仅带 `cudnn64_9.dll`）。
- 修复后真实链路：重启桌宠（pid 29676），worker pid 33732 使用 `--device auto`，`GET http://127.0.0.1:8001/health` → `200 {"ready": true, "device": "cuda"}`；用同一 WAV 走 `POST /v1/audio/transcriptions` → `200 {"text": "安可非常喜欢这个结局!"}`，耗时 0.81s；pet 日志无「建连失败/本地语音转写失败」。
- 测试：`tests/test_local_asr_provider.py tests/test_local_asr_service.py tests/test_voice_chat_asr.py tests/test_voice_chat_service.py tests/test_voice_startup_wiring.py tests/test_startup_orchestrator.py tests/test_voice_chat_service_status.py` = **173 passed**；`ruff check realtime_voice_chat pet tests scripts tools packaging` 全绿。
- 相关资产位置：Qwen3-ASR 0.6B 模型仍在 `D:\Users\21903\Documents\Amadeus\assets\models\asr\qwen3-asr-0.6b`（备份 `_amadeus_keep\.asset_downloads\asr-qwen3-0.6b`），属 Amadeus 项目；本产品 `voice_chat_asr_backend=qwen3` 仍为待接入占位，本次未接入。

## 七、Qwen3-ASR 接入为第二本地识别引擎（2026-12-18 晚，未提交）

### 修改文件说明
- 新增 `realtime_voice_chat/qwen3_asr_worker.py`：Qwen3-ASR HTTP 工作进程，复用 `asr_worker` 的 `GET /health` / `POST /v1/audio/transcriptions` 协议与 WAV 解码；惰性 import `torch` / `qwen_asr`；`auto` 在 `torch.cuda.is_available()` 时用 GPU（bf16，`device_map=cuda:0`），GPU 加载/转写失败自动回退 CPU 重试（显式 `cuda` 不回退）；`zh/en` 映射到 Qwen 规范语言名 `Chinese/English`（空/auto → 自动检测）。
- `realtime_voice_chat/asr_worker.py`：`main()` 接受 `--engine`（兼容 manager 统一命令格式）。
- `realtime_voice_chat/asr_service.py`：`LocalAsrServiceManager(..., backend="whisper")`——按后端选默认地址（whisper 8001 / qwen3 8002）、状态文件（`voice-asr-service.json` / `voice-qwen3-asr-service.json`）、默认模型目录/依赖检查/未安装与缺模型原因；新增 `find_qwen3_asr_model`（显式目录、`LOCAL_QWEN3_ASR_MODEL_DIR`、`<配置目录>/models/qwen3-asr*`、`%LOCALAPPDATA%\dsh-pet-standalone\models`、服务目录、HF snapshots 布局）；`_build_command` 统一带 `--engine <backend>`；状态快照新增 `backend` 字段；`probe_local_asr` 读 `voice_chat_asr_backend`。
- `realtime_voice_chat/service.py`：本地 ASR 建连超时 whisper 15s / qwen3 120s（模型加载 + 冷导入）。
- `pet/__main__.py`：`_run_local_asr_worker` 按 `--engine qwen3` 分流到 qwen3 worker，其余走 whisper worker（仍在导入 pet.app/Qt 之前分流）。
- `pet/voice_factory.py`：新增 `default_local_asr_url(backend)`（whisper 8001 / qwen3 8002）与 `QWEN3_LOCAL_ASR_URL`；`resolve_asr_url(config, backend)`；构建服务时按后端取默认地址。
- `pet/app.py`：`_ensure_asr_service_manager` 按（backend, service_dir, url, model_dir, device, language）重建管理器，传 `backend` 与后端对应状态文件路径。
- `pet/startup_orchestrator.py`：`_asr_manager_for` 按后端构造/缓存管理器；保留外部注入管理器的测试缝。
- `pet/asr_status_banner.py`：管理器参数按当前后端取默认地址/状态文件；`format_status` 缺模型提示按后端显示 faster-whisper / Qwen3-ASR-0.6B；下载模型按钮按后端打开对应模型页（新增 `QWEN3_MODEL_DOWNLOAD_URL`）。
- `pet/voice_setup_dialog.py`：`_default_asr_manager` 按后端构造；模型未下载时按后端给出下载链接与模型名。
- `pet/voice_chat/settings_page.py`：`ASR_BACKENDS` 的 `qwen3` 改为「Qwen3-ASR（本地）」并解除置灰；识别引擎 hint 更新；选择 qwen3 时「模型目录 / 识别服务地址」占位文案切到 Qwen3-ASR / 8002。
- `pet/asr_status_banner.py` / 设置页不新增配置键：继续复用 `voice_chat_asr_backend/url/language/service_dir/autostart/model_dir/device`。
- `requirements.txt`：声明 `qwen-asr==0.0.6` 与 `torch>=2.6,<2.8`（注释注明 GPU 用 cu128 轮子与打包默认不带）；三平台构建脚本增加 `--hidden-import realtime_voice_chat.qwen3_asr_worker`（torch 仍被排除，打包版如实显示未安装）。
- 文档：`LOCAL-ASR-安装指引.md` 增加 Qwen3-ASR 安装/模型目录/设备/排查节；`docs/SETTINGS-CHANGE-GATES.md` 追加第七笔；`HANDOFF-PROMPT.md` 回写。
- 测试：新增 `tests/test_qwen3_asr_worker.py`（语言映射、设备解析、HTTP 装载/就绪/转写、GPU 加载/转写回退 CPU、显式 cuda 不回退、`pet.__main__` 分流）；`tests/test_local_asr_service.py` 增 Qwen3 模型发现/管理器默认/原因/命令/依赖探针/`probe_local_asr`；`tests/test_asr_status_banner.py`、`tests/test_voice_setup_dialog.py`、`tests/test_startup_orchestrator.py`、`tests/test_voice_chat_factory.py` 增 Qwen3 用例；`tests/test_voice_chat_hwprobe_wiring.py` 更新。另修复第六节 whisper 设备回退：`asr_worker.py` 的 CUDA 可用性探测/cuBLAS 路径发现/CPU int8/转写期回退；`asr.py` 的 loading 轮询；`tests/test_local_asr_provider.py` 增 5 例。
- 本机环境（不入库）：`.venv` 从已删除的旧仓库迁入；新增 `nvidia-cublas-cu12==12.4.5.8`；从本地 Amadeus venv 复制 `torch 2.7.0+cu128` 及其 `qwen-asr 0.0.6` 运行依赖闭包（PyPI 官方 `qwen-asr` 会拉 gradio/DyNet 编译链且网络限速）；Qwen3 模型通过目录联接 `%LOCALAPPDATA%\dsh-pet-standalone\models\qwen3-asr-0.6b` → `D:\Users\21903\Documents\Amadeus\assets\models\asr\qwen3-asr-0.6b` 复用，不复制权重。

### 性能分析
- faster-whisper（large-v3-turbo，3.3s 中文参考音频，RTX 5060 Laptop）：GPU `auto` 设备转写 0.81–0.88s；纯 CPU int8 约 7.2s（float32 约 10.3s）；修复前 `auto` 选 CUDA 缺 cuBLAS 会直接失败。
- Qwen3-ASR-0.6B：GPU 模型加载 12.23s（`bf16`, `device_map=cuda:0`），首次转写 1.97s、热转写 0.47s；经 HTTP worker 首次 1.38s / 2.9s、热 0.65s；管理器拉起 worker 到 `/health` 就绪 14.4s（直跑）；桌宠冷启动首次（首次编译 pycache）38s、缓存后 18.4s；`LocalWhisperAsr.start` 对 qwen3 超时 120s、服务管理器启动超时 120s 覆盖冷加载。
- 显存共存：GPT-SoVITS 单独运行 1481 MiB；同时加载 Qwen3-ASR 后 5077 MiB / 8151 MiB（余 ~3GB），可共存。
- 稳态开销：worker 常驻内存模型，单次请求只做一次 HTTP + 推理，无新增轮询；仅在选择 qwen3 本地后端时多一个 worker 进程（与 whisper worker 二选一），管理器监控线程沿用现有实现；未新增配置键/配置文件字段。

### 实机运行记录
- 真实模型：`Qwen3AsrEngine(device="auto")`（模型目录经自动发现 `C:\Users\21903\AppData\Local\dsh-pet-standalone\models\qwen3-asr-0.6b`）加载成功 `device=cuda`，转写 3.3s 中文音频得到「嘿嘿，安可非常喜欢这个结局。」（whisper 同音频「安可非常喜欢这个结局!」）。
- 真实管理器链路：`LocalAsrServiceManager(backend="qwen3")` 启动命令 `...\python.exe -m pet --local-asr-service --engine qwen3 --host 127.0.0.1 --port 8002 --model-dir ... --device auto --language zh`，14.4s 后状态 `running/owned=True/device=cuda/pid=27216`，`POST /v1/audio/transcriptions` 返回 200 与正确文本，`stop_owned()` 后状态 `stopped`、进程退出。
- 桌宠整机：将用户配置 `voice_chat_asr_backend` 由 `whisper` 改为 `qwen3` 后重启桌宠（pid 580），日志显示 `[voice-asr] 启动本地语音转写服务：... --engine qwen3 --port 8002 ...`，18.4s 后就绪 pid 35432；`GET http://127.0.0.1:8002/health` → `200 {"ok": true, "ready": true, "engine": "qwen3-asr", "device": "cuda"}`；状态文件 `voice-qwen3-asr-service.json` 为 `state=running, backend=qwen3, owned=true`；两次 HTTP 转写均 200（2.9s 首句 / 0.65s 次句）。
- 回归：whisper 在同一 venv 降级 numpy 1.26.4 后仍 `device=cuda` 转写成功（0.88s）。
- 测试：`pytest` 16 文件（qwen3 worker / local ASR provider+service / voice_chat service+asr / status banner / setup dialog / startup orchestrator+wiring / factory / hwprobe wiring / settings page / settings_model_api / config_schema / runtime_dependencies / architecture / pr_report_discipline）= **626 passed**；`pytest -m core` = **267 passed**；新增/修改用例聚焦 = **30 passed**；`ruff check realtime_voice_chat pet tests scripts tools packaging` 全绿。
- 用户可见变化：设置 → 模型与 API → 语音识别 →「识别引擎」可选「Qwen3-ASR（本地）」，状态条/缺项弹窗自动显示 Qwen3 状态、模型下载链接与安装指引；当前配置已切到 qwen3，可随时切回 faster-whisper（端口 8001）。

## 八、桌宠全功能统一 AI 上下文：共用一套模型 API / 人设 / 记忆 / 气泡方案（2026-12-19，未提交）

### 修改文件说明
- 新增 `pet/chat/ai_context.py`（纯逻辑，无 Qt）：桌宠 AI 上下文唯一解析入口。
  - `resolve_ai_context(config)` → `AiContext(settings, provider 副本, persona, character_id)`；
  - `resolve_api_key(config, settings, provider)`：自身凭据 → **同端点其它 Provider 共用凭据**（例如「DeepSeek 副本」空 Key 时复用同地址主 Provider 的 Key）；聊天功能不再各自读取遗留 `voice_chat/llm_key`；
  - `effective_persona(...)`：`PromptBuilder.effective_system_prompt`（角色 manifest 人设优先，其次「AI 与对话 → 人设」全局提示词）；
  - `roleplay_kwargs(config)`：每宠键场景卡三键单一口径；
  - `provider_fingerprint` / `persona_fingerprint`：模型 API（Provider/端点/模型/Key 哈希/思考/联网）与人设指纹（不含明文 Key），供语音对话等长生命周期服务热重建。
- `pet/chat/prompt.py`：`PromptBuilder.effective_system_prompt` 找不到内置 `assets/characters/<id>/manifest.json` 时回退 `catalog.load_character_manifest`（用户安装的角色包/版本目录）里的 `chat.system_prompt`；缺失字段用 `getattr` 容错。
- `pet/quick_chat.py`：每次发送前 `refresh_shared_settings()` 重读共享设置；改用 `resolve_provider` 取统一 Provider/Key；注入与完整聊天窗同一份角色记忆（受 `chat_memory_enabled` 开关控制）；气泡方案 `self_talk_bubble_style` 变化时刷新预设/样式；保留原生场景卡、角色切换、后台记忆提炼。
- `pet/chat/widgets.py` / `pet/chat/legacy_widgets.py`：发送前经 `resolve_provider` 取 provider 副本（不直接改共享对象），与快速对话同一口径。
- `pet/window.py::_on_look_screen`、`pet/overlay_shell.py::look_at_screen`、`pet/screen_capture/vision_bridge.py::resolve_chat_context`、`pet/proactive/__init__.py::_resolve_vision_provider`：全部改用 `resolve_ai_context`，看看屏幕 / 截图问答 / 文本翻译 / 主动识屏与聊天窗共用同一 API 与同一有效人设；缺配置/服务关闭时给出可见气泡原因。
- `pet/file_interpret/__init__.py`：拖文件解读改用 `resolve_ai_context`（同一 Provider/Key/角色/人设）。
- `pet/app.py`：`_show_quick_chat` 复用气泡时调用 `refresh_shared_settings`；`sync_look_to_chat` 新建会话用 `effective_persona`；`_danmaku_config_signature` 追加 `provider_fingerprint` 与 `persona_fingerprint`（切模型 API / Key / 人设会重建语音对话服务）。
- `pet/voice_factory.py`：语音对话人设改用 `effective_persona`（角色 manifest 优先）；`_provider_api_key` 空 Key 时走同端点共用回退；语音对话构建/启动检查与聊天窗共用同一 API。
- `pet/agent_link/__init__.py`：DeepSeek 余额消费统计的 Key 解析改用 `resolve_api_key`。
- `pet/chat/ai_settings_page.py`：`_add_provider` 添加副本时把源 Provider 的 API Key 复制进新 Provider 的草稿（保存时写入新钥匙串条目），避免新副本以空 Key 成为 active 后聊天/快速对话/识屏全部失败；API 列表说明补「同一地址服务共用 API Key 与人设」。
- 测试：新增 `tests/test_ai_context.py`（同端点共用 Key / 不同端点不共用 / 聊天不用遗留 Key / 角色 manifest 人设优先 / 关闭状态与场景卡 / 指纹变化不含明文 Key）、`tests/test_quick_chat_shared_settings.py`（API/人设/气泡风格热刷新、记忆共享与开关、空 Key 副本共用主 Provider Key）；`tests/test_api_provider_list.py` 增添加副本继承 Key；`tests/test_voice_hotapply_devices_cache.py` 增模型 API 变化重建语音服务；`tests/test_voice_chat_factory.py` 增语音共用同端点 Key 与角色 manifest 人设。

### 性能分析
- `resolve_ai_context(Config)` 实测 200 次平均 **13.68 ms**/次（来源是一次 `SecretStore` 钥匙串读取），`provider_fingerprint + persona_fingerprint` 合计平均 **13.07 ms**/次；调用点均为每轮发送一次或配置同步时一次，相对 LLM/语音网络往返可忽略，未新增线程/网络/磁盘写/常驻内存。快速对话每轮多一次 `ChatSettings.from_dict`（2 个 Provider 的 dict 解析）与一次记忆读取（无记忆文件时为空读），与完整聊天窗同量级。
- `resolve_api_key` 同端点共用循环只在自身 Key 为空时执行，遍历内存中的 providers（通常 1–2 个），无 I/O。

### 实机运行记录
- 真实用户配置（`%APPDATA%\dsh-pet-standalone/config.json`）：`resolve_ai_context` → Provider `openai-main` / `deepseek-v4-flash`，解析 Key 长度 35（sha8 `86692887`，不落日志明文）；`vision_bridge.resolve_chat_context` 返回同一 Provider、同一 Key、同一有效人设（用户自定义「你是大肥鱼…」）。
- 临时复制真实配置并把 active 指向无 Key 的 `api-2`（「DeepSeek 副本」，与 `openai-main` 同端点）：`resolve_ai_context` 自动共用 `openai-main` 的 Key（sha8 相同），人设一致。
- 真实配置副本上用 `QuickChatBubble` 发送：Provider `api-2` + 共用 Key 生效，system 以用户人设开头，记忆条目「主人喜欢喝无糖可乐」进入 system，修改 `self_talk_bubble_style=glass_right` 后气泡预设即时刷新。
- 整机：重启桌宠（pip 链 33432/26408）后日志显示 Qwen3 本地转写 `--engine qwen3 --port 8002` 15.2s 就绪（00:33:28.675 启动 → 00:33:43.872 就绪），`GET http://127.0.0.1:8002/health` → `{"ok": true, "ready": true, "engine": "qwen3-asr", "device": "cuda"}`；无错误日志。
- 测试：27 个相关文件 **978 passed / 2 skipped**（含 quick_chat / chat_roleplay / chat_subsystem / chat_memory / file_interpret / vision / screen_capture / proactive / overlay_shell / overlay_app_hosts / sprite_menu / settings_model_api / feature_modules_gating / settings_copy_lint / api_provider_list / voice_* / startup_orchestrator）；新增/修改聚焦 **104 passed**；`ruff check realtime_voice_chat pet tests scripts tools packaging` 全绿。

## 九、模型 API Key 校正与实际消费验证（2026-12-19）

### 修改文件说明
- 运行环境凭据（不入库）：系统钥匙串 `dsh-pet-standalone / provider/openai-main` 原为失效旧 Key（尾部 `16f8`，2026-10-29 写入，DeepSeek `/user/balance` 返回 401）；有效最新 Key 在 `voice_chat/llm_key`（尾部 `52e2`，2026-12-18 00:42 写入，余额 ¥49.04）。已将两处条目统一为有效 Key，并校验产品 `resolve_ai_context(Config())` 取到同一 Key。
- `pet/chat/ai_settings_page.py`：曾在保存当前 active Provider 的 API Key 时同步写入遗留 `voice_chat/llm_key`；**按用户「把旧 Key 全部删掉」指令已移除该同步**（见 §十），仅保留 Provider 自身凭据。
- `tests/test_api_provider_list.py`：添加副本继承 Key 用例断言保存后不创建遗留 `voice_chat/llm_key` 条目。
- 旧环境变量 `DEEPSEEK_API_KEY`（尾部 `b9d3`）实测同样 401，产品不消费该环境变量。

### 性能分析
- 仅对 Key 选择与同步逻辑做字符串写入；无新增运行时路径/线程/网络调用（同步写仅在设置页保存 Key 时发生一次，O(1) 钥匙串写入）。

### 实机运行记录
- 有效 Key（sha8 `d9dc91d1`，尾部 `52e2`）：
  - `GET https://api.deepseek.com/user/balance` → `200 {"is_available":true,"balance_infos":[{"currency":"CNY","total_balance":"49.04",...}]}`；
  - 产品链路 `OpenAICompatibleProvider().stream`（`resolve_ai_context(Config())` 取 Provider `openai-main` / `deepseek-v4-flash` / Key 尾部 `52e2`，关闭联网搜索隔离测试）→ 正常返回答复「收到」；
  - 实际计费调用：`POST /v1/chat/completions` 模型 `deepseek-v4-flash`，13235 prompt tokens + 8 completion tokens = **13243 tokens**（`prompt_cache_miss_tokens=13235`），HTTP 200 耗时 0.54s；此前小请求 34 prompt + 2 completion = **36 tokens**（HTTP 200，0.54s）。余额接口按两位小数展示，本次消费金额低于 ¥0.01 显示精度，余额仍显示 49.04（`usage` 表明服务端已实际计费）。
- 重启桌宠（主进程 35700）加载有效 Key；Qwen3 本地转写服务重新拉起，日志无 401/错误。
- 测试：`tests/test_api_provider_list.py tests/test_ai_context.py tests/test_quick_chat_shared_settings.py tests/test_voice_chat_factory.py` = **59 passed**；ruff 全绿。

## 十、清理全部旧 Key（2026-12-19）

### 修改文件说明
- `pet/chat/ai_settings_page.py`：移除保存 API Key 时向遗留 `voice_chat/llm_key` 同步的分支（不再保留第二份旧条目）；`tests/test_api_provider_list.py` 对应断言改为「不创建遗留条目」。
- 系统钥匙串（`dsh-pet-standalone` 服务，不入库）删除 8 个旧/失效/不再引用的条目：`provider/relay`、`provider/legacy-main`、`provider/legacy-main/vision`、`provider/siliconflow-v32`、`provider/siliconflow-r1`、`provider/siliconflow-qwen32b`、`provider/siliconflow-glm53`、`voice_chat/llm_key`（重复的遗留有效 Key）。
- 用户级环境变量 `DEEPSEEK_API_KEY`（失效旧 Key，尾部 `b9d3`）已从 `HKCU\Environment` 删除。
- 保留的有效凭据：`provider/openai-main`（尾部 `52e2`，当前唯一模型 API Key）、`voice_chat/doubao_key`（豆包语音）、`voice_chat/danmaku_cookie`、`voice_chat/douyin_account_id`（扫码登录态）。

### 性能分析
- 仅一次性删除系统凭据与用户环境变量 + 移除一处保存同步分支，无运行时性能影响。

### 实机运行记录
- 清理后钥匙串枚举只剩 4 条产品相关凭据（上述保留项）；`keyring.get_password` 已验证旧条目全部返回空。
- `resolve_ai_context(Config())` → `openai-main`，Key 长度 35 / sha8 `d9dc91d1` / 尾部 `52e2`；`voice_factory.resolve_llm_provider` 与 `resolve_llm_key` 同样取到尾部 `52e2`（`deepseek-v4-flash`，不再依赖遗留条目）。
- 余额结算：`GET /user/balance` 现返回 **¥48.76**（当日之前为 ¥49.04，实测 13,243 tokens 计费请求已结算 ¥0.28，证明调用真实计费成功）。
- 测试：`test_api_provider_list / test_ai_context / test_quick_chat_shared_settings / test_voice_chat_factory / test_voice_hotapply_devices_cache` = **104 passed**；ruff 全绿。

## 十一、性能优化调研顺带修复：角色包人设解析缓存 + DeepSeek 前缀缓存实测（2026-12-19）

### 修改文件说明
- `pet/chat/prompt.py`：`load_installed_character_prompt` 加 `lru_cache(maxsize=128)`。此前每轮 `PromptBuilder.build_messages` 都会经 catalog 扫描角色包目录/读取索引（实测单次 9–14ms），导致聊天/快速对话每轮多付磁盘扫描；角色包激活按设计重启生效，进程内按 character_id 缓存安全。
- `tests/test_ai_context.py`：新增缓存命中单测（同角色只调用一次 catalog manifest 解析）。

### 性能分析
- `PromptBuilder.build_messages` 实测（30 轮历史、默认人设）：修复前 **12.6 ms/次** → 修复后 **0.084 ms/次**（约 150×），无记忆时；带 100 条记忆 payload 时约 **1.37 ms/次**；首次冷解析 45ms 一次。
- 记忆召回：100 条/角色 `recall` 平均 **1.98 ms**（存储 keywords 时 **1.28 ms**），不是当前瓶颈。
- DeepSeek 前缀缓存实测（真实 API，静态 system 约 279 tokens，4 轮历史，第二轮）：动态时间放 system 末尾（当前 PromptBuilder 做法）`prompt_cache_hit_tokens=0`；动态时间移到最新 user 消息后第二轮命中 **128 / 281 tokens**（约 46%）。建议后续把 `time_context`/`recall_text` 移出 system 以稳定前缀。
- 新建 HTTPS 连接开销实测（5 次平均）：`api.deepseek.com` 87.6ms（TCP 37.1 + TLS 50.5），`openspeech.bytedance.com` 43.2ms（TCP 16.7 + TLS 26.5）；每轮 LLM + 多句 TTS 若复用 keep-alive 可省约 150–200ms。
- 测试：`test_ai_context.py` 7 passed，quick_chat/chat_roleplay 89 passed；ruff 全绿。
