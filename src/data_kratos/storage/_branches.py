"""Atomic branch membership and session tombstones."""

from data_kratos.contracts.errors import Conflict, Unavailable
from data_kratos.contracts.ids import new_id
from data_kratos.storage import _engine


ANSWER_SCOPE = """a.answer_id NOT IN (SELECT answer_id FROM answer_deliveries WHERE deleted_at IS NOT NULL)
    AND (a.session_id = ? OR EXISTS (
    SELECT 1 FROM branch_answers b WHERE b.session_id = ? AND b.answer_id = a.answer_id))"""


def fork_session(store, parent_id: str, answer_id: str, include_answer: bool, command_id: str) -> dict:
    with store._write() as conn:
        prior = conn.execute("SELECT * FROM session_branches WHERE command_id = ?", (command_id,)).fetchone()
        if prior is not None:
            if (prior["parent_id"], prior["anchor_answer"], prior["include_answer"]) != (parent_id, answer_id, include_answer):
                raise Conflict("分支命令已用不同内容登记", "command_id")
            return {"session_id": prior["session_id"]}
        require_live(conn, parent_id)
        # Inherited requests precede the child's own requests. A late answer keeps its request's position.
        anchor = conn.execute(
            f"""SELECT r.rowid FROM answers a JOIN requests r USING(request_id)
                WHERE a.answer_id = ? AND {ANSWER_SCOPE}""", (answer_id, parent_id, parent_id)).fetchone()
        if anchor is None:
            raise Unavailable("当前会话没有指定的正式答复")
        child = new_id("session")
        conn.execute("INSERT INTO sessions VALUES (?, ?)", (child, _engine.now()))
        conn.execute("INSERT INTO session_branches VALUES (?, ?, ?, ?, ?)",
                     (child, parent_id, answer_id, include_answer, command_id))
        conn.execute("INSERT INTO session_projects SELECT ?, project_id FROM session_projects WHERE session_id = ?",
                     (child, parent_id))
        cutoff = anchor[0] + int(include_answer)
        conn.execute(
            f"""INSERT INTO branch_answers
                SELECT ?, a.answer_id FROM answers a JOIN requests r USING(request_id)
                WHERE r.rowid < ? AND {ANSWER_SCOPE}""",
            (child, cutoff, parent_id, parent_id))
        _inherit_results(conn, parent_id, child)
    return {"session_id": child}


def _inherit_results(conn, parent_id: str, child: str) -> None:
    conn.execute(
        """WITH RECURSIVE
           allowed AS (
               SELECT result_id FROM results WHERE session_id = ?
               UNION SELECT result_id FROM branch_results WHERE session_id = ?
           ),
           inherited(result_id) AS (
               SELECT p.value FROM branch_answers b JOIN answers a USING(answer_id), json_each(a.products) p
               WHERE b.session_id = ?
               UNION
               SELECT p.value FROM inherited i JOIN results r USING(result_id), json_each(r.parents) p
               WHERE r.result_id IN allowed
               UNION
               SELECT json_extract(r.meta, '$.denominator.ref')
               FROM inherited i JOIN results r USING(result_id) WHERE r.result_id IN allowed
           )
           INSERT INTO branch_results SELECT ?, result_id FROM inherited WHERE result_id IN allowed""",
        (parent_id, parent_id, child, child))


def branch_has_answer(store, session_id: str, answer_id: str) -> bool:
    with store._read() as conn:
        return conn.execute("SELECT 1 FROM branch_answers WHERE session_id = ? AND answer_id = ?",
                            (session_id, answer_id)).fetchone() is not None


def branch_has_result(store, session_id: str, result_id: str) -> bool:
    with store._read() as conn:
        return conn.execute(
            """SELECT 1 FROM branch_results WHERE session_id = :sid AND result_id = :ref
               UNION ALL
               SELECT 1 FROM branch_answers b JOIN answers a USING(answer_id)
               JOIN results r ON r.session_id = a.session_id AND r.attempt_id = a.attempt_id
               WHERE b.session_id = :sid AND r.result_id = :ref AND r.created_at <= a.created_at""",
            {"sid": session_id, "ref": result_id}).fetchone() is not None


def require_live(conn, session_id: str) -> None:
    if conn.execute("SELECT 1 FROM deleted_sessions WHERE session_id = ?", (session_id,)).fetchone():
        raise Unavailable("该会话已删除")


def require_live_session(store, session_id: str) -> None:
    with store._read() as conn:
        require_live(conn, session_id)


def delete_session(store, session_id: str) -> list[str]:
    """Hide the session and stop unfinished attempts in the same write transaction."""
    with store._write() as conn:
        if conn.execute("SELECT 1 FROM sessions WHERE session_id = ?", (session_id,)).fetchone() is None:
            raise Unavailable("没有这个会话")
        timestamp = _engine.now()
        conn.execute("INSERT OR IGNORE INTO deleted_sessions VALUES (?, ?)", (session_id, timestamp))
        conn.execute("DELETE FROM run_queue WHERE attempt_id IN (SELECT attempt_id FROM attempts WHERE session_id = ?)",
                     (session_id,))
        stopped = conn.execute(
            """UPDATE attempts SET state = 'cancelled', stop_reason = 'session_deleted', finished_at = ?
               WHERE session_id = ? AND state IN ('queued', 'running', 'drafted', 'committing', 'awaiting_confirmation')
               RETURNING attempt_id""",
            (timestamp, session_id)).fetchall()
        conn.execute("UPDATE cards SET state = 'cancelled' WHERE session_id = ? AND state = 'pending'", (session_id,))
    return [row["attempt_id"] for row in stopped]
