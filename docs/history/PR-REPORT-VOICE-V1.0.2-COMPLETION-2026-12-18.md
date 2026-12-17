# PR 报告：v1.0.2 功能补全批（阶段 7 弹幕 + 主音量 + 上下文/人设 + 审计修复波）

> **基线**：`main` `01812f3` ｜ **分支**：`feat/slim-island-music` → main ｜ **日期**：2026-12-18
> **范围**：本批覆盖 2026-12-17 11:40 之后至 2026-12-18 上午、此前没有独立 PR 报告的批次；
> 另含截至 2026-12-18 凌晨未提交的工作树「审计修复波」。
> **关联**：[`ARCHITECTURE-AUDIT-2026-12-18.md`](ARCHITECTURE-AUDIT-2026-12-18.md)（审计与实测头部数字）｜
> [`PR-REPORT-VOICE-1.0.2-RELEASE-2026-12-17.md`](PR-REPORT-VOICE-1.0.2-RELEASE-2026-12-17.md)（发版批：侧边栏域/服务生命周期/分句/气泡/瘦身）｜
> [`DANMAKU-BIT-LOGIN-2026-12-18.md`](DANMAKU-BIT-LOGIN-2026-12-18.md)（bit 扫码登录集成细节）｜
> [`SETTINGS-CHANGE-GATES.md`](SETTINGS-CHANGE-GATES.md)（键准入/准出记录）｜
> [`../HANDOFF-PROMPT.md`](../HANDOFF-PROMPT.md) §十一（唯一状态入口）
>
> **批次索引**（每批在 §二/§四/§五 各有对应小节）：
> A 阶段 7 B站弹幕（`c865630`）｜B 主音量（`1c2b357`）｜C 抖音 douyinLive（`6efe6ef`）｜
> D 弹幕扫码一键配置（`9c0023a`）｜E 多轮上下文 + 人设（`c4cacd7`/`12afa95`/`542edd0`/`16e1c94`/`642a3e0`/`bccf872`/`d766892`/`374832c`）｜
> F 弹幕扫码登录 + cookie 生效（`b16713f`）｜G 审计修复波（未提交工作树：updater / 相关性 / 出声仲裁 / gift 深解 / hwprobe 接线 / 本地 ASR 标注）

## 一、核心特性

| # | 批次 | 能力 | 说明 |
|---|---|---|---|
| 1 | A 阶段7弹幕 | B站直播间弹幕接入（零新依赖） | `pet/voice_chat/danmaku_source.py` 新增轻量客户端（aiohttp + zlib、匿名 WS、getConf 免签 + WBI 备用、真实头格式 `>IHHII`）；`service.py` 接入仲裁编排（麦绝对优先/麦打断弹幕/混合回复/批窗口/冷却） |
| 2 | B 主音量 | `pet_volume` 主音量（0–100，PCM 级） | 右键「音量」子菜单五档 + 设置页行；**主代理纠偏为 PCM 级**（`scale_pcm16`/播放因子，不碰系统音量）；清掉 `balance` 死键 |
| 3 | C 抖音 | 抖音平台经 douyinLive 外部服务接入 | `DouyinAdapter`（WS 映射 chat/gift/enter/follow/like，`system` 状态不投仲裁、30s ping、退避重连）+ `DouyinLiveServiceManager`（所有权语义/health probe/随桌宠启停）+ 设置选项转可用 + 目录覆盖键 |
| 4 | D 一键配置 | 弹幕扫码一键配置向导 | 设置页「B站扫码一键配置」「抖音扫码一键配置」两个大按钮，扫完自动填平台/房间号/开关 + 凭据入钥匙串 + `config.save()` live 生效 + 就绪摘要；房间号缺失高亮提示 |
| 5 | E 上下文+人设 | 多轮上下文 + 人设入口/语感 | 内存滚动窗口 12 轮 / 2000 字成对裁剪 + 播出才入史 + 人设恒首位；语音 system prompt 与设置页人设提示词同源（chat 嵌套段 `default_system_prompt`）+ 通用默认人设 + 语感升级 + 设置行 |
| 6 | F 扫码登录 | bit CLI 外部引用扫码登录 + cookie 生效 | 只读调用已存在的 `bit`（不安装/不经过提取台服务/不 logout）；读 `cookies.json` 5 键入钥匙串；HTTP Cookie 头与 WS 鉴权 `uid/buvid3` 生效；配置签名改 cookie 值哈希（换号 live 重建） |
| 7 | G 审计修复波 | 审计 7 项阻塞中的 5 项代码闭环 | 更新源改本仓 + 404 优雅；相关性规则打分 `relevance.py` + gift/guard 深解入仲裁；出声仲裁 C2 二次出声抑制 / C3 气泡降级通知 / C4 报时让位；hwprobe 后台探测接线 + 4 缓存键 + 推荐行；本地 ASR 选项如实置灰标注；`update.json` 重置 1.0.2 空资产清单 |

**红线 / 不变量**：麦克风绝对优先、麦打断弹幕、混合回复（方向 §6）；弹幕只回提问/互动/礼物/醒目留言，水弹幕不逐条回；匿名弹幕行为逐位不变（有 cookie 才加头/鉴权字段）；主音量 **PCM 级**，不改系统默认输出音量；外部已启动的 GPT-SoVITS / douyinLive 服务绝不接管、绝不杀；`bit` 不随包、不安装、不 logout；密钥与 cookie/account_id 只进 keyring、不进 config.json；人设真源唯一 = `chat.default_system_prompt`（语音不再存第二份）；门禁攒批，批内只做聚焦红→绿 + 相关族。

## 二、修改文件说明

### A. 阶段 7 B站弹幕（`c865630`，6 文件 +1896 / −6）

