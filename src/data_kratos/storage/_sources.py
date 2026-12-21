"""来源相关的存储操作实现。"""

from __future__ import annotations

import json
import sqlite3

from data_kratos.contracts.errors import Conflict, Denied, Unavailable
from data_kratos.storage import _engine, _files
from data_kratos.storage._engine import Store

_FIELDS = "SELECT s.*, b.file_version_id, b.worksheet, b.table_info, v.file_id, v.parser, v.format"
_FROM = (" FROM sources s LEFT JOIN source_files b ON b.source_id = s.source_id"
         " LEFT JOIN file_versions v ON v.file_version_id = b.file_version_id")
_SOURCE = _FIELDS + _FROM


def write_source_version(store: Store, record: dict, expected_current: int | None) -> str:
    """同一事务写来源版本并切换当前指针。``expected_current`` 是调用方读到的指针；已变返回 changed。"""
    try:
        with store._write() as conn:
            prior = _current_source(conn, record["session_id"], record["name"])
            current = prior["version"] if prior else None
            if current != expected_current:
                return "changed"
            _insert_version(conn, record, prior)
    except sqlite3.IntegrityError as error:
        raise Unavailable(f"来源版本未能登记：{error}") from error
    return "applied"


def _current_source(conn, session_id: str, name: str):
    return conn.execute("SELECT s.source_id, p.version FROM source_pointers p JOIN sources s"
                        " ON s.session_id=p.session_id AND s.name=p.name AND s.version=p.version"
                        " WHERE p.session_id=? AND p.name=?", [session_id, name]).fetchone()


def _insert_version(conn, record: dict, prior) -> None:
    _insert_source(conn, record)
    record.update(_files.record_version(conn, record, prior["source_id"] if prior else None))


def _insert_source(conn, record: dict) -> None:
    conn.execute(
        "INSERT INTO sources(source_id, session_id, name, version, filename, sha256, columns,"
        " row_count, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        [record["source_id"], record["session_id"], record["name"], record["version"],
         record["filename"], record["sha256"], _engine.canonical(record["columns"]),
         record["row_count"], record["created_at"]])
    conn.execute(
        "INSERT INTO source_pointers(session_id, name, version) VALUES (?,?,?) "
        "ON CONFLICT(session_id, name) DO UPDATE SET version = excluded.version",
        [record["session_id"], record["name"], record["version"]])


def _command_result(conn, command_id: str, inputs: dict) -> dict | None:
    row = conn.execute("SELECT digest,response FROM source_commands WHERE command_id = ?", (command_id,)).fetchone()
    if row is None:
        return None
    if row["digest"] != _engine.digest_of(inputs):
        raise Conflict("来源命令已用不同内容登记", "command_id")
    return json.loads(row["response"])


def _record_command(conn, command_id: str, inputs: dict, result: dict) -> None:
    conn.execute("INSERT INTO source_commands(command_id,digest,response) VALUES (?,?,?)",
                 (command_id, _engine.digest_of(inputs), _engine.canonical(result)))


def bound_source(store: Store, command_id: str, inputs: dict) -> dict | None:
    with store._read() as conn:
        result = _command_result(conn, command_id, inputs)
        if result is None:
            return None
        return _source(conn.execute(_SOURCE + " WHERE s.source_id = ?", (result["source_id"],)).fetchone())


def begin_sqlite_query(store: Store, command_id: str, inputs: dict, source_id: str,
                       expected_version: int | None) -> dict | None:
    digest = _engine.digest_of(inputs)
    with store._write() as conn:
        past = conn.execute("SELECT * FROM source_queries WHERE command_id=?", [command_id]).fetchone()
        if past is not None:
            if past["digest"] != digest:
                raise Conflict("查询命令已用不同内容登记", "command_id")
            if past["status"] != "completed":
                raise Conflict(past["failure"] or "该查询命令仍在执行或已中断")
            return _source(conn.execute(_SOURCE + " WHERE s.source_id=?", [past["snapshot_source_id"]]).fetchone())
        _require_sqlite_parent(conn, inputs["session_id"], source_id)
        _snapshot_target(conn, inputs["session_id"], inputs["name"], expected_version)
        conn.execute("INSERT INTO source_queries(command_id,digest,parent_source_id,started_at) VALUES (?,?,?,?)",
                     [command_id, digest, source_id, _engine.now()])
    return None


def _require_sqlite_parent(conn, session_id: str, source_id: str) -> None:
    if conn.execute("SELECT 1 FROM effective_source_revocations WHERE source_id=?", [source_id]).fetchone():
        raise Denied("revoked", "数据库来源已撤销读取")
    if conn.execute("SELECT 1 FROM deleted_sessions WHERE session_id=?", [session_id]).fetchone():
        raise Denied("deleted_session", "目标会话已删除")


