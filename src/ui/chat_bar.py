"""对话模式：屏幕中央的长条输入框。

输入在这里，回答仍由桌宠头顶的气泡逐字说出；输入条上方保留最近几轮对话，方便回看。
配色有深色和浅色两套（见 theme/chat_theme.py），右上角一键切换，气泡同步换色。
按住卡片空白处可以拖动，位置会记住；双击空白处回到屏幕中央。
"""

from __future__ import annotations

import html
import sys

from PyQt6.QtCore import QPointF, QRectF, QSettings, Qt, pyqtSignal
from PyQt6.QtCore import QSize
from PyQt6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.ui.chat_activities import ChatActivities
from src.ui.stickers import sticker_html
from src.ui.theme import P, default_ui_font_family
from src.ui.theme import chat_theme
from src.ui.theme.widgets import character_badge

SPEAKER = "维维美"
MAX_INPUT_CHARS = 500
MAX_TRANSCRIPT_ENTRIES = 12
MAX_TRANSCRIPT_HEIGHT = 300
SHADOW_MARGIN = 22
CARD_RADIUS = 18
POSITION_KEY = "ui/chat_bar_anchor"  # 拖动后的位置：左边缘 x 和输入框底边 y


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
    dismissed = pyqtSignal()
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
        if key == Qt.Key.Key_Escape:
            self.dismissed.emit()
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
        self.setFixedHeight(int(lines * line + 2 * self.document().documentMargin() + 6))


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
        self.entries: list[tuple[str, str, str | None]] = []
        self._tool_status = ""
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
        header.setSpacing(10)
        header.addWidget(character_badge(self, 30))
        self.name_label = QLabel(SPEAKER, self)
        self.name_label.setFont(self._font(14, bold=True))
        header.addWidget(self.name_label)
        self.status_label = QLabel(self)
        self.status_label.setFont(self._font(12))
        header.addWidget(self.status_label)
        header.addStretch(1)
        self.theme_button = self._icon_button("", "切换深色／浅色")
        self.theme_button.clicked.connect(self.toggle_theme)
        header.addWidget(self.theme_button)
        self.close_button = self._icon_button("×", "退出对话（Esc）")
        self.close_button.clicked.connect(self.close)
        header.addWidget(self.close_button)
        outer.addLayout(header)

        self.transcript = QLabel(self)
        self.transcript.setTextFormat(Qt.TextFormat.RichText)
        self.transcript.setWordWrap(True)
        self.transcript.setFont(self._font(14))
        self.transcript.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.transcript.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(self.transcript)
        self.scroll.hide()
        outer.addWidget(self.scroll)

        self.field = QWidget(self)
        self.field.setObjectName("chat_field")
        row = QHBoxLayout(self.field)
        row.setContentsMargins(14, 6, 6, 6)
        row.setSpacing(8)
        self.input = _ChatInput(self.field)
        self.input.setFont(self._font(15))
        self.input.setPlaceholderText("和维维美说点什么……")
        self.input.submitted.connect(self.submit)
        self.input.dismissed.connect(self.close)
        self.input.textChanged.connect(self._sync_state)
        row.addWidget(self.input, 1, Qt.AlignmentFlag.AlignVCenter)
        self.send_button = QPushButton("↑", self.field)
        self.send_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_button.setFixedSize(38, 38)
        self.send_button.setToolTip("发送（Enter）")
        self.send_button.clicked.connect(self.submit)
        row.addWidget(self.send_button, 0, Qt.AlignmentFlag.AlignBottom)
        self.activities = None
        if hasattr(self.companion, "pet_show"):
            self.activities = ChatActivities(self.companion, self.input, self)
            outer.addWidget(self.activities)
        outer.addWidget(self.field)

        self.hint = QLabel("Enter 发送 · Shift+Enter 换行 · Esc 退出 · 拖动空白处移动", self)
        self.hint.setFont(self._font(11))
        outer.addWidget(self.hint, 0, Qt.AlignmentFlag.AlignRight)
        self.input._fit_height()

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
        self.scroll.setStyleSheet(
            "QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }"
            "QScrollBar:vertical { width: 6px; background: transparent; }"
            f"QScrollBar::handle:vertical {{ background: {c.scroll_handle}; border-radius: 3px; }}"
            "QScrollBar::add-line, QScrollBar::sub-line { height: 0; }"
        )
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
        self._render_transcript(reposition=False)
        self.update()

    # ---------- 行为 ----------
    def open(self):
        self.companion.set_chat_mode(True)
        self._sync_state()
        self._reposition()
        self.show()
        self.raise_()
        self.activateWindow()
        self.input.setFocus()

    def submit(self):
        text = self.input.toPlainText().strip()
        if not text or not self.companion.available or self.companion.is_busy:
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
        self.entries.append((role, text, sticker))
        del self.entries[:-MAX_TRANSCRIPT_ENTRIES]
        self._render_transcript()

    def _render_transcript(self, reposition=True):
        c = self.colors
        rows = []
        for role, text, sticker in self.entries:
            body = html.escape(text).replace("\n", "<br>")
            if role == "user":
                rows.append(f'<p style="margin:0 0 8px 0"><span style="color:{c.faint}">你</span>'
                            f'&nbsp;&nbsp;<span style="color:{c.secondary}">{body}</span></p>')
            elif role == "tool":
                rows.append(f'<p style="margin:0 0 8px 0;font-size:12px;color:{c.faint}">{body}</p>')
            elif role == "error":
                rows.append(f'<p style="margin:0 0 8px 0;color:{c.error}">没有收到回复：{body}</p>')
            else:
                image = sticker_html(sticker)
                if image:
                    body += "&nbsp;&nbsp;" + image
                rows.append(f'<p style="margin:0 0 8px 0"><span style="color:{c.name_accent};font-weight:600">'
                            f'{SPEAKER}</span>&nbsp;&nbsp;<span style="color:{c.text}">{body}</span></p>')
        self.transcript.setText("".join(rows))
        self.scroll.setVisible(bool(rows))
        if reposition:
            self._reposition()
            bar = self.scroll.verticalScrollBar()
            bar.setValue(bar.maximum())

    def _sync_state(self, *_):
        available = self.companion.available
        busy = self.companion.is_busy
        if not available:
            self.status_label.setText(f"不可用：{self.companion.status} · 设置 → AI 设置")
        elif busy:
            self.status_label.setText(self._tool_status or "正在思考……")
        elif not getattr(self.companion, "supports_tools", True):
            self.status_label.setText("当前接口仅可聊天和做单个动作")
        else:
            self._tool_status = ""
            self.status_label.setText(self.companion.config.get("model", ""))
        self.input.setReadOnly(not available)
        if self.activities is not None:
            self.activities.refresh()
        self.send_button.setEnabled(available and not busy and bool(self.input.toPlainText().strip()))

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
        width = int(min(760, max(460, area.width() * 0.46))) + 2 * SHADOW_MARGIN
        self.setFixedWidth(width)
        if self.entries:
            # 记录区按内容定高，超过上限再滚动；QScrollArea 自己不会随内容长高。
            text_width = width - 2 * SHADOW_MARGIN - 36 - 10
            content = self.transcript.heightForWidth(text_width)
            self.scroll.setFixedHeight(min(MAX_TRANSCRIPT_HEIGHT, content + 4))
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
