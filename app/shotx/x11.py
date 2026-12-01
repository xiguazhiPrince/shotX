"""X11 / XWayland 小工具。

只为一件事存在：让"贴图"窗口真正置顶。
GNOME Wayland 没有给客户端的 always-on-top 协议，但 XWayland 窗口的
``_NET_WM_STATE_ABOVE`` 会被 mutter 采纳，所以贴图和录制 HUD 都走 X11 子进程。

全部用 ctypes 调 libX11/libXext，不引入 python-xlib 依赖。
"""

from __future__ import annotations

import ctypes
import ctypes.util

from .log import get_logger

log = get_logger("x11")

XA_ATOM = 4
PROP_MODE_REPLACE = 0
NET_WM_STATE_ADD = 1
NET_WM_STATE_REMOVE = 0
SHAPE_INPUT = 2
SHAPE_SET = 0


class _ClientMessage(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("message_type", ctypes.c_ulong),
        ("format", ctypes.c_int),
        ("data", ctypes.c_long * 5),
    ]


class X11:
    def __init__(self) -> None:
        self.lib = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
        self._setup_prototypes()
        self.display = self.lib.XOpenDisplay(None)
        if not self.display:
            raise RuntimeError("无法连接 X 显示（XWayland 不可用？）")
        self.root = self.lib.XDefaultRootWindow(self.display)
        self._atoms: dict[str, int] = {}
        try:
            self.xext = ctypes.CDLL(ctypes.util.find_library("Xext") or "libXext.so.6")
            self.xext.XShapeCombineRectangles.argtypes = [
                ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ]
        except OSError:
            self.xext = None

    def _setup_prototypes(self) -> None:
        lib = self.lib
        lib.XOpenDisplay.restype = ctypes.c_void_p
        lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        lib.XDefaultRootWindow.restype = ctypes.c_ulong
        lib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        lib.XInternAtom.restype = ctypes.c_ulong
        lib.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        lib.XSendEvent.restype = ctypes.c_int
        lib.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
                                   ctypes.c_long, ctypes.c_void_p]
        lib.XFlush.argtypes = [ctypes.c_void_p]
        lib.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.XMoveWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int]
        lib.XResizeWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_uint, ctypes.c_uint]
        lib.XChangeProperty.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
                                        ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_void_p, ctypes.c_int]
        lib.XGetWindowProperty.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_long, ctypes.c_long,
            ctypes.c_int, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)),
        ]
        lib.XFree.argtypes = [ctypes.c_void_p]
        lib.XQueryPointer.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_uint),
        ]
        lib.XQueryPointer.restype = ctypes.c_int
        lib.XDefaultScreen.restype = ctypes.c_int
        lib.XDefaultScreen.argtypes = [ctypes.c_void_p]
        lib.XDisplayWidth.restype = ctypes.c_int
        lib.XDisplayWidth.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.XDisplayHeight.restype = ctypes.c_int
        lib.XDisplayHeight.argtypes = [ctypes.c_void_p, ctypes.c_int]

    def atom(self, name: str) -> int:
        if name not in self._atoms:
            self._atoms[name] = int(self.lib.XInternAtom(self.display, name.encode(), 0))
        return self._atoms[name]

    def screen_size(self) -> tuple[int, int]:
        """X11 屏幕像素尺寸。"""
        screen = int(self.lib.XDefaultScreen(self.display))
        return (
            int(self.lib.XDisplayWidth(self.display, screen)),
            int(self.lib.XDisplayHeight(self.display, screen)),
        )

    def close(self) -> None:
        if self.display:
            try:
                self.lib.XCloseDisplay(self.display)
            except Exception:
                pass
            self.display = None

    # -- 状态 -----------------------------------------------------------
    def set_above(self, xid: int, enabled: bool = True) -> None:
        self._send_state(xid, self.atom("_NET_WM_STATE_ABOVE"),
                         NET_WM_STATE_ADD if enabled else NET_WM_STATE_REMOVE)

    def set_skip_taskbar(self, xid: int) -> None:
        self._send_state(xid, self.atom("_NET_WM_STATE_SKIP_TASKBAR"), NET_WM_STATE_ADD)
        self._send_state(xid, self.atom("_NET_WM_STATE_SKIP_PAGER"), NET_WM_STATE_ADD)

    def set_window_type(self, xid: int, type_name: str = "_NET_WM_WINDOW_TYPE_UTILITY") -> None:
        value = ctypes.c_ulong(self.atom(type_name))
        self.lib.XChangeProperty(
            self.display, xid, self.atom("_NET_WM_WINDOW_TYPE"), XA_ATOM, 32,
            PROP_MODE_REPLACE, ctypes.byref(value), 1,
        )

    def _send_state(self, xid: int, atom: int, action: int) -> None:
        if not self.display:
            return
        buf = (ctypes.c_long * 24)()
        event = _ClientMessage.from_buffer(buf)
        event.type = 33  # ClientMessage
        event.serial = 0
        event.send_event = 1
        event.display = self.display
        event.window = xid
        event.message_type = self.atom("_NET_WM_STATE")
        event.format = 32
        event.data[0] = action
        event.data[1] = atom
        event.data[2] = 0
        event.data[3] = 1  # 普通应用
        event.data[4] = 0
        self.lib.XSendEvent(self.display, self.root, 0, (1 << 20) | (1 << 19), ctypes.byref(buf))
        self.lib.XFlush(self.display)

    def window_state(self, xid: int) -> list[str]:
        prop = self._get_property(xid, self.atom("_NET_WM_STATE"))
        names = []
        for atom in prop or []:
            for name in ("_NET_WM_STATE_ABOVE", "_NET_WM_STATE_SKIP_TASKBAR"):
                if atom == self.atom(name):
                    names.append(name)
        return names

    def is_above(self, xid: int) -> bool:
        return "_NET_WM_STATE_ABOVE" in self.window_state(xid)

    def _get_property(self, xid: int, prop: int) -> list[int] | None:
        actual_type = ctypes.c_ulong()
        actual_format = ctypes.c_int()
        nitems = ctypes.c_ulong()
        bytes_after = ctypes.c_ulong()
        data = ctypes.POINTER(ctypes.c_ubyte)()
        status = self.lib.XGetWindowProperty(
            self.display, xid, prop, 0, 1024, 0, XA_ATOM,
            ctypes.byref(actual_type), ctypes.byref(actual_format),
            ctypes.byref(nitems), ctypes.byref(bytes_after), ctypes.byref(data),
        )
        if status != 0 or not data:
            return None
        try:
            if actual_format.value != 32:
                return None
            values = ctypes.cast(data, ctypes.POINTER(ctypes.c_ulong))
            return [int(values[i]) for i in range(nitems.value)]
        finally:
            self.lib.XFree(data)

    # -- 几何 -----------------------------------------------------------
    def screen_size(self) -> tuple[int, int]:
        screen = self.lib.XDefaultScreen(self.display)
        return (int(self.lib.XDisplayWidth(self.display, screen)),
                int(self.lib.XDisplayHeight(self.display, screen)))

    def query_pointer(self) -> tuple[int, int] | None:
        """根窗口坐标下的鼠标位置；拖拽时用它，避免被窗口自身位移抵消。"""
        root_ret = ctypes.c_ulong()
        child = ctypes.c_ulong()
        root_x = ctypes.c_int()
        root_y = ctypes.c_int()
        win_x = ctypes.c_int()
        win_y = ctypes.c_int()
        mask = ctypes.c_uint()
        ok = self.lib.XQueryPointer(
            self.display, self.root,
            ctypes.byref(root_ret), ctypes.byref(child),
            ctypes.byref(root_x), ctypes.byref(root_y),
            ctypes.byref(win_x), ctypes.byref(win_y), ctypes.byref(mask),
        )
        if not ok:
            return None
        return int(root_x.value), int(root_y.value)

    def move(self, xid: int, x: int, y: int) -> None:
        self.lib.XMoveWindow(self.display, xid, int(x), int(y))
        self.lib.XFlush(self.display)

    def resize(self, xid: int, width: int, height: int) -> None:
        self.lib.XResizeWindow(self.display, xid, max(1, int(width)), max(1, int(height)))
        self.lib.XFlush(self.display)

    def move_resize(self, xid: int, x: int, y: int, width: int, height: int) -> None:
        self.lib.XMoveWindow(self.display, xid, int(x), int(y))
        self.lib.XResizeWindow(self.display, xid, max(1, int(width)), max(1, int(height)))
        self.lib.XFlush(self.display)

    def sync(self) -> None:
        self.lib.XSync(self.display, 0)

    # -- 形状 -----------------------------------------------------------
    def set_input_passthrough(self, xid: int) -> bool:
        """让鼠标事件穿透整窗（录制边框用）。"""
        if self.xext is None or not self.display:
            return False
        try:
            self.xext.XShapeCombineRectangles(
                self.display, xid, SHAPE_INPUT, 0, 0, None, 0, SHAPE_SET, 0
            )
            self.lib.XFlush(self.display)
            return True
        except Exception as exc:
            log.warning("设置输入穿透失败：%s", exc)
            return False


