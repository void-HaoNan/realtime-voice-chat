# 交接文档 — realtime-voice-chat（唯一接管入口）

> 给接手智能体：读完本文即可无缝接管。本文是状态唯一入口，每次改动后回写。
> 最后更新：2026-12-18 10:25（第三批已提交 46e2271；设置页/桌宠设置体系 + 本地语音转写 + 统一模型 API + 报时 TTS 迁移完成并已过全量/聚焦门禁，已提交 7589ff0）。

## 一、项目定位（用户定稿，不得擅改）

**产品是实时语音聊天引擎，桌宠只是输出形象。** 核心链路：
麦 → 能量端点(160/450ms) → 流式 ASR → LLM 抢跑(投机 pending 轮) → 奈飞口径分句(32字) → 流式 TTS → waveOut 播放 → 打断(barge-in) → 弹幕仲裁 → 多轮上下文 → 相关性筛选。

- 新仓 `void-HaoNan/realtime-voice-chat`（公开 MIT）取代旧仓 `void-HaoNan/dsh-pet-voice`（**待用户确认后删除**）。
- 基于上游 MerZlin/dsh-pet-indesktop v4.4.0 MIT 快照；字幕切分参考 D:\AI-video；语感参考 aigengtu.com/persona；抖音弹幕经 jwwsjlm/douyinLive（MIT）。
- 版本 **v0.1.0**（新项目诚实起步；`pet/__init__.py` 唯一来源）。

## 二、架构

```
realtime_voice_chat/   核心包：只依赖 stdlib + aiohttp，Qt-free
  ├─ scheduler/connect_chat/secrets 三协议注入（宿主提供 Qt 实现）
  ├─ mic/endpoint/asr/tts/player/barge_in/arbiter/relevance/context
  ├─ danmaku_source(B站轻客户端+抖音DouyinAdapter)/danmaku_login(bit扫码)/
  │  douyinlive_service/cli_install(一键安装)/tts_service/hwprobe
  └─ service.py 编排器（非 QObject，注入 scheduler 泵）
pet/                   桌宠输出适配器（PySide6）
  ├─ voice_factory.py 装配入口（QtScheduler/qt_connect_chat/密钥/双ChatService）
  ├─ voice_chat/settings_page.py + danmaku_login_dialog.py（Qt 设置/扫码界面）
  ├─ settings_voice_chat_domain.py（独立侧边栏域「语音对话」：只放行为行）
  ├─ settings_model_api.py（新增「模型与 API」域：对话模型/思考联网/视觉/生成参数/语音识别/语音合成）
  ├─ asr_status_banner.py / voice_setup_dialog.py（本地识别状态条 + 缺项主动引导弹窗）
  └─ app.py AppShell（启停/外部配置双挂钩/气泡缝/音量/通知）
```

- 核心红线：**不 import PySide6/pet.***；宿主特性全注入。
- 数据目录沿用 `dsh-pet-standalone`（历史名，不改以免丢用户数据）；密钥在 keyring（voice_chat/llm_key、doubao_key、danmaku_cookie、douyin_account_id）。
- 行为不变量（AGENTS.md）：**麦绝对优先**、麦打断弹幕、混合回复、相关性筛选+限流。

## 三、当前状态

### 已完成（提交链，master HEAD 045b668）
- `03d0009` 新仓迁移：核心抽取 Qt-free + 桌宠降适配器 + 品牌 v0.1.0 + README + 147 历史文档归档 docs/history/。
- `179df21` UX overhaul：设置平台驱动分离/删 cookie 冗余/账号区(徽章+更换退出确认)/一键安装(下载校验进度重试)/房间号分键/共用节奏区/四态徽章/文案去黑话/一键不吞编辑/破坏动作确认（13 缺陷全修，参考 AI-video）。
- `068623c` 永久关循环 GC（缓解 Qt 析构竞态堆腐蚀）。
- `6279853` 测试分层（快门禁 `pytest -m core` 158 例 6s）+ 验证流程改用户实测先行。
- `045b668` **关闭语音服务卡死根治**：waveOutReset(GUI) 与 waveOutWrite(播放线程) 并发死锁 → StreamPlayer RLock 串行化。

