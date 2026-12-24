# 代理 / VPN 对桌宠联网功能的影响

> **现行口径核对（2026-12-24）**：§一～§四已按当前仓库代码模块与行为重写，表中出口路径均真实存在；已退役的歌词取词、CosyVoice 预缓存等旧模块已从现行表中移除，不再作为配置参考。
> **历史归档说明**：下方 **§五、§六 为 2026-09-22 / 2026-10-16 的历史实测原始数据与当时排障记录**，原样保留作基线与排障方法参考；其中提到的歌词端点与模块在当前版本已不再存在，不要按 §五/§六 的端点去配置现行分流规则。

## 一句话结论

桌宠的联网功能默认**跟随 Windows 系统代理 / 环境变量代理**（`urllib.request.getproxies()` 与标准 `ProxyHandler`），同时遵循系统代理的绕过名单（`proxy_bypass` / `NO_PROXY`）。
开着 VPN 时要**按目标域名分流**，并**务必保留 `localhost;127.*` 绕过**——本地 GPT-SoVITS、本地 ASR 服务和本机联动端口一旦被代理接管，就会连不上本机服务。桌宠**从不修改系统代理设置**，也不提供全局绕过代理开关。

## 一、受影响功能清单（现行出口代码）

| 功能 | 出口代码 | 端点 | 代理 / 连接行为（现行） | 分流与排障建议 |
|---|---|---|---|---|
| **AI 对话**（文字聊天窗 / 快速对话 / 语音对话 LLM） | `pet/chat/providers.py`（语音侧 `pet/voice_factory.py::resolve_llm_provider` 复用同一 provider） | 用户配置的 OpenAI 兼容 `base_url`（默认 DeepSeek 等） | 检测到该协议配置了代理且不命中 `proxy_bypass` 时跳过 keep-alive 连接池、改走 urllib 系统代理（`_proxy_applies_to` / `_pool_eligible`）；无代理时走有界连接池直连。首 token 输出前对 429/502/503/504/网络错误最多退避重试 2 次，重试间隔可被「停止」取消 | 海外端点通常需代理、国内端点直连更快；用分流模式按域名指定 |
| **联网搜索与网页抓取**（开启联网后） | `pet/chat/web_search.py`（复用 `providers._urlopen`） | 百度 `www.baidu.com`、DuckDuckGo `html.duckduckgo.com`、博查 / Tavily API，以及被读取网页的 URL | 与对话同套代理判定，跟随系统代理与绕过名单；DuckDuckGo 国内通常需要代理，百度国内一般直连可用。重定向只放行同协议、同主机、同端口（`_SameOriginRedirectHandler`） | 国内优先用百度或博查减少代理依赖；海外搜索配合分流；联网规划器单次 12s、总预算 25s |
| **TTS 语音合成**（语音报时 / 语音对话 / 试听） | `pet/tts/doubao.py`、`pet/tts/gpt_sovits.py`、`realtime_voice_chat/tts.py` | 豆包云端点（按网络分流）；本地 GPT-SoVITS `http://127.0.0.1:9880`（或手填地址） | 本地回环地址若被代理吃掉会连不上；豆包云按端点决定直连/代理 | 代理绕过名单必须含 `localhost;127.*`；GPT-SoVITS 权重切换接口 `/set_gpt_weights` 同为本地回环请求 |
| **本地 ASR 服务**（faster-whisper / Qwen3） | `realtime_voice_chat/asr.py` / `asr_service.py` | `http://127.0.0.1:8001` / `8002`（或自定义本机端口） | 本机回环 HTTP 请求，需绕过代理 | 保留 `localhost;127.*` 绕过 |
| **应用更新检查与下载 / 插件更新下载** | `pet/updater.py` | GitHub Releases API、`cdn/fastly/gcore.jsdelivr.net`、可信清单中的镜像 | 各端点按自身直连/代理可达性决定；部分网络 jsdelivr 直连会被重置（历史实测 `WinError 10054`）而走代理成功 | 更新失败先检查镜像可达性或把对应 CDN 加进代理规则；不使用歌词那套直连回退逻辑 |
| **语音组件 / 模型下载**（faster-whisper、Qwen3、GPT-SoVITS 整合包） | `pet/voice_components.py` | 首选 `hf-mirror.com`，失败回退 `huggingface.co` | 按系统代理规则访问下载源；下载只在用户确认后进行 | hf-mirror 国内直连通常可用；HF 官方源视网络加代理规则；也可手动下载后填本地目录 |
| **主动识屏 / 视觉问答** | `pet/vision.py` | 用户自配视觉模型端点 | 按端点决定直连/代理；慢代理下容易拖到超时（下限 60s） | 海外视觉端点走规则代理，避免全局慢代理 |
| **余额查询** | `pet/agent_link/balance.py` | 用户配置的模型 `base_url`（常见 `api.deepseek.com`） | `urllib.request.urlopen` 默认跟随系统代理 | 国内端点直连即可 |
| **DSH / Harness 本地联动与探活** | `pet/harness_launcher.py`、`integrations/dsh-pet-bridge/` | 本机回环端口 / 本地子进程通信 | 本地回环探活不能被 HTTP 代理劫持 | 保留 `localhost;127.*` 绕过 |

