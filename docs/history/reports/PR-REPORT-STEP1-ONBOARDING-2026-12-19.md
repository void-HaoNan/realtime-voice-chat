# PR 报告：第 1 步 — 首次向导与设置页体验收口（2026-12-19）

> **基线**：`master` @ `75ec248` + 同日清理/旧 TTS 退役改动（未提交）
> **分支**：`master`　**日期**：2026-12-19
> **范围**：用户定稿后的第 1 步（最高优先级）实现：首次使用向导、设置草稿/未保存标记、密钥三态清除、记忆独立域、更新页本机环境体检、GPT-SoVITS 设置清晰化、顺序测试根因修复。
> **关联**：[`OPTIMIZATION-PLAN-2026-12-19.md`](OPTIMIZATION-PLAN-2026-12-19.md) §0.1、[`AGENT-RELEASE-HANDOFF.md`](AGENT-RELEASE-HANDOFF.md)、[`../HANDOFF-PROMPT.md`](../HANDOFF-PROMPT.md)。

## 一、核心特性

| # | 能力 | 用户可见变化 |
|---|---|---|
| 1 | 首次使用向导（Q1 A / Q2 B / Q3 A） | 真实入口首次启动自动弹出，可跳过；先选服务商模板（DeepSeek / OpenAI 兼容 / 自定义）再填 Key/模型/地址；测试连接失败可读警告且允许「重试/稍后配置/仍然保存」；Key 只进钥匙串；设置「更新」页可重新打开向导 |
| 2 | 设置草稿 + 未保存标记（Q4 A） | 侧栏按钮在干净时显示「保存并退出」，有未保存修改时显示「保存并退出（有未保存修改）」；测试连接不落盘、不清标记 |
| 3 | 密钥三态清除（Q5 A） | 模型 API Key / 视觉 Key 旁新增「清除」按钮；留空=保留，输入覆盖，点清除后保存会删除钥匙串与明文 Key |
| 4 | 记忆独立侧栏域（Q6 A） | 「记忆」从「AI 与对话」迁出为独立域，保留开关/自动整理/提炼频率/记忆管理四行，说明按角色存本机不上传 |
| 5 | 更新页本机环境体检（Q7 C） | 「更新」页新增只读体检面板：显卡（缓存/后台重新检测）、本地识别服务、本地合成服务、磁盘可用空间与「重新检测」 |
| 6 | GPT-SoVITS 设置清晰化（Q15 补充） | 权重路径/参考音频增加「浏览…」按钮；权重、参考音频、参考文本、语言、服务地址与目录的标签/提示改为清晰说明；仅本地后端显示 GPT-SoVITS 说明 |
| 7 | 顺序测试根因修复 | 修复 `pet/__main__._exec_settings` 双 `quit` 留下悬空 `QEvent::Quit` 导致后续 `QDialog.exec()` 直接返回 0 的问题（此前全量 chunk0 的 2 例 danmaku login 失败） |

## 二、修改文件说明

### 新增

| 文件 | 说明 |
|---|---|
| `pet/onboarding_wizard.py` | 四页首次向导（欢迎/模板/Key 与模型/完成）；`should_show_onboarding`、`open_onboarding_wizard`、`schedule_onboarding_on_startup`；懒导入 `pet.chat`，no-chat 降级；钥匙串写入、测试连接走草稿不落盘 |
| `pet/settings_draft.py` | 设置行可编辑控件基线快照 + 未保存判断 + 保存按钮文案刷新；只在设置窗可见时每 500ms 检查，隐藏/关闭停表 |
| `pet/settings_memory_domain.py` | 「记忆」独立侧栏域（认领既有四行，无 AI 页时隐藏） |
| `pet/settings_environment.py` | `EnvironmentCheckPanel`：显卡缓存/异步探测、本地 ASR/TTS 状态条、磁盘空间与重新检测 |
| `tests/test_onboarding_wizard.py` | 模板、保存/钥匙串、无明文、跳过、测试失败仍可保存、重开入口、no-chat 降级、启动调度 |
| `tests/test_settings_draft.py`、`test_settings_environment.py`、`test_settings_ai_key_clear.py`、`test_settings_gpt_sovits.py` | 草稿标记、环境体检、密钥清除、GPT-SoVITS 设置回归 |

