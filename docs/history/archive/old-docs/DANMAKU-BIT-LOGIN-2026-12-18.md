# B站扫码登录外部引用集成（bit CLI）+ 弹幕 cookie 生效（2026-12-18）

**基线**：`dsh-pet-indesktop` 分支 `feat/slim-island-music`，语音对话/直播弹幕阶段 7 之后。
**范围**：桌宠「语音对话」设置域的「直播弹幕」段引入「扫码登录」「登录工具路径」两行；
新增 `realtime_voice_chat/danmaku_login.py`（外部 `bit` CLI 会话管理）与
`pet/voice_chat/danmaku_login_dialog.py`（模态二维码窗）；`danmaku_source.py` 让已保存的
弹幕 Cookie 真正进入 HTTP 头与 WS 鉴权包；新增配置键 `voice_chat_danmaku_cli_path`。
**相关文档**：[`SETTINGS-CHANGE-GATES.md`](SETTINGS-CHANGE-GATES.md)（2026-12-18 扫码登录变更记录）、
[`../IMPLEMENTATION-BLUEPRINT.md`](../IMPLEMENTATION-BLUEPRINT.md) §5.1（语音对话/弹幕键表）。

## 1. 外部引用口径（不安装任何东西）

桌宠**不随包分发、不安装、不更新** `bit`（社区工具 bili-tools），只读调用已存在于本机的副本。
CLI 解析顺序与提取台 AIVideoStudio 的 `bili_tools.cli_path` **逐序一致**
（参考实现 `D:\AI-video\app\bili_tools.py`，只读参考）：

1. 配置覆盖 `voice_chat_danmaku_cli_path`（行「登录工具路径」，默认空）
2. `%LOCALAPPDATA%\AIVideoStudio\external-cli\bit\bit.exe`（提取台受控副本）
3. `PATH`（`shutil.which("bit")` / `bit.exe`）
4. `%LOCALAPPDATA%\Microsoft\WinGet\Links\bit.exe`
5. `~/.cargo/bin/bit.exe` / `bit`

外部文件约定（与提取台共享）：

| 项 | 路径 / 约定 |
|---|---|
| 登录二维码 | `%APPDATA%\bit\qrcode.png`（bit 自己写入；桌宠只读，记 `mtime_ns,size` 基线后只在出现/变化时读字节） |
| 登录凭据 | `%APPDATA%\bit\cookies.json`（bit 自己保存；桌宠只取 5 键，见 §4） |
| 登录子进程 | `bit auth login --method qr`：stdin/stdout/stderr 全 `DEVNULL` + Windows `CREATE_NO_WINDOW`（不挂 PIPE，避免缓冲区写满卡死） |
| 状态查询 | `bit auth status --json`（只读；串行调用） |
| 桌宠侧登录锁 | `%LOCALAPPDATA%\dsh-pet-standalone\bit-login.lock`（`O_CREAT\|O_EXCL`；结束/取消即删） |

**实名执行边界**：开发/测试阶段只允许跑只读的 `bit auth status --json` 核对字段；
**禁止实际运行 `bit auth login` / `bit auth logout`**（会改动本机共享登录态）。

## 2. 共享与互踢边界

`bit` 的登录态是**本机用户级共享状态**（提取台与桌宠共用同一个 `%APPDATA%\bit`）：

| 动作 | 提取台 AIVideoStudio | 桌宠 |
|---|---|---|
| 扫码登录 | 自己起 `bit auth login --method qr` + 轮询 `auth status` | 同法；**先查 `status`，已登录则不 spawn（`reuse=True`，沿用提取台账号）** |
| 登出 | 调 `bit auth logout -y` | **不做 logout**（会连带清掉提取台登录态） |
| 防重复点击 | 提取台自己的登录会话 | 桌宠侧 `bit-login.lock`（跨进程 `O_CREAT\|O_EXCL`，只锁桌宠自己） |
| 同时开两边 | 两边各自可能拉起 `login` 子进程；后起的 login 可能覆盖 `qrcode.png`，但登录结果以 `auth status` 为准，谁先扫完谁成功 | 桌宠 `reuse` 分支不起进程；若桌宠正在扫且提取台也发起，属于外部互踢，桌宠锁**不**拦截提取台 |
| 会话结束 | 提取台清理自己的子进程 | 桌宠 `poll_once` 成功 / 180s 超时 / `cancel()` 时终止**自己拉起**的子进程并释放锁；进程崩溃残留的锁超过 300s 才视为陈旧（不误杀活跃会话） |
| 读取凭据 | 提取台声明「本模块不读取 `cookies.json`」（`bili_tools` 只调 CLI / 读 `auth status --json`） | **桌宠会读** `cookies.json` 的 5 键写入系统钥匙串（见 §4）——口径差异如实记录，勿把两边的隐私声明混为一谈 |

