# PR 报告：全仓集群审计修复批（2026-12-18）

> **基线**：`ae34faf`（master，审计前工作区干净；本批修改未提交）  
> **分支**：`master`　**日期**：2026-12-18  
> **范围**：43 个实现/配置文件、58 个测试文件、6 个文档文件  
> **关联**：`.scratch/swarm-heads2.txt` / `.scratch/swarm-p1.txt` / `.scratch/swarm-test-p1.txt`（审查摘要）

## 一、核心特性

基于 123 个子代理逐行审查全仓的发现，本批集中修复核心语音链路、设置/启动、外部服务与安装安全、桌宠稳定性及测试治理的高优先级缺陷：

| # | 能力 | 说明 |
|---|---|---|
| 1 | 语音链路可靠性 | ASR 建连异步化与迟到回调隔离；关闭打断仍屏蔽播放期端点；零音频/错误回合正常收尾；状态回落 listening；预录去重；TTS 流关闭 |
| 2 | 设置与启动 | 设置页补 LLM 密钥行与弹幕朗读行；人设单真源；B站换号/退出按钥匙串语义；状态查询后台化；启动编排器语义修正；签名补齐 |
| 3 | 外部服务与安装安全 | 服务管理器代次隔离与重启自愈；校验和不信任镜像；zip 路径穿越防护；Agent 联动安全与后台化 |
| 4 | 桌宠稳定性 | 气泡/提醒/隐藏/右键菜单状态机收敛；指令通道无自触发写盘；slot 回滚保数据；HDR/变调/主动识屏/harness/chat 生命周期修复 |
| 5 | 测试治理 | 移除固化缺陷的断言、隔离真实网络/自启副作用、补核心回归 |

**红线 / 不变量**：核心包仍只依赖 stdlib+aiohttp（零 Qt）；麦绝对优先/麦打断弹幕/相关性筛选/barge-in/播出才入史/主音量 PCM 级缩放/外部服务只当客户端/密钥只进 keyring 均保持。

## 二、修改文件说明

### 实现与配置

| 文件 | 增删 | 改动意图 |
|---|---|---|
| `integrations/dsh-pet-bridge/index.js` | +9 / -1 | cordis/request-run 仅落白名单字段（保留文档约定的截断 errorMessage 例外） |
| `integrations/hermes-pet-bridge/__init__.py` | +4 / -0 | approval 事件补 api_server 会话抑制 |
| `packaging/pet_entry_no_chat.py` | +5 / -0 | 启动最前调用 sanitize_plugin_path() |
| `packs-index.json` | +22 / -22 | app_min 4.4.0→0.1.0；角色包 URL 指向本仓 |
| `pet/agent_link/__init__.py` | +169 / -21 | pnpm 仅安装路径自动安装、卸载后台化；DeepSeek base_url 精确 host+https；同 pid 重载旧忙态 scope 回收 |
| `pet/app.py` | +203 / -24 | 启动编排器先评估后展示/退出停表；TTS 自动后端统一 resolve_tts_backend、服务先起+warmup 等就绪；签名补齐；角色回退落盘 |
| `pet/chat/ai_settings_page.py` | +42 / -6 | 人设脏标记避免覆盖；provider id 唯一；删除 provider 清 keyring 凭据 |
| `pet/chat/legacy_widgets.py` | +43 / -10 | 旧聊天窗同步修复重试绑定/清空 last user/写失败提示 |
| `pet/chat/lifecycle.py` | +140 / -6 | 多 worker 全部退出才释放窗口；新增 detach_and_wait_service/rearm_service |
| `pet/chat/memory.py` | +5 / -3 | ChatMemory.add 写失败返回失败 |
| `pet/chat/widgets.py` | +74 / -12 | 切换/新建/清空/换角色前 flush 待落库回复；重试绑定原气泡/用户消息；写失败如实提示 |
| `pet/click_talk_dialog.py` | +17 / -8 | 切行动画前保存上一行编辑 |
| `pet/edge_probe.py` | +2 / -0 | 松手/进入前取消重进倒计时 |
| `pet/features.py` | +2 / -0 | voice_chat.config_keys 补齐 voice_chat_tts_autostart、voice_chat_tts_service_dir |
| `pet/harness_launcher.py` | +35 / -11 | stop_self_launched_harness 单飞等待在途并共享结果 |
| `pet/overlay_settings_command.py` | +31 / -9 | claim/consume 无变更不写盘；未来 issued_at 视为非法/过期 |
| `pet/overlay_shell.py` | +18 / -3 | 指令文件签名筛噪；退出收口全部子宠素材库 |
| `pet/proactive/__init__.py` | +3 / -3 | pet_name() 移入 try/finally |
| `pet/quick_chat.py` | +6 / -2 | 关闭时 detach+等待/隔离 worker，重开 rearm |
| `pet/screen_capture/hdr_capture.py` | +1 / -2 | 映射缓冲长度按 RowPitch*height |
| `pet/settings_standalone.py` | +5 / -1 | ensure_audio_channel 返回前 apply_config() |
| `pet/slot_manager.py` | +4 / -3 | 迁移回滚失败保留 .migration_staging |
| `pet/speech_bubble.py` | +47 / -24 | show_image 交互气泡保护、title_first 样式恢复、内部窗口变化抑制 hidden_signal |
| `pet/startup_orchestrator.py` | +168 / -44 | 全 skip 不标首启/不显示全就绪；已见标记后缺项提示；voice_service 真实校验；bili/douyin 状态后台查询 |
| `pet/tts/doubao.py` | +1 / -1 | 变调 ffmpeg 显式 -f mp3 |
| `pet/voice_chat/danmaku_login_dialog.py` | +62 / -2 | 支持 reuse=False、拒绝旧 reuse 结果、重试前等旧 worker 退出 |
| `pet/voice_chat/settings_page.py` | +213 / -35 | 补 LLM 密钥行（keyring）与弹幕朗读行；人设脏写；B站以钥匙串 cookie 为登录判据+换号不复用；异步状态查询缓存 |
| `pet/voice_factory.py` | +85 / -26 | 数值/布尔/设备设置保留合法 0 与兜底；未接入本地 ASR 归一豆包云；探测失败哨兵不缓存 |
| `pet/window.py` | +50 / -10 | 右键菜单先抑制再隐藏气泡；隐藏收口物理/交互状态与定时器；恢复重挂/推进提醒 |
| `pet/window_alerts.py` | +15 / -6 | bubble_blocked 菜单期抑制；隐藏中不重挂/不推进提醒 |
| `pet/window_screen.py` | +0 / -1 | 全屏隐藏不在 host.hide 前提前隐藏气泡 |
| `realtime_voice_chat/cli_install.py` | +57 / -24 | 校验和仅官方源（镜像只下 zip）；zip 路径段冒号/盘符拒绝与 commonpath 复核；manifest 写入重试 |
| `realtime_voice_chat/context.py` | +29 / -7 | trim_history 单条超预算满足限制；HistoryWriter 暴露 last_error、flush 如实报告失败、close 收口线程 |
| `realtime_voice_chat/danmaku_login.py` | +114 / -56 | begin_qr(reuse) 换号不复用；并发/取消/spawn 竞态修复；残留锁 pid 校验 |
| `realtime_voice_chat/douyinlive_service.py` | +93 / -45 | 独立 cancel/代次；owned 崩溃可重拉；logout 失败关闭；ensure_ready 单次探测 |
| `realtime_voice_chat/hwprobe.py` | +3 / -3 | 探测失败返回 None 与成功无卡区分 |
| `realtime_voice_chat/mic.py` | +49 / -18 | waveIn 回调与 stop/关闭握手，stop 清空队列/预录环防旧音频污染 |
| `realtime_voice_chat/player.py` | +13 / -4 | trim_leading_silence 奇数字节跨 chunk 对齐；主音量 docstring 改为 PCM 级口径 |
| `realtime_voice_chat/service.py` | +262 / -78 | 异步 ASR 建连与会话令牌过滤迟到回调；关闭打断时播放期仍屏蔽端点/ASR；自然/静音/错误/零音频回合收尾与状态回落；预录去重；投机错误清理；播放线程停启收敛；TTS 流关闭；同实例 ChatService 规范化 |
| `realtime_voice_chat/speech_text.py` | +3 / -0 | _word_safe_cut 保护数字与小数点之间切断 |
| `realtime_voice_chat/tts.py` | +24 / -4 | TtsStream 增加 close()，本地/云端流显式关闭底层 HTTP 响应 |
| `realtime_voice_chat/tts_service.py` | +48 / -22 | 每次启动独立 cancel Event + 代次校验、stop_owned 有界 join、旧 worker 不覆盖新状态/不产生孤儿 |
| `realtime_voice_chat/winmm.py` | +1 / -0 | WinmmSoundPool.play_clip 跟随默认输出设备 |

