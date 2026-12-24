# 接入一个新的 TTS 后端（provider 指南）

语音报时的合成后端是**注册表 + 声明式 provider**：核心代码（调度、缓存、服务层）只认
接口，不认具体厂家。接入新 TTS 的标准动作是「加一个模块 + 在包里注册它」，**不需要改**
`pet/voice_chime.py` / `pet/voice/chime_service.py` / `pet/voice/chime_settings.py`。

> 代码位置：接口与注册表 `pet/tts/base.py`；当前生效实现 `pet/tts/doubao.py`（豆包语音 2.0，
> 与语音对话共用钥匙串条目 `voice_chat/doubao_key`）与 `pet/tts/gpt_sovits.py`（本地
> GPT-SoVITS，复用 `voice_chat_tts_*` 配置）。历史 edge / MiMo / SAPI 后端已彻底退役。
> 契约由 `tests/test_voice_chime_backends.py::test_active_providers_satisfy_the_contract`
> 机器化守卫。
>
> **`pet/tts/` 目录里还有非注册表模块**：`pet/tts/weights_sync.py`（`WeightSyncedTts`）是语音对话
> 本地 GPT-SoVITS 的权重同步代理（首播前把 `voice_chat_tts_model_gpt` / `voice_chat_tts_model_sovits`
> 发到 `/set_gpt_weights` / `/set_sovits_weights`），**不是** `TtsProvider`，不要加进
> `pet/tts/__init__.py` 的注册 import。语音对话的流式合成接口本身在 `realtime_voice_chat/tts.py`
> （`DoubaoCloudTts` / `GptSovitsLocalTts`，`open_stream` 流式 PCM 接口，GPT-SoVITS 用 `read1` 边到边播），
> 与报时这里「合成落盘文件 `synth`」的接口是两条链路；报时后端的 `resolve_tts_backend` 见下文说明。

> **报时后端怎么选**：报时没有自己的后端键。合成后端跟随语音对话的共享键
> `voice_chat_tts_backend`（`gpt_sovits` → 本地，其余 → 豆包云，见
> `pet/voice_chime.py::_resolve_backend`）；报时设置页只有一行「语音引擎」+「去配置」
> 深链（跳到「模型与 API → 语音合成」），**没有后端下拉**。因此新 provider 不会因为
> 注册就出现在报时里：`Config` 把 `voice_chat_tts_backend` 归一到
> `VOICE_CHAT_TTS_BACKENDS`，要接入新后端必须同时改 `pet/config.py` 的
> `VOICE_CHAT_TTS_BACKENDS` 与 `pet/voice_chime.py::_resolve_backend`。
> 语音对话侧的后端解析在 `pet/voice_factory.py::resolve_tts_backend`：显式选过后端
> （`voice_chat_tts_backend_explicit=True`）时不再被显卡推荐覆盖；只有未动过默认值的
> 环境才在硬件推荐本地 + 已填参考音频时自动切 `gpt_sovits`。

---

## 一、四步接入

### 1. 写 provider 模块 `pet/tts/<name>.py`

```python
from .base import TtsField, TtsProvider, TtsUnavailable, register


class MyTtsProvider(TtsProvider):
    id = "mytts"                     # 配置里存这个 id（小写、稳定，别改名）
    label = "某家 TTS（需 Key）"      # 展示名（诊断与提示里用）
    is_fallback = False              # True = 别人失败时可回退到它
    availability_code = "mytts-key-missing"   # 不可用原因码（见第 3 步）
    unavailable_message = "某家 TTS 未配置 API Key：去「模型与 API → 语音合成」配置"

    fields = (
        TtsField("voice", "voice_chime_mytts_voice", "音色",
                 kind="select", default="默认音色",
                 options=(("默认音色", "默认音色"), ("另一种", "另一种"))),
        TtsField("api_key", "voice_chat_mytts_key", "API Key",
                 kind="secret", default="", secret_ref="tts/mytts"),
    )

    def plan(self, values):          # 纯：产出合成描述，ext 决定缓存扩展名
        return {"provider": self.id, "voice": values.get("voice"), "ext": "mp3"}

    def flavor(self, values):        # 纯：进缓存键的片段（只放影响音频内容的参数）
        return f"mytts|{values.get('voice')}"

    def availability(self, values):  # 纯：空串=可用；不联网，只看配置/依赖探测
        return "" if values.get("api_key") else self.availability_code

    def synth(self, text, plan, out_path):   # IO：后台线程里跑，失败就抛
        try:
            import my_tts_sdk
        except Exception as exc:
            raise TtsUnavailable(self.availability_code, f"依赖不可用：{exc}") from exc
        data = my_tts_sdk.render(text, voice=plan["voice"], key=plan["api_key"])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(data)


PROVIDER = register(MyTtsProvider())
```

### 2. 在 `pet/tts/__init__.py` 里 import 它

```python
from . import gpt_sovits, doubao, mytts  # noqa: F401 —— import 即注册
```

被标了 `is_fallback = True` 的会进回退链，所以**别把多个后端都标成 fallback**，除非你
确实想要一条多级链。注册顺序不影响任何界面（报时页没有后端下拉）。

