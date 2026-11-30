"""放大镜：把光标附近的一小块像素放大，带像素网格和十字线。"""

from __future__ import annotations

from PIL import Image, ImageDraw

from ..imageio import sample_color

LOUPE_SIZE = 140
LOUPE_ZOOM = 9


def make_loupe(image: Image.Image, x: int, y: int, size: int = LOUPE_SIZE,
               zoom: int = LOUPE_ZOOM) -> Image.Image:
    """``x/y`` 是图片像素坐标。"""
    radius = size / (2 * zoom)
    left = x - radius
    top = y - radius
    box = (left, top, left + size / zoom, top + size / zoom)
    crop = Image.new("RGBA", (size // zoom, size // zoom), (0, 0, 0, 0))
    src = image.convert("RGBA")

    # 手工裁剪，边缘外补黑，避免 paste 越界
    src_box = (
        int(round(box[0])), int(round(box[1])),
        int(round(box[2])), int(round(box[3])),
    )
    valid = (
        max(0, src_box[0]), max(0, src_box[1]),
        min(src.width, src_box[2]), min(src.height, src_box[3]),
    )
    if valid[2] > valid[0] and valid[3] > valid[1]:
        piece = src.crop(valid)
        crop.paste(piece, (valid[0] - src_box[0], valid[1] - src_box[1]))

    big = crop.resize((size, size), Image.Resampling.NEAREST)
    draw = ImageDraw.Draw(big, "RGBA")

    # 像素网格
    step = zoom
    for offset in range(0, size + 1, step):
        draw.line((offset, 0, offset, size), fill=(255, 255, 255, 26), width=1)
        draw.line((0, offset, size, offset), fill=(255, 255, 255, 26), width=1)

    # 中心十字
    center = size // 2
    draw.line((0, center, size, center), fill=(245, 165, 36, 230), width=1)
    draw.line((center, 0, center, size), fill=(245, 165, 36, 230), width=1)
    draw.rectangle((center - 3, center - 3, center + 3, center + 3),
                   outline=(255, 255, 255, 255), width=1)

    # 圆形遮罩
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(big, (0, 0), mask)
    # 外圈
    ImageDraw.Draw(out).ellipse((1, 1, size - 2, size - 2),
                                outline=(255, 255, 255, 180), width=2)
    return out


def loupe_readout(image: Image.Image, x: int, y: int) -> tuple[str, str]:
    color = sample_color(image, x, y)
    return f"#{color[0]:02x}{color[1]:02x}{color[2]:02x}", f"{color[0]} {color[1]} {color[2]}"
