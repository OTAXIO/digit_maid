"""桌宠离屏测试共用窗口和可控的模型回执，禁用外部同步。"""

import os
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from src.ui import companion as companion_module
from src.ui.chat_bar import ChatBar
from src.ui.maid_window import MaidWindow

APP = QApplication.instance() or QApplication([])


class ScriptedClient:
    """模拟支持 complete_with_tools 的 LLM 客户端，用于测试主线程桥接与交互。"""

    def __init__(self, tool_calls, final_reply):
        self.tool_calls = list(tool_calls)
        self.final_reply = final_reply
        self.complete_calls = []
        self.tool_results = []

    def complete(self, system, messages, *, cancelled=None):
        self.complete_calls.append((system, messages))
        return self.final_reply

    def complete_with_tools(
        self,
        system,
        messages,
        *,
        tools,
        execute_tool,
        max_rounds=5,
        on_tool_start=None,
        on_tool_done=None,
        cancelled=None,
    ):
        events = []
        for name, args in self.tool_calls:
            if on_tool_start:
                on_tool_start(name, args)
            ok, summary, content = execute_tool(name, args)
            self.tool_results.append((name, ok, summary, content))
            events.append({"tool": name, "ok": ok, "summary": summary})
            if on_tool_done:
                on_tool_done(name, ok, summary)
        return self.final_reply, events


class PetWindowCase(unittest.TestCase):
    def setUp(self):
        config = dict(companion_module.DEFAULT_AI_CONFIG, enabled=False, share_todos=False)
        with patch("src.ui.maid_window.NotionSyncManager"), patch("src.ui.todo_reminder.QTimer.singleShot"), \
                patch("src.ui.companion.load_ai_config", return_value=config):
            self.maid = MaidWindow()
        self.maid.user_scale = 1.0
        self.maid._apply_clip_geometry()
        self.maid._place_on_ground_initially()
        self.maid.play_action("idle")
        self.maid.show()
        self.manager = self.maid.companion
        self.client = ScriptedClient([], '{"say":"好！","action":"sleep"}')
        self.manager._client = self.client
        self.show = self.manager.pet_show
        self.bar = ChatBar(self.manager, self.maid)
        self.bar.open()
        self.controls = self.bar.activities

    def tearDown(self):
        self.manager.stop()
        self.bar.close()
        self.bar.deleteLater()
        self.maid.shutdown_controller.finished = True
        self.maid.todo_reminder_manager.stop()
        self.maid.dialogue_system.hide_dialogue()
        self.maid.close()
        self.maid.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def _send(self, calls):
        self.client.tool_calls = calls
        self.client.tool_results.clear()
        self.bar.submit()
        self._wait_for(lambda: not self.manager.is_busy)
        self.assertEqual(len(self.client.tool_results), len(calls))
        self.assertTrue(all(result[1] for result in self.client.tool_results), self.client.tool_results)

    def _wait_for(self, predicate):
        deadline = time.monotonic() + 3
        while not predicate() and time.monotonic() < deadline:
            QTest.qWait(10)
        APP.processEvents()
        self.assertTrue(predicate())
