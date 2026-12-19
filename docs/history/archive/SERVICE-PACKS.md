# 语音服务包（SERVICE-PACKS）

本地语音识别 / 合成以**服务包**形式独立下载与安装；核心 onedir 不携带语音 ML 依赖。
设计背景与字段示例见 [OPTIMIZATION-PLAN-2026-12-19.md](OPTIMIZATION-PLAN-2026-12-19.md) §3.4，
代码契约以 [service_pack_manifest.py](../realtime_voice_chat/service_pack_manifest.py)、
[service_pack.py](../realtime_voice_chat/service_pack.py) 与
[packs/index.json](../packs/index.json) 为准。

## 定位与边界

- 服务包是**独立目录 + 独立 Python 运行时**的外部下载/安装单元，当前三包：
  `asr-qwen3`（Qwen3-ASR-0.6B，需 NVIDIA 显卡）、`asr-whisper`（faster-whisper
  large-v3-turbo，CPU 可跑）、`tts-gpt-sovits`（GPT-SoVITS v2，需 NVIDIA 显卡）。
- 核心 onedir **不打包** `torch` / `faster-whisper` / GPT-SoVITS；每个服务包自带
  `runtime/python.exe`，始终使用包内解释器，不回退系统 Python。
- 安装目录：`<数据目录>/packs/<install_folder>`（`install_folder` 取 manifest
  `install.dir`，缺省为包 `id`）。Windows 默认数据目录为
  `%APPDATA%\dsh-pet-standalone`。
- 安装注册表：`<数据目录>/packs/registry.json`（记录版本、目录、状态、备份、入口参数等），
  **不写入 `config.json`**；`config.json` 只保存引擎选择与参考音频等用户偏好。
- 索引位置由 [service_pack_host.py](../pet/service_pack_host.py) 的
  `default_index_path()` 决定：环境变量 `DSH_PET_PACKS_INDEX` > 打包内
  `packs/index.json` > 仓库根 `packs/index.json`。
- 外部已运行的 GPT-SoVITS 等服务只作为客户端目标；服务包安装/卸载只停「桌宠自己启动的」
  服务，不碰外部进程。

## 用户侧流程

### 首次向导

- 向导第 3 页标题为「语音配置（二选一，可稍后）」，三选一：
  1. 填写豆包语音 Key（马上能用，需联网；Key 只存系统钥匙串）；
  2. 下载本地语音包（离线可用，需先确认许可与占用空间）；
  3. 稍后配置（保留当前设置，稍后在「设置 → 模型与 API」修改）。
- 选择本地语音包时展示显卡与推荐方案、大小/占用/路径/许可；必须勾选
  「我已确认下载并同意许可协议与占用空间」才开始下载。安装包尚未发布时只保存本地引擎选择，
  不下载，并提示稍后到设置中下载或离线导入；失败可点「重试下载」或「仅保存选择，稍后下载」。

### 设置页卡片（模型与 API）

- 入口：「设置 → 模型与 API → 语音识别 / 语音合成」中的服务包卡片
  （[service_pack_ui.py](../pet/service_pack_ui.py) 的 `ServicePackCard`）。
- 可用操作：
  - 「下载并安装」/「更新到 vX」/「重新安装」：先做环境预检，再弹确认弹窗；
  - 「取消下载」：中止下载，已下载部分保留，下次续传；
  - 「卸载」：二次选择「保留模型并卸载」或「彻底删除（含模型）」；
  - 「离线导入…」：选择 `.rvcpack.zip` / `.zip` 离线包。
- 确认弹窗（`PackConsentDialog`）：展示许可协议、安装包大小/解压占用、安装位置、
  当前磁盘可用空间、Python/显卡要求与环境预检结果；预检未通过时禁止勾选；
  必须勾选确认框才启用「确认下载并安装」/「确认离线导入」。
- 安装完成后需**重启语音对话或重启桌宠**生效；GPT-SoVITS 还需在设置中配置 3–10 秒
  参考音频与逐字参考文本。
- 「更新 → 本机环境检查」里的 `PackStatusSummary` 为只读汇总（已安装 / 未安装 /
  安装异常），不写配置、不联网。

## 状态说明

### 服务包安装态

`ServicePackManager.status()` 与设置卡片使用以下状态：

