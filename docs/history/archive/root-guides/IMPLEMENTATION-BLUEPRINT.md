# 实现蓝图：dsh-pet-indesktop 轻量化·超低延迟实时语音聊天（含打包）

> 细节级实施编排。所有文件/类/方法/行号取自 v4.4.0 实测测绘。围绕核心需求：
> **轻量正常安装 + 超低延迟实时语音 + 气泡显示回复 + 中文 + 设置可换模型/参考/语言 + 直播弹幕（本期必做）+ 可打包成应用**。
> 配套交接见 `HANDOFF-PROMPT.md`（当前状态 §十一）。本蓝图确认后再动代码。
> **基线**：dsh-pet-voice main（v4.4.0 快照），2026-12-16；行为规则以方向文档 §6 定稿为准。

---

## 0. 架构总纲（不可违背）

- **低延迟 ≠ 臃肿**：延迟来自「抢跑编排」（轻量代码），不来自捆重引擎。**桌宠进程/安装包不含 torch/模型**。
- **重推理外置**：ASR/TTS = 可插拔 provider，本地服务与云端**两者都必须具备**，桌宠只当客户端。
- **优先级（用户定稿，务必照此实现，勿写反）**：**总原则本地优先、云端兜底**。
  - **ASR**：本地优先（Qwen3-ASR / faster-whisper 两个本地后端，设置可切换），豆包云 ASR 兜底。
  - **TTS**：**先做显卡性能判定**——性能充足→优先本地 **GPT-SoVITS v5（nvidia50 专版）**；不足→豆包云 TTS。两条路常驻可切。
  - **性能判定前置**：首次启用语音时检测 GPU/显存（`nvidia-smi` 或 WMI Win32_VideoController）：
    NVIDIA 且显存 ≥6GB → 推荐本地 GPT-SoVITS（50 系自动选 nvidia50 包），给安装链接+指引文档 `GPT-SOVITS-安装指引.md`；
    显存不足/无 N 卡 → 默认豆包云。判定结果与推荐写进设置页提示，用户可手动覆盖。
- **麦克风/播放走 ctypes winmm**（waveIn/waveOut，纯 stdlib，零新依赖、零体积增量，与仓内 `sound_winmm.py` 对称）。
- **许可证**：桌宠 MIT；参考 Amadeus（AGPL）的**机制思路重写**，不照搬代码。
- **另起播放通道**：不复用 `VoiceChimeService`（它是整文件+深度1队列+免打扰闸，为报时设计，实时对话会被顶掉）。

## 1. 进程/线程模型与全链路数据流

```
[GUI 线程]  AppShell ──持有──> VoiceChatService（非 QObject，仿 VoiceChimeService）
                 │  状态机 idle/listening/thinking/speaking + generation 令牌
                 │
   ┌─────────────┴──────────────────────────────────────────────┐
   │ 采集线程 mic.py: waveIn 16k/mono/PCM16/100ms 帧 → 环形缓冲+预录 │
   │   └→ 能量端点(RMS+ms) ─短静音→ 推测转写提交 ─确定端点→ 复用/正式 │
   │        └→ ASR provider（豆包云 WS 流式 / 外部本地 HTTP）         │
   │             └→ 文本（partial/final）                            │
   │   ┌──────────────────────────────────────────────────────────┐│
   │   │ LLM 抢跑：ChatService.send(messages,config)（QThread worker）││
   │   │   delta 信号(GUI线程) → 攒 buffer → split_sentences 凑句     ││
   │   │      ├→ 气泡逐句刷新 show_bubble                            ││
   │   │      └→ TTS provider 分句合成（豆包云流式/外部GPT-SoVITS）    ││
   │   │           └→ PCM16 → player.py waveOut write 边收边播        ││
   │   └──────────────────────────────────────────────────────────┘│
   │ 打断：麦能量超阈(播放中) → generation+1 → ChatService.stop +      │
   │       TTS 取消 + player.reset + 清气泡队列                       │
   └────────────────────────────────────────────────────────────────┘
```

- **线程纪律**：采集/ASR/TTS 合成在后台线程；Qt 信号回调保证 GUI 线程（ChatService 全 QueuedConnection）；
  player 的 waveOut write 非阻塞可在 GUI 线程或专用线程；气泡只在 GUI 线程刷。
- **generation 令牌**：每次新回合 +1，所有异步回调校验令牌，过期即丢弃（打断干净，不串话）。

## 2. 新增文件（全部在新目录 `pet/voice_chat/`，避开行数预算）