## 3. 模块 API（`realtime_voice_chat/danmaku_login.py`，纯 stdlib + 可注入边界）

- `resolve_bit_cli(override="", *, env=None, which=None) -> str`：按 §1 顺序解析，找不到返回 `""`。
- `parse_status_payload(payload) -> dict` / `DanmakuLoginManager.status() -> dict`：
  `bit auth status --json` 解析，返回 `{installed, logged_in, uid, uname, cli, error}`。
  兼容裸顶层 `is_login`（本机真实输出）与 `data.logged_in` / `isLogin` / `loggedIn` /
  `authenticated` / `authorized`，无显式布尔键时退回 `uid/mid` 判据（与提取台同口径）。
- `DanmakuLoginManager.begin_qr() -> dict`：
  `status` 已登录 → `{"state":"reuse","reuse":True,...}`（不起 login）；
  未登录 → 取锁 → 记 QR 基线 → spawn `bit auth login --method qr`（DEVNULL + `CREATE_NO_WINDOW`）
  → 最多等 2–3s（`QR_WAIT_S=3.0`）出现/变化后读 PNG 字节，返回 `state=pending` / `qr_png` /
  `expires_at`。锁被占 → `state=busy`；缺 CLI → `state=not_installed`；启动失败 → `state=error`。
- `poll_once() -> dict`：串行跑 `status`（每次恰一次 `auth status --json`），
  登录成功 → 清理子进程 + 删锁 → `state=logged_in`；
  `clock() >= deadline`（默认 **180s**）→ 终止子进程 + 删锁 → `state=expired`；
  登录进程提前退出 → `state=error`；否则 `state=pending`（二维码晚到会补发字节）。
- `cancel()`：终止本管理器自拉的子进程（先 `terminate`，超时 `kill`）并删锁；幂等。
- `read_cookie_header() -> str`：读 `%APPDATA%\bit\cookies.json`，JSON 解析失败重试 3 次
  （防 bit 写一半），映射 5 键为 Cookie 头；缺失/全失败返回 `""`。
- `map_cookie_header(raw) -> str`：纯映射；`COOKIE_KEY_MAP`：
  `SESSDATA=sessdata; bili_jct=bili_jct; DedeUserID=dede_user_id; buvid3=buvid3; buvid4=buvid4`
  （**只取这 5 键**，`refresh_token` 等其余字段一律丢弃；明文不落盘、不写日志）。
- 注入边界：`runner`、`spawner`、`clock`、`sleeper`、`which`、`env`、`qr_path`、`cookies_path`、
  `lock_path`、`timeout_s`、`qr_wait_s`、`poll_interval_s`、`status_timeout_s`。
  参考提取台 `bili_tools.py`：CLI 解析序（`cli_path`）、`default_spawner` 的 DEVNULL +
  `CREATE_NO_WINDOW`、`login_begin`/`login_complete` 的 2s 轮询与 180s 超时、`qrcode.png` 路径。

### 3.1 本机 `bit auth status --json` 真实结构核对（2026-12-18，只读一次）

本机受控副本存在：`%LOCALAPPDATA%\AIVideoStudio\external-cli\bit\bit.exe`。
真实输出为**裸顶层对象**（没有 `data` 信封），退出码 0，关键字段：

```json
{
  "is_login": true,
  "level": 4,
  "mid": 3546760693680800,
  "money": 544.4,
  "raw": {"code": 0, "message": "OK", "data": {"isLogin": true, "mid": 3546760693680800, "uname": "...", "wbi_img": {...}, ...}},
  "room_id": 0,
  "uid": "3546760693680800",
  "uname": "...",
  "vip_status": "..."
}
```

解析侧因此以 `is_login`（布尔）为准、`uid`/`uname` 供展示；同时兼容提取台注释提到的
`data.logged_in` 形态。真实 `cookies.json` 顶层键名（只列键名，不读值）：
`dede_user_id, dede_user_id_ck_md5, sessdata, bili_jct, buvid3, buvid4, refresh_token, room_id, live_key`
——均为小写，与 `COOKIE_KEY_MAP` 右侧一致。

