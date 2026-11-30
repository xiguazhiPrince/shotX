"""PIL ↔ Gdk.Texture。"""

from __future__ import annotations

import gi

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib
from PIL import Image

_cache: dict[tuple[int, int, bytes], Gdk.Texture] = {}


def texture_from_pil(image: Image.Image) -> Gdk.Texture:
    rgba = image.convert("RGBA")
    data = rgba.tobytes()
    return Gdk.MemoryTexture.new(
        rgba.width, rgba.height, Gdk.MemoryFormat.R8G8B8A8,
        GLib.Bytes.new(data), rgba.width * 4,
    )


def texture_from_file(path: str) -> Gdk.Texture | None:
    try:
        from gi.repository import GdkPixbuf

        pixbuf = GdkPixbuf.Pixbuf.new_from_file(path)
        return Gdk.Texture.new_for_pixbuf(pixbuf)
    except Exception:
        return None
