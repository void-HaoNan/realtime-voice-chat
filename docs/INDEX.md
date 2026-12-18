# 文档索引

本文件是 `docs/` 与仓库根级文档的**唯一入口索引**。新仓定位见根级 [`../README.md`](../README.md)，
接管入口见 [`../HANDOFF-PROMPT.md`](../HANDOFF-PROMPT.md)，工程纪律见 [`../AGENTS.md`](../AGENTS.md)。

## 新文档入场规则

1. 任何新文档必须在本文登记一行，否则视为未定义的孤儿文档。
2. 新文档必须与相关文档互链（仓库相对路径），并同步更新相关文档行的「何时必读」。
3. 取代旧文档时先在本文登记新旧关系，再考虑删除；删除前不得让两份文档同时作为权威描述。
4. 有明确生效范围的文档，标题或首段写清基线（分支 / 版本 / 日期 / 实测数字）；历史快照必须自带警示。
5. 「何时必读」写触发条件，不写文档摘要。
6. 旧仓（`dsh-pet-voice`）迁入的报告/审计/验收/发布稿统一放 `docs/history/`（见 [`history/README.md`](history/README.md)），
   不再往根 `docs/` 新增旧仓历史文档。

---

## 根级入口

| 文档 | 一句话内容 | 何时必读 |
|---|---|---|
| [`../README.md`](../README.md) | 项目主说明（中文 + 英文摘要）：实时语音聊天引擎定位、架构、快速开始（headless CLI / 桌宠）、Provider 列表、延迟实测、许可与上游署名。 | 第一次接触项目；了解能力边界与上手方式。 |
| [`../HANDOFF-PROMPT.md`](../HANDOFF-PROMPT.md) | 新仓接管入口：定位、架构边界、纪律、版本落点与当前进度（唯一状态入口）。 | 接手/继续开发时第一份必读；每批改动后回写进度。 |
| [`../AGENTS.md`](../AGENTS.md) | 工程指南：核心包 `realtime_voice_chat/` 红线（stdlib + aiohttp）、桌宠适配器（Qt/PySide6）约定、文档/证据/CI 纪律与 Context pointers。 | 提交任何代码之前；改核心/适配器/打包/设置前先查 Context pointers。 |
| [`../LICENSE`](../LICENSE) | MIT 许可，保留上游 MerZlin/dsh-pet-indesktop 署名。 | 分发、修改许可或引用授权口径时。 |
| [`../LOCAL-ASR-安装指引.md`](../LOCAL-ASR-安装指引.md) | 本地 faster-whisper 语音转写：随包组件/模型自动查找、模型下载、状态含义与开发启动命令。 | 配置本地语音识别、排查「未安装/未启动/模型未下载/检测失败」时。 |
| [`../update.json`](../update.json) | 在线更新清单（0.1.0，空资产；指向 `void-HaoNan/realtime-voice-chat`）。 | 发版前填写 Release 资产与摘要时。 |
| [`PR-REPORT-TEMPLATE.md`](PR-REPORT-TEMPLATE.md) | 交付证据模板：修改文件说明 / 性能分析 / 实机运行记录。 | 写任何 PR 报告或功能批次报告前。 |
| [`PR-REPORT-CLUSTER-AUDIT-FIX-2026-12-18.md`](PR-REPORT-CLUSTER-AUDIT-FIX-2026-12-18.md) | 全仓集群审计修复批 PR 报告：核心语音/设置启动/安装安全/桌宠稳定性/测试治理的修改文件说明、性能分析与运行记录。 | 复核本批修复范围、回滚与遗留项时。 |
| [`PR-REPORT-SETTINGS-ASR-REFACTOR-2026-12-18.md`](PR-REPORT-SETTINGS-ASR-REFACTOR-2026-12-18.md) | 设置页/桌面宠物设置体系重构 + 本地语音转写服务 + 统一模型 API + 报时 TTS 迁移 + 缺项引导弹窗的修改文件说明、性能分析与运行记录。 | 复核本次设置/语音服务重构范围与遗留项时。 |
| [`history/README.md`](history/README.md) | 旧仓历史归档说明与清单（PR 报告、审计、验收、发布稿、交接）。 | 追溯旧仓某个决定/先例时；不要把它当新仓现状。 |

---

