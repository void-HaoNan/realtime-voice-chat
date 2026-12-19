# 实时语音聊天 · realtime-voice-chat

> **定位**：一个**实时语音聊天引擎**——麦克风采集 → 能量端点 → 流式 ASR → LLM 抢跑 → 分句 → 流式 TTS → 播放 → 打断（barge-in）→ 弹幕仲裁 → 多轮上下文。
> **桌宠是默认输出适配器**：同一套核心引擎可挂桌宠（PySide6 悬浮窗 + 气泡字幕），也可被任意无界面的宿主（headless CLI / 机器人 / 语音面板）复用。

当前版本：**v0.1.0**（新仓首个版本；代码继承自旧仓 `dsh-pet-voice` 1.0.2，基线为上游 `MerZlin/dsh-pet-indesktop` v4.4.0 快照）。

---

## 它解决什么

- **像打电话一样说话**：说完一句（能量端点）立刻识别、立刻开抢跑生成、按子句流式出声；不等整段文字。
- **能被打断**：播放中用户开口，能量阈检测到后立即停播/取消当前轮，并重臂 ASR 接收新一句。
- **直播弹幕插件（可选）**：B站直播间与抖音（本机 `douyinLive` 外部服务）来源已迁入私有插件仓 `dsh-pet-live`，公开核心不含直播实现；安装并手动启用 `live_danmaku` 功能后，麦克风绝对优先、麦可打断外部回合、混合回复。
- **有上下文**：内存滚动窗口（12 轮 / 2000 字成对裁剪），播出才入史，人设恒在首位；0–48 轮首 token 无明显增长。
- **可插拔输出**：核心包不依赖 Qt；桌宠适配器提供悬浮窗、字幕式气泡、独立设置页与在线更新。

---

## 架构

```mermaid
flowchart LR
    subgraph CORE["核心 realtime_voice_chat/（仅 stdlib + aiohttp，零 Qt）"]
        MIC[mic 麦克风采集<br/>waveIn / ctypes] --> EP[endpoint 能量端点<br/>160ms/450ms]
        EP --> ASR[asr 豆包云流式 ASR<br/>WS bigmodel]
        ASR --> SVC[service 编排<br/>抢跑 / generation 令牌 / 抢断]
        LLM[llm 适配注入<br/>DeepSeek 流式] --> SVC
        SVC --> SPLIT[speech_text 分句<br/>首碎片 6 字 / 奈飞 32 字]
        SPLIT --> TTS[tts provider<br/>本地 GPT-SoVITS / 豆包云 3.0]
        TTS --> PLAY[player + winmm<br/>waveOut 流式 PCM]
        PLAY --> BARG[barge_in<br/>能量阈×3 / 200ms / 尾 guard]
        BARG --> SVC
        DM[danmaku_source<br/>B站 / douyinLive] --> ARB[arbiter + relevance<br/>麦优先 / 批窗口 / 冷却 / 相关性]
        ARB --> SVC
        SVC <--> CTX[context 多轮上下文<br/>12 轮 / 2000 字 / 原子落盘]
        SVC -.协议注入.-> SCH[scheduler 周期泵<br/>默认 ThreadScheduler]
    end

    subgraph ADAPTER["默认输出适配器 pet/（PySide6 / Qt）"]
        FACTORY[pet/voice_factory.py<br/>装配 + QtScheduler + secrets + chat]
        UI[pet/voice_chat/settings_page.py<br/>独立侧边栏域 + 扫码登录]
        PETUI[桌宠窗口 / 气泡字幕 / 字幕分批<br/>右键音量 / 在线更新]
    end

    FACTORY --> SVC
    SVC -.on_sentence / on_interrupt.-> PETUI
```

