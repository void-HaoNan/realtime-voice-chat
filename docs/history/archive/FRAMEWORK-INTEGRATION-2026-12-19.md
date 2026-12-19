# 新增设置与功能模块接入总纲（2026-12-19）

> **基线**：`master` @ `75ec248` + 同日未提交改动（设置重构 / 旧 TTS 退役 / Step 1 / Step 2 / 退出收口 / 显存门 / ASR 幻觉修复）。
> **用途**：把本轮新增的全部设置与功能模块正式写入后续框架：设置归属、配置 schema、功能模块注册、跨模块联动、运行期热生效、打包与产物门禁、后续拆分边界。
> **相关真相源**：`CONTEXT.md`、`pet/config.py`、`pet/features.py`、`docs/SETTINGS-CHANGE-GATES.md`、`docs/OPTIMIZATION-PLAN-2026-12-19.md`、`docs/ONEDIR_PACKAGING.md`、`docs/AGENT-RELEASE-HANDOFF.md`、`HANDOFF-PROMPT.md`。

## 一、新增设置清单（全部已入 schema）

### 1.1 持久配置键（`pet/config.py` 默认值 / reload 白名单 / `_normalize_pet_settings` / `set()` 归一）

| 配置键 | 默认 | 归属 | 作用域 | 消费方 | 迁移/失败策略 |
|---|---|---|---|---|---|
| `onboarding_version` | `0` | 核心全局（非某个 FeatureSpec） | 主 `config.json` 全局 | `pet/onboarding_wizard.py`、`pet/app.py`（真实入口调度）、`pet/update_settings.py`（重开向导） | 0=未看过；>=1=完成/跳过。脏值归一 0，不阻断 Config 构造；清空值重新触发向导 |
| `voice_chat_local_retry_asr` | `""` | `voice_chat` 模块 | 主 `config.json` 全局 | `pet/voice_fallback.py`（切云写 pending、启动恢复）、`pet/app.py` | `""/whisper/qwen3`，非法归一 `""`；纯内部状态，不进设置页 UI |
| `voice_chat_local_retry_tts` | `""` | `voice_chat` 模块 | 主 `config.json` 全局 | 同上 | `""/gpt_sovits`，非法归一 `""`；纯内部状态，不进设置页 UI |

### 1.2 既有配置键的重新归属/登记（无新键）

| 配置键 | 新归属/变化 | 说明 |
|---|---|---|
| `chat_memory_enabled` / `chat_memory_auto_extract` / `chat_memory_extract_interval` | 仍属 `chat` 模块；已在 `pet/features.py` 的 `chat.config_keys` 补登记；设置页迁入独立「记忆」侧栏域 | 行仍由 `_AiSettingsPage` 构造，`pet/settings_memory_domain.py` 只认领并装配；`include_ai=False` 时该域隐藏；保存仍走 `ai_page.save()` |
| `voice_chat_local_retry_*` | 已登记到 `pet/features.py` 的 `voice_chat.config_keys` | 与 `Config._initial_data()` 中所有 `voice_chat_*` 双向一致性由 `tests/test_features.py` 守卫 |
| 旧 `voice_chime_*` 合成配置 | 仅保留 `doubao` / `gpt_sovits` 新后端；旧 `edge/mimo/sapi` 值读取期归一 `doubao`，旧平铺键退役 | 与旧 TTS 栈退役批次一致；报时/节日/抽签复用「模型与 API → 语音合成」 |

### 1.3 新增/重排的设置页界面（UI-only 行与面板）

