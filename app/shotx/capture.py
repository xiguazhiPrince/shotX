"""截图采集服务：管理 ScreenCast 会话、抓帧、回退到 Screenshot portal。

会话策略：

- 第一次使用弹一次系统授权（选择屏幕、是否记住）；
- 之后用 restore token 恢复，尽量不再打扰；
- 空闲 90 秒后主动关闭会话，避免 GNOME 顶栏一直亮着"正在共享屏幕"，
  下次截图时再恢复（token 已保存）。
"""

from __future__ import annotations

import os
from typing import Callable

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
    ScreenCastSession,
    StartResult,
)
from .geometry import match_streams

log = get_logger("capture")

IDLE_CLOSE_SECONDS = 90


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

    def close_session(self) -> None:
        if self.pinned_for_recording:
            return
        if self._idle_id:
            GLib.source_remove(self._idle_id)
            self._idle_id = 0
        if self.session is not None:
            self.session.close()
            self.session = None

    def ensure_session(self, cursor_mode: int,
                       callback: Callable[[str | None], None]) -> None:
        """确保有一个可用会话；``callback(error or None)``。"""
        # 注意：不要因为 pinned_for_recording 就无条件复用。
        # 截图会话是"隐藏光标 + 可能只共享一块屏"，录制直接复用会取不到画面、
        # 或者录不到光标。光标模式不一致时必须重新要一次会话。
        if self.session is not None and self.session_cursor == cursor_mode:
            self._reset_idle()
            callback(None)
            return
        if self.session is not None:
            self.session.close()
            self.session = None

        token = self.config.config.permissions.restore_token
        self._notify_waiting("正在申请屏幕访问授权…")

        def done(result: StartResult) -> None:
            if not result.ok:
                message = result.error or "无法访问屏幕"
                log.warning("启动屏幕流失败：%s", message)
                callback(message)
                return
            self.session = ScreenCastSession(self.bus, result.session_handle, result)
            self.session_cursor = cursor_mode
            if result.restore_token:
                self.config.config.permissions.restore_token = result.restore_token
                self.config.save()
            self._reset_idle()
            log.info("屏幕流已就绪：%s", [(s.node_id, s.width, s.height, s.x, s.y) for s in result.streams])
            callback(None)

        self.screencast.start(
            source_type=SOURCE_MONITOR,
            multiple=True,
            restore_token=token,
            cursor_mode=cursor_mode,
            persist_mode=PERSIST_PERSISTENT,
            callback=done,
        )

    # -- 抓帧 -----------------------------------------------------------
    def authorize(self, callback: Callable[[str | None], None]) -> None:
        """只申请一次屏幕访问，不抓图；用于首启授权。"""
        def done(error: str | None) -> None:
            if error is None:
                self.permissions_ok = True
            self.close_session()
            callback(error)

        self.ensure_session(CURSOR_HIDDEN, done)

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
                finish([], error)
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

        frames: list[MonitorFrame] = []
        errors: list[str] = []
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
