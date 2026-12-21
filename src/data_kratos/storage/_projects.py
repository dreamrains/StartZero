"""Persistent projects and conditional session assignment."""

import json

from data_kratos.contracts.errors import Conflict, Unavailable
from data_kratos.contracts.ids import new_id
from data_kratos.storage import _branches, _engine


# Keep immutable project creation records for relocation verification. A removal
# receipt retires that identity permanently, including for stale assignment requests.
_ACTIVE = """NOT EXISTS (SELECT 1 FROM project_commands c
                         WHERE json_extract(c.response, '$.removed_project_id') = projects.project_id)"""


def remove_project(store, command_id: str, project_id: str) -> dict:
    digest = _engine.digest_of({"action": "remove", "project_id": project_id})
    with store._write() as conn:
        prior = _receipt(conn, command_id, digest)
        if prior is not None:
            return prior
        count = conn.execute("DELETE FROM session_projects WHERE project_id=?", (project_id,)).rowcount
        result = {"removed_project_id": project_id, "unassigned": count}
        _save_receipt(conn, command_id, digest, result)
        return result


def list_projects(store) -> list[dict]:
    with store._read() as conn:
        return [dict(row) for row in conn.execute(f"SELECT * FROM projects WHERE {_ACTIVE} ORDER BY rowid")]


def create_session(store, project_id: str | None = None, command_id: str | None = None) -> str:
    digest = _engine.digest_of({"action": "session", "project_id": project_id})
    with store._write() as conn:
        if command_id is not None and (prior := _receipt(conn, command_id, digest)) is not None:
            return prior["session_id"]
        if project_id is not None and conn.execute(
                f"SELECT 1 FROM projects WHERE project_id = ? AND {_ACTIVE}", (project_id,)).fetchone() is None:
            raise Unavailable("没有这个项目")
        session_id = new_id("session")
        conn.execute("INSERT INTO sessions VALUES (?, ?)", (session_id, _engine.now()))
        if project_id is not None:
            conn.execute("INSERT INTO session_projects VALUES (?, ?)", (session_id, project_id))
        if command_id is not None:
            _save_receipt(conn, command_id, digest, {"session_id": session_id})
    return session_id


def create_project(store, command_id: str, name: str) -> dict:
    digest = _engine.digest_of({"action": "create", "name": name})
    with store._write() as conn:
        prior = _receipt(conn, command_id, digest)
        if prior is not None:
            return prior
        project = {"project_id": new_id("project"), "name": name, "created_at": _engine.now()}
        conn.execute("INSERT INTO projects(project_id,name,created_at) VALUES (:project_id,:name,:created_at)", project)
        _save_receipt(conn, command_id, digest, project)
    return project


def assign_project(store, command_id: str, session_id: str, project_id: str | None,
                   expected_project_id: str | None) -> dict:
    result = {"session_id": session_id, "project_id": project_id}
    digest = _engine.digest_of({"action": "assign", **result, "expected_project_id": expected_project_id})
    with store._write() as conn:
        _branches.require_live(conn, session_id)
        prior = _receipt(conn, command_id, digest)
        if prior is not None:
            return prior
        session = conn.execute(
            """SELECT p.project_id FROM sessions s
               LEFT JOIN session_projects p USING(session_id) WHERE s.session_id = ?""", (session_id,)
        ).fetchone()
        if session is None:
            raise Unavailable("没有这个会话")
        if session["project_id"] != expected_project_id:
            raise Conflict("会话的项目归属已更新，请刷新后重试", "expected_project_id", reason="project_changed")
        if project_id is None:
            conn.execute("DELETE FROM session_projects WHERE session_id = ?", (session_id,))
        else:
            if conn.execute(f"SELECT 1 FROM projects WHERE project_id = ? AND {_ACTIVE}", (project_id,)).fetchone() is None:
                raise Unavailable("没有这个项目")
            conn.execute(
                """INSERT INTO session_projects(session_id,project_id) VALUES (?,?)
                   ON CONFLICT(session_id) DO UPDATE SET project_id = excluded.project_id""", (session_id, project_id)
            )
        _save_receipt(conn, command_id, digest, result)
    return result


def session_assignments(conn, session_end: int) -> dict:
    return dict(conn.execute(
        """SELECT p.session_id, p.project_id FROM session_projects p JOIN sessions s USING(session_id)
           WHERE s.rowid <= ?""", (session_end,)))


def assignments_readable(conn, original: dict, session_end: int, command_end: int) -> bool:
    expected = dict(original)
    # Apply changes in commit order: moving a session after removing its project
    # must take precedence over the earlier bulk unassignment.
    for session_id, project_id, removed in conn.execute(
        """SELECT s.session_id, json_extract(c.response, '$.project_id'),
                  json_extract(c.response, '$.removed_project_id')
           FROM project_commands c LEFT JOIN sessions s ON s.session_id = json_extract(c.response, '$.session_id')
           WHERE c.rowid > ? AND (json_extract(c.response, '$.removed_project_id') IS NOT NULL
                 OR (s.rowid <= ? AND json_type(c.response, '$.project_id') IS NOT NULL))
           ORDER BY c.rowid""", (command_end, session_end)):
        if removed is not None:
            expected = {sid: pid for sid, pid in expected.items() if pid != removed}
        elif project_id is None:
            expected.pop(session_id, None)
        else:
            expected[session_id] = project_id
    return session_assignments(conn, session_end) == expected


def _receipt(conn, command_id: str, digest: str) -> dict | None:
    row = conn.execute("SELECT digest,response FROM project_commands WHERE command_id = ?", (command_id,)).fetchone()
    if row is None:
        return None
    if row["digest"] != digest:
        raise Conflict("项目命令已用不同内容登记", "command_id")
    return json.loads(row["response"])


def _save_receipt(conn, command_id: str, digest: str, response: dict) -> None:
    conn.execute("INSERT INTO project_commands(command_id,digest,response) VALUES (?,?,?)",
                 (command_id, digest, _engine.canonical(response)))
