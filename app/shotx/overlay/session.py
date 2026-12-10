"""覆盖层会话：每块屏幕一个全屏窗口，管理选区与标注。"""

from __future__ import annotations

import time
from functools import lru_cache
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

from ..geometry import (
    cursor_grab_zone,
    place_toolbar,
    resize_rect,
    snap_rect,
)
from ..log import get_logger
from ..model import MonitorFrame, Rect
from ..ui.widgets import hbox, text
from .editor import AnnotationEditor
from .loupe import LOUPE_SIZE, loupe_readout, make_loupe
from .selection_view import SelectionView
from .texture import texture_from_pil
from .toolbar import Toolbar, TopBar
from .picker import WindowPicker

log = get_logger("overlay")

MIN_SIZE = 8
OVERLAY_TITLE = "shotx-selection-overlay"


@lru_cache(maxsize=64)
def _app_display_name(app_id: str) -> str:
    if not app_id:
        return "窗口"
    try:
        info = Gio.DesktopAppInfo.new(f"{app_id}.desktop")
    except Exception:
        info = None
    if info is not None:
        return info.get_display_name() or info.get_name() or app_id
    # 有些发行版用 firefox_firefox.desktop 这类文件名，直接按 id 找不到；
    # 再按 StartupWMClass 对一次。
    try:
        entries = Gio.DesktopAppInfo.get_all()
    except Exception:
        entries = []
    wanted = app_id.lower()
    for entry in entries:
        entry_id = (entry.get_id() or "").removesuffix(".desktop")
        wm_class = (entry.get_startup_wm_class() or "").lower()
        if entry_id == app_id or wm_class == wanted:
            return entry.get_display_name() or entry.get_name() or app_id
    if "." not in app_id:
        return app_id.replace("-", " ").replace("_", " ").title()
    return app_id


class OverlaySession:
    """一次截图流程。"""

    def __init__(self, application, frames: list[MonitorFrame], *, delay: int = 0,
                 purpose: str = "capture",
                 on_finish: Callable[[object, MonitorFrame, Rect, str], None],
                 on_window_mode: Callable[[], None] | None = None,
                 on_record: Callable[[], None] | None = None,
                 on_opened: Callable[[], None] | None = None,
                 on_closed: Callable[[], None] | None = None) -> None:
        self.application = application
        self.frames = frames
        self.delay = delay
        self.purpose = purpose
        self.on_finish = on_finish
        self.preselect: dict | None = None
        self.picker = WindowPicker() if purpose == "capture" else None
        self.on_window_mode = on_window_mode
        self.on_record = on_record
        self.on_opened = on_opened
        self.on_closed = on_closed
        self.windows: list["OverlayWindow"] = []
        wanted = self._pointer_monitor_index()
        self.active_index = 0
        for index, frame in enumerate(self.frames):
            if frame.monitor.index == wanted:
                self.active_index = index
                break
        self.closed = False
        self._build()

    def _pointer_monitor_index(self) -> int:
        display = Gdk.Display.get_default()
        if display is None:
            return 0
        try:
            seat = display.get_default_seat()
            pointer = seat.get_pointer() if seat else None
            if pointer is None:
                return 0
            result = pointer.get_surface_at_position()
            surface = result[0] if isinstance(result, (tuple, list)) else result
            if surface is None:
                return 0
            monitor = display.get_monitor_at_surface(surface)
            monitors = display.get_monitors()
            for index in range(monitors.get_n_items()):
                if monitors.get_item(index) == monitor:
                    return index
        except Exception:
            return 0
        return 0

    def _build(self) -> None:
        display = Gdk.Display.get_default()
        monitors = display.get_monitors() if display else None
        for index, frame in enumerate(self.frames):
            window = OverlayWindow(self, index, frame)
            if monitors is not None and index < monitors.get_n_items():
                window.set_monitor(monitors.get_item(frame.monitor.index)
                                   if frame.monitor.index < monitors.get_n_items()
                                   else monitors.get_item(index))
            self.windows.append(window)
        self.windows[self.active_index].set_active(True)

    def preselect_region(self, data: dict | None) -> None:
        if not data:
            return
        try:
            monitor = int(data.get("monitor", 0))
            rect = Rect(int(data["x"]), int(data["y"]), int(data["width"]), int(data["height"]))
        except (KeyError, TypeError, ValueError):
            return
        if rect.is_empty():
            return
        for index, frame in enumerate(self.frames):
            if frame.monitor.index == monitor:
                self.active_index = index
                self.windows[index].apply_selection(rect)
                break

    def show(self, token: str | None = None) -> None:
        for index, window in enumerate(self.windows):
            window.present_now(index == self.active_index, token if index == self.active_index else None)
        self.windows[self.active_index].grab_focus_view()
        if self.on_opened:
            self.on_opened()

    def activate(self, index: int) -> None:
        if index < 0 or index >= len(self.windows):
            return
        if index == self.active_index:
            return
        self.windows[self.active_index].set_active(False)
        self.active_index = index
        self.windows[index].set_active(True)
        self.windows[index].present()

    def active_window(self) -> "OverlayWindow":
        return self.windows[self.active_index]

    def selection_changed(self, source: "OverlayWindow") -> None:
        """只允许一个屏幕保留选区，避免复制时另一块屏的选区被一起关掉。"""
        for window in self.windows:
            if window is not source and window.selection is not None:
                window.clear_selection()

    def finish(self, image, monitor, region: Rect, action: str) -> None:
        if self.closed:
            return
        self.close()
        self.on_finish(image, monitor, region, action)

    def request_window_mode(self) -> None:
        self.close()
        if self.on_window_mode:
            self.on_window_mode()

    def request_record(self) -> None:
        self.close()
        if self.on_record:
            self.on_record()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        for window in self.windows:
            window.destroy()
        self.windows.clear()
        if self.on_closed:
            self.on_closed()