- **核心包 `realtime_voice_chat/`**：`mic` `endpoint` `asr` `tts` `tts_service` `player` `winmm` `barge_in` `service` `context` `arbiter` `relevance` `hwprobe` `danmaku_source` `danmaku_login` `douyinlive_service` `scheduler` `speech_text` `secrets`。只依赖 Python 标准库 + `aiohttp`（惰性导入）；不 import `PySide6` / `pet.*`。Qt 事件泵、ChatService 信号接线、密钥存储都通过协议注入。
- **桌宠适配器 `pet/`**：`pet/voice_factory.py` 负责从配置与密钥库装配服务并注入 `QtScheduler`、`qt_connect_chat`、`pet.tts_secrets`；`pet/voice_chat/` 保留 Qt 设置页与扫码登录对话框；其余是桌宠本体（动画、气泡、菜单、更新等）。

---

## 快速开始

环境要求：Windows 10/11、Python 3.11+（开发机实测 3.13）。接实时语音需要：豆包云 API Key（ASR/TTS）、DeepSeek API Key（LLM）；本地 TTS 另需 GPT-SoVITS 整合包与参考音频。

```bash
git clone https://github.com/void-HaoNan/realtime-voice-chat.git
cd realtime-voice-chat
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

### 方式 A：headless（无桌宠，核心引擎）

核心包不需要 Qt 即可运行。宿主只需注入三个协议：

| 注入点 | 说明 | 默认实现 |
|---|---|---|
| `scheduler=` | `start(interval_ms, callback) / stop()` | `realtime_voice_chat.scheduler.ThreadScheduler`（stdlib 线程） |
| `connect_chat=` | 把聊天服务的 delta / finished / error 接到回调 | `service.default_connect_chat`（鸭子类型 `.connect()`） |
| `secrets` | `get/set/persisted/clear` 密钥读写协议 | `realtime_voice_chat.secrets` 协议（由宿主实现） |

```python
from realtime_voice_chat.service import VoiceChatService

# 示例骨架：chat_service / provider_config / tts / player 由宿主按自身栈构造后传入
svc = VoiceChatService(
    chat_service=chat, provider_config=cfg, tts=tts, player=player,
    asr_key="<豆包云 key>", mic_device=1,
    log=print,
)
svc.on_sentence = lambda payload: print(str(payload))   # 逐句字幕/日志（载荷含 text/source）
svc.start()
# …… 运行至 Ctrl+C / 宿主退出时调用 svc.stop()
```

桌宠同款完整装配（密钥 keyring、DeepSeek 配置、TTS 后端选择、GPU 探测）见 `pet/voice_factory.py` 的 `build_voice_chat_service(config)`，无 GUI 进程也可直接调用它，只需不触碰 Qt 对象。

### 方式 B：桌宠（默认输出适配器）

```bash
# 源码运行桌宠（悬浮窗 + 气泡字幕 + 独立设置页）
python -m pet
```

模型与 API 配置统一在设置页「模型与 API」域：①「对话模型」维护 Provider / API 地址 / 模型 / API Key（语音对话与聊天共用同一套 active provider）；②「语音识别」选择豆包云或本地 faster-whisper（本地服务状态与模型目录在同一个状态条里展示，支持复用「视频信息提取台」已下载模型）；③「语音合成」选择豆包云或本地 GPT-SoVITS（语音对话、语音报时、节日提醒共用同一引擎，状态条显示本地服务是否就绪）；豆包云密钥只需在「语音合成」填一次。在「语音对话」域配置开关/音量/麦克风/扬声器/断句；直播弹幕（B站扫码 / 抖音 douyinLive 目录）由已启用的 `dsh-pet-live` 插件注册独立「直播弹幕」设置域。核心语音缺少密钥或本地服务时会主动弹出配置向导，并提供安装指引/模型下载按钮。

打包（onedir + Inno Setup 安装包）、语音组件外部一键下载、三通道在线更新与发布分发统一见 `docs/ONEDIR_PACKAGING.md`；隐私/商标/随包第三方组件见 `PRIVACY.md`、`TRADEMARK.md`、`THIRD_PARTY_BUNDLE.md`。

---

## Provider / 外部服务

| 能力 | Provider | 说明 |
|---|---|---|
| **ASR** | 豆包云流式 ASR / 本地 faster-whisper | 云端 `wss://openspeech.bytedance.com/api/v3/sauc/bigmodel`（PCM 16k/16bit/mono，无人说话关会话控计费）；本地由随包 worker 提供 OpenAI 兼容 `/v1/audio/transcriptions`，模型自动查找/可下载（见 `LOCAL-ASR-安装指引.md`） |
| **语音报时/提醒** | 与语音对话共用 TTS | 只支持豆包云或本地 GPT-SoVITS（旧 edge/mimo/sapi 入口已移除，旧配置自动迁移到豆包） |
| **LLM** | DeepSeek（`deepseek-flash`） | OpenAI 兼容流式；首 token 快；可换任意兼容端点（`pet.chat` provider 配置） |
| **TTS（本地优先）** | GPT-SoVITS `api_v2` | HTTP 流式 WAV→PCM16，吐字可调；服务随桌宠启停，**已运行的外部服务只当客户端绝不接管/不杀** |
| **TTS（云端兜底）** | 豆包云 TTS 3.0 | HTTP JSONL 流式 PCM；首包约 0.5s；无显卡或未配参考音频时默认 |
| **B站弹幕** | 私有插件 `dsh-pet-live` | 轻量客户端（aiohttp + zlib，匿名 WS；`bit` CLI 可选扫码登录，cookie 入插件 keyring 命名空间） |
| **抖音弹幕** | 私有插件 `dsh-pet-live` | 本机 `douyinLive` 外部服务 WS `127.0.0.1:1088`；只读、绝不杀外部进程 |

