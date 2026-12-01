import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from shotx.config import ConfigStore
from shotx.export import ExportError, ExportService
from shotx.paths import Paths
from shotx.recent import RecentStore


def make_env(tmp: str) -> Paths:
    env = {
        "SHOTX_CONFIG_HOME": str(Path(tmp) / "config"),
        "SHOTX_CACHE_HOME": str(Path(tmp) / "cache"),
        "SHOTX_DATA_HOME": str(Path(tmp) / "data"),
        "XDG_CONFIG_HOME": str(Path(tmp) / "config"),
        "XDG_DATA_HOME": str(Path(tmp) / "data"),
    }
    with mock.patch.dict(os.environ, env):
        paths = Paths()
    paths.ensure()
    return paths


def image(width=64, height=48, color=(30, 40, 50, 255)):
    return Image.new("RGBA", (width, height), color)


class RecentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.paths = make_env(self.tmp)
        self.config = ConfigStore(self.paths)
        self.config.load()
        self.save_dir = Path(self.tmp) / "shots"
        self.save_dir.mkdir()
        self.config.config.capture.save_dir = str(self.save_dir)
        self.recent = RecentStore(self.config, self.paths)

    def test_scan_orders_by_mtime_and_reads_size(self):
        for index in range(3):
            path = self.save_dir / f"ShotX_{index}.png"
            image(40 + index, 30).save(path)
            os.utime(path, (1000 + index, 1000 + index))
        items = self.recent.scan()
        self.assertEqual([item.name for item in items],
                         ["ShotX_2.png", "ShotX_1.png", "ShotX_0.png"])
        self.assertEqual(items[0].width, 42)
        self.assertIn("·", items[0].subtitle())

    def test_scan_ignores_non_images_and_missing_dir(self):
        (self.save_dir / "notes.txt").write_text("x")
        self.assertEqual(self.recent.scan(), [])
        self.config.config.capture.save_dir = str(Path(self.tmp) / "missing")
        self.assertEqual(self.recent.scan(), [])

    def test_thumbnail_generated_once(self):
        path = self.save_dir / "ShotX_a.png"
        image().save(path)
        items = self.recent.scan()
        thumb = self.recent.thumbnail_for(items[0])
        self.assertIsNotNone(thumb)
        self.assertTrue(thumb.exists())
        thumb2 = self.recent.thumbnail_for(items[0])
        self.assertEqual(thumb, thumb2)

    def test_scan_includes_recordings(self):
        (self.save_dir / "ShotX_rec.mkv").write_bytes(b"\x1aE\xdf\xa3" + b"0" * 64)
        image().save(self.save_dir / "ShotX_shot.png")
        items = self.recent.scan()
        kinds = {item.name: item.kind for item in items}
        self.assertEqual(kinds, {"ShotX_rec.mkv": "video", "ShotX_shot.png": "image"})
        video = next(item for item in items if item.kind == "video")
        self.assertEqual((video.width, video.height), (0, 0))
        self.assertIn("录屏", video.subtitle())

    def test_scan_images_only_skips_recordings(self):
        (self.save_dir / "ShotX_rec.mkv").write_bytes(b"x")
        image().save(self.save_dir / "ShotX_shot.png")
        names = [item.name for item in self.recent.scan(images_only=True)]
        self.assertEqual(names, ["ShotX_shot.png"])

    def test_video_thumbnail_is_a_real_png(self):
        (self.save_dir / "ShotX_rec.mkv").write_bytes(b"x")
        item = self.recent.scan()[0]
        thumb = self.recent.thumbnail_for(item)
        self.assertIsNotNone(thumb)
        self.assertTrue(thumb.exists())
        from PIL import Image as PILImage

        with PILImage.open(thumb) as placeholder:
            self.assertEqual(placeholder.size, (160, 100))

    def test_remove(self):
        path = self.save_dir / "ShotX_a.png"
        image().save(path)
        item = self.recent.scan()[0]
        self.assertTrue(self.recent.remove(item))
        self.assertFalse(path.exists())


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.paths = make_env(self.tmp)
        self.config = ConfigStore(self.paths)
        self.config.load()
        self.save_dir = Path(self.tmp) / "shots"
        self.config.config.capture.save_dir = str(self.save_dir)
        self.recent = RecentStore(self.config, self.paths)
        self.export = ExportService(self.config, self.paths, self.recent)

    def test_save_png_with_template(self):
        path = self.export.save(image(), fmt="png")
        self.assertTrue(path.exists())
        self.assertEqual(path.suffix, ".png")
        self.assertTrue(path.name.startswith("ShotX_"))
        with Image.open(path) as loaded:
            self.assertEqual(loaded.size, (64, 48))

    def test_save_collision_appends_index(self):
        self.config.config.capture.filename_template = "Fixed"
        first = self.export.save(image())
        second = self.export.save(image())
        self.assertEqual(first.name, "Fixed.png")
        self.assertEqual(second.name, "Fixed_2.png")

    def test_save_creates_directory(self):
        self.assertFalse(self.save_dir.exists())
        path = self.export.save(image(), fmt="webp")
        self.assertTrue(self.save_dir.exists())
        self.assertEqual(path.suffix, ".webp")

    def test_process_only_saves(self):
        outcome = self.export.process(image(), do_copy=False, do_save=True, do_pin=False)
        self.assertIsNotNone(outcome.path)
        self.assertFalse(outcome.copied)
        self.assertFalse(outcome.pinned)
        self.assertIsNone(outcome.error)

    def test_load_pins_skips_missing_files(self):
        pin_dir = self.export.pin_directory()
        source = Path(self.tmp) / "pin.png"
        image().save(source)
        state = {
            "path": str(source), "x": 10, "y": 20, "scale": 0.5,
            "opacity": 0.8, "monitor": 0,
        }
        (pin_dir / "pin-abc.json").write_text(json.dumps(state))
        missing = dict(state, path=str(Path(self.tmp) / "gone.png"))
        (pin_dir / "pin-def.json").write_text(json.dumps(missing))
        pins = self.export.load_pins()
        self.assertEqual(len(pins), 1)
        self.assertEqual(pins[0]["x"], 10)
        self.assertEqual(pins[0]["scale"], 0.5)

    def test_process_reports_save_error(self):
        blocked = Path(self.tmp) / "blocked"
        blocked.write_text("not a directory")
        self.config.config.capture.save_dir = str(blocked)
        outcome = self.export.process(image(), do_copy=False, do_save=True, do_pin=False)
        self.assertIsNotNone(outcome.error)


class PinTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.paths = make_env(self.tmp)
        self.config = ConfigStore(self.paths)
        self.config.load()
        self.recent = RecentStore(self.config, self.paths)
        self.export = ExportService(self.config, self.paths, self.recent)

    def test_pin_writes_state_and_spawns(self):
        from shotx.model import MonitorInfo

        monitor = MonitorInfo(index=0, name="M", x=0, y=0, width=2560, height=1440)
        with mock.patch("shotx.export.spawn_pin", return_value=(True, "")):
            ok = self.export.pin_image(image(2000, 1000), monitor=monitor)
        self.assertTrue(ok)
        states = list(self.export.pin_directory().glob("pin-*.json"))
        self.assertEqual(len(states), 1)
        data = json.loads(states[0].read_text())
        self.assertLessEqual(data["width"], int(2560 * 0.6) + 1)
        self.assertGreaterEqual(data["x"], 0)
        pins = self.export.load_pins()
        self.assertEqual(len(pins), 1)

    def test_pin_without_monitor_fails_quietly(self):
        self.assertFalse(self.export.pin_image(image(), monitor=None))


class PinLivenessTests(unittest.TestCase):
    def test_live_pin_is_not_restored_twice(self):
        import os

        tmp = tempfile.mkdtemp()
        paths = make_env(tmp)
        config = ConfigStore(paths)
        config.load()
        recent = RecentStore(config, paths)
        export = ExportService(config, paths, recent)
        source = Path(tmp) / "pin.png"
        image().save(source)
        state = {
            "path": str(source), "x": 1, "y": 2, "scale": 1.0,
            "opacity": 1.0, "monitor": 0, "pid": os.getpid(),
        }
        (export.pin_directory() / "pin-live.json").write_text(json.dumps(state))
        self.assertEqual(export.load_pins(), [])
        state["pid"] = 99999999
        (export.pin_directory() / "pin-dead.json").write_text(json.dumps(state))
        self.assertEqual(len(export.load_pins()), 1)


class ClipboardAsyncTests(unittest.TestCase):
    def test_wl_copy_is_not_waited_on_main_thread(self):
        from unittest import mock

        from shotx import clipboard

        image = Image.new("RGBA", (8, 8), (1, 2, 3, 255))
        with mock.patch("shotx.clipboard.wl_copy_available", return_value=True), \
             mock.patch("shotx.clipboard.subprocess.Popen") as popen:
            process = popen.return_value
            process.poll.return_value = None
            process.stdin = mock.Mock()
            ok, method = clipboard.copy_image(image)
        self.assertTrue(ok)
        self.assertEqual(method, "wl-copy")
        process.communicate.assert_not_called()
        process.stdin.write.assert_called_once()


if __name__ == "__main__":
    unittest.main()
