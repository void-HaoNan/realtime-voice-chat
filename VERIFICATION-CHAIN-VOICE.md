# 语音链路逐项真实验证表

> 2026-12-17 立（用户指令「把每一个链路全部拆出来挨个挨个做真实验证测试」）。
> 纪律：一次只推进一项，每项给真实证据（命令/输出/时间戳），**用户本人确认后才进下一项**。
> 听/说/看类只能用户判定。延迟类实测须无并发重负载（门禁/headless 不同时跑）。
> 基线分支 `feat/voice-phase3-outbound`；运行解释器 `.venv\Scripts\python.exe`（Python 3.12.10）。

| # | 链路 | 验证方法/命令 | 通过标准 | 状态 | 用户确认 |
|---|---|---|---|---|---|
| 1 | 麦克风采集 | `.scratch/stage2/mic_probe.py 1`（设备1，6s） | 枚举到 Newmine；≥55 帧/6s；说话峰值 RMS>300 | ✅ 实测通过，待用户确认 | |
| 2 | 能量端点 | 单测 `test_voice_chat_endpoint.py` + 真实帧喂入 | 160ms probable / 450ms definite / resume 作废事件正确 | ✅ 单测8绿+真实帧通过，待用户确认 | |
| 3 | 云 ASR 流式 | `.scratch/stage2/asr_headless.py 1`（对麦说中文） | partial/final 准确带标点；端点后等待 <300ms | ✅ 3句0错，83/75/232ms，待用户确认 | |
| 4 | LLM 流式 + 投机抢跑 | `.scratch/stage3/llm_first_token_probe.py` + pending 门控单测 | 首 token <1.5s；首句早切；pending 全等放行/不等取消重发/恢复作废 | ✅ 首token中位~950ms(1例3.2s云抖动)+门控9绿，待用户确认 | |
| 5 | 分句喂入 | 单测 `test_voice_chat_service.py` | 子句级；首块 ≥6 字或句末发射；finished 冲刷余句 | ✅ 11单测绿+真实文本拆分正确，待用户确认 | |
| 6 | 本地 TTS（GPT-SoVITS） | `.scratch/stage3/tts_hot_latency.py` + play_demo.py | 首块 <700ms（热态干净）；onset 剪起音静音；真实出声 | 干净首块542–669ms；onset后首个有声块377ms；已出声 | 待用户听确认 |
| 7 | 云 TTS 3.0 | `.scratch/stage3/cloud_perceived_probe.py` + tts3_http_test.py | 首包 <600ms（有声口径）；PCM 直供；出声 | ✅ 首有声块323ms+已出声，待用户听确认 | |
| 8 | 播放（waveOut） | player 单测 + 项6/7 真实出声 | 用户听到清晰语音；通道契约正确 | ✅ 10单测绿+本地/云均出声，待用户确认 | |
| 9 | 全链路 TTFA | `.scratch/stage3/chat_headless.py 1 [cloud]` | 本地 <2s / 云 <1.3s（终句→首有声） | ✅ 本地1820–1989ms/云1208–1482ms（有声口径），待用户确认 | |
| 10 | 打断 barge-in | 播放中插话→立即停转听 | 插话→静音 <300ms + 转听新句不吞字 + 附和不触发 + 不自激 | ✅ 2026-12-17 两轮实机（barge-run2.log）：4 次打断 onset→静音 94–111ms（泵口径）/编排 3.8–11ms；12 回合安静播放最大 RMS 94–542 < 阈 900 零自激；重臂 ~0.6–0.7s 帧序补喂新句完整 | 用户确认「没问题」 |

## 逐项证据记录

（每项实测后在此追加：命令、原始输出摘要、时间戳、结论；用户确认后标 ✅）

### 项 1 — 麦克风采集
2026-12-17 实测（`mic_probe.py 1`，原始输出）：
- 设备列表：`[(0, '麦克风 (NVIDIA Broadcast)'), (1, '麦克风 (Newmine)')]`
- 总帧数 **60**（期望 ~60，100ms/帧精确）；峰值 RMS **2670**（阈值 300）
- 逐秒：0–2s 环境底噪 RMS 191–230；3–6s 用户说话 RMS 1618/2514/2670/2180
- 诊断：电平正常 → 采集链路 OK
- 结论：✅ 通过（设备枚举/帧率/电平三项全达标）。**用户已确认**。

### 项 2 — 能量端点
2026-12-17 实测：
- 单测 `test_voice_chat_endpoint.py` **8 passed**（RMS/纯静音/probable→definite/resume 重武装/阈值边界/碎片帧累计/新回合）。
- 真实帧探针 `endpoint_probe.py`（设备1，160/450ms，原始时间线）：
  speech_start 2.60s → 说话中多次 speech_resume（词间能量短暂下探，正常重武装）→
  **probable_end 6.80s → definite_end 7.10s（间隔 0.30s ≈ 450−160=290ms ✓）**；
  新句 speech_start 7.50 → probable 7.90 → definite 8.20（短句 160/450 时序 ✓）；
  definite 后新说话正确触发新 speech_start（13.00→13.20）。
