"""截图会话的有效性判定：屏幕重排/少授权时必须重建，而不是拿旧流硬套。"""

import unittest

from shotx.capture import CaptureService
from shotx.model import MonitorInfo, StreamInfo


def monitor(index, x, y, w=2560, h=1440, scale=1.0):
    return MonitorInfo(index=index, name=f"M{index}", x=x, y=y, width=w, height=h, scale=scale)


class SessionCoversTests(unittest.TestCase):
    def test_both_screens_covered(self):
        monitors = [monitor(0, 0, 0), monitor(1, 2560, 0, 1920, 1080, 1.25)]
        streams = [StreamInfo(1, 0, 0, 2560, 1440), StreamInfo(2, 2560, 0, 1920, 1080)]
        ok, covered, missing = CaptureService.session_covers(streams, monitors)
        self.assertTrue(ok)
        self.assertEqual(covered, {0, 1})
        self.assertEqual(missing, set())

    def test_single_stream_is_not_enough(self):
        """这就是用户遇到的：只授权了一块屏。"""
        monitors = [monitor(0, 0, 0), monitor(1, 2560, 0, 1920, 1080, 1.25)]
        streams = [StreamInfo(1, 2560, 0, 1920, 1080)]
        ok, covered, missing = CaptureService.session_covers(streams, monitors)
        self.assertFalse(ok)
        self.assertEqual(covered, {1})
        self.assertEqual(missing, {0})

    def test_reordered_screens_are_detected(self):
        """睡眠唤醒后屏幕挪了位置：旧流的坐标对不上现在的屏幕。"""
        monitors = [monitor(0, 0, 0), monitor(1, 0, 1440, 2560, 1440)]
        streams = [StreamInfo(1, 0, 0, 2560, 1440), StreamInfo(2, 2560, 0, 2560, 1440)]
        ok, _, _ = CaptureService.session_covers(streams, monitors)
        self.assertFalse(ok)

    def test_extra_stream_for_same_monitor_is_fine(self):
        # 同一个位置给了两条流（凑齐时偶尔会重复），只要位置都对得上就能用
        monitors = [monitor(0, 0, 0)]
        streams = [StreamInfo(1, 0, 0, 2560, 1440), StreamInfo(3, 0, 0, 2560, 1440)]
        ok, covered, missing = CaptureService.session_covers(streams, monitors)
        self.assertTrue(ok)
        self.assertEqual(covered, {0})

    def test_no_monitor_means_unusable(self):
        ok, covered, missing = CaptureService.session_covers([StreamInfo(1, 0, 0, 10, 10)], [])
        self.assertFalse(ok)
        self.assertEqual(missing, set())


if __name__ == "__main__":
    unittest.main()
