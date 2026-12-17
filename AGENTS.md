# Engineering guide — realtime-voice-chat

## Project shape

**The product is a real-time voice chat engine; the desktop pet is the default output
adapter.** The engine lives in `realtime_voice_chat/`; the PySide6 desktop pet plus its
voice wiring lives in `pet/`.

```mermaid
classDiagram
    class VoiceChatService {
      +start()
      +stop()
      +submit_danmaku()
    }
    class Scheduler {
      <<Protocol>>
      +start(interval_ms, callback)
      +stop()
    }
    class ThreadScheduler
    class QtScheduler
    class Secrets {
      <<Protocol>>
      +get(key)
      +set(key, value)
      +persisted(key)
      +clear(key)
    }
    class VoiceFactory {
      +build_voice_chat_service(config)
    }
    class PetApp
    class PetWindow

    VoiceChatService --> Scheduler
    ThreadScheduler ..|> Scheduler
    QtScheduler ..|> Scheduler
    VoiceFactory --> VoiceChatService
    VoiceFactory --> QtScheduler
    PetApp *-- VoiceFactory
    PetApp *-- PetWindow
```

### Core package red line (`realtime_voice_chat/`)

- **Dependencies: Python standard library + `aiohttp` only** (aiohttp imported lazily inside
  ASR / danmaku session threads). No `PySide6`, no `import pet.*`, no Qt event loop.
- Everything host-specific is injected by the caller:
  - `scheduler=` — `start(interval_ms, callback) / stop()`; default
    `realtime_voice_chat.scheduler.ThreadScheduler` (stdlib daemon thread, headless-safe);
    the pet adapter injects a QTimer implementation (`pet/voice_factory.py:QtScheduler`) so
    callbacks run on the GUI thread.
  - `connect_chat=` — wires chat `delta/finished/error` signals; default duck-typed
    `signal.connect(slot)`; the Qt adapter injects `QueuedConnection` wiring.
  - `secrets` (`realtime_voice_chat.secrets` protocol) — the pet adapter passes
    `pet.tts_secrets` (keyring).
- Keep top-level imports light: heavy dependencies load at use points. Pure logic
  (endpoint, barge-in, arbiter, relevance, speech splitting, context window) must stay
  unit-testable without audio hardware or network.
- Module map: audio chain `mic / endpoint / asr / tts / tts_service / player / winmm /
  barge_in`; orchestration `service / context / arbiter / relevance / hwprobe`;
  danmaku `danmaku_source / danmaku_login / douyinlive_service`; utilities `scheduler /
  speech_text / secrets`.

### Desktop pet adapter (`pet/`)

- `pet/voice_factory.py` builds `VoiceChatService` from pet config + keyring + DeepSeek
  provider and injects Qt seams. `pet/voice_chat/` holds the Qt settings page and danmaku
  login dialog. The rest of `pet/` is the pet shell (window/animation/bubble/menus/packaging/
  updater) inherited from `MerZlin/dsh-pet-indesktop` v4.4.0.
- `python -m pet` enters through `pet/__main__.py`; `PetApp` owns application services,
  `PetWindow` owns legacy interactive pet behavior, `MovieLibrary` owns animation media.
  Keep Qt objects on their owning thread and communicate across threads with queued signals.
- **Two render topologies, one process.** `PET_RENDER_TOPOLOGY=overlay` renders every pet as
  a `PetSprite` inside an `OverlayWindow` (multi-pet in-process); `PetWindow` remains the
  capture/legacy surface. `ScreenHost` owns per-screen worlds; `OverlayShell` stays single.
  Cross-display movement is gated by the global `allow_cross_screen` key (default off).
- **Pet identities** are fixed 0..128. Profiles live only in `config-slot-N.json`, global
  settings in `config.json`, active membership in versioned `overlay-active-pets.json`.
  Closing a pet preserves its profile and services; startup/exit never rewrite active
  membership. Reset and autostart are global-scope settings.
- **Feature-module activation** (`pet/features.py` + `pet/feature_activation.py`):
  non-core capabilities are gated by `feature_activation` (`null` = undecided → one-time
  migration: upgrades inherit, fresh installs get core only). Three gate layers share
  `is_active(fid)`: menu projection, settings pages, and execution seams (gate before
  construction, not stop after).
- **One module = one settings sidebar domain**: each feature gets a dedicated sidebar
  domain (precedent: 「语音对话」, `pet/settings_voice_chat_domain.py`). Inactive domain
  shows exactly one `<module>_activate` row editing the pending feature set — never a
  second `feature_activation` writer.
- **Data directory compatibility**: `APP_DIR_NAME` in `pet/config.py` stays
  `dsh-pet-standalone` (variant suffix in packaged builds). It is a historical data-dir
  name kept so existing users keep their `config.json`, sessions, voice caches and
  autostart entry. Do not rename it with the repository.

