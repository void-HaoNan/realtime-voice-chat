# 设置变更准入与准出标准

本文件是 Settings System 的变更门禁。适用于新增、移动、重命名、删除或改变任何持久设置，以及修改设置页布局、保存语义、平台可见性和依赖关系。

## 准入：什么时候值得进入设置页

候选项必须同时满足：

1. **它是偏好**：表达用户希望应用以后持续采用的行为，而不是一次性命令、当前状态或诊断信息。
2. **低频且跨任务**：用户无需在主要交互过程中频繁切换；高频命令应留在右键菜单或任务现场。
3. **有可靠默认值**：未配置时产品仍能安全、可预测地工作；默认值适合多数用户。
4. **归属唯一**：能归入一个稳定 `domain_id/group_id`；其他入口只提供搜索别名或深链，不复制开关。
5. **值得让用户决策**：产品无法可靠自动推断，操作系统也没有更合适的全局控制。
6. **契约完整**：已定义支持能力、平台差异、依赖项、保存时机、迁移和恢复策略。

以下内容默认不准入：

- “播放一次”“立即隐藏”“检查更新”等命令；
- 可由应用稳定推断的实现参数；
- 仅用于暴露内部调试状态的开关；
- 操作系统已经统一管理的 DPI、系统字体或全局辅助功能；
- 没有稳定默认值、迁移方式或失败恢复路径的实验参数。

确需暴露的专家参数进入一层 `advanced` 披露，并提供风险/效果说明。实验功能必须有明确生命周期、默认关闭、兼容策略和移除条件。

## 准入记录

每个设置在注册表中至少声明：

```text
setting_id
domain_id / group_id
title / description / search_aliases
default
capability_requirement / platform_availability
disclosure_level             # primary | advanced
dependency
preview_target
commit_policy                # immediate | on_finish | confirm
migration
recovery
```

新增一级能力域还需证明：它代表长期独立用户目标，预计包含至少两个稳定设置组，且放入现有域会显著降低可发现性。平台名称、代码模块和短期功能品牌不能单独构成能力域。

## 准出：修改设置页何时可交付

### 1. 契约

- 归属、文案、默认值、依赖、能力条件、披露层级和保存语义均已评审。
- 配置向前/向后迁移可解释；旧 key、旧入口和搜索别名有明确去向。
- 失败时有默认值、回滚或安全入口，不会让用户无法重新打开设置或退出应用。

### 2. TDD

- 每个行为切片先出现能因缺少该行为而失败的 focused test，再以最小实现转绿。
- 纯规则从公开领域 seam 测试；Qt 行为从设置窗口或实际菜单 seam 测试，不断言私有调用顺序。
- 至少覆盖默认值、持久化 round trip、迁移、依赖、平台 capability matrix、搜索/深链、保存策略和恢复路径。
- 相关测试与全量 `python -m pytest -q` 通过；`git diff --check` 通过。

### 3. 布局与可访问性

- `compact / standard / wide` 内容宽度下无裁切、遮挡、不可达控件或错误滚动。
- 系统字体、放大字体、中英文长文案和 High DPI 下布局按字体度量增高或换行。
- Tab 顺序、键盘操作、可见焦点、accessible name/description 和焦点恢复可用。
- 明暗主题的文字、边界、禁用态、hover/pressed/focus 状态可辨认。
- 动效有明确用途、可中断并尊重系统 reduced-motion 能力；设置表单不使用破坏阅读顺序的瀑布流。

### 4. 跨平台

- macOS、Windows、Linux 共享 setting ID、默认值、依赖和保存语义。
- 永久不支持的能力不创建控件；暂不可用的能力保留并解释原因。
- capability fake 覆盖三端组合；至少在当前可用平台完成真实 GUI 验收。
- 交付说明区分“真实平台已验证”和“模型/CI 已覆盖”，不推断未执行的平台结果。

### 5. 视觉与文档

- 受影响页面和菜单有代表性截图：默认、长文本、窄宽度、平台条件和错误/禁用态。
- 实时预览与最终呈现使用同一模型，不维护演示专用副本。
- 改变 Shared UX Contract、Settings System 或 Menu Action Model 时更新 `CONTEXT.md`；只有长期且非显然的工程约束才进入 agent 文档。

满足以上全部适用条目才可交付；不适用项需在变更记录中说明原因。

## 变更记录

### 2026-12-18（第八笔）— 集群审计修复批：设置页补 LLM 密钥 / 弹幕朗读行 + 账号与启动语义修正

| 项 | 本笔口径 |
|---|---|
| 新增 UI 行（2） | `voice_chat_llm_api_key`（UI-only 行键，非 config 键；密钥只写 keyring `voice_chat/llm_key`，与 `pet/voice_factory.py` 消费同一 ref，保存后清空输入框、不回显）；`voice_chat_danmaku_speak`（配置键 `voice_chat_danmaku_speak`，默认 `True`，原键 S2 消费，本次补设置页读写与显隐）。语音对话域激活态行数 36 → **38** |
| 人设单真源 | 语音域与 AI 页共享 `chat.default_system_prompt`：语音域仅在 `persona_edit` 实际改动时写回；AI 页 `save()` 仅在 prompt 脏标记时覆盖，避免旧快照回杀人设 |
| 账号语义 | 桌宠 B站已登录判定以钥匙串 `voice_chat/danmaku_cookie` 为准（bit status 只用于展示 uid/uname）；退出只清桌宠侧并立即回到未登录；更换账号走 `begin_qr(reuse=False)`，不再复用 bit 共享登录态写回旧 cookie；`begin_qr` 增加并发/取消竞态修复 |
| 状态查询 | 设置页账号/服务状态查询改后台线程 + queue + QTimer 轮询缓存，不在 GUI 线程同步跑 `bit auth status` / douyinLive `/health`；启动编排器同改为后台查询并保持 `poll()` 可驱动 |
| 测试/门禁 | `tests/test_feature_modules_gating.py` 行数 38 与 persona/provider 回归；`tests/test_voice_chat_settings_page.py` / `test_voice_chat_danmaku_login.py` / `test_voice_chat_oneclick.py` 同步异步查询与换号语义 |

### 2026-12-18（第七笔）— 启动服务编排器 + 右下角逐项进度弹窗（+2 键）

主代理裁定：启动时逐项检查语音对话依赖（模块开关 / 密钥 / TTS / 弹幕 / 显卡），
全就绪自动收起右下角持久通知，缺服务/失败保留汇总并给「去设置」出路；弹幕朗读开关
预留给 S2 消费。

| 项 | 本笔口径 |
|---|---|
| 新增配置键（2） | `voice_chat_startup_dialog_seen`（默认 `False`，`_bool_or_default`；启动进度弹窗首启标记，全就绪后由编排器写 `True`，有 fail/warn 不写） / `voice_chat_danmaku_speak`（默认 `True`，`_bool_or_default`；弹幕回复是否语音朗读，S2 消费） |
| 作用域 / 归属 | 进程级全局键，归「语音对话」独立域（`voice_chat`）；`pet/config.py` 默认值 / reload 白名单 / `set()` 归一触发集合 / `_normalize_pet_settings` 四处同步；`pet/features.py` 的 `voice_chat.config_keys` 登记两键；`tests/test_config_schema.py` 两份快照与 `VOICE_CHAT_KEYS` 同步 |
| default / 迁移 | 新键：老配置缺省 → 取默认（未见标记、弹幕朗读开）；显式 `null` 不采纳（不在 `_NULL_ACCEPTING_KEYS`）；脏字符串布尔按字面语义归一。回滚：从默认值/白名单摘除后磁盘值作为表外键丢弃 |
| capability / 平台 | 三端同建、无新 `sys.platform` 分支；编排器只读现有 status API（`GptSovitsServiceManager.status` / `DouyinLiveServiceManager.status` / `danmaku_login.status` 或 `DanmakuLoginManager.status` / `hw_cache_ready`），不启动不杀外部进程 |
| 新模块 API | `pet/startup_orchestrator.py`：`StartupOrchestrator(config, *, tts_manager=None, douyinlive_manager=None, voice_service=None, notify=None, open_settings=None, scheduler=None, dismiss=None, danmaku_manager=None, poll_interval_ms=500, timeout_ms=25000, clock=None, secrets=None)`；固定五步 `STEP_IDS=("voice","keys","tts","danmaku","gpu")`，每步 `{id,label,state,detail,action}`；`start()/poll()/snapshot()/stop()/should_show()/needs_attention()/summary_text()/open_settings()/on_click()/dismiss()`。进度经 `notify(label,state,detail)`；全终态且无 fail/warn → 置 seen + `dismiss`；有 fail/warn → 保留、`action="settings"`、文案「缺少 X：去设置安装/配置」；scheduler 500ms 轮询到全终态或超时（默认 25s，本地 TTS ~18s） |
| 通知组件扩展 | `pet/desktop_notify.py`：`DesktopNotification(..., persistent=False, progress="")`；`persistent=True` 不启自动关闭定时器；新增 `set_progress()/set_message()/set_title()/progress_text()/is_persistent()/dismiss()`；保持右下角堆叠、不抢焦点、点击 action 后关闭 |
| 文档 / 测试 | 新增 `tests/test_startup_orchestrator.py`（步骤状态机/全 ok dismiss + 首启标记/本地 TTS pending→running/超时/缺密钥缺服务提示/fail 保留 + action/弹幕三门/显卡在飞/通知持久与进度）；`tests/test_config_schema.py` 快照与 2 键往返同步；`tests/test_feature_modules_gating.py` 归属守卫通过；ruff 全绿 |

### 2026-12-18（第六笔）— 语音设置页平台分离重构：房间号按平台分键（+2 键，旧键迁移）

用户指令（UX overhaul / 小白友好）：直播弹幕区按平台驱动分离（启用开关 + 平台选择，
选平台后才展开该平台内容），删手动 cookie 行，账号区加状态徽章与更换/退出确认，
一键安装区带进度与四段文案，房间号按平台分键，共用「弹幕回复节奏」小节，文案去黑话。

| 项 | 本笔口径 |
|---|---|
| 新增配置键（2） | `voice_chat_danmaku_bili_room_id`（默认 `""`，`_clean_voice_chat_text` ≤64）/ `voice_chat_danmaku_douyin_live_id`（默认 `""`，同上）：B站/抖音直播间号按平台分存；`voice_chat_danmaku_room_id` **保留**为「当前平台房间号」兼容镜像（`voice_factory.py` / `app.py` 仍读旧键），写回时随当前平台同步 |
| 作用域 / 归属 | 进程级全局键，归「语音对话」域（`voice_chat`）直播弹幕组；`config.py` 默认值 / reload 白名单 / `set()` 归一触发集合 / `_normalize_pet_settings` 四处同步；`pet/features.py` 的 `voice_chat.config_keys` 登记两键；`tests/test_config_schema.py` 两份快照与 `VOICE_CHAT_KEYS` 同步 |
| 迁移 | 读到旧 `voice_chat_danmaku_room_id` 非空而平台键为空：当前平台 `douyin` 填 `voice_chat_danmaku_douyin_live_id`，其余（`bili`/`off`，旧键语义原本是 B站房间号）填 `voice_chat_danmaku_bili_room_id`；已有平台键优先（渠道新键不被旧值覆盖）。旧键镜像 = 当前平台房间号 |
| 设置页行 | 「直播弹幕」段：`voice_chat_danmaku_enabled` + `voice_chat_danmaku_platform`（选项「关闭 / B站 / 抖音」，去掉「douyinLive 外部服务」术语）；平台 `off` 收敛为「选择一个平台开始」；单平台一个账号区 `voice_chat_danmaku_login`（状态徽章 未安装/已安装未登录/服务未运行/登录中/已就绪 + 元信息 + 扫码登录/更换账号/退出登录按钮矩阵，更换与退出均 QMessageBox 确认）；一键安装区 `voice_chat_danmaku_install`（UI-only，进度条 + 四段文案，安装中禁按钮）；房间号按平台两行 `..._bili_room_id` / `..._douyin_live_id` 按平台显隐；共用节奏小节「弹幕回复节奏（两平台共用）」含「攒弹幕时长」「回复冷却」（毫秒后缀）；**删除**手动 cookie 行 `voice_chat_danmaku_cookie` 与恒显双一键按钮行 `voice_chat_danmaku_oneclick`；路径覆盖两行（`voice_chat_danmaku_cli_path` / `_douyinlive_dir`）与无消费方的权重两行收进「高级」折叠组。行数仍 36（删 2 增 3 → 36，`test_feature_modules_gating` 同步确认） |
| 后端接口 | 只消费 U1 冻结契约：`cli_install.install_bit/install_douyinlive(progress=cb)`、`danmaku_login.status()/logout()/account_info()`、`douyinlive_service.status()/logout()`；设置页经模块级接缝调用，缺失/异常降级且不向界面漏原始异常 |
| 文案 / 状态区 | 去黑话：业务文案不露配置键/「提取台」/原始异常；B站退出确认明确「只清桌宠这边，不影响其他工具」；ASR 识别语言删「自动识别中英夹杂」误导句；清空对话记忆加确认；GPT-SoVITS 状态条随后端实时显隐切换，缺目录文案改「还没填 GPT-SoVITS 安装目录」 |
| 测试 | `test_voice_chat_settings_page` / `test_voice_chat_oneclick` / `test_config_schema` / `test_settings_copy_lint` / `test_voice_chat_service_status` / `test_feature_modules_gating` 同步并新增平台分离、账号徽章/按钮矩阵、确认、安装态（mock U1 接缝）、一键配置不吞编辑、房间号分键迁移用例 |

### 2026-12-18（第五笔）— 审计修复波口径更正：主音量 PCM 级 + 更新源本仓 + 相关性/出声仲裁（无新增/删除配置键）

> 本笔不新增配置键（`voice_chat_hw_*` 4 个缓存键见第四笔），只更正既有键的作用面口径与运行期消费语义；
> 证据见 [`PR-REPORT-VOICE-V1.0.2-COMPLETION-2026-12-18.md`](history/PR-REPORT-VOICE-V1.0.2-COMPLETION-2026-12-18.md) §二 G / §四 / §五。

| 项 | 本笔口径 |
|---|---|
| `pet_volume` 作用面更正 | **PCM 级缩放，不改系统音量**（推翻 2026-12-17 第四笔的「winmm 设备级」口径）：`pet/voice_chat/player.py` 的 `StreamPlayer.set_volume` 在 write 时按因子 `scale_pcm16`（100% 跳过、0% 不写但保留句柄）；`pet/click_sound.py` 的 `_master_volume` 在各播放原语入口相乘（与 `click_sound_volume` 通道缩放串联 = 主×通道，无双重衰减）；`pet/app.py._apply_pet_volume` 启动/菜单点击/外部配置变更时下发到语音对话与点击/碰撞音。**仍未覆盖**：报时/朗读通道（`pet/voice/chime_service.py` 无 live 音量 setter），代码注释与设置行说明如实留缝 |
| `voice_chat_hw_*` 缓存键消费 | 四键归属/默认/归一仍按第四笔；`factory.py` 首次构建后台探测只写一次，`resolve_tts_backend` 在缓存推荐本地且已配参考音频时切本地；设置页只读推荐行（UI-only `voice_chat_hw_recommend`）展示 |
| 相关性筛选（无新键） | `pet/voice_chat/relevance.py` 规则打分接入 `InputArbiter`（`set_relevance(rule_scorer, 0.3)`）；默认阈值 0.3、**不新增配置键**；`gift/guard/superchat` 1.0 直通，`enter/follow/share` 只计数不入仲裁；`SEND_GIFT_V2`/`GUARD_BUY` pb 解昵称与礼物文案，坏包降级类型事件 |
| 出声仲裁 C2/C3/C4 | `ChatService.broadcast_finished`（默认 True 保持既有行为；语音对话专用实例设 False 防双声）；语音对话气泡未上屏每回合至多一次系统通知；`chime_service` 在语音对话播放/speaking 时经既有 `yield_slot` 钩子让位（预合成不在此列，未覆盖通道如实写明） |
| 更新源 | `pet/updater.py` 的 `REPO` 改 `void-HaoNan/realtime-voice-chat`，全源 404 返回「无可用更新」；`update.json` 重置为 1.0.2 空资产清单（非设置键，无设置页入口变更） |
| 测试 | 新增 `test_voice_chat_relevance.py` 14 例 + `test_audio_arbitration.py` 15 例 + `test_voice_chat_hwprobe_wiring.py` 17 例 + `test_updater.py` 3 例；全量/ruff 待收口门禁（门禁攒批制） |

### 2026-12-18（第四笔）— hwprobe 接线 + 本地 ASR 如实收口 + 后端键消费（4 个缓存键 + 1 个 UI-only 推荐行）

审计阻塞项 5/6 收口：GPU 探测从"只有模块没有调用点"变为 factory 首次构建后台探测并缓存；
本地 ASR 占位不再误导；云 TTS 语言与权重行文案如实消费/留缝。

| 项 | 本刀口径 |
|---|---|
| 新增配置键（4） | `voice_chat_hw_gpu_name`（默认 `""`，`_clean_voice_chat_text` ≤200，非字符串回 `""`）/ `voice_chat_hw_vram_mb`（默认 `-1` = 尚未探测；整数夹到 `[-1, 1048576]`，探测过但无卡写 `0`）/ `voice_chat_hw_local_recommended`（默认 `False`，`_bool_or_default`）/ `voice_chat_hw_nvidia50`（默认 `False`，`_bool_or_default`） |
| 作用域 / 归属 | 进程级全局键（主 `config.json`），归「语音对话」独立域（`voice_chat`）；保存写回 `voice_chat_*` 配置键 28 → **32**。四处同步：`_initial_data` / `reload` 白名单 / `set()` 归一集合 / `_normalize_pet_settings`；`pet/features.py` 的 `voice_chat.config_keys` 同步登记；`tests/test_config_schema.py` 两份快照与 `VOICE_CHAT_KEYS` 同步 |
| HTTP 探针边界 | 仅 `pet/voice_factory.py`：`start_hw_probe_background` 首次构建起 daemon 线程 → `probe_gpu()`（nvidia-smi 优先、WMI 退路）→ `config.set` 四键 + `save()` 一次；`hw_cache_ready`（`vram_mb >= 0` 或 `gpu_name` 非空）命中即跳过；有探测在飞时不重复起线程；探测异常只记日志不写缓存、不改后端 |
| 默认后端切换 | `resolve_tts_backend`：用户显式 `gpt_sovits` 走本地；配置值等于出厂默认 `doubao_cloud` 且缓存 `local_recommended=True` 时——已配 `voice_chat_tts_ref_audio` → 本次构建用 `gpt_sovits`；未配参考音频 → 仍用豆包云并在日志提示补参考音频；探测失败/无卡/缓存 `False` 保持豆包云 |
| 本地 ASR 如实收口 | 设置页 `ASR_BACKENDS` 的 `qwen3` / `whisper` 文案改为「…（本地）（待接入，暂走豆包云）」，弹窗项用 `ModernSelect.setItemDisabled` 置灰不可点（已有旧值仍原样回读/写回）；识别引擎与识别服务地址 hint 写明待接入；`factory` 仅在 `voice_chat_asr_backend == doubao_cloud` 或实际走云 TTS 时要求豆包密钥，本地 ASR 选项不再强制要云密钥（为将来本地引擎留出口）；`voice_chat_asr_url` / `voice_chat_asr_language` 在 factory 留注释说明暂不消费 |
| 云 TTS 语言消费 | `DoubaoCloudTts(..., language=...)` 新增参数（默认 `"auto"` 兼容直构），请求体 `language_code` 用 `plan.get("language_code", self._language)`；factory 构造云 TTS 时传 `voice_chat_tts_language`（缺省回 `zh`） |
| 权重路径键口径 | `voice_chat_tts_model_gpt` / `_tts_model_sovits` 仍不在 `tts.py` 消费（GPT-SoVITS 权重由服务端配置）；设置页两行 hint 改为「权重由 GPT-SoVITS 服务端配置，此处仅记录。」如实不伪造消费；文案 lint 白名单补 `voice_chat_tts_model_sovits` 的 `GPT`（产品名） |
| 设置页推荐行（1 行） | 激活态顶部新增 UI-only 行键 `voice_chat_hw_recommend`（**不是 config 键**）：`QLabel` 读缓存显示——推荐时「检测到 <显卡> <显存>GB，推荐本地 GPT-SoVITS v5（50 系请用 nvidia50 版安装包）」；缓存为已探测但非推荐时「未检测到满足条件的 NVIDIA 显卡（≥6GB），默认使用豆包云」；无缓存时「显卡探测中/未探测（首次启用语音对话后自动探测）」。按钮「安装指引」调 `os.startfile` 打开仓库根 `GPT-SOVITS-安装指引.md`（`install_guide_path`/`open_install_guide` 接缝） |
| 行数 / 快照 | 「语音对话」域激活态行数 34 → **35**（`tests/test_feature_modules_gating.py` 同步）；`tests/test_config_schema.py` 的 `RELOAD_WHITELIST_SNAPSHOT` / `DEFAULTS_SNAPSHOT` 与 `VOICE_CHAT_KEYS` 同步四键 |
| 测试 / 探针 | 新增 `tests/test_voice_chat_hwprobe_wiring.py` **17 passed**（先红 16 failed / 1 passed → 绿，覆盖缓存写入/只写一次/缓存跳过/默认后端切换 ref 有无两态/探测失败与空结果保持云/ASR 选项置灰标注/云语言消费/权重 hint/推荐文案与安装指引按钮/本地 ASR 不收豆包 key/config 四键归一与往返）；聚焦族（config_schema / gating / settings_page / factory / tts / hwprobe / copy_lint / default_marks）**228 passed**；ruff 全绿；全量未跑（合并批口径） |

### 2026-12-18（第三笔）— 抖音平台经 douyinLive 外部服务接入 + `voice_chat_danmaku_douyinlive_dir` 1 键 + 1 行

用户拍板：抖音弹幕使用本机 douyinLive 外部服务（默认 `127.0.0.1:1088`）。

