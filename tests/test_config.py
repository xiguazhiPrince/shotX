import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shotx import config as cfgmod
from shotx.paths import Paths


def make_paths(tmp: str) -> Paths:
    env = {
        "SHOTX_CONFIG_HOME": str(Path(tmp) / "config"),
        "SHOTX_CACHE_HOME": str(Path(tmp) / "cache"),
        "SHOTX_DATA_HOME": str(Path(tmp) / "data"),
        "XDG_CONFIG_HOME": str(Path(tmp) / "config"),
        "XDG_DATA_HOME": str(Path(tmp) / "data"),
    }
    with mock.patch.dict(os.environ, env):
        return Paths()


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.paths = make_paths(self.tmp)
        self.paths.ensure()
        self.store = cfgmod.ConfigStore(self.paths)

    def test_first_run_creates_file_with_defaults(self):
        cfg = self.store.load()
        self.assertTrue(self.paths.config_file.exists())
        self.assertEqual(cfg.general.start_minimized, True)
        self.assertEqual(cfg.capture.format, "png")
        self.assertEqual(cfg.hotkeys.bindings["capture.area"], "CTRL+ALT+a")

    def test_roundtrip_preserves_values_and_unknown_sections(self):
        cfg = self.store.load()
        cfg.capture.after_pin = True
        cfg.record.fps = 30
        cfg.hotkeys.bindings["record"] = "CTRL+ALT+SHIFT+r"
        cfg.extra["my_section"] = {"answer": 42, "text": "你好"}
        self.store.save()

        reloaded = cfgmod.ConfigStore(self.paths)
        loaded = reloaded.load()
        self.assertTrue(loaded.capture.after_pin)
        self.assertEqual(loaded.record.fps, 30)
        self.assertEqual(loaded.hotkeys.bindings["record"], "CTRL+ALT+SHIFT+r")
        self.assertEqual(loaded.extra["my_section"]["answer"], 42)
        self.assertEqual(loaded.extra["my_section"]["text"], "你好")

    def test_invalid_enum_values_fall_back(self):
        cfg = cfgmod.config_from_dict({
            "capture": {"format": "tiff"},
            "record": {"resolution": "4k", "fps": 24},
        })
        self.assertEqual(cfg.capture.format, "png")
        self.assertEqual(cfg.record.resolution, "1080p")
        self.assertEqual(cfg.record.fps, 60)

    def test_missing_hotkey_actions_are_filled(self):
        cfg = cfgmod.config_from_dict({"hotkeys": {"bindings": {"capture.area": "CTRL+ALT+x"}}})
        self.assertEqual(cfg.hotkeys.bindings["capture.area"], "CTRL+ALT+x")
        for action in cfgmod.HOTKEY_ACTIONS:
            self.assertIn(action, cfg.hotkeys.bindings)

    def test_broken_toml_is_backed_up(self):
        self.paths.config_file.write_text("this is not toml [[[", encoding="utf-8")
        cfg = self.store.load()
        self.assertEqual(cfg.capture.format, "png")
        self.assertTrue(self.paths.config_file.with_suffix(".toml.broken").exists())

    def test_listener_notified_on_save(self):
        seen = []
        self.store.load()
        self.store.subscribe(lambda cfg: seen.append(cfg.capture.format))
        self.store.config.capture.format = "webp"
        self.store.save()
        self.assertEqual(seen, ["webp"])

    def test_binding_normalization_and_display(self):
        self.assertEqual(cfgmod._normalize_binding("ctrl+alt+a"), "CTRL+ALT+a")
        self.assertEqual(cfgmod.format_binding("CTRL+ALT+a"), "Ctrl + Alt + A")
        self.assertEqual(cfgmod.format_binding(""), "未绑定")

    def test_save_dir_expands_user(self):
        self.store.load()
        self.store.config.capture.save_dir = "~/图片/ShotX"
        self.assertEqual(str(self.store.config.save_dir(self.paths)).startswith("/"), True)