| 入口 | 类型 | 归属域 | 联动 |
|---|---|---|---|
| 首次使用向导 | 独立 QDialog；`onboarding_version==0` 首次真实启动自动弹出；可在「更新」页重开 | 核心（不占侧栏域） | 选择服务商模板 → 填 LLM API Key/模型/地址 → 测试连接（草稿临时请求）→ 写 keyring + `chat.providers` + `onboarding_version`；失败可「重试/稍后配置/仍然保存」；Key 不落明文 |
| 未保存修改指示 | `pet/settings_draft.py` 挂在 `ModernSettingsDialog` 侧栏保存按钮 | 设置宿主 | 固定按钮文案 `保存并退出`，用属性描边 + tooltip 表达 dirty；关闭窗/保存后重置基线；不写 config |
| 本机环境体检 | `pet/settings_environment.py` 的 `EnvironmentCheckPanel` | 「更新」域 | 只读：显卡缓存 / 本地 ASR、TTS 状态条 / 磁盘可用空间；「重新检测」后台线程探测，不写配置不联网 |
| 独立「记忆」域 | `pet/settings_memory_domain.py` | 新侧栏域「记忆」 | 认领 `chat_memory_enabled` / `chat_memory_auto_extract` / `chat_memory_extract_interval` / `chat_memory_manage`；管理弹窗仍走既有记忆管理 |
| 密钥三态/清除 | 模型与 API 页 / 视觉 Key 行 | 「模型与 API」 | 已保存/未配置/仅内存等状态；清除写 keyring 删除并同步配置；清除按钮固定布局 |
| GPT-SoVITS 参考音频/文本/权重 | 语音对话域 | `voice_chat` | 权重路径仅记录（服务端配置），参考音频/文本为本地 GPT-SoVITS 必填；`voice_factory` 构建前校验 |
| 语音对话回退弹窗 | `pet/voice_fallback_dialog.py`（modeless） | 运行时弹窗，不占设置域 | 「切到豆包云 / 重试本地 / 稍后再说」；切云写 pending 键下次启动重试；重试本地本轮 ack 防抖 |

## 二、新增功能模块与职责边界

| 模块 | 类型 | 归属 | 主要职责 | 关键依赖/联动 | 测试/打包 |
|---|---|---|---|---|---|
| `pet/onboarding_wizard.py` | 核心向导 | 核心 | 首次启动 4 步向导、服务商模板、测试连接、完成摘要；可跳过/重开 | `pet.chat.models`（函数内懒 import，兼容 no-chat）、keyring、Config、`onboarding_version` | `tests/test_onboarding_wizard.py`；三端 hidden-import |
| `pet/settings_draft.py` | 设置基础设施 | 设置宿主 | SettingRow 控件基线快照、dirty 检测、侧栏按钮指示 | `ModernSettingsDialog`；不写配置 | `tests/test_settings_draft.py`；三端 hidden-import |
| `pet/settings_environment.py` | 设置面板 | 设置宿主（更新页） | 显卡/本地服务/磁盘只读体检；异步探测 | `hwprobe.probe_gpu`、`LocalAsrStatusBanner`、`ServiceStatusBanner`、`shutil.disk_usage` | `tests/test_settings_environment.py`；三端 hidden-import |
| `pet/settings_memory_domain.py` | 设置域 | 设置宿主 | 「记忆」独立侧栏域的装配与说明；无 AI 构建返回 None | `_AiSettingsPage` 行认领、`settings_widgets.SettingsSection` | `tests/test_settings_memory_domain`（并入设置族）；三端 hidden-import |
| `pet/voice_fallback.py` | 纯逻辑 | `voice_chat` | GPU 门/本地服务失败候选收集、切云配置更新、启动 pending 恢复；running 时抑制门禁误报 | `realtime_voice_chat.gpu_gate`、`pet/config.py` 两 pending 键 | `tests/test_voice_fallback.py`；三端 hidden-import |
| `pet/voice_fallback_dialog.py` | Qt 弹窗 | `voice_chat` | modeless 回退选择框，回调 None 安全 | 宿主 AppShell 持有/复用/退出关闭 | `tests/test_voice_fallback_dialog.py`；三端 hidden-import |
| `pet/chat/ai_context.py` | 核心 AI 上下文 | `chat` | 统一解析 active provider / 共享 Key / 有效人设 / 角色扮演参数 / 指纹 | 聊天窗、快速对话、文件解读、看看屏幕/截图、主动识屏、语音 factory、agent_link、window/overlay | `tests/test_ai_context.py`；chat 变体静态 import（no-chat 被排除） |
| `pet/chat/http_pool.py` | 核心网络基础设施 | `chat` | stdlib keep-alive 连接池、响应包装、有界空闲连接 | `pet/chat/providers.py`（代理/重定向/测试 monkeypatch 回退原 `_urlopen`） | `tests/test_chat_http_pool.py`；chat 变体静态 import |
| `realtime_voice_chat/trace.py` | 核心遥测 | 核心语音 | JSONL 延迟瀑布/回合轨迹/token usage；默认与 `voice-chat-context.json` 同目录 | `VoiceChatService` 埋点、`ChatService.usage` 信号、`format_trace_summary` | `tests/test_voice_chat_trace.py`；核心包静态 import |
| `realtime_voice_chat/gpu_gate.py` | 核心纯逻辑 | 核心语音 | 8GB/6GB/4GB 显存档位矩阵、256 MiB 总显存容差、显式选择保留、实测值文案 | `hwprobe.probe_gpu_memory`、`pet/voice_factory.configured_gpu_gate`、回退弹窗 | `tests/test_gpu_gate.py`；三端 hidden-import |
| `realtime_voice_chat/qwen3_asr_worker.py` | 本地服务 worker | 核心语音 | Qwen3-ASR HTTP 工作进程（8002）、CUDA/CPU 回退、按时长限制 max_new_tokens | `--local-asr-service --engine qwen3`、`LocalAsrServiceManager`、客户 `LocalWhisperAsr` | `tests/test_qwen3_asr_worker.py`；三端 hidden-import（已有） |
| `realtime_voice_chat/asr_filter.py` | 核心纯逻辑 | 核心语音 | 丢弃纯标点/短语音纯语气词转写；`peak_frame_rms` | `realtime_voice_chat/asr.py` 在 `on_final` 前调用 | `tests/test_asr_filter.py`；三端 hidden-import |
| `pet/clip_interval.py` | 纯逻辑合并 | 核心共享 | 片段间隔/裁剪辅助（消除重复实现） | 原调用点改委托 | 对应测试；随包代码 |
| `pet/narrow_lock_retry.py` | 纯逻辑合并 | 核心共享 | 窄锁冲突退避重试公共实现 | proactive/chat memory 共用 | 对应测试；随包代码 |

