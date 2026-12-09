"""ScreenCast 启动序列：一条一条凑齐所有屏幕。

用假的 portal 替身跑完整状态机，不碰 D-Bus，也不弹系统对话框。
"""

import unittest

from shotx.portal.bus import PortalResult
from shotx.portal.screencast import (
    PERSIST_PERSISTENT,
    SOURCE_MONITOR,
    ScreenCastPortal,
    ScreenCastSequence,
    StartResult,
    Stream,
)


class FakeStart:
    """替身：把每次 Start 的 ``(persist_mode, restore_token)`` 记下来。"""

    log = []

    def __init__(self, portal, source_type, multiple, restore_token, cursor_mode,
                 persist_mode, callback):
        self.source_type = source_type
        self.multiple = multiple
        self.restore_token = restore_token
        self.cursor_mode = cursor_mode
        self.persist_mode = persist_mode
        self.callback = callback
        self.closed = False
        self.done = False
        FakeStart.log.append(self)

    def close_if_pending(self):
        self.closed = True
        self.done = True

    # 测试里手动推进
    def respond(self, result):
        if self.done:
            return
        self.done = True
        self.callback(result)


class FakePortal(ScreenCastPortal):
    def __init__(self):
        self.starts = []
        FakeStart.log = []
        self.starts = FakeStart.log

    def _request(self, *args, **kwargs):  # pragma: no cover - 替身不走真实请求
        raise AssertionError("替身不该发起真实 portal 请求")

    def start_sequence(self, *, cursor_mode=1, source_type=SOURCE_MONITOR,
                       restore_token=None, callback, start_cls=None):
        return super().start_sequence(cursor_mode=cursor_mode, source_type=source_type,
                                      restore_token=restore_token, callback=callback,
                                      start_cls=FakeStart)

    def _grab(self):
        """已经把最新那条起点拿稳了；之后序列再开新起点也不影响返回。"""
        return self.starts[-1]


def stream(node, x, y, w=1920, h=1080):
    return Stream(node_id=node, x=x, y=y, width=w, height=h, source_type=SOURCE_MONITOR)


def run(portal, results, restore_token=""):
    """依次喂 ``results``；返回 (seed, 收到的最后一次结果)。"""
    received = {}
    seed = ScreenCastSequence(portal, lambda r: received.setdefault("result", r),
                              cursor_mode=1, restore_token=restore_token,
                              start_cls=FakeStart)
    limit = 40
    while not seed.done and results and limit:
        limit -= 1
        start = portal._grab()
        if not start.done:
            # 一次应答可能引发好几轮（比如丢 token 重来），所以每轮要重新抓当前起点
            start.respond(results.pop(0))
    return seed, received.get("result")


