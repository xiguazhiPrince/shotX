"""配置：``~/.config/shotx/config.toml``。

- 读取用标准库 ``tomllib``。
- 写入用本文件里的小序列化器，只覆盖我们认识的类型；
  未知顶层段/键在写回时尽量保留，避免升级后丢用户手写内容。
- 每次修改立即落盘（原子写），UI 订阅 ``ConfigStore.changed`` 即可。
"""

from __future__ import annotations

import copy
import json
import os
import tomllib
from dataclasses import dataclass, field, fields
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .log import get_logger
from .paths import Paths, atomic_write

log = get_logger("config")

FORMATS = ("png", "jpg", "webp")
HOTKEY_ACTIONS = (
    "capture.area",
    "capture.screen",
    "record",
    "pin",
    "capture.last",
    "capture.delay",
)

DEFAULT_BINDINGS = {
    "capture.area": "CTRL+ALT+a",
    "capture.screen": "Print",
    "record": "CTRL+ALT+r",
    "pin": "CTRL+ALT+p",
    "capture.last": "CTRL+ALT+l",
    "capture.delay": "CTRL+ALT+d",
}

HOTKEY_LABELS = {
    "capture.area": "选区截图",
    "capture.screen": "整屏截图",
    "record": "录制",
    "pin": "贴图",
    "capture.last": "重复上次区域",
    "capture.delay": "延时 3 秒截图",
}


def _normalize_binding(binding: str) -> str:
    """把 ``ctrl+alt+a`` 规范成 ``CTRL+ALT+a``，方便比较和展示。"""
    parts = [part.strip() for part in binding.split("+") if part.strip()]
    if not parts:
        return ""
    modifiers = {"CTRL", "ALT", "SHIFT", "LOGO", "NUM"}
    out = []
    for part in parts[:-1]:
        upper = part.upper()
        out.append(upper if upper in modifiers else part)
    out.append(parts[-1])
    return "+".join(out)


def from_portal_trigger(trigger: str) -> str:
    """portal 的 ``Press <Control><Alt>a`` / ``CTRL+ALT+a`` → 配置写法。"""
    text = (trigger or "").replace("Press ", "").strip()
    for source, target in (
        ("<Control>", "CTRL+"), ("<ctrl>", "CTRL+"),
        ("<Alt>", "ALT+"), ("<alt>", "ALT+"),
        ("<Shift>", "SHIFT+"), ("<shift>", "SHIFT+"),
        ("<Super>", "LOGO+"), ("<super>", "LOGO+"),
    ):
        text = text.replace(source, target)
    text = text.replace(" ", "")
    return _normalize_binding(text)


def format_binding(binding: str) -> str:
    """UI 里展示成 ``Ctrl + Alt + A``。"""
    if not binding:
        return "未绑定"
    names = {"CTRL": "Ctrl", "ALT": "Alt", "SHIFT": "Shift", "LOGO": "Super", "NUM": "Num"}
    parts = binding.split("+")
    shown = [names.get(part.upper(), part.upper() if len(part) == 1 else part) for part in parts]
    return " + ".join(shown)


@dataclass
class GeneralConfig:
    autostart: bool = False
    start_minimized: bool = True
    tray_persist: bool = True
    close_to_tray: bool = True
    keep_authorization: bool = True


@dataclass
class CaptureConfig:
    save_dir: str = ""
    format: str = "png"
    filename_template: str = "ShotX_{date}_{time}"
    after_copy: bool = True
    after_save: bool = True
    after_pin: bool = False
    notify: bool = True
    delay_seconds: int = 0
    last_region: dict[str, int] | None = None
    # 「共享屏幕」对话框在部分 GNOME 版本上一次只让勾一块屏，勾不全就截不到外接屏。
    # 所以截图默认直接走系统截图接口（整桌面抓一张再切开），它不看系统脸色、
    # 也不需要用户点任何东西；关掉这个开关才会去试共享屏幕那条路。
    use_screenshot_api: bool = True


@dataclass
class AnnotateConfig:
    color: str = "#ff5f57"
    redact_color: str = "#000000"
    width: int = 4
    opacity: float = 0.32
    font_size: int = 16
    recent_colors: list[str] = field(default_factory=lambda: ["#ff5f57", "#f5a524", "#3ed598", "#5ca8ff"])


@dataclass
class RecordConfig:
    resolution: str = "1080p"  # native | 1080p | 720p
    fps: int = 60
    bitrate_kbps: int = 8000
    mic: bool = True
    system_audio: bool = False
    countdown: int = 3
    cursor: bool = True


@dataclass
class HotkeyConfig:
    backend: str = "portal"  # portal | gnome | none
    bindings: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_BINDINGS))
    gnome_registered: bool = False
    portal_session_ok: bool = False


@dataclass
class PermissionsConfig:
    screenshot_ok: bool = False
    app_registered: bool = False
    restore_token: str = ""
    window_restore_token: str = ""


@dataclass
class UIConfig:
    page: str = "home"
    window_width: int = 1180
    window_height: int = 760
    theme: str = "dark"


