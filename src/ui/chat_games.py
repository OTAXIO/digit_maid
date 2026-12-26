"""聊天窗口内的本地游戏。独立的数字输入框不改聊天草稿。"""

from PyQt6.QtCore import QPointF, QRegularExpression, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen, QPixmap, QRegularExpressionValidator
from PyQt6.QtWidgets import QButtonGroup, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from src.domain.pet_games import HANDS
from src.ui.stickers import sticker_path
from src.ui.theme import P


class _NumberTrack(QWidget):
    """标出 1 到 100 中仍有可能的部分。点选或拖动只填入候选值。"""

    picked = pyqtSignal(str)
    PAD = 6

    def __init__(self, number, parent):
        super().__init__(parent)
        self.number = number
        self.low, self.high = 1, 100
        self.setFixedHeight(18)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("点击或拖动选数字，按 Enter 再猜")
        self.picked.connect(number.setText)
        number.textChanged.connect(self.update)

    def set_bounds(self, low, high):
        self.low, self.high = low, high
        self.setAccessibleName(f"猜数字，当前可选范围 {low} 到 {high}")
        self.update()

    def _step(self):
        return max(1, self.width() - 2 * self.PAD) / 99

    def _pick(self, x):
        value = 1 + round((x - self.PAD) / self._step())
        self.picked.emit(str(max(self.low, min(self.high, value))))
        self.number.setFocus()
        self.number.selectAll()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pick(event.position().x())
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._pick(event.position().x())
        else:
            super().mouseMoveEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        step = self._step()
        y = self.height() / 2

        def point(n):
            return QPointF(self.PAD + (n - 1) * step, y)

        quiet = QColor(self.colors.secondary)
        quiet.setAlpha(60)
        accent = QColor(self.colors.name_accent)
        p.setPen(QPen(quiet, 4, cap=Qt.PenCapStyle.RoundCap))
        p.drawLine(point(1), point(100))
        p.setPen(QPen(accent, 4, cap=Qt.PenCapStyle.RoundCap))
        p.drawLine(point(self.low), point(self.high))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(accent)
        for value in (self.low, self.high):
            p.drawEllipse(point(value), 3.5, 3.5)
        text = self.number.text()
        if text.isdecimal() and self.low <= int(text) <= self.high:
            p.setPen(QPen(accent, 2))
            p.setBrush(QColor(self.colors.text))
            p.drawEllipse(point(int(text)), 5, 5)


