"""跟随桌宠的轻量对话卡片。负责排版与生命周期，不参与桌宠行为判断。"""

import html
import sys

from PyQt6 import sip
from PyQt6.QtCore import Qt, QTimer, QRectF
from PyQt6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QWidget, QLabel, QHBoxLayout, QVBoxLayout, QScrollArea, QApplication

from src.core.numeric import bounded_float, bounded_int
from src.domain.companion import STICKERS
from src.ui.stickers import sticker_path
from src.ui.theme import P, chat_theme, default_ui_font_family, load_dialog_theme
from src.ui.theme.styles import BASE
from src.ui.theme.widgets import keep_on_screen


DEFAULT_MESSAGE_DURATION_MS = 2000
TYPEWRITER_INTERVAL_MS = 38
SPEAKER = "维维美"
SHADOW = 6
TAIL_HEIGHT = 12
TAIL_INSET = 30
RADIUS = 14


def _plain_to_html(text):
    return html.escape(text).replace("\n", "<br>")


class SpeechBubble(QWidget):
    def __init__(self, text, target_widget, duration_ms=DEFAULT_MESSAGE_DURATION_MS, on_closed=None,
                 reveal_text=None, speaker=SPEAKER, muted=False, sticker=None):
        super().__init__(None)
        self.target = target_widget
        self._on_closed = on_closed
        self.ui_scale = 0.0
        self.theme = load_dialog_theme()
        self.tail_x = TAIL_INSET
        self.muted = muted  # 提示类消息正文用次级色
        self.colors = chat_theme.chat_colors()
        self.setWindowTitle("维维美 · 对话")
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if sys.platform != "darwin":
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setStyleSheet(BASE)

        row = QHBoxLayout(self)
        # 四周留出投影空间，底部再留出指向桌宠的尖角。
        row.setContentsMargins(SHADOW + 16, SHADOW + 12, SHADOW + 16, SHADOW + TAIL_HEIGHT + 12)
        row.setSpacing(10)
        layout = QVBoxLayout()
        row.addLayout(layout, 1)
        layout.setSpacing(8)
        self.sticker = None
        path = sticker_path(sticker)
        if path:
            self.sticker = QLabel(self)
            self.sticker.setAccessibleName(STICKERS[sticker][1])
            self.sticker.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self.sticker.setPixmap(QPixmap(str(path)))
            self.sticker.setScaledContents(True)
            row.addWidget(self.sticker, 0, Qt.AlignmentFlag.AlignVCenter)
        # 名牌：深红小标签，写说话人或提示类别（如「待办提醒」）。
        self.name_plate = QLabel(str(speaker)[:40], self)
        self.name_plate.setTextFormat(Qt.TextFormat.PlainText)
        self.name_plate.setStyleSheet(
            f"QLabel {{ background: {P.accent}; color: white; border-radius: 9px; padding: 2px 10px;"
            f" font-size: 12px; font-weight: 600; }}"
        )
        layout.addWidget(self.name_plate, 0, Qt.AlignmentFlag.AlignLeft)
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.label = QLabel(text, self.scroll)
        self.apply_theme()
        self.label.setTextFormat(Qt.TextFormat.RichText)
        self.label.setWordWrap(True)
        self.label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.scroll.setWidget(self.label)
        layout.addWidget(self.scroll, 1)

        self.follow_timer = QTimer(self)
        self.follow_timer.timeout.connect(self._sync_with_target)
        self.follow_timer.start(80)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.close)
        self.timer.start(bounded_int(duration_ms, default=DEFAULT_MESSAGE_DURATION_MS,
                                     minimum=1000, maximum=60000))
        self._sync_with_target(force=True)

        # 逐字显示：尺寸已按全文算好，之后只替换文字，气泡不会边打字边长高。
        self._reveal_text = reveal_text or ""
        self._revealed = 0
        self.reveal_timer = QTimer(self)
        self.reveal_timer.timeout.connect(self._reveal_next)
        if self._reveal_text:
            self.label.setText("")
            self.reveal_timer.start(TYPEWRITER_INTERVAL_MS)

    def _reveal_next(self):
        self._revealed += 1
        self.label.setText(_plain_to_html(self._reveal_text[: self._revealed]))
        if self._revealed >= len(self._reveal_text):
            self.reveal_timer.stop()

    def mousePressEvent(self, event):
        # 点一下：没打完先显示全文，已显示完则关闭。
        if self.reveal_timer.isActive():
            self._revealed = len(self._reveal_text) - 1
            self._reveal_next()
        else:
            self.close()
        event.accept()

    @staticmethod
    def _menu_scale_from_maid_scale(maid_scale):
        # 对话可读性独立于极端桌宠缩放，避免文字缩到不可读或遮满屏幕。
        return bounded_float(maid_scale, default=1.0, minimum=0.9, maximum=1.4)

    def _resolve_menu_center(self):
        if self.target is None or sip.isdeleted(self.target):
            return None
        actions = getattr(self.target, "maid_actions", None)
        if actions is not None and hasattr(actions, "_get_circular_menu_center_point"):
            return actions._get_circular_menu_center_point()
        return self.target.frameGeometry().center()

    def _sync_with_target(self, force=False):
        anchor = self._resolve_menu_center()
        if anchor is None:
            self.close()
            return
        screen = QApplication.screenAt(anchor) or self.target.screen()
        if screen is None:
            return
        area = screen.availableGeometry()
        scale = self._menu_scale_from_maid_scale(getattr(self.target, "user_scale", 1.0))
        # 贴图时略微加宽，保留原本一行短台词的空间。
        width = min(int((364 if self.sticker else 300) * scale), max(160, area.width() - 24))
        if force or scale != self.ui_scale or width != self.width():
            self.ui_scale = scale
            font = QFont(default_ui_font_family())
            font.setPixelSize(round(14 * scale))
            self.label.setFont(font)
            self.setFixedWidth(width)
            text_width = width - 2 * (SHADOW + 16) - 4
            side = 0
            if self.sticker is not None:
                side = min(round(58 * scale), width // 4)
                pixmap = self.sticker.pixmap()
                self.sticker.setFixedSize(round(side * pixmap.width() / pixmap.height()), side)
                text_width -= self.sticker.width() + self.layout().spacing()
            self.label.setFixedWidth(text_width)
            content_height = self.label.heightForWidth(text_width)
            chrome = 2 * SHADOW + TAIL_HEIGHT + 24 + self.name_plate.sizeHint().height() + 8
            minimum = max(chrome + 24, side + 2 * SHADOW + TAIL_HEIGHT + 24)
            height = min(max(minimum, content_height + chrome + 2), max(minimum, int(area.height() * 0.48)))
            self.setFixedHeight(height)
            self.label.setMinimumHeight(content_height)

        # 有菜单时把气泡放到半径之外；无菜单时贴近角色头部，减少遮挡。
        menu = getattr(getattr(self.target, "maid_actions", None), "circular_menu", None)
        menu_visible = menu is not None and not sip.isdeleted(menu) and menu.isVisible()
        offset = int(155 * scale) if menu_visible else max(48, self.target.width() // 3)
        x = anchor.x() + offset
        if x + self.width() > area.right():
            x = anchor.x() - offset - self.width()
        self.move(x, anchor.y() - self.height() - 12)
        keep_on_screen(self, anchor)
        # 尖角对准桌宠：夹在圆角之内，被屏幕边缘推开后仍指向角色。
        target_x = anchor.x() - self.x()
        self.tail_x = max(TAIL_INSET, min(self.width() - TAIL_INSET, target_x))
        self.update()

    def apply_theme(self):
        """按当前深色／浅色配色重新着色；输入条切换配色时也会调用。"""
        c = self.colors = chat_theme.chat_colors()
        self.scroll.setStyleSheet(
            "QScrollArea, QScrollArea > QWidget > QWidget { border: none; background: transparent; }"
            "QScrollBar:vertical { width: 6px; background: transparent; }"
            f"QScrollBar::handle:vertical {{ background: {c.scroll_handle}; border-radius: 3px; }}"
            "QScrollBar::add-line, QScrollBar::sub-line { height: 0; }"
        )
        color = c.secondary if self.muted else c.text
        self.label.setStyleSheet(f"QLabel {{ color: {color}; background: transparent; }}")
        self.update()

    def update_position(self):
        self._sync_with_target()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        card = QRectF(SHADOW, SHADOW, self.width() - 2 * SHADOW, self.height() - 2 * SHADOW - TAIL_HEIGHT)
        body = QPainterPath()
        body.addRoundedRect(card, RADIUS, RADIUS)
        tip = QPainterPath()
        x = float(self.tail_x)
        tip.moveTo(x - 8, card.bottom() - 1)
        tip.lineTo(x - 1, card.bottom() + TAIL_HEIGHT - 1)
        tip.lineTo(x + 9, card.bottom() - 1)
        tip.closeSubpath()
        shape = body.united(tip)
        # 投影：向下偏移的几层半透明轮廓。
        c = self.colors
        for spread, factor in ((5, 0.4), (3, 0.65), (1, 1.0)):
            painter.save()
            painter.translate(0, 3)
            painter.setPen(QPen(QColor(0, 0, 0, int(c.shadow * 0.9 * factor)), spread * 2))
            painter.drawPath(shape)
            painter.restore()
        gradient = QLinearGradient(card.topLeft(), card.bottomLeft())
        gradient.setColorAt(0, c.qcolor(c.card_top))
        gradient.setColorAt(1, c.qcolor(c.card_bottom))
        painter.fillPath(shape, gradient)
        outline = self.theme.get("outline_dialog_bubble") == "true"
        painter.setPen(QPen(QColor(P.accent) if outline else c.qcolor(c.border), 1.5 if outline else 1))
        painter.drawPath(shape)

    def closeEvent(self, event):
        # 隐藏顶层窗口不会自动停止 QTimer；关闭时同时停止跟随并销毁。
        self.follow_timer.stop()
        self.timer.stop()
        self.reveal_timer.stop()
        super().closeEvent(event)
        # 在对象仍完好时通知持有者；不要改用 destroyed 信号，析构途中回调 Python 在 Windows 上会访问已释放内存。
        callback, self._on_closed = self._on_closed, None
        if callback is not None:
            callback(self)
        self.deleteLater()


class DialogueSystem:
    def __init__(self, parent_widget):
        self.parent = parent_widget
        self.current_bubble = None

    def show_message(self, title, content, duration_ms=DEFAULT_MESSAGE_DURATION_MS):
        self.hide_dialogue()
        # 标题放进名牌，正文用次级色，和角色台词区分开。
        text = _plain_to_html(str(content)[:4096])
        self._show(SpeechBubble(text, self.parent, duration_ms=duration_ms, on_closed=self._clear_bubble,
                                speaker=str(title)[:40], muted=True))

    def say(self, content, duration_ms=DEFAULT_MESSAGE_DURATION_MS, *, sticker=None):
        """角色台词：名牌写维维美，正文用主色，逐字显示。"""
        self.hide_dialogue()
        content = str(content)[:4096]
        self._show(SpeechBubble(_plain_to_html(content), self.parent, duration_ms=duration_ms,
                                on_closed=self._clear_bubble, reveal_text=content, sticker=sticker))

    def _show(self, bubble):
        self.current_bubble = bubble
        bubble.show()

    def _clear_bubble(self, bubble):
        # 旧气泡关闭时，不能把刚创建的新气泡引用一起清掉。
        if self.current_bubble is bubble:
            self.current_bubble = None

    def hide_dialogue(self):
        bubble, self.current_bubble = self.current_bubble, None
        if bubble is not None and not sip.isdeleted(bubble):
            bubble.close()