class OverlayWindow(Gtk.Window):
    def __init__(self, session: OverlaySession, index: int, frame: MonitorFrame) -> None:
        super().__init__(application=session.application)
        self.session = session
        self.index = index
        self.frame = frame
        self.monitor = frame.monitor
        self.image = frame.image
        self.texture = texture_from_pil(self.image)
        self.selection: Rect | None = None
        self.candidate: Rect | None = None
        self.candidate_app = ""
        self.candidate_title = ""
        self.snapped = False
        self.grab_mode: str | None = None
        self.drag_origin: tuple[float, float] | None = None
        self.selection_at_drag_start: Rect | None = None
        self.editor: AnnotationEditor | None = None
        self.mode = "select"
        self._pick_source = 0
        self._pick_seq = 0
        self._drag_moved = False

        self.set_decorated(False)
        self.set_resizable(False)
        self.set_can_focus(True)
        self.set_title(OVERLAY_TITLE)
        self.add_css_class("overlay")
        self.set_default_size(self.monitor.width, self.monitor.height)

        self.fixed = Gtk.Fixed()
        self.fixed.set_size_request(self.monitor.width, self.monitor.height)
        self.set_child(self.fixed)

        self.view = SelectionView(self.texture, self.monitor.width, self.monitor.height)
        self.fixed.put(self.view, 0, 0)
        self._attach_input()

        self.topbar = TopBar(
            [f.monitor for f in session.frames],
            on_mode=self._on_mode,
            on_delay=self._on_delay,
            on_record=session.request_record,
            on_help=lambda: None,
            # 「窗口」只在录制流程里有意义；截图的顶栏不再放这个入口。
            window_tab=session.purpose == "record",
            delay=self._config().capture.delay_seconds,
        )
        self.fixed.put(self.topbar.widget, 0, 18)
        self.topbar.set_mode("area", self.monitor.index)

        self.toolbar = Toolbar(
            on_tool=self._on_tool,
            on_color=self._on_color,
            on_width=self._on_width,
            on_opacity=self._on_opacity,
            on_undo=self._on_undo,
            on_redo=self._on_redo,
            on_pin=lambda: self._export("pin"),
            on_copy=lambda: self._export("copy"),
            on_save=lambda: self._export("save"),
            on_cancel=self._cancel,
            color=self._config().annotate.color,
            width=self._config().annotate.width,
            opacity=self._config().annotate.opacity,
        )
        if session.purpose == "record":
            self.toolbar.set_tools_visible(False)
            self.toolbar.set_record_mode(True)
            self.toolbar.set_primary_label("开始录制")
            self.topbar.set_record_visible(False)
            # 录制有自己的倒计时；顶栏里的截图延时别误导人。
            self.topbar.set_delay_visible(False)
            self.topbar.hint.set_text("框选录制区域 · Enter 开始")
        self.toolbar.widget.set_visible(False)
        self.fixed.put(self.toolbar.widget, 0, 0)
        # 指针在顶部栏/工具条上时隐藏放大镜，避免挡住按钮
        for widget in (self.topbar.widget, self.toolbar.widget):
            chrome = Gtk.EventControllerMotion()
            chrome.connect("enter", lambda *_a: self._set_chrome_hover(True))
            chrome.connect("motion", lambda *_a: self._set_chrome_hover(True))
            chrome.connect("leave", lambda *_a: self._set_chrome_hover(False))
            widget.add_controller(chrome)

        self.size_chip = self._chip("")
        self.coord_chip = self._chip("")
        self.color_chip = self._chip("")
        self.status_chip = self._chip("")
        self.candidate_chip = self._chip("")
        for chip in (self.size_chip, self.coord_chip, self.color_chip,
                     self.status_chip, self.candidate_chip):
            chip.set_can_target(False)
        self.screen_label = text(f"屏幕 {self.monitor.index + 1} · {self.monitor.width} × {self.monitor.height}",
                                 "title")
        self.screen_label.set_visible(False)
        self.fixed.put(self.screen_label, 0, 0)

        self.loupe = Gtk.Picture()
        self.loupe.set_content_fit(Gtk.ContentFit.COVER)
        self.loupe.set_size_request(LOUPE_SIZE, LOUPE_SIZE)
        self.loupe.set_visible(False)
        # 放大镜只是显示层，不能截走工具条的点击/悬停事件
        self.loupe.set_can_target(False)
        self.fixed.put(self.loupe, 0, 0)

        self._key = Gtk.EventControllerKey()
        self._key.connect("key-pressed", self._on_key)
        self.add_controller(self._key)
        self._set_cursor("new")

        self._loupe_time = 0.0
        self._pointer: tuple[float, float] | None = None
        self._chrome_hover = False
        self._toolbar_rect: tuple[float, float, float, float] | None = None
        self._topbar_rect: tuple[float, float, float, float] | None = None
        self._active = False
        self._laid_out = False

    # ------------------------------------------------------------------
    def _config(self):
        return self.session.application.config.config

    def _chip(self, value: str) -> Gtk.Widget:
        widget = hbox(6, "overlay-chip")
        label_widget = text(value, "caption")
        widget.label = label_widget  # type: ignore[attr-defined]
        widget.append(label_widget)
        widget.set_visible(False)
        self.fixed.put(widget, 0, 0)
        return widget

    def apply_selection(self, rect: Rect) -> None:
        rect = rect.clamped(self.monitor.width, self.monitor.height)
        self._set_selection(rect)
        self._update_size_chip()
        self.toolbar.widget.set_visible(True)
        GLib.idle_add(self._reposition)

    def set_monitor(self, gdk_monitor) -> None:
        try:
            self.fullscreen_on_monitor(gdk_monitor)
        except Exception:
            log.exception("无法在指定屏幕全屏")

    def present_now(self, active: bool, token: str | None) -> None:
        if token:
            try:
                self.set_startup_id(token)
            except Exception:
                pass
        self.present()
        self.set_active(active)
        GLib.idle_add(self._reposition)

    def grab_focus_view(self) -> None:
        try:
            self.view.grab_focus()
        except Exception:
            pass

    def set_active(self, active: bool) -> None:
        self._active = active
        self.view.set_active(active)
        self.topbar.widget.set_visible(active)
        self.toolbar.widget.set_visible(active and self.selection is not None)
        self.screen_label.set_visible(not active)
        if not active:
            self._clear_candidate()
            self.size_chip.set_visible(False)
            self.coord_chip.set_visible(False)
            self.color_chip.set_visible(False)
            self.status_chip.set_visible(False)
            self.loupe.set_visible(False)
        else:
            GLib.idle_add(self._reposition)

    # -- 输入 -----------------------------------------------------------
    def _attach_input(self) -> None:
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        motion.connect("leave", self._on_leave)
        self.view.add_controller(motion)

        drag = Gtk.GestureDrag()
        drag.set_button(1)
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        self.view.add_controller(drag)

        click = Gtk.GestureClick()
        click.set_button(1)
        click.connect("released", self._on_click)
        self.view.add_controller(click)

        scroll = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        scroll.connect("scroll", self._on_scroll)
        self.view.add_controller(scroll)

    CURSOR_NAMES = {
        "move": "grab", "new": "crosshair",
        "nw": "nwse-resize", "se": "nwse-resize",
        "ne": "nesw-resize", "sw": "nesw-resize",
        "n": "ns-resize", "s": "ns-resize",
        "e": "ew-resize", "w": "ew-resize",
    }

    def _zone_at(self, x: float, y: float) -> str:
        return cursor_grab_zone(x, y, self.selection) if self.selection else "new"

    def _set_cursor(self, zone: str, dragging: bool = False) -> None:
        if self.mode == "edit":
            return
        name = "grabbing" if zone == "move" and dragging else self.CURSOR_NAMES.get(zone, "crosshair")
        try:
            self.view.set_cursor(Gdk.Cursor.new_from_name(name, None))
        except Exception:
            pass

    def _on_motion(self, _controller, x, y) -> None:
        if not self._active:
            self.session.activate(self.index)
        self._pointer = (x, y)
        self.view.set_pointer(x, y)
        if self.mode == "select":
            self._set_cursor(self._zone_at(x, y))
            self._update_pointer_tools(x, y)
            self._schedule_window_pick(x, y)

    def _on_leave(self, _controller) -> None:
        self._clear_candidate()
        self.view.set_pointer(None, None)

    def _overlaps_chrome(self, x: int, y: int) -> bool:
        for rect in (self._toolbar_rect, self._topbar_rect):
            if not rect:
                continue
            rx, ry, rw, rh = rect
            if x < rx + rw and x + LOUPE_SIZE > rx and y < ry + rh and y + LOUPE_SIZE > ry:
                return True
        return False

    def _set_chrome_hover(self, hover: bool) -> None:
        self._chrome_hover = hover
        if hover:
            self._clear_candidate()
            self.loupe.set_visible(False)
            self.coord_chip.set_visible(False)
            self.color_chip.set_visible(False)

    def _update_pointer_tools(self, x: float, y: float) -> None:
        ix = int(round(x * self.frame.pixel_scale))
        iy = int(round(y * self.frame.pixel_scale))
        self.coord_chip.label.set_text(f"X {int(x + self.monitor.x)} · Y {int(y + self.monitor.y)}")
        hex_color, rgb = loupe_readout(self.frame.image, ix, iy)
        self.color_chip.label.set_text(f"{hex_color} · {rgb}")

        if self._chrome_hover:
            return
        now = time.monotonic()
        if now - self._loupe_time < 0.03:
            return
        self._loupe_time = now
        try:
            loupe = make_loupe(self.frame.image, ix, iy)
            self.loupe.set_paintable(texture_from_pil(loupe))
        except Exception:
            log.exception("放大镜渲染失败")
        self.loupe.set_visible(True)
        lx = x + 28
        ly = y + 28
        if lx + LOUPE_SIZE > self.monitor.width - 8:
            lx = x - LOUPE_SIZE - 28
        if ly + LOUPE_SIZE + 22 > self.monitor.height - 8:
            ly = y - LOUPE_SIZE - 28
        lx = max(8, int(lx))
        ly = max(8, int(ly))
        if self._overlaps_chrome(lx, ly):
            self.loupe.set_visible(False)
            self.coord_chip.set_visible(False)
            self.color_chip.set_visible(False)
            return
        self.fixed.move(self.loupe, lx, ly)
        self.fixed.move(self.coord_chip, lx, ly + LOUPE_SIZE + 4)
        self.fixed.move(self.color_chip, max(8, int(lx)), max(8, int(ly + LOUPE_SIZE + 26)))
        self.coord_chip.set_visible(True)
        self.color_chip.set_visible(True)

    def _on_drag_begin(self, _gesture, x, y) -> None:
        if not self._active:
            self.session.activate(self.index)
            return
        self._drag_moved = False
        self.drag_origin = (x, y)
        zone = self._zone_at(x, y)
        self.grab_mode = zone
        self.selection_at_drag_start = self.selection
        self.loupe.set_visible(False)
        if self.mode == "edit":
            self.grab_mode = None
            return
        self._set_cursor(zone, dragging=(zone == "move"))

    def _on_drag_update(self, _gesture, ox, oy) -> None:
        if self.mode == "edit" or not self.grab_mode or self.drag_origin is None:
            return
        self._drag_moved = True
        self._clear_candidate()
        sx, sy = self.drag_origin
        if self.grab_mode == "new":
            rect = Rect.from_points(sx, sy, sx + ox, sy + oy)
        elif self.grab_mode == "move" and self.selection_at_drag_start:
            rect = self.selection_at_drag_start.shifted(int(round(ox)), int(round(oy)))
            rect = _keep_inside(rect, self.monitor.width, self.monitor.height)
        elif self.selection_at_drag_start:
            rect = resize_rect(self.selection_at_drag_start, self.grab_mode,
                               int(round(ox)), int(round(oy)))
        else:
            return
        rect = rect.clamped(self.monitor.width, self.monitor.height)
        rect, snapped_x, snapped_y = snap_rect(
            rect, Rect(0, 0, self.monitor.width, self.monitor.height), 8,
        )
        self.snapped = snapped_x or snapped_y
        self._set_selection(rect)
        self._update_size_chip()

    def _on_drag_end(self, _gesture, ox, oy) -> None:
        self.grab_mode = None
        self.drag_origin = None
        if self._pointer is not None:
            self._set_cursor(self._zone_at(*self._pointer))
        else:
            self._set_cursor("new")
        if self.selection is None:
            return
        if self.selection.width < MIN_SIZE or self.selection.height < MIN_SIZE:
            self._set_selection(None)
            self._update_size_chip()
            self.toolbar.widget.set_visible(False)
            return
        self.toolbar.widget.set_visible(True)
        self.topbar.set_mode("area", self.monitor.index)
        GLib.idle_add(self._reposition)
        self._update_size_chip()

    def _on_click(self, _gesture, n_press, x, y) -> None:
        if not self._active or self.mode == "edit":
            return
        if (n_press == 1 and not self._drag_moved and self.selection is None
                and self.candidate is not None):
            self._select_candidate()
            return
        if n_press >= 2 and self.selection and self.selection.contains_point(x, y):
            self._export("pin")

    # -- 窗口悬停识别 ---------------------------------------------------
    def _schedule_window_pick(self, x: float, y: float) -> None:
        if (self.session.picker is None or self.session.closed
                or self.mode != "select" or self.selection is not None
                or not self._active or self._chrome_hover):
            self._clear_candidate()
            return
        self._pick_seq += 1
        seq = self._pick_seq
        if self._pick_source:
            GLib.source_remove(self._pick_source)
        self._pick_source = GLib.timeout_add(
            60,
            self._pick_at,
            seq,
            int(round(self.monitor.x + x)),
            int(round(self.monitor.y + y)),
        )

    def _pick_at(self, seq: int, x: int, y: int) -> bool:
        self._pick_source = 0
        if (seq != self._pick_seq or self.session.picker is None
                or self.session.closed or self.mode != "select"
                or self.selection is not None or not self._active):
            return False
        self.session.picker.query(
            x, y, lambda rect, app, title: self._on_pick(seq, rect, app, title))
        return False

    def _on_pick(self, seq: int, rect: Rect | None, app: str, title: str) -> None:
        if (seq != self._pick_seq or self.session.picker is None
                or self.session.closed or self.mode != "select"
                or self.selection is not None or not self._active):
            return
        if rect is None:
            self._clear_candidate()
            return
        local = Rect(
            rect.x - self.monitor.x,
            rect.y - self.monitor.y,
            rect.width,
            rect.height,
        ).clamped(self.monitor.width, self.monitor.height)
        if local.width < MIN_SIZE or local.height < MIN_SIZE:
            self._clear_candidate()
            return
        self._set_candidate(local, app, title)

    def _set_candidate(self, rect: Rect, app: str, title: str) -> None:
        if self.session.picker is None or self.session.closed:
            return
        if (self.candidate is not None
                and self.candidate.to_tuple() == rect.to_tuple()
                and self.candidate_app == app
                and self.candidate_title == title):
            return
        self.candidate = rect
        self.candidate_app = app
        self.candidate_title = title
        self.view.set_candidate(rect)
        self.candidate_chip.label.set_text(self._candidate_text())
        self.candidate_chip.set_visible(self._active)
        GLib.idle_add(self._reposition)

    def _clear_candidate(self) -> None:
        if self._pick_source:
            GLib.source_remove(self._pick_source)
            self._pick_source = 0
        self._pick_seq += 1
        had_candidate = self.candidate is not None
        self.candidate = None
        self.candidate_app = ""
        self.candidate_title = ""
        self.view.set_candidate(None)
        self.candidate_chip.set_visible(False)
        if had_candidate:
            GLib.idle_add(self._reposition)

    def _candidate_text(self) -> str:
        if self.candidate is None:
            return ""
        name = _app_display_name(self.candidate_app)[:18]
        title = " ".join((self.candidate_title or "").split())
        if len(title) > 26:
            title = title[:25] + "…"
        parts = [name or "窗口"]
        if title:
            parts.append(title)
        parts.append(f"{self.candidate.width} × {self.candidate.height}")
        parts.append("单击选中")
        return " · ".join(parts)

    def _select_candidate(self) -> None:
        rect = self.candidate
        if rect is None or self.session.closed:
            return
        rect = rect.clamped(self.monitor.width, self.monitor.height)
        self._clear_candidate()
        self._set_selection(rect)
        self._update_size_chip()
        self.toolbar.widget.set_visible(True)
        self.topbar.set_mode("area", self.monitor.index)
        GLib.idle_add(self._reposition)

    def _on_scroll(self, _controller, dx, dy) -> bool:
        if self.selection is None or self.mode == "edit":
            return False
        amount = -4 if dy > 0 else 4
        center = self.selection.center
        rect = Rect(
            int(center[0] - self.selection.width / 2 - amount / 2),
            int(center[1] - self.selection.height / 2 - amount / 2),
            max(MIN_SIZE, self.selection.width + amount),
            max(MIN_SIZE, self.selection.height + amount),
        ).clamped(self.monitor.width, self.monitor.height)
        self._set_selection(rect)
        self._update_size_chip()
        GLib.idle_add(self._reposition)
        return True

    def _set_selection(self, rect: Rect | None) -> None:
        if rect is not None:
            self._clear_candidate()
        self.selection = rect
        self.view.set_selection(rect)
        self.size_chip.set_visible(rect is not None and self._active)
        if rect is not None:
            self.session.selection_changed(self)
        elif self.mode != "edit":
            self._set_cursor("new")

    def clear_selection(self) -> None:
        """另一块屏幕开始新选区时，清掉这里的旧选区。"""
        self._clear_candidate()
        if self.mode == "edit":
            self._exit_edit()
        self.selection = None
        self.view.set_selection(None)
        self.size_chip.set_visible(False)
        self.status_chip.set_visible(False)
        self.toolbar.widget.set_visible(False)
        if self.mode != "edit":
            self._set_cursor("new")

    def _update_size_chip(self) -> None:
        if self.selection is None:
            return
        selection = self.selection
        scale = self.frame.pixel_scale
        text_value = f"{int(round(selection.width * scale))} × {int(round(selection.height * scale))} · {int(round(scale * 100))}%"
        if self.snapped:
            text_value += " · 已吸附"
        self.size_chip.label.set_text(text_value)
        self.size_chip.set_visible(True)
        GLib.idle_add(self._reposition)

    # -- 键盘 -----------------------------------------------------------
    def _on_key(self, _controller, keyval, _keycode, state) -> bool:
        if not self._active:
            if keyval == Gdk.KEY_Tab:
                self.session.activate((self.index + 1) % len(self.session.windows))
                return True
            return False
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        if keyval == Gdk.KEY_Escape:
            if self.mode == "edit":
                self._exit_edit()
            elif self.selection is not None:
                self._set_selection(None)
                self.toolbar.widget.set_visible(False)
            else:
                self.session.close()
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            if self.selection is None:
                if self.candidate is not None and self.mode == "select":
                    self._select_candidate()
                    self._enter_edit(self.toolbar.tool or "pen")
                return True
            if self.session.purpose == "record":
                self._export("record")
            elif self.mode == "edit":
                self._export("save")
            else:
                self._enter_edit(self.toolbar.tool)
            return True
        if keyval == Gdk.KEY_Tab:
            self.session.activate((self.index + 1) % len(self.session.windows))
            return True
        if ctrl and keyval == Gdk.KEY_c:
            self._export("copy")
            return True
        if ctrl and keyval == Gdk.KEY_s:
            self._export("save")
            return True
        if ctrl and keyval == Gdk.KEY_p:
            self._export("pin")
            return True
        if ctrl and keyval in (Gdk.KEY_z, Gdk.KEY_Z):
            if self.editor:
                self.editor.redo() if shift else self.editor.undo()
                self._update_status()
            return True
        if keyval in (Gdk.KEY_Left, Gdk.KEY_Right, Gdk.KEY_Up, Gdk.KEY_Down) and self.selection:
            if self.mode == "edit":
                return False
            dx = -1 if keyval == Gdk.KEY_Left else (1 if keyval == Gdk.KEY_Right else 0)
            dy = -1 if keyval == Gdk.KEY_Up else (1 if keyval == Gdk.KEY_Down else 0)
            if shift:
                rect = resize_rect(self.selection, "se" if (dx > 0 or dy > 0) else "nw", dx, dy)
            else:
                rect = self.selection.shifted(dx, dy)
            self._set_selection(rect.clamped(self.monitor.width, self.monitor.height))
            self._update_size_chip()
            return True
        if keyval in (Gdk.KEY_Delete, Gdk.KEY_BackSpace) and self.mode == "edit" and self.editor:
            self.editor.undo()
            self._update_status()
            return True
        return False

    # -- 顶栏 -----------------------------------------------------------
    def _on_mode(self, mode: str) -> None:
        if mode == "window":
            self.session.request_window_mode()
        elif mode == "area":
            self.topbar.set_mode("area", self.monitor.index)
            self.toolbar.widget.set_visible(self.selection is not None)

    def _on_delay(self, seconds: int) -> None:
        changed = self._config().capture.delay_seconds != seconds
        if changed:
            self._config().capture.delay_seconds = seconds
            self.session.application.config.save()
        for window in self.session.windows:
            window.topbar.set_delay(seconds)
        if changed:
            log.info("截图延时改为 %s 秒，从下一次截图开始生效", seconds)
        # 延时只对下一次截图有效，当前这帧继续留着没有意义：选完就退出。
        if seconds > 0 and self.session.purpose == "capture":
            self.session.close()

    # -- 工具 -----------------------------------------------------------
    def _on_tool(self, tool: str) -> None:
        if self.session.purpose == "record" or self.selection is None:
            return
        if not tool:
            if self.editor:
                self.editor.set_tool("")
                GLib.idle_add(self._reposition)
            return
        if self.mode != "edit":
            self._enter_edit(tool)
        elif self.editor:
            self.editor.set_tool(tool)
            self._sync_tool_color(tool)
            GLib.idle_add(self._reposition)

    def _tool_color(self, tool: str) -> str:
        cfg = self._config().annotate
        return cfg.redact_color if tool == "redact" else cfg.color

    def _sync_tool_color(self, tool: str) -> None:
        if not self.editor:
            return
        color = self._tool_color(tool)
        self.editor.set_color(color)
        self.toolbar.set_color(color)

    def _on_color(self, color: str) -> None:
        if self.toolbar.tool == "redact":
            self._config().annotate.redact_color = color
        else:
            self._config().annotate.color = color
        self.session.application.config.save()
        if self.editor:
            self.editor.set_color(color)

    def _on_width(self, width: int) -> None:
        self._config().annotate.width = width
        self.session.application.config.save()
        if self.editor:
            self.editor.set_width(width)

    def _on_opacity(self, opacity: float) -> None:
        self._config().annotate.opacity = opacity
        self.session.application.config.save()
        if self.editor:
            self.editor.set_opacity(opacity)

    def _on_undo(self) -> None:
        if self.editor:
            self.editor.undo()
            self._update_status()

    def _on_redo(self) -> None:
        if self.editor:
            self.editor.redo()
            self._update_status()

    # -- 编辑模式 -------------------------------------------------------
    def _enter_edit(self, tool: str) -> None:
        if self.selection is None or self.mode == "edit":
            return
        self._clear_candidate()
        crop_rect = self.frame.crop_from_local(self.selection)
        base = self.image.crop((crop_rect.x, crop_rect.y, crop_rect.right, crop_rect.bottom))
        color = self._tool_color(tool)
        self.editor = AnnotationEditor(
            base,
            (self.selection.width, self.selection.height),
            color=color,
            width=self._config().annotate.width,
            opacity=self._config().annotate.opacity,
            font_size=self._config().annotate.font_size,
            on_change=self._update_status,
            on_status=lambda message: None,
        )
        self.editor.set_tool(tool)
        self.toolbar.set_color(color)
        self.editor.entry_handler = self._place_entry
        self.fixed.put(self.editor.picture, self.selection.x, self.selection.y)
        self.fixed.put(self.editor.preview, self.selection.x, self.selection.y)
        self.editor.picture.set_visible(True)
        self.editor.preview.set_visible(True)
        if self.session.purpose == "record":
            return
        self.mode = "edit"
        self.view.set_editing(True)
        self.toolbar.set_mode("edit")
        self.toolbar.set_tool(tool)
        self.topbar.set_editing(True)
        self.loupe.set_visible(False)
        self.coord_chip.set_visible(False)
        self.color_chip.set_visible(False)
        self.toolbar.widget.set_visible(True)
        self.selection_at_drag_start = self.selection
        self._update_status()
        GLib.idle_add(self._reposition)

    def _exit_edit(self) -> None:
        if self.mode != "edit":
            return
        if self.editor:
            self.editor.close_text_entry()
            for widget in (self.editor.picture, self.editor.preview):
                if widget.get_parent() is not None:
                    self.fixed.remove(widget)
            self.editor = None
        self.mode = "select"
        self.view.set_editing(False)
        self.toolbar.set_mode("select")
        self.topbar.set_editing(False)
        self.status_chip.set_visible(False)
        if self._pointer is not None:
            self._set_cursor(self._zone_at(*self._pointer))
        self.toolbar.widget.set_visible(self.selection is not None)
        GLib.idle_add(self._reposition)

    def _place_entry(self, entry: Gtk.Entry, x: float, y: float) -> None:
        entry.set_visible(True)
        self.fixed.put(entry, int(self.selection.x + x), int(self.selection.y + y))

    def _update_status(self) -> None:
        if not self.editor:
            return
        count = len(self.editor.annotations)
        undo_steps = count
        redo_steps = len(self.editor.redo_stack)
        text = f"{count} 处标注 · 可撤销 {undo_steps} 步"
        if redo_steps:
            text += f" · 可重做 {redo_steps} 步"
        self.status_chip.label.set_text(text)
        self.status_chip.set_visible(self._active)
        self.toolbar.set_undo_state(self.editor.can_undo, self.editor.can_redo, count, undo_steps)
        GLib.idle_add(self._reposition)

    # -- 导出 -----------------------------------------------------------
    def _selection_in_pixels(self) -> Rect | None:
        if self.selection is None:
            return None
        return self.frame.crop_from_local(self.selection).clamped(self.image.width, self.image.height)

    def _export(self, action: str) -> None:
        if self.session.purpose == "record":
            if action not in ("record", "save"):
                return
            if self.selection is not None:
                self.session.finish(None, self.frame.monitor, self.selection, "record")
            return
        if self.mode == "edit" and self.editor:
            self.editor.close_text_entry()
            image = self.editor.render()
        else:
            rect = self._selection_in_pixels()
            if rect is None or rect.is_empty():
                return
            image = self.image.crop((rect.x, rect.y, rect.right, rect.bottom))
        rect = self._selection_in_pixels()
        log.info(
            "导出选区：monitor=%s logical=%s×%s stream=%s×%s image=%s selection=%s crop=%s",
            self.frame.monitor.index, self.monitor.width, self.monitor.height,
            self.frame.stream.width, self.frame.stream.height,
            getattr(self.image, "size", "?"), self.selection, rect,
        )
        self.session.finish(image, self.frame.monitor, self.selection, action)

    def _cancel(self) -> None:
        self.session.close()

    # -- 布局 -----------------------------------------------------------
    def _reposition(self) -> bool:
        self._lay_out()
        return False

    def _lay_out(self) -> None:
        self._place_candidate_chip()
        if self.selection is None:
            self.size_chip.set_visible(False)
            return
        selection = self.selection
        width, height = self.monitor.width, self.monitor.height
        self._ensure_measured()
        self.fixed.move(self.size_chip, max(8, min(selection.x, width - 280)),
                        max(8, selection.y - 28))
        self.size_chip.set_visible(self._active)
        if self.mode == "edit":
            self.fixed.move(self.status_chip, max(8, min(selection.x, width - 260)),
                            max(8, selection.y - 28))
            self.status_chip.set_visible(True)
            self.size_chip.set_visible(False)

        toolbar_width, toolbar_height = self._toolbar_size
        x, y = place_toolbar(selection, (toolbar_width, toolbar_height),
                             Rect(0, 0, width, height), margin=14)
        self.fixed.move(self.toolbar.widget, x, y)
        self._toolbar_rect = (x, y, toolbar_width, toolbar_height)

        tb_width, tb_height = self._topbar_size
        topbar_x = max(8, (width - tb_width) // 2)
        self.fixed.move(self.topbar.widget, topbar_x, 18)
        self._topbar_rect = (topbar_x, 18, tb_width, tb_height)
        label_width = self.screen_label.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
        self.fixed.move(self.screen_label,
                        max(8, (width - label_width) // 2),
                        max(8, height // 2))

    def _place_candidate_chip(self) -> None:
        if (self.candidate is None or self.selection is not None
                or self.mode != "select" or not self._active
                or self._chrome_hover or self.session.closed):
            self.candidate_chip.set_visible(False)
            return
        width, height = self.monitor.width, self.monitor.height
        chip_width, chip_height = _measure(self.candidate_chip)
        topbar_bottom = 80
        if self._topbar_rect:
            topbar_bottom = self._topbar_rect[1] + self._topbar_rect[3]
        x = max(8, min(self.candidate.x, width - chip_width - 8))
        y = self.candidate.y - chip_height - 8
        if y < topbar_bottom + 8:
            y = self.candidate.y + 8
        y = max(8, min(y, height - chip_height - 8))
        self.fixed.move(self.candidate_chip, x, y)
        self.candidate_chip.set_visible(True)

    def _ensure_measured(self) -> None:
        # 工具栏在“选择/标注”两种模式下高度不同，每次布局都重新量一次
        self._toolbar_size = _measure(self.toolbar.widget)
        self._topbar_size = _measure(self.topbar.widget)


def _measure(widget: Gtk.Widget) -> tuple[int, int]:
    try:
        w = widget.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
        h = widget.measure(Gtk.Orientation.VERTICAL, w)[1]
        return max(1, w), max(1, h)
    except Exception:
        return 560, 62


def _keep_inside(rect: Rect, width: int, height: int) -> Rect:
    x = max(0, min(rect.x, width - rect.width))
    y = max(0, min(rect.y, height - rect.height))
    return Rect(x, y, rect.width, rect.height)