## 4. 隐私口径（与提取台声明的差异）

- 提取台 `bili_tools.py` 的提示文案明确「凭据由 bit 自行保存在 `%APPDATA%\bit\cookies.json`，
  本软件不会读取该文件」。
- **桌宠本功能会读该文件的 5 个键**（`sessdata / bili_jct / dede_user_id / buvid3 / buvid4`），
  拼成 Cookie 头后写入系统钥匙串 `voice_chat/danmaku_cookie`（keyring service
  `dsh-pet-standalone`），供弹幕采集连接使用；其余字段（`refresh_token` / `live_key` 等）
  不读取、不保存。钥匙串不可用时只留在**写它的进程内存**，设置页提示「没能保存上」。
- 不落盘明文到 `config.json`（`cookies.json` 本身是 bit 的落盘，桌宠不另存副本），
  不写日志、不进错误提示。本差异已在设置行 hint 与本文如实写明。

## 5. 弹幕 cookie 生效（`realtime_voice_chat/danmaku_source.py`）

`pet/voice_factory.py` 已把 `tts_secrets.get("voice_chat/danmaku_cookie")` 塞进 `danmaku_cfg["cookie"]`；
本批把采集器接上：

- HTTP（`room/v1/Room/get_info`、`room/v1/Danmu/getConf`、`x/web-interface/nav`、
  `xlive/web-room/v1/index/getDanmuInfo`）：`cookie` 非空时在 `_HTTP_HEADERS` 基础上加
  `Cookie: <header>`；`cookie` 为空（匿名）时请求头与改动前逐位相同。
- WS：握手头在有 cookie 时同样带 `Cookie`；op=7 鉴权包：
  `uid` 从 Cookie 的 `DedeUserID` 解析（非数字/缺失 → `0`），有 `buvid3` 时补 `"buvid3"` 字段；
  匿名包字段保持原样（`uid=0`、无 `buvid3`）。
- 纯函数：`parse_cookie_header` / `cookie_identity` / `http_headers`；
  `build_auth_payload(room_id, token, *, uid=0, buvid3="")` 向后兼容旧调用。

## 6. 设置页与配置键

- 新配置键 **`voice_chat_danmaku_cli_path`**（默认 `""`；`_clean_voice_chat_text` 去空白、≤500）：
  `pet/config.py` 三处（`_initial_data`、`reload` 白名单、`_normalize_pet_settings` / `set()` 归一）、
  `tests/test_config_schema.py` 快照与用例、`pet/features.py` `voice_chat.config_keys`、
  `docs/SETTINGS-CHANGE-GATES.md` 准入记录。
- 设置页弹幕区新增两行（`platform == "off"` 时随其余弹幕子行收起）：
  - `voice_chat_danmaku_login`（**UI-only 行键**，不是配置键）：`扫码登录` 按钮 + 状态 `QLabel`。
    点击 → 后台线程 `DanmakuLoginDialog`（`QDialog`，模态）跑 `begin_qr`/2s `poll_once`；
    二维码 PNG 经 `QLabel(QPixmap)` 展示；180s 过期由 manager 判定；取消按钮调 `manager.cancel()`
    并终止子进程；`reuse` 态提示「沿用提取台已登录账号」；成功 → `read_cookie_header()` →
    `tts_secrets.set("voice_chat/danmaku_cookie", header)` → 刷新登录状态与行 hint。
  - `voice_chat_danmaku_cli_path`（配置键行）：`QLineEdit` 覆盖 bit 路径（仿
    `voice_chat_tts_service_dir` 行），留空自动查找。
- 「语音对话」域激活态行数 30 → **32**（`tests/test_feature_modules_gating.py` 同步）。

## 7. 验证证据