| 文件 | 职责 | 关键约束 |
|---|---|---|
| `__init__.py` | 包标记 | 顶层轻 import |
| `hwprobe.py` | 性能判定（GPU/显存→默认后端+推荐安装） | nvidia-smi/WMI；纯逻辑可单测；见 §4.5 |
| `mic.py` | ctypes waveIn 采集 | 纯 stdlib；16k/mono/PCM16/100ms；环形缓冲+预录防吞字；设备可选 |
| `endpoint.py` | 能量端点 + 推测转写状态机 | 纯逻辑可单测；RMS 阈值+短静音/确定静音双档 |
| `asr.py` | ASR provider：本地 Qwen3/faster-whisper（优先·可切）+ 豆包云（兜底） | 不可用抛 `AsrUnavailable(code)`；顶层不 import 重依赖 |
| `tts.py` | TTS provider：本地 GPT-SoVITS v5（显卡充足优先）+ 豆包云（兜底） | 产 PCM16；分句流式；顶层轻 import |
| `player.py` | waveOut 流式播放 + 打断 | 复用 `sound_winmm.WinmmApi`（open/write/reset）；独立通道 |
| `service.py` | `VoiceChatService` 编排器 | **非 QObject**，AppShell 持引用；状态机+generation；拆句复用 `chat_reply_voice.split_sentences` |
| `settings_page.py` | `VoiceChatSettingsPage(QWidget)` + `apply_to_config()` | 仿 `voice/chime_settings.py`；独立模块 |
| `danmaku_source.py` | 弹幕采集（复制中台 bili/douyin 方案，§13） | 独立采集模块；勿走 agent_link tail；平台/房间/cookie 进设置 |
| `arbiter.py` | `InputArbiter` 输入仲裁（麦绝对优先/麦打断弹幕/混合回复） | 行为按方向 §6 定稿；批处理/冷却/相关性阈值可调 |
| `prompt_merge.py` | 麦+弹幕合并 prompt（弹幕作受控背景上下文） | 防自问自答；人格史隔离（C7/C12） |
| `bubble_gateway.py` | 气泡单一网关（show_bubble/show_alert 仲裁） | 抄 chime._bubble 五段判定；避开 _interactive_active（C3） |
| `audio_arbiter.py` | 出声仲裁（实时 waveOut vs 报时/朗读） | claim/release/preempt+租约；麦>弹幕>报时/朗读（C4） |

## 3. 逐环节实现细节

### 3.1 麦克风 `mic.py`
- ctypes 调 winmm `waveInOpen/WaveInAddBuffer/waveInStart/waveInStop/waveInClose`（对称 `sound_winmm.py:362 WinmmApi` 的 waveOut）。
- 格式 `WAVEFORMATEX`：16000Hz/单声道/16bit；缓冲 100ms（1600 样本×2 字节=3200B），多缓冲轮转。
- 回调/线程把 PCM 帧推入环形缓冲；保留最近 ~400ms 预录（防吞字首）。
- `start(device_id=None)/stop()/read_frames()`；设备枚举 `waveInGetNumDevs/waveInGetDevCaps`。
- **零新依赖**（ctypes stdlib），不碰三端构建脚本。

### 3.2 端点 + 推测转写 `endpoint.py`（取 Amadeus `_SpeculativeTranscription` 思路）
- 能量端点：帧 RMS > `ASR_ENERGY_END_RMS` 判有声；连续静音 ≥ `短静音ms`（如 300）→ **probable end**；
  ≥ `确定静音ms`（如 700）→ **definite end**。说话恢复 → invalidate 推测。
- 推测转写：probable end 即把已捕获音频提交 ASR（后台）；definite end 时若推测有效且音频不短于推测 → 复用文本（端点后等待≈0）；
  否则正式转写。防御：上次推测在跑不排队；最终音频更短则放弃。
- **云流式 ASR 适配**：豆包 WS 自身回 `utterances[].definite`，probable end 用本地能量判，definite 用服务端 definite 或本地确定静音二者先到。
- 参数进 config（`voice_chat_endpoint_short_ms`/`_long_ms`/`_rms`）。

### 3.3 ASR provider `asr.py`（本地优先，双本地引擎可切，云兜底）
- 抽象 `AsrProvider`：`start()/feed(pcm)/stop()`，回调 `on_partial(text)/on_final(text)`；`availability()`。
- **本地（优先，两个后端设置可切）**：
  - **Qwen3-ASR**：Amadeus 同款，中文好+CUDA Graphs 低延迟；外部本地服务，URL 进 config。
  - **faster-whisper**：复用 `%LOCALAPPDATA%\AIVideoStudio\cache\models` 的 large-v3-turbo（零重下）；外部本地服务。
  - 本地设 language=zh；整段或流式按服务端；推测转写（§3.2）对本地整段 ASR 收益最大。
- **豆包云（兜底）**：WS `wss://openspeech.bytedance.com/api/v3/sauc/bigmodel`，头 `X-Api-Key`+`X-Api-Resource-Id: volc.seedasr.sauc.duration`；
  4字节头+4字节长+payload，请求帧 JSON+gzip，音频帧裸 PCM 16k/16bit/mono 100ms；`utterances[].definite` 断句，`end_window_size=800`。
  协议照用户 `D:\PYMSS-RVC\douyin-live\asr_doubao_stream.py`/`asr_stream.py`（实测可用）。**按时长计费：没人说话关会话**。
  密钥走 `tts_secrets`（secret_ref `voice_chat/doubao_key`），不进 config。WS 客户端用 `websockets`（需登记依赖）或 stdlib 自实现。
- 默认后端按性能判定（§0）：有可用本地→本地，否则豆包云；用户设置可覆盖。

### 3.45 语音多轮上下文（2026-12-17 用户指令：延迟首位；记忆召回暂不做）

工程参考：Pipecat context management（assistant 历史取 **TTSTextFrame＝实际说出的文本**，
聚合器放输出端之后保打断词级精度；system instruction 置于 context 之外 survives 更新/摘要）、
OpenAI Realtime truncation（满窗截断）、ai.engineer Voice AI（边界＝输出进度而非生成完成）。

- **内存滚动窗口**：最近 `context_turns=12` 轮 + 总字数 ≤ `context_chars=2000`；
  超预算**成对**丢最旧（保 user/assistant 相邻）。纯列表拼接 µs 级，零新 I/O、零摘要调用
  （摘要＝额外 LLM 调用，违延迟首位；持久化 SessionStore 属后续批）。
