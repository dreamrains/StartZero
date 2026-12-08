"""跨包共用的紧凑 JSON 编码。"""

from __future__ import annotations

import json

TABLE_JSON_FORMAT = "data-kratos.table@1"


def compact(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def encode(value) -> bytes:
    """原件字节的规范编码：非有限数值不落盘。"""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
