"""截图采集服务：管理 ScreenCast 会话、抓帧、回退到 Screenshot portal。

会话策略：

- 第一次使用弹一次系统授权（选一块屏幕、是否记住）；
- 拿到这一块之后，ShotX 会自己再问一遍，把其余屏幕也凑进来。用户只勾了
  「一块屏」时 portal 只给一块，这是外接屏截不到的根源，所以不能只靠一次请求；
- ``cursor_mode`` 用 metadata：GNOME 的 ScreenCast 只允许在**全局共享**里带光标，
  截图这边拿的是「不带光标」的画面，想画光标就在合成时按 metadata 叠上去；
- 之后用 restore token 恢复，尽量不再打扰；
- 每次截图前都会校验缓存的会话：流是否变少/消失、位置是否对得上现在的屏幕。
  对不上就重建，绝不拿旧布局的流去套新布局的屏幕；
- 空闲 90 秒后主动关闭会话，避免 GNOME 顶栏一直亮着"正在共享屏幕"，
  下次截图时再恢复（token 已保存）。
"""

from __future__ import annotations

import os
from typing import Callable

import gi

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib
from PIL import Image

from . import imageio
from .config import ConfigStore
from .gstgrab import FrameGrabber
from .log import get_logger
from .model import MonitorFrame, MonitorInfo, Rect, StreamInfo
from .paths import Paths
from .portal.bus import PortalBus, PortalResult
from .portal.screenshot import ScreenshotPortal
from .portal.screencast import (
    CURSOR_EMBEDDED,
    CURSOR_HIDDEN,
    PERSIST_PERSISTENT,
    SOURCE_MONITOR,
    SOURCE_WINDOW,
    ScreenCastPortal,
    ScreenCastSequence,
    ScreenCastSession,
    StartResult,
)
from .geometry import match_streams

log = get_logger("capture")

IDLE_CLOSE_SECONDS = 90

# 等系统「共享屏幕」对话框最多这么久。实测 GNOME 50 的对话框读起来很慢：
# 用户当面点选也要 34 秒，如果一直等下去界面就一直显示「正在申请屏幕访问授权」。
# 10 秒还没结果就放弃这条路，改用系统截图兜底——那条路 0.6 秒就能拿到两块屏。
AUTHORIZATION_TIMEOUT_SECONDS = 10

# 屏幕共享这条路不通时给上层的信号：上层据此改走系统截图接口
SCREENCAST_UNAVAILABLE = "screen-cast-unavailable：等待屏幕授权超时"


class CaptureError(RuntimeError):
    pass


