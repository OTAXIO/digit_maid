"""本机指令面板。指令草稿与聊天草稿分开，示例只填入，不自动执行。"""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QVBoxLayout

from src.domain.pet_commands import COMMAND_EXAMPLES, parse_command
from src.ui.theme import P

HELP = "选个示例，改好按 Enter · 只在本机运行"


class ChatCommands(QFrame):
    def __init__(self, companion, parent):
        super().__init__(parent)
        self.companion = companion
        self.setObjectName("command_card")
        box = QVBoxLayout(self)
        box.setContentsMargins(12, 10, 12, 10)
        box.setSpacing(8)
        examples = QHBoxLayout()
        examples.setSpacing(5)
        box.addLayout(examples)
        self.examples = {}
        for tool, label, text in COMMAND_EXAMPLES:
            if tool not in companion.local_tools:
                continue
            button = QPushButton(label, self)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(text)
            button.clicked.connect(lambda _, sample=text: self._fill(sample))
            examples.addWidget(button)
            self.examples[label] = button
        examples.addStretch(1)
        self.favorites = QPushButton("常用", self)
        self.favorites.setCursor(Qt.CursorShape.PointingHandCursor)
        self.favorites.setToolTip("在 private.yaml 的 ai.shortcuts 中添加常用指令")
        menu = QMenu(self.favorites)
        for label, text in companion.config.get("shortcuts", {}).items():
            try:
                tool, _ = parse_command(text)
            except ValueError:
                continue
            if tool in companion.local_tools:
                action = menu.addAction(label.replace("&", "&&"))
                action.triggered.connect(lambda _, sample=text: self._fill(sample))
        self.favorites.setMenu(menu)
        self.favorites.setVisible(not menu.isEmpty())
        examples.addWidget(self.favorites)
        row = QHBoxLayout()
        box.addLayout(row)
        self.editor = QLineEdit(self)
        self.editor.setAccessibleName("本机指令")
        self.editor.setPlaceholderText("输入本机指令，或点击上方示例")
        self.editor.setClearButtonEnabled(True)
        self.editor.textChanged.connect(self.refresh)
        self.editor.returnPressed.connect(self.submit)
        row.addWidget(self.editor, 1)
        self.run_button = QPushButton("执行", self)
        self.run_button.setObjectName("run")
        self.run_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.run_button.clicked.connect(self.submit)
        row.addWidget(self.run_button)
        self.hint = QLabel(self)
        self.hint.setTextFormat(Qt.TextFormat.PlainText)
        self.hint.setWordWrap(True)
        box.addWidget(self.hint)
        companion.busy_changed.connect(self.refresh)
        self.refresh()

    def _fill(self, sample):
        # 一次编辑，误点示例后仍可按 Ctrl+Z 恢复原来的草稿。
        self.editor.selectAll()
        self.editor.insert(sample)
        self.editor.setFocus()
        _, _, arg = sample.partition(" ")
        if arg:
            self.editor.setSelection(len(sample) - len(arg), len(arg))

    def refresh(self):
        busy = self.companion.is_busy
        self.run_button.setEnabled(not busy and bool(self.editor.text().strip()))
        self.hint.setText("等我说完，或点 ■ 停止回复。" if busy else HELP)

    def submit(self):
        if not self.run_button.isEnabled():
            return
        try:
            self.companion.run_local_command(self.editor.text())
        except ValueError as exc:
            self.hint.setText(str(exc))
            self.editor.setFocus()
            return
        self.editor.clear()
        if self.isVisible():
            self.editor.setFocus()

    def apply_theme(self, c):
        self.setStyleSheet(
            f"QFrame#command_card {{ background:{c.field_bg}; border:1px solid {c.field_border};"
            " border-radius:12px; }"
            f"QLabel {{ color:{c.secondary}; font-size:12px; }}"
            f"QPushButton,QLineEdit {{ background:{c.field_bg}; color:{c.text}; font-size:13px;"
            f" border:1px solid {c.field_border}; border-radius:8px; padding:5px 9px; }}"
            f"QPushButton:hover {{ background:{c.hover_bg}; }}"
            f"QLineEdit:focus {{ border-color:{c.name_accent}; }}"
            f"QPushButton#run {{ background:{P.accent}; color:white; padding:5px 14px; }}"
            f"QPushButton#run:hover {{ background:{P.accent_hover}; }}"
            f"QPushButton#run:disabled {{ background:{c.disabled_bg}; color:{c.disabled_fg}; }}"
            f"QMenu {{ background:{c.qcolor(c.card_top).name()}; color:{c.text}; padding:5px;"
            f" border:1px solid {c.field_border}; }}"
            "QMenu::item { padding:6px 16px; border-radius:5px; }"
            f"QMenu::item:selected {{ background:{c.hover_bg}; color:{c.name_accent}; }}"
        )