- 新增 `tests/test_voice_chat_danmaku_login.py`（**28 例**）：CLI 解析五级顺序、
  `status` 真实顶层/`data.logged_in`/`is_login:false`/垃圾输出/缺 CLI、
  reuse 不起 login、spawn 参数与默认 DEVNULL+`CREATE_NO_WINDOW`、QR 基线变化读取与晚到补发、
  锁互斥与取消释放、180s 超时终止子进程、串行 status 次数、cancel 幂等、
  spawn 失败释放锁、cookie 5 键映射/顺序/忽略多余键/重试 3 次/缺失文件/不写日志、
  `fetch_conf_with_session` 带/不带 Cookie 头、DanmakuSource 鉴权包 `uid`/`buvid3` 与匿名不变、
  设置页两行存在/显隐/路径写回、reuse 与扫码成功写钥匙串、弹窗显示二维码与取消终止。
  先红：**21 failed / 1 passed / 5 errors**（模块未建）→ 修实现后首轮 **3 failed**（spawner
  参数检查/超时未 terminate/测试 PNG CRC），修正后 **28 passed**。
- 配置快照先红 2 failed（`DEFAULTS_SNAPSHOT` / `RELOAD_WHITELIST_SNAPSHOT` 各多出
  `voice_chat_danmaku_cli_path`）→ 同步后聚焦族全绿。
- 聚焦族：`test_config_schema` + `test_settings_copy_lint` + `test_voice_chat_settings_page`
  + `test_voice_chat_danmaku` / `_flow` / `_factory` / `_danmaku_live` +
  `test_feature_modules_gating` = **208 passed**；另跑 `test_voice_chat_danmaku_login`
  + `test_settings_default_marks` + `test_settings_page_guide` = **74 passed**。
- 真实 `bit auth login` / `logout` **未执行**（纪律）；真实登录扫码链路未做端到端实机验收，
  由 fake runner/spawner 覆盖逻辑边界。本机 `bit` 受控副本与 `cookies.json` 真实存在，
  `status --json` 输出结构已按 §3.1 记录。
- 全量套件未跑（按仓库「门禁攒批」口径留给批收口）。

## 8. 弹幕「扫码一键配置」小白向导（2026-12-18 追加）

对齐 `D:\AI-video` 提取台的登录体验：用户只扫码，后台自动填好并保存所有信息；
**不新增任何 config 键**（新增的账号标识只进钥匙串），状态桌面两个大按钮 + 一行摘要。

### 8.1 B站一键（`realtime_voice_chat/danmaku_login.py`）

- 入口：设置页弹幕区顶部「B站扫码一键配置」→ 复用既有 `DanmakuLoginDialog`
  （已登录即 `reuse` 直接进自动配置；未登录照常展示二维码并 2s 轮询）。
- 登录成功后 `auto_config(config, secrets, ...)` 自动：
  1. Cookie 头（来自弹窗 `read_cookie_header`，参数优先；缺失时读
     `%APPDATA%\bit\cookies.json` 的 5 键）→ 钥匙串 `voice_chat/danmaku_cookie`；
  2. 读同一份 `cookies.json` 的 `room_id`（只取该字段；`>0` 才自动填）→
     `voice_chat_danmaku_room_id`；为 0 时不覆盖已有房间号；
  3. 设 `voice_chat_danmaku_platform="bili"`、`voice_chat_danmaku_enabled=True`；
  4. 调用 `config.save()` 落盘（主进程配置 watcher → `_apply_external_config_change`
     → `_sync_voice_chat_service` 按 `_danmaku_config_signature` 重建 live 生效）。
- 成功文案：「B站已就绪：房间 XXX，登录态已保存」；房间号缺失时如实提示
  「B站已就绪：还差直播间号，填一次直播间号即可」，并把房间号行高亮
  （`SettingRow[needsAttention="true"]` + hint「填一次直播间号即可（其他已自动保存）」），
  用户填一次即取消高亮。
- 读不到凭据时不改任何配置；钥匙串写不进时文案如实写「登录态没能保存上（重启后需重新扫码）」；
  保存失败追加「配置没能保存到磁盘」。

### 8.2 抖音一键（`pet/voice_chat/douyinlive_service.py`）

- HTTP 流程（`DouyinLiveServiceManager.begin_login` / `poll_login` /
  `fetch_qr_png` / `ensure_ready`，`http_runner` 可注入，默认本机回环绕过系统代理）：
  - `POST /api/v1/cli/logins {}` → 202 `data.qr_data_url/qr_url/login_id/retry_after_seconds`；
  - `POST /api/v1/cli/logins/{login_id}/complete` → 202 继续等 / 200 `data.account_id`；
    404/410 视为过期（中文「二维码已过期或失效」）；401 提示需要 API Key；传输失败提示
    「douyinLive 服务没有响应」；其余错误优先取 `error.message`。
  - `DouyinLoginSession` 把上述流程包成二维码弹窗协议（`begin_qr/poll_once/cancel`）：
    优先解 `data:image/png;base64,...` 为 PNG 字节，缺失时下载 `qr_url`；
    弹窗轮询间隔按状态里的 `retry_after_seconds` 走（缺省 2s，下限 0.01s）。
