"""托盘：直接实现 StatusNotifierItem + DBusMenu。

不依赖 libappindicator 的 GI 绑定（本机没装），也不引入额外依赖。
GNOME 需要启用 AppIndicators 扩展才显示托盘图标；没有宿主时静默降级。
"""

from __future__ import annotations

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib

from .log import get_logger

log = get_logger("tray")

WATCHER = "org.kde.StatusNotifierWatcher"
WATCHER_PATH = "/StatusNotifierWatcher"
ITEM_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"

SNI_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <method name="Activate">
      <arg type="i" direction="in"/><arg type="i" direction="in"/>
    </method>
    <method name="SecondaryActivate">
      <arg type="i" direction="in"/><arg type="i" direction="in"/>
    </method>
    <method name="ContextMenu">
      <arg type="i" direction="in"/><arg type="i" direction="in"/>
    </method>
    <signal name="NewIcon"/>
    <signal name="NewStatus"><arg type="s"/></signal>
  </interface>
  <interface name="com.canonical.dbusmenu">
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <method name="GetLayout">
      <arg type="i" direction="in"/>
      <arg type="i" direction="in"/>
      <arg type="as" direction="in"/>
      <arg type="u" direction="out"/>
      <arg type="(ia{sv}av)" direction="out"/>
    </method>
    <method name="Event">
      <arg type="i" direction="in"/>
      <arg type="s" direction="in"/>
      <arg type="v" direction="in"/>
      <arg type="u" direction="in"/>
    </method>
    <method name="AboutToShow">
      <arg type="i" direction="in"/>
      <arg type="b" direction="out"/>
    </method>
    <signal name="LayoutUpdated">
      <arg type="u"/><arg type="i"/>
    </signal>
  </interface>
