"""表演、计时与贴纸的离屏集成测试。"""

import json
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.pet_fixture import APP, PetWindowCase
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest

from src.domain.companion import STICKERS
from src.ui import companion as companion_module


class PetActivitiesTests(PetWindowCase):
    def test_chat_to_real_walk_turn_and_expression(self):
        self.controls.examples[0].click()
        self.assertIn("转身", self.bar.input.toPlainText())
        self.assertFalse(self.controls.examples[1].isEnabled())
        steps = ["go_center", "turn", "cheer", "sit"]
        self._send([("pet_show", {"mode": "perform", "steps": steps})])
        self.assertIn("开始表演", self.bar.transcript.text())
        self.show._advance()
        self.assertEqual(self.maid.current_action, "move")
        for _ in range(500):
            if self.maid._walk_goal_x is None:
                break
            self.maid._on_wander_tick()
        before = self.maid.is_flipped
        self.show._advance()
        self.assertNotEqual(before, self.maid.is_flipped)
        for action in ["cheer", "sit", "idle"]:
            self.show._advance()
            self.assertEqual(self.maid.current_action, action)
        self.assertFalse(self.show.active)
        self.assertTrue(self.maid.inactivity_timer.isActive())

    def test_follow_stops_on_click_and_timeout(self):
        with patch("src.ui.pet_activities.QCursor") as cursor:
            start = self.maid.body_center_global().x()
            cursor.pos.return_value = QPoint(start + 200, 10)
            self.show.command({"mode": "follow"})
            self.assertGreater(self.maid.body_center_global().x(), start)
            self.assertTrue(self.controls.stop_button.isVisible())
            QTest.mouseClick(self.maid, Qt.MouseButton.LeftButton)
            self.assertFalse(self.show.active)
            self.assertFalse(self.show.timer.isActive())
            self.maid.play_action("idle")
            self.show.command({"mode": "follow"})
            self.show.follow_until = time.monotonic() - 1
            self.show._advance()
            self.assertEqual(self.maid.current_action, "idle")
            self.assertFalse(self.show.active)

    def test_follow_rests_at_window_edge_until_pointer_reverses(self):
        with patch("src.ui.pet_activities.QCursor") as cursor:
            area = self.maid.screen().availableGeometry()
            cursor.pos.return_value = area.topLeft()
            self.show.command({"mode": "follow"})
            for _ in range(60):
                self.show._advance()
            self.assertEqual(self.maid.current_action, "idle")
            movie = self.maid.current_movie
            for _ in range(5):
                self.show._advance()
                self.assertIs(movie, self.maid.current_movie)
            cursor.pos.return_value = area.topRight()
            self.show._advance()
            self.assertEqual(self.maid.current_action, "move")

    def test_focus_and_game_from_same_request(self):
        self.bar.input.setPlainText("猜拳我出布，然后计时提醒我喝水")
        focus = self.manager.focus
        start = {"operation": "start", "seconds": 60, "label": "喝水"}
        self._send([("play_game", {"game": "rps", "hand": "布"}), ("focus_timer", start)])
        self.assertIn("你的战绩", self.bar.transcript.text())
        self.assertIn("喝水", self.controls.progress.text())
        with self.assertRaises(ValueError):
            focus.command(start)
        self.controls.pause_button.click()
        self.assertIn("已暂停", focus.status())
        self.bar.close()
        self.assertFalse(self.controls.clock.isActive())
        self.bar.open()
        self.controls.pause_button.click()
        self.assertTrue(focus.timer.isActive())
        focus.timer.start(10)
        QTest.qWait(80)
        self.assertFalse(focus.active)
        self.assertIn("时间到啦！喝水", self.bar.transcript.text())
        focus.command(start)
        self.controls.cancel_button.click()
        self.assertFalse(focus.active)

    def test_invalid_commands_preserve_active_show(self):
        self.show.command({"mode": "perform", "steps": ["smile"]})
        for args in ({"mode": "perform", "steps": ["turn"] * 9}, {"mode": "follow", "seconds": -1},
                     {"mode": "perform", "steps": ["die"]}):
            with self.assertRaises(ValueError):
                self.show.command(args)
        self.assertEqual(self.maid.current_action, "smile")
        self.controls.stop_button.click()
        self.assertEqual(self.maid.current_action, "idle")

    def test_show_and_timer_run_independently(self):
        self.show.command({"mode": "perform", "steps": ["turn", "smile"]})
        self.manager.focus.command({"operation": "start", "seconds": 60, "label": "起身休息" * 10})
        APP.processEvents()
        self.assertIn("表演", self.controls.progress.text())
        self.assertIn(":", self.controls.progress.text())
        self.controls.pause_button.click()
        self.assertTrue(self.show.active)
        self.controls.stop_button.click()
        self.assertTrue(self.manager.focus.active)
        self.manager.stop()
        self.assertFalse(self.manager.focus.active)
        self.assertFalse(self.controls.clock.isActive())

    def test_tool_receipt_survives_failure_of_final_reply(self):
        execute = self.client.complete_with_tools

        def timeout(*args, **kwargs):
            execute(*args, **kwargs)
            raise companion_module.LLMError("模拟超时")

        self.client.complete_with_tools = timeout
        self.bar.input.setPlainText("一分钟后提醒我休息")
        self._send([("focus_timer", {"operation": "start", "seconds": 60, "label": "休息"})])
        self.assertTrue(self.manager.focus.active)
        self.assertIn("✓ 休息", self.bar.transcript.text())
        self.assertIn("模拟超时", self.bar.transcript.text())

    def test_chat_only_gateway_hides_examples_but_preserves_local_controls(self):
        self.client.supports_tools = False
        self.bar._sync_state()
        self.assertFalse(self.controls.isVisible())
        self.assertIn("仅可聊天", self.bar.status_label.text())
        self.manager.focus.command({"operation": "start", "seconds": 60})
        self.assertTrue(self.controls.cancel_button.isVisible())
        self.controls.cancel_button.click()
        self.assertFalse(self.controls.isVisible())

    def test_stop_cannot_be_undone_by_final_reply(self):
        self.show.command({"mode": "perform", "steps": ["shout"]})
        self.bar.input.setPlainText("停止表演")
        self._send([("pet_show", {"mode": "stop"})])
        self.assertEqual(self.maid.current_action, "idle")
        self.assertFalse(self.show.active)

    def test_timed_show_finishes_without_manual_advance(self):
        self.show.command({"mode": "perform", "steps": ["turn"]})
        QTest.qWait(600)
        self.assertFalse(self.show.active)
        self.assertEqual(self.maid.current_action, "idle")

    def test_six_stickers_reach_bubble_and_chat_without_html_injection(self):
        for key, (number, description) in STICKERS.items():
            with self.subTest(sticker=key):
                self.client.final_reply = json.dumps({"say": "再来<img src='x'>", "action": "idle", "sticker": key})
                self.bar.input.setPlainText("发张表情")
                self._send([])
                bubble = self.maid.dialogue_system.current_bubble
                self.assertEqual(bubble.sticker.accessibleName(), description)
                self.assertFalse(bubble.sticker.pixmap().isNull())
                self.assertIn(f"vivi-{number}.png", self.bar.transcript.text())
                self.assertNotIn("<img src='x'>", self.bar.transcript.text())
                QTest.mouseClick(bubble, Qt.MouseButton.LeftButton)
                self.assertIn("&lt;img", bubble.label.text())
        self.bar._apply_theme()
        self.assertEqual(self.bar.transcript.text().count("<img "), 6)

    def test_missing_sticker_falls_back_to_text(self):
        with patch("src.ui.stickers.resource_path", return_value=Path("missing-vivi-sticker.png")):
            self.client.final_reply = '{"say":"再来","action":"smile","sticker":"laugh"}'
            self.bar.input.setPlainText("发张表情")
            self._send([])
            self.assertIsNone(self.maid.dialogue_system.current_bubble.sticker)
            self.assertIn("再来", self.bar.transcript.text())
            self.assertNotIn("<img ", self.bar.transcript.text())


if __name__ == "__main__":
    unittest.main()
