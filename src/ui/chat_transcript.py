"""对话记录的排版、复制与滚动。模型和工具提供的文本一律转义。"""

import html
from collections import deque

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QTextOption
from PyQt6.QtWidgets import QTextEdit

from src.ui.stickers import sticker_html


class ChatTranscript(QTextEdit):
    MAX_HEIGHT = 300

    def __init__(self, parent):
        super().__init__(parent)
        self.entries = deque(maxlen=12)
        self._markup = ""
        self.setReadOnly(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # 网址、长命令等没有分词机会的文本也要折行，复制时不能夹入零宽空格。
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().setDocumentMargin(0)
        self._tail = QTimer(self)
        self._tail.setSingleShot(True)
        self._tail.timeout.connect(self._scroll_to_latest)
        self.hide()

    def text(self):
        return self._markup

    def add_message(self, role, text, sticker=None):
        self.entries.append((role, text, sticker))
        self._render()
        self.show()
        self._tail.start(0)

    def apply_theme(self, c):
        self.colors = c
        self.setStyleSheet(
            "QTextEdit { background: transparent; border: none; padding: 0; }"
            "QScrollBar:vertical { width: 6px; background: transparent; }"
            f"QScrollBar::handle:vertical {{ background: {c.scroll_handle}; border-radius: 3px; }}"
            "QScrollBar::add-line, QScrollBar::sub-line { height: 0; }"
        )
        if self.entries:
            bar = self.verticalScrollBar()
            position = bar.value()
            self._render()
            bar.setValue(position)

    def fit(self, width, available):
        bar = self.verticalScrollBar()
        follow = bar.value() == bar.maximum()
        # 预留滚动条宽度。否则长记录再次布局时会有一列文字藏到滚动条下。
        self.document().setTextWidth(width - bar.sizeHint().width())
        content = int(self.document().size().height()) + 4
        self.setFixedHeight(min(self.MAX_HEIGHT, content, max(32, available)))
        if follow:
            self._tail.start(0)

    def _scroll_to_latest(self):
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _render(self):
        c = self.colors
        rows = []
        for role, text, sticker in self.entries:
            body = html.escape(text).replace("\n", "<br>")
            if role == "user":
                rows.append(f'<p style="margin:0 0 8px 0"><span style="color:{c.secondary}">你'
                            f'&nbsp;&nbsp;{body}</span></p>')
            elif role == "tool":
                rows.append(f'<p style="margin:0 0 8px 0;font-size:12px;color:{c.secondary}">{body}</p>')
            elif role == "error":
                rows.append(f'<p style="margin:0 0 8px 0;color:{c.error}">没有收到回复：{body}</p>')
            else:
                image = sticker_html(sticker)
                if image:
                    body += "&nbsp;&nbsp;" + image
                rows.append(f'<p style="margin:0 0 8px 0"><span style="color:{c.name_accent};font-weight:600">'
                            f'{html.escape(role)}</span>&nbsp;&nbsp;<span style="color:{c.text}">{body}</span></p>')
        self._markup = "".join(rows)
        self.setHtml(self._markup)
