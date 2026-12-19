# PR 报告：退出程序收口卡顿与本地服务残留修复（2026-12-19）

> **基线**：`master` @ `75ec248` + 同日未提交 Step 1/Step 2 改动
> **范围**：修复「点击退出后窗口消失但进程/本地语音服务长时间不退出」；语音对话服务退出快停、TTS/ASR 外部服务优先收口、退出步骤异常隔离与耗时日志；同步一条既有的设置侧栏页清单断言。
> **关联**：[`PR-REPORT-STEP2-VOICE-2026-12-19.md`](PR-REPORT-STEP2-VOICE-2026-12-19.md)、[`../HANDOFF-PROMPT.md`](../HANDOFF-PROMPT.md)。

## 一、问题与根因

用户反馈：点退出后程序似乎没有真正退出，本地 GPT-SoVITS / Qwen3-ASR 仍占用显存。日志（`pet-23816.log`）显示：

- `05:00:18.054` 窗口 `hideEvent`，`05:00:18.057` `会话结束闸门已置位`（进入 `aboutToQuit` 收口）；
- 之后 7 秒内没有 `[voice-asr] 已停止本地语音转写服务`，后台全屏线程仍在打心跳（`05:00:25.136`），说明主线程卡在收口链里；用户随后用任务管理器强杀。

根因：
1. `AppShell._on_about_to_quit` 是一条**串行**收口链：语音对话 `VoiceChatService.stop()` 内部弹幕采集 join 最多 **5s**、播放线程 join **3s**、上下文写盘 close **2s**；之后本地 TTS/ASR 的 `stop_owned()` 各可能 wait 5s+5s；前面还有记忆冲刷 2s 等。本地服务、弹幕与播放都在运行时，这些等待会叠加到数秒甚至十秒以上；用户体感就是「点了没退出」。
2. 本地 TTS/ASR 外部服务排在收口链末尾：前面的任何慢步骤都会延迟显存释放，甚至残留服务进程。
3. 收口链不是逐步骤异常隔离的：任一前置步骤抛错会截断后续清理（与 overlay 壳已有的 `_run_exit_step` 不一致）。
4. `_on_about_to_quit` 没有任何阶段耗时日志，线上卡住时无法定位卡在哪一步。
5. 旧版单窗右键菜单「退出」被路由到 `_request_exit_window` →「关闭这只」（只关窗口、保留托盘/进程/本地服务），与托盘顶层「退出」和 overlay 右键「退出」的语义不一致；「关闭这只」入口已在托盘逐只子菜单独立存在。

## 二、修改文件说明

| 文件 | 增删/改动 |
|---|---|
| `realtime_voice_chat/service.py` | `VoiceChatService.stop()` 增加可选关键字 `join_timeout`：应用退出路径传入 0.8s 时，弹幕采集 `stop(timeout=...)`、播放线程 `join`、上下文写盘 close 均按短上限收敛；无参调用保持原 5s/3s/2s 行为；兼容不带 timeout 参数的旧替身/自定义 source（TypeError 回退无参 stop） |
| `pet/app.py` | 新增 `_run_exit_step`（单步异常隔离 + ≥100ms 慢步骤日志）；新增 `_stop_voice_chat_for_exit`（`stop(join_timeout=0.8)`，替身 TypeError 回退）、`_cleanup_windows_for_exit`、`_close_chat_writers_for_exit`（退出写盘 close 预算 2s）；`_on_about_to_quit` 重排为：语音对话快停 → 回复朗读/报时/节日/编排器/弹窗 → 本地 TTS/ASR 服务优先停止 → 记忆/待办/窗口资源 → dsh 服务/会话写盘/快捷键/共享子系统/解码 hub/设置监听；记录「退出收口开始 / 慢步骤 xx ms / 总耗时 xx ms」；`PetInstance._wire_window` 的 `on_exit_window` 改接 `shell.request_app_quit`（右键「退出」真正退出应用） |
| `pet/window.py` | 同步 `_request_quit` 注释：右键「退出」= 退出应用；「关闭这只」走托盘逐只入口 |
| `tests/test_exit_cleanup_fast.py`（新增） | 3 个核心层用例（快停 timeout 传递、默认 timeout 保持、旧 source 无 timeout 回退）+ AppShell 退出顺序/异常隔离/写盘 2s 参数用例 + 旧版右键退出路由到 `request_app_quit` 用例 |
| `tests/test_desktop_pet_features.py` | 仅同步既有设置侧栏页清单：Step 1 已新增独立「记忆」域，旧测试期望列表仍为 12 页，补上「记忆」为 13 页（与本次退出改动无关的过期断言修正） |
| `docs/PR-REPORT-EXIT-CLEANUP-2026-12-19.md`、`docs/INDEX.md`、`HANDOFF-PROMPT.md` | 本报告、索引登记与进度/验证状态回写 |

