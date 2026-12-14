"""命令行参数。

    shotx                     打开控制中心
    shotx --daemon            后台常驻（托盘 + 快捷键）
    shotx --capture area      选区截图
    shotx --capture screen    整屏截图
    shotx --capture window    窗口截图
    shotx --record [area]     开始录制
    shotx --settings          直接打开设置
    shotx --diagnose          打印能力矩阵
    shotx --quit              退出正在运行的实例

给脚本 / AI Agent 用时，截图命令可以加 ``--json``：结果以一行 JSON 打到
标准输出，失败时退出码非 0。详见 ``agentio.py``。
"""

from __future__ import annotations

import argparse


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="shotx",
        description="定格 ShotX —— 截图、标注、贴图置顶与录屏",
        add_help=True,
    )
    parser.add_argument("--daemon", action="store_true", help="后台常驻，不打开窗口")
    parser.add_argument("--capture", nargs="?", const="area",
                        choices=("area", "screen", "window", "last"),
                        help="截图模式")
    parser.add_argument("--record", nargs="?", const="area",
                        choices=("area", "screen", "window"),
                        help="录制模式")
    parser.add_argument("--pin-file", metavar="FILE", help="把一张图片贴到屏幕上")
    parser.add_argument("--settings", action="store_true", help="打开设置页")
    parser.add_argument("--recent", action="store_true", help="打开最近保存")
    parser.add_argument("--selftest", action="store_true", help="无界面自检（不弹窗口）")
    parser.add_argument("--diagnose", action="store_true", help="打印本机能力矩阵")
    parser.add_argument("--json", action="store_true",
                        help="结构化输出：截图结果 / 诊断信息打成 JSON，便于脚本和 AI Agent 读取")
    parser.add_argument("--pin-last", action="store_true", help="把最近一张截图贴到屏幕上")
    parser.add_argument("--delay-capture", action="store_true", help="延时截图")
    parser.add_argument("--quit", action="store_true", help="退出正在运行的实例")
    parser.add_argument("--version", action="store_true", help="打印版本")
    parser.add_argument("--debug", action="store_true", help="打开调试日志")

    # 内部进程入口
    parser.add_argument("--pin-process", metavar="FILE", help=argparse.SUPPRESS)
    parser.add_argument("--x", type=int, default=100, help=argparse.SUPPRESS)
    parser.add_argument("--y", type=int, default=100, help=argparse.SUPPRESS)
    parser.add_argument("--scale", type=float, default=1.0, help=argparse.SUPPRESS)
    parser.add_argument("--opacity", type=float, default=1.0, help=argparse.SUPPRESS)
    parser.add_argument("--monitor", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--hud-process", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--region", default="", help=argparse.SUPPRESS)
    parser.add_argument("--state", default="", help=argparse.SUPPRESS)
    parser.add_argument("--border", default="1", help=argparse.SUPPRESS)
    parser.add_argument("--x11-scale", default="", help=argparse.SUPPRESS)
    return parser


def parse(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    parser = build_parser()
    return parser.parse_known_args(argv)
