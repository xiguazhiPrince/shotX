"""应用主体：生命周期、动作、后台服务组装。"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gio", "2.0")
from gi.repository import Gdk, Gio, GLib, Gtk

from . import APP_ID, APP_NAME, APP_VERSION, shell_picker
from .capture import CaptureService
from .cli import parse
from .config import ConfigStore, from_portal_trigger, to_portal_trigger
from .context import AppContext
from .export import ExportService
from .log import get_logger, setup_logging
from .paths import Paths
from .portal.bus import PortalBus, PortalError
from .portal.shortcuts import ShortcutPortal
from .recent import RecentStore
from .ui.control_center import ControlCenter
from .theme import ThemeManager
from .ui.widgets import load_css, set_theme_light

log = get_logger("app")

SHORTCUT_LABELS = {
    "capture.area": "选区截图",
    "capture.screen": "整屏截图",
    "record": "开始录制",
    "pin": "贴图",
    "capture.last": "重复上次区域",
    "capture.delay": "延时 3 秒截图",
}

# 延时截图时弹的通知要在抓屏前收掉，不然会被截进画面里。
DELAY_NOTIFICATION_ID = "shotx-capture-delay"
NOTICE_FADE_MS = 500


class ShotXApp(Gtk.Application):
    def __init__(self, bus: PortalBus | None = None, registered: bool = False) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self.paths = Paths()
        self.paths.ensure()
        self.config = ConfigStore(self.paths)
        self.config.load()
        self.window: ControlCenter | None = None
        self.bus: PortalBus | None = bus
        self.capture: CaptureService | None = None
        self.recent: RecentStore | None = None
        self.export: ExportService | None = None
        self.shortcuts: ShortcutPortal | None = None
        self.context: AppContext | None = None
        self.tray = None
        self._tray_ready = False
        self.overlay = None
        self.window_editor = None
        self.record_service = None
        self._activation_token: str | None = None
        self._delay_source = 0
        self._pending_page: str | None = None
        self._retry_state: tuple | None = None
        self.tray_available = False
        self.session_type = os.environ.get("XDG_SESSION_TYPE", "wayland")
        self._daemon = False
        self._held = False
        self._startup_done = False
        self._registered_early = registered
        self._register_attempted = True
        # --json：调用方（脚本 / AI Agent）要的是一行 JSON 和一个准确的退出码，
        # 不是 toast 通知。为 None 时完全走原来的界面流程。
        self._json_mode: str | None = None
        self._json_exit_code: int | None = None

    # -- 生命周期 -------------------------------------------------------
    def do_startup(self) -> None:
        log.info("do_startup 开始")
        Gtk.Application.do_startup(self)
        load_css()
        self.theme = ThemeManager(on_system_change=self._on_system_theme)
        self.theme.apply(self.config.config.ui.theme)
        set_theme_light(self.theme.resolve() == "light")
        if self.bus is None:
            self.bus = PortalBus()
        registered = self._registered_early
        if not registered and not self._register_attempted:
            self._register_attempted = True
            registered = self.bus.register_host_app()
        if registered:
            self.config.config.permissions.app_registered = True
            self.config.save()

        self.capture = CaptureService(self.bus, self.config, self.paths)
        self.capture.set_waiting_callback(self.toast)
        self.recent = RecentStore(self.config, self.paths)
        self.export = ExportService(self.config, self.paths, self.recent)
        self.shortcuts = ShortcutPortal(self.bus)
        from .tray import Tray

        self.tray = Tray(self)
        self.tray_available = self.tray.start()
        self._tray_ready = self.tray_available
        self._build_context()
        self._install_actions()
        self._restore_pins()
        GLib.idle_add(self._prepare_window_picker)

        if self.config.config.hotkeys.auto_bind and self.config.config.hotkeys.backend != "gnome":
            GLib.idle_add(self.bind_shortcuts, True)

        if self.config.config.general.autostart:
            from . import desktop

            desktop.set_autostart(self.paths, True)

        self._startup_done = True
        log.info("启动完成：%s %s · %s · 托盘=%s", APP_NAME, APP_VERSION,
                 self.session_type, self.tray_available)

    def _build_context(self) -> None:
        self.context = AppContext(
            paths=self.paths,
            config=self.config,
            capture=self.capture,
            export=self.export,
            recent=self.recent,
            shortcuts=self.shortcuts,
            tray_available=self.tray_available,
            session_type=self.session_type,
            portal_ready=bool(self.config.config.permissions.app_registered),
            capture_area=lambda **_: self.start_capture("area"),
            capture_screen=lambda **_: self.start_capture("screen"),
            capture_window=lambda **_: self.start_capture("window"),
            repeat_last=lambda **_: self.repeat_last_region(),
            delayed_capture=lambda **_: self.start_capture("area", delay=3),
            start_record=lambda **_: self.start_record(),
            pin_clipboard=self.pin_from_clipboard,
            open_settings=lambda: self.show_page("settings"),
            open_recent=lambda: self.show_page("recent"),
            authorize_capture=self.authorize_capture,
            register_shortcuts=self.bind_shortcuts,
            write_gnome_shortcuts=self.write_gnome_shortcuts,
            configure_shortcuts=self.configure_shortcuts,
            enable_tray=self.enable_tray_extension,
            window_picker_status=self.window_picker_status,
            enable_window_picker=self.enable_window_picker,
            open_path=self.open_path,
            reveal_path=self.reveal_path,
            apply_theme=self.apply_theme,
            quit_app=self.quit_app,
            notify=self.notify,
        )

    def _install_actions(self) -> None:
        actions = {
            "capture-area": lambda *_: self.start_capture("area"),
            "capture-screen": lambda *_: self.start_capture("screen"),
            "capture-window": lambda *_: self.start_capture("window"),
            "capture-last": lambda *_: self.repeat_last_region(),
            "capture-delay": lambda *_: self.start_capture("area", delay=3),
            "record": lambda *_: self.start_record(),
            "pin": lambda *_: self.pin_from_clipboard(),
            "settings": lambda *_: self.show_page("settings"),
            "recent": lambda *_: self.show_page("recent"),
            "quit": lambda *_: self.quit_app(),
            "bind-shortcuts": lambda *_: self.bind_shortcuts(),
        }
        for name, callback in actions.items():
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _a, _p, cb=callback: cb())
            self.add_action(action)

    def do_activate(self) -> None:
        if self._daemon and self.window is None:
            self._hold_app()
            return
        page = self._pending_page
        self._pending_page = None
        self.show_window(page)

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        log.info("do_command_line：%s", command_line.get_arguments())
        argv = command_line.get_arguments()
        args, _unknown = parse(argv[1:])
        # 没带 IS_LAST，GApplication 会先把本进程的命令行转发给已经在跑的
        # 那个实例（比如 --daemon 常驻的那个）。转发之后本地这个进程只剩一个
        # 退出码 0，--json 调用方会以为一切正常，却永远等不到那行 JSON。
        try:
            command_line.set_is_remote(False)
        except (AttributeError, TypeError):
            pass
        if args.debug:
            os.environ["SHOTX_DEBUG"] = "1"

        if args.json and not (args.capture or args.diagnose):
            # 其余模式没有结构化输出可给，静默返回 0 等于骗调用方。
            from .agentio import CaptureResult, emit_result

            return emit_result(CaptureResult.failure("", "--json 只能配合 --capture 或 --diagnose 使用"))

        if args.pin_last:
            self._hold_app()
            GLib.idle_add(self.pin_from_clipboard)
            return 0
        if args.delay_capture:
            self._hold_app()
            GLib.idle_add(self.start_capture, "area", 3)
            return 0
        if args.quit:
            self._hold_app()
            GLib.idle_add(self.quit_app)
            return 0
        if args.diagnose:
            self._hold_app()
            GLib.idle_add(self._print_diagnosis, args.json)
            return 0
        if args.daemon:
            self._daemon = True
            self._hold_app()
            return 0
        if args.capture:
            if args.json:
                # 无人值守截图：不弹覆盖层、不弹 toast，结束时打一行 JSON 就退出。
                # area 要等人拖选区框，Agent 调它只会卡住，这里直接拒绝。
                from .agentio import AgentError, check_mode

                try:
                    check_mode(args.capture)
                except AgentError as exc:
                    from .agentio import CaptureResult, emit_result

                    return emit_result(CaptureResult.failure(args.capture, str(exc)))
                self._json_mode = args.capture
            self._hold_app()
            GLib.idle_add(self._dispatch_capture, args.capture)
            return 0
        if args.record:
            self._hold_app()
            GLib.idle_add(self.start_record, args.record)
            return 0
        if args.pin_file:
            self._hold_app()
            GLib.idle_add(self.pin_file, args.pin_file)
            return 0
        if args.settings:
            self._pending_page = "settings"
            self.activate()
            return 0
        if args.recent:
            self._pending_page = "recent"
            self.activate()
            return 0
        self._pending_page = None
        self.activate()
        return 0

    def _print_diagnosis(self, as_json: bool) -> None:
        data = self.diagnose()
        if as_json:
            print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        else:
            for key, value in data.items():
                print(f"{key}: {value}")
        self.quit_app()

    def _dispatch_capture(self, mode: str) -> None:
        if mode == "last":
            self.repeat_last_region()
        else:
            self.start_capture(mode)

    # -- 无人值守输出（--json）------------------------------------------
    def _json_finish(self, result) -> None:
        """打一行 JSON、关掉应用，用退出码告诉调用方成功还是失败。"""
        from .agentio import emit_result

        self._json_mode = None
        code = emit_result(result)
        # 退出码要先存下来：GLib 主循环跑完后 run() 才会把返回值交回去。
        self._json_exit_code = code
        GLib.idle_add(self.quit_app)

    def _json_fail(self, mode: str, error: str) -> None:
        from .agentio import CaptureResult

        self._json_finish(CaptureResult.failure(mode, error))

    def _json_save(
        self, mode: str, image, monitor=None, region=None,
        *, do_copy: bool = False, do_pin: bool = False,
    ) -> None:
        """保存一张已经拿到的图，并把结果打出去。

        保存失败不能走 ``_show_save_error``：那个会弹对话框让用户挑目录，
        对一个看不见屏幕的调用方来说就是永久卡住。
        """
        size = getattr(image, "size", None) if image is not None else None
        if self.export is None:
            self._json_fail(mode, "导出服务还没初始化")
            return
        outcome = self.export.process(
            image, monitor=monitor, region=region,
            do_copy=do_copy, do_save=True, do_pin=do_pin,
        )
        from .agentio import CaptureResult

        self._json_finish(CaptureResult.from_outcome(
            mode, outcome, size, copy_requested=do_copy, pin_requested=do_pin,
        ))

    # -- 窗口 -----------------------------------------------------------
    def show_window(self, page: str | None = None) -> None:
        if self.context is None:
            return
        log.info("show_window：page=%s startup_done=%s", page, self._startup_done)
        if self.window is None:
            self.window = ControlCenter(self, self.context)
        if page:
            self.window.show_page(page)
        self.window.present_with_token(None)

    def show_page(self, page: str) -> None:
        self.show_window(page)

    # -- 截图 -----------------------------------------------------------
    def start_capture(self, mode: str = "area", delay: int | None = None) -> None:
        log.info("start_capture：mode=%s delay=%s capture服务=%s", mode, delay,
                 "已就绪" if self.capture is not None else "未就绪")
        if self.capture is None:
            if self._json_mode:
                self._json_fail(self._json_mode, "截图服务还没准备好")
                return
            self.toast("截图服务还没准备好，请稍后再试")
            return
        if self._delay_source:
            # 延时还没到点：再按一次不应该再排一轮，否则会叠出两层覆盖层。
            log.info("延时截图还没到点，忽略新的截图请求：mode=%s", mode)
            return
        if mode == "window":
            self.capture.capture_window(self._on_window_captured)
            if self._json_mode:
                # 无人值守时不发通知：调用方看不见，发了也没人看。
                return
            self.notify("正在等待系统窗口选择", "在系统对话框里点一个窗口即可")
            return
        delay = self.config.config.capture.delay_seconds if delay is None else delay
        if delay > 0:
            self.notify(f"{delay} 秒后截图", "请把要截的画面切到前台",
                        notification_id=DELAY_NOTIFICATION_ID)
            log.info("等待 %s 秒后截图：mode=%s", delay, mode)
            hide_in = max(0, delay * 1000 - NOTICE_FADE_MS)
            self._delay_source = GLib.timeout_add(
                hide_in, self._hide_delay_notice, mode)
            return
        self._grab_monitors(mode)

    def _hide_delay_notice(self, mode: str) -> bool:
        self._delay_source = 0
        # 自己的倒计时通知不能出现在截图里：先撤回，给桌面留出淡出时间。
        self.withdraw_notification(DELAY_NOTIFICATION_ID)
        self._delay_source = GLib.timeout_add(
            NOTICE_FADE_MS, self._grab_after_delay, mode)
        return False

    def _grab_after_delay(self, mode: str) -> bool:
        self._delay_source = 0
        self._grab_monitors(mode)
        return False

    def _grab_monitors(self, mode: str = "screen") -> bool:
        if self.capture is None:
            if self._json_mode:
                self._json_fail(self._json_mode, "截图服务还没准备好")
            return False
        # 每次截图都是新的一轮：上一轮可能已经用过兜底，这里必须清零，
        # 否则第二次截图失败时会直接报错、再也走不到兜底。
        self._fallback_tried = False

        if self.config.config.capture.use_screenshot_api:
            # 系统「共享屏幕」对话框在部分 GNOME 上只能勾一块屏，勾不全就永远
            # 截不到另一块；系统截图接口一次给整张桌面，不用点任何东西。
            # 所以默认就走它，共享屏幕那条路留作可选。
            log.info("开始截图：mode=%s（走系统截图接口）", mode)
            self._fallback_tried = True
            self._fallback_capture(mode, None)
            return False

        log.info("开始截图：mode=%s（走共享屏幕）", mode)
        # 之前这里的提示没有超时，只留了一行「正在申请屏幕访问授权」，
        # 一旦某个回调没回来，界面就永远骗用户说还在申请。现在给提示设了寿命，
        # 而且不管成功失败都会被后面的提示顶掉。
        if not self._json_mode:
            self.toast("正在向系统申请屏幕（最多 10 秒，超时改用系统截图）", timeout=10)
            self.notify("正在抓取画面…", "如果弹出系统对话框，记得把要截的几块屏都勾上")
        if mode == "screen":
            self.capture.capture_monitors(self._on_screen_captured)
        else:
            self.capture.capture_monitors(self._on_monitors_captured)
        return False

    def _on_screen_captured(self, frames, error: str | None) -> None:
        if error or not frames:
            if getattr(self, "_fallback_tried", False):
                if self._json_mode:
                    self._json_fail(self._json_mode, error or "没有拿到画面")
                    return
                self.notify("整屏截图失败", error or "没有拿到画面")
                self.toast(f"整屏截图失败：{error or '没有拿到画面'}")
                return
            self._fallback_tried = True
            self._fallback_capture("screen", error)
            return
        self.config.config.permissions.screenshot_ok = True
        self.config.save()
        frame = frames[0]
        try:
            pointer = Gdk.Display.get_default().get_default_seat().get_pointer() if Gdk.Display.get_default() else None
            result = pointer.get_surface_at_position() if pointer else None
            surface = result[0] if isinstance(result, (tuple, list)) else result
            if surface is not None:
                target = Gdk.Display.get_default().get_monitor_at_surface(surface)
                for item in frames:
                    if item.monitor.index == _monitor_index_of(target):
                        frame = item
                        break
        except Exception:
            pass
        if self._json_mode:
            self._json_save(self._json_mode, frame.image, monitor=frame.monitor)
            return
        outcome = self.export.process(frame.image, monitor=frame.monitor)
        if outcome.error:
            self.toast(outcome.error)
            return
        message = outcome.summary()
        self.toast(f"{message} · 可直接 Ctrl+V 粘贴")
        if self.config.config.capture.notify:
            self.notify("整屏截图完成", message)
        self._refresh_ui()

    def _fallback_capture(self, mode: str, error: str | None) -> None:
        """系统共享那条路走不通时，改用系统截图接口抓整张桌面再按屏幕切开。

        这条路不需要用户在「共享屏幕」对话框里点任何东西，代价是 125% 缩放的屏
        会按物理像素放大，所以只能当兜底。
        """
        if self.capture is None:
            return
        if error:
            log.warning("屏幕共享不可用，改用系统截图兜底：%s", error)
            self.toast("共享屏幕没谈成，改用系统截图兜底…")
        if mode == "screen":
            self.capture.fallback_screenshot(self._on_screen_captured)
        else:
            self.capture.fallback_screenshot(self._on_monitors_captured)

    def _on_monitors_captured(self, frames, error: str | None, preselect: dict | None = None) -> None:
        if error or not frames:
            if getattr(self, "_fallback_tried", False):
                if self._json_mode:
                    self._json_fail(self._json_mode, error or "没有拿到画面")
                    return
                self.notify("截图失败", error or "没有拿到画面")
                self.toast(f"截图失败：{error or '没有拿到画面'}")
                return
            self._fallback_tried = True
            self._fallback_capture("area", error)
            return
        self.config.config.permissions.screenshot_ok = True
        self.config.save()
        from .overlay import OverlaySession

        self.overlay = OverlaySession(
            self,
            frames,
            delay=self.config.config.capture.delay_seconds,
            on_finish=self._on_overlay_finish,
            on_window_mode=lambda: self.start_capture("window"),
            on_record=lambda: self.start_record("area"),
            on_opened=self._on_overlay_opened,
            on_closed=self._on_overlay_closed,
        )
        self.overlay.preselect_region(preselect)
        token = self._activation_token
        self._activation_token = None
        self.overlay.show(token)
        if self.window is not None:
            self.window.pages["home"].refresh()

    def _on_overlay_opened(self) -> None:
        if getattr(self, "record_service", None) is not None:
            try:
                self.record_service.pause_for_overlay()
            except Exception:
                log.exception("暂停录制失败")

    def _on_overlay_closed(self) -> None:
        self.overlay = None
        if getattr(self, "record_service", None) is not None:
            try:
                self.record_service.resume_after_overlay()
            except Exception:
                log.exception("恢复录制失败")

    def _on_overlay_finish(self, image, monitor, region, action: str) -> None:
        self.overlay = None
        if region is not None and monitor is not None:
            self.config.config.capture.last_region = {
                "monitor": monitor.index, "x": region.x, "y": region.y,
                "width": region.width, "height": region.height,
            }
            self.config.save()
        do_copy = action == "copy"
        do_pin = action == "pin"
        auto_save = self.config.config.capture.after_save
        do_save = action == "save" or (auto_save and action in ("copy", "pin"))
        outcome = self.export.process(
            image, monitor=monitor, region=region,
            do_copy=do_copy, do_save=do_save, do_pin=do_pin,
        )
        if outcome.error:
            self._retry_state = (image, monitor, action, outcome)
            self._show_save_error(outcome)
            return
        if do_copy and not outcome.copied:
            self.toast("复制到剪贴板失败，详情见日志")
            return
        if do_pin and not outcome.pinned:
            self.toast("贴图失败，详情见日志")
            return
        if do_copy:
            message = "已复制到剪贴板 · 在任何应用里按 Ctrl+V 直接粘贴"
        elif do_pin:
            message = "已贴到屏幕上 · 拖动移动，滚轮缩放"
        else:
            message = f"已保存 {outcome.path.name}" if outcome.path else "已保存"
        self.toast(message)
        if self.config.config.capture.notify:
            self.notify("截图完成", message)
        if self.window is not None:
            self._refresh_ui()

    def _show_save_error(self, outcome) -> None:
        from .ui.dialogs import show_save_error

        detail = outcome.error or "写不进保存目录"
        if outcome.copied:
            detail += "\n\n截图已经复制到剪贴板，不会丢；可以换个目录再存一次。"
        parent = self.window if self.window is not None and self.window.get_visible() else None
        show_save_error(parent, detail, self._choose_retry_dir, self._retry_save)

    def _retry_save(self) -> None:
        if not self._retry_state:
            return
        image, monitor, action, _outcome = self._retry_state
        try:
            path = self.export.save(image)
        except Exception as exc:  # ExportError 或 IO 错误
            self.toast(f"还是写不进去：{exc}")
            return
        self._retry_state = None
        self.toast(f"已保存 {path.name}")
        self._refresh_ui()

    def _choose_retry_dir(self) -> None:
        from gi.repository import Gio

        dialog = Gtk.FileDialog()
        dialog.set_title("换一个保存位置")
        dialog.set_initial_folder(Gio.File.new_for_path(str(self.config.config.save_dir(self.paths))))
        parent = self.window if self.window is not None and self.window.get_visible() else None

        def done(source, result):
            try:
                folder = source.select_folder_finish(result)
            except GLib.Error:
                return
            if folder is None:
                return
            self.config.config.capture.save_dir = folder.get_path()
            self.config.save()
            self._retry_save()

        dialog.select_folder(parent, None, done)

    def _on_window_captured(self, image, error: str | None) -> None:
        if image is None:
            if self._json_mode:
                self._json_fail(self._json_mode, error or "窗口截图被取消")
                return
            self.notify("窗口截图取消", error or "")
            return
        from .overlay.window_editor import WindowEditor

        monitors = self.capture.list_monitors() if self.capture else []
        monitor = monitors[0] if monitors else None
        if self._json_mode:
            # 批注编辑器是给人用的；无人值守时直接存原图。
            self._json_save(self._json_mode, image, monitor=monitor)
            return

        def done(action: str, edited) -> None:
            self.window_editor = None
            outcome = self.export.process(
                edited, monitor=monitor,
                do_copy=action == "copy", do_save=action == "save", do_pin=action == "pin",
            )
            if outcome.error:
                self.notify("保存失败", outcome.error)
                self.toast(outcome.error)
            elif action == "copy" and not outcome.copied:
                self.toast("复制到剪贴板失败，详情见日志")
            elif action == "pin" and not outcome.pinned:
                self.toast("贴图失败，详情见日志")
            else:
                message = {"copy": "已复制到剪贴板", "pin": "已贴到屏幕上"}.get(action, "已保存")
                self.toast(message)

        def cancelled() -> None:
            self.window_editor = None

        self.window_editor = WindowEditor(
            self, image, config=self.config.config,
            on_done=done, on_cancel=cancelled,
        )
        self.window_editor.present()

    def _handle_outcome(self, outcome) -> None:
        if outcome.error:
            self.notify("截图已复制，但保存失败", outcome.error)
            self.toast(outcome.error)
            return
        message = outcome.summary()
        self.toast(f"{message} · 可直接 Ctrl+V 粘贴")
        if self.config.config.capture.notify:
            self.notify("截图完成", message)

    def repeat_last_region(self) -> None:
        region = self.config.config.capture.last_region
        if not region or not region.get("width"):
            if self._json_mode:
                self._json_fail(self._json_mode, "还没有记录上次区域，先手动框选一次")
                return
            self.toast("还没有记录上次区域，先框选一次")
            return
        if self.capture is None:
            if self._json_mode:
                self._json_fail(self._json_mode, "截图服务还没准备好")
            return
        self.capture.capture_monitors(
            lambda frames, error: self._on_monitors_captured(frames, error, preselect=region)
        )

    def authorize_capture(self) -> None:
        log.info("start_capture：授权屏幕（走的是 authorize，不是截图）")
        self.show_window("home")
        # 先让控制中心拿到焦点，再发 portal 请求，系统授权框更容易挂在正确的应用上
        GLib.timeout_add(400, self._authorize_session)

    def _authorize_session(self) -> bool:
        if self.capture is None:
            return False
        self.toast("正在向系统申请屏幕授权（最多 10 秒，超时改用系统截图）", timeout=10)
        self.capture.authorize(self._on_authorized)
        return False

    def _on_authorized(self, error: str | None) -> None:
        log.info("屏幕授权结果：%s", error or "成功")
        if error:
            # 系统的共享接口不回应时，别让用户在这一步干等——
            # 直接改用系统截图接口，让他马上能截到图。
            log.warning("屏幕授权没能完成（%s），改用系统截图兜底", error)
            self.notify("共享屏幕没能授权成功", "已改用系统截图方式，可以直接截图")
            self.toast("系统没回应共享授权，改用系统截图方式")
            if getattr(self, "_fallback_tried", False):
                self.toast(f"屏幕授权未完成：{error}")
                return
            self._fallback_tried = True
            self._fallback_capture("area", error)
            return
        self.config.config.permissions.screenshot_ok = True
        self.config.save()
        self.toast("屏幕访问已授权，可以截图了")
        self._refresh_ui()

    def pin_file(self, path: str) -> None:
        from . import imageio

        try:
            image = imageio.load_image(path)
        except imageio.ImageError as exc:
            self.toast(str(exc))
            return
        monitors = self.capture.list_monitors() if self.capture else []
        if not monitors:
            self.toast("没有可用的屏幕")
            return
        if not self.export.pin_image(image, monitor=monitors[0]):
            self.toast("贴图失败，详情见日志")

    def pin_from_clipboard(self) -> None:
        from .clipboard import paste_image

        image = paste_image()
        if image is not None:
            monitors = self.capture.list_monitors() if self.capture else []
            if not monitors:
                self.toast("没有可用的屏幕")
                return
            if not self.export.pin_image(image, monitor=monitors[0]):
                self.toast("贴图失败，详情见日志")
            return
        if self.recent is None:
            return
        items = self.recent.scan(1, images_only=True)
        if not items:
            self.toast("剪贴板里没有图片，也没有可贴的截图")
            return
        self.pin_file(str(items[0].path))

    # -- 录制入口（引擎在 record.py，这里做选择） -----------------------
    def start_record(self, mode: str = "area") -> None:
        from .record import start_recording_flow

        start_recording_flow(self, mode)

    # -- 快捷键 ---------------------------------------------------------
    def bind_shortcuts(self, silent: bool = False) -> None:
        if self.shortcuts is None:
            return

        def activated(action: str, token: str | None, _timestamp: int) -> None:
            GLib.idle_add(self._on_shortcut, action, token)

        def bound(items) -> None:
            if self.shortcuts is not None:
                self.shortcuts.bound = items
            hotkeys = self.config.config.hotkeys
            hotkeys.portal_session_ok = bool(items)
            hotkeys.backend = "portal"
            hotkeys.auto_bind = True
            hotkeys.last_error = ""
            for item in items:
                # portal 给的是界面文案（中文界面下是「按 <Control><Alt>a」），
                # 只有能转回合法键位时才回写；转不回来就保留原配置，免得越修越坏。
                converted = from_portal_trigger(item.trigger)
                if converted:
                    hotkeys.bindings[item.action] = converted
            self.config.save()
            log.info("快捷键绑定完成，生效 %s 个", len(items))
            if not silent:
                self.toast("快捷键已绑定：" + "、".join(i.trigger or i.action for i in items))
            self._refresh_ui()

        def failed(message: str, declined: bool = False) -> None:
            hotkeys = self.config.config.hotkeys
            hotkeys.portal_session_ok = False
            hotkeys.last_error = message
            # 用户在系统对话框里点了取消 = 明确表示这次不要，
            # 下次启动就别再拿对话框烦他；其余失败（portal 没起来、超时）
            # 都是环境问题，下次启动必须重试，否则快捷键就永久罢工了。
            hotkeys.auto_bind = not declined
            self.config.save()
            log.warning("快捷键没能绑定：%s（下次启动%s自动重试）",
                        message, "会" if hotkeys.auto_bind else "不会")
            if not silent:
                self.toast(f"快捷键绑定失败：{message}")
            self._refresh_ui()

        requested = [
            (action, SHORTCUT_LABELS.get(action, action),
             to_portal_trigger(self.config.config.hotkeys.bindings.get(action, "")))
            for action in SHORTCUT_LABELS
        ]
        self.shortcuts.bind(requested, activated, bound, failed)

    def write_gnome_shortcuts(self) -> None:
        from . import gnome_shortcuts

        if self.shortcuts is not None:
            self.shortcuts.close()
        try:
            _ok, conflicts = gnome_shortcuts.register(self.config.config.hotkeys.bindings, self.paths)
        except Exception as exc:
            self.toast(f"写入系统快捷键失败：{exc}")
            return
        self.config.config.hotkeys.backend = "gnome"
        self.config.config.hotkeys.gnome_registered = True
        self.config.config.hotkeys.portal_session_ok = False
        # 用户明确选了系统快捷键这条路，就别在下次启动时又去申请 portal 会话
        self.config.config.hotkeys.auto_bind = False
        self.config.config.hotkeys.last_error = ""
        self.config.save()
        if conflicts:
            self.toast("已写入，但有冲突：" + "；".join(conflicts[:2]))
        else:
            self.toast("已写入 GNOME 自定义快捷键，可在「设置 › 键盘」里查看")
        self._refresh_ui()

    def configure_shortcuts(self) -> None:
        if self.shortcuts is None:
            return
        if not self.shortcuts.session_handle:
            # 还没有会话时 ConfigureShortcuts 是空调用——点「修改」什么都不发生。
            # 这种情况下用户的意图就是"帮我把快捷键弄好"，直接重新申请绑定。
            self.bind_shortcuts()
            return
        self.shortcuts.configure()
        GLib.timeout_add_seconds(2, lambda: self.shortcuts.refresh() or False)

    def _on_shortcut(self, action: str, token: str | None) -> None:
        log.info("执行快捷键动作：%s", action)
        self._activation_token = token
        if action == "capture.area":
            self.start_capture("area")
        elif action == "capture.screen":
            self.start_capture("screen")
        elif action == "capture.last":
            self.repeat_last_region()
        elif action == "capture.delay":
            self.start_capture("area", delay=3)
        elif action == "record":
            self.start_record()
        elif action == "pin":
            self.pin_from_clipboard()
        elif action == "settings":
            self.show_page("settings")

    # -- 托盘 -----------------------------------------------------------
    def _check_tray(self) -> bool:
        try:
            reply = self.bus.connection.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "NameHasOwner", GLib.Variant("(s)", ("org.kde.StatusNotifierWatcher",)),
                GLib.VariantType.new("(b)"), Gio.DBusCallFlags.NONE, 2000, None,
            )
            return bool(reply.unpack()[0])
        except GLib.Error:
            return False

    def enable_tray_extension(self) -> None:
        try:
            self.bus.connection.call_sync(
                "org.gnome.Shell", "/org/gnome/Shell", "org.gnome.Shell.Extensions",
                "EnableExtension", GLib.Variant("(s)", ("ubuntu-appindicators@ubuntu.com",)),
                None, Gio.DBusCallFlags.NONE, 5000, None,
            )
        except GLib.Error as exc:
            self.toast(f"启用扩展失败：{exc.message}")
            return
        GLib.timeout_add_seconds(2, self._retry_tray)

    # -- 窗口悬停识别 ---------------------------------------------------
    def window_picker_status(self) -> str:
        return shell_picker.status()

    def enable_window_picker(self) -> str:
        state = shell_picker.ensure(persist=True)
        log.info("窗口识别扩展：%s", shell_picker.status_text(state))
        return state

    def _prepare_window_picker(self) -> bool:
        if shell_picker.is_gnome():
            state = shell_picker.ensure()
            log.info("窗口识别扩展：%s", shell_picker.status_text(state))
        return False

    def _retry_tray(self) -> bool:
        from .tray import Tray

        if self.tray is not None:
            self.tray.stop()
        self.tray = Tray(self)
        self.tray_available = self.tray.start()
        if self.context is not None:
            self.context.tray_available = self.tray_available
        if self.tray_available:
            self.toast("托盘已就绪")
        else:
            self.toast("还没有检测到托盘宿主，注销后重新登录通常就好了")
        self._refresh_ui()
        return False

    # -- 通知 / 杂项 ----------------------------------------------------
    def notify(self, title: str, body: str = "",
               notification_id: str | None = None) -> None:
        try:
            note = Gio.Notification.new(title)
            if body:
                note.set_body(body)
            self.send_notification(notification_id, note)
        except Exception:
            log.debug("发送通知失败", exc_info=True)

    def toast(self, message: str, timeout: int = 4) -> None:
        if self.window is not None:
            self.window.toast.show(message, timeout=timeout)

    def open_path(self, path: str) -> None:
        target = Path(path)
        if not target.exists():
            self.toast(f"文件不存在：{target}")
            return
        uri = Gio.File.new_for_path(str(target)).get_uri()
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except GLib.Error as exc:
            self.toast(f"打开失败：{exc.message}")

    def apply_theme(self) -> None:
        self.theme.apply(self.config.config.ui.theme)
        set_theme_light(self.theme.resolve() == "light")
        if self.window is not None:
            GLib.idle_add(self._rebuild_for_theme)

    def _on_system_theme(self) -> None:
        set_theme_light(self.theme.resolve() == "light")
        if self.window is not None:
            GLib.idle_add(self._rebuild_for_theme)

    def _rebuild_for_theme(self) -> bool:
        if self.window is None:
            return False
        page = self.config.config.ui.page or "home"
        self._hold_app()
        self.window.destroy()
        self.window = None
        self.show_window(page)
        self._release_app()
        return False

    def reveal_path(self, path: str) -> None:
        """在文件管理器里打开所在目录并选中这个文件。"""
        target = Path(path)
        if not target.exists():
            self.toast(f"文件不存在：{target}")
            return
        if target.is_dir():
            self.open_path(str(target))
            return
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            bus.call_sync(
                "org.freedesktop.FileManager1",
                "/org/freedesktop/FileManager1",
                "org.freedesktop.FileManager1",
                "ShowItems",
                GLib.Variant("(ass)", ([target.as_uri()], "")),
                None,
                Gio.DBusCallFlags.NONE,
                5000,
                None,
            )
            return
        except GLib.Error as exc:
            log.debug("FileManager1.ShowItems 不可用：%s", exc.message)
        # 文件管理器不支持选中，就退回打开所在目录
        self.open_path(str(target.parent))

    def quit_app(self) -> None:
        if self.tray is not None:
            self.tray.stop()
        if getattr(self, "record_service", None) is not None:
            try:
                self.record_service.shutdown()
            except Exception:
                pass
        if self.shortcuts is not None:
            self.shortcuts.close()
        if self.capture is not None:
            self.capture.pinned_for_recording = False
            self.capture.close_session()
        self._release_app()
        self.quit()

    def _hold_app(self) -> None:
        if not self._held:
            self._held = True
            self.hold()

    def _release_app(self) -> None:
        if self._held:
            self._held = False
            self.release()

    def _restore_pins(self) -> None:
        from .export import spawn_pin

        if self.export is None:
            return
        for info in self.export.load_pins():
            spawn_pin(info)

    def _refresh_ui(self) -> None:
        if self.window is None:
            return
        for name in ("home", "recent", "settings", "about"):
            page = self.window.pages.get(name)
            if page is not None and hasattr(page, "refresh"):
                try:
                    page.refresh()
                except Exception:
                    log.exception("刷新 %s 失败", name)

    # -- 诊断 -----------------------------------------------------------
    def diagnose(self) -> dict:
        monitors = [m.__dict__ for m in self.capture.list_monitors()] if self.capture else []
        data = {
            "version": APP_VERSION,
            "session_type": self.session_type,
            "desktop": os.environ.get("XDG_CURRENT_DESKTOP", ""),
            "wayland_display": os.environ.get("WAYLAND_DISPLAY", ""),
            "display": os.environ.get("DISPLAY", ""),
            "portal_registered": bool(self.config.config.permissions.app_registered),
            "screenshot_authorized": bool(self.config.config.permissions.screenshot_ok),
            "restore_token": bool(self.config.config.permissions.restore_token),
            "monitors": monitors,
            "tray_watcher": self.tray_available,
            "window_picker": shell_picker.status(),
            "shortcuts": {
                "backend": self.config.config.hotkeys.backend,
                "portal_ok": self.config.config.hotkeys.portal_session_ok,
                "bindings": self.config.config.hotkeys.bindings,
            },
            "save_dir": str(self.config.config.save_dir(self.paths)),
            "save_dir_writable": _dir_writable(self.config.config.save_dir(self.paths)),
            "wl_copy": shutil.which("wl-copy") is not None,
            "gst_encoders": {
                "x264enc": _has_element("x264enc"),
                "avenc_aac": _has_element("avenc_aac"),
                "pipewiresrc": _has_element("pipewiresrc"),
            },
            "portal_versions": self._portal_versions(),
            "desktop_entry": str(self.paths.desktop_file),
            "desktop_entry_installed": self.paths.desktop_file.exists(),
            "log": str(self.paths.log_file),
        }
        return data

    def _portal_versions(self) -> dict:
        result = {}
        for label, interface in (
            ("screenshot", "org.freedesktop.portal.Screenshot"),
            ("screencast", "org.freedesktop.portal.ScreenCast"),
            ("shortcuts", "org.freedesktop.portal.GlobalShortcuts"),
        ):
            try:
                value = self.bus.connection.call_sync(
                    "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
                    "org.freedesktop.DBus.Properties", "Get",
                    GLib.Variant("(ss)", (interface, "version")),
                    GLib.VariantType.new("(v)"), Gio.DBusCallFlags.NONE, 3000, None,
                )
                result[label] = value.unpack()[0]
            except GLib.Error:
                result[label] = None
        return result


def _monitor_index_of(gdk_monitor) -> int:
    if gdk_monitor is None:
        return -1
    display = Gdk.Display.get_default()
    if display is None:
        return -1
    monitors = display.get_monitors()
    for index in range(monitors.get_n_items()):
        if monitors.get_item(index) == gdk_monitor:
            return index
    return -1


def _dir_writable(path: Path) -> bool:
    if path.is_dir():
        return os.access(path, os.W_OK)
    parent = path.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    return os.access(parent, os.W_OK)


def _has_element(name: str) -> bool:
    from .gstgrab import ensure_gst

    ensure_gst()
    from gi.repository import Gst

    factory = Gst.ElementFactory.find(name)
    return factory is not None


def run_app(argv: list[str], bus: PortalBus | None = None, registered: bool = False) -> int:
    app = ShotXApp(bus=bus, registered=registered)
    code = app.run(argv)
    # GTK 的 run() 返回值来自 do_command_line 的返回码，拿不到我们延迟打完
    # JSON 之后才定下来的结果，所以以 _json_exit_code 为准。
    json_code = getattr(app, "_json_exit_code", None)
    if json_code is not None:
        return int(json_code)
    return code


def main(argv: list[str] | None = None, bus: PortalBus | None = None,
         registered: bool = False, args=None) -> int:
    argv = list(sys.argv if argv is None else argv)
    if args is None:
        args, _unknown = parse(argv[1:])
    return run_app(argv, bus, registered)
