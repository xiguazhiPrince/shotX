"""录制 HUD（独立 X11 进程）。

- 一个大而透明的"虚线边框"窗口：只画边框，鼠标事件穿透（XShape）。
- 一个小控制条：计时、暂停、停止、麦克风电平、分段。
- 与主进程用 stdin/stdout 的 JSON 行协议通信。

必须置顶，所以和贴图一样走 XWayland。
"""

from __future__ import annotations

import json
import os
import sys
import threading

os.environ.setdefault("GDK_BACKEND", "x11")
# 贴图/HUD 都是简单窗口，用软件渲染更稳，避免再碰到 EGL/驱动问题
os.environ.setdefault("GSK_RENDERER", "cairo")
os.environ.setdefault("GDK_DEBUG", "gl-disable")
try:
    # 必须在 import Gtk 之前把 XAUTHORITY 准备好：
    # 缺 cookie 时 GTK/X11 的初始化可能长时间阻塞，而不是干脆失败。
    from .x11 import x11_env

    _auth = x11_env().get("XAUTHORITY")
    if _auth:
        os.environ.setdefault("XAUTHORITY", _auth)
    elif os.environ.get("DISPLAY"):
        sys.stderr.write("没有 XAUTHORITY，X11 窗口可能卡住；已退出。\n")
        raise SystemExit(1)
except SystemExit:
    raise
except Exception:
    pass

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Gdk, GLib, Graphene, Gsk, Gtk

from .log import get_logger, setup_logging
from .paths import Paths
from .ui.widgets import hbox, icon, load_css, text, vbox

log = get_logger("hud")


def _rgba(hex_color: str, alpha: float = 1.0) -> Gdk.RGBA:
    rgba = Gdk.RGBA()
    rgba.parse(hex_color)
    rgba.alpha = alpha
    return rgba


class DashBorder(Gtk.Widget):
    """虚线边框，只在边缘画短段。"""

    DASH = 7
    GAP = 6

    def __init__(self, width: int, height: int) -> None:
        super().__init__()
        self._width = width
        self._height = height
        self.set_size_request(width, height)

    def set_size(self, width: int, height: int) -> None:
        self._width, self._height = width, height
        self.queue_draw()

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        builder = Gsk.PathBuilder.new()
        step = self.DASH + self.GAP
        color = _rgba("#ff5f57", 0.95)
        # 上下
        x = 0
        while x < self._width:
            length = min(self.DASH, self._width - x)
            builder.add_rect(Graphene.Rect().init(x, 0, length, 2))
            builder.add_rect(Graphene.Rect().init(x, self._height - 2, length, 2))
            x += step
        y = 0
        while y < self._height:
            length = min(self.DASH, self._height - y)
            builder.add_rect(Graphene.Rect().init(0, y, 2, length))
            builder.add_rect(Graphene.Rect().init(self._width - 2, y, 2, length))
            y += step
        snapshot.append_fill(builder.to_path(), Gsk.FillRule.WINDING, color)