def _snapshot_target(conn, session_id: str, name: str, expected_version: int | None):
    prior = _current_source(conn, session_id, name)
    if (prior["version"] if prior else None) != expected_version:
        raise Conflict("快照目标已存在或换版，请核对当前版本", reason="snapshot_changed")
    if prior:
        existing = conn.execute(_SOURCE + " WHERE s.source_id=?", [prior["source_id"]]).fetchone()
        if existing["format"] != "sqlite-snapshot":
            raise Conflict("该名称属于其它来源，请为快照选用新名称", reason="snapshot_name_taken")
    return prior


def mark_sqlite_query(store: Store, command_id: str, failure: str | None = None) -> None:
    with store._write() as conn:
        if failure is None:
            conn.execute("UPDATE source_queries SET executed=1 WHERE command_id=?", [command_id])
        else:
            conn.execute("UPDATE source_queries SET status='failed',failure=? WHERE command_id=? AND status='pending'",
                         [failure, command_id])


def finish_sqlite_query(store: Store, command_id: str, record: dict, expected_version: int | None,
                        stopped) -> None:
    with store._write() as conn:
        query = conn.execute("SELECT parent_source_id FROM source_queries WHERE command_id=?", [command_id]).fetchone()
        _require_sqlite_parent(conn, record["session_id"], query["parent_source_id"])
        prior = _snapshot_target(conn, record["session_id"], record["name"], expected_version)
        if stopped():
            raise Unavailable("查询已停止或超时", reason="sqlite_query_stopped")
        _insert_version(conn, record, prior)
        conn.execute("UPDATE source_queries SET status='completed',snapshot_source_id=? WHERE command_id=?",
                     [record["source_id"], command_id])


def bind_source(store: Store, command_id: str, inputs: dict, record: dict) -> dict:
    with store._write() as conn:
        past = _command_result(conn, command_id, inputs)
        if past is not None:
            return _source(conn.execute(_SOURCE + " WHERE s.source_id = ?", (past["source_id"],)).fetchone())
        session = inputs["session_id"]
        if not conn.execute("SELECT 1 FROM sessions WHERE session_id = ?", (session,)).fetchone():
            raise Unavailable("目标会话不存在")
        version = (inputs["file_version_id"], inputs["file_id"])
        expected = conn.execute("SELECT sha256 FROM file_versions WHERE file_version_id = ? AND file_id = ?", version).fetchone()
        if not expected or expected["sha256"] != record["sha256"]:
            raise Unavailable("没有这个原件版本")
        if conn.execute("SELECT 1 FROM effective_file_revocations WHERE file_version_id = ?", version[:1]).fetchone():
            raise Denied("revoked", "文件版本已撤销读取")
        taken = {row["name"] for row in conn.execute("SELECT name FROM source_pointers WHERE session_id = ?", (session,))}
        base = record["name"]
        ordinal = 2
        while record["name"] in taken:
            record["name"] = f"{base} ({ordinal})"
            ordinal += 1
        _insert_source(conn, record)
        conn.execute("INSERT INTO source_files VALUES (?,?,?,?)", (
            record["source_id"], inputs["file_version_id"], record["worksheet"], _engine.canonical(record["table_info"])))
        _record_command(conn, command_id, inputs, {"source_id": record["source_id"]})
    return record


def remove_binding(store: Store, command_id: str, session_id: str, source_id: str) -> dict:
    inputs = {"action": "remove", "session_id": session_id, "source_id": source_id}
    with store._write() as conn:
        prior = _command_result(conn, command_id, inputs)
        if prior is not None:
            return prior
        record = conn.execute("SELECT session_id FROM sources WHERE source_id = ?", (source_id,)).fetchone()
        if record is None:
            raise Unavailable("来源绑定不存在")
        if record["session_id"] != session_id:
            raise Denied("other_session", "该来源属于其他会话")
        conn.execute("INSERT OR IGNORE INTO source_binding_revocations VALUES (?,?)", (source_id, _engine.now()))
        result = {"source_id": source_id, "revoked": True}
        _record_command(conn, command_id, inputs, result)
    return result


