# PR 报告：旧 TTS 彻底退役、缺陷修复、重复实现合并与 Overlay 热路径优化（2026-12-19）

> **基线**：`master` @ `75ec248`（工作区含同日第一轮清理/设置重构未提交改动）。
> **分支**：`master`　**日期**：2026-12-19
> **范围**：按用户逐项确认执行：彻底退役 Legacy TTS、删除零引用手动工具、删除用户可见旧文案、修复潜在缺陷、合并未合并的重复实现、优化潜在热路径、重命名过时测试文件、删除本地产物。
> **关联**：[`PR-REPORT-CLEANUP-2026-12-19.md`](PR-REPORT-CLEANUP-2026-12-19.md)、[`OPTIMIZATION-ROADMAP-2026-12-19.md`](OPTIMIZATION-ROADMAP-2026-12-19.md)、[`../HANDOFF-PROMPT.md`](../HANDOFF-PROMPT.md)。

## 一、核心特性

| # | 行动 | 结果 |
|---|---|---|
| 1 | 彻底退役 Legacy TTS | 删除 `pet/tts/{edge,mimo,sapi}.py`、`pet/tts_diagnostics.py` 及旧测试；移除 `edge-tts` 依赖与三端 `--collect-all edge_tts`；移除 8 个旧平铺配置键与旧导出；`verify_bundle_tts.py` 重构为 `verify_bundle_runtime.py`（校验 keyring/aiohttp/certifi）；`test_voice_chime_mimo.py` 重命名为 `test_voice_chime_backends.py`。保留旧配置值 `edge/mimo/sapi` → 豆包的读取期迁移。 |
| 2 | 删除零引用手动工具 | 删除 5 个零引用诊断脚本与 4 个零引用测试辅助脚本（见 §二）。 |
| 3 | 删除用户可见旧文案 | 作者账号 `@MerZlin` → `@void-HaoNan`；删除重置提示与设置文档中的「灵动岛」残留；移除 `edge-tts` 诊断文案（随模块删除）。 |
| 4 | 修复潜在缺陷 | 本地 ASR 默认 URL 按后端取 8001/8002；`danmaku_source` 改为函数内延迟导入 aiohttp。 |
| 5 | 合并重复实现 | 抽出 `pet/clip_interval.py`（FrameSeqClip/WebMClip 共用间隔落地）与 `pet/narrow_lock_retry.py`（ChatMemory/ProactiveMemory 共用窄锁重试）；`SpriteBehavior._pick` 委托 `predictive_prewarm.pick_from_pool`。 |
| 6 | 优化潜在热路径 | Overlay 多屏每 tick 每只 sprite 屏解析 3 次 → 1 次；托盘 500ms 轮询分类表缓存并在库状态变化时失效。 |
| 7 | 删除本地产物 | 删除 `assets/characters/shenshen/frameseq/`、`assets/icon-preview.png`、`.scratch/`、`.workbuddy/` 与 Python/ruff/pytest 缓存。 |

**红线 / 不变量**：
- `realtime_voice_chat/` 仍为 stdlib + 惰性 aiohttp、Qt-free；公开 API 与语音行为（除本次明确修复的默认 URL 缺陷）不变。
- 当前语音报时/朗读只保留注册表内 `pet/tts/doubao.py` 与 `pet/tts/gpt_sovits.py`；旧配置中的 `edge/mimo/sapi` 值在读取时迁移为 `doubao`，不导致加载失败。
- Overlay 的 `home_screen` 归属、DPR 重喂、屏信号 watch 与托盘图标行为保持一致（附带回归测试）。
- 未运行任何 git 写操作；第一轮清理与原有设置重构未提交改动完整保留。

## 二、修改文件说明

### 删除

