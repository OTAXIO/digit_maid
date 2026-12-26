"""从对话窗口验证本机与模型共享的游戏进度。"""

import unittest
from unittest.mock import patch

from tests.pet_fixture import APP, PetWindowCase
from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtTest import QTest

from src.ui import companion as companion_module
from src.ui.chat_bar import ChatBar
from src.ui.companion import CompanionManager


class ChatGamesTests(PetWindowCase):
    def test_local_game_works_offline_without_consuming_chat_draft(self):
        self.manager._client = None
        self.bar._sync_state()
        self.assertTrue(hasattr(self.bar, "game_button"))
        self.assertTrue(self.bar.game_button.isVisible())
        self.bar.input.setPlainText("保留我的草稿")
        self.bar.game_button.click()
        panel = self.bar.games
        with patch("src.domain.pet_games.random.randint", return_value=73):
            panel.start_button.click()
        self.assertTrue(panel.number.isVisible())
        panel.number.setText("50")
        QTest.keyClick(panel.number, Qt.Key.Key_Return)
        self.assertIn("51～100", panel.status.text())
        self.assertIn("6 次", panel.status.text())
        self.assertIn("小了", self.bar.transcript.text())
        self.assertEqual(self.bar.input.toPlainText(), "保留我的草稿")
        self.bar.close()
        self.bar.open()
        panel.number.setText("73")
        panel.guess_button.click()
        self.assertIn("猜中", self.bar.transcript.text())
        self.assertIn("2 次", panel.status.text())
        self.assertIsNotNone(self.maid.dialogue_system.current_bubble.sticker)
        self.assertTrue(panel.start_button.isVisible())
        self.assertFalse(self.manager.is_busy)
        self.assertEqual(len(self.manager.memory), 0)

    def test_online_start_local_guess_then_ask_without_revealing_number(self):
        self.bar.input.setPlainText("来猜数字")
        with patch("src.domain.pet_games.random.randint", return_value=73):
            self._send([("play_game", {"game": "guess", "operation": "start"})])
        self.assertTrue(hasattr(self.bar, "games"))
        self.assertTrue(self.bar.games.isVisible())
        self.bar.input.setPlainText("５０")
        self.bar.submit()
        self.assertFalse(self.manager.is_busy)
        self.assertIn("51～100", self.bar.games.status.text())
        self.assertIn("6 次", self.bar.games.status.text())
        self.assertNotIn("73", self.bar.transcript.text())
        self.bar.input.setPlainText("还剩几次机会？")
        self.client.supports_tools = False
        self.client.tool_results.clear()
        self._send([])
        content = self.client.complete_calls[-1][1][-1]["content"]
        self.assertIn("51～100", content)
        self.assertNotIn("73", content)
        self.bar.games.give_up_button.click()
        self.assertIn("73", self.bar.transcript.text())
        self.assertFalse(self.manager.games.round.active)

    def test_local_hand_uses_same_score_as_ai_and_respects_sticker_permission(self):
        self.manager.stickers = False
        self.bar.input.setPlainText("猜拳，我出石头")
        with patch("src.domain.pet_games.random.choice", return_value="剪刀"):
            self._send([("play_game", {"game": "rps", "hand": "石头"})])
        self.assertTrue(hasattr(self.bar, "games"))
        panel = self.bar.games
        self.assertTrue(panel.isVisible())
        self.assertIn("1 胜 0 负", panel.status.text())
        with patch("src.domain.pet_games.random.choice", return_value="布"):
            panel.hand_buttons["石头"].click()
        self.assertIn("1 胜 1 负", panel.status.text())
        self.assertIn("维维美赢了", self.bar.transcript.text())
        self.assertIsNone(self.maid.dialogue_system.current_bubble.sticker)
        self.assertFalse(panel.face.isVisible())

    def test_game_panel_can_coexist_with_focus_and_does_not_interrupt_a_show(self):
        self.manager.focus.command({"operation": "start", "seconds": 60})
        self.show.command({"mode": "perform", "steps": ["cheer", "turn"]})
        self.assertTrue(hasattr(self.bar, "game_button"))
        self.bar.game_button.click()
        self.bar.games.start_button.click()
        self.assertTrue(self.show.active)
        self.assertEqual(self.maid.current_action, "cheer")
        self.assertTrue(self.controls.pause_button.isVisible())
        self.controls.pause_button.click()
        self.assertFalse(self.manager.focus.timer.isActive())
        self.bar.game_button.click()
        self.assertFalse(self.bar.games.isVisible())
        self.assertTrue(self.manager.games.round.active)

    def test_disabled_games_have_no_panel_or_local_or_remote_execution(self):
        config = dict(companion_module.DEFAULT_AI_CONFIG, enabled=False, tools={"games": False})
        manager = CompanionManager(self.maid, config=config)
        bar = ChatBar(manager, self.maid)
        self.addCleanup(bar.deleteLater)
        self.assertIsNone(getattr(bar, "games", None))
        self.assertTrue(hasattr(manager, "play_local_game"))
        self.assertFalse(manager.play_local_game({"game": "guess", "operation": "start"}))
        ok, _, _ = manager.tool_runtime.execute("play_game", {"game": "guess", "operation": "start"})
        self.assertFalse(ok)

    def test_open_chat_without_key_does_not_force_dialog_before_local_play(self):
        self.manager._client = None
        self.manager.config["enabled"] = True
        actions = self.maid.maid_actions
        actions.chat_bar = self.bar
        with patch.object(actions, "configure_ai_key") as setup:
            actions.open_ai_chat()
            self.assertTrue(self.bar.game_button.isVisible())
            setup.assert_not_called()
            self.bar.setup_button.click()
            setup.assert_called_once()

    def test_no_key_game_view_uses_space_for_game_instead_of_locked_editor(self):
        self.manager._client = None
        self.manager.config["enabled"] = True
        self.bar._sync_state()
        self.bar.game_button.click()
        APP.processEvents()
        self.assertTrue(self.bar.games.isVisible())
        self.assertFalse(self.bar.field.isVisible())
        self.assertTrue(self.bar.setup_button.isVisible())
        self.manager._client = self.client
        self.manager.connection_changed.emit()
        self.assertTrue(self.bar.field.isVisible())
        self.assertFalse(self.bar.setup_button.isVisible())

    def test_escape_works_in_number_input_and_keeps_round(self):
        self.bar.game_button.click()
        self.bar.games.start_button.click()
        QTest.keyClick(self.bar.games.number, Qt.Key.Key_Escape)
        self.assertFalse(self.bar.isVisible())
        self.assertTrue(self.manager.games.round.active)
        self.bar.open()
        self.assertTrue(self.bar.games.number.isVisible())

    def test_range_bar_previews_and_clamps_without_spending_a_guess(self):
        self.bar.game_button.click()
        panel = self.bar.games
        with patch("src.domain.pet_games.random.randint", return_value=73):
            panel.start_button.click()
        panel.number.setText("５０")
        QTest.keyClick(panel.number, Qt.Key.Key_Return)
        self.assertIn("51～100", panel.status.text())
        track = panel.track
        self.assertTrue(track.isVisible())
        for x, value in [(1, 51), (track.width() - 1, 100)]:
            QTest.mouseClick(track, Qt.MouseButton.LeftButton, pos=QPoint(x, track.height() // 2))
            self.assertEqual(panel.number.text(), str(value))
        self.assertEqual(self.manager.games.round.remaining, 6)
        panel.number.setText("999")
        QTest.keyClick(panel.number, Qt.Key.Key_Return)
        self.assertIn("不扣次数", self.bar.transcript.text())
        self.assertEqual(self.manager.games.round.remaining, 6)
        panel.submit_number(72)
        panel.submit_number(74)
        self.assertIn("73～73", panel.status.text())
        QTest.mouseClick(track, Qt.MouseButton.LeftButton)
        self.assertEqual(panel.number.text(), "73")
        QTest.keyClick(panel.number, Qt.Key.Key_Return)
        self.assertIn("猜中", self.bar.transcript.text())
        self.assertFalse(track.isVisible())

    def test_four_digit_paste_cannot_be_silently_played_as_three_digits(self):
        self.bar.game_button.click()
        panel = self.bar.games
        with patch("src.domain.pet_games.random.randint", return_value=100):
            panel.start_button.click()
        panel.number.insert("1000")
        QTest.keyClick(panel.number, Qt.Key.Key_Return)
        self.assertEqual(self.manager.games.round.remaining, 7)
        self.assertTrue(self.manager.games.round.active)

    def test_two_panels_and_long_history_fit_short_screens_and_show_latest_message(self):
        area = QRect(0, 0, 600, 500)
        with patch.object(self.bar, "_screen_area", return_value=area):
            self.bar.game_button.click()
            self.bar.games.rps_tab.click()
            self.manager.focus.command({"operation": "start", "seconds": 120})
            for _ in range(8):
                self.bar.games.hand_buttons["石头"].click()
                APP.processEvents()
            self.bar._append("tool", "最后一条\n" * 6)
            QTest.qWait(24)
            scroll = self.bar.transcript.verticalScrollBar()
            self.assertGreater(scroll.maximum(), 0)
            self.assertEqual(scroll.value(), scroll.maximum())
            self.assertLessEqual(self.bar.height() - 44, area.height())
            self.assertTrue(self.bar.games.isVisible())
            self.assertTrue(self.controls.cancel_button.isVisible())
            self.bar.input.setPlainText("第一行\n第二行\n第三行\n第四行\n第五行")
            QTest.qWait(35)
            self.assertLessEqual(self.bar.height() - 44, area.height())
            self.assertEqual(scroll.value(), scroll.maximum())
            scroll.setValue(5)
            self.bar.game_button.click()
            QTest.qWait(35)
            self.assertEqual(scroll.value(), 5)
            self.bar.game_button.click()
            QTest.qWait(35)
            self.assertEqual(scroll.value(), 5)

    def test_model_start_does_not_steal_focus_from_new_chat_draft(self):
        self.bar.input.setPlainText("猜数字")
        self.client.tool_calls = [("play_game", {"game": "guess", "operation": "start"})]
        self.bar.submit()
        self.bar.input.setPlainText("写下一句")
        self._wait_for(lambda: not self.manager.is_busy)
        self.assertTrue(self.bar.games.isVisible())
        self.assertEqual(self.bar.input.toPlainText(), "写下一句")
        self.assertIs(self.bar.focusWidget(), self.bar.input)

    def test_unrelated_dice_do_not_reopen_collapsed_guess_game(self):
        self.bar.game_button.click()
        self.bar.games.start_button.click()
        self.bar.game_button.click()
        self.bar.input.setPlainText("掷一枚骰子")
        self._send([("play_game", {"game": "dice"})])
        self.assertFalse(self.bar.games.isVisible())
        self.assertTrue(self.manager.games.round.active)

    def test_agent_cannot_consume_multiple_attempts_in_one_reply(self):
        self.bar.game_button.click()
        with patch("src.domain.pet_games.random.randint", return_value=73):
            self.bar.games.start_button.click()
        self.client.tool_calls = [
            ("play_game", {"game": "guess", "operation": "guess", "number": n}) for n in (15, 20, 73)]
        self.bar.input.setPlainText("我猜十五，你觉得呢")
        self.bar.submit()
        self._wait_for(lambda: not self.manager.is_busy)
        self.assertEqual(self.manager.games.round.remaining, 6)
        self.assertTrue(self.manager.games.round.active)
        self.assertEqual([r[1] for r in self.client.tool_results], [True, False, False])


if __name__ == "__main__":
    unittest.main()
