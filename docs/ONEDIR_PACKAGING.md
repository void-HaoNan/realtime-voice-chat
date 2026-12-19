---
AIGC:
    Label: "1"
    ContentProducer: 001191440300708461136T1XGW3
    ProduceID: e1503192c50cbf4a9392ca071882b90f_d44cd8a3b12211f18039525400461939
    ReservedCode1: 5WS8ZIlf31sY8kOZGi3OuLj7wtTR4orlRD+uQa4vpN/zbG9icu3IcPiWHfrwX3FNAnkDwfOlDoaC6pO5on6QU9u6BhQY8Zvk9FgkMQ7xBy5xT9qvgmVNFq1i/Rd205JLy3QoCQjQoilIbKr0n59e8Zxm5NeUzvEkLeDmjfwJRUMj8DxzCVnfPdOP0Hs=
    ContentPropagator: 001191440300708461136T1XGW3
    PropagateID: e1503192c50cbf4a9392ca071882b90f_d44cd8a3b12211f18039525400461939
    ReservedCode2: 5WS8ZIlf31sY8kOZGi3OuLj7wtTR4orlRD+uQa4vpN/zbG9icu3IcPiWHfrwX3FNAnkDwfOlDoaC6pO5on6QU9u6BhQY8Zvk9FgkMQ7xBy5xT9qvgmVNFq1i/Rd205JLy3QoCQjQoilIbKr0n59e8Zxm5NeUzvEkLeDmjfwJRUMj8DxzCVnfPdOP0Hs=
---

# 打包、分发与更新指南（onedir / 安装包 / 服务包 / 在线更新）

> 本文件合并了原 `SERVICE-PACKS.md`、`ONLINE-UPDATE.md`、`AGENT-RELEASE-HANDOFF.md`、
> `PACK-PUBLISHING.md`、`ASSET-PIPELINE.md`；五份原文档已归档到 `docs/history/archive/`（保留原文件名）。
> 代码契约以 `packs/index.json`、`realtime_voice_chat/service_pack*.py`、`pet/service_pack_host.py`、
> `pet/updater.py`、`scripts/verify_bundle_runtime.py` 为准；Android 原生包见 [ANDROID.md](ANDROID.md)。

## 1. 构建产物与平台

### 1.1 产物、脚本与变体

目标：**运行期零解压**——onedir 直接从安装目录加载，不产生 `C:\...\Temp\_MEI*`。

