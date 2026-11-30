"""日志：终端 + 滚动文件。

文件默认位于 ``~/.cache/shotx/shotx.log``，用 1 MB × 3 轮转。
调试时设置 ``SHOTX_DEBUG=1`` 可以看到 portal / GStreamer 的细节。
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys
from pathlib import Path

_LOGGER_NAME = "shotx"
_configured = False


def setup_logging(log_file: Path, *, debug: bool | None = None) -> logging.Logger:
    global _configured
    logger = logging.getLogger(_LOGGER_NAME)
    if _configured:
        return logger

    if debug is None:
        debug = os.environ.get("SHOTX_DEBUG", "").strip() not in ("", "0", "false")

    logger.setLevel(logging.DEBUG if debug else logging.INFO)
    logger.propagate = False
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"
    )

    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = logging.handlers.RotatingFileHandler(
            log_file, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
        )
    except OSError:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(formatter)
    else:
        handler.setFormatter(formatter)
    logger.addHandler(handler)

    stderr = logging.StreamHandler(sys.stderr)
    stderr.setFormatter(formatter)
    stderr.setLevel(logging.DEBUG if debug else logging.WARNING)
    logger.addHandler(stderr)

    _configured = True
    logger.debug("日志初始化完成：%s（debug=%s）", log_file, debug)
    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    return logging.getLogger(_LOGGER_NAME if not name else f"{_LOGGER_NAME}.{name}")