def revoke_file_version(store: Store, command_id: str, file_id: str, file_version_id: str, *, delete=False) -> dict:
    inputs = {"action": "delete_version" if delete else "revoke_version", "file_id": file_id, "file_version_id": file_version_id}
    with store._write() as conn:
        prior = _command_result(conn, command_id, inputs)
        if prior is not None:
            return prior
        if not conn.execute("SELECT 1 FROM file_versions WHERE file_id = ? AND file_version_id = ?",
                            (file_id, file_version_id)).fetchone():
            raise Unavailable("没有这个原件版本")
        conn.execute("INSERT OR IGNORE INTO file_version_revocations VALUES (?,?)", (file_version_id, _engine.now()))
        if delete:
            conn.execute("INSERT OR IGNORE INTO deleted_versions VALUES (?,?)", (file_version_id, _engine.now()))
        result = {"file_id": file_id, "file_version_id": file_version_id, "revoked": True, **({"deleted": True} if delete else {})}
        _record_command(conn, command_id, inputs, result)
    return result


def write_source_import(store: Store, session_id: str, ticket_id: str, payload: dict) -> None:
    digest = _engine.digest_of({"session_id": session_id, **payload})
    try:
        with store._write() as conn:
            existing = conn.execute("SELECT digest FROM source_imports WHERE ticket_id=?", [ticket_id]).fetchone()
            if existing:
                if existing["digest"] != digest:
                    raise Conflict("导入命令已用不同内容登记", "command_id", reason="import_command_conflict")
                return
            target = None
            replace_name = payload["replace_name"]
            if replace_name is not None:
                current = _current_source(conn, session_id, replace_name)
                if current is None:
                    raise Unavailable(f"当前会话没有名为 {replace_name} 的来源", reason="import_target_missing")
                expected = payload["expected_version"]
                if expected is not None and current["version"] != expected:
                    raise Conflict("目标已换版，请重新打开当前记录", reason="import_target_changed")
                target = {"name": replace_name, "source_id": current["source_id"]}
            _engine.claim(conn, "source_imports", "ticket_id", digest, {
                "ticket_id": ticket_id, "session_id": session_id, "digest": digest,
                "payload": _engine.canonical({**payload, "target": target}), "created_at": _engine.now(),
            })
    except sqlite3.IntegrityError as error:
        raise Unavailable("导入的目标会话不存在", reason="session_unavailable") from error


def _import_ticket(conn, session_id: str, ticket_id: str) -> dict:
    row = conn.execute("SELECT * FROM source_imports WHERE session_id = ? AND ticket_id = ?",
                       [session_id, ticket_id]).fetchone()
    if row is None:
        raise Unavailable("当前会话没有这个导入票据", reason="import_ticket_missing")
    return {"ticket_id": ticket_id, "result_source_id": row["result_source_id"], **json.loads(row["payload"])}


def read_source_import(store: Store, session_id: str, ticket_id: str) -> dict:
    with store._read() as conn:
        return _import_ticket(conn, session_id, ticket_id)


def finish_source_import(store: Store, session_id: str, ticket_id: str, record: dict) -> dict:
    with store._write() as conn:
        ticket = _import_ticket(conn, session_id, ticket_id)
        if ticket["result_source_id"] is not None:
            result = _source(conn.execute(_SOURCE + " WHERE s.source_id = ?", [ticket["result_source_id"]]).fetchone())
            if result["worksheet"] != record.get("worksheet"):
                raise Conflict("此导入票据已选定其他工作表", reason="import_sheet_selected")
            return result
        name = ticket["name"]
        target = ticket["target"]
        if target:
            prior = _current_source(conn, session_id, target["name"])
            if not prior or prior["source_id"] != target["source_id"]:
                raise Conflict("目标已换版，请重新打开当前记录", reason="import_target_changed")
            name = target["name"]
        else:
            prior = None
            existing = {row["name"] for row in conn.execute("SELECT name FROM source_pointers WHERE session_id=?",
                                                            [session_id])}
            ordinal = 2
            while name in existing:
                name = f"{ticket['name']} ({ordinal})"
                ordinal += 1
        record.update(name=name, version=(prior["version"] + 1 if prior else 1))
        _insert_version(conn, record, prior)
        conn.execute("UPDATE source_imports SET result_source_id = ? WHERE ticket_id = ? AND session_id = ?",
                     [record["source_id"], ticket_id, session_id])
    return record


def read_pointer(store: Store, session_id: str, name: str) -> int | None:
    with store._read() as conn:
        row = conn.execute("SELECT version FROM source_pointers WHERE session_id = ? AND name = ?",
                           [session_id, name]).fetchone()
    return row["version"] if row else None


def read_source_version(store: Store, session_id: str, name: str, version: int) -> dict | None:
    with store._read() as conn:
        row = conn.execute(_SOURCE + " WHERE s.session_id = ? AND s.name = ? AND s.version = ?",
                           [session_id, name, version]).fetchone()
    return _source(row) if row else None


