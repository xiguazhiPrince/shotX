"""少量系统风格对话框。"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk


def show_save_error(parent, message: str, on_change_folder, on_retry) -> None:
    dialog = Gtk.AlertDialog()
    dialog.set_message("保存失败")
    dialog.set_detail(message)
    dialog.set_buttons(["换个目录", "重试一次", "取消"])
    dialog.set_cancel_button(2)
    dialog.set_default_button(0)

    def done(source, result) -> None:
        try:
            choice = source.choose_finish(result)
        except GLib.Error:
            return
        if choice == 0:
            on_change_folder()
        elif choice == 1:
            on_retry()

    dialog.choose(parent, None, done)