| 文件 | 增删 | 改动意图 |
|---|---|---|
| `pet/voice_chat/danmaku_source.py` | +790 / −0 | 新增 B站轻客户端：aiohttp + zlib 零新依赖；匿名 WS；`getConf` 免签 + WBI 备用；Header 格式 `>IHHII`；`DANMU_MSG`→chat(3) / `SUPER_CHAT_MESSAGE`→superchat(5) / 互动消息→enter/follow/share(1)；心跳 30s、断线退避 3s×1.5 上限 60s、90s 无数据判假活重连；daemon 线程独立 asyncio 循环 |
| `pet/voice_chat/factory.py` | +46 / −1 | 按 `voice_chat_danmaku_platform` 组装 `DanmakuSource`，弹幕配置（房间号/批窗口/冷却/cookie）注入服务 |
| `pet/voice_chat/service.py` | +126 / −5 | 弹幕队列泵消费 → `InputArbiter.submit`；批次到期起弹幕回合；麦打断取消弹幕回合 + 收集未消费弹幕进混合回复 prompt；批窗口/冷却接线 |
| `tests/test_voice_chat_danmaku.py` | +579 / −0 | 提取器/鉴权/头格式/断线重连/心跳/退避等单测 |
| `tests/test_voice_chat_danmaku_flow.py` | +300 / −0 | 麦绝对优先 / 麦打断弹幕 / 混合回复 / 批窗口 / 冷却流程测试 |
| `tests/test_voice_chat_factory.py` | +55 / −0 | 弹幕源按平台构造接线测试 |

### B. 主音量 `pet_volume` + balance 死键清理（`1c2b357`，26 文件 +835 / −49）

| 文件 | 增删 | 改动意图 |
|---|---|---|
| `pet/config.py` | +10 / −0 | 新增全局键 `pet_volume`（默认 100，整数夹取 `[0,100]`；`_initial_data`/`reload` 白名单/`set()` 归一三处同规） |
| `pet/voice_chat/player.py` | +42 / −2 | `StreamPlayer.set_volume` 改为 **PCM 级**：write 时 `scale_pcm16(pcm, volume/100)`，0 值静音不写；不调 `waveOutSetVolume` |
| `pet/click_sound.py` | +19 / −0 | `_master_volume` 播放因子 + `set_master_volume(percent)`；各播放原语入口乘以主因子（与通道音量相乘 = 主×通道） |
| `pet/voice_chat/service.py` | +12 / −0 | `VoiceChatService.set_volume` 透传播放器（无 setter 时只记日志，不假装接上） |
| `pet/voice_chat/factory.py` | +7 / −1 | 构造播放器后下发 `pet_volume` |
| `pet/voice_chat/settings_page.py` | +18 / −0 | 「语音对话」域基础设置加「桌宠音量」`BrowserSpinBox`（0–100，后缀 `%`） |
| `pet/app.py` | +54 / −0 | `AppShell.set_pet_volume`（写配置 + 保存 + 立即下发）；`_apply_pet_volume` 分发到语音对话播放器与点击/碰撞音（全关时不下发）；启动与外部配置变更挂钩；legacy 窗注入 `on_set_pet_volume` |
| `pet/context_menus/registry.py` | +52 / −0 | `pet_volume` 五档叶子动作（0/25/50/75/100）注册与勾选态读取；进 `CORE_MENU_ACTION_IDS` |
| `pet/menu_templates/modern-default-v1.json` | +35 / −0 | tools 段新增 `pet_volume` 子菜单（真机菜单模板） |
| `pet/sprite_menu_facade.py` | +10 / −0 | `on_set_pet_volume` 门面路由到 `AppShell.set_pet_volume` |
| `pet/persona_template.py` / `pet/persona_presets/*.json` / `pet/persona_phrases.py` | +1/−9、−10、−10、−1 | 清理 `balance` 死键（门禁三红归因修复），不留无效占位 |
| `tests/test_pet_volume.py` | +486 / −0 | 27 例：配置默认/夹取/往返/reload、播放器 PCM 缩放与未 open、菜单五档勾选与点击写回/回调缺失丢子菜单、门面路由、AppShell 落盘+实时下发+从低档回满+音效全关不下发、设置页行 |
| 其余测试（config_schema / gating / menu_layout / persona_* / quiet_mode / settings_and_resources） | 小幅同步 | 快照与行数/死键清理同步 |
| `docs/SETTINGS-CHANGE-GATES.md` | +52 / −0 | 2026-12-17 第四笔准入/准出记录（作用面口径后被 2026-12-18 第五笔更正为 PCM 级） |
| `HANDOFF-PROMPT.md` | +4 / −0 | 记录门禁攒批制升级 |

### C. 抖音 douyinLive 外部服务接入（`6efe6ef`，11 文件 +1750 / −9）

| 文件 | 增删 | 改动意图 |
|---|---|---|
| `pet/voice_chat/danmaku_source.py` | +367 / −0 | 新增 `DouyinAdapter`：WS `ws://127.0.0.1:1088/ws/<live_id>`；`WebcastChatMessage`→chat / Gift→gift / Member→enter / Social→follow / Like→like；`type=system,event=live_status` 只记日志 + `on_status`，不投仲裁；30s ping；断线退避 3s×1.5 上限 60s；`create_danmaku_source` 按平台分发 |
| `pet/voice_chat/douyinlive_service.py` | +398 / −0 | 新模块：`resolve_douyinlive_exe`（配置覆盖→默认目录→PATH）+ `DouyinLiveServiceManager`（先探 `/health` 已在跑则 `owned=False` 绝不杀；未跑则 `Popen CREATE_NO_WINDOW` + 轮询 `/health`；`stop_owned` 仅自启；原子状态文件 `voice-douyinlive-service.json`） |
| `pet/voice_chat/factory.py` | +21 / −2 | `platform=douyin` 时构造 `DouyinAdapter` + `DouyinLiveServiceManager` 交给服务 |
| `pet/voice_chat/service.py` | +16 / −1 | 语音对话 `start()` 先 `ensure_running`，`stop()` 停采集后 `stop_owned` |
| `pet/voice_chat/settings_page.py` | +21 / −4 | 平台下拉 `douyin` 文案改「抖音（douyinLive 外部服务）」；新增 `voice_chat_danmaku_douyinlive_dir` 行（仅 douyin 显示） |
| `pet/config.py` | +6 / −0 | 新增 `voice_chat_danmaku_douyinlive_dir`（默认 `""`，≤500） |
| `pet/features.py` | +1 / −0 | `voice_chat.config_keys` 登记新键 |
| `tests/test_voice_chat_douyinlive.py` | +901 / −0 | 25 例：Adapter 映射/状态不投仲裁/ping/退避重连、服务管理器所有权与 health、设置页选项/行、配置往返 |
| `tests/test_config_schema.py` / `tests/test_feature_modules_gating.py` | +2 / +2−2 | 快照与行数同步 |
| `docs/SETTINGS-CHANGE-GATES.md` | +15 / −0 | 2026-12-18 第三笔准入记录 |

