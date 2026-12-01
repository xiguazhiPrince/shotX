"""最近保存页面：比首页多、支持打开/复制/贴图。"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, Gtk

from ..context import AppContext
from .widgets import (
    PageHeader,
    Toast,
    card,
    card_body,
    chip,
    hbox,
    icon,
    labeled_button,
    scrolled,
    spacer,
    text,
    vbox,
    ui_line,
    ui_muted,
)


class RecentPage:
    def __init__(self, context: AppContext, toast: Toast) -> None:
        self.ctx = context
        self.toast = toast
        self.widget = scrolled(vbox(18))
        self.widget.set_margin_top(24)
        self.widget.set_margin_bottom(24)
        self.widget.set_margin_start(28)
        self.widget.set_margin_end(28)
        self._build()
        self.refresh()

    def _build(self) -> None:
        right = hbox(8)
        self.count_chip_label = text("0", "caption")
        count_chip = hbox(6, "chip")
        count_chip.append(self.count_chip_label)
        right.append(count_chip)
        right.append(labeled_button("打开文件夹", "folder", self._open_folder, "ghost"))
        self.widget.append(PageHeader(
            "最近保存", "按修改时间排序，最多展示 50 项", right,
        ).widget)
        self.list_card = card(padding=10, spacing=0)
        self.list_body = card_body(self.list_card)
        self.widget.append(self.list_card)
        self.widget.append(spacer())

    def _row(self, item) -> Gtk.Widget:
        row = hbox(14, "list-row")
        row.set_margin_top(8)
        row.set_margin_bottom(8)
        row.set_margin_start(8)
        row.set_margin_end(8)

        thumb_path = self.ctx.recent.thumbnail_for(item)
        picture = Gtk.Picture()
        picture.set_content_fit(Gtk.ContentFit.COVER)
        picture.set_size_request(180, 108)
        picture.add_css_class("thumb")
        if thumb_path is not None:
            picture.set_filename(str(thumb_path))
        row.append(picture)

        info = vbox(5)
        info.set_hexpand(True)
        info.set_valign(Gtk.Align.CENTER)
        info.append(text(item.name, "recent-name", ellipsize=True, max_chars=52))
        info.append(text(item.subtitle(), "recent-meta"))
        info.append(text(str(item.path.parent), "mono faint", ellipsize=True, max_chars=60))
        row.append(info)

        actions = hbox(4)
        actions.set_valign(Gtk.Align.CENTER)
        if getattr(item, "kind", "image") == "video":
            # 录屏没有"复制到剪贴板""贴到屏幕上"这两件事，别放出来让人点了没反应
            action_specs = (
                ("external", "打开文件", lambda: self._open_file(item)),
                ("folder", "打开所在文件夹", lambda: self._reveal(item.path)),
            )
        else:
            action_specs = (
                ("external", "打开文件", lambda: self._open_file(item)),
                ("copy", "复制到剪贴板", lambda: self._copy(item)),
                ("pin", "贴到屏幕上", lambda: self._pin(item)),
                ("folder", "打开所在文件夹", lambda: self._reveal(item.path)),
            )
        for icon_name, tooltip, callback in action_specs:
            button = Gtk.Button()
            button.set_child(icon(icon_name, ui_muted(), 15))
            button.add_css_class("icon")
            button.add_css_class("recent-action")
            button.set_tooltip_text(tooltip)
            button.connect("clicked", lambda _b, cb=callback: cb())
            actions.append(button)
        row.append(actions)
        return row

    def refresh(self) -> None:
        while self.list_body.get_first_child() is not None:
            self.list_body.remove(self.list_body.get_first_child())
        items = self.ctx.recent.scan(50)
        self.count_chip_label.set_text(str(len(items)))
        if not items:
            empty = vbox(10)
            empty.set_halign(Gtk.Align.CENTER)
            empty.set_valign(Gtk.Align.CENTER)
            empty.set_margin_top(56)
            empty.set_margin_bottom(56)
            empty.append(icon("image", ui_line(), 34))
            empty.append(text("这个目录里还没有截图或录屏", "small faint"))
            empty.append(labeled_button("打开文件夹", "folder", self._open_folder, "ghost"))
            self.list_body.append(empty)
            return
        for item in items:
            self.list_body.append(self._row(item))

    def _open_folder(self) -> None:
        self.ctx.call("open_path", str(self.ctx.config.config.save_dir(self.ctx.paths)))

    def _reveal(self, path) -> None:
        self.ctx.call("reveal_path", str(path))

    def _open_file(self, item) -> None:
        self.ctx.call("open_path", str(item.path))

    def _copy(self, item) -> None:
        from .. import imageio
        from ..clipboard import copy_image

        if getattr(item, "kind", "image") == "video":
            self.toast.show("录屏不能复制到剪贴板")
            return

        ok, message = copy_image(imageio.load_image(item.path))
        self.toast.show("已复制到剪贴板" if ok else f"复制失败：{message}")

    def _pin(self, item) -> None:
        from .. import imageio

        if getattr(item, "kind", "image") == "video":
            self.toast.show("录屏不能贴到屏幕上")
            return
        image = imageio.load_image(item.path)
        monitors = self.ctx.capture.list_monitors()
        if not monitors:
            self.toast.show("没有可用的屏幕")
            return
        if self.ctx.export.pin_image(image, monitor=monitors[0]):
            self.toast.show("已贴到屏幕上")
        else:
            self.toast.show("贴图失败，详情见日志")
