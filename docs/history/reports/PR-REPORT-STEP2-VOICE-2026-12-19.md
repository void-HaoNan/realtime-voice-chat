# PR 报告：第 2 步 — 语音体验优化（2026-12-19）

> **基线**：`master` @ `75ec248` + 同日未提交 Step 1/清理改动
> **分支**：`master`　**日期**：2026-12-19
> **范围**：前缀缓存布局、延迟瀑布遥测、GPU 门与思考参数透传、本地 ASR 快赢参数、barge-in 暂停确认/假打断恢复与播放位置 API；补齐 LLM token usage/cached_tokens 透传、HTTP keep-alive 连接池与预热、投机 TTS 首句预取、GPU 门/本地服务失败回退弹窗与下次启动自动重试本地。
> **关联**：[`OPTIMIZATION-PLAN-2026-12-19.md`](OPTIMIZATION-PLAN-2026-12-19.md) §3.1/§4 Step 2、[`PR-REPORT-STEP1-ONBOARDING-2026-12-19.md`](PR-REPORT-STEP1-ONBOARDING-2026-12-19.md)、[`../HANDOFF-PROMPT.md`](../HANDOFF-PROMPT.md)。

## 一、核心特性

| # | 能力 | 结果 |
|---|---|---|
| 1 | 前缀缓存布局 | `PromptBuilder.build_messages` 的 system 只保留静态人设 + 场景引导；时间/用户记忆/按需召回统一拼到最新 user 消息尾部 `<memory_context>` 块（空则退化原文），同角色跨轮 system 逐字节一致 |
| 2 | 延迟瀑布/回合轨迹 | 新增 `realtime_voice_chat/trace.py`（stdlib JSONL），`VoiceChatService` 记录 speech_start→definite_end→asr_final→llm_send→first_delta→first_sentence→tts_request→tts_first_pcm→first_audio_written→barge/reset→turn_done 等事件，含投机命中/来源/耗时；默认在 `history_path` 同目录写 `voice-chat-trace.jsonl`，可显式关闭 |
| 3 | GPU 门与思考透传 | `hwprobe` 新增 nvidia-smi 空闲显存解析 + 8s 缓存；新增 `gpu_gate.py`（8GB/6GB 阈值矩阵、回退原因、显式选择保留）；`voice_factory.resolve_llm_provider` 复制 `thinking`/`reasoning_effort`，新增 `configured_gpu_gate`/`gpu_gate_notice` |
| 4 | 本地 ASR 快赢 | faster-whisper CUDA 优先 `int8_float16`；转写 `beam_size=1`、`condition_on_previous_text=False`、`without_timestamps=True`（保留 VAD）；Qwen3-ASR 加 TF32、model.eval()、可选 `LOCAL_QWEN3_ASR_TORCH_COMPILE=1`（失败回退 eager） |
| 5 | Barge-in 暂停/确认/恢复 | 播放中检测到语音先 `player.pause()`（候选 60ms），确认窗口默认 200ms（150–250ms 区间）；持续说话→`_interrupt_playback()`（gen++/reset/rearm）；静音回落→`player.restart()` 续播；新增 `waveOutPause/Restart/GetPosition`、`StreamPlayer.pause/restart/position_ms/is_paused`；`barge_in_enabled=False` 仍只关触发不关屏蔽 |
| 6 | trace token usage / cached_tokens | `SSEParser` 解析顶层 `usage`（含 choices 为空的纯 usage 尾包），OpenAI `prompt_tokens_details.cached_tokens` / DeepSeek `prompt_cache_hit_tokens` 归一为 `prompt_tokens/completion_tokens/total_tokens/cached_tokens`；`ChatService` 新增 `usage(rid, dict)` 信号与 `last_usage`；`VoiceChatService` 校验 rid/gen 后写入 trace `usage` 事件与 `turn_done` 字段；`format_trace_summary` 输出 token 摘要；仅对官方主机发送 `stream_options.include_usage` |
| 7 | HTTP keep-alive 连接池与预热 | 新增 `pet/chat/http_pool.py` 有界线程安全连接池（HTTP/HTTPS、每 key 2/总量 8、空闲 60s 惰性淘汰）；`OpenAICompatibleProvider` 无代理/无测试 monkeypatch 时复用 TCP/TLS 连接，代理/同源重定向/连接失败全部回退原 `_urlopen`；新增 `warmup(config)` 后台预热；`voice_factory` 构建后 daemon 线程预热两个 ChatService provider |
| 8 | 投机 TTS 首句预取 | 投机轮首句在 `_turn_gate` 确认前先 `tts.open_stream` 并预取首块 PCM（trace `tts_request`/`tts_first_pcm` 随之前移）；确认后复用同一 stream 与首块播放/缓存；gen 前进、文本不一致、`speech_resume`、停服时关闭流并丢弃；预取失败暂扣到终句确认，确认才报错、作废静默 |
| 9 | GPU 门/本地失败回退弹窗 + 下次启动重试本地 | 新增纯逻辑 `pet/voice_fallback.py` 与非阻塞 `VoiceFallbackDialog`（切到豆包云 / 重试本地 / 稍后再说）；显存不足、本地服务 failed/not_installed/model_missing/probe_failed/stopped 或运行期 asr/tts 错误时弹出；切云写 `doubao_cloud` 并把原本地后端写入 `voice_chat_local_retry_asr/tts`；下次启动先恢复本地后端再同步服务；启动编排器异步发现 asr/tts 失败同样触发弹窗 |

