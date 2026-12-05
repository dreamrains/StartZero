"""会话运行的存储操作实现：尝试、规范历史、事件与物理模型调用。"""

from __future__ import annotations

import json

from data_kratos.storage import _engine
from data_kratos.storage._engine import Store

_ATTEMPT_JSON = ("attachments", "budget", "facts")


def write_attempt(store: Store, attempt: dict) -> str:
    digest = _engine.digest_of({key: attempt[key] for key in ("request_id", "number", "question")})
    with store._write() as conn:
        return _engine.claim(conn, "attempts", "attempt_id", digest, {
            "attempt_id": attempt["attempt_id"], "session_id": attempt["session_id"],
            "request_id": attempt["request_id"], "number": attempt["number"], "state": attempt["state"],
            "question": attempt["question"], "attachments": _engine.canonical(attempt["attachments"]),
            "config_version": attempt["config_version"], "credential_version": attempt["credential_version"],
            "budget": _engine.canonical(attempt["budget"]), "facts": _engine.canonical(attempt["facts"]),
            "digest": digest, "stop_reason": attempt.get("stop_reason"), "created_at": attempt["created_at"],
            "finished_at": attempt.get("finished_at")})


def read_attempt(store: Store, attempt_id: str) -> dict | None:
    with store._read() as conn:
        row = conn.execute("SELECT * FROM attempts WHERE attempt_id = ?", [attempt_id]).fetchone()
    return _attempt(row) if row else None


def update_attempt(store: Store, attempt_id: str, changes: dict, expected_state: str | None = None) -> str:
    """条件写入：``expected_state`` 给出时只有当前状态仍相等才生效。返回 applied 或 changed。"""
    unknown = set(changes) - set(_ATTEMPT_COLUMNS)
    if unknown:
        raise ValueError(f"未知的尝试字段：{sorted(unknown)}")
    with store._write() as conn:
        assignments = ", ".join(f"{key} = ?" for key in changes)
        sql = f"UPDATE attempts SET {assignments} WHERE attempt_id = ?"
        if expected_state is not None:
            sql += " AND state = ?"
        params = [_engine.canonical(value) if key in _ATTEMPT_JSON else value for key, value in changes.items()]
        tail = [attempt_id] + ([expected_state] if expected_state is not None else [])
        cursor = conn.execute(sql, [*params, *tail])
    return "applied" if cursor.rowcount else "changed"


_ATTEMPT_COLUMNS = {"state", "facts", "budget", "attachments", "stop_reason", "finished_at"}


def request_attempts(store: Store, request_id: str) -> list[dict]:
    with store._read() as conn:
        rows = conn.execute("SELECT * FROM attempts WHERE request_id = ? ORDER BY number", [request_id]).fetchall()
    return [_attempt(row) for row in rows]


def _attempt(row) -> dict:
    attempt = {key: row[key] for key in ("attempt_id", "session_id", "request_id", "number", "state",
                                         "question", "config_version", "credential_version", "stop_reason",
                                         "created_at", "finished_at")}
    for key in _ATTEMPT_JSON:
        attempt[key] = json.loads(row[key])
    return attempt


def append_history(store: Store, session_id: str, attempt_id: str, request_id: str, messages: list[dict]) -> None:
    """规范历史按实际发生顺序追加；一次工具调用与其全部回包作为一组写入。"""
    with store._write() as conn:
        conn.executemany(
            "INSERT INTO history(session_id, attempt_id, request_id, role, payload, created_at) VALUES (?,?,?,?,?,?)",
            [(session_id, attempt_id, request_id, message["role"], _engine.canonical(message), _engine.now())
             for message in messages])


def read_history(store: Store, session_id: str, after_seq: int = 0) -> list[dict]:
    with store._read() as conn:
        rows = conn.execute("SELECT * FROM history WHERE session_id = ? AND seq > ? ORDER BY seq",
                            [session_id, after_seq]).fetchall()
    return [{"seq": row["seq"], "attempt_id": row["attempt_id"], "request_id": row["request_id"],
             "role": row["role"], "created_at": row["created_at"], "message": json.loads(row["payload"])}
            for row in rows]


def append_event(store: Store, session_id: str, attempt_id: str, kind: str, payload: dict) -> int:
    with store._write() as conn:
        cursor = conn.execute("INSERT INTO events(session_id, attempt_id, kind, payload, created_at) VALUES (?,?,?,?,?)",
                              [session_id, attempt_id, kind, _engine.canonical(payload), _engine.now()])
    return cursor.lastrowid


def read_events(store: Store, session_id: str, after_seq: int = 0) -> list[dict]:
    with store._read() as conn:
        rows = conn.execute("SELECT * FROM events WHERE session_id = ? AND seq > ? ORDER BY seq",
                            [session_id, after_seq]).fetchall()
    return [{"seq": row["seq"], "attempt_id": row["attempt_id"], "kind": row["kind"],
             "payload": json.loads(row["payload"]), "created_at": row["created_at"]} for row in rows]


def write_model_call(store: Store, record: dict) -> str:
    """每个物理请求一份记录：配置与凭据版本、脱敏的实际传输字段、终止与用量。"""
    with store._write() as conn:
        conn.execute(
            "INSERT INTO model_calls(call_id, session_id, attempt_id, request_id, purpose, step, config_version,"
            " credential_version, wire, request_sha, termination, usage, returned_model, upstream_id, detail,"
            " capacity, reply, started_at, finished_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [record["call_id"], record["session_id"], record["attempt_id"], record["request_id"],
             record["purpose"], record["step"], record["config_version"], record["credential_version"],
             _engine.canonical(record["wire"]), record["request_sha"], record["termination"],
             _engine.canonical(record["usage"]), record.get("returned_model"), record.get("upstream_id"),
             record.get("detail", ""), _engine.canonical(record["capacity"]), _engine.canonical(record["reply"]),
             record["started_at"], record["finished_at"]])
    return record["call_id"]


def list_model_calls(store: Store, session_id: str, request_id: str | None = None,
                     attempt_id: str | None = None) -> list[dict]:
    """按请求汇总即整轮实际派发；按尝试汇总看单次执行的派发。"""
    clause, params = "session_id = ?", [session_id]
    for column, value in (("request_id", request_id), ("attempt_id", attempt_id)):
        if value is not None:
            clause += f" AND {column} = ?"
            params.append(value)
    with store._read() as conn:
        rows = conn.execute(f"SELECT * FROM model_calls WHERE {clause} ORDER BY rowid", params).fetchall()
    return [{"call_id": row["call_id"], "attempt_id": row["attempt_id"], "request_id": row["request_id"],
             "purpose": row["purpose"], "step": row["step"], "config_version": row["config_version"],
             "credential_version": row["credential_version"], "wire": json.loads(row["wire"]),
             "request_sha": row["request_sha"], "termination": row["termination"],
             "usage": json.loads(row["usage"]), "returned_model": row["returned_model"],
             "upstream_id": row["upstream_id"], "detail": row["detail"],
             "capacity": json.loads(row["capacity"]), "reply": json.loads(row["reply"]),
             "started_at": row["started_at"], "finished_at": row["finished_at"]} for row in rows]
