"""无图形界面的自检。

只碰配置、Pillow、GStreamer 元素工厂、D-Bus 属性查询，
不创建任何窗口，也不触发系统授权对话框。适合在终端里先跑一遍：

    shotx --selftest
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from gi.repository import GLib

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, fn) -> None:
    try:
        detail = fn()
        RESULTS.append((name, True, str(detail or "")))
    except Exception as exc:  # noqa: BLE001
        RESULTS.append((name, False, f"{type(exc).__name__}: {exc}"))


def run() -> int:
    check("配置读写", _config_roundtrip)
    check("文件名模板", _naming)
    check("标注渲染", _annotate)
    check("录制管线", _pipeline)
    check("portal 参数", _portal_variants)
    check("desktop 条目", _desktop_entry)
    check("GStreamer 元素", _gst_elements)
    check("剪贴板", _clipboard)
    check("portal 版本", _portal_versions)
    check("截图兜底", _screenshot_fallback)
    check("X11 授权", _x11_auth)

    failed = 0
    for name, ok, detail in RESULTS:
        mark = "✓" if ok else "✗"
        print(f"{mark} {name}" + (f"：{detail}" if detail and not ok else ""))
        if not ok:
            failed += 1
    print(f"\n{len(RESULTS) - failed}/{len(RESULTS)} 通过")
    return 1 if failed else 0


def _config_roundtrip():
    from .config import ConfigStore
    from .paths import Paths

    with tempfile.TemporaryDirectory() as tmp:
        env = {
            "SHOTX_CONFIG_HOME": f"{tmp}/config",
            "SHOTX_CACHE_HOME": f"{tmp}/cache",
            "SHOTX_DATA_HOME": f"{tmp}/data",
            "XDG_CONFIG_HOME": f"{tmp}/config",
            "XDG_DATA_HOME": f"{tmp}/data",
        }
        old = {key: os.environ.get(key) for key in env}
        os.environ.update(env)
        try:
            paths = Paths()
            paths.ensure()
            store = ConfigStore(paths)
            cfg = store.load()
            cfg.capture.format = "webp"
            store.save()
            again = ConfigStore(paths)
            assert again.load().capture.format == "webp"
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
    return "config.toml"


def _naming():
    from .naming import render_template

    value = render_template("ShotX_{date}_{time}", seq=2, app="Firefox")
    assert value.startswith("ShotX_")
    return value


def _annotate():
    from PIL import Image

    from . import annotate
    from .model import Rect

    image = Image.new("RGBA", (200, 100), (20, 30, 40, 255))
    out = annotate.render(image, [
        annotate.RectShape(Rect(10, 10, 80, 60), "#ff0000", 4),
        annotate.TextShape((100, 20), "测试", "#f5a524", 18),
    ])
    assert out.size == (200, 100)
    assert out.getpixel((10, 10))[:3] == (255, 0, 0)
    return f"{out.width}×{out.height}"


def _pipeline():
    from .record_pipeline import build_description, compute_crop
    from .model import MonitorInfo, Rect

    monitor = MonitorInfo(index=0, name="M", x=0, y=0, width=2560, height=1440)
    crop = compute_crop(Rect(100, 100, 800, 600), monitor, (2560, 1440))
    desc = build_description(
        fd=3, node_id=4, stream_size=(2560, 1440), crop=crop,
        target=(1920, 1080), output_path="/tmp/selftest.mkv",
        fps=60, bitrate_kbps=8000, sources=[],
    )
    assert "matroskamux" in desc and "pipewiresrc" in desc
    return "MKV / H.264"


def _portal_variants():
    from .portal.screencast import Stream, merge_streams, select_sources_variant
    from .portal.screenshot import screenshot_options
    from .portal.shortcuts import shortcuts_variant

    assert screenshot_options("t", False, True).get_type_string() == "a{sv}"
    assert select_sources_variant("t", 1, True, 2, 2).get_type_string() == "a{sv}"
    assert shortcuts_variant([("a", "b", "c")]).get_type_string() == "a(sa{sv})"

    # 多次 SelectSources 凑齐所有屏幕：重复的流不能算新增，否则会一直问下去。
    known: list = []
    seen: set = set()
    assert merge_streams(known, seen, [Stream(1, 0, 0, 2560, 1440)])
    assert merge_streams(known, seen, [Stream(2, 2560, 0, 1920, 1080)])
    assert len(known) == 2
    assert not merge_streams(known, seen, [Stream(3, 0, 0, 2560, 1440)])
    return "Screenshot / ScreenCast / GlobalShortcuts"


def _screenshot_fallback():
    """兜底：系统截图接口能不能一次拿到整张桌面，并按屏幕切开。"""
    import os
    import tempfile

    from .capture import CaptureService
    from .portal.bus import PortalBus
    from .portal.screenshot import ScreenshotPortal

    loop = GLib.MainLoop()
    outcome: dict = {}

    def done(result) -> None:
        outcome["status"] = result.status
        outcome["error"] = result.error
        outcome["uri"] = result.results.get("uri") if result.ok else None
        GLib.idle_add(loop.quit)

    ScreenshotPortal(PortalBus()).take(done, interactive=False)
    GLib.timeout_add_seconds(20, lambda: (loop.quit(), False)[1])
    loop.run()
    if not outcome.get("uri"):
        return f"系统截图不可用：{outcome.get('error') or '超时'}"

    from . import imageio
    image = imageio.load_image(GLib.filename_from_uri(outcome["uri"])[0])
    monitors = CaptureService.list_monitors()
    pieces = CaptureService()._split_desktop_image(image) if monitors else []
    return f"{image.width}×{image.height}，切成 {len(pieces)} 块屏"


def _desktop_entry():
    from . import APP_ID
    from .desktop import desktop_entry_text
    from .paths import Paths

    text = desktop_entry_text(Paths().launcher_path())
    assert f"StartupWMClass={APP_ID}" in text
    installed = Paths().desktop_file.exists()
    return "已安装" if installed else "未安装（运行 install.sh）"


def _gst_elements():
    import gi

    gi.require_version("Gst", "1.0")
    from gi.repository import Gst

    Gst.init(None)
    missing = [name for name in ("pipewiresrc", "x264enc", "matroskamux", "avenc_aac", "aacparse")
               if Gst.ElementFactory.find(name) is None]
    if missing:
        raise RuntimeError("缺少元素：" + "、".join(missing))
    return "pipewiresrc / x264enc / matroskamux"


def _clipboard():
    from shutil import which

    return "wl-copy" if which("wl-copy") else "GTK 剪贴板（wl-copy 未安装）"


def _portal_versions():
    from gi.repository import Gio

    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    out = []
    for label, interface in (
        ("screenshot", "org.freedesktop.portal.Screenshot"),
        ("screencast", "org.freedesktop.portal.ScreenCast"),
        ("shortcuts", "org.freedesktop.portal.GlobalShortcuts"),
    ):
        try:
            value = bus.call_sync(
                "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
                "org.freedesktop.DBus.Properties", "Get",
                GLib.Variant("(ss)", (interface, "version")),
                GLib.VariantType.new("(v)"), Gio.DBusCallFlags.NONE, 3000, None,
            )
            out.append(f"{label}={value.unpack()[0]}")
        except GLib.Error:
            out.append(f"{label}=不可用")
    return "，".join(out)


def _x11_auth():
    from .x11 import x11_env

    env = x11_env()
    auth = env.get("XAUTHORITY")
    if not auth:
        raise RuntimeError("没有找到 XAUTHORITY；贴图/HUD 的置顶会不可用")
    return auth