def read_source(store: Store, source_id: str) -> dict | None:
    with store._read() as conn:
        row = conn.execute(_SOURCE + " WHERE s.source_id = ?", [source_id]).fetchone()
    return _source(row) if row else None


def list_session_sources(store: Store, session_id: str) -> list[dict]:
    """会话内各名称的当前版本。"""
    with store._read() as conn:
        rows = conn.execute(
            _FIELDS + ", (SELECT MAX(d.revision) FROM source_descriptions d WHERE d.source_id=s.source_id)"
            " AS description_revision" + _FROM + " JOIN source_pointers p ON s.session_id = p.session_id"
            " AND s.name = p.name AND s.version = p.version WHERE p.session_id = ? ORDER BY s.name",
            [session_id]).fetchall()
    return [{**_source(row), "description_revision": row["description_revision"]} for row in rows]


def exact_source_binding(store: Store, session_id: str, original: dict) -> dict | None:
    if original["file_version_id"] is None:
        return None
    with store._read() as conn:
        row = conn.execute(
            _SOURCE + " WHERE s.session_id = ? AND b.file_version_id = ? AND b.worksheet IS ? AND s.sha256 = ?"
            " AND NOT EXISTS (SELECT 1 FROM effective_source_revocations a WHERE a.source_id = s.source_id)"
            " ORDER BY s.rowid LIMIT 1",
            (session_id, original["file_version_id"], original["worksheet"], original["sha256"])).fetchone()
    return _source(row) if row else None


def _source(row: sqlite3.Row) -> dict:
    return {"source_id": row["source_id"], "session_id": row["session_id"], "name": row["name"],
            "version": row["version"], "filename": row["filename"], "sha256": row["sha256"],
            "columns": json.loads(row["columns"]), "row_count": row["row_count"],
            "created_at": row["created_at"], "file_id": row["file_id"], "file_version_id": row["file_version_id"],
            "worksheet": row["worksheet"], "table_info": json.loads(row["table_info"] or "{}"),
            "parser": row["parser"], "format": row["format"]}


def write_source_authorization(store: Store, source_id: str, revoked_at: str) -> str:
    """只写一次；重复撤权保留首次生效时刻。"""
    with store._write() as conn:
        cursor = conn.execute("INSERT OR IGNORE INTO source_authorization(source_id, revoked_at) VALUES (?,?)",
                              [source_id, revoked_at])
    return "applied" if cursor.rowcount else "exists"


def read_source_authorization(store: Store, source_id: str) -> dict | None:
    with store._read() as conn:
        row = conn.execute(
            """SELECT revoked_at, EXISTS(SELECT 1 FROM source_binding_revocations b WHERE b.source_id=r.source_id)
               AND NOT EXISTS(SELECT 1 FROM source_files b JOIN file_read_revocations f USING(file_version_id)
                              WHERE b.source_id=r.source_id) AS removed,
               EXISTS(SELECT 1 FROM source_files b JOIN deleted_versions d USING(file_version_id)
               WHERE b.source_id=r.source_id) AS deleted FROM effective_source_revocations r
               WHERE source_id = ? ORDER BY revoked_at LIMIT 1""", [source_id]).fetchone()
    return {"revoked_at": row["revoked_at"], **({"deleted": True} if row["deleted"] else {}),
            **({"removed": True} if row["removed"] else {})} if row else None


def sources_are_readable(store: Store, session_id: str, source_ids: set[str]) -> bool:
    """在同一读快照核对整组精确源版的归属和当前授权。"""
    if not source_ids:
        return True
    with store._read() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM sources s JOIN json_each(?) ids ON ids.value = s.source_id"
            " LEFT JOIN effective_source_revocations a ON a.source_id = s.source_id"
            " WHERE s.session_id = ? AND a.source_id IS NULL",
            (json.dumps(sorted(source_ids)), session_id),
        ).fetchone()[0]
    return count == len(source_ids)


def write_source_description(store: Store, source_id: str, expected_revision: int,
                             payload: dict) -> str:
    """追加一版已确认说明。当前生效修订不等于预期时返回 changed，零写入。"""
    digest = _engine.digest_of(payload)
    with store._write() as conn:
        active = conn.execute(
            "SELECT 1 FROM sources s JOIN source_pointers p"
            " ON p.session_id=s.session_id AND p.name=s.name AND p.version=s.version"
            " LEFT JOIN effective_source_revocations a ON a.source_id=s.source_id WHERE s.source_id=? AND a.source_id IS NULL",
            [source_id]).fetchone()
        if not active:
            return "changed"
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