| 项 | 本刀口径 |
|---|---|
| 新增配置键（1） | `voice_chat_danmaku_douyinlive_dir`（默认 `""`；`_clean_voice_chat_text` 去首尾空白、≤500，非字符串回 `""`）；douyinLive 可执行文件目录覆盖，空 = 按 `D:\douyinLive\douyinLive.exe` → 系统命令目录自动查找 |
| 作用域 / 归属 | 进程级全局键（主 `config.json`），归「语音对话」独立域（`voice_chat`）的「直播弹幕」段；保存写回 `voice_chat_*` 配置键 27 → **28** |
| 设置页行（1） | 弹幕平台下拉 `douyin` 文案改为「抖音（douyinLive 外部服务）」，移除「未接入」；新增 `voice_chat_danmaku_douyinlive_dir` 行（QLineEdit，仅 `platform == "douyin"` 显示，B站/关闭收起但值照旧写回）；平台行 hint 写明经本机 douyinLive 服务接入、随桌宠启停、外部已运行则复用 |
| 行数 / 快照 | 「语音对话」域激活态行数 32 → **33**（`tests/test_feature_modules_gating.py` 同步）；`tests/test_config_schema.py` 的 `RELOAD_WHITELIST_SNAPSHOT` / `DEFAULTS_SNAPSHOT` 与 `VOICE_CHAT_KEYS` 同步新增该键；`pet/features.py` 的 `voice_chat.config_keys` 登记；`pet/config.py` 默认值/白名单/归一化/set 归一共四处同步 |
| 运行期接入 | `realtime_voice_chat/danmaku_source.py` 新增 `DouyinAdapter`（同 `DanmakuSource` 门面：`start(cfg)/stop/on_event`；WS 连 `ws://127.0.0.1:1088/ws/<live_id>`；`WebcastChatMessage`→chat(3) / `WebcastGiftMessage`→gift(4) / `WebcastMemberMessage`→enter / `WebcastSocialMessage`→follow / `WebcastLikeMessage`→like(1)；`type=system,event=live_status` 只记日志+`on_status` 回调不投仲裁；30s 文本 `ping`；断线退避 3s×1.5 上限 60s）；`create_danmaku_source` 按 platform 分发 |
| 服务管理器 | 新模块 `pet/voice_chat/douyinlive_service.py`（照 `tts_service` 范式）：`resolve_douyinlive_exe`（配置覆盖→默认目录→PATH）、`DouyinLiveServiceManager`（`ensure_running` 先探 `/health` 已在跑→`owned=False` 绝不杀；未跑 Popen `CREATE_NO_WINDOW`+cwd=exe 目录后轮询 `/health`；`stop_owned` 仅自启；状态文件 `voice-douyinlive-service.json` 原子写/保守重读） |
| 生命周期 | `factory.py`：`platform=douyin` 时构造 `DouyinAdapter` + `DouyinLiveServiceManager` 交给 `VoiceChatService`；语音对话 `start()` 先 `ensure_running`，`stop()` 停采集后 `stop_owned`（仅自启进程）；外部已在跑的 douyinLive 全程不接管不杀 |
| 测试 / 探针 | 新增 `tests/test_voice_chat_douyinlive.py` **25 passed**（先红 ImportError → 绿）；聚焦族（弹幕/工厂/设置页/配置快照/门控/文案 lint 等）**329 passed**；实机探针 `.scratch/stage56/douyinlive_probe.py` 连房间 `722967869145`（offline）1.0s 收到 `ROOM_OFFLINE`，`/health` 前后均 200（日志 `.scratch/stage56/douyinlive.log`）；真实弹幕消息验证留用户开播时；全量未跑（合并批口径） |

### 2026-12-18（第二笔）— 直播弹幕扫码登录（外部引用 bit CLI）+ `voice_chat_danmaku_cli_path` 1 键 + 2 行（含 1 个 UI-only 登录行）

用户需求：弹幕登录不手贴 Cookie，复用提取台（AIVideoStudio）的 B站扫码登录（外部 bit CLI，
不安装任何东西）。集成说明、共享/互踢边界与隐私口径见
[`DANMAKU-BIT-LOGIN-2026-12-18.md`](DANMAKU-BIT-LOGIN-2026-12-18.md)。

| 项 | 本刀口径 |
|---|---|
| 新增配置键（1） | `voice_chat_danmaku_cli_path`（默认 `""`；`_clean_voice_chat_text` 去首尾空白、≤500，非字符串回 `""`）；bit 可执行文件路径覆盖，空 = 按提取台同序自动查找（受控副本 → PATH → winget Links → ~/.cargo/bin） |
| 作用域 / 归属 | 进程级全局键（主 `config.json`），归「语音对话」独立域（`voice_chat`）的「直播弹幕」段；不新开域/组。保存写回 `voice_chat_*` 配置键 26 → **27** |
| 设置页行（2） | 「直播弹幕」段 cookie 行后新增：① `voice_chat_danmaku_login`（**UI-only 行键**，不是配置键）：`扫码登录` 按钮 + 状态 `QLabel`，点击弹模态二维码框（后台线程 begin_qr/2s 轮询、QPixmap 展示、180s 过期、取消终止子进程）；已登录复用提示「沿用提取台已登录账号」；成功把 5 键 Cookie 头写进钥匙串 `voice_chat/danmaku_cookie`；② `voice_chat_danmaku_cli_path`（配置键行，QLineEdit，仿 `voice_chat_tts_service_dir`）。两行随既有弹幕依赖显隐（`platform == off` 收起） |
| 行数 / 快照 | 「语音对话」域激活态行数 30 → **32**（`tests/test_feature_modules_gating.py` 同步）；`tests/test_config_schema.py` 的 `RELOAD_WHITELIST_SNAPSHOT` / `DEFAULTS_SNAPSHOT` 与 `VOICE_CHAT_KEYS` 同步新增该键；`pet/features.py` 的 `voice_chat.config_keys` 登记；`pet/config.py` 默认值/白名单/归一化/set 归一共四处同步 |
| 外部依赖边界 | 只读调用已存在的 bit（不随包、不安装、不更新）；**桌宠不做 logout**（会影响提取台）；桌宠侧登录锁 `%LOCALAPPDATA%\dsh-pet-standalone\bit-login.lock`（O_CREAT\|O_EXCL）；`bit auth status --json` 只读，已登录不 spawn 第二个 login |
| 隐私差异 | 桌宠读 `%APPDATA%\bit\cookies.json` 的 5 键（sessdata/bili_jct/dede_user_id/buvid3/buvid4）键入钥匙串、不落盘不写日志；与提取台「不会读取该文件」声明不同，已在集成文档 §4 写明 |
| cookie 生效 | `danmaku_source.py`：cookie 非空时 HTTP 头带 Cookie、WS 握手带头、op=7 鉴权包补 `uid`（DedeUserID 解析）与 `buvid3`；匿名行为逐位不变 |
| 测试 | 新增 `tests/test_voice_chat_danmaku_login.py` **28 passed**（先红 21 failed/1 passed/5 errors → 首轮 3 failed → 绿）；配置快照先红 2 failed → 绿；聚焦族 208 passed + 另 74 passed；全量未跑（合并批口径） |

### 2026-12-18（第一笔）— 直播弹幕设置行（6 行，含 1 个 UI-only cookie 行）+ 改配 live 生效

> **口径注（2026-12-18 第五笔核对）**：本笔中抖音选项「未接入」「选了也不会连接」的口径，**已被 2026-12-18 第三笔取代**（抖音平台已接入 `douyinLive` 外部服务，设置项转可用并新增 `voice_chat_danmaku_douyinlive_dir` 覆盖键）；现状以第三笔为准，本笔其余内容（B站 6 行 / live 生效 / UI-only cookie 行 / 行数与快照同步）仍有效。

本刀**不新增配置键**：`voice_chat_danmaku_*` 5 键已在前述 2026-12-17 准入记录登记。
本刀只补设置页行与运行期生效缝。

| 项 | 本刀口径 |
|---|---|
| 归属 | 「语音对话」独立域（`voice_chat`）激活态新增 `SettingsSection("直播弹幕")`，排在「设备」段后 |
| 行 / 键（6 行） | `voice_chat_danmaku_enabled`（ToggleSwitch）、`voice_chat_danmaku_platform`（ModernSelect：off=关闭 / bili=B站 / douyin=抖音（未接入））、`voice_chat_danmaku_room_id`（QLineEdit）、`voice_chat_danmaku_batch_window_ms` / `_cooldown_ms`（BrowserSpinBox，区间同 config 护栏 0–60000 / 0–600000 ms）、`voice_chat_danmaku_cookie`（**UI-only 行键**，密码框 + 清除按钮 + 状态提示，走 keyring `voice_chat/danmaku_cookie`，不进 config） |
| 依赖显隐 | `platform == "off"` 时房间号/窗口/冷却/cookie 四行收起；启用与平台两行常驻。抖音可选但文案写明「需签名引擎与登录 cookie，尚未接入，选了也不会连接」 |
| live 生效 | `AppShell._sync_voice_chat_service` 跟踪弹幕配置签名（enabled / platform / room_id / batch / cooldown / cookie 存在性）：服务在跑且签名变化 → stop 旧服务 + 重建新服务（弹幕改配低频，重建代价可接受）；服务未跑沿用原 `_voice_chat_wanted` 逻辑。`_apply_external_config_change` 已有挂点，无需新挂钩 |
| 行数 | 「语音对话」域行数 24 → **30**（`tests/test_feature_modules_gating.py` 与 `.scratch/stage56/probe_sidebar_domain.py` 同步），保存写回 `voice_chat_*` 配置键 21 → **26** |
| 测试 | 设置页新增 5 例（默认构造、往返、显隐、cookie 只进钥匙串、cookie 状态与清除）；新增 `tests/test_voice_chat_danmaku_live.py`（8 例：未变不重建、5 个配置键 + cookie 存在性变化各自触发 stop+重建、关闭停服清签名）。先红 **11 failed / 92 passed** → 绿；聚焦族（gating / menu_layout / copy_lint / config_schema / voice_chat_*）**511 passed**；探针 `PROBE OK`；ruff 全绿。全量未跑（合并批口径） |

### 2026-12-17（第四笔）— 桌宠主音量 `pet_volume`（右键「音量」子菜单 + 「语音对话」域基础设置行）

> **口径注（2026-12-18 第五笔核对）**：本笔中「作用面 winmm 设备级，不做 PCM 缩放」的口径，**已被 2026-12-18 第五笔取代**——`pet_volume` 现为 **PCM 级**（`scale_pcm16` / 播放因子，不改系统音量；覆盖语音对话播放器与点击/碰撞音；报时/朗读通道仍如实未覆盖）；其余契约（键/默认值/归属/菜单五档/设置页行/保存语义）仍有效。

用户指令（2026-12-17）：桌宠要有一个**主音量**，右键菜单给快捷入口。本刀新增 **1 个
持久设置键**，不改任何既有键的默认值、归属与保存语义；各通道自己的音量键
（`click_sound_volume` / `collision_sound_volume` / `voice_chime_volume`）照旧独立生效。

| 项 | 本刀口径 |
|---|---|
| setting_id / 行键 | `pet_volume`（行键与配置键同名；`pet/config.py::Config._initial_data`） |
| domain_id / group_id | 「语音对话」域（`voice_chat`）激活态卡的第一组「基础设置」，排在「回复气泡」之后。**不新开域**：它是全宠通用的出声偏好，与语音对话同属一条音频链路 |
| 作用域 | **进程级全局键**（主 `config.json`），不进 `PER_SLOT_SETTING_KEYS`——输出设备只有一台，每宠各存一份就是双真值；子宠页保存由设置进程的既有配置路由直写主配置 |
| title / description / search_aliases | 「桌宠音量」/「点击与碰撞音、语音对话共用的总音量；报时与朗读仍由「语音」页单独控制。」建议别名：音量 / 主音量 / 静音 / 声音大小 |
| default | `100`（满音量）。升级用户行为与改动前逐位相同：设备级音量此前从未被本程序写过，默认仍是满音量 |
| 取值 / 归一化 | 整数夹到 `[0, 100]`（`_float_or_default` 再取整）；`Config()` 构造、`set()`、`reload` 白名单三处同规。0 = 静音，100 = 满音量 |
| 作用面（**winmm 设备级，不做 PCM 缩放**） | `StreamPlayer.set_volume` → `WinmmApi.set_volume(handle, pack_volume(percent/100))`（open 后与改档时都下发，重开设备重应用）；`click_sound.set_audio_volume(master/100)` 同一条设备音量。**点击音只下发主音量本身**：`click_sound_volume` 已在每次播放时按 PCM 缩放生效，再乘一次是双重衰减；且两路流开在同一台默认设备上（设备音量只有一个值），必须下发同一个数 |
| 未覆盖（如实留缝） | 报时/朗读通道（`pet/voice/chime_service.py`）**没有 live 音量 setter**——音量来自 `voice_chime_volume`，只在每段播放前 `QAudioOutput.setVolume` 时读取；主音量暂不作用于它，`AppShell._apply_pet_volume` 的注释写明这一条，不伪造「已覆盖」 |
| 右键菜单 | `modern-default-v1.json` 的 tools 段新增 `pet_volume` **submenu 节点**（紧随「免打扰」，图标 `speed`）；五个叶子 `pet_volume_0/25/50/75/100` 在 `context_menus/registry.py` 注册（勾选态在建造时读 `pet_volume`，点击回 `pet.on_set_pet_volume`）。宿主没有该回调时整条子菜单被布局解析丢掉（空子菜单丢弃口径）。五个动作进 `CORE_MENU_ACTION_IDS`：模块停用时音量入口照常要给 |
| 门面 / 宿主 | `SpriteMenuFacade.on_set_pet_volume` → `AppShell.set_pet_volume`；legacy 窗由 `_wire_window` 注入 `win.on_set_pet_volume` |
| 生效时机 / commit_policy | `immediate`：菜单点击写配置 + `save()` + 当场下发；设置页随设置窗关闭的既有 `_write_config` 写回，`_apply_external_config_change`（独立设置进程 / watcher 路径）里补一次 `_apply_pet_volume()` 使它在**不开设置窗进程隔离**时也立即生效 |
| capability / 平台可用性 | 三端同建、无新 `sys.platform` 分支。真实能力取决于 winmm（Windows）：非 Windows 上 `click_sound.set_audio_volume` 走既有 QAudioOutput 路径，`StreamPlayer` 本就依赖 winmm（不可用时不构造语音对话服务）。第一次启动且就是满音量时**不下发**（省掉一次开池）；从低档回 100% 必须显式写回 |
| dependency | 点击/碰撞音都关着时不下发设备音量（与 `_build_window` 的预热门同口径：没声音就不开池） |
| preview_target | 无演示专用副本；菜单勾选态与设置行都读同一个 `pet_volume` |
| migration | **新键**：老配置缺省 → 取默认 100（升级无感）。`Config.reload` 白名单与 `set()` 归一集合同步登记；`tests/test_config_schema.py` 的 `RELOAD_WHITELIST_SNAPSHOT`（实测 173 → **174**）与 `DEFAULTS_SNAPSHOT` 钉住。显式 `null` 不采纳（不在 `_NULL_ACCEPTING_KEYS`）。回滚：从 `_initial_data` 与白名单摘掉该键后，磁盘上的值作为表外键在下次保存时被丢弃 |
| recovery | 无需专门恢复路径：脏值在 `Config()` 构造时夹回 `[0, 100]`；下发失败只记日志（声音照出、音量不跟随），不改其它键、不阻断启动 |
| 设置页行 | `pet/voice_chat/settings_page.py` 基础设置加「桌宠音量」`BrowserSpinBox`（0–100，后缀 `%`）；「语音对话」域激活态行数 23 → **24**（`tests/test_feature_modules_gating.py` 与 `.scratch/stage56/probe_sidebar_domain.py` 同步） |

默认值理由（准入第 3 条「有可靠默认值」）：**100 = 满音量**与改动前的可听行为逐位
相同（设备音量此前从未被写过），升级用户不会「突然变小」；静音是用户显式动作，不做
默认。文案里「报时与朗读仍由「语音」页单独控制」是**当前真实能力边界**：报时通道没有
live setter，主音量不覆盖它——写在行说明里，比让用户以为已经变小了更诚实。

准出对应：

1. **契约**：键、默认值、归属、作用域、保存语义、平台可用性、未覆盖通道逐条见上表；
   新键无旧键/旧入口迁移；失败面只有写盘失败与 winmm 不可用（后者只影响语音对话服务
   能否构造，与主音量无关）。
2. **TDD**：新增 `tests/test_pet_volume.py`（27 例：配置默认/脏值夹取/set 归一/落盘往返/
   reload 采纳、`StreamPlayer` 未 open 只记值与 open 后下发与重开重应用、服务透传与无
   setter 容错、菜单五档勾选态与点击写回与回调缺失时整条子菜单消失、默认布局节点位置、
   门面路由、`AppShell.set_pet_volume` 落盘 + 实时下发 + 从低档回满 + 音效全关不下发 +
   无 setter 容错、设置页行 apply/refresh）**先红 26 failed → 绿 27 passed**；配置侧由
   `tests/test_config_schema.py` 的两份快照钉住（**47 passed**）；菜单树/搜索跳域三例随
   新节点同步（`tests/test_menu_layout.py` **76 passed**）；文案 lint 与默认值标记
   **19 passed**；`tests/test_feature_modules_gating.py` **73 passed**；菜单 parity
   **52 passed**。全量套件未跑（按合并批门禁口径留给批收口）。
3. **布局与可访问性**：设置行复用既有 `SettingRow` + `BrowserSpinBox`，无新增控件类型/
   QSS；菜单子菜单复用既有 submenu 节点与可勾选 `QAction`；「语音对话」域行数断言同步。
4. **跨平台**：产品代码无新平台分支；真实 GUI 验收仅本机 Windows（offscreen 构造），
   macOS / Linux 未跑（不推断）。**真实声卡上的音量变化未做主观听感验收**，只有协议级
   断言（fake WinmmApi 记录的 packed 值）。
5. **视觉与文档**：本记录即变更记录；代码注释写明设备级口径与未覆盖通道。

### 2026-12-17（第三笔）— 本地 TTS 服务生命周期：登记 2 个全局键（蓝图 §3.85）

用户指令：本地 GPT-SoVITS 应当**随桌宠启停**，状态一眼可见。本刀只做 **config 侧
登记**（默认值、reload 白名单、`set()` 归一集合、`_normalize_pet_settings`、测试
快照）：`pet/voice_chat/tts_service.py` 的 `GptSovitsServiceManager`、AppShell 的
启停分支与「语音对话」域顶部状态行由并行工单落地，设置页两行随该工单装配。键表
定稿见 `IMPLEMENTATION-BLUEPRINT.md` §3.85 末段。

| 项 | 本刀口径 |
|---|---|
| setting_id | `voice_chat_tts_autostart` / `voice_chat_tts_service_dir`（按蓝图 §3.85 原文命名） |
| domain_id / group_id | 既有「语音对话」一级域（`voice_chat`）的 `voice_chat` 组（2026-12-17 第二笔已独立成域）。不新开域、不新开组：这是既有「合成后端 = gpt_sovits」那一组的生命周期参数 |
| title / description / search_aliases | 行文案由设置页工单写（本刀不建控件）；建议别名：本地合成服务 / GPT-SoVITS / 服务目录 / 随桌宠启停 / TTS 服务。**别名与行文案不复制到 config 层** |
| default | `voice_chat_tts_autostart` = `True`（布尔，`_bool_or_default`）；`voice_chat_tts_service_dir` = `""`（`_clean_voice_chat_text`，≤500）。**目录空 = 完全不管理本地服务**：autostart 默认 True 也不会凭空起进程，升级用户行为与改动前逐位相同 |
| capability_requirement / platform_availability | 三端同建、无新 `sys.platform` 分支（发现与启停的真实实现挂在 `tts_service.py`，Windows 上是 `runtime\python.exe` + `CREATE_NO_WINDOW`）。能力取决于：`voice_chat_enabled` 开、后端 `gpt_sovits`、目录真有 `api_v2.py`；端口上已有服务（用户自启）时只读不接管 |
| disclosure_level | 均 `advanced`：`autostart` 是本地进程的生命周期策略、`service_dir` 是实现路径（蓝图 §0 的「专家参数」口径）；两行都在 advanced 披露里给风险说明 |
| dependency | 三层门控：`feature_activation` 的 `voice_chat` 模块 → `voice_chat_enabled` 总开关 → `voice_chat_tts_backend == gpt_sovits`。`voice_chat_tts_autostart` 只在 `voice_chat_tts_service_dir` 非空时才有意义（空目录 = 不管理）；云后端不启停任何本地进程。服务地址仍取既有 `voice_chat_tts_url`，本刀不新增 URL 键 |
| preview_target | 无（本刀无 UI，不维护演示专用副本）；状态行预览随设置页工单落地 |
| commit_policy | `immediate`——随设置窗关闭的既有 `_write_config` 写回，不新增写盘路径。生效时机由消费方决定：manager 懒构建时读 config（蓝图 §3.85），本刀不承诺运行期热切换 |
| migration | **新键**：老配置缺省 → 取默认（`service_dir` 空 ⇒ 不动任何本地进程，升级即无感）。`Config.reload` 白名单与 `set()` 归一集合同步登记；`tests/test_config_schema.py` 的 `RELOAD_WHITELIST_SNAPSHOT`（实测 194 → **196**）与 `DEFAULTS_SNAPSHOT` 钉住。显式 `null` **不采纳**（不在 `_NULL_ACCEPTING_KEYS`）：视为「磁盘没提供」保留内存现值。回滚方向：从 `_initial_data` 与白名单摘掉这两键后，磁盘上的值作为表外键在下次保存时被丢弃（与历次键退役同规） |
| recovery | 无需专门恢复路径：目录不存在/脚本缺失由消费方报 `failed` + 可见原因（不崩、不改其它键）；脏值在 `Config()` 构造时归一化（`'false'`→False、非字符串→`""`），不会阻断启动或独立设置页 |

键清单与默认值（`pet/config.py::Config._initial_data`；归一化见
`_normalize_pet_settings`）：

| 键 | 默认 | 取值 / 归一化 |
|---|---|---|
| `voice_chat_tts_autostart` | `True` | 布尔（`_bool_or_default`）；随桌宠启停 GPT-SoVITS，仅对「语音对话开 + `gpt_sovits` + 目录已配」生效 |
| `voice_chat_tts_service_dir` | `""` | GPT-SoVITS 整合包目录（如 `D:\GPT-SoVITS-v5`）；`_clean_voice_chat_text`（去首尾空白，≤500）；空/非字符串回 `""` = 不管理本地服务 |

