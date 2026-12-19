# PR 报告：全仓安全清理与整理优化（2026-12-19）

> **第二轮跟进（同日）**：用户已逐项确认并执行第一轮 §七 的遗留项——旧 TTS 彻底退役、零引用工具删除、旧文案删除、潜在缺陷修复、重复实现合并、Overlay 热路径优化、测试重命名、本地产物删除。详见 [`PR-REPORT-LEGACY-RETIRE-2026-12-19.md`](PR-REPORT-LEGACY-RETIRE-2026-12-19.md)；本文 §七 的「未处理」描述保留为当时快照。

> **基线**：`master` @ `75ec248`（工作区含设置重构后续未提交改动；本批只做不改变行为/接口的清理，未提交）。
> **分支**：`master`　**日期**：2026-12-19
> **范围**：清理批涉及 33 个实现/配置/文档文件、5 个测试/注释文件（另有提交前已存在的未提交改动未计入本批）。
> **关联**：[`OPTIMIZATION-ROADMAP-2026-12-19.md`](OPTIMIZATION-ROADMAP-2026-12-19.md)、[`../HANDOFF-PROMPT.md`](../HANDOFF-PROMPT.md)。

## 一、核心特性

在不改变现有功能、业务逻辑、接口行为与构建/运行结果的前提下，完成一次全仓清理：

| # | 能力 | 说明 |
|---|---|---|
| 1 | 删除死代码/死文件 | 删除零引用模块 `pet/voice_chime_tts_panel.py`（237 行）及 8 处零引用函数/方法/常量/私有参数。 |
| 2 | 清理未使用导入与变量 | 清理 `realtime_voice_chat/`、`pet/` 产品代码中 13 处真实未使用导入/局部变量；保留 `pet/chat/__init__.py`、`pet/modern_settings_dialog.py`、`pet/window.py` 的刻意兼容 re-export。 |
| 3 | 收紧 ruff 豁免 | `pyproject.toml` 的 per-file-ignores 由 19 条收紧到 4 条，删除不存在文件与已清零违规的豁免。 |
| 4 | 纠正过期注释/文档 | 修正 TTS 已迁移到 `pet/tts`（豆包/GPT-SoVITS）但注释仍称 edge-tts 为现役后端的问题；修正旧路径、旧模块名、不存在的测试/脚本引用；明确 `pet/tts/{edge,mimo,sapi}.py` 为保留的 legacy provider。 |
| 5 | 低风险性能微优化 | `TickDriver._sync_tier` 每 tick 复用同一份 sprite 快照，`_all_sprites()` 调用 2 次 → 1 次。 |
| 6 | 临时产物清理 | 清理仓库内 `__pycache__`、`.pytest_cache`、`.ruff_cache`；保留被忽略的大体积派生素材与本地证据目录（见 §七）。 |

**红线 / 不变量**：
- `realtime_voice_chat/` 保持 stdlib + 惰性 aiohttp、Qt-free；未改任何公共函数签名、协议、状态机、配置键默认值或持久化格式。
- 未删除 `pet/tts/{edge,mimo,sapi}.py`、`edge-tts` 依赖与三平台 `--collect-all edge_tts`（legacy provider 与打包门禁测试依赖）。
- 未删除旧配置键 `voice_chime_voice/rate/pitch/mimo_*/sapi_*`（迁移兼容与 schema 测试依赖）。
- 未运行任何 git 写操作；原有未提交改动完整保留。

## 二、修改文件说明

> 下表为**本批清理增量**（进入本任务前的工作区已有未提交改动，未在其中重复列出）。

### 实现 — 核心引擎 `realtime_voice_chat/`

