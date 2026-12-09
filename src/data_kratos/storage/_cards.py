"""确认卡的存储操作实现。存储只比对状态、当前绑定与答复摘要，不解释题义。"""

from __future__ import annotations

import json

from data_kratos.contracts.errors import Conflict
from data_kratos.contracts.ids import source_ref
from data_kratos.storage import _engine
from data_kratos.storage._engine import Store

_COLUMNS = ("card_id", "session_id", "request_id", "attempt_id", "call_id", "questions", "bindings", "state",
            "frozen", "reply", "reply_digest", "created_at", "answered_at")


def write_card(store: Store, card: dict, facts: dict) -> str:
    """登记待答卡并让原尝试进入待答，同一事务。尝试已不在运行时返回 changed，不产生卡。"""
    digest = _engine.digest_of({key: card[key] for key in ("attempt_id", "call_id", "questions", "bindings")})
    with store._write() as conn:
        attempt = conn.execute("SELECT state FROM attempts WHERE attempt_id = ?", [card["attempt_id"]]).fetchone()
        if attempt is None or attempt["state"] != "running":
            return "changed"
        conn.execute(
            "INSERT INTO cards(card_id, session_id, request_id, attempt_id, call_id, digest, questions, bindings,"
            " state, frozen, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [card["card_id"], card["session_id"], card["request_id"], card["attempt_id"], card["call_id"], digest,
             _engine.canonical(card["questions"]), _engine.canonical(card["bindings"]), "pending",
             _engine.canonical(card["frozen"]), card["created_at"]])
        conn.execute("UPDATE attempts SET state = 'awaiting_confirmation', facts = ? WHERE attempt_id = ?",
                     [_engine.canonical(facts), card["attempt_id"]])
    return "applied"


def read_card(store: Store, card_id: str) -> dict | None:
    with store._read() as conn:
        row = conn.execute("SELECT * FROM cards WHERE card_id = ?", [card_id]).fetchone()
    return _card(row) if row else None


def find_card(store: Store, attempt_id: str, call_id: str) -> dict | None:
    """同一调用重送时读回已保存的卡。"""
    with store._read() as conn:
        row = conn.execute("SELECT * FROM cards WHERE attempt_id = ? AND call_id = ? ORDER BY rowid LIMIT 1",
                           [attempt_id, call_id]).fetchone()
    return _card(row) if row else None


def session_cards(store: Store, session_id: str, state: str = "pending") -> list[dict]:
    """会话里处于指定状态的卡，新的在前。"""
    with store._read() as conn:
        rows = conn.execute("SELECT * FROM cards WHERE session_id = ? AND state = ? ORDER BY rowid DESC",
                            [session_id, state]).fetchall()
    return [_card(row) for row in rows]


def answer_card(store: Store, card_id: str, reply: dict) -> dict:
    """幂等答复。同一答复重送读回原状态，不同答复不覆盖；卡仍待答、尝试仍挂起且绑定未变才恢复原尝试。"""
    digest = _engine.digest_of(reply)
    with store._write() as conn:
        row = conn.execute("SELECT * FROM cards WHERE card_id = ?", [card_id]).fetchone()
        if row is None:
            return {"state": "missing", "applied": False}
        if row["state"] == "answered" and row["reply_digest"] == digest:
            return {"state": "answered", "applied": False}
        if row["state"] != "pending":
            return _settled(row, reply, digest)
        attempt = conn.execute("SELECT state,facts FROM attempts WHERE attempt_id = ?", [row["attempt_id"]]).fetchone()
        if attempt is None or attempt["state"] != "awaiting_confirmation":
            return {"state": "pending", "applied": False, "reason": "attempt_not_awaiting"}
        problem = _binding_problem(conn, row["session_id"], json.loads(row["bindings"]))
        if problem:
            return {"state": "pending", "applied": False, "reason": problem}
        _settle(conn, row, "answered", reply, digest)
        facts = json.loads(attempt["facts"])
        facts.pop("awaiting", None)
        facts.pop("deadline_epoch", None)
        facts["resume_pending"] = True
        bindings = json.loads(row["bindings"])
        facts["resume"] = {"card_id": card_id, "questions": json.loads(row["questions"]), "reply": reply, "kind": "resume",
                           **({"bindings": bindings} if any(binding.get("fixed") for binding in bindings) else {})}
        conn.execute("UPDATE attempts SET state = 'queued', finished_at = NULL, facts = ? WHERE attempt_id = ?",
                     [_engine.canonical(facts), row["attempt_id"]])
        _engine.enqueue(conn, row["attempt_id"])
    return {"state": "answered", "applied": True}