| 平台 | 脚本 | 产物与要点 |
|---|---|---|
| Windows | `scripts/build_onedir.ps1` | `dist-onedir\<name>\` + `-portable.zip` + Inno Setup `-setup.exe` |
| macOS | `scripts/build_macos.sh` | `dist-onedir\<name>.app`；签名前写 `LSUIElement=true` |
| Linux | `scripts/build_linux.sh` | `dist-onedir\<name>\`；PyInstaller 忽略 `--icon`，图标靠 `--add-data` |

- 四变体：`webm-chat`（默认）、`webm`、`gif-chat`、`gif`（`-Gif` 先强制生成 GIF 素材）。chat 用
  `packaging/pet_entry.py`；no-chat 用 `packaging/pet_entry_no_chat.py`，**只排除 `pet.chat`**
  （配置迁移对缺失 `pet.chat` 跳过 keyring 迁移，其余导入错误仍抛出）。
- 核心 onedir 由 PyInstaller 自带 CPython 运行时与依赖，不依赖系统 Python；语音服务包另带独立
  Python 运行时（§2）。
- 排除清单：打包机上的 ML/数据科学栈（`torch` / `transformers` / `datasets` / `langchain*` /
  `pandas` / `numba` / `spacy` / `playwright` 等）、其它 Qt 绑定（`PyQt5` / `PyQt6` / `PySide2`）
  与 matplotlib/jupyter 链、`django` / `hypothesis`。`numpy` / `cv2` 是本地 OCR 随包依赖，
  核心 onedir **排除语音 ML 运行时**（`faster_whisper` / `ctranslate2` / `torch` / `transformers` /
  `qwen_asr` 等），`requirements-voice-packs.txt` 仅用于开发/服务包构建；语音组件由向导外部一键下载。
  OCR 的 `tokenizers` 仍需随包（记忆语义编码器使用）：
  `tokenizers` 并 `--hidden-import realtime_voice_chat.asr_worker` / `qwen3_asr_worker`；
  Qwen3 重模型与 GPT-SoVITS 走服务包，不随核心包。
- 包体瘦身（默认开启，`-SkipSlim` 可关）：构建后自动跑 `scripts/slim_bundle.py`，移除 Qt Quick/QML、
  VirtualKeyboard、Qt6OpenGL、Qt6Pdf、`opengl32sw.dll`、非中英翻译、PIL `_avif`、OpenCV 的
  `opencv_videoio_ffmpeg*.dll`；移除前做 pefile 反向 import 闭包校验与必需清单校验，任一失败即中止。

### 1.2 图标、资源、OCR 与帧序列供给

- **运行期应用图标**：`scripts/make_icon.py` 生成 `assets/icon.ico`；`--icon` 只决定 exe / `.app`
  文件图标，窗口标题栏由 `pet/application_icon.py::load_application_icon()` 从
  `<_MEIPASS>/assets/icon.ico` 读取。三端脚本都带 `--add-data "assets/icon.ico;assets"`
  （POSIX 为 `assets/icon.ico:assets`），目标路径唯一真相源是
  `APPLICATION_ICON_RELATIVE_PATH = ("assets", "icon.ico")`；守卫 `tests/test_application_icon.py`。
  缺这一行构建不报错，图标静默消失。
- **角色素材**：非 GIF 变体 `--add-data` 整树打包 `assets/characters`（WebM 源），GIF 变体
  打 `assets/characters_gif`。`assets/characters/<角色>/frameseq/` 是刻意不入库的派生产物：
  CI 与干净克隆构建前跑 `python scripts/prepare_frameseq_bundle.py --character shenshen`
  （先验→缺才转 `tools/convert_frameseq.py --include random,events`→转完再验；
  `--print-cache-key` 供 `actions/cache`）；三端构建脚本在 PyInstaller 前硬门
  `scripts/check_frameseq_bundle.py`，非零即中止（GIF 变体跳过）。
- **本地 OCR 模型**：`resources/rapidocr_models/` 下三个 ONNX（`PP-OCRv6_det_small.onnx`、
  `PP-OCRv6_rec_small.onnx`、`ch_ppocr_mobile_v2.0_cls_mobile.onnx`）与许可文本；三端脚本打包
  该目录，并显式补 `rapidocr` 的 `config.yaml` / `default_models.yaml` 到 `rapidocr/`；
  `--hidden-import pet.screen_capture.ocr` / `ocr_worker` 决定整条 OCR 依赖链是否进包。
  门禁 `scripts/verify_rapidocr_models.py` 在 PyInstaller 前后各跑一次（产物侧 `--app-dir`
  判引擎模块 + 模型 sha256 + 配置），判据来自 `pet/screen_capture/ocr.py`。
- **PresentMon（仅 Windows）**：`resources/presentmon/PresentMon-2.6.0-x64.exe` + `LICENSE.txt`，
  `scripts/verify_presentmon.py` 在构建前与产物里各验一次（名称 / sha256 / x86-64）；
  非 Windows 不打包，`pet/game_fps.py` 按不支持降级。
- **其它随包数据**：`assets/sounds`、`assets/chat`、`assets/big_blue_fat_fish`、
  `pet/persona_presets`、`pet/menu_templates`、`integrations`、`packs`；chat 变体另带
  `pet/chat/*.qss`。
- **许可与声明**：三端都 `--add-data` 仓根 `LICENSE` 与 `THIRD_PARTY_NOTICES.md` 到 `.`
  （Windows `LICENSE;.`，POSIX `LICENSE:.`），落在 `_internal/`。内置点击音的 MIT 正文
  在 `THIRD_PARTY_NOTICES.md` 第 1 节；漏打不会报错，守卫
  `tests/test_packaging_keyring_notices.py`。

### 1.3 本轮新增模块打包门禁

- **三端一致 hidden-import**（`build_onedir.ps1` / `build_linux.sh` / `build_macos.sh`）：
  `realtime_voice_chat.gpu_gate`、`asr_filter`、`service_pack_manifest`、`service_pack`、
  `qwen3_asr_worker`、`asr_worker`；`pet.onboarding_wizard`、`voice_fallback`、
  `voice_fallback_dialog`、`settings_environment`、`settings_draft`、`settings_memory_domain`、
  `service_pack_host`、`service_pack_ui`、`screen_capture.ocr`、`screen_capture.ocr_worker`；
  `pet.memory.service`、`store`、`migrate`、`policy`、`retrieval`、`embedding`、`extract`、
  `consolidate`（记忆 P1 关键模块，函数内/动态导入静态分析收不全）。
- **`--add-data packs`**：Windows `packs;packs`，POSIX `packs:packs`。`packs/index.json`
  查找顺序：`DSH_PET_PACKS_INDEX` → `<_MEIPASS>/packs/index.json` → exe 同目录 → 仓库根。
- **产物运行时门禁** `scripts/verify_bundle_runtime.py`：构建前 `--environment`，PyInstaller
  后 `--app-dir <产物>`；缺模块退出码 4。清单常量：
  - `MINIMUM_MODULES`：`keyring`、`keyring.backends`、`aiohttp`、`aiohttp.client`、`certifi`；
  - `BUNDLED_APP_MODULES`：上述公共模块（含 8 个 `pet.memory.*` 关键模块；`gpu_gate`/`asr_filter`/
    4 个 service_pack 模块/6 个 pet 设置向导回退模块等），所有变体必须存在；
  - `CHAT_APP_MODULES`：`pet.chat.ai_context`、`pet.chat.http_pool`，仅产物含 `pet.chat` 时要求；
  - `WINDOWS_ONLY_MODULES`：`win32ctypes.pywin32.win32cred`（仅 Windows 目标要求）。
- **`keyring` 三端四变体都必须随包**：无条件 `--collect-all keyring`，任何排除清单都不得
  含 `keyring`；Windows 另 `--collect-all win32ctypes`，`requirements.txt` 声明
  `pywin32-ctypes`。原因：设置页在独立进程，豆包等收费 TTS 的 API Key 必须跨进程落系统
  钥匙串；缺它时界面报「已保存」而主进程永远读不到。
- 测试守卫：`tests/test_new_modules_packaging.py`（三端 hidden-import 与门禁清单）、
  `tests/test_packaging_keyring_notices.py`（keyring/许可）、`tests/test_verify_bundle_runtime.py`、
  `tests/test_verify_rapidocr_models.py`、`tests/test_application_icon.py`。
- 新增懒加载/动态入口模块时：同步三端 `--hidden-import`、`verify_bundle_runtime.py` 清单与
  本文档；新增第三方依赖须同步随包与 `THIRD_PARTY_NOTICES.md`。

### 1.3.1 记忆系统 P1（`pet.memory`）打包与评测

- **已登记模块**：`pet.memory.service`、`store`、`migrate`、`policy`、`retrieval`、`embedding`、
  `extract`、`consolidate`、`scheduler`、`sinks`、`voice_adapter` 已进三端 `--hidden-import`、
  `verify_bundle_runtime.BUNDLED_APP_MODULES` 与 `tests/test_new_modules_packaging.EXPECTED_BUNDLED`；
  缺任一模块产物门禁退出码 4。除惰性可选的 `onnxruntime`/`tokenizers` 外仅标准库；
  `requirements.txt` 已显式声明 `tokenizers>=0.19`。
- **真实语义模型资源**：`resources/memory_models/` 已放置 `bge-small-zh-v1.5-int8.onnx`
  （23,903,394 字节，SHA256 `b9837c19…7ebb5`，来源 `Xenova/bge-small-zh-v1.5` onnx int8 +
  `BAAI/bge-small-zh-v1.5` tokenizer/config，MIT，详见 `NOTICE.md`/`LICENSE` 与
  `THIRD_PARTY_NOTICES.md` 第 10 节）、`tokenizer.json`、`config.json`、`tokenizer_config.json`、
  `special_tokens_map.json`、`manifest.json`。三端构建脚本增加
  `--add-data resources/memory_models`；`verify_bundle_runtime.py` 增加模型目录/清单/大小/SHA256
  门禁（失败退出码 6，`--environment` 校验源资源，`--app-dir/--exe` 校验产物载荷）。
- **评测接入**：`tests/memory_eval/harness.py` 提供真实 `MemoryService` 后端
  `RealMemoryServiceBackend` / `real_memory_backend_factory` 与迁移/BM25 回退探针；
  `scripts/run_memory_eval.py` 默认 `--backend real`（100 例真实端到端，模型缺失自动 BM25），
  可选 `--backend offline`；`tests/test_memory_eval_real_service.py` 验证真实端到端阈值。
- **运行实现**：`ChatMemory` 已彻底 SQLite 化（旧 JSON 运行时实现/兼容分支删除，只保留旧
  `memory.json` 一次性迁移到 `memory[-实例].db` 并 `.migrated`）；`memory_recall.py` 为
  `pet.memory.text/retrieval` 薄 re-export；`memory_extract.py` 复用 `pet.memory.extract`；
  文件解读/弹幕/屏幕/主动识屏经 `pet/memory/sinks.py` 写入；旧 `ProactiveMemory` JSON 实现与
  `pet/proactive/memory.py`、`pet/narrow_lock_retry.py` 已删除；语音经 `voice_adapter` 可选接入；
  sleep-time 调度 `pet/memory/scheduler.py` 已接 `pet/app.py`（空闲 10 分钟/每日单飞整理、退出
  flush + WAL checkpoint）；设置「记忆」域管理对话框支持搜索/导出/导入/归档恢复/彻底删除。

### 1.4 Inno Setup 安装包（Windows 正式分发）

本机 `E:\tools\InnoSetup6\ISCC.exe`（免管理员）。通用脚本 `packaging\dsh-pet.iss`：

```powershell
E:\tools\InnoSetup6\ISCC.exe packaging\dsh-pet.iss
E:\tools\InnoSetup6\ISCC.exe /DMyAppShortName=dsh-pet-standalone-webm /DMyAppExeName=dsh-pet-standalone-webm.exe /DMyAppDir=..\dist-onedir\dsh-pet-standalone-webm "/DMyAppId={{ED2590E4-A968-4E8D-B7C4-75DFE012D0E9}}" "/DMyAppDisplay=dsh-pet-standalone (WebM)" packaging\dsh-pet.iss
E:\tools\InnoSetup6\ISCC.exe /DMyAppShortName=dsh-pet-standalone-gif-chat /DMyAppExeName=dsh-pet-standalone-gif-chat.exe /DMyAppDir=..\dist-onedir\dsh-pet-standalone-gif-chat "/DMyAppId={{7FE1EEDD-91DB-4F4B-834D-894DFE782256}}" "/DMyAppDisplay=dsh-pet-standalone (GIF Chat)" packaging\dsh-pet.iss
E:\tools\InnoSetup6\ISCC.exe /DMyAppShortName=dsh-pet-standalone-gif /DMyAppExeName=dsh-pet-standalone-gif.exe /DMyAppDir=..\dist-onedir\dsh-pet-standalone-gif "/DMyAppId={{308454BF-3FD5-4A30-B0FF-1D23BF31DCF1}}" "/DMyAppDisplay=dsh-pet-standalone (GIF)" packaging\dsh-pet.iss
```

webm-chat 走脚本默认值；`webm` 的 AppId 是 `ED2590E4-A968-4E8D-B7C4-75DFE012D0E9`（与
webm-chat 不同，避免互装覆盖卸载登记）。安装包：免管理员、默认
`%LOCALAPPDATA%\Programs\...`、可改盘符、开始菜单/桌面快捷方式、卸载前调
`--stop`（有界停止应用与自有外置服务）→ `--uninstall-cleanup`（自启项 / Claude hooks / DSH 桥接插件，日志写
`uninstall-cleanup.log`）、简体中文 + English；安装目录递归拷 onedir 整棵树。

### 1.5 冒烟、CI 与运行期注意

- 冒烟：启动 exe 8 秒存活；系统 Temp 与 exe 同目录无新增 `_MEI*`；退出后无残留进程；
  `_internal` 下有 `resources/presentmon/`、`resources/rapidocr_models/`、`rapidocr/*.yaml`、
  `assets/icon.ico`、`packs/index.json`、`LICENSE`、`THIRD_PARTY_NOTICES.md`、`keyring`；
  「截图 → 提取文字」可用；无 `fps-helper/`（提权助手已归档，权限由
  `pet/fps_permission.py` 一次 UAC 加组，不随包）。
- CI：`build-windows.yml` / `build-macos.yml` / `build-linux.yml` 支持手动
  `source_ref`（留空=触发 ref）与 `upload_artifacts`（默认 `false`；`v*` tag 推送始终上传）；
  `Publish Release` 只在 `push` + `refs/tags/` 执行；`pr-test.yml` PR 事件检出合并提交。
  三端构建前按 `--print-cache-key` → `actions/cache` → `prepare_frameseq_bundle.py` →
  构建的顺序执行；CI 不含启动/退出冒烟；macOS/Linux 须在对应 runner 验证。
- 运行期：`_MEI` 清理按归属标记（`_MEIPASS/.dsh-pet-runtime-owner`），无标记不动；
  `--stop` / `--uninstall-cleanup` / `--uninstall-data`（卸载弹窗询问保留配置/记忆/服务包/模型）/ `--settings` 在 `import pet.app` 前分流；开机自启无需 `start /D`。

## 2. 语音服务包

### 2.1 定位与目录

- 服务包是**独立目录 + 独立 Python 运行时**的下载/安装单元，当前三包：`asr-qwen3`
  （Qwen3-ASR-0.6B，需 NVIDIA 显卡）、`asr-whisper`（faster-whisper large-v3-turbo，CPU 可跑）、
  `tts-gpt-sovits`（GPT-SoVITS v2，需 NVIDIA 显卡）。核心 onedir 不打包 torch / Qwen3 /
  GPT-SoVITS；包内解释器 `runtime/python.exe`（POSIX `runtime/python`）始终优先，不回退系统 Python。
- 安装目录 `<数据目录>/packs/<install_folder>`（`install.dir` 缺省为包 `id`；Windows 默认 `%APPDATA%\dsh-pet-standalone`）；
  注册表 `<数据目录>/packs/registry.json`（不写 `config.json`，后者只存引擎选择与参考音频等偏好）；辅助目录
  `packs/.downloads/`、`.staging/`、`.models_keep/`、`<dir>.backup-<old_version>`。外部已运行的 GPT-SoVITS 只作客户端目标，不接管、不终止。
- 索引定位：`DSH_PET_PACKS_INDEX` > `<_MEIPASS>/packs/index.json` > exe 同目录 > 仓库根。

### 2.2 用户流程与状态

- **首次向导**第 3 页「语音配置（二选一，可稍后）」：① 填豆包语音 Key（只存 keyring）；② 下载本地语音包
  （展示显卡/推荐方案/大小/路径/许可，必须勾选确认框；未发布时只保存选择并提示稍后下载或离线导入）；③ 稍后配置。
- **设置卡片**（`pet/service_pack_ui.py`）：下载并安装 / 更新到 vX / 重新安装 / 取消下载 / 卸载（保留模型并卸载 /
  彻底删除）/ 离线导入。确认弹窗 `PackConsentDialog` 展示许可、大小、占用、路径、磁盘余量与预检结果，预检不过禁止
  勾选。安装后需重启语音对话或桌宠生效；GPT-SoVITS 另需配置 3–10 秒参考音频与逐字文本。
- 安装态：`not_installed`、`downloading`、`verifying`、`installing`、`installed`、`update_available`、
  `error`（失败保留旧版本，可重试或离线导入）。
- 本地服务**六态**（状态条）：`not_installed` 未安装 / `model_missing` 模型未下载 / `stopped` 未启动 /
  `starting` 启动中 / `running` 运行中（区分桌宠管理 / 外部启动）/ `detection_failed` 检测失败
  （`failed`/`probe_failed` 归入，显示原因）。

### 2.3 安全与事务

- **用户确认**：在线下载必须 UI 传 `consent=True` 且用户勾选；否则抛 `PackError(code="consent_required")`；
  每次下载/更新/离线导入前都弹确认框。
- **续传**：`packs/.downloads/<name>.part` + `.part.json`，`resume=true` 用 HTTP `Range` 续传；取消/断网保留
  `.part`；按 `archive.urls` 顺序回退镜像。
- **校验**：完成校验大小与 SHA256（64 位小写 hex），失败丢弃损坏部分，不进入解压。
- **解压防护**：解压到 `.staging/<id>-<version>-<nonce>/`；拒绝绝对路径、盘符、`..` 越界、符号链接（zip-slip）；
  总量上限 16 GB；校验入口文件与包内清单 `id`/`version`。
- **原子切换与回滚**：停自有服务 → 旧目录改名 `.backup-<old_version>` → staging 原子改名 → 写 `registry.json`
  （tmp + `os.replace`）→ 可选健康检查；失败删除新目录并恢复备份，状态记 `error`；`rollback.keep_previous` 控制保留备份。
- **磁盘预检**：所需空间 = 压缩包大小 + `requires.disk_mb` + 1 GB 余量。
- **卸载**：先停自有服务；保留模型时把 `models/` 移到 `.models_keep/<id>/models`，重装自动合并；彻底删除连同
  目录、备份与注册表记录清理。
- **离线导入**：`.rvcpack.zip` / `.zip`（根或单层子目录含 `manifest.json`，兼容 `pack.json`），与在线安装共用
  预检/解压/原子切换/回滚，不联网、不要求 `published=true`、不校验自引用摘要。
- **约束检查**：平台、Python 区间与 ABI、core 区间、GPU 厂商/总显存/空闲显存、内存、磁盘，不满足返回中文问题列表。

### 2.4 manifest / index

`packs/index.json` 顶层 `schema=1`、`description`、`packs[]`（`id` 不重复）。单包字段：
`schema`、`id`（`^[a-z0-9][a-z0-9._-]{0,63}$`）、`kind`（`asr`/`tts`）、`version`（`x.y.z`）、
`title`、`description`、`core.min/max`、`python.min/max/abi`、`platform`、`channel`、
`archive.name/size/sha256/urls/published`、`license.name/url/accept_required`、
`install.dir/entry/args/health`（ASR 参数占位符 `{host}/{port}/{model_dir}/{device}/{language}`）、
`models[]`、`requires.gpu/ram_mb/disk_mb`、`resume`、`rollback.keep_previous`。
`published=false` 允许 `size=0`、`sha256=""`、`urls=[]`，UI 禁用一键下载并显示「下载源尚未
发布」；`published=true` 要求单层安全文件名、`size>0`、64 位 hex、至少一个 http/https URL。

### 2.5 构建与发布

1. 准备源目录（如 `D:\packs\asr-qwen3-1.0.0`）：根含 `manifest.json`、`runtime/python.exe`、入口脚本与可选 `models/`。
2. 运行 `scripts/build_service_packs.ps1 -SourceDir ... -IndexPath packs\index.json -OutDir dist-service-packs -BaseUrl https://github.com/<org>/<repo>/releases/download/<tag>`
   （可选 `-PackId` 校验）：打根相对路径 zip（Optimal），计算大小与 SHA256，回填索引 `archive.name/size/sha256/urls`
   并设 `published=true`，UTF-8 无 BOM 写回；输出 JSON 摘要。
3. 上传 zip 到对应 GitHub Release，提交更新后的 `packs/index.json`。
4. 多镜像：在 `archive.urls` 追加镜像链接（校验和不变，无需重打包），客户端按顺序回退。
5. 发布后每次下载/更新仍弹确认框。**当前状态**：三包均 `published=false`（安装包尚未构建上传），核心构建不因此
   失败，发布时按上述步骤回填即可。

测试入口：`tests/test_service_pack_manifest.py`、`test_service_pack.py`、
`test_service_pack_host.py`、`test_service_pack_ui.py`、`test_onboarding_voice.py`。

### 2.6 外部语音组件一键下载（2026-12-19 方向调整）

用户决定：**对外只发布核心桌宠安装包**；ASR / TTS 语音组件全部外部下载安装，不随核心包分发、不要求上传服务包 zip。
首次向导第 3 页本地选项改为外部组件一键安装（`pet/voice_components.py`，纯 stdlib、无 Qt）：

- `asr-whisper`：从 `hf-mirror.com`（`HF_ENDPOINT` 可覆盖，失败回退 huggingface）下载 `mobiuslabsmobiuslabsgmbh/faster-whisper-large-v3-turbo`
  固定 revision 的 5 个模型文件（约 1.62GB）到 `<数据目录>/models/faster-whisper-large-v3-turbo`；运行时随核心包。
- `asr-qwen3`：下载 `Qwen/Qwen3-ASR-0.6B` 固定 revision 的 8 个文件（约 1.88GB）到 `<数据目录>/models/qwen3-asr-0.6b`；
  仅当当前环境具备 torch/transformers/qwen-asr 时启用，否则向导推荐自动回退 faster-whisper。
- `tts-gpt-sovits`：已有服务目录（设置里填过且含 `api_v2.py` + `runtime/python.exe`）直接识别就绪；否则一键下载
  GPT-SoVITS v5 整合包（约 10.6GB，hf-mirror 主源/huggingface 回退）到 `<数据目录>/cache/voice_components/`，
  用系统 `tar.exe`（bsdtar，支持 7z）解压到 `<数据目录>/packs/tts-gpt-sovits`，校验入口并回填 `voice_chat_tts_service_dir`。
- 下载均要求用户勾选许可确认；`.part` 原子落盘 + Range 续传、大小校验、磁盘预检、进度条/取消/重试/稍后继续；安装目录/配置写入与
  `settings_model_api` 现有服务目录/参考音频设置共享同一配置键。
- 旧服务包体系（`packs/index.json` + `service_pack*.py`）保留给离线导入/高级用户；当前三包仍 `published=false`，不再作为对外发布前置。

## 3. 更新与分发

### 3.1 三通道（互不覆盖）

| 通道 | 内容 | 校验/回滚 |
|---|---|---|
| 应用更新 | 核心 onedir + Inno Setup 安装包 + 便携包；`update.json` / GitHub Release | 每次运行检查一次新版本，有新版弹窗提示；自动更新默认关闭，开启后才自动下载/安装（仅空闲且非服务运行中）；HTTPS 可信域 + 大小 + SHA256；保留上一版安装包 |
| 服务包更新 | `packs/index.json` 独立版本；停自有服务 → staging → 原子换目录 → 健康检查 | 核心/Python/显存约束；SHA256 强制；失败恢复 `.backup`；下载前确认 |
| 私有插件更新 | 私有 `dsh-pet-live` 插件包，装到 `plugins/<id>/<version>`，仅已装/启用时更新 | 独立许可/最低 core/兼容范围/签名；公开核心不校验商业授权、不 import 私有包 |

### 3.2 应用更新协议（`pet/updater.py`）

- 入口：右键「检查更新」、更新气泡、设置页「更新」统一走 `pet.updater`；启动时检查一次
  新版本并弹窗提示；自动更新默认关闭。
- 查询：GitHub Releases API 与 jsDelivr 三个边缘节点（`cdn`/`fastly`/`gcore`）按序回退；
  全部 404 视为「暂无可用更新」，不报错、不误推上游包。本仓 `void-HaoNan/realtime-voice-chat`。
- manifest 支持旧版 `assets: {"文件名": URL}` 与新结构化资产（`fileName`、`urls[]`、`size`、
  `sha256`、`platform`、`kind`、`variant`）；`size`/`sha256` 是自动安装必要项。客户端只下载
  HTTPS 且位于可信域名（GitHub Release 资产、jsDelivr/Fastly/Gcore、`gh-proxy.com` /
  `mirror.ghproxy.com`）的地址，逐跳校验重定向；未知镜像只展示不执行。
- 下载到用户配置目录 `updates/`：先写 `.part`，校验大小与 SHA256 后原子改名；通过独立进程
  启动 Inno Setup 安装器（`CloseApplications=yes`，静默结束后重启）；失败/校验不符删除文件
  且不启动安装器，当前版本保留。
- GitHub 不可达：manifest 可走 jsDelivr；二进制镜像 URL 必须由发布者写入 `urls` 并把域名
  加入可信列表；Quark 网盘（`pan.quark.cn/s/68fc681ae486`）仅人工兜底，不参与自动安装；
  代理/VPN 排查见 [NETWORK-PROXY-AND-VPN-2026-09-22.md](NETWORK-PROXY-AND-VPN-2026-09-22.md)。

### 3.3 下载源最低成本方案与 Agent 维护交接

| 内容 | 主通道 | 备用/镜像 |
|---|---|---|
| 核心安装包/便携包 | GitHub Releases（免费） | 个人网站静态下载页链接 GitHub；网盘人工上传 |
| 应用更新清单 `update.json` | GitHub / jsDelivr | 同左（可信域 + 大小 + SHA256 不降级） |
| 服务包 | GitHub Releases / 固定静态清单 | jsDelivr / 网盘链接 |
| 私有插件包 `dsh-pet-live-<version>.zip` | 私仓 Release / 网站授权下载 | 微信/QQ 人工发送 |
| 授权/试用 | 本地状态 + 可选签名 license 文件 | 人工发放 |

- 网站已对 Agent 开放操作权限，Agent 可维护：下载页/版本号/更新说明/网盘与 GitHub 链接、
  上传 Release 与 `update.json`、生成并发放插件包、按三证据纪律记录每次发布、跑发布前门禁。
  **未经用户明确确认不执行不可逆操作**（删旧版本、改价格/许可、大规模群发等）。
- 标准发布流程：① 代码冻结与验证（ruff + 聚焦 + 全量分片 + 时序族×3，用户实机确认）；
  ② 更新 `pet/__init__.py` 版本、`update.json`、插件 manifest/许可、服务包索引并写 notes；
  ③ 构建三端产物并过 `verify_bundle_runtime.py` / `verify_bundle_qt.py` / OCR / 编码门禁，
  插件包单独构建校验；④ 上传 Release、更新网站与 `update.json`、发放插件包；⑤ 保留上一版
  安装包供回滚并记录发布日志（版本、资产、SHA256、兼容插件范围）。
- 发布前核对：manifest `version` 不低于 `pet.__version__`，chat/no-chat 文件名与产物一致，
  SHA256 按最终文件计算，URL 指向直接文件。

### 3.4 试用、买断与商业化边界

- **7 天全功能试用**：首次打开付费功能前提示；开启试用记录本地开始时间；到期关闭全部付费
  功能并在设置页展示购买链接/联系方式。
- **买断**：一次性购买包含所有版本更新；通过网站或微信/QQ 发送插件包/激活文件，用户导入
  后一键更新。当前不做强在线心跳，本地状态/签名 license 控制交付与到期；后续加强保护只放
  私有插件侧（离线签名/在线激活），公开核心不含业务逻辑或私钥。
- **核心与插件同步兼容**：插件 manifest 必填 `id`、`version`、`api_version`、`core_requires`、
  `schema_version`、`license`（含 `trial_days`/`edition`/`includes_updates`）、`integrity`
  （SHA256/签名）；主程序发布清单同时记录核心版本、插件 API 版本、已验证兼容的插件版本范围
  与服务包清单版本；保留至少一个向后兼容窗口；插件不兼容时核心不 import、不崩溃，插件页提示
  从网站/群获取新版；发布前跑兼容矩阵（旧 core+新 plugin / 新 core+旧 plugin），数据结构升级
  遵循 `schema_version` 迁移与备份回滚。
- **商业化边界**：公开仓 `realtime-voice-chat`（MIT）不含直播功能；私有 `dsh-pet-live` 插件单独许可、单独分发。
  插件数据只存本地，凭据走 keyring 插件命名空间；默认零遥测。

### 3.5 角色素材包发布与素材流水线

- **素材流水线**：AI 视频生成 10 秒绿幕（`#00FF00`、16:9、固定站位、首尾帧闭环）→ 抠像/
  归一化/转码为 640×360、24fps、VP9 alpha 透明 WebM（脚底对齐 y=330）→ 按
  `assets/characters/<id>/videos/{idle,turn,move,click,drag,random}/` 入库并维护
  `manifest.json`（可选 `body_box`）；GIF 变体跑 `python scripts/convert_to_gif.py --force --clean`。
  素材源自 `PC2005-cloud/dsh-pet`，新增/替换素材必须同步 `THIRD_PARTY_NOTICES.md`。
- **帧序列**：`python tools/convert_frameseq.py --character <id> --include random,events`
  产出到 `assets/characters/<id>/frameseq/`；编码档必须为当前档
  `libwebp lossless (bgra straight, unblend-white-v6)`，不一致须删目录重转，不得手改 meta。
- **打包与发布门**：`python scripts/build_character_pack.py --character shenshen --version 2.0.0 --url-base "https://github.com/void-HaoNan/realtime-voice-chat/releases/download/assets-v1"`
  （可选 `--variant`、`--app-min`，默认 `base` / `4.4.0`）。流程：收集 clip → core 闭包校验 →
  按 core/extraN 打 zip 到 `dist-packs/` → 发布门（真装进临时目录，校验解包预算/结构/身份/
  逐段摘要/首尾帧解码与画布/运行时采纳闸门）→ 更新仓库根 `packs-index.json`。
- **上架两步**：`gh release upload assets-v1 dist-packs/*.zip --clobber`（需先有 Release）；
  提交并 push `packs-index.json`（jsDelivr 有小时级缓存，急用可访问
  `https://purge.jsdelivr.net/gh/void-HaoNan/realtime-voice-chat@main/packs-index.json`）。
  需要仓库写权限；素材制作者本地完成产出/打包/过门后交给有权限者执行。
- `app_min` 只在用到新机制时抬高；纯数据新增（新动作、新角色、720p 高清包、`--variant winter`
  变体）不改。720p 素材须带按 1280×720 写的 `manifest.json`（body_box/head_box）。
- 常见发布门失败：`缺世代目录` → 跑 convert；`档位不符` → 删 frameseq 重转；`帧数不符` →
  重转该段；`帧率不一致` → 统一帧率；`core 分件缺必需动作类` → 补 idle/move/turn/click/drag；
  `运行时采纳闸门不过` → 重转；`同路径不同内容` → 抬版本号重发。
- 发完自验：确认 jsDelivr 上 `packs-index.json` 有新条目 → 设置「角色与素材」出现可下载 → 下载分件显示
  「已安装，重启后生效」→ core 全装后「使用这套」并重启，日志出现 `素材加载完成：<角色> N 段动画`。
  禁止手改 `packs-index.json` 的 sha256/bytes、复用旧版本号、改 zip 目录结构或绕过发布门（`--skip-verify` 仅调试）。

## 4. 归档说明

原文档已移动到 `docs/history/archive/`（保留原文件名）：`SERVICE-PACKS.md`、`ONLINE-UPDATE.md`、
`AGENT-RELEASE-HANDOFF.md`、`PACK-PUBLISHING.md`、`ASSET-PIPELINE.md`。本文为后续维护入口，引用旧路径处逐步改指向本文。

*（内容由AI生成，仅供参考）*


## 5. Phase 3/4 收尾（2026-12-19）

- **私有直播插件**：公开核心新增 `pet/plugin_api.py`、`pet/plugin_host.py`、`pet/plugin_license.py`（manifest 校验/兼容窗口/SHA256/可选 Ed25519/目录逃逸拒绝/未启用不 import/手动启用 `plugins.json`/能力门控/keyring 命名空间/许可 7 天试用与买断本地状态）；`realtime_voice_chat/arbiter.py`+`service.py` 改为通用 `TurnArbiter`/`submit_external(TurnProposal)`，删除公开仓全部 `danmaku_source/danmaku_login/douyinlive_service/relevance/cli_install.py` 与桌宠弹幕登录/设置 UI；`pet/app.py` 接入 PluginHost 生命周期与外部回合转发，`modern_settings_dialog.py` 追加已启用插件设置域页。私有仓位于 `D:\Users\21903\Documents\dsh-pet-live`（`manifest.json`/`LICENSE`/`dsh_pet_live/{sources,policy,orchestrator,settings,license,dashboard}`/`scripts/build_plugin_package.py`），含 P1–P4 分层/去重/限流/批窗/有界队列/TTL/注入隔离/指标与试用/买断测试。
- **设置页模型列表**：`pet/chat/providers.py` 新增 OpenAI 兼容 `/models` 拉取与中文错误（401/404/429/超时/网络/证书/重定向/过大/无效 JSON、Key 脱敏），`ModelListDialog` 按能力过滤（对话/视觉），测试连接/获取列表使用草稿不落盘、不清「已修改」。
- **三通道更新**：`pet/updater.py` / `pet/update_settings.py` 实现应用（仅 stable、每次运行检查一次、自动更新默认关、空闲且无服务运行才执行、保留上一版/失败恢复/回滚）、服务包（index 独立版本、停服务→staging→原子切换→健康→.backup 恢复）、插件（仅已装启用、manifest/license/兼容/可选签名、不 import 私有包）三通道 `UpdateManager`/缓存/退避；`UpdatePage` 展示三通道状态与更新按钮；配置键 `update_auto_update`/`update_channel` 已登记；`pet/app.py` 启动检查/恢复/自动更新 tick 已接线。
- **打包/安装器/合规**：`packaging/dsh-pet.iss` `AppPublisher=realtime-voice-chat contributors`、`LicenseFile`/`InfoBeforeFile(PRIVACY.md)`/`InfoAfterFile(THIRD_PARTY_BUNDLE.md)`、卸载顺序 `--stop`→`--uninstall-cleanup`→`--uninstall-data`（中文弹窗询问保留数据）；`pet_entry*.py` 增加早分流 `--stop`/`--uninstall-data`；`scripts/verify_bundle_runtime.py` 增加核心禁 ML 模块/目录门禁（退出码 4/6/7）；新增 `scripts/audit_dist.py`、`scripts/release_gate.py`；新增 `PRIVACY.md`、`TRADEMARK.md`、`THIRD_PARTY_BUNDLE.md`；依赖拆分 `requirements-voice-packs.txt`。