默认值理由（准入第 3 条「有可靠默认值」）：

- **`autostart` 默认 True**：这是**重启级别**的开关，语义是「桌宠起来时我把服务也带起来」
  ——用户已明确要求随桌宠启停；默认关等于让用户每次手动开服务，属于把产品该做的事
  丢回给用户。
- **`service_dir` 默认空**：安全的闸不是 autostart，而是目录。空的目录表示「用户没告诉
  我装在哪」，此时**绝不猜路径、绝不扫盘、绝不起进程**——所以 True 的默认值不会给
  升级用户带来任何新进程、新端口、新磁盘访问。本机实际路径（`D:\GPT-SoVITS-v5`）写进
  用户 config，**不写死在代码里**。
- **为什么不复用 `tts_url` 推断目录**：URL 只有 host:port，反推不出整合包根目录；猜错
  目录的代价是启动一个假的 python 进程。宁可空着。

准出对应（本刀只适用与 config 登记相关的条目）：

1. **契约**：键、默认值、归属、依赖、平台可见性、披露层级、保存语义逐条见上表；
   新键无旧键/旧入口迁移问题；失败面只有写盘失败（走既有设置窗关闭闸门）与服务
   不可用（只降级为「没有声音」，不改其它键）。
2. **TDD**：`tests/test_config_schema.py` 先红后绿——快照（白名单 194 → 196）与 6 条
   聚焦用例（默认值、脏值归一、合法值保留、`set()` 归一、落盘→重读往返）共
   **7 failed → 74 passed**；ruff 全绿。全量套件未跑（按合并批门禁口径留给批收口）。
3. **布局与可访问性**：本刀无 UI 改动（不新增/移动/删除任何控件或行）。
4. **跨平台**：产品代码无新平台分支（本刀只动 config 归一化）；真实 GUI 验收不适用。
5. **视觉与文档**：本记录即变更记录；蓝图 §3.85 已定稿键名与默认值，实现与文档同批落地。

### 2026-12-17（第二笔）— 「语音对话」迁出「语音」域，成为独立一级域（无新增键）

用户指令（本轮痛点）：**功能页开一次 + 语音域翻找一次太繁琐**，要一步直达；并指定
「新模块 = 独立侧栏域」为未来范式。定稿见 `IMPLEMENTATION-BLUEPRINT.md` §5.2（2026-12-17
改版）。本刀**不加键、不改默认值**：`voice_chat_*` 25 个键在前一条记录里已登记，装订与
保存语义一个不动——只换可见入口的位置与页形态。

| 项 | 本刀口径 |
|---|---|
| 域 | 新增一级域「语音对话」（`SETTINGS_DOMAIN_NAV` 紧随「语音」，图标 `chat`）。域页本体拆到 `pet/settings_voice_chat_domain.py`（对话框行数预算红线，只留接线） |
| 页面形态（激活） | 域页 = `VoiceChatSettingsPage` 的 20 行整组，压平成一张 `SettingsSection("语音对话", rows)` 卡（「语音报时」同款装配）；行搬家后页自己的依赖显隐（按行对象 `setVisible`）仍成立。「语音」域恢复报时/节日原貌 |
| 页面形态（未激活） | 域页**只有一行**「启用语音对话」开关 + 重启说明（`voice_chat_activate`）。不放半套设置：没激活的模块摆出看着能用、点下去全不生效的行才是误导 |
| 准入复核（≥2 组的机器门） | 激活后仍是一张卡（1 组），**按用户指令**明写进 `DOMAINS_WITH_ONE_GROUP`（理由与两个历史豁免不同：这是用户对范式的指定，不是"既成事实"）。依据记在 `tests/test_settings_sidebar_and_chrome.py` 那张表上方的注释里 |
| 保存 / 写回 | 激活态：`write_to_config` → `voice_chat_page.apply_to_config()`（19 个 `voice_chat_*` 键；云密钥只进钥匙串）。未激活态：**绝不写 `voice_chat_*` 键**；那一个开关与「功能」页卡片是**同一个开关**，共享功能页唯一的 pending 集（`FeaturesPage.set_pending_feature`），落盘仍由功能页统一写回——staged、未知 ID 保留、未改动不写，全部沿用既有语义。**为什么不自己 `config.set`**：功能页在 `_write_config` 末尾按它自己的 pending 整值提交，两个写者会互相覆盖（实测：本域写的 `voice_chat` 被抹掉） |
| 行键不是配置键 | `voice_chat_activate` 在 `Config._initial_data` 里不存在 → `settings_default_marks` 的「行键即顶层键」回落判它无默认值，整行不参与默认值标记/单项重置；保存链只走本域委托，不按行键泛写（「不写回」守卫覆盖） |
| 侧栏预算 | 能力域 11 → 12：`SIDEBAR_ROW_HEIGHT` 31 → **29**（实测 800×560 下 30 也差 1px、29 装得下，余量 8px）。间距 3 与行距 1 仍然不动；行高 pins（`test_settings_interaction_tabs` / `test_desktop_pet_features`）与域清单快照同步更新。**这是这一串预算的最后一格**：再加域该动默认窗口高度或侧栏结构，不该继续压行高 |
| 恢复 | 无需恢复路径：不删行、不改键；未激活态由功能页/本域开关任一入口都能打开（重启生效） |

准出对应：

1. **契约**：域归属、两态页形态、写回时机与「不写键」边界见上表；无键迁移。
2. **TDD**：`tests/test_feature_modules_gating.py` 新增 3 例（激活 20 行只在新域、「语音」
   域无语音对话段；未激活只有启用行且 0 键写回；拨开关只写 `feature_activation`、未知
   ID 保留）**先红 → 绿**；域清单/标题快照（`test_menu_layout` / `test_festival_settings_layout`
   / `test_desktop_pet_features` / `test_settings_interaction_tabs` / `test_settings_pet_tabs` /
   `test_settings_sidebar_and_chrome`）随新域同步；文案 lint 的域级白名单补「语音对话·API」。
3. **布局与可访问性**：默认窗口 12 域全部可见（`test_default_window_shows_every_domain_without_scrolling`
   原判据不变）；行高与域清单快照同步；域页只复用既有控件令牌，无新增 QSS。
4. **跨平台**：产品代码无新平台分支；真实 GUI 验收仅本机 Windows，macOS / Linux 未跑（不推断）。
5. **视觉与文档**：本记录即变更记录；蓝图 §5.2 已定稿两态页形态。

### 2026-12-17 — 实时语音对话 + 直播弹幕：登记 25 个全局键（蓝图 §5.1，config 侧准入）

本刀**新增 25 个持久设置键**（`voice_chat_*` 24 个 + `hotkey_voice_chat` 1 个），
不改任何既有键的默认值、归属与保存语义。**本记录只覆盖 config 侧登记**（默认值、
reload 白名单、`set()` 归一化、`_normalize_pet_settings`、测试快照）；设置页行、
`features.py` 模块卡片与 `hotkeys.py` 动作接线由并行的 WP6 工单负责，行键与搜索别名
随行登记（本刀不建任何控件）。键表定稿见 `IMPLEMENTATION-BLUEPRINT.md` §5.1。

先说明这批键的共同口径：**全部是进程级全局键**（主 `config.json`），不进
`PER_SLOT_SETTING_KEYS`——麦克风、播放设备、后端与端点参数只有一份，每宠各存一份
就是规范禁止的双真值；子宠页保存由设置进程的既有配置路由直写主配置（2026-10-09 口径），
因此不存在「改了等于没改」的行。

| 项 | 本刀口径 |
|---|---|
| setting_id | 见下方「键清单与默认值」表（25 个，全部按蓝图 §5.1 原文命名） |
| domain_id / group_id | 既有「语音」域（`voice`）：`voice_chat`（「语音对话」组）与 `voice_chat_danmaku`（「直播弹幕」组）。不新开一级域：侧栏没有余量，且两者都属于语音能力，凑不出第二个稳定组 |
| title / description / search_aliases | 组内行的标题/说明由 WP6 装配时写；建议搜索别名：语音对话 / 实时语音 / 麦克风 / 打断 / 转写 / ASR / 合成 / 朗读 / TTS / GPT-SoVITS / 豆包语音 / 弹幕 / 直播间 / 房间号。**别名与行文案不复制到 config 层**（说明只有设置页一份来源） |
| default | 逐键见表。总开关 `False`、弹幕 `False`+平台 `off`；后端默认 `doubao_cloud`（本机不保证装了本地服务）；语言 `zh`；端点 160/450/300 与 `pet/voice_chat/service.py` 构造默认一致；设备 `-1`=系统默认；热键 `""`=不绑；弹幕批处理 2000 / 冷却 3000 ms |
| capability_requirement / platform_availability | 三端同建、无新 `sys.platform` 分支（行的真实创建在 WP6）。实际能力取决于：系统音频设备可用；云后端需网络 + keyring 密钥（`voice_chat/doubao_key`）；本地 GPT-SoVITS 需用户另装服务在 `tts_url` 上跑。全局热键只有 Windows 能注册（既有 `hotkeys.is_supported()`），其它平台键照常可见可存但不注册 |
| disclosure_level | `primary`：`voice_chat_enabled` / `_interrupt_enabled` / `_bubble_enabled` / `_danmaku_enabled` / `_danmaku_platform` / `hotkey_voice_chat`（动作级偏好）；`advanced`：其余 19 个（后端选择、URL、模型/参考音频/参考文本、语言、音色、设备序号、端点参数、房间号、批处理窗口、冷却）——都是实现参数，收进 advanced 披露并给风险说明 |
| dependency | 三层门控的第一层是 `feature_activation` 的 `voice_chat` 模块（服务构造前早退）；功能内部：`voice_chat_enabled` 是总开关，弹幕键只在 `_danmaku_enabled` 且平台非 `off` 时生效；`tts_backend=gpt_sovits` 依赖 `tts_url` 上真有服务，`asr_backend=qwen3/whisper` 同理依赖 `asr_url`。云密钥与弹幕 cookie **不进 config**（keyring：`voice_chat/doubao_key`、`voice_chat/danmaku_cookie`） |
| preview_target | 无（本刀无 UI，也不维护演示专用副本）；预览随 WP6 的设置页落地 |
| commit_policy | `immediate`——随设置窗关闭的既有 `_write_config` 写回，不新增写盘路径。生效时机由消费方决定：服务 `apply_config()` 下一次启动/重连时读取；本刀不承诺运行期热切换 |
| migration | **新键**：老配置缺省 → 取默认（升级用户行为与改动前逐位相同）。`Config.reload` 白名单与 `set()` 归一化集合同步登记；`tests/test_config_schema.py` 的 `RELOAD_WHITELIST_SNAPSHOT`（实测 169 → 194；本文件
旧注释的 162 是更早口径，已按真实字面量校正）与 `DEFAULTS_SNAPSHOT` 钉住。显式 `null` **不采纳**（不在 `_NULL_ACCEPTING_KEYS`）：按既有口径视为「磁盘没提供」，保留内存现值；脏值在归一化阶段收敛回默认/护栏区间。回滚方向：从 `_initial_data` 与白名单摘掉这批键后，磁盘上的值作为表外键在下次保存时被丢弃（与历次键退役同规） |
| recovery | 无需专门恢复路径：失败面只有写盘失败（走既有设置窗关闭闸门）与后端不可用（只降级为「没有声音/没有转写」，不改其它键）；损坏值在 `Config()` 构造时被归一化，不会阻断启动或独立设置页 |

键清单与默认值（`pet/config.py::Config._initial_data`；归一化见
`_normalize_pet_settings`，脏值一律回落默认或夹进护栏区间）：

| 键 | 默认 | 取值 / 归一化 |
|---|---|---|
| `voice_chat_enabled` | `False` | 布尔（`_bool_or_default`）；总开关，默认关 = 未启用时行为与改动前一致 |
| `voice_chat_asr_backend` | `"doubao_cloud"` | `qwen3` / `whisper` / `doubao_cloud`，枚举外回默认 |
| `voice_chat_asr_url` | `""` | 本地 ASR 服务地址；空 = 后端自己的默认地址；非字符串回 `""` |
| `voice_chat_asr_language` | `"zh"` | 语言码（小写，≤16）；空/非字符串回 `zh` |
| `voice_chat_tts_backend` | `"doubao_cloud"` | `gpt_sovits` / `doubao_cloud` |
| `voice_chat_tts_url` | `"http://127.0.0.1:9880"` | GPT-SoVITS `api_v2.py` 默认端口（蓝图 §3.5）；文本 ≤300 |
| `voice_chat_tts_model_gpt` | `""` | GPT 权重路径；空 = 未配置；文本 ≤500 |
| `voice_chat_tts_model_sovits` | `""` | SoVITS 权重路径；空 = 未配置；文本 ≤500 |
| `voice_chat_tts_ref_audio` | `""` | 参考音频路径；空 = 未配置；文本 ≤500 |
| `voice_chat_tts_ref_text` | `""` | 参考文本；文本 ≤2000（参考句通常很短，不设更细的模板） |
| `voice_chat_tts_language` | `"zh"` | 语言码（小写，≤16）；空/非字符串回 `zh` |
| `voice_chat_tts_voice` | `""` | 豆包云音色 id；空 = 后端默认音色；文本 ≤120 |
| `voice_chat_input_device` | `-1` | `-1` = 系统默认；整数夹到 `[-1, 1024]`，脏值回 `-1` |
| `voice_chat_output_device` | `-1` | 同上 |
| `voice_chat_interrupt_enabled` | `True` | 布尔；用户开口打断播放（barge-in） |
| `voice_chat_bubble_enabled` | `True` | 布尔；回复同时上气泡 |
| `voice_chat_endpoint_short_ms` | `160` | 整数夹到 `[0, 10000]` ms；与 `service.py` 构造默认一致 |
| `voice_chat_endpoint_long_ms` | `450` | 整数夹到 `[0, 10000]` ms |
| `voice_chat_endpoint_rms` | `300` | 整数夹到 `[0, 32768]`（PCM16 能量阈） |
| `hotkey_voice_chat` | `""` | 全局热键（动作键 `voice_chat_toggle`）；`hotkey_spec.normalize()` 收成规范形式，无修饰键/不认识一律 `""` = 未绑定 |
| `voice_chat_danmaku_enabled` | `False` | 布尔；弹幕输入总开关 |
| `voice_chat_danmaku_platform` | `"off"` | `off` / `bili` / `douyin`，枚举外回 `off` |
| `voice_chat_danmaku_room_id` | `""` | 直播间号；文本 ≤64；cookie 不进 config（keyring `voice_chat/danmaku_cookie`） |
| `voice_chat_danmaku_batch_window_ms` | `2000` | 整数夹到 `[0, 60000]` ms；批处理聚合窗口（方向 §6 的批处理+去重） |
| `voice_chat_danmaku_cooldown_ms` | `3000` | 整数夹到 `[0, 600000]` ms；回复冷却（方向 §6 的限流） |

默认值理由（准入第 3 条「有可靠默认值」）：

- **总开关/弹幕关**：两者都是主动打扰型能力（会出声、会说话），与
  `voice_chime_enabled` / `todo_reminder_speak` 同口径——升级用户不勾就完全无感。
- **后端默认豆包云**：本地 GPT-SoVITS / Qwen3-ASR 是用户可选安装（蓝图 §0/§4.5 的
  显卡探测只用于「推荐」），拿本地当默认等于新装即无声；云后端在填好 keyring 密钥后
  即开即用。显卡充足时由探测结果推荐本地，用户可覆盖。
- **`tts_url` 给 `127.0.0.1:9880`**：那不是「连上了」的承诺，而是 GPT-SoVITS 整合包
  `api_v2.py` 的默认端口（蓝图 §3.5），用户另装后通常不用改。
- **端点 160/450/300**：与 `pet/voice_chat/service.py` 当前构造默认逐值一致，默认值
  不是第二份调优真值；改参数只走这三个键。
- **语言 `zh`**：用户已确认中文对话；ASR/TTS 语言是**参数**，换语言不改引擎。
- **设备 `-1`**：跟随系统默认，换耳机/换机器不用改配置；具体设备序号只在用户显式选中时写入。
- **热键空**：空 = 未注册任何系统级热键，与加这个功能之前的行为逐位相同。
- **弹幕 2000/3000**：方向 §6 只定稿「批处理+去重、相关性筛选+限流」，未给数值；
  2s 聚合窗口 + 3s 冷却是不刷屏的保守起点，作为**可调实现参数**登记，不是行为契约。

准出对应（本刀只适用与 config 登记相关的条目）：

1. **契约**：键、默认值、归属、依赖、平台可见性、披露层级、保存语义逐条见上表；
   新键无旧键/旧入口迁移问题；失败路径沿用既有设置窗保存闸门，后端不可用只降级出声。
2. **TDD**：`tests/test_config_schema.py` 先红后绿——快照与 5 条聚焦用例（默认值、
   脏值归一、合法值保留、`set()` 归一、落盘→重读往返）共 **7 failed → 73 passed**；
   `tests/test_config_reload_null.py` + `tests/test_settings_default_marks.py`
   相关族 **25 passed**；ruff 全绿。全量套件未跑（按合并批门禁口径留给批收口）。
3. **布局与可访问性**：本刀无 UI 改动（不新增/移动/删除任何控件或行）。
4. **跨平台**：产品代码无新平台分支；真实 GUI 验收不适用（无 UI）。
5. **视觉与文档**：本记录即变更记录；蓝图 §5.1 已定稿键表，实现与文档同批落地。



### 2026-10-21 — 新增一级域「功能」（功能模块启用/停用卡片，staged 语义）

本刀**新增 1 个一级能力域与 1 个持久设置的可见入口**（`feature_activation` 键与迁移
语义在期 1 地基里已就位：`pet/features.py` 清单、`pet/feature_activation.py` 快照/
待生效分层，本刀不改它们的 API）；不改任何既有键的默认值、归属与保存语义。
设计稿：`feature-modules` SPEC（§2 架构、§5.2 设置层、§9 已拍决策：侧栏新域
「功能」放「桌面组件」之后 + 「推荐套件」一键勾选）。

| 项 | 本刀口径 |
|---|---|
| 键 | `feature_activation`（`{"version":1,"enabled":[...]}`），**不是新键**：期 1 已进 `Config._initial_data`（默认 `None` = 未判定）、reload 白名单与 `_NULL_ACCEPTING_KEYS`。本刀只是给它第一个 UI 入口 |
| 归属 | 新增一级域「功能」（侧栏放「桌面组件」之后，图标 `template`）。**准入复核**：代表长期独立用户目标（模块级启用/停用，与任何单功能的参数调优不同层），自带 **5 个稳定分组**（生活/声音/智能/联动/系统，跟随 `features.CATEGORY_ORDER`，≥2 组的机器门 `test_new_top_level_domain_must_own_at_least_two_setting_groups` 过）；放现有域会把 14 张卡片埋进别的任务页，可发现性显著下降 |
| 页面形态 | 卡片列表（仿 `character_packs_page` 的卡片语言，复用 `settingsCard`/`settingLabel`/`settingHint` 令牌）：功能名、一句话 desc、开关；徽标 联网 / 可能要花钱/凭据 / 会拉起外部程序（取自 `FeatureSpec.needs_*`）。顶部说明条 + 常驻「重启后生效」提示；快捷按钮「推荐套件 / 全部开启 / 全部关闭」（纯 UI 捷径，只改 pending 集）。**卡片不是 SettingRow**（一个键装 14 个模块的集合，不是逐键偏好），与角色包卡片同口径 |
| default / 迁移 | 无迁移：老用户首次打开 pending 即迁移基线全集（`pending_enabled` 语义），无需迁移提示；合法空集不回退（`[]` 是用户明确选择的纯核心）；未知模块 ID 写回时原样保留（SPEC §4「不执行但保留」） |
| 保存时机 / commit_policy | `immediate` 但 **staged**：卡片开关只改内存 pending 集；`_write_config` 末尾统一 save 前委托 `FeaturesPage.write_to_config`——pending 与盘上 `pending_enabled` 不同才 `config.set`（未改动不 set，避免无谓写盘触发主进程 watcher），不自己 save、不调 `write_enabled`。取消/关窗不保存即丢弃。**生效时机是重启**（激活快照在启动早期冻结，页面如实写「重启后生效；当前正在运行的功能不受影响」） |
| 依赖呈现 | 硬依赖如实显示不强制拦：被勾选功能缺依赖时，在**被依赖者**卡下挂一行「××需要它才能用」（`features.resolve_dependencies` 判 blocked）；保存不拦（blocked 模块运行时自然不可用） |
| 搜索 | 卡片是普通 QWidget，**不进**搜索索引（索引 = `SettingRow` + `AuthorRow`，既有决定）；功能名经各自既有设置行可搜（天气→互动域行、抽签→互动域行等），与「命令类控件不进索引」同一纪律 |
| 侧栏预算 | 能力域 10 → 11：`SIDEBAR_ROW_HEIGHT` 34 → **31**（实测 800×560 下 11×31 余量 17px，与 10×34 的 19px 相当；间距 3 与行距 1 不动——压它们才是「拿所有域的呼吸空间换一个域」）。行高 pins（`test_settings_interaction_tabs` / `test_desktop_pet_features`）与域清单快照同步更新 |
| 恢复 | 无需恢复路径：失败面只有写盘失败，走既有设置窗关闭闸门；损坏配置值在用户未改动时一字不动 |
| 平台 / 变体 | 三端同建（模块清单是静态数据，无平台分支）；no-chat 变体的「本构建不支持」呈现是 SPEC 期 5 范围，本刀不做 |

准出对应：

1. **契约**：键、默认值、归属、披露层级（全部 primary）、保存与生效时机逐条见上表；
   旧键/旧入口/旧别名无迁移问题（键在期 1 已注册）。
2. **TDD**：`tests/test_settings_features.py` 12 例（页面装配 14 卡 5 组、staged 不落盘、
   有改动才 set / 未改动不 set、全部关闭 → 盘上 `enabled=[]` 不回退、依赖提示与不拦保存、
   未知 ID 保留、快捷按钮、取消丢弃）；侧栏/域契约快照（`test_menu_layout` /
   `test_desktop_pet_features` / `test_settings_interaction_tabs` /
   `test_settings_pet_tabs` / `test_settings_sidebar_and_chrome`）随新域同步。