### D. 弹幕扫码一键配置（`9c0023a`，8 文件 +1645 / −30）

| 文件 | 增删 | 改动意图 |
|---|---|---|
| `pet/voice_chat/danmaku_login.py` | +99 / −0 | B站 `read_bit_room_id`（只取 `cookies.json` 的 `room_id`，>0 才填）+ `auto_config`（cookie→钥匙串、写平台/房间/开关并 `config.save()`；缺凭据不写配置；钥匙串未持久化如实提示） |
| `pet/voice_chat/douyinlive_service.py` | +360 / −3 | 抖音一键登录 HTTP 流程：`begin_login`/`poll_login`/`fetch_qr_png`/`ensure_ready` + `DouyinLoginSession`；`auto_config_douyin`（`account_id`→钥匙串、只读中台 config 的 `douyin_room_id` 便利来源、写平台/开关并保存）；错误映射 404/410/401/断连/非 JSON |
| `pet/voice_chat/danmaku_login_dialog.py` | +63 / −22 | 二维码弹窗复用与取消/过期处理 |
| `pet/voice_chat/settings_page.py` | +219 / −3 | 弹幕区顶部 UI-only 行 `voice_chat_danmaku_oneclick`：两个大按钮 + 一行就绪摘要 + 结果行；房间号缺失高亮；自动配置后 `refresh_from_config` 回填控件避免旧值覆盖 |
| `pet/settings_theme_qss.py` | +5 / −0 | 一键按钮/高亮行样式 |
| `tests/test_voice_chat_oneclick.py` | +817 / −0 | 26 例：B站/抖音自动配置、房间号缺失保留与高亮、凭据/钥匙串边界、HTTP 错误映射、session 解码/取消、摘要四态、设置页入口 |
| `tests/test_feature_modules_gating.py` | +3 / −2 | 行数 33→34 同步（仅 UI-only 行，无新 config 键） |
| `docs/DANMAKU-BIT-LOGIN-2026-12-18.md` | +79 / −0 | §8 一键配置集成说明（新增账号标识只进钥匙串、外部只读便利来源写明） |

### E. 多轮上下文 + 人设（8 提交合并列示）

| 文件 | 增删（跨提交合计） | 改动意图 |
|---|---|---|
| `pet/voice_chat/service.py` | c4cacd7 +46/−11；12afa95 +1/−1；542edd0 +9/−2；16e1c94 +13/−6；642a3e0 +7/−5；bccf872 +1/−1 | 内存滚动窗口 12 轮 / ≤2000 字成对裁剪；播出才入史（`_spoken_text` 累计，打断提交已播部分，投机作废/错误轮不入史）；人设 system 恒首位；语音口语风格约束恒定追加；语感升级（短碎句/去客服腔/不总结升华）；默认人设改通用型（不绑定蓝色大肥鱼）；占位文案同步通用化 |
| `pet/voice_chat/factory.py` | 542edd0 +15/−2；d766892 +5/−3 | 语音 system prompt 读设置页真源 `chat.default_system_prompt`（chat 嵌套段，与 AI 页同源），未自定义用默认；注入 `ChatService` 前组装 |
| `pet/voice_chat/settings_page.py` | 374832c +13/−0；d766892 +8/−3；bccf872 +1/−1 | 新增人设提示词编辑行（行键 `voice_chat_persona`，整段读改写绑定 `default_system_prompt` 单一真源） |
| `tests/test_voice_chat_context.py` | c4cacd7 +192 / −0 | 8 例：窗口裁剪成对/字数帽/播出才入史/打断提交已播/投机作废不入史/人设恒首位/组装 <100µs |
| `tests/test_voice_chat_factory.py` / `tests/test_voice_chat_settings_page.py` | 542edd0 +15；d766892 ±2；374832c +11 | 人设真源往返与设置行测试 |
| `tests/test_feature_modules_gating.py` / `tests/test_settings_copy_lint.py` | 374832c +2/−706、+1/−16 | 行数/文案白名单同步（大块缩减为瘦身相关旧用例清除） |
| `IMPLEMENTATION-BLUEPRINT.md` | c4cacd7 +34/−1；12afa95 +6/−1 | 记录 §3.45 多轮上下文与平衡点实测表 |

### F. 弹幕扫码登录 + cookie 生效（`b16713f`，15 文件 +2494 / −29）