## 实时语音聊天（核心）

| 文档 | 一句话内容 | 何时必读 |
|---|---|---|
| [`ADDING-A-TTS-PROVIDER.md`](ADDING-A-TTS-PROVIDER.md) | TTS provider 接入指南：注册表/接口契约、四步接入、字段红线（当前实现位于 `pet/tts/`，语音对话走 `pet/voice_chat/tts.py`）。 | 新增/替换合成后端或调整 TTS 配置前。 |
| [`DANMAKU-BIT-LOGIN-2026-12-18.md`](DANMAKU-BIT-LOGIN-2026-12-18.md) | B站弹幕扫码登录（`bit` CLI 外部引用、cookie 入钥匙串、WS 鉴权）与 `voice_chat_danmaku_cli_path` 键。 | 改弹幕登录/鉴权/cookie 或排查扫码登录问题时。 |
| [`CODE-REVIEW-PERFORMANCE-SECURITY-2026-12-18.md`](CODE-REVIEW-PERFORMANCE-SECURITY-2026-12-18.md) | 核心引擎 + 桌宠安全敏感面的性能/安全审查：分级发现、证据行号、正面控制与修复优先级（只读审查，未改代码）。 | 改弹幕仲裁/麦克风泵/TLS/下载/密钥路径前；排查高频弹幕性能或安全评审时。 |
| [`SETTINGS-CHANGE-GATES.md`](SETTINGS-CHANGE-GATES.md) | 设置项准入/准出记录（含语音对话域与更新源口径）。 | 新增/移动/删除任何持久设置前。 |
| [`NETWORK-PROXY-AND-VPN-2026-09-22.md`](NETWORK-PROXY-AND-VPN-2026-09-22.md) | 系统代理/VPN 对联网功能（TTS/弹幕/更新/对话/本地服务）的影响与排查口径。 | 改联网功能或用户报「昨天还能用」时。 |
| [`history/PR-REPORT-VOICE-PHASE3-OUTBOUND-2026-12-17.md`](history/PR-REPORT-VOICE-PHASE3-OUTBOUND-2026-12-17.md) | 阶段 3 历史报告：TTS/播放/服务与 TTFA 优化（本地 1208ms、云 3.0 首包 476–559ms）。 | 追溯延迟优化设计与历史实测数字时（历史）。 |
| [`history/ARCHITECTURE-AUDIT-2026-12-18.md`](history/ARCHITECTURE-AUDIT-2026-12-18.md) | 旧仓 2026-12-18 架构审计：整机 TTFA/打断/弹幕实测与缺口清单。 | 追溯旧仓收口与遗留项时（历史）。 |

---

## 桌宠适配器与既有能力参考

