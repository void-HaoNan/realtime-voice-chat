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
5. **打包**：新增懒加载模块同步三端构建脚本的 `--hidden-import` 与
   `scripts/verify_bundle_runtime.py` 的 `BUNDLED_APP_MODULES`（仅 chat 变体用
   `CHAT_APP_MODULES`）；同步 `tests/test_new_modules_packaging.py` 与
   `tests/test_verify_bundle_runtime.py`。保持 `BUNDLED_APP_MODULES` 与三端脚本一致。
6. **文档**：只更新现行文档（本文件、`AGENTS.md`、`README.md`、`docs/ONEDIR_PACKAGING.md` 等）；
   不新增历史报告/交接流水账/旧规划。

## 三、侧栏域与职责边界

一级域顺序（`pet/settings_widgets.py::SETTINGS_DOMAIN_NAV`，14 个）：
常规 / 桌宠 / 互动 / 菜单 / 功能 / **AI 与对话** / **模型与 API** / **记忆** / 自动化与联动 /
**语音**（含语音报时）/ **语音对话** / 文件识别 / **插件** / **更新**。

| 域 | 职责与边界 | 明确不放入 |
|---|---|---|
| **模型与 API** | 对话模型（`provider_list/provider_name/api_url/model/api_key/connection_test`，向导式表单）；深度思考与联网（`thinking_mode/reasoning_effort/web_search_*`）；视觉能力（`vision_*`，仅 vision 激活时）；生成参数（高级）；语音识别（**仅 `voice_chat` 激活时挂出**；主行 `voice_chat_asr_backend/asr_language` + `LocalAsrStatusBanner` + `VoiceComponentStatus`；服务地址/目录/自启/模型目录/设备收进嵌套「本地识别服务（高级）」；未激活时行照常认领但不挂出、不写回）；语音合成（`voice` 或 `voice_chat` 任一激活即挂出并写回；主行 `voice_chat_tts_backend/tts_language/tts_voice/tts_ref_*/tts_model_*/hw_recommend/doubao_key` + `ServiceStatusBanner` + `VoiceComponentStatus`；服务地址/安装目录/自启收进「本地合成服务（高级）」）。装配在 `pet/settings_model_api.py`。 | **模型/API 配置唯一集中入口**；其他页面只给深链或状态条，不复制 Provider/Key/人设开关。密钥行三态与清除写 keyring。本地语音组件就绪状态单一来源 `voice_components.component_ready`。 |
| **AI 与对话** | 人设 `system_prompt`、场景扮演、系统通知、助手回复朗读、对话窗口外观。 | 不承载模型 API/密钥/记忆。 |
| **记忆** | 独立侧栏域（`pet/settings_memory_domain.py`）：`chat_memory_enabled`、`chat_memory_auto_extract`、`chat_memory_extract_interval`、`semantic/external/voice` 开关、`chat_memory_manage`；行仍由 `_AiSettingsPage` 构造，保存走 `ai_page.save()`；`include_ai=False` 时整域隐藏。 | 模块归属仍是 `chat`；不是新功能模块。 |
| **语音对话** | 只留行为行：开关/打断/气泡/主音量/清空上下文/设备/断句 + 本地服务状态条。 | 不重复模型 API/密钥/TTS 引擎；合成引擎去「模型与 API → 语音合成」。 |
| **语音报时**（「语音」域内） | 报时行为：启用/频率/自定义时间点/失败回退/音量/气泡/台词/试听/自定义台词 + 「合成引擎 → 去配置」入口；节日提醒同域。 | 不再保留独立 TTS 引擎/密钥字段；统一走豆包 / GPT-SoVITS。 |
| **插件** | 安装插件包（zip / 文件夹）、启用/停用插件、显式开关插件功能（`live_danmaku` 等默认关闭项）、运行状态/诊断/许可徽标；每插件一张图标卡片，「设置」打开独立插件设置弹窗（许可与激活 + 声明式字段），「更新源设置…」打开更新源弹窗（配置 `plugin_update_index_url` 并说明强制 Ed25519 签名口径）。装配在 `pet/settings_plugins_domain.py` / `pet/plugin_card.py` / `pet/plugin_settings_dialog.py` / `pet/plugin_update_panel.py`。 | 不复制 App 更新通道状态（仍在「更新」域；插件更新入口与状态在插件页「更新源设置…」弹窗）；插件包解析走 `updater.install_plugin_package`，宿主加载走 `PluginHost`。 |
| **更新** | 应用更新（稳定版，自动更新默认关闭）、插件更新两个通道；首次向导重开；本机环境体检 `EnvironmentCheckPanel`（显卡缓存 / 本地 ASR·TTS 状态条 / 磁盘空间 / `VoiceComponentSummary` 只读汇总，均只读不联网）。 | 体检面板只读、不承担安装动作。 |

## 四、当前设置口径（摘要）

