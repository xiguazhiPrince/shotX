"""把截图放进剪贴板。

优先用 ``wl-copy``：它自己持有 Wayland selection，即使 ShotX 退出，
粘贴内容也还在。没有 wl-copy 时退回 GTK 剪贴板（需要程序存活）。
"""

from __future__ import annotations

import shutil
import subprocess
import threading

from PIL import Image

from . import imageio
from .log import get_logger

log = get_logger("clipboard")

_wl_copy_process: subprocess.Popen | None = None


def wl_copy_available() -> bool:
    return shutil.which("wl-copy") is not None


def paste_image() -> Image.Image | None:
    """从 Wayland 剪贴板读一张图；没有就返回 None。"""
    if not shutil.which("wl-paste"):
        return None
    try:
        completed = subprocess.run(
            ["wl-paste", "--no-newline", "--type", "image/png"],
            capture_output=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("读取剪贴板失败：%s", exc)
        return None
    if completed.returncode != 0 or not completed.stdout:
        return None
    try:
        from . import imageio

        return imageio.load_bytes(completed.stdout)
    except Exception as exc:
        log.debug("剪贴板里不是可解析的图片：%s", exc)
        return None


def copy_image(image: Image.Image, *, paste_once: bool = False) -> tuple[bool, str]:
    global _wl_copy_process
    data = imageio.encode(image, "png")
    if wl_copy_available():
        if _wl_copy_process is not None and _wl_copy_process.poll() is None:
            try:
                _wl_copy_process.terminate()
            except OSError:
                pass
        command = ["wl-copy", "--type", "image/png"]
        if paste_once:
            command.append("--paste-once")
        try:
            process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            log.warning("wl-copy 启动失败：%s", exc)
        else:
            _wl_copy_process = process

            def feed() -> None:
                # wl-copy 会一直活着持有 selection，绝不能在主线程等它退出
                try:
                    assert process.stdin is not None
                    process.stdin.write(data)
                    process.stdin.close()
                except (BrokenPipeError, OSError, ValueError):
                    pass

            threading.Thread(target=feed, name="shotx-wl-copy", daemon=True).start()
            log.info("已复制到剪贴板（wl-copy）")
            return True, "wl-copy"

    try:
        return _copy_via_gdk(data)
    except Exception as exc:
        log.error("GTK 剪贴板失败：%s", exc)
        return False, str(exc)


def _copy_via_gdk(data: bytes) -> tuple[bool, str]:
    import gi

    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, GLib

    display = Gdk.Display.get_default()
    if display is None:
        return False, "没有可用的显示服务"
    clipboard = display.get_clipboard()
    provider = Gdk.ContentProvider.new_for_bytes("image/png", GLib.Bytes.new(data))
    clipboard.set_content(provider)
    log.info("已复制到剪贴板（GTK）")
    return True, "gdk"
