"""Read an authorized, immutable SQLite file and preserve the engine's returned cells."""

from __future__ import annotations

import json
import re
import sqlite3
from base64 import b64encode
from contextlib import closing
from math import isfinite
from pathlib import Path
from platform import platform, python_version
from tempfile import TemporaryDirectory
from time import monotonic

import pandas as pd

from data_kratos.contracts.codec import encode
from data_kratos.contracts.errors import Invalid, Unavailable
from data_kratos.sources._columns import column_ids

DATABASE_PARSER = "sqlite@1"
SNAPSHOT_PARSER = "sqlite-snapshot@1"
MAX_ROWS = 10_000
MAX_BYTES = 8 * 1024 * 1024
MAX_SECONDS = 10
_FIRST_TOKEN = re.compile(r"(?:\s|--[^\n]*(?:\n|$)|/\*[\s\S]*?\*/)*([A-Za-z]+)")
_HOST_TABLES = {"relocation_redirect", "sessions", "source_pointers", "model_calls"}
_EXTERNAL_FUNCTIONS = {"load_extension", "readfile", "writefile", "fts3_tokenizer"}
_TYPES = {int: "integer", float: "real", str: "text", bytes: "blob", type(None): "null"}


def check_file(data: bytes) -> None:
    if len(data) < 100 or not data.startswith(b"SQLite format 3\x00"):
        raise Unavailable("只支持 SQLite 3 数据库原件", reason="sqlite_file_header")
    if data[18] != 1 or data[19] != 1:
        raise Unavailable("无法仅凭上传文件确认 WAL 数据状态，请上传 SQLite Backup 生成的独立副本",
                          reason="sqlite_wal_backup_required")


def query_parameters(sql, parameters, max_rows, timeout):
    match = _FIRST_TOKEN.match(sql) if isinstance(sql, str) and len(sql) <= 64 * 1024 else None
    if not match or match[1].upper() not in {"SELECT", "WITH"} or "\x00" in sql:
        raise Invalid("查询须为单条 SELECT 或 WITH，长度上限 65536 字符", ["sql"], reason="sqlite_statement")
    if not isinstance(parameters, (list, dict)):
        raise Invalid("绑定参数须为数组或对象", ["parameters"], reason="sqlite_parameters_shape")
    values = parameters.values() if isinstance(parameters, dict) else parameters
    for value in values:
        if (type(value) not in (type(None), str, int, float)
                or type(value) is int and not -(1 << 63) <= value < (1 << 63)
                or type(value) is float and not isfinite(value)):
            raise Invalid("参数支持 null、文本、有符号 64 位整数和有限实数", ["parameters"],
                          reason="sqlite_parameter_value")
    try:
        if len(encode(parameters)) > 64 * 1024:
            raise Invalid("绑定参数超过 65536 字节", ["parameters"], reason="sqlite_parameters_size")
        sql.encode("utf-8")
    except UnicodeError as error:
        raise Invalid("查询和绑定参数须为有效 Unicode", ["sql", "parameters"], reason="sqlite_query_unicode") from error
    if type(max_rows) is not int or not 1 <= max_rows <= MAX_ROWS:
        raise Invalid(f"max_rows 须为 1—{MAX_ROWS} 的整数", ["max_rows"])
    if type(timeout) is not int or not 1 <= timeout <= MAX_SECONDS:
        raise Invalid(f"timeout 须为 1—{MAX_SECONDS} 秒", ["timeout"])


def _authorize(tables):
    def authorize(action, first, second, database, _trigger):
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and second.lower() not in _EXTERNAL_FUNCTIONS:
            return sqlite3.SQLITE_OK
        # SQLite reports a table-only read with no database or column for COUNT(*) and EXISTS.
        if action == sqlite3.SQLITE_READ and first in tables and (
            database == "main" or (database is None and second == "")
        ):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    return authorize


def _cell(value):
    if isinstance(value, bytes):
        return {"blob_base64": b64encode(value).decode("ascii")}
    if isinstance(value, float) and not isfinite(value):
        return {"real": str(value)}
    return value


def read(data, sql, parameters, max_rows, timeout, stopped, dispatched):
    deadline = monotonic() + timeout
    next_check = 0.0

    def interrupt():
        nonlocal next_check
        tick = monotonic()
        if tick >= deadline:
            return 1
        if tick >= next_check:
            next_check = tick + 0.05
            return int(stopped())
        return 0

    try:
        with TemporaryDirectory(prefix="kratos-query-") as directory:
            path = Path(directory) / "input.sqlite"
            path.write_bytes(data)
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=0)) as conn:
                conn.execute("PRAGMA trusted_schema=OFF")
                conn.execute("PRAGMA query_only=ON")
                if conn.execute("PRAGMA query_only").fetchone() != (1,):
                    raise Unavailable("SQLite 只读设置未生效", reason="sqlite_read_only_unavailable")
                conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_BYTES)
                conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
                conn.set_progress_handler(interrupt, 1_000)
                tables = {name for db, name, kind, *_ in conn.execute("PRAGMA table_list")
                          if db == "main" and kind in {"table", "view"} and not name.startswith("sqlite_")}
                if _HOST_TABLES <= tables:
                    raise Unavailable("应用实例数据库不能作为查询来源", reason="sqlite_application_database")
                conn.set_authorizer(_authorize(tables))
                if stopped() or monotonic() >= deadline:
                    raise Unavailable("查询已停止或超时", reason="sqlite_query_stopped")
                dispatched()
                with closing(conn.execute(sql, parameters)) as cursor:
                    labels = [field[0] for field in cursor.description]
                    rows, column_types = _rows(cursor, max_rows, len(labels))
                if stopped() or monotonic() >= deadline:
                    raise Unavailable("查询已停止或超时", reason="sqlite_query_stopped")
    except sqlite3.DatabaseError as error:
        if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
            raise Unavailable("查询已停止或超时", reason="sqlite_query_stopped") from error
        if getattr(error, "sqlite_errorcode", None) in {sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT}:
            raise Unavailable("SQLite 原件损坏或不可读", reason="sqlite_database_unreadable") from error
        raise Invalid(str(error), ["sql", "parameters"], reason="sqlite_query_failed") from error
    return {"columns": column_ids(labels), "labels": labels, "rows": rows, "storage_types": column_types,
            "engine": {"sqlite": sqlite3.sqlite_version, "python": python_version(),
                       "platform": platform(), "query_only": True},
            "limits": {"rows": max_rows, "bytes": MAX_BYTES, "timeout_s": timeout}}


def _rows(cursor, max_rows, width):
    rows = []
    types = [set() for _ in range(width)]
    byte_count = 0
    for record in cursor:
        if len(rows) >= max_rows:
            raise Unavailable("查询结果超过行数上限，请缩小读取范围", reason="sqlite_row_limit")
        row = [_cell(value) for value in record]
        byte_count += len(encode(row)) + 1
        if byte_count > MAX_BYTES:
            raise Unavailable("查询结果超过字节上限，请缩小读取范围", reason="sqlite_byte_limit")
        for observed, value in zip(types, record, strict=True):
            observed.add(_TYPES[type(value)])
        rows.append(row)
    return rows, [sorted(observed) for observed in types]


def parse_snapshot(data):
    snapshot = json.loads(data)
    frame = pd.DataFrame(snapshot["rows"], columns=snapshot["columns"], dtype=object)
    return frame, {**snapshot["query"], "header": snapshot["labels"], "storage_types": snapshot["storage_types"]}
