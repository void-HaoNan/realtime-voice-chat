# 设置变更准入与准出标准

> **定位**：新增/调整设置行、配置键、功能模块或设置页 UI 的现行唯一门禁；与 `AGENTS.md`、`docs/DESIGN-SPEC.html` 配套。
> **原则**：只保留现行实现；替换功能时删除旧实现/旧入口/旧测试，不保留兼容分支。

## 一、准入：什么时候值得进入设置页

候选设置必须同时满足：① 它是**偏好**（持续采用的行为，不是一次性命令/状态/诊断）；
② 低频且跨任务（高频操作留在右键菜单或现场）；③ 有可靠默认值，未配置也能安全运行；
④ 归属唯一 `domain_id/group_id`，其他入口只给搜索别名或深链、不复制开关；⑤ 值得用户决策；
⑥ 契约完整（支持能力、平台差异、依赖、保存时机、迁移、恢复）。

默认不准入：一次性命令（「播放一次」「检查更新」）、可稳定推断的实现参数、调试开关、
系统已统一管理的 DPI/字体/辅助功能、无默认值与失败恢复的实验参数。确需暴露的专家参数
进 advanced 披露层（`SettingsSection(..., advanced=True)`，默认收起）；实验功能默认关闭。

## 二、改任何设置 / 配置键前必做

1. **`pet/config.py` 四处同步**：`_initial_data()` 默认值 / `Config.reload()` 白名单 / `set()` 归一
   或 `_normalize_pet_settings()` / 必要时 `_NULL_ACCEPTING_KEYS`。同步更新
   `tests/test_config_schema.py` 的默认/WL/特判快照；脏值一律归一，不阻断 `Config` 构造。
2. **`pet/features.py` 模块登记**：可停用模块的配置键登记到对应 `FeatureSpec.config_keys`，
   `tests/test_features.py` 守卫；核心全局键（如 `onboarding_version`）不挂 FeatureSpec。
3. **跨模块联动 / 热生效**：说明保存后的生效路径（设置页保存 → config watcher →
   `_apply_external_config_change()` 扇出；模型 API / 人设变化进入语音服务签名并重建；
   语音报时/节日/待办/主题/气泡走各自同步入口；记忆开关控制注入与提炼）。
4. **测试**：覆盖默认值、持久化 round trip、脏值归一、依赖显隐、搜索别名、功能门控、
   跨模块联动与恢复路径；Qt/时序测试遵守事件同步纪律。
5. **打包**：普通静态 `from` 导入（含函数体内静态 import，如 `pet.tts.weights_sync`）由
   PyInstaller 静态分析自动收录；只有经 `importlib` / 字符串模块名动态加载、或运行时
   seam 挂载而静态分析收不全的模块，才需要同步三端构建脚本的 `--hidden-import` 与
   `scripts/verify_bundle_runtime.py` 的 `BUNDLED_APP_MODULES`（仅 chat 变体用
   `CHAT_APP_MODULES`）以及 `tests/test_new_modules_packaging.py`、`tests/test_verify_bundle_runtime.py`。
   注意 `pet/tts/` 目录里的非 provider 辅助模块（如 `weights_sync.py`）不要塞进
   `pet/tts/__init__.py` 的 provider 注册 import。
6. **文档**：只更新现行文档（本文件、`AGENTS.md`、`README.md`、`docs/ONEDIR_PACKAGING.md` 等）；
   不新增历史报告/交接流水账/旧规划。

## 三、侧栏域与职责边界

一级域顺序（`pet/settings_widgets.py::SETTINGS_DOMAIN_NAV`，14 个）：
常规 / 桌宠 / 互动 / 菜单 / 功能 / **AI 与对话** / **模型与 API** / **记忆** / 自动化与联动 /
**语音**（含语音报时）/ **语音对话** / 文件识别 / **插件** / **更新**。

