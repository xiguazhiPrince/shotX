"""文件名模板：``ShotX_{date}_{time}``。

变量：``{date}`` ``{time}`` ``{seq}`` ``{app}``。
``{app}`` 用焦点窗口的应用名——Wayland 下拿不到时留空，
再由 ``_app_slug`` 里兜底成 ``screen``。
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

_UNSAFE = re.compile(r"[^\w\u4e00-\u9fff._-]+", re.UNICODE)


def sanitize(name: str) -> str:
    name = _UNSAFE.sub("-", name.strip())
    name = name.strip(".-_")
    return name[:120] or "ShotX"


def render_template(template: str, when: datetime | None = None, seq: int | None = None,
                    app: str = "") -> str:
    when = when or datetime.now()
    template = template or "ShotX_{date}_{time}"
    values = {
        "date": when.strftime("%Y-%m-%d"),
        "time": when.strftime("%H-%M-%S"),
        "app": sanitize(app) if app else "",
    }
    try:
        rendered = template.format(seq=f"{seq:02d}" if seq is not None else "", **values)
    except (KeyError, ValueError):
        rendered = "ShotX_{}_{}".format(values["date"], values["time"])
    rendered = rendered.replace("{seq}", "" if seq is None else f"{seq:02d}")
    return sanitize(rendered) or "ShotX"


def unique_path(directory: Path, stem: str, extension: str) -> Path:
    """同名文件已存在时追加 ``_2``、``_3``……"""
    directory = Path(directory)
    candidate = directory / f"{stem}{extension}"
    index = 2
    while candidate.exists():
        candidate = directory / f"{stem}_{index}{extension}"
        index += 1
    return candidate


def build_target(directory: Path, template: str, extension: str, when: datetime | None = None,
                 seq: int | None = None, app: str = "") -> Path:
    stem = render_template(template, when=when, seq=seq, app=app)
    return unique_path(Path(directory), stem, extension)


def human_size(num_bytes: int) -> str:
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}".replace(".0 ", " ")
        value /= 1024
    return f"{value:.1f} GB"


def human_time(when: datetime) -> str:
    now = datetime.now()
    delta = now - when
    if when.date() == now.date():
        return f"今天 {when:%H:%M}"
    if (now.date() - when.date()).days == 1:
        return f"昨天 {when:%H:%M}"
    return f"{when:%Y-%m-%d %H:%M}"
