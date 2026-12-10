"""选区画面：冻结的屏幕、暗化、边框、手柄、十字线。

没有 cairo 可用，所以用 GTK4 的 Gsk 快照直接画路径 —— 反而更适合 GPU 合成。
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Gdk, Graphene, Gsk, Gtk

from ..geometry import handles
from ..model import Rect

HANDLE_SIZE = 7


def _rgba(hex_color: str, alpha: float = 1.0) -> Gdk.RGBA:
    rgba = Gdk.RGBA()
    rgba.parse(hex_color)
    rgba.alpha = alpha
    return rgba


def _rect(x, y, w, h) -> Graphene.Rect:
    return Graphene.Rect().init(float(x), float(y), float(w), float(h))


class SelectionView(Gtk.Widget):
    def __init__(self, texture: Gdk.Texture, width: int, height: int) -> None:
        super().__init__()
        self._texture = texture
        self._width = width
        self._height = height
        self.selection: Rect | None = None
        self.candidate: Rect | None = None
        self.pointer: tuple[float, float] | None = None
        self.active = True
        self.editing = False
        self.snapped = False
        self.set_size_request(width, height)
        self.set_hexpand(False)
        self.set_vexpand(False)

    # -- 状态 -----------------------------------------------------------
    def set_selection(self, selection: Rect | None) -> None:
        self.selection = selection
        self.queue_draw()

    def set_candidate(self, candidate: Rect | None) -> None:
        if self.candidate == candidate:
            return
        self.candidate = candidate
        self.queue_draw()

    def set_pointer(self, x: float | None, y: float | None) -> None:
        self.pointer = None if x is None or y is None else (x, y)
        self.queue_draw()

    def set_editing(self, editing: bool) -> None:
        self.editing = editing
        self.queue_draw()

    def set_active(self, active: bool) -> None:
        self.active = active
        if not active:
            self.pointer = None
        self.queue_draw()

    # -- 绘制 -----------------------------------------------------------
    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        width, height = self._width, self._height
        snapshot.append_texture(self._texture, _rect(0, 0, width, height))

        path = Gsk.PathBuilder.new()
        path.add_rect(_rect(0, 0, width, height))
        if self.selection is not None and not self.selection.is_empty():
            path.add_rect(_rect(self.selection.x, self.selection.y,
                                self.selection.width, self.selection.height))
        snapshot.append_fill(path.to_path(), Gsk.FillRule.EVEN_ODD, _rgba("#000000", 0.56))

        if not self.active:
            return

        if self.pointer and not self.editing:
            x, y = self.pointer
            cross = Gsk.PathBuilder.new()
            cross.move_to(0, y)
            cross.line_to(width, y)
            cross.move_to(x, 0)
            cross.line_to(x, height)
            snapshot.append_stroke(cross.to_path(), Gsk.Stroke.new(1.0),
                                   _rgba("#ffffff", 0.16))

        if self.selection is None and self.candidate is not None and not self.candidate.is_empty():
            candidate = Gsk.PathBuilder.new()
            candidate.add_rect(_rect(self.candidate.x, self.candidate.y,
                                     self.candidate.width, self.candidate.height))
            snapshot.append_stroke(candidate.to_path(), Gsk.Stroke.new(1.2),
                                   _rgba("#f5a524", 0.80))

        selection = self.selection
        if selection is None or selection.is_empty():
            return

        border = Gsk.PathBuilder.new()
        border.add_rect(_rect(selection.x, selection.y, selection.width, selection.height))
        snapshot.append_stroke(border.to_path(), Gsk.Stroke.new(1.4), _rgba("#f5a524", 0.95))

        if not self.editing:
            for name, (hx, hy) in handles(selection).items():
                box = _rect(hx - HANDLE_SIZE / 2, hy - HANDLE_SIZE / 2, HANDLE_SIZE, HANDLE_SIZE)
                handle_path = Gsk.PathBuilder.new()
                handle_path.add_rect(box)
                snapshot.append_fill(handle_path.to_path(), Gsk.FillRule.WINDING,
                                     _rgba("#ffffff", 0.98))
                snapshot.append_stroke(handle_path.to_path(), Gsk.Stroke.new(1.0),
                                       _rgba("#f5a524", 0.9))

        if self.snapped:
            marker = Gsk.PathBuilder.new()
            marker.add_rect(_rect(selection.right - 3, selection.y, 3, 14))
            snapshot.append_fill(marker.to_path(), Gsk.FillRule.WINDING, _rgba("#3ed598", 1.0))