3. **布局与可访问性**：无新增控件类型、无新增 QSS（复用卡片与 `ToggleSwitch` 令牌）；
   开关带 `accessibleName`（「启用<功能名>」）；默认窗口 11 域全部可见
   （`test_default_window_shows_every_domain_without_scrolling` 原判据不变）。
4. **跨平台**：产品代码无新平台分支；真实 GUI 验收仅本机 Windows，macOS / Linux 未跑（不推断）。
5. **视觉与文档**：本记录即变更记录。

### 2026-10-19 — 设置页搜索：↑/↓ 逐条翻命中（无新增设置项）

用户反馈「搜索结果不能用方向键上下翻」。审计：`eventFilter` 原本只吃 `Return`/`Enter`，
按回车循环；而浏览器查找栏 / VSCode / Windows 设置搜索都用 ↑/↓ 翻结果。

| 项 | 内容 |
|---|---|
| 交互 | 搜索框内 `↓` 前进、`↑` 后退、`Return`/`Enter` 前进（原行为不变）；第一条按 `↑` 回绕到最后一条 |
| 实现 | `_search_settings(advance: bool)` 改成 `advance: int` 步长（+1 / -1 / 0），取模自带回绕；单行 `QLineEdit` 的 ↑/↓ 没有默认行为，不与光标移动冲突 |
| 影响面 | 仅键盘交互，不新增/移动/删除任何持久设置键，配置 schema 零改动 |
| 测试 | `tests/test_settings_search_aliases.py` 新增 2 条（↓ 前进两条再 ↑ 退回；第一条按 ↑ 回绕到最后）；产品代码退回 HEAD 时两条都真红（计数卡在 `1/`） |

### 2026-10-18（第二轮）— 设置页搜索：Ctrl+F 聚焦 + 索引纳入「更新」页作者行（无新增设置项）

用户反馈「设置页找功能有点麻烦」。审计结论：搜索**本来就有**（侧栏搜索框 → 跳页 +
高亮 + 回车翻页），缺的是"不用鼠标"和"索引不全"，不是缺一层导航。

| 项 | 内容 |
|---|---|
| Ctrl+F | 设置窗内任意位置把焦点送进侧栏搜索框并全选（`QShortcut(StandardKey.Find)`，作用域 `WidgetWithChildrenShortcut`）。**不加任何新的过滤/隐藏行为** |
| 索引补全 | `_search_rows` = 标准设置行 + 「更新」页作者账号行（`settings_about.AuthorRow` 按 `SettingRow` 同形暴露 `label`/`hint_label`，排版不变） |
| 明确不做 | ①真过滤（只留命中行）——跳转式搜索更不容易把人困在空列表里；②侧栏命令类控件（恢复默认/保存并退出）进索引——既有决定，见本文件 2026-10-17 条 |
| 明确不做（提案、待用户定） | 把「语音」域拆成两个页内标签（43 行 / 单卡 28 行 / 内容高 2056 vs 视口 454）、「自动化与联动」拆标签（60 行 10 组）——数据支持，但会动标签契约与组描述覆盖，等用户点头 |
| 行数预算 | `modern_settings_dialog.py` 按惯例校准到实测（带日期注释） |

### 2026-10-18 — 新增「互动 · 快捷键」页内标签 + 3 个全局快捷键键（默认全空）

用户需求原文：「可以给 AI 对话 / 看看屏幕 / 截图提问这三个功能增加快捷键吗？默认空，
需要用户自己设置。」

| 项 | 内容 |
|---|---|
| 新增键（3） | `hotkey_open_chat` / `hotkey_look_screen` / `hotkey_screen_capture`，**默认 `""`（不绑）** |
| 作用域 | **全局**（主 `config.json`）：三个动作都是进程级的，不随每只宠不同；不进 `PER_PET_KEYS`（进了就是双真值，全局写盘会无条件剔除） |
| 归属 | 「互动」域的**第五个页内标签「快捷键」**（不新开一级域：侧栏在 800×560 下只剩 ~17px 余量，且新域须 ≥2 稳定组） |
| 默认安全性 | 空默认 = 未注册任何系统级热键，行为与加这个功能之前**逐位相同** |
| 归一化 | `pet/hotkey_spec.normalize()`：顺序/大小写统一，不认识或残缺一律清空——配置里不存脏值 |
| 必填判据 | 必须含至少一个修饰键（Ctrl/Alt/Shift/Win）：无修饰的系统级热键会抢走普通打字 |
| 独占失败 | Windows 全局热键表是独占的；`RegisterHotKey` 失败记 warning 并让该项不生效，不假装成功 |
| 平台 | 只有 Windows 能注册；其它平台设置项照常可见可存，但不注册（`hotkeys.is_supported()`） |
| 实现面 | 新增 `pet/hotkey_spec.py`（纯文本口径）/ `pet/hotkeys.py`（Win32 注册 + `WM_HOTKEY` 分发）/ `pet/settings_hotkeys.py`（三行）；`pet/platform_win.py` 加两个 ctypes 封装；`pet/app.py` 三处接线（启动装、外部配置变更重注册、退出注销） |

不复制动作实现：三个回调分别落到右键菜单同一条入口（`PetInstance.open_chat` /
`OverlayShell.look_at_screen` / `OverlayShell.on_screen_capture`）。

### 2026-10-17（第二轮）— 「互动 · 抽签」标签改名「趣味」+ 新增一级域准入守卫（无新增/删除设置项）

本刀**不改任何配置键、不改默认值、不改设置行**，改的是**页内标签名**与**准入判据的执行方式**。

| 项 | 内容 |
|---|---|
| 标签改名 | `pet/settings_interaction.py` 的 `TAB_LABELS` 第四项由「抽签」改为「**趣味**」。理由：她 2026-10-15 的归类要求是「抽签这个功能…归类为趣味」。**卡片/分组名仍是「抽签」** |
| 为什么不复开一级域 | 本文 2026-10-17 的首条记录已判【趣味】一级域不合格（新域须 ≥2 稳组、且为塞第 11 个域压缩侧栏间距会损害所有域的点击目标）。**标签名与容器层级是两件事**：改名不必重新过一级域准入 |
| 新增机器守卫 | `tests/test_settings_sidebar_and_chrome.py::test_new_top_level_domain_must_own_at_least_two_setting_groups`：逐域数 `SettingsSection`，**新增**一级域 <2 组即红；现存单组域（`文件识别`、`更新`）走快照豁免，并反向钉住"它们仍是 1 组" |
| 守卫有效性 | 按「旧红新绿」自证：临时把快照里的「更新」移出 → **1 failed**；恢复 → **1 passed** |
| 文档校正 | `docs/DEV-HANDOVER.md` §3.1 行数预算表按实测刷新（`window.py` 4671 / 4529；`modern_settings_dialog.py` 2535 / 2535） |

准出对照：契约（无新键、无迁移）✓；TDD（守卫先红后绿已证）✓；布局（默认 800×560 仍无滚动、侧栏仍 10 域）✓；跨平台（纯 Qt 文案）✓；视觉与文档（本节 + PR 报告 + `INDEX.md` 登记）✓。

### 2026-10-18 — 新增全局键 `todo_reminder_speak`（「待办提醒 → 语音播报」行）

本刀**新增 1 个持久设置键与 1 行设置项**（待办到点是否念出来），不改任何既有键的
默认值、归属与保存语义。证据见
[`PR-REPORT-TODO-VOICE-BROADCAST-2026-10-18.md`](history/PR-REPORT-TODO-VOICE-BROADCAST-2026-10-18.md)。

| 项 | 本刀口径 |
|---|---|
| setting_id / 行键 | `todo_reminder_speak`（行键与配置键同名，`pet/config.py::Config._initial_data`） |
| 归属 | 「自动化与联动」域 →「待办提醒」组第三行（排在总开关、提前量之后）。面板 `pet/todo_panel.py` **不复制控件**，底部深链文案补上「语音播报」 |
| 标题 / 说明 | 「语音播报」/「到点时把提醒念出来；音色 / 语速 / 音量与「语音报时」共用同一套（设置 → 语音），本项只控制开与关。免打扰期间不出声，也不在结束后补播。」 |
| default | `False`（**关**）。主动打扰型能力默认关，与 `voice_chime_enabled` / `festival_reminder_speak` 同口径；关着时用户可见行为与改动前逐字相同 |
| 保存时机 / commit_policy | `immediate`（随设置窗关闭的既有 `_write_config` 写回，不新增写盘路径）；保存后 `AppShell._sync_chime_service()` 使音频通道路由即刻生效，无需重启 |
| capability / 平台可用性 | 三端都创建，无平台分支。**实际出声**取决于合成后端是否可用（同语音报时：edge 需网络、SAPI 需本机语音包）；后端不可用时只降级成"有气泡没声音"，不影响提醒本身 |
| 依赖 | 依赖待办提醒总开关 `todo_reminder_enabled`（关掉时待办服务不跑，本键自然无效——`AppShell._todo_speak_wanted()` 是两个键的合取）；音频通道路由复用「语音报时」的音色 / 语速 / 音调 / 音量，**因此不新增任何语音参数键** |
| 迁移 | **新键**：老配置没有它 → 取默认关（升级用户呈现不变）；`Config.reload` 白名单与 `_bool_or_default` 归一同步登记（`tests/test_config_schema.py` 的两份快照钉住，字符串 `"false"` 不会被误开） |
| 恢复 | 无需恢复路径：失败面只有写盘失败（走既有设置窗关闭闸门）与"通道拿不到"，后者只丢声音不丢提醒 |
| 披露层级 | `primary`（就在「待办提醒」这一组里，不进任何折叠） |
| 默认值标记 | 行键与顶层配置键同名 ⇒ 按 `settings_default_marks` 的既有回落规则自动可比默认值，勾选后出现「已修改」标记与单项重置入口，无需登记新映射 |
| 通道生命周期 | `AppShell._chime_wanted()` 增加第五个消费者 `_todo_speak_wanted()`。**不接这一处就是死开关**：每次设置保存 `_sync_chime_service()` 都会把通道 `stop()` 并置 `None`，用户勾了开关却一声不响（同 2026-10-17 抽签语音那条产品阻断） |
| 文案单一来源 | 气泡与语音共用纯函数 `todo_reminder.fire_text()`，两处不会漂移；**不做**语音专用文案（也就没有文案模板键） |
| 免打扰语义 | 免打扰（含全屏等效）拦下的那一档**不出声、也不在结束后补播**：过期提醒突然出声比不提醒更糟，与通道 `speak(respect_quiet=True)` 的"入队即丢弃"一致 |
| 不做 | 不新增语速 / 音色 / 音量 / 音量倍增键（归属唯一：那三项是音频通道级真值）；不做语音专用文案模板；不做"只在桌宠不可见时才念"这类第二套触发规则；面板不加开关 |

准出对应：

1. **契约**：键、默认值、归属、依赖、平台可见性、披露层级、保存时机逐条见上表；旧键/
   旧入口/旧别名无迁移问题（新键）；失败路径（通道缺失、合成后端不可用）只降级为
   "有气泡没声音"。
2. **TDD**：`tests/test_todo_reminder.py` 先红后绿 6 例（开关关静音、开关开与气泡逐字
   一致、免打扰不补播、配置 round trip + 字符串布尔、builder 单源、设置页保存后
   `_chime_wanted()` 为真）；红证据为 `3 failed / 3 passed`（那 3 条绿的是"默认关"一侧
   的护栏），转绿后 `6 passed`。配置侧由 `tests/test_config_schema.py` 的两份快照 +
   归一化路径覆盖；`_chime_wanted()` 的既有五消费者用例族（
   `tests/test_voice_chime_service.py`）原样全绿。
3. **布局与可访问性**：无新增控件类型、无新增 QSS（复用 `ToggleSwitch` 与 `SettingRow`）；
   组内追加一行，行序断言（`tests/test_settings_page_guide.py` 的「待办提醒」组）不改；
   说明里写明"免打扰期间不出声、不补播"，搜索与 `accessibleDescription` 都带全文。
   `modern_settings_dialog.py` 行数预算按实测 2535 → **2539**（带日期注释，未静默放宽）。
4. **跨平台**：产品代码无新增平台分支；真实 GUI 验收仅本机 Windows，macOS / Linux 未跑
   （不推断）。
5. **视觉与文档**：本记录即变更记录；PR 报告
   [`PR-REPORT-TODO-VOICE-BROADCAST-2026-10-18.md`](history/PR-REPORT-TODO-VOICE-BROADCAST-2026-10-18.md)
   与 `docs/INDEX.md` 登记同步。

### 2026-10-17 — slot0 迁移「源清理」口径回正：清源与 `Config.save` 同一条规则，不丢数据改由备份承担

本刀**不新增/不删除任何配置键、不改默认值、不改设置页**；改的是**迁移与保存语义**
（`migrate_slot0_profile` 在目标档案已存在时的源清理口径），属本文适用范围。

| 项 | 本刀口径 |
|---|---|
| 被修的口径 | 2026-10-16 的 #289 把 `already-exists` 支改成"**不清源**"（源每宠键原样保留、登记在 `retained_keys`）。实测该口径**在盘上不成立**：`Config.save()` 对全局身份**无条件** `pop(PER_PET_KEYS \| SLOT_LOCAL_KEYS)`（`pet/config.py:2328`），下一次保存就把源里那批键抹掉——`retained_keys` 描述的是"保留"，用户拿到的是空配置（已用真 `Config.save()` 跑通复现）。而全局配置 + 槽档案同时装每宠值 = 规范禁止的**双真值** |
| 回正为 | `created` 与 `already-exists` **都清源每宠键**（全局 `config.json` 不留每宠键，只有一条规则）；`already-exists` 照旧**绝不写目标**（锁内复查 + `test_slot0_migration_never_overwrites_existing_profile` 逐字节钉死）。与 2026-10-10 那条"验证既有目标后清源"一致，也就是**回到 main 的既有口径**——`origin/main`（`056dc2a`）的 `pet/pet_profiles.py` 与合并基 `6a68570` 逐字节相同，"不清源"只是这个 PR 自己的改动 |
| 不丢数据由谁承担 | **备份**。`_backup_file` 在这条支路之前跑（`config.json.pre-slot0-migration.bak`，已存在则保留第一份、不覆盖）。清理前再验一次"这份备份**装的就是即将被清掉的那批值**"（`_backup_holds_values`，值逐条相等——比"键在不在"强）；若规范备份路径已被**另一份快照**占用（旧快照也能过键存在性校验），**不覆盖它**，另存时间戳恢复副本 `config.json.pre-slot0-migration-recovery-<毫秒>-<pid>.bak`，结果走新增字段 `recovery_path`。取不到恢复副本就**不清源**并返回 `backup-failed`——宁可不做，也不做不可恢复的删除 |
| 相对 main 的净增量 | **只有上面"恢复保证"那半边**（清源口径与 main 一致）。实测对照：同一现场跑在 `origin/main` 上，`already-exists` 同样清源、同样不覆盖旧备份，但**没有恢复副本**（连 `recovery_path` 字段都不存在）⇒ 规范备份被旧快照占用时当前每宠键**真丢 6 个**；本刀把这条路堵上 |
| 可诊断 | `already-exists` 结果：`retained_keys` = 未采用的源每宠键、`reason` 点名备份/副本文件名、另有一条 WARNING 写明路径与键名 |
| **明确不做** | 不引入任何新的持久键、不引入 `retain`/迁移框架；不改 `Config.save()` 的 `pop`（那是单真值的落地处）；**不**把源几何"补进"既有档案——「不覆盖目标」是已发布契约，所以本刀**修不了**"位置落回右下角"（覆盖层落点取自档案，全局 rx/ry 无读者，见下） |

准出对应：

1. **契约**：键/默认值/归属/依赖零变更；改的是保存与迁移语义，逐条见上表。失败路径
   仍走既有词表（`backup-failed` / `backup-invalid` / 锁类），其中 `backup-failed`
   在本刀新增一处触发点（恢复副本写不出）且**两个方向都不动**（源保留、目标不写）。
2. **TDD**：`tests/test_pet_profiles.py` 改写 1 例（原"不清源"契约改成"清源 + 可恢复"）、
   新增 3 例（与真 `Config.save()` 的一致性、旧快照占位时另存副本且不覆盖旧备份、
   取不到副本就不清源且目标不动）；消融（撤掉产品改动）**4 failed**，先红后绿在案。
3. **布局与可访问性**：不适用——本刀无 UI 改动（不新增/移动/删除任何设置行）。
4. **跨平台**：无平台分支（判据是文件与值，与平台无关）；验证仅本机 Windows。
5. **视觉与文档**：本记录即变更记录；同步改了 `pet/pet_profiles.py` 的模块头与函数
   docstring（清理口径、`retained_keys`/`recovery_path` 语义）、
   [`PR-REPORT-ZERO-PET-NOTICE-AND-SLOT0-MIGRATION-2026-10-16.md`](history/PR-REPORT-ZERO-PET-NOTICE-AND-SLOT0-MIGRATION-2026-10-16.md) §九（原报告 §二/§三 的"不清源"表述已更正）
   与 `docs/INDEX.md` 对应行。

### 2026-10-16 — 新增全局键 `allow_cross_screen`（「允许桌宠跨屏」行）

本刀**新增 1 个持久设置键与 1 行设置项**（多屏能力的总开关），不改任何既有键的默认值、
归属与迁移。

| 项 | 本刀口径 |
|---|---|
| setting_id / 行键 | `cross_screen`（配置键 `allow_cross_screen`，`pet/config.py::Config._initial_data`） |
| 归属 | 常规域（`settings`）→「窗口与系统」组，排在窗口旗标类（置顶 / 全屏隐藏 / 光标穿透 / 直播捕获）之后 |
| 标题 / 说明 | 「允许桌宠跨屏」/ `settings_pet_controls.CROSS_SCREEN_HINT`：开启后每块有桌宠的显示器各开一张窗口、可以拖到别的显示器上；关闭时全部宠只留在启动那块屏、拖不过去也不会多开窗口；**各宠原来记着的屏不会被清掉**，重新开启后仍回到各自那块屏；**重启后生效**。文案末尾逐字带 `GLOBAL_SCOPE_NOTE`，由 `SettingRow.set_scope_note` 削进行内标注（说明表仍是唯一来源），搜索索引与 `accessibleDescription` 都保留全文 |
| default | `False`（**关**）。关 = 单显示器口径与旧行为逐位相同：一张窗、一组控制器、拖不过缝 |
| 保存时机 / commit_policy | `immediate`（随设置窗关闭的既有 `_write_config` 写回，不新增写盘路径）；**生效时机是重启**——壳在构造时把该键**快照一次**（`OverlayShell._cross_screen_allowed`），运行期不重读，与 `stream_capture_mode` 同口径 |
| capability / 平台可用性 | 三端都创建（多显示器不是平台专属）；**非 overlay 拓扑（legacy 单窗 / 捕获模式）下置灰** + tooltip「仅单合成窗（overlay）拓扑生效」——legacy 的 `PetWindow` 自己就是一个真窗口、本来就能被拖到别的显示器，本键在那边没有第二个读点，摆着不置灰就是"改了没反应"的活开关 |
| 依赖 | 无前置开关；关闭态下**临时承载**在启动那块屏上的宠一个几何键都不写（屏归属与归属那块屏上的比例都保留），承载屏 == 归属的宠照旧逐次落盘（比例与有意换屏的屏名同一次原子写）——所以关掉再开回来回到各自那块屏的原位置，而单屏用户的普通拖动持久化不受影响 |
| 迁移 | **新键**：老配置没有它 → 取默认关（升级用户呈现不变）；`Config.reload` 白名单与 `_bool_or_default` 归一同步登记（`tests/test_config_schema.py` 的两份快照钉住） |
| 恢复 | 无需恢复路径：失败面只有写盘失败，走既有设置窗关闭闸门；置灰态下控件不可改，不产生半套状态 |
| 披露层级 | `primary`（就在首屏那一组里，不进任何折叠） |
| 默认值标记 | 登记在 `settings_default_marks`（出厂默认 `False` 可比），因此勾选后会出现「已修改」标记与单项重置入口 |
| 不做 | 不做"关闭时禁止写位置"（那会破坏单屏普通拖动持久化）；不做运行期热切换（重启级是刻意选择，避免勾一下当场多出/收掉窗口）；不把 `screen_name` 的归属语义扩成第二份真值（仍只有档案一处） |

准出对应：

1. **契约**：键、默认值、归属、依赖、平台可见性、披露层级、保存与生效时机逐条见上表；
   失败路径沿用既有设置窗保存闸门；旧键/旧入口/旧别名无迁移问题（新键）。
2. **TDD**：新增 `tests/test_settings_cross_screen.py` 5 例（默认关 + 保存 round trip、
   全局作用域标注与可访问说明、非 overlay 拓扑置灰 + tooltip、默认值标记与单项重置入口、
   四组搜索词命中）；配置侧由 `tests/test_config_schema.py` 的两份快照 + 归一化路径覆盖；
   行为侧（开关如何影响窗口数/跨屏路由/位置归属）在
   `tests/test_overlay_cross_screen_switch.py`（8 例，含**三个进程往返**证重启级与
   关闭→开启 round trip）。消融：撤置灰闸令 1 例红、撤作用域登记令 1 例红、撤壳侧闸门
   分别令 2/3/4 例红（逐条见 PR 报告 §三之五）。
3. **布局与可访问性**：无新增控件类型、无新增 QSS（复用 `ToggleSwitch` 与 `SettingRow`）；
   行序只在「窗口与系统」末尾追加一行（`tests/test_settings_ia_first_cut.py` 与
   `tests/test_settings_compat_layering.py` 的行序断言同步更新）；全局作用域标注挂在
   标签那一行、不额外占行；说明里含"重启后生效"与作用域全文，可搜索。
4. **跨平台**：无新平台分支（三端都建行）；置灰判据是既有的拓扑判定
   （`settings_pet_controls._is_overlay_topology`），不新增 `sys.platform` 分支。
   真实 GUI 验收仅本机 Windows，macOS / Linux 未跑（不推断）。
