"""屏幕、流、选区的几何换算。

这里集中处理三件容易出错的事：

1. portal 的流和 Gdk 的监视器不是一回事，需要按位置/尺寸配对。
2. 逻辑坐标与流像素坐标的换算（125% 缩放）。
3. 选区吸附、工具条自动翻边、比例约束。
"""

from __future__ import annotations

from typing import Iterable, Sequence

from .model import MonitorInfo, Rect, StreamInfo, distance_point_to_rect

MIN_SELECTION = 4


def match_streams(monitors: Sequence[MonitorInfo], streams: Sequence[StreamInfo]) -> list[StreamInfo]:
    """把 monitor 流配到 Gdk 监视器上，返回带 ``monitor_index`` 的副本。

    配对优先级：精确位置 → 最近位置 → 相同尺寸 → 顺序。
    任何情况下都保证不会把两条流配到同一块屏幕。
    """
    monitor_streams = [s for s in streams if s.source_type == 1]
    result: list[StreamInfo] = []
    available = list(monitors)
    unassigned = list(monitor_streams)

    # 1) 精确位置
    for stream in list(unassigned):
        for monitor in list(available):
            if stream.x == monitor.x and stream.y == monitor.y:
                stream.monitor_index = monitor.index
                result.append(stream)
                unassigned.remove(stream)
                available.remove(monitor)
                break

    # 2) 最近位置
    while unassigned and available:
        best = None
        for stream in unassigned:
            for monitor in available:
                distance = ((stream.x - monitor.x) ** 2 + (stream.y - monitor.y) ** 2) ** 0.5
                if best is None or distance < best[0]:
                    best = (distance, stream, monitor)
        _, stream, monitor = best
        stream.monitor_index = monitor.index
        result.append(stream)
        unassigned.remove(stream)
        available.remove(monitor)

    # 3) 剩下按顺序补齐（有些桌面不提供 position）
    for stream in unassigned:
        if available:
            monitor = available.pop(0)
            stream.monitor_index = monitor.index
        else:
            stream.monitor_index = None
        result.append(stream)

    result.sort(key=lambda item: item.monitor_index if item.monitor_index is not None else 999)
    return result


def snap_value(value: float, targets: Iterable[float], threshold: float) -> float | None:
    """返回距离最近的吸附目标（在阈值内），否则 None。"""
    best: float | None = None
    best_distance = threshold
    for target in targets:
        distance = abs(value - target)
        if distance <= best_distance:
            best = target
            best_distance = distance
    return best


def snap_rect(rect: Rect, bounds: Rect, threshold: int = 8,
              extra_x: Iterable[float] = (), extra_y: Iterable[float] = ()) -> tuple[Rect, bool, bool]:
    """把矩形贴近屏幕边缘/参考线。

    返回 ``(新矩形, 横向吸附?, 纵向吸附?)``。只吸附左/右、上/下中较近的一侧。
    """
    if rect.is_empty():
        return rect, False, False
    x_targets = [bounds.x, bounds.right, *extra_x]
    y_targets = [bounds.y, bounds.bottom, *extra_y]

    snapped_x = False
    left = snap_value(rect.x, x_targets, threshold)
    right = snap_value(rect.right, x_targets, threshold)
    new_x = rect.x
    new_w = rect.width
    if left is not None and (right is None or abs(left - rect.x) <= abs(right - rect.right)):
        new_x = int(round(left))
        new_w = rect.width + (rect.x - new_x)
        snapped_x = True
    elif right is not None:
        new_w = int(round(right)) - rect.x
        snapped_x = True

    snapped_y = False
    top = snap_value(rect.y, y_targets, threshold)
    bottom = snap_value(rect.bottom, y_targets, threshold)
    new_y = rect.y
    new_h = rect.height
    if top is not None and (bottom is None or abs(top - rect.y) <= abs(bottom - rect.bottom)):
        new_y = int(round(top))
        new_h = rect.height + (rect.y - new_y)
        snapped_y = True
    elif bottom is not None:
        new_h = int(round(bottom)) - rect.y
        snapped_y = True

    fixed = Rect(new_x, new_y, max(MIN_SELECTION, new_w), max(MIN_SELECTION, new_h))
    return fixed.clamped(bounds.width, bounds.height), snapped_x, snapped_y


