# 性能与安全全面审查报告（2026-12-18）

- **基线**：`master` @ `ae34faf`（审查时工作区干净）
- **性质**：只读代码审查，**未修改任何代码**（非 PR 交付报告，PR 三节证据模板不适用）
- **方式**：静态阅读 + 全仓危险模式扫描；性能结论来自调用频率与复杂度推导，无运行态基准数字
- **范围**：
  - 核心引擎 `realtime_voice_chat/` 全部 21 个模块；
  - `pet/` 安全与性能敏感面：密钥（`tts_secrets.py`）、安装/更新（`updater.py`、`realtime_voice_chat/cli_install.py`、`pack_download.py`、`character_pack.py`）、子进程与系统层（`agent_link/`、`node_runtime.py`、`win_job.py`、`ffmpeg_hide.py`、`autostart.py`、`screen_capture/ocr.py`）、网络与隐私（`chat/providers.py`、`chat/web_search.py`、`vision.py`、`http_util.py`、`session_watcher.py`）；
  - 全仓扫描：`shell=True`、`os.system`、`eval/exec`、`verify=False`、`subprocess`、密钥/日志、下载/解压边界。
- **未逐行覆盖**：`pet/` 其余 UI 与动画模块（约 200 个文件）仅做危险模式扫描，未逐行通读。

> 相关文档：工程红线 [`../AGENTS.md`](../AGENTS.md)、接管入口 [`../HANDOFF-PROMPT.md`](../HANDOFF-PROMPT.md)、
> 网络代理口径 [`NETWORK-PROXY-AND-VPN-2026-09-22.md`](NETWORK-PROXY-AND-VPN-2026-09-22.md)、
> 弹幕登录设计 [`DANMAKU-BIT-LOGIN-2026-12-18.md`](DANMAKU-BIT-LOGIN-2026-12-18.md)、
> 更新协议 [`ONLINE-UPDATE.md`](ONLINE-UPDATE.md)、交付证据模板 [`PR-REPORT-TEMPLATE.md`](PR-REPORT-TEMPLATE.md)。

---

## 一、总体结论

**默认配置下未发现可直接利用的高危漏洞。** 密钥入 keyring、下载完整性（SHA-256 + 大小 + 域名/逐跳重定向白名单）、Zip 路径穿越防护、子进程参数化、自启仅写 HKCU 等防线成体系，且多处代码注释写明了安全理由与事故来源。

需要处理的集中在 **4 项中风险**（3 项安全 + 1 项性能）与若干低风险项。

| 编号 | 类别 | 严重度 | 位置 | 一句话 |
|---|---|---|---|---|
| P1 | 性能 | 中 | `realtime_voice_chat/arbiter.py:181,217-223` | 每条相关弹幕都全量扫描 `_seen`，热门直播间 O(n²) |
| S1 | 安全 | 中 | `pet/chat/providers.py:26-27,44` | `verify_ssl=False` 关闭证书与主机名校验，提示文案还引导关闭 |
| S2 | 安全 | 中 | `realtime_voice_chat/asr.py:359,104-105`；`danmaku_source.py:385-387,985-986` | WebSocket `max_msg_size=0` 无上限 + gzip/zlib 解压无上限 |
| S3 | 安全 | 中 | `realtime_voice_chat/cli_install.py:379-398,735-744` | CLI 安装器下载不设字节上限，校验在下载完成之后 |
| P2 | 性能 | 低 | `mic.py:111`；`service.py:382,493-514` | 麦克风队列无上限且泵在 GUI 线程一次排空 |
| P3 | 性能 | 低 | `pet/node_runtime.py:366,372-393` | `augmented_path()` 无缓存且重复读注册表 |
| S4 | 安全 | 低-中 | `pet/agent_link/__init__.py:447-467` | 静默 `npm install -g pnpm`，无确认、无版本锁定 |
| S5 | 安全 | 低 | `danmaku_source.py:300`；`douyinlive_service.py:80,84`；`pet/vision.py:413` | 多处 HTTP 响应体读取无大小上限 |
| S6 | 安全 | 低（残余） | `pet/tts_secrets.py:26-27` | keyring 失败时 API Key 明文存进程内存（已有 `persisted()` 如实提示） |
| S7 | 安全 | 低（设计） | `realtime_voice_chat/danmaku_login.py:315-334` | 读取第三方 `bit/cookies.json`；只取 5 键、不写日志、存 keyring |

---

## 二、性能问题

### P1 弹幕去重表逐条全表扫描（中）

