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
  ASR / TTS session threads). No `PySide6`, no `import pet.*`, no Qt event loop.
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
  (endpoint, barge-in, arbiter/relevance, speech splitting, context window, language
  options, speech text, voice scene) must stay unit-testable without audio hardware or
  network.
- Module map: audio chain `mic / endpoint / asr / tts / tts_service / player / winmm /
  barge_in`; orchestration `service / context / arbiter / hwprobe / gpu_gate /
  trace / scene`; local engines `asr_worker / qwen3_asr_worker / asr_service / asr_filter`;
  utilities `scheduler / speech_text / secrets / language_options`.
- Voice scene understanding (`realtime_voice_chat/scene.py`, pure stdlib): wake-word hard
  gate (only drops when wake is enabled and the name was not called) + local scene hints
  (direct / other_agent / ambient / unclear, hints only — never hard-drops otherwise) +
  minimal scene contract prompt (judge whether the utterance is addressed to the pet;
  don't grab others' tasks; general-audience, all-age, any-scenario) + streaming
  `SceneReplyFilter` parsing `【回应】/【提醒】/【沉默】`. Anything written into the
  persona/system prompt is user-editable: `default_system_prompt` (persona),
  `voice_chat_scene_prompt` (contract body, empty = built-in) and
  `voice_chat_style_prompt` (spoken style, empty = built-in).

### Desktop pet adapter (`pet/`)

- `pet/voice_factory.py` builds `VoiceChatService` from pet config + keyring + current
  chat provider and injects Qt seams. `pet/voice_chat/` holds the voice behavior settings
  page; `pet/settings_model_api.py` assembles the 「模型与 API」 domain (chat model,
  thinking/web, vision, generation); `pet/settings_voice_chat_domain.py` mounts the
  「语音对话」 domain's behavior rows plus the 语音识别/语音合成 sections (moved there
  2026-12-25).
  - `VoiceChatService` also takes `context_turns` / `context_chars` (config keys
    `voice_chat_context_turns` default 12, `voice_chat_context_chars` default 4000),
    `language` (`zh` default; `en`/`ja` add a spoken-language rule so replies match
    `tts_language`), `wake_word_enabled` / `wake_names` (config keys
    `voice_chat_wake_word_enabled`, `voice_chat_wake_word`, default empty = pet display
    name), `scene_understanding` (default on), `scene_assist_enabled` (config key
    `voice_chat_scene_assist_enabled`, default on; off only disables 【提醒】),
    `scene_prompt` (config key `voice_chat_scene_prompt`) and injectable `clock`. It exposes thread-safe
    `cancel_external(source=None)` and callback attributes `on_turn_finished_cb`
    (once per finished/cancelled/errored turn, with source) and `on_mic_activity_cb`
    (bool on speech start/end); `AppShell` wires these to running plugins.
  - `resolve_tts_backend` respects `voice_chat_tts_backend_explicit` (set automatically
    by `Config.set("voice_chat_tts_backend", ...)`): an explicit `doubao_cloud` choice
    is never overridden by GPU recommendation + reference audio. Non-empty
    `voice_chat_tts_model_gpt` / `voice_chat_tts_model_sovits` weight paths are applied
    to GPT-SoVITS `/set_gpt_weights` and `/set_sovits_weights` by
    `pet/tts/weights_sync.py::WeightSyncedTts` (voice-chat TTS helper, not a chime
    provider — do not register it in `pet/tts/__init__.py`). `GptSovitsLocalTts` uses
    `read1` so streaming chunks play as they arrive, and active TTS streams are closed
    on barge-in / cancel / stop. Owned GPT-SoVITS processes spawned by
    `GptSovitsServiceManager` run with `CUDAGraph=0` (CUDA graph capture failures on
    Blackwell poison `CUDACachingAllocator` via `captures_underway` and turn into silent
    chunks + `IncompleteRead`) and write server stdout/stderr to `voice-tts-server.log`
    next to the state file (never `DEVNULL` for the default spawn). GPT-SoVITS's error
    branch yields a 1-second all-zero PCM block before dropping chunked connections:
    non-stream `pet/tts/gpt_sovits.py::synth` rejects all-zero WAVs (one retry, never
    writes/caches them), and `GptSovitsLocalTts` holds back leading all-zero PCM (≤1s)
    and raises Chinese `TtsUnavailable` (never raw `IncompleteRead`) if the stream
    aborts before real audio; intentional `TtsStream.close()` ends iteration silently.
  - `resolve_llm_provider` passes the chat `web_search` settings onto the voice
    `ProviderConfig`. Mic turns inject `<time_context>` (current local time/weekday/
    timezone and elapsed since last `created_at`) into the latest rendered user
    message only — never into stored history or the static system prompt.
