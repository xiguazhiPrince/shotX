"""系统集成：``.desktop`` 条目、图标、开机自启动。

GNOME 50 的 portal 对 GlobalShortcuts 有硬性要求：
app id 必须是反向域名，并且 ``~/.local/share/applications/<app id>.desktop`` 存在。
所以安装/修复这两件事属于功能本身，而不是装饰。
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from . import APP_ID, APP_NAME, APP_VERSION
from .log import get_logger
from .paths import Paths, atomic_write

log = get_logger("desktop")

_DESKTOP_TEMPLATE = """[Desktop Entry]
Type=Application
Name={name}
Name[zh_CN]={name}
GenericName=截图与录制
Comment=截图、标注、贴图置顶与录屏
Exec={exec_line}
Icon={icon}
Terminal=false
Categories=Utility;Graphics;
Keywords=screenshot;capture;record;截图;录屏;
StartupNotify=false
StartupWMClass={app_id}
X-GNOME-UsesNotifications=true
"""


def desktop_entry_text(exec_path: Path, extra_args: str = "") -> str:
    exec_line = f'"{exec_path}" {extra_args}'.strip()
    return _DESKTOP_TEMPLATE.format(
        name=APP_NAME,
        exec_line=exec_line,
        icon=APP_ID,
        app_id=APP_ID,
    )


def install_desktop_entry(paths: Paths, exec_path: Path | None = None) -> Path:
    paths.applications_dir.mkdir(parents=True, exist_ok=True)
    target = exec_path or paths.launcher_path()
    paths.desktop_file.write_text(desktop_entry_text(target), encoding="utf-8")
    paths.desktop_file.chmod(0o644)
    _update_desktop_database(paths.applications_dir)
    log.info("已写入 desktop 条目：%s", paths.desktop_file)
    return paths.desktop_file


def desktop_entry_installed(paths: Paths) -> bool:
    return paths.desktop_file.exists()


def _update_desktop_database(directory: Path) -> None:
    tool = shutil.which("update-desktop-database")
    if not tool:
        return
    try:
        subprocess.run([tool, str(directory)], check=False, timeout=10,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass


def install_icon(paths: Paths, svg: str) -> Path:
    paths.icons_dir.mkdir(parents=True, exist_ok=True)
    target = paths.icons_dir / f"{APP_ID}.svg"
    atomic_write(target, svg.encode("utf-8"), mode=0o644)
    return target


def autostart_text(exec_path: Path) -> str:
    return f"""[Desktop Entry]
Type=Application
Name={APP_NAME}
Comment=登录后自动在后台待命，随时截图
Exec="{exec_path}" --daemon
Icon={APP_ID}
Terminal=false
X-GNOME-Autostart-enabled=true
X-GNOME-Autostart-Delay=2
Hidden=false
"""


def set_autostart(paths: Paths, enabled: bool) -> Path | None:
    if not enabled:
        try:
            paths.autostart_file.unlink()
            log.info("已移除开机自启动")
        except FileNotFoundError:
            pass
        link = paths.autostart_dir / f"{APP_ID}.desktop"
        try:
            link.unlink()
        except FileNotFoundError:
            pass
        return None

    paths.autostart_dir.mkdir(parents=True, exist_ok=True)
    exec_path = paths.launcher_path()
    paths.autostart_file.write_text(autostart_text(exec_path), encoding="utf-8")
    paths.autostart_file.chmod(0o644)
    log.info("已写入开机自启动：%s", paths.autostart_file)
    return paths.autostart_file


def autostart_enabled(paths: Paths) -> bool:
    return paths.autostart_file.exists()


def version_string() -> str:
    return f"{APP_NAME} {APP_VERSION}"
