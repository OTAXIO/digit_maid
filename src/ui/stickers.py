"""只展示本地套组，回复里的字符串不能充当图片地址。"""

from PyQt6.QtGui import QPixmap

from src.core.paths import resource_path
from src.domain.companion import STICKERS


def sticker_path(key):
    if not isinstance(key, str) or key not in STICKERS:
        return None
    number, _ = STICKERS[key]
    path = resource_path("wisdel", "stickers", f"vivi-{number}.png")
    if QPixmap(str(path)).isNull():
        return None
    return path


def sticker_html(key):
    path = sticker_path(key)
    if not path:
        return ""
    return (f'<img src="{path.as_uri()}" alt="{STICKERS[key][1]}" '
            'width="44" height="45" style="vertical-align:middle">')