### 上一批（S1/S2，已提交 `825b7f2`/`8aa9d76`/`ae34faf`）
- S1 启动编排器 + 右下角状态弹窗、S2 来源区分/danmaku_speak/status/on_error 缝、app.py wiring 均已完成并提交；旧交接文中「未提交/主代理待接」为历史记录。
- 2026-12-18 集群审计（123 子代理逐行审查全仓）发现的核心缺陷与修复批：见 `docs/PR-REPORT-CLUSTER-AUDIT-FIX-2026-12-18.md`（工作区修改，未提交）。

### 进行中（集群审计修复批，未提交）
- 已修：核心语音（ASR 异步建连/会话令牌、打断关闭播放期屏蔽、状态回落、零音频收尾、预录去重、播放线程停启、TTS 流关闭、HistoryWriter 收口）；设置/启动（LLM 密钥入口、danmaku_speak 行、人设单真源、B站换号/logout 语义、异步状态查询、启动编排器语义、签名补齐、自动本地 TTS/预热）；外部服务/安装安全（代次 token、checksum 不信镜像、zip 路径段校验）；桌宠窗口/气泡/提醒/指令通道/槽迁移/HDR/变调/主动识屏/harness/chat 生命周期/agent_link 安全；测试治理与 packs-index 更新。
- 已验证：ruff 全绿；JS 桥接 8/8；全量 Python 4 个独立进程分块 8010 passed / 82 skipped / 0 failed（单进程跑到 84% 触发既有 Qt 0xc0000374，已按已知环境性处理）；PR 报告已写入 docs/PR-REPORT-CLUSTER-AUDIT-FIX-2026-12-18.md。
- 第二批集群修复（WP13–WP21，已追加 PR 报告第二轮）：核心弹幕/仲裁/本地 TTS 代理、报时/自语、经典聊天设置/会话存储/Provider、截屏/视觉、配置/功能/热键/槽配置、设置对话框/编辑页、Overlay/提醒/气泡、更新/角色包/缓存/帧序列、应用杂项/平台收口；全量 4 分块 8169 passed / 82 skipped / 0 failed，ruff/编译全绿。
- **设置页/桌宠设置体系重构（2026-12-18 新）**：侧栏新增「模型与 API」域集中全部模型 API 与服务配置（对话模型/深度思考与联网/视觉/生成参数/语音识别/语音合成）；「AI 与对话」只留人设/场景/通知/朗读/外观/记忆，「语音对话」只留行为行，「语音报时」只留报时行为并共享语音合成引擎；移除重复的语音 LLM Key / 人设 / 旧 TTS 后端入口；托盘/旧经典 AI 设置入口改跳现代设置；弹幕登录只留扫码（移除手动粘贴 Cookie 文案）。
- **本地语音转写服务**：新增 `realtime_voice_chat/asr_service.py`（LocalAsrServiceManager：未安装/模型未下载/未启动/启动中/运行中/检测失败 + 原因、模型自动发现可复用 AIVideoStudio 缓存、只管理自有进程）、`asr_worker.py`（随包 HTTP worker，`--local-asr-service` 早分流）、`LocalWhisperAsr`；`faster-whisper` 进入 requirements/构建收集；`LOCAL-ASR-安装指引.md`。
- **缺项主动弹窗**：新增 `pet/voice_setup_dialog.py`（缺模型 Key/豆包 Key/本地识别未安装·模型未下载·未启动·检测失败/GPT-SoVITS 缺目录或缺参考音频/启动错误，逐项给原因与去设置/安装指引/下载模型按钮）；启动编排增加 `asr` 步；`app.py` 启动/构建失败/错误通知命中缺项时主动弹出。
- **报时 TTS 迁移**：`pet/tts` 只注册豆包与 GPT-SoVITS；语音报时/节日提醒/回复朗读共用 `voice_chat_tts_*` 引擎配置与共享 `voice_chat/doubao_key`；旧 `edge/mimo/sapi` 配置值自动迁移到豆包，旧后端入口移除。
- 第三批集群清理（WP22–WP30，已追加 PR 报告第三轮）：Agent 事件协议/模型访问、聊天朗读/搜索/记忆、精灵/动画/覆盖层、设置控件/音效/杂项、WebM/帧序列/素材库、多窗/Overlay/窗口/通知、截屏/主动识屏/安静、设置指南/主题/节日/抽签/功能激活、假通过测试治理；4 分块 8361 passed / 83 skipped，10 例集成失败已修复并聚焦复测 113 passed / 1 skipped，ruff/编译全绿。
- 待收口：用户本人实测验收 → 时序族×3 与构建发版（沿用下方收口序列）。

