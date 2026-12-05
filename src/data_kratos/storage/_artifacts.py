"""不可变原件按内容摘要存放：``artifacts/<sha 前两位>/<sha>``。"""

from __future__ import annotations

import os
from hashlib import sha256
from pathlib import Path

from data_kratos.contracts.errors import Corrupt, Missing


def _path(root: Path, digest: str) -> Path:
    return root / "artifacts" / digest[:2] / digest


def put(root: Path, data: bytes) -> str:
    digest = sha256(data).hexdigest()
    target = _path(root, digest)
    if target.exists():
        return digest
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + f".{os.getpid()}.tmp")
    temp.write_bytes(data)
    os.replace(temp, target)
    return digest


def get(root: Path, digest: str) -> bytes:
    target = _path(root, digest)
    if not target.exists():
        raise Missing(f"原件缺失：{digest[:12]}")
    data = target.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise Corrupt(f"原件损坏：{digest[:12]}")
    return data