### 测试

| 文件 | 增删 | 覆盖 |
|---|---|---|
| `tests/test_agent_link.py` | +8 / -8 | agent_link 同 pid 重载夹具更新 |
| `tests/test_agent_link_threads.py` | +191 / -0 | 卸载不装 pnpm/后台串行/base_url host/旧 scope 回收回归 |
| `tests/test_alert_queue.py` | +106 / -0 | 菜单期/隐藏期提醒抑制与恢复回归 |
| `tests/test_app_startup_fallback.py` | +8 / -3 | FileNotFoundError 回退与配置落盘断言 |
| `tests/test_bridge_instance_scope.js` | +29 / -0 | cordis/request-run 白名单落盘测试 |
| `tests/test_character_packs_page.py` | +15 / -0 | 仓库 packs-index app_min 兼容性守卫 |
| `tests/test_chat_memory.py` | +33 / -0 | 记忆写失败如实返回/提示 |
| `tests/test_chat_subsystem.py` | +237 / -6 | 打字机落库、重试绑定、会话切换清理回归 |
| `tests/test_chat_window_lifecycle.py` | +97 / -0 | 多 worker 释放窗口与隔离 worker 回归 |
| `tests/test_ci_workflows.py` | +1 / -0 | 对应模块回归 |
| `tests/test_click_talk_dialog.py` | +46 / -0 | 切行保存编辑回归 |
| `tests/test_config_schema.py` | +13 / -0 | 端点 0 值保留 |
| `tests/test_edge_probe.py` | +35 / -0 | 重进倒计时拖拽松手不卡死回归 |
| `tests/test_feature_modules_gating.py` | +107 / -3 | 语音域 38 行、人设/provider 清理/standalone 回归 |
| `tests/test_features.py` | +64 / -0 | config↔feature 双向守卫、no-chat 消毒守卫 |
| `tests/test_first_frame_budget.py` | +2 / -0 | 预算 fixture 恢复防污染 |
| `tests/test_harness_launcher.py` | +72 / -0 | 单飞并发等待回归 |
| `tests/test_harness_ownership.py` | +15 / -7 | 对应模块回归 |
| `tests/test_hermes_pet_bridge.py` | +44 / -0 | api_server approval 抑制回归 |
| `tests/test_overlay_settings_command.py` | +29 / -0 | 无变更不写盘/未来时间戳回归 |
| `tests/test_pack_download.py` | +2 / -2 | 注册表夹具 app_min/URL 同步 |
| `tests/test_packaging_keyring_notices.py` | +3 / -0 | 对应模块回归 |
| `tests/test_persona_template.py` | +5 / -3 | 泄漏断言改为可失败真实断言 |
| `tests/test_proactive.py` | +45 / -1 | in-flight 守卫真测与 pet_name 异常释放 |
| `tests/test_quick_chat.py` | +24 / -0 | 关闭等待 worker 回归 |
| `tests/test_requested_regressions.py` | +63 / -12 | Dock 偏好/菜单销毁/keyring 不落明文真实断言 |
| `tests/test_runtime_dependencies.py` | +29 / -6 | find_spec 探测不执行模块顶层代码 |
| `tests/test_screen_capture_hdr_capture.py` | +24 / -0 | 带填充 RowPitch 映射回归 |
| `tests/test_settings_about.py` | +1 / -1 | 对应模块回归 |
| `tests/test_settings_default_marks.py` | +17 / -4 | autostart 打桩防写宿主机 |
| `tests/test_slot0_lifecycle.py` | +39 / -0 | 退出收口子宠库/指令签名筛噪 |
| `tests/test_slot_and_memory.py` | +31 / -0 | 回滚失败保留 staging |
| `tests/test_speech_bubble.py` | +91 / -0 | 交互气泡保护/title_first 状态/内部隐藏抑制 |
| `tests/test_startup_orchestrator.py` | +123 / -5 | 全 skip/后台状态/voice_service 回归 |
| `tests/test_tts_doubao.py` | +20 / -0 | ffmpeg -f mp3 回归 |
| `tests/test_voice_chat_bubble_flow.py` | +72 / -0 | 零音频收尾/TTS 流关闭回归 |
| `tests/test_voice_chat_cli_install.py` | +131 / -0 | 校验源/路径穿越/manifest 重试/logout 回归 |
| `tests/test_voice_chat_context.py` | +58 / -0 | trim/HistoryWriter 失败与 close 回归 |
| `tests/test_voice_chat_danmaku_live.py` | +3 / -0 | 热生效键参数化补齐 |
| `tests/test_voice_chat_danmaku_login.py` | +249 / -0 | reuse=False/并发 begin/取消/spawn 竞态回归 |
| `tests/test_voice_chat_douyinlive.py` | +118 / -0 | 代次/崩溃重拉/探测/logout 回归 |
| `tests/test_voice_chat_factory.py` | +111 / -2 | 打断关闭屏蔽/0 值保留/ASR 回退夹具回归 |
| `tests/test_voice_chat_hwprobe.py` | +4 / -5 | 探测失败返回 None 断言 |
| `tests/test_voice_chat_hwprobe_wiring.py` | +51 / -5 | 本地 ASR 回退要豆包 key/探测失败不缓存回归 |
| `tests/test_voice_chat_mic.py` | +127 / -0 | stop 握手/清空队列/回调忽略回归 |
| `tests/test_voice_chat_oneclick.py` | +5 / -0 | 异步状态查询等待 |
| `tests/test_voice_chat_player.py` | +24 / -0 | 奇数字节对齐回归 |
| `tests/test_voice_chat_service.py` | +213 / -3 | 异步建连/迟到回调/打断屏蔽/零音频/停启线程回归 |
| `tests/test_voice_chat_settings_page.py` | +198 / -6 | LLM 密钥/弹幕朗读/人设/B站账号/异步查询回归 |
| `tests/test_voice_chat_source_distinction.py` | +68 / -0 | 静音/零音频/同实例 ChatService 回归 |
| `tests/test_voice_chat_splitting.py` | +10 / -0 | 小数切分回归 |
| `tests/test_voice_chat_tts.py` | +28 / -0 | TTS 流 close 回归 |
| `tests/test_voice_chat_tts_service.py` | +55 / -0 | 旧 worker 代次隔离回归 |
| `tests/test_voice_chime_service.py` | +57 / -5 | 固定时钟/清理服务/不整点联网 |
| `tests/test_voice_hotapply_devices_cache.py` | +35 / -0 | 签名补齐键/人设变更重建回归 |
| `tests/test_window_pause.py` | +138 / -1 | 隐藏提醒/物理状态/定时器收口回归 |
| `tests/test_winmm_sound.py` | +25 / -0 | play_clip 跟随默认设备回归 |
| `tests/test_voice_startup_wiring.py` | +346 / -0（新文件） | app 层启动编排器/本地 TTS 顺序/teardown 回归（新文件） |

