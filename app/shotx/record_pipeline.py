"""录制管线的纯函数部分。

单独拆出来有两个原因：

1. 可以脱离 Gtk / Gst 做单元测试（不会再因为启动界面影响桌面）；
2. 裁剪、缩放、编码参数的推导是纯数学，值得被测试钉住。

本机没有 ``h264parse``，所以 MP4 封装不可用；输出用 Matroska（.mkv）+
H.264 + AAC。Matroska 的 H.264 支持 byte-stream，x264enc 可以直接接。
"""

from __future__ import annotations

from dataclasses import dataclass

from PIL import Image

from .imageio import scale_for_resolution
from .model import MonitorInfo, Rect


@dataclass(frozen=True)
class Crop:
    left: int
    top: int
    width: int
    height: int

    def right(self, stream_width: int) -> int:
        return max(0, stream_width - self.left - self.width)

    def bottom(self, stream_height: int) -> int:
        return max(0, stream_height - self.top - self.height)

    def is_full(self, stream_width: int, stream_height: int) -> bool:
        return (self.left == 0 and self.top == 0
                and self.width >= stream_width and self.height >= stream_height)


def content_crop(image, threshold: int = 8, min_density: float = 0.08):
    """窗口录制时，从整块画布里找出窗口真正占据的矩形。

    GNOME 给窗口共享的是一块"开始共享那一刻大小的画布"（通常是整块屏幕）：
    窗口画在左上角，其余是黑。不裁的话录出来就是"窗口缩在角落 + 大片黑边"。

    用行/列"密度"而不是简单的外接框：鼠标指针、通知这类小斑点会落在黑区里，
    按外接框算会把黑边一起留下来（12-01 12:15 那次就是这么裁错的）。
    只有"这一行/这一列有足够多的像素是亮的"才算窗口的一部分。

    保守起见：内容不到画布的 20%、或者本来就铺满，都不裁（返回 None）。
    """
    if image is None:
        return None
    width, height = image.size
    if width < 64 or height < 64:
        return None
    gray = image.convert("L")
    # 黑边可能是纯黑，也可能带一点抖动，阈值给到 8
    mask = gray.point(lambda value: 255 if value > threshold else 0)
    # 缩成 1 像素宽/高，得到每一行、每一列的"亮像素占比"（0~255）
    rows = list(mask.resize((1, height), Image.BOX).getdata())
    cols = list(mask.resize((width, 1), Image.BOX).getdata())
    limit = 255 * min_density
    row_hits = [index for index, value in enumerate(rows) if value > limit]
    col_hits = [index for index, value in enumerate(cols) if value > limit]
    if not row_hits or not col_hits:
        return None
    top, bottom = row_hits[0], row_hits[-1] + 1
    left, right = col_hits[0], col_hits[-1] + 1
    if (right - left) * (bottom - top) < 0.2 * width * height:
        return None
    if right - left >= width - 4 and bottom - top >= height - 4:
        return None
    left = max(0, left - 2)
    top = max(0, top - 2)
    right = min(width, right + 2)
    bottom = min(height, bottom + 2)
    right -= (right - left) % 2
    bottom -= (bottom - top) % 2
    width_out, height_out = right - left, bottom - top
    if width_out < 64 or height_out < 64:
        return None
    return (left, top, width_out, height_out)