def xwayland_scale(logical_size: tuple[int, int]) -> tuple[float, float]:
    """XWayland 像素 / Gtk 逻辑像素。

    GNOME 开了缩放时，XWayland 的根窗口比逻辑桌面大（本机 4096×1440 的逻辑桌面
    对应 8192×2880 的 X 屏幕，正好 2 倍）。HUD、贴图这些用 X11 定位的窗口如果直接拿
    逻辑坐标去 move，就会落在一半的位置、甚至是另一块屏上。
    """
    logical_width, logical_height = logical_size
    if logical_width <= 0 or logical_height <= 0:
        return (1.0, 1.0)
    conn = None
    try:
        conn = X11()
        width, height = conn.screen_size()
    except Exception:
        return (1.0, 1.0)
    finally:
        if conn is not None:
            conn.close()
    return (width / logical_width, height / logical_height)


def logical_desktop_size() -> tuple[int, int]:
    """当前逻辑桌面（Gtk 坐标）的宽高。"""
    try:
        from gi.repository import Gdk

        display = Gdk.Display.get_default()
        if display is None:
            return (0, 0)
        monitors = display.get_monitors()
        width = height = 0
        for index in range(monitors.get_n_items()):
            geometry = monitors.get_item(index).get_geometry()
            width = max(width, geometry.x + geometry.width)
            height = max(height, geometry.y + geometry.height)
        return (width, height)
    except Exception:
        return (0, 0)


def x11_env() -> dict:
    """返回带 XAUTHORITY 的环境（从 mutter 的 Xwayland cookie 里找）。"""
    import glob
    import os

    env = dict(os.environ)
    if env.get("XAUTHORITY") and os.path.exists(env["XAUTHORITY"]):
        return env
    candidates = glob.glob(f"/run/user/{os.getuid()}/.mutter-Xwaylandauth.*")
    candidates.append(os.path.expanduser("~/.Xauthority"))
    for candidate in candidates:
        if os.path.exists(candidate):
            env["XAUTHORITY"] = candidate
            break
    return env
