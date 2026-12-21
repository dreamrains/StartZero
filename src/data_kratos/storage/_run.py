"""会话运行的存储操作实现：尝试、规范历史、事件与物理模型调用。"""

from __future__ import annotations

import errno
from collections.abc import Callable
import json
import os
from contextlib import contextmanager
from time import sleep

from data_kratos.contracts.errors import Conflict, Denied, Unavailable
from data_kratos.storage import _branches, _cards, _engine, _inputs
from data_kratos.storage._engine import Store

_ATTEMPT_JSON = ("attachments", "budget", "facts")
_ATTEMPT_COLUMNS = ("attempt_id", "session_id", "request_id", "number", "state", "question", "attachments",
                    "config_version", "credential_version", "budget", "facts", "digest", "stop_reason",
                    "created_at", "finished_at")


def write_attempt(store: Store, attempt: dict) -> str:
    columns = dict(zip(_ATTEMPT_COLUMNS, _values(attempt)))
    with store._write() as conn:
        _branches.require_live(conn, attempt["session_id"])
        outcome = _engine.claim(conn, "attempts", "attempt_id", columns["digest"], columns)
        if outcome == "applied" and attempt["state"] == "queued":
            _enqueue_attempt(conn, attempt)
        return outcome


def open_attempt(store: Store, attempt: dict) -> str:
    """原问、首个尝试与队列位置在同一事务受理。"""
    request_id = attempt["request_id"]
    with store._write() as conn:
        _write_request(conn, attempt["session_id"], request_id, attempt["question"], attempt["attachments"],
                       attempt["created_at"])
        row = conn.execute("SELECT attempt_id FROM attempts WHERE request_id = ?", (request_id,)).fetchone()
        if row is not None:
            return "exists"
        _insert_attempt(conn, attempt)
        _enqueue_attempt(conn, attempt)
    return "applied"


def _insert_attempt(conn, attempt: dict) -> None:
    conn.execute(f"INSERT INTO attempts ({', '.join(_ATTEMPT_COLUMNS)}) VALUES ({', '.join('?' * len(_ATTEMPT_COLUMNS))})",
                 _values(attempt))


def supersede_card(store: Store, card_id: str, reply: dict, successor: dict) -> dict:
    """新版答卡的旧尝试终结、后续尝试和队列资格在同一事务提交。"""
    with store._write() as conn:
        outcome = _cards.supersede_card(conn, card_id, reply)
        if outcome["applied"]:
            successor["facts"]["resume"]["bindings"] = outcome["bindings"]
            _insert_attempt(conn, successor)
            _append_event(conn, successor["session_id"], outcome["previous_attempt_id"], "turn_ended",
                          {"state": "superseded", "reason": "source_version_changed",
                           "detail": "卡绑定的来源已换到新版本，用户选择按当前版本继续，另开尝试"})
            _enqueue_attempt(conn, successor)
        return outcome


def write_request(store: Store, session_id: str, request_id: str, question: str, attachments: list[dict]) -> str:
    with store._write() as conn:
        return _write_request(conn, session_id, request_id, question, attachments, _engine.now())


def _write_request(conn, session_id, request_id, question, attachments, created_at) -> str:
    _branches.require_live(conn, session_id)
    payload = {"question": question, "attachments": attachments}
    digest = _engine.digest_of({"session_id": session_id, **payload})
    return _engine.claim(conn, "requests", "request_id", digest,
                         {"request_id": request_id, "session_id": session_id, "digest": digest,
                          "payload": _engine.canonical(payload), "created_at": created_at})


def _enqueue_attempt(conn, attempt: dict) -> None:
    _engine.enqueue(conn, attempt["attempt_id"])
    _append_event(conn, attempt["session_id"], attempt["attempt_id"], "progress", {"stage": "queued"})


@contextmanager
def session_run_lock(store: Store, session_id: str):
    """会话运行的本机进程锁。进程退出时释放，持锁者才能结算中断的尝试。"""
    directory = store.root / _engine.RUN_LOCK_DIRECTORY
    directory.mkdir(exist_ok=True)
    path = directory / _engine.session_lock_name(session_id)
    if path.resolve() != path:
        raise Denied("invalid_run_lock", "运行锁的位置不在本机数据目录内")
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    sleep(0.05)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield


def unfinished_run_sessions(store: Store) -> list[str]:
    with store._read() as conn:
        return [row["session_id"] for row in conn.execute(
            "SELECT DISTINCT session_id FROM attempts WHERE state IN ('queued','running','drafted','committing')"
        )]


def settle_interrupted_runs(store: Store, session_id: str) -> None:
    """新运行属主只结算已中断的领取，保留原调用及该调用未知的效果。"""
    with store._write() as conn:
        interrupted = conn.execute(
            """SELECT a.attempt_id, a.facts,
                      EXISTS(SELECT 1 FROM model_calls c
                             WHERE c.attempt_id=a.attempt_id AND c.termination='in_flight') AS sent
               FROM attempts a WHERE a.session_id=? AND a.state IN ('running','drafted','committing')""",
            (session_id,),
        ).fetchall()
        for row in interrupted:
            facts = json.loads(row["facts"])
            reason = "effect_unknown" if row["sent"] or facts.get("computing") or facts.get("exporting") else "interrupted"
            _finish_run(conn, session_id, row["attempt_id"], reason, facts)


def claim_queued_run(store: Store, session_id: str, clock: Callable[[], float]) -> dict | None:
    """在队列顺序内领取一个尝试。已答卡在同一事务复核并恢复余量。"""
    with store._write() as conn:
        row = _queued(conn, session_id, limit=1).fetchone()
        if row is None:
            return None
        attempt = _attempt(row)
        attempt_id, facts = attempt["attempt_id"], attempt["facts"]
        conn.execute("DELETE FROM run_queue WHERE attempt_id=?", (attempt_id,))
        problem = _cards.resume_at_claim(conn, attempt, clock())
        if problem:
            _finish_run(conn, session_id, attempt_id, problem, facts)
            return {**attempt, "state": "stopped", "stop_reason": problem}
        conn.execute("UPDATE attempts SET state='running', facts=? WHERE attempt_id=?",
                     (_engine.canonical(facts), attempt_id))
        return {**attempt, "state": "running"}


def _queued(conn, session_id: str, limit: int = -1):
    return conn.execute(
        """SELECT a.* FROM attempts a LEFT JOIN run_queue q USING (attempt_id)
           WHERE a.session_id=? AND a.state='queued'
           ORDER BY COALESCE(q.priority,0) DESC, q.seq IS NOT NULL, COALESCE(q.seq,a.rowid) LIMIT ?""",
        (session_id, limit),
    )


def queued_run_ids(store: Store, session_id: str) -> list[str]:
    with store._read() as conn:
        return [row["attempt_id"] for row in _queued(conn, session_id)]


def edit_queued_run(store: Store, session_id: str, attempt_id: str, expected: str, question: str) -> dict:
    with store._write() as conn:
        row = _queued_target(conn, session_id, attempt_id)
        if row["number"] != 1 or json.loads(row["facts"]).get("resume"):
            raise Denied("queued_resume", "已受理的答卡续跑须保留原请求")
        if row["question"] not in (expected, question):
            raise Conflict("排队中的消息已修改，请刷新后重新编辑", "question")
        conn.execute("UPDATE attempts SET question=? WHERE attempt_id=?", (question, attempt_id))
        conn.execute("UPDATE requests SET payload=json_set(payload,'$.question',?) WHERE request_id=?",
                     (question, row["request_id"]))
        return {"attempt_id": attempt_id, "question": question, "state": row["state"]}


def reorder_queued_run(store: Store, session_id: str, attempt_id: str, command_id: str,
                       expected: list[str], position: int) -> dict:
    digest = _engine.digest_of({"session_id": session_id, "attempt_id": attempt_id,
                                "expected": expected, "position": position})
    with store._write() as conn:
        _branches.require_live(conn, session_id)
        saved = conn.execute("SELECT digest,response FROM run_queue_commands WHERE command_id=?", (command_id,)).fetchone()
        if saved:
            if saved["digest"] != digest:
                raise Conflict("队列操作内容已变更", "command_id")
            return json.loads(saved["response"])
        order = [row["attempt_id"] for row in _queued(conn, session_id)]
        if order != expected:
            raise Conflict("排队顺序已变化，请刷新后重试", "expected", reason="queue_changed")
        order.remove(attempt_id)
        order.insert(position - 1, attempt_id)
        # Claim reads the same ordered rows under the same write lock.
        conn.executemany("DELETE FROM run_queue WHERE attempt_id=?", [(item,) for item in order])
        conn.executemany("INSERT INTO run_queue(attempt_id) VALUES (?)", [(item,) for item in order])
        receipt = {"attempt_id": attempt_id, "order": order}
        conn.execute("INSERT INTO run_queue_commands(command_id,digest,response) VALUES (?,?,?)",
                     (command_id, digest, _engine.canonical(receipt)))
        return receipt


