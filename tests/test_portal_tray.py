import re
import unittest

from gi.repository import GLib

from shotx.portal.bus import PortalBus, as_params, new_token, tuple_variant, vardict
from shotx.portal.bus import PortalResult
from shotx.portal.screencast import (
    CURSOR_EMBEDDED,
    CURSOR_HIDDEN,
    PERSIST_PERSISTENT,
    SOURCE_WINDOW,
    parse_streams,
    select_sources_variant,
)
from shotx.portal.screenshot import screenshot_options
from shotx.portal.shortcuts import ShortcutPortal, parse_bound, shortcuts_variant
from shotx.tray import _icon_pixmap, _pixmap_variant, _tooltip_variant


class VariantTests(unittest.TestCase):
    def test_tuple_variant_builds_correct_signature(self):
        value = tuple_variant(GLib.Variant("s", "a"), vardict({"x": GLib.Variant("u", 1)}))
        self.assertEqual(value.get_type_string(), "(sa{sv})")
        self.assertEqual(value.unpack(), ("a", {"x": 1}))

    def test_as_params_wraps_vardict(self):
        wrapped = as_params(vardict({"x": GLib.Variant("u", 1)}))
        self.assertEqual(wrapped.get_type_string(), "(a{sv})")
        already = GLib.Variant("(s)", ("x",))
        self.assertIs(as_params(already), already)
        self.assertIsNone(as_params(None))

    def test_screenshot_options(self):
        options = screenshot_options("tok", interactive=False, modal=True).unpack()
        self.assertEqual(options["handle_token"], "tok")
        self.assertFalse(options["interactive"])
        self.assertTrue(options["modal"])

    def test_select_sources_variant(self):
        options = select_sources_variant("t", SOURCE_WINDOW, False,
                                         CURSOR_HIDDEN, PERSIST_PERSISTENT, "restore").unpack()
        self.assertEqual(options["types"], SOURCE_WINDOW)
        self.assertFalse(options["multiple"])
        self.assertEqual(options["cursor_mode"], CURSOR_HIDDEN)
        self.assertEqual(options["persist_mode"], PERSIST_PERSISTENT)
        self.assertEqual(options["restore_token"], "restore")

    def test_select_sources_without_token(self):
        options = select_sources_variant("t", 1, True, CURSOR_EMBEDDED, 1).unpack()
        self.assertNotIn("restore_token", options)

    def test_shortcuts_variant(self):
        value = shortcuts_variant([
            ("capture.area", "选区截图", "CTRL+ALT+a"),
            ("pin", "贴图", ""),
        ]).unpack()
        self.assertEqual(value[0][0], "capture.area")
        self.assertEqual(value[0][1]["preferred_trigger"], "CTRL+ALT+a")
        self.assertNotIn("preferred_trigger", value[1][1])

    def test_parse_streams_defaults(self):
        streams = parse_streams([
            (10, {"position": (2560, 0), "size": (2560, 1440), "source_type": 1}),
            (11, {}),
        ])
        self.assertEqual(streams[0].node_id, 10)
        self.assertEqual(streams[0].x, 2560)
        self.assertEqual(streams[0].width, 2560)
        self.assertEqual(streams[1].width, 0)

    def test_parse_bound(self):
        bound = parse_bound([("record", {"description": "录制", "trigger_description": "Press X"})])
        self.assertEqual(bound[0].action, "record")
        self.assertEqual(bound[0].trigger, "Press X")


class BusHelpersTests(unittest.TestCase):
    def test_token_is_path_safe(self):
        token = new_token()
        self.assertRegex(token, r"^shotx_[0-9a-f]{16}$")
        self.assertTrue(re.fullmatch(r"[A-Za-z0-9_]+", token))

    def test_predict_request_path(self):
        bus = PortalBus.__new__(PortalBus)
        bus.unique_name = ":1.4242"
        path = bus.predict_request_path("shotx_abc")
        self.assertEqual(path, "/org/freedesktop/portal/desktop/request/1_4242/shotx_abc")