### 2.1 已改造的既有模块（本轮能力落点，不新增 FeatureSpec）

- `realtime_voice_chat/endpoint.py`：起始阈值 2× 结束阈值（默认 300→600）、`min_speech_ms`（服务层 200ms，两帧 100ms）、迟滞续说。
- `realtime_voice_chat/service.py`：前缀/trace usage、投机 TTS 首句门控前预取、短 `join_timeout` 退出快停、barge-in 暂停/确认/恢复。
- `realtime_voice_chat/player.py` / `winmm.py` / `barge_in.py`：`waveOutPause/Restart/GetPosition`、假打断恢复、候选 60ms/确认 200ms/尾 guard 300ms。
- `realtime_voice_chat/asr_service.py` / `asr_worker.py` / `tts_service.py`：本地 ASR（whisper/qwen3）与 GPT-SoVITS 生命周期、状态文件、六态展示（未安装/未启动/启动中/就绪/失败/探测失败）、外部服务不接管不杀。
- `realtime_voice_chat/hwprobe.py`：`nvidia-smi` 空闲显存解析 + 8s TTL 缓存；WMI 仅名称/总量兜底。
- `pet/voice_factory.py`：统一 LLM provider（复用 active provider Key/thinking）、Doubao Key 按实际云端后端要求、HTTP 预热、GPU 门、本地 GPT-SoVITS/豆包云切换。
- `pet/app.py`：启动编排器（voice/keys/asr/tts/danmaku/gpu，90s 超时）、启动/失败检查弹窗、运行期引擎热切换气泡、回退弹窗、退出收口分步耗时与本地服务优先停止。
- `pet/chat/providers.py` / `service.py`：usage/cached_tokens 归一、`stream_options.include_usage` 仅官方主机、keep-alive 池回退策略、`usage` 信号。
- 旧 TTS 栈退役：`pet/tts/{edge,mimo,sapi}.py`、`pet/tts_diagnostics.py` 等删除；构建脚本去 `--collect-all edge_tts`；核心/语音报时统一豆包/GPT-SoVITS。

## 三、跨模块联动矩阵

