# PR 报告：显存门误报「显存不足 6GB」修复（2026-12-19）

> **基线**：`master` @ `75ec248` + 同日未提交 Step 1/Step 2/退出修复改动
> **范围**：修复 8GB RTX 5060 Laptop（实测报告 8151 MiB）被 GPU 门误判为总显存不足、落入「空闲显存不足 6GB」分支；修正本地服务启动后重算空闲显存导致的自占用误报；提示文案补实测显存值与真实原因。

## 一、问题与根因

用户反馈：显存足够，但弹出「显存不足 6GB」。

实机数据（`nvidia-smi` / Windows GPU Process Memory）：

| 项 | 实测 |
|---|---|
| GPU | NVIDIA GeForce RTX 5060 Laptop GPU，标称 8GB |
| `memory.total` | **8151 MiB**（驱动预留后低于 8192 MiB） |
| `memory.free`（GPT-SoVITS + Qwen3-ASR 已运行） | 1791 MiB |
| 两本地服务专用显存 | GPT-SoVITS 2685.5 MiB + Qwen3-ASR 1953.5 MiB = 4639 MiB |
| 运行前估算可用（当前空闲 + 本服务占用） | ≈ 6430 MiB（≥ 6144 MiB 6GB 档） |

根因三处：

1. **总显存硬阈值无容差**：`LOCAL_BOTH_TOTAL_MB = 8 * 1024 = 8192`，而 8GB 卡实际报告 8151 / 8188 MiB，`total_mb >= 8192` 永远 False；于是即使空闲显存满足，也被判为 `local_asr_cloud_tts` 档，文案为「NVIDIA 空闲显存不足 6GB（或总显存不足 8GB），TTS 回退豆包云，ASR 使用本地 Qwen3-ASR」→ 用户看到的「显存不足 6GB」。旧测试甚至把 `8188 MiB` 当作「低于 8GB」。
2. **评估时机错误**：`_sync_voice_chat_service` 在拉起本地 TTS/ASR 之后再次调用 `_maybe_schedule_voice_fallback_dialog()`，此时空闲显存已被 Qwen3-ASR + GPT-SoVITS 自身占用约 4.6GB，必然低于 6GB/4GB 门限，导致服务明明在正常运行仍弹回退框。
3. **提示文案未区分总显存/空闲显存**：同一句「空闲显存不足 6GB（或总显存不足 8GB）」无法判断到底哪项不满足；显式保留本地 TTS 的 warning 在 `reason=REASON_NONE` 时会拼出「但当前，可能启动失败」空原因。

## 二、修改文件说明

| 文件 | 增删/改动 |
|---|---|
| `realtime_voice_chat/gpu_gate.py` | 新增 `TOTAL_VRAM_TOLERANCE_MB = 256` 与 `_meets_total()`（8GB 卡 8151/8188 MiB、6GB 卡略低于 6144 均按标称档位判断）；总显存/空闲显存判定改用容差；新增 `_reason_text()` / `_local_both_block_text()` 输出带实测值的原因（如「实测总显存 8151 MiB」「实测空闲 5170 MiB」）；修复 `tier=local_asr_cloud_tts` 下显式本地 TTS warning 空原因；local_asr 档文案按实际不满足项输出 |
| `pet/voice_fallback.py` | GPU 门候选增加 running 抑制：对应本地服务 status.state == running 时不再因 gate 低空闲显存产生回退候选（空闲低是本服务自身占用）；只运行一个时另一个仍正常提示 |
| `pet/app.py` | `_maybe_schedule_voice_fallback_dialog` 新增 `include_gate=False, include_status=True` 参数并透传给 `_collect_voice_fallback_prompt`；GPU 门只在拉起本地服务前调用一次（`include_gate=True, include_status=False, error_text=""`）；服务启动后/报错/编排器失败等路径不再重算 GPU 门（避免自占用误报） |
| `tests/test_gpu_gate.py` | 更新矩阵边界：8151/8188 MiB 归 `local_both`；总显存超容差边界改为 `8*MB-257`、`6*MB-257`；新增实测值文案与显式本地 TTS warning 非空断言 |
| `tests/test_voice_fallback.py` | 新增「服务 running 时门禁不触发、单服务运行只提示另一项」「默认不重算 GPU 门、启动前显式传 include_gate」用例 |
| `docs/PR-REPORT-GPU-GATE-2026-12-19.md`、`docs/INDEX.md`、`HANDOFF-PROMPT.md` | 本报告、索引登记与进度状态回写 |

## 三、性能分析

环境：Windows 11、RTX 5060 Laptop 8GB、Python 3.12.10（`.venv`）。

| 指标 | 实测/说明 |
|---|---|
| 显存门评估频率 | 仅在本地服务启动前 1 次（`include_gate=True`）；服务启动后/运行期 error 通知不再探测（`include_gate=False` 默认），减少 `nvidia-smi` 子进程调用 |
| 单次纯逻辑评估 | 微秒级（原有测试覆盖）；预启动探测走 `probe_gpu_memory` 8s 缓存 |
| 修复后本机判定 | total=8151、baseline free≈6430（>6144）→ `tier=local_both`、`user_message=""`、`warnings=()`，不弹窗 |
| 服务运行中场景 | 即使再以 free=1730 评估（`fallback_reason=free_vram_low`），ASR/TTS status=running 时 `collect_local_fallback_candidates` 返回 None，不弹窗 |
| 新增开销 | 无新线程/网络/磁盘；GPU 门多一次条件判断与实测值字符串拼接；未改变服务启停 |

## 四、实机运行记录

1. 静态检查：`ruff check` 改动文件全部通过。
2. 聚焦回归：`tests/test_gpu_gate.py`、`tests/test_voice_fallback.py`、`tests/test_voice_startup_wiring.py`、`tests/test_voice_chat_factory.py`、`tests/test_voice_chat_hwprobe.py`、`tests/test_voice_chat_hwprobe_wiring.py` → **188 passed**。
3. 本机实测数据采集（2026-12-19，桌面运行中）：
   - `nvidia-smi --query-gpu=name,memory.total,memory.free,memory.used --format=csv,noheader,nounits` → `NVIDIA GeForce RTX 5060 Laptop GPU, 8151, 1791, 6109`；
   - Windows GPU Process Memory：GPT-SoVITS pid 26112 2685.5 MiB、Qwen3-ASR pid 33132 1953.5 MiB，合计 4639 MiB；
   - 修复后用 `evaluate_gpu_gate({'gpu_name':'NVIDIA GeForce RTX 5060 Laptop GPU','vram_mb':8151,'free_mb':6681}, asr_backend='qwen3', tts_backend='gpt_sovits', explicit_asr=True, explicit_tts=True)` → `tier=local_both, can_run_local_asr=True, can_run_local_tts=True, user_message='', warnings=()`。
4. 用户当前运行的桌宠进程（pid 24868，启动于 05:18）仍是旧代码；需要重启桌宠加载修复后的代码再复验。修复后正常启动应不再弹出「显存不足 6GB」提示，GPT-SoVITS + Qwen3-ASR 照常常驻。
