"""本机指令只覆盖桌宠玩法，错误和没开权限的指令不能进入聊天。"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tests.pet_fixture import APP, PetWindowCase
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest

from src.config.loader import load_ai_config
from src.domain.pet_commands import parse_command
from src.ui import companion as companion_module
from src.ui.companion import CompanionManager
from src.ui.chat_bar import ChatBar


class ParserTests(unittest.TestCase):
    def test_bounded_commands_and_fullwidth_input(self):
        for text, name, args in (
            ("／表演 走到中间，转身、欢呼，再坐下", "pet_show",
             {"mode": "perform", "steps": ["go_center", "turn", "cheer", "sit"]}),
            ("/跟随 ２０秒", "pet_show", {"mode": "follow", "seconds": 20}),
            ("/停止", "pet_show", {"mode": "stop"}),
            ("专注 25 分钟 站起来 喝水", "focus_timer",
             {"operation": "start", "seconds": 1500, "label": "站起来 喝水"}),
            ("计时 3秒 喝水", "focus_timer", {"operation": "start", "seconds": 3, "label": "喝水"}),
            ("/暂停", "focus_timer", {"operation": "pause"}),
            ("/继续", "focus_timer", {"operation": "resume"}),
            ("/取消计时", "focus_timer", {"operation": "cancel"}),
            ("/骰子 ２Ｄ６", "play_game", {"game": "dice", "count": 2, "sides": 6}),
            ("/抽签 拉面，盖饭、烤肉", "play_game", {"game": "pick", "options": ["拉面", "盖饭", "烤肉"]}),
            ("硬币", "play_game", {"game": "coin"}),
            ("猜拳 布", "play_game", {"game": "rps", "hand": "布"}),
            ("/猜数字", "play_game", {"game": "guess", "operation": "start"}),
            ("/猜 ３４", "play_game", {"game": "guess", "operation": "guess", "number": 34}),
            ("认输", "play_game", {"game": "guess", "operation": "give_up"}),
            ("战绩", "play_game", {"game": "score"}),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_command(text), (name, args))

    def test_refuse_unsupported_commands_and_partial_matches(self):
        for text in ("/", "/打开软件 记事本", "/删除待办", "/跟随 3小时", "/表演 转身 吹口哨",
                     "/表演 转身、欢呼\n取消计时", "暂停 一下", "计时 -4秒", "/专注 20.5秒",
                     "/计时 2hours", "猜 五十", "骰子 2d6+1", "抽签 " + "a" * 500):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_command(text)


class LocalCommandTests(PetWindowCase):
    def test_chat_button_identifies_exact_destination_before_submit(self):
        self.bar.input.setPlainText("/抽签 甲、乙")
        self.assertIn("本机", self.bar.send_button.accessibleName())
        self.assertIn("本机", self.bar.hint.text())
        self.bar.input.setPlainText("晚饭吃什么？")
        self.assertEqual(self.bar.send_button.accessibleName(), "发送")
        self.bar.game_button.click()
        self.bar.games.start_button.click()
        self.bar.input.setPlainText("45")
        self.assertIn("本机", self.bar.send_button.accessibleName())
        self.bar.games.rps_tab.click()
        self.assertEqual(self.bar.send_button.accessibleName(), "发送")
        self.bar.games.guess_tab.click()
        self.assertIn("本机", self.bar.send_button.accessibleName())
        self.bar.game_button.click()
        self.assertEqual(self.bar.send_button.accessibleName(), "发送")

    def test_routed_commands_never_truncate_long_input_to_a_valid_command(self):
        with patch.object(self.manager, "ask") as ask:
            self.bar.command_button.click()
            panel = self.bar.commands
            panel.editor.setText("计时 1秒" + " " * 505 + "保留")
            panel.run_button.click()
            self.assertFalse(self.manager.focus.active)
            self.assertTrue(panel.editor.text().endswith("保留"))
            self.assertIn("500", panel.hint.text())
            ask.assert_not_called()

    def test_yaml_shortcuts_reach_real_controls_and_only_fill_the_draft(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "private.yaml"
            path.write_text(
                "ai:\n  enabled: false\n  tools:\n    games: false\n  shortcuts:\n"
                "    课间休息: 计时 5分钟 站起来\n    开场: /表演 转身 欢呼\n"
                "    选午饭: 抽签 面，饺子\n    乱写: 打开应用 记事本\n"
                "    嵌套:\n      意外: 文本\n", encoding="utf-8")
            config = load_ai_config(path)
        manager = CompanionManager(self.maid, config=config)
        bar = ChatBar(manager, self.maid)
        self.addCleanup(bar.deleteLater)
        bar.open()
        try:
            bar.command_button.click()
            panel = bar.commands
            self.assertTrue(panel.favorites.isVisible())
            actions = panel.favorites.menu().actions()
            self.assertEqual([action.text() for action in actions], ["课间休息", "开场"])
            actions[0].trigger()
            self.assertEqual(panel.editor.text(), "计时 5分钟 站起来")
            self.assertFalse(manager.focus.active)
            panel.run_button.click()
            self.assertTrue(manager.focus.active)
            self.assertEqual(manager.focus.label, "站起来")
            actions[1].trigger()
            self.assertFalse(manager.pet_show.active)
            panel.run_button.click()
            self.assertEqual(manager.pet_show.steps, ["turn", "cheer"])
            self.assertNotIn("课间休息", manager.system_prompt)
        finally:
            bar.close()
            manager.stop()

    def test_sample_fill_can_be_undone_and_preserves_original_characters(self):
        self.bar.command_button.click()
        panel = self.bar.commands
        panel.editor.setText("专注 3分 交Ａ组①号报告")
        panel.examples["表演"].click()
        self.assertIn("表演", panel.editor.text())
        panel.editor.undo()
        self.assertEqual(panel.editor.text(), "专注 3分 交Ａ组①号报告")
        panel.run_button.click()
        self.assertEqual(self.manager.focus.label, "交Ａ组①号报告")

    def test_invalid_local_payload_will_not_hide_or_clear_the_draft(self):
        self.bar.command_button.click()
        panel = self.bar.commands
        panel.editor.setText("猜 23")
        panel.run_button.click()
        self.assertTrue(panel.isVisible())
        self.assertIn("请先开始", panel.hint.text())
        self.assertEqual(panel.editor.text(), "猜 23")
        self.assertFalse(self.manager.games.round.active)

    def test_offline_panel_examples_wait_and_do_not_overwrite_drafts(self):
        self.bar.input.setPlainText("等联网再发")
        self.manager._client = None
        self.manager.connection_changed.emit()
        self.bar.command_button.click()
        panel = self.bar.commands
        self.assertTrue(panel.isVisible())
        panel.examples["专注"].click()
        self.assertIn("25", panel.editor.text())
        self.assertFalse(self.manager.focus.active)
        panel.editor.setText("专注 ２分钟 读论文")
        QTest.keyClick(panel.editor, Qt.Key.Key_Return)
        self.assertTrue(self.manager.focus.active)
        self.assertTrue(self.controls.pause_button.isVisible())
        self.assertIn("读论文", self.bar.transcript.text())
        self.assertEqual(panel.editor.text(), "")
        self.assertEqual(self.bar.input.toPlainText(), "等联网再发")
        self.assertEqual(len(self.manager.memory), 0)
        panel.editor.setText("暂停")
        panel.run_button.click()
        self.assertGreater(self.manager.focus.paused_ms, 0)
        panel.editor.setText("继续")
        panel.run_button.click()
        self.assertTrue(self.manager.focus.timer.isActive())
        panel.editor.setText("取消计时")
        panel.run_button.click()
        self.assertFalse(self.manager.focus.active)

    def test_slash_runs_locally_and_mistakes_never_leak_to_model(self):
        with patch.object(self.manager, "ask") as ask:
            self.bar.input.setPlainText("/表演 转身 微笑 欢呼")
            self.bar.submit()
            self.assertTrue(self.show.active)
            self.assertEqual(self.show.steps, ["turn", "smile", "cheer"])
            self.assertEqual(self.bar.input.toPlainText(), "")
            self.bar.input.setPlainText("／停止")
            self.bar.submit()
            self.assertFalse(self.show.active)
            for text in ("/错别字 私人内容", "/打开软件 记事本", "/跟随 999秒", "/骰子 99d6"):
                self.bar.input.setPlainText(text)
                self.bar.submit()
                self.assertEqual(self.bar.input.toPlainText(), text)
                self.assertFalse(self.show.active)
                self.assertNotIn("私人内容", self.bar.transcript.text())
            ask.assert_not_called()
            self.bar.input.setPlainText("今天要学 A/B 测试")
            self.bar.submit()
            ask.assert_called_once_with("今天要学 A/B 测试")

    def test_local_games_timer_and_live_follow_share_controls(self):
        with patch("src.domain.pet_games.random.randint", return_value=73):
            self.manager.run_local_command("猜数字")
        self.manager.run_local_command("猜 50")
        self.assertIn("51～100", self.bar.games.status.text())
        self.manager.run_local_command("猜拳 石头")
        self.assertTrue(self.bar.games.rps_tab.isChecked())
        self.manager.run_local_command("战绩")
        self.assertIn("你的战绩", self.bar.transcript.text())
        self.manager.run_local_command("计时 60秒 休息")
        self.manager.run_local_command("跟随 20秒")
        self.assertTrue(self.show.follow_until)
        self.manager.run_local_command("停止")
        self.assertFalse(self.show.active)
        self.assertTrue(self.manager.focus.active)
        with self.assertRaises(ValueError):
            self.manager.run_local_command("专注 25")
        self.assertEqual(self.manager.focus.label, "休息")

    def test_invalid_command_keeps_editor_and_suggests_fix(self):
        APP.processEvents()
        QTest.keyClick(self.bar.input, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
        APP.processEvents()
        panel = self.bar.commands
        self.assertTrue(panel.isVisible())
        panel.editor.setText("表演 转身 跳绳")
        panel.run_button.click()
        self.assertFalse(self.show.active)
        self.assertIn("动作", panel.hint.text())
        self.assertEqual(panel.editor.text(), "表演 转身 跳绳")
        self.bar.game_button.click()
        self.assertFalse(panel.isVisible())
        self.bar.command_button.click()
        self.assertFalse(self.bar.games.isVisible())
        self.assertEqual(panel.editor.text(), "表演 转身 跳绳")

    def test_timer_and_pick_text_stay_local_even_during_later_status_calls(self):
        self.manager.run_local_command("计时 30分 本地私人提醒")
        self.manager.run_local_command("抽签 私人选项甲，私人选项乙")
        self.assertIn("本地私人提醒", self.manager.focus.status())
        self.assertIn("私人选项", self.bar.transcript.text())
        self.client.supports_tools = False
        self.bar.input.setPlainText("还有多久")
        self._send([])
        sent = str(self.client.complete_calls)
        self.assertNotIn("本地私人提醒", sent)
        self.assertNotIn("私人选项", sent)
        self.assertIn("剩余", sent)
        for operation in ("status", "pause", "resume", "start", "cancel"):
            result = self.manager.tool_runtime.execute("focus_timer", {"operation": operation})
            self.assertNotIn("本地私人提醒", str(result))

    def test_disabled_command_groups_hidden_and_denied(self):
        tools = {"performance": False, "games": False, "focus_timer": True}
        config = dict(companion_module.DEFAULT_AI_CONFIG, enabled=False, tools=tools)
        manager = CompanionManager(self.maid, config=config)
        bar = ChatBar(manager, self.maid)
        self.addCleanup(bar.deleteLater)
        bar.open()
        self.addCleanup(bar.close)
        bar.command_button.click()
        self.assertIn("专注", bar.commands.examples)
        self.assertNotIn("表演", bar.commands.examples)
        self.assertNotIn("骰子", bar.commands.examples)
        for text in ("表演 转身", "跟随 10", "猜数字", "骰子", "打开应用 记事本"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                manager.run_local_command(text)
        self.assertFalse(manager.pet_show.active)
        self.assertIsNone(manager.games)
        manager.run_local_command("专注 1")
        self.assertTrue(manager.focus.active)
        manager.stop()


if __name__ == "__main__":
    unittest.main()
