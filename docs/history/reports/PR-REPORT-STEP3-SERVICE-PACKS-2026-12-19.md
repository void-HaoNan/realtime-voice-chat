# PR 报告 — Step 3：语音服务包体系 + 首次向导语音二选一（2026-12-19）

> 基线：`master` @ `75ec248` + 同日未提交改动（Step 1 / Step 2 / 退出收口 / 显存门 / ASR 幻觉修复 / 框架接入）。
> 目标：落地 `docs/OPTIMIZATION-PLAN-2026-12-19.md` P0-6（服务包清单/管理器）与 P0-7 的语音首配与服务包 UI 部分：
> 语音首次向导二选一（填豆包语音 Key 或一键下载本地语音包，下载前必须确认）、GPU 推荐并让用户确认、
> 服务包六态卡片、环境体检汇总、服务包独立运行时启动、离线导入、打包隐藏导入与产物门禁。

## 一、修改文件说明

### 新增文件

| 文件 | 行数 | 内容与原因 |
|---|---|---|
| `realtime_voice_chat/service_pack_manifest.py` | 586 | 纯 stdlib / Qt-free：manifest 与 `packs/index.json` 解析校验（id/sha256/路径安全/schema）、版本比较、平台/Python ABI/core/GPU/内存/磁盘约束 `check_compatibility`、`archive_available`。 |
| `realtime_voice_chat/service_pack.py` | 965 | 纯 stdlib / Qt-free：`ServicePackManager` —— `consent=True` 下载闸门、`.part`+`.part.json` Range 续传与镜像回退、SHA256/大小校验、zip-slip/symlink 拒绝（16GB 上限）、staging 原子切换 + `<dir>.backup-<old>` 保留、健康检查失败自动回滚、`registry.json`（tmp+replace，Windows 锁重试）、卸载保留模型（`.models_keep/<id>` 并在重装时合并）、离线导入 `.rvcpack.zip`、状态查询永不抛。 |
| `pet/service_pack_host.py` | 420 | 无 Qt 宿主适配：索引定位（`DSH_PET_PACKS_INDEX` > 打包内 `packs/index.json` > 仓库根、mtime 缓存）、数据目录 `packs/`、后端→包 id、缓存显卡→GPU 门推荐 `recommend_voice_plan` / `local_voice_plan`（低配回退 faster-whisper + 豆包云）、已安装包目录解析 `resolve_tts_service_dir` / `resolve_asr_pack_dir`、`PackInstallJob`（后台线程 + 纯 Python 队列，worker 不碰 Qt）。 |
| `pet/service_pack_ui.py` | 768 | Qt：状态/汇总/确认说明纯函数；`PackConsentDialog`（许可+占用+路径+预检，必须勾选，预检不通过禁用确认）；`ServicePackCard`（下载并安装 / 更新 / 重新安装 / 取消下载 / 卸载保留或删除模型 / 离线导入 / 多 ASR 包切换；进度条 QTimer 100ms 取事件 + 250ms 节流）；`PackStatusSummary`（环境体检只读汇总）。 |
| `packs/index.json` | 135 | 服务包索引：`asr-qwen3`、`asr-whisper`、`tts-gpt-sovits` 三包元数据、许可、Python/core/GPU/磁盘约束；当前 `archive.published=false`（安装包待构建上传），UI 禁用一键下载、仅允许保存选择/离线导入。 |
| `scripts/build_service_packs.ps1` | 333 | 独立服务包构建脚本：校验源目录 `manifest.json`/`runtime/python.exe`/入口脚本 → 根相对路径 zip（Optimal）→ 计算大小/SHA256 → 回填 `packs/index.json` 并置 `published=true`（UTF-8 无 BOM；失败中文报错退出码 1）。 |
| `docs/SERVICE-PACKS.md` | 186 | 用户/开发指南：目录与注册表、向导与设置卡片流程、六态说明、离线导入、manifest 字段、安全事务、构建发布步骤、当前 `published=false` 现状、测试入口。 |
| `tests/test_service_pack_manifest.py` | 171 | manifest/index 校验、非法字段矩阵、兼容性检查、版本工具、仓库索引可解析。 |
| `tests/test_service_pack.py` | 403 | 本地 HTTP 镜像：consent 闸门、未发布拒绝、预检阻塞、下载+SHA256、断点续传（Range 头断言）、镜像回退、校验失败清理、取消保留续传、zip-slip、健康检查失败回滚、更新保留备份、卸载保留/删除模型与重装恢复、离线导入、损坏注册表降级。 |
| `tests/test_service_pack_host.py` | 166 | 索引加载/缓存/容错、三层 GPU 推荐与磁盘/显存文案、本地回退方案、TTS 服务目录解析、ASR 服务包布局与启动命令（包内 Python、参数占位符、cwd、PYTHONNOUSERSITE/无 PYTHONPATH）。 |
| `tests/test_service_pack_ui.py` | 340 | 状态/汇总/确认文本纯函数、确认弹窗勾选与阻塞、未发布禁用、卡片真实 HTTP 安装+卸载保留模型、取消确认不下载、离线导入成功/坏包、汇总刷新、环境体检挂载。 |
| `tests/test_onboarding_voice.py` | 396 | 向导语音页：默认选择、豆包 Key 保存（不落明文）、空 Key 提示、稍后配置、本地包未勾选不下载、勾选后作业进度/完成摘要、未发布仅保存选择、失败重试与仅保存、低配回退需豆包 Key、返回导航、关闭取消作业、说明标签固定高度。 |