- **Local voice components**: `pet/voice_components.py` is the single source of truth for
  readiness and installation (faster-whisper / Qwen3 models under `<data>/models/`;
  GPT-SoVITS under `<data>/packs/tts-gpt-sovits` or user-configured
  `voice_chat_tts_service_dir`). `pet/voice_component_ui.py` + `pet/voice_component_consent.py`
  render the status card, consent dialog and background install job.
- **Chat providers**: `pet/chat/` holds the shared AI context (`ai_context`), providers,
  model list dialog, chat windows (modern + classic style), memory facade, and the
  settings page. Provider templates live in `pet/provider_templates.py` (shared with the
  onboarding wizard). LLM keys always come from the active chat provider (or a same-endpoint
  provider).
  - `PromptBuilder` (`pet/chat/prompt.py`) keeps system static for prefix cache, stamps
    historical user messages with their local send time, puts current time + recalled
    memory in `<memory_context>` on the latest user message, and pair/alternation-trims
    history so it never starts with an orphan assistant message. `ChatWindow` keeps the
    built user text (with `<memory_context>`) when attaching images and resolves the
    configured vision model for image turns.
  - `ChatWindow` (`pet/chat/widgets.py`) persists/flushes any pending finished assistant
    reply before starting another turn or switching sessions (idempotent by request id,
    so completed replies cannot be dropped mid-typewriter), persists non-empty stopped
    partials, keeps unsent drafts per session, and exposes 「重新生成」 on the last reply.
  - `OpenAICompatibleProvider` redacts API/web-search keys from every error string and
    logs, maps HTTP 401/403/429/5xx to actionable Chinese messages, retries transient
    failures (429/502/503/504/network) at most twice with bounded `Retry-After` backoff
    **only before any content/reasoning token is emitted** (cancel-aware), falls back to
    parsing non-SSE JSON completions, and bounds the web-research planner (12s per call,
    25s total budget; pure clock/date questions skip web research). `_urlopen` uses
    `_SameOriginRedirectHandler` (same scheme/host/port only) and still follows system
    proxy via `urllib` default handlers; `pet/chat/web_search.py` reuses that guarded
    opener and refuses non-loopback plain HTTP when an API key is attached.
- **Memory** (`pet/memory/` + `pet/chat/memory.py` facade): one SQLite DB per instance
  (`memory[-instance].db`, WAL) isolated by `character_id`. `MemoryService`/`policy.py`
  owns trust, sanitization/injection filtering, `UPDATE`/`SUPERSEDE` conflict supersede
  and `enforce_entry_limits` (internal active cap 100 entries / 4000 chars; overflow is
  **soft-archived** with `meta.evicted=True`, never deleting `manual` or `layer="user"`
  manual entries). `ChatMemory.apply_ops` applies the same policy hygiene (auto FORGET
  never hard-deletes manual/user-layer entries and only soft-deletes).
  - Retrieval uses bigram-union keywords for FTS5/BM25 plus optional vector recall via
    process-wide `pet/memory/embedding.py::shared_encoder()` (one ONNX session, cached
    model hash, background warmup, embeddings computed outside SQLite write transactions,
    dedup similarity against stored vectors). Chat recall receives `vector_search` via
    `MemoryPayload.vector_search` → `PromptBuilder`; external entries are query-ranked
    (top 3) and wrapped `<external_memory>`; danmaku `who` is kept in `meta` and rendered.
  - `VoiceMemoryAdapter` filters non-explicit mic utterances locally
    (`is_voice_memory_worthy`: skip questions/commands/greetings/fillers/time queries) and
    writes survivors as `trust="derived"` facts, never `user` facts. Explicit
    `记住偏好：/记住教训：/记住话题：/记住：` commands reuse `parse_remember_command` and
    store `manual` entries in the mapped layer, working even with `chat_memory_auto_extract`
    off. Switches are read from config live per call; consolidation protects
    `manual`/`layer="user"`/pinned entries (not all `trust="user"`). Legacy `memory.json`
    migration filters legacy `sessions*` dirs by `instance_id`.
