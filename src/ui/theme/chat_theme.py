"""对话输入条和对话气泡共用的深色／浅色配色，可在输入条上一键切换并记住选择。"""

from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import QSettings
from PyQt6.QtGui import QColor

from . import P

SETTINGS_KEY = "ui/chat_theme"
DEFAULT_THEME = "dark"


@dataclass(frozen=True)
class ChatColors:
    name: str
    switch_icon: str  # 切换按钮画的图标：深色时显示 sun（切到浅色），浅色时显示 moon
    card_top: tuple[int, int, int, int]
    card_bottom: tuple[int, int, int, int]
    border: tuple[int, int, int, int]
    shadow: int  # 投影最深一层的不透明度
    text: str
    secondary: str
    faint: str
    name_accent: str
    error: str
    field_bg: str
    field_border: str
    scroll_handle: str
    hover_bg: str
    disabled_bg: str
    disabled_fg: str

    def qcolor(self, rgba):
        return QColor(*rgba)


THEMES = {
    "dark": ChatColors(
        name="dark", switch_icon="sun",
        card_top=(50, 46, 53, 246), card_bottom=(30, 28, 33, 246), border=(255, 255, 255, 28), shadow=40,
        text="#F4F1EE", secondary="#BDB6B3", faint="#7E7779", name_accent="#E26A7D", error="#E9B35E",
        field_bg="rgba(255,255,255,0.06)", field_border="rgba(255,255,255,0.10)",
        scroll_handle="rgba(255,255,255,0.18)", hover_bg="rgba(255,255,255,0.08)",
        disabled_bg="rgba(255,255,255,0.12)", disabled_fg="rgba(255,255,255,0.35)",
    ),
    "light": ChatColors(
        name="light", switch_icon="moon",
        card_top=(255, 253, 251, 250), card_bottom=(246, 241, 238, 250), border=(60, 40, 45, 30), shadow=26,
        text="#2A2427", secondary="#5F575A", faint="#9A9194", name_accent=P.accent, error="#A8631B",
        field_bg="rgba(60,40,45,0.04)", field_border="rgba(60,40,45,0.12)",
        scroll_handle="rgba(60,40,45,0.22)", hover_bg="rgba(60,40,45,0.07)",
        disabled_bg="rgba(60,40,45,0.10)", disabled_fg="rgba(60,40,45,0.35)",
    ),
}

_current = None


def _settings():
    return QSettings("DigitMaid", "DigitMaid")


def current_theme_name():
    global _current
    if _current is None:
        value = str(_settings().value(SETTINGS_KEY, DEFAULT_THEME))
        _current = value if value in THEMES else DEFAULT_THEME
    return _current


def chat_colors():
    return THEMES[current_theme_name()]


def set_theme(name):
    global _current
    if name not in THEMES:
        raise ValueError(f"unknown chat theme: {name}")
    _current = name
    settings = _settings()
    settings.setValue(SETTINGS_KEY, name)
    settings.sync()
    return THEMES[name]


def toggle_theme():
    return set_theme("light" if current_theme_name() == "dark" else "dark")
