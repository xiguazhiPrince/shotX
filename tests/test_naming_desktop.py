import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from shotx import desktop, naming
from shotx.paths import Paths


class NamingTests(unittest.TestCase):
    def test_render_template(self):
        when = datetime(2026, 11, 30, 10, 47, 33)
        self.assertEqual(
            naming.render_template("ShotX_{date}_{time}", when=when),
            "ShotX_2026-11-30_10-47-33",
        )

    def test_render_seq_and_app(self):
        when = datetime(2026, 1, 2, 3, 4, 5)
        self.assertEqual(
            naming.render_template("ShotX_{date}_{time}_{seq}_{app}", when=when, seq=3, app="Firefox"),
            "ShotX_2026-01-02_03-04-05_03_Firefox",
        )

    def test_bad_template_falls_back(self):
        out = naming.render_template("ShotX_{nope}", when=datetime(2026, 5, 1, 1, 1, 1))
        self.assertTrue(out.startswith("ShotX_"))

    def test_unsafe_characters_removed(self):
        self.assertEqual(naming.sanitize("a/b:c*d"), "a-b-c-d")

    def test_unique_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            first = naming.unique_path(directory, "ShotX", ".png")
            first.touch()
            second = naming.unique_path(directory, "ShotX", ".png")
            self.assertEqual(second.name, "ShotX_2.png")

    def test_human_size(self):
        self.assertEqual(naming.human_size(900), "900 B")
        self.assertEqual(naming.human_size(1536), "1.5 KB")
        self.assertEqual(naming.human_size(5 * 1024 * 1024), "5 MB")

    def test_human_time(self):
        now = datetime.now()
        self.assertTrue(naming.human_time(now).startswith("今天"))


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        env = {
            "SHOTX_CONFIG_HOME": str(Path(self.tmp) / "config"),
            "SHOTX_CACHE_HOME": str(Path(self.tmp) / "cache"),
            "SHOTX_DATA_HOME": str(Path(self.tmp) / "data"),
            "XDG_CONFIG_HOME": str(Path(self.tmp) / "config"),
            "XDG_DATA_HOME": str(Path(self.tmp) / "data"),
        }
        self.env = mock.patch.dict(os.environ, env)
        self.env.start()
        self.paths = Paths()
        self.paths.ensure()

    def tearDown(self):
        self.env.stop()

    def test_desktop_entry_has_app_id_and_exec(self):
        text = desktop.desktop_entry_text(Path("/home/x/.local/bin/shotx"))
        self.assertIn("io.github.shotx.ShotX", text)
        self.assertIn('Exec="/home/x/.local/bin/shotx"', text)
        self.assertIn("Icon=io.github.shotx.ShotX", text)

    def test_install_desktop_entry_writes_file(self):
        path = desktop.install_desktop_entry(self.paths)
        self.assertTrue(path.exists())
        self.assertEqual(path.name, "io.github.shotx.ShotX.desktop")

    def test_autostart_toggle(self):
        self.assertFalse(desktop.autostart_enabled(self.paths))
        desktop.set_autostart(self.paths, True)
        self.assertTrue(desktop.autostart_enabled(self.paths))
        text = self.paths.autostart_file.read_text()
        self.assertIn("--daemon", text)
        self.assertIn("X-GNOME-Autostart-enabled=true", text)
        desktop.set_autostart(self.paths, False)
        self.assertFalse(desktop.autostart_enabled(self.paths))


class LauncherPathTests(unittest.TestCase):
    """系统级安装（deb / flatpak / snap）时启动器不能指到不存在的 ~/.local/bin。"""

    def test_prefers_which_when_no_known_prefix(self):
        with mock.patch("pathlib.Path.exists", return_value=False), mock.patch(
            "shotx.paths.shutil.which", return_value="/opt/shotx/bin/shotx"
        ):
            self.assertEqual(Paths().launcher_path(), Path("/opt/shotx/bin/shotx"))

    def test_falls_back_to_local_bin_last(self):
        with mock.patch("pathlib.Path.exists", return_value=False), mock.patch(
            "shotx.paths.shutil.which", return_value=None
        ):
            self.assertEqual(
                Paths().launcher_path(), Path.home() / ".local/bin/shotx"
            )


class X11IntegrationTests(unittest.TestCase):
    def test_x11_env_returns_auth_when_available(self):
        from shotx.x11 import x11_env

        env = x11_env()
        self.assertIsInstance(env, dict)
        if env.get("XAUTHORITY"):
            self.assertTrue(Path(env["XAUTHORITY"]).exists())

    def test_pin_command_uses_x11_and_state(self):
        from shotx.export import pin_command

        command, env = pin_command({
            "path": "/tmp/a.png", "x": 10, "y": 20, "scale": 0.5,
            "opacity": 1.0, "monitor": 1, "state": "/tmp/state.json",
        })
        self.assertEqual(env["GDK_BACKEND"], "x11")
        self.assertIn("-m", command)
        self.assertIn("shotx", command)
        self.assertIn("--state", command)
        self.assertIn("/tmp/state.json", command)


class GnomeShortcutFormatTests(unittest.TestCase):
    def test_gsettings_binding(self):
        from shotx.gnome_shortcuts import _to_gsettings, _path_for

        self.assertEqual(_to_gsettings("CTRL+ALT+a"), "<Control><Alt>a")
        self.assertEqual(_to_gsettings("CTRL+ALT+A"), "<Control><Alt>a")
        self.assertEqual(_to_gsettings("Print"), "Print")
        self.assertEqual(_to_gsettings(""), "")
        self.assertTrue(_path_for("capture.area").endswith("/shotx-capture-area/"))


if __name__ == "__main__":
    unittest.main()
