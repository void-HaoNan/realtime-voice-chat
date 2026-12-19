# 设置变更准入与准出标准（精简现行版）

> **基线**：2026-12-19（设置体系重构 + Step 1–3 首次向导/语音服务包 + 说明文字「不裁切」口径修正）。
> **定位**：本文件是新增/调整设置、配置键与功能模块的**现行唯一门禁**，合并原 `SETTINGS-CHANGE-GATES.md`
> （168KB 历史流水账）与 `docs/FRAMEWORK-INTEGRATION-2026-12-19.md` 的现行有效规则。
> **完整历史**（只追溯先例时读，不作现状）：
> `docs/history/archive/SETTINGS-CHANGE-GATES-full-2026-12-19.md`、
> `docs/history/archive/FRAMEWORK-INTEGRATION-2026-12-19.md`。
> **相关**：`AGENTS.md`、`pet/config.py`、`pet/features.py`、`docs/ONEDIR_PACKAGING.md`、
> `docs/ONEDIR_PACKAGING.md`、`docs/DEV-HANDOVER.md`。

## 一、准入：什么时候值得进入设置页

候选设置必须同时满足：① 它是**偏好**（持续采用的行为，不是一次性命令/状态/诊断）；
② 低频且跨任务（高频操作留在右键菜单或现场）；③ 有可靠默认值，未配置也能安全运行；
④ 归属唯一 `domain_id/group_id`，其他入口只给搜索别名或深链、不复制开关；⑤ 值得用户决策；
⑥ 契约完整（支持能力、平台差异、依赖、保存时机、迁移、恢复）。

默认不准入：一次性命令（「播放一次」「检查更新」）、可稳定推断的实现参数、调试开关、
系统已统一管理的 DPI/字体/辅助功能、无默认值与失败恢复的实验参数。确需暴露的专家参数
进 `advanced` 披露层；实验功能默认关闭并写明生命周期与移除条件。

**准入记录**至少声明：`setting_id`、`domain_id/group_id`、`title/description/search_aliases`、
`default`、`capability_requirement/platform_availability`、`disclosure_level`（primary|advanced）、
`dependency`、`preview_target`、`commit_policy`（immediate|on_finish|confirm）、`migration`、`recovery`。
新增一级能力域须证明：代表长期独立用户目标、预计至少两个稳定设置组、放入现有域会显著降低可发现性。

## 二、改任何设置 / 配置键前必做（强制清单）

1. **`pet/config.py` 四处同步**：`_initial_data()` 默认值 / `Config.reload()` 白名单 / `set()` 归一
   或 `_normalize_pet_settings()` / 必要时 `_NULL_ACCEPTING_KEYS`（null 语义等于回默认的键）。
   同步更新 `tests/test_config_schema.py` 的 `DEFAULTS_SNAPSHOT`、`RELOAD_WHITELIST_SNAPSHOT`、
   `SPECIAL_CASED_KEYS` 快照；脏值一律归一不阻断 `Config` 构造。
2. **`pet/features.py` 模块登记**：可停用模块的配置键登记到对应 `FeatureSpec.config_keys`
   （`voice_chat` 的 `config_keys` 与 `_initial_data()` 中全部 `voice_chat_*` 双向一致，含两个
   pending 键；`chat.config_keys` 已补登记 `chat_memory_*`），`tests/test_features.py` 守卫。
   核心全局键（如 `onboarding_version`）不挂 FeatureSpec，在本文件注明「核心全局」。
3. **跨模块联动 / 热生效**：说明保存后的生效路径——设置页保存 → 主进程 config watcher →
   `_apply_external_config_change()` 扇出；模型 API / 人设变化进入 `_danmaku_config_signature()`
   签名（Provider/端点/模型/Key 哈希/思考/联网 + 人设指纹），签名变化重建 `VoiceChatService`；
   语音报时/节日/待办/主题/气泡走各自同步入口；快速对话发送前重读共享设置；记忆开关控制注入与提炼。
   不新增独立 FeatureSpec 的核心支撑能力（向导、草稿指示、环境体检、记忆域、回退、AI 上下文、
   HTTP 池、trace、GPU 门、ASR 过滤）不增加功能页卡片。
4. **测试**：覆盖默认值、持久化 round trip、脏值归一、迁移、设置页读写/显隐/依赖/搜索别名、
   功能门控、跨模块联动与恢复路径；Qt/时序测试遵守事件同步纪律（Event/Condition + 宽预算）。