@dataclass
class Config:
    general: GeneralConfig = field(default_factory=GeneralConfig)
    capture: CaptureConfig = field(default_factory=CaptureConfig)
    annotate: AnnotateConfig = field(default_factory=AnnotateConfig)
    record: RecordConfig = field(default_factory=RecordConfig)
    hotkeys: HotkeyConfig = field(default_factory=HotkeyConfig)
    permissions: PermissionsConfig = field(default_factory=PermissionsConfig)
    ui: UIConfig = field(default_factory=UIConfig)
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    # -- 便捷访问 -------------------------------------------------------
    def save_dir(self, paths: Paths) -> Path:
        raw = (self.capture.save_dir or "").strip()
        if not raw:
            return paths.default_pictures
        return Path(os.path.expandvars(os.path.expanduser(raw)))

    def effective_format(self) -> str:
        fmt = (self.capture.format or "png").lower()
        return fmt if fmt in FORMATS else "png"


def _apply_dataclass(obj: Any, values: dict[str, Any]) -> None:
    known = {f.name for f in fields(obj)}
    for key, value in (values or {}).items():
        if key in known:
            setattr(obj, key, value)


def config_from_dict(data: dict[str, Any]) -> Config:
    cfg = Config()
    for section in ("general", "capture", "annotate", "record", "hotkeys", "permissions", "ui"):
        sub = data.get(section)
        if isinstance(sub, dict):
            _apply_dataclass(getattr(cfg, section), sub)
    known = {"general", "capture", "annotate", "record", "hotkeys", "permissions", "ui"}
    cfg.extra = {k: v for k, v in data.items() if k not in known}

    # 补全新增的快捷键动作，避免旧配置里缺项
    for action, binding in DEFAULT_BINDINGS.items():
        cfg.hotkeys.bindings.setdefault(action, binding)
    cfg.hotkeys.bindings = {
        action: _normalize_binding(binding)
        for action, binding in cfg.hotkeys.bindings.items()
        if isinstance(binding, str)
    }
    if cfg.capture.format not in FORMATS:
        cfg.capture.format = "png"
    if cfg.record.resolution not in ("native", "1080p", "720p"):
        cfg.record.resolution = "1080p"
    if cfg.record.fps not in (30, 60):
        cfg.record.fps = 60
    return cfg


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        items = ", ".join(f"{_toml_key(k)} = {_toml_value(v)}" for k, v in value.items())
        return "{ " + items + " }" if items else "{}"
    raise TypeError(f"不支持的配置值类型：{type(value)!r}")


def _toml_key(key: str) -> str:
    if key and all(ch.isalnum() or ch in "-_" for ch in key):
        return key
    return json.dumps(key, ensure_ascii=False)


def _section_dict(obj: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in fields(obj):
        value = getattr(obj, f.name)
        if value is None:
            continue
        if isinstance(value, list) and not value:
            continue
        if isinstance(value, dict) and not value:
            continue
        out[f.name] = value
    return out


def config_to_toml(cfg: Config) -> str:
    lines = [
        "# 定格 ShotX 配置文件",
        f"# 由程序自动维护；手工修改后重启服务即可生效。生成时间：{datetime.now():%Y-%m-%d %H:%M:%S}",
        "",
    ]
    for name in ("general", "capture", "annotate", "record", "hotkeys", "permissions", "ui"):
        data = _section_dict(getattr(cfg, name))
        lines.append(f"[{name}]")
        for key, value in data.items():
            lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
        lines.append("")
    for name, value in cfg.extra.items():
        if isinstance(value, dict):
            lines.append(f"[{_toml_key(name)}]")
            for key, sub in value.items():
                try:
                    lines.append(f"{_toml_key(key)} = {_toml_value(sub)}")
                except TypeError:
                    continue
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


class ConfigStore:
    """配置的读取、保存与变更通知。"""

    def __init__(self, paths: Paths) -> None:
        self.paths = paths
        self.config = Config()
        self._listeners: list[Callable[[Config], None]] = []
        self._loading = False

    def load(self) -> Config:
        self._loading = True
        try:
            try:
                raw = self.paths.config_file.read_bytes()
            except FileNotFoundError:
                self.config = config_from_dict({})
                self.save()  # 首次运行生成默认配置
                return self.config
            except OSError as exc:
                log.warning("读取配置失败，使用默认值：%s", exc)
                self.config = config_from_dict({})
                return self.config
            try:
                data = tomllib.loads(raw.decode("utf-8"))
            except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
                log.error("配置文件解析失败：%s", exc)
                try:
                    atomic_write(self.paths.config_file.with_suffix(".toml.broken"), raw)
                except OSError:
                    pass
                self.config = config_from_dict({})
                return self.config
            self.config = config_from_dict(data)
            return self.config
        finally:
            self._loading = False

    def save(self) -> None:
        text = config_to_toml(self.config)
        try:
            atomic_write(self.paths.config_file, text.encode("utf-8"), mode=0o600)
        except OSError as exc:
            log.error("保存配置失败：%s", exc)
            return
        if not self._loading:
            self._notify()

    def subscribe(self, callback: Callable[[Config], None]) -> None:
        self._listeners.append(callback)

    def _notify(self) -> None:
        for callback in list(self._listeners):
            try:
                callback(self.config)
            except Exception:  # 监听器不能拖垮保存
                log.exception("配置变更回调失败")

    def snapshot(self) -> Config:
        return copy.deepcopy(self.config)