- `realtime_voice_chat/arbiter.py:181`：每条通过相关性筛选的弹幕都会调用 `self._prune_seen(now)`。
- `arbiter.py:217-223`：实现遍历整个 `self._seen` 字典（键为 `(kind, who, text)`），收集过期项后逐个删除。
- `arbiter.py:73`：`dedupe_window_ms` 默认 `120_000`（2 分钟）。热门直播间弹幕量大时，`_seen` 规模约为 2 分钟内通过筛选的去重条数，可达数千至数万。
- 复杂度：每条新弹幕一次 O(n) 扫描，高峰期整体 O(n²)；`_submit_danmaku` 运行在 GUI 主线程的 15ms 泵中（`service.py:559` 的 `arbiter.tick()` 也在同线程），会直接占用主线程时间。
- 建议：改用按提交时间单调的 `OrderedDict` 或双端队列，只从队首清理过期项（摊还 O(1)）；或退一步，每 N 条 / 每 1 秒清理一次。

### P2 麦克风队列无上限 + 主线程泵一次排空（低）

- `realtime_voice_chat/mic.py:111`：`self._queue: queue.Queue = queue.Queue()` 没有 `maxsize`；winmm 回调 `_on_wave_in`（`:170-181`）每 100ms 放入一帧 3200B。
- `realtime_voice_chat/service.py:382`：`self._scheduler.start(15, self._pump)`；桌宠适配器是 `pet/voice_factory.py:156-169` 的 `QtScheduler`（QTimer，GUI 主线程）。
- `service.py:495-514`：`_pump` 每个 tick 用 `get_nowait()` 一次排空队列，逐帧跑 `barge.feed` / `det.feed` / `asr.feed`。
- 影响：GUI 线程若被同步阻塞（重绘制、同步 I/O 等），帧会在队列积压；恢复后同一 tick 内用旧帧依次喂端点检测与 ASR，产生延迟与误触发。按 10 帧/秒 × 3.2KB 约 32KB/s，内存本身不致命，主要是延迟与识别质量。
- 建议：队列设 `maxsize`（如 50）并在满时丢最旧帧，或每 tick 限制最多处理 N 帧；如需彻底解耦，再考虑把泵移出 GUI 线程。

### P3 `augmented_path()` 无缓存且单次重复读注册表（低）

- `pet/node_runtime.py:372-388`：每次调用都读进程 PATH；Windows 分支在 `:377` 调一次 `_windows_registry_env()`，`:366` 的 `_windows_registry_path_entries()` 内部又调一次，随后还有多次 `_safe_glob()` 与 `_existing_dirs()` 文件系统探测。
- `:391-393`：`which(name)` 每次调用都重新执行 `augmented_path()`；`agent_link` 的每次工具解析都会走它。
- 影响：每次 `which` 至少两次注册表 `EnumValue` 遍历，外加若干目录枚举与 stat，重复开销随调用频率线性增长。
- 建议：进程内缓存结果（按 PATH 或环境签名失效，或短 TTL）；至少消除同一次调用里的重复注册表读取。

### 已评估、判定可忽略（记录，不要求改）

| 项 | 位置 | 结论 |
|---|---|---|
| 播放线程 50ms 轮询 | `service.py:1014-1020,1034-1040,1074-1080` | 仅播放期短时存在，有 3s/5s deadline，CPU 极低，不值得引入条件变量复杂度 |
| trim_history 每轮重算 sum | `context.py:58` | 最多 24 条消息（12 轮 x 2），O(n²) 实际可忽略 |
| 首句缓存线性扫描 | `service.py:1114-1124` | 上限 8 条（`_FIRST_SENTENCE_CACHE_LIMIT`），可忽略 |
| 单帧 RMS Python 循环 | `endpoint.py:27-35` | 10fps x 1600 样本单遍，约 10^4 ops/s，将来可改用 numpy 或 audioop |
| 起音静音裁剪 Python 循环 | `player.py:28-57` | 只扫到首个有声帧（起音静音约 0.2-1.0s），一次性开销 |

---

## 三、安全隐患

### S1 TLS 证书校验可被全局关闭，且设置文案主动引导（中，用户主动权衡）

