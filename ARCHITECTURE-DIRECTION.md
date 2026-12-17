# 整体架构与方向设计：轻量桌宠 · 超低延迟实时语音 + 直播弹幕

> **定位**：方向 + 整体链路顶层设计，**不做具体细节优化**（细节交给后续专门会话/智能体）。
> 用户给的所有方案均为参考；本文同时参考真实工程与论文研究。一切围绕核心需求。
> **重点标注：🟢 已有可直接参考的方案 ｜ 🔴 难题（需我们设计/研究）**。
> 配套：`HANDOFF-PROMPT.md`（需求/环境/纪律/当前状态 §十一）、`IMPLEMENTATION-BLUEPRINT.md`（文件级细节，供后续会话）。
> **基线**：dsh-pet-voice main（v4.4.0 快照），2026-12-16；行为规则 §6 已定稿。

---

## 0. 核心需求（锚点，所有设计围绕它）

1. 改造现成桌宠 `dsh-pet-indesktop` v4.4.0（MIT，PySide6，组件清晰可大幅改）。
2. **超低延迟实时语音聊天**：麦→ASR→LLM→TTS→播放，气泡显示回复。
3. **直播间弹幕是必做核心输入**（不是未来扩展），与麦克风平等接入、需仲裁。
4. **中文**输出；语音模型/参考音频/参考文本/语言**设置面板可换**。
5. **轻量**：像正常软件一样安装，重模型不捆进桌宠；ASR/TTS 可插拔（本地优先、豆包云兜底，两者都要）。
6. **与原生桌宠面板/设置完全兼容**；最终**打包成轻量应用**。

## 1. 设计原则

- **低延迟 ≠ 臃肿**：延迟来自「流水线重叠 + 抢跑」的编排（轻量代码），不来自捆重引擎。
- **流水线分段、每段可独立验证**：每段设**延迟门 + 质量门**，把「管线本身的问题」与「新代码的问题」分开。
- **核心优化指标 = TTFA（time-to-first-audio，首音频延迟）**，不是总时长或 tok/s（业界共识）。
- **三大延迟杠杆**（2026  cascaded 栈收敛结论）：① 阶段重叠（streaming DAG）② 提前/推测端点+prefill ③ 子句/分句级 TTS 分块 + 背压 + 打断。
- 本地优先云兜底；与原生面板/会话/气泡/设置走既有扩展缝；弹幕核心、全影响面兼容。

## 2. 总体流水线（方向级链路）

```
[输入层]  麦克风 ──采集+端点──→ ASR ──文本──┐
          弹幕 ──WS订阅+批处理──────────────┤
                                            ▼
                              [M2 输入仲裁调度] 🔴核心难题
                                            ▼
                              [M3 LLM 流式 + 推测prefill]
                                            ▼
                              [M4 分句器（子句级）]
                                            ▼
                              [M5 TTS 流式合成]
                                            ▼
                              [M6 流式播放 + 气泡网关]
   [打断/AEC 贯穿] 🔴 ←──麦克风能量/语音活动──┘
```
每段独立验证门见 §3。

## 3. 逐段标注：已有方案 vs 难题

### M1 采集 + 端点检测 + ASR
- 🟢 **已有方案**：麦克风采集（ctypes waveIn / sounddevice）；**Silero VAD**；ASR 引擎 **faster-whisper / Qwen3-ASR / 豆包流式**（`utterances[].definite` 断句）。
- 🟢 **推测转写**：Amadeus `_SpeculativeTranscription`（短静音抢跑转写、确定端点复用）——工程已实现可参考。
- 🔴 **难题①：超低延迟端点检测的工程化调优**。端点是 STT 延迟主因（150–400ms，非算力）；hangover 700→200ms 省 ~500ms 但会打断停顿中的用户。
  推测端点（eager endpointing / speculative prefill）省 100–200ms 但**多 50–70% LLM 调用**（Deepgram Flux `EagerEndOfTurn`/`TurnResumed`/`EndOfTurn`）。
  **两缓冲模式**：可替换假设（`is_final=false`）vs 只追加已提交（`is_final=true`）。参考：Deepgram 管线指南、Amadeus、arXiv 2508.04721。

### M2 输入仲裁调度（麦克风 + 弹幕）🔴🔴 核心难题
- 🔴 **难题②：多源输入并发调度与回复语义**。**Amadeus 只有麦克风，没有这个**；参考项目没解决，需我们设计。
  涉及：优先级、抢占/排队、弹幕批处理、回复合并/独立、并发时 LLM/TTS 取消语义。
  **可参考的研究方向**：全双工对话的 turn-taking / floor transfer（§5 综述），但「主播麦克风 vs 观众弹幕」的多方仲裁是本项目特有，需自定策略（§6 给选项让用户选）。

