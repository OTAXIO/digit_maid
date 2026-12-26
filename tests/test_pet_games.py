"""本地交互和 AI 工具共用一份局面。未揭晓的数字不能出现在回执里。"""

import unittest
from unittest.mock import patch

from src.domain.companion_tools import TOOLS_BY_NAME, resolve_enabled_tools
from src.domain.pet_games import PetGames


class GameSessionTests(unittest.TestCase):
    def setUp(self):
        self.games = PetGames()

    def start(self, answer=73):
        with patch("src.domain.pet_games.random.randint", return_value=answer):
            return self.games.play({"game": "guess", "operation": "start"})

    def guess(self, number):
        return self.games.play({"game": "guess", "operation": "guess", "number": number})

    def test_tool_schema_exposes_guess_and_read_only_score(self):
        spec = TOOLS_BY_NAME["play_game"].input_schema["properties"]
        self.assertIn("guess", spec["game"]["enum"])
        self.assertIn("score", spec["game"]["enum"])
        self.assertEqual(spec["number"]["maximum"], 100)

    def test_bounds_narrow_without_revealing_answer_until_win(self):
        self.assertNotIn("73", self.start())
        self.assertIn("小了", self.guess(50))
        self.assertIn("大了", self.guess(80))
        status = self.games.play({"game": "guess", "operation": "status"})
        self.assertNotIn("73", status)
        self.assertIn("51～79", status)
        self.assertIn("5 次", status)
        self.assertNotIn("73", self.games.context())
        self.assertIn("猜中", self.guess(73))
        self.assertFalse(self.games.round.active)
        self.assertIn("73", self.games.context())
        self.assertEqual(self.games.best, 3)

    def test_duplicate_invalid_and_impossible_guesses_spend_no_turn(self):
        self.start()
        self.guess(50)
        for invalid in (50, 49, -2, 0, 101, True, 65.5, "73", None):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.guess(invalid)
        with self.assertRaises(ValueError):
            self.start(15)
        self.assertEqual(self.games.round.remaining, 6)
        self.assertIn("猜中", self.guess(73))

    def test_last_chance_win_and_loss_reveal_answer_and_keep_best(self):
        self.start(1)
        for number in range(100, 94, -1):
            self.guess(number)
        self.assertIn("猜中", self.guess(1))
        self.assertEqual(self.games.best, 7)
        self.start(100)
        for number in range(1, 8):
            result = self.guess(number)
        self.assertIn("100", result)
        self.assertFalse(self.games.round.active)
        with self.assertRaises(ValueError):
            self.guess(100)
        self.start(100)
        self.guess(100)
        self.assertEqual(self.games.best, 1)
        self.start()
        self.guess(70)
        self.guess(73)
        self.assertEqual(self.games.best, 1)

    def test_give_up_reveals_answer_but_does_not_score(self):
        self.start()
        self.assertIn("73", self.games.play({"game": "guess", "operation": "give_up"}))
        self.assertFalse(self.games.round.active)
        self.assertIsNone(self.games.best)
        with self.assertRaises(ValueError):
            self.games.play({"game": "guess", "operation": "give_up"})

    def test_score_query_does_not_play_or_disturb_number_round(self):
        self.start()
        with patch("src.domain.pet_games.random.choice", return_value="剪刀"):
            self.games.play({"game": "rps", "hand": "石头"})
        for _ in range(2):
            self.assertIn("1 胜 0 负 0 平", self.games.play({"game": "score"}))
        self.assertIn("石头", self.games.context())
        self.assertIn("猜中", self.guess(73))

    def test_local_status_is_neutral_and_hints_follow_the_last_guess(self):
        status = {"game": "guess", "operation": "status"}
        self.assertEqual(self.games.local_reply(status).say, self.games.round.status())
        self.start()
        self.assertFalse(self.games.round.hint)
        reply = self.games.local_reply({"game": "guess", "operation": "guess", "number": 50})
        self.assertIn("50 猜小了", reply.say)
        self.assertNotIn("51～100", reply.say)  # 范围由面板单独显示
        self.assertIn("51～100", self.games.local_reply(status).say)
        self.assertEqual(self.games.round.hint, "50 猜小了")
        self.assertEqual(self.games.round.remaining, 6)

    def test_same_hand_can_get_different_quips_without_changing_score(self):
        for hand, outcome in (("石头", "win"), ("布", "loss"), ("剪刀", "draw")):
            with patch("src.domain.pet_games.random.choice", return_value="剪刀"):
                lines = [self.games.local_reply({"game": "rps", "hand": hand}).say for _ in range(2)]
            self.assertEqual(self.games.last_outcome, outcome)
            self.assertNotEqual(*lines)
            self.assertIn(hand, self.games.duel_hands)
            self.assertIn("剪刀", self.games.duel_hands)
        self.assertEqual(self.games.score(), "2 胜 2 负 2 平")


class PetGamesTests(unittest.TestCase):
    def test_random_results_and_score(self):
        games = PetGames()
        with patch("src.domain.pet_games.random.randint", side_effect=[3, 6]):
            self.assertIn("合计 9 点", games.play({"game": "dice", "count": 2}))
        with patch("src.domain.pet_games.random.choice", side_effect=["石头", "布", "剪刀", "正面", "面"]):
            for _ in range(3):
                result = games.play({"game": "rps", "hand": "布"})
            self.assertIn("1 胜 1 负 1 平", result)
            self.assertIn("正面", games.play({"game": "coin"}))
            self.assertIn("「面」", games.play({"game": "pick", "options": ["饭", "面"]}))

    def test_invalid_inputs_and_permissions(self):
        for args in ({"game": "dice", "sides": True}, {"game": "dice", "count": 11},
                     {"game": "pick", "options": ["面", " 面"]}, {"game": "rps"}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                PetGames().play(args)
        disabled = {"games": False, "performance": False, "focus_timer": False}
        names = {s.name for s in resolve_enabled_tools(disabled)}
        self.assertFalse(names & {"play_game", "pet_show", "focus_timer"})


if __name__ == "__main__":
    unittest.main()