**本批遗留**（详见 §七）：AEC / VAD 判停影子模式、GPU 门默认后端由向导推荐确认（Step 3 服务包/首次语音向导）、真实声卡 `waveOutPause/Restart/GetPosition` 实机验证。

## 二、修改文件说明

| 文件 | 增删/改动 |
|---|---|
| `pet/chat/prompt.py` | system 静态化；时间/记忆/召回移到最新 user 尾部 `<memory_context>`；空动态退化原文；更新 docstring；`augment_for_turn`/`note_hits`/`memory_payload` 语义不变 |
| `tests/test_chat_time_awareness.py`、`test_chat_memory.py`、`test_memory_recall.py`、`test_chat_subsystem.py`、`test_quick_chat.py`、`test_file_interpret.py` | 更新记忆/时间位置断言；新增跨轮 system 一致性测试 |
| `realtime_voice_chat/trace.py`（新增） | `TraceSink` JSONL 追加、`TurnTrace`（emit/once/has）、`default_trace_path`、`read_trace`、`format_trace_summary`；线程锁、flush、IO 异常不外抛 |
| `realtime_voice_chat/service.py` | 构造参数 `trace_path/trace`；埋点：speech_start/probable_end/definite_end/asr_final/llm_send/first_delta/first_sentence/tts_request/tts_first_pcm/first_audio_written/barge_pause/barge_resume/barge_in/player_reset/asr_rearm/turn_done/speculative_invalidated；barge-in 状态机集成（pause/confirm/resume）；自然收尾前若暂停则先 restart |
| `tests/test_voice_chat_trace.py`（新增） | 事件顺序与字段、禁用不落盘、默认路径、IO 异常不外抛、打断事件链、摘要 |
| `realtime_voice_chat/hwprobe.py` | 新增 `parse_gpu_memory`/`probe_gpu_memory`（free/total，8s TTL 缓存、可注入 runner/clock）、`reset_gpu_memory_cache`；原 `probe_gpu` 行为不变 |
| `realtime_voice_chat/gpu_gate.py`（新增） | 阈值决策矩阵、回退原因/user_message、显式选择保留、`probe_and_evaluate_gpu_gate` |
| `pet/voice_factory.py` | `resolve_llm_provider` 透传 `thinking/reasoning_effort`（非法值归一 auto/high）；新增 `configured_gpu_gate`/`gpu_gate_notice`；未改默认后端 |
| `tests/test_gpu_gate.py`、`test_voice_factory_thinking.py`、`test_voice_chat_hwprobe.py` | 阈值矩阵/解析/缓存/显式保留、thinking 透传 |
| `realtime_voice_chat/asr_worker.py` | CUDA `int8_float16`（不支持回退）；转写快速参数（`beam_size=1` 等），旧模型 TypeError 回退基础参数；保留 CUDA→CPU 回退 |
| `realtime_voice_chat/qwen3_asr_worker.py` | CUDA dtype/device_map 保持；TF32、`model.eval()`、可选 `torch.compile` 环境开关失败回退 |
| `tests/test_asr_worker_params.py`（新增）、`test_local_asr_provider.py`、`test_qwen3_asr_worker.py` | 参数/compute_type/回退/TF32/compile 测试 |
| `realtime_voice_chat/winmm.py` | 新增 `MMTIME`、`pause`/`restart`/`position_ms`（缺少 API 时容错） |
| `realtime_voice_chat/player.py` | 新增 `pause`/`restart`/`position_ms`/`is_paused`，统一在 `_lock` 下，未 open/替身缺方法安全降级；reset/close/open 清暂停态 |
| `realtime_voice_chat/barge_in.py` | 新状态机 `feed_event -> none/pause/confirm/resume`；保留 `feed()->bool`；默认 candidate 60ms / confirm 200ms（服务传入 trigger_ms）/ tail guard 300ms；guarding 覆盖候选/暂停/确认/尾 guard |
| `tests/test_voice_chat_barge_in.py`、`test_voice_chat_player.py`、`test_winmm_sound.py` | 暂停确认/假打断恢复/禁用语义/播放器与 winmm API 及降级路径 |
| `tests/test_voice_chat_hwprobe_wiring.py` | 同步 Q15 权重提示文案断言（不再要求「仅记录」） |
| `pet/chat/providers.py` | +248/-7：`normalize_usage`、`SSEParser.usage`、官方主机 `stream_options.include_usage`、`usage_holder`、连接池路径 + `_urlopen` 回退、`warmup/close/shutdown` |
| `pet/chat/service.py` | +19：`_Worker.usage_received`、`ChatService.usage = Signal(str, object)`、`last_usage`、QueuedConnection 转发与 `send()` 重置 |
| `pet/chat/http_pool.py`（新增） | 327 行：`ConnectionPool`、`PooledConnection`、`PooledHTTPResponse`（完整读完才归还，异常/中断丢弃） |
| `tests/test_chat_usage.py`、`tests/test_chat_http_pool.py`（新增） | usage/stream_options/ChatService 信号、连接复用/代理回退/断连重试/HTTP 错误映射/warmup |
| `realtime_voice_chat/service.py` | +159：usage 信号接线与 trace 字段、`_turn_usage` 生命周期、投机首句预取（门控前开流+首块）与作废/失败处理 |
| `realtime_voice_chat/trace.py` | +21：`format_trace_summary` 追加 token 摘要（prompt/completion/total/cached） |
| `tests/test_voice_chat_trace.py`、`test_voice_chat_service.py`、`tests/test_voice_chat_speculative_tts.py`（新增） | usage 信号/回退/摘要、预取早于 gate/复用/作废/停服/缓存命中/确认与作废失败处理 |
| `pet/voice_factory.py` | `start_http_warmup` 后台预热两个 ChatService provider（provider 无 warmup/抛错安全跳过） |
| `pet/voice_fallback.py`（新增） | 398 行：`FallbackPrompt`、`collect_local_fallback_candidates`、`switch_to_cloud_updates`、`restore_pending_local_retries`（纯逻辑 stdlib） |
| `pet/voice_fallback_dialog.py`（新增） | 175 行：modeless 回退弹窗，按钮回调 None 安全，不阻塞事件循环 |
| `pet/app.py` | 启动恢复 pending 本地后端、回退候选收集/异步失败触发（含启动编排器通知钩子）、弹窗复用/切云/重试/稍后动作、启动与退出收口 |
| `pet/config.py` | 新增内部配置键 `voice_chat_local_retry_asr`（""/whisper/qwen3）与 `voice_chat_local_retry_tts`（""/gpt_sovits），默认值/reload 白名单/归一化/`set()` 同步 |
| `pet/features.py` | `voice_chat.config_keys` 登记两个内部重试键，保持模块配置键与 Config 默认值一致 |
| `tests/test_voice_fallback.py`、`tests/test_voice_fallback_dialog.py`（新增）、`test_config_schema.py`、`test_voice_chat_factory.py`、`test_quick_chat_shared_settings.py` | 回退候选/切云/恢复/App 接线、弹窗按钮、配置 schema 快照、预热、快速对话记忆位置断言同步前缀缓存布局 |
| `docs/PR-REPORT-STEP2-VOICE-2026-12-19.md`、`docs/INDEX.md`、`HANDOFF-PROMPT.md` | 本次交付记录与索引/状态 |