5. **打包**：新增懒加载/动态入口模块同步三端构建脚本（`scripts/build_onedir.ps1`、
   `scripts/build_linux.sh`、`scripts/build_macos.sh`）的 `--hidden-import`；同步
   `scripts/verify_bundle_runtime.py` 的 `BUNDLED_APP_MODULES`（当前 12 个公共模块）或
   `CHAT_APP_MODULES`（`pet.chat.ai_context`、`pet.chat.http_pool`，仅产物含 `pet.chat` 时要求，
   no-chat 变体豁免）；同步 `tests/test_new_modules_packaging.py` 与 `tests/test_verify_bundle_runtime.py`。
   服务包相关另需 `packs` 目录 `--add-data` 进核心包；服务包 zip 不进核心 onedir。
6. **文档与三证据报告**：按 `docs/INDEX.md` 规则登记；更新 `HANDOFF-PROMPT.md` 当前进度；
   交付写三证据报告（修改文件说明 / 性能分析 / 实机运行记录，模板 `docs/PR-REPORT-TEMPLATE.md`）。

## 三、侧栏域与职责边界

一级域顺序（`pet/settings_widgets.py::SETTINGS_DOMAIN_NAV`，13 个）：
常规 / 桌宠 / 互动 / 菜单 / 功能 / **AI 与对话** / **模型与 API** / **记忆** / 自动化与联动 /
**语音**（含语音报时）/ **语音对话** / 文件识别 / **更新**。

| 域 / 入口 | 职责与边界 | 明确不放入 |
|---|---|---|
| **模型与 API** | 对话模型（`provider_list/provider_name/api_url/model/api_key/connection_test`）、深度思考与联网（`thinking_mode/reasoning_effort/web_search_*`）、视觉能力（`vision_*`，仅 vision 激活时）、生成参数（高级）、语音识别（`voice_chat_asr_*` + 本地状态条 + `ServicePackCard`）、语音合成（`voice_chat_tts_*` + `voice_chat_hw_recommend` + `voice_chat_doubao_api_key` + 本地状态条 + `ServicePackCard`）；装配在 `pet/settings_model_api.py` | **API/模型配置唯一集中入口**；其他页面只给「去配置」深链或状态条，不复制 Provider/Key/人设开关。密钥行支持已保存/未配置/仅内存三态与清除（写 keyring） |
| **AI 与对话** | 人设 `system_prompt`、场景扮演、系统通知、助手回复朗读、对话窗口外观、记忆入口已迁出 | 不再承载模型 API/密钥（托盘与聊天窗「AI 设置」跳「模型与 API」）；经典 `ChatSettingsDialog` 不再作为 UI 入口 |
| **记忆** | 独立侧栏域（`pet/settings_memory_domain.py` 只认领并装配）：`chat_memory_enabled`、`chat_memory_auto_extract`、`chat_memory_extract_interval`、`chat_memory_manage`；行仍由 `_AiSettingsPage` 构造，保存走 `ai_page.save()`；`include_ai=False` 时整域隐藏 | 模块归属仍是 `chat`；不是新功能模块 |
| **语音对话** | 只留行为行：开关/打断/气泡/主音量/清空上下文/设备/直播弹幕/断句/高级弹幕路径 + GPT-SoVITS 参考音频/文本/权重（权重仅记录） + 本地服务状态条 | 不重复人设提示词、模型 API Key、TTS 引擎/密钥；合成引擎去「模型与 API → 语音合成」 |
| **语音报时**（「语音」域内） | 报时行为：启用/频率/自定义时间点/失败回退/音量/气泡/台词/试听/自定义台词 + 「合成引擎 → 去配置」入口 | 不再保留独立 TTS 引擎/密钥/后端字段 UI；统一走豆包 / GPT-SoVITS |
| **直播弹幕插件** | 「语音对话」域内「直播弹幕」区按平台驱动分离：先选平台，只展开当前平台的一个账号区与安装区；B站扫码登录经外部 `bit` CLI（cookie 入 keyring，无手动粘贴 Cookie 入口），抖音经外部 douyinLive 服务；私有限播插件 `dsh-pet-live` 为后续独立私有仓增量插件包（公开仓保持 MIT，license 字段预留，直播功能手动启用） | 不在公开仓放私有插件代码；不接管/不杀外部服务 |
| **更新** | 更新检查/下载（自动更新默认关闭）、重开首次向导（清空 `onboarding_version` 等价语义）、本机环境体检 `EnvironmentCheckPanel`（显卡缓存 / 本地 ASR·TTS 状态条 / 磁盘空间 / `PackStatusSummary` 只读汇总；后台线程探测，不写配置不联网） | 体检面板不承担安装/卸载动作（安装在各服务包卡片） |