class TriggerConversionTests(unittest.TestCase):
    def test_portal_trigger_to_config(self):
        self.assertEqual(cfgmod.from_portal_trigger("Press <Control><Alt>a"), "CTRL+ALT+a")
        self.assertEqual(cfgmod.from_portal_trigger("CTRL+ALT+A"), "CTRL+ALT+A")
        self.assertEqual(cfgmod.from_portal_trigger("Print"), "Print")
        self.assertEqual(cfgmod.from_portal_trigger(""), "")

    def test_chinese_locale_prefix_is_stripped(self):
        """中文界面下 portal 返回「按 <Control><Alt>a」。

        早期版本只剥英文的 "Press "，"按" 被当成键名的一部分写进配置，
        得到 GTK 解析不了的 "按CTRL+ALT+a"，绑了等于没绑。
        """
        self.assertEqual(cfgmod.from_portal_trigger("按 <Control><Alt>a"), "CTRL+ALT+a")
        self.assertEqual(cfgmod.from_portal_trigger("按 <Control><Alt>r"), "CTRL+ALT+r")
        self.assertEqual(cfgmod.from_portal_trigger("按 Print"), "Print")
        # 已经被写坏的历史配置也要能救回来
        self.assertEqual(cfgmod.from_portal_trigger("按CTRL+ALT+a"), "CTRL+ALT+a")

    def test_config_to_portal_trigger(self):
        self.assertEqual(cfgmod.to_portal_trigger("CTRL+ALT+a"), "<Control><Alt>a")
        # 大小写不敏感：portal 那边统一小写更稳
        self.assertEqual(cfgmod.to_portal_trigger("CTRL+ALT+A"), "<Control><Alt>a")
        self.assertEqual(cfgmod.to_portal_trigger("Print"), "Print")
        self.assertEqual(cfgmod.to_portal_trigger("LOGO+SHIFT+s"), "<Shift><Super>s")
        self.assertEqual(cfgmod.to_portal_trigger(""), "")

    def test_unparsable_binding_is_rejected(self):
        """界面文案混进键位时必须返回空串——不能让坏字符串流到桌面那边。"""
        self.assertEqual(cfgmod.to_portal_trigger("按CTRL+ALT+a"), "")
        self.assertEqual(cfgmod.to_portal_trigger("按 Ctrl + Alt + A"), "")
        self.assertEqual(cfgmod.from_portal_trigger("按 Ctrl + Alt + A"), "CTRL+ALT+A")
        self.assertEqual(cfgmod.to_portal_trigger("CTRL+CTRL+a"), "<Control>a")
        self.assertEqual(cfgmod.from_portal_trigger("随便一段中文"), "")

    def test_roundtrip_is_stable(self):
        for binding in ("CTRL+ALT+a", "CTRL+ALT+SHIFT+r", "Print", "F5", "LOGO+s"):
            with self.subTest(binding=binding):
                portal = cfgmod.to_portal_trigger(binding)
                self.assertTrue(portal)
                self.assertEqual(cfgmod.from_portal_trigger(portal).upper(),
                                 binding.upper())


class HotkeyRepairTests(unittest.TestCase):
    """坏掉的键位在加载时就要被治好，不能等绑定时才发现。"""

    def test_localized_garbage_is_replaced_by_default(self):
        cfg = cfgmod.config_from_dict({"hotkeys": {"bindings": {"capture.area": "随便一段中文"}}})
        self.assertEqual(cfg.hotkeys.bindings["capture.area"],
                         cfgmod.DEFAULT_BINDINGS["capture.area"])

    def test_polluted_binding_is_cleaned(self):
        cfg = cfgmod.config_from_dict(
            {"hotkeys": {"bindings": {"capture.area": "按CTRL+ALT+a"}}})
        self.assertEqual(cfg.hotkeys.bindings["capture.area"], "CTRL+ALT+a")

    def test_empty_binding_means_disabled(self):
        cfg = cfgmod.config_from_dict({"hotkeys": {"bindings": {"pin": ""}}})
        self.assertEqual(cfg.hotkeys.bindings["pin"], "")

    def test_auto_bind_defaults_to_true(self):
        cfg = cfgmod.config_from_dict({})
        self.assertTrue(cfg.hotkeys.auto_bind)
        self.assertEqual(cfg.hotkeys.last_error, "")


class ThemeConfigTests(unittest.TestCase):
    def test_theme_default_and_roundtrip(self):
        tmp = tempfile.mkdtemp()
        paths = make_paths(tmp)
        store = cfgmod.ConfigStore(paths)
        config = store.load()
        self.assertEqual(config.ui.theme, "dark")
        config.ui.theme = "light"
        store.save()
        again = cfgmod.ConfigStore(paths)
        self.assertEqual(again.load().ui.theme, "light")


if __name__ == "__main__":
    unittest.main()
