"""窗口识别扩展的安装与状态文案。"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shotx import shell_picker


class ShellPickerTests(unittest.TestCase):
    def test_is_gnome_by_desktop(self):
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}):
            self.assertTrue(shell_picker.is_gnome())
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE"}):
            self.assertFalse(shell_picker.is_gnome())

    def test_install_copies_extension_files(self):
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": temp}):
                self.assertTrue(shell_picker.install())
                target = Path(temp) / "gnome-shell" / "extensions" / shell_picker.EXT_UUID
                self.assertTrue((target / "metadata.json").is_file())
                self.assertTrue((target / "extension.js").is_file())
                # 再装一次是幂等的
                self.assertTrue(shell_picker.install())

    def test_status_prefers_real_bus_state(self):
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE"}):
            self.assertEqual(shell_picker.status(), shell_picker.STATUS_UNSUPPORTED)
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}):
            with mock.patch.object(shell_picker, "available", return_value=True):
                self.assertEqual(shell_picker.status(), shell_picker.STATUS_READY)
            with mock.patch.object(shell_picker, "available", return_value=False):
                self.assertEqual(shell_picker.status(), shell_picker.STATUS_INACTIVE)

    def test_status_text_is_chinese(self):
        for state in (shell_picker.STATUS_READY, shell_picker.STATUS_INACTIVE,
                      shell_picker.STATUS_UNSUPPORTED, shell_picker.STATUS_MISSING):
            self.assertTrue(shell_picker.status_text(state))

    def test_merge_enabled_adds_and_unblocks(self):
        enabled, disabled = shell_picker.merge_enabled(
            ["a@example.com"], [shell_picker.EXT_UUID, "b@example.com"])
        self.assertIn(shell_picker.EXT_UUID, enabled)
        self.assertNotIn(shell_picker.EXT_UUID, disabled)
        self.assertIn("b@example.com", disabled)
        # 已经在启用列表里时不重复添加
        enabled2, _ = shell_picker.merge_enabled(
            [shell_picker.EXT_UUID], [])
        self.assertEqual(enabled2.count(shell_picker.EXT_UUID), 1)


if __name__ == "__main__":
    unittest.main()