| 触发 | 路径 | 下游影响 |
|---|---|---|
| 首次启动 `onboarding_version==0` | `pet/app.py main()` → `schedule_onboarding_on_startup` → `OnboardingWizard` | 写 keyring + active provider 配置 + `onboarding_version=1`；完成后聊天/快速对话/文件解读/语音对话共用同一 Key |
| 设置页保存（独立设置进程） | config 落盘 → 主进程 config watcher → `_apply_external_config_change` | 触发 `_sync_voice_chat_service`；签名（含 provider/persona 指纹）变化重建语音服务；语音报时/节日/待办/主题/气泡等按各自同步入口热生效 |
| 模型与 API / 人设修改 | `pet/chat/ai_context.py` | 聊天窗（modern/legacy）、快速对话、文件解读、看看屏幕/截图识屏、主动识屏、语音对话 LLM 全部复用 active provider + 共享 Key + 有效人设；语音 `_danmaku_config_signature` 含 provider/persona 指纹 |
| 快速对话 | `QuickChatBubble._send` 前 `refresh_shared_settings` | 重读 API/人设/场景卡/气泡样式/记忆开关；与完整聊天窗共用角色记忆文件 |
| 记忆设置 | 独立「记忆」域 → `_AiSettingsPage.save()` | `chat_memory_enabled` 控制注入与记录；`chat_memory_auto_extract`/`extract_interval` 控制档 B 后台提炼 |
| 语音启用 | `feature_activation(voice_chat)` ∧ `voice_chat_enabled` | 要求 `chat`；`_sync_voice_chat_service` 构建 `VoiceChatService`；本地 TTS/ASR 先拉起；启动编排器显示右下角逐项进度气泡 |
| GPU 门/本地失败 | 启动本地服务前评估一次 → `pet/voice_fallback.py` | 显存不足/服务 failed/not_installed/model_missing/probe_failed/stopped → 回退弹窗；切云写 `doubao_cloud` + pending 键；下次启动恢复本地再试；running 服务不被门禁误报 |
| 语音输入运行期 | MicSource(100ms 帧/400ms 预录) → `EndpointDetector`（起始 600/结束 300、200ms 最短语音）→ ASR（Qwen3/whisper 本地 HTTP 或豆包云）→ `asr_filter` → LLM（ChatService）→ 分句 → TTS（首句缓存/投机首句预取/HTTP keep-alive）→ `StreamPlayer`（barge-in 暂停/确认/恢复） | trace 记录 speech_start→…→turn_done 与 usage；气泡逐句刷新（未上屏降级系统通知原地更新）；仅播出文本写 `voice-chat-context.json`（12 轮/2000 字） |
| 语音退出 | `aboutToQuit` → `_on_about_to_quit` | `VoiceChatService.stop(join_timeout=0.8)` → 报时/节日/编排器/弹窗 → 本地 TTS/ASR 先停 → 记忆 flush/窗口/写盘/共享子系统；逐步异常隔离与慢步骤日志 |
| 更新页 | `update_settings.UpdatePage` | 环境体检只读；重开首次向导；更新检查/下载受自动更新开关控制（默认关闭，每次启动检查一次为后续策略） |
| 私有限播插件（后续） | `dsh-pet-live` 私有仓增量插件包 | 公开仓保持 MIT；插件 license 字段预留不强校验；直播功能手动启用、普通弹幕默认朗读；核心/插件同步更新与兼容策略见 `docs/AGENT-RELEASE-HANDOFF.md` |

## 四、功能模块激活与配置注册规则

- **不新增独立 FeatureSpec 的模块**：本轮新增的向导、草稿指示、环境体检、独立记忆域、语音回退、AI 上下文、HTTP 连接池、trace、GPU 门、ASR 过滤/Qwen worker 都是**核心/设置宿主/已有 `chat`/`voice_chat` 能力的子能力或基础设施**，不是可停用的产品功能模块；不增加功能页卡片，避免把核心支撑能力做成可关闭开关。
- **`voice_chat` 模块**：`requires=("chat",)`；`config_keys` 与 `Config._initial_data()` 中全部 `voice_chat_*` 双向一致（含新增两个 pending 键）。
- **`chat` 模块**：`config_keys` 已补登记 `chat_memory_enabled` / `chat_memory_auto_extract` / `chat_memory_extract_interval`；记忆设置独立域只是 UI 归属变化，模块归属仍是 `chat`。
- **`onboarding_version`**：核心全局键，归 Config 默认值/reload 白名单，不挂到某个可停用模块（模块全关也需记住向导已看过）。
- **三端同构**：本轮设置与模块无平台专属分支；平台差异仍在既有构建脚本/渲染拓扑/平台适配层。

## 五、打包与产物校验（已补齐）

### 5.1 打包结构

