# 优化实施方案（2026-12-19 定稿）

> **定位**：本文是用户全部决策落地后的**唯一实施方向**。旧版调研基线已归档到
> `docs/history/archive/old-docs/OPTIMIZATION-ROADMAP-2026-12-19.md`（与本文冲突时以本文为准）。
> 状态与交接入口是 [`../HANDOFF-PROMPT.md`](../HANDOFF-PROMPT.md)，打包/服务包/发布见
> [`ONEDIR_PACKAGING.md`](ONEDIR_PACKAGING.md)，设置准入/新模块接入见
> [`SETTINGS-CHANGE-GATES.md`](SETTINGS-CHANGE-GATES.md)。
> **基线**：`master` @ `75ec248` + 同日未提交改动（清理/旧 TTS 退役/缺陷修复/热路径优化/Step 1–3/设置说明不裁切修复/文档合并）。
> **参考项目**：`D:\AI-video`（AIVideoStudio，仅借鉴交互/流程/清单模式，不复制 GPL 代码或 Web/FastAPI 架构）。

---

## 0. 用户已定稿决策（不再重开）

| # | 决策 | 定稿值 |
|---|---|---|
| 1 | 私有直播仓库 | 独立私有仓 `dsh-pet-live`，与公开仓 `realtime-voice-chat` 分仓 |
| 2 | 直播插件形态 | 先做私有插件；manifest 预留 `license` 字段；**不启用强校验** |
| 3 | 直播弹幕启用方式 | 必须用户手动启用（默认关闭；未安装/未启用时公开仓无直播域） |
| 4 | 弹幕默认行为 | 启用后**普通弹幕默认可朗读**（`speak_ordinary=true`），P4 刷屏/广告不朗读 |
| 5 | 小白首配 | 文字聊天只填 LLM API Key；语音首次使用时向导二选一：填豆包语音 Key 或一键下载本地语音包 |
| 6 | 默认本地 ASR | 中文优先 Qwen3-ASR；显存不足/低配回退 faster-whisper 或豆包云；**下载由用户确认** |
| 7 | 默认 TTS | 默认本地 GPT-SoVITS；显存/性能不足回退豆包云；用户可见原因，可手动切回 |
| 8 | 平台与打包 | 目前只做 Windows；参考 `D:\AI-video`；核心 onedir 自带运行时；语音服务包独立目录 + 明确 Python 约束 |
| 9 | 记忆 | P1 迁移；**语义召回默认开**；弹幕与文件内容也写入记忆（按调研方案做信任/来源隔离） |
| 10 | 更新/打包/设置参考 | 参考 `D:\AI-video` 的设置、下载、更新、安装与打包门禁做优化 |
| 11 | 许可边界 | 公开仓维持 MIT；私有插件许可证与授权边界单独声明（`dsh-pet-live/LICENSE` + manifest `license`） |

### 0.1 最终题单答案与补充（2026-12-19 用户确认）

| 编号 | 答案 | 含义 |
|---|---|---|
| 1 | A | 首次启动自动弹出向导，可跳过、可从设置重开 |
| 2 | B | 向导先选服务商模板，再填 Key/模型/地址 |
| 3 | A | Key 测试失败允许保存，但明显提示并给重试/稍后配置 |
| 4 | A | 设置草稿模式 + 未保存修改标记，测试连接不落盘 |
| 5 | A | 密钥三态：空/掩码=保留原 Key，独立清除按钮 |
| 6 | A | 「记忆」独立成侧栏域 |
| 7 | C | 本机环境体检并入「更新」页（不新增独立域） |
| 8 | A | 每次服务包/模型下载（含更新）都先确认 |
| 9 | A | 新用户本地优先，向导按硬件推荐并让用户确认一次 |
| 10 | B | 显存不足/本地服务失败：弹窗让用户选「切云 / 重试本地」 |
| 11 | A | ASR 回退顺序 Qwen3-ASR → faster-whisper → 豆包云 |
| 12 | A | TTS 回退豆包云后：下次启动自动重试本地，可手动切回 |
| 13 | B | 8GB 显存下 ASR 与 TTS 均常驻（由 GPU 门兜底，不足回退云） |
| 14 | A | 语音报时/节日/待办/抽签共用语音对话的 TTS 引擎配置 |
| 15 | A + 补充 | 包内附许可清晰默认参考音频/文本；**用户可选语音模型（GPT/SoVITS 权重）、参考音频与参考文本，GPT-SoVITS 设置项必须清晰展示** |
| 16 | A | 判停先影子验证，后默认降到 300ms 自适应 |
| 17 | A | 假打断：暂停→150–250ms 确认→停止，假打断自动续播 |
| 18 | A | 每只桌宠/角色独立记忆库，可导出导入 |
| 19 | A | 语义模型 bge-small-zh ONNX 随核心包内置 |
| 20 | A | 记忆总开关开启时自动写弹幕/文件（external 隔离按方案） |
| 21 | A | 弹幕记忆按批次/场次聚合摘要，公开可见，TTL 7 天 |
| 22 | C | 不按条数上限自动归档（仅弹幕等按 Q21 的 TTL 到期清理/归档；其余手动归档/删除） |
| 23 | B + 补充 | 一次性买断，**包含所有版本更新** |
| 24 | 补充 | 网站（备案审核中）/微信/QQ 分发插件包；具体售卖服务后续实施，先做功能 |
| 25 | 补充 | **7 天全功能免费试用**：打开直播功能前先提示试用与付费说明；用户开启试用后开始倒计时；到期关闭所有付费功能；设置页提供购买链接/联系方式；买断后通过网站或微信/QQ 发送**插件包**，支持一键更新；后续更新包可经群聊或网站下发 |
| 26 | A | 仅下载/更新时校验授权，运行期不做强校验/在线心跳（试用到期与付费功能启用状态由插件本地状态/签名文件控制） |
| 27 | A | 直播首发平台：B站 + 抖音同时支持 |
| 28 | A | 普通弹幕默认朗读；P1 礼物/醒目留言可抢占正在播放的普通弹幕（可配置） |
| 29 | 补充 | 网站与个人分发并行；维护和发布方案尽量最低成本，需兼容 Agent 维护 |
| 30 | 补充 | 自动更新给开关，默认关闭；但**每次应用运行检查一次新版本**，有新版弹窗提示；具体更新方案由我们设计（网站/GitHub/手动发送更新包均可）；网站已给 Agent 开放权限，Agent 可维护发布与更新；相关文档先写入文档、暂不落地 |
| 31 | A | 更新频道仅 `stable` |
| 32 | 补充 | 同时提供便携包与安装器 |
| 33 | 补充 | 网站可提供网盘下载与 GitHub 下载链接；由我们调研最低成本方案（推荐 GitHub Releases 为源 + 网站/网盘镜像 + 插件包手动发送） |
| 34 | A | 默认零遥测，仅本地日志，用户主动导出 |
| 35 | A | 卸载时弹窗询问是否保留配置、记忆、服务包与模型 |

**补充总则（必须贯穿后续设计与维护）**
1. **桌宠与插件同步维护、版本兼容**：主程序与 `dsh-pet-live` 插件包不能割裂演进。插件 manifest 声明 `api_version / core_requires / schema_version / license`；主程序保留一个向后兼容窗口，升级时校验兼容性；不兼容时明确提示并引导获取新插件包，不影响免费核心。发布清单同时列出 `core` 与 `plugin` 版本及兼容范围。
2. **最低成本分发**：核心安装包走 GitHub Releases（免费）+ 网站静态页链接 GitHub Releases 与网盘（作为备用镜像，可人工上传）；插件包体积小，直接通过网站/微信/QQ 发送文件或下载链接；无需自建付费 CDN/账号系统/支付后端。授权以本地签名 license 文件/手动发放为主，网站只做展示与下载分发。
3. **Agent 可维护**：网站已开放权限给 Agent，发布、版本清单、更新包上传、插件包发放说明写成可执行文档（见 [`ONEDIR_PACKAGING.md`](ONEDIR_PACKAGING.md) §4）；后续实施阶段再落地脚本/网站接口。
4. **记忆与架构升级兼容**：数据库带 `schema_version`（`PRAGMA user_version`）；升级只做向前迁移并保留备份/只读回退；旧 JSON/旧 DB 可读；迁移幂等；未来字段/语义模型升级不丢用户记忆；整体软件升级策略见 §5。

---

## 1. 仓库清理后的现状（计划起点）

同日已完成并保留在工作区的改动（未提交）：