| 文件 | 增删 | 改动意图 |
|---|---|---|
| `pet/voice_chat/danmaku_login.py` | +609 / −0 | 外部 bit CLI 会话管理：CLI 五级解析序（配置覆盖→提取台受控副本→PATH→WinGet Links→cargo bin）；`bit auth status --json` 只读解析（兼容真实裸顶层 `is_login` 与 `data.logged_in`）；未登录 `spawn bit auth login --method qr`（DEVNULL + CREATE_NO_WINDOW）；二维码 `qrcode.png` 变化读取；180s 超时终止子进程；桌宠侧 `bit-login.lock`（`O_CREAT|O_EXCL`，300s 陈旧判据）；5 键 `cookies.json`→Cookie 头映射（只取 sessdata/bili_jct/dede_user_id/buvid3/buvid4，重试 3 次防半写） |
| `pet/voice_chat/danmaku_login_dialog.py` | +188 / −0 | 模态二维码弹窗（2s 轮询、QPixmap 展示、取消终止子进程、过期提示、reuse「沿用提取台已登录账号」） |
| `pet/voice_chat/danmaku_source.py` | +90 / −20 | cookie 非空时 HTTP 请求头/WS 握手带 `Cookie`；op=7 鉴权包补 `uid`（DedeUserID 非数字→0）与 `buvid3`；匿名请求逐位不变 |
| `pet/voice_chat/settings_page.py` | +274 / −5 | 「直播弹幕」段新增 UI-only 行 `voice_chat_danmaku_login`（扫码登录按钮+状态）与配置行 `voice_chat_danmaku_cli_path` |
| `pet/app.py` | +50 / −0 | 弹幕配置签名改为 cookie 值哈希（换号等同变化即 stop+重建，live 生效） |
| `pet/config.py` / `pet/features.py` | +6 / +1 | 新增 `voice_chat_danmaku_cli_path`（默认 `""`，≤500）并登记 |
| `tests/test_voice_chat_danmaku_login.py` | +806 / −0 | 28 例：解析序/status 形态/reuse 不起 login/spawn 参数/QR 变化与晚到/锁互斥与释放/超时终止/串行 status/cancel 幂等/cookie 映射与重试/带 cookie 头与鉴权包/设置页两行/弹窗取消 |
| `tests/test_voice_chat_danmaku_live.py` | +127 / −0 | 8 例：弹幕配置签名（5 键 + cookie 值变化触发重建、未变不重建、关闭停服） |
| `tests/test_voice_chat_settings_page.py` / `tests/test_config_schema.py` / `tests/test_feature_modules_gating.py` | +131 / +13 / +5−3 | 设置页两行、配置快照、行数 30→32 同步 |
| `docs/DANMAKU-BIT-LOGIN-2026-12-18.md` / `docs/SETTINGS-CHANGE-GATES.md` / `docs/INDEX.md` | +161 / +31 / +2−1 | 集成文档与准入记录、索引互链 |

### G. 审计修复波（截至 2026-12-18 工作树，18 修改文件 +647 / −141 + 4 个新文件）

> 提交基线：`HEAD b208aa8`。以下为工作树 `git diff HEAD --numstat` 与未跟踪新文件行数（2026-12-18 04:00 现场）。

| 文件 | 增删 | 改动意图 |
|---|---|---|
| `pet/updater.py` | +37 / −9 | `REPO` 改 `void-HaoNan/dsh-pet-voice`（`RELEASE_API`/`REPO_URL`/`_UPDATE_JSON_URLS` 同步）；`_fetch_json_status` 区分 404；所有源 404 → `_no_release_result()`（代表无可用更新，不指向上游、不报错）；可信域名集合只认本仓 |
| `pet/voice_chat/relevance.py` | 新增 114 行 | 纯逻辑规则打分器 `rule_scorer(text, meta)`：礼物/上舰/醒目 1.0；问句 0.85（兼互动 0.95）；互动 0.65；普通陈述 0.20；纯水 0.05；`DEFAULT_MIN_RELEVANCE=0.3` |
| `pet/voice_chat/arbiter.py` | +9 / −1 | 新增 `set_relevance(scorer, min_relevance=None)` 注入缝；默认构造仍放行（兼容旧单测） |
| `pet/voice_chat/service.py` | +28 / −4 | 构造时给仲裁器装 `rule_scorer` + 0.3；`gift`/`guard` 入仲裁，`enter/follow/share` 只计数不占回合 |
| `pet/voice_chat/danmaku_source.py` | +109 / −11 | `SEND_GIFT_V2` 纯 stdlib pb 解昵称/礼物名/数量（礼物块字段号不固定，1=id/2=短串自动找，坏包降级类型事件）；`GUARD_BUY` 解 username/guard_level 为总督/提督/舰长；事件带 `gift`/`count`/`guard_level` 字段 |
| `pet/voice_chat/factory.py` | +127 / −4 | `hwprobe` 接线：`start_hw_probe_background` 首次构建起 daemon 线程探测并写四缓存键（只写一次、已缓存跳过、在飞不重复）；`resolve_tts_backend` 推荐本地且有参考音频时切 `gpt_sovits`，缺参考音频留云并记日志；本地 ASR 未接入记日志暂走云；云密钥需求按「ASR 云 或 TTS 云」判定；云 TTS 传 `voice_chat_tts_language` |
| `pet/voice_chat/tts.py` | +3 / −1 | `DoubaoCloudTts` 新增 `language` 参数并用于请求体 `language_code` |
| `pet/config.py` / `pet/features.py` | +27 / +4 | 四缓存键 `voice_chat_hw_gpu_name`/`_hw_vram_mb`(默认 −1 未探测)/`_hw_local_recommended`/`_hw_nvidia50` 四处登记 + features 清单 |
| `pet/voice_chat/settings_page.py` | +99 / −7 | 顶部 UI-only 行 `voice_chat_hw_recommend` 显示 GPU 推荐文案 + 「安装指引」按钮（`os.startfile`，失败如实提示）；本地 ASR 选项标注「待接入，暂走豆包云」并弹窗置灰；ASR 地址/权重路径 hint 改为如实描述 |
| `pet/chat/service.py` | +9 / −3 | `ChatService.broadcast_finished` 开关（默认 True 保持既有行为）；语音对话专用实例设 False，阻止「助手回复朗读」二次出声（C2） |
| `pet/app.py` | +57 / −2 | C2 构建语音服务后关闭其 chat 的全局完成广播；C3 气泡未上屏每回合至多一次系统通知降级（收尾回调清标志，审批态不降级）；C4 `_chime_should_yield` 在语音对话播放/speaking 时返回 True |
| `pet/voice/chime_service.py` | +60 / −1 | C4 让位：播放前经 `_playback_yielded` 用空槽位复用 `yield_slot` 钩子（覆盖 speak/play_file/手动报时/合成完成出口；预合成不在此列，如实登记未覆盖通道） |
| `update.json` | +4 / −93 | 清掉上游 4.3.4 资产清单，重置为 1.0.2 本仓空资产清单 |
| `tests/test_voice_chat_relevance.py` | 新增 347 行 / 14 例 | 水弹幕阈值表、问句/互动过阈、礼物/醒目 1.0、仲裁器 set_relevance 过滤、gift pb 字段 6/10 解码与坏包降级、guard 解码、service 装 rule_scorer、gift/guard/superchat 入仲裁、enter/follow/share 只计数 |
| `tests/test_audio_arbitration.py` | 新增 401 行 / 15 例 | C2 broadcast_finished 默认 True 与 False 抑制、宿主关闭语音 chat 广播；C4 播放中让位/空闲仍让节日/定时/同一通道各入口/在飞合成结果丢弃；C3 每回合一次通知、回合结束清标志、审批态跳过、成功不通知 |
| `tests/test_voice_chat_hwprobe_wiring.py` | 新增 422 行 / 17 例 | 首次构建后台探测并缓存四键、缓存跳过、只写一次、推荐+有/无参考音频的后端切换、探测失败/空结果保持云、推荐文案三态与安装指引按钮、ASR 选项置灰、权重 hint、云语言消费、本地 ASR/TTS 不收豆包 key、云 ASR 仍要 key、四键归一与往返 |
| `tests/test_updater.py` | +45 / −4 | 示例 URL 改本仓；新增 3 例：`REPO` 指向本仓且所有更新源无 MerZlin、可信 URL 只认本仓、全源 404 优雅返回当前版本 |
| `tests/test_config_schema.py` / `tests/test_feature_modules_gating.py` / `tests/test_settings_copy_lint.py` | +9 / +1−1 / +1 | 四键快照、行数 34→35、文案白名单补 `GPT`（产品名） |
| `docs/SETTINGS-CHANGE-GATES.md` | +18 / −0 | 2026-12-18 第四笔（hwprobe 接线/本地 ASR 收口/后端键消费）；本报告同批追加第五笔口径更正 |