class Hud:
    def __init__(self, region: tuple[int, int, int, int], monitor_size: tuple[int, int],
                 show_border: bool = True, x11_scale: tuple[float, float] = (1.0, 1.0)) -> None:
        self.x, self.y, self.width, self.height = region
        self.monitor_w, self.monitor_h = monitor_size
        # Gtk 逻辑坐标 → XWayland 像素。GNOME 缩放时不是 1，X11 的 move 必须自己换。
        self.scale_x, self.scale_y = x11_scale
        self.paused = False
        self.elapsed = 0
        self.x11 = None
        self.border = None
        self.border_window = None
        self.bar_window = None
        self._drag_origin: tuple[int, int] | None = None
        self._bar_x = 0
        self._bar_y = 0

        if show_border:
            self._build_border()
        self._build_bar()

    # -- 边框 -----------------------------------------------------------
    def _build_border(self) -> None:
        if self.width < 8 or self.height < 8:
            return
        self.border_window = Gtk.Window()
        self.border_window.set_decorated(False)
        self.border_window.set_resizable(False)
        self.border_window.set_can_focus(False)
        self.border_window.add_css_class("overlay")
        self.border_window.set_child(DashBorder(self.width, self.height))
        self.border_window.set_default_size(self.width, self.height)
        self.border_window.connect("map", self._on_border_map)

    def _on_border_map(self, *_args) -> None:
        GLib.idle_add(self._apply_border_hints)

    def _apply_border_hints(self) -> bool:
        try:
            from .x11 import X11
            from gi.repository import GdkX11

            self.x11 = X11()
            xid = int(GdkX11.X11Surface.get_xid(self.border_window.get_surface()))
            self.x11.set_window_type(xid, "_NET_WM_WINDOW_TYPE_UTILITY")
            self.x11.set_skip_taskbar(xid)
            self.x11.set_above(xid, True)
            self.x11.move_resize(
                xid,
                round(self.x * self.scale_x), round(self.y * self.scale_y),
                round(self.width * self.scale_x), round(self.height * self.scale_y),
            )
            self.x11.set_input_passthrough(xid)
        except Exception:
            log.exception("录制边框 X11 初始化失败")
        return False

    # -- 控制条 ---------------------------------------------------------
    def _build_bar(self) -> None:
        self.bar_window = Gtk.Window()
        self.bar_window.set_decorated(False)
        self.bar_window.set_resizable(False)
        self.bar_window.add_css_class("overlay")
        self.bar_window.connect("map", self._on_bar_map)

        shell = Gtk.Box()
        shell.add_css_class("overlay-dock")
        shell.set_margin_top(10)
        shell.set_margin_bottom(10)
        shell.set_margin_start(10)
        shell.set_margin_end(10)
        inner = hbox(10)
        inner.set_margin_top(8)
        inner.set_margin_bottom(8)
        inner.set_margin_start(12)
        inner.set_margin_end(12)

        self.dot = Gtk.Box()
        self.dot.set_size_request(8, 8)
        self.dot.set_valign(Gtk.Align.CENTER)
        self.dot.add_css_class("rec-dot")
        inner.append(self.dot)

        self.timer = text("00:00", "mono")
        self.timer.add_css_class("timer")
        inner.append(self.timer)
        inner.append(text("/ 08:00", "caption faint"))

        inner.append(self._spacer())
        self.pause_button = self._tool("pause", "暂停", self._pause)
        inner.append(self.pause_button)
        self.stop_button = self._tool("stop", "停止", self._stop, danger=True)
        inner.append(self.stop_button)
        inner.append(self._spacer())

        self.mic_box = hbox(2)
        self.mic_box.append(icon("mic", "#3ed598", 14))
        self.mic_bars = []
        for _ in range(5):
            bar = Gtk.Box()
            bar.set_size_request(3, 4)
            bar.add_css_class("mic-bar")
            bar.set_valign(Gtk.Align.CENTER)
            self.mic_box.append(bar)
            self.mic_bars.append(bar)
        inner.append(self.mic_box)
        inner.append(self._spacer())

        self.segment_button = self._tool("plus", "分段", self._segment)
        inner.append(self.segment_button)
        shell.append(inner)
        self.bar_window.set_child(shell)

        drag = Gtk.GestureDrag()
        drag.set_button(1)
        drag.connect("drag-begin", self._bar_drag_begin)
        drag.connect("drag-update", self._bar_drag_update)
        drag.connect("drag-end", self._bar_drag_end)
        inner.add_controller(drag)
        self.shell = shell

    def _spacer(self) -> Gtk.Widget:
        widget = Gtk.Box()
        widget.set_hexpand(True)
        return widget

    def _tool(self, name: str, tooltip: str, callback, danger: bool = False) -> Gtk.Button:
        button = Gtk.Button()
        button.set_child(icon(name, "#ff5f57" if danger else "#9aa5b6", 15))
        button.add_css_class("icon")
        button.set_tooltip_text(tooltip)
        button.connect("clicked", lambda _b: callback())
        return button

    def _on_bar_map(self, *_args) -> None:
        GLib.idle_add(self._place_bar)

    def _place_bar(self) -> bool:
        width, height = self.bar_window.get_width(), self.bar_window.get_height()
        if width <= 0 or height <= 0:
            # 刚 map 时还没分配尺寸，等一下再摆，否则会算出 0 宽然后被 clamp 到屏幕边角
            GLib.timeout_add(120, self._place_bar)
            return False
        x = self.x + (self.width - width) // 2
        y = self.y + self.height + 16
        if y + height > self.monitor_h - 12:
            y = self.y - height - 16
        x = max(12, min(x, self.monitor_w - width - 12))
        y = max(12, min(y, self.monitor_h - height - 12))
        self._bar_x, self._bar_y = x, y
        try:
            from .x11 import X11
            from gi.repository import GdkX11

            if self.x11 is None:
                self.x11 = X11()
            xid = int(GdkX11.X11Surface.get_xid(self.bar_window.get_surface()))
            self.x11.set_window_type(xid, "_NET_WM_WINDOW_TYPE_UTILITY")
            self.x11.set_skip_taskbar(xid)
            self.x11.set_above(xid, True)
            self.x11.move(xid, round(x * self.scale_x), round(y * self.scale_y))
            self._bar_xid = xid
        except Exception:
            log.exception("控制条 X11 初始化失败")
        return False

    def _bar_drag_begin(self, _g, x, y) -> None:
        self._drag_origin = (self._bar_x, self._bar_y)

    def _bar_drag_update(self, _g, ox, oy) -> None:
        if self._drag_origin is None:
            return
        self._bar_x = int(self._drag_origin[0] + ox)
        self._bar_y = int(self._drag_origin[1] + oy)
        if self.x11 and getattr(self, "_bar_xid", 0):
            self.x11.move(
                self._bar_xid,
                round(self._bar_x * self.scale_x), round(self._bar_y * self.scale_y),
            )

    def _bar_drag_end(self, *_args) -> None:
        self._drag_origin = None

    # -- 命令 -----------------------------------------------------------
    def _pause(self) -> None:
        emit({"cmd": "pause"})

    def _stop(self) -> None:
        emit({"cmd": "stop"})

    def _segment(self) -> None:
        emit({"cmd": "segment"})

    def apply_state(self, state: dict) -> None:
        self.paused = bool(state.get("paused"))
        self.elapsed = int(state.get("elapsed", 0))
        minutes, seconds = divmod(max(0, self.elapsed), 60)
        self.timer.set_text(f"{minutes:02d}:{seconds:02d}")
        self.pause_button.set_child(icon("play" if self.paused else "pause", "#9aa5b6", 15))
        level = float(state.get("mic", 0.0))
        for index, bar in enumerate(self.mic_bars):
            active = level * len(self.mic_bars) >= index + 0.5
            height = 4 + index * 2
            bar.set_size_request(3, height)
            if active:
                bar.add_css_class("active")
            else:
                bar.remove_css_class("active")
        mic = state.get("mic_enabled", True)
        self.mic_box.set_visible(mic)

    def close(self) -> None:
        for window in (self.border_window, self.bar_window):
            if window is not None:
                window.destroy()
        if self.x11:
            self.x11.close()
            self.x11 = None