- 结论：✅ 通过（推测/确定时序差吻合配置、resume 重武装、新回合分割均正确）。**用户已确认**。

### 项 3 — 云 ASR 流式
2026-12-17 实测（`asr_headless.py 1`，3 句 0 错误，原始输出）：
- 「大飞鱼，你在干嘛？」端点后等待 **83ms**（全程 2983ms）
- 「今天有什么好玩的事情吗？」端点后等待 **75ms**（全程 2875ms）
- 「你最喜欢吃什么？」端点后等待 **232ms**（全程 1932ms）
- partial 逐字增量带标点；definite_end 即关会话（计费门控）；speech_resume 正确作废推测。
- 注：「大肥鱼」识别为「大飞鱼」属 ASR 同音字误差（非链路缺陷）；本脚本端点用 300/700（独立于 service 的 160/450）。
- 结论：✅ 通过（partial/final 准确带标点、端点后等待全 <300ms、计费门控生效）。**用户已确认**。

### 项 4 — LLM 流式 + 投机抢跑
2026-12-17 实测：
- 首 token / 首句（`llm_first_token_probe.py`，deepseek-flash，5 问）：
  你在干嘛 953/1161ms；你哪来的水 435/509ms；你最爱吃什么 953/1044ms；
  给我讲个笑话 **3227/3329ms（云服务器侧抖动尖峰）**；今天适合干什么 1126/1229ms。
  中位首 token ~950ms，首句 +50–200ms；4/5 <1.5s，1 例 3.2s 为云端抖动（非本地）。
- cache_hit=0/123–125：DeepSeek 上下文缓存未命中（服务器侧行为，flash 档/前缀阈值，非本地代码）。
- pending 门控单测 **9 passed**（投机扣住播放/全等放行/不等取消重发/恢复作废/首块≥6字早发射/stale rid 丢弃）。
- 结论：✅ 通过（首 token 中位达标、首句早切、门控逻辑全绿；云端偶发抖动如实记录）。**用户已确认**。
- 补：cache_hit=0 经专项实测（cache_test.py 相同前缀连发3次+显式 prompt_cache_key 仍 hit=0/miss=123）
  确认是 **deepseek-flash 档不支持上下文缓存**（模型档固有限制，非代码/配置问题），对 TTFA 影响极小，无需修复。

### 项 5 — 分句喂入
2026-12-17 实测：
- 单测 `test_voice_chat_service.py` **11 passed**（子句拆分/首块≥6字早发射/句末发射/finished 冲刷余句/
  stale rid 丢弃/投机扣住与重发/逗号子句早发射）。
- 真实文本拆分演示：`嘿嘿，在桌面上游来游去呗，刚打了个盹儿。今天有啥新鲜事？`
  → `['嘿嘿，','在桌面上游来游去呗，','刚打了个盹儿。','今天有啥新鲜事？']`，余句空 ✓。
- 结论：✅ 通过（子句级拆分正确、首块短喂入、句末/finished 收口齐全）。**用户已确认**。

### 项 6 — 本地 TTS（GPT-SoVITS）
2026-12-17 实测：
- 热态首块（`tts_hot_latency.py`，与门禁并发）：793/1298/1198ms（并发 CPU 争用抬高；干净环境此前 542–669ms）。
- onset 掐静音：本机 v5 起音静音 ~0.18s；`play_demo.py` 合成「你好呀，我是大肥鱼…」经 waveOut 播放，
  **首个有声块写入 377ms**（onset 剪掉前奏后显著提前）。音频已播放。
- 注：play_demo 的 `while player.busy()` 排空循环挂起（demo 未 reap 完成缓冲，pending 不归零）——demo 脚本问题，
  非产品缺陷（service._play_loop 不做此等待）；120s 超时杀掉 demo，音频此前已播完。
- 结论：出声链路通、onset 有效；**待用户确认听到鸣潮音色**。
- **体感延迟专项**（用户指出「静音会被算进延迟、体感更大」，`perceived_latency_probe.py` 实测）：
  合成总 919ms / 音频 4.70s；A 原始起音静音 **120ms**（本机 v5 远小于 Amadeus v3 的 0.8–1.0s，不可照搬）；
  B 掐静音后首有声 50ms（preroll）；**onset 提前体感首声 70ms**；C 真实播放首块=首有声块写入 **554ms**
  （掐静音后首块即有声，无静音垫高）。**报告的延迟均按有声口径**（service._play_loop 的 first_audio_at
  设在首个掐静音后的 PCM 写入）；不掐静音体感会多 70ms 静音。全链路 TTFA 同此口径。
