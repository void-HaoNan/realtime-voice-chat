# HANDOFF-PROMPT.md — 新仓接管入口（realtime-voice-chat）

> **唯一状态入口**：每批实际改动完成后回写本文件「当前进度」一节。其余文档描述能力时以代码与测试为准。
> 基线：新仓 `void-HaoNan/realtime-voice-chat`，版本 **v0.1.0**（2026-12-18 新仓重定位起点）。
> 代码继承自旧仓 `dsh-pet-voice`（1.0.2），其基线为上游 `MerZlin/dsh-pet-indesktop` v4.4.0 MIT 快照；
> 旧仓 PR 报告 / 审计 / 验收 / 发布稿已归档在 `docs/history/`，只作历史参考。

## 1. 项目定位

- **产品 = 实时语音聊天引擎**：麦 → 能量端点 → 流式 ASR → LLM 抢跑 → 分句 → 流式 TTS → 播放 → 打断 → 弹幕仲裁 → 多轮上下文。
- **桌宠（PySide6 悬浮窗 + 气泡字幕）是默认输出适配器**，不是产品本体；同一核心可被 headless 宿主复用。
- 面向个人桌面与直播场景：低延迟对话、可打断、能接入直播弹幕并按麦优先仲裁。

## 2. 架构边界（红线）

| 层 | 路径 | 约束 |
|---|---|---|
| 核心引擎 | `realtime_voice_chat/` | **只依赖 Python 标准库 + aiohttp（惰性导入）**；不 import `PySide6` / `pet.*`。Qt 调度器、聊天信号接线、密钥存储（`secrets` 协议）、配置与 provider 均由调用方注入。顶层保持轻 import。 |
| 桌宠适配器 | `pet/`（装配：`pet/voice_factory.py`；Qt 界面：`pet/voice_chat/settings_page.py`、`danmaku_login_dialog.py`） | PySide6/Qt 只存在于此；通过 `QtScheduler` / `qt_connect_chat` / `pet.tts_secrets` 注入核心。桌宠本体（动画、气泡、菜单、打包、更新）继续沿用上游框架。 |
| 设置 / 配置 | `pet/config.py`、`docs/SETTINGS-CHANGE-GATES.md` | 任何持久设置键须先登记准入/准出；密钥只进 keyring，不进 `config.json`。 |
| 打包 / 更新 | `packaging/`、`scripts/`、`pet/updater.py`、`update.json` | 仓库指向 `void-HaoNan/realtime-voice-chat`；版本唯一来源 `pet/__init__.py` 的 `__version__`（当前 `0.1.0`）。 |

**数据目录兼容**：`pet/config.py` 的 `APP_DIR_NAME` 仍为 `dsh-pet-standalone`（打包变体加后缀），这是历史数据目录名，**不要随仓库更名修改**，否则老用户升级后读不到 `config.json`、会话与语音缓存。

## 3. 行为定稿（不得擅改）

1. **麦绝对优先**：麦回合进行中，弹幕进入 pending 而非抢占。
2. **麦打断弹幕**：用户开口即取消当前弹幕回合，并把未消费弹幕收集进混合回复。
3. **弹幕相关性**：只回提问 / 互动 / 礼物 / 醒目留言，水弹幕不逐条回（批窗口按首条计时聚合去重，冷却 3000ms，默认批窗口 2000ms）。
4. **打断**：播放期能量阈 ×3、连续 200ms、尾 guard 300ms；打断即 `gen++` → 取消当前轮 → 重置播放 → 异步重臂 ASR。
5. **多轮上下文**：内存滚动窗口 12 轮 / 2000 字成对裁剪，**播出才入史**（被打断只记已播部分），人设 system prompt 恒在首位。
6. **主音量**：`pet_volume` 0–100 为 PCM 级缩放，不碰系统音量。
7. **外部服务边界**：已运行的 GPT-SoVITS / douyinLive 只作客户端使用，所有权不在本次启动时不接管、不杀；`bit` 不随包、不安装、不 logout。
8. **密钥红线**：豆包 / LLM / 弹幕 cookie 只进 keyring；不进日志、不进配置文件。