## 二、30 秒判断「是不是代理干的」

```bash
# 1. 查看当前系统代理与 urllib 实际看到的代理字典（PowerShell / bash 均可）
reg query "HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings" | findstr /i "proxy"
python -c "import urllib.request; print(urllib.request.getproxies()); print(urllib.request.proxy_bypass('127.0.0.1'))"

# 2. 关掉系统代理后重做一次同一操作：立刻恢复基本实锤是代理路径问题

# 3. 对具体端点测直连与走代理各一次（把 URL 换成你的对话/搜索/下载端点）
python - <<'PY'
import time, urllib.request
def probe(url, proxy):
    op = urllib.request.build_opener(urllib.request.ProxyHandler(
        {} if proxy is None else {"https": proxy, "http": proxy}))
    req = urllib.request.Request(url, headers={"User-Agent": "probe"})
    t0 = time.monotonic()
    try:
        with op.open(req, timeout=8) as r:
            return "%.2fs (%d)" % (time.monotonic() - t0, r.status)
    except Exception as e:
        return "%.2fs %s: %s" % (time.monotonic() - t0, type(e).__name__, str(e)[:70])
url = "https://api.deepseek.com/"
print("直连:", probe(url, None))
PY
```

排查时看哪里：

| 现象位置 | 现行信号 |
|---|---|
| 设置窗系统通知（语音错误） | 语音 `on_error` 通知标题区分「语音识别 / 语音回复 / 语音合成 / 外部输入」；点击 ASR/TTS/Key/模型类问题直接跳「模型与 API」页，端点配置问题跳「语音对话」页 |
| 聊天窗 / 快速对话气泡 | 直接显示 HTTP 状态对应中文原因（401/403 密钥无效、429 频率或额度、5xx 服务暂不可用）及脱敏后的详情，不会显示完整 API Key |
| 联网搜索报错 | `网络连接失败：…`（超时/代理不可达）、`目标地址要求重定向到其他主机或降级协议，已拒绝跟随`（跨域或降级重定向被守卫拒绝）、`搜索服务地址必须使用 HTTPS（已拒绝明文发送 API Key）` |
| 应用/插件更新 | 日志前缀 `自动更新：` 或设置「更新」页的结果条，含具体失败原因与镜像地址 |
| 本地日志文件 | `%APPDATA%\dsh-pet-standalone\pet-<pid>.log`（含 `app.py` 的异常栈与语音服务 `[voice]` 前缀日志；只在本机，不会自动上传） |

## 三、推荐配置（按推荐度）

1. **分流 / 规则模式（首选）**：按域名决定直连还是代理（国内模型/搜索/下载源直连、海外端点走代理），并保留 `localhost;127.*` 绕过。
2. **全局模式 + 绕过名单**：至少把国内直连端点（如 `*.deepseek.com`，按你实际配置的对话 `base_url` 域名调整）加进直连绕过，并且**绝不能删 `localhost`、`127.*`**。
3. **临时关闭系统代理排障**：适合快速二分定位是不是代理引起；代价是依赖代理才能访问的海外端点与镜像会暂时失败。

## 四、代码侧的口径（为什么不全局绕过代理）

