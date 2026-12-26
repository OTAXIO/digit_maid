"""把显式本机指令转成已有的桌宠玩法参数。只解析一条，不接受任意工具名。"""

import re

from src.domain.companion_tools import SHOW_STEPS
from src.domain.pet_games import HANDS

# 示例也是面板入口。权限关闭时，整组入口和执行能力一起关闭。
COMMAND_EXAMPLES = (
    ("pet_show", "表演", "表演 转身 欢呼 坐下"),
    ("pet_show", "跟随", "跟随 20秒"),
    ("focus_timer", "专注", "专注 25分钟 起来走走"),
    ("play_game", "骰子", "骰子 2d6"),
    ("play_game", "抽签", "抽签 拉面，盖饭，饺子"),
    ("play_game", "硬币", "硬币"),
)
COMMAND_TOOLS = frozenset(item[0] for item in COMMAND_EXAMPLES)
_STEPS = {label: name for name, label in SHOW_STEPS.items()}
_STEPS.update({"左走": "go_left", "右走": "go_right", "过来": "come", "居中": "go_center",
               "笑": "smile", "睡觉": "sleep", "坐": "sit"})
_TIMER_OPS = {"暂停": "pause", "继续": "resume", "取消计时": "cancel", "进度": "status"}
_DIGITS = str.maketrans("０１２３４５６７８９Ｄｄ", "0123456789Dd")


def _show_steps(text):
    parts = re.split(r"[\s,，、→]+", text)
    if not 1 <= len(parts) <= 8:
        raise ValueError("一场表演需要 1～8 个动作。")
    steps = []
    for word in parts:
        step = _STEPS.get(word.removeprefix("再"))
        if not step:
            raise ValueError("没认出动作。试试「表演 转身 欢呼 坐下」。")
        steps.append(step)
    return steps


def _timer(text):
    match = re.fullmatch(r"([0-9０-９]{1,5})\s*(小时|分钟|分|秒|h|m|s)?(?:\s+(.+))?", text, re.I)
    if not match:
        raise ValueError("试试「计时 30秒 喝水」或「专注 25分钟」。")
    amount, unit, label = match.groups()
    unit = (unit or "分").lower()
    scale = 3600 if unit in ("小时", "h") else 1 if unit in ("秒", "s") else 60
    return {"operation": "start", "seconds": int(amount) * scale, "label": label or "专注"}


def parse_command(text: str) -> tuple[str, dict]:
    """指令面板可省略斜线。时长、选项和骰面上限由现有控制器统一校验。"""
    if not text or len(text) > 500 or len(text.strip().splitlines()) != 1:
        raise ValueError("一次输入一行指令，最多 500 字。")
    # 只转换数字参数，提醒正文、抽签选项中的全角字母和特殊符号原样保留。
    parts = text.strip().removeprefix("/").removeprefix("／").strip().split(maxsplit=1)
    if not parts:
        raise ValueError("点一个示例，再按 Enter 执行。")
    name = parts[0]
    arg = parts[1] if len(parts) > 1 else ""
    if name in ("跟随", "骰子", "猜"):
        arg = arg.translate(_DIGITS)
    if name == "表演":
        return "pet_show", {"mode": "perform", "steps": _show_steps(arg)}
    if name == "跟随":
        match = re.fullmatch(r"([0-9]{1,3})\s*(?:秒|s)?", arg or "20", re.I)
        if not match:
            raise ValueError("试试「跟随 20秒」，最长 120 秒。")
        return "pet_show", {"mode": "follow", "seconds": int(match[1])}
    if name == "停止" and not arg:
        return "pet_show", {"mode": "stop"}
    if name in ("专注", "计时"):
        return "focus_timer", _timer(arg or ("25" if name == "专注" else ""))
    if name in _TIMER_OPS and not arg:
        return "focus_timer", {"operation": _TIMER_OPS[name]}
    if name == "骰子":
        match = re.fullmatch(r"([0-9]{1,2})d([0-9]{1,3})", arg or "1d6", re.I)
        if not match:
            raise ValueError("试试「骰子 2d6」，即两枚六面骰。")
        return "play_game", {"game": "dice", "count": int(match[1]), "sides": int(match[2])}
    if name == "抽签":
        return "play_game", {"game": "pick", "options": re.split(r"\s*[,，、|]\s*", arg)}
    if name in ("硬币", "战绩") and not arg:
        return "play_game", {"game": "coin" if name == "硬币" else "score"}
    if name == "猜拳" and arg in HANDS:
        return "play_game", {"game": "rps", "hand": arg}
    if name in ("猜数字", "认输") and not arg:
        return "play_game", {"game": "guess", "operation": "start" if name == "猜数字" else "give_up"}
    if name == "猜" and re.fullmatch(r"[0-9]{1,3}", arg):
        return "play_game", {"game": "guess", "operation": "guess", "number": int(arg)}
    raise ValueError("没认出这条本机指令。点示例查看写法。")