- **平衡点实测（2026-12-17，真实 DeepSeek API，3 采样/档，首 token 中位）**：
  0 轮 913ms / 6 轮 1093 / 12 轮 739 / 24 轮 616 / 48 轮(2914字) 1011——
  **0–48 轮无系统性延迟增长**，网络抖动（594–1440ms）完全主导；flash 预填充极快。
  故平衡点不由延迟约束而由**字数帽**约束：2000 字帽封顶成本与最坏 prompt，
  轮数取 12（实测延迟平坦区内取更大记忆收益）；探针 `.scratch/stage56/context_latency_probe.py`。
- **播出才入史**：assistant 文本＝播放线程实际投递播出的句子累计（`_spoken_text`）；
  自然播完（done）提交整轮；**打断提交已播部分**（没播完的不算说过）；投机作废/LLM 错误轮不入史。
- **人设恒在首位**：system 发送时前置，不进窗口、不被滚掉。
- 提交在主线程（done/inbox 与打断回调），播放线程只写 `_spoken_text`（queue 建立 happens-before）。
- `stop()` 清窗口（会话级）；构造参数注入，config 键属后续设置批。

### 3.4 LLM 抢跑（接现有 ChatService）
- 照 `quick_chat.py:379 _send` 链：`SessionStore.append_message(user)` → `config=settings.active_config`+`resolve_api_key` →
  `PromptBuilder.build_messages(...)` → **先落 `_active_request_id` 再 `service.send(messages,config)`**（started 同步 emit，顺序错则回调全丢）。
- 订 `delta`：攒 buffer，`split_sentences`（`chat_reply_voice.py:151`，MAX_SENTENCE_CHARS=80）凑够一句 → 切 TTS + 刷气泡。
  **不用 ChatReplyReader**（它只在 finished 工作，整段才念，延迟不可接受）。
- 推测 LLM：probable end 拿到推测文本即可抢跑 send；definite 确认后若文本变了则 stop 重发（generation 校验）。
- 打断：`ChatService.stop()`（内部 cancel.set+resp.close）。

### 3.5 TTS provider `tts.py`（分句流式，产 PCM16；显卡充足优先本地 v5）
- 抽象 `TtsProvider`：`synth_stream(text, plan) -> Iterator[pcm16]`（流式）+ `availability()`；不可用抛 `TtsUnavailable(code)`。
- **本地 GPT-SoVITS v5（显卡充足时优先）**：HTTP 流式连用户另装的 **v5 nvidia50 整合包** `api_v2.py` 服务（默认 9880，参考 Amadeus `tts/gpt_sovits_sidecar.py`），
  参数 `text/ref_audio/ref_text/text_lang/prompt_lang`；返回 wav/pcm → 转 PCM16（注意 v5 原生 48kHz，按服务端采样率开 waveOut）。
  **模型/参考音频/参考文本/语言全在设置页配**；安装见 `GPT-SOVITS-安装指引.md`（50 系必须 nvidia50 包）。
- **豆包云（显卡不足时默认/兜底）**：HTTP SSE，`audio_params.format=pcm`（PCM16 直供 waveOut），逐片 yield；音色/语速进 config。
  参考仓内 `pet/tts/doubao.py:_fetch`（urllib+base64+SSE 拼）范式。密钥走 tts_secrets。
- 默认后端按性能判定（§0）：GPU 充足→本地 v5，否则豆包云；用户设置可覆盖。
- 分句调度：第一句立即合成+播，后续句排队流水线（合成下一句同时播当前句），句间无缝。首句缓存可选。

### 3.6 播放 `player.py`（winmm waveOut 流式）
- 复用 `sound_winmm.py:362 WinmmApi`：`open(channels=1, sample_rate=<服务端率>, bits=16)` → 循环 `write(handle, pcm)`（非阻塞~0.2ms）→
  `pending_count/reap` 回收 → 打断 `reset(handle)`（立即截断）。音量 `scale_pcm16`/`set_volume`。
- 独立通道，不碰 VoiceChimeService/QMediaPlayer。输出设备可选（waveOut 设备枚举；默认跟随系统）。
- 若服务端给 mp3（豆包默认 mp3）→ 指定 format=pcm 避免解码；外部 GPT-SoVITS 给 wav → `read_pcm16` 解。

### 3.7 气泡（显示回复）——2026-12-17 参考 D:\大肥鱼直播控制台 调度层优势改版

参考项目显示控件即本仓 speech_bubble 旧快照（排版无优势可抄），强在**调度层**：单一写入口/
优先级仲裁/时长按语速/首块音频到手才上屏/说完显式清空。迁移裁定（主代理 2026-12-17）：
- **说完就收**：service `on_done` 回调（自然播完且出声才投，gen 校验，主线程）→ 宿主收气泡；
  修「sticky 永挂挡歌词/自言」缺口。
- **owned-sticky 收口**：两宿主 `hide_voice_bubble(text)->bool`——仅 _raw_text 匹配且无
  _alert_current 时清 sticky 再 hide；修「打断后恢复链弹回」缺口；绝不代关他人气泡。
- **非 sticky + 语速 TTL**：ttl=min(12000, max(3000, 字数×180+1200))；非 sticky 使分页可用
  （修长文本只显第一页）且每次刷新重置隐藏定时器；非 sticky 被既有 sticky 提醒拦截（修覆盖提醒竞态）。
- **首音频才上屏**：sentence 投递移到首个有声 chunk 首次 write 前；TTS 失败/全静音不上屏。
- **背压**：StreamPlayer.reap()/pending_count()；写入前 pending>8 块轮询等待（3s 上限，gen 校验）——
  修「pending 只增不减/气泡领先整段音频」。