| 文件 | 增删 | 改动意图 |
|---|---|---|
| `realtime_voice_chat/asr_worker.py` | −1 | 删除全仓零引用的私有常量 `_CUDA_RUNTIME_PROBE`。 |
| `realtime_voice_chat/cli_install.py` | −9 | 删除已被安装路径内联替代、零引用的私有函数 `_apply_archive`。 |
| `realtime_voice_chat/danmaku_login.py` | +4 / −8 | 删除零引用私有方法 `_release_lock` 与 `if _evict_stale_lock(): pass` 冗余分支；修正 docstring 的 bit 发现顺序与反斜杠转义。 |
| `realtime_voice_chat/asr_service.py` | 净 −1 | 删除私有 `_make_status` 未使用的 `health_data` 参数及调用实参。 |
| `realtime_voice_chat/service.py` | +3 / −2 | 修正过时分句/音量 docstring（现行 `clean_for_speech` + `_split_clauses`；音量是 PCM 级）。 |
| `realtime_voice_chat/tts.py` | +4 / −4 | 修正 TTS 协议 docstring（豆包云 3.0 JSONL 流式）；不可用说明改为消息附原因。 |
| `realtime_voice_chat/asr.py` | +3 / −3 | 本地 ASR 注释补充 Qwen3-ASR 第二引擎。 |
| `realtime_voice_chat/douyinlive_service.py` | +3 / −2 | docstring 补全桌宠私有受控目录查找顺序。 |
| `realtime_voice_chat/player.py` | +1 / −4 | `busy()` 委托 `pending_count()`，删除重复的加锁/判空逻辑，行为等价。 |

### 实现 — 桌宠 `pet/`

| 文件 | 增删 | 改动意图 |
|---|---|---|
| `pet/voice_chime_tts_panel.py` | −237（删除） | 全仓零引用的死模块（仅两处 docstring 提及、无 import/无测试），删除并同步修正 docstring。 |
| `pet/festival/calendar.py` | −29 | 删除零引用 `statutory_holiday_name`、随之无用的 `HolidayUtil` 与 `lru_cache` 导入。 |
| `pet/context_menus/shared.py` | −29 | 删除零引用 `confirm_destructive_action`（无调用方/无测试，仅历史文档提及）。 |
| `pet/updater.py` | −6 | 删除零引用私有 `_fetch_json` 包装。 |
| `pet/character_packs_page.py` | −15 | 删除零引用 `_InfoRow.set_hint` 与模块级 `build_section`。 |
| `pet/tick_driver.py` | +7 / −5 | `_visible_for_tier` 接受调用方传入的 sprite 快照；`_sync_tier` 每 tick 只聚合一次 `_all_sprites()`。行为等价。 |
| `pet/app.py` | +4 / −5 | 删除 `_chat_settings_finished` 无副作用局部变量 `dialog`；修正 3 处把语音报时写成 edge-tts 的过时注释。 |
| `pet/slot_manager.py` | −4 | 删除迁移流程中只写不读的 `step` 变量（回滚按文件存在性判断）。 |
| `pet/click_talk_dialog.py` | −1 | 删除未使用 `Qt` 导入。 |
| `pet/collision.py` | ±1 | 删除未使用 `typing.Tuple` 导入。 |
| `pet/window.py` | +2 / −1 | 保留 `autostart_mod` 与 `DEFAULT_SELF_TALK_TEXTS`（测试/跨模块动态导入依赖），补兼容 re-export 注释。 |
| `pet/chat/legacy_widgets.py` | −1 | 删除未使用 `json` 导入。 |
| `pet/chat/prompt.py` | ±1 | 删除未使用 `ChatSettings` 导入。 |
| `pet/chat/settings_dialog.py` | ±1 | 删除未使用 `ChatSettings` 导入。 |
| `pet/chat/widgets.py` | −3（4 处） | 删除未使用 `json`、`QPalette`、`QSizeGrip`、`QStyle` 导入。 |
| `pet/chat/ai_settings_page.py` | ±1 | 修正 docstring 中相对导入层级描述。 |
| `pet/chat/memory.py` | ±8 | 把已迁出的 `proactive_memory` 文档路径更新为 `pet/proactive/memory.py`。 |
| `pet/agent_link/__init__.py` | −8 / +2 注释 | 删除零引用兼容别名 `_show_approval_bubble`；修正 `pet/dsh_state.py` 旧路径注释。 |
| `pet/agent_link/dsh_state.py` | ±2 | 修正 `pet/agent_link.py` 旧路径 docstring。 |
| `pet/desktop_notify.py` | −1 | 删除未引用私有常量 `_MAX_MESSAGE_LINES`。 |
| `pet/proactive/__init__.py` | ±1 | 修正 `pet/proactive_memory.py` 旧路径。 |
| `pet/proactive/memory.py` | ±8 | 修正失效的行号/路径引用。 |
| `pet/voice_chat/settings_page.py` | −12 | 删除无引用的私有兼容方法 `_on_bili_oneclick`、`_on_douyin_oneclick`。 |
| `pet/config.py` | +15 / −16 | 仅注释：`voice_chime_*` 默认后端为 `doubao`，`edge/mimo/sapi` 与旧平铺键为历史兼容；不改键值。 |
| `pet/voice_chime.py` | +4 / −4 | 仅注释：明确 `rate/pitch` 与旧音色表为历史兼容导出。 |
| `pet/festival/settings.py` | +3 / −3 | 语音播报说明改为 `pet/tts` 注册表（豆包云 / GPT-SoVITS）。 |
| `pet/festival/settings_panel.py` / `pet/settings_widgets.py` | 各 ±2 | docstring 去掉已删除 `voice_chime_tts_panel` 的引用。 |
| `pet/modern_settings_dialog.py` | ±1 | 独立设置进程试听注释改为当前 TTS 路径。 |
| `pet/tts/edge.py` / `mimo.py` / `sapi.py` | +5/−1、+5/−1、+8/−3 | 仅补头部说明：历史遗留、不在活跃注册表内、直接 import 仍执行 `register()`；实现不动。 |
| `pet/features.py` | +3 / −3 | 仅注释：更新默认后端与配置键说明（值不变）。 |
| `pet/voice/self_talk.py` | +2 / −2 | 仅 docstring：去掉本机绝对路径，更新扩展名示例。 |
| `packaging/pet_entry.py` | ±1 | 注释去掉已移除的「灵动岛」。 |

