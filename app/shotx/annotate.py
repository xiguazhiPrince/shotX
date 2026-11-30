"""标注模型与渲染。

坐标统统是**图片像素**；屏幕缩放由调用方在创建标注时换算好。
渲染只用 Pillow，这样导出结果与屏幕上看到的完全一致，
也不依赖本机缺失的 python3-gi-cairo。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageFont

from . import imageio
from .model import Rect

FONT_CANDIDATES = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
)


@lru_cache(maxsize=32)
def font_for(size: int) -> ImageFont.FreeTypeFont:
    for candidate in FONT_CANDIDATES:
        if Path(candidate).exists():
            try:
                return ImageFont.truetype(candidate, max(8, int(size)))
            except OSError:
                continue
    return ImageFont.load_default()


def _rgba(color: str, alpha: float = 1.0) -> tuple[int, int, int, int]:
    try:
        r, g, b = ImageColor.getrgb(color)
    except ValueError:
        r, g, b = 245, 165, 36
    return (r, g, b, max(0, min(255, int(round(alpha * 255)))))


@dataclass
class Annotation:
    def draw(self, draw: ImageDraw.ImageDraw, image: Image.Image) -> None:  # pragma: no cover
        raise NotImplementedError


@dataclass
class PenStroke(Annotation):
    points: list[tuple[float, float]]
    color: str = "#ff5f57"
    width: int = 4

    def draw(self, draw, image) -> None:
        if not self.points:
            return
        points = [(int(x), int(y)) for x, y in self.points]
        if len(points) == 1:
            x, y = points[0]
            r = max(1, self.width // 2)
            draw.ellipse((x - r, y - r, x + r, y + r), fill=_rgba(self.color))
            return
        draw.line(points, fill=_rgba(self.color), width=max(1, self.width), joint="curve")
        # 圆头，避免粗线两端出现切口
        r = max(1, self.width // 2)
        for x, y in (points[0], points[-1]):
            draw.ellipse((x - r, y - r, x + r, y + r), fill=_rgba(self.color))


@dataclass
class Arrow(Annotation):
    start: tuple[float, float]
    end: tuple[float, float]
    color: str = "#ff5f57"
    width: int = 4

    def draw(self, draw, image) -> None:
        x1, y1 = self.start
        x2, y2 = self.end
        width = max(1, self.width)
        draw.line((x1, y1, x2, y2), fill=_rgba(self.color), width=width)
        angle = math.atan2(y2 - y1, x2 - x1)
        head = max(10, width * 4.2)
        spread = math.radians(26)
        p1 = (x2 - head * math.cos(angle - spread), y2 - head * math.sin(angle - spread))
        p2 = (x2 - head * math.cos(angle + spread), y2 - head * math.sin(angle + spread))
        draw.polygon([(x2, y2), p1, p2], fill=_rgba(self.color))


@dataclass
class RectShape(Annotation):
    rect: Rect
    color: str = "#ff5f57"
    width: int = 4

    def draw(self, draw, image) -> None:
        rect = self.rect.normalized()
        draw.rectangle((rect.x, rect.y, rect.right, rect.bottom),
                       outline=_rgba(self.color), width=max(1, self.width))


@dataclass
class EllipseShape(Annotation):
    rect: Rect
    color: str = "#ff5f57"
    width: int = 4

    def draw(self, draw, image) -> None:
        rect = self.rect.normalized()
        draw.ellipse((rect.x, rect.y, rect.right, rect.bottom),
                     outline=_rgba(self.color), width=max(1, self.width))


@dataclass
class TextShape(Annotation):
    position: tuple[float, float]
    text: str
    color: str = "#ff5f57"
    size: int = 16
    bubble: bool = True

    def draw(self, draw, image) -> None:
        if not self.text.strip():
            return
        font = font_for(self.size)
        padding = max(4, int(self.size * 0.45))
        try:
            bbox = draw.textbbox((0, 0), self.text, font=font)
        except Exception:  # pragma: no cover
            bbox = (0, 0, self.size * len(self.text), self.size)
        text_w = bbox[2] - bbox[0]
        text_h = bbox[3] - bbox[1]
        x, y = self.position
        if self.bubble:
            radius = max(4, self.size // 3)
            draw.rounded_rectangle(
                (x, y, x + text_w + padding * 2, y + text_h + padding * 2),
                radius=radius, fill=_rgba(self.color),
            )
            draw.text((x + padding, y + padding - bbox[1]), self.text, font=font,
                      fill=(255, 255, 255, 255))
        else:
            draw.text((x, y - bbox[1]), self.text, font=font, fill=_rgba(self.color))


@dataclass
class Mosaic(Annotation):
    rect: Rect
    block: int | None = None
    solid: bool = False
    color: str = "#000000"
    salt: str = ""

    def draw(self, draw, image) -> None:  # 处理在 render() 里单独做
        pass

    def apply(self, image: Image.Image) -> Image.Image:
        return imageio.pixelate(image, self.rect, self.block,
                                solid=self.solid, color=self.color, salt=self.salt)


@dataclass
class Highlight(Annotation):
    rect: Rect
    color: str = "#f5a524"
    opacity: float = 0.32

    def draw(self, draw, image) -> None:
        rect = self.rect.normalized()
        radius = max(3, min(rect.width, rect.height) // 10)
        draw.rounded_rectangle(
            (rect.x, rect.y, rect.right, rect.bottom),
            radius=radius, fill=_rgba(self.color, self.opacity),
        )


def render(base: Image.Image, annotations: list[Annotation]) -> Image.Image:
    """把标注烧进图片，返回新的 RGBA 图。

    严格按列表顺序绘制：后加的遮挡必须能盖住之前的文字/线条。
    """
    if not annotations:
        return base.convert("RGBA")
    image = base.convert("RGBA")
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for annotation in annotations:
        if isinstance(annotation, Mosaic):
            # 先把此前画在 overlay 上的内容合成进底图，再应用遮挡
            image = Image.alpha_composite(image, overlay)
            overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
            draw = ImageDraw.Draw(overlay)
            region = annotation.rect.clamped(image.width, image.height)
            if not region.is_empty():
                image = annotation.apply(image)
        else:
            annotation.draw(draw, overlay)
    return Image.alpha_composite(image, overlay)


def draw_arrow_preview(draw: ImageDraw.ImageDraw, start, end, color, width) -> None:
    Arrow(start, end, color, width).draw(draw, None)
