# PR 报告：阶段 2 — 麦克风采集 + 能量端点 + 豆包云流式 ASR（M1 headless 链路）

> **基线**：`c96c402`（main，基线修复后全绿 9061P/0F）
> **分支**：`feat/voice-phase2-mic-asr`　**日期**：`2026-12-17`
> **范围**：新增 4 个实现文件 + 3 个测试文件；依赖/构建各 1 行；文档回写
> **关联**：[`../IMPLEMENTATION-BLUEPRINT.md`](../IMPLEMENTATION-BLUEPRINT.md) §3.1–3.3/§11 阶段 2；[`../HANDOFF-PROMPT.md`](../HANDOFF-PROMPT.md) §十一；
> 协议参照用户 `D:\PYMSS-RVC\douyin-live\asr_doubao_stream.py`/`asr_stream.py`（2026-11-08/11-17 实测）

## 一、核心特性

M1 链路 headless 跑通：麦（ctypes waveIn）→ 能量端点（短/长静音双档）→ 豆包云流式 ASR（WS），
边说边出 partial、句末出带标点终句，每句自动开/关会话（按时长计费门控）。

| # | 能力 | 实测 |
|---|---|---|
| 1 | 采集 | 60 帧/6s（100ms/帧精确），峰值 RMS 2078 |
| 2 | 端点 | probable 300ms / definite 700ms / resume 作废，事件链正确 |
| 3 | 云 ASR | 3 句终句 0 错误；**端点后等待 78/91ms**（目标≈0 达成）；建连 220–270ms |

**红线 / 不变量**：桌宠本体零 torch/重模型（aiohttp 复用 edge-tts 既有依赖）；顶层轻 import（aiohttp 惰性到会话线程）；
密钥进 keyring 不落盘；既有产品代码零改动（纯新增包 + 依赖声明）。

## 二、修改文件说明

### 实现（全部新增，`pet/voice_chat/`）

| 文件 | 增删 | 改动意图 |
|---|---|---|
| `__init__.py` | +6 | 包标记，顶层轻 import 纪律声明 |
| `mic.py` | +219 | ctypes waveIn 采集：WAVEFORMATEX(_pack_=1)/WAVEHDR/WAVEINCAPSW 结构体、4×100ms 缓冲轮转、WIM_DATA 回调拷贝入队+重挂、400ms 预录环、设备枚举、MicUnavailable 失败路径、stop 全收尾 |
| `endpoint.py` | +79 | 纯逻辑能量端点状态机：frame_rms（array+math，无 audioop 弃用问题）、按字节累计静音（不假设固定帧长）、probable/definite 各发一次、resume 重置、阈值/毫秒全注入（config 接线属阶段 6） |
| `asr.py` | +445 | 豆包协议（frame/parse_frame/_layout 长度校验/utterances/describe_error）+ 线程 asyncio 会话壳（start/feed/stop/join，关闭路径全超时上限）；改写自用户 douyin-live 实测实现，aiohttp 惰性导入 |

### 测试（全部新增）

| 文件 | 增删 | 覆盖 |
|---|---|---|
| `tests/test_voice_chat_endpoint.py` | +91 | 8 例：RMS 已知幅度、纯静音、probable→definite 时序、resume 作废与重新触发、阈值边界、自定义阈值、碎片帧按字节累计、definite 后新回合 |
| `tests/test_voice_chat_mic.py` | +78 | 9 例：帧常量、WAVEFORMATEX 18 字节 ABI、WAVEHDR 指针宽度、WAVEINCAPSW 布局、预录环、非法设备失败路径、设备枚举、空 stop 安全 |
| `tests/test_voice_chat_asr.py` | +136 | 12 例：帧头字节、JSON+gzip 往返、音频帧、带序号响应帧、**flags=0 带序号错误帧布局**（2026-11-17 实测坑）、utterances 终句/中间/兜底、describe_error 四路、无 key 抛 AsrUnavailable、availability、终句去重、空 stop 安全 |

