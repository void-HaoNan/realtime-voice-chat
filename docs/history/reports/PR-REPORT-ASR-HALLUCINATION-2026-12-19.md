# PR 报告：本地 ASR「嗯。」幻觉误触发修复（Amadeus 思路，2026-12-19）

> **基线**：`master` @ `75ec248` + 同日未提交 Step 1/Step 2/退出/显存门修复
> **范围**：复现并修复「环境噪声被能量端点当成一句语音 → Qwen3-ASR 对静音/低噪声幻觉输出 `嗯。` → LLM 连续计数」；按 `D:\Users\21903\Documents\Amadeus` 的端点/ASR 思路加入迟滞起始阈值、最短语音时长、低信息量转写过滤与按音频时长收敛解码上限。

## 一、问题复现与根因

独立进程实测（本机麦克风 `麦克风 (Newmine)`，Qwen3-ASR 8002）：

| 输入 | 时长/能量 | Qwen3-ASR 输出 |
|---|---|---|
| 纯数字静音（全 0） | 0.5s | `嗯。` |
| 低噪声（std=30） | 0.5s / RMS≈29 | `嗯。` |
| 中噪声（std=150） | 0.5s / RMS≈148 | `。` |
| 高噪声（std=500） | 0.5s / RMS≈502 | `。` |
| 真实环境采样 11.9s | median RMS 87.6 / max 431.9 / 超 300 仅 3 个单帧尖峰 | 截出 600ms 片段 → `嗯。` |

旧端点（`rms_threshold=300`、100ms/帧、无起始迟滞/最短语音）：

- 任一 100ms 帧 ≥300 立即 `speech_start`；
- 随后静音 200ms/500ms 发 `probable_end`/`definite_end`，截出约 600ms 片段（含大量静音）送 ASR；
- Qwen3-ASR 对静音/低噪声稳定幻觉 `嗯。`，进入 LLM 后模型按历史连续接梗计数。

对照 `D:\Users\21903\Documents\Amadeus`：
- `asr/manager.py` + `asr/mic_input_service.py`：主路径用 Silero VAD（threshold 0.45、min_silence 350ms、min_speech 150ms、speech_pad 60ms、preroll 500ms）；无 VAD 时退回能量端点，起始/结束阈值 0.02/0.008（约 655/262 int16，2.5× 迟滞）。
- `asr/backends/qwen3_asr.py`：Qwen 官方模型直接 `transcribe(audio, language, context)`；`max_new_tokens` 按音频时长计算（10 token/s，最低 32、最高 256）。
- `asr/text_filter.py`：仅过滤 prompt 泄漏；`嗯。` 依赖前面的 VAD/门限阻断。

本机 `.venv` 未安装 `silero_vad`（`find_spec('silero_vad') is None`），因此本次按 Amadeus 文档化的**能量回退路径**实现等价保护，并保留后续接入 Silero VAD 的接口空间。

## 二、修改文件说明

