# 并行分工工作包（供子智能体分批认领）

> 配套：`ARCHITECTURE-DIRECTION.md`（方向/难题/行为定稿）、`IMPLEMENTATION-BLUEPRINT.md`（文件级集成缝/冲突 C1–C13）、
> `HANDOFF-PROMPT.md`（需求/环境/纪律）。本文件把**细节工作**拆成可并行认领的工作包，先定接口契约再并行开发。
> 行为决策已定稿（方向文档 §6），工作包不得更改行为规则；数值调优在各包内给可调默认。
> 目标仓库：本地 `D:\Users\21903\Documents\dsh-pet-indesktop`，线上 `void-HaoNan/dsh-pet-voice`（公开，`main` = v4.4.0 快照，MIT）。
> **未改代码前各包先出实现方案；文档先行、与改动同步（见 §3）。**

## 0. 接口契约（先冻结，供并行开发互不阻塞）

```python
# 采集/端点/ASR（M1）
class MicSource:      start(device=None)/stop()/frames()->Iterator[pcm16_16k_mono]
class EndpointDetector: feed(pcm)->Event{probable_end|definite_end|speech_resume}
class AsrProvider:    start()/feed(pcm)/stop(); on_partial(text)/on_final(text); availability()->str

# 输入仲裁（M2）——行为定稿：麦绝对优先/麦打断弹幕/混合回复/相关性筛选+限流
class InputArbiter:   submit(source: mic|danmaku, text, meta)->Turn|null
                      # 麦到达→取消在跑弹幕链路；弹幕批处理缓冲去重、被麦总结即消费；冷却/相关性阈值可调
class DanmakuSource:  start(cfg)/stop(); on_event(evt{type,who,text,ts,priority})  # 复制中台采集方案

# LLM/分句（M3/M4）
class LlmStreamer:    send(messages,config)->Iterator[delta]; cancel()   # 复用桌宠 ChatService/provider
class SentenceSplitter: feed(delta)->Iterator[sentence]                  # 复用 chat_reply_voice.split_sentences

# TTS/播放（M5/M6）
class TtsProvider:    synth_stream(text,plan)->Iterator[pcm16]; availability()->str  # gpt_sovits外部|doubao云
class StreamPlayer:   open(rate)/write(pcm)/reset()/close(); busy()->bool  # winmm waveOut
class AudioArbiter:   claim(kind)->(ok,preempted); release(kind); preempted(kind)  # 麦>弹幕>报时/朗读
class BubbleGateway:  show(text,source,priority)->bool                   # 原生 show_bubble/show_alert 单网关
```

## 1. 工作包清单

| 包 | 范围 | 输入 | 产出 | 依赖 | 验证门 |
|---|---|---|---|---|---|
| **WP1** | M1 采集+端点+ASR | 方向§3 M1/难题①；smart-turn/LiveKit 参考 | mic.py/endpoint.py/asr.py（Qwen3+faster-whisper+豆包云）| 契约 | ASR 延迟门(端点后≈0/热态<300ms)+中文质量门 |
| **WP2** | M2 弹幕采集+输入仲裁 | 方向§6 定稿/难题②③；中台采集代码 | danmaku_source.py(复制集成)/arbiter.py/批处理 | WP1 文本接口、WP3 | 仲裁行为(麦打断/混合/筛选限流)用例 |
| **WP3** | M3/M4 LLM流式+合并prompt+分句 | 方向§3 M3/M4/难题③；ChatService | llm_stream.py/prompt_merge.py/splitter.py | 契约(复用ChatService) | LLM 首token延迟+回复质量门 |
| **WP4** | M5/M6 TTS+流式播放 | 方向§3 M5/难题④；GPT-SoVITS v5/豆包云 | tts.py(providers)/player.py | 契约 | TTS 首包延迟+音质门 |
| **WP5** | M6 气泡网关+出声仲裁+面板兼容 | 方向§7；BLUEPRINT C1–C13 | bubble_gateway.py/audio_arbiter.py/原生缝接线 | WP4 player、WP2 | 不叠音/气泡不互顶/未上屏改道 |
| **WP6** | 设置+配置+门控+热键菜单 | 方向§7；BLUEPRINT 设置/feature | settings_page.py/config键/features/热键/菜单 | 各包配置键汇总 | 设置可换模型/参考/语言/弹幕配置；门控/重启生效 |
| **WP7** | 打包+依赖守卫+体积 | BLUEPRINT 打包；requirements | build 脚本/依赖登记/slim/安装包 | 全部 | 轻量包跑通全链路 |
| **WP8** | 贯穿 barge-in/AEC/backchannel | 方向难题⑥；VAP/WebRTC AEC | aec.py/barge_in.py/backchannel 区分 | 契约(与WP1/WP4协作) | ~200ms 让位、附和不灭打断 |

> WP8 分期：**阶段 4（进行中，2026-12-17）＝能量阈一期**——barge_in.py（抬高阈值+200ms 连续+尾 guard）+
> service 打断编排（gen++→chat.stop→player.reset→重臂 ASR），设计定稿见 BLUEPRINT §3.8；
> aec.py（WebRTC AEC3/speexdsp 真回声消除）与 VAP backchannel 预测属二期，能量阈防不住的自激再上。

## 2. 并行批次建议

- **批次A（并行，互不阻塞，先冻结§0契约）**：WP1、WP3、WP4、WP8。
- **批次B**：WP2（需WP1文本接口+WP3）、WP5（需WP4 player+WP2）。
- **批次C**：WP6（汇总各包配置键）、WP7（最后打包）。
- 每包交付：实现方案→代码→**自测证据（延迟/质量实测数字）**→回归（不破坏原生面板/既有功能）。
- 冲突面（BLUEPRINT §8 C1–C13）归口：C1/C12→WP3；C2/C3/C4→WP5；C5/C6→WP8（协同 WP5）；C7→WP3/WP5；C8/C9/C10→WP6；C11→WP2；C13→WP6/WP7。

## 3. 纪律（所有包遵守）

- 行为规则以方向§6 定稿为准，不得擅改；数值给可调默认。
- 轻量：桌宠不捆 torch/重模型；GPT-SoVITS 外部服务；新依赖登记 requirements+构建守卫。
- 与原生面板/会话/气泡/设置兼容（走既有缝，见 BLUEPRINT）；改既有代码最小化（C2 必改点除外）。
- 全程中文文档；验证后才报完成；细节数值调优留可调接口。
- **文档先行、与改动同步**：每包动手前先更新相关文档（方案/状态），交付后回写实测证据；状态统一回写 HANDOFF-PROMPT §十一；
  新文档按 docs/INDEX.md 入场规则登记并互链。目的是让其他 agent 无缝接管。