## Behavior invariants (do not change without user direction)

1. **Microphone always wins**: while a mic turn is active, danmaku accumulate in pending,
   never preempt.
2. **Mic interrupts danmaku**: user speech cancels the running danmaku turn and collects
   pending danmaku into a mixed reply prompt.
3. **Danmaku relevance**: only reply to questions / interactions / gifts / superchats;
   batch window aggregates from the first event (default 2000ms), cooldown 3000ms;
   gifts/guards/superchats pass at full relevance.
4. **Barge-in**: energy threshold ×3 during playback, 200ms consecutive, 300ms tail guard;
   interrupt does `gen++` → cancel turn → reset player → asynchronously re-arm ASR.
5. **Multi-turn context**: in-memory rolling window 12 turns / 2000 chars, pair-trimmed;
   only **spoken** text enters history; persona system prompt stays first.
6. **Master volume**: `pet_volume` (0–100) scales PCM samples in `StreamPlayer`; never
   touches system volume.
7. **External services**: an already-running GPT-SoVITS or douyinLive service is a client
   target only — never take over, never kill unless this process started it. `bit` CLI is
   referenced, never bundled, installed or logged out.
8. **Secrets**: Doubao/LLM keys and danmaku cookies live in keyring only — never in
   `config.json`, never in logs.

## Change discipline

- Preserve user changes in a dirty worktree and keep generated build output out of commits.
  Do not run `git commit` / `git push` unless the user asks.
- Fix behavior test-first at a public seam. For Qt regressions, use real event loops and
  process boundaries; mock only OS/network boundaries that cannot run deterministically.
- A fix is complete when the focused regression is red before the product change, green
  afterward, and verification matches the risk gate below.
- Run the full suite for shared models/config migrations, application lifecycle, threading,
  packaging/dependencies, platform branches, changes spanning multiple test domains, or the
  final accumulated branch before merge. Focused plus related tests suffice for isolated
  presentation/widget changes when persisted data/lifecycle/platform dispatch are unchanged;
  record why the full suite was skipped.
- Keep QLocal test server names short (POSIX socket path length limit).

### Docs-first documentation discipline

修改任何实际行为之前，先更新相关文档；改完立即回写。接管入口是 `HANDOFF-PROMPT.md`
（「当前进度」= 唯一状态入口）；新文档必须按 `docs/INDEX.md` 的入场规则登记并互链。
旧仓历史报告统一放 `docs/history/`，不再往 `docs/` 根新增历史文档。

### Delivery evidence discipline (2026-09-22 起，硬要求)

每个 PR / 功能批次必须交付**三份证据**，缺一即视为未完成（模板：
`docs/PR-REPORT-TEMPLATE.md`；细则：`docs/DEV-HANDOVER.md` §8.2/§8.3）：

1. **修改文件说明**：逐文件写「改了什么 + 为什么」，含增删行数与新增/删除文件。
2. **性能分析**：受影响路径的**实测**数字（命令 + 环境 + 样本量），逐条回答稳态开销、
   新增路径成本与触发频率、有无新的系统调用/网络/磁盘/线程、内存有无增长。形容词不算分析。
3. **实机运行记录或报告**：本机真实环境（不是 CI、不是 mock）跑过的命令、真实输出与
   用户可见行为确认；无法自动验证的能力必须给出排查证据，不许用沉默代替结论。

报告写入 `docs/PR-REPORT-<主题>-<YYYY-MM-DD>.md`，在 `docs/INDEX.md` 登记。
`tests/test_pr_report_discipline.py` 对 2026-09-22 之后的报告强制校验三节与索引登记
（旧仓归档在 `docs/history/` 的报告同样纳入扫描）。**豁免**：纯文档/文案/依赖版本号这类
不改变运行行为的改动可只保留第 1 条，但须在说明里写明豁免理由。

### CI cost discipline

- **推送前必过三道本地门**：ruff、全量 pytest、受影响时序测试族高负载复跑（3 遍）。
- **门禁按合并批跑**：连续开发多个功能时，每个功能只做聚焦红→绿 + 相关族复跑，攒批后跑
  一次总门禁再合并推送；批内证据照常进各自报告。
- **写时序测试 = CI 优先纪律**：真实线程/Qt 事件循环用事件同步（Event/Condition）+ 宽预算，
  禁止固定 sleep 猜时序、禁止赌目录枚举顺序、禁止用 monotonic 绝对值做回拨算术。
- **CI 红先读日志再动手**：连续两轮修同一族不绿，停止重试并隔离该族。
- Run focused tests before `python -m pytest -q`. Set `QT_QPA_PLATFORM=offscreen` in headless
  environments. A restricted macOS sandbox may deny Unix socket creation; rerun QLocalServer
  tests with local IPC permission rather than treating errno 1 as a product failure.

