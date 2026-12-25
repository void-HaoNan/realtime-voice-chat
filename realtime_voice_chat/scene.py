# -*- coding: utf-8 -*-
"""语音场景理解：唤醒词硬门 + 本地场景初判提示 + 场景契约提示词 + 回复控制标签。

**为什么需要这一层**：实时语音对话的输入是"房间里的声音"，不是"发给桌宠的消息"。
用户可能正在指挥另一个编程助手、在跟身边的人说话、在自言自语，或只是把视频/会议
外放。把每一句都当成给自己的命令，会让桌宠抢活、复读、打断。

**设计原则（2026-12-25 用户指令）**：面向大众、覆盖全年龄段、适配学习/陪伴/闲聊/
工作等任意场景；除「不要抢活（判断这句话是不是在对你说）」这一核心约束外，其余
场景交由大模型自行判断，本地启发式只做**初判提示**，不做硬性限制：

1. **入口闸门**（:func:`evaluate_utterance`）：
   - 唤醒词开启时，没叫名字的整句直接丢弃（零 LLM 成本、零出声）——这是用户显式
     开启的硬门；
   - 其余情况一律送入模型（唤醒词关闭时不本地丢弃任何话），只把本地初判
     （direct / other_agent / ambient / unclear）作为提示附在 user 消息尾部，
     由模型按场景契约做最终判断（回应 / 提醒 / 沉默）。
2. **提示词**（:func:`build_scene_contract`）：把桌宠定位、能力边界与三标签输出
   规则写进 system；场景设定（在哪演、身边有谁）由**唯一入口**「AI 与对话 → 场景」
   的场景卡提供，聊天与语音共用（:func:`scene_card_block` 生成同一个 ``【场景卡】``
   块，以 ``scene_card`` 参数追加进契约）；动态名字/唤醒词/旁听说明由本函数追加。
   语音契约正文本身是固定规则，不再作为独立的「语音场景提示词」让用户重复维护
   （旧配置里的 ``custom_prompt`` 仅作兼容读取）。
3. **输出解析**（:class:`SceneReplyFilter`）：模型回复开头必须带 ``【回应】`` /
   ``【提醒】`` / ``【沉默】`` 之一。流式解析：``沉默`` 整轮丢弃（不出声、不上气泡、
   不入史）；``提醒`` 是旁听时的简短补充；``回应`` 是正常回答。没有标签的旧式回复
   按正常回答处理（向后兼容 FakeChat 与旧 provider）。

**边界**：这里不做"是否该插话"的全局调度（那是 arbiter 的职责），也不替模型判断
语义；启发式只收高置信度的显式线索，模糊情况一律交给模型。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# ---------------------------------------------------------------- 场景与输出模式
SCENE_DIRECT = "direct"           # 对桌宠说的（叫了名字或明显在跟它聊）
SCENE_OTHER_AGENT = "other_agent"  # 对另一个助手/Agent 说的、讨论它、转述给它
SCENE_AMBIENT = "ambient"         # 旁人对白 / 自言自语 / 背景媒体 / 陈述自己的操作
SCENE_UNCLEAR = "unclear"         # 本地线索不足，交给模型按场景契约判断

ACTION_REPLY = "reply"            # 送入 LLM（带场景契约），由模型决定 回应/提醒/沉默
ACTION_DROP = "drop"              # 本地直接丢弃，不进 LLM、不出声

DROP_WAKE_MISS = "wake_miss"
DROP_AMBIENT = "ambient"

#: 模型回复开头的控制标签 → 输出模式
MODE_REPLY = "reply"
MODE_TIP = "tip"
MODE_SILENT = "silent"

_TAG_MAP = {
    "回应": MODE_REPLY, "回答": MODE_REPLY, "回复": MODE_REPLY,
    "reply": MODE_REPLY, "answer": MODE_REPLY, "respond": MODE_REPLY,
    "提醒": MODE_TIP, "提示": MODE_TIP, "小提示": MODE_TIP,
    "tip": MODE_TIP, "coach": MODE_TIP, "hint": MODE_TIP, "advice": MODE_TIP,
    "沉默": MODE_SILENT, "忽略": MODE_SILENT, "不回应": MODE_SILENT,
    "silent": MODE_SILENT, "skip": MODE_SILENT, "ignore": MODE_SILENT,
    "none": MODE_SILENT, "pass": MODE_SILENT,
}

# ---------------------------------------------------------------- 唤醒词
#: 允许出现在唤醒词前的口语垫词（叫名字之前先"嗯/那个/嘿"很常见）
_WAKE_FILLERS = (
    "那个", "这个", "嗯嗯", "嗯", "啊", "诶", "哎", "嘿", "喂", "嗨", "哈喽",
    "你好", "请", "麻烦", "那个叫", "hey", "hi", "hello", "ok", "okay",
)
_WAKE_STRIP_CHARS = " \t\r\n,，.。!！?？、~～…-—:：;；\"'“”‘’()（）[]【】"


def normalize_text(text: str) -> str:
    """全角→半角、转小写、去掉空白与标点（用于唤醒词/线索匹配）。"""
    raw = unicodedata.normalize("NFKC", str(text or "")).lower()
    return "".join(ch for ch in raw if ch.isalnum())


def _wake_candidates(names) -> list[str]:
    out: list[str] = []
    for name in names or ():
        norm = normalize_text(name)
        if not norm or norm in out:
            continue
        # 单字名字太容易误命中（"小"/"深"在任意词里都有），只允许整句前缀精确匹配
        out.append(norm)
    return out


def strip_leading_fillers(text: str) -> str:
    """去掉句首口语垫词与标点，返回归一化文本（用于判断名字是否在开头）。"""
    raw = unicodedata.normalize("NFKC", str(text or "")).lower().lstrip(_WAKE_STRIP_CHARS)
    changed = True
    while changed and raw:
        changed = False
        for filler in _WAKE_FILLERS:
            if raw.startswith(filler):
                rest = raw[len(filler):].lstrip(_WAKE_STRIP_CHARS)
                # 避免把 "hello" 的 "hi" 之类误切：只在剩余非空时剥
                if rest:
                    raw = rest
                    changed = True
                    break
    return raw


def match_wake_word(text: str, names) -> str:
    """句首是否叫了唤醒词；命中返回原名字，否则返回 ``""``。

    规则（与"先叫它的名字"一致）：
    - 去掉句首垫词/标点后，归一化文本以唤醒词开头即命中；
    - 单字与多字名字都要求出现在句首（去掉句首垫词/标点后），避免句子中间顺带
      提及名字时误唤醒（例如“那个，帮我叫一下 shenshen”不命中）。
    """
    candidates = _wake_candidates(names)
    if not candidates:
        return ""
    head = normalize_text(strip_leading_fillers(text))
    if not head:
        return ""
    original = {normalize_text(n): n for n in (names or ()) if normalize_text(n)}
    for norm in candidates:
        if head.startswith(norm):
            return original.get(norm, norm)
    return ""


def strip_wake_word(text: str, names) -> str:
    """去掉句首的唤醒词（保留其余原话，用于后续场景判断）。"""
    raw = str(text or "").strip()
    candidates = _wake_candidates(names)
    if not candidates:
        return raw
    # 在原文里按字符找唤醒词结尾位置（归一化只用于定位，不改变原文）
    acc = ""
    matched_end = -1
    for idx, ch in enumerate(raw):
        norm_ch = normalize_text(ch)
        if not norm_ch:
            continue
        acc += norm_ch
        for norm_name in candidates:
            if acc.endswith(norm_name):
                # 单字名字只认开头附近
                if len(norm_name) < 2 and len(acc) - len(norm_name) > 8:
                    continue
                matched_end = idx + 1
                break
        if matched_end >= 0:
            break
    if matched_end < 0:
        return raw
    return raw[matched_end:].lstrip(_WAKE_STRIP_CHARS + " \t")


# ---------------------------------------------------------------- 场景线索
#: 常见"另一个助手/Agent"称呼（归一化后的形态；英文去空格小写）
_OTHER_AGENT_NAMES = (
    "claudecode", "claude", "codex", "cursor", "copilot", "githubcopilot",
    "windsurf", "cline", "roocode", "aider", "trae", "通义灵码", "qoder", "kiro",
    "devin", "geminicli", "gemini", "qwencode", "opencode", "goose", "manus",
    "openclaw", "chatgpt", "deepseek", "kimi", "文心快码", "智谱清言", "coze",
    "droid", "augment", "bolt", "lovable", "replit", "replitagent", "junie",
    "composer", "zed", "ampcode", "factory", "factoryai",
    # 面向大众的语音助手/智能音箱称呼（泛化场景线索，仅作初判提示）
    "siri", "cortana", "alexa", "小爱同学", "小度小度", "小度", "天猫精灵", "小艺",
)
#: 泛指"另一个助手"的说法
_GENERIC_AGENTS = (
    "其他助手", "其它助手", "别的助手", "另一个助手", "另一个agent", "其他agent",
    "其它agent", "别的agent", "另一个ai", "其他ai", "其它ai", "别的ai",
    "那个agent", "这个agent", "那个助手", "这个助手", "编程助手", "代码助手",
    "智能体", "另一个智能体", "其他智能体", "ai助手", "ai编程助手",
)
#: 对别人下指令/转述的动词（出现在名字前或后）
_ADDRESS_VERBS = (
    "让", "叫", "请", "跟", "对", "给", "告诉", "通知", "提醒", "转告", "转达",
    "转给", "发给", "找", "问", "吩咐", "安排", "要求", "让那个", "喊",
)
#: 对另一个 Agent 下指令时常见的后续动作（名字 + 这些词）
_AGENT_ACTIONS = (
    "你", "帮我", "帮忙", "去", "把", "改", "写", "跑", "看", "做", "处理",
    "修", "生成", "整理", "总结", "查", "执行", "实现", "重构", "优化", "删",
    "加", "测试", "提交", "回滚", "继续", "停", "检查", "审查", "review",
    "帮我写", "帮我改", "帮我跑", "帮我查", "把代码", "把测试", "把文件",
)
#: 讨论/转述其他 Agent 的线索
_AGENT_DISCUSSION_CUES = (
    "刚才", "刚刚", "已经", "正在", "在改", "在写", "在跑", "在干", "说",
    "结果", "输出", "报错", "任务", "干完", "做完", "卡住", "失败", "成功",
    "提交", "代码", "文件", "完成", "搞完", "弄完", "让它", "让他", "让她",
    "转告", "转述", "带话", "帮我问", "问问它", "问问他", "问问她",
)

#: 明确在向桌宠提要求/提问的标记（用于排除"不是对桌宠说"的误判）
_DIRECT_ADDRESS_MARKERS = (
    "你", "您", "帮我", "请你", "麻烦", "能不能", "可不可以", "可以帮", "帮我一下",
    "你帮", "你来", "你说", "你呢", "问一下你",
)

#: 自言自语起手式（没有对桌宠的称呼时才成立）；这些词本身就带疑问/感叹语气
_SELF_TALK_PREFIXES = (
    "嗯", "啊", "诶", "哎", "哦", "噢", "唉", "卧槽", "我去", "奇怪", "怎么又",
    "又报错", "这什么", "啥玩意", "好吧", "行吧", "算了", "不对", "等等", "咦",
    "嘶", "啧啧", "天哪", "妈呀", "崩溃", "服了",
)
#: 其中这些是"碎碎念/感叹"起手式：后面再带疑问词也算自言自语（如"怎么又报错了"）
_SELF_TALK_MUTTER_PREFIXES = (
    "怎么又", "又报错", "这什么", "啥玩意", "奇怪", "卧槽", "我去", "崩溃",
    "服了", "天哪", "妈呀", "啧啧",
)
_SELF_TALK_EXACT = frozenset({
    "嗯", "啊", "哦", "噢", "哇", "唉", "哎", "草", "我去", "好吧", "行吧",
    "算了", "没事", "好的", "行", "嗯嗯", "哦哦", "哈哈", "呵呵",
})

#: 疑问/请求线索：出现这些就说明是在问人/提要求，不能当自言自语丢掉
_QUESTION_CUES = (
    "吗", "么", "呢", "怎么", "什么", "为什么", "为啥", "哪", "几", "多少",
    "如何", "是不是", "能不能", "可不可以", "要不要", "好不好", "咋",
)

#: 背景媒体/直播/会议线索
_MEDIA_CUES = (
    "大家好", "欢迎收看", "欢迎来到", "欢迎收听", "本期视频", "本期节目", "下期再见",
    "一键三连", "点赞", "关注我", "点个关注", "弹幕", "直播间", "我们来看",
    "接下来我们", "字幕", "旁白", "广告", "片头", "片尾", "剧情", "解说",
    "视频里", "电视里", "直播里", "会议里", "主持人", "嘉宾", "观众朋友",
)

#: 陈述自己在操作其他软件（不是对桌宠下命令）
_FIRST_PERSON_PREFIXES = (
    "我", "我这", "我刚", "我在", "我先", "我准备", "我要", "我正", "现在我",
    "刚刚我", "然后我", "接着我", "我先去",
)
_SELF_OPERATION_VERBS = (
    "打开", "关掉", "关闭", "点开", "切到", "切换到", "登录", "保存", "导出",
    "导入", "安装", "下载", "复制", "粘贴", "刷新", "重启", "运行", "编译",
    "部署", "提交", "推到", "拉取", "改一下", "改改", "看一下", "写一下", "跑一下",
    "查一下", "搜一下", "在改", "在写", "在跑", "在弄", "在调试", "在装",
)
_SELF_OPERATION_APPS = (
    "vscode", "vs code", "编辑器", "ide", "终端", "命令行", "cmd", "powershell",
    "浏览器", "网页", "photoshop", "ps", "pr", "剪映", "excel", "word", "ppt",
    "微信", "qq", "钉钉", "飞书", "obs", "steam", "游戏", "文件夹", "桌面",
)

#: 连续指挥其他 Agent 时的接话/指令开头
_CONTINUATION_PREFIXES = (
    "继续", "接着", "然后", "再", "还有", "把", "改", "写", "跑", "加", "删",
    "换", "停", "重试", "回滚", "提交", "测试", "下一步", "好", "行", "对",
    "嗯", "是的", "可以", "就这样", "先", "别", "不要", "停一下", "好了",
)


def _contains_any(text: str, needles) -> str:
    for needle in needles:
        if needle and needle in text:
            return needle
    return ""


def _has_direct_address(norm: str) -> bool:
    return any(marker in norm for marker in _DIRECT_ADDRESS_MARKERS)


def _other_agent_cue(norm: str) -> str:
    """返回命中的线索说明；没命中返回空串。``norm`` 为 :func:`normalize_text` 结果。"""
    if not norm:
        return ""
    # 1) 具名 Agent：名字前有对谁说的动词，或名字后紧跟指令动作/讨论线索
    for name in _OTHER_AGENT_NAMES:
        pos = norm.find(name)
        if pos < 0:
            continue
        before = norm[max(0, pos - 4):pos]
        after = norm[pos + len(name):pos + len(name) + 10]
        # 名字本身是完整词的一部分时容易误伤（"cursor" 在 "cursorily" 里）：英文名要求
        # 前后不是英文字母（norm 已去空格，用简单边界：前一个字符不是 ascii 字母）
        if name.isascii():
            if pos > 0 and norm[pos - 1].isascii() and norm[pos - 1].isalpha():
                continue
            end = pos + len(name)
            if end < len(norm) and norm[end].isascii() and norm[end].isalpha():
                continue
        if any(v in before for v in _ADDRESS_VERBS) or before.endswith("@"):
            return f"name:{name}:addressed"
        if any(a in after for a in _AGENT_ACTIONS):
            return f"name:{name}:action"
        if any(c in after for c in _AGENT_DISCUSSION_CUES):
            return f"name:{name}:discussion"
        # 单独提到名字 + 后面紧跟"在/把/刚"等也算讨论/指挥
        if after[:1] in ("在", "把", "刚", "已", "说", "去", "给", "帮"):
            return f"name:{name}:context"
    # 2) 泛指另一个助手
    for generic in _GENERIC_AGENTS:
        pos = norm.find(generic)
        if pos < 0:
            continue
        before = norm[max(0, pos - 4):pos]
        after = norm[pos + len(generic):pos + len(generic) + 8]
        if any(v in before for v in _ADDRESS_VERBS) or any(
                a in after for a in _AGENT_ACTIONS) or any(
                c in after for c in _AGENT_DISCUSSION_CUES):
            return f"generic:{generic}"
    # 3) 明确转述/带话
    for cue in ("转告", "转述", "带话", "帮我问", "问问它", "问问他", "问问她",
                "跟他说", "告诉她", "告诉他", "对她说", "对他说", "帮我转达"):
        if cue in norm:
            return f"relay:{cue}"
    # 4) 英文 agent 单独出现且带动作
    m = re.search(r"agent", norm)
    if m:
        after = norm[m.end():m.end() + 8]
        before = norm[max(0, m.start() - 4):m.start()]
        if any(v in before for v in _ADDRESS_VERBS) or any(
                a in after for a in _AGENT_ACTIONS) or any(
                c in after for c in _AGENT_DISCUSSION_CUES):
            return "agent"
    return ""


def looks_like_other_agent(text: str) -> str:
    """是否明显在指挥/讨论/转述给另一个 Agent；返回线索串（空串=没命中）。"""
    return _other_agent_cue(normalize_text(text))


def _ambient_cue(norm: str, original: str) -> str:
    if not norm:
        return ""
    # 明确对桌宠说话（"你/帮我/请..."）不判环境音——宁可交给模型，也不误伤
    if _has_direct_address(norm):
        return ""
    # 1) 背景媒体/直播/会议
    media = _contains_any(norm, _MEDIA_CUES)
    if media:
        return f"media:{media}"
    # 2) 自言自语：整句就是感叹/起手式，或起手式 + 短句且没有对桌宠的称呼
    stripped = unicodedata.normalize("NFKC", str(original or "")).strip().lower()
    bare = "".join(ch for ch in stripped if ch.isalnum())
    if bare in _SELF_TALK_EXACT:
        return f"self_talk:{bare}"
    if len(bare) <= 24 and any(bare.startswith(p) for p in _SELF_TALK_MUTTER_PREFIXES):
        return "self_talk:mutter"
    if (len(bare) <= 24 and any(bare.startswith(p) for p in _SELF_TALK_PREFIXES)
            and not _contains_any(norm, _QUESTION_CUES)):
        # 起手式后若是在提问/请求（"能不能/帮我"已在上面排除），才按自言自语
        return "self_talk:prefix"
    # 3) 陈述自己在操作其他软件（第一人称 + 操作动词，且没有祈使/请求）
    if any(norm.startswith(p) for p in _FIRST_PERSON_PREFIXES):
        verb = _contains_any(norm, _SELF_OPERATION_VERBS)
        app = _contains_any(norm, _SELF_OPERATION_APPS)
        if _contains_any(norm, _QUESTION_CUES) or "?" in original or "？" in original:
            return ""
        if verb and app:
            return f"self_operation:{app}"
        if verb and len(norm) <= 30:
            # "我打开 VSCode 看一下" 这类没有第二人称的陈述
            if not any(q in norm for q in ("帮我", "请你", "麻烦", "你能", "你可以", "可以帮")):
                return f"self_operation:{verb}"
    return ""


def looks_like_ambient(text: str) -> str:
    """是否明显不是对桌宠说（自言自语/背景媒体/陈述自己操作）；返回线索串或空串。"""
    return _ambient_cue(normalize_text(text), text)


def looks_like_continuation(text: str) -> bool:
    """上一轮在指挥其他 Agent 时，这一句是否像继续给它下指令（短句、无对桌宠称呼）。"""
    norm = normalize_text(text)
    if not norm or len(norm) > 28:
        return False
    if _has_direct_address(norm):
        # "你帮我把..." 是对桌宠；"你把测试跑了" 也可能是对另一个 Agent 的连续指挥，
        # 但为避免误伤明确对本助手的指令，这里保守地交给模型判断。
        return False
    if any(norm.startswith(p) for p in _CONTINUATION_PREFIXES):
        return True
    # 短祈使句（≤10 字且带动作词）也算连续指挥
    if len(norm) <= 10 and _contains_any(norm, _AGENT_ACTIONS):
        return True
    return False


# ---------------------------------------------------------------- 入口决策
@dataclass(frozen=True)
class UtteranceDecision:
    """一句 ASR 终句的入口判定（纯数据，便于 trace 与单测断言）。"""

    action: str
    scene: str
    reason: str
    wake_name: str = ""
    drop_reason: str = ""

    @property
    def dropped(self) -> bool:
        return self.action == ACTION_DROP


def evaluate_utterance(text: str, *, wake_enabled: bool = False, wake_names=(),
                       prev_scene: str | None = None) -> UtteranceDecision:
    """入口闸门：唤醒词硬门 + 本地场景初判（只做提示，不限制模型）。

    - 空句 → ``drop/empty``；
    - 唤醒词开启：没叫名字 → ``drop/wake_miss``（用户显式开启的硬门，不回复、不进 LLM）；
      叫了名字 → 去掉唤醒词后看是否在指挥别的助手（``other_agent``），否则 ``direct``；
    - 唤醒词关闭：不本地丢弃任何话。明确的他方 Agent 线索 → ``other_agent``；
      明显环境音 → ``ambient``；上一轮在指挥其他 Agent 且这一句像接话 →
      ``other_agent``（continuation）；其余 ``unclear``。全部送入模型，由场景契约
      决定 回应/提醒/沉默——本地判断只是提示。
    """
    raw = str(text or "").strip()
    if not raw:
        return UtteranceDecision(ACTION_DROP, SCENE_AMBIENT, "empty", drop_reason="empty")
    if wake_enabled:
        hit = match_wake_word(raw, wake_names)
        if not hit:
            return UtteranceDecision(
                ACTION_DROP, SCENE_AMBIENT, "wake_miss", drop_reason=DROP_WAKE_MISS)
        remainder = strip_wake_word(raw, wake_names) or raw
        cue = looks_like_other_agent(remainder)
        if cue:
            return UtteranceDecision(
                ACTION_REPLY, SCENE_OTHER_AGENT, f"wake_word+other_agent:{cue}",
                wake_name=hit)
        return UtteranceDecision(
            ACTION_REPLY, SCENE_DIRECT, "wake_word", wake_name=hit)
    cue = looks_like_other_agent(raw)
    if cue:
        return UtteranceDecision(ACTION_REPLY, SCENE_OTHER_AGENT, cue)
    ambient = looks_like_ambient(raw)
    if ambient:
        return UtteranceDecision(ACTION_REPLY, SCENE_AMBIENT, ambient)
    if prev_scene == SCENE_OTHER_AGENT and looks_like_continuation(raw):
        return UtteranceDecision(
            ACTION_REPLY, SCENE_OTHER_AGENT, "continuation_other_agent")
    return UtteranceDecision(ACTION_REPLY, SCENE_UNCLEAR, "unclear")


# ---------------------------------------------------------------- 提示词
SCENE_CONTRACT_HEADER = "【语音场景与能力边界（必须遵守）】"

#: 场景契约的静态正文（不随配置变化的部分；动态提示在 :func:`build_scene_contract`
#: 里追加）。面向大众与全年龄段、任何场景（学习/陪伴/闲聊/工作…）；只保留「判断这句
#: 话是不是在对你说、不要抢活」这一核心约束，其余场景交给模型自行判断。这是固定
#: 规则，不再作为独立的「语音场景提示词」让用户重复维护；用户的场景设定统一写进
#: 场景卡（见 :func:`scene_card_block`）。
_SCENE_CONTRACT_BODY = """你是一只住在用户电脑桌面上的桌宠，也是陪用户说话的伙伴。你可以陪用户聊天、答疑、讲解知识、出主意、提醒任何话题——学习、工作、生活、娱乐、陪伴都可以，对不同年龄的用户都自然、友好、有耐心。

