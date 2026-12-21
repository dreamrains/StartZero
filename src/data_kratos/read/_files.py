"""同一个授权文件投影供模型工具和 Web 使用。"""

from fnmatch import fnmatchcase
from hashlib import sha256
import re

from data_kratos.contracts.errors import Conflict, Denied, Invalid, KratosError, Unavailable
from data_kratos.contracts.file_refs import file_ref, logical_path, split_file_ref
from data_kratos.evidence.read_api import read_result_file
from data_kratos.sources.read_api import read_source_file, upload_source_id
from data_kratos.storage.api import snapshot_session_files

MAX_CHARS = 2000


def file_page(app, session_id: str, ref: str, offset: int = 0, max_chars: int = MAX_CHARS,
              expected_sha256: str | None = None) -> dict:
    if type(offset) is not int or offset < 0:
        raise Invalid("offset 须为非负整数", ["offset"])
    if type(max_chars) is not int or not 1 <= max_chars <= MAX_CHARS:
        raise Invalid(f"max_chars 须为 1—{MAX_CHARS} 的整数", ["max_chars"])
    if expected_sha256 is not None and (not isinstance(expected_sha256, str)
                                        or re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256) is None):
        raise Invalid("expected_sha256 须为 64 位十六进制摘要", ["expected_sha256"])
    info, content = _resolve(app, session_id, ref)
    if expected_sha256 is not None and expected_sha256.lower() != info["sha256"]:
        raise Conflict("文件摘要与上页或预期的 SHA-256 不一致", "expected_sha256")
    total = len(content)
    if offset > total:
        raise Invalid(f"offset 超过文件末尾（共 {total} 字符）", ["offset"])
    end = min(total, offset + max_chars)
    return {**info, "offset": offset, "end_offset": end, "next_offset": end if end < total else None,
            "returned_chars": end - offset, "total_chars": total, "content": content[offset:end], "eof": end == total}


def session_files(app, session_id: str, pattern: str = "*", limit: int | None = None) -> dict:
    pattern = logical_path(pattern, "pattern")
    if limit is not None and (type(limit) is not int or limit < 1):
        raise Invalid("limit 须为正整数", ["limit"])
    captured_at, records = snapshot_session_files(app.store, session_id)
    candidates = [(item["kind"], item["identity"], item["display_name"]) for item in records]
    methods = app.method_files()
    candidates.extend(("method", identity, identity) for identity in methods)
    matched, omitted = [], False
    for kind, identity, name in candidates:
        key = identity.removeprefix("result:") if kind == "result" else identity
        try:
            path = _path(kind, name)
        except Invalid:
            omitted = True
            continue
        if fnmatchcase(path, pattern):
            matched.append((path, file_ref(kind, key)))
    files = []
    limited = False
    for _, ref in sorted(matched):
        try:
            info, _ = _resolve(app, session_id, ref, methods=methods)
        except KratosError:
            omitted = True
            continue
        if limit is None or len(files) < limit:
            files.append(info)
        else:
            limited = True
    return {"snapshot_at": captured_at, "files": files, "limited": limited, "omitted": omitted}


def _resolve(app, session_id: str, ref: str, *, methods=None) -> tuple[dict, str]:
    kind, identity = split_file_ref(ref)
    if kind == "upload":
        kind, identity = "source", upload_source_id(app.store, session_id, identity)
    if kind == "source":
        try:
            record, (content, size) = read_source_file(app.store, session_id, identity, text=True)
        except Denied as error:
            message = "该来源文件已撤销读取" if error.reason == "revoked" else "该来源文件属于其他会话"
            raise Denied(error.reason, message) from error
        name, digest = record["filename"], record["sha256"]
    elif kind == "result":
        record, (content, size) = read_result_file(app.store, session_id, f"result:{identity}", text=True)
        name, digest = record["name"], record["artifact_sha"]
    else:
        raw = (app.method_files() if methods is None else methods).get(identity)
        if raw is None:
            raise Unavailable("版本化方法资料不存在")
        name, digest = identity, sha256(raw).hexdigest()
        content, size = _text(raw), len(raw)
    return {"ref": file_ref(kind, identity), "path": _path(kind, name), "sha256": digest, "total_bytes": size}, content


def _path(kind: str, name: str) -> str:
    name = logical_path(name, "ref")
    if kind == "source":
        return f"sources/{name}"
    return f"{kind}s/{name}.json"


def _text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise Invalid("登记文件不是有效的 UTF-8，不能按字符读取", ["ref"]) from error
