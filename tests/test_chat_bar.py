import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from src.domain.companion import CompanionReply
from src.ui.chat_bar import MAX_INPUT_CHARS, ChatBar


class _FakeCompanion(QObject):
    reply_presented = pyqtSignal(object, bool)
    request_failed = pyqtSignal(str)
    busy_changed = pyqtSignal(bool)

    def __init__(self, available=True):
        super().__init__()
        self.available = available
        self.is_busy = False
        self.status = "已连接 deepseek-chat" if available else "未设置密钥"
        self.config = {"model": "deepseek-chat"}
        self.asked = []
        self.chat_mode_calls = []

    def ask(self, text):
        self.asked.append(text)
        self.is_busy = True
        self.busy_changed.emit(True)
        return True

    def set_chat_mode(self, enabled):
        self.chat_mode_calls.append(enabled)


class ChatBarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def make(self, **kwargs):
        companion = _FakeCompanion(**kwargs)
        bar = ChatBar(companion)
        self.addCleanup(bar.deleteLater)
        bar.open()
        return companion, bar

    def test_enter_sends_and_shift_enter_adds_line(self):
        companion, bar = self.make()
        self.assertEqual(companion.chat_mode_calls, [True])
        # QTest 模拟不了中文按键（PyQt6 下会直接崩溃），按键部分用英文。
        QTest.keyClicks(bar.input, "hi")
        QTest.keyClick(bar.input, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        QTest.keyClicks(bar.input, "there")
        self.assertEqual(bar.input.toPlainText(), "hi\nthere")
        QTest.keyClick(bar.input, Qt.Key.Key_Return)
        self.assertEqual(companion.asked, ["hi\nthere"])
        self.assertEqual(bar.input.toPlainText(), "")
        self.assertIn("思考", bar.status_label.text())
        self.assertFalse(bar.send_button.isEnabled())

    def test_busy_blocks_second_message_until_reply(self):
        companion, bar = self.make()
        bar.input.setPlainText("第一句")
        bar.submit()
        bar.input.setPlainText("第二句")
        bar.submit()
        self.assertEqual(companion.asked, ["第一句"])
        companion.is_busy = False
        companion.busy_changed.emit(False)
        companion.reply_presented.emit(CompanionReply("哼，本小姐在。", "talk"), True)
        self.assertTrue(bar.send_button.isEnabled())
        self.assertIn("本小姐在", bar.transcript.text())
        self.assertIn("第一句", bar.transcript.text())

    def test_autonomous_and_failed_replies_in_transcript(self):
        companion, bar = self.make()
        companion.reply_presented.emit(CompanionReply("自言自语", None), False)
        self.assertNotIn("自言自语", bar.transcript.text())
        companion.request_failed.emit("连不上模型服务")
        self.assertIn("连不上模型服务", bar.transcript.text())

    def test_escape_closes_and_leaves_chat_mode(self):
        companion, bar = self.make()
        QTest.keyClick(bar.input, Qt.Key.Key_Escape)
        self.assertFalse(bar.isVisible())
        self.assertEqual(companion.chat_mode_calls, [True, False])

    def test_unavailable_companion_explains_where_to_fix(self):
        companion, bar = self.make(available=False)
        self.assertIn("AI 设置", bar.status_label.text())
        bar.input.setPlainText("你好")
        bar.submit()
        self.assertEqual(companion.asked, [])

    def test_input_is_capped(self):
        _, bar = self.make()
        bar.input.setPlainText("啊" * MAX_INPUT_CHARS)
        bar.input.moveCursor(bar.input.textCursor().MoveOperation.End)
        QTest.keyClicks(bar.input, "x")
        self.assertEqual(len(bar.input.toPlainText()), MAX_INPUT_CHARS)

    def test_bar_is_centered_horizontally(self):
        _, bar = self.make()
        area = bar.screen().availableGeometry()
        self.assertLessEqual(abs(bar.geometry().center().x() - area.center().x()), 2)


if __name__ == "__main__":
    unittest.main()