class CaptureService:
    def __init__(self, bus: PortalBus, config: ConfigStore, paths: Paths) -> None:
        self.bus = bus
        self.config = config
        self.paths = paths
        self.screencast = ScreenCastPortal(bus)
        self.screenshot = ScreenshotPortal(bus)
        self.session: ScreenCastSession | None = None
        self.session_cursor = CURSOR_HIDDEN
        self.pinned_for_recording = False
        self._pending_sequence: ScreenCastSequence | None = None
        self._authorization_watchdog = 0
        self._authorize_watchdog = 0
        self._pending_cancelled = False
        self._partial_notified = False
        # 「不带 token、让用户重新勾一遍」只生效一次：授权里少屏时自动用一次，
        # 之后再失败就是真的失败，不能一直弹对话框。
        self._reauthorize_once = False
        self._idle_id = 0
        self._busy = False
        self._waiting_cb: Callable[[str], None] | None = None
        self.permissions_ok = False

    # -- 屏幕 -----------------------------------------------------------
    @staticmethod
    def list_monitors() -> list[MonitorInfo]:
        display = Gdk.Display.get_default()
        if display is None:
            return []
        monitors = display.get_monitors()
        result: list[MonitorInfo] = []
        for index in range(monitors.get_n_items()):
            monitor = monitors.get_item(index)
            geometry = monitor.get_geometry()
            try:
                connector = monitor.get_connector() or ""
            except AttributeError:
                connector = ""
            result.append(MonitorInfo(
                index=index,
                name=connector or monitor.get_model() or f"显示器 {index + 1}",
                x=geometry.x,
                y=geometry.y,
                width=geometry.width,
                height=geometry.height,
                scale=float(monitor.get_scale()),
                refresh=int(monitor.get_refresh_rate()),
                primary=(index == 0),
                model=monitor.get_model() or "",
            ))
        return result

    # -- 会话 -----------------------------------------------------------
    def set_waiting_callback(self, callback: Callable[[str], None] | None) -> None:
        self._waiting_cb = callback

    def _notify_waiting(self, message: str) -> None:
        if self._waiting_cb:
            try:
                self._waiting_cb(message)
            except Exception:
                pass

    def _reset_idle(self) -> None:
        if self._idle_id:
            GLib.source_remove(self._idle_id)
        if self.session is not None and not self.pinned_for_recording:
            self._idle_id = GLib.timeout_add_seconds(IDLE_CLOSE_SECONDS, self._on_idle)

    def _on_idle(self) -> bool:
        self._idle_id = 0
        if not self.pinned_for_recording:
            log.debug("空闲，关闭 screencast 会话")
            self.close_session()
        return False

    def _arm_authorization_watchdog(self, callback: Callable[[str], None]) -> None:
        """盯着「已经在等授权」这件事，超时就告诉用户去哪儿自己授权。"""
        self._disarm_authorization_watchdog()
        self._authorization_watchdog = GLib.timeout_add_seconds(
            AUTHORIZATION_TIMEOUT_SECONDS,
            lambda: (self._on_authorization_timeout(callback), False)[1])

    def _disarm_authorization_watchdog(self) -> None:
        if self._authorization_watchdog:
            GLib.source_remove(self._authorization_watchdog)
            self._authorization_watchdog = 0

    def _fall_back_after(self, callback: Callable[[str], None], reason: str) -> None:
        """等一会儿再走兜底。

        为什么要等：放弃那次申请后，portal 要过一会儿才清理它的入口点，
        立刻调截图接口会报「入口点未找到」。实测 2 秒足够。
        必须先收尾再排队：否则 cancel() 触发的回调会把状态重置，兜底就丢了。
        """
        log.info("改用系统截图兜底（%s）", reason)
        self._busy = False
        GLib.timeout_add_seconds(2, lambda: (callback(reason), False)[1])

    def _on_authorization_timeout(self, callback: Callable[[str], None]) -> None:
        self._authorization_watchdog = 0
        log.warning("等了 %d 秒还没拿到屏幕授权，改走兜底", AUTHORIZATION_TIMEOUT_SECONDS)
        sequence = self._pending_sequence
        self._pending_sequence = None
        self._pending_cancelled = False
        if sequence is not None:
            # 把序列的回调摘掉再撤单：cancel() 会回调 done()，而 done() 会把
            # 「兜底」这条路的回调覆盖掉（实测就是这样丢的）。
            # 这里我们自己决定下一步——直接走兜底，不再经过 done()。
            sequence.callback = None
            if sequence.running:
                try:
                    sequence.cancel()
                except Exception:
                    log.exception("撤掉屏幕申请时出错")
        # 已经和那次申请彻底脱钩了，这里直接走兜底。
        # 走之前先把「正在截图」放掉，否则兜底结束时的 finish() 会被当成
        # 「上一次还没完成」，兜底的结果又丢了。
        self._busy = False
        log.info("改用系统截图兜底（等待屏幕授权超时）")
        # 上层（app.py）看到这个前缀就走系统截图兜底
        callback(SCREENCAST_UNAVAILABLE)

    def close_session(self) -> None:
        if self.pinned_for_recording:
            return
        self._disarm_authorization_watchdog()
        if self._pending_sequence is not None and self._pending_sequence.running:
            self._pending_sequence.cancel()
        self._pending_sequence = None
        if self._idle_id:
            GLib.source_remove(self._idle_id)
            self._idle_id = 0
        if self.session is not None:
            self.session.close()
            self.session = None

    # -- 会话有效性 -----------------------------------------------------
    @staticmethod
    def session_covers(session_streams, monitors: list[MonitorInfo]) -> tuple[bool, set[int], set[int]]:
        """会话里的流是否覆盖了每一块屏、位置是否还对得上。

        返回 ``(可用?, 覆盖到的屏幕编号, 缺少的屏幕编号)``。
        纯函数，方便在没显示器的环境里测试。
        """
        matched = match_streams(monitors, [
            StreamInfo(node_id=s.node_id, x=s.x, y=s.y, width=s.width, height=s.height,
                       source_type=s.source_type, mapping_id=getattr(s, "mapping_id", ""))
            for s in session_streams
        ])
        covered = {s.monitor_index for s in matched if s.monitor_index is not None}
        missing = {m.index for m in monitors} - covered
        if not monitors:
            return False, covered, missing
        if missing:
            log.info("缓存的屏幕流覆盖不全（有 %s，需要 %s）", sorted(covered),
                     sorted(m.index for m in monitors))
            return False, covered, missing
        # 拿位置核对：屏幕被重排过（睡眠唤醒、拔插显示器）时，旧流会错配到另一块屏，
        # 截出来的图会「串屏」。
        for stream in matched:
            if stream.monitor_index is None:
                continue
            monitor = monitors[stream.monitor_index]
            if stream.x != monitor.x or stream.y != monitor.y:
                log.info("缓存的屏幕流位置对不上（流 %s,%s vs 屏幕 %s,%s）",
                         stream.x, stream.y, monitor.x, monitor.y)
                return False, covered, missing
        return True, covered, missing

    def _session_matches(self, monitors: list[MonitorInfo] | None = None) -> bool:
        """缓存里的会话还能不能用。"""
        if self.session is None:
            return False
        monitors = monitors if monitors is not None else self.list_monitors()
        if not monitors:
            return False
        ok, covered, _ = self.session_covers(self.session.streams, monitors)
        if not ok:
            log.info("缓存的屏幕流不能用了，重新申请授权")
        return ok

    def ensure_session(self, cursor_mode: int,
                       callback: Callable[[str | None], None]) -> None:
        """确保有一个可用会话；``callback(error or None)``。"""
        # 注意：不要因为 pinned_for_recording 就无条件复用。
        # 截图会话是"隐藏光标 + 可能只共享一块屏"，录制直接复用会取不到画面、
        # 或者录不到光标。光标模式不一致时必须重新要一次会话。
        if self.session is not None and self.session_cursor == cursor_mode \
                and self._session_matches():
            self._reset_idle()
            callback(None)
            return
        if self.session is not None:
            self.session.close()
            self.session = None

        token = self.config.config.permissions.restore_token
        if token and self._reauthorize_once:
            # 上一次授权里少了屏幕（用户没机会勾外接屏）：这次别拿系统记住的
            # 那一块直接恢复，让对话框出来，用户才能把屏都勾上。
            log.info("授权缺少屏幕，这次重新向用户申请（不带 restore token）")
            token = ""
        self._notify_waiting("正在申请屏幕访问授权…")

        def done(result: StartResult) -> None:
            self._disarm_authorization_watchdog()
            timed_out = self._pending_cancelled
            self._pending_cancelled = False
            persist_unsupported = bool(self._pending_sequence
                                       and self._pending_sequence.persist_unsupported)
            self._pending_sequence = None
            if not result.ok:
                message = result.error or "无法访问屏幕"
                if result.cancelled:
                    message = "已取消屏幕授权"
                    self._reauthorize_once = True
                    if self._pending_cancelled:
                        message = "系统共享授权没谈成，改用系统截图兜底"
                log.warning("启动屏幕流失败：%s", message)
                if result.streams:
                    # 取消时手里还有流：别白扔，先给能截的屏幕截，同时把空会话收拾干净
                    session = ScreenCastSession(self.bus, result.session_handle, result)
                    self.session = session
                    self.session_cursor = cursor_mode
                    GLib.timeout_add_seconds(1, lambda: (session.close(), False)[1])
                if result.cancelled or timed_out:
                    # 超时撤单、或被系统/用户取消：别让用户白按一次，直接走兜底
                    self._fall_back_after(callback, message)
                    return
                callback(message)
                return
            self.session = ScreenCastSession(self.bus, result.session_handle, result)
            self.session_cursor = cursor_mode
            if result.restore_token:
                self.config.config.permissions.restore_token = result.restore_token
                self.config.save()
            self._reset_idle()
            monitors = self.list_monitors()
            _, covered, missing = self.session_covers(result.streams, monitors)
            if missing and not self._partial_notified and persist_unsupported:
                # 系统不让程序自动补屏，只能人在对话框里勾。序列已经又申请了一轮；
                # 这里把「少了哪块、下一步怎么做」讲明白，别让用户以为程序坏了。
                log.warning("系统不支持自动补屏，需要用户点名重新勾选屏幕")
                names = "、".join(f"屏幕 {i + 1}（{monitors[i].name}）" for i in sorted(missing)
                                  if 0 <= i < len(monitors))
                self._partial_notified = True
                self._notify_waiting(
                    f"{names} 没有授权到。再按一次快捷键，在系统弹出的选择框里"
                    f"把两块屏都勾上后点「共享」，以后就都对了")
            self._reauthorize_once = bool(missing)
            log.info("屏幕流已就绪：%s（覆盖屏幕 %s / 共 %d 块）",
                     [(s.node_id, s.width, s.height, s.x, s.y) for s in result.streams],
                     sorted(covered), len(monitors))
            if missing:
                log.warning("授权里少了屏幕 %s，这些屏这次截不了", sorted(missing))
                self._notify_partial(result.streams, monitors, missing)
            callback(None)

        # 真正发起申请。这一行之前被误删过一次，导致「卡住之后没有下文」——
        # 序列根本没启动，自然也没有回调。
        log.info("向系统申请屏幕访问：token=%s", "有" if token else "无")
        self._pending_cancelled = False
        self._pending_sequence = self.screencast.start_sequence(
            source_type=SOURCE_MONITOR,
            restore_token=token,
            cursor_mode=cursor_mode,
            callback=done,
        )
        self._arm_authorization_watchdog(callback)

    def _notify_partial(self, streams, monitors: list[MonitorInfo], missing: set[int]) -> None:
        """授权里少了屏时提示一次，讲清楚缺哪块、下一步怎么勾。"""
        if self._partial_notified:
            return
        self._partial_notified = True
        names = "、".join(f"屏幕 {i + 1}（{monitors[i].name}）" for i in sorted(missing)
                         if 0 <= i < len(monitors))
        hint = ""
        if len(streams) == 1:
            # 只有一块：多半是系统按记住的那次直接恢复了，用户根本没看到选择框。
            # 下一次申请不带 token，选择框会真的出现，当面勾全就好。
            hint = "；下次按下快捷键会弹出选择框，把要截的屏都勾上"
        self._notify_waiting(f"{names} 没有拿到授权{hint}")

    # -- 抓帧 -----------------------------------------------------------
    def authorize(self, callback: Callable[[str | None], None]) -> None:
        """只申请一次屏幕访问，不抓图；用于首启授权。

        同样要有时限：本机实测系统的共享接口有时根本不回应，没有时限的话
        界面会永远停在「正在申请屏幕访问授权」，用户只能干等。
        """
        log.info("开始申请屏幕授权（只为绑定权限，不抓图）")
        self._authorize_watchdog = GLib.timeout_add_seconds(
            AUTHORIZATION_TIMEOUT_SECONDS,
            lambda: (self._on_authorize_timeout(callback), False)[1])

        def done(error: str | None) -> None:
            self._disarm_authorize_watchdog()
            if error is None:
                self.permissions_ok = True
            self.close_session()
            callback(error)

        self.ensure_session(CURSOR_HIDDEN, done)

    def _disarm_authorize_watchdog(self) -> None:
        if self._authorize_watchdog:
            GLib.source_remove(self._authorize_watchdog)
            self._authorize_watchdog = 0

    def _on_authorize_timeout(self, callback: Callable[[str | None], None]) -> None:
        self._authorize_watchdog = 0
        log.warning("申请屏幕授权 %d 秒没有回应，放弃", AUTHORIZATION_TIMEOUT_SECONDS)
        self.close_session()
        callback("系统没有回应屏幕授权请求")

    def capture_monitors(self, callback: Callable[[list[MonitorFrame], str | None], None],
                         cursor_mode: int = CURSOR_HIDDEN) -> None:
        if self._busy:
            callback([], "上一次截图还没完成")
            return
        self._busy = True

        def finish(frames: list[MonitorFrame], error: str | None) -> None:
            self._busy = False
            self._reset_idle()
            callback(frames, error)

        def session_ready(error: str | None) -> None:
            if error:
                self._busy = False
                # 带上 .fallback 属性的错误：告诉上层「该去走系统截图兜底了」，
                # 上层用它决定是不是切换路线，而不是当成普通失败。
                callback([], error)
                return
            self._grab_all(finish)

        self.ensure_session(cursor_mode, session_ready)

    def capture_window(self, callback: Callable[[Image.Image | None, str | None], None]) -> None:
        self._notify_waiting("请在系统窗口里选择要截图的窗口…")

        def done(result: StartResult) -> None:
            if not result.ok:
                callback(None, result.error or "窗口截图被取消")
                return
            if not result.streams:
                callback(None, "没有拿到窗口画面")
                return
            session = ScreenCastSession(self.bus, result.session_handle, result)
            stream = result.streams[0]
            grabber = FrameGrabber()

            def grabbed(image: Image.Image | None, error: str | None) -> None:
                session.close()
                callback(image, error)

            grabber.grab_pipewire(session.fd, stream.node_id, grabbed, timeout_ms=8000)

        self.screencast.start(
            source_type=SOURCE_WINDOW,
            multiple=False,
            restore_token="",
            cursor_mode=CURSOR_EMBEDDED,
            persist_mode=PERSIST_PERSISTENT,
            callback=done,
        )

    def fallback_screenshot(self, callback: Callable[[list[MonitorFrame], str | None], None]) -> None:
        """ScreenCast 不可用时，用 Screenshot portal 抓整桌面再按比例切开。"""
        self._notify_waiting("正在请求系统截图授权…")

        def done(result: PortalResult) -> None:
            if not result.ok or not result.results.get("uri"):
                callback([], result.error or "截图授权被取消")
                return
            uri = str(result.results["uri"])
            try:
                path = GLib.filename_from_uri(uri)[0]
                image = imageio.load_image(path)
            except imageio.ImageError as exc:
                callback([], str(exc))
                return
            callback(self._split_desktop_image(image), None)

        self.screenshot.take(done, interactive=False)

    def capture_selection_frames(
        self, callback: Callable[[list[MonitorFrame], str | None], None],
    ) -> None:
        """框选录制用的静止画面：优先系统截图，别先弹「共享屏幕」。"""
        def done(frames: list[MonitorFrame], error: str | None) -> None:
            if frames:
                callback(frames, None)
                return
            log.warning("系统截图取帧失败，改用共享屏幕取帧：%s", error or "没有画面")
            self.capture_monitors(callback)

        self.fallback_screenshot(done)

    def _split_desktop_image(self, image: Image.Image) -> list[MonitorFrame]:
        monitors = self.list_monitors()
        if not monitors:
            return []
        box = self._logical_bbox(monitors)
        scale_x = image.width / box.width if box.width else 1
        scale_y = image.height / box.height if box.height else 1
        frames: list[MonitorFrame] = []
        for monitor in monitors:
            crop = Rect(
                int(round((monitor.x - box.x) * scale_x)),
                int(round((monitor.y - box.y) * scale_y)),
                int(round(monitor.width * scale_x)),
                int(round(monitor.height * scale_y)),
            ).clamped(image.width, image.height)
            if crop.is_empty():
                continue
            piece = imageio.crop(image, crop)
            stream = StreamInfo(
                node_id=-1, x=monitor.x, y=monitor.y,
                width=piece.width, height=piece.height, source_type=SOURCE_MONITOR,
                monitor_index=monitor.index,
            )
            frames.append(MonitorFrame(monitor=monitor, stream=stream, image=piece))
        return frames

    @staticmethod
    def _logical_bbox(monitors: list[MonitorInfo]) -> Rect:
        left = min(m.x for m in monitors)
        top = min(m.y for m in monitors)
        right = max(m.x + m.width for m in monitors)
        bottom = max(m.y + m.height for m in monitors)
        return Rect(left, top, right - left, bottom - top)

    def _grab_all(self, callback: Callable[[list[MonitorFrame], str | None], None]) -> None:
        session = self.session
        if session is None or session.fd is None:
            callback([], "屏幕流尚未就绪")
            return
        monitors = self.list_monitors()
        streams = match_streams(monitors, [
            StreamInfo(node_id=s.node_id, x=s.x, y=s.y, width=s.width, height=s.height,
                       source_type=s.source_type, mapping_id=s.mapping_id)
            for s in session.streams
        ])
        pairs = [(monitors[s.monitor_index], s) for s in streams if s.monitor_index is not None]
        if not pairs:
            callback([], "没有可用的屏幕画面")
            return
        missing = [m for m in monitors if m.index not in {s.monitor_index for s in streams}]
        if missing:
            # 授权里少了几块屏：其它屏照常能截，但要在提示里说清楚哪块截不了，
            # 而不是让用户对着「以为自己点了外接屏」的空覆盖层发呆。
            names = "、".join(f"{m.label}（{m.name}）" for m in missing)
            log.warning("授权里缺少屏幕：%s", names)

        frames: list[MonitorFrame] = []
        errors: list[str] = [
            f"{m.label}（{m.name}）没有拿到屏幕授权，可到「设置 › 隐私 › 屏幕截图」"
            f"或重新截图时的系统对话框里勾上它" for m in missing
        ]
        remaining = [len(pairs)]

        def one_done(monitor: MonitorInfo, stream: StreamInfo,
                     image: Image.Image | None, error: str | None) -> None:
            if image is None:
                errors.append(f"{monitor.label}：{error or '取帧失败'}")
            else:
                frames.append(MonitorFrame(monitor=monitor, stream=stream, image=image))
            remaining[0] -= 1
            if remaining[0] == 0:
                frames.sort(key=lambda f: f.monitor.index)
                if not frames:
                    callback([], "；".join(errors) or "取帧失败")
                else:
                    callback(frames, "；".join(errors) if errors else None)

        for monitor, stream in pairs:
            try:
                fd = session.open_remote()
            except Exception as exc:
                one_done(monitor, stream, None, f"无法打开 PipeWire 流：{exc}")
                continue
            grabber = FrameGrabber()

            def grabbed(image, error, m=monitor, s=stream, handle=fd):
                try:
                    os.close(handle)
                except OSError:
                    pass
                one_done(m, s, image, error)

            grabber.grab_pipewire(fd, stream.node_id, grabbed, timeout_ms=8000)

    # -- 录制用 ---------------------------------------------------------
    def acquire_for_recording(self, cursor_mode: int,
                              callback: Callable[[ScreenCastSession | None, str | None], None]) -> None:
        self.pinned_for_recording = True

        def ready(error: str | None) -> None:
            if error:
                self.pinned_for_recording = False
                callback(None, error)
                return
            callback(self.session, None)

        self.ensure_session(cursor_mode, ready)

    def release_from_recording(self) -> None:
        self.pinned_for_recording = False
        self._reset_idle()
        self._idle_id = GLib.timeout_add_seconds(5, self._on_idle)