### 修改

| 文件 | 改动 |
|---|---|
| `pet/config.py` | 新增 `onboarding_version`（默认 0、reload 白名单、归一化）；旧配置缺键按 0 处理 |
| `pet/app.py` | 仅在真实入口 `main()`、`controller.start()` 之后调度首次向导；避免单测构造 AppShell 时弹窗 |
| `pet/__main__.py` | `_exec_settings` 事件循环期间关闭 `quitOnLastWindowClosed`，统一由 `finished→app.quit()` 单次退出，修复共享 QApplication 的悬空 Quit 事件污染 |
| `tests/test_settings_process_isolation.py` | 测试替身 `show()` 真正 `close()` 对话框，避免残留窗口触发最后窗口退出态 |
| `pet/modern_settings_dialog.py` | 接入记忆域与 `memory` 深链、草稿监视器（显示启动/关闭停止/保存重置基线） |
| `pet/settings_widgets.py` | `SETTINGS_DOMAIN_NAV` 增加「记忆」域；侧栏行高/间距适配 13 个域 |
| `pet/chat/ai_settings_page.py` | 模型 Key / 视觉 Key 三态清除按钮；留空保留、输入覆盖、清除保存时删除钥匙串与明文 |
| `pet/voice_chat/settings_page.py` | GPT/SoVITS 权重与参考音频增加「浏览…」选择；标签/提示清晰化 |
| `pet/settings_model_api.py` | 语音合成小节内新增仅本地后端可见的 GPT-SoVITS 配置说明 |
| `pet/update_settings.py` | 挂载 `EnvironmentCheckPanel`；新增「重新打开设置向导」按钮（懒导入，失败给可读提示） |
| `pet/settings_page_guide.py`、`pet/settings_search.py` | 记忆/语音合成组描述与记忆搜索别名更新 |
| `tests/test_config_schema.py`、`test_settings_model_api.py`、`test_settings_page_guide.py`、`test_settings_interaction_tabs.py`、`test_settings_sidebar_and_chrome.py`、`test_settings_default_marks.py`、`test_chat_memory.py` | 同步新键、记忆域、侧栏域快照与控件覆盖 |

### 文档

- `docs/OPTIMIZATION-PLAN-2026-12-19.md`：补充 §0.1 全部题单答案与补充总则，更新售卖/试用/分发/审批、自动更新开关、GPT-SoVITS 设置、记忆不按条数归档、升级兼容总则。
- `docs/AGENT-RELEASE-HANDOFF.md`（新增，登记 INDEX）：后续极低成本分发（GitHub Releases + 网站/网盘/微信 QQ 插件包）、桌宠与插件同步兼容、授权/7 天试用/买断、Agent 发布维护流程。
- `docs/INDEX.md`、`HANDOFF-PROMPT.md`：登记/同步当前进度。

## 三、实现要点

- 向导触发放在真实入口而不是 `AppShell.start()`：大量单测直接构造 AppShell/PetInstance，若放启动壳里会意外弹模态框；`--settings`/worker 入口已提前分流不受影响。
- 向导测试连接使用 `provisional_config` 类似草稿对象，不写配置；保存 Key 走 `SecretStore`（钥匙串优先，不可用时仅内存并提示），`config.save()` 不落明文。
- 未保存标记只快照挂在域页上的 `SettingRow` 可编辑控件（排除搜索框、只读控件），按行键排序比较避免切页误判；不写配置、不碰测试连接结果标签。
- 环境体检只读：显卡探测在 daemon 线程执行，结果通过队列由 GUI 定时器取回；复用现有 ASR/TTS 状态条（原本只在可见时探测）；磁盘用标准库 `disk_usage`，异常降级为可读文案。
- 顺序测试根因：`_exec_settings` 同时连接 `finished→app.quit()` 与 `quitOnLastWindowClosed(True)`，一次关窗触发两次 quit 留下 `QEvent::Quit(20)`；后续共享 QApplication 的 `QDialog.exec()` 立即返回 0。改为事件循环期间 `quitOnLastWindowClosed(False)`，finally 恢复。

