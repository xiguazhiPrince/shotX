"""一组小控件，避免每个页面重复搭同样的积木。"""

from __future__ import annotations

from pathlib import Path

from typing import Callable, Iterable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango

from . import icons

_STYLE_LOADED = False
_LIGHT_ICONS = False


def set_theme_light(light: bool) -> None:
    global _LIGHT_ICONS
    _LIGHT_ICONS = bool(light)


def ui_ink() -> str:
    return "#161b23" if _LIGHT_ICONS else "#f2f5fa"


def ui_muted() -> str:
    return "#4f5a68" if _LIGHT_ICONS else "#9aa5b6"


def ui_faint() -> str:
    return "#616c7b" if _LIGHT_ICONS else "#84909f"


def ui_line() -> str:
    return "#d5dbe4" if _LIGHT_ICONS else "#2e3748"


def load_css() -> None:
    global _STYLE_LOADED
    if _STYLE_LOADED:
        return
    display = Gdk.Display.get_default()
    if display is None:
        return
    provider = Gtk.CssProvider()
    css = Path(__file__).with_name("style.css").read_bytes()
    provider.load_from_data(css)
    Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    _STYLE_LOADED = True


def text(value: str, css: str = "", *, xalign: float = 0.0, wrap: bool = False,
         ellipsize: bool = False, max_chars: int = -1) -> Gtk.Label:
    label = Gtk.Label(label=value)
    label.set_xalign(xalign)
    if css:
        for name in css.split():
            label.add_css_class(name)
    if wrap:
        label.set_wrap(True)
        label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    if ellipsize:
        label.set_ellipsize(Pango.EllipsizeMode.END)
        label.set_max_width_chars(max_chars if max_chars > 0 else 20)
    return label


def box(orientation: Gtk.Orientation = Gtk.Orientation.HORIZONTAL, spacing: int = 0,
        css: str = "") -> Gtk.Box:
    widget = Gtk.Box(orientation=orientation, spacing=spacing)
    if css:
        for name in css.split():
            widget.add_css_class(name)
    return widget


def vbox(spacing: int = 0, css: str = "") -> Gtk.Box:
    return box(Gtk.Orientation.VERTICAL, spacing, css)


def hbox(spacing: int = 0, css: str = "") -> Gtk.Box:
    return box(Gtk.Orientation.HORIZONTAL, spacing, css)


def spacer() -> Gtk.Widget:
    widget = Gtk.Box()
    widget.set_hexpand(True)
    widget.set_vexpand(False)
    return widget


def icon(name: str, color: str | None = None, size: int = 16, stroke: float = 2.0) -> Gtk.Image:
    return icons.image(name, color or ui_muted(), size, stroke)


def icon_button(name: str, tooltip: str, callback: Callable | None = None, *,
                color: str | None = None, size: int = 16, css: str = "icon") -> Gtk.Button:
    button = Gtk.Button()
    button.set_child(icon(name, color, size))
    button.add_css_class(css) if css else None
    button.set_tooltip_text(tooltip)
    if callback:
        button.connect("clicked", lambda _b: callback())
    return button


def labeled_button(label_text: str, icon_name: str | None = None, callback: Callable | None = None,
                   css: str = "") -> Gtk.Button:
    button = Gtk.Button()
    content = hbox(6)
    if icon_name:
        content.append(icon(icon_name, "#1a1204" if "accent" in css else ui_ink(), 14))
    content.append(text(label_text, "small"))
    button.set_child(content)
    if css:
        for name in css.split():
            button.add_css_class(name)
    if callback:
        button.connect("clicked", lambda _b: callback())
    return button


def chip(label_text: str, icon_name: str | None = None, kind: str = "",
         icon_color: str | None = None) -> Gtk.Widget:
    widget = hbox(6, "chip")
    if kind:
        widget.add_css_class(kind)
    if icon_name:
        widget.append(icon(icon_name, icon_color or ui_muted(), 12))
    widget.append(text(label_text, "caption"))
    return widget


def keycap(value: str) -> Gtk.Widget:
    cap = hbox(0, "keycap")
    cap.append(text(value, "mono"))
    return cap