5. **视觉与文档**：本记录即变更记录；PR 报告
   [`PR-REPORT-PER-PET-MULTISCREEN-2026-10-16.md`](history/PR-REPORT-PER-PET-MULTISCREEN-2026-10-16.md)
   与 `docs/INDEX.md` 登记同步；`AGENTS.md` 多屏段落补上开关与屏归属语义。

### 2026-10-16 — 音乐播放器路径：`music_player_paths` 扩到四个播放器（**同一字典，不新增配置格式**）

本刀**不新增配置键、不新增设置页分组、不改保存语义**：`music_player_paths` 仍是同一个
字典键，成员从 2 个（`netease` / `qqmusic`）扩到最多 4 个（新增 `kugou` / `soda`），
**没有新增任何一层配置结构、没有迁移、默认值仍是 `{}` = 走自动搜索**。改的是：设置页该组
多了两行（同一折叠组内）、右键菜单音乐子菜单多了两条「打开…给主人放歌」入口。
证据见 [`PR-REPORT-MUSIC-PLAYER-PATHS-2026-10-16.md`](history/PR-REPORT-MUSIC-PLAYER-PATHS-2026-10-16.md)。

| 项 | 本刀口径 |
|---|---|
| 键集（准入） | `music_player_paths` 的允许键 = `music_players.player_keys()`（后端注册表键集），**不再写死两键**。归属唯一：主 `config.json` 里的进程级字典，不进 `PER_SLOT_SETTING_KEYS`（四个键同规，子宠页保存由设置进程的配置路由直写主配置） |
| 行键（准入） | `music_player_netease` / `music_player_qqmusic` **一字未改**（存量行键、搜索结果与用户熟悉的位置都保持），新增 `music_player_kugou` / `music_player_soda`；四个行键由注册表派生 ⇒ 注册表加播放器必然有行。行序 = 注册表序，检测行在后 |
| 披露层级 | 四行仍属既有的高级折叠组「播放器路径与标题格式（高级）」（非 Windows 上组名退化为「播放器路径（高级）」）——**披露层级未变**，只是组内多了两行 |
| 默认值与迁移 | 默认 `{}` 未变；**无迁移**：旧配置两个成员原样保留，新成员缺省即「走自动搜索」。回滚方向：把 `kugou` / `soda` 从代码摘掉后，磁盘上这两个成员会作为表外键被 `_clean_music_player_paths` 丢弃（静默清理、不报错，与旧版丢未知键同一行为） |
| 平台可见性 | 与四个歌词源开关不同，**路径行不做平台门**（路径输入四端都有意义；非 Windows 上搜不到即置灰并给出手填入口） |
| 保存语义 | 仍「关闭即保存」；保存时四个 picker 逐键读取，全空 = 回到自动搜索并清一次路径缓存。**保存语义未变** |
| 文案（必须写明的事） | 每个播放器行的说明与检测行说明都必须写明：这些路径**只影响右键菜单的「打开…给主人放歌」**，歌词走系统媒体会话、与本路径无关。理由：歌词取不到的用户最可能来这里改路径，改完还是没歌词——那属于「设置页把用户引到错误的修复路径」。检测行还须写明「每次点击都会重新搜一遍（上次没找到的也会再找）、会覆盖上面各行原有的内容、检测期间你自己改过的行会保留」 |
| 检测交互语义（第二轮） | 「自动检测」从"触发一次幂等预热"改为**显式重扫**：先 `music_players.clear_cache()` 作废旧结果（含负结果），再逐键预热，300ms 轮询只读缓存。三处必须与用户预期一致：① 只回填**从检测开始到现在文本未变过**的行（用户边等边手填的路径不被盖掉，并在结果里说明"已保留你填的内容"；检测前就有的旧路径允许被结果替换并说明"替换了检测前填的 X"）；② 仍在扫 / 超时未完成的格子报**未完成**（可重试），**不能说成「未找到」**；③ 补扫每键每轮有上界 `DETECT_MAX_RESCANS_PER_PLAYER = 2`，耗尽后**不承诺后台还有线程在跑**。**GUI 线程始终零扫盘**（只有后台扫描线程碰文件系统） |
| 检测预算 | 由写死 20s 改为 `DETECT_TIMEOUT_PER_PLAYER_SECONDS (20s) × len(PLAYER_KEYS)` = 80s。四键的浅扫被同一把 `_search_lock` 串行化，本机实测四键齐出 **21.66s（修订 A）/ 24.50s（修订 B）**，**两版都超旧预算**——不放大就会把找得到的播放器报成「未找到」。超时只是兜底：出齐结果立即收尾，不等满预算 |

准出对应：

1. **契约**：无新键 / 无默认值变更 / 无迁移（键集改为注册表派生本身就是"以后不再有键集漂移"的
   契约）；归属、平台可见性、保存语义三项未变；失败路径（手填路径不存在）**不变**：菜单置灰 +
   提示，绝不静默回退自动搜索。
2. **TDD**：`tests/test_music_player_settings.py` 先红后绿（前序执行方的取证日志
   `.scratch/music-player-paths/red-before.txt`：撤掉产品改动时 **19 failed / 13 passed**；
   接线后 **33 passed**，随后按审查补到 **35 passed**）；同批新增/改造
   `tests/test_music_player_detect_refresh.py`（**新文件 631 行 / 11 例**：显式重扫作废旧负缓存、
   检测期不覆盖用户手填、在飞扫描相容与有界补扫、超时区分未完成与没找到、GUI 线程零扫盘）、
   `tests/test_music_player_cache.py`（含注册表、真实安装布局命中、**版本挑选**：`cur_path` 压过更"新"的
   兄弟目录 / 数字版本降序 / 越界与破损描述回退、有界性、手填权威）、
   `tests/test_menu_layout.py`（8 例 + 默认布局期望补两键）、`tests/test_config_schema.py`（4 例，
   含 `reload()` 与重启往返）、`tests/test_sprite_menu_parity.py`（1 例，overlay 侧四条入口）、
   `tests/test_settings_pet_tabs.py` / `tests/test_settings_ia_first_cut.py`（高级行期望清单）。
   **本轮审查未复现红**：产品改动已落工作树（且审查期被同批执行方改过一版，见报告 §〇），
   不允许为取证回退产品代码，故红证据采用执行方日志；绿证据由审查方自己重跑（较早修订聚焦
   269 passed、当前修订聚焦 **327 passed**、ruff 全绿、文档门 160 passed）。
   **全量门 = 已过**：当前修订 `7792 passed / 15 skipped / 0 failed`（`full-final-ready.log`，
   命令见报告 §六）。历史口径已被替代：全量 #1（较早修订）1 failed / 7767 passed，唯一红是
   另一条线的计时 flake（已由 agent1133 改成同事件循环配对判据，独立 review 通过、mutation 能
   抓旧缺陷）；全量 #2 在 74% 处随会话退出被杀、无 summary。两者都不是当前结论。
3. **布局与可访问性**：真实 `windows` 平台插件下三档场景（900×760 明 / 900×760 暗 /
   720×500 + 1.5 倍字体）四行 + 检测按钮全部 `hint_clipped=False`、`inside=True`、
   `h_scroll_visible=False`（几何原文 `geometry.txt`，截图 3 张在
   `.scratch/music-player-paths/shots/`；**这批几何/截图取自修订 A**——行数与行高未变，
   但检测行说明文案在修订 B 改过）——**截图由父级复核**，本记录只登记数字与路径。
   新增行沿用既有 `SettingRow` 行壳与既有高级组，不新增控件形态；**检测的交互语义变过**
   （见上表「检测交互语义」），但它仍收在同一个按钮与同一个说明行里，没有新增控件。
4. **跨平台**：产品代码不新增平台分支（路径行不做平台门是**本刀的选择**，非能力差异）；
   检测的自动搜索与非 Windows 行为逐字节未改；macOS / Linux 真实 GUI **未跑**（不推断）。
5. **视觉与文档**：本记录即变更记录；`README.md` 补用户入口（四个启动入口 + 路径 ≠ 歌词，
   并在「发布状态」里明确标注**本轮候选、尚未发布**）；`docs/INDEX.md` 登记新报告并更新
   `SETTINGS-CHANGE-GATES` 与 `PR-REPORT-MUSIC-MULTI-ARTIST-2026-10-15` 两行的「何时必读」；
   `CONTEXT.md` 无新概念需要登记（"Runtime Disabled" 与"进程级键"都是既有术语）。

### 2026-10-16 — 设置页打磨收口：常规域两处归属调整 + 呈现层（无新增/删除设置项）

本刀**不新增、不删除任何持久设置**：配置键、默认值、归属唯一性、依赖与迁移零改动，
**行键一个都没动**。改的是设置页布局与呈现（本文适用范围里的「修改设置页布局」与
「平台可见性」中的分组可见性），逐项登记。证据见
[`PR-REPORT-SETTINGS-POLISH-2026-10-16.md`](history/PR-REPORT-SETTINGS-POLISH-2026-10-16.md)。

| 项 | 本刀口径 |
|---|---|
| 「光标隐藏时自动穿透」回主组 | 行键 `cursor_hidden_passthrough` 从"与直播捕获兼容同组"回到「窗口与系统」。理由：它与置顶 / 全屏隐藏同为**窗口旗标类偏好**，用户找它会先看这一组。**披露层级 = primary**（就在首屏那一组里，不进任何折叠）。行本身、文案与平台闸门（仅 Windows 创建）一字未改 |
| 「直播捕获兼容」独立高级组 | 行键 `stream_capture` 从「窗口与系统」拆出，单独成 `SettingsSection("直播捕获（高级）", advanced=True)`。**披露层级 = advanced + 折叠**：组描述只写一句"这一项做什么"（`SECTION_GUIDE`），重启级切换 / OBS 捕获方式 / 平台限制 / 作用域四段仍逐字留在**行内**（展开即见全文），搜索照旧可达（组标题与行内文案都入索引）。非 Windows 上该行不构造 ⇒ 该组在该平台为空、不出现（该平台常规域因此是 3 个区） |
| 跳转条门槛与判据 | 页内跳转条的判据从"显着那一拍的视口"改为"落定几何"，并把页内标签那一层（标签栏 + 容器 spacing）算进内容高。短页不摆跳转条的判据 = 「区数 ≥ 4」且「真实内容高 > 可用高」；真实内容高扣掉页尾留白（布局下外边距），可用高把跳转条自己占的那段加回来（显隐无关 ⇒ 只有一个不动点）。测试侧量法同步改为量**整块滚动内容**，不再拿常规域量临界带 |
| 表单阅读宽度 | 表单内容封顶 `CONTENT_READING_MAX_WIDTH = 800`（默认 800×560 窗口用不到）；「菜单」域自己声明 `contentMaxWidth=1240`。页头宽度改取**滚动视口宽**（有滚动条的页不再比内容宽出一条） |
| 作用域声明的位置 | 原先拼在灰说明末尾的那句（`（对所有桌宠生效）` / `此设置影响所有桌宠。`）拆成 `SettingRow.set_scope_note` 的独立标注：挂在**标签那一行**（不独占一行、不增加行高）。`accessibleDescription` 仍是"说明 + 标注"全文，搜索索引（`settings_search._row_text`）也读标注 ⇒ 搜「所有桌宠」照旧命中。**文案只有说明表一份来源**：`settings_pet_controls.GLOBAL_SCOPE_ROWS` 登记的是"从说明里削掉哪句、标注显示哪句"，不新写文案 |
| 侧栏密度与宽度 | 侧栏布局 spacing 9→6、导航行距 2→1：slot 页有两个重置按钮时 10 个能力域在默认 800×560 下装不下（「更新」被截在视口外）。侧栏宽度由固定 200px 改为**按字体度量取最小值**（`SIDEBAR_MIN_WIDTH` 仍是设计令牌与下限），1.5 倍字体下按钮文案不再被省略 |
| 重置按钮文案按作用域 | slot 页有两个破坏性动作，**两个按钮各自把作用域写在标签上**（「重置本宠设置…」/「重置全局设置…」）——靠 tooltip 区分等于让人猜；全局页只有一个动作，沿用「恢复默认设置…」，不自称"本宠"（那里没有多宠划分）。两个动作、两套确认文案、两个作用域的实现一字未改 |
| 图标呈现 | ① 切主题后按记录（`THEMED_ICON_ROLE` / `themedIconRequest`）重画导航 / 保存并退出 / 重置 / 搜索框 / 各页按钮的图标——图标是位图，换 QSS 不会自己变色；② 选中态 ink 与侧栏 3px 左条共用 `settings_selection_accent(dark)` **一个真值**，两档对选中底 ≥3:1（WCAG 1.4.11 非文本对比）；③ `save` 不再与 `back` 共用字形。右键菜单与聊天窗的图标路径逐字节未变 |
| 运行期应用图标 | 设置窗 `setWindowIcon(load_application_icon())`，图标从 `<_MEIPASS>/assets/icon.ico` 读（源码运行时取仓库根同一相对路径）。三端构建脚本各加一行 `--add-data`：`--icon` 只写**文件图标**，窗口图标不读它；漏这一行构建不报错、图标静默消失，故由 `tests/test_application_icon.py` 的打包契约测试守住 |

准出对应：

1. **契约**：无新键 / 无默认值变更 / 无迁移（`cursor_hidden_passthrough` 与 `stream_capture`
   两个键各自的行、文案、平台闸门逐字未动）；披露层级与分组归属的变更见上表前两条；
   搜索别名、行键、默认值标记覆盖率与依赖语义一字未改；失败路径不新增。
2. **TDD**：新增 `tests/test_settings_sidebar_and_chrome.py`（13 例：默认窗口 10 域全部可见、
   两种窗口尺寸下每域可达、放大字体不被裁、阅读宽度与页头同一条契约、紧凑窗不裁切、
   设置窗带应用图标、图标不可用时仍能开窗、侧栏宽度按策略跳过撑满控件）、
   `tests/test_settings_scope_notes.py`（13 例：声明从说明移入标注、重复调用不吞字、
   全局键行带标注、窗口级注入不丢、搜索仍命中、最坏组合不被压窄、标注不给行加高）、
   `tests/test_settings_theme_polish.py`（19 例：四档主题下四类图标的墨色、浅→深→浅往返、
   选中 ink 与左条同色且 ≥3:1、菜单/聊天窗图标不取选中强调色、每个记录了请求的消费者都
   画成设置窗墨色）、`tests/test_settings_compat_layering.py`（8 例：穿透行回主组、
   折叠组内文案完整、组标题可达、作用域标注可搜、紧凑宽度无横向滚动）、
   `tests/test_application_icon.py`（21 例：`_MEIPASS` 与源码根双候选、缺件/坏件回退空图标、
   无 QApplication 时不构造 QIcon、缓存不跨应用实例、三端脚本真的带了这一行且目标目录等于
   产品常量、多尺寸与生成器一致）。`tests/test_settings_page_guide.py` 新增/改造带用例
   （临界带改用三平台都 ≥4 区的「自动化与联动」、页内标签域两条新用例、量法改为整块滚动内容）。
   先红后绿证据：三端必红（非 Windows 腿模拟）4 failed → 31 passed / 9 skipped；
   撤掉本轮产品改动 2 failed → 40 passed；撤掉上一轮"当场推平再复核" 3 failed；
   撤 QGuiApplication 闸门 2 例红（含子进程真实崩溃 exit 3221226505）。
3. **布局与可访问性**：真实 `windows` 平台插件下四档窗口（800×560 / 1100×760 / 1600×900 /
   720×500 + 1.5 倍字体）× 明暗两档 × 10 个域全量截图（80 张，见
   `.scratch/settings-polish2/`）；默认窗口下 10 个能力域全部可见（「更新」不再被截）；
   标注挂在标签那一行、`setWordWrap(False)`（同一行两个可换行标签会让 Qt 的
   `heightForWidth` 退化成按几何求和，实测能虚高 103px）；最坏组合（最长标注 + 最长标签 +
   1.5 倍字体）在 720 最小窗口下仍有约 15px 余量，由用例盯住。
4. **跨平台**：产品代码新增的平台判据只有运行期图标的路径候选（`_MEIPASS` vs 源码根，
   与平台无关）；`cursor_hidden_passthrough` / `stream_capture` 的 `sys.platform` 闸门
   **一个字没动**（非 Windows 上常规域仍是 3 个区，本轮只让测试不再拿它量临界带）。
   非 Windows 腿用「pytest 初始化之后替换 `sys.platform`」模拟（边界：按 `os.name` 分支的
   模块级常量换不掉，已知且已记录）；macOS / Linux 真实 GUI **未跑**（不推断）。
5. **视觉与文档**：本记录即变更记录；证据报告
   [`PR-REPORT-SETTINGS-POLISH-2026-10-16.md`](history/PR-REPORT-SETTINGS-POLISH-2026-10-16.md)
   与 `docs/INDEX.md` 登记同步；`ONEDIR_PACKAGING.md` 新增「运行期应用图标」一节；
   `SETTINGS-INFORMATION-ARCHITECTURE-2026-08-27.md` 补「后继变更（2026-10-16）」记录
   常规域这两处归属调整（历史行不回写）；`CONTEXT.md` 无新概念需要登记。

### 2026-10-12 — 游戏帧率的权限模型改为「一次性加入 `Performance Log Users` 组」（取代下一条）

下一条的「按需 UAC 独立助手」已整体归档（源码、测试、原生工程、随包资源移入
`.scratch/product-fps-uac-20261011/archived-uac-helper/`，产品与打包不再引用）。
原因：常驻提权进程 + 自产未签名原生程序 + 跨进程授权协议，维护面和安全面都远大于
它解决的问题。

| 项 | 本刀口径 |
|---|---|
| 权限模型 | 用户在设置页点「授予采集权限…」→ 系统弹**一次**管理员授权窗口 → 以管理员身份执行 `Add-LocalGroupMember -SID S-1-5-32-559`，把**当前账户**加入 `Performance Log Users`。桌宠本体始终普通权限：**不常驻提权进程、不装服务、不改注册表** |
| 实现 | `pet/fps_permission.py`：按 SID 定位组（与系统语言无关）；**当前用户身份取自进程令牌**（`GetTokenInformation(TokenUser)` 的 SID，不信 `USERNAME`/`USERDOMAIN` 环境变量），SID 过严格正则（只含数字与连字符）才进脚本，脚本里不出现任何用户可控文本；两层 PowerShell 都用 `GetSystemDirectoryW` 下的绝对路径；内外两层走 `-EncodedCommand`；管理员脚本自带执行期限（等待上限前 10 秒），超时后才批准的 UAC 不加组；已是成员视为成功（幂等）；只有原生 `ERROR_CANCELLED` 才算 `cancelled`，其余启动失败单独报错 |
| 设置行 | 灵动岛页帧率段下一行 `game_fps_permission`（**仅 Windows 创建**，跟随帧率开关显隐）。**没有配置键、不写盘**；状态用进程内 API 现查（`CheckTokenMembership` 只认**已启用**的组；`NetLocalGroupGetMembers` 按 SID 查账户实际组成员关系；不起子进程，不卡设置页）。授权任务是设置进程内的后台线程（同一时刻只跑一个），GUI 用挂在对话框上的 `QTimer` 轮询回填。**设置页默认是独立进程**：关掉设置页即结束等待线程（已拉起的 UAC/管理员进程不受影响），重开后以账户实际组成员关系判「待重新登录」，不靠内存；加组幂等，重复授权无副作用 |
| 状态口径 | 三态：已具备（当前令牌含该组）／已授权待重新登录（账户已在组里，跨设置进程判得出，但组成员关系只进**新登录令牌**）／未授权。**不把"已加入"说成"已能采集"** |
| 哪些路径不许弹授权窗口 | 只有用户点那个按钮才弹；开关、开机恢复、切目标、重试一律不弹。权限类采集失败仍是终态不自动重试 |
| 撤销 | 文案写明：在「计算机管理 · 本地用户和组」把自己移出该组 |
| 已验 | `tests/test_fps_permission.py`（SID 校验拒 ASCII/弯引号注入、四种引号全拒、绝对路径、过期检查先于加组、退出码映射、超时 = `unknown` 且不记已授权、进程级状态）、`tests/test_settings_fps_permission.py`（Windows 创建/非支持平台不创建、显隐、三态按钮、成功/取消/错误/未知/异常回填、同进程内授权中关闭销毁再重开接上结果且只跑一次、已结束结果在重建后回填、待重新登录跨对话框保留、状态查询不起子进程、不写配置；`query_status` 用账户实际组成员判跨进程「待重新登录」）；本机真跑：令牌 SID 合法、`CheckTokenMembership` 返回 False、`account_in_group` 返回 False → `missing`（对照：同函数查 Administrators 组返回 True，查 Users 组返回 False），耗时约 8 ms；生成的内外两层脚本经 PowerShell Parser 0 语法错误，过期分支真跑退出码 3 |
| **未验** | 真实提权加组（本机从未执行）、重新登录后真实 ETW 会话、任何真实帧读数；真实独立设置子进程关闭/重开的端到端（单测只覆盖同进程重建 + 组成员真值函数） |

### 2026-10-11（追补，**已被上一条取代**）— 游戏帧率的权限模型改为「按需 UAC 独立助手」

本刀**不动任何设置键、不动设置页布局**，只登记一条**权限模型变更**（设置页文案与交互
口径的输入）。它取代本文件同日游戏帧率条目、以及 `PR-REPORT-GAME-FPS-2026-10-11.md`
早先「把用户加进 `Performance Log Users` 组 / 桌宠以管理员运行」的二选一建议。

