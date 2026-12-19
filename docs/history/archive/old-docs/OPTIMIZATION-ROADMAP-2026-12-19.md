# 优化路线图与接力包（2026-12-19）

> **状态说明（2026-12-19 更新）**：§9 待确认问题已由用户全部定稿，且仓库已完成同日清理/旧 TTS 退役/缺陷修复/热路径优化。**最新可实施的定稿方案见 [`OPTIMIZATION-PLAN-2026-12-19.md`](OPTIMIZATION-PLAN-2026-12-19.md)，冲突时以新方案为准**；本文保留为调研基线与引用来源。

> 基线：分支 `master`，HEAD `75ec248`，工作区含未提交改动（见 §11）。
> 用途：本文是 2026-12-18/19 多轮审计、设置重构、语音性能调研与直播弹幕调研的总交接包；
> 下一会话从这里接手，按 §10 顺序推进。唯一状态入口仍是 [`../HANDOFF-PROMPT.md`](../HANDOFF-PROMPT.md)。
> 本地临时交接目录 `.scratch/` 已按用户要求清理，交接内容以本文与 `HANDOFF-PROMPT.md` 为准。

---

## 0. 一句话总结

把当前「能跑的全功能桌宠 + 实时语音引擎」收敛成**轻量核心、按需下载外部服务、一键安装、只配一个模型 API Key 即可运行**的产品；同时把语音链路延迟、记忆召回/存储、直播弹幕仲裁做工程化升级；核心 MIT 开源，直播弹幕作为私有插件隔离，便于后续拆分与商业化。

---

## 1. 目标态（用户定稿）

1. **轻量可打包**：核心安装包不内置 `torch/transformers/模型权重`，只带基础运行时；本地 ASR/TTS 等作为独立服务包，首次使用或缺失时主动引导一键下载、校验、安装。
2. **小白可运行**：安装完成后只填最关键的一个 LLM API Key 即可文字对话；语音能力首次使用时向导二选一（云 Key 或一键下载本地服务包）。
3. **统一可复用资产**：模型/API、人设、记忆、角色包、气泡样式、语音引擎只保留单一真源，聊天窗/快速对话/文件解读/看看屏幕/截图问答/主动识屏/语音对话/报时/余额统计全部共用（`pet/chat/ai_context.py` 已落地）。
4. **高度模块化**：核心引擎 `realtime_voice_chat/` 保持 Qt-free（stdlib + aiohttp）；桌宠适配 `pet/`；插件契约 `pet/plugin_api.py`；直播弹幕独立私有仓库，仅通过插件契约接入。
5. **低延迟 + 可评测**：语音回合有延迟瀑布埋点、前缀缓存布局、连接复用/预热、本地 ASR 与 barge-in 可测；记忆有离线 mini-LongMemEval 与角色扮演专项。
6. **安全默认严格**：密钥仅 keyring、日志脱敏；弹幕/文件/识屏内容标记不可信、不进 user 记忆层、不触发工具；本地服务只监听 127.0.0.1、只管理自有进程；遥测默认关闭。
7. **模块边界清晰**：设置页按能力域划分（模型与 API / AI 与对话 / 语音对话 / 语音报时 / 记忆与行为 / 直播弹幕（插件）），不重复入口、不散落 Key。

---

## 2. 核心需求清单

优先级：**P0** = 下一批必做；**P1** = 紧随其后；**P2** = 有余力再做 / 明确暂缓。

### A. 语音引擎（`realtime_voice_chat/`）

| ID | 需求 | 优先级 | 验收要点 |
|---|---|---|---|
| A1 | 麦克风采集 / 能量端点 / 预录缓冲稳定 | P0 | 麦绝对优先不变量保持；端点 160/450ms 可配置 |
| A2 | 流式 ASR 支持云（豆包）、本地 faster-whisper、本地 Qwen3-ASR | P0 | 三后端状态（未安装/模型未下载/未启动/启动中/运行中/检测失败+原因）准确 |
| A3 | 统一 LLM Provider + 共享 Key / 人设 / 思考参数透传 | P0 | `resolve_llm_provider` 透传 `thinking/reasoning_effort`；同端点 Provider 共用 Key |
| A4 | 分句流式 TTS + 首句缓存 | P0 | 首句缓存命中/失效可观测；云/本地 TTS 可选 |
| A5 | Barge-in 状态机完整 | P0 | TTS 在途可打断；假打断可恢复；backchannel 过滤；`waveOutPause/Restart` 恢复 |
| A6 | 滚动上下文只记已播文本 | P0 | 12 轮 / 2000 字、成对裁剪、system 首位的既有不变量保持 |
| A7 | 延迟瀑布埋点 | P0 | 见 §4.2 事件表；每回合可导出 JSONL |
| A8 | 前缀缓存布局优化 | P0 | 静态 system + 动态时间/记忆/召回移到最新 user 尾部；历史迟滞裁剪 |
| A9 | LLM/TTS 连接复用 + 预热 | P0 | 建连耗时不再计入首包关键路径 |
| A10 | 投机归一化 / 预算 / 命中率统计 | P1 | 命中率、误触发、节省 token 可测 |
| A11 | 本地服务生命周期 / GPU 准入 / 仅杀自有进程 | P0 | Windows Job Object 采用已落地；GPU <4GB 自动回退 CPU；外部启动服务不杀 |
| A12 | 故障处理与用户可读错误 | P0 | 缺项主动弹窗 + 一键修复，不让用户翻设置页 |
| A13 | VAD / Smart Turn / ASR 尾延迟优化 | P1 | Silero/TEN VAD + Pipecat Smart Turn 影子模式；判停 450→250–300ms |
| A14 | 端到端语音模型替换 | P2 | 明确暂缓，先做流水线优化 |