## 四、本轮新增 / 调整设置汇总（2026-12-18 ~ 12-19）

### 4.1 配置键（全部已入 schema）

| 配置键 | 默认 | 归属 / 作用域 | 说明 |
|---|---|---|---|
| `onboarding_version` | `0` | 核心全局，不挂 FeatureSpec；主 `config.json` | 0=未看过；>=1=完成/跳过。脏值归一 0；首次真实启动弹向导，可在「更新」页重开；清空值重新触发 |
| `voice_chat_local_retry_asr` | `""` | `voice_chat.config_keys`；主 `config.json` | `""/whisper/qwen3`，非法归一 `""`；**内部 pending 状态**，不进设置页 UI；切云时写、下次启动恢复本地再试 |
| `voice_chat_local_retry_tts` | `""` | 同上 | `""/gpt_sovits`，非法归一 `""`；纯内部状态 |
| `chat_memory_enabled` / `chat_memory_auto_extract` / `chat_memory_extract_interval` | 既有 | `chat.config_keys`（本轮补登记） | 仅 UI 迁入独立「记忆」域；开关控制注入与记录，后两键控制后台提炼 |
| `voice_chat_asr_backend` / `voice_chat_tts_backend` | 沿用（默认 `doubao_cloud`） | `voice_chat` | 首次向导语音页与设置页只写这两个既有键（`whisper`/`qwen3`/`gpt_sovits`）；不新增后端键 |
| `voice_chime_tts_backend` | `doubao` | 语音报时 | 旧 `edge/mimo/sapi` 读取期归一 `doubao`；旧平铺键退役 |
| `voice_chat_asr_service_dir` / `voice_chat_asr_autostart` / `voice_chat_asr_model_dir` / `voice_chat_asr_device` | `""` / `True` / `""` / `auto` | `voice_chat` | 本地转写服务配置，枚举外归一默认 |

### 4.2 非配置数据与凭据

- **服务包安装状态**：存 `<数据目录>/packs/registry.json`（**数据文件，不是配置键**；不参与配置默认值 /
  重置 / 设置快照）。安装目录 `<数据目录>/packs/<install_folder>/`，暂存 `.downloads/`、`.staging/`、
  `.models_keep/`、`<dir>.backup-<old_version>/`；索引 `packs/index.json`（当前三包 `published=false`，
  发布前 UI 禁用一键下载，只允许保存选择 / 离线导入 `.rvcpack.zip`）。细节见 `docs/ONEDIR_PACKAGING.md`。
- **Keyring**：豆包云语音 Key `voice_chat/doubao_key`（经 `pet/tts_secrets`，向导/设置页写入）；
  各 LLM Provider 自身凭据条目（「添加副本」继承源 Provider Key 并写入新条目）；语音遗留
  `voice_chat/llm_key` 仅兼容回退。**永不进 `config.json`、永不进日志**。
- **缺项引导**：`pet/voice_setup_dialog.py::collect_voice_setup_issues` 中豆包 Key 与本地 ASR/TTS
  缺项 `settings_page` 统一为 `models`，动作「去「模型与 API」填写」「下载本地语音包」「改用本地语音包」；
  本地 TTS 目录走 `resolve_tts_service_dir`（手填优先，留空回退已安装服务包）。

### 4.3 新增 UI-only 面板 / 交互（不新增 config 键）

首次使用向导（`pet/onboarding_wizard.py`，5 页，第 3 页语音二选一：豆包 Key / 本地语音包+许可确认 /
稍后配置；结束调用 `shell._apply_external_config_change()`）；未保存修改指示（`pet/settings_draft.py`，
按钮固定文案「保存并退出」，属性描边 + tooltip 表达 dirty）；本机环境体检（`pet/settings_environment.py`）；
独立「记忆」域；密钥三态/清除；GPT-SoVITS 参考音频/文本/权重；语音回退弹窗
（`pet/voice_fallback_dialog.py`：切豆包云 / 重试本地 / 稍后再说）；服务包卡片 `ServicePackCard`
与确认弹窗 `PackConsentDialog`（必须勾选确认；预检不通过禁用勾选与确认）；搜索口语别名（语音包/本地语音包/
离线导入/本地模型/qwen3/whisper/gpt-sovits/豆包，只追加候选不改首命中）。