def place_toolbar(selection: Rect, toolbar_size: tuple[int, int], bounds: Rect,
                  margin: int = 12) -> tuple[int, int]:
    """工具条优先放在选区下方；下方放不下就翻到上方，最后夹紧在屏幕内。"""
    width, height = toolbar_size
    x = selection.x + (selection.width - width) // 2
    y = selection.bottom + margin
    if y + height > bounds.bottom - margin:
        y = selection.y - margin - height
    y = max(bounds.y + margin, min(y, bounds.bottom - height - margin))
    x = max(bounds.x + margin, min(x, bounds.right - width - margin))
    return int(x), int(y)


def place_chip(anchor: Rect, size: tuple[int, int], bounds: Rect, gap: int = 6) -> tuple[int, int]:
    """选区上方的小尺寸标签（``740 × 440 · 100%``）。"""
    width, height = size
    x = anchor.x
    y = anchor.y - height - gap
    if y < bounds.y + 4:
        y = anchor.y + gap
    x = max(bounds.x + 4, min(x, bounds.right - width - 4))
    return int(x), int(y)


def cursor_grab_zone(x: float, y: float, rect: Rect, tolerance: int = 8) -> str:
    """返回手柄位置：nw/n/ne/e/se/s/sw/w；在内部返回 ``move``；外部返回 ``new``。"""
    if not rect.contains_point(x, y):
        for name, (hx, hy) in handles(rect).items():
            if abs(x - hx) <= tolerance and abs(y - hy) <= tolerance:
                return name
        return "new"
    near_left = abs(x - rect.x) <= tolerance
    near_right = abs(x - rect.right) <= tolerance
    near_top = abs(y - rect.y) <= tolerance
    near_bottom = abs(y - rect.bottom) <= tolerance
    if near_left and near_top:
        return "nw"
    if near_right and near_top:
        return "ne"
    if near_left and near_bottom:
        return "sw"
    if near_right and near_bottom:
        return "se"
    if near_left:
        return "w"
    if near_right:
        return "e"
    if near_top:
        return "n"
    if near_bottom:
        return "s"
    return "move"


def handles(rect: Rect) -> dict[str, tuple[float, float]]:
    cx = rect.x + rect.width / 2
    cy = rect.y + rect.height / 2
    return {
        "nw": (rect.x, rect.y),
        "n": (cx, rect.y),
        "ne": (rect.right, rect.y),
        "e": (rect.right, cy),
        "se": (rect.right, rect.bottom),
        "s": (cx, rect.bottom),
        "sw": (rect.x, rect.bottom),
        "w": (rect.x, cy),
    }


def resize_rect(rect: Rect, handle: str, dx: int, dy: int, keep_aspect: bool = False) -> Rect:
    """按手柄拖动改变矩形；保持左上角不要越界。"""
    left, top, right, bottom = rect.x, rect.y, rect.right, rect.bottom
    if "w" in handle:
        left += dx
    if "e" in handle:
        right += dx
    if "n" in handle:
        top += dy
    if "s" in handle:
        bottom += dy
    new = Rect.from_points(left, top, right, bottom)
    if keep_aspect and rect.width and rect.height:
        ratio = rect.width / rect.height
        if new.width and new.height:
            if abs(new.width - rect.width) >= abs(new.height - rect.height):
                new = Rect(new.x, new.y, new.width, max(MIN_SELECTION, int(round(new.width / ratio))))
            else:
                new = Rect(new.x, new.y, max(MIN_SELECTION, int(round(new.height * ratio))), new.height)
    return new


def fit_into(width: int, height: int, max_width: int, max_height: int) -> tuple[int, int]:
    if width <= 0 or height <= 0:
        return (0, 0)
    scale = min(max_width / width, max_height / height, 1.0)
    return (max(1, int(round(width * scale))), max(1, int(round(height * scale))))


def find_monitor_for_point(monitors: Sequence[MonitorInfo], x: float, y: float) -> MonitorInfo:
    for monitor in monitors:
        if monitor.rect.contains_point(x, y):
            return monitor
    # 指针落在屏幕缝隙/边缘时选最近的
    return min(monitors, key=lambda m: distance_point_to_rect(x, y, m.rect))