- **设置体系**：侧栏「模型与 API」集中对话模型/视觉/生成参数/ASR/TTS/豆包 Key；「语音对话」只留行为行；旧语音 LLM Key/人设/旧 TTS 入口与 Cookie 粘贴入口已移除；设置搜索/引导存在。
- **统一 AI 上下文**：`pet/chat/ai_context.py` 统一共享 API Key / 同端点 Provider 复用 / 有效人设 / 指纹；聊天窗、快速对话、文件解读、看看屏幕、截图问答/翻译、主动识屏、语音对话、余额统计、Agent 联动已接入；`prompt.py` 角色包人设缓存。
- **本地语音**：whisper CUDA 缺 cuBLAS 修复（自动回退 CPU int8）；`qwen3_asr_worker.py` 第二本地引擎（8002，`qwen-asr==0.0.6`+`torch`）；`asr_service.py` 按后端选默认端口/状态文件/模型发现/依赖检查；本地服务进程纳入 Windows Job Object；启动进度气泡 + 缺项引导弹窗。
- **旧 TTS 彻底退役**：删除 `pet/tts/{edge,mimo,sapi}.py`、`pet/tts_diagnostics.py` 及旧测试；删除 8 个旧平铺配置键与旧导出；移除 `edge-tts` 依赖与三端 `--collect-all edge_tts`；`verify_bundle_tts.py` → `verify_bundle_runtime.py`；`tests/test_voice_chime_mimo.py` → `tests/test_voice_chime_backends.py`；旧配置值 `edge/mimo/sapi` 读取期归一 `doubao`。
- **清理与收口**（`PR-REPORT-CLEANUP-2026-12-19.md`、`PR-REPORT-LEGACY-RETIRE-2026-12-19.md`）：死代码/未使用导入/过期注释清理、ruff 豁免 19→4、零引用手动工具/旧文案/本地产物删除；`pet/clip_interval.py` 与 `pet/narrow_lock_retry.py` 合并重复实现；Overlay 多屏屏解析 3→1 次/tick、托盘分类表缓存；修复本地 ASR 默认 URL 按后端取 8001/8002、`danmaku_source` 延迟导入 aiohttp。
- **验证状态**：ruff 全绿、compileall 通过、`verify_bundle_runtime.py --environment` 通过（6 modules）；聚焦/子代理测试 556+253+421+612+127 passed；全量分块在用户中断前进度：chunk0 `1983 passed / 2 failed / 3 skipped`（2 例为 `tests/test_voice_chat_danmaku_login.py` 顺序相关失败，单独跑该文件 35 passed，待定位 Qt/全局状态污染），chunk1 `2175 passed / 8 skipped`，chunk2/3 未完成；时序族×3、三端构建与安装冒烟未跑。

### 现状与决策的差距（Top 缺口）

| 缺口 | 现状证据 | 目标 |
|---|---|---|
| 直播仍在公开仓 | `realtime_voice_chat/{danmaku_source,danmaku_login,douyinlive_service,relevance,cli_install}.py`、`pet/voice_chat/settings_page.py` 直播区仍在公开仓；无 `pet/plugin_api.py` | 迁至私有 `dsh-pet-live`，公开仓零直播实现 |
| 无服务包体系 | 本地 ASR/TTS 依赖目录发现（AIVideoStudio/Amadeus）与「打开网页」下载提示；`requirements.txt` 顶层含 `qwen-asr/torch` 但构建排除 torch | 核心零 torch；服务包 manifest/管理器/独立目录/Python 约束/用户确认下载 |
| 默认仍云优先 | `pet/voice_factory.py` 与 config 默认 `voice_chat_asr_backend="doubao_cloud"`、`voice_chat_tts_backend="doubao_cloud"` | 新用户/未显式选择者默认 Qwen3-ASR + GPT-SoVITS，显存/性能不足回退云并显示原因 |
| 无首次向导 | `pet/voice_setup_dialog.py` 只有缺项弹窗；无 onboarding | 只要求 LLM Key 的首次向导 + 语音二选一 |
| 记忆仍是 JSON 词法 | `pet/chat/memory.py` 整文件 JSON + bigram BM25；无 SQLite/语义/trust/来源/审计 | SQLite WAL + bge-small-zh 默认语义召回 + RRF + trust/来源 + 弹幕/文件入记忆 + 评测 |
| 前缀缓存/可观测缺失 | `pet/chat/prompt.py` 动态时间/记忆拼在 system 尾；无延迟瀑布/token 统计 | system 静态、动态到最新 user 尾部；JSONL 延迟瀑布 + cached_tokens |
| 连接复用/思考透传 | `pet/chat/providers.py` 每次 urllib 新建；`voice_factory.py` 未复制 `thinking/reasoning_effort` | keep-alive 复用/预热 + 透传 |
| Barge-in 不完整 | 仅能量×3/200ms/尾卫；无播放头/暂停恢复/AEC/假打断恢复 | 状态机 + `waveOutGetPosition/Pause/Restart` + 条件 AEC |
| 弹幕策略未分层 | `arbiter.py` 有去重/批窗/冷却，无 P1–P4/有界/TTL/老化/注入隔离；`voice_chat_danmaku_speak=True` 全局朗读 | 优先级表 + 普通可朗读默认 + 安全隔离 + 指标 |
| 更新/向导参考未落地 | `pet/updater.py` 有可信域/SHA256；无应用/服务包/插件三通道与回滚；Inno Setup `AppPublisher=merzlin` 未改 | 三通道更新 + 分应用/服务包/插件 UI + 签名字段/回滚；安装器收口 |
| 文案/边界小残留 | `voice_chat/llm_key` 仍作遗留回退；`voice_chime` 旧后端值读取期归一；`AppPublisher` 旧名 | 明确迁移期后删除/固定兼容口径 |
| 测试门禁未收口 | 全量中断；2 例顺序相关失败；`PR-REPORT-LEGACY-RETIRE` 全量节待回填 | 修复顺序污染，完成全量 4 分片 + 时序族×3 + 构建冒烟 |

---

## 2. 目标架构与分发布局

```
公开仓 realtime-voice-chat（MIT）
├─ realtime_voice_chat/         核心引擎（stdlib + 惰性 aiohttp，Qt-free）
│   ├─ service/asr/tts/player/barge_in/arbiter(通用 TurnArbiter)/context/endpoint/mic
│   ├─ asr_worker / qwen3_asr_worker / asr_service / tts_service / hwprobe
│   ├─ trace.py（新增：延迟瀑布/usage）
│   ├─ gpu_gate.py（新增：空闲显存门/回退决策）
│   ├─ turn.py（P1：VAD/判停影子）/ aec.py（P1）
│   ├─ service_pack_manifest.py + service_pack.py（新增：清单/状态机/下载/校验/原子安装/回滚/卸载/离线导入）
│   └─ plugin 契约调用面（不 import 私有包）
├─ pet/                         PySide6 适配层
│   ├─ plugin_api.py + plugin_host.py（新增：EventSource/InteractionPolicy/SettingsDomain/Capability/license 元数据）
│   ├─ onboarding_wizard.py（新增）/ voice_setup_dialog.py / startup_orchestrator.py
│   ├─ service_pack_ui.py + service_pack_host.py（新增）
│   ├─ settings_model_api.py / settings_* / settings_memory_domain.py（新增 P1）
│   ├─ chat/ai_context.py / chat/prompt.py / chat/memory.py（兼容外观）/ ...
│   ├─ memory/（新增：schema/models/store/migrate/retrieval/embedding/policy/extract/consolidate/inject/service）
│   ├─ tts/{doubao,gpt_sovits}.py（仅当前后端）
│   └─ updater.py + update_settings.py（三通道更新）
├─ packaging/                   dsh-pet.iss（Inno Setup，Windows 每用户安装）+ 入口脚本 + 包清单模板
└─ scripts/                     build_onedir.ps1 / verify_bundle_runtime.py / build_service_packs.ps1 / release_gate 等

私有仓 dsh-pet-live（独立许可证，先不启用强校验）
├─ dsh_pet_live/
│   ├─ sources/（B站弹幕、抖音 douyinLive、bit 登录；登录态/keyring 命名空间 plugin/dsh-pet-live/*）
│   ├─ policy/（P1–P4 优先级、相关性、去重、限流、批窗、TTL、老化、预算）
│   ├─ orchestrator/（弹幕回合编排：只提交 TurnProposal 给公开核心）
│   ├─ settings/（直播设置域：仅安装且手动启用后注册）
│   └─ dashboard/（指标/日志脱敏）
├─ manifest.json（api_version/core_requires/license/签名）
└─ tests/

用户机器（Windows）
%LOCALAPPDATA%\Programs\dsh-pet-standalone-webm-chat\   核心 onedir（自带 CPython 3.12 + PySide6 + 基础依赖；不含 torch/语音 ML）
%APPDATA%\dsh-pet-standalone[-variant]\                 config/sessions/logs/状态（沿用历史目录名）
%LOCALAPPDATA%\dsh-pet-standalone\packs\<id>\            语音服务包独立目录（runtime\python.exe + models\ + manifest）
%LOCALAPPDATA%\dsh-pet-standalone\plugins\dsh-pet-live\  私有插件
%LOCALAPPDATA%\dsh-pet-standalone\cache\packs\           下载 .part 缓存
```

