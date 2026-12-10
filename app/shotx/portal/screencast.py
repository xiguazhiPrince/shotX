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
    # Start 应答里有 streams 属性却一条流都没有：多半是恢复的授权已经对不上
    # 现在的屏幕布局（拔插显示器、睡眠唤醒后 mutter 重置了监视器）。
    empty_streams: bool = False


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

    def start_sequence(self, *, cursor_mode: int = CURSOR_METADATA,
                       source_type: int = SOURCE_MONITOR,
                       restore_token: str | None = None,
                       callback: Callable[[StartResult], None],
                       start_cls: type | None = None) -> "ScreenCastSequence":
        """要全所有屏幕的会话；一条流一条流地凑，直到凑不齐为止。"""
        return ScreenCastSequence(self, callback, cursor_mode=cursor_mode,
                                  source_type=source_type, restore_token=restore_token,
                                  start_cls=start_cls)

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
    """把四步异步流程串成一次调用。

    一个对象只能用一次；要「选一块、再要剩下的」，就一个来源一个对象地串起来
    （见 :class:`ScreenCastSequence`）。
    """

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

    # -- 控制 -----------------------------------------------------------
    @property
    def done(self) -> bool:
        return self._done

    def close_if_pending(self) -> None:
        """放弃这次启动：撤掉还没回来的请求，关掉已经建好的空会话。

        主要用在「拿到一条流之后又要重新选」的场合：SELECT_ONE 时 mutter 会立刻
        返回手里那一条流，但它的对话框还开着；不撤掉的话下一个会话会排在它后面。
        """
        if self._done:
            return
        self._done = True
        if self._request is not None and not self._request.done:
            self._request.cancel()
        self._request = None
        if self.session_handle:
            try:
                self.bus.call(self.session_handle, SESSION_IFACE, "Close", None, timeout=2000)
            except PortalError:
                pass
            self.session_handle = ""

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
            if self._done:
                return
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
            if self._done:
                return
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
            if self._done:
                return
            if not result.ok:
                self._finish(StartResult(error=result.error or "启动共享失败",
                                         cancelled=result.cancelled))
                return
            streams = parse_streams(result.results.get("streams") or [])
            restore = str(result.results.get("restore_token") or "")
            if not streams:
                # Portal 文档允许 Start 认领成功但一条流都没有；这不该当成致命错误，
                # 调用方需要靠它决定「放弃恢复 token、重新问一次」。
                log.warning("screencast 已启动，但 portal 没有返回任何画面流")
                self._finish(StartResult(
                    error="portal 没有返回任何画面流",
                    restore_token=restore,
                    empty_streams="streams" in result.results,
                ))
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


MAX_SEQUENCE_ATTEMPTS = 8


def stream_key(stream: Stream) -> tuple:
    """认一个流「是哪块屏」：位置 + 尺寸 + 类型，足够区分多屏。"""
    return (stream.source_type, stream.x, stream.y, stream.width, stream.height)


def merge_streams(known: list[Stream], seen: set, streams: Sequence[Stream]) -> bool:
    """把新流并进 ``known``；返回是否真的多了一块从没见过的屏。

    portal 每轮都可能重复给同一块屏，只有看到新屏幕才值得再问一次，否则会死循环。
    """
    added = False
    for stream in streams:
        key = stream_key(stream)
        if key in seen:
            continue
        seen.add(key)
        if any(stream_key(s) == key for s in known):
            continue
        known.append(stream)
        added = True
    return added


def is_unsupported_persist_mode(error: str | None) -> bool:
    """portal 说「这个 persist_mode 不认识」：说明它只支持 PERSISTENT 那一栏。"""
    text = (error or "").lower()
    return "persist mode" in text or "invalid argument" in text