### B. 桌宠适配（`pet/`）

| ID | 需求 | 优先级 | 验收要点 |
|---|---|---|---|
| B1 | 统一设置域：模型与 API / AI 与对话 / 语音对话 / 语音报时 / 记忆行为 / 直播弹幕（插件） | P0 | 无重复 Key、无重复 Cookie、无旧 TTS 入口；侧栏职责清晰 |
| B2 | 快速对话与全部 AI 功能统一上下文并热刷新 | P0 | 改 API/人设/记忆后无需重启；`_danmaku_config_signature` 重建语音服务 |
| B3 | 启动服务进度气泡 + 缺项弹窗一键修复 | P0 | 启动时列出服务清单逐项更新，就绪后收起；缺项给原因和下载/去设置按钮 |
| B4 | 设置搜索 / 首次向导 / 旧文案清理 | P1 | 搜索覆盖所有设置；不出现「Cookie 粘贴」「Edge TTS」等旧文案 |
| B5 | 角色 / 素材 / 气泡 / 音效 / 多宠兼容 | P1 | 统一角色包人设（`load_installed_character_prompt` 已缓存）；多宠不互相抢设置 |
| B6 | 隐藏 / 托盘 / 热键不中断服务 | P1 | 隐藏后语音/弹幕继续；退出时按自有进程规则收尾 |
| B7 | 右下角通知逐句原地更新 | P0 | 已落地；长消息不丢句；`max_message_lines` 多行清单可用 |

### C. 记忆（长期记忆）

| ID | 需求 | 优先级 | 验收要点 |
|---|---|---|---|
| C1 | 四层记忆：`user` / `fact` / `lesson` / `topic` + 预算注入 | P1 | 召回 <2ms（100 条内）；预算超限裁剪不丢关键层 |
| C2 | 写操作 `ADD/UPDATE/SUPERSEDE/FORGET/NOOP` + `valid_from/valid_to/superseded_by` | P1 | 冲突更新不产生重复条目；FORGET 可审计 |
| C3 | 来源与信任：`source_type/trust/source_id` | P0 | 弹幕/文件/识屏 `trust=external`，绝不进 `user` 层、不触发工具 |
| C4 | 检索：词法 BM25 + 可选 bge-small-zh ONNX + RRF | P1 | 语义召回默认关闭；不用 FAISS/Chroma |
| C5 | 存储：SQLite 单文件 WAL + JSON 幂等迁移 | P1 | 旧 JSON 只读过渡；迁移可重入；长会话不整文件重写 |
| C6 | 超限归档不硬删 + sleep-time 整理 | P1 | 归档可查、可导出；后台整理不阻塞对话 |
| C7 | 记忆管理 UI / 导出 / 删除 | P1 | 用户可看、可删、可清空；删除即生效 |
| C8 | 评测：60–100 例 mini-LongMemEval + 角色扮演专项 | P1 | 可离线跑基线，改动前后可对比 |
| C9 | 动态时间/召回移出 system 保持前缀缓存 | P0 | 与 A8 同一布局；缓存命中 tokens 可观测 |
| C10 | SessionStore 长会话 JSON 全量序列化移出 GUI 线程 | P1 | 改 SQLite/JSONL 追加；GUI 线程无长序列化 |

### D. 直播弹幕（私有插件，暂不开源）

| ID | 需求 | 优先级 | 验收要点 |
|---|---|---|---|
| D1 | 平台接入（B站 / 抖音），登录态隔离（bit / douyinLive） | P1 | 未装插件时公开核心无直播域、无 import |
| D2 | 过滤 / 相关性 / 去重 / 限流 / 优先级 / 批处理 / 过期 | P1 | 优先级 P0 麦 / P1 礼物醒目 / P2 直接提问互动 / P3 普通闲聊 / P4 刷屏广告；有界队列 + 老化防饥饿 |
| D3 | 麦×弹仲裁：麦绝对优先、麦打断弹幕、pending 混合回复、不叠音 | P0 | 零麦回合抢占；仲裁 <5ms |
| D4 | 不可信内容隔离与提示注入防护 | P0 | 弹幕作为数据片段注入，禁止指令执行/工具调用/写 user 记忆 |
| D5 | 直播观测与熔断 | P1 | 指标：过滤精准率 ≥80–90%、高价值响应 ≤2s、普通首响 ≤3s |
| D6 | 独立许可 / 版本兼容 / 签名 | P1 | 插件独立版本、最低 core 版本声明、签名校验 |

### E. 本地服务与依赖

| ID | 需求 | 优先级 | 验收要点 |
|---|---|---|---|
| E1 | Provider / Service Registry | P0 | 单一注册表列出服务、状态、依赖、健康检查 |
| E2 | 服务包 manifest（URL/大小/SHA256/许可/健康检查/断点续传/原子安装/卸载/离线导入） | P0 | 下载失败可续传；校验失败不落盘；卸载清理干净 |
| E3 | faster-whisper / Qwen3-ASR / GPT-SoVITS 可选 + GPU 回退 | P0 | 未安装/未启动/检测失败状态准确；GPU 不足回退 CPU |
| E4 | requirements / 打包守卫 | P0 | 核心包不携带 torch；构建脚本 hidden-import 齐全 |
| E5 | 配置迁移兼容 | P0 | 旧 `edge/mimo/sapi` 配置迁移豆包；旧 `voice_chat/llm_key` 不再回写 |