### M3 LLM 流式 + 推测 prefill
- 🟢 **已有方案**：OpenAI 兼容 SSE 流式（桌宠 `ChatService` 现成）；**推测 prefill**（端点未确认先抢跑，确认后 commit / 变了 cancel）——Amadeus + Deepgram Flux。
- 🟢 子句级流式送 TTS：arXiv 2508.04721 `PunctuatedBufferStreamer`（正则拆句→线程安全队列→TTS 边生成边合成，实测 TTFT 0.106s / TTFA 0.678s）。
- 🔴 **难题③：麦克风+弹幕合并的 prompt 组织与回复语义**（弹幕作背景上下文还是独立回合？总结口径？防自问自答）。参考中台 `/context/live` 的 `view=mic` 弹幕加「背景，主播没提起就别主动回应」前缀的做法。

### M4 分句器
- 🟢 **已有方案**：子句级（逗号/句号界定）分块——**不是逐 token（韵律差）也不是整段（延迟高）**；桌宠 `chat_reply_voice.split_sentences/clean_for_speech`（MAX_SENTENCE_CHARS=80）现成可复用；arXiv 2508.04721 / Medium sub-500ms 一致结论。需背压/有界播放缓冲。

### M5 TTS 流式合成
- 🟢 **已有方案**：**GPT-SoVITS（v5 nvidia50，用户已有中文模型+中文参考音频）/ Aqua-TTS（CUDA Graphs 加速）/ CosyVoice 流式 / 豆包云 TTS**；首句缓存 + 连续播放（Amadeus）。
  **中文不是难题**：用户自备中文模型与中文参考音频，属配置项（模型/参考音频/参考文本/语言可换），不需换引擎。
  注意 **F5-TTS 非真流式**（chunk inference/离线 flow matching，首音频 ~628ms），选型别误当流式。
- 🔴 **难题④：首包延迟与音质/相似度权衡**（中文已解决，剩此项）。TTS 首块是易低估瓶颈；厂商宣称与第三方实测差距大
  （CosyVoice2 宣称 150ms，VoXtream/FlashTTS/CuteTTS 实测首包 ~840–2400ms）；真因果/蒸馏 token 模型才低
  （VoXtream 102ms、FlashTTS 60ms FTL、CuteTTS 37.6ms、X2Streaming-TTS 15.8ms TTFT）；**并发会放大 TTFA**（64 路约 5×）。

### M6 流式播放 + 气泡网关
- 🟢 **已有方案**：winmm waveOut 边收边写（桌宠 `sound_winmm.WinmmApi`，open/write/reset）；气泡走原生 `show_bubble/show_alert`（单一网关仲裁）。
- 🔴 **难题⑤：多出声通道仲裁**。实时语音 waveOut 与桌宠报时/朗读 QMediaPlayer 通道互不可见、可叠音；需让位钩子（参考中台 `speech_arbiter` claim/release/preempt + 租约模式，进程内实现）。

### 贯穿：打断 + AEC 🔴
- 🟢 **已有方案**：AEC 回声消除（WebRTC AEC3 / speexdsp）；打断取消路径（cancel TTS + drop buffer + reset LLM，Medium/Deepgram 共识）。
- 🔴 **难题⑥：全双工 barge-in 与 backchannel 区分**。研究热点：协作式打断需 **~200ms 内让出话语权**；最大失败模式是**把附和（「嗯嗯」）误判为打断而停嘴**。
  参考：Full-Duplex-Bench（response-first 快但被附和骗 vs floor-holding 稳但真打断慢）、综述 arXiv 2509.14515 / 2606.19453。

## 4. 核心难题清单 + 解决方向（每个难题给收集的工程/论文支撑；细节延后）

> 中文/TTS 模型**已不是难题**（用户自备中文模型+中文参考音频，配置项）。剩 6 个难题，各给解决方向。