## 四、性能分析

环境：Windows 11、Python 3.12.10（`.venv`）、PySide6 6.12.0、`QT_QPA_PLATFORM=offscreen`。
命令（可复现）：`PYTHONPATH=. ./.venv/Scripts/python.exe /tmp/bench_step1.py`（构造 `ModernSettingsDialog(Config(tmp))`，200 次 `settings_draft.has_unsaved_changes` 调用）。

| 指标 | 实测 | 说明 |
|---|---|---|
| 设置窗构造耗时（offscreen 测试基线） | 1041.1 ms | 既有设置窗全量构造成本，非本步新增热路径 |
| 未保存检测单次耗时 | 6647.3 µs（200 次平均） | 只在设置窗可见时由 500ms 定时器触发；关窗/隐藏即停 |
| 稳态后台开销 | 0（设置窗关闭时无定时器） | 宠物正常运行期间不增加监控 |
| 新增线程 | 仅在向导测试连接（用户点击测试时）或更新页点「重新检测」时临时 daemon 线程 | 不复用常驻线程 |
| 新增网络/磁盘 | 无新增稳态网络或磁盘写入 | 环境面板读磁盘空间；向导只在用户保存时写配置/钥匙串 |

**结论**：① 宠物正常运行期间无新增稳态开销；设置窗打开时每 500ms 做一次约 6.6ms 的未保存检测（只影响设置窗）。② 新增路径成本：向导/环境探测按用户操作触发，不随对话或动画周期运行。③ 无新的常驻系统调用/网络/线程。④ 无新增内存缓存；UI 控件与既有设置页同量级。若后续需要进一步降低设置窗开销，可改为信号驱动脏标记（不在本次阻塞项）。

## 五、实机运行记录

本机真实环境（Windows，仓库根；`.venv` Python 3.12.10）执行：
1. `./.venv/Scripts/python.exe -m ruff check .` → `All checks passed!`
2. `./.venv/Scripts/python.exe -m compileall -q pet realtime_voice_chat` → 通过
3. 子代理聚焦验证：
   - 顺序污染修复：复现子集 475 passed；`test_settings_process_isolation.py tests/test_voice_chat_danmaku_login.py` 74 passed；danmaku 单文件 35 passed。
   - 首次向导：`test_onboarding_wizard.py tests/test_config_schema.py` 66 passed；相关 app/config 测试 124 passed（当时唯一失败为并行中的记忆域迁移，已由设置代理处理并复跑通过）。
   - 设置页改造：239 passed（model_api/page_guide/search_aliases/copy_lint/theme_polish/update_feature/chat_memory/architecture 等）；扩展 157 + 128 passed；新增 25 passed。
4. 主代理联合复跑（`QT_QPA_PLATFORM=offscreen`）：
   - 第 1 组（向导/配置/模型 API/页面指南/搜索/文案/草稿/环境/Key 清除/GPT-SoVITS/更新页/记忆/架构/设置进程隔离/登录测试）：**325 passed**（113.4s）。
   - 第 2 组（懒加载/启动提示/启动编排/设置侧栏/交互标签/默认标记/默认重置/主题/功能/IA/控件/资源）：**228 passed**（95.9s）。
5. 手动 GUI 实机验收：**待用户本人确认**（见下节清单）。本轮未跑全量 pytest、时序族×3 与构建；按项目纪律先由用户实机验证第 1 步，确认后再继续第 2 步。

