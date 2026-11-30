"""主窗口：侧栏 + 四个页面。"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk

from .. import APP_ID, APP_NAME, APP_VERSION
from ..context import AppContext
from . import icons
from .about import AboutPage
from .home import HomePage
from .recent_page import RecentPage
from .settings import SettingsPage
from .widgets import Toast, clickable, dot, hbox, icon, load_css, spacer, text, vbox, ui_muted

NAV = (
    ("home", "控制中心", "home"),
    ("recent", "最近保存", "history"),
    ("settings", "设置", "sliders"),
    ("about", "关于与更新", "info"),
)


class ControlCenter(Gtk.ApplicationWindow):
    def __init__(self, application, context: AppContext) -> None:
        super().__init__(application=application)
        self.add_css_class("control-center")
        load_css()
        self.ctx = context
        self.set_default_size(
            max(1180, context.config.config.ui.window_width),
            max(720, context.config.config.ui.window_height),
        )
        self.set_size_request(1180, 720)
        self.set_title(APP_NAME)
        self.set_titlebar(self._titlebar())

        self.overlay = Gtk.Overlay()
        self.set_child(self.overlay)
        root = hbox(0)
        self.overlay.set_child(root)
        self.toast = Toast(self.overlay)

        self.sidebar = self._sidebar()
        root.append(self.sidebar)

        content = vbox(0)
        content.add_css_class("content")
        content.set_hexpand(True)
        content.set_vexpand(True)
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(120)
        self.stack.set_hexpand(True)
        self.stack.set_vexpand(True)
        content.append(self.stack)
        root.append(content)

        self.pages = {
            "home": HomePage(context, self.toast, self.show_page),
            "recent": RecentPage(context, self.toast),
            "settings": SettingsPage(context, self.toast, self.show_page),
            "about": AboutPage(context, self.toast),
        }
        for key, page in self.pages.items():
            self.stack.add_named(page.widget, key)

        self.show_page(context.config.config.ui.page or "home")
        self.connect("close-request", self._on_close)
        if context.toast is None:
            context.toast = self.toast.show

    # ------------------------------------------------------------------
    def _titlebar(self) -> Gtk.Widget:
        handle = Gtk.WindowHandle()
        bar = hbox(0)
        bar.add_css_class("titlebar")
        bar.append(spacer())
        controls = Gtk.WindowControls(side=Gtk.PackType.END)
        controls.set_valign(Gtk.Align.CENTER)
        bar.append(controls)
        bar.set_margin_end(8)
        handle.set_child(bar)
        return handle

    def _sidebar(self) -> Gtk.Widget:
        side = vbox(20)
        side.add_css_class("sidebar")
        # 224 是含左右 14px 内边距的总宽；CSS padding 在内容盒外，所以内容宽 196
        side.set_size_request(196, -1)

        brand = hbox(10)
        logo = Gtk.CenterBox()
        logo.set_size_request(34, 34)
        logo.add_css_class("icon-tile")
        logo.add_css_class("accent")
        logo.set_valign(Gtk.Align.CENTER)
        logo.set_center_widget(icon("camera", "#1a1204", 19))
        brand.append(logo)
        names = vbox(2)
        names.append(text("定格", "strong"))
        names.append(text(f"ShotX {APP_VERSION}", "mono faint"))
        brand.append(names)
        side.append(brand)

        nav = vbox(2)
        self.nav_buttons: dict[str, Gtk.Widget] = {}
        for key, label, icon_name in NAV:
            row = hbox(10, "nav")
            row.set_hexpand(True)
            row.append(icon(icon_name, ui_muted(), 16))
            row.append(text(label, "small"))
            clickable(row, lambda k=key: self.show_page(k))
            self.nav_buttons[key] = row
            nav.append(row)
        side.append(nav)
        # 弹性空隙：把运行状态推到侧栏底部
        gap = Gtk.Box()
        gap.set_vexpand(True)
        side.append(gap)
        side.append(self._status_card())
        return side

    def _status_card(self) -> Gtk.Widget:
        card = vbox(6)
        card.add_css_class("card-soft")
        card.set_margin_top(4)
        card.set_margin_start(0)
        card.set_margin_end(0)
        inner = vbox(6)
        inner.set_margin_top(11)
        inner.set_margin_bottom(11)
        inner.set_margin_start(12)
        inner.set_margin_end(12)
        row = hbox(6)
        row.append(dot("#3ed598", 6))
        row.append(text("服务运行中 · 托盘常驻" if self.ctx.tray_available else "服务运行中", "caption"))
        inner.append(row)
        env = "wayland · pipewire" if self.ctx.session_type == "wayland" else "x11 · pipewire"
        inner.append(text(env, "mono faint"))
        card.append(inner)
        return card

    # ------------------------------------------------------------------
    def show_page(self, key: str = "home") -> None:
        if key not in self.pages:
            key = "home"
        self.stack.set_visible_child_name(key)
        for name, button in self.nav_buttons.items():
            if name == key:
                button.add_css_class("active")
            else:
                button.remove_css_class("active")
        page = self.pages.get(key)
        if page is not None and hasattr(page, "refresh"):
            try:
                page.refresh()
            except Exception:
                from ..log import get_logger

                get_logger("ui").exception("刷新页面失败：%s", key)
        self.ctx.config.config.ui.page = key
        self.ctx.config.save()

    def present_with_token(self, token: str | None = None) -> None:
        if token:
            try:
                self.set_startup_id(token)
            except Exception:
                pass
        self.present()

    def _on_close(self, *_args) -> bool:
        cfg = self.ctx.config.config.general
        if cfg.close_to_tray and cfg.tray_persist and self.ctx.tray_available:
            self.set_visible(False)
            return True
        self.ctx.call("quit_app")
        return True