### 修改文件

| 文件 | 改动 | 原因 |
|---|---|---|
| `pet/onboarding_wizard.py` | 五页流程新增「语音配置（二选一，可稍后）」页；豆包语音 Key 存 keyring `voice_chat/doubao_key`（不写 config）；本地包展示推荐方案/大小/路径/许可/GPU，勾选确认后经 `PackInstallJob` 下载并显示进度/取消/重试/仅保存选择；保存沿用 `voice_chat_asr_backend`/`voice_chat_tts_backend` 与 `onboarding_version`；`_auto_open_onboarding` 对话框关闭后调用主壳 `_apply_external_config_change`。 | 用户定稿「文字聊天只填 LLM Key；语音首次使用二选一：填豆包语音 Key 或一键下载本地语音包，下载由用户确认；新用户本地优先并按硬件推荐确认一次」。 |
| `realtime_voice_chat/asr_service.py` | `LocalAsrServiceManager` 自动发现 `<config_dir>/packs/asr-<backend>`（manifest+入口文件存在才算安装）：包内解释器 + manifest `install.args` 占位符（`{host}/{port}/{model_dir}/{device}/{language}`）；cwd 包目录；隔离 `PYTHONPATH` 并设 `PYTHONNOUSERSITE=1`；模型先按既有缓存查找，缺时回退包内 `models/`。 | 服务包独立目录 + 独立 Python 运行时，不依赖系统 Python/打包解释器。 |
| `pet/settings_model_api.py` | ASR / TTS 小节插入 `ServicePackCard`；ASR 随 `asr_backend_changed` 切到对应本地包（qwen3/whisper）。 | 设置页承载服务包下载/更新/卸载/离线导入；符合「模型 API 统一归类」信息架构。 |
| `pet/settings_environment.py` | 环境体检面板新增 `PackStatusSummary`（只读），刷新/重新检测同步更新。 | 更新页环境体检覆盖服务包安装状态。 |
| `pet/voice_setup_dialog.py` | 缺项弹窗豆包 Key / 本地 ASR / GPT-SoVITS 的 `settings_page` 由 `voice_chat` 改为 `models`（对应设置行已迁入「模型与 API」）；新增「下载本地语音包」「改用本地语音包」动作；TTS 服务目录留空时回退已安装服务包。 | 用户此前反馈缺项引导让人去设置页翻找；现在直达且有主按钮。 |
| `pet/settings_search.py` | 新增别名：语音包 / 本地语音包 / 离线导入 / 本地模型 / qwen3 / whisper / gpt-sovits / 豆包。 | 搜索命中新设置与服务包相关行。 |
| `pet/app.py`、`pet/startup_orchestrator.py`、`pet/settings_voice_chat_domain.py` | 本地 TTS 服务目录留空时回退 `resolve_tts_service_dir(config)`（已安装 `tts-gpt-sovits` 包目录）；手填目录仍优先。 | 安装服务包后无需手填目录即可启动/探测。 |
| `scripts/build_onedir.ps1`、`scripts/build_linux.sh`、`scripts/build_macos.sh` | 三端新增 4 个 `--hidden-import`（`realtime_voice_chat.service_pack_manifest`、`realtime_voice_chat.service_pack`、`pet.service_pack_host`、`pet.service_pack_ui`）与 `--add-data packs`。 | 动态/懒加载模块进包；`packs/index.json` 随包分发。 |
| `scripts/verify_bundle_runtime.py` | `BUNDLED_APP_MODULES` 新增上述 4 个模块。 | 产物侧缺包判红。 |
| `tests/test_new_modules_packaging.py`、`tests/test_verify_bundle_runtime.py` | 期望模块集合补 4 项。 | 门禁契约同步。 |
| `tests/test_onboarding_wizard.py` | 适配五页流程（保存后进入语音页再进摘要）；新增「向导结束后通知主壳应用配置」用例。 | 行为按新流程更新。 |
| `tests/test_voice_setup_dialog.py` | 豆包 Key 缺项期望 `settings_page == "models"`。 | 与设置域归属一致。 |
| `docs/FRAMEWORK-INTEGRATION-2026-12-19.md`、`docs/SETTINGS-CHANGE-GATES.md`、`docs/ONEDIR_PACKAGING.md`、`docs/OPTIMIZATION-PLAN-2026-12-19.md`、`docs/INDEX.md`、`HANDOFF-PROMPT.md` | 追加 Step 3 增补章节/第十笔设置准入/打包门禁/进度/索引/状态。 | 文档纪律与后续 agent 交接。 |