| 状态 | 含义 / 卡片文案 |
| --- | --- |
| `not_installed` | 未安装（安装包未发布时按钮显示「下载源尚未发布」并禁用） |
| `downloading` | 正在下载（显示百分比与已下载/总量） |
| `verifying` | 正在校验（SHA256） |
| `installing` | 正在安装（解压 / 原子切换） |
| `installed` | 已安装 vX（提示重启语音对话或桌宠生效） |
| `update_available` | 已安装 v旧，可更新到 v新（按钮变「更新到 vX」） |
| `error` | 安装失败（原因），可重试或离线导入；旧版本存在时自动保留 |

### 本地服务运行 / 就绪六态

设置页状态条（[asr_status_banner.py](../pet/asr_status_banner.py) 等）按以下状态显示：

| 运行态 | 设置页状态条文案（本地识别服务） |
| --- | --- |
| `not_installed` | 未安装（原因） |
| `model_missing` | 模型未下载（原因） |
| `stopped` | 未启动（已安装） |
| `starting` | 启动中… |
| `running` | 运行中（区分桌宠管理 / 外部启动） |
| `detection_failed` | 检测失败（原因）；启动失败类显示「启动失败（原因）」（`failed` / `probe_failed` 统一归入） |

本地合成服务状态条文案对应：运行中（桌宠管理 / 外部启动）、启动中…（模型加载约 15 秒）、
已停止（开启语音对话时自动启动）、还没填 GPT-SoVITS 安装目录、启动失败（原因）。

## 离线导入

- 支持 `.rvcpack.zip` 与 `.zip`；压缩包根目录或单层子目录内必须有 `manifest.json`
  （兼容 `pack.json`）。
- 离线导入与在线安装走同一套预检、解压、原子切换与回滚路径（`import_archive` →
  `install_pack`），**不联网**，不要求 `archive.published=true`，也不校验自引用摘要；
  仍需通过兼容性/磁盘预检，仍会先停自有服务。
- 包内 `manifest.json` 的 `id` / `version` 必须与解压后的包内清单一致。

## 安全与事务

- **用户确认**：在线下载必须由 UI 传入 `consent=True` 且用户勾选确认框；管理器自身不会
  后台自动下载，未确认抛 `PackError(code="consent_required")`。每次下载/更新/离线导入前
  都弹确认框。
- **续传**：下载写入 `packs/.downloads/<name>.part` + `.part.json`；`resume=true` 时用
  HTTP `Range` 从断点续传；取消或断网保留 `.part`；按 `archive.urls` 顺序回退镜像。
- **校验**：下载完成校验文件大小与 SHA256（小写 64 位 hex）；大小不符或摘要失败丢弃损坏
  部分并报错，不会进入解压。
- **解压防护**：解压到 `packs/.staging/<id>-<version>-<nonce>/`；拒绝绝对路径、盘符、
  `..` 越界、符号链接（zip-slip）；解压总量上限 16 GB；校验入口文件存在及包内清单
  `id`/`version` 与索引一致。
- **原子切换与回滚**：先停自有服务 → 旧目录改名 `<dir>.backup-<old_version>` → staging
  原子改名到安装目录 → 写 `registry.json`（tmp + `os.replace`）→ 可选健康检查；
  健康检查失败或替换失败自动删除新目录并恢复 `.backup-<version>`，状态记为 `error`。
  `rollback.keep_previous` 控制是否保留旧版本备份。
- **磁盘预检**：所需空间 = 压缩包大小 + `requires.disk_mb` + 1 GB 余量
  （`required_disk_mb`）；不足时预检阻塞安装。
- **卸载**：先回调宿主停止自有服务（不碰外部服务）；「保留模型并卸载」把包内 `models/`
  移到 `packs/.models_keep/<id>/models`，重新安装时自动合并回去；「彻底删除」连同安装
  目录、备份目录与注册表记录一起清理。
- **约束检查**：平台、Python 版本区间与 ABI、主程序版本区间、GPU 厂商/总显存/空闲显存、
  内存、磁盘空间逐项检查，不满足时返回可读中文问题列表。

## manifest / index 字段与约束

索引 [packs/index.json](../packs/index.json) 顶层：`schema=1`、`description`、
`packs`（manifest 数组，`id` 不允许重复）。

单包 manifest 主要字段（校验规则见 `service_pack_manifest.py`）：