| 文件 | 行数 | 原因 |
|---|---|---|
| `pet/tts/edge.py` | 394 | Legacy TTS 彻底退役（edge-tts provider）。 |
| `pet/tts/mimo.py` | 202 | Legacy TTS 彻底退役（MiMo provider，早已不在注册表）。 |
| `pet/tts/sapi.py` | 244 | Legacy TTS 彻底退役（SAPI5 provider，早已不在注册表）。 |
| `pet/tts_diagnostics.py` | 43 | 仅被 legacy `edge.py` 使用；用户可见提示含 edge-tts。 |
| `pet/voice_chime_tts_panel.py` | 237 | 第一轮清理确认零引用并删除（旧语音报时后端折叠面板）。 |
| `tests/test_tts_edge.py`、`test_tts_sapi_thread.py`、`test_tts_diagnostics.py` | 292 / 113 / 57 | 随退役 provider/诊断模块删除。 |
| `scripts/verify_bundle_tts.py`、`tests/test_verify_bundle_tts.py` | 346 / 199 | 被 `verify_bundle_runtime.py` 及对应测试取代。 |
| `scripts/bench_idle_decode_throttle.py`、`diagnose_clipboard.py`、`gen_agent_sounds.py`、`make_click_sound.py`、`pos_diag.py` | — | 用户确认删除：全仓零引用手动工具。 |
| `tests/diagnose.py`、`tests/smoke.py`、`tests/manual_ssl_proxy_check.py`、`tests/win_diag.py` | — | 用户确认删除：全仓零引用手动脚本（`smoke.py` 还引用已不存在的 `assets/videos`）。 |
| `assets/characters/shenshen/frameseq/`（约 1007MB）、`assets/icon-preview.png`、`.scratch/`、`.workbuddy/` | — | 用户确认删除：本地产物/临时目录（gitignore）。 |
| `pet/__pycache__`、`tests/__pycache__`、`.pytest_cache`、`.ruff_cache` 等 | — | 可重建缓存。 |

### 重命名 / 新增

| 文件 | 说明 |
|---|---|
| `tests/test_voice_chime_mimo.py` → `tests/test_voice_chime_backends.py` | 内容早已只测豆包/GPT-SoVITS，改名消除过时命名（321 行）。 |
| `scripts/verify_bundle_runtime.py`（新增 331 行） | 校验核心运行时模块闭包：keyring/keyring.backends/aiohttp/aiohttp.client/certifi（Windows 另加 win32ctypes.pywin32.win32cred）；保留 PYZ+_internal 扫描与防假红逻辑；移除 edge-tts 版本门禁。 |
| `tests/test_verify_bundle_runtime.py`（新增 204 行） | 闭包过滤、最小模块、环境检查、平台条件回归。 |
| `pet/clip_interval.py`（新增） | `ClipIntervalMixin`：FrameSeqClip / WebMClip 共用 `_apply_interval` / `_flush_pending_interval` / `_set_interval_now`。 |
| `pet/narrow_lock_retry.py`（新增） | `retry_with_narrow_lock` + 重试常量：ChatMemory / ProactiveMemory 共用窄锁外退避重试。 |

### 修改 — Legacy TTS 退役

| 文件 | 改动 |
|---|---|
| `pet/voice_chime.py` | 删除 `DEFAULT_VOICE/RATE/PITCH`、`VOICE_OPTIONS`、`voice_label`、`clean_voice/rate/pitch`、`edge_rate_arg/edge_pitch_arg`、`BACKEND_EDGE/MIMO`、`_LEGACY_BACKEND_IDS`；`default_chime_config`/`normalize_chime_config` 不再输出 voice/rate/pitch；`clean_backend` 仍把旧 `edge/mimo/sapi` 与未知值归一为 `doubao`。 |
| `pet/config.py` | `_initial_data` 与 reload 白名单删除 8 个旧平铺键：`voice_chime_voice/rate/pitch`、`voice_chime_mimo_{model,voice,style}`、`voice_chime_sapi_{voice,rate}`；旧 config 多余键加载时忽略，不崩。 |
| `pet/features.py` | `voice` FeatureSpec 的 `config_keys` 移除上述 8 键，更新说明。 |
| `pet/voice/chime_service.py` | 删除 `EDGE_TTS_MISSING` / `MIMO_KEY_MISSING` 兼容别名；清理注释。 |
| `pet/tts_secrets.py` | 删除 `MIMO_API_KEY_REF`。 |
| `pet/tts/base.py`、`doubao.py`、`pet/voice/self_talk.py`、`pet/voice_chime_quotes.py` | 清理旧 provider 文档/注释引用。 |
| `requirements.txt` | 删除 `edge-tts` 依赖与旧注释；保留 `pycaw` 等其余依赖。 |
| `scripts/build_linux.sh`、`build_macos.sh`、`build_onedir.ps1` | 移除 `--collect-all edge_tts`，改调 `scripts/verify_bundle_runtime.py`。 |
| 测试：`test_voice_chime.py`、`test_voice_chime_service.py`、`test_voice_chime_settings_layout.py`、`test_config_schema.py`、`test_settings_page_guide.py`、`test_settings_copy_lint.py`、`test_self_talk_voice_precache.py`、`test_tts_secrets.py`、`test_packaging_keyring_notices.py`、`test_festival_settings_layout.py`、`test_settings_process_isolation.py`、`test_runtime_dependencies.py`、`test_architecture.py` | 更新旧键/旧 provider/edge-tts 断言；构建脚本断言改为要求 `verify_bundle_runtime.py` 且不再含 edge-tts；移除 `comtypes` 白名单与 edge_tts 惰性导入条目。 |

