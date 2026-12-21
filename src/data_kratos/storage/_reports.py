"""One local store owns its reports. Session tombstones never cascade into them."""
import json
from datetime import datetime

from data_kratos.contracts.errors import Conflict, Unavailable
from data_kratos.contracts.ids import new_id
from data_kratos.storage import _artifacts, _branches, _engine


def _prior(conn, command, fingerprint):
    row = conn.execute("SELECT * FROM reports WHERE command_id=?", (command,)).fetchone()
    if row is None:
        return None
    if row["fingerprint"] != fingerprint:
        raise Conflict("同一保存操作不能更改内容")
    if row["deleted_at"]:
        raise Unavailable("报告已删除")
    return _identity(row)


def _identity(row):
    return {key: row[key] for key in ("report_id", "answer_id", "session_id", "created_at", "title")}


def retry(store, command, fingerprint):
    with store._read() as conn:
        return _prior(conn, command, fingerprint)


def commit(store, command, fingerprint, session, title, content, resources):
    with store._write() as conn:
        prior = _prior(conn, command, fingerprint)
        if prior:
            return prior
        _branches.require_live(conn, session)
        answer = content["answer_id"]
        if not conn.execute(f"SELECT 1 FROM answers a WHERE a.answer_id=? AND {_branches.ANSWER_SCOPE}",
                            (answer, session, session)).fetchone():
            raise Unavailable("原答复已删除，请重新查看保存范围")
        for digest in set(resources.values()):
            _artifacts.get(store.root, digest)
        created = _engine.now()
        title = title or datetime.fromisoformat(created).astimezone().strftime("分析报告 %Y-%m-%d %H:%M:%S")
        identity = new_id("report")
        conn.execute("INSERT INTO reports VALUES (?,?,?,?,?,?,?,?,?,NULL)",
                     (identity, command, fingerprint, session, answer, title, created,
                      _engine.canonical(content), _engine.canonical(resources)))
        return _prior(conn, command, fingerprint)


def _record(row):
    return {**_identity(row), "origin": row["origin"], "content": json.loads(row["content"]),
            "resources": json.loads(row["resources"])}


_SELECT = """SELECT r.*, CASE WHEN s.deleted_at IS NOT NULL THEN 'session_deleted'
    WHEN d.deleted_at IS NOT NULL THEN 'answer_deleted' ELSE 'available' END AS origin
    FROM reports r LEFT JOIN deleted_sessions s ON s.session_id=r.session_id
    LEFT JOIN answer_deliveries d ON d.answer_id=r.answer_id WHERE r.deleted_at IS NULL"""


def read(store, identity):
    with store._read() as conn:
        row = conn.execute(_SELECT + " AND r.report_id=?", (identity,)).fetchone()
    if not row:
        raise Unavailable("报告不存在或已删除")
    return _record(row)


def list_saved(store, query):
    with store._read() as conn:
        rows = conn.execute(_SELECT + " ORDER BY r.created_at DESC,r.rowid DESC")
        return [_record(row) for row in rows if query.casefold() in row["title"].casefold()]


def rename(store, identity, title):
    with store._write() as conn:
        if not conn.execute("UPDATE reports SET title=? WHERE report_id=? AND deleted_at IS NULL",
                            (title, identity)).rowcount:
            raise Unavailable("报告不存在或已删除")
    return {"report_id": identity, "title": title}


def delete(store, identity):
    with store._write() as conn:
        if not conn.execute("UPDATE reports SET deleted_at=coalesce(deleted_at,?) WHERE report_id=?",
                            (_engine.now(), identity)).rowcount:
            raise Unavailable("报告不存在")
    return {"report_id": identity, "deleted": True}