- **流式不滑动**：show_text(streaming=True) → _place(animate=False)，逐句刷新不再位移漂移。
- **同文本去重**：相同累计文本跳过重排。
- 不迁移：逐字打字机/跑马灯/say.txt 文件轮询/固定 10s 权宜 TTL（理由见调研记录 HANDOFF）。
- 完整优先级网关（bubble_gateway，C3）属后续批；本批以 owned 守卫 + 非 sticky 拦截覆盖主要竞态。

#### 3.7-old 原方案（留档）
- 服务层调宿主门面 `show_bubble(text, duration_ms, sticky=...)`（`window.py:3784` / `overlay_shell.py:2689` / `sprite_bubble.py`），返回是否上屏。
- **逐句刷新**：每凑一句更新气泡文本（sticky=True 防自动隐藏，回合结束 dismiss）。
  ⚠️ `_interactive_active`（带按钮审批气泡）期间无按钮 show_text 被静默丢弃——流式刷新需避开或检测。
- 文本度量走 `speech_bubble_text.py`（normalize/paginate），别自算。不可见/抑制时按 chime `_bubble` 范式降级系统通知。

### 3.8 打断 barge-in（全链路）——阶段 4 设计定稿（2026-12-17）
- 播放中麦能量超阈（AEC 简化：能量阈+尾 guard）→ generation+1 → `ChatService.stop()` + TTS 取消 + `player.reset()` + 清气泡/合成队列 → 转 listening。
- 真 AEC 可选二期；一期用能量阈+播放尾 guard 防回声误触（参考 Amadeus echo_guard 思路）。

**阶段 4 实现方案（能量阈一期，纯逻辑可单测；参数注入，config 键属阶段 6）**：

- **`barge_in.py` `BargeInDetector`（新增，纯逻辑）**：`feed(pcm16, *, playback_active) -> bool`。
  - 播放中：RMS ≥ `base_threshold × factor`（默认 300×3.0=900，抬高防宠物自声回声）且**连续** ≥ `trigger_ms`（默认 200ms）
    → 发一次打断并锁存；低于阈值即清零累计（~100ms 的附和「嗯嗯」不触发，难题⑥）。
  - 播放结束 → 尾 guard `tail_guard_ms`（默认 300ms）：`guarding` 保持 True、阈值仍抬高、不发打断（防房间混响/waveOut 尾误触），期满重新武装。
  - `guarding`＝播放中或尾 guard：service 据此**屏蔽常规端点/ASR 路径**——播放期宠物自声不得开 ASR/触发投机 LLM（现状缺口，一并堵上）。
  - `reset()`：清锁存/guard。打断成功后调用——此时是**有意转听**，waveOut 已截断无回声尾，不需 guard。
- **`endpoint.py` 补 `reset(speaking=False)`**：清说话/静音/已发标志；`speaking=True` 预置「正在说话中」，
  使短插话（如单字「停」，触发后即静音）仍能走 probable/definite 端点，不被重置后的 idle 吞掉。
- **service 播放期跟踪**：`_playing` Event——播放线程写出回合首个 PCM 时 set；句流结束且句队空且 `_llm_active=False` 时 clear
  （LLM 仍在流式则后续句可能再来，保持 set）。`_llm_active`：`_send_llm` 置 True，rid 匹配的 finished/error 与打断置 False。
- **`_pump` 门控**：每帧先喂 barge 检测器；发打断 → `_interrupt_playback()`；`guarding` 期间不喂端点/ASR，否则走原路径。
- **`_interrupt_playback()` 编排（每步独立容错）**：
  ① `generation += 1`（播放线程逐块校验立即停写，必须先于 reset 防 reset 后再写）→
  ② `chat.stop()` 断 LLM 流（cancel.set，无 join，快）→
  ③ `player.reset()` 截断 waveOut（**静音时刻**）→
  ④ 清句队/buffer/pending/投机门控 →
  ⑤ 重臂：state=listening、`det.reset(speaking=True)`、`barge.reset()`、**异步建连 ASR**（`_rearm_asr_async`）。
- **异步重臂（实机修正，2026-12-17）**：同步建连实测 ~700ms 会吞新句字首。改后台线程建连；
  建连期麦帧按序缓存（`_asr_pending`≤150 帧），预录环快照去掉与麦队列重叠的尾帧（qsize 去重）拼在缓存头，
  就绪事件（inbox `asr_ready`）后按序补喂——无丢帧无重复。用户触发后即静音（端点回 idle）或服务已停 → 丢弃会话（计费门控）。
  建连中 `_open_asr` 不得重复建连；SPEECH_START 的预录喂入在 connecting 期跳过（缓存已覆盖）。
- **播放写入 ≤100ms 分片、逐片 gen 校验**：打断竞态窗口内最多漏一片（原 64KB 整块最坏漏 ~1s）。
- **TTS 取消**：无独立 cancel API——播放线程 gen 校验 break，生成器 finally 关 HTTP 响应；
  若阻塞在 `open_stream` 建连/首包，返回后被 gen 校验丢弃（最坏 ~600ms 后台合成，不出声、不串话）。
- **僵尸回调守卫**：`_on_delta/_on_finished/_on_error` 除 rid 外再校验 `_llm_gen == generation`
  （stop 后队列里残留的 QueuedConnection 信号不得复活回合；现有 SPEECH_RESUME 作废路径同受益）。
- **验证门**：单测（检测器状态机/端点 reset/打断编排/pump 门控/僵尸回调）+ 实机「插话→静音」<300ms、
  转听新句、附和不触发、回声不自激（factor 实机调优）；验证表项 10 收口。

### 3.85 本地 TTS 服务生命周期 + 状态显示（2026-12-17 用户指令：随桌宠启停、状态清晰）