### 修改 — 缺陷修复

| 文件 | 改动 |
|---|---|
| `realtime_voice_chat/service.py` | 引入 `asr_service.default_url_for_backend`；本地 ASR 工厂 `url` 回退与失败日志都按后端取默认地址（whisper 8001 / qwen3 8002）；显式 `asr_url` 覆盖不变。 |
| `realtime_voice_chat/danmaku_source.py` | 移除顶层 `import aiohttp`，改为 `TYPE_CHECKING` 注解 + 在 `fetch_room_conf` / `open_danmaku_ws` / `open_douyin_ws` 内延迟导入；模块导入不再把 aiohttp 拉进 `sys.modules`。 |
| `tests/test_voice_chat_service.py` | 新增 qwen3/whisper 默认 URL 回归（含 start 超时差异）。 |
| `tests/test_voice_chat_danmaku.py` | 新增子进程导入 `danmaku_source` 不加载 aiohttp 的回归。 |

### 修改 — 重复实现合并

| 文件 | 改动 |
|---|---|
| `pet/frameseq_clip.py`、`pet/webm_clip.py` | 类继承 `(QObject, ClipIntervalMixin)`，删除三个重复方法；各自保留不同的 `set_playback_speed`（间隔来源与 WebM readrate 升级逻辑）。 |
| `pet/chat/memory.py`、`pet/proactive/memory.py` | 保留实例方法 `_retry_with_narrow_lock`（委托共享 helper，保持测试 monkeypatch seam 与签名不变），删除重复实现；常量别名保留。 |
| `pet/sprite_behavior.py` | `_pick` 委托 `predictive_prewarm.pick_from_pool(pool, exclude, rng=self.rng)`。 |

### 修改 — Overlay 热路径

| 文件 | 改动 |
|---|---|
| `pet/overlay_shell.py` | `_sync_sprite_screens` 每宿主只解析一次每只 sprite 的屏（`id(sprite)->screen` 映射）并传映射给 `overlay._feed_dpr(screens)`；新增 `_idle_categories()` 按库对象/可播放版本/目录表身份/names 缓存分类表，库变化时失效。 |
| `pet/overlay_window.py` | 新增 `_resolve_sprite_screen(sprite, screens=None)`；`_feed_sprite_dpr` / `_feed_dpr` / `_sync_sprite_screen_watch` 接受可选映射复用，直接调用路径回退 `_sprite_screen`。 |
| 测试：`tests/test_overlay_hosts_multiscreen.py`、`tests/test_overlay_tray_icon.py`、`tests/test_sprite_dpr.py` | 新增回归：每 tick 每 sprite 屏解析 1 次；DPR 喂入复用映射零回调；分类表缓存且库状态变化会失效。 |

### 修改 — 旧文案 / 文档

| 文件 | 改动 |
|---|---|
| `pet/settings_about.py`、`tests/test_settings_about.py` | GitHub 账号 `@MerZlin` → `@void-HaoNan`（与项目主页链接一致）。 |
| `pet/settings_reset_defaults.py`、`tests/test_settings_reset_defaults.py`、`tests/test_settings_slot_config_route.py` | 重置提示删除「灵动岛」；测试同步更新。 |
| `pet/settings_slot_config.py`、`pet/settings_search.py`、`tests/test_settings_slot_config_route.py` | 删除文档串中的「灵动岛」/过时行标题示例。 |
| `docs/ONEDIR_PACKAGING.md`、`docs/ADDING-A-TTS-PROVIDER.md`、`docs/NETWORK-PROXY-AND-VPN-2026-09-22.md` | 更新为当前 TTS 注册表与 `verify_bundle_runtime.py`，旧 edge-tts 仅作历史注记。 |
| `docs/DEV-HANDOVER.md`、`docs/ISSUE-EDGE-TTS-VOICE-DEPRECATION-2026-09-22.md` | 顶部加历史状态说明（edge-tts 已退役）。 |
| `docs/OPTIMIZATION-ROADMAP-2026-12-19.md`、`HANDOFF-PROMPT.md`、`docs/INDEX.md` | 移除已清理 `.scratch` 交接链接、更新断点与本报告登记。 |