### 文档

| 文件 | 增删 | 改动意图 |
|---|---|---|
| `HANDOFF-PROMPT.md` | +9 / -6 | 回写当前修复批状态与历史 S1/S2 已完成 |
| `README.md` | +2 / -2 | 修 headless 示例（on_sentence 属性赋值）/云端 TTS 说明 |
| `docs/DANMAKU-BIT-LOGIN-2026-12-18.md` | +5 / -5 | 同步迁移后模块路径 |
| `docs/INDEX.md` | +2 / -0 | 登记新修复批 PR 报告 |
| `docs/PACK-PUBLISHING.md` | +3 / -3 | 文档同步 |
| `docs/SETTINGS-CHANGE-GATES.md` | +12 / -2 | 登记新增 UI 行（行数 38）/人设单源/账号/异步查询口径 |

### 未改动说明

- 未改动真实外部服务目录（`D:\GPT-SoVITS-v5`、`D:\douyinLive`）与用户数据；未做 git 提交/推送。
- 审查报告中低优先级 P2/P3 与未在本批授权文件内的事项（如 `pet/chat/settings_dialog.py` 经典设置页同型问题、清空记忆运行期实时同步）留待后续批次。
- 仓库中 `docs/CODE-REVIEW-PERFORMANCE-SECURITY-2026-12-18.md` 与 `.workbuddy/` 不是本批产生，保持原样。

## 三、实现要点

- **语音服务**：ASR 会话令牌在 `_open_asr` 分配、`_pump` 过滤；`_start_asr_connect` 在后台线程建连，泵只消费 `asr_ready`/回调队列；`_play_stop` 改为每代独立 Event 并 join 旧线程；零音频通过内部 completion 释放仲裁但不发 `sentence`、不写未播历史。
- **设置/启动**：有效后端统一由 `voice_factory.resolve_tts_backend` 决定；启动编排器 B站/抖音状态走后台 worker + queue；设置页账号查询同范式并缓存；B站换号通过 `begin_qr(reuse=False)` 跳过 bit 共享态复用。
- **安全**：`cli_install` checksum 候选不再含镜像；zip 成员逐段校验并 `commonpath` 复核；Agent 联动卸载路径禁止自动 `npm install -g pnpm`，全部后台化并串行。
- **窗口/气泡**：隐藏、菜单、提醒恢复统一走 `_hidden_paused`/`_context_menu_bubble_suppressed` 抑制与 `restore_after_suppression` 恢复；内部窗口旗标切换不触发 `hidden_signal`。