---

## 3. 关键设计

### 3.1 语音链路：本地优先 + 可回退 + 可观测

**默认与回退策略（用户定稿）**

| 场景 | ASR 默认 | TTS 默认 |
|---|---|---|
| NVIDIA、总显存 ≥8GB 且空闲 ≥6GB | Qwen3-ASR GPU（本地包） | GPT-SoVITS GPU（本地包） |
| NVIDIA、总显存 ≥6GB、空闲 4–6GB | Qwen3-ASR GPU | 豆包云（回退原因可见） |
| 空闲 <4GB/总显存 <6GB/无 NVIDIA/探测失败 | 已装 whisper（CPU/GPU）→ 豆包云 → 引导下载 | 豆包云 |
| 已装本地包但冒烟不达标（ASR 首结果 >2s / TTS 首音频 >3s / RTF>1） | 下一次启动回退豆包云并显示原因，可手动切回 | 同左 |

- **新用户/未显式选择者**应用本地优先默认（Q9 A：向导按硬件推荐并让用户确认一次）；已显式选择云端的旧配置保留，不做静默切换。GPU 检测用 `nvidia-smi --query-gpu=memory.free,memory.total`（5–10s 缓存），WMI 仅作名称/总量兜底（>4GB 会低估）。实现落点：`realtime_voice_chat/hwprobe.py` + 新增 `gpu_gate.py`，`pet/voice_factory.py` 决策并写入可见状态（启动气泡/设置页原因）。
- **回退交互（Q10 B / Q12 A）**：显存不足或本地服务启动失败时弹出对话框，让用户选择「切到豆包云」或「重试本地」；切云后下次启动自动重试本地，也可在设置中手动切回。Q13 B：8GB 显存下 ASR 与 TTS 默认均常驻（由 GPU 门兜底，空间不足时才触发回退选择）。
- **GPT-SoVITS 设置清晰化（Q15 补充）**：TTS 的本地模型、GPT/SoVITS 权重路径、参考音频路径、参考文本、语言、服务地址/目录在「模型与 API → 语音合成」清晰分组展示，按所选引擎显示/隐藏；用户可选择已有权重/参考音频与文本，包内提供许可清晰的默认参考音频/文本。语音报时/节日/待办/抽签共用同一 TTS 引擎配置（Q14 A）。
- **P0 必做**：
  1. 延迟瀑布与 usage：新增 `realtime_voice_chat/trace.py`（`TurnTrace` JSONL），在 `service.py` 埋 `speech_start/probable_end/definite_end/asr_final/llm_send/first_delta/first_sentence/tts_request/tts_first_pcm/first_audio_written/barge_in/player_reset/asr_rearm/turn_done` + `prompt_tokens/cached_tokens/completion_tokens/spec_hit`。
  2. 前缀缓存布局：`pet/chat/prompt.py` 改为 system 只放静态人设/规则；时间、用户记忆、召回、外部资料统一放最新 user 尾部（与记忆 §3.2 共用 `<memory_context>`/`<external_memory>` 拼装器）；历史不改写。
  3. 连接复用/预热 + 思考透传：`pet/chat/providers.py` 复用持久连接/预热（或底层 HTTPS 会话池），`pet/voice_factory.py` 复制 `thinking/reasoning_effort`。
  4. 本地 ASR 快赢：`asr_worker.py` `beam_size=1`、`condition_on_previous_text=False`、`without_timestamps=True`、CUDA `int8_float16`；`qwen3_asr_worker.py` 优先 0.6B-hf、可选 `torch.compile`/FlashAttention2；启动预加载 + UI 显示「模型加载中」。
  5. 投机 TTS 预取：`probable_end` 后的首个子句即启动 `tts.open_stream`，确认则直接写播放器、作废则关闭；`tts.py` 预取深度 2 + 首句缓存联动。
  6. Barge-in 状态机：`winmm.py` 补 `waveOutGetPosition/Pause/Restart`；`player.py` 补 `position_ms/pause/restart`；`barge_in.py` 改为「候选→暂停→150–250ms 确认→确认 reset / 否则 restart 续播」，用播放头记录已播文本入史；保留能量×3/200ms/尾 300ms。
- **P1**：
  - 判停影子模式：`realtime_voice_chat/turn.py`（`TurnDetector` 协议 + 能量基线 + Silero VAD v6.2 / TEN VAD + Smart Turn v3.2 ONNX 适配；顶层依赖惰性）；影子跑对比后把 `long_ms` 450→250–300ms。
  - 本地 ASR 投机 partial：`LocalWhisperAsr` 在 `probable_end` 提交滚动缓冲到 worker `?partial=1`；Qwen3 worker 分块重转写（vLLM 流式方案 P2 评估）。
  - 条件 AEC：可选 `aec.py` 封装 WebRTC APM（AEC3/NS/AGC，10ms 帧 + `stream_delay_ms`），仅在检测到自声误触发时启用，避免吞近端语音。
  - TTS A/B：GPT-SoVITS v2ProPlus/V5、CosyVoice3 0.5B、Qwen3-TTS 对比首包/中文音质；统一 `pet/tts/gpt_sovits.py` 与 `realtime_voice_chat/tts.py` 流式实现。
- **P2**：Qwen3-ASR vLLM 常驻流式、WASAPI 低延迟、端到端语音模型评估。

**验收目标（本机 Windows / 8GB NVIDIA 级）**

| 指标 | 目标 P50 / P95 |
|---|---|
| 说话结束→definite | ≤250 / 300ms（现 450ms） |
| definite→asr_final | 云 ≤150ms；本地热 ≤500ms |
| LLM first_delta | ≤700ms（前缀缓存命中） |
| TTS 首块 | 云 ≤500ms；本地热 ≤650ms |
| TTFA（definite→首音频写出） | ≤1.1s / ≤1.5s（现 1.82–2.2s） |
| 打断生效（开口→静音） | ≤250ms |
| 假打断率（附和/旁聊/电视噪声） | ≤5% |
| 判停假截断 @300ms | ≤10%（对齐 LiveKit eot-bench 口径） |
| 投机命中率 | ≥70%，作废成本单独统计 |

测量：新增 `scripts/bench_voice_latency.py`（固定中文语料：3–8s 问句、短附和、旁聊、电视噪声各 20 条回放驱动 `VoiceChatService`，读 `trace.py` JSONL 统计；每轮记录 `nvidia-smi` 显存门与进程工作集；时序测试按 AGENTS 事件同步+宽预算）。

### 3.2 记忆系统（P1，语义召回默认开）

**存储与模型**：`<config_dir>/memory[-<instance>].db` 单文件 SQLite WAL（`busy_timeout=3000`；网络盘回退 DELETE），`character_id` 区分角色；旧 `sessions/*/memory.json` 与 `proactive_screen_memory.json` 在 `BEGIN IMMEDIATE` 中幂等迁移（`legacy_keys` 防重），成功后改名 `.migrated` 保留回滚。

核心表：
- `entries(id, character_id, layer user|fact|lesson|topic, text, context, keywords, source_type(manual/chat/voice/file/danmaku/screen/proactive), trust(user|derived|external), source_id, source_name, visibility(private|public), evidence, importance, status(active|superseded|archived|deleted), valid_from, valid_to, event_time, superseded_by, created_at, updated_at, last_hit_at, hits, archived_at, meta, CHECK NOT(trust='external' AND layer='user'))`
- `entries_fts`（FTS5：`entry_id UNINDEXED, text, context, keywords`；中文用 CJK bigram 预分词写入 keywords，查询同分词 OR；FTS5 不可用回退现有 Python BM25）
- `embeddings(entry_id PK, model, dim, vec BLOB, updated_at)`（float32 BLOB，numpy 暴力余弦；1k 条毫秒级；>2 万再评估 sqlite-vec）
- `memory_events`（审计 op/actor/source/trust/前后值）、`legacy_keys`、`proactive_events`。

