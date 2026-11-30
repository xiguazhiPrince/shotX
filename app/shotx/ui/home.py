"""控制中心首页。"""

from __future__ import annotations

import os
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

from .. import APP_VERSION
from ..clipboard import wl_copy_available
from ..config import format_binding
from ..context import AppContext
from ..naming import human_time
from . import icons
from .widgets import (
    PageHeader,
    Toast,
    card,
    card_body,
    chip,
    clickable,
    dot,
    hbox,
    icon,
    keycaps,
    labeled_button,
    scrolled,
    section_title,
    segmented,
    spacer,
    switch_row,
    text,
    vbox,
    ui_faint,
    ui_line,
    ui_muted,
)


class HomePage:
    def __init__(self, context: AppContext, toast: Toast, open_settings) -> None:
        self.ctx = context
        self.toast = toast
        self.open_settings = open_settings
        self.widget = scrolled(vbox(18))
        self.widget.set_margin_top(24)
        self.widget.set_margin_bottom(24)
        self.widget.set_margin_start(28)
        self.widget.set_margin_end(28)
        self._build()
        self.refresh()

    # ------------------------------------------------------------------
    def _build(self) -> None:
        self.banner = self._build_banner()
        self.widget.append(self.banner)
        self.widget.append(self._build_header())
        self.widget.append(self._build_actions())

        columns = hbox(18)
        columns.set_vexpand(True)
        self.recent_card = self._build_recent()
        self.recent_card.set_hexpand(True)
        columns.append(self.recent_card)

        right = vbox(18)
        right.set_size_request(348, -1)
        self.save_card = self._build_save_location()
        self.startup_card = self._build_startup()
        right.append(self.save_card)
        right.append(self.startup_card)
        right.append(spacer())
        columns.append(right)
        self.widget.append(columns)

    # -- 首启 -----------------------------------------------------------
    def _build_banner(self) -> Gtk.Widget:
        outer = card(css="card-soft", padding=16, spacing=10)
        body = card_body(outer)
        row = hbox(12)
        row.append(icon("shield", "#f5a524", 18))
        column = vbox(3)
        column.set_hexpand(True)
        column.append(text("完成系统集成后才算真正可用", "small strong"))
        column.append(text(
            "授权屏幕访问一次，绑定全局快捷键，就能随时截图。托盘图标需要系统的 AppIndicators 扩展。",
            "caption faint", wrap=True,
        ))
        row.append(column)
        self.banner_actions = hbox(8)
        self.banner_actions.append(labeled_button("授权屏幕", "shield", self._authorize, "accent"))
        self.banner_actions.append(labeled_button("绑定快捷键", "keyboard", self._bind_shortcuts, "ghost"))
        row.append(self.banner_actions)
        body.append(row)
        return outer

    def _authorize(self) -> None:
        self.ctx.call("authorize_capture")

    def _bind_shortcuts(self) -> None:
        self.ctx.call("register_shortcuts")

    # -- 标题 -----------------------------------------------------------
    def _build_header(self) -> Gtk.Widget:
        right = hbox(8)
        clipboard_ok = wl_copy_available()
        right.append(chip("剪贴板已就绪" if clipboard_ok else "剪贴板不可用",
                          "check", "mint" if clipboard_ok else "danger",
                          "#3ed598" if clipboard_ok else "#ff5f57"))
        monitors = self.ctx.capture.list_monitors()
        right.append(chip(f"{len(monitors)} 台屏幕", "monitor", "", ui_faint()))
        gear = Gtk.Button()
        gear.set_child(icon("settings", ui_muted(), 15))
        gear.add_css_class("icon")
        gear.set_tooltip_text("设置")
        gear.connect("clicked", lambda _b: self.open_settings("settings"))
        right.append(gear)
        return PageHeader(
            "控制中心",
            "按 Ctrl + Alt + A 随时截图 · 截图完成后自动进剪贴板",
            right,
        ).widget

    # -- 三个动作 -------------------------------------------------------
    def _action_card(self, *, icon_name: str, title: str, subtitle: str,
                     binding: str, tone: str, callback) -> Gtk.Widget:
        outer = vbox(0)
        outer.add_css_class("action-card")
        inner = vbox(12)
        inner.set_margin_top(16)
        inner.set_margin_bottom(16)
        inner.set_margin_start(16)
        inner.set_margin_end(16)

        top = hbox(10)
        tile = Gtk.CenterBox()
        tile.set_size_request(40, 40)
        tile.add_css_class("icon-tile")
        if tone != "neutral":
            tile.add_css_class(tone)
        tile.set_halign(Gtk.Align.START)
        tile.set_valign(Gtk.Align.CENTER)
        icon_color = {"accent": "#1a1204", "danger": "#ff5f57", "info": "#5ca8ff"}.get(tone, "#f5a524")
        tile.set_center_widget(icon(icon_name, icon_color, 20))
        tile.set_hexpand(False)
        top.append(tile)
        top.append(spacer())
        top.append(icon("arrow-right", "#f5a524" if tone == "accent" else ui_faint(), 15))
        inner.append(top)
        inner.append(text(title, "title"))
        inner.append(text(subtitle, "caption dim", wrap=True))
        inner.append(spacer())
        inner.append(keycaps(binding))
        outer.append(inner)
        outer.set_hexpand(True)
        outer.set_size_request(-1, 172)
        clickable(outer, callback)
        return outer

    def _build_actions(self) -> Gtk.Widget:
        row = hbox(14)
        row.set_size_request(-1, 172)
        row.append(self._action_card(
            icon_name="camera", title="截图",
            subtitle="选区、窗口、整屏 · 标注后复制、保存或贴到屏幕上",
            binding=self.ctx.config.config.hotkeys.bindings.get("capture.area", ""),
            tone="accent", callback=lambda: self.ctx.call("capture_area"),
        ))
        row.append(self._action_card(
            icon_name="video", title="录制",
            subtitle="选区或整屏录制 · 麦克风、系统声与光标可开关",
            binding=self.ctx.config.config.hotkeys.bindings.get("record", ""),
            tone="danger", callback=lambda: self.ctx.call("start_record"),
        ))
        row.append(self._action_card(
            icon_name="pin", title="贴图",
            subtitle="把截图钉在屏幕最上层，可拖动、缩放、调透明度",
            binding=self.ctx.config.config.hotkeys.bindings.get("pin", ""),
            tone="info", callback=lambda: self.ctx.call("pin_clipboard"),
        ))
        return row

    # -- 最近保存 -------------------------------------------------------
    def _build_recent(self) -> Gtk.Widget:
        outer = card(padding=16, spacing=12)
        body = card_body(outer)
        self.recent_count_label = text("0", "recent-count-text")
        count_chip = hbox(6, "recent-count")
        count_chip.append(self.recent_count_label)
        header_row = hbox(8)
        header_row.append(text("最近保存", "section"))
        header_row.append(count_chip)
        header_row.append(spacer())
        open_link = hbox(3, "recent-more")
        open_link.set_cursor(Gdk.Cursor.new_from_name("pointer", None))
        open_link.append(text("打开文件夹", "caption"))
        open_link.append(icon("chevron-right", ui_muted(), 12))
        clickable(open_link, self._open_folder)
        header_row.append(open_link)
        body.append(header_row)
        self.recent_list = vbox(8)
        body.append(self.recent_list)
        body.append(spacer())
        return outer

    def _recent_row(self, item) -> Gtk.Widget:
        row = hbox(12, "list-row")
        row.set_margin_top(0)
        row.set_margin_bottom(0)
        thumb_path = self.ctx.recent.thumbnail_for(item)
        picture = Gtk.Picture()
        picture.set_content_fit(Gtk.ContentFit.COVER)
        picture.set_size_request(92, 54)
        picture.add_css_class("thumb")
        if thumb_path is not None:
            picture.set_filename(str(thumb_path))
        row.append(picture)

        info = vbox(4)
        info.set_hexpand(True)
        info.set_valign(Gtk.Align.CENTER)
        info.append(text(item.name, "recent-name", ellipsize=True, max_chars=30))
        info.append(text(item.subtitle(), "recent-meta", ellipsize=True, max_chars=40))
        row.append(info)

        actions = hbox(6)
        actions.set_valign(Gtk.Align.CENTER)
        for icon_name, tooltip, callback in (
            ("copy", "复制到剪贴板", lambda: self._copy_recent(item)),
            ("pin", "贴到屏幕上", lambda: self._pin_recent(item)),
            ("folder", "打开所在文件夹", lambda: self._reveal(item.path)),
        ):
            button = Gtk.Button()
            button.set_child(icon(icon_name, ui_muted(), 13))
            button.add_css_class("icon")
            button.add_css_class("recent-action")
            button.set_size_request(26, 26)
            button.set_tooltip_text(tooltip)
            button.connect("clicked", lambda _b, cb=callback: cb())
            actions.append(button)
        row.append(actions)
        return row

    def _copy_recent(self, item) -> None:
        try:
            from .. import imageio
            from ..clipboard import copy_image

            ok, message = copy_image(imageio.load_image(item.path))
            self.toast.show("已复制到剪贴板" if ok else f"复制失败：{message}")
        except Exception as exc:
            self.toast.show(f"复制失败：{exc}")

    def _pin_recent(self, item) -> None:
        try:
            from .. import imageio

            image = imageio.load_image(item.path)
            monitors = self.ctx.capture.list_monitors()
            if not monitors:
                self.toast.show("没有可用的屏幕")
                return
            if self.ctx.export.pin_image(image, monitor=monitors[0]):
                self.toast.show("已贴到屏幕上")
            else:
                self.toast.show("贴图失败，详情见日志")
        except Exception as exc:
            self.toast.show(f"贴图失败：{exc}")

    # -- 保存位置 -------------------------------------------------------
    def _display_path(self) -> str:
        path = self.ctx.config.config.save_dir(self.ctx.paths)
        home = str(Path.home())
        shown = str(path)
        if shown.startswith(home):
            shown = "~" + shown[len(home):]
        return shown

    def _build_save_location(self) -> Gtk.Widget:
        outer = card(padding=16, spacing=13)
        body = card_body(outer)
        header = hbox(8)
        header.append(text("保存位置", "section"))
        header.append(spacer())
        header.append(labeled_button("更改", None, self._choose_folder, "ghost"))
        body.append(header)

        field = hbox(8, "path-field")
        field.append(icon("folder", ui_faint(), 14))
        self.save_path_label = text(self._display_path(), "small mono", ellipsize=True, max_chars=32)
        field.append(self.save_path_label)
        body.append(field)

        format_row = hbox(10)
        format_row.append(text("格式", "small faint"))
        format_row.append(spacer())
        self.format_seg = segmented(
            (("png", "PNG"), ("jpg", "JPG"), ("webp", "WebP")),
            self.ctx.config.config.capture.format,
            self._change_format,
        )
        format_row.append(self.format_seg)
        body.append(format_row)

        body.append(switch_row(
            "自动保存副本", "复制到剪贴板的同时落盘",
            self.ctx.config.config.capture.after_save, self._toggle_autosave,
        ))
        return outer

    def _change_format(self, value: str) -> None:
        self.ctx.config.config.capture.format = value
        self.ctx.config.save()
        self.toast.show(f"图片格式已切换为 {value.upper()}")

    def _toggle_autosave(self, value: bool) -> None:
        self.ctx.config.config.capture.after_save = value
        self.ctx.config.save()

    def _choose_folder(self) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title("选择截图保存位置")
        dialog.set_initial_folder(Gio.File.new_for_path(str(self.ctx.config.config.save_dir(self.ctx.paths))))

        def done(source, result):
            try:
                folder = source.select_folder_finish(result)
            except GLib.Error:
                return
            if folder is None:
                return
            self.ctx.config.config.capture.save_dir = folder.get_path()
            self.ctx.config.save()
            self.refresh()
            self.toast.show("保存位置已更新")

        dialog.select_folder(self._root_window(), None, done)

    # -- 启动与常驻 -----------------------------------------------------
    def _build_startup(self) -> Gtk.Widget:
        outer = card(padding=16, spacing=13)
        body = card_body(outer)
        header = hbox(8)
        header.append(text("启动与常驻", "section"))
        header.append(spacer())
        header.append(icon("refresh", ui_faint(), 14))
        body.append(header)

        body.append(switch_row(
            "开机自启动", "登录桌面后自动在托盘待命",
            self.ctx.config.config.general.autostart, self._toggle_autostart,
        ))
        path_row = hbox(8, "hint-box")
        path_row.append(icon("check", "#3ed598", 12))
        self.autostart_label = text("", "mono faint", ellipsize=True, max_chars=46)
        path_row.append(self.autostart_label)
        body.append(path_row)

        body.append(switch_row(
            "启动后最小化", "不弹控制中心，直接可用快捷键",
            self.ctx.config.config.general.start_minimized, self._toggle_minimized,
        ))
        body.append(switch_row(
            "关闭窗口即退到托盘", "不结束进程，避免频繁重启",
            self.ctx.config.config.general.close_to_tray, self._toggle_close_to_tray,
        ))
        return outer

    def _toggle_autostart(self, value: bool) -> None:
        from .. import desktop

        try:
            desktop.set_autostart(self.ctx.paths, value)
            self.ctx.config.config.general.autostart = value
            self.ctx.config.save()
            self.refresh()
            self.toast.show("已开启开机自启动" if value else "已关闭开机自启动")
        except OSError as exc:
            self.toast.show(f"写入自启动失败：{exc}")

    def _toggle_minimized(self, value: bool) -> None:
        self.ctx.config.config.general.start_minimized = value
        self.ctx.config.save()

    def _toggle_close_to_tray(self, value: bool) -> None:
        self.ctx.config.config.general.close_to_tray = value
        self.ctx.config.save()

    # -- 刷新 -----------------------------------------------------------
    def refresh(self) -> None:
        from .. import desktop

        items = self.ctx.recent.scan(4)
        while self.recent_list.get_first_child() is not None:
            self.recent_list.remove(self.recent_list.get_first_child())
        if not items:
            empty = vbox(10)
            empty.set_valign(Gtk.Align.CENTER)
            empty.set_halign(Gtk.Align.CENTER)
            empty.set_margin_top(24)
            empty.set_margin_bottom(24)
            empty.append(icon("image", ui_line(), 30))
            empty.append(text("还没有截图，按 Ctrl + Alt + A 开始", "caption faint"))
            self.recent_list.append(empty)
        else:
            for item in items:
                self.recent_list.append(self._recent_row(item))
        self.recent_count_label.set_text(str(len(self.ctx.recent.scan(50))))

        self.save_path_label.set_text(self._display_path())
        autostart_on = desktop.autostart_enabled(self.ctx.paths)
        self.autostart_label.set_text(
            f"已写入 {str(self.ctx.paths.autostart_file).replace(str(Path.home()), '~')}"
            if autostart_on else "未写入自启动条目"
        )
        binding = self.ctx.config.config.hotkeys.bindings.get("capture.area", "")
        self.banner.set_visible(self._needs_setup())

    def _needs_setup(self) -> bool:
        if not self.ctx.config.config.permissions.app_registered:
            return True
        if not self.ctx.config.config.permissions.screenshot_ok:
            return True
        if not self.ctx.config.config.hotkeys.portal_session_ok:
            return True
        return False

    def _root_window(self):
        return self.widget.get_root()

    def _open_folder(self) -> None:
        self.ctx.call("open_path", str(self.ctx.config.config.save_dir(self.ctx.paths)))

    def _reveal(self, path) -> None:
        self.ctx.call("reveal_path", str(path))