def prioritize_queued_run(store: Store, session_id: str, attempt_id: str, command_id: str) -> dict:
    digest = _engine.digest_of({"session_id": session_id, "attempt_id": attempt_id})
    with store._write() as conn:
        saved = conn.execute("SELECT digest,response FROM run_queue_commands WHERE command_id=?", (command_id,)).fetchone()
        if saved:
            if saved["digest"] != digest:
                raise Conflict("队列操作已用于其他尝试", "command_id")
            return json.loads(saved["response"])
        _queued_target(conn, session_id, attempt_id)
        _engine.enqueue(conn, attempt_id)
        conn.execute("UPDATE run_queue SET priority=(attempt_id=?) WHERE attempt_id IN "
                     "(SELECT attempt_id FROM attempts WHERE session_id=? AND state='queued')", (attempt_id, session_id))
        active = conn.execute(
            "SELECT attempt_id FROM attempts WHERE session_id=? AND state IN ('running','drafted','committing')",
            (session_id,),
        ).fetchone()
        stopped = active["attempt_id"] if active else None
        if stopped:
            conn.execute("UPDATE attempts SET state='cancelled', stop_reason='cancelled', finished_at=? WHERE attempt_id=?",
                         (_engine.now(), stopped))
            _append_event(conn, session_id, stopped, "progress", {"stage": "cancelled"})
        receipt = {"attempt_id": attempt_id, "state": "queued", "stopping_attempt_id": stopped}
        _engine.claim(conn, "run_queue_commands", "command_id", digest,
                      {"command_id": command_id, "digest": digest, "response": _engine.canonical(receipt)})
        return receipt


def _queued_target(conn, session_id, attempt_id):
    row = conn.execute("SELECT * FROM attempts WHERE session_id=? AND attempt_id=?", (session_id, attempt_id)).fetchone()
    if row is None:
        raise Unavailable("当前会话没有该尝试")
    if row["state"] != "queued":
        raise Denied("run_not_queued", "该尝试已不在队列")
    return row


def _finish_run(conn, session_id: str, attempt_id: str, reason: str, facts: dict) -> None:
    conn.execute("UPDATE attempts SET state='stopped', stop_reason=?, finished_at=?, facts=? WHERE attempt_id=?",
                 (reason, _engine.now(), _engine.canonical(facts), attempt_id))
    _append_event(conn, session_id, attempt_id, "turn_ended", {"state": "stopped", "reason": reason})


def _values(attempt: dict) -> list:
    return [attempt["attempt_id"], attempt["session_id"], attempt["request_id"], attempt["number"], attempt["state"],
            attempt["question"], _engine.canonical(attempt["attachments"]), attempt["config_version"],
            attempt["credential_version"], _engine.canonical(attempt["budget"]), _engine.canonical(attempt["facts"]),
            _engine.digest_of({key: attempt[key] for key in ("request_id", "number", "question")}),
            attempt.get("stop_reason"), attempt["created_at"], attempt.get("finished_at")]


def read_attempt(store: Store, attempt_id: str) -> dict | None:
    with store._read() as conn:
        row = conn.execute("SELECT * FROM attempts WHERE attempt_id = ?", [attempt_id]).fetchone()
    return _attempt(row) if row else None


def read_attempt_state(store: Store, attempt_id: str) -> str | None:
    with store._read() as conn:
        row = conn.execute("SELECT state FROM attempts WHERE attempt_id = ?", [attempt_id]).fetchone()
    return row["state"] if row else None