## 五、本轮新增模块职责与跨模块联动（浓缩）

| 模块 | 归属 | 职责 / 关键联动 |
|---|---|---|
| `pet/onboarding_wizard.py` | 核心向导 | 首次启动向导、服务商模板、测试连接、语音二选一、完成摘要；懒 import `pet.chat.models`（兼容 no-chat） |
| `pet/settings_draft.py` | 设置宿主 | SettingRow 基线快照、dirty 检测、侧栏按钮指示；不写配置 |
| `pet/settings_environment.py` | 设置宿主（更新页） | 显卡/本地服务/磁盘只读体检 + `PackStatusSummary`；异步探测 |
| `pet/settings_memory_domain.py` | 设置宿主 | 「记忆」独立侧栏域装配；无 AI 返回 None |
| `pet/voice_fallback.py` / `pet/voice_fallback_dialog.py` | `voice_chat` | GPU 门/本地服务失败候选、切云写 pending、启动恢复；modeless 回退弹窗 |
| `pet/chat/ai_context.py` | `chat` | 统一解析 active provider / 共享 Key / 有效人设 / 角色扮演参数 / 指纹，全功能共用 |
| `pet/chat/http_pool.py` | `chat` | stdlib keep-alive 连接池，providers 代理/重定向回退 |
| `realtime_voice_chat/trace.py` / `gpu_gate.py` / `asr_filter.py` / `qwen3_asr_worker.py` | 核心语音 | JSONL 延迟瀑布与 usage；显存档位矩阵与容差；低信息量转写过滤；Qwen3-ASR worker |
| `realtime_voice_chat/service_pack_manifest.py` | 核心语音 | manifest/index 解析校验、版本/平台/ABI/显存兼容性检查；不联网不读写磁盘 |
| `realtime_voice_chat/service_pack.py` | 核心语音 | `ServicePackManager`：consent 闸门、Range 续传、SHA256、zip-slip 防护、原子安装/备份回滚、卸载保留模型、离线导入；`status()` 永不抛 |
| `pet/service_pack_host.py` | 核心共享 | `<数据目录>/packs` 与索引定位、推荐方案、`resolve_tts_service_dir`、ASR 包发现辅助、后台安装作业 |
| `pet/service_pack_ui.py` | 设置宿主 | 服务包卡片/确认弹窗/状态汇总；worker 线程不碰 Qt，100ms QTimer 取事件 |

联动要点：① 首次向导完成 → 写 keyring + provider + `onboarding_version=1` → `_apply_external_config_change()`；
② 设置页保存（独立进程）→ config watcher → `_apply_external_config_change()` → 签名变化重建语音服务，
其余按同步入口热生效；③ 模型 API/人设 → `ai_context` 被聊天窗/快速对话/文件解读/看屏/识屏/语音共用，
语音签名含 Provider/人设指纹；④ 快速对话发送前重读共享设置与角色记忆；⑤ 语音启用要求 `chat`，
GPU 门/本地失败 → 回退弹窗 → 切云写 pending → 下次启动重试本地；⑥ ASR 服务包已安装时
`LocalAsrServiceManager._discover_pack_dir` 自动发现 `<config_dir>/packs/asr-<backend>`，用包内独立
Python 启动（移除 `PYTHONPATH`、`PYTHONNOUSERSITE=1`）；TTS 走 `resolve_tts_service_dir`；
⑦ 退出走 `_on_about_to_quit`：`stop(join_timeout=0.8)` → 本地 TTS/ASR 先停 → 记忆 flush/写盘。

## 六、布局口径（2026-12-19 实机反馈：**不裁切**）

此前「说明文字固定高度」策略已**废止**，现行口径：

- `SettingRow` 标题保持单行，窄窗由 responsive 自动堆叠（标题行固定 24px 只容标题行控件）；
  说明文字用 `lock_label_height(hint_label, lines=1)` 自动按换行长高。
- `pet/settings_widgets.py::lock_label_height` 现在**保底最少行数**（稳定下限，短文案不跳），
  但**放开最大高度**（`setMaximumHeight(16777215)`），文本/宽度变化时按
  `QFontMetrics.boundingRect` / `heightForWidth` 自动长高；不得再为防抖重新锁死最大高度。