- **`pet/voice_chat/tts_service.py` `GptSovitsServiceManager`**（主进程持有）：
  - `probe()`：TCP 连 url  host:port 判在跑（api_v2 起来即监听，模型加载完才能合成—— readiness 以 TCP+HTTP 探测）。
  - `ensure_running()`：端口已在跑→state=running/owned=False（**用户自启的服务绝不接管/绝不杀**）；
    未跑且 autostart 开且 service_dir 配了→后台线程 Popen（`runtime\python.exe api_v2.py -a <host> -p <port>`，
    cwd=service_dir，CREATE_NO_WINDOW）→state=starting→轮询就绪（≤180s，模型加载实测 ~15s）→running/owned=True；
    超时/异常→failed+reason。**不阻塞 UI 线程**。
  - `stop_owned()`：仅 owned=True 时 terminate（+wait/kill 兜底）；退出/停语音对话时调。
  - 状态落盘 `AppData/dsh-pet-standalone/voice-tts-service.json`：
    `{state: starting|running|stopped|failed, pid, owned, url, reason, updated_at}`（主进程唯一写者）。
- **AppShell**：`_sync_voice_chat_service` 启动分支且 backend=gpt_sovits → manager.ensure_running()；
  停止/退出分支 → stop_owned()。manager 懒构建（service_dir/url 从 config）。
- **设置「语音对话」域顶部状态行**（独立进程只读）：读状态文件 +  live TCP probe（probe 优先判 running/stopped，
  starting/failed/owned 从文件）；QTimer 2s 刷新（对话框开着才跑）；文案：
  「本地合成服务：运行中（桌宠管理）/ 运行中（外部启动）/ 启动中… / 已停止 / 启动失败：<reason> / 未配置服务目录」。
- **新配置键**：`voice_chat_tts_autostart`(True) / `voice_chat_tts_service_dir`("")——准入表+快照同步；
  本机预填 `D:\GPT-SoVITS-v5`（用户机实际路径，写 config 不写死代码）。
- 云后端不启停任何本地服务。服务目录不存在/脚本缺失→failed 可见原因，不崩。

### 3.9 编排器 `service.py`
- `VoiceChatService`（非 QObject，AppShell 持引用，无主 QTimer）：状态机 idle/listening/thinking/speaking；
  组装 mic→endpoint→asr→ChatService→tts→player→bubble；generation 令牌贯穿；`start()/stop()/toggle()/apply_config()`。
- 拆句复用 `chat_reply_voice.split_sentences/clean_for_speech`。

## 4. 低延迟时序与参数（目标账）

| 环节 | 目标 | 手段 |
|---|---|---|
| 端点判定 | 毫秒级 | 能量 RMS+短静音 300ms |
| 转写 | 端点后等待≈0 | 推测转写抢跑+复用 |
| LLM 首字 | 抢跑 | probable end 即 send；delta 流式 |
| TTS 首包 | ~1.5s（本地）/云流式 | 分句第一句立即合成；CUDA Graphs（外部服务侧）|
| 播放起播 | 首句到即播 | waveOut 边收边写 |
| 打断 | 立即 | reset+stop+generation |

参数全进 config 可调；云路径零本地模型即低延迟。

## 4.5 性能判定（前置，决定默认后端 + 推荐安装）
- 新增 `pet/voice_chat/hwprobe.py`（纯逻辑+ subprocess/WMI，可单测）：
  - 取 GPU：`nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader`（`shutil.which` 解析，别写死路径）；
    无 nvidia-smi 退 WMI `Win32_VideoController`（ctypes/comtypes 或 subprocess powershell）。
  - 判据：NVIDIA 且显存 ≥6GB → `local_recommended=True`；50 系（名字含 RTX 50 / Blackwell / sm_120）→ `nvidia50=True`。
  - 输出 `{gpu_name, vram_mb, local_recommended, nvidia50, driver}`。
- 首次启用语音时跑一次，结果缓存进 config（`voice_chat_hw_*`）；设置页据此显示推荐：
  - `local_recommended` → 提示「检测到 <GPU>，推荐本地 GPT-SoVITS v5」+ 打开 `GPT-SOVITS-安装指引.md` / 下载链接
    （50 系给 nvidia50 包链接）；TTS 默认本地、ASR 默认本地。
  - 否则 → 提示「显卡不足，默认豆包云」；TTS/ASR 默认豆包云。
  - 用户可手动覆盖默认后端（设置切换）。
- 本机实测基线：RTX 5060 Laptop 8GB → local_recommended=True、nvidia50=True → 推荐 v5 nvidia50（10.6GB）。

## 5. 配置键 + 设置页

### 5.1 新增 config 键（前缀 `voice_chat_*`，**手工登记三处+测试快照**，文档「自动收编」是假的）
`voice_chat_enabled`(False) / `_asr_backend`(qwen3|whisper|doubao_cloud) / `_asr_url` / `_asr_language` /
`_tts_backend`(gpt_sovits|doubao_cloud) / `_tts_url` / `_tts_model_gpt` / `_tts_model_sovits` /
`_tts_ref_audio` / `_tts_ref_text` / `_tts_language` / `_tts_voice`(豆包音色) /
`_input_device` / `_output_device` / `_interrupt_enabled` / `_bubble_enabled` /
`_endpoint_short_ms` / `_endpoint_long_ms` / `_endpoint_rms` / `hotkey_voice_chat` /
`_danmaku_enabled`(False) / `_danmaku_platform`(off|bili|douyin) / `_danmaku_room_id` / `_danmaku_batch_window_ms` / `_danmaku_cooldown_ms`。
弹幕 cookie 属敏感信息：走 `secret_ref="voice_chat/danmaku_cookie"` 进 keyring，**不进 config.json**（与云密钥同纪律）。
- 登记：`config.py:_initial_data`（~1327 后）+ `reload` 白名单（1499-1665）+（需兜底）`set` 归一集合（2234-2303）+`_normalize_pet_settings`。
- **测试快照同步**：`tests/test_config_schema.py::RELOAD_WHITELIST_SNAPSHOT`（计数注释 162→新值）+ `DEFAULTS_SNAPSHOT`。
- 云密钥不进 config：`TtsField(kind="secret", secret_ref="voice_chat/doubao_key")` → `tts_secrets`（keyring，service `dsh-pet-standalone`）。