| 文档 | 一句话内容 | 何时必读 |
|---|---|---|
| [`ONEDIR_PACKAGING.md`](ONEDIR_PACKAGING.md) | onedir 打包流水线（PyInstaller + Inno Setup）、随包资产门与许可随包。 | 改打包脚本/spec/资源清单时。 |
| [`ONLINE-UPDATE.md`](ONLINE-UPDATE.md) | 在线更新协议（`pet/updater.py` + `update.json` + 镜像回退 + 摘要校验）。 | 改更新检测/下载/发布清单时。 |
| [`PACK-PUBLISHING.md`](PACK-PUBLISHING.md) | 角色素材包发布指南（帧序列 → 打包 → 上架）。 | 发布素材包时。 |
| [`ASSET-PIPELINE.md`](ASSET-PIPELINE.md) | 动画素材流水线与角色包约定。 | 替换/新增角色素材时。 |
| [`STABLE_BUILDS.md`](STABLE_BUILDS.md) | 稳定版构建冻结记录。 | 改发布/构建工作流时。 |
| [`BUILD-CI-FAILURE-NOTES-2026-08.md`](BUILD-CI-FAILURE-NOTES-2026-08.md) | 三平台打包/CI 踩坑汇总。 | CI 连续两轮红时。 |
| [`ANDROID.md`](ANDROID.md) | Android 原生悬浮桌宠构建与验收记录。 | 改动 Android 端时。 |
| [`DEV-HANDOVER.md`](DEV-HANDOVER.md) | 旧仓开发交接手册（模块职责/交付证据细则/测试口径）。 | 需要旧仓模块背景或证据细则时。 |
| [`WINDOW_PY_SPLIT_GUIDE.md`](WINDOW_PY_SPLIT_GUIDE.md) | `PetWindow` 拆分指南与控制器边界。 | 给旧版窗口加功能前。 |
| [`SETTINGS-INFORMATION-ARCHITECTURE-2026-08-27.md`](SETTINGS-INFORMATION-ARCHITECTURE-2026-08-27.md) | 设置页信息架构与分组归属。 | 决定新设置放哪一页时。 |
| [`SETTINGS-REDESIGN-IMPLEMENTATION-LOG.md`](SETTINGS-REDESIGN-IMPLEMENTATION-LOG.md) | 设置与菜单重构实现记录。 | 查菜单/设置实现结构时。 |
| [`SETTINGS-REDESIGN-Q4-CLASSIFICATION-RESEARCH.md`](SETTINGS-REDESIGN-Q4-CLASSIFICATION-RESEARCH.md) | 侧栏能力域划分调研。 | 讨论新增一级域时。 |
| [`SETTINGS-REDESIGN-Q6-Q7-DOMAIN-LAYOUT-DECISION.md`](SETTINGS-REDESIGN-Q6-Q7-DOMAIN-LAYOUT-DECISION.md) | 能力域布局讨论稿。 | 讨论域边界时。 |
| [`SETTINGS-REDESIGN-Q5-OTTY-%43ODEX-VISUAL-RESEARCH.md`](SETTINGS-REDESIGN-Q5-OTTY-%43ODEX-VISUAL-RESEARCH.md) | 设置窗口视觉调研。 | 参考视觉模式时。 |
| [`SETTINGS-REPORT-PROBABILITY-2026-09-10.md`](SETTINGS-REPORT-PROBABILITY-2026-09-10.md) | 汇报概率门设置变更记录。 | 调整汇报概率门时。 |
| [`CONTEXT-MENU-RESEARCH-AND-REFACTOR-2026-08-25.md`](CONTEXT-MENU-RESEARCH-AND-REFACTOR-2026-08-25.md) | 右键菜单调研与重构记录。 | 改右键菜单结构时。 |
| [`PET-STATE-MACHINE-AND-REPETITION-2026-09-02.md`](PET-STATE-MACHINE-AND-REPETITION-2026-09-02.md) | 桌宠状态机与重复检测说明。 | 改状态/动画/提醒时。 |
| [`PERSONA-PHRASES-PRESET-STORAGE-2026-09-08.md`](PERSONA-PHRASES-PRESET-STORAGE-2026-09-08.md) | 台词预设存储与加载架构。 | 改台词预设/语感语义时。 |
| [`PERSONA-TEMPLATE-FIELD-ALIGNMENT-2026-09-05.md`](PERSONA-TEMPLATE-FIELD-ALIGNMENT-2026-09-05.md) | 台词模板变量契约。 | 新增/重命名模板变量时。 |
| [`PROACTIVE_SCREEN_PLAN.md`](PROACTIVE_SCREEN_PLAN.md) | 主动识屏设计方案。 | 追溯识屏设计依据时。 |
| [`PROACTIVE_SCREEN_IMPLEMENTATION_MANUAL.md`](PROACTIVE_SCREEN_IMPLEMENTATION_MANUAL.md) | 主动识屏实施手册。 | 查原文验收项时。 |
| [`issue-draft-主动识屏v420.md`](issue-draft-主动识屏v420.md) | 主动识屏永不触发缺陷记录。 | 排查识屏不触发时。 |
| [`ISSUE-111-WINDOWS-SESSION-END-FFMPEG-2026-09-12.md`](ISSUE-111-WINDOWS-SESSION-END-FFMPEG-2026-09-12.md) | Windows 关机/注销派生 ffmpeg 崩溃与会话结束冻结闸门。 | 改 ffmpeg 派生/关机路径时。 |
| [`ISSUE-EDGE-TTS-VOICE-DEPRECATION-2026-09-22.md`](ISSUE-EDGE-TTS-VOICE-DEPRECATION-2026-09-22.md) | edge 合成无声音事故档案。 | 改语音报时合成/缓存路径时。 |
| [`CHAT-BACKGROUND-DISPLAY-2026-08-27.md`](CHAT-BACKGROUND-DISPLAY-2026-08-27.md) | 对话背景显示调整记录。 | 改对话窗口背景时。 |
| [`grill-2026-08-21-ai-chat.md`](grill-2026-08-21-ai-chat.md) | AI 对话需求对齐记录。 | 质疑聊天窗口设计时。 |
| [`AGENT_LINK_PROTOCOL.md`](AGENT_LINK_PROTOCOL.md) | Agent 联动事件协议与扩展指南。 | 接入新 Agent 或改事件归一时。 |
| [`AGENT_LINK_LIVE_TEST.md`](AGENT_LINK_LIVE_TEST.md) | Agent 联动实机测试步骤。 | 复跑联动端到端时。 |
| [`DSH-BRIDGE-PET-EVENT-CONTRACT-2026-09-02.md`](DSH-BRIDGE-PET-EVENT-CONTRACT-2026-09-02.md) | Agent 适配器到桌宠的事件契约。 | 修改适配器或复用状态处理时。 |
| [`DSH-HUMAN-REQUEST-RESEARCH-2026-09-02.md`](DSH-HUMAN-REQUEST-RESEARCH-2026-09-02.md) | DSH 人工请求事件调研。 | 调整审批/提问识别时。 |
| [`DSH-REQUEST-EVENT-CATALOG.md`](DSH-REQUEST-EVENT-CATALOG.md) | DSH human-request 事件速查表。 | 需要精确 wire frame 字段时。 |
| [`ISLAND-SEGMENTS-EXTENSION.md`](ISLAND-SEGMENTS-EXTENSION.md) | 灵动岛第三方段扩展契约（旧仓保留代码）。 | 改灵动岛段注册面时。 |
| [`QT-LIFECYCLE-FULL-SUITE-STABILIZATION-2026-09.md`](QT-LIFECYCLE-FULL-SUITE-STABILIZATION-2026-09.md) | Qt 生命周期与全量套件稳定性记录。 | 出现原生崩溃或改窗口/气泡 teardown 时。 |
| [`PR-MERGE-LESSONS-2026-09-12.md`](PR-MERGE-LESSONS-2026-09-12.md) | PR 合并教训与时序测试纪律。 | 合并 PR 前。 |
| [`UPSTREAM-INTEGRATION-2026-08-26.md`](UPSTREAM-INTEGRATION-2026-08-26.md) | 上游同步记录。 | 追溯上游集成时。 |
| [`OPEN-SOURCE-HARNESS-RISK-RESEARCH.md`](OPEN-SOURCE-HARNESS-RISK-RESEARCH.md) | 开源 Harness 风险调研。 | 评估外部 harness 风险时。 |
| [`agents/domain.md`](agents/domain.md) | 领域文档与 ADR 布局约定。 | 写领域文档/ADR 时。 |
| [`agents/handoff.md`](agents/handoff.md) | 未完成多任务工作交接约定。 | 结束/恢复 `.scratch/<feature>/HANDOFF.md` 工作时。 |
| [`agents/issue-tracker.md`](agents/issue-tracker.md) | 本地 Markdown issue/规格约定。 | 建 issue/规格时。 |
| [`agents/triage-labels.md`](agents/triage-labels.md) | 本地 triage 五态标签。 | 给 issue 打标签时。 |
| [`plugin-phase-01-foundation/`](plugin-phase-01-foundation/) ～ `plugin-phase-07-release/`、[`plugin-roadmap/`](plugin-roadmap/) | 旧仓插件阶段设计档案（不随本版 UI 启用）。 | 追溯插件路线设计时。 |

