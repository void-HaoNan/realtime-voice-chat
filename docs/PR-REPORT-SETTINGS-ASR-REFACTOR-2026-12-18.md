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
