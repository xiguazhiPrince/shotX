"""启动引导。

**这个模块绝对不能在顶层 import Gtk**。

GTK 在 import 阶段就会和 xdg-desktop-portal 的 Settings 接口通信，
portal 会顺手把这条 D-Bus 连接关联成"启动它的那个应用"（通常是我们所在的终端）。
一旦关联，再调用 ``org.freedesktop.host.portal.Registry.Register`` 就会报
"Connection already associated with an application ID"。

所以顺序必须是：
1. 只 import Gio/GLib 的 PortalBus；
2. 用我们的反向域名 app id 调用 Register；
3. 之后才 import Gtk / 启动界面。

这样 portal 的权限、快捷键会话才会记在 ShotX 名下。
"""

from __future__ import annotations

import os
import sys
import threading

from .cli import parse
from .log import setup_logging
from .paths import Paths


def _install_excepthooks(logger) -> None:
    """把没被接住的异常也写进日志。

    界面回调（GTK 信号、GLib 定时器）里抛异常时，Python 只会打到 stderr；
    从应用菜单启动时那里是黑洞，现场就变成"点了没反应，日志里什么都没有"。
    """

    def handle(exc_type, exc, tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            return
        logger.error("未捕获的异常", exc_info=(exc_type, exc, tb))

    sys.excepthook = handle
    threading.excepthook = lambda args: handle(
        args.exc_type, args.exc_value, args.exc_traceback
    )


def _needs_portal(args) -> bool:
    if args.pin_process or args.hud_process:
        return False
    return True


def _json_fail(mode: str, error: str) -> int:
    """--json 调用方看不见 stderr 里的中文提示，失败也要给一行 JSON。"""
    from .agentio import CaptureResult, emit_result

    print(error, file=sys.stderr)
    return emit_result(CaptureResult.failure(mode, error))


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    args, _unknown = parse(argv[1:])

    # --json 的参数校验必须放在最前面：它只跟参数有关，不该先去建目录、
    # 开日志文件，更不该 import Gtk。这几步任何一步卡住，调用方看到的都是
    # 一个永远不返回的进程，而不是一句「你参数用错了」。
    if args.json and not (args.capture or args.diagnose):
        return _json_fail("", "--json 只能配合 --capture 或 --diagnose 使用")
    json_mode = args.capture if args.json else ""
    if args.json and args.capture:
        from .agentio import AgentError, check_mode

        try:
            check_mode(args.capture)
        except AgentError as exc:
            # 这种情况连图形会话都不需要，直接拒绝。
            return _json_fail(args.capture, str(exc))

    paths = Paths()
    try:
        paths.ensure()
    except OSError as exc:
        if json_mode:
            return _json_fail(json_mode, f"无法创建配置目录：{exc}")
        print(f"无法创建配置目录：{exc}", file=sys.stderr)
        return 1
    logger = setup_logging(paths.log_file, debug=args.debug or os.environ.get("SHOTX_DEBUG") == "1")
    _install_excepthooks(logger)

    from . import APP_NAME, APP_VERSION

    if args.version:
        print(f"{APP_NAME} {APP_VERSION}")
        return 0
    if args.selftest:
        from .selftest import run as run_selftest

        return run_selftest()

    if args.pin_process:
        from .pin_process import run_pin_process

        return run_pin_process(args)
    if args.hud_process:
        from .hud_process import run_hud_process

        return run_hud_process(args)

    bus = None
    registered = False
    if _needs_portal(args):
        from .portal.bus import PortalBus

        bus = PortalBus()
        registered = bus.register_host_app()

    # 现在才允许 import Gtk
    # 没有可用的图形会话时，不要在 import Gtk 时卡住：
    # 之前在只有 DISPLAY、没有 XAUTHORITY 的环境里，GTK 初始化会长时间阻塞。
    if not os.environ.get("WAYLAND_DISPLAY"):
        if not os.environ.get("DISPLAY"):
            if json_mode:
                return _json_fail(json_mode, "没有可用的图形会话（WAYLAND_DISPLAY / DISPLAY 都为空）")
            print("没有可用的图形会话（WAYLAND_DISPLAY / DISPLAY 都为空）。", file=sys.stderr)
            return 1
        from .x11 import x11_env

        if not x11_env().get("XAUTHORITY"):
            if json_mode:
                return _json_fail(
                    json_mode,
                    "检测到 X11 显示，但没有 XAUTHORITY；为避免 GTK 初始化卡住，已停止",
                )
            print("检测到 X11 显示，但没有 XAUTHORITY；为避免 GTK 初始化卡住，已停止。\n"
                  "请在桌面会话的终端里运行，或设置好 XAUTHORITY 后重试。", file=sys.stderr)
            return 1

    # 显卡/EGL 驱动不稳定时可用 SHOTX_SAFE_RENDER=1 强制软件渲染，
    # 避免 GTK 在初始化阶段创建 GL 上下文。
    if os.environ.get("SHOTX_SAFE_RENDER") == "1":
        os.environ.setdefault("GSK_RENDERER", "cairo")
        os.environ.setdefault("GDK_DEBUG", "gl-disable")

    from .app import main as run_application

    return run_application(argv, bus=bus, registered=registered, args=args)
