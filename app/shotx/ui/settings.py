"""设置页：通用 / 截图 / 标注 / 录制 / 快捷键。"""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk

from .. import shell_picker
from ..context import AppContext
from ..config import HOTKEY_ACTIONS, HOTKEY_LABELS, format_binding, from_portal_trigger
from ..naming import render_template
from .widgets import (
    PageHeader,
    Toast,
    card,
    card_body,
    chip,
    clickable,
    divider,
    hbox,
    icon,
    keycaps,
    labeled_button,
    scrolled,
    segmented,
    spacer,
    switch_row,
    text,
    vbox,
    ui_faint,
    ui_muted,
)

TABS = (
    ("general", "通用", "sliders"),
    ("capture", "截图", "crop"),
    ("annotate", "标注", "pencil"),
    ("record", "录制", "record"),
    ("hotkeys", "快捷键", "keyboard"),
)


class SettingsPage:
    def __init__(self, context: AppContext, toast: Toast, open_page) -> None:
        self.ctx = context
        self.toast = toast
        self.open_page = open_page
        self.widget = hbox(0)
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_hexpand(True)
        self.nav = vbox(2)
        self.nav.set_size_request(176, -1)
        self.nav.set_margin_top(24)
        self.nav.set_margin_bottom(24)
        self.nav.set_margin_start(20)
        self.nav.set_margin_end(10)
        self.buttons: dict[str, Gtk.Widget] = {}
        self._build_nav()
        self.widget.append(self.nav)
        self.widget.append(scrolled(self.stack))
        self._build_pages()
        self.show("general")
        self.refresh()

    # ------------------------------------------------------------------
    def _build_nav(self) -> None:
        brand = vbox(2)
        brand.set_margin_bottom(14)
        brand.set_margin_start(8)
        brand.append(text("设置", "title"))
        brand.append(text("配置立即生效", "caption faint"))
        self.nav.append(brand)
        for key, label, icon_name in TABS:
            row = hbox(10, "nav")
            row.set_hexpand(True)
            row.append(icon(icon_name, ui_muted(), 15))
            row.append(text(label, "small"))
            clickable(row, lambda k=key: self.show(k))
            self.buttons[key] = row
            self.nav.append(row)
        gap = Gtk.Box()
        gap.set_vexpand(True)
        self.nav.append(gap)
        back = labeled_button("返回控制中心", "chevron-right", lambda: self.open_page("home"), "ghost")
        back.set_halign(Gtk.Align.START)
        self.nav.append(back)

    def _build_pages(self) -> None:
        self.stack.add_named(self._wrap(self._general_tab(), "通用设置",
                                        "所有修改立即生效，不需要重启服务"), "general")
        self.stack.add_named(self._wrap(self._capture_tab(), "截图",
                                        "默认动作、保存位置与上传前的整理"), "capture")
        self.stack.add_named(self._wrap(self._annotate_tab(), "标注",
                                        "默认颜色、线宽和透明度"), "annotate")
        self.stack.add_named(self._wrap(self._record_tab(), "录制",
                                        "分辨率、帧率、音频与倒计时"), "record")
        self.stack.add_named(self._wrap(self._hotkeys_tab(), "快捷键",
                                        "全局快捷键由桌面环境托管，冲突会在这里提示"), "hotkeys")

    def _wrap(self, content: Gtk.Widget, title: str, subtitle: str) -> Gtk.Widget:
        page = scrolled(vbox(18))
        page.set_margin_top(24)
        page.set_margin_bottom(24)
        page.set_margin_start(28)
        page.set_margin_end(28)
        right = hbox(8)
        right.append(labeled_button("恢复默认值", None, self._restore_defaults, "ghost"))
        right.append(labeled_button("完成", None, lambda: self.open_page("home"), "accent"))
        page.append(PageHeader(title, subtitle, right).widget)
        page.append(content)
        page.append(spacer())
        return page

    def show(self, key: str) -> None:
        self.stack.set_visible_child_name(key)
        for tab, button in self.buttons.items():
            if tab == key:
                button.add_css_class("active")
            else:
                button.remove_css_class("active")

    # -- 通用 -----------------------------------------------------------
    def _general_tab(self) -> Gtk.Widget:
        column = vbox(18)

        appearance = card(padding=16, spacing=10)
        body = card_body(appearance)
        row = hbox(10)
        row.append(text("主题", "section"))
        row.append(spacer())
        row.append(segmented(
            (("system", "跟随系统"), ("dark", "暗黑"), ("light", "明亮")),
            self.ctx.config.config.ui.theme,
            self._set_theme,
        ))
        body.append(row)
        body.append(text("跟随系统时读取 GNOME 的深色/浅色偏好；截图覆盖层始终为深色。",
                         "caption faint", wrap=True))
        column.append(appearance)

        save = card(padding=16, spacing=12)
        body = card_body(save)
        body.append(self._save_location_block())
        body.append(divider())
        body.append(self._filename_block())
        body.append(divider())
        format_row = hbox(10)
        format_row.append(text("图片格式", "small faint"))
        format_row.append(spacer())
        self.format_seg = segmented(
            (("png", "PNG"), ("jpg", "JPG"), ("webp", "WebP")),
            self.ctx.config.config.capture.format,
            self._set_format,
        )
        format_row.append(self.format_seg)
        format_row.append(text("无损 · 支持透明", "caption faint"))
        body.append(format_row)
        column.append(save)

        after = card(padding=16, spacing=12)
        body = card_body(after)
        header = hbox(8)
        header.append(text("截图完成后", "section"))
        header.append(spacer())
        header.append(text("可多选", "caption faint"))
        body.append(header)
        self.after_checks = {}
        for key, label, subtitle in (
            ("after_copy", "复制到剪贴板", "可直接 Ctrl + V 粘贴"),
            ("after_save", "自动保存到上面的目录", "复制与落盘同时进行"),
            ("after_pin", "保存后自动在屏幕右上角贴图", "适合对照/演示时使用"),
            ("notify", "保存成功时弹出轻提示", "可点击打开所在目录"),
        ):
            check = Gtk.CheckButton(label=label)
            check.set_active(bool(getattr(self.ctx.config.config.capture, key)))
            check.add_css_class("setting-check")
            check.connect("toggled", lambda widget, k=key: self._set_capture_flag(k, widget.get_active()))
            row = hbox(10)
            row.append(check)
            row.append(spacer())
            row.append(text(subtitle, "caption faint"))
            body.append(row)
        column.append(after)

        tray = card(padding=16, spacing=12)
        body = card_body(tray)
        body.append(switch_row(
            "托盘图标常显", "关闭窗口后程序仍常驻托盘，快捷键随时可用",
            self.ctx.config.config.general.tray_persist, self._set_tray_persist,
        ))
        body.append(switch_row(
            "关闭窗口即退到托盘", "不结束进程，避免频繁重启",
            self.ctx.config.config.general.close_to_tray, self._set_close_to_tray,
        ))
        body.append(self._tray_status_row())
        column.append(tray)

        paths = card(padding=16, spacing=12)
        body = card_body(paths)
        header = hbox(8)
        header.append(text("配置文件与日志", "section"))
        header.append(spacer())
        header.append(labeled_button("打开配置", None, self._open_config, "ghost"))
        header.append(labeled_button("查看日志", None, self._open_log, "ghost"))
        body.append(header)
        body.append(text(f"{self._pretty(self.ctx.paths.config_file)} · {self._pretty(self.ctx.paths.log_file)}",
                         "mono faint", wrap=True))
        column.append(paths)

        column.append(self._startup_card())
        return column

    def _save_location_block(self) -> Gtk.Widget:
        column = vbox(8)
        header = hbox(8)
        header.append(text("保存位置", "small faint"))
        header.append(spacer())
        header.append(labeled_button("浏览…", "folder", self._choose_folder, "ghost"))
        column.append(header)
        field = hbox(8, "path-field")
        field.append(icon("folder", ui_faint(), 14))
        self.save_path_label = text(self._pretty(self.ctx.config.config.save_dir(self.ctx.paths)),
                                    "small mono", ellipsize=True, max_chars=46)
        field.append(self.save_path_label)
        column.append(field)
        column.append(text("截图与录制都会落在这里，目录不存在会自动创建", "caption faint"))
        return column

    def _filename_block(self) -> Gtk.Widget:
        column = vbox(8)
        column.append(text("文件名", "small faint"))
        entry = Gtk.Entry()
        entry.set_text(self.ctx.config.config.capture.filename_template)
        entry.connect("changed", self._set_template)
        column.append(entry)
        self.template_hint = text("", "caption faint")
        column.append(self.template_hint)
        self._update_template_hint(entry.get_text())
        column.append(text("可用变量：{date} {time} {seq} {app}", "mono faint"))
        return column

    def _update_template_hint(self, template: str) -> None:
        example = render_template(template).replace(" ", "_")
        self.template_hint.set_text(f"例：{example}.png")

    def _set_template(self, entry: Gtk.Entry) -> None:
        template = entry.get_text().strip() or "ShotX_{date}_{time}"
        self.ctx.config.config.capture.filename_template = template
        self.ctx.config.save()
        self._update_template_hint(template)

    # -- 截图 -----------------------------------------------------------
    def _capture_tab(self) -> Gtk.Widget:
        column = vbox(18)
        delay = card(padding=16, spacing=12)
        body = card_body(delay)
        row = hbox(10)
        row.append(text("默认延时", "small"))
        row.append(text("按下快捷键后等待多久再冻结画面", "caption faint"))
        row.append(spacer())
        self.delay_seg = segmented(
            (("0", "0 秒"), ("3", "3 秒"), ("5", "5 秒"), ("10", "10 秒")),
            str(self.ctx.config.config.capture.delay_seconds),
            self._set_delay,
        )
        row.append(self.delay_seg)
        body.append(row)
        body.append(divider())
        body.append(text("Wayland 下无法读取其他窗口的位置，窗口截图会打开系统的窗口选择器；"
                         "屏幕截图可以一次抓取所有屏幕，再在覆盖层里切换。", "caption faint", wrap=True))
        column.append(delay)

        picker = card(padding=16, spacing=12)
        body = card_body(picker)
        row = hbox(10)
        info = vbox(3)
        info.set_hexpand(True)
        info.append(text("窗口悬停识别", "small strong"))
        info.append(text("鼠标停在窗口上直接选中整窗；需要 GNOME Shell 扩展",
                         "caption faint", wrap=True))
        row.append(info)
        row.append(spacer())
        self.picker_status = text(self._picker_status_text(), "caption faint")
        row.append(self.picker_status)
        row.append(labeled_button("启用 / 检查", "focus", self._enable_picker, "ghost"))
        body.append(row)
        body.append(text("只在 GNOME 下生效。第一次启用后如果没反应，注销重登一次即可。",
                         "caption faint", wrap=True))
        column.append(picker)

        last = card(padding=16, spacing=12)
        body = card_body(last)
        header = hbox(8)
        header.append(text("上次区域", "section"))
        header.append(spacer())
        header.append(labeled_button("清除", "trash", self._clear_last_region, "ghost"))
        body.append(header)
        self.last_region_label = text(self._last_region_text(), "small mono", wrap=True)
        body.append(self.last_region_label)
        body.append(text("「重复上次区域」会直接跳到标注编辑器，省掉重新框选", "caption faint"))
        column.append(last)
        return column

    def _last_region_text(self) -> str:
        data = self.ctx.config.config.capture.last_region
        if not data:
            return "还没有记录"
        return f"屏幕 {int(data.get('monitor', 0)) + 1} · {data.get('x')}, {data.get('y')} · {data.get('width')} × {data.get('height')}"

    def _clear_last_region(self) -> None:
        self.ctx.config.config.capture.last_region = None
        self.ctx.config.save()
        self.last_region_label.set_text("还没有记录")
        self.toast.show("已清除上次区域")

    def _set_delay(self, value: str) -> None:
        self.ctx.config.config.capture.delay_seconds = int(value)
        self.ctx.config.save()

    def _picker_status_text(self) -> str:
        callback = self.ctx.window_picker_status
        if callback is None:
            return "状态未知"
        try:
            return shell_picker.status_text(callback())
        except Exception:
            return "状态未知"

    def _enable_picker(self) -> None:
        callback = self.ctx.enable_window_picker
        if callback is None:
            return
        message = shell_picker.status_text(callback())
        self.picker_status.set_text(message)
        self.toast.show(message)

    # -- 标注 -----------------------------------------------------------
    def _annotate_tab(self) -> Gtk.Widget:
        column = vbox(18)
        colors_card = card(padding=16, spacing=12)
        body = card_body(colors_card)
        body.append(text("默认颜色", "section"))
        row = hbox(8)
        self.color_buttons = []
        for color in ("#ff5f57", "#f5a524", "#ffd166", "#3ed598", "#5ca8ff", "#f2f5fa"):
            row.append(self._color_swatch(color))
        picker = Gtk.ColorDialogButton.new(Gtk.ColorDialog.new())
        current_rgba = Gdk.RGBA()
        current_rgba.parse(self.ctx.config.config.annotate.color)
        picker.set_rgba(current_rgba)
        picker.set_tooltip_text("自定义颜色")
        picker.connect("notify::rgba", self._pick_color)
        row.append(picker)
        body.append(row)
        body.append(divider())

        width_row = hbox(10)
        width_row.append(text("默认线宽", "small"))
        width_row.append(spacer())
        self.width_seg = segmented(
            (("2", "细 2px"), ("4", "中 4px"), ("6", "粗 6px")),
            str(self.ctx.config.config.annotate.width),
            self._set_width,
        )
        width_row.append(self.width_seg)
        body.append(width_row)

        opacity_row = hbox(10)
        opacity_row.append(text("高亮透明度", "small"))
        self.opacity_label = text(f"{int(self.ctx.config.config.annotate.opacity * 100)}%", "caption faint")
        opacity_row.append(spacer())
        opacity_row.append(self.opacity_label)
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 10, 80, 5)
        scale.set_value(self.ctx.config.config.annotate.opacity * 100)
        scale.set_draw_value(False)
        scale.set_size_request(180, -1)
        scale.connect("value-changed", self._set_opacity)
        opacity_row.append(scale)
        body.append(opacity_row)
        column.append(colors_card)
        return column

    def _color_swatch(self, color: str) -> Gtk.Widget:
        from .widgets import color_box

        wrapper = Gtk.Box()
        wrapper.set_size_request(30, 30)
        wrapper.set_valign(Gtk.Align.CENTER)
        wrapper.set_tooltip_text(color)
        wrapper.set_cursor(Gdk.Cursor.new_from_name("pointer", None))
        swatch = color_box(color, 24, 24, 12)
        wrapper.append(swatch)
        wrapper._color = color  # type: ignore[attr-defined]
        wrapper._swatch = swatch  # type: ignore[attr-defined]
        self._style_selected(wrapper, color == self.ctx.config.config.annotate.color)
        gesture = Gtk.GestureClick.new()
        gesture.connect("released", lambda *_a: self._set_color(color))
        wrapper.add_controller(gesture)
        self.color_buttons.append(wrapper)
        return wrapper

    def _style_selected(self, wrapper: Gtk.Widget, selected: bool) -> None:
        swatch = getattr(wrapper, "_swatch", None)
        if swatch is None:
            return
        if selected:
            swatch.add_css_class("color-selected")
        else:
            swatch.remove_css_class("color-selected")

    def _set_color(self, color: str) -> None:
        self.ctx.config.config.annotate.color = color
        self.ctx.config.save()
        for wrapper in self.color_buttons:
            self._style_selected(wrapper, getattr(wrapper, "_color", None) == color)

    def _pick_color(self, button, _pspec) -> None:
        rgba = button.get_rgba()
        color = "#{:02x}{:02x}{:02x}".format(
            int(rgba.red * 255), int(rgba.green * 255), int(rgba.blue * 255))
        self._set_color(color)

    def _set_width(self, value: str) -> None:
        self.ctx.config.config.annotate.width = int(value)
        self.ctx.config.save()

    def _set_opacity(self, scale) -> None:
        value = int(scale.get_value())
        self.ctx.config.config.annotate.opacity = value / 100
        self.ctx.config.save()
        self.opacity_label.set_text(f"{value}%")

    # -- 录制 -----------------------------------------------------------
    def _record_tab(self) -> Gtk.Widget:
        column = vbox(18)
        video = card(padding=16, spacing=12)
        body = card_body(video)
        body.append(text("画面", "section"))

        resolution_row = hbox(10)
        resolution_row.append(text("分辨率", "small"))
        resolution_row.append(spacer())
        self.resolution_seg = segmented(
            (("native", "原生"), ("1080p", "1080p"), ("720p", "720p")),
            self.ctx.config.config.record.resolution,
            self._set_resolution,
        )
        resolution_row.append(self.resolution_seg)
        body.append(resolution_row)

        fps_row = hbox(10)
        fps_row.append(text("帧率", "small"))
        fps_row.append(spacer())
        self.fps_seg = segmented(
            (("30", "30 fps"), ("60", "60 fps")),
            str(self.ctx.config.config.record.fps),
            self._set_fps,
        )
        fps_row.append(self.fps_seg)
        body.append(fps_row)

        bitrate_row = hbox(10)
        bitrate_row.append(text("码率", "small"))
        bitrate_row.append(spacer())
        spin = Gtk.SpinButton.new_with_range(1000, 30000, 500)
        spin.set_value(self.ctx.config.config.record.bitrate_kbps)
        spin.connect("value-changed", lambda s: self._set_bitrate(int(s.get_value())))
        bitrate_row.append(spin)
        bitrate_row.append(text("kbps", "caption faint"))
        body.append(bitrate_row)
        column.append(video)

        audio = card(padding=16, spacing=12)
        body = card_body(audio)
        body.append(text("声音与光标", "section"))
        body.append(switch_row("录制麦克风", "使用系统默认输入设备", self.ctx.config.config.record.mic, self._set_mic))
        body.append(switch_row("录制系统声", "取决于桌面是否允许采集扬声器监听",
                               self.ctx.config.config.record.system_audio, self._set_system_audio))
        body.append(switch_row("录制鼠标指针", "光标会合成进画面", self.ctx.config.config.record.cursor, self._set_cursor))
        column.append(audio)

        countdown = card(padding=16, spacing=12)
        body = card_body(countdown)
        row = hbox(10)
        row.append(text("倒计时", "small"))
        row.append(text("开始前留出整理窗口的时间", "caption faint"))
        row.append(spacer())
        self.countdown_seg = segmented(
            (("0", "无"), ("3", "3 秒"), ("5", "5 秒"), ("10", "10 秒")),
            str(self.ctx.config.config.record.countdown),
            self._set_countdown,
        )
        row.append(self.countdown_seg)
        body.append(row)
        column.append(countdown)
        return column

    def _set_resolution(self, value: str) -> None:
        self.ctx.config.config.record.resolution = value
        self.ctx.config.save()

    def _set_fps(self, value: str) -> None:
        self.ctx.config.config.record.fps = int(value)
        self.ctx.config.save()

    def _set_bitrate(self, value: int) -> None:
        self.ctx.config.config.record.bitrate_kbps = value
        self.ctx.config.save()

    def _set_mic(self, value: bool) -> None:
        self.ctx.config.config.record.mic = value
        self.ctx.config.save()

    def _set_system_audio(self, value: bool) -> None:
        self.ctx.config.config.record.system_audio = value
        self.ctx.config.save()

    def _set_cursor(self, value: bool) -> None:
        self.ctx.config.config.record.cursor = value
        self.ctx.config.save()

    def _set_countdown(self, value: str) -> None:
        self.ctx.config.config.record.countdown = int(value)
        self.ctx.config.save()

    # -- 快捷键 ---------------------------------------------------------
    def _hotkeys_tab(self) -> Gtk.Widget:
        column = vbox(18)
        outer = card(padding=16, spacing=12)
        body = card_body(outer)
        header = hbox(8)
        header.append(text("全局快捷键", "section"))
        header.append(spacer())
        self.hotkey_status = hbox(6, "chip")
        self.hotkey_status_label = text("未绑定", "caption")
        self.hotkey_status.append(self.hotkey_status_label)
        header.append(self.hotkey_status)
        header.append(labeled_button("修改", "keyboard", self._configure_shortcuts, "ghost"))
        body.append(header)
        self.hotkey_rows = vbox(2)
        body.append(self.hotkey_rows)
        body.append(divider())
        body.append(text(
            "快捷键由 xdg-desktop-portal 的 GlobalShortcuts 托管，绑定对话框由桌面弹出，"
            "不会偷偷修改你的系统设置。", "caption faint", wrap=True,
        ))
        self.hotkey_note = text("", "caption faint", wrap=True)
        body.append(self.hotkey_note)
        column.append(outer)

        fallback = card(padding=16, spacing=10)
        body = card_body(fallback)
        body.append(text("如果桌面不支持快捷键 portal", "small strong"))
        body.append(text(
            "可以写入 GNOME 的自定义快捷键。它会出现在「设置 › 键盘 › 自定义快捷键」里，"
            "可以随时删除。", "caption faint", wrap=True))
        row = hbox(8)
        row.append(labeled_button("写入系统快捷键", "keyboard", self._write_gnome_shortcuts, "ghost"))
        row.append(labeled_button("打开键盘设置", "external", self._open_keyboard_settings, "ghost"))
        body.append(row)
        column.append(fallback)
        return column

    def _refresh_hotkeys(self) -> None:
        while self.hotkey_rows.get_first_child() is not None:
            self.hotkey_rows.remove(self.hotkey_rows.get_first_child())
        live = {}
        if self.ctx.shortcuts is not None:
            for item in getattr(self.ctx.shortcuts, "bound", []):
                live[item.action] = item.trigger
        for action in HOTKEY_ACTIONS:
            row = hbox(10)
            row.set_margin_top(6)
            row.set_margin_bottom(6)
            row.append(text(HOTKEY_LABELS.get(action, action), "small"))
            row.append(spacer())
            raw = live.get(action)
            trigger = ((from_portal_trigger(raw) if raw else "")
                       or self.ctx.config.config.hotkeys.bindings.get(action, ""))
            row.append(keycaps(trigger))
            self.hotkey_rows.append(row)
        ok = self.ctx.config.config.hotkeys.portal_session_ok and bool(live)
        self.hotkey_status_label.set_text("已绑定" if ok else "未绑定")
        last_error = self.ctx.config.config.hotkeys.last_error
        if ok:
            note = "快捷键在本次登录内有效；注销或重启后会重新绑定。"
        elif last_error:
            note = f"还没有拿到系统绑定：{last_error}。点「修改」重新申请。"
        else:
            note = "还没有拿到系统绑定。点「修改」打开桌面快捷键设置并确认。"
        self.hotkey_note.set_text(note)

    def _configure_shortcuts(self) -> None:
        self.ctx.call("configure_shortcuts")

    def _write_gnome_shortcuts(self) -> None:
        self.ctx.call("write_gnome_shortcuts")

    def _open_keyboard_settings(self) -> None:
        try:
            GLib.spawn_command_line_async("gnome-control-center keyboard")
        except GLib.Error as exc:
            self.toast.show(f"打不开键盘设置：{exc.message}")

    # -- 共用 -----------------------------------------------------------
    def _startup_card(self) -> Gtk.Widget:
        outer = card(padding=16, spacing=12)
        body = card_body(outer)
        body.append(text("启动", "section"))
        body.append(switch_row(
            "开机自启动", "登录后自动在托盘待命",
            self.ctx.config.config.general.autostart, self._set_autostart,
        ))
        self.autostart_target = text("", "mono faint", ellipsize=True, max_chars=50)
        body.append(self.autostart_target)
        body.append(switch_row(
            "启动后最小化", "不弹控制中心，直接可用快捷键",
            self.ctx.config.config.general.start_minimized, self._set_minimized,
        ))
        return outer

    def _set_autostart(self, value: bool) -> None:
        from .. import desktop

        try:
            desktop.set_autostart(self.ctx.paths, value)
            self.ctx.config.config.general.autostart = value
            self.ctx.config.save()
            self._refresh_autostart_text()
            self.toast.show("已开启开机自启动" if value else "已关闭开机自启动")
        except OSError as exc:
            self.toast.show(f"写入自启动失败：{exc}")

    def _set_minimized(self, value: bool) -> None:
        self.ctx.config.config.general.start_minimized = value
        self.ctx.config.save()

    def _refresh_autostart_text(self) -> None:
        self.autostart_target.set_text(self._pretty(self.ctx.paths.autostart_file) + "（存在即生效）")

    def _set_theme(self, value: str) -> None:
        self.ctx.config.config.ui.theme = value
        self.ctx.config.save()
        self.ctx.call("apply_theme")
        self.toast.show({"system": "主题：跟随系统", "dark": "主题：暗黑", "light": "主题：明亮"}.get(value, value))

    def _set_format(self, value: str) -> None:
        self.ctx.config.config.capture.format = value
        self.ctx.config.save()

    def _set_capture_flag(self, key: str, value: bool) -> None:
        setattr(self.ctx.config.config.capture, key, value)
        self.ctx.config.save()

    def _set_tray_persist(self, value: bool) -> None:
        self.ctx.config.config.general.tray_persist = value
        self.ctx.config.save()

    def _set_close_to_tray(self, value: bool) -> None:
        self.ctx.config.config.general.close_to_tray = value
        self.ctx.config.save()

    def _tray_status_row(self) -> Gtk.Widget:
        row = hbox(8, "card-soft")
        row.set_margin_top(4)
        dot = Gtk.Box()
        dot.add_css_class("status-dot")
        dot.set_size_request(6, 6)
        dot.set_valign(Gtk.Align.CENTER)
        if self.ctx.tray_available:
            dot.add_css_class("mint")
        else:
            dot.add_css_class("danger")
        row.append(dot)
        row.append(text(
            "托盘已就绪" if self.ctx.tray_available else "当前桌面没有托盘宿主（需要启用 AppIndicators 扩展）",
            "caption faint", wrap=True))
        if not self.ctx.tray_available:
            row.append(spacer())
            row.append(labeled_button("启用扩展", "external", self._enable_tray, "ghost"))
        return row

    def _enable_tray(self) -> None:
        self.ctx.call("enable_tray")

    def _choose_folder(self) -> None:
        from gi.repository import Gio

        dialog = Gtk.FileDialog()
        dialog.set_title("选择保存位置")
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
            self.save_path_label.set_text(self._pretty(folder.get_path()))
            self.toast.show("保存位置已更新")

        dialog.select_folder(self.widget.get_root(), None, done)

    def _open_config(self) -> None:
        self.ctx.call("open_path", str(self.ctx.paths.config_file))

    def _open_log(self) -> None:
        self.ctx.call("open_path", str(self.ctx.paths.log_file))

    def _pretty(self, path) -> str:
        shown = str(path)
        home = str(Path.home())
        return "~" + shown[len(home):] if shown.startswith(home) else shown

    def _restore_defaults(self) -> None:
        from ..config import config_from_dict

        defaults = config_from_dict({})
        current = self.ctx.config.config
        current.capture.filename_template = defaults.capture.filename_template
        current.capture.format = defaults.capture.format
        current.capture.after_copy = defaults.capture.after_copy
        current.capture.after_save = defaults.capture.after_save
        current.capture.after_pin = defaults.capture.after_pin
        current.capture.notify = defaults.capture.notify
        current.annotate.color = defaults.annotate.color
        current.annotate.width = defaults.annotate.width
        current.annotate.opacity = defaults.annotate.opacity
        current.record.resolution = defaults.record.resolution
        current.record.fps = defaults.record.fps
        current.record.bitrate_kbps = defaults.record.bitrate_kbps
        self.ctx.config.save()
        self.toast.show("已恢复默认设置，重新打开设置页可看到变化")

    def refresh(self) -> None:
        self._refresh_hotkeys()
        self._refresh_autostart_text()
        if getattr(self, "picker_status", None) is not None:
            self.picker_status.set_text(self._picker_status_text())