### 未改动（明确说明）

- `pet/voice_chat/mic.py` / `endpoint.py` / `asr.py` / `barge_in.py` 本批未改（阶段 2/4 已验证，审计实测 TTFA 2197ms / 打断 1ms 复用既有链路）。
- 打包脚本（`scripts/build_onedir.ps1` 等）本批未改：阶段 9 打包留待收口（见 §七）。
- 记忆召回、持久化 SessionStore、真 AEC/VAP 按用户决定后置，未做。

## 三、实现要点

- **弹幕采集（B站）**：`DanmakuSource` 门面 `start(cfg)/stop/on_event`；采集线程只 `put` 队列，服务主线程泵消费，回调不做重活；cookie 只在非空时加头/鉴权字段，匿名路径逐位不变；90s 无数据判假活重连。
- **弹幕仲裁编排**：方向 §6 定稿落成 — 麦绝对优先（麦回合进行中弹幕入 pending 队列而非抢占）；麦打断弹幕回合（取消当前弹幕回合、收集 pending 写入混合回复 prompt）；批窗口按首条计时聚合去重（默认 2000ms）；冷却 3000ms；相关性在 `submit` 时按 `relevance` 打分与 `min_relevance` 比较；`gift/guard/superchat` 走 1.0 直通。
- **主音量**：单真值 `pet_volume`（进程级全局，不进每宠键）；`StreamPlayer` 在 write 时按 PCM 缩放，100% 时跳过缩放分支，0% 时不写但保留句柄（打断/reset 语义不变）；点击音在主因子×通道音量相乘处统一，无双重衰减；报时/朗读通道无 live setter，未覆盖并在代码/口径中如实写明。
- **抖音外部服务**：所有权语义同 `tts_service`：先探 `/health`，已在跑 `owned=False`；自启进程才 `stop_owned`；状态文件原子写；`system/live_status` 状态不投仲裁；退避 3s×1.5 上限 60s；30s 文本 ping。
- **一键配置**：只扫码，后台自动填平台/房间号/开关并 `config.save()` 触发主进程 watcher → `_apply_external_config_change` → `_sync_voice_chat_service` 按签名重建 live 生效；自动配置后 `refresh_from_config` 把新值回填控件，防设置窗整表保存写回旧值；失败/缺凭据/钥匙串未持久化各自如实提示。
- **bit 扫码登录**：外部引用，不安装不更新不 logout；先 `status` 已登录即 `reuse` 不起子进程；桌宠侧 `bit-login.lock` 仅锁自己；`cookies.json` 只读 5 键入钥匙串（明文不落盘不写日志）；Cookie 值哈希参与弹幕配置签名。
- **多轮上下文**：纯列表内存窗口，12 轮 + 2000 字成对裁剪（保 user/assistant 相邻）；assistant 历史取实际播出的 `_spoken_text`（打断提交已播部分、投机作废不入史）；system prompt（人设+恒定风格）恒在首位不进窗口；组装 <100µs 断言钉住；无新 I/O、无摘要调用。
- **人设真源**：语音 system prompt 读 `config.chat.default_system_prompt`（chat 嵌套段，与 AI 页共用），避免顶层键被 reload 白名单丢弃导致不生效；设置行 `voice_chat_persona` 整段读改写；未自定义走通用默认人设（不再硬编码大肥鱼身份，角色口癖由提示词承载）。
- **出声仲裁（C2/C3/C4）**：C2 用 `broadcast_finished` 开关避免语音回复被「助手回复朗读」再念一遍；C3 气泡未上屏时每回合至多一次系统通知（回合结束清标志）；C4 复用 `yield_slot` 钩子，语音对话播放/说话中报时与同通道播报让位，钩子异常按不让位处理。
- **更新源纠偏**：`REPO` 与可信 URL 集合全部指向 `void-HaoNan/dsh-pet-voice`；404 与网络错误区分，全部 404 视为「当前已是最新/暂无 release」；`update.json` 清掉上游资产，防止误下上游安装包覆盖语音定制。
- **hwprobe 接线**：首次构建起后台 daemon 探测线程（不阻塞 UI），写四缓存键且只写一次；出厂默认豆包云，缓存推荐且已配参考音频时本次构建切本地；无卡/失败保持云；设置页只读展示推荐 + 安装指引按钮。

