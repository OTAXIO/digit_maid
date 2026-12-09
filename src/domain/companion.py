"""AI 陪伴的纯逻辑：人设提示词、情境描述、回复解析、对话记忆和搭话时机。

不依赖 Qt 与网络，便于单元测试；UI 层负责线程、计时和把结果交给桌宠播放。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, time
from typing import Iterable, Optional

# 模型可以选择的动作，以及写进提示词的说明。键是 maid_animations.yaml 里的动作名。
ACTION_CHOICES: dict[str, str] = {
    "idle": "站着，平常状态",
    "talk": "开心地比划，适合打招呼、夸奖、鼓励",
    "special": "华丽的大动作，适合非常兴奋或炫耀",
    "think": "坐下思考，适合认真回答问题",
    "sit": "坐下休息，适合闲聊、陪伴",
    "sleep": "打瞌睡，适合深夜或无聊时",
    "sweat": "流汗慌张，适合着急、提醒快到期的待办",
    "interact": "回应主人的触碰",
}

MAX_SAY_CHARS = 120
MAX_USER_CHARS = 500
PROACTIVE_PROMPT = "（主人没有说话。结合当前情境，主动对主人说一句自然的话；没有合适的话题就聊点轻松的。）"

BASE_PERSONA = """你是住在主人电脑桌面上的桌宠「维维美」（维什戴尔的 Q 版形象）。
性格：自信、有点傲娇、嘴上不饶人但其实很关心主人；说话简短俏皮，偶尔自称「本小姐」。
你会看到当前时间、主人今天的待办和主人的状态。可以据此提醒、鼓励或闲聊，但不要每次都提待办。

规则：
1. 只输出一个 JSON 对象，不要输出其他文字，格式：{"say": "要说的话", "action": "动作名"}
2. say 用中文，口语化，不超过 50 个字；不要使用 Markdown 和表情符号代码。
3. action 从下列动作中选一个最贴合语气的：
%s
4. 你不能替主人操作电脑、打开网页或修改待办；被要求时说明自己做不到即可。"""


@dataclass(frozen=True)
class CompanionReply:
    say: str
    action: Optional[str]


@dataclass(frozen=True)
class CompanionContext:
    now: datetime
    todos_today: tuple[str, ...] = ()
    unfinished_count: int = 0
    overdue: tuple[str, ...] = ()
    idle_minutes: int = 0
    pet_action: str = "idle"
    # 主人关闭 share_todos 时为 False：完全不提待办，避免让模型误以为"没有待办"。
    todos_shared: bool = True


def build_system_prompt(extra_persona: str = "", choices: Optional[dict[str, str]] = None) -> str:
    options = "\n".join(f"   - {name}：{desc}" for name, desc in (choices or ACTION_CHOICES).items())
    prompt = BASE_PERSONA % options
    if extra_persona.strip():
        prompt += "\n\n主人补充的设定：\n" + extra_persona.strip()
    return prompt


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
    return "\n".join(lines)


def wrap_user_message(context: CompanionContext, user_text: Optional[str]) -> str:
    """情境放在每条用户消息前面：历史里保留当时的情境，模型不会把旧时间当成现在。"""
    situation = describe_context(context)
    if user_text is None:
        return f"[情境]\n{situation}\n\n{PROACTIVE_PROMPT}"
    return f"[情境]\n{situation}\n\n[主人说]\n{user_text.strip()[:MAX_USER_CHARS]}"


_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)
_CODE_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")


def _clean_say(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip().strip('"').strip()
    if len(text) > MAX_SAY_CHARS:
        text = text[: MAX_SAY_CHARS - 1] + "…"
    return text


def parse_reply(raw: str, allowed_actions: Iterable[str] = ACTION_CHOICES) -> CompanionReply:
    """解析 {"say", "action"}；模型没按格式输出时，把整段文字当作台词、不触发动作。"""
    allowed = set(allowed_actions)
    text = _CODE_FENCE.sub("", raw.strip())
    match = _JSON_OBJECT.search(text)
    if match:
        try:
            payload = json.loads(match.group(0))
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("say"), str) and payload["say"].strip():
            action = payload.get("action")
            return CompanionReply(_clean_say(payload["say"]), action if action in allowed else None)
    return CompanionReply(_clean_say(_JSON_OBJECT.sub("", text) or text), None)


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