class ChatGames(QFrame):
    def __init__(self, companion, parent):
        super().__init__(parent)
        self.companion = companion
        self.games = companion.games
        self.setObjectName("game_card")
        box = QVBoxLayout(self)
        box.setContentsMargins(12, 10, 12, 10)
        box.setSpacing(8)
        header = QHBoxLayout()
        header.setSpacing(4)
        box.addLayout(header)
        self.tabs = QButtonGroup(self)
        self.guess_tab = self._button(header, "猜数字", lambda: self.select("guess"))
        self.rps_tab = self._button(header, "猜拳", lambda: self.select("rps"))
        for tab in (self.guess_tab, self.rps_tab):
            tab.setCheckable(True)
            self.tabs.addButton(tab)
        self.status = QLabel(self)
        self.status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.status, 1)

        row = QHBoxLayout()
        row.setSpacing(7)
        box.addLayout(row)
        self.face = QLabel(self)
        self.face.setFixedSize(40, 41)
        self.face.setScaledContents(True)
        row.addWidget(self.face)
        self.hint = QLabel(self)
        self.hint.setWordWrap(True)
        self.hint.setTextFormat(Qt.TextFormat.PlainText)
        row.addWidget(self.hint, 1)
        self.start_button = self._button(row, "开始挑战", lambda: self._guess("start"))
        self.number = QLineEdit(self)
        self.number.setAccessibleName("猜一个数字")
        # 越界也能回车，以便告诉玩家不扣次数。粘贴长数字时不能把前 3 位当作猜测。
        pattern = QRegularExpression("[0-9０-９]{0,3}")
        self.number.setValidator(QRegularExpressionValidator(pattern, self.number))
        self.number.setFixedWidth(68)
        self.number.setPlaceholderText("数字")
        self.number.returnPressed.connect(self._submit_number)
        row.addWidget(self.number)
        self.guess_button = self._button(row, "猜！", self._submit_number)
        self.give_up_button = self._button(row, "认输", lambda: self._guess("give_up"))
        self.give_up_button.setToolTip("结束这局，揭晓答案")
        self.guess_button.setProperty("primary", True)
        self.start_button.setProperty("primary", True)
        self.hand_buttons = {hand: self._button(row, hand, lambda _, h=hand: self._duel(h)) for hand in HANDS}
        self.track = _NumberTrack(self.number, self)
        box.insertWidget(1, self.track)
        self.number.textChanged.connect(self._sync_guess)
        companion.busy_changed.connect(self.refresh)
        self.select(self.games.last_game or "guess")

    def _button(self, row, name, callback):
        button = QPushButton(name, self)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(callback)
        row.addWidget(button)
        return button

    def select(self, game):
        (self.rps_tab if game == "rps" else self.guess_tab).setChecked(True)
        self.refresh()
        if self.number.isVisible() and self.number.isEnabled():
            self.number.setFocus()

    def _guess(self, operation, number=None):
        if self.companion.play_local_game({"game": "guess", "operation": operation, "number": number}):
            self.number.clear()
            if self.games.round.active:
                self.number.setFocus()

    def _submit_number(self):
        if self.number.text().isdecimal():
            self.submit_number(int(self.number.text()))

    def submit_number(self, number):
        self._guess("guess", number)

    def _duel(self, hand):
        self.companion.play_local_game({"game": "rps", "hand": hand})

    def _sync_guess(self):
        self.guess_button.setEnabled(not self.companion.is_busy and self.number.text().isdecimal())

    def refresh(self):
        session = self.games.round
        duel = self.rps_tab.isChecked()
        running = not duel and session.active
        busy = self.companion.is_busy
        self.start_button.setVisible(not duel and not running)
        self.start_button.setEnabled(not busy)
        self.track.setVisible(running)
        self.track.setEnabled(not busy)
        if running:
            self.track.set_bounds(session.low, session.high)
        elif not session.active:
            self.number.clear()
        for widget in (self.number, self.guess_button, self.give_up_button):
            widget.setVisible(running)
            widget.setEnabled(not busy)
        self._sync_guess()
        for button in self.hand_buttons.values():
            button.setVisible(duel)
            button.setEnabled(not busy)
        if duel:
            self.status.setText(self.games.score())
            hands = self.games.duel_hands
            self.hint.setText(f"你出{hands[0]} · 我出{hands[1]}" if hands else "这回你先出。")
            key = {"win": "angry", "loss": "smug", "draw": "proud"}.get(self.games.last_outcome, "smug")
        elif running:
            self.status.setText(f"{session.low}～{session.high}   ·   剩 {session.remaining} 次")
            self.hint.setText(session.hint or "点刻度选数，或直接输入")
            key = "sweat" if session.high - session.low < 10 else "smug"
        else:
            self.status.setText(f"最佳 {self.games.best} 次" if self.games.best else "1～100   ·   7 次机会")
            self.hint.setText(session.outcome or "七次机会，找出我藏的数字。")
            self.start_button.setText("再来一局" if session.outcome else "开始挑战")
            key = "laugh" if session.won else "proud"
        path = sticker_path(key) if self.companion.stickers else None
        self.face.setVisible(bool(path))
        if path:
            self.face.setPixmap(QPixmap(str(path)))

    def apply_theme(self, c):
        self.track.colors = c
        self.track.update()
        self.setStyleSheet(
            f"QFrame#game_card {{ background:{c.field_bg}; border:1px solid {c.field_border}; border-radius:12px; }}"
            f"QLabel {{ font-size:13px; color:{c.text}; background:transparent; }}"
            f"QPushButton, QLineEdit {{ background:{c.field_bg}; color:{c.text}; font-size:13px;"
            f" border:1px solid {c.field_border}; border-radius:8px; padding:5px 9px; }}"
            f"QPushButton:hover {{ background:{c.hover_bg}; }}"
            f"QPushButton:checked, QLineEdit:focus {{ border-color:{c.name_accent}; color:{c.name_accent}; }}"
            f"QPushButton[primary=true] {{ color:white; background:{P.accent}; border-color:transparent; }}"
            f"QPushButton[primary=true]:hover {{ background:{P.accent_hover}; }}"
            f"QPushButton:disabled {{ color:{c.disabled_fg}; background:{c.disabled_bg}; }}"
        )
        self.status.setStyleSheet(f"color:{c.secondary};font-size:12px;")
