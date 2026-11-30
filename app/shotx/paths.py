"""文件系统位置。

所有路径都可以用环境变量覆盖，方便开发、测试和便携运行：

    SHOTX_CONFIG_HOME   配置目录（默认 ~/.config/shotx）
    SHOTX_CACHE_HOME    缓存目录（默认 ~/.cache/shotx）
    SHOTX_DATA_HOME     数据目录（默认 ~/.local/share/shotx）
    SHOTX_PICTURES_DIR  默认截图保存目录

写盘一律使用 ``atomic_write``，避免断电/崩溃留下半个配置文件。
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from . import APP_ID

APP_DIR_NAME = "shotx"


class Paths:
    """一组懒计算的目录与文件路径。"""

    def __init__(self) -> None:
        home = Path.home()
        self.home = home
        self.config_dir = Path(
            os.environ.get("SHOTX_CONFIG_HOME")
            or Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / APP_DIR_NAME
        )
        self.cache_dir = Path(
            os.environ.get("SHOTX_CACHE_HOME")
            or Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache") / APP_DIR_NAME
        )
        self.data_dir = Path(
            os.environ.get("SHOTX_DATA_HOME")
            or Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share") / APP_DIR_NAME
        )
        self.config_file = self.config_dir / "config.toml"
        self.log_file = self.cache_dir / "shotx.log"
        self.pins_file = self.cache_dir / "pins.json"
        self.thumbs_dir = self.cache_dir / "thumbs"
        self.runtime_dir = self.cache_dir / "runtime"
        self.default_pictures = Path(
            os.environ.get("SHOTX_PICTURES_DIR") or home / "Pictures" / "ShotX"
        )
        self.xdg_data_home = Path(
            os.environ.get("XDG_DATA_HOME") or home / ".local/share"
        )
        self.xdg_config_home = Path(
            os.environ.get("XDG_CONFIG_HOME") or home / ".config"
        )
        self.applications_dir = self.xdg_data_home / "applications"
        self.icons_dir = self.xdg_data_home / "icons/hicolor/scalable/apps"
        self.desktop_file = self.applications_dir / f"{APP_ID}.desktop"
        self.autostart_dir = self.xdg_config_home / "autostart"
        self.autostart_file = self.autostart_dir / f"{APP_ID}.desktop"

    def ensure(self) -> None:
        for path in (self.config_dir, self.cache_dir, self.thumbs_dir, self.runtime_dir):
            path.mkdir(parents=True, exist_ok=True, mode=0o700)

    def launcher_path(self) -> Path:
        """安装后的启动器位置；找不到时回退到当前 python 调用。"""
        for candidate in (
            Path.home() / ".local/bin/shotx",
            Path("/usr/local/bin/shotx"),
            Path("/usr/bin/shotx"),
        ):
            if candidate.exists():
                return candidate
        # 发行版包（deb / flatpak / snap）可能装在别的前缀，PATH 里能找到就以 PATH 为准。
        # 这一步很重要：桌面条目的 Exec 与 GNOME 自定义快捷键都写入这个路径，
        # 写错了就会出现"点菜单没反应、快捷键调到别的版本"。
        found = shutil.which("shotx")
        if found:
            return Path(found)
        return Path.home() / ".local/bin/shotx"


def atomic_write(path: Path, data: bytes, mode: int = 0o600) -> None:
    """同目录临时文件 + rename，保证读者永远看到完整内容。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