### 配置 / 文档

| 文件 | 增删 | 改动意图 |
|---|---|---|
| `pyproject.toml` | +10 / −37 | 按当前 ruff 输出收紧 per-file-ignores（19 条 → 4 条）；删除不存在文件与 `_plan` 旧引用。 |
| `requirements.txt` | +37 / −22（注释） | 修正失实注释（festival 路径、edge-tts 现状、不存在的 `test_balance.py`/`FINAL_REVIEW_GPT.md`、平台收集范围）；依赖行未增删。 |
| `.gitignore` | +7 / −10（注释） | 去掉本仓不存在的 `resources/presentmon`/`verify_presentmon.py` 现状断言，保留规则不变。 |
| `docs/INDEX.md` | +1 | 登记本报告。 |

### 测试

| 文件 | 增删 | 覆盖 |
|---|---|---|
| `tests/test_proactive.py` | −1 | 删除函数内重复 `import ctypes`（消除 F811，使用模块级导入）。 |
| `tests/test_pet_interaction_locks.py` | ±1 | 删除函数内重复 `QWidget` 导入（消除 F811，使用模块级导入）。 |
| `tests/test_voice_chime.py` | ±1 | 修正指向不存在的 `test_voice_chime_edge_voice.py` 的 docstring 引用。 |
| `tests/test_move_sync.py` | ±1 | 修正指向不存在的 `test_collision_window.py` 的注释引用。 |

### 故意未改动（见 §七）

`pet/tts/{edge,mimo,sapi}.py` 本体、旧 `voice_chime_*` 配置键、`edge-tts` 依赖与构建收集项、`pet/settings_about.py` 账号文案、`tests/diagnose.py`/`tests/smoke.py`、未引用诊断脚本与本地大体积派生产物。

## 三、实现要点

- 所有删除前均做了全仓引用检索（含 tests/scripts/docs/importlib 字符串），确认零调用后执行；对存在测试 monkeypatch/动态导入的符号（`pet.window.autostart_mod`、`DEFAULT_SELF_TALK_TEXTS`、`pet/chat/__init__.py` re-export、`pet/modern_settings_dialog.py` re-export）明确保留。
- `TickDriver._sync_tier` 优化只做「同 tick 内复用同一 sprite 快照」：`_visible_for_tier` 新增可选 `sprites` 参数并保持无参调用兼容；`_sprite_in_motion` 为纯读取，不修改 overlay/sprites，因此与旧实现等价。
- `pet/tts/{edge,mimo,sapi}.py` 在 `pet/tts/__init__.py` 中从未被 import，但测试直接 import 其模块级 `register()` 行为，因此仅补「legacy、不在活跃注册表」说明，不删除。
- ruff 豁免收紧后以 `ruff check .` 全绿为准，刻意 re-export 的 3 个文件继续保留精确豁免。

## 四、性能分析

