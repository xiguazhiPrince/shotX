"""截图 portal。

GNOME 的 Screenshot v2 在**第一次**非交互调用时会弹一个自己的确认对话框
（显示截图预览 + 「共享给 <应用>」），用户同意后由 portal 的权限存储记住；
之后同一应用通常不再询问。这正是设计稿里「首次授权」那张状态卡的来源。

失败时不能静默降级到 X11 抓屏：Wayland 下 X11 根窗口看不到原生 Wayland 应用。
"""

from __future__ import annotations

from typing import Callable

from gi.repository import GLib

from ..log import get_logger
from .bus import PortalBus, PortalError, PortalResult, PortalRequest, tuple_variant

log = get_logger("portal.screenshot")

IFACE = "org.freedesktop.portal.Screenshot"


def screenshot_options(token: str, interactive: bool, modal: bool) -> GLib.Variant:
    return GLib.Variant("a{sv}", {
        "handle_token": GLib.Variant("s", token),
        "interactive": GLib.Variant("b", bool(interactive)),
        "modal": GLib.Variant("b", bool(modal)),
    })


class ScreenshotPortal:
    def __init__(self, bus: PortalBus) -> None:
        self.bus = bus
        self.last_error: str | None = None

    def take(self, callback: Callable[[PortalResult], None], *, interactive: bool = False,
             modal: bool = True, parent_window: str = "", timeout: float = 90.0) -> PortalRequest:
        def method_call(token: str) -> str:
            reply = self.bus.call(
                "/org/freedesktop/portal/desktop",
                IFACE,
                "Screenshot",
                tuple_variant(GLib.Variant("s", parent_window),
                              screenshot_options(token, interactive, modal)),
                reply_type="(o)",
            )
            return reply.unpack()[0]

        def on_response(result: PortalResult) -> None:
            if result.ok and result.results.get("uri"):
                log.info("截图 portal 返回：%s", result.results["uri"])
            elif result.error:
                self.last_error = result.error
                log.warning("截图 portal 失败：%s", result.error)
            callback(result)

        return self.bus.request(method_call, on_response, timeout=timeout)