- **默认跟随系统代理，不改系统设置**：对话、搜索、更新、模型下载统一走 `urllib` 的代理体系与 `proxy_bypass` 绕过表；代码不修改用户的 Windows 代理注册表或环境变量。
- **代理环境下不走自建直连连接池**：`pet/chat/providers.py` 的 `_proxy_applies_to(url)` 用 `getproxies()` 与 `proxy_bypass(host)` 判定当前 URL 是否会走代理；会走代理时 `_pool_eligible` 返回 False，请求回退 urllib 标准代理通道，避免自建 `http.client` 连接池直连绕过系统代理。
- **重定向与凭据保护独立于代理**：`_urlopen` 即使走系统代理也只允许同协议/同主机/同端口重定向；联网搜索复用这一通道，且带 API Key 时拒绝非回环明文 HTTP。代理地址本身或异常详情中的凭据不在用户可见提示中原样外发。

---

## 附：历史实测与历史排障记录归档（仅作方法参考，不代表当前产品端点）

### 五、历史实测原始输出（2026-09-22 原始记录，含已退役模块）

```
# 单源对照（代理开启时）
qq（c.y.qq.com，2 次请求）  走系统代理 41.28s → 39 行   直连 0.58s → 39 行
lrclib.net                 走系统代理 22.14s → 35 行   直连 0.83s / 3.47s / 1.28s → 35 行
music.163.com              走系统代理 20.39s            直连 0.25s

# 真实网易云会话（蝴蝶 - 陶喆, position=None, app_id=cloudmusic.exe）
修复前 fetch_lyrics: 9.01s → None（0 行）
修复后 fetch_lyrics: 0.88s → 53 行

# 其他端点（ProxyEnable=0，显式对比直连/走代理）
TTS 音色列表(Microsoft)  直连 2.08s (170998 bytes)   走代理 2.26s (170998 bytes)
jsdelivr 更新清单        直连 0.22s URLError WinError 10054   走代理 1.45s (1976 bytes)
GitHub API               直连 0.69s (52124 bytes)    走代理 1.41s (52124 bytes)
```

> 说明：数字为单次取样，代表"量级与成败"，不是基准测试；复核请用 §二的探针命令重跑。

### 六、历史追补：代理也可能**只有它才通**（2026-10-16 原始记录，歌词模块现已退役）

上面整份文档的取向是"代理有害"，但 2026-10-16 汽水音乐那次实测**方向反过来**：
同一个 URL、同一分钟，QQ 歌词源**直连恒 HTTP 500**，**走系统代理 200**（并真的取回
36 行歌词）。来源曲目在网易云与 lrclib 里都没有，于是三源全灭 → 「歌名在、歌词不在」。

结论：**两条路都可能死，也可能只有一条活**——固定押一条路就得靠用户自己配分流。
据此歌词请求改成了「直连首选 + 有界的单次回退」。
本文档 §一/§二/§四 的相应表述已同步；§五（2026-09-22 的原始数字）保持历史原样。

> 诚实边界：追补的**实现**由本机回环探针（真实 HTTP 服务器 + 真实 socket，不联网）
> 与离线回归用例验证；**真实端点**（c.y.qq.com 直连 500 / 代理 200）的数字来自
> 上面那份调查报告的当次实测，2026-10-16 之后的代码改动**没有再打真实端点复测**
> （当时该端点已进限流窗口，继续探测只会加重它）。

#### 六之一、回退的三个边界（2026-10-17 补）

"有系统代理"不等于"有第二条路"，回退能不能发生还看三件事——都按标准库语义判断，
不自建规则：

1. **只有 URL 实际协议（http/https）配了代理才算**。``getproxies()`` 里的 ``no`` 是
   绕过名单（`NO_PROXY`）、``ftp``/``all`` 对本 URL 无效：``ProxyHandler`` 按 URL 的
   scheme 装 ``*_open`` 处理器，没装到的协议它照样直连。所以只给 `no` 或只给
   `ftp` 时**不回退**（否则那只是同一发直连、日志还会谎称走了代理）。
2. **命中系统代理绕过表（`urllib.request.proxy_bypass`）的 URL 也不回退**：
   ``ProxyHandler.proxy_open`` 在这种情况直接放行成直连，回退等于重复直连。
   反过来说：用户把歌词源域名加进绕过名单时，"回退"不会发生，也不会报错——
   这是尊重用户配置的结果，不是缺陷。
3. **响应带 `Retry-After` 就不换路**（整数秒、HTTP 日期、无效值、空值都算"带了"）：
   5xx 也常带这个头，它的意思就是"过一会儿再打"，立刻换条路重打同样违背该请求。