### 🔴① 超低延迟端点检测调优
- **难点**：端点是 STT 延迟主因（150–400ms）；纯静音 hangover 调短会打断停顿中的用户；推测端点省延迟但多 LLM 调用。
- **解决方向**：**音频原生语义端点模型**（在 VAD 之上加「是否说完」判断），而非只调静音时长。
  - **Pipecat smart-turn v3**（BSD-2，真开源含训练数据/脚本）：Whisper-Tiny 编码器+浅分类器 ~8M 参数、int8 ONNX 8MB、**CPU 12ms**、23 语含中文；**每次 VAD stop 跑一次**（配 Silero），≤8s 16k PCM。→ 轻量、可直接挂桌宠，首选参考。
  - **LiveKit turn-detector v1/v1-mini**：音频原生（语义支路+声学支路），多语含中文；v1-mini CPU 可跑、代码 Apache-2.0（模型自定义许可）；300ms 预算误切 9.9% 优于 Flux 12.9%。
  - **Deepgram Flux** eager endpointing / **OpenAI semantic_vad**（eagerness 档）作云兜底参照。
  - 研究警示：arXiv 2609.11066《Less can be More》真实电话上**声学+韵律 alone 优于加文本**（加文本反增误切）→ 倾向音频原生。
  - 工程取舍：两缓冲（可替换假设 vs 已提交）+ 推测 prefill（省 100–200ms/多 50–70% 调用）按成本选。

### 🔴② 麦克风+弹幕多源仲裁与回复语义（本项目特有，核心）
- **难点**：Amadeus 只有麦克风；主播麦 vs 观众弹幕的并发优先级/抢占/批处理/回复合并需自定。
- **解决方向**：
  - **DLIOS（arXiv 2603.03060，抖音直播）**：实时弹幕快反引擎，**关键词路由**（紧急→静态话术/共情→LLM），压测零弹幕重叠、P95 效果≤180ms / LLM-to-TTS≤2.1s。→ 弹幕分级路由+批处理的最接近工程。
  - **TaoLive（arXiv 2608.15763，数字人主播）**：**单条/多条聚合两种模式**、严格延迟约束、Skills/Hooks 动态策略。→ 弹幕聚合回复模式参考。
  - **多方轮替理论**：Murder Mystery Agents（Frontiers 2025，self-selection + current-speaker-selects-next，adjacency pairs）；**DRCR（ACL 2026）** 话语连贯+响应引导上下文重写。→ 仲裁规则理论支撑。
  - **中台 speech_arbiter**（仅参考）：claim/release/preempt+租约的进程内仲裁模式。
  - 行为规则（优先级/抢占/合并）由用户选（§6）。

### 🔴③ 麦+弹幕合并 prompt 与回复语义
- **难点**：弹幕作背景还是独立回合？总结口径？防自问自答/防直播噪声污染人格史。
- **解决方向**：**DRCR（ACL 2026）** 响应引导上下文重写（多方口语/不完整话语）；**TaoLive** 聚合模式；中台 `/context/live?view=mic` 给弹幕加「背景，主播没提起就别主动回应」前缀 + 独立会话隔离人格史。→ 弹幕作受控背景上下文、麦为主回合。

### 🔴④ TTS 首包延迟 vs 音质/相似度（中文已解决）
- **难点**：首块瓶颈；厂商宣称 vs 实测差距大；并发放大 TTFA。
- **解决方向**：
  - **CosyVoice2 chunk-aware causal flow matching（arXiv 2412.10117）**：四种 mask（非因果/全因果/首块低延迟 chunk/后续近离线）一模兼流式+离线；首包公式=LM token+FM+vocoder。
  - **真低首包路线**：VoXtream（arXiv 2509.15969，102ms）、FlashTTS（arXiv 2606.09141，MTP 多 token 预测 60ms FTL/325ms FPL）、CuteTTS（arXiv 2608.08638，蒸馏 37.6ms）、X2Streaming-TTS（arXiv 2608.18661，因果 token 级 15.8ms TTFT）。
  - **GPT-SoVITS v5 + Aqua-TTS CUDA Graphs**（用户已有中文模型）作本地主路；豆包云 TTS 兜底（云首包低）。
  - 取舍：首块用低延迟 mask/蒸馏，后续块近离线保音质；控制并发；TTS 预热降抖动。

### 🔴⑤ 多出声通道仲裁
- **难点**：实时 waveOut 与报时/朗读 QMediaPlayer 互不可见、可叠音。
- **解决方向**：**音频焦点+ducking 范式**（Android audio focus / Windows 音频会话 ducking / Fire TV 语音打断）——
  优先级焦点申请、高优先抢占、低优先 duck（压低而非停）；进程内实现 claim/release/preempt+租约（中台 speech_arbiter 模式）；
  Windows 侧可借音频会话状态变化通知。→ 单一仲裁器管所有出声通道，实时语音>报时/朗读。