## 四、性能分析

**环境**：Windows 11 x64，Python 3.12.10（项目 `.venv`），PySide6 6.12.0；本机 RTX 5060 Laptop 8GB；真实 DeepSeek API（`deepseek-flash`）；探针均在仓库 `.scratch/stage56/` 下。**时间口径如未注明均为本机 2026-12-18 实测**；拿不到的数字一律标「待收口门禁」，不捏造。

| 指标 | 实测 | 归属（热路径/新增/既有） |
|---|---|---|
| 端到端 TTFA（本地，预热后，终句→首块写出，不发声口径） | **2197ms**（审计 2026-12-18 实测；阶段 3 基线 1820–1989ms；冷启动 6.5s 为预热未完成口径） | 既有链路（阶段 3），审计复测 |
| 云 TTS TTFA 样本 | **1482ms**（审计记录；目标 1.3s 略超） | 既有链路 |
| 打断延迟（注入超阈帧→waveOut reset，泵口径） | **1ms**（目标 <300ms；音频口径含 200ms 连续判定；真机 94–111ms 已由用户在阶段 4 确认） | 既有链路（阶段 4），审计复测 |
| 上下文组装 | **<100µs**（`tests/test_voice_chat_context.py` 性能断言，运行 n 次平均；纯列表拼接，零 I/O） | 新增（E 批） |
| 上下文规模 vs LLM 首 token（DeepSeek 真实 API，3 采样/档，首 token 中位） | 0 轮 **913ms** / 6 轮 **1093ms** / 12 轮 **739ms** / 24 轮 **616ms** / 48 轮(2914 字) **1011ms** ⇒ 0–48 轮无系统性延迟增长（网络抖动 594–1440ms 主导） | 新增（E 批），探针 `.scratch/stage56/context_latency_probe.py` |
| B站弹幕真房事件吞吐 | 60s **60 事件**（chat 34 / enter 26）；90s **42 事件**（chat 16 / enter 26）→ 4 弹幕回合 / 5 LLM 请求 / 11 回复分句 / FakePlayer writes **509**（3,052,800 字节）/ resets 2 | 新增（A 批），日志 `.scratch/stage56/danmaku-live.log`、`danmaku-flow.log` |
| 麦打断弹幕 + 混合回复 | 注入麦提交于 **2.75s**：`danmaku_cancelled=True`、`player_resets=1`、`chat_stops=2`、`generation_delta=2`、pending 收集 2 条入混合 prompt | 新增（A 批），`danmaku-flow.log` |
| 带登录态 B站真房 | 30s **41 弹幕 + 1 醒目留言**（提交 `b16713f` 本会话实测；原始日志未在本工作树留档，出处为提交信息 + 本会话记录） | 新增（F 批） |
| 抖音真房探针 | WS 连接 **1.0s** 收到 `ROOM_OFFLINE`；`/health` 前后均 HTTP 200（v2.4.1）；业务事件 0（房间未开播） | 新增（C 批），`douyinlive.log` |
| 相关性筛选回放（真实 11 条弹幕，阈值 0.3） | 过滤前 11 → 过滤后 **0**（全部丢弃）；合成对照：问句 `score=0.95` 保留、互动/陈述 `0.20` 滤；gift/guard/superchat `1.00` 保留 | 新增（G 批），`.scratch/stage56/relevance.log` |
| hwprobe 后台探测 | 单次后台 daemon 线程（不阻塞 UI），WMI 退路冷启动注释估计 10–12s；本次未重测具体耗时——**待收口门禁** | 新增（G 批） |
| 主音量 PCM 缩放微基准 | 本次未做逐样本微基准——**待收口门禁**；代码路径：100% 时条件分支跳过（零缩放）、<100% 时每条 write 做一次 `scale_pcm16` 纯 Python 循环、0% 时不写 | 新增（B 批） |
| 聚焦测试规模 | A 146 绿；B 27（新）+610 聚焦；C 25+329；D 26+389；E 90/25/42/104/94 各阶段；F 28+213；G 新增 15+14+17=46 例 + updater 3 例 | 各批报告口径 |

**逐条回答**：

1. **稳态开销**：人设/上下文每回合组装 <100µs、纯内存列表；`rule_scorer` 每条弹幕一次纯 Python 文本扫描（O(文本长度)，无正则回溯重负载）；弹幕事件无变化时不建新线程；主音量 100% 时零缩放；出声仲裁每句检查一次线程事件/状态（O(1)）；hwprobe 缓存命中后不再探测。
2. **新增路径成本与触发频率**：弹幕 WS 每个平台 1 条长连（B站心跳 30s，抖音 ping 30s），事件回调仅入队；一键配置/扫码登录/bit 仅用户点击触发（低频）；hwprobe 仅首次启用语音对话时探测一次；更新检查用户触发一次；上下文裁剪仅在每轮提交时做一次列表裁剪；`update.json` 检查无新增请求数。
3. **新的系统调用/网络/磁盘/线程**：新增 1 个弹幕采集 daemon 线程（内含 asyncio 事件循环）+ 每平台 1 条 outbound WS；douyinLive/GPT-SoVITS 外部进程管理器（`Popen` / `/health` 轮询，仅自启时）；hwprobe 1 个一次性 daemon 线程（探测后退出）；bit 登录子进程仅扫码时起；写盘仅 `config.save()`（低频）与钥匙串写入（用户动作）；无新增轮询定时器（服务状态行为既有 2s 刷新）。
4. **内存与缓存**：上下文窗口有上限 12 轮/2000 字（最坏 prompt 成本封顶）；待消费弹幕队列与 pending 只在麦打断时短暂持有；hw 缓存仅 4 个标量配置键；`update.json` 从 95 行缩到 6 行；人设不再重复存两份（单一真源）。

