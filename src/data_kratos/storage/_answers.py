"""正式提交与读回的存储操作实现。存储只比对前置条件与唯一性，不解释业务内容。"""

from __future__ import annotations

import json

from data_kratos.contracts.errors import Conflict
from data_kratos.storage import _engine
from data_kratos.storage._engine import Store

_JSON = ("blocks", "notes", "products", "review")


def commit_answer(store: Store, answer: dict, expected_state: str) -> str:
    """唯一提交入口：同一事务内核尝试状态与所依据来源的当前授权，再写正式答复、尝试终态与规范历史。

    返回 applied、exists（同请求已有同一正式答复）或 changed（前置条件已变，交还运行重新裁决）。
    """
    digest = _engine.digest_of(answer)
    with store._write() as conn:
        existing = conn.execute("SELECT digest FROM answers WHERE request_id = ?", [answer["request_id"]]).fetchone()
        if existing is not None:
            if existing["digest"] != digest:
                raise Conflict("该请求已有不同的正式答复", answer["request_id"])
            return "exists"
        attempt = conn.execute("SELECT state FROM attempts WHERE attempt_id = ?",
                               [answer["attempt_id"]]).fetchone()
        if attempt is None or attempt["state"] != expected_state:
            return "changed"
        for source_id in answer["source_ids"]:
            if conn.execute("SELECT 1 FROM source_authorization WHERE source_id = ?", [source_id]).fetchone():
                return "changed"
        conn.execute(
            "INSERT INTO answers(answer_id, request_id, attempt_id, session_id, status, delivery, blocks, notes,"
            " products, review, digest, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            [answer["answer_id"], answer["request_id"], answer["attempt_id"], answer["session_id"],
             answer["status"], answer["delivery"], _engine.canonical(answer["blocks"]),
             _engine.canonical(answer["notes"]), _engine.canonical(answer["products"]),
             _engine.canonical(answer["review"]), digest, answer["created_at"]])
        facts = dict(answer["facts"], answer_id=answer["answer_id"], delivery=answer["delivery"])
        conn.execute("UPDATE attempts SET state = 'committed', facts = ?, finished_at = ? WHERE attempt_id = ?",
                     [_engine.canonical(facts), answer["created_at"], answer["attempt_id"]])
        conn.execute("INSERT INTO history(session_id, attempt_id, request_id, role, payload, created_at)"
                     " VALUES (?,?,?,?,?,?)",
                     [answer["session_id"], answer["attempt_id"], answer["request_id"], "assistant",
                      _engine.canonical({"role": "assistant", "content": answer["history"]}), answer["created_at"]])
    return "applied"


def list_session_answers(store: Store, session_id: str, limit: int = 5) -> list[dict]:
    """会话内最近的正式答复及其原问，供续问按身份定位；``asked_at`` 是请求提出的时刻，供界面排列回合。"""
    with store._read() as conn:
        rows = conn.execute(
            "SELECT a.answer_id, a.request_id, a.status, a.delivery, a.created_at, r.created_at AS asked_at,"
            " json_extract(r.payload, '$.question') AS question"
            " FROM answers a JOIN requests r ON r.request_id = a.request_id"
            " WHERE a.session_id = ? ORDER BY a.created_at DESC, a.rowid DESC LIMIT ?",
            [session_id, limit]).fetchall()
    return [dict(row) for row in rows]


def read_answer(store: Store, answer_id: str) -> dict | None:
    with store._read() as conn:
        row = conn.execute("SELECT * FROM answers WHERE answer_id = ?", [answer_id]).fetchone()
    return _answer(row) if row else None


def read_request_answer(store: Store, request_id: str) -> dict | None:
    with store._read() as conn:
        row = conn.execute("SELECT * FROM answers WHERE request_id = ?", [request_id]).fetchone()
    return _answer(row) if row else None


def _answer(row) -> dict:
    answer = {key: row[key] for key in ("answer_id", "request_id", "attempt_id", "session_id", "status",
                                        "delivery", "created_at")}
    for key in _JSON:
        answer[key] = json.loads(row[key])
    return answer
