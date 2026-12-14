"""给脚本和 AI Agent 用的结构化输出。

界面那套「弹个 toast 说已保存」对没法看屏幕的调用方没用：它只拿到一个退出码。
``--json`` 存在的意义就是把「图存到哪了、多大」变成机器能读的一行 JSON。

输出一律单行（JSON Lines），不缩进，方便 ``json.loads`` 或 ``jq`` 直接吃。

成功（退出码 0）::

    {"ok": true, "mode": "screen", "path": "/home/x/Pictures/ShotX/2026-12-14 11-20-01.png",
     "width": 1920, "height": 1080, "width_px": 1920, "height_px": 1080,
     "copied": false, "pinned": false, "notes": []}

失败（退出码 1）::

    {"ok": false, "mode": "screen", "error": "截图授权被取消"}

这个模块不 import Gtk，可以在纯逻辑单测里直接跑。
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

if TYPE_CHECKING:  # pragma: no cover
    from .export import CaptureOutcome

# 失败时的退出码。0 是成功，跟 shell 惯例一致。
EXIT_OK = 0
EXIT_FAILED = 1

# 这些模式不需要人在选区框里拖一下，适合 Agent 无人值守调用。
UNATTENDED_MODES = ("screen", "window")


class AgentError(RuntimeError):
    """调用方传错了参数，还没开始截图就该失败。"""


@dataclass
class CaptureResult:
    """一次截图的可序列化结果。"""

    mode: str
    path: Path | None = None
    width: int = 0
    height: int = 0
    copied: bool = False
    pinned: bool = False
    error: str | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.error is None

    def payload(self) -> dict:
        if self.error is not None:
            return {"ok": False, "mode": self.mode, "error": self.error}
        data = {
            "ok": True,
            "mode": self.mode,
            "path": str(self.path) if self.path else None,
            "width": self.width,
            "height": self.height,
            # 带单位的一对是逻辑像素；*_px 是物理像素，125% 缩放时两者不一样。
            "width_px": self.width,
            "height_px": self.height,
            "copied": self.copied,
            "pinned": self.pinned,
        }
        if self.notes:
            data["notes"] = list(self.notes)
        return data

    @classmethod
    def failure(cls, mode: str, error: str) -> "CaptureResult":
        return cls(mode=mode, error=error)

    @classmethod
    def from_outcome(
        cls, mode: str, outcome: "CaptureOutcome", size: tuple[int, int] | None,
        *, copy_requested: bool = False, pin_requested: bool = False,
    ) -> "CaptureResult":
        """把界面那套 CaptureOutcome 翻译成调用方能读的结果。

        ``outcome.error`` 只在写盘失败时出现；复制 / 贴图失败是用 ``notes``
        记的，命令行下这两种请求失败也该算失败，否则调用方会以为拿到了东西。
        """
        if outcome.error:
            return cls.failure(mode, outcome.error)
        width, height = size if size else (0, 0)
        notes = list(outcome.notes)
        error = None
        if copy_requested and not outcome.copied:
            error = "复制到剪贴板失败：" + ("；".join(notes) if notes else "剪贴板不可用")
        elif pin_requested and not outcome.pinned:
            error = "贴图失败，详情见日志"
        return cls(
            mode=mode,
            path=outcome.path,
            width=width,
            height=height,
            copied=outcome.copied,
            pinned=outcome.pinned,
            error=error,
            notes=notes,
        )


def check_mode(mode: str) -> None:
    """命令行下 ``area`` 会弹出选区框等人拖，Agent 调它只会卡住，直接拒掉。"""
    if mode not in UNATTENDED_MODES:
        raise AgentError(
            f"--json 只支持无人值守的模式（{' / '.join(UNATTENDED_MODES)}）；"
            f"{mode!r} 会弹出选区框等人操作，无法自动完成"
        )


def emit(payload: dict, *, stream: TextIO | None = None) -> None:
    print(json.dumps(payload, ensure_ascii=False), file=stream or sys.stdout, flush=True)


def emit_result(result: CaptureResult, *, stream: TextIO | None = None) -> int:
    emit(result.payload(), stream=stream)
    return EXIT_OK if result.ok else EXIT_FAILED