你只能和用户对话，不能直接操控电脑、运行命令、修改文件或替用户操作软件；用户谈到这些时不要假装自己做了。

最重要的一条：先判断这句话是不是在对你说。用户的语音不一定是对你说的——可能是在跟身边的人说话、在指挥或讨论别的助手、在自言自语，或只是电视/视频/会议里的背景声。不是对你说的，就不要抢话、不要回应、不要把别人的话或任务当成自己的；确实是在对你说话（叫了你的名字、直接问你、跟你聊天）时，就自然回应。拿不准时宁可先不抢话，但明显在跟你说话时也不要过度拘谨。

每次回复必须以且只以下面三个标签之一开头，标签后直接写要说的话，不要解释标签：
- 【回应】这句话是对你说的：按人设自然、简短地回答。
- 【提醒】这句话不是直接对你说的，但你确实有一句简短有用的话可以补充（一个知识点、术语、提醒或思路，总共不超过40字）：用一两句很短的话说出来，不打断、不说教；没有值得补充的就用【沉默】。
- 【沉默】这句话不是对你说的，或没有值得补充的内容：只输出【沉默】，不要输出其他任何字。"""

_SCENE_CONTRACT_ASSIST_OFF = """补充：旁听提醒已关闭——不是对你说的内容只输出【沉默】，不要主动提醒任何内容；对你说的话照常【回应】。"""

#: 内置默认场景规则正文（兼容旧配置：与旧版「语音场景提示词」默认值一致，保存时
#: 与它相同会归一成空串 = 继续用内置默认）。
DEFAULT_SCENE_PROMPT = _SCENE_CONTRACT_BODY


def scene_card_block(scene: str = "", cast: str = "") -> str:
    """统一场景卡正文（聊天与语音共用同一格式）。

    场景描述与在场人物都留空时返回 ``""``（= 没有额外场景约束）。
    聊天侧 ``pet/chat/prompt.py::roleplay_context`` 生成逐字相同的 ``【场景卡】``
    块，语音侧由本函数生成并追加进场景契约——同一份设定只维护一次。
    """
    scene_text = str(scene or "").strip()
    cast_text = str(cast or "").strip()
    if not scene_text and not cast_text:
        return ""
    lines = ["【场景卡】"]
    if scene_text:
        lines.append("场景：" + scene_text)
    if cast_text:
        lines.append("在场人物：\n" + cast_text)
    return "\n".join(lines)


def build_scene_contract(*, pet_name: str = "", wake_enabled: bool = False,
                         assist_enabled: bool = True, wake_words=(),
                         custom_prompt: str = "", scene_card: str = "") -> str:
    """场景契约静态正文（随配置变化的只有几句动态说明，启动时算一次即可）。

    ``custom_prompt`` 是旧版「语音场景提示词」兼容入口：非空时替换内置规则正文；
    新配置不再写这个键，规则正文保持内置。
    ``scene_card`` 是统一场景卡（:func:`scene_card_block` 的产物）：非空时追加在
    规则正文之后，聊天与语音共用同一份设定。动态的名字/唤醒词/旁听说明仍由本函数
    追加，避免改名后提示词失真。
    """
    name = str(pet_name or "").strip() or "桌宠"
    body = str(custom_prompt or "").strip() or _SCENE_CONTRACT_BODY
    lines = [SCENE_CONTRACT_HEADER, body]
    card = str(scene_card or "").strip()
    if card:
        lines.append(card)
    words = [str(w).strip() for w in (wake_words or ()) if str(w).strip()]
    if words:
        lines.append(
            f"你的名字是「{name}」；用户叫这些名字之一是在叫你："
            + "、".join(f"「{w}」" for w in words) + "。")
    else:
        lines.append(f"你的名字是「{name}」；用户叫这个名字是在叫你。")
    if wake_enabled:
        lines.append(
            "当前开启了唤醒词：只有叫了你的名字的话才会送到你这里；没叫名字的内容已经被过滤掉。"
            "即便如此，叫了名字之后的内容如果明显是在跟别人或别的助手说话，也不要抢着当成自己的任务。")
    else:
        lines.append(
            "当前没有开启唤醒词：用户不需要叫名字，房间里的其他声音也可能送到你这里，"
            "请按上面的规则判断这句话是不是在对你说，不是对你说就不要抢话。")
    if not assist_enabled:
        lines.append(_SCENE_CONTRACT_ASSIST_OFF)
    return "\n".join(lines)


def build_scene_context(*, scene_hint: str = "", reason: str = "",
                        wake_enabled: bool = False, wake_hit: bool = False,
                        prev_scene: str | None = None) -> str:
    """最新一条 user 消息尾部的初判提示（小段，不落历史）。"""
    scene = str(scene_hint or SCENE_UNCLEAR)
    label = {
        SCENE_DIRECT: "可能是对你说的话",
        SCENE_OTHER_AGENT: "可能是对别人/另一个助手说的、讨论或转述给别人",
        SCENE_AMBIENT: "可能是背景声或不是对你说的",
        SCENE_UNCLEAR: "本地线索不足，需要你判断这句话是不是对你说",
    }.get(scene, "需要你判断这句话是不是对你说")
    lines = [f"本地场景初判：{label}"]
    if reason:
        lines.append(f"线索：{reason[:60]}")
    if wake_enabled:
        lines.append("唤醒词：已开启，本轮已呼叫你的名字" if wake_hit else "唤醒词：已开启")
    if prev_scene:
        prev_label = {
            SCENE_DIRECT: "上一轮在对你说",
            SCENE_OTHER_AGENT: "上一轮在跟别人或另一个助手说话",
            SCENE_AMBIENT: "上一轮是背景声/不是对你说的",
        }.get(prev_scene, "")
        if prev_label:
            lines.append(prev_label)
    lines.append("请按【回应】/【提醒】/【沉默】规则输出，初判仅供参考。")
    return "<scene_context>\n" + "\n".join(lines) + "\n</scene_context>"


# ---------------------------------------------------------------- 输出标签解析
class SceneReplyFilter:
    """流式解析模型回复开头的控制标签，返回可安全送入分句/播报的正文。

    用法::

        f = SceneReplyFilter()
        for chunk in deltas:
            text, silent = f.feed(chunk)
            if silent: ...  # 整轮丢弃（后续 chunk 全部忽略）
            elif text: ...  # 送分句/TTS
        tail, silent = f.finish()
    """

    #: 开头最多等这么多字符看标签；超过就当普通正文（防模型一直不输出闭合括号）
    MAX_TAG_LOOKAHEAD = 12

    def __init__(self) -> None:
        self._buf = ""
        self.mode = MODE_REPLY
        self._resolved = False
        self._silent = False

    @property
    def resolved(self) -> bool:
        return self._resolved

    @property
    def silent(self) -> bool:
        return self._silent or self.mode == MODE_SILENT

    def _resolve_tag(self, tag: str) -> bool:
        """已知标签 → 模式；未知标签返回 False（当普通正文处理）。"""
        key = normalize_text(tag)
        mode = _TAG_MAP.get(key)
        if mode is None:
            # 容错："【回应/回答】" 之类带分隔的写法
            for part in re.split(r"[/|、,，\s]+", key):
                if part in _TAG_MAP:
                    mode = _TAG_MAP[part]
                    break
        if mode is None:
            return False
        self.mode = mode
        if mode == MODE_SILENT:
            self._silent = True
        return True

    def feed(self, text: str) -> tuple[str, bool]:
        """喂入一段增量；返回 ``(可播正文, 是否整轮静默)``。"""
        if self._silent or self.mode == MODE_SILENT:
            return "", True
        if not text:
            return "", False
        if self._resolved:
            return text, False
        self._buf += text
        stripped = self._buf.lstrip()
        if not stripped:
            return "", False
        opener = stripped[0]
        closer = {"【": "】", "[": "]", "（": "）"}.get(opener)
        if closer is None:
            # 第一个非空字符就不是标签：普通回复，原样放行
            self._resolved = True
            self._buf = ""
            return stripped, False
        end = stripped.find(closer)
        if end < 0:
            if len(stripped) > self.MAX_TAG_LOOKAHEAD:
                self._resolved = True
                self._buf = ""
                return stripped, False
            return "", False  # 继续等闭合括号
        tag = stripped[1:end]
        if not self._resolve_tag(tag):
            self._resolved = True
            self._buf = ""
            return stripped, False
        self._resolved = True
        self._buf = ""
        if self._silent or self.mode == MODE_SILENT:
            return "", True
        rest = stripped[end + 1:].lstrip(" \t\r\n:：")
        return rest, False

    def finish(self) -> tuple[str, bool]:
        """流结束：把还没决定/没吐出的缓冲冲出来。"""
        if self._silent or self.mode == MODE_SILENT:
            return "", True
        if self._resolved:
            return "", False
        rest = self._buf.strip()
        self._buf = ""
        self._resolved = True
        return rest, False


def parse_scene_reply(text: str) -> tuple[str, str]:
    """一次性解析（非流式；测试/摘要用）：返回 ``(mode, 正文)``。"""
    f = SceneReplyFilter()
    out, silent = f.feed(str(text or ""))
    if silent:
        return MODE_SILENT, ""
    tail, silent = f.finish()
    if silent:
        return MODE_SILENT, ""
    return f.mode, (out + tail).strip()