### 待办（收口序列）
1. 集群审计修复批：全量门禁通过 + 用户本人实测确认。
2. **用户本人实测验收**（流程硬要求：实测先行，避免返工）。
3. 验收 OK → 统一全量门禁（GC 已永久关 + test_chat_themes 隔离单跑）+ 族×3（空载，勿与门禁并发）+ ruff。
4. 构建 onedir + 便携 zip（frameseq 门需先 `tools/convert_frameseq.py --character shenshen --include random,events`；PyInstaller 6.22.3 已装旧 venv）。
5. 安装冒烟 → 首推 origin master + tag v0.1.0 + GitHub Release（远程仓已建，**尚无任何推送**）。
6. **跟用户单独确认后删旧仓 dsh-pet-voice**（不可逆外部动作）。

## 四、环境与运行

- 仓库：`D:\Users\21903\Documents\realtime-voice-chat`（新）；旧仓 `D:\Users\21903\Documents\dsh-pet-indesktop`（待删）。
- **新仓无 .venv**：用旧仓解释器 `D:\Users\21903\Documents\dsh-pet-indesktop\.venv\Scripts\python.exe`（Python 3.12.10，含 PySide6/aiohttp/PyInstaller/py-spy/pytest-xdist），跑测试设 `PYTHONPATH=新仓根`（**Windows 路径**，Git Bash 的 /d/ 路径 Python 不认）+ `QT_QPA_PLATFORM=offscreen`。
- 跑桌宠：`pythonw.exe -m pet`，cwd=新仓根，PYTHONPATH=新仓根。
- 外部服务：GPT-SoVITS v5 `D:\GPT-SoVITS-v5`（9880，随桌宠启停）；douyinLive `D:\douyinLive`（1088，v2.4.1）；bit CLI（提取台受控副本或桌宠私有受控目录）。
- 网络：GitHub/豆包需 Clash 代理（FlClashX，端口可能变，查 FlClashCore 监听；必要时经 9090 API 设 mixed-port）。
- 用户抖音房间 722967869145（常开播，可实测弹幕）；B站测试房 545068。
- 干净门禁用 APPDATA 隔离：`旧仓\.scratch\stage3\clean-appdata`（防角色包 active.json 污染基线测试）。

## 五、纪律（硬要求）

1. **验证流程：开发 → 用户实测验收到 → 才跑门禁/构建/发版**（2026-12-18 用户指令，避免在未确认代码上白跑门禁）。
2. **门禁攒批**：不逐小功能跑全量；攒齐一次跑。门禁期间冻结代码；重载串行（门禁→族×3→构建），**不并发**（并发抢 CPU/Qt 触发原生堆腐蚀崩溃→返工）。
3. **测试分层**：日常核心改跑 `pytest -m core`（6s）；发版全量 `pytest -q`（~7852 例 ~20min）。循环 GC 已永久关；xdist 实测更慢+时序假红**不采用**；test_chat_themes 等重 Qt 族套件中崩属环境性，隔离单跑。
4. **文档先行**：改动前更新相关文档，改动后回写；本文 §三 状态每次回写。新文档登记 docs/INDEX.md。
5. **交付三证据**：修改文件说明(numstat)/性能分析(实测数字)/实机运行记录 → docs/PR-REPORT-*.md + INDEX 登记（tests/test_pr_report_discipline.py 强制）。
6. **测试先行**：公开缝红→绿；Qt 回归真事件循环/进程边界，只 mock OS/网络边界；时序测试事件同步+宽预算，禁固定 sleep 赌时序。
7. **轻量红线**：核心不引重依赖（torch/Qt/bilibili-api/brotli/V8）；新依赖登记 requirements+构建守卫+slim 三表+test_runtime_dependencies。
8. **集群协作**：子代理文件集互斥、禁 git 写（主代理集中提交）、只跑聚焦。**后台子代理会被会话迁移杀**——长任务用前台并行（一条消息多 Agent 调用）或被杀后 resume。