class ScreenCastSequence:
    """一次「选一次，但要拿全所有屏幕」的启动序列。

    为什么要这么做：

    - 用户在系统对话框里点「共享整个屏幕」时只选了一块屏，``multiple`` 说得再响，
      portal 也只返回一条流，另一块屏永远截不到；
    - ``restore_token`` 记住的是「上一次点了哪块屏」。拔插显示器、睡眠唤醒以后
      mutter 重新排了监视器，记住的那条流可能直接消失，甚至一条流都不给。

    所以这里的策略是：``SELECT_ONE`` 先让用户点一次（或者恢复上次的选择），拿到
    一条流；换一个 ``persist_mode`` 再问，让剩下的屏幕被自动认领；直到没有新流为止。
    不同 ``persist_mode`` 对应 GNOME 记忆里不同的那一栏，不会互相覆盖。
    每次重问之前都会撤掉还在等确认的请求，避免对话框排队。

    GNOME 50 只实现 ``persist_mode=2``，换栏会被 ``InvalidArgument`` 顶回来；
    这时把已经拿到的流交出去（``persist_unsupported=True``），由上层决定是不是
    让用户重新勾一遍——绝不能因为最后一步失败就把手里的屏幕全丢了。
    """

    def __init__(self, portal: "ScreenCastPortal", callback: Callable[[StartResult], None],
                 *, cursor_mode: int = CURSOR_METADATA,
                 source_type: int = SOURCE_MONITOR,
                 restore_token: str | None = None,
                 start_cls: type | None = None) -> None:
        self.portal = portal
        self._start_cls = start_cls or ScreenCastStart
        self.callback = callback
        self.cursor_mode = cursor_mode
        self.source_type = source_type
        # None 表示还没试过 token；空字符串表示第一次就别带（强制用户重新选）
        self.token: str | None = restore_token
        self.restore_token = restore_token or ""
        self._retried_without_token = False
        self.persist_unsupported = False
        # 最近一次成功拿到的会话句柄和 PipeWire fd：最后交给上层时要用它抓帧，
        # 否则会话是空的，抓帧会报「屏幕流尚未就绪」。
        self.session_handle = ""
        self.fd: int | None = None
        self.streams: list[Stream] = []
        # 见过的屏幕快照：portal 每轮可能重复给我们已经有的那块屏，只有真的多出
        # 一块从没见过的屏，才值得再问一次。
        self._seen: set[tuple] = set()
        self.attempt = 0
        self._current: ScreenCastStart | None = None
        self._done = False
        self.cancelled = False
        self._start()

    # -- 状态 -----------------------------------------------------------
    @property
    def done(self) -> bool:
        return self._done

    @property
    def running(self) -> bool:
        return not self._done

    def cancel(self) -> None:
        """用户取消：撤掉当前请求并把结果交给回调（``cancelled=True``）。"""
        if self._done:
            return
        if self._current is not None:
            self._current.close_if_pending()
            self._current = None
        self._finish(StartResult(cancelled=True, streams=list(self.streams)))

    # -- 单次 -----------------------------------------------------------
    def _mode_for(self, attempt: int) -> int:
        # 第一轮沿用用户上次那次选择（对话框会在记忆栏里勾好）；之后每次换一栏，
        # 让系统把手边剩下的来源自动带进来。
        uses_token = bool(self.token) and not self._retried_without_token and attempt == 0
        if uses_token:
            # GNOME 的 restore token 绑在具体那一栏记忆上；第一轮换了 persist_mode
            # 就再也命不中了，用户会被迫重新授权一次。
            return PERSIST_PERSISTENT
        return PERSIST_PERSISTENT + attempt

    @property
    def _persist_mode(self) -> int:
        return self._mode_for(self.attempt)

    def _start(self) -> None:
        if self._done:
            return
        if self.attempt >= MAX_SEQUENCE_ATTEMPTS:
            self._finish(self._result())
            return
        token = self.token or ""
        log.debug("申请屏幕授权第 %d 次：persist=%d token=%s",
                  self.attempt + 1, self._persist_mode, "有" if token else "无")
        self._current = self._start_cls(
            self.portal, self.source_type, False, token, self.cursor_mode,
            self._persist_mode, self._on_result,
        )

    def _on_result(self, result: StartResult) -> None:
        used_token = bool(self.token) and not self._retried_without_token
        self._current = None
        if self._done:
            return
        if result.cancelled:
            # 用户点了「取消」，别再弹第二次对话框
            self.cancelled = True
            self._finish(StartResult(cancelled=True, error=result.error,
                                     streams=list(self.streams),
                                     restore_token=result.restore_token))
            return
        if result.ok:
            if result.restore_token:
                self.restore_token = result.restore_token
            if result.session_handle and result.fd is not None:
                # 新的会话句柄 + fd 取代旧的；旧的 fd 由平台自己回收
                self.session_handle = result.session_handle
                self.fd = result.fd
            if self._merge(result.streams):
                log.debug("本轮拿到屏幕 %s，共 %d 块",
                          [(s.x, s.y, s.width, s.height) for s in result.streams], len(self.streams))
                if self.persist_unsupported:
                    # 只能点名选屏：拿到手里这些就收工，别再弹一轮
                    self._finish(self._result())
                    return
                self.attempt += 1
                self._start()
                return
            self._finish(self._result())
            return
        # 失败分支
        if result.error and "没有返回任何画面流" in result.error:
            if self.streams:
                # 已经拿到过一条，剩下的屏幕这次没给，就先用手里的
                self._finish(self._result())
                return
            if used_token and result.empty_streams:
                log.warning("恢复的屏幕授权已经对不上现在的屏幕布局，丢掉 token 重新申请")
                self.token = ""
                self._retried_without_token = True
                self.attempt = 0
                self._start()
                return
        if is_unsupported_persist_mode(result.error):
            # 这个桌面只支持 PERSISTENT 那一栏，不认「再开一栏记忆」，也没法用
            # 不同来源类型绕过（要么被拒，要么又是一个把用户卡住不放的选择框）。
            # 手里的屏幕不能丢，直接收工；少的那块交给上层提示用户「全选再共享」。
            self.persist_unsupported = True
            log.warning("这个桌面的 portal 不支持额外的记忆栏，停止自动补屏")
            self._finish(self._result())
            return
        if used_token:
            # 旧 token 失效（改了显示器、换了会话），不带 token 再来一次
            log.warning("带 restore token 启动失败，改为重新申请：%s", result.error)
            self.token = ""
            self._retried_without_token = True
            self.attempt = 0
            self._start()
            return
        self._finish(StartResult(error=result.error or "无法访问屏幕",
                                 cancelled=result.cancelled, streams=list(self.streams)))

    def _merge(self, streams: Sequence[Stream]) -> bool:
        return merge_streams(self.streams, self._seen, streams)

    def _result(self, restore_token: str = "") -> StartResult:
        streams = sorted(self.streams, key=lambda s: (s.y, s.x))
        return StartResult(ok=bool(streams), streams=streams,
                           restore_token=restore_token or self.restore_token,
                           session_handle=self.session_handle,
                           fd=self.fd,
                           error=None if streams else "没能拿到任何屏幕画面")

    def _finish(self, result: StartResult) -> None:
        if self._done:
            return
        self._done = True
        self._current = None
        callback = self.callback
        if callback is None:
            # 调用方已经决定不等结果了（比如超时后改走兜底），不要再回调
            return
        try:
            callback(result)
        except Exception:
            log.exception("screencast 序列回调异常")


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