## 四、性能分析

**方法（可复现）**：微基准命令 `PYTHONPATH=仓库根 python .scratch/bench_fix.py`；测试命令见第六节。环境：Windows 11、Python 3.12.10、PySide6（旧仓 venv）、`QT_QPA_PLATFORM=offscreen`。样本量：微基准每项 5 轮取中位数（每轮 100,000 次或 2,000 次线程往返）。

| 指标 | 实测 | 归属（热路径 / 新增 / 既有） |
|---|---|---|
| 全量测试（4 个独立进程顺序分块） | 8010 passed / 82 skipped；4 块耗时 284.33s + 235.37s + 328.61s + 113.70s = 962.0s | 既有基线验证 |
| `_word_safe_cut` 小数保护 | 0.171 µs/call（5×100,000 次） | 热路径新增 O(1) 条件 |
| ASR 建连 worker 线程启动+结束 | 80.991 µs/call（5×2,000 次） | 新增：每句新说话起点一次，替代 GUI 线程 700ms–10s 同步等待 |
| `PreRollRing.append` | 0.094 µs/call（5×200,000 次） | 既有热路径不变 |
| 麦克风回调锁获取+释放 | 0.081 µs/次（5×200,000 次） | 新增：每 100ms 一帧一次 |
| `service._pump` 说话起点 | 聚焦回归 `test_speech_start_connect_is_async_and_feeds_cached_frames_in_order` 通过；泵线程不再阻塞等待 ASR 握手 | 热路径最坏阻塞 10s → 线程调度级 |
| 设置页/启动编排状态查询 | `test_account_status_query_runs_off_gui_thread_and_uses_cache` / `test_danmaku_bili_status_query_runs_in_background` 通过 | 新增后台线程+queue 缓存；查询触发从每次下拉变为平台切换/登录/安装事件 |
| 指令通道 `claim/consume` | 无变更/无领取时 0 次写盘（`test_claim_and_consume_do_not_rewrite_when_nothing_changes`） | 减少 watcher 事件与原子替换写盘 |
| 停服/重建资源收口 | `test_same_instance_stop_start_joins_play_thread_and_reopens_history`、`test_history_writer_close_joins_writer_thread` 通过 | 消除每次重建泄漏 1 个 HistoryWriter 线程/旧播放线程复活 |

**结论**：① 稳态开销：新增的锁/分支合计 <0.3µs/次（相对 100ms 音频帧与网络延迟可忽略），未扩大任何既有缓存，service 仅增固定数量的状态字段；② 新增路径成本与频率：ASR 建连新增短生命周期线程 ~81µs 启动成本/句（触发频率=每次新说话起点），替代 0.7–10s GUI 阻塞；设置页后台查询在平台切换/登录/安装完成触发并带缓存；overlay 指令无变更 0 写盘；③ 系统调用/网络/磁盘/线程：未新增网络请求；`cli_install` 校验和候选去掉镜像（更少网络请求）；ASR 建连由同步改短线程；HistoryWriter 停止时关闭减少常驻线程；④ 内存/缓存：未新增缓存或持久化数据，新增状态字段数量固定。

## 五、实机运行记录

**本机真实环境**（Windows 11，Python 3.12.10，仓库根 `D:\Users\21903\Documents\realtime-voice-chat`，旧仓 venv 解释器，Qt offscreen，APPDATA 隔离到 `.scratch/`）实际执行：

- 静态检查：`python -m ruff check pet tests scripts tools packaging realtime_voice_chat` → `All checks passed!`；`python -m py_compile` 全部修改 `.py` → `COMPILE_OK`（仅原有 `tests/test_screen_capture_hdr_capture.py:772` 的 `SyntaxWarning`）。
- 聚焦回归（修改后首轮）：
  - 核心语音/音频/上下文/服务/弹幕首批 `pytest -q` → **293 passed in 21.31s**（mic 新用例的 sentinel 断言修正后单文件复跑 **260 passed, 1 skipped in 96.73s**）
  - 设置/启动/配置/角色包 `pytest -q` → **494 passed, 1 failed**（角色包夹具仍用已不被信任的上游 `MerZlin` URL；同步本仓 URL 与 `packs-index.json` 后 `test_pack_download.py` 通过）
  - chat/气泡/窗口 `pytest -q` → **352 passed, 1 skipped**（4 个断言/假对象兼容问题修正后定向复跑 69 passed）
  - overlay/slot/edge/HDR/tts_doubao/proactive/harness/agent_link/settings/chime 等 `pytest -q` → **841 passed, 2 skipped**（persona 字段与桥接脱敏冲突按既定文档契约恢复 `errorMessage` 截断例外后复跑通过）
  - 集成复测 `tests/test_windows_node_env.py ...` 等失败文件 → **142 passed, 66 skipped in 29.49s**
- 全量验证：
  - 单进程全量 `pytest -q` 跑到 **84%** 时触发项目文档已记录的 Qt 析构堆腐蚀 `0xc0000374`（teardown 栈：`tests/conftest.py:361 _close_qt_top_level_widgets`），未得到最终汇总；随后按纪律改为 **4 个独立进程按测试文件顺序分块**（避免单进程 Qt 累积）：
    - chunk0：2018 passed, 65 skipped, 284.33s（EXIT:0）
    - chunk1：1654 passed, 9 skipped, 235.37s（EXIT:0）
    - chunk2：2338 passed, 6 skipped, 328.61s（EXIT:0）
    - chunk3：2000 passed, 2 skipped, 113.70s（EXIT:0）
    - 合计 **8010 passed / 82 skipped / 0 failed**
  - JS 桥接：`node --test tests/test_bridge_*.js` → 8/8 文件 PASS
  - 报告/架构/依赖/核心复测：`pytest -q tests/test_pr_report_discipline.py tests/test_architecture.py tests/test_runtime_dependencies.py tests/test_voice_chat_service.py` → **288 passed in 10.83s**