</node>
"""


def _icon_pixmap(size: int = 22) -> list[tuple[int, int, bytes]]:
    """画一个简单的琥珀色圆角方块图标，返回 SNI 需要的 ARGB32。"""
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, size - 1, size - 1), radius=max(4, size // 5),
                           fill=(245, 165, 36, 255))
    inset = max(4, size // 4)
    stroke = max(1, size // 12)
    color = (26, 18, 4, 255)
    draw.ellipse((size // 2 - size // 6, size // 2 - size // 6,
                  size // 2 + size // 6, size // 2 + size // 6), outline=color, width=stroke)
    draw.line((inset, inset + 3, inset, inset), fill=color, width=stroke)
    draw.line((inset, inset, inset + 3, inset), fill=color, width=stroke)
    draw.line((size - inset, inset + 3, size - inset, inset), fill=color, width=stroke)
    draw.line((size - inset, inset, size - inset - 3, inset), fill=color, width=stroke)
    draw.line((inset, size - inset - 3, inset, size - inset), fill=color, width=stroke)
    draw.line((inset, size - inset, inset + 3, size - inset), fill=color, width=stroke)
    draw.line((size - inset, size - inset - 3, size - inset, size - inset), fill=color, width=stroke)
    draw.line((size - inset, size - inset, size - inset - 3, size - inset), fill=color, width=stroke)

    raw = image.tobytes()
    argb = bytearray(size * size * 4)
    for index in range(size * size):
        r, g, b, a = raw[index * 4:index * 4 + 4]
        argb[index * 4:index * 4 + 4] = bytes((a, r, g, b))
    return [(size, size, bytes(argb))]


class Tray:
    def __init__(self, app) -> None:
        self.app = app
        self.bus = app.bus.connection
        self.node_info = Gio.DBusNodeInfo.new_for_xml(SNI_XML)
        self.sni_info = self.node_info.lookup_interface("org.kde.StatusNotifierItem")
        self.menu_info = self.node_info.lookup_interface("com.canonical.dbusmenu")
        self.registered = False
        self._watcher_sub = 0
        self._item_reg = 0
        self._menu_reg = 0
        self.menu_items = [
            (1, "截图", "capture-area"),
            (2, "录制", "record"),
            (3, "贴图", "pin"),
            (4, "", None),
            (5, "打开控制中心", "window"),
            (6, "设置", "settings"),
            (7, "最近保存", "recent"),
            (8, "", None),
            (9, "退出", "quit"),
        ]
        self._action_map = {item[0]: item[2] for item in self.menu_items if item[2]}

    # -- 生命周期 -------------------------------------------------------
    def start(self) -> bool:
        if not self._watcher_available():
            log.info("没有 StatusNotifierWatcher，托盘不可用")
            self._watch_watcher()
            return False
        try:
            self._register_objects()
            self._register_with_watcher()
            self.registered = True
            log.info("托盘图标已注册")
            return True
        except GLib.Error as exc:
            log.warning("托盘注册失败：%s", exc.message)
            self.registered = False
            return False

    def stop(self) -> None:
        for reg in (self._item_reg, self._menu_reg):
            if reg:
                try:
                    self.bus.unregister_object(reg)
                except Exception:
                    pass
        self._item_reg = self._menu_reg = 0
        if self._watcher_sub:
            self.bus.signal_unsubscribe(self._watcher_sub)
            self._watcher_sub = 0
        self.registered = False

    def _watcher_available(self) -> bool:
        try:
            reply = self.bus.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "NameHasOwner", GLib.Variant("(s)", (WATCHER,)),
                GLib.VariantType.new("(b)"), Gio.DBusCallFlags.NONE, 1000, None,
            )
            return bool(reply.unpack()[0])
        except GLib.Error:
            return False

    def _watch_watcher(self) -> None:
        if self._watcher_sub:
            return

        def changed(_conn, _sender, _path, _iface, _signal, params):
            name, _old, new = params.unpack()
            if name == WATCHER and new and not self.registered:
                GLib.idle_add(self.start)

        self._watcher_sub = self.bus.signal_subscribe(
            "org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
            "/org/freedesktop/DBus", None, Gio.DBusSignalFlags.NONE, changed,
        )

    def _register_objects(self) -> None:
        def sni_method(connection, sender, path, interface, method, params, invocation):
            if method in ("Activate", "SecondaryActivate"):
                GLib.idle_add(self.app.show_window)
                invocation.return_value(None)
            elif method == "ContextMenu":
                invocation.return_value(None)
            else:
                invocation.return_value(None)

        def sni_property(connection, sender, path, interface, prop):
            values = {
                "Category": GLib.Variant("s", "ApplicationStatus"),
                "Id": GLib.Variant("s", "io.github.shotx.ShotX"),
                "Title": GLib.Variant("s", "定格 ShotX"),
                "Status": GLib.Variant("s", "Active"),
                "IconName": GLib.Variant("s", "io.github.shotx.ShotX"),
                "IconPixmap": _pixmap_variant(),
                "ToolTip": _tooltip_variant(),
                "Menu": GLib.Variant("o", MENU_PATH),
                "ItemIsMenu": GLib.Variant("b", False),
            }
            return values.get(prop)

        self._item_reg = self.bus.register_object(
            ITEM_PATH, self.sni_info, sni_method, sni_property, None,
        )

        def menu_method(connection, sender, path, interface, method, params, invocation):
            if method == "GetLayout":
                parent_id, _depth, _props = params.unpack()
                revision = 1
                layout = self._layout_variant(int(parent_id))
                invocation.return_value(GLib.Variant("(u(ia{sv}av))", (revision, layout)))
            elif method == "Event":
                item_id, event_id, _data, _timestamp = params.unpack()
                if event_id == "clicked":
                    action = self._action_map.get(int(item_id))
                    if action:
                        GLib.idle_add(self._dispatch, action)
                invocation.return_value(None)
            elif method == "AboutToShow":
                invocation.return_value(GLib.Variant("(b)", (False,)))
            else:
                invocation.return_value(None)

        def menu_property(connection, sender, path, interface, prop):
            values = {
                "Version": GLib.Variant("u", 3),
                "TextDirection": GLib.Variant("s", "ltr"),
                "Status": GLib.Variant("s", "normal"),
            }
            return values.get(prop)

        self._menu_reg = self.bus.register_object(
            MENU_PATH, self.menu_info, menu_method, menu_property, None,
        )

    def _layout_variant(self, parent_id: int):
        children = []
        if parent_id == 0:
            separator_id = -1
            for item_id, label, _action in self.menu_items:
                if not label:
                    node = (separator_id, {"type": GLib.Variant("s", "separator")}, [])
                    separator_id -= 1
                else:
                    props = {
                        "label": GLib.Variant("s", label),
                        "enabled": GLib.Variant("b", True),
                        "visible": GLib.Variant("b", True),
                    }
                    node = (item_id, props, [])
                children.append(GLib.Variant("(ia{sv}av)", node))
        root = (0, {"children-display": GLib.Variant("s", "submenu")}, children)
        return root

    def _dispatch(self, action: str) -> None:
        if action == "window":
            self.app.show_window()
        elif action == "capture-area":
            self.app.start_capture("area")
        elif action == "record":
            self.app.start_record()
        elif action == "pin":
            self.app.pin_from_clipboard()
        elif action == "settings":
            self.app.show_page("settings")
        elif action == "recent":
            self.app.show_page("recent")
        elif action == "quit":
            self.app.quit_app()

    def _register_with_watcher(self) -> None:
        self.bus.call_sync(
            WATCHER, WATCHER_PATH, WATCHER, "RegisterStatusNotifierItem",
            GLib.Variant("(s)", (self.bus.get_unique_name(),)),
            None, Gio.DBusCallFlags.NONE, 3000, None,
        )


def _pixmap_variant(size: int = 22) -> GLib.Variant:
    return GLib.Variant("a(iiay)", _icon_pixmap(size))


def _tooltip_variant() -> GLib.Variant:
    return GLib.Variant("(sa(iiay)ss)", (
        "io.github.shotx.ShotX", _icon_pixmap(22), "定格 ShotX",
        "截图 / 录制 / 贴图",
    ))
