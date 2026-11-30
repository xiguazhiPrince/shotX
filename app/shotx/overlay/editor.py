"""标注编辑器。

已提交的标注用 Pillow 烧进图片；正在拖拽的形状用 Gsk 实时预览。
两者共用同一套 ``annotate`` 模型，所以“看到的就是导出的”。
"""

from __future__ import annotations

import math
import secrets
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Gdk, Graphene, Gsk, Gtk

from .. import annotate, imageio
from ..model import Rect
from .texture import texture_from_pil


def _rgba(hex_color: str, alpha: float = 1.0) -> Gdk.RGBA:
    rgba = Gdk.RGBA()
    rgba.parse(hex_color)
    rgba.alpha = alpha
    return rgba


class PreviewView(Gtk.Widget):
    """只画“正在拖拽的那一笔”。"""

    def __init__(self) -> None:
        super().__init__()
        self.shape: dict | None = None
        self.scale = 1.0
        self.base = None
        self._mosaic_key = None
        self._mosaic_texture = None
        self.set_hexpand(True)
        self.set_vexpand(True)

    def set_shape(self, shape: dict | None) -> None:
        self.shape = shape
        self.queue_draw()

    def set_scale(self, scale: float) -> None:
        self.scale = scale

    def set_base(self, image) -> None:
        self.base = image

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        shape = self.shape
        if not shape:
            return
        kind = shape.get("kind")
        color = shape.get("color", "#ff5f57")
        width = max(1.0, shape.get("width", 4) * self.scale)
        scale = self.scale
        alpha = shape.get("alpha", 1.0)

        if kind == "pen":
            points = shape.get("points") or []
            if len(points) < 2:
                return
            builder = Gsk.PathBuilder.new()
            builder.move_to(points[0][0] * scale, points[0][1] * scale)
            for x, y in points[1:]:
                builder.line_to(x * scale, y * scale)
            snapshot.append_stroke(builder.to_path(), Gsk.Stroke.new(width),
                                   _rgba(color, alpha))
            return

        start = shape.get("start")
        end = shape.get("end")
        if start is None or end is None:
            return
        x1, y1 = start[0] * scale, start[1] * scale
        x2, y2 = end[0] * scale, end[1] * scale
        rect = Rect(int(min(x1, x2)), int(min(y1, y2)),
                    int(abs(x2 - x1)), int(abs(y2 - y1)))

        if kind == "highlight":
            builder = Gsk.PathBuilder.new()
            builder.add_rect(Graphene.Rect().init(rect.x, rect.y, rect.width, rect.height))
            snapshot.append_fill(builder.to_path(), Gsk.FillRule.WINDING,
                                 _rgba(color, shape.get("alpha", 0.32)))
            return

        if kind == "redact":
            builder = Gsk.PathBuilder.new()
            builder.add_rect(Graphene.Rect().init(rect.x, rect.y, rect.width, rect.height))
            snapshot.append_fill(builder.to_path(), Gsk.FillRule.WINDING, _rgba(color))
            return

        if kind == "mosaic":
            # 不可逆打码：只按尺寸/盐值生成随机块，不读原图
            image_rect = Rect.from_points(
                shape["start"][0], shape["start"][1],
                shape["end"][0], shape["end"][1],
            )
            if self.base is not None:
                image_rect = image_rect.clamped(self.base.width, self.base.height)
            if not image_rect.is_empty():
                key = (image_rect.width, image_rect.height, shape.get("salt", ""))
                if key != self._mosaic_key:
                    patch = imageio.scramble_region(
                        (max(1, image_rect.width), max(1, image_rect.height)),
                        salt=shape.get("salt", ""),
                    )
                    if patch.width > 720:
                        ratio = 720 / patch.width
                        patch = patch.resize(
                            (720, max(1, int(round(patch.height * ratio)))),
                            imageio.PILImage.Resampling.NEAREST,
                        )
                    self._mosaic_texture = texture_from_pil(patch)
                    self._mosaic_key = key
                if self._mosaic_texture is not None:
                    snapshot.append_texture(
                        self._mosaic_texture,
                        Graphene.Rect().init(rect.x, rect.y, rect.width, rect.height),
                    )
                    return
            builder = Gsk.PathBuilder.new()
            builder.add_rect(Graphene.Rect().init(rect.x, rect.y, rect.width, rect.height))
            snapshot.append_fill(builder.to_path(), Gsk.FillRule.WINDING, _rgba("#0a0d12", 0.5))
            return

        if kind == "arrow":
            builder = Gsk.PathBuilder.new()
            builder.move_to(x1, y1)
            builder.line_to(x2, y2)
            snapshot.append_stroke(builder.to_path(), Gsk.Stroke.new(width), _rgba(color, alpha))
            angle = math.atan2(y2 - y1, x2 - x1)
            head = max(10.0, width * 4.2)
            spread = math.radians(26)
            points = [
                (x2, y2),
                (x2 - head * math.cos(angle - spread), y2 - head * math.sin(angle - spread)),
                (x2 - head * math.cos(angle + spread), y2 - head * math.sin(angle + spread)),
            ]
            head_path = Gsk.PathBuilder.new()
            head_path.move_to(*points[0])
            head_path.line_to(*points[1])
            head_path.line_to(*points[2])
            head_path.close()
            snapshot.append_fill(head_path.to_path(), Gsk.FillRule.WINDING, _rgba(color, alpha))
            return

        if kind == "rect":
            builder = Gsk.PathBuilder.new()
            builder.add_rect(Graphene.Rect().init(rect.x, rect.y, rect.width, rect.height))
            snapshot.append_stroke(builder.to_path(), Gsk.Stroke.new(width), _rgba(color, alpha))
            return

        if kind == "ellipse":
            builder = _ellipse_path(rect)
            snapshot.append_stroke(builder.to_path(), Gsk.Stroke.new(width), _rgba(color, alpha))
            return


