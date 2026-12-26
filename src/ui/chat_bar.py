"""对话模式：屏幕中央的长条输入框。

输入在这里，回答仍由桌宠头顶的气泡逐字说出；输入条上方保留最近几轮对话，方便回看。
配色有深色和浅色两套（见 theme/chat_theme.py），右上角一键切换，气泡同步换色。
按住卡片空白处可以拖动，位置会记住；双击空白处回到屏幕中央。
"""

from __future__ import annotations

import sys

from PyQt6.QtCore import QPointF, QRectF, QSettings, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.ui.chat_activities import ChatActivities, ProgressLabel
from src.ui.chat_commands import ChatCommands
from src.ui.chat_games import ChatGames
from src.ui.chat_transcript import ChatTranscript
from src.ui.theme import P, default_ui_font_family
from src.ui.theme import chat_theme
from src.ui.theme.widgets import character_badge

SPEAKER = "维维美"
MAX_INPUT_CHARS = 500
SHADOW_MARGIN = 22
CARD_RADIUS = 18
POSITION_KEY = "ui/chat_bar_anchor"  # 拖动后的位置：左边缘 x 和输入框底边 y
CHAT_HINT = "Enter 发送 · Shift+Enter 换行 · Esc 退出 · 拖动空白处移动"
LOCAL_HINT = "本机执行 · Enter 确认 · 不发送给 AI"


def theme_switch_icon(kind, color, size=16):
    """画太阳或月亮图标（系统字体不一定有 ☀ ☾ 字形，直接画更可靠）。"""
    ratio = 2
    pixmap = QPixmap(size * ratio, size * ratio)
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    center = QPointF(size / 2, size / 2)
    if kind == "sun":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawEllipse(center, size * 0.2, size * 0.2)
        painter.setPen(QPen(QColor(color), 1.6, cap=Qt.PenCapStyle.RoundCap))
        for i in range(8):
            painter.save()
            painter.translate(center)
            painter.rotate(45 * i)
            painter.drawLine(QPointF(0, size * 0.32), QPointF(0, size * 0.44))
            painter.restore()
    else:
        moon = QPainterPath()
        moon.addEllipse(center, size * 0.36, size * 0.36)
        bite = QPainterPath()
        bite.addEllipse(center + QPointF(size * 0.2, -size * 0.16), size * 0.3, size * 0.3)
        painter.fillPath(moon.subtracted(bite), QColor(color))
    painter.end()
    return QIcon(pixmap)