## 4. 工作纪律

- **文档先行**：改任何实际行为前先更新相关文档，改完立即回写；新文档必须按 `docs/INDEX.md` 规则登记并互链。
- **交付证据**：PR/功能批次报告写进 `docs/PR-REPORT-<主题>-<YYYY-MM-DD>.md`（模板 `docs/PR-REPORT-TEMPLATE.md`），必备「修改文件说明 / 性能分析 / 实机运行记录」三节；`tests/test_pr_report_discipline.py` 机器化校验。
- **测试**：核心纯逻辑用聚焦单测；Qt/线程/进程边界用真实事件循环与真实边界，不靠固定 sleep 赌时序；写时序测试用事件同步 + 宽预算。全量套件按批次跑（攒批制），推送前过 ruff + 全量 pytest + 受影响时序族高负载复跑。
- **禁止事项**：未经用户要求不做 `git commit` / `git push`；不擅自改动行为定稿；不删用户数据目录兼容名。
- **中文优先**：面向用户的文档与交接用中文；代码风格与相邻代码一致。

## 5. 文档入口

- `README.md` — 产品定位、架构图、快速开始（headless / 桌宠）、Provider、延迟实测、许可。
- `AGENTS.md` — 工程指南与 Context pointers。
- `docs/INDEX.md` — 全部活跃文档索引；`docs/history/README.md` — 旧仓历史归档说明与清单。
- 延迟/行为先例可查 `docs/history/`：阶段 2（麦+ASR）、阶段 3（出声链+TTFO 优化）、阶段 4（打断）、阶段 5+6（UI/设置/仲裁）、v1.0.2 开源发版与功能补全、2026-12-18 架构审计。

## 6. 当前进度（2026-12-18，新仓 v0.1.0 重定位）

- [x] 代码从旧仓拷入新仓（`pet/`、`assets/`、`resources/`、`scripts/`、`tests/`、`packaging/` 等）。
- [x] 品牌/文档/打包重定位 R2：新 `README.md`、版本号 `0.1.0`（`pet/__init__.py` / `packaging/dsh-pet.iss` / `update.json` / `scripts/build_character_pack.py` 默认 app_min）、updater `REPO=void-HaoNan/realtime-voice-chat`、`docs/history/` 归档与 `docs/INDEX.md` 重建、本接管入口重写、`AGENTS.md` 适配新仓、`LICENSE` 保留上游署名、`.gitignore` 核对。
- [ ] 架构拆分 R1（同批进行中）：核心 `realtime_voice_chat/` 与桌宠适配器 `pet/` 解耦、import 改线、适配器工厂与测试收口。
- [ ] 旧仓遗留可跟进项（见 `docs/history/ARCHITECTURE-AUDIT-2026-12-18.md` 与 v1.0.2 补全报告）：
  - `realtime_voice_chat/asr.py` 中 WebSocket `uid` 仍写 `"dsh-pet-voice"`（无行为影响，待与核心测一并改为 `"realtime-voice-chat"`）。
  - 根级旧仓设计文档（`ARCHITECTURE-DIRECTION.md`、`IMPLEMENTATION-BLUEPRINT.md`、`WORK-PACKAGES.md`、`GPT-SOVITS-安装指引.md`）未随代码拷入新仓；设置页「安装指引」按钮引用的 `GPT-SOVITS-安装指引.md` 需补回根目录（`tests/test_voice_chat_hwprobe_wiring.py` 校验路径存在性）。
  - `THIRD_PARTY_NOTICES.md` 未拷入新仓（`.gitignore` 与 docs 仍提及它），需要时从旧仓补入。
  - 本地 ASR（qwen3/whisper）尚未接入；首句音频缓存、真 AEC+VAP 等为后续路线。