| 项 | 本刀口径 |
|---|---|
| 权限模型 | **不加组、不把桌宠整体提权**。改为**按需 UAC 独立助手**（随包 `resources/fps-helper/`）。**模型是**：设置页给出一个明确的「授权本次采集」操作 → 主进程先弹自己的确认 → 用户确认后才 `runas` 拉起助手读 ETW。授权在**本次 FPS 明确开启期间**有效，关功能 / 退出桌宠即退出助手，**不保留跨重启权限** |
| 持久化 | **不持久化"已获权限"**：磁盘上的 `island_metrics` / `game_fps_*` 只表达功能意愿，**不构成授权**；授权是当前进程实例/会话内的短期状态，去重、可取消，旧磁盘消息不得启动授权 |
| 哪些路径不许弹 UAC | 开关、开机恢复、切游戏目标、隐藏/显示、暂停恢复、重试退避**一律不弹**；只有用户点那一个操作才弹。用户在 UAC 上点"否"= 取消，**不重试、不循环弹窗**，等待再次点击 |
| 依赖与恢复 | 未授权时 `session_factory` 抛异常、卡片写**「需要授权」**（不摆假数字、不显示 0）；权限类失败仍是**终态不自动重试**。已经在 `Performance Log Users` 组里、普通权限就能采的机器**不经 UAC**（不强制提权） |
| 必须如实说的常驻事实 | 授权期间助手是**一个常驻进程**（暂停采集时也在，只停 ETW 与后端）。设置页文案**不许**写"零开销 / 零进程" |
| 代码状态（**接线已完成 ≠ 权限已验证**） | 传输层（`pet/fps_elevation_transport.py`：授权控制器 / 状态 / 取消 / 去重 / 会话适配）与请求线（`pet/fps_authorization.py`：主进程 `QLocalServer` 服务 + 设置进程异步客户端 + 主进程真确认框 + "已授权才走提权助手"的分发）都已实现并有独立测试；**设置页接线已完成**——灵动岛页帧率段下两行：只读状态行 `game_fps_authorization` + 动作行 `game_fps_authorize`（按钮「授权本次采集…」），点它只向主进程发一条本机请求、由**主进程**弹确认框，状态每 2 秒轮询一次且**只在帧率段开着时**跑。**两行不是设置项**：没有配置键、不写盘，"不持久化已获权限"因此在设置面也成立。指标行那句"首次使用可能需要在系统里授予相应权限"**保留**——普通权限机器（已在 `Performance Log Users` 组里）本来就照常出读数、不必授权。**仍未验**：真实 UAC 提权、真实 ETW 会话、任何真实帧读数（本机从未执行过 `runas`）。取证见 [`PR-REPORT-GAME-FPS-2026-10-11.md`](history/PR-REPORT-GAME-FPS-2026-10-11.md) §十 |
| 边界 | 助手是本地构建的**未签名**候选（UAC 显示未知发布者）；**真实 UAC 提权、ETW 采集与任何真实帧读数本机均未验证**。打包侧三道校验与这一处边界见 [`ONEDIR_PACKAGING.md`](ONEDIR_PACKAGING.md)「按需 UAC 采集助手」、[`PR-REPORT-GAME-FPS-2026-10-11.md`](history/PR-REPORT-GAME-FPS-2026-10-11.md) §九 |

### 2026-10-11 — 游戏帧率段：`island_metrics` 新增 `fps` 成员 + 2 个进程级目标键

本刀**新增 1 个岛指标成员与 2 个持久设置键**（3 行设置：1 个指标开关 + 2 个跟随设置），
**不动**任何既有键的默认值、归属与迁移。后端来自官方 PresentMon 独立程序（随 Windows
包分发，见 [`ONEDIR_PACKAGING.md`](ONEDIR_PACKAGING.md) 的「随包分发的第三方二进制」）。

| 项 | 本刀口径 |
|---|---|
| 新增键 | `game_fps_target_mode`（枚举 `foreground`（默认）/ `process`）与 `game_fps_process`（默认空）。**都是进程级（全局）键**：不在 `PER_SLOT_SETTING_KEYS` 里，岛与采集链路一律读主配置；子宠页由设置进程的配置路由直写主配置（`settings_slot_config` 的 2026-10-09 口径），**因此不置灰**——这次没有"改了等于没改"的行 |
| `game_fps_process` 的准入形态 | 只存**一个纯 exe 名**（如 `game.exe`）。归一化四步且幂等（取最后一段路径 → 只取第一个空白段 → 剥引号并从首个非法字符处截断 → 限长 120）：路径分隔符、空白、引号与命令元字符（分号 / 与号 / 竖线 / 美元符 / 反引号 / 尖括号 / `^` / `%` / `*` / `?` / 冒号）全部不合法。这是**安全契约**而非排版洁癖——该值只与进程镜像名比对，**永不拼进命令行、永不 shell、永不作为程序启动**；空 = 没有指定（不是"随便挑一个帧率最高的程序"，设置页文案明说） |
| 新指标成员 | `island_metrics` 的 `fps`（行键 `island_fps`，label「灵动岛指标 · 游戏帧率」）。**默认关**（`island_metrics` 出厂仍是空列表）——升级用户不会突然多出一段；开启才启动采集，关闭/折叠/隐藏/退出都停 |
| 归属 | 「灵动岛」页 → 「桌面组件」组，与其它内置指标行**同层级、同风格、同可见性依赖**（同一个 `SettingRow` 装配、同一个「灵动岛指标 ·」前缀、同一套 island_on × info_on 门）。两行跟随设置只在帧率段开启时显示（与「延迟探测间隔」跟网络开关同规） |
| 依赖与恢复 | 依赖链：岛可见 × 信息槽开 × 帧率段勾选 → 才采集。能力缺失（非 Windows / 内置采集程序不在）→ 段**不占位**、卡片写原因；权限被拒 → 卡片写真实原因（不拿假读数顶上），且**权限类失败是终态不重试**（显式重开或改设置才重试），失败路径不新增阻塞 |
| 契约完整性 | 平台差异（仅 Windows，其余平台保持行 + 说明「不支持」，不隐藏）、保存时机（随设置窗关闭的既有写回，不新增路径）、迁移（两个键都是**新键**：老配置没有它们 → 取默认，出厂默认与重置共用 `Config._initial_data()`，没有第二份真值）、搜索别名（`帧数` → `island_fps`；关键词 FPS/fps/帧率/帧数 四条实测命中）、默认值标记（`island_fps` 进 `NO_DEFAULT_ROWS`——它是 `island_metrics` 的**列表成员**，没有单一标量默认值，与另四个岛指标行同归类） |
| 文案纪律 | 三行都写明"这是游戏的 Present 帧率、不是桌宠动画帧率、不是显卡占用推算"，并如实写"首次使用可能需要在系统里授予权限""有一定开销（多少以实机测量为准）"——**不承诺零开销**，不把未授权的机器说成"暂时没有数据" |

准出对应：

1. **契约**：键、默认值、归属、依赖、平台可见性、失败路径逐条见上表；两个键都是新键，
   无旧键/旧入口/旧别名迁移；默认关 + 默认空目标 ⇒ 存量用户行为逐位不变。
2. **TDD**：`tests/test_settings_game_fps.py`（606 行）在**公开 seam**（真实
   `ModernSettingsDialog` + 真实 `Config`）上覆盖配置准入（`fps` 成员、枚举归一、
   纯 exe 名归一含路径/参数/引号/元字符/限长/幂等、reload 与 `set()` 往返、出厂默认
   与重置）与设置页（三行存在与文案口径、下模式启用态、岛 × 信息槽 × 帧率三条依赖
   显隐、保存写回保既有指标序 + fps 追尾、搜索四词、默认值标记与单项重置、子宠页
   可编辑且落主配置、窄窗与放大字体布局）；配套快照文件同步更新
   （`tests/test_settings_default_marks.py` 的 `NO_DEFAULT_ROWS`、
   `tests/test_settings_copy_lint.py` 的 `island_fps` 白名单）。后端与岛侧的用例见
   `.scratch/product-game-fps-20261011/HANDOFF.md`。
3. **布局与可访问性**：真实 `windows` 平台插件（**不是 offscreen**）下四种组合实测
   （900×760 明色 foreground、900×760 明色 process、1200×820 暗色 process、
   720×560 暗色 + 1.5 倍字体），几何断言全过（行不越出视口、滚到底后可见、
   程序名输入框装得下自己的内容、标签说明无纵向裁切）；证据脚本
   `.scratch/game-fps/real_plugin_layout_probe.py`，截图
   `.scratch/game-fps/settings_capture.py` → `.scratch/game-fps/shots/*.png`（四张）。
   下拉与输入框宽度按字体度量给最小宽度，窄窗由 `SettingRow` 的响应式换行接管。
4. **跨平台**：产品代码无新平台分支（判据是 `sys.platform`，已有的能力判定路径）；
   非 Windows 上**保留行并说明原因**（"只在 Windows 上有这条采集能力"），不隐藏、
   不假装支持。真实 GUI 验收仅本机 Windows，macOS / Linux 未跑（不推断）。
5. **视觉与文档**：本记录即变更记录；`ONEDIR_PACKAGING.md`（后端随包与两道构建门）、
   `THIRD_PARTY_NOTICES.md` 第 6 节（MIT 许可随包）、`docs/INDEX.md` 与
   `docs/PR-REPORT-GAME-FPS-2026-10-11.md`（本次交付证据）同步；`CONTEXT.md`
   无新概念需要登记（"Present 帧率"的口径写在 `pet/game_fps.py` 与设置页文案里）。

### 2026-10-10 — 终审修复批：全局 reset 入口 / 开机自启权限 / 死开关退役

本刀**删除 1 个持久设置的可见入口**、**摘除 1 处置灰**、**新增 2 个命令类入口**，
没有新增设置键、没有改默认值/归属/依赖/迁移。

| 项 | 本刀口径 |
|---|---|
| 全局 reset 无 UI 可达 | 设置页所有产品入口都带 `--instance slot-N`（含 slot0），侧栏原先只有一个「恢复默认设置…」按钮 → 走 `SlotRoutedConfig.reset_to_defaults`（本宠），而**已经在实现里活着的全局 reset 在产品 UI 上完全不可达**（只有手工命令行 `--settings` 能到）。修法：slot 页侧栏给出**两个动作**——「恢复默认设置…」（本宠，原按钮与文案逐字不变）与新增「恢复全局默认…」；全局动作落在 `settings_slot_config.global_config_of(config)`（= 路由视图背后的那份 `config.json`，显式全局身份，**不新建第三个 Config 实例**），文案复用既有的 `RESET_HEADLINE / RESET_KEPT / RESET_BODY`。作用域由 `resolve_reset_scope(host, scope)` 显式传递（缺省仍按配置面判，兼容既有调用面） |
| 「开机自启」在 slot0/子宠页被误禁 | 旧判据 `if config.instance_id` 在 slot0 拿到显式身份（`slot-0`）后把**主宠自己的页面**也禁掉，tooltip 还写「仅主桌宠可设置」→ 指向用户正站着的地方。修法：判据退场，控件在任意宠的页面都可编辑，tooltip 与行说明改为一句话讲清作用域（「影响所有桌宠：系统登录项只有一份。」/行 hint「（影响所有桌宠）」）。`sync_system_autostart` 只在**全局**作用域收敛 OS 登录项（本宠作用域一个全局键都没重置，去写 OS 就是把用户没改过的登录项改掉） |
| 「一键退出子肥鱼」静默 no-op | 这是**全局**动作，但写者按身份字符串真值回填 target：slot0 的 `slot-0` → `target=0`，而两个消费者都把非 `None` target 当**子槽**去 `_spawned` 里找（主 sprite 不在其中）→ 点了没反应。修法：新增 `settings_slot_config.is_main_identity(instance_id)`（判据 = slot 号，与 `app.py` 的 `slot_id in (None, 0)` 同源），主身份 → `target=None`（全部）、子宠 → 该子槽；按钮的 enable 判据同源（主宠页可用，子宠页置灰 + 指向托盘的真实可达提示） |
| 死开关退役 | `spawn_inherit_dynamic_island`（「生小肥鱼继承灵动岛」）在设置页可编辑、写主配置，但**唯一行为读点** `slot_manager.seed_slot_config_from_main` 生产 0 调用点，新 spawn 只拷 `PER_PET_SETTING_KEYS`（不含该键），岛本身是进程级单例读主配置 → 开关两态在运行期没有任何差别。整块退役：控件创建、设置行、保存写回、域 claim 四处一并删除；**键本身的清洗/出厂默认保留**（旧键按迁移纪律读入即弃，不新增第三份真值，`Config` 一处未动） |
| 文案与实现相反 | 「一键退出子肥鱼」行说明写「并删除它们的配置、会话与待办数据」，实现保留（`_remove_spawned_sprite` / `clear_spawned_pets` 只出活跃清单）→ 改为「它们的档案、设置、会话与待办数据全部保留，随时可以再生成」；「播放速率」行写「控制所有桌宠动画的播放速度」，而 `playback_speed` 在 `PER_PET_SETTING_KEYS` 内且不在窗口级集合里 → 改为每宠口径 |
| 设置进程消费端 | 两个消费者（`overlay_shell._consume_settings_command`、`app._consume_settings_command`）语义**不改**：`target=None` 本就是"全部子肥鱼"。捕获模式下静默无效是**有意行为**（legacy 拓扑没有子宠可退，见 `PR-REPORT-STREAM-CAPTURE-PHASE-A-2026-10-07.md`），本刀未动 |

准出对应：

1. **契约**：删除的键 `spawn_inherit_dynamic_island` 的去向已写明（读入即弃、清洗与
   出厂默认保留、不再有 UI 与写回）；新增的两个入口是**命令**（本文准入清单明确排除
   命令类进入设置行，它们与「保存并退出」同区的侧栏按钮）；无新键、无默认值/归属/迁移
   变更；失败路径不新增（全局 reset 失败仍弹告警且不关窗）。
2. **TDD**：`tests/test_settings_reset_defaults.py` 新增 3 例（两个作用域都在、全局动作
   真的重置全局面且不动每宠档案/活跃集合/凭据、本宠动作不吃全局）+ 改造 2 例（OS 收敛
   只在全局作用域）；`tests/test_settings_subslot_autostart.py` 重写为「任意宠都可编辑
   + 作用域明示 + 子宠页保存落主配置」；`tests/test_settings_and_resources.py` 新增
   `target=None`（含 `slot-0` 身份）、子宠页提示可达、行文案不承诺删除三例；
   `tests/test_settings_pet_tabs.py` 的标签行表随删除同步。先红后绿证据在
   `.scratch/product-final-fix-product-wiring-20261010/`。
3. **布局与可访问性**：slot 页侧栏多一个同风格按钮（无新增控件类型、无新增 QSS）；
   行序只少了被删的那一行；置灰摘除只影响 `setEnabled` 与 tooltip。
4. **跨平台**：无新平台分支（判据只读身份与配置面）。
5. **视觉与文档**：本记录即变更记录。

### 2026-10-10 — 第三方灵动岛组件：设置页组件行 + 配置准入的声明源

- **新增的不是新设置项，而是既有项 `island_metrics` 的行集合**：声明清单里有哪些组件，
  设置页「桌面组件 → 灵动岛指标」就多几行（与内置段行**同层级、同风格、同可见性依赖**：
  同一个 `SettingRow` 装配、同一个「灵动岛指标 ·」前缀、同一套 island_on × info_on 门）。
  勾选/保存仍写同一个 `island_metrics` 列表，顺序规则不变（已有且仍勾的按原序在前，
  新勾的按典范序追尾；典范序 = 内置段 + 组件按清单扫描序）。
- **准入的真源是声明清单**（`pet/island_extension_host.py` 读出的静态 JSON metadata），
  **不是运行期注册表**：主进程与独立设置进程读同一份，所以"设置进程保存一次就把用户的
  组件偏好清掉"这类跨进程分歧不可能发生（准入不看"谁在本进程注册过"）。
- **行只读静态 metadata**：设置页不 import 任何组件代码（provider），所以组件是"暂缺
  文件"还是"文件坏了"在设置页上都只是文案差别，不存在执行第三方代码的窗口。
- **停用 / 暂缺 / 卸载三态**：停用 = 取消勾选（保留声明与偏好、不采样、不撤阈值）；
  暂缺 = 清单在而 provider 文件不在（**行照旧可勾**，hint 写明"这份偏好会保留，但当前
  不采样也不在岛上显示"）；卸载 = 删组件目录（行消失、阈值随声明撤回）。
- **准出对应**：1）契约——无新键、无默认值/归属/迁移变更；组件的 label/hint 来自组件
  自己的声明（`label` / `source` / `provider`），失败路径不新增。2）TDD——
  `tests/test_island_extension_chain.py` 覆盖行存在与 label 口径、勾选保存、重启读回、
  与内置行的先后序、停用不撤阈值、跨进程设置路径只读不执行（独立解释器）；
  全部先红后绿（隔离副本消融证据在 `_plan` 外的本地 `.scratch/`）。3）布局与可访问性——
  无新增控件类型、无新增 QSS、无行序变化（组件行追加在内置行之后，无组件时设置页
  与从前逐像素相同）。4）跨平台——无新平台分支（目录与 JSON 都是标准库）。
  5）本记录即变更记录。

### 2026-10-10 — 固定身份与唯一配置归属

- 所有拓扑的 `slot-0..128` 设置/运行配置使用 `SlotRoutedConfig`：每宠偏好、位置与朝向只写对应 `config-slot-N.json`，全局功能只写 `config.json`；显式空身份恒为global。raw slot Config整表保存拒绝。
- slot0迁移先备份、纯快照迁移清洗抽档案、验证既有目标后清源；跨文件非事务，失败可重跑且坏目标不清源。旧dirty global不能把每宠键写回。
- 本宠reset保位置、身份、active与共享历史；global reset不写任何profile/几何/active，AI密钥保留。profile代次侧车的pending reset阻普通旧写，新reader也不得越过partial；显式reset可恢复。
- 碰撞world四参数仍全局消费，本批不移键、不改求解。没有新增设置键或第三真值。
- 当前证据见本地 `.scratch/product-slot0-implementation-20261010/`：作用域/迁移/旧token/reset/三档案恢复/捕获/菜单派发相关用例；真实GUI、全量、性能与最终产品双审尚未进行，不以offscreen代替这些门。

### 2026-10-09 — 子宠设置页的配置读写路由（架构级死开关修复）

本刀**不新增、不改动、不移除任何设置项**：配置键、默认值、归属、依赖与迁移零改动；
改的是**保存语义与置灰可见性**（本文适用范围里的「保存语义」与「平台可见性」中的
身份可见性）。键集、行键、搜索索引、默认值标记表一个都没动。

| 项 | 本刀口径 |
|---|---|
| 问题 | overlay 拓扑下右键子宠 → 桌宠设置跑在独立设置进程里（`--instance slot-N` → 读写 `config-slot-N.json`），而运行期只有 `PER_SLOT_SETTING_KEYS` 的键逐宠取源（`overlay_shell._SpriteConfig.get`），**其余键一律读主配置**。于是子宠页上「语音报时 / 节日 / 待办 / 灵动岛 / 菜单外观 / 窗口级 7 键 …」约百行：保存成功、回显正确、运行期零效果。窗口级 7 行还标着「（对所有桌宠生效）」——实际对所有桌宠都不生效 |
| 修法 | 设置进程的配置面按 key 分流（新增 `pet/settings_slot_config.py`）：分流键 → slot 文件，写走既有 `overlay_spawn_state.write_slot_setting` 的原子单键写（保留 `user_customized` 语义）；其余键 → 主 `config.json`，落盘遵守 **reload → set → save**（`Config.save` 是整表写，不先重读会盖回主进程/托盘的并发改动）。装配点是 `ModernSettingsDialog.__init__` 的配置入口（控件从配置构造，路由必须在构造前就位，否则初值仍来自 slot 文件的无效快照） |
| 分流范围 | 仅 **overlay 拓扑下的 slot 身份**。主宠设置进程（无 `--instance`）与 legacy 单窗（含捕获模式）原样返回同一个配置对象、行为逐位不变——legacy 里那只宠读的就是自己那份 `config-slot-N.json` 的**全部**键，分流反而会让它的设置失效 |
| 键集单一来源 | `PER_SLOT_SETTING_KEYS` 从 `overlay_shell.py` 挪进零 Qt 的 `overlay_spawn_state.py`（独立设置进程禁止导入 overlay_shell：会连带素材库/ffmpeg/托盘），壳侧改为引用它；`tests/test_settings_slot_config_route.py` 用 `is` 钉住两侧是同一对象。分流键集 = 该集合 ∪ `{"collision_enabled"}`（它有专属逐宠读点 `read_slot_collision_enabled`，写主配置既改不动这只宠也会改掉别的宠的继承值） |
| 恢复默认 | `SlotRoutedConfig.reset_to_defaults` 只重置 slot 身份文件，**主配置一个键都不碰**。未闸住时 `Config.reset_to_defaults` 的整表语义会打到所有桌宠共用的主配置上（消融实测：`pet_opacity` 66→100、`voice_chime_enabled` True→False） |
| 置灰摘除 | 原先因「改了等于没改」置灰的 7 处恢复可用（清单见下）；`settings_widgets.mark_main_pet_only` / `MAIN_PET_ONLY_TOOLTIP` 随之无消费者，整块删除。**仍在置灰**（理由与本问题不同）：开机自启（OS 登录项，`settings_pet_controls`——**2026-10-10 已改**：任意宠可编辑 + 行内明示"影响所有桌宠"，见本文件最上面那条记录）、直播捕获兼容（拓扑输入 + 捕获模式下 spawn 入口本就拒绝，`tests/test_stream_capture_copy.py` 另钉）、harness 的 desktop 平台项 |
| 窗口级 7 行 | 「（对所有桌宠生效）」标注保留——路由接通后它变成真话 |
| 不做 | 不改 `PER_SLOT_SETTING_KEYS` 内容、不改 slot 迁移/落种逻辑、不改 `settings.lock` 机制、不改 `collision_enabled` 的专属读点、不给分支加设置项 |

置灰摘除清单（每组同一句理由：进程级键 + 子宠页曾写 slot 文件 + 运行期只读主配置）：

| 位置 | 键 |
|---|---|
| `settings_music.py` 播放器路径两行 + 「自动检测」按钮 | `music_player_paths`（右键菜单与 `music_players` 读主配置） |
| `settings_music.py` 浏览器媒体会话 | `music_browser_media_enabled`（歌词源解析读主配置） |
| `settings_music.py` foobar 两行 | `foobar_lyrics_enabled` / `foobar_title_format`（歌词源解析读主配置） |
| `settings_network.py` 指标四开关 + 探测间隔 + 菜单入口 | `island_metrics` / `network_probe_interval_seconds` / `network_info_menu_enabled`（采样器/岛/右键菜单读主配置） |
| `settings_quiet.py` 免打扰两行 | `quiet_minutes_default` / `quiet_also_on_fullscreen`（右键菜单命令、全屏联动、托盘读主配置） |
| `settings_weather.py` 天气三行 | `weather_enabled` / `weather_city` / `weather_city_list`（右键菜单与「查看天气」读主配置） |
| `modern_settings_dialog.py` harness 自启开关 + 目标下拉 | `harness_autostart` / `harness_launch_target`（服务拉起读主配置） |