## 六、关键技术坑与决策（踩过的，别重踩）

- **winmm 死锁**：waveOutReset 与 waveOutWrite 并发→死锁（关服务卡死根因）。StreamPlayer 已 RLock 串行化，改 player 务必保持锁。
- **Qt 析构竞态堆腐蚀**（0xc0000374）：重 Qt 族套件中崩/单跑绿。conftest 永久 gc.disable 缓解；状态行 worker 用 queue 投递+GUI QTimer 取（**worker 绝不碰 Qt 对象**，isValid+emit 挡不住析构竞态）。
- **配置键真源**：人设在 config 的 `chat` 嵌套段（default_system_prompt），顶层键被 reload 白名单丢弃；弹幕房间号分平台键(bili_room_id/douyin_live_id)，旧 room_id 兼容镜像。
- **音量 PCM 级**（scale_pcm16/播放因子），**不碰 waveOutSetVolume**（设备级会改系统音量连带其他程序）。
- **更新源指本仓**（updater.REPO=void-HaoNan/realtime-voice-chat），无 release 时「已是最新」不推上游；版本 0.1.0 < 上游 4.4.0 务必别指上游。
- **相关性筛选**：relevance.rule_scorer 阈值 0.3（问句/互动/礼物/醒目过，水弹幕滤）；service 构造时 set_relevance 覆盖 factory 默认放行。
- **弹幕登录**：B站 bit 扫码（cookie 只读 %APPDATA%\bit\cookies.json 5 键入钥匙串）；桌宠 logout 只清桌宠侧不调 bit auth logout（会清提取台登录态）。抖音 douyinLive HTTP 扫码（OpenAPI token，非网页 cookie）。
- **首句音频缓存**：内容寻址 LRU 8 条 ≤1.5s；上下文持久化 voice-chat-context.json（自有 JSON 非 SessionStore，原子写后台线程）。

## 七、接管顺序与文档指针

1. 本文（状态唯一入口）→ AGENTS.md（架构红线/纪律/不变量）→ README.md（定位/快速开始）。
2. docs/INDEX.md 全文档入口；docs/history/ 旧仓 147 份归档（PR 报告/审计/验收/蓝图历史）。
3. 关键活跃文档：docs/ARCHITECTURE-AUDIT-2026-12-18.md（需求vs实现审计，在 history/）、docs/DANMAKU-BIT-LOGIN-2026-12-18.md、docs/SETTINGS-CHANGE-GATES.md（配置准入）、docs/PR-REPORT-VOICE-V1.0.2-COMPLETION-2026-12-18.md。
4. 根级 ARCHITECTURE-DIRECTION.md / IMPLEMENTATION-BLUEPRINT.md / WORK-PACKAGES.md / VERIFICATION-CHAIN-VOICE.md（行为定稿/蓝图/工单/验证链，历史口径以新仓为准）。
5. 探针/证据：.scratch/（gitignore）——stop_hang_probe*.py（死锁复现）、gate*.log（门禁）、fam*.log（族×3）、danmaku-*.log（真房弹幕）、relevance.log。

## 八、用户偏好（沟通）

- 全程中文回复。
- 用户要小白式交互、清晰状态提示、完善到没提到的缺点也补。
- 用户实测先行；集群并行提效；门禁攒批避免返工。
- 删旧仓等不可逆外部动作须单独确认。