"""全局快捷键 portal（GNOME 50 实现）。

GNOME 的后端把绑定交给 ``org.gnome.Settings.GlobalShortcutsProvider``，
由它在系统界面里让用户确认/改键，然后用 shell 的 GrabAccelerators 真正抓键。
好处：不修改用户的系统设置，冲突由桌面自己处理。

注意两个 GNOME 50 的坑：

1. 应用 id 必须已经通过 ``org.freedesktop.host.portal.Registry`` 注册；
2. ``$XDG_DATA_HOME/applications/<app id>.desktop`` 必须存在。

任一条件不满足，BindShortcuts 会直接失败。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from gi.repository import GLib

from ..log import get_logger
from .bus import PORTAL_PATH, PortalBus, PortalError, PortalResult, PortalRequest, tuple_variant, vardict

log = get_logger("portal.shortcuts")

IFACE = "org.freedesktop.portal.GlobalShortcuts"
SESSION_IFACE = "org.freedesktop.portal.Session"


@dataclass
class BoundShortcut:
    action: str
    description: str = ""
    trigger: str = ""


def shortcuts_variant(requested: list[tuple[str, str, str]]) -> GLib.Variant:
    """``[(id, 描述, 首选键)]`` → portal 的 ``a(sa{sv})``。"""
    entries = []
    for action, description, trigger in requested:
        options = {"description": GLib.Variant("s", description)}
        if trigger:
            options["preferred_trigger"] = GLib.Variant("s", trigger)
        entries.append((action, options))
    return GLib.Variant("a(sa{sv})", entries)


class ShortcutPortal:
    def __init__(self, bus: PortalBus) -> None:
        self.bus = bus
        self.session_handle = ""
        self.bound: list[BoundShortcut] = []
        self.last_error: str | None = None
        self._activated_cb: Callable[[str, str | None, int], None] | None = None
        self._subscriptions: list[int] = []
        self._pending: list[PortalRequest] = []
        self._bind_done: Callable[[list[BoundShortcut]], None] | None = None
        self._bind_error: Callable[[str, bool], None] | None = None
        # 我们自己主动关闭（退出程序、换后端）时，在途请求会以「已取消」回调。
        # 那不是失败，绝不能往上报告——否则上层会把"上次退出"记成"用户拒绝了授权"，
        # 下一次启动就不再尝试绑定，表现就是"快捷键突然没反应"。
        self._closing = False

    # -- 绑定 -----------------------------------------------------------
    def bind(self, requested: list[tuple[str, str, str]],
             on_activated: Callable[[str, str | None, int], None],
             on_bound: Callable[[list[BoundShortcut]], None],
             on_error: Callable[[str, bool], None]) -> None:
        """``requested`` 是 ``(动作 id, 描述, 首选键位)`` 列表。"""
        # 一个会话只能 Bind 一次；重新绑定时先关掉旧会话
        if self.session_handle:
            try:
                self.bus.call(self.session_handle, SESSION_IFACE, "Close", None, timeout=2000)
            except PortalError:
                pass
            self.session_handle = ""
        self._activated_cb = on_activated
        self._bind_done = on_bound
        self._bind_error = on_error
        self._closing = False
        self._subscribe_activated()

        def create_call(token: str) -> str:
            options = {
                "handle_token": GLib.Variant("s", token),
                "session_handle_token": GLib.Variant("s", token.replace("shotx_", "s_")),
            }
            reply = self.bus.call(PORTAL_PATH, IFACE, "CreateSession",
                                  vardict(options), reply_type="(o)")
            return reply.unpack()[0]

        def created(result: PortalResult) -> None:
            if self._closing:
                return
            if not result.ok:
                if result.cancelled:
                    self._fail("你在系统对话框里取消了「绑定快捷键」，快捷键这次没生效",
                               declined=True)
                else:
                    self._fail(result.error or "无法创建快捷键会话")
                return
            self.session_handle = result.results.get("session_handle", "")
            if not self.session_handle:
                self._fail("portal 没有返回快捷键会话")
                return
            self._subscribe_closed()
            self._do_bind(requested)

        request = self.bus.request(create_call, created, timeout=20)
        self._pending.append(request)

    def _do_bind(self, requested: list[tuple[str, str, str]]) -> None:
        shortcuts = shortcuts_variant(requested)

        def method_call(token: str) -> str:
            params = tuple_variant(
                GLib.Variant("o", self.session_handle),
                shortcuts,
                GLib.Variant("s", ""),
                vardict({"handle_token": GLib.Variant("s", token)}),
            )
            reply = self.bus.call(PORTAL_PATH, IFACE, "BindShortcuts", params, reply_type="(o)")
            return reply.unpack()[0]

        def bound(result: PortalResult) -> None:
            if self._closing:
                return
            if not result.ok:
                if result.cancelled:
                    self._fail("你在系统对话框里取消了「绑定快捷键」，快捷键这次没生效",
                               declined=True)
                else:
                    self._fail(result.error or "绑定快捷键失败（系统可能拒绝了应用身份）")
                return
            self.bound = parse_bound(result.results.get("shortcuts") or [])
            log.info("快捷键已绑定：%s", ", ".join(f"{b.action}={b.trigger}" for b in self.bound))
            if self._bind_done:
                self._bind_done(self.bound)

        # 用户要在系统对话框里确认，给足时间
        self._pending.append(self.bus.request(method_call, bound, timeout=300))

    def _fail(self, message: str, declined: bool = False) -> None:
        """``declined`` 表示用户在系统对话框里明确点了取消，= 这次不要。

        只有这种情况才该让上层关掉"下次自动重试"；环境问题留下的失败必须能重试。
        """
        if self._closing:
            log.debug("绑定过程中被我们自己关掉了，不算失败：%s", message)
            return
        self.last_error = message
        log.warning("快捷键后端失败：%s", message)
        if self._bind_error:
            self._bind_error(message, declined)

    # -- 运行时 ---------------------------------------------------------
    def configure(self) -> None:
        """打开系统的快捷键配置界面。"""
        if not self.session_handle:
            return
        try:
            self.bus.call(
                PORTAL_PATH, IFACE, "ConfigureShortcuts",
                tuple_variant(GLib.Variant("o", self.session_handle),
                              GLib.Variant("s", ""), vardict({})), timeout=5000,
            )
        except PortalError as exc:
            log.warning("打开快捷键配置失败：%s", exc)

    def refresh(self) -> None:
        if not self.session_handle:
            return

        def method_call(token: str) -> str:
            reply = self.bus.call(
                PORTAL_PATH, IFACE, "ListShortcuts",
                tuple_variant(GLib.Variant("o", self.session_handle),
                              vardict({"handle_token": GLib.Variant("s", token)})),
                reply_type="(o)")
            return reply.unpack()[0]

        def done(result: PortalResult) -> None:
            if self._closing:
                return
            if result.ok:
                self.bound = parse_bound(result.results.get("shortcuts") or [])
                if self._bind_done:
                    self._bind_done(self.bound)

        self._pending.append(self.bus.request(method_call, done, timeout=20))

    def _subscribe_activated(self) -> None:
        if self._subscriptions:
            return
        self._subscriptions.append(self.bus.subscribe(
            "org.freedesktop.portal.Desktop", IFACE, "Activated", self._on_activated,
            object_path=PORTAL_PATH,
        ))
        self._subscriptions.append(self.bus.subscribe(
            "org.freedesktop.portal.Desktop", IFACE, "ShortcutsChanged", self._on_changed,
            object_path=PORTAL_PATH,
        ))

    def _on_activated(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        try:
            _session, action, timestamp, options = params.unpack()
        except Exception:
            return
        token = None
        if isinstance(options, dict):
            token = options.get("activation_token")
        log.info("快捷键触发：%s（激活令牌：%s）", action, "有" if token else "无")
        if self._activated_cb:
            try:
                self._activated_cb(action, token, int(timestamp or 0))
            except Exception:
                log.exception("快捷键回调异常")

    def _on_changed(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        try:
            _session, shortcuts = params.unpack()
        except Exception:
            return
        self.bound = parse_bound(shortcuts or [])
        log.info("快捷键被系统修改：%s", [(b.action, b.trigger) for b in self.bound])
        if self._bind_done:
            self._bind_done(self.bound)

    def _subscribe_closed(self) -> None:
        try:
            self._subscriptions.append(self.bus.subscribe(
                "org.freedesktop.portal.Desktop", SESSION_IFACE, "Closed",
                self._on_closed, object_path=self.session_handle,
            ))
        except Exception:
            pass

    def _on_closed(self, *_args) -> None:
        if self._closing:
            return
        log.warning("快捷键会话被关闭（用户撤销授权？）")
        self.session_handle = ""
        self.bound = []
        if self._bind_error:
            self._bind_error("快捷键授权已被撤销", False)

    def close(self) -> None:
        # 先立旗子再取消：取消会把在途请求以「已取消」回调回来，
        # 那一步不能当成"绑定失败"。
        self._closing = True
        for request in self._pending:
            request.cancel()
        self._pending.clear()
        if self.session_handle:
            try:
                self.bus.call(self.session_handle, SESSION_IFACE, "Close", None, timeout=2000)
            except PortalError:
                pass
            self.session_handle = ""
        for subscription in self._subscriptions:
            self.bus.unsubscribe(subscription)
        self._subscriptions.clear()


def parse_bound(value) -> list[BoundShortcut]:
    result: list[BoundShortcut] = []
    for item in value or []:
        try:
            action, props = item
        except (TypeError, ValueError):
            continue
        props = props or {}
        result.append(BoundShortcut(
            action=str(action),
            description=str(props.get("description") or ""),
            trigger=str(props.get("trigger_description") or ""),
        ))
    return result
