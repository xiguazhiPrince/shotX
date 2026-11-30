"""portal 的 D-Bus 底座。

要点：

- 请求（Request）是异步的：方法调用立刻返回一个 handle，
  结果通过 ``org.freedesktop.portal.Request.Response`` 信号送回。
- 为了不丢响应，我们在**方法调用之前**就用自己生成的 handle_token
  预测出请求路径并订阅，而不是等调用返回后再订阅。
- 所有回调都在 GLib 主循环里执行，UI 不会被阻塞。
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import Callable

from gi.repository import Gio, GLib

from .. import APP_ID
from ..log import get_logger

log = get_logger("portal")

PORTAL_NAME = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
REQUEST_IFACE = "org.freedesktop.portal.Request"


class PortalError(RuntimeError):
    pass


@dataclass
class PortalResult:
    status: int = 2
    results: dict = field(default_factory=dict)
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == 0

    @property
    def cancelled(self) -> bool:
        return self.status == 1


def new_token(prefix: str = "shotx") -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


def vardict(items: dict) -> GLib.Variant:
    return GLib.Variant("a{sv}", items)


def as_params(value: GLib.Variant | None) -> GLib.Variant | None:
    """D-Bus 方法参数必须是 tuple；``a{sv}`` 这里会自动包成 ``(a{sv})``。"""
    if value is None:
        return None
    if value.get_type_string().startswith("("):
        return value
    return GLib.Variant.new_tuple(value)


def tuple_variant(*values: GLib.Variant) -> GLib.Variant:
    """把若干 Variant 组成一个 tuple。

    直接把 Variant 塞进 ``GLib.Variant("(oa{sv})", ...)`` 是行不通的，
    PyGObject 会静默地造出错误的值；用 builder 才可靠。
    """
    signature = "(" + "".join(value.get_type_string() for value in values) + ")"
    builder = GLib.VariantBuilder.new(GLib.VariantType.new(signature))
    for value in values:
        builder.add_value(value)
    return builder.end()


class PortalRequest:
    """一次 portal 请求的生命周期。

    ``callback`` 只会被调用一次，参数是 :class:`PortalResult`。
    """

    def __init__(self, bus: "PortalBus", path: str, callback: Callable[[PortalResult], None],
                 timeout_seconds: float = 90.0, close_on_timeout: bool = True,
                 subscribe: bool = True) -> None:
        self.bus = bus
        self.path = path
        self.callback = callback
        self.timeout_seconds = timeout_seconds
        self.close_on_timeout = close_on_timeout
        self._done = False
        self._subscription = 0
        self._extra_subscription = 0
        self._timeout_id = 0
        if subscribe:
            self._subscribe()
            self._arm_timeout()

    def _arm_timeout(self) -> None:
        if self.timeout_seconds and not self._timeout_id:
            self._timeout_id = GLib.timeout_add(int(self.timeout_seconds * 1000), self._on_timeout)

    def add_extra_path(self, path: str) -> None:
        """portal 返回的 handle 与预测不一致时，补一个订阅。"""
        if not path or path == self.path or self._done or self._extra_subscription:
            return
        try:
            self._extra_subscription = self.bus.connection.signal_subscribe(
                PORTAL_NAME, REQUEST_IFACE, "Response", path, None,
                Gio.DBusSignalFlags.NONE,
                lambda *args: self._on_response(*args),
            )
        except GLib.Error:
            pass

    @property
    def done(self) -> bool:
        return self._done

    def _subscribe(self) -> None:
        try:
            self._subscription = self.bus.connection.signal_subscribe(
                PORTAL_NAME,
                REQUEST_IFACE,
                "Response",
                self.path,
                None,
                Gio.DBusSignalFlags.NONE,
                self._on_response,
            )
        except GLib.Error as exc:  # pragma: no cover - 只会在 D-Bus 异常时发生
            log.error("订阅 portal 响应失败：%s", exc)
            GLib.idle_add(self._finish, PortalResult(status=2, error=str(exc)))

    def _on_response(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        try:
            status, results = params.unpack()
        except Exception:
            status, results = 2, {}
        clean: dict = {}
        for key, value in results.items():
            try:
                clean[key] = value.unpack() if isinstance(value, GLib.Variant) else value
            except Exception:
                clean[key] = None
        GLib.idle_add(self._finish, PortalResult(status=status, results=clean))

    def _on_timeout(self) -> bool:
        self._timeout_id = 0
        if self._done:
            return False
        log.warning("portal 请求超时：%s", self.path)
        if self.close_on_timeout:
            try:
                self.bus.call(self.path, REQUEST_IFACE, "Close", None, timeout=3)
            except Exception:
                pass
        self._finish(PortalResult(status=2, error="请求超时"))
        return False

    def _finish(self, result: PortalResult) -> bool:
        if self._done:
            return False
        self._done = True
        if self._timeout_id:
            GLib.source_remove(self._timeout_id)
            self._timeout_id = 0
        for subscription in (self._subscription, self._extra_subscription):
            if subscription:
                try:
                    self.bus.connection.signal_unsubscribe(subscription)
                except Exception:
                    pass
        self._subscription = 0
        self._extra_subscription = 0
        try:
            self.callback(result)
        except Exception:
            log.exception("portal 回调异常")
        return False

    def cancel(self) -> None:
        if self._done:
            return
        try:
            self.bus.call(self.path, REQUEST_IFACE, "Close", None, timeout=3)
        except Exception:
            pass
        self._finish(PortalResult(status=1, error="已取消"))


class PortalBus:
    """会话总线 + 常用调用工具。"""

    def __init__(self, connection: Gio.DBusConnection | None = None) -> None:
        self.connection = connection or Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.unique_name = self.connection.get_unique_name() or ""
        self.app_id = APP_ID

    # -- 基础调用 -------------------------------------------------------
    def call(self, path: str, interface: str, method: str,
             params: GLib.Variant | None = None,
             reply_type: GLib.VariantType | str | None = None,
             timeout: int = 15000) -> GLib.Variant | None:
        try:
            reply = self.connection.call_sync(
                PORTAL_NAME,
                path,
                interface,
                method,
                as_params(params),
                GLib.VariantType.new(reply_type.__str__()) if isinstance(reply_type, GLib.VariantType) else (
                    GLib.VariantType.new(reply_type) if reply_type else None
                ),
                Gio.DBusCallFlags.NONE,
                timeout,
                None,
            )
            if reply is None and reply_type:
                raise PortalError(f"{interface}.{method} 没有返回结果")
            return reply
        except GLib.Error as exc:
            raise PortalError(f"{interface}.{method} 失败：{exc.message}") from exc

    def call_with_fd(self, path: str, interface: str, method: str,
                     params: GLib.Variant | None, reply_type: str) -> tuple[GLib.Variant, object]:
        try:
            reply, fd_list = self.connection.call_with_unix_fd_list_sync(
                PORTAL_NAME, path, interface, method, as_params(params),
                GLib.VariantType.new(reply_type), Gio.DBusCallFlags.NONE, 15000, None, None,
            )
            return reply, fd_list
        except GLib.Error as exc:
            raise PortalError(f"{interface}.{method} 失败：{exc.message}") from exc

    def request(self, method_call: Callable[[str], str],
                callback: Callable[[PortalResult], None],
                timeout: float = 90.0) -> PortalRequest:
        """执行一个返回 Request 的调用并监听结果。

        ``method_call(handle_token)`` 负责真正发起调用并返回 handle 路径。
        """
        token = new_token()
        predicted = self.predict_request_path(token)
        # 先订阅，再调用
        pending = PortalRequest(self, predicted, callback, timeout_seconds=timeout)
        try:
            handle = method_call(token)
        except Exception as exc:
            pending._finish(PortalResult(status=2, error=str(exc)))
            return pending
        if handle and handle != predicted:
            log.debug("portal 返回的 handle 与预测不同：%s vs %s", handle, predicted)
            pending.add_extra_path(handle)
        pending.path = handle or predicted
        return pending

    def predict_request_path(self, token: str) -> str:
        sender = self.unique_name.lstrip(":").replace(".", "_")
        return f"{PORTAL_PATH}/request/{sender}/{token}"

    # -- 宿主应用注册 ---------------------------------------------------
    def register_host_app(self, app_id: str = APP_ID) -> bool:
        """把本连接登记成 ``app_id``。

        GNOME 50 对 GlobalShortcuts 有要求：app id 必须是反向域名，
        且 ``$XDG_DATA_HOME/applications/<app_id>.desktop`` 存在，
        否则 portal 会拒绝。注册必须在任何其他 portal 调用之前完成。
        """
        try:
            self.call(
                PORTAL_PATH,
                "org.freedesktop.host.portal.Registry",
                "Register",
                GLib.Variant("(sa{sv})", (app_id, {})),
                timeout=5000,
            )
            log.info("已向 portal 注册宿主应用：%s", app_id)
            return True
        except PortalError as exc:
            log.warning("宿主应用注册失败（可能缺少 desktop 条目）：%s", exc)
            return False

    # -- 信号 -----------------------------------------------------------
    def subscribe(self, sender: str, interface: str, member: str,
                  callback, object_path: str | None = None) -> int:
        return self.connection.signal_subscribe(
            sender, interface, member, object_path, None,
            Gio.DBusSignalFlags.NONE, callback,
        )

    def unsubscribe(self, subscription: int) -> None:
        try:
            self.connection.signal_unsubscribe(subscription)
        except Exception:
            pass
