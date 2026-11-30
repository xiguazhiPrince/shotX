"""贯穿全流程的几何与数据模型。

坐标约定（很容易搞错，统一写在这里）：

- **逻辑坐标**：GTK / Gdk 报告的坐标，单位是桌面逻辑像素；
  缩放 125% 的屏幕上，逻辑 100px 对应物理 125px。
- **流像素坐标**：portal ScreenCast 送来的帧的像素坐标，
  等于该屏幕的物理分辨率（或用户选择的分辨率）。
- **屏内逻辑坐标**：以某块屏幕左上角为原点的逻辑坐标，
  覆盖层与选区都用它，避免跨屏偏移带来的麻烦。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Iterable


class CaptureMode(str, Enum):
    AREA = "area"
    SCREEN = "screen"
    WINDOW = "window"


class SourceType(int, Enum):
    MONITOR = 1
    WINDOW = 2
    VIRTUAL = 4


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    @property
    def area(self) -> int:
        return max(0, self.width) * max(0, self.height)

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.width / 2, self.y + self.height / 2)

    def is_empty(self) -> bool:
        return self.width <= 0 or self.height <= 0

    def to_tuple(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.width, self.height)

    def shifted(self, dx: int, dy: int) -> "Rect":
        return Rect(self.x + dx, self.y + dy, self.width, self.height)

    def normalized(self) -> "Rect":
        x = min(self.x, self.x + self.width)
        y = min(self.y, self.y + self.height)
        return Rect(x, y, abs(self.width), abs(self.height))

    def clamped(self, width: int, height: int) -> "Rect":
        """裁到 (0,0,width,height) 内，保持非负。"""
        left = max(0, min(self.x, width))
        top = max(0, min(self.y, height))
        right = max(left, min(self.right, width))
        bottom = max(top, min(self.bottom, height))
        return Rect(left, top, right - left, bottom - top)

    def intersect(self, other: "Rect") -> "Rect":
        left = max(self.x, other.x)
        top = max(self.y, other.y)
        right = min(self.right, other.right)
        bottom = min(self.bottom, other.bottom)
        return Rect(left, top, max(0, right - left), max(0, bottom - top))

    def contains_point(self, x: float, y: float) -> bool:
        return self.x <= x <= self.right and self.y <= y <= self.bottom

    def contains(self, other: "Rect") -> bool:
        return (
            other.x >= self.x
            and other.y >= self.y
            and other.right <= self.right
            and other.bottom <= self.bottom
        )

    def expanded(self, amount: int) -> "Rect":
        return Rect(self.x - amount, self.y - amount, self.width + 2 * amount, self.height + 2 * amount)

    @classmethod
    def from_points(cls, x1: float, y1: float, x2: float, y2: float) -> "Rect":
        left, right = sorted((x1, x2))
        top, bottom = sorted((y1, y2))
        return Rect(int(round(left)), int(round(top)), int(round(right - left)), int(round(bottom - top)))


@dataclass
class MonitorInfo:
    """一块屏幕。

    ``x/y/width/height`` 是 Gdk 的逻辑几何；``scale`` 是 125% 这类缩放。
    """

    index: int
    name: str
    x: int
    y: int
    width: int
    height: int
    scale: float = 1.0
    refresh: int = 0
    primary: bool = False
    model: str = ""

    @property
    def rect(self) -> Rect:
        return Rect(self.x, self.y, self.width, self.height)

    @property
    def label(self) -> str:
        return f"屏幕 {self.index + 1}"


@dataclass
class StreamInfo:
    """portal 返回的一条流。"""

    node_id: int
    x: int
    y: int
    width: int
    height: int
    source_type: int = int(SourceType.MONITOR)
    mapping_id: str = ""
    monitor_index: int | None = None


@dataclass
class MonitorFrame:
    """一块屏幕被抓到的静态帧。"""

    monitor: MonitorInfo
    stream: StreamInfo
    image: object  # PIL.Image.Image，避免在纯几何模块里 import PIL

    @property
    def pixel_scale(self) -> float:
        # 以实际拿到的那张图为准：portal 报的 stream 尺寸不一定是 pipewiresrc
        # 协商后的真实分辨率（125% 屏上尤其容易差 1.25 倍）。
        if self.monitor.width and getattr(self.image, "width", 0):
            return self.image.width / self.monitor.width
        return self.stream.width / self.monitor.width if self.monitor.width else 1.0

    def crop_from_local(self, rect: Rect) -> Rect:
        """屏内逻辑选区 → 该帧的像素裁剪框。"""
        monitor_width = self.monitor.width or 1
        monitor_height = self.monitor.height or 1
        image_width = getattr(self.image, "width", self.stream.width)
        image_height = getattr(self.image, "height", self.stream.height)
        sx = image_width / monitor_width
        sy = image_height / monitor_height
        return Rect(
            int(round(rect.x * sx)),
            int(round(rect.y * sy)),
            int(round(rect.width * sx)),
            int(round(rect.height * sy)),
        )


@dataclass
class Region:
    """用户选中的区域：屏幕索引 + 屏内逻辑矩形。"""

    monitor: int
    rect: Rect

    def to_dict(self) -> dict[str, int]:
        return {"monitor": self.monitor, "x": self.rect.x, "y": self.rect.y,
                "width": self.rect.width, "height": self.rect.height}

    @classmethod
    def from_dict(cls, data: dict | None) -> "Region | None":
        if not isinstance(data, dict):
            return None
        try:
            rect = Rect(int(data["x"]), int(data["y"]), int(data["width"]), int(data["height"]))
            monitor = int(data["monitor"])
        except (KeyError, TypeError, ValueError):
            return None
        if rect.width <= 0 or rect.height <= 0 or monitor < 0:
            return None
        return cls(monitor=monitor, rect=rect)


def union_rects(rects: Iterable[Rect]) -> Rect:
    items = [rect for rect in rects if not rect.is_empty()]
    if not items:
        return Rect(0, 0, 0, 0)
    left = min(rect.x for rect in items)
    top = min(rect.y for rect in items)
    right = max(rect.right for rect in items)
    bottom = max(rect.bottom for rect in items)
    return Rect(left, top, right - left, bottom - top)


def distance_point_to_rect(x: float, y: float, rect: Rect) -> float:
    dx = max(rect.x - x, 0, x - rect.right)
    dy = max(rect.y - y, 0, y - rect.bottom)
    return math.hypot(dx, dy)
