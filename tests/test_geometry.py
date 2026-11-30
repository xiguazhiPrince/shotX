import unittest

from shotx.geometry import (
    cursor_grab_zone,
    find_monitor_for_point,
    match_streams,
    place_chip,
    place_toolbar,
    resize_rect,
    snap_rect,
)
from shotx.model import MonitorInfo, Rect, StreamInfo


def monitor(index, x, y, w=1000, h=800, scale=1.0):
    return MonitorInfo(index=index, name=f"M{index}", x=x, y=y, width=w, height=h, scale=scale)


class GeometryTests(unittest.TestCase):
    def test_match_streams_by_position(self):
        monitors = [monitor(0, 0, 0), monitor(1, 1000, 0, 800, 800, 1.25)]
        streams = [StreamInfo(11, 1000, 0, 1000, 800), StreamInfo(10, 0, 0, 1000, 800)]
        matched = match_streams(monitors, streams)
        self.assertEqual([s.monitor_index for s in matched], [0, 1])
        self.assertEqual(matched[0].node_id, 10)

    def test_match_streams_without_position_uses_order(self):
        monitors = [monitor(0, 0, 0), monitor(1, 1000, 0)]
        streams = [StreamInfo(10, -1, -1, 500, 500), StreamInfo(11, -1, -1, 500, 500)]
        matched = match_streams(monitors, streams)
        self.assertEqual([s.monitor_index for s in matched], [0, 1])

    def test_match_streams_does_not_reuse_monitor(self):
        monitors = [monitor(0, 0, 0)]
        streams = [StreamInfo(10, 0, 0, 100, 100), StreamInfo(11, 0, 0, 100, 100)]
        matched = match_streams(monitors, streams)
        self.assertEqual(matched[0].monitor_index, 0)
        self.assertIsNone(matched[1].monitor_index)

    def test_scale_mapping_for_fractional_display(self):
        mon = monitor(1, 2560, 0, 2048, 1152, 1.25)
        frame = type("F", (), {"pixel_scale": 2560 / 2048})()
        # 屏内逻辑 100,100,400,300 → 像素 125,125,500,375
        from shotx.model import MonitorFrame, StreamInfo as SI

        class Img:
            pass

        mf = MonitorFrame(monitor=mon, stream=SI(1, 2560, 0, 2560, 1440), image=Img())
        crop = mf.crop_from_local(Rect(100, 100, 400, 300))
        self.assertEqual(crop.to_tuple(), (125, 125, 500, 375))

    def test_snap_rect_to_screen_edge(self):
        bounds = Rect(0, 0, 1000, 800)
        rect, sx, sy = snap_rect(Rect(994, 100, 200, 200), bounds, threshold=8)
        self.assertTrue(sx)
        self.assertEqual(rect.right, 1000)
        self.assertFalse(sy)

    def test_cursor_grab_zone(self):
        rect = Rect(100, 100, 200, 100)
        self.assertEqual(cursor_grab_zone(100, 100, rect), "nw")
        self.assertEqual(cursor_grab_zone(300, 200, rect), "se")
        self.assertEqual(cursor_grab_zone(200, 150, rect), "move")
        self.assertEqual(cursor_grab_zone(50, 50, rect), "new")
        self.assertEqual(cursor_grab_zone(200, 100, rect), "n")

    def test_resize_rect(self):
        rect = Rect(100, 100, 200, 100)
        self.assertEqual(resize_rect(rect, "se", 50, 20).to_tuple(), (100, 100, 250, 120))
        self.assertEqual(resize_rect(rect, "nw", 20, 10).to_tuple(), (120, 110, 180, 90))

    def test_resize_rect_keeps_shape(self):
        rect = Rect(0, 0, 200, 100)
        out = resize_rect(rect, "se", 100, 0, keep_aspect=True)
        self.assertEqual(out.width / out.height, 2.0)

    def test_place_toolbar_flips_above(self):
        bounds = Rect(0, 0, 800, 600)
        x, y = place_toolbar(Rect(100, 400, 200, 150), (300, 40), bounds)
        self.assertLess(y, 400)

    def test_place_toolbar_clamps(self):
        bounds = Rect(0, 0, 800, 600)
        x, y = place_toolbar(Rect(0, 0, 100, 100), (300, 40), bounds)
        self.assertGreaterEqual(x, 12)
        self.assertGreaterEqual(y, 12)

    def test_place_chip(self):
        bounds = Rect(0, 0, 800, 600)
        x, y = place_chip(Rect(100, 100, 300, 200), (120, 24), bounds)
        self.assertLess(y, 100)

    def test_find_monitor_for_point(self):
        monitors = [monitor(0, 0, 0), monitor(1, 2560, 0, 2048, 1152, 1.25)]
        self.assertEqual(find_monitor_for_point(monitors, 3000, 100).index, 1)
        self.assertEqual(find_monitor_for_point(monitors, 300, 100).index, 0)
        self.assertEqual(find_monitor_for_point(monitors, 2500, 10).index, 1)


class MonitorFrameCropTests(unittest.TestCase):
    def test_crop_uses_actual_image_size_not_stream_metadata(self):
        from types import SimpleNamespace
        from shotx.model import MonitorFrame, MonitorInfo, StreamInfo, Rect

        monitor = MonitorInfo(index=1, name="eDP-1", x=2560, y=0, width=2048, height=1152, scale=1.25)
        stream = StreamInfo(node_id=1, x=2560, y=0, width=2048, height=1152)
        frame = MonitorFrame(monitor, stream, SimpleNamespace(width=2560, height=1440))
        self.assertAlmostEqual(frame.pixel_scale, 1.25)
        crop = frame.crop_from_local(Rect(100, 50, 400, 300))
        self.assertEqual((crop.x, crop.y, crop.width, crop.height), (125, 62, 500, 375))

    def test_crop_when_image_matches_stream(self):
        from types import SimpleNamespace
        from shotx.model import MonitorFrame, MonitorInfo, StreamInfo, Rect

        monitor = MonitorInfo(index=0, name="DP-1", x=0, y=0, width=2560, height=1440)
        stream = StreamInfo(node_id=1, x=0, y=0, width=2560, height=1440)
        frame = MonitorFrame(monitor, stream, SimpleNamespace(width=2560, height=1440))
        crop = frame.crop_from_local(Rect(10, 20, 300, 200))
        self.assertEqual((crop.x, crop.y, crop.width, crop.height), (10, 20, 300, 200))


if __name__ == "__main__":
    unittest.main()