### F. 安装 / 首次配置 / 更新

| ID | 需求 | 优先级 | 验收要点 |
|---|---|---|---|
| F1 | Windows onedir + NSIS 一键安装 | P0 | 快捷方式、自启、工作目录正确（已迁至本仓 `.venv`） |
| F2 | 首次向导只要求 API Key + 默认人设 + 可选服务一键装 | P0 | Key 无效时给可读错误；可跳过稍后配置 |
| F3 | 缺项引导弹窗一键下载 | P0 | 与 B3 共用组件；不重复造弹窗 |
| F4 | 应用内更新（HTTPS 可信域 / SHA256 / 回滚） | P1 | 更新源指向本仓；失败回滚 |
| F5 | 服务包独立更新 | P1 | 不随主程序发版；版本兼容声明 |
| F6 | 离线 / 便携模式 | P2 | 目录相对路径；不写注册表可选 |

### G. 异常 / 安全 / 隐私

| ID | 需求 | 优先级 | 验收要点 |
|---|---|---|---|
| G1 | 统一错误模型 + 用户文案 + 出路动作 | P0 | 每个错误有「原因 + 下一步」；不裸露堆栈 |
| G2 | Key 仅 keyring / 日志脱敏 | P0 | 已清理旧 Key；日志不出现密钥片段 |
| G3 | 提示注入隔离 / 不执行不可信指令 | P0 | 与 D4/C3 共用信任标记 |
| G4 | 本地服务仅 127.0.0.1 / 路径与大小校验 / 只杀自有进程 | P0 | 已有 `win_job.adopt`、状态文件；继续审计端口与命令注入 |
| G5 | 隐私：截图/文件仅内存、遥测默认关 | P0 | 默认不上传；可选 opt-in 明示 |
| G6 | 供应链：可信域 / 签名 / 校验 / 依赖锁定 | P1 | 下载域名白名单；checksum 不信任镜像单独声明 |

### H. 质量与验收

| ID | 需求 | 优先级 | 验收要点 |
|---|---|---|---|
| H1 | 测试分层 core / 全量保持 | P0 | `pytest -m core` ~6s；发版全量 |
| H2 | 性能基准脚本 | P1 | 延迟/召回/内存可重复测量，见 §4 |
| H3 | 故障演练 | P1 | 断网、缺服务、Key 失效、GPU OOM、进程被杀场景 |
| H4 | 用户验收清单逐项勾选 | P0 | 每批交付前由用户本人确认，见 §10 |

---

## 3. 直播弹幕 × 麦克风：补充调研与设计

### 3.1 现状不变量（保持）

- 麦克风绝对优先；麦回合期间弹幕进 pending，不抢占。
- 麦打断弹幕：取消运行中的弹幕回合，把 pending 合并进混合回复提示。
- 弹幕相关性阈值 0.3；批窗 2000ms 聚合，冷却 3000ms；礼物/舰长/醒目全权重。
- 独立弹幕 Chat；`danmaku_speak` 控制是否朗读；网页/桌面弹幕来源区分。

### 3.2 调研参考