- 变体：`webm-chat`（默认）/ `webm` / `gif-chat` / `gif`；Windows onedir 优先（Inno Setup 安装包 + 绿色 zip）；核心包自带 Python/PySide6/Qt/aiohttp/keyring 等运行时。
- **新增外部服务/模型不随核心包**：GPT-SoVITS 安装目录、Qwen3/whisper 模型目录、douyinLive 外部服务、bit CLI 均为外部依赖/服务包边界；后续服务包下载/安装/更新按 `docs/OPTIMIZATION-PLAN-2026-12-19.md` §3 独立目录 + manifest，下载需用户确认；本轮不改变现有查找/启动/不接管外部服务规则。
- 数据目录名保持 `APP_DIR_NAME = dsh-pet-standalone` 兼容历史配置/会话/语音缓存/自启项；不改名。
- 新增模块均未引入新的第三方 Python 运行时依赖：`asr_filter`、`http_pool`、`trace`、`gpu_gate`、`voice_fallback` 等为 stdlib/已有 Qt/PySide6。

### 5.2 新增功能模块的显式进包与门禁

三个构建脚本（`scripts/build_onedir.ps1`、`scripts/build_linux.sh`、`scripts/build_macos.sh`）已显式 `--hidden-import`：

```text
realtime_voice_chat.gpu_gate
realtime_voice_chat.asr_filter
pet.onboarding_wizard
pet.voice_fallback
pet.voice_fallback_dialog
pet.settings_environment
pet.settings_draft
pet.settings_memory_domain
```

`scripts/verify_bundle_runtime.py` 同步新增：

- `BUNDLED_APP_MODULES`：上述 8 个公共模块，所有变体产物侧必须存在；
- `CHAT_APP_MODULES = ("pet.chat.ai_context", "pet.chat.http_pool")`：仅当产物含 `pet.chat` 时要求（no-chat 变体整体排除 `pet.chat`，不误判）。
- 原 `MINIMUM_MODULES`（keyring/aiohttp/certifi）与 Windows `win32ctypes.pywin32.win32cred` 规则不变。
- 契约测试：`tests/test_new_modules_packaging.py` 钉住三端脚本 hidden-import 与门禁模块清单；`tests/test_verify_bundle_runtime.py` 覆盖新模块缺失判红与 chat 条件要求。

### 5.3 文档与后续拆分边界

- 公开仓：MIT；不含私有直播插件代码（`dsh-pet-live` 独立私有仓/增量插件包），license 字段预留、暂不启用强校验；直播功能手动启用、普通弹幕默认朗读、7 天全功能试用后关闭付费功能、一次性买断含版本更新的策略写入 `docs/AGENT-RELEASE-HANDOFF.md` 与 `docs/OPTIMIZATION-PLAN-2026-12-19.md`，暂不落地售卖服务。
- 桌宠核心与插件必须同步更新：后续服务包/插件包 manifest 需声明核心最低版本、Python/显存约束、SHA256 与更新顺序；当前阶段只在文档与配置边界预留，不改动生产代码。

## 六、后续新增设置/模块的强制清单

1. **配置键**：`pet/config.py` 四处同步（`_initial_data` / reload 白名单 / `set()` 归一或 `_normalize_pet_settings` / 必要的 `_NULL_ACCEPTING_KEYS`），并更新 `tests/test_config_schema.py` 两份快照。
2. **功能归属**：在 `pet/features.py` 登记所属模块 `config_keys`（若为可停用模块）；核心全局键在本文档注明「不挂 FeatureSpec」。
3. **设置准入**：在 `docs/SETTINGS-CHANGE-GATES.md` 追加变更记录（setting_id / domain / 默认 / 迁移 / 恢复 / 平台 / 测试）；给出设置行时说明 domain/group、搜索别名、依赖显隐、保存策略。
4. **联动**：在本文档 §三矩阵补行；说明配置保存后的热生效路径（`_apply_external_config_change` / 签名重建 / 各服务同步），以及是否影响 `_danmaku_config_signature`/快速对话/记忆注入。
5. **测试**：至少覆盖默认值、往返、脏值归一、设置页读写/显隐/搜索、功能门控、跨模块联动；涉及 Qt/时序遵守 AGENTS 的事件同步纪律。
6. **打包**：如模块为懒加载/动态入口，三端脚本加 `--hidden-import`，并加入 `verify_bundle_runtime.py` 的 `BUNDLED_APP_MODULES`（或 CHAT_APP_MODULES）和 `tests/test_new_modules_packaging.py`。
7. **文档**：新文档在 `docs/INDEX.md` 登记；更新 `HANDOFF-PROMPT.md` 当前进度；交付写三证据报告。

## 七、Step 3 增补（2026-12-19）：语音服务包 + 首次向导语音二选一

### 7.1 新增配置键：无

本批**不新增任何 `config.json` 键**，沿用既有键与凭据条目：