密钥只进系统 keyring（`voice_chat/doubao_key`、各聊天 Provider 的 `provider/<id>`、旧版 `voice_chat/llm_key` 仅作兼容回退；直播弹幕 cookie 在插件命名空间 `plugin/dsh-pet-live/*`，旧 `voice_chat/*` 由插件一次性迁移），不写入 `config.json`。

---

## 延迟实测（2026-12-17 ~ 12-18，本机 Windows）

| 指标 | 实测 | 说明 |
|---|---|---|
| TTFA 本地 GPT-SoVITS（预热后，终句→首块写出） | **~2s**（阶段 3 1820–1989ms；审计复测 2197ms） | 冷启动约 6.5s（预热未完成口径） |
| TTFA 豆包云 TTS | **~1.2s**（阶段 3 优化后 1208ms；云样本 1482ms） | 云 3.0 首包 476–559ms |
| 打断延迟 | **<300ms**（目标） | 泵口径注入超阈帧→waveOut reset 1ms；音频口径含 200ms 连续判定，真机实测 94–111ms |
| 多轮上下文 vs LLM 首 token | **0–48 轮平坦** | 0 轮 913ms / 6 轮 1093ms / 12 轮 739ms / 24 轮 616ms / 48 轮(2914 字) 1011ms（网络抖动主导，无系统性增长）；组装 <100µs |
| 端点后等待 | 78–91ms | 能量端点短/长静音双档 |
| B站真房弹幕 | 60s 60 事件 / 90s 4 回合 | 含主音量 PCM 级缩放验证 |

---

## 仓库结构

```
realtime_voice_chat/     # 核心引擎（stdlib + aiohttp，零 Qt）
pet/                     # 桌宠适配器（PySide6；voice_factory.py 为语音装配入口）
pet/voice_chat/          # 桌宠侧语音设置页 / 扫码登录对话框
packaging/               # Inno Setup 安装脚本
scripts/ tools/          # 构建、素材、维护脚本
assets/ resources/       # 角色素材（webm 入库）、图标、OCR 模型
docs/                    # 活跃技术文档 + INDEX.md；旧仓历史归档在 docs/history/
tests/                   # 聚焦单测与真 Qt/线程/进程回归
update.json              # 在线更新清单（指向本仓）
```

接管入口：[`HANDOFF-PROMPT.md`](HANDOFF-PROMPT.md) ｜ 工程纪律：[`AGENTS.md`](AGENTS.md) ｜ 文档索引：[`docs/INDEX.md`](docs/INDEX.md)。

---

## 许可与上游署名

本项目以 **MIT License** 发布（见 [`LICENSE`](LICENSE)）。上游与参考来源：

