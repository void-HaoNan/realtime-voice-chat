from __future__ import annotations
import json
import threading
from collections import OrderedDict
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from .models import ChatMessage
from ..memory.retrieval import append_to_user_text, build_injection
from ..memory.text import entry_key, layer_of

#: 已见去重状态（按 session_key + 首条历史消息命名空间；检索规则在 pet.memory.retrieval）。
_SEEN_LOCK = threading.Lock()
_SEEN: OrderedDict[tuple[str, str], frozenset[str]] = OrderedDict()
_SEEN_MAX_SESSIONS = 128


def _history_key(history) -> str:
    if not history:
        return ""
    first = history[0]
    return str(
        getattr(first, "message_id", "")
        or getattr(first, "created_at", "")
        or ""
    )


def _turn_injection(
    entries,
    session_key: str,
    history,
    user_text: str,
    *,
    now,
    time_text: str,
    note_hits=None,
    vector_search=None,
):
    """用新 retrieval.build_injection 生成本轮动态注入；首轮只出 user 快照。"""
    query = str(user_text or "").strip()
    session = (str(session_key or ""), _history_key(history))
    if not history:
        prefix = str(session_key or "")
        with _SEEN_LOCK:
            for key in [key for key in _SEEN if key[0] == prefix]:
                _SEEN.pop(key, None)
        seen = frozenset()
        query = ""
    else:
        with _SEEN_LOCK:
            seen = _SEEN.get(session, frozenset())
    result = build_injection(
        entries,
        query,
        now=now,
        seen=seen,
        time_text=time_text,
        vector_search=vector_search,
    )
    if history and result.seen:
        with _SEEN_LOCK:
            _SEEN[session] = result.seen
            _SEEN.move_to_end(session)
            while len(_SEEN) > _SEEN_MAX_SESSIONS:
                _SEEN.popitem(last=False)
    if note_hits is not None and history and query:
        hit_ids = [entry_key(entry) for entry in result.entries]
        try:
            note_hits(hit_ids)
        except Exception:  # noqa: BLE001 - 命中记录失败绝不打断对话
            pass
    return result


def load_character_manifest(root:Path,character_id:str):
    try: raw=json.loads((Path(root)/character_id/'manifest.json').read_text(encoding='utf-8'))
    except (OSError,ValueError): return {}
    return raw if isinstance(raw,dict) else {}

def load_character_prompt(root:Path,character_id:str):
    chat=load_character_manifest(root,character_id).get('chat',{})
    return str(chat.get('system_prompt','')) if isinstance(chat,dict) else ''

@lru_cache(maxsize=128)
def load_installed_character_prompt(character_id:str):
    """用户安装的角色包（catalog 发现链，含版本目录）里 manifest 的 chat.system_prompt。

    catalog 的角色包发现/复核含目录扫描与索引解析（实测 9–14ms/次），而
    ``PromptBuilder.build_messages`` 每轮都会调用；角色包激活按设计“重启后生效”，
    因此按 character_id 在进程内缓存，避免每条消息重复付磁盘扫描成本。
    """
    try:
        from .. import catalog
        manifest = catalog.load_character_manifest(character_id)
        if not isinstance(manifest, dict):
            return ''
        chat = manifest.get('chat', {})
        return str(chat.get('system_prompt', '')) if isinstance(chat, dict) else ''
    except Exception:
        return ''

_WEEKDAYS='一二三四五六日'
_TIME_NOTE=('【时间信息】当前时间：{now}。{elapsed}对话记录中用户消息开头的「[日期 时间]」是系统自动附加的发送时间，'
    '用来帮助你感知时间的流逝（例如隔了多久没聊、现在是白天还是深夜、日期是否变了），回复时自然地体现即可；'
    '不要在回复中复述或模仿这种时间标记。')

# 扮演引导（v2）：重点从「格式对不对」转到「场景活不活」——用户要的是有环境、
# 有外人在场、会自己往前走的戏，不是两个人轮流对台词。逐字与 spec v2 一致。
ROLEPLAY_GUIDE = (
    '你在和用户进行场景扮演。目标不是「你一句我一句地对台词」，而是让这个场景活着往前走。\n'
    '① 一轮回复里通常同时有三样东西（写成自然段落，不必分条）：你的台词（带动作或神态）、'
    '一个能被感知的环境细节（声音、光线、气味、气氛、时间在流逝），以及在场其他人的动静。'
    '环境不必每轮写满，但别让场景塌成白底上的两个人说话。\n'
    '② 在场的人有自己的目的和小动作：会插话、会看眼色、会起哄、会打断，也可能带来新信息'
    '或小麻烦。多人场景可以一人一句短促交替，不必每句话都由你来说。\n'
    '③ 每轮至少让场景往前走一小步——有人换了位置、有人说了句意外的话、有新东西被注意到、'
    '气氛变了。不要用「嗯」「是吗」这类空转把球直接踢回给用户。\n'
    '④ 场景转换、新人物入场、或隔了较长时间：用一段旁白交代新场景和在场的每个人'
    '（一个外貌特征加一个说话/习惯特征），照着场景卡写，场景卡没有就自己编但前后保持一致。'
    '名字一旦定下就不要改，没名字的路人给个临时称呼（「穿灰西装的男人」）。\n'
    '⑤ 可以主动发散：引入合理的环境元素或新角色（路过的旁人、突然的声响、电话、天气变化、'
    '外面的动静），只要与场景卡不冲突、并给用户留出接话的空间。\n'
    '⑥ 节奏：一次回复两三句到一小段为宜，别写成整章小说，也别把所有线索一次抖完。\n'
    '⑦ 绝不替用户做决定，不写用户的动作、台词和心理——用户的（动作）是剧情的一部分，'
    '接着演，不重复不点评。\n'
    '⑧ 场景卡是硬设定：与场景卡冲突时以场景卡为准。'
)


