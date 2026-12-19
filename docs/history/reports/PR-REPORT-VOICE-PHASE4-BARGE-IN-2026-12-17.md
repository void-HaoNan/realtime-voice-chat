# PR 报告：语音阶段 4 — 打断 barge-in（能量阈一期）

日期：2026-12-17 ｜ 分支：`feat/voice-phase4-barge-in` ｜ 基线：main `1d01213`（阶段 3 收口）
设计定稿：`IMPLEMENTATION-BLUEPRINT.md` §3.8 ｜ 工单：WP8 一期（真 AEC/VAP 属二期）
验证链：`VERIFICATION-CHAIN-VOICE.md` 项 10（10/10 收口）

## 一、核心特性

播放中用户插话 → 立即停嘴转听新句（协作式打断，~200ms 让位量级）：

- **检测**：播放期麦能量阈抬高 ×3（300→900）+ **连续** 200ms 才判打断（短附和「嗯嗯」不触发，难题⑥）；
  播放结束尾 guard 300ms 防混响误触；guarding 期屏蔽常规端点/ASR 路径（堵上播放期宠物自声开 ASR/投机 LLM 的自激缺口）。
- **编排**（每步独立容错）：gen++ → chat.stop 断 LLM 流 → player.reset 截断 waveOut → 清句队/缓冲/投机门控 →
  重臂转听（端点预置说话中 + **异步** ASR 建连 + 帧序缓存补喂，新句不丢字首）。
- **防串话**：回调 rid + generation 双守卫（stop/打断后队列残留信号不得复活回合）；播放写入 ≤100ms 分片逐片 gen 校验。

## 二、修改文件说明

| 文件 | 增/删 | 改了什么 + 为什么 |
|---|---|---|
| `pet/voice_chat/barge_in.py` | 新增 60 行 | `BargeInDetector` 纯逻辑状态机：feed(pcm, playback_active)→bool；抬高阈连续触发/锁存/尾 guard/reset。独立模块可单测，不碰采集/端点既有契约 |
| `pet/voice_chat/service.py` | +115/−15 | ① `_pump` barge 先行 + guarding 门控；② `_interrupt_playback` 编排；③ `_rearm_asr_async` 异步建连 + `_asr_pending` 帧序缓存（预录环 qsize 去重）+ inbox `asr_ready` 补喂/静音丢弃；④ `_playing`/`_llm_active`/`_llm_gen` 播放期与回合跟踪；⑤ 回调 rid+gen 双守卫；⑥ 播放 ≤100ms 分片写入；⑦ `_open_asr` connecting 守卫 |
| `pet/voice_chat/endpoint.py` | +8/−0 | `reset(speaking=False)`：打断后重新武装；speaking=True 预置说话中，短插话（单字「停」）仍走 probable/definite 端点 |
| `tests/test_voice_chat_barge_in.py` | 新增 450 行 | 20 例：检测器状态机 7 + 端点 reset 2 + 编排/pump 门控/僵尸回调/播放期跟踪/异步重臂序 11（事件同步，无固定 sleep 赌时序） |
| `IMPLEMENTATION-BLUEPRINT.md` | +32/−1 | §3.8 设计定稿 + 异步重臂实机修正 + 分片写入 |
| `WORK-PACKAGES.md` | +4/−0 | WP8 分期注记（一期能量阈/二期真 AEC） |
| `VERIFICATION-CHAIN-VOICE.md` | +17/−6 | 项 10 实测收口 + 验证链 10/10 |
| `HANDOFF-PROMPT.md` | +7/−1 | §十一 阶段 4 状态回写 |
| `docs/INDEX.md` | +1 | 本报告登记 |

既有产品代码零改动（全部在 `pet/voice_chat/` 包内）；无新配置键（参数构造注入，config 键属阶段 6）、无迁移、无新依赖。

## 三、实现要点

- **onset→静音口径**：检测需连续 200ms 超阈（音频时间）+ ≤100ms 帧量化 + 泵 ≤15ms + 编排 ~4–11ms；
  waveOut reset 即静音时刻。日志「onset→静音 94–111ms」是泵处理口径（帧批量泵出），音频口径典型 ~210–310ms。
- **异步重臂（实机修正）**：首轮实测同步建连 690–755ms 吞新句字首 → 后台线程建连，建连期帧按序缓存
  （预录环快照去重麦队列尾帧拼头），就绪补喂；用户即静音/服务停 → 丢弃会话（计费门控）。第二轮新句完整无吞字。
- **TTS 取消**：无独立 cancel API——播放线程逐片 gen 校验 break，生成器 finally 关 HTTP；
  阻塞在建连/首包时返回后被 gen 丢弃（最坏 ~600ms 后台合成，不出声不串话）。
- **播放期门控**：guarding（播放中/尾 guard）屏蔽端点/ASR——宠物自声不得开 ASR、触发投机 LLM（阶段 3 遗留缺口）。

## 四、性能分析