- 全量首跑暴露并在本批修掉的集成问题（真实输出证据）：mic stop 队列 sentinel 断言、packs 旧仓 URL 被 trusted-origin 拒绝、chat typewriter 用例跨子场景共享目录、window `_present_context_menu` 假对象缺少方法、persona 契约与桥接脱敏冲突、harness 单飞测试旧语义、settings_search 新 LLM 行 hint 命中「密钥」别名、settings_about 旧主页断言、`_pnpm_command` 对测试 monkeypatch lambda 的关键字兼容、缺失 `.github/` 与 `android/` 目录导致 66 条孤儿测试改为显式 skip。
- 边界/失败路径实机观察：`test_all_silence_stream_never_shows_bubble` 验证零音频回合收尾但不显示气泡；`test_barge_disabled_masks_endpoint_during_playback` 验证关闭打断不再自激；`test_stop_self_launched_harness_single_flight_waiter_waits_and_gets_result` 验证并发收口等待共享结果；`test_danmaku_config_change_rebuilds_running_service` 参数化验证签名新增键触发重建。
- 无法自动验证（留待用户实测）：真实麦克风 waveIn 采集与回声环境 barge-in、真实 GPT-SoVITS/豆包 TTS 音质与端到端延迟、真实桌面气泡/提醒交互与 B站/抖音真房弹幕；按项目「实测先行」纪律未把它们表述为已验收。

## 六、测试与验证

| 门 | 命令 | 结果 |
|---|---|---|
| 静态检查 | `python -m ruff check pet tests scripts tools packaging realtime_voice_chat` | All checks passed! |
| 语法编译 | `python -m py_compile $(git diff --name-only -- '*.py')` | COMPILE_OK |
| 全量 Python（4 分块顺序） | 4 个独立 pytest 进程，按测试文件顺序分块 | 8010 passed / 82 skipped / 0 failed；chunk EXIT:0，合计 962.0s |
| 聚焦复核 | `pytest -q tests/test_pr_report_discipline.py tests/test_architecture.py tests/test_runtime_dependencies.py tests/test_voice_chat_service.py` | 288 passed in 10.83s |
| JS 桥接 | `node --test tests/test_bridge_*.js` | 8/8 PASS |
| 时序族满载 ×3 | 未在本次执行（留待发版批次按纪律空载复跑） | 待后续 |
| 架构红线 | `tests/test_architecture.py` | 通过（包含在 288 passed） |

## 七、已知限制与后续

- 本批是代码与自动化门禁修复，真实麦克风/扬声器/桌面交互的最终用户实测仍需按项目纪律由用户本人确认（`HANDOFF-PROMPT.md` §五）。
- 部分 P2/P3 审查项未纳入本批（见 `.scratch/swarm-p2.txt` / `swarm-test-p2.txt`），后续按批次处理。
- 角色包 URL 已指向新仓，但新仓 Release 资产尚未上传（发版待办），上传前线上下载不可用属发布准备项。

## 八、风险与回滚

- 未新增持久化 config 键；新增 2 个 UI 行（LLM 密钥行写 keyring `voice_chat/llm_key`，弹幕朗读行写既有 `voice_chat_danmaku_speak`），语音域行数 36→38（测试已同步）。
- 回滚：按文件回退本批修改即可；LLM 密钥写入 keyring 的条目需用户在设置页清除或手动删除。


---

## 第二轮：第二批集群修复（2026-12-18）

> 本批在第一轮提交 `cf77b1f` 之后追加：9 个并行工作包（WP13–WP21），覆盖剩余高优先级 P2/P3 与未修项。

### 第二轮修改文件说明

#### 实现