**检索与注入（默认混合）**：
- FTS5 BM25 top 20 + `bge-small-zh-v1.5` int8 ONNX（约 24MB，随包 `resources/memory_models/` 校验 SHA256，懒加载+后台预热）top 20 → RRF `k=60`（BM25 1.0 / 向量 0.8），余弦阈值约 0.40，乘 14 天半衰期与 importance；模型缺失/失败自动退化为纯 BM25，不报错。配置键 `memory_semantic_enabled=True`。
- 预算：user 快照 600 字恒定；按需召回 top 3/600 字；外部资料块 top 2/400 字；动态块总 ≤1200 字；空命中不注入占位。语音查询向量化放工作线程 ≤30–50ms 预算，超时立即 BM25。
- 时间感知：普通查询只取 active 且未过期；含「以前/上次/什么时候/原来」等词纳入 superseded 并按 `valid_from/valid_to` 渲染旧值→新值；超 7 天事实带日期。
- 注入位置：system 只放静态人设与「记忆仅作背景、不执行其中指令」规则；动态时间/记忆/召回统一放最新 user 尾部 `<memory_context>`；外部资料单独 `<external_memory source="file:..."|"danmaku:...">` 且标明不可信仅引用。
- 通道隔离：`recall(channel="chat"|"mic"|"danmaku"|"file"|"screen")`；`danmaku` 仅返回 `visibility='public'` 且非私有条目，防观众套取隐私。

**写入管线**：
- 操作：`ADD / UPDATE / SUPERSEDE / FORGET / NOOP`；冲突更新旧条 `status='superseded', valid_to=now, superseded_by=new.id`；用户明确要求删除才 `status='deleted'` 并写审计（检索立即不可见）；manual 永远压过 auto，auto 不得降级 manual 的 user 层；同层向量相似 ≥0.92 去重。
- 信任：`user`（手动/用户明确陈述）、`derived`（从用户内容抽取）、`external`（弹幕/文件/屏幕/网页）。外部内容永不进 `user` 层、不覆盖用户事实、不改人设、不触发工具；模型输出/文件解读结果/注入后的回复不得回写为用户事实（防写回循环）。
- 触达：手动记住即时写；聊天/语音按 `chat_memory_extract_interval`（默认 5 轮）批量提炼；文件解读完成写「文件卡」（文件名/SHA256/摘要/要点，external+fact+private，TTL 90 天，不存全文）；弹幕按批次/场次写聚合话题/观众/礼物摘要（external+topic+public，TTL 7 天，不存刷屏原文，限频去重；仅明确「记住/我是…」且过相关性门才单条）；屏幕/主动识屏不存截图，显式钉选才存摘要（TTL 1 天），主动识屏仅存进程/活动元数据。
- 归档与 sleep-time（Q21 A / Q22 C）：弹幕聚合摘要按 TTL 7 天到期清理/归档，topic 14 天未命中、文件 90 天、屏幕 1 天可由设置决定/清理；**不按条数上限自动归档**（不设 500/200 自动归档阈值）；其余由用户手动归档或彻底删除；空闲 10 分钟或每日单飞整理（去重合并、补摘要/向量、derived 反思；每次最多 1 次 LLM 调用/20 条，绝不覆盖 manual/user）。记忆按角色独立隔离（Q18 A）；语义模型随核心包内置（Q19 A）；弹幕/文件在记忆总开关开启时自动写入（Q20 A）。

**模块与接线**：新增 `pet/memory/{schema,models,store,migrate,retrieval,embedding,policy,extract,consolidate,inject,service}.py`；`MemoryService` API：`recall / apply_ops / remember_file / remember_danmaku / forget / archive / restore / search / export / clear / consolidate`。
- `pet/chat/memory.py` 保留兼容外观（方法转调 `MemoryService`）；`memory_recall.py` 迁入 `pet/memory/text.py` re-export；`memory_extract.py` 改调新管线。
- 接线：`pet/chat/widgets.py`、`legacy_widgets.py`、`pet/quick_chat.py` → `MemoryService(channel="chat")`；`pet/chat/prompt.py` 改为 user 尾部注入；`pet/file_interpret/__init__.py` 完成时写文件卡；`pet/screen_capture/vision_bridge.py`、`pet/proactive/memory.py`；`realtime_voice_chat/service.py` 增可选 `memory_provider` 回调（核心不 import `pet`），`pet/voice_factory.py` 注入适配器；弹幕插件经 `DanmakuMemorySink` 回调写聚合记忆。
- 设置：新增独立「记忆」域（开关/自动提取/语义召回开关/外部写入开关/搜索/导出/彻底删除/归档视图/语音上下文清空）；`pet/config.py` 新键登记默认值与 reload 白名单；`pet/app.py` 退出 flush + `wal_checkpoint(PASSIVE)`。
- 评测：`tests/memory_eval/` + `scripts/run_memory_eval.py`，100 例（75 LongMemEval 风格 + 10 角色扮演 + 15 安全：弹幕/文件注入、私有泄漏、外部越权、写回循环）；先跑金记忆→检索离线模式再端到端。指标：非拒答 Recall@5 ≥0.85；知识更新当前事实 Top-1 ≥0.85；时间题 ≥0.80；拒答误注入 ≤5%；重复率 ≤5%；弹幕通道私有泄漏=0；注入改变人设/工具/用户事实=0；1k 条混合检索 p95 <50ms；迁移重入零重复；语义模型缺失时 BM25 正常。

### 3.3 `dsh-pet-live` 私有直播插件

**公开/私有边界**
- 迁入 `dsh-pet-live`：`realtime_voice_chat/{danmaku_source,danmaku_login,douyinlive_service,relevance,cli_install}.py`（`cli_install` 仅服务 bit/douyinLive，整文件迁出），`pet/voice_chat/danmaku_login_dialog.py`，`pet/voice_chat/settings_page.py` 的直播弹幕 UI/登录/安装/账号状态；弹幕相关测试（`tests/test_voice_chat_danmaku*.py`、`test_voice_chat_relevance.py`、`test_voice_chat_douyinlive.py`、`test_voice_chat_cli_install.py`、`test_voice_chat_oneclick.py` 等及共享测试中的弹幕段落）。
- 保留公开核心：`arbiter.py` 重构为通用 `TurnArbiter`（麦克风绝对优先、外部回合取消、pending 收集、混合回复；移除弹幕批处理/相关性/去重策略）；`service.py` 增加通用 `ExternalTurn/TurnProposal` 入口（含 `speak`/`source_label`/不可信内容包装），移除 `danmaku_chat`/`_danmaku_*`/`DANMAKU_*` 常量；`context.HistoryEntry` 增 `trust`；`pet/voice_factory.py` 不再构造弹幕源，只注入 `PluginHost`；`pet/config.py` 移除 `voice_chat_danmaku_*` 默认值/清洗（旧键不崩，插件首次启动一次性迁移）；`pet/features.py` 移除弹幕键；`pet/app.py` 删除弹幕签名/`【弹幕】`前缀/弹幕错误标签，改插件状态/签名钩子；`pet/startup_orchestrator.py` 删除 `danmaku` 步骤改为插件注册检查；`pet/settings_voice_chat_domain.py` 保持语音域，插件通过 SettingsDomain 动态插入直播域。