class SequenceTests(unittest.TestCase):
    def test_keeps_asking_until_all_screens_present(self):
        portal = FakePortal()
        _, result = run(portal, [
            StartResult(ok=True, streams=[stream(1, 0, 0)]),
            StartResult(ok=True, streams=[stream(2, 2560, 0)]),
            # 没有新屏了：序列应该停下来
            StartResult(ok=True, streams=[stream(1, 0, 0)]),
        ])
        self.assertEqual(len(portal.starts), 3)
        self.assertEqual([s.node_id for s in result.streams], [1, 2])
        self.assertTrue(result.ok)

    def test_each_retry_uses_a_fresh_persist_slot(self):
        portal = FakePortal()
        run(portal, [
            StartResult(ok=True, streams=[stream(1, 0, 0)]),
            StartResult(ok=True, streams=[stream(2, 2560, 0)]),
            StartResult(ok=True),
        ])
        modes = [s.persist_mode for s in portal.starts]
        self.assertEqual(len(modes), len(set(modes)), f"persist_mode 撞车：{modes}")
        self.assertEqual(modes[0], PERSIST_PERSISTENT)

    def test_restored_token_keeps_first_slot(self):
        portal = FakePortal()
        run(portal, [
            StartResult(ok=True, streams=[stream(1, 0, 0)], restore_token="tok"),
            StartResult(ok=True, streams=[stream(2, 2560, 0)]),
            StartResult(ok=True),
        ], restore_token="tok")
        self.assertEqual(portal.starts[0].persist_mode, PERSIST_PERSISTENT)
        self.assertEqual(portal.starts[0].restore_token, "tok")

    def test_duplicate_streams_do_not_loop_forever(self):
        portal = FakePortal()
        dup = stream(7, 0, 0)
        _, result = run(portal, [StartResult(ok=True, streams=[dup])] * 9)
        # 每轮都是同一条：第二轮发现「没有新屏幕」就收工，不会一直问下去
        self.assertEqual(len(portal.starts), 2)
        self.assertIsNotNone(result)
        self.assertEqual(len(result.streams), 1)

    def test_empty_start_with_token_drops_token_and_reasks(self):
        """睡眠唤醒后 mutter 重置了监视器：带 token 一条流都拿不到。"""
        portal = FakePortal()
        sequence, result = run(portal, [
            StartResult(error="portal 没有返回任何画面流", empty_streams=True),
            StartResult(ok=True, streams=[stream(1, 0, 0)], restore_token="new"),
            # 拿到一块之后序列还会再问一次剩下的是不是也在
            StartResult(ok=True, streams=[stream(1, 0, 0)], restore_token="new"),
        ], restore_token="old")
        self.assertEqual(len(portal.starts), 3)
        self.assertEqual(portal.starts[0].restore_token, "old")
        self.assertEqual(portal.starts[1].restore_token, "")  # 不再带旧 token
        self.assertEqual(portal.starts[1].persist_mode, PERSIST_PERSISTENT)
        self.assertTrue(result.ok)
        self.assertEqual(sequence.restore_token, "new")

    def test_stale_token_failure_is_retried_without_token(self):
        portal = FakePortal()
        _, result = run(portal, [
            StartResult(ok=False, error="选择共享来源失败：目标屏幕不存在"),
            StartResult(ok=True, streams=[stream(1, 0, 0)]),
            StartResult(ok=True, streams=[stream(1, 0, 0)]),
        ], restore_token="old")
        self.assertEqual(portal.starts[1].restore_token, "")
        self.assertEqual(portal.starts[1].persist_mode, PERSIST_PERSISTENT)
        self.assertTrue(result.ok)

    def test_cancel_stops_the_sequence(self):
        portal = FakePortal()
        sequence, result = run(portal, [
            StartResult(cancelled=True, error="用户取消"),
            # 不该再问一次
            StartResult(ok=True, streams=[stream(9, 0, 0)]),
        ])
        self.assertTrue(sequence.done)
        self.assertEqual(len(portal.starts), 1)
        self.assertTrue(result.cancelled)
        self.assertFalse(result.ok)

    def test_cancel_after_first_screen_keeps_what_we_have(self):
        portal = FakePortal()
        sequence, result = run(portal, [
            StartResult(ok=True, streams=[stream(1, 0, 0)], restore_token="tok"),
            StartResult(cancelled=True),
        ])
        self.assertEqual(len(portal.starts), 2)
        self.assertTrue(result.cancelled)
        self.assertEqual([s.node_id for s in result.streams], [1])

    def test_cancel_while_pending_closes_open_session(self):
        portal = FakePortal()
        received = {}
        seed = ScreenCastSequence(portal, lambda r: received.setdefault("result", r),
                                  cursor_mode=1, start_cls=FakeStart)
        pending = portal._grab()
        seed.cancel()
        self.assertTrue(pending.closed)
        self.assertTrue(seed.done)
        self.assertTrue(received["result"].cancelled)
        # 迟到的应答不能再回调一次
        before = dict(received)
        pending.callback(StartResult(ok=True, streams=[stream(1, 0, 0)]))
        self.assertEqual(received, before)

    def test_gives_up_after_max_attempts(self):
        portal = FakePortal()
        results = [StartResult(ok=True, streams=[stream(i, i * 1000, 0)]) for i in range(20)]
        run(portal, results)
        self.assertLessEqual(len(portal.starts), 8)

    def test_always_asks_for_single_source(self):
        """必须 SELECT_ONE：multiple 救不了「只勾一块屏」的情况。"""
        portal = FakePortal()
        run(portal, [StartResult(ok=True, streams=[stream(1, 0, 0)])])
        self.assertFalse(portal.starts[0].multiple)

    def test_unsupported_persist_mode_keeps_what_we_have(self):
        """GNOME 50 只认 persist_mode=2：补屏被拒就收工，绝不能再弹第二轮对话框。

        实测：被拒之后再申请一轮，mutter 会开一个默认就选中一块的对话框，
        用户以为「没弹窗」，其实是那个窗口一直挂在那儿，接着他一直看到
        「正在申请屏幕访问授权」。所以这里必须在被拒时立刻把已有的流交出去。
        """
        portal = FakePortal()
        sequence, result = run(portal, [
            StartResult(ok=True, streams=[stream(1, 2560, 0)], restore_token="tok"),
            StartResult(error="org.freedesktop.portal.ScreenCast.SelectSources 失败："
                              "Invalid persist mode 3"),
            # 不该再问一轮
            StartResult(ok=True, streams=[stream(2, 0, 0)]),
        ], restore_token="tok")
        self.assertEqual(len(portal.starts), 2)
        self.assertTrue(sequence.persist_unsupported)
        self.assertTrue(result.ok)
        self.assertEqual([s.node_id for s in result.streams], [1])
        self.assertEqual(result.restore_token, "tok")


if __name__ == "__main__":
    unittest.main()
