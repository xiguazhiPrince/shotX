"""GNOME Shell 窗口识别扩展：安装、启用与状态。

扩展源码在 ``shell_extension/`` 下，随应用一起发布。第一次用到时把文件
复制进用户的 GNOME 扩展目录，并请求 Shell 启用；Wayland 下新装扩展有时
要注销重登一次才会加载，所以状态分成 ready / inactive / unsupported。
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib

from .log import get_logger

log = get_logger("shell_picker")

EXT_UUID = "shotx-window-picker@io.github.shotx"
PICKER_BUS = "io.github.shotx.Picker"
PICKER_PATH = "/io/github/shotx/Picker"
PICKER_IFACE = "io.github.shotx.Picker"

STATUS_READY = "ready"
STATUS_INACTIVE = "inactive"
STATUS_UNSUPPORTED = "unsupported"
STATUS_MISSING = "missing"

STATUS_TEXT = {
    STATUS_READY: "已启用",
    STATUS_INACTIVE: "未启用（可能需要注销重登一次）",
    STATUS_UNSUPPORTED: "当前桌面不支持（仅 GNOME）",
    STATUS_MISSING: "扩展文件缺失，请重新安装 ShotX",
}

SOURCE_DIR = Path(__file__).with_name("shell_extension") / EXT_UUID


def is_gnome() -> bool:
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    return "gnome" in desktop or "unity" in desktop


def extension_dir() -> Path:
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return base / "gnome-shell" / "extensions" / EXT_UUID


def _session_bus():
    try:
        return Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except GLib.Error:
        return None


def available(bus=None) -> bool:
    bus = bus or _session_bus()
    if bus is None:
        return False
    try:
        reply = bus.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "NameHasOwner",
            GLib.Variant("(s)", (PICKER_BUS,)),
            GLib.VariantType.new("(b)"),
            Gio.DBusCallFlags.NONE,
            300,
            None,
        )
        return bool(reply.unpack()[0])
    except GLib.Error:
        return False


def install() -> bool:
    """把扩展文件复制到用户目录；内容没变就不写。"""
    if not SOURCE_DIR.is_dir():
        return False
    target = extension_dir()
    try:
        for source in SOURCE_DIR.rglob("*"):
            if not source.is_file():
                continue
            relative = source.relative_to(SOURCE_DIR)
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            payload = source.read_bytes()
            if not destination.exists() or destination.read_bytes() != payload:
                destination.write_bytes(payload)
            destination.chmod(0o644)
    except OSError as exc:
        log.warning("安装窗口识别扩展失败：%s", exc)
        return False
    return True


def enable() -> bool:
    bus = _session_bus()
    if bus is None:
        return False
    try:
        bus.call_sync(
            "org.gnome.Shell",
            "/org/gnome/Shell",
            "org.gnome.Shell.Extensions",
            "EnableExtension",
            GLib.Variant("(s)", (EXT_UUID,)),
            None,
            Gio.DBusCallFlags.NONE,
            1000,
            None,
        )
        return True
    except GLib.Error as exc:
        log.info("启用窗口识别扩展失败：%s", exc.message)
        return False


def status() -> str:
    if not is_gnome():
        return STATUS_UNSUPPORTED
    if not SOURCE_DIR.is_dir():
        return STATUS_MISSING
    if available():
        return STATUS_READY
    return STATUS_INACTIVE


def ensure() -> str:
    """安装并尝试启用；返回当前状态，不阻塞太久。"""
    if not is_gnome():
        return STATUS_UNSUPPORTED
    if not SOURCE_DIR.is_dir():
        return STATUS_MISSING
    if available():
        return STATUS_READY
    if not install():
        return STATUS_MISSING
    enable()
    return STATUS_READY if available() else STATUS_INACTIVE


def status_text(state: str) -> str:
    return STATUS_TEXT.get(state, state)