- **插件**：`plugin_update_index_url` 在「更新源设置…」弹窗保存插件远程更新索引（https 地址或本地索引文件路径，空串 = 未配置）；安装/更新强制 Ed25519 签名（内置 `PLUGIN_TRUSTED_PUBLIC_KEY`）与内容 SHA-256 校验；插件状态/配置走 `<数据目录>/plugins.json` 与 `plugin-data/<id>/`，不写入 `config.json`。
- **配置键**：`voice_chat_asr_backend` / `voice_chat_tts_backend` 沿用（`doubao_cloud`/`whisper`/`qwen3`/`gpt_sovits`）；`voice_chat_asr_service_dir/autostart/model_dir/device`、`voice_chat_tts_service_dir/ref_audio/ref_text/model_gpt/model_sovits/language`；模型语言只保留 zh/en/ja（豆包云 ASR 仅 zh/en；不支持的语言值保存时归一回落默认）。
- **归属与退役键（2026-12-20 收口）**：识别配置（`voice_chat_asr_*`）只归「语音对话」模块，仅其激活时显示与写回；合成配置（`voice_chat_tts_*`、豆包语音 Key、`voice_chat_hw_*`）由「语音报时」与「语音对话」共享（`pet/features.py::SHARED_SPEECH_CONFIG_KEYS`），任一激活即显示与写回。已退役且不再读取的键：`voice_chime_tts_backend` / `voice_chime_doubao_speaker` / `voice_chime_doubao_pitch` / `voice_chat_startup_dialog_seen`（旧 `config.json` 残留读取期忽略、不崩）。报时合成后端只认共享键 `voice_chat_tts_backend`；豆包音色取 `voice_chat_tts_voice`，音调固定为 provider 常量 15。
- **本地语音组件**：`pet/voice_components.py` 是就绪与安装的单一来源——faster-whisper / Qwen3 模型存 `<数据>/models/`（或本地模型发现目录），GPT-SoVITS 存 `<数据>/packs/tts-gpt-sovits` 或手填 `voice_chat_tts_service_dir`；`component_ready()` 判文件就绪 / 本地模型发现 / `configured_tts_service_dir()`；`resolve_tts_service_dir()` 返回手填优先的回退目录。
- **Keyring**：豆包云语音 Key `voice_chat/doubao_key`；各聊天 Provider 各自 `provider/<id>`（同端点 Provider 可共享凭据）；不写 `config.json`、不落日志。
- **缺项引导**：`pet/voice_setup_dialog.py::collect_voice_setup_issues` 中豆包 Key 与本地 ASR/TTS 缺项指向「模型与 API」页；本地 TTS 目录解析走 `voice_components.resolve_tts_service_dir`。
- **对话模型向导式表单**：`SettingRow(form=True)`（左 104px 标签列 + 控件伸展）；服务商下拉 + 模板菜单（DeepSeek / OpenAI 兼容 / 自定义 / 复制当前）；API Key 可显隐/清除；连接测试结果用可见胶囊 `aiTestResult`。

## 五、布局口径（说明收起 + 不裁切）

- 全部界面遵循 `docs/DESIGN-SPEC.html` 的 token：颜色、字号、间距、圆角、控件高度、动效三档（120/180/240ms）；动效遵守 `animations_enabled()`。
- `SettingRow` 行内说明**全部收起**（默认 `hide()`；`text()` 仍返回完整原文，搜索/文案 lint/读屏读全文）；每行只保留标题 + 控件，有说明的行标题行显示 18px「?」，点击打开 320px `HintPopover` 浮层（懒加载，开窗不创建）。标题仍可换行，标题行按 `_update_title_row_height` 同步加高。
- 普通行控件列固定宽 `FORM_CONTROL_COLUMN_WIDTH = 220px`、列内左对齐；响应式堆叠保证窄窗不横向溢出。向导式表单行 `SettingRow(..., form=True)` 左侧 104px 标签列 + 右侧控件伸展。
- 操作层级：侧栏底部「保存并退出」是唯一主按钮（实心 accent + 未保存白点）；本宠/全局重置收进「更多」菜单；已修改标记为 6px 强调色圆点；区块标题在卡片外；高级组默认折叠；页头吸顶，滚动后加底边分隔线。
- 单区块且标题等于页标题时隐藏重复区块标题（`settings_page_guide.hide_duplicate_page_heading`）；分区描述在 `SECTION_GUIDE` 维护，必须通过文案黑话 lint。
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

## 七、准出：修改设置页何时可交付

1. **契约**：归属、文案、默认值、依赖、能力条件、披露层级、保存语义明确；旧入口去向明确（删除而非双轨）。
2. **TDD**：聚焦测试先红后绿；覆盖默认值、round trip、迁移/归一、依赖、平台矩阵、搜索/深链、保存策略、恢复路径；相关测试与 `ruff check` 通过。
3. **布局与可访问性**：按第五节与 `docs/DESIGN-SPEC.html` 验收；Tab 顺序、焦点、accessible name/description 可用；明暗主题与禁用/hover/pressed/focus 态可辨认；动效可中断。
4. **跨平台**：三端共享语义；当前平台完成真实 GUI 验收并如实记录（或注明待用户实机确认）。
