# 交接入口 — realtime-voice-chat（给下一位 Agent 的唯一接管文档）

> 最后更新：2026-12-20（Step 1–4、Phase 2 记忆 P1、Phase 3 私有插件、Phase 4 更新/打包/合规均已落盘；本机已安装启用 dsh-pet-live 插件并完成真实宿主验证）。
> 分支：`master`；本批次改动在 2026-12-20 完成后已同步到工作区与线上 `origin/master`（提交 `7e494d2`）。

## 1. 项目是什么（主线，不要跑偏）

**产品是实时语音聊天引擎，桌宠是默认输出适配器。** 核心链路：
麦克风 → 能量端点 → 流式 ASR（豆包云 / 本地 Qwen3-ASR / faster-whisper）→ LLM（共用聊天 Provider 与人设）→ 分句 → 流式 TTS（豆包云 / 本地 GPT-SoVITS）→ 播放 → barge-in 打断 → 弹幕仲裁 → 多轮上下文/记忆。

- 核心包 `realtime_voice_chat/`：**仅 stdlib + 惰性 `aiohttp`，Qt-free，不 import `pet.*`**。
- 桌宠适配器 `pet/`：PySide6 设置体系、启动编排、菜单/气泡/Overlay/角色包/更新器等。
- **主线方向（`docs/OPTIMIZATION-PLAN-2026-12-19.md` 为唯一实施方向）**：轻量化、可打包；核心 onedir 自带运行时，语音 ML（torch / faster-whisper / GPT-SoVITS）走**独立服务包**外部下载/离线导入；小白只需配置 LLM API Key，语音首配二选一（豆包语音 Key 或本地语音包）；直播能力独立成私有插件仓 `dsh-pet-live`（公开仓 MIT 不含直播；7 天全功能试用 + 一次性买断含全部更新，网站/微信/QQ/GitHub Releases 最低成本分发，桌宠与插件需同步兼容）；
- 版本唯一来源 `pet/__init__.py`（v0.1.0）；数据目录 `APP_DIR_NAME = "dsh-pet-standalone"`（历史名，不得改）。

## 2. 当前进度（截至 2026-12-20）

### 已完成并落盘（均在未提交工作区）