class _ChatInput(QPlainTextEdit):
    submitted = pyqtSignal()
    height_changed = pyqtSignal()
    MIN_LINES, MAX_LINES = 1, 5

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTabChangesFocus(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.textChanged.connect(self._fit_height)
        self._placeholder = ""

    def setPlaceholderText(self, text):
        self._placeholder = text
        super().setPlaceholderText(text)

    def inputMethodEvent(self, event):
        # 输入法组字（拼音）时文档仍是空的，Qt 会继续画占位文字，和拼音叠在一起；组字期间先隐藏。
        composing = bool(event.preeditString())
        super().setPlaceholderText("" if composing else self._placeholder)
        super().inputMethodEvent(event)

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.submitted.emit()
            return
        super().keyPressEvent(event)
        if len(self.toPlainText()) > MAX_INPUT_CHARS:
            cursor = self.textCursor()
            self.setPlainText(self.toPlainText()[:MAX_INPUT_CHARS])
            cursor.setPosition(len(self.toPlainText()))
            self.setTextCursor(cursor)

    def _fit_height(self):
        line = self.fontMetrics().lineSpacing()
        lines = max(self.MIN_LINES, min(self.MAX_LINES, int(self.document().size().height())))
        height = int(lines * line + 2 * self.document().documentMargin() + 6)
        if self.minimumHeight() != height:
            self.setFixedHeight(height)
            self.height_changed.emit()


class ChatBar(QWidget):
    """对话模式窗口。companion 需提供 ask/available/status/is_busy/set_chat_mode 及三个信号。

    settings 用来记住拖动后的位置，默认是应用的 QSettings；测试可传入临时的 QSettings。
    """

    closed = pyqtSignal()
    theme_changed = pyqtSignal(object)

    def __init__(self, companion, anchor_widget=None, settings=None):
        super().__init__(None)
        self.companion = companion
        self.anchor_widget = anchor_widget
        self.settings = settings if settings is not None else QSettings("DigitMaid", "DigitMaid")
        self._tool_status = ""
        self._can_cancel = hasattr(companion, "cancel_request")
        self._drag_offset = None
        self.colors = chat_theme.chat_colors()
        self.setWindowTitle("维维美 · 对话")
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if sys.platform != "darwin":
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._build()
        self._apply_theme()
        companion.reply_presented.connect(self._on_reply)
        companion.request_failed.connect(self._on_failed)
        companion.busy_changed.connect(self._sync_state)
        if self._can_cancel:
            companion.request_cancelled.connect(self._on_cancelled)
            companion.connection_changed.connect(self._on_connection_changed)
        tool_status_signal = getattr(companion, "tool_status_changed", None)
        if tool_status_signal is not None:
            tool_status_signal.connect(self._on_tool_status)
        tool_events_signal = getattr(companion, "tool_events_recorded", None)
        if tool_events_signal is not None:
            tool_events_signal.connect(self._on_tool_events)

    # ---------- 构建 ----------
    def _font(self, pixel_size, bold=False):
        font = QFont(default_ui_font_family())
        font.setPixelSize(pixel_size)
        font.setBold(bold)
        return font

    def _icon_button(self, text, tooltip, size=28):
        button = QPushButton(text, self)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFixedSize(size, size)
        button.setToolTip(tooltip)
        return button

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(SHADOW_MARGIN + 20, SHADOW_MARGIN + 14, SHADOW_MARGIN + 16, SHADOW_MARGIN + 12)
        outer.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(7)
        header.addWidget(character_badge(self, 30))
        self.name_label = QLabel(SPEAKER, self)
        self.name_label.setFont(self._font(14, bold=True))
        header.addWidget(self.name_label)
        self.status_label = ProgressLabel(self)
        self.status_label.setFont(self._font(12))
        header.addWidget(self.status_label, 1)
        self.setup_button = QPushButton("设置密钥", self)
        self.setup_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setup_button.clicked.connect(lambda: self.anchor_widget.maid_actions.configure_ai_key())
        header.addWidget(self.setup_button)
        self.command_button = self.commands = None
        if getattr(self.companion, "local_tools", None):
            self.command_button = QPushButton("指令", self)
            self.command_button.setCheckable(True)
            self.command_shortcut = QShortcut("Ctrl+K", self)
            self.command_shortcut.activated.connect(self.command_button.toggle)
            self.command_button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.command_button.setToolTip("本机指令（Ctrl+K）· 表演、跟随、计时和抽签")
            header.addWidget(self.command_button)
        self.game_button = None
        self.games = None
        if getattr(self.companion, "games", None) is not None:
            self.game_button = QPushButton("小游戏", self)
            self.game_button.setCheckable(True)
            self.game_button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.game_button.setToolTip("猜数字和猜拳 · 本机直接玩，无需密钥")
            header.addWidget(self.game_button)
        self.theme_button = self._icon_button("", "切换深色／浅色")
        self.theme_button.clicked.connect(self.toggle_theme)
        header.addWidget(self.theme_button)
        self.close_button = self._icon_button("×", "退出对话（Esc）")
        self.close_button.clicked.connect(self.close)
        header.addWidget(self.close_button)
        outer.addLayout(header)

        self.transcript = ChatTranscript(self)
        self.transcript.setFont(self._font(14))
        outer.addWidget(self.transcript)
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.timeout.connect(self._reposition)

        self.field = QWidget(self)
        self.field.setObjectName("chat_field")
        row = QHBoxLayout(self.field)
        row.setContentsMargins(14, 6, 6, 6)
        row.setSpacing(8)
        self.input = _ChatInput(self.field)
        self.input.setFont(self._font(15))
        self.input.setPlaceholderText("和维维美说点什么……")
        self.input.submitted.connect(self.submit)
        self.input.textChanged.connect(self._sync_state)
        row.addWidget(self.input, 1, Qt.AlignmentFlag.AlignVCenter)
        self.send_button = QPushButton("↑", self.field)
        self.send_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_button.setFixedSize(38, 38)
        self.send_button.setToolTip("发送（Enter）")
        self.send_button.clicked.connect(self._send_or_stop)
        row.addWidget(self.send_button, 0, Qt.AlignmentFlag.AlignBottom)
        self.activities = None
        if hasattr(self.companion, "pet_show"):
            self.activities = ChatActivities(self.companion, self.input, self)
            outer.addWidget(self.activities)
        if self.command_button is not None:
            self.commands = ChatCommands(self.companion, self)
            self.commands.hide()
            outer.addWidget(self.commands)
            self.command_button.toggled.connect(self._toggle_commands)
        if self.game_button is not None:
            self.games = ChatGames(self.companion, self)
            self.games.hide()
            outer.addWidget(self.games)
            self.game_button.toggled.connect(self._toggle_games)
            self.companion.game_changed.connect(self._show_game)
        outer.addWidget(self.field)

        self.hint = QLabel(CHAT_HINT, self)
        self.hint.setFont(self._font(11))
        outer.addWidget(self.hint, 0, Qt.AlignmentFlag.AlignRight)
        self.input._fit_height()
        self.input.height_changed.connect(self._resize_if_visible)
        if self.activities is not None:
            self.companion.focus.changed.connect(self._resize_if_visible)
            self.companion.pet_show.changed.connect(self._resize_if_visible)
        if self.games is not None:
            self.games.tabs.buttonClicked.connect(self._resize_if_visible)
            self.games.tabs.buttonClicked.connect(self._sync_send_button)

    # ---------- 配色 ----------
    def toggle_theme(self):
        chat_theme.toggle_theme()
        self._apply_theme()
        self.theme_changed.emit(self.colors)
        # 头顶正显示的气泡同步换色，之后的新气泡会直接用新配色。
        dialogue = getattr(self.anchor_widget, "dialogue_system", None)
        bubble = getattr(dialogue, "current_bubble", None)
        if bubble is not None and hasattr(bubble, "apply_theme"):
            bubble.apply_theme()

    def _apply_theme(self):
        c = self.colors = chat_theme.chat_colors()
        self.name_label.setStyleSheet(f"color: {c.text};")
        self.status_label.setStyleSheet(f"color: {c.faint};")
        self.hint.setStyleSheet(f"color: {c.faint};")
        icon_style = (
            f"QPushButton {{ color: {c.faint}; background: transparent; border: none; border-radius: 14px; }}"
            f"QPushButton:hover {{ color: {c.text}; background: {c.hover_bg}; }}"
        )
        self.close_button.setStyleSheet(icon_style + "QPushButton { font-size: 20px; }")
        self.theme_button.setStyleSheet(icon_style + "QPushButton { font-size: 15px; }")
        self.theme_button.setIcon(theme_switch_icon(c.switch_icon, c.faint))
        self.theme_button.setIconSize(QSize(16, 16))
        self.theme_button.setToolTip("切换到浅色" if c.switch_icon == "sun" else "切换到深色")
        self.transcript.apply_theme(c)
        self.field.setStyleSheet(
            f"QWidget#chat_field {{ background: {c.field_bg}; border: 1px solid {c.field_border};"
            " border-radius: 14px; }"
        )
        self.input.setStyleSheet(
            f"QPlainTextEdit {{ background: transparent; border: none; color: {c.text};"
            f" selection-background-color: {P.accent}; selection-color: white; }}"
        )
        self.send_button.setStyleSheet(
            f"QPushButton {{ background: {P.accent}; color: white; border: none; border-radius: 19px;"
            f" font-size: 19px; font-weight: 700; }}"
            f"QPushButton:hover {{ background: {P.accent_hover}; }}"
            f"QPushButton:pressed {{ background: {P.accent_pressed}; }}"
            f"QPushButton:disabled {{ background: {c.disabled_bg}; color: {c.disabled_fg}; }}"
        )
        if self.activities is not None:
            self.activities.apply_theme(c)
        for button in (self.setup_button, self.command_button, self.game_button):
            if button is None:
                continue
            button.setStyleSheet(
                f"QPushButton {{ border:1px solid {c.field_border}; background:{c.field_bg};"
                f" color:{c.secondary}; font-size:12px; border-radius:10px; padding:3px 10px; }}"
                f"QPushButton:hover {{ background:{c.hover_bg}; }}"
                f"QPushButton:checked {{ color:{c.name_accent}; border-color:{c.name_accent}; }}"
            )
        if self.games is not None:
            self.games.apply_theme(c)
        if self.commands is not None:
            self.commands.apply_theme(c)
        self.update()

    # ---------- 行为 ----------
    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)

    def _on_connection_changed(self):
        self._sync_state()
        self._resize_if_visible()

    def _resize_if_visible(self):
        if self.isVisible():
            # 子控件要先把新的高度传给父布局，再读 sizeHint。
            self._layout_timer.start(0)

    def _toggle_commands(self, visible):
        if visible and self.game_button is not None:
            self.game_button.setChecked(False)
        self.commands.setVisible(visible)
        self.activities.show_examples = not visible
        self.activities.refresh()
        self._reposition()
        if visible:
            self.commands.editor.setFocus()
        elif self.field.isVisible():
            self.input.setFocus()

    def _toggle_games(self, visible):
        if visible and self.command_button is not None:
            self.command_button.setChecked(False)
        self.games.setVisible(visible)
        self.game_button.setText("收起游戏" if visible else "小游戏")
        self.activities.show_examples = not visible
        self.activities.refresh()
        self._sync_send_button()
        self._reposition()
        if visible and self.games.number.isVisible() and not self.input.toPlainText():
            self.games.number.setFocus()
        elif not visible:
            self.input.setFocus()

    def _show_game(self, game):
        writing = self.focusWidget() is self.input and bool(self.input.toPlainText())
        self.games.select(game)
        self.game_button.setChecked(True)
        if writing:
            self.input.setFocus()
        self._sync_send_button()
        self._reposition()

    def open(self):
        self.companion.set_chat_mode(True)
        self._sync_state()
        self._reposition()
        self.show()
        self.raise_()
        self.activateWindow()
        self._sync_send_button()
        if self.commands is not None and self.commands.isVisible():
            self.commands.editor.setFocus()
        elif self.games is not None and self.games.number.isVisible():
            self.games.number.setFocus()
        elif self.field.isVisible():
            self.input.setFocus()

    def _send_or_stop(self):
        if self.companion.is_busy and self._can_cancel:
            self.companion.cancel_request()
            self.input.setFocus()
        else:
            self.submit()

    def _destination(self, text):
        if text.startswith(("/", "／")) and hasattr(self.companion, "run_local_command"):
            return "command"
        if self.games is not None and self.games.number.isVisible() and text.isdecimal() and len(text) <= 3:
            return "guess"
        return "chat"

    def _sync_send_button(self, *_):
        busy = self.companion.is_busy
        text = self.input.toPlainText().strip()
        local = self._destination(text) != "chat"
        stopping = busy and self._can_cancel
        if stopping:
            symbol, label, tip = "■", "停止回复", "停止回复，保留已完成的操作"
        elif local:
            symbol, label, tip = "▶", "本机执行", "在本机执行，不发给模型（Enter）"
        else:
            symbol, label, tip = "↑", "发送", "发送（Enter）"
        self.send_button.setText(symbol)
        self.send_button.setToolTip(tip)
        self.send_button.setAccessibleName(label)
        self.send_button.setEnabled(stopping or (self.companion.available and not busy and bool(text)))
        if self.companion.available:
            self.hint.setText(LOCAL_HINT if local and not stopping else CHAT_HINT)
        else:
            self.hint.setText("Ctrl+K 本机指令 · Esc 退出 · 拖动空白处移动" if self.commands else "Esc 退出")

    def submit(self):
        text = self.input.toPlainText().strip()
        if not text or self.companion.is_busy:
            return
        destination = self._destination(text)
        if destination == "command":
            try:
                self.companion.run_local_command(text)
            except ValueError as exc:
                self._append("tool", f"本机指令未执行 · {exc}")
            else:
                self.input.clear()
            return
        if not self.companion.available:
            return
        if destination == "guess":
            self.games.submit_number(int(text))
            self.input.clear()
            return
        if self.companion.ask(text):
            self._append("user", text)
            self.input.clear()
        self._sync_state()

    def _on_reply(self, reply, from_user):
        # 自主行动的台词不进对话记录：对话模式期间本来也不会触发。
        if from_user and reply.say:
            self._append(SPEAKER, reply.say, reply.sticker)

    def _on_failed(self, error):
        self._tool_status = ""
        self._append("error", error)

    def _on_cancelled(self):
        self._append("tool", "已停止回复，已执行的操作仍然保留。")

    def _on_tool_status(self, status):
        self._tool_status = str(status or "").strip()
        self._sync_state()

    def _on_tool_events(self, events):
        if not events:
            return
        lines = []
        for event in events:
            if not isinstance(event, dict):
                continue
            summary = str(event.get("summary", "")).strip()
            if not summary:
                continue
            mark = "✓" if event.get("ok") else "×"
            lines.append(f"{mark} {summary}")
        if lines:
            self._append("tool", "\n".join(lines))

    def _append(self, role, text, sticker=None):
        self.transcript.add_message(role, text, sticker)
        self._reposition()

    def _sync_state(self, *_):
        available = self.companion.available
        busy = self.companion.is_busy
        offline = not available and self.commands is not None
        self.field.setVisible(not offline)
        self.setup_button.setVisible(not available and bool(self.companion.config.get("enabled"))
                                     and hasattr(self.anchor_widget, "maid_actions"))
        if offline:
            self.status_label.display("本地模式")
        elif not available:
            self.status_label.display(f"不可用：{self.companion.status} · 设置 → AI 设置")
        elif busy:
            self.status_label.display(self._tool_status or "正在思考……")
        elif not getattr(self.companion, "supports_tools", True):
            self.status_label.display("仅可聊天和单个动作")
        else:
            self._tool_status = ""
            self.status_label.display(self.companion.config.get("model", ""))
        self.input.setReadOnly(not available)
        if self.activities is not None:
            self.activities.refresh()
        self._sync_send_button()

    # ---------- 位置 ----------
    def _screen_area(self):
        anchor = self.anchor_widget.frameGeometry().center() if self.anchor_widget is not None else None
        screen = (QApplication.screenAt(anchor) if anchor is not None else None) or QApplication.primaryScreen()
        return screen.availableGeometry()

    def _saved_anchor(self):
        value = self.settings.value(POSITION_KEY)
        try:
            x, bottom = (int(part) for part in str(value).split(","))
        except (TypeError, ValueError):
            return None
        return x, bottom

    def _reposition(self):
        area = self._screen_area()
        width = int(min(area.width(), 760, max(460, area.width() * 0.46))) + 2 * SHADOW_MARGIN
        self.setFixedWidth(width)
        if self.transcript.entries:
            # 给工具条和输入框留足高度，长草稿或小屏只压缩聊天记录。
            self.layout().activate()
            available = area.height() + 2 * SHADOW_MARGIN
            available -= self.layout().sizeHint().height() - self.transcript.height()
            self.transcript.fit(width - 2 * SHADOW_MARGIN - 36, available)
        self.adjustSize()
        # 以输入框底边为锚：上方的记录变长时向上生长，输入位置不跳动。
        saved = self._saved_anchor()
        if saved is not None:
            x, bottom = saved
        else:
            x = area.left() + (area.width() - width) // 2
            bottom = area.top() + int(area.height() * 0.62)
        x = max(area.left() - SHADOW_MARGIN, min(x, area.right() - width + SHADOW_MARGIN + 1))
        y = max(area.top() - SHADOW_MARGIN, min(bottom - self.height(), area.bottom() - self.height() + SHADOW_MARGIN + 1))
        self.move(x, y)

    def _on_card(self, pos):
        card = QRectF(self.rect()).adjusted(SHADOW_MARGIN, SHADOW_MARGIN, -SHADOW_MARGIN, -SHADOW_MARGIN)
        return card.contains(QPointF(pos))

    def mousePressEvent(self, event):
        # 子控件（输入框、按钮、可选中的记录）会自己吃掉点击，传到这里的只有卡片空白处。
        if event.button() == Qt.MouseButton.LeftButton and self._on_card(event.position().toPoint()):
            self._drag_offset = event.globalPosition().toPoint() - self.pos()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._drag_offset is not None:
            self._drag_offset = None
            self.unsetCursor()
            self._save_anchor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self._on_card(event.position().toPoint()):
            self.settings.remove(POSITION_KEY)
            self._reposition()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _save_anchor(self):
        self.settings.setValue(POSITION_KEY, f"{self.x()},{self.y() + self.height()}")
        self.settings.sync()

    def closeEvent(self, event):
        self._layout_timer.stop()
        self.companion.set_chat_mode(False)
        super().closeEvent(event)
        self.closed.emit()

    # ---------- 绘制 ----------
    def paintEvent(self, event):
        c = self.colors
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        card = QRectF(self.rect()).adjusted(SHADOW_MARGIN, SHADOW_MARGIN, -SHADOW_MARGIN, -SHADOW_MARGIN)
        # 柔和投影：几层逐渐扩大的半透明圆角矩形，比 QGraphicsDropShadowEffect 更省资源。
        for spread, factor in ((14, 0.25), (9, 0.45), (5, 0.7), (2, 1.0)):
            shadow = QPainterPath()
            shadow.addRoundedRect(card.adjusted(-spread, -spread + 6, spread, spread + 6),
                                  CARD_RADIUS + spread, CARD_RADIUS + spread)
            painter.fillPath(shadow, QColor(0, 0, 0, int(c.shadow * factor)))
        path = QPainterPath()
        path.addRoundedRect(card, CARD_RADIUS, CARD_RADIUS)
        gradient = QLinearGradient(card.topLeft(), card.bottomLeft())
        gradient.setColorAt(0, c.qcolor(c.card_top))
        gradient.setColorAt(1, c.qcolor(c.card_bottom))
        painter.fillPath(path, gradient)
        painter.setPen(QPen(c.qcolor(c.border), 1))
        painter.drawPath(path)
        # 顶部一小段深红细线，呼应角色的红色饰带。
        painter.setPen(QPen(QColor(P.accent_hover), 2))
        top = card.top() + 1
        painter.drawLine(QPointF(card.left() + CARD_RADIUS + 4, top), QPointF(card.left() + CARD_RADIUS + 64, top))