def _even(value: int) -> int:
    return max(0, value // 2 * 2)


def compute_crop(region: Rect, monitor: MonitorInfo, stream_size: tuple[int, int]) -> Crop:
    """把屏内逻辑选区换算成流像素裁剪框，并保证偶数（yuv420p）。"""
    stream_width, stream_height = stream_size
    if stream_width <= 0 or stream_height <= 0:
        raise ValueError("画面流尺寸无效")
    if region.is_empty():
        raise ValueError("录制区域为空")
    scale_x = stream_width / monitor.width if monitor.width else 1.0
    scale_y = stream_height / monitor.height if monitor.height else 1.0
    left = _even(int(round(region.x * scale_x)))
    top = _even(int(round(region.y * scale_y)))
    width = max(2, _even(int(round(region.width * scale_x))))
    height = max(2, _even(int(round(region.height * scale_y))))
    left = min(left, max(0, stream_width - 2))
    top = min(top, max(0, stream_height - 2))
    width = min(width, stream_width - left)
    height = min(height, stream_height - top)
    return Crop(left, top, max(2, _even(width)), max(2, _even(height)))


def target_size(crop: Crop, resolution: str) -> tuple[int, int]:
    return scale_for_resolution(crop.width, crop.height, resolution)


def audio_sources(mic: bool, system_audio: bool) -> list[str]:
    sources: list[str] = []
    if mic:
        sources.append(
            "pulsesrc device=@DEFAULT_SOURCE@ ! queue ! audioconvert ! audioresample "
            "! audio/x-raw,rate=48000,channels=2"
        )
    if system_audio:
        sources.append(
            "pulsesrc device=@DEFAULT_MONITOR@ ! queue ! audioconvert ! audioresample "
            "! audio/x-raw,rate=48000,channels=2"
        )
    return sources


def quote_path(path: str) -> str:
    escaped = str(path).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def build_description(*, fd: int | None, node_id: int,
                      stream_size: tuple[int, int], crop: Crop,
                      target: tuple[int, int], output_path: str,
                      fps: int, bitrate_kbps: int,
                      sources: list[str]) -> str:
    """返回 ``gst_parse_launch`` 用的描述字符串。"""
    if fd is None:
        raise ValueError("缺少 PipeWire 文件描述符")
    if node_id < 0:
        raise ValueError("画面流节点无效")
    stream_width, stream_height = stream_size
    if target[0] <= 0 or target[1] <= 0:
        raise ValueError("目标分辨率无效")
    if fps <= 0:
        raise ValueError("帧率无效")

    video = (
        f"pipewiresrc name=src fd={int(fd)} path={int(node_id)} do-timestamp=true "
        "! queue max-size-buffers=3 leaky=downstream "
        "! videoconvert "
    )
    if not crop.is_full(stream_width, stream_height):
        video += (
            "! videocrop "
            f"left={_even(crop.left)} right={_even(crop.right(stream_width))} "
            f"top={_even(crop.top)} bottom={_even(crop.bottom(stream_height))} "
        )
    video += (
        "! videorate "
        # add-borders 默认 true：源画面比例和输出不一致时会自动补黑边。
        # 录制要的是"填满输出"，所以关掉；像素比钉 1:1，避免源 PAR 变化时被拉成信箱。
        "! videoscale add-borders=false "
        f"! video/x-raw,format=I420,width={_even(target[0])},height={_even(target[1])},"
        f"framerate={int(fps)}/1,pixel-aspect-ratio=1/1 "
        f"! x264enc tune=zerolatency speed-preset=veryfast bitrate={int(bitrate_kbps)} "
        f"key-int-max={max(30, int(fps) * 2)} "
        "! queue "
    )

    location = quote_path(output_path)
    if not sources:
        return video + f"! matroskamux ! filesink location={location}"

    if len(sources) == 1:
        audio = sources[0] + " ! avenc_aac bitrate=128000 ! aacparse ! queue ! mux."
        return (
            video + "! matroskamux name=mux ! filesink location=" + location
            + "  " + audio
        )

    audio = (
        "audiomixer name=amix ! audioconvert ! audioresample "
        "! audio/x-raw,rate=48000,channels=2 "
        "! avenc_aac bitrate=128000 ! aacparse ! queue ! mux."
    )
    inputs = "  ".join(f"{source} ! amix.sink_{index}" for index, source in enumerate(sources))
    return (
        video + "! matroskamux name=mux ! filesink location=" + location
        + "  " + audio + "  " + inputs
    )
