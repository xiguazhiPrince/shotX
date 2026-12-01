import unittest

from shotx.model import MonitorInfo, Rect
from shotx.record_pipeline import (
    Crop,
    audio_sources,
    build_description,
    compute_crop,
    quote_path,
    target_size,
)


def monitor(width=1000, height=1000):
    return MonitorInfo(index=0, name="M", x=0, y=0, width=width, height=height)


class CropTests(unittest.TestCase):
    def test_full_monitor_is_recognized(self):
        crop = compute_crop(Rect(0, 0, 1000, 1000), monitor(), (2000, 2000))
        self.assertTrue(crop.is_full(2000, 2000))
        self.assertEqual((crop.left, crop.top, crop.width, crop.height), (0, 0, 2000, 2000))

    def test_region_scaled_to_stream_pixels(self):
        crop = compute_crop(Rect(100, 50, 300, 200), monitor(), (2000, 2000))
        self.assertEqual((crop.left, crop.top, crop.width, crop.height), (200, 100, 600, 400))

    def test_fractional_scale_and_even_values(self):
        crop = compute_crop(Rect(101, 51, 301, 201), monitor(2048, 1152), (2560, 1440))
        self.assertEqual(crop.left % 2, 0)
        self.assertEqual(crop.top % 2, 0)
        self.assertEqual(crop.width % 2, 0)
        self.assertEqual(crop.height % 2, 0)
        self.assertGreater(crop.width, 300)

    def test_region_clamped_to_stream(self):
        crop = compute_crop(Rect(900, 900, 500, 500), monitor(), (2000, 2000))
        self.assertLessEqual(crop.left + crop.width, 2000)
        self.assertLessEqual(crop.top + crop.height, 2000)

    def test_empty_region_raises(self):
        with self.assertRaises(ValueError):
            compute_crop(Rect(0, 0, 0, 0), monitor(), (1000, 1000))

    def test_invalid_stream_raises(self):
        with self.assertRaises(ValueError):
            compute_crop(Rect(0, 0, 10, 10), monitor(), (0, 0))

    def test_target_size(self):
        crop = Crop(0, 0, 2560, 1440)
        self.assertEqual(target_size(crop, "1080p"), (1920, 1080))
        self.assertEqual(target_size(crop, "720p"), (1280, 720))
        self.assertEqual(target_size(crop, "native"), (2560, 1440))


class DescriptionTests(unittest.TestCase):
    def build(self, sources=None, crop=None, path="/tmp/out.mkv"):
        return build_description(
            fd=12, node_id=34, stream_size=(2560, 1440),
            crop=crop or Crop(0, 0, 2560, 1440), target=(1920, 1080),
            output_path=path, fps=60, bitrate_kbps=8000, sources=sources or [],
        )

    def test_video_only_uses_matroska(self):
        desc = self.build()
        self.assertIn("matroskamux", desc)
        self.assertNotIn("mp4mux", desc)
        self.assertNotIn("h264parse", desc)
        self.assertIn("pipewiresrc name=src fd=12 path=34", desc)
        self.assertIn("width=1920,height=1080", desc)
        self.assertIn("framerate=60/1", desc)
        self.assertIn("x264enc", desc)
        self.assertIn('filesink location="/tmp/out.mkv"', desc)

    def test_crop_only_when_needed(self):
        desc = self.build(crop=Crop(0, 0, 2560, 1440))
        self.assertNotIn("videocrop", desc)
        desc = self.build(crop=Crop(200, 100, 600, 400))
        self.assertIn("videocrop left=200", desc)
        self.assertIn("right=1760", desc)
        self.assertIn("top=100", desc)
        self.assertIn("bottom=940", desc)

    def test_mic_source(self):
        sources = audio_sources(mic=True, system_audio=False)
        desc = self.build(sources=sources)
        self.assertIn("@DEFAULT_SOURCE@", desc)
        self.assertIn("avenc_aac", desc)
        self.assertIn("! mux.", desc)
        self.assertNotIn("audiomixer", desc)

    def test_two_sources_use_mixer(self):
        sources = audio_sources(mic=True, system_audio=True)
        desc = self.build(sources=sources)
        self.assertIn("audiomixer name=amix", desc)
        self.assertIn("amix.sink_0", desc)
        self.assertIn("amix.sink_1", desc)
        self.assertIn("@DEFAULT_MONITOR@", desc)

    def test_path_with_spaces_is_quoted(self):
        desc = self.build(path="/home/x/My Pictures/a b.mkv")
        self.assertIn('location="/home/x/My Pictures/a b.mkv"', desc)
        self.assertEqual(quote_path('a"b'), '"a\\"b"')

    def test_missing_fd_raises(self):
        with self.assertRaises(ValueError):
            build_description(fd=None, node_id=1, stream_size=(10, 10),
                              crop=Crop(0, 0, 10, 10), target=(10, 10),
                              output_path="/tmp/x.mkv", fps=30, bitrate_kbps=1000, sources=[])

    def test_bad_node_raises(self):
        with self.assertRaises(ValueError):
            build_description(fd=1, node_id=-1, stream_size=(10, 10),
                              crop=Crop(0, 0, 10, 10), target=(10, 10),
                              output_path="/tmp/x.mkv", fps=30, bitrate_kbps=1000, sources=[])

    def test_bad_fps_raises(self):
        with self.assertRaises(ValueError):
            build_description(fd=1, node_id=1, stream_size=(10, 10),
                              crop=Crop(0, 0, 10, 10), target=(10, 10),
                              output_path="/tmp/x.mkv", fps=0, bitrate_kbps=1000, sources=[])


