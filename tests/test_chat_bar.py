import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QObject, QPoint, QSettings, Qt, pyqtSignal
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from src.domain.companion import CompanionReply
from src.ui.chat_bar import MAX_INPUT_CHARS, POSITION_KEY, SHADOW_MARGIN, ChatBar
from src.ui.theme import chat_theme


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

    def setUp(self):
        # 位置和配色写进临时 ini，不碰本机真实设置。
        folder = tempfile.mkdtemp()
        self.settings = QSettings(os.path.join(folder, "t.ini"), QSettings.Format.IniFormat)
        patcher = patch.object(chat_theme, "_settings", lambda: self.settings)
        patcher.start()
        self.addCleanup(patcher.stop)
        chat_theme._current = None
        self.addCleanup(setattr, chat_theme, "_current", None)

    def make(self, anchor=None, **kwargs):
        companion = _FakeCompanion(**kwargs)
        bar = ChatBar(companion, anchor_widget=anchor, settings=self.settings)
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

    def test_long_urls_wrap_without_inserting_characters_in_copied_text(self):
        companion, bar = self.make()
        url = "https://example.com/" + "x" * 420 + "?cat=1&sort=2"
        companion.reply_presented.emit(CompanionReply(url, None), True)
        QTest.qWait(30)
        self.assertEqual(bar.transcript.horizontalScrollBar().maximum(), 0)
        self.assertGreater(bar.transcript.height(), 3 * bar.transcript.fontMetrics().height())
        bar.transcript.selectAll()
        self.assertIn(url, bar.transcript.textCursor().selectedText())
        for _ in range(3):
            companion.reply_presented.emit(CompanionReply(url, None), True)
        bar._reposition()
        QTest.qWait(35)
        self.assertGreater(bar.transcript.verticalScrollBar().maximum(), 0)
        self.assertEqual(bar.transcript.horizontalScrollBar().maximum(), 0)

    def test_theme_switch_does_not_move_the_readers_position(self):
        companion, bar = self.make()
        for _ in range(8):
            companion.reply_presented.emit(CompanionReply("比昨天还长的记录。" * 12, None), True)
        QTest.qWait(35)
        scroll = bar.transcript.verticalScrollBar()
        self.assertGreater(scroll.maximum(), 20)
        scroll.setValue(15)
        bar.theme_button.click()
        QTest.qWait(35)
        self.assertEqual(scroll.value(), 15)

    def test_placeholder_hidden_while_ime_composing(self):
        from PyQt6.QtGui import QInputMethodEvent

        _, bar = self.make()
        placeholder = bar.input.placeholderText()
        QApplication.sendEvent(bar.input, QInputMethodEvent("bian'shan'gu", []))
        self.assertEqual(bar.input.placeholderText(), "")
        commit = QInputMethodEvent("", [])
        commit.setCommitString("便山谷")
        QApplication.sendEvent(bar.input, commit)
        self.assertEqual(bar.input.toPlainText(), "便山谷")
        self.assertEqual(bar.input.placeholderText(), placeholder)
        # 组字后取消（清空拼音）也要恢复占位文字
        bar.input.clear()
        QApplication.sendEvent(bar.input, QInputMethodEvent("ni", []))
        QApplication.sendEvent(bar.input, QInputMethodEvent("", []))
        self.assertEqual(bar.input.placeholderText(), placeholder)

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

    def blank_spot(self, bar):
        # 卡片右下角提示文字下方的空白：不在任何子控件上
        return QPoint(SHADOW_MARGIN + 8, bar.height() - SHADOW_MARGIN - 4)

    def test_drag_blank_area_moves_and_is_remembered(self):
        _, bar = self.make()
        start = bar.pos()
        spot = self.blank_spot(bar)
        self.assertIs(bar.childAt(spot), None)
        QTest.mousePress(bar, Qt.MouseButton.LeftButton, pos=spot)
        QTest.mouseMove(bar, spot + QPoint(-120, -80))
        QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=spot + QPoint(-120, -80))
        moved = bar.pos()
        self.assertNotEqual(moved, start)
        self.assertIsNotNone(self.settings.value(POSITION_KEY))
        bar.close()
        _, again = self.make()  # 重新打开回到拖动后的位置
        self.assertEqual(again.pos(), moved)
        QTest.mouseDClick(again, Qt.MouseButton.LeftButton, pos=self.blank_spot(again))
        self.assertEqual(again.pos(), start)
        self.assertIsNone(self.settings.value(POSITION_KEY))

    def test_typing_area_does_not_start_drag(self):
        _, bar = self.make()
        start = bar.pos()
        QTest.mousePress(bar.input.viewport(), Qt.MouseButton.LeftButton)
        QTest.mouseMove(bar.input.viewport(), QPoint(60, 5))
        QTest.mouseRelease(bar.input.viewport(), Qt.MouseButton.LeftButton)
        self.assertEqual(bar.pos(), start)

    def test_theme_toggle_recolors_bar_and_current_bubble_and_persists(self):
        recolored = []

        class _Bubble:
            def apply_theme(self):
                recolored.append(chat_theme.current_theme_name())

        class _Anchor(QObject):
            def frameGeometry(self):
                return QApplication.primaryScreen().availableGeometry()

        anchor = _Anchor()
        anchor.dialogue_system = type("D", (), {"current_bubble": _Bubble()})()
        companion, bar = self.make(anchor=anchor)
        self.assertEqual(bar.colors.name, "dark")
        dark_text = bar.input.styleSheet()
        bar.theme_button.click()
        self.assertEqual(bar.colors.name, "light")
        self.assertNotEqual(bar.input.styleSheet(), dark_text)
        self.assertEqual(recolored, ["light"])
        self.assertEqual(self.settings.value(chat_theme.SETTINGS_KEY), "light")
        companion.reply_presented.emit(CompanionReply("浅色也好看吧", None), True)
        self.assertIn(chat_theme.THEMES["light"].text, bar.transcript.text())
        chat_theme._current = None  # 模拟重启：从设置里读回
        self.assertEqual(chat_theme.current_theme_name(), "light")

    def test_bubble_follows_theme(self):
        from PyQt6.QtWidgets import QWidget

        from src.ui.dialogue import SpeechBubble

        target = QWidget()
        target.resize(120, 120)
        target.show()
        self.addCleanup(target.deleteLater)
        bubble = SpeechBubble("提醒", target, 3000, muted=True)
        self.addCleanup(bubble.close)
        self.assertIn(chat_theme.THEMES["dark"].secondary, bubble.label.styleSheet())
        chat_theme.set_theme("light")
        bubble.apply_theme()
        self.assertIn(chat_theme.THEMES["light"].secondary, bubble.label.styleSheet())


if __name__ == "__main__":
    unittest.main()