### 测试验证用新增/修改

- `tests/test_voice_chime_backends.py`（重命名）、`tests/test_voice_chime.py`、`tests/test_voice_chime_service.py`、`tests/test_config_schema.py`、`tests/test_settings_page_guide.py`、`tests/test_voice_chime_settings_layout.py`、`tests/test_runtime_dependencies.py`、`tests/test_architecture.py`（见上）。
- `tests/test_voice_chat_service.py`、`tests/test_voice_chat_danmaku.py`（缺陷修复回归）。
- `tests/test_overlay_hosts_multiscreen.py`、`tests/test_overlay_tray_icon.py`、`tests/test_sprite_dpr.py`（热路径回归）。

## 三、实现要点

- **彻底退役但保留迁移**：`pet/tts/__init__.py` 只 import `doubao`、`gpt_sovits`；`clean_backend` 与 `_resolve_backend` 对旧配置值 `edge/mimo/sapi` 仍映射到 `doubao`，因此用户的旧 `config.json` 不会因为删除旧键/旧 provider 而失效；旧平铺键不再进入默认配置与 reload 白名单。
- **构建门禁替换**：`verify_bundle_tts.py` 原本围绕 edge-tts 版本/元数据；改为 `verify_bundle_runtime.py` 后校验关键运行时闭包（keyring/aiohttp/certifi + Windows keyring 后端），维持三端构建在 PyInstaller 之后的「缺模块则退出码 4」能力。
- **重复合并保持 seam**：`_retry_with_narrow_lock` 保留为实例方法并委托共享 helper，测试里 `mem._retry_with_narrow_lock = boom` 仍生效；`ClipIntervalMixin` 无 `__init__`，不参与 QObject 初始化；`frameseq_clip`/`webm_clip` 仍各自保留不同 `set_playback_speed`。
- **Overlay 映射语义**：映射只在同一 tick 内使用，未命中 `id(sprite)` 或未传映射时回退 `_sprite_screen`；`None` 映射与 `_sprite_screen` 同口径回退本窗屏；第三方直接调用 `_feed_dpr()` 的路径行为不变。
- **托盘缓存失效**：缓存键包含 `library` 对象、`playable_stamp`、`manifest`/`folder_map`/`folder_files` 对象身份与 `names` 元组；库重扫或切换后缓存自动失效，异常仍由 `_idle_first_frame_pixmap` 捕获返回 `None`。

## 四、性能分析

**方法（可复现）**：
- 环境：Windows 11、Python 3.12.10（`.venv`）、PySide6 6.12.0、`QT_QPA_PLATFORM=offscreen`。
- 命令 1（热路径回归测试）：`pytest -q tests/test_overlay_hosts_multiscreen.py::test_sync_sprite_screens_resolves_each_sprite_once_per_tick tests/test_sprite_dpr.py::test_feed_dpr_reuses_resolved_screen_map tests/test_overlay_tray_icon.py::test_idle_first_frame_categories_cached_and_invalidated`
- 命令 2（既有 tick 微优化基准，第一轮记录）：`PYTHONPATH=. ./.venv/Scripts/python.exe .scratch/bench_tick_cleanup.py`（脚本已随 `.scratch` 清理；结果 76.67 → 74.00 µs/tick）。
- 命令 3（依赖/导入守门）：`pytest -q tests/test_runtime_dependencies.py tests/test_verify_bundle_runtime.py tests/test_voice_chime_service.py`。