| 文件 | 增删 | 改动意图 |
|---|---|---|
| `pet/animation_thumbnail.py` | +2 / -1 | 在途解码等待超时 |
| `pet/app.py` | +141 / -24 | overlay 设置气泡抑制、切角色失败回滚解绑、自启同步系统态、Dock overlay 显示/退出、清空上下文运行期同步；撤回 --slot/offset 变更保持既有契约 |
| `pet/catalog.py` | +34 / -17 | Infinity/1e999 防溢出、manifest 候选续试、XDG 空值回退、iterdir 容错 |
| `pet/character_pack.py` | +32 / -34 | core_gaps 复用 admissible（含画布）；set_active 写失败返回 False |
| `pet/chat/memory_extract.py` | +91 / -26 | 移除 4000 字符硬截断；截断 JSON 抢救操作；finish_reason 截断检测 |
| `pet/chat/memory_recall.py` | +6 / -4 | 缺时间戳中性衰减；缺 id 命中键统一 |
| `pet/chat/models.py` | +30 / -3 | _safe_int/_safe_float 防 Overflow/Infinity；SecretStore.clear |
| `pet/chat/providers.py` | +71 / -15 | SSE 混合换行解析；同源重定向处理器防 Authorization 泄露；错误元组返回 |
| `pet/chat/service.py` | +20 / -5 | 多模态/图片消息记忆提炼取当前轮用户文本 |
| `pet/chat/session_store.py` | +102 / -29 | close_root/close_all 排空后再摘 writer、并发 close_root 串行、flush 失败粘滞、reset 跳过在途关闭 |
| `pet/chat/settings_dialog.py` | +187 / -84 | 删除 Provider 清 keyring/ID 不复用、测试连接异常兜底、保存失败不关闭、脏写合并 |
| `pet/config.py` | +144 / -20 | reload 保留 web_search key 并归一化/损坏备份去重/布尔统一清洗 |
| `pet/frame_cache.py` | +39 / -29 | ByteBudgetLru 复合操作加锁线程安全 |
| `pet/frameseq_clip.py` | +24 / -11 | 非对象 meta 容错/失败构造不残留；坏帧同步兜底推进 |
| `pet/hotkey_spec.py` | +5 / -4 | num+ 混合大小写归一 |
| `pet/hotkeys.py` | +11 / -1 | 重复绑定预检明确原因 |
| `pet/modern_settings_dialog.py` | +28 / -9 | QuickLaunchEditor 已删保护、proactive 页门控/坏值清洗、白名单通配符转义 |
| `pet/overlay_shell.py` | +95 / -17 | 点击台词/识屏走提醒门禁；hidden 不吞提醒；子宠承载恢复；跨窗 bounds 先更新；菜单回调等 destroyed |
| `pet/pack_download.py` | +21 / -7 | 416 重建/超声明字节换源/损坏 journal/非对象 character.json 容错 |
| `pet/platform_mac.py` | +3 / -3 | platformName 检查移入 try |
| `pet/platform_win.py` | +17 / -2 | GetMonitorInfoW/HWND API 签名 |
| `pet/screen_capture/actions.py` | +47 / -8 | 翻译/问答能力每次现算并在执行入口校验 enabled/active_config |
| `pet/screen_capture/ask_dialog.py` | +15 / -3 | 新会话清输入/滚到底并防删除后定时器异常 |
| `pet/screen_capture/controller.py` | +53 / -4 | 缓存 screen 随拓扑失效；teardown 异常兜底回 IDLE |
| `pet/screen_capture/overlay.py` | +26 / -6 | 动作条能力可动态刷新 |
| `pet/screen_capture/result_panel.py` | +13 / -7 | 同原文重翻保持语言选择；空正文隐藏复制按钮 |
| `pet/screen_capture/vision_bridge.py` | +9 / -1 | resolve_chat_context 显式拒绝关闭/未配置服务 |
| `pet/settings_close_flow.py` | +1 / -1 | 去除用户文案 Markdown 星号 |
| `pet/settings_features.py` | +24 / -6 | 未知版本不降级保存；批量按钮同步语音域 toggle |
| `pet/settings_hotkeys.py` | +68 / -3 | 未激活模块热键行隐藏/不写回；重复绑定预检提示 |
| `pet/settings_menu_layout_editor.py` | +50 / -9 | 损坏布局清洗、删除子菜单保留子项、空别名不二次嵌套、空 action 列表语义 |
| `pet/settings_pet_controls.py` | +34 / -21 | 模板导入全局/Agent 层正确合并；menu_radius 保留配置值；proactive 门控 |
| `pet/settings_reset_defaults.py` | +33 / -10 | 重置收尾异常隔离保关闭/防旧值回写；确认框释放 |
| `pet/settings_slot_config.py` | +65 / -11 | 越界 slot 身份安全拒绝；不可信快照缓存；本地键回落一致；getattr 递归保护 |
| `pet/speech_bubble.py` | +72 / -10 | 图片解码缓存、交互回调异常兜底、reflow 保留剩余寿命、穿透派生统一 |
| `pet/updater.py` | +4 / -3 | 可信 GitHub 路径前缀精确校验；HTTPException 换镜像 |
| `pet/vision.py` | +13 / -3 | GetTickCount64/回绕处理；Any 导入 |
| `pet/voice/chime_service.py` | +172 / -36 | 停用取消排队/在飞报时、播放器半初始化自愈、缓存上限运行期生效、speak 不弹气泡、锁屏懒读、stop→start 复位 |
| `pet/voice/self_talk.py` | +15 / -5 | _has_audio 校验完整 RIFF/WAVE；DSH_PET_TTS_URL 覆盖优先经典缓存 |
| `pet/voice_chat/settings_page.py` | +22 / -3 | 清空上下文跨进程标记 + 本进程直清 |
| `pet/voice_chime.py` | +36 / -4 | 字符串 false 归一；语言按实际后端 voice 推导 |
| `pet/win_job.py` | +27 / -18 | SetInformationJobObject 失败关句柄；_api 初始化加锁 |
| `pet/window.py` | +14 / -4 | 普通/sticky 气泡遵循提醒门禁，交互气泡不被覆盖 |
| `pet/window_alerts.py` | +78 / -3 | priority1 sticky 回队；同 ID 优先级门禁；台词让路；legacy 限时剩余 TTL |
| `realtime_voice_chat/arbiter.py` | +7 / -6 | 去重表 _prune_seen 改增量清理，保留 120s 窗口 |
| `realtime_voice_chat/danmaku_source.py` | +222 / -72 | 每代独立 stop Event/代次隔离，B站 op=8 鉴权 code 校验与旧线程隔离 |
| `realtime_voice_chat/tts.py` | +32 / -1 | 本地 loopback TTS 用 ProxyHandler({}) 绕过系统代理；is_loopback_url 精确 IP 校验 |

#### 测试（新增/更新回归）