| 字段 | 说明与约束 |
| --- | --- |
| `schema` | 固定 `1` |
| `id` | `^[a-z0-9][a-z0-9._-]{0,63}$`（小写字母/数字/`._-`） |
| `kind` | `asr` 或 `tts` |
| `version` | `x.y.z` 语义化版本 |
| `title` / `description` | 展示名称与说明 |
| `core.min` / `core.max` | 兼容的主程序版本区间 |
| `python.min` / `python.max` / `python.abi` | 包内运行时 Python 版本区间与 ABI（如 `cp312-win_amd64`） |
| `platform` | 如 `win-x64` |
| `channel` | 默认 `stable` |
| `archive.name/size/sha256/urls/published` | 安装包文件名、字节数、SHA256、http/https 链接列表、是否已发布 |
| `license.name/url/accept_required` | 许可名称、链接、是否必须确认 |
| `install.dir/entry/args/health` | 安装子目录、入口（`runtime/python.exe`）、启动参数、健康检查 |
| `models[]` | 模型条目（`id`、`size`、`sha256`、`urls`、`dest` 相对路径） |
| `requires.gpu` / `ram_mb` / `disk_mb` | 显卡厂商与显存、内存、解压占用（MB） |
| `resume` / `rollback.keep_previous` | 是否允许 Range 续传 / 是否保留旧版本 |

`archive.published=false` 时允许 `size=0`、`sha256=""`、`urls=[]`，UI 禁用一键下载并
显示「安装包尚未发布」；`published=true` 时要求 `archive.name` 为单层安全文件名、
`size > 0`、`sha256` 为 64 位十六进制、`urls` 至少一个 http/https 链接。

## 构建与发布

1. 准备服务包源目录（如 `D:\packs\asr-qwen3-1.0.0`）：根目录含 `manifest.json`，
   以及 `runtime/python.exe`、入口脚本（`server.py` / `api_v2.py`，按 manifest
   `install.args` 解析），`models/` 可缺省。
2. 运行构建脚本（[build_service_packs.ps1](../scripts/build_service_packs.ps1)）：

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\build_service_packs.ps1 `
     -SourceDir D:\packs\asr-qwen3-1.0.0 `
     -IndexPath packs\index.json `
     -OutDir dist-service-packs `
     -BaseUrl https://github.com/<org>/<repo>/releases/download/<tag>
   ```

   脚本把源目录内容压成根相对路径的 zip（不含外层目录名，压缩级别 Optimal），输出到
   `dist-service-packs\<archive.name>`；计算大小与 SHA256；回填索引该条目的
   `archive.name/size/sha256/urls` 并设 `published=true`；以 UTF-8 无 BOM 写回索引。
   提供 `-BaseUrl` 时 `urls` 写为 `@("$BaseUrl/$archiveName")`；省略时保留原 `urls`，
   若原 `urls` 为空则报错。可用 `-PackId` 校验与 manifest `id` 一致。成功输出 JSON 摘要
   （`id/version/archive/outPath/size/sha256/indexPath`），失败打印中文错误并 `exit 1`。
3. 把 zip 上传到对应 Release，并提交更新后的 `packs/index.json`。
4. 多镜像发布：在 `archive.urls` 追加镜像链接（校验和不变，无需重新打包）；客户端按顺序
   回退。
5. 发布后每次下载/更新前仍由 UI 弹出确认框，用户勾选后才联网下载。

**当前仓库状态**：`packs/index.json` 中 `asr-qwen3`、`asr-whisper`、`tts-gpt-sovits`
三包均为 `published=false`（`size=0`、`sha256=""`、`urls=[]`），安装包尚未构建上传；
代码、构建脚本与门禁测试已完成，发布时构建并上传 zip 后按上述命令回填索引即可。

## 测试入口

- [tests/test_service_pack_manifest.py](../tests/test_service_pack_manifest.py)：清单/索引校验与兼容性检查
- [tests/test_service_pack.py](../tests/test_service_pack.py)：下载续传/校验/解压防护/原子切换/回滚/卸载/离线导入
- [tests/test_service_pack_host.py](../tests/test_service_pack_host.py)：索引定位、推荐方案、后台安装作业
- [tests/test_service_pack_ui.py](../tests/test_service_pack_ui.py)：卡片状态文案、确认弹窗、进度/取消/卸载/导入
- [tests/test_onboarding_voice.py](../tests/test_onboarding_voice.py)：首次向导语音二选一与本地包下载确认