def keycaps(binding: str) -> Gtk.Widget:
    row = hbox(5)
    if not binding:
        row.append(text("未绑定", "caption faint"))
        return row
    for part in binding.split("+"):
        shown = {"CTRL": "Ctrl", "ALT": "Alt", "SHIFT": "Shift", "LOGO": "Super"}.get(
            part.upper(), part.upper() if len(part) == 1 else part)
        row.append(keycap(shown))
    return row


def card(child: Gtk.Widget | None = None, css: str = "card", padding: int = 16,
         spacing: int = 12) -> Gtk.Box:
    container = vbox(spacing)
    for name in css.split():
        container.add_css_class(name)
    container.set_margin_start(0)
    if css.strip() in ("card", "card-soft", "action-card") and padding:
        # GTK 没有 padding 属性；用一个内部容器承担留白
        outer = vbox(0)
        for name in css.split():
            outer.add_css_class(name)
        inner = vbox(spacing)
        inner.set_margin_top(padding)
        inner.set_margin_bottom(padding)
        inner.set_margin_start(padding)
        inner.set_margin_end(padding)
        if child is not None:
            inner.append(child)
        outer.append(inner)
        outer._inner = inner  # type: ignore[attr-defined]
        return outer
    if child is not None:
        container.append(child)
    return container


def card_body(container: Gtk.Box) -> Gtk.Box:
    return getattr(container, "_inner", container)


def section_title(title: str, subtitle: str | None = None, right: Gtk.Widget | None = None) -> Gtk.Widget:
    row = hbox(12)
    column = vbox(3)
    column.append(text(title, "section"))
    if subtitle:
        column.append(text(subtitle, "caption faint", wrap=True))
    row.append(column)
    row.append(spacer())
    if right is not None:
        row.append(right)
    return row


def divider() -> Gtk.Widget:
    line = Gtk.Box()
    line.set_margin_top(2)
    line.set_margin_bottom(2)
    line.add_css_class("divider")
    line.set_size_request(-1, 1)
    return line


def switch_row(title: str, subtitle: str | None, active: bool,
               on_change: Callable[[bool], None]) -> Gtk.Widget:
    row = hbox(16)
    column = vbox(3)
    column.set_hexpand(True)
    column.append(text(title, "small strong"))
    if subtitle:
        column.append(text(subtitle, "caption faint", wrap=True))
    row.append(column)
    toggle = Gtk.Switch()
    toggle.set_active(active)
    toggle.set_valign(Gtk.Align.CENTER)
    guard = {"busy": False}

    def changed(widget, _pspec):
        if guard["busy"]:
            return
        guard["busy"] = True
        try:
            on_change(widget.get_active())
        finally:
            guard["busy"] = False

    toggle.connect("notify::active", changed)
    row.append(toggle)
    return row


def segmented(options: Iterable[tuple[str, str]], value: str,
              on_change: Callable[[str], None]) -> Gtk.Widget:
    outer = hbox(2, "segmented")
    outer.set_halign(Gtk.Align.START)
    group: Gtk.ToggleButton | None = None
    buttons: dict[str, Gtk.ToggleButton] = {}
    guard = {"busy": False}

    def clicked(button: Gtk.ToggleButton, key: str) -> None:
        if guard["busy"]:
            return
        guard["busy"] = True
        try:
            if not button.get_active():
                button.set_active(True)
                return
            for other in buttons.values():
                if other is not button:
                    other.set_active(False)
            on_change(key)
        finally:
            guard["busy"] = False

    for key, label_text in options:
        button = Gtk.ToggleButton()
        button.set_child(text(label_text, "small"))
        if group is None:
            group = button
        else:
            button.set_group(group)
        button.set_active(key == value)
        button.add_css_class("seg")
        button._key = key  # type: ignore[attr-defined]
        button.connect("clicked", clicked, key)
        buttons[key] = button
        outer.append(button)
    return outer


def set_segmented_value(widget: Gtk.Widget, value: str) -> None:
    """外部状态变化时同步分段控件。"""
    for child in widget:
        if isinstance(child, Gtk.ToggleButton) and getattr(child, "_key", None) == value:
            child.set_active(True)


def clickable(widget: Gtk.Widget, callback: Callable[[], None]) -> None:
    gesture = Gtk.GestureClick.new()
    gesture.set_button(0)
    gesture.connect("released", lambda *_a: callback())
    widget.add_controller(gesture)
    widget.set_cursor(Gdk.Cursor.new_from_name("pointer", None))


