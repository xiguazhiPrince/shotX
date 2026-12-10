"""延时截图：等待期间再按快捷键不能叠出两次截图。"""

import unittest
from types import SimpleNamespace

from shotx import app as app_module


class FakeApp:
    """只借 ShotXApp 的两个方法，避开 Gtk.Application 的初始化。"""

    start_capture = app_module.ShotXApp.start_capture
    _hide_delay_notice = app_module.ShotXApp._hide_delay_notice
    _grab_after_delay = app_module.ShotXApp._grab_after_delay

    def __init__(self, delay: int) -> None:
        self.capture = SimpleNamespace(capture_window=lambda callback: None)
        self.config = SimpleNamespace(
            config=SimpleNamespace(capture=SimpleNamespace(delay_seconds=delay)),
            save=lambda: None,
        )
        self._delay_source = 0
        self.window = None
        self.grabbed = []
        self.notices = []
        self.withdrawals = []
        self.toast = lambda *args, **kwargs: None
        self.notify = lambda title, body="", notification_id=None: self.notices.append(
            (title, body, notification_id))
        self.withdraw_notification = self.withdrawals.append
        self._grab_monitors = lambda mode="screen": self.grabbed.append(mode) or True


class DelayCaptureTests(unittest.TestCase):
    def setUp(self):
        self._original_timeout = app_module.GLib.timeout_add
        self.scheduled = []
        self._next_id = 0
        app_module.GLib.timeout_add = self._schedule

    def tearDown(self):
        app_module.GLib.timeout_add = self._original_timeout

    def _schedule(self, delay_ms, callback, *args):
        self.scheduled.append((delay_ms, callback, args))
        self._next_id += 1
        return self._next_id

    def test_second_press_during_delay_is_ignored(self):
        app = FakeApp(3)
        app.start_capture("area")
        app.start_capture("area")
        self.assertEqual(len(self.scheduled), 1)
        self.assertEqual(app._delay_source, 1)
        self.assertEqual(app.grabbed, [])

    def test_notice_is_withdrawn_before_grabbing(self):
        app = FakeApp(3)
        app.start_capture("area")
        self.assertEqual(app.notices, [("3 秒后截图", "请把要截的画面切到前台",
                                        app_module.DELAY_NOTIFICATION_ID)])
        delay_ms, hide, hide_args = self.scheduled.pop(0)
        self.assertEqual(delay_ms, 3000 - app_module.NOTICE_FADE_MS)
        self.assertFalse(hide(*hide_args))
        self.assertEqual(app.withdrawals, [app_module.DELAY_NOTIFICATION_ID])
        self.assertEqual(app.grabbed, [])
        fade_ms, grab, grab_args = self.scheduled.pop(0)
        self.assertEqual(fade_ms, app_module.NOTICE_FADE_MS)
        self.assertFalse(grab(*grab_args))
        self.assertEqual(app._delay_source, 0)
        self.assertEqual(app.grabbed, ["area"])

    def test_zero_delay_grabs_immediately(self):
        app = FakeApp(0)
        app.start_capture("area")
        self.assertEqual(self.scheduled, [])
        self.assertEqual(app.grabbed, ["area"])


if __name__ == "__main__":
    unittest.main()
