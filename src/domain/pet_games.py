"""桌宠小游戏在本机结算，模型只负责邀请和解说。"""

import random
from dataclasses import dataclass, field

from src.domain.companion import CompanionReply

HANDS = ("石头", "布", "剪刀")
MAX_ATTEMPTS = 7
DUEL_LINES = {
    "win": ("angry", "angry", ("……这手套碍事。再来。", "别急着笑，三局两胜！", "这分归你，手套归我扔。")),
    "loss": ("smile", "smug", ("这就被我看穿了？", "报酬就收一块小蛋糕吧。", "下次出拳，记得藏好笑。")),
    "draw": ("interact", "proud", ("学我出拳？有意思。", "谁教你读心的？", "下回数到三，一起换。")),
}


@dataclass
class NumberRound:
    """只有提交有效猜测才扣次数。界面和模型只能读取公开提示。"""

    low: int = 1
    high: int = 100
    remaining: int = MAX_ATTEMPTS
    last: int | None = None
    _answer: int | None = field(default=None, repr=False)
    outcome: str = ""
    won: bool = False

    @property
    def active(self):
        return self._answer is not None

    @property
    def attempts(self):
        return MAX_ATTEMPTS - self.remaining

    @property
    def hint(self):
        if not self.active or self.last is None:
            return ""
        return f"{self.last} 猜小了" if self.last < self.low else f"{self.last} 猜大了"

    def status(self):
        if not self.active:
            return self.outcome or "猜数字尚未开始"
        hint = self.hint + "，" if self.hint else ""
        return f"{hint}范围 {self.low}～{self.high}，还剩 {self.remaining} 次"

    def play(self, operation, number=None):
        if operation == "status":
            return self.status()
        if operation == "start":
            if self.active:
                raise ValueError("这局还没结束，" + self.status())
            self.low, self.high, self.remaining = 1, 100, MAX_ATTEMPTS
            self.last, self.outcome, self.won = None, "", False
            self._answer = random.randint(self.low, self.high)
            return "猜数字开始，" + self.status()
        if not self.active:
            raise ValueError("请先开始一局猜数字。")
        if operation == "give_up":
            self.outcome = f"本局已结束，答案是 {self._answer}。"
        elif operation == "guess":
            if type(number) is not int or not self.low <= number <= self.high:
                raise ValueError(f"请输入 {self.low}～{self.high} 之间的整数，本次不扣次数。")
            self.last = number
            self.remaining -= 1
            if number == self._answer:
                self.won = True
                self.outcome = f"第 {self.attempts} 次猜中，答案是 {number}！"
            elif not self.remaining:
                self.outcome = f"机会用完啦，答案是 {self._answer}。"
            elif number < self._answer:
                self.low = number + 1
            else:
                self.high = number - 1
        else:
            raise ValueError("请选择开始、猜数、查看进度或认输。")
        if self.outcome:
            self._answer = None
        return self.status()