| 数据 | 位置 | 说明 |
|---|---|---|
| ASR / TTS 后端选择 | `config.json` 的 `voice_chat_asr_backend` / `voice_chat_tts_backend` | 默认仍 `doubao_cloud`；向导语音页与设置页只写这两个既有键 |
| 向导完成标记 | `config.json` 的 `onboarding_version` | 语音页保存/跳过同样置 1 |
| 豆包云语音 Key | keyring `voice_chat/doubao_key`（经 `pet/tts_secrets`） | 向导/设置页写入；不进 config、不进日志 |
| 服务包安装状态 | `<数据目录>/packs/registry.json` | **数据文件，不是配置键**；不参与配置默认值 / 重置 / 设置快照 |

数据目录布局（`<数据目录>` = `Config.dir`，即 `dsh-pet-standalone` 数据目录）：

| 路径 | 用途 |
|---|---|
| `<数据目录>/packs/registry.json` | 已安装包记录（pack_id / version / dir / state / entry / args / backup / error 等）；tmp + `os.replace` 原子写，Windows 文件锁短暂重试 |
| `<数据目录>/packs/<install_folder>/` | 服务包安装目录（`asr-qwen3` / `asr-whisper` / `tts-gpt-sovits`），自带 `runtime/python(.exe)` 与 `models/` |
| `<数据目录>/packs/.downloads/` | 下载暂存：`<archive>.part` + `.part.json`；断网/取消保留供 Range 续传，校验失败丢弃 |
| `<数据目录>/packs/.staging/<id>-<version>-<nonce>/` | 解压暂存；校验通过后与安装目录原子切换 |
| `<数据目录>/packs/.models_keep/<id>/models/` | 卸载时选择「保留模型并卸载」的模型暂存，重装时自动合并回 `models/` |
| `<数据目录>/packs/<dir>.backup-<old_version>/` | 更新前的旧版本备份，失败/健康检查不通过时回滚 |

### 7.2 新增模块职责表

| 模块 | 类型 | 归属 | 主要职责 | 关键依赖/联动 | 测试/打包 |
|---|---|---|---|---|---|
| `realtime_voice_chat/service_pack_manifest.py` | 核心纯逻辑（stdlib、Qt-free） | 核心语音 | manifest / index 解析与校验（schema=1、id/kind/version/archive/license/install/models/requires）；版本比较、平台标签、Python ABI；`check_compatibility` 检查平台 / Python min-max / ABI / core min-max / GPU 厂商与总/空闲显存 / RAM / 磁盘；`archive_available`（published + urls + sha256 + size） | `packs/index.json`、`ServicePackManager`、`pet/service_pack_host.py`；不联网、不读写磁盘 | `tests/test_service_pack_manifest.py`；三端 hidden-import |
| `realtime_voice_chat/service_pack.py` | 核心服务（stdlib：urllib/zipfile/hashlib/shutil） | 核心语音 | `ServicePackManager`：consent 闸门（在线下载未确认抛 `consent_required`；未发布抛 `not_published`）；预检阻断；Range 续传下载（206/416、多镜像回退）；大小 + SHA256 校验；zip-slip/symlink/16GB 总量上限解压；staging 原子切换 + `.backup-<old_version>` 备份回滚 + 健康检查失败回滚；卸载保留/删除模型；离线导入 `.rvcpack.zip`（读包内 manifest，不联网）；`status()` 永不抛、损坏 registry 按未安装降级 | `service_pack_manifest.py`；被 `pet/service_pack_host.py`、向导、设置卡片调用 | `tests/test_service_pack.py`；三端 hidden-import |
| `pet/service_pack_host.py` | 桌宠宿主适配（不导入 Qt） | 核心共享 | 定位 `<数据目录>/packs` 与 `packs/index.json`（`DSH_PET_PACKS_INDEX` 环境变量 > `<_MEIPASS>/packs/index.json` > exe 同目录 `packs/` > 仓库根 `packs/`）；索引 mtime 缓存、缺失/损坏降级空元组；后端名→包 id 映射；按 `voice_chat_hw_*` 缓存显卡 + `gpu_gate` 生成推荐方案（`recommend_voice_plan` / `local_voice_plan`，含大小/路径/许可/磁盘检查）；`resolve_tts_service_dir`（手填目录优先，留空回退已安装 `tts-gpt-sovits` 包目录）、`resolve_asr_pack_dir`；`PackInstallJob`（daemon 线程 + 纯 Python 事件队列，GUI 用 QTimer 取事件） | `gpu_gate`、`service_pack.py`；被 `pet/settings_model_api.py`、`pet/service_pack_ui.py`、`pet/onboarding_wizard.py`、`pet/voice_setup_dialog.py`、`pet/app.py`、`pet/startup_orchestrator.py`、`pet/settings_voice_chat_domain.py` 调用 | `tests/test_service_pack_host.py`；三端 hidden-import |
| `pet/service_pack_ui.py` | Qt 设置面板/卡片 | 设置宿主（模型与 API / 更新页） | `ServicePackCard`（状态文案、多 ASR 包切换、确认弹窗、进度/取消/重试、更新/重新安装、卸载保留或删除模型、离线导入）；`PackConsentDialog`（必须勾选确认；预检不通过时禁用勾选与确认按钮）；`PackStatusSummary`（环境体检只读汇总）；纯文案函数 `install_state_text` / `consent_summary` / `format_packs_summary` / `format_mb`；后台作业 100ms QTimer 轮询，worker 线程不碰 Qt | `service_pack_host`、`realtime_voice_chat.service_pack.PackError`、`settings_widgets.lock_label_height` | `tests/test_service_pack_ui.py`；三端 hidden-import |