### 🔴⑥ 全双工 barge-in + backchannel 区分
- **难点**：协作打断需 ~200ms 让位；把附和「嗯嗯」误判为打断而停嘴是头号真实故障。
- **解决方向**：**VAP（Voice Activity Projection）系**——
  - **微调 VAP 做连续 backchannel 预测（NAACL 2025，Inoue，arXiv 2410.15929）**：区分附和 vs 真打断。
  - **多模态 VAP 同时做 EoT+backchannel（Ishii ACM 2025）**；**prompt-guided turn-taking（SIGDIAL 2025）** 文本动态控制轮替行为。
  - **多语 backchannel 含中文（IWSDS 2026）**；**SAM-VAP** 语义感知（Whisper）；VAP 基础（Ekstedt Interspeech 2023）+ VAP-Realtime 开源实现。
  - 评测：Full-Duplex-Bench（response-first vs floor-holding）；综述 2509.14515/2606.19453。
  - 工程底线：AEC（WebRTC AEC3）防回声自激 + 打断取消路径（cancel TTS+drop buffer+reset LLM）。

## 5. 已有可直接参考的工程 / 论文（🟢 清单）

**工程（低延迟管线）**
- **Amadeus**（本机克隆）：推测端点+推测转写+推测LLM、分句流式、连续播放、口型先于音频、AEC/打断。只取编排思路。
- **arXiv 2508.04721**《Toward Low-Latency End-to-End Voice Agents》：`PunctuatedBufferStreamer` 拆句→队列→TTS、多线程生产者消费者、TTS 预热；TTFT 0.106s / TTFA 0.678s。
- **Deepgram 管线指南（2026）**：端点主导 STT 延迟、eager endpointing/speculative prefill（省100–200ms/多50–70%调用）、两缓冲、TTFA 指标。
- **Medium《Engineering a sub-500ms voice agent》**：端点最便宜、子句级分块、streaming graph > model choice、打断路径。
- **Aqua-TTS / GPT-SoVITS / faster-whisper / Silero VAD / CosyVoice**：ASR/TTS/VAD 引擎。
- **桌宠原生**：`ChatService`/`SessionStore`（并发安全）/`sound_winmm`/`split_sentences`/气泡门面/设置域。
- **中台（仅参考）**：弹幕事件形态、WS 订阅、speech_arbiter 仲裁模式、/context/live 背景前缀。

**论文（全双工/turn-taking，给难题②⑥的研究方向）**
- **综述 arXiv 2509.14515**《From Turn-Taking to Synchronous Dialogue》：工程同步（FlexDuo/VITA-1.5/Freeze-Omni/MinMo）vs 学习同步（dGSLM/Moshi/SyncLLM）；4 支柱评估（Floor Transfer Offset、Interruption Response Delay、Interruption Success Rate、语义/声学）；~200ms 延迟-连贯权衡。
- **综述 arXiv 2606.19453**：实质 vs 表面全双工；协作打断需 ~200ms 让位；backchannel 误判为打断是头号失败。
- **Moshi（arXiv 2410.00037）**：首个实时全双工，80ms 帧、无需 VAD/EoT、160ms 理论/200ms 实际。
- **MiniCPM-o 4.5**：原生全双工流式、中英双语；**GLM-4-Voice（2412.02612）**：可随时打断（但非真全双工）；**Freeze-Omni（ICML 2025）**：冻结文本LLM+双工控制头。
- **Full-Duplex-Bench（arXiv 2503.04721）**：停顿/附和/轮替/打断评测；response-first vs floor-holding 权衡。

**本轮新增收集（按难题归口，详见 §4）**
- 端点①：**Pipecat smart-turn v3**（BSD-2，CPU 12ms，23 语含中文）、**LiveKit turn-detector v1/v1-mini**、Deepgram Flux、OpenAI semantic_vad、arXiv 2609.11066《Less can be More》。
- 弹幕仲裁②③：**DLIOS（arXiv 2603.03060）**、**TaoLive（arXiv 2608.15763）**、Click-to-Ask（2603.18649）、Murder Mystery Agents（Frontiers 2025）、**DRCR（ACL 2026）**、LiveAid 弹幕基准（ACL 2026）、Genda（2608.22832）。
- TTS 首包④：**CosyVoice2（arXiv 2412.10117）**、VoXtream（2509.15969）、FlashTTS（2606.09141）、CuteTTS（2608.08638）、X2Streaming-TTS（2608.18661）；F5-TTS 非流式警示。
- 出声仲裁⑤：Android audio focus/ducking、Windows 音频会话 ducking、Fire TV 语音打断。
- barge-in/backchannel⑥：**微调 VAP backchannel（NAACL 2025，2410.15929）**、多模态 VAP EoT+backchannel（ACM 2025）、prompt-guided turn-taking（SIGDIAL 2025）、多语 backchannel 含中文（IWSDS 2026）、SAM-VAP、VAP-Realtime。