## 三、实现要点

- **前缀缓存**：system 不再含任何随轮次/时间/记忆变化的内容；`<memory_context>` 只附在最后一轮 user 内容后，用户原文保持在最前；历史消息时间戳 `stamp_message` 语义不变。依赖读取 `messages[0]` 拿时间/记忆的旧测试已改为读取尾部块。
- **Trace**：JSONL 文件按事件追加，写锁 + flush；`TurnTrace.emit/once` 对异常完全隔离；`history_path` 缺省推导同目录 trace 文件，路径为 `None`/`False`/`""` 时不创建文件。额外记录 `barge_pause`/`barge_resume` 以观察假打断恢复。
- **GPU 门**：纯函数 `evaluate_gpu_gate` 区分显式选择（永不静默覆盖，只加 warning）与自动推荐；显存探测失败/无 NVIDIA 保守回退云；`nvidia-smi` 查询带 8s 缓存避免频繁子进程。
- **ASR 参数**：快速参数通过统一 helper 传入，兼容旧版 faster-whisper/测试替身（TypeError 回退）；CUDA int8_float16 不支持时回退默认 compute_type；Qwen3 的 TF32/eval/compile 均容错。
- **Barge-in**：`BargeInDetector` 在播放期先累计候选（60ms）发 `pause`，等待确认窗口（200ms，位于用户要求的 150–250ms）；确认期内持续高能量才发 `confirm`；能量回落发 `resume`；服务按事件调用 player.pause/interrupt/restart。`barge_in_enabled=False` 时保持原「只关触发不关屏蔽」语义。
- **Usage**：`normalize_usage` 兼容 OpenAI / DeepSeek 字段并补齐 total；仅对 `deepseek.com` / `openai.com` / `openai.azure.com` 发送 `stream_options`，避免严格网关 400；`VoiceChatService` 无 `usage` 信号的旧 chat 可通过 `last_usage` 回退；trace `turn_done` 展开四个 token 字段，摘要显示 `tokens: prompt=... completion=... total=... cached=...`。
- **连接池**：`_pool_eligible` 要求 `urllib.request.urlopen is _ORIGINAL_URLOPEN`（测试 monkeypatch 生效）且 `getproxies()` 无适用代理；池连接被服务端关闭时丢弃重建重试一次，仍失败回退 `_urlopen`；3xx 直接回退 `_urlopen` 保留同源重定向校验；4xx/5xx 映射为 `ProviderError(msg, status)`；SSE 中途取消/未读完不归还连接。
- **投机 TTS**：预取只在 `is_first and _speculative and _spec_text is not None` 且首句缓存未命中时发生；确认后不重复开流；作废不写 player、不设 `_last_play_gen`、不缓存；预取异常在 gate 未开时等终句确认，确认同句才上报 tts 错误，作废/重发静默。
- **回退弹窗**：GPU 门仅在存在本地 GPU 后端且已缓存 `voice_chat_hw_vram_mb >= 0` 时评估（`configured_gpu_gate` 8s 显存缓存），whisper 不按显存门判；服务失败按真实状态/原因（`failed`/`not_installed`/`model_missing`/`probe_failed`/autostart 下 `stopped`）给出文案；切云记录 pending 重试键，下次启动 `start()` 在同步语音服务前恢复（仅当前仍为云/空，不覆盖用户手动选择）；重试本地置当轮 ack 防重复弹窗，下次启动重置。