### 7.3 新增 UI-only 面板/行

| 入口 | 类型 | 归属域 | 联动 / 行为 |
|---|---|---|---|
| 首次向导第 3 页「语音配置（二选一，可稍后）」 | 向导页（`OnboardingWizard.stack` 第 3 页，共 5 页） | 核心向导（不占侧栏域） | 三选一单选：豆包 Key / 本地语音包 + 许可确认勾选 / 稍后配置；按 `recommend_voice_plan` / `local_voice_plan` 显示显卡与推荐方案、包大小/安装路径/许可；未发布包禁用勾选并只保存本地引擎选择；已发布且勾选确认后依次安装 `packs`，显示进度、取消、失败「重试下载 / 仅保存选择，稍后下载」；保存时写 `voice_chat_asr_backend` / `voice_chat_tts_backend`（+ 可选 keyring 豆包 Key）与 `onboarding_version=1` |
| 「模型与 API」ASR/TTS 小节内嵌服务包卡片 | UI-only `ServicePackCard`（非 `SettingRow`，不进搜索索引行表） | `models`（「语音识别」「语音合成」小节） | 安装 / 更新 / 重新安装 / 取消下载 / 卸载（保留模型或彻底删除）/ 离线导入 `.rvcpack.zip`；ASR 卡片多包可切换（qwen3 / whisper）并随 ASR 后端选择同步；未发布包禁用一键下载（「下载源尚未发布」） |
| 确认弹窗 `PackConsentDialog` | 模态 QDialog | 服务包安装流程 | 展示大小 / 解压占用 / 安装位置 / 许可协议 / 磁盘可用 / Python 与 GPU 要求；**必须勾选**确认才启用「确认下载并安装 / 确认离线导入」；环境预检不通过时禁用勾选与确认并列出问题 |
| 「更新」页环境体检服务包汇总 | 只读 `PackStatusSummary` | 「更新」域 | 已安装 / 未安装 / 安装异常三类汇总，不写配置、不联网；`recheck`/`refresh_cached` 时刷新 |
| `voice_setup_dialog` 缺项动作 | 缺项卡片动作（非设置行） | `models` | 豆包 Key 与本地 ASR/TTS 缺项统一指向 `models` 页面，动作新增/改为「去「模型与 API」填写」「下载本地语音包」「改用本地语音包」 |

### 7.4 跨模块联动矩阵新增行

