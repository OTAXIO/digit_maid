"""AI 陪伴的纯逻辑：人设提示词、情境描述、回复解析、对话记忆和搭话时机。

不依赖 Qt 与网络，便于单元测试；UI 层负责线程、计时和把结果交给桌宠播放。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, time
from typing import Iterable, Optional

# 模型可以选择的动作，以及写进提示词的说明。键是 maid_animations.yaml 里的动作名；
# walk 和 go_*、come 不是动画名，由 UI 层转成散步或走到指定位置。
ACTION_CHOICES: dict[str, str] = {
    "idle": "站着，平常状态",
    "talk": "开心地比划，适合打招呼、夸奖、鼓励",
    "cheer": "举手欢呼，庆祝成功",
    "smile": "微笑",
    "angry": "装生气、闹别扭",
    "shout": "大声加油",
    "special": "华丽的大动作，适合非常兴奋或炫耀",
    "think": "坐下托腮思考，适合认真回答问题",
    "sit": "坐下休息，适合闲聊、陪伴、发呆",
    "sleep": "打瞌睡，适合深夜或无聊时",
    "sweat": "流汗慌张，适合着急、提醒快到期的待办",
    "walk": "在原地附近来回溜达，适合无聊、打发时间",
    "go_left": "朝屏幕左边走一大段再停下；主人让你往左走、或让你去旁边而你在屏幕右半边时用",
    "go_right": "朝屏幕右边走一大段再停下；主人让你往右走、或让你去旁边而你在屏幕左半边时用",
    "go_center": "走到屏幕中间",
    "come": "走到主人鼠标所在的位置，主人叫你过来时用",
    "interact": "回应主人的触碰",
}

WALK_TARGET_ACTIONS = {"go_left", "go_right", "go_center", "come"}

# 编号沿用 PRTS「表情套组 / 维维美」的顺序，情绪名仅供本项目选图。
STICKERS = {
    "laugh": (1, "捧脸大笑"),
    "smug": (2, "暗自得意"),
    "angry": (3, "炸毛抗议"),
    "shock": (4, "目瞪口呆"),
    "proud": (5, "闭眼轻哼"),
    "sweat": (6, "心虚冒汗"),
}
ACTION_STICKERS = {"cheer": "laugh", "smile": "smug", "angry": "angry", "shout": "shock", "sweat": "sweat"}

MAX_SAY_CHARS = 120
USER_MAX_SAY_CHARS = 800
BUBBLE_MAX_SAY_CHARS = 160
MAX_USER_CHARS = 500
PROACTIVE_PROMPT = (
    "（主人没有说话，现在轮到你自主行动。结合情境决定做什么：多数时候只做一个动作、say 留空；"
    "只有在有理由时才开口，例如提醒快到期的待办、劝深夜休息、太久没被理会。）"
)

# 角色设定见 config/agent.md；文件缺失时用这段兜底，保证功能可用。
FALLBACK_AGENT = """你是桌面上的维什戴尔，愚人节的「绝对主角」维维美。
称对方为博士。爱看热闹、说话短促，常用反问拆台，偶尔自称维什戴尔大人。紧要关头先帮忙。"""

# 输出协议放在代码里而不是 agent.md：用户改人设时不会破坏程序解析。
OUTPUT_PROTOCOL = """## 输出格式（必须遵守）