## 六、测试与验证

| 门 | 命令 | 结果 |
|---|---|---|
| 静态检查 | `ruff check .` | All checks passed |
| 编译 | `compileall -q pet realtime_voice_chat` | 通过 |
| 第 1 步联合测试 | 两组聚焦 pytest（见 §五） | 325 + 228 passed |
| 新增专项 | onboarding/draft/environment/key-clear/gpt-sovits/config-schema | 全部通过 |
| 全量 / 时序族×3 / 构建 | — | 未运行（按流程待用户实机验收后收口） |
| 报告纪律 | `pytest -q tests/test_pr_report_discipline.py` | 253 passed（本报告与全部治理报告均通过） |

## 七、已知限制与后续

- 首次向导当前只配置文字聊天的 LLM（语音首配二选一与本地语音包下载在后续 Step 3 服务包任务中接入；升级/更新页重启向导可重复打开）。
- 设置页当前默认值/模型 API 仍保持既有豆包云默认；默认本地优先、GPU 门与回退选择在 Step 2 实现。
- 未保存检测目前为 500ms 轮询（约 6.6ms/次，仅设置窗打开时）；如后续体感不佳可改信号驱动。
- 记忆独立域当前迁移既有四行；SQLite/语义召回/弹幕与文件写入记忆/管理扩展在 Step 4 实现。
- 环境体检的本地 ASR/TTS 状态条沿用既有探测；服务包安装/卸载入口在 Step 3 接入。
- 用户实机验证第 1 步通过后，再进入 Step 2（语音可观测/前缀缓存/GPU 门与默认本地/回退/barge-in）。

## 九、第二轮修正（用户实机反馈，2026-12-19）

用户实机验证反馈：1/2/4/5/6/7 正常；设置项说明文字会导致 UI 随文字伸缩膨胀；本机 Qwen3-ASR 异常后切到 whisper 时缺少加载/启动提示。本轮修复：

### 修改文件

| 文件 | 改动 |
|---|---|
| `pet/settings_widgets.py` | `SettingRow`：标题/作用域/已修改标记/「改回默认」按钮放入固定高度标题行（24px）；修改状态不再把「默认：…」追加到 `hint_label`，默认值改放重置按钮 tooltip；新增 `lock_label_height()` 固定说明标签高度 |
| `pet/settings_theme_qss.py`（补） | 为 `QPushButton#settingDefaultReset` 增加紧凑样式（浅/深两套：`min/max-height` + 小字号 + 紧凑 padding），避免通用 QPushButton 的 26px 最小高度把按钮撑到 30px 后被 24px 标题行裁掉（实机反馈「改回默认被遮挡」）；实测按钮几何 58×20 完整落在标题行 24px 内 |
| `pet/settings_draft.py`、`pet/settings_theme_qss.py` | 「保存并退出」按钮文字保持固定（不再随未保存状态变长），用 `unsavedChanges` 属性描边 + tooltip 表达；QSS 增加深浅色规则 |
| `pet/voice_chat/settings_page.py` | 豆包 Key 状态改为固定宽度独立 `secret_state_label`（说明文字固定）；账号行说明固定；直播间缺失提示改 tooltip/needsAttention，不改 hint 文案；显卡推荐标签固定 2 行高度 + tooltip；新增 `asr_backend_changed` 信号 |
| `pet/asr_status_banner.py`、`pet/settings_voice_chat_domain.py`、`pet/settings_environment.py` | 状态条/环境体检状态与说明标签固定 2 行高度 + 完整文案 tooltip，文案变化不再改变布局高度 |
| `pet/settings_model_api.py` | GPT-SoVITS 说明标签始终存在且固定 2 行高度，按引擎切换文案（不再显隐造成页面跳动）；新增固定高度 ASR 切换/加载说明；连接 `asr_backend_changed` 刷新 ASR 状态条 |
| `pet/startup_orchestrator.py` | 启动编排超时 25s → 90s（Qwen3 冷加载实测 12–38s，原超时会误报超时） |
| `pet/app.py` | 运行期语音服务重启/启动（切换 ASR/TTS 引擎、重新开启语音对话）后自动重新拉起启动进度气泡（逐项显示「语音识别服务：正在启动本地语音识别服务…」→ 就绪收起）；首次启动不重复触发 |
| 测试 | `tests/test_settings_stable_hints.py`、`tests/test_voice_asr_switch_loading.py` 新增；`test_settings_default_marks.py`、`test_settings_draft.py`、`test_settings_gpt_sovits.py`、`test_voice_chat_settings_page.py`、`test_settings_scope_notes.py` 同步新语义 |