本批**不新增 config.json 配置键**：服务包安装状态存放在 `<数据目录>/packs/registry.json`；向导复用既有后端选择键与 keyring；配置 schema 快照不变。

## 二、性能分析

### 稳态开销（实测）

环境：Windows 本机，`.venv` Python 3.12.10，脚本单次运行（`status` / 缓存索引 / 推荐方案循环计时）：

| 路径 | 实测 | 说明 |
|---|---|---|
| `ServicePackManager.status("asr-qwen3")`（未安装） | **0.025 ms/次**（2000 次均值） | 读 `registry.json` + 目录探测；卡片只在 `showEvent` / 手动刷新 / 安装事件后调用 |
| `load_index("packs/index.json")`（mtime 缓存命中） | **0.104 ms/次**（2000 次均值） | 索引只在文件 mtime 变化时重新解析 |
| `recommend_voice_plan(...)`（8GB 显卡缓存） | **0.142 ms/次**（500 次均值） | 仅读配置缓存 + 纯函数 GPU 门 + 索引缓存；不拉起 nvidia-smi |
| PowerShell 脚本语法解析 | `parse-ok` | `Parser::ParseFile` 无错误 |

- **启动/常驻**：仅打开设置「模型与 API」或「更新」页时创建卡片/汇总（1 次状态读取，<0.1ms）；`service_pack_host` 被 `settings_voice_chat_domain`/`startup_orchestrator`/`voice_setup_dialog` 仅在解析 TTS 目录且用户未手填目录时懒 import 调用一次（毫秒内），无新常驻线程/timer/网络/磁盘轮询。
- **安装作业**：仅在用户勾选确认并点击下载/离线导入后创建 1 个 daemon 线程 + 100ms QTimer（GUI 取纯 Python 队列）；下载以 1 MB 块读取并发送进度事件，UI 仅每 250ms 刷新一次进度条/文案（≤4Hz，符合计划预算）；取消/关闭窗口会置取消事件，线程在下个块边界退出（保留 `.part` 供续传）。
- **下载/磁盘/内存**：`urllib` 流式写盘，SHA256 流式计算（不一次性读入内存）；解压按块 `copyfileobj`，总量上限 16GB 防护 zip 炸弹；磁盘预检需要「压缩包 + 解压体积 + 1GB 余量」，仅在预检/安装时调 `shutil.disk_usage`，无后台探测。
- **ASR 包发现**：`LocalAsrServiceManager` 构造时最多 2 次路径 stat（`manifest.json` 与入口文件）；无包时行为与改动前一致（不新增线程/网络）。
- **打包**：三端仅新增 4 条 `--hidden-import` 与 1 条 `--add-data`；`verify_bundle_runtime.py` 新增 4 次文件/模块存在性检查（构建期一次性）。