- `pet/chat/providers.py:17-28`：`_make_ssl_context(verify)` 在 `verify=False` 时返回 `ssl._create_unverified_context()`，同时禁用证书链与主机名校验。模型默认 `verify_ssl=True`（`pet/chat/models.py:60`），默认配置安全；风险在用户勾选后。
- `providers.py:44`：`_CERT_HINT` 在证书错误时提示“可在 AI 设置中勾选『跳过 SSL 证书验证』后重试”。
- 影响面：关闭后该 provider 的 Bearer Key、对话内容、识屏截图、搜索结果均暴露于中间人，且持续到用户手动改回。
- 建议：
  1. 仅对回环、私网或明确自签名地址允许关闭校验，公网域名强制校验；
  2. 或在 UI 对“跳过 SSL 证书验证”增加二次确认，文案强调仅用于本地网关或自签名；
  3. `_CERT_HINT` 不鼓励普通用户关闭。

### S2 WebSocket 消息与压缩解压均无大小上限（中）

- `realtime_voice_chat/asr.py:359`：`ws_connect(..., max_msg_size=0, ...)`；aiohttp 中 `max_msg_size=0` 表示不限制单条消息大小（默认 4MB 防护被关闭）。
- `asr.py:104-105`：解析服务端帧时 `gzip.decompress(payload)` 无 `max_length`；`asr.py:141-145` 错误帧描述路径也有一次 gzip 解压。
- `realtime_voice_chat/danmaku_source.py:385-387` 与 `:985-986`：B 站弹幕 WS 与 DouyinLive WS 同为 `max_msg_size=0`；同文件的 `zlib.decompress(body)` 解包 WS 帧也无输出上限。
- 影响：服务端异常或被篡改（尤其叠加 S1 关闭 TLS 时）可发超大消息或压缩炸弹，客户端内存耗尽。
- 建议：设置合理的 `max_msg_size`（如 4MB）；解压用 `zlib.decompressobj().decompress(data, max_length)` 限长，超限按协议错处理。

### S3 CLI 安装器下载无字节上限（中）

- `realtime_voice_chat/cli_install.py:379-398`：`default_fetcher` 循环 `response.read(64*1024)` 追加 `chunks`，没有最大字节限制，最后 `b"".join(chunks)` 整包进内存。
- `cli_install.py:735-744`：先 `_download` 整包，之后再取预期 SHA-256 并 `hmac.compare_digest` 校验；校验能防“装错包”，不能防下载期无限流撑爆内存。
- 对比：`pet/updater.py:49-50,294-295` 有 `_MAX_DOWNLOAD_BYTES = 1GiB` 并逐块检查。
- 触发条件：用户点“一键安装”从固定 GitHub/镜像下载 `bit` / `douyinLive` 时。
- 建议：给 `default_fetcher` 加最大字节上限（如 256MB），超限中止并关闭响应。

### S4 `agent_link` 静默全局安装 pnpm（低-中）

- `pet/agent_link/__init__.py:447-467`：`_pnpm_cli()` 找不到 pnpm 的 JS CLI 时，用 PATH 里的 node/npm 执行 `npm install -g pnpm`。
- 无用户确认、无版本锁定、无完整性校验；会修改用户全局 Node 环境，且依赖 npm registry 供应链。
- 建议：首次执行前弹窗征得同意；锁定版本（例如 `pnpm@x.y.z`）；或优先局部安装、提示用户手动安装。

### S5 多处 HTTP 响应体读取无上限（低）

- `realtime_voice_chat/danmaku_source.py:295-305`（`_get_json`）：`await resp.text()`；B 站 API 异常或被劫持可返超大响应。
- `realtime_voice_chat/douyinlive_service.py:78-86`：`resp.read()`（成功与 HTTPError 两处）；本机回环服务，风险低。
- `pet/vision.py:413`：`resp.read()`；用户自配视觉端点（可远端），响应无上限。
- 对比正面：`pet/chat/providers.py:103` SSE 缓冲上限 1MB；`pet/updater.py:79-81` manifest 上限 2MB；`pet/chat/web_search.py` 的 `_http_get` 有 `max_bytes`。
- 建议：统一加读取上限（如 2-8MB）并抽成受限读取 helper。

### S6 keyring 失败时 API Key 进程内明文兜底（低，残余）

- `pet/tts_secrets.py:26-27,81`：`_memory` 模块级 dict 存明文密钥；`:38-52` 的 `persisted()` 让设置页如实显示“未持久化”；`:70-89` 的 `set()` 返回是否落钥匙串。
- 设计已披露且不落盘；残余风险为同进程代码或内存转储可读。保持现状，不要扩展为跨进程共享。

### S7 第三方 `bit/cookies.json` 明文读取（低，授权设计）

- `realtime_voice_chat/danmaku_login.py:315-334`：读 `%APPDATA%\bit\cookies.json`，只映射 5 个键（`:232-245`），明文不写日志；`auto_config` 后入 keyring（`:404-405`）；登出只清桌宠侧。
- 残余风险在第三方文件本身可被替换或读取；属“复用 bit 登录态”的产品决定，记录即可。