- Live-danmaku sources/login/policy/UI live in the private `dsh-pet-live` plugin repo; the
  public core only has generic external `TurnProposal` / `submit_external` and
  `pet/plugin_api.py` / `pet/plugin_host.py`. `pet/` also owns the pet shell
  (window/animation/bubble/menus/character packs/packaging/updater).
  Plugin keyring access is namespaced: a plugin may only read/write `plugin/<id>/…`;
  manifest `legacy_keyring_refs` are read/clear-only; anything else is denied with a
  `keyring_denied` diagnostic.
  Plugin settings are declared on `SettingsDomain` via declarative callbacks
  (`field_groups` / `values` / `run_action` / `action_status`; writes go through
  `apply` with partial key maps) and rendered by the host inside a per-plugin
  modal settings dialog (`pet/plugin_settings_dialog.py`); field rows live only
  in that dialog (never in the main settings draft, default marks or main search).
  The 「插件」 page (`pet/settings_plugins_domain.py`) renders one compact icon card
  per plugin (`pet/plugin_card.py`: `manifest.icon` + `description`, signature/
  state/license badges, feature + enable toggles, 「设置」 button, license quick
  actions, update badge/button); `PluginCard.label` / `hint_label` are searchable
  from the main settings search. License UI is driven only by the plugin runtime
  `plugin_runtime_status()["license"]` dict (`state` / `allowed` / `message` /
  `trial_days` / `trial_seconds` / `remaining_seconds` / `purchase_prompt` /
  `contact` / `edition` / `includes_updates` / `license_id` / `licensee`) and standard actions
  `start_trial` / `activate_license(value=code)`; no author-only backdoor.
  `build_page` is a custom-page fallback only and plugin settings never get a
  sidebar domain. Plugin update source/check/update live in
  `pet/plugin_update_panel.py` (`PluginUpdatesDialog`); the 「更新」 page only
  manages app updates.
  - TurnProposal / event / status interop: core `arbiter.coerce_proposal` accepts core
    `TurnProposal`, `Mapping`, duck-typed objects (incl. `to_dict()`, such as
    `pet.plugin_api.TurnProposal.to_dict()` with full `items` carrying `who`/`meta`),
    and normalizes `deadline_ms <= 0` to `None`. `PluginVoiceProxy.cancel_external`
    routes to `VoiceChatService.cancel_external`. `PluginHost._source_emit` coerces
    `pet.plugin_api.InputEvent`, `Mapping`, `to_dict()` and `.text` duck objects (keeping
    `who`/`kind`/`user_id`/`meta`) instead of rejecting foreign `InputEvent` classes;
    `_source_status` accepts either `(state, detail)` or one mapping and stores string
    `state` plus flattened `detail` fields; `plugin_runtime_status()` exposes normalized
    `source` status.
  - Lifecycle & danmaku memory: `AppShell` forwards `on_turn_finished` / `set_mic_active`
    to running plugins from the voice service callbacks (plugin orchestrator must not
    treat `source="mic"` turn-finished as an external slot release — that is handled by
    `set_mic_active(False)`), `enable_plugin_feature` restarts a running plugin, and
    `_on_plugin_event` lazily feeds `DanmakuMemorySink` (`session_id` = plugin
    `platform:room`, gated by chat feature + `chat_memory_enabled` +
    `chat_memory_external_write`, flushed on close).
  - Plugin UI: `PluginCard` renders a live source-status line (`pluginSourceStatus_<id>`)
    refreshed in place on timer; `PluginSettingsDialog` shows source status + latest
    diagnostic at top and polls `action_status` every 1.5s while visible. Declarative
    `apply` returning `{"ok": False, "message": ...}` rolls back with a humanized message
    (no exception class names). Plugin packages are only loaded from
    `default_plugins_dir()/<id>/<version>` after Ed25519 + SHA-256 verification; same
    version re-install requires `force=True` or a version bump, and plugin changes take
    effect after restarting the plugin/app.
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
  `dsh-pet-standalone` (variant suffix in packaged builds) so existing users keep their
  `config.json`, sessions, memory DB, voice caches and autostart entry. Do not rename it.
- **No dual-track compatibility**: when a feature is replaced, delete the old implementation,
  old UI entry and its tests instead of keeping a compatibility branch. Config loading still
  normalizes / ignores retired config keys so existing `config.json` files never crash.

## Behavior invariants (do not change without user direction)

1. **Microphone always wins**: while a mic turn is active, external/danmaku turns accumulate
   in pending and never preempt.
2. **Mic interrupts external turns**: user speech cancels the running external turn and
   collects pending text into a mixed reply prompt.
3. **Relevance gate**: external turns only reply to questions / interactions / gifts /
   superchats; batch window aggregates from the first event (default 2000ms), cooldown
   3000ms; gifts/guards/superchats pass at full relevance.
4. **Barge-in**: energy threshold ×3 during playback, 200ms consecutive, 300ms tail guard;
   interrupt does `gen++` → cancel turn → reset player → asynchronously re-arm ASR.
5. **Multi-turn context**: in-memory rolling window (default 12 turns / 4000 chars,
   pair-trimmed keeping newest pair); per-entry timestamp, source/trust and speaker label
   preserved and surfaced to the model alongside current time; only **spoken** text enters
   history; persona system prompt stays first.
6. **Master volume**: `pet_volume` (0–100) scales PCM samples in `StreamPlayer`; never
   touches system volume.