class ContentCropTests(unittest.TestCase):
    def test_crops_window_inside_canvas(self):
        from PIL import Image

        from shotx.record_pipeline import content_crop

        canvas = Image.new("RGB", (1536, 864), (0, 0, 0))
        canvas.paste(Image.new("RGB", (1180, 760), (240, 240, 240)), (13, 12))
        crop = content_crop(canvas)
        self.assertIsNotNone(crop)
        left, top, width, height = crop
        self.assertLessEqual(left, 13)
        self.assertLessEqual(top, 12)
        self.assertGreaterEqual(width, 1180)
        self.assertGreaterEqual(height, 760)

    def test_cursor_in_black_area_does_not_inflate_crop(self):
        from PIL import Image, ImageDraw

        from shotx.record_pipeline import content_crop

        # 复现 12:15 那次：2560x1440 画布，窗口 1136x679 在左上角，
        # 鼠标指针落在右下黑区里。按外接框算会一直裁到指针，按密度算不会。
        canvas = Image.new("RGB", (2560, 1440), (0, 0, 0))
        canvas.paste(Image.new("RGB", (1136, 679), (245, 245, 247)), (0, 0))
        ImageDraw.Draw(canvas).polygon(
            [(1049, 841), (1049, 861), (1064, 856), (1056, 850)], fill=(255, 255, 255)
        )
        crop = content_crop(canvas)
        self.assertIsNotNone(crop)
        _left, _top, width, height = crop
        self.assertLessEqual(width, 1140)
        self.assertLessEqual(height, 684)

    def test_full_canvas_is_not_cropped(self):
        from PIL import Image

        from shotx.record_pipeline import content_crop

        self.assertIsNone(content_crop(Image.new("RGB", (1536, 864), (240, 240, 240))))

    def test_all_black_is_not_cropped(self):
        from PIL import Image

        from shotx.record_pipeline import content_crop

        self.assertIsNone(content_crop(Image.new("RGB", (1536, 864), (0, 0, 0))))

    def test_pipeline_does_not_add_borders(self):
        desc = build_description(
            fd=5, node_id=7, stream_size=(3072, 1728), crop=Crop(10, 10, 1184, 764),
            target=(1184, 764), output_path="/tmp/x.mkv", fps=60, bitrate_kbps=8000,
            sources=[],
        )
        self.assertIn("videoscale add-borders=false", desc)
        self.assertIn("pixel-aspect-ratio=1/1", desc)
        self.assertIn("videocrop left=10 right=1878 top=10 bottom=954", desc)


if __name__ == "__main__":
    unittest.main()