## Context pointers

找文档先查 `docs/INDEX.md`（每条一句话 + 何时必读；新文档入场必须登记并互链）。
高频专项指针：

- **延迟/链路设计与历史实测数字**：`docs/history/PR-REPORT-VOICE-PHASE2-MIC-ASR-2026-12-17.md`（麦+端点+ASR）、
  `docs/history/PR-REPORT-VOICE-PHASE3-OUTBOUND-2026-12-17.md`（TTS/播放/TTFA）、
  `docs/history/PR-REPORT-VOICE-PHASE4-BARGE-IN-2026-12-17.md`（打断）、
  `docs/history/PR-REPORT-VOICE-V1.0.2-COMPLETION-2026-12-18.md`（弹幕/主音量/上下文/人设/审计修复）、
  `docs/history/ARCHITECTURE-AUDIT-2026-12-18.md`（整机实测与遗留项）。
- **弹幕扫码登录 / cookie**：`docs/DANMAKU-BIT-LOGIN-2026-12-18.md`。
- **设置落地**：`docs/SETTINGS-CHANGE-GATES.md`（新增/移动/改设置前必读）。
- **联网与代理/VPN**：`docs/NETWORK-PROXY-AND-VPN-2026-09-22.md`（TTS/弹幕/更新/对话/本地服务）。
- **新增 TTS provider**：`docs/ADDING-A-TTS-PROVIDER.md`（`pet/tts` 注册表；语音对话走
  `realtime_voice_chat/tts.py` 的流式 provider）。
- **打包 / 更新**：`docs/ONEDIR_PACKAGING.md`、`docs/ONLINE-UPDATE.md`（改 PyInstaller
  spec、`--exclude-module`/`--collect-all`/`--add-data`、平台构建脚本或 `pet/updater.py` 前必读）。
- **ffmpeg / 关机路径**：`docs/ISSUE-111-WINDOWS-SESSION-END-FFMPEG-2026-09-12.md`。
- **角色素材**：`docs/ASSET-PIPELINE.md`、`docs/PACK-PUBLISHING.md`；`assets/characters/<id>/videos/`
  加 manifest 是一个角色包，保留相对路径与大小写；`frameseq/` 是派生产物不入库。
- **桌宠设置/菜单**：`docs/SETTINGS-INFORMATION-ARCHITECTURE-2026-08-27.md`、
  `docs/CONTEXT-MENU-RESEARCH-AND-REFACTOR-2026-08-25.md`、`docs/WINDOW_PY_SPLIT_GUIDE.md`。
- **人设/台词预设**：`docs/PERSONA-PHRASES-PRESET-STORAGE-2026-09-08.md`、
  `docs/PERSONA-TEMPLATE-FIELD-ALIGNMENT-2026-09-05.md`。
- **PR 合并教训**：`docs/PR-MERGE-LESSONS-2026-09-12.md`（叠放 PR 冲突、组合红线、时序 flake 纪律）。
- **历史先例**：`docs/history/README.md`。

## Agent skills

### Issue tracker

Issues and specs use Local Markdown under `.scratch/<feature-slug>/`. See
`docs/agents/issue-tracker.md`.

### Triage labels

Use the five canonical local triage states. See `docs/agents/triage-labels.md`.

### Domain docs

Use the single-context layout: root `CONTEXT.md` and system ADRs under `docs/adr/`. See
`docs/agents/domain.md`.

### Work handoff

For unfinished multi-ticket work, read and refresh the feature's
`.scratch/<feature-slug>/HANDOFF.md` before ending or resuming work. Keep the exact
breakpoint there; see `docs/agents/handoff.md`.

## 验证流程（2026-12-18 用户指令：实测先行，避免返工）

**开发 → 用户本人实测验收到 → 才跑门禁/构建/发版**。不在用户未确认的代码上跑全量门禁
（避免改来改去白跑 20 分钟门禁）。门禁期间冻结代码，攒齐一次跑；重载串行（门禁→族×3→构建），
不并发抢 CPU/Qt（并发会触发原生堆腐蚀崩溃→返工）。

## 测试分层（快门禁）

- **核心层** `pytest -m core`：纯逻辑无 Qt（realtime_voice_chat 的端点/仲裁/弹幕codec/TTS协议/
  播放器/服务管理等 10 文件 158 例，~6s）。日常开发改核心先跑这个。
- **全量** `pytest -q`：含桌宠 Qt 层（~7852 例，~20min），发版前跑。
- 循环 GC 已在 conftest 永久关闭（缓解 Qt 析构竞态堆腐蚀）；xdist 实测更慢+时序假红，不采用。
- test_chat_themes 等重 Qt 族若套件中崩，隔离单跑（单跑全绿属环境性，非代码缺陷）。
