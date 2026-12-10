"""UI 与后台服务之间的桥。

界面不直接 import 应用对象，避免循环依赖；所有动作都是回调。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .config import ConfigStore
from .paths import Paths


@dataclass
class AppContext:
    paths: Paths
    config: ConfigStore
    capture: object
    export: object
    recent: object
    shortcuts: object | None = None
    tray_available: bool = False
    session_type: str = "wayland"
    portal_ready: bool = False
    notify: Callable[[str, str], None] | None = None
    toast: Callable[[str], None] | None = None

    # 动作：由 app.py 绑定
    capture_area: Callable[..., None] | None = None
    capture_screen: Callable[..., None] | None = None
    capture_window: Callable[..., None] | None = None
    repeat_last: Callable[..., None] | None = None
    delayed_capture: Callable[..., None] | None = None
    start_record: Callable[..., None] | None = None
    pin_clipboard: Callable[..., None] | None = None
    open_settings: Callable[..., None] | None = None
    open_recent: Callable[..., None] | None = None
    authorize_capture: Callable[..., None] | None = None
    register_shortcuts: Callable[..., None] | None = None
    write_gnome_shortcuts: Callable[..., None] | None = None
    configure_shortcuts: Callable[..., None] | None = None
    enable_tray: Callable[..., None] | None = None
    window_picker_status: Callable[[], str] | None = None
    enable_window_picker: Callable[[], str] | None = None
    open_path: Callable[[str], None] | None = None
    apply_theme: Callable[[], None] | None = None
    reveal_path: Callable[[str], None] | None = None
    refresh_pages: Callable[[], None] | None = None
    quit_app: Callable[..., None] | None = None

    def call(self, name: str, *args, **kwargs) -> None:
        callback = getattr(self, name, None)
        if callback is None:
            return
        try:
            callback(*args, **kwargs)
        except TypeError:
            callback()
