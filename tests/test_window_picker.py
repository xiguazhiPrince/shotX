"""窗口识别 D-Bus 客户端的解析与降级。"""

import unittest

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib

from shotx.overlay.picker import WindowPicker


class FakeReply:
    def __init__(self, values):
        self.values = values

    def unpack(self):
        return self.values


class FakeBus:
    def __init__(self, reply=None, error=None):
        self.reply = reply
        self.error = error
        self.calls = 0

    def call(self, _dest, _path, _iface, _method, _params, _reply_type,
             _flags, _timeout, _cancellable, callback):
        self.calls += 1
        callback(self, None)

    def call_finish(self, _result):
        if self.error is not None:
            raise self.error
        return FakeReply(self.reply)


class WindowPickerTests(unittest.TestCase):
    def test_parses_window_rect_and_app(self):
        picker = WindowPicker()
        picker._bus = FakeBus((100, 200, 300, 400, "firefox", "测试页"))
        got = []
        picker.query(10, 20, lambda rect, app, title: got.append((rect, app, title)))
        self.assertEqual(len(got), 1)
        rect, app, title = got[0]
        self.assertEqual((rect.x, rect.y, rect.width, rect.height), (100, 200, 300, 400))
        self.assertEqual(app, "firefox")
        self.assertEqual(title, "测试页")

    def test_empty_rect_means_no_window(self):
        picker = WindowPicker()
        picker._bus = FakeBus((0, 0, 0, 0, "", ""))
        got = []
        picker.query(10, 20, lambda rect, app, title: got.append((rect, app, title)))
        self.assertEqual(got, [(None, "", "")])

    def test_disables_after_repeated_service_errors(self):
        picker = WindowPicker()
        error = GLib.Error.new_literal(
            Gio.dbus_error_quark(), "no extension", Gio.DBusError.SERVICE_UNKNOWN)
        bus = FakeBus(error=error)
        picker._bus = bus
        for _ in range(3):
            picker.query(10, 20, lambda rect, app, title: None)
        self.assertTrue(picker._disabled)
        calls = bus.calls
        picker.query(10, 20, lambda rect, app, title: None)
        self.assertEqual(bus.calls, calls)


if __name__ == "__main__":
    unittest.main()
