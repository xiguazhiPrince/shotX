import unittest

from PIL import Image

from shotx.annotate import (
    Arrow,
    EllipseShape,
    Highlight,
    Mosaic,
    PenStroke,
    RectShape,
    TextShape,
    render,
)
from shotx.model import Rect


def blank(width=120, height=90, color=(20, 30, 40, 255)):
    return Image.new("RGBA", (width, height), color)


class AnnotateTests(unittest.TestCase):
    def test_no_annotations_returns_copy(self):
        base = blank()
        out = render(base, [])
        self.assertEqual(out.size, base.size)
        self.assertEqual(out.getpixel((0, 0)), (20, 30, 40, 255))

    def test_pen_stroke_changes_pixels(self):
        out = render(blank(), [PenStroke([(10, 10), (100, 10)], "#ff0000", 4)])
        self.assertEqual(out.getpixel((50, 10))[:3], (255, 0, 0))

    def test_arrow_head_is_filled(self):
        out = render(blank(), [Arrow((10, 45), (110, 45), "#00ff00", 4)])
        self.assertEqual(out.getpixel((100, 45))[:3], (0, 255, 0))

    def test_rect_outline(self):
        out = render(blank(), [RectShape(Rect(10, 10, 60, 40), "#0000ff", 3)])
        self.assertEqual(out.getpixel((10, 10))[:3], (0, 0, 255))
        self.assertEqual(out.getpixel((40, 30))[:3], (20, 30, 40))

    def test_ellipse_outline(self):
        out = render(blank(), [EllipseShape(Rect(20, 15, 50, 50), "#ffffff", 2)])
        self.assertEqual(out.getpixel((45, 15))[:3], (255, 255, 255))

    def test_highlight_is_translucent(self):
        out = render(blank(), [Highlight(Rect(10, 10, 40, 40), "#ffff00", 0.5)])
        r, g, b, a = out.getpixel((30, 30))
        self.assertGreater(r, 20)
        self.assertGreater(g, 30)
        self.assertEqual(a, 255)

    def test_mosaic_pixelates(self):
        base = blank(120, 90, (0, 0, 0, 255))
        base.paste((255, 0, 0, 255), (0, 0, 60, 45))
        out = render(base, [Mosaic(Rect(0, 0, 60, 45), block=10)])
        # 区域中心色仍是红色系，但边界被平均化
        self.assertGreater(out.getpixel((50, 40))[0], 0)
        self.assertNotEqual(out.getpixel((1, 1)), (20, 30, 40, 255))

    def test_text_draws_bubble(self):
        out = render(blank(300, 120), [TextShape((10, 10), "这里填错了", "#ff0000", 20)])
        # 气泡内部一定不是底色
        self.assertNotEqual(out.getpixel((30, 25)), (20, 30, 40, 255))

    def test_render_does_not_modify_base(self):
        base = blank()
        render(base, [RectShape(Rect(10, 10, 30, 30), "#ffffff", 2)])
        self.assertEqual(base.getpixel((10, 10)), (20, 30, 40, 255))


class RedactionOrderTests(unittest.TestCase):
    def test_later_solid_redaction_covers_earlier_text(self):
        from PIL import Image as PILImage

        base = PILImage.new("RGBA", (200, 80), (255, 255, 255, 255))
        text = TextShape((20, 20), "SECRET", "#000000", 24)
        redact = Mosaic(Rect(10, 10, 120, 50), solid=True)
        out = render(base, [text, redact])
        self.assertEqual(out.getpixel((40, 30)), (0, 0, 0, 255))


class RedactionColorTests(unittest.TestCase):
    def test_solid_redaction_uses_selected_color(self):
        base = blank(60, 40, (255, 255, 255, 255))
        out = render(base, [Mosaic(Rect(5, 5, 20, 20), solid=True, color="#ff0000")])
        self.assertEqual(out.getpixel((10, 10)), (255, 0, 0, 255))


if __name__ == "__main__":
    unittest.main()