### 未实测/边界

- 真实 2–8 GB 服务包 zip 的下载/解压/校验耗时未实测（当前安装包尚未构建上传，`packs/index.json` 三包 `published=false`）；单测用本地 HTTP 镜像覆盖了 Range 续传、镜像回退、坏包/校验失败与取消路径。
- 真实 GPT-SoVITS/Qwen3-ASR 服务包端到端启动未实测（包内 `runtime/python.exe` + `server.py` 尚待随安装包提供）；ASR 管理器以假包目录单测验证了命令、cwd、环境隔离与模型发现。
- 向导在真实 8GB 显卡机器上的 GPU 推荐与确认交互需用户实机确认（自动化使用注入方案与假作业）。

## 三、实机运行记录

本机 Windows + Git Bash，解释器 `./.venv/Scripts/python.exe`，`QT_QPA_PLATFORM=offscreen`。按串行纪律执行：

1. `ruff check .` → `All checks passed!`
2. `compileall -q pet realtime_voice_chat` → 通过
3. 核心层 `pytest -q -m core` → **434 passed**（8463 deselected；含新增 `test_service_pack_manifest.py` / `test_service_pack.py` / `test_service_pack_host.py` 共 46 例）
4. 服务包新增聚焦：`tests/test_service_pack_manifest.py tests/test_service_pack.py` → **38 passed**；`tests/test_service_pack_host.py` → **8 passed**；`tests/test_service_pack_ui.py` → **11 passed**；`tests/test_onboarding_voice.py tests/test_onboarding_wizard.py` → **23 passed**
5. 相关 Qt/设置/启动/编排联合：`tests/test_voice_setup_dialog.py tests/test_settings_environment.py tests/test_settings_model_api.py tests/test_voice_chat_settings_page.py tests/test_settings_search_aliases.py tests/test_settings_stable_hints.py tests/test_settings_gpt_sovits.py tests/test_voice_startup_wiring.py tests/test_startup_orchestrator.py tests/test_service_pack_ui.py tests/test_onboarding_voice.py tests/test_onboarding_wizard.py` → **208 passed**
6. 语音工厂/回退/配置/功能门控/设置架构联合：`tests/test_voice_factory_thinking.py tests/test_voice_fallback.py tests/test_voice_fallback_dialog.py tests/test_config_schema.py tests/test_features.py tests/test_feature_modules_gating.py tests/test_settings_draft.py tests/test_settings_ia_first_cut.py tests/test_settings_page_guide.py tests/test_architecture.py` → **302 passed**
7. 打包契约：`tests/test_new_modules_packaging.py tests/test_verify_bundle_runtime.py` → **22 passed**
8. PowerShell 5.1 语法解析 `scripts/build_service_packs.ps1` → `parse-ok`；子代理在 PowerShell 5.1 用临时源目录实测过打包/索引回填/重复执行保留多镜像/错误退出码（脚本文件带 UTF-8 BOM 以兼容 PS5.1 中文解析）。
9. `tests/test_pr_report_discipline.py` → 通过（本报告与 INDEX 登记已纳入校验，见最终运行记录）。

**待用户实机确认**：首次向导语音页（豆包 Key / 本地包二选一、许可勾选、推荐确认）、设置「模型与 API」服务包卡片与确认弹窗、环境体检服务包汇总；服务包官方安装包尚未构建上传（`published=false`），发布前可先用离线导入或豆包云语音验证交互。未运行全量 pytest、时序族×3 与三端真实构建（按项目「用户实测先行、攒批门禁」流程留待发版前收口）；未提交、未推送。

## 四、已知限制与后续