| 域 | 职责与边界 | 明确不放入 |
|---|---|---|
| **模型与 API** | 对话模型（`provider_list/provider_name/api_url/model/api_key/connection_test`，向导式表单）；深度思考与联网（`thinking_mode/reasoning_effort/web_search_*`）；视觉能力（`vision_*`，仅 vision 激活时）；生成参数（高级）。装配在 `pet/settings_model_api.py`。 | **模型/API 配置唯一集中入口**；其他页面只给深链或状态条，不复制 Provider/Key/人设开关。密钥行三态与清除写 keyring。语音识别/语音合成已迁至「语音对话」域。 |
| **AI 与对话** | 人设 `system_prompt`、场景扮演、系统通知、助手回复朗读、对话窗口外观。 | 不承载模型 API/密钥/记忆。 |
| **记忆** | 独立侧栏域（`pet/settings_memory_domain.py`）：`chat_memory_enabled`、`chat_memory_auto_extract`、`chat_memory_extract_interval`、`semantic/external/voice` 开关、`chat_memory_manage`；行仍由 `_AiSettingsPage` 构造，保存走 `ai_page.save()`；`include_ai=False` 时整域隐藏。 | 模块归属仍是 `chat`；不是新功能模块。 |
| **语音对话** | 行为与上下文行：开关/打断/气泡/主音量/设备/断句/上下文轮数（`voice_chat_context_turns`）/上下文字符数（`voice_chat_context_chars`）/唤醒与旁听/可编辑场景与风格提示词/清空对话记忆；语音识别（**仅 `voice_chat` 激活时挂出**；主行 `voice_chat_asr_backend/asr_language` + `LocalAsrStatusBanner` + `VoiceComponentStatus`；服务地址/目录/自启/模型目录/设备收进嵌套「本地识别服务（高级）」）；语音合成（`voice` 或 `voice_chat` 任一激活即挂出并写回；主行 `voice_chat_tts_backend/tts_language/tts_voice/tts_ref_*/tts_model_*/hw_recommend/doubao_key` + `ServiceStatusBanner` + `VoiceComponentStatus`；服务地址/安装目录/自启收进「本地合成服务（高级）」）。装配在 `pet/settings_voice_chat_domain.py`。 | 不重复对话模型 API/密钥。本地语音组件就绪状态单一来源 `voice_components.component_ready`。 |
| **语音报时**（「语音」域内） | 报时行为：启用/频率/自定义时间点/失败回退/音量/气泡/台词/试听/自定义台词 + 「合成引擎 → 去配置」入口；节日提醒同域。 | 不再保留独立 TTS 引擎/密钥字段；统一走豆包 / GPT-SoVITS。 |
| **插件** | 安装插件包（zip / 文件夹）、启用/停用插件、显式开关插件功能（`live_danmaku` 等默认关闭项）、运行状态/诊断/许可徽标 + 直播源连接状态行（`status["source"]`，`pluginSourceStatus_<id>` 原地刷新）；每插件一张图标卡片（总开关与功能开关均贴卡片右侧且右缘对齐），「设置」打开独立插件设置弹窗（许可与激活 + 顶部源状态摘要 + 声明式字段/动作按钮，可见期间每 1.5s 轮询 `action_status`；`apply` 返回 `{"ok": False, "message": ...}` 时回滚并显示中文原因），「更新源设置…」打开更新源弹窗（配置 `plugin_update_index_url` 并说明强制 Ed25519 签名口径）。装配在 `pet/settings_plugins_domain.py` / `pet/plugin_card.py` / `pet/plugin_settings_dialog.py` / `pet/plugin_update_panel.py`。 | 不复制 App 更新通道状态（仍在「更新」域；插件更新入口与状态在插件页「更新源设置…」弹窗）；插件包解析走 `updater.install_plugin_package`，宿主加载走 `PluginHost`（仅从 `default_plugins_dir()/<id>/<version>` 加载；同版本覆盖需 `force=True` 或升版本号，改插件后重启插件/应用生效）。 |
| **更新** | 应用更新（稳定版，自动更新默认关闭）、插件更新两个通道；首次向导重开；本机环境体检 `EnvironmentCheckPanel`（显卡缓存 / 本地 ASR·TTS 状态条 / 磁盘空间 / `VoiceComponentSummary` 只读汇总，均只读不联网）。 | 体检面板只读、不承担安装动作。 |