### 性能/布局实测

- `SettingRow` 默认态 → 修改态：`sizeHint().height()` **56 → 56（不变）**，`hint_label.text()` 不变；修复前实测 46 → 82（+36px）。
- 修复前设置窗构造基线 1041ms / 未保存检测 6.6ms（沿用上一轮测量，本轮未增加定时器/线程）。
- 运行期切换引擎的启动进度由既有 `StartupOrchestrator`（500ms 轮询、超时 90s）承担，无新增常驻线程。

### 验证结果

- `ruff check` 修改文件：All checks passed。
- 聚焦联合测试（stable_hints / asr_switch_loading / default_marks / draft / gpt_sovits / voice_chat_settings_page / voice_startup_wiring / startup_orchestrator / settings_environment / scope_notes / copy_lint / sidebar / model_api / page_guide / search_aliases / interaction_tabs / theme_polish / ia_first_cut / cross_screen / config_schema / chat_memory）：**424 passed**（131.7s）。
- 「改回默认」遮挡修复后复测（stable_hints / default_marks / draft / gpt_sovits / scope_notes / sidebar / model_api / theme_polish / interaction_tabs / copy_lint / page_guide / ia_first_cut / voice_chat_settings_page / architecture）：**245 passed**（94.3s）；新增回归断言按钮几何完整位于标题行内、高度 ≤ 标题行高度、宽度不小于 sizeHint。
- 本机只读探测：`http://127.0.0.1:8002/health` 返回 `{"ok": true, "ready": true, "engine": "qwen3-asr", "device": "cuda"}`（Qwen3 服务当前健康）；8001 未运行（配置当前为 qwen3）。
- 待用户实机复验：设置页改选项不再引起行高/按钮伸缩；切换 ASR 到 whisper 并保存后右下角出现启动进度气泡并显示已就绪（或失败原因）。
- **实机复验排查（04:20）**：用户切换 whisper 未看到气泡时，运行中的桌宠主进程 PID 28968 是 03:47:40 启动的旧代码（`pet/app.py` 气泡触发逻辑 04:01:26 才写入），日志 `pet-28968.log` 在 04:19:52 已正常退出；设置页是独立新进程所以提示修复已生效。已补充：日志显式输出「`[voice] 运行期语音服务重启/启动，重新拉起启动进度气泡`」；新增完整链路测试 `test_runtime_restart_orchestrator_emits_loading_then_ready`（真实 `StartupOrchestrator` 验证 starting 时通知「正在启动本地语音识别服务…」、running 后通知就绪并收起），`tests/test_voice_asr_switch_loading.py` 3 passed。用户重新启动桌宠后生效。

## 八、风险与回滚

- 风险：低到中。主要改动是 UI 增量与新增首启向导；`_exec_settings` 的 `quitOnLastWindowClosed` 修复仅影响独立设置进程退出路径（测试验证通过）。
- 回滚：新增文件可移除，修改文件 `git checkout -- <path>` 恢复；`onboarding_version` 新键默认 0 兼容旧配置。
- 未提交、未推送。
