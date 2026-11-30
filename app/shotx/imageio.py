"""图像读写与像素处理（Pillow）。

只用 Pillow 做编解码、裁剪、缩略图和马赛克；
矢量标注交给 Cairo/Pango（见 ``annotate.py``），这样文字和描边在任意缩放下都干净。
"""

from __future__ import annotations

import hashlib
import io
import random
import tempfile
from pathlib import Path

from PIL import Image as PILImage

from .model import Rect

FORMAT_ALIASES = {"jpeg": "jpg", "png": "png", "webp": "webp", "jpg": "jpg"}
EXTENSIONS = {"png": ".png", "jpg": ".jpg", "webp": ".webp"}
MIME_TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}


class ImageError(RuntimeError):
    pass


def load_image(path: str | Path) -> PILImage.Image:
    try:
        image = PILImage.open(path)
        image.load()
    except (OSError, ValueError) as exc:
        raise ImageError(f"无法读取图片：{path}（{exc}）") from exc
    return image.convert("RGBA")


def load_bytes(data: bytes) -> PILImage.Image:
    try:
        image = PILImage.open(io.BytesIO(data))
        image.load()
    except (OSError, ValueError) as exc:
        raise ImageError(f"无法解析图片数据：{exc}") from exc
    return image.convert("RGBA")


def normalize_format(fmt: str) -> str:
    fmt = (fmt or "png").lower().lstrip(".")
    fmt = FORMAT_ALIASES.get(fmt, fmt)
    if fmt not in EXTENSIONS:
        raise ImageError(f"不支持的图片格式：{fmt}")
    return fmt


def encode(image: PILImage.Image, fmt: str = "png", quality: int = 92) -> bytes:
    fmt = normalize_format(fmt)
    out = io.BytesIO()
    if fmt == "png":
        # 有透明通道就保留，否则转 RGB 省体积
        if image.mode == "RGBA" and image.getextrema()[3] == (255, 255):
            image = image.convert("RGB")
        image.save(out, format="PNG", optimize=True)
    elif fmt == "jpg":
        image.convert("RGB").save(out, format="JPEG", quality=quality, optimize=True, progressive=True)
    else:
        image.save(out, format="WEBP", quality=quality, method=4)
    return out.getvalue()


def save_bytes(data: bytes, path: str | Path) -> None:
    from .paths import atomic_write

    atomic_write(Path(path), data, mode=0o644)


def crop(image: PILImage.Image, rect: Rect) -> PILImage.Image:
    rect = rect.clamped(image.width, image.height)
    if rect.is_empty():
        raise ImageError("选区为空")
    return image.crop((rect.x, rect.y, rect.right, rect.bottom))


def thumbnail(image: PILImage.Image, width: int, height: int) -> PILImage.Image:
    copy = image.copy()
    copy.thumbnail((width, height), PILImage.Resampling.LANCZOS)
    return copy


def mosaic_seed(rect: Rect) -> int:
    return (rect.x * 73856093) ^ (rect.y * 19349663) ^ (rect.width * 83492791) ^ rect.height