## 四、当前设置口径（摘要）

- **插件**：`plugin_update_index_url` 在「更新源设置…」弹窗保存插件远程更新索引（https 地址或本地索引文件路径，空串 = 未配置）；安装/更新强制 Ed25519 签名（内置 `PLUGIN_TRUSTED_PUBLIC_KEY`）与内容 SHA-256 校验；插件状态/配置走 `<数据目录>/plugins.json` 与 `plugin-data/<id>/`，不写入 `config.json`。
- **配置键**：`voice_chat_asr_backend` / `voice_chat_tts_backend` 沿用（`doubao_cloud`/`whisper`/`qwen3`/`gpt_sovits`）；`voice_chat_tts_backend_explicit`（内部标记：用户经 `Config.set("voice_chat_tts_backend", ...)` 显式选过后为 True，此时硬件推荐不再把豆包云覆盖成本地 GPT-SoVITS；未显式改过且硬件推荐+已填参考音频时才自动用本地）；`voice_chat_context_turns` / `voice_chat_context_chars`（语音上下文窗口，默认 12 轮 / 4000 字）与 `voice_chat_tts_model_gpt` / `voice_chat_tts_model_sovits`（本地 GPT 权重路径，非空时由 `pet/tts/weights_sync.py` 调用服务 `/set_gpt_weights` / `/set_sovits_weights` 下发，每个组合每进程一次）；`voice_chat_endpoint_rms` 下限 20（防 0 卡死说话态）、`voice_chat_endpoint_long_ms ≥ short_ms`；`voice_chat_asr_service_dir/autostart/model_dir/device`、`voice_chat_tts_service_dir/ref_audio/ref_text/language`；模型语言只保留 zh/en/ja（豆包云 ASR 仅 zh/en；不支持的语言值保存时归一回落默认）。
- **语音记忆热生效与签名**：`_voice_chat_config_signature` 包含 `voice_chat_context_turns`、`voice_chat_context_chars`、`voice_chat_memory_enabled`、`memory_semantic_enabled`；语音记忆适配器同时每次调用实时读取 `voice_chat_memory_enabled` / `chat_memory_enabled` / `chat_memory_auto_extract` / `chat_memory_external_write` 等开关。
- **归属与退役键（2026-12-20 收口）**：识别配置（`voice_chat_asr_*`）只归「语音对话」模块，仅其激活时显示与写回；合成配置（`voice_chat_tts_*`、豆包语音 Key、`voice_chat_hw_*`）由「语音报时」与「语音对话」共享（`pet/features.py::SHARED_SPEECH_CONFIG_KEYS`），任一激活即显示与写回。已退役且不再读取的键：`voice_chime_tts_backend` / `voice_chime_doubao_speaker` / `voice_chime_doubao_pitch` / `voice_chat_startup_dialog_seen`（旧 `config.json` 残留读取期忽略、不崩）。报时合成后端只认共享键 `voice_chat_tts_backend`；豆包音色取 `voice_chat_tts_voice`，音调固定为 provider 常量 15。
- **本地语音组件**：`pet/voice_components.py` 是就绪与安装的单一来源——faster-whisper / Qwen3 模型存 `<数据>/models/`（或本地模型发现目录），GPT-SoVITS 存 `<数据>/packs/tts-gpt-sovits` 或手填 `voice_chat_tts_service_dir`；`component_ready()` 判文件就绪 / 本地模型发现 / `configured_tts_service_dir()`；`resolve_tts_service_dir()` 返回手填优先的回退目录。
- **Keyring**：豆包云语音 Key `voice_chat/doubao_key`；各聊天 Provider 各自 `provider/<id>`（同端点 Provider 可共享凭据）；不写 `config.json`、不落日志。
- **缺项引导**：`pet/voice_setup_dialog.py::collect_voice_setup_issues` 中豆包 Key 与本地 ASR/TTS 缺项指向「语音对话」页；本地 TTS 目录解析走 `voice_components.resolve_tts_service_dir`。缺项弹窗底部有「重新检查」（`voiceSetupRecheck`，非自动默认按钮）：发射 `recheckRequested` 信号并兼容 `on_recheck` / `recheck` 同步回调；未知动作只显示行内错误不抛异常。`pet/voice_fallback_dialog.py` 的长文案放在滚动区（短文案自适应无滚动条、长文案可滚读，最大高度受可用屏幕约束）。首次向导下载/安装进行中关闭窗口会确认（默认取消），普通 X/Esc 关闭与「跳过」同语义写入 `onboarding_version`；窗口尺寸按可用屏幕 92% 收缩并在装不下时把页内容包进滚动区。
- **对话模型向导式表单**：`SettingRow(form=True)`（左 104px 标签列 + 控件伸展）；服务商下拉 + 模板菜单（DeepSeek / OpenAI 兼容 / 自定义 / 复制当前）；API Key 可显隐/清除；连接测试结果用可见胶囊 `aiTestResult`。

