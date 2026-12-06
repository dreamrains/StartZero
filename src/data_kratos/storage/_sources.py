"""来源相关的存储操作实现。"""

from __future__ import annotations

import json
import sqlite3

from data_kratos.contracts.errors import Unavailable
from data_kratos.storage import _engine
from data_kratos.storage._engine import Store


def write_source_version(store: Store, record: dict, expected_current: int | None) -> str:
    """同一事务写来源版本并切换当前指针。``expected_current`` 是调用方读到的指针；已变返回 changed。"""
    try:
        with store._write() as conn:
            row = conn.execute("SELECT version FROM source_pointers WHERE session_id = ? AND name = ?",
                               [record["session_id"], record["name"]]).fetchone()
            current = row["version"] if row else None
            if current != expected_current:
                return "changed"
            conn.execute(
                "INSERT INTO sources(source_id, session_id, name, version, filename, sha256, columns,"
                " row_count, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                [record["source_id"], record["session_id"], record["name"], record["version"],
                 record["filename"], record["sha256"], json.dumps(record["columns"], ensure_ascii=False),
                 record["row_count"], record["created_at"]])
            conn.execute(
                "INSERT INTO source_pointers(session_id, name, version) VALUES (?,?,?) "
                "ON CONFLICT(session_id, name) DO UPDATE SET version = excluded.version",
                [record["session_id"], record["name"], record["version"]])
    except sqlite3.IntegrityError as error:
        raise Unavailable(f"来源版本未能登记：{error}") from error
    return "applied"


def read_pointer(store: Store, session_id: str, name: str) -> int | None:
    with store._read() as conn:
        row = conn.execute("SELECT version FROM source_pointers WHERE session_id = ? AND name = ?",
                           [session_id, name]).fetchone()
    return row["version"] if row else None


def read_source_version(store: Store, session_id: str, name: str, version: int) -> dict | None:
    with store._read() as conn:
        row = conn.execute("SELECT * FROM sources WHERE session_id = ? AND name = ? AND version = ?",
                           [session_id, name, version]).fetchone()
    return _source(row) if row else None


def read_source(store: Store, source_id: str) -> dict | None:
    with store._read() as conn:
        row = conn.execute("SELECT * FROM sources WHERE source_id = ?", [source_id]).fetchone()
    return _source(row) if row else None


def list_session_sources(store: Store, session_id: str) -> list[dict]:
    """会话内各名称的当前版本。"""
    with store._read() as conn:
        rows = conn.execute(
            "SELECT s.* FROM source_pointers p JOIN sources s ON s.session_id = p.session_id"
            " AND s.name = p.name AND s.version = p.version WHERE p.session_id = ? ORDER BY s.name",
            [session_id]).fetchall()
    return [_source(row) for row in rows]


def _source(row: sqlite3.Row) -> dict:
    return {"source_id": row["source_id"], "session_id": row["session_id"], "name": row["name"],
            "version": row["version"], "filename": row["filename"], "sha256": row["sha256"],
            "columns": json.loads(row["columns"]), "row_count": row["row_count"],
            "created_at": row["created_at"]}


def write_source_authorization(store: Store, source_id: str, revoked_at: str) -> str:
    """只写一次；重复撤权保留首次生效时刻。"""
    with store._write() as conn:
        cursor = conn.execute("INSERT OR IGNORE INTO source_authorization(source_id, revoked_at) VALUES (?,?)",
                              [source_id, revoked_at])
    return "applied" if cursor.rowcount else "exists"


def read_source_authorization(store: Store, source_id: str) -> dict | None:
    with store._read() as conn:
        row = conn.execute("SELECT revoked_at FROM source_authorization WHERE source_id = ?",
                           [source_id]).fetchone()
    return {"revoked_at": row["revoked_at"]} if row else None


def write_source_description(store: Store, source_id: str, expected_revision: int,
                             payload: dict) -> str:
    """追加一版已确认说明。当前生效修订不等于预期时返回 changed，零写入。"""
    digest = _engine.digest_of(payload)
    with store._write() as conn:
        row = conn.execute("SELECT MAX(revision) AS revision FROM source_descriptions WHERE source_id = ?",
                           [source_id]).fetchone()
        current = row["revision"] or 0
        if current != expected_revision:
            return "changed"
        conn.execute("INSERT INTO source_descriptions(source_id, revision, digest, payload, confirmed_at)"
                     " VALUES (?,?,?,?,?)",
                     [source_id, current + 1, digest, _engine.canonical(payload), _engine.now()])
    return "applied"


def read_source_description(store: Store, source_id: str, revision: int | None = None) -> dict | None:
    """已确认说明：给出修订号时取该确切修订，否则取当前生效修订。"""
    exact = " AND revision = ?" if revision is not None else ""
    with store._read() as conn:
        row = conn.execute("SELECT * FROM source_descriptions WHERE source_id = ?" + exact
                           + " ORDER BY revision DESC LIMIT 1", [source_id, revision] if revision is not None
                           else [source_id]).fetchone()
    if row is None:
        return None
    return {"revision": row["revision"], "digest": row["digest"], "confirmed_at": row["confirmed_at"],
            **json.loads(row["payload"])}