class PetGames:
    def __init__(self):
        self.wins = self.losses = self.draws = 0
        self.round = NumberRound()
        self.best = None
        self.last_duel = ""
        self.duel_hands = None
        self.last_outcome = ""
        self.last_game = ""

    def score(self):
        return f"{self.wins} 胜 {self.losses} 负 {self.draws} 平"

    def context(self):
        parts = []
        if self.last_duel:
            parts.append(f"上次猜拳，{self.last_duel} 你的战绩 {self.score()}")
        if self.round.active or self.round.outcome:
            parts.append("猜数字 " + self.round.status())
        if self.best is not None:
            parts.append(f"猜数字最佳 {self.best} 次")
        return "。".join(parts)

    def local_reply(self, args):
        """快捷操作的台词与动作也要对应本机判定，不能让模型代猜或改分。"""
        message = self.play(args)
        if args.get("game") == "rps":
            action, sticker, lines = DUEL_LINES[self.last_outcome]
            line = lines[(self.wins + self.losses + self.draws - 1) % len(lines)]
            return CompanionReply(self.last_duel + line, action, sticker)
        if args.get("game") in ("dice", "coin", "pick"):
            return CompanionReply(message + "。说好了，可不许反悔。", "smile", "smug")
        if args.get("game") != "guess" or args.get("operation") == "status":
            return CompanionReply(message, None)
        if args["operation"] == "start":
            return CompanionReply("博士，1 到 100。七次之内能逮住我吗？", "smile", "smug")
        if args["operation"] == "give_up":
            return CompanionReply(message + "下回多给你一秒钟想想。", "smile", "proud")
        if self.round.won:
            line = "你偷看了吧？！" if self.round.attempts == 1 else "行啊，这回算你赢。"
            return CompanionReply(message + line, "cheer", "shock" if self.round.attempts == 1 else "laugh")
        if not self.round.active:
            return CompanionReply(message + "这局归我了。", "smile", "proud")
        left = self.round.high - self.round.low + 1
        if left == 1:
            return CompanionReply(f"{self.round.hint}。……不许笑，报数吧。", "sweat", "shock")
        if self.round.remaining == 1:
            return CompanionReply(f"{self.round.hint}。最后一发，瞄准了。", "think", "proud")
        if left <= 10:
            return CompanionReply(f"{self.round.hint}。啧，就剩 {left} 个位置了。", "sweat", "sweat")
        lines = ("再往前探探。", "还早，别急着点引信。", "想听提示？拿蛋糕来换。")
        return CompanionReply(f"{self.round.hint}。{lines[(self.round.attempts - 1) % len(lines)]}", "smile")

    def play(self, args):
        game = args.get("game")
        if game == "score":
            return self.context() or "还没玩过猜拳或猜数字。"
        if game == "guess":
            op = args.get("operation")
            result = self.round.play(op, args.get("number"))
            self.last_game = game
            if op == "guess" and self.round.won:
                self.best = min(self.best or MAX_ATTEMPTS, self.round.attempts)
            return result
        if game == "coin":
            return "硬币落地了，" + random.choice(("正面", "反面"))
        if game == "dice":
            count, sides = args.get("count", 1), args.get("sides", 6)
            if type(count) is not int or not 1 <= count <= 10 or type(sides) is not int or not 2 <= sides <= 100:
                raise ValueError("请掷 1 到 10 枚骰子，每枚 2 到 100 面。")
            rolls = [random.randint(1, sides) for _ in range(count)]
            return f"{count}d{sides} 掷出 {'、'.join(map(str, rolls))}，合计 {sum(rolls)} 点"
        if game == "pick":
            options = args.get("options")
            if not isinstance(options, list) or not 2 <= len(options) <= 20 or not all(
                isinstance(option, str) and 1 <= len(option.strip()) <= 40 for option in options
            ):
                raise ValueError("请提供 2 到 20 个选项，每项 1 到 40 字。")
            choices = list(dict.fromkeys(option.strip() for option in options))
            if len(choices) < 2:
                raise ValueError("至少需要两个不同选项。")
            return "抽到了「" + random.choice(choices) + "」"
        if game == "rps":
            hand = args.get("hand")
            if hand not in HANDS:
                raise ValueError("先请博士出拳，石头、剪刀或布。")
            pet = random.choice(HANDS)
            self.duel_hands = (hand, pet)
            self.last_game = game
            if hand == pet:
                result = "平局"
                self.last_outcome = "draw"
                self.draws += 1
            elif HANDS[(HANDS.index(pet) + 1) % 3] == hand:
                result = "你赢了"
                self.last_outcome = "win"
                self.wins += 1
            else:
                result = "维维美赢了"
                self.last_outcome = "loss"
                self.losses += 1
            self.last_duel = f"你出{hand}，维维美出{pet}，{result}！"
            return self.last_duel + f"你的战绩 {self.score()}"
        raise ValueError("请选择掷骰子、抛硬币、抽签、猜拳、猜数字或查看战绩。")