def resume_at_claim(conn, attempt: dict, started_at: float) -> str | None:
    """复核已答卡的绑定，并从实际领取时刻恢复冻结的时间余量。"""
    facts = attempt["facts"]
    if not facts.pop("resume_pending", False):
        return None
    resume = facts["resume"]
    card = conn.execute("SELECT state,bindings,frozen FROM cards WHERE card_id = ?", (resume["card_id"],)).fetchone()
    expected = "superseded" if resume["kind"] == "superseded" else "answered"
    if not card or card["state"] != expected:
        return "attempt_not_awaiting"
    original = json.loads(card["bindings"])
    if expected == "superseded" and _binding_problem(conn, attempt["session_id"], original) == "revoked":
        return "revoked"
    bindings = resume.get("bindings") or original
    problem = _binding_problem(conn, attempt["session_id"], bindings)
    if not problem:
        facts["deadline_epoch"] = started_at + json.loads(card["frozen"])["remaining_seconds"]
    return problem


def supersede_card(conn, card_id: str, reply: dict) -> dict:
    """核对真正变更的绑定，在调用者的同一事务中结束旧卡与旧尝试。"""
    digest = _engine.digest_of(reply)
    row = conn.execute("SELECT * FROM cards WHERE card_id = ?", (card_id,)).fetchone()
    if row is None:
        return {"state": "missing", "applied": False}
    if row["state"] != "pending":
        return _settled(row, reply, digest)
    current = conn.execute("SELECT state FROM attempts WHERE attempt_id=?", (row["attempt_id"],)).fetchone()
    if not current or current["state"] != "awaiting_confirmation":
        return {"state": row["state"], "applied": False, "reason": "attempt_not_awaiting"}
    bindings = json.loads(row["bindings"])
    reason = _binding_problem(conn, row["session_id"], bindings)
    if reason != "source_version_changed":
        return {"state": row["state"], "applied": False, "reason": reason or "source_version_current"}
    replacements = []
    for binding in bindings:
        if binding.get("fixed"):
            replacements.append(binding)
            continue
        source = conn.execute(
            """SELECT s.source_id,s.name,s.version FROM source_pointers p
               JOIN sources s ON s.session_id=p.session_id AND s.name=p.name AND s.version=p.version
               WHERE p.session_id=? AND p.name=?""", (row["session_id"], binding["name"]),
        ).fetchone()
        if not source:
            return {"state": row["state"], "applied": False, "reason": "source_version_changed"}
        replacements.append({**dict(source), "ref": source_ref(source["name"], source["version"])})
    if (problem := _binding_problem(conn, row["session_id"], replacements)):
        return {"state": row["state"], "applied": False, "reason": problem}
    _settle(conn, row, "superseded", reply, digest)
    conn.execute("UPDATE attempts SET state='superseded', stop_reason='source_version_changed', finished_at=?"
                 " WHERE attempt_id=?", (_engine.now(), row["attempt_id"]))
    return {"state": "superseded", "applied": True, "bindings": replacements, "previous_attempt_id": row["attempt_id"]}


def cancel_card(store: Store, attempt_id: str) -> None:
    """取消挂起的尝试时，它的待答卡一并失效。"""
    with store._write() as conn:
        conn.execute("UPDATE cards SET state = 'cancelled' WHERE attempt_id = ? AND state = 'pending'", [attempt_id])


def _binding_problem(conn, session_id: str, bindings: list[dict]) -> str | None:
    """绑定对象的当前权限与版本：撤权或已换当前版本时，旧卡不能用于恢复。"""
    for binding in bindings:
        if conn.execute("SELECT 1 FROM source_read_revocations WHERE source_id = ?",
                        [binding["source_id"]]).fetchone():
            return "revoked"
    for binding in bindings:
        if binding.get("fixed"):
            continue
        pointer = conn.execute("SELECT version FROM source_pointers WHERE session_id = ? AND name = ?",
                               [session_id, binding["name"]]).fetchone()
        if pointer is None or pointer["version"] != binding["version"]:
            return "source_version_changed"
    return None


def _settle(conn, row, state: str, reply: dict, digest: str) -> None:
    conn.execute("UPDATE cards SET state = ?, reply = ?, reply_digest = ?, answered_at = ? WHERE card_id = ?",
                 [state, _engine.canonical(reply), digest, _engine.now(), row["card_id"]])


def _settled(row, reply: dict, digest: str) -> dict:
    """已关闭的卡：同一答复读回原状态，不同答复不覆盖已保存的选择。"""
    if row["reply_digest"] is not None and row["reply_digest"] != digest:
        raise Conflict(f"该确认卡已有不同的答复：{row['card_id']}")
    return {"state": row["state"], "applied": False}


def _card(row) -> dict:
    card = {key: row[key] for key in _COLUMNS}
    for key in ("questions", "bindings", "frozen", "reply"):
        card[key] = json.loads(row[key]) if row[key] is not None else None
    return card
