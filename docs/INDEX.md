# 文档索引

本仓库只保留**现行文档**。改代码或界面之前先读本索引里对应的文档；过期内容直接原地更新，不新增历史文档。

## 根目录

| 文档 | 内容 | 何时必读 |
|---|---|---|
| [README.md](../README.md) | 项目定位、快速开始、架构、设置速览、全局快捷键、隐私与打包入口。 | 第一次接触项目。 |
| [AGENTS.md](../AGENTS.md) | 工程指南：核心红线、模块边界（语音上下文/时间、统一记忆策略与向量召回、聊天安全与重试、插件提案/事件/状态互操作）、行为不变量、设计/文档入口、测试与验证纪律。 | 改任何代码前。 |
| [CONTEXT.md](../CONTEXT.md) | 桌宠体验领域词表（设置/菜单/气泡/Overlay 等共享语义）。 | 改设置/菜单/交互语义前。 |
| [LOCAL-ASR-安装指引.md](../LOCAL-ASR-安装指引.md) | 本地 faster-whisper / Qwen3-ASR 安装、模型目录与状态含义。 | 排查本地识别组件/模型/启动时。 |
| [GPT-SOVITS-安装指引.md](../GPT-SOVITS-安装指引.md) | 本地 GPT-SoVITS 服务目录、权重、参考音频与接口配置。 | 配置/排查本地语音合成时。 |
| [PRIVACY.md](../PRIVACY.md) | 功能×外发数据×接收方×触发条件（含联网搜索与插件弹幕进 LLM/本机记忆边界）；零遥测、重定向与凭据保护、本地日志。 | 打包/分发/隐私合规时。 |
| [TRADEMARK.md](../TRADEMARK.md) | MIT 代码许可与品牌/名称/图标/素材/插件授权边界。 | 发布/改名/品牌使用时。 |
| [THIRD_PARTY_BUNDLE.md](../THIRD_PARTY_BUNDLE.md) | 随包第三方组件、模型、素材许可清单与不随核心分发边界。 | 构建产物审核/合规时。 |
| [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) | 第三方组件、模型与素材许可声明。 | 分发/修改许可/合规时。 |
| [LICENSE](../LICENSE) | 项目代码许可。 | 分发时。 |

## docs/

| 文档 | 内容 | 何时必读 |
|---|---|---|
| [DESIGN-SPEC.html](DESIGN-SPEC.html) | **UI 设计规范**：深浅色 token、字号/间距/圆角/控件/动效，以及首次向导、气泡、设置窗口的交互与版式基线。代码侧 token 源为 `pet/ui_tokens.py` 与 `pet/settings_theme_qss.py`。 | 改任何界面/视觉/动效前。 |
| [SETTINGS-CHANGE-GATES.md](SETTINGS-CHANGE-GATES.md) | 设置准入、侧栏域职责边界、配置键规则、行与浮层布局口径、测试入口与准出。 | 新增/移动/修改任何设置行、配置键或功能模块前。 |
| [ONEDIR_PACKAGING.md](ONEDIR_PACKAGING.md) | 三端 onedir、资源与合规随包、hidden-import 与产物门禁、本地语音组件分发、应用/插件更新、安装器与发布命令。 | 改构建脚本、打包、更新器、发布/合规前。 |
| [ADDING-A-TTS-PROVIDER.md](ADDING-A-TTS-PROVIDER.md) | 新增 TTS provider（`pet/tts` 注册表与语音对话流式 provider）。 | 接入新 TTS 或排查 TTS 后端时。 |
| [AGENT_LINK_PROTOCOL.md](AGENT_LINK_PROTOCOL.md) | Agent 联动 JSONL 协议与事件字段。 | 改 Agent 联动/桥接时。 |
| [DSH-REQUEST-EVENT-CATALOG.md](DSH-REQUEST-EVENT-CATALOG.md) | DSH 请求事件目录与本地有界提示语义。 | 改 DSH 联动事件时。 |
| [NETWORK-PROXY-AND-VPN-2026-09-22.md](NETWORK-PROXY-AND-VPN-2026-09-22.md) | 联网与系统代理/VPN 分流口径（对话/联网搜索/TTS/更新/模型下载/本地服务；历史实测已标注归档）。 | 改任何联网请求或排查代理问题时。 |
| [WINDOW_PY_SPLIT_GUIDE.md](WINDOW_PY_SPLIT_GUIDE.md) | 桌宠窗口拆分/控制器组织约定。 | 改 `pet/window.py` 或新增控制器前。 |