def pixelate_region(region: PILImage.Image, block: int | None = None, *,
                    noise: int = 10, seed: int = 0) -> PILImage.Image:
    """对一块区域做马赛克：分块取平均，再放大成色块。

    ``noise`` 会给每个色块叠加同通道的轻微随机偏移，破坏均匀色块的规律，
    降低“按字体/版式反推像素化文本”的成功率。真正的敏感信息请用实心遮挡。
    """
    if block is None:
        block = max(12, int(round(region.width / 20)))
    block = max(3, block)
    small = region.resize(
        (max(1, region.width // block), max(1, region.height // block)),
        PILImage.Resampling.BILINEAR,
    )
    if noise > 0:
        rng = random.Random(seed)
        pixels = small.load()
        for y in range(small.height):
            for x in range(small.width):
                pixel = pixels[x, y]
                delta = rng.randint(-noise, noise)
                if len(pixel) >= 4:
                    r, g, b, a = pixel
                    pixels[x, y] = (_clamp8(r + delta), _clamp8(g + delta),
                                    _clamp8(b + delta), a)
                else:
                    r, g, b = pixel
                    pixels[x, y] = (_clamp8(r + delta), _clamp8(g + delta),
                                    _clamp8(b + delta))
    return small.resize(region.size, PILImage.Resampling.NEAREST)


def scramble_region(size: tuple[int, int], block: int | None = None, *,
                    salt: str = "") -> PILImage.Image:
    """不可逆打码：按块生成与原始像素无关的随机灰阶块。

    这里完全不读取原图颜色，AI/去像素化没有可反推的信号；
    代价是结果看起来像噪声块，而不是原图的马赛克。
    """
    block = max(3, block or max(12, int(round(size[0] / 20))))
    columns = max(1, size[0] // block)
    rows = max(1, size[1] // block)
    small = PILImage.new("RGBA", (columns, rows))
    digest = hashlib.sha256(f"{salt}|{size[0]}x{size[1]}|{block}".encode()).digest()
    rng = random.Random(int.from_bytes(digest, "big"))
    pixels = small.load()
    for y in range(rows):
        for x in range(columns):
            value = rng.randrange(48, 208)
            pixels[x, y] = (value, value, value, 255)
    return small.resize(size, PILImage.Resampling.NEAREST)


def _clamp8(value: int) -> int:
    return max(0, min(255, int(value)))


def pixelate(image: PILImage.Image, rect: Rect, block: int | None = None, *,
             solid: bool = False, color: str = "#000000",
             noise: int = 10, salt: str = "", strong: bool = True) -> PILImage.Image:
    """把区域做成马赛克或实心遮挡（返回新图，不修改原图）。"""
    rect = rect.clamped(image.width, image.height)
    if rect.is_empty():
        return image
    out = image.copy()
    if solid:
        from PIL import ImageDraw

        draw = ImageDraw.Draw(out)
        draw.rectangle((rect.x, rect.y, rect.right, rect.bottom), fill=color)
        return out
    region = out.crop((rect.x, rect.y, rect.right, rect.bottom))
    if strong:
        patched = scramble_region(region.size, block, salt=salt)
    else:
        patched = pixelate_region(region, block, noise=noise, seed=mosaic_seed(rect))
    out.paste(patched, (rect.x, rect.y))
    return out


def sample_color(image: PILImage.Image, x: int, y: int) -> tuple[int, int, int]:
    x = max(0, min(int(x), image.width - 1))
    y = max(0, min(int(y), image.height - 1))
    r, g, b = image.convert("RGB").getpixel((x, y))
    return (r, g, b)


def color_to_hex(color: tuple[int, int, int]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*color)


def round_corners(image: PILImage.Image, radius: int = 10) -> PILImage.Image:
    """把图片四角做成圆角（用于缩略图/贴图预览）。"""
    from PIL import ImageDraw

    image = image.convert("RGBA")
    mask = PILImage.new("L", image.size, 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle((0, 0, image.width - 1, image.height - 1), radius=radius, fill=255)
    out = PILImage.new("RGBA", image.size, (0, 0, 0, 0))
    out.paste(image, (0, 0), mask)
    return out


def resize_to_fit(image: PILImage.Image, max_width: int, max_height: int) -> PILImage.Image:
    copy = image.copy()
    copy.thumbnail((max_width, max_height), PILImage.Resampling.LANCZOS)
    return copy


def scale_for_resolution(width: int, height: int, resolution: str) -> tuple[int, int]:
    """录制目标分辨率：native / 1080p / 720p，保持比例并取偶数。"""
    if resolution == "native":
        target = (width, height)
    else:
        target_height = 1080 if resolution == "1080p" else 720
        scale = target_height / height if height else 1
        target = (int(round(width * scale)), target_height)
    # yuv420p 需要偶数
    return (max(2, target[0] // 2 * 2), max(2, target[1] // 2 * 2))
