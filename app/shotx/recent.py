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
THUMB_SIZE = (160, 100)


@dataclass
class RecentItem:
    path: Path
    modified: datetime
    size: int
    width: int
    height: int
    thumbnail: Path | None = None

    @property
    def name(self) -> str:
        return self.path.name

    def subtitle(self) -> str:
        return f"{human_time(self.modified)} · {self.width} × {self.height} · {human_size(self.size)}"


class RecentStore:
    def __init__(self, config: ConfigStore, paths: Paths) -> None:
        self.config = config
        self.paths = paths

    def _directory(self) -> Path:
        return self.config.config.save_dir(self.paths)

    def scan(self, limit: int = 50) -> list[RecentItem]:
        directory = self._directory()
        if not directory.is_dir():
            return []
        try:
            entries = [p for p in directory.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES and p.is_file()]
        except OSError as exc:
            log.warning("扫描最近保存失败：%s", exc)
            return []
        entries.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        items: list[RecentItem] = []
        for path in entries[:limit]:
            try:
                stat = path.stat()
                with Image.open(path) as image:
                    width, height = image.size
            except OSError:
                continue
            items.append(RecentItem(
                path=path,
                modified=datetime.fromtimestamp(stat.st_mtime),
                size=stat.st_size,
                width=width,
                height=height,
            ))
        return items

    def thumbnail_for(self, item: RecentItem, force: bool = False) -> Path | None:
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