实测（本机 .venv Python 3.12.10，timeit 20000 次均值；实机数字见 §五）：

- **稳态开销**：`BargeInDetector.feed` 播放中 **44.4µs/100ms 帧 = 0.044% CPU**（就是一次 frame_rms，44.1µs）；
  非播放期 **0.1µs/帧**（纯状态判断）。播放期原端点路径被屏蔽（其 frame_rms 同量级），**净增 ≈ 0**。
- **新增路径成本与触发频率**：打断编排实测 **3.8–11.0ms/次**（chat.stop cancel.set 无 join + waveOut reset + 清队列）；
  异步重臂建连 ~0.6–0.7s/次在后台线程，不占主线程；触发频率＝用户插话次数（低频交互事件）。
- **新系统调用/网络/磁盘/线程**：每次打断 1 条 ASR WS 建连（静音即丢弃，计费受控）+ 1 个短命重臂线程（建连完即退）；
  播放写入由 ~1 次/64KB 块变为 **10 次/秒 ≤100ms 分片**（write ~0.2ms/次 → ~2ms/s，0.2% CPU，换打断竞态窗口 ≤100ms）；
  无新磁盘 IO、无常驻新线程。
- **内存**：`_asr_pending` 建连期 ≤150 帧 × 3200B = **≤480KB 上界**，就绪即清；检测器 O(1) 状态；无增长型缓存。

## 五、实机运行记录

环境：本机 Win11，麦设备 1 Newmine，deepseek-flash（Clash 代理），本地 GPT-SoVITS v5（9880，鸣潮 V2 音色）。
脚本 `.scratch/stage4/barge_headless.py`，日志 `.scratch/stage4/barge-run.log`（首轮）/ `barge-run2.log`（第二轮）。

**首轮（修复前）**：3 次打断全部停嘴转听；但打断编排 690–755ms（同步 ASR 建连），新句字首有吞字迹象
（「查一下，到了」）→ 定位缺陷，改异步重臂 + 帧序补喂（测试先行 4 例红→绿）。

**第二轮（修复后，12 播放回合，用户全程亲测并确认「没问题」）**：
- 场景 A 打断 ×4：onset→静音 **94/94/101/111ms**（泵口径），编排 **3.8–11.0ms**；
  重臂 ~0.6–0.7s 就绪，新句完整转写（「好了好了，别说了。」「现在再查一下时间。」）并正确回复——转听不吞字。
- 场景 B 附和：短附和回合（期最大 RMS 542 < 阈 900）未触发打断，继续说完。
- 场景 C 防自激：安静播放回合最大 RMS **94–542**，全部低于抬高阈 900，**零误触发**；
  本机音量下回声水平 ~100–540 RMS，factor=3.0 余量充足（无需调参）。
- 收尾：打断 4 次 / 播放 12 回合，无崩溃无串话。

无法自动验证的部分：听感（停嘴是否干脆、新句是否自然）由用户本人判定——两轮均用户确认（首轮「正常」、第二轮「没问题」）。

## 六、测试与验证

| 门 | 命令 | 结果 |
|---|---|---|
| 静态检查 | `ruff check pet/ tests/` | All checks passed! |
| 聚焦（红→绿） | `test_voice_chat_barge_in.py` | 开发期红（模块缺失/断言失败）→ **20 passed** |
| 语音族 | `test_voice_chat_*` 7 文件（offscreen） | **80 passed**（含阶段 2/3 既有 60 例零回归） |
| 全量 | `python -m pytest -q`（offscreen + 干净 APPDATA，脱离会话树） | **9149 passed, 16 skipped, 0 failed，1158.77s（19:18）**（08:49–09:09；+20 例 barge-in；期间阶段 5/6 批次子代理并行落文件，批末总门禁统一复验） |
| 时序族满载复跑 | `test_voice_chat_*` 7 文件 ×3 并行（全量门禁同时在跑＝真实满载） | **80 passed ×3 全绿**（5.17/5.19/5.16s） |

## 七、已知限制与后续

- 能量阈一期：极大音量回声（>900 RMS）理论上可自激——本机实测余量充足；真 AEC（WebRTC AEC3/speexdsp）与
  VAP backchannel 预测属 WP8 二期，能量阈防不住时再上。
- 打断参数（factor/trigger/guard）构造注入，设置页 config 键属阶段 6。
- 气泡清除/出声仲裁（C4/C5 的气泡侧）属阶段 5；本期 player 独立通道无气泡接线。
- 打断后 LLM 已生成未播文本直接丢弃（不做断点续说）——行为定稿如此。

## 八、风险与回滚

- 全部改动在 `pet/voice_chat/` 包内，既有产品代码零改动；无新配置键/迁移/依赖。
- 播放期端点门控是行为收紧（阶段 3 播放期端点本就应屏蔽），安静播放 12 回合零误触已实机验证。
- 回滚：git revert 合并提交（barge_in.py 移除 + service/endpoint 还原）；验证表项 10 退回未实现态。
