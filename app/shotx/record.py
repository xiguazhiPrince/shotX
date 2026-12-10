"""录屏：ScreenCast 取流 + GStreamer 编码 + X11 HUD。

流程：
    快捷键 → 框选（或整屏/窗口）→ 倒计时 → PipeWire 取流
    → H.264/AAC 写入 MP4 → HUD 控制暂停/分段/停止

录制中截图：覆盖层打开前自动暂停管线，关闭后恢复，
这样视频里不会出现截图工具的界面。
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gst", "1.0")
from gi.repository import Gdk, GLib, Gst, Gtk

from .gstgrab import FrameGrabber, ensure_gst
from .log import get_logger
from .model import MonitorInfo, Rect
from .naming import build_target, human_size
from .paths import Paths
from .portal.screencast import (
    CURSOR_EMBEDDED,
    CURSOR_HIDDEN,
    SOURCE_MONITOR,
    SOURCE_WINDOW,
    ScreenCastSession,
    StartResult,
)
from .record_pipeline import (
    audio_sources,
    build_description,
    compute_crop,
    content_crop,
    target_size,
)

log = get_logger("record")


def start_recording_flow(app, mode: str = "area") -> None:
    service = getattr(app, "record_service", None)
    if service is None:
        service = RecordService(app)
        app.record_service = service
    if service.active:
        service.stop()
        return
    service.start_flow(mode)


class CountdownWindow(Gtk.Window):
    def __init__(self, app, seconds: int, on_done, on_cancel) -> None:
        super().__init__(application=app)
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_default_size(360, 240)
        self.set_title("录制倒计时")
        self.add_css_class("countdown")
        self.remaining = seconds
        self.on_done = on_done
        self.on_cancel = on_cancel
        self._timer = 0

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        root.set_margin_top(28)
        root.set_margin_bottom(24)
        root.set_margin_start(24)
        root.set_margin_end(24)
        root.set_halign(Gtk.Align.CENTER)
        root.set_valign(Gtk.Align.CENTER)
        self.number = Gtk.Label(label=str(seconds))
        self.number.add_css_class("countdown-number")
        root.append(self.number)
        hint = Gtk.Label(label="录制将在倒计时结束后开始")
        hint.add_css_class("caption")
        hint.add_css_class("dim")
        root.append(hint)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        buttons.set_halign(Gtk.Align.CENTER)
        cancel = Gtk.Button(label="取消")
        cancel.add_css_class("ghost")
        cancel.connect("clicked", lambda _b: self._cancel())
        buttons.append(cancel)
        start = Gtk.Button(label="立即开始")
        start.add_css_class("accent")
        start.connect("clicked", lambda _b: self._finish())
        buttons.append(start)
        root.append(buttons)
        self.set_child(root)
        self.connect("close-request", self._on_close)
        self._tick()

    def _tick(self) -> bool:
        if self.remaining <= 0:
            self._finish()
            return False
        self.number.set_text(str(self.remaining))
        self.remaining -= 1
        self._timer = GLib.timeout_add_seconds(1, self._tick)
        return False

    def _finish(self) -> None:
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        self.destroy()
        self.on_done()

    def _cancel(self) -> None:
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        self.destroy()
        self.on_cancel()

    def _on_close(self, *_args) -> bool:
        self._cancel()
        return True


class RecordService:
    def __init__(self, app) -> None:
        self.app = app
        self.session: ScreenCastSession | None = None
        self.owns_window_session = False
        self.monitor: MonitorInfo | None = None
        self.region: Rect | None = None
        self.stream = None
        self.pipeline: Gst.Pipeline | None = None
        self.current_fd: int | None = None
        self.fd_owned = False
        self.bus_watch = 0
        self.state = "idle"  # idle|countdown|recording|paused|stopping
        self.paused = False
        self.overlay_paused = False
        self.started = 0.0
        self.elapsed = 0.0
        self.timer_id = 0
        self.segment = 1
        self.files: list[Path] = []
        self.current_path: Path | None = None
        self.hud: subprocess.Popen | None = None
        self.hud_thread: threading.Thread | None = None
        self._stopping = False
        self._pending_restart = False
        self._last_segment_at = 0.0
        self._eos = False
        self._countdown_window: CountdownWindow | None = None
        self.mic_enabled = False
        self.cursor_mode = CURSOR_EMBEDDED
        self.window_size: tuple[int, int] | None = None
        self.window_crop: tuple[int, int, int, int] | None = None

    @property
    def active(self) -> bool:
        return self.state in ("countdown", "recording", "paused", "stopping")

    # -- 入口 -----------------------------------------------------------
    def start_flow(self, mode: str) -> None:
        if mode == "screen":
            monitors = self.app.capture.list_monitors()
            if not monitors:
                self.app.toast("没有可用的屏幕")
                return
            monitor = monitors[0]
            self._begin_region(monitor, Rect(0, 0, monitor.width, monitor.height))
            return
        if mode == "window":
            self._start_window()
            return
        # 框选只需要一张静止画面：走系统截图接口，不要先弹共享屏幕对话框。
        self.app.capture.capture_selection_frames(self._on_frames)

    def _on_frames(self, frames, error: str | None) -> None:
        if error or not frames:
            log.warning("录制框选失败：%s", error or "没有画面")
            self.app.toast(f"无法框选录制区域：{error or '没有画面'}")
            return
        log.info("录制框选：收到 %d 块屏幕画面", len(frames))
        from .overlay import OverlaySession

        self.overlay = OverlaySession(
            self.app,
            frames,
            purpose="record",
            on_finish=self._on_region_chosen,
            on_closed=lambda: setattr(self, "overlay", None),
            on_window_mode=self._start_window,
            on_record=lambda: None,
        )
        self.overlay.show(None)

    def _on_region_chosen(self, image, monitor, region: Rect, action: str) -> None:
        self.overlay = None
        log.info("录制选区：action=%s monitor=%s region=%s", action,
                 getattr(monitor, "index", None), region)
        if action != "record" or region is None:
            log.info("录制选区被放弃（action=%s）", action)
            return
        self._begin_region(monitor, region)

    # -- 选区录制 -------------------------------------------------------
    def _begin_region(self, monitor: MonitorInfo, region: Rect) -> None:
        log.info("请求录制会话：monitor=%s scale=%s region=%s", monitor.index,
                 monitor.scale, region)
        self.is_window_source = False
        self.app.toast("正在申请录制权限…")
        self.show_border = not (region.x == 0 and region.y == 0
                                and region.width == monitor.width and region.height == monitor.height)
        self.monitor = monitor
        self.region = region
        self.cursor_mode = CURSOR_EMBEDDED if self.app.config.config.record.cursor else CURSOR_HIDDEN
        self.state = "countdown"
        self.app.capture.acquire_for_recording(self.cursor_mode, self._on_session)

    def _on_session(self, session, error: str | None) -> None:
        if error or session is None:
            log.warning("无法开始录制：%s", error or "屏幕流未就绪")
            self.state = "idle"
            self.app.toast(f"无法开始录制：{error or '屏幕流未就绪'}")
            self.app.capture.release_from_recording()
            return
        self.session = session
        self._match_stream()
        log.info("录制会话就绪：stream=%s fd=%s", self.stream, getattr(session, "fd", None))
        if self.stream is None:
            self._abort("没有找到对应屏幕的画面流")
            return
        countdown = max(0, int(self.app.config.config.record.countdown))
        if countdown:
            self._countdown_window = CountdownWindow(
                self.app, countdown, on_done=self._start, on_cancel=self._cancel_start,
            )
            self._countdown_window.present()
        else:
            self._start()

    def _match_stream(self) -> None:
        if not self.session or not self.monitor:
            return
        for stream in self.session.streams:
            if stream.x == self.monitor.x and stream.y == self.monitor.y:
                self.stream = stream
                return
        for stream in self.session.streams:
            if abs(stream.width / max(1, stream.height) - self.monitor.width / max(1, self.monitor.height)) < 0.01:
                self.stream = stream
                return
        self.stream = self.session.streams[0] if self.session.streams else None

    # -- 窗口录制 -------------------------------------------------------
    def _start_window(self) -> None:
        log.info("窗口录制：请求系统窗口选择器")
        self.show_border = False
        self.is_window_source = False
        self.window_size = None
        self.window_crop = None
        self.state = "countdown"
        # 框选时建的整屏会话用不上了，先还回去，免得系统共享指示器一直亮着
        try:
            self.app.capture.close_session()
        except Exception:
            log.exception("释放框选会话失败")
        cursor = CURSOR_EMBEDDED if self.app.config.config.record.cursor else CURSOR_HIDDEN
        holder: dict = {}

        def done(result: StartResult) -> None:
            log.info("窗口录制：portal 返回 ok=%s streams=%s error=%s",
                     result.ok, len(result.streams or []), result.error)
            if not result.ok or not result.streams:
                self.state = "idle"
                self.app.toast(f"窗口录制取消：{result.error or '没有选择窗口'}")
                return
            self.session = ScreenCastSession(self.app.bus, result.session_handle, result)
            self.owns_window_session = True
            self.is_window_source = True
            self.stream = result.streams[0]
            self.monitor = self._monitor_for_stream(self.stream) or self._first_monitor()
            scale = self.monitor.scale if self.monitor else 1.0
            self.region = Rect(
                int(self.stream.x - (self.monitor.x if self.monitor else 0)),
                int(self.stream.y - (self.monitor.y if self.monitor else 0)),
                max(2, int(round(self.stream.width / scale))),
                max(2, int(round(self.stream.height / scale))),
            ) if self.monitor else Rect(0, 0, 1920, 1080)
            self._begin_countdown()

        self.app.capture.screencast.start(
            source_type=SOURCE_WINDOW, multiple=False, restore_token="",
            cursor_mode=cursor, persist_mode=1, callback=done,
        )

    def _measure_window(self, then) -> None:
        """量一次画布：窗口内容在哪、真实像素尺寸多大。"""
        session = self.session
        stream = self.stream
        if session is None or stream is None:
            then()
            return
        try:
            fd = session.open_remote()
        except Exception as exc:
            log.warning("窗口录制：取画布失败（%s），按整块画布录", exc)
            then()
            return
        grabber = FrameGrabber()

        def done(image, error) -> None:
            try:
                os.close(fd)
            except OSError:
                pass
            if image is None:
                log.warning("窗口录制：取画布失败（%s），按整块画布录", error)
            else:
                self.window_size = image.size
                self.window_crop = content_crop(image)
                log.info(
                    "窗口录制：画布 %d×%d，窗口内容 %s",
                    image.size[0], image.size[1], self.window_crop,
                )
            then()

        grabber.grab_pipewire(fd, stream.node_id, done, timeout_ms=4000)

    def _begin_countdown(self) -> None:
        countdown = max(0, int(self.app.config.config.record.countdown))
        if countdown:
            self._countdown_window = CountdownWindow(
                self.app, countdown, on_done=self._start, on_cancel=self._cancel_start,
            )
            self._countdown_window.present()
        else:
            self._start()

    def _monitor_for_stream(self, stream) -> MonitorInfo | None:
        for monitor in self.app.capture.list_monitors():
            if stream.x >= monitor.x and stream.x < monitor.x + monitor.width:
                return monitor
        return None

    def _first_monitor(self) -> MonitorInfo | None:
        monitors = self.app.capture.list_monitors()
        return monitors[0] if monitors else None

    # -- 启动编码 -------------------------------------------------------
    def _cancel_start(self) -> None:
        self.state = "idle"
        self._release_session()
        self._close_hud()
        try:
            self.app.capture.release_from_recording()
        except Exception:
            pass

    def _start(self) -> None:
        if self.is_window_source:
            # 倒计时结束、真正要开录的这一刻再量画布：窗口可能刚被挪动或改过大小
            self._measure_window(self._start_measured)
            return
        self._start_measured()

    def _start_measured(self) -> None:
        log.info(
            "开始录制：stream=%s node=%s session_fd=%s region=%s",
            self.stream,
            getattr(self.stream, "node_id", None),
            getattr(self.session, "fd", None),
            self.region,
        )
        if (self.stream is None or self.session is None
                or self.stream.node_id < 0 or self.session.fd is None):
            self._abort("画面流不可用")
            return
        self._countdown_window = None
        self._open_hud()
        self._start_pipeline()
        if self.pipeline is None:
            return
        # 先记成 recording，这样 stop()/暂停在管线还没 preroll 完时也能用；
        # "录制已开始"的提示要等真的进入 PLAYING 再给（见 _watch_pipeline_state）。
        self.state = "recording"
        self.paused = False
        self.overlay_paused = False
        self.elapsed = 0.0
        self.started = time.monotonic()
        self.timer_id = GLib.timeout_add(250, self._tick)

    def _output_path(self) -> Path:
        directory = self.app.export.ensure_directory()
        template = self.app.config.config.capture.filename_template + "_rec"
        suffix = "" if self.segment == 1 else f"_{self.segment:02d}"
        return build_target(directory, template + suffix, ".mkv")

    def _start_pipeline(self) -> None:
        from .gstgrab import FrameGrabber, ensure_gst

        ensure_gst()
        stream = self.stream
        monitor = self.monitor
        region = self.region
        if stream is None or monitor is None or region is None or self.session is None:
            self._abort("缺少录制区域")
            return
        stream_size = (stream.width, stream.height)
        if self.is_window_source:
            if self.window_size:
                stream_size = (int(self.window_size[0]), int(self.window_size[1]))
        else:
            # portal 报的流尺寸是 Gtk 逻辑像素，pipewiresrc 实际给的是物理像素
            # （本机：报 1536×864，buffer 是 2048×1152）。裁剪必须按物理像素算，
            # 否则缩放屏上录到的区域会偏、会小一圈。首帧探针会把真实尺寸记下来。
            scale = monitor.scale or 1.0
            if scale > 1.0 and abs(stream.width - monitor.width) <= 2:
                stream_size = (round(monitor.width * scale), round(monitor.height * scale))
        try:
            if self.is_window_source:
                from .record_pipeline import Crop

                if self.window_crop:
                    crop = Crop(*self.window_crop)
                else:
                    crop = Crop(0, 0, stream_size[0], stream_size[1])
            else:
                crop = compute_crop(region, monitor, stream_size)
            target = target_size(crop, self.app.config.config.record.resolution)
        except ValueError as exc:
            self._abort(str(exc))
            return
        path = self._output_path()
        self.current_path = path
        cfg = self.app.config.config.record
        sources = audio_sources(cfg.mic, cfg.system_audio)
        self._close_fd()
        try:
            fd = self.session.open_remote()
            self.current_fd = fd
            self.fd_owned = True
        except Exception as exc:
            log.debug("独立 PipeWire fd 打开失败，退回会话 fd：%s", exc)
            fd = self.session.fd
            self.current_fd = fd
            self.fd_owned = False
        attempts = [sources, []]
        last_error = ""
        for attempt_sources in attempts:
            try:
                description = build_description(
                    fd=fd, node_id=stream.node_id,
                    stream_size=stream_size, crop=crop,
                    target=target, output_path=str(path), fps=cfg.fps,
                    bitrate_kbps=cfg.bitrate_kbps, sources=attempt_sources,
                )
            except ValueError as exc:
                self._abort(str(exc))
                return
            log.info("录制管线：%s", description)
            try:
                pipeline = Gst.parse_launch(description)
            except GLib.Error as exc:
                last_error = exc.message
                log.warning("录制管线创建失败（音频=%s）：%s", bool(attempt_sources), exc.message)
                continue
            bus = pipeline.get_bus()
            self.bus_watch = bus.add_watch(GLib.PRIORITY_DEFAULT, self._on_bus_message)
            self._install_caps_probe(pipeline)
            pipeline.set_state(Gst.State.PLAYING)
            self.pipeline = pipeline
            self.mic_enabled = bool(attempt_sources)
            log.info("录制管线已创建：%s（%dx%d@%d）", path.name, target[0], target[1], cfg.fps)
            GLib.timeout_add(200, self._watch_pipeline_state, 0)
            return
        self._abort(f"无法创建录制管线：{last_error}")

    def _install_caps_probe(self, pipeline) -> None:
        """把第一帧的真实尺寸记下来。

        portal 报的流尺寸在缩放屏上可能是逻辑像素，而实际 buffer 是物理像素；
        不把这件事记下来，裁剪算错时只能靠猜。
        """
        source = pipeline.get_by_name("src")
        pad = source.get_static_pad("src") if source is not None else None
        if pad is None:
            return

        def on_buffer(_pad, info):
            caps = _pad.get_current_caps()
            if caps is not None:
                structure = caps.get_structure(0)
                ok_w, width = structure.get_int("width")
                ok_h, height = structure.get_int("height")
                if ok_w and ok_h:
                    log.info(
                        "录制首帧：buffer=%d×%d，portal 报的流=%s×%s，monitor=%s×%s@%s",
                        width, height,
                        getattr(self.stream, "width", "?"),
                        getattr(self.stream, "height", "?"),
                        getattr(self.monitor, "width", "?"),
                        getattr(self.monitor, "height", "?"),
                        getattr(self.monitor, "scale", "?"),
                    )
            return Gst.PadProbeReturn.REMOVE

        pad.add_probe(Gst.PadProbeType.BUFFER, on_buffer)

    def _watch_pipeline_state(self, attempts: int = 0) -> bool:
        """等管线真的进入 PLAYING。

        以前只在 300ms 后看一眼，没进 PLAYING 就只记一条 warning 然后当作在录，
        结果是"界面说录制已开始、文件里却没有画面"。pipewiresrc 拿不到 buffer 时
        会一直停在 PAUSED，必须当成失败告诉用户。
        """
        if self.pipeline is None or self._stopping:
            return False
        _ret, state, _pending = self.pipeline.get_state(0)
        if state == Gst.State.PLAYING:
            log.info("录制已进入 PLAYING")
            self.app.toast("录制已开始（MKV / H.264）· 暂停/停止在屏幕底部控制条")
            return False
        if attempts >= 25:  # 200ms × 25 ≈ 5 秒
            log.warning("录制管线 5 秒内没有进入 PLAYING（当前 %s），放弃本次录制", state)
            self._abort("录屏没有开始：系统没有把画面送过来。请重新录一次；"
                        "如果一直这样，到设置里重新授权屏幕。")
            return False
        return True

    def _on_bus_message(self, _bus, message: Gst.Message) -> bool:
        if message.type == Gst.MessageType.ERROR:
            error, debug = message.parse_error()
            log.error("录制错误：%s（%s）", error.message, debug)
            self.bus_watch = 0
            if not self._stopping:
                self.app.toast(f"录制中断：{error.message}")
                self._finalize_stop()
            return False
        if message.type == Gst.MessageType.EOS:
            self._eos = True
            self.bus_watch = 0
            if self._pending_restart:
                self._pending_restart = False
                self._restart_segment()
            elif self._stopping:
                self._finalize_stop()
            return False
        return True

    def _tick(self) -> bool:
        if self.state not in ("recording", "paused"):
            return False
        if not self.paused and not self.overlay_paused:
            self.elapsed += 0.25
        self._send_hud_state()
        return True

    # -- HUD ------------------------------------------------------------
    def _hud_region(self) -> tuple[int, int, int, int]:
        monitor = self.monitor
        region = self.region
        if not monitor or not region:
            return (100, 100, 640, 360)
        if self.is_window_source and self.stream is not None:
            scale = monitor.scale or 1.0
            return (int(self.stream.x), int(self.stream.y),
                    max(2, int(round(self.stream.width / scale))),
                    max(2, int(round(self.stream.height / scale))))
        return (monitor.x + region.x, monitor.y + region.y, region.width, region.height)

    def _open_hud(self) -> None:
        self._close_hud()
        from .x11 import logical_desktop_size, x11_env, xwayland_scale

        package_root = str(Path(__file__).resolve().parent.parent)
        env = x11_env()
        env["GDK_BACKEND"] = "x11"
        env["PYTHONPATH"] = package_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        x, y, w, h = self._hud_region()
        scale_x, scale_y = xwayland_scale(logical_desktop_size())
        command = [
            sys.executable, "-m", "shotx", "--hud-process",
            "--region", f"{x},{y},{w},{h}",
            "--border", "1" if self.show_border else "0",
            "--x11-scale", f"{scale_x:.6f},{scale_y:.6f}",
        ]
        try:
            self.hud = subprocess.Popen(
                command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, bufsize=1, start_new_session=True,
            )
            self.hud_thread = threading.Thread(target=self._read_hud, daemon=True)
            self.hud_thread.start()
            log.info("HUD 已启动：pid=%s region=%s", self.hud.pid, (x, y, w, h))
        except OSError as exc:
            log.warning("HUD 启动失败：%s", exc)

    def _read_hud(self) -> None:
        if self.hud is None or self.hud.stdout is None:
            return
        for line in self.hud.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            command = payload.get("cmd")
            if command == "pause":
                GLib.idle_add(self.toggle_pause)
            elif command == "stop":
                GLib.idle_add(self.stop)
            elif command == "segment":
                GLib.idle_add(self.new_segment)
        log.warning("HUD 进程已退出：returncode=%s", self.hud.poll() if self.hud else None)

    def _send_hud_state(self) -> None:
        if self.hud is None or self.hud.stdin is None:
            return
        level = 0.0
        if self.mic_enabled:
            level = 0.35 + 0.25 * (0.5 + 0.5 * math.sin(self.elapsed * 5))
        payload = {
            "cmd": "state",
            "elapsed": int(self.elapsed),
            "paused": self.paused or self.overlay_paused,
            "mic": level,
            "mic_enabled": self.mic_enabled,
            "segments": self.segment,
        }
        try:
            self.hud.stdin.write(json.dumps(payload) + "\n")
            self.hud.stdin.flush()
        except (OSError, ValueError):
            pass

    def _close_hud(self) -> None:
        if self.hud is not None:
            try:
                if self.hud.stdin:
                    self.hud.stdin.write(json.dumps({"cmd": "close"}) + "\n")
                    self.hud.stdin.flush()
                self.hud.terminate()
            except (OSError, ValueError):
                pass
            self.hud = None

    # -- 控制 -----------------------------------------------------------
    def toggle_pause(self) -> None:
        if self.state not in ("recording", "paused"):
            return
        self.paused = not self.paused
        self.state = "paused" if self.paused else "recording"
        if self.pipeline is not None:
            self.pipeline.set_state(Gst.State.PAUSED if self.paused else Gst.State.PLAYING)
        self._send_hud_state()

    def pause_for_overlay(self) -> None:
        if self.state in ("recording", "paused") and not self.overlay_paused:
            self.overlay_paused = True
            if self.pipeline is not None:
                self.pipeline.set_state(Gst.State.PAUSED)

    def resume_after_overlay(self) -> None:
        if self.state in ("recording", "paused") and self.overlay_paused:
            self.overlay_paused = False
            if self.pipeline is not None and not self.paused:
                self.pipeline.set_state(Gst.State.PLAYING)

    def new_segment(self) -> None:
        if self.state not in ("recording", "paused") or self.pipeline is None:
            return
        # 分段按钮按住/连点会连发好几条 segment，旧代码会连开好几个文件。
        # 1 秒内只认一次，重启期间也不接受新请求。
        if self._pending_restart or self._stopping:
            return
        now = time.monotonic()
        if now - self._last_segment_at < 1.0:
            return
        self._last_segment_at = now
        self._pending_restart = True
        self.pipeline.send_event(Gst.Event.new_eos())
        GLib.timeout_add(1200, self._restart_if_needed)

    def _restart_if_needed(self) -> bool:
        if self._pending_restart:
            self._pending_restart = False
            self._restart_segment()
        return False

    def _restart_segment(self) -> None:
        if self.pipeline is not None:
            self.pipeline.set_state(Gst.State.NULL)
            self._drop_bus()
            self.pipeline = None
        self._close_fd()
        if self.current_path is not None:
            self.files.append(self.current_path)
        self.segment += 1
        self._start_pipeline()
        self._send_hud_state()

    def stop(self) -> None:
        if self.state in ("idle", "stopping"):
            return
        if self.state == "countdown":
            if self._countdown_window is not None:
                self._countdown_window.destroy()
                self._countdown_window = None
            self.state = "stopping"
            self._finalize_stop()
            return
        self._stopping = True
        self.state = "stopping"
        self._close_hud()
        if self.pipeline is not None:
            self.pipeline.send_event(Gst.Event.new_eos())
        GLib.timeout_add(1600, self._force_stop)

    def _force_stop(self) -> bool:
        if self.state == "stopping":
            self._finalize_stop()
        return False

    def _finalize_stop(self) -> None:
        if self.state == "idle":
            return
        if self.pipeline is not None:
            self.pipeline.set_state(Gst.State.NULL)
            self._drop_bus()
            self.pipeline = None
        self._close_fd()
        if self.timer_id:
            GLib.source_remove(self.timer_id)
            self.timer_id = 0
        if self.current_path is not None:
            self.files.append(self.current_path)
            self.current_path = None
        self._release_session()
        self._close_hud()
        self.state = "idle"
        self._stopping = False
        self.paused = False
        self.overlay_paused = False
        files = [path for path in self.files if path.exists()]
        self.files = []
        log.info("录制结束：%d 个文件，%d 字节", len(files), sum(p.stat().st_size for p in files))
        if files:
            total = sum(path.stat().st_size for path in files)
            names = "、".join(path.name for path in files[:3])
            self.app.toast(f"录制已保存：{names}（{human_size(total)}）")
            if self.app.config.config.capture.notify:
                self.app.notify("录制完成", f"{names} · {human_size(total)}")
        self.app.capture.release_from_recording()

    def shutdown(self) -> None:
        """退出程序时同步收尾，不等待 EOS。"""
        if self._countdown_window is not None:
            try:
                self._countdown_window.destroy()
            except Exception:
                pass
            self._countdown_window = None
        self._stopping = True
        self.state = "stopping"
        if self.pipeline is not None:
            try:
                self.pipeline.set_state(Gst.State.NULL)
            except Exception:
                pass
            self.pipeline = None
            self._drop_bus()
        self._finalize_stop()

    def _abort(self, message: str) -> None:
        log.warning("录制中止：%s", message)
        self.app.toast(message)
        self.state = "stopping"
        self._finalize_stop()

    def _close_fd(self) -> None:
        if self.current_fd is not None and self.fd_owned:
            try:
                os.close(self.current_fd)
            except OSError:
                pass
        self.current_fd = None
        self.fd_owned = False

    def _drop_bus(self) -> None:
        if self.pipeline is not None and self.bus_watch:
            try:
                self.pipeline.get_bus().remove_watch()
            except Exception:
                pass
        self.bus_watch = 0

    def _release_session(self) -> None:
        if self.owns_window_session and self.session is not None:
            self.session.close()
        self.session = None
        self.owns_window_session = False
        self.stream = None
        self.window_size = None
        self.window_crop = None
