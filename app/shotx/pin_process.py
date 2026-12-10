"""贴图窗口进程（XWayland）。

主程序是 Wayland 的；贴图必须置顶，而 GNOME Wayland 没有客户端置顶协议。
所以这里用 GDK_BACKEND=x11 起一个独立小进程，通过 EWMH 的
``_NET_WM_STATE_ABOVE`` 让 mutter 把它放到最上层。
"""

from __future__ import annotations

import json
import os
import sys

# 必须在 import Gtk 之前设置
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
from gi.repository import Gdk, GLib, Gtk
from PIL import Image

from . import imageio
from .clipboard import copy_image
from .log import get_logger, setup_logging
from .paths import Paths
from .ui.widgets import color_box, hbox, icon, load_css, spacer, text, vbox

log = get_logger("pin")

PADDING = 12
CHROME_HEIGHT = 42
MIN_SCALE = 0.25
MAX_SCALE = 4.0


class PinWindow:
    def __init__(self, image_path: str, x: int, y: int, scale: float,
                 opacity: float, monitor: int, state_path: str | None) -> None:
        self.image_path = image_path
        self.base = imageio.load_image(image_path)
        self.x = int(x)
        self.y = int(y)
        self.scale = max(MIN_SCALE, min(MAX_SCALE, float(scale)))
        self.opacity = max(0.2, min(1.0, float(opacity)))
        self.monitor = monitor
        self.state_path = state_path
        self.drag_origin: tuple[int, int] | None = None
        self.x11 = None
        self.xid = 0
        self.above_ok = True
        self._hover_timeout = 0
        self._move_timer = 0
        self.drag_pointer_origin: tuple[int, int] | None = None
        self._drag_offset = (0.0, 0.0)

        load_css()
        self.window = Gtk.Window()
        self.window.set_decorated(False)
        self.window.set_resizable(False)
        self.window.set_can_focus(True)
        self.window.add_css_class("pin-window")
        self.window.set_default_size(200, 200)
        self.window.connect("close-request", self._on_close_request)
        self.window.connect("map", self._on_map)

        self.shell = vbox(6)
        self.shell.add_css_class("pin-shell")
        self.shell.set_margin_top(PADDING)
        self.shell.set_margin_bottom(PADDING)
        self.shell.set_margin_start(PADDING)
        self.shell.set_margin_end(PADDING)
        self.window.set_child(self.shell)

        # 工具条在图片上方，而不是压在图片内容上
        self.chrome = hbox(6)
        self.chrome.set_size_request(-1, 36)
        self.chrome.set_valign(Gtk.Align.CENTER)
        self.shell.append(self.chrome)

        self.overlay = Gtk.Overlay()
        self.shell.append(self.overlay)
        self.picture = Gtk.Picture()
        self.picture.set_content_fit(Gtk.ContentFit.FILL)
        self.picture.set_cursor(Gdk.Cursor.new_from_name("grab", None))
        self.overlay.set_child(self.picture)

        self.title = hbox(6, "pin-title")
        self.title.set_valign(Gtk.Align.CENTER)
        self.dot = color_box("#3ed598", 6, 6, 3)
        self.title.append(self.dot)
        self.title_label = text(os.path.basename(image_path), "caption", ellipsize=True, max_chars=30)
        self.title.append(self.title_label)
        self.title.set_visible(False)
        self.chrome.append(self.title)
        self.chrome.append(spacer())

        self.toolbar = hbox(2, "pin-toolbar")
        self.toolbar.set_valign(Gtk.Align.CENTER)
        self.toolbar.append(self._tool_button("clipboard-check", "复制", self._copy))
        self.toolbar.append(self._tool_button("download", "另存为", self._save_as))
        self.toolbar.append(self._divider())
        self.zoom_button = self._tool_button("download", "重置为 100%", self._reset_zoom)
        self.toolbar.append(self.zoom_button)
        self.toolbar.append(self._divider())
        self.pin_button = self._tool_button("map-pin", "已置顶", None, active=True)
        self.toolbar.append(self.pin_button)
        self.toolbar.append(self._tool_button("x", "关闭", self.close, color="#ff8b85"))
        self.toolbar.set_visible(False)
        self.chrome.append(self.toolbar)

        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_hover)
        motion.connect("leave", self._on_leave)
        self.window.add_controller(motion)

        drag = Gtk.GestureDrag()
        drag.set_button(1)
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        self.picture.add_controller(drag)

        click = Gtk.GestureClick()
        click.set_button(1)
        click.connect("released", self._on_click)
        self.picture.add_controller(click)

        scroll = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        scroll.connect("scroll", self._on_scroll)
        self.picture.add_controller(scroll)

        right_click = Gtk.GestureClick()
        right_click.set_button(3)
        right_click.connect("released", self._on_right_click)
        self.picture.add_controller(right_click)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.window.add_controller(keys)

        self.menu = Gtk.Popover()
        self.menu.add_css_class("dark-popover")
        menu_box = vbox(2)
        for label, callback in (
            ("复制到剪贴板", self._copy),
            ("另存为…", self._save_as),
            ("原始大小 100%", self._reset_zoom),
            ("不透明度 100%", lambda: self._set_opacity(1.0)),
            ("不透明度 75%", lambda: self._set_opacity(0.75)),
            ("不透明度 50%", lambda: self._set_opacity(0.5)),
        ):
            button = Gtk.Button(label=label)
            button.add_css_class("flat")
            button.connect("clicked", lambda _b, cb=callback: (self.menu.popdown(), cb()))
            menu_box.append(button)
        menu_box.append(Gtk.Separator())
        close = Gtk.Button(label="关闭贴图")
        close.add_css_class("flat")
        close.connect("clicked", lambda _b: (self.menu.popdown(), self.close()))
        menu_box.append(close)
        self.menu.set_child(menu_box)
        self.menu.set_parent(self.picture)

        self._render()

    # ------------------------------------------------------------------
    def _divider(self) -> Gtk.Widget:
        line = Gtk.Box()
        line.set_size_request(1, 18)
        line.add_css_class("topbar-sep")
        line.set_valign(Gtk.Align.CENTER)
        return line

    def _tool_button(self, icon_name: str, tooltip: str, callback,
                     active: bool = False, color: str | None = None) -> Gtk.Button:
        button = Gtk.Button()
        button.set_child(icon(icon_name, color or ("#f5a524" if active else "#cfd8e6"), 14))
        button.add_css_class("icon")
        if active:
            button.add_css_class("active")
        button.set_tooltip_text(tooltip)
        if callback:
            button.connect("clicked", lambda _b: callback())
        if tooltip == "100%":
            button.set_child(text(f"{int(round(self.scale * 100))}%", "caption"))
        return button

    def _render(self) -> None:
        width = max(1, int(round(self.base.width * self.scale)))
        height = max(1, int(round(self.base.height * self.scale)))
        image = self.base.resize((width, height), Image.Resampling.LANCZOS)
        image = imageio.round_corners(image, max(6, int(10 * min(1.0, self.scale + 0.2))))
        if self.opacity < 1.0:
            alpha = image.getchannel("A").point(lambda value: int(value * self.opacity))
            image.putalpha(alpha)
        from .overlay.texture import texture_from_pil

        self.picture.set_paintable(texture_from_pil(image))
        self.picture.set_size_request(width, height)
        self.window.set_default_size(width + PADDING * 2,
                                     height + PADDING * 2 + CHROME_HEIGHT)
        if self.xid:
            self.x11.resize(self.xid, width + PADDING * 2,
                            height + PADDING * 2 + CHROME_HEIGHT)
        self.zoom_button.set_child(text(f"{int(round(self.scale * 100))}%", "pin-zoom"))
        self._save_state()

    # -- 生命周期 -------------------------------------------------------
    def show(self) -> None:
        self.window.present()

    def _on_map(self, *_args) -> None:
        GLib.idle_add(self._setup_x11)

    def _setup_x11(self) -> bool:
        try:
            from .x11 import X11

            self.x11 = X11()
            surface = self.window.get_surface()
            from gi.repository import GdkX11

            self.xid = int(GdkX11.X11Surface.get_xid(surface))
            self.x11.set_window_type(self.xid, "_NET_WM_WINDOW_TYPE_UTILITY")
            self.x11.set_skip_taskbar(self.xid)
            self.x11.set_above(self.xid, True)
            self.x11.move(self.xid, self.x, self.y)
            log.info("贴图窗口 xid=%s 位置=%s,%s", self.xid, self.x, self.y)
            GLib.timeout_add(350, self._verify_above)
        except Exception:
            log.exception("X11 置顶初始化失败")
            self._mark_limited()
        return False

    def _verify_above(self) -> bool:
        try:
            self.above_ok = bool(self.x11 and self.x11.is_above(self.xid))
        except Exception:
            self.above_ok = False
        if not self.above_ok:
            # mutter 可能还在处理上一条 EWMH 消息，再给一次机会
            try:
                self.x11.set_above(self.xid, True)
            except Exception:
                pass
            GLib.timeout_add(500, self._verify_above_second)
        else:
            log.info("置顶状态已确认：xid=%s", self.xid)
        return False

    def _verify_above_second(self) -> bool:
        try:
            self.above_ok = bool(self.x11 and self.x11.is_above(self.xid))
        except Exception:
            self.above_ok = False
        if not self.above_ok:
            self._mark_limited()
        return False

    def _mark_limited(self) -> None:
        if not self.above_ok:
            return
        self.above_ok = False
        if self.dot is not None:
            self.dot.add_css_class("danger")
        self.pin_button.set_child(icon("map-pin", "#ff5f57", 14))
        self.pin_button.set_tooltip_text("置顶受限：桌面拒绝了置顶请求")
        self.title_label.set_text(self.title_label.get_text() + " · 置顶受限")
        self.title.set_visible(True)

    # -- 悬停 -----------------------------------------------------------
    def _on_hover(self, _controller, x, y) -> None:
        self.title.set_visible(True)
        self.toolbar.set_visible(True)
        if self._hover_timeout:
            GLib.source_remove(self._hover_timeout)
            self._hover_timeout = 0

    def _on_leave(self, _controller) -> None:
        if self._hover_timeout:
            GLib.source_remove(self._hover_timeout)
        self._hover_timeout = GLib.timeout_add(900, self._hide_chrome)

    def _hide_chrome(self) -> bool:
        self._hover_timeout = 0
        if not self.above_ok:
            return False
        self.title.set_visible(False)
        self.toolbar.set_visible(False)
        return False

    # -- 拖动 -----------------------------------------------------------
    def _on_drag_begin(self, _gesture, x, y) -> None:
        self.drag_origin = (self.x, self.y)
        self._drag_offset = (0.0, 0.0)
        self.drag_pointer_origin = self.x11.query_pointer() if self.x11 else None
        log.info("拖拽开始：pointer=%s window=%s,%s",
                 self.drag_pointer_origin, self.x, self.y)

    def _on_drag_update(self, _gesture, offset_x, offset_y) -> None:
        if self.drag_origin is None:
            return
        self._drag_offset = (offset_x, offset_y)
        if not self._move_timer:
            self._move_timer = GLib.timeout_add(16, self._flush_move)

    def _flush_move(self) -> bool:
        self._move_timer = 0
        if self.drag_origin is None:
            return False
        moved = False
        if self.x11 and self.drag_pointer_origin is not None:
            position = self.x11.query_pointer()
            if position is not None:
                self.x = self.drag_origin[0] + position[0] - self.drag_pointer_origin[0]
                self.y = self.drag_origin[1] + position[1] - self.drag_pointer_origin[1]
                moved = True
        if not moved:
            self.x = int(self.drag_origin[0] + self._drag_offset[0])
            self.y = int(self.drag_origin[1] + self._drag_offset[1])
        if self.x11 and self.xid:
            self.x11.move(self.xid, self.x, self.y)
        return False

    def _on_drag_end(self, *_args) -> None:
        if self._move_timer:
            GLib.source_remove(self._move_timer)
            self._move_timer = 0
        self._flush_move()
        log.info("拖拽结束：pointer=%s offset=%s window=%s,%s",
                 self.x11.query_pointer() if self.x11 else None,
                 self._drag_offset, self.x, self.y)
        self.drag_origin = None
        self.drag_pointer_origin = None
        self._save_state()

    # -- 缩放 -----------------------------------------------------------
    def _on_scroll(self, _controller, dx, dy) -> bool:
        step = 0.1 if self.scale < 1 else 0.2
        self.scale = max(MIN_SCALE, min(MAX_SCALE, self.scale + (step if dy < 0 else -step)))
        self._render()
        return True

    def _reset_zoom(self) -> None:
        self.scale = 1.0
        self._render()

    def _set_opacity(self, value: float) -> None:
        self.opacity = value
        self._render()

    def _on_click(self, _gesture, n_press, x, y) -> None:
        if n_press >= 2:
            self._reset_zoom()

    def _on_key(self, _controller, keyval, _code, _state) -> bool:
        if keyval == Gdk.KEY_Escape:
            self.close()
            return True
        return False

    def _on_right_click(self, _gesture, n_press, x, y) -> None:
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        self.menu.set_pointing_to(rect)
        self.menu.popup()

    # -- 操作 -----------------------------------------------------------
    def _copy(self) -> None:
        ok, message = copy_image(self.base)
        if not ok:
            log.warning("复制失败：%s", message)

    def _save_as(self) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title("另存为")
        dialog.set_initial_name(os.path.basename(self.image_path))
        dialog.save(self.window, None, self._saved)

    def _saved(self, dialog, result) -> None:
        try:
            gfile = dialog.save_finish(result)
        except GLib.Error:
            return
        if gfile is None:
            return
        path = gfile.get_path()
        try:
            data = imageio.encode(self.base, os.path.splitext(path)[1].lstrip(".") or "png")
            with open(path, "wb") as handle:
                handle.write(data)
        except Exception as exc:
            log.error("另存为失败：%s", exc)

    def _on_close_request(self, *_args) -> bool:
        self.close()
        return True

    def close(self) -> None:
        if self._move_timer:
            GLib.source_remove(self._move_timer)
            self._move_timer = 0
        self._remove_state()
        if self.x11:
            self.x11.close()
            self.x11 = None
        self.window.destroy()

    # -- 状态 -----------------------------------------------------------
    def _save_state(self) -> None:
        if not self.state_path:
            return
        data = {
            "path": self.image_path,
            "x": self.x, "y": self.y,
            "scale": round(self.scale, 3),
            "opacity": round(self.opacity, 3),
            "monitor": self.monitor,
            "state": self.state_path,
            "pid": os.getpid(),
        }
        try:
            from .paths import atomic_write

            atomic_write(self.state_path, json.dumps(data, ensure_ascii=False).encode(), mode=0o600)
        except OSError:
            pass

    def _remove_state(self) -> None:
        if not self.state_path:
            return
        try:
            os.unlink(self.state_path)
        except OSError:
            pass


def run_pin_process(args) -> int:
    paths = Paths()
    setup_logging(paths.log_file)
    # --x/--y 是 Gtk 逻辑坐标，X11 的 move 要 XWayland 像素（缩放屏上差一倍）。
    scale_x = scale_y = 1.0
    try:
        parts = [float(v) for v in str(getattr(args, "x11_scale", "")).split(",")]
        if len(parts) == 2:
            scale_x, scale_y = parts
    except ValueError:
        pass
    # 不要手动调 Gtk.init()：PyGObject 在 import 时已自动初始化，
    # 再调一次会把 overrides 里的 initialized 标记清掉，随后 Gtk.Window 会报错。
    window = PinWindow(
        args.pin_process,
        round(args.x * scale_x), round(args.y * scale_y),
        args.scale, args.opacity, args.monitor, args.state or None,
    )
    window.show()

    def watchdog() -> bool:
        if not getattr(window, "xid", 0):
            log.warning("贴图窗口 6 秒内没有映射，退出以免留下僵尸进程")
            window.window.destroy()
        return False

    GLib.timeout_add_seconds(6, watchdog)
    loop = GLib.MainLoop()
    window.window.connect("destroy", lambda *_: loop.quit())
    loop.run()
    return 0