- `packs/index.json` 三包 `published=false`：一键下载按钮显示「下载源尚未发布」并禁用，用户可选择本地引擎并稍后下载或走离线导入；需要产出实际服务包 zip（含 `runtime/python` + `server.py`/`api_v2.py` + `models/`）后运行 `scripts/build_service_packs.ps1` 上传 GitHub Releases 并回填索引。
- 服务包安装后需重启语音对话或重启桌宠生效（UI 已提示）；跨进程主壳不会自动拉起新装包的服务（可在「语音对话」重新开启触发，或后续 Step 4 接热重启）。
- 卸载/更新前若主进程正在使用该服务包，Windows 文件锁可能阻止替换/删除；管理器会给出可读原因，UI 提示先关闭语音对话/重启桌宠。
- 客户端对安装包签名（ed25519）字段保留未启用强校验（P1）；模型单独下载（`models[]`）与模型校验未纳入本步，先由服务包 zip 整体携带。
- AI-video 模式的其余项（`/models` 拉取模型列表、更新页应用/服务包/插件三通道、安装器 `AppPublisher`/卸载保留数据询问、便携模式环境变量）属于 Phase 4，仍待后续实施。


## 五、实机反馈修正（2026-12-19）

用户实机截图反馈：首次向导「语音配置」页的推荐说明文字被遮挡。根因：该页说明标签沿用设置页的固定 2 行高度（`lock_label_height`），真实字体下推荐文案换行为 3 行，第三行被裁切并与下一行重叠。

| 文件 | 改动 |
|---|---|
| `pet/onboarding_wizard.py` | 向导语音页的推荐/显卡/豆包提示/本地包详情标签去掉固定高度限制，保留 wordWrap 自动换行（向导是一次性模态页，优先完整可读）；不再导入 `lock_label_height`。 |
| `pet/service_pack_host.py` | 推荐方案 `summary` 不再重复拼接显卡名称（上方显卡行已单独展示），文案更短、减少换行；`elif` 分支统一按 `tier` 判断。 |
| `tests/test_onboarding_voice.py` | 原「固定高度」用例改为 `test_voice_page_labels_wrap_without_clipping`：断言说明标签 wordWrap 且不锁死最大高度、长推荐文案完整显示、切换本地包后详情含「需要下载/许可」不截断。 |

验证：`ruff check` 通过；`test_onboarding_voice.py`、`test_onboarding_wizard.py`、`test_service_pack_host.py`、`test_service_pack_ui.py`、`test_settings_model_api.py` 联合 **58 passed**。

第二轮实机截图反馈：说明文字仍被遮挡，且单选按钮图标也被裁切。根因：切换到「语音配置」页时对话框高度仍沿用欢迎页的 sizeHint，wordWrap 标签的 `heightForWidth` 未被 QDialog 计入，页面被压缩后标签、选项和按钮一起被裁切/重叠。

| 文件 | 改动 |
|---|---|
| `pet/onboarding_wizard.py` | 新增 `_fit_dialog_to_pages()`：取各页布局 `heightForWidth(内容宽度)`（无则 `sizeHint`）的**最大值**作为 `QStackedWidget` 最小高度，并同步设置对话框 `minimumHeight`/`resize` 以容纳页面 + 底部按钮；切页、显示/隐藏本地包/进度/警告、切换选项、更新摘要、`showEvent` 与宽度变化 `resizeEvent` 时统一调度适配。 |
| `pet/service_pack_host.py` | 未发布时推荐文案追加改为简短「（安装包尚未发布，稍后在设置中下载）」，避免与本地包详情重复占行。 |
| `tests/test_onboarding_voice.py` | 新增 `test_voice_page_dialog_grows_so_labels_and_radio_icons_are_not_clipped`：校验 `stack.minimumHeight`/页面高度 ≥ 布局 `heightForWidth`、详情标签高度 ≥ 自身 `heightForWidth`、三个单选按钮高度 ≥ `sizeHint`（不被压扁）。 |

验证（2026-12-19 第二轮）：`ruff check` 通过；向导/服务包宿主/UI/模型 API 联合 **59 passed**；带真实 Windows 字体（`QT_QPA_FONTDIR=C:/Windows/Fonts`）复跑 `test_onboarding_voice.py` **11 passed**，实测语音页 `page.height >= layout.heightForWidth`、详情标签 `40 == heightForWidth(40)`、单选按钮高度 19/18/19 与 `sizeHint` 一致。待用户重启桌宠后在实机向导页复验。
