"""输出：保存到磁盘、复制到剪贴板、贴到屏幕上。

所有失败都带一条人话原因，UI 直接展示（设计稿的"保存失败"状态）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

from . import imageio
from .clipboard import copy_image
from .config import ConfigStore
from .log import get_logger
from .model import MonitorInfo, Rect
from .naming import build_target, human_size
from .paths import Paths, atomic_write
from .recent import RecentStore

log = get_logger("export")


class ExportError(RuntimeError):
    def __init__(self, message: str, *, path: Path | None = None) -> None:
        super().__init__(message)
        self.path = path


@dataclass
class CaptureOutcome:
    path: Path | None = None
    copied: bool = False
    pinned: bool = False
    error: str | None = None
    notes: list[str] = field(default_factory=list)

    def summary(self) -> str:
        if self.error:
            return self.error
        bits = []
        if self.copied:
            bits.append("已复制")
        if self.path:
            bits.append("已保存")
        if self.pinned:
            bits.append("已贴图")
        return " · ".join(bits) or "完成"


class ExportService:
    def __init__(self, config: ConfigStore, paths: Paths, recent: RecentStore) -> None:
        self.config = config
        self.paths = paths
        self.recent = recent
        self.pins: list[dict] = []

    # -- 保存 -----------------------------------------------------------
    def ensure_directory(self) -> Path:
        directory = self.config.config.save_dir(self.paths)
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ExportError(f"无法创建保存目录：{directory}（{exc.strerror or exc}）", path=directory)
        if not os.access(directory, os.W_OK):
            raise ExportError(f"目录没有写入权限：{directory}", path=directory)
        return directory

    def save(self, image: Image.Image, *, app: str = "", fmt: str | None = None,
             directory: Path | None = None) -> Path:
        fmt = imageio.normalize_format(fmt or self.config.config.effective_format())
        target_dir = directory or self.ensure_directory()
        target = build_target(
            target_dir,
            self.config.config.capture.filename_template,
            imageio.EXTENSIONS[fmt],
            app=app,
        )
        data = imageio.encode(image, fmt, quality=92)
        try:
            atomic_write(target, data, mode=0o644)
        except OSError as exc:
            raise ExportError(f"写不进这个目录：{target_dir}（{exc.strerror or exc}）", path=target_dir)
        log.info("已保存：%s（%s）", target, human_size(len(data)))
        return target

    # -- 组合动作 -------------------------------------------------------
    def process(self, image: Image.Image, *, app: str = "", do_copy: bool | None = None,
                do_save: bool | None = None, do_pin: bool | None = None,
                monitor: MonitorInfo | None = None, region: Rect | None = None) -> CaptureOutcome:
        cfg = self.config.config.capture
        do_copy = cfg.after_copy if do_copy is None else do_copy
        do_save = cfg.after_save if do_save is None else do_save
        do_pin = cfg.after_pin if do_pin is None else do_pin
        outcome = CaptureOutcome()

        if do_save:
            try:
                outcome.path = self.save(image, app=app)
            except ExportError as exc:
                outcome.error = str(exc)
                log.error("%s", exc)
        if do_copy:
            ok, method = copy_image(image)
            outcome.copied = ok
            if not ok:
                outcome.notes.append(f"剪贴板不可用：{method}")
        if do_pin:
            outcome.pinned = self.pin_image(image, monitor=monitor, region=region)
        return outcome

    # -- 贴图 -----------------------------------------------------------
    def pin_directory(self) -> Path:
        directory = self.paths.cache_dir / "pins"
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def pin_image(self, image: Image.Image, *, monitor: MonitorInfo | None = None,
                  region: Rect | None = None) -> bool:
        if monitor is None:
            return False
        max_width = int(monitor.width * 0.6)
        max_height = int(monitor.height * 0.6)
        scale = 1.0
        if image.width > max_width or image.height > max_height:
            scale = min(max_width / image.width, max_height / image.height)
        display_width = int(round(image.width * scale))
        display_height = int(round(image.height * scale))

        if region is not None:
            x = region.right + 24
            if x + display_width > monitor.x + monitor.width - 16:
                x = monitor.x + monitor.width - display_width - 24
            y = region.y
        else:
            x = monitor.x + monitor.width - display_width - 24
            y = monitor.y + 24
        x = max(monitor.x + 8, x)
        y = max(monitor.y + 8, y)

        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = self.pin_directory() / f"pin-{stamp}-{int(time.time() * 1000) % 1000}.png"
        try:
            atomic_write(path, imageio.encode(image, "png"), mode=0o600)
        except OSError as exc:
            log.error("贴图缓存写入失败：%s", exc)
            return False
        state_path = self.pin_directory() / f"pin-{uuid.uuid4().hex[:12]}.json"
        info = {
            "path": str(path),
            "x": x,
            "y": y,
            "scale": round(scale, 3),
            "opacity": 1.0,
            "monitor": monitor.index,
            "width": display_width,
            "height": display_height,
            "state": str(state_path),
        }
        try:
            atomic_write(state_path, json.dumps(info, ensure_ascii=False).encode(), mode=0o600)
        except OSError:
            pass
        ok, message = spawn_pin(info)
        if ok:
            self.pins.append(info)
            self.save_pins()
        else:
            log.error("贴图窗口启动失败：%s", message)
        return ok

    # -- 贴图状态 -------------------------------------------------------
    def pins_file(self) -> Path:
        return self.paths.pins_file

    def load_pins(self) -> list[dict]:
        result = []
        for state_file in sorted(self.pin_directory().glob("pin-*.json")):
            try:
                entry = json.loads(state_file.read_text(encoding="utf-8"))
                path = Path(entry["path"])
                if not path.exists():
                    continue
                # 这条状态属于一个还在运行的贴图窗口（程序重启后不要重复开一份）
                if _pid_alive(entry.get("pid")):
                    continue
                entry["state"] = str(state_file)
                entry["x"] = int(entry.get("x", 100))
                entry["y"] = int(entry.get("y", 100))
                entry["scale"] = float(entry.get("scale", 1.0))
                entry["opacity"] = float(entry.get("opacity", 1.0))
                result.append(entry)
            except (OSError, ValueError, KeyError, TypeError):
                continue
        self.pins = result
        return result

    def save_pins(self) -> None:
        try:
            atomic_write(self.pins_file(), json.dumps(self.pins, ensure_ascii=False, indent=2).encode(), mode=0o600)
        except OSError as exc:
            log.warning("保存贴图位置失败：%s", exc)


def _pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def pin_command(info: dict) -> list[str]:
    from .x11 import logical_desktop_size, x11_env, xwayland_scale

    package_root = str(Path(__file__).resolve().parent.parent)
    env = x11_env()
    env["GDK_BACKEND"] = "x11"
    env["PYTHONPATH"] = package_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    command = [
        sys.executable, "-m", "shotx", "--pin-process", info["path"],
        "--x", str(info["x"]), "--y", str(info["y"]),
        "--scale", str(info["scale"]), "--opacity", str(info["opacity"]),
        "--monitor", str(info["monitor"]),
    ]
    if info.get("state"):
        command.extend(["--state", info["state"]])
    try:
        scale_x, scale_y = xwayland_scale(logical_desktop_size())
    except Exception:
        scale_x, scale_y = 1.0, 1.0
    if (scale_x, scale_y) != (1.0, 1.0):
        command.extend(["--x11-scale", f"{scale_x:.6f},{scale_y:.6f}"])
    return command, env


def spawn_pin(info: dict) -> tuple[bool, str]:
    command, env = pin_command(info)
    try:
        subprocess.Popen(
            command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        log.info("贴图窗口已启动：%s", info["path"])
        return True, ""
    except OSError as exc:
        return False, str(exc)