## 五、布局口径（说明收起 + 不裁切）

- 全部界面遵循 `docs/DESIGN-SPEC.html` 的 token：颜色、字号、间距、圆角、控件高度、动效三档（120/180/240ms）；动效遵守 `animations_enabled()`。
- `SettingRow` 行内说明**全部收起**（默认 `hide()`；`text()` 仍返回完整原文，搜索/文案 lint/读屏读全文）；每行只保留标题 + 控件，有说明的行标题行显示 18px「?」，点击打开 320px `HintPopover` 浮层（懒加载，开窗不创建）；浮层打开时 `help_button` 置 `popoverOpen=true`（QSS `[popoverOpen="true"]` 高亮），关闭/点击外部隐藏时同步复位。标题仍可换行，标题行按 `_update_title_row_height` 同步加高。
- 非提交按钮（`SettingsMenuButton`、折叠头 `SettingsDisclosureHeader`、页内标签、页头跳转 chip、行内「?」/「改回默认」、侧栏按钮等）一律 `setAutoDefault(False)` + `setDefault(False)`；单行输入框内裸 Enter 被吞掉（补全弹层打开时交给 `QCompleter`），不得激活「获取模型列表」等无关按钮。Esc 在说明浮层/补全弹层打开或焦点位于单行输入框/多行文本时只关浮层或结束编辑（清焦点），第二拍才走关闭闸门。
- 关闭保存（`_write_config`）按上次同步配置快照做 diff（纯判断在 `settings_draft.skip_unchanged_external_write`）：控件自上次同步后未再改动的键，不覆盖设置窗开着期间外部写者（托盘/主进程）写下的新值；每次写回即更新基线，同一窗口内改后再改回默认值仍会落盘。菜单布局保存以「当前可用动作过滤后的默认布局」判断是否仍为默认（`None`），不可用动作不写回自定义布局。
- 非开关控件槽以 `FORM_CONTROL_COLUMN_WIDTH = 220px` 为基准宽（仅控件硬最小宽度或复合行偏好宽超出时放宽），槽内所有内联控件（开关/下拉框/数字框/按钮组）统一右对齐，使各行控件右缘落在同一竖线（行右内边距）；「?」紧随标题文字右侧，修改圆点与「改回默认」排在「?」之后（显隐不推动标题与「?」，位置也不随控件宽度漂移）；响应式堆叠保证窄窗不横向溢出。向导式表单行 `SettingRow(..., form=True)` 左侧 104px 标签列 + 右侧控件伸展。
- 开关（`ToggleSwitch`）与功能页 `FeatureCard` 一致统一贴行最右：普通行控件槽宽取开关实际宽度（不占 220px 列），`form=True` 表单行与 `stacked=True` 纵向行内开关右对齐，响应式堆叠时开关槽同样右对齐（极窄宽度才触发堆叠）。`ResponsiveToggleActionRow` 与插件卡片（总开关 + 各功能开关）的开关也都放在最右列并对齐右缘。
- 语音上下文预算行在「语音对话」域：`voice_chat_context_turns`（默认 12，1–60 轮）、`voice_chat_context_chars`（默认 4000，1000–50000 字），保存后随 `_voice_chat_config_signature` 重建语音服务生效。历史条目持久化保留 `created_at`/`source`/`trust`/`label` 并在送模型时附带当前时间与说话人标签（不改落盘用户原文）。
- 记忆统一走 `pet/memory/service.py` 上限与策略口径：内部活动记忆上限 100 条 / 4000 字，超限淘汰改为软归档（`meta.evicted=True`，可在归档视图恢复），绝不自动淘汰 `manual` 来源或 `layer="user"` 的手动记忆；语音非显式发言经本地筛选后以 `trust=derived` 写入，显式「记住…」写为手动记忆并绕过自动提炼开关。管理对话框搜索带 200ms 防抖，主列表只显示 active 未过期条目，归档/替换/过期条目在归档视图查看；支持「新增记忆」与后台导入。
- 操作层级：侧栏底部「保存并退出」是唯一主按钮（实心 accent + 未保存白点）；本宠/全局重置收进「更多」菜单；已修改标记为 6px 强调色圆点；区块标题在卡片外；高级组默认折叠；页头吸顶，滚动后加底边分隔线。
- 单区块且标题等于页标题时隐藏重复区块标题（`settings_page_guide.hide_duplicate_page_heading`）；分区描述在 `SECTION_GUIDE` 维护，必须通过文案黑话 lint。
- **菜单编排**：`MENU_ACTIONS.ids` 里每个动作都有中文 `ACTION_LABELS`（音量档位为百分比）。菜单编辑器按平台/构建/功能模块可用集过滤：不可用动作载入即从树模型、预览与保存结果中清除（不保留灰项、不写回），并递归收整空子菜单与孤立分隔线；可用集由 `MENU_ACTIONS.settings_available_ids()`（平台 + `chat_build_capable` + `feature_activation`）与对话框的 `include_ai` 口径合成。状态列短标签（启用/停用/隐藏/分隔线，原因进 tooltip）且 `ResizeToContents` 不截断；「恢复默认布局」菜单动作弹确认（默认取消），程序化 `reset_default()` 直接生效；窄窗沿用紧凑工具条并保留树列与状态列。
- **搜索跳转**：命中行按「落定布局 → 滚到 `row.label` 标题」定位（高行不再把标题滚出视口）；命中被前置开关隐藏的行时，状态行给出 `需先开启/关闭「前置行标题」`（前置项是下拉时 `需先调整`），自动切到前置行所在页并高亮（`needsAttention`）该前置行，绝不替用户改配置值；前置映射登记在 `pet/settings_search.py::SEARCH_HIDDEN_PREREQUISITES` / `DEPENDENCY_ROW_KEYS` 与行 `_visibility_dependencies`（对话框只留薄委托 `_hidden_prerequisite_row` / `_prerequisite_note_text`）。
- **侧栏**：行高 `SIDEBAR_ROW_HEIGHT=26`、布局间距 3px、导航行距 1px 保持原值不压；侧栏上下外边距收紧为 4px、底部按钮微调后，14 个域在默认 800×560 下整表可见（余量 ~35px、零滚动），在最小 720×500 下按行最多滚动 1 行即可完整看到末尾「更新」域；滚动条策略 `ScrollBarAsNeeded`。设置窗关闭/退出时调用语音组件状态卡 `cleanup()` 做幂等清理（异常只记日志）。
- 最小窗口 720×500，默认 800×560；系统字体、放大字体、长文案、High DPI 下按字体度量增高或换行，不裁切。

