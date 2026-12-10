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
import re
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


# 修饰键的各种写法 → 我们自己的一种写法。``<Control>`` 这类 portal/GTK 写法
# 在下面 _ALIAS_TO_MODIFIER 里换成同一个名字，转回来时再用 _PORTAL_MODIFIERS。
_ALIAS_TO_MODIFIER = {
    "CTRL": "CTRL",
    "CONTROL": "CTRL",
    "PRIMARY": "CTRL",
    "ALT": "ALT",
    "MOD1": "ALT",
    "SHIFT": "SHIFT",
    "LOGO": "LOGO",
    "SUPER": "LOGO",
    "META": "LOGO",
    "WIN": "LOGO",
    "MOD4": "LOGO",
    "NUM": "NUM",
}
_MODIFIER_ORDER = ("CTRL", "ALT", "SHIFT", "LOGO", "NUM")
_PORTAL_MODIFIERS = {
    "CTRL": "<Control>",
    "ALT": "<Alt>",
    "SHIFT": "<Shift>",
    "LOGO": "<Super>",
    "NUM": "<Num>",
}

# 合法的键名：单字符，或者 ``Print`` / ``F5`` / ``space`` 这类 ASCII 名字。
# 中文界面里 portal 给的触发描述是「按 <Control><Alt>a」，如果翻译前缀被当成
# 键名的一部分，转回来就得到「按CTRL+ALT+a」——GTK 解析不了，绑定时会被忽略，
# 表现就是"快捷键看着在、按下去没反应"。所以这条规矩必须卡死。
_KEY_PATTERN = re.compile(r"[A-Za-z0-9_\-]+")
_ACCEL_TOKEN = re.compile(r"<[A-Za-z0-9_]+>")
_MODIFIER_PREFIX = re.compile(
    r"(?i)(?:ctrl|control|primary|alt|shift|super|logo|meta|win|num)\+"
)


def _split_binding(binding: str) -> tuple[list[str], str] | None:
    """把 ``CTRL+ALT+a`` 拆成 ``([CTRL, ALT], a)``；不是我们能认的写法返回 ``None``。"""
    text = (binding or "").strip()
    if not text:
        return None
    parts = [part.strip() for part in text.split("+") if part.strip()]
    if not parts:
        return None
    found: list[str] = []
    for part in parts[:-1]:
        modifier = _ALIAS_TO_MODIFIER.get(part.upper())
        if modifier is None:
            return None
        if modifier not in found:
            found.append(modifier)
    key = parts[-1]
    if not _KEY_PATTERN.fullmatch(key):
        return None
    ordered = [modifier for modifier in _MODIFIER_ORDER if modifier in found]
    return ordered, key


def _normalize_binding(binding: str) -> str:
    """把 ``ctrl+alt+a`` 规范成 ``CTRL+ALT+a``，方便比较和展示。

    认不出来的写法原样返回（去掉首尾空白），由 :func:`config_from_dict`
    决定是否退回默认值——这样坏掉的配置不会被悄悄留着。
    """
    split = _split_binding(binding)
    if split is None:
        return (binding or "").strip()
    modifiers, key = split
    return "+".join(modifiers + [key])


def from_portal_trigger(trigger: str) -> str:
    """portal 给的触发描述 → 配置写法。

    要处理的情况（同一个 portal 在不同语言下给的文本不一样）::

        按 <Control><Alt>a      → CTRL+ALT+a
        Press <Control><Alt>a   → CTRL+ALT+a
        CTRL+ALT+A              → CTRL+ALT+A
        Print                   → Print
        按CTRL+ALT+a            → CTRL+ALT+a    （已经写坏的历史配置）

    认不出来时返回空串，调用方据此退回默认键位。
    """
    text = (trigger or "").strip()
    if not text:
        return ""
    # 「按 Ctrl + Alt + A」这种带空格的写法先收紧成「按 Ctrl+Alt+A」，
    # 否则定位不到修饰键，只剩最后一个词 A。
    text = re.sub(r"\s*\+\s*", "+", text)
    token = _ACCEL_TOKEN.search(text)
    if token:
        # 有 <Control> 这种写法：从第一个尖括号开始，后面才是加速器本体
        text = text[token.start():]
    else:
        modifier = _MODIFIER_PREFIX.search(text)
        if modifier:
            # 纯文字写法：掐掉「按 」/「Press 」这类翻译前缀
            text = text[modifier.start():]
        else:
            # 没有修饰键，只剩一个键名（例如单独一个 Print）
            words = [word for word in re.split(r"\s+", text) if word]
            text = words[-1] if words else ""
    text = re.sub(
        r"<([A-Za-z0-9_]+)>",
        lambda match: _ALIAS_TO_MODIFIER.get(match.group(1).upper(), match.group(1).upper()) + "+",
        text,
    )
    normalized = _normalize_binding(text.replace(" ", ""))
    if _split_binding(normalized) is None:
        # 认不出来就明确说认不出来，让调用方退回默认值，别把原文再存回去
        return ""
    return normalized


def to_portal_trigger(binding: str) -> str:
    """配置写法 → portal / GTK 认得的加速器写法（``<Control><Alt>a``）。

    认不出来返回空串——宁可这次不指定首选键位，也不要把坏字符串喂给桌面。
    """
    split = _split_binding(binding)
    if split is None:
        return ""
    modifiers, key = split
    if len(key) == 1 and key.isalpha():
        key = key.lower()
    return "".join(_PORTAL_MODIFIERS[modifier] for modifier in modifiers) + key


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
    # 启动时要不要自动去申请绑定。它记的是"用户的意愿"，不是"上次的结果"：
    # 上次的结果存在 portal_session_ok 里，只用来显示状态，不能拿来阻止下次尝试。
    auto_bind: bool = True
    last_error: str = ""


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
    repaired: dict[str, str] = {}
    for action, binding in cfg.hotkeys.bindings.items():
        if not isinstance(binding, str):
            continue
        text = binding.strip()
        if not text:
            # 用户主动清空 = 这个动作不要快捷键，别替他填回去
            repaired[action] = ""
            continue
        # 顺手把历史坏值治好：早期版本会把界面文案「按」写进键位，
        # 那种字符串桌面解析不了，绑了也等于没绑。
        healed = from_portal_trigger(text)
        if not healed:
            log.warning("快捷键 %s 的值无法识别（%r），退回默认键位", action, binding)
            healed = DEFAULT_BINDINGS.get(action, "")
        repaired[action] = healed
    cfg.hotkeys.bindings = repaired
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