## 三、性能分析

环境：Windows 11、RTX 5060 Laptop 8GB、Python 3.12.10（`.venv`）、`QT_QPA_PLATFORM=offscreen`、用户配置的临时拷贝（启动 GPT-SoVITS 9880 + Qwen3-ASR 8002 + 抖音弹幕 + 语音报时，退出前触发一次报时合成模拟在飞 TTS 线程）。

实测（受控启动/退出，临时配置，2026-12-19 05:12）：

| 指标 | 实测 | 说明 |
|---|---|---|
| 退出收口总耗时 | **287 ms** | `退出收口开始` 05:12:32.091 → `退出收口完成` 05:12:32.378 |
| 本地 TTS 服务停止 | **267 ms**（其中主要耗时） | GPT-SoVITS 子进程 terminate + wait |
| 本地 ASR 服务停止 | **7 ms** | Qwen3-ASR 子进程停止日志 32.369，同步写状态文件 |
| 收口后残留 Python 进程 | **0** | `Get-Process python*` 为空（含 TTS/ASR 子进程） |
| 退出前等待上限（最坏情况） | 语音对话 stop ≤ 3×0.8s + 本地 TTS/ASR 各 ≤ 2×5s + 记忆 2s 等；实际常态 < 0.5s | 旧的 5s+3s+2s 串行叠加被压到 0.8s 内；本机实测 287ms |

**稳态/成本口径**：
- 常态空闲：无新线程、无轮询、无网络、无系统调用；仅在退出时多几条 INFO 日志（开始 + 慢步骤 + 总耗时）。
- 退出路径：`VoiceChatService.stop` 仅改变等待上限，不改变停止语义；`_cleanup_windows_for_exit`/`_close_chat_writers_for_exit` 只是原逻辑抽取；`session_store.close_all_writers` 退出预算从默认 10s 收到 2s（异常仍记 warning）。
- 内存：无新增常驻对象/缓存。
- 本地服务释放顺序前移：即使后续窗口/共享子系统清理异常或变慢，TTS/ASR 进程与显存已经在最前 0.3s 内释放。

## 四、实机运行记录

1. 静态/编译：`ruff check pet/app.py realtime_voice_chat/service.py tests/test_exit_cleanup_fast.py` → All checks passed。
2. 聚焦回归：
   - `tests/test_exit_cleanup_fast.py` + 退出/收口相关 10 文件（过滤 quit/exit/stop/flush/session_end/harness/festival/chime）→ **306 passed, 104 deselected**。
   - `pytest -m core -q` → **366 passed**（8423 deselected）。
   - 语音对话/弹幕/探索性 8 文件 → **119 passed**。
   - 退出/设置/生命周期 12 文件全跑 → **622 passed**，唯一失败为 `test_modern_settings_panel_uses_sidebar_and_includes_ai_settings` 的 offscreen 字体缺失导致侧栏行高 <29（与退出改动无关；QFontDatabase 无字体目录）。已同步该测试里过期的 12 页列表为 13 页「记忆」。
   - 右键退出路由修复后复跑：退出/窗口/托盘/聊天子系统/写盘/报时 8 文件 → **481 passed, 1 skipped**；报告纪律 + 语音/启动接线 4 文件 → **308 passed**。
3. 受控真机启动/退出（临时配置 + offscreen，避免干扰用户当前桌面）：
   - 启动日志：GPT-SoVITS 就绪 pid 9388；Qwen3-ASR 就绪 pid 29248；抖音弹幕已连接房间 722967869145；触发语音报时合成后 3s 请求退出。
   - 退出日志（`pet-27948.log`）：
     ```
     05:12:32,091 INFO 退出收口开始
     05:12:32,362 INFO 退出收口：停止本地 TTS 服务 267 ms
     05:12:32,369 INFO [voice-asr] [语音对话] 已停止本地语音转写服务
     05:12:32,378 INFO 退出收口完成：总耗时 287 ms
     05:12:32,378 INFO 收到会话结束通知（about_to_quit）：停止派生 ffmpeg 子进程并静默退出
     05:12:32,379 INFO 会话结束：已停止全部 ffmpeg reader（1 个素材库收口），进入静默退出
     ```
   - `app.main([])` 返回 0；退出后 `Get-Process python*` 无残留（GPT-SoVITS、Qwen3-ASR、桌宠主进程均已退出）。
4. 尚未由用户在真实桌面 GUI 点击「退出」复验；本次受控验证使用临时配置与 offscreen 平台。请用户重启桌宠后点击托盘「退出」确认窗口与进程/显存一并退出。