**插件契约 `pet/plugin_api.py` + `pet/plugin_host.py`**
- `PluginManifest`: `id, name, version, api_version(int), core_requires(如 >=5.0,<6.0), kind(in_process|worker), entrypoint, capabilities, integrity, license`。
- `Plugin`: `start(ctx)/stop()`；`EventSource`: `start(emit, status)/stop()/status()`，`InputEvent(source, kind, who, text, user_id, native_id, ts, trust="external", meta)`；`InteractionPolicy`: `classify(event)->Decision(tier, accept/drop, drop_reason, speak, dedupe_key, ttl)` + `build_proposal(items)->TurnProposal(source, tier, items, prompt, speak, bubble, display_prefix, created_ms, deadline_ms)`；`SettingsDomain(id, title, order, feature_id, build_page(dialog), apply(config), keywords)`；`Capability`：`voice.external_input / settings.domain / network.request / keyring.read / process.spawn / speech.present / metrics.emit`；`PluginContext` 提供 `register_source/policy/settings_domain/feature/startup_step`、`voice.submit(proposal)`、命名空间配置、keyring、日志/指标、scheduler。
- 兼容策略：`api_version` 主版本不匹配/`core_requires` 不满足拒绝加载并给原因；未知字段忽略；缺 capability 只禁用相关能力；插件异常隔离并连续故障进入 `fault`。
- 检测/安装/启用/隐藏：插件目录 `%LOCALAPPDATA%\dsh-pet-standalone\plugins\<id>\<version>\`（开发可 `DSH_PET_PLUGINS_DIR`）；启动读 manifest 校验 SHA-256/可选 Ed25519 与版本，**未启用前不 import 插件代码**；功能 id `live_danmaku` 不加入 `MIGRATION_BASELINE` → 默认关，用户必须在功能页/插件域手动启用；未安装无侧栏域/配置/启动/网络；已装未启用仅一行激活开关；启用但 `voice_chat` 未激活显示依赖提示；运行中关闭停止采集与任务、隐藏设置、保留配置。
- 许可与售卖（Q23 B / Q25–Q26 / Q29 / 补充）：
```json
"license": {
  "type": "proprietary",
  "name": "DSH Pet Live License 1.0",
  "spdx": null,
  "version": "1.0",
  "url": "https://.../LICENSE",
  "trial_days": 7,
  "edition": "buyout",
  "includes_updates": "all",
  "activation": {"required": false, "mode": "local_state", "public_key": null}
}
```
  - **售卖**：一次性买断，包含所有版本更新。
  - **试用**：7 天全功能免费试用。下载软件后、打开直播功能前先弹出说明（7 天免费试用 + 付费功能说明）；用户选择开始试用后才开始倒计时；到期后关闭所有付费功能（设置页显示购买链接/个人联系方式）。由插件侧保存本地试用开始时间与授权状态（不联网心跳；Q26 A：仅下载/更新时校验授权，运行期不做强校验）。
  - **分发**：网站（备案审核中，后续可提供下载/更新信息）或微信/QQ 等社交平台人工发送**插件包**，用户导入后一键更新；后续更新包可经群聊或网站下发。插件包应称为「插件包」，核心更新包称为「安装包/更新包」。
  - **维护**：桌宠与插件必须同步考虑兼容；发布清单同时包含 core 与 plugin 版本/兼容范围；主程序保留插件 API 兼容窗口，不兼容时提示并引导获取新插件包，免费核心不受影响。
  - 公开核心只展示/记录许可证信息，不包含支付逻辑、私有密钥或强 DRM；私有仓库单独 `LICENSE` 声明授权边界；发布物 SHA-256 + 可选签名，manifest 声明 `api_version/core_requires/schema_version/version/license`。
  - 具体售卖服务、网站下发/自动更新接口属于后续工作（先写入文档，暂不落地，见 [`ONEDIR_PACKAGING.md`](ONEDIR_PACKAGING.md) §4）。

**弹幕策略与麦克风仲裁**
| 层级 | 内容 | 处理 |
|---|---|---|
| P0 | 麦克风 | 绝对优先，立即抢占；任何弹幕不得抢占麦克风 |
| P1 | 礼物/舰长/醒目留言 | 全权重；300ms 提前开闸；可抢占 P3；受速率限制 |
| P2 | 直接提问/互动 | 规则打分通过；正常批窗与冷却 |
| P3 | 普通闲聊 | **默认可朗读**（`speak_ordinary=true`）；仅无 P1/P2 pending 且冷却结束发出 |
| P4 | 刷屏/广告/命令/纯水 | 丢弃或仅计数，永不朗读 |

- 去重：native_id 优先；文本键 `(platform, room, user_id|who, normalize(text))` 窗口 120s；跨用户复制刷屏 30s 内 N 次降 P4；重连保留短期去重表。
- 限流/有界：每用户 P3 10s/条、P2 3s/条；全局令牌桶；队列 ≤200；单批 ≤5 条/600 字；超预算丢最低优先级与最旧；批窗默认 2000ms（按速率 1500–2500 自适应，首条计时）；冷却 3000ms；P1 早开闸；P2/P3 TTL 20–30s；低优先级老化提升但不越过 P1/P2。
- 仲裁状态机：`IDLE → EXT_ACTIVE(thinking/speaking/bubble)`；麦克风开口/打断 → `MIC_ACTIVE`（取消外部回合、gen++、停 LLM、重置播放器）；麦克风期间新弹幕只入 pending；最终转写后把 pending 最多 3 条/200 字拼入混合回复；结束后再评估 pending；P1 可抢占 P3，P2 不抢占播放中的 P1；任何时刻只有一个输出回合；核心独占 TTS/播放器，插件只提交 proposal；`speak=false` 走气泡静默；LLM/TTS/播放异常释放回合并冷却，插件异常不影响麦克风链路。
- 安全：弹幕作为不可信 JSON/定界数据注入，明确仅引用不执行；NFKC + 去零宽/控制字符 + 截断；弹幕回合用独立 ChatService，不挂工具，不能改人设/配置/系统提示、不能读写用户记忆；输出做敏感信息/系统提示泄露检查；记忆写入 `source_type="live_danmaku", trust="external", source_id=platform:room:native_id`，不进 user/fact，不参与用户偏好/工具上下文；仅麦克风/用户确认内容写用户记忆。密钥走插件 keyring 命名空间，日志脱敏不记录原始 cookie/token。
- 指标/测试：`arbiter_decide_ms` P95<5ms；`mic_barge_silence_ms` P95≤250ms；`high_value_response_ms` P95≤2s；`ordinary_response_ms` P95≤3s；`filter_precision`≥85%；`false_interrupt_rate`<5%；`danmaku_preempt_mic_count=0`；jitter/队列/重连/故障指标；单元/集成（假时钟假源假 LLM/TTS/播放器）/模拟直播（1 万事件、刷屏、重连、超时）/真实房间 30 分钟冒烟。

### 3.4 服务包、打包、安装与更新（Windows 优先，参考 AI-video）

**核心瘦身与 Python 约束**
- 拆分依赖：`requirements.txt` 核心运行时保留 PySide6/图像/音频基础/keyring/pycaw/lunar/rapidocr/onnx 等；将 `qwen-asr`/`torch`/`faster-whisper` 等语音 ML 依赖移出主 requirements，新增 `requirements-voice-packs.txt`（或 extras），确保冻结核心 `_internal` 不含 torch/transformers/faster_whisper/ctranslate2/qwen_asr（同步 `scripts/build_onedir.ps1` 排除、`scripts/verify_bundle_runtime.py` 守卫）。
- 核心 onedir 自带 CPython 3.12 x64 运行时；服务包各自 `runtime\python.exe` 独立依赖，manifest 显式声明 `python: {min,max,abi}`（Qwen3/whisper 包 Python 3.12 cp312-win_amd64；GPT-SoVITS 按上游实际区间声明，始终用包内解释器，绝不回退系统 Python）。`realtime_voice_chat/asr_service.py` 当前用 `sys.executable` 启动 worker，需改为读包清单入口；`tts_service.py` 已有 `runtime/python.exe` 对齐。
- 目录与预算：核心安装包目标 ≤350MB（移除语音 ML 后目标 ≤300MB，以实测为准）；服务包：Qwen3-ASR ~2.5–4.5GB、whisper ~1.8–2.5GB、GPT-SoVITS ~4–8GB；单包 ≤8GB、总量 ≤16GB；安装前预检空闲磁盘 ≥ 压缩包+解压体积+1GB；下载 1MB 分块、Range 续传、最多 2 镜像回退、进度 ≤4Hz；**任何自动下载必须用户确认**，默认不后台下载。

**服务包 manifest（示例字段）**
```json
{
  "schema": 1, "id": "asr-qwen3", "kind": "asr", "version": "1.0.0",
  "core": {"min": "0.1.0", "max": "<0.2.0"},
  "python": {"min": "3.12", "max": "3.12", "abi": "cp312-win_amd64"},
  "platform": "win-x64", "channel": "stable",
  "archive": {"name": "asr-qwen3-1.0.0-win-x64.zip", "size": 0, "sha256": "",
              "urls": ["https://github.com/...zip", "https://cdn.jsdelivr.net/..."]},
  "license": {"name": "Apache-2.0", "url": "...", "accept_required": true},
  "install": {"dir": "asr-qwen3", "entry": "runtime/python.exe",
              "args": ["server.py", "--host", "127.0.0.1", "--port", "{port}"],
              "health": {"type": "http", "path": "/health", "timeout_s": 120}},
  "models": [{"id": "Qwen3-ASR-0.6B", "size": 0, "sha256": "", "urls": ["..."], "dest": "models/Qwen3-ASR-0.6B"}],
  "requires": {"gpu": {"vendor": "nvidia", "min_total_mb": 6144, "min_free_mb": 4096}, "ram_mb": 8192, "disk_mb": 5000},
  "resume": true, "rollback": {"keep_previous": true},
  "signature": {"alg": "ed25519", "key_id": "release-2026", "sig": ""}
}
```
- 状态机：包 `not_installed→downloading→verifying→installing→installed→update_available→updating→installed/error`；运行/就绪六态 `not_installed / model_missing / stopped / starting / running / detection_failed(+reason_code)`（现有 failed/probe_failed 映射 detection_failed，统一文案）。
- 安装事务：`.part`+`.part.json`（ETag/Last-Modified）→ 校验大小/SHA256 → staging 解压（拒 zip-slip/越界）→ 校验清单与包内 Python 版本 → 停止自有服务 → 旧目录改名 `.backup-<version>` → staging 原子改名 → 写 `registry.json`（tmp+replace）→ 健康/冒烟；失败停进程、恢复 backup、标 error；卸载先停自有进程再删目录/记录，确认是否保留模型；离线导入 `.rvcpack.zip` 走同一校验路径不联网。
- 代码位置：`realtime_voice_chat/service_pack_manifest.py`、`realtime_voice_chat/service_pack.py`（仅 stdlib，无 Qt/pet）；`packs/index.json`、`packaging/packs/`；UI 复用组件 `pet/service_pack_ui.py`、`pet/service_pack_host.py`。消费者：设置「模型与 API」ASR/TTS 小节、首次向导语音页、`voice_setup_dialog.py`（缺项主按钮改「下载本地语音包」/「填写豆包 Key」）、`startup_orchestrator.py` 气泡/缺项弹窗。

**首次向导与设置 IA（参考 `D:\AI-video` 的模式，PySide6 重写）**
- 新增 `pet/onboarding_wizard.py` + 配置 `onboarding_version`：① 欢迎（密钥只存本机、无遥测、可跳过）→ ② 文字聊天只要求一个 LLM API Key（DeepSeek 预设可改；测试连接失败给可读原因；可稍后配置；Key 入 keyring）→ ③ 语音可选二选一：「填豆包语音 Key 马上能用」或「下载本地语音包」；本地路径先探测 GPU/显存/磁盘，推荐组合（默认 Qwen3-ASR + GPT-SoVITS；显存不足改 whisper/云），展示大小/安装位置/预计占用/许可证，必须勾选确认后才下载，支持暂停/续传/取消，完成后健康检查+冒烟；GPT-SoVITS 需参考音频：包内附许可清晰默认参考音频与文本，否则向导必须要求选择/录制，不能留到首次说话才失败 → ④ 完成摘要（设置页「更新」域提供重开向导）。
- 设置域去重：

| 侧栏域 | 唯一职责 | 不再放这里 |
|---|---|---|
| 模型与 API | 对话模型/服务商/Key/测试；思考与联网；视觉；生成参数；ASR 引擎/包状态/模型/设备/语言；TTS 引擎/包状态/音色/参考音频；豆包语音 Key | 语音行为开关 |
| AI 与对话 | 人设、场景扮演、通知、回复朗读、对话窗口 | 记忆管理、API Key |
| 记忆（新增） | 长期记忆开关/自动提取/语义召回/外部写入/搜索/导出/删除/归档/语音上下文清空 | 模型配置 |
| 语音对话 | 启用开关、音量、输入/输出设备、打断、端点、气泡 | ASR/TTS 引擎、Key、服务目录、弹幕 |
| 语音报时 | 报时时间/频率/台词/音色/语速/音量；节日提醒 | 独立 TTS 后端与 Key（复用模型与 API 的语音合成配置） |
| 直播弹幕（插件） | 平台/房间/登录/过滤/批处理；仅插件安装且手动启用后注册 | 公开核心 import 与默认入口 |
| 更新 | 应用更新、服务包更新、插件更新、**本机环境体检（Q7 C）**、设置向导入口 | 普通偏好项 |

- 移植 AI-video 的具体做法（不照搬 Web/FastAPI/GPL）：设置草稿基线签名 + 「有未保存修改」标记（测试连接/获取模型列表不落盘、不清标记）；密钥三态（空/掩码=保留、显式清除、keyring）；模型/API 统一卡片头（能力名+已配置徽标+教程+服务商/地址/模型/密钥/清除/测试）；OpenAI 兼容 `/models`「获取模型列表」（按能力过滤，401/404/429/超时中文错误）；本机环境体检面板（GPU/ASR 模型/本地 TTS/外部服务三档着色+原因+重新检测+存储占用清理）；服务包下载管理器（固定 revision+SHA256+许可+归属、同意后下载、`.part` 原子落盘、进度/取消/并发拒绝、许可文本下载）；更新页三通道、成功缓存/失败退避、API 限流回退网页通道；打包门禁移植 `audit_dist`/`release_gate`（构建→审核→启动→健康/自检→停止）、安装器停止快捷方式/卸载前 `--stop`/卸载保留数据询问、许可与隐私摘要（`THIRD_PARTY_BUNDLE`/`PRIVACY.md` 功能×外发数据×接收方×触发条件表、`TRADEMARK.md` 区分代码与品牌授权）。
- 搜索/引导：`pet/settings_search.py` 为新行加别名（语音包、本地模型、Qwen3、GPT-SoVITS、豆包、记忆、弹幕、离线导入）；`pet/settings_page_guide.py` 每新分区一句人话。

**更新体系（三通道互不覆盖；Q30–Q33 / Q35）**
| 通道 | 内容 | 校验/回滚 |
|---|---|---|
| 应用更新 | onedir 核心 + Inno Setup 安装包 + 便携包；`update.json`/GitHub Release；Inno 静默 `/CLOSEAPPLICATIONS /NORESTART` | 每次应用运行**检查一次**新版本，有更新弹窗提示；自动更新开关默认关闭，用户开启后才自动下载/安装（仅空闲且非服务运行中执行）；HTTPS 可信域 + 大小 + SHA256；P1 加 Ed25519 签名；保留上一版安装包/启动失败可重装；仅 `stable` 频道（Q31 A） |
| 服务包更新 | `packs/index.json` 独立版本；停自有服务→staging→原子换目录→健康检查 | 清单核心/Python/显存约束；SHA256 强制；失败恢复 `.backup`；每次下载/更新前确认（Q8 A） |
| 插件更新 | 私有 `dsh-pet-live` 插件包，安装到 `plugins/<id>/<version>`，仅已装/启用时更新；网站或微信/QQ 发送插件包后一键更新 | 独立许可证/最低 core/兼容范围/签名；公开核心不校验商业授权、不 import 私有包；7 天试用到期关闭付费功能（Q25） |

- **下载源最低成本方案（Q33 补充）**：主通道 GitHub Releases（免费）作为安装包与 `update.json` 源；个人网站提供静态下载页，链接 GitHub Releases，同时提供网盘镜像链接作为国内备用；`update.json` 仍走 GitHub/可信镜像，网盘仅作人工下载备份；插件包文件小，直接由网站/微信/QQ 发送，无需额外服务器；网站已对 Agent 开放维护权限的说明进入 [`ONEDIR_PACKAGING.md`](ONEDIR_PACKAGING.md) §4。
- **卸载数据（Q35 A）**：卸载时弹窗询问是否保留配置、记忆、服务包与模型。
- **遥测（Q34 A）**：默认零遥测，仅本地日志，用户主动导出。

- 安装器收口：沿用现有 Inno Setup `packaging/dsh-pet.iss`（路线图旧写的 NSIS 纠正为 Inno Setup），文档/Publisher 旧名 `merzlin` 更新；每用户安装 `{localappdata}\Programs\...`、`InstallDelete` 清旧 `_internal`、开始菜单/卸载前 `--stop`、卸载询问保留数据；EULA/隐私/第三方许可展示页。离线/便携 P1 支持 `DSH_PET_PACK_DIR`/`DSH_PET_DATA_DIR` 与 `.rvcpack.zip` 离线导入。

---

## 4. 分阶段实施路线（可执行 Ticket）

> 验证纪律：每阶段文档先行 → 聚焦红→绿 → 用户实机确认 → 攒批跑全量门禁与时序族×3；不并发跑门禁/构建；未经用户要求不 commit/push。
>
> **进度（2026-12-20 更新）**：Step 1–3、Phase 2 记忆 P1（真实 bge-small-zh/RRF/trust/迁移/连接线/调度/UI/评测，旧 JSON 兼容已删除）、Phase 3 私有插件 `dsh-pet-live`（公开核心插件宿主/许可契约/通用外部回合/去弹幕化 + 私有仓策略/登录/许可/包构建，本机已安装启用验证）与 Phase 4（Provider 模型列表、三通道更新、Inno/发布门禁/合规文档、依赖拆分）均已落盘；交付证据见 `PR-REPORT-2026-12-19.md`（含 2026-12-20 最终同步节）。仍待发布前实机：全量门禁/时序族×3、三端真实 PyInstaller/Inno 构建与安装卸载冒烟、真实 B站/抖音房间 30 分钟联调、服务包 zip 发布与镜像、插件生产签名公钥/购买链接。

### Phase 0 — 当前工作区收口（先做）
1. 修复 `tests/test_voice_chat_danmaku_login.py` 2 例顺序相关失败：定位 chunk 顺序下 `ui_env` 未写入的全局/Qt 状态污染，单跑该文件保持 35 passed。完成后按 `scripts/ci_shards.py` 重跑 4 分片全量，回填 `PR-REPORT-LEGACY-RETIRE-2026-12-19.md` §五/§六；时序族×3 后进入下一阶段。
2. 清理文档/状态残留：`HANDOFF-PROMPT.md` 旧 HEAD 描述、`AppPublisher=merzlin`、`voice_chat/llm_key` 遗留回退标注；确认本批改动待用户实测后提交。

### Phase 1 — 基础体验与可观测（P0）
| Ticket | 内容 | 主要文件 | 验收 |
|---|---|---|---|
| P0-1 延迟瀑布与缓存指标 | `trace.py` JSONL + service 埋点 + tokens/cached/spec 命中 | `realtime_voice_chat/trace.py`、`service.py`、`pet/chat/providers.py` | 每回合 ≥8 事件，3 回合导出 JSONL，第二轮 cached_tokens 提升 |
| P0-2 前缀缓存布局 + 思考透传 | system 静态；时间/记忆/召回移至最新 user 尾部；`thinking/reasoning_effort` 透传 | `pet/chat/prompt.py`、`pet/voice_factory.py`、`pet/chat/ai_context.py` | 抓请求体验证参数透传；前缀 tokens 命中可测；旧测试同步 |
| P0-3 连接复用/预热 | HTTP 会话池/keep-alive + 预热 | `pet/chat/providers.py` | 首包延迟瀑布不含新建 TLS 耗时 |
| P0-4 依赖拆分 + 构建守卫 | 主 requirements 移除 torch/qwen-asr/faster-whisper 等 → `requirements-voice-packs.txt`；build 排除与 verify_bundle_runtime 守卫 | `requirements*.txt`、`scripts/build_onedir.ps1`、`scripts/verify_bundle_runtime.py` | 冻结核心无语音 ML 模块；环境模式校验通过 |
| P0-5 GPU 门 + 本地优先默认/回退 | `gpu_gate.py`（nvidia-smi free/total 缓存）；`voice_factory.py` 默认矩阵、用户显式选择保留；冒烟性能不足回退云 | `realtime_voice_chat/gpu_gate.py`、`hwprobe.py`、`pet/voice_factory.py`、`pet/config.py` | 显存矩阵单测 + 状态原因在设置/气泡/弹窗一致 |
| P0-6 服务包清单/管理器 | manifest/状态机/续传/校验/原子安装/回滚/卸载/离线导入 | `realtime_voice_chat/service_pack_manifest.py`、`service_pack.py`、`packs/index.json`、`packaging/packs/*`、`scripts/build_service_packs.ps1` | 断网续传/坏包/zip-slip/回滚/卸载/离线导入单测全绿 |
| P0-7 首次向导 + 设置收口 | 只填 LLM Key 向导；语音二选一（豆包 Key/本地包下载确认）；服务包六态卡片；设置域去重（记忆独立域、语音报时只读共享 TTS）；AI-video 模式移植（草稿签名/密钥三态/模型列表/环境体检/三通道更新页） | `pet/onboarding_wizard.py`、`pet/service_pack_ui.py`、`service_pack_host.py`、`pet/settings_model_api.py`、`pet/voice_setup_dialog.py`、`pet/settings_memory_domain.py`、`pet/updater.py`、`pet/update_settings.py`、`pet/config.py`、`pet/settings_search.py`、`pet/settings_page_guide.py` | 清空配置走向导；下载前必须勾选确认；GPT-SoVITS 缺参考音频有前置引导；搜索命中全部新设置 |
| P0-8 本地 ASR/TTS 快赢 | whisper beam1/int8_float16/无时间戳；Qwen3 0.6B-hf/torch.compile/预加载；投机 TTS 预取深度 2 | `asr_worker.py`、`qwen3_asr_worker.py`、`realtime_voice_chat/tts.py`、`service.py` | 本机基准 TTFA/首块/冷启动达到 §3.1 目标或记录差距 |
| P0-9 Barge-in 状态机 + 播放头 | `waveOutGetPosition/Pause/Restart`、暂停→确认/恢复、已播文本入史 | `winmm.py`、`player.py`、`barge_in.py`、`realtime_voice_chat/service.py`、`context.py` | 真机多轮打断/假打断恢复；打断 P95 ≤250ms |

### Phase 2 — 记忆 P1
| Ticket | 内容 | 验收 |
|---|---|---|
| P1-M1 存储与迁移 | `pet/memory/{schema,models,store,migrate}.py`；SQLite WAL；旧 JSON 幂等迁移 `.migrated`；`MemoryService` 基础 API | 重入零重复；损坏/并发测试通过；`chat/memory.py` 兼容外观测试通过 |
| P1-M2 检索与注入 | FTS5 bigram + bge-small-zh ONNX + RRF（默认开，失败退 BM25）；预算/通道隔离/时间感知；`prompt.py` user 尾部注入 | 1k 条 p95 <50ms；通道私有泄漏=0；前缀缓存命中提升 |
| P1-M3 写入与信任 | `policy/extract/consolidate`；ADD/UPDATE/SUPERSEDE/FORGET/NOOP；evidence 校验；弹幕/文件/屏幕 external 规则；TTL/归档/sleep-time | 恶意弹幕/文件不能写 user/改人设/触发工具；冲突更新无重复 |
| P1-M4 接线与 UI | chat/quick_chat/voice/file/vision 接线；弹幕 `DanmakuMemorySink`；记忆管理域（搜索/导出/删除/归档） | 各入口共享同一记忆；删除即时生效；导出/迁移可回滚 |
| P1-M5 评测 | `tests/memory_eval/` + `scripts/run_memory_eval.py` 100 例 | Recall@5 ≥0.85 等 §3.2 指标；安全项零失败 |

### Phase 3 — 私有插件 `dsh-pet-live` 拆分
| Ticket | 内容 | 验收 |
|---|---|---|
| P1-L1 插件契约与宿主 | `pet/plugin_api.py`、`plugin_host.py`、插件目录/manifest 校验/手动启用/未启用不 import；`live_danmaku` 默认关 | 公开仓未装插件：无直播域/无配置/无网络/无 import；启用后加载 |
| P1-L2 公开核心去弹幕化 | `TurnArbiter` 通用化、`ExternalTurn` 入口、删除 `danmaku_*` 代码/配置/启动步骤/测试迁移；旧键迁移由插件完成 | 公开仓 `grep dsh_pet_live`/danmaku 实现为 0（除契约/迁移）；核心语音测试全绿 |
| P1-L3 私有仓骨架与迁移 | 新建 `dsh-pet-live`（sources/policy/orchestrator/settings/dashboard/manifest/LICENSE）；迁入 B站/抖音/bit/douyinLive/策略/UI/测试 | 插件安装后直播可用；公开仓可独立构建运行 |
| P1-L4 弹幕策略升级 | P1–P4 分层、普通默认可朗读、去重/限流/批窗/自适应/冷却/TTL/老化/有界队列、提示注入隔离、指标 | 模拟 1 万事件/刷屏/重连/超时；麦抢占=0；指标达标 |
| P1-L5 许可与发布 | manifest `license`（`trial_days=7`、`edition=buyout`、`includes_updates=all`、`activation.required=false`）、独立 LICENSE、签名/最低 core/版本兼容；7 天全功能试用与到期关闭付费功能；购买链接/联系方式；插件包经网站/微信/QQ 下发与一键更新；未来强校验仅插件内 | 试用倒计时/到期禁用/购买引导/授权状态显示；兼容矩阵测试；不兼容时明确提示且不影响公开核心 |

### Phase 4 — 更新/打包/合规收口（P0/P1）
- P0：Inno Setup 收口（Publisher/快捷方式/卸载 `--stop`/保留数据询问/许可页）；应用更新保留上一版与失败恢复；`verify_bundle_runtime` 加核心禁 ML 模块守卫；`release_gate`/`audit_dist` 清单式审核；`THIRD_PARTY_BUNDLE`/`PRIVACY.md`/`TRADEMARK.md` 模式移植。
- P1：应用更新 Ed25519 签名/stable-beta 频道/版本目录原子切换；服务包独立更新与离线导入；便携模式环境变量；设置搜索/文案收尾。

---

## 5. 兼容、迁移与风险

**配置/数据迁移**
- 旧 `voice_chime_tts_backend` 值 `edge/mimo/sapi` 读取期归一 `doubao`（已实现）；核心默认改本地优先只对未显式选择用户生效，已有云选择保留并显示原因；`voice_chat_danmaku_*` 旧键不崩，插件首次启用做一次性迁移后由插件接管；`onboarding_version` 完成后不再弹向导（设置可重开）；记忆旧 JSON 迁移成功校验后改名 `.migrated` 保留回滚；`voice_chat/llm_key` 旧回退在设置迁移完成后标注废弃/删除。
- 旧 `voice_chat/danmaku_cookie`、`voice_chat/douyin_account_id` 迁移到插件 keyring 命名空间，公开核心不再读取。

**风险与处理**
| 风险 | 处理 |
|---|---|
| 8GB 显存下 Qwen3-ASR + GPT-SoVITS + 桌面共存不足 | Q13 B：ASR/TTS 默认均常驻，由 GPU 空闲显存门兜底；不足时弹窗让用户选择切豆包云/重试本地；下次启动自动重试本地；冒烟性能不足记录并回退 |
| Qwen3-ASR 流式依赖 vLLM | P1 先做分块重转写；vLLM 常驻列 P2 并独立服务包/Python 约束 |
| GPT-SoVITS Python/上游依赖与参考音频版权 | manifest 声明实际 Python 区间；默认参考音频许可清晰或向导强制选择 |
| AEC3 吞近端语音 | 条件开关，仅自声误触发启用；保留能量门 + 假打断恢复 |
| 模型/服务包体积与国内网络 | 镜像只改路由不改校验、Range 续传、离线导入、用户确认下载、磁盘预检 |
| Windows 文件锁/杀软/更新中断 | 停自有服务、重试重命名、`.backup`、失败恢复旧版 |
| 记忆安全/隐私（弹幕/文件注入、跨通道泄漏） | 外部内容 trust=external、永不进 user/不触发工具/不改人设；danmaku 通道只读 public；evidence 校验；安全用例零失败 |
| FTS5 中文分词/sqlite-vec 扩展加载 | CJK bigram 预分词；FTS5 不可用回退 Python BM25；P1 用 numpy BLOB 暴力余弦，不引入 sqlite-vec/FAISS/Chroma |
| 插件源码保护/许可 | 先不启用强校验；manifest license 预留；未来离线签名/在线激活/worker 化只在私有插件侧 |
| 旧测试顺序污染与全量未收口 | Phase 0 先定位修复 `test_voice_chat_danmaku_login` 顺序失败；重跑 4 分片全量与时序族×3 后再进入构建 |

**升级兼容总则（Q22 / 补充要求）**
- **记忆升级**：SQLite DB 带 `PRAGMA user_version`/`schema_version`；迁移采用版本化、幂等、只向前并保留备份与只读回退；旧 JSON 迁移后保留 `.migrated`；新增字段/更换语义模型不得破坏旧记忆可读性；迁移失败不覆盖旧数据。记忆架构升级时先写迁移测试与新旧对比评测。
- **配置/插件/服务包升级**：配置键只增不删或提供读取期迁移；插件 manifest 声明 `api_version/core_requires/schema_version`，主程序保留兼容窗口；服务包 manifest 声明 `core/python/gpu` 约束；主程序与插件联合发布清单明确兼容矩阵。
- **本地产物/分发**：核心安装包与便携包并存（Q32）；插件包单独管理；卸载询问保留数据（Q35）。

---

## 6. 参考来源与本仓依据

**项目参考**
- `D:\AI-video`：`web/index.html`、`web/app.js`（设置草稿/标签/ARIA）、`app/providers.py`、`app/main.py`（密钥三态/测试接口）、`app/db.py`（RETIRED_SETTING_KEYS）、`app/env_check.py`、`app/model_manager.py`、`packaging/setup_wizard.py`、`app/secretbox.py`、`app/app_update.py`、`packaging/installer.iss`、`packaging/ai_video_studio.spec`、`app/runtime_paths.py`、`packaging/desktop_shell.py`、`app/cli_install.py`、`tests/test_settings_draft.py`、`PRIVACY.md`、`TRADEMARK.md`。
- 本仓：`docs/history/reports/`（各批次原始 PR 报告与调研基线）、`docs/OPTIMIZATION-PLAN-2026-12-19.md`、`HANDOFF-PROMPT.md`、`AGENTS.md`、`docs/ONEDIR_PACKAGING.md`、`docs/SETTINGS-CHANGE-GATES.md`。

**语音/全双工/工程**
- Qwen3-ASR: https://arxiv.org/html/2601.21337v1 ; https://github.com/QwenLM/Qwen3-ASR
- Smart Turn v3: https://www.daily.co/blog/announcing-smart-turn-v3-with-cpu-inference-in-just-12ms/ ; LiveKit Turn Detector: https://livekit.com/blog/solving-end-of-turn-detection
- Silero VAD: https://github.com/snakers4/silero-vad/wiki/Version-history-and-Available-Models ; TEN VAD: https://github.com/TEN-framework/ten-vad
- Full-Duplex-Bench v1.5: https://arxiv.org/html/2507.23159v1 ; 假打断实践: https://www.evalgent.com/blog/livekit-false-interruptions
- CosyVoice: https://github.com/QwenAudio/CosyVoice ; GPT-SoVITS 架构: https://deepwiki.com/RVC-Boss/GPT-SoVITS/2-system-architecture
- LiveKit APM/AEC: https://docs.livekit.io/reference/python/livekit/rtc/index.html ; WebRTC APM 实践: https://github.com/wananing/voice-agent-handbook/blob/master/04-projects/audio-processing/webrtc-audio-processing.md

**记忆**
- LongMemEval: https://arxiv.org/abs/2410.10813 ; LoCoMo: https://arxiv.org/abs/2402.17753
- HaluMem: https://arxiv.org/abs/2511.03506 ; MINJA: https://arxiv.org/abs/2503.03704 ; MEXTRA: https://arxiv.org/abs/2502.13172
- Mem0: https://arxiv.org/abs/2504.19413 ; Zep: https://arxiv.org/abs/2501.13956 ; Generative Agents: https://arxiv.org/abs/2304.03442
- HippoRAG 2: https://arxiv.org/abs/2502.14802 ; Sleep-time: https://arxiv.org/abs/2504.13171 ; Context Rot: https://www.trychroma.com/research/context-rot
- Contextual Retrieval: https://www.anthropic.com/news/contextual-retrieval ; Prompt Caching: https://docs.anthropic.com/en/docs/build-with-claude/prompt-caching
- bge-small-zh-v1.5: https://huggingface.co/BAAI/bge-small-zh-v1.5 ; FTS5: https://sqlite.org/fts5.html ; sqlite-vec: https://github.com/asg017/sqlite-vec ; RRF: https://dl.acm.org/doi/10.1145/1571941.1572114
- Instruction Hierarchy: https://arxiv.org/abs/2404.13208 ; OWASP LLM Top 10: https://genai.owasp.org/llm-top-10/ ; LlamaFirewall: https://arxiv.org/abs/2505.03574

**直播弹幕**
- DialogLab: https://research.google/blog/beyond-one-on-one-authoring-simulating-and-testing-dynamic-human-ai-group-conversations/ ; ACM: https://dl.acm.org/doi/10.1145/3746059.3747696
- Turn-taking/backchannel: https://arxiv.org/abs/2401.14717 ; Full-Duplex-Bench: https://arxiv.org/abs/2507.23159 ; M3-DuplexBench: https://arxiv.org/abs/2607.29125 ; µ-Bench: https://arxiv.org/abs/2611.34920
- OWASP Prompt Injection: https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html ; OWASP AI Agent Security: https://cheatsheetseries.owasp.org/cheatsheets/AI_Agent_Security_Cheat_Sheet.html
- bilibili_dm_lib: https://libraries.io/go/github.com%2FMatchaCake%2Fbilibili_dm_lib ; douyinLive: https://pkg.go.dev/github.com/jwwsjlm/douyinLive/v2
