"""不可变原件按内容摘要存放：``artifacts/<sha 前两位>/<sha>``。"""

from __future__ import annotations

import os
import re
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from data_kratos.contracts.errors import Corrupt, Invalid, Missing

CACHE_BYTES = 8 * 1024 * 1024
_READ_LOCKS = [Lock() for _ in range(16)]


def _path(root: Path, digest: str) -> Path:
    return root / "artifacts" / digest[:2] / digest


def put(root: Path, data: bytes) -> str:
    digest = sha256(data).hexdigest()
    target = _path(root, digest)
    if target.exists():
        return digest
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, prefix=digest + ".", delete=False) as pending:
        temp = Path(pending.name)
        try:
            pending.write(data)
        except BaseException:
            pending.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    return digest


def get(root: Path, digest: str, *, reuse=False) -> bytes:
    if reuse:
        return _unchanged(root, digest, _verified, _cached_source)
    return _verified(_target(root, digest), digest)


def _target(root: Path, digest: str) -> Path:
    if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise Corrupt("原件登记的摘要无效")
    try:
        target = _path(root.resolve(), digest)
        if target.resolve() != target:
            raise Corrupt("原件路径的链接超出登记位置")
        return target
    except (OSError, RuntimeError) as error:
        raise Corrupt("原件无法按登记路径读取") from error


def _verified(target: Path, digest: str) -> bytes:
    try:
        data = target.read_bytes()
    except FileNotFoundError as error:
        raise Missing(f"原件缺失：{digest[:12]}") from error
    except (OSError, RuntimeError) as error:
        raise Corrupt("原件无法按登记路径读取") from error
    if sha256(data).hexdigest() != digest:
        raise Corrupt(f"原件损坏：{digest[:12]}")
    return data


def get_text(root: Path, digest: str) -> tuple[str, int]:
    """分页复用同一文件状态下已校验的 UTF-8 文本。原件变化时重新读取和核摘要。"""
    return _unchanged(root, digest, _decode, _cached_text)


@lru_cache(maxsize=4)
def _cached_source(target: Path, digest: str, stamp: tuple[int, ...]) -> bytes:
    return _verified(target, digest)


def _unchanged(root, digest, read, cached):
    target = _target(root, digest)
    try:
        stamp = _stamp(target)
        if stamp[0] > CACHE_BYTES:
            value = read(target, digest)
        else:
            with _READ_LOCKS[hash(target) % len(_READ_LOCKS)]:
                value = cached(target, digest, stamp)
        if target != _target(root, digest) or stamp != _stamp(target):
            raise Corrupt(f"原件在读取期间发生变化：{digest[:12]}")
        return value
    except FileNotFoundError as error:
        raise Missing(f"原件缺失：{digest[:12]}") from error
    except (OSError, RuntimeError) as error:
        raise Corrupt("原件无法按登记路径读取") from error


def _stamp(target: Path) -> tuple[int, ...]:
    info = target.stat()
    return info.st_size, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns


@lru_cache(maxsize=4)
def _cached_text(target: Path, digest: str, stamp: tuple[int, ...]) -> tuple[str, int]:
    return _decode(target, digest)


def _decode(target: Path, digest: str) -> tuple[str, int]:
    data = _verified(target, digest)
    try:
        return data.decode("utf-8"), len(data)
    except UnicodeDecodeError as error:
        raise Invalid("登记文件不是有效的 UTF-8，不能按字符读取", ["ref"]) from error