准出对应：

1. **契约**：无键/默认值/归属/依赖/迁移变更；搜索索引、行键、默认值标记覆盖率与
   页内分组一字未改。失败路径不新增：保存失败时的报错路径仍是设置进程启动时那份
   slot 文件路径（两份文件同目录，未变）。
2. **TDD**：新增 `tests/test_settings_slot_config_route.py` 11 例（保存路由、per-slot
   键不污染主配置、初值路由、恢复默认只碰 slot 文件、reload-merge 并发纪律、主身份/
   legacy/非 slot 身份不分流、键集单一来源、harness 置灰摘除）；4 个既有文件的置灰
   用例改为「可编辑 + 值落主配置」的契约（`test_music_player_settings.py` 3 例、
   `test_quiet_mode.py`、`test_weather_settings.py`、`test_settings_network.py` 2 例）。
   三组消融（撤分流 / 撤恢复默认闸 / 撤落盘前重读）各自令对应用例变红，先红后绿证据
   在案。
3. **布局与可访问性**：无新增控件、无新增 QSS、无行序变化；摘除置灰只影响
   `setEnabled` 与 tooltip（子宠页这些行现在与主宠页同态）。
4. **跨平台**：产品代码无新平台分支（路由只判拓扑与身份）；真实 GUI 验收仅本机
   Windows（离屏平台 + 真实控件与真实配置文件断言），macOS / Linux 未跑（不推断）。
5. **视觉与文档**：本记录即变更记录；`mark_main_pet_only` 的删除与仍在置灰的两处
   已在上表登记。

### 2026-10-08 — 右键菜单模板键退役（`context_menu_template`，唯一设置项删除）

旧版扁平右键菜单全量退役 ⇒ 唯一在设置页表达它的持久设置 `context_menu_template`
（行键 `menu_template`，标题「菜单版本（新版 / 旧版）」）失去唯一消费者，整键删除。
这是本文适用范围里的**删除持久设置 + 删除设置行**，逐项记录。

| 项 | 本刀口径 |
|---|---|
| 准入复核 | 删除不新增准入；被删项本身也不再满足准入第 5 条（产品无法可靠自动推断已被"只剩一套菜单"的事实取代） |
| 键与去向 | `context_menu_template` 从 `Config._initial_data()`、reload 白名单、`_normalize_pet_settings()`、设置页控件与保存回写、默认值标记表、搜索别名表一处不剩。**旧 key 有明确去向**：`Config._migrate_menu_template_config()` 在读盘路径读旧值 → 记一次 info → 丢弃（同 `decode_broker_enabled` 先例），不报错、不回退、不写回；主配置与每个 slot 配置走同一条构造路径 |
| 旧入口去向 | 菜单里的「切换到新版菜单 / 切换回旧版菜单」项随旧版菜单删除（`add_template_switch` 无消费者）；「AI 设置」按 Q6/Q7 既定决定保持并入「桌宠设置 → AI 与对话」，不复活独立快捷入口 |
| 搜索别名 | 「菜单模式」→ `menu_template` 的别名删除：该行已不存在，别名留着只会空转。搜「菜单模式 / 旧版菜单 / 切换菜单」自此 0 候选（不是没搜到） |
| 恢复路径 | 无需恢复：菜单恒为现代树，无失败分支；设置页其余行不受影响 |
| 平台 | 无平台分支（该键与平台无关） |
| 不适用 | 新增设置项、披露层级、capability matrix、预览——本刀没有对应改动 |

准出对应：

1. **契约**：键/默认值/归属/依赖变更见上表；旧 key、旧入口、旧搜索别名逐条有去向（本文「准出」第 1 条）。
2. **TDD**：`tests/test_config_schema.py` 新增 4 例（主配置静默丢弃 + 不写回 + slot 配置丢弃 + 磁盘上键消失），
   先红后绿；`tests/test_menu_layout.py` 把"切到旧版并落盘"的旧用例改为"设置页不再有菜单版本控件、
   保存不再写回该键"；`tests/test_architecture.py` 增加"退役键只许出现在迁移函数里"的守卫
   （实现前它准确指向 `modern_settings_dialog.py:916/2367` 与 `settings_default_marks.py:89` 三处残留）。
3. **布局与可访问性**：删除一行（含其下拉）后「菜单」域仍只有「内容与布局」一组，行序与
   搜索索引、默认值标记覆盖率快照同步更新；无新增控件、无新 QSS。
4. **跨平台**：无平台分支；真实 GUI 验收仅本机 Windows（截图为程序化断言替代，见 PR 报告）。
5. **视觉与文档**：本记录即变更记录；README 的三处「一键回到旧版」表述已更正；
   Q6/Q7 规划书的迁移条目已勾掉；`CONTEXT.md` 未提及菜单模板键，无需更新。

### 2026-10-08 — 设置页第三刀：默认值呈现 + 单项重置（纯呈现层）

本刀**不新增、不改动、不移除任何设置项**：配置键、默认值、归属、依赖与保存语义零改动，
因此「准入」6 条不需要重新逐条论证；改的是设置页交互（本文适用范围里的「修改设置页布局、
保存语义」），按「准出」逐项记录。设计口径：`.scratch/SETTINGS-UI-DESIGN-K3-20261007.md`
§五第三刀（≤ +150 行）。

| 项 | 本刀口径 |
|---|---|
| 判定 | 行当前值 ≠ `Config` 出厂默认 → 该行进入「已修改」态（标记 + 默认值小字 + 重置入口）；默认态三者全不呈现 |
| 默认值来源 | `Config._initial_data()`（唯一真相源）。新增 `pet/settings_default_marks.py` 只登记「行 → 配置键路径」，**一个默认值都不写**；对账用例见 `tests/test_settings_default_marks.py` |
| 覆盖 | 四类控件（ToggleSwitch / ModernSelect / BrowserSpinBox / QLineEdit）共 136 行中的 120 行有可比默认值；其余 16 行（AI 服务商逐条目字段、`island_metrics` 列表成员、台词编辑层记忆）没有单一默认值 ⇒ 不显示标记，清单钉在测试快照 `NO_DEFAULT_ROWS` |
| 单项重置 | 只把控件值设回默认；落盘时机跟着**该行自己的保存语义**走——即时生效型开关（`click_sound_enabled` / `agent_link.sound_enabled`，控件 `toggled` 已直连宿主的 `_apply_*_enabled_now`）改一下就写盘，其余行随设置窗关闭的既有 `_write_config` 写回（`closeEvent` / Esc 也写）；本刀不新增写回路径、不绕过保存流；不弹确认框（代价低、可再改回）。全量「恢复默认设置…」流程未动 |
| 禁改项 | 子宠页的进程级 / `mark_main_pet_only` 行照旧置灰，且不给重置入口；依赖隐藏行不显示标记（可见性由 Qt 传播，不做额外记账） |
| 不做 | 四类之外的控件（QDoubleSpinBox / QComboBox / 颜色与路径选择器 / 复合控件）整行不参与，既不显示标记也不报错；未纳入的行等于「没有可比默认值」，不视为漏改 |
| 不适用 | 新增设置项、迁移、平台 capability matrix、披露层级——本刀没有对应改动 |

准出对应：

1. **契约**：无键/默认值/归属/依赖变更；失败路径不涉及（标记只是呈现，重置仍受既有保存与校验约束）。
2. **TDD**：新增 `tests/test_settings_default_marks.py` 13 例（默认态无标记、三类控件 + QLineEdit 的标记与默认值文本、单项重置不写盘、保存 round trip、子宠页禁改项、依赖隐藏行、无默认值行不报错、覆盖率快照、布局与可访问性、无 chat 打包变体、映射表只登记路径、默认值来源护栏）；关闭本功能的消融实验下 10/13 变红（剩下 3 例是表结构与默认值来源的护栏，不依赖接线）。
3. **布局与可访问性**：三档宽度（720 / 900 / 1200）+ 真实 Windows GUI（`windows` 平台插件、SF Pro Text 13px）实测——标记与重置按钮都在行内、不与控件重叠、行高按新增一行文本增高；重置按钮有 `accessibleName`（含行标题）与键盘焦点。明暗主题复用既有 `settingHint` / `QPushButton` 令牌，无新增 QSS 面。
4. **跨平台**：无平台分支（四类控件的判定与 `Config` 默认值跨平台同源）；真实 GUI 验收仅本机 Windows，macOS / Linux 未跑（不推断）。
5. **视觉与文档**：本记录即变更记录；代表截图未产出（本会话无图像复核手段，改用程序化几何断言 + 真实 GUI 实测数字，见第 3 条）；未改 Shared UX Contract / Settings System / Menu Action Model，`CONTEXT.md` 无需更新。

补记（终审修复批，同日）：本刀有两处表述与现实不符，按现实更正，行为零改动——① 单项重置的落盘时机改为如实表述（见上表「单项重置」行）：即时生效型开关重置后立即写盘，其余随设置窗关闭写回；`pet/settings_widgets.py` 的按钮 tooltip 与 `pet/settings_default_marks.py` 的模块 docstring 同步更正。② macOS 专属行「显示 Dock 图标」原缺默认值映射（行键 `dock_icon` ≠ 配置键 `show_dock_icon`）：macOS 上该行既不出「已修改」标记也不能改回默认，且覆盖率快照必红；映射已补，并加了一条 darwin 模拟下的快照用例（`tests/test_settings_default_marks.py::test_macos_only_rows_align_with_the_same_snapshot`）。

### 2026-10-08 — 设置页第四刀：搜索增强（折叠组标题 + 口语别名入索引，纯呈现层）

本刀**不新增、不改动、不移除任何设置项**：配置键、默认值、归属、依赖与保存语义零改动；
改的是设置页搜索的候选集装配（本文适用范围里的「修改设置页布局、保存语义」中的交互面），
按「准出」逐项记录。设计口径：第一刀遗留（搜「启动项」0 命中）+ `.scratch/SETTINGS-UI-DESIGN-K3-20261007.md` §五第四刀。

| 项 | 本刀口径 |
|---|---|
| 折叠组标题入索引 | 只认可折叠组（`SettingsSection(advanced=True)` 与 `CollapsibleGroup`）；普通小标题不入（本就在首屏可见，纳入只会灌水）。命中组标题 = 该组**全部行**入候选，展开/切标签沿用既有祖先链机制 |
| 口语别名 | 人工策展小表（`pet/settings_search.py::ROW_ALIASES`，7 条），每条有「真实用户会这么说」的理由；命中方向只认「别名 ⊂ 查询」。已考察并有意不收：穿透/唱歌/歌词/背景/提示音（关键词已覆盖，加了空转）、恢复默认（落点是侧栏按钮不是设置行，测试钉住 0 命中防误判） |
| 次序与去重 | 关键词 → 组标题 → 别名，跨源去重保序；关键词永远排最前 ⇒ 既有首次命中/域跳转/页内标签切换与改动前逐位一致（9 个查询实测首命中全同） |
| 依赖语义 | 依赖隐藏行「不改配置只给说明」的语义不变（「网络延迟检测」命中仍给「需先开启」说明，实测） |
| 不做 | 拼音/分词引擎、新依赖、候选集纳入非 SettingRow 元素（侧栏按钮等） |

准出对应：

1. **契约**：无键/默认值/归属/依赖变更；本模块不读配置（只读行文案与控件归属）。
2. **TDD**：新增 `tests/test_settings_search_aliases.py` 13 例（组标题命中高级组/折叠框、口语别名、去重计数、无义词回归、既有搜索回归含回车遍历、no-chat 变体、缓存语义）；消融（撤模块+还原内联）下 11/13 变红，先红后绿证据在案。
3. **布局与可访问性**：候选集装配不改变任何行的呈现；状态行/计数语义不变。
4. **跨平台**：无平台分支；真实 GUI 验收仅本机 Windows，macOS / Linux 未跑（不推断）。
5. **视觉与文档**：本记录即变更记录；搜索性能净增约 1.0 ms/击键（memo 后 1.73 ms/次，221 行，实测）；`CONTEXT.md` 无需更新。

### 2026-10-08 — 设置页第五刀：按区直找（恢复子分区 + 页内跳转条 + 组描述 + 视觉层级，纯呈现层）

本刀**不新增、不改动、不移除任何设置项**：配置键、默认值、归属、依赖与保存语义零改动，
**行键一个都没动**；改的是设置页的布局、分组呈现与行措辞（本文适用范围里的「修改设置页
布局」）。分支 `feature/settings-ux-polish`，三个提交各自独立可回滚。

| 项 | 本刀口径 |
|---|---|
| 恢复被压平的子分区 | 域装配原先把旧页的行用 `findChildren` 整表捞出来塞进单张卡片，旧页的子分区就此消失。主动识屏 15 行拆回 4 组（开关与节奏 2 / 什么时候看 4 / 看哪些软件 3 / 细调（高级）6）、语音报时 12 行拆 3 组（何时报 3 / 用什么声音 4 / 说什么 5）、节日提醒 12 行拆 3 组（开关 5 / 时间 3 / 文案 4）；组名带页名前缀。行键、行序与域归属一字未改，只换容器 |
| 自动化与联动重排 | 顶层顺序 = `page_content` 装配表顺序：待办提醒 → 免打扰 → 主动识屏四组 → 消费统计 → Agent 联动（折叠）→ 文案风格与模板 → 自定义台词（折叠）。删掉 `insertWidget(0/1)` 倒插逻辑；`page_content` 最小扩展为可接收已构造好的 QWidget（折叠框） |
| 桌面胶囊 | 「桌面胶囊（灵动岛）」的压平是 2026-09-17 定稿口径，本刀**不动**（只有探测间隔另立高级组） |
| 页内跳转条 | 页头标题下一排 chip（`QPushButton#settingsPageAnchor`），一格一个可见分区；当前页 / 当前标签 ≥4 个区才显示（实测：AI 与对话 7、自动化与联动 10、语音 6、桌宠·动作与碰撞 6 出现；常规 / 互动 / 菜单 / 桌面组件 / 文件识别 / 更新 不出现）。点击把该区**顶到视口上沿**（留 8px，不用 `ensureWidgetVisible`——长卡片里它等于没跳）；目标是高级组或折叠框时先展开再滚（口径同搜索命中）。整组被前置开关隐藏时 chip 同步隐藏；页内标签切换时按当前标签重建（`SettingsTabContainer` 新增 `currentKeyChanged` 信号） |
| 组描述 | `SettingsSection` / `CollapsibleGroup` 新增 `description` 与 `set_description()`：组标题下一句人话（`QLabel#sectionDescription`，12px），**高级组收起时也显示**。文案表 `SECTION_GUIDE` 覆盖全部 49 个可见组；「更新」域是命令/状态面板，没有任何分区，故无描述 |
| 行标题重写 | 14 行只改措辞、行键不动（如「质量倍率」→「体重倍率」、「dry-run 验证模式」→「试运行（只记日志、不花钱）」）；旧说法补进 `settings_search.ROW_ALIASES`（+12 条，表内共 19 条），老用户仍搜得到 |
| 视觉层级 | `QLabel#sectionTitle` 13px→15px/600、上方留 6px；新增 `#sectionDescription` 12px（浅 `#8a8d93` / 深 `#8e8e97`）；`QPushButton#settingsTaskTab` min-height 26→32、padding 0 16px、13px；新增 chip 样式（圆角 12、浅底、hover/focus 2px 蓝描边）。明暗两套 QSS 同步 |
| 不做 | 侧栏 10 域与 `SETTINGS_DOMAIN_NAV` 未动；搜索候选集装配未动；右键菜单里的「dry-run 验证模式」动作文案未动（那是菜单面，另有自己的测试契约） |
| 不适用 | 新增设置项、配置迁移、平台 capability matrix、披露层级——本刀没有对应改动 |

准出对应：

1. **契约**：无键 / 默认值 / 归属 / 依赖变更。行键与域归属是外部契约，逐条由
   `tests/test_settings_page_guide.py` 钉住（拆组前后 15 / 12 / 12 行一个不漏，且没有任何行掉进
   「待分类（开发期）」）。失败路径不涉及：本刀不做写入。
2. **TDD**：新增 `tests/test_settings_page_guide.py` 20 例（布局顺序辅助函数、三处拆组、自动化页顶层顺序、
   跳转条生成/门槛/顶对齐跳转/展开后再滚/跟随隐藏/标签切换重建、720×500 不越界不裁切、
   描述覆盖率守卫、字典无过期键、描述过黑话判据、高级组收起时描述可见、14 行定稿措辞、旧词可搜）。
   消融实验：撤掉批 1 的产品改动 3 例变红；撤掉批 2 的 `install(self)` 接线 9 例变红（20 例中），
   先红后绿在案。
3. **布局与可访问性**：720×500 最小窗口下 chip 不越界（超宽自动换行，实测两行）、组描述不纵向裁切；
   chip 可 Tab 聚焦，accessibleName 为「跳到「X」分区」；主文件行数预算按实测从 2495 校准到 2497
   （只在装配处加了 import 与 `install(self)` 接线，主体全在新模块）。
4. **跨平台**：产品代码无新平台分支（分区遍历、跳转条、描述是同一条 Qt 代码路径），但
   **测试按平台条件分叉**：主动识屏整页与 foobar / 浏览器媒体两行只在 Windows 构造
   （`settings_pet_controls` 的平台闸门），依赖它们的用例改为「按被测对话框实际构造结果
   驱动」（有则验、无则跳过或换一个三平台都有的等效目标），组描述覆盖率与「无过期键」守卫
   只对本平台实际存在的组校验。Ubuntu / macOS 会碰到的平台差异已在
   `sys.platform = "linux"` 的模拟构造（`import pet` 前打补丁，跑真实
   `ModernSettingsDialog`）与同一补丁下的聚焦 pytest 里逐条跑过；真实 GUI 验收仅本机 Windows
   ——`windows` 平台插件实测 sectionTitle 15px/600、sectionDescription 12px `#8a8d93`、任务标签高 34px、
   chip 84×28 且实际渲染底色 `#f0f1f3`（证明 QSS 令牌生效）；macOS 真实机未跑（不推断）。
5. **视觉与文档**：本记录即变更记录；代表性截图在 `.scratch/settings-ux-polish/`（本刀为呈现层改动，
   截图仅供人工复核，未做像素级比对）；未改 Shared UX Contract / Settings System / Menu Action Model，
   `CONTEXT.md` 无需更新。

### 2026-10-17 — 每日一签（PR #290）归位「互动 · 抽签」+ 4 个新键登记

本刀**新增 4 个持久键**（3 个开关 + 1 个运行时状态）与**行归属（IA）**的变更：作者提交
（`1dc37ed2`）曾新增一个只有一组的**一级域「趣味」**（能力域 10 → 11）并为此把侧栏
布局间距 3→0、导航行距 1→0；本轮按本文准入判**不合格**并撤回。签库 48 支、取签确定性、
状态口径、语音播报一条未改。

| 项 | 本刀口径 |
|---|---|
| 新增键 | `divination_enabled`（默认 **开**）/ `divination_speak`（默认关）/ `divination_hint`（默认开）与运行时状态 `divination_state`（默认 `{}`；`{date, quote_id, drawn[≤48], hint_date}`）。**都是全新键**：老配置没有它们 → 取默认；出厂默认与「恢复全局默认」共用 `Config._initial_data()`，没有第二份真值。`divination_state` **没有设置行**——它是状态不是偏好，设置页不读也不写它 |
| 三个开关为什么是**进程级**键 | 签是一天一支的进程级状态（不逐宠）：三个键都不在 `PER_SLOT_SETTING_KEYS`，子宠页改它们由设置进程的配置路由直写主配置（`settings_slot_config`），因此**不置灰**。由 `tests/test_settings_slot_config_route.py` 的 `main_only` 清单与"子宠页保存落主配置"用例钉住 |
| 准入复核（新一级域不合格的三条理由） | ① 本文「准入记录」末段：新增一级能力域须"代表长期独立用户目标、预计包含**至少两个**稳定设置组"——【趣味】只有一个组、四行；② 同一能力域内的**同级任务**适合页内标签（既有先例：菜单域的 菜单编排/快捷启动/外观；互动域的 点击与音效/自言自语/天气）；③ 代价不对称——为在默认 800×560 里多塞第 11 个域，作者把侧栏布局间距与导航行距压到 0，**所有域**的点击目标与呼吸空间一起缩水 |
| 归位落点 | 「互动」域 → 第四个页内标签「抽签」（`settings_interaction.TAB_KEYS/TAB_LABELS` 追加 `("divination","抽签")`）。判据是代码事实：抽签与「天气」同族——"用户主动拉一次、桌宠给一个结果"的互动面；且它的每日提示本来就挂在"点桌宠"这条交互路径上（`divination_hint_on_interaction`）。行与控件仍由 `pet/settings_divination.py` 构建（与 `settings_weather` 同口径），对话框只留一行保存委托 |
| 侧栏间距撤回 | `modern_settings_dialog`：布局间距 **0→3**、导航行距 **0→1**；`settings_widgets.SETTINGS_DOMAIN_NAV` 删掉 `("趣味","play")`（回到 10 个域）；`SIDEBAR_ROW_HEIGHT` 上方那段"要从间距里挤"的注释随之删除。本机实测：800×560 下侧栏余量 **17px**、720×560 同样全落在视口内（探针 `.scratch/divination-pr290/probe_settings_layout.py`，真实 `windows` 插件） |
| 文案去向 | 总开关关掉时那句去处提示 `设置 → 趣味 里打开` → `设置 → 互动 · 抽签 里打开`（用户照着去找，指向已不存在的域就是误导）；`config.py` / `settings_page_guide.py` 里同处注释一并归位；「试听今天的签」行说明里的 Markdown 星号 `**不改签号**` 去掉（Qt 里就是两个字形星号） |
| 搜索 / 默认标记 | 三行行键与顶层配置键同名 → 走 `settings_default_marks` 的"同名回落"路径，进「已修改」标记覆盖面（按钮行「试听」不参与）；搜「抽签」「每日一签」「试听今天的签」都命中，且**自动切到抽签标签**（否则结果在视野外）。两组都有用例 |
| 旁路预合成（与设置无关但同 PR 的通道语义） | `VoiceChimeService.precache()` 的预合成角色与**报时预合成**分家：新增 `AUX_PRECACHE_ROLE`，旁路**不碰**报时那一组 `_precache_slot/_text/_bubble/_path` 占位。理由：两者原共用 `role="precache"`，旁路**失败**会清掉报时**已合好**的占位（到点白等一次冷合成）、**成功**会把 `_precache_path` 覆盖成旁路的 mp3。消融：换回旧实现时本轮 3 条新用例全红 |
| 不做 | 不改签库/取签算法/档位权重/状态形状；不动右键菜单段位与模板；不动「互动」域既有三个标签；不新增任何"预合成管理"通用框架（只要一个角色常量与三处分支） |
| 不适用 | capability matrix（签与平台无关，产品代码无新平台分支）；披露层级（三行都在 primary，无 expert 参数） |

