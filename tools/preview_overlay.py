"""开发用：不开 portal，用合成画面预览覆盖层和标注编辑器。

    PYTHONPATH=app python3 tools/preview_overlay.py

窗口会在几秒后自动关闭；用于快速发现布局/绘制错误。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gtk, GLib
from PIL import Image, ImageDraw

from shotx.capture import CaptureService
from shotx.config import ConfigStore
from shotx.model import MonitorFrame, Rect, StreamInfo
from shotx.overlay import OverlaySession
from shotx.paths import Paths
from shotx.ui.widgets import load_css


class PreviewApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="io.github.shotx.Preview")
        self.config = ConfigStore(Paths())
        self.config.load()
        self.sess = None

    def do_activate(self):
        load_css()
        monitors = CaptureService.list_monitors()
        frames = []
        for monitor in monitors:
            image = Image.new("RGBA", (monitor.width, monitor.height), (28, 38, 52, 255))
            draw = ImageDraw.Draw(image)
            draw.rectangle((100, 100, 900, 700), fill=(238, 240, 246, 255))
            draw.rectangle((140, 140, 600, 220), fill=(90, 130, 200, 255))
            frames.append(MonitorFrame(
                monitor=monitor,
                stream=StreamInfo(1, monitor.x, monitor.y, monitor.width, monitor.height, 1, monitor.index),
                image=image,
            ))
        def finish(image, monitor, region, action):
            print("FINISH", action, image.size, region, flush=True)
            self.quit()
        self.sess = OverlaySession(
            self, frames, on_finish=finish,
            on_opened=lambda: print("OPENED", flush=True),
            on_closed=lambda: print("CLOSED", flush=True),
        )
        self.sess.show(None)
        GLib.timeout_add(900, self.step_select)
        GLib.timeout_add(8000, self.quit)

    def step_select(self):
        window = self.sess.active_window()
        window._set_selection(Rect(160, 160, 520, 300))
        window._update_size_chip()
        window.toolbar.widget.set_visible(True)
        GLib.idle_add(window._reposition)
        GLib.timeout_add(600, self.step_edit)

    def step_edit(self):
        window = self.sess.active_window()
        window._enter_edit("pen")
        print("EDIT", window.mode, window.editor is not None, flush=True)
        GLib.timeout_add(700, self.step_annotate)

    def step_annotate(self):
        from shotx import annotate

        window = self.sess.active_window()
        window.editor.annotations.append(annotate.RectShape(Rect(20, 20, 200, 100), "#ff5f57", 6))
        window.editor.annotations.append(annotate.TextShape((240, 30), "按钮错位了", "#ff5f57", 22))
        window.editor.refresh_picture()
        window._update_status()
        print("ANNOT", len(window.editor.annotations), flush=True)
        GLib.timeout_add(700, lambda: (window._export("save"), False)[1])

    def quit(self):
        if self.sess is not None:
            self.sess.close()
        super().quit()


if __name__ == "__main__":
    PreviewApp().run([])