### 3. 在 `pet/config.py` 里登记字段键

`config.py` 的默认值 dict 与 `reload()` 白名单是两份**手写**字面量，不会遍历
`tts.providers()` 自动收编。每个**非密钥**字段的 `key` 必须同时登记在：

- `Config._initial_data()` 的默认值 dict；
- `Config.reload()` 的白名单；
- 需要归一的键再进 `Config.set()` 的归一键集；
- 所属功能模块在 `pet/features.py` 的 `config_keys`。

**唯一要改的测试**是 `tests/test_config_schema.py` 的两份快照集合（那是刻意的门禁）。
密钥字段（`kind="secret"`）的 `key` 不进 `config.json`，真值在钥匙串 `secret_ref`，
因此不参与上面的登记。

### 4. 补测试

- 抄 `tests/test_voice_chime_backends.py` 的骨架：纯逻辑（plan/flavor/清洗）+ 服务层
  （`synth` 用 monkeypatch 假掉 HTTP，不打真网络）；
- 契约用例会自动把你的 provider 一起验（字段键前缀、`plan["ext"]`、`secret_ref`…）。

---

## 二、接口契约（写之前先看）

| 成员 | 层级 | 要求 |
|---|---|---|
| `id` / `label` | 声明 | 必填；`id` 会进用户配置，改名等于丢配置 |
| `fields: tuple[TtsField, ...]` | 声明 | 每个可配置项一条；非密钥字段的 `key` 必须是登记过的顶层配置键（`voice_chime_` / `voice_chat_tts_` 前缀），密钥字段的 `key` 不进 config |
| `values(config)` | 纯 | 有默认实现（按 `fields` 读 + `clean`）；键既支持正式配置键也支持短名 |
| `clean(spec, raw)` | 纯 | 有默认实现（按 `kind` 清洗）；要更严的校验就覆写 |
| `plan(values) -> dict` | 纯 | **必须**含 `provider` 与 `ext`；其余字段由 `synth` 自解释 |
| `flavor(values) -> str` | 纯 | 进缓存键；**不得**含密钥、时间戳等不稳定内容 |
| `availability(values) -> str` | 纯 | 空串=可用；否则返回原因码（离线判定，不许联网） |
| `preflight(values) -> (values, note)` | 纯 | **不许联网**；把「配置里已失效的东西」换成能用的（如被下架的音色 → 默认音色），`note` 会作为一次性气泡转达给用户。默认原样返回 |
| `synth(text, plan, out_path)` | IO | 在后台线程跑；缺依赖/凭据抛 `TtsUnavailable(code)` |

**当前没有任何设置页按 `fields` 生成控件**：报时设置页只保留行为开关与「去配置」深链，
语音对话的模型行在 `pet/voice_chat/settings_page.py` 里手写。`fields` 现在只被纯逻辑层
（`values()` / `clean()` / `secret_fields()`）消费，`kind` 决定清洗口径：

| kind | 清洗口径（`TtsProvider.clean`） |
|---|---|
| `flag` | 布尔清洗：字符串真值/假值按字面语义，非法回落 `default` |
| `number` | 整数清洗并夹到 `[minimum, maximum]`，非法回落 `default` |
| `select` / `text` / `multiline` / `secret` | 去首尾空白、按 `max_length` 截断，空值回落 `default` |

`TtsField` 上的 `options` / `placeholder` / `suffix` / `min_height` / `hidden_when` /
`allow_custom` / `advanced` 目前没有消费方（保留声明，不影响行为）。

---

## 三、红线

0. **对「配置里已不成立的东西」必须兜底**：在线音色会被厂家下架、模型名会被改名——
   用户配的是**当时有效**的值，之后失效时不能只表现为「没声音」。做法：
   `preflight(values)` 在 GUI 线程（**不联网**，只看缓存/内置清单）把失效值换成可用的
   并返回一句面向用户的说明；`synth()` 里再重试 + 退默认值兜一层。默认实现在
   `pet/tts/base.py::TtsProvider.preflight`；可参考 `tests/test_self_talk_voice_precache.py`
   里假 provider 的 `preflight` 用例（把「已下架音色」换成默认音色）。
1. **`pet/tts/*.py` 模块顶层不得 import Qt**，也不得 import 重量级/可选依赖
   （HTTP/音频库这类惰性到 `synth()` 里）——`tests/test_architecture.py::
   test_tts_providers_keep_top_level_imports_light` 会红（只扫顶层；函数体内的
   延迟 import 不算违规）。
2. **密钥只走 `secret_ref` → 钥匙串**；`config.json`、日志、缓存键里都不许出现。
3. **缓存键必须只依赖 `flavor()`**：换音色/换风格要换键，换密钥/换展示文案不该换键
   （否则同一个声音会被重复合成、旧音频被当成新后端的声音播放）。
4. **失败要抛 `TtsUnavailable`**，不要静默产出空音频：服务层据此回退到链上的下一个
   后端，并给出 provider 自己声明的 `unavailable_message`。
5. 新增 provider 后**跑一次全量 pytest**：契约用例与配置快照都会跟着动。