准出对应：

1. **契约**：键、默认值、归属、依赖、保存时机（随设置窗关闭的既有写回，不新增路径）、
   迁移（4 个全新键，无旧键/旧入口/旧别名需要去向）逐条见上表；行键与域归属是外部契约，
   由 `tests/test_menu_layout.py` / `test_settings_pet_tabs.py` / `test_settings_interaction_tabs.py`
   / `test_desktop_pet_features.py` 四处按**实际构造**断言（10 域 + 四标签）。失败路径不新增：
   总开关关掉时点击给一句去处提示且**不写状态**（用例 + 实机各一条）。
2. **TDD**：本轮新增/改造 7 个测试文件（净 +249 / −14）。先红的证据：把
   `pet/voice_chime_service.py` 换回 `HEAD` 版本后，旁路预合成的 3 条新用例**全部失败**
   （两条参数化 + 一条完成路径），恢复后全绿；IA 归位侧的四条新用例在改动前一条都不成立
   （没有「抽签」标签、侧栏间距是 0）。
3. **布局与可访问性**：真实 `windows` 平台插件（非 offscreen）下六档实测——
   800×560 / 720×560 × 明暗两档 + 800×560 @1.5 倍字体：10 个域全部落在侧栏视口内并逐个
   可选中切页、抽签四行不横向裁切、说明文字按 `heightForWidth` 不纵向裁切、滚到底最后一行
   可见（探针脚本见 `.scratch/divination-pr290/probe_settings_layout.py`，六档全过）。
   截图四档（项目自带 `scripts/capture_settings_pages.py --interaction-details`：
   `03-互动-抽签.png` 等）逐张人工复核；1.5 倍字体下窗口最小高度被自身撑到 746px
   （该档不受 800×560 约束），布局同样无裁切。
4. **跨平台**：产品代码无新平台分支（判据是标准库与 Qt 通用控件）；真实 GUI 验收仅本机
   Windows，macOS / Linux 未跑（不推断）。
5. **视觉与文档**：本记录即变更记录；交付证据见
   [`PR-REPORT-DIVINATION-2026-10-17.md`](history/PR-REPORT-DIVINATION-2026-10-17.md)（逐文件说明 /
   离线性能实测 / 实机运行记录）并在 [`INDEX.md`](INDEX.md) 的「PR 报告存档」登记。
   `CONTEXT.md` 无新概念需要登记（「每日一签」的口径写在 `pet/divination.py` 的模块
   docstring 与设置页文案里）。

### 2026-12-18（第六笔）— 设置页/桌宠设置体系重构 + 本地语音转写服务 + 统一模型 API + 报时 TTS 迁移

用户需求：全量重构设置页，消除重复设置/重复入口/职责不清；参考「视频信息提取台」设置页，将模型 API 统一归类、功能设置独立分区；删除重复 Cookie 入口只留扫码登录；修复本地语音转写服务未随包安装/已安装未读；实时语音缺组件时主动弹窗并提供下载/安装按钮；语音报时改用豆包或本地 GPT-SoVITS，不再使用旧 TTS。

| 项 | 口径 |
|---|---|
| 侧栏域 | 新增「模型与 API」（紧随「AI 与对话」，图标 `chat`）：`常规/桌宠/互动/菜单/功能/AI 与对话/模型与 API/自动化与联动/语音/语音对话/文件识别/更新`。深链别名 `models/model_api/models_api → 模型与 API`、`voice_chat → 语音对话`、`ai → AI 与对话`。 |
| 模型与 API 分区 | 对话模型（`provider_list/provider_name/api_url/model/api_key/connection_test`，来自 AI 页）、深度思考与联网（`thinking_mode/reasoning_effort/web_search_*`）、视觉能力（`vision_*`，仅 vision 激活时挂出）、生成参数（高级）（`timeout/temperature/max_tokens/skip_ssl`）、语音识别（`voice_chat_asr_*` + 本地识别状态条）、语音合成（`voice_chat_tts_*` + `voice_chat_hw_recommend` + `voice_chat_doubao_api_key` + 本地合成状态条）。装配模块 `pet/settings_model_api.py`（modern_settings_dialog 行数预算内只留接线）。 |
| 功能分区 | 「AI 与对话」保留人设（`system_prompt`）、场景扮演、系统通知、助手回复朗读、对话窗口外观、记忆；「语音对话」只留行为行（开关/打断/气泡/主音量/清空上下文/设备/直播弹幕/断句/高级弹幕路径）；语音报时页只留报时行为（启用/频率/自定义时间点/失败回退/音量/气泡/台词/试听/自定义台词）与「合成引擎 → 去配置」入口。 |
| 重复入口清理 | 删除语音对话页重复的「人设提示词」与「模型 API Key」行：LLM 统一走 `chat_settings().active_config`（`voice_factory.resolve_llm_provider`，旧 `voice_chat/llm_key` 仅兼容回退）；托盘/聊天窗「AI 设置」入口改跳现代设置「模型与 API」，经典 `ChatSettingsDialog` 不再作为 UI 入口。语音报时不再保留独立的 TTS 引擎/密钥/后端字段 UI。弹幕 Cookie 只保留扫码登录（移除登录成功失败文案里的「手动粘贴 Cookie」引导）。 |
| 新增/变更键 | `voice_chat_asr_service_dir`（默认 `""`）、`voice_chat_asr_autostart`（True）、`voice_chat_asr_model_dir`（`""`）、`voice_chat_asr_device`（`auto/cpu/cuda`，枚举外回 `auto`）；`voice_chime_tts_backend` 默认由 `edge` 改 `doubao`，旧值 `edge/mimo/sapi` 清洗迁移到 `doubao`；`voice_chat_asr_backend=whisper` 正式可用（`qwen3` 保留别名但 UI 置灰），`doubao_cloud` 为默认。均登记在 `config.py` 默认值/reload 白名单/`set()` 归一与 `features.py` 的 `voice_chat.config_keys`。 |
| 本地语音转写 | 新增 `realtime_voice_chat/asr_worker.py`（标准库 HTTP worker：`GET /health`、`POST /v1/audio/transcriptions`，惰性 import faster-whisper）、`realtime_voice_chat/asr_service.py`（`LocalAsrServiceManager`：状态 `running/starting/stopped/failed/not_installed/model_missing/probe_failed` + 原因、模型自动发现含 AIVideoStudio 缓存、只拉起/停止自有进程）、`asr.py::LocalWhisperAsr`（批量 WAV 上传转写回调）。`pet/__main__.py` 与打包入口增加 `--local-asr-service` 早分流；`requirements.txt` 增加 `faster-whisper>=1.1`；构建脚本增加 `--collect-all faster_whisper/ctranslate2/tokenizers` 与 hidden import，服务真正随包分发。设置页状态条 `pet/asr_status_banner.py` 可见时才每 2 秒刷新，提供「重新检测 / 打开安装指引 / 下载模型」。 |
| 报时 TTS 迁移 | `pet/tts/__init__.py` 只注册 `doubao` 与新增 `pet/tts/gpt_sovits.py`；`pet/tts/doubao.py` 密钥引用改为共享 `voice_chat/doubao_key`（服务层兼容回退旧 `tts/doubao_api_key`）；`voice_chime.normalize_chime_config` 跟随共享 `voice_chat_tts_*`；报时/节日/助手朗读统一使用同一引擎配置，失败只在两个新后端间回退。 |
| 缺项主动引导 | 新增 `pet/voice_setup_dialog.py`：`collect_voice_setup_issues` 收集缺模型 API Key / 豆包 Key / 本地识别未安装/模型未下载/未启动/检测失败 / GPT-SoVITS 缺目录/缺参考音频/未运行 / 启动错误；`VoiceSetupDialog`（无模态）以卡片列出原因与「去设置 / 打开安装指引 / 下载模型」按钮。`startup_orchestrator` 增加第六步 `asr`（`STEP_IDS=("voice","keys","asr","tts","danmaku","gpu")`）；`app.py` 启动/服务构建失败/错误通知命中缺项时主动弹出并由 `_sync_asr_service_lifecycle` 随语音对话启停本地转写服务。 |
| 测试 | 新增 `tests/test_local_asr_service.py`、`test_local_asr_provider.py`、`test_settings_model_api.py`、`test_asr_status_banner.py`、`test_tts_gpt_sovits.py`、`test_voice_setup_dialog.py`；同步更新设置/语音对话/启动编排/报时/工厂/服务等用例。 |
| 恢复路径 | 本地 ASR 状态条「重新检测」即时重读配置；模型缺失按 `LOCAL-ASR-安装指引.md` 下载/指定目录；GPT-SoVITS 缺项沿用 `GPT-SOVITS-安装指引.md`；所有新键在配置清洗中回默认，无崩溃路径。 |

### 2026-12-18（第七笔）— 本地第二识别引擎 Qwen3-ASR 正式接入 + faster-whisper 设备回退修复

用户需求：把此前下载的千问三 ASR 接入为本地第二引擎；同时修复本地 whisper 转写失败（`auto` 选 CUDA 但缺 `cublas64_12.dll`）。

| 项 | 口径 |
|---|---|
| 设置项变更（无新配置键） | `ASR_BACKENDS` 的 `qwen3` 文案改为「Qwen3-ASR（本地）」，解除 `setItemDisabled` 置灰；「识别引擎」hint 改为「豆包云免安装；本地 faster-whisper / Qwen3-ASR 需备好模型、不用云凭据」；选 qwen3 时模型目录/服务地址占位文案切到 Qwen3-ASR / 8002。`voice_chat_asr_backend` 枚举与清洗保持不变，`qwen3` 从「保留别名」转为正式可用。 |
| 服务端口 / 状态文件 | whisper 默认 `http://127.0.0.1:8001` + `voice-asr-service.json`；qwen3 默认 `http://127.0.0.1:8002` + `voice-qwen3-asr-service.json`；`voice_chat_asr_url` 留空时按当前后端取默认地址，显式填写则覆盖。 |
| 模型发现 | `find_local_asr_model(..., backend=)` 分发到 `find_qwen3_asr_model`：显式目录 / `LOCAL_QWEN3_ASR_MODEL_DIR` / `<配置目录>/models/qwen3-asr*` / `%LOCALAPPDATA%\dsh-pet-standalone\models` / 服务目录；识别 `config.json` 的 `model_type=qwen3_asr` + 权重文件与 HuggingFace snapshots 布局。 |
| 工作进程 | 新增 `realtime_voice_chat/qwen3_asr_worker.py`（与 whisper worker 相同 HTTP 协议，`--engine qwen3` 由 `pet/__main__._run_local_asr_worker` 分流）；惰性 import `torch` / `qwen_asr`；`auto` 在 `torch.cuda.is_available()` 时用 GPU（bf16），GPU 加载/转写失败自动回退 CPU 重试（显式 `cuda` 不回退）；语言 `zh/en` 映射 `Chinese/English`。 |
| 依赖声明 | `requirements.txt` 增加 `qwen-asr==0.0.6`、`torch>=2.6,<2.8`（comment 注明 GPU 用 cu128 轮子与打包默认不带）；构建脚本 hidden-import 增加 `realtime_voice_chat.qwen3_asr_worker`（torch 仍排除，打包版如实显示未安装）。 |
| 状态 / 引导 | `LocalAsrServiceManager(..., backend=)` 状态快照新增 `backend` 字段；未安装/缺模型原因按后端区分（Qwen3-ASR：torch / transformers / qwen-asr）；设置页 `asr_status_banner`、缺项弹窗 `voice_setup_dialog`、启动编排 `_asr_manager_for`、`pet/app.py` 全部按后端取默认地址/状态文件/下载链接（Qwen3 模型页 https://huggingface.co/Qwen/Qwen3-ASR-0.6B）。 |
| whisper 设备修复 | `asr_worker.py` 的 `auto` 只在有 CUDA 设备且可加载 `cublas64_12.dll` 时选 `cuda`（搜索 `LOCAL_ASR_CUBLAS_DIR` / `CUDA_PATH*` / venv 的 `nvidia/cublas/bin`、`torch/lib`）；CPU 用 int8；加载/转写期 CUDA 报错在 `auto` 下重建 CPU 模型重试；`LocalWhisperAsr._probe_health` 对 503 loading 在 timeout 内轮询；本地 ASR 建连超时 whisper 15s / qwen3 60s。 |
| 测试 | 新增 `tests/test_qwen3_asr_worker.py`、`tests/test_local_asr_service.py`/`test_asr_status_banner.py`/`test_voice_setup_dialog.py`/`test_startup_orchestrator.py`/`test_voice_chat_factory.py` 增 qwen3 用例；`test_voice_chat_hwprobe_wiring.py` 更新本地选项与默认地址断言。 |

### 2026-12-19（第八笔）— 桌宠全功能统一 AI 上下文（同一 API / 同一人设 / 同一记忆与气泡方案）

用户需求：兼容桌宠所有设置，例如快速对话；已配置的大模型 API 与「人设」应被所有功能共用；凡可复用资产统一使用最新一份。

| 项 | 口径 |
|---|---|
| 统一解析入口 | 新增 `pet/chat/ai_context.py`：聊天窗（modern/classic）、快速对话、文件解读、看看屏幕（legacy/overlay）、截图问答/多轮问图、文本翻译、主动识屏、语音对话、DeepSeek 余额统计统一经 `resolve_ai_context` / `resolve_api_key` 取 Provider 副本（解析 Key）、有效人设与角色身份；无新配置键、无 UI 行变更。 |
| API 共用 | 凭据解析顺序：Provider 自身凭据 → 同端点（`base_url`+`chat_path` 相同）其它 Provider 的凭据 → （仅语音对话在完全没配 chat provider 时）遗留 `voice_chat/llm_key`。聊天类功能不再各自读取遗留 Key；「添加副本」自动复制源 Provider 的 API Key 到新 Provider 草稿，保存写入新钥匙串条目，避免空 Key 副本变 active 后全部 401。 |
| 人设共用 | 所有 AI 功能使用 `PromptBuilder.effective_system_prompt`：角色 manifest 的 `chat.system_prompt` 优先，其次「AI 与对话 → 人设」全局 `chat.default_system_prompt`；`PromptBuilder` 补用户安装角色包（catalog 发现链）的 manifest 回退；快速对话/聊天窗同时沿用每宠场景卡三键。 |
| 快速对话兼容 | 每次发送前重读共享 `chat_settings()`、重新解析 Provider/Key、按 `self_talk_bubble_style` 刷新气泡样式；注入与完整聊天窗同一份角色记忆（受 `chat_memory_enabled` 控制）；继续共享会话历史、角色切换、后台记忆提炼与回复朗读。 |
| 热生效 | `AppShell._danmaku_config_signature` 追加模型 API 指纹（Provider/端点/模型/Key 哈希/思考/联网）与人设指纹；设置页改模型 API/人设后语音对话服务自动重建，无需重启。 |
| 测试 | 新增 `tests/test_ai_context.py`、`tests/test_quick_chat_shared_settings.py`；`test_api_provider_list.py` / `test_voice_hotapply_devices_cache.py` / `test_voice_chat_factory.py` 增共用 Key、副本继承、语音热重建、角色人设优先用例；相关 27 文件 978 passed / 2 skipped，ruff 全绿。 |

### 2026-12-19（第九笔）— 新增设置与功能模块接入框架（注册补登记 / 打包门禁 / 总纲文档）

用户需求：把本轮新增的所有设置和功能模块正式写入后续框架（设置、跨模块联动、打包等），避免后续加模块漏接。

| 项 | 口径 |
|---|---|
| 总纲文档 | 新增 `docs/FRAMEWORK-INTEGRATION-2026-12-19.md`：本轮全部新增持久键（`onboarding_version`、`voice_chat_local_retry_asr`、`voice_chat_local_retry_tts`）、既有键重新归属（`chat_memory_*` 迁入独立「记忆」域）、UI-only 面板（首次向导、草稿未保存标记、环境体检、密钥三态、GPT-SoVITS 配置、回退弹窗）、新增模块职责表、跨模块联动矩阵、功能激活/配置注册规则、打包与产物校验、后续新增设置/模块强制清单。已在 `docs/INDEX.md` 与 `AGENTS.md` Context pointers 登记。 |
| 设置项变更 | 无新增设置键/UI 行；本次只做框架登记与门禁。`pet/features.py` 的 `chat.config_keys` 补登记既有键 `chat_memory_enabled` / `chat_memory_auto_extract` / `chat_memory_extract_interval`（此前已由 `_AiSettingsPage` 读写并迁入独立「记忆」域，但未登记到功能模块配置清单）。 |
| 默认 / 迁移 / 恢复 | 不变：`onboarding_version` 默认 0（未看过向导）、`voice_chat_local_retry_*` 默认 `""`；脏值归一后回默认，不阻断 `Config` 构造。 |
| 打包 / 产物门禁 | 三端构建脚本（`scripts/build_onedir.ps1`、`scripts/build_linux.sh`、`scripts/build_macos.sh`）显式 `--hidden-import` 8 个公共新模块（`realtime_voice_chat.gpu_gate`、`realtime_voice_chat.asr_filter`、`pet.onboarding_wizard`、`pet.voice_fallback`、`pet.voice_fallback_dialog`、`pet.settings_environment`、`pet.settings_draft`、`pet.settings_memory_domain`）；`scripts/verify_bundle_runtime.py` 新增 `BUNDLED_APP_MODULES` 强校验与 `CHAT_APP_MODULES`（`pet.chat.ai_context`、`pet.chat.http_pool`，仅产物含 `pet.chat` 时要求，no-chat 变体豁免）。 |
| 测试 | 新增 `tests/test_new_modules_packaging.py`（三端 hidden-import 与门禁模块清单一致性）；`tests/test_verify_bundle_runtime.py` 增新模块缺失判红与 chat 条件要求用例；`tests/test_features.py` 守卫 `chat.config_keys` 与配置 schema 一致性。聚焦运行 5 文件 161 passed，ruff 全绿。 |

### 2026-12-19（第十笔）— 语音服务包体系 + 首次向导语音二选一

| 项 | 本笔口径 |
|---|---|
| 设置项变更（无新增 config 键） | **不新增 `config.json` 键**。首次向导第 3 页「语音配置（二选一，可稍后）」只写既有 `voice_chat_asr_backend` / `voice_chat_tts_backend`（`doubao_cloud` / `whisper` / `qwen3` / `gpt_sovits`）；豆包 Key 只写 keyring `voice_chat/doubao_key`（沿用 `pet/tts_secrets`）；`onboarding_version` 照旧置 1 |
| 非配置数据 | 服务包安装状态存 `<数据目录>/packs/registry.json`（数据文件，不参与配置默认值 / 重置 / 设置快照）；安装目录 `<数据目录>/packs/<install_folder>`，临时目录 `.downloads/`、`.staging/`、`.models_keep/`、`<dir>.backup-<old_version>` |
| 设置页界面（UI-only） | 「模型与 API」域「语音识别」「语音合成」小节各内嵌 `ServicePackCard`（非 `SettingRow`，不进搜索索引行表）：安装 / 更新 / 重新安装 / 取消下载 / 卸载（保留模型或彻底删除）/ 离线导入 `.rvcpack.zip`；ASR 卡片多包可切换（qwen3 / whisper）并随 ASR 后端选择同步；未发布包禁用一键下载（「下载源尚未发布」） |
| 环境体检（只读） | 「更新」页 `EnvironmentCheckPanel` 新增 `PackStatusSummary`：已安装 / 未安装 / 安装异常只读汇总，不写配置、不联网 |
| 缺项引导 | `pet/voice_setup_dialog.py` 缺项 `settings_page` 由 `voice_chat` 改为 `models`（豆包 Key 与 ASR/TTS 行都在「模型与 API」域）；动作标签改为/新增「去「模型与 API」填写」「下载本地语音包」「改用本地语音包」；本地 TTS 服务目录解析改用 `resolve_tts_service_dir`（手填优先，留空回退已安装服务包） |
| 搜索别名 | `pet/settings_search.py` 新增口语别名：`语音包` / `本地语音包` / `离线导入` / `本地模型` → ASR+TTS 后端行；`qwen3` / `whisper` → ASR 后端行；`gpt-sovits` → TTS 后端行；`豆包` → 豆包 Key + ASR/TTS 后端行（只追加候选，首命中守卫不变） |
| 默认 / 迁移 / 恢复 | 默认后端仍 `doubao_cloud` 不变；用户显式选择的本地后端保留；向导只在点「保存并继续」时写键（取消/关闭不写）；脏值归一沿用既有 config 规则；卸载/重装保留模型走 `.models_keep`；损坏 `registry.json` 按未安装降级（`status()` 永不抛）；索引损坏/缺失按无可用包降级（不影响聊天与启动） |
| 平台 | 三端同建；当前索引三包平台为 `win-x64` 且 `published=false`；未发布时只允许保存选择 / 离线导入 |
| 测试 | 新增 `tests/test_service_pack_manifest.py`、`tests/test_service_pack.py`、`tests/test_service_pack_host.py`（含 ASR 服务包目录发现与启动命令/隔离环境）、`tests/test_service_pack_ui.py`（含环境体检汇总）、`tests/test_onboarding_voice.py`；更新 `tests/test_onboarding_wizard.py`（语音页导航与 `_auto_open_onboarding` 结束后调用 shell `_apply_external_config_change`）、`tests/test_voice_setup_dialog.py`（豆包 Key `settings_page == "models"` 与新动作）、`tests/test_settings_model_api.py` / `tests/test_settings_environment.py`；`tests/test_settings_search_aliases.py` 无需改（新别名只追加候选、既有首命中不变） |