_COLOR_PROVIDERS: dict[str, str] = {}
_COLOR_COUNTER = [0]


def color_box(color: str, width: int = 6, height: int = 6, radius: int = 999) -> Gtk.Widget:
    """用 CSS 画一个纯色块（本机没有 python3-gi-cairo，不能用 DrawingArea）。"""
    key = f"{color}-{radius}"
    class_name = _COLOR_PROVIDERS.get(key)
    if class_name is None:
        _COLOR_COUNTER[0] += 1
        class_name = f"color-block-{_COLOR_COUNTER[0]}"
        _COLOR_PROVIDERS[key] = class_name
        provider = Gtk.CssProvider()
        provider.load_from_data(
            f".{class_name} {{ background-color: {color}; border-radius: {radius}px; }}".encode()
        )
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1
            )
    widget = Gtk.Box()
    widget.add_css_class(class_name)
    widget.set_size_request(width, height)
    widget.set_valign(Gtk.Align.CENTER)
    return widget


def dot(color: str, size: int = 6) -> Gtk.Widget:
    return color_box(color, size, size, size // 2)


def hex_rgba(value: str, alpha: float = 1.0) -> tuple[float, float, float, float]:
    value = value.lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    try:
        r = int(value[0:2], 16) / 255
        g = int(value[2:4], 16) / 255
        b = int(value[4:6], 16) / 255
    except (ValueError, IndexError):
        r = g = b = 1.0
    return (r, g, b, alpha)


class ScrollBox(Gtk.ScrolledWindow):
    """带 append 的滚动页，省去每页都拿内部 Box。"""

    def __init__(self, content: Gtk.Widget) -> None:
        super().__init__()
        self._content = content
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        # 覆盖式滚动条：不占内容宽度，平时淡化，悬停/滚动时浮现
        self.set_overlay_scrolling(True)
        self.set_child(content)
        self.set_vexpand(True)

    def append(self, widget: Gtk.Widget) -> None:
        self._content.append(widget)

    @property
    def content(self) -> Gtk.Widget:
        return self._content


def scrolled(child: Gtk.Widget) -> ScrollBox:
    return ScrollBox(child)


class Toast:
    """浮在内容底部的轻提示。"""

    def __init__(self, overlay: Gtk.Overlay) -> None:
        self.overlay = overlay
        self.revealer = Gtk.Revealer()
        self.revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
        self.revealer.set_transition_duration(180)
        self.revealer.set_halign(Gtk.Align.CENTER)
        self.revealer.set_valign(Gtk.Align.END)
        self.revealer.set_margin_bottom(24)
        self.box = hbox(10, "toast")
        self.label = text("", "small")
        self.action_button: Gtk.Button | None = None
        self.box.append(self.label)
        self.revealer.set_child(self.box)
        overlay.add_overlay(self.revealer)
        self._timeout = 0

    def show(self, message: str, *, action_label: str | None = None,
             action: Callable[[], None] | None = None, timeout: int = 4) -> None:
        self.label.set_text(message)
        if self.action_button is not None:
            self.box.remove(self.action_button)
            self.action_button = None
        if action_label and action:
            button = Gtk.Button(label=action_label)
            button.add_css_class("ghost")
            button.connect("clicked", lambda _b: (action(), self.hide()))
            self.action_button = button
            self.box.append(button)
        self.revealer.set_reveal_child(True)
        if self._timeout:
            GLib.source_remove(self._timeout)
        self._timeout = GLib.timeout_add_seconds(timeout, self._auto_hide)

    def _auto_hide(self) -> bool:
        self._timeout = 0
        self.hide()
        return False

    def hide(self) -> None:
        self.revealer.set_reveal_child(False)


class PageHeader:
    """每页统一的标题区：标题 + 说明 + 右侧操作。"""

    def __init__(self, title: str, subtitle: str = "", right: Gtk.Widget | None = None) -> None:
        self.widget = hbox(16)
        self.widget.set_vexpand(False)
        left = vbox(5)
        left.set_hexpand(True)
        left.append(text(title, "headline"))
        if subtitle:
            left.append(text(subtitle, "caption dim", wrap=True))
        self.widget.append(left)
        if right is not None:
            self.widget.append(right)