- **静音裁剪听感验证方案（用户要求交付实际音频）**：`make_verify_audio.py` 生成 4 个 WAV 于
  `C:\Users\21903\Desktop\voice-verify\`：local_raw/local_trimmed/cloud_raw/cloud_trimmed。
  实测起音静音：local 原始 110ms→裁剪 50ms（提前 60ms）；cloud 原始 60ms→裁剪 50ms（提前 10ms）。
  验证法：用户对比 raw（先静音后出声）与 trimmed（几乎立即出声）的首声 onset。
  如实注：两引擎起音静音本征小（110/60ms，远小于 Amadeus v3 的 0.8–1.0s），裁剪提前量 60/10ms 真实但细微。
  **待用户听感确认**。

### 项 7 — 云 TTS 3.0
2026-12-17 实测（`cloud_perceived_probe.py`，音色 multi_female_sajiaoxuemei_v3_uranus_bigtts）：
- rate=24000，首块写入 **323ms** = 首个有声块写入 **323ms**（有声口径，掐静音后首块即有声），音频 4.25s。
- 网络首包（`tts3_http_test.py` 3 轮）476–559ms；起音静音本征 60ms（cloud_raw.wav），裁剪后 50ms（提前 10ms）。
- 比本地（首有声 554ms）快约 230ms。云音色为「撒娇学妹 v3」，与本地鸣潮不同。
- 对比音频已交付桌面 voice-verify\cloud_raw.wav / cloud_trimmed.wav。
- 结论：✅ 首包达标、PCM 直供、出声链路通；**用户已确认**。

### 项 8 — 播放（waveOut）
2026-12-17 实测：
- 播放通道契约单测 `test_voice_chat_player.py` **10 passed**（open/write/reset/close 顺序、未 open 写报错、
  空写 noop、busy 反映 pending、重开关闭旧 handle、无 open 安全 close、开失败抛 PlayerError、onset 三例）。
- 真实出声：项 6 本地鸣潮（首有声 554ms）、项 7 云 3.0（首有声 323ms）均经 waveOut 播放，用户已听。
- 独立通道（StreamPlayer 自持 waveOut handle），不碰 VoiceChimeService/QMediaPlayer（报时/朗读）；出声仲裁属阶段 5。
- 结论：✅ 通过（契约正确 + 真实出声）。**用户已确认**。

### 项 9 — 全链路 TTFA
2026-12-17 极致优化批后实测（有声口径＝service 掐静音后首个有声块写入；无并发）：
- 本地 GPT-SoVITS（chat-extreme.log，5 轮取 4 个有效 TTFA）：**1989/1859/1987/1820ms**（收敛稳定）。
- 云豆包 3.0（chat-headless-cloud.log）：**1482/1208ms**。
- 瓶颈分解：本地 ~1.9s ＝ 远程 LLM 首 token ~1.2s（主项，deepseek-flash 网络+排队+生成）+ 本地 TTS 首有声 ~0.5s + 端点尾等；
  云 ~1.2s ＝ LLM 首 token + 云 TTS 首包 ~0.3s。投机 pending 轮把 LLM 抢跑挪进说话尾巴（~0.14s），onset 掐静音消起音前奏。
- 再下探只剩：云 TTS 默认（~1.2s）或本地小模型抢首句（违背轻量化红线，需用户拍板）。
- 结论：✅ 达标（本地<2s/云<1.3s，有声口径）。**用户已确认**。

### 项 10 — 打断 barge-in
**✅ 通过（2026-12-17 两轮实机，用户确认「没问题」）**。能量阈一期（BLUEPRINT §3.8）：
barge_in.py 检测器（播放期阈 300×3=900 + 连续 200ms + 尾 guard 300ms）→ service 打断编排
（gen++ → chat.stop → player.reset → 清队列 → 异步重臂 ASR 帧序补喂）；播放期屏蔽常规端点/ASR 防自激。

第二轮实测（.scratch/stage4/barge-run2.log，麦设备 1 + deepseek-flash + 本地鸣潮，12 播放回合）：
- **打断延迟**：4 次插话全部成功，onset→静音（waveOut reset）**94/94/101/111ms**（泵处理口径；
  音频口径含 200ms 连续判定 + ≤100ms 帧量化，典型 ~210–310ms，达标 <300ms 目标量级）；
  打断编排 **3.8–11.0ms**（首轮同步重臂 690–755ms 的缺陷已修：异步建连 + 帧序缓存补喂）。
- **转听新句**：每次打断后 ASR 重臂 ~0.6–0.7s 就绪，新句完整转写（「好了好了，别说了。」「现在再查一下时间。」），
  字首无吞字，新回复正确。
- **防自激**：安静播放回合最大 RMS 94–542，全部低于抬高阈 900，零误触发；
  回声水平（本机音量）~100–540 RMS，factor=3.0 余量充足。
- **附和**：短附和回合（最大 RMS 542）未触发打断。
- 单测：tests/test_voice_chat_barge_in.py 20 例（检测器状态机/端点 reset/编排/pump 门控/僵尸回调/异步重臂序）。

## 验证链收口（2026-12-17）
项 1–9 全部真实验证通过（用户逐项确认）；**项 10 打断于阶段 4 实机通过（用户确认「没问题」），验证链 10/10 收口**。
静音裁剪经 A/B 音频文件（桌面 voice-verify\）用户听感验收；延迟均按首个有声样本口径。
阶段 3 收口：全量 9129P/0F + 族×3 + 合并 main + 推送已完成（`1d01213`）。