"""跨包共用的时钟。"""

from __future__ import annotations

from datetime import datetime, timezone


def now() -> str:
    """UTC 时间，毫秒精度。"""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
