"""对话框的玩法入口和本机控制。示例只填入草稿，发送仍由用户决定。"""

import html

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QWidget


EXAMPLES = (
    ("pet_show", "小剧场", "走到屏幕中间，转身、欢呼，再坐下。"),
    ("pet_show", "追鼠标", "跟着我的鼠标走 20 秒。"),
    ("play_game", "猜拳", "陪我猜拳，我出石头！"),
    ("play_game", "掷骰子", "帮我掷两枚六面骰，点数加起来是多少？"),
    ("focus_timer", "专注 25 分", "开始 25 分钟专注计时，到点提醒我起来走走。"),
)


class ProgressLabel(QLabel):
    """活动切换会改变按钮所占宽度，布局完成后再按实际宽度省略中间文字。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.full_text = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setTextFormat(Qt.TextFormat.PlainText)

    def display(self, text):
        self.full_text = text
        self.setToolTip(html.escape(text))
        self.setText(self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideMiddle, self.width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.display(self.full_text)


class ChatActivities(QWidget):
    def __init__(self, companion, editor, parent):
        super().__init__(parent)
        self.companion = companion
        self.editor = editor
        self.show_ctl = companion.pet_show
        self.focus = companion.focus
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(6)
        self.examples = []
        self.show_examples = True
        enabled = {spec.name for spec in companion.tool_runtime.enabled_specs}
        for tool, title, text in EXAMPLES:
            if tool in enabled:
                button = self._button(title, lambda _, prompt=text: self._fill(prompt))
                button.setToolTip(text)
                self.examples.append(button)
        self.progress = ProgressLabel(self)
        self.row.addWidget(self.progress, 1)
        self.stop_button = self._button("停止", self.show_ctl.stop)
        self.pause_button = self._button("暂停", self._toggle_pause)
        self.cancel_button = self._button("取消计时", self.focus.stop)
        self.clock = QTimer(self)
        self.clock.setInterval(1000)
        self.clock.timeout.connect(self._update_progress)
        self.show_ctl.changed.connect(self.refresh)
        self.focus.changed.connect(self.refresh)
        self.refresh()

    def _button(self, title, callback):
        button = QPushButton(title, self)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(callback)
        self.row.addWidget(button)
        return button

    def apply_theme(self, c):
        self.setStyleSheet(
            f"QLabel {{ color: {c.secondary}; font-size: 12px; }}"
            f"QPushButton {{ color: {c.secondary}; background: {c.field_bg}; font-size: 12px;"
            f" border: 1px solid {c.field_border}; border-radius: 11px; padding: 3px 9px; }}"
            f"QPushButton:hover {{ background: {c.hover_bg}; color: {c.text}; }}"
            f"QPushButton:disabled {{ color: {c.faint}; }}"
        )

    def _fill(self, text):
        if not self.editor.toPlainText():
            self.editor.insertPlainText(text)
            self.editor.setFocus()

    def _toggle_pause(self):
        self.focus.command({"operation": "resume" if self.focus.paused_ms else "pause"}, local=True)

    def refresh(self):
        playing, timing = self.show_ctl.active, self.focus.active
        can_start = self.show_examples and self.examples and self.companion.available and self.companion.supports_tools
        self.setVisible(playing or timing or bool(can_start))
        for button in self.examples:
            button.setVisible(not playing and not timing)
            button.setEnabled(not self.editor.toPlainText() and not self.companion.is_busy)
        self.stop_button.setVisible(playing)
        self.stop_button.setText("停止跟随" if self.show_ctl.follow_until else "停止表演")
        self.pause_button.setVisible(timing)
        self.pause_button.setText("继续" if self.focus.paused_ms else "暂停")
        self.cancel_button.setVisible(timing)
        self._update_progress()
        if self.isVisible() and (self.show_ctl.follow_until or self.focus.timer.isActive()):
            if not self.clock.isActive():
                self.clock.start()
        else:
            self.clock.stop()

    def _update_progress(self):
        parts = [self.show_ctl.status()]
        if self.focus.active:
            parts.append(self.focus.status())
        self.progress.display("  ·  ".join(filter(bool, parts)))

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def hideEvent(self, event):
        self.clock.stop()
        super().hideEvent(event)