| 触发 | 路径 | 下游影响 |
|---|---|---|
| 首次向导语音页保存 | `OnboardingWizard._save_voice_and_finish` → 写既有 `voice_chat_asr_backend` / `voice_chat_tts_backend` + 可选 keyring `voice_chat/doubao_key` + `onboarding_version=1` | `onboarding_wizard._auto_open_onboarding` 在弹窗结束后调用主壳 `shell._apply_external_config_change()`，与设置页保存走同一入口（同步语音后端/启动编排/热键等） |
| ASR 服务包已安装 | `LocalAsrServiceManager._discover_pack_dir` 自动发现 `<config_dir>/packs/asr-<backend>`（包内 `manifest.json` + 入口文件存在才算有效） | dependency 视为已安装（包自带独立运行时，不看当前解释器模块）；启动命令使用包内 Python 入口并替换 `install.args` 的 `{host}/{port}/{model_dir}/{device}/{language}`；cwd 设为包目录；环境变量移除 `PYTHONPATH` 并设 `PYTHONNOUSERSITE=1`；模型先按既有缓存/配置查找，再查包内 `models/` |
| TTS 服务包已安装 | `pet.service_pack_host.resolve_tts_service_dir(config)` 被 `pet/app.py`、`pet/startup_orchestrator.py`、`pet/voice_setup_dialog.py`、`settings_voice_chat_domain.ServiceStatusBanner` 采用 | 用户手填 `voice_chat_tts_service_dir` 优先；留空时回退到已安装的 `tts-gpt-sovits` 服务包目录，状态条/启动编排/缺项弹窗与主壳一致 |
| 语音缺项提示 | `pet/voice_setup_dialog.py::collect_voice_setup_issues` | 豆包 Key 与本地 ASR/TTS 缺项 `settings_page` 统一为 `models`（行都在「模型与 API」域）；新增「下载本地语音包 / 改用本地语音包」动作；本地 TTS 目录解析走 `resolve_tts_service_dir` |
| 设置搜索 | `pet/settings_search.py` 口语别名表 | 新增「语音包 / 本地语音包 / 离线导入 / 本地模型」→ ASR+TTS 后端行；「qwen3 / whisper」→ ASR 后端行；「gpt-sovits」→ TTS 后端行；「豆包」→ 豆包 Key + ASR/TTS 后端行；只追加候选，既有首条命中不变 |
| 服务包状态查询 | `ServicePackManager.status()` | 永不抛异常：安装瞬态优先，其次 `registry.json` + 实际目录；损坏 registry 按未安装降级；索引缺失/损坏时 `load_index` 返回空元组，向导/设置按「无可用包」降级，不影响文字聊天与启动 |

### 7.5 打包与产物校验

- 三端构建脚本（`scripts/build_onedir.ps1`、`scripts/build_linux.sh`、`scripts/build_macos.sh`）各新增 4 个 `--hidden-import`：`realtime_voice_chat.service_pack_manifest`、`realtime_voice_chat.service_pack`、`pet.service_pack_host`、`pet.service_pack_ui`；并新增 `--add-data` 把 `packs` 目录打进核心包（Windows `packs;packs`，Unix `packs:packs`），使 `packs/index.json` 可被 `pet/service_pack_host.default_index_path` 从 `<_MEIPASS>/packs/index.json` 或 exe 同目录 `packs/` 找到。
- `scripts/verify_bundle_runtime.py` 的 `BUNDLED_APP_MODULES` 同步增补同样 4 个模块（共 12 个），产物侧缺失即退出码 4；`tests/test_new_modules_packaging.py` 断言三端脚本与门禁清单一致。
- 独立服务包由 `scripts/build_service_packs.ps1` 构建 zip 并回填 `packs/index.json` 的 `archive.size / sha256 / urls / published=true`；服务包 zip **不进核心 onedir**，由用户确认后下载到 `<数据目录>/packs/<install_folder>` 或离线导入。**现状如实**：当前 `packs/index.json` 三包（`asr-qwen3`、`asr-whisper`、`tts-gpt-sovits`）均 `published=false`（安装包尚未构建上传），发布前 UI 禁用一键下载，只允许向导保存选择或离线导入。
- 三端无新增第三方运行时依赖（服务包管理器为 stdlib；服务包自带独立 Python 运行时）。

### 7.6 后续强制清单增补

1. **服务包 / 数据目录相关新增**必须同步 `tests/test_service_pack_manifest.py`、`tests/test_service_pack.py`、`tests/test_service_pack_host.py`、`tests/test_service_pack_ui.py`、`tests/test_onboarding_voice.py`，以及三端打包脚本、`verify_bundle_runtime.py` 产物门禁与 `tests/test_new_modules_packaging.py`。
2. **不要新增 `config.json` 键来存安装状态**：服务包状态一律写 `<数据目录>/packs/registry.json`（数据文件），配置层只保留既有后端选择键与 keyring 凭据。
3. 新增服务包条目时同步 `packs/index.json`（manifest 字段、许可、`requires` 约束、`install.args` 占位符）与服务包构建/回填脚本；未发布前保持 `published=false`，由 UI 禁用下载。