## 六、主要测试入口

| 测试文件 | 覆盖 |
|---|---|
| `tests/test_config_schema.py` / `tests/test_features.py` | 配置 schema 快照；`config_keys` 与 schema 双向一致 |
| `tests/test_new_modules_packaging.py` / `tests/test_verify_bundle_runtime.py` / `tests/test_packaging_phase4.py` | 三端 hidden-import、产物门禁、合规文件与安装器 |
| `tests/test_settings_text_no_clipping.py` / `tests/test_settings_stable_hints.py` | 多宽度不裁切、`lock_label_height` 保底最少行且不锁最大高度 |
| `tests/test_settings_ui_polish.py` / `tests/test_settings_model_api_audit.py` / `tests/test_voice_component_ui.py` | 说明收起与 ? 浮层、向导式表单与模板新建、连接测试可见、组件状态卡（已安装/未安装与后端联动） |
| `tests/test_settings_page_guide.py` / `tests/test_settings_copy_lint.py` | 分区描述覆盖/不腐烂/黑话 lint、锚点条 |
| `tests/test_settings_model_api.py` / `tests/test_settings_gpt_sovits.py` / `tests/test_settings_draft.py` / `tests/test_settings_environment.py` | 模型与 API 装配、高级折叠、草稿 dirty、环境体检 |
| `tests/test_onboarding_voice.py` / `tests/test_onboarding_wizard.py` | 向导五步、语音二选一、模板/表单、配置补全与测试 |
| `tests/test_voice_setup_dialog.py` / `tests/test_ai_context.py` / `tests/test_settings_search_aliases.py` | 缺项引导、统一 AI 上下文、搜索别名 |
| `tests/test_plugin_management.py` / `tests/test_plugin_host.py` / `tests/test_update_channels.py` | 插件管理域、功能预声明、强制签名、首次安装、远程索引更新、配置保存 |
| `tests/test_voice_time_context_maturity.py` / `tests/test_voice_factory_maturity.py` / `tests/test_voice_chat_settings_page.py` | 语音时间上下文、说话人标签与历史时间戳持久化、提案/条目 coercion、语音状态机竞态、流式首包与取消、后端选择与权重同步、上下文配置行 |
| `tests/test_chat_intelligence_maturity.py` / `tests/test_chat_time_awareness.py` / `tests/test_chat_attachments.py` | 聊天裁剪成对不产孤儿、图片保留时间/记忆与视觉模型、打字机未排空不丢回复、错误密钥脱敏/重试/重定向守卫、快速对话 Esc/焦点/停止态 |
| `tests/test_memory_maturity.py` / `tests/test_memory_service.py` / `tests/test_voice_memory_provider.py` | 语音记忆筛选与显式「记住…」、手动保护软归档上限、SUPERSEDE 冲突更新、中文 bigram 并集、外部相关性筛选、共享编码器与实例迁移隔离 |
| `tests/test_plugin_live_bridge.py` / `tests/test_plugin_card.py` / `tests/test_plugin_settings_dialog.py` | 公开 `TurnProposal` 端到端进入语音、外部 `InputEvent` 事件转换与状态回调兼容、弹幕记忆 sink 接线、直播源状态行与 `action_status` 轮询 |
| `tests/test_settings_ux_maturity.py` / `tests/test_bubble_maturity.py` / `tests/test_settings_interaction_tabs.py` | 菜单不可用项清理与中文标签、Enter 防误触、diff 写回基线、搜索高行/前置行跳转、侧栏行高间距保护、气泡 Markdown 保真与分页封顶 |

## 七、准出：修改设置页何时可交付

1. **契约**：归属、文案、默认值、依赖、能力条件、披露层级、保存语义明确；旧入口去向明确（删除而非双轨）。
2. **TDD**：聚焦测试先红后绿；覆盖默认值、round trip、迁移/归一、依赖、平台矩阵、搜索/深链、保存策略、恢复路径；相关测试与 `ruff check` 通过。
3. **布局与可访问性**：按第五节与 `docs/DESIGN-SPEC.html` 验收；Tab 顺序、焦点、accessible name/description 可用；明暗主题与禁用/hover/pressed/focus 态可辨认；动效可中断。
4. **跨平台**：三端共享语义；当前平台完成真实 GUI 验收并如实记录（或注明待用户实机确认）。