| 指标 | 实测/证据 | 归属 |
|---|---|---|
| Overlay 多屏每 tick 屏解析次数（每只 sprite） | 3 次 → 1 次（`test_sync_sprite_screens_resolves_each_sprite_once_per_tick`：`len(resolved) == len(sprites)`；`test_feed_dpr_reuses_resolved_screen_map`：壳层传映射时 `_screen_of_sprite` 回调计数为 0） | 热路径（多屏 tick，最高 ~110Hz） |
| 托盘轮询分类表构建次数 | 多次 `_idle_first_frame_pixmap` 调用只构建 1 次 `build_categories`；库 names/目录表/版本变化后重新构建（回归测试覆盖） | 热路径（500ms → 5s 轮询） |
| `TickDriver._sync_tier` | 76.67 → 74.00 µs/tick（−3.5%），`_all_sprites()` 2→1 次/iter（第一轮基准，8 overlay×50 sprite，5000 次） | 热路径（档位判定） |
| Legacy TTS 删除 | 删除产品代码 394+202+244+43 行模块、测试 661 行、构建自检脚本 346 行；依赖列表移除 edge-tts；构建脚本移除 3 处 `--collect-all edge_tts` | 构建/导入 |
| 重复实现合并 | 删除 3 个完全重复的 clip 间隔方法（两处 → 一处 mixin）、1 份 `_retry_with_narrow_lock` 实现（两处 → 一处 helper）、1 份采样逻辑 | 维护面 |
| 解析 `danmaku_source` / `pet.tts` | 新进程导入 `danmaku_source` 不再加载 aiohttp（回归测试）；`test_tts_providers_keep_top_level_imports_light` 通过 | 启动/导入路径 |

**结论**：
1. **稳态开销**：多屏 Overlay 每 tick 每只 sprite 的屏归属解析由 3 次降为 1 次（约省 2/3 屏几何查询）；托盘轮询稳态不再重建分类表；其余为删代码/依赖/重复逻辑，稳态开销不增。
2. **新增路径成本与触发频率**：Overlay 仅增加一次同 tick 映射构建（每 sprite 一次 `_screen_of_sprite`，与原第一次调用等价）；`id(sprite)` 命中为 O(1)。`_resolve_sprite_screen` 仅在映射未命中/直接调用时回退原回调，无额外热路径查询。`verify_bundle_runtime.py` 只在构建期运行，不进入产品运行路径。
3. **系统调用 / 网络 / 磁盘 / 线程**：未引入新的系统调用、网络请求、磁盘 I/O 或线程；`danmaku_source` 延迟导入减少了模块导入期依赖；删除本地产物减少磁盘占用约 1GB（`frameseq/`）。
4. **内存与缓存**：新增 Overlay 分类缓存仅在 `OverlayShell` 生命周期内保留一份分类表（与 `BehaviorController` 同量级），键失效逻辑保证不跨角色/库状态残留；`test_tts`/`tts_diagnostics`/旧 provider 删除减少常驻代码与可能的动态导入内存。

## 五、实机运行记录

本机真实环境：Windows，仓库根 `D:\Users\21903\Documents\realtime-voice-chat`，`.venv` Python 3.12.10。

1. 静态与编译：
   - `./.venv/Scripts/python.exe -m ruff check .` → `All checks passed!`
   - `./.venv/Scripts/python.exe -m compileall -q pet realtime_voice_chat scripts tools packaging integrations` → exit 0
   - `./.venv/Scripts/python.exe scripts/verify_bundle_runtime.py --environment` → exit 0，末行 JSON：
     `{"required_modules": 6, "checked": ["aiohttp", "aiohttp.client", "certifi", "keyring", "keyring.backends", "win32ctypes.pywin32.win32cred"], "missing": []}`
2. 子代理聚焦回归（分组执行，`QT_QPA_PLATFORM=offscreen`）：
   - Legacy TTS 退役：`556 passed, 3 skipped`（另复跑 `tests/test_voice_chime_service.py`: `135 passed`；旧 config.json 含 8 个删除键 + `voice_chime_tts_backend=sapi` 实测加载不崩、后端归一到 `doubao`）。
   - 缺陷修复：10 个 voice_chat/asr/danmaku 测试文件 `253 passed`；新进程直检输出 `lazy ok`（`aiohttp` 未进入 `sys.modules`）。
   - 重复实现合并：421 passed（frameseq/webm/flight/chat_memory/proactive_memory/sprite_behavior/prewarm 等）。
   - Overlay 热路径：定向 7 文件 183 passed；扩展 `tests/test_overlay_*.py tests/test_sprite_dpr.py tests/test_tray_*.py`：`612 passed`（新增 3 条回归）。
   - 主代理收口（旧文案 + 缺陷回归）：`tests/test_settings_about.py tests/test_settings_reset_defaults.py tests/test_settings_slot_config_route.py tests/test_voice_chat_service.py tests/test_voice_chat_danmaku.py` → `127 passed`。