def update_attempt(store: Store, attempt_id: str, changes: dict,
                   expected_state: str | tuple[str, ...] | None = None) -> str:
    """按当前持久状态条件写入。返回 applied 或 changed。"""
    unknown = set(changes) - {"state", "facts", "budget", "attachments", "stop_reason", "finished_at"}
    if unknown:
        raise ValueError(f"未知的尝试字段：{sorted(unknown)}")
    with store._write() as conn:
        assignments = ", ".join(f"{key} = ?" for key in changes)
        sql = f"UPDATE attempts SET {assignments} WHERE attempt_id = ?"
        states = (expected_state,) if isinstance(expected_state, str) else expected_state
        if states is not None:
            sql += f" AND state IN ({', '.join('?' for _ in states)})"
        params = [_engine.canonical(value) if key in _ATTEMPT_JSON else value for key, value in changes.items()]
        cursor = conn.execute(sql, [*params, attempt_id, *(states or ())])
        if cursor.rowcount and "state" in changes and changes["state"] != "queued":
            conn.execute("DELETE FROM run_queue WHERE attempt_id=?", (attempt_id,))
    return "applied" if cursor.rowcount else "changed"


def seal_draft(store: Store, attempt_id: str, facts: dict) -> str:
    """发布入口与接收补充使用同一事务顺序。"""
    with store._write() as conn:
        if _inputs.has_pending(conn, attempt_id):
            return "pending"
        row = conn.execute("UPDATE attempts SET state='drafted', facts=? WHERE attempt_id=? AND state='running'",
                           (_engine.canonical(facts), attempt_id))
        return "applied" if row.rowcount else "changed"


def request_attempts(store: Store, request_id: str) -> list[dict]:
    with store._read() as conn:
        rows = conn.execute("SELECT * FROM attempts WHERE request_id = ? ORDER BY number", [request_id]).fetchall()
    return [_attempt(row) for row in rows]


def session_turn_records(store: Store, session_id: str, inherited: list[dict]) -> tuple:
    with store._read() as conn:
        rows = conn.execute(
            """SELECT a.*, json_extract(r.payload, '$.question') AS asked, r.created_at AS asked_at
               FROM requests r JOIN attempts a ON a.rowid = (
                   SELECT t.rowid FROM attempts t WHERE t.request_id = r.request_id ORDER BY t.number DESC LIMIT 1
               ) WHERE r.session_id = ? AND NOT EXISTS (
                   SELECT 1 FROM answers x JOIN answer_deliveries d USING(answer_id)
                   WHERE x.request_id=r.request_id AND d.deleted_at IS NOT NULL) ORDER BY r.rowid""", (session_id,)).fetchall()
        positions = {row["attempt_id"]: index for index, row in enumerate(_queued(conn, session_id), 1)}
        identities = [row["attempt_id"] for row in rows] + [item["attempt_id"] for item in inherited]
        inputs = _inputs.for_attempts(conn, identities)
        owners = {session_id, *(item["session_id"] for item in inherited)}
        revisions = {owner: _revocation_count(conn, owner) for owner in owners}
    return [(_attempt(row), row["asked"], row["asked_at"]) for row in rows], positions, inputs, revisions


def _attempt(row) -> dict:
    attempt = {key: row[key] for key in ("attempt_id", "session_id", "request_id", "number", "state",
                                         "question", "config_version", "credential_version", "stop_reason",
                                         "created_at", "finished_at")}
    for key in _ATTEMPT_JSON:
        attempt[key] = json.loads(row[key])
    return attempt


def append_history(store: Store, session_id: str, attempt_id: str, request_id: str, messages: list[dict]) -> list[int]:
    """规范历史按实际发生顺序追加；一次工具调用与其全部回包作为一组写入。返回各消息的行号。"""
    with store._write() as conn:
        return _append_history(conn, session_id, attempt_id, request_id, messages)


def write_card(store: Store, card: dict, facts: dict, group: list[dict]) -> str:
    """公开待答资格的同时保存实际工具调用与完整回包组。"""
    with store._write() as conn:
        outcome = _cards.write_card(conn, card, facts)
        if outcome == "applied":
            _append_history(conn, card["session_id"], card["attempt_id"], card["request_id"], group)
        return outcome


def _append_history(conn, session_id, attempt_id, request_id, messages) -> list[int]:
    return [conn.execute(
            "INSERT INTO history(session_id, attempt_id, request_id, role, payload, created_at) VALUES (?,?,?,?,?,?)",
            [session_id, attempt_id, request_id, message["role"], _engine.canonical(message), _engine.now()]).lastrowid
            for message in messages]