class _FakeRequest:
    """模仿 PortalRequest：cancel() 会立刻以 status=1 / 「已取消」回调。"""

    def __init__(self, callback):
        self.callback = callback
        self.cancelled = False

    def cancel(self):
        if self.cancelled:
            return
        self.cancelled = True
        self.callback(PortalResult(status=1, error="已取消"))


class _FakeBus:
    def __init__(self):
        self.requests = []
        self.subscriptions = []
        self.calls = []

    def request(self, method_call, callback, timeout=0):
        request = _FakeRequest(callback)
        self.requests.append(request)
        return request

    def call(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return None

    def subscribe(self, *args, **kwargs):
        self.subscriptions.append((args, kwargs))
        return len(self.subscriptions)

    def unsubscribe(self, subscription):
        pass


class ShortcutPortalCancelTests(unittest.TestCase):
    """退出程序时取消在途请求，不能算成"绑定失败"。

    这条曾经是真事故：退出时恰好有一次绑定在途，取消回调被当成失败，
    把 hotkeys.portal_session_ok 写成 False 落盘，之后每次启动都跳过绑定，
    用户看到的就是"按快捷键没反应"，而且日志里一句报错都没有。
    """

    def _portal(self):
        bus = _FakeBus()
        portal = ShortcutPortal(bus)
        errors = []
        portal.bind(
            [("capture.area", "选区截图", "<Control><Alt>a")],
            lambda *_: None,
            lambda items: None,
            lambda message, declined=False: errors.append((message, declined)),
        )
        return bus, portal, errors

    def test_close_does_not_report_failure(self):
        bus, portal, errors = self._portal()
        portal.close()
        self.assertTrue(bus.requests[0].cancelled)
        self.assertEqual(errors, [])
        self.assertEqual(portal.last_error, None)

    def test_user_cancel_is_reported_as_declined(self):
        bus, portal, errors = self._portal()
        bus.requests[0].callback(PortalResult(status=1))
        self.assertEqual(len(errors), 1)
        message, declined = errors[0]
        self.assertTrue(declined)
        self.assertIn("取消", message)

    def test_environment_error_is_not_declined(self):
        bus, portal, errors = self._portal()
        bus.requests[0].callback(PortalResult(status=2, error="没有可用的 portal"))
        self.assertEqual(errors, [("没有可用的 portal", False)])

    def test_rebind_after_close_reports_again(self):
        bus, portal, errors = self._portal()
        portal.close()
        self.assertEqual(errors, [])
        portal.bind(
            [("capture.area", "选区截图", "<Control><Alt>a")],
            lambda *_: None, lambda items: None,
            lambda message, declined=False: errors.append((message, declined)),
        )
        bus.requests[-1].callback(PortalResult(status=2, error="又失败了"))
        self.assertEqual(errors, [("又失败了", False)])


class TrayIconTests(unittest.TestCase):
    def test_pixmap_bytes(self):
        width, height, data = _icon_pixmap()[0]
        self.assertEqual((width, height), (22, 22))
        self.assertEqual(len(data), 22 * 22 * 4)

    def test_pixmap_variant(self):
        entries = _pixmap_variant().unpack()
        self.assertEqual(entries[0][0], 22)
        self.assertEqual(len(entries[0][2]), 22 * 22 * 4)

    def test_tooltip_variant(self):
        title, pixmaps, name, description = _tooltip_variant().unpack()
        self.assertEqual(title, "io.github.shotx.ShotX")
        self.assertEqual(name, "定格 ShotX")
        self.assertTrue(description)


class TrayLayoutTests(unittest.TestCase):
    def test_layout_variant_shape(self):
        from shotx.tray import Tray

        tray = Tray.__new__(Tray)
        tray.menu_items = [(1, "截图", "capture-area"), (2, "", None), (3, "退出", "quit")]
        root = tray._layout_variant(0)
        value = GLib.Variant("(ia{sv}av)", root)
        node_id, props, children = value.unpack()
        self.assertEqual(node_id, 0)
        self.assertEqual(props["children-display"], "submenu")
        self.assertEqual(len(children), 3)
        self.assertEqual(children[1][0], -1)
        self.assertEqual(children[1][1]["type"], "separator")


if __name__ == "__main__":
    unittest.main()