- **MerZlin/dsh-pet-indesktop v4.4.0**（MIT 快照）：桌宠窗口、动画素材库、设置页/菜单框架、更新与打包基座；`LICENSE` 保留其版权行。
- **`D:\AI-video` 字幕切分**：分句/字幕分批口径参考（首碎片 6 字、奈飞 32 字、气泡字幕分批与声画同步）。
- **aigengtu.com/persona**：人设语感/提示词风格参考。
- **jwwsjlm/douyinLive**（MIT）：抖音弹幕外部服务协议参考（WS 事件映射；本项目只做客户端，不随包分发其代码）。
- 其他第三方组件与素材授权见 `THIRD_PARTY_NOTICES.md`（旧仓文档在 `docs/history/` 可追溯）。

---

## English Summary

**realtime-voice-chat** is a real-time voice chat engine: microphone → energy endpointing → streaming ASR → speculative LLM streaming → clause-level segmentation → streaming TTS → playback → barge-in → generic external-turn arbitration → rolling multi-turn context (plus SQLite FTS5/semantic memory P1). Livestream danmaku sources/login/policy live in the private `dsh-pet-live` plugin and are loaded through the public plugin host only after manual enable. A desktop pet (PySide6) is the default output adapter, while the core package `realtime_voice_chat/` depends only on the Python standard library and `aiohttp` and can run headless with injected scheduler / chat / secret protocols. Providers: Doubao Cloud streaming ASR, local faster-whisper/Qwen3-ASR, DeepSeek LLM, local GPT-SoVITS or Doubao Cloud TTS; wizards fetch external voice components from hf-mirror; livestream danmaku is provided by the private `dsh-pet-live` plugin. Measured: local TTFA ~2s, cloud TTFA ~1.2s, barge-in <300ms (94–111ms on-device), flat first-token latency across 0–48 context turns. Licensed under MIT, with attribution to MerZlin/dsh-pet-indesktop v4.4.0 and other upstream references listed above.

---

## 桌宠适配器操作说明（pet/）

桌宠是默认输出形象。以下为其专属操作路径（核心引擎/模型配置统一在「模型与 API」域）。

### 快速开始（桌宠）

1. 运行 `python -m pet`，右键桌宠 → 桌宠设置（或托盘菜单 → 桌宠设置）。
2. 设置**关闭即自动保存并立即生效**（直接点 X 也保存）；少数几项要重启或重新登录才生效，见下方例外清单。
3. 零基础配 AI：在「设置 → 模型与 API → 对话模型」里只需填 API Key，其余照抄默认；存档用侧栏「保存并退出」。托盘与聊天窗的「AI 设置」入口也统一跳到这一页，不再另开旧式对话框。
4. 全局快捷键：设置 → 互动 → 快捷键（默认不绑，须含修饰键；非 Windows 只存不注册）。

### 自启与联动

设置中另有「随桌宠启动 dsh 服务」开关与「自启目标」：开启后桌宠启动即按目标拉起——目标是 dsh web 时后台静默起服务，目标是桌面端界面时直接打开应用；**自启还要求同时开着 DSH 联动**（联动关着时 dsh web 没有消费者，不会拉起）；关闭开关只是不再自动拉起，已在跑的 dsh web 要等桌宠退出或关闭 DSH 联动时才收口（唯一例外：在桌宠拉起探测期间关掉开关，那一次刚拉起的实例会被立刻收掉）；非 Windows 上桌面端项置灰并写明原因。

### 立即生效的例外清单

- **三个例外**（照常保存，但当前进程不按新值跑）：`允许桌宠跨屏` 和 `直播捕获兼容` 要**重启**后生效；`帧率采集权限` 要**注销或重新登录**后才生效（加入 Performance Log Users 后令牌才换）。

### 全局快捷键（设置 → 互动 → 快捷键，默认全空）

三个动作可绑全局键：**AI 对话**、**看看屏幕**、**截图提问**。默认全空（不绑 = 与旧版逐位相同）；录入必须含**修饰键**（单个字母会抢走系统级打字，录入时即拒）；**只有 Windows** 真正注册全局键，其它平台能存不注册。