### 依赖 / 构建 / 文档

| 文件 | 增删 | 改动意图 |
|---|---|---|
| `requirements.txt` | +5 | 显式声明 `aiohttp>=3.9`（voice_chat 直接 import，守卫口径；本是 edge-tts 传递依赖） |
| `scripts/build_onedir.ps1` | +1 | `--collect-all aiohttp`（显式保险，edge_tts 已连带收集） |
| `HANDOFF-PROMPT.md` | +4/−1 | §十一 阶段 2 状态回写 |

### 未改动（故意）

- 既有产品代码零改动：本阶段纯新增包，ChatService/气泡/设置接线属阶段 3–6。
- `scripts/slim_bundle.py`：C13 复查三表无 aiohttp 条目（不被删、不在禁单、无需加必需），不改。
- 硬件采集与 WS 网络路径不进单测（无确定性麦克风/网络边界），由 headless 脚本 + 用户亲测覆盖。

## 三、实现要点

- **WIM_DATA 实测坑（本机修复）**：waveIn 回调缓冲完成消息本机实测送 **0x3C0**（MM_WIM_DATA 旧值），
  按部分 SDK 文档的 0x3C2 匹配会**静默丢全部帧**（open/prep/add/start 全 rc=0、缓冲 flags=0x3 已填充，
  但回调消息值不匹配）。修复：`_WIM_DATA_VALUES=(0x3C0, 0x3C2)` 两者都认，真判据是 WHDR_DONE+dwBytesRecorded。
  诊断证据：最小探针回调消息 `[958, 960, 960, 960, 960]`（958=WIM_OPEN，960=0x3C0）。
- **WAVEFORMATEX 必须 `_pack_=1`**：Windows 多媒体结构体 1 字节对齐（ABI 18 字节），ctypes 默认 4 对齐补位成 20。
- **协议布局长度校验**：错误帧可能 flags=0 却带序号，`_layout` 以「长度字段==剩余字节」精确匹配定布局，不靠 flags 猜。
- **计费门控**：definite_end 即 stop() 关会话；关闭路径排空 1s/EOS 2s/终句 4s/关闭 2s 全有上限，线程不泄漏。
- **设备选择**：本机默认 WAVE_MAPPER = NVIDIA Broadcast 虚拟麦（不交付音频），物理麦 = 设备 1 Newmine；
  headless 以参数选设备；设置页设备选择属阶段 6（`voice_chat_input_device` 键已在蓝图 §5.1）。
- **备选与否决**：websockets 新依赖被否（aiohttp 已在 venv，edge-tts 带入，零新增体积）；
  audioop 弃用（3.13 移除）→ RMS 用 array+math 自算。

## 四、性能分析

**方法（可复现）**：`.venv\Scripts\python.exe -c "import timeit; from pet.voice_chat.endpoint import frame_rms, EndpointDetector; ..."`（20000 次均值）
环境：Windows 11 / Python 3.12.10 / aiohttp 3.14.5 / pytest 9.2.0

| 指标 | 实测 | 归属 |
|---|---|---|
| frame_rms（3200B 帧） | **43.9µs/帧** | 新增热路径，每 100ms 一次 → CPU 占空比 0.044% |
| EndpointDetector.feed | **44.1µs/帧** | 同上 |
| 采集帧率 | 60 帧/6s（100ms/帧精确） | 新增 |
| 建连（speech_start→会话就绪） | 220–270ms | 新增，每句一次 |
| **端点后等待（final−definite_end）** | **78ms / 91ms**（第 3 句 final 先于本地 definite 到达） | 核心指标，目标≈0 达成 |
| 全程（含用户说话时长） | 4777 / 2791 / 3387ms | 用户说话时长主导，非管线延迟 |
| 全量套件 | 9092P/0F/18S，1741.17s（基线 9061P，1653.50s；+31 例新测试） | 既有+新增 |

