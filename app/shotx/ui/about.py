"""关于与诊断。"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from .. import APP_NAME, APP_VERSION
from ..context import AppContext
from . import icons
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
    ui_faint,
    ui_muted,
)


class AboutPage:
    def __init__(self, context: AppContext, toast: Toast) -> None:
        self.ctx = context
        self.toast = toast
        self.widget = scrolled(vbox(18))
        self.widget.set_margin_top(24)
        self.widget.set_margin_bottom(24)
        self.widget.set_margin_start(28)
        self.widget.set_margin_end(28)
        self._build()

    def _build(self) -> None:
        self.widget.append(PageHeader("关于与更新", "版本、系统能力与文件位置").widget)

        hero = card(padding=20, spacing=14)
        body = card_body(hero)
        row = hbox(14)
        logo = Gtk.CenterBox()
        logo.set_size_request(52, 52)
        logo.add_css_class("icon-tile")
        logo.add_css_class("accent")
        logo.set_valign(Gtk.Align.CENTER)
        logo.set_center_widget(icon("camera", "#1a1204", 26))
        row.append(logo)
        info = vbox(4)
        info.append(text(APP_NAME, "title"))
        info.append(text(f"版本 {APP_VERSION} · Linux / Wayland 优先", "caption faint"))
        row.append(info)
        row.append(spacer())
        row.append(chip("本地 · 离线", None, ""))
        body.append(row)
        body.append(text(
            "一个跑在本机的截图与录制工具：截图、标注、贴图置顶、录屏、全局快捷键。"
            "所有图像处理都在本地完成，不联网。",
            "caption faint", wrap=True,
        ))
        self.widget.append(hero)

        capabilities = card(padding=16, spacing=10)
        body = card_body(capabilities)
        body.append(text("本机能力", "section"))
        self.capability_rows = vbox(2)
        body.append(self.capability_rows)
        self.widget.append(capabilities)

        paths = card(padding=16, spacing=10)
        body = card_body(paths)
        body.append(text("文件位置", "section"))
        for label, path in (
            ("配置文件", self.ctx.paths.config_file),
            ("日志", self.ctx.paths.log_file),
            ("缓存", self.ctx.paths.cache_dir),
            ("保存目录", self.ctx.config.config.save_dir(self.ctx.paths)),
        ):
            row = hbox(10)
            row.append(text(label, "caption faint"))
            row.append(spacer())
            row.append(text(str(path), "mono faint", ellipsize=True, max_chars=56))
            body.append(row)
        buttons = hbox(8)
        buttons.append(labeled_button("打开配置", "folder", lambda: self.ctx.call("open_path", str(self.ctx.paths.config_file)), "ghost"))
        buttons.append(labeled_button("查看日志", "external", lambda: self.ctx.call("open_path", str(self.ctx.paths.log_file)), "ghost"))
        buttons.append(labeled_button("打开缓存目录", None, lambda: self.ctx.call("open_path", str(self.ctx.paths.cache_dir)), "ghost"))
        body.append(buttons)
        self.widget.append(paths)

        tips = card(padding=16, spacing=8)
        body = card_body(tips)
        body.append(text("Wayland 说明", "section"))
        for line in (
            "截图必须经过 xdg-desktop-portal 授权；第一次会弹出系统确认。",
            "窗口悬停识别由随应用安装的 GNOME Shell 扩展提供；扩展未启用时，窗口截图仍走系统选择器。",
            "贴图置顶通过 XWayland 的 EWMH 置顶实现；如果桌面拒绝，窗口会显示「置顶受限」。",
            "录制用 PipeWire 取流，H.264 编码，输出 MP4。",
        ):
            row = hbox(8)
            row.append(icon("info", ui_faint(), 12))
            row.append(text(line, "caption faint", wrap=True))
            body.append(row)
        self.widget.append(tips)
        self.widget.append(spacer())
        self.refresh()

    def _capability(self, label: str, value: str, ok: bool | None = None) -> Gtk.Widget:
        row = hbox(10)
        row.set_margin_top(5)
        row.set_margin_bottom(5)
        row.append(text(label, "small"))
        row.append(spacer())
        color = "#3ed598" if ok else ("#ff5f57" if ok is False else ui_muted())
        if ok is not None:
            from .widgets import dot

            row.append(dot(color, 6))
        row.append(text(value, "caption faint", ellipsize=True, max_chars=54))
        return row

    def refresh(self) -> None:
        while self.capability_rows.get_first_child() is not None:
            self.capability_rows.remove(self.capability_rows.get_first_child())
        session = self.ctx.session_type
        shortcuts = self.ctx.config.config.hotkeys
        monitors = self.ctx.capture.list_monitors()
        rows = [
            ("会话", f"{session} · GNOME {self._gnome_version()}", session == "wayland"),
            ("portal 注册", "已注册" if self.ctx.config.config.permissions.app_registered else "未注册",
             self.ctx.config.config.permissions.app_registered),
            ("屏幕访问", "已授权" if self.ctx.config.config.permissions.screenshot_ok else "未授权",
             self.ctx.config.config.permissions.screenshot_ok),
            ("屏幕", f"{len(monitors)} 台 · " + "、".join(
                f"{m.width}×{m.height}@{m.scale:g}x" for m in monitors), bool(monitors)),
            ("快捷键", shortcuts.backend if shortcuts.portal_session_ok else "未生效",
             shortcuts.portal_session_ok),
            ("托盘", "可用" if self.ctx.tray_available else "不可用（需要扩展）", self.ctx.tray_available),
            ("剪贴板", "wl-copy 就绪" if self._clipboard_ok() else "GTK 剪贴板", self._clipboard_ok()),
        ]
        for label, value, ok in rows:
            self.capability_rows.append(self._capability(label, value, ok))

    @staticmethod
    def _clipboard_ok() -> bool:
        from ..clipboard import wl_copy_available

        return wl_copy_available()

    @staticmethod
    def _gnome_version() -> str:
        try:
            import subprocess

            out = subprocess.run(["gnome-shell", "--version"], capture_output=True,
                                 text=True, timeout=3).stdout.strip()
            return out.replace("GNOME Shell ", "")
        except Exception:
            return "未知"