---

## 历史归档（`docs/history/`）

旧仓 `dsh-pet-voice`（基于 `MerZlin/dsh-pet-indesktop` v4.4.0 快照）的 PR 报告、架构审计、验收记录、
发布稿与阶段交接文档全部归档至此，内容保持当时原样（其中的旧仓库名、版本 4.x/1.0.2、旧路径不再逐条重写）。
入口说明见 [`history/README.md`](history/README.md)。

<details>
<summary>归档文件清单（共 147 份）</summary>

- `ACCEPTANCE-VOICE-PHASE5-6-2026-12-17.md`
- `ACCEPTANCE_TESTS.md`
- `ARCHITECTURE-AUDIT-2026-12-18.md`
- `BUGFIX-AND-FEATURES-2026-08-24.md`
- `BUILD_ARTIFACTS-2026-08-22.md`
- `CHANGELOG-ARCHIVE-2026-10.md`
- `CHANGELOG-DEV-SINCE-v4.1.0-2026-09-09.md`
- `HANDOVER_2026-09.md`
- `OPTIMIZATION_CHECKLIST.md`
- `PR-REPORT-ANDROID-PET-2026-10-15.md`
- `PR-REPORT-ANDROID-PET-MODULES-PERF-2026-10-15.md`
- `PR-REPORT-ARCHITECTURE-FAIR-COMPARISON-2026-09-26.md`
- `PR-REPORT-ASSET-ARCH-LOSSLESS-2026-10-19.md`
- `PR-REPORT-BASELINE-REPAIR-2026-12-17.md`
- `PR-REPORT-BUBBLE-ON-TOP-2026-10-13.md`
- `PR-REPORT-CHAT-GLOBAL-MEMORY-2026-10-22.md`
- `PR-REPORT-CHAT-HISTORY-PAGING-2026-10-21.md`
- `PR-REPORT-CHAT-MARKDOWN-2026-10-12.md`
- `PR-REPORT-CHAT-REPLY-VOICE-2026-10-20.md`
- `PR-REPORT-CHAT-THINKING-WEB-SEARCH-2026-10-12.md`
- `PR-REPORT-CHAT-TIME-AWARENESS-2026-10-12.md`
- `PR-REPORT-CHAT-TIMELINE-BOTTOM-BLANK-2026-10-12.md`
- `PR-REPORT-CHAT-WINDOW-LIFECYCLE-2026-10-22.md`
- `PR-REPORT-CROSS-SCREEN-CORRIDOR-2026-10-22.md`
- `PR-REPORT-CROSS-SCREEN-THROW-2026-10-21.md`
- `PR-REPORT-CURSOR-PASSTHROUGH-2026-10-15.md`
- `PR-REPORT-DESKTOP-431-2026-10-16.md`
- `PR-REPORT-DIVINATION-2026-10-17.md`
- `PR-REPORT-EDGE-TTS-PROXY-2026-10-13.md`
- `PR-REPORT-FEATURE-MODULES-2026-10-21.md`
- `PR-REPORT-FESTIVAL-REMINDER-2026-09-16.md`
- `PR-REPORT-FIREFOX-MEDIA-SESSION-2026-10-20.md`
- `PR-REPORT-FLIGHT-BEH-BATCH-2026-09-27.md`
- `PR-REPORT-FRAMESEQ-ALPHA-FLOOR-2026-10-16.md`
- `PR-REPORT-FRAMESEQ-NO-CONSOLE-2026-10-12.md`
- `PR-REPORT-FRAMESEQ-V3-PIPELINE-2026-09-29.md`
- `PR-REPORT-FULL-REVIEW-FIXES-2026-10-03.md`
- `PR-REPORT-GAME-FPS-2026-10-11.md`
- `PR-REPORT-GATES-2026-09-10.md`
- `PR-REPORT-GUI-IDLE-JANK-2026-09-29.md`
- `PR-REPORT-HARNESS-DUAL-TARGET-2026-10-06.md`
- `PR-REPORT-HARNESS-OWNERSHIP-2026-09-29.md`
- `PR-REPORT-HARNESS-SERVICE-TARGET-2026-10-06.md`
- `PR-REPORT-HDR-CAPTURE-2026-10-14.md`
- `PR-REPORT-HERMES-PET-BRIDGE-2026-10-17.md`
- `PR-REPORT-INPUT-GRAB-RELEASE-2026-10-17.md`
- `PR-REPORT-ISLAND-HIDDEN-CHAT-DEADLOCK-2026-09-23.md`
- `PR-REPORT-ISLAND-HOVER-OSCILLATION-2026-10-13.md`
- `PR-REPORT-ISLAND-P1-SEGMENT-REDESIGN-2026-10-07.md`
- `PR-REPORT-ISLAND-P2P3-VISUAL-EXTENSION-2026-10-07.md`
- `PR-REPORT-ISLAND-RESHOW-NOCHAT-2026-09-23.md`
- `PR-REPORT-ISLAND-TOPMOST-2026-09-29.md`
- `PR-REPORT-ISSUE-172-NETWORK-INFO-2026-10-07.md`
- `PR-REPORT-ISSUE-186-TRAY-MENU-2026-09-23.md`
- `PR-REPORT-ISSUE-191-CHAT-BOTTOM-BLANK-2026-10-07.md`
- `PR-REPORT-ISSUE-208-QUIET-MODE-2026-10-07.md`
- `PR-REPORT-ISSUE-209-WEATHER-2026-10-07.md`
- `PR-REPORT-ISSUE-210-MEMORY-TRIM-2026-10-07.md`
- `PR-REPORT-ISSUE-211-TEST-FIXES-2026-10-07.md`
- `PR-REPORT-ISSUE-216-BALANCE-SUBTITLE-2026-10-07.md`
- `PR-REPORT-ISSUE-216-WORD-WRAPPING-2026-10-21.md`
- `PR-REPORT-ISSUE-219-DROP-GRAVITY-2026-10-07.md`
- `PR-REPORT-ISSUE-220-RESET-DEFAULTS-2026-10-07.md`
- `PR-REPORT-ISSUE-221-MENU-CLOSE-GROUP-2026-10-07.md`
- `PR-REPORT-ISSUE-228-BILI-LYRICS-2026-10-07.md`
- `PR-REPORT-JINGWA-EGG-2026-10-15.md`
- `PR-REPORT-LEGACY-MENU-RETIREMENT-2026-10-08.md`
- `PR-REPORT-LOCAL-WIP-BATCH-2026-09-22.md`
- `PR-REPORT-LYRIC-AGENT-PRIORITY-2026-10-17.md`
- `PR-REPORT-MACOS-DESKTOP-2026-10-21.md`
- `PR-REPORT-MACOS-IME-FOCUS-2026-10-21.md`
- `PR-REPORT-MACOS-SPACES-2026-10-21.md`
- `PR-REPORT-MEMORY-DIET-SINGLE-PET-2026-09-24.md`
- `PR-REPORT-MEMORY-POLLING-BATCH-2026-09-29.md`
- `PR-REPORT-MODULE-DIRS-2026-10-21.md`
- `PR-REPORT-MUSIC-LYRIC-SYSTEM-PROXY-2026-09-22.md`
- `PR-REPORT-MUSIC-MULTI-ARTIST-2026-10-15.md`
- `PR-REPORT-MUSIC-PLAYER-PATHS-2026-09-22.md`
- `PR-REPORT-MUSIC-PLAYER-PATHS-2026-10-16.md`
- `PR-REPORT-NOW-PLAYING-LOOP-2026-10-14.md`
- `PR-REPORT-ONLINE-UPDATE-2026-09-24.md`
- `PR-REPORT-OVERLAY-MACOS-DEACTIVATE-2026-10-15.md`
- `PR-REPORT-OVERLAY-MENU-PARITY-2026-09-24.md`
- `PR-REPORT-OVERLAY-REGRESSION-FIXES-2026-09-24.md`
- `PR-REPORT-OVERLAY-REVIEW-FIXES-2026-09-24.md`
- `PR-REPORT-PACKAGING-KEYRING-NOTICES-2026-10-17.md`
- `PR-REPORT-PER-PET-MULTISCREEN-2026-10-16.md`
- `PR-REPORT-PERF-ISLAND-CONSOLIDATED-2026-09-23.md`
- `PR-REPORT-PHASE4-4-RETIRE-MULTIPROCESS-2026-09-23.md`
- `PR-REPORT-POST-INTEGRATION-REVIEW-FIXES-2026-10-12.md`
- `PR-REPORT-PR76-2026-09-10.md`
- `PR-REPORT-PRODUCT-INTEGRATION-2026-10-11.md`
- `PR-REPORT-QT-LIFECYCLE-CRASH-FAMILY-2026-10-04.md`
- `PR-REPORT-REFRESHRATE-REWIRE-2026-09-30.md`
- `PR-REPORT-RELEASE-CANDIDATE-DEPLOY-2026-10-08.md`
- `PR-REPORT-REVIEW-FIXES-2-2026-10-08.md`
- `PR-REPORT-REVIEW-FIXES-2026-10-08.md`
- `PR-REPORT-SCREEN-CAPTURE-P0-2026-10-14.md`
- `PR-REPORT-SELF-TALK-IMAGE-CHANCE-2026-09-20.md`
- `PR-REPORT-SELF-TALK-PRECACHE-2026-09-20.md`
- `PR-REPORT-SELF-TALK-VOICE-PRECACHE-2026-10-18.md`
- `PR-REPORT-SETTINGS-DIVINATION-TAB-2026-10-17.md`
- `PR-REPORT-SETTINGS-INTERACTION-TABS-2026-09-22.md`
- `PR-REPORT-SETTINGS-POLISH-2026-10-16.md`
- `PR-REPORT-SETTINGS-ROWS-TOPWINDOW-2026-10-13.md`
- `PR-REPORT-SHARED-MEDIA-LIBRARY-2026-09-29.md`
- `PR-REPORT-SINGLE-OVERLAY-WINDOW-2026-09-24.md`
- `PR-REPORT-SLOT-SCALE-ROLLBACK-2026-10-18.md`
- `PR-REPORT-SLOT0-SETTINGS-271-2026-10-15.md`
- `PR-REPORT-SMTC-MEDIA-TYPE-2026-10-06.md`
- `PR-REPORT-SODA-LYRICS-ROUTE-2026-10-16.md`
- `PR-REPORT-STALE-CLIP-PAUSE-FREEZE-2026-10-03.md`
- `PR-REPORT-STREAM-CAPTURE-PHASE-A-2026-10-07.md`
- `PR-REPORT-TASKBAR-TOPZORDER-2026-10-17.md`
- `PR-REPORT-THREE-PLATFORM-INPUT-2026-10-07.md`
- `PR-REPORT-THROWN-ISLAND-PUMP-2026-09-24.md`
- `PR-REPORT-TODO-VOICE-BROADCAST-2026-10-18.md`
- `PR-REPORT-TRAY-DEFER-SETTINGS-FEEDBACK-2026-10-07.md`
- `PR-REPORT-TTS-PROVIDERS-2026-10-14.md`
- `PR-REPORT-V4.3.4-CONSOLIDATED-2026-10-18.md`
- `PR-REPORT-VIRTUAL-DESKTOP-OVERLAY-2026-10-18.md`
- `PR-REPORT-VOICE-1.0.2-RELEASE-2026-12-17.md`
- `PR-REPORT-VOICE-CHIME-2026-09-15.md`
- `PR-REPORT-VOICE-CHIME-DAILY-QUOTES-2026-09-28.md`
- `PR-REPORT-VOICE-PHASE2-MIC-ASR-2026-12-17.md`
- `PR-REPORT-VOICE-PHASE3-OUTBOUND-2026-12-17.md`
- `PR-REPORT-VOICE-PHASE4-BARGE-IN-2026-12-17.md`
- `PR-REPORT-VOICE-PHASE5-6-UI-SETTINGS-2026-12-17.md`
- `PR-REPORT-VOICE-QUIET-AND-CONSOLE-FIXES-2026-10-09.md`
- `PR-REPORT-VOICE-V1.0.2-COMPLETION-2026-12-18.md`
- `PR-REPORT-WINDOWS-PARITY-JANK-2026-09-27.md`
- `PR-REPORT-ZERO-PET-NOTICE-AND-SLOT0-MIGRATION-2026-10-16.md`
- `PR-REPORT-music-lyric-2026-09-16.md`
- `PR-REPORT-music-lyric-align-2026-09-22.md`
- `PR-REPORT-v4.4.0-CHAT-MEMORY-ROLEPLAY-2026-10-22.md`
- `PRODUCT-NEXT-STEPS-SPEC-2026-10-09.md`
- `PRODUCT-STATUS-2026-10-09.md`
- `PROJECT_HANDOFF.md`
- `RELEASE-v4.2.0.md`
- `RELEASE-v4.2.1.md`
- `RELEASE-v4.3.0.md`
- `RELEASE-v4.3.1.md`
- `RELEASE-v4.3.2.md`
- `RELEASE-v4.3.3.md`
- `RELEASE-v4.3.4.md`
- `RELEASE-v4.4.0.md`
- `SETTINGS-REDESIGN-UI-ACCEPTANCE.md`

</details>
