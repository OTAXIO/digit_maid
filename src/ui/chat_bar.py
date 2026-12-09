"""对话模式：屏幕中央的长条输入框。

输入在这里，回答仍由桌宠头顶的气泡逐字说出；输入条上方保留最近几轮对话，方便回看。
视觉沿用角色的炭黑与深红：深色玻璃卡片、细红线点缀、圆形发送按钮。
"""

from __future__ import annotations

import html
import sys

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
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

from src.ui.theme import P, default_ui_font_family
from src.ui.theme.widgets import character_badge

SPEAKER = "维维美"
MAX_INPUT_CHARS = 500
MAX_TRANSCRIPT_ENTRIES = 8
MAX_TRANSCRIPT_HEIGHT = 220
SHADOW_MARGIN = 22
CARD_RADIUS = 18

# 深色卡片上的文字层级（色板里的颜色都是为浅色背景准备的，这里单独定义）。
TEXT_PRIMARY = "#F4F1EE"
TEXT_SECONDARY = "#B9B2B0"
TEXT_FAINT = "#7E7779"
NAME_ACCENT = "#E26A7D"
ERROR_TEXT = "#E9B35E"


class _ChatInput(QPlainTextEdit):
    submitted = pyqtSignal()
    dismissed = pyqtSignal()
    MIN_LINES, MAX_LINES = 1, 5

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTabChangesFocus(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.textChanged.connect(self._fit_height)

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
    """对话模式窗口。companion 需提供 ask/available/status/is_busy/set_chat_mode 及三个信号。"""

    closed = pyqtSignal()

    def __init__(self, companion, anchor_widget=None):
        super().__init__(None)
        self.companion = companion
        self.anchor_widget = anchor_widget
        self.entries: list[tuple[str, str]] = []
        self.setWindowTitle("维维美 · 对话")
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if sys.platform != "darwin":
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._build()
        companion.reply_presented.connect(self._on_reply)
        companion.request_failed.connect(self._on_failed)
        companion.busy_changed.connect(self._sync_state)

    # ---------- 构建 ----------
    def _font(self, pixel_size, bold=False):
        font = QFont(default_ui_font_family())
        font.setPixelSize(pixel_size)
        font.setBold(bold)
        return font

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(SHADOW_MARGIN + 20, SHADOW_MARGIN + 14, SHADOW_MARGIN + 16, SHADOW_MARGIN + 12)
        outer.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(10)
        badge = character_badge(self, 30)
        header.addWidget(badge)
        name = QLabel(SPEAKER, self)
        name.setFont(self._font(14, bold=True))
        name.setStyleSheet(f"color: {TEXT_PRIMARY};")
        header.addWidget(name)
        self.status_label = QLabel(self)
        self.status_label.setFont(self._font(12))
        self.status_label.setStyleSheet(f"color: {TEXT_FAINT};")
        header.addWidget(self.status_label)
        header.addStretch(1)
        close = QPushButton("×", self)
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.setFixedSize(28, 28)
        close.setToolTip("退出对话（Esc）")
        close.setStyleSheet(
            f"QPushButton {{ color: {TEXT_FAINT}; background: transparent; border: none; font-size: 20px; }}"
            f"QPushButton:hover {{ color: {TEXT_PRIMARY}; background: rgba(255,255,255,0.08); border-radius: 14px; }}"
        )
        close.clicked.connect(self.close)
        header.addWidget(close)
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
        self.scroll.setStyleSheet(
            "QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }"
            "QScrollBar:vertical { width: 6px; background: transparent; }"
            "QScrollBar::handle:vertical { background: rgba(255,255,255,0.18); border-radius: 3px; }"
            "QScrollBar::add-line, QScrollBar::sub-line { height: 0; }"
        )
        self.scroll.setWidget(self.transcript)
        self.scroll.hide()
        outer.addWidget(self.scroll)

        field = QWidget(self)
        field.setObjectName("chat_field")
        field.setStyleSheet(
            "QWidget#chat_field { background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.10);"
            " border-radius: 14px; }"
        )
        row = QHBoxLayout(field)
        row.setContentsMargins(14, 6, 6, 6)
        row.setSpacing(8)
        self.input = _ChatInput(field)
        self.input.setFont(self._font(15))
        self.input.setPlaceholderText("和维维美说点什么……")
        self.input.setStyleSheet(
            f"QPlainTextEdit {{ background: transparent; border: none; color: {TEXT_PRIMARY};"
            f" selection-background-color: {P.accent}; }}"
        )
        self.input.submitted.connect(self.submit)
        self.input.dismissed.connect(self.close)
        self.input.textChanged.connect(self._sync_state)
        row.addWidget(self.input, 1, Qt.AlignmentFlag.AlignVCenter)
        self.send_button = QPushButton("↑", field)
        self.send_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_button.setFixedSize(38, 38)
        self.send_button.setToolTip("发送（Enter）")
        self.send_button.setStyleSheet(
            f"QPushButton {{ background: {P.accent}; color: white; border: none; border-radius: 19px;"
            f" font-size: 19px; font-weight: 700; }}"
            f"QPushButton:hover {{ background: {P.accent_hover}; }}"
            f"QPushButton:pressed {{ background: {P.accent_pressed}; }}"
            "QPushButton:disabled { background: rgba(255,255,255,0.12); color: rgba(255,255,255,0.35); }"
        )
        self.send_button.clicked.connect(self.submit)
        row.addWidget(self.send_button, 0, Qt.AlignmentFlag.AlignBottom)
        outer.addWidget(field)

        hint = QLabel("Enter 发送 · Shift+Enter 换行 · Esc 退出对话", self)
        hint.setFont(self._font(11))
        hint.setStyleSheet(f"color: {TEXT_FAINT};")
        outer.addWidget(hint, 0, Qt.AlignmentFlag.AlignRight)
        self.input._fit_height()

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
            self._append(SPEAKER, reply.say)

    def _on_failed(self, error):
        self._append("error", error)

    def _append(self, role, text):
        self.entries.append((role, text))
        del self.entries[:-MAX_TRANSCRIPT_ENTRIES]
        self._render_transcript()

    def _render_transcript(self):
        rows = []
        for role, text in self.entries:
            body = html.escape(text).replace("\n", "<br>")
            if role == "user":
                rows.append(f'<p style="margin:0 0 8px 0"><span style="color:{TEXT_FAINT}">你</span>'
                            f'&nbsp;&nbsp;<span style="color:{TEXT_SECONDARY}">{body}</span></p>')
            elif role == "error":
                rows.append(f'<p style="margin:0 0 8px 0;color:{ERROR_TEXT}">没有收到回复：{body}</p>')
            else:
                rows.append(f'<p style="margin:0 0 8px 0"><span style="color:{NAME_ACCENT};font-weight:600">'
                            f'{SPEAKER}</span>&nbsp;&nbsp;<span style="color:{TEXT_PRIMARY}">{body}</span></p>')
        self.transcript.setText("".join(rows))
        self.scroll.setVisible(bool(rows))
        self._reposition()
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _sync_state(self, *_):
        available = self.companion.available
        busy = self.companion.is_busy
        if not available:
            self.status_label.setText(f"不可用：{self.companion.status} · 设置 → AI 设置")
        elif busy:
            self.status_label.setText("正在思考……")
        else:
            self.status_label.setText(self.companion.config.get("model", ""))
        self.input.setReadOnly(not available)
        self.send_button.setEnabled(available and not busy and bool(self.input.toPlainText().strip()))

    def _reposition(self):
        anchor = None
        if self.anchor_widget is not None:
            anchor = self.anchor_widget.frameGeometry().center()
        screen = (QApplication.screenAt(anchor) if anchor is not None else None) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        width = int(min(760, max(460, area.width() * 0.46))) + 2 * SHADOW_MARGIN
        self.setFixedWidth(width)
        if self.entries:
            # 记录区按内容定高，超过上限再滚动；QScrollArea 自己不会随内容长高。
            text_width = width - 2 * SHADOW_MARGIN - 36 - 10
            content = self.transcript.heightForWidth(text_width)
            self.scroll.setFixedHeight(min(MAX_TRANSCRIPT_HEIGHT, content + 4))
        self.adjustSize()
        # 输入框底边固定在屏幕中线稍下方：上方的对话记录变长时向上生长，输入位置不跳动。
        bottom = area.top() + int(area.height() * 0.62)
        self.move(area.left() + (area.width() - width) // 2, max(area.top(), bottom - self.height()))

    def closeEvent(self, event):
        self.companion.set_chat_mode(False)
        super().closeEvent(event)
        self.closed.emit()

    # ---------- 绘制 ----------
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        card = QRectF(self.rect()).adjusted(SHADOW_MARGIN, SHADOW_MARGIN, -SHADOW_MARGIN, -SHADOW_MARGIN)
        # 柔和投影：几层逐渐扩大的半透明圆角矩形，比 QGraphicsDropShadowEffect 更省资源。
        for spread, alpha in ((14, 10), (9, 18), (5, 28), (2, 40)):
            shadow = QPainterPath()
            shadow.addRoundedRect(card.adjusted(-spread, -spread + 6, spread, spread + 6),
                                  CARD_RADIUS + spread, CARD_RADIUS + spread)
            painter.fillPath(shadow, QColor(0, 0, 0, alpha))
        path = QPainterPath()
        path.addRoundedRect(card, CARD_RADIUS, CARD_RADIUS)
        gradient = QLinearGradient(card.topLeft(), card.bottomLeft())
        gradient.setColorAt(0, QColor(50, 46, 53, 246))
        gradient.setColorAt(1, QColor(30, 28, 33, 246))
        painter.fillPath(path, gradient)
        painter.setPen(QPen(QColor(255, 255, 255, 28), 1))
        painter.drawPath(path)
        # 顶部一小段深红细线，呼应角色的红色饰带。
        painter.setPen(QPen(QColor(P.accent_hover), 2))
        top = card.top() + 1
        painter.drawLine(QPointF(card.left() + CARD_RADIUS + 4, top), QPointF(card.left() + CARD_RADIUS + 64, top))