- **基础重构/清理/修复批次**（原始报告归档在 `docs/history/reports/`）：设置页重构（模型与 API 集中、无重复入口/扫码登录唯一）、全仓安全清理、Legacy TTS 彻底退役、集群审计缺陷修复、退出收口、显存门误报修复、ASR「嗯。」幻觉过滤（Qwen 按音频时长限制 max_new_tokens + 低信息量过滤）、Qwen3-ASR 第二本地引擎 + whisper CUDA 回退修复、统一 AI 上下文（`pet/chat/ai_context.py` 共用 API/人设/记忆）。
- **Step 1**（`PR-REPORT-2026-12-19.md`）：首次使用向导（LLM Key/服务商模板/可跳过/设置可重开）、设置草稿未保存标记、密钥三态/清除、独立「记忆」域、更新页本机环境体检、GPT-SoVITS 设置清晰化。
- **Step 2**：延迟瀑布 JSONL（`realtime_voice_chat/trace.py`，含 usage/cached_tokens）、前缀缓存布局（静态 system，时间/记忆/召回移至最新 user 尾部）、HTTP keep-alive 连接池与预热（`pet/chat/http_pool.py`）、GPU 空闲显存门（`gpu_gate.py`，8GB 容差 256MiB）、ASR 快赢参数、barge-in 暂停 60ms/确认 200ms/假打断恢复 + `waveOutPause/Restart/GetPosition`、投机 TTS 首句预取、GPU/本地服务失败回退弹窗与下次启动重试本地（`pet/voice_fallback*.py`）。
- **Step 3**：语音服务包体系（`realtime_voice_chat/service_pack_manifest.py`、`service_pack.py`；确认闸门/续传/SHA256/zip-slip 防护/staging 原子切换与回滚/卸载保留模型/离线导入）、`pet/service_pack_host.py`、`pet/service_pack_ui.py`、`packs/index.json`（三包 `asr-qwen3`/`asr-whisper`/`tts-gpt-sovits`，当前 `published=false`）、`scripts/build_service_packs.ps1`；首次向导第 3 页「语音配置（二选一，可稍后）」+ GPU 推荐确认 + 许可勾选；设置「模型与 API」ASR/TTS 服务包卡片、环境体检服务包汇总、缺项弹窗指向 `models` 页、搜索别名；ASR 管理器自动发现 `<数据目录>/packs/asr-<backend>` 用包内 Python 启动、TTS 服务目录留空回退已安装 `tts-gpt-sovits` 包目录；三端 hidden-import + `--add-data packs` + `verify_bundle_runtime.py` 门禁。
- **Phase 2 记忆 P1（已完成并删除旧实现兼容）**：`pet/memory/{models,schema,store,migrate,text,retrieval,embedding,policy,extract,consolidate,service,sinks,scheduler,voice_adapter}.py` + `__init__.py`（SQLite WAL 单文件 + 版本化 schema/FTS5 回退 BM25 + 真实 bge-small-zh int8 ONNX 向量/RRF + trust/来源隔离/写回循环防护 + 提取/单飞整理）；真实模型资源 `resources/memory_models/`（约 23.2MB，SHA256 manifest）已入三端 `--add-data` 与 `verify_bundle_runtime` 模型门禁；配置键 `memory_semantic_enabled` / `chat_memory_external_write` / `voice_chat_memory_enabled` + 记忆域 7 行 + 搜索别名；`ChatMemory` 彻底 SQLite 化（旧 JSON 运行时/兼容分支与 `_legacy_*` 转换删除，仅保留旧 `memory.json` 一次性迁移 `.migrated`），`memory_recall.py` 为 `pet.memory.text/retrieval` 薄 re-export，`memory_extract.py` 复用 `pet.memory.extract`，`prompt.py` 用新 retrieval 注入；文件解读/弹幕/识屏/主动识屏经 `pet/memory/sinks.py` 写入（旧 `ProactiveMemory` JSON 实现、`pet/proactive/memory.py`、`pet/narrow_lock_retry.py` 已删除）；语音经 `realtime_voice_chat/service.py` 可选 `memory_provider` + `voice_adapter`；sleep-time 调度 `pet/memory/scheduler.py` 已接 `pet/app.py`（空闲 10 分钟/每日单飞整理、退出 flush+checkpoint）；记忆管理对话框支持搜索/导出/导入/归档恢复/彻底删除；`scripts/run_memory_eval.py` 默认真实 `MemoryService` 后端，100 例端到端阈值通过（真实模型：Recall@5/知识更新/时间题 1.0、安全零泄漏/注入零改变、迁移零重复、BM25 回退、1k 真实混合检索 p95 45.67ms < 50ms）。

