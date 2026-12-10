"""覆盖层的顶栏、工具条、颜色盘。"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gtk

from ..config import format_binding
from ..ui import icons
from ..ui.widgets import color_box, divider, dot, hbox, icon, spacer, text, vbox

TOOLS = (
    ("pen", "画线", "pencil"),
    ("arrow", "箭头", "arrow-up-right"),
    ("rect", "矩形", "square"),
    ("ellipse", "椭圆", "circle"),
    ("text", "文字", "type"),
    ("mosaic", "打码", "grid"),
    ("redact", "遮挡", "redact"),
    ("highlight", "高亮", "highlighter"),
)

COLORS = ("#000000", "#ff5f57", "#f5a524", "#ffd166", "#3ed598", "#5ca8ff", "#f2f5fa")


class TopBar:
    def __init__(self, monitors, on_mode, on_delay, on_record,
                 on_help, window_tab: bool = True, delay: int = 0) -> None:
        self.on_mode = on_mode
        self.on_delay = on_delay
        self.monitors = monitors
        self.delay = delay
        self.widget = hbox(6, "overlay-topbar")
        self.widget.set_margin_top(18)
        self.widget.set_halign(Gtk.Align.CENTER)

        self.tabs: dict[str, Gtk.Button] = {}
        tabs = [("area", "选区")]
        # 截图不需要「窗口」：点了只是关掉覆盖层去弹系统窗口选择器。
        # 录制还要用它选窗口，所以只在录制流程里保留。
        if window_tab:
            tabs.append(("window", "窗口"))
        for key, label in tabs:
            button = self._tab(label)
            button.connect("clicked", lambda _b, k=key: self.on_mode(k))
            self.tabs[key] = button
            self.widget.append(button)

        # 延时发生在「按快捷键之后、冻结画面之前」。放进覆盖层里时，
        # 它只能改下一次；菜单标题写清楚，免得以为这一次没生效。
        self.delay_group = hbox(6)
        self.delay_group.append(self._separator())
        self.delay_button = Gtk.Button()
        self.delay_button.add_css_class("tab")
        self.delay_button.set_tooltip_text("设置下一次截图的延时")
        chip = hbox(5)
        chip.append(icon("clock", "#9aa5b6", 13))
        self.delay_label = text("无延时", "caption")
        chip.append(self.delay_label)
        chip.append(icon("chevron-down", "#84909f", 11))
        self.delay_button.set_child(chip)
        self.delay_button.connect("clicked", lambda _b: self._toggle_delay_menu())
        self.delay_group.append(self.delay_button)
        self.widget.append(self.delay_group)
        self.delay_popover = self._build_delay_menu()
        self.delay_popover.set_parent(self.delay_button)

        self.widget.append(self._separator())
        self.hint = text("Enter 标注 · Esc 取消", "caption faint")
        self.widget.append(self.hint)

        self.record_group = hbox(6)
        self.record_group.append(self._separator())
        record = hbox(5)
        record.add_css_class("chip")
        record.add_css_class("danger")
        record.append(dot("#ff5f57", 6))
        record.append(text("录制", "caption"))
        record.set_cursor(Gdk.Cursor.new_from_name("pointer", None))
        gesture = Gtk.GestureClick.new()
        gesture.connect("released", lambda *_a: on_record())
        record.add_controller(gesture)
        self.record_group.append(record)
        self.widget.append(self.record_group)
        self.set_delay(delay)
        self.set_mode("area", 0)

    def _build_delay_menu(self) -> Gtk.Popover:
        popover = Gtk.Popover()
        popover.add_css_class("dark-popover")
        box = vbox(2)
        for edge in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{edge}")(6)
        box.set_size_request(190, -1)
        box.append(text("下一次截图延时", "caption faint"))
        self.delay_checks: dict[int, Gtk.Widget] = {}
        for value, label in ((0, "无延时"), (3, "3 秒"), (5, "5 秒"), (10, "10 秒")):
            button = Gtk.Button()
            button.add_css_class("flat")
            row = hbox(8)
            row.append(text(label, "small"))
            row.append(spacer())
            check = icon("check", "#f5a524", 13)
            check.set_visible(value == self.delay)
            row.append(check)
            button.set_child(row)
            button.connect("clicked", lambda _b, v=value: self._choose_delay(v))
            self.delay_checks[value] = check
            box.append(button)
        box.append(divider())
        box.append(text("选延时后退出当前画面，下次按快捷键生效", "caption faint", wrap=True))
        popover.set_child(box)
        return popover

    def _toggle_delay_menu(self) -> None:
        if self.delay_popover.get_visible():
            self.delay_popover.popdown()
        else:
            self.delay_popover.popup()

    def _choose_delay(self, value: int) -> None:
        self.delay_popover.popdown()
        self.set_delay(value)
        if self.on_delay:
            self.on_delay(value)

    def _tab(self, label: str) -> Gtk.Button:
        button = Gtk.Button()
        button.add_css_class("tab")
        button.set_child(text(label, "small"))
        return button

    def _separator(self) -> Gtk.Widget:
        line = Gtk.Box()
        line.set_size_request(1, 18)
        line.add_css_class("topbar-sep")
        return line

    def set_mode(self, mode: str, screen: int) -> None:
        for key, button in self.tabs.items():
            active = key == mode
            if active:
                button.add_css_class("active")
            else:
                button.remove_css_class("active")
        self.hint.set_text("Enter 标注 · Esc 取消" if screen >= 0 else "点击屏幕开始")

    def set_record_visible(self, visible: bool) -> None:
        self.record_group.set_visible(visible)

    def set_delay_visible(self, visible: bool) -> None:
        self.delay_group.set_visible(visible)

    def set_delay(self, seconds: int) -> None:
        self.delay = seconds
        self.delay_label.set_text("无延时" if seconds <= 0 else f"{seconds} 秒")
        for value, check in self.delay_checks.items():
            check.set_visible(value == seconds)

    def set_editing(self, editing: bool) -> None:
        self.hint.set_text("Ctrl+Z 撤销 · Enter 完成" if editing else "Enter 标注 · Esc 取消")


class Toolbar:
    def __init__(self, *, on_tool, on_color, on_width, on_opacity,
                 on_undo, on_redo, on_pin, on_copy, on_save, on_cancel,
                 color="#ff5f57", width=4, opacity=0.32) -> None:
        self.on_tool = on_tool
        self.on_color = on_color
        self.on_width = on_width
        self.on_opacity = on_opacity
        self.on_undo = on_undo
        self.on_redo = on_redo
        self.on_pin = on_pin
        self.on_copy = on_copy
        self.on_save = on_save
        self.on_cancel = on_cancel
        self.color = color
        self.width = width
        self.opacity = opacity
        self.tool = "redact"
        self.mode = "select"

        self.widget = vbox(8)
        self.widget.set_halign(Gtk.Align.CENTER)

        self.palette = hbox(6, "overlay-palette")
        self.palette.set_halign(Gtk.Align.CENTER)
        self._build_palette()
        self.widget.append(self.palette)

        self.dock = hbox(2, "overlay-dock")
        self.dock.set_halign(Gtk.Align.CENTER)
        self._build_dock()
        self.widget.append(self.dock)
        self.set_mode("select")

    # -- 颜色盘 ---------------------------------------------------------
    def _build_palette(self) -> None:
        self.color_group = hbox(6)
        self.palette.append(self.color_group)
        self.color_boxes = []
        for color in COLORS:
            wrapper = Gtk.Box()
            wrapper.set_size_request(26, 26)
            wrapper.set_valign(Gtk.Align.CENTER)
            wrapper.set_cursor(Gdk.Cursor.new_from_name("pointer", None))
            swatch = color_box(color, 20, 20, 10)
            wrapper.append(swatch)
            wrapper._color = color  # type: ignore[attr-defined]
            wrapper._swatch = swatch  # type: ignore[attr-defined]
            gesture = Gtk.GestureClick.new()
            gesture.connect("released", lambda *_a, c=color: self._pick(c))
            wrapper.add_controller(gesture)
            self.color_boxes.append(wrapper)
            self.color_group.append(wrapper)

        custom = Gtk.ColorDialogButton.new(Gtk.ColorDialog.new())
        current = Gdk.RGBA()
        current.parse(self.color)
        custom.set_rgba(current)
        custom.set_size_request(26, 26)
        custom.set_tooltip_text("自定义颜色")
        custom.connect("notify::rgba", self._pick_custom)
        self.color_group.append(custom)

        self.width_group = hbox(6)
        self.width_group.append(self._vsep())
        self.palette.append(self.width_group)

        width_box = hbox(3)
        for value in (2, 4, 6):
            button = Gtk.Button()
            button.add_css_class("tool")
            button.set_size_request(26, 24)
            line = Gtk.Box()
            line.set_size_request(14, value)
            line.add_css_class("stroke-sample")
            line.set_valign(Gtk.Align.CENTER)
            line.set_halign(Gtk.Align.CENTER)
            button.set_child(line)
            button.connect("clicked", lambda _b, v=value: self._set_width(v))
            button._value = value  # type: ignore[attr-defined]
            width_box.append(button)
        self.width_buttons = list(width_box)
        self.width_group.append(width_box)

        self.opacity_group = hbox(6)
        self.opacity_group.append(self._vsep())
        self.palette.append(self.opacity_group)

        self.opacity_button = Gtk.MenuButton()
        self.opacity_button.add_css_class("tool")
        self.opacity_button.set_child(text(f"{int(self.opacity * 100)}%", "caption"))
        popover = Gtk.Popover()
        popover.add_css_class("dark-popover")
        box = vbox(2)
        for value in (0.2, 0.35, 0.5, 0.7, 1.0):
            button = Gtk.Button(label=f"{int(value * 100)}%")
            button.add_css_class("flat")
            button.connect("clicked", lambda _b, v=value: self._set_opacity(v))
            box.append(button)
        popover.set_child(box)
        self.opacity_button.set_popover(popover)
        self.opacity_group.append(self.opacity_button)

        self._paint_selection()
        self._paint_width()

    def _vsep(self) -> Gtk.Widget:
        line = Gtk.Box()
        line.set_size_request(1, 18)
        line.add_css_class("topbar-sep")
        line.set_valign(Gtk.Align.CENTER)
        return line

    def set_color(self, color: str) -> None:
        self.color = color
        self._paint_selection()

    def _pick(self, color: str) -> None:
        self.color = color
        self._paint_selection()
        self.on_color(color)

    def _pick_custom(self, button, _pspec) -> None:
        rgba = button.get_rgba()
        color = "#{:02x}{:02x}{:02x}".format(
            int(rgba.red * 255), int(rgba.green * 255), int(rgba.blue * 255))
        self.color = color
        self._paint_selection()
        self.on_color(color)

    def _paint_selection(self) -> None:
        for wrapper in self.color_boxes:
            swatch = getattr(wrapper, "_swatch", None)
            if swatch is None:
                continue
            if getattr(wrapper, "_color", None) == self.color:
                swatch.add_css_class("color-selected")
            else:
                swatch.remove_css_class("color-selected")

    def _set_width(self, value: int) -> None:
        self.width = value
        self._paint_width()
        self.on_width(value)

    def _paint_width(self) -> None:
        for button in self.width_buttons:
            if getattr(button, "_value", None) == self.width:
                button.add_css_class("active")
            else:
                button.remove_css_class("active")

    def _set_opacity(self, value: float) -> None:
        self.opacity = value
        self.opacity_button.set_child(text(f"{int(value * 100)}%", "caption"))
        self.opacity_button.popdown()
        self.on_opacity(value)

    # -- 主工具条 -------------------------------------------------------
    def _build_dock(self) -> None:
        self.tool_buttons: dict[str, Gtk.ToggleButton] = {}
        for key, label, icon_name in TOOLS:
            button = Gtk.ToggleButton()
            button.add_css_class("tool")
            content = vbox(2)
            content.set_halign(Gtk.Align.CENTER)
            content.append(icon(icon_name, "#9aa5b6", 16))
            content.append(text(label, "caption"))
            button.set_child(content)
            button.connect("clicked", lambda _b, k=key: self._choose_tool(k))
            self.tool_buttons[key] = button
            self.dock.append(button)

        self.dock.append(self._vsep())
        self.undo_button = self._icon_button("undo", "撤销", self.on_undo)
        self.redo_button = self._icon_button("redo", "重做", self.on_redo)
        self.dock.append(self.undo_button)
        self.dock.append(self.redo_button)
        self.dock.append(self._vsep())

        self.pin_button = self._action_button("pin", "贴图", self.on_pin)
        self.copy_button = self._action_button("copy", "复制", self.on_copy)
        self.save_button = self._action_button("download", "保存", self.on_save, "accent")
        self.cancel_button = self._action_button("x", "取消", self.on_cancel)
        for button in (self.pin_button, self.copy_button, self.save_button, self.cancel_button):
            self.dock.append(button)

    def _icon_button(self, name: str, tooltip: str, callback) -> Gtk.Button:
        button = Gtk.Button()
        button.add_css_class("tool")
        button.set_child(icon(name, "#9aa5b6", 15))
        button.set_tooltip_text(tooltip)
        button.connect("clicked", lambda _b: callback())
        return button

    def _action_button(self, name: str, label: str, callback, css: str = "") -> Gtk.Button:
        button = Gtk.Button()
        for cls in css.split():
            button.add_css_class(cls)
        content = vbox(2)
        content.set_halign(Gtk.Align.CENTER)
        content.append(icon(name, "#1a1204" if "accent" in css else "#9aa5b6", 15))
        label_widget = text(label, "caption")
        content.append(label_widget)
        button.set_child(content)
        button.connect("clicked", lambda _b: callback())
        button._label = label_widget  # type: ignore[attr-defined]
        button._icon = content.get_first_child()  # type: ignore[attr-defined]
        return button

    def set_primary_label(self, label: str) -> None:
        if getattr(self.save_button, "_label", None) is not None:
            self.save_button._label.set_text(label)

    def set_record_mode(self, record: bool) -> None:
        if record:
            self.pin_button.set_visible(False)
            self.copy_button.set_visible(False)

    def set_tools_visible(self, visible: bool) -> None:
        self._tools_hidden = not visible
        for button in self.tool_buttons.values():
            button.set_visible(visible)

    def _activate_tool(self, key: str) -> None:
        self.tool = key
        self._update_palette_visibility()
        for name, button in self.tool_buttons.items():
            if name == key:
                button.set_active(True)
                button.add_css_class("active")
            else:
                button.set_active(False)
                button.remove_css_class("active")
        self.on_tool(key)

    def _choose_tool(self, key: str) -> None:
        # 再点一次当前工具 = 退出该模式
        if self.mode == "edit" and self.tool == key:
            self._deactivate_tool()
            return
        self._activate_tool(key)

    def _deactivate_tool(self) -> None:
        self.tool = ""
        for button in self.tool_buttons.values():
            button.set_active(False)
            button.remove_css_class("active")
        self._update_palette_visibility()
        if self.on_tool:
            self.on_tool("")

    def set_tool(self, key: str) -> None:
        if key in self.tool_buttons:
            self._activate_tool(key)

    def _update_palette_visibility(self) -> None:
        if self.mode != "edit":
            self.palette.set_visible(False)
            return
        tool = self.tool
        show_color = tool in ("pen", "arrow", "rect", "ellipse", "text", "redact", "highlight")
        show_width = tool in ("pen", "arrow", "rect", "ellipse")
        show_opacity = tool == "highlight"
        self.color_group.set_visible(show_color)
        self.width_group.set_visible(show_width)
        self.opacity_group.set_visible(show_opacity)
        self.palette.set_visible(show_color or show_width or show_opacity)

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self._update_palette_visibility()
        self.undo_button.set_visible(mode == "edit")
        self.redo_button.set_visible(mode == "edit")
        if getattr(self, "_tools_hidden", False):
            for button in self.tool_buttons.values():
                button.set_visible(False)
        else:
            for button in self.tool_buttons.values():
                button.set_visible(True)
        if mode == "edit":
            self._choose_tool(self.tool or "pen")
        else:
            for button in self.tool_buttons.values():
                button.set_active(False)
                button.remove_css_class("active")

    def set_undo_state(self, can_undo: bool, can_redo: bool, count: int, undo_steps: int) -> None:
        self.undo_button.set_sensitive(can_undo)
        self.redo_button.set_sensitive(can_redo)

    def set_busy(self, busy: bool) -> None:
        for button in (self.pin_button, self.copy_button, self.save_button):
            button.set_sensitive(not busy)