- 入口：设置页「抖音扫码一键配置」→ 先 `ensure_ready`（服务未跑时 `ensure_running`
  后台拉起并等 `/health`，最多 15s；外部已在跑直接复用）→ QR 弹窗 →
  成功后 `auto_config_douyin(config, secrets, account_id, ...)` 自动：
  1. `account_id` → 钥匙串 `voice_chat/douyin_account_id`（新 ref，不进 config）；
  2. 房间号便利来源：只读 `D:\大肥鱼直播控制台\data\config.json` 的
     `douyin_room_id`（中台外部引用，只取这一个字段；文件缺失/为 0/不可读则留空，
     不伪造、不读其他字段如 `netease_cookie`）；
  3. 设 `voice_chat_danmaku_platform="douyin"`、`voice_chat_danmaku_enabled=True`；
  4. `config.save()` 落盘生效。
- 成功文案：「抖音已就绪：房间 XXX，登录态已保存」；缺房间时同 B站提示并高亮房间号行。

### 8.3 UI 与摘要

- 弹幕区顶部新增 UI-only 行 `voice_chat_danmaku_oneclick`（不是 config 键；平台为 `off`
  时仍显示，作为新用户入口）：两个大按钮（「B站扫码一键配置」「抖音扫码一键配置」）
  + 一行摘要 `danmaku_summary_text(config)`（平台/房间/登录态/开关，
  「弹幕已就绪：B站 · 房间 12345 · 登录态已保存 · 已开启」这类）+ 操作结果行。
- 弹窗取消/超时/失败均给中文提示（「已取消扫码」「二维码已过期…」「douyinLive
  服务未就绪：…」），按钮恢复可用，不崩。
- 自动配置后 `refresh_from_config()` 把新值同步回控件，避免设置窗稍后整表保存时把旧控件值写回。

### 8.4 验证证据

- 新增 `tests/test_voice_chat_oneclick.py`（**26 例**）：B站 `read_bit_room_id`（>0/0/
  文本/负值/坏 JSON）、`auto_config`（有房间/无房间保留行/已有房间不被 0 覆盖/传入
  cookie_header/缺凭据不写配置/钥匙串未持久化如实提示）、抖音中台 room_id 探测
  （存在/缺失/0/坏 JSON）、`auto_config_douyin`（有房间/无房间/空 account_id 拒绝）、
  douyinLive HTTP（202 解析、pending→200 account_id、410/401/断连/非 JSON 映射、
  session base64 解码/`qr_url` 回退/取消不触网、`ensure_ready` 运行/失败）、
  摘要文案四态、设置页一键按钮与摘要存在、B站一键 reuse/缺房间高亮/过期不写配置、
  抖音一键轮询成功/缺房间高亮/过期不写配置、`config.save()` 触发与键值断言。
- 先红：**26 failed**（模块/接口未建）→ 实现后 **26 passed**（3.12s）。
- 聚焦族：`test_voice_chat_oneclick` + `test_voice_chat_danmaku_login` +
  `test_voice_chat_douyinlive` + `test_voice_chat_settings_page` +
  `test_feature_modules_gating` + `test_config_schema` + `test_settings_copy_lint` +
  `test_settings_default_marks` + `test_settings_page_guide` + `test_architecture` +
  `test_settings_theme_polish` + `test_voice_chat_danmaku` / `_flow` / `_factory` /
  `_danmaku_live` = **389 passed**（191.85s）。
- 「语音对话」域激活态行数 33 → **34**（`test_feature_modules_gating.py` 同步，
  仅新增 UI-only 一键行；无新 config 键，`test_config_schema` 快照不变）。
- ruff（改动 7 文件）：`All checks passed!`。
- 真实 `bit auth login` 与 `douyinLive /api/v1/cli/logins` **均未执行**（纪律）；
  仅只读 `GET /health` 确认本机 douyinLive v2.4.1 在跑。全量套件未跑（门禁攒批）。
