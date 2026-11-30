"""应用主题：跟随系统 / 暗黑 / 明亮。

浅色 CSS 只作用在 ``window.control-center`` 上，所以同一个进程里的截图覆盖层
不会被染色；贴图/录制 HUD 是独立进程，本来就只加载深色基础样式。
"""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, Gtk


class ThemeManager:
    def __init__(self, on_system_change=None) -> None:
        self.on_system_change = on_system_change
        self.mode = "dark"
        self.provider: Gtk.CssProvider | None = None
        self._css = Path(__file__).with_name("ui").joinpath("light.css").read_bytes()
        self._settings = Gio.Settings.new("org.gnome.desktop.interface")
        self._settings.connect("changed::color-scheme", self._on_system_changed)

    def apply(self, mode: str) -> None:
        self.mode = mode if mode in ("system", "dark", "light") else "dark"
        display = Gdk.Display.get_default()
        if display is None:
            return
        if self.resolve() == "light":
            if self.provider is None:
                provider = Gtk.CssProvider()
                provider.load_from_data(self._css)
                self.provider = provider
                Gtk.StyleContext.add_provider_for_display(
                    display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1,
                )
        elif self.provider is not None:
            Gtk.StyleContext.remove_provider_for_display(display, self.provider)
            self.provider = None

    def resolve(self) -> str:
        if self.mode in ("dark", "light"):
            return self.mode
        try:
            scheme = self._settings.get_string("color-scheme")
        except Exception:
            scheme = "default"
        return "dark" if scheme == "prefer-dark" else "light"

    def _on_system_changed(self, *_args) -> None:
        if self.mode == "system":
            self.apply("system")
            if self.on_system_change:
                self.on_system_change()
