"""桌宠小游戏在本机结算，模型只负责邀请和解说。"""

import random

HANDS = ("石头", "布", "剪刀")


class PetGames:
    def __init__(self):
        self.wins = self.losses = self.draws = 0

    def play(self, args):
        game = args.get("game")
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
                raise ValueError("先请主人出拳，石头、剪刀或布。")
            pet = random.choice(HANDS)
            if hand == pet:
                result = "平局"
                self.draws += 1
            elif HANDS[(HANDS.index(pet) + 1) % 3] == hand:
                result = "你赢了"
                self.wins += 1
            else:
                result = "维维美赢了"
                self.losses += 1
            return (f"你出{hand}，维维美出{pet}，{result}！"
                    f"你的战绩 {self.wins} 胜 {self.losses} 负 {self.draws} 平")
        raise ValueError("请选择掷骰子、抛硬币、抽签或猜拳。")