1. 最终回复只输出一个 JSON 对象，不要输出任何其他文字：{"say": "要说的话", "action": "动作名"}
2. say 是你要说出口的话，中文口语，严禁包含「（动作：xxx）」「(action: xxx)」等动作括号标注。日常闲聊尽量简短（不超过 50 字）；若刚完成联网搜索、网页总结或日程查询，可以把关键结论说清楚（不超过 400 字，可用简短换行）。不想说话时 say 为空字符串。主人和你说话时必须回答，不能留空。
3. action 必须从下列动作里选一个最贴合当下的：
%s"""


@dataclass(frozen=True)
class CompanionReply:
    say: str
    action: Optional[str]
    sticker: Optional[str] = None


@dataclass(frozen=True)
class CompanionContext:
    now: datetime
    todos_today: tuple[str, ...] = ()
    unfinished_count: int = 0
    overdue: tuple[str, ...] = ()
    idle_minutes: int = 0
    pet_action: str = "idle"
    # 桌宠在屏幕上的横向位置描述，例如"屏幕右侧"；空串表示未知。
    pet_position: str = ""
    # 主人关闭 share_todos 时为 False：完全不提待办，避免让模型误以为"没有待办"。
    todos_shared: bool = True
    # 距上次自主开口的分钟数；None 表示本次启动后还没开过口。
    minutes_since_spoke: Optional[int] = None
    # 自主行动时是否还在开口冷却期内（冷却期内只能做动作）。
    speech_on_cooldown: bool = False


def build_system_prompt(
    agent_text: str = "",
    extra_persona: str = "",
    choices: Optional[dict[str, str]] = None,
    tools_section: str = "",
    stickers: bool = True,
) -> str:
    options = "\n".join(f"   - {name}：{desc}" for name, desc in (choices or ACTION_CHOICES).items())
    parts = [agent_text.strip() or FALLBACK_AGENT]
    if extra_persona.strip():
        parts.append("## 主人的个人补充（优先于上面的设定）\n\n" + extra_persona.strip())
    if tools_section.strip():
        parts.append(tools_section.strip())
    parts.append(OUTPUT_PROTOCOL % options)
    if stickers:
        options = "、".join(f"{key}={label}" for key, (_, label) in STICKERS.items())
        parts.append(
            '4. JSON 可加一个 "sticker" 字段。仅在有笑点、游戏胜负、强烈反应或博士点名要表情时选一张。'
            '普通聊天、认真解答、提醒、安慰时用 "none"。别把表情名写进台词。可选值为 ' + options + '、none。'
        )
    return "\n\n".join(parts)


_WEEKDAYS = "一二三四五六日"


def _describe_todos(context: CompanionContext) -> list[str]:
    lines = []
    if context.todos_today:
        shown = "；".join(context.todos_today[:6])
        more = f" 等 {len(context.todos_today)} 项" if len(context.todos_today) > 6 else ""
        lines.append(f"主人今天未完成的待办：{shown}{more}。")
    elif context.unfinished_count:
        lines.append(f"主人今天的待办都完成了，其他日期还有 {context.unfinished_count} 项未完成。")
    else:
        lines.append("主人目前没有未完成的待办。")
    if context.overdue:
        lines.append("已经过了截止时间的：" + "；".join(context.overdue[:4]) + "。")
    return lines


def describe_context(context: CompanionContext) -> str:
    now = context.now
    lines = [f"现在是 {now:%Y-%m-%d} 星期{_WEEKDAYS[now.weekday()]} {now:%H:%M}。"]
    if context.todos_shared:
        lines.extend(_describe_todos(context))
    if context.idle_minutes >= 5:
        lines.append(f"主人已经 {context.idle_minutes} 分钟没有和你互动了。")
    lines.append(f"你现在的动作：{context.pet_action}。")
    if context.pet_position:
        lines.append(f"你现在在{context.pet_position}。")
    return "\n".join(lines)


def _describe_speech_budget(context: CompanionContext) -> str:
    if context.speech_on_cooldown:
        return "你刚开过口，这一轮只做动作，say 必须留空。"
    if context.minutes_since_spoke is None:
        return "你这次启动后还没主动说过话。"
    return f"你上次主动说话是 {context.minutes_since_spoke} 分钟前。"


def wrap_user_message(context: CompanionContext, user_text: Optional[str]) -> str:
    """情境放在每条用户消息前面：历史里保留当时的情境，模型不会把旧时间当成现在。"""
    situation = describe_context(context)
    if user_text is None:
        return f"[情境]\n{situation}\n{_describe_speech_budget(context)}\n\n{PROACTIVE_PROMPT}"
    return f"[情境]\n{situation}\n\n[主人说]\n{user_text.strip()[:MAX_USER_CHARS]}"


_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)
_CODE_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")
_ACTION_ANNOTATION = re.compile(
    r"[（(\[【]\s*(?:(?:不说话[，,、]?\s*)?(?:只[^）)\]】]*?[。.]?\s*)?)?(?:动作|action)\s*[:：]\s*([a-zA-Z_]+)\s*[）)\]】]",
    re.IGNORECASE,
)


def _strip_action_annotations(text: str, allowed: set[str]) -> tuple[str, Optional[str]]:
    recovered: Optional[str] = None
    for found in _ACTION_ANNOTATION.finditer(text):
        candidate = found.group(1).strip()
        if candidate in allowed:
            recovered = candidate
    cleaned = _ACTION_ANNOTATION.sub("", text)
    return cleaned, recovered


def _clean_say(text: str, *, max_chars: int = MAX_SAY_CHARS) -> str:
    # 保留单个换行以便展示日程列表或搜索摘要，只折叠多余空白并去掉可能泄露的动作括号。
    text = _ACTION_ANNOTATION.sub("", text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    cleaned = "\n".join(line for line in lines if line).strip().strip('"').strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 1] + "…"
    return cleaned


def parse_reply(
    raw: str,
    allowed_actions: Iterable[str] = ACTION_CHOICES,
    *,
    max_say_chars: int = MAX_SAY_CHARS,
) -> CompanionReply:
    """解析 {"say", "action"}；say 可以为空（只做动作）。

    模型没按格式输出时，把整段文字当作台词，并兜底剥离/提取「（动作：xxx）」标注。
    """
    allowed = set(allowed_actions)
    text = _CODE_FENCE.sub("", raw.strip())
    match = _JSON_OBJECT.search(text)
    if match:
        try:
            payload = json.loads(match.group(0))
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            action = payload.get("action")
            action = action if isinstance(action, str) and action in allowed else None
            raw_say = payload.get("say")
            if isinstance(raw_say, str):
                stripped_say, recovered = _strip_action_annotations(raw_say, allowed)
                if action is None and recovered is not None:
                    action = recovered
                say = _clean_say(stripped_say, max_chars=max_say_chars)
            else:
                say = ""
            if say or action:
                # 兼容只返回动作的模型，短台词才根据强表情动作补图。
                fallback = ACTION_STICKERS.get(action) if len(say) <= 40 else None
                sticker = payload.get("sticker", fallback)
                if not say or not isinstance(sticker, str) or sticker not in STICKERS:
                    sticker = None
                return CompanionReply(say, action, sticker)
    fallback_raw = _JSON_OBJECT.sub("", text) or text
    stripped_fallback, recovered_action = _strip_action_annotations(fallback_raw, allowed)
    return CompanionReply(_clean_say(stripped_fallback, max_chars=max_say_chars), recovered_action)


class ConversationMemory:
    """保留最近若干轮对话，保证消息以 user 开头且 user/assistant 交替。"""

    def __init__(self, max_turns: int = 8):
        self.max_turns = max_turns
        self._messages: list[dict[str, str]] = []

    def messages_with(self, user_content: str) -> list[dict[str, str]]:
        return [*self._messages, {"role": "user", "content": user_content}]

    def record(self, user_content: str, assistant_content: str) -> None:
        self._messages += [
            {"role": "user", "content": user_content},
            {"role": "assistant", "content": assistant_content},
        ]
        overflow = len(self._messages) - self.max_turns * 2
        if overflow > 0:
            del self._messages[:overflow]

    def clear(self) -> None:
        self._messages.clear()

    def __len__(self) -> int:
        return len(self._messages) // 2


def _parse_clock(text: str) -> time:
    hour, minute = text.split(":")
    return time(int(hour), int(minute))


def in_quiet_hours(now: datetime, quiet_hours: str) -> bool:
    if not quiet_hours:
        return False
    try:
        start_text, end_text = quiet_hours.split("-", 1)
        start, end = _parse_clock(start_text.strip()), _parse_clock(end_text.strip())
    except ValueError:
        return False
    current = now.time()
    if start <= end:
        return start <= current < end
    return current >= start or current < end  # 跨零点，例如 23:30-08:00
