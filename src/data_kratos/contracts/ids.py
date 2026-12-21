"""跨包共用的身份与引用格式。"""

from __future__ import annotations

import secrets

_PREFIX = {"session": "sess", "request": "req", "attempt": "att", "call": "call", "source": "src",
           "execution": "exec", "answer": "ans", "card": "card", "file": "file", "file_version": "fv",
           "source_import": "imp", "project": "proj", "report": "rpt"}


def new_id(kind: str) -> str:
    """生成带种类前缀的持久身份，如 ``req_1f2e3d4c5b6a``。"""
    return f"{_PREFIX[kind]}_{secrets.token_hex(6)}"


def source_ref(name: str, version: int | None = None) -> str:
    """来源引用：``source:orders`` 取当前指针，``source:orders:v1`` 定位确切源版。"""
    return f"source:{name}" if version is None else f"source:{name}:v{version}"


def result_ref(execution_id: str, member: str) -> str:
    return f"result:{execution_id}:{member}"


def parse_ref(ref: str) -> tuple[str, str]:
    """拆出 ``(种类, 余部)``；不认识的原样返回 ``( "", ref )``。"""
    kind, sep, rest = ref.partition(":")
    return (kind, rest) if sep else ("", ref)