## 五、实机运行记录

**本机真实环境（非 CI、非 mock）**：

- **A 阶段7 B站真房（`.scratch/stage56/danmaku-live.log`，命令口径 `python .scratch/stage56/danmaku_live_probe.py`）**：
  - 房间 `545068` 在线（在线 653186，标题「德云色 韩服暴力炸加一区暴力炸！」），60s 采集计数 `{'enter': 26, 'chat': 34} 总计=60`；连上日志 `[弹幕] 已鉴权连上房间 545068`；样本包含真实观众弹幕与进场。
  - **全链路 90s（`danmaku-flow.log`）**：房间 545068 构建 `InputArbiter + DanmakuSource + GptSovitsLocalTts batch=2000ms cooldown=3000ms`，0.3s 连上；4 个弹幕回合、5 个 LLM 请求；2.75s 模拟麦提交触发 `barge-in：已打断播放，转听`，证据：`danmaku_cancelled=True, player_resets=1, chat_stops=2, generation_delta=2, pending_harvested=[2 条], turn_source='mic', mixed=True`，混合 prompt 含「（顺带回应观众弹幕：…）」；回复分句 11 句；`PROBE OK`。
- **B 主音量**：27 例聚焦测试（fake WinmmApi 协议级断言 PCM 缩放/0 值/100% 跳过/菜单五档勾选与写回）+ 聚焦 610 绿；**真实声卡听感与右键 GUI 实机未主观验收**——用户可见项待复验；未碰系统音量（PCM 级设计由 `scale_pcm16` 与 `click_sound` 因子路径保证）。
- **C 抖音真房（`.scratch/stage56/douyinlive.log`，`douyinlive_probe.py`）**：本机 douyinLive v2.4.1 在跑（`/health http=200 ok=True`）；连接房间 `722967869145` 1.0s 收到 `ROOM_OFFLINE` 系统消息 JSON（`"直播间当前未开播，服务端会保持连接并继续轮询"`）；业务事件 0 条；探针结束后 `/health` 仍 200（外部服务未被杀）。**真实弹幕业务消息待直播间开播后验证**（已如实登记）。
- **D 一键配置**：26 例新增测试先红 26 failed → 26 passed（3.12s）；聚焦 389 passed（191.85s）；**真实 `bit auth login` 与 `douyinLive /api/v1/cli/logins` 均未执行**（纪律：只读），扫码向导端到端实机留用户或有登录态时；仅只读 `GET /health` 确认 douyinLive 在跑。
- **E 上下文 + 人设**：`context_latency_probe.py` 真实 DeepSeek API 3 采样/档结果见 §四；人设读写真源修复后用真 LLM 往返验证生效（回复「咕噜～蓝蓝的小鲸鱼女仆」，见提交 `d766892`）；默认人设改通用型与占位文案通用化（`642a3e0`/`bccf872`）由用户反馈驱动；设置行 `voice_chat_persona` 绑定单一真源，行数/探针 OK（`374832c`）。
- **F 扫码登录 + cookie**：真实 `bit auth login/logout` 未执行（纪律）；只读 `bit auth status --json` 核对真实字段（裸顶层 `is_login`/`uid`/`uname`，见 `DANMAKU-BIT-LOGIN-2026-12-18.md` §3.1）；真实 `cookies.json` 顶层键名核对；**真房带登录态实测 30s 41 弹幕 + 1 醒目留言**（本会话实测，提交 `b16713f`）；HTTP/WS 鉴权包带 cookie 与匿名不变由单测覆盖。
- **G 审计修复波**：
  - 相关性回放探针 `relevance_probe.py`（真实 11 条弹幕 + 合成对照）输出见 §四；`relevance.log` 显示真实 11 条全被滤（此前真房日志证明水弹幕会被整批回复），合成问句/礼物/舰长/醒目保留。
  - 更新源：`tests/test_updater.py` 覆盖 `REPO=void-HaoNan/dsh-pet-voice`、可信 URL 拒绝 MerZlin、全源 404 返回当前版本 `1.0.2` 且 `is_newer=False`；**在线更新真实网络实测未做**（本仓当时尚无 release，待发布后实机验证——待收口门禁）。
  - 出声仲裁：`tests/test_audio_arbitration.py` 15 例覆盖 C2/C3/C4；hwprobe 接线 17 例（首次构建后台探测、缓存、后端切换、推荐行、安装指引、本地 ASR 置灰、云语言、密钥门）；**真实 GUI 出声/双声抑制/报时让位听感未由用户确认**——待复验。
  - 边界/失败路径实机：抖音 `ROOM_OFFLINE`（未开播不崩、不投仲裁）；坏礼物 pb 降级类型事件；`bit` 未安装/锁占用/180s 超时/failed → 中文提示；本地 ASR 选项置灰；更新全源 404 优雅。
- **无法自动验证的能力（如实声称）**：真实抖音开播后的业务弹幕；真实扫码登录扫码成功全链路；真实声卡主音量听感；阶段 9 打包安装；全量门禁；均给出替代证据或标「待收口门禁/待复验」，不以沉默代替结论。
- **用户确认状态**：阶段 5+6 验收表各项用户复验仍为「待复验」（见 [`ACCEPTANCE-VOICE-PHASE5-6-2026-12-17.md`](ACCEPTANCE-VOICE-PHASE5-6-2026-12-17.md) 2026-12-18 注记）；本批用户可见行为（右键音量、弹幕回复、人设编辑、一键配置）待用户按验收表逐项复验。

## 六、测试与验证