def _ellipse_path(rect: Rect) -> Gsk.PathBuilder:
    cx = rect.x + rect.width / 2
    cy = rect.y + rect.height / 2
    rx = rect.width / 2
    ry = rect.height / 2
    k = 0.5522847498
    builder = Gsk.PathBuilder.new()
    builder.move_to(cx + rx, cy)
    builder.cubic_to(cx + rx, cy + ry * k, cx + rx * k, cy + ry, cx, cy + ry)
    builder.cubic_to(cx - rx * k, cy + ry, cx - rx, cy + ry * k, cx - rx, cy)
    builder.cubic_to(cx - rx, cy - ry * k, cx - rx * k, cy - ry, cx, cy - ry)
    builder.cubic_to(cx + rx * k, cy - ry, cx + rx, cy - ry * k, cx + rx, cy)
    builder.close()
    return builder


class AnnotationEditor:
    def __init__(self, base_image, display_size: tuple[int, int], *,
                 color: str, width: int, opacity: float, font_size: int,
                 on_change: Callable[[], None], on_status: Callable[[str], None]) -> None:
        self.base = base_image
        self.display_width, self.display_height = display_size
        self.pixel_scale = base_image.width / display_size[0] if display_size[0] else 1.0
        self.display_scale = 1.0 / self.pixel_scale
        self.color = color
        self.width = width
        self.opacity = opacity
        self.font_size = font_size
        self.tool = "pen"
        self.annotations: list = []
        self.redo_stack: list = []
        self.on_change = on_change
        self.on_status = on_status

        self.picture = Gtk.Picture()
        self.picture.set_content_fit(Gtk.ContentFit.FILL)
        self.picture.set_size_request(display_size[0], display_size[1])
        self.picture.set_can_shrink(True)
        self._set_picture(self.base)

        self.preview = PreviewView()
        self.preview.set_size_request(display_size[0], display_size[1])
        self.preview.set_scale(self.display_scale)
        self.preview.set_base(self.base)
        self.preview.set_cursor(Gdk.Cursor.new_from_name("crosshair", None))

        self.dragging = False
        self.shape: dict | None = None
        self._last_display: tuple[float, float] | None = None
        self._drag = Gtk.GestureDrag()
        self._drag.set_button(1)
        self._drag.connect("drag-begin", self._on_drag_begin)
        self._drag.connect("drag-update", self._on_drag_update)
        self._drag.connect("drag-end", self._on_drag_end)
        self.preview.add_controller(self._drag)

        self._motion = Gtk.EventControllerMotion()
        self._motion.connect("motion", self._on_motion)
        self.preview.add_controller(self._motion)

        self._click = Gtk.GestureClick()
        self._click.set_button(1)
        self._click.connect("released", self._on_click_released)
        self.preview.add_controller(self._click)

        self.entry: Gtk.Entry | None = None
        self.entry_handler: Callable[[], None] | None = None

    # -- 显示 -----------------------------------------------------------
    def _set_picture(self, image) -> None:
        self.picture.set_paintable(texture_from_pil(image))

    def render(self):
        return annotate.render(self.base, self.annotations)

    def refresh_picture(self) -> None:
        rendered = self.render()
        self._set_picture(rendered)
        # 实时预览也要基于“已经烧进旧标注”的图，马赛克才和最终结果一致
        self.preview.set_base(rendered)

    def widget_set(self):
        return self.picture, self.preview

    # -- 工具 -----------------------------------------------------------
    def set_tool(self, tool: str) -> None:
        self.tool = tool
        labels = {"": "未选择工具", "pen": "画线", "arrow": "箭头", "rect": "矩形",
                  "ellipse": "椭圆", "text": "文字",
                  "mosaic": "打码（不可逆随机块）",
                  "redact": "实心遮挡", "highlight": "高亮"}
        self.on_status(f"工具：{labels.get(tool, tool)}")
        if tool == "text":
            self.preview.set_cursor(Gdk.Cursor.new_from_name("text", None))
        elif tool == "":
            self.preview.set_cursor(Gdk.Cursor.new_from_name("default", None))
        else:
            self.preview.set_cursor(Gdk.Cursor.new_from_name("crosshair", None))

    def set_color(self, color: str) -> None:
        self.color = color

    def set_width(self, width: int) -> None:
        self.width = width

    def set_opacity(self, opacity: float) -> None:
        self.opacity = opacity

    # -- 坐标 -----------------------------------------------------------
    def _to_image(self, x: float, y: float) -> tuple[float, float]:
        return (x * self.pixel_scale, y * self.pixel_scale)

    # -- 拖拽 -----------------------------------------------------------
    def _on_drag_begin(self, _gesture, start_x, start_y) -> None:
        if self.tool in ("", "text"):
            return
        self.dragging = True
        ix, iy = self._to_image(start_x, start_y)
        self._last_display = (start_x, start_y)
        base_width = max(1, round(self.width * self.pixel_scale))
        if self.tool == "pen":
            self.shape = {"kind": "pen", "points": [(ix, iy)], "color": self.color,
                          "width": base_width}
        else:
            self.shape = {
                "kind": self.tool, "start": (ix, iy), "end": (ix, iy),
                "color": self.color, "width": base_width,
                "alpha": self.opacity if self.tool == "highlight" else 1.0,
                "salt": secrets.token_hex(8) if self.tool == "mosaic" else "",
            }
        self.preview.set_shape(self.shape)

    def _on_motion(self, _controller, x, y) -> None:
        if not self.dragging or self.tool != "pen" or not self.shape:
            return
        ix, iy = self._to_image(x, y)
        points = self.shape.setdefault("points", [])
        if not points or (abs(points[-1][0] - ix) + abs(points[-1][1] - iy)) > 1.5:
            points.append((ix, iy))
            self.preview.set_shape(self.shape)

    def _on_drag_update(self, _gesture, offset_x, offset_y) -> None:
        if not self.shape or self._last_display is None:
            return
        if self.tool == "pen":
            return
        start_x, start_y = self._last_display
        ix, iy = self._to_image(start_x + offset_x, start_y + offset_y)
        self.shape["end"] = (ix, iy)
        self.preview.set_shape(self.shape)

    def _on_drag_end(self, _gesture, offset_x, offset_y) -> None:
        self.dragging = False
        shape = self.shape
        self.shape = None
        self.preview.set_shape(None)
        if not shape:
            return
        annotation = self._build_annotation(shape)
        if annotation is None:
            return
        self.annotations.append(annotation)
        self.redo_stack.clear()
        self.refresh_picture()
        self.on_change()

    def _build_annotation(self, shape: dict):
        kind = shape.get("kind")
        scale = self.pixel_scale
        if kind == "pen":
            points = shape.get("points") or []
            if len(points) < 2:
                return None
            return annotate.PenStroke(points, shape["color"], max(1, int(shape["width"])))
        start = shape.get("start")
        end = shape.get("end")
        if start is None or end is None:
            return None
        rect = Rect.from_points(start[0], start[1], end[0], end[1])
        if rect.width < 2 and rect.height < 2:
            return None
        width = max(1, int(shape["width"]))
        if kind == "arrow":
            return annotate.Arrow(start, end, shape["color"], width)
        if kind == "rect":
            return annotate.RectShape(rect, shape["color"], width)
        if kind == "ellipse":
            return annotate.EllipseShape(rect, shape["color"], width)
        if kind == "mosaic":
            return annotate.Mosaic(rect, salt=shape.get("salt", ""))
        if kind == "redact":
            return annotate.Mosaic(rect, solid=True, color=shape.get("color", "#000000"))
        if kind == "highlight":
            return annotate.Highlight(rect, shape["color"], self.opacity)
        return None

    # -- 文字 -----------------------------------------------------------
    def _on_click_released(self, _gesture, n_press, x, y) -> None:
        if self.tool != "text" or self.dragging:
            return
        self._open_text_entry(x, y)

    def _open_text_entry(self, x: float, y: float) -> None:
        self.close_text_entry()
        entry = Gtk.Entry()
        entry.add_css_class("annotation-entry")
        entry.set_placeholder_text("输入文字，回车确认")
        entry.set_size_request(240, -1)
        self.entry = entry
        if self.entry_handler:
            self.entry_handler(entry, x, y)

        def commit(_entry=None):
            value = entry.get_text().strip()
            self.close_text_entry()
            if not value:
                return
            ix, iy = self._to_image(x, y)
            self.annotations.append(annotate.TextShape(
                (ix, iy), value, self.color,
                max(10, int(round(self.font_size * self.pixel_scale))),
            ))
            self.redo_stack.clear()
            self.refresh_picture()
            self.on_change()

        entry.connect("activate", commit)
        key = Gtk.EventControllerKey()
        key.connect("key-pressed", lambda _c, keyval, _code, _state:
                    self._on_entry_key(keyval, commit))
        entry.add_controller(key)
        self._entry_commit = commit

    def _on_entry_key(self, keyval: int, commit) -> bool:
        if keyval == Gdk.KEY_Escape:
            self.close_text_entry()
            return True
        return False

    def close_text_entry(self) -> None:
        if self.entry is not None:
            parent = self.entry.get_parent()
            if parent is not None:
                parent.remove(self.entry)
            self.entry = None

    # -- 撤销 -----------------------------------------------------------
    def undo(self) -> None:
        if not self.annotations:
            return
        self.redo_stack.append(self.annotations.pop())
        self.refresh_picture()
        self.on_change()

    def redo(self) -> None:
        if not self.redo_stack:
            return
        self.annotations.append(self.redo_stack.pop())
        self.refresh_picture()
        self.on_change()

    @property
    def can_undo(self) -> bool:
        return bool(self.annotations)

    @property
    def can_redo(self) -> bool:
        return bool(self.redo_stack)
