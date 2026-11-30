"""用 GStreamer 从 PipeWire 抓一帧。

只依赖 ``Gst-1.0``（本机没有 GstApp/GstVideo 的 typelib），
所以 appsink 通过信号取 sample，像素格式固定成 ``RGBx``，
避免行对齐（stride）带来的图像错位。
"""

from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gst", "1.0")

from gi.repository import GLib, Gst  # noqa: E402
from PIL import Image

from .log import get_logger

log = get_logger("gst")

_initialized = False


def ensure_gst() -> None:
    global _initialized
    if not _initialized:
        Gst.init(None)
        _initialized = True


class FrameGrabber:
    """一次性的单帧抓取器；每次 grab 都会新建一条短命管线。"""

    def __init__(self) -> None:
        ensure_gst()
        self._pipeline: Gst.Pipeline | None = None
        self._loop = None
        self._watch_id = 0
        self._timeout_id = 0
        self._callback: Callable[[Image.Image | None, str | None], None] | None = None
        self._finished = False

    # -- 对外入口 -------------------------------------------------------
    def grab_pipewire(self, fd: int, node_id: int,
                      callback: Callable[[Image.Image | None, str | None], None],
                      timeout_ms: int = 6000) -> None:
        desc = (
            f"pipewiresrc fd={int(fd)} path={int(node_id)} do-timestamp=true "
            "! videoconvert ! video/x-raw,format=RGBx "
            "! appsink name=sink emit-signals=true max-buffers=2 drop=true sync=false"
        )
        self._run(desc, timeout_ms, callback)

    def grab_test_pattern(self, callback: Callable[[Image.Image | None, str | None], None],
                          timeout_ms: int = 4000) -> None:
        desc = (
            "videotestsrc num-buffers=1 pattern=checkers-8 is-live=false "
            "! video/x-raw,width=64,height=48,format=RGBx "
            "! appsink name=sink emit-signals=true max-buffers=1 drop=false sync=false"
        )
        self._run(desc, timeout_ms, callback)

    # -- 内部 -----------------------------------------------------------
    def _run(self, desc: str, timeout_ms: int,
             callback: Callable[[Image.Image | None, str | None], None]) -> None:
        self._callback = callback
        self._finished = False
        self._got_sample = False
        try:
            pipeline = Gst.parse_launch(desc)
        except GLib.Error as exc:
            log.error("GStreamer 管线创建失败：%s", exc)
            self._complete(None, f"管线创建失败：{exc}")
            return
        self._pipeline = pipeline
        sink = pipeline.get_by_name("sink")
        if sink is None:
            self._complete(None, "找不到 appsink")
            return
        sink.connect("new-sample", self._on_sample)
        bus = pipeline.get_bus()
        bus.add_watch(GLib.PRIORITY_DEFAULT, self._on_bus_message)
        self._watch_id = 0
        self._timeout_id = GLib.timeout_add(timeout_ms, self._on_timeout)
        pipeline.set_state(Gst.State.PLAYING)

    def _on_sample(self, sink) -> Gst.FlowReturn:
        if self._finished:
            return Gst.FlowReturn.OK
        try:
            sample = sink.emit("pull-sample")
        except Exception as exc:  # pragma: no cover
            GLib.idle_add(self._complete, None, f"取帧失败：{exc}")
            return Gst.FlowReturn.ERROR
        if sample is None:
            return Gst.FlowReturn.OK
        image = self._sample_to_image(sample)
        if image is not None:
            self._got_sample = True
        # 重要：new-sample 在 GStreamer 的流线程里触发，
        # 不能在这里直接把管线切到 NULL（会等待流线程退出而死锁）。
        # 把收尾工作丢回主循环。
        if image is None:
            GLib.idle_add(self._complete, None, "无法解析画面格式")
        else:
            GLib.idle_add(self._complete, image, None)
        return Gst.FlowReturn.OK

    def _sample_to_image(self, sample: Gst.Sample) -> Image.Image | None:
        try:
            caps = sample.get_caps()
            structure = caps.get_structure(0)
            width = int(structure.get_value("width"))
            height = int(structure.get_value("height"))
            buffer = sample.get_buffer()
            ok, info = buffer.map(Gst.MapFlags.READ)
            if not ok:
                return None
            try:
                data = bytes(info.data)
            finally:
                buffer.unmap(info)
            expected = width * height * 4
            if len(data) < expected:
                log.error("帧数据不足：%d < %d", len(data), expected)
                return None
            return Image.frombytes("RGBX", (width, height), data[:expected]).convert("RGBA")
        except Exception:
            log.exception("解析 GStreamer 帧失败")
            return None

    def _on_bus_message(self, _bus, message: Gst.Message) -> bool:
        if self._finished:
            return False
        if message.type == Gst.MessageType.ERROR:
            error, debug = message.parse_error()
            log.warning("GStreamer 错误：%s（%s）", error.message, debug)
            self._complete(None, f"取帧失败：{error.message}")
            return False
        if message.type == Gst.MessageType.EOS:
            # 已经抓到画面时，等 idle 把图交给回调，别被 EOS 抢先
            if not self._got_sample:
                self._complete(None, "画面流已结束")
            return False
        return True

    def _on_timeout(self) -> bool:
        self._timeout_id = 0
        if not self._finished:
            log.warning("取帧超时")
            self._complete(None, "取帧超时（系统可能没有授权屏幕访问）")
        return False

    def _complete(self, image: Image.Image | None, error: str | None) -> None:
        if self._finished:
            return
        self._finished = True
        if self._timeout_id:
            GLib.source_remove(self._timeout_id)
            self._timeout_id = 0
        pipeline = self._pipeline
        self._pipeline = None
        if pipeline is not None:
            try:
                bus = pipeline.get_bus()
                if bus is not None:
                    bus.remove_watch()
                pipeline.set_state(Gst.State.NULL)
            except Exception:
                log.exception("停止取帧管线失败")
        callback = self._callback
        self._callback = None
        if callback:
            try:
                callback(image, error)
            except Exception:
                log.exception("取帧回调异常")

    def cancel(self) -> None:
        self._complete(None, "已取消")
