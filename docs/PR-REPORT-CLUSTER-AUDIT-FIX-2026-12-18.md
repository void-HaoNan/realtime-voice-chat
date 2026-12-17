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