## 四、性能分析

环境：Windows 11、Python 3.12.10（`.venv`）、`QT_QPA_PLATFORM=offscreen`；测量脚本在仓库根用 `PYTHONPATH=. QT_QPA_PLATFORM=offscreen ./.venv/Scripts/python.exe` 直接运行。

| 指标 | 实测 | 归属 |
|---|---|---|
| `PromptBuilder.build_messages` 平均耗时 | **0.031 ms**（2000 次，含 memory_text，测试语料） | 每轮对话一次，非热循环 |
| 跨轮 system 一致性 | 不同时间/记忆/用户话两次调用 `m1[0] == m2[0]` = **True**；末尾 user 含 `<memory_context>` = **True** | 前缀缓存命中基础 |
| `TraceSink` JSONL 写入 | **183.0 µs/条**（2000 条，含每条 flush） | 每回合约 10–16 个事件 ≈ 2–3 ms，分散在回合各阶段 |
| barge-in 确认时延 | 候选 60ms + 确认 200ms = **约 260ms** 总窗口（配置区间 150–250ms 的确认段） | 仅播放中检测到超阈语音时 |
| GPU 探测缓存 | `nvidia-smi` 子进程结果缓存 **8s**；无扫描/无轮询 | 仅调用门禁时按需探测 |
| usage 归一（`normalize_usage`） | **0.868 µs/次**（20000 次，含 OpenAI cached 字段） | 每流仅收到 usage 尾包时调用一次 |
| SSE usage 尾包解析 | **4.289 µs/chunk**（5000 次，含新 SSEParser） | 每回合 1 个 usage 尾包；普通 content chunk 只多一次 `payload.get('usage')` |
| HTTP 连接复用 | 20 次本地流式请求 **159.0 ms**，客户端源端口唯一数 **1**（连接全程复用）；`warmup` **0.20 ms**（本地回环） | 同端点连续对话；真实跨公网省去每轮 TCP+TLS 建连 |
| 投机 TTS 预取时延 | gate 确认→首音频写出 **0.06 ms 平均**（10 次；模拟 TTS 首包 50ms、gate 100ms 打开；预取把这 50ms 隐藏在等待确认内） | 仅投机首句且缓存未命中 |