def read_history(store: Store, session_id: str, after_seq: int = 0, *, limit: int = -1) -> list[dict]:
    with store._read() as conn:
        rows = conn.execute(
            """WITH prefix AS (
                   SELECT a.request_id, a.attempt_id,
                          (SELECT max(f.seq) FROM history f
                           WHERE f.request_id = a.request_id AND f.attempt_id = a.attempt_id
                             AND f.created_at = a.created_at AND f.role = 'assistant'
                             AND json_extract(f.payload, '$.draft') IS NULL
                             AND json_extract(f.payload, '$.tool_calls') IS NULL) AS last_seq
                   FROM branch_answers b JOIN answers a USING(answer_id) WHERE b.session_id = :sid
               ), visible AS (
                   SELECT h.* FROM history h WHERE h.session_id = :sid AND h.seq > :after
                   UNION ALL
                   SELECT h.* FROM prefix p JOIN history h USING(request_id)
                   WHERE h.seq > :after AND h.seq <= p.last_seq AND json_extract(h.payload, '$.draft') IS NULL
                     AND (h.attempt_id = p.attempt_id OR h.seq = (
                         SELECT min(q.seq) FROM history q WHERE q.request_id = h.request_id AND q.role = 'user'))
               )
               SELECT v.*, v.role = 'user' AND v.seq = (
                   SELECT min(q.seq) FROM history q WHERE q.request_id = v.request_id AND q.role = 'user'
               ) AS first_user, (SELECT t.state FROM attempts t WHERE t.request_id = v.request_id
                            ORDER BY t.number DESC LIMIT 1) AS request_state, EXISTS (
                   SELECT 1 FROM answers a WHERE a.request_id = v.request_id AND a.attempt_id = v.attempt_id
                     AND a.created_at = v.created_at AND v.role = 'assistant'
                     AND json_extract(v.payload, '$.draft') IS NULL AND json_extract(v.payload, '$.tool_calls') IS NULL
               ) AS formal FROM visible v WHERE NOT EXISTS (
                    SELECT 1 FROM answers x JOIN answer_deliveries d USING(answer_id)
                    WHERE x.request_id=v.request_id AND d.deleted_at IS NOT NULL)
               ORDER BY seq LIMIT :limit""",
            {"sid": session_id, "after": after_seq, "limit": limit}).fetchall()
    result = []
    for row in rows:
        message = json.loads(row["payload"])
        value = {key: row[key] for key in ("seq", "session_id", "request_state", "attempt_id", "request_id",
                                           "role", "created_at")}
        value.update(formal=bool(row["formal"]), message=message)
        if row["role"] == "user":
            # Old rows have the same structure: first request, tagged supplements, then card replies.
            value["user_message"] = ("supplement" if message.get("input_id") else
                                     "question" if row["first_user"] and not message.get("confirmation_card_id")
                                     else "confirmation")
        result.append(value)
    return result


def read_history_prefix(store: Store, session_id: str) -> tuple[str, str] | None:
    with store._read() as conn:
        row = conn.execute("SELECT manifest, digest FROM history_prefixes WHERE session_id = ?", (session_id,)).fetchone()
    return (row["manifest"], row["digest"]) if row else None


def save_history_prefix(store: Store, session_id: str, manifest: str, digest: str) -> None:
    with store._write() as conn:
        _branches.require_live(conn, session_id)
        conn.execute(
            """INSERT INTO history_prefixes(session_id, manifest, digest) VALUES (?, ?, ?)
               ON CONFLICT(session_id) DO UPDATE SET manifest = excluded.manifest, digest = excluded.digest""",
            (session_id, manifest, digest))


def append_event(store: Store, session_id: str, attempt_id: str, kind: str, payload: dict) -> int:
    with store._write() as conn:
        return _append_event(conn, session_id, attempt_id, kind, payload)


def _append_event(conn, session_id, attempt_id, kind, payload) -> int:
    return conn.execute("INSERT INTO events(session_id, attempt_id, kind, payload, created_at) VALUES (?,?,?,?,?)",
                        (session_id, attempt_id, kind, _engine.canonical(payload), _engine.now())).lastrowid


