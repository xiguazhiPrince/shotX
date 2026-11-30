"""录屏 / 取帧 portal。

为什么截图也用它？

- Screenshot portal 不提供"指定监视器"和"指定窗口"，而且每次非交互调用
  都可能弹 portal 自己的对话框；
- ScreenCast 能给出**每块屏幕原生分辨率**的帧，天然支持混合 DPI，
  还能用 restore token 在本次登录内免二次授权，正好对上设计稿的授权状态。

会话流程：CreateSession → SelectSources → Start → OpenPipeWireRemote。
拿到 PipeWire fd 后，用 GStreamer 的 ``pipewiresrc fd=… path=<node>`` 取帧。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Callable, Sequence

from gi.repository import GLib

from ..log import get_logger
from .bus import PortalBus, PortalError, PortalResult, PortalRequest, tuple_variant, vardict

log = get_logger("portal.screencast")

IFACE = "org.freedesktop.portal.ScreenCast"
SESSION_IFACE = "org.freedesktop.portal.Session"

SOURCE_MONITOR = 1
SOURCE_WINDOW = 2

CURSOR_HIDDEN = 1
CURSOR_EMBEDDED = 2
CURSOR_METADATA = 4

PERSIST_NONE = 0
PERSIST_TRANSIENT = 1
PERSIST_PERSISTENT = 2


@dataclass
class Stream:
    node_id: int
    width: int
    height: int
    x: int = 0
    y: int = 0
    source_type: int = SOURCE_MONITOR
    mapping_id: str = ""


@dataclass
class StartResult:
    ok: bool = False
    cancelled: bool = False
    error: str | None = None
    streams: list[Stream] = field(default_factory=list)
    restore_token: str = ""
    session_handle: str = ""
    fd: int | None = None


class ScreenCastSession:
    """一次已启动的 screencast 会话；负责关闭与持有 PipeWire fd。"""

    def __init__(self, bus: PortalBus, session_handle: str, result: StartResult) -> None:
        self.bus = bus
        self.session_handle = session_handle
        self.streams = result.streams
        self.restore_token = result.restore_token
        self.fd = result.fd
        self._closed = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None
        try:
            self.bus.call(self.session_handle, SESSION_IFACE, "Close", None, timeout=3000)
            log.debug("已关闭 screencast 会话 %s", self.session_handle)
        except PortalError as exc:
            log.debug("关闭会话失败（可能已关闭）：%s", exc)

    def open_remote(self) -> int:
        """再开一个独立的 PipeWire 远程 fd。

        多个 pipewiresrc 不能共用同一个已连接的 fd；每抓一块屏幕都应该新开一个。
        """
        reply, fd_list = self.bus.call_with_fd(
            "/org/freedesktop/portal/desktop", IFACE, "OpenPipeWireRemote",
            tuple_variant(GLib.Variant("o", self.session_handle), vardict({})), "(h)",
        )
        index = reply.unpack()[0]
        return os.dup(fd_list.get(index))

    def stream_for_monitor(self, x: int, y: int, width: int, height: int) -> Stream | None:
        """按位置找流；对不上就按尺寸；再不行返回第一条。"""
        for stream in self.streams:
            if stream.x == x and stream.y == y:
                return stream
        for stream in self.streams:
            if stream.width == width and stream.height == height:
                return stream
        return self.streams[0] if self.streams else None


def select_sources_variant(token: str, source_type: int, multiple: bool,
                          cursor_mode: int, persist_mode: int,
                          restore_token: str = "") -> GLib.Variant:
    """构造 SelectSources 的参数（纯函数，方便测试）。"""
    options = {
        "handle_token": GLib.Variant("s", token),
        "types": GLib.Variant("u", int(source_type)),
        "multiple": GLib.Variant("b", bool(multiple)),
        "cursor_mode": GLib.Variant("u", int(cursor_mode)),
        "persist_mode": GLib.Variant("u", int(persist_mode)),
    }
    if restore_token:
        options["restore_token"] = GLib.Variant("s", restore_token)
    return GLib.Variant("a{sv}", options)


class ScreenCastPortal:
    def __init__(self, bus: PortalBus) -> None:
        self.bus = bus
        self._pending: list[PortalRequest] = []

    def start(self, *, source_type: int = SOURCE_MONITOR, multiple: bool = True,
              restore_token: str = "", cursor_mode: int = CURSOR_EMBEDDED,
              persist_mode: int = PERSIST_PERSISTENT,
              callback: Callable[[StartResult], None]) -> "ScreenCastStart":
        """异步启动会话；``callback`` 在成功/失败后调用一次。"""
        return ScreenCastStart(self, source_type, multiple, restore_token, cursor_mode,
                               persist_mode, callback)

    def _request(self, method_call, callback, timeout: float = 120.0) -> PortalRequest:
        request = self.bus.request(method_call, callback, timeout=timeout)
        self._pending = [item for item in self._pending if not item.done]
        self._pending.append(request)
        return request

    def cancel_all(self) -> None:
        for request in self._pending:
            request.cancel()
        self._pending.clear()


class ScreenCastStart:
    """把四步异步流程串成一次调用。"""

    def __init__(self, portal: ScreenCastPortal, source_type: int, multiple: bool,
                 restore_token: str, cursor_mode: int, persist_mode: int,
                 callback: Callable[[StartResult], None]) -> None:
        self.portal = portal
        self.bus = portal.bus
        self.source_type = source_type
        self.multiple = multiple
        self.restore_token = restore_token
        self.cursor_mode = cursor_mode
        self.persist_mode = persist_mode
        self.callback = callback
        self.session_handle = ""
        self._done = False
        self._request: PortalRequest | None = None
        self._create()

    # -- 流程 -----------------------------------------------------------
    def _finish(self, result: StartResult) -> None:
        if self._done:
            return
        self._done = True
        if not result.session_handle:
            result.session_handle = self.session_handle
        if not result.ok and self.session_handle:
            try:
                self.bus.call(self.session_handle, SESSION_IFACE, "Close", None, timeout=2000)
            except PortalError:
                pass
        try:
            self.callback(result)
        except Exception:
            log.exception("screencast 回调异常")

    def _create(self) -> None:
        def method_call(token: str) -> str:
            options = {
                "handle_token": GLib.Variant("s", token),
                "session_handle_token": GLib.Variant("s", token.replace("shotx_", "s_")),
            }
            reply = self.bus.call(
                "/org/freedesktop/portal/desktop", IFACE, "CreateSession",
                vardict(options), reply_type="(o)",
            )
            return reply.unpack()[0]

        def done(result: PortalResult) -> None:
            if not result.ok:
                self._finish(StartResult(error=result.error or "创建共享会话失败",
                                         cancelled=result.cancelled))
                return
            self.session_handle = result.results.get("session_handle", "")
            if not self.session_handle:
                self._finish(StartResult(error="portal 没有返回会话句柄"))
                return
            log.info("screencast 会话已创建：%s", self.session_handle)
            self._select()

        self._request = self.portal._request(method_call, done)

    def _select(self) -> None:
        def method_call(token: str) -> str:
            options = select_sources_variant(
                token, self.source_type, self.multiple,
                self.cursor_mode, self.persist_mode, self.restore_token,
            )
            reply = self.bus.call(
                "/org/freedesktop/portal/desktop", IFACE, "SelectSources",
                tuple_variant(GLib.Variant("o", self.session_handle), options),
                reply_type="(o)",
            )
            return reply.unpack()[0]

        def done(result: PortalResult) -> None:
            if not result.ok:
                self._finish(StartResult(error=result.error or "选择共享来源失败",
                                         cancelled=result.cancelled))
                return
            self._start()

        self._request = self.portal._request(method_call, done)

    def _start(self) -> None:
        def method_call(token: str) -> str:
            reply = self.bus.call(
                "/org/freedesktop/portal/desktop", IFACE, "Start",
                tuple_variant(GLib.Variant("o", self.session_handle),
                              GLib.Variant("s", ""),
                              vardict({"handle_token": GLib.Variant("s", token)})),
                reply_type="(o)",
            )
            return reply.unpack()[0]

        def done(result: PortalResult) -> None:
            if not result.ok:
                self._finish(StartResult(error=result.error or "启动共享失败",
                                         cancelled=result.cancelled))
                return
            streams = parse_streams(result.results.get("streams") or [])
            restore = str(result.results.get("restore_token") or "")
            if not streams:
                self._finish(StartResult(error="portal 没有返回任何画面流"))
                return
            log.info("screencast 已启动：%d 条流，token=%s", len(streams), "有" if restore else "无")
            self._open_remote(streams, restore)

        self._request = self.portal._request(method_call, done)

    def _open_remote(self, streams: list[Stream], restore: str) -> None:
        try:
            reply, fd_list = self.bus.call_with_fd(
                "/org/freedesktop/portal/desktop", IFACE, "OpenPipeWireRemote",
                tuple_variant(GLib.Variant("o", self.session_handle), vardict({})), "(h)",
            )
            index = reply.unpack()[0]
            raw_fd = fd_list.get(index)
            fd = os.dup(raw_fd)
        except (PortalError, AttributeError, IndexError, TypeError) as exc:
            self._finish(StartResult(error=f"打开 PipeWire 远程失败：{exc}"))
            return
        self._finish(StartResult(ok=True, streams=streams, restore_token=restore, fd=fd))


def parse_streams(value) -> list[Stream]:
    """portal 的 ``a(ua{sv})`` → Stream 列表。"""
    streams: list[Stream] = []
    for item in value or []:
        try:
            node_id, props = item
        except (TypeError, ValueError):
            continue
        props = props or {}
        position = props.get("position") or (0, 0)
        size = props.get("size") or (0, 0)
        try:
            x, y = int(position[0]), int(position[1])
            width, height = int(size[0]), int(size[1])
        except (TypeError, ValueError, IndexError):
            x = y = width = height = 0
        streams.append(Stream(
            node_id=int(node_id),
            width=width,
            height=height,
            x=x,
            y=y,
            source_type=int(props.get("source_type") or SOURCE_MONITOR),
            mapping_id=str(props.get("mapping_id") or ""),
        ))
    return streams
