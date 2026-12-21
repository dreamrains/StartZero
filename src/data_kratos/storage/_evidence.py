"""执行与结果登记的存储操作实现。"""

from __future__ import annotations

import json

from data_kratos.contracts.errors import Conflict, Denied
from data_kratos.storage import _engine
from data_kratos.storage._engine import Store


PRODUCT_KINDS = ("table", "chart", "value", "summary", "export")


def register_execution_result(store: Store, execution: dict, results: list[dict], *, named_table: dict | None = None) -> str:
    """执行回执与全部成员同一事务登记；登记完成后调用方才拿到可用引用。作者引用按尝试内顺序分配。"""
    digest = _engine.digest_of({"execution": execution, "results": results,
                               **({"named_table": named_table} if named_table else {})})
    with store._write() as conn:
        row = conn.execute("SELECT digest FROM executions WHERE execution_id = ?",
                           [execution["execution_id"]]).fetchone()
        if row is not None:
            if row["digest"] != digest:
                raise Conflict("同一执行身份已用不同结果登记", execution["execution_id"])
            return "exists"
        session = execution["session_id"]
        if named_table:
            current = _named_table(conn, session, named_table["name"])
            if current != named_table["replace_ref"]:
                raise Conflict("另存目标已存在或换版，请核对当前结果", "save_as")
            if conn.execute(
                "SELECT 1 FROM effective_source_revocations WHERE source_id IN (SELECT value FROM json_each(?))",
                [_engine.canonical(named_table["source_ids"])],
            ).fetchone():
                raise Denied("revoked", "连接的来源已撤销读取，未更新另存目标")
        highest = conn.execute(
            "SELECT MAX(CAST(substr(product_ref, 2) AS INTEGER)) AS n FROM results WHERE session_id = ?"
            " AND attempt_id = ?", [execution["session_id"], execution["attempt_id"]]).fetchone()
        number = (highest["n"] or 0) + 1
        conn.execute(
            "INSERT INTO executions(execution_id, session_id, attempt_id, request_id, call_id, mode, spec,"
            " inputs, status, digest, started_at, finished_at, receipt, error) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [execution["execution_id"], execution["session_id"], execution["attempt_id"], execution["request_id"],
             execution["call_id"], execution["mode"], _engine.canonical(execution["spec"]),
             _engine.canonical(execution["inputs"]), execution["status"], digest, execution["started_at"],
             execution["finished_at"], _engine.canonical(execution["receipt"]),
             _engine.canonical(execution["error"]) if execution.get("error") else None])
        for item in results:
            citable = item["kind"] in PRODUCT_KINDS
            conn.execute(
                "INSERT INTO results(result_id, execution_id, session_id, attempt_id, name, kind, artifact_sha,"
                " depends, parents, meta, product_ref, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                [item["result_id"], execution["execution_id"], execution["session_id"], execution["attempt_id"],
                 item["name"], item["kind"], item["artifact_sha"], _engine.canonical(item["depends"]),
                 _engine.canonical(item["parents"]), _engine.canonical(item["meta"]),
                 f"p{number}" if citable else None, _engine.now()])
            number += citable
        if named_table:
            conn.execute(
                "INSERT INTO named_tables VALUES (?, ?, ?) ON CONFLICT(session_id,name)"
                " DO UPDATE SET result_id=excluded.result_id",
                [session, named_table["name"], named_table["result_id"]])
    return "applied"


def _named_table(conn, session_id, name):
    row = conn.execute("SELECT result_id FROM named_tables WHERE session_id=? AND name=?", [session_id, name]).fetchone()
    return row["result_id"] if row else None


def named_table_ref(store, session_id: str, name: str) -> str | None:
    with store._read() as conn:
        return _named_table(conn, session_id, name)


def find_preparation(store: Store, session_id: str, key: str, *, columns=False) -> list[dict]:
    """Only complete, deterministic operations explicitly marked by analysis are reusable."""
    with store._read() as conn:
        if columns:
            return [_result(r) for r in conn.execute(
                "SELECT r.* FROM executions e JOIN results r ON e.execution_id=r.execution_id "
                "WHERE e.session_id=? AND e.request_id NOT IN (SELECT request_id FROM answers JOIN answer_deliveries USING(answer_id) WHERE deleted_at IS NOT NULL) AND e.status='completed' AND r.kind='summary' "
                "AND json_extract(e.receipt,'$.column_key')=? ORDER BY e.rowid DESC", [session_id, key])]
        row = conn.execute(
            "SELECT execution_id FROM executions WHERE session_id=? AND request_id NOT IN (SELECT request_id FROM answers JOIN answer_deliveries USING(answer_id) WHERE deleted_at IS NOT NULL) AND status='completed' AND mode='method' "
            "AND json_extract(receipt,'$.preparation_key')=? ORDER BY rowid DESC LIMIT 1",
            [session_id, key]).fetchone()
        if not row:
            return []
        return [_result(r) for r in conn.execute(
            "SELECT * FROM results WHERE execution_id=? ORDER BY rowid", [row["execution_id"]])]


def failed_method_ids(store: Store, session_id: str, attempt_id: str) -> list[str]:
    with store._read() as conn:
        return [row[0] for row in conn.execute(
            "SELECT execution_id FROM executions WHERE session_id=? AND attempt_id=? "
            "AND mode='method' AND status='failed' ORDER BY rowid", [session_id, attempt_id])]


def read_execution(store: Store, execution_id: str) -> dict | None:
    with store._read() as conn:
        row = conn.execute("SELECT * FROM executions WHERE execution_id = ?", [execution_id]).fetchone()
    if row is None:
        return None
    return {"execution_id": row["execution_id"], "session_id": row["session_id"],
            "attempt_id": row["attempt_id"], "request_id": row["request_id"], "call_id": row["call_id"],
            "mode": row["mode"], "status": row["status"], "started_at": row["started_at"],
            "finished_at": row["finished_at"], "spec": json.loads(row["spec"]),
            "inputs": json.loads(row["inputs"]), "receipt": json.loads(row["receipt"]),
            "error": json.loads(row["error"]) if row["error"] else None}


def read_result(store: Store, result_id: str) -> dict | None:
    with store._read() as conn:
        row = conn.execute(
            "SELECT r.*, d.deleted_at FROM results r LEFT JOIN answers a USING(attempt_id)"
            " LEFT JOIN answer_deliveries d USING(answer_id) WHERE r.result_id = ?", [result_id]).fetchone()
    return _result(row) if row else None


def list_attempt_results(store: Store, session_id: str, attempt_id: str) -> list[dict]:
    """按作者引用顺序列出尝试内全部登记结果。"""
    with store._read() as conn:
        rows = conn.execute(
            "SELECT * FROM results WHERE session_id = ? AND attempt_id = ? ORDER BY rowid",
            [session_id, attempt_id]).fetchall()
    return [_result(row) for row in rows]


def _result(row) -> dict:
    return {**({"deleted": True} if "deleted_at" in row.keys() and row["deleted_at"] else {}),
            "result_id": row["result_id"], "execution_id": row["execution_id"],
            "session_id": row["session_id"], "attempt_id": row["attempt_id"], "name": row["name"],
            "kind": row["kind"], "artifact_sha": row["artifact_sha"], "depends": json.loads(row["depends"]),
            "parents": json.loads(row["parents"]), "meta": json.loads(row["meta"]),
            "product_ref": row["product_ref"], "created_at": row["created_at"]}