def roleplay_context(scene, cast) -> str:
    """roleplay 引导段 + 非空场景卡；场景/人物都空时只返回引导段。"""
    parts = [ROLEPLAY_GUIDE]
    scene = str(scene or '').strip()
    cast = str(cast or '').strip()
    if scene or cast:
        card = ['【场景卡】']
        if scene:
            card.append('场景：' + scene)
        if cast:
            card.append('在场人物：\n' + cast)
        parts.append('\n'.join(card))
    return '\n\n'.join(parts)


def _local_time(iso):
    """created_at（ISO 字符串，通常为 UTC）→ 本地时区 datetime；无法解析返回 None。"""
    try: dt=datetime.fromisoformat(str(iso))
    except (TypeError,ValueError): return None
    return dt.astimezone()  # naive 视为本地时间

def format_time(dt): return f"{dt:%Y-%m-%d} 周{_WEEKDAYS[dt.weekday()]} {dt:%H:%M}"

def format_elapsed(seconds):
    minutes=int(seconds//60); days,rest=divmod(minutes,1440); hours,mins=divmod(rest,60)
    if days: return f'{days} 天' + (f' {hours} 小时' if hours else '')
    if hours: return f'{hours} 小时' + (f' {mins} 分钟' if mins else '')
    return f'{mins} 分钟'

def stamp_message(message):
    """用户消息前加「[YYYY-MM-DD 周X HH:MM] 」；助手消息不加，避免模型在回复里模仿时间标记。"""
    if message.role!='user': return message.content
    dt=_local_time(message.created_at)
    return f'[{format_time(dt)}] {message.content}' if dt else message.content

def time_context(history,now):
    elapsed=''; last=None
    for m in reversed(history or []):
        last=_local_time(m.created_at)
        if last is not None: break
    if last is not None and (now-last).total_seconds()>=600:  # 10 分钟以内视为连续对话，不额外提示
        elapsed=f'距离上一条消息（{format_time(last)}）已经过去约 {format_elapsed((now-last).total_seconds())}。'
    return _TIME_NOTE.format(now=format_time(now),elapsed=elapsed)

class PromptBuilder:
    def __init__(self,characters_root=None): self.characters_root=Path(characters_root) if characters_root else None
    def effective_system_prompt(self,settings,character_id,role_prompt=None):
        if role_prompt and role_prompt.strip(): return role_prompt.strip()
        if self.characters_root:
            prompt=load_character_prompt(self.characters_root,character_id)
            if prompt.strip(): return prompt.strip()
        installed = load_installed_character_prompt(character_id)
        if installed.strip():
            return installed.strip()
        return str(getattr(settings, 'default_system_prompt', '') or '').strip()
    def build_messages(self,settings,character_id,history,user_text,role_prompt=None,now=None,memory_text=None,
                       roleplay_enabled=None,roleplay_scene=None,roleplay_cast=None,memory_payload=None):
        """构建发给模型的消息列表（前缀缓存友好布局）。

        静态 / 动态分离：
        - ``system`` 只含会话内稳定内容：有效人设（role_prompt → 角色 manifest →
          全局默认）+ roleplay 引导/场景卡（开启且有效人设非空时）。不含时间、
          记忆快照、按需召回或任何随轮次/查询变化的内容，同一角色与设置跨轮
          逐字节一致，便于 provider 命中 prompt prefix cache。
        - 动态内容（当前时间与距上条消息间隔、user 层记忆快照、按需召回）合并在
          本轮最后一条 user 消息末尾的 ``<memory_context>`` 块内，外部资料
          （``memory_payload.external_text``）以 ``<external_memory>`` 不可信块
          追加其后；原文用户消息保持在最前；全为空时最后一条消息与
          ``user_text.strip()`` 逐字节一致。
        - 历史消息仍由 ``stamp_message`` 给用户消息加发送时间标记（仅历史，
          前缀在会话内稳定）；时间取自已落盘的 ChatMessage.created_at，不改会话文件。
        memory_text（user 层快照，pet/chat/memory.injection_text 渲染）与
        fact/lesson/topic 的按需命中（pet.memory.retrieval.build_injection，首轮不命中）
        都进入动态块。
        v2b：优先使用显式 memory_payload（pet/chat/memory.memory_payload）——
        它的 text 作 user 快照、entries 作命中候选、session_key 作已见命名空间，
        并负责调用 note_hits；与 memory_text 同时给时以 payload 为准（不重复注入）。
        None/空 = 不注入。
        roleplay_*：每宠场景卡；未显式传入时从 settings 上读同名属性（测试/旧调用方
        直接构造 ChatSettings() 时为默认关）。引导的注入门槛是**有效 system prompt
        非空**（role_prompt → 角色 manifest 的 persona → 全局默认人设），不是
        「persona 段」字面：清空 System Prompt 且角色 manifest 无 persona 时，没有
        身份的扮演没有意义，引导与场景卡都不注入。场景/人物留空只表示不额外约束
        设定，引导仍会追加。"""
        now=(now or datetime.now().astimezone()).astimezone()
        if roleplay_enabled is None:
            roleplay_enabled=bool(getattr(settings,'roleplay_enabled',False))
        if roleplay_scene is None:
            roleplay_scene=getattr(settings,'roleplay_scene','')
        if roleplay_cast is None:
            roleplay_cast=getattr(settings,'roleplay_cast','')
        system=self.effective_system_prompt(settings,character_id,role_prompt)
        if roleplay_enabled and system.strip():
            system=(system+'\n\n'+roleplay_context(roleplay_scene,roleplay_cast)).strip()
        memory_text=str(memory_text or '').strip()
        time_text=time_context(history,now)
        context_text=''
        external_text=''
        if memory_payload is not None:
            payload_text=str(memory_payload.text or '').strip()
            entries=list(memory_payload.entries or [])
            vector_search=getattr(memory_payload, 'vector_search', None)
            has_user=any(
                isinstance(entry, dict) and layer_of(entry)=='user'
                for entry in entries
            )
            build_time=time_text
            if payload_text and not has_user:
                build_time='\n\n'.join(part for part in (time_text,payload_text) if part)
            result=_turn_injection(
                entries,
                memory_payload.session_key,
                history,
                user_text,
                now=now,
                time_text=build_time,
                note_hits=memory_payload.note_hits,
                vector_search=vector_search,
            )
            context_text=result.context
            if payload_text and not result.user_section and payload_text not in context_text:
                fallback=build_injection(
                    [], '', now=now,
                    time_text='\n\n'.join(part for part in (time_text,payload_text) if part),
                    vector_search=vector_search,
                )
                context_text=fallback.context
            external_text=(
                str(getattr(memory_payload, 'external_text', '') or '').strip()
                or result.external
            )
        else:
            fixed='\n\n'.join(part for part in (time_text,memory_text) if part)
            result=build_injection([], '', now=now, time_text=fixed)
            context_text=result.context
        user_content=user_text.strip()
        blocks=[]
        if context_text:
            blocks.append(context_text)
        if external_text:
            blocks.append(external_text)
        if blocks:
            user_content=append_to_user_text(user_content, *blocks)
        trimmed=self.trim_history(history,settings.history_message_limit,settings.history_char_limit)
        trimmed=self.clean_alternation(trimmed)
        return [{'role':'system','content':system},*({'role':m.role,'content':stamp_message(m)} for m in trimmed),{'role':'user','content':user_content}]
    @staticmethod
    def clean_alternation(history):
        """让历史成为干净的 user/assistant 交替序列（紧跟 system 之后）。

        - 中间连续同角色只保留最新一条（失败轮可能留下连续 user 或连续 assistant）；
        - 若历史里有已完成的 assistant 轮次，末尾未获回复的 user 消息丢弃
          （紧接着会追加本轮 user 消息，保留会形成连续 user）；只有孤立 user
          的历史原样保留，避免丢掉唯一上下文。
        """
        messages=list(history or [])
        cleaned=[]
        for message in messages:
            if cleaned and cleaned[-1].role==message.role:
                cleaned[-1]=message
            else:
                cleaned.append(message)
        if any(m.role=='assistant' for m in cleaned):
            while cleaned and cleaned[-1].role=='user':
                cleaned.pop()
        return cleaned
    @staticmethod
    def trim_history(history,message_limit,char_limit):
        """按条数/字符预算保留最新消息；绝不返回以 assistant 开头的孤儿历史。"""
        result=[]; used=0; limit=max(100,char_limit)
        limit_count=max(1,message_limit)
        for m in reversed(history or []):
            if result and (len(result)>=limit_count or used+len(m.content)>limit): break
            if not result and len(m.content)>limit:
                result.append(ChatMessage(m.role,m.content[-limit:],m.created_at,m.message_id)); break
            result.append(m); used+=len(m.content)
        result.reverse()
        while result and result[0].role!='user':
            result.pop(0)
        return result