def read_events(store: Store, session_id: str, after_seq: int = 0) -> list[dict]:
    with store._read() as conn:
        rows = conn.execute("SELECT * FROM events WHERE session_id = ? AND seq > ? ORDER BY seq",
                            [session_id, after_seq]).fetchall()
    return [{"seq": row["seq"], "attempt_id": row["attempt_id"], "kind": row["kind"],
             "payload": json.loads(row["payload"]), "created_at": row["created_at"]} for row in rows]


def session_revocation_count(store: Store, session_id: str) -> int:
    """会话授权变更标记。源版撤权只追加一次，投影跨过撤权时需重建。"""
    with store._read() as conn:
        return _revocation_count(conn, session_id)


def _revocation_count(conn, session_id):
    return conn.execute(
        """SELECT (SELECT count(*) FROM answer_deliveries d JOIN answers x USING(answer_id)
                   WHERE d.deleted_at IS NOT NULL AND (x.session_id=:sid OR x.answer_id IN
                     (SELECT answer_id FROM branch_answers WHERE session_id=:sid)))
                  + count(DISTINCT r.source_id) FROM effective_source_revocations r JOIN sources s USING(source_id)
           WHERE s.session_id = :sid OR s.session_id IN (
               SELECT a.session_id FROM branch_answers b JOIN answers a USING(answer_id) WHERE b.session_id = :sid
           )""", {"sid": session_id}).fetchone()[0]


@contextmanager
def model_dispatch(store: Store):
    """与取消和撤权共用写事务，首写后在同一顺序中登记调用与进度。"""
    with store._write() as conn:
        yield lambda record, facts, revisions=(): _register_dispatch(conn, record, facts, revisions)


def _register_dispatch(conn, record: dict, facts: dict, revisions) -> None:
    conn.execute(
        "INSERT INTO model_calls(call_id, session_id, attempt_id, request_id, purpose, step, config_version,"
        " credential_version, wire, request_sha, termination, usage, detail, capacity, reply, started_at, finished_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,'in_flight','null','',?,'{}',?,?)",
        [record["call_id"], record["session_id"], record["attempt_id"], record["request_id"],
         record["purpose"], record["step"], record["config_version"], record["credential_version"],
         _engine.canonical(record["wire"]), record["request_sha"], _engine.canonical(record["capacity"]),
         record["started_at"], ""])
    conn.execute("UPDATE attempts SET facts = ? WHERE attempt_id = ?",
                 (_engine.canonical(facts), record["attempt_id"]))
    if revisions:
        _inputs.apply(conn, record["attempt_id"], record["call_id"], revisions)
        _append_history(conn, record["session_id"], record["attempt_id"], record["request_id"],
                        [{"role": "user", "content": revision["text"], "input_id": revision["input_id"]}
                         for revision in revisions])
    if record["purpose"] == "review":
        conn.execute("INSERT INTO events(session_id, attempt_id, kind, payload, created_at) VALUES (?,?,?,?,?)",
                     (record["session_id"], record["attempt_id"], "progress",
                      _engine.canonical({"stage": "reviewing"}), _engine.now()))


def finish_model_call(store: Store, call_id: str, outcome: dict) -> None:
    """终止及用量归已经登记的调用。"""
    with store._write() as conn:
        conn.execute("UPDATE model_calls SET termination=?, usage=?, returned_model=?, upstream_id=?,"
                     " detail=?, reply=?, finished_at=? WHERE call_id=?",
                     (outcome["termination"], _engine.canonical(outcome["usage"]), outcome["returned_model"],
                      outcome["upstream_id"], outcome["detail"], _engine.canonical(outcome["reply"]),
                      outcome["finished_at"], call_id))


def count_model_calls(store: Store, session_id: str, request_id: str) -> int:
    with store._read() as conn:
        return conn.execute("SELECT count(*) FROM model_calls WHERE request_id = ? AND session_id = ?",
                            [request_id, session_id]).fetchone()[0]


def read_model_request_sha(store: Store, session_id: str, attempt_id: str, call_id: str, purpose: str) -> str | None:
    """按会话、尝试、调用及用途读取原始请求摘要。"""
    with store._read() as conn:
        row = conn.execute("SELECT request_sha FROM model_calls WHERE call_id = ? AND session_id = ?"
                           " AND attempt_id = ? AND purpose = ?", (call_id, session_id, attempt_id, purpose)).fetchone()
    return row["request_sha"] if row else None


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
