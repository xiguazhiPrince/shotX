"""窗口截图的标注窗口（普通窗口，不占满屏幕）。"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk

from .. import annotate
from ..geometry import fit_into
from ..ui.widgets import hbox, icon, keycaps, spacer, text, vbox
from .editor import AnnotationEditor
from .toolbar import Toolbar
from .texture import texture_from_pil


class WindowEditor(Gtk.Window):
    def __init__(self, application, image, *, config, on_done, on_cancel) -> None:
        super().__init__(application=application)
        self.image = image
        self.on_done = on_done
        self.on_cancel = on_cancel
        self.config = config
        self.set_title("标注窗口截图")
        self.add_css_class("window-editor")
        self.set_decorated(True)

        display = Gdk.Display.get_default()
        monitor = display.get_monitors().get_item(0) if display else None
        max_width = int(monitor.get_geometry().width * 0.82) if monitor else 1400
        max_height = int(monitor.get_geometry().height * 0.72) if monitor else 900
        width, height = fit_into(image.width, image.height, max_width, max_height)
        self.display_size = (max(320, width), max(200, height))

        self.fixed = Gtk.Fixed()
        self.fixed.set_size_request(self.display_size[0], self.display_size[1])

        self.editor = AnnotationEditor(
            image,
            self.display_size,
            color=config.annotate.color,
            width=config.annotate.width,
            opacity=config.annotate.opacity,
            font_size=config.annotate.font_size,
            on_change=self._refresh_status,
            on_status=lambda _m: None,
        )
        self.editor.entry_handler = self._place_entry
        self.fixed.put(self.editor.picture, 0, 0)
        self.fixed.put(self.editor.preview, 0, 0)

        self.toolbar = Toolbar(
            on_tool=self.editor.set_tool,
            on_color=self._set_color,
            on_width=self._set_width,
            on_opacity=self._set_opacity,
            on_undo=self._undo,
            on_redo=self._redo,
            on_pin=lambda: self._finish("pin"),
            on_copy=lambda: self._finish("copy"),
            on_save=lambda: self._finish("save"),
            on_cancel=self._cancel,
            color=config.annotate.color,
            width=config.annotate.width,
            opacity=config.annotate.opacity,
        )
        self.toolbar.set_mode("edit")
        self.editor.set_tool(self.toolbar.tool)
        self._build_shell()
        self.connect("close-request", self._on_close)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

    # ------------------------------------------------------------------
    def _build_shell(self) -> None:
        header = hbox(12, "window-editor-header")
        header.set_valign(Gtk.Align.CENTER)
        self.status_label = text("0 处标注", "caption faint")

        logo = Gtk.CenterBox()
        logo.set_size_request(30, 30)
        logo.add_css_class("icon-tile")
        logo.add_css_class("accent")
        logo.set_center_widget(icon("camera", "#1a1204", 16))
        header.append(logo)

        titles = vbox(2)
        titles.append(text("窗口截图", "small strong"))
        titles.append(text(
            f"{self.image.width} × {self.image.height} · 已冻结画面",
            "caption faint",
        ))
        header.append(titles)
        header.append(spacer())
        header.append(self.status_label)
        header.append(text("·", "caption faint"))
        header.append(keycaps("Enter"))
        header.append(text("保存", "caption faint"))
        header.append(keycaps("Esc"))
        header.append(text("取消", "caption faint"))

        stage = Gtk.Box()
        stage.add_css_class("capture-stage")
        stage.set_size_request(*self.display_size)
        stage.set_overflow(Gtk.Overflow.HIDDEN)
        stage.append(self.fixed)

        frame = Gtk.Box()
        frame.add_css_class("capture-frame")
        frame.set_halign(Gtk.Align.CENTER)
        frame.append(stage)

        toolbar_row = hbox(0)
        toolbar_row.set_halign(Gtk.Align.CENTER)
        toolbar_row.append(self.toolbar.widget)

        outer = vbox(12)
        outer.add_css_class("window-editor-root")
        outer.set_margin_top(16)
        outer.set_margin_bottom(16)
        outer.set_margin_start(20)
        outer.set_margin_end(20)
        outer.append(header)
        outer.append(frame)
        outer.append(toolbar_row)
        self.set_child(outer)

        try:
            toolbar_width = self.toolbar.widget.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
            toolbar_height = self.toolbar.widget.measure(Gtk.Orientation.VERTICAL, toolbar_width)[1]
            header_width = header.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
            header_height = header.measure(Gtk.Orientation.VERTICAL, -1)[1]
        except Exception:
            toolbar_width, toolbar_height, header_width, header_height = 700, 104, 500, 48
        window_width = max(self.display_size[0] + 52, toolbar_width + 52,
                           header_width + 52, 560)
        window_height = self.display_size[1] + header_height + toolbar_height + 110
        self.set_default_size(window_width, window_height)
        self.set_resizable(False)
        if hasattr(self, "set_maximizable"):
            self.set_maximizable(False)

    def _place_entry(self, entry: Gtk.Entry, x: float, y: float) -> None:
        self.fixed.put(entry, int(x), int(y))

    def _refresh_status(self) -> None:
        if not self.editor:
            return
        count = len(self.editor.annotations)
        self.status_label.set_text(f"{count} 处标注" if count else "未添加标注")
        self.toolbar.set_undo_state(self.editor.can_undo, self.editor.can_redo,
                                    count, len(self.editor.redo_stack))

    def _undo(self) -> None:
        self.editor.undo()
        self._refresh_status()

    def _redo(self) -> None:
        self.editor.redo()
        self._refresh_status()

    def _set_color(self, color: str) -> None:
        self.config.annotate.color = color
        self.editor.set_color(color)

    def _set_width(self, width: int) -> None:
        self.config.annotate.width = width
        self.editor.set_width(width)

    def _set_opacity(self, opacity: float) -> None:
        self.config.annotate.opacity = opacity
        self.editor.set_opacity(opacity)

    def _finish(self, action: str) -> None:
        self.editor.close_text_entry()
        image = self.editor.render()
        self.destroy()
        self.on_done(action, image)

    def _cancel(self) -> None:
        self.destroy()
        self.on_cancel()

    def _on_close(self, *_args) -> bool:
        self._cancel()
        return True

    def _on_key(self, _controller, keyval, _code, state) -> bool:
        if keyval == Gdk.KEY_Escape:
            self._cancel()
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self._finish("save")
            return True
        if state & Gdk.ModifierType.CONTROL_MASK and keyval in (Gdk.KEY_z, Gdk.KEY_Z):
            self._redo() if state & Gdk.ModifierType.SHIFT_MASK else self._undo()
            return True
        return False