**结论**：① 稳态开销：端点 44µs/100ms 帧（0.044% CPU），采集回调仅拷贝+入队；② 新增路径成本：建连 ~250ms/句、
WS 推流 100ms 一包；③ 新系统调用/网络：waveIn 回调线程 + 每句一条 WS（definite 即关，计费受控）；④ 内存：4×3200B 缓冲 + 400ms 预录环 + 音频队列（有界消费），无增长型缓存。

## 五、实机运行记录

- **根因现场复现**（无帧诊断，原始输出）：`wavein_diag.py` → open/prep/add/start 全 rc=0，
  回调消息 `[958, 960, 960, 960, 960]`，缓冲 flags `['0x3','0x3','0x3','0x3']` recorded `[3200,3200,3200,3200]`
  → 缓冲在填充、消息值 0x3C0 与常量 0x3C2 不匹配 = 丢帧根因。
- **修复后探针**：设备 1（Newmine）60 帧/6s，逐秒 RMS 460/361/786/1810/1323/2078（用户说话清晰捕获）。
- **headless 验收**（设备 1，原始日志 `.scratch/stage2/asr-headless.log`）：
  `FINAL: 我觉得这个中心的大树做的特别好。(端点后等待 78ms)`、`FINAL: 呃，把它的设定改为。(91ms)`、
  `FINAL: 这个少女所创作的所有。(先于本地端点)`；收尾 finals=3 errors=0。
  前两次短促发声无终句（音频太短，预期边界）。
- **用户可见行为确认**：转写质量门（文本与用户实际说话一致性）**待用户确认**；延迟/事件链已实测如上。
- **边界/失败路径**：非法设备 9999 → MicUnavailable（单测）；无 key → AsrUnavailable（单测）；
  flags=0 带序号错误帧 → 长度校验正确定位（单测）。
- **无法自动验证的能力**：硬件采集与 WS 网络路径无确定性 CI 边界，按 AGENTS.md 口径由 headless+用户亲测覆盖（已做）。

## 六、测试与验证

| 门 | 命令 | 结果 |
|---|---|---|
| 静态检查 | `.venv\Scripts\python.exe -m ruff check pet/ tests/` | All checks passed! |
| 聚焦 | 三个新测试文件 + test_runtime_dependencies + test_architecture | 47 passed（开发期红→绿逐模块） |
| 受影响族复跑 | endpoint ×2 / mic ×3 / asr ×1（开发期）；新测试均纯逻辑无线程时序 | 全绿；硬件/网络路径不在单测族 |
| 全量 | `python -m pytest -q`（offscreen） | **9092 passed, 18 skipped, 0 failed，1741.17s** |
| 架构红线 | test_architecture.py（含在全量） | 绿（顶层轻 import 守卫通过） |
| 依赖守卫 | test_runtime_dependencies.py | 绿（aiohttp 已声明） |

## 七、已知限制与后续

- 设备选择 headless 用参数；设置页 `voice_chat_input_device` 属阶段 6。本机默认虚拟麦不交付音频，
  阶段 6 默认值/探测应优先物理设备或暴露选择（已记录）。
- partial 重复帧（服务端同文本多帧）：阶段 3 服务层去重。
- 推测转写复用（Amadeus 式短静音抢跑整段转写）对本地整段 ASR 收益最大，属阶段 8；云流式本身已低延迟。
- 语义端点（smart-turn v3 等，难题①）与 backchannel 区分（难题⑥）属后续优化，本阶段能量端点已达标。
- 转写质量门待用户确认；确认后合并 main。

## 八、风险与回滚

- 纯新增包 + 2 行依赖/构建登记，既有产品代码零改动；无新配置键、无迁移、无落盘状态。
- 密钥在 keyring（ref `voice_chat/doubao_key`），不随仓库；回滚不残留。
- 回滚：`git revert` 合并提交即可（新包整体移除，requirements/build 两行还原）；aiohttp 仍由 edge-tts 带入，无依赖残留。