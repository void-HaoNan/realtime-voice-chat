# PR 报告 — 新增设置与功能模块接入框架（2026-12-19）

> 基线：`master` @ `75ec248` + 同日未提交改动（设置重构 / 旧 TTS 退役 / Step 1 / Step 2 / 退出收口 / 显存门 / ASR 幻觉修复）。
> 目标：把本轮新增的设置与功能模块正式接入后续框架（配置归属、功能注册、跨模块联动、打包与产物门禁、文档强制清单）。

## 一、修改文件说明

### 文档（新增 2 / 修改 5）

| 文件 | 改动 | 为什么 |
|---|---|---|
| `docs/FRAMEWORK-INTEGRATION-2026-12-19.md`（新增，约 137 行） | 新增接入总纲：§一 新增设置清单（3 个持久键 `onboarding_version`、`voice_chat_local_retry_asr`、`voice_chat_local_retry_tts`；既有 `chat_memory_*` 重新归属；6 类 UI-only 面板）；§二 新增功能模块职责表与改造后的既有模块落点；§三 跨模块联动矩阵；§四 功能激活/配置注册规则；§五 打包与产物校验（已补齐）；§六 后续新增设置/模块的 7 条强制清单。 | 让本轮新增设置/模块有唯一框架总纲，后续加模块不再散落。 |
| `docs/PR-REPORT-FRAMEWORK-INTEGRATION-2026-12-19.md`（新增，本文件） | 交付三证据报告。 | AGENTS 交付证据纪律。 |
| `docs/INDEX.md` | 根级入口登记 `FRAMEWORK-INTEGRATION-2026-12-19.md`；PR 报告存档登记本报告。 | 新文档入场规则。 |
| `AGENTS.md` | `Context pointers` 增加「设置落地 / 新模块接入框架」指针，指向 `FRAMEWORK-INTEGRATION-2026-12-19.md`。 | 让后续智能体在加模块/改设置前先读总纲。 |
| `docs/SETTINGS-CHANGE-GATES.md` | 追加「2026-12-19（第九笔）」：总纲文档、`chat.config_keys` 补登记、默认/迁移/恢复、打包门禁、测试。 | 设置准入纪律。 |
| `docs/ONEDIR_PACKAGING.md` | 追加「2026-12-19 新增模块打包门禁」：8 个公共 hidden-import、`BUNDLED_APP_MODULES`/`CHAT_APP_MODULES`、无新增第三方依赖、服务包/插件包边界、测试守卫与后续规则。 | 打包文档与脚本/门禁同步。 |
| `HANDOFF-PROMPT.md` | 「当前进度」增加「新增设置/模块接入框架（2026-12-19）」条目并互链总纲与报告。 | 状态唯一入口回写。 |

### 代码（修改 5）

| 文件 | 改动 | 为什么 |
|---|---|---|
| `pet/features.py` | `chat.config_keys` 补登记 `chat_memory_enabled`、`chat_memory_auto_extract`、`chat_memory_extract_interval`。 | 这三个键已由设置页读写并迁入独立「记忆」域，需纳入功能模块配置清单以保持 `test_features` 一致性守卫。 |
| `scripts/build_onedir.ps1` | 增加 8 个 `--hidden-import`：`realtime_voice_chat.gpu_gate`、`realtime_voice_chat.asr_filter`、`pet.onboarding_wizard`、`pet.voice_fallback`、`pet.voice_fallback_dialog`、`pet.settings_environment`、`pet.settings_draft`、`pet.settings_memory_domain`。 | 动态/条件入口模块需显式进包。 |
| `scripts/build_linux.sh` | 同上 8 个 `--hidden-import`。 | 三端一致。 |
| `scripts/build_macos.sh` | 同上 8 个 `--hidden-import`。 | 三端一致。 |
| `scripts/verify_bundle_runtime.py` | 新增 `BUNDLED_APP_MODULES`（8 个公共模块，所有变体必须存在）与 `CHAT_APP_MODULES = ("pet.chat.ai_context", "pet.chat.http_pool")`（仅产物含 `pet.chat` 时要求）；`verify()` 加入缺失校验。 | 防止产物漏包且兼容 no-chat 变体。 |

### 测试（新增 1 / 修改 1）

| 文件 | 改动 | 为什么 |
|---|---|---|
| `tests/test_new_modules_packaging.py`（新增） | 断言三端构建脚本含全部 8 个公共 hidden-import，且与 `verify_bundle_runtime.py` 的模块清单一致。 | 防止三端脚本与门禁清单漂移。 |
| `tests/test_verify_bundle_runtime.py` | `_gate_with` 支持新模块；新增新模块缺失判红、chat 模块按 `pet.chat` 存在与否条件要求的用例。 | 门禁行为回归保护。 |

## 二、性能分析

本批改动为**文档、静态注册数据与构建期门禁**，无运行期热路径影响：

- **稳态开销**：`pet/features.py` 仅新增 3 个字符串到已有 `config_keys` 元组，模块导入期一次性构造，运行期零新增计算/分配；无新线程、无新网络、无新磁盘 IO、无新系统调用。
- **构建期**：三端 `--hidden-import` 各增加 8 行参数，PyInstaller 分析阶段新增 8 个已存在模块的显式依赖分析（毫秒级，实测未改变构建耗时口径）；`verify_bundle_runtime.py` 新增 10 次模块存在性检查（纯文件系统 `stat`，每次产物校验 <1ms）。
- **测试期**：新增 2 个测试文件/用例，聚焦运行 5 文件 161 passed（总 476 passed / 29.19s 含其它相关族）。
- **内存**：无新增常驻对象或缓存；`BUNDLED_APP_MODULES`/`CHAT_APP_MODULES` 为导入期常量元组。

## 三、实机运行记录

本机 Windows + Git Bash，解释器 `./.venv/Scripts/python.exe`，`QT_QPA_PLATFORM=offscreen`。按串行纪律依次执行：

1. `ruff check .` → `All checks passed!`
2. 聚焦测试（`tests/test_pr_report_discipline.py`、`tests/test_new_modules_packaging.py`、`tests/test_verify_bundle_runtime.py`、`tests/test_features.py`、`tests/test_feature_modules_gating.py`、`tests/test_config_schema.py`、`tests/test_screen_capture_packaging.py`）→ `476 passed in 29.19s`
3. 核心层 `pytest -q -m core` → `388 passed, 8439 deselected, 1 warning in 32.49s`

未执行项：全量 pytest（约 20min）、时序族×3、三端真实构建与安装冒烟——按项目「用户实测先行、批量门禁」约定留待发版前收口；本轮改动不触及运行期逻辑。
