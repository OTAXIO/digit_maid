"""一轮回复的停止、交接与回执。"""

import threading
import unittest
from unittest.mock import patch

from tests.pet_fixture import PetWindowCase, ScriptedClient
from PyQt6.QtTest import QTest

from src.ui import companion as companion_module


class CompanionRequestTests(PetWindowCase):
    def _block_reply(self, *, before_tool=False):
        """让请求停在工具调用前或调用后，复现用户趁此时打断的情形。"""
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        original = self.client.complete_with_tools

        def request(*args, **kwargs):
            try:
                if not before_tool:
                    original(*args, **kwargs)
                entered.set()
                release.wait(4)
                if before_tool:
                    original(*args, **kwargs)
                return '{"say":"旧的回复","action":"sleep"}', []
            finally:
                finished.set()

        self.addCleanup(release.set)
        self.client.complete_with_tools = request
        self.client.tool_calls = [("focus_timer", {"operation": "start", "seconds": 120, "label": "喝水"})]
        self.bar.input.setPlainText("两分钟后提醒我喝水")
        self.bar.submit()
        self._wait_for(entered.is_set)
        return release, finished

    def test_cancel_prevents_late_tools_without_losing_draft_or_next_reply(self):
        release, finished = self._block_reply(before_tool=True)
        self.bar.input.setPlainText("新的问题")
        self.assertTrue(self.bar.send_button.isEnabled())
        self.bar.send_button.click()
        self.assertFalse(self.manager.is_busy)
        self.assertEqual(self.bar.input.toPlainText(), "新的问题")
        self.assertEqual(self.maid.current_action, "idle")
        self.manager._client = ScriptedClient([], '{"say":"新的回复","action":"smile"}')
        self.bar.submit()
        self._wait_for(lambda: not self.manager.is_busy)
        release.set()
        self._wait_for(finished.is_set)
        self.assertFalse(self.manager.focus.active)
        self.assertIn("新的回复", self.bar.transcript.text())
        self.assertNotIn("旧的回复", self.bar.transcript.text())
        self.assertEqual(len(self.manager.memory), 1)

    def test_cancel_preserves_finished_tool_and_shows_one_receipt(self):
        release, finished = self._block_reply()
        self.assertTrue(self.manager.focus.active)
        self.bar.send_button.click()
        self.assertFalse(self.manager.is_busy)
        release.set()
        self._wait_for(finished.is_set)
        self.assertEqual(self.bar.transcript.text().count("✓ 喝水"), 1)
        self.assertTrue(self.manager.focus.active)
        self.assertNotIn("旧的回复", self.bar.transcript.text())
        self.assertIn("喝水", self.manager.memory.messages_with("继续")[-2]["content"])

    def test_clearing_key_discards_pending_tools_and_replies(self):
        release, finished = self._block_reply(before_tool=True)
        with patch.object(companion_module, "delete_secret"):
            self.manager.clear_api_key()
        release.set()
        self._wait_for(finished.is_set)
        self.assertFalse(self.manager.focus.active)
        self.assertFalse(self.manager.is_busy)
        self.assertTrue(self.bar.input.isReadOnly())
        self.assertNotIn("旧的回复", self.bar.transcript.text())
        self.assertEqual(len(self.manager.memory), 0)

    def test_opening_chat_preempts_background_reply(self):
        self.bar.close()
        self.assertTrue(self.manager.speak_proactively())
        self.bar.open()
        self.assertFalse(self.manager.is_busy)
        QTest.qWait(30)
        self.assertEqual(self.maid.current_action, "idle")
        self.assertEqual(len(self.manager.memory), 0)


if __name__ == "__main__":
    unittest.main()