| 文件 | 增删 |
|---|---|
| `tests/test_alert_queue.py` | +94 / -0 |
| `tests/test_animation_thumbnail_cache.py` | +21 / -0 |
| `tests/test_api_provider_list.py` | +189 / -0 |
| `tests/test_catalog_pack_order.py` | +68 / -0 |
| `tests/test_character_pack.py` | +46 / -0 |
| `tests/test_chat_memory_extract.py` | +35 / -0 |
| `tests/test_chat_service.py` | +46 / -0 |
| `tests/test_chat_subsystem.py` | +61 / -0 |
| `tests/test_chat_thinking_web_search.py` | +96 / -1 |
| `tests/test_config_key_migration.py` | +35 / -0 |
| `tests/test_config_reload_null.py` | +35 / -0 |
| `tests/test_config_schema.py` | +75 / -0 |
| `tests/test_feature_modules_gating.py` | +17 / -0 |
| `tests/test_ffmpeg_job_object.py` | +65 / -0 |
| `tests/test_frameseq_clip.py` | +63 / -0 |
| `tests/test_hotkeys.py` | +29 / -0 |
| `tests/test_memory_recall.py` | +44 / -0 |
| `tests/test_menu_tree_release.py` | +3 / -1 |
| `tests/test_meta_cache_budget.py` | +32 / -0 |
| `tests/test_overlay_chat_proactive.py` | +70 / -0 |
| `tests/test_overlay_shell.py` | +102 / -0 |
| `tests/test_pack_download.py` | +104 / -0 |
| `tests/test_platform_mac_shadow.py` | +13 / -0 |
| `tests/test_platform_non_rude.py` | +57 / -0 |
| `tests/test_screen_capture_actions.py` | +130 / -0 |
| `tests/test_screen_capture_ask_dialog.py` | +62 / -0 |
| `tests/test_screen_capture_controller.py` | +81 / -0 |
| `tests/test_screen_capture_overlay.py` | +18 / -0 |
| `tests/test_screen_capture_result_panel.py` | +45 / -0 |
| `tests/test_self_talk_voice_precache.py` | +32 / -0 |
| `tests/test_session_store_async.py` | +186 / -6 |
| `tests/test_settings_features.py` | +52 / -0 |
| `tests/test_settings_reset_defaults.py` | +56 / -0 |
| `tests/test_settings_slot_config_route.py` | +99 / -0 |
| `tests/test_settings_stale_form_exit.py` | +6 / -0 |
| `tests/test_speech_bubble.py` | +106 / -0 |
| `tests/test_updater.py` | +50 / -0 |
| `tests/test_vision.py` | +38 / -0 |
| `tests/test_voice_chat_arbiter.py` | +25 / -0 |
| `tests/test_voice_chat_danmaku.py` | +186 / -0 |
| `tests/test_voice_chat_danmaku_flow.py` | +15 / -0 |
| `tests/test_voice_chat_settings_page.py` | +62 / -0 |
| `tests/test_voice_chat_tts.py` | +80 / -6 |
| `tests/test_voice_chime.py` | +37 / -0 |
| `tests/test_voice_chime_service.py` | +310 / -1 |
| `tests/test_window_pause.py` | +47 / -0 |
| `tests/test_settings_hotkeys.py` | +107 / -0 |
| `tests/test_settings_menu_layout_editor.py` | +164 / -0 |
| `tests/test_settings_pet_controls.py` | +236 / -0 |
| `tests/test_voice_app_misc.py` | +242 / -0 |

### 第二轮性能分析

**方法**：Windows 11 / Python 3.12.10 / 旧仓 venv / Qt offscreen；全量 4 分块顺序执行（每块独立进程）。

| 指标 | 实测 | 说明 |
|---|---|---|
| 全量测试（4 分块） | 2078+1673+2375+2043 = **8169 passed / 82 skipped / 0 failed**；耗时 379.36s + 271.74s + 566.18s + 153.38s = 1370.66s | 无新增失败；新增 159 条回归用例 |
| 静态检查 / 编译 | ruff All checks passed；py_compile COMPILE_OK | 修改的 92 个 Python 文件 |
| 去重清理 | `_prune_seen` 由每条弹幕 O(n) 全表扫描改为按插入顺序增量清理（过期项均摊 O(1)） | 热门直播间弹幕稳态开销不再随 _seen 增长 |
| 弹幕线程/服务收口 | stop→start 竞态测试全部通过；close_all/close_root 排空后摘 writer | 不新增网络/磁盘调用；减少重启后旧线程残留 |
| GUI 线程查询 | screen capture 能力/聊天下拉、设置页账号查询改为现算/后台缓存 | 无新增线程常驻；设置/打开覆盖层不再同步外发 |
| 缓存/内存 | 弹幕图片 pixmap 实例级缓存上限 8；frame_cache 加锁行为不变；无新增持久数据 | 缓存有界 |

### 第二轮实机运行记录

- 全量首跑（4 分块）发现并修复：speech_bubble reflow 重启隐藏计时（4 例）、overlay 菜单 deferred 回调等待语义与时序测试（1 例）、settings_features 推荐套件不含语音域的新测试预期、经典 settings_dialog result 属性遮蔽测试、ask_dialog 删除后 QTimer 与滚动布局、session_store reset 与在途永久关闭并发死锁、TTS loopback 精确 host/opener 断言、voice_app_misc 回滚磁盘断言及故意保留的 --slot/offset 契约（已撤回 WP21 的破坏性行为变更）。
- 定向复测：`pytest -q` 修复后失败文件 **57 passed in 6.28s**；气泡/窗口/overlay 受影响族 **164 passed in 8.97s**；重跑 chunk0 `2078 passed, 67 skipped, 379.36s`、chunk1 `1673 passed, 10 skipped, 271.74s`、chunk2 `2375 passed, 3 skipped, 566.18s`、chunk3 `2043 passed, 2 skipped, 153.38s`，全部 EXIT:0。
- 证据定位：`.scratch/chunk2-*.log`、`.scratch/chunk2-fix-*.log`、`.scratch/batch2-focused.log`；未实机验证项仍为真实麦克风/扬声器/桌面交互与真房弹幕（待用户实测验收）。

### 第二轮未完成 / 后续

- 仍保留审查 P2/P3 清单中未纳入本批的低优先级项（`.scratch/swarm-p2.txt` / `swarm-test-p2.txt`）；`pet/chat/memory.py` 需同步使用 `_entry_key` 缺 id 回退键（跨包记录）；`pet/hotkeys.py` 系统级重复注册失败原因仍由设置页预检兜底。

## 第三轮：第三批集群清理（WP22–WP30）

### 第三轮修改文件说明