| 批次 | 聚焦 / 新增证据 | 状态 |
|---|---|---|
| A 阶段7弹幕 | 新增 `test_voice_chat_danmaku.py`、`_flow.py`、factory 55 行；聚焦 **146 绿**；真房探针 PROBE OK | 已实测（真房 B站） |
| B 主音量 | 新增 `tests/test_pet_volume.py` 27 例（先红 26 failed → 27 passed）；配置 47 / 菜单 76 / lint 19 / gating 73 / parity 52；聚焦 **610 绿**；门禁三红（balance 死键）归因修复 **172 绿** | 聚焦已过；全量待收口门禁 |
| C 抖音 | 新增 `test_voice_chat_douyinlive.py` 25 例（先红 ImportError → 绿）；聚焦 **329 绿**；真房探针 ROOM_OFFLINE 实锤 | 已实测（链路）；业务消息待开播 |
| D 一键配置 | 新增 `test_voice_chat_oneclick.py` 26 例（先红 26 failed → 26 passed）；聚焦 **389 passed**；ruff 改动 7 文件 All checks passed | 聚焦已过；真实扫码未执行 |
| E 上下文+人设 | 上下文 90 绿、人设 25/42/104/94 绿；组装 <100µs 断言；`context_latency_probe` 真实 API 表 | 已实测 |
| F 扫码登录 | 新增 `test_voice_chat_danmaku_login.py` 28 例（先红 21F/1P/5E → 3F → 28P）；`_danmaku_live.py` 8 例；聚焦 208+74 绿 | 聚焦已过；真实扫码未执行 |
| G 审计修复波 | 新增 15+14+17=46 例 + updater 3 例；config schema/门控/文案 lint 小幅同步 | 聚焦待收口复跑；全量未跑 |
| ruff | 各批记录（D 改动 7 文件 `All checks passed`；其他批 scattered）；**审计修复波 ruff 待收口门禁** | 待收口门禁 |
| 全量（offscreen + 干净 APPDATA） | 最近一次全量仍为 2026-12-17 阶段 5+6 终轮 **9241 passed / 16 skipped / 0 failed（18:23）**，**未覆盖 12-17 11:40 之后本批所有提交**；12-17 ship2 参考信号 3 红已修但无新全量复核。按门禁攒批制，**最终全量 + ruff + 时序族×3 待收口门禁** | 待收口门禁 |
| 断言有效性 | 各批先红→绿证据见各自提交/文档（如 B 先红 26 failed、D 先红 26 failed、F 先红 21 failed/1 passed/5 errors） | 已在案 |

## 七、已知限制与后续

- **阶段 9 打包与安装实测未做**：build_onedir + Inno 注入 1.0.2 + 安装冒烟待收口执行；`update.json` 已是 1.0.2 空资产骨架（待打包后回填真实资产/大小/sha256）。
- **最终全量门禁未跑**：按用户门禁攒批制，待功能补全后一次完整门禁（ruff + 全量 + 受影响时序族×3 满载）再打 tag/推送/Release；本报告 §六 已如实标「待收口门禁」。
- **真实抖音业务弹幕未验**：探针只验到 `ROOM_OFFLINE` 链路与状态不投仲裁；待开播房间实测（礼物/进场映射）。
- **真实扫码登录端到端未验**：`bit auth login` 与 douyinLive 登录 HTTP 只测逻辑边界（fake runner/spawner/http），无登录态实机扫码留后续。
- **主音量不覆盖报时/朗读通道**：`pet/voice/chime_service.py` 无 live setter，主音量暂不作用于它（代码注释与设置行说明如实写明）；设置页变更 live 生效仅弹幕签名，换 TTS/ASR/端点/麦设备仍需重启。
- **本机输出设备仅系统默认**；TTS 权重路径键仅记录（服务端配置）；本地 ASR（qwen3/whisper）占位置灰，实际走豆包云；记忆召回 / 持久化 SessionStore / 真 AEC+VAP 后置。
- **用户复验未完成**：`ACCEPTANCE-VOICE-PHASE5-6-2026-12-17.md` 各项用户复验状态如实标「待复验」。
- 文档遗留口径已在本批统一：douyin「未接入」→第三笔已接入 douyinLive；主音量「设备级」→第五笔 PCM 级；ONLINE-UPDATE 示例 URL 改本仓；1.0.2 报告 §五 门禁占位注明「最终全量待收口跑」。

## 八、风险与回滚

- **配置键迁移**：本批新增持久键 7 个（`pet_volume`、`voice_chat_danmaku_cli_path`、`voice_chat_danmaku_douyinlive_dir`、`voice_chat_hw_gpu_name`/`_hw_vram_mb`/`_hw_local_recommended`/`_hw_nvidia50`），全部默认值安全（主音量 100 = 原行为；探测缓存 −1 = 未探测；弹幕默认仍关/off）；无既有键默认值/归属变更。回滚：摘掉键 + 快照同步，磁盘值作为表外键在下次保存被丢弃。
- **弹幕/抖音外部进程**：默认弹幕关闭（`voice_chat_danmaku_enabled=False`），不勾不连；douyinLive/GPT-SoVITS 所有权语义保证外部已启动进程不被杀；无 `douyinLive` 时设置页可配但不连接，启动失败给可见提示。
- **更新源**：`REPO` 改本仓后，误推上游 4.4.0 包的风险消除；`update.json` 上游资产已清；回滚更新源需同步测试与 `update.json`（否则会再次误推上游）。
- **出声仲裁**：C2 默认 `broadcast_finished=True` 保持非语音对话行为不变；C4 让位钩子异常按不让位处理（不会把通道永久卡静默）；C3 每回合至多一次通知，不逐句刷屏。
- **回滚步骤**：各批为独立提交，可逐个 `git revert`；唯一需注意的耦合：F 批 `danmaku_live` 签名依赖 B 批 `_sync_voice_chat_service`，C 批依赖 A 批 `DanmakuSource` 门面；审计修复波（未提交）回滚即丢弃工作树对应改动并恢复 `update.json`。瘦身回滚见 [`PR-REPORT-VOICE-1.0.2-RELEASE-2026-12-17.md`](PR-REPORT-VOICE-1.0.2-RELEASE-2026-12-17.md) §七。
