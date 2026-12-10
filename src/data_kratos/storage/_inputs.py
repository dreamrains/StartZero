"""运行补充的持久接收、消费与取回。"""

from data_kratos.contracts.errors import Denied, Unavailable
from data_kratos.storage import _engine
from data_kratos.storage._engine import Store


def _scoped_attempt(conn, session_id: str, attempt_id: str):
    row = conn.execute("SELECT session_id,state FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
    if row is None or row["session_id"] != session_id:
        raise Unavailable("当前会话没有该尝试")
    return row


def write_run_input(store: Store, session_id: str, attempt_id: str, input_id: str, text: str) -> dict:
    with store._write() as conn:
        attempt = _scoped_attempt(conn, session_id, attempt_id)
        existing = conn.execute("SELECT * FROM run_inputs WHERE input_id=?", (input_id,)).fetchone()
        if existing is None and attempt["state"] not in ("running", "drafted", "committing"):
            raise Denied("run_not_accepting_input", "当前尝试已结束、挂起或尚未领取，请发送独立请求")
        digest = _engine.digest_of({"attempt_id": attempt_id, "text": text})
        _engine.claim(conn, "run_inputs", "input_id", digest,
                      {"input_id": input_id, "attempt_id": attempt_id, "digest": digest, "text": text,
                       "state": "pending" if attempt["state"] == "running" else "follow_up",
                       "created_at": _engine.now()})
        return _input(conn.execute("SELECT * FROM run_inputs WHERE input_id=?", (input_id,)).fetchone())


def retrieve_run_input(store: Store, session_id: str, attempt_id: str, input_id: str) -> dict:
    with store._write() as conn:
        _scoped_attempt(conn, session_id, attempt_id)
        row = conn.execute("SELECT * FROM run_inputs WHERE attempt_id=? AND input_id=?", (attempt_id, input_id)).fetchone()
        if row is None:
            raise Unavailable("当前尝试没有该补充")
        if row["state"] == "applied":
            raise Denied("input_already_applied", "这条补充已经进入实际分析")
        conn.execute("UPDATE run_inputs SET state='retrieved' WHERE input_id=?", (input_id,))
        return {**_input(row), "state": "retrieved"}


def run_inputs(store: Store, attempt_id: str, *, pending: bool = False) -> list[dict]:
    with store._read() as conn:
        return _list(conn, attempt_id, pending)


def _list(conn, attempt_id, pending):
    clause = " AND state='pending'" if pending else ""
    rows = conn.execute(f"SELECT * FROM run_inputs WHERE attempt_id=?{clause} ORDER BY seq", (attempt_id,))
    return [_input(row) for row in rows]


def for_attempts(conn, attempt_ids):
    rows = conn.execute(
        "SELECT * FROM run_inputs WHERE attempt_id IN (SELECT value FROM json_each(?)) ORDER BY seq",
        (_engine.canonical(attempt_ids),))
    result = {}
    for row in rows:
        result.setdefault(row["attempt_id"], []).append(_input(row))
    return result


def has_pending(conn, attempt_id: str) -> bool:
    return conn.execute("SELECT 1 FROM run_inputs WHERE attempt_id=? AND state='pending' LIMIT 1",
                        (attempt_id,)).fetchone() is not None


def apply(conn, attempt_id: str, call_id: str, revisions: list[dict]) -> None:
    for revision in revisions:
        conn.execute("UPDATE run_inputs SET state='applied', call_id=? WHERE attempt_id=? AND input_id=?",
                     (call_id, attempt_id, revision["input_id"]))


def _input(row) -> dict:
    return {name: row[name] for name in ("input_id", "attempt_id", "text", "state", "call_id", "created_at")}