- **WP22 Agent 事件协议与模型访问**：`pet/agent_event_protocol.py`（顶层与嵌套 `data` 合并）、`pet/agent_event_normalizer.py`（工具结果失败判定统一、根级 failure/message、缺失审批不默认 approved）、`pet/model_access_tracker.py`（`_streaks` 有界 OrderedDict、rate_limit 正则、session 清理）、`pet/agent_link/dsh_state.py`（锁存期 turn/end、user/message 不误判开始、恢复边沿 source）。
- **WP23 聊天语音/搜索/记忆/设置**：`pet/chat_reply_voice.py`（pump 重排/日志、feed 不叠定时器、`_hard_split` 上限、英文句点断句、通道连续拒绝 3 次后丢弃防无限重试）、`pet/chat/web_search.py`、`pet/chat/ai_settings_page.py`、`pet/chat/crop_dialog.py`、`pet/chat/memory.py`。
- **WP24 精灵/动画/覆盖层**：`pet/sprite_behavior.py`（预测产物朝向闸门）、`pet/sprite_slingshot.py`（多窗 owner 路由/当次坐标）、`pet/sprite_sound.py`、`pet/sprite_throw_egg.py`（逐 sprite 有效边界）、`pet/overlay_window.py`（脏区/逐屏 DPI/异常隔离）、`pet/pet_sprite.py`（GIF 暂停/帧脏/旋转 finally/挤压初始化顺序/paint_bounds）。
- **WP25 设置控件/音效/杂项**：`pet/settings_widgets.py`、`pet/click_sound.py`、`pet/config_write_lock.py`、`pet/context_menus/icons.py`、`pet/slot_manager.py`、`pet/file_interpret/*`、`pet/weather/*`、`pet/update_settings.py`。
- **WP26 WebM/帧序列/素材库**：`pet/webm_clip.py`、`pet/frameseq_provision.py`、`pet/library.py`（首帧副本、meta 锁缓存、取消/超时/回收有界）。
- **WP27 多窗/Overlay/窗口/通知**：`pet/multi_window_shared.py`、`pet/window_screen.py`、`pet/overlay_settings_command.py`、`pet/node_runtime.py`、`pet/window.py`、`pet/desktop_notify.py`（全屏 watcher 竞态、overlay 转发回退、隐藏/重试/切换收口）。
- **WP28 截屏/主动识屏/安静/清理**：`pet/screen_capture/actions.py`、`translate.py`、`result_panel.py`、`pet/proactive/__init__.py`、`pet/proactive_limiter.py`、`pet/quiet_mode.py`、`pet/predictive_prewarm.py`、`pet/runtime_cleanup.py`。
- **WP29 设置指南/主题/节日/抽签/功能激活**：`pet/settings_page_guide.py`、`pet/settings_theme_qss.py`、`pet/festival/*`、`pet/divination/*`、`pet/feature_activation.py`。
- **WP30 假通过测试治理**：`tests/test_agent_link.py`、`test_bundle_encoding_check.py`、`test_chat_attachments.py`、`test_edge_reachability.py`、`test_proactive.py`、`test_overlay_spawn.py`、`test_overlay_tray_routing.py`、`test_sprite_menu_facade.py`。
- 新增 `tests/test_settings_widgets.py`；同步更新 56 个既有测试文件；本批共 107 个文件变更（+7277/-1299）。

### 第三轮性能分析

**方法**：Windows 11 / Python 3.12.10 / 旧仓 venv / Qt offscreen；全量 4 分块顺序执行（每块独立进程，APPDATA 隔离）。

| 指标 | 实测 | 说明 |
|---|---|---|
| 全量测试（4 分块首跑） | 2163+1697+2405+2096 = **8361 passed / 83 skipped**；10 例失败已定位修复 | 耗时 369.26s + 292.95s + 433.27s + 177.99s = 1273.47s |
| 失败簇复测 | `tests/test_sprite_visibility.py`、`test_session_lock_suspend.py`、`test_idle_low_fps.py`、`test_background_service_gates.py`、`test_chat_reply_voice.py` = **113 passed / 1 skipped** | EXIT:0 |
| 静态检查/编译 | ruff All checks passed；py_compile COMPILE_OK | 修改的 Python 文件 |
| 稳态开销 | `ChatReplyReader` 通道持续拒绝改为 3 次后丢弃，消除 250ms 日志/重试风暴；`OverlayWindow._sync_sprite_screen_watch` 仅在 sprite/屏变化时接线；`PetSprite.paint_bounds` 常规路径保持无额外分支成本 | 无新增常驻线程/网络/磁盘调用 |
| 内存/缓存 | `model_access_tracker._streaks` 有界 256；meta 缓存加锁；spawn/reader 池有界清理；无新增持久数据 | 缓存有界 |

### 第三轮实机运行记录

- 全量首跑发现并修复：
  - `test_background_service_gates`：`SharedFullscreenWatcher.stop()` 现正确清空 `_thread`，测试改为先保存线程引用再 join。
  - `test_idle_low_fps`：`_switch` 新增停止旧 movie 时判断 `_running`，避免与 `_on_anim_ended` 重复 stop。
  - `test_session_lock_suspend` / `test_sprite_visibility`（6 例）：`OverlayShell._screen_of_sprite` 对无 `body_rect` 的替身回退 `rect()`，修复 `_sync_sprite_screen_watch` 触发的 AttributeError。
  - 其余集成修复：QSS 焦点规则多行化与测试声明解析；`config_write_lock` 深层嵌套测试深度；`settings_page_guide` `_height_for` 真实实例化；`sprite_behavior` 预测待机测试补第二个待机避免撞名；`sprite_slingshot` 使用真实 `anchor_cursor`；`sprite_throw_egg` 修复 `body_rect` 二次加 `pos`；`webm_first_frame_lock` 非别名断言比较原始像素值；`frameseq_provision` 不再改全局 `QTimer` 类，避免 GC/monkeypatch 撤销期原生崩溃；`runtime_cleanup` 测试改用模块级 os 代理不改全局 `os.name`。
- 证据定位：`.scratch/chunk3-{0,1,2,3}.log`、`.scratch/b3-fix*.log`；未实机验证项仍为真实麦克风/扬声器/桌面交互与真房弹幕（待用户实测验收）。