---

## 四、已核实做得好的控制（正面清单）

1. **子进程**：全仓 `subprocess` 均为 list 参数、无 `shell=True`；Windows 统一隐藏控制台；`pet/win_job.py` 用 Job Object `KILL_ON_JOB_CLOSE` 防强杀留孤儿 ffmpeg（`:114-199`）。
2. **更新器**：`pet/updater.py:53-68` 逐跳重定向校验（HTTPS + 域名白名单）；`:267-306` 下载时校验大小、1GiB 上限与 SHA-256；`:316-318` 仅 frozen Windows 允许自动安装。
3. **安装包/角色包**：`pet/character_pack.py` 对路径组件、`..`、盘符、绝对路径、sha256、正数 fps（含 NaN/Infinity）、格式与流水线白名单、帧数/文件连续性均失败关闭；`cli_install.py:560-577` 的 `_safe_member_path` 防 Zip Slip（含盘符、绝对路径、`..`）。
4. **密钥**：API Key 与 Cookie 存系统 keyring（`pet/tts_secrets.py`，服务名 `dsh-pet-standalone`），不写 `config.json`、不写日志；`pet/vision.py:380-393` 独立视觉端点不复用聊天 Key（缺失直接报错）；`danmaku_login.py` 只取 5 个 cookie 键。
5. **隐私**：`pet/vision.py` 截屏只在内存中处理，只发给用户配置的聊天 API；主动识屏有每日请求预算（`consume_budget`）。
6. **环境消毒**：`pet/qt_plugin_sanitizer.py` 在导入 PySide6 前清除 `QT_PLUGIN_PATH` 等外部插件路径；`pet/autostart.py` 仅写 HKCU、Linux 命令经 `shlex.quote`；`pet/node_runtime.py` 注册表只读（`EnumValue`）。
7. **清理安全**：`pet/runtime_cleanup.py` 清理时拒绝穿过重解析点后 `rmtree`。

---

## 五、对上一轮快速审查的更正

上一轮给出的 P1“同一帧 PCM 做两遍 RMS”**不成立**，本轮核实后撤回：

- `realtime_voice_chat/barge_in.py:32-46`：`feed()` 只在 `playback_active=True` 时调用 `frame_rms()`；非播放期直接返回 False，不算 RMS。
- `realtime_voice_chat/service.py:507-509`：只有 `not self._barge.guarding` 时才调用 `EndpointDetector.feed()`；播放期 `barge.feed(playback_active=True)` 会置 `_playing=True`（`guarding` 为 True），两条路径互斥。
- 结论：每帧 RMS 至多算一次，无重复计算；“本轮修一次 RMS”建议撤销。原 P2（arbiter 全表扫描）保留并升级为本报告 P1；原文“mic 队列无上限”保留为 P2；原 S1/S2/S3 保留为 S1/S2/S4。

---

## 六、建议优先级

1. **S2**（WS 上限 + 解压限长）：改动小、收益直接（3 处 WS、2 处解压）。
2. **S3**（安装器下载字节上限）：补齐与 `updater.py` 同级的下载防护。
3. **S1**（TLS 校验策略）：产品决策项，建议限制本地/自签名或强化确认与文案。
4. **P1**（弹幕去重清理摊还 O(1)）：高频直播间主线程性能直接收益。
5. **P2**（mic 队列 `maxsize` / 单 tick 处理上限）：低改动，防 GUI 卡顿后延迟/误判。
6. **S4**（pnpm 自动安装加确认 + 版本锁定）。
7. **P3 / S5** 有余力再做；**S6/S7** 记为残余风险，不建议改动。

---

## 七、局限

- 本轮为静态审查，未跑性能基准或 fuzz；复杂度为代码路径推导，无实测量化数字。
- `pet/` 的 UI/动画层未逐行通读，仅做全仓危险模式扫描（`eval` 命中均为 `QDialog.exec()`；`lambda_eval` 为 Pillow ImageMath 固定表达式；无 `shell=True` 或 `os.system`）。
- 代理相关排查口径见 [`NETWORK-PROXY-AND-VPN-2026-09-22.md`](NETWORK-PROXY-AND-VPN-2026-09-22.md)；弹幕登录/cookie 设计见 [`DANMAKU-BIT-LOGIN-2026-12-18.md`](DANMAKU-BIT-LOGIN-2026-12-18.md)；更新协议见 [`ONLINE-UPDATE.md`](ONLINE-UPDATE.md)。
