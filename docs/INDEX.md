# 文档索引

文档已合并精简：**活跃文档只保留下面这些**；其余历史/研究/旧计划/详细报告全部归档在
[`history/`](history/README.md)，只作追溯。

新文档入场规则：优先把内容补进现有活跃文档，不再新建平行文档；确需新建时在本文登记并互链。
历史材料放 `docs/history/archive/` 或 `docs/history/reports/`。

## 根级入口

| 文档 | 内容 | 何时必读 |
|---|---|---|
| [`../README.md`](../README.md) | 项目说明：语音引擎定位、架构、快速开始、Provider、许可与上游署名。 | 第一次接触项目。 |
| [`../HANDOFF-PROMPT.md`](../HANDOFF-PROMPT.md) | **唯一状态与交接入口**：当前进度（Step 1–3 已完成/待实机复验）、主线方向、下一步、坑位、活跃文档。 | 接手/继续开发第一份必读；每批改动后回写。 |
| [`../AGENTS.md`](../AGENTS.md) | 工程指南：核心红线、行为不变量、文档/证据/CI 纪律、验证流程与测试分层。 | 提交任何代码前。 |
| [`../CONTEXT.md`](../CONTEXT.md) | 桌宠体验领域词表（设置/菜单/Overlay 等共享语义）。 | 改设置/菜单/交互语义前。 |
| [`../LOCAL-ASR-安装指引.md`](../LOCAL-ASR-安装指引.md) | 本地 faster-whisper / Qwen3-ASR 安装、模型目录、状态含义。 | 排查本地识别缺组件/模型/启动时。 |
| [`../GPT-SOVITS-安装指引.md`](../GPT-SOVITS-安装指引.md) | 本地 GPT-SoVITS 服务目录、权重、参考音频与 API 配置。 | 配置/排查本地语音合成时。 |
| [`../THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md) | 第三方组件、模型与素材许可声明。 | 分发/修改许可/合规时。 |
| [`../PRIVACY.md`](../PRIVACY.md) | 功能×外发数据×接收方×触发条件；零遥测、本地日志与投诉渠道。 | 打包/分发/隐私合规时。 |
| [`../TRADEMARK.md`](../TRADEMARK.md) | MIT 代码许可与品牌/名称/图标/素材/私有插件授权边界。 | 发布/改名/品牌使用时。 |
| [`../THIRD_PARTY_BUNDLE.md`](../THIRD_PARTY_BUNDLE.md) | 随包第三方组件、模型、素材许可清单与不随核心分发边界。 | 构建产物审核/合规时。 |

## 核心文档

| 文档 | 内容 | 何时必读 |
|---|---|---|
| [`OPTIMIZATION-PLAN-2026-12-19.md`](OPTIMIZATION-PLAN-2026-12-19.md) | **唯一主线方案**：用户全部定稿决策、架构/数据流/模块边界、语音/记忆/直播插件/服务包/向导/更新/打包分阶段 Ticket、验收指标、兼容与风险、参考来源。 | 任何实施/排期/方向判断前必读。 |
| [`ONEDIR_PACKAGING.md`](ONEDIR_PACKAGING.md) | **打包/服务包/更新/发布与商业化**：三端 onedir、hidden-import 与 verify_bundle_runtime 门禁、语音服务包（manifest/packs index/下载确认/续传/回滚/离线导入/build_service_packs.ps1）、三通道更新、下载源方案、7 天试用/买断/兼容矩阵、素材包发布。 | 改构建脚本、打包、服务包、更新器、发布/授权流程前必读。 |
| [`SETTINGS-CHANGE-GATES.md`](SETTINGS-CHANGE-GATES.md) | **设置准入 / 新模块接入 / 设置边界**：配置键四处同步、features 登记、联动/热生效、测试、打包与文档清单；侧栏域职责；本轮新增设置与 keyring；说明文字不裁切口径。 | 新增/移动/修改任何设置、配置键、功能模块或设置页 UI 前必读。 |
| [`DEV-HANDOVER.md`](DEV-HANDOVER.md) | 开发与交付流程：文档先行、聚焦红→绿、用户实机确认后攒批门禁、测试/环境命令、三证据纪律、CI 成本与归档规则。 | 开始开发/写报告/跑门禁前必读。 |
| [`PR-REPORT-TEMPLATE.md`](PR-REPORT-TEMPLATE.md) | 交付证据模板（修改文件说明 / 性能分析 / 实机运行记录）。 | 写任何 PR/功能批次报告前。 |
| [`PR-REPORT-2026-12-19.md`](PR-REPORT-2026-12-19.md) | 2026-12-18～19 全部批次合并交付证据：设置/ASR 重构、清理与旧 TTS 退役、集群审计修复、Step 1–3、设置说明不裁切修复、文档合并；原始分报告在 `docs/history/reports/`。 | 复核本轮范围、实测数字与验证记录时。 |

## 保留的技术参考

| 文档 | 内容 | 何时必读 |
|---|---|---|
| [`ADDING-A-TTS-PROVIDER.md`](ADDING-A-TTS-PROVIDER.md) | 新增 TTS provider（`pet/tts` 注册表与语音对话流式 provider）。 | 接入新 TTS 或排查 TTS 后端时。 |
| [`AGENT_LINK_PROTOCOL.md`](AGENT_LINK_PROTOCOL.md) | Agent 联动 JSONL 协议与事件字段。 | 改 Agent 联动/桥接时。 |
| [`DSH-REQUEST-EVENT-CATALOG.md`](DSH-REQUEST-EVENT-CATALOG.md) | DSH 请求事件目录与本地有界提示语义。 | 改 DSH 联动事件时。 |
| [`NETWORK-PROXY-AND-VPN-2026-09-22.md`](NETWORK-PROXY-AND-VPN-2026-09-22.md) | 联网与系统代理/VPN 分流口径（TTS/弹幕/更新/对话/本地服务）。 | 改任何联网请求或排查代理问题时。 |
| [`WINDOW_PY_SPLIT_GUIDE.md`](WINDOW_PY_SPLIT_GUIDE.md) | 桌宠窗口拆分/控制器组织约定。 | 改 `pet/window.py` 或新增控制器前。 |

## Agent 约定与历史

| 文档 | 内容 |
|---|---|
| [`agents/issue-tracker.md`](agents/issue-tracker.md) / [`agents/triage-labels.md`](agents/triage-labels.md) / [`agents/domain.md`](agents/domain.md) / [`agents/handoff.md`](agents/handoff.md) | Agent 本地任务单、状态标签、领域文档与功能交接约定。 |
| [`history/README.md`](history/README.md) | 历史与归档说明：`history/reports/`（原始 PR/审计报告）、`history/archive/`（旧文档/研究/旧插件计划/旧根级规划/截图）。 |
