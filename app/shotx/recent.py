"""最近保存：扫描保存目录，按修改时间排序，生成缩略图缓存。"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PIL import Image

from . import imageio
from .config import ConfigStore
from .log import get_logger
from .naming import human_size, human_time
from .paths import Paths

log = get_logger("recent")

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
VIDEO_SUFFIXES = {".mkv", ".mp4", ".webm"}
SUFFIXES = IMAGE_SUFFIXES | VIDEO_SUFFIXES
THUMB_SIZE = (160, 100)


@dataclass
class RecentItem:
    path: Path
    modified: datetime
    size: int
    width: int
    height: int
    thumbnail: Path | None = None
    kind: str = "image"  # image | video

    @property
    def name(self) -> str:
        return self.path.name

    def subtitle(self) -> str:
        if self.kind == "video":
            # 视频没有便宜的办法拿分辨率（本机没装 gir1.2-gst-plugins-base-1.0），
            # 与其显示 0 × 0，不如老实说这是段录制。
            return f"{human_time(self.modified)} · 录屏 · {human_size(self.size)}"
        return f"{human_time(self.modified)} · {self.width} × {self.height} · {human_size(self.size)}"


class RecentStore:
    def __init__(self, config: ConfigStore, paths: Paths) -> None:
        self.config = config
        self.paths = paths

    def _directory(self) -> Path:
        return self.config.config.save_dir(self.paths)

    def scan(self, limit: int = 50, *, images_only: bool = False) -> list[RecentItem]:
        """列出保存目录里的截图和录屏。

        ``images_only=True`` 时只返回图片——"贴最后一张"这类动作不能贴一段视频。
        """
        directory = self._directory()
        if not directory.is_dir():
            return []
        suffixes = IMAGE_SUFFIXES if images_only else SUFFIXES
        try:
            entries = [p for p in directory.iterdir() if p.suffix.lower() in suffixes and p.is_file()]
        except OSError as exc:
            log.warning("扫描最近保存失败：%s", exc)
            return []
        entries.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        items: list[RecentItem] = []
        for path in entries[:limit]:
            kind = "image" if path.suffix.lower() in IMAGE_SUFFIXES else "video"
            try:
                stat = path.stat()
                if kind == "image":
                    with Image.open(path) as image:
                        width, height = image.size
                else:
                    width = height = 0
            except OSError:
                continue
            items.append(RecentItem(
                path=path,
                modified=datetime.fromtimestamp(stat.st_mtime),
                size=stat.st_size,
                width=width,
                height=height,
                kind=kind,
            ))
        return items

    def _video_placeholder(self) -> Path | None:
        """录屏没有缩略图，画一个带播放三角的占位图，所有视频共用一张。"""
        target = self.paths.thumbs_dir / "video-placeholder.png"
        if target.exists():
            return target
        try:
            from PIL import ImageDraw

            self.paths.thumbs_dir.mkdir(parents=True, exist_ok=True)
            width, height = THUMB_SIZE
            image = Image.new("RGB", THUMB_SIZE, (17, 21, 29))
            draw = ImageDraw.Draw(image)
            cx, cy = width // 2, height // 2
            draw.polygon(
                [(cx - 13, cy - 17), (cx - 13, cy + 17), (cx + 19, cy)],
                fill=(245, 165, 36),
            )
            image.save(target, format="png")
        except Exception as exc:
            log.warning("生成录屏占位缩略图失败：%s", exc)
            return None
        return target

    def thumbnail_for(self, item: RecentItem, force: bool = False) -> Path | None:
        if item.kind == "video":
            return self._video_placeholder()
        key = hashlib.sha1(f"{item.path}:{item.size}:{item.modified.timestamp()}".encode()).hexdigest()[:16]
        target = self.paths.thumbs_dir / f"{key}.png"
        if target.exists() and not force:
            return target
        try:
            image = imageio.load_image(item.path)
            thumb = imageio.thumbnail(image, *THUMB_SIZE)
            self.paths.thumbs_dir.mkdir(parents=True, exist_ok=True)
            data = imageio.encode(thumb, "png")
            target.write_bytes(data)
        except Exception as exc:
            log.warning("生成缩略图失败：%s", exc)
            return None
        return target

    def remove(self, item: RecentItem) -> bool:
        try:
            item.path.unlink()
            return True
        except OSError as exc:
            log.warning("删除失败：%s", exc)
            return False
