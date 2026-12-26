"""桌宠动画的加载与逐帧播放。

素材有两种来源：
- 高清精灵图：Others/tools/spine_render 从 Spine 骨骼渲染出的 PNG 图集 + animations.json，
  带完整 alpha、统一的脚底锚点和地面线；
- GIF：旧素材或只有 GIF 的动作，读取全部帧后按不透明区域估算脚底锚点。

两者都转换成 SpriteClip（帧图 + 在画布中的偏移 + 锚点），由 SpritePlayer 计时播放。
SpritePlayer 提供 QMovie 的常用接口（start/stop/frameChanged/finished/error/isValid），
桌宠窗口自己负责绘制，避免 QLabel 缩放导致的高分屏模糊和每帧翻转的额外开销。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QObject, QPointF, QRect, QSize, QTimer, pyqtSignal
from PyQt6.QtGui import QImage, QImageReader

# GIF 素材的“每骨骼单位像素数”。旧 GIF 按 0.5 倍显示时角色约 128 像素高，
# 与精灵图在默认缩放下的大小一致，取 0.88 让两类素材混用时角色不忽大忽小。
GIF_PIXELS_PER_UNIT = 0.88


@dataclass
class SpriteFrame:
    image: QImage
    # 该帧在完整画布中的左上角位置（图集里的帧已裁掉透明边）。
    x: int
    y: int


@dataclass
class SpriteClip:
    name: str
    fps: float
    loop: bool
    # 每骨骼单位对应的像素数；显示时统一换算，不同渲染倍率的动作大小一致。
    scale: float
    canvas: QSize
    # 脚底中心在画布中的位置（像素，y 从上往下）。
    anchor: QPointF
    frames: list[SpriteFrame] = field(default_factory=list)

    @property
    def frame_interval_ms(self) -> int:
        return max(10, int(round(1000.0 / max(1.0, self.fps))))

    def ground_margin(self, units_to_px: float) -> float:
        """脚底到画布底边的逻辑像素距离；同一套精灵图的所有动作该值相同。"""
        return (self.canvas.height() - self.anchor.y()) * units_to_px / self.scale


class SpriteLibrary:
    """按需解码并缓存动作；同时最多保留 cache_limit 个动作，避免长动作常驻内存。"""

    def __init__(self, sprite_dir: Optional[Path], gif_dir: Optional[Path], cache_limit: int = 8):
        self.sprite_dir = Path(sprite_dir) if sprite_dir else None
        self.gif_dir = Path(gif_dir) if gif_dir else None
        self.cache_limit = max(1, cache_limit)
        self._manifest: dict = {}
        self._cache: dict[str, SpriteClip] = {}
        self._order: list[str] = []
        if self.sprite_dir is not None:
            manifest_path = self.sprite_dir / "animations.json"
            if manifest_path.is_file():
                try:
                    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
                    self._manifest = dict(payload.get("animations", {}))
                except (OSError, ValueError) as error:
                    print(f"读取精灵图清单失败: {error}")

    def available(self, name: str) -> bool:
        if name.casefold().endswith(".gif"):
            return self.gif_dir is not None and (self.gif_dir / name).is_file()
        return name in self._manifest

    def clip(self, name: str) -> Optional[SpriteClip]:
        cached = self._cache.get(name)
        if cached is not None:
            self._order.remove(name)
            self._order.append(name)
            return cached
        if name.casefold().endswith(".gif"):
            clip = self._load_gif(name)
        else:
            clip = self._load_sheet(name)
        if clip is None or not clip.frames:
            return None
        self._cache[name] = clip
        self._order.append(name)
        while len(self._order) > self.cache_limit:
            self._cache.pop(self._order.pop(0), None)
        return clip

    def _load_sheet(self, name: str) -> Optional[SpriteClip]:
        spec = self._manifest.get(name)
        if spec is None or self.sprite_dir is None:
            return None
        sheet = QImage(str(self.sprite_dir / spec["sheet"]))
        if sheet.isNull():
            print(f"精灵图无法读取: {spec['sheet']}")
            return None
        sheet = sheet.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        frames = [
            SpriteFrame(sheet.copy(QRect(sx, sy, w, h)), ox, oy)
            for sx, sy, w, h, ox, oy in spec["frames"]
        ]
        canvas_w, canvas_h = spec["canvas"]
        anchor_x, _ = spec["anchor"]
        # 骨骼原点不一定在脚底（基建里坐、睡的动作腿会垂到原点以下），
        # 取全部帧最低的不透明像素作为地面线，让每个动作都稳稳落在任务栏上。
        anchor_y = max(oy + h for _, _, _, h, _, oy in spec["frames"])
        return SpriteClip(
            name=name,
            fps=float(spec.get("fps", 30)),
            loop=bool(spec.get("loop", True)),
            scale=float(spec.get("scale", 1.0)),
            canvas=QSize(int(canvas_w), int(canvas_h)),
            anchor=QPointF(float(anchor_x), float(anchor_y)),
            frames=frames,
        )

    def _load_gif(self, name: str) -> Optional[SpriteClip]:
        if self.gif_dir is None:
            return None
        reader = QImageReader(str(self.gif_dir / name))
        frames: list[SpriteFrame] = []
        delays: list[int] = []
        bounds = QRect()
        while reader.canRead():
            image = reader.read()
            if image.isNull():
                break
            image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
            frames.append(SpriteFrame(image, 0, 0))
            delays.append(max(10, reader.nextImageDelay() or 50))
            bounds = bounds.united(_opaque_rect(image))
        if not frames:
            print(f"GIF 无法读取: {name}")
            return None
        canvas = frames[0].image.size()
        if bounds.isEmpty():
            bounds = QRect(0, 0, canvas.width(), canvas.height())
        average_delay = sum(delays) / len(delays)
        return SpriteClip(
            name=name,
            fps=1000.0 / average_delay,
            loop=True,
            scale=GIF_PIXELS_PER_UNIT,
            canvas=canvas,
            anchor=QPointF(bounds.center().x(), bounds.bottom() + 1),
            frames=frames,
        )


_ALPHA_MASK = bytes(alpha > 24 for alpha in range(256))


def _opaque_rect(image: QImage) -> QRect:
    """粗略估算不透明区域：按 4 像素步长扫描 alpha，足够用来定位脚底。"""
    if image.isNull():
        return QRect()
    width, height = image.width(), image.height()
    # 按行批量判断，省去每个采样点跨 Qt 边界创建 QColor 的开销。
    alpha = image.convertToFormat(QImage.Format.Format_Alpha8)
    data = alpha.constBits().asstring(alpha.sizeInBytes())
    stride = alpha.bytesPerLine()
    left, top, right, bottom = width, height, -1, -1
    for y in range(0, height, 4):
        start = y * stride
        row = data[start:start + width:4].translate(_ALPHA_MASK)
        first = row.find(b"\x01")
        if first >= 0:
            left = min(left, first * 4)
            right = max(right, row.rfind(b"\x01") * 4)
            top = min(top, y)
            bottom = y
    if right < 0:
        return QRect()
    return QRect(left, top, right - left + 1, bottom - top + 1)


class SpritePlayer(QObject):
    """逐帧播放一个 SpriteClip；接口与桌宠原先依赖的 QMovie 子集保持一致。"""

    frameChanged = pyqtSignal(int)
    finished = pyqtSignal()
    error = pyqtSignal(object)

    def __init__(self, clip: Optional[SpriteClip], loop: bool = True, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.clip = clip
        self.loop = loop
        self._frame = 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._advance)
        if clip is not None:
            self._timer.setInterval(clip.frame_interval_ms)

    # ---- QMovie 兼容接口 ----
    def isValid(self) -> bool:
        return self.clip is not None and bool(self.clip.frames)

    def lastError(self):
        return None

    def frameCount(self) -> int:
        return len(self.clip.frames) if self.clip is not None else 0

    def currentFrameNumber(self) -> int:
        return self._frame

    def start(self) -> None:
        if not self.isValid():
            return
        # 与 QMovie 一致：停止或播完后再 start 从第一帧开始。
        if not self._timer.isActive():
            self._frame = 0
            self._timer.start()
            self.frameChanged.emit(0)

    def stop(self) -> None:
        self._timer.stop()

    def is_running(self) -> bool:
        return self._timer.isActive()

    # ---- 绘制用 ----
    def current_frame(self) -> Optional[SpriteFrame]:
        clip = self.clip
        if clip is None or not clip.frames:
            return None
        return clip.frames[min(self._frame, len(clip.frames) - 1)]

    def _advance(self) -> None:
        # 停止后可能还有排队中的计时回调；单次动作播完只能发一次 finished。
        if not self._timer.isActive():
            return
        count = self.frameCount()
        if count <= 0:
            self._timer.stop()
            return
        next_frame = self._frame + 1
        if next_frame >= count:
            if not self.loop:
                self._timer.stop()
                self.finished.emit()
                return
            next_frame = 0
        self._frame = next_frame
        self.frameChanged.emit(next_frame)