7. **External services**: an already-running GPT-SoVITS or `douyinLive` service is a client
   target only — never take over, never kill unless this process started it (`stop_owned`
   stops owned instances only). `bit` CLI and `douyinLive` packages are never bundled and
   never installed or logged out automatically; installs run only on explicit user-clicked
   plugin action buttons in background threads with visible progress.
8. **Secrets**: Doubao/LLM/search API keys and danmaku cookies live in keyring only — never in
   `config.json`, never in logs; keys are redacted from surfaced provider errors and are
   never forwarded across cross-origin or protocol-downgrade redirects.
9. **Languages**: the product supports only Chinese / English / Japanese (Doubao cloud ASR
   supports Chinese / English). Options come from `realtime_voice_chat/language_options.py`.

## Design & documentation

- **UI design spec**: `docs/DESIGN-SPEC.html` is the visual/interaction baseline for the
  wizard, bubbles and settings window. Design tokens in `pet/ui_tokens.py` and theme QSS in
  `pet/settings_theme_qss.py` / `pet/onboarding_style.py` are the code source of truth; read
  the spec before changing UI so spacing/colors/hierarchy do not drift.
- **Current docs only**: `docs/INDEX.md` lists the active documents. Do not add historical
  reports, handover logs, archived plans or old research to `docs/`; replace outdated
  statements in place instead. Do not leave links to removed project documents in docs; code comments should describe current behavior.
- **Settings rules**: read `docs/SETTINGS-CHANGE-GATES.md` before adding/moving/changing any
  setting row, config key or feature module. Settings rows show title + control only; full
  hint text lives in the 「?」 popover (`SettingRow.hint_label` stays hidden, `text()` keeps
  the full copy for search/lint/screen readers). The chat-model section uses
  `SettingRow(form=True)` wizard-style rows.
- **Packaging / updates**: read `docs/ONEDIR_PACKAGING.md` before touching build scripts,
  bundled modules, updater channels, installer or release gates.
- **Domain vocabulary**: `CONTEXT.md`. **Local engine guides**:
  `LOCAL-ASR-安装指引.md`, `GPT-SOVITS-安装指引.md` (opened from in-app buttons).
- **Technical references**: `docs/ADDING-A-TTS-PROVIDER.md`,
  `docs/AGENT_LINK_PROTOCOL.md`, `docs/DSH-REQUEST-EVENT-CATALOG.md`,
  `docs/NETWORK-PROXY-AND-VPN-2026-09-22.md`, `docs/WINDOW_PY_SPLIT_GUIDE.md`.
- **Compliance**: `PRIVACY.md`, `TRADEMARK.md`, `THIRD_PARTY_NOTICES.md`,
  `THIRD_PARTY_BUNDLE.md` are packaged/validated by the release gate; keep them in sync with
  bundled assets and dependencies.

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

### CI cost discipline

- **推送前必过三道本地门**：ruff、全量 pytest、受影响时序测试族高负载复跑（3 遍）。
- **门禁按合并批跑**：连续开发多个功能时，每个功能只做聚焦红→绿 + 相关族复跑，攒批后跑
  一次总门禁再合并推送。
- **写时序测试 = CI 优先纪律**：真实线程/Qt 事件循环用事件同步（Event/Condition）+ 宽预算，
  禁止固定 sleep 猜时序、禁止赌目录枚举顺序、禁止用 monotonic 绝对值做回拨算术。
- **CI 红先读日志再动手**：连续两轮修同一族不绿，停止重试并隔离该族。
- Run focused tests before `python -m pytest -q`. Set `QT_QPA_PLATFORM=offscreen` in headless
  environments. A restricted macOS sandbox may deny Unix socket creation; rerun QLocalServer
  tests with local IPC permission rather than treating errno 1 as a product failure.

## 验证流程（2026-12-18 用户指令：实测先行，避免返工）

**开发 → 用户本人实测验收到 → 才跑门禁/构建/发版**。不在用户未确认的代码上跑全量门禁
（避免改来改去白跑 20 分钟门禁）。门禁期间冻结代码，攒齐一次跑；重载串行（门禁→族×3→构建），
不并发抢 CPU/Qt（并发会触发原生堆腐蚀崩溃→返工）。

## 测试分层（快门禁）

- **核心层** `pytest -m core`：纯逻辑无 Qt（realtime_voice_chat 的端点/仲裁/TTS 协议/
  播放器/语言选项/显存门等）。日常开发改核心先跑这个。
- **全量** `pytest -q`：含桌宠 Qt 层，发版前跑。
- 循环 GC 已在 conftest 永久关闭（缓解 Qt 析构竞态堆腐蚀）；xdist 实测更慢+时序假红，不采用。
- 重 Qt 族若套件中崩，隔离单跑（单跑全绿属环境性，非代码缺陷）。