### 5.2 设置页 `settings_page.py`（**2026-12-17 用户指令改版：独立侧边栏域「语音对话」**）

> 原方案（挂「语音」域）已实施后被用户否决：功能页开一次 + 语音域翻找一次太繁琐。
> **新定稿**：侧边栏新增独立域「语音对话」（SETTINGS_DOMAIN_NAV 加 ("语音对话","voice_chat")，紧随「语音」），
> 一步直达；**兼作未来新模块的范式**（新模块 = 独立侧边栏域）。
> - 激活态：域页 = VoiceChatSettingsPage 全部行（从「语音」域迁出，「语音」域恢复报时/节日原貌）。
> - 未激活态：域页只显示「启用语音对话」开关 + 重启生效说明（复用功能页 feature_activation pending
>   写回语义，staged 不自己 save）；**不写任何 voice_chat_* 配置键**（「不写回」守卫语义保持）。
> - 域页构建放独立模块 `pet/settings_voice_chat_domain.py`（对话框行数预算红线，只留接线）。
> - 功能页卡片保留（总清单不动）；菜单/热键门控不变。

#### 5.2-old 原方案（已实施，留档）
- `VoiceChatSettingsPage(QWidget)`+`apply_to_config()`，仿 `voice/chime_settings.py:73`。
- 控件用 `settings_widgets`：ToggleSwitch（启用/打断/气泡）、ModernSelect（ASR/TTS 后端、语言、设备）、
  text（URL/模型路径/参考文本）、multiline（参考文本）、secret（云密钥）、BrowserSpinBox（端点参数）。
- TTS provider fields 可复用 `_build_field_widget` 自动生成。
- 装配三段式：构造期造页对象 → `_rebuild_domain_navigation`「语音」域 claim 行+`SettingsSection("语音对话",rows)` →
  `_write_config` 带 `is_active("voice_chat")` 闸调 `apply_to_config()`。
- ⚠️ **`modern_settings_dialog.py` 正好 2722 行=预算 2722**：新页一律独立模块，对话框只留接线，涨行同步校准 `tests/test_architecture.py:310`（带日期注释）。