- **Phase 3 私有直播插件 `dsh-pet-live`（已完成）**：公开核心 `pet/{plugin_api,plugin_host,plugin_license}.py`（manifest/兼容/完整性/未启用不 import/手动启用/能力门控/keyring 命名空间/许可试用与买断元数据）；`realtime_voice_chat/{arbiter,service}.py` 通用 `TurnArbiter`/`submit_external(TurnProposal)`，删除公开仓全部弹幕源码/登录/设置 UI/旧测试；`pet/app.py` 接入 PluginHost 生命周期与外部回合转发，设置窗动态追加插件设置域；私有仓 `D:\Users\21903\Documents\dsh-pet-live`（manifest/LICENSE/sources/policy/orchestrator/settings/license/dashboard/build_plugin_package.py）含 P1–P4 策略、去重/限流/批窗/有界队列/TTL/注入隔离/指标与 7 天试用/买断。
- **Phase 4 更新/打包/合规（已完成）**：Provider `/models` 拉取与模型选择对话框（草稿不落盘/Key 脱敏）；三通道更新 `UpdateManager`（应用 stable/每次运行检查一次/自动更新默认关/保留上一版与失败恢复；服务包原子更新；插件仅已装启用/可选签名）+ 更新页三通道 UI + `update_auto_update`/`update_channel` 配置键 + app 启动检查/自动更新/恢复接线；Inno Setup `AppPublisher`/许可页/`--stop`/`--uninstall-data` 保留数据询问；`verify_bundle_runtime` 禁 ML 门禁（退出码 4/6/7）、`audit_dist.py`/`release_gate.py`；`PRIVACY.md`/`TRADEMARK.md`/`THIRD_PARTY_BUNDLE.md`；`requirements-voice-packs.txt` 依赖拆分。
- **本机插件安装与真实验证（2026-12-20）**：私有插件 `dsh-pet-live` 1.0.0 已构建并安装到 `%LOCALAPPDATA%\dsh-pet-standalone\plugins\dsh-pet-live\1.0.0\`；`%APPDATA%\dsh-pet-standalone\plugins.json` 已启用 `dsh-pet-live` + `live_danmaku`；旧 `voice_chat_danmaku_*` 配置已迁入 `plugin-data\dsh-pet-live\settings.json`；真实 `PluginHost` 加载 running（settings_domains/startup_steps/source/policy 注册成功），真实设置窗侧栏出现「直播弹幕」并可渲染「开始 7 天免费试用/保存直播设置」；插件许可当前 `not_started`，需重启桌宠后在设置里点开始试用。应用已修复：已启用插件注册设置域时设置页走进程内方式（带 PluginHost），避免独立设置进程重复起插件源。
- **实机反馈修复（2026-12-19 晚）**：
  - 语音实现方向调整（用户定稿）：对外只发布核心桌宠安装包；ASR/TTS 语音组件全部外部下载安装，向导第 3 页一键从 hf-mirror 下载 Whisper/Qwen3 模型与 GPT-SoVITS 整合包（`pet/voice_components.py`，进度/取消/续传/大小校验/磁盘预检/解压原子安装；Qwen 运行时缺失时自动回退 Whisper）；三端已登记 `--hidden-import pet.voice_components`。
  - 设置页「菜单编排」残留已退役动作（`music_*` 9 项、`balance`、`network_info`）全部清除：`pet/menu_layout.py` 新增 `prune_menu_nodes`，`pet/config.py` 载入旧布局时剔除并收整空子菜单/重复分隔线，`pet/settings_menu_layout_editor.py` 以已注册动作兜底过滤；新回归 2 例红→绿；相关族 78 passed / 4 例为既有「记忆」域侧栏断言未同步（与本修复无关）；按用户要求暂不跑全量门禁。
  - 首次向导语音页说明被遮挡 → 去掉固定高度，改用 `_fit_dialog_to_pages()` 按全页 `heightForWidth` 撑高对话框，说明与单选按钮不再裁切。
  - 设置项「· 已修改 / 改回默认」与右侧控件对齐 → `SettingRow` 非纵向布局改为左列标题+说明、右侧控件槽按标题行中心定位，所有可重置行中心偏差 ≤1px、修改态行高变化 0；
  - 模型与 API「参考音频」标题换行被遮挡 → `_update_title_row_height` 计入 `RetainSizeWhenHidden` 的隐藏附件占宽，802 宽标题行 24→28px；新增本地 TTS 行专项审计（900/820/802/720/640 宽）红→绿；
  - 整个设置页说明文字/标题被裁剪 → `SettingRow` 标题给满宽度并在换行时同步加高标题行；说明标签 `lock_label_height` 改为「保底最少行数 + 放开最大高度 + 按 `QFontMetrics.boundingRect` 自动长高」；新增全域审计测试 `tests/test_settings_text_no_clipping.py`（900/820/720/640 宽遍历全部域与页内标签，含修改态）。
- **文档合并**：活跃文档精简到少量入口（见 §5）；历史/研究/旧计划/旧 PR 报告归档到 `docs/history/archive/` 与 `docs/history/reports/`；原 `SERVICE-PACKS/ONLINE-UPDATE/AGENT-RELEASE-HANDOFF/PACK-PUBLISHING/ASSET-PIPELINE` 合并进 `docs/ONEDIR_PACKAGING.md`；`FRAMEWORK-INTEGRATION` 合并进 `docs/SETTINGS-CHANGE-GATES.md`；`DEV-HANDOVER.md` 精简；各批次 PR 报告合并为 `docs/PR-REPORT-2026-12-19.md`。

### 当前验证状态（2026-12-20 最终合并，详见 `docs/PR-REPORT-2026-12-19.md`）

- `ruff check` 全仓 Python 通过；`scripts/verify_bundle_runtime.py --environment` / `audit_dist.py --environment` / `release_gate.py --environment` 全部退出码 0（含真实 `resources/memory_models` SHA256 校验）。
- Phase 2 记忆 P1：记忆/主动识屏/文件/语音/打包/架构联合 **649 passed**；删旧模块后回归 **481 passed**；真实 `MemoryService` 100 例端到端（真实模型）通过，1k 真实混合检索 p95 **45.67ms < 50ms**；`scripts/run_memory_eval.py` 默认真实后端。
- Phase 3/4：Phase 3/4 最终合并回归 **663 passed, 1 skipped**（122s）；私有插件仓 `dsh-pet-live` 测试 **66 passed**；插件宿主/应用集成 **142 passed**；打包/合规/验证门禁批次 **154 passed, 68 skipped**；插件真实安装验证：`PluginHost` 加载 `running`、设置页出现「直播弹幕」。
- 依赖拆分：`requirements.txt` 核心运行时 + `requirements-voice-packs.txt`（faster-whisper/qwen-asr/torch，不随核心分发）；`tests/test_runtime_dependencies.py` 通过。
- 文档：`AGENTS.md`、`README.md`、`docs/INDEX.md`、`docs/ONEDIR_PACKAGING.md`、`docs/OPTIMIZATION-PLAN-2026-12-19.md`、`HANDOFF-PROMPT.md`、`docs/PR-REPORT-2026-12-19.md`、`PRIVACY.md`、`TRADEMARK.md`、`THIRD_PARTY_BUNDLE.md` 已同步。
- **未运行**：全量 pytest（~20min 分片）、时序族×3、三端真实 PyInstaller/Inno 构建安装卸载冒烟（本机无 ISCC）、真实 B站/抖音房间 30 分钟插件联调、真实 provider usage 抓包。
- **待用户实机复验**：重启旧桌宠（旧 `pythonw -m pet` 进程）加载插件化新代码 → 设置「直播弹幕」点击「开始 7 天免费试用」→ 确认平台/房间并保存；重启后可检查首次向导/设置页说明不裁切与更新页三通道。

## 3. 下一步（按优先级，一步一步来）

1. **用户实机确认**：重启桌宠加载插件化代码，打开「设置 → 直播弹幕」开始 7 天试用/确认平台房间，验证弹幕外部回合与麦克风优先；确认后收口门禁。
2. **收口门禁**：全量 pytest 分片（`scripts/ci_shards.py`）、时序族×3、三端真实 PyInstaller 构建 + `verify_bundle_runtime.py --app-dir` / `audit_dist.py` / `release_gate.py`、Inno 安装/卸载冒烟；门禁串行执行。
3. **发布前剩余**：服务包 zip 构建上传与国内镜像（`packs/index.json` 当前 `published=false`）；私有插件生产签名公钥、购买链接/联系方式、真房 30 分钟联调；三端构建产物校验。
4. **保持同步**：公开核心与私有 `dsh-pet-live` 插件版本兼容矩阵（manifest `core_requires`）；文档/证据每次改动回写本文件与 `docs/PR-REPORT-*.md`。

## 4. 结构性约束与当前坑位（接手必读）

- **核心红线**：`realtime_voice_chat/` 仅 stdlib（+惰性 aiohttp），不 import PySide6 / `pet.*`；`pet/features.py` 零 Qt。
- **行为不变量**：麦克风绝对优先、麦打断弹幕、相关性筛选+限流、barge-in 阈值/时序、多轮上下文只记「说出口」文本、主音量只改 PCM、外部服务只当客户端不杀、密钥只进 keyring（不改 `APP_DIR_NAME`）。
- **设置/说明文字策略（最新）**：**不要为了防抖锁死最大高度**；`SettingRow` 标题换行时同步加高标题行，说明标签用 `lock_label_height` 自动长高；首次向导用 `_fit_dialog_to_pages` 撑高窗口。新增设置/模块按 `docs/SETTINGS-CHANGE-GATES.md` 清单同步 config schema/features/联动/测试/打包/文档。
- **语音服务包**：当前 `packs/index.json` 三包 `published=false`（UI 按钮禁用为「下载源尚未发布」，只允许保存选择/离线导入）；`registry.json` 在 `<数据目录>/packs/`，不进 `config.json`；安装/卸载需停自有服务（不碰外部进程）；Windows 文件锁会阻止替换/删除，需先关语音对话/重启桌宠。
- **测试环境**：Windows Git Bash，解释器 `./.venv/Scripts/python.exe`（Python 3.12.10，PySide6/torch 2.7+cu128/faster-whisper/qwen_asr 已装；`silero_vad` 未装）；统一 `QT_QPA_PLATFORM=offscreen`。全量单进程可能触发既有 Qt 析构堆腐蚀崩溃，按约定分片或隔离重跑。
- **已知遗留**：全量门禁/时序族×3/构建未收口；真实声卡 barge-in 与真实 provider usage 需实机确认；`tests/test_desktop_pet_features.py::test_modern_settings_panel_uses_sidebar_and_includes_ai_settings` 曾因离屏无字体行高 <29 失败（环境性）；`scripts/build_service_packs.ps1` 已通过 PowerShell 5.1 语法解析。
- **不要**：擅自 commit/push；杀用户手动启动的外部服务；把密钥写进 config/日志；把 `frameseq` 等派生产物入库；未经确认重跑/并发门禁。

## 5. 活跃文档（其余都在 `docs/history/`）

- 工程指南/红线：[`AGENTS.md`](AGENTS.md)
- 优化主线与决策：[`docs/OPTIMIZATION-PLAN-2026-12-19.md`](docs/OPTIMIZATION-PLAN-2026-12-19.md)
- 设置准入 / 新模块接入 / 当前设置边界：[`docs/SETTINGS-CHANGE-GATES.md`](docs/SETTINGS-CHANGE-GATES.md)
- 打包 / 服务包 / 更新 / 发布与商业化：[`docs/ONEDIR_PACKAGING.md`](docs/ONEDIR_PACKAGING.md)
- 开发与交付证据流程：[`docs/DEV-HANDOVER.md`](docs/DEV-HANDOVER.md)、[`docs/PR-REPORT-TEMPLATE.md`](docs/PR-REPORT-TEMPLATE.md)
- 本轮合并交付证据：[`docs/PR-REPORT-2026-12-19.md`](docs/PR-REPORT-2026-12-19.md)
- 文档索引：[`docs/INDEX.md`](docs/INDEX.md)；本机语音指南：[`LOCAL-ASR-安装指引.md`](LOCAL-ASR-安装指引.md)、[`GPT-SOVITS-安装指引.md`](GPT-SOVITS-安装指引.md)
- 领域词表：[`CONTEXT.md`](CONTEXT.md)；功能说明：[`README.md`](README.md)
- 历史与归档：`docs/history/README.md`（旧报告 `docs/history/reports/`、旧文档 `docs/history/archive/`）

## 6. 接手检查清单

1. 读本文 → `AGENTS.md` → `docs/OPTIMIZATION-PLAN-2026-12-19.md` → `docs/ONEDIR_PACKAGING.md` / `docs/SETTINGS-CHANGE-GATES.md`。
2. `git status --short` 确认未提交改动（保留用户改动）；`git diff --stat` 了解范围。
3. 先看用户最新反馈再改代码；改动前先更新文档，改完回写本文件的「当前进度」与相关文档，并按 `docs/DEV-HANDOVER.md` 写三证据报告（修改文件说明 / 性能分析 / 实机运行记录）。
4. 聚焦测试先红→绿，再请用户实机确认，最后攒批跑门禁；不擅自提交/推送。
