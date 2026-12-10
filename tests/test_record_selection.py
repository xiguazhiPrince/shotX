"""录制框选的取帧顺序：先系统截图，失败才退回共享屏幕。"""

import unittest

from shotx.capture import CaptureService


class SelectionFrameTests(unittest.TestCase):
    def setUp(self):
        self.service = CaptureService.__new__(CaptureService)
        self.screenshot_calls = []
        self.screencast_calls = []
        self.service.fallback_screenshot = self.screenshot_calls.append
        self.service.capture_monitors = self.screencast_calls.append

    def test_prefers_screenshot_portal(self):
        frames = [object()]
        got = []
        self.service.capture_selection_frames(lambda f, e: got.append((f, e)))
        self.assertEqual(len(self.screenshot_calls), 1)
        self.assertEqual(self.screencast_calls, [])
        self.screenshot_calls[0](frames, None)
        self.assertEqual(got, [(frames, None)])

    def test_falls_back_to_screencast(self):
        frames = [object()]
        got = []
        self.service.capture_selection_frames(lambda f, e: got.append((f, e)))
        self.screenshot_calls[0]([], "截图失败")
        self.assertEqual(len(self.screencast_calls), 1)
        self.screencast_calls[0](frames, None)
        self.assertEqual(got, [(frames, None)])


if __name__ == "__main__":
    unittest.main()