3. 全量回归（4 分块顺序执行，隔离 `APPDATA`；按用户要求转去制定下一阶段方案时中断）：
   - chunk 0：`1983 passed, 2 failed, 3 skipped`（210.9s）。2 例为 `tests/test_voice_chat_danmaku_login.py::test_scan_login_reuse_saves_cookie_and_reports_reuse` 与 `::test_scan_login_success_polls_until_logged_in_and_saves_cookie`，均为 `ui_env` 未收到 cookie 保存（顺序相关 Qt/全局状态污染）；单跑该测试文件 `35 passed`，前序文件组合复跑 `99 passed`，与本次功能改动无直接关系，列入 Phase 0 修复。
   - chunk 1：`2175 passed, 8 skipped`（476.3s）。
   - chunk 2、chunk 3：未完成（用户中断）；全量门禁收口见 `docs/OPTIMIZATION-PLAN-2026-12-19.md` Phase 0。
4. 实机 GUI 手工验收：本轮未由用户手动验收；待用户确认后再按项目流程跑时序族×3 与三端构建。构建脚本改动（`verify_bundle_runtime.py` 接入、移除 `--collect-all edge_tts`）仅通过语法检查/环境模式和单测验证，未实际重打 PyInstaller 包。

## 六、测试与验证

| 门 | 命令 | 结果 |
|---|---|---|
| 静态检查 | `python -m ruff check .` | All checks passed |
| 编译 | `python -m compileall -q pet realtime_voice_chat scripts tools packaging integrations` | exit 0 |
| 构建期依赖门（环境模式） | `python scripts/verify_bundle_runtime.py --environment` | exit 0（6 modules required, missing []） |
| 核心层 | `pytest -m core -q` | 见最终验证（预计含新增 core 测试） |
| 聚焦族 | 见 §五 | 556+253+421+612+127 passed（部分测试有重叠，实际以各命令输出为准） |
| 全量 | 4 分块 `pytest -q <files>`（隔离 APPDATA） | 部分完成：chunk0 `1983 passed / 2 failed(顺序相关) / 3 skipped`；chunk1 `2175 passed / 8 skipped`；chunk2/3 被用户中断（Phase 0 收口） |
| 报告纪律 | `pytest -q tests/test_pr_report_discipline.py` | 待 Phase 0 门禁收口复跑（本报告与 INDEX 已登记） |
| 时序族×3 / 三端构建 / 安装冒烟 | — | 未运行（按项目验证流程，待用户确认后执行） |

## 七、已知限制与后续

1. **旧配置值迁移仍在读取期**：`voice_chime_tts_backend` 的旧字符串（`edge/mimo/sapi`）在 Config 加载时不立即改写，由 `clean_backend`/`_resolve_backend` 在读取时映射为 `doubao`；旧平铺键会被丢弃。这样保证旧配置不崩，但配置文件里可能残留未知旧键直到下次保存。
2. **未实际重打三端安装包**：`verify_bundle_runtime.py` 的真实产物扫描（CArchive/PYZ/_internal）仅由单测覆盖；真实 PyInstaller 构建与安装冒烟需在发版批执行。
3. **本地测试环境差异**：全量分块使用隔离 `APPDATA`；与此前相同，重 Qt 族存在已知环境性风险（`test_chat_themes` 等），按项目纪律隔离单跑处理。
4. **未改的其他重复实现**：服务层 `_split_host_port`/`_poll_exit` 跨模块重复、`DanmakuSource`/`DouyinAdapter` 生命周期重复、`asr._open_local_url` 与 `tts._open_url` 重复仍在（不在本轮用户点名清单内；避免扩大行为敏感改动面）。
5. **本地产物清理范围**：`assets/characters/shenshen/frameseq/` 删除后，构建/首跑会按现有 `frameseq_provision` 从 `videos/` 重新生成派生帧序列；`assets/icon-preview.png` 可由图标脚本重新生成；`.scratch/` 与 `.workbuddy/` 为本地临时/工具记录已删除。

## 八、风险与回滚

- 风险等级：中低。行为改动仅限两处明确缺陷修复（ASR 默认端口、aiohttp 延迟导入）与热路径等价重构；其余为退役/删除/合并/文案/文档。
- 无新增配置键（净删除 8 个旧平铺键）；无持久化格式升级；旧配置值迁移保留。
- 回滚：逐文件 `git checkout -- <path>` 可恢复本轮修改/删除（新文件需移除）；`tests/test_voice_chime_backends.py` 回滚时改回旧名；恢复 `.scratch`/`frameseq` 等本地产物需从备份/重生成（按用户要求已删除）。