**方法（可复现）**：`PYTHONPATH=. ./.venv/Scripts/python.exe .scratch/bench_tick_cleanup.py`
环境：Windows 11、Python 3.12.10、PySide6 6.12.0、`QT_QPA_PLATFORM=offscreen`；样本：8 overlay × 50 sprite = 400 sprites，5000 次 `_sync_tier()`。

| 指标 | 实测 | 归属（热路径 / 新增 / 既有） |
|---|---|---|
| `_sync_tier` 每次耗时（新） | 74.00 µs/tick | 热路径（~50–110Hz tick 档位判定） |
| `_sync_tier` 每次耗时（旧实现等价） | 76.67 µs/tick | 热路径 |
| 差值 | −2.67 µs/tick（−3.5%） | 热路径 |
| `_all_sprites()` 每 tick 调用次数 | 2.00 → 1.00 | 热路径 |
| `ruff check .` | 0.4–0.6 s，All checks passed | 静态检查 |
| `pytest -m core -q` | 274 passed，约 24 s | 核心测试层（非产品热路径） |
| 受影响聚焦测试（7 组） | 3449 passed / 3 skipped / 1 环境性失败；隔离 APPDATA 后 1 passed | 验证 |

**结论**：
1. **稳态开销**：唯一触及运行期热路径的改动是 `TickDriver._sync_tier`：400 sprites 下每次 −2.67µs（−3.5%）；其余为删死代码、注释与导入清理，稳态开销不增（未使用导入的删除只会降低模块导入成本）。
2. **新增路径成本与触发频率**：无新增分支/函数调用；`_visible_for_tier(sprites)` 仅多一个可选参数传递。`_sync_tier` 在 tick 驱动器中按档位节拍调用（最高约 110Hz）。
3. **系统调用 / 网络 / 磁盘 / 线程**：本批未引入任何新的系统调用、网络请求、磁盘 I/O 或线程；删除 `pet/voice_chime_tts_panel.py` 后不再可能被误导入。
4. **内存与缓存**：无新增缓存/全局表；删除了死模块、常量与若干未使用导入，静态内存不增。`lru_cache` 随零引用函数删除，减少一个缓存对象。

## 五、实机运行记录

本机真实环境（Windows，仓库根 `D:\Users\21903\Documents\realtime-voice-chat`，`.venv` Python 3.12.10）实际执行的命令与输出：

1. 静态检查与编译：
   - `./.venv/Scripts/python.exe -m ruff check .` → `All checks passed!`
   - `./.venv/Scripts/python.exe -m compileall -q pet realtime_voice_chat scripts tools packaging integrations` → exit 0
2. 核心层：`export QT_QPA_PLATFORM=offscreen && ./.venv/Scripts/python.exe -m pytest -m core -q` → `274 passed, 8348 deselected`
3. 受影响测试族（分组执行，输出摘要）：
   - 语音/ASR/弹幕/设置页（A1）：`829 passed`（40.7s）
   - agent_link/快速对话/AI 上下文（A2）：`419 passed, 1 skipped`（74.7s）
   - 聊天子系统（A3）：`468 passed, 2 skipped`（49.5s）
   - festival/TTS/updater/features（B1）：`426 passed, 1 failed`（50.9s）
   - context_menu/tick/proactive/slot/voice_chime（B2）：`585 passed`（33.1s）
   - settings 全族 + runtime_dependencies + bundle（B3）：`573 passed`（298.3s）
   - architecture + window 族（B4）：`149 passed`（10.6s）
4. 失败项根因与边界证据：
   - 唯一失败 `tests/test_click_talk_dialog.py::test_builtin_character_discovers_real_names`：本机 `%APPDATA%\dsh-pet-standalone` 存在外部角色目录导致 `_discover_click_names` 与默认内置目录比对不一致（与本次改动无关，本批只删了该文件未使用的 `Qt` 导入）。
   - 隔离复跑：`mkdir -p .scratch/clean-appdata && APPDATA="D:/Users/21903/Documents/realtime-voice-chat/.scratch/clean-appdata" ./.venv/Scripts/python.exe -m pytest -q tests/test_click_talk_dialog.py::test_builtin_character_discovers_real_names` → `1 passed`，证明是环境性失败。
5. 未运行项（按 AGENTS.md「实测先行、门禁攒批」纪律）：全量 `pytest -q`、时序族×3、打包构建与安装冒烟未运行；本批不改运行行为，待用户实机确认后再按收口序列执行。

## 六、测试与验证