- 首次向导语音页与对话框按整页 `heightForWidth` 自动长高，标签与单选按钮不被压扁。
- 验收：`compact/standard/wide` 与窄宽度（900/820/720/640）下标题/说明/重置按钮无裁切；
  系统字体、放大字体、长文案、High DPI 下按字体度量增高或换行。

## 七、迁移 / 恢复 / 降级原则

- **脏值与旧值**：所有新键在配置清洗中回默认，不阻断 `Config` 构造；旧值可解释迁移
  （`edge/mimo/sapi → doubao`；旧平铺报时键退役；遗留 `voice_chat/llm_key` 兼容回退）。
- **配置重置/回滚**：单项重置与全局 reset 走同一条保存/清理规则；失败有默认值、回滚或安全入口，
  不会让用户无法重开设置或退出应用。
- **服务包**：`status()` 永不抛；损坏 `registry.json` 按未安装降级；索引缺失/损坏按「无可用包」
  降级，不影响文字聊天与启动；安装失败/健康检查失败回滚 `.backup-<old_version>`；卸载可保留模型
  （`.models_keep`）重装自动合并；下载断网保留 `.part` 供 Range 续传，校验失败丢弃；在线下载必须
  consent 确认，未发布返回 `not_published`。
- **能力差异**：永久不支持的能力不创建控件；暂不可用的能力保留控件并解释原因；三端共享 setting ID、
  默认值、依赖与保存语义；交付说明区分「真实平台已验证」与「模型/CI 已覆盖」。
- **外部服务**：已运行的 GPT-SoVITS / douyinLive 只作客户端目标，不接管、不杀（除非本进程启动）；
  `bit` CLI 只引用，不捆绑不登录。

## 八、主要测试入口

| 测试文件 | 覆盖 |
|---|---|
| `tests/test_config_schema.py` / `tests/test_features.py` | 配置三处登记快照；`config_keys` 与 schema 双向一致 |
| `tests/test_new_modules_packaging.py` / `tests/test_verify_bundle_runtime.py` | 三端 hidden-import 与产物门禁清单一致；缺失判红与 chat 条件要求 |
| `tests/test_settings_text_no_clipping.py` | 900/820/720/640 宽度下全部设置页标题/说明/标签不裁切 |
| `tests/test_settings_stable_hints.py` | `lock_label_height` 不锁最大高度、保底最少行、随换行长高；重置按钮不裁切 |
| `tests/test_onboarding_voice.py` / `tests/test_onboarding_wizard.py` | 向导语音二选一、保存不落明文、未发布仅存选择、失败重试、页面/对话框自动长高 |
| `tests/test_service_pack_manifest.py` / `tests/test_service_pack.py` / `tests/test_service_pack_host.py` / `tests/test_service_pack_ui.py` | manifest/兼容性、consent/续传/校验/原子切换/回滚/离线导入、宿主定位与 ASR 包发现、卡片与体检汇总 |
| `tests/test_settings_model_api.py` / `tests/test_settings_draft.py` / `tests/test_settings_environment.py` | 模型与 API 装配、记忆域、草稿 dirty、环境体检 |
| `tests/test_voice_fallback.py` / `tests/test_voice_fallback_dialog.py` / `tests/test_ai_context.py` / `tests/test_voice_setup_dialog.py` / `tests/test_settings_search_aliases.py` | 回退与 pending、统一 AI 上下文、缺项指向 `models`、搜索别名 |

## 九、准出：修改设置页何时可交付

1. **契约**：归属、文案、默认值、依赖、能力条件、披露层级、保存语义已评审；迁移/别名/旧入口去向明确。
2. **TDD**：聚焦测试先红后绿；覆盖默认值、round trip、迁移、依赖、平台矩阵、搜索/深链、保存策略、恢复路径；
   相关测试与全量 `pytest -q`、`ruff check`、`git diff --check` 通过。
3. **布局与可访问性**：按第六节「不裁切」验收；Tab 顺序、焦点、accessible name/description 可用；
   明暗主题与禁用/hover/pressed/focus 态可辨认；动效可中断。
4. **跨平台**：三端共享语义；capability fake 覆盖三端组合；当前平台完成真实 GUI 验收并如实记录。
5. **视觉与文档**：代表性截图（默认、长文本、窄宽度、禁用态）；改变 Shared UX Contract / Settings System /
   Menu Action Model 时更新 `CONTEXT.md`；按第二节第 6 条完成文档与三证据报告。
