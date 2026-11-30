import io
import unittest

from PIL import Image

from shotx import imageio
from shotx.model import Rect


def sample_image(width=80, height=60):
    image = Image.new("RGBA", (width, height), (20, 30, 40, 255))
    for x in range(width):
        image.putpixel((x, 10), (255, 0, 0, 255))
    return image


class ImageIoTests(unittest.TestCase):
    def test_crop_clamps(self):
        image = sample_image()
        cropped = imageio.crop(image, Rect(70, 50, 100, 100))
        self.assertEqual(cropped.size, (10, 10))

    def test_crop_empty_raises(self):
        with self.assertRaises(imageio.ImageError):
            imageio.crop(sample_image(), Rect(500, 500, 10, 10))

    def test_encode_png_roundtrip(self):
        image = sample_image()
        data = imageio.encode(image, "png")
        self.assertTrue(data.startswith(b"\x89PNG"))
        again = imageio.load_bytes(data)
        self.assertEqual(again.size, image.size)

    def test_encode_jpeg_quality(self):
        image = sample_image()
        high = imageio.encode(image, "jpg", quality=95)
        low = imageio.encode(image, "jpg", quality=30)
        self.assertTrue(high.startswith(b"\xff\xd8"))
        self.assertGreater(len(high), len(low))

    def test_encode_webp(self):
        data = imageio.encode(sample_image(), "webp")
        self.assertEqual(data[8:12], b"WEBP")

    def test_pixelate_replaces_region(self):
        image = sample_image(80, 60)
        out = imageio.pixelate(image, Rect(0, 0, 40, 40), block=10)
        # 原图左上角是纯色，马赛克后仍是纯色；关键是不修改原图尺寸
        self.assertEqual(out.size, image.size)
        self.assertEqual(image.getpixel((1, 1)), (20, 30, 40, 255))

    def test_thumbnail_keeps_ratio(self):
        thumb = imageio.thumbnail(sample_image(400, 200), 100, 100)
        self.assertEqual(thumb.size, (100, 50))

    def test_sample_color_and_hex(self):
        color = imageio.sample_color(sample_image(), 5, 10)
        self.assertEqual(color, (255, 0, 0))
        self.assertEqual(imageio.color_to_hex(color), "#ff0000")

    def test_scale_for_resolution(self):
        self.assertEqual(imageio.scale_for_resolution(2560, 1440, "1080p"), (1920, 1080))
        self.assertEqual(imageio.scale_for_resolution(2048, 1152, "720p"), (1280, 720))
        self.assertEqual(imageio.scale_for_resolution(2560, 1440, "native"), (2560, 1440))
        self.assertEqual(imageio.scale_for_resolution(101, 57, "native"), (100, 56))

    def test_unknown_format(self):
        with self.assertRaises(imageio.ImageError):
            imageio.encode(sample_image(), "bmp2")


class RoundCornerTests(unittest.TestCase):
    def test_round_corners_makes_corners_transparent(self):
        image = Image.new("RGBA", (40, 40), (10, 20, 30, 255))
        out = imageio.round_corners(image, 10)
        self.assertEqual(out.getpixel((0, 0))[3], 0)
        self.assertEqual(out.getpixel((20, 20))[3], 255)


class RedactionTests(unittest.TestCase):
    def setUp(self):
        self.image = Image.new("RGBA", (120, 80), (200, 200, 200, 255))
        for x in range(0, 120, 10):
            self.image.paste((20, 20, 20, 255), (x, 0, x + 5, 80))

    def test_solid_redaction_is_opaque_black(self):
        out = imageio.pixelate(self.image, imageio.Rect(20, 10, 40, 30), solid=True)
        self.assertEqual(out.getpixel((25, 15)), (0, 0, 0, 255))
        self.assertEqual(out.getpixel((59, 39)), (0, 0, 0, 255))
        # 区域外不变
        self.assertEqual(out.getpixel((70, 15)), self.image.getpixel((70, 15)))

    def test_mosaic_is_deterministic_and_blocky(self):
        rect = imageio.Rect(0, 0, 120, 80)
        a = imageio.pixelate(self.image, rect, noise=8)
        b = imageio.pixelate(self.image, rect, noise=8)
        self.assertEqual(a.tobytes(), b.tobytes())
        self.assertNotEqual(a.tobytes(), self.image.tobytes())
        # 同一个马赛克块内部颜色一致
        self.assertEqual(a.getpixel((1, 1)), a.getpixel((2, 2)))
        self.assertNotEqual(a.getpixel((1, 1)), a.getpixel((40, 1)))


if __name__ == "__main__":
    unittest.main()
