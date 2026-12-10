"""窗口悬停识别的 D-Bus 客户端。"""

from __future__ import annotations

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib

from ..log import get_logger
from ..model import Rect
from ..shell_picker import PICKER_BUS, PICKER_IFACE, PICKER_PATH

log = get_logger("picker")


class WindowPicker:
    """异步查询光标下的顶层窗口；扩展不在线时静默降级。"""

    def __init__(self) -> None:
        self._bus = None
        self._disabled = False
        self._errors = 0

    def _connection(self):
        if self._bus is None:
            try:
                self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            except GLib.Error:
                self._disabled = True
        return self._bus

    def query(self, x: float, y: float, callback) -> None:
        """callback(rect|None, app_id, title)，回调在主线程。"""
        if self._disabled:
            callback(None, "", "")
            return
        bus = self._connection()
        if bus is None:
            callback(None, "", "")
            return

        def done(connection, result) -> None:
            try:
                reply = connection.call_finish(result)
                left, top, width, height, app_id, title = reply.unpack()
            except GLib.Error as exc:
                self._errors += 1
                if self._errors == 1:
                    log.info("窗口识别扩展暂不可用：%s", exc.message)
                if self._errors >= 3:
                    self._disabled = True
                callback(None, "", "")
                return
            self._errors = 0
            if width <= 0 or height <= 0:
                callback(None, app_id or "", title or "")
                return
            callback(
                Rect(int(left), int(top), int(width), int(height)),
                app_id or "",
                title or "",
            )

        bus.call(
            PICKER_BUS,
            PICKER_PATH,
            PICKER_IFACE,
            "WindowAt",
            GLib.Variant("(dd)", (float(x), float(y))),
            None,
            Gio.DBusCallFlags.NONE,
            250,
            None,
            done,
        )