| 文件 | 增删/改动 |
|---|---|
| `realtime_voice_chat/endpoint.py` | `EndpointDetector` 新增 `start_rms_threshold`（默认 `2.0 × rms_threshold`，默认 300→起始 600）与 `min_speech_ms`（默认 0 保持旧调用兼容）；未进入说话态时仅在帧 RMS ≥ 起始阈值时累计有效语音，低于起始阈值清零，累计达到 `min_speech_ms` 才发 `speech_start`；进入说话态后用较低 `rms_threshold` 判续说/静音形成迟滞；`reset()` 清零候选累计 |
| `realtime_voice_chat/service.py` | `VoiceChatService` 构造 `EndpointDetector(..., min_speech_ms=200)`：MicSource 100ms/帧 → 需连续 2 帧（200ms）达到起始门限才开启一轮，单帧噪声尖峰不再触发 ASR/LLM |
| `realtime_voice_chat/asr_filter.py`（新增） | 纯逻辑过滤：`speech_text_only`、`peak_frame_rms`、`is_low_information_transcript`；纯标点/符号转写一律丢弃；短语音（≤1200ms）里只有语气词（嗯/恩/唔/呃/额/啊/哦…）的低信息量结果丢弃；长句含“嗯”不丢 |
| `realtime_voice_chat/asr.py` | `LocalWhisperAsr._transcribe` 在 `on_final` 前调用低信息量过滤（同时覆盖 Qwen3/whisper 本地后端与 HTTP 客户端边界），丢弃时记日志“丢弃低信息量转写（标点/短语气词）”且不回调 final/error |
| `realtime_voice_chat/qwen3_asr_worker.py` | 按 Amadeus 增加 `calc_max_tokens(duration_s)`（10 token/秒、floor 32、cap 256）；`_run_model` 在推理锁内临时设置 `model.max_new_tokens=limit`，`finally` 恢复原值（原无该属性则删除），短片段不再有固定 256 token 的幻觉/复读空间 |
| `tests/test_voice_chat_endpoint.py` | 新增噪声尖峰忽略、200ms 最短语音、迟滞续说用例 |
| `tests/test_asr_filter.py`（新增） | 标点/短语气词丢弃、长句保留、长音频能量保留、`peak_frame_rms` 用例 |
| `tests/test_local_asr_provider.py` | 新增服务端返回 `嗯。`/`。` 时客户端不回调 final、记录丢弃日志的用例 |
| `tests/test_qwen3_asr_worker.py` | 新增 `calc_max_tokens` 边界、短音频传入 32 token 上限并恢复模型原值的用例；FakeModel 记录调用时 `max_new_tokens` |
| `tests/test_voice_chat_service.py` | 单帧噪声/单帧高能量→静音不开启回合，连续两帧有效语音才 speech_start；原“单帧即 speech_start”用例更新为两帧 |
| `docs/PR-REPORT-ASR-HALLUCINATION-2026-12-19.md`、`docs/INDEX.md`、`HANDOFF-PROMPT.md` | 本报告、索引登记与进度回写 |

## 三、性能分析

环境：Windows 11、Python 3.12.10（`.venv`）、`QT_QPA_PLATFORM=offscreen`。

| 指标 | 实测 |
|---|---|
| `EndpointDetector.feed` 单帧耗时 | **54.6 µs/帧**（20000 次，100ms 帧，含迟滞/最短语音逻辑） |
| 低信息量过滤（600ms PCM + 文本判断） | **0.321 ms/次**（2000 次，含 `peak_frame_rms` 扫 PCM） |
| 旧/新端点回放 11.9s 实测噪声序列 | 旧逻辑：`speech_start@10000ms`、`probable_end`、`definite_end`、`speech_start@11000ms` 等 7 个事件；新逻辑（起始 600 + 200ms）：**0 个事件** |
| 线程/网络/磁盘 | 无新增线程、网络请求或磁盘写入（仅丢弃时一条日志）；`peak_frame_rms` 在转写完成后执行一次，O(6 万采样) 级 |
| 内存 | 新增仅每端点一个 float 候选累计字段；过滤不保留音频副本 |

## 四、实机运行记录

1. 复现（独立麦克风采样，不改运行中的桌宠）：
   - 纯静音/低噪声送 Qwen3-ASR → `嗯。`；环境采样 11.9s 的中位 RMS 87.6，仅 3 个单帧 >300（346/311/432），旧端点会触发 2 轮并产出 `嗯。`。
   - 新端点回放同一 RMS 序列 → 0 个端点事件，不再送 ASR。
2. 静态检查：`ruff check` 改动文件全部通过。
3. 测试：
   - 端点/过滤/服务/本地 ASR/Qwen worker/barge-in/factory/mic 8 文件 → **160 passed**。
   - 核心层 `pytest -m core` → **388 passed**（8431 deselected）。
4. 当前运行中的桌宠（旧代码进程）尚未重启；重启后加载新端点与过滤。若希望立刻清掉旧计数历史，重启后在「语音对话」设置里清空上下文，或退出后清空 `C:\Users\21903\AppData\Roaming\dsh-pet-standalone\voice-chat-context.json` 的 `history` 再启动。