**四项补齐的稳态/成本口径**：
- **usage**：稳态每 chunk 仅多一次字典取值；每回合最多 1 次 `normalize_usage`（0.87µs）+ 1 条 `usage` trace 追加；`turn_done` 复用已归一 dict，不新增网络/线程/系统调用。
- **HTTP keep-alive**：无新轮询；连接池全局上限 8 条空闲连接、每端点 2 条、空闲 60s 惰性淘汰（仅在 checkout/release 时清理）；构建语音服务时新增 1 个一次性 daemon 预热线程（结束后退出），之后每条请求复用连接；代理/重定向/monkeypatch 场景走原 urllib 路径，无行为回归。
- **投机 TTS 预取**：复用播放线程无新增线程；确认路径 TTS 调用次数不变（仍 1 次/首句），仅把 `open_stream`+首块读取移到 gate 前；作废路径增加一次 stream close/HTTP 中断（丢弃未播放音频），不写 player/不缓存。
- **回退弹窗与配置**：候选收集为纯内存字典判断（µs 级），无新轮询/线程；GPU 门复用 8s 显存缓存；弹窗仅在本地 GPU 门不满足或本地服务失败时出现；配置仅增 2 个内部字符串键（默认空），无设置页 UI、无额外写盘（仅切云/恢复时 save）。
- **内存**：连接池最多 8 条空闲 socket + 响应包装对象；usage 仅保存本轮 4 个整数并随 turn_done 清空；预取仅多持有一个首块 bytes（≤100ms PCM）与流引用，结束即释放；无缓存增长。

## 五、实机运行记录

1. 静态/编译：`ruff check .` → All checks passed；`compileall -q realtime_voice_chat pet` → 通过。
2. 子代理聚焦验证：
   - 前缀缓存：相关 10 文件 `480 passed, 1 skipped`。
   - Trace + core：`pytest -m core -q` **350 passed**；service/barge/trace 等 136 passed。
   - GPU 门/思考透传：160 passed（当时唯一 `test_weight_path_hints...` 属其他任务的旧文案断言，已更新为 Q15 新文案并单跑 passed）。
   - ASR 参数：`test_local_asr_provider / test_asr_worker_params / test_qwen3_asr_worker / test_local_asr_service` 78 passed。
   - Barge-in：core 350 passed；指定 8 文件 185 passed / 1 skipped（`DSH_WINMM_SMOKE=1` 真机声卡冒烟跳过）。