## 6. 行为决策定稿（用户已逐项拍板，2026-12-16）

> 以下为**已定稿**的行为规则（不再是选项）。技术实现细节仍延后（§8）。

| 决策 | 定稿 |
|---|---|
| 输入冲突总策略 | **A 麦克风绝对优先** |
| 并发抢占 | **麦克风打断弹幕**：麦到达立即取消在跑弹幕的 LLM+TTS+播放，转回麦 |
| 弹幕回复模式 | **混合**：麦在说话→未消费弹幕附在麦回复后一句总结（总结即消费）；麦闲+弹幕有新内容→冷却后独立批处理回复 |
| 麦克风交互 | **持续监听+自动断句**（端点检测自动断句自动回；配总开关/热键；语义端点+backchannel 防误触/防附和误判）|
| 弹幕回复范围 | **相关性筛选+限流**：只回提问/互动/礼物/醒目留言，批处理+冷却防刷屏；水弹幕不逐条回 |
| 回复输出形式 | **麦克风与弹幕回复都=语音朗读+气泡显示** |
| 弹幕来源 | **复制参考项目（大肥鱼直播控制台）的采集方案**（bili/douyin 抓取）集成进当前项目，**在桌宠设置里配**（平台/房间号/cookie）；桌宠自带采集、不依赖运行中的中台 |
| 人格与音色 | **用户已有中文 GPT-SoVITS 模型+中文参考音频**；LLM 人格=大肥鱼桌宠角色 |

**仲裁语义细化（A+打断+混合）**：单一出声仲裁器，麦克风>弹幕；麦抢占取消弹幕在跑链路；弹幕批处理缓冲去重，
被麦总结后即标记消费不再独立触发；backchannel（观众附和）不视为打断（难题⑥，VAP 系处理）。
批处理窗口/冷却/相关性阈值等**数值**属细节延后（§8），给可调默认。

## 7. 与原生桌宠面板/设置的兼容面（方向级，硬要求）

- **会话**：语音/弹幕各建独立 ChatService 实例（同实例 send 互杀）+ 独立 SessionStore 会话（原子并发安全，避免直播噪声污染人格史）。
- **气泡**：单一气泡网关仲裁，借 show_alert 有界队列；抄 chime._bubble 五段判定（未上屏必改道）。
- **出声**：实时 waveOut 独立通道 + 让位钩子（防与报时/朗读叠音）；**必须抑制「助手回复朗读」类级广播二次出声**（唯一必改既有代码点）。
- **设置**：voice_chat 页挂「语音」域（festival 建卡范式）；新键登记 config 默认+reload 白名单+测试快照；一键一主守卫。
- **功能门控**：新 FeatureSpec（requires=chat），不进 MIGRATION_BASELINE（老用户默认关）；改启用需重启。
- **弹幕接入**：**复制参考项目的采集方案**（bili_capture/douyin_capture + 抓取库）集成进桌宠，独立采集模块（勿走 agent_link tail）；平台/房间号/cookie 进桌宠设置；桌宠自带采集不依赖运行中台。
- 文件级改动清单/冲突点 C1–C13 见 `IMPLEMENTATION-BLUEPRINT.md`（后续会话用）。

## 8. 细节延后清单（交给后续专门会话/智能体）

- 各模块精确接口/类/线程模型/参数默认值。
- 端点/批处理/冷却/抢占/相关性阈值的具体数值调优。
- 中文音色克隆调优、TTS 首包优化。
- AEC 选型与全双工打断、backchannel 区分实现。
- 设置页控件/配置键完整登记/测试快照（含弹幕采集配置：平台/房间/cookie）。
- 打包脚本/依赖守卫/体积控制（采集库随包或外置的取舍）。
- 弹幕采集复制集成细节/去重/事件归一/与麦仲裁接线。

---

**当前未改任何桌宠产品代码**（仅仓库基线与文档）。行为规则 §6 已定稿（2026-12-16 用户逐项拍板）；细节优化由后续会话处理。当前状态见 `HANDOFF-PROMPT.md` §十一。