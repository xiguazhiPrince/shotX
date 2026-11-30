"""把快捷键写进 GNOME 的自定义快捷键（portal 不可用时的退路）。

只会在用户明确点击时执行；会出现在「设置 › 键盘 › 自定义快捷键」里，
可以随时删除。注册前会扫描冲突键位，不静默覆盖。
"""

from __future__ import annotations

import sys
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio

from .config import format_binding
from .log import get_logger
from .paths import Paths

log = get_logger("shortcuts.gnome")

MEDIA_KEYS = "org.gnome.settings-daemon.plugins.media-keys"
CUSTOM_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding"
CUSTOM_ROOT = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/"

COMMANDS = {
    "capture.area": "--capture area",
    "capture.screen": "--capture screen",
    "record": "--record area",
    "pin": "--pin-last",
    "capture.last": "--capture last",
    "capture.delay": "--delay-capture",
}

LABELS = {
    "capture.area": "选区截图",
    "capture.screen": "整屏截图",
    "record": "录制",
    "pin": "贴图",
    "capture.last": "重复上次区域",
    "capture.delay": "延时 3 秒截图",
}


def _to_gsettings(binding: str) -> str:
    mods = []
    key = ""
    for part in (binding or "").split("+"):
        upper = part.upper()
        if upper == "CTRL":
            mods.append("<Control>")
        elif upper == "ALT":
            mods.append("<Alt>")
        elif upper == "SHIFT":
            mods.append("<Shift>")
        elif upper == "LOGO":
            mods.append("<Super>")
        elif upper == "NUM":
            mods.append("<Num>")
        elif part:
            key = part
    if not key:
        return ""
    if len(key) == 1 and key.isalpha():
        key = key.lower()
    return "".join(mods) + key


def _path_for(action: str) -> str:
    return CUSTOM_ROOT + "shotx-" + action.replace(".", "-") + "/"


def _custom_settings(path: str) -> Gio.Settings:
    return Gio.Settings.new_with_path(CUSTOM_SCHEMA, path)


def _own_paths() -> set[str]:
    return {_path_for(action) for action in COMMANDS}


def conflicts(bindings: dict[str, str]) -> list[str]:
    """返回与现有桌面快捷键冲突的描述。"""
    settings = Gio.Settings.new(MEDIA_KEYS)
    existing: dict[str, str] = {}
    for path in settings.get_strv("custom-keybindings"):
        if path in _own_paths():
            continue
        try:
            child = _custom_settings(path)
            binding = child.get_string("binding")
            name = child.get_string("name") or path
        except Exception:
            continue
        if binding:
            existing.setdefault(binding, name)
    for key in settings.list_keys():
        if key == "custom-keybindings":
            continue
        try:
            value = settings.get_value(key)
        except Exception:
            continue
        if value.get_type_string() == "s":
            text = value.get_string()
            if text:
                existing.setdefault(text, f"系统 · {key}")
        elif value.get_type_string() == "as":
            for text in value.get_strv():
                if text:
                    existing.setdefault(text, f"系统 · {key}")

    found = []
    for action, binding in bindings.items():
        gs = _to_gsettings(binding)
        if gs and gs in existing:
            found.append(f"{LABELS.get(action, action)}（{format_binding(binding)}）与「{existing[gs]}」冲突")
    return found


def register(bindings: dict[str, str], paths: Paths) -> tuple[bool, list[str]]:
    launcher = paths.launcher_path()
    if not launcher.exists():
        launcher = Path(sys.executable)
        base = f'"{launcher}" -m shotx'
    else:
        base = f'"{launcher}"'
    settings = Gio.Settings.new(MEDIA_KEYS)
    current = list(settings.get_strv("custom-keybindings"))
    added: list[str] = []
    for action, binding in bindings.items():
        path = _path_for(action)
        if path not in current:
            current.append(path)
        child = _custom_settings(path)
        child.set_string("name", f"ShotX · {LABELS.get(action, action)}")
        child.set_string("command", f"{base} {COMMANDS.get(action, '')}".strip())
        child.set_string("binding", _to_gsettings(binding))
        added.append(path)
    settings.set_strv("custom-keybindings", current)
    Gio.Settings.sync()
    log.info("已写入 GNOME 自定义快捷键：%s", added)
    return True, conflicts(bindings)


def unregister() -> None:
    settings = Gio.Settings.new(MEDIA_KEYS)
    current = list(settings.get_strv("custom-keybindings"))
    keep = [path for path in current if path not in _own_paths()]
    if keep != current:
        settings.set_strv("custom-keybindings", keep)
        Gio.Settings.sync()
    for action in COMMANDS:
        try:
            child = _custom_settings(_path_for(action))
            child.reset("binding")
            child.reset("command")
            child.reset("name")
        except Exception:
            pass