| 门 | 命令 | 结果 |
|---|---|---|
| 静态检查 | `python -m ruff check .` | All checks passed |
| 编译 | `python -m compileall -q pet realtime_voice_chat scripts tools packaging integrations` | exit 0 |
| 核心层 | `pytest -m core -q` | 274 passed |
| 聚焦（受影响族） | 见 §五分组 | 3449 passed / 3 skipped / 1 环境性失败（隔离 APPDATA 后 passed） |
| 报告纪律 + 架构红线 + 抽检 | `pytest -q tests/test_pr_report_discipline.py tests/test_architecture.py tests/test_voice_chime.py::test_voice_options_cover_20plus_bilingual tests/test_move_sync.py` | 320 passed |
| 全量 / 时序族×3 / 构建 | — | 未运行（按项目验证流程，待用户实机验收） |
| 架构红线 | `tests/test_architecture.py` | passed（window.py 行数预算未破） |

## 七、已知限制与后续（无法处理或存在风险的项目）

1. **Legacy TTS 保留**：`pet/tts/{edge,mimo,sapi}.py`、`edge-tts` 依赖、三平台 `--collect-all edge_tts` 与旧 `voice_chime_*` 键均被现存测试/兼容导入依赖，按「严格保持现有功能与构建结果」保留；若决定彻底退役，需要单独批次同步删 provider、依赖、构建项、配置键与相关测试。
2. **未引用手动脚本未删**：`tests/diagnose.py`、`tests/smoke.py`（后者引用已不存在的 `assets/videos`）以及 `scripts/{bench_idle_decode_throttle,diagnose_clipboard,gen_agent_sounds,make_click_sound,pos_diag}.py` 全仓零引用，但可能被开发者手工使用，未直接删除，待用户确认。
3. **用户可见旧文案未改（行为/测试敏感）**：`pet/settings_about.py` 仍写 `@MerZlin` 而链接指向 `void-HaoNan`（`tests/test_settings_about.py` 钉住旧账号）；`pet/settings_reset_defaults.py` / `pet/settings_slot_config.py` 仍出现已退役的「灵动岛」；`pet/tts_diagnostics.py` 仍提示安装 edge-tts（测试断言具体文案）。均需产品文案决策。
4. **插件标识**：`integrations/hermes-pet-bridge/plugin.yaml` 仍使用 `dsh-pet-indesktop`，改标识可能破坏插件识别，未改。
5. **潜在缺陷（非清理范围，未改行为）**：
   - `realtime_voice_chat/service.py:887,904` 本地 ASR URL 为空时硬编码 `127.0.0.1:8001`，而 Qwen3-ASR 默认端口为 8002，疑似缺陷；
   - `realtime_voice_chat/danmaku_source.py:41` 顶层 `import aiohttp`，与「aiohttp 惰性导入」红线描述不一致；
   - `pet/overlay_shell.py` 每 tick 重复屏查找 / `_feed_dpr`、`pet/overlay_shell.py:4465` 托盘 500ms 轮询重建分类等潜在热路径开销，涉时序，未改；
   - `pet/frameseq_clip.py` 与 `pet/webm_clip.py` 三个重复方法、`pet/chat/memory.py` 与 `pet/proactive/memory.py` 的 `_retry_with_narrow_lock` 重复实现（后者被测试 monkeypatch），未合并。
6. **本地忽略产物保留**：`assets/characters/shenshen/frameseq/`（约 1.0GB，派生帧序列）、`assets/icon-preview.png`、`.scratch/`（约 5MB 日志/探针与交接文件）、`.workbuddy/` 均为 gitignore 的本地产物；为避免破坏离线构建与历史证据未删除，仅清理了 `__pycache__`、`.pytest_cache`、`.ruff_cache` 等可重建缓存。
7. **未重命名测试文件**：`tests/test_voice_chime_mimo.py` 文件名已过时（内容已改为 doubao/gpt_sovits 回归），重命名会改变测试路径与历史引用，未处理。

## 八、风险与回滚

- 风险面：极低。所有运行期改动均为删除死代码/未使用导入与 `TickDriver` 等价快照复用；公共接口、配置键、依赖与构建清单未变。
- 无新增配置键、无持久化格式变更。
- 回滚：`git checkout -- <本批文件>` 即可；已删除的 `pet/voice_chime_tts_panel.py` 在回滚后恢复。当前改动均未提交，便于逐文件审查。