## 6. 中文 + 可替换模型/参考/语言
- 豆包云：天然中文，设置选音色。
- 外部 GPT-SoVITS：v2Pro/v2/v3 多语言；中文=换中文参考音频+参考文本+`_tts_language=zh`（引擎支持，改参数不改引擎）。
- 设置页可换：GPT/SoVITS 权重路径、参考音频、参考文本、语言、ASR/TTS 后端、云密钥。换模型不动桌宠代码。
- 中文参考音频/模型：用户已确认自备。旧路径 `D:\Users\21903\Documents\GPT SoVITS-RCV 语音模型` 已删除；同款 v2 中文训练权重幸存于
  `D:\大肥鱼直播控制台\third_party\gpt-sovits\voices\默认-鸣潮V2\`（鸣潮-e10.ckpt + 鸣潮_e10_s5220.pth + 参考音频.wav，2026-12-16 核实），是否采用由用户定。

## 7. 功能模块/热键/菜单接入
- **功能 id**：`features.py::FEATURES` 加 `FeatureSpec(id="voice_chat", category=CATEGORY_VOICE, menu_action_ids=("voice_chat_toggle",), config_keys=(全部 voice_chat_*), requires=("chat",), optional_deps=("voice",), needs_network=True, needs_paid=True, batch=BATCH_THIRD, ...)`。
  **不动 MIGRATION_BASELINE**（新模块老用户默认关，功能页可开）。功能页卡片自动出现。
- **三层门控**：菜单 `registry.available_ids`（feature 投影）/ 设置页 `is_active` 双处 / 执行层 `_voice_chat_wanted` 早退。
- **热键**：`hotkeys.py:ACTIONS["voice_chat_toggle"]="hotkey_voice_chat"`+`ACTION_LABELS`；`app.py:_apply_global_hotkeys` callbacks 加一条并按 is_active 剔除；设置行自动出现（settings_hotkeys 遍历 ACTIONS）。
- **右键菜单**：`registry.py` `_flag_toggle_spec("voice_chat_enabled","关闭语音对话","启用语音对话","chat","on_toggle_voice_chat")`+`_specs` 登记+`ACTION_LABELS/ICONS`；
  `menu_templates/modern-default-v1.json` 加节点（visible:false, section:tools）；宿主回调两处：`app.py:_wire_window` `win.on_toggle_voice_chat` + `sprite_menu_facade.py` 同名 property。

## 8. 现有文件改动清单（精确到点）
- `config.py`：_initial_data + reload 白名单 + set 归一集合 + _normalize（§5.1）。
- `features.py`：FEATURES 加 voice_chat（不动 MIGRATION_BASELINE）。
- `app.py`：AppShell.__init__ 声明+条件创建；新增 `_voice_chat_wanted/_ensure/_sync/toggle_voice_chat_mode/_hotkey_voice_chat`；
  `start()`(2750 后)+**`_apply_external_config_change()`(2129 后)** 各加 `_sync_voice_chat_service()`（**漏后者=死开关事故**）；
  `_on_about_to_quit`(3252 旁) stop+置 None；`_wire_window`(638 旁) on_toggle_voice_chat；`_apply_global_hotkeys` bindings/callbacks。
- `hotkeys.py`：ACTIONS+ACTION_LABELS 各 1 行。
- `context_menus/registry.py`：ACTION_LABELS/ICONS+_build_voice_chat_toggle+_specs。
- `menu_templates/modern-default-v1.json`：加节点。
- `sprite_menu_facade.py`：on_toggle_voice_chat property。
- `modern_settings_dialog.py`：构造页对象+语音域装配+_write_config（只接线，校准行数预算）。
- `requirements.txt`：仅当引入新包（如 websockets）；同步复查 build_onedir.ps1 排除清单+slim_bundle 三表+test_runtime_dependencies。

### 8.1 冲突面与改动点 C1–C13（方向 §7 / WORK-PACKAGES 归口依据）

| # | 冲突面/改动点 | 归口 |
|---|---|---|
| C1 | ChatService 接线顺序：先落 `_active_request_id` 再 send；delta 拆句不走 ChatReplyReader | WP3 |
| C2 | **助手回复朗读二次出声抑制**：chat_reply_voice 朗读与实时语音互斥（**唯一必改既有代码点**） | WP5 |
| C3 | 气泡单一网关：show_bubble/show_alert 仲裁 + chime._bubble 五段判定 + 避开 `_interactive_active` 审批态 | WP5 |
| C4 | 出声仲裁：实时 waveOut vs 报时/朗读 QMediaPlayer，claim/release/preempt+租约 | WP5 |
| C5 | 打断链路：generation 令牌 + ChatService.stop + TTS 取消 + player.reset + 清气泡/合成队列 | WP8/WP5 |
| C6 | AEC/回声与 backchannel：播放尾 guard 防误触；观众附和不视为打断 | WP8 |
| C7 | 会话隔离：语音/弹幕各独立 ChatService 实例 + SessionStore 会话，防直播噪声污染人格史 | WP3/WP5 |
| C8 | 配置键登记：defaults + reload 白名单 + set 归一 + 测试快照 + SETTINGS-CHANGE-GATES 12 字段 | WP6 |
| C9 | 设置对话框行数预算 2722：新页独立模块，涨行校准 test_architecture | WP6 |
| C10 | 功能门控与死开关：FeatureSpec 三层门 + 不动 MIGRATION_BASELINE + `_apply_external_config_change` 必挂 | WP6 |
| C11 | 弹幕采集独立性：复制 bili/douyin 采集进 `pet/voice_chat/`，勿走 agent_link tail，不依赖运行中台 | WP2 |
| C12 | 合并 prompt 语义：弹幕作受控背景上下文（「主播没提起就别主动回应」前缀），防自问自答 | WP3 |
| C13 | 依赖守卫：新 import 五处同步（requirements/构建脚本/verify 门/slim 三表/运行时依赖测试） | WP6/WP7 |

## 9. 打包成应用（轻量化）
- **入口**：`packaging/pet_entry.py`（冻结包真 __main__）；构建 `scripts/build_onedir.ps1`（无 .spec，参数内联，**onedir**）。
- **不捆重模型**：ASR/TTS 走云 HTTP/WS + 外部本地 URL；torch/transformers 已在 `--exclude-module`。麦克风/播放 ctypes 零依赖。
- **新依赖五处同步**：requirements.txt + build_onedir.ps1（--collect-all/--hidden-import）+ verify 门 + slim_bundle.py 三表（REMOVAL/FORBIDDEN/REQUIRED）+ test_runtime_dependencies。
  waveOut 必需 DLL 已在 REQUIRED_GLOBS；若新播放器需 avformat/avutil 自行加。
- **构建门顺序**：verify_bundle_tts → bridge 零依赖 → frameseq/presentmon/rapidocr 校验 → PyInstaller（PATH 剔 conda/MiKTeX）→ fix_bridge → Qt 补拷+冲突自检 → slim_bundle → check_bundle_encoding → smoke(90s)。
- **安装包**：`packaging/dsh-pet.iss`（Inno Setup 6，整目录拷贝）；**MyAppVersion 当前 4.3.0 落后，发版同步**。便携版 build 末尾打 zip。
- **体积**：现 onedir 256MB / portable 146.5MB / WebM ~124MB；加语音（ctypes+云客户端）边际极小，重模型外置不随包。
- 外部 GPT-SoVITS/ASR 服务独立分发（用户另装），桌宠设置填 URL。

## 10. 测试与守卫（必须同步才全绿）
- `test_config_schema.py`：RELOAD_WHITELIST_SNAPSHOT（计数）+DEFAULTS_SNAPSHOT。
- `test_architecture.py`：MODERN_SETTINGS_DIALOG_PY_LINE_BUDGET（涨行校准+日期）；tts provider 顶层轻 import；settings 顶层禁 chat import。
- `test_feature_modules_gating.py`：voice_chat「不出现/不启动/不写回」三例。
- `test_runtime_dependencies.py`：新依赖须 requirements 声明。
- **交付证据纪律**（AGENTS.md）：每改动交付「修改文件说明/性能分析(实测数字)/实机运行记录」三份，写 `docs/PR-REPORT-<主题>-<日期>.md` 登记 `docs/INDEX.md`。
- **设置准入门**（docs/SETTINGS-CHANGE-GATES.md）：每个新键填 12 字段表（setting_id/domain_id/default/commit_policy/dependency/migration/recovery/disclosure_level…）。

## 11. 分阶段实施 + 逐项验证表（用户确认门禁）

| # | 阶段 | 验证方法/命令 | 通过标准 | 需用户 |
|---|---|---|---|---|
| 1 | 桌宠轻量基线 | .venv 装 PySide6 等(不装 torch)+ruff/全量 pytest+`python -m pet` | 门禁全绿+桌宠正常跑（**进行中**） | 目视 |
| 2 | mic+endpoint+ASR | headless 脚本 waveIn 采集+能量端点+豆包云 ASR | 说中文→final 文本准确；端点后等待≈0 | 说 |
| 3 | LLM 抢跑+TTS 流式+player | 接 ChatService delta 拆句+豆包云 TTS+waveOut | 首句低延迟出声 | 听 |
| 4 | 打断 barge-in | 播放中插话 | 立即停转听 | 说 |
| 5 | 气泡+UI+热键+菜单+功能门控 | GUI 操作 | 气泡显回复、一键停、热键/菜单/开关生效 | 目视/操作 |
| 6 | 设置页+hwprobe+中文+换模型/参考/语言 | 设置页改配置 | 中文输出、换后端/模型/语言生效 | 操作 |
| 7 | **弹幕核心输入**（本期必做） | 采集+InputArbiter 用例+真实直播间 | 麦打断弹幕/混合回复/筛选限流生效；不叠音 | 操作/听 |
| 8 | 外部本地服务（GPT-SoVITS v5+本地 ASR，可选） | 另装服务+桌宠连 URL | 本地中文流式低延迟、后端可切 | 听 |
| 9 | 打包+端到端 | build_onedir.ps1 + iss | 轻量安装包/便携版跑通全链路 | 安装实测 |

每阶段做完用户实测确认才进下一项；性能给实测数字。

## 12. 风险与坑（明文事故）
1. **死开关**：漏 `_apply_external_config_change` 挂钩 → 独立设置进程保存后本次运行不生效。必挂。
2. **复用 VoiceChimeService 做流式** → 被报时/台词顶掉、打断只能私有 API。另起 player。
3. **信文档「config 自动收编 provider 键」** → 不存在，手工登记三处+快照。
4. **设置对话框行数顶预算 2722** → 新页独立模块，涨行校准预算常量。
5. **ChatService started 同步 emit** → 先落 request_id 再 send，否则回调全丢。
6. **气泡 _interactive_active 丢弃无按钮 show_text** → 流式刷新避开审批态。
7. **依赖扫描守卫** → 新 import 必须 requirements 声明+复查构建排除/slim 表。
8. **代理卡 torch R2** → 桌宠本体不装 torch；外部服务侧用 uv export+pip 配方/SJTU 镜像。
9. **shell 坑** → curl.exe、PYTHONUTF8、python -c 多语句写临时脚本、cmd 同行 %K% 不展开。

## 13. 弹幕核心输入（本期必做，行为已定稿；2026-12-16 同步取代旧「未来扩展/预留」口径）

**弹幕是本期必做核心输入**（用户定稿，不是未来扩展）。行为规则以方向文档 §6 定稿为准；中台**只作参考、不是依赖**。

- **来源 = 复制中台采集方案进桌宠**（C11）：参考 `D:\大肥鱼直播控制台` 的 `bili_capture.py`/`douyin_capture.py` + 抓取库，
  复制集成进 `pet/voice_chat/danmaku_source.py`（独立采集模块，**勿走 agent_link tail**）。平台/房间号/cookie 在桌宠设置里配
  （cookie 走 keyring，见 §5.1）；**桌宠自带采集、不依赖运行中的中台**。
- **中台参考面**（只参考做法，不连它的服务）：
  - 事件形态：弹幕/进场/关注/礼物/醒目留言统一事件（含 `source` 字段）；`data/events.jsonl` 断点续读+补播 120s 的做法。
  - `GET /context/live` 的去重（类型+昵称+正文 120s）、相关性（模型判+规则兜底，不卡回复链路）、摘要 320 字做法。
  - `speech_arbiter.py` 的 claim/release/preempt+租约 120s **模式**（进程内实现）。其「观众弹幕>麦克风」优先级**不采用**。
- **输入仲裁（方向 §6 定稿，arbiter.py 实现）**：
  - **麦克风绝对优先**；麦到达立即取消在跑弹幕的 LLM+TTS+播放，转回麦。
  - **混合回复**：麦在说话→未消费弹幕附在麦回复后一句总结（总结即消费，标记后不再独立触发）；麦闲+弹幕有新内容→冷却后独立批处理回复。
  - **相关性筛选+限流**：只回提问/互动/礼物/醒目留言；批处理+冷却防刷屏；水弹幕不逐条回。
  - 批处理窗口/冷却/相关性阈值为可调默认（`_danmaku_batch_window_ms`/`_danmaku_cooldown_ms`），数值调优延后。
- **数据流**：弹幕文本**跳过 ASR/端点** → InputArbiter → 合并 prompt（C12，弹幕作受控背景上下文）→ LLM → 分句 → TTS → player + 气泡网关。
  麦克风走完整 ASR 链。出声仲裁优先级：**麦 > 弹幕 > 报时/朗读**（C4）；气泡走单一网关（C3）。
- **会话隔离**（C7）：弹幕回复用独立 ChatService 实例 + SessionStore 会话，防直播噪声污染人格史。
- backchannel（观众附和）不视为打断（难题⑥，WP8）。

---

**当前未改任何桌宠产品代码**（仅仓库基线与文档）。阶段 1 进行中，状态见 `HANDOFF-PROMPT.md` §十一；弹幕为本期核心必做（§13），行为按方向 §6 定稿。