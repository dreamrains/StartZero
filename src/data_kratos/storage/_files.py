"""本机用户的文件、精确版本和来源绑定。写入随来源指针在同一事务结算。"""

from __future__ import annotations

import json
from pathlib import Path

from data_kratos.contracts.errors import Unavailable
from data_kratos.contracts.ids import new_id
from data_kratos.storage import _engine


def record_version(conn, record: dict, previous: str | None) -> dict:
    prior = conn.execute(
        "SELECT v.file_id, v.version FROM source_files b JOIN file_versions v"
        " ON v.file_version_id = b.file_version_id WHERE b.source_id = ?", [previous]).fetchone()
    file_id = prior["file_id"] if prior else new_id("file")
    version = prior["version"] + 1 if prior else record["version"]
    file_version_id = new_id("file_version")
    if prior is None:
        conn.execute("INSERT INTO personal_files VALUES (?,?,?,?)",
                     [file_id, record["filename"], file_version_id, record["created_at"]])
    conn.execute(
        "INSERT INTO file_versions(file_version_id,file_id,version,filename,sha256,format,parser,worksheets,created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        [file_version_id, file_id, version, record["filename"], record["sha256"], record["format"],
         record["parser"], _engine.canonical(record["worksheets"]), record["created_at"]])
    conn.execute("INSERT INTO source_files VALUES (?,?,?,?)",
                 [record["source_id"], file_version_id, record.get("worksheet"),
                  _engine.canonical(record.get("table_info", {}))])
    if prior:
        conn.execute("UPDATE personal_files SET current_version_id = ? WHERE file_id = ?", [file_version_id, file_id])
    return {"file_id": file_id, "file_version_id": file_version_id}


def migrate_source_files(store) -> None:
    with store._write() as conn:
        rows = conn.execute(
            "SELECT s.* FROM sources s LEFT JOIN source_files b ON b.source_id = s.source_id"
            " WHERE b.source_id IS NULL ORDER BY s.session_id, s.name, s.version").fetchall()
        for item in rows:
            record = dict(item)
            previous = conn.execute(
                "SELECT source_id FROM sources WHERE session_id = ? AND name = ? AND version < ?"
                " ORDER BY version DESC LIMIT 1",
                [record["session_id"], record["name"], record["version"]]).fetchone()
            fmt = "tsv" if Path(record["filename"]).suffix.lower() == ".tsv" else "csv"
            record_version(conn, {**record, "format": fmt, "parser": "delimited@1", "worksheets": []},
                           previous["source_id"] if previous else None)


_VERSION = (
    "SELECT v.*, EXISTS(SELECT 1 FROM deleted_versions d WHERE d.file_version_id=v.file_version_id) AS deleted,"
    " EXISTS(SELECT 1 FROM effective_file_revocations a"
    " WHERE a.file_version_id = v.file_version_id) AS revoked FROM file_versions v")


def _version(row) -> dict:
    return {**{k:v for k,v in dict(row).items() if k != "deleted" or v}, "worksheets": json.loads(row["worksheets"]), "revoked": bool(row["revoked"])}


def read_file_version(store, file_id: str, file_version_id: str) -> dict | None:
    with store._read() as conn:
        row = conn.execute(_VERSION + " WHERE v.file_id = ? AND v.file_version_id = ?",
                           [file_id, file_version_id]).fetchone()
    return _version(row) if row else None


def list_personal_files(store) -> list[dict]:
    with store._read() as conn:
        files = [dict(row) | {"versions": []} for row in conn.execute(
            "SELECT * FROM personal_files ORDER BY created_at DESC, file_id")]
        files_by_id = {item["file_id"]: item for item in files}
        for row in conn.execute(_VERSION + " ORDER BY v.file_id, v.version DESC"):
            files_by_id[row["file_id"]]["versions"].append(_version(row))
    return files


def snapshot_session_files(store, session_id: str) -> tuple[str, list[dict]]:
    """同一 SQLite 读快照捕获全部候选身份，释放快照后才逐一核读权和原件。"""
    with store._read() as conn:
        conn.execute("BEGIN")
        if conn.execute("SELECT 1 FROM sessions WHERE session_id = ?", [session_id]).fetchone() is None:
            raise Unavailable("会话不存在")
        captured_at = _engine.now()
        rows = conn.execute(
            "SELECT 'source' AS kind, s.source_id AS identity, s.filename AS display_name FROM sources s"
            " LEFT JOIN source_files b ON s.source_id=b.source_id LEFT JOIN file_versions v USING(file_version_id)"
            " WHERE s.session_id = ? AND lower(s.filename) NOT LIKE '%.xlsx' AND coalesce(v.format,'') <> 'sqlite'"
            " UNION ALL SELECT 'result', result_id, name FROM results WHERE session_id = ?",
            [session_id, session_id]).fetchall()
    return captured_at, [dict(row) for row in rows]