def emit(payload: dict) -> None:
    try:
        print(json.dumps(payload), flush=True)
    except Exception:
        pass


def _reader(hud: Hud, loop: GLib.MainLoop) -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if payload.get("cmd") == "state":
            GLib.idle_add(hud.apply_state, payload)
        elif payload.get("cmd") == "close":
            GLib.idle_add(_stop_hud, hud, loop)
    # 父进程意外退出时 stdin 会 EOF，别把 HUD 留在屏幕上
    GLib.idle_add(_stop_hud, hud, loop)


def run_hud_process(args) -> int:
    paths = Paths()
    setup_logging(paths.log_file)
    try:
        parts = [int(v) for v in args.region.split(",")]
        region = (parts[0], parts[1], parts[2], parts[3]) if len(parts) == 4 else (100, 100, 640, 360)
    except ValueError:
        region = (100, 100, 640, 360)

    # 传进来的是 Gtk 逻辑坐标；窗口尺寸交给 Gtk 自己按缩放处理，
    # 只有"用 X11 原始调用挪窗口"那几步需要换算成 XWayland 像素。
    try:
        scale_parts = [float(v) for v in str(getattr(args, "x11_scale", "")).split(",")]
        scale_x, scale_y = (scale_parts[0], scale_parts[1]) if len(scale_parts) == 2 else (1.0, 1.0)
    except ValueError:
        scale_x, scale_y = 1.0, 1.0

    display = Gdk.Display.get_default()
    monitor_size = (1920, 1080)
    if display is not None:
        monitors = display.get_monitors()
        # Gdk 的显示器矩形已经是逻辑坐标（X11 后端会自己按缩放折算），
        # 和 region 同一套坐标系，直接比。
        px, py = region[0] + 1, region[1] + 1
        for index in range(monitors.get_n_items()):
            geometry = monitors.get_item(index).get_geometry()
            if geometry.x <= px < geometry.x + geometry.width and geometry.y <= py < geometry.y + geometry.height:
                monitor_size = (geometry.x + geometry.width, geometry.y + geometry.height)
                break

    load_css()
    hud = Hud(region, monitor_size, str(getattr(args, "border", "1")) != "0",
              x11_scale=(scale_x, scale_y))
    if hud.border_window is not None:
        hud.border_window.present()
    hud.bar_window.present()

    loop = GLib.MainLoop()
    hud.bar_window.connect("destroy", lambda *_: loop.quit())
    if hud.border_window is not None:
        hud.border_window.connect("destroy", lambda *_: None)
    hud.apply_state({"elapsed": 0, "paused": False, "mic": 0.0})
    threading.Thread(target=_reader, args=(hud, loop), daemon=True).start()
    loop.run()
    return 0


def _stop_hud(hud: "Hud", loop: GLib.MainLoop) -> bool:
    hud.close()
    loop.quit()
    return False