- [DialogLab (UIST 2025)](https://duruofei.com/papers/Hu_DialogLab-AuthoringSimulatingAndTestingDynamicGroupConversationsInHybridHuman-AIConversations_UIST2025.pdf) / [ACM](https://dl.acm.org/doi/10.1145/3746059.3747696)：多人混合对话 turn-taking / backchannel / interruption。
- [Turn-taking and Backchannel Prediction (arXiv:2401.14717)](https://arxiv.org/html/2401.14717)：继续说话 / backchannel / 接话三分类。
- [Full-Duplex-Bench v1.5 (arXiv:2507.23159)](https://arxiv.org/html/2507.23159v2)：快响应系统对旁聊/背景误响应 91–93%，必须测假打断。
- [M3-DuplexBench (arXiv:2607.29125)](https://arxiv.org/html/2607.29125v2)、[µ-Bench (arXiv:2611.34920)](https://arxiv.org/pdf/2611.34920v1)。
- 安全：[OWASP Prompt Injection Prevention](https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html)、[OWASP AI Agent Security](https://cheatsheetseries.owasp.org/cheatsheets/AI_Agent_Security_Cheat_Sheet.html)、[LlamaFirewall (arXiv:2505.03574)](https://arxiv.org/html/2505.03574v1)。
- 工程：[bilibili_dm_lib](https://libraries.io/go/github.com%2FMatchaCake%2Fbilibili_dm_lib)、[bilibili-api 心跳重连实践](https://blog.csdn.net/gitblog_07150/article/details/148968319)。

### 3.3 优化方向

1. **解耦**：`DanmakuGate` 与 `InputArbiter` 分离。Gate 负责来源→相关性→去重→限流→优先级→批包；Arbiter 保持「麦优先 / 打断 / pending 混合」单一状态机。
2. **优先级分层**：P0 麦克风；P1 礼物/醒目/舰长；P2 直接提问与互动；P3 普通闲聊（默认只进背景，不朗读）；P4 刷屏/广告/命令（过滤或极低权重）。
3. **有界与防饥饿**：去重窗口、每用户/全局限流、TTL 过期丢弃、有界队列；低优先级老化提升防长期饥饿。
4. **自适应批窗与预算**：按弹幕速率在 1500–2500ms 间调整；单批最多 5 条 / 600 字；高价值事件可提前开闸。
5. **两级判定**：规则快速门（关键词/礼物/问句/长度/重复）先过滤，可选的语义边界分类器只处理边界样本，控制延迟与调用成本。
6. **信任隔离**：弹幕作为不可信数据块注入，明确「仅引用不执行」；不能触发工具、不能写 `user` 记忆、不能改人设；与 OWASP/LlamaFirewall 的隔离原则一致。
7. **输出串行与防叠音**：弹幕回复与麦回复共享输出队列；播报中不叠加；高价值可打断普通闲聊但不可打断麦。
8. **连接韧性**：心跳 + 指数退避重连 + 断线期间有界补偿/丢弃策略，避免重连风暴。
9. **可观测**：过滤命中/丢弃原因、每优先级数量、批窗时长、仲裁耗时、高价值首响。

### 3.4 预期目标

- 仲裁决策 <5ms；麦开口→播放静音 P95 ≤250ms；高价值弹幕响应 ≤2s；普通首响 ≤3s。
- 过滤精准率 ≥80–90%；零麦回合被弹幕抢占；假打断率显著低于全双工基线。

---

## 4. 研究结论与性能基线

### 4.1 本机实测（2026-12-18/19，Windows / RTX 级 GPU / Python 3.12）

| 指标 | 数值 | 备注 |
|---|---|---|
| `build_messages` 前缀 | 12.6ms → 0.084ms | `load_installed_character_prompt` lru_cache 修复后 |
| 100 条记忆召回 | 1.28–1.98ms | 带记忆 build 1.37ms |
| DeepSeek 前缀缓存第二轮 | 动态 system 0/279 vs 移 user 后 128/281 tokens | 动态内容应放 user 尾部 |
| 新建 HTTPS 连接 | `api.deepseek.com` 87.6ms；`openspeech.bytedance.com` 43.2ms | 连接复用价值明确 |
| TTFA | 1.82–2.2s | 现有链路 |
| TTS 首块 | 云 476–559ms；本地 669ms | |
| ASR 尾延迟 | 云 78–91ms；本地 Qwen3 热 0.47s、HTTP 0.65–1.38s | |
| Barge-in | 210–310ms | |
| Qwen3 冷加载 | 12–18s | 启动引导/加载中状态需覆盖 |
| GPU 共存 | 约 5.1GB / 8.1GB；桌面满载实测已用 6.5GB | GPU 准入阈值 ≥4GB 空闲 |
| 本地 whisper GPU | 0.8s 出字（3.3s 音频） | 修复 `cublas64_12.dll` 后 |

### 4.2 延迟瀑布埋点事件表（P0）

`spr` 建议字段：`speech_start`、`probable_endpoint`、`definite_endpoint`、`asr_final`、`llm_send`、`first_delta`、`first_sentence`、`tts_first_pcm`、`first_audio_written`、`barge_in`、`player_reset`、`asr_rearm`、`turn_done`；附 `prompt_tokens`、`cached_tokens`、`completion_tokens`、`tts_provider`、`asr_provider`、`speculative_hit`。

### 4.3 P0 优化清单（按序）

1. 延迟瀑布埋点 + usage/cache tokens 记录。
2. 前缀缓存布局：system 静态；动态时间/记忆/召回移到最新 user 尾部；历史迟滞裁剪。
3. LLM/TTS keep-alive + 预热；`voice_factory.resolve_llm_provider` 透传 `thinking/reasoning_effort`。
4. 投机归一化/预算/命中率统计。
5. 角色包人设缓存（已完成）。
6. 统一 AI 上下文（已完成，`pet/chat/ai_context.py`）。

### 4.4 P1 优化清单

- Silero/TEN VAD + Pipecat Smart Turn v3.2 影子模式；判停 450→250–300ms。
- 本地 ASR 投机预转写/flush；GPU 准入 ≥4GB；faster-whisper `int8_float16`/beam1/关时间戳。
- Barge-in 状态机补齐：TTS 在途、`waveOutPause/Restart` 假打断恢复、backchannel 过滤、`waveOutGetPosition` 播放头、条件 AEC3/SpeexDSP。
- TTS 预取深度 2 / warmup 就绪门 / 开场白预合成 / 5–10ms crossfade / GPT-SoVITS v2ProPlus A/B / gpt_streaming chunk 0.4–0.8s。
- 记忆离线 mini-LongMemEval；SUPERSEDE/有效性/信任；归档非硬删；SQLite WAL 单文件迁移；可选 bge-small-zh ONNX + RRF；不用 FAISS/Chroma。
- SessionStore 长会话改 SQLite/JSONL 追加，避免 GUI 线程全量序列化。

### 4.5 P2（明确暂缓）

- 端到端语音模型替换；自托管 LLM 前缀缓存/投机 prefill；WASAPI/AEC 无条件启用；结构化 user blocks/topic 情节线/时间感知检索。

### 4.6 关键论文与工程资料

- ASR/流式：Whisper-Streaming (2307.14743)、Simul-Whisper (2406.10052)、Qwen3-ASR (2601.21337)、VAD benchmark (2610.14607)、Silero/TEN VAD、Pipecat Smart Turn、LiveKit Turn Detector/eot-bench。
- 全双工/对话：Full-Duplex-Bench (2507.23159)、PACE (2608.07631)、Moshi (2410.00037)、Freeze-Omni (2411.00774)、PredGen (2506.15556)、Talker-Reasoner (2410.08328)。
- 推理系统：SGLang (2312.07104)、vLLM (2309.06180)、DeepSeek Context Caching 官方文档、pipecat-speculative-prefill、Voice AI primer、低延迟流水线 (2508.04721)。
- TTS：CosyVoice2 (2412.10117)、Kyutai TTS (2509.08753)、VoXtream (2509.15969)、X2Streaming-TTS (2608.18661)、FlashTTS (2606.09141)、Ninada (2611.10035)、GPT-SoVITS streaming、faster-whisper/CTranslate2。
- 记忆：MemGPT (2310.08560)、Generative Agents (2304.03442)、MemoryBank (2305.10250)、Mem0 (2504.19413)、A-MEM (2502.12110)、HippoRAG (2405.14831 / 2502.14802)、Zep (2501.13956)、MemoryOS (2506.06326)、MIRIX (2507.07957)、MOOM (2509.11860)、LongMemEval (2410.10813)、LoCoMo (2402.17753)、HaluMem (2511.03506)、MINJA (2503.03704)、MEXTRA (2502.13172)、CoALA (2309.02427)、Self-RAG (2310.11511)、CRAG (2401.15884)、RAPTOR (2401.18059)、Sleep-time (2504.13171)、Context Rot、Anthropic Context Engineering / Contextual Retrieval / Prompt Caching、SQLite FTS5/WAL、sqlite-vec、bge-small-zh-v1.5、RRF。
- 工程：WASAPI、waveOutGetPosition、WebRTC AEC3、SpeexDSP、Pipecat / LiveKit / Vocode / TEN。
- 语音评测：VoiceBench (2410.17196)、VoiceAgentBench (2510.07978)、τ-Voice (2603.13686)。

---

## 5. 模块划分 / 部署 / 开源与私有边界

```
┌──────────────────────────────────────────────────────────────────────┐
│ 公开仓库 realtime-voice-chat（MIT）                                   │
│                                                                      │
│  realtime_voice_chat/    核心引擎（stdlib + aiohttp，Qt-free）        │
│    mic/endpoint/asr/tts/player/barge_in/arbiter/relevance/context    │
│    service/voice_factory 契约/scheduler/secrets/tts_service/asr_*   │
│    ── 不含任何直播平台实现（danmaku 相关移入私有插件）               │
│                                                                      │
│  pet/                    桌宠适配层（PySide6）                        │
│    设置域/快速对话/AI 上下文/记忆/本地服务适配/气泡/通知/更新         │
│    plugin_api.py（建议新增：EventSource / InteractionPolicy /         │
│                   SettingsDomain / Capability 契约）                  │
│    service_pack/（建议新增：manifest、下载、校验、安装、卸载）        │
│                                                                      │
│  packaging/              公开核心安装器；service pack 管理器在公开侧   │
└──────────────────────────────────────────────────────────────────────┘
                       ▲ 仅通过 plugin_api 接入
┌──────────────────────────────────────────────────────────────────────┐
│ 私有仓库 dsh-pet-live（暂不公开）                                     │
│  dsh_pet_live/                                                       │
│    sources/      B站 / 抖音登录与弹幕连接（bit、douyinLive 隔离）     │
│    policy/       相关性 / 去重 / 限流 / 优先级 / 信任分级             │
│    orchestrator/ 直播对话编排、与麦仲裁桥接                           │
│    settings/     直播设置域（未安装/未激活时不出现）                   │
│    dashboard/    直播观测面板                                         │
│  独立版本 / 签名 / 最低 core 版本声明 / 独立许可                      │
└──────────────────────────────────────────────────────────────────────┘
```

**边界规则**

1. 公开核心不得 `import pet.plugin` 之外的私有包；`grep dsh_pet_live` 在公开仓应为零。
2. 直播设置域由插件通过 `SettingsDomain` 注册；未安装或未激活时设置页不渲染直播域。
3. 弹幕相关核心类型（`danmaku_source`、`danmaku_login`、`douyinlive_service`、`relevance` 中的直播部分）在拆分批次迁出公开仓，迁出前以兼容门控保留；拆分后公开仓版本号与插件声明最低 core 版本对应。
4. 服务包（whisper / Qwen3-ASR / GPT-SoVITS）以 manifest 描述，公开侧 `service_pack` 只负责下载/校验/安装/状态；具体运行时目录独立于主程序。
5. 插件商业化（许可/订阅）只在私有插件内校验，不污染公开核心。

---

## 6. 关键处理流程

### 6.1 语音回合 + 延迟瀑布

```
唤醒/持续监听
  → speech_start
  → 能量端点 probable / definite
  → ASR 流式 → asr_final
  → [投机] LLM 预请求（pending 轮）
  → llm_send → first_delta → first_sentence（32 字分句）
  → TTS 首块 → tts_first_pcm → first_audio_written
  → 播放中能量检测 → barge_in → player_reset → asr_rearm
  → turn_done（记录 tokens / cached_tokens / provider / 命中）
```

- 动态时间/记忆/召回拼到最新 user 尾部，system 保持静态以命中前缀缓存。
- 只有已播放文本进入滚动上下文。

### 6.2 弹幕 × 麦克风仲裁状态机

```
IDLE ──麦能量──▶ MIC_LISTENING ──definite──▶ MIC_THINKING/SPEAKING
  │                                              │
  │ 弹幕到达（任何状态）                          │ 麦结束 → 处理 pending 弹幕（混合回复）
  ▼                                              ▼
DANMAKU_GATE: 过滤→去重→限流→优先级→批包 ──▶ PENDING_QUEUE
  │                                              │
  └─ 仅 IDLE（无麦、无播报）且过批窗/高价值提前开闸 ──▶ DANMAKU_TURN
       DISPATCH → TTS/播放 → 新弹幕或麦到达则 cancel（麦到达时 pending 合并）
```

不变量：麦回合期间弹幕只入队；麦打断弹幕；输出串行不叠音；高价值不打断麦。

### 6.3 记忆写入 / 召回 / 归档

```
回合结束（仅已播文本）
  → 提取候选（规则+可选 LLM）→ 带 source_type/trust/source_id
  → 操作判定 ADD/UPDATE/SUPERSEDE/FORGET/NOOP
  → 校验（external 不进 user 层；不写工具指令）
  → SQLite WAL 单文件（valid_from/valid_to/superseded_by）
  → 超预算 → 归档表（不硬删）
  → 后台 sleep-time 整理（合并/摘要）
召回：查询 → BM25（+ 可选向量）+ RRF → 分层预算 → 注入最新 user 尾部
```

### 6.4 首次安装向导与缺失服务一键下载

```
启动/首次运行
  → 读配置与 keyring
  → 缺 LLM Key → 向导：填 Key → 校验（可读错误）→ 保存 keyring
  → 语音功能首次使用 → 二选一：
       云：填豆包语音 Key → 校验
       本地：选引擎（Qwen3-ASR / whisper / GPT-SoVITS）→ manifest → 下载（断点续传）
             → SHA256 校验 → 原子解压/安装 → 健康检查 → 写注册表
  → 任一缺失 → 启动气泡列出清单 + 缺项弹窗（原因 + 下载/去设置）
```

### 6.5 异常恢复

- 服务崩溃：状态检测（状态文件 + 健康检查）→ 自动重启（有退避）→ 超限提示用户。
- 下载失败/校验失败：保留临时文件、给出重试/离线导入入口。
- 更新失败：原子替换 + 失败回滚到上一版本。
- 进程退出：Windows Job Object 连带结束自有子进程；外部启动服务不动。

### 6.6 应用 / 服务包更新

- 应用更新：`update.json` 指向本仓，HTTPS 可信域 + 大小 + SHA256，首次下载失败回退镜像但校验不降级。
- 服务包更新：独立 manifest 版本与最低 core 版本；兼容不满足时禁用更新并说明原因。

---

## 7. 兼容性矩阵（各优化方向之间）

| 方向 | 与其它方向的兼容约束 |
|---|---|
| 统一 AI 上下文 (`ai_context`) | 所有 AI 功能共用；记忆注入走最新 user 尾部；`provider_fingerprint`/`persona_fingerprint` 触发语音服务重建 |
| 前缀缓存布局 | system 只放静态内容；动态时间/记忆/召回/弹幕片段放最新 user 尾部；与记忆 C9、直播 D4 共用同一拼装器 |
| 语音优化 | 埋点贯穿 ASR/LLM/TTS/播放；VAD/Smart Turn 与 barge-in 状态机共用端点和播放头；本地服务 GPU 准入影响 Qwen3/whisper/SoVITS 选择 |
| 本地服务 | service pack manifest 与 E2/E3 统一；GPU 准入与 A11 共用；状态机与 B3/G1 共用错误模型 |
| 记忆 | SQLite 单文件可迁；`trust` 字段与弹幕 D4/C3 共用；归档不硬删；迁移脚本幂等 |
| 直播插件 | 通过 `plugin_api` 注册设置域与事件源；输出走同一仲裁器/输出队列；不直接持有密钥（通过宿主 keyring 接口） |
| 设置体系 | 每域单一所有者；插件域可缺失；模型 API 只在「模型与 API」；人设只在「AI 与对话」 |
| 错误 / 隐私 / 安全 | 统一错误模型 + 信任分级；所有外部输入（弹幕/文件/识屏/网页）默认 external |
| 安装更新 | 核心 onedir 自带运行时；服务包独立目录；插件独立包；更新通道互不覆盖 |

---

## 8. 商业化拆分边界

- **公开核心（MIT）**：实时语音引擎、桌宠基础与全部通用 AI 功能、本地服务包管理器、更新框架。
- **私有直播插件（`dsh-pet-live`）**：B站/抖音弹幕接入、直播对话编排、直播设置域与仪表盘；独立许可，可后续做订阅/授权校验（仅插件内）。
- **可选增值**：云同步、高级素材包、托管服务等，必须显式 opt-in，默认不上传密钥与用户数据。
- 插件签名与最低 core 版本声明；核心不内置任何插件私钥或授权判断。

---

## 9. 待确认问题（含建议默认值）

| # | 问题 | 建议默认 |
|---|---|---|
| 1 | 私有直播仓库命名/归属 | 独立私有仓 `dsh-pet-live` |
| 2 | 直播商业化形态 | 先私有插件、预留 license 接口、暂不强校验 |
| 3 | 弹幕默认行为 | 默认关闭；开启后普通弹幕只气泡、高价值可朗读；批窗 2000ms/冷却 3000ms/5 条预算 |
| 4 | 「只配一个 API Key」边界 | 文字聊天只需 LLM Key；语音首次使用时二选一（豆包语音 Key 或一键下载本地服务） |
| 5 | 默认本地 ASR | 中文优先 Qwen3-ASR；显存不足回退 faster-whisper 或云 |
| 6 | 默认 TTS | 默认豆包云；GPT-SoVITS 作为可选本地下载（需参考音频） |
| 7 | 安装平台优先级/签名 | Windows onedir + NSIS 优先；评估 Windows/macOS 代码签名 |
| 8 | 运行时打包方式 | 核心 onedir 自带运行时；语音服务包独立目录 |
| 9 | 记忆 SQLite 迁移与语义召回 | P1 迁移，旧 JSON 只读过渡；语义召回默认关闭 |
| 10 | 遥测/隐私 | 默认零遥测、仅本地日志；弹幕/文件/识屏绝不自动进 user 层 |
| 11 | 更新签名/渠道/插件兼容 | 可信域 + SHA256 + 签名；插件声明最低 core 版本 |
| 12 | 公开仓许可与素材授权 | 维持 MIT；私有素材单独授权 |

---

## 10. 实施顺序与验收门

### 10.1 下一会话建议顺序

1. **先收口当前未提交改动**：按用户流程 → 用户本人实测验收（设置重构 + 本地 ASR + 统一 AI 上下文）→ 全量门禁 + 时序族×3 → 提交。
2. **P0 批次 1（语音可观测与缓存）**：A7 延迟瀑布、A8 前缀缓存布局、A9 连接复用/预热、A3 思考参数透传。
3. **P0 批次 2（设置/安装体验收口）**：B3/F2/F3 首次向导与缺项弹窗统一、E1/E2 服务注册表与 manifest、G1 统一错误模型。
4. **P0 批次 3（直播插件拆分）**：`pet/plugin_api.py` 契约定稿 → 直播代码迁出公开仓 → 门控验证公开仓零直播依赖。
5. **P1 批次 4（记忆升级）**：C3/C5 信任与 SQLite 迁移 → C1/C2/C4 检索与写操作 → C7/C8 管理与评测。
6. **P1 批次 5（语音深度优化）**：A13 VAD/Smart Turn、barge-in 状态机、TTS 预取、ASR 优化。
7. **P1 批次 6（弹幕优化，在私有仓）**：D2 优先级/限流、D4 注入隔离、D5 观测熔断。
8. **P2**：F6 离线/便携、A14 端到端模型评估等。

每批：文档先行 → 聚焦红→绿 → 用户实测 → 门禁攒批 → 交付三证据报告。

### 10.2 验收清单（必须逐项由用户本人确认后才进入下一步）

> 用法：下一会话每完成一项，把结果与证据填在「状态」列，请用户逐项确认；**用户未确认前不开始下一项工作**。

#### 批次 0 — 当前工作区收口

| # | 验收项 | 验证方式 | 状态 |
|---|---|---|---|
| 0.1 | 设置页不再出现重复 Cookie 入口、旧 TTS 入口、重复 API Key 入口 | 打开设置逐域检查 + 搜索关键词 | 待用户确认 |
| 0.2 | API 配置集中在「模型与 API」域，人设集中在「AI 与对话」域 | 目视检查侧栏与各域 | 待用户确认 |
| 0.3 | 本地 whisper 与 Qwen3-ASR 可在设置页看到准确状态（未安装/模型未下载/未启动/启动中/运行中/检测失败+原因） | 切换引擎/停服/启动服务观察状态条 | 待用户确认 |
| 0.4 | 启动桌宠时右下角气泡逐项显示服务检查/启动进度，全部就绪后自动收起 | 冷启动录屏/观察 | 待用户确认 |
| 0.5 | 核心功能缺服务/组件时主动弹窗，带原因与下载/去设置按钮 | 停掉本地 ASR/删 Key 触发 | 待用户确认 |
| 0.6 | 快速对话、聊天窗、文件解读、看看屏幕等共用同一 API/人设/记忆，修改后无需重启 | 改 Key/人设后分别测试各入口 | 待用户确认 |
| 0.7 | 语音报时使用豆包或本地 GPT-SoVITS，无旧 TTS 调用 | 触发报时并看日志/配置 | 待用户确认 |
| 0.8 | 退出桌宠时由其启动的 TTS/ASR 子进程一并结束；外部启动的服务不被杀 | 任务管理器核对 + 观察提示文案 | 待用户确认 |

#### 批次 1 — 语音可观测与缓存（P0）

| # | 验收项 | 验证方式 | 状态 |
|---|---|---|---|
| 1.1 | 每语音回合产生完整瀑布埋点（≥8 个事件）并可导出 | 跑 3 回合看 JSONL | 待开始 |
| 1.2 | 第二轮首包 tokens 缓存命中率明显提升 | 对比缓存 tokens 统计 | 待开始 |
| 1.3 | 首包延迟不再含新建 TLS 连接时间 | 延迟瀑布对比 | 待开始 |
| 1.4 | 设置页切换思考/推理强度对语音对话生效 | 抓请求体确认参数 | 待开始 |

#### 批次 2 — 设置/安装体验（P0）

| # | 验收项 | 验证方式 | 状态 |
|---|---|---|---|
| 2.1 | 首次向导只要求填 API Key，错误可读，可跳过 | 清空配置走一遍 | 待开始 |
| 2.2 | 服务包可一键下载、断点续传、校验失败不安装、可卸载 | 断网/坏包/正常三场景 | 待开始 |
| 2.3 | 所有错误有统一用户文案与「下一步」动作 | 抽查 10 个错误场景 | 待开始 |
| 2.4 | 设置搜索能搜到所有设置项 | 关键词抽查 | 待开始 |

#### 批次 3 — 直播插件拆分（P0，私有仓）

| # | 验收项 | 验证方式 | 状态 |
|---|---|---|---|
| 3.1 | 公开仓 `grep dsh_pet_live` 为零，未装插件无直播设置域 | 命令 + 打开设置 | 待开始 |
| 3.2 | 私有插件安装后直播域与弹幕功能可用 | 装插件实测 | 待开始 |
| 3.3 | 插件版本与最低 core 版本不兼容时有明确提示 | 构造不兼容版本 | 待开始 |

#### 批次 4 — 记忆升级（P1）

| # | 验收项 | 验证方式 | 状态 |
|---|---|---|---|
| 4.1 | 弹幕/文件/识屏内容标记 external，不进入 user 层、不触发工具 | 构造注入文本测试 | 待开始 |
| 4.2 | 记忆迁至 SQLite WAL 单文件，旧 JSON 幂等迁移 | 用现有数据迁移一次 | 待开始 |
| 4.3 | 记忆冲突更新走 SUPERSEDE，无重复条目 | 连续改口测试 | 待开始 |
| 4.4 | 记忆管理页可看/删/导出/清空，删除即生效 | UI 操作 | 待开始 |
| 4.5 | mini-LongMemEval 基线记录并可前后对比 | 跑评测脚本 | 待开始 |

#### 批次 5 — 语音深度优化（P1）

| # | 验收项 | 验证方式 | 状态 |
|---|---|---|---|
| 5.1 | VAD/Smart Turn 影子模式无回归，判停时间可配置降低 | 延迟瀑布对比 | 待开始 |
| 5.2 | 播放中打断可靠，假打断可恢复，backchannel 不误触发 | 实机多轮打断 | 待开始 |
| 5.3 | TTS 预取与 warmup 生效，首块延迟下降 | 延迟瀑布对比 | 待开始 |
| 5.4 | 本地 ASR 投机预转写命中率可观测 | 日志统计 | 待开始 |

#### 批次 6 — 直播弹幕优化（P1，私有仓）

| # | 验收项 | 验证方式 | 状态 |
|---|---|---|---|
| 6.1 | 优先级分层生效：P1 礼物醒目先响应，P4 广告被过滤 | 真房/模拟弹幕 | 待开始 |
| 6.2 | 麦回合期间无弹幕抢占，麦打断后 pending 混合回复 | 边说话边刷弹幕 | 待开始 |
| 6.3 | 弹幕注入无法触发工具/写人设/写 user 记忆 | 构造恶意弹幕 | 待开始 |
| 6.4 | 断线自动重连无重连风暴，指标面板可见 | 断网重连演练 | 待开始 |

---

## 11. 当前交付断点（2026-12-19）

- 分支 `master`，HEAD `75ec248`；工作区有未提交改动（见 `git status`）：设置重构后续修复、本地 whisper CUDA 修复、Qwen3-ASR 第二引擎、统一 AI 上下文、`prompt.py` 缓存、文档与测试。
- 新增未跟踪代码/测试：`pet/chat/ai_context.py`、`realtime_voice_chat/qwen3_asr_worker.py`、`tests/test_ai_context.py`、`tests/test_quick_chat_shared_settings.py`、`tests/test_qwen3_asr_worker.py`（`.workbuddy/` 未跟踪，勿动）。
- 已验证：相关 27 文件 978 passed / 2 skipped；后续聚焦 104 passed；`test_ai_context.py` 7 passed；quick_chat/chat_roleplay 89 passed；ruff 全绿。
- 未验证：全量 pytest、时序族×3、构建 onedir/NSIS、安装冒烟、发版推送。
- 未提交、未推送；**不要自行 commit/push**。
- 环境：本仓库 `.venv`（旧仓已删除）；数据目录 `C:\Users\21903\AppData\Roaming\dsh-pet-standalone`；有效 API Key 仅 keyring `provider/openai-main`；whisper 模型在 AIVideoStudio 缓存，Qwen3 模型通过 junction 指向 Amadeus 资产。
- 相关文档：[`../HANDOFF-PROMPT.md`](../HANDOFF-PROMPT.md)、[`SETTINGS-CHANGE-GATES.md`](SETTINGS-CHANGE-GATES.md)、[`PR-REPORT-SETTINGS-ASR-REFACTOR-2026-12-18.md`](PR-REPORT-SETTINGS-ASR-REFACTOR-2026-12-18.md)、[`LOCAL-ASR-安装指引.md`](../LOCAL-ASR-安装指引.md)。

---

## 12. 文档互链

- 状态唯一入口：[`../HANDOFF-PROMPT.md`](../HANDOFF-PROMPT.md)
- 工程纪律：[`../AGENTS.md`](../AGENTS.md)
- 文档索引：[`INDEX.md`](INDEX.md)
- 设置准出记录：[`SETTINGS-CHANGE-GATES.md`](SETTINGS-CHANGE-GATES.md)
- 本次重构报告：[`PR-REPORT-SETTINGS-ASR-REFACTOR-2026-12-18.md`](PR-REPORT-SETTINGS-ASR-REFACTOR-2026-12-18.md)
- 清理与退役报告：[`PR-REPORT-CLEANUP-2026-12-19.md`](PR-REPORT-CLEANUP-2026-12-19.md)、[`PR-REPORT-LEGACY-RETIRE-2026-12-19.md`](PR-REPORT-LEGACY-RETIRE-2026-12-19.md)