3. 主代理联合复跑（四项补齐后）：
   - `tests/test_features.py::test_voice_chat_feature_config_keys_match_config_defaults` + `test_config_schema.py` + `test_voice_chat_speculative_tts.py` + `test_voice_chat_trace.py` + `test_voice_chat_service.py` + `test_voice_fallback*.py` + `test_chat_usage.py` + `test_chat_http_pool.py` → **155 passed**。
   - `pytest -m core -q` → **363 passed**（8422 deselected）。
   - Step 2 相关 30 个测试文件联合复跑 → **1144 passed, 2 skipped**（曾发现 `test_quick_chat_shared_settings` 仍断言记忆在 system；已按前缀缓存布局改为断言本轮 user 尾部并复跑通过）。
   - `test_quick_chat_shared_settings.py` + `test_quick_chat.py` + 记忆/时间/聊天子系统 → **298 passed, 1 skipped**。
   - `test_features.py` + 设置默认/重置 + 启动编排/语音向导/热切换/设备缓存 → **229 passed**。
   - 静态/编译：改动文件 `ruff check` All checks passed；`compileall -q pet realtime_voice_chat` 通过。
   - 未运行全量分片、时序族×3、构建与真实声卡手动验证（按流程先交用户实机验证 Step 2）。
4. 未做真机声卡 `waveOutPause/Restart/GetPosition` 发声验证（自动化使用假 API/替身；需用户实机确认打断/续播）。
5. 未做真实公网 provider 的 usage 尾包/cached_tokens 抓包验证（本地 HTTP 服务器已验证连接复用与 usage 解析；需用户实机对话后看 `voice-chat-trace.jsonl` 确认实际 provider 行为）。

## 六、测试与验证

| 门 | 命令 | 结果 |
|---|---|---|
| 静态检查 | `ruff check .` | All checks passed |
| 编译 | `compileall` | 通过 |
| 核心层 | `pytest -m core -q` | 363 passed |
| 聚焦联合 | Step 2 相关 30 文件 + 四项补齐 155 例 + 快速对话/设置/编排 527 例 | 1144 passed / 2 skipped；155 passed；298+229 passed |
| 报告纪律 | `tests/test_pr_report_discipline.py` 纳入最终 540 例联合复跑 | 540 passed |
| 全量/时序族×3/构建/真机声卡 | — | 未运行（待用户实测 Step 2 后收口） |

## 七、已知限制与后续

- **AEC / VAD 判停影子模式**（P1）未做。
- **GPU 门默认后端由向导推荐确认**：显式选择保留 + 回退弹窗已接线；首次语音向导里的「推荐确认」仍按计划在 Step 3（服务包/首次语音向导）落地。
- **真实声卡** `waveOutPause/Restart/GetPosition` 行为需在本机实机验证。
- **真实 provider usage**：仅官方主机（deepseek.com / openai.com / openai.azure.com）发送 `stream_options.include_usage`；其他 OpenAI 兼容网关若原生返回 usage 尾包仍会解析，但不会主动要求。需用户实机对话后查看 trace 确认。
- **连接池**：系统代理/VPN 适用时回退原 urllib 路径（不复用连接）；真实公网省时幅度依赖网络 RTT，需实机对比日志/trace。

## 八、风险与回滚

- 风险：中低。`TraceSink` 默认在 `history_path` 同目录写 `voice-chat-trace.jsonl`（若测试对目录内容有精确断言已通过现有关注测试）；`player.pause/restart` 在无真实 API 的替身上安全降级；ASR 快速参数对旧模型 TypeError 有回退；prompt 注入位置变更不改变消息语义。
- 回滚：逐文件 `git checkout -- <path>`；`trace_path=False` 可停用 trace；`barge_in_enabled=False` 保持关闭打断；GPU 门未接线不影响既有默认。
- 未提交、未推送